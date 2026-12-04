# Milestone 4: Rate limiting

- PR: branch `step-4/rate-limiting` from `v2` @ 4f78abe (PR opened with the first section)
- Gate rules: ADR-0013 (at most 3 review rounds; one security audit, which also covers step 3's deferred audit units)
- Verdict: **IN PROGRESS**

Scenario plans below were written **before** the code (process rule). Ids map to test names
`test_s4_<section>_<nn>_...`.

## Section log

| # | Section | Status | Scenarios (pass / total) | Notes |
| --- | --- | --- | --- | --- |
| 4.1 | GCRA core: one Lua script, atomic, O(1) per key | ✅ | 14 / 14 | CI run 47398652947 (after F1, F2); 4.1-12 = that run |
| 4.2 | Policies and settings: per IP, per IP per route, per user per route, per email | ✅ | 10 / 10 | CI run 47399962463 (after F3); 4.2-10 = that run |
| 4.3 | `rate_limit(name)` dependency, headers, 429, fail closed/open | ✅ | 13 / 13 | CI run 47401657365 (after F4); 4.3-12 = that run |
| 4.4 | Wire policies to routes (auth + `/me`), carried items from step 3 | ✅ | 15 / 15 | CI run 47402866141 (Compose 4.4-10 included); 4.4-11 and 4.4-14 = that run |
| 4.5 | Load check: ±1 % at 500 req/s (exit criterion) | 🔄 | 0 / 4 | |

## Design decisions (proposed)

- **GCRA** (generic cell rate algorithm): one key per (policy, subject) holds the theoretical
  arrival time (TAT) as an integer of microseconds; the Lua script computes allow/deny,
  remaining and reset, and sets the key's TTL to the time until the bucket is full again.
  One `EVALSHA` per request for all its policies, all or nothing (`NOSCRIPT` reloads).
- **Time comes from Redis `TIME`** inside the script, one clock for every app instance;
  tests pass the time explicitly instead of sleeping (changed while building 4.1).
- **Rejected requests don't consume capacity** (ADR-0008): a denied check writes nothing, so a
  client hammering while limited is allowed again exactly when a cell frees. Hammering is
  contained by the per-IP global policy, not by extending the penalty (changed in 4.1).
- **Keys**: `rl:<policy>:<sha256(subject)[:32]>`; raw IPs and emails are never stored or
  logged (emails are normalised before hashing).
- **Fail mode per policy**: auth routes fail **closed** (503 `rate_limit.unavailable`),
  others **open**, configurable; one Redis error is logged once per incident, not per request.
- **No `KEYS`**: clearing a subject uses the exact key; admin reset uses `SCAN` with a match.
- **Lockout vs denial of service** (step 3 audit, review round 5 M1): per-IP and
  per-IP-per-email login limits are checked *before* the account failure counter, so one
  source can't keep re-locking an account; a distributed attacker still can lock it, which
  is the documented residual risk (signed-in owners can still end sessions, ADR-0012).
- **Argon2 work queue is bounded** (step 3 audit run 2): when the hash pool's queue is full,
  anonymous password checks get a fast 503 `auth.busy` instead of waiting, so floods can't
  starve signed-in users' re-entries; the bound is a setting.
- **Per-address-per-email login limit counts failures only** (found while wiring 4.4): a
  successful login gives its count back (`refunded_on_success`), so a user who logs in again
  after changing a password isn't limited, while a source guessing one account is stopped
  below the lockout threshold (`login_per_ip_email` burst 3 < `AUTH__LOCKOUT_THRESHOLD` 5,
  enforced at startup).
- **Re-entry routes** keep their per-session budget (ADR-0012, 409 `auth.reauth_busy`) and
  add per-user and per-IP limits on top; the rate limit runs before the reservation, so a
  429 never takes a budget slot.

## Scenario plan

### Section 4.1: GCRA core

| Id | Cat. | Scenario | Expected |
| --- | --- | --- | --- |
| 4.1-01 | C1 | Steady rate exactly at the limit | All allowed |
| 4.1-02 | C3 | Burst of `burst` requests at one instant, then one more | Burst allowed; next denied with correct `retry_after` |
| 4.1-03 | C3 | Request exactly when the TAT window frees one cell | Allowed (boundary), 1 µs earlier denied |
| 4.1-04 | C1 | Remaining and reset values | Match the GCRA formulas for several states |
| 4.1-05 | C7 | 200 concurrent checks on one key, limit 50 | Exactly 50 allowed (atomic script) |
| 4.1-06 | C8 | A client keeps sending while denied (ADR-0008: rejected requests don't consume capacity) | Each denial writes nothing; the client is allowed again exactly when a cell frees, not later |
| 4.1-07 | C10 | Key TTL | Expires after the burst window; memory per key constant |
| 4.1-08 | C9 | Redis down or timing out; the script cache flushed (`NOSCRIPT`) | Down: typed `RateLimiterUnavailable`; flushed: the script reloads and the check succeeds |
| 4.1-09 | C2 | Time going backwards between checks (a caller's clock behind another's); default time from Redis | Never negative remaining, no crash; without an explicit time the script uses Redis `TIME`, one clock for every instance |
| 4.1-10 | C6 | Subject with Redis-special characters, very long subject | Hashed key; fixed length |
| 4.1-11 | C1 | One round trip per check | Command counter = 1 |
| 4.1-13 | C10 | Two policies in one check, one of them exhausted | Denied; neither key changes (all or nothing); the decision reports the tighter policy |
| 4.1-14 | C2 | A policy with zero rate, burst or period | Refused when built (`ValueError`) |
| 4.1-12 | C12 | Earlier tests still pass | CI green |

### Section 4.2: Policies and settings

| Id | Cat. | Scenario | Expected |
| --- | --- | --- | --- |
| 4.2-01 | C1 | Defaults load; `.env.example` documents each policy | Valid |
| 4.2-02 | C2 | Rate 0, negative, burst < 1, unknown policy name | Refused at startup |
| 4.2-03 | C10 | Production safety: limits can't be disabled for auth routes in production | Safety problem reported |
| 4.2-04 | C1 | Per IP global, per IP per route, per user per route, per email (login) | Each counts its own subject |
| 4.2-05 | C6 | Email case / whitespace variants | Same key |
| 4.2-06 | C6 | Spoofed `X-Forwarded-For` from an untrusted client | Ignored; the real IP is limited |
| 4.2-07 | C3 | IPv6 | Limited per /64 (documented) |
| 4.2-08 | C5 | User A's limit | Never consumed by user B |
| 4.2-09 | C4 | Anonymous request to a per-user policy | Falls back to per-IP |
| 4.2-10 | C12 | Earlier tests still pass | CI green |

### Section 4.3: Dependency, headers, failure modes

| Id | Cat. | Scenario | Expected |
| --- | --- | --- | --- |
| 4.3-01 | C1 | Allowed request | `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset` |
| 4.3-02 | C3 | Denied request | 429 `rate_limit.exceeded`, `Retry-After` in whole seconds rounded up |
| 4.3-03 | C1 | Several policies on one route | The most restrictive wins in headers; any denial denies |
| 4.3-04 | C9 | Redis down on an auth route | 503 fail closed; no 500 |
| 4.3-05 | C9 | Redis down on another route | Request served (fail open), warning logged once |
| 4.3-06 | C9 | Redis recovers | Normal limiting resumes |
| 4.3-07 | C6 | Per-user denial not swallowed (old bug) | 429 reaches the client |
| 4.3-08 | C6 | No raw IP or email in keys, logs or headers | Checked |
| 4.3-09 | C1 | Limit checked before the body is parsed or a password hashed | No Argon2 work on 429 |
| 4.3-10 | C8 | Repeat calls after 429 | Denials don't extend the wait (ADR-0008); `Retry-After` shrinks with time; allowed again when it reaches 0 |
| 4.3-11 | C1 | OpenAPI documents 429 on limited routes | Present |
| 4.3-13 | C10 | Limiting switched off (development) | Nothing counted, no headers, every request served |
| 4.3-12 | C12 | Earlier tests still pass | CI green |

### Section 4.4: Routes and step 3 carry-overs

| Id | Cat. | Scenario | Expected |
| --- | --- | --- | --- |
| 4.4-01 | C1 | Login, signup, refresh, logout, logout-all, `/me/password`, `/me/sessions*` | Each has a named policy |
| 4.4-02 | C6 | Login brute force from one IP | Denied by the per-IP limit before the lockout fires |
| 4.4-03 | C6 | One IP keeps re-locking someone else's account | Per-IP-per-email limit (burst 3) hit before the lockout (5): the counter stops at 3, the account is never locked by that source; residual (distributed) risk documented |
| 4.4-03b | C11, C8 | A user logs in 5 times from one address (sign in again after a password change, several browsers) | Never limited: successful logins give their per-address-and-email count back |
| 4.4-04 | C6 | Re-entry guessing with a stolen token on all four re-entry routes | Per-user and per-IP limits on top of the per-session budget; a 429 takes no budget slot |
| 4.4-05 | C6 | Refresh token replay loop | Per-IP limit on `/auth/refresh` |
| 4.4-06 | C6 | Signup flood, and the signup-then-login account probe | Per-IP limits on both; same 202 body when allowed; probe made slow (closed for good in step 6) |
| 4.4-07 | C9, C7 | Argon2 queue full under an anonymous login flood | Fast 503 `auth.busy`, no queueing; a signed-in re-entry still gets checked |
| 4.4-08 | C3 | Queue bound at exactly its size and one more | Last fits; next 503 |
| 4.4-09 | C11 | Real user journey under normal use (incl. two typos and a double-click) | Never limited |
| 4.4-10 | C11 | Compose: hit the login limit on the real stack | 429 with headers |
| 4.4-11 | C10 | Rate limits don't change step 3 semantics | Step 3 tests unchanged |
| 4.4-12 | C2 | Settings for the queue bound and per-route policies out of range | Refused at startup |
| 4.4-13 | C5 | User A's re-entry limit | Never consumed by user B |
| 4.4-14 | C12 | Earlier tests still pass | CI green |

### Section 4.5: Load

| Id | Cat. | Scenario | Expected |
| --- | --- | --- | --- |
| 4.5-01 | C7 | 500 req/s for 60 s against a limited route | Accepted count within ±1 % of the policy |
| 4.5-02 | C7 | Several app instances sharing Redis | Same accuracy |
| 4.5-03 | C9 | p99 overhead of the check | Recorded |
| 4.5-04 | C12 | Earlier tests still pass | CI green |

## Failure log

| # | Found by | What failed | Cause | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| F1 | CI (run 47397623855, at 879f5c3) | 4.1-05: 200 concurrent checks raised `RateLimiterUnavailable: MaxConnectionsError`; Type check: an untyped `execute_command` call in 4.1-11 | (1) A real defect: redis-py's default pool raises when every connection is busy, so a burst would look like Redis being down, and auth routes fail closed. (2) Test typing | (1) `create_redis` uses a `BlockingConnectionPool` (wait up to `REDIS__POOL_TIMEOUT_SECONDS`, size `REDIS__MAX_CONNECTIONS`); the test fixture uses `create_redis`. (2) Typed local alias | Fixed (run 47398652947) |
| F2 | CI (run 47398167907, at 3cc411e) | 7 tests, including unrelated ones that ran next: `ResourceWarning: unclosed Connection` raised as errors | `Redis(connection_pool=pool)` doesn't own the pool, so `aclose()` left its connections open | `Redis.from_pool(pool)`: the client owns and closes the pool | Fixed (run 47398652947) |
| F3 | CI (run 47399517556, at 8d88292) | 7 tests of 4.2 and the type check: `'IPv4Address' object has no attribute 'ipv4_mapped'` | My code read `ipv4_mapped` on every address; only IPv6 addresses have it | Check it only on IPv6 addresses | Fixed (run 47399962463) |
| F4 | CI (run 47401103973, at d12ebd1) | 4.2-02 (6 variants): no `ValidationError`; 4.1-adjacent health tests 1.5-09/10: `_FakeRedis` has no `register_script` | (1) Test fault from 4.3: test settings now pass `rate_limit` explicitly, which overrides environment variables, so 4.2-02 no longer read them. (2) `RateLimiter` registered its script when built, so any app start needed a real Redis client | (1) 4.2-02 builds `Settings` from the environment, as at startup. (2) The script is registered on first use | Fixed (run 47401657365) |
| F5 | CI (run 47403887619, at f89bf71) | Type check: unused `type: ignore` in the load test | Test fault: redis-py's async `time()` is typed after all | Removed | Fixed (run RUNID) |
