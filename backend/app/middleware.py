"""Pure ASGI middleware: request id and baseline security headers (API-004, SEC-101).

Written as raw ASGI (not BaseHTTPMiddleware) so SSE streams are not buffered.
"""

from __future__ import annotations

import logging
import re
import uuid

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.errors import problem_response
from app.logging_setup import request_id_var

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = b"x-request-id"
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'"),
)
NO_STORE = (b"cache-control", b"no-store")
HSTS = (b"strict-transport-security", b"max-age=63072000; includeSubDomains; preload")


def _under_any(path: str, prefixes: tuple[str, ...]) -> bool:
    """Path-segment prefix match: `/admin/api` covers `/admin/api/x`, not `/admin/apiary`."""
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in prefixes)


def accept_request_id(raw: str | None) -> str:
    """Keep a caller-supplied id only if it is short and harmless; otherwise mint one."""
    if raw and _SAFE_REQUEST_ID.fullmatch(raw):
        return raw
    return uuid.uuid4().hex


class RequestContextMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        hsts: bool,
        csp_exempt_prefixes: tuple[str, ...] = (),
        no_store_prefixes: tuple[str, ...] = (),
        frame_exempt_prefixes: tuple[str, ...] = (),
    ) -> None:
        self.app = app
        self.frame_exempt_prefixes = frame_exempt_prefixes
        self.hsts = hsts
        self.csp_exempt_prefixes = csp_exempt_prefixes
        self.no_store_prefixes = no_store_prefixes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = None
        for name, value in scope.get("headers", []):
            if name == REQUEST_ID_HEADER:
                incoming = value.decode("latin-1")
                break
        request_id = accept_request_id(incoming)
        token = request_id_var.set(request_id)
        path = scope.get("path", "")
        skip_csp = _under_any(path, self.csp_exempt_prefixes)
        # A framable page sets its own CSP frame-ancestors; X-Frame-Options DENY would override it
        # in browsers that read both. Only a response carrying that CSP of its own is let off:
        # anything else on the path (a 404, an error) keeps DENY.
        skip_frame = _under_any(path, self.frame_exempt_prefixes)
        # Authenticated panel responses (and their session cookies) must never be cached.
        no_store = _under_any(path, self.no_store_prefixes)
        started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != REQUEST_ID_HEADER]
                present = {k.lower() for k, _ in headers}
                headers.append((REQUEST_ID_HEADER, request_id.encode()))
                for name, value in SECURITY_HEADERS:
                    if skip_csp and name == b"content-security-policy":
                        continue
                    if skip_frame and name == b"x-frame-options" and b"content-security-policy" in present:
                        continue
                    if name not in present:
                        headers.append((name, value))
                if self.hsts and HSTS[0] not in present:
                    headers.append(HSTS)
                if no_store:
                    headers = [(k, v) for k, v in headers if k.lower() != NO_STORE[0]]
                    headers.append(NO_STORE)
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # Last line of defence: no stack trace or exception text reaches the client (SEC-104).
            logger.exception("unhandled_error path=%s type=%s", scope.get("path", ""), type(exc).__name__)
            if started:
                raise
            response = problem_response(Request(scope), 500, "internal")
            await response(scope, receive, send_wrapper)
        finally:
            request_id_var.reset(token)
