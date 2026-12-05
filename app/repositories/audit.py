from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, select

from app.core.pagination import PaginationParams
from app.models import AuditLog
from app.repositories.base import Repository, Slice


@dataclass(frozen=True, slots=True)
class AuditFilters:
    action: str | None = None
    actor_user_id: UUID | None = None
    since: datetime | None = None
    until: datetime | None = None


class AuditRepository(Repository):
    # An entry names its organization (if any) itself; the platform-wide list is for admins.
    unscoped = frozenset({"add", "list_all"})

    def add(self, entry: AuditLog) -> None:
        self.session.add(entry)

    async def list_for_org(
        self, *, organization_id: UUID, filters: AuditFilters, page: PaginationParams
    ) -> Slice[AuditLog]:
        statement = select(AuditLog).where(AuditLog.organization_id == organization_id)
        return await self._page(_filtered(statement, filters), page)

    async def list_all(
        self, filters: AuditFilters, page: PaginationParams, *, organization_id: UUID | None = None
    ) -> Slice[AuditLog]:
        statement = select(AuditLog)
        if organization_id is not None:
            statement = statement.where(AuditLog.organization_id == organization_id)
        return await self._page(_filtered(statement, filters), page)


def _filtered(statement: Select[AuditLog], filters: AuditFilters) -> Select[AuditLog]:
    """Newest first; each filter is served by an index that ends in `created_at`."""
    if filters.action is not None:
        statement = statement.where(AuditLog.action == filters.action)
    if filters.actor_user_id is not None:
        statement = statement.where(AuditLog.actor_user_id == filters.actor_user_id)
    if filters.since is not None:
        statement = statement.where(AuditLog.created_at >= filters.since)
    if filters.until is not None:
        statement = statement.where(AuditLog.created_at < filters.until)
    return statement.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
