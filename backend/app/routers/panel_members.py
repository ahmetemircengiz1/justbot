"""Panel: the caller's institutions, members and invites (SEC-049, SEC-045, API-061).

Thin shell over `MemberService` and `InviteService`; authorization is the
`require_role` dependency on each route (roles read from the database).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.errors import ProblemError
from app.security.panel_auth import AdminSession, client_ip, require_csrf
from app.security.tenant_auth import Owner, OwnerRecentMfa
from app.services.auth.mfa import mfa_is_recent
from app.services.identity.members import TenantPrincipal

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-members"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM}
MAIL_ERRORS: dict[int | str, dict[str, str]] = {**ERRORS, 503: PROBLEM}
Role = Literal["owner", "editor", "viewer"]
MemberId = Annotated[str, Path(min_length=1, max_length=40)]
InviteId = Annotated[str, Path(min_length=1, max_length=40)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]


class MyInstitutionOut(BaseModel):
    id: str
    name: str
    status: Literal["pending", "active", "suspended", "ended"]
    role: Role


class MyInstitutionsOut(BaseModel):
    items: list[MyInstitutionOut]
    next_cursor: str | None


class MemberOut(BaseModel):
    id: str
    email: str
    role: Role
    joined_at: datetime
    totp_enabled: bool
    is_me: bool


class MembersOut(BaseModel):
    items: list[MemberOut]
    next_cursor: str | None


class InviteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    role: Role


class InviteOut(BaseModel):
    id: str
    email: str
    role: Role
    expires_at: datetime


class InvitesOut(BaseModel):
    items: list[InviteOut]
    next_cursor: str | None


class RoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


class RemoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # API-061: the caller types the member's e-mail to confirm the removal.
    confirm_email: str = Field(min_length=3, max_length=254)


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


def _member_out(ctx: TenantPrincipal, view) -> MemberOut:
    return MemberOut(
        id=view.public_id,
        email=view.email,
        role=view.role,
        joined_at=view.joined_at,
        totp_enabled=view.totp_enabled,
        is_me=view.public_id == ctx.user_public_id,
    )


@router.get("", responses=ERRORS)
async def my_institutions(request: Request, principal: AdminSession, limit: Limit = 50, cursor: Cursor = None) -> MyInstitutionsOut:
    page = await request.app.state.members.my_institutions(principal, limit=limit, cursor=cursor)
    return MyInstitutionsOut(
        items=[MyInstitutionOut(id=i.public_id, name=i.name, status=i.status, role=i.role) for i in page.items],  # type: ignore[arg-type]
        next_cursor=page.next_cursor,
    )


@router.get("/{institution_id}/members", responses=ERRORS)
async def list_members(request: Request, ctx: Owner, limit: Limit = 50, cursor: Cursor = None) -> MembersOut:
    page = await request.app.state.members.list_members(ctx, limit=limit, cursor=cursor)
    return MembersOut(items=[_member_out(ctx, m) for m in page.items], next_cursor=page.next_cursor)


@router.post("/{institution_id}/members/{member_id}/role", responses=ERRORS)
async def change_member_role(request: Request, member_id: MemberId, body: RoleIn, ctx: OwnerRecentMfa) -> MemberOut:
    view = await request.app.state.members.change_role(ctx, member_id, body.role, ip_hash=_ip_hash(request))
    return _member_out(ctx, view)


@router.post("/{institution_id}/members/{member_id}/remove", status_code=204, responses=ERRORS)
async def remove_member(request: Request, member_id: MemberId, body: RemoveIn, ctx: OwnerRecentMfa) -> Response:
    await request.app.state.members.remove(ctx, member_id, body.confirm_email, ip_hash=_ip_hash(request))
    return Response(status_code=204)


@router.get("/{institution_id}/invites", responses=ERRORS)
async def list_invites(request: Request, ctx: Owner, limit: Limit = 50, cursor: Cursor = None) -> InvitesOut:
    page = await request.app.state.members.list_invites(ctx, limit=limit, cursor=cursor)
    return InvitesOut(
        items=[InviteOut(id=i.public_id, email=i.email, role=i.role, expires_at=i.expires_at) for i in page.items],  # type: ignore[arg-type]
        next_cursor=page.next_cursor,
    )


@router.post("/{institution_id}/invites", status_code=201, responses=MAIL_ERRORS)
async def create_invite(request: Request, body: InviteIn, ctx: Owner) -> InviteOut:
    # Seating an owner grants the strongest role: same step-up as a role change (SEC-045).
    if body.role == "owner" and not mfa_is_recent(ctx.session, request.app.state.clock()):
        raise ProblemError(403, "step_up_required")
    created = await request.app.state.invites.create(
        ctx.institution_id, body.email, body.role, ctx.actor, first_owner_only=False, ip=client_ip(request)
    )
    return InviteOut(id=created.public_id, email=created.email, role=body.role, expires_at=created.expires_at)


@router.post("/{institution_id}/invites/{invite_id}/revoke", status_code=204, responses=ERRORS)
async def revoke_invite(request: Request, invite_id: InviteId, ctx: Owner) -> Response:
    await request.app.state.members.revoke_invite(ctx, invite_id, ip_hash=_ip_hash(request))
    return Response(status_code=204)
