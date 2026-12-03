# Step 3: independent review, round 8 (verbatim)

### 5. Independent review: PASS

Reviewer: milestone-reviewer agent (`.claude/agents/milestone-reviewer.md`), 2026-12-04, commit 71a53a1

**Summary:** Round 7's H1 is fixed the right way. `reauth_failures` (recorded wrong passwords) is now kept apart from `reauth_pending` (checks still running), and a full budget held by running checks answers 409 instead of ending the session. The new test 3.8-18 would fail on the round 7 code, and the reordered 3.6-21 would fail without the round 6 fix (it would answer 404, 409). Every round 7 row is implemented, the failure log matches all 20 red or cancelled runs on the branch, and CI is green at b5837a1 and at the docs-only head 71a53a1 (572 passed, 6 skipped, 1 xfailed, 98.86 %). No Critical or High findings remain. Two Medium findings should still be fixed in this step. First, the redesign charges a right password as a wrong one when its write fails. Second, the test that claims the refresh carries a reserved slot cannot detect it being dropped.

| # | Finding | Severity | Evidence | Recommended fix |
| --- | --- | --- | --- | --- |
| M1 | **A right password whose write then fails is later counted as a wrong one.** `lock_and_recheck` frees the slot (`release_reauth(RIGHT)`) inside the write's `transaction`. If the write fails (a database error in `revoke_all` / `_replace_password`), the savepoint rollback also undoes the release, so the slot stays pending. Step by step, for an owner with two typos (2,0):<br>• The right password takes the last slot (2,1).<br>• The write fails and the owner gets a 500. The counters stay (2,1).<br>• For 120 s, every retry answers 409 "another check is still running", which is false: nothing is running.<br>• After 120 s the slot counts as a failure, so the next re-entry, even with the right password, ends the session (401 `auth.invalid_token`, `reauth_failed`).<br>Without earlier typos, the blip leaves a phantom failure that stays until the next right password, because each later success only frees its own slot. The same leak happens if `hash_password(new_password)` raises between the check and the write in `change_password`. ADR-0012 §2 says a right check "clears them", and §4 and the consequences only describe *lost failures*. No test checks the counters after these 500s. | Medium | app/services/auth.py:529-541; app/services/me.py:147-151, :60-67, :90-99; app/services/auth.py:563-566; tests/integration/test_s3_6_me.py:290-309 (3.6-15) and test_s3_5_refresh_logout.py:280-299 (3.5-16): no counter assertion; docs/adr/0012-reauthentication-budget-per-session.md:28-42 | On any exception after a successful check (write block or new-password hash), free the slot in its own short `transaction` (`release_reauth(..., REFUSED)` under `lock_user`) and re-raise. Assert `reauth_counters == [(0, 0)]` in 3.6-15 and 3.5-16, and add "two typos, right password, write fails (500), retry with the right password → 204". If you choose to accept the behaviour instead, state it in ADR-0012. |
| M2 | **3.8-19 does not prove that a refresh carries the reserved slot.** `release_reauth` floors the count at zero (`greatest(reauth_pending - 1, 0)`). With the carry deleted (`reauth_pending=0` in `_add_refresh_token`), the successor starts at (0,0), the wrong guess makes it (1,0), and the test still passes. Its only assertion is `counters == [(1, 0)]`. The `reauth_reserved_at` carry has no test anywhere. Both carries matter for security: losing `pending` on rotation lets a thief who holds 3 checks refresh and get 3 more verifications. The round 7 resolution (L6) and ADR-0012 ("All three columns are carried… nor loses a reservation") claim this is proved. It is the same class as round 7 M1. | Medium | tests/integration/test_s3_8_races.py:697-722; app/repositories/sessions.py (`release_reauth`, `greatest(...)`); app/services/auth.py:286-288, :370; docs/adr/0012…md:71-73 | Hold the wrong guess inside Argon2 with a second gate. After the rotation, read the successor row: it must show `(0, 1)` and the original `reauth_reserved_at`. Add a thief variant: hold 3 checks, refresh, and a 4th re-entry must answer 409. |
| L1 | **3.8-17 does not test the exact timeout boundary, although the report says it does.** `later = clock.now() + timeout` is computed after the three reservations, so `later - reserved_at` is slightly more than the timeout. Changing `>=` to `>` at auth.py:459 would still pass, and no case checks "just before the timeout, still busy". The comment says "exactly at the timeout"; row 3.8-17 and the round 7 H1 row say "exact boundary". | Low | tests/integration/test_s3_8_races.py:638-640; app/services/auth.py:459-461; docs/milestones/step-3.md:244, :457 | Read `reauth_reserved_at` from the database and set the clock to `reserved_at + timeout − 1 µs` (409) and to `reserved_at + timeout` (session ends). |
| L2 | **A check that reports back after its slot was declared stale is counted twice and frees another check's slot.** The stale conversion turns every pending slot into failures. A late release then adds another failure (WRONG) and decrements a newer check's pending slot, which the `greatest(…, 0)` floor hides. This errs against the owner, not in a thief's favour, and only happens when a check takes longer than the timeout. That is possible today because the Argon2 queue is unbounded (carried to step 4). Related: `reauth_reserved_at` is set from the request-start `now`, so it can move backwards by a request's lock wait. | Low | app/services/auth.py:458-471; app/repositories/sessions.py (`release_reauth`); .env.example (timeout comment) | Give each reservation an epoch and ignore releases from an older epoch. Or state the behaviour in ADR-0012 and link it to step 4's queue bound. |
| L3 | **A `Content-Length` of more than 4300 ASCII digits passes `_DIGITS.fullmatch`, then `int()` raises `ValueError`** (Python's int string-digit limit, checked locally), which becomes a 500 at the error boundary. It is latent like round 7 L2: h11 and httptools parse the header first. | Low | app/core/middleware.py:132 | Treat a declared length longer than `len(str(max_bytes))` digits as over the limit before calling `int()`. Add a case to 3.9-08. |
| L4 | **Small duplication.** The three counter columns and `ReauthCounters(row[0], row[1], row[2])` are written twice (`reauth_counters`, `_set_reauth`). `REAUTH_BUSY = "auth.reauth_busy"` repeats `ReauthBusy.default_code`. `reserve_reauth` ignores the `None` that `_set_reauth` can return. | Low | app/repositories/sessions.py:122-174; app/services/auth.py:384-390 | Use one `_COUNTER_COLUMNS` tuple and a `_counters(row)` helper, and set `REAUTH_BUSY = ReauthBusy.default_code`. |

**Report claims verified:**
- **CI (via `gh`).**
  - Run 47185101709 (504b3fe): only the Type check failed (`test_s3_8_races.py:732 … does not explicitly export attribute "InvalidToken"`). Test passed with 572 and Compose passed, exactly as F17 says.
  - Run 47185925515 (b5837a1): all four jobs green; Test job 144537723851 reports `572 passed, 6 skipped, 1 xfailed`, total 98.86 %.
  - Run 47186350509 (71a53a1, docs-only): all four jobs green, same counts.
  - Coverage: `auth.py` 99 % (missed branches 323->325 and 482->exit); `me.py` and `sessions.py` 100 %; `middleware.py` 98 %.
  - Compose job 144537724887 ran the 3.9-09 step (both 413 checks).
  - The header still links 47185925515 rather than the head's run. That is acceptable for a docs-only head commit.
- **Test count.** 555 → 572 is +17: 3.8-18 ×2, 3.8-19, 3.8-20, 3.9-06, 3.9-07 ×4, 3.9-08 ×6 and two 3.1-12 bounds. That matches the new ids.
- **Totals.** 14+11+14+25+19+21+9+20+9 = 142 and 89 + 53 = 142. "141 passing + 1 strict xfail" matches. "15 fixed (F1–F11, F13, F14, F16, F17)" adds up.
- **Failure log.** All 20 non-green runs on the branch (56 runs in total) map to an F-entry, from 46043074202 (F12) through 47185101709 (F17).
- **Ids vs test names.** Every "test" id has a `test_s3_<sec>_<nn>_` function. The remaining ids are C12 runs, Compose steps or 3.2-01b / 3.2-08.
- **Round 7 rows, one by one.**
  - H1: `_take_slot` (auth.py:445-472) ends the session only on recorded failures and answers `ReauthBusy` (409, audited `auth.reauth_busy`) otherwise. 3.8-18 asserts 409, 204, the owner at 200 and the phone at 401, and counters (0,0). On the round 7 code both clicks would have been 401, so it discriminates. 3.8-06 now expects 3×401 and 8×409, plus 409 for the right password.
  - M1: traced 3.6-21 without the round 6 fix. The NotFound would roll back the release, leaving (2,1), and the second click would answer 409, so the test discriminates.
  - M2: F16 and F17 are present and accurate.
  - M3: 413 is in `API_ERROR_RESPONSES`; 409 is on all four re-entry routes (auth.py logout-all; me.py revoke, revoke-others, password). ARCHITECTURE §3, §6, §7 and §8 and the README are updated.
  - L1 and L2: 3.9-06/07/08 read correctly. 3.9-08 `²` would raise without the fullmatch fix.
  - L3: 3.8-20 discriminates, because `_revoke` filters only on `revoked_at IS NULL`, so the old path would have revoked the expired row.
  - L4: the ROADMAP line says "six found and fixed", 3.4-25 is tagged C6 only, and the 3.9-04 run id is given.
  - L5: the dummy-verify sentence is in the lockout bullet.
  - L6: 3.8-19 exists but does not discriminate (M2).
- **Design checks.**
  - Lock order: reservation, release and the stale conversion all run under `lock_user`, and refresh takes the user lock first.
  - Migration 0003: the counters CHECK and the new columns are dropped in reverse order on downgrade. The up/down/up CI step is green. 0003 is not yet on `v2`, so editing it in place is allowed (F9 precedent).
  - The counter query uses the existing partial unique index on active `family_id`.
  - The `.env.example` entry has its range and a comment, and 3.1-12 covers the 29 and 901 bounds.
  - ADR-0012 is amended consistently with the code, except for the M1 case.
- **Lint.** `ruff check` and `ruff format --check` are clean locally.
- **Could not verify.**
  - mypy locally (not installed; CI green).
  - The per-test presence in CI logs (not verbose).
  - Security audit run 3, which is pending. That is a pending gate item, not a finding.

**Missing scenarios:**
- 3.5/3.6 C9, C10: a right password whose write fails (500). Check the counters afterwards, and cover the owner with two typos retrying (M1).
- 3.8 C7, C10: 3 checks held, refresh, then a 4th re-entry answers 409; the successor row carries `pending` and `reserved_at` (M2).
- 3.8 C3: the timeout at `reserved_at + timeout − ε` (409) and at `reserved_at + timeout` (session ends) (L1).
- 3.8 C9: a check that reports back after its slot was declared stale (L2).
- 3.8 C8, C11: the 409 click retried after the first one finishes, which is what the README tells clients to do; also the double-click on password change and logout-all (3.8-18 covers 2 of the 4 routes).
- 3.9 C2: a `Content-Length` with more than 4300 digits (L3).

## Scorecard (by the independent reviewer)

| Area | Old code | After step 3 | Evidence |
| --- | --- | --- | --- |
| Folder structure & architecture | 6 | 9 | Counter queries live in `SessionRepository` and the decision in the service's `_take_slot` (auth.py:445-472); routers still call one service method; ARCHITECTURE §3, §6 and §8 match the code. |
| API design | 5 | 9 | 409 `auth.reauth_busy` and 413 `request.too_large` are stable problem+json codes, documented in OpenAPI (schemas/errors.py) and the README with retry guidance. |
| Database schema | 5 | 9 | `reauth_failures` / `reauth_pending` with a non-negative CHECK, timestamptz `reauth_reserved_at`, full downgrade (0003), parity test green. |
| Scalability & load balancing | 4 | 9 | Busy requests are refused before Argon2 and without holding a connection (3.8-06: 8×409, 3 verifications); unbounded Argon2 queue carried to step 4. |
| DSA / algorithms | 4 | 9 | Read, decide and write under the user lock bounds verifications per session; O(1) stale conversion; a late release can double-count (L2). |
| Code quality & correctness | 3 | 9 | Round 7 H1 fixed and proved (3.8-18); L2/L3 fixes tested. One failure-path defect remains: a failed write charges a right password (M1). |
| Duplication & reuse | 3 | 9 | One `_set_reauth` for reserve and release, shared `reauth_counters` test helper (tests/db.py); minor repetition of the column triple (L4). |
| Maintainability | 3 | 9 | Failure log complete against all 20 red runs; totals, ids and ADR-0012 consistent; two tests overstate what they prove (M2, L1). |
| Security | 2 | 9 | Burst budget kept while the owner's double-click is safe (3.8-06, 3.8-18); lost checks expire into failures (3.8-17); stricter Content-Length parsing. Audit run 3 on this redesign is pending. |
| **Overall** | **4** | **9.0** | Average of the nine areas (81 / 9). PASS: no Critical or High fixes remain. Fix M1 and M2 in this step, before merge. |
