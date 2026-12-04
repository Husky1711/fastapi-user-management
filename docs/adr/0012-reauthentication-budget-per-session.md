# 0012. Re-entering the password uses a per-session budget, not the account lockout

- Status: Accepted (replaces the lockout consequence of [ADR-0011](0011-asvs-level-2-session-defaults.md))
- Date: 2026-11-28; amended 2026-12-04 (review round 7: checks still running are counted
  apart from recorded failures; round 8: a failed write frees its slot, late reports;
  round 9: also when the write fails as its savepoint closes)

## Context

Signed-in users re-enter their password to change it and, since ADR-0011, to end other
sessions. Those checks counted toward the account lockout and were refused while the
account was locked. Step 3 review round 5 found two problems:

1. The lockout was checked before Argon2 ran and not again before the write, so a burst
   of parallel guesses with a stolen access token got far more than 5 tries, and the right
   guess succeeded: a password oracle.
2. Anyone holding a stolen token could lock the account with 5 wrong re-entries and keep
   re-locking it, so the owner could neither log in nor end the thief's session for the
   session's whole life (12 hours by default).

## Decision

1. **Each session has a re-entry budget** (`AUTH__REAUTH_MAX_FAILURES`, default 3). The
   session row keeps two counters: `reauth_failures` (wrong passwords recorded since the
   last right one) and `reauth_pending` (checks still running), plus `reauth_reserved_at`.
   A re-entry first *reserves* a slot under the user lock: `pending + 1`, allowed only while
   `failures + pending` is below the budget. Only then does Argon2 run. Parallel requests
   can't exceed the budget, because the reservation happens before the slow check.
2. **Recorded wrong passwords that use up the budget end the session**
   (`revoked_reason = reauth_failed`, audited); the thief's access and refresh tokens die
   with it. Each check frees its slot when it reports back: a wrong password adds a
   failure, a right one clears them (also when the write then finds nothing to do), and a
   write refused by the re-check only frees the slot. If the work after a right password
   fails (the write's database error, or hashing a new password), the rollback would undo
   that release, so the slot is freed again in a separate unit of work before the error is
   re-raised (`reentry_write`, `free_reauth_slot`, review round 8). Sessions don't
   autoflush, so the block's UPDATEs and the audit INSERT are written when its savepoint
   closes; `transaction()` reports whether it had reached the outer commit
   (`UnitOfWork.committing`), and every failure before that frees the slot (review
   round 9). A failed write therefore never later counts as a wrong password, and the
   owner's retry is checked at once. A failing outer *commit* is not freed again, because
   the release may already be applied and a second one could free another running check's
   slot; that case, and a request cancelled during its write (server shutdown; by choice
   `CancelledError` isn't caught, pinned by 3.8-23), fall back to the timeout.
3. **A full budget with checks still running is "busy", not a failure.** The reservation
   answers 409 `auth.reauth_busy` (audited) and the session stays. This is the owner's
   double-click: two typos, then the right password sent twice at once must not sign the
   owner out (round 7, H1). Once the running checks report back, a retry gets an answer.
4. **A check that never reports back counts as a failure after a timeout**
   (`AUTH__REAUTH_PENDING_TIMEOUT_SECONDS`, default 120, range 30–900). If the newest
   reservation is that old, every slot still pending is counted as a wrong password at the
   next reservation, which ends the session if that uses up the budget. A cancelled request
   or a database failure can therefore never leave a thief an extra guess, only delay the
   end by the timeout.
5. **Every write after a re-entry re-checks under the user lock** (`lock_and_recheck`): the
   account is still active, the password is still the one verified, and the caller's
   session is still live. Otherwise the write is refused (401) and audited.
6. **The account lockout is for anonymous logins only.** Re-entries don't count toward it
   and aren't refused by it, so a locked account's owner, signed in elsewhere, can still
   change the password and end the thief's sessions.

## Consequences

- A stolen access or refresh token buys at most 3 password guesses before its session ends.
  Each further session gives another 3: a thief who can keep taking tokens from the owner's
  browser (for example through XSS) gets 3 guesses per owner login, and these failures
  don't add up across sessions into an account-wide signal. ROADMAP step 7 adds an alert on
  repeated `auth.session_ended_after_reauth_failures` for one account.
- A budget used up by wrong passwords always ends the session. If a failure couldn't be
  recorded (the database failed, or the request was cancelled while Argon2 ran), its slot
  stays pending; after the timeout it counts as a failure and the next re-entry ends the
  session. Until then, re-entries on that session that need the slot answer 409.
- A burst of parallel guesses gets exactly as many checks as the budget has free slots; the
  rest answer 409 at once, without Argon2. When the checked guesses are all wrong, the
  session ends.
- A right password restores the budget even when the action then finds nothing to do (a
  session already ended answers 404 after the commit).
- A person who mistypes their password three times in a row on these screens is signed out
  of that session and logs in again. Sending the right password twice at once near the
  limit gives one success and one 409, never a sign-out.
- **Late reports err strict.** A check that runs longer than the timeout is counted as a
  failure by the next reservation, and counted again when it finally reports back (its
  release also takes a newer check's slot, floored at zero). This can only end a session
  sooner, never give an extra guess, and needs Argon2 to take longer than the timeout,
  which step 4's bounded hash queue prevents (pinned by test 3.8-22). The same holds when a
  freed slot (`free_reauth_slot`) arrives after a stale conversion already cleared it: the
  floor at zero may free a newer check's slot early, but the stale slot was already counted
  as a failure, so the total never exceeds the budget. The reservation time
  is the request's start on the app clock (it can be older than an earlier reservation by
  one lock wait, which only makes a slot stale sooner); instances whose clocks differ by
  more than the timeout would make the same strict error, so instances must run NTP.
- A session that expired (but was not revoked) by the time of the reservation is refused
  as over (401 `auth.invalid_token`), not ended as a re-entry failure.
- All three columns are carried over a refresh rotation, so refreshing neither restores the
  budget nor loses a reservation; a check that reports back after the rotation updates the
  new row (same family).
- Clients should treat 409 `auth.reauth_busy` as "wait for the first request and retry",
  and disable the button while a re-entry is in flight.
