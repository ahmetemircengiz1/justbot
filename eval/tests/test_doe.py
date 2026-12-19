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
    assert len(found) == 63  # every word: 2^6 - 1 contrasts
    assert len(chains(full_factorial(), max_order=3)) == 6 + 15 + 20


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
    assert "- Pure error: SS " in report and "on 16 df" in report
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
    # A file saved in another code page (Excel's cp1254) is a clean error, not a traceback.
    path.write_bytes("A,B,C,D,E,F,y\n1,1,1,1,1,1,0.5 ış\n".encode("cp1254"))
    with pytest.raises(DoeError, match="not a UTF-8 CSV"):
        doe.read_results(path, "y")
    path.write_bytes(b'A,B,C,D,E,F,y\n"1\x00,1,1,1,1,1,0.5\n')
    try:
        doe.read_results(path, "y")
    except DoeError:
        pass


def test_the_half_normal_plot_names_only_the_effects_that_stand_out() -> None:
    runs = full_factorial()
    noise = [0.001 * ((i * 7) % 5 - 2) for i in range(64)]
    analysis = analyze(runs, synthetic(runs, noise=noise))
    svg = doe.half_normal_svg(analysis)
    names = {line.split(">")[1].split("<")[0] for line in svg.splitlines() if line.startswith("<text") and "fill=\"#1f1f1f\"" in line}
    assert names == {e.term for e in analysis.effects if e.significant} and {"A", "C", "BD"} <= names
    assert len(names) < 10
    # A constant response: nothing is flagged, so the five largest are named.
    flat = doe.half_normal_svg(analyze(runs, [(run, 0.5) for run in runs]))
    assert sum(1 for line in flat.splitlines() if line.startswith("<text") and "#1f1f1f" in line) == 5


def test_replicates_that_agree_exactly_flag_only_the_real_effects() -> None:
    """Retrieval metrics are deterministic: two replicates give the same value and the pure error
    is 0. An effect that is there is significant; one that is exactly 0 is not."""
    runs = fractional()
    analysis = analyze(runs, synthetic(runs, effects={"A": 0.06, "C": -0.04}, replicates=2))
    assert analysis.error_ss == pytest.approx(0.0, abs=1e-24)
    flagged = {e.term for e in analysis.effects if e.significant}
    assert flagged == {"A", "C"}
    by = {e.term: e for e in analysis.effects}
    assert by["A"].p == 0.0 and by["D"].p == 1.0 and by["D"].f == 0.0


def test_lenth_flags_the_real_effects_when_most_effects_are_exactly_zero() -> None:
    runs = full_factorial()
    analysis = analyze(runs, synthetic(runs))  # no noise: 60 of the 63 effects are 0
    assert analysis.lenth_pse == 0.0
    assert {e.term for e in analysis.effects if e.significant} == {"A", "C", "BD"}
    assert all(e.effect == 0.0 for e in analysis.effects if e.term not in ("A", "C", "BD"))


def test_a_replicated_full_factorial_accounts_for_every_contrast() -> None:
    runs = full_factorial()
    rows = synthetic(runs, effects={"A": 0.05, "ABCD": 0.02, "ABCDEF": 0.01}, replicates=2, noise=[0.001, -0.002, 0.0005])
    analysis = analyze(runs, rows)
    assert len(analysis.effects) == 63
    assert sum(e.sum_of_squares for e in analysis.effects) + analysis.error_ss == pytest.approx(analysis.total_ss)
    exact = analyze(runs, synthetic(runs, effects={"A": 0.05, "ABCD": 0.02, "ABCDEF": 0.01}, replicates=2))
    got = {e.term: e.effect for e in exact.effects}
    assert got["ABCDEF"] == pytest.approx(0.01) and got["ABCD"] == pytest.approx(0.02)


def test_aliases_of_the_full_factorial_have_no_defining_relation(capsys: pytest.CaptureFixture[str]) -> None:
    assert doe.main(["aliases", "--full"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("full factorial: no defining relation") and "ABCE" not in out.splitlines()[0]
    assert all("=" not in line for line in out.splitlines()[1:])


def test_configs_refuse_a_bad_base_and_a_used_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = tmp_path / "base.yaml"
    base.write_text("mode: fake\nparameters: [a, b]\n", encoding="utf-8")
    assert doe.main(["configs", str(base), str(tmp_path / "a")]) == 1
    assert "parameters is a mapping" in capsys.readouterr().err
    base.write_text("mode: fake\n", encoding="utf-8")
    assert doe.main(["configs", str(base), str(tmp_path / "b"), "--full"]) == 0
    capsys.readouterr()
    # The fraction over the full design's files would leave run-17 ... run-64 behind.
    assert doe.main(["configs", str(base), str(tmp_path / "b")]) == 1
    assert "not empty" in capsys.readouterr().err
    assert len(list((tmp_path / "b").iterdir())) == 64
    (tmp_path / "c").mkdir()
    assert len(doe.write_configs(base, tmp_path / "c", fractional())) == 16  # an empty folder is fine


def test_lenths_pseudo_standard_error_and_margin_of_error() -> None:
    """63 effects: three large (A, B, CD) and 60 small ones of 0.001 ... 0.029. s0 = 1.5 x median
    = 0.024 trims the three (> 2.5 s0 = 0.06); the PSE is 1.5 x the median of the other 60, and the
    margin of error is t(0.975, 63 / 3 = 21) = 2.0796 times it. DE (0.029) lies between the PSE
    and the margin of error: not significant."""
    runs = full_factorial()
    effects = {c.name: 0.001 * ((i * 37) % 29 + 1) for i, c in enumerate(chains(runs))}
    effects.update({"A": 0.5, "B": 0.3, "CD": 0.08})
    rows = [(run, sum(e / 2 * math.prod(run[l] for l in term) for term, e in effects.items())) for run in runs]
    analysis = analyze(runs, rows)
    assert analysis.lenth_pse == pytest.approx(0.02325)
    assert analysis.lenth_me == pytest.approx(2.0796 * 0.02325, rel=1e-4)
    assert {e.term for e in analysis.effects if e.significant} == {"A", "B", "CD"}
    de = next(e for e in analysis.effects if e.term == "DE")
    assert analysis.lenth_pse < abs(de.effect) < analysis.lenth_me and not de.significant


def test_significance_is_p_below_five_percent() -> None:
    runs = fractional()
    seed, noise = 7, []
    for _ in range(32):
        seed = (seed * 1103515245 + 12345) % 2**31
        noise.append((seed / 2**31 - 0.5) * 0.01)
    rows = [(run, 0.8 + 0.03 * run["A"] - 0.004 * run["C"] + noise[i + 16 * rep]) for rep in range(2) for i, run in enumerate(runs)]
    analysis = analyze(runs, rows)
    assert all(e.significant == (e.p < 0.05) for e in analysis.effects)
    assert any(0.05 < e.p < 0.5 for e in analysis.effects)  # so a looser level would show
    assert {e.term for e in analysis.effects if e.significant} == {"A", "C", "F"}  # F: a false positive at 5 %


def test_resolution_and_alias_order_follow_the_generators() -> None:
    assert defining_relation({"E": "AB", "F": "ABCD"}) == ["ABE", "CDEF", "ABCDF"]
    assert resolution({"E": "AB", "F": "ABCD"}) == 3
    assert aliases("CE")[0] == "CE" and aliases("CE")[1] == "AB"  # the term itself first


def test_the_half_normal_quantiles() -> None:
    runs = full_factorial()
    points = half_normal(analyze(runs, synthetic(runs)))
    m = len(points)
    import statistics as st

    assert points[0][2] == pytest.approx(st.NormalDist().inv_cdf(0.5 + 0.25 / m))
    assert points[-1][2] == pytest.approx(st.NormalDist().inv_cdf(0.5 + 0.5 * (m - 0.5) / m))


def test_a_base_that_is_not_a_mapping_is_refused(tmp_path: Path) -> None:
    base = tmp_path / "base.yaml"
    base.write_text("- mode\n- fake\n", encoding="utf-8")
    with pytest.raises(DoeError, match="a configuration is a mapping"):
        doe.write_configs(base, tmp_path / "out", fractional())


@pytest.mark.parametrize("replicates", [1, 2])
def test_rounding_residue_is_not_an_effect(replicates: int) -> None:
    """With a mean of 0.1 the arithmetic leaves effects of about 1e-17 where 0 is exact; they are 0,
    so neither Lenth's PSE nor an exactly repeated response turns them into significant effects."""
    runs = full_factorial() if replicates == 1 else fractional()
    effects = {"A": 0.06, "C": -0.04, "BD": 0.02} if replicates == 1 else {"A": 0.06, "C": -0.04}
    analysis = analyze(runs, synthetic(runs, mean=0.1, effects=effects, replicates=replicates))
    assert {e.term for e in analysis.effects if e.significant} == set(effects)
    assert all(e.effect == 0.0 and e.sum_of_squares == 0.0 for e in analysis.effects if e.term not in effects)


def test_replicates_one_rounding_step_apart_count_as_agreeing() -> None:
    """The same metric summed in another order can differ in the last bit: that is no pure error."""
    runs = fractional()
    first = synthetic(runs, effects={"A": 0.06})
    second = [(run, math.nextafter(y, 1.0)) for run, y in first]
    analysis = analyze(runs, first + second)
    a = next(e for e in analysis.effects if e.term == "A")
    assert a.f == math.inf and a.p == 0.0 and a.significant
    assert not any(e.significant for e in analysis.effects if e.term != "A")


def test_the_analysis_writes_main_effect_and_interaction_plots(tmp_path: Path) -> None:
    runs = full_factorial()
    noise = [0.001 * ((i * 7) % 5 - 2) for i in range(64)]
    rows = synthetic(runs, noise=noise)
    analysis = analyze(runs, rows, "recall_at_6")
    doe.write_analysis(tmp_path, runs, rows, analysis, "full 2^6")
    names = {p.name for p in tmp_path.iterdir()}
    two = {e.term for e in analysis.effects if e.significant and len(e.term) == 2}
    assert two == {"BD"}
    assert names == {"report.md", "pareto.svg", "half_normal.svg", "main_effects.svg", "interaction_BD.svg"}
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "(main_effects.svg)" in report and "(interaction_BD.svg)" in report
    main = (tmp_path / "main_effects.svg").read_text(encoding="utf-8")
    assert main.count("<circle") == 12 and all(f">{l}</text>" in main for l in LETTERS)
    inter = (tmp_path / "interaction_BD.svg").read_text(encoding="utf-8")
    assert inter.count("<line") == 3 and ">D −</text>" in inter and ">D +</text>" in inter
    # A flat response still draws: the scale opens up instead of dividing by zero.
    assert "<svg" in doe.main_effects_svg({l: (0.5, 0.5) for l in LETTERS}, "y")
    assert "<svg" in doe.interaction_svg({(a, b): 0.5 for a in (-1, 1) for b in (-1, 1)}, "A", "B", "y")


def test_an_interaction_plot_draws_one_line_per_level_of_the_second_factor() -> None:
    cells = {(-1, -1): 0.1, (1, -1): 0.2, (-1, 1): 0.3, (1, 1): 0.9}  # (first, second)
    svg = doe.interaction_svg(cells, "B", "D", "y")
    low, high = doe._panel_scale(list(cells.values()))

    def y(v: float) -> str:
        return f"{24 + (high - v) / (high - low) * (240 - 24 - 40):.1f}"

    lines = [line for line in svg.splitlines() if line.startswith("<line") and "stroke-width" in line]
    assert f'y1="{y(0.1)}"' in lines[0] and f'y2="{y(0.2)}"' in lines[0]  # D at -: B from - to +
    assert f'y1="{y(0.3)}"' in lines[1] and f'y2="{y(0.9)}"' in lines[1]  # D at +
