"""Panel: support access grants of an institution (SEC-050, SEC-051, SEC-045).

Owners grant one named platform staff member a scope for at most 72 hours
(step-up required), list the grants and revoke them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import Owner, OwnerRecentMfa
from app.services.identity.support import GrantView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-support"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM}
Scope = Literal["metadata", "content"]
GrantId = Annotated[str, Path(min_length=1, max_length=40)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]


class GrantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_email: str = Field(min_length=3, max_length=254)
    scope: Scope
    hours: int = Field(ge=1, le=72)
    reason: str = Field(min_length=10, max_length=1000)


class GrantOut(BaseModel):
    id: str
    staff_email: str | None
    scope: Scope
    reason: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    active: bool


class GrantsOut(BaseModel):
    items: list[GrantOut]
    next_cursor: str | None


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


def _out(view: GrantView) -> GrantOut:
    return GrantOut(
        id=view.public_id,
        staff_email=view.staff_email,
        scope=view.scope,  # type: ignore[arg-type]
        reason=view.reason,
        created_at=view.created_at,
        expires_at=view.expires_at,
        revoked_at=view.revoked_at,
        active=view.active,
    )


@router.get("/{institution_id}/support-grants", responses=ERRORS)
async def list_support_grants(request: Request, ctx: Owner, limit: Limit = 50, cursor: Cursor = None) -> GrantsOut:
    page = await request.app.state.support.list_grants(ctx, limit=limit, cursor=cursor)
    return GrantsOut(items=[_out(g) for g in page.items], next_cursor=page.next_cursor)


@router.post("/{institution_id}/support-grants", status_code=201, responses=ERRORS)
async def grant_support_access(request: Request, body: GrantIn, ctx: OwnerRecentMfa) -> GrantOut:
    view = await request.app.state.support.grant(
        ctx, staff_email=body.staff_email, scope=body.scope, hours=body.hours, reason=body.reason, ip_hash=_ip_hash(request)
    )
    return _out(view)


@router.post("/{institution_id}/support-grants/{grant_id}/revoke", status_code=204, responses=ERRORS)
async def revoke_support_access(request: Request, grant_id: GrantId, ctx: Owner) -> Response:
    await request.app.state.support.revoke(ctx, grant_id, ip_hash=_ip_hash(request))
    return Response(status_code=204)
