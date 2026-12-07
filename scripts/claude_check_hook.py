#!/usr/bin/env python3
"""Claude Code PostToolUse hook: run the rule gate on a file right after Edit/Write.

A violation exits 2 and writes to stderr, which Claude Code treats as blocking
feedback. A clean file on a security surface adds a one-time (per class, per
session) hint to load the matching security-check checklist.

Input arrives as JSON on stdin: {"session_id": "...", "tool_input": {"file_path": "..."}}.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_rules  # noqa: E402
import security_surface  # noqa: E402


def _state_file(session_id: str) -> Path | None:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:80]
    if not safe:
        return None
    return Path(tempfile.gettempdir()) / "justbot-security-hints" / safe


def security_hint(path: Path, session_id: str) -> str:
    classes = security_surface.classes_for(str(path))
    if not classes:
        return ""
    state = _state_file(session_id)
    seen: set[str] = set()
    if state is not None:
        try:
            seen = set(state.read_text(encoding="utf-8").split())
        except OSError:
            seen = set()
    new = [c for c in classes if c not in seen]
    if not new:
        return ""
    if state is not None:
        try:
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(" ".join(sorted(seen | set(new))), encoding="utf-8")
        except OSError:
            pass
    lists = ", ".join(security_surface.reference(c) for c in new)
    return (
        f"Security surface touched ({', '.join(new)}) in {check_rules.rel_path(path)}. "
        f"Load skill security-check and apply {lists} to this change before calling it done; "
        "report the result in the PR's `Security:` lines."
    )


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    tool_input = payload.get("tool_input") or {}
    fp = tool_input.get("file_path") or tool_input.get("path") or ""
    if not fp:
        return 0
    path = Path(fp)
    if not path.is_absolute():
        path = (check_rules.ROOT / fp).resolve()
    try:
        path.resolve().relative_to(check_rules.ROOT)
    except ValueError:
        return 0  # outside the repo
    violations = check_rules.check_file(path)
    if violations:
        for v in violations:
            print(v, file=sys.stderr)
        print("Fix these before continuing (rule gate, CON-001).", file=sys.stderr)
        return 2
    hint = security_hint(path, str(payload.get("session_id", "")))
    if hint:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": hint}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
