"""Request body cap for every route (ING-010, SEC-104).

FastAPI reads a JSON body before it resolves the route's dependencies, so
without a cap an unauthenticated caller could make the server hold any amount
of data in memory. Pure ASGI: a declared `Content-Length` over the cap is
answered 413 before a byte is read; a body without one (chunked) is counted
as it arrives and cut off at the cap, with the same 413.

Upload routes get their own, larger cap (the per-file limit); their service
also enforces it, and the institution's remaining quota, while streaming.
"""

from __future__ import annotations

import re

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.errors import problem_response


class _BodyTooLarge(Exception):
    pass


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, *, default_limit: int, overrides: tuple[tuple[re.Pattern[str], int], ...] = ()) -> None:
        self.app = app
        self.default_limit = default_limit
        self.overrides = overrides

    def limit_for(self, path: str) -> int:
        for pattern, limit in self.overrides:
            if pattern.fullmatch(path):
                return limit
        return self.default_limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("path", ""))
        declared = _content_length(scope)
        if declared is not None and declared > limit:
            await problem_response(Request(scope), 413, "payload_too_large")(scope, receive, send)
            return
        received = 0
        answered = False
        started = False

        async def counted_receive() -> Message:
            nonlocal received, answered
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    if started:
                        # The app already answered: end its body quietly, as if the client left.
                        return {"type": "http.disconnect"}
                    if not answered:
                        answered = True
                        await problem_response(Request(scope), 413, "payload_too_large")(scope, _closed, send)
                    raise _BodyTooLarge()
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if answered:
                return  # the 413 already went out; whatever the app answers is dropped
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except Exception:
            # After the 413 any error is the app noticing its body was cut off.
            if not answered:
                raise


def _content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _closed() -> Message:
    return {"type": "http.disconnect"}
