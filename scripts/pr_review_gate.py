#!/usr/bin/env python3
"""PR review gate (Spec 00 CON-011, CON-012, CON-031, CON-041; Spec 04 SEC-121).

Checks a pull request body against the files the PR changes:
  - `## Why`, `## Test`, `## Code review` are always required and non-empty;
    `## Code review` must name a level and a finding count.
  - Input-handling code touched  -> `## Property test` naming an existing property test file;
    a NEW input-handling file      -> the PR must also add or change a property test file.
  - Security surface touched     -> one `Security: <class>` line per class.
  - RAG behaviour touched        -> `## Live test` with metrics or the skipped marker (LIVE_SKIPPED).

CI runs this from a copy of the BASE branch so a PR cannot loosen its own gate.

Usage:
    python scripts/pr_review_gate.py --body-file BODY.md --base BASE_SHA [--head HEAD_SHA]
    (the body can also come from the PR_BODY environment variable)
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import security_surface  # noqa: E402

# The repo under review is the working directory: CI runs a copy of this file from /tmp.
ROOT = Path.cwd()

INPUT_HANDLING = (
    "backend/app/routers/*",
    "backend/app/schemas/*",
    "backend/app/services/ingestion/*",
    "backend/app/services/crawl/*",
    "backend/app/services/guard/*",
    "backend/app/services/auth/*",
    "backend/app/services/keys/*",
    "backend/app/services/rag/normalize*",
    "backend/app/services/rag/citations*",
    "parser/app/*",
    "panel/src/lib/*",
    "widget/src/lib/*",
    "scripts/check_rules.py",
)
PROPERTY_TEST = (
    "*/tests/test_property_*.py",
    "*.property.test.ts",
)
RAG_BEHAVIOUR = (
    "backend/app/prompts/*",
    "backend/app/services/rag/*",
    "backend/app/services/guard/*",
    "backend/app/providers/*",
    "backend/app/config.py",
    "eval/lp/routing_policy*",
)
REVIEW_LINE = re.compile(r"(low|medium|high|xhigh|max|ultra)\b.*?\b(\d+|no|zero|sıfır)\s+(findings?|bulgu)", re.I | re.S)
LIVE_SKIPPED = re.compile(r"atlandı|skipped", re.I)


def _matches(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def section(body: str, title: str) -> str | None:
    """Text of a `## title` section without HTML comments, or None when absent."""
    m = re.search(rf"^##\s+{re.escape(title)}\s*$(.*?)(?=^##\s|\Z)", body, re.M | re.S)
    if not m:
        return None
    return re.sub(r"<!--.*?-->", "", m.group(1), flags=re.S).strip()


def changed(base: str, head: str, diff_filter: str) -> list[str]:
    res = subprocess.run(
        ["git", "diff", "--name-only", f"--diff-filter={diff_filter}", f"{base}...{head}"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return [line for line in res.stdout.splitlines() if line]


def gate_errors(body: str, changed_files: list[str], added_files: list[str], repo_root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for title in ("Why", "Test", "Code review"):
        text = section(body, title)
        if not text:
            errors.append(f"`## {title}` section is missing or empty")
    review = section(body, "Code review")
    if review and not REVIEW_LINE.search(review):
        errors.append("`## Code review` must state the review level and finding count (e.g. `high: 2 findings, both fixed`)")

    touched_input = [f for f in changed_files if _matches(f, INPUT_HANDLING)]
    if touched_input:
        prop = section(body, "Property test") or ""
        named = re.findall(r"[\w./-]*(?:test_property_[\w-]+\.py|\.property\.test\.ts)", prop)
        if not named:
            errors.append("input-handling code changed: `## Property test` must name the covering property test file")
        elif not any((repo_root / n).exists() for n in named):
            errors.append(f"`## Property test` names {named} but none of them exists")
        new_input = [f for f in added_files if _matches(f, INPUT_HANDLING)]
        if new_input and not any(_matches(f, PROPERTY_TEST) for f in changed_files):
            errors.append(f"new input-handling file(s) {new_input} need a property test change in the same PR")

    classes = security_surface.classes_for_paths(changed_files)
    for cls in classes:
        if not re.search(rf"^\s*[-*]?\s*Security:\s*{re.escape(cls)}\b", body, re.M | re.I):
            errors.append(f"security class `{cls}` touched: add a `Security: {cls} — <checked/finding>` line")

    if any(_matches(f, RAG_BEHAVIOUR) for f in changed_files):
        live = section(body, "Live test")
        if not live:
            errors.append("RAG behaviour changed: `## Live test` needs the live run result or `atlandı (kullanıcı kararı)` (CON-041)")
        elif not (LIVE_SKIPPED.search(live) or re.search(r"\d", live)):
            errors.append("`## Live test` must report metrics or say `atlandı (kullanıcı kararı)`")
    return errors


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--body-file")
    ap.add_argument("--base", required=True)
    ap.add_argument("--head", default="HEAD")
    args = ap.parse_args(argv)
    body = Path(args.body_file).read_text(encoding="utf-8") if args.body_file else os.environ.get("PR_BODY", "")
    errors = gate_errors(body, changed(args.base, args.head, "ACMRD"), changed(args.base, args.head, "A"))
    for e in errors:
        print(f"PR review gate: {e}", file=sys.stderr)
    if errors:
        print("\nSee .github/pull_request_template.md and skill pr-flow.", file=sys.stderr)
        return 1
    print("PR review gate: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
