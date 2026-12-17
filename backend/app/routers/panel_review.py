"""Panel: a bot's review queue of flagged chunks (ING-041; editors and owners, Spec 05 Kaynaklar).

Thin shell over `ReviewService`. A chunk is named by its document, version
number and ordinal; the service checks all three against the caller's bot.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict

from app.schemas.review import ReviewItemOut, ReviewQueueOut, ReviewStatus, review_item_out
from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import Editor
from app.services.content.review import MAX_ORDINAL, MAX_VERSION_NO

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-review"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM, 422: PROBLEM}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
DocumentId = Annotated[str, Path(min_length=1, max_length=40)]
VersionNo = Annotated[int, Path(ge=1, le=MAX_VERSION_NO)]
Ordinal = Annotated[int, Path(ge=0, le=MAX_ORDINAL)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
# The panel shows the latest first: a bot's newest jobs and documents are the ones being watched.
Order = Annotated[Literal["oldest", "newest"], Query()]


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]


@router.get("/{institution_id}/bots/{bot_id}/review-queue", responses=ERRORS)
async def list_review_queue(
    request: Request,
    bot_id: BotId,
    ctx: Editor,
    status: ReviewStatus = "pending",
    limit: Limit = 50,
    cursor: Cursor = None,
    order: Order = "oldest",
) -> ReviewQueueOut:
    page = await request.app.state.review.list(
        ctx, bot_id, status=status, limit=limit, cursor=cursor, newest=order == "newest"
    )
    return ReviewQueueOut(items=[review_item_out(item) for item in page.items], next_cursor=page.next_cursor)


@router.post(
    "/{institution_id}/bots/{bot_id}/review-queue/{document_id}/versions/{version_no}/chunks/{ordinal}",
    responses=ERRORS,
)
async def decide_review(
    request: Request,
    bot_id: BotId,
    document_id: DocumentId,
    version_no: VersionNo,
    ordinal: Ordinal,
    body: DecisionIn,
    ctx: Editor,
) -> ReviewItemOut:
    item = await request.app.state.review.decide(
        ctx,
        bot_id,
        document_id,
        version_no,
        ordinal,
        decision=body.decision,
        ip_hash=request.app.state.sessions.ip_key(client_ip(request)),
    )
    return review_item_out(item)
