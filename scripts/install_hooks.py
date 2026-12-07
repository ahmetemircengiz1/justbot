#!/usr/bin/env python3
"""Install the pre-commit and pre-push hooks and make them path-independent.

pre-commit writes the absolute interpreter path into the hook files. When the
repo path contains non-ASCII characters (e.g. a Turkish dotted capital I on
Windows) that path is written in the wrong encoding and the hook cannot find
Python. This script rewrites INSTALL_PYTHON so the hook resolves the
interpreter at run time:

- interpreter inside the main checkout (e.g. `.venv`) -> path relative to the
  main checkout, found via `git rev-parse --git-common-dir`, so linked
  worktrees (which share the hooks directory) use the same interpreter;
- interpreter outside the repo -> the absolute path is kept.

Usage: <python with pre-commit installed> scripts/install_hooks.py
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK_TYPES = ("pre-commit", "pre-push")
INSTALL_LINE = re.compile(rb"^INSTALL_PYTHON=[^\r\n]*", re.M)
MAIN_CHECKOUT_EXPR = '$(cd "$(git rev-parse --git-common-dir)/.." && pwd)'


class HookTemplateChanged(RuntimeError):
    """The hook file has no INSTALL_PYTHON line to rewrite."""


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def main_checkout() -> Path:
    common = Path(git("rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = ROOT / common
    return common.resolve().parent


def interpreter_expression(python: Path, checkout: Path) -> str:
    """Shell expression for INSTALL_PYTHON."""
    try:
        rel = python.resolve().relative_to(checkout.resolve())
    except ValueError:
        return "'" + str(python).replace("'", "'\\''") + "'"
    return f'"{MAIN_CHECKOUT_EXPR}/{rel.as_posix()}"'


def patch_hook(content: bytes, python_expr: str) -> bytes:
    """Replace the first INSTALL_PYTHON assignment; idempotent; raises if there is none."""
    line = f"INSTALL_PYTHON={python_expr}".encode()
    patched, count = INSTALL_LINE.subn(lambda _: line, content, count=1)
    if count == 0:
        raise HookTemplateChanged("INSTALL_PYTHON line not found; the pre-commit hook template changed")
    return patched


def main() -> int:
    subprocess.run(
        [sys.executable, "-m", "pre_commit", "install", *(a for h in HOOK_TYPES for a in ("--hook-type", h))],
        cwd=ROOT,
        check=True,
    )
    hooks_dir = Path(git("rev-parse", "--git-path", "hooks"))
    if not hooks_dir.is_absolute():
        hooks_dir = ROOT / hooks_dir
    expr = interpreter_expression(Path(sys.executable), main_checkout())
    for hook in HOOK_TYPES:
        path = hooks_dir / hook
        try:
            path.write_bytes(patch_hook(path.read_bytes(), expr))
        except HookTemplateChanged as exc:
            print(f"install_hooks: {hook}: {exc}", file=sys.stderr)
            return 1
        print(f"hook patched: {hook} -> INSTALL_PYTHON={expr}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
