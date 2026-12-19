"""The DOE designs and their analysis (Spec 06 section 8)."""

# covers: EVL-060, EVL-061, EVL-062

from __future__ import annotations

import itertools
import math
from pathlib import Path

import pytest
import yaml

from eval import doe
from eval.doe import (
    FACTORS,
    LETTERS,
    DoeError,
    aliases,
    analyze,
    betainc,
    chains,
    column,
    defining_relation,
    f_sf,
    fractional,
    full_factorial,
    half_normal,
    interaction_means,
    main_effect_means,
    resolution,
    t_quantile,
    t_sf2,
)


def test_the_fraction_has_16_balanced_orthogonal_runs() -> None:
    runs = fractional()
    assert len(runs) == 16 and len({tuple(r.values()) for r in runs}) == 16
    for letter in LETTERS:
        assert sum(r[letter] for r in runs) == 0  # balanced
    for a, b in itertools.combinations(LETTERS, 2):
        assert sum(r[a] * r[b] for r in runs) == 0  # orthogonal
    for run in runs:
        assert run["E"] == run["A"] * run["B"] * run["C"] and run["F"] == run["B"] * run["C"] * run["D"]


def test_the_full_factorial_has_64_runs_in_standard_order() -> None:
    runs = full_factorial()
    assert len(runs) == 64 and len({tuple(r.values()) for r in runs}) == 64
    assert [r["A"] for r in runs[:4]] == [-1, 1, -1, 1] and [r["B"] for r in runs[:4]] == [-1, -1, 1, 1]


def test_the_defining_relation_and_resolution() -> None:
    assert defining_relation() == ["ABCE", "ADEF", "BCDF"]
    assert resolution() == 4


def test_no_main_effect_is_aliased_with_a_two_factor_interaction() -> None:
    runs = fractional()
    by_name = {c.name: c for c in chains(runs)}
    for letter in LETTERS:
        assert by_name[letter].words == (letter,) or all(len(w) >= 3 for w in by_name[letter].words[1:])
    # The seven two-factor chains of this fraction.
    two = sorted(" = ".join(w for w in c.words if len(w) == 2) for c in chains(runs) if len(c.name) == 2)
    assert two == ["AB = CE", "AC = BE", "AD = EF", "AE = BC = DF", "AF = DE", "BD = CF", "BF = CD"]
    assert len(chains(runs)) == 15  # 16 runs: 15 estimable columns
    assert aliases("AB")[:2] == ["AB", "CE"]


def test_every_chain_of_the_full_factorial_is_one_word() -> None:
    found = chains(full_factorial())
    assert all(len(c.words) == 1 for c in found)
    assert len(found) == 6 + 15 + 20  # words up to three letters


def synthetic(runs, *, mean=0.80, effects=None, replicates=1, noise=None):  # type: ignore[no-untyped-def]
    effects = effects or {"A": 0.06, "C": -0.04, "BD": 0.02}
    rows = []
    for rep in range(replicates):
        for i, run in enumerate(runs):
            y = mean + sum(e / 2 * math.prod(run[l] for l in term) for term, e in effects.items())
            if noise:
                y += noise[(i + rep * len(runs)) % len(noise)] * (1 if rep % 2 else -1)
            rows.append((run, y))
    return rows


def test_known_effects_are_recovered_exactly() -> None:
    runs = full_factorial()
    analysis = analyze(runs, synthetic(runs), "recall_at_6")
    got = {e.term: e.effect for e in analysis.effects}
    assert got["A"] == pytest.approx(0.06) and got["C"] == pytest.approx(-0.04) and got["BD"] == pytest.approx(0.02)
    assert all(abs(v) < 1e-12 for k, v in got.items() if k not in ("A", "C", "BD"))
    assert analysis.mean == pytest.approx(0.80)


def test_in_the_fraction_an_interaction_shows_on_its_chain() -> None:
    runs = fractional()
    analysis = analyze(runs, synthetic(runs, effects={"A": 0.05, "CE": 0.03}))
    got = {e.term: e.effect for e in analysis.effects}
    assert got["A"] == pytest.approx(0.05) and got["AB"] == pytest.approx(0.03)  # AB = CE


def test_the_sums_of_squares_add_up_to_the_total() -> None:
    runs = fractional()
    noise = [0.003, -0.001, 0.002, 0.0005, -0.0025, 0.001, 0.0, 0.0015]
    analysis = analyze(runs, synthetic(runs, replicates=2, noise=noise))
    assert analysis.replicates == 2 and analysis.error_df == 16
    explained = sum(e.sum_of_squares for e in analysis.effects)
    assert explained + analysis.error_ss == pytest.approx(analysis.total_ss)
    by = {e.term: e for e in analysis.effects}
    assert by["A"].significant and by["A"].p < 1e-6 and by["A"].f > 100
    assert by["D"].significant is False


def test_an_unreplicated_design_uses_lenths_margin_of_error() -> None:
    runs = full_factorial()
    noise = [0.001 * ((i * 7) % 5 - 2) for i in range(64)]
    analysis = analyze(runs, synthetic(runs, noise=noise))
    assert analysis.error_ss is None and analysis.lenth_pse is not None and analysis.lenth_me is not None
    by = {e.term: e for e in analysis.effects}
    assert by["A"].significant and by["C"].significant and by["A"].p is None
    assert not by["E"].significant


def test_bad_results_are_refused() -> None:
    runs = fractional()
    rows = synthetic(runs)
    with pytest.raises(DoeError, match="every run of the design"):
        analyze(runs, rows[:-1])
    with pytest.raises(DoeError, match="same number of replicates"):
        analyze(runs, rows + rows[:1])
    with pytest.raises(DoeError, match="not in the design"):
        analyze(runs, rows[:-1] + [({**runs[0], "E": -runs[0]["E"]}, 0.5)])
    with pytest.raises(DoeError, match="finite"):
        analyze(runs, rows[:-1] + [(rows[-1][0], float("nan"))])


def test_plot_data() -> None:
    runs = full_factorial()
    rows = synthetic(runs)
    means = main_effect_means(runs, rows)
    assert means["A"][1] - means["A"][0] == pytest.approx(0.06)
    cell = interaction_means(runs, rows, "B", "D")
    assert (cell[(1, 1)] - cell[(-1, 1)]) - (cell[(1, -1)] - cell[(-1, -1)]) == pytest.approx(2 * 0.02)
    points = half_normal(analyze(runs, rows))
    assert [p[1] for p in points] == sorted(p[1] for p in points) and points[-1][0] == "A"
    assert all(q > 0 for _, _, q in points)


def test_distribution_tails() -> None:
    assert f_sf(4.494, 1, 16) == pytest.approx(0.05, abs=1e-3)  # F(1, 16) critical value at 5 %
    assert f_sf(0, 1, 16) == 1.0
    assert t_sf2(2.120, 16) == pytest.approx(0.05, abs=1e-3)
    assert t_quantile(0.975, 16) == pytest.approx(2.1199, abs=1e-3)
    assert t_quantile(0.975, 21 / 3) == pytest.approx(2.3646, abs=2e-3)  # Lenth's d = m / 3 for m = 21
    assert betainc(2, 3, 0) == 0 and betainc(2, 3, 1) == 1
    assert betainc(2, 3, 0.5) == pytest.approx(0.6875)


def test_runner_configs_per_run(tmp_path: Path) -> None:
    base = tmp_path / "base.yaml"
    base.write_text("mode: fake\nrepeats: 2\nparameters: {note: x}\n", encoding="utf-8")
    paths = doe.write_configs(base, tmp_path / "runs", fractional())
    assert len(paths) == 16 and paths[0].name == "run-01.yaml"
    first = yaml.safe_load(paths[0].read_text(encoding="utf-8"))
    assert first["mode"] == "fake" and first["repeats"] == 2
    assert first["parameters"] == {
        "note": "x", "chunking": "fixed_512", "search": "vector", "reranker": False, "top_k": 4,
        "turkish_tolerance": False, "prompt": "v1", "doe_run": 1,
    }
    last = yaml.safe_load(paths[-1].read_text(encoding="utf-8"))["parameters"]
    # The last run has A, B, C, D high, so E = ABC and F = BCD are high too.
    assert (last["chunking"], last["top_k"], last["turkish_tolerance"], last["prompt"]) == ("article", 8, True, "v2")


def test_the_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert doe.main(["design"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 17 and lines[0].startswith("run,A,B,C,D,E,F,chunking")
    assert doe.main(["aliases"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("I = ABCE = ADEF = BCDF  (resolution 4)") and "AE = BC = DF" in out
    results = tmp_path / "results.csv"
    rows = ["A,B,C,D,E,F,recall_at_6"]
    for run, y in synthetic(fractional(), replicates=2, noise=[0.002, -0.001]):
        rows.append(",".join([*(str(run[l]) for l in LETTERS), f"{y:.6f}"]))
    results.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert doe.main(["analyze", str(results), "recall_at_6", str(tmp_path / "out")]) == 0
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "| A |" in report and "16 runs x 2 replicates" in report
    assert (tmp_path / "out" / "pareto.svg").read_text(encoding="utf-8").startswith("<svg")
    assert (tmp_path / "out" / "half_normal.svg").read_text(encoding="utf-8").startswith("<svg")
    capsys.readouterr()
    assert doe.main(["analyze", str(results), "missing", str(tmp_path / "x")]) == 1
    assert "missing columns" in capsys.readouterr().err


def test_results_may_name_levels_by_value(tmp_path: Path) -> None:
    path = tmp_path / "r.csv"
    path.write_text("A,B,C,D,E,F,y\narticle,vector,True,4,False,v2,0.5\n", encoding="utf-8")
    ((run, y),) = doe.read_results(path, "y")
    assert run == {"A": 1, "B": -1, "C": 1, "D": -1, "E": -1, "F": 1} and y == 0.5
    path.write_text("A,B,C,D,E,F,y\nmaybe,vector,True,4,False,v2,0.5\n", encoding="utf-8")
    with pytest.raises(DoeError, match="not a level"):
        doe.read_results(path, "y")
    path.write_text("A,B,C,D,E,F,y\n1,1,1,1,1,1,\n", encoding="utf-8")
    with pytest.raises(DoeError, match="not a number"):
        doe.read_results(path, "y")


def test_the_half_normal_plot_names_only_the_effects_that_stand_out() -> None:
    runs = full_factorial()
    noise = [0.001 * ((i * 7) % 5 - 2) for i in range(64)]
    analysis = analyze(runs, synthetic(runs, noise=noise))
    svg = doe.half_normal_svg(analysis)
    names = {line.split(">")[1].split("<")[0] for line in svg.splitlines() if line.startswith("<text") and "fill=\"#1f1f1f\"" in line}
    assert names == {e.term for e in analysis.effects if e.significant} and {"A", "C", "BD"} <= names
    assert len(names) < 10
    # Unreplicated with no spread at all: nothing is flagged, so the five largest are named.
    flat = doe.half_normal_svg(analyze(runs, synthetic(runs)))
    assert sum(1 for line in flat.splitlines() if line.startswith("<text") and "#1f1f1f" in line) == 5
