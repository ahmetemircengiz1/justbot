"""Panel session endpoints: login, refresh, logout, session list and revocation (SEC-043, SEC-046…048).

Thin shell over `SessionService`; every route sits behind the CSRF check and
one of the panel auth dependencies.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.errors import ProblemError, problem_response
from app.ids import is_public_id
from app.security.panel_auth import (
    AdminSession,
    LogoutCredentials,
    RefreshCredential,
    clear_session_cookies,
    client_ip,
    require_csrf,
    session_service,
    set_session_cookies,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/api", tags=["panel-sessions"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
AUTH_ERRORS: dict[int | str, dict[str, str]] = {401: PROBLEM, 403: PROBLEM}
LIMITED_ERRORS: dict[int | str, dict[str, str]] = {**AUTH_ERRORS, 429: PROBLEM, 503: PROBLEM}
REFRESH_WINDOW = timedelta(minutes=1)


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Shape is checked loosely on purpose: a malformed address simply matches no account.
    email: str = Field(min_length=3, max_length=254)
    # Far above the 128-byte policy; the password service rejects long input in constant work.
    password: str = Field(min_length=1, max_length=1024)


class LoginOut(BaseModel):
    """Next step for the panel: verify an enrolled TOTP, or enrol one first (#16)."""

    mfa: Literal["verify", "enroll"]


class SessionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    started_at: datetime
    last_used_at: datetime
    expires_at: datetime
    user_agent: str | None
    current: bool


class SessionListOut(BaseModel):
    items: list[SessionOut]


class RevokeAllIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keep_current: bool = False


@router.post("/auth/login", responses=LIMITED_ERRORS)
async def login(request: Request, body: LoginIn) -> JSONResponse:
    # PUBLIC ENDPOINT: the login itself; IP limit, account lock and CSRF checks guard it.
    result, limit_headers = await request.app.state.login.login(
        body.email, body.password, ip=client_ip(request), user_agent=request.headers.get("user-agent")
    )
    response = JSONResponse(
        LoginOut(mfa="verify" if result.mfa_enrolled else "enroll").model_dump(), headers=limit_headers
    )
    set_session_cookies(response, result.session, request.app.state.clock())
    return response


@router.post("/auth/refresh", status_code=204, responses=LIMITED_ERRORS)
async def refresh(request: Request, token: RefreshCredential) -> Response:
    ip_key = session_service(request).ip_key(client_ip(request))
    if ip_key is None:
        # Without a peer address every client would share one bucket: refuse, fail closed.
        logger.error("refresh_refused_without_client_ip")
        raise ProblemError(503, "service_degraded")
    decision = await request.app.state.limiter.hit(
        f"refresh:ip:{ip_key}",
        limit=request.app.state.settings.refresh_ip_limit_per_minute,
        window=REFRESH_WINDOW,
    )
    limit_headers = decision.headers()
    if not decision.allowed:
        raise ProblemError(429, "rate_limited", limit_headers)
    service = session_service(request)
    issued = await service.refresh(token, ip=client_ip(request), user_agent=request.headers.get("user-agent"))
    if issued is None:
        failed = problem_response(request, 401, "unauthorized", limit_headers)
        clear_session_cookies(failed)
        return failed
    response = Response(status_code=204, headers=limit_headers)
    set_session_cookies(response, issued, request.app.state.clock())
    return response


@router.post("/auth/logout", status_code=204, responses=AUTH_ERRORS)
async def logout(request: Request, credentials: LogoutCredentials) -> Response:
    """Clears both cookies whatever happens; revokes the family either cookie proves."""
    await session_service(request).logout(access_token=credentials.access, refresh_token=credentials.refresh)
    response = Response(status_code=204)
    clear_session_cookies(response)
    return response


@router.get("/sessions", responses=AUTH_ERRORS)
async def list_sessions(request: Request, principal: AdminSession) -> SessionListOut:
    sessions = await session_service(request).list_sessions(principal)
    return SessionListOut(
        items=[
            SessionOut(
                id=s.public_id,
                started_at=s.started_at,
                last_used_at=s.last_used_at,
                expires_at=s.expires_at,
                user_agent=s.user_agent,
                current=s.current,
            )
            for s in sessions
        ]
    )


@router.post("/sessions/{session_id}/revoke", status_code=204, responses={**AUTH_ERRORS, 404: PROBLEM})
async def revoke_session(request: Request, session_id: str, principal: AdminSession) -> Response:
    if not is_public_id(session_id, "ses"):
        raise ProblemError(404, "not_found")
    if not await session_service(request).revoke(principal, session_id, "logout"):
        raise ProblemError(404, "not_found")
    response = Response(status_code=204)
    if session_id == principal.family_public_id:
        clear_session_cookies(response)
    return response


@router.post("/sessions/revoke-all", status_code=204, responses=AUTH_ERRORS)
async def revoke_all_sessions(request: Request, principal: AdminSession, body: RevokeAllIn | None = None) -> Response:
    keep_current = body.keep_current if body is not None else False
    await session_service(request).revoke_all(principal, keep_current=keep_current)
    response = Response(status_code=204)
    if not keep_current:
        clear_session_cookies(response)
    return response
