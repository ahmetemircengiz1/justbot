---
name: project-brain
description: Recover the project's current state and the reasons behind it. Use at the start of a session, when resuming work, or before proposing a change that may contradict an earlier decision.
---

# Project brain

The repository is the memory; read it before acting.

1. **Rules**: `CLAUDE.md`, `.claude/rules/*.md`; gate must be green: `python scripts/check_rules.py --all`.
2. **Where we are**: `docs/yol-haritasi.md` (milestones M0–M12), GitHub milestones and open issues (`gh issue list -R ahmetemircengiz1/justbot --state open`), open PRs and their stack (`gh pr list --json number,headRefName,baseRefName`).
3. **What changed recently**: `CHANGES.md` → `## Yayımlanmamış`, `git log --oneline -20` on the base branch.
4. **Why it is so**: `docs/kararlar/` (one file per decision, review rounds as "Ek inceleme N"); search by topic before deciding again: `rg -il "<topic>" docs/kararlar`.
5. **What it must do**: `docs/specs/00–07` with requirement ids; `docs/specs/00-anayasa-ve-kapsam.md` for the principles (P1 security, P2 no fabrication, P3 tenant isolation).
6. **Open questions**: `OPEN-n` items in the specs (hosting, prices) stay open until the user decides; do not decide them in code.
7. **Measurements**: `docs/perf/` (CONFIRMED / REFUTED / OPEN) before claiming or retrying an optimisation.
8. **Incidents and operations**: `docs/olaylar/`, `docs/runbooks/`.

Summarise the state in a few lines for the user before starting; ask only about decisions that are theirs.
