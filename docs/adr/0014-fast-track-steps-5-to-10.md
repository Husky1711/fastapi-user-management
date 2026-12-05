# 14. Fast track for steps 5–10

- Status: accepted
- Date: 2026-12-05
- Deciders: repository owner

## Context

Even with ADR-0013, a step took many hours and much of the owner's usage budget, mostly in
verification layers (per-section scenario tables, per-step review rounds and audits, long
reports, waiting for CI on every small fix) rather than in building and testing.

## Decision

Steps 5–10 follow `docs/FAST-TRACK.md`: one branch and PR per step, merged when local checks
and CI are green; tests written with the code (success, 401, 403/404, 422 and attack cases;
a tenant-isolation suite); one short report per step; a single independent review and a
single security audit over steps 5–9 together at the end. Some roadmap items move to v1.1
(listed in `docs/FAST-TRACK.md`). Step 4 finishes under ADR-0013 first.

## Consequences

- About one working day for steps 5–10 instead of several.
- Defects are found later and in a larger batch; the final review and audit must be done
  carefully, and Critical/High findings still block the release.
- The security rules, layer rules and owner-only actions in `CLAUDE.md` are unchanged.
