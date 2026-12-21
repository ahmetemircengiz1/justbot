"""Properties of the routing LP over random parameters (EVL-070)."""

# covers: EVL-070, RAG-081, SEC-011

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.services.rag.classify import load_policy
from eval.lp.model import CLASSES, Infeasible, ParamsError, parse, solve, violations
from eval.lp.policy import to_rule, write

SERVED = ("j1", "j2", "j3")
unit = st.floats(min_value=0, max_value=1)


@st.composite
def models(draw):
    def per_class(values):
        return {i: draw(values) for i in CLASSES}

    def matrix(values, pipelines):
        return {
            i: {j: (None if i == "i6" and j != "j5" else draw(st.one_of(st.none(), values) if j != "j5" else values)) for j in pipelines}
            for i in CLASSES
        }

    cost = matrix(st.floats(min_value=0, max_value=0.01), SERVED)
    quality = matrix(unit, (*SERVED, "j5"))
    latency = matrix(st.floats(min_value=0, max_value=6), (*SERVED, "j5"))
    attack = matrix(st.floats(min_value=0, max_value=0.05), (*SERVED, "j5"))
    confidence = {i: draw(st.lists(st.floats(min_value=0.3, max_value=1), min_size=1, max_size=12)) for i in CLASSES[:5] if draw(st.booleans())}
    return {
        "epsilon": draw(st.floats(min_value=0.5, max_value=0.99)),
        "attack_max": draw(st.floats(min_value=0, max_value=0.05)),
        "demand": per_class(st.floats(min_value=1, max_value=5000)),
        "peak": per_class(st.floats(min_value=0, max_value=20)),
        "cache_hit": per_class(st.floats(min_value=0, max_value=0.9)),
        "cost": cost,
        "penalty": per_class(st.floats(min_value=0, max_value=5)),
        "quality": quality,
        "quality_min": per_class(st.floats(min_value=0, max_value=0.9)),
        "latency": latency,
        "latency_max": per_class(st.floats(min_value=0.5, max_value=6)),
        "attack": attack,
        "capacity": {j: draw(st.floats(min_value=0, max_value=60)) for j in SERVED},
        "token_price": draw(st.floats(min_value=0.5, max_value=1.5)),
        "confidence": confidence,
    }


@given(models())
def test_a_solution_meets_every_constraint_and_its_policy_loads(data) -> None:
    params = parse(data)
    try:
        found = solve(params)
    except Infeasible:
        return
    for i in CLASSES:
        assert sum(found.share[i].values()) == pytest.approx(1, abs=1e-6)
    assert found.share["i6"]["j5"] == pytest.approx(1, abs=1e-6)
    assert violations(params, found.share) == []
    assert found.quality_point_price >= 0
    rule = to_rule(found)
    with tempfile.TemporaryDirectory() as directory:
        write(rule, "lp-p", Path(directory))
        policy = load_policy("lp-p", Path(directory))
    assert policy.choose("i6", None) == "j5"
    for i, rows in rule.bands.items():
        bounds = [b for b, _ in rows[:-1]]
        assert len(set(bounds)) == len(bounds) and bounds == sorted(bounds) and all(0.5 < b <= 1 for b in bounds)
        assert i == "i5" or all(p != "j5" for _, p in rows)  # no in-scope question is refused by a band


@given(models())
def test_more_quality_never_costs_less(data) -> None:
    params = parse(data)
    try:
        low = solve(params, epsilon=0.8)
        high = solve(params, epsilon=0.9)
    except Infeasible:
        return
    assert high.cost >= low.cost - 1e-6 * max(1.0, low.cost)


@given(st.dictionaries(st.sampled_from(["epsilon", "demand", "cost", "capacity", "x"]), st.none() | st.integers() | st.text() | st.lists(st.integers())))
def test_any_broken_file_is_a_params_error(data) -> None:
    with pytest.raises(ParamsError):
        parse(data)
