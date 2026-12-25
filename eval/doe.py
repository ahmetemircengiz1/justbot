"""The design of experiments of Spec 06 section 8 (EVL-060..062): the 2^(6-2) resolution IV
fraction for the generation responses, the full 2^6 factorial for the retrieval responses, the
alias structure, and the analysis of measured responses.

    python -m eval.doe design --kind fraction --out eval/runs/doe [--base eval/configs/live.example.yaml]
    python -m eval.doe analyse --kind fraction --responses y.csv --response Y2 --out eval/runs/doe

`design` writes the run matrix (`design.csv`), the alias structure (`aliases.md`) and, with a base
configuration, one runner configuration per run whose parameters name the run and its levels.
`analyse` reads a CSV with the columns `run`, `replicate` and one per response, and writes the
effects, the ANOVA, the half-normal and Pareto data, the main-effect and interaction means
(`<response>.md`) and their charts (SVG). Levels are coded -1 and +1; run numbers start at 1 in
standard order (A changes fastest).

Nothing here measures anything: the live runs need the user's yes and the golden set.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import math
import statistics
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml
from scipy import stats

FACTORS = ("A", "B", "C", "D", "E", "F")
# Each generated factor is the product of base factors (EVL-060): E = ABC, F = BCD.
GENERATORS: Mapping[str, str] = {"E": "ABC", "F": "BCD"}
NAMES: Mapping[str, str] = {
    "A": "chunking (fixed 512 / by article)",
    "B": "search (vector / hybrid RRF)",
    "C": "reranker (off / on)",
    "D": "top_k (4 / 8)",
    "E": "Turkish tolerance (off / on)",
    "F": "prompt (v1 / v2)",
}
ALPHA = 0.05


class DesignError(ValueError):
    """A design or a response file that cannot be analysed as written."""


Run = Mapping[str, int]


def multiply(a: str, b: str) -> str:
    """The product of two effect words: a letter squared is the identity (I is "")."""
    return "".join(sorted(set(a) ^ set(b)))


def design(factors: Sequence[str] = FACTORS, generators: Mapping[str, str] | None = None) -> list[dict[str, int]]:
    """The runs in standard order: a full factorial in the base factors, each generated factor the
    product of its word's columns. No generators: the full factorial."""
    generators = dict(generators or {})
    base = [f for f in factors if f not in generators]
    if any(set(word) - set(base) or not word for word in generators.values()):
        raise DesignError("a generator is a product of base factors")
    runs: list[dict[str, int]] = []
    for levels in itertools.product((-1, 1), repeat=len(base)):
        run = dict(zip(base, reversed(levels)))  # the first factor changes fastest
        for factor, word in generators.items():
            run[factor] = math.prod(run[letter] for letter in word)
        runs.append({f: run[f] for f in factors})
    return runs


def fraction() -> list[dict[str, int]]:
    return design(FACTORS, GENERATORS)


def full() -> list[dict[str, int]]:
    return design(FACTORS)


def defining_relation(generators: Mapping[str, str] = GENERATORS) -> list[str]:
    """Every word equal to I: the generators' words (E = ABC gives ABCE) and all their products."""
    words = [multiply(factor, word) for factor, word in generators.items()]
    found: set[str] = set()
    for size in range(1, len(words) + 1):
        for chosen in itertools.combinations(words, size):
            product = ""
            for word in chosen:
                product = multiply(product, word)
            found.add(product)
    found.discard("")
    return sorted(found, key=lambda w: (len(w), w))


def resolution(relation: Sequence[str]) -> int | None:
    return min((len(w) for w in relation), default=None)


def aliases(word: str, relation: Sequence[str]) -> list[str]:
    return sorted({multiply(word, r) for r in relation} - {""}, key=lambda w: (len(w), w))


def column(runs: Sequence[Run], word: str) -> list[int]:
    return [math.prod(run[letter] for letter in word) for run in runs]


@dataclass(frozen=True)
class Chain:
    """One estimable contrast and every effect word that shares its column."""

    words: tuple[str, ...]

    @property
    def label(self) -> str:
        return self.words[0]

    def text(self) -> str:
        return " = ".join(self.words)


def chains(runs: Sequence[Run], factors: Sequence[str] = FACTORS) -> list[Chain]:
    """The contrasts the runs estimate, grouped by identical columns (aliases), shortest word first.
    A word whose column is the negative of another's would be a sign-aliased chain: this design
    has none (its defining words are all positive)."""
    groups: dict[tuple[int, ...], list[str]] = {}
    for size in range(1, len(factors) + 1):
        for letters in itertools.combinations(factors, size):
            word = "".join(letters)
            key = tuple(column(runs, word))
            if all(v == key[0] for v in key):
                continue  # the identity's column: a defining word
            negative = tuple(-v for v in key)
            if negative in groups:
                raise DesignError(f"{word} is aliased with a negative sign")
            groups.setdefault(key, []).append(word)
    found = [Chain(tuple(sorted(words, key=lambda w: (len(w), w)))) for words in groups.values()]
    return sorted(found, key=lambda c: (len(c.label), c.label))


def check_design(runs: Sequence[Run], factors: Sequence[str] = FACTORS) -> None:
    """Balanced (each column sums to 0) and orthogonal (each pair of main-effect and estimable
    columns has a zero product): raise otherwise."""
    for chain in chains(runs, factors):
        if sum(column(runs, chain.label)) != 0:
            raise DesignError(f"{chain.label} is not balanced")
    labels = [c.label for c in chains(runs, factors)]
    for a, b in itertools.combinations(labels, 2):
        if sum(x * y for x, y in zip(column(runs, a), column(runs, b))) != 0:
            raise DesignError(f"{a} and {b} are not orthogonal")


# --- analysis -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Effect:
    chain: Chain
    estimate: float  # mean at + minus mean at -
    ss: float
    f: float | None
    p: float | None

    @property
    def label(self) -> str:
        return self.chain.label


@dataclass(frozen=True)
class Analysis:
    response: str
    replicates: int
    effects: tuple[Effect, ...]
    model_ss: float
    residual_ss: float
    residual_df: int
    pure_error_ss: float
    pure_error_df: int
    total_ss: float
    total_df: int
    grand_mean: float
    # Lenth's pseudo standard error and margin of error, for a design with no error degrees of
    # freedom (one replicate, every contrast in the model).
    lenth_pse: float | None
    lenth_me: float | None
    main_means: Mapping[str, tuple[float, float]]
    interaction_means: Mapping[str, tuple[float, float, float, float]]  # (--, +-, -+, ++)

    def significant(self) -> list[Effect]:
        if any(e.p is not None for e in self.effects):
            return [e for e in self.effects if e.p is not None and e.p < ALPHA]
        if self.lenth_me is not None:
            return [e for e in self.effects if abs(e.estimate) > self.lenth_me]
        return []


def default_terms(runs: Sequence[Run], factors: Sequence[str] = FACTORS) -> list[Chain]:
    """What the model estimates by default: in a fraction every estimable chain (the alias chains
    of main effects and two-factor interactions, and the rest); in a full factorial the main
    effects and two-factor interactions, the higher orders pooled into the residual."""
    found = chains(runs, factors)
    if len(found) == len(runs) - 1 and any(len(c.words) > 1 for c in found):
        return found
    return [c for c in found if len(c.label) <= 2]


def lenth(estimates: Sequence[float]) -> tuple[float, float] | None:
    """Lenth's PSE and the 95 % margin of error (t with m/3 degrees of freedom)."""
    absolute = [abs(e) for e in estimates]
    if len(absolute) < 3:
        return None
    s0 = 1.5 * statistics.median(absolute)
    trimmed = [a for a in absolute if a < 2.5 * s0]
    if not trimmed:
        return None
    pse = 1.5 * statistics.median(trimmed)
    return pse, float(stats.t.ppf(1 - ALPHA / 2, len(absolute) / 3)) * pse


def analyse(
    runs: Sequence[Run],
    observations: Sequence[Sequence[float]],
    *,
    response: str = "Y",
    terms: Sequence[Chain] | None = None,
    factors: Sequence[str] = FACTORS,
) -> Analysis:
    """Effects and ANOVA for a balanced design: `observations[k]` are run k's replicates, the
    same number for every run. The model's and the residual sums of squares add up to the total."""
    if len(observations) != len(runs) or not runs:
        raise DesignError("one list of replicates for each run")
    replicates = len(observations[0])
    if replicates < 1 or any(len(o) != replicates for o in observations):
        raise DesignError("every run has the same number of replicates")
    values = [float(y) for o in observations for y in o]
    if not all(math.isfinite(y) for y in values):
        raise DesignError("responses are finite numbers")
    check_design(runs, factors)
    terms = list(default_terms(runs, factors) if terms is None else terms)
    n = len(values)
    grand = math.fsum(values) / n
    total_ss = math.fsum((y - grand) ** 2 for y in values)
    sums = [math.fsum(o) for o in observations]
    means = [s / replicates for s in sums]
    pure_ss = math.fsum((y - means[k]) ** 2 for k, o in enumerate(observations) for y in o)
    pure_df = len(runs) * (replicates - 1)
    raw: list[tuple[Chain, float, float]] = []
    columns = [column(runs, chain.label) for chain in terms]
    for chain, x_column in zip(terms, columns):
        contrast = math.fsum(x * s for x, s in zip(x_column, sums))
        raw.append((chain, contrast / (n / 2), contrast**2 / n))
    model_ss = math.fsum(ss for _, _, ss in raw)
    residual_df = n - 1 - len(terms)
    if residual_df < 0:
        raise DesignError("more terms than degrees of freedom")
    # The residual from the fitted values themselves, not total minus model: no cancellation
    # between two large sums. The two agree (the columns are orthogonal) up to rounding.
    fitted = [
        grand + math.fsum(estimate / 2 * x for (chain, estimate, _), x in zip(raw, (run_x[k] for run_x in columns)))
        for k in range(len(runs))
    ]
    residual_ss = math.fsum((y - fitted[k]) ** 2 for k, o in enumerate(observations) for y in o)
    # A residual within rounding of zero (replicates that agree exactly and a saturated model)
    # estimates no error: F would be 0/0, or huge by accident. Lenth's PSE stands in, as with no
    # replicates. Rounding of a fitted value is a few ulps of the largest response.
    if residual_ss <= n * (64 * sys.float_info.epsilon * max(abs(y) for y in values)) ** 2:
        residual_ss = 0.0
    mse = residual_ss / residual_df if residual_df > 0 and residual_ss > 0 else None
    effects = []
    for chain, estimate, ss in raw:
        if mse is not None and mse > 0:
            f = ss / mse
            p = float(stats.f.sf(f, 1, residual_df))
        else:
            f = p = None
        effects.append(Effect(chain, estimate, ss, f, p))
    found_lenth = lenth([e.estimate for e in effects]) if mse is None else None

    def mean_where(condition) -> float:
        chosen = [means[k] for k, run in enumerate(runs) if condition(run)]
        return math.fsum(chosen) / len(chosen)

    main = {f: (mean_where(lambda r, f=f: r[f] < 0), mean_where(lambda r, f=f: r[f] > 0)) for f in factors}
    pairs = {}
    for a, b in itertools.combinations(factors, 2):
        pairs[a + b] = tuple(
            mean_where(lambda r, a=a, b=b, la=la, lb=lb: r[a] == la and r[b] == lb) for lb in (-1, 1) for la in (-1, 1)
        )
    return Analysis(
        response=response,
        replicates=replicates,
        effects=tuple(effects),
        model_ss=model_ss,
        residual_ss=residual_ss,
        residual_df=residual_df,
        pure_error_ss=pure_ss,
        pure_error_df=pure_df,
        total_ss=total_ss,
        total_df=n - 1,
        grand_mean=grand,
        lenth_pse=found_lenth[0] if found_lenth else None,
        lenth_me=found_lenth[1] if found_lenth else None,
        main_means=main,
        interaction_means=pairs,  # type: ignore[arg-type]
    )


def half_normal(effects: Sequence[Effect]) -> list[tuple[str, float, float]]:
    """(label, |effect|, half-normal quantile), smallest first: the plot's points."""
    ordered = sorted(effects, key=lambda e: (abs(e.estimate), e.label))
    m = len(ordered)
    return [
        (e.label, abs(e.estimate), float(stats.norm.ppf(0.5 + 0.5 * (i - 0.5) / m))) for i, e in enumerate(ordered, 1)
    ]


def pareto(effects: Sequence[Effect]) -> list[tuple[str, float]]:
    return [(e.label, abs(e.estimate)) for e in sorted(effects, key=lambda e: (-abs(e.estimate), e.label))]


# --- the files ------------------------------------------------------------------------------------


def _kind(name: str) -> list[dict[str, int]]:
    if name == "fraction":
        return fraction()
    if name == "full":
        return full()
    raise DesignError("the kind is fraction or full")


def alias_text(runs: Sequence[Run]) -> str:
    relation = defining_relation() if len(runs) < 2 ** len(FACTORS) else []
    lines = ["# Alias structure", ""]
    if relation:
        lines += [f"- Defining relation: I = {' = '.join(relation)}", f"- Resolution: {resolution(relation)}", ""]
    else:
        lines += ["- Full factorial: no aliases.", ""]
    lines += ["| contrast | aliases |", "|---|---|"]
    for chain in chains(runs):
        if len(chain.label) <= 2:
            lines.append(f"| {chain.label} | {' = '.join(chain.words[1:]) or '-'} |")
    lines += ["", "| factor | levels (- / +) |", "|---|---|", *[f"| {f} | {NAMES[f]} |" for f in FACTORS]]
    return "\n".join(lines) + "\n"


def write_design(runs: Sequence[Run], out: Path, base: Path | None = None) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written = [out / "design.csv", out / "aliases.md"]
    with written[0].open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["run", *FACTORS])
        for k, run in enumerate(runs, 1):
            writer.writerow([k, *(run[f] for f in FACTORS)])
    written[1].write_text(alias_text(runs), encoding="utf-8", newline="\n")
    if base is not None:
        data = yaml.safe_load(base.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise DesignError(f"{base}: a configuration mapping is expected")
        for k, run in enumerate(runs, 1):
            parameters = dict(data.get("parameters") or {})
            parameters.update({"doe_run": k, **{f"doe_{f.lower()}": run[f] for f in FACTORS}})
            target = out / f"run-{k:02d}.yaml"
            target.write_text(yaml.safe_dump({**data, "parameters": parameters}, sort_keys=False), encoding="utf-8", newline="\n")
            written.append(target)
    return written


def read_responses(path: Path, response: str, runs: int) -> list[list[float]]:
    """`run` (1..runs), `replicate` and the response's column; every run with the same replicates."""
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise DesignError(f"{path}: cannot be read ({type(error).__name__})") from None
    found: dict[int, dict[int, float]] = {}
    for n, row in enumerate(rows, 2):
        try:
            run, replicate, value = int(row["run"]), int(row["replicate"]), float(row[response])
        except (KeyError, TypeError, ValueError):
            raise DesignError(f"{path}:{n}: run, replicate and {response} are numbers") from None
        if not 1 <= run <= runs or not math.isfinite(value):
            raise DesignError(f"{path}:{n}: run 1..{runs} and a finite response")
        if replicate in found.setdefault(run, {}):
            raise DesignError(f"{path}:{n}: run {run} replicate {replicate} twice")
        found[run][replicate] = value
    if set(found) != set(range(1, runs + 1)):
        raise DesignError(f"{path}: every run 1..{runs} needs its responses")
    return [[found[k][r] for r in sorted(found[k])] for k in range(1, runs + 1)]


def _number(value: float | None, digits: int = 4) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def report(analysis: Analysis) -> str:
    a = analysis
    lines = [
        f"# DOE analysis: {a.response}",
        "",
        f"- Replicates per run: {a.replicates}; grand mean {_number(a.grand_mean)}.",
        f"- Sums of squares: model {_number(a.model_ss)} + residual {_number(a.residual_ss)} = total {_number(a.total_ss)}.",
    ]
    if a.lenth_me is not None:
        lines.append(f"- No error degrees of freedom: Lenth PSE {_number(a.lenth_pse)}, margin of error {_number(a.lenth_me)}.")
    lines += ["", "## ANOVA", "", "| term (aliases) | effect | SS | df | F | p |", "|---|---|---|---|---|---|"]
    for e in a.effects:
        lines.append(f"| {e.chain.text()} | {_number(e.estimate)} | {_number(e.ss)} | 1 | {_number(e.f, 2)} | {_number(e.p)} |")
    lines.append(f"| residual | | {_number(a.residual_ss)} | {a.residual_df} | | |")
    if a.pure_error_df:
        lines.append(f"| (pure error) | | {_number(a.pure_error_ss)} | {a.pure_error_df} | | |")
    lines.append(f"| total | | {_number(a.total_ss)} | {a.total_df} | | |")
    significant = a.significant()
    if all(e.p is None for e in a.effects) and a.lenth_me is None:
        lines += ["", "No error estimate (the residual is zero and Lenth's PSE is zero): significance is not judged."]
    else:
        lines += ["", f"Significant (alpha {ALPHA}): {', '.join(e.chain.text() for e in significant) or 'none'}."]
    lines += ["", "## Main effects (mean at - / +)", "", "| factor | - | + |", "|---|---|---|"]
    for f, (low, high) in a.main_means.items():
        lines.append(f"| {f} {NAMES.get(f, '')} | {_number(low)} | {_number(high)} |")
    lines += ["", "## Two-factor means (--, +-, -+, ++)", "", "| pair | -- | +- | -+ | ++ |", "|---|---|---|---|---|"]
    for pair, cells in a.interaction_means.items():
        lines.append(f"| {pair} | " + " | ".join(_number(c) for c in cells) + " |")
    lines += ["", "## Half-normal plot data", "", "| term | abs effect | quantile |", "|---|---|---|"]
    lines += [f"| {label} | {_number(v)} | {_number(q)} |" for label, v, q in half_normal(a.effects)]
    return "\n".join(lines) + "\n"


# --- charts (static SVG: one series, labelled axes, no colour needed to read them) ----------------

INK, MUTED, MARK, SURFACE = "#1f2328", "#59636e", "#3b6fb6", "#ffffff"


def _svg(width: int, height: int, body: list[str], title: str) -> str:
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" font-family="system-ui, sans-serif">',
        f"<title>{_escape(title)}</title>",
        f'<rect width="{width}" height="{height}" fill="{SURFACE}"/>',
        f'<text x="16" y="24" font-size="15" fill="{INK}" font-weight="600">{_escape(title)}</text>',
        *body,
        "</svg>",
        "",
    ])


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def pareto_svg(analysis: Analysis) -> str:
    bars = pareto(analysis.effects)
    width, row, left, top = 640, 22, 120, 44
    height = top + row * len(bars) + 40
    largest = max([v for _, v in bars] + [analysis.lenth_me or 0.0, 1e-12])
    scale = (width - left - 60) / largest
    body = []
    for n, (label, value) in enumerate(bars):
        y = top + n * row
        body.append(f'<text x="{left - 8}" y="{y + 14}" font-size="12" fill="{INK}" text-anchor="end">{_escape(label)}</text>')
        body.append(f'<rect x="{left}" y="{y + 3}" width="{max(value * scale, 1):.1f}" height="{row - 6}" rx="2" fill="{MARK}"/>')
        body.append(f'<text x="{left + value * scale + 6:.1f}" y="{y + 14}" font-size="11" fill="{MUTED}">{value:.3g}</text>')
    if analysis.lenth_me is not None:
        x = left + analysis.lenth_me * scale
        body.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{height - 36}" stroke="{INK}" stroke-dasharray="4 3"/>')
        body.append(f'<text x="{x:.1f}" y="{height - 22}" font-size="11" fill="{MUTED}" text-anchor="middle">Lenth ME</text>')
    body.append(f'<text x="{left}" y="{height - 6}" font-size="11" fill="{MUTED}">|effect| on {_escape(analysis.response)}</text>')
    return _svg(width, height, body, f"Pareto of effects: {analysis.response}")


def half_normal_svg(analysis: Analysis) -> str:
    points = half_normal(analysis.effects)
    width, height, left, bottom, top, right = 640, 420, 60, 50, 44, 30
    xmax = max([v for _, v, _ in points] + [1e-12])
    ymax = max([q for _, _, q in points] + [1e-12])

    def at(v: float, q: float) -> tuple[float, float]:
        return left + v / xmax * (width - left - right), height - bottom - q / ymax * (height - top - bottom)

    body = [
        f'<line x1="{left}" y1="{height - bottom}" x2="{width - right}" y2="{height - bottom}" stroke="{MUTED}"/>',
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{height - bottom}" stroke="{MUTED}"/>',
        f'<text x="{(width + left) / 2:.0f}" y="{height - 14}" font-size="11" fill="{MUTED}" text-anchor="middle">|effect|</text>',
        f'<text x="14" y="{(height) / 2:.0f}" font-size="11" fill="{MUTED}" transform="rotate(-90 14 {height / 2:.0f})" text-anchor="middle">half-normal quantile</text>',
    ]
    significant = {e.label for e in analysis.significant()}
    for label, v, q in points:
        x, y = at(v, q)
        body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{MARK}" stroke="{SURFACE}" stroke-width="2"/>')
        if label in significant or (label, v, q) == points[-1]:
            body.append(f'<text x="{x + 7:.1f}" y="{y + 4:.1f}" font-size="11" fill="{INK}">{_escape(label)}</text>')
    return _svg(width, height, body, f"Half-normal plot: {analysis.response}")


def main_effects_svg(analysis: Analysis) -> str:
    panels = list(analysis.main_means.items())
    width, height, top, bottom = 160 * len(panels) + 40, 260, 44, 40
    values = [v for pair in analysis.main_means.values() for v in pair]
    low, high = min(values), max(values)
    span = high - low or 1.0

    def y(v: float) -> float:
        return height - bottom - (v - low) / span * (height - top - bottom - 10)

    body = []
    for n, (factor, (minus, plus)) in enumerate(panels):
        x0 = 40 + n * 160
        body.append(f'<line x1="{x0}" y1="{height - bottom}" x2="{x0 + 120}" y2="{height - bottom}" stroke="{MUTED}"/>')
        body.append(f'<polyline points="{x0 + 20},{y(minus):.1f} {x0 + 100},{y(plus):.1f}" fill="none" stroke="{MARK}" stroke-width="2"/>')
        for x, v in ((x0 + 20, minus), (x0 + 100, plus)):
            body.append(f'<circle cx="{x}" cy="{y(v):.1f}" r="4" fill="{MARK}" stroke="{SURFACE}" stroke-width="2"/>')
            body.append(f'<text x="{x}" y="{y(v) - 9:.1f}" font-size="10" fill="{MUTED}" text-anchor="middle">{v:.3g}</text>')
        body.append(f'<text x="{x0 + 20}" y="{height - bottom + 14}" font-size="11" fill="{MUTED}" text-anchor="middle">-</text>')
        body.append(f'<text x="{x0 + 100}" y="{height - bottom + 14}" font-size="11" fill="{MUTED}" text-anchor="middle">+</text>')
        body.append(f'<text x="{x0 + 60}" y="{height - 8}" font-size="12" fill="{INK}" text-anchor="middle">{factor}</text>')
    return _svg(width, height, body, f"Main effects: {analysis.response}")


def interaction_svg(analysis: Analysis) -> str:
    """One panel per pair AB (EVL-062): the response's mean against A, one line for each level of
    B. Parallel lines, no interaction; the B lines are told apart by their dash and their end
    labels, not by color alone."""
    pairs = list(analysis.interaction_means.items())
    columns = 5
    rows = max(1, math.ceil(len(pairs) / columns))
    cell_w, cell_h, top = 170, 170, 44
    width, height = 40 + columns * cell_w, top + rows * cell_h + 10
    values = [v for cell in analysis.interaction_means.values() for v in cell] or [0.0]
    low, high = min(values), max(values)
    span = high - low or 1.0
    body = []
    for n, (pair, (mm, pm, mp, pp)) in enumerate(pairs):
        first, second = pair[0], pair[1:]
        x0, y0 = 40 + (n % columns) * cell_w, top + (n // columns) * cell_h
        base = y0 + cell_h - 40

        def y(v: float, base: float = base) -> float:
            return base - (v - low) / span * (cell_h - 70)

        body.append(f'<line x1="{x0}" y1="{base}" x2="{x0 + 120}" y2="{base}" stroke="{MUTED}"/>')
        # End labels at least 12 px apart: lines that meet at A+ would print one over the other.
        gap = y(pm) - y(pp)
        nudge = (12 - abs(gap)) / 2 if abs(gap) < 12 else 0.0
        shift = {"-": nudge if gap >= 0 else -nudge, "+": -nudge if gap >= 0 else nudge}
        for (minus, plus), dash, stroke, tag in (((mm, pm), ' stroke-dasharray="5 3"', MUTED, "-"), ((mp, pp), "", MARK, "+")):
            body.append(f'<polyline points="{x0 + 15},{y(minus):.1f} {x0 + 95},{y(plus):.1f}" fill="none" '
                        f'stroke="{stroke}" stroke-width="2"{dash}/>')
            for x, v in ((x0 + 15, minus), (x0 + 95, plus)):
                body.append(f'<circle cx="{x}" cy="{y(v):.1f}" r="4" fill="{stroke}" stroke="{SURFACE}" stroke-width="2"/>')
            body.append(f'<text x="{x0 + 101}" y="{y(plus) + 4 + shift[tag]:.1f}" font-size="10" fill="{INK}">{_escape(second)}{tag}</text>')
        body.append(f'<text x="{x0 + 15}" y="{base + 14}" font-size="11" fill="{MUTED}" text-anchor="middle">-</text>')
        body.append(f'<text x="{x0 + 95}" y="{base + 14}" font-size="11" fill="{MUTED}" text-anchor="middle">+</text>')
        body.append(f'<text x="{x0 + 55}" y="{base + 30}" font-size="12" fill="{INK}" text-anchor="middle">'
                    f'{_escape(first)} × {_escape(second)}</text>')
    return _svg(width, height, body, f"Interactions: {analysis.response}")


def write_analysis(analysis: Analysis, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in analysis.response)
    files = {
        out / f"{name}.md": report(analysis),
        out / f"{name}-pareto.svg": pareto_svg(analysis),
        out / f"{name}-half-normal.svg": half_normal_svg(analysis),
        out / f"{name}-main-effects.svg": main_effects_svg(analysis),
        out / f"{name}-interactions.svg": interaction_svg(analysis),
    }
    for path, text in files.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    return list(files)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The DOE of Spec 06 section 8.")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("design", help="write the run matrix, the aliases and the run configurations")
    make.add_argument("--kind", choices=("fraction", "full"), default="fraction")
    make.add_argument("--out", type=Path, required=True)
    make.add_argument("--base", type=Path, help="a runner configuration each run's parameters are added to")
    study = commands.add_parser("analyse", help="analyse one response")
    study.add_argument("--kind", choices=("fraction", "full"), default="fraction")
    study.add_argument("--responses", type=Path, required=True)
    study.add_argument("--response", required=True)
    study.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        runs = _kind(args.kind)
        if args.command == "design":
            written = write_design(runs, args.out, args.base)
        else:
            observations = read_responses(args.responses, args.response, len(runs))
            written = write_analysis(analyse(runs, observations, response=args.response), args.out)
    except (OSError, yaml.YAMLError, DesignError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
