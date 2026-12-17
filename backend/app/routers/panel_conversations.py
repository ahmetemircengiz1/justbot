"""Panel: the institution's conversations, masked (Spec 05 section 6.1, issue #111; every member).

Thin shell over `ConversationBrowser`. Filters: bot, a thumbs-down answer, a refusal by the bot.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request

from app.schemas.conversations import ConversationDetailOut, ConversationsOut, conversation_out, detail_out
from app.security.panel_auth import require_csrf
from app.security.tenant_auth import AnyMember
from app.services.chat.conversations import ConversationFilters

router = APIRouter(
    prefix="/admin/api/institutions", tags=["panel-conversations"], dependencies=[Depends(require_csrf)]
)

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM}
ConversationId = Annotated[str, Path(min_length=1, max_length=40)]
BotFilter = Annotated[str | None, Query(min_length=1, max_length=40)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
Order = Annotated[Literal["oldest", "newest"], Query()]


@router.get("/{institution_id}/conversations", responses=ERRORS)
async def list_conversations(
    request: Request,
    ctx: AnyMember,
    bot_id: BotFilter = None,
    feedback: Annotated[Literal["down"] | None, Query()] = None,
    refused: bool = False,
    limit: Limit = 50,
    cursor: Cursor = None,
    order: Order = "oldest",
) -> ConversationsOut:
    filters = ConversationFilters(
        bot_public_id=bot_id, thumbs_down=feedback == "down", refused=refused, newest=order == "newest"
    )
    page = await request.app.state.conversations.list(ctx, filters, limit=limit, cursor=cursor)
    return ConversationsOut(items=[conversation_out(v) for v in page.items], next_cursor=page.next_cursor)


@router.get("/{institution_id}/conversations/{conversation_id}", responses=ERRORS)
async def get_conversation(
    request: Request,
    conversation_id: ConversationId,
    ctx: AnyMember,
    limit: Limit = 100,
    cursor: Cursor = None,
) -> ConversationDetailOut:
    detail = await request.app.state.conversations.get(ctx, conversation_id, limit=limit, cursor=cursor)
    return detail_out(detail)
