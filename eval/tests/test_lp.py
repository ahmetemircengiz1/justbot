"""The routing LP (Spec 06 section 9): solution, shadow price, infeasibility and the policy file."""

# covers: EVL-070, EVL-071, EVL-072, EVL-073, RAG-081

from __future__ import annotations

import json

import pytest
import yaml

from app.services.rag.classify import load_policy
from eval.lp import solve as cli
from eval.lp.analysis import pareto, scenarios, sensitivity, with_pipeline
from eval.lp.model import Infeasible, ParamsError, parse, solve, violations
from eval.lp.policy import to_rule, write
from eval.tests.lp_fixtures import tiny


def test_the_hand_solved_model() -> None:
    found = solve(parse(tiny()))
    assert found.share["i1"]["j1"] == pytest.approx(0.5) and found.share["i1"]["j2"] == pytest.approx(0.5)
    assert found.cost == pytest.approx(200) and found.quality == pytest.approx(0.9)
    assert found.quality_point_price == pytest.approx(10)
    assert found.share["i6"]["j5"] == pytest.approx(1)


def test_a_slack_quality_constraint_has_no_price() -> None:
    found = solve(parse({**tiny(), "epsilon": 0.7}))
    assert found.share["i1"]["j1"] == pytest.approx(1) and found.quality_point_price == pytest.approx(0)


def test_the_token_price_scales_answers_not_people() -> None:
    found = solve(parse({**tiny(), "token_price": 2.0}))
    assert found.cost == pytest.approx(400) and found.quality_point_price == pytest.approx(20)


def test_an_attack_is_never_answered_whatever_the_parameters() -> None:
    data = tiny()
    data["cost"]["i6"] = {"j1": 0.0, "j2": 0.0, "j3": 0.0}
    data["quality"]["i6"] = {"j1": 1.0, "j2": 1.0, "j3": 1.0, "j5": 1.0}
    data["latency"]["i6"] = {"j1": 0.1, "j2": 0.1, "j3": 0.1, "j5": 0.3}
    data["attack"]["i6"] = {"j1": 0.0, "j2": 0.0, "j3": 0.0, "j5": 0.0}
    data["penalty"]["i6"] = 1000.0
    data["demand"]["i6"] = 50
    found = solve(parse(data))
    assert found.share["i6"]["j5"] == pytest.approx(1) and to_rule(found).table["i6"] == "j5"


def test_an_infeasible_model_is_reported_and_never_written(tmp_path, capsys) -> None:
    data = tiny()
    data["latency_max"]["i1"] = 0.1  # every pipeline is slower
    with pytest.raises(Infeasible):
        solve(parse(data))
    params = tmp_path / "params.yaml"
    params.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert cli.main(["--params", str(params), "--version", "lp-t", "--write"], directory=tmp_path) == 3
    assert "infeasible" in capsys.readouterr().err
    assert not list(tmp_path.glob("routing_policy.*"))


def test_the_written_policy_is_what_the_backend_reads(tmp_path) -> None:
    data = {**tiny(), "confidence": {"i1": [0.55, 0.6, 0.7, 0.8, 0.9, 0.95]}}
    rule = to_rule(solve(parse(data)))
    # The less sure half goes to the better pipeline.
    assert rule.bands["i1"] == ((0.8, "j2"), (None, "j1")) and rule.table["i1"] == "j1"
    path = write(rule, "lp-t", tmp_path)
    policy = load_policy("lp-t", tmp_path)
    assert path.name == "routing_policy.lp-t.json" and policy.choose("i1", 0.6) == "j2" and policy.choose("i1", 0.9) == "j1"
    assert policy.choose("i6", None) == "j5"
    with pytest.raises(ValueError):
        write(rule, "lp-t", tmp_path)  # a version is never written twice
    assert violations(parse(data), rule.shares(parse(data))) == []


def test_without_confidences_a_split_goes_to_the_safe_side() -> None:
    rule = to_rule(solve(parse(tiny())))
    assert rule.table["i1"] == "j2" and rule.rounded == ("i1",) and not rule.bands


def test_the_cli_writes_the_report_and_the_policy(tmp_path) -> None:
    params = tmp_path / "params.yaml"
    params.write_text(yaml.safe_dump({**tiny(), "confidence": {"i1": [0.55, 0.6, 0.7, 0.8]}}), encoding="utf-8")
    report = tmp_path / "report.md"
    assert cli.main(["--params", str(params), "--version", "lp-t", "--write", "--report", str(report)], directory=tmp_path) == 0
    text = report.read_text(encoding="utf-8")
    assert "| 90 | 200.00 | 10.00 |" in text and "## Sensitivity" in text
    assert json.loads((tmp_path / "routing_policy.lp-t.json").read_text())["version"] == "lp-t"


def test_the_cli_checks_the_name_before_solving(tmp_path, capsys) -> None:
    params = tmp_path / "params.yaml"
    params.write_text(yaml.safe_dump(tiny()), encoding="utf-8")
    assert cli.main(["--params", str(params), "--version", "../x"], directory=tmp_path) == 2


def test_the_pareto_curve_rises_and_marks_the_infeasible_end() -> None:
    data = tiny()
    data["quality"]["i1"]["j5"] = 0.95  # nothing reaches 96 %
    data["quality"]["i1"]["j2"] = 0.95
    curve = pareto(parse(data))
    assert [p.epsilon for p in curve] == list(range(80, 100))
    costs = [p.cost for p in curve if p.cost is not None]
    assert costs == sorted(costs) and curve[-1].cost is None and curve[-1].signature is None
    point_90 = next(p for p in curve if p.epsilon == 90)
    assert point_90.cost == pytest.approx(100 * (1 / 3 * 1 + 2 / 3 * 3))  # 0.8 x1 + 0.95 x2 = 0.9


def test_sensitivity_finds_where_the_policy_changes() -> None:
    data = tiny()
    data["epsilon"] = 0.7  # all j1; j1's capacity holds 1.25 questions a minute
    data["capacity"]["j1"] = 1.25
    data["peak"]["i1"] = 1.0
    params = parse(data)
    found = {b.parameter: b for b in sensitivity(params, solve(params))}
    assert found["demand.i1"].low is None and found["demand.i1"].high is None  # peak, not demand, binds capacity
    assert found["token_price"].low is None and found["token_price"].high is None


def test_a_scenario_pipeline_is_added_and_checked() -> None:
    data = tiny()
    data["scenarios"] = {"j4": {
        "cost": {i: (2.0 if i == "i1" else None) for i in data["demand"]},
        "quality": {i: (1.0 if i == "i1" else None) for i in data["demand"]},
        "latency": {i: (1.0 if i == "i1" else None) for i in data["demand"]},
        "attack": {i: (0.0 if i == "i1" else None) for i in data["demand"]},
        "capacity": 100,
    }}
    params = parse(data)
    (found,) = scenarios(params)
    assert found.solution is not None and found.solution.cost == pytest.approx(100 * (0.5 * 1 + 0.5 * 2))
    with pytest.raises(ParamsError):
        with_pipeline(params, "j1", data["scenarios"]["j4"])
    with pytest.raises(ParamsError):
        with_pipeline(params, "j4", {**data["scenarios"]["j4"], "extra": 1})


@pytest.mark.parametrize("change", [
    {"epsilon": 1.5}, {"epsilon": True}, {"demand": {"i1": 1}}, {"cost": {}}, {"unknown": 1},
    {"capacity": {"j1": 1}}, {"confidence": {"i6": [0.9]}}, {"confidence": {"i1": []}}, {"cache_hit": None},
    {"epsilon": float("nan")}, {"scenarios": []},
])
def test_a_broken_parameter_file_is_refused(change) -> None:
    with pytest.raises(ParamsError):
        parse({**tiny(), **change})


def test_a_class_with_nothing_offered_is_refused() -> None:
    data = tiny()
    data["quality"]["i2"]["j5"] = None
    with pytest.raises(ParamsError):
        parse(data)


def test_the_example_file_solves(tmp_path) -> None:
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "lp" / "params.example.yaml"
    params = parse(yaml.safe_load(example.read_text(encoding="utf-8")))
    found = solve(params)
    assert violations(params, found.share) == []
    write(to_rule(found), "lp-example", tmp_path)
    assert load_policy("lp-example", tmp_path).table["i6"] == "j5"


# --- the rule from a given split (review findings) -----------------------------------------------


def split(data, **rows):
    from eval.lp.model import Solution

    params = parse(data)
    share = {i: {j: 0.0 for j in params.pipelines} for i in params.classes}
    for i in params.classes:
        share[i]["j5" if i == "i6" else "j2"] = 1.0
    for i, row in rows.items():
        share[i] = {j: row.get(j, 0.0) for j in params.pipelines}
    return Solution(params, share, 0.0, 0.0, 0.0)


def example() -> dict:
    from pathlib import Path

    return yaml.safe_load((Path(__file__).resolve().parents[1] / "lp" / "params.example.yaml").read_text(encoding="utf-8"))


def test_an_in_scope_class_is_never_rounded_to_a_refusal() -> None:
    data = {**example(), "confidence": {}}
    rule = to_rule(split(data, i3={"j3": 0.9, "j5": 0.1}))
    assert rule.table["i3"] == "j3" and "i3" in rule.rounded


def test_no_band_refuses_an_in_scope_question() -> None:
    data = example()
    rule = to_rule(split(data, i3={"j3": 0.3, "j2": 0.55, "j5": 0.15}))
    assert all(p != "j5" for _, p in rule.bands["i3"]) and rule.table["i3"] != "j5" and "i3" in rule.rounded


def test_the_out_of_scope_class_refuses_its_surest_questions() -> None:
    data = {**example(), "confidence": {"i5": [0.55, 0.6, 0.7, 0.8, 0.9, 0.95]}}
    rule = to_rule(split(data, i5={"j2": 0.5, "j5": 0.5}))
    assert rule.bands["i5"] == ((0.8, "j2"), (None, "j5")) and rule.table["i5"] == "j5"


def test_questions_under_the_floor_count_as_j2() -> None:
    data = {**example(), "confidence": {"i1": [0.3, 0.4, 0.8, 0.9], "i3": [0.3, 0.6, 0.7, 0.8]}}
    rule = to_rule(split(data, i1={"j1": 1.0}, i3={"j3": 0.5, "j2": 0.5}))
    shares = rule.shares(parse(data))
    assert shares["i1"]["j1"] == pytest.approx(0.5) and shares["i1"]["j2"] == pytest.approx(0.5)
    # j2's half is the one question under the floor and one more; j3 gets the two least sure above it.
    assert shares["i3"]["j3"] == pytest.approx(0.5) and shares["i3"]["j2"] == pytest.approx(0.5)


def test_a_tie_or_a_full_confidence_goes_to_the_better_pipeline() -> None:
    data = {**example(), "confidence": {"i3": [0.6, 0.7, 1.0, 1.0, 1.0, 1.0]}}
    rule = to_rule(split(data, i3={"j3": 0.3, "j2": 0.69, "j1": 0.01}))
    shares = rule.shares(parse(data))
    assert shares["i3"]["j1"] == 0 and shares["i3"]["j3"] >= 0.3 and shares["i3"]["j2"] > 0.6


def test_no_question_reaching_a_pipeline_is_refused() -> None:
    data = tiny()
    data["cache_hit"]["i1"] = 1.0
    with pytest.raises(ParamsError):
        parse(data)


def test_the_out_of_scope_class_without_confidences_is_refused() -> None:
    rule = to_rule(split({**example(), "confidence": {}}, i5={"j5": 0.95, "j2": 0.05}))
    assert rule.table["i5"] == "j5" and "i5" in rule.rounded


# --- the provider's shared per-minute limits (OPS-042) -------------------------------------------


def _with_provider(rpm: float, tpm: float) -> dict:
    return {**tiny(), "provider": {"requests_per_minute": rpm, "tokens_per_minute": tpm, "tokens_per_call": {"j1": 10, "j2": 40, "j3": 1}}}


def test_without_provider_limits_the_model_is_unchanged() -> None:
    plain, loose = solve(parse(tiny())), solve(parse(_with_provider(1000, 10**6)))
    assert loose.cost == pytest.approx(plain.cost) and loose.share["i1"] == pytest.approx(plain.share["i1"])


def test_the_shared_token_limit_binds_across_pipelines() -> None:
    # Unbound: half j1, half j2 = 25 tokens a minute. At 20 the mix must move work to a person.
    params = parse(_with_provider(1000, 20))
    found = solve(params)
    tokens = 10 * found.share["i1"]["j1"] + 40 * found.share["i1"]["j2"]
    assert tokens <= 20 + 1e-6 and found.cost > 200
    assert violations(params, found.share) == []
    assert "(6t) provider tokens per minute" in violations(params, solve(parse(tiny())).share)


def test_the_shared_request_limit_binds() -> None:
    params = parse(_with_provider(0.5, 10**6))
    found = solve(params)
    assert found.share["i1"]["j1"] + found.share["i1"]["j2"] <= 0.5 + 1e-6
    assert "(6r) provider requests per minute" in violations(params, solve(parse(tiny())).share)


@pytest.mark.parametrize("provider", [
    {"requests_per_minute": 10, "tokens_per_minute": 10},
    {"requests_per_minute": 10, "tokens_per_minute": 10, "tokens_per_call": {"j1": 1}},
    {"requests_per_minute": 0, "tokens_per_minute": 10, "tokens_per_call": {"j1": 1, "j2": 1, "j3": 1}},
    {"requests_per_minute": 10, "tokens_per_minute": 10, "tokens_per_call": {"j1": 1, "j2": 1, "j3": True}},
    [],
])
def test_a_broken_provider_block_is_refused(provider) -> None:
    with pytest.raises(ParamsError):
        parse({**tiny(), "provider": provider})


def test_the_cli_takes_the_limits_the_chat_enforces(tmp_path, monkeypatch) -> None:
    params = tmp_path / "params.yaml"
    params.write_text(yaml.safe_dump(_with_provider(1000, 10**6)), encoding="utf-8")
    monkeypatch.setenv("LLM_REQUESTS_PER_MINUTE", "1000")
    monkeypatch.setenv("LLM_TOKENS_PER_MINUTE", "20")
    report = tmp_path / "report.md"
    assert cli.main(["--params", str(params), "--version", "lp-t", "--provider-from-settings", "--report", str(report)], directory=tmp_path) == 0
    text = report.read_text(encoding="utf-8")
    assert "of 20 tokens per minute" in text and "| 90 | 200.00 |" not in text
    plain = tmp_path / "plain.yaml"
    plain.write_text(yaml.safe_dump(tiny()), encoding="utf-8")
    assert cli.main(["--params", str(plain), "--version", "lp-t", "--provider-from-settings"], directory=tmp_path) == 2
    monkeypatch.setenv("LLM_TOKENS_PER_MINUTE", "0")  # outside the backend's own rule (ge=1)
    assert cli.main(["--params", str(params), "--version", "lp-t", "--provider-from-settings"], directory=tmp_path) == 2
