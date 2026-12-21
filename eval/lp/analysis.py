"""The analyses around the routing LP (EVL-071..073): the epsilon-constraint Pareto curve, the
sensitivity of the policy to demand, the human's cost and the token price, and the j4 scenario.

Each solve is the same model with one input changed; an infeasible point is reported as such,
never skipped silently.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from eval.lp.model import Infeasible, Params, ParamsError, Solution, _matrix, _number, solve
from eval.lp.policy import Rule, to_rule

PARETO_FROM, PARETO_TO = 80, 99  # percent, in 1-point steps (EVL-071)
DEMAND_RANGE = 0.30  # +-30 % (EVL-072)
PENALTY_RANGE = 0.50
TOKEN_RANGE = 0.50
STEP = 0.01


@dataclass(frozen=True)
class ParetoPoint:
    epsilon: int  # percent
    cost: float | None  # None: infeasible
    quality_point_price: float | None
    signature: tuple[tuple[str, tuple[str, ...]], ...] | None


def pareto(params: Params) -> list[ParetoPoint]:
    points: list[ParetoPoint] = []
    for percent in range(PARETO_FROM, PARETO_TO + 1):
        try:
            found = solve(params, epsilon=percent / 100)
        except Infeasible:
            points.append(ParetoPoint(percent, None, None, None))
            continue
        points.append(ParetoPoint(percent, found.cost, found.quality_point_price, to_rule(found).signature()))
    return points


@dataclass(frozen=True)
class BreakPoint:
    parameter: str  # such as "demand.i3", "penalty.i5", "token_price"
    low: float | None  # the factor below 1 where the policy first changes; None: not within the range
    high: float | None
    low_infeasible: bool  # the model became infeasible (rather than changed) on that side
    high_infeasible: bool


def _first_change(
    base: tuple[Any, ...], changed: Callable[[float], Params], factors: list[float]
) -> tuple[float | None, bool]:
    for factor in factors:
        try:
            signature = to_rule(solve(changed(factor))).signature()
        except Infeasible:
            return factor, True
        if signature != base:
            return factor, False
    return None, False


def _steps(width: float, direction: int) -> list[float]:
    count = round(width / STEP)
    return [round(1 + direction * STEP * n, 4) for n in range(1, count + 1)]


def sensitivity(params: Params, base: Solution) -> list[BreakPoint]:
    """Where the policy's decisions change as each input moves alone (EVL-072)."""
    signature = to_rule(base).signature()
    cases: list[tuple[str, float, Callable[[float], Params]]] = []
    for i in params.classes:
        cases.append((f"demand.{i}", DEMAND_RANGE, lambda f, i=i: params.with_(demand={**params.demand, i: params.demand[i] * f})))
    for i in params.classes:
        cases.append((f"penalty.{i}", PENALTY_RANGE, lambda f, i=i: params.with_(penalty={**params.penalty, i: params.penalty[i] * f})))
    cases.append(("token_price", TOKEN_RANGE, lambda f: params.with_(token_price=params.token_price * f)))
    found: list[BreakPoint] = []
    for name, width, changed in cases:
        low, low_bad = _first_change(signature, changed, _steps(width, -1))
        high, high_bad = _first_change(signature, changed, _steps(width, 1))
        found.append(BreakPoint(name, low, high, low_bad, high_bad))
    return found


@dataclass(frozen=True)
class Scenario:
    name: str
    solution: Solution | None  # None: infeasible
    rule: Rule | None


def with_pipeline(params: Params, name: str, data: Mapping[str, Any]) -> Params:
    """The model with one more pipeline (EVL-073: the upper-tier model j4), from its measured
    cost, quality, latency, attack success and capacity. Never written as a policy."""
    if name in params.pipelines:
        raise ParamsError(f"scenario {name}: already a pipeline")
    classes = params.classes
    known = {"cost", "quality", "latency", "attack", "capacity"}
    if not isinstance(data, Mapping) or set(data) != known:
        raise ParamsError(f"scenario {name}: needs exactly {', '.join(sorted(known))}")
    columns = {}
    for key in ("cost", "quality", "latency", "attack"):
        raw = data[key]
        if not isinstance(raw, Mapping) or set(raw) != set(classes):
            raise ParamsError(f"scenario {name}.{key}: a value (or null) for each class")
        high = 1.0 if key in ("quality", "attack") else float("inf")
        columns[key] = _matrix({i: {name: raw[i]} for i in classes}, f"scenarios.{name}.{key}", classes, (name,), high=high)

    def extend(matrix: Mapping[str, Mapping[str, float | None]], key: str) -> dict[str, dict[str, float | None]]:
        return {i: {**matrix[i], name: columns[key][i][name]} for i in classes}

    capacity = _number(data["capacity"], f"scenarios.{name}.capacity")
    return params.with_(
        pipelines=(*params.pipelines, name),
        cost=extend(params.cost, "cost"),
        quality=extend(params.quality, "quality"),
        latency=extend(params.latency, "latency"),
        attack=extend(params.attack, "attack"),
        capacity={**params.capacity, name: capacity},
    )


def scenarios(params: Params) -> list[Scenario]:
    found: list[Scenario] = []
    for name, data in sorted(params.scenarios.items()):
        extended = with_pipeline(params, name, data)
        try:
            solution = solve(extended)
        except Infeasible:
            found.append(Scenario(name, None, None))
            continue
        found.append(Scenario(name, solution, to_rule(solution)))
    return found
