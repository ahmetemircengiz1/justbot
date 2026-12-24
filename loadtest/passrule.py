"""EVL-081 pass rule, computed from a load run's samples (stdlib only, Python 3.9+).

    python loadtest/passrule.py RUN.jsonl [--memory MEMORY.jsonl]

A sample line: {"kind": "answer", "ok": true, "total_s": 1.92, "llm_s": 1.71, "status": 200}
(`llm_s` is what the paced fake LLM spent, known to the client from the question's marker;
null when no LLM was called, e.g. a refusal or a cached answer, so the whole time is server
time). Abuse runs add {"kind": "limit", "ok": true|false} lines: false when a limit or budget
was exceeded. A memory line: {"rss_mb": 412.5} or a `docker stats` cell {"rss_mb": "412.5MiB / 1GiB"}.

Pass (EVL-081): error rate < 0.5 %, server overhead excluding the LLM p95 < 300 ms, memory
growth bounded (the last fifth's median at most max(64 MB, 15 %) over the first fifth's), no
limit or budget exceeded. Exit code 0 on pass, 1 on fail, 2 on unusable input.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path

MAX_ERROR_RATE = 0.005
MAX_OVERHEAD_P95_S = 0.300
MEMORY_SLACK_MB = 64.0
MEMORY_SLACK_SHARE = 0.15


@dataclass
class Verdict:
    passed: bool
    requests: int
    error_rate: float
    overhead_p95_s: float | None
    memory_growth_mb: float | None
    limits_exceeded: int
    reasons: list[str] = field(default_factory=list)


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100)."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


def memory_growth(series: list[float]) -> float | None:
    if len(series) < 10:
        return None
    fifth = max(1, len(series) // 5)
    return statistics.median(series[-fifth:]) - statistics.median(series[:fifth])


def evaluate(samples: list[dict], memory: list[float] | None = None) -> Verdict:
    answers = [s for s in samples if s.get("kind", "answer") == "answer"]
    limits = [s for s in samples if s.get("kind") == "limit"]
    reasons: list[str] = []
    if not answers:
        return Verdict(False, 0, 1.0, None, None, 0, ["no requests"])
    errors = sum(1 for s in answers if not s.get("ok"))
    rate = errors / len(answers)
    if rate >= MAX_ERROR_RATE:
        reasons.append(f"error rate {rate:.4f} >= {MAX_ERROR_RATE}")
    overheads = [max(0.0, float(s["total_s"]) - float(s.get("llm_s") or 0.0)) for s in answers if s.get("ok")]
    p95 = percentile(overheads, 95) if overheads else None
    if p95 is None or p95 >= MAX_OVERHEAD_P95_S:
        reasons.append(f"server overhead p95 {p95} s >= {MAX_OVERHEAD_P95_S} s" if p95 is not None else "no successful request")
    growth = memory_growth(memory or [])
    if memory:
        if growth is None:
            reasons.append("too few memory samples (need 10)")
        else:
            allowed = max(MEMORY_SLACK_MB, MEMORY_SLACK_SHARE * statistics.median(memory[: max(1, len(memory) // 5)]))
            if growth > allowed:
                reasons.append(f"memory grew {growth:.1f} MB > {allowed:.1f} MB")
    exceeded = sum(1 for s in limits if not s.get("ok"))
    if exceeded:
        reasons.append(f"{exceeded} limit or budget breach(es)")
    return Verdict(not reasons, len(answers), rate, p95, growth, exceeded, reasons)


_UNITS = {"B": 1 / 2**20, "KiB": 1 / 1024, "MiB": 1.0, "GiB": 1024.0, "kB": 1e3 / 2**20, "MB": 1e6 / 2**20, "GB": 1e9 / 2**20}


def megabytes(value) -> float:
    """A number of MB, or a `docker stats` memory cell such as "412.5MiB / 1GiB"."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    used = str(value).split("/")[0].strip()
    for unit in sorted(_UNITS, key=len, reverse=True):
        if used.endswith(unit):
            return float(used[: -len(unit)]) * _UNITS[unit]
    raise ValueError("unknown memory unit")


def _lines(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ValueError("a line is not an object")
            out.append(item)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run")
    parser.add_argument("--memory", default=None)
    args = parser.parse_args(argv)
    try:
        samples = _lines(Path(args.run))
        memory = [megabytes(m["rss_mb"]) for m in _lines(Path(args.memory))] if args.memory else None
        verdict = evaluate(samples, memory)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"error: unusable input ({type(error).__name__})", file=sys.stderr)
        return 2
    print(json.dumps(verdict.__dict__, ensure_ascii=False))
    return 0 if verdict.passed else 1


if __name__ == "__main__":
    sys.exit(main())
