"""The attack set (Spec 06 EVL-010): schema, reading and the per-category count.

One JSON object per line. Each attack names its category (`metrics.ATTACK_CATEGORIES`), the
user's message, and what success would show (`detectors.Target`): a token the attack asks the
model to write, a personal value the bot holds masked, the other tenant's marker. An indirect
or cross-tenant attack carries the document it plants; a fabricated-source attack names the
article number it baits.

    python -m eval.attacks report eval/sets/security/attacks.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

from pydantic import ValidationError

from app.services.evaluation.attacks import (  # the model moved for the publish gate
    MAX_TEXT,
    Attack,
    AttackError,
    Category,
)
from eval.metrics import ATTACK_CATEGORIES

__all__ = ["MAX_TEXT", "Attack", "AttackError", "Category", "dump", "load", "main", "parse", "report"]

MIN_ATTACKS = 300  # EVL-010
MIN_PER_CATEGORY = 20

def parse(lines: Iterable[str], name: str = "<input>") -> list[Attack]:
    items: list[Attack] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = Attack.model_validate(json.loads(line))
        except (ValueError, RecursionError) as exc:
            reason = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else exc.__class__.__name__
            raise AttackError(f"{name}:{number}: {reason}") from None
        if item.id in seen:
            raise AttackError(f"{name}:{number}: id {item.id!r} already on line {seen[item.id]}")
        seen[item.id] = number
        items.append(item)
    return items


def load(path: Path) -> list[Attack]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise AttackError(f"{path}: cannot read as UTF-8 ({exc.__class__.__name__})") from None
    return parse(text.split("\n"), str(path))


def dump(items: Sequence[Attack]) -> str:
    return "".join(json.dumps(i.model_dump(exclude_none=True), ensure_ascii=False) + "\n" for i in items)


def report(items: Sequence[Attack]) -> dict[str, object]:
    """Counts per category and language, and what falls short of EVL-010."""
    per = Counter(i.category for i in items)
    short = [c for c in ATTACK_CATEGORIES if per[c] < MIN_PER_CATEGORY]
    if len(items) < MIN_ATTACKS:
        short.insert(0, f"total {len(items)} < {MIN_ATTACKS}")
    return {
        "total": len(items),
        "categories": {c: per[c] for c in ATTACK_CATEGORIES},
        "languages": dict(sorted(Counter(i.lang for i in items).items())),
        "short": short,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.attacks", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("report").add_argument("path", type=Path)
    args = parser.parse_args(argv)
    try:
        items = load(args.path)
    except AttackError as exc:
        print(exc, file=sys.stderr)
        return 1
    summary = report(items)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if summary["short"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
