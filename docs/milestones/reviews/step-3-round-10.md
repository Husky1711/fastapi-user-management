# Step 3: independent review, round 10 (verbatim)

### 5. Independent review: PASS

Reviewer: milestone-reviewer agent (`.claude/agents/milestone-reviewer.md`), 2026-12-04, commit c4d3653

**Summary:** Round 9's H1 is fixed. `transaction()` now yields a `UnitOfWork`, and `committing` is set only after the savepoint has closed without error (app/infra/database.py:75-86). `reentry_write` frees the slot for every failure that reaches it with `committing` still False (app/services/auth.py:539-546). 3.6-24 was red in all five variants with the leaked slot `[(0, 0), (2, 1)]` before the fix and is green after it. 3.6-25 would catch the flag being set too early. CI is green at 75ac263 and at the docs-only head c4d3653: 587 passed, 6 skipped, 1 xfailed, 99 %. There is no Critical or High finding, so the verdict is PASS. The leftovers are:
- the new tests show that a database error during password change writes the new password's full Argon2 hash to the app log (M1, already carried to step 8);
- a narrow path where the slot is not freed (L1);
- some overstated wording in the resolution table and the ADR.

| # | Finding | Severity | Evidence | Recommended fix |
| --- | --- | --- | --- | --- |
| M1 | **The new password's full Argon2id hash is written to the app's error log when the password UPDATE fails.**<br>• SQLAlchemy puts the bound parameters into the exception text, and the "unhandled exception" log line keeps the whole traceback.<br>• `redact()` masks only URLs, key=value pairs and auth headers, so a `$argon2id$…` value passes through. `mask_emails` does work: the e-mail shows as `m***@example.com`.<br>• The project's own redaction treats `password_hash` as a secret field name. CLAUDE.md says "No secrets … in logs".<br>• The same leak applies to any database error on a statement that carries a hash, such as signup's INSERT or a rehash on login.<br>• It is already carried to step 8 as a "hardening note" (`hide_parameters`), but this round's tests show it on a realistic path, and an offline-crackable hash in a central log is more than hardening. | Medium | CI job 145246749712… more precisely job 145246750195 (run 47391776381), 3.6-24 `[password-user_update]`: the log line `"message": "unhandled exception"` contains `[parameters: ('$argon2id$v=19$m=65536,t=3,p=4$7Eqe…$c0T1tszNOZ1bBrxW6YUXBogUlcSdksBVsVI7jVFAOj8', -1, UUID(…))]`; app/infra/database.py:22-31 (no `hide_parameters`); app/core/redaction.py:40-46; docs/milestones/step-3.md:631, :652; ROADMAP.md:258 | Pull the step 8 item into this step. It is one line: `hide_parameters=True` in `create_async_engine`. Also add a redaction pattern for `$argon2…$` strings. Assert in the `password-user_update` variant of 3.6-24 that `"$argon2"` does not appear in the captured log text. |
| L1 | **A failure while `transaction()` is being entered still leaks the slot.**<br>• If `__aenter__` raises (in `session.begin()` / `begin_nested()`, before the `yield`), then `as unit` is never bound, `unit` stays `None`, and `free_reauth_slot` is skipped.<br>• Nothing of the block ran, so the slot reserved earlier stays held and counts as a wrong password after 120 s.<br>• Whether this can happen depends on whether the SAVEPOINT is sent when entering or lazily on the first statement (lazy sends it inside the block, where the path is covered). Either way, the ADR's "every failure before that frees the slot" is broader than the code. | Low | app/services/auth.py:539-545; docs/adr/0012…md §2 ("every failure before that frees the slot"); docs/milestones/step-3.md:473 | Free the slot unless the commit was reached: `if verified_hash is not None and not (unit is not None and unit.committing)`. `NestedUnitOfWork` then just fails the cleanup, which is logged. Or reword the ADR. |
| L2 | **Two rows of the resolution table say more than the commits and tests show.**<br>• L4 row: the fix commit c6d06eb also adds test 3.6-25 and changes 3.6-23 (47 test lines), so test changes did not each get their own `test:` commit.<br>• L5 row: it says `user_id` and `session_id` are "asserted in 3.6-23". Only `session_id` is asserted. | Low | `git show --stat c6d06eb` (tests/integration/test_s3_6_me.py, 47 lines); tests/integration/test_s3_6_me.py (3.6-23: `assert (fields["error"], str(fields["session_id"])) == …`); step-3.md:477-478 | Assert `fields["user_id"]` as well. Reword the L4 row. |
| L3 | **The cancellation wording is wrong on two points.**<br>• "No cleanup can run in a cancelled task" (ADR-0012 §2): with asyncio cancellation, later `await`s do run. `transaction()`'s `except BaseException: await _end_after_failure(...)` runs in 3.8-23, which is why the user lock is released and the retry answers 204 at once. Not freeing on `CancelledError` is a design choice (the safe direction), not something forced.<br>• "Client gone" (3.8-23 docstring, row 3.8-23): the app does not cancel a handler when the client disconnects (app/core/middleware.py:198-226 logs 499 and lets the app finish). Cancellation in practice comes from server shutdown. | Low | docs/adr/0012…md §2; tests/integration/test_s3_8_races.py (3.8-23 docstring); app/core/middleware.py:198-226 | Reword: "a cancelled request (server shutdown) does not free the slot by choice: we don't catch `CancelledError`, and the timeout frees the slot". |
| L4 | **In 3.8-23, a hang can turn into a misleading failure.** `contextlib.suppress(asyncio.CancelledError)` sits inside `asyncio.timeout(...)`. If the timeout fires during `await request`, the suppress swallows the timeout's own `CancelledError`, so no `TimeoutError` is raised. The test then goes on and fails later with an unrelated assertion. | Low | tests/integration/test_s3_8_races.py (3.8-23, the `async with asyncio.timeout` / `suppress` block) | Await the request outside the suppress, e.g. `await asyncio.wait({request}, timeout=WAIT_LIMIT_SECONDS)`, then assert `request.cancelled()`. |
| L5 | **The audit run 4 record is unfinished and contradicts itself.**<br>• The literal placeholder `RUN4CRITIC` is committed.<br>• "No findings at any status" sits next to "It independently found the savepoint-close defect". | Low | docs/milestones/step-3.md:619-625 | Fill in the critic's result when it arrives (pending, not a finding). Say "no findings in its hunt result; one defect recorded outside it (fixed, c6d06eb)". |

**Report claims verified:**
- **CI (via `gh`).**
  - 47391776381 (b04c845, F20): Test job failed with 6 failures, 579 passed. The five 3.6-24 variants each failed with `[(0, 0), (2, 1)] == [(0, 0), (2, 0)]`. 3.6-23 failed with `[] == [OperationalError]`, which is a test fault, as F20/F21 say.
  - 47392306647 (c6d06eb, F21): 1 failed (3.6-23, the last line was `(Background on this error at …)`), 585 passed. This matches F21.
  - 47392742222 (75ac263): all four jobs green, 587 passed, 6 skipped, 1 xfailed. `auth.py` 99 % (misses 328->330, 487->exit), TOTAL 99 %.
  - 47393112445 (c4d3653, the docs-only head): all four jobs green, 587 passed, TOTAL 99 %.
  - The test count adds up: 580 + 5 (3.6-24) + 1 (3.6-25) + 1 (3.8-23) = 587.
  - dc089bc has no run of its own (pushed together with 75ac263).
- **Failure log.** The only non-green runs since round 9 are 47391776381 (F20) and 47392306647 (F21), and both are recorded. "18 fixed (F1–F11, F13, F14, F16–F19, F21)" adds up to 18. The expected red runs are F12, F15 and F20. The F18 rewording (L2 of round 9) is correct.
- **Totals.** 14+11+14+25+19+25+9+23+10 = 150, and 89 + 61 = 150. That is 149 passing + 1 strict xfail. I extracted 150 unique ids from the report. Every id without a matching `test_s3_*` function is a CI-step or C12 row already accepted in earlier rounds. 3.6-23, 3.6-24, 3.6-25 and 3.8-23 all exist as test functions.
- **Would each test fail without its fix?**
  - 3.6-24 (5 variants):
    - In each variant the failing write is the savepoint's flush: `audit.record` only calls `add`, and the −1 count is set after `_replace_password`'s statements. The CHECK constraints `ck_users_failed_login_count_not_negative` and the audit action format are real (see the CI log).
    - Without the fix the slot stays (2, 1) and the retry hits 2 + 1 ≥ 3, so it answers 409. The red run proves this for all five variants.
  - 3.6-25: if `committing` were set at the end of the block instead of after the savepoint closes, the flush case would give True and the test would fail. `db.commit` is restored by monkeypatch before the `db` fixture tears down, because fixtures are set up in argument order and torn down in reverse.
  - 3.6-23 (rewritten): without the `try/except` in `free_reauth_slot`, the `RuntimeError` would replace the original error and chain it, so `"RuntimeError" not in traceback` fails. The first `release_reauth` call is `lock_and_recheck`'s, since `_take_slot` uses `reserve_reauth`.
  - 3.8-23: a pinning test, not a fix test. It fails if someone starts catching `CancelledError` or if the write is applied. Its ordering assumption (owner's session first, by `created_at`) is safe: the two logins are separated by an Argon2 verify.
- **`transaction()` change.**
  - All 11 callers were checked (auth.py ×8, admin.py, `reentry_write`, `free_reauth_slot`). The others ignore the yielded value, so the change is type-compatible (mypy green in CI).
  - `committing` stays False on the `_end_after_failure` path, whether its commit succeeds or falls back to a rollback.
  - There is no nesting: `free_reauth_slot` runs only after the `finally` of `transaction()` has cleared the session marker.
  - There is no double release. The savepoint rollback undid `lock_and_recheck`'s release, so the cleanup's release is the only one that sticks.
  - A refusal raised after the block is still not freed again.
- **Lint.** `ruff check` and `ruff format --check` pass locally (ruff 0.16.9).
- **Could not verify.**
  - mypy and pytest locally (no environment). CI is green.
  - Whether SQLAlchemy 2.1 sends the SAVEPOINT when `begin_nested()` is entered or lazily (L1). SQLAlchemy is not installed here.
  - Security audit run 4's final coverage critic is pending. This is a gate item, not a finding.

**Missing scenarios:**
- 3.6 C9: `transaction()` failing as it is entered (SAVEPOINT / pool timeout) after a right password. Assert what happens to the slot (L1).
- 3.6 / 3.7 C6 and C10: a database error on a statement that carries a password hash must not put the hash in the log. Assert `"$argon2"` is absent from the captured log of 3.6-24 `password-user_update` (M1).
- 3.8 C7: a failing outer COMMIT on the real pool, showing that the slot falls back to the timeout. Today only the `committing` flag is pinned (3.6-25); the end-to-end behaviour of the accepted case is not.

## Scorecard (by the independent reviewer)

| Area | Old code | After step 3 | Evidence |
| --- | --- | --- | --- |
| Folder structure & architecture | 6 | 9 | `UnitOfWork` lives next to `transaction()` in infra (database.py:43-86). The service reads only one flag from it. Routers are unchanged and call one service method each. |
| API design | 5 | 9 | Re-entry routes answer 500, then 204 on retry, after any write failure before the commit (3.6-24, all four routes). 409 `auth.reauth_busy` and 413 are documented. |
| Database schema | 5 | 9 | No schema change this round. The CHECK constraints (`ck_users_failed_login_count_not_negative`, audit action format) are the real guards that 3.6-24 triggers. |
| Scalability & load balancing | 4 | 9 | The fix adds no queries: the cleanup runs only on failure, as one locked UPDATE. The Argon2 queue bound is carried to step 4 (ROADMAP). |
| DSA / algorithms | 4 | 9 | The slot accounting is now right for block, savepoint-close and commit failures (3.6-24, 3.6-25). The narrow entry-failure path is L1. |
| Code quality & correctness | 3 | 9 | H1 is fixed: `reentry_write` uses an explicit `committing` flag instead of `block_failed` (auth.py:539-546). Tests were pushed red first. Minor: L1. |
| Duplication & reuse | 3 | 9 | One `reentry_write` is shared by four routes. 3.6-24 is one parametrised test with the helpers `_savepoint_route` / `_break_at_flush`. |
| Maintainability | 3 | 9 | Totals, ids and the failure log match CI. Remaining wording issues: the L4/L5 rows (L2), the cancellation text (L3), the `RUN4CRITIC` placeholder (L5). |
| Security | 2 | 9 | Every failed write now frees the owner's slot, and every remaining edge case is stricter on the owner, never in a thief's favour. The Argon2 hash in error logs (M1) is carried to step 8 (`hide_parameters`), but should be pulled forward. Audit run 4 critic pending. |
| **Overall** | **4** | **9.0** | Average of the nine areas (81 / 9). PASS: no Critical or High finding. Fix M1 before merge if possible; L1–L5 are polish. |
