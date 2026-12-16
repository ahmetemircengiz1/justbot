"""RFC 9457 problem responses (API-003, SEC-104).

Every error leaves the app as `application/problem+json` with a stable code, a
generic localized title and the request id. Internal details (exception text,
stack traces, SQL, provider responses) never reach the client; they are logged
(redacted) instead.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.i18n.messages import negotiate_language, problem_detail, problem_title
from app.logging_setup import request_id_var

logger = logging.getLogger(__name__)

PROBLEM_CONTENT_TYPE = "application/problem+json"

STATUS_CODES: dict[int, str] = {
    400: "invalid_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    408: "request_timeout",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_type",
    422: "invalid_request",
    429: "rate_limited",
    503: "service_degraded",
}


class ProblemError(Exception):
    """Raise from services/routers for an expected, client-visible failure."""

    def __init__(
        self, status: int, code: str, headers: dict[str, str] | None = None, *, extensions: dict[str, str] | None = None
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.headers = headers or {}
        # RFC 9457 extension members: values the service chose to show (never exception text).
        self.extensions = extensions or {}


def problem_response(
    request: Request,
    status: int,
    code: str,
    headers: dict[str, str] | None = None,
    extensions: dict[str, Any] | None = None,
) -> JSONResponse:
    lang = negotiate_language(request.headers.get("accept-language"))
    request_id = request_id_var.get() or ""
    body = {
        "type": f"https://docs.justbot.dev/errors/{code}",
        "title": problem_title(code, lang),
        "status": status,
        "code": code,
        "request_id": request_id,
    }
    for name, value in (extensions or {}).items():
        body.setdefault(name, value)  # the standard members always win
    detail = problem_detail(code, lang, extensions or {})
    if detail is not None:
        body["detail"] = detail
    response = JSONResponse(body, status_code=status, media_type=PROBLEM_CONTENT_TYPE, headers=headers)
    response.headers["Content-Language"] = lang
    return response


async def _problem_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProblemError)
    return problem_response(request, exc.status, exc.code, exc.headers, exc.extensions)


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = STATUS_CODES.get(exc.status_code, "internal" if exc.status_code >= 500 else "invalid_request")
    headers = {k: v for k, v in (exc.headers or {}).items() if k.lower() in {"retry-after", "allow", "www-authenticate"}}
    return problem_response(request, exc.status_code, code, headers)


FIELD_PART = re.compile(r"[a-z][a-z0-9_]{0,39}")
MAX_FIELDS = 20


def invalid_fields(errors: Sequence[Any]) -> list[str]:
    """Where a request body failed validation, as dotted field paths (`settings.top_k`), so a form
    can mark the field. Never the value; a key the caller invented (an extra field) is left out,
    and only lower-case identifier parts and list positions are kept."""
    fields: list[str] = []
    for error in errors:
        loc = error.get("loc") if isinstance(error, dict) else None
        if not loc or loc[0] != "body" or error.get("type") == "extra_forbidden":
            continue
        parts = [str(p) for p in loc[1:] if isinstance(p, int) or (isinstance(p, str) and FIELD_PART.fullmatch(p))]
        if len(parts) != len(loc) - 1 or not parts:
            continue
        path = ".".join(parts)
        if path not in fields:
            fields.append(path)
        if len(fields) == MAX_FIELDS:
            break
    return fields


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    logger.info("request_validation_failed path=%s errors=%d", request.url.path, len(exc.errors()))
    fields = invalid_fields(exc.errors())
    return problem_response(request, 422, "invalid_request", extensions={"fields": fields} if fields else None)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ProblemError, _problem_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    # Unhandled exceptions are turned into a generic 500 by RequestContextMiddleware.
