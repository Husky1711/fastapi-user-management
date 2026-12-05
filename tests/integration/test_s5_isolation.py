"""Step 5: tenant isolation. A member of org A gets the same 404 on every org-B route as on
an organization that doesn't exist. Add every new org-scoped route here."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.api.v1 import FEATURE_ROUTERS
from tests.api import api_client, signed_in
from tests.db import SERVICES

pytestmark = SERVICES

API = "/api/v1"
ANY = uuid.UUID(int=1)
# (method, path under /orgs/{org}, body) for every org-scoped route.
ORG_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "", None),
    ("PATCH", "", {"name": "Taken over"}),
    ("DELETE", "", None),
    ("POST", "/transfer", {"user_id": str(ANY)}),
    ("GET", "/members", None),
    ("PATCH", f"/members/{ANY}", {"role_id": str(ANY)}),
    ("DELETE", f"/members/{ANY}", None),
    ("GET", "/roles", None),
    ("POST", "/roles", {"key": "spy", "name": "Spy", "permissions": []}),
    ("PATCH", f"/roles/{ANY}", {"name": "X"}),
    ("DELETE", f"/roles/{ANY}", None),
    ("GET", "/invitations", None),
    ("POST", "/invitations", {"email": "spy@example.com", "role_id": str(ANY)}),
    ("POST", f"/invitations/{ANY}/revoke", None),
    ("GET", "/audit", None),
]


def test_s5_4_01_every_org_scoped_route_is_in_the_isolation_suite() -> None:
    listed = {(method, f"/orgs/{{org_id}}{path}") for method, path, _ in ORG_ROUTES}
    seen = set()
    for router in FEATURE_ROUTERS:
        for route in router.routes:
            path = getattr(route, "path", "")
            for method in getattr(route, "methods", set()):
                if path.startswith("/orgs/{org_id}"):
                    normalized = path
                    for name in ("{user_id}", "{role_id}", "{invitation_id}"):
                        normalized = normalized.replace(name, str(ANY))
                    assert (method, normalized) in listed, f"{method} {path} not in ORG_ROUTES"
                    seen.add((method, normalized))
    assert seen == listed  # and nothing listed is stale


@pytest.mark.parametrize(("method", "path", "body"), ORG_ROUTES)
async def test_s5_4_02_a_member_of_one_org_gets_404_on_another(
    db_connection: AsyncConnection,
    db: AsyncSession,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    alice, mallory = await signed_in(db), await signed_in(db)
    async with api_client(db_connection) as http:
        org_a = await _org(http, alice.headers)
        await _org(http, mallory.headers)  # mallory owns an org: she has every permission there
        target = await http.request(
            method, f"{API}/orgs/{org_a}{path}", json=body, headers=mallory.headers
        )
        missing = await http.request(
            method, f"{API}/orgs/{uuid.uuid4()}{path}", json=body, headers=mallory.headers
        )
        still = await http.get(f"{API}/orgs/{org_a}", headers=alice.headers)
    assert (target.status_code, target.json()["code"]) == (404, "org.not_found")
    assert target.json()["detail"] == missing.json()["detail"]  # same answer as no org at all
    assert (still.status_code, still.json()["name"]) == (200, "Acme")


async def _org(http: AsyncClient, headers: dict[str, str]) -> str:
    body = {"name": "Acme", "slug": f"iso-{uuid.uuid4().hex[:8]}"}
    answer = await http.post(f"{API}/orgs", json=body, headers=headers)
    assert answer.status_code == 201
    org_id: str = answer.json()["id"]
    return org_id
