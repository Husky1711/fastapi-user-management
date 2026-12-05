"""Platform administration that runs outside HTTP (the `create-admin` command)."""

from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.client import ClientInfo
from app.core.emails import normalize_email
from app.core.errors import Conflict, NotFound
from app.core.pagination import PaginationParams
from app.core.security import check_password_rules, hash_password
from app.infra.database import end_read, is_unique_violation, transaction
from app.models import (
    AuditLog,
    Organization,
    OrganizationStatus,
    RevokeReason,
    User,
    UserStatus,
)
from app.repositories import (
    AuditFilters,
    AuditRepository,
    OrganizationRepository,
    SessionRepository,
    Slice,
    UserRepository,
)
from app.services import audit
from app.services.auth import CurrentUser, lock_user


async def create_platform_admin(session: AsyncSession, *, email: str, password: str) -> User:
    """Create a verified platform admin.

    Raises `InvalidEmail` / `WeakPassword` (422) for bad input and `Conflict` (409) if the
    email is taken, including by a deleted account (its row still holds the address).
    """
    email = normalize_email(email)
    check_password_rules(password)
    await end_read(session)  # no pool connection is held while Argon2 runs (R2-03)
    password_hash = await hash_password(password)
    users = UserRepository(session)
    user = User(
        email=email, password_hash=password_hash, email_verified=True, is_platform_admin=True
    )
    try:
        async with transaction(session):
            if await users.get_by_email(email) is not None:
                raise Conflict(code="user.email_taken")
            users.add(user)
            await session.flush()
            audit.record(
                session,
                action="admin.platform_admin_created",
                client=ClientInfo(ip=None, user_agent="create-admin"),
                actor_user_id=user.id,
                target=("user", user.id),
            )
    except IntegrityError as error:
        if not is_unique_violation(error, "uq_users_email"):
            raise
        # Taken by a deleted user, or by a concurrent create.
        raise Conflict(code="user.email_taken") from error
    return user


# --- Platform administration over HTTP (`/admin`, platform admins only) ---


class NotPlatformAdmin(NotFound):
    """Admin routes look absent to everyone else."""


def require_platform_admin(current: CurrentUser) -> CurrentUser:
    if not current.user.is_platform_admin:
        raise NotPlatformAdmin
    return current


async def list_users(
    session: AsyncSession,
    *,
    email_prefix: str | None,
    status: UserStatus | None,
    page: PaginationParams,
) -> Slice[User]:
    return await UserRepository(session).search(
        email_prefix=email_prefix.strip().lower() if email_prefix else None,
        status=status,
        page=page,
    )


async def set_user_status(
    session: AsyncSession,
    current: CurrentUser,
    *,
    user_id: UUID,
    status: UserStatus,
    client: ClientInfo,
    now: datetime,
) -> User:
    """Disable, enable or (soft) delete an account. Disabling or deleting ends its sessions;
    a deleted account can't be restored here, and an admin can't act on their own account."""
    if user_id == current.user.id:
        raise Conflict(code="admin.own_account")
    async with transaction(session):
        user = await lock_user(session, user_id)
        if user is None or user.status is UserStatus.DELETED:
            raise NotFound(code="user.not_found")
        if user.status is not status:
            user.status = status
            user.deleted_at = now if status is UserStatus.DELETED else None
            if status is not UserStatus.ACTIVE:
                await SessionRepository(session).revoke_all(
                    user_id=user.id, reason=RevokeReason.REVOKED, now=now
                )
            audit.record(
                session,
                action=f"admin.user_{_USER_ACTIONS[status]}",
                client=client,
                actor_user_id=current.user.id,
                target=("user", user.id),
            )
    return user


_USER_ACTIONS = {
    UserStatus.ACTIVE: "enabled",
    UserStatus.DISABLED: "disabled",
    UserStatus.DELETED: "deleted",
}


async def list_organizations(
    session: AsyncSession,
    *,
    slug_prefix: str | None,
    status: OrganizationStatus | None,
    page: PaginationParams,
) -> Slice[Organization]:
    return await OrganizationRepository(session).search(
        slug_prefix=slug_prefix.strip().lower() if slug_prefix else None,
        status=status,
        page=page,
    )


async def set_organization_status(
    session: AsyncSession,
    current: CurrentUser,
    *,
    organization_id: UUID,
    status: OrganizationStatus,
    client: ClientInfo,
) -> Organization:
    """Suspend (members get 403 `org.suspended` on every org route) or reactivate."""
    async with transaction(session):
        organization = await OrganizationRepository(session).lock(organization_id=organization_id)
        if organization is None:
            raise NotFound(code="org.not_found")
        if organization.status is not status:
            organization.status = status
            verb = "suspended" if status is OrganizationStatus.SUSPENDED else "activated"
            audit.record(
                session,
                action=f"admin.organization_{verb}",
                client=client,
                actor_user_id=current.user.id,
                organization_id=organization.id,
                target=("organization", organization.id),
            )
    return organization


async def list_audit(
    session: AsyncSession,
    *,
    filters: AuditFilters,
    organization_id: UUID | None,
    page: PaginationParams,
) -> Slice[AuditLog]:
    return await AuditRepository(session).list_all(filters, page, organization_id=organization_id)
