# Project scorecard

Project-wide quality score per area, updated after every step's gate. Scores come from the
independent reviewer with evidence (see `docs/milestones/README.md` §5). The old code's
scores are the baseline from the review at `main` @ `209a9bd`.

"Not built yet" means the area has no code to judge so far; it is not a zero.

| Area | Old code (baseline) | After step 1 | After step 2 | After step 3 | After step 4 | … | Target |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Folder structure & architecture | 6 | 9 | 9 | 9 | 9 | | 10 |
| API design | 5 | 9 | 9 | 9 | 8 (fixed after round 2; rest carried to step 8) | | 10 |
| Database schema | 5 | not built yet | 9 | 9 | 9 | | 10 |
| Scalability & load balancing | 4 | 9 | 8 (carried to step 3) | 9 | 9 | | 10 |
| DSA / algorithms | 4 | not built yet | 9 | 9 | 9 | | 10 |
| Code quality & correctness | 3 | 9 | 9 | 9 | 8 (fixed after round 2) | | 10 |
| Duplication & reuse | 3 | 9 | 9 | 9 | 8 (fixed after round 2) | | 10 |
| Maintainability | 3 | 9 | 9 | 9 | 8 (fixed after round 2; carries on the roadmap) | | 10 |
| Security | 2 | 9 | 9 | 9 | 8 (M4 fixed; residuals carried to steps 6 and 9) | | 10 |
| **Overall** | **4** | **9** (9.0) | **9** (8.9) | **9** (9.0) | **8** (8.4, round 2) | | **10** |

## History

| Date | Step | Reviewer | Overall | Notes |
| --- | --- | --- | --- | --- |
| 2026-11-26 | Baseline | Review of old code | 4 | See the backend review document |
| 2026-11-27 | Step 1 | milestone-reviewer, round 3 (PASS) | 8 (8.4) | Rounds 1 (7) and 2 (8) failed on evidence gaps; see `step-1.md` |
| 2026-11-27 | Step 1 | milestone-reviewer, round 4 (PASS) | 9 (8.7) | Security and Scalability at 8: fixed |
| 2026-11-27 | Step 1 | milestone-reviewer, round 5 (PASS, final) | 9 (9.0) | Every touched area ≥ 9; merged |
| 2026-11-27 | Step 2 | milestone-reviewer, round 1 (FAIL) | 8 (8.2) | 4 High: transaction contract, error types, tenant scope, a false cross-check row |
| 2026-11-27 | Step 2 | milestone-reviewer, round 2 (PASS) | 9 (8.9) | No High; Medium findings fixed in the step |
| 2026-11-27 | Step 2 | milestone-reviewer, round 3 (PASS, final) | 9 (8.9) | Scalability 8 carried to step 3 (bounded Argon2 work, no idle connection while hashing); merged |
| 2026-12-04 | Step 3 | milestone-reviewer, rounds 1–7 (FAIL) | 8–8.8 | Races, lock order, re-entry budget design, request size; all fixed (see `step-3.md`) |
| 2026-12-04 | Step 3 | milestone-reviewer, rounds 8 (PASS), 9 (FAIL) | 9.0, 8.9 | Failure paths of the re-entry budget; fixed |
| 2026-12-04 | Step 3 | milestone-reviewer, round 10 (PASS, final) | 9 (9.0) | Every area 9; Scalability's step 2 carry closed; findings fixed without a further round (ADR-0013); merged |
| 2026-12-05 | Step 4 | milestone-reviewer, round 1 (FAIL) | not kept | 3 High, 7 Medium, 8 Low; the verbatim text was lost (F8 in `step-4.md`) |
| 2026-12-05 | Step 4 | milestone-reviewer, round 2 (PASS, final) | 8 (8.4) | No High. Areas at 8: their findings were fixed in the step after the round (ADR-0013, no further round) or carried to named items in steps 6, 8 and 9; merged |
