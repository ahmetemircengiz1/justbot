"""Panel: the domains an institution proves to control (ING-080). Owner only.

A check is asked for here and made by the worker; the panel reads the list again for its result.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import Owner
from app.services.crawl.domains import META_NAME, RECORD_PREFIX, DomainView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-domains"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM}
DomainId = Annotated[str, Path(min_length=1, max_length=40)]
Method = Literal["dns_txt", "meta"]


class DomainIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hostname: str = Field(min_length=1, max_length=253)
    method: Method = "dns_txt"


class DomainCheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Method | None = None


class DomainOut(BaseModel):
    id: str
    hostname: str
    method: Method
    record: str  # what to publish: the TXT value, or the meta tag
    status: Literal["pending", "verified", "failed"]
    checking: bool
    last_error: Literal["not_found", "unreachable"] | None
    verified_at: datetime | None
    last_checked_at: datetime | None
    created_at: datetime


class DomainsOut(BaseModel):
    items: list[DomainOut]


def domain_out(view: DomainView) -> DomainOut:
    record = RECORD_PREFIX + view.token if view.method == "dns_txt" else f'<meta name="{META_NAME}" content="{view.token}">'
    return DomainOut(
        id=view.public_id,
        hostname=view.hostname,
        method=view.method,  # type: ignore[arg-type]
        record=record,
        status=view.status,
        checking=view.checking,
        last_error=view.last_error,  # type: ignore[arg-type]
        verified_at=view.verified_at,
        last_checked_at=view.last_checked_at,
        created_at=view.created_at,
    )


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


@router.get("/{institution_id}/domains", responses=ERRORS)
async def list_domains(request: Request, ctx: Owner) -> DomainsOut:
    return DomainsOut(items=[domain_out(v) for v in await request.app.state.domains.list(ctx)])


@router.post("/{institution_id}/domains", status_code=201, responses=ERRORS)
async def add_domain(request: Request, body: DomainIn, ctx: Owner) -> DomainOut:
    return domain_out(await request.app.state.domains.add(ctx, body.hostname, body.method, ip_hash=_ip_hash(request)))


@router.post("/{institution_id}/domains/{domain_id}/check", status_code=202, responses=ERRORS)
async def check_domain(request: Request, domain_id: DomainId, body: DomainCheckIn, ctx: Owner) -> DomainOut:
    return domain_out(await request.app.state.domains.check(ctx, domain_id, body.method))


@router.delete("/{institution_id}/domains/{domain_id}", status_code=204, responses=ERRORS)
async def remove_domain(request: Request, domain_id: DomainId, ctx: Owner) -> Response:
    await request.app.state.domains.remove(ctx, domain_id, ip_hash=_ip_hash(request))
    return Response(status_code=204)
