"""Panel: ingestion job status (ARC-011, Spec 02 §12; every member may read, Spec 04 §7.4).

Thin shell over `JobService`. Error texts follow the caller's language and carry
no internal detail (ING-120).
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request

from app.i18n.messages import negotiate_language
from app.schemas.jobs import JobOut, JobsOut, JobState, job_out
from app.security.panel_auth import require_csrf
from app.security.tenant_auth import AnyMember

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-jobs"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM}
JobId = Annotated[str, Path(min_length=1, max_length=40)]
BotFilter = Annotated[str | None, Query(min_length=1, max_length=40)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
# The panel shows the latest first: a bot's newest jobs and documents are the ones being watched.
Order = Annotated[Literal["oldest", "newest"], Query()]


@router.get("/{institution_id}/jobs", responses=ERRORS)
async def list_jobs(
    request: Request,
    ctx: AnyMember,
    bot_id: BotFilter = None,
    state: JobState | None = None,
    limit: Limit = 50,
    cursor: Cursor = None,
    order: Order = "oldest",
) -> JobsOut:
    page = await request.app.state.jobs.list(
        ctx, bot_public_id=bot_id, state=state, limit=limit, cursor=cursor, newest=order == "newest"
    )
    lang = negotiate_language(request.headers.get("accept-language"))
    return JobsOut(items=[job_out(v, lang) for v in page.items], next_cursor=page.next_cursor)


@router.get("/{institution_id}/jobs/{job_id}", responses=ERRORS)
async def get_job(request: Request, job_id: JobId, ctx: AnyMember) -> JobOut:
    view = await request.app.state.jobs.get(ctx, job_id)
    return job_out(view, negotiate_language(request.headers.get("accept-language")))
