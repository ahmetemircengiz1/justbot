# covers: ING-025, CON-031
"""Properties: the quality report of any stored version (jsonb written by older code, edited by
hand or malformed) renders without an exception and shows only known warnings and kinds."""

from __future__ import annotations

from datetime import UTC, datetime

from hypothesis import example, given
from hypothesis import strategies as st

from app.i18n.messages import QUALITY_WARNINGS
from app.schemas.documents import quality_out, version_out
from app.services.content.documents import VersionView
from app.services.content.parsed import META_COUNTS

KEYS = [*META_COUNTS, "ocr_ratio", "warnings", "suggest_restructure", "personal_data", "other"]
scalars = st.none() | st.booleans() | st.integers() | st.floats(allow_nan=True) | st.text(max_size=8)
values = st.recursive(
    scalars | st.sampled_from([*QUALITY_WARNINGS, "iban", "tckn"]),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=4), inner, max_size=3),
    max_leaves=10,
)
qualities = st.dictionaries(st.sampled_from(KEYS), values, max_size=len(KEYS))
NOW = datetime(2026, 12, 13, tzinfo=UTC)


@given(qualities, st.sampled_from(["tr", "en"]))
@example({"warnings": None}, "tr")  # found by this test: stored warnings that are not a list
@example({"warnings": [{"x": 1}], "personal_data": "tckn", "pages": True}, "en")
def test_any_quality_report_renders_with_known_codes_only(quality, lang) -> None:
    out = quality_out(quality, lang)
    assert all(w.code in QUALITY_WARNINGS and w.message for w in out.warnings)
    for key in META_COUNTS:
        value = getattr(out, key)
        assert value is None or (isinstance(value, int) and not isinstance(value, bool))
    if out.personal_data is not None:
        assert set(out.personal_data.kinds) <= {"iban", "tckn"}


@given(qualities, st.none() | st.sampled_from(["encrypted_pdf", "injection_flagged", "unknown_code"]))
def test_any_version_renders(quality, code) -> None:
    view = VersionView(1, "failed" if code else "ready", code, 10, None, quality, True, NOW, None)
    out = version_out(view, "tr")
    assert (out.error is None) == (code in (None, "injection_flagged"))
    assert out.error is None or out.error.message
