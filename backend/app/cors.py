"""CORS for the chat gate only (SEC-102).

The hosted chat page runs on its own origin and calls `/v1/` with JSON bodies and a bearer
session token, so the browser sends a preflight. Only the platform's chat origin is allowed,
without credentials (the chat gate uses no cookies). The panel and platform routes are
same-origin and get no CORS headers at all; neither does anything else outside `/v1/`.
"""

from __future__ import annotations

from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

CHAT_PREFIX = "/v1/"
ALLOWED_METHODS = ("GET", "POST", "DELETE")
ALLOWED_HEADERS = ("Authorization", "Content-Type", "Accept-Language")
EXPOSED_HEADERS = ("Retry-After", "RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset", "X-Request-Id")
PREFLIGHT_MAX_AGE = 600


class ChatCors:
    def __init__(self, app: ASGIApp, *, chat_origin: str) -> None:
        self._app = app
        self._cors = CORSMiddleware(
            app,
            allow_origins=[chat_origin],
            allow_methods=list(ALLOWED_METHODS),
            allow_headers=list(ALLOWED_HEADERS),
            expose_headers=list(EXPOSED_HEADERS),
            allow_credentials=False,
            max_age=PREFLIGHT_MAX_AGE,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path", "").startswith(CHAT_PREFIX):
            await self._cors(scope, receive, send)
        else:
            await self._app(scope, receive, send)
