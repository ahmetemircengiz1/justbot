# covers: ARC-030, API-006, SEC-031
"""Property tests for audit log input and output: filters and cursors are refused before any I/O,
nothing unsafe leaves through metadata or CSV cells, and a damaged anchor file is always an error."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from app.errors import ProblemError
from app.routers.panel_audit import FORMULA_LEAD, _cell
from app.security.cursor import CursorCodec
from app.services.audit.log import AuditFilter, AuditLogService
from app.services.audit.safety import REDACTED, check_metadata, safe_metadata, safe_value
from app.services.audit.verify import AnchorFileError, read_anchors
from app.services.identity.members import TenantPrincipal

CTX = TenantPrincipal(None, uuid.UUID(int=1), "usr_x", uuid.UUID(int=2), "inst_x", "owner")  # type: ignore[arg-type]
JSONISH = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=80),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=8), inner, max_size=3),
    max_leaves=8,
)


class NoDatabase:
    def __getattr__(self, name):
        raise AssertionError("no database for refused input")


def service() -> AuditLogService:
    return AuditLogService(NoDatabase(), CursorCodec(bytes(32)), lambda: datetime(2026, 12, 8, tzinfo=UTC))  # type: ignore[arg-type]


@given(st.dictionaries(st.text(max_size=70), JSONISH, max_size=6))
@example({"email": "ali@example.edu.tr", "role": "owner"})
def test_safe_metadata_lets_out_only_safe_values_and_is_idempotent(raw: dict) -> None:
    out = safe_metadata(raw)
    assert all(v == REDACTED or safe_value(v) for v in out.values())
    assert all("@" not in str(v) and " " not in str(v) for v in out.values() if v != REDACTED)
    assert safe_metadata(out) == out
    check_metadata({k: v for k, v in out.items() if not k.startswith(REDACTED) and v != REDACTED})
    # Every input key survives as a key of its own (hidden ones numbered, never merged).
    assert len(out) == len(raw)


@given(st.dictionaries(st.text(max_size=70), JSONISH, max_size=6))
def test_check_metadata_accepts_exactly_what_safe_metadata_keeps(raw: dict) -> None:
    unchanged = safe_metadata(raw) == raw and REDACTED not in raw.values()
    if unchanged:
        check_metadata(raw)
    else:
        with pytest.raises(ValueError):
            check_metadata(raw)


@given(st.text(max_size=80) | st.integers() | st.none())
@example("=HYPERLINK(\"x\")")
@example("\t=1")
def test_csv_cells_never_start_a_formula(value) -> None:
    cell = _cell(value)
    assert not cell.startswith(FORMULA_LEAD)
    if isinstance(value, str) and value.startswith(FORMULA_LEAD):
        assert cell == "'" + value


@given(action=st.none() | st.text(max_size=70), actor=st.none() | st.text(max_size=70))
@example(action="member.%", actor=None)
@example(action=None, actor="system")
def test_malformed_filters_are_refused_without_io(action, actor) -> None:
    candidate = AuditFilter(action=action, actor=actor)
    try:
        candidate.checked()
    except ProblemError as refused:
        assert refused.status == 400
        with pytest.raises(ProblemError):
            asyncio.run(service().list(CTX, candidate, limit=10, cursor=None))


@given(st.text(max_size=128))
@example("")
def test_forged_cursors_are_400_without_io(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        asyncio.run(service().list(CTX, AuditFilter(), limit=10, cursor=raw))
    assert caught.value.status == 400


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(st.text(max_size=120), min_size=1, max_size=5))
def test_damaged_anchor_files_are_an_error_never_a_silent_skip(tmp_path: Path, lines: list[str]) -> None:
    path = tmp_path / "anchors.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    try:
        anchors = read_anchors(path)
    except AnchorFileError:
        return
    # Accepted only when every non-blank line is a full, well-formed anchor.
    for line in filter(str.strip, lines):
        item = json.loads(line)
        uuid.UUID(item["institution_id"])
        int(item["chain_index"])
        bytes.fromhex(item["row_hash"])
    assert isinstance(anchors, dict)
