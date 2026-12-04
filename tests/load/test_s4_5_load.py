"""Step 4, section 4.5: accuracy and cost of the limiter under load (roadmap exit criterion:
limits enforced within ±1 % at 500 req/s). Runs only with RUN_LOAD_TESTS=1 (a CI step of its
own), against a real Redis, on Redis's clock: no injected time here."""

import asyncio
import json
import os
import statistics
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis

from app.core.config import RedisSettings
from app.infra.rate_limit import Policy, RateLimiter
from app.infra.redis import create_redis
from tests.db import SERVICE_REDIS_URL

pytestmark = pytest.mark.skipif(
    not os.getenv("RUN_LOAD_TESTS"), reason="load test: set RUN_LOAD_TESTS=1"
)

SEND_RATE = 500  # requests per second offered, across all instances
SECONDS = 20
POLICY = Policy("load", rate=100, period=timedelta(seconds=1), burst=50)
REPORT = Path("load-report.json")


@dataclass
class Result:
    scenario: str
    instances: int
    sent: int
    allowed: int
    expected: float
    error_percent: float
    p50_ms: float
    p99_ms: float


async def _redis_seconds(client: Redis) -> float:
    # redis-py types time() for its sync and async clients at once
    seconds, micros = await client.time()  # type: ignore[misc]
    return int(seconds) + int(micros) / 1_000_000


async def _run(scenario: str, instances: int) -> Result:
    settings = RedisSettings(url=SecretStr(SERVICE_REDIS_URL))
    clients = [create_redis(settings) for _ in range(instances)]  # separate pools: instances
    prefix = f"load{uuid.uuid4().hex[:8]}"
    limiters = [RateLimiter(client, prefix=prefix) for client in clients]
    latencies: list[float] = []
    allowed = 0

    async def one(limiter: RateLimiter) -> None:
        nonlocal allowed
        started = time.perf_counter()
        decision = await limiter.check([(POLICY, "one-subject")])
        latencies.append(time.perf_counter() - started)
        allowed += decision.allowed

    total = SEND_RATE * SECONDS
    tasks: list[asyncio.Task[None]] = []
    try:
        begin = await _redis_seconds(clients[0])
        origin = time.perf_counter()
        for n in range(total):  # paced: request n is sent at n / SEND_RATE seconds
            delay = origin + n / SEND_RATE - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            tasks.append(asyncio.create_task(one(limiters[n % instances])))
        await asyncio.gather(*tasks)
        end = await _redis_seconds(clients[0])
    finally:
        for client in clients:
            await client.aclose()
    # GCRA lets through the burst, then one request per interval for the time it ran.
    expected = POLICY.burst + (end - begin) * POLICY.rate
    latencies.sort()
    return Result(
        scenario=scenario,
        instances=instances,
        sent=total,
        allowed=allowed,
        expected=round(expected, 1),
        error_percent=round(100 * abs(allowed - expected) / expected, 3),
        p50_ms=round(1000 * statistics.median(latencies), 2),
        p99_ms=round(1000 * latencies[int(0.99 * len(latencies))], 2),
    )


async def test_s4_5_01_limits_hold_within_one_percent_at_500_requests_a_second() -> None:
    """4.5-01 one instance, 4.5-02 four instances sharing Redis, 4.5-03 p99 cost recorded."""
    results = [await _run("4.5-01 one instance", 1), await _run("4.5-02 four instances", 4)]
    report = json.dumps([asdict(result) for result in results], indent=2)
    await asyncio.to_thread(REPORT.write_text, report)
    for result in results:
        assert result.sent == SEND_RATE * SECONDS
        assert result.error_percent <= 1.0, result
        assert result.p99_ms < 50, result  # generous for a shared CI runner; value recorded
