"""Panel: knowledge gaps, the questions bots could not answer (RAG-141, issue #114; Editor+).

Thin shell over `GapBrowser`. Resolving a gap writes an institution note on its bot, with every
check a note gets, and closes the gap.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.i18n.messages import negotiate_language
from app.schemas.sources import SourceCreatedOut, source_created_out
from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import Editor
from app.services.chat.gaps import MAX_GAPS_LISTED, GapView
from app.services.content.sources import MAX_TITLE, NOTE_MAX_CHARS

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-gaps"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {
    400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM, 413: PROBLEM, 422: PROBLEM, 429: PROBLEM,
    503: PROBLEM,
}
GapId = Annotated[str, Path(min_length=1, max_length=40)]


class GapOut(BaseModel):
    id: str
    bot_id: str
    bot_name: str
    status: Literal["open", "resolved"]
    count: int
    first_seen_at: datetime
    last_seen_at: datetime
    questions: list[str]
    resolved_at: datetime | None
    resolved_by: str | None
    note_document_id: str | None
    note_title: str | None


class GapsOut(BaseModel):
    items: list[GapOut]


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE)]
    body_markdown: Annotated[str, Field(min_length=1, max_length=NOTE_MAX_CHARS + 2000)]


class ResolvedOut(BaseModel):
    gap_id: str
    resolved: bool
    note: SourceCreatedOut


def _out(view: GapView) -> GapOut:
    return GapOut(
        id=view.public_id,
        bot_id=view.bot_public_id,
        bot_name=view.bot_name,
        status=view.status,  # type: ignore[arg-type]
        count=view.count,
        first_seen_at=view.first_seen_at,
        last_seen_at=view.last_seen_at,
        questions=view.questions,
        resolved_at=view.resolved_at,
        resolved_by=view.resolved_by,
        note_document_id=view.note_document_public_id,
        note_title=view.note_title,
    )


@router.get("/{institution_id}/knowledge-gaps", responses=ERRORS)
async def list_gaps(
    request: Request,
    ctx: Editor,
    status: Annotated[Literal["open", "resolved"], Query()] = "open",
    bot_id: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_GAPS_LISTED)] = 50,
) -> GapsOut:
    gaps = await request.app.state.gaps.list(ctx, status=status, bot_public_id=bot_id, limit=limit)
    return GapsOut(items=[_out(g) for g in gaps])


@router.post("/{institution_id}/knowledge-gaps/{gap_id}/resolve", status_code=201, responses=ERRORS)
async def resolve_gap(request: Request, gap_id: GapId, body: ResolveIn, ctx: Editor) -> ResolvedOut:
    resolution = await request.app.state.gaps.resolve(
        ctx,
        gap_id,
        title=body.title,
        body_markdown=body.body_markdown,
        ip_hash=request.app.state.sessions.ip_key(client_ip(request)),
    )
    return ResolvedOut(
        gap_id=resolution.gap_public_id,
        resolved=resolution.resolved,
        note=source_created_out(resolution.note, negotiate_language(request.headers.get("accept-language"))),
    )
