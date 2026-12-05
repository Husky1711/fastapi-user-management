from datetime import datetime

from sqlalchemy import delete, select

from app.models import Invitation, OneTimeToken, UserSession
from app.repositories.base import Repository

EXPIRING = (UserSession, OneTimeToken, Invitation)


class MaintenanceRepository(Repository):
    """Housekeeping across every tenant (the `cleanup` command only)."""

    unscoped = frozenset({"delete_expired"})

    async def delete_expired(
        self, model: type[UserSession | OneTimeToken | Invitation], *, before: datetime, batch: int
    ) -> int:
        """Delete up to `batch` rows that expired before `before` (uses each table's
        `expires_at` index); call until it returns less than `batch`."""
        ids = select(model.id).where(model.expires_at < before).limit(batch)
        result = await self.session.execute(delete(model).where(model.id.in_(ids)))
        return int(result.rowcount or 0)  # type: ignore[attr-defined]
