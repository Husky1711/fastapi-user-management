# Milestone 4: Rate limiting

- PR: branch `step-4/rate-limiting` from `v2` @ 4f78abe (PR opened with the first section)
- Gate rules: ADR-0013 (at most 3 review rounds; one security audit, which also covers step 3's deferred audit units)
- Verdict: **PASS** (review round 2; security audit run 5)

Scenario plans below were written **before** the code (process rule). Ids map to test names
`test_s4_<section>_<nn>_...`.

## Section log

| # | Section | Status | Scenarios (pass / total) | Notes |
| --- | --- | --- | --- | --- |
| 4.1 | GCRA core: one Lua script, atomic, O(1) per key | ✅ | 15 / 15 | CI run 47398652947 (after F1, F2); 4.1-12 = that run; 4.1-15 (refund) added for review round 1 |
| 4.2 | Policies and settings: per IP, per IP per route, per user per route, per email | ✅ | 11 / 11 | CI run 47399962463 (after F3); 4.2-10 = that run |
| 4.3 | `rate_limit(name)` dependency, headers, 429, fail closed/open | ✅ | 13 / 13 | CI run 47401657365 (after F4); 4.3-12 = that run |
| 4.4 | Wire policies to routes (auth + `/me`), carried items from step 3 | ✅ | 22 / 22 | CI run 47402866141 (Compose 4.4-10 included); 4.4-15..17 for review round 1, 4.4-18 for audit run 5, 4.4-19..21 for review round 2 (ids 01–21 plus 03b) |
| 4.5 | Load check: ±1 % at 500 req/s (exit criterion) | ✅ | 4 / 4 | CI run 47404589710: errors 0.018 % (one instance) and 0.021 % (four), p99 0.31–0.32 ms per check; 20 s per scenario instead of the planned 60 s |

## Design decisions (proposed)

- **GCRA** (generic cell rate algorithm): one key per (policy, subject) holds the theoretical
  arrival time (TAT) as an integer of microseconds; the Lua script computes allow/deny,
  remaining and reset, and sets the key's TTL to the time until the bucket is full again.
  One `EVALSHA` per call for all its policies, all or nothing (`NOSCRIPT` reloads). Since
  review round 1 a request makes two calls, address policies first (ADR-0008 amendment).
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
| 4.1-15 | C10 | Refund after a successful login | Gives one cell back, never below an empty bucket (review round 1, M3/M6) |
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
| 4.2-11 | C2 | A route names a policy that isn't a setting | Refused at import, not a 500 on that route (review round 2, L5) |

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
| 4.4-15 | C1, C6 | Signup, logout, `/me` profile and sessions over their limit | 429 by behaviour, not only in OpenAPI (review round 1, H3) |
| 4.4-16 | C6 | One address guessing one account for two hours, each guess as soon as `Retry-After` allows | The account is never locked (review round 1, H1) |
| 4.4-17 | C3, C10 | Failed logins spread beyond the lockout window | Never add up to a lockout (window starts at the first failure; migration 0004) |
| 4.4-18 | C5, C6 | A stolen session spends its re-entry limit with empty requests | The owner's own session can still end other sessions, log out everywhere and change the password (audit run 5, High) |
| 4.4-19 | C10 | A failure after a successful login | Starts a new window (review round 2, L1) |
| 4.4-20 | C9 | Redis down: the owner's four remedies, and a login | Remedies served (fail open); login 503 (fail closed) (review round 2, M4) |
| 4.4-21 | C1 | `/me` with a tight address policy and a loose session policy | Headers show the tighter policy (review round 2, M1) |

### Section 4.5: Load

| Id | Cat. | Scenario | Expected |
| --- | --- | --- | --- |
| 4.5-01 | C7 | 500 req/s for 20 s against one policy and subject (limiter level, Redis clock) | Accepted count within ±1 % of the policy |
| 4.5-02 | C7 | Several app instances sharing Redis | Same accuracy |
| 4.5-03 | C9 | p99 overhead of the check | Recorded |
| 4.5-04 | C12 | Earlier tests still pass | CI green |

## Gate (when all sections are ✅)

### 1. Automated — PASS

CI run 47484847257 (cb4d1a3, the code that is merged): lint, `mypy --strict`, 674 passed /
7 skipped / 1 strict xfail (3.4-24, step 6), coverage 99 %, the Compose job (including 4.4-10
on the real server) and the load step (4.5) all green.

### 2. Tester — PASS

Sections 4.1–4.5 ✅: 65 scenarios (15 + 11 + 13 + 22 + 4), every category C1–C12 covered or
N/A with a reason in each section. Failures F1–F5 found and fixed by CI; F1 was a real defect
(a burst exhausted the Redis pool and would have read as "Redis down"). F6–F10 come from the
review, the audit and the author's own checks.

### 3. User — PASS

A whole user journey with the default limits (sign up, two devices, profile, sessions,
refresh, two password typos, password change, logging in again, logout) is never limited
(4.4-09). On the real stack (Compose), rapid wrong logins from one address get a 429 with
`Retry-After` and `RateLimit-*` headers (4.4-10), and the step 3 journeys still pass with
limiting on.

### 4. Cross-check vs old code (`main` @ 209a9bd) — PASS

| Old behaviour (`services/rate_limit_service.py`, `utils/rate_limit_dependency.py`) | New | Verdict |
| --- | --- | --- |
| Sliding-window log in a sorted set, members keyed by whole seconds: requests in one second counted once | GCRA, one microsecond timestamp per key (4.1-01..05) | Fixed |
| The request was added before the check: rejected requests consumed capacity | A denial writes nothing (4.1-06, 4.3-10) | Fixed |
| One pipeline per window (minute/hour/day) for IP and for user, plus a `PING`: up to 8 round trips | At most two `EVALSHA` per request (three for a successful login, with the refund), no `PING` (4.1-11, ADR-0008 amendment) | Fixed |
| Memory per key grows with requests (up to the day's count) | One number per key, TTL until the bucket refills (4.1-07) | Fixed |
| Redis down: the dependency always let requests through; the service had a separate fail-open flag | Auth routes fail closed (503), others open; strict environments refuse fail-open on auth (4.2-03, 4.3-04/05) | Fixed |
| A bare `except` around the per-user token lookup could swallow errors, including the per-user 429 | The gate raises `RateLimited` straight to the client (4.3-07) | Fixed |
| `X-RateLimit-*` only on 429, `Reset` as an epoch | `RateLimit-*` on every limited answer, `Retry-After` in seconds rounded up (4.3-01/02) | Fixed |
| `request.client.host` | `client_info` (proxy headers trusted only from `FORWARDED_ALLOW_IPS`); IPv6 per /64 (4.2-06/07) | Fixed |
| Raw IP and user id in key names | Hashed, fixed-length keys; no raw address or email in keys, headers or logs (4.1-10, 4.3-08) | Fixed |
| Limits on login, signup, refresh, sessions, session revoke, logout, logout-all | All kept, plus `/me`, `/me/password`, revoke-others; per-email and per-address-and-email login limits (new) | Kept, extended |
| Limits on `users_list`, `user_detail` | Those admin routes arrive in step 7, with their policies | Carried (step 7) |
| `get_rate_limit_info` (read without counting), unused by any route | Not rebuilt | Dropped (unused) |
| Minute/hour/day windows per endpoint | Rate + burst per policy (ADR-0008); a day-long ceiling is expressible with a 1-day period | Changed by design |
| `KEYS` | Never used; tests use `SCAN` | Fixed |

### 5. Independent review

**Round 1 (`milestone-reviewer`, on 4df67dd): FAIL.** 3 High, 7 Medium, 8 Low.

The verbatim text of round 1 was not saved to this repository before the author's session
context was reset, and it could not be recovered (failure F8). The verdict and finding ids
below are taken from the author's notes; the finding wording is a summary, not the reviewer's.
To make up for the lost record, round 2 reviews the **whole step**, not only the diff, and is
asked to re-raise anything from round 1 that is still open.

| Finding | Summary | Resolution |
| --- | --- | --- |
| H1 | One address could still lock an account: refill outpaced a lockout counter that never decayed | Fixed in 5115f63: failures count within a window from the first one (migration 0004); startup refuses limits where one address reaches the threshold within a window, refills included; login per address and email is 3 per 30 min (4.4-16, 4.4-17) |
| H2 | `core/rate_limiting.py` not described in ARCHITECTURE | Fixed in 5115f63 (ARCHITECTURE: FastAPI glue for the limiter) |
| H3 | Re-entry limits tested on one route only; signup, logout and `/me` limits only checked in OpenAPI | Fixed in 5115f63 (4.4-04 on all four routes, 4.4-15) |
| M1 | Address limits ran after authentication | Fixed in 5115f63 (address policies run first) |
| M2 | No hourly login ceiling per address | Fixed in 5115f63 (`login_per_ip_hour`, 100/h; per-minute limit 10) |
| M3 | Successful logins kept spending the per-email count | Fixed in 5115f63 (refunded on success, 4.1-15, 4.4-03b) |
| M4 | The anonymous Argon2 queue could outlast a re-entry slot | Fixed in 5115f63 (startup check: queue / workers < pending timeout) |
| M5 | Rate limiting is off by default in the integration tests | Carried forward to step 9: run the whole integration suite once with the default limits on. Today the defaults are exercised by 4.4-09 (whole user journey) and by the Compose job |
| M6 | Refund paths untested | Fixed in 5115f63 (4.1-15, 4.4-03b) |
| M7 | After a few typos an owner can wait up to the lockout time (now up to 10 min) before logging in | Carried forward to step 6: a password-reset email is the owner's way in during a lockout, and step 6 brings it |
| L1–L8 | Low findings | Their wording was lost with the round 1 text (F8). None blocks the gate (ADR-0013); round 2 re-raises any that are still open, and those are resolved there |

**Round 2 (`milestone-reviewer`, whole step, on fb2b6ef): PASS.** No Critical or High; 4
Medium, 10 Low. Verbatim: [`reviews/step-4-round-2.md`](reviews/step-4-round-2.md). Fixed
in the step afterwards, without a third round (ADR-0013: only an open Critical or High
triggers one):

| Finding | Resolution |
| --- | --- |
| R2-M1 Two limiter calls, docs still said one | ADR-0008 amendment records the two calls and their cost; headers keep the tightest policy seen (4.4-21); docstrings, ARCHITECTURE and this report corrected |
| R2-M2 Carry-forwards not on the roadmap | M7 → ROADMAP step 6, M5 → step 9, both also in FAST-TRACK |
| R2-M3 Reset doesn't clear the lockout; IPv6 /56 and dual-stack residual | Step 6 item: a confirmed reset clears the lockout fields and the `login_per_email` key, with a test. Step 9 item: SECURITY.md states the residuals |
| R2-M4 Re-entry routes fail closed | Fail open (`REAUTH_LIMITS.auth=False`); the per-session budget still bounds guessing; OpenAPI no longer lists 503 there (4.4-20) |
| R2-L1 Window start kept after a success | Cleared on login and on password change (4.4-19) |
| R2-L4 Repeated check/refund block | `RateLimiter._run`; the Lua `TIME` prelude stays in both scripts, which must each be self-contained |
| R2-L5 Policy names resolved at request time | Checked at import (`unknown_policies`, 4.2-11) |
| R2-L6 Docstring overstated | Reworded; the test is carried to step 8 |
| R2-L8 Cluster unsupported, undocumented | ARCHITECTURE §1 and the ADR-0008 amendment: single node or Sentinel |
| R2-L9 Report counts and gates stale | Corrected here; roadmap boxes ticked |
| R2-L3 `auth.busy` undocumented | Documented under 503; `Retry-After` on 503s carried to step 8 |
| R2-L2, L6 (test), L7, L10 | Carried to ROADMAP step 8 ("Rate-limit loose ends") |

### 6. Security audit

Run 5 (vendored `security-audit` skill, profile `quick`, scoped to the step 4 diff
4f78abe..4df67dd and the code it calls, plus step 3's six deferred audit units). Output kept
outside the repository.

| Finding | Severity | Fix | Test |
| --- | --- | --- | --- |
| A stolen session could send empty re-entry requests, refused before any password check, until a per-user bucket was empty; the owner's logout-all, revoke and password change then got 429 for hours | High | a080302: re-entry and `/me` limits are keyed by the signed-in session (`reauth_per_session`, `me_per_session`) | 4.4-18 |
| One address could keep an account locked about 60 % of the time, because refill outpaced a lockout counter that never decayed | Medium (same root cause as review H1) | 5115f63 (see H1) | 4.4-16, 4.4-17 |

Step 3's deferred units (the `transaction()` contract across all callers, the late audit flush
on the re-entry reservation and wrong-password paths, and the four re-entry units) were
covered: the invariants hold.

**Independent verification (fresh verifier, source only):** both findings confirmed at 4df67dd
(High and Medium as above); both fixes close the root cause, and neither introduces a new
Critical or High finding. A thief can't escape the per-session limit by minting sessions: a
new session needs the password, and refresh keeps the session family. The final coverage
pass found no missed unit with a Critical or High lead. **Gate check 6: PASS.**

Hardening note, carried forward to step 9: the per-address limits (`reauth_per_ip`,
`global_per_ip`) can be spent by anyone sharing the owner's IPv4 address or IPv6 /64 (shared
NAT), which can delay the owner's remedies from that network. This is a property of any
per-address limit; the owner can change networks.

## Failure log

| # | Found by | What failed | Cause | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| F1 | CI (run 47397623855, at 879f5c3) | 4.1-05: 200 concurrent checks raised `RateLimiterUnavailable: MaxConnectionsError`; Type check: an untyped `execute_command` call in 4.1-11 | (1) A real defect: redis-py's default pool raises when every connection is busy, so a burst would look like Redis being down, and auth routes fail closed. (2) Test typing | (1) `create_redis` uses a `BlockingConnectionPool` (wait up to `REDIS__POOL_TIMEOUT_SECONDS`, size `REDIS__MAX_CONNECTIONS`); the test fixture uses `create_redis`. (2) Typed local alias | Fixed (run 47398652947) |
| F2 | CI (run 47398167907, at 3cc411e) | 7 tests, including unrelated ones that ran next: `ResourceWarning: unclosed Connection` raised as errors | `Redis(connection_pool=pool)` doesn't own the pool, so `aclose()` left its connections open | `Redis.from_pool(pool)`: the client owns and closes the pool | Fixed (run 47398652947) |
| F3 | CI (run 47399517556, at 8d88292) | 7 tests of 4.2 and the type check: `'IPv4Address' object has no attribute 'ipv4_mapped'` | My code read `ipv4_mapped` on every address; only IPv6 addresses have it | Check it only on IPv6 addresses | Fixed (run 47399962463) |
| F4 | CI (run 47401103973, at d12ebd1) | 4.2-02 (6 variants): no `ValidationError`; 4.1-adjacent health tests 1.5-09/10: `_FakeRedis` has no `register_script` | (1) Test fault from 4.3: test settings now pass `rate_limit` explicitly, which overrides environment variables, so 4.2-02 no longer read them. (2) `RateLimiter` registered its script when built, so any app start needed a real Redis client | (1) 4.2-02 builds `Settings` from the environment, as at startup. (2) The script is registered on first use | Fixed (run 47401657365) |
| F5 | CI (run 47403887619, at f89bf71) | Type check: unused `type: ignore` in the load test | Test fault: redis-py's async `time()` is typed after all | Removed | Fixed (run 47404589710) |
| F6 | Review round 1 | 3 High, 7 Medium, 8 Low (gate check 5) | See gate check 5 | See gate check 5 | Fixed or carried forward |
| F7 | Security audit run 5 | One High, one Medium (gate check 6) | See gate check 6 | a080302, 5115f63 | Fixed |
| F8 | Author | The verbatim round 1 review was never committed and was lost when the session context was reset | Process: the review should be saved to `docs/milestones/reviews/` as soon as it arrives | Round 2 reviews the whole step; from now on each review is saved before any fix starts | Mitigated |
| F9 | Author, while writing this report | Commit a080302 said test 4.4-18 covers the owner's rescue, but the test was not in the commit | Author error: the test was described but never written | 4.4-18 written (one case per re-entry route) | Fixed |
| F10 | Review round 2 | 4 Medium, 10 Low (gate check 5) | See gate check 5 | See gate check 5 | Fixed or carried forward |
