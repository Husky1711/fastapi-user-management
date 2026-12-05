"""Rate limiting with the Generic Cell Rate Algorithm in one Redis Lua script (ADR-0008).

Each (policy, subject) key holds one number, the theoretical arrival time (TAT) in
microseconds. A policy allows `burst` requests at once and refills at `rate` per `period`:
the emission interval is `period / rate`, the tolerance `burst * interval`. A request is
allowed when `max(TAT, now) + interval - tolerance <= now`.

All policies of one request are checked in a single script call, all or nothing: a denied
request writes nothing, so rejected requests don't consume capacity. Time comes from Redis
`TIME` unless the caller passes it (tests), so every app instance shares one clock.
"""

import hashlib
import ipaddress
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from redis.commands.core import AsyncScript
from redis.exceptions import RedisError

from app.core.config import PolicySettings
from app.core.logging import get_logger

log = get_logger(__name__)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# KEYS: one per policy. ARGV[1]: now in µs, or "" to use Redis TIME. Then per policy, in
# KEYS order: emission interval and tolerance, both in µs.
# Returns: allowed (1/0), retry after (µs), then per policy: remaining, reset (µs).
_GCRA = """
local now = tonumber(ARGV[1])
if now == nil then
  local t = redis.call('TIME')
  now = tonumber(t[1]) * 1000000 + tonumber(t[2])
end
local allowed, retry_after = 1, 0
local new_tats, result = {}, {}
for i, key in ipairs(KEYS) do
  local interval = tonumber(ARGV[2 * i])
  local tolerance = tonumber(ARGV[2 * i + 1])
  local tat = tonumber(redis.call('GET', key) or now)
  if tat < now then tat = now end
  local new_tat = tat + interval
  local allow_at = new_tat - tolerance
  if allow_at > now then
    allowed = 0
    if allow_at - now > retry_after then retry_after = allow_at - now end
    new_tats[i] = tat
  else
    new_tats[i] = new_tat
  end
end
for i, key in ipairs(KEYS) do
  local interval = tonumber(ARGV[2 * i])
  local tolerance = tonumber(ARGV[2 * i + 1])
  local tat = new_tats[i]
  if allowed == 1 then
    -- '%.0f': Lua 5.1 would turn a µs timestamp into a string with '%.14g' and round it.
    local ttl_ms = math.max(1, math.ceil((tat - now) / 1000))
    redis.call('SET', key, string.format('%.0f', tat), 'PX', ttl_ms)
  end
  local remaining = math.floor((tolerance - (tat - now)) / interval)
  if remaining < 0 then remaining = 0 end
  result[#result + 1] = remaining
  result[#result + 1] = math.max(0, tat - now)
end
table.insert(result, 1, retry_after)
table.insert(result, 1, allowed)
return result
"""


# Give one request back to each key (a request that turned out to be legitimate, such as a
# successful login, for policies meant to count failures). KEYS and ARGV as above, without
# the tolerance: ARGV[1 + i] is the key's emission interval.
_REFUND = """
local now = tonumber(ARGV[1])
if now == nil then
  local t = redis.call('TIME')
  now = tonumber(t[1]) * 1000000 + tonumber(t[2])
end
for i, key in ipairs(KEYS) do
  local tat = tonumber(redis.call('GET', key))
  if tat ~= nil then
    tat = tat - tonumber(ARGV[1 + i])
    if tat <= now then
      redis.call('DEL', key)
    else
      local ttl_ms = math.max(1, math.ceil((tat - now) / 1000))
      redis.call('SET', key, string.format('%.0f', tat), 'PX', ttl_ms)
    end
  end
end
return 1
"""


@dataclass(frozen=True, slots=True)
class Policy:
    """`rate` requests per `period`, with up to `burst` at once."""

    name: str
    rate: int
    period: timedelta
    burst: int

    def __post_init__(self) -> None:
        if self.rate < 1 or self.burst < 1 or self.period <= timedelta(0):
            raise ValueError(f"rate-limit policy {self.name!r}: rate, burst and period must be > 0")

    @property
    def interval_us(self) -> int:
        return max(1, round(self.period / timedelta(microseconds=1) / self.rate))


@dataclass(frozen=True, slots=True)
class Decision:
    """The outcome for one request, reported for its most restrictive policy."""

    allowed: bool
    limit: int  # that policy's burst
    remaining: int
    reset: timedelta  # until that policy is back to its full burst
    retry_after: timedelta  # zero when allowed


class RateLimiterUnavailable(Exception):
    """Redis couldn't answer; the caller decides whether to fail open or closed."""


class LimiterHealth:
    """Logs a Redis outage once when it starts and once when it ends, not per request."""

    def __init__(self) -> None:
        self.failing = False

    def failed(self, error: RateLimiterUnavailable) -> None:
        if not self.failing:
            self.failing = True
            log.warning("rate limiter unavailable", error=str(error))

    def succeeded(self) -> None:
        if self.failing:
            self.failing = False
            log.info("rate limiter recovered")


class RateLimiter:
    def __init__(
        self, redis: Redis, *, prefix: str = "rl", clock: Callable[[], datetime] | None = None
    ) -> None:
        """`clock` is for tests; by default time comes from Redis, shared by every instance."""
        self._redis = redis
        self._prefix = prefix
        self._clock = clock
        self._scripts: dict[str, AsyncScript] = {}  # by source, registered on first use

    def key(self, policy: Policy, subject: str) -> str:
        """Fixed-length key: the subject (IP, email, user id) is hashed, never stored."""
        digest = hashlib.sha256(subject.encode()).hexdigest()[:32]
        return f"{self._prefix}:{policy.name}:{digest}"

    async def check(
        self, checks: Sequence[tuple[Policy, str]], *, now: datetime | None = None
    ) -> Decision:
        """Check (and if allowed, count) one request against every policy, atomically."""
        if not checks:
            raise ValueError("at least one policy to check")
        raw = await self._run(
            _GCRA, checks, lambda p: [p.interval_us, p.burst * p.interval_us], now
        )
        return _decide([policy for policy, _ in checks], [int(value) for value in raw])

    async def refund(
        self, checks: Sequence[tuple[Policy, str]], *, now: datetime | None = None
    ) -> None:
        """Give back one request per key, once it proved legitimate (never below empty)."""
        if checks:
            await self._run(_REFUND, checks, lambda p: [p.interval_us], now)

    async def forget(self, checks: Sequence[tuple[Policy, str]]) -> None:
        """Empty these buckets (the subject proved legitimate, e.g. a password reset)."""
        if checks:
            try:
                await self._redis.delete(*[self.key(policy, subject) for policy, subject in checks])
            except RedisError as error:
                raise RateLimiterUnavailable(type(error).__name__) from error

    async def _run(
        self,
        source: str,
        checks: Sequence[tuple[Policy, str]],
        per_policy: Callable[[Policy], list[int]],
        now: datetime | None,
    ) -> Any:  # the script's reply: a list for the check, 1 for the refund
        moment = now if now is not None else (self._clock() if self._clock else None)
        args: list[int | str] = ["" if moment is None else _to_us(moment)]
        for policy, _ in checks:
            args += per_policy(policy)
        keys = [self.key(policy, subject) for policy, subject in checks]
        try:
            if source not in self._scripts:  # EVALSHA, reloaded on NOSCRIPT
                self._scripts[source] = self._redis.register_script(source)
            return await self._scripts[source](keys=keys, args=args)
        except RedisError as error:
            raise RateLimiterUnavailable(type(error).__name__) from error


def _decide(policies: list[Policy], raw: list[int]) -> Decision:
    allowed, retry_after = raw[0] == 1, raw[1]
    per_policy = [(policies[i], raw[2 + 2 * i], raw[3 + 2 * i]) for i in range(len(policies))]
    policy, remaining, reset = min(per_policy, key=lambda item: (item[1], -item[2]))
    return Decision(
        allowed=allowed,
        limit=policy.burst,
        remaining=remaining,
        reset=timedelta(microseconds=reset),
        retry_after=timedelta(microseconds=retry_after),
    )


def _to_us(moment: datetime) -> int:
    # Integer arithmetic: timestamp() goes through a float and can lose a microsecond.
    return (moment - _EPOCH) // timedelta(microseconds=1)


def policy(name: str, settings: PolicySettings) -> Policy:
    return Policy(name=name, rate=settings.rate, period=settings.period, burst=settings.burst)


# Subjects: what a policy counts. The limiter hashes them; they are never stored or logged.


_warned: list[bool] = []


def _warn_unknown_address() -> None:
    """Once per process: every caller without an address shares one bucket, which usually
    means the proxy in front isn't trusted (`FORWARDED_ALLOW_IPS`) (review round 2, L7)."""
    if not _warned:
        _warned.append(True)
        log.warning("client address unknown: such callers share one rate-limit bucket")


def ip_subject(ip: str | None) -> str:
    """IPv4 per address; IPv6 per /64, the block one customer usually holds, so rotating
    through a single allocation doesn't escape the limit. Unknown callers share one bucket."""
    if ip is None:
        _warn_unknown_address()
        return "ip:unknown"
    address = ipaddress.ip_address(ip)
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:  # ::ffff:a.b.c.d is that IPv4 address
            return f"ip:{address.ipv4_mapped}"
        return f"ip6:{ipaddress.IPv6Network((address, 64), strict=False)}"
    return f"ip:{address}"


def email_subject(raw: str) -> str:
    """Case- and space-insensitive, like the unique email column (citext)."""
    return f"email:{raw.strip().casefold()}"


def ip_email_subject(ip: str | None, raw_email: str) -> str:
    return f"{ip_subject(ip)}|{email_subject(raw_email)}"


def session_subject(session_id: UUID | None, ip: str | None) -> str:
    """Per signed-in session (family), not per user: a stolen session can only spend its
    own allowance, never block the owner's other sessions (step 4 audit run 5). An
    anonymous caller is counted by address instead."""
    return ip_subject(ip) if session_id is None else f"session:{session_id}"
