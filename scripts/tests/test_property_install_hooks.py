"""Property tests for install_hooks.patch_hook (CON-031): it rewrites arbitrary hook bytes."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

import install_hooks as ih

EXPR = '"$X/.venv/bin/python"'
lines = st.lists(st.binary(max_size=40).map(lambda b: b.replace(b"\n", b"").replace(b"\r", b"")), max_size=8)


@given(before=lines, after=lines, old=st.binary(max_size=40).map(lambda b: b.replace(b"\n", b"").replace(b"\r", b"")), eol=st.sampled_from([b"\n", b"\r\n"]))
def test_only_the_first_install_line_changes_and_patch_is_idempotent(before, after, old, eol) -> None:
    before = [line for line in before if not line.startswith(b"INSTALL_PYTHON=")]
    content = eol.join([*before, b"INSTALL_PYTHON=" + old, *after]) + eol
    out = ih.patch_hook(content, EXPR)
    assert ih.patch_hook(out, EXPR) == out
    out_lines = out.split(eol)
    assert out_lines[len(before)] == b"INSTALL_PYTHON=" + EXPR.encode()
    assert out_lines[: len(before)] == before
    assert out_lines[len(before) + 1 : len(before) + 1 + len(after)] == after


@given(st.binary())
def test_never_raises_anything_but_template_changed(content: bytes) -> None:
    try:
        ih.patch_hook(content, EXPR)
    except ih.HookTemplateChanged:
        assert ih.INSTALL_LINE.search(content) is None
