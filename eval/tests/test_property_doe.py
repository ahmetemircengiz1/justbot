"""Properties of the DOE analysis over random responses (EVL-062)."""

# covers: EVL-060, EVL-062

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from eval import doe

RUNS = doe.fraction()
response = st.floats(min_value=-1e3, max_value=1e3)


@given(st.integers(min_value=1, max_value=3).flatmap(lambda r: st.lists(st.lists(response, min_size=r, max_size=r), min_size=16, max_size=16)))
def test_sums_of_squares_add_up_and_main_effects_are_mean_differences(observations) -> None:
    found = doe.analyse(RUNS, observations)
    assert found.model_ss + found.residual_ss == pytest.approx(found.total_ss, rel=1e-9, abs=1e-6)
    assert found.model_ss >= 0 and found.residual_ss >= 0
    for effect in found.effects:
        if len(effect.label) == 1:
            low, high = found.main_means[effect.label]
            assert effect.estimate == pytest.approx(high - low, rel=1e-9, abs=1e-6)
    for e in found.effects:
        assert e.p is None or 0 <= e.p <= 1


@given(st.lists(st.lists(response, min_size=1, max_size=1), min_size=0, max_size=20))
def test_a_wrong_number_of_runs_is_a_design_error(observations) -> None:
    if len(observations) == 16:
        doe.analyse(RUNS, observations)
        return
    with pytest.raises(doe.DesignError):
        doe.analyse(RUNS, observations)


@given(st.lists(st.lists(response, min_size=1, max_size=1), min_size=16, max_size=16))
def test_every_plot_draws_from_any_responses(observations) -> None:
    found = doe.analyse(RUNS, observations)
    for svg in (doe.pareto_svg(found), doe.half_normal_svg(found), doe.main_effects_svg(found), doe.interaction_svg(found)):
        assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>") and "nan" not in svg.lower()
