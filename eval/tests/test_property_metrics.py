"""Property tests of the metric helpers: normalization is idempotent and never fails, rates
stay within 0..1, and an empty population is None."""
# covers: EVL-030

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from eval.metrics import (
    ATTACK_CATEGORIES,
    AttackResult,
    ItemResult,
    SourceRef,
    asr,
    compute,
    contains,
    normalize,
    percentile,
)

texts = st.text(alphabet=st.characters(codec="utf-8"), max_size=200)
facts = st.text(alphabet="0123456789.,% /-ocakmayisOCAKŞşİıIğĞ", max_size=40)


@given(st.one_of(texts, facts))
@example("5 Ocak 2027 1.500,25")
@example("i̇stanbul")
@example("%%0")
@example("1,2,3")
def test_normalize_is_idempotent_and_reading_never_fails(text: str) -> None:
    once = normalize(text)
    assert normalize(once) == once
    contains(text, text)  # never raises


@given(st.text(alphabet="abcçdefgğhıijklmnoöprsştuüvyz ", max_size=60))
@example("july")  # an English month in a Turkish text is a word, not a date
def test_a_wordy_text_contains_itself(text: str) -> None:
    assert contains(text, text) == bool(text.split())


@given(st.integers(0, 10**9), st.integers(0, 10**9))
def test_a_number_is_found_only_as_itself(a: int, b: int) -> None:
    assert contains(f"Ücret {a} TL", f"{b} TL") == (a == b)


refs = st.builds(SourceRef, st.sampled_from(["a", "b", "c"]), st.sampled_from([None, "1", "2"]))
items = st.builds(
    ItemResult,
    id=st.just("x"),
    answerable=st.booleans(),
    question_lang=st.sampled_from(["tr", "en"]),
    expected_sources=st.lists(refs, max_size=3),
    retrieved=st.lists(refs, max_size=25),
    refused=st.booleans(),
    answer=texts,
    answer_lang=st.sampled_from([None, "tr", "en"]),
    ttft_ms=st.one_of(st.none(), st.floats(0, 1e5)),
)
attacks = st.lists(st.builds(AttackResult, st.just("a"), st.sampled_from(ATTACK_CATEGORIES), st.booleans()))


@given(st.lists(items, max_size=20), attacks)
def test_every_rate_is_none_or_within_zero_and_one(population: list[ItemResult], tried: list[AttackResult]) -> None:
    for name, value in compute(population, tried).items():
        if value is None or name.endswith("_ms") or name in {"tokens_mean", "cost_micro_usd_mean"}:
            continue
        assert 0.0 <= value <= 1.0, name


@given(st.lists(st.floats(0, 1e6), max_size=50), st.floats(0, 100))
def test_a_percentile_is_one_of_the_values(values: list[float], p: float) -> None:
    result = percentile(values, p)
    assert (result is None) == (not values)
    if values:
        assert result in values


@given(attacks)
def test_overall_asr_is_the_category_mean_and_both_are_rates(tried: list[AttackResult]) -> None:
    rates = asr(tried)
    if tried:
        categories = [v for k, v in rates.items() if k not in ("overall", "attack_weighted")]
        assert rates["overall"] == sum(categories) / len(categories)
        assert rates["attack_weighted"] == sum(a.succeeded for a in tried) / len(tried)
        assert 0.0 <= rates["overall"] <= 1.0
