"""Any parameters: a DOE run's levels parse or are refused with a RunError, never anything else (#168)."""

# covers: EVL-064

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from eval import levels
from eval.run import RunError

value = st.one_of(st.none(), st.booleans(), st.integers(-3, 3), st.floats(allow_nan=True), st.text(max_size=3))
keys = st.sampled_from(sorted(levels.KEYS) + ["institution_id", "other"])


@given(st.dictionaries(keys, value, max_size=9))
def test_parse_returns_levels_none_or_a_run_error(parameters) -> None:
    try:
        found = levels.parse(parameters)
    except RunError:
        return
    if found is None:
        assert not levels.KEYS & set(parameters)
        return
    for factor in levels.FACTORS:
        assert getattr(found, factor) == parameters[f"doe_{factor}"] and getattr(found, factor) in (-1, 1)
    assert found.top_k in (4, 8) and found.prompt_version in (1, 2)
    assert found.folded_arm <= found.text_arm  # no folded arm without the text arms
