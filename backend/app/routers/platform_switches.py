"""Platform staff API: the platform-wide search-only switch (OPS-073).

Behind the network allowlist and CSRF like every platform route; reading needs any staff
role, changing needs `admin` with a fresh TOTP check.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security.panel_auth import client_ip, require_csrf
from app.security.platform_auth import PlatformAdmin, PlatformStaff, require_platform_network
from app.services.platform.switches import SwitchView

router = APIRouter(
    prefix="/platform/api",
    tags=["platform"],
    dependencies=[Depends(require_platform_network), Depends(require_csrf)],
)

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 403: PROBLEM, 404: PROBLEM}


class SearchOnlyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    reason: str = Field(default="", max_length=500)

    @field_validator("reason")
    @classmethod
    def _plain(cls, value: str) -> str:
        value = value.strip()
        if any(not c.isprintable() for c in value):
            raise ValueError("must be printable text")
        return value


class SwitchOut(BaseModel):
    name: str
    enabled: bool
    reason: str
    updated_at: datetime


def _out(view: SwitchView) -> SwitchOut:
    return SwitchOut(name=view.name, enabled=view.enabled, reason=view.reason, updated_at=view.updated_at)


@router.get("/switches/search-only", responses=ERRORS)
async def get_search_only(request: Request, staff: PlatformStaff) -> SwitchOut:
    return _out(await request.app.state.switches.view(staff.actor))


@router.put("/switches/search-only", responses=ERRORS)
async def set_search_only(request: Request, body: SearchOnlyIn, staff: PlatformAdmin) -> SwitchOut:
    ip_hash = request.app.state.sessions.ip_key(client_ip(request))
    return _out(await request.app.state.switches.set_search_only(staff.actor, body.enabled, body.reason, ip_hash=ip_hash))
