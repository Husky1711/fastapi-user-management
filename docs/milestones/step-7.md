# Milestone 7: Platform admin & audit log

Fast track (ADR-0014; one PR for steps 5–9). Branch `step-7/admin`, stacked on
`step-6/email`. Review and security audit: once, at the final gate.

## Built

- `GET /orgs/{id}/audit` (`audit:read`) and `GET /admin/audit` (optionally one
  organization): newest first, filtered by action, actor and time range (zone required),
  paginated. Migration 0005 adds the indexes these lists and the admin lists use.
- Platform admin (`users.is_platform_admin`; to anyone else `/admin` answers 404):
  - `GET /admin/users` (email prefix search on the email's index, status filter),
    `POST /admin/users/{id}/disable` / `enable`, `DELETE /admin/users/{id}` (soft: status
    deleted, sessions end; an admin can't act on their own account).
  - `GET /admin/organizations` (slug prefix, status), `POST …/{id}/suspend` / `activate`;
    members of a suspended organization get 403 `org.suspended` on every org route.
  - Rate limit `admin_per_session`; every change audited with actor, target and IP.
- Audit gaps from step 3: `create-admin` writes `admin.platform_admin_created`; a failed
  login for an unknown email writes `auth.login_failed_unknown_email` with the email masked.
- Accepting an invitation with a new account writes one entry (`invitation.accepted`).

## Tests

`tests/integration/test_s7_admin.py` (8) and `test_s7_audit_coverage.py`: **every
state-changing route writes exactly one audit entry** (30 routes, parametrized; a test fails
if a new route has no scenario). Exempt, with its reason: `POST /auth/refresh` (routine
rotation; a replayed token is audited). Isolation suite extended to `/orgs/{id}/audit`.
Local `make check`: 773 passed; the three failures are the known machine-timing tests
(2.6-13, 3.8-12, 3.8-19) that pass in CI. Coverage of `services/admin.py` 95 %.

## Moved to v1.1 (docs/FAST-TRACK.md)

- Event dispatcher and subscribers (audit calls stay direct).
- The alert for repeated session endings after failed re-entries.
- Re-test 3.8-09 against hard delete (v1.0 deletes softly only).
