# Roadmap

How we get from the current code (reviewed at commit `209a9bd`, rated 4/10) to the target in
`docs/VISION.md` and `docs/ARCHITECTURE.md`.

**Rules**

- All work happens on the `v2` integration branch; `main` keeps the legacy code untouched until
  release (ADR-0007).
- One step = one branch off `v2` = one pull request into `v2`. Large steps may split into
  several PRs; each PR still leaves `v2` installable with CI green.
- Each step is split into sections. Each section is tested against the full scenario checklist
  before the next one starts (`docs/milestones/README.md`).
- A step is done only when every task is ticked, its exit criteria are met, **and it passes the
  step gate** (`docs/milestones/README.md`) with an independent scorecard where every touched
  area is ≥ 9 (or carried to a named later step). The next step then starts automatically.
- Tick boxes in this file in the same PR that does the work.
- If a step reveals that the plan is wrong, change this file in that PR and say why.

## Status

| Step | Title | Status |
| --- | --- | --- |
| 0 | Foundation docs | ✅ Done |
| 1 | Project skeleton & tooling | ✅ Done (review round 5: 9.0/10) |
| 2 | Database foundation | ✅ Done (review round 3: 8.9/10; Scalability 8 carried to step 3) |
| 3 | Authentication core | ✅ Done (review round 10: 9.0/10) |
| 4 | Rate limiting | ✅ Done (review round 2: 8.4/10, areas at 8 fixed or carried) |
| 5 | Organizations, memberships & permissions | ✅ Built (final gate pending) |
| 6 | Account lifecycle & email | ✅ Built (final gate pending) |
| 7 | Platform admin, audit log & events | ✅ Built (final gate pending; events in v1.1) |
| 8 | API polish, performance & operations | ✅ Built (final gate pending; metrics and load test in v1.1) |
| 9 | Security hardening & review | ✅ Built (final gate pending) |
| 10 | Template release (v1.0.0) | ⬜ Not started |

## Strategy: rebuild beside, then switch

The agreed decisions (PostgreSQL, UUID keys, multi-org memberships, permissions as data, a
new API shape) change the data model and every endpoint. Patching the old code in place would
mean rewriting each file twice. So:

0. `main` is not touched until release. Anything that runs the old API (e.g.
   `user_management_UI`) keeps using `main`.
1. `v2` starts clean: step 1 deletes the old code from the branch. It stays complete on `main`
   for reference and cross-checking.
2. Steps 1–8 build the new app in `app/` from scratch, test-first, in the target architecture.
3. Step 10 merges `v2` into `main` as the v1.0.0 release.

Known bugs in the old code (from the review) are **not** fixed on `main`; each one is
listed below against the step where the new code makes it impossible, so nothing is lost.

---

## Step 0 — Foundation docs

**Goal:** agree the vision and rules before writing code.

- [x] `CLAUDE.md` — working rules for developers and AI agents
- [x] `docs/VISION.md` — purpose, scope, measurable 10/10 bar
- [x] `docs/ARCHITECTURE.md` — target stack, layers, domain model, conventions
- [x] `docs/ROADMAP.md` — this file
- [x] `docs/adr/` — the decisions agreed so far
- [x] Pull request template
- [x] Testing, logging and scoring process (`docs/milestones/README.md`, `SCORECARD.md`)
- [x] Security audit skill vendored and pinned (`.claude/skills/security-audit/`)

**Exit criteria:** reviewed and merged by the project owner.

---

## Step 1 — Project skeleton & tooling

**Goal:** an empty-but-production-shaped app that installs, starts, lints, type-checks and
tests in CI.

- [x] Remove the old code from `v2` (it stays on `main` for reference)
- [x] `pyproject.toml` managed by `uv`; Python 3.12+
- [x] `uv.lock` committed (generated in CI, checksum-verified); CI and Docker use `uv sync --locked`
- [x] `app/` skeleton matching `docs/ARCHITECTURE.md` §3 (empty packages with `__init__.py`)
- [x] `app/core/config.py` — `Settings` with nested sections; `.env.example` listing every variable
- [x] Safety check for staging and production: startup fails on default/short JWT secret, default DB credentials or debug on; `CORS *` + credentials rejected everywhere
- [x] `app/core/logging.py` — JSON logs to stdout; `app/core/middleware.py` — request id, security headers, access log, error boundary (pure ASGI)
- [x] `app/core/errors.py` — `AppError` hierarchy and RFC 9457 handlers for app, validation and unexpected errors
- [x] `app/api/health.py` — `/health/live`, `/health/ready` (checks DB + Redis)
- [x] `app/main.py` — `create_app()` factory with lifespan (no `on_event`)
- [x] `Dockerfile` (multi-stage, non-root user) and `docker-compose.yml` (app, Postgres 16, Redis 7)
- [x] `ruff`, `mypy --strict`, `pytest` configured in `pyproject.toml`
- [x] `Makefile` (or `justfile`) with `install`, `run`, `lint`, `typecheck`, `test`, `migrate`
- [x] GitHub Actions: lint, type-check, test with Postgres + Redis services, on every PR
- [x] First tests: app starts, health endpoints, error format, production safety check

**Fixes from review:** missing `pydantic-settings` dependency; `settings.environment`
AttributeError; `config_manager.py` copying files that don't exist; deprecated `on_event`;
five stacked `BaseHTTPMiddleware` layers; logs written to local files; default secrets
accepted in production; README referring to a missing `.env.example`.

**Exit criteria:** `docker compose up` serves `/health/ready` = 200; CI green; coverage
reported.

---

## Step 2 — Database foundation

**Goal:** the full v1 schema in PostgreSQL, managed by Alembic, with tested repositories.

- [x] Async engine + session factory; `get_db` dependency (one session per request) and `transaction(session)`, the one unit of work per service call
- [x] Models per `docs/ARCHITECTURE.md` §4: users, organizations, memberships, roles, permissions, role_permissions, sessions, one_time_tokens, invitations, audit_logs
- [x] `citext` extension, enums / CHECK constraints, `ON DELETE` rules, unique and supporting indexes
- [x] Alembic configured for async; initial migration; `downgrade` works
- [x] Seed migration for permissions and system roles (`owner`, `admin`, `member`)
- [x] CLI command to create the first platform admin (`python -m app.cli create-admin`)
- [x] Repository base with tenant scoping helpers
- [x] Test fixtures: per-test transaction rollback against a real Postgres
- [x] CI runs `alembic upgrade head` then `alembic downgrade base` then `upgrade head` again

**Fixes from review:** free-text roles; nullable `organization_id` defaulting to 1; missing
composite index on refresh tokens; no index on `expires_at`; naive vs aware datetimes;
fake default phone number; duplicated `device_info`/`user_agent`; no FK delete rules; no soft
delete; no migrations; lockout columns unused.

**Exit criteria:** migrations round-trip in CI; every repository method has a test.

---

## Step 3 — Authentication core

**Goal:** secure sign-up, login, refresh, logout and session management.

- [x] `core/security.py`: PyJWT encode/decode with `iss`, `aud`, `jti`, `sid` (Argon2id hash/verify and `password_needs_rehash` already built in step 2)
- [x] Record `last_login_at` on users (new migration; the old code's `last_login`, deferred from step 2) and rehash on login when `password_needs_rehash`
- [x] Bound concurrent Argon2 work (a settings-sized semaphore around hash/verify, 64 MiB each), and don't hold a pool connection idle in a transaction while hashing (end the dependencies' read transaction first, or hash before any read), with tests (from step 2 review, R1-08, R2-03)
- [x] Scenarios for the unit of work under auth: the current user changed and then the block fails (e.g. a failed-login counter); two concurrent signups over HTTP where a dependency read first (savepoint branch) (from step 2 review, R3-06, R3)
- [x] Decide internationalised (IDN) email domains: IDNA-encode or keep refusing, and record it (from step 2 review, R1-18)
- [x] Dummy Argon2 verify for unknown emails (no Argon2 timing difference; the small DB-write difference on a wrong password for an existing account is carried to steps 4 and 6)
- [x] `get_current_user` dependency — the **only** place a token is decoded and a user loaded
- [x] `client_info` dependency — IP (trusted proxy aware) and user agent
- [x] `POST /auth/signup` (behind `AUTH__SIGNUP_ENABLED`), `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `POST /auth/logout-all`
- [x] Refresh rotation with `family_id` and reuse detection (reuse ⇒ revoke family + audit event)
- [x] Account lockout: failed counter, `locked_until`, reset on success
- [x] Session strategy from settings (`allow_multiple`, `replace_all`, `limit_sessions`, `replace_same_device`)
- [x] `GET /me`, `GET /me/sessions`, `POST /me/sessions/{id}/revoke` (current password for another device, ADR-0011), `POST /me/sessions/revoke-others` (keeps the current session via `sid`)
- [x] `POST /me/password` (change password; revokes other sessions)
- [x] Tests for every path, including reuse detection, lockout and expiry
- [x] A client that disconnects while a Pydantic-body route reads its body is logged as 499, not 400 (from step 1 review, R3-03)
- [x] Log redaction also masks fields named like secrets (`password`, `token`, …), non-string values and `key: value` / `Authorization:` forms (from step 1 review, R5-03)

**Fixes from review:** unsalted SHA-256 passwords; `/debug-login` and `/debug-refresh`
(not recreated); revocation that hashed the hash and revoked nothing; revoke-others killing the
current session; `settings` NameError; role/org trusted from JWT claims; hard-coded
`expires_in`; 7 copies of the token-check block; unused refresh JWT.

- [x] Per-user lock order for session and credential changes; re-checks under the lock (security audit, F8)
- [x] Security audit (gate check 6): no confirmed Critical/High findings (six found and fixed: four in run 1, two in run 2; see step 3 report)

**Exit criteria:** ASVS V2/V3 items for these flows pass; coverage ≥ 90 % on auth services.

---

## Step 4 — Rate limiting

**Goal:** correct, cheap, shared rate limiting.

- [x] GCRA in one Lua script: atomic, O(1) memory per key, one Redis round trip per check
- [x] Policies in settings: per IP global, per IP per route, per user per route; per-email limit on login
- [x] `rate_limit("login")` dependency; standard `RateLimit-*` and `Retry-After` headers
- [x] Fail closed for auth routes, open for others (configurable); no per-request `PING`
- [x] Use `SCAN`/key sets, never `KEYS`
- [x] Tests with real Redis: burst, steady rate, reset, concurrency, Redis down
- [x] Limits on every password-checking route (`/auth/login`, `/me/password`, `/auth/logout-all`, `/me/sessions/revoke-others`, `/me/sessions/{id}/revoke`) and on `/auth/refresh`. Signed-in re-entries already have a per-session budget (ADR-0012); what's left is the anonymous login lockout used to keep an owner out of logging in: per-IP and per-IP-per-email limits checked before the account counter, so one source can't keep re-locking an account (from step 3 audit and review round 5, M1)
- [x] Security audit: include step 3's deferred audit units (the `transaction()` UnitOfWork contract across all callers; the late audit-row flush on the re-entry reservation and wrong-password paths; four re-entry units whose evidence predates 75ac263; see step 3 report, gate check 6)
- [x] Bound the Argon2 work queue (fast 503 when full) so unauthenticated floods can't starve signed-in users' password checks (from step 3 security audit run 2); keep the longest queued check under `AUTH__REAUTH_PENDING_TIMEOUT_SECONDS`, so a re-entry is never reported after it was declared stale (ADR-0012, step 3 review round 8, L2; test 3.8-22)
- [x] Per-IP limits on signup and login that make the signup-then-login account probe slow (from step 3 review round 2, M3; closed for good in step 6)

**Fixes from review:** same-second requests counted once; rejected requests recorded;
swallowed per-user 429; O(n) memory per key; up to 8 Redis round trips per request; `KEYS`
blocking Redis; wrong `Retry-After`.

- [x] Security audit (gate check 6): no confirmed Critical/High findings (run 5: one High and one Medium, both fixed; see step 4 report)

**Exit criteria:** a load test shows limits enforced within ±1 % at 500 req/s.

---

## Step 5 — Organizations, memberships & permissions

**Goal:** multi-tenant organizations with permission-based access control.

- [x] Organizations CRUD; creator becomes `owner`; slug unique
- [x] `get_current_org` + `require_permission("x:y")` dependencies (404 for non-members, 403 for missing permission)
- [x] Members: list (paginated), change role, remove; cannot remove or demote the last owner
- [x] Roles: list, create custom role, edit permissions (`roles:manage`)
- [x] Transfer ownership
- [x] `MAX_ORGS_PER_USER` setting (ADR-0003) enforced on create (accept-invite: step 6)
- [x] `GET /me/organizations`
- [x] Tenant-isolation test suite: a member of org A gets 404 for every org-B endpoint

**Fixes from review:** hard-coded role `if/elif` chains; missing org-admin role; signup
forcing org 1; `/users` returning a different shape per role; no pagination (limit 100);
missing CRUD.

- [ ] Security audit (gate check 6): no confirmed Critical/High findings

**Exit criteria:** isolation suite passes for every org-scoped route; ASVS V4 items pass.

---

## Step 6 — Account lifecycle & email

**Goal:** the account flows every product needs.

- [x] `EmailSender` protocol; `console` and `smtp` backends; simple templates
- [x] One-time tokens (hashed, single use, short expiry) for email verification and password reset
- [x] `POST /auth/verify-email`, `POST /auth/verify-email/resend`
- [x] `POST /auth/password-reset/request` (same response whether or not the email exists), `POST /auth/password-reset/confirm` (revokes all sessions)
- [x] Invitations: create, list, revoke, accept (existing user or sign up through invite)
- [x] Setting `REQUIRE_VERIFIED_EMAIL` to block login until verified
- [x] Tests for expiry, reuse, enumeration resistance
- [x] Notify the user by email after a password change (ASVS V2.2.3, from step 3)
- [x] A confirmed password reset clears the account's lockout (`locked_until`, `failed_login_count`, `failed_login_window_start`) and its `login_per_email` rate-limit key, with a test: the reset is the owner's way in while an attacker keeps the account locked (from step 4 review round 1, M7, and round 2, M3)
- [x] Close the signup-then-login account probe: login refused until the email is verified (decide the `REQUIRE_VERIFIED_EMAIL` default), or a sign-up for a taken email sends an "account exists" mail and creates nothing; test 3.4-24 then passes and loses its expected-failure mark (from step 3 review round 2, M3)

- [ ] Security audit (gate check 6): no confirmed Critical/High findings

**Exit criteria:** every flow works end to end with the console backend in Docker Compose.

---

## Step 7 — Platform admin, audit log & events

**Goal:** operators can manage everything, and every sensitive action is recorded.

- [ ] Event dispatcher (`app/events`) with typed events; subscribers registered at startup — moved to v1.1 (ADR-0014)
- [ ] Audit-log subscriber for auth, membership, role, invitation and admin events — moved to v1.1 (ADR-0014)
- [x] `GET /orgs/{id}/audit` (`audit:read`) and `GET /admin/audit` — filtered, paginated
- [x] `/admin/users` and `/admin/organizations`: list, search, disable, enable, delete (soft)
- [x] Every admin action audited with actor, target, IP
- [ ] Re-test a user hard-deleted between a login's read and its lock (3.8-09) once admin deletion exists (from step 3 review round 2, M3) — moved to v1.1 (ADR-0014)
- [x] Audit or count failed logins for unknown emails, with the email masked, so credential stuffing is visible (from step 3 review round 2, L12)
- [ ] Alert (audit summary or event) when one account repeatedly has sessions ended after failed password re-entries (`auth.session_ended_after_reauth_failures`): a sign of stolen tokens (from step 3 review round 6, L6) — moved to v1.1 (ADR-0014)
- [x] Audit entry for `create-admin` (platform admin created from the CLI) (from step 3 security audit run 2)

- [ ] Security audit (gate check 6): no confirmed Critical/High findings

**Exit criteria:** every state-changing endpoint produces exactly one audit entry (tested).

---

## Step 8 — API polish, performance & operations

**Goal:** production-ready behaviour under load.

- [x] Every endpoint has typed `response_model`, examples and documented error codes
- [ ] Prometheus `/metrics` — moved to v1.1 (ADR-0014)
- [x] Cleanup command for expired sessions/tokens/invitations, documented for cron / k8s CronJob
- [x] DB pool sizing from settings; uvicorn proxy headers; graceful shutdown
- [ ] Load test (k6 or Locust) in `tests/load/`; record results in `docs/PERFORMANCE.md` — moved to v1.1 (ADR-0014)
- [ ] Meet the performance targets in `docs/VISION.md` §5 — moved to v1.1 (ADR-0014)
- [ ] Log writer: shutdown and reconfigure never raise or hang when the queue is full or stdout is stuck (evict for the stop signal, bounded join); `prepare` works on a copy so other handlers keep `exc_info`; stuck-writer test cleans up in `finally` (from step 1 review, R5-01/02/05) — moved to v1.1 (ADR-0014)
- [x] Readiness reports not ready until the database is at the code's migration head (or a documented migration job runs first) (from step 2 review, R1-09)
- [x] Refuse `DATABASE__ECHO=true` in staging/production (from step 3 audit hardening notes, runs 1 and 2; `hide_parameters=True` was done in step 3, review round 10)
- [x] Rate-limit loose ends (from step 4 review round 2): test a login whose refund hits a Redis outage (L2); `Retry-After` on 503 `rate_limit.unavailable` and `auth.busy` (L3); test that invalid bearer tokens on `/me` spend the address limit (L6); log a warning once when the client address is unknown, since all such callers share one bucket (L7); 4.4-16 asserts the owner's `Retry-After` is at most one refill interval, and tests get the app from `api_client` instead of httpx internals (L10)

**Fixes from review:** blocking calls inside `async` routes; duplicate DB lookups per request;
120 DB connections per instance; client IP wrong behind a load balancer; no metrics; expired
tokens never cleaned.

**Exit criteria:** performance targets met and documented.

---

## Step 9 — Security hardening & review

**Goal:** prove the security claims.

- [x] `docs/SECURITY.md`: threat model, data classification, reporting process
- [x] ASVS L2 V2/V3/V4 checklist in `docs/security/asvs.md`, each item linked to code or test
- [ ] Security headers reviewed; CORS allow-list only
- [x] `pip-audit` and `bandit` in CI; Dependabot enabled
- [x] Stricter startup checks in staging/production: reject low-variety JWT secrets; require a password in `DATABASE__URL` and `REDIS__URL` (done early, in step 1)
- [ ] Independent review pass (a fresh reviewer that did not write the code)
- [x] Well-known-password check compares percent-decoded, case-insensitive passwords (from step 1 review, R5-04)
- [ ] Refuse breached passwords (ASVS V2.1.7, from step 3): offline list or k-anonymity range query; new dependency needs owner approval — moved to v1.1 (ADR-0014)
- [ ] Pepper password hashes (ASVS V2.4.5, from step 3): HMAC key from settings with a key id stored in the hash, rotation through rehash-on-login, documented loss/recovery; ADR first — moved to v1.1 (ADR-0014)

- [ ] Security audit (gate check 6): no confirmed Critical/High findings
- [x] Enforce append-only `audit_logs` in the database (trigger or revoked UPDATE/DELETE) (from step 2 review, R1-17)
- [x] Run the whole integration suite once in CI with the default rate limits on, not only the rate-limit tests (from step 4 review round 1, M5)
- [x] `docs/SECURITY.md` states the rate-limit residuals: an IPv6 /56 (256 /64 subjects), a dual-stack host (two sources) or a few addresses can still lock an account (the reset in step 6 is the way back in); anyone on the owner's shared NAT or /64 can spend the per-address limits (from step 4 review round 2, M3, and audit run 5)

**Exit criteria:** every ASVS item in scope is "pass" or has a documented, accepted reason.

---

## Step 10 — Template release (v1.0.0)

**Goal:** others can build on it.

- [ ] `docs/EXTENDING.md` with worked examples (new permission, new endpoint, profile table, event subscriber, email provider)
- [ ] New `README.md`: what it is, quick start, configuration, links to docs
- [ ] `docs/API_MIGRATION.md`: every legacy endpoint → new endpoint, for `user_management_UI`
- [ ] Tag the last legacy commit on `main` (e.g. `legacy-final`), then merge `v2` into `main`
- [ ] Mark the GitHub repo as a template; tag `v1.0.0`; `CHANGELOG.md`
- [ ] Re-score the backend against `docs/VISION.md` §5 and record the result

**Exit criteria:** every row of the 10/10 table in `docs/VISION.md` is met.

---

## Backlog (version 2)

- [ ] TOTP two-factor auth with recovery codes
- [ ] API keys / personal access tokens
- [ ] Webhooks for domain events
- [ ] Optional Postgres row-level security as a second tenant-isolation layer
