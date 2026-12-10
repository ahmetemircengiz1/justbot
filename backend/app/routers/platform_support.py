"""Platform staff: support access to institution data under a grant (SEC-050, SEC-051).

Behind the platform gate (network allowlist, MFA session, staff row); every
route here also needs a valid grant from the institution's owner, else 404.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel

from app.security.panel_auth import client_ip, require_csrf
from app.security.platform_auth import PlatformStaff, require_platform_network
from app.routers.panel_bots import BotsOut, bot_out
from app.services.content.bots import support_bots
from app.services.identity.support import support_members

router = APIRouter(
    prefix="/platform/api/support",
    tags=["platform-support"],
    dependencies=[Depends(require_platform_network), Depends(require_csrf)],
)

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {403: PROBLEM, 404: PROBLEM, 503: PROBLEM}
InstitutionId = Annotated[str, Path(min_length=1, max_length=40)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]


class MyGrantOut(BaseModel):
    id: str
    institution_id: str
    institution_name: str
    scope: Literal["metadata", "content"]
    expires_at: datetime


class MyGrantsOut(BaseModel):
    items: list[MyGrantOut]


class SupportMemberOut(BaseModel):
    id: str
    email: str
    role: Literal["owner", "editor", "viewer"]
    joined_at: datetime


class SupportMembersOut(BaseModel):
    items: list[SupportMemberOut]
    next_cursor: str | None


@router.get("/grants", responses=ERRORS)
async def my_support_grants(request: Request, staff: PlatformStaff) -> MyGrantsOut:
    grants = await request.app.state.support.my_grants(staff.actor)
    return MyGrantsOut(
        items=[
            MyGrantOut(id=g.public_id, institution_id=g.institution_public_id, institution_name=g.institution_name, scope=g.scope, expires_at=g.expires_at)  # type: ignore[arg-type]
            for g in grants
        ]
    )


@router.get("/institutions/{institution_id}/members", responses=ERRORS)
async def support_institution_members(
    request: Request, institution_id: InstitutionId, staff: PlatformStaff, limit: Limit = 50, cursor: Cursor = None
) -> SupportMembersOut:
    ip_hash = request.app.state.sessions.ip_key(client_ip(request))
    page = await support_members(
        request.app.state.support, staff.actor, institution_id, limit=limit, cursor=cursor, ip_hash=ip_hash
    )
    return SupportMembersOut(
        items=[SupportMemberOut(id=m.public_id, email=m.email, role=m.role, joined_at=m.joined_at) for m in page.items],  # type: ignore[arg-type]
        next_cursor=page.next_cursor,
    )


@router.get("/institutions/{institution_id}/bots", responses=ERRORS)
async def support_institution_bots(
    request: Request, institution_id: InstitutionId, staff: PlatformStaff, limit: Limit = 50, cursor: Cursor = None
) -> BotsOut:
    ip_hash = request.app.state.sessions.ip_key(client_ip(request))
    page = await support_bots(
        request.app.state.support, staff.actor, institution_id, limit=limit, cursor=cursor, ip_hash=ip_hash
    )
    return BotsOut(items=[bot_out(b) for b in page.items], next_cursor=page.next_cursor)
