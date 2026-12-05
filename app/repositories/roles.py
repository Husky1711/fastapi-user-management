from uuid import UUID

from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.orm import selectinload

from app.models import Permission, Role, role_permissions
from app.repositories.base import Repository


def _visible_to(organization_id: UUID) -> ColumnElement[bool]:
    """System roles plus the organization's own roles."""
    return or_(Role.organization_id == organization_id, Role.organization_id.is_(None))


class RoleRepository(Repository):
    """Roles visible to an organization: the system roles plus its own custom roles."""

    unscoped = frozenset({"add", "permissions"})  # insert; the permission catalogue

    def add(self, role: Role) -> None:
        self.session.add(role)

    async def get_for_org(self, *, organization_id: UUID, key: str) -> Role | None:
        """The org's own role with this key, otherwise the system role with this key."""
        statement = (
            select(Role)
            .where(
                Role.key == key,
                _visible_to(organization_id),
            )
            .order_by(Role.organization_id.is_(None))  # false (own role) sorts first
            .limit(1)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_for_org(self, *, organization_id: UUID) -> list[Role]:
        """Bounded by design: system roles plus the org's custom roles (a handful)."""
        statement = (
            select(Role)
            .where(_visible_to(organization_id))
            .options(selectinload(Role.permissions))
            .order_by(Role.organization_id.is_not(None), Role.key)
        )
        return list((await self.session.execute(statement)).scalars())

    async def get(self, *, organization_id: UUID, role_id: UUID) -> Role | None:
        """A role visible to this org (a system role or its own), with its permissions."""
        statement = (
            select(Role)
            .where(Role.id == role_id, _visible_to(organization_id))
            .options(selectinload(Role.permissions))
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def count_custom(self, *, organization_id: UUID) -> int:
        statement = select(func.count()).where(Role.organization_id == organization_id)
        return int((await self.session.execute(statement)).scalar_one())

    async def delete(self, *, organization_id: UUID, role_id: UUID) -> None:
        """Only the org's own roles; a role still given to someone is refused by the database
        (memberships and invitations reference it ON DELETE RESTRICT)."""
        await self.session.execute(
            delete(Role).where(Role.id == role_id, Role.organization_id == organization_id)
        )

    async def permissions(self, keys: frozenset[str]) -> list[Permission]:
        statement = select(Permission).where(Permission.key.in_(keys)).order_by(Permission.key)
        return list((await self.session.execute(statement)).scalars())

    async def permission_keys(self, *, organization_id: UUID, role_id: UUID) -> frozenset[str]:
        """Permissions of a role visible to this org; empty for another org's role."""
        statement = (
            select(role_permissions.c.permission_key)
            .join(Role, Role.id == role_permissions.c.role_id)
            .where(Role.id == role_id, _visible_to(organization_id))
        )
        return frozenset((await self.session.execute(statement)).scalars())
