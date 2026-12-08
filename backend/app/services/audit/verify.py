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


def read_anchors(path: Path) -> dict[uuid.UUID, ChainHead]:
    """The latest anchor per institution; a damaged file is an error, never silently skipped."""
    anchors: dict[uuid.UUID, ChainHead] = {}
    if not path.exists():
        return anchors
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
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
