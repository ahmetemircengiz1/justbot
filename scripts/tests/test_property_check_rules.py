"""Property tests for the rule gate's input-handling helpers (CON-031).

The gate parses arbitrary repo files and PR bodies; no input may crash it.
"""

from __future__ import annotations

from hypothesis import example, given, settings
from hypothesis import strategies as st

import check_rules as cr
import pr_review_gate as gate
import security_surface as ss

PATHS = st.sampled_from([
    "backend/app/x.py", "widget/src/a.ts", "panel/src/b.tsx", "docker-compose.yml",
    ".github/workflows/ci.yml", "backend/requirements.txt", "panel/package.json",
    "backend/alembic/versions/001_a.py", "backend/app/prompts/a.v1.md",
    "docs/kararlar/2026-01-01-x.md", "scripts/x.sh", "README.md",
])


@settings(deadline=None)
@given(rel=PATHS, text=st.text())
@example(rel="panel/package.json", text="0")
@example(rel="backend/app/x.py", text="\r\x80")
@example(rel="backend/app/x.py", text="\x00")
def test_check_text_never_raises(rel: str, text: str) -> None:
    for v in cr.check_text(rel, text):
        assert v.rule.startswith("R-")


@given(st.text())
def test_branch_name_check_never_raises(name: str) -> None:
    result = cr.branch_name_error(name)
    assert result is None or isinstance(result, str)


@given(st.text(), st.text())
def test_changelog_lock_never_raises_and_identity_is_clean(base: str, head: str) -> None:
    cr.released_section_violations(base, head)
    assert cr.released_section_violations(head, head) == []


@given(st.text())
def test_pr_body_section_parser_never_raises(body: str) -> None:
    gate.gate_errors(body, ["backend/app/routers/chat.py"], [])


@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=80))
def test_security_classes_are_known(path: str) -> None:
    assert set(ss.classes_for(path)) <= set(ss.CLASSES)
