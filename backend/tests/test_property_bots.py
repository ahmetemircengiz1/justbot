# covers: SEC-002, CON-031
"""Property tests for bot field helpers: text cleaning and slugs."""

from __future__ import annotations

import unicodedata

from hypothesis import example, given
from hypothesis import strategies as st

from app.errors import ProblemError
from app.services.rag.rerank import MAX_TOP_K, MIN_TOP_K
from app.services.content.bots import BotSettings, _INVISIBLE, SLUG, check_slug, clean_text, slug_from

TEXT = st.text(max_size=300)


@given(TEXT)
@example("Öğrenci İşleri Asistanı")
@example("IŞIK Üniversitesi")
@example("\u202eevil")
def test_slug_from_gives_a_valid_slug_or_nothing(name: str) -> None:
    slug = slug_from(name)
    assert slug == "" or SLUG.fullmatch(slug)


def test_slug_from_is_turkish_aware() -> None:
    assert slug_from("Öğrenci İşleri Asistanı") == "ogrenci-isleri-asistani"
    assert slug_from("IŞIK ÇAĞ") == "isik-cag"


@given(TEXT, st.booleans())
@example("ad\u200b", False)
@example("satır\nsonu", True)
@example("satır\nsonu", False)
def test_clean_text_refuses_or_returns_a_clean_idempotent_value(value: str, multiline: bool) -> None:
    try:
        cleaned = clean_text(value, max_length=120, multiline=multiline)
    except ProblemError as error:
        assert (error.status, error.code) == (400, "invalid_request")
        return
    assert cleaned == unicodedata.normalize("NFC", cleaned) == cleaned.strip()
    assert len(cleaned) <= 120
    assert not any(c in _INVISIBLE for c in cleaned)
    assert all(unicodedata.category(c)[0] != "C" or (multiline and c == "\n") for c in cleaned)
    assert clean_text(cleaned, max_length=120, multiline=multiline) == cleaned


@given(TEXT)
def test_check_slug_accepts_exactly_the_slug_pattern(value: str) -> None:
    try:
        assert check_slug(value) == value
        assert SLUG.fullmatch(value)
    except ProblemError:
        assert not SLUG.fullmatch(value)


JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=5), inner, max_size=3),
    max_leaves=8,
)


@given(st.dictionaries(st.sampled_from(["announcement_ttl_days", "contact_info", "top_k", "other"]), JSON_VALUES))
def test_settings_read_any_stored_row_and_round_trip(raw: dict) -> None:
    # covers: ARC-042
    settings = BotSettings.from_json(raw)
    assert settings.top_k is None or (MIN_TOP_K <= settings.top_k <= MAX_TOP_K and type(settings.top_k) is int)
    assert 1 <= settings.announcement_ttl_days <= 3650
    assert BotSettings.from_json(settings.to_json()) == settings
    assert ("top_k" in settings.to_json()) == (settings.top_k is not None)
