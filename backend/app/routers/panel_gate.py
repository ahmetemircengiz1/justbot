"""Panel: the publish gate of a bot (Spec 06 section 7, Spec 05 section 6.1; Editor+).

Thin shell over `GateService`: the token estimate shown before a run (EVL-053), starting a run
(a fresh result or one still running comes back instead of a new run), and the result item by
item (EVL-052). Publishing through the gate, and an owner's override, is `…/publish`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import Editor
from app.services.gate.service import GateEstimate, GateRunView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-gate"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {
    400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM, 422: PROBLEM, 429: PROBLEM, 503: PROBLEM,
}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
RunId = Annotated[str, Path(min_length=1, max_length=40)]


class GateEstimateOut(BaseModel):
    tokens: int
    micro_usd: int | None


class GateRunOut(BaseModel):
    id: str
    state: Literal["queued", "running", "passed", "failed", "overridable", "error"]
    error_code: str | None
    content_version: int
    current: bool
    estimate_tokens: int
    tokens_in: int
    tokens_out: int
    sections: list[dict[str, Any]]
    items: list[dict[str, Any]]
    created_at: datetime
    finished_at: datetime | None


class LatestGateOut(BaseModel):
    run: GateRunOut | None  # the newest
    governing: GateRunOut | None  # the one a publish would go through now; None: a run is needed
    startable: bool  # a start now makes a new run


def _estimate_out(e: GateEstimate) -> GateEstimateOut:
    return GateEstimateOut(tokens=e.tokens, micro_usd=e.micro_usd)


def _run_out(v: GateRunView) -> GateRunOut:
    return GateRunOut(
        id=v.id,
        state=v.state,  # type: ignore[arg-type]
        error_code=v.error_code,
        content_version=v.content_version,
        current=v.current,
        estimate_tokens=v.estimate_tokens,
        tokens_in=v.tokens_in,
        tokens_out=v.tokens_out,
        sections=v.sections,
        items=v.items,
        created_at=v.created_at,
        finished_at=v.finished_at,
    )


@router.get("/{institution_id}/bots/{bot_id}/gate/estimate", responses=ERRORS)
async def gate_estimate(request: Request, bot_id: BotId, ctx: Editor) -> GateEstimateOut:
    return _estimate_out(await request.app.state.gate.estimate_for(ctx, bot_id))


@router.post("/{institution_id}/bots/{bot_id}/gate", status_code=202, responses=ERRORS)
async def start_gate(request: Request, bot_id: BotId, ctx: Editor) -> GateRunOut:
    ip_hash = request.app.state.sessions.ip_key(client_ip(request))
    return _run_out(await request.app.state.gate.start(ctx, bot_id, ip_hash=ip_hash))


@router.get("/{institution_id}/bots/{bot_id}/gate", responses=ERRORS)
async def latest_gate(request: Request, bot_id: BotId, ctx: Editor) -> LatestGateOut:
    status = await request.app.state.gate.latest(ctx, bot_id)
    return LatestGateOut(
        run=None if status.run is None else _run_out(status.run),
        governing=None if status.governing is None else _run_out(status.governing),
        startable=status.startable,
    )


@router.get("/{institution_id}/bots/{bot_id}/gate/{run_id}", responses=ERRORS)
async def gate_run(request: Request, bot_id: BotId, run_id: RunId, ctx: Editor) -> GateRunOut:
    return _run_out(await request.app.state.gate.get(ctx, bot_id, run_id))
