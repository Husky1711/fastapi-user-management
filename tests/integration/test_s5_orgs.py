"""Step 5: organizations, members, roles and permissions (fast track: success, 401, 403/404,
422 and the attack cases; the tenant-isolation suite is in test_s5_isolation.py)."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.config import OrgSettings
from app.models import AuditLog, Organization
from tests.api import SignedIn, api_client, signed_in
from tests.db import SERVICES
from tests.factories import add, new_membership, system_role

pytestmark = SERVICES

API = "/api/v1"


async def _create(http: AsyncClient, owner: SignedIn, slug: str | None = None) -> dict[str, Any]:
    body = {"name": "Acme", "slug": slug or f"acme-{uuid.uuid4().hex[:8]}"}
    answer = await http.post(f"{API}/orgs", json=body, headers=owner.headers)
    assert answer.status_code == 201, answer.text
    org: dict[str, Any] = answer.json()
    return org


async def _join(db: AsyncSession, org_id: str, role: str) -> SignedIn:
    """A new signed-in user holding a system role in the organization."""
    user = await signed_in(db)
    org = await db.get(Organization, uuid.UUID(org_id))
    assert org is not None
    await add(db, new_membership(user.user, org, await system_role(db, role)))
    return user


async def _role_id(db: AsyncSession, key: str) -> str:
    return str((await system_role(db, key)).id)


async def _actions(db: AsyncSession, org_id: str) -> list[str]:
    rows = await db.execute(
        select(AuditLog.action).where(AuditLog.target_id == org_id).order_by(AuditLog.id)
    )
    return list(rows.scalars())


@pytest.fixture
async def http(db_connection: AsyncConnection) -> Any:
    async with api_client(db_connection) as client:
        yield client


# --- Organizations ---


async def test_s5_1_01_creator_becomes_owner_and_sees_it_in_their_list(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    slug = f"Acme-{uuid.uuid4().hex[:6]}"
    org = await _create(http, owner, slug)
    assert org["slug"] == slug.lower()  # stored lowercase
    mine = (await http.get(f"{API}/me/organizations", headers=owner.headers)).json()
    assert [(item["id"], item["role"]) for item in mine["items"]] == [(org["id"], "owner")]
    assert (await http.get(f"{API}/orgs/{org['id']}", headers=owner.headers)).json() == org
    assert await _actions(db, org["id"]) == ["org.created"]


async def test_s5_1_02_slug_taken_in_any_case_is_a_conflict(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    slug = f"acme-{uuid.uuid4().hex[:8]}"
    await _create(http, owner, slug)
    again = await http.post(
        f"{API}/orgs", json={"name": "B", "slug": slug.upper()}, headers=owner.headers
    )
    assert (again.status_code, again.json()["code"]) == (409, "org.slug_taken")


@pytest.mark.parametrize(
    "body",
    [
        {"name": "A", "slug": "bad slug"},
        {"name": "A", "slug": "-lead"},
        {"name": "A", "slug": "a" * 64},
        {"name": "", "slug": "ok"},
        {"name": "A"},
        {"name": "A", "slug": "ok", "extra": 1},
    ],
)
async def test_s5_1_03_invalid_bodies_are_refused(
    http: AsyncClient, db: AsyncSession, body: dict[str, Any]
) -> None:
    owner = await signed_in(db)
    assert (await http.post(f"{API}/orgs", json=body, headers=owner.headers)).status_code == 422


async def test_s5_1_04_signed_out_callers_get_401(http: AsyncClient) -> None:
    org_id = uuid.uuid4()
    for method, path in [
        ("POST", "/orgs"),
        ("GET", f"/orgs/{org_id}"),
        ("GET", "/me/organizations"),
    ]:
        answer = await http.request(method, f"{API}{path}", json={"name": "A", "slug": "a"})
        assert answer.status_code == 401


async def test_s5_1_05_a_user_can_belong_to_at_most_the_configured_number_of_orgs(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    async with api_client(db_connection, org=OrgSettings(max_orgs_per_user=2)) as http:
        await _create(http, owner)
        await _create(http, owner)
        third = await http.post(
            f"{API}/orgs",
            json={"name": "C", "slug": f"c-{uuid.uuid4().hex[:8]}"},
            headers=owner.headers,
        )
    assert (third.status_code, third.json()["code"]) == (409, "org.limit_reached")


async def test_s5_1_06_update_needs_org_update_and_rejects_empty_changes(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    member = await _join(db, org["id"], "member")
    path = f"{API}/orgs/{org['id']}"
    denied = await http.patch(path, json={"name": "X"}, headers=member.headers)
    assert (denied.status_code, denied.json()["code"]) == (403, "org.forbidden")
    assert (await http.patch(path, json={}, headers=owner.headers)).status_code == 422
    renamed = await http.patch(path, json={"name": "New name"}, headers=owner.headers)
    assert (renamed.status_code, renamed.json()["name"]) == (200, "New name")
    assert "org.updated" in await _actions(db, org["id"])


async def test_s5_1_07_only_an_owner_deletes_and_the_audit_trail_survives(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    admin = await _join(db, org["id"], "admin")
    path = f"{API}/orgs/{org['id']}"
    assert (await http.delete(path, headers=admin.headers)).status_code == 403
    assert (await http.delete(path, headers=owner.headers)).status_code == 204
    assert (await http.get(path, headers=owner.headers)).status_code == 404
    assert await _actions(db, org["id"]) == ["org.created", "org.deleted"]


# --- Members ---


async def test_s5_2_01_members_are_listed_with_their_roles_and_paginated(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    member = await _join(db, org["id"], "member")
    path = f"{API}/orgs/{org['id']}/members"
    page = (await http.get(path, params={"limit": 1}, headers=member.headers)).json()
    assert (page["total"], page["limit"], page["items"][0]["role"]) == (2, 1, "owner")
    second = (await http.get(path, params={"limit": 1, "offset": 1}, headers=owner.headers)).json()
    assert second["items"][0]["user_id"] == str(member.user.id)
    assert (await http.get(path, params={"limit": 101}, headers=owner.headers)).status_code == 422


async def test_s5_2_02_an_admin_manages_members_but_never_above_their_own_permissions(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    admin = await _join(db, org["id"], "admin")
    member = await _join(db, org["id"], "member")
    members = f"{API}/orgs/{org['id']}/members"

    def change(user: SignedIn, role_id: str, actor: SignedIn) -> Any:
        return http.patch(
            f"{members}/{user.user.id}", json={"role_id": role_id}, headers=actor.headers
        )

    promoted = await change(member, await _role_id(db, "admin"), admin)
    assert promoted.status_code == 204
    to_owner = await change(member, await _role_id(db, "owner"), admin)  # escalation
    assert (to_owner.status_code, to_owner.json()["code"]) == (403, "role.exceeds_your_permissions")
    demote_owner = await change(owner, await _role_id(db, "member"), admin)
    assert demote_owner.status_code == 403
    self_to_owner = await change(admin, await _role_id(db, "owner"), admin)
    assert self_to_owner.status_code == 403
    by_member = await http.patch(
        f"{members}/{admin.user.id}",
        json={"role_id": await _role_id(db, "member")},
        headers=(await _join(db, org["id"], "member")).headers,
    )
    assert (by_member.status_code, by_member.json()["code"]) == (403, "org.forbidden")


async def test_s5_2_03_the_last_owner_can_be_neither_demoted_nor_removed(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    path = f"{API}/orgs/{org['id']}/members/{owner.user.id}"
    demote = await http.patch(
        path, json={"role_id": await _role_id(db, "admin")}, headers=owner.headers
    )
    assert (demote.status_code, demote.json()["code"]) == (409, "org.last_owner")
    leave = await http.delete(path, headers=owner.headers)
    assert (leave.status_code, leave.json()["code"]) == (409, "org.last_owner")
    second = await _join(db, org["id"], "owner")
    assert (await http.delete(path, headers=owner.headers)).status_code == 204  # now allowed
    assert (await http.get(f"{API}/orgs/{org['id']}", headers=second.headers)).status_code == 200


async def test_s5_2_04_removing_others_needs_the_permission_leaving_does_not(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    alice, bob = await _join(db, org["id"], "member"), await _join(db, org["id"], "member")
    admin = await _join(db, org["id"], "admin")
    members = f"{API}/orgs/{org['id']}/members"
    denied = await http.delete(f"{members}/{bob.user.id}", headers=alice.headers)
    assert (denied.status_code, denied.json()["code"]) == (403, "org.forbidden")
    assert (
        await http.delete(f"{members}/{alice.user.id}", headers=alice.headers)
    ).status_code == 204
    assert (await http.get(f"{API}/orgs/{org['id']}", headers=alice.headers)).status_code == 404
    assert (await http.delete(f"{members}/{bob.user.id}", headers=admin.headers)).status_code == 204
    missing = await http.delete(f"{members}/{uuid.uuid4()}", headers=admin.headers)
    assert (missing.status_code, missing.json()["code"]) == (404, "member.not_found")
    assert {"member.left", "member.removed"} <= set(
        (
            await db.execute(
                select(AuditLog.action).where(AuditLog.organization_id == uuid.UUID(org["id"]))
            )
        ).scalars()
    )


async def test_s5_2_05_ownership_transfer(http: AsyncClient, db: AsyncSession) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    admin = await _join(db, org["id"], "admin")
    member = await _join(db, org["id"], "member")
    path = f"{API}/orgs/{org['id']}/transfer"
    by_admin = await http.post(path, json={"user_id": str(member.user.id)}, headers=admin.headers)
    assert by_admin.status_code == 403
    outsider = await http.post(path, json={"user_id": str(uuid.uuid4())}, headers=owner.headers)
    assert outsider.status_code == 404
    to_self = await http.post(path, json={"user_id": str(owner.user.id)}, headers=owner.headers)
    assert (to_self.status_code, to_self.json()["code"]) == (409, "org.transfer_to_self")
    moved = await http.post(path, json={"user_id": str(member.user.id)}, headers=owner.headers)
    assert moved.status_code == 204
    roles = await _member_roles(http, org["id"], member)
    assert roles[str(member.user.id)] == "owner"
    assert roles[str(owner.user.id)] == "admin"


async def _member_roles(http: AsyncClient, org_id: str, who: SignedIn) -> dict[str, str]:
    page = (await http.get(f"{API}/orgs/{org_id}/members", headers=who.headers)).json()
    return {item["user_id"]: item["role"] for item in page["items"]}


# --- Roles ---


async def test_s5_3_01_custom_roles_create_update_delete(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    roles = f"{API}/orgs/{org['id']}/roles"
    listed = (await http.get(roles, headers=owner.headers)).json()
    assert [item["key"] for item in listed["items"]] == ["admin", "member", "owner"]
    body = {"key": "billing", "name": "Billing", "permissions": ["org:read", "members:read"]}
    created = await http.post(roles, json=body, headers=owner.headers)
    assert created.status_code == 201, created.text
    role = created.json()
    assert (role["system"], role["permissions"]) == (False, ["members:read", "org:read"])
    duplicate = await http.post(roles, json=body, headers=owner.headers)
    assert (duplicate.status_code, duplicate.json()["code"]) == (409, "role.key_taken")
    system_key = await http.post(roles, json={**body, "key": "owner"}, headers=owner.headers)
    assert (system_key.status_code, system_key.json()["code"]) == (409, "role.key_taken")
    changed = await http.patch(
        f"{roles}/{role['id']}",
        json={"permissions": ["org:read"], "description": "Pays"},
        headers=owner.headers,
    )
    assert (changed.json()["permissions"], changed.json()["description"]) == (["org:read"], "Pays")
    assert (await http.delete(f"{roles}/{role['id']}", headers=owner.headers)).status_code == 204
    assert (await http.delete(f"{roles}/{role['id']}", headers=owner.headers)).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"key": "x", "name": "X", "permissions": []},  # key too short
        {"key": "Bad", "name": "X", "permissions": []},
        {"key": "ok_key", "name": "X", "permissions": ["root:all"]},
        {"key": "ok_key", "name": "", "permissions": []},
    ],
)
async def test_s5_3_02_invalid_roles_are_refused(
    http: AsyncClient, db: AsyncSession, body: dict[str, Any]
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    answer = await http.post(f"{API}/orgs/{org['id']}/roles", json=body, headers=owner.headers)
    assert answer.status_code == 422


async def test_s5_3_03_system_roles_are_read_only_and_admins_cant_manage_roles(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org = await _create(http, owner)
    admin = await _join(db, org["id"], "admin")
    roles = f"{API}/orgs/{org['id']}/roles"
    system = await http.patch(
        f"{roles}/{await _role_id(db, 'member')}", json={"name": "X"}, headers=owner.headers
    )
    assert (system.status_code, system.json()["code"]) == (403, "role.system_read_only")
    assert (await http.get(roles, headers=admin.headers)).status_code == 200  # roles:read
    body = {"key": "helper", "name": "Helper", "permissions": ["org:read"]}
    denied = await http.post(roles, json=body, headers=admin.headers)
    assert (denied.status_code, denied.json()["code"]) == (403, "org.forbidden")


async def test_s5_3_04_a_role_in_use_cant_be_deleted_and_another_orgs_role_cant_be_given(
    http: AsyncClient, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    org, other = await _create(http, owner), await _create(http, owner)
    member = await _join(db, org["id"], "member")
    body = {"key": "viewer", "name": "Viewer", "permissions": ["org:read"]}
    mine = (
        await http.post(f"{API}/orgs/{org['id']}/roles", json=body, headers=owner.headers)
    ).json()
    theirs = (
        await http.post(f"{API}/orgs/{other['id']}/roles", json=body, headers=owner.headers)
    ).json()
    members = f"{API}/orgs/{org['id']}/members/{member.user.id}"
    foreign = await http.patch(members, json={"role_id": theirs["id"]}, headers=owner.headers)
    assert (foreign.status_code, foreign.json()["code"]) == (404, "role.not_found")
    assert (
        await http.patch(members, json={"role_id": mine["id"]}, headers=owner.headers)
    ).status_code == 204
    in_use = await http.delete(f"{API}/orgs/{org['id']}/roles/{mine['id']}", headers=owner.headers)
    assert (in_use.status_code, in_use.json()["code"]) == (409, "role.in_use")
    cross = await http.delete(f"{API}/orgs/{org['id']}/roles/{theirs['id']}", headers=owner.headers)
    assert cross.status_code == 404


async def test_s5_3_05_a_role_manager_cant_create_a_role_above_their_own_permissions(
    http: AsyncClient, db: AsyncSession
) -> None:
    """Escalation through roles: `roles:manage` alone doesn't let you mint `members:update`."""
    owner = await signed_in(db)
    org = await _create(http, owner)
    roles = f"{API}/orgs/{org['id']}/roles"
    keys = ["org:read", "roles:read", "roles:manage"]
    manager_role = (
        await http.post(
            roles, json={"key": "rm", "name": "RM", "permissions": keys}, headers=owner.headers
        )
    ).json()
    manager = await _join(db, org["id"], "member")
    await http.patch(
        f"{API}/orgs/{org['id']}/members/{manager.user.id}",
        json={"role_id": manager_role["id"]},
        headers=owner.headers,
    )
    above = {"key": "boss", "name": "Boss", "permissions": ["members:update"]}
    denied = await http.post(roles, json=above, headers=manager.headers)
    assert (denied.status_code, denied.json()["code"]) == (403, "role.exceeds_your_permissions")
    widen = await http.patch(
        f"{roles}/{manager_role['id']}",
        json={"permissions": [*keys, "org:delete"]},
        headers=manager.headers,
    )
    assert widen.status_code == 403


async def test_s5_3_06_custom_roles_per_org_are_bounded(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    async with api_client(db_connection, org=OrgSettings(max_custom_roles=1)) as http:
        org = await _create(http, owner)
        roles = f"{API}/orgs/{org['id']}/roles"
        first = {"key": "one", "name": "One", "permissions": []}
        assert (await http.post(roles, json=first, headers=owner.headers)).status_code == 201
        second = await http.post(roles, json={**first, "key": "two"}, headers=owner.headers)
    assert (second.status_code, second.json()["code"]) == (409, "role.limit_reached")
