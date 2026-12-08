"""Reading the audit log: the owner's filtered list and export (ARC-030, API-006, Spec 05 6.1).

Rows leave the system only through `AuditEntry`: no hashes, no IP hash, and
metadata passed through `safe_metadata` (short tokens, numbers, booleans).
The newest rows come first, in chain order; a cursor names the last row
served (signed and bound to the institution's list).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.models import AuditLog
from app.security.cursor import CursorCodec, Position
from app.services.audit.chain import record as audit_record
from app.services.audit.safety import safe_metadata
from app.services.identity.members import MAX_PAGE, Page, TenantPrincipal

ACTION_FILTER = re.compile(r"[a-z_]{1,32}(\.[a-z_]{1,32})?")
ACTOR_FILTER = re.compile(r"(usr|key)_[0-9A-Za-z]{22}")
EXPORT_BATCH = 500
EXPORT_MAX_ROWS = 100_000
# The same lock the chain trigger takes for each append (migration 001).
_CHAIN_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('audit_log:' || :institution, 0))")


@dataclass(frozen=True)
class AuditFilter:
    action: str | None = None
    actor: str | None = None
    since: datetime | None = None
    until: datetime | None = None

    def checked(self) -> AuditFilter:
        if self.action is not None and ACTION_FILTER.fullmatch(self.action) is None:
            raise ProblemError(400, "invalid_request")
        if self.actor is not None and ACTOR_FILTER.fullmatch(self.actor) is None:
            raise ProblemError(400, "invalid_request")
        since, until = _utc(self.since), _utc(self.until)
        if since is not None and until is not None and since > until:
            raise ProblemError(400, "invalid_request")
        return AuditFilter(self.action, self.actor, since, until)

    def apply(self, query: Select) -> Select:
        if self.action is not None:
            if "." in self.action:
                query = query.where(AuditLog.action == self.action)
            else:  # a category: "member" matches member.role_changed, member.removed, ...
                query = query.where(AuditLog.action.startswith(self.action + ".", autoescape=True))
        if self.actor is not None:
            query = query.where(AuditLog.actor_id == self.actor)
        if self.since is not None:
            query = query.where(AuditLog.created_at >= self.since)
        if self.until is not None:
            query = query.where(AuditLog.created_at < self.until)
        return query


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    try:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    except (OverflowError, ValueError):  # e.g. 0001-01-01T00:00+01:00 has no UTC form
        raise ProblemError(400, "invalid_request") from None


@dataclass(frozen=True)
class AuditEntry:
    chain_index: int
    created_at: datetime
    actor_type: str
    actor_id: str | None
    action: str
    target: str | None
    metadata: dict[str, Any]


def _entry(row: AuditLog) -> AuditEntry:
    return AuditEntry(
        row.chain_index, row.created_at, row.actor_type, row.actor_id, row.action, row.target, safe_metadata(row.metadata_)
    )


class AuditLogService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock

    def _list_name(self, ctx: TenantPrincipal) -> str:
        return f"audit/{ctx.institution_public_id}"

    async def list(
        self, ctx: TenantPrincipal, filters: AuditFilter, *, limit: int, cursor: str | None
    ) -> Page[AuditEntry]:
        filters = filters.checked()
        after: Position | None = None
        if cursor is not None:
            after = self._cursors.decode(self._list_name(ctx), cursor)
            if after is None:
                raise ProblemError(400, "invalid_request")
        limit = max(1, min(limit, MAX_PAGE))
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            below = await self._index_of(s, ctx.institution_id, after.id) if after is not None else None
            if after is not None and below is None:
                raise ProblemError(400, "invalid_request")
            rows = await self._batch(s, ctx.institution_id, filters, below, limit + 1)
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = self._cursors.encode(self._list_name(ctx), Position(last.created_at, last.id))
        return Page([_entry(r) for r in items], next_cursor)

    async def export(
        self, ctx: TenantPrincipal, filters: AuditFilter, *, fmt: str, ip_hash: str | None
    ) -> tuple[int, AsyncIterator[AuditEntry]]:
        """Record the export, then return the exact row count and the rows (newest first) below it.

        The chain is held still (its own append lock) while the rows are counted and the export
        recorded, so the count is exact and the export's own entry is the upper bound. An export
        over EXPORT_MAX_ROWS is refused rather than cut short. Rows are then read in short
        transactions; no connection is held while the client reads."""
        filters = filters.checked()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await s.execute(_CHAIN_LOCK, {"institution": str(ctx.institution_id)})
            query = select(func.count()).select_from(AuditLog).where(AuditLog.institution_id == ctx.institution_id)
            rows = (await s.execute(filters.apply(query))).scalar_one()
            if rows > EXPORT_MAX_ROWS:
                raise ProblemError(400, "export_too_large")
            own = await audit_record(
                s,
                institution_id=ctx.institution_id,
                actor_type="user",
                actor_id=ctx.user_public_id,
                action="audit.exported",
                metadata={"format": fmt, "filtered": filters != AuditFilter(), "rows": rows},
                ip_hash=ip_hash,
            )
            head = await self._index_of(s, ctx.institution_id, own)
        return rows, self._stream(ctx, filters, head, rows)

    async def _stream(
        self, ctx: TenantPrincipal, filters: AuditFilter, below: int, expected: int
    ) -> AsyncIterator[AuditEntry]:
        sent = 0
        while sent < expected:
            async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
                rows = await self._batch(s, ctx.institution_id, filters, below, min(EXPORT_BATCH, expected - sent))
            if not rows:
                break
            for row in rows:
                yield _entry(row)
            sent += len(rows)
            below = rows[-1].chain_index
        if sent != expected:
            # Append-only rows below the bound cannot vanish; if they did, abort the body so
            # the client sees a broken transfer instead of a short file that looks complete.
            raise RuntimeError("audit export ended short of its counted rows")

    @staticmethod
    async def _index_of(s: AsyncSession, institution_id: uuid.UUID, row_id: uuid.UUID) -> int | None:
        return (
            await s.execute(
                select(AuditLog.chain_index).where(AuditLog.institution_id == institution_id, AuditLog.id == row_id)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def _batch(
        s: AsyncSession, institution_id: uuid.UUID, filters: AuditFilter, below: int | None, size: int
    ) -> list[AuditLog]:
        query = select(AuditLog).where(AuditLog.institution_id == institution_id)
        if below is not None:
            query = query.where(AuditLog.chain_index < below)
        query = filters.apply(query).order_by(AuditLog.chain_index.desc()).limit(size)
        return list((await s.execute(query)).scalars())
