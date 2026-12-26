"""Platform staff API: institutions and their first owner (SEC-040, Spec 05 section 1).

Behind the network allowlist (router dependency, ahead of CSRF) and the
staff dependencies; anything outside the gate sees 404.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security.panel_auth import client_ip, require_csrf
from app.security.platform_auth import PlatformAdmin, PlatformStaff, require_platform_network
from app.services.identity.domains import MAX_DOMAINS
from app.services.identity.institutions import InstitutionView

router = APIRouter(
    prefix="/platform/api",
    tags=["platform"],
    dependencies=[Depends(require_platform_network), Depends(require_csrf)],
)

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM}
MAIL_ERRORS: dict[int | str, dict[str, str]] = {**ERRORS, 503: PROBLEM}
SLUG_PATTERN = r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
InstitutionId = Annotated[str, Field(min_length=1, max_length=40)]


def _plain_text(value: str) -> str:
    value = value.strip()
    if not value or any(not c.isprintable() for c in value):
        raise ValueError("must be non-empty printable text")
    return value


class InstitutionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(pattern=SLUG_PATTERN, max_length=63)
    allowed_email_domains: list[Annotated[str, Field(min_length=1, max_length=253)]] = Field(max_length=MAX_DOMAINS)

    @field_validator("name")
    @classmethod
    def _name_is_plain_text(cls, value: str) -> str:
        return _plain_text(value)


class DomainsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_email_domains: list[Annotated[str, Field(min_length=1, max_length=253)]] = Field(max_length=MAX_DOMAINS)


class OwnerInviteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)


class InstitutionOut(BaseModel):
    id: str
    name: str
    slug: str
    status: Literal["pending", "active", "suspended", "ended"]
    allowed_email_domains: list[str]
    created_at: datetime


class InstitutionPageOut(BaseModel):
    items: list[InstitutionOut]
    next_cursor: str | None


class InviteOut(BaseModel):
    id: str
    expires_at: datetime


def _out(view: InstitutionView) -> InstitutionOut:
    return InstitutionOut(
        id=view.public_id,
        name=view.name,
        slug=view.slug,
        status=view.status,  # type: ignore[arg-type]
        allowed_email_domains=view.allowed_email_domains,
        created_at=view.created_at,
    )


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


@router.get("/institutions", responses=ERRORS)
async def list_institutions(
    request: Request,
    staff: PlatformStaff,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=128)] = None,
) -> InstitutionPageOut:
    page = await request.app.state.institutions.list(staff.actor, limit=limit, cursor=cursor)
    return InstitutionPageOut(items=[_out(v) for v in page.items], next_cursor=page.next_cursor)


@router.post("/institutions", status_code=201, responses=ERRORS)
async def create_institution(request: Request, body: InstitutionIn, staff: PlatformAdmin) -> InstitutionOut:
    view = await request.app.state.institutions.create(
        staff.actor,
        name=body.name,
        slug=body.slug,
        allowed_email_domains=body.allowed_email_domains,
        ip_hash=_ip_hash(request),
    )
    return _out(view)


async def _transition(request: Request, staff, institution_id: str, change: str) -> InstitutionOut:
    service = request.app.state.institutions
    internal_id = await service.resolve(staff.actor, institution_id)
    return _out(await service.transition(staff.actor, internal_id, change, ip_hash=_ip_hash(request)))


@router.post("/institutions/{institution_id}/activate", responses=ERRORS)
async def activate_institution(request: Request, institution_id: InstitutionId, staff: PlatformAdmin) -> InstitutionOut:
    return await _transition(request, staff, institution_id, "activate")


@router.post("/institutions/{institution_id}/suspend", responses=ERRORS)
async def suspend_institution(request: Request, institution_id: InstitutionId, staff: PlatformAdmin) -> InstitutionOut:
    return await _transition(request, staff, institution_id, "suspend")


@router.post("/institutions/{institution_id}/end", responses=ERRORS)
async def end_institution(request: Request, institution_id: InstitutionId, staff: PlatformAdmin) -> InstitutionOut:
    """The contract ended (SEC-135): final; keys are revoked at once, nothing answers, the owners
    may export until the data is deleted after the window."""
    return await _transition(request, staff, institution_id, "end")


@router.put("/institutions/{institution_id}/domains", responses=ERRORS)
async def set_institution_domains(
    request: Request, institution_id: InstitutionId, body: DomainsIn, staff: PlatformAdmin
) -> InstitutionOut:
    service = request.app.state.institutions
    internal_id = await service.resolve(staff.actor, institution_id)
    view = await service.set_domains(staff.actor, internal_id, body.allowed_email_domains, ip_hash=_ip_hash(request))
    return _out(view)


class BudgetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Tokens a month; 0 falls back to the platform default (QUOTA_INSTITUTION_MONTHLY_TOKENS).
    monthly_token_budget: int = Field(ge=0, le=10**12)


class BudgetOut(BaseModel):
    monthly_token_budget: int


@router.put("/institutions/{institution_id}/budget", responses=ERRORS)
async def set_institution_budget(
    request: Request, institution_id: InstitutionId, body: BudgetIn, staff: PlatformAdmin
) -> BudgetOut:
    service = request.app.state.institutions
    internal_id = await service.resolve(staff.actor, institution_id)
    tokens = await service.set_monthly_budget(staff.actor, internal_id, body.monthly_token_budget, ip_hash=_ip_hash(request))
    return BudgetOut(monthly_token_budget=tokens)


@router.post("/institutions/{institution_id}/owner-invites", status_code=201, responses=MAIL_ERRORS)
async def invite_first_owner(
    request: Request, institution_id: InstitutionId, body: OwnerInviteIn, staff: PlatformAdmin
) -> InviteOut:
    internal_id = await request.app.state.institutions.resolve(staff.actor, institution_id)
    created = await request.app.state.invites.create(
        internal_id, body.email, "owner", staff.actor, first_owner_only=True, ip=client_ip(request)
    )
    return InviteOut(id=created.public_id, expires_at=created.expires_at)


class HumanCheckModeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["invisible", "always"]


class HumanCheckModeOut(BaseModel):
    widget_id: str
    mode: Literal["invisible", "always"]


@router.put("/institutions/{institution_id}/widgets/{widget_id}/human-check", responses=ERRORS)
async def set_widget_human_check(
    request: Request,
    institution_id: InstitutionId,
    widget_id: Annotated[str, Field(min_length=1, max_length=40)],
    body: HumanCheckModeIn,
    staff: PlatformAdmin,
) -> HumanCheckModeOut:
    """SEC-064: "always ask" for a widget under suspicious traffic; platform admins only."""
    internal_id = await request.app.state.institutions.resolve(staff.actor, institution_id)
    mode = await request.app.state.widgets.set_human_check_mode(
        staff.actor, internal_id, widget_id, body.mode, ip_hash=_ip_hash(request)
    )
    return HumanCheckModeOut(widget_id=widget_id, mode=mode)  # type: ignore[arg-type]
