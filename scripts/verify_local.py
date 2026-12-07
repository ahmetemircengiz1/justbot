#!/usr/bin/env python3
"""Pre-push hook: run the test suites of the areas this push touches (CON-033).

Areas are derived from the files changed between the push range (pre-commit sets
PRE_COMMIT_FROM_REF / PRE_COMMIT_TO_REF) or, by default, `origin/main...HEAD`.
`--all` runs every suite that exists. Never skip with --no-verify (CON-002).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _repo_python() -> str:
    """Prefer the repo virtualenv (has pytest/hypothesis) over whatever `python` the hook found."""
    for candidate in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python"):
        if candidate.exists():
            return str(candidate)
    return sys.executable


PY = _repo_python()

# area prefix -> (suite name, command, directory that must exist)
SUITES: dict[str, list[tuple[str, list[str], str]]] = {
    "scripts/": [("rule scripts", [PY, "-m", "pytest", "-q", "scripts/tests"], "scripts/tests")],
    ".github/": [("rule scripts", [PY, "-m", "pytest", "-q", "scripts/tests"], "scripts/tests")],
    ".claude/": [("rule scripts", [PY, "-m", "pytest", "-q", "scripts/tests"], "scripts/tests")],
    "backend/": [("backend", [PY, "-m", "pytest", "-q", "backend/tests"], "backend/tests")],
    "parser/": [("parser", [PY, "-m", "pytest", "-q", "parser/tests"], "parser/tests")],
    "reranker/": [("reranker", [PY, "-m", "pytest", "-q", "reranker/tests"], "reranker/tests")],
    "eval/": [("eval", [PY, "-m", "pytest", "-q", "eval/tests"], "eval/tests")],
    "panel/": [
        ("panel tests", ["npm", "--prefix", "panel", "run", "test", "--", "--run"], "panel/package.json"),
        ("panel build", ["npm", "--prefix", "panel", "run", "build"], "panel/package.json"),
    ],
    "widget/": [
        ("widget tests", ["npm", "--prefix", "widget", "run", "test", "--", "--run"], "widget/package.json"),
        ("widget build", ["npm", "--prefix", "widget", "run", "build"], "widget/package.json"),
    ],
}


def changed_files() -> list[str]:
    frm, to = os.environ.get("PRE_COMMIT_FROM_REF"), os.environ.get("PRE_COMMIT_TO_REF")
    rng = f"{frm}...{to}" if frm and to else "origin/main...HEAD"
    res = subprocess.run(["git", "diff", "--name-only", rng], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if res.returncode != 0:  # no remote yet: everything tracked counts as touched
        res = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return [line for line in res.stdout.splitlines() if line]


def plan(files: list[str], run_all: bool) -> list[tuple[str, list[str]]]:
    chosen: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for prefix, suites in SUITES.items():
        if not run_all and not any(f.startswith(prefix) for f in files):
            continue
        for name, cmd, required in suites:
            if name in seen or not (ROOT / required).exists():
                continue
            seen.add(name)
            chosen.append((name, cmd))
    return chosen


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    run_all = "--all" in argv
    steps = [("rule gate", [PY, "scripts/check_rules.py", "--all"])] + plan(changed_files(), run_all)
    results: list[tuple[str, int]] = []
    for name, cmd in steps:
        if cmd[0] == "npm" and shutil.which("npm") is None:
            print(f"verify_local: npm not found, cannot run {name}", file=sys.stderr)
            results.append((name, 1))
            continue
        print(f"\n=== {name}: {' '.join(cmd)}", flush=True)
        exe = shutil.which(cmd[0]) or cmd[0]
        rc = subprocess.run([exe, *cmd[1:]], cwd=ROOT).returncode
        results.append((name, rc))
    print("\nverify_local summary:")
    for name, rc in results:
        print(f"  {'PASS' if rc == 0 else 'FAIL'}  {name}")
    return 0 if all(rc == 0 for _, rc in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
