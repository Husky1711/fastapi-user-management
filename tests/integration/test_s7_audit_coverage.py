"""Step 7 exit criterion: every state-changing endpoint writes exactly one audit entry.
A test fails if a non-GET route is neither here nor in `EXEMPT` (with its reason)."""

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.api.v1 import FEATURE_ROUTERS
from app.infra.email import ConsoleEmailSender
from app.models import AuditLog
from tests.api import SignedIn, api_client, signed_in
from tests.db import SERVICES
from tests.factories import new_user
from tests.helpers import app_of

pytestmark = SERVICES

API = "/api/v1"
PASSWORD = "Correct-Horse-Battery-9"
NEW_PASSWORD = "Another-Long-Passw0rd-7"
EXEMPT = {
    # Rotation runs every few minutes per device; the session rows record it, and a replayed
    # token (the security event) is audited.
    "POST /auth/refresh": "routine token rotation",
}


@dataclass
class World:
    http: AsyncClient
    owner: SignedIn
    admin: SignedIn
    org: str
    member: str  # a member's user id
    role: str  # a custom role nobody has
    invitation: str
    email: str  # signed up through the API, with PASSWORD
    tokens: dict[str, Any]  # a login of `email`
    other_session: str  # another session of `email`

    @property
    def bearer(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens['access_token']}"}

    def last_token(self, to: str, subject: str | None = None) -> str:
        sender = app_of(self.http).state.email_sender
        assert isinstance(sender, ConsoleEmailSender)
        sent = [m for m in sender.outbox if m.to == to and subject in (None, m.subject)]
        body = sent[-1].body
        found = re.search(r"#token=([\w-]+)", body)
        assert found
        return found.group(1)


Action = Callable[[World], Awaitable[Response]]


def _email() -> str:
    return f"aud-{uuid.uuid4().hex[:10]}@example.com"


async def _world(http: AsyncClient, db: AsyncSession) -> World:
    owner, admin = await signed_in(db), await signed_in(db, new_user(is_platform_admin=True))
    org_body = {"name": "Acme", "slug": f"aud-{uuid.uuid4().hex[:8]}"}
    org = (await http.post(f"{API}/orgs", json=org_body, headers=owner.headers)).json()["id"]
    roles = (await http.get(f"{API}/orgs/{org}/roles", headers=owner.headers)).json()["items"]
    member_role = next(role["id"] for role in roles if role["key"] == "member")
    role_body = {"key": "unused", "name": "Unused", "permissions": ["org:read"]}
    role = (
        await http.post(f"{API}/orgs/{org}/roles", json=role_body, headers=owner.headers)
    ).json()
    email = _email()
    await http.post(f"{API}/auth/signup", json={"email": email, "password": PASSWORD})
    login = {"email": email, "password": PASSWORD}
    other = (await http.post(f"{API}/auth/login", json=login)).json()
    tokens = (await http.post(f"{API}/auth/login", json=login)).json()
    sessions = (
        await http.get(
            f"{API}/me/sessions", headers={"Authorization": f"Bearer {other['access_token']}"}
        )
    ).json()["items"]
    other_session = next(item["id"] for item in sessions if item["current"])
    invite = {"email": email, "role_id": member_role}
    invitation = (
        await http.post(f"{API}/orgs/{org}/invitations", json=invite, headers=owner.headers)
    ).json()["id"]
    member = await signed_in(db)
    world = World(
        http,
        owner,
        admin,
        org,
        str(member.user.id),
        role["id"],
        invitation,
        email,
        tokens,
        other_session,
    )
    second = {"email": member.user.email, "role_id": member_role}
    await http.post(f"{API}/orgs/{org}/invitations", json=second, headers=owner.headers)
    accepted = await http.post(
        f"{API}/invitations/accept",
        json={"token": world.last_token(member.user.email)},
        headers=member.headers,
    )
    assert accepted.status_code == 200, accepted.text
    return world


SCENARIOS: dict[str, tuple[Action, int]] = {
    "POST /auth/signup": (
        lambda w: w.http.post(f"{API}/auth/signup", json={"email": _email(), "password": PASSWORD}),
        202,
    ),
    "POST /auth/login": (
        lambda w: w.http.post(f"{API}/auth/login", json={"email": w.email, "password": PASSWORD}),
        200,
    ),
    "POST /auth/logout": (lambda w: w.http.post(f"{API}/auth/logout", headers=w.bearer), 204),
    "POST /auth/logout-all": (
        lambda w: w.http.post(
            f"{API}/auth/logout-all", json={"current_password": PASSWORD}, headers=w.bearer
        ),
        204,
    ),
    "POST /auth/verify-email": (
        lambda w: w.http.post(
            f"{API}/auth/verify-email",
            json={"token": w.last_token(w.email, "Confirm your email address")},
        ),
        204,
    ),
    "POST /auth/verify-email/resend": (
        lambda w: w.http.post(f"{API}/auth/verify-email/resend", json={"email": w.email}),
        202,
    ),
    "POST /auth/password-reset/request": (
        lambda w: w.http.post(f"{API}/auth/password-reset/request", json={"email": w.email}),
        202,
    ),
    "POST /me/sessions/{session_id}/revoke": (
        lambda w: w.http.post(
            f"{API}/me/sessions/{w.other_session}/revoke",
            json={"current_password": PASSWORD},
            headers=w.bearer,
        ),
        204,
    ),
    "POST /me/sessions/revoke-others": (
        lambda w: w.http.post(
            f"{API}/me/sessions/revoke-others",
            json={"current_password": PASSWORD},
            headers=w.bearer,
        ),
        204,
    ),
    "POST /me/password": (
        lambda w: w.http.post(
            f"{API}/me/password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers=w.bearer,
        ),
        204,
    ),
    "POST /orgs": (
        lambda w: w.http.post(
            f"{API}/orgs",
            json={"name": "B", "slug": f"b-{uuid.uuid4().hex[:8]}"},
            headers=w.owner.headers,
        ),
        201,
    ),
    "PATCH /orgs/{org_id}": (
        lambda w: w.http.patch(f"{API}/orgs/{w.org}", json={"name": "X"}, headers=w.owner.headers),
        200,
    ),
    "DELETE /orgs/{org_id}": (
        lambda w: w.http.delete(f"{API}/orgs/{w.org}", headers=w.owner.headers),
        204,
    ),
    "POST /orgs/{org_id}/transfer": (
        lambda w: w.http.post(
            f"{API}/orgs/{w.org}/transfer", json={"user_id": w.member}, headers=w.owner.headers
        ),
        204,
    ),
    "PATCH /orgs/{org_id}/members/{user_id}": (
        lambda w: w.http.patch(
            f"{API}/orgs/{w.org}/members/{w.member}",
            json={"role_id": w.role},
            headers=w.owner.headers,
        ),
        204,
    ),
    "DELETE /orgs/{org_id}/members/{user_id}": (
        lambda w: w.http.delete(f"{API}/orgs/{w.org}/members/{w.member}", headers=w.owner.headers),
        204,
    ),
    "POST /orgs/{org_id}/roles": (
        lambda w: w.http.post(
            f"{API}/orgs/{w.org}/roles",
            json={"key": "fresh", "name": "Fresh", "permissions": []},
            headers=w.owner.headers,
        ),
        201,
    ),
    "PATCH /orgs/{org_id}/roles/{role_id}": (
        lambda w: w.http.patch(
            f"{API}/orgs/{w.org}/roles/{w.role}", json={"name": "Y"}, headers=w.owner.headers
        ),
        200,
    ),
    "DELETE /orgs/{org_id}/roles/{role_id}": (
        lambda w: w.http.delete(f"{API}/orgs/{w.org}/roles/{w.role}", headers=w.owner.headers),
        204,
    ),
    "POST /orgs/{org_id}/invitations": (
        lambda w: w.http.post(
            f"{API}/orgs/{w.org}/invitations",
            json={"email": _email(), "role_id": w.role},
            headers=w.owner.headers,
        ),
        201,
    ),
    "POST /orgs/{org_id}/invitations/{invitation_id}/revoke": (
        lambda w: w.http.post(
            f"{API}/orgs/{w.org}/invitations/{w.invitation}/revoke", headers=w.owner.headers
        ),
        204,
    ),
    "POST /invitations/accept": (
        lambda w: w.http.post(
            f"{API}/invitations/accept", json={"token": w.last_token(w.email)}, headers=w.bearer
        ),
        200,
    ),
    "POST /admin/users/{user_id}/disable": (
        lambda w: w.http.post(f"{API}/admin/users/{w.member}/disable", headers=w.admin.headers),
        200,
    ),
    "DELETE /admin/users/{user_id}": (
        lambda w: w.http.delete(f"{API}/admin/users/{w.member}", headers=w.admin.headers),
        200,
    ),
    "POST /admin/organizations/{org_id}/suspend": (
        lambda w: w.http.post(
            f"{API}/admin/organizations/{w.org}/suspend", headers=w.admin.headers
        ),
        200,
    ),
}
# Two-step scenarios: the first step runs (and writes its own entry) before counting.
SETUP: dict[str, tuple[Action, int]] = {
    "POST /admin/users/{user_id}/enable": (
        SCENARIOS["POST /admin/users/{user_id}/disable"][0],
        200,
    ),
    "POST /admin/organizations/{org_id}/activate": (
        SCENARIOS["POST /admin/organizations/{org_id}/suspend"][0],
        200,
    ),
    "POST /auth/password-reset/confirm": (
        lambda w: w.http.post(f"{API}/auth/password-reset/request", json={"email": w.email}),
        202,
    ),
    "POST /invitations/accept-new": (
        lambda w: w.http.post(
            f"{API}/orgs/{w.org}/invitations",
            json={"email": "new-" + w.email, "role_id": w.role},
            headers=w.owner.headers,
        ),
        201,
    ),
}
SCENARIOS |= {
    "POST /auth/password-reset/confirm": (
        lambda w: w.http.post(
            f"{API}/auth/password-reset/confirm",
            json={
                "token": w.last_token(w.email, "Reset your password"),
                "new_password": NEW_PASSWORD,
            },
        ),
        204,
    ),
    "POST /admin/users/{user_id}/enable": (
        lambda w: w.http.post(f"{API}/admin/users/{w.member}/enable", headers=w.admin.headers),
        200,
    ),
    "POST /admin/organizations/{org_id}/activate": (
        lambda w: w.http.post(
            f"{API}/admin/organizations/{w.org}/activate", headers=w.admin.headers
        ),
        200,
    ),
    "POST /invitations/accept-new": (
        lambda w: w.http.post(
            f"{API}/invitations/accept-new",
            json={"token": w.last_token("new-" + w.email), "password": PASSWORD},
        ),
        201,
    ),
}


def test_s7_3_01_every_state_changing_route_has_a_scenario() -> None:
    routes = {
        f"{method} {getattr(route, 'path', '')}"
        for router in FEATURE_ROUTERS
        for route in router.routes
        for method in getattr(route, "methods", set())
        if method not in {"GET", "HEAD"}
    }
    assert routes == set(SCENARIOS) | set(EXEMPT)


async def _count(db: AsyncSession) -> int:
    db.expunge_all()
    return int((await db.execute(select(func.count()).select_from(AuditLog))).scalar_one())


@pytest.mark.parametrize("route", sorted(SCENARIOS))
async def test_s7_3_02_each_change_writes_exactly_one_audit_entry(
    db_connection: AsyncConnection, db: AsyncSession, route: str
) -> None:
    async with api_client(db_connection) as http:
        world = await _world(http, db)
        if route in SETUP:
            action, expected = SETUP[route]
            assert (await action(world)).status_code == expected
        action, expected = SCENARIOS[route]
        before = await _count(db)
        answer = await action(world)
        after = await _count(db)
    assert answer.status_code == expected, answer.text
    assert after - before == 1
