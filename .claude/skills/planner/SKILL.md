---
name: planner
description: Turn a goal or a spec section into an ordered plan of issues and PRs. Use when the user asks what to do next, asks for a plan up to a milestone, or a task is too big for one PR.
---

# Planner

1. **Read** the spec section(s) and list their requirement ids with MUST/SHOULD; check `docs/kararlar/` and existing code (`code-catalog`) so done work is not planned again.
2. **Gaps**: for each id, what exists (file:line or test) and what is missing. A requirement without code or a test is a gap; a decision the user has not made (`OPEN-n`, prices, hosting) is a question, not a task.
3. **Slice**: one issue = one PR-sized deliverable with acceptance criteria that become tests (`issue-protocol`). Security, migrations and API surface first; UI and docs after the behaviour they describe.
4. **Order** by dependency and risk: what unblocks others first, what can fail late (external services, live tests) early enough to see it. Note which issues can run in parallel worktrees.
5. **Present** the plan to the user in their language: issues in order with spec ids, what each delivers, open questions that block which issue, and the stack of PR bases. Open the issues only after the user approves (`gh issue create`, milestone per roadmap stage).
6. **Keep it current**: when a decision changes the plan, update the issues and `docs/yol-haritasi.md` in the same PR as the decision record.

A plan never schedules live LLM tests on its own: they are asked for (`eval-run`).
