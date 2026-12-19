"""Design of experiments for the RAG configuration (Spec 06 section 8: EVL-060, EVL-061, EVL-062).

Six two-level factors (A chunking, B search, C reranker, D top_k, E Turkish tolerance, F prompt).
Generation responses are measured on the 2^(6-2) resolution IV fraction: 16 runs, generators
E = ABC and F = BCD, so the defining relation is I = ABCE = BCDF = ADEF and no main effect is
aliased with a two-factor interaction. Retrieval responses need no LLM and are measured on the
full 2^6 factorial (64 runs).

    python -m eval.doe design [--full]                 # the run matrix
    python -m eval.doe aliases                         # the alias structure of the fraction
    python -m eval.doe configs BASE.yaml OUT_DIR [--full]   # one runner config per run
    python -m eval.doe analyze RESULTS.csv RESPONSE OUT_DIR [--full]

Analysis: every estimable effect (an alias chain is named by its shortest words), the ANOVA
with pure error from the replicates, Lenth's pseudo standard error when there are none, the
half-normal plot and the Pareto chart of effects, and the main-effect and interaction plots.
Everything here is exact arithmetic on +-1 columns; the F and t tails come from the regularized
incomplete beta function, so no numeric library is needed.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import math
import statistics
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

LETTERS = "ABCDEF"
_ZERO = 1e-12  # an effect this small relative to the largest is rounding, not signal


@dataclass(frozen=True)
class Factor:
    letter: str
    name: str  # the runner parameter it sets
    low: object
    high: object
    label: str


# Spec 06 section 8, the factor table.
FACTORS: tuple[Factor, ...] = (
    Factor("A", "chunking", "fixed_512", "article", "Chunking: fixed 512 tokens / article-based"),
    Factor("B", "search", "vector", "hybrid_rrf", "Search: vector only / hybrid RRF (3 arms)"),
    Factor("C", "reranker", False, True, "Reranker: off / on"),
    Factor("D", "top_k", 4, 8, "top_k: 4 / 8"),
    Factor("E", "turkish_tolerance", False, True, "Turkish tolerance (folding + spelling): off / on"),
    Factor("F", "prompt", "v1", "v2", "Prompt: v1 (detailed rules) / v2 (short rules)"),
)
GENERATORS: dict[str, str] = {"E": "ABC", "F": "BCD"}

Run = dict[str, int]  # letter -> -1 / +1


class DoeError(ValueError):
    """Results that cannot be analysed: the message says why."""


# --- the designs -----------------------------------------------------------------------------------


def full_factorial(letters: str = LETTERS) -> list[Run]:
    """Every combination in standard (Yates) order: the first letter changes fastest."""
    runs = []
    for index in range(2 ** len(letters)):
        runs.append({letter: 1 if index >> bit & 1 else -1 for bit, letter in enumerate(letters)})
    return runs


def fractional(generators: Mapping[str, str] = GENERATORS, letters: str = LETTERS) -> list[Run]:
    """The base factors in full factorial, each generated factor the product of its word."""
    base = "".join(letter for letter in letters if letter not in generators)
    runs = full_factorial(base)
    for run in runs:
        for letter, word in generators.items():
            run[letter] = math.prod(run[w] for w in word)
    return [{letter: run[letter] for letter in letters} for run in runs]


def _word(letters: Iterable[str]) -> str:
    return "".join(sorted(set(letters)))


def _times(a: str, b: str) -> str:
    """The product of two effect words: squared letters cancel."""
    return _word(set(a) ^ set(b))


def defining_relation(generators: Mapping[str, str] = GENERATORS) -> list[str]:
    """Every word equal to I: the generators' words and all their products."""
    words = [_word(word + letter) for letter, word in generators.items()]
    relation: set[str] = set()
    for size in range(1, len(words) + 1):
        for combo in itertools.combinations(words, size):
            product = ""
            for word in combo:
                product = _times(product, word)
            relation.add(product)
    return sorted(relation, key=lambda w: (len(w), w))


def resolution(generators: Mapping[str, str] = GENERATORS) -> int:
    return min(len(word) for word in defining_relation(generators))


def aliases(term: str, generators: Mapping[str, str] = GENERATORS) -> list[str]:
    """The words estimated together with `term` (itself first)."""
    found = {_word(term)} | {_times(term, word) for word in defining_relation(generators)}
    return sorted(found, key=lambda w: (w != _word(term), len(w), w))


def column(runs: Sequence[Run], term: str) -> list[int]:
    return [math.prod(run[letter] for letter in term) for run in runs]


@dataclass(frozen=True)
class Chain:
    """One estimable column: its name (the shortest word, main effects first) and its aliases."""

    name: str
    words: tuple[str, ...]


def chains(runs: Sequence[Run], letters: str = LETTERS, max_order: int | None = None) -> list[Chain]:
    """The distinct contrast columns of the design among all words up to `max_order` letters (all
    of them by default), each with every word that shares it. With every word, the chains of a
    2^k design with n runs are its n - 1 contrasts, so their sums of squares add up to the
    treatment sum of squares. In a full factorial every chain is one word."""
    max_order = len(letters) if max_order is None else max_order
    groups: dict[tuple[int, ...], list[str]] = {}
    for order in range(1, max_order + 1):
        for combo in itertools.combinations(letters, order):
            word = "".join(combo)
            groups.setdefault(tuple(column(runs, word)), []).append(word)
    identity = tuple(1 for _ in runs)  # a word of the defining relation estimates nothing
    out = [Chain(words[0], tuple(words)) for col, words in groups.items() if col != identity]
    return sorted(out, key=lambda c: (len(c.name), c.name))


# --- configurations for the runner ----------------------------------------------------------------


def level(factor: Factor, sign: int) -> object:
    return factor.high if sign > 0 else factor.low


def run_parameters(run: Run) -> dict[str, object]:
    return {f.name: level(f, run[f.letter]) for f in FACTORS}


def write_configs(base: Path, out: Path, runs: Sequence[Run]) -> list[Path]:
    """One runner configuration per run: the base with the run's factor levels as parameters
    (and `doe_run`), written as `run-NN.yaml`. The base's own parameters are kept."""
    data = yaml.safe_load(base.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise DoeError(f"{base}: a configuration is a mapping")
    extra = data.get("parameters") or {}
    if not isinstance(extra, dict):
        raise DoeError(f"{base}: parameters is a mapping")
    # Files left from another design would be run with it: the folder starts empty.
    if out.exists() and any(out.iterdir()):
        raise DoeError(f"{out}: the output folder is not empty")
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for number, run in enumerate(runs, 1):
        config = dict(data)
        config["parameters"] = {**extra, **run_parameters(run), "doe_run": number}
        path = out / f"run-{number:02d}.yaml"
        path.write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8")
        paths.append(path)
    return paths


# --- distributions (regularized incomplete beta, Numerical Recipes 6.4) --------------------------


def _betacf(a: float, b: float, x: float) -> float:
    tiny, eps = 1e-300, 3e-16
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 1000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """I_x(a, b), the regularized incomplete beta function."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1) / (a + b + 2):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def f_sf(f: float, d1: float, d2: float) -> float:
    """P(F > f) for an F(d1, d2) variable."""
    if f <= 0:
        return 1.0
    return betainc(d2 / 2, d1 / 2, d2 / (d2 + d1 * f))


def t_sf2(t: float, df: float) -> float:
    """P(|T| > t) for a Student t variable."""
    return betainc(df / 2, 0.5, df / (df + t * t))


def t_quantile(p: float, df: float) -> float:
    """The t value with P(T <= t) = p (p > 0.5), by bisection on the two-sided tail."""
    tail = 2 * (1 - p)
    low, high = 0.0, 1e6
    for _ in range(200):
        mid = (low + high) / 2
        if t_sf2(mid, df) > tail:
            low = mid
        else:
            high = mid
    return (low + high) / 2


# --- analysis --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Effect:
    term: str  # the chain's name
    aliases: tuple[str, ...]
    effect: float  # mean at + minus mean at -
    sum_of_squares: float
    f: float | None = None
    p: float | None = None
    significant: bool | None = None


@dataclass(frozen=True)
class Analysis:
    response: str
    runs: int
    replicates: int
    mean: float
    effects: tuple[Effect, ...]
    total_ss: float
    error_ss: float | None  # pure error from the replicates; None when unreplicated
    error_df: int
    lenth_pse: float | None  # Lenth's pseudo standard error (unreplicated designs)
    lenth_me: float | None  # its margin of error at 5 %


def _match(runs: Sequence[Run], results: Sequence[tuple[Run, float]]) -> list[list[float]]:
    """The responses of each design run, in design order; every run must have the same count."""
    index = {tuple(run[letter] for letter in LETTERS): i for i, run in enumerate(runs)}
    cells: list[list[float]] = [[] for _ in runs]
    for run, value in results:
        key = tuple(run.get(letter, 0) for letter in LETTERS)
        if key not in index:
            raise DoeError(f"a result for a run that is not in the design: {key}")
        if not math.isfinite(value):
            raise DoeError(f"a response that is not a finite number at run {key}")
        cells[index[key]].append(value)
    counts = {len(cell) for cell in cells}
    if counts == {0} or 0 in counts:
        raise DoeError("every run of the design needs a response")
    if len(counts) != 1:
        raise DoeError(f"every run needs the same number of replicates, got {sorted(counts)}")
    return cells


def analyze(runs: Sequence[Run], results: Sequence[tuple[Run, float]], response: str = "y") -> Analysis:
    """Effects of every estimable chain, with the ANOVA when the runs are replicated and Lenth's
    method when they are not."""
    cells = _match(runs, results)
    r = len(cells[0])
    means = [sum(cell) / r for cell in cells]
    n = len(runs)
    grand = sum(means) / n
    total_ss = sum((v - grand) ** 2 for cell in cells for v in cell)
    raw: list[tuple[Chain, float, float]] = []
    for chain in chains(runs):
        col = column(runs, chain.name)
        effect = 2 * sum(c * m for c, m in zip(col, means, strict=True)) / n
        raw.append((chain, effect, n * r * effect * effect / 4))
    error_ss = sum((v - sum(cell) / r) ** 2 for cell in cells for v in cell) if r > 1 else None
    error_df = n * (r - 1)
    effects: list[Effect] = []
    pse = me = None
    # Rounding leaves effects of about 1e-17 where the arithmetic says 0: below this they are 0.
    tiny = _ZERO * max([abs(e) for _, e, _ in raw] + [abs(grand), 1.0])
    raw = [(chain, effect if abs(effect) > tiny else 0.0, ss if abs(effect) > tiny else 0.0) for chain, effect, ss in raw]
    if error_ss is not None and error_df > 0:
        mse = error_ss / error_df
        for chain, effect, ss in raw:
            if mse > tiny * tiny:
                f = ss / mse
                p = f_sf(f, 1, error_df)
            else:  # the replicates agree exactly: an effect is either there or not
                f, p = (math.inf, 0.0) if ss > 0 else (0.0, 1.0)
            effects.append(Effect(chain.name, chain.words, effect, ss, f, p, p < 0.05))
    else:
        values = [abs(e) for _, e, _ in raw]
        s0 = 1.5 * statistics.median(values)
        trimmed = [v for v in values if v < 2.5 * s0]
        pse = 1.5 * statistics.median(trimmed) if trimmed else 0.0
        dof = len(values) / 3
        me = t_quantile(0.975, dof) * pse
        # PSE is 0 when most effects are exactly 0: then every effect that is not stands out.
        for chain, effect, ss in raw:
            effects.append(Effect(chain.name, chain.words, effect, ss, significant=abs(effect) > me))
    return Analysis(response, n, r, grand, tuple(effects), total_ss, error_ss, error_df, pse, me)


def half_normal(analysis: Analysis) -> list[tuple[str, float, float]]:
    """(term, |effect|, half-normal quantile) from the smallest effect to the largest."""
    ordered = sorted(analysis.effects, key=lambda e: abs(e.effect))
    m = len(ordered)
    normal = statistics.NormalDist()
    return [(e.term, abs(e.effect), normal.inv_cdf(0.5 + 0.5 * (i - 0.5) / m)) for i, e in enumerate(ordered, 1)]


def main_effect_means(runs: Sequence[Run], results: Sequence[tuple[Run, float]]) -> dict[str, tuple[float, float]]:
    """For each factor, the mean response at its - and + level."""
    cells = _match(runs, results)
    means = [sum(c) / len(c) for c in cells]
    out = {}
    for letter in LETTERS:
        low = [m for run, m in zip(runs, means, strict=True) if run[letter] < 0]
        high = [m for run, m in zip(runs, means, strict=True) if run[letter] > 0]
        out[letter] = (sum(low) / len(low), sum(high) / len(high))
    return out


def interaction_means(
    runs: Sequence[Run], results: Sequence[tuple[Run, float]], first: str, second: str
) -> dict[tuple[int, int], float]:
    """The mean response at each of the four level pairs of two factors."""
    cells = _match(runs, results)
    means = [sum(c) / len(c) for c in cells]
    out = {}
    for a, b in itertools.product((-1, 1), repeat=2):
        picked = [m for run, m in zip(runs, means, strict=True) if run[first] == a and run[second] == b]
        out[(a, b)] = sum(picked) / len(picked)
    return out


# --- reading and reporting -------------------------------------------------------------------------


def read_results(path: Path, response: str) -> list[tuple[Run, float]]:
    """A CSV with one column per factor letter (-1/+1, or the factor's low/high level) and one
    response column. A row whose response is empty is an error, never skipped."""
    try:
        return _read_results(path, response)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise DoeError(f"{path}: not a UTF-8 CSV ({exc.__class__.__name__})") from None


def _read_results(path: Path, response: str) -> list[tuple[Run, float]]:
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in (*LETTERS, response) if c not in (reader.fieldnames or [])]
        if missing:
            raise DoeError(f"{path}: missing columns {missing}")
        for number, row in enumerate(reader, 2):
            run = {}
            for factor in FACTORS:
                cell = (row[factor.letter] or "").strip()
                if cell in ("-1", "-", str(factor.low)):
                    run[factor.letter] = -1
                elif cell in ("1", "+1", "+", str(factor.high)):
                    run[factor.letter] = 1
                else:
                    raise DoeError(f"{path}:{number}: {factor.letter} is {cell!r}, not a level")
            try:
                value = float(row[response])
            except (TypeError, ValueError):
                raise DoeError(f"{path}:{number}: {response} is {row[response]!r}, not a number") from None
            rows.append((run, value))
    return rows


def _fmt(value: float | None, digits: int = 4) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def report(analysis: Analysis, *, design: str) -> str:
    lines = [
        f"# DOE analysis: {analysis.response}",
        "",
        f"- Design: {design}, {analysis.runs} runs x {analysis.replicates} replicates",
        f"- Grand mean: {_fmt(analysis.mean)}",
    ]
    if analysis.error_ss is not None:
        lines.append(f"- Pure error: SS {_fmt(analysis.error_ss)} on {analysis.error_df} df")
    else:
        lines.append(f"- Unreplicated: Lenth PSE {_fmt(analysis.lenth_pse)}, margin of error (5 %) {_fmt(analysis.lenth_me)}")
    lines += ["", "| Term | Aliases | Effect | SS | F | p | Significant |", "|---|---|---|---|---|---|---|"]
    for e in sorted(analysis.effects, key=lambda e: -abs(e.effect)):
        mark = {True: "yes", False: "no", None: "—"}[e.significant]
        lines.append(
            f"| {e.term} | {' = '.join(e.aliases[1:]) or '—'} | {_fmt(e.effect)} | {_fmt(e.sum_of_squares)} | "
            f"{_fmt(e.f, 2)} | {_fmt(e.p)} | {mark} |"
        )
    lines += ["", "![Pareto chart of effects](pareto.svg)", "", "![Half-normal plot](half_normal.svg)", ""]
    return "\n".join(lines)


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_INK, _MUTED, _GRID, _BAR = "#1f1f1f", "#6b6b6b", "#e3e3e3", "#257de0"
_NAMED = 5  # effects named on the half-normal plot when none is flagged significant


def pareto_svg(analysis: Analysis) -> str:
    """|effect| per term, largest first; the margin of error (Lenth) or the 5 % line as a rule."""
    ordered = sorted(analysis.effects, key=lambda e: -abs(e.effect))
    top = max([abs(e.effect) for e in ordered] + [analysis.lenth_me or 0.0, 1e-12])
    label_w, plot_w, row_h, head = 70, 380, 20, 28
    height = head + row_h * max(len(ordered), 1) + 26
    width = label_w + plot_w + 80
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'font-family="system-ui, sans-serif" font-size="12" role="img" aria-labelledby="t">',
        f'<title id="t">Pareto chart of absolute effects: {_esc(analysis.response)}</title>',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
    ]
    for row, e in enumerate(ordered):
        y = head + row * row_h
        w = abs(e.effect) / top * plot_w
        parts.append(f'<text x="{label_w - 8}" y="{y + 12}" fill="{_INK}" text-anchor="end">{_esc(e.term)}</text>')
        if w > 0:
            parts.append(f'<rect x="{label_w}" y="{y + 3}" width="{w:.1f}" height="12" rx="2" fill="{_BAR}"/>')
        parts.append(f'<text x="{label_w + w + 6:.1f}" y="{y + 12}" fill="{_INK}">{abs(e.effect):.3g}</text>')
    if analysis.lenth_me:
        x = label_w + analysis.lenth_me / top * plot_w
        parts.append(f'<line x1="{x:.1f}" y1="{head - 6}" x2="{x:.1f}" y2="{height - 22}" stroke="{_MUTED}" stroke-width="1.5" stroke-dasharray="4 3"/>')
        parts.append(f'<text x="{x:.1f}" y="{head - 10}" fill="{_MUTED}" text-anchor="middle">ME</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def half_normal_svg(analysis: Analysis) -> str:
    points = half_normal(analysis)
    width, height, pad = 480, 340, 44
    xmax = max([p[1] for p in points] + [1e-12])
    ymax = max([p[2] for p in points] + [1e-12])
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'font-family="system-ui, sans-serif" font-size="12" role="img" aria-labelledby="t">',
        f'<title id="t">Half-normal plot of absolute effects: {_esc(analysis.response)}</title>',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<line x1="{pad}" y1="{height - pad}" x2="{width - 16}" y2="{height - pad}" stroke="{_GRID}"/>',
        f'<line x1="{pad}" y1="16" x2="{pad}" y2="{height - pad}" stroke="{_GRID}"/>',
        f'<text x="{(width + pad) / 2}" y="{height - 10}" fill="{_MUTED}" text-anchor="middle">|effect|</text>',
        f'<text x="14" y="{height / 2}" fill="{_MUTED}" transform="rotate(-90 14 {height / 2})" text-anchor="middle">half-normal quantile</text>',
    ]
    # Only the effects that stand out are named: the small ones sit on the line and would overlap.
    flagged = {e.term for e in analysis.effects if e.significant}
    named = flagged | {term for term, _, _ in points[-_NAMED:]} if not flagged else flagged
    for term, value, q in points:
        x = pad + value / xmax * (width - pad - 30)
        y = height - pad - q / ymax * (height - pad - 30)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{_BAR}" stroke="#ffffff" stroke-width="2"/>')
        if term in named:
            parts.append(f'<text x="{x + 7:.1f}" y="{y + 4:.1f}" fill="{_INK}">{_esc(term)}</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


_SECOND = "#e07b25"  # the second level of the trace factor in an interaction plot


def _panel_scale(values: Sequence[float]) -> tuple[float, float]:
    low, high = min(values), max(values)
    if high - low < 1e-12:
        low, high = low - 0.5, high + 0.5
    pad = (high - low) * 0.08
    return low - pad, high + pad


def main_effects_svg(means: Mapping[str, tuple[float, float]], response: str) -> str:
    """One panel per factor on a shared y scale: the mean response at its - and + level."""
    panel, gap, top, bottom, left = 96, 14, 30, 40, 56
    height = 220
    width = left + len(means) * (panel + gap)
    low, high = _panel_scale([v for pair in means.values() for v in pair])

    def y(v: float) -> float:
        return top + (high - v) / (high - low) * (height - top - bottom)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'font-family="system-ui, sans-serif" font-size="12" role="img" aria-labelledby="t">',
        f'<title id="t">Main effects on {_esc(response)}: mean at each factor level</title>',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{left - 8}" y="{y(high) + 4:.1f}" fill="{_MUTED}" text-anchor="end">{high:.3g}</text>',
        f'<text x="{left - 8}" y="{y(low) + 4:.1f}" fill="{_MUTED}" text-anchor="end">{low:.3g}</text>',
    ]
    for i, (letter, (minus, plus)) in enumerate(means.items()):
        x0 = left + i * (panel + gap) + 16
        x1 = x0 + panel - 32
        parts.append(f'<line x1="{x0 - 10}" y1="{height - bottom}" x2="{x1 + 10}" y2="{height - bottom}" stroke="{_GRID}"/>')
        parts.append(f'<line x1="{x0:.1f}" y1="{y(minus):.1f}" x2="{x1:.1f}" y2="{y(plus):.1f}" stroke="{_BAR}" stroke-width="2"/>')
        for x, v in ((x0, minus), (x1, plus)):
            parts.append(f'<circle cx="{x:.1f}" cy="{y(v):.1f}" r="4" fill="{_BAR}" stroke="#ffffff" stroke-width="2"/>')
        parts.append(f'<text x="{x0}" y="{height - bottom + 16}" fill="{_MUTED}" text-anchor="middle">−</text>')
        parts.append(f'<text x="{x1}" y="{height - bottom + 16}" fill="{_MUTED}" text-anchor="middle">+</text>')
        parts.append(f'<text x="{(x0 + x1) / 2}" y="{height - 8}" fill="{_INK}" text-anchor="middle">{_esc(letter)}</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def interaction_svg(cells: Mapping[tuple[int, int], float], first: str, second: str, response: str) -> str:
    """The mean response over `first`'s levels, one line per level of `second`; parallel lines
    mean no interaction."""
    width, height, left, right, top, bottom = 360, 240, 56, 70, 24, 40
    low, high = _panel_scale(list(cells.values()))

    def y(v: float) -> float:
        return top + (high - v) / (high - low) * (height - top - bottom)

    x0, x1 = left + 20, width - right
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'font-family="system-ui, sans-serif" font-size="12" role="img" aria-labelledby="t">',
        f'<title id="t">Interaction {_esc(first)}{_esc(second)} on {_esc(response)}</title>',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<line x1="{left}" y1="{height - bottom}" x2="{width - right + 10}" y2="{height - bottom}" stroke="{_GRID}"/>',
        f'<text x="{left - 8}" y="{y(high) + 4:.1f}" fill="{_MUTED}" text-anchor="end">{high:.3g}</text>',
        f'<text x="{left - 8}" y="{y(low) + 4:.1f}" fill="{_MUTED}" text-anchor="end">{low:.3g}</text>',
        f'<text x="{x0}" y="{height - bottom + 16}" fill="{_MUTED}" text-anchor="middle">{_esc(first)} −</text>',
        f'<text x="{x1}" y="{height - bottom + 16}" fill="{_MUTED}" text-anchor="middle">{_esc(first)} +</text>',
    ]
    for level_sign, color, mark in ((-1, _BAR, "−"), (1, _SECOND, "+")):
        a, b = cells[(-1, level_sign)], cells[(1, level_sign)]
        parts.append(f'<line x1="{x0}" y1="{y(a):.1f}" x2="{x1}" y2="{y(b):.1f}" stroke="{color}" stroke-width="2"/>')
        for x, v in ((x0, a), (x1, b)):
            parts.append(f'<circle cx="{x}" cy="{y(v):.1f}" r="4" fill="{color}" stroke="#ffffff" stroke-width="2"/>')
        parts.append(f'<text x="{x1 + 8}" y="{y(b) + 4:.1f}" fill="{_INK}">{_esc(second)} {mark}</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def write_analysis(out: Path, runs: Sequence[Run], results: Sequence[tuple[Run, float]], analysis: Analysis, design: str) -> list[Path]:
    """report.md with every chart: Pareto, half-normal, main effects, and one interaction plot per
    significant two-factor chain (each of its two-letter words is the same column)."""
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "pareto.svg": pareto_svg(analysis),
        "half_normal.svg": half_normal_svg(analysis),
        "main_effects.svg": main_effects_svg(main_effect_means(runs, results), analysis.response),
    }
    for effect in analysis.effects:
        if effect.significant and len(effect.term) == 2:
            first, second = effect.term
            files[f"interaction_{effect.term}.svg"] = interaction_svg(
                interaction_means(runs, results, first, second), first, second, analysis.response
            )
    text = report(analysis, design=design) + "\n![Main effects](main_effects.svg)\n"
    for name in sorted(n for n in files if n.startswith("interaction_")):
        text += f"\n![Interaction {name[12:-4]}]({name})\n"
    files["report.md"] = text
    paths = []
    for name, body in files.items():
        (out / name).write_text(body, encoding="utf-8")
        paths.append(out / name)
    return paths


# --- command line ----------------------------------------------------------------------------------


def _design(full: bool) -> tuple[list[Run], str]:
    return (full_factorial(), "full 2^6") if full else (fractional(), "2^(6-2) resolution IV, E = ABC, F = BCD")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.doe", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("design", "aliases"):
        p = sub.add_parser(name)
        p.add_argument("--full", action="store_true")
    p = sub.add_parser("configs")
    p.add_argument("base", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--full", action="store_true")
    p = sub.add_parser("analyze")
    p.add_argument("results", type=Path)
    p.add_argument("response")
    p.add_argument("out", type=Path)
    p.add_argument("--full", action="store_true")
    args = parser.parse_args(argv)
    runs, name = _design(getattr(args, "full", False))
    try:
        if args.command == "design":
            print(",".join(["run", *LETTERS, *(f.name for f in FACTORS)]))
            for number, run in enumerate(runs, 1):
                params = run_parameters(run)
                print(",".join([str(number), *(f"{run[l]:+d}" for l in LETTERS), *(str(params[f.name]) for f in FACTORS)]))
        elif args.command == "aliases":
            if args.full:
                print("full factorial: no defining relation, every effect estimated on its own")
            else:
                print(f"I = {' = '.join(defining_relation())}  (resolution {resolution()})")
            for chain in chains(runs):
                print(" = ".join(chain.words))
        elif args.command == "configs":
            for path in write_configs(args.base, args.out, runs):
                print(path)
        else:
            results = read_results(args.results, args.response)
            analysis = analyze(runs, results, args.response)
            write_analysis(args.out, runs, results, analysis, name)
            print(args.out / "report.md")
    except (DoeError, OSError, yaml.YAMLError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
