#!/usr/bin/env python3
"""CI evaluation regression gate (Spec 06 section 4 and section 5, EVL-030, EVL-020).

Compares this run's metrics (`python -m eval.ci`) with the baseline on the base branch
(`eval/baselines/ci.json` at the base ref, which holds main's last run):
  - a quality metric (`quality.*`) may not fall more than 2 points (0.02);
  - a security metric (`security.*`) may not fall at all;
  - a metric the baseline has may not disappear.
With no baseline at the base ref, the gate says so and passes.

A drop or a disappearance is accepted only by a decision record (EVL-020: no threshold is
loosened without one): this change adds a mention of the metric to a `docs/kararlar/*.md` file,
on an accepted-drop line (`ACCEPTED_LABEL`, then the metric in backticks), so that the reason is
reviewed with the change.

The baseline is a ratchet, not the last run: the baseline the PR commits (`--committed`) must be
the expected one, each metric the higher of the base's value and this run's, unless a decision
record accepts its drop. So small quality drops do not add up: each PR is measured against the
best value reached since the last accepted change. `--write-expected PATH` writes it.

CI runs this from a copy of the BASE branch and reads the base branch's baseline, so the rules
and the numbers compared against are not the change's own. The measurement (`eval/ci.py`) and
the workflow step are reviewed in the change like any code.

Usage:
    python scripts/eval_regression.py --current METRICS.json --base-ref REF [--fallback-ref REF]
        [--committed PATH] [--write-expected PATH]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path.cwd()  # the repo under review: CI runs a copy of this file from outside it
BASELINE_PATH = "eval/baselines/ci.json"
VERSION = 1
QUALITY_DROP = 0.02  # Spec 06 section 4: more than 2 points fails
SAME = 1e-9  # rounding: the metric files hold six decimals
_NAME = re.compile(r"^(quality|security)(\.[a-z0-9_]+)+$")
DECISIONS = "docs/kararlar/"
ACCEPTED_LABEL = "Kabul edilen düşüş:"
_ACCEPTED = re.compile(re.escape(ACCEPTED_LABEL) + r"\s*((?:`[a-z0-9_.]+`[\s,]*)+)")


class GateError(Exception):
    """A metric file or a ref the gate cannot read: the gate fails, never passes on it."""


@dataclass
class Report:
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    rows: list[tuple[str, float | None, float | None]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def parse(text: str, where: str) -> dict[str, float]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise GateError(f"{where}: not JSON") from None
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("metrics"), dict):
        raise GateError(f"{where}: not a version {VERSION} metric file")
    metrics: dict[str, float] = {}
    for name, value in data["metrics"].items():
        if not isinstance(name, str) or not _NAME.match(name):
            raise GateError(f"{where}: {name!r} is no quality.* or security.* metric name")
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or not 0 <= value <= 1:
            raise GateError(f"{where}: {name} is no rate in [0, 1]")
        metrics[name] = float(value)
    if not metrics:
        raise GateError(f"{where}: no metrics")
    return metrics


def read(path: Path) -> dict[str, float]:
    try:
        return parse(path.read_text(encoding="utf-8"), str(path))
    except (OSError, UnicodeDecodeError) as exc:
        raise GateError(f"{path}: cannot read ({exc.__class__.__name__})") from None


def at_ref(ref: str, path: str = BASELINE_PATH) -> str | None:
    """The file at `ref`, or None when the ref has no such file. An unknown ref fails."""
    known = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=ROOT, capture_output=True, text=True)
    if known.returncode != 0:
        raise GateError(f"unknown base ref {ref!r}: fetch it first")
    shown = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return shown.stdout if shown.returncode == 0 else None


def _acceptances(ref: str) -> dict[str, list[str]]:
    """Every accepted-drop mention in the decision records at `ref`: metric -> record paths, one
    entry per mention."""
    found = subprocess.run(
        # Unquoted paths: a record's name may hold Turkish letters.
        ["git", "-c", "core.quotePath=false", "grep", "-z", "-F", "-e", ACCEPTED_LABEL, ref, "--", f"{DECISIONS}*.md"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    if found.returncode not in (0, 1):  # 1: no match
        raise GateError(f"cannot read the decision records at {ref}")
    mentions: dict[str, list[str]] = {}
    for record in found.stdout.splitlines():
        name, _, line = record.partition("\0")
        path = name.removeprefix(f"{ref}:")
        # Once per line: repeating a name on a line is not a second acceptance.
        named = {metric for match in _ACCEPTED.finditer(line) for metric in re.findall(r"`([a-z0-9_.]+)`", match.group(1))}
        for metric in sorted(named):
            mentions.setdefault(metric, []).append(path)
    return mentions


def accepted_drops(base: str, head: str = "HEAD") -> dict[str, str]:
    """The metrics whose drop this change accepts, with a decision record's path: those this
    change mentions more often on accepted-drop lines than the fork point does. An acceptance
    already on the base accepted an earlier drop; editing, rewording or moving its record keeps
    the count and accepts nothing new."""
    fork = subprocess.run(["git", "merge-base", base, head], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if fork.returncode != 0:
        raise GateError(f"cannot find where this change forks from {base}")
    before, after = _acceptances(fork.stdout.strip()), _acceptances(head)
    accepted: dict[str, str] = {}
    for metric, paths in after.items():
        if len(paths) > len(before.get(metric, [])):
            # The records that gained a mention (a moved record gains one too): the reviewer reads them.
            earlier = before.get(metric, [])
            accepted[metric] = ", ".join(p for p in dict.fromkeys(paths) if paths.count(p) > earlier.count(p))
    return accepted


def compare(
    current: dict[str, float],
    baseline: dict[str, float] | None,
    *,
    base: str = "the base",
    accepted: dict[str, str] | None = None,
) -> Report:
    report = Report()
    accepted = accepted or {}
    if baseline is None:
        report.notes.append(f"no baseline at {base} ({BASELINE_PATH}): nothing to compare; once merged, this run is the baseline")
        report.rows = [(name, None, value) for name, value in sorted(current.items())]
        return report
    for name in sorted(set(current) | set(baseline)):
        before, now = baseline.get(name), current.get(name)
        report.rows.append((name, before, now))
        if now is None:
            if name in accepted:
                report.notes.append(f"{name}: no longer measured, accepted by {accepted[name]}")
            else:
                report.problems.append(
                    f"{name}: in the baseline but not measured (a metric may not disappear; a decision record may accept it)"
                )
            continue
        if before is None:
            report.notes.append(f"{name}: new metric ({now:.4f})")
            continue
        if name.startswith("security.") and now < before - SAME:
            why = "no security metric may fall"
        elif name.startswith("quality.") and before - now > QUALITY_DROP + SAME:
            why = f"more than {QUALITY_DROP * 100:.0f} points"
        else:
            continue
        if name in accepted:
            report.notes.append(f"{name}: fell from {before:.4f} to {now:.4f}, accepted by {accepted[name]}")
        else:
            report.problems.append(f"{name}: fell from {before:.4f} to {now:.4f} ({why}; a decision record may accept it)")
    return report


def expected_baseline(
    current: dict[str, float], baseline: dict[str, float] | None, accepted: dict[str, str] | None = None
) -> dict[str, float]:
    """The baseline this change must commit: per metric the higher of the base's value and this
    run's (a ratchet), this run's where a decision record accepts the drop."""
    accepted = accepted or {}
    if baseline is None:
        return dict(current)
    return {
        name: now if name in accepted or name not in baseline else max(baseline[name], now)
        for name, now in current.items()
    }


def dump(metrics: dict[str, float]) -> str:
    """The metric file's text, as `python -m eval.ci` writes it."""
    return json.dumps({"version": 1, "metrics": {k: round(v, 6) for k, v in sorted(metrics.items())}}, indent=2) + "\n"


def committed_matches(expected: dict[str, float], committed: dict[str, float] | None) -> str | None:
    """None when the PR's own baseline is the expected one, else what is wrong."""
    hint = f"run this gate with `--write-expected {BASELINE_PATH}` and commit it"
    if committed is None:
        return f"{BASELINE_PATH} is missing: {hint}"
    changed = sorted(
        k for k in set(committed) | set(expected)
        if k not in committed or k not in expected or abs(committed[k] - expected[k]) > SAME
    )
    if changed:
        return f"{BASELINE_PATH} is not the expected baseline ({', '.join(changed)}): {hint}"
    return None


def table(report: Report) -> str:
    lines = ["| metric | baseline | this run |", "|---|---|---|"]
    for name, before, now in report.rows:
        lines.append(f"| `{name}` | {'-' if before is None else f'{before:.4f}'} | {'-' if now is None else f'{now:.4f}'} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--current", type=Path, required=True)
    parser.add_argument("--base-ref", required=True, help="the base branch's ref (origin/main, or the push's parent)")
    parser.add_argument("--committed", type=Path, help="the baseline file this change commits")
    parser.add_argument("--write-expected", type=Path, help="write the baseline this change must commit here")
    parser.add_argument(
        "--fallback-ref", help="where the baseline is read when the base ref has none (origin/main, for a base cut before it)"
    )
    args = parser.parse_args(argv)
    try:
        current = read(args.current)
        source = args.base_ref
        text = at_ref(source)
        if text is None and args.fallback_ref:
            source = args.fallback_ref
            text = at_ref(source)
        baseline = None if text is None else parse(text, f"{source}:{BASELINE_PATH}")
        accepted = accepted_drops(args.base_ref)
        report = compare(current, baseline, base=source, accepted=accepted)
        if source != args.base_ref:
            report.notes.append(f"{args.base_ref} has no baseline; compared with {source}")
        expected = expected_baseline(current, baseline, accepted)
        if args.write_expected is not None:
            args.write_expected.write_text(dump(expected), encoding="utf-8", newline="\n")
        if args.committed is not None:
            committed = read(args.committed) if args.committed.exists() else None
            if (problem := committed_matches(expected, committed)) is not None:
                report.problems.append(problem)
    except GateError as exc:
        print(f"eval regression gate: {exc}", file=sys.stderr)
        return 1
    verdict = "ok" if report.ok else "FAILED"
    summary = "\n".join([f"## Eval regression gate: {verdict}", "", table(report), "", *[f"- {n}" for n in report.notes], *[f"- **{p}**" for p in report.problems]])
    print(summary)
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step_summary, "a", encoding="utf-8") as out:
            out.write(summary + "\n")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
