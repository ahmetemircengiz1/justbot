"""The crawl job: read a target's pages and hand what changed to the ingest line (ING-083 to ING-094).

One request at a time, at the host's own pace (`robots.txt`'s delay, at least one second). The start
URLs come first, then the pages known from earlier crawls, then the sitemap, then the links found on
the way, down to depth 5. Pages are described in the parser-sandbox; this process only follows
checked URLs. A page whose main text has the fingerprint of last time costs nothing more; a changed
one becomes a new version of its document and an ingest job, which waits for the target's first
approval like any crawled content. A page that answers 404 or 410 twice in a row, moved away, asks
not to be indexed or was excluded since leaves search; a server error says nothing about the page.

A retry starts over and finds what the first attempt stored unchanged.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx
from redis.asyncio import Redis
from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import public_id, uuid7
from app.models import Bot, Chunk, CrawlPage, CrawlTarget, Document, DocumentVersion, Domain, Institution, Job, Source
from app.models.crawl import MAX_TARGET_PAGES
from app.providers.object_store import ObjectStore, new_key
from app.services.content.bots import BotSettings, clean_text
from app.services.content.job_states import JobFailure
from app.services.content.jobs import JobQueue, StageContext, create_job
from app.services.content.personal_data import scan
from app.services.content.push import _expiry
from app.services.content.sniff import Sniffer, SniffRejected, check_extension
from app.services.content.sources import MAX_TITLE, _used_bytes, clean_filename
from app.services.content.storage import remove_objects
from app.services.content.vocabulary import content_changed, lock_bot
from app.services.crawl.fetcher import Fetched, Fetcher, FetchFailed, inflate
from app.services.crawl.guard import FetchBlocked
from app.services.crawl.page import PageInfo, published_at, to_utf8
from app.services.crawl.scope import NOTHING_ALLOWED, Robots, Scope, file_kind, normalize_url, parse_robots, sitemap_urls

logger = logging.getLogger(__name__)

MAX_DEPTH = 5
MAX_REQUESTS = 1500  # pages asked for in one crawl, kept or not
MAX_SITEMAPS = 20
MAX_QUEUE = 20_000
MAX_SECONDS = 3 * 60 * 60
MIN_DELAY = 1.0
GONE_AFTER = 2
MAX_CHANGES = 50
MAX_SITEMAP_BYTES = 5 * 1024 * 1024
MAX_ROBOTS_BYTES = 1024 * 1024
_HTML = ("text/html", "application/xhtml+xml")
_FILES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}
COUNTERS = ("requests", "added", "changed", "unchanged", "removed", "errors", "refused", "shell")

Pace = Callable[[str, float], Awaitable[None]]


class PageReader(Protocol):
    async def page(self, data: bytes) -> PageInfo: ...


class HostPace:
    """Waits for a host's turn, shared by every crawl through Redis."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def __call__(self, host: str, delay: float) -> None:
        key, milliseconds = f"crawl:host:{host}", max(1, int(delay * 1000))
        while not await self._redis.set(key, "1", nx=True, px=milliseconds):
            left = await self._redis.pttl(key)
            await asyncio.sleep(max(left, 20) / 1000)


@dataclass(frozen=True)
class _Target:
    id: uuid.UUID
    institution_id: uuid.UUID
    bot_id: uuid.UUID
    source_id: uuid.UUID
    domain: str
    is_announcement: bool
    start_urls: tuple[str, ...]
    scope: Scope
    limit: int
    elsewhere: frozenset[str]  # pages another target of the bot keeps
    lifetime: timedelta  # an announcement's, from its publication (ING-071)


@dataclass(frozen=True)
class _Known:
    etag: str | None = None
    last_modified: str | None = None
    content_hash: str | None = None  # None: not in search (never was, or left it)
    failures: int = 0
    document_id: uuid.UUID | None = None

    @property
    def live(self) -> bool:
        return self.document_id is not None and self.content_hash is not None

    @property
    def deleted(self) -> bool:
        """An editor removed its document: it is not brought back."""
        return self.document_id is None and self.content_hash is not None


@dataclass(frozen=True)
class _Content:
    """What a URL holds today, ready to be stored."""

    fingerprint: str
    data: bytes
    content_type: str
    title: str
    filename: str | None
    published_at: datetime | None


@dataclass
class _Run:
    target: _Target
    known: dict[str, _Known]
    hashes: dict[str, str]  # fingerprint -> the URL that keeps it
    started: float
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(COUNTERS, 0))
    kept: set[str] = field(default_factory=set)
    answered: int = 0
    changes: list[dict[str, str]] = field(default_factory=list)
    stopped: str | None = None  # why pages were left out: pages, requests, time, storage
    robots: dict[str, Robots] = field(default_factory=dict)

    def note(self, change: str, url: str) -> None:
        self.counts[change] += 1
        if len(self.changes) < MAX_CHANGES:
            self.changes.append({"change": change, "url": url})

    def live(self) -> int:
        return sum(1 for known in self.known.values() if known.live)


class CrawlRunner:
    def __init__(
        self,
        db: Database,
        store: ObjectStore,
        queue: JobQueue,
        fetcher: Fetcher,
        reader: PageReader,
        pace: Pace,
        clock: Clock,
        *,
        quota_bytes: int,
    ) -> None:
        self._db = db
        self._store = store
        self._queue = queue
        self._fetcher = fetcher
        self._reader = reader
        self._pace = pace
        self._clock = clock
        self._quota = quota_bytes

    def handlers(self) -> dict[tuple[str, str], Callable[[StageContext], Awaitable[None]]]:
        return {("crawl", "crawling"): self.crawl}

    async def crawl(self, ctx: StageContext) -> None:
        target, known = await self._load(ctx)
        hashes = {k.content_hash: url for url, k in known.items() if k.live and k.content_hash}
        run = _Run(target, known, hashes, time.monotonic())
        for url, page in list(known.items()):  # excluded by an editor since the last crawl
            if page.live and not target.scope.keeps(url):
                await self._hide(run, url, status=None)
        queue: deque[tuple[str, int]] = deque((url, 0) for url in target.start_urls)
        seen = set(target.start_urls)

        def push(url: str | None, depth: int) -> None:
            if url is None or depth > MAX_DEPTH or url in seen or len(seen) >= MAX_QUEUE:
                return
            if target.scope.follows(url):
                seen.add(url)
                queue.append((url, depth))

        # A page known from before stays current even when nothing links to it any more.
        for url in sorted(url for url, page in known.items() if page.document_id is not None):
            push(url, 1)
        for url in await self._sitemap(run):
            push(url, 1)
        while queue:
            if run.counts["requests"] >= MAX_REQUESTS or time.monotonic() - run.started > MAX_SECONDS:
                run.stopped = "requests" if run.counts["requests"] >= MAX_REQUESTS else "time"
                break
            url, depth = queue.popleft()
            for link in await self._visit(run, url):
                push(link, depth + 1)
            await ctx.report(
                pages=run.counts["requests"], added=run.counts["added"], changed=run.counts["changed"]
            )  # also stops a run whose lease another worker took
        if run.answered == 0:
            raise JobFailure("site_unreachable")
        await self._finish(ctx, run)

    # --- one page -----------------------------------------------------------------------------

    async def _visit(self, run: _Run, url: str) -> list[str | None]:
        """Read one URL; the links to follow from it."""
        target, known = run.target, run.known.get(url, _Known())
        robots = await self._robots(run, url)
        if not robots.allows(_path(url)):
            run.counts["refused"] += 1
            if robots is not NOTHING_ALLOWED:  # an unreachable robots.txt is an outage, not a rule
                await self._hide(run, url, status=None)
            return []
        headers: dict[str, str] = {}
        if known.live:  # only what can be compared is asked about
            if known.etag:
                headers["If-None-Match"] = known.etag
            if known.last_modified:
                headers["If-Modified-Since"] = known.last_modified
        answer = await self._get(run, url, headers)
        if answer is None:
            return []
        landed = normalize_url(answer.url, target.domain)
        if landed != url:
            run.answered += answer.status == 200
            await self._gone(run, url, answer.status)  # it lives elsewhere now
            return [landed]
        if answer.status == 304 and headers:
            run.answered += 1
            run.counts["unchanged"] += 1
            run.kept.add(url)
            await self._seen(run, url, last_status=304, consecutive_failures=0)
            return []
        if answer.status in (404, 410):
            run.answered += 1
            await self._gone(run, url, answer.status)
            return []
        if answer.status != 200:
            run.counts["errors"] += 1
            if url in run.known:
                await self._seen(run, url, last_status=answer.status)
            return []
        run.answered += 1
        noindex = "noindex" in answer.headers.get("x-robots-tag", "").lower()
        if answer.content_type in _FILES or (answer.content_type not in _HTML and file_kind(url) is not None):
            content = None if noindex else self._file(run, url, answer)
            await (self._hide(run, url, status=200) if noindex else self._keep(run, url, answer, content))
            return []
        if answer.content_type not in _HTML:
            return []
        data = await asyncio.to_thread(to_utf8, answer.body, answer.headers.get("content-type", ""))
        try:
            page = await self._reader.page(data)
        except JobFailure:  # unreadable: this page is skipped, the crawl goes on
            run.counts["errors"] += 1
            return []
        run.counts["shell"] += page.shell
        if noindex or page.noindex:
            await self._hide(run, url, status=200)
        else:
            await self._keep(run, url, answer, self._page(run, url, data, page))
        base = normalize_url(page.base, target.domain, url) if page.base else None
        return [normalize_url(link, target.domain, base or url) for link in page.links]

    def _page(self, run: _Run, url: str, data: bytes, page: PageInfo) -> _Content | None:
        if page.sha256 is None:
            return None
        path = httpx.URL(url).path
        published = published_at(page, path, self._clock()) if run.target.is_announcement else None
        title = _title(page.title) or _title(path.rstrip("/").rsplit("/", 1)[-1]) or run.target.domain
        return _Content(page.sha256, data, "html", title, None, published)

    def _file(self, run: _Run, url: str, answer: Fetched) -> _Content | None:
        """A linked document through the upload's checks: the type by its bytes, the archive limits,
        a matching name (ING-085)."""
        kind = _FILES.get(answer.content_type) or file_kind(url) or "pdf"
        try:
            filename = clean_filename(httpx.URL(url).path.rsplit("/", 1)[-1])
        except ProblemError:
            filename = f"belge.{kind}"
        if not filename.lower().endswith(f".{kind}"):
            filename = f"{filename[:200]}.{kind}"
        sniffer = Sniffer()
        sniffer.feed(answer.body)
        try:
            content_type = sniffer.finish(filename)
            check_extension(filename, content_type)
        except SniffRejected:
            content_type = ""
        if content_type not in _FILES.values():
            run.counts["errors"] += 1
            return None
        title = _title(filename.rsplit(".", 1)[0]) or run.target.domain
        return _Content(hashlib.sha256(answer.body).hexdigest(), answer.body, content_type, title, filename, None)

    async def _keep(self, run: _Run, url: str, answer: Fetched, content: _Content | None) -> None:
        target, known = run.target, run.known.get(url, _Known())
        if content is None or not target.scope.keeps(url) or url in target.elsewhere or known.deleted:
            return
        if run.hashes.get(content.fingerprint, url) != url:
            return  # the same page under another address
        seen: dict[str, Any] = {
            "etag": answer.headers.get("etag", "")[:500] or None,
            "last_modified": answer.headers.get("last-modified", "")[:100] or None,
            "last_status": 200,
            "consecutive_failures": 0,
        }
        if content.published_at is not None and content.published_at + target.lifetime <= self._clock():
            # Already past its date: not stored, and it does not take the place of a current one.
            await self._hide(run, url, status=200)
            return
        if known.content_hash == content.fingerprint:
            run.counts["unchanged"] += 1
            run.kept.add(url)
            await self._seen(run, url, **seen)
            return
        if not known.live and run.live() >= target.limit:
            run.stopped = run.stopped or "pages"
            return
        if not await self._store_version(run, url, content, seen | {"content_hash": content.fingerprint}):
            return
        if known.content_hash is not None:
            run.hashes.pop(known.content_hash, None)
        run.hashes[content.fingerprint] = url
        run.kept.add(url)
        run.note("changed" if known.live else "added", url)

    async def _store_version(self, run: _Run, url: str, content: _Content, seen: dict[str, Any]) -> bool:
        """A new version (and, the first time, its document), the page's row and the ingest job in
        one transaction; the bytes before it, removed again when it does not commit."""
        target, now = run.target, self._clock()
        personal: list[str] = []
        if content.content_type == "html":  # PDF and DOCX are scanned after parsing (ING-054)
            personal = await asyncio.to_thread(scan, content.data.decode("utf-8"))
        key = new_key(target.institution_id)

        async def one() -> AsyncIterator[bytes]:
            yield content.data

        job_id: uuid.UUID | None = None
        document_id: uuid.UUID | None = None
        committed = False
        try:
            stored = await self._store.put(key, target.institution_id, one(), max_bytes=len(content.data))
            async with tenant_session(self._db, target.institution_id) as s:
                await self._alive(s, target)
                if await _used_bytes(s, target.institution_id) + stored.size > self._quota:
                    run.stopped = "storage"
                    return False
                document_id, version_no = await self._document(s, run, url, content, now)
                version_id = uuid7()
                s.add(
                    DocumentVersion(
                        id=version_id,
                        institution_id=target.institution_id,
                        document_id=document_id,
                        bot_id=target.bot_id,
                        version_no=version_no,
                        storage_key=key,
                        original_filename=content.filename,
                        sha256=stored.sha256,
                        byte_size=stored.size,
                        status="pending",
                        quality={"personal_data": personal} if personal else {},
                        created_at=now,
                    )
                )
                await s.flush()
                if version_no == 1:
                    await s.execute(
                        update(Document)
                        .where(Document.id == document_id, Document.institution_id == target.institution_id)
                        .values(current_version_id=version_id)
                    )
                job_id, _ = await create_job(
                    s,
                    institution_id=target.institution_id,
                    bot_id=target.bot_id,
                    kind="ingest",
                    document_version_id=version_id,
                    created_by=None,
                    now=now,
                )
                await self._save_seen(s, target, url, seen | {"document_id": document_id})
            committed = True
        finally:
            if not committed:
                await remove_objects(self._store, target.institution_id, [key])
        run.known[url] = _Known(seen["etag"], seen["last_modified"], seen["content_hash"], 0, document_id)
        try:
            await self._queue.enqueue(target.institution_id, job_id)
        except Exception as error:  # noqa: BLE001 - the recovery loop enqueues it
            logger.warning("job_enqueue_failed error=%s", type(error).__name__)
        return True

    async def _document(
        self, s: AsyncSession, run: _Run, url: str, content: _Content, now: datetime
    ) -> tuple[uuid.UUID, int]:
        """(the page's document with today's fields, the number of its next version). A URL whose
        type changed (a page that became a PDF) gets a new document and its old one ends."""
        target, known = run.target, run.known.get(url, _Known())
        fields: dict[str, Any] = {
            "title": content.title,
            "external_url": url,
            "published_at": content.published_at,
            "is_announcement": content.published_at is not None,
            "expires_at": await _expiry(s, target.institution_id, target.bot_id, content.published_at),
            "updated_at": now,
        }
        if known.document_id is not None:
            await lock_bot(s, target.institution_id, target.bot_id)  # the bot row first (see vocabulary.py)
            mine = (Document.id == known.document_id, Document.institution_id == target.institution_id)
            kind = await s.scalar(select(Document.content_type).where(*mine).with_for_update())
            if kind == content.content_type:
                await s.execute(update(Document).where(*mine).values(**fields))
                last = await s.scalar(
                    select(func.max(DocumentVersion.version_no)).where(
                        DocumentVersion.document_id == known.document_id,
                        DocumentVersion.institution_id == target.institution_id,
                    )
                )
                return known.document_id, (last or 0) + 1
            if kind is not None:
                await self._end(s, target, known.document_id, now)
        document_id = uuid7()
        await s.execute(
            insert(Document).values(
                id=document_id,
                public_id=public_id("doc"),
                institution_id=target.institution_id,
                source_id=target.source_id,
                bot_id=target.bot_id,
                original_filename=content.filename,
                content_type=content.content_type,
                pinned=False,
                created_at=now,
                **fields,
            )
        )
        return document_id, 1

    # --- leaving search -------------------------------------------------------------------------

    async def _gone(self, run: _Run, url: str, status: int) -> None:
        known = run.known.get(url)
        if known is None:
            return
        failures = known.failures + 1
        if known.live and failures >= GONE_AFTER:
            await self._hide(run, url, status=status, failures=failures)
        else:
            await self._seen(run, url, last_status=status, consecutive_failures=failures)

    async def _hide(self, run: _Run, url: str, *, status: int | None, failures: int = 0) -> None:
        """Out of search, not deleted. The fingerprint goes too, so the page comes back as a new
        version if it comes back."""
        known = run.known.get(url)
        if known is None or not known.live or known.document_id is None:
            return
        target, now = run.target, self._clock()
        async with tenant_session(self._db, target.institution_id) as s:
            await lock_bot(s, target.institution_id, target.bot_id)  # the bot row first (see vocabulary.py)
            await self._end(s, target, known.document_id, now)
            await self._save_seen(
                s,
                target,
                url,
                {
                    "content_hash": None,
                    "etag": None,
                    "last_modified": None,
                    "last_status": status,
                    "consecutive_failures": failures,
                },
            )
        run.hashes.pop(known.content_hash or "", None)
        run.known[url] = _Known(failures=failures, document_id=known.document_id)
        run.note("removed", url)

    @staticmethod
    async def _end(s: AsyncSession, target: _Target, document_id: uuid.UUID, now: datetime) -> None:
        """The document is past its date from now on, pinned or not: every rule that decides what
        can be found (indexing, the approval, the review queue) then leaves it out."""
        mine = (Document.id == document_id, Document.institution_id == target.institution_id)
        await s.execute(select(Document.id).where(*mine).with_for_update())
        await s.execute(update(Document).where(*mine).values(expires_at=now, pinned=False, updated_at=now))
        versions = select(DocumentVersion.id).where(
            DocumentVersion.document_id == document_id, DocumentVersion.institution_id == target.institution_id
        )
        await s.execute(
            update(Chunk)
            .where(Chunk.institution_id == target.institution_id, Chunk.document_version_id.in_(versions))
            .values(is_active=False, expires_at=now, pinned=False)
            .execution_options(synchronize_session=False)
        )
        await content_changed(s, target.institution_id, target.bot_id)

    # --- the site's own rules ---------------------------------------------------------------------

    async def _robots(self, run: _Run, url: str) -> Robots:
        parsed = httpx.URL(url)
        host = parsed.raw_host.decode("ascii")
        origin = f"{parsed.scheme}://{host}"
        if origin not in run.robots:
            await self._pace(host, MIN_DELAY)
            rules = NOTHING_ALLOWED  # a site that cannot say what it allows is not read (RFC 9309)
            try:
                answer = await self._fetcher.get(origin + "/robots.txt", run.target.domain, max_file_bytes=MAX_ROBOTS_BYTES)
                if answer.status == 200:
                    rules = parse_robots(answer.body.decode("utf-8", "replace"))
                elif 400 <= answer.status < 500 and answer.status != 429:  # 429: slow down, not "no rules"
                    rules = Robots()
            except FetchBlocked as error:
                logger.info("crawl_robots_blocked reason=%s", error.reason)
            except FetchFailed as error:
                logger.info("crawl_robots_failed reason=%s", error.reason)
            run.robots[origin] = rules
        return run.robots[origin]

    async def _sitemap(self, run: _Run) -> list[str | None]:
        """The URLs of the sites' sitemaps, one level of index followed."""
        waiting: deque[tuple[str, bool]] = deque()
        for start in run.target.start_urls:
            robots = await self._robots(run, start)
            parsed = httpx.URL(start)
            named = [*robots.sitemaps, f"{parsed.scheme}://{parsed.raw_host.decode('ascii')}/sitemap.xml"]
            waiting.extend((url, True) for url in named)
        asked: set[str] = set()
        found: list[str | None] = []
        while waiting and len(asked) < MAX_SITEMAPS and len(found) < MAX_QUEUE:
            raw, follow = waiting.popleft()
            url = normalize_url(raw, run.target.domain)
            if url is None or url in asked:
                continue
            asked.add(url)
            if not (await self._robots(run, url)).allows(_path(url)):
                continue
            answer = await self._get(run, url, {}, counted=False)
            if answer is None or answer.status != 200:
                continue
            body = answer.body
            if body[:2] == b"\x1f\x8b":
                try:
                    body = await asyncio.to_thread(inflate, body, MAX_SITEMAP_BYTES)
                except FetchFailed:
                    continue
            index, urls = await asyncio.to_thread(sitemap_urls, body[:MAX_SITEMAP_BYTES].decode("utf-8", "replace"))
            if not index:
                found.extend(normalize_url(inner, run.target.domain) for inner in urls)
            elif follow:
                waiting.extend((inner, False) for inner in urls[:MAX_SITEMAPS])
        return found

    async def _get(self, run: _Run, url: str, headers: dict[str, str], *, counted: bool = True) -> Fetched | None:
        robots = await self._robots(run, url)
        await self._pace(httpx.URL(url).raw_host.decode("ascii"), max(MIN_DELAY, robots.delay or 0.0))
        if counted:
            run.counts["requests"] += 1
        try:
            return await self._fetcher.get(url, run.target.domain, headers=headers)
        except FetchBlocked as error:
            logger.info("crawl_blocked reason=%s", error.reason)
            run.counts["refused"] += counted
        except FetchFailed as error:
            logger.info("crawl_fetch_failed reason=%s", error.reason)
            run.counts["errors"] += counted
        return None

    # --- rows -----------------------------------------------------------------------------------

    async def _load(self, ctx: StageContext) -> tuple[_Target, dict[str, _Known]]:
        async with tenant_session(self._db, ctx.institution_id) as s:
            row = (
                await s.execute(
                    select(CrawlTarget, Domain.hostname, Domain.verified_at)
                    .join(
                        Domain, (Domain.id == CrawlTarget.domain_id) & (Domain.institution_id == CrawlTarget.institution_id)
                    )
                    .where(CrawlTarget.last_job_id == ctx.job_id, CrawlTarget.institution_id == ctx.institution_id)
                )
            ).one_or_none()
            if row is None:
                raise JobFailure("internal")  # removed while the job waited
            if row.verified_at is None:
                raise JobFailure("domain_unverified")
            t = row.CrawlTarget
            settings = await s.scalar(select(Bot.settings).where(Bot.id == t.bot_id, Bot.institution_id == ctx.institution_id))
            elsewhere = frozenset(
                await s.scalars(
                    select(CrawlPage.url)
                    .join(CrawlTarget, CrawlTarget.id == CrawlPage.target_id)
                    .where(
                        CrawlPage.institution_id == ctx.institution_id,
                        CrawlPage.content_hash.is_not(None),
                        CrawlPage.document_id.is_not(None),
                        CrawlTarget.bot_id == t.bot_id,
                        CrawlTarget.id != t.id,
                    )
                )
            )
            pages = (
                await s.execute(
                    select(CrawlPage).where(CrawlPage.target_id == t.id, CrawlPage.institution_id == ctx.institution_id)
                )
            ).scalars()
            lost = await self._lost(s, ctx.institution_id, t.source_id)
            known = {
                p.url: _Known(p.etag, p.last_modified, p.content_hash, p.consecutive_failures, p.document_id)
                if p.document_id not in lost or p.content_hash is None
                else _Known(content_hash="", failures=p.consecutive_failures, document_id=p.document_id)
                for p in pages
            }
            target = _Target(
                id=t.id,
                institution_id=ctx.institution_id,
                bot_id=t.bot_id,
                source_id=t.source_id,
                domain=row.hostname,
                is_announcement=t.is_announcement,
                start_urls=tuple(t.start_urls),
                scope=Scope.build(row.hostname, t.start_urls, t.include_patterns, t.exclude_patterns),
                limit=max(0, min(t.max_pages, MAX_TARGET_PAGES - len(elsewhere))),  # the bot's limit too (ING-084)
                elsewhere=elsewhere,
                lifetime=timedelta(days=BotSettings.from_json(settings or {}).announcement_ttl_days),
            )
        return target, known

    @staticmethod
    async def _lost(s: AsyncSession, institution_id: uuid.UUID, source_id: uuid.UUID) -> frozenset[uuid.UUID]:
        """Documents whose last version failed for a passing reason: read again in full, as an
        unchanged page would otherwise stay lost. Once only: when the version before it failed
        too, the failure is taken as lasting, and a file that cannot be read is not retried."""
        place = (
            func.row_number()
            .over(partition_by=DocumentVersion.document_id, order_by=DocumentVersion.version_no.desc())
            .label("place")
        )
        recent = (
            select(DocumentVersion.document_id, DocumentVersion.id, DocumentVersion.status, place)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(Document.source_id == source_id, DocumentVersion.institution_id == institution_id)
            .subquery()
        )
        before = (
            select(recent.c.document_id)
            .where(recent.c.place == 2, recent.c.status == "failed")
        )
        query = (
            select(recent.c.document_id)
            .join(Job, Job.document_version_id == recent.c.id)
            .where(
                recent.c.place == 1,
                recent.c.status == "failed",
                recent.c.document_id.notin_(before),
                Job.institution_id == institution_id,
                Job.state == "failed",
                Job.error_code.in_(("internal", "embedding_quota")),
            )
        )
        return frozenset(await s.scalars(query))

    @staticmethod
    async def _alive(s: AsyncSession, target: _Target) -> None:
        """The institution, the target and its domain's proof as they are now."""
        status = await s.scalar(
            select(Institution.status).where(Institution.id == target.institution_id).with_for_update(key_share=True)
        )
        verified = await s.scalar(
            select(Domain.verified_at)
            .join(CrawlTarget, CrawlTarget.domain_id == Domain.id)
            .where(CrawlTarget.id == target.id, CrawlTarget.institution_id == target.institution_id)
        )
        source = await s.scalar(
            select(Source.id).where(Source.id == target.source_id, Source.institution_id == target.institution_id)
        )
        if status != "active" or verified is None or source is None:
            raise JobFailure("domain_unverified")

    async def _seen(self, run: _Run, url: str, **values: Any) -> None:
        async with tenant_session(self._db, run.target.institution_id) as s:
            await self._save_seen(s, run.target, url, values)

    async def _save_seen(self, s: AsyncSession, target: _Target, url: str, values: dict[str, Any]) -> None:
        values = {**values, "last_crawled_at": self._clock()}
        statement = upsert(CrawlPage).values(
            id=uuid7(), institution_id=target.institution_id, target_id=target.id, url=url, **values
        )
        await s.execute(statement.on_conflict_do_update(index_elements=["target_id", "url"], set_=values))

    async def _finish(self, ctx: StageContext, run: _Run) -> None:
        summary = {**run.counts, "kept": run.live(), "changes": run.changes, "stopped": run.stopped}
        async with tenant_session(self._db, ctx.institution_id) as s:
            # A run another worker replaced does not describe the target.
            attempt = await s.scalar(
                select(Job.attempts).where(Job.id == ctx.job_id, Job.institution_id == ctx.institution_id)
            )
            if attempt != ctx.attempt:
                return
            await s.execute(
                update(CrawlTarget)
                .where(
                    CrawlTarget.id == run.target.id,
                    CrawlTarget.institution_id == ctx.institution_id,
                    CrawlTarget.last_job_id == ctx.job_id,
                )
                .values(last_run_at=self._clock(), last_summary=summary)
            )
        logger.info(
            "crawl_done requests=%d added=%d changed=%d removed=%d errors=%d stopped=%s",
            run.counts["requests"],
            run.counts["added"],
            run.counts["changed"],
            run.counts["removed"],
            run.counts["errors"],
            run.stopped,
        )


def _path(url: str) -> str:
    return httpx.URL(url).raw_path.decode("ascii")


def _title(value: str) -> str | None:
    try:
        return clean_text(value[:MAX_TITLE], min_length=1, max_length=MAX_TITLE)
    except ProblemError:
        return None
