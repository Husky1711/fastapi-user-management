"""Step 4, section 4.2: one user's limit is never spent by another (real Redis)."""

import uuid
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis

from app.infra.rate_limit import Policy, RateLimiter, session_subject
from tests.db import SERVICES

pytestmark = SERVICES

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


async def test_s4_2_08_user_a_never_spends_user_bs_limit(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, prefix=f"t{uuid.uuid4().hex[:12]}")
    me_policy = Policy("me_per_session", rate=1, period=timedelta(minutes=1), burst=2)
    a, b = (
        session_subject(uuid.uuid4(), "203.0.113.9"),
        session_subject(uuid.uuid4(), "203.0.113.9"),
    )
    spent = [await limiter.check([(me_policy, a)], now=NOW) for _ in range(3)]
    other = await limiter.check([(me_policy, b)], now=NOW)
    assert [decision.allowed for decision in spent] == [True, True, False]
    assert (other.allowed, other.remaining) == (True, 1)  # same address, separate users
