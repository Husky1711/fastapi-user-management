# 13. Bounded cost for the step gate

- Status: accepted
- Date: 2026-12-04
- Deciders: repository owner

## Context

Step 3 needed 10 independent review rounds and 4 security-audit runs. Rounds 1–6 and the first
two audit runs found real security defects. Rounds 7–9 mostly refined one feature (the
per-session re-entry budget, ADR-0012) in rare failure paths that affect the owner's
convenience rather than security. Each fix re-opened the review, and each redesign re-opened
the audit, so the step took far more time and tokens than the risk justified.

## Decision

1. **At most 3 independent review rounds per step.** A round is re-run only for an open
   Critical or High finding. Medium and Low findings are fixed and tested in the step, or
   carried forward to a named later step, without another round. If round 3 still reports a
   Critical or High finding, the work stops and the owner decides.
2. **One security audit per security-relevant step,** on the code the first review round
   saw. It is re-run only scoped to the fix of a confirmed Critical or High finding.
3. **Smaller steps.** A step with more than about five sections is split into sub-steps with
   their own gates.
4. **Tests target real risk.** The C1–C12 checklist still applies, but no extra scenarios are
   written for failure paths that can't change access, lose data or leak data, unless a
   reviewer finds a real defect there.

The quality bar is unchanged: every touched scorecard area ≥ 9 (or carried forward to a named
step), no open Critical or High finding at merge.

## Consequences

- A step costs roughly a third of what step 3 did.
- Some Medium and Low findings are fixed without a reviewer confirming the fix; the next
  step's review sees that code again, and the release review (step 10) covers everything.
- Step 3 is the first step closed under this rule: its round 10 is the last round.
