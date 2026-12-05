"""Authentication: who is calling, and the flows that create and end sessions."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.client import ClientInfo
from app.core.config import AuthSettings, JwtSettings, SessionStrategy, Settings
from app.core.emails import InvalidEmail, normalize_email
from app.core.errors import Conflict, Unauthorized, Unprocessable
from app.core.logging import get_logger
from app.core.redaction import mask_email
from app.core.security import (
    InvalidToken,
    check_password_rules,
    decode_access_token,
    hash_password,
    hash_token,
    issue_access_token,
    new_opaque_token,
    password_needs_rehash,
    verify_dummy_password,
    verify_password,
)
from app.infra.database import UnitOfWork, end_read, is_unique_violation, transaction
from app.infra.email import Email
from app.models import OneTimeToken, RevokeReason, TokenPurpose, User, UserSession, UserStatus
from app.repositories import OneTimeTokenRepository, SessionRepository, UserRepository
from app.repositories.sessions import ReauthCounters, ReauthOutcome
from app.services import audit, notifications

log = get_logger(__name__)


class InvalidCredentials(Unauthorized):
    """Wrong email or password, or an account that can't log in now (locked, disabled).
    One answer for all of them, so it can't be used to discover accounts."""

    default_code = "auth.invalid_credentials"
    default_detail = "The email or password is incorrect."


class CurrentPasswordRequired(Unprocessable):
    default_code = "auth.current_password_required"
    default_detail = "Enter your current password to do this."


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    refresh_token: str
    access_expires_in: int
    refresh_expires_in: int


@dataclass(frozen=True, slots=True)
class Verified:
    """The stored hash a password was checked against, and its replacement if the hash
    parameters were raised since it was made."""

    hash: str
    rehash: str | None


@dataclass(frozen=True, slots=True)
class CurrentUser:
    user: User
    session_id: UUID  # the session family the access token belongs to


async def authenticate(
    session: AsyncSession, settings: JwtSettings, token: str, *, now: datetime
) -> CurrentUser:
    """The user behind an access token, if the token is valid, the user active and the
    session (family) still live. One query. Raises `InvalidToken` for every failure."""
    claims = decode_access_token(settings, token, now=now)
    users = UserRepository(session)
    user = await users.get_authenticated(claims.user_id, claims.session_id, now=now)
    if user is None:
        raise InvalidToken
    return CurrentUser(user=user, session_id=claims.session_id)


async def signup(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    full_name: str | None,
    client: ClientInfo,
    settings: Settings,
    now: datetime,
) -> Email | None:
    """Create an account, or do nothing if the email is taken. The caller can't tell which:
    both paths validate, hash the password and return the same answer. A new account gets a
    verification email (returned, for the caller to send after the response)."""
    email = normalize_email(email)
    check_password_rules(password)
    await end_read(session)
    password_hash = await hash_password(password, anonymous=True)
    users = UserRepository(session)
    try:
        async with transaction(session):
            if await users.get_by_email(email) is not None:
                audit.record(session, action="auth.signup_existing_email", client=client)
                return None
            user = User(
                id=uuid.uuid4(), email=email, password_hash=password_hash, full_name=full_name
            )
            users.add(user)
            await session.flush()  # the audit row refers to the user: insert the user first
            audit.record(session, action="auth.signed_up", client=client, actor_user_id=user.id)
            token = issue_token(session, user.id, TokenPurpose.VERIFY_EMAIL, settings, now)
    except IntegrityError as error:
        if not is_unique_violation(error, "uq_users_email"):
            raise  # any other integrity problem is a bug, never "email taken"
        # The same email signed up concurrently, or a deleted account still holds it.
        return None
    return notifications.verify_email(
        email, token, app_url=settings.email.app_url, ttl=settings.auth.verify_email_ttl
    )


def issue_token(
    session: AsyncSession, user_id: UUID, purpose: TokenPurpose, settings: Settings, now: datetime
) -> str:
    """A new one-time token for the user (only its hash is stored); give it by email."""
    ttl = (
        settings.auth.verify_email_ttl
        if purpose is TokenPurpose.VERIFY_EMAIL
        else settings.auth.password_reset_ttl
    )
    token = new_opaque_token()
    OneTimeTokenRepository(session).add(
        OneTimeToken(
            user_id=user_id,
            purpose=purpose,
            token_hash=hash_token(token),
            created_at=now,
            expires_at=now + ttl,
        )
    )
    return token


class LimitCheck(Protocol):
    """The request's rate limit, for policies that need the email (login). Raises when the
    request is over a limit (ADR-0008)."""

    async def check(self, *, email: str | None = None) -> None: ...

    async def succeeded(self, *, email: str | None = None) -> None:
        """The attempt was legitimate: policies that count failures only give it back."""


async def login(
    session: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
    client: ClientInfo,
    now: datetime,
    limits: LimitCheck,
) -> IssuedTokens:
    await limits.check(email=email)  # before any database or password work
    user = await user_by_email(session, email)
    await end_read(session)  # no pool connection is held while Argon2 runs
    if user is None:
        await verify_dummy_password(password)
        await _record_unknown_email(session, email, client)
        raise InvalidCredentials
    if not await verify_password(user.password_hash, password, anonymous=True):
        await count_failed_login(session, settings.auth, user.id, client, now, LOGIN_FAILED)
        raise InvalidCredentials
    verified = Verified(hash=user.password_hash, rehash=None)
    # The upgrade hash runs only for an account that can log in: on a locked or disabled
    # one it would make a right guess slower than a wrong one (a timing oracle, audit run 2).
    if can_log_in(user, now, settings.auth) and password_needs_rehash(user.password_hash):
        rehash = await hash_password(password, anonymous=True)
        verified = Verified(hash=user.password_hash, rehash=rehash)
    tokens = await _complete_login(session, settings, user.id, verified, client, now)
    if tokens is None:  # raised after the commit, so the "refused" audit entry is kept
        raise InvalidCredentials
    await limits.succeeded(email=email)
    return tokens


async def _complete_login(
    session: AsyncSession,
    settings: Settings,
    user_id: UUID,
    verified: Verified,
    client: ClientInfo,
    now: datetime,
) -> IssuedTokens | None:
    """Re-check the user under the row lock, then start the session. None if the account
    can't log in now: locked or disabled meanwhile, or the password changed meanwhile (the
    password that was checked is no longer the account's password)."""
    async with transaction(session):
        user = await lock_user(session, user_id)
        if (
            user is None
            or not can_log_in(user, now, settings.auth)
            or user.password_hash != verified.hash
        ):
            actor = user_id if user is not None else None  # a removed user can't be referenced
            audit.record(session, action="auth.login_refused", client=client, actor_user_id=actor)
            return None
        _mark_login(user, now, verified.rehash)
        await _apply_session_strategy(session, settings.auth, user.id, client, now)
        tokens = _start_session(session, settings, user.id, client, now)
        audit.record(session, action="auth.logged_in", client=client, actor_user_id=user.id)
    return tokens


async def _record_unknown_email(session: AsyncSession, email: str, client: ClientInfo) -> None:
    """Failed logins for addresses with no account, masked, so credential stuffing shows in
    the audit log (step 3 review round 2, L12). A write, like a known account's failure."""
    async with transaction(session):
        audit.record(
            session,
            action="auth.login_failed_unknown_email",
            client=client,
            details={"email": mask_email(email)},
        )


async def user_by_email(session: AsyncSession, email: str) -> User | None:
    try:
        return await UserRepository(session).get_by_email(normalize_email(email))
    except InvalidEmail:  # not an address: no such account (no different error to probe)
        return None


def is_locked(user: User, now: datetime) -> bool:
    return user.locked_until is not None and user.locked_until > now


def is_active(user: User) -> bool:
    return user.status == UserStatus.ACTIVE and user.deleted_at is None


def can_log_in(user: User, now: datetime, settings: AuthSettings) -> bool:
    """Active, not deleted, not locked and, if required, verified: what a login requires.
    An unverified account is refused like a wrong password, so signing up with someone's
    email and then logging in reveals nothing (step 3 review round 2, M3)."""
    verified = user.email_verified or not settings.require_verified_email
    return is_active(user) and not is_locked(user, now) and verified


def _mark_login(user: User, now: datetime, new_hash: str | None) -> None:
    user.failed_login_count = 0
    user.failed_login_window_start = None
    user.locked_until = None
    user.last_login_at = now
    if new_hash is not None:  # parameters were raised since this hash was made
        user.password_hash = new_hash


LOGIN_FAILED = "auth.login_failed"


async def count_failed_login(
    session: AsyncSession,
    policy: AuthSettings,
    user_id: UUID,
    client: ClientInfo,
    now: datetime,
    action: str,
) -> None:
    """Count a wrong password toward the lockout and audit it as `action`."""
    async with transaction(session):
        failures = await UserRepository(session).record_failed_login(
            user_id,
            now=now,
            threshold=policy.lockout_threshold,
            lock_for=timedelta(minutes=policy.lockout_minutes),
        )
        if failures is None:  # the user was removed meanwhile: nothing to count
            return
        details = {"failed_count": failures.count}
        audit.record(
            session,
            action=action,
            client=client,
            actor_user_id=user_id,
            details=details,
        )
        if failures.count == policy.lockout_threshold:
            audit.record(
                session,
                action="auth.account_locked",
                client=client,
                actor_user_id=user_id,
                details=details,
            )


async def _apply_session_strategy(
    session: AsyncSession, policy: AuthSettings, user_id: UUID, client: ClientInfo, now: datetime
) -> None:
    sessions = SessionRepository(session)
    reason = RevokeReason.REPLACED
    if policy.session_strategy == SessionStrategy.REPLACE_ALL:
        await sessions.revoke_all(user_id=user_id, reason=reason, now=now)
    elif policy.session_strategy == SessionStrategy.LIMIT_SESSIONS:
        for family_id in await sessions.oldest_active_families(
            user_id=user_id, now=now, keep=policy.max_sessions - 1
        ):
            await sessions.revoke_family(
                user_id=user_id, family_id=family_id, reason=reason, now=now
            )
    elif policy.session_strategy == SessionStrategy.REPLACE_SAME_DEVICE and client.user_agent:
        await sessions.revoke_same_device(
            user_id=user_id, user_agent=client.user_agent, reason=reason, now=now
        )


def _start_session(
    session: AsyncSession, settings: Settings, user_id: UUID, client: ClientInfo, now: datetime
) -> IssuedTokens:
    """A new family with its first refresh token."""
    return _add_refresh_token(session, settings, user_id, uuid.uuid4(), now, now, client)


def _add_refresh_token(
    session: AsyncSession,
    settings: Settings,
    user_id: UUID,
    family_id: UUID,
    family_started_at: datetime,
    now: datetime,
    client: ClientInfo,
    reauth: ReauthCounters | None = None,
) -> IssuedTokens:
    """Store the next refresh token of a family and issue both tokens. Both tokens' lives
    are capped by the family's maximum age; the re-entry budget carries over a rotation."""
    policy = settings.auth
    max_end = family_started_at + policy.session_max_age
    expires_at = min(now + policy.refresh_ttl, max_end)
    refresh = new_opaque_token()
    SessionRepository(session).add(
        UserSession(
            id=uuid.uuid4(),
            user_id=user_id,
            family_id=family_id,
            family_started_at=family_started_at,
            # This instance's clock may be a little behind the one that started the family;
            # never record the row as older than its family (CHECK family_started_first).
            created_at=max(now, family_started_at),
            token_hash=hash_token(refresh),
            expires_at=expires_at,
            last_used_at=now,
            ip=client.ip,
            user_agent=client.user_agent,
            reauth_failures=reauth.failures if reauth else 0,
            reauth_pending=reauth.pending if reauth else 0,
            reauth_reserved_at=reauth.reserved_at if reauth else None,
        )
    )
    access, claims = issue_access_token(
        settings.jwt, user_id=user_id, session_id=family_id, now=now, not_after=max_end
    )
    return IssuedTokens(
        access_token=access,
        refresh_token=refresh,
        access_expires_in=int((claims.expires_at - now).total_seconds()),
        refresh_expires_in=int((expires_at - now).total_seconds()),
    )


async def refresh(
    session: AsyncSession,
    settings: Settings,
    *,
    refresh_token: str,
    client: ClientInfo,
    now: datetime,
) -> IssuedTokens:
    """Rotate a refresh token. A token that was already rotated is being replayed (it was
    copied): the whole family is revoked and the attempt audited. Raises `InvalidToken`.

    The owner's row is locked before the token's row is re-read, the same order every
    revocation uses, so a logout or password change never misses the successor token."""
    sessions = SessionRepository(session)
    token_hash = hash_token(refresh_token)
    async with transaction(session):
        found = await sessions.get_by_token_hash(token_hash)
        tokens = None
        if found is not None:
            user = await lock_user(session, found.user_id)
            row = await sessions.get_by_token_hash(token_hash, for_update=True)
            if user is not None and row is not None:
                tokens = await _rotate(session, settings, user, row, client, now)
    if tokens is None:  # raised after the commit, so a reuse revocation is kept
        raise InvalidToken
    return tokens


async def _rotate(
    session: AsyncSession,
    settings: Settings,
    user: User,
    row: UserSession,
    client: ClientInfo,
    now: datetime,
) -> IssuedTokens | None:
    sessions = SessionRepository(session)
    if row.revoked_reason == RevokeReason.ROTATED:
        await sessions.revoke_family(
            user_id=row.user_id,
            family_id=row.family_id,
            reason=RevokeReason.REUSE_DETECTED,
            now=now,
        )
        audit.record(
            session,
            action="auth.refresh_token_reused",
            client=client,
            actor_user_id=row.user_id,
            target=("session", row.family_id),
        )
        return None
    max_age_end = row.family_started_at + settings.auth.session_max_age
    if row.revoked_at is not None or row.expires_at <= now or max_age_end <= now:
        return None
    if user.deleted_at is not None or user.status != UserStatus.ACTIVE:
        return None
    await sessions.revoke_family(
        user_id=row.user_id, family_id=row.family_id, reason=RevokeReason.ROTATED, now=now
    )
    return _add_refresh_token(
        session,
        settings,
        row.user_id,
        row.family_id,
        row.family_started_at,
        now,
        client,
        reauth=ReauthCounters(row.reauth_failures, row.reauth_pending, row.reauth_reserved_at),
    )


async def lock_user(session: AsyncSession, user_id: UUID) -> User | None:
    """Take the per-user lock every session or credential change takes first (the only
    entry point). Returns the row deleted or not: callers check what they need."""
    return await UserRepository(session).get_for_update(user_id)


REAUTH_FAILED = "auth.reauth_failed"
REAUTH_REFUSED = "auth.reauth_refused"


class ReauthBusy(Conflict):
    default_code = "auth.reauth_busy"
    default_detail = "Another password check for this session is still running. Try again."


Refusal = InvalidCredentials | InvalidToken | ReauthBusy
REAUTH_BUSY = ReauthBusy.default_code


async def verify_current_password(
    session: AsyncSession,
    settings: Settings,
    current: CurrentUser,
    password: str | None,
    *,
    client: ClientInfo,
    now: datetime,
    failed_action: str = REAUTH_FAILED,
    refused_action: str = REAUTH_REFUSED,
) -> str:
    """Re-authentication of a signed-in user (ADR-0012). Each session may have at most
    `AUTH__REAUTH_MAX_FAILURES` wrong re-entries recorded plus checks still running; a check
    reserves its slot under the user lock *before* Argon2 runs, so parallel guesses can't
    exceed the budget. Recorded wrong passwords that use up the budget end the session (the
    thief's, never the owner's account); a full budget with checks still running answers
    409 `auth.reauth_busy` instead. The account lockout is for anonymous logins only.
    Returns the stored hash that was verified: the caller re-checks it under the user lock
    with `lock_and_recheck` before writing (which also releases the slot)."""
    if not password:
        raise CurrentPasswordRequired
    stored_hash = current.user.password_hash
    refusal = await _reserve_reauth(session, settings.auth, current, client, now, refused_action)
    if refusal is not None:
        raise refusal
    # The reservation committed: no pool connection is held while Argon2 runs.
    if not await verify_password(stored_hash, password):
        await _reauth_failed(session, settings.auth, current, client, now, failed_action)
        raise InvalidCredentials
    return stored_hash


async def _reserve_reauth(
    session: AsyncSession,
    policy: AuthSettings,
    current: CurrentUser,
    client: ClientInfo,
    now: datetime,
    refused_action: str,
) -> Refusal | None:
    async with transaction(session):
        user = await lock_user(session, current.user.id)
        refusal: Refusal | None = InvalidCredentials()
        if user is not None and is_active(user):
            refusal = await _take_slot(session, policy, user.id, current.session_id, client, now)
        if refusal is not None:
            actor = user.id if user is not None else None
            action = REAUTH_BUSY if isinstance(refusal, ReauthBusy) else refused_action
            audit.record(session, action=action, client=client, actor_user_id=actor)
    return refusal


async def _take_slot(
    session: AsyncSession,
    policy: AuthSettings,
    user_id: UUID,
    family_id: UUID,
    client: ClientInfo,
    now: datetime,
) -> Refusal | None:
    """Under the user lock: reserve one re-entry for the session, or say why not."""
    sessions = SessionRepository(session)
    counters = await sessions.reauth_counters(user_id=user_id, family_id=family_id, now=now)
    if counters is None:
        return InvalidToken()  # the session is over (ended or expired): nothing to end
    failures, pending = counters.failures, counters.pending
    stale = counters.reserved_at is None or now - counters.reserved_at >= timedelta(
        seconds=policy.reauth_pending_timeout_seconds
    )
    if pending and stale:  # checks that never reported back (cancelled, crashed): failed
        failures, pending = failures + pending, 0
    if failures >= policy.reauth_max_failures:
        await _end_for_reauth_failures(session, user_id, family_id, client, now)
        return InvalidToken()
    if failures + pending >= policy.reauth_max_failures:
        return ReauthBusy()  # the last slots are taken by checks still running
    await sessions.reserve_reauth(
        user_id=user_id, family_id=family_id, now=now, failures=failures, pending=pending
    )
    return None


async def _end_for_reauth_failures(
    session: AsyncSession, user_id: UUID, family_id: UUID, client: ClientInfo, now: datetime
) -> None:
    """End a session whose re-entry budget is used up by wrong passwords."""
    ended = await SessionRepository(session).revoke_family(
        user_id=user_id, family_id=family_id, reason=RevokeReason.REAUTH_FAILED, now=now
    )
    if ended:
        audit.record(
            session,
            action="auth.session_ended_after_reauth_failures",
            client=client,
            actor_user_id=user_id,
            target=("session", family_id),
        )


async def _reauth_failed(
    session: AsyncSession,
    policy: AuthSettings,
    current: CurrentUser,
    client: ClientInfo,
    now: datetime,
    failed_action: str,
) -> None:
    """A wrong password re-entered: recorded and audited; once the recorded failures use up
    the budget, this session ends."""
    async with transaction(session):
        user = await lock_user(session, current.user.id)
        if user is None:
            return
        counters = await SessionRepository(session).release_reauth(
            user_id=user.id, family_id=current.session_id, now=now, outcome=ReauthOutcome.WRONG
        )
        failures = counters.failures if counters is not None else None
        audit.record(
            session,
            action=failed_action,
            client=client,
            actor_user_id=user.id,
            details={"failures": failures},
        )
        if failures is not None and failures >= policy.reauth_max_failures:
            await _end_for_reauth_failures(session, user.id, current.session_id, client, now)


@asynccontextmanager
async def reentry_write(
    session: AsyncSession, current: CurrentUser, verified_hash: str | None, now: datetime
) -> AsyncIterator[None]:
    """The write after a re-entry, as one `transaction`. If it fails before the outer
    commit (in the block, or when the savepoint closes and writes the block's changes), the
    rollback also undoes `lock_and_recheck`'s release, so the slot would stay taken and
    later count as a wrong password (review rounds 8 M1, 9 H1): it is freed again in a
    separate unit of work, then the error is re-raised. A failing outer *commit* is not
    freed again: the release may have been applied, and a second one could free another
    check's slot; that slot (if any) expires after `AUTH__REAUTH_PENDING_TIMEOUT_SECONDS`,
    as does a cancelled task's."""
    ids = (current.user.id, current.session_id)  # read now: a rollback may expire the user
    unit: UnitOfWork | None = None
    try:
        async with transaction(session) as unit:
            yield
    except Exception:  # re-raised unchanged below
        # Free unless the outer commit was reached (it may have applied the release); this
        # includes failing to enter the unit of work at all (round 10, L1).
        reached_commit = unit is not None and unit.committing
        if verified_hash is not None and not reached_commit:
            await free_reauth_slot(session, *ids, now)
        raise


async def free_reauth_slot(
    session: AsyncSession, user_id: UUID, family_id: UUID, now: datetime
) -> None:
    """Free a re-entry slot whose check succeeded but whose write never happened."""
    try:
        async with transaction(session):
            await lock_user(session, user_id)
            await SessionRepository(session).release_reauth(
                user_id=user_id, family_id=family_id, now=now, outcome=ReauthOutcome.REFUSED
            )
    except Exception as error:  # never replace the caller's error; the timeout frees it
        log.warning(
            "freeing a re-entry slot failed",
            error=type(error).__name__,
            user_id=str(user_id),
            session_id=str(family_id),
        )


async def lock_and_recheck(
    session: AsyncSession, current: CurrentUser, verified_hash: str | None, now: datetime
) -> tuple[User | None, Refusal | None]:
    """Take the user lock; if a password was re-entered (`verified_hash`), re-check under
    it what may have changed while Argon2 ran: the account still active, the password still
    the one verified, the caller's session still live. The reserved slot is released either
    way; on success the recorded failures are cleared. Call inside the write's
    `transaction`."""
    user = await lock_user(session, current.user.id)
    if verified_hash is None:
        return user, None
    unchanged = user is not None and is_active(user) and user.password_hash == verified_hash
    counters = await SessionRepository(session).release_reauth(
        user_id=current.user.id,
        family_id=current.session_id,
        now=now,
        outcome=ReauthOutcome.RIGHT if unchanged else ReauthOutcome.REFUSED,
    )
    if not unchanged:
        return user, InvalidCredentials()
    return user, None if counters is not None else InvalidToken()


async def logout(
    session: AsyncSession,
    settings: Settings,
    current: CurrentUser,
    *,
    everywhere: bool,
    current_password: str | None,
    client: ClientInfo,
    now: datetime,
) -> None:
    """End this session (its whole family), or every session of the user. Ending every
    session needs the current password again when `AUTH__REAUTH_TO_END_SESSIONS` is on."""
    verified = None
    if everywhere and settings.auth.reauth_to_end_sessions:
        verified = await verify_current_password(
            session, settings, current, current_password, client=client, now=now
        )
    sessions = SessionRepository(session)
    user_id = current.user.id
    async with reentry_write(session, current, verified, now):
        _, refusal = await lock_and_recheck(session, current, verified, now)
        if refusal is None and everywhere:
            await sessions.revoke_all(user_id=user_id, reason=RevokeReason.LOGOUT_ALL, now=now)
        elif refusal is None:
            await sessions.revoke_family(
                user_id=user_id, family_id=current.session_id, reason=RevokeReason.LOGOUT, now=now
            )
        action = "auth.logged_out_everywhere" if everywhere else "auth.logged_out"
        audit.record(
            session,
            action=REAUTH_REFUSED if refusal else action,
            client=client,
            actor_user_id=user_id,
        )
    if refusal is not None:  # raised after the commit, so the refusal stays audited
        raise refusal
