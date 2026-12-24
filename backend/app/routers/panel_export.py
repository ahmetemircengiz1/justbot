"""The owners' export of the institution's data (SEC-135): conversations as stored (masked) and
the list of documents, each original downloadable. Also while the contract has ended, until the
data is deleted (`OwnerExport`); recent MFA, audited, POST behind the CSRF check like the audit
export."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import StreamingResponse

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import OwnerExport

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-export"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
DocumentId = Annotated[str, Path(min_length=1, max_length=40)]


# Line breaks to readers that split on more than "\n" (Python's splitlines, some JSONL tools):
# escaped, so every row stays one line. JSON only lets them appear inside strings, where the
# escape reads back as the same character.
_SEPARATORS = str.maketrans({"\u2028": "\\u2028", "\u2029": "\\u2029", "\x85": "\\u0085"})


async def _jsonl(rows: AsyncIterator[dict]) -> AsyncIterator[str]:
    async for row in rows:
        yield json.dumps(row, ensure_ascii=False).translate(_SEPARATORS) + "\n"


async def _export(request: Request, part: str, ctx) -> StreamingResponse:
    service = request.app.state.contract_export
    await service.record(ctx, part, ip_hash=request.app.state.sessions.ip_key(client_ip(request)))
    stamp = request.app.state.clock().strftime("%Y%m%dT%H%M%SZ")
    name = f"{part}-{ctx.institution_public_id}-{stamp}.jsonl"
    rows = service.rows(ctx, part, "/admin/api/institutions")
    return StreamingResponse(
        _jsonl(rows),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


JSONL = {**ERRORS, 200: {"content": {"application/x-ndjson": {}}}}


@router.post("/{institution_id}/export/conversations", responses=JSONL, response_class=StreamingResponse)
async def export_conversations(request: Request, ctx: OwnerExport) -> StreamingResponse:
    return await _export(request, "conversations", ctx)


@router.post("/{institution_id}/export/documents", responses=JSONL, response_class=StreamingResponse)
async def export_documents(request: Request, ctx: OwnerExport) -> StreamingResponse:
    return await _export(request, "documents", ctx)


@router.get(
    "/{institution_id}/export/bots/{bot_id}/documents/{document_id}/original",
    responses={**ERRORS, 200: {"content": {"application/octet-stream": {}}}},
    response_class=StreamingResponse,
)
async def export_original(request: Request, bot_id: BotId, document_id: DocumentId, ctx: OwnerExport) -> StreamingResponse:
    original = await request.app.state.sources.original(ctx, bot_id, document_id)
    return StreamingResponse(original.chunks, media_type=original.media_type, headers=original.headers())
