"""Panel session endpoints: refresh, logout, session list and revocation (SEC-046…048).

Thin shell over `SessionService`; every route sits behind the CSRF check and
one of the panel auth dependencies.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict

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

router = APIRouter(prefix="/admin/api", tags=["panel-sessions"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
AUTH_ERRORS: dict[int | str, dict[str, str]] = {401: PROBLEM, 403: PROBLEM}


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


@router.post("/auth/refresh", status_code=204, responses=AUTH_ERRORS)
async def refresh(request: Request, token: RefreshCredential) -> Response:
    service = session_service(request)
    issued = await service.refresh(token, ip=client_ip(request), user_agent=request.headers.get("user-agent"))
    if issued is None:
        failed = problem_response(request, 401, "unauthorized")
        clear_session_cookies(failed)
        return failed
    response = Response(status_code=204)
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
