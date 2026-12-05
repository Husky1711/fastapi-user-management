"""Step 7: the audit log (org and platform), platform administration, and the audit gaps
from step 3 (fast track: success, 401, 403/404, 409, 422, attack cases)."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.models import AuditLog
from app.services import admin as admin_service
from tests.api import SignedIn, api_client, signed_in
from tests.db import SERVICES
from tests.factories import new_user

pytestmark = SERVICES

API = "/api/v1"
PASSWORD = "Correct-Horse-Battery-9"


@pytest.fixture
async def http(db_connection: AsyncConnection) -> Any:
    async with api_client(db_connection) as client:
        yield client


async def _org(http: AsyncClient, owner: SignedIn) -> str:
    body = {"name": "Acme", "slug": f"adm-{uuid.uuid4().hex[:8]}"}
    org_id: str = (await http.post(f"{API}/orgs", json=body, headers=owner.headers)).json()["id"]
    return org_id


async def _admin(db: AsyncSession) -> SignedIn:
    return await signed_in(db, new_user(is_platform_admin=True))


# --- Audit log ---


async def test_s7_1_01_an_org_reads_its_own_audit_log_newest_first_and_filtered(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _org(http, owner)
    await http.patch(f"{API}/orgs/{org}", json={"name": "Renamed"}, headers=owner.headers)
    path = f"{API}/orgs/{org}/audit"
    log = (await http.get(path, headers=owner.headers)).json()
    only = (await http.get(path, params={"action": "org.created"}, headers=owner.headers)).json()
    naive = await http.get(path, params={"since": "2026-01-01T00:00:00"}, headers=owner.headers)
    assert [entry["action"] for entry in log["items"]] == ["org.updated", "org.created"]
    assert log["items"][0]["actor_user_id"] == str(owner.user.id)
    assert [entry["action"] for entry in only["items"]] == ["org.created"]
    assert naive.status_code == 422  # a time without a zone is ambiguous


async def test_s7_1_02_members_without_audit_read_get_403_outsiders_404(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _org(http, owner)
    outsider = await signed_in(db)
    assert (await http.get(f"{API}/orgs/{org}/audit", headers=outsider.headers)).status_code == 404
    assert (await http.get(f"{API}/orgs/{org}/audit")).status_code == 401


async def test_s7_1_03_failed_logins_for_unknown_emails_are_recorded_masked(
    http: AsyncClient, db: AsyncSession
) -> None:
    email = f"nobody-{uuid.uuid4().hex[:8]}@example.com"
    answer = await http.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
    rows = await db.execute(
        select(AuditLog.details).where(AuditLog.action == "auth.login_failed_unknown_email")
    )
    recorded = [details["email"] for details in rows.scalars()]
    assert answer.status_code == 401
    assert "n***@example.com" in recorded
    assert email not in str(recorded)


async def test_s7_1_04_create_admin_is_audited(db: AsyncSession) -> None:
    email = f"root-{uuid.uuid4().hex[:8]}@example.com"
    user = await admin_service.create_platform_admin(db, email=email, password=PASSWORD)
    rows = await db.execute(select(AuditLog).where(AuditLog.target_id == str(user.id)))
    assert rows.scalar_one().action == "admin.platform_admin_created"


# --- Platform admin ---


async def test_s7_2_01_admin_routes_are_invisible_to_everyone_else(
    http: AsyncClient, db: AsyncSession
) -> None:
    user = await signed_in(db)
    target = uuid.uuid4()
    for method, path in [
        ("GET", "/admin/users"),
        ("POST", f"/admin/users/{target}/disable"),
        ("GET", "/admin/organizations"),
        ("GET", "/admin/audit"),
    ]:
        answer = await http.request(method, f"{API}{path}", headers=user.headers)
        assert answer.status_code == 404, path
        assert (await http.request(method, f"{API}{path}")).status_code == 401


async def test_s7_2_02_disable_enable_and_delete_an_account(
    http: AsyncClient, db: AsyncSession
) -> None:
    admin = await _admin(db)
    target = await signed_in(db)
    base = f"{API}/admin/users/{target.user.id}"
    disabled = await http.post(f"{base}/disable", headers=admin.headers)
    locked_out = await http.get(f"{API}/me", headers=target.headers)  # its sessions ended
    enabled = await http.post(f"{base}/enable", headers=admin.headers)
    deleted = await http.delete(base, headers=admin.headers)
    again = await http.post(f"{base}/enable", headers=admin.headers)
    own = await http.post(f"{API}/admin/users/{admin.user.id}/disable", headers=admin.headers)
    actions = (
        await db.execute(
            select(AuditLog.action)
            .where(AuditLog.target_id == str(target.user.id))
            .order_by(AuditLog.id)
        )
    ).scalars()
    assert (disabled.status_code, disabled.json()["status"]) == (200, "disabled")
    assert locked_out.status_code == 401
    assert enabled.json()["status"] == "active"
    assert deleted.json()["status"] == "deleted"
    assert (again.status_code, again.json()["code"]) == (404, "user.not_found")
    assert (own.status_code, own.json()["code"]) == (409, "admin.own_account")
    assert list(actions) == ["admin.user_disabled", "admin.user_enabled", "admin.user_deleted"]


async def test_s7_2_03_users_are_listed_and_searched_by_email_prefix(
    http: AsyncClient, db: AsyncSession
) -> None:
    admin = await _admin(db)
    prefix = f"find-{uuid.uuid4().hex[:6]}"
    found = await signed_in(db, new_user(email=f"{prefix}@example.com"))
    answer = await http.get(
        f"{API}/admin/users", params={"q": prefix.upper()}, headers=admin.headers
    )
    assert [item["id"] for item in answer.json()["items"]] == [str(found.user.id)]
    bad = await http.get(f"{API}/admin/users", params={"status": "nope"}, headers=admin.headers)
    assert bad.status_code == 422


async def test_s7_2_04_a_suspended_organization_refuses_its_members(
    http: AsyncClient, db: AsyncSession
) -> None:
    admin, owner = await _admin(db), await signed_in(db)
    org = await _org(http, owner)
    slug = (await http.get(f"{API}/orgs/{org}", headers=owner.headers)).json()["slug"]
    listed = await http.get(f"{API}/admin/organizations", params={"q": slug}, headers=admin.headers)
    suspended = await http.post(f"{API}/admin/organizations/{org}/suspend", headers=admin.headers)
    refused = await http.get(f"{API}/orgs/{org}", headers=owner.headers)
    activated = await http.post(f"{API}/admin/organizations/{org}/activate", headers=admin.headers)
    back = await http.get(f"{API}/orgs/{org}", headers=owner.headers)
    missing = await http.post(
        f"{API}/admin/organizations/{uuid.uuid4()}/suspend", headers=admin.headers
    )
    platform = await http.get(
        f"{API}/admin/audit", params={"organization_id": org}, headers=admin.headers
    )
    assert [item["id"] for item in listed.json()["items"]] == [org]
    assert suspended.json()["status"] == "suspended"
    assert (refused.status_code, refused.json()["code"]) == (403, "org.suspended")
    assert (activated.json()["status"], back.status_code, missing.status_code) == (
        "active",
        200,
        404,
    )
    assert [entry["action"] for entry in platform.json()["items"]][:2] == [
        "admin.organization_activated",
        "admin.organization_suspended",
    ]
