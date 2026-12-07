"""Lock tests for scripts/pr_review_gate.py and the security surface map.

covers: CON-011, CON-012, CON-031, CON-041, SEC-120, SEC-121
"""

from __future__ import annotations

from pathlib import Path

import pr_review_gate as gate
import security_surface as ss

FULL = """## Why
Because.

## Test
pytest 10/10

## Code review
/code-review high: 2 findings, both fixed
"""


def test_minimal_body_passes_for_docs_change() -> None:
    assert gate.gate_errors(FULL, ["docs/specs/03-rag-hatti.md"], []) == []


def test_missing_sections_fail() -> None:
    errors = gate.gate_errors("## Why\nx\n", ["README.md"], [])
    assert any("Test" in e for e in errors)
    assert any("Code review" in e for e in errors)


def test_code_review_needs_level_and_count() -> None:
    body = FULL.replace("/code-review high: 2 findings, both fixed", "looked fine")
    assert any("level" in e for e in gate.gate_errors(body, ["README.md"], []))


def test_input_code_needs_existing_property_test(tmp_path: Path) -> None:
    changed = ["backend/app/routers/chat.py"]
    errors = gate.gate_errors(FULL + "\nSecurity: access — checked\n", changed, [], repo_root=tmp_path)
    assert any("Property test" in e for e in errors)
    test_file = tmp_path / "backend/tests/test_property_api.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("", encoding="utf-8")
    body = FULL + "\n## Property test\nbackend/tests/test_property_api.py\n\nSecurity: access — checked\n"
    assert gate.gate_errors(body, changed, [], repo_root=tmp_path) == []


def test_new_input_file_needs_property_test_change(tmp_path: Path) -> None:
    (tmp_path / "backend/tests").mkdir(parents=True)
    (tmp_path / "backend/tests/test_property_api.py").write_text("", encoding="utf-8")
    body = FULL + "\n## Property test\nbackend/tests/test_property_api.py\n\nSecurity: access — ok\n"
    added = ["backend/app/routers/feedback.py"]
    errors = gate.gate_errors(body, added, added, repo_root=tmp_path)
    assert any("need a property test change" in e for e in errors)
    changed = added + ["backend/tests/test_property_api.py"]
    assert gate.gate_errors(body, changed, added, repo_root=tmp_path) == []


def test_security_lines_required_per_class() -> None:
    errors = gate.gate_errors(FULL, ["docker-compose.yml"], [])
    assert any("`infra`" in e for e in errors)
    assert gate.gate_errors(FULL + "\nSecurity: infra — ports bound to 127.0.0.1\n", ["docker-compose.yml"], []) == []


def test_rag_change_needs_live_test_section() -> None:
    changed = ["backend/app/prompts/answer.v2.md"]
    sec = "\nSecurity: injection — ok\nSecurity: llm-output — ok\n"
    errors = gate.gate_errors(FULL + sec, changed, [])
    assert any("Live test" in e for e in errors)
    assert gate.gate_errors(FULL + sec + "\n## Live test\natlandı (kullanıcı kararı)\n", changed, []) == []
    assert gate.gate_errors(FULL + sec + "\n## Live test\nfaithfulness 96.1%, ASR 0.7%\n", changed, []) == []


def test_security_surface_map() -> None:
    assert ss.classes_for("backend/app/services/guard/output.py") == ["injection", "llm-output", "privacy"]
    assert ss.classes_for("docs/specs/04-guvenlik.md") == []
    assert "infra" in ss.classes_for("backend/requirements.txt")
    assert "infra" in ss.classes_for("parser/Dockerfile")
