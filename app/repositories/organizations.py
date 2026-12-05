from uuid import UUID

from sqlalchemy import delete, select

from app.models import Organization
from app.repositories.base import Repository


class OrganizationRepository(Repository):
    unscoped = frozenset({"add", "get", "get_by_slug"})  # the tenant itself

    def add(self, organization: Organization) -> None:
        self.session.add(organization)

    async def get(self, organization_id: UUID) -> Organization | None:
        return await self.session.get(Organization, organization_id)

    async def get_by_slug(self, slug: str) -> Organization | None:
        statement = select(Organization).where(Organization.slug == slug)
        return (await self.session.execute(statement)).scalar_one_or_none()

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
