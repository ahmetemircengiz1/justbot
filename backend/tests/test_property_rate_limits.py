# covers: SEC-060, SEC-061
"""Properties of the allowance helpers: no input raises, a bot never exceeds the platform caps,
and the subject key never holds the raw id."""

from __future__ import annotations

from datetime import timedelta

from hypothesis import example, given
from hypothesis import strategies as st

from app.i18n.messages import problem_detail
from app.services.limits.tiers import AllowanceSettings, subject_key

SETTINGS = AllowanceSettings(questions=10, window=timedelta(hours=6), max_questions=50, max_window=timedelta(hours=24))
values = st.none() | st.booleans() | st.integers() | st.floats(allow_nan=True) | st.text(max_size=20)


@example({"question_window_hours": 24_000_000_000})
@given(st.dictionaries(st.sampled_from(["question_allowance", "question_window_hours", "x"]), values))
def test_a_bot_allowance_is_always_within_the_caps(bot: dict) -> None:
    questions, window = SETTINGS.for_bot(bot)
    assert 1 <= questions <= 50 and timedelta(hours=1) <= window <= timedelta(hours=24)


@given(st.text(max_size=200), st.text(max_size=200))
def test_the_subject_key_is_a_fixed_length_digest(widget: str, raw: str) -> None:
    key = subject_key(b"s" * 32, widget, raw)
    assert len(key) == 64 and all(c in "0123456789abcdef" for c in key)


@given(st.text(max_size=40), st.sampled_from(["tr", "en"]), st.dictionaries(st.text(max_size=20), st.text(max_size=40)))
def test_a_problem_detail_never_raises(code: str, lang: str, extensions: dict) -> None:
    detail = problem_detail(code, lang, extensions)
    assert detail is None or isinstance(detail, str)


@given(st.text(max_size=40).filter(lambda v: "{" not in v and "}" not in v))
def test_the_renewal_detail_shows_only_the_value_it_is_given(value: str) -> None:
    detail = problem_detail("usage_limit_reached", "tr", {"resets_local": value})
    assert detail is not None and value in detail


@given(st.ip_addresses() | st.text(max_size=60))
def test_an_address_key_never_raises_and_is_never_empty(value) -> None:
    from app.services.limits.tiers import address_key

    key = address_key(str(value))
    assert key and (key == "unknown" or key == address_key(key.split("/")[0]) or "/64" in key)
