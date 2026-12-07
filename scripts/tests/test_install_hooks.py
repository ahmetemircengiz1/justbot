"""covers: CON-001 (hooks must run regardless of the repo path)"""

from __future__ import annotations

import install_hooks as ih

TEMPLATE = (
    b"#!/usr/bin/env bash\n"
    b"INSTALL_PYTHON='C:\\Users\\x\\Desktop\\TASARIMPROJES\xc4\xb0\\justbot\\.venv\\Scripts\\python.exe'\n"
    b"ARGS=(hook-impl)\n"
)


def test_absolute_path_is_replaced_with_repo_relative_one() -> None:
    out = ih.patch_hook(TEMPLATE, ".venv/Scripts/python.exe")
    assert b'INSTALL_PYTHON="$(git rev-parse --show-toplevel)/.venv/Scripts/python.exe"' in out
    assert b"TASARIMPROJES" not in out
    assert out.endswith(b"ARGS=(hook-impl)\n")


def test_patch_is_idempotent() -> None:
    once = ih.patch_hook(TEMPLATE, ".venv/bin/python")
    assert ih.patch_hook(once, ".venv/bin/python") == once
