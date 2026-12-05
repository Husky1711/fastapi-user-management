"""Invitations to an organization: create, list, revoke, accept (signed in, or by creating an
account). The invitee is identified by the token from the email and by the email address the
invitation was sent to; anyone else gets the same 404 as for a wrong token."""

from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.client import ClientInfo
from app.core.config import Settings
from app.core.emails import normalize_email
from app.core.errors import Conflict, NotFound
from app.core.pagination import PaginationParams
from app.core.security import check_password_rules, hash_password, hash_token, new_opaque_token
from app.infra.database import end_read, is_unique_violation, transaction
from app.infra.email import Email
from app.models import Invitation, Membership, Organization, Role, User
from app.repositories import (
    InvitationRepository,
    MembershipRepository,
    RoleRepository,
    Slice,
    UserRepository,
)
from app.services import audit, notifications
from app.services.auth import CurrentUser, lock_user
from app.services.organizations import OrgContext, lock_org, within_own_permissions

_PENDING = "uq_invitations_organization_id_email_pending"
_EMAIL_TAKEN = "uq_users_email"


class InvitationNotFound(NotFound):
    default_code = "invitation.not_found"


async def invite(
    session: AsyncSession,
    settings: Settings,
    context: OrgContext,
    *,
    email: str,
    role_id: UUID,
    client: ClientInfo,
    now: datetime,
) -> tuple[Invitation, Email]:
    """You can only invite with a role within your own permissions."""
    email = normalize_email(email)
    token = new_opaque_token()
    try:
        async with transaction(session):
            organization = await lock_org(session, context)
            role = await RoleRepository(session).get(
                organization_id=context.organization_id, role_id=role_id
            )
            if role is None:
                raise NotFound(code="role.not_found")
            within_own_permissions(context, {permission.key for permission in role.permissions})
            if await _is_member(session, context.organization_id, email):
                raise Conflict(code="member.exists")
            invitation = Invitation(
                organization_id=context.organization_id,
                email=email,
                role_id=role.id,
                invited_by_user_id=context.user_id,
                token_hash=hash_token(token),
                created_at=now,
                expires_at=now + settings.org.invitation_ttl,
            )
            InvitationRepository(session).add(invitation)
            await session.flush()
            _record(session, "invitation.created", context.current.user.id, invitation, client)
    except IntegrityError as error:
        if is_unique_violation(error, _PENDING):
            raise Conflict(code="invitation.pending") from error
        raise
    invitation.role = role
    message = notifications.invitation(
        email,
        token,
        organization=organization.name,
        app_url=settings.email.app_url,
        ttl=settings.org.invitation_ttl,
    )
    return invitation, message


async def list_pending(
    session: AsyncSession, context: OrgContext, page: PaginationParams
) -> Slice[Invitation]:
    return await InvitationRepository(session).list_pending(
        organization_id=context.organization_id, page=page
    )


async def revoke(
    session: AsyncSession,
    context: OrgContext,
    *,
    invitation_id: UUID,
    client: ClientInfo,
    now: datetime,
) -> None:
    async with transaction(session):
        await lock_org(session, context)
        invitation = await InvitationRepository(session).get_pending(
            organization_id=context.organization_id, invitation_id=invitation_id
        )
        if invitation is None:
            raise InvitationNotFound
        invitation.revoked_at = now
        _record(session, "invitation.revoked", context.current.user.id, invitation, client)


async def accept(
    session: AsyncSession,
    settings: Settings,
    current: CurrentUser,
    *,
    token: str,
    client: ClientInfo,
    now: datetime,
) -> tuple[Organization, Role]:
    """Join as the signed-in user, whose email must be the one invited."""
    async with transaction(session):
        user = await lock_user(session, current.user.id)  # one join at a time per user
        invitation = await InvitationRepository(session).lock_by_token(hash_token(token), now=now)
        if user is None or invitation is None or invitation.email.lower() != user.email.lower():
            raise InvitationNotFound
        memberships = MembershipRepository(session)
        if await _is_member(session, invitation.organization_id, user.email):
            raise Conflict(code="member.exists")
        if await memberships.count_for_user(user.id) >= settings.org.max_orgs_per_user:
            raise Conflict(code="org.limit_reached")
        role = await _join(session, invitation, user, client, now)
    return invitation.organization, role


async def accept_with_new_account(
    session: AsyncSession,
    *,
    token: str,
    password: str,
    full_name: str | None,
    client: ClientInfo,
    now: datetime,
) -> None:
    """Create an account for the invited email and join. The email counts as verified: the
    token reached that inbox. An existing account must log in and accept instead."""
    check_password_rules(password)
    invitations = InvitationRepository(session)
    if await invitations.lock_by_token(hash_token(token), now=now) is None:
        raise InvitationNotFound  # refused before any password hashing
    await end_read(session)
    password_hash = await hash_password(password, anonymous=True)
    try:
        async with transaction(session):
            invitation = await invitations.lock_by_token(hash_token(token), now=now)
            if invitation is None:
                raise InvitationNotFound
            user = User(
                email=invitation.email,
                password_hash=password_hash,
                full_name=full_name,
                email_verified=True,
            )
            UserRepository(session).add(user)
            await session.flush()
            audit.record(session, action="auth.signed_up", client=client, actor_user_id=user.id)
            await _join(session, invitation, user, client, now)
    except IntegrityError as error:
        if is_unique_violation(error, _EMAIL_TAKEN):
            raise Conflict(code="invitation.account_exists") from error
        raise


async def _join(
    session: AsyncSession,
    invitation: Invitation,
    user: User,
    client: ClientInfo,
    now: datetime,
) -> Role:
    MembershipRepository(session).add(
        Membership(
            user_id=user.id, organization_id=invitation.organization_id, role_id=invitation.role_id
        )
    )
    invitation.accepted_at = now
    _record(session, "invitation.accepted", user.id, invitation, client)
    role = await RoleRepository(session).get(
        organization_id=invitation.organization_id, role_id=invitation.role_id
    )
    if role is None:  # memberships reference roles ON DELETE RESTRICT: can't happen
        raise InvitationNotFound
    return role


async def _is_member(session: AsyncSession, organization_id: UUID, email: str) -> bool:
    user = await UserRepository(session).get_by_email(email)
    if user is None:
        return False
    found = await MembershipRepository(session).get(
        organization_id=organization_id, user_id=user.id
    )
    return found is not None


def _record(
    session: AsyncSession,
    action: str,
    actor: UUID,
    invitation: Invitation,
    client: ClientInfo,
) -> None:
    audit.record(
        session,
        action=action,
        client=client,
        actor_user_id=actor,
        organization_id=invitation.organization_id,
        target=("invitation", invitation.id),
    )
