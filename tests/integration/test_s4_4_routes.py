"""Step 4, section 4.4: limits on the real auth and `/me` routes, and step 3's carry-overs."""

import uuid
from datetime import timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.config import PolicySettings, RateLimitSettings
from app.models import User
from tests.api import api_client
from tests.db import SERVICES, reauth_counters

pytestmark = SERVICES

PASSWORD = "Correct-Horse-Battery-9"
API = "/api/v1"
TIGHT = PolicySettings(rate=1, period=timedelta(minutes=15), burst=2)


def _bearer(tokens: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _signup(http: AsyncClient, email: str | None = None) -> str:
    email = email or f"rl-{uuid.uuid4().hex[:12]}@example.com"
    body = {"email": email, "password": PASSWORD}
    assert (await http.post(f"{API}/auth/signup", json=body)).status_code == 202
    return email


async def _login(http: AsyncClient, email: str, password: str = PASSWORD) -> Any:
    return await http.post(f"{API}/auth/login", json={"email": email, "password": password})


async def test_s4_4_01_every_api_route_has_a_documented_limit_and_sends_headers(
    db_connection: AsyncConnection,
) -> None:
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        paths = (await http.get("/openapi.json")).json()["paths"]
        email = await _signup(http)
        tokens = (await _login(http, email)).json()
        answers = [
            await _login(http, email),
            await http.get(f"{API}/me", headers=_bearer(tokens)),
            await http.get(f"{API}/me/sessions", headers=_bearer(tokens)),
            await http.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]}),
        ]
    operations = [
        (path, method, spec)
        for path, methods in paths.items()
        if path.startswith(API)
        for method, spec in methods.items()
    ]
    assert len(operations) >= 10
    for path, method, spec in operations:
        assert "429" in spec["responses"], (method, path)
    for answer in answers:
        assert answer.status_code == 200
        assert "RateLimit-Limit" in answer.headers


async def test_s4_4_02_one_address_guessing_many_accounts_is_limited(
    db_connection: AsyncConnection,
) -> None:
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        guesses = [await _login(http, f"nobody-{n}@example.com", "Wrong-1") for n in range(11)]
    assert [g.status_code for g in guesses] == [401] * 10 + [429]  # login_per_ip burst 10


async def test_s4_4_03_one_source_is_limited_before_it_can_lock_the_account(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    """Burst 3 < lockout threshold 5: the source is stopped after 3 wrong guesses, so the
    account is never locked by it. The owner on that same address waits for the count to
    refill (5 minutes per guess); everyone else is unaffected."""
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        email = await _signup(http)
        guesses = [await _login(http, email, f"Wrong-Guess-{n}") for n in range(6)]
    user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    assert [g.status_code for g in guesses] == [401, 401, 401, 429, 429, 429]
    assert user.failed_login_count == 3
    assert user.locked_until is None


async def test_s4_4_03b_successful_logins_are_never_limited_by_address_and_email(
    db_connection: AsyncConnection,
) -> None:
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        email = await _signup(http)
        logins = [await _login(http, email) for _ in range(5)]  # burst is 3
    assert [login.status_code for login in logins] == [200] * 5


async def test_s4_4_04_reentry_guessing_is_limited_without_taking_a_budget_slot(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    limits = RateLimitSettings(reauth_per_user=TIGHT)
    async with api_client(db_connection, rate_limit=limits) as http:
        email = await _signup(http)
        tokens = (await _login(http, email)).json()
        path = f"{API}/me/sessions/revoke-others"
        answers = [
            await http.post(path, json={"current_password": f"Typo-{n}"}, headers=_bearer(tokens))
            for n in range(3)
        ]
    assert [a.status_code for a in answers] == [401, 401, 429]
    assert await reauth_counters(db, email) == [(2, 0)]  # the 429 took no slot


async def test_s4_4_05_refresh_attempts_are_limited_per_address(
    db_connection: AsyncConnection,
) -> None:
    limits = RateLimitSettings(refresh_per_ip=TIGHT)
    async with api_client(db_connection, rate_limit=limits) as http:
        answers = [
            await http.post(f"{API}/auth/refresh", json={"refresh_token": "x" * 43})
            for _ in range(3)
        ]
    assert [a.status_code for a in answers] == [401, 401, 429]


async def test_s4_4_06_signups_are_limited_per_address_with_one_answer_until_then(
    db_connection: AsyncConnection,
) -> None:
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        taken = await _signup(http)
        body = {"email": taken, "password": PASSWORD}
        answers = [await http.post(f"{API}/auth/signup", json=body) for _ in range(5)]
    assert [a.status_code for a in answers] == [202, 202, 202, 202, 429]  # burst 5, 1 used
    assert len({a.text for a in answers[:4]}) == 1  # a taken email answers like a new one


async def test_s4_4_09_a_real_user_journey_is_never_limited(
    db_connection: AsyncConnection,
) -> None:
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        email = await _signup(http)
        phone, laptop = (await _login(http, email)).json(), (await _login(http, email)).json()
        steps = [
            await http.get(f"{API}/me", headers=_bearer(laptop)),
            await http.get(f"{API}/me/sessions", headers=_bearer(laptop)),
            await http.post(f"{API}/auth/refresh", json={"refresh_token": phone["refresh_token"]}),
            *[
                await http.post(
                    f"{API}/me/sessions/revoke-others",
                    json={"current_password": typo},
                    headers=_bearer(laptop),
                )
                for typo in ("Typo-1", "Typo-2")
            ],
            await http.post(
                f"{API}/me/password",
                json={"current_password": PASSWORD, "new_password": "Brand-New-Passw0rd-1"},
                headers=_bearer(laptop),
            ),
            await _login(http, email, "Brand-New-Passw0rd-1"),
            await _login(http, email, "Brand-New-Passw0rd-1"),
            await http.post(f"{API}/auth/logout", headers=_bearer(laptop)),
        ]
    assert 429 not in [step.status_code for step in steps]
    assert [step.status_code for step in steps] == [200, 200, 200, 401, 401, 204, 200, 200, 204]


async def test_s4_4_13_one_users_reentry_limit_is_not_spent_by_another(
    db_connection: AsyncConnection,
) -> None:
    limits = RateLimitSettings(reauth_per_user=TIGHT)
    async with api_client(db_connection, rate_limit=limits) as http:
        alice = (await _login(http, await _signup(http))).json()
        bob = (await _login(http, await _signup(http))).json()
        path = f"{API}/me/sessions/revoke-others"
        alices = [
            await http.post(path, json={"current_password": "Typo"}, headers=_bearer(alice))
            for _ in range(3)
        ]
        bobs = await http.post(path, json={"current_password": PASSWORD}, headers=_bearer(bob))
    assert [a.status_code for a in alices] == [401, 401, 429]
    assert bobs.status_code == 204  # same address, another user
