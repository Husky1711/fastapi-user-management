# Milestone 6: Account lifecycle & email

Fast track (ADR-0014; one PR for steps 5–9). Branch `step-6/email`, stacked on `step-5/orgs`.
Review and security audit: once, at the final gate.

## Built

- `EmailSender` (`app/infra/email.py`): `console` (in memory and logged; the body, with its
  link, only in development) and `smtp` (stdlib `smtplib` in a thread; a failure is logged,
  never raised). Staging/production refuse `console`. Emails are sent after the response
  (`Mailer` dependency), so timing doesn't show whether one was sent.
- One-time tokens (256-bit, stored hashed, single use, expiring; a new one invalidates the
  older ones). Links carry the token in the URL fragment (`#token=`).
- `POST /auth/verify-email`, `/auth/verify-email/resend`, `/auth/password-reset/request`
  (same answer for any email), `/auth/password-reset/confirm`.
- `AUTH__REQUIRE_VERIFIED_EMAIL` (default true): an unverified login is refused exactly like a
  wrong password, which closes the signup-then-login probe (3.4-24 no longer xfail).
- Password reset ends every session, unlocks the account, marks the email verified and empties
  the account's per-email login limits (step 4 carry-forward M7/M3). A bad link is refused
  before any password hashing.
- "Your password was changed" email after a change or a reset (ASVS V2.2.3).
- Invitations: create (`members:invite`, role within your own permissions), list, revoke,
  accept signed in (the invited email only; `ORG__MAX_ORGS_PER_USER`), or accept with a new
  account (verified by the token). Every change audited.
- Rate limits: `token_per_ip`, `email_send_per_ip`, `email_send_per_email`,
  `invite_per_session`.

## Tests

`tests/integration/test_s6_email.py` (18), `tests/unit/test_s6_email_backend.py` (3), the
isolation suite extended to the invitation routes. Local `make check`: 736 passed; the one
failure is the known machine-timing test 2.6-13 (passes in CI). Coverage: account 95 %,
invitations 91 %.

## Carried

- Cleanup of expired tokens and invitations: step 8 (`cleanup` command).
- Review and security audit: the final gate for steps 5–9.
