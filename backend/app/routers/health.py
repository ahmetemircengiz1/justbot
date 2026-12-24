"""Health endpoints (Spec 07 §4).

`/health` is public and says only that the process is alive. `/health/deep`
reports per-dependency status and is restricted to monitoring by the
`require_internal_token` dependency (constant-time comparison; unknown callers
get 404); it is also not routed by the public reverse proxy. Checks run
concurrently with a timeout so one hanging dependency cannot block the probe.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from app.errors import ProblemError
from app.security.route_auth import auth_dependency
from app.services.observability import metrics
from app.services.ops.schedule import job_states

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])

HealthCheck = Callable[[], Awaitable[bool]]
CHECK_TIMEOUT_SECONDS = 2.0


class HealthOut(BaseModel):
    status: str


class DeepHealthOut(BaseModel):
    status: str
    checks: dict[str, str]


@auth_dependency
async def require_internal_token(request: Request, x_internal_token: str | None = Header(default=None)) -> None:
    """Auth dependency for monitoring-only routes."""
    expected = request.app.state.settings.health_deep_token.get_secret_value()
    if not expected or not x_internal_token or not hmac.compare_digest(x_internal_token.encode(), expected.encode()):
        raise ProblemError(404, "not_found")


async def _run_check(name: str, check: HealthCheck) -> str:
    try:
        ok = await asyncio.wait_for(check(), timeout=CHECK_TIMEOUT_SECONDS)
    except TimeoutError:
        logger.warning("health_check_failed name=%s reason=timeout", name)
        return "timeout"
    except Exception as exc:  # noqa: BLE001 - a failing dependency is reported, not raised
        logger.warning("health_check_failed name=%s type=%s", name, type(exc).__name__)
        return "fail"
    if not ok:
        logger.warning("health_check_failed name=%s reason=unhealthy", name)
    return "ok" if ok else "fail"


@router.get("/health", response_model=HealthOut)
async def health() -> HealthOut:
    # PUBLIC ENDPOINT: liveness probe for the reverse proxy and container runtime; returns no data.
    return HealthOut(status="ok")


@router.get("/metrics", dependencies=[Depends(require_internal_token)], response_class=Response)
async def metrics_exposition(request: Request) -> Response:
    """Prometheus metrics (Spec 07 section 5.2): internal only, behind the same token as the deep health
    check, and cut at the edge (Caddy). Labels hold no user, institution or bot value."""
    try:
        metrics.scheduled_jobs(await asyncio.wait_for(job_states(request.app.state.db), timeout=2))
    except Exception as error:  # noqa: BLE001 - the gauges keep their last values; they go stale
        logger.warning("metrics_scheduled_jobs_unread error=%s", type(error).__name__)
    return Response(content=metrics.exposition(), media_type=metrics.CONTENT_TYPE)


@router.get(
    "/health/deep",
    response_model=DeepHealthOut,
    dependencies=[Depends(require_internal_token)],
    responses={503: {"model": DeepHealthOut, "description": "At least one dependency is unhealthy."}},
)
async def health_deep(request: Request) -> JSONResponse:
    checks: dict[str, HealthCheck] = request.app.state.health_checks
    names = list(checks)
    statuses = await asyncio.gather(*(_run_check(n, checks[n]) for n in names))
    results = dict(zip(names, statuses, strict=True))
    healthy = all(v == "ok" for v in results.values())
    body = DeepHealthOut(status="ok" if healthy else "degraded", checks=results)
    return JSONResponse(body.model_dump(), status_code=200 if healthy else 503)
