"""EVL-081 pass rule, computed from a load run's samples (stdlib only, Python 3.9+).

    python loadtest/passrule.py RUN.jsonl [RUN2.jsonl ...] [--memory MEMORY.jsonl]
        [--min-rate Q_PER_S] [--abuse]

A sample line: {"kind": "answer", "ok": true, "t": 1766570000.1, "total_s": 1.92, "llm_s": 1.71,
"refusal": null, "cached": false, "status": 200} (`llm_s` is what the paced fake LLM spent,
known to the client from the question's marker; null for a cached answer, whose whole time is
server time, and for a refusal). A refusal's LLM time is not known: it is left out of the
overhead and counted on its own; outside the abuse scenario more than 1 % refusals fails the
run (the run measured the refusal path, e.g. a limit or budget left at its default). Abuse runs
add {"kind": "limit", "ok": true|false} lines and {"kind": "open", "start": s, "end": s} for
each session opened from the one address. A memory line: {"rss_mb": 412.5} or a `docker stats`
cell {"rss_mb": "412.5MiB / 1GiB"}. Each Locust process writes its own file: pass them all.

Pass (EVL-081): error rate < 0.5 %, server overhead excluding the LLM p95 < 300 ms, memory
growth bounded (the last fifth's median at most max(64 MB, 15 %) over the first fifth's), no
limit exceeded (sessions per address: more than the limit opened wholly inside one 60 s window),
the achieved rate at least --min-rate when given. Exit code 0 on pass, 1 on fail, 2 on unusable
input. Budgets and the per-session and per-address rate tiers are not checked here (OPEN).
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
MAX_REFUSAL_RATE = 0.01
SESSION_LIMIT = 300  # WIDGET_SESSION_IP_LIMIT_PER_MINUTE's default
WINDOW_S = 60.0


@dataclass
class Verdict:
    passed: bool
    requests: int
    error_rate: float
    overhead_p95_s: float | None
    memory_growth_mb: float | None
    limits_exceeded: int
    refusal_rate: float = 0.0
    rate_per_s: float | None = None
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


def most_opened_in_a_window(opens: list[dict], window_s: float = WINDOW_S) -> int:
    """The most sessions opened wholly (request sent and answered) inside one window: a
    conservative count, so a burst straddling a boundary is not read as a breach."""
    spans = sorted((float(o["start"]), float(o["end"])) for o in opens)
    most = 0
    for i, (begin, _) in enumerate(spans):
        inside = sum(1 for start, end in spans[i:] if start < begin + window_s and end < begin + window_s)
        most = max(most, inside)
    return most


def achieved_rate(answers: list[dict]) -> float | None:
    times = sorted(float(s["t"]) for s in answers if isinstance(s.get("t"), (int, float)))
    if len(times) < 2 or times[-1] <= times[0]:
        return None
    return (len(times) - 1) / (times[-1] - times[0])


def evaluate(samples: list[dict], memory: list[float] | None = None, *, min_rate: float | None = None,
             abuse: bool = False, session_limit: int = SESSION_LIMIT) -> Verdict:
    answers = [s for s in samples if s.get("kind", "answer") == "answer"]
    limits = [s for s in samples if s.get("kind") == "limit"]
    reasons: list[str] = []
    if not answers:
        return Verdict(False, 0, 1.0, None, None, 0, reasons=["no requests"])
    errors = sum(1 for s in answers if not s.get("ok"))
    rate = errors / len(answers)
    if rate >= MAX_ERROR_RATE:
        reasons.append(f"error rate {rate:.4f} >= {MAX_ERROR_RATE}")
    refused = sum(1 for s in answers if s.get("ok") and s.get("refusal"))
    refusal_rate = refused / len(answers)
    if not abuse and refusal_rate > MAX_REFUSAL_RATE:
        reasons.append(f"refusal rate {refusal_rate:.4f} > {MAX_REFUSAL_RATE}: the run measured refusals")
    # A refusal that called no LLM (llm_free) is all server time; any other one is left out.
    overheads = [max(0.0, float(s["total_s"]) - float(s.get("llm_s") or 0.0))
                 for s in answers if s.get("ok") and (not s.get("refusal") or s.get("llm_free"))]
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
    opens = [s for s in samples if s.get("kind") == "open"]
    if opens and most_opened_in_a_window(opens) > session_limit:
        exceeded += 1
    if exceeded:
        reasons.append(f"{exceeded} limit breach(es)")
    achieved = achieved_rate(answers)
    if min_rate is not None and (achieved is None or achieved < min_rate):
        reasons.append(f"achieved {achieved} q/s < {min_rate} q/s")
    return Verdict(not reasons, len(answers), rate, p95, growth, exceeded, refusal_rate, achieved, reasons)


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
    parser.add_argument("runs", nargs="+")
    parser.add_argument("--memory", default=None)
    parser.add_argument("--min-rate", type=float, default=None)
    parser.add_argument("--abuse", action="store_true", help="refusals are expected; limits are checked")
    args = parser.parse_args(argv)
    try:
        samples = [line for run in args.runs for line in _lines(Path(run))]
        memory = [megabytes(m["rss_mb"]) for m in _lines(Path(args.memory))] if args.memory else None
        verdict = evaluate(samples, memory, min_rate=args.min_rate, abuse=args.abuse)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"error: unusable input ({type(error).__name__})", file=sys.stderr)
        return 2
    print(json.dumps(verdict.__dict__, ensure_ascii=False))
    return 0 if verdict.passed else 1


if __name__ == "__main__":
    sys.exit(main())
