"""Step 4, section 4.4: limits on the real auth and `/me` routes, and step 3's carry-overs."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core import clock
from app.core.config import PolicySettings, RateLimitSettings
from app.infra.rate_limit import RateLimiter, RateLimiterUnavailable
from app.models import User
from tests.api import api_client, signed_in
from tests.db import LIMITS_ON, SERVICES, reauth_counters
from tests.helpers import app_of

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
        logins = [await _login(http, email) for _ in range(8)]  # per-email burst 5, ip+email 3
    assert [login.status_code for login in logins] == [200] * 8  # review round 1, M3


REENTRY_ROUTES = ["revoke_others", "logout_all", "password", "end_other_device"]


async def _reentry(http: AsyncClient, route: str, owner: Any, phone: Any, password: str) -> Any:
    body: dict[str, str] = {"current_password": password}
    if route == "revoke_others":
        path = f"{API}/me/sessions/revoke-others"
    elif route == "logout_all":
        path = f"{API}/auth/logout-all"
    elif route == "password":
        path, body = f"{API}/me/password", {**body, "new_password": "Brand-New-Passw0rd-1"}
    else:
        listing = (await http.get(f"{API}/me/sessions", headers=_bearer(phone))).json()
        phone_id = next(item["id"] for item in listing["items"] if item["current"])
        path = f"{API}/me/sessions/{phone_id}/revoke"
    return await http.post(path, json=body, headers=_bearer(owner))


@pytest.mark.parametrize("route", REENTRY_ROUTES)
async def test_s4_4_04_reentry_guessing_is_limited_without_taking_a_budget_slot(
    db_connection: AsyncConnection, db: AsyncSession, route: str
) -> None:
    """On all four routes that ask for the password again (review round 1, H3)."""
    limits = RateLimitSettings(reauth_per_session=TIGHT)
    async with api_client(db_connection, rate_limit=limits) as http:
        email = await _signup(http)
        owner, phone = (await _login(http, email)).json(), (await _login(http, email)).json()
        answers = [await _reentry(http, route, owner, phone, f"Typo-{n}") for n in range(3)]
    assert [a.status_code for a in answers] == [401, 401, 429]
    assert (await reauth_counters(db, email))[0] == (2, 0)  # the 429 took no slot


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
    limits = RateLimitSettings(reauth_per_session=TIGHT)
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


@pytest.mark.parametrize("route", ["signup", "logout", "profile", "sessions"])
async def test_s4_4_15_every_other_limited_route_answers_429_when_over_its_limit(
    db_connection: AsyncConnection, db: AsyncSession, route: str
) -> None:
    """Behaviour, not only OpenAPI (review round 1, H3); login, refresh and the re-entry
    routes are covered by 4.4-02/03, 4.4-05 and 4.4-04."""
    settings = {
        "signup": RateLimitSettings(signup_per_ip=TIGHT),
        "logout": RateLimitSettings(global_per_ip=TIGHT),
        "profile": RateLimitSettings(me_per_session=TIGHT),
        "sessions": RateLimitSettings(me_per_session=TIGHT),
    }[route]
    user = await signed_in(db)
    async with api_client(db_connection, rate_limit=settings) as http:
        answers = []
        for n in range(3):
            if route == "signup":
                body = {"email": f"s{n}-{uuid.uuid4().hex[:8]}@example.com", "password": PASSWORD}
                answers.append(await http.post(f"{API}/auth/signup", json=body))
            elif route == "logout":
                answers.append(await http.post(f"{API}/auth/logout", headers=user.headers))
            else:
                path = f"{API}/me" if route == "profile" else f"{API}/me/sessions"
                answers.append(await http.get(path, headers=user.headers))
    expected = {"signup": [202, 202], "logout": [204, 401]}.get(route, [200, 200])
    assert [a.status_code for a in answers] == [*expected, 429]


async def test_s4_4_16_a_slow_guesser_following_retry_after_never_locks_the_account(
    db_connection: AsyncConnection, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 1, H1: one address guessing one account for two hours, each guess as
    soon as `Retry-After` allows. Failures age out after the lockout window, and the source
    gets at most 4 per window, so the account is never locked."""
    moment = [datetime(2026, 12, 5, 9, 0, tzinfo=UTC)]
    monkeypatch.setattr(clock, "now", lambda: moment[0])
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        app = app_of(http)
        app.state.rate_limiter = RateLimiter(
            app.state.redis, prefix=f"t{uuid.uuid4().hex}", clock=lambda: moment[0]
        )
        email = await _signup(http)
        refused = 0
        while moment[0] < datetime(2026, 12, 5, 11, 0, tzinfo=UTC):
            answer = await _login(http, email, "Wrong-Guess-1")
            user = (await db.execute(select(User).where(User.email == email))).scalar_one()
            assert user.locked_until is None, moment[0]
            if answer.status_code == 429:
                refused += 1
                moment[0] += timedelta(seconds=int(answer.headers["Retry-After"]))
            else:
                assert answer.status_code == 401
                moment[0] += timedelta(seconds=1)
        owner = await _login(http, email)
    assert refused > 5  # the limit did the work
    assert owner.status_code in (200, 429)  # never 401 "locked"; at worst a short wait
    if owner.status_code == 429:  # the wait is at most one refill of the tightest policy
        slowest = RateLimitSettings().login_per_ip_email
        assert int(owner.headers["Retry-After"]) <= (slowest.period / slowest.rate).total_seconds()


@pytest.mark.over_limits
@pytest.mark.skipif(LIMITS_ON, reason="exceeds the default rate limits on purpose")
async def test_s4_4_17_failures_spread_beyond_the_window_never_add_up(
    db_connection: AsyncConnection, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    moment = [datetime(2026, 12, 5, 9, 0, tzinfo=UTC)]
    monkeypatch.setattr(clock, "now", lambda: moment[0])
    async with api_client(db_connection) as http:  # limits off: only the account counter
        email = await _signup(http)
        for _ in range(6):
            assert (await _login(http, email, "Wrong-Guess-1")).status_code == 401
            moment[0] += timedelta(minutes=16)  # just past the 15-minute window
    user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    assert (user.failed_login_count, user.locked_until) == (1, None)


@pytest.mark.parametrize("route", REENTRY_ROUTES)
async def test_s4_4_18_a_thief_spending_re_entry_limits_never_blocks_the_owner(
    db_connection: AsyncConnection, route: str
) -> None:
    """Security audit run 5 (High): a stolen session's empty re-entries (refused before any
    password check) used to drain one per-user bucket and lock the owner out of every
    remedy. The limit is per session now: the owner's own session still gets through."""
    limits = RateLimitSettings(reauth_per_session=TIGHT)
    async with api_client(db_connection, rate_limit=limits) as http:
        email = await _signup(http)
        owner, thief = (await _login(http, email)).json(), (await _login(http, email)).json()
        path = f"{API}/me/sessions/revoke-others"
        spent = [await http.post(path, json={}, headers=_bearer(thief)) for _ in range(3)]
        rescue = await _reentry(http, route, owner, thief, PASSWORD)
    assert spent[-1].status_code == 429  # the thief's own session is limited
    assert rescue.status_code < 300, rescue.text


async def test_s4_4_19_failures_after_a_success_start_a_new_window(
    db_connection: AsyncConnection, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 2, L1: a successful login clears the window, not only the count."""
    moment = [datetime(2026, 12, 5, 9, 0, tzinfo=UTC)]
    monkeypatch.setattr(clock, "now", lambda: moment[0])
    async with api_client(db_connection) as http:
        email = await _signup(http)
        assert (await _login(http, email, "Wrong-Guess-1")).status_code == 401
        assert (await _login(http, email)).status_code == 200
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        assert (user.failed_login_count, user.failed_login_window_start) == (0, None)
        moment[0] += timedelta(minutes=10)
        assert (await _login(http, email, "Wrong-Guess-2")).status_code == 401
    await db.refresh(user)
    assert (user.failed_login_count, user.failed_login_window_start) == (1, moment[0])


@pytest.mark.parametrize("route", REENTRY_ROUTES)
async def test_s4_4_20_the_owners_remedies_work_while_redis_is_down(
    db_connection: AsyncConnection, route: str
) -> None:
    """Review round 2, M4: re-entry routes fail open; the per-session budget still bounds
    guessing without Redis."""
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        email = await _signup(http)
        owner, thief = (await _login(http, email)).json(), (await _login(http, email)).json()
        app = app_of(http)
        unreachable = Redis(host="127.0.0.1", port=1, socket_connect_timeout=1)
        app.state.rate_limiter = RateLimiter(unreachable)
        try:
            rescue = await _reentry(http, route, owner, thief, PASSWORD)
            login = await _login(http, email)
        finally:
            await unreachable.aclose()
    assert rescue.status_code < 300, rescue.text
    assert (login.status_code, login.json()["code"]) == (503, "rate_limit.unavailable")


async def test_s4_4_21_headers_show_the_tightest_policy_of_both_checks(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    """Review round 2, M1: the address check runs first (global: burst 2); the session
    check (burst 60) must not overwrite its headers with the looser policy."""
    user = await signed_in(db)
    async with api_client(db_connection, rate_limit=RateLimitSettings(global_per_ip=TIGHT)) as http:
        me = await http.get(f"{API}/me", headers=user.headers)
    assert me.status_code == 200
    assert (me.headers["RateLimit-Limit"], me.headers["RateLimit-Remaining"]) == ("2", "1")


async def test_s4_4_22_a_login_whose_refund_hits_a_redis_outage_still_succeeds(
    db_connection: AsyncConnection, caplog: pytest.LogCaptureFixture
) -> None:
    """Review round 2, L2: the refund is best effort; the login is never undone by it."""
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        email = await _signup(http)
        app = app_of(http)
        working = app.state.rate_limiter

        async def refund_fails(*_: object, **__: object) -> None:
            raise RateLimiterUnavailable("ConnectionError")

        broken = RateLimiter(app.state.redis, prefix=working._prefix)
        broken.refund = refund_fails  # type: ignore[method-assign]
        app.state.rate_limiter = broken
        answer = await _login(http, email)
    assert answer.status_code == 200
    assert "rate limiter unavailable" in caplog.text


async def test_s4_4_23_invalid_tokens_on_a_signed_in_route_spend_the_address_limit(
    db_connection: AsyncConnection,
) -> None:
    """Review round 2, L6 (round 1, M1): the address is counted before authentication."""
    async with api_client(db_connection, rate_limit=RateLimitSettings(global_per_ip=TIGHT)) as http:
        bad = {"Authorization": "Bearer not-a-token"}
        answers = [await http.get(f"{API}/me", headers=bad) for _ in range(3)]
    assert [a.status_code for a in answers] == [401, 401, 429]
