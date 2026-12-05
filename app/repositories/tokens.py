from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, select, update

from app.models import OneTimeToken, TokenPurpose
from app.repositories.base import Repository


class OneTimeTokenRepository(Repository):
    """Email verification and password reset tokens; stored only as hashes."""

    unscoped = frozenset({"add", "find", "lock", "invalidate"})  # a user's own tokens

    def add(self, token: OneTimeToken) -> None:
        self.session.add(token)

    async def find(
        self, token_hash: bytes, purpose: TokenPurpose, *, now: datetime
    ) -> OneTimeToken | None:
        """An unused, unexpired token (read only: to refuse a bad one before slow work)."""
        return (await self.session.execute(_usable(token_hash, purpose, now))).scalar_one_or_none()

    async def lock(
        self, token_hash: bytes, purpose: TokenPurpose, *, now: datetime
    ) -> OneTimeToken | None:
        """The same, locked: two requests with one token can't both use it."""
        statement = _usable(token_hash, purpose, now).with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def invalidate(self, *, user_id: UUID, purpose: TokenPurpose, now: datetime) -> None:
        """Every unused token of this purpose: only the newest link works."""
        await self.session.execute(
            update(OneTimeToken)
            .where(
                OneTimeToken.user_id == user_id,
                OneTimeToken.purpose == purpose,
                OneTimeToken.used_at.is_(None),
            )
            .values(used_at=now)
        )


def _usable(token_hash: bytes, purpose: TokenPurpose, now: datetime) -> Select[OneTimeToken]:
    return select(OneTimeToken).where(
        OneTimeToken.token_hash == token_hash,
        OneTimeToken.purpose == purpose,
        OneTimeToken.used_at.is_(None),
        OneTimeToken.expires_at > now,
    )
