# Milestone 9: Security hardening

Fast track (ADR-0014; one PR for steps 5–9). Branch `step-9/security`, stacked on
`step-8/ops`. The independent review and the security audit follow, once, at the final gate.

## Built

- `docs/SECURITY.md`: reporting process, data classification, threat model (each threat
  with its control and test), accepted residual risks (including step 4's rate-limit
  residuals), deployment checklist.
- `docs/security/asvs.md`: ASVS 4.0.3 level 2, V2/V3/V4, every item Pass (code + test), N/A
  (reason) or Gap (v1.1): V2.1.7 breached passwords, V2.4.5 pepper, V4.3.1 admin MFA.
- CI "Security scan" job: `pip-audit` (runtime dependencies, hashed) and `bandit`
  (medium and above). Both clean locally. Dependabot weekly for uv, Actions and Docker.
- Append-only `audit_logs` (migration 0006): a trigger refuses UPDATE and DELETE; only the
  foreign keys' SET NULL may blank an id; retention deletes need
  `SET LOCAL app.audit_retention = 'on'` (test 9.1-01).
- Well-known-password check percent-decodes and ignores case (step 1 review, R5-04).
- CI runs the suite again with the production rate limits on (step 4 review round 1, M5);
  tests that exceed them on purpose are marked `over_limits` and skipped there. Locally:
  741 passed, 43 skipped.

## Tests

Local `make check`: 781 passed; the failures are the known machine-timing tests (2.6-13 and
3.8 races) that pass in CI.

## Moved to v1.1

Breached-password check (V2.1.7), password pepper (V2.4.5), MFA for platform admins (V4.3.1).
