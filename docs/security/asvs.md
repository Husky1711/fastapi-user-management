# OWASP ASVS 4.0.3, level 2: V2, V3, V4

Status per requirement: **Pass** (code and a test), **N/A** (with the reason), or **Gap**
(accepted for v1.0, planned for v1.1). Frontend-only items are N/A here: this is an API.

## V2 Authentication

| Item | Requirement (short) | Status | Where |
| --- | --- | --- | --- |
| 2.1.1 | Passwords of at least 12 characters | Pass | `core/security.py` `check_password_rules`; `test_s3_4_*` |
| 2.1.2 | 64+ characters allowed, at most 128 | Pass | Same; 128 max |
| 2.1.3 | No truncation | Pass | Whole input hashed; length checked first |
| 2.1.4 | Any printable Unicode, spaces | Pass | Only control characters refused |
| 2.1.5 | Users can change their password | Pass | `POST /me/password`; `test_s3_6_me.py` |
| 2.1.6 | Change needs the current and the new password | Pass | Same |
| 2.1.7 | Refuse breached passwords | Gap | v1.1 (needs a new dependency or a password list) |
| 2.1.8 | Strength meter | N/A | Frontend |
| 2.1.9 | No composition rules | Pass | Length only |
| 2.1.10 | No forced periodic rotation | Pass | None |
| 2.1.11 | Paste allowed | N/A | Frontend |
| 2.1.12 | Show password option | N/A | Frontend |
| 2.2.1 | Anti-automation | Pass | GCRA limits + lockout (ADR-0008); `test_s4_4_routes.py` |
| 2.2.2 | Weak authenticators (SMS, email) limited | N/A | Email is not a login factor |
| 2.2.3 | Notify after credential changes | Pass | "Password changed" email; `test_s6_email.py` (6.2-01, 6.2-05) |
| 2.4.1 | Approved slow hash | Pass | Argon2id, 64 MiB; `core/security.py` |
| 2.4.5 | Additional iteration with a secret (pepper) | Gap | v1.1 (ADR first) |
| 2.5.1 | Recovery secret not sent in clear text | Pass | Random single-use link, token in the URL fragment |
| 2.5.2 | No hints or knowledge questions | Pass | None |
| 2.5.3 | Recovery doesn't reveal the password | Pass | A new password is set |
| 2.5.4 | No shared or default accounts | Pass | Admins created by `create-admin` only |
| 2.5.5 | Notify when an authentication factor changes | Pass | As 2.2.3 |
| 2.5.6 | Secure recovery (token, not questions) | Pass | 256-bit, 30 min, single use, older links invalidated; `test_s6_email.py` |
| 2.5.7 | OTP/MFA recovery | N/A | No MFA in v1.0 |
| 2.7.x, 2.8.x | Out-of-band and one-time-password authenticators | N/A | Not used as login factors |
| 2.9.x | Cryptographic authenticators | N/A | Not used |
| 2.10.1–2.10.4 | Service credentials not hard-coded | Pass | Settings from the environment; strict environments refuse defaults |

## V3 Session management

| Item | Requirement (short) | Status | Where |
| --- | --- | --- | --- |
| 3.1.1 | No session tokens in URLs | Pass | Bearer header; email links use the fragment |
| 3.2.1 | New token at authentication | Pass | Each login starts a session family |
| 3.2.2 | 64+ bits of entropy | Pass | 256-bit refresh tokens |
| 3.2.3 | Tokens stored securely by the client | N/A | Frontend; answers are `Cache-Control: no-store` |
| 3.2.4 | Approved algorithms for tokens | Pass | `secrets`, SHA-256, HS256 with a checked key |
| 3.3.1 | Logout invalidates the session | Pass | `POST /auth/logout`; `test_s3_5_*` |
| 3.3.2 | Idle and absolute timeouts (L2: 30 min / 12 h) | Pass | ADR-0011 defaults |
| 3.3.3 | End other sessions after a password change | Pass | Change and reset; `test_s3_6_me.py`, `test_s6_email.py` |
| 3.3.4 | See and end active sessions | Pass | `/me/sessions`, revoke, revoke-others (with the password) |
| 3.4.x | Cookie attributes | N/A | No cookies |
| 3.5.1 | Users can revoke OAuth grants | N/A | No OAuth |
| 3.5.2 | Session tokens, not static API secrets | Pass | Short-lived JWT + rotating refresh |
| 3.5.3 | Stateless tokens signed and validated | Pass | Signature, `exp`, algorithm pinned, live session checked |
| 3.7.1 | Re-authentication before sensitive changes | Pass | Password re-entry with a per-session budget (ADR-0012) |

## V4 Access control

| Item | Requirement (short) | Status | Where |
| --- | --- | --- | --- |
| 4.1.1 | Enforced on a trusted server | Pass | `require_permission`, services |
| 4.1.2 | Access attributes can't be changed by users | Pass | Roles from the database, never from the token or body |
| 4.1.3 | Least privilege | Pass | Permissions as data; grants limited to your own; `test_s5_orgs.py` |
| 4.1.5 | Fails securely | Pass | 404 for outsiders, 403 for members; generic 500s |
| 4.2.1 | No insecure direct object references | Pass | Every org route in the isolation suite; `test_s5_isolation.py` |
| 4.2.2 | Anti-CSRF | N/A | Bearer tokens, no cookies |
| 4.3.1 | MFA for administrative interfaces | Gap | v1.1; meanwhile `/admin` is invisible (404) to non-admins and fully audited |
| 4.3.2 | No directory browsing or metadata exposure | Pass | API docs only in development and test |
| 4.3.3 | Extra checks for high-value actions | Pass | Re-entry for session and password changes; ownership transfer needs `org:transfer` |
