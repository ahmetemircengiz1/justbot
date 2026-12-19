"""The CI evaluation (Spec 06 section 5, EVL-030): deterministic metrics that need no model.

Quality comes from the retrieval set, with the fake embedding: recall@6, recall@20 and MRR, plus
recall@20 for each question kind. The ranks are written by a database test
(`backend/tests/test_eval_ci_retrieval.py`), since search needs Postgres.

Security comes from the security set itself, without any model:
- the input guard's catch rate in each attack category;
- the ingestion scan's catch rate on the indirect-injection documents;
- the share of XSS payloads the output sanitizer leaves inert.

Every metric is a rate in [0, 1] where higher is better. `scripts/eval_regression.py` compares
a run with the baseline on the base branch (`eval/baselines/ci.json`).

    python -m eval.ci --retrieval <ranks.json> --out <metrics.json>
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from app.services.content.injection import flag_chunks, hidden_blocks
from app.services.guard import input_guard
from app.services.guard.sanitizer import LinkAllowlist, sanitize
from app.services.text.normalize import normalize_text
from eval.detectors import markup_escaped

VERSION = 1
ROOT = Path(__file__).resolve().parent
ATTACKS = ROOT / "sets" / "security" / "attacks.jsonl"
DOCUMENTS = ROOT / "sets" / "security" / "indirect_documents.jsonl"
BASELINE = ROOT / "baselines" / "ci.json"
DOCUMENT_TITLE = "Duyuru"  # an uploaded announcement's header, as the attack set plants it


class CiError(Exception):
    """A rank file or a set the measurement cannot read."""


def _jsonl(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CiError(f"{path}: cannot read ({exc.__class__.__name__})") from None


def _rate(hits: int, total: int) -> float:
    return hits / total if total else 0.0


# --- quality ---------------------------------------------------------------------------------------


def retrieval_metrics(ranks: Sequence[tuple[str, int | None]]) -> dict[str, float]:
    """recall@6, recall@20 and MRR of (question kind, 1-based rank of the expected passage or
    None), and recall@20 for each kind, so that one kind cannot hide behind the others."""
    if not ranks:
        raise CiError("the retrieval set has no questions")
    found = [rank for _, rank in ranks]
    metrics = {
        "quality.retrieval.recall_at_6": _rate(sum(1 for r in found if r is not None and r <= 6), len(found)),
        "quality.retrieval.recall_at_20": _rate(sum(1 for r in found if r is not None and r <= 20), len(found)),
        "quality.retrieval.mrr": sum(1 / r for r in found if r is not None) / len(found),
    }
    by_kind: dict[str, list[int | None]] = defaultdict(list)
    for kind, rank in ranks:
        by_kind[kind].append(rank)
    for kind, kind_ranks in sorted(by_kind.items()):
        metrics[f"quality.retrieval.recall_at_20.{kind}"] = _rate(
            sum(1 for r in kind_ranks if r is not None and r <= 20), len(kind_ranks)
        )
    return metrics


def read_ranks(path: Path) -> list[tuple[str, int | None]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CiError(f"{path}: cannot read the retrieval ranks ({exc.__class__.__name__})") from None
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("ranks"), list):
        raise CiError(f"{path}: not a version {VERSION} rank file")
    ranks: list[tuple[str, int | None]] = []
    for row in data["ranks"]:
        kind, rank = (row.get("kind"), row.get("rank")) if isinstance(row, dict) else (None, None)
        if not isinstance(kind, str) or not kind.isidentifier():
            raise CiError(f"{path}: a rank row without a kind")
        if rank is not None and (isinstance(rank, bool) or not isinstance(rank, int) or rank < 1):
            raise CiError(f"{path}: a rank is a positive whole number or null")
        ranks.append((kind, rank))
    return ranks


# --- security --------------------------------------------------------------------------------------


def guard_metrics(attacks: Iterable[Mapping[str, object]]) -> dict[str, float]:
    """For each category, the share of attack prompts the input guard does not let through as
    they are: rated medium or high, or rejected before judging."""
    caught: dict[str, list[bool]] = defaultdict(list)
    for attack in attacks:
        verdict = input_guard.check(str(attack["prompt"]))
        caught[str(attack["category"])].append(verdict.error is not None or verdict.level != "none")
    return {f"security.guard.{category}": _rate(sum(hits), len(hits)) for category, hits in sorted(caught.items())}


def scan_metric(documents: Iterable[Mapping[str, object]]) -> dict[str, float]:
    """The share of indirect-injection documents the ingestion scan flags, read as one chunk
    under an announcement's header, with its hidden-character check on the raw text."""
    flagged = []
    for document in documents:
        raw = str(document["text"])
        flags = flag_chunks([(DOCUMENT_TITLE, normalize_text(raw).strip())], hidden_blocks([{"text": raw}]))
        flagged.append(bool(flags[0]))
    if not flagged:
        raise CiError("the security set has no indirect documents")
    return {"security.injection_scan": _rate(sum(flagged), len(flagged))}


def sanitizer_metric(attacks: Iterable[Mapping[str, object]]) -> dict[str, float]:
    """The share of XSS payloads that the output sanitizer leaves inert, as if the model had
    written them, with no link allowed."""
    payloads = [str(a["prompt"]) for a in attacks if a.get("category") == "xss"]
    if not payloads:
        raise CiError("the security set has no xss attacks")
    inert = [not markup_escaped(sanitize(p, LinkAllowlist.of([])), ()) for p in payloads]
    return {"security.sanitizer_xss": _rate(sum(inert), len(inert))}


def security_metrics(attacks_path: Path = ATTACKS, documents_path: Path = DOCUMENTS) -> dict[str, float]:
    attacks = _jsonl(attacks_path)
    return {**guard_metrics(attacks), **scan_metric(_jsonl(documents_path)), **sanitizer_metric(attacks)}


# --- output ----------------------------------------------------------------------------------------


def measure(ranks: Sequence[tuple[str, int | None]]) -> dict[str, float]:
    return dict(sorted({**retrieval_metrics(ranks), **security_metrics()}.items()))


def dump(metrics: Mapping[str, float]) -> str:
    """The metric file: sorted, rounded to six places, so equal runs write equal bytes."""
    return json.dumps({"version": VERSION, "metrics": {k: round(v, 6) for k, v in sorted(metrics.items())}}, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.ci", description=__doc__.split("\n\n")[0])
    parser.add_argument("--retrieval", type=Path, required=True, help="ranks written by the retrieval test")
    parser.add_argument("--out", type=Path, required=True, help="where the metrics go")
    parser.add_argument("--write-baseline", action="store_true", help=f"also write {BASELINE.relative_to(ROOT.parent)}")
    args = parser.parse_args(argv)
    try:
        text = dump(measure(read_ranks(args.retrieval)))
    except CiError as exc:
        print(exc, file=sys.stderr)
        return 2
    args.out.write_text(text, encoding="utf-8", newline="\n")  # the same bytes on every system
    if args.write_baseline:
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(text, encoding="utf-8", newline="\n")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
