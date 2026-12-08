"""Operator check of every institution's audit chain, with exported head anchors (ARC-030).

A hash chain cannot show rows cut from its end by itself. Each run appends
the current head of every chain to an anchor file kept outside the database
(JSON lines); the next run reads the latest anchor per institution back as
the expected head, so a chain cut back past a recorded head is reported.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from app.db import Database
from app.models import Institution
from app.services.audit.chain import ChainHead, verify_chain


@dataclass(frozen=True)
class ChainResult:
    institution_id: uuid.UUID
    slug: str
    rows: int
    broken: tuple[int, ...]
    truncated: bool
    head: ChainHead | None

    @property
    def ok(self) -> bool:
        return not self.broken and not self.truncated


class AnchorFileError(ValueError):
    """The anchor file exists but cannot be trusted as written by this tool."""


def read_anchors(path: Path, *, init: bool = False) -> dict[uuid.UUID, ChainHead]:
    """The latest anchor per institution; a damaged file is an error, never silently skipped.

    A missing file is an error too unless `init` (the first run): a mistyped path must not
    quietly turn truncation detection off."""
    anchors: dict[uuid.UUID, ChainHead] = {}
    if not path.exists():
        if init:
            return anchors
        raise AnchorFileError("anchor file not found (pass --init only for the very first run)")
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise AnchorFileError(f"anchor file cannot be read ({type(exc).__name__})") from exc
    for number, line in enumerate(content.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            institution = uuid.UUID(item["institution_id"])
            head = ChainHead(int(item["chain_index"]), bytes.fromhex(item["row_hash"]))
        except (ValueError, KeyError, TypeError) as exc:
            raise AnchorFileError(f"anchor file line {number} is not a valid anchor") from exc
        previous = anchors.get(institution)
        if previous is None or head.chain_index >= previous.chain_index:
            anchors[institution] = head
    return anchors


def anchor_line(result: ChainResult, at: datetime) -> str | None:
    if result.head is None:
        return None
    return json.dumps(
        {
            "institution_id": str(result.institution_id),
            "slug": result.slug,
            "chain_index": result.head.chain_index,
            "row_hash": result.head.row_hash.hex(),
            "verified_at": at.isoformat(),
        },
        sort_keys=True,
    )


async def verify_all(
    db: Database, anchors: dict[uuid.UUID, ChainHead], *, slug: str | None = None
) -> list[ChainResult]:
    """Verify each institution's chain (or one, by slug) against its last anchor."""
    results: list[ChainResult] = []
    async with db.sessions() as s, s.begin():
        query = select(Institution.id, Institution.slug).order_by(Institution.slug)
        if slug is not None:
            query = query.where(Institution.slug == slug)
        institutions = (await s.execute(query)).all()
        for institution_id, institution_slug in institutions:
            expected = anchors.get(institution_id)
            report = await verify_chain(s, institution_id, expected_head=expected)
            results.append(
                ChainResult(institution_id, institution_slug, report.rows, report.broken, report.truncated, report.head)
            )
    return results


def check_writable(path: Path) -> None:
    """Fail before any work when the new anchors could not be stored."""
    import os

    target = path if path.exists() else path.parent
    if not target.exists() or (path.exists() and not path.is_file()) or not os.access(target, os.W_OK):
        raise AnchorFileError("anchor file is not writable here (mount a writable directory for it)")


def append_anchors(path: Path, lines: list[str]) -> None:
    """Append whole lines; a file whose last line lacks its newline gets one first."""
    if not lines:
        return
    try:
        needs_break = path.exists() and path.stat().st_size > 0 and not path.read_bytes().endswith(b"\n")
        with path.open("a", encoding="utf-8") as anchor_file:
            anchor_file.write(("\n" if needs_break else "") + "\n".join(lines) + "\n")
    except OSError as exc:
        raise AnchorFileError(f"anchor file cannot be written ({type(exc).__name__})") from exc
