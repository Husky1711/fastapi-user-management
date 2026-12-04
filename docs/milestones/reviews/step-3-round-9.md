# Step 3: independent review, round 9 (verbatim)

### 5. Independent review: FAIL

Reviewer: milestone-reviewer agent (`.claude/agents/milestone-reviewer.md`), 2026-12-04, commit d4286a1

**Summary:** Most of the round 8 work is done properly. M2, L1, L3 and L4 are fixed, and the new tests 3.8-19, 3.8-21, 3.8-17 (boundary), 3.6-22 and 3.9-10 would each fail without their fix. CI is green at b6981a2, 7ce954f and the head d4286a1 (580 passed, 6 skipped, 1 xfailed, 99 %). But M1 is only half fixed. The session factory runs with `autoflush=False`, so the password UPDATE in `change_password` and the audit INSERT on all four re-entry routes are written when the savepoint closes. That happens after `reentry_write`'s `try`, so if that write fails, `block_failed` stays `False` and the slot is never freed. This is the `_replace_password` failure that round 8 M1 named. ADR-0012 and the resolution table say this case is fixed, so the report makes a false claim. That is High, so the verdict is FAIL.

| # | Finding | Severity | Evidence | Recommended fix |
| --- | --- | --- | --- | --- |
| H1 | **A write that fails when the savepoint closes still leaks the slot (M1 only half fixed).**<br>• The sessions are built with `autoflush=False` (app/infra/database.py:35-36). Inside the block, `_replace_password` only sets `user.password_hash` / `failed_login_count` on the object, and `audit.record` only calls `session.add`. Both are written to the database when `begin_nested()` commits, inside `transaction()` (database.py:66-67). That runs after `reentry_write`'s inner `try: yield` has returned normally (auth.py:540-545).<br>• So if the password UPDATE or the audit INSERT fails (connection lost, lock or statement timeout, constraint error), the savepoint is rolled back. That rollback also undoes `lock_and_recheck`'s release. But `block_failed` is still `False`, so `free_reauth_slot` is never called.<br>• The result is the round 8 M1 symptom: the slot stays at (f, 1), retries get 409 for 120 s, and then the slot counts as a wrong password. For password change, this is the main write itself, the `_replace_password` failure that round 8 M1 named.<br>• Unlike the outer `session.commit()`, this failure is not ambiguous: the savepoint is gone, so freeing the slot is safe.<br>• The tests miss it because 3.6-15, 3.6-22 and 3.5-16 only make `revoke_all` / `revoke_family` fail, and those statements run inside the block.<br>• ADR-0012 §2 ("a failed write never later counts as a wrong password") and the round 8 resolution row M1 are therefore false for this path. | High | app/services/auth.py:526-548; app/infra/database.py:35-36, :62-71; app/services/me.py:163-170 (`_replace_password` only sets attributes), :155-156; app/services/audit.py:41 (`add` only); docs/adr/0012…md §2; docs/milestones/step-3.md:466 | Write everything inside the block. Call `await session.flush()` as the last statement inside the inner `try` of `reentry_write`, so a failed write sets `block_failed`. Better still, have `transaction()` say whether the failure happened before the outer commit, and free the slot in every case except that one. Add tests: (a) password change where the user UPDATE fails (for example, make `AuditRepository.add` or the flush raise `OperationalError`), and (b) revoke-others where the audit INSERT fails. Both should assert that the counters return to (f, 0) and that the retry answers 204. |
| L1 | **3.6-23 does not test what it claims.** `release_reauth` is patched, so the block fails at `lock_and_recheck`'s own release, and the `revoke_all` patch is never reached. "The original error stands" cannot be told apart from the cleanup's error: without the `try/except` in `free_reauth_slot`, the cleanup's `OperationalError` would also produce `500 server.internal_error`. Only the log line distinguishes the two. "Logged without details" is not asserted. | Low | tests/integration/test_s3_6_me.py (3.6-23, the two `monkeypatch.setattr` calls and the asserts); docs/milestones/step-3.md:202 | Make the cleanup raise a different exception type from the write, and assert the logged `error` field and that the response came from the original error. For example, use a `release_reauth` that fails only on its second call. Drop the dead `revoke_all` patch or rename the scenario. |
| L2 | **The F18 entry misstates how run 47188131006 ended.** It says the run was "cancelled at the 20-minute limit". The Test job ran 19:43:29–19:56:23 (about 13 min) and was cancelled when c654f1b was pushed, by the workflow's `concurrency: cancel-in-progress`. The log shows the hang began in test_s3_8_races.py at 19:44:46, followed by "The operation was canceled." at 19:56:16. The hang itself is recorded correctly. | Low | job 144545756188; .github/workflows/*.yml:11-13, :38; docs/milestones/step-3.md:296 | Reword: "hung in 3.8 and was cancelled by the next push (concurrency group) after 12 min". |
| L3 | **Stale records.** The header verdict still says "review rounds 1–7 FAIL … round 8 pending", but round 8 has been recorded as PASS (line 366). Row 3.6-15 says "counters 0/0 on both devices", but the test asserts three rows since F19 (b6981a2). | Low | docs/milestones/step-3.md:5, :194; tests/integration/test_s3_6_me.py:311-313 | Update the header line and the 3.6-15 expected text. |
| L4 | **Commit hygiene.** 7ce954f is typed `docs:`, but it adds test 3.6-23. 6a4beeb ships the fix together with its tests in one commit, so there is no failing-first run for 3.6-22 / 3.8-21. In earlier rounds the author pushed tests before fixes (6cffa6b). Discrimination was verified here by reading the code instead. | Low | `git show --stat 7ce954f 6a4beeb` | Keep one logical change per commit (`test:` for tests). For security fixes, push the test before the fix. |
| L5 | **`free_reauth_slot` logs too little to act on.** The warning contains only the exception type, so an operator cannot tell which session is stuck for up to 120 s. | Low | app/services/auth.py:562-563 | Add `user_id` and `session_id` (UUIDs are not secrets) to the structured fields. |

**Report claims verified:**
- **CI (via `gh`).**
  - 47188131006 (6a4beeb): Type check failed on `Row[tuple[...]]` (sessions.py:43/140/176). The Test job hung in 3.8 and was cancelled. The F18 wording is wrong (L2).
  - 47190417462 (c654f1b): cancelled by the next push; Type check green.
  - 47190649628 (ca6d143): one failure, `test_s3_6_15`, `[(0,0),(0,0),(0,0)] == [(0,0),(0,0)]`, exactly as F19 says.
  - 47191040032 (b6981a2): all green, 579 passed. `auth.py` missed 561-562, the cleanup's `except`.
  - 47191566350 (7ce954f): all green, 580 passed, `auth.py` 99 % (misses 328->330, 487->exit), TOTAL 99 %.
  - 47192000277 (d4286a1): all four jobs green, 580 passed, 6 skipped, 1 xfailed.
  - 572 + 8 = 580 matches the new tests: 3.6-22 ×2, 3.6-23, 3.8-18 +2 routes, 3.8-21, 3.8-22, 3.9-10.
- **Failure log.** All six new non-green runs (two cancelled, one red test run, plus the red type check inside 47188131006) map to F18 or F19. 62 runs on the branch in total. Earlier rounds verified the older runs.
- **Totals.** 14+11+14+25+19+23+9+22+10 = 147. 89 + 58 = 147, and the five new ids are listed. 146 passing + 1 strict xfail. "17 fixed (F1–F11, F13, F14, F16–F19)" adds up.
- **Ids vs test names.** `test_s3_6_22_…`, `test_s3_6_23_…`, `test_s3_8_21_…`, `test_s3_8_22_…` and `test_s3_9_10_…` all exist.
- **Would each test fail without its fix?**
  - 3.8-19: without the `pending` carry the successor reads (0,0), so `while_checking` fails. Without the `reserved_at` carry, `times[1]` is `None`, so it fails.
  - 3.8-21: without the carry, the fourth re-entry reserves a slot and blocks inside `holding_verify`, so the `asyncio.timeout` fails the test.
  - 3.8-17: with `>` instead of `>=`, the request at `stale_at` answers 409, so it fails. The 1 µs-before case asserts 409.
  - 3.6-22: without the free, the counters are (2,1) and the retry answers 409, for both the DB and the hash variants.
  - 3.5-16 (logout-all) and 3.6-15: (0,1) without the free.
  - 3.9-10: `int("9"*5000)` raises. Without `lstrip`, the zero-padded length is wrongly 413.
  - 3.8-18: traced all four route expectations (404 / 204 / 401 (1,0) / 401 []); they are consistent with the code.
  - 3.6-23: only the log line discriminates (L1).
- **`reentry_write` / `free_reauth_slot` paths traced.**
  - A block exception rolls back the savepoint, `transaction`'s `finally` clears the unit-of-work flag before the outer `except`, and the slot is freed once. That frees a real slot and is not a double release, because the savepoint undid the first release.
  - A refusal raised after the commit is not freed again.
  - A failing outer commit is not freed (accepted in ADR-0012).
  - `CancelledError` is not caught (falls back to the timeout, documented).
  - The ids are read before the block, so an expired `current.user` cannot trigger a lazy load.
  - `free_reauth_slot` swallows its own error and logs it.
  - Defect found: the savepoint-close flush path (H1).
- **Round 8 table rows.** M2, L1, L3 and L4 are implemented as stated. L2 is accepted in ADR-0012 and in the step 4 ROADMAP line, and pinned by 3.8-22 (traced: (2,0), then the session ends). M1 is partial (H1).
- **Lint.** `ruff check` and `ruff format --check` pass locally.
- **Could not verify.** mypy locally (CI is green). Per-test pass lines (CI output is not verbose). Security audit run 4, which is pending: a gate item, not a finding.

**Missing scenarios:**
- 3.6 / 3.5, C9 and C10: the write fails when the savepoint closes. Cover password change with a failing user UPDATE, and the audit INSERT failing on revoke-others, revoke-one and logout-all. Assert the counters and the immediate retry (H1).
- 3.6 C9: the cleanup fails with an error different from the write's, proving the original error is the one returned (L1).
- 3.8 C9: the client disconnects or the task is cancelled during the write after a right password. This is documented as falling back to the timeout; pin it with a test like 3.8-22.
- 3.8 C7: `free_reauth_slot` running after a stale conversion has already cleared `pending` (same class as L2; pin or document).

## Scorecard (by the independent reviewer)

| Area | Old code | After step 3 | Evidence |
| --- | --- | --- | --- |
| Folder structure & architecture | 6 | 9 | `reentry_write` / `free_reauth_slot` live in the service layer, and the shared counter columns are in `SessionRepository` (sessions.py:35-43). Routers are unchanged and call one service method each. |
| API design | 5 | 9 | 409 `auth.reauth_busy` is on all four re-entry routes, with retry behaviour pinned by 3.8-18. A huge `Content-Length` now gives 413, not 500 (3.9-10). |
| Database schema | 5 | 9 | No schema change this round. The `pending` and `reserved_at` carry on rotation is now proved (3.8-19). |
| Scalability & load balancing | 4 | 9 | Busy checks are refused before Argon2 (3.8-21: `len(calls) == 3`). The Argon2 queue bound, needed to stay under the timeout, is carried to step 4 (ROADMAP). |
| DSA / algorithms | 4 | 9 | Exact `>=` timeout boundary proved (3.8-17). Late-report double counting accepted, documented and pinned (3.8-22). |
| Code quality & correctness | 3 | 8 | The failed-write slot release misses writes made when the savepoint closes (password UPDATE, audit INSERT) because of `autoflush=False` (H1, auth.py:540-545). |
| Duplication & reuse | 3 | 9 | `_COUNTER_COLUMNS` / `_counters`; `REAUTH_BUSY = ReauthBusy.default_code`; one `reentry_write` reused on four routes. |
| Maintainability | 3 | 9 | Totals, ids and failure log consistent with CI. Minor stale or inaccurate lines: header verdict, 3.6-15 row, F18 wording (L2, L3). |
| Security | 2 | 9 | The thief's budget survives refresh (3.8-21) and every remaining error is stricter on the owner, never in a thief's favour. H1 affects the owner's availability, not guess count. Audit run 4 pending. |
| **Overall** | **4** | **8.9** | Average of the nine areas (80 / 9). FAIL: H1 (an M1 case still unfixed and claimed fixed in ADR-0012 and the round 8 table). |
