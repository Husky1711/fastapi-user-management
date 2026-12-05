"""Step 5: the organization lock. Two owners demoting each other at the same moment must
not leave the organization without an owner."""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.client import ClientInfo
from app.core.errors import Conflict
from app.models import AuditLog, Membership, Organization, Role, User
from app.services import organizations
from app.services.auth import CurrentUser
from tests.db import AUDIT_RETENTION, SERVICES
from tests.factories import new_membership, new_org, new_user

pytestmark = SERVICES


@pytest.fixture
async def two_owners(db_engine: AsyncEngine) -> AsyncIterator[tuple[uuid.UUID, list[User]]]:
    """An organization with two owners, committed for real (two connections race)."""
    org, users = new_org(), [new_user(), new_user()]
    async with AsyncSession(db_engine, expire_on_commit=False) as session, session.begin():
        owner = (
            await session.execute(
                select(Role).where(Role.organization_id.is_(None), Role.key == "owner")
            )
        ).scalar_one()
        session.add_all([org, *users])
        await session.flush()
        session.add_all([new_membership(user, org, owner) for user in users])
    try:
        yield org.id, users
    finally:
        async with AsyncSession(db_engine) as session, session.begin():
            await session.execute(AUDIT_RETENTION)
            await session.execute(delete(AuditLog).where(AuditLog.organization_id == org.id))
            await session.execute(delete(Organization).where(Organization.id == org.id))
            await session.execute(delete(User).where(User.id.in_([user.id for user in users])))


async def test_s5_5_01_two_owners_demoting_each_other_leave_one_owner(
    db_engine: AsyncEngine, two_owners: tuple[uuid.UUID, list[User]]
) -> None:
    org_id, users = two_owners
    async with AsyncSession(db_engine) as reader:
        admin = (
            await reader.execute(
                select(Role.id).where(Role.organization_id.is_(None), Role.key == "admin")
            )
        ).scalar_one()

    async def demote(actor: User, target: User) -> object:
        async with AsyncSession(db_engine, expire_on_commit=False) as session:
            context = await organizations.org_context(
                session, CurrentUser(actor, uuid.uuid4()), org_id
            )
            try:
                await organizations.change_role(
                    session,
                    context,
                    user_id=target.id,
                    role_id=admin,
                    client=ClientInfo(None, None),
                )
            except Conflict as error:
                return error.code
            return "done"

    results = await asyncio.gather(demote(users[0], users[1]), demote(users[1], users[0]))
    assert sorted(map(str, results)) == ["done", "org.last_owner"]
    async with AsyncSession(db_engine) as session:
        owners = await session.execute(
            select(Membership)
            .join(Role)
            .where(Membership.organization_id == org_id, Role.key == "owner")
        )
        assert len(owners.scalars().all()) == 1
