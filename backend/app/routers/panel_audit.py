"""Panel: an institution's audit log, filtered list and export (ARC-030, API-006, Spec 05 6.1).

Owners only; the export needs a recent TOTP (SEC-045) and is itself audited.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import Owner, OwnerRecentMfa
from app.services.audit.log import AuditEntry, AuditFilter

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-audit"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM}
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
ActionQ = Annotated[str | None, Query(max_length=65)]
ActorQ = Annotated[str | None, Query(max_length=64)]
CSV_FIELDS = ("chain_index", "created_at", "actor_type", "actor_id", "action", "target", "metadata")
FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


class AuditEntryOut(BaseModel):
    chain_index: int
    created_at: datetime
    actor_type: Literal["user", "staff", "system", "api_key"]
    actor_id: str | None
    action: str
    target: str | None
    metadata: dict[str, Any]


class AuditPageOut(BaseModel):
    items: list[AuditEntryOut]
    next_cursor: str | None


def _out(entry: AuditEntry) -> AuditEntryOut:
    return AuditEntryOut(
        chain_index=entry.chain_index,
        created_at=entry.created_at,
        actor_type=entry.actor_type,  # type: ignore[arg-type]
        actor_id=entry.actor_id,
        action=entry.action,
        target=entry.target,
        metadata=entry.metadata,
    )


def _cell(value: Any) -> str:
    """A CSV cell a spreadsheet will not run as a formula."""
    text = "" if value is None else value if isinstance(value, str) else str(value)
    return "'" + text if text.startswith(FORMULA_LEAD) else text


def _csv_row(entry: AuditEntry) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(
        [
            _cell(entry.chain_index),
            _cell(entry.created_at.isoformat()),
            _cell(entry.actor_type),
            _cell(entry.actor_id),
            _cell(entry.action),
            _cell(entry.target),
            _cell(json.dumps(entry.metadata, sort_keys=True, ensure_ascii=False)),
        ]
    )
    return buffer.getvalue()


async def _csv(entries: AsyncIterator[AuditEntry]) -> AsyncIterator[str]:
    yield ",".join(CSV_FIELDS) + "\r\n"
    async for entry in entries:
        yield _csv_row(entry)


async def _jsonl(entries: AsyncIterator[AuditEntry]) -> AsyncIterator[str]:
    async for entry in entries:
        yield _out(entry).model_dump_json() + "\n"


@router.get("/{institution_id}/audit", responses=ERRORS)
async def list_audit_log(
    request: Request,
    ctx: Owner,
    action: ActionQ = None,
    actor: ActorQ = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> AuditPageOut:
    page = await request.app.state.audit.list(ctx, AuditFilter(action, actor, since, until), limit=limit, cursor=cursor)
    return AuditPageOut(items=[_out(e) for e in page.items], next_cursor=page.next_cursor)


class ExportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["csv", "jsonl"] = "csv"
    action: str | None = Field(default=None, max_length=65)
    actor: str | None = Field(default=None, max_length=64)
    since: datetime | None = None
    until: datetime | None = None


# POST, not GET: an export writes its own audit entry, so it sits behind the CSRF check
# and is never triggered by a prefetch or a plain link.
@router.post(
    "/{institution_id}/audit/export",
    responses={**ERRORS, 200: {"content": {"text/csv": {}, "application/x-ndjson": {}}}},
    response_class=StreamingResponse,
)
async def export_audit_log(request: Request, body: ExportIn, ctx: OwnerRecentMfa) -> StreamingResponse:
    ip_hash = request.app.state.sessions.ip_key(client_ip(request))
    filters = AuditFilter(body.action, body.actor, body.since, body.until)
    rows, entries = await request.app.state.audit.export(ctx, filters, fmt=body.format, ip_hash=ip_hash)
    stamp = request.app.state.clock().strftime("%Y%m%dT%H%M%SZ")
    name = f"audit-{ctx.institution_public_id}-{stamp}.{body.format}"
    media = "text/csv; charset=utf-8" if body.format == "csv" else "application/x-ndjson"
    stream = _csv(entries) if body.format == "csv" else _jsonl(entries)
    headers = {"Content-Disposition": f'attachment; filename="{name}"', "X-Audit-Export-Rows": str(rows)}
    return StreamingResponse(stream, media_type=media, headers=headers)
