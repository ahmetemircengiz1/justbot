"""Panel: conflicts between a bot's passages (ING-061). Reading for every member; deciding for
editors and owners. Finding one never blocks search."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import AnyMember, Editor
from app.services.content.conflict_store import ConflictSide, ConflictView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-conflicts"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
ConflictId = Annotated[str, Path(min_length=1, max_length=40)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
Status = Literal["open", "resolved", "dismissed"]


class ConflictDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Status


class ConflictSideOut(BaseModel):
    document_id: str
    document_title: str
    version_no: int
    ordinal: int
    published_at: datetime | None
    value: str
    excerpt: str


class ConflictOut(BaseModel):
    id: str
    kind: Literal["date", "amount", "percent", "duration", "count"]
    topic: str
    status: Status
    detected_at: datetime
    resolved_at: datetime | None
    a: ConflictSideOut
    b: ConflictSideOut


class ConflictsOut(BaseModel):
    items: list[ConflictOut]
    next_cursor: str | None


def _side(side: ConflictSide) -> ConflictSideOut:
    return ConflictSideOut(
        document_id=side.document_public_id,
        document_title=side.document_title,
        version_no=side.version_no,
        ordinal=side.ordinal,
        published_at=side.published_at,
        value=side.value,
        excerpt=side.excerpt,
    )


def conflict_out(view: ConflictView) -> ConflictOut:
    return ConflictOut(
        id=view.public_id,
        kind=view.kind,  # type: ignore[arg-type]
        topic=view.topic,
        status=view.status,  # type: ignore[arg-type]
        detected_at=view.detected_at,
        resolved_at=view.resolved_at,
        a=_side(view.a),
        b=_side(view.b),
    )


@router.get("/{institution_id}/bots/{bot_id}/conflicts", responses=ERRORS)
async def list_conflicts(
    request: Request, bot_id: BotId, ctx: AnyMember, status: Status = "open", limit: Limit = 50, cursor: Cursor = None
) -> ConflictsOut:
    page = await request.app.state.conflicts.list(ctx, bot_id, status=status, limit=limit, cursor=cursor)
    return ConflictsOut(items=[conflict_out(v) for v in page.items], next_cursor=page.next_cursor)


@router.post("/{institution_id}/bots/{bot_id}/conflicts/{conflict_id}", responses=ERRORS)
async def decide_conflict(
    request: Request, bot_id: BotId, conflict_id: ConflictId, body: ConflictDecisionIn, ctx: Editor
) -> ConflictOut:
    ip_hash = request.app.state.sessions.ip_key(client_ip(request))
    view = await request.app.state.conflicts.decide(ctx, bot_id, conflict_id, status=body.status, ip_hash=ip_hash)
    return conflict_out(view)
