#!/usr/bin/env python3
"""Claude Code SessionStart hook: report branch and rule-gate state.

Stdout is added to the session context. Never fails the session; a red gate
is reported loudly so work starts by fixing it (CON-003).
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_rules  # noqa: E402


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    branch = check_rules.current_branch() or "(detached/unborn)"
    lines = [f"justbot session start — branch: {branch}"]
    if check_rules.repo_has_commits():
        err = check_rules.branch_name_error(check_rules.current_branch())
        if err:
            lines.append(f"BRANCH: {err}. Create a work branch before committing.")
    violations = check_rules.run(check_rules.iter_repo_files(), check_branch=False)
    if violations:
        lines.append(f"RULE GATE RED: {len(violations)} violation(s). Fix the gate before any other work (CON-003):")
        lines += [f"  {v}" for v in violations[:30]]
        if len(violations) > 30:
            lines.append(f"  … and {len(violations) - 30} more (python scripts/check_rules.py --all)")
    else:
        lines.append("Rule gate: green.")
    lines.append(
        "Reminder: live LLM tests never run automatically. When prompts, retrieval, generation, "
        "guards or model config change, before publishing a bot, and before final experiments, "
        "ask the user: \"Canlı testleri koşmak ister misiniz?\" (CON-041)."
    )
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
