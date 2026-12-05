"""Steps 8 and 9: housekeeping, migration-aware readiness, production guards, route docs,
the append-only audit log."""

import io
import uuid
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app import cli
from app.api.v1 import FEATURE_ROUTERS
from app.core import clock
from app.core.config import DatabaseSettings
from app.infra.database import SchemaBehind, migration_head, ping_database
from app.models import AuditLog, Invitation, OneTimeToken, Organization, User, UserSession
from app.services.maintenance import cleanup
from tests.db import SERVICES, service_database_settings
from tests.factories import (
    add,
    new_invitation,
    new_one_time_token,
    new_org,
    new_session,
    new_user,
    system_role,
)
from tests.helpers import make_settings, strict_settings

pytestmark = SERVICES


async def test_s8_1_01_cleanup_deletes_only_rows_long_past_expiry(db: AsyncSession) -> None:
    now = clock.now()
    old, recent = now - timedelta(days=40), now - timedelta(days=5)
    user, org = new_user(), new_org()
    await add(db, user, org)
    role = await system_role(db, "member")
    rows: list[UserSession | OneTimeToken | Invitation] = []
    for expired in (old, recent):
        created = expired - timedelta(hours=1)
        rows += [
            new_session(user, created_at=created, family_started_at=created, expires_at=expired),
            new_one_time_token(user, created_at=created, expires_at=expired),
            new_invitation(org, role, created_at=created, expires_at=expired),
        ]
    await add(db, *rows)
    deleted = await cleanup(db, now=now, keep=timedelta(days=30))
    assert set(deleted) == {"sessions", "one_time_tokens", "invitations"}
    assert all(count >= 1 for count in deleted.values())
    for model in (UserSession, OneTimeToken, Invitation):
        left = await db.execute(select(model.expires_at).where(model.id.in_([r.id for r in rows])))
        assert sorted(left.scalars()) == [recent]  # the recent one stays


async def test_s8_1_02_the_cleanup_command_reports_what_it_deleted() -> None:
    out, err = io.StringIO(), io.StringIO()
    settings = make_settings(database=service_database_settings())
    code = await cli.run(
        ["cleanup", "--keep-days", "30"], stdin=io.StringIO(), out=out, err=err, settings=settings
    )
    assert (code, err.getvalue()) == (0, "")
    assert out.getvalue().startswith("Deleted ")
    assert "sessions" in out.getvalue()


async def test_s8_1_03_cleanup_refuses_a_bad_keep_value() -> None:
    err = io.StringIO()
    code = await cli.run(
        ["cleanup", "--keep-days", "0"], stdin=io.StringIO(), out=io.StringIO(), err=err
    )
    assert code == 2


async def test_s8_2_01_readiness_needs_the_database_at_the_codes_migration_head(
    db_engine: AsyncEngine,
) -> None:
    await ping_database(db_engine, migration_head())  # the test database is migrated
    with pytest.raises(SchemaBehind):
        await ping_database(db_engine, "9999")


def test_s8_3_01_strict_environments_refuse_statement_logging() -> None:
    noisy = strict_settings(
        database=DatabaseSettings(url=strict_settings().database.url, echo=True)
    )
    assert "DATABASE__ECHO must be false (it logs every statement)" in noisy.safety_problems()


def test_s8_4_01_every_route_declares_its_response_and_documents_its_errors() -> None:
    for router in FEATURE_ROUTERS:
        for route in router.routes:
            assert isinstance(route, APIRoute)
            name = f"{sorted(route.methods or ())} {route.path}"
            assert route.response_model is not None or route.status_code == 204, name
            assert 429 in route.responses or 429 in router.responses, name  # rate limited
            assert route.summary, name


async def test_s9_1_01_audit_entries_cant_be_changed_or_deleted(db: AsyncSession) -> None:
    """Migration 0006: only the foreign keys' SET NULL may touch an entry."""
    user, org = new_user(), new_org()
    await add(db, user, org)
    entry = AuditLog(action="test.entry", actor_user_id=user.id, organization_id=org.id)
    await add(db, entry)
    for statement in (
        update(AuditLog).where(AuditLog.id == entry.id).values(action="test.forged"),
        update(AuditLog).where(AuditLog.id == entry.id).values(actor_user_id=uuid.uuid4()),
        delete(AuditLog).where(AuditLog.id == entry.id),
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            async with db.begin_nested():
                await db.execute(statement)
    async with db.begin_nested():  # deleting the org and the user blanks their ids
        await db.execute(delete(Organization).where(Organization.id == org.id))
        await db.execute(delete(User).where(User.id == user.id))
    db.expunge_all()
    kept = (await db.execute(select(AuditLog).where(AuditLog.id == entry.id))).scalar_one()
    assert (kept.action, kept.actor_user_id, kept.organization_id) == ("test.entry", None, None)
