---
name: security-check
description: Diff-scoped security review by class. Use when a change touches auth, endpoints, uploads/parsers, outbound requests, queries/filters, prompts/guards, LLM output rendering, rate limits, personal data, CI/compose/dependencies.
---

# Security check (SEC-120, SEC-121)

1. List touched classes: `python scripts/security_surface.py --diff` (the edit hook also names them).
2. For each class open `references/<class>.md` and apply **only to the diff**:
   - **Invariants** must still hold.
   - **Check the diff** items are each answered (ok / finding).
   - **Known and accepted** items are not re-reported.
3. Fix findings in the same PR, with a test that fails without the fix.
4. PR body: one line per class — `Security: <class> — <what was checked; findings and fixes>`.
5. Anything that weakens a MUST in Spec 04 stops the work: ask the user; it needs a decision record.
