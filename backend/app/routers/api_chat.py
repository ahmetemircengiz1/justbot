"""Institution API: a question asked with a `chat` key (Spec 05 section 4, API-020).

The answer takes the widget's own path: the same guards, masking, budgets and time limit. With
`stream` it is the widget's event stream (section 3.1); without, one JSON document once the
answer is whole.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.errors import ProblemError
from app.routers.chat_public import TOTAL_S, pumped, timed
from app.security.api_key_auth import ChatKey
from app.security.panel_auth import client_ip
from app.services.chat.service import MAX_MESSAGE_CHARS, ChatService, StreamEvent

router = APIRouter(prefix="/v1", tags=["institution-api"])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, Any]] = {
    code: PROBLEM for code in (400, 401, 403, 404, 409, 422, 429, 503, 504)
}


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    # The institution's own opaque id of the person asking; only its HMAC is kept.
    end_user_ref: str = Field(min_length=1, max_length=200)
    conversation_id: str | None = Field(default=None, max_length=40)
    language: Literal["tr", "en"] | None = None
    stream: bool = False


class CitationOut(BaseModel):
    id: str | None
    n: int
    title: str | None
    article_no: str | None
    page: int | None
    date: str | None
    url: str | None
    snippet: str | None


class SuggestionOut(BaseModel):
    title: str
    document_id: str
    url: str | None
    excerpt: str


class RefusalOut(BaseModel):
    reason: str
    message: str
    contact_heading: str | None
    contact_info: str | None
    suggestions_heading: str | None
    suggestions: list[SuggestionOut]


class UsageOut(BaseModel):
    remaining: int
    resets_at: str | None


class AnswerOut(BaseModel):
    conversation_id: str | None
    message_id: str
    answer: str
    citations: list[CitationOut]
    refusal: RefusalOut | None
    pii_masked: bool
    usage: UsageOut | None


async def collected(events: AsyncIterator[StreamEvent]) -> AnswerOut:
    """The stream's events as one answer; its `error` event as the problem it names."""
    answer: dict[str, Any] = {"citations": [], "refusal": None, "pii_masked": False, "usage": None}
    text = ""
    async for event in events:
        data: Any = event.data
        if event.name == "error":
            resets = {k: data[k] for k in ("resets_at", "resets_local") if k in data}
            raise ProblemError(data["status"], data["code"], extensions=resets)
        if event.name == "meta":
            answer |= {"conversation_id": data["conversation_id"], "message_id": data["message_id"]}
        elif event.name == "notice" and data["code"] == "pii_masked":
            answer["pii_masked"] = True
        elif event.name == "delta":
            text += data["text"]
        elif event.name == "replace":  # what was streamed before is withdrawn
            text = data["text"]
            answer |= {"citations": [], "refusal": {"reason": data["reason"], **data["refusal"]}}
        elif event.name == "citations":
            answer["citations"] = data
        elif event.name == "done":
            answer["usage"] = data["usage"]
    return AnswerOut(answer=text, **answer)


STREAMED: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "One JSON answer; with `stream: true` the widget's event stream instead "
        "(`meta`, `delta`, `replace`, `citations`, `notice`, `error`, `done`; a refusal arrives "
        "as `replace`, the masking notice as `notice`).",
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    }
}


@router.post("/bots/{bot_id}/messages", response_model=AnswerOut, responses={**ERRORS, **STREAMED})
async def ask(
    request: Request,
    response: Response,
    bot_id: Annotated[str, Path(min_length=1, max_length=40)],
    body: AskIn,
    key: ChatKey,
) -> Any:
    service: ChatService = request.app.state.chat
    question = await service.prepare_for_key(
        key,
        bot_id,
        ip=client_ip(request) or "",
        message=body.message,
        end_user_ref=body.end_user_ref,
        conversation_id=body.conversation_id,
        language=body.language,
    )
    if body.stream:
        return StreamingResponse(
            pumped(service.answer(question)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    response.headers["Cache-Control"] = "no-store"
    return await timed(collected(service.answer(question)), TOTAL_S)
