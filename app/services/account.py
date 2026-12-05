"""Email verification and password reset (one-time tokens sent by email).

The routes that take an email address answer the same whether or not it has an account; the
email, if any, is returned for the caller to send after the response.
"""

from datetime import datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.client import ClientInfo
from app.core.config import Settings
from app.core.errors import BadRequest
from app.core.security import check_password_rules, hash_password, hash_token
from app.infra.database import end_read, transaction
from app.infra.email import Email
from app.models import RevokeReason, TokenPurpose, User
from app.repositories import OneTimeTokenRepository, SessionRepository
from app.services import audit, notifications
from app.services.auth import LimitCheck, is_active, issue_token, lock_user, user_by_email


class InvalidToken(BadRequest):
    default_code = "auth.invalid_token"
    default_detail = "This link is invalid, expired or already used. Ask for a new one."


class LoginFailuresReset(Protocol):
    async def forget_login_failures(self, *, email: str) -> None:
        """Clear the per-email login limit: the owner proved the inbox is theirs."""


async def verify_email(
    session: AsyncSession, *, token: str, client: ClientInfo, now: datetime
) -> None:
    async with transaction(session):
        found = await OneTimeTokenRepository(session).lock(
            hash_token(token), TokenPurpose.VERIFY_EMAIL, now=now
        )
        if found is None:
            raise InvalidToken
        found.used_at = now
        user = await lock_user(session, found.user_id)
        if user is None:
            raise InvalidToken
        user.email_verified = True
        audit.record(session, action="auth.email_verified", client=client, actor_user_id=user.id)


async def resend_verification(
    session: AsyncSession,
    settings: Settings,
    *,
    email: str,
    client: ClientInfo,
    now: datetime,
    limits: LimitCheck,
) -> Email | None:
    """A new link for an unverified account (older links stop working); nothing otherwise."""
    await limits.check(email=email)
    user = await user_by_email(session, email)
    if user is None or user.email_verified or not is_active(user):
        return None
    token = await _replace_token(session, settings, user, TokenPurpose.VERIFY_EMAIL, client, now)
    return notifications.verify_email(
        user.email, token, app_url=settings.email.app_url, ttl=settings.auth.verify_email_ttl
    )


async def request_password_reset(
    session: AsyncSession,
    settings: Settings,
    *,
    email: str,
    client: ClientInfo,
    now: datetime,
    limits: LimitCheck,
) -> Email | None:
    await limits.check(email=email)
    user = await user_by_email(session, email)
    if user is None or not is_active(user):
        return None
    token = await _replace_token(session, settings, user, TokenPurpose.RESET_PASSWORD, client, now)
    return notifications.password_reset(
        user.email, token, app_url=settings.email.app_url, ttl=settings.auth.password_reset_ttl
    )


async def reset_password(
    session: AsyncSession,
    *,
    token: str,
    new_password: str,
    client: ClientInfo,
    now: datetime,
    limits: LoginFailuresReset,
) -> Email:
    """Set a new password from a reset link. Every session ends, the account is unlocked and
    its email counts as verified (the link reached the inbox). A bad link is refused before
    any password hashing."""
    check_password_rules(new_password)
    tokens = OneTimeTokenRepository(session)
    if await tokens.find(hash_token(token), TokenPurpose.RESET_PASSWORD, now=now) is None:
        raise InvalidToken
    await end_read(session)  # no pool connection is held while Argon2 runs
    new_hash = await hash_password(new_password, anonymous=True)
    async with transaction(session):
        found = await tokens.lock(hash_token(token), TokenPurpose.RESET_PASSWORD, now=now)
        user = await lock_user(session, found.user_id) if found is not None else None
        if found is None or user is None or not is_active(user):
            raise InvalidToken  # used, expired or disabled meanwhile
        await tokens.invalidate(user_id=user.id, purpose=TokenPurpose.RESET_PASSWORD, now=now)
        user.password_hash = new_hash
        user.email_verified = True
        user.failed_login_count, user.failed_login_window_start, user.locked_until = 0, None, None
        await SessionRepository(session).revoke_all(
            user_id=user.id, reason=RevokeReason.PASSWORD_CHANGED, now=now
        )
        audit.record(session, action="auth.password_reset", client=client, actor_user_id=user.id)
    await limits.forget_login_failures(email=user.email)
    return notifications.password_changed(user.email)


async def _replace_token(
    session: AsyncSession,
    settings: Settings,
    user: User,
    purpose: TokenPurpose,
    client: ClientInfo,
    now: datetime,
) -> str:
    async with transaction(session):
        tokens = OneTimeTokenRepository(session)
        await tokens.invalidate(user_id=user.id, purpose=purpose, now=now)
        token = issue_token(session, user.id, purpose, settings, now)
        audit.record(
            session, action=f"auth.{purpose.value}_sent", client=client, actor_user_id=user.id
        )
    return token
