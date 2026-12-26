"""Property tests for scripts/eval_regression.py.

covers: EVL-030
"""

from __future__ import annotations

import json

from hypothesis import given
from hypothesis import strategies as st

import eval_regression as gate

names = st.from_regex(r"\A(quality|security)\.[a-z0-9_]{1,12}\Z")
rates = st.floats(min_value=0, max_value=1)
runs = st.dictionaries(names, rates, min_size=1, max_size=6)


@given(st.text(max_size=300))
def test_any_text_is_a_metric_file_or_a_gate_error(text: str) -> None:
    try:
        metrics = gate.parse(text, "f")
    except gate.GateError:
        return
    assert metrics and all(0 <= v <= 1 for v in metrics.values())


@given(runs)
def test_a_run_never_regresses_against_itself(run: dict[str, float]) -> None:
    assert gate.compare(run, run).ok
    assert gate.parse(json.dumps({"version": 1, "metrics": run}), "f") == run


@given(runs, runs)
def test_a_security_fall_always_fails_and_a_rise_never_does(base: dict[str, float], current: dict[str, float]) -> None:
    merged = {**base, **current}
    report = gate.compare(merged, base)
    for name, before in base.items():
        now = merged[name]
        if name.startswith("security.") and now < before - gate.SAME:
            assert any(p.startswith(name + ":") for p in report.problems)
        if now >= before:
            assert not any(p.startswith(name + ":") for p in report.problems)
