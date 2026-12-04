"""Redis client (async)."""

import inspect

from redis.asyncio import BlockingConnectionPool, Redis

from app.core.config import RedisSettings


def create_redis(settings: RedisSettings) -> Redis:
    # Blocking pool: when every connection is busy, wait (bounded) rather than raise, so a
    # burst of rate-limit checks doesn't read as "Redis unavailable" (step 4, F1).
    pool = BlockingConnectionPool.from_url(
        settings.url.get_secret_value(),
        max_connections=settings.max_connections,
        timeout=settings.pool_timeout_seconds,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
        health_check_interval=30,
    )
    # from_pool: the client owns the pool, so aclose() also closes its connections.
    return Redis.from_pool(pool)


async def ping_redis(client: Redis) -> None:
    # redis-py types ping() as "awaitable or bool" because the same stub serves the sync client.
    result = client.ping()
    if inspect.isawaitable(result):
        await result
