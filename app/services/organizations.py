"""Organizations, their members and their roles (ADR-0003, ADR-0004).

Access is checked by permission, never by role name. Two rules guard against escalation:
you can only give a role whose permissions you have yourself, and you can only change or
remove a member whose role you could have given. An organization always keeps at least one
member with the system `owner` role. Every change to an organization's members or roles
locks the organization row first, so those rules hold under concurrent requests.
"""

from collections.abc import Collection
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.client import ClientInfo
from app.core.config import OrgSettings
from app.core.errors import Conflict, Forbidden, NotFound
from app.core.pagination import PaginationParams
from app.core.permissions import SYSTEM_ROLES
from app.infra.database import is_foreign_key_violation, is_unique_violation, transaction
from app.models import Membership, Organization, OrganizationStatus, Role
from app.repositories import (
    MembershipRepository,
    OrganizationRepository,
    RoleRepository,
    Slice,
    UserRepository,
)
from app.services import audit
from app.services.auth import CurrentUser

OWNER = "owner"
ADMIN = "admin"
_SLUG_TAKEN = "uq_organizations_slug"
_ROLE_KEY_TAKEN = "uq_roles_organization_id_key"


@dataclass(frozen=True, slots=True)
class OrgContext:
    """The signed-in user acting in one organization: their membership and permissions."""

    current: CurrentUser
    organization: Organization
    membership: Membership
    permissions: frozenset[str]

    @property
    def user_id(self) -> UUID:
        return self.current.user.id

    @property
    def organization_id(self) -> UUID:
        return self.organization.id


async def org_context(
    session: AsyncSession, current: CurrentUser, organization_id: UUID
) -> OrgContext:
    """404 unless the user is a member: an outsider can't tell whether the org exists."""
    membership = await MembershipRepository(session).get(
        organization_id=organization_id, user_id=current.user.id
    )
    organization = await OrganizationRepository(session).get(organization_id)
    if membership is None or organization is None:
        raise NotFound(code="org.not_found")
    if organization.status is OrganizationStatus.SUSPENDED:  # by a platform admin
        raise Forbidden(code="org.suspended")
    permissions = await RoleRepository(session).permission_keys(
        organization_id=organization_id, role_id=membership.role_id
    )
    return OrgContext(current, organization, membership, permissions)


def require(context: OrgContext, permission: str) -> None:
    if permission not in context.permissions:
        raise Forbidden(code="org.forbidden")


# --- Organizations ---


async def create(
    session: AsyncSession,
    settings: OrgSettings,
    current: CurrentUser,
    *,
    name: str,
    slug: str,
    client: ClientInfo,
) -> Organization:
    """The creator becomes the owner. Bounded by `ORG__MAX_ORGS_PER_USER`."""
    organization = Organization(name=name, slug=slug)
    try:
        async with transaction(session):
            await UserRepository(session).get_for_update(current.user.id)  # one create at a time
            memberships = MembershipRepository(session)
            if await memberships.count_for_user(current.user.id) >= settings.max_orgs_per_user:
                raise Conflict(code="org.limit_reached")
            OrganizationRepository(session).add(organization)
            await session.flush()
            owner = await _system_role(session, organization.id, OWNER)
            memberships.add(
                Membership(
                    user_id=current.user.id, organization_id=organization.id, role_id=owner.id
                )
            )
            _record(
                session, "org.created", current, organization.id, client, details={"slug": slug}
            )
    except IntegrityError as error:
        _raise_if_unique(error, _SLUG_TAKEN, "org.slug_taken")
        raise
    return organization


async def update(
    session: AsyncSession,
    context: OrgContext,
    *,
    changes: dict[str, str],
    client: ClientInfo,
) -> Organization:
    organization = context.organization
    try:
        async with transaction(session):
            locked = await lock_org(session, context)
            for field, value in changes.items():
                setattr(locked, field, value)
            _record(session, "org.updated", context.current, locked.id, client, details=changes)
            organization = locked
    except IntegrityError as error:
        _raise_if_unique(error, _SLUG_TAKEN, "org.slug_taken")
        raise
    return organization


async def delete(session: AsyncSession, context: OrgContext, *, client: ClientInfo) -> None:
    """Members, custom roles and invitations go with it; audit entries stay."""
    async with transaction(session):
        organization = await lock_org(session, context)
        _record(
            session,
            "org.deleted",
            context.current,
            organization.id,
            client,
            details={"slug": organization.slug},
        )
        await session.flush()  # the entry first; deleting the org then unlinks it (SET NULL)
        await OrganizationRepository(session).delete(organization_id=organization.id)


async def transfer_ownership(
    session: AsyncSession, context: OrgContext, *, user_id: UUID, client: ClientInfo
) -> None:
    """The member becomes an owner; the caller, if an owner, becomes an admin."""
    async with transaction(session):
        await lock_org(session, context)
        memberships = MembershipRepository(session)
        target = await _member(memberships, context, user_id)
        if target.user_id == context.user_id:
            raise Conflict(code="org.transfer_to_self")
        owner = await _system_role(session, context.organization_id, OWNER)
        target.role_id = owner.id
        own = await _member(memberships, context, context.user_id)
        if own.role.is_system and own.role.key == OWNER:
            own.role_id = (await _system_role(session, context.organization_id, ADMIN)).id
        _record(
            session,
            "org.ownership_transferred",
            context.current,
            context.organization_id,
            client,
            target=("user", user_id),
        )


async def list_mine(
    session: AsyncSession, current: CurrentUser, page: PaginationParams
) -> Slice[Membership]:
    return await MembershipRepository(session).list_for_user(current.user.id, page)


# --- Members ---


async def list_members(
    session: AsyncSession, context: OrgContext, page: PaginationParams
) -> Slice[Membership]:
    return await MembershipRepository(session).list_members(
        organization_id=context.organization_id, page=page
    )


async def change_role(
    session: AsyncSession,
    context: OrgContext,
    *,
    user_id: UUID,
    role_id: UUID,
    client: ClientInfo,
) -> None:
    async with transaction(session):
        await lock_org(session, context)
        roles, memberships = RoleRepository(session), MembershipRepository(session)
        target = await _member(memberships, context, user_id)
        role = await roles.get(organization_id=context.organization_id, role_id=role_id)
        if role is None:
            raise NotFound(code="role.not_found")
        await _may_manage(roles, context, target)
        within_own_permissions(context, _keys(role))
        if role.id != target.role_id:
            await _keeps_an_owner(memberships, context, target)
            target.role_id = role.id
            _record(
                session,
                "member.role_changed",
                context.current,
                context.organization_id,
                client,
                target=("user", user_id),
                details={"role": role.key},
            )


async def remove_member(
    session: AsyncSession, context: OrgContext, *, user_id: UUID, client: ClientInfo
) -> None:
    """Anyone may leave; removing someone else needs `members:remove`."""
    if user_id != context.user_id:
        require(context, "members:remove")
    async with transaction(session):
        await lock_org(session, context)
        memberships = MembershipRepository(session)
        target = await _member(memberships, context, user_id)
        await _may_manage(RoleRepository(session), context, target)
        await _keeps_an_owner(memberships, context, target)
        await memberships.delete(organization_id=context.organization_id, user_id=user_id)
        action = "member.left" if user_id == context.user_id else "member.removed"
        _record(
            session,
            action,
            context.current,
            context.organization_id,
            client,
            target=("user", user_id),
        )


# --- Roles ---


async def list_roles(session: AsyncSession, context: OrgContext) -> list[Role]:
    return await RoleRepository(session).list_for_org(organization_id=context.organization_id)


async def create_role(
    session: AsyncSession,
    settings: OrgSettings,
    context: OrgContext,
    *,
    key: str,
    name: str,
    description: str | None,
    permissions: list[str],
    client: ClientInfo,
) -> Role:
    if key in SYSTEM_ROLES:
        raise Conflict(code="role.key_taken")
    within_own_permissions(context, permissions)
    role = Role(
        organization_id=context.organization_id, key=key, name=name, description=description
    )
    try:
        async with transaction(session):
            await lock_org(session, context)
            roles = RoleRepository(session)
            if await roles.count_custom(organization_id=context.organization_id) >= (
                settings.max_custom_roles
            ):
                raise Conflict(code="role.limit_reached")
            role.permissions = await roles.permissions(frozenset(permissions))
            roles.add(role)
            await session.flush()
            _record_role(session, "role.created", context, role, client)
    except IntegrityError as error:
        _raise_if_unique(error, _ROLE_KEY_TAKEN, "role.key_taken")
        raise
    return role


async def update_role(
    session: AsyncSession,
    context: OrgContext,
    *,
    role_id: UUID,
    name: str | None = None,
    description: str | None = None,
    permissions: list[str] | None = None,
    sent: frozenset[str],
    client: ClientInfo,
) -> Role:
    """Only the fields in `sent` change (`description` can be cleared with None)."""
    async with transaction(session):
        await lock_org(session, context)
        roles = RoleRepository(session)
        role = await _custom_role(roles, context, role_id)
        within_own_permissions(context, _keys(role))
        if permissions is not None:
            within_own_permissions(context, permissions)
            role.permissions = await roles.permissions(frozenset(permissions))
        if name is not None:
            role.name = name
        if "description" in sent:
            role.description = description
        _record_role(session, "role.updated", context, role, client)
    return role


async def delete_role(
    session: AsyncSession, context: OrgContext, *, role_id: UUID, client: ClientInfo
) -> None:
    try:
        async with transaction(session):
            await lock_org(session, context)
            roles = RoleRepository(session)
            role = await _custom_role(roles, context, role_id)
            within_own_permissions(context, _keys(role))
            _record_role(session, "role.deleted", context, role, client)
            await session.flush()
            await roles.delete(organization_id=context.organization_id, role_id=role_id)
    except IntegrityError as error:
        if is_foreign_key_violation(error):  # still given to a member or an invitation
            raise Conflict(code="role.in_use") from error
        raise


# --- Helpers ---


async def lock_org(session: AsyncSession, context: OrgContext) -> Organization:
    organization = await OrganizationRepository(session).lock(
        organization_id=context.organization_id
    )
    if organization is None:  # deleted since the request's membership check
        raise NotFound(code="org.not_found")
    return organization


async def _member(
    memberships: MembershipRepository, context: OrgContext, user_id: UUID
) -> Membership:
    membership = await memberships.get(organization_id=context.organization_id, user_id=user_id)
    if membership is None:
        raise NotFound(code="member.not_found")
    return membership


async def _role(roles: RoleRepository, context: OrgContext, role_id: UUID) -> Role:
    role = await roles.get(organization_id=context.organization_id, role_id=role_id)
    if role is None:
        raise NotFound(code="role.not_found")
    return role


async def _custom_role(roles: RoleRepository, context: OrgContext, role_id: UUID) -> Role:
    role = await _role(roles, context, role_id)
    if role.is_system:
        raise Forbidden(code="role.system_read_only")
    return role


async def _system_role(session: AsyncSession, organization_id: UUID, key: str) -> Role:
    role = await RoleRepository(session).get_for_org(organization_id=organization_id, key=key)
    if role is None or not role.is_system:
        raise RuntimeError(f"system role {key!r} is missing; run the migrations")
    return role


def _keys(role: Role) -> frozenset[str]:
    return frozenset(permission.key for permission in role.permissions)


def within_own_permissions(context: OrgContext, permissions: Collection[str]) -> None:
    """You can't hand out (or take away) more than you have yourself."""
    if not set(permissions) <= context.permissions:
        raise Forbidden(code="role.exceeds_your_permissions")


async def _may_manage(roles: RoleRepository, context: OrgContext, target: Membership) -> None:
    held = await roles.permission_keys(
        organization_id=context.organization_id, role_id=target.role_id
    )
    within_own_permissions(context, held)


async def _keeps_an_owner(
    memberships: MembershipRepository, context: OrgContext, target: Membership
) -> None:
    if not (target.role.is_system and target.role.key == OWNER):
        return
    owners = await memberships.count_with_role(
        organization_id=context.organization_id, role_id=target.role_id
    )
    if owners <= 1:
        raise Conflict(code="org.last_owner")


def _raise_if_unique(error: IntegrityError, constraint: str, code: str) -> None:
    if is_unique_violation(error, constraint):
        raise Conflict(code=code) from error


def _record(
    session: AsyncSession,
    action: str,
    current: CurrentUser,
    organization_id: UUID,
    client: ClientInfo,
    *,
    target: tuple[str, UUID] | None = None,
    details: dict[str, str] | None = None,
) -> None:
    audit.record(
        session,
        action=action,
        client=client,
        actor_user_id=current.user.id,
        organization_id=organization_id,
        target=target or ("organization", organization_id),
        details=details,
    )


def _record_role(
    session: AsyncSession, action: str, context: OrgContext, role: Role, client: ClientInfo
) -> None:
    _record(
        session,
        action,
        context.current,
        context.organization_id,
        client,
        target=("role", role.id),
        details={"key": role.key},
    )
