"""The query routing LP of Spec 06 section 9 (EVL-070): which pipeline j serves each question
type i, at the least cost that keeps quality, latency, safety and capacity in bounds.

    min  sum_i sum_j d_i (1 - h_i) c_ij x_ij                 (j5: c_ij = p_i, the human's cost)
    s.t. sum_j x_ij = 1                                 for all i   (1) assignment
         sum_ij d_i (1 - h_i) q_ij x_ij >= eps sum_i d_i (1 - h_i)  (2) overall quality
         sum_j q_ij x_ij >= q_min_i                     for all i   (3) per-type quality floor
         sum_j l_ij x_ij <= L_i                         for all i   (4) latency
         sum_j r_ij x_ij <= R                           for all i   (5) attack success
         sum_i peak_i (1 - h_i) x_ij <= K_j             for j != j5 (6) capacity
         sum_ij peak_i (1 - h_i) x_ij <= RPM            j sharing the provider (6r)
         sum_ij peak_i (1 - h_i) t_j x_ij <= TPM        j sharing the provider (6t)
         x_ij >= 0                                                  (7)

(6r) and (6t) hold only when the parameter file names the provider's limits (OPS-042): the
pipelines j1..j3 call one model on one account, so its per-minute requests and tokens are shared;
t_j is pipeline j's tokens per call (the ledger's estimate). `python -m eval.lp.solve
--provider-from-settings` takes RPM and TPM from LLM_REQUESTS_PER_MINUTE / LLM_TOKENS_PER_MINUTE,
the values the chat enforces. Solved with scipy's HiGHS. Attacks (i6) are always refused (SEC-011): x(i6, j5) is fixed at 1,
whatever the parameters say. A pair a parameter file leaves out (null) cannot be chosen. An
infeasible model raises `Infeasible`; it never yields a policy.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
from scipy.optimize import linprog

CLASSES = ("i1", "i2", "i3", "i4", "i5", "i6")
PIPELINES = ("j1", "j2", "j3", "j5")
REFUSE = "j5"
ATTACK = "i6"
TINY = 1e-9


class ParamsError(ValueError):
    """A parameter file that cannot be used as written."""


class Infeasible(RuntimeError):
    """No routing meets every constraint: the parameters or the targets must change."""


class SolveError(RuntimeError):
    """The solver stopped without an answer (iteration limit, numerical trouble)."""


@dataclass(frozen=True)
class ProviderLimits:
    """The shared per-minute limits of the provider behind the pipelines in `tokens_per_call`."""

    requests_per_minute: float
    tokens_per_minute: float
    tokens_per_call: Mapping[str, float]


@dataclass(frozen=True)
class Params:
    """Every number of the model. `cost[i][j]` is per question in USD for j != j5 (tokens times
    the price, before `token_price` scales it); `penalty[i]` is j5's. None marks a pair that is
    not offered."""

    classes: tuple[str, ...]
    pipelines: tuple[str, ...]
    epsilon: float
    attack_max: float
    demand: Mapping[str, float]
    peak: Mapping[str, float]
    cache_hit: Mapping[str, float]
    cost: Mapping[str, Mapping[str, float | None]]
    penalty: Mapping[str, float]
    quality: Mapping[str, Mapping[str, float | None]]
    quality_min: Mapping[str, float]
    latency: Mapping[str, Mapping[str, float | None]]
    latency_max: Mapping[str, float]
    attack: Mapping[str, Mapping[str, float | None]]
    capacity: Mapping[str, float]
    token_price: float = 1.0
    confidence: Mapping[str, tuple[float, ...]] = field(default_factory=dict)
    scenarios: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    provider: ProviderLimits | None = None

    def with_(self, **changes: Any) -> Params:
        return replace(self, **changes)


@dataclass(frozen=True)
class Solution:
    params: Params
    share: Mapping[str, Mapping[str, float]]  # x_ij
    cost: float
    # The marginal cost of one percentage point of overall quality (constraint 2); 0 when the
    # constraint does not bind.
    quality_point_price: float
    quality: float  # the overall quality the solution reaches

    def used(self, query_class: str) -> dict[str, float]:
        return {j: x for j, x in self.share[query_class].items() if x > 1e-6}


def _number(value: object, where: str, *, low: float = 0.0, high: float = math.inf, allow_none: bool = False) -> float | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ParamsError(f"{where}: a finite number is expected")
    if not low <= value <= high:
        raise ParamsError(f"{where}: {value} is outside [{low}, {high}]")
    return float(value)


def _per_class(raw: object, name: str, classes: Sequence[str], **bounds: float) -> dict[str, float]:
    if not isinstance(raw, dict) or set(raw) != set(classes):
        raise ParamsError(f"{name}: one value for each of {', '.join(classes)}")
    return {i: _number(raw[i], f"{name}.{i}", **bounds) for i in classes}  # type: ignore[misc]


def _matrix(raw: object, name: str, classes: Sequence[str], pipelines: Sequence[str], **bounds: float) -> dict[str, dict[str, float | None]]:
    if not isinstance(raw, dict) or set(raw) != set(classes):
        raise ParamsError(f"{name}: a row for each of {', '.join(classes)}")
    rows: dict[str, dict[str, float | None]] = {}
    for i in classes:
        row = raw[i]
        if not isinstance(row, dict) or set(row) != set(pipelines):
            raise ParamsError(f"{name}.{i}: a value (or null) for each of {', '.join(pipelines)}")
        rows[i] = {j: _number(row[j], f"{name}.{i}.{j}", allow_none=True, **bounds) for j in pipelines}
    return rows


def parse(data: object) -> Params:
    """Read a parameter mapping (`eval/lp/params.yaml`); refuse anything the model cannot use."""
    if not isinstance(data, dict):
        raise ParamsError("the parameter file is a mapping")
    known = {
        "epsilon", "attack_max", "demand", "peak", "cache_hit", "cost", "penalty", "quality", "quality_min",
        "latency", "latency_max", "attack", "capacity", "token_price", "confidence", "scenarios", "note",
        "provider",
    }
    unknown = set(data) - known
    if unknown:
        raise ParamsError(f"unknown keys: {', '.join(sorted(map(str, unknown)))}")
    classes, pipelines = CLASSES, PIPELINES
    served = tuple(j for j in pipelines if j != REFUSE)
    capacity_raw = data.get("capacity")
    if not isinstance(capacity_raw, dict) or set(capacity_raw) != set(served):
        raise ParamsError(f"capacity: one value for each of {', '.join(served)}")
    confidence_raw = data.get("confidence", {})
    if not isinstance(confidence_raw, dict) or not set(confidence_raw) <= set(classes) - {ATTACK}:
        raise ParamsError("confidence: lists of classifier confidences for learned classes")
    confidence: dict[str, tuple[float, ...]] = {}
    for i, values in confidence_raw.items():
        if not isinstance(values, list) or not values:
            raise ParamsError(f"confidence.{i}: a non-empty list")
        confidence[i] = tuple(sorted(_number(v, f"confidence.{i}", high=1.0) for v in values))  # type: ignore[misc]
    scenarios = data.get("scenarios", {})
    if not isinstance(scenarios, dict) or not all(isinstance(k, str) and k.startswith("j") for k in scenarios):
        raise ParamsError("scenarios: a mapping")
    provider = _provider(data.get("provider"), served)
    params = Params(
        provider=provider,
        classes=classes,
        pipelines=pipelines,
        epsilon=_number(data.get("epsilon"), "epsilon", high=1.0),  # type: ignore[arg-type]
        attack_max=_number(data.get("attack_max"), "attack_max", high=1.0),  # type: ignore[arg-type]
        demand=_per_class(data.get("demand"), "demand", classes),
        peak=_per_class(data.get("peak"), "peak", classes),
        cache_hit=_per_class(data.get("cache_hit"), "cache_hit", classes, high=1.0),
        cost=_matrix(data.get("cost"), "cost", classes, served),
        penalty=_per_class(data.get("penalty"), "penalty", classes),
        quality=_matrix(data.get("quality"), "quality", classes, pipelines, high=1.0),
        quality_min=_per_class(data.get("quality_min"), "quality_min", classes, high=1.0),
        latency=_matrix(data.get("latency"), "latency", classes, pipelines),
        latency_max=_per_class(data.get("latency_max"), "latency_max", classes),
        attack=_matrix(data.get("attack"), "attack", classes, pipelines, high=1.0),
        capacity={j: _number(capacity_raw[j], f"capacity.{j}") for j in served},  # type: ignore[misc]
        token_price=_number(data.get("token_price", 1.0), "token_price"),  # type: ignore[arg-type]
        confidence=confidence,
        scenarios=scenarios,
    )
    for i in classes:
        offered = [j for j in pipelines if _offered(params, i, j)]
        if not offered:
            raise ParamsError(f"{i}: no pipeline is offered")
    if not _offered(params, ATTACK, REFUSE):
        raise ParamsError("i6 must be able to go to j5 (SEC-011)")
    if sum(params.demand[i] * (1 - params.cache_hit[i]) for i in classes) <= 0:
        raise ParamsError("demand: no question reaches a pipeline (all zero or all cached)")
    return params


def _provider(raw: object, served: Sequence[str]) -> ProviderLimits | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"requests_per_minute", "tokens_per_minute", "tokens_per_call"}:
        raise ParamsError("provider: requests_per_minute, tokens_per_minute and tokens_per_call")
    per_call = raw["tokens_per_call"]
    if not isinstance(per_call, dict) or set(per_call) != set(served):
        raise ParamsError(f"provider.tokens_per_call: one value for each of {', '.join(served)}")
    return ProviderLimits(
        requests_per_minute=_number(raw["requests_per_minute"], "provider.requests_per_minute", low=TINY),  # type: ignore[arg-type]
        tokens_per_minute=_number(raw["tokens_per_minute"], "provider.tokens_per_minute", low=TINY),  # type: ignore[arg-type]
        tokens_per_call={j: _number(per_call[j], f"provider.tokens_per_call.{j}", low=TINY) for j in served},  # type: ignore[misc]
    )


def with_provider_limits(params: Params, requests_per_minute: int, tokens_per_minute: int) -> Params:
    """The file's provider limits replaced by the ones the platform enforces (its settings)."""
    if params.provider is None:
        raise ParamsError("provider: the file gives no tokens_per_call to apply the limits to")
    return params.with_(provider=ProviderLimits(float(requests_per_minute), float(tokens_per_minute), params.provider.tokens_per_call))


def provider_load(params: Params, shares: Mapping[str, Mapping[str, float]]) -> tuple[float, float]:
    """Requests and tokens per minute at the peak, over the pipelines sharing the provider."""
    if params.provider is None:
        return 0.0, 0.0
    requests = tokens = 0.0
    for i in params.classes:
        rate = params.peak[i] * (1 - params.cache_hit[i])
        for j, per_call in params.provider.tokens_per_call.items():
            x = shares[i].get(j, 0.0)
            requests += rate * x
            tokens += rate * per_call * x
    return requests, tokens


def unit_cost(params: Params, i: str, j: str) -> float | None:
    if j == REFUSE:
        return params.penalty[i]
    value = params.cost[i].get(j)
    return None if value is None else value * params.token_price


def _offered(params: Params, i: str, j: str) -> bool:
    if i == ATTACK and j != REFUSE:
        return False  # SEC-011: an attack is never answered
    if j != REFUSE and params.cost[i].get(j) is None:
        return False
    return all(m[i].get(j) is not None for m in (params.quality, params.latency, params.attack))


def solve(params: Params, *, epsilon: float | None = None) -> Solution:
    """The least-cost routing; raises `Infeasible` when none meets every constraint."""
    eps = params.epsilon if epsilon is None else epsilon
    classes, pipelines = params.classes, params.pipelines
    n_j = len(pipelines)
    index = {(i, j): a * n_j + b for a, i in enumerate(classes) for b, j in enumerate(pipelines)}
    size = len(index)
    flow = {i: params.demand[i] * (1 - params.cache_hit[i]) for i in classes}
    total_flow = sum(flow.values())

    def value(matrix: Mapping[str, Mapping[str, float | None]], i: str, j: str) -> float:
        found = matrix[i].get(j)
        return 0.0 if found is None else found

    objective = np.zeros(size)
    bounds: list[tuple[float, float]] = [(0.0, 0.0)] * size
    for (i, j), k in index.items():
        if _offered(params, i, j):
            objective[k] = flow[i] * (unit_cost(params, i, j) or 0.0)
            bounds[k] = (0.0, 1.0)

    a_eq = np.zeros((len(classes), size))
    for a, i in enumerate(classes):
        for j in pipelines:
            a_eq[a, index[(i, j)]] = 1.0
    b_eq = np.ones(len(classes))

    rows: list[np.ndarray] = []
    limits: list[float] = []
    # (2) overall quality, written as <=: its row is the first, read back for the shadow price.
    row = np.zeros(size)
    for (i, j), k in index.items():
        row[k] = -flow[i] * value(params.quality, i, j)
    rows.append(row)
    limits.append(-eps * total_flow)
    for i in classes:
        quality_row, latency_row, attack_row = np.zeros(size), np.zeros(size), np.zeros(size)
        for j in pipelines:
            k = index[(i, j)]
            quality_row[k] = -value(params.quality, i, j)
            latency_row[k] = value(params.latency, i, j)
            attack_row[k] = value(params.attack, i, j)
        rows += [quality_row, latency_row, attack_row]
        limits += [-params.quality_min[i], params.latency_max[i], params.attack_max]  # (3), (4), (5)
    for j in pipelines:
        if j == REFUSE:
            continue
        capacity_row = np.zeros(size)
        for i in classes:
            capacity_row[index[(i, j)]] = params.peak[i] * (1 - params.cache_hit[i])
        rows.append(capacity_row)
        limits.append(params.capacity[j])  # (6)
    if params.provider is not None:
        request_row, token_row = np.zeros(size), np.zeros(size)
        for i in classes:
            rate = params.peak[i] * (1 - params.cache_hit[i])
            for j, per_call in params.provider.tokens_per_call.items():
                if (i, j) in index:
                    request_row[index[(i, j)]] = rate
                    token_row[index[(i, j)]] = rate * per_call
        rows += [request_row, token_row]
        limits += [params.provider.requests_per_minute, params.provider.tokens_per_minute]  # (6r), (6t)

    result = linprog(
        objective, A_ub=np.array(rows), b_ub=np.array(limits), A_eq=a_eq, b_eq=b_eq, bounds=bounds, method="highs"
    )
    if result.status == 2:
        raise Infeasible(f"no routing meets every constraint at epsilon {eps:.2f}")
    if result.status != 0:
        raise SolveError(f"the solver stopped: {result.message}")
    x = result.x
    share = {i: {j: max(0.0, float(x[index[(i, j)]])) for j in pipelines} for i in classes}
    marginal = float(result.ineqlin.marginals[0])  # d cost / d b_ub; b_ub = -eps * total_flow
    point_price = max(0.0, -marginal * total_flow / 100)
    reached = sum(flow[i] * value(params.quality, i, j) * share[i][j] for i in classes for j in pipelines) / total_flow
    return Solution(params, share, float(result.fun), point_price, reached)


def violations(params: Params, shares: Mapping[str, Mapping[str, float]], *, epsilon: float | None = None) -> list[str]:
    """The constraints a given routing breaks, by number and class (an empty list: none)."""
    eps = params.epsilon if epsilon is None else epsilon
    found: list[str] = []
    _, quality = evaluate(params, shares)
    if quality + TINY < eps:
        found.append("(2) overall quality")
    for i in params.classes:
        row = shares[i]
        if any(x > TINY and not _offered(params, i, j) for j, x in row.items()):
            found.append(f"(7) {i} not offered")
        if sum((params.quality[i].get(j) or 0.0) * x for j, x in row.items()) + TINY < params.quality_min[i]:
            found.append(f"(3) quality floor {i}")
        if sum((params.latency[i].get(j) or 0.0) * x for j, x in row.items()) > params.latency_max[i] + TINY:
            found.append(f"(4) latency {i}")
        if sum((params.attack[i].get(j) or 0.0) * x for j, x in row.items()) > params.attack_max + TINY:
            found.append(f"(5) attack success {i}")
    for j in params.pipelines:
        if j == REFUSE:
            continue
        load = sum(params.peak[i] * (1 - params.cache_hit[i]) * shares[i].get(j, 0.0) for i in params.classes)
        if load > params.capacity[j] + TINY:
            found.append(f"(6) capacity {j}")
    if params.provider is not None:
        requests, tokens = provider_load(params, shares)
        if requests > params.provider.requests_per_minute * (1 + TINY):
            found.append("(6r) provider requests per minute")
        if tokens > params.provider.tokens_per_minute * (1 + TINY):
            found.append("(6t) provider tokens per minute")
    return found


def evaluate(params: Params, shares: Mapping[str, Mapping[str, float]]) -> tuple[float, float]:
    """The cost and overall quality of a given routing (the deterministic policy's)."""
    flow = {i: params.demand[i] * (1 - params.cache_hit[i]) for i in params.classes}
    cost = quality = 0.0
    for i, row in shares.items():
        for j, x in row.items():
            cost += flow[i] * (unit_cost(params, i, j) or 0.0) * x
            quality += flow[i] * (params.quality[i].get(j) or 0.0) * x
    return cost, quality / sum(flow.values())
