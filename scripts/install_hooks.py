#!/usr/bin/env python3
"""Install the pre-commit and pre-push hooks and make them path-independent.

pre-commit writes the absolute interpreter path into `.git/hooks/*`. When the
repo path contains non-ASCII characters (e.g. a Turkish dotted capital I on Windows) that
path is written in the wrong encoding and the hook cannot find Python. This
script rewrites INSTALL_PYTHON to resolve the repo virtualenv at run time.

Usage: python scripts/install_hooks.py   (run with the repo .venv interpreter)
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK_TYPES = ("pre-commit", "pre-push")
INSTALL_LINE = re.compile(rb"^INSTALL_PYTHON=.*$", re.M)


def venv_python_relative() -> str:
    return ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"


def patch_hook(content: bytes, relative_python: str) -> bytes:
    """Replace the absolute INSTALL_PYTHON with a repo-relative one; idempotent."""
    line = f'INSTALL_PYTHON="$(git rev-parse --show-toplevel)/{relative_python}"'.encode()
    return INSTALL_LINE.sub(lambda _: line, content, count=1)


def main() -> int:
    subprocess.run(
        [sys.executable, "-m", "pre_commit", "install", *(a for h in HOOK_TYPES for a in ("--hook-type", h))],
        cwd=ROOT,
        check=True,
    )
    hooks_dir = ROOT / ".git" / "hooks"
    for hook in HOOK_TYPES:
        path = hooks_dir / hook
        path.write_bytes(patch_hook(path.read_bytes(), venv_python_relative()))
        print(f"hook patched: {hook}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
