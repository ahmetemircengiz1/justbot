"""Chat gate: one question, answered as Server-Sent Events (Spec 05 section 3.1, API-010, API-011).

Every check that can refuse the question runs before the stream starts and answers with an
ordinary problem+json response (401, 403, 404, 429, 503). Once streaming, the answer is produced
by a task of its own and the response reads its events from a queue: a comment line keeps the
connection alive every 15 seconds while nothing is ready, the whole answer is cut after 60 seconds
(an `error` event), and a client that disconnects cancels the task, so generation stops and what
was billed is still booked (the metered providers settle on cancel).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Path, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.errors import ProblemError
from app.security.panel_auth import client_ip
from app.models.chat import FEEDBACK_REASONS, MAX_FEEDBACK_COMMENT_CHARS
from app.services.chat.helpers import ChatHelpers, FeedbackIn
from app.services.chat.service import MAX_MESSAGE_CHARS, ChatService, Question, StreamEvent, Unrouted
from app.routers.widget_public import bearer

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/chat", tags=["chat"])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {
    400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 429: PROBLEM, 503: PROBLEM,
}
KEEPALIVE_S = 15.0  # API-010
TOTAL_S = 60.0  # API-010
_END = object()


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    bot_id: str | None = Field(default=None, max_length=40)
    conversation_id: str | None = Field(default=None, max_length=40)
    language: Literal["tr", "en"] | None = None


def frame(event: StreamEvent) -> bytes:
    return f"event: {event.name}\ndata: {json.dumps(event.data, ensure_ascii=False, separators=(',', ':'))}\n\n".encode()


async def pumped(
    events: AsyncIterator[StreamEvent], *, keepalive_s: float = KEEPALIVE_S, total_s: float = TOTAL_S
) -> AsyncIterator[bytes]:
    """The events as SSE frames, produced by their own task: keep-alive comments while waiting,
    an `error` event at the deadline, and the producer cancelled however the response ends."""
    queue: asyncio.Queue[object] = asyncio.Queue()

    async def produce() -> None:
        try:
            async for event in events:
                await queue.put(event)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # an `error` event, never a broken stream without an end
            logger.error("chat_stream_failed error=%s", type(error).__name__)
            await queue.put(StreamEvent("error", {"code": "internal", "status": 500}))
        finally:
            await queue.put(_END)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + total_s
    producer = asyncio.create_task(produce())
    try:
        while True:
            left = deadline - loop.time()
            if left <= 0:
                # What the producer already queued goes out first: an answer that ended just
                # inside the limit is not reported as a timeout.
                while not queue.empty():
                    item = queue.get_nowait()
                    if item is _END:
                        return
                    yield frame(item)  # type: ignore[arg-type]
                    if item.name == "done":  # type: ignore[attr-defined]
                        return  # the answer is whole; only the producer's last steps remain
                logger.warning("chat_stream_timeout")
                yield frame(StreamEvent("error", {"code": "request_timeout", "status": 504}))
                return
            try:
                item = await asyncio.wait_for(queue.get(), timeout=min(keepalive_s, left))
            except TimeoutError:
                if loop.time() < deadline:
                    yield b": keep-alive\n\n"
                continue
            if item is _END:
                return
            yield frame(item)  # type: ignore[arg-type]
    finally:
        producer.cancel()
        try:
            await producer
        except asyncio.CancelledError:
            # The producer's own cancel is expected; a cancel of this task goes on.
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
        except Exception:  # the producer reports its own failures as an `error` event
            pass


async def timed[T](answer: Awaitable[T], total_s: float) -> T:
    """The whole answer within the stream's time limit, for a caller that does not stream."""
    try:
        async with asyncio.timeout(total_s):
            return await answer
    except TimeoutError:
        logger.warning("chat_answer_timeout")
        raise ProblemError(504, "request_timeout") from None


@router.post("/messages", status_code=200, responses=ERRORS)
async def post_message(
    body: MessageIn,
    request: Request,
    authorization: Annotated[str | None, Header(max_length=512)] = None,
) -> StreamingResponse:
    # PUBLIC ENDPOINT: the widget session token (Bearer) is the credential, re-checked per question; chat origin only.
    service: ChatService = request.app.state.chat
    question: Question | Unrouted = await service.prepare(
        bearer(authorization),
        request_origin=request.headers.get("origin"),
        ip=client_ip(request),
        message=body.message,
        bot_id=body.bot_id,
        conversation_id=body.conversation_id,
        language=body.language,
    )
    return StreamingResponse(
        pumped(service.answer(question)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# --- helper calls (#96) ---------------------------------------------------------------------------

FeedbackReason = Literal[FEEDBACK_REASONS]  # type: ignore[valid-type]


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1, max_length=40)
    rating: Literal["up", "down"]
    reason_code: FeedbackReason | None = None  # type: ignore[valid-type]
    comment: str | None = Field(default=None, max_length=MAX_FEEDBACK_COMMENT_CHARS)


class SourceOut(BaseModel):
    id: str
    title: str | None
    article_no: str | None
    page: int | None
    date: str | None
    url: str | None
    snippet: str | None


@router.post("/feedback", status_code=204, responses=ERRORS)
async def post_feedback(
    body: FeedbackBody,
    request: Request,
    authorization: Annotated[str | None, Header(max_length=512)] = None,
) -> Response:
    # PUBLIC ENDPOINT: the widget session token (Bearer) is the credential; only the session's own answers.
    helpers: ChatHelpers = request.app.state.chat_helpers
    await helpers.feedback(
        bearer(authorization),
        request_origin=request.headers.get("origin"),
        ip=client_ip(request),
        body=FeedbackIn(**body.model_dump()),
    )
    return Response(status_code=204)


@router.delete("/conversations/{conversation_id}", status_code=204, responses={**ERRORS, 409: PROBLEM})
async def delete_conversation(
    request: Request,
    conversation_id: Annotated[str, Path(max_length=40)],
    authorization: Annotated[str | None, Header(max_length=512)] = None,
) -> Response:
    # PUBLIC ENDPOINT: the widget session token (Bearer) is the credential; only the session's own conversation.
    helpers: ChatHelpers = request.app.state.chat_helpers
    await helpers.delete_conversation(
        bearer(authorization),
        request_origin=request.headers.get("origin"),
        ip=client_ip(request),
        conversation_id=conversation_id,
    )
    return Response(status_code=204)


@router.get("/sources/{citation_id}", response_model=SourceOut, responses=ERRORS)
async def get_source(
    request: Request,
    response: Response,
    citation_id: Annotated[str, Path(max_length=48)],
    authorization: Annotated[str | None, Header(max_length=512)] = None,
) -> SourceOut:
    # PUBLIC ENDPOINT: the widget session token (Bearer) is the credential; only citations of the session's own answers.
    helpers: ChatHelpers = request.app.state.chat_helpers
    detail = await helpers.source(
        bearer(authorization),
        request_origin=request.headers.get("origin"),
        ip=client_ip(request),
        citation=citation_id,
    )
    response.headers["Cache-Control"] = "no-store"
    return SourceOut(**detail)
