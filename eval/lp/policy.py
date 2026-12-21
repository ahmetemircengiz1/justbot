"""From the LP's fractional routing to the deterministic policy file the backend reads (EVL-070,
RAG-081).

A class the LP sends wholly to one pipeline is a plain table entry. A class it splits becomes
confidence bands: the questions the classifier is least sure of go to the pipeline with the best
quality, and the thresholds are the confidence quantiles (from the dev set) that give each
pipeline its LP share. Without confidences for that class, the best-quality pipeline the LP uses
takes it all (the safe side, as RAG-082); the report then shows what that rounding costs and
which constraints, if any, the rule breaks.

Questions below the classifier's floor (0.5) take j2 whatever the policy says (RAG-082): the
bands only order the rest.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.rag.classify import POLICY_DIR, RoutingFileError, _path, load_policy
from app.services.rag.resilience import MIN_CONFIDENCE
from eval.lp.model import ATTACK, REFUSE, Params, Solution

ROUND = 4  # decimals of a threshold in the file


@dataclass(frozen=True)
class Rule:
    """The deterministic policy: `table[i]` is i's pipeline (the open band's when split) and
    `bands[i]` the rising (below, pipeline) rows of a split class."""

    table: Mapping[str, str]
    bands: Mapping[str, tuple[tuple[float | None, str], ...]]
    rounded: tuple[str, ...]  # classes split by the LP but rounded to one pipeline (no confidences)

    def shares(self, params: Params) -> dict[str, dict[str, float]]:
        """The share of each pipeline this rule gives a class, by the dev-set confidences (or
        wholly the table's pipeline)."""
        found: dict[str, dict[str, float]] = {}
        for i in params.classes:
            row = {j: 0.0 for j in params.pipelines}
            bands = self.bands.get(i)
            samples = [c for c in params.confidence.get(i, ()) if c >= MIN_CONFIDENCE]
            if not bands or not samples:
                row[self.table[i]] = 1.0
            else:
                for c in samples:
                    chosen = next(p for below, p in bands if below is None or c < below)
                    row[chosen] += 1 / len(samples)
            found[i] = row
        return found

    def signature(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """What the policy decides, without its thresholds: used to find where it changes."""
        return tuple(
            (i, tuple(p for _, p in self.bands[i]) if i in self.bands else (self.table[i],)) for i in sorted(self.table)
        )


def _quantile(sorted_values: Sequence[float], share: float) -> float:
    """The value below which `share` of the values lie (the lower one between two samples)."""
    position = share * len(sorted_values)
    index = min(len(sorted_values) - 1, max(0, round(position)))
    return sorted_values[index]


def to_rule(solution: Solution) -> Rule:
    params = solution.params
    table: dict[str, str] = {}
    bands: dict[str, tuple[tuple[float | None, str], ...]] = {}
    rounded: list[str] = []
    for i in params.classes:
        used = solution.used(i)
        if i == ATTACK:
            table[i] = REFUSE  # SEC-011, also fixed in the model
            continue
        if len(used) == 1:
            table[i] = next(iter(used))
            continue
        samples = [c for c in params.confidence.get(i, ()) if c >= MIN_CONFIDENCE]
        if not samples:
            table[i] = max(used, key=lambda j: (params.quality[i].get(j) or 0.0, j))
            rounded.append(i)
            continue
        # Least sure first, to the best quality; ties by name, so the order is fixed.
        order = sorted(used, key=lambda j: (-(params.quality[i].get(j) or 0.0), j))
        total = sum(used.values())
        rows: list[tuple[float | None, str]] = []
        cumulative, last = 0.0, MIN_CONFIDENCE
        for j in order[:-1]:
            cumulative += used[j] / total
            below = round(_quantile(samples, cumulative), ROUND)
            if last < below < 1:  # a band with no room left merges into the next one
                rows.append((below, j))
                last = below
        rows.append((None, order[-1]))
        if len(rows) == 1:  # every bound fell outside (0.5, 1): the safe side, as above
            table[i] = order[0]
            rounded.append(i)
            continue
        table[i] = order[-1]
        bands[i] = tuple(rows)
    return Rule(table, bands, tuple(rounded))


def to_json(rule: Rule, version: str) -> dict[str, Any]:
    data: dict[str, Any] = {"version": version, "table": dict(sorted(rule.table.items()))}
    if rule.bands:
        data["bands"] = {
            i: [{"below": b, "pipeline": p} if b is not None else {"pipeline": p} for b, p in rows]
            for i, rows in sorted(rule.bands.items())
        }
    return data


def write(rule: Rule, version: str, directory: Path = POLICY_DIR) -> Path:
    """Write `routing_policy.<version>.json` once (a version is never rewritten) and read it back
    with the backend's own loader, so a file the backend would refuse is never left behind."""
    target = _path("routing_policy", version, directory)
    if target.exists():
        raise RoutingFileError(f"{target.name} exists: a version is never written twice")
    with target.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(to_json(rule, version), file, indent=2)
        file.write("\n")
    try:
        load_policy(version, directory)
    except RoutingFileError:
        target.unlink()
        raise
    return target
