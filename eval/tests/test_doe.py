"""The DOE (Spec 06 section 8): design, aliases, effects and ANOVA."""

# covers: EVL-060, EVL-061, EVL-062

from __future__ import annotations

import csv
import re
import math

import pytest
import yaml

from eval import doe


def coded(run, word):
    return math.prod(run[letter] for letter in word)


def test_the_fraction_is_sixteen_balanced_orthogonal_runs() -> None:
    runs = doe.fraction()
    assert len(runs) == 16 and len({tuple(r.values()) for r in runs}) == 16
    doe.check_design(runs)
    assert all(r["E"] == coded(r, "ABC") and r["F"] == coded(r, "BCD") for r in runs)
    assert runs[0] == {"A": -1, "B": -1, "C": -1, "D": -1, "E": -1, "F": -1} and runs[1]["A"] == 1  # A fastest


def test_the_defining_relation_and_resolution() -> None:
    relation = doe.defining_relation()
    assert relation == ["ABCE", "ADEF", "BCDF"] and doe.resolution(relation) == 4


def test_no_main_effect_is_aliased_with_a_two_factor_interaction() -> None:
    for chain in doe.chains(doe.fraction()):
        if len(chain.label) == 1:
            assert all(len(w) >= 3 for w in chain.words[1:]), chain.text()
    chains = {c.label: c.words for c in doe.chains(doe.fraction())}
    assert chains["AB"][:2] == ("AB", "CE") and len(chains) == 15


def test_the_full_factorial_has_no_aliases() -> None:
    runs = doe.full()
    assert len(runs) == 64 and all(len(c.words) == 1 for c in doe.chains(runs)) and len(doe.chains(runs)) == 63


def synthetic(runs, replicates=2, noise=None):
    """y = 10 + 1.5 A - 1 C + 0.75 AB + 0.5 D: effects (twice the coefficients) are 3, -2, 1.5, 1."""
    found = []
    for k, r in enumerate(runs):
        base = 10 + 1.5 * r["A"] - 1.0 * r["C"] + 0.75 * coded(r, "AB") + 0.5 * r["D"]
        found.append([base + (noise(k, j) if noise else 0.0) for j in range(replicates)])
    return found


def test_known_effects_are_recovered_exactly() -> None:
    runs = doe.fraction()
    found = doe.analyse(runs, synthetic(runs), response="Y2")
    effects = {e.label: e.estimate for e in found.effects}
    assert effects["A"] == pytest.approx(3) and effects["C"] == pytest.approx(-2)
    assert effects["AB"] == pytest.approx(1.5) and effects["D"] == pytest.approx(1)
    assert all(v == pytest.approx(0, abs=1e-12) for k, v in effects.items() if k not in {"A", "C", "AB", "D"})
    assert found.residual_ss == pytest.approx(0, abs=1e-9) and found.grand_mean == pytest.approx(10)
    assert found.main_means["A"] == pytest.approx((8.5, 11.5))


def test_the_sums_of_squares_add_up() -> None:
    runs = doe.fraction()
    found = doe.analyse(runs, synthetic(runs, noise=lambda k, j: ((k * 7 + j * 3) % 5 - 2) / 10))
    assert found.model_ss + found.residual_ss == pytest.approx(found.total_ss)
    assert found.residual_df == 16 and found.total_df == 31
    assert found.residual_ss == pytest.approx(found.pure_error_ss)  # the fraction's residual is pure error
    significant = {e.label for e in found.significant()}
    assert {"A", "C", "AB", "D"} <= significant


def test_the_full_factorial_pools_higher_orders() -> None:
    runs = doe.full()
    observations = [[y[0] + 0.25 * coded(r, "ABC")] for r, y in zip(runs, synthetic(runs, replicates=1))]
    found = doe.analyse(runs, observations)
    assert len(found.effects) == 21 and found.residual_df == 42
    assert found.residual_ss == pytest.approx(64 * 0.25**2)  # the ABC term is the residual
    assert {e.label: e.estimate for e in found.effects}["A"] == pytest.approx(3)


def test_an_unreplicated_fraction_uses_lenth() -> None:
    runs = doe.fraction()
    found = doe.analyse(runs, synthetic(runs, replicates=1, noise=lambda k, j: ((k * 5) % 3 - 1) / 20))
    assert found.residual_df == 0 and found.lenth_me is not None
    assert all(e.p is None for e in found.effects)
    assert {"A", "C"} <= {e.label for e in found.significant()}


def test_half_normal_and_pareto_order() -> None:
    runs = doe.fraction()
    found = doe.analyse(runs, synthetic(runs))
    points = doe.half_normal(found.effects)
    assert [q for _, _, q in points] == sorted(q for _, _, q in points) and points[-1][0] == "A"
    assert [label for label, _ in doe.pareto(found.effects)][:4] == ["A", "C", "AB", "D"]


@pytest.mark.parametrize("observations", [[[1.0]] * 15, [[1.0, 2.0]] * 15 + [[1.0]], [[float("nan")]] * 16, [[]] * 16])
def test_unbalanced_or_broken_responses_are_refused(observations) -> None:
    with pytest.raises(doe.DesignError):
        doe.analyse(doe.fraction(), observations)


def test_the_cli_writes_the_design_configs_and_analysis(tmp_path) -> None:
    base = tmp_path / "base.yaml"
    base.write_text(yaml.safe_dump({"mode": "live", "parameters": {"attack_bot": "b"}}), encoding="utf-8")
    assert doe.main(["design", "--out", str(tmp_path / "d"), "--base", str(base)]) == 0
    configs = sorted((tmp_path / "d").glob("run-*.yaml"))
    assert len(configs) == 16
    third = yaml.safe_load(configs[2].read_text(encoding="utf-8"))
    assert third["parameters"] == {"attack_bot": "b", "doe_run": 3, "doe_a": -1, "doe_b": 1, "doe_c": -1, "doe_d": -1, "doe_e": 1, "doe_f": 1}
    assert "I = ABCE = ADEF = BCDF" in (tmp_path / "d" / "aliases.md").read_text(encoding="utf-8")
    responses = tmp_path / "y.csv"
    with responses.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["run", "replicate", "Y2"])
        for k, values in enumerate(synthetic(doe.fraction()), 1):
            writer.writerows([k, j, v] for j, v in enumerate(values, 1))
    assert doe.main(["analyse", "--responses", str(responses), "--response", "Y2", "--out", str(tmp_path / "a")]) == 0
    text = (tmp_path / "a" / "Y2.md").read_text(encoding="utf-8")
    assert "| A = BCE = DEF = ABCDF | 3.0000 |" in text
    svg = (tmp_path / "a" / "Y2-pareto.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg") and "<title>Pareto of effects: Y2</title>" in svg
    plot = (tmp_path / "a" / "Y2-interactions.svg").read_text(encoding="utf-8")
    assert "<title>Interactions: Y2</title>" in plot and plot.count("× ") == 15  # every pair of six factors


def test_an_interaction_plot_puts_a_on_the_axis_and_a_line_per_level_of_b() -> None:
    runs = doe.full()
    # Not symmetric in A and B: a swapped mapping would draw other lines.
    found = doe.analyse(runs, [[1.0 + 3.0 * r["B"] + 0.5 * r["A"] * r["B"]] for r in runs])
    assert found.interaction_means["AB"] == pytest.approx((-1.5, -2.5, 3.5, 4.5))  # (A-B-, A+B-, A-B+, A+B+)
    assert found.interaction_means["CD"][0] == pytest.approx(found.interaction_means["CD"][3])
    svg = doe.interaction_svg(found)
    panel = svg.split("A × B")[0].rsplit("<line", 1)[-1]  # the AB panel: drawn just before its label
    dashed, solid = [(m.group(1), "stroke-dasharray" in m.group(0)) for m in re.finditer(r'<polyline points="([^"]+)"[^>]*>', panel)][:2]
    (_, dl), (_, dr) = (map(float, p.split(",")) for p in dashed[0].split())
    (_, sl), (_, sr) = (map(float, p.split(",")) for p in solid[0].split())
    assert dashed[1] and not solid[1]
    assert dr > dl and sr < sl  # B-: down from A- to A+ (larger y); B+: up
    assert "B+" in panel and "B-" in panel


@pytest.mark.parametrize("rows", [
    [["run", "replicate", "Y"], ["1", "1", "x"]],
    [["run", "replicate", "Y"], ["17", "1", "1"]],
    [["run", "replicate"], ["1", "1"]],
    [["run", "replicate", "Y"]] + [[str(k), "1", "1"] for k in range(1, 16)],  # run 16 missing
    [["run", "replicate", "Y"], ["1", "1", "1"], ["1", "1", "2"]],
])
def test_a_broken_response_file_is_refused(tmp_path, rows) -> None:
    path = tmp_path / "y.csv"
    with path.open("w", newline="", encoding="utf-8") as file:
        csv.writer(file).writerows(rows)
    with pytest.raises(doe.DesignError):
        doe.read_responses(path, "Y", 16)


def test_exact_replicates_fall_back_to_lenth_or_say_there_is_no_error_estimate() -> None:
    runs = doe.fraction()
    found = doe.analyse(runs, synthetic(runs, noise=lambda k, j: 1e-13 * j))
    assert found.residual_ss == 0 and all(e.p is None for e in found.effects)
    assert "No error estimate" in doe.report(found)
    noisy = doe.analyse(runs, [[y[0] + ((k * 7) % 5 - 2) / 50] * 2 for k, y in enumerate(synthetic(runs))])
    assert noisy.lenth_me is not None and {"A", "C"} <= {e.label for e in noisy.significant()}


def test_a_small_scale_response_keeps_its_real_error() -> None:
    runs = doe.fraction()
    scaled = [[y * 1e-4 for y in o] for o in synthetic(runs, noise=lambda k, j: ((k * 7 + j * 3) % 5 - 2) / 10)]
    found = doe.analyse(runs, scaled)
    assert found.residual_ss > 0 and all(e.p is not None for e in found.effects)


def test_a_large_level_response_keeps_its_real_error() -> None:
    runs = doe.fraction()
    observations = [[1e6 + y[0], 1e6 + y[0] + (0.1 if k % 2 else -0.1)] for k, y in enumerate(synthetic(runs, replicates=1))]
    found = doe.analyse(runs, observations)
    assert found.residual_ss == pytest.approx(16 * 2 * 0.05**2, rel=1e-3) and all(e.p is not None for e in found.effects)
