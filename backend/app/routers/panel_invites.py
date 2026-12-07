"""Invite preview and acceptance (SEC-040, SEC-041).

The token is the credential for preview and acceptance; both are limited per
IP and answer one generic 404 for every unusable invite. Joining with an
existing account needs that account's full session.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import AdminSession, client_ip, require_csrf, set_session_cookies

router = APIRouter(prefix="/admin/api/invites", tags=["panel-invites"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {
    400: PROBLEM,
    404: PROBLEM,
    409: PROBLEM,
    429: PROBLEM,
    503: PROBLEM,
}


class InviteTokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=64)


class AcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=64)
    # Far above the 128-byte policy; the policy check answers with the exact rule broken.
    password: str = Field(min_length=1, max_length=1024)


class InvitePreviewOut(BaseModel):
    institution_name: str
    email: str
    role: Literal["owner", "editor", "viewer"]
    expires_at: datetime
    account_exists: bool


class AcceptOut(BaseModel):
    """The new account must enrol TOTP before anything else (#16)."""

    mfa: Literal["enroll"]


@router.post("/preview", responses=ERRORS)
async def preview_invite(request: Request, body: InviteTokenIn) -> InvitePreviewOut:
    # PUBLIC ENDPOINT: the invite token is the credential; IP-limited, generic 404.
    preview = await request.app.state.invites.preview(body.token, client_ip(request))
    return InvitePreviewOut(
        institution_name=preview.institution_name,
        email=preview.email,
        role=preview.role,  # type: ignore[arg-type]
        expires_at=preview.expires_at,
        account_exists=preview.account_exists,
    )


@router.post("/accept", status_code=201, responses=ERRORS)
async def accept_invite(request: Request, body: AcceptIn) -> JSONResponse:
    # PUBLIC ENDPOINT: the invite token is the credential (new accounts); IP-limited, generic 404.
    issued = await request.app.state.invites.accept_new_account(
        body.token, body.password, ip=client_ip(request), user_agent=request.headers.get("user-agent")
    )
    response = JSONResponse(AcceptOut(mfa="enroll").model_dump(), status_code=201)
    set_session_cookies(response, issued, request.app.state.clock())
    return response


@router.post("/join", status_code=204, responses={**ERRORS, 401: PROBLEM, 403: PROBLEM})
async def join_with_invite(request: Request, body: InviteTokenIn, principal: AdminSession) -> Response:
    await request.app.state.invites.join(principal, body.token, ip=client_ip(request))
    return Response(status_code=204)
