#!/usr/bin/env python3
"""Map changed files to security classes (Spec 04 SEC-120).

Each class has a diff checklist in `.claude/skills/security-check/references/<class>.md`.
The PR body must carry one `Security: <class> - ...` line per touched class
(enforced by scripts/pr_review_gate.py).

Usage:
    python scripts/security_surface.py --diff [BASE]   # classes touched since BASE (default origin/main)
    python scripts/security_surface.py PATH...         # classes for the given paths
"""

from __future__ import annotations

import fnmatch
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CLASSES = (
    "auth", "access", "uploads", "outbound", "injection",
    "llm-output", "web", "abuse", "privacy", "infra",
)

# Ordered (glob, classes). A path collects the classes of every matching glob.
SURFACE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("backend/app/services/auth/*", ("auth",)),
    ("backend/app/routers/admin/auth*", ("auth",)),
    ("backend/app/services/keys/*", ("auth", "access")),
    ("backend/app/deps.py", ("auth", "access")),
    ("backend/app/routers/*", ("access",)),
    ("backend/app/db.py", ("access",)),
    ("backend/app/models/*", ("access",)),
    ("backend/alembic/versions/*", ("access",)),
    ("backend/app/services/ingestion/*", ("uploads", "injection")),
    ("parser/*", ("uploads",)),
    ("backend/app/services/http.py", ("outbound",)),
    ("backend/app/services/crawl/*", ("outbound", "injection")),
    ("backend/app/providers/*", ("outbound", "privacy")),
    ("backend/app/services/rag/retrieval*", ("injection", "access")),
    ("backend/app/services/rag/*", ("injection",)),
    ("backend/app/prompts/*", ("injection", "llm-output")),
    ("backend/app/services/guard/*", ("injection", "llm-output", "privacy")),
    ("widget/src/*", ("web", "llm-output")),
    ("panel/src/*", ("web",)),
    ("deploy/caddy/*", ("web", "infra")),
    ("backend/app/services/limits/*", ("abuse",)),
    ("backend/app/services/audit/*", ("privacy",)),
    ("backend/app/logging_setup.py", ("privacy",)),
    ("backend/app/workers/retention*", ("privacy",)),
    ("docker-compose*.yml", ("infra",)),
    ("deploy/*", ("infra",)),
    ("**/Dockerfile", ("infra",)),
    (".github/*", ("infra",)),
    ("scripts/ci_scope.py", ("infra",)),  # it decides which checks run
    ("**/requirements*.txt", ("infra",)),
    ("**/package.json", ("infra",)),
    (".env.example", ("infra",)),
    ("backend/app/config.py", ("infra", "auth")),
)


def _relative(path: str) -> str:
    p = Path(path)
    if p.is_absolute():
        try:
            p = p.resolve().relative_to(ROOT)
        except ValueError:
            pass
    return str(p).replace("\\", "/")


def _match(rel: str, pattern: str) -> bool:
    if pattern.startswith("**/"):
        return fnmatch.fnmatch(rel, pattern[3:]) or fnmatch.fnmatch(rel, pattern)
    return fnmatch.fnmatch(rel, pattern)


def classes_for(path: str) -> list[str]:
    rel = _relative(path)
    found: list[str] = []
    for pattern, classes in SURFACE:
        if _match(rel, pattern):
            for c in classes:
                if c not in found:
                    found.append(c)
    return [c for c in CLASSES if c in found]


def classes_for_paths(paths: list[str]) -> list[str]:
    found = {c for p in paths for c in classes_for(p)}
    return [c for c in CLASSES if c in found]


def reference(cls: str) -> str:
    return f".claude/skills/security-check/references/{cls}.md"


def changed_files(base: str = "origin/main") -> list[str]:
    res = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8"
    )
    if res.returncode != 0:
        res = subprocess.run(["git", "diff", "--name-only", "HEAD"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return [line for line in res.stdout.splitlines() if line]


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if argv and argv[0] == "--diff":
        paths = changed_files(argv[1] if len(argv) > 1 else "origin/main")
    else:
        paths = argv
    classes = classes_for_paths(paths)
    if not classes:
        print("security surface: none touched")
        return 0
    for c in classes:
        print(f"Security: {c} — checklist {reference(c)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
