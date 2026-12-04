# Step 3: independent review, round 7 (verbatim)

### 5. Independent review: FAIL

Reviewer: milestone-reviewer agent (`.claude/agents/milestone-reviewer.md`), 2026-12-04, commit 01ec3fc

**Summary:** I checked every row of the round 6 table against the code, tests and CI. Each one is implemented, and the two run-2 audit fixes were proved by tests that failed first (run 47181716640: 4 failed, exactly as F15 says). The latest run, 47182762724, is green: 555 passed, 6 skipped, 1 xfailed, 98.88 % coverage. The verdict is still FAIL, for one reason. The round 6 M1 fix ends the session whenever a reservation finds the budget full, and attempts that are still in flight count toward "full". So the owner's realistic flow of two typos followed by a double-clicked right password signs the owner out. The report claims the opposite for this flow (3.6-21), and the test that backs that claim would pass with or without the round 6 fix. The failure log also misses one red CI run.

| # | Finding | Severity | Evidence | Recommended fix |
| --- | --- | --- | --- | --- |
| H1 | **A right password sent twice at once signs the owner out (a real double-click, not one click after another).** The M1 fix treats `take_reauth_attempt() is None` as "budget used up" and revokes the family (auth.py:434-436). The UPDATE's condition `reauth_attempts < limit` (sessions.py:289) also counts slots that requests still inside Argon2 hold. Step by step, after two typos (`reauth_attempts` = 2):<br>• Request A reserves the last slot (count 3) and commits.<br>• Request B arrives while A is still hashing. Its reservation finds 3 = limit, so it ends the session (`reauth_failed`) and answers 401 `auth.invalid_token`.<br>• A then verifies the right password, but `lock_and_recheck` finds no live session (auth.py:498-501) and also answers 401 `auth.invalid_token`.<br>The owner typed the right password and is signed out. This contradicts ADR-0012 §2 ("when the budget is used up [by wrong passwords]… A right password restores the budget") and the report's 3.6-21 row ("a double-clicked 'sign out that device'… the owner stays signed in"). It is the same class and impact as round 6 H1 (owner signed out in a double-click flow), which was rated High. 3.8-06 even asserts this behaviour for the thief case (the session ends while three slots are still held), so the design already knows it happens. Only the owner's case is unaccounted for. | High | app/services/auth.py:426-436; app/repositories/sessions.py:283-295; docs/adr/0012-reauthentication-budget-per-session.md:24-27; docs/milestones/step-3.md:200; tests/integration/test_s3_8_races.py:367-384 | Either: (a) end the session at reservation only when the slots were used up by *recorded* failures, not by slots still in flight. For example, store `reauth_reserved_at` and treat a full budget as used up only when its last reservation is older than any Argon2 run could take; otherwise refuse without ending. Or (b) keep the behaviour, state it in ADR-0012 (an in-flight attempt counts as used, so parallel re-entries near the limit end the session), and correct the 3.6-21 row. Either way, add a concurrent test: two typos, then two parallel right-password requests, asserting the chosen outcome. |
| M1 | **Test 3.6-21 does not prove its claim.** Its sequence is: two typos (count 2), click 1 reserves 3 and resets to 0 (204), click 2 reserves 1 (404), third typo makes it 2. Without the round 6 fix, click 2's reset is rolled back, so the count is 1 after it and 2 after the typo. Two is still below 3, so the result is again 401 for the typo and 200 for `/me`. The test passes with or without the fix. Only 3.6-16 (`reauth_attempts == [0]`) actually catches the regression. | Medium | tests/integration/test_s3_6_me.py:335-352; app/services/me.py:59-73 | Order the flow so it breaks without the fix: two 404 clicks with the right password, then one typo; the owner must stay signed in. Then send the two clicks in parallel (see H1). |
| M2 | **A red CI run is missing from the failure log.** Run 46085434523 (commit 4091fc0, the round 6 fix) failed the type check (`test_s3_6_me.py:347: Incompatible types in assignment`, `:352: "str" has no attribute "status_code"`). Commit 0e78fd5 fixed it. It is in neither F1–F15 nor the totals ("Failures found and fixed during the step: 13"). CLAUDE.md: "Never hide or silently fix a failure; record it." Rated Medium, as the same omission was in round 1 (M3, F10). | Medium | `gh api …/runs/46085434523/jobs`: Type check = failure; job 140793802903 log; docs/milestones/step-3.md:25, :262-280 | Add F16 (mypy, loop variable reused in 3.6-21, fixed in run 46085635297) and update the totals line. |
| M3 | **The new 413 `request.too_large` is not documented.** It is not in the OpenAPI error responses (`API_ERROR_RESPONSES` / `COMMON_ERROR_RESPONSES` have no 413). ARCHITECTURE §3 still describes `middleware.py` as "request id, security headers, access log; error boundary". README's "Notes for API clients" doesn't mention the limit. Definition of Done: "documented error codes; README/docs updated if behaviour changed." | Medium | app/schemas/errors.py:55-73; docs/ARCHITECTURE.md:89; README.md:34-44; app/core/middleware.py:220-257 | Add a 413 problem response to the body routes (or to the common responses), one line in ARCHITECTURE §3 and §8, and a README note. |
| L1 | 3.9-01 says the body is "refused before reading" but cannot tell the `Content-Length` path from the counting path: if the declared check were deleted, the stream count would still answer 413. The exact boundary (`max_bytes` passes, `max_bytes + 1` fails) is not tested either. 3.9-03 stays around 200 bytes under the limit and 3.9-01 goes about 40 bytes over. | Low | tests/integration/test_s3_9_request_limits.py:24-32, :51-59; middleware.py:237, :248 | Unit-test the declared path with a `receive` that fails if it is called. Add a boundary pair at exactly `max_bytes` and `max_bytes + 1`. |
| L2 | `declared.isdigit()` accepts latin-1 superscript digits ("²"), and `int("²")` raises `ValueError`, which would become a 500. The h11 and httptools servers reject such headers before the app runs, so it is latent. | Low | app/core/middleware.py:237 | Match `[0-9]+` with `fullmatch`, or use `try int()` and fall through to counting. |
| L3 | When the reservation fails because the session expired but was not revoked (a narrow race at the idle boundary), the session is revoked as `reauth_failed` and audited `auth.session_ended_after_reauth_failures`. That mislabels a plain expiry. | Low | app/services/auth.py:435-436, :447-457 | Revoke and audit only when an active row exists (`active_in_family` under the lock), or use a separate reason. |
| L4 | Stale records:<br>• The report header's "Latest CI run" is 47182215046, not 47182762724 (head 01ec3fc).<br>• The 3.9 log says 3.9-04 ran "in the run after it", with no run id.<br>• The step 3 audit line in ROADMAP still says "four found and fixed", although run 2 found two more.<br>• 3.4-25 is tagged C7, but the test has no concurrency. | Low | docs/milestones/step-3.md:4, :22, :145; docs/ROADMAP.md (step 3 audit item) | Update the links and the text. |
| L5 | In ARCHITECTURE, the sentence "Unknown emails still run a dummy Argon2 verify…" was moved into the re-entry bullet; it belongs to the lockout bullet. | Low | docs/ARCHITECTURE.md (Authentication section, "Re-entering the password" bullet) | Move it back. |
| L6 | A round 6 missing scenario is still not tested: a refresh racing a reservation (both under the user lock). | Low | Round 6 "Missing scenarios"; tests/integration/test_s3_8_races.py (no such test) | Add it to 3.8, or mark it N/A with a reason. |

**Report claims verified:**
- **CI.**
  - Run 47182762724 (01ec3fc): Lint, Type check, Test and Compose all succeeded. Test job 144526292560: `555 passed, 6 skipped, 1 xfailed`, total 98.88 %. `auth.py` is at 99 % (only branch 320->322 missed); `me.py` and `sessions.py` are at 100 %; `middleware.py` is at 98 % (only the error boundary's non-HTTP branch is missed).
  - Run 47182215046 (205db4d): green.
  - Run 47181716640 (6cffa6b): exactly the 4 failures F15 describes (3.4-25 [locked]/[disabled] got `['verify', 'hash']`; 3.9-01/02 got 422).
  - The +1 test between those runs matches 3.9-04.
  - The unrecorded red run 46085434523 is M2.
- **Totals.**
  - Sections: 14+11+14+25+19+21+9+17+5 = 135.
  - Added ids, by origin: 1+7+5+4+9+3+3+4+4+6 = 46, and 89 + 46 = 135.
  - "134 passing + 1 strict xfail" matches CI.
  - "13 fixed" is wrong by one (M2).
- **Ids vs test names.**
  - Every "test" id has a matching `test_s3_<sec>_<nn>_` function, and 3.8 now has one function per id (3_8_14 and 3_8_15 are separate).
  - Ids without a function are the C12, Compose and CI-step rows, and 3.2-08 (step 2 parity tests).
  - Duplicate function ids remain at 1_12, 2_04, 4_03 and 4_09; no explicit claim covers them.
- **Round 6 rows, one by one.**
  - H1: `NotFound` is raised after the commit (me.py:59-73), and 3.6-16 asserts `[0]`; that assertion would have been `[1]` before the fix. 3.6-21 does not discriminate (M1).
  - H2: 3.8-16 asserts that the successor row carries `[2]`, that the third guess makes the refresh fail, and that the last row is `REAUTH_FAILED`.
  - H3: rows 3.6-17 and 3.8-10, the step 4 carry note and the 3.6-17 docstring now match ADR-0012.
  - M1: `_end_for_reauth_failures` is called from the reservation (auth.py:435-436), and 3.8-17 covers both variants. The fix introduced H1.
  - M2: audit run 2 is recorded. Its two findings have tests that failed first and code fixes (auth.py:129; `BodySizeLimitMiddleware`). I could not verify the audit output itself, which is outside the repository.
  - L1: 3.8-15 split out. L2: 3.8-06 is deterministic (holds three, sends the right password, releases).
  - L3: 3.8-15 asserts `checked == []`. L4: ci.yml:286 checks that the stolen refresh token is dead.
  - L5: ADR-0011 marks the superseded passages inline (lines 28, 39). L6: ADR-0012 consequences and the ROADMAP step 7 alert line are present.
- **Earlier rounds, spot check.**
  - Lock order: every new path (`_reserve_reauth`, `_end_for_reauth_failures`) runs under `lock_user` before touching session rows.
  - Still intact: `no_store` on errors (`problem_response`, also on the 413), `is_unique_violation`, the strict xfail on 3.4-24, the `created_at = max(...)` clock-skew guard, and the refuse-below-2×-access-TTL validator.
- **Carried items.** ROADMAP has lines for:
  - step 4: rate limits, the anonymous lockout, the Argon2 queue, the signup probe;
  - step 6: V2.2.3 and the 3.4-24 probe;
  - step 7: hard-delete re-test, unknown-email audit, the reauth alert, `create-admin` audit;
  - step 8: `hide_parameters` and echo;
  - step 9: V2.1.7 and V2.4.5.
- **ASVS table.** Consistent with 4.0.3 level 2 for the flows. V3.3.4 still passes, and H1 is about availability, not a bypass.
- **Cross-check table.** Unchanged since round 6, which verified it complete for the old `routes/login.py` at 209a9bd. The old code had no body limit, so no new row is needed.
- **Settings.** `REQUEST__MAX_BODY_BYTES` is in `.env.example` with bounds and a comment.
- **Lint.** `ruff check` and `ruff format --check` are clean locally.
- **Could not verify.**
  - Per-run presence of individual tests (the CI log isn't verbose).
  - The security-audit output.
  - I did not run the suite locally.

**Missing scenarios:**
- 3.6/3.8 C7, C11: two typos, then two *parallel* right-password re-entries (double-click). Decide and assert the outcome (H1).
- 3.6 C8, C10: two right-password 404 clicks, then a typo, and the owner stays signed in. This order actually fails without the round 6 fix (M1).
- 3.8 C7: a refresh racing a reservation (L6).
- 3.8 C3: an idle session expiring between authentication and reservation; it should not be labelled `reauth_failed` (L3).
- 3.9 C3: body of exactly `max_bytes` versus `max_bytes + 1`; the declared path proved not to read the body (L1).
- 3.9 C2: `Content-Length` that is not numeric (L2).
- 3.9 C11: 413 on the real stack (uvicorn) in the Compose job. Today only ASGITransport covers it.

## Scorecard (by the independent reviewer)

| Area | Old code | After step 3 | Evidence |
| --- | --- | --- | --- |
| Folder structure & architecture | 6 | 9 | The body limit sits in `core/middleware.py` with its own `RequestSettings` section; shared `_end_for_reauth_failures`; layers intact (routers call one service, me.py:49-57). ARCHITECTURE §3 not updated for the new middleware (M3). |
| API design | 5 | 9 | Stable problem+json codes everywhere, including `request.too_large` with no-store (3.9-01); 404 raised after the commit (me.py:70-73). 413 is missing from OpenAPI (M3). |
| Database schema | 5 | 9 | Unchanged since round 6: `reauth_attempts` with CHECK ≥ 0, the `reauth_failed` reason, partial unique active index, complete downgrade (0003). |
| Scalability & load balancing | 4 | 9 | Bodies capped before buffering (middleware.py:236-253); no connection held during Argon2; bounded hash pool. Unbounded Argon2 queue carried to step 4 (ROADMAP). |
| DSA / algorithms | 4 | 9 | Atomic `UPDATE … RETURNING` reservation bounds verifications (3.8-06, deterministic); bulk revocations; deadlock-free lock order (3.8-01, 3.8-12). |
| Code quality & correctness | 3 | 8 | Round 6 defects fixed and tested (3.6-16, 3.8-16, 3.8-17), but the M1 fix ends the owner's session when a right password is in flight (H1, auth.py:434-436). |
| Duplication & reuse | 3 | 9 | One `_end_for_reauth_failures` for both ending paths (auth.py:443-457); one `verify_current_password`/`lock_and_recheck` for four writes; `_audit_outcome` shared. |
| Maintainability | 3 | 8 | ADRs 0011 and 0012 updated, and totals and ids add up. But a red run is missing from the failure log (M2), 3.6-21 doesn't check its claim (M1), and the header, ROADMAP and ARCHITECTURE text is stale (L4, L5, M3). |
| Security | 2 | 9 | Audit re-run on the final code, with both findings proved and fixed (3.4-25, 3.9-01..04); burst-safe budget; rotation carry tested (3.8-16). Rate limits are carried to step 4. |
| **Overall** | **4** | **8.8** | Average of the nine areas (79 / 9). FAIL until H1 is fixed or deliberately documented and tested. M1–M3 should be fixed in this step. |
