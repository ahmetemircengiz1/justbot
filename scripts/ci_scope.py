#!/usr/bin/env python3
"""Which CI jobs a change needs (free Actions minutes are limited on a private repository).

Prints `job=true|false` lines for $GITHUB_OUTPUT. The rule gate and the secret scan are not
listed: they always run. Every doubt runs more, never less:

- a path no rule knows runs every job, and so does a change to CI itself;
- a diff that cannot be read runs every job;
- `main` skips the jobs only when the pull request's green run is proven to have tested this
  exact tree (`already_tested`).

The scope is always the diff against main, also for a pull request stacked on another branch:
its base can be changed to main later without a new run.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

JOBS = ("backend", "eval", "widget", "panel", "parser", "reranker", "image")
ALL = frozenset(JOBS)
NONE: frozenset[str] = frozenset()

# First match wins; a prefix ends with "/", anything else is an exact path. A job is listed for
# every area its tests or build read (`test_ci_scope.py` checks the backend's reads).
RULES: tuple[tuple[str, frozenset[str]], ...] = (
    (".github/pull_request_template.md", NONE),
    # Documents and Claude's own files: no job reads them, the rule gate checks them.
    ("docs/", NONE),
    (".claude/", NONE),
    ("CHANGES.md", NONE),
    ("README.md", NONE),
    ("CLAUDE.md", NONE),
    ("AGENTS.md", NONE),
    # The rule scripts and their tests run in the job that always runs.
    ("scripts/tests/", NONE),
    ("scripts/check_rules.py", NONE),
    ("scripts/claude_check_hook.py", NONE),
    ("scripts/install_hooks.py", NONE),
    ("scripts/pr_review_gate.py", NONE),
    ("scripts/security_surface.py", NONE),
    ("scripts/verify_local.py", NONE),
    # The committed bundles: rebuilt and compared by the frontend jobs, served by the backend.
    ("backend/app/static/panel/", frozenset({"backend", "panel"})),
    ("backend/app/static/chat/", frozenset({"backend", "widget"})),
    ("backend/app/static/loader/", frozenset({"backend", "widget"})),
    ("backend/tests/", frozenset({"backend", "eval"})),
    ("backend/", frozenset({"backend", "eval", "image"})),
    ("eval/", frozenset({"backend", "eval"})),
    ("widget/", frozenset({"backend", "widget"})),
    ("panel/", frozenset({"panel"})),
    ("parser/", frozenset({"backend", "parser", "image"})),
    ("reranker/", frozenset({"backend", "reranker"})),
    ("docker-compose.yml", frozenset({"backend", "image"})),
    ("docker-compose.dev.yml", frozenset({"backend", "image"})),
    (".env.example", frozenset({"backend", "image"})),
)


def jobs_for(path: str) -> frozenset[str]:
    for rule, jobs in RULES:
        if path == rule or (rule.endswith("/") and path.startswith(rule)):
            return jobs
    return ALL


def scope(files: Iterable[str]) -> frozenset[str]:
    return frozenset().union(*(jobs_for(f) for f in files))


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout.strip()


def changed_files(base: str, head: str) -> list[str]:
    # --no-renames: a moved file counts at its old path too.
    return [f for f in git("diff", "--name-only", "--no-renames", "-z", base, head).split("\0") if f]


def merged_head(commit: str) -> str | None:
    """The pull request head with exactly the tree of this merge commit, if any.

    That needs a head that already held main's tip. A run of it against main then tested this tree:
    GitHub tests the merge of the head with main, which is the head's own tree (`green` checks that
    the run was against main)."""
    parents = git("rev-list", "--parents", "-n", "1", commit).split()[1:]
    if len(parents) != 2:
        return None
    main_before, head = parents
    if git("merge-base", main_before, head) != main_before:
        return None
    return head if git("rev-parse", f"{commit}^{{tree}}") == git("rev-parse", f"{head}^{{tree}}") else None


def green(runs: object, head: str) -> bool:
    """Whether the newest pull request run of `head` passed and was against main.

    An older green run is not enough, nor is a run against another base (a stacked pull request):
    it tested the merge with that branch. `run-name` in ci.yml keeps the base the run had; the
    API's own base field follows a later change of it. A branch name holds no space."""
    found = runs.get("workflow_runs") if isinstance(runs, dict) else None
    if not isinstance(found, list):
        return False
    own = [r for r in found if isinstance(r, dict) and r.get("head_sha") == head and r.get("event") == "pull_request"]
    if not own or not all(isinstance(r.get("run_number"), int) for r in own):
        return False
    newest = max(own, key=lambda r: r["run_number"])
    return (
        newest.get("status") == "completed"
        and newest.get("conclusion") == "success"
        and str(newest.get("display_title")).startswith("CI (main) ")
    )


def already_tested(commit: str, repository: str) -> bool:
    head = merged_head(commit)
    if head is None or not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        return False
    query = f"repos/{repository}/actions/workflows/ci.yml/runs?head_sha={head}&event=pull_request&per_page=100"
    res = subprocess.run(["gh", "api", query], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60)
    return res.returncode == 0 and green(json.loads(res.stdout), head)


def decide(event: str, repository: str, before: str = "") -> tuple[frozenset[str], str]:
    """`before` is main's tip before the push (a push can bring several commits)."""
    try:
        if event == "pull_request":
            if git("merge-base", "origin/main", "HEAD^2") == git("rev-parse", "HEAD^2"):
                return ALL, "main already holds this head: no change is left to measure"
            return scope(changed_files(git("merge-base", "origin/main", "HEAD^2"), "HEAD")), "the change against main"
        if event == "push":
            if not re.fullmatch(r"[0-9a-f]{40}", before) or git("merge-base", before, "HEAD") != before:
                return ALL, "main's tip before the push is unknown"
            if git("rev-parse", "HEAD^1") == before and already_tested("HEAD", repository):
                return NONE, "the pull request's green run tested this exact tree"
            return scope(changed_files(before, "HEAD")), "the pushed change"
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        return ALL, f"the change cannot be read ({type(exc).__name__})"
    return ALL, f"event {event or 'unknown'}"


def main() -> int:
    env = os.environ
    jobs, why = decide(env.get("EVENT_NAME", ""), env.get("GITHUB_REPOSITORY", ""), env.get("BEFORE_SHA", ""))
    lines = [f"{job}={'true' if job in jobs else 'false'}" for job in JOBS]
    print(f"ci scope: {', '.join(sorted(jobs)) or 'no further job'} ({why})")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
