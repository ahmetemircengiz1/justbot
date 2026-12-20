"""Panel: a bot's sources — file uploads, notes, original downloads (ING-010, ING-011, ING-054, SEC-070-072).

The upload route declares no body parameter on purpose: FastAPI would read
(and buffer) a declared body before the role dependency runs. The raw body is
read only inside the handler, after `Editor` passed, and streamed to the
service. The file's name travels in `X-Filename` (percent-encoded UTF-8) and is
display metadata only; its type is decided from the bytes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, Path, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import ClientDisconnect

from app.errors import ProblemError
from app.i18n.messages import negotiate_language
from app.schemas.sources import SourceCreatedOut, source_created_out
from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import AnyMember, Editor
from app.services.content.sources import MAX_TITLE, NOTE_MAX_CHARS

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-sources"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {
    400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 408: PROBLEM, 409: PROBLEM, 413: PROBLEM, 415: PROBLEM,
    422: PROBLEM, 429: PROBLEM, 503: PROBLEM,
}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
SourceId = Annotated[str, Path(min_length=1, max_length=40)]
DocumentId = Annotated[str, Path(min_length=1, max_length=40)]
# Percent-encoded, so up to three characters per byte of a 255-character name.
FilenameHeader = Annotated[str, Header(alias="X-Filename", min_length=1, max_length=3 * 4 * 255)]
UPLOAD_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE)]
    body_markdown: Annotated[str, Field(min_length=1, max_length=NOTE_MAX_CHARS + 2000)]
    pinned: bool = False


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


def _declared_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if raw is None:
        return None
    if not raw.isascii() or not raw.isdigit():
        raise ProblemError(400, "invalid_request")
    return int(raw)


def _filename(x_filename: str) -> str:
    # The contract is percent-encoding: raw non-ASCII would arrive decoded as Latin-1, garbled.
    if not all(" " <= ch <= "~" for ch in x_filename):
        raise ProblemError(400, "invalid_request")
    try:
        return unquote(x_filename, errors="strict")
    except UnicodeDecodeError:
        raise ProblemError(400, "invalid_request") from None


async def _body(request: Request) -> AsyncIterator[bytes]:
    try:
        async for chunk in request.stream():
            if chunk:
                yield chunk
    except ClientDisconnect:
        raise ProblemError(400, "invalid_request") from None


@router.post(
    "/{institution_id}/bots/{bot_id}/sources/files", status_code=201, responses=ERRORS, openapi_extra=UPLOAD_BODY
)
async def upload_file(request: Request, bot_id: BotId, ctx: Editor, x_filename: FilenameHeader) -> SourceCreatedOut:
    created = await request.app.state.sources.upload_file(
        ctx,
        bot_id,
        filename=_filename(x_filename),
        body=_body(request),
        declared_length=_declared_length(request),
        ip_hash=_ip_hash(request),
    )
    return source_created_out(created, negotiate_language(request.headers.get("accept-language")))


@router.post("/{institution_id}/bots/{bot_id}/sources/notes", status_code=201, responses=ERRORS)
async def create_note(request: Request, bot_id: BotId, body: NoteIn, ctx: Editor) -> SourceCreatedOut:
    created = await request.app.state.sources.create_note(
        ctx, bot_id, title=body.title, body_markdown=body.body_markdown, pinned=body.pinned, ip_hash=_ip_hash(request)
    )
    return source_created_out(created, negotiate_language(request.headers.get("accept-language")))


@router.post("/{institution_id}/bots/{bot_id}/sources/{source_id}/approve", status_code=204, responses=ERRORS)
async def approve_source(request: Request, bot_id: BotId, source_id: SourceId, ctx: Editor) -> Response:
    """Let in a source an API key pushed: it can be found, and so can its later versions (ING-101)."""
    await request.app.state.approvals.approve(ctx, bot_id, source_id, ip_hash=_ip_hash(request))
    return Response(status_code=204)


@router.get(
    "/{institution_id}/bots/{bot_id}/documents/{document_id}/original",
    responses={**ERRORS, 200: {"content": {"application/octet-stream": {}}}},
    response_class=StreamingResponse,
)
async def download_original(request: Request, bot_id: BotId, document_id: DocumentId, ctx: AnyMember) -> StreamingResponse:
    original = await request.app.state.sources.original(ctx, bot_id, document_id)
    return StreamingResponse(original.chunks, media_type=original.media_type, headers=original.headers())
