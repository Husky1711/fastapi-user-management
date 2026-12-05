from uuid import UUID

from sqlalchemy import delete, select

from app.core.pagination import PaginationParams
from app.models import Organization, OrganizationStatus
from app.repositories.base import Repository, Slice


class OrganizationRepository(Repository):
    unscoped = frozenset({"add", "get", "get_by_slug", "search"})  # the tenants themselves

    def add(self, organization: Organization) -> None:
        self.session.add(organization)

    async def get(self, organization_id: UUID) -> Organization | None:
        return await self.session.get(Organization, organization_id)

    async def get_by_slug(self, slug: str) -> Organization | None:
        statement = select(Organization).where(Organization.slug == slug)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def search(
        self, *, slug_prefix: str | None, status: OrganizationStatus | None, page: PaginationParams
    ) -> Slice[Organization]:
        """Platform admin list, oldest first; the prefix search uses the slug's index."""
        statement = select(Organization).order_by(Organization.created_at, Organization.id)
        if slug_prefix:
            statement = statement.where(
                Organization.slug >= slug_prefix, Organization.slug < slug_prefix + "\U0010ffff"
            )
        if status is not None:
            statement = statement.where(Organization.status == status)
        return await self._page(statement, page)

    async def lock(self, *, organization_id: UUID) -> Organization | None:
        """The organization, locked until the transaction ends: every change to its members
        or roles takes this lock first, so rules like "keep one owner" can't race."""
        statement = (
            select(Organization)
            .where(Organization.id == organization_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def delete(self, *, organization_id: UUID) -> None:
        """Memberships, custom roles and invitations go with it (ON DELETE CASCADE)."""
        await self.session.execute(delete(Organization).where(Organization.id == organization_id))
