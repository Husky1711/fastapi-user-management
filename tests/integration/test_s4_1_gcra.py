"""Step 4, section 4.1: the GCRA core against a real Redis (ADR-0008)."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from redis.asyncio import Redis

from app.infra.rate_limit import Policy, RateLimiter, RateLimiterUnavailable
from tests.db import SERVICES

pytestmark = SERVICES

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
SECOND = timedelta(seconds=1)
US = timedelta(microseconds=1)


def _policy(rate: int = 1, burst: int = 3, period: timedelta = SECOND) -> Policy:
    return Policy(name="test", rate=rate, period=period, burst=burst)


@pytest.fixture
def limiter(redis_client: Redis) -> RateLimiter:
    return RateLimiter(redis_client, prefix=f"t{uuid.uuid4().hex[:12]}")


async def test_s4_1_01_a_steady_rate_exactly_at_the_limit_is_always_allowed(
    limiter: RateLimiter,
) -> None:
    policy = _policy(rate=10, burst=1)
    interval = SECOND / 10
    decisions = [await limiter.check([(policy, "ip")], now=NOW + n * interval) for n in range(20)]
    assert all(decision.allowed for decision in decisions)


async def test_s4_1_02_a_burst_is_allowed_and_the_next_request_waits_one_interval(
    limiter: RateLimiter,
) -> None:
    policy = _policy(burst=5)
    burst = [await limiter.check([(policy, "ip")], now=NOW) for _ in range(5)]
    denied = await limiter.check([(policy, "ip")], now=NOW)
    assert all(decision.allowed for decision in burst)
    assert (denied.allowed, denied.retry_after, denied.remaining) == (False, SECOND, 0)


async def test_s4_1_03_a_cell_frees_exactly_one_interval_later(limiter: RateLimiter) -> None:
    policy = _policy(burst=2)
    for _ in range(2):
        await limiter.check([(policy, "ip")], now=NOW)
    early = await limiter.check([(policy, "ip")], now=NOW + SECOND - US)
    on_time = await limiter.check([(policy, "ip")], now=NOW + SECOND)
    assert (early.allowed, early.retry_after) == (False, US)
    assert on_time.allowed


async def test_s4_1_04_remaining_and_reset_follow_the_gcra_formulas(
    limiter: RateLimiter,
) -> None:
    policy = _policy(burst=4)
    seen = [await limiter.check([(policy, "ip")], now=NOW) for _ in range(4)]
    later = await limiter.check([(policy, "ip")], now=NOW + 2.5 * SECOND)
    assert [(d.limit, d.remaining, d.reset) for d in seen] == [
        (4, 3, 1 * SECOND),
        (4, 2, 2 * SECOND),
        (4, 1, 3 * SECOND),
        (4, 0, 4 * SECOND),
    ]
    # 2.5 s later 2 cells have freed; this request takes one, so 1 is left, and the bucket
    # is full again 2.5 s from now
    assert (later.allowed, later.remaining, later.reset) == (True, 1, 2.5 * SECOND)


async def test_s4_1_05_concurrent_checks_never_exceed_the_burst(limiter: RateLimiter) -> None:
    policy = _policy(burst=50)
    decisions = await asyncio.gather(
        *(limiter.check([(policy, "ip")], now=NOW) for _ in range(200))
    )
    assert sum(decision.allowed for decision in decisions) == 50


async def test_s4_1_06_denied_requests_consume_nothing(
    limiter: RateLimiter, redis_client: Redis
) -> None:
    policy = _policy(burst=1)
    key = limiter.key(policy, "ip")
    assert (await limiter.check([(policy, "ip")], now=NOW)).allowed
    stored = await redis_client.get(key)
    hammering = [
        await limiter.check([(policy, "ip")], now=NOW + n * SECOND / 10) for n in range(1, 10)
    ]
    assert not any(decision.allowed for decision in hammering)
    assert await redis_client.get(key) == stored  # denials wrote nothing
    assert (await limiter.check([(policy, "ip")], now=NOW + SECOND)).allowed


async def test_s4_1_07_one_key_per_subject_that_expires_once_the_bucket_refills(
    limiter: RateLimiter, redis_client: Redis
) -> None:
    policy = _policy(burst=3)
    for n in range(30):
        await limiter.check([(policy, "ip")], now=NOW + n * SECOND)
    keys = [key async for key in redis_client.scan_iter(match=f"{limiter.key(policy, '')[:-32]}*")]
    ttl_ms = await redis_client.pttl(limiter.key(policy, "ip"))
    assert len(keys) == 1
    assert 0 < ttl_ms <= 1000  # TTL = time until the bucket is full again (1 interval here)


async def test_s4_1_08_redis_down_is_a_typed_error_and_a_lost_script_reloads(
    limiter: RateLimiter, redis_client: Redis
) -> None:
    unreachable = Redis(host="127.0.0.1", port=1, socket_connect_timeout=1)
    try:
        with pytest.raises(RateLimiterUnavailable):
            await RateLimiter(unreachable).check([(_policy(), "ip")], now=NOW)
    finally:
        await unreachable.aclose()
    assert (await limiter.check([(_policy(), "ip")], now=NOW)).allowed
    await redis_client.script_flush()
    assert (await limiter.check([(_policy(), "ip")], now=NOW)).allowed  # NOSCRIPT: reloaded


async def test_s4_1_09_time_going_backwards_or_from_redis_never_breaks(
    limiter: RateLimiter,
) -> None:
    policy = _policy(burst=2)
    await limiter.check([(policy, "ip")], now=NOW)
    behind = await limiter.check([(policy, "ip")], now=NOW - 10 * SECOND)
    from_redis = await limiter.check([(policy, "other")])
    assert behind.remaining >= 0
    assert behind.reset >= timedelta(0)
    assert (from_redis.allowed, from_redis.remaining) == (True, 1)


async def test_s4_1_10_subjects_are_hashed_into_fixed_length_keys(limiter: RateLimiter) -> None:
    policy = _policy()
    odd = "a b\n*?[]:{}\x00" + "x" * 10_000
    keys = {limiter.key(policy, subject) for subject in (odd, "1.2.3.4", "user@example.com")}
    assert len(keys) == 3
    assert len({len(key) for key in keys}) == 1
    assert all("example" not in key and "1.2.3.4" not in key for key in keys)
    assert (await limiter.check([(policy, odd)], now=NOW)).allowed


async def test_s4_1_11_one_round_trip_per_check(
    limiter: RateLimiter, redis_client: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    policies = [(_policy(), "ip"), (Policy("other", 5, SECOND, 5), "user")]
    await limiter.check(policies, now=NOW)  # the script is loaded now
    calls: list[object] = []
    real: Callable[..., Awaitable[object]] = redis_client.execute_command  # untyped in redis-py

    async def counting(*args: object, **kwargs: object) -> object:
        calls.append(args[0])
        return await real(*args, **kwargs)

    monkeypatch.setattr(redis_client, "execute_command", counting)
    await limiter.check(policies, now=NOW + SECOND)
    assert calls == ["EVALSHA"]


async def test_s4_1_13_several_policies_are_all_or_nothing(
    limiter: RateLimiter, redis_client: Redis
) -> None:
    loose, tight = Policy("loose", 10, SECOND, 10), Policy("tight", 1, SECOND, 1)
    assert (await limiter.check([(loose, "ip"), (tight, "ip")], now=NOW)).allowed
    before = [await redis_client.get(limiter.key(p, "ip")) for p in (loose, tight)]
    denied = await limiter.check([(loose, "ip"), (tight, "ip")], now=NOW)
    after = [await redis_client.get(limiter.key(p, "ip")) for p in (loose, tight)]
    assert (denied.allowed, denied.limit, denied.retry_after) == (False, 1, SECOND)
    assert after == before


@pytest.mark.parametrize(
    ("rate", "period", "burst"), [(0, SECOND, 1), (1, SECOND, 0), (1, timedelta(0), 1)]
)
def test_s4_1_14_a_policy_needs_positive_rate_burst_and_period(
    rate: int, period: timedelta, burst: int
) -> None:
    with pytest.raises(ValueError, match="must be > 0"):
        Policy(name="bad", rate=rate, period=period, burst=burst)


async def test_s4_1_15_a_refund_gives_one_cell_back_and_never_below_empty(
    limiter: RateLimiter, redis_client: Redis
) -> None:
    """Review round 1 (step 4), M6: refund edge cases."""
    policy = _policy(burst=2)
    key = limiter.key(policy, "ip")
    await limiter.refund([(policy, "ip")], now=NOW)  # nothing stored: nothing happens
    assert await redis_client.get(key) is None
    for _ in range(2):
        await limiter.check([(policy, "ip")], now=NOW)
    assert not (await limiter.check([(policy, "ip")], now=NOW)).allowed
    await limiter.refund([(policy, "ip")], now=NOW)  # one back: one more allowed
    assert (await limiter.check([(policy, "ip")], now=NOW)).allowed
    assert 0 < await redis_client.pttl(key) <= 2000
    for _ in range(3):  # more refunds than requests: the key goes, never below empty
        await limiter.refund([(policy, "ip")], now=NOW)
    assert await redis_client.get(key) is None
    unreachable = Redis(host="127.0.0.1", port=1, socket_connect_timeout=1)
    try:
        with pytest.raises(RateLimiterUnavailable):
            await RateLimiter(unreachable).refund([(policy, "ip")], now=NOW)
    finally:
        await unreachable.aclose()
