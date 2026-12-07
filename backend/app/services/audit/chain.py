"""Audit log writes and hash-chain verification (ARC-030).

Rows are linked by the database trigger; this module only appends and
verifies. `metadata` must not contain personal data or user text.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ids import uuid7
from app.models import AuditLog

_VERIFY_SQL = text(
    r"""
    SELECT chain_index,
           row_hash = audit_row_hash(prev_hash, id, institution_id, chain_index, actor_type, actor_id,
                                     action, target, metadata, ip_hash, created_at) AS self_ok,
           prev_hash = coalesce(lag(row_hash) OVER w,
                                '\x0000000000000000000000000000000000000000000000000000000000000000'::bytea) AS link_ok,
           chain_index = row_number() OVER w AS index_ok
      FROM audit_log
     WHERE institution_id = :institution_id
    WINDOW w AS (ORDER BY chain_index)
     ORDER BY chain_index
    """
)


@dataclass(frozen=True)
class ChainReport:
    rows: int
    broken: tuple[int, ...]

    @property
    def intact(self) -> bool:
        return not self.broken


async def record(
    session: AsyncSession,
    *,
    institution_id: uuid.UUID,
    actor_type: str,
    action: str,
    actor_id: str | None = None,
    target: str | None = None,
    metadata: dict[str, Any] | None = None,
    ip_hash: str | None = None,
) -> uuid.UUID:
    row = AuditLog(
        id=uuid7(),
        institution_id=institution_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        target=target,
        metadata_=metadata or {},
        ip_hash=ip_hash,
    )
    session.add(row)
    await session.flush()
    return row.id


async def verify_chain(session: AsyncSession, institution_id: uuid.UUID) -> ChainReport:
    """Report chain positions whose digest, link to the previous row, or numbering is wrong."""
    result = await session.execute(_VERIFY_SQL, {"institution_id": institution_id})
    broken: list[int] = []
    count = 0
    for chain_index, self_ok, link_ok, index_ok in result:
        count += 1
        if not (self_ok and link_ok and index_ok):
            broken.append(chain_index)
    return ChainReport(rows=count, broken=tuple(broken))
