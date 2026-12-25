"""Solve the routing LP, write the policy table and the analysis report (EVL-070..073).

    python -m eval.lp.solve --params eval/lp/params.yaml --version lp-v1 [--write] [--report out.md]
        [--provider-from-settings]

Without `--write` nothing is written into the backend's policy folder: the report shows what the
policy would be. An infeasible model exits with code 3 and writes no policy. The report holds
the solution, the deterministic rule and what its rounding costs, the Pareto curve with the
shadow price of the quality constraint, the sensitivity break points and the scenarios.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from app.services.rag.classify import POLICY_DIR, RoutingFileError, _path
from eval.lp.analysis import BreakPoint, ParetoPoint, Scenario, pareto, scenarios, sensitivity
from eval.lp.model import (
    Infeasible,
    Params,
    ParamsError,
    Solution,
    SolveError,
    evaluate,
    parse,
    provider_load,
    solve,
    violations,
    with_provider_limits,
)
from eval.lp.policy import Rule, to_rule, write


def _money(value: float | None) -> str:
    return "-" if value is None else f"{value:,.2f}"


def _factor(value: float | None, infeasible: bool) -> str:
    if value is None:
        return "-"
    return f"x{value:.2f}" + (" (infeasible)" if infeasible else "")


def _rule_lines(rule: Rule) -> list[str]:
    lines = []
    for i in sorted(rule.table):
        if i in rule.bands:
            parts = [f"< {b} -> {p}" if b is not None else f"rest -> {p}" for b, p in rule.bands[i]]
            lines.append(f"| {i} | {'; '.join(parts)} |")
        else:
            lines.append(f"| {i} | {rule.table[i]} |")
    return lines


def report(
    version: str,
    params: Params,
    solution: Solution,
    rule: Rule,
    curve: Sequence[ParetoPoint],
    breaks: Sequence[BreakPoint],
    extra: Sequence[Scenario],
) -> str:
    rule_cost, rule_quality = evaluate(params, rule.shares(params))
    lines = [
        f"# Routing LP: {version}",
        "",
        f"- Objective (monthly cost): {_money(solution.cost)}",
        f"- Overall quality: {solution.quality:.4f} (target {params.epsilon:.2f})",
        f"- Marginal cost of one quality point (shadow price of constraint 2): {_money(solution.quality_point_price)}",
        "",
        "## LP shares (x_ij)",
        "",
        "| i | " + " | ".join(params.pipelines) + " |",
        "|---|" + "---|" * len(params.pipelines),
    ]
    for i in params.classes:
        lines.append(f"| {i} | " + " | ".join(f"{solution.share[i][j]:.3f}" for j in params.pipelines) + " |")
    lines += ["", "## Deterministic policy", "", "| i | pipeline |", "|---|---|", *_rule_lines(rule), ""]
    lines.append(f"- Policy cost {_money(rule_cost)}, quality {rule_quality:.4f} (by the dev-set confidences).")
    if params.provider is not None:
        requests, tokens = provider_load(params, solution.share)
        lines.append(
            f"- Provider load at the peak (OPS-042): {requests:,.1f} of {params.provider.requests_per_minute:,.0f} requests"
            f" and {tokens:,.0f} of {params.provider.tokens_per_minute:,.0f} tokens per minute."
        )
    if rule.rounded:
        lines.append(f"- Not split as the LP did (no confidences, or an in-scope class's j5 share moved to answering): {', '.join(rule.rounded)}.")
    broken = violations(params, rule.shares(params))
    if broken:
        lines.append(f"- **Warning:** the policy breaks {'; '.join(broken)}.")
    lines += ["", "## Pareto (epsilon-constraint)", "", "| epsilon % | cost | quality point price | policy |", "|---|---|---|---|"]
    for point in curve:
        if point.cost is None:
            lines.append(f"| {point.epsilon} | infeasible | - | - |")
        else:
            policy = ", ".join(f"{i}:{'/'.join(js)}" for i, js in point.signature or ())
            lines.append(f"| {point.epsilon} | {_money(point.cost)} | {_money(point.quality_point_price)} | {policy} |")
    lines += ["", "## Sensitivity (first change of the policy)", "", "| parameter | down | up |", "|---|---|---|"]
    for b in breaks:
        lines.append(f"| {b.parameter} | {_factor(b.low, b.low_infeasible)} | {_factor(b.high, b.high_infeasible)} |")
    for scenario in extra:
        lines += ["", f"## Scenario: {scenario.name} (not a product policy)", ""]
        if scenario.solution is None or scenario.rule is None:
            lines.append("- Infeasible.")
            continue
        difference = scenario.solution.cost - solution.cost
        lines.append(f"- Cost {_money(scenario.solution.cost)} ({difference:+,.2f} against the base).")
        lines += ["", "| i | pipeline |", "|---|---|", *_rule_lines(scenario.rule)]
    return "\n".join(lines) + "\n"


def provider_settings() -> Any:
    """Only the two LLM limits, read from the environment with the backend's own field rules
    (`app.config.Settings`): the rest of the settings (secrets, hosts) is not needed here."""
    from pydantic import create_model
    from pydantic_settings import BaseSettings, SettingsConfigDict

    from app.config import Settings

    names = ("llm_requests_per_minute", "llm_tokens_per_minute")
    fields: dict[str, Any] = {name: (Settings.model_fields[name].annotation, Settings.model_fields[name]) for name in names}
    model = create_model("ProviderSettings", __base__=BaseSettings, **fields)
    model.model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)
    return model()


def main(argv: Sequence[str] | None = None, *, directory: Path = POLICY_DIR) -> int:
    parser = argparse.ArgumentParser(description="Solve the query routing LP (Spec 06 section 9).")
    parser.add_argument("--params", required=True, type=Path, help="the parameter file (YAML)")
    parser.add_argument("--version", required=True, help="the policy's name, such as lp-v1")
    parser.add_argument("--write", action="store_true", help="write routing_policy.<version>.json")
    parser.add_argument("--report", type=Path, help="write the analysis report (Markdown) here")
    parser.add_argument(
        "--provider-from-settings",
        action="store_true",
        help="the provider limits (6r, 6t) from LLM_REQUESTS_PER_MINUTE / LLM_TOKENS_PER_MINUTE",
    )
    args = parser.parse_args(argv)
    try:
        params = parse(yaml.safe_load(args.params.read_text(encoding="utf-8")))
        if args.provider_from_settings:
            limits = provider_settings()
            params = with_provider_limits(params, limits.llm_requests_per_minute, limits.llm_tokens_per_minute)
        solution = solve(params)
        rule = to_rule(solution)
        _path("routing_policy", args.version, directory)  # the name is checked before any analysis runs
        text = report(args.version, params, solution, rule, pareto(params), sensitivity(params, solution), scenarios(params))
        if args.write:
            target = write(rule, args.version, directory)
            print(f"wrote {target.name}")
    except Infeasible as error:
        print(f"infeasible: {error}; no policy written", file=sys.stderr)
        return 3
    except (OSError, yaml.YAMLError, ParamsError, SolveError, RoutingFileError, ValidationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.report:
        args.report.write_text(text, encoding="utf-8", newline="\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
