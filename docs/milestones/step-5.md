# Milestone 5: Organizations, memberships & permissions

Fast track (ADR-0014; one PR for steps 5–9, owner 2026-12-05). Branch `step-5/orgs` from `v2`
@ 67950ae. Review and security audit: once, at the final gate.

## Built

- `POST /orgs` (creator becomes owner; slug unique, case-insensitive; `ORG__MAX_ORGS_PER_USER`,
  default 20), `GET /orgs/{id}`, `PATCH /orgs/{id}`, `DELETE /orgs/{id}` (members, custom
  roles and invitations cascade; audit entries stay), `POST /orgs/{id}/transfer`.
- `GET /me/organizations` (paginated, with your role).
- Members: `GET /orgs/{id}/members` (paginated), `PATCH …/members/{user_id}` (role),
  `DELETE …/members/{user_id}` (remove with `members:remove`, or leave with your own id).
- Roles: `GET /orgs/{id}/roles`, `POST` (custom role; `ORG__MAX_CUSTOM_ROLES`, default 50),
  `PATCH /roles/{role_id}`, `DELETE /roles/{role_id}` (409 `role.in_use` while given).
- `current_org` / `require_permission("x:y")` dependencies: non-members get 404 (same answer
  as a missing org), members without the permission 403. Routes check permissions only.
- Rules (`app/services/organizations.py`): you can only give, change or remove roles within
  your own permissions (an admin can't make an owner or demote one; a `roles:manage` holder
  can't mint `members:update`); system roles are read-only; an org always keeps one owner.
  Every change to members or roles locks the organization row first.
- Rate limits: `org_per_session` (120/min, burst 60) on every org route, plus
  `org_create_per_session` (10/h, burst 5) on create. Audit entry on every write.

## Tests

`tests/integration/test_s5_orgs.py` (success, 401, 403, 404, 409, 422, escalation cases),
`test_s5_isolation.py` (every org route, member of another org → 404, identical to a missing
org; a test fails if an org route is missing from the suite), `test_s5_races.py` (two owners
demoting each other at once leave exactly one owner; fails without the lock, checked).
Local `make check`: 711 passed; the two failures are the known machine-timing tests
(2.6-13, 3.8-19) that pass in CI. Coverage of `services/organizations.py` 93 %.

## Decisions

- Changing a member's role answers 204 (no body); the member list shows the result.
- Anyone may leave an organization (`DELETE …/members/{own id}`), except its last owner.

## Carried

- Invitations and `MAX_ORGS_PER_USER` on accept: step 6.
- CI run, review and security audit: the final gate for steps 5–9.
