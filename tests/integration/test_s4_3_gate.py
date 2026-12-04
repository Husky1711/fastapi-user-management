"""Step 4, section 4.3: the `rate_limit` dependency, its headers and failure modes."""

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends
from httpx import AsyncClient
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.config import PolicySettings, RateLimitSettings
from app.core.logging import JsonFormatter
from app.core.rate_limiting import RateLimitGate, RouteLimits, Subject, rate_limit
from app.infra.rate_limit import RateLimiter
from app.schemas.errors import AUTH_RATE_LIMITED_RESPONSE, RATE_LIMITED_RESPONSE
from tests.api import api_client, signed_in
from tests.db import SERVICES
from tests.helpers import app_of

pytestmark = SERVICES

MINUTE = timedelta(minutes=1)
# login_per_ip: 1 per minute, burst 2 (tight); global_per_ip: the default (loose)
LIMITS = RateLimitSettings(login_per_ip=PolicySettings(rate=1, period=MINUTE, burst=2))
TIGHT = RouteLimits("tight", (("login_per_ip", Subject.IP),), auth=True)
BOTH = RouteLimits("both", (("global_per_ip", Subject.IP), ("login_per_ip", Subject.IP)), auth=True)
OPEN = RouteLimits("open", (("login_per_ip", Subject.IP),), auth=False)
PER_USER = RouteLimits("per_user", (("login_per_ip", Subject.SESSION),), auth=False)
BY_EMAIL = RouteLimits("by_email", (("login_per_ip", Subject.EMAIL),), auth=True)

router = APIRouter()
handled: list[str] = []


class EmailIn(BaseModel):
    email: str


@router.get("/_test/tight", responses=AUTH_RATE_LIMITED_RESPONSE)
async def tight(_: Annotated[RateLimitGate, Depends(rate_limit(TIGHT))]) -> dict[str, str]:
    handled.append("tight")
    return {}


@router.get("/_test/both", responses=AUTH_RATE_LIMITED_RESPONSE)
async def both(_: Annotated[RateLimitGate, Depends(rate_limit(BOTH))]) -> dict[str, str]:
    return {}


@router.get("/_test/open", responses=RATE_LIMITED_RESPONSE)
async def open_route(_: Annotated[RateLimitGate, Depends(rate_limit(OPEN))]) -> dict[str, str]:
    return {}


@router.get("/_test/per-user", responses=RATE_LIMITED_RESPONSE)
async def per_user(
    _: Annotated[RateLimitGate, Depends(rate_limit(PER_USER, signed_in=True))],
) -> dict[str, str]:
    return {}


@router.post("/_test/by-email", responses=AUTH_RATE_LIMITED_RESPONSE)
async def by_email(
    body: EmailIn, gate: Annotated[RateLimitGate, Depends(rate_limit(BY_EMAIL))]
) -> dict[str, str]:
    await gate.check(email=body.email)  # what a service does before any password work
    handled.append("by_email")
    return {}


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
        self.prefix = f"t{uuid.uuid4().hex}"  # this test's keys

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
async def http(db_connection: AsyncConnection) -> AsyncIterator[AsyncClient]:
    async with api_client(db_connection, router, rate_limit=LIMITS) as client:
        yield client


@pytest.fixture
def clock(http: AsyncClient) -> Clock:
    """Controls the limiter's time; the limiter keeps this test's own keys."""
    app = app_of(http)
    controlled = Clock()
    app.state.rate_limiter = RateLimiter(
        app.state.redis, prefix=controlled.prefix, clock=controlled
    )
    return controlled


async def test_s4_3_01_an_allowed_request_carries_ratelimit_headers(
    http: AsyncClient, clock: Clock
) -> None:
    response = await http.get("/api/v1/_test/tight")
    assert response.status_code == 200
    assert (
        response.headers["RateLimit-Limit"],
        response.headers["RateLimit-Remaining"],
        response.headers["RateLimit-Reset"],
    ) == ("2", "1", "60")


async def test_s4_3_02_a_denied_request_is_429_with_retry_after_rounded_up(
    http: AsyncClient, clock: Clock
) -> None:
    for _ in range(2):
        await http.get("/api/v1/_test/tight")
    clock.now += timedelta(seconds=0.5)
    denied = await http.get("/api/v1/_test/tight")
    assert denied.status_code == 429
    assert denied.headers["content-type"] == "application/problem+json"
    assert denied.json()["code"] == "rate_limit.exceeded"
    assert denied.headers["Retry-After"] == "60"  # 59.5 s, rounded up
    assert denied.headers["RateLimit-Remaining"] == "0"


async def test_s4_3_03_the_tightest_policy_wins_in_headers_and_denials(
    http: AsyncClient, clock: Clock
) -> None:
    answers = [await http.get("/api/v1/_test/both") for _ in range(3)]
    assert [a.status_code for a in answers] == [200, 200, 429]
    assert answers[0].headers["RateLimit-Limit"] == "2"  # not the global policy's 100


async def test_s4_3_04_redis_down_fails_closed_or_open_and_recovers(
    http: AsyncClient, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """4.3-04 (auth route: 503), 4.3-05 (other route: served, logged once), 4.3-06 (recovery)."""
    app = app_of(http)
    working: RateLimiter = app.state.rate_limiter
    unreachable = Redis(host="127.0.0.1", port=1, socket_connect_timeout=1)
    app.state.rate_limiter = RateLimiter(unreachable)
    try:
        with caplog.at_level(logging.INFO):
            closed = await http.get("/api/v1/_test/tight")
            served = [await http.get("/api/v1/_test/open") for _ in range(3)]
            app.state.rate_limiter = working
            recovered = await http.get("/api/v1/_test/tight")
    finally:
        await unreachable.aclose()
    messages = [record.getMessage() for record in caplog.records]
    assert (closed.status_code, closed.json()["code"]) == (503, "rate_limit.unavailable")
    assert [response.status_code for response in served] == [200, 200, 200]
    assert "RateLimit-Limit" not in served[0].headers
    assert messages.count("rate limiter unavailable") == 1  # once per outage
    assert messages.count("rate limiter recovered") == 1
    assert (recovered.status_code, recovered.headers["RateLimit-Remaining"]) == (200, "1")


async def test_s4_3_07_a_per_user_denial_reaches_the_client(
    http: AsyncClient, clock: Clock, db: AsyncSession
) -> None:
    alice, bob = await signed_in(db), await signed_in(db)
    alices = [await http.get("/api/v1/_test/per-user", headers=alice.headers) for _ in range(3)]
    bobs = await http.get("/api/v1/_test/per-user", headers=bob.headers)
    assert [a.status_code for a in alices] == [200, 200, 429]
    assert bobs.status_code == 200  # same address, another user


async def test_s4_3_08_no_raw_address_or_email_in_keys_logs_or_headers(
    http: AsyncClient, clock: Clock, redis_client: Redis, caplog: pytest.LogCaptureFixture
) -> None:
    email = f"probe-{uuid.uuid4().hex[:8]}@example.com"
    with caplog.at_level(logging.DEBUG):
        answers = [
            await http.post("/api/v1/_test/by-email", json={"email": email}) for _ in range(3)
        ]
    keys = [key async for key in redis_client.scan_iter(match=f"{clock.prefix}:*")]
    logged = "\n".join(JsonFormatter().format(record) for record in caplog.records)
    headers = "\n".join(str(dict(answer.headers)) for answer in answers)
    assert [answer.status_code for answer in answers] == [200, 200, 429]
    assert keys
    for text in [*keys, logged, headers]:
        assert email not in text
    for text in [*keys, headers]:  # the access log records the address by design
        assert "127.0.0.1" not in text


async def test_s4_3_09_a_limited_request_never_reaches_the_handler(
    http: AsyncClient, clock: Clock
) -> None:
    handled.clear()
    email = {"email": f"x{uuid.uuid4().hex[:8]}@example.com"}
    answers = [await http.post("/api/v1/_test/by-email", json=email) for _ in range(3)]
    tights = [await http.get("/api/v1/_test/tight") for _ in range(3)]
    assert [a.status_code for a in answers + tights] == [200, 200, 429] * 2
    assert handled == ["by_email", "by_email", "tight", "tight"]


async def test_s4_3_10_waiting_after_a_429_shrinks_retry_after_and_denials_cost_nothing(
    http: AsyncClient, clock: Clock
) -> None:
    for _ in range(2):
        await http.get("/api/v1/_test/tight")
    waits = []
    for _ in range(3):
        waits.append((await http.get("/api/v1/_test/tight")).headers["Retry-After"])
        clock.now += timedelta(seconds=20)
    allowed = await http.get("/api/v1/_test/tight")  # 60 s after the burst
    assert waits == ["60", "40", "20"]
    assert allowed.status_code == 200


async def test_s4_3_11_openapi_documents_429_and_503_on_limited_routes(http: AsyncClient) -> None:
    paths = (await http.get("/openapi.json")).json()["paths"]
    assert {"429", "503"} <= set(paths["/api/v1/_test/tight"]["get"]["responses"])
    assert "429" in paths["/api/v1/_test/open"]["get"]["responses"]
    assert "503" not in paths["/api/v1/_test/open"]["get"]["responses"]


async def test_s4_3_13_switched_off_limits_count_nothing(
    db_connection: AsyncConnection,
) -> None:
    off = RateLimitSettings(enabled=False)
    async with api_client(db_connection, router, rate_limit=off) as client:
        answers = [await client.get("/api/v1/_test/tight") for _ in range(5)]
    assert {a.status_code for a in answers} == {200}
    assert "RateLimit-Limit" not in answers[0].headers
