"""Panel: an institution's secret API keys (`sk_`; Spec 05 section 6.1, SEC-091, API-021).

Owner only. Making or rotating a key asks for a fresh TOTP; revoking does not, so a leaked key
can be stopped at once. The plain key appears only in the answers to a create and a rotation.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import Owner, OwnerRecentMfa
from app.services.api_keys.service import DEFAULT_DAYS, MAX_DAYS, MAX_OVERLAP_HOURS, KeyCreated, KeySpec, KeyView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-api-keys"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM}
KeyId = Annotated[str, Path(min_length=1, max_length=40)]
Scope = Literal["chat", "sources:write"]
Days = Annotated[int, Field(ge=1, le=MAX_DAYS)]


class ApiKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    scopes: list[Scope] = Field(min_length=1, max_length=2)
    bot_ids: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(default=[], max_length=50)
    ip_allowlist: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default=[], max_length=20)
    expires_in_days: Days = DEFAULT_DAYS
    rate_limit_per_min: int | None = Field(default=None, ge=1, le=100_000)


class RotateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overlap_hours: int = Field(default=MAX_OVERLAP_HOURS, ge=0, le=MAX_OVERLAP_HOURS)
    expires_in_days: Days = DEFAULT_DAYS


class ApiKeyOut(BaseModel):
    id: str
    name: str
    key_prefix: str
    scopes: list[Scope]
    all_bots: bool
    bot_ids: list[str]
    ip_allowlist: list[str]
    rate_limit_per_min: int
    expires_at: datetime
    last_used_at: datetime | None
    previous_valid_until: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class ApiKeysOut(BaseModel):
    items: list[ApiKeyOut]
    next_cursor: str | None


class ApiKeyCreatedOut(BaseModel):
    api_key: ApiKeyOut
    key: str  # shown once


def key_out(view: KeyView) -> ApiKeyOut:
    return ApiKeyOut(
        id=view.public_id,
        name=view.name,
        key_prefix=view.key_prefix,
        scopes=view.scopes,  # type: ignore[arg-type]
        all_bots=view.all_bots,
        bot_ids=view.bot_ids,
        ip_allowlist=view.ip_allowlist,
        rate_limit_per_min=view.rate_limit_per_min,
        expires_at=view.expires_at,
        last_used_at=view.last_used_at,
        previous_valid_until=view.previous_valid_until,
        revoked_at=view.revoked_at,
        created_at=view.created_at,
    )


def _created(created: KeyCreated, status: int) -> JSONResponse:
    body = ApiKeyCreatedOut(api_key=key_out(created.key), key=created.secret)
    # A credential: never stored by a cache on the way.
    return JSONResponse(body.model_dump(mode="json"), status_code=status, headers={"Cache-Control": "no-store"})


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


@router.get("/{institution_id}/api-keys", responses=ERRORS)
async def list_api_keys(
    request: Request,
    ctx: Owner,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=128)] = None,
) -> ApiKeysOut:
    page = await request.app.state.api_keys.list(ctx, limit=limit, cursor=cursor)
    return ApiKeysOut(items=[key_out(k) for k in page.items], next_cursor=page.next_cursor)


@router.post("/{institution_id}/api-keys", status_code=201, response_model=ApiKeyCreatedOut, responses=ERRORS)
async def create_api_key(request: Request, body: ApiKeyIn, ctx: OwnerRecentMfa) -> JSONResponse:
    spec = KeySpec(
        name=body.name,
        scopes=list(body.scopes),
        bot_ids=list(body.bot_ids),
        ip_allowlist=list(body.ip_allowlist),
        expires_in_days=body.expires_in_days,
        rate_limit_per_min=body.rate_limit_per_min,
    )
    return _created(await request.app.state.api_keys.create(ctx, spec, ip_hash=_ip_hash(request)), 201)


@router.post("/{institution_id}/api-keys/{key_id}/rotate", response_model=ApiKeyCreatedOut, responses=ERRORS)
async def rotate_api_key(request: Request, key_id: KeyId, body: RotateIn, ctx: OwnerRecentMfa) -> JSONResponse:
    rotated = await request.app.state.api_keys.rotate(
        ctx, key_id, overlap_hours=body.overlap_hours, expires_in_days=body.expires_in_days, ip_hash=_ip_hash(request)
    )
    return _created(rotated, 200)


@router.post("/{institution_id}/api-keys/{key_id}/revoke", status_code=204, responses=ERRORS)
async def revoke_api_key(request: Request, key_id: KeyId, ctx: Owner) -> Response:
    await request.app.state.api_keys.revoke(ctx, key_id, ip_hash=_ip_hash(request))
    return Response(status_code=204)
