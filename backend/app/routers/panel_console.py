"""Panel: a bot's test console (Spec 05 section 6.1; editors and owners; issue #109).

Thin shell over `TestConsole`: the question goes through the widget's pipeline, guards and
budget, and nothing is stored.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field

from app.schemas.console import ConsoleOut, console_out
from app.security.panel_auth import require_csrf
from app.security.tenant_auth import Editor
from app.services.chat.service import MAX_MESSAGE_CHARS

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-console"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {
    400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 422: PROBLEM, 429: PROBLEM, 503: PROBLEM,
}
BotId = Annotated[str, Path(min_length=1, max_length=40)]


class ConsoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    language: Literal["tr", "en"] | None = None


@router.post("/{institution_id}/bots/{bot_id}/console", responses=ERRORS)
async def ask_console(request: Request, bot_id: BotId, body: ConsoleIn, ctx: Editor) -> ConsoleOut:
    answer = await request.app.state.console.ask(ctx, bot_id, body.question, body.language)
    return console_out(answer)
