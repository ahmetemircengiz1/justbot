"""From the LP's fractional routing to the deterministic policy file the backend reads (EVL-070,
RAG-081).

A class the LP sends wholly to one pipeline is a plain table entry. A class it splits becomes
confidence bands over the classifier's confidence, with thresholds taken from the dev-set
confidences so that each pipeline gets its LP share of the class:

- Questions below the classifier's floor (0.5) take j2 whatever the policy says (RAG-082). They
  count towards j2's share; the bands share out the rest.
- Among answering pipelines, the least sure questions go to the best quality.
- j5 is a refusal with the contact (no LLM). For the out-of-scope class i5 it takes the questions
  the classifier is surest of. For the in-scope classes i1..i4 no band refuses: refusing the
  middle of the confidence range while answering both ends is no rule a person could follow, so
  the LP's j5 share goes to the best answering pipeline it uses, and the report says so.
- A tie in the confidences cannot be split: the band of the better pipeline takes it (the safe
  side); a pipeline left with no room gets none.

Without confidences for a split class, the best answering pipeline the LP uses takes it all (the
safe side, as RAG-082). The report then shows what each rounding costs and which constraints, if
any, the rule breaks.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.rag.classify import POLICY_DIR, RoutingFileError, _path, load_policy
from app.services.rag.resilience import DEFAULT_PIPELINE, MIN_CONFIDENCE
from eval.lp.model import ATTACK, REFUSE, Params, Solution

OUT_OF_SCOPE = "i5"


@dataclass(frozen=True)
class Rule:
    """The deterministic policy: `table[i]` is i's pipeline (the open band's when split) and
    `bands[i]` the rising (below, pipeline) rows of a split class."""

    table: Mapping[str, str]
    bands: Mapping[str, tuple[tuple[float | None, str], ...]]
    rounded: tuple[str, ...]  # classes the rule could not split as the LP did (see the report)

    def choose(self, query_class: str, confidence: float) -> str:
        """The backend's choice (RoutingPolicy.choose) for a classified question."""
        if not confidence >= MIN_CONFIDENCE:
            return DEFAULT_PIPELINE
        for below, pipeline in self.bands.get(query_class, ()):
            if below is None or confidence < below:
                return pipeline
        return self.table[query_class]

    def shares(self, params: Params) -> dict[str, dict[str, float]]:
        """The share of each pipeline this rule gives a class: by the dev-set confidences when the
        class has them (those below 0.5 on j2), else wholly the table's pipeline."""
        found: dict[str, dict[str, float]] = {}
        for i in params.classes:
            row = {j: 0.0 for j in params.pipelines}
            samples = params.confidence.get(i, ())
            if i == ATTACK or not samples:
                row[self.table[i]] = 1.0
            else:
                for c in samples:
                    row[self.choose(i, c)] += 1 / len(samples)
            found[i] = row
        return found

    def signature(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """What the policy decides, without its thresholds: used to find where it changes."""
        return tuple(
            (i, tuple(p for _, p in self.bands[i]) if i in self.bands else (self.table[i],)) for i in sorted(self.table)
        )


def _order(params: Params, i: str, used: Mapping[str, float]) -> list[str]:
    """The pipelines from the least sure questions to the surest."""
    answering = sorted((j for j in used if j != REFUSE), key=lambda j: (-(params.quality[i].get(j) or 0.0), j))
    return answering + ([REFUSE] if REFUSE in used else [])


def _bound(samples: Sequence[float], below: float, need: float) -> float | None:
    """The least sample value v above `below` with at least `need` samples in [below, v); None
    when there is none: the band then takes everything left."""
    for v in sorted(set(samples)):
        if v <= below:
            continue
        if sum(1 for s in samples if below <= s < v) >= need - 1e-9:
            return v
    return None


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
        if REFUSE in used and len(used) > 1 and i != OUT_OF_SCOPE:
            best = _order(params, i, used)[0]
            used = {**{j: x for j, x in used.items() if j != REFUSE}}
            used[best] += solution.used(i)[REFUSE]
            rounded.append(i)
        if len(used) == 1:
            table[i] = next(iter(used))
            continue
        order = _order(params, i, used)
        samples = sorted(params.confidence.get(i, ()))
        if not samples:
            # The safe side: an answer for an in-scope class, the refusal for the out-of-scope one.
            table[i] = REFUSE if REFUSE in used else order[0]
            if i not in rounded:
                rounded.append(i)
            continue
        total = sum(used.values())
        n = len(samples)
        need = {j: used[j] / total * n for j in order}
        # The questions under the floor go to j2 whatever the rule says: they count as j2's.
        need[DEFAULT_PIPELINE] = max(0.0, need.get(DEFAULT_PIPELINE, 0.0) - sum(1 for s in samples if s < MIN_CONFIDENCE))
        rows: list[tuple[float | None, str]] = []
        last = MIN_CONFIDENCE
        for j in order:
            if j == order[-1]:
                rows.append((None, j))
                break
            if need[j] <= 0:
                continue
            bound = _bound(samples, last, need[j])
            if bound is None:  # this pipeline takes the rest
                rows.append((None, j))
                break
            rows.append((bound, j))  # a sample's own value: rounding would move it across
            last = bound
        if len(rows) == 1:
            table[i] = rows[0][1]
            continue
        table[i] = rows[-1][1]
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
