# Security

## Reporting a vulnerability

Please report privately through GitHub: **Security → Report a vulnerability** on this
repository (a private advisory). Don't open a public issue. You'll get an answer within
five working days; a fix and an advisory follow for confirmed issues. Only fixed or
rejected findings are ever written into this repository.

## What this service protects

| Data | Class | Where | Protection |
| --- | --- | --- | --- |
| Passwords | Secret | `users.password_hash` | Argon2id (64 MiB, ASVS V2.4); never logged or returned |
| Refresh, reset, verification and invitation tokens | Secret | Stored as SHA-256 only | 256-bit random; single use; expiring; links carry them in the URL fragment |
| Access tokens (JWT) | Secret | Not stored | HS256 with a checked secret; 15 min; bound to a live session family |
| Email addresses, names | Personal | `users`, `invitations` | Masked in logs and audit details (`g***@example.com`); visible to co-members |
| IP addresses, user agents | Personal | Sessions, audit log | Kept with the session or entry; deleted with the session by `cleanup` |
| Audit log | Integrity-critical | `audit_logs` | Append-only (trigger, migration 0006); only foreign keys may blank an id |

## Threat model (summary)

| Threat | Control | Tested in |
| --- | --- | --- |
| Password guessing, credential stuffing | GCRA limits per address, per email, per address+email; account lockout that one address can't trigger; failures on unknown emails audited (masked) | `test_s3_4_*`, `test_s4_4_routes.py`, `test_s7_admin.py` |
| Account enumeration | Same answer for signup, login, reset and resend whatever the email; unverified login looks like a wrong password; dummy hash for unknown emails | `test_s3_4_*`, `test_s6_email.py` |
| Stolen refresh token | Rotation with reuse detection (whole family revoked); idle 30 min, absolute 12 h | `test_s3_5_*`, `test_s3_8_races.py` |
| Stolen access token | Short life; ending sessions or changing the password needs the current password, with a per-session budget; a thief can't block the owner's remedies (per-session limits) | `test_s3_6_me.py`, `test_s4_4_routes.py` (4.4-18) |
| Cross-tenant access | Every org route resolves membership first; outsiders get the same 404 as a missing org | `test_s5_isolation.py` (every org route) |
| Privilege escalation inside an org | You can only give, change or remove roles within your own permissions; system roles read-only; one owner kept under a row lock | `test_s5_orgs.py`, `test_s5_races.py` |
| Abuse of email sending | Per-address and per-email limits; invitations per session | `test_s6_email.py` |
| Tampering with the audit trail | Database trigger; deployment revokes UPDATE/DELETE (below) | `test_s8_ops.py` (9.1-01) |
| Resource exhaustion | Body size limit; bounded Argon2 queue (fast 503); bounded pools; paginated lists | `test_s3_9_*`, `test_s4_4_hash_queue.py` |
| Unsafe configuration | Staging/production refuse weak JWT secrets, default or missing DB/Redis passwords (percent-decoded, any case), rate limiting off, fail-open auth, console email, SQL echo | `test_s1_*`, `test_s6_email_backend.py`, `test_s8_ops.py` |
| Vulnerable dependencies | `pip-audit` and `bandit` in CI; Dependabot weekly | CI "Security scan" job |

## Known residual risks (accepted)

- **Distributed lockout.** One address can never lock an account, but many can: an IPv6
  /56 (256 /64 subjects), a dual-stack host (two sources) or a small botnet can keep it
  locked. The owner gets back in with a password reset, which unlocks the account and
  empties its per-email login limits.
- **Shared networks.** Anyone behind the owner's NAT or in the same IPv6 /64 shares the
  per-address limits, so they can delay the owner's requests from that network.
- **Rate limiting fails closed on authentication routes** when Redis is down (login, signup,
  refresh, one-time tokens: 503). Re-entry routes fail open; guessing there is bounded by
  the per-session budget.
- **Not in v1.0:** breached-password check (ASVS V2.1.7), password pepper (V2.4.5),
  multi-factor authentication for platform admins (V4.3.1). See the v1.1 list in
  `docs/FAST-TRACK.md`.

## Deployment checklist

- Set `ENVIRONMENT=production` (the safety checks then refuse unsafe settings at startup).
- Generate `JWT__SECRET_KEY` (`python -c "import secrets; print(secrets.token_urlsafe(48))"`);
  use strong, unique database and Redis passwords.
- Put the app behind a TLS proxy and set `FORWARDED_ALLOW_IPS` to that proxy's address only.
- Redis: a single node or Sentinel (not Cluster).
- Revoke `UPDATE` and `DELETE` on `audit_logs` from the application's database role; run
  migrations with a separate owner role.
- `EMAIL__BACKEND=smtp` with STARTTLS; `EMAIL__APP_URL` is your frontend's address.
- Schedule `python -m app.cli cleanup` daily.
