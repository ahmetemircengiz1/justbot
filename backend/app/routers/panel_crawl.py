"""Panel: what is crawled for a bot, and when (ING-081, ING-090, ING-094).

A target's first crawl is approved like any source a machine brought:
`POST .../sources/{source_id}/approve` (ING-093).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.i18n.messages import negotiate_language
from app.models.crawl import MAX_START_URLS, MAX_TARGET_PAGES
from app.schemas.jobs import JobErrorOut, JobState, job_error_out
from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import AnyMember, Editor
from app.services.crawl.runner import COUNTERS
from app.services.crawl.targets import MAX_NAME, TargetSpec, TargetView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-crawl"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {
    400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM, 429: PROBLEM,
}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
TargetId = Annotated[str, Path(min_length=1, max_length=40)]
Name = Annotated[str, Field(min_length=1, max_length=MAX_NAME)]
Url = Annotated[str, Field(min_length=1, max_length=2000)]
Patterns = Annotated[list[Annotated[str, Field(min_length=1, max_length=200)]], Field(max_length=50)]


class TargetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    start_urls: Annotated[list[Url], Field(min_length=1, max_length=MAX_START_URLS)]
    include_patterns: Patterns = []
    exclude_patterns: Patterns = []
    is_announcement: bool = False
    max_pages: Annotated[int, Field(ge=1, le=MAX_TARGET_PAGES)] = MAX_TARGET_PAGES


class TargetChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    exclude_patterns: Patterns | None = None
    enabled: bool | None = None


class PageChangeOut(BaseModel):
    change: Literal["added", "changed", "removed"]
    url: str


class CrawlSummaryOut(BaseModel):
    requests: int
    added: int
    changed: int
    unchanged: int
    removed: int
    errors: int
    refused: int
    shell: int  # pages that build their text in the browser (ING-086)
    kept: int
    stopped: Literal["pages", "requests", "time", "storage"] | None
    changes: list[PageChangeOut]


class TargetOut(BaseModel):
    id: str
    source_id: str
    name: str
    domain: str
    domain_verified: bool
    start_urls: list[str]
    include_patterns: list[str]
    exclude_patterns: list[str]
    is_announcement: bool
    max_pages: int
    enabled: bool
    awaiting_approval: bool
    pages: int
    flagged_chunks: int
    next_run_at: datetime | None
    last_run_at: datetime | None
    last_summary: CrawlSummaryOut | None
    job_id: str | None
    job_state: JobState | None
    job_error: JobErrorOut | None


class TargetsOut(BaseModel):
    items: list[TargetOut]


def _target_out(request: Request, view: TargetView) -> TargetOut:
    lang = negotiate_language(request.headers.get("accept-language"))
    summary = None
    if view.last_summary:
        summary = CrawlSummaryOut(
            **{name: view.last_summary.get(name, 0) for name in (*COUNTERS, "kept")},
            stopped=view.last_summary.get("stopped"),
            changes=[PageChangeOut(**change) for change in view.last_summary.get("changes", [])],
        )
    return TargetOut(
        id=view.public_id,
        source_id=view.source_public_id,
        name=view.name,
        domain=view.domain,
        domain_verified=view.domain_verified,
        start_urls=view.start_urls,
        include_patterns=view.include_patterns,
        exclude_patterns=view.exclude_patterns,
        is_announcement=view.is_announcement,
        max_pages=view.max_pages,
        enabled=view.enabled,
        awaiting_approval=view.awaiting_approval,
        pages=view.pages,
        flagged_chunks=view.flagged_chunks,
        next_run_at=view.next_run_at,
        last_run_at=view.last_run_at,
        last_summary=summary,
        job_id=view.job_public_id,
        job_state=view.job_state,  # type: ignore[arg-type]
        job_error=job_error_out(view.job_error, lang),
    )


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


@router.get("/{institution_id}/bots/{bot_id}/crawl-targets", responses=ERRORS)
async def list_targets(request: Request, bot_id: BotId, ctx: AnyMember) -> TargetsOut:
    return TargetsOut(items=[_target_out(request, v) for v in await request.app.state.crawl.list(ctx, bot_id)])


@router.post("/{institution_id}/bots/{bot_id}/crawl-targets", status_code=201, responses=ERRORS)
async def create_target(request: Request, bot_id: BotId, body: TargetIn, ctx: Editor) -> TargetOut:
    """The first crawl starts at once; nothing it finds is used before the target is approved."""
    spec = TargetSpec(
        name=body.name,
        start_urls=body.start_urls,
        include_patterns=body.include_patterns,
        exclude_patterns=body.exclude_patterns,
        is_announcement=body.is_announcement,
        max_pages=body.max_pages,
    )
    return _target_out(request, await request.app.state.crawl.create(ctx, bot_id, spec, ip_hash=_ip_hash(request)))


@router.patch("/{institution_id}/bots/{bot_id}/crawl-targets/{target_id}", responses=ERRORS)
async def change_target(
    request: Request, bot_id: BotId, target_id: TargetId, body: TargetChangeIn, ctx: Editor
) -> TargetOut:
    view = await request.app.state.crawl.change(
        ctx,
        bot_id,
        target_id,
        name=body.name,
        exclude_patterns=body.exclude_patterns,
        enabled=body.enabled,
        ip_hash=_ip_hash(request),
    )
    return _target_out(request, view)


@router.post("/{institution_id}/bots/{bot_id}/crawl-targets/{target_id}/run", status_code=202, responses=ERRORS)
async def run_target(request: Request, bot_id: BotId, target_id: TargetId, ctx: Editor) -> TargetOut:
    return _target_out(request, await request.app.state.crawl.run_now(ctx, bot_id, target_id))


@router.delete("/{institution_id}/bots/{bot_id}/crawl-targets/{target_id}", status_code=204, responses=ERRORS)
async def remove_target(request: Request, bot_id: BotId, target_id: TargetId, ctx: Editor) -> Response:
    """The target and everything it brought."""
    await request.app.state.crawl.remove(ctx, bot_id, target_id, ip_hash=_ip_hash(request))
    return Response(status_code=204)
