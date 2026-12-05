# Fast track: finish steps 5–10 in one day (owner's decision, 2026-12-05)

This file **overrides** the per-section and per-step process in `CLAUDE.md` and
`docs/milestones/README.md` for steps 5–10 (ADR-0014). Everything else in `CLAUDE.md` still
applies: layers, "one way to do each thing", security rules, Conventional Commits, PRs into
`v2`, never push to `v2`/`main`, ask the owner before merging into `main`.

## Goal

A production-ready v1.0.0 of the backend, built in about one working day within the owner's
usage limit (resets 4:30 AM IST). Production-ready means: every endpoint tested for success,
auth failure, permission failure and bad input; tenant isolation proven; one independent
review and one security audit over everything at the end; no open Critical/High finding.

## Before starting (5 minutes)

1. Network access must be on (owner enables it; start a **new chat** so it applies).
2. `git checkout v2 && git pull`, then `make install` and `make check` locally. Start
   PostgreSQL and Redis with `docker compose up -d postgres redis`, or local services if
   Docker is missing, and run the service tests with `RUN_SERVICE_TESTS=1`.
3. Read this file and `docs/ROADMAP.md` steps 5–10. Don't re-read the step 3/4 reports.

## How to work (the whole day)

- **Build steps 5–9 locally, one PR at the end** (owner, 2026-12-05). One branch per step,
  each stacked on the last (`step-5/orgs`, `step-6/email`, …), committed when local
  `make check` is green and pushed as a backup (a plain push starts no CI). Then one PR for
  steps 5–9 into `v2`, one CI run, the final gate, merge. No per-step review or audit.
- **Tests with the code, always**, in `tests/integration/test_s<step>_<topic>.py`:
  success, 401, 403/404, 422 for every endpoint, plus the specific attack cases listed
  below. No scenario tables; test names keep the `test_s<step>_…` prefix.
- **Run tests locally**, and push only when green. Aim for one CI run per step; two at most.
- **Step report = one short file** `docs/milestones/step-<n>.md`: what was built, the test
  files, the CI run link, and known gaps carried to v1.1. Tick `docs/ROADMAP.md` boxes.
- **Save tokens**: no subagents until the final review/audit; read only the files you edit;
  short commit messages and replies; no re-reading long docs.
- If the limit is near, commit and push what works, write "next: …" at the top of this file,
  and stop cleanly. The next window continues from there.

## The plan, in order

### Window 1 (≈ 4 h): step 5, organizations and permissions

Step 4 was finished under the old process (its own review and audit) before this plan starts.

Step 5, all roadmap items:
- Org CRUD (creator becomes `owner`, unique slug), `GET /me/organizations`,
  `MAX_ORGS_PER_USER`.
- `get_current_org` and `require_permission("x:y")` dependencies: **non-members get 404**,
  members without the permission get 403.
- Members: list (`Page`), change role, remove. The last owner can't be removed or demoted.
  Transfer ownership.
- Roles: list, create a custom role, edit permissions (`roles:manage`); system roles are
  read-only.
- Rate-limit policy on every new route (reuse `ME_LIMITS`/a new `ORG_LIMITS`), audit entry
  on every write (`audit.record`).
- **Tenant-isolation test**: a parametrized test over every org route; a member of org A
  gets 404 on org B. Add each new org route to it.

### Window 2 (≈ 4 h): step 6, email flows; step 7, admin and audit

Step 6:
- `EmailSender` protocol with `console` (dev/test) and `smtp` backends; plain-text templates.
- One-time tokens (≥ 256-bit, stored hashed, single use, short expiry) for verify-email and
  password reset.
- `POST /auth/verify-email`, `/auth/verify-email/resend`,
  `/auth/password-reset/request` (same answer for any email, rate limited) and
  `/auth/password-reset/confirm` (ends all sessions).
- `REQUIRE_VERIFIED_EMAIL`, **default true**: login is refused until verified, which also
  closes the signup-then-login probe. Fix strict xfail 3.4-24 accordingly.
- Invitations: create, list, revoke, accept (existing user, or sign up through the invite);
  `MAX_ORGS_PER_USER` checked on accept.
- Email after a password change (ASVS V2.2.3).
- A confirmed reset clears the lockout fields and the account's `login_per_email` key
  (step 4 carry-forward, M7/M3); test it.
- Tests: expiry, reuse, wrong token, enumeration (identical answers), the invite to the
  wrong email.

Step 7, with direct `audit.record` calls (the event dispatcher moves to v1.1):
- `GET /orgs/{id}/audit` (`audit:read`) and `GET /admin/audit`: filtered and paginated.
- `/admin/users` and `/admin/organizations`: list, search, disable, enable, soft delete;
  platform admins only; each action audited (actor, target, IP).
- Audit entries: `create-admin` CLI; failed login for an unknown email (masked email).
- Test: every state-changing endpoint writes exactly one audit entry (parametrized).

### Window 3 (≈ 3 h): steps 8 and 9, then the final review and audit

Step 8 (only what production needs):
- `cleanup` CLI command for expired sessions, tokens and invitations (documented for cron).
- Readiness not ready until the database is at the migration head.
- Refuse `DATABASE__ECHO=true` in staging/production.
- Check that every endpoint has `response_model` and documented errors.
- Step 4 rate-limit loose ends (ROADMAP step 8, L2/L3/L6/L7/L10): small tests,
  `Retry-After` on 503s, a warning for unknown client addresses.

Step 9:
- `docs/SECURITY.md` (threat model, data classification, reporting) and
  `docs/security/asvs.md` (L2 V2/V3/V4; each item → code/test or an accepted reason).
- `pip-audit` and `bandit` in CI; Dependabot config.
- Append-only `audit_logs`, enforced by a DB trigger in a migration.
- The well-known-password check percent-decodes and ignores case.
- CI runs the integration suite once with default rate limits on (step 4, M5);
  SECURITY.md states the rate-limit residuals (ROADMAP step 9).

**Final gate (once, for steps 5–9 together):**
1. `milestone-reviewer`, one round, on the diff from the step 4 merge commit to `v2`.
2. The `security-audit` skill, **quick** profile, over the same diff.
3. Fix every Critical/High finding, and each Medium that's under ~15 minutes. List the rest
   in `docs/milestones/final-gate.md` as v1.1 items. Re-run only the fixed parts' tests.
4. The reviewer updates `docs/milestones/SCORECARD.md`.

### Window 4 (≈ 1–2 h): step 10, release

- New `README.md`, a short `docs/EXTENDING.md`, `docs/API_MIGRATION.md` (legacy endpoint →
  new endpoint), `CHANGELOG.md`.
- **Ask the owner** before tagging `legacy-final` on `main`, merging `v2` into `main`,
  tagging `v1.0.0` and marking the repo a template (CLAUDE.md: owner-only actions).

## Moved to v1.1 (not in this release)

- Event dispatcher with typed events (audit calls stay direct)
- Prometheus `/metrics`, the k6/Locust load test, `docs/PERFORMANCE.md` (the rate-limiter load
  test from step 4 stays)
- Log-writer shutdown hardening
- The alert for repeated session endings after failed re-entries
- Breached-password check (ASVS V2.1.7, needs a new dependency) and password pepper (V2.4.5)
- Multi-factor authentication for platform admins (ASVS V4.3.1)
- Tests get the app from `api_client` instead of httpx internals (step 4 review round 2, L10)
- Re-test 3.8-09 against hard delete (v1.0 only soft-deletes)

## Next

Start at "Before starting", then window 1.
