"""Refresh-token sessions. Every query is scoped by the owning user (sessions are not tenant
data), so one user can never read or revoke another user's sessions."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, cast
from uuid import UUID

from sqlalchemy import ColumnElement, CursorResult, Row, func, select, update

from app.core.pagination import PaginationParams
from app.models import RevokeReason, UserSession
from app.repositories.base import Repository, Slice


def _active(now: datetime) -> ColumnElement[bool]:
    return (UserSession.revoked_at.is_(None)) & (UserSession.expires_at > now)


class ReauthOutcome(Enum):
    WRONG = "wrong"  # wrong password: one more recorded failure
    RIGHT = "right"  # right password: failures cleared
    REFUSED = "refused"  # the write was refused after the check: only the slot is freed


@dataclass(frozen=True, slots=True)
class ReauthCounters:
    failures: int
    pending: int
    reserved_at: datetime | None


_COUNTER_COLUMNS = (
    UserSession.reauth_failures,
    UserSession.reauth_pending,
    UserSession.reauth_reserved_at,
)


def _counters(row: Row[tuple[int, int, datetime | None]] | None) -> ReauthCounters | None:
    return None if row is None else ReauthCounters(row[0], row[1], row[2])


class SessionRepository(Repository):
    # User-scoped, not organization-scoped (2.5-11 still checks the declaration).
    unscoped = frozenset(
        {
            "add",
            "get_by_token_hash",
            "active_in_family",
            "list_active",
            "revoke_family",
            "revoke_all",
            "revoke_same_device",
            "oldest_active_families",
            "reauth_counters",
            "reserve_reauth",
            "release_reauth",
        }
    )

    def add(self, session: UserSession) -> None:
        self.session.add(session)

    async def get_by_token_hash(
        self, token_hash: bytes, *, for_update: bool = False
    ) -> UserSession | None:
        """Any row with this hash, revoked or not (a revoked `rotated` row means reuse)."""
        statement = select(UserSession).where(UserSession.token_hash == token_hash)
        if for_update:  # and re-read: a concurrent refresh may have just rotated it
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def active_in_family(
        self, *, user_id: UUID, family_id: UUID, now: datetime
    ) -> UserSession | None:
        statement = select(UserSession).where(
            UserSession.user_id == user_id, UserSession.family_id == family_id, _active(now)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_active(
        self, *, user_id: UUID, now: datetime, page: PaginationParams
    ) -> Slice[UserSession]:
        statement = (
            select(UserSession)
            .where(UserSession.user_id == user_id, _active(now))
            .order_by(UserSession.family_started_at.desc(), UserSession.id)
        )
        return await self._page(statement, page)

    async def oldest_active_families(
        self, *, user_id: UUID, now: datetime, keep: int
    ) -> list[UUID]:
        """Families beyond the newest `keep`, oldest first (for `limit_sessions`)."""
        statement = (
            select(UserSession.family_id)
            .where(UserSession.user_id == user_id, _active(now))
            .order_by(UserSession.family_started_at.desc(), UserSession.id)
            .offset(keep)
        )
        return list((await self.session.execute(statement)).scalars())

    async def revoke_family(
        self, *, user_id: UUID, family_id: UUID, reason: RevokeReason, now: datetime
    ) -> int:
        return await self._revoke(
            reason, now, UserSession.user_id == user_id, UserSession.family_id == family_id
        )

    async def revoke_all(
        self,
        *,
        user_id: UUID,
        reason: RevokeReason,
        now: datetime,
        except_family: UUID | None = None,
    ) -> int:
        conditions = [UserSession.user_id == user_id]
        if except_family is not None:
            conditions.append(UserSession.family_id != except_family)
        return await self._revoke(reason, now, *conditions)

    async def revoke_same_device(
        self, *, user_id: UUID, user_agent: str, reason: RevokeReason, now: datetime
    ) -> int:
        return await self._revoke(
            reason, now, UserSession.user_id == user_id, UserSession.user_agent == user_agent
        )

    async def reauth_counters(
        self, *, user_id: UUID, family_id: UUID, now: datetime
    ) -> ReauthCounters | None:
        """The live session's re-entry counters, read fresh (None if the session is over)."""
        statement = select(*_COUNTER_COLUMNS).where(
            UserSession.user_id == user_id, UserSession.family_id == family_id, _active(now)
        )
        return _counters((await self.session.execute(statement)).one_or_none())

    async def reserve_reauth(
        self, *, user_id: UUID, family_id: UUID, now: datetime, failures: int, pending: int
    ) -> None:
        """Record a new reservation (counters already decided by the caller under the lock).
        `reauth_reserved_at` never moves back, even if this request's `now` is older than a
        reservation made while it waited for the lock (GREATEST ignores NULL)."""
        newest = func.greatest(UserSession.reauth_reserved_at, now)
        values = {"reauth_failures": failures, "reauth_pending": pending + 1}
        await self._set_reauth(user_id, family_id, now, {**values, "reauth_reserved_at": newest})

    async def release_reauth(
        self, *, user_id: UUID, family_id: UUID, now: datetime, outcome: ReauthOutcome
    ) -> ReauthCounters | None:
        """A reserved check reported back: free its slot; a wrong password adds a failure,
        a right one clears them. The new counters, or None if the session is over."""
        values: dict[str, Any] = {  # Any: SQL expressions on the counters
            "reauth_pending": func.greatest(UserSession.reauth_pending - 1, 0)
        }
        if outcome is ReauthOutcome.WRONG:
            values["reauth_failures"] = UserSession.reauth_failures + 1
        elif outcome is ReauthOutcome.RIGHT:
            values["reauth_failures"] = 0
        return await self._set_reauth(user_id, family_id, now, values)

    async def _set_reauth(
        self, user_id: UUID, family_id: UUID, now: datetime, values: Mapping[str, Any]
    ) -> ReauthCounters | None:
        statement = (
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.family_id == family_id, _active(now))
            .values(**values)
            .returning(*_COUNTER_COLUMNS)
            .execution_options(synchronize_session=False)
        )
        return _counters((await self.session.execute(statement)).one_or_none())

    async def _revoke(
        self, reason: RevokeReason, now: datetime, *conditions: ColumnElement[bool]
    ) -> int:
        """One bulk UPDATE; rows already revoked keep their first reason."""
        statement = (
            update(UserSession)
            .where(UserSession.revoked_at.is_(None), *conditions)
            .values(revoked_at=now, revoked_reason=reason)
            .execution_options(synchronize_session=False)
        )
        # Any: an UPDATE without RETURNING has no rows to type; only rowcount is read.
        result = cast("CursorResult[Any]", await self.session.execute(statement))
        return result.rowcount
