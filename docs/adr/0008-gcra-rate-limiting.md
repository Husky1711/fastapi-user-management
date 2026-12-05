# 0008. GCRA rate limiting in a Redis Lua script

- Status: Accepted
- Date: 2026-11-27

## Context

The legacy limiter is a sliding-window log in a Redis sorted set. It keys members by whole
seconds (so bursts in one second count once), records rejected requests, keeps every request
in memory (up to 100,000 entries per IP per day), pings Redis before every request and makes
up to 8 round trips per request. A bare `except` also swallows the per-user 429.

## Decision

Use the Generic Cell Rate Algorithm (GCRA), implemented as a single Lua script executed with
`EVALSHA`:

- One key per (policy, identity), storing a single timestamp — O(1) memory.
- Atomic check-and-update in one round trip; several policies checked in one script call.
- Rejected requests do not consume capacity.
- Returns remaining capacity and exact retry-after, used for `RateLimit-*` and `Retry-After` headers.
- Redis failure: fail **closed** on authentication routes, **open** elsewhere (configurable).

Identities: client IP (trusted-proxy aware), user id, and for login also the normalised email.

## Consequences

- Correct under concurrency and across any number of app instances.
- Smooth limiting without the burst-at-window-edge problem of fixed windows.
- The Lua script needs its own tests against a real Redis.
- GCRA expresses limits as rate + burst rather than "N per window"; settings document both.

## Amendment (step 4, review rounds 1 and 2)

A request is now checked in **two** atomic calls, not one: the address policies first, before
authentication (so a flood of invalid tokens is counted, review round 1, M1), then the
session and email policies (login checks the email ones in its service, once it has the
body). Costs, accepted:

- Up to two round trips per request, three for a successful login (the refund of the
  failure-only login policies). Still far below the old code's eight.
- If the second call denies, the address cells spent by the first call stay spent. Only the
  caller's own address pays, so this can't be used against anyone else.
- The `RateLimit-*` headers show the tightest policy seen across both calls.

Within each call, all policies are still checked all or nothing, and a denial writes nothing.

Redis failure: re-entry routes (logout-all, revoke, password change) fail **open** like
logout: without Redis, password guessing there is still bounded by the per-session budget
(ADR-0012), and they are the owner's remedies during an incident (review round 2, M4).
Login, signup and refresh still fail closed.

Supported Redis topology: a single node, or primary/replica with Sentinel. Not Redis Cluster:
one call's keys have no hash tags, so they may live on different shards (CROSSSLOT).
