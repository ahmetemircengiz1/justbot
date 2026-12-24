"""Crawl targets: what is read for a bot, and when (ING-081, ING-082, ING-090, ING-093, ING-094).

A target reads one verified domain from a few start URLs and keeps its pages in one `crawl_section`
source, which an editor approves once, after the first crawl (`SourceApprovals`). Where it reads is
fixed when it is made; reading more is another target with its own approval. Excluding more, pausing
and renaming are allowed, as they never bring in anything new.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import Chunk, CrawlPage, CrawlTarget, Document, DocumentVersion, Domain, Job, Source
from app.models.crawl import MAX_START_URLS, MAX_TARGET_PAGES
from app.providers.object_store import ObjectStore
from app.services.api_keys.service import KeyPrincipal
from app.services.content.bots import EDITOR_UP, BotService, clean_text
from app.services.content.job_states import FINAL
from app.services.content.jobs import JobQueue, create_job
from app.services.content.push import _locked_bot
from app.services.content.sources import _bot_id
from app.services.content.storage import remove_objects
from app.services.content.vocabulary import content_changed, lock_bot
from app.services.crawl.scope import Scope, clean_patterns, file_kind, normalize_url
from app.services.identity.members import TenantPrincipal
from app.services.limits.sliding_window import SlidingWindowLimiter

logger = logging.getLogger(__name__)

MAX_TARGETS = 20
MAX_NAME = 200
CRAWL_TIER = 3
ANNOUNCEMENTS_EVERY = timedelta(hours=6)
PAGES_EVERY = timedelta(days=7)
RUNS_PER_HOUR = 3  # "crawl now", per bot
SCHEDULE_EVERY = timedelta(seconds=60)
SCHEDULE_BATCH = 100
EXPIRE_EVERY = timedelta(minutes=10)


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


@dataclass(frozen=True)
class TargetSpec:
    name: str
    start_urls: Sequence[str]
    include_patterns: Sequence[str]
    exclude_patterns: Sequence[str]
    is_announcement: bool
    max_pages: int = MAX_TARGET_PAGES


@dataclass(frozen=True)
class TargetView:
    public_id: str
    source_public_id: str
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
    pages: int  # with a document
    flagged_chunks: int  # waiting for review
    next_run_at: datetime | None
    last_run_at: datetime | None
    last_summary: dict[str, Any]
    job_public_id: str | None
    job_state: str | None
    job_error: str | None


def every(is_announcement: bool) -> timedelta:
    return ANNOUNCEMENTS_EVERY if is_announcement else PAGES_EVERY


async def start(s: AsyncSession, target: Any, *, created_by: uuid.UUID | None, now: datetime) -> uuid.UUID | None:
    """Queue a crawl of a target whose row is locked; None while one still runs (a second one does
    not join it)."""
    if target.last_job_id is not None:
        running = await s.scalar(
            select(Job.id).where(
                Job.id == target.last_job_id,
                Job.institution_id == target.institution_id,
                Job.state.notin_(tuple(FINAL)),
            )
        )
        if running is not None:
            return None
    job_id, _ = await create_job(
        s,
        institution_id=target.institution_id,
        bot_id=target.bot_id,
        kind="crawl",
        document_version_id=None,
        created_by=created_by,
        now=now,
    )
    await s.execute(
        update(CrawlTarget)
        .where(CrawlTarget.id == target.id, CrawlTarget.institution_id == target.institution_id)
        .values(last_job_id=job_id, next_run_at=now + every(target.is_announcement))
    )
    return job_id


_RUN = (
    CrawlTarget.id, CrawlTarget.institution_id, CrawlTarget.bot_id, CrawlTarget.is_announcement, CrawlTarget.last_job_id
)


class CrawlService:
    def __init__(
        self, db: Database, store: ObjectStore | None, queue: JobQueue | None, limiter: SlidingWindowLimiter, clock: Clock
    ) -> None:
        self._db = db
        self._store = store
        self._queue = queue
        self._limiter = limiter
        self._clock = clock

    async def list(self, ctx: TenantPrincipal, bot: str) -> list[TargetView]:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            bot_id = await _bot_id(s, ctx.institution_id, bot)
            return await _views(s, ctx.institution_id, bot_id)

    async def create(self, ctx: TenantPrincipal, bot: str, spec: TargetSpec, *, ip_hash: str | None) -> TargetView:
        name = clean_text(spec.name, min_length=1, max_length=MAX_NAME)
        include, exclude = clean_patterns(spec.include_patterns), clean_patterns(spec.exclude_patterns)
        if include is None or exclude is None or not 1 <= spec.max_pages <= MAX_TARGET_PAGES:
            raise _invalid()
        if not 1 <= len(spec.start_urls) <= MAX_START_URLS:
            raise _invalid()
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot)
            mine = (CrawlTarget.institution_id == ctx.institution_id, CrawlTarget.bot_id == bot_id)
            count = await s.scalar(select(func.count()).select_from(CrawlTarget).where(*mine))
            if (count or 0) >= MAX_TARGETS:
                raise ProblemError(409, "conflict")
            domain_id, hostname, urls = await _domain(s, ctx.institution_id, spec.start_urls)
            scope = Scope.build(hostname, urls, include, exclude)
            if not all(scope.follows(url) and file_kind(url) is None for url in urls):
                raise _invalid()
            source_id, target_id, target_public = uuid7(), uuid7(), public_id("crw")
            s.add(
                Source(
                    id=source_id,
                    public_id=public_id("src"),
                    institution_id=ctx.institution_id,
                    bot_id=bot_id,
                    kind="crawl_section",
                    tier=CRAWL_TIER,
                    title=name,
                    status="pending",
                    created_by=ctx.user_id,
                    created_at=now,
                    updated_at=now,
                )
            )
            await s.flush()
            await s.execute(
                insert(CrawlTarget).values(
                    id=target_id,
                    public_id=target_public,
                    institution_id=ctx.institution_id,
                    bot_id=bot_id,
                    domain_id=domain_id,
                    source_id=source_id,
                    name=name,
                    start_urls=urls,
                    include_patterns=include,
                    exclude_patterns=exclude,
                    is_announcement=spec.is_announcement,
                    max_pages=spec.max_pages,
                    created_at=now,
                )
            )
            row = (await s.execute(select(*_RUN).where(CrawlTarget.id == target_id))).one()
            job_id = await start(s, row, created_by=ctx.user_id, now=now)
            await BotService._audit(s, ctx, "crawl_target.created", target_public, {"hostname": hostname}, ip_hash)
            view = (await _views(s, ctx.institution_id, bot_id, target_id))[0]
        await self._enqueue(ctx.institution_id, job_id)
        return view

    async def change(
        self,
        ctx: TenantPrincipal,
        bot: str,
        target: str,
        *,
        name: str | None,
        exclude_patterns: Sequence[str] | None,
        enabled: bool | None,
        ip_hash: str | None,
    ) -> TargetView:
        values: dict[str, Any] = {}
        if name is not None:
            values["name"] = clean_text(name, min_length=1, max_length=MAX_NAME)
        if exclude_patterns is not None:
            exclude = clean_patterns(exclude_patterns)
            if exclude is None:
                raise _invalid()
            values["exclude_patterns"] = exclude
        if enabled is not None:
            values["enabled"] = enabled
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot)
            row = await self._row(s, ctx.institution_id, bot_id, target)
            if not set(row.exclude_patterns) <= set(values.get("exclude_patterns", row.exclude_patterns)):
                # Excluding less brings new pages in: that is a new target, approved on its own.
                raise ProblemError(409, "conflict")
            if values:
                await s.execute(
                    update(CrawlTarget)
                    .where(CrawlTarget.id == row.id, CrawlTarget.institution_id == ctx.institution_id)
                    .values(**values)
                )
                if "name" in values:
                    await s.execute(
                        update(Source)
                        .where(Source.id == row.source_id, Source.institution_id == ctx.institution_id)
                        .values(title=values["name"], updated_at=self._clock())
                    )
                await BotService._audit(
                    s, ctx, "crawl_target.changed", target, {field: True for field in values}, ip_hash
                )
            return (await _views(s, ctx.institution_id, bot_id, row.id))[0]

    async def remove(self, ctx: TenantPrincipal, bot: str, target: str, *, ip_hash: str | None) -> None:
        """The target, its pages and their documents; the files after the commit."""
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot)
            await lock_bot(s, ctx.institution_id, bot_id)  # the bot row first (see vocabulary.py)
            row = await self._row(s, ctx.institution_id, bot_id, target)
            keys = list(
                await s.scalars(
                    select(DocumentVersion.storage_key)
                    .join(Document, Document.id == DocumentVersion.document_id)
                    .where(
                        Document.source_id == row.source_id,
                        DocumentVersion.institution_id == ctx.institution_id,
                        DocumentVersion.storage_key.is_not(None),
                    )
                )
            )
            await s.execute(
                delete(Source).where(Source.id == row.source_id, Source.institution_id == ctx.institution_id)
            )
            await content_changed(s, ctx.institution_id, bot_id)
            await BotService._audit(s, ctx, "crawl_target.removed", target, {"versions": len(keys)}, ip_hash)
        await remove_objects(self._store, ctx.institution_id, keys)

    async def run_now(self, ctx: TenantPrincipal, bot: str, target: str) -> TargetView:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot)
            row = await self._row(s, ctx.institution_id, bot_id, target)
            job_ids = await self._run(s, bot_id, [row], ctx.user_id)
            view = (await _views(s, ctx.institution_id, bot_id, row.id))[0]
        for job_id in job_ids:
            await self._enqueue(ctx.institution_id, job_id)
        return view

    async def run_for_key(self, principal: KeyPrincipal, bot: str) -> list[str]:
        """Every active target of the bot; the public ids of their jobs (Spec 05 section 4)."""
        async with tenant_session(self._db, principal.institution_id) as s:
            bot_id = await _locked_bot(s, principal, bot, self._clock())
            rows = (
                await s.execute(
                    _runnable(principal.institution_id)
                    .where(CrawlTarget.bot_id == bot_id, CrawlTarget.enabled.is_(True), Domain.verified_at.is_not(None))
                    .order_by(CrawlTarget.id)
                )
            ).all()
            if not rows:
                raise ProblemError(409, "conflict")
            job_ids = await self._run(s, bot_id, rows, None)
            public = list(
                await s.scalars(
                    select(Job.public_id)
                    .join(CrawlTarget, CrawlTarget.last_job_id == Job.id)
                    .where(CrawlTarget.id.in_([r.id for r in rows]), Job.institution_id == principal.institution_id)
                    .order_by(CrawlTarget.id)
                )
            )
        for job_id in job_ids:
            await self._enqueue(principal.institution_id, job_id)
        return public

    # --- helpers ----------------------------------------------------------------------------

    async def _run(
        self, s: AsyncSession, bot_id: uuid.UUID, rows: Sequence[Any], created_by: uuid.UUID | None
    ) -> list[uuid.UUID]:
        if any(row.verified_at is None for row in rows):
            raise ProblemError(409, "domain_unverified")
        decision = await self._limiter.hit(f"crawl:{bot_id}", limit=RUNS_PER_HOUR, window=timedelta(hours=1))
        if not decision.allowed:
            raise ProblemError(429, "rate_limited", decision.headers())
        started = [await start(s, row, created_by=created_by, now=self._clock()) for row in rows]
        return [job_id for job_id in started if job_id is not None]

    async def _enqueue(self, institution_id: uuid.UUID, job_id: uuid.UUID | None) -> None:
        if job_id is None or self._queue is None:
            return
        try:
            await self._queue.enqueue(institution_id, job_id)
        except Exception as error:  # noqa: BLE001 - the recovery loop enqueues it
            logger.warning("job_enqueue_failed error=%s", type(error).__name__)

    @staticmethod
    async def _row(s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID, target: str) -> Any:
        if not is_public_id(target, "crw"):
            raise _not_found()
        query = _runnable(institution_id).where(CrawlTarget.public_id == target, CrawlTarget.bot_id == bot_id)
        row = (await s.execute(query)).one_or_none()
        if row is None:
            raise _not_found()
        return row


def _runnable(institution_id: uuid.UUID):
    return (
        select(*_RUN, CrawlTarget.source_id, CrawlTarget.exclude_patterns, Domain.verified_at)
        .join(Domain, (Domain.id == CrawlTarget.domain_id) & (Domain.institution_id == CrawlTarget.institution_id))
        .where(CrawlTarget.institution_id == institution_id)
        .with_for_update(of=CrawlTarget)
    )


async def _domain(
    s: AsyncSession, institution_id: uuid.UUID, start_urls: Sequence[str]
) -> tuple[uuid.UUID, str, list[str]]:
    """The verified domain every start URL is in (the closest one), and the URLs as requested."""
    rows = (
        await s.execute(
            select(Domain.id, Domain.hostname).where(
                Domain.institution_id == institution_id, Domain.verified_at.is_not(None)
            )
        )
    ).all()
    for row in sorted(rows, key=lambda d: -len(d.hostname)):
        urls = [normalize_url(url, row.hostname) for url in start_urls]
        if all(url is not None for url in urls):
            return row.id, row.hostname, list(dict.fromkeys(url for url in urls if url is not None))
    raise ProblemError(409, "domain_unverified")


async def _views(
    s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID, target_id: uuid.UUID | None = None
) -> list[TargetView]:
    pages = (
        select(func.count())
        .select_from(CrawlPage)
        .where(CrawlPage.target_id == CrawlTarget.id, CrawlPage.document_id.is_not(None))
        .correlate(CrawlTarget)
        .scalar_subquery()
    )
    flagged = (
        select(func.count())
        .select_from(Chunk)
        .join(Document, Document.current_version_id == Chunk.document_version_id)
        .where(
            Document.source_id == CrawlTarget.source_id,
            Chunk.institution_id == institution_id,
            Chunk.review_status == "pending",
        )
        .correlate(CrawlTarget)
        .scalar_subquery()
    )
    query = (
        select(
            CrawlTarget,
            Domain.hostname,
            Domain.verified_at,
            Source.public_id.label("source"),
            Source.approved_at,
            Job.public_id.label("job"),
            Job.state.label("job_state"),
            Job.error_code.label("job_error"),
            pages.label("pages"),
            flagged.label("flagged"),
        )
        .join(Domain, (Domain.id == CrawlTarget.domain_id) & (Domain.institution_id == CrawlTarget.institution_id))
        .join(Source, (Source.id == CrawlTarget.source_id) & (Source.institution_id == CrawlTarget.institution_id))
        .outerjoin(Job, (Job.id == CrawlTarget.last_job_id) & (Job.institution_id == CrawlTarget.institution_id))
        .where(CrawlTarget.institution_id == institution_id, CrawlTarget.bot_id == bot_id)
        .order_by(CrawlTarget.created_at, CrawlTarget.id)
        .execution_options(populate_existing=True)
    )
    if target_id is not None:
        query = query.where(CrawlTarget.id == target_id)
    out = []
    for row in (await s.execute(query)).all():
        t = row.CrawlTarget
        out.append(
            TargetView(
                public_id=t.public_id,
                source_public_id=row.source,
                name=t.name,
                domain=row.hostname,
                domain_verified=row.verified_at is not None,
                start_urls=list(t.start_urls),
                include_patterns=list(t.include_patterns),
                exclude_patterns=list(t.exclude_patterns),
                is_announcement=t.is_announcement,
                max_pages=t.max_pages,
                enabled=t.enabled,
                awaiting_approval=row.approved_at is None,
                pages=row.pages,
                flagged_chunks=row.flagged,
                next_run_at=t.next_run_at,
                last_run_at=t.last_run_at,
                last_summary=dict(t.last_summary or {}),
                job_public_id=row.job,
                job_state=row.job_state,
                job_error=row.job_error,
            )
        )
    return out


# --- the worker's loops ----------------------------------------------------------------------


async def schedule_due(db: Database, queue: JobQueue, clock: Clock) -> int:
    """Queue a crawl of every target whose time has come and whose domain still stands."""
    async with unscoped_session(db) as s:
        due = (
            await s.execute(text("SELECT institution_id, target_id FROM crawl_due(:now, :limit)"), {"now": clock(), "limit": SCHEDULE_BATCH})
        ).all()
    started = 0
    for institution_id, target_id in due:
        now = clock()
        async with tenant_session(db, institution_id) as s:
            query = select(*_RUN).where(
                CrawlTarget.id == target_id,
                CrawlTarget.institution_id == institution_id,
                CrawlTarget.enabled.is_(True),
                CrawlTarget.next_run_at <= now,
            )
            row = (await s.execute(query.with_for_update(skip_locked=True))).one_or_none()
            job_id = None if row is None else await start(s, row, created_by=None, now=now)
        if job_id is not None:
            started += 1
            await queue.enqueue(institution_id, job_id)
    return started


async def expire_announcements(db: Database, clock: Clock) -> int:
    """Take announcements past their date out of the index (ING-071). Search already skips them;
    this ends the cached answers and the profiles that came from them."""
    async with unscoped_session(db) as s:
        query = text("SELECT institution_id, bot_id FROM expired_announcements(:now, 1000)")
        bots = (await s.execute(query, {"now": clock()})).all()
    closed = 0
    for institution_id, bot_id in bots:
        async with tenant_session(db, institution_id) as s:
            await lock_bot(s, institution_id, bot_id)  # the bot row first (see vocabulary.py)
            result = await s.execute(
                update(Chunk)
                .where(
                    Chunk.institution_id == institution_id,
                    Chunk.bot_id == bot_id,
                    Chunk.is_active.is_(True),
                    Chunk.pinned.is_(False),
                    Chunk.expires_at <= clock(),
                )
                .values(is_active=False)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount:
                closed += result.rowcount
                await content_changed(s, institution_id, bot_id)
    if closed:
        logger.info("announcements_expired chunks=%d", closed)
    return closed


async def crawl_loop(db: Database, queue: JobQueue, clock: Clock, *, period: timedelta = SCHEDULE_EVERY) -> None:
    rounds = 0
    while True:
        try:
            if rounds % max(1, EXPIRE_EVERY // period) == 0:
                await expire_announcements(db, clock)
            await schedule_due(db, queue, clock)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the loop must outlive a database hiccup
            logger.warning("crawl_loop_failed error=%s", type(error).__name__)
        rounds += 1
        await asyncio.sleep(period.total_seconds())
