"""covers: CON-001 (hooks must run regardless of the repo path or worktree)"""

from __future__ import annotations

from pathlib import Path

import pytest

import install_hooks as ih

TEMPLATE = (
    b"#!/usr/bin/env bash\n"
    b"INSTALL_PYTHON='C:\\Users\\x\\Desktop\\TASARIMPROJES\xc4\xb0\\justbot\\.venv\\Scripts\\python.exe'\n"
    b"ARGS=(hook-impl)\n"
)


def test_absolute_path_is_replaced() -> None:
    out = ih.patch_hook(TEMPLATE, '"$X/.venv/Scripts/python.exe"')
    assert b'INSTALL_PYTHON="$X/.venv/Scripts/python.exe"\n' in out
    assert b"TASARIMPROJES" not in out
    assert out.endswith(b"ARGS=(hook-impl)\n")


def test_patch_is_idempotent() -> None:
    once = ih.patch_hook(TEMPLATE, '"$X/py"')
    assert ih.patch_hook(once, '"$X/py"') == once


def test_crlf_line_ending_is_preserved() -> None:
    crlf = TEMPLATE.replace(b"\n", b"\r\n")
    out = ih.patch_hook(crlf, '"$X/py"')
    assert b'INSTALL_PYTHON="$X/py"\r\n' in out
    assert out.count(b"\r\n") == crlf.count(b"\r\n")


def test_missing_install_line_fails_loudly() -> None:
    with pytest.raises(ih.HookTemplateChanged):
        ih.patch_hook(b"#!/bin/sh\nINSTALL_PY = 'x'\n", '"$X/py"')


def test_interpreter_inside_checkout_resolves_via_common_git_dir(tmp_path: Path) -> None:
    python = tmp_path / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    expr = ih.interpreter_expression(python, tmp_path)
    assert expr == f'"{ih.MAIN_CHECKOUT_EXPR}/.venv/Scripts/python.exe"'


def test_interpreter_outside_checkout_keeps_absolute_path(tmp_path: Path) -> None:
    outside = tmp_path / "system" / "python.exe"
    expr = ih.interpreter_expression(outside, tmp_path / "repo")
    assert expr.startswith("'") and expr.endswith("python.exe'")
