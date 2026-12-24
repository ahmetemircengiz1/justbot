"""Panel: the institution's dashboard for the last 7 or 30 days (Spec 05 section 6.1, issue #112;
every member). Thin shell over `DashboardService`."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.schemas.dashboard import DashboardOut, dashboard_out
from app.schemas.usage import UsageReportOut, usage_out
from app.security.panel_auth import require_csrf
from app.security.tenant_auth import AnyMember

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-dashboard"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {401: PROBLEM, 403: PROBLEM, 404: PROBLEM}


@router.get("/{institution_id}/dashboard", responses=ERRORS)
async def get_dashboard(
    request: Request,
    ctx: AnyMember,
    days: Annotated[Literal["7", "30"], Query()] = "7",
) -> DashboardOut:
    # A query string is text: the two windows are matched as text, then counted as days.
    return dashboard_out(await request.app.state.dashboard.summary(ctx, int(days)))


@router.get("/{institution_id}/usage", responses=ERRORS)
async def get_usage(
    request: Request,
    ctx: AnyMember,
    days: Annotated[Literal["7", "30"], Query()] = "30",
) -> UsageReportOut:
    """Daily usage and cost per bot (OPS-080), as the worker last computed it."""
    return usage_out(await request.app.state.usage_report.summary(ctx, int(days)))
