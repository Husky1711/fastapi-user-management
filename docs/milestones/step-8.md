# Milestone 8: API polish & operations (production essentials)

Fast track (ADR-0014; one PR for steps 5–9). Branch `step-8/ops`, stacked on `step-7/admin`.

## Built

- `python -m app.cli cleanup [--keep-days 30]`: deletes sessions, one-time tokens and
  invitations that expired more than N days ago, in batches of 1,000 (short transactions,
  each table's `expires_at` index). Audit entries are never touched. Run daily from cron or a
  Kubernetes CronJob, e.g. `0 3 * * * python -m app.cli cleanup`.
- Readiness reports not ready until the database is at the code's migration head
  (`alembic_version` vs the shipped migrations; step 2 review R1-09).
- Staging/production refuse `DATABASE__ECHO=true` (it logs every statement).
- Every route declares a response model (or 204), a summary and its 429 (test 8.4-01).
- Step 4 rate-limit loose ends: `Retry-After: 5` on 503 `rate_limit.unavailable` and
  `auth.busy` (L3); a warning once per process when the client address is unknown (L7);
  tests for a refund during a Redis outage (4.4-22, L2) and for invalid tokens spending the
  address limit (4.4-23, L6); 4.4-16 bounds the owner's wait (L10).

## Tests

`tests/integration/test_s8_ops.py` (6), 4.4-22, 4.4-23. Local `make check`: 782 passed;
the two failures are known machine-timing tests (2.6-13, 3.8-01) that pass in CI.

## Already in place (ticked)

DB pool sizing (`DATABASE__POOL_SIZE`, `DATABASE__MAX_OVERFLOW`), proxy headers
(`FORWARDED_ALLOW_IPS`), graceful shutdown (lifespan closes Redis, the engine and the hash
workers).

## Moved to v1.1 (docs/FAST-TRACK.md)

Prometheus `/metrics`, the k6/Locust load test and `docs/PERFORMANCE.md` (the rate limiter's
load test stays), log-writer shutdown hardening, tests getting the app from `api_client`
instead of httpx internals (L10, second half).
