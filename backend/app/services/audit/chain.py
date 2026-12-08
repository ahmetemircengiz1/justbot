"""Audit log writes and hash-chain verification (ARC-030).

Rows are linked by the database trigger; this module only appends and
verifies. `metadata` must not contain personal data or user text.

A chain alone cannot reveal rows cut from its end. `ChainReport.head` is the
anchor to export periodically (outside the database); passing the last
exported anchor as `expected_head` detects truncation back past it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ids import uuid7
from app.models import AuditLog
from app.services.audit.safety import check_metadata

_VERIFY_SQL = text(
    r"""
    SELECT chain_index,
           row_hash,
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


_CURRENT_TENANT_SQL = text("SELECT app_current_institution()")


class TenantMismatch(ValueError):
    """verify_chain was asked about an institution other than the session's tenant."""


@dataclass(frozen=True)
class ChainHead:
    chain_index: int
    row_hash: bytes


@dataclass(frozen=True)
class ChainReport:
    rows: int
    broken: tuple[int, ...]
    head: ChainHead | None
    truncated: bool

    @property
    def intact(self) -> bool:
        """True only for a non-empty chain with no broken rows that still reaches the expected head."""
        return self.rows > 0 and not self.broken and not self.truncated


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
    check_metadata(metadata)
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


async def verify_chain(
    session: AsyncSession, institution_id: uuid.UUID, expected_head: ChainHead | None = None
) -> ChainReport:
    """Report positions whose digest, link or numbering is wrong, and whether the chain was cut short."""
    current = (await session.execute(_CURRENT_TENANT_SQL)).scalar_one_or_none()
    if current is not None and current != institution_id:
        raise TenantMismatch("session tenant differs from the institution being verified")
    result = await session.execute(_VERIFY_SQL, {"institution_id": institution_id})
    broken: list[int] = []
    hashes: dict[int, bytes] = {}
    for chain_index, row_hash, self_ok, link_ok, index_ok in result:
        hashes[chain_index] = bytes(row_hash)
        if not (self_ok and link_ok and index_ok):
            broken.append(chain_index)
    head = ChainHead(max(hashes), hashes[max(hashes)]) if hashes else None
    truncated = expected_head is not None and hashes.get(expected_head.chain_index) != expected_head.row_hash
    return ChainReport(rows=len(hashes), broken=tuple(broken), head=head, truncated=truncated)
