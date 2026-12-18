"""Sources added in the panel: uploaded files and notes (ING-010, ING-011, ING-054, SEC-070-072).

An upload is read only after the route's role check (owners and editors) and
the service's own checks (the bot exists, quota left, rate limit), so a
caller without the right never makes the server read a body byte. The body
then streams to the object store under a random key (the name the user gave
is display metadata, SEC-070) while `Sniffer` and the personal-data scanner
look at it; the per-file cap and the institution's remaining quota stop the
stream as soon as they are crossed. Whatever is refused after the bytes were
stored (wrong type, archive limits, quota or a duplicate seen under the lock)
is deleted again.

The database part runs under the institution row lock, like bot writes: the
role is read again, the quota is checked against what is committed, and the
source, document, version and ingest job are written in one transaction. The
job is enqueued after the commit; if that fails the recovery loop picks the
job up (decision record 2026-12-10-is-durumu-ve-kuyruk).

Notes (tier 1) are a small Markdown subset: no raw HTML, no images, links only
to http(s), mailto and tel. They are stored like files and run the same
pipeline. Originals are downloaded as attachments only (SEC-072).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import unicodedata
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import Bot, Document, DocumentVersion, Membership, Source
from app.providers.object_store import ObjectNotFound, ObjectStore, ObjectTooLarge, new_key
from app.services.content.bots import EDITOR_UP, BotService, clean_text
from app.services.content.jobs import JobQueue, create_job
from app.services.content.personal_data import PersonalDataScanner, scan
from app.services.content.sniff import FAMILY, Sniffer, SniffRejected, check_extension, extension_of
from app.services.identity.members import TenantPrincipal
from app.services.limits import SlidingWindowLimiter

logger = logging.getLogger(__name__)

# Runs inside the note's own transaction: (session, document id, document public id).
NoteHook = Callable[[AsyncSession, uuid.UUID, str], Awaitable[None]]

FILE_TIER, NOTE_TIER = 2, 1
MAX_FILENAME = 255
MAX_TITLE = 300
NOTE_MAX_CHARS = 20_000
RATE_WINDOW = timedelta(minutes=1)
SNIFF_STATUS = {"unsupported_type": 415, "archive_bomb": 422, "empty_document": 422}
MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
TEXT_MEDIA_TYPE = "text/plain; charset=utf-8"  # HTML is never served as text/html (SEC-072)
DOWNLOAD_EXTENSIONS = {"pdf": ".pdf", "docx": ".docx", "txt": ".txt", "md": ".md", "html": ".html", "note": ".md"}
# Names that already end in one of these keep it (`kurallar.markdown`, `sayfa.htm`).
KEPT_EXTENSIONS = {"md": (".md", ".markdown"), "html": (".html", ".htm"), "note": (".md", ".markdown")}
DOWNLOAD_CSP = "default-src 'none'; sandbox; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"

# Raw HTML (tags, comments, declarations, processing instructions, autolinks) and images.
_NOTE_HTML = re.compile(r"<[A-Za-z!?/]")
_NOTE_IMAGE = re.compile(r"!\[")
_INLINE_LINK = re.compile(r"\]\(\s*<?([^)\s>]*)")
# Any `]:` is treated as a link reference definition, wherever it stands: CommonMark accepts them
# inside block quotes and list items, with escaped or multi-line labels, and the target may
# start on the next line. Prose rarely holds `]:`; a refused note can be reworded.
_REFERENCE_LINK = re.compile(r"\]:[ \t]*(?:\r?\n[ \t]*)?<?([^\s>]*)")
_LINK_SCHEMES = ("http://", "https://", "mailto:", "tel:")
_FALLBACK_NAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class UploadLimits:
    max_file_bytes: int
    quota_bytes: int
    timeout_seconds: int
    rate_per_minute: int


@dataclass(frozen=True)
class SourceCreated:
    source_public_id: str
    kind: str
    tier: int
    title: str
    status: str
    document_public_id: str
    content_type: str
    filename: str | None
    byte_size: int
    pinned: bool
    job_public_id: str
    personal_data: list[str]
    created_at: datetime


@dataclass(frozen=True)
class VersionCreated:
    document_public_id: str
    version_no: int
    content_type: str
    filename: str
    byte_size: int
    job_public_id: str
    personal_data: list[str]
    created_at: datetime


@dataclass(frozen=True)
class _Upload:
    filename: str
    key: str
    size: int
    sha256: str
    content_type: str
    personal: list[str]


@dataclass(frozen=True)
class OriginalFile:
    """An original, ready to send as an attachment; `chunks` streams it from the store."""

    filename: str
    ascii_filename: str
    media_type: str
    byte_size: int
    chunks: AsyncIterator[bytes]

    def headers(self) -> dict[str, str]:
        disposition = f"attachment; filename=\"{self.ascii_filename}\"; filename*=UTF-8''{quote(self.filename, safe='')}"
        return {
            "Content-Disposition": disposition,
            "Content-Length": str(self.byte_size),
            "Content-Security-Policy": DOWNLOAD_CSP,
            "Cross-Origin-Resource-Policy": "same-origin",
            "X-Content-Type-Options": "nosniff",
        }


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def clean_filename(raw: str) -> str:
    """The display name: last path segment only, NFC, no control or invisible characters."""
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = clean_text(base, min_length=1, max_length=MAX_FILENAME)
    if name in (".", ".."):
        raise _invalid()
    return name


def title_from(filename: str) -> str:
    extension = extension_of(filename)
    stem = filename[: -len(extension)] if extension else filename
    return (stem.strip() or filename)[:MAX_TITLE]


def check_note_markdown(body: str) -> None:
    """The note subset: no raw HTML, no images, links only to http(s), mailto or tel."""
    if _NOTE_HTML.search(body) or _NOTE_IMAGE.search(body):
        raise _invalid()
    for pattern in (_INLINE_LINK, _REFERENCE_LINK):
        for match in pattern.finditer(body):
            target = match.group(1).lower()
            if not target.startswith(_LINK_SCHEMES):
                raise _invalid()


def download_names(filename: str | None, title: str, content_type: str) -> tuple[str, str]:
    """(UTF-8 name, ASCII fallback) for Content-Disposition; both end in the type's extension."""
    name = filename or title
    current = extension_of(name)
    if current in KEPT_EXTENSIONS.get(content_type, ()):
        extension = current
    else:
        extension = DOWNLOAD_EXTENSIONS[content_type]
        if current != extension:
            name = f"{name}{extension}"
    stem = name[: -len(extension)]
    ascii_stem = _FALLBACK_NAME.sub("_", unicodedata.normalize("NFKD", stem.replace("ı", "i")).encode("ascii", "ignore").decode())
    ascii_stem = ascii_stem.strip("._-")[:100] or "document"
    return name, ascii_stem + extension


class SourceService:
    def __init__(
        self,
        db: Database,
        store: ObjectStore | None,
        queue: JobQueue | None,
        limiter: SlidingWindowLimiter,
        limits: UploadLimits,
        clock: Clock,
    ) -> None:
        self._db = db
        self._store = store
        self._queue = queue
        self._limiter = limiter
        self._limits = limits
        self._clock = clock

    # --- files ------------------------------------------------------------------------------

    async def upload_file(
        self,
        ctx: TenantPrincipal,
        bot_public_id: str,
        *,
        filename: str,
        body: AsyncIterable[bytes],
        declared_length: int | None,
        ip_hash: str | None,
    ) -> SourceCreated:
        store = self._require_store()
        upload = await self._store_upload(ctx, bot_public_id, filename, body, declared_length)
        created, job_id = await self._record_or_discard(
            store,
            ctx,
            bot_public_id,
            kind="file",
            tier=FILE_TIER,
            title=title_from(upload.filename),
            filename=upload.filename,
            content_type=upload.content_type,
            pinned=False,
            key=upload.key,
            size=upload.size,
            sha256=upload.sha256,
            personal=upload.personal,
            ip_hash=ip_hash,
        )
        await self._enqueue(ctx.institution_id, job_id)
        return created

    async def upload_version(
        self,
        ctx: TenantPrincipal,
        bot_public_id: str,
        document_public_id: str,
        *,
        filename: str,
        body: AsyncIterable[bytes],
        declared_length: int | None,
        ip_hash: str | None,
    ) -> VersionCreated:
        """A new version of an uploaded file (same type). It becomes the document's current
        version when its ingest job indexes it; until then search keeps the old one."""
        store = self._require_store()
        if not is_public_id(document_public_id, "doc"):
            raise _not_found()
        upload = await self._store_upload(ctx, bot_public_id, filename, body, declared_length)
        write = asyncio.ensure_future(self._record_version(ctx, bot_public_id, document_public_id, upload, ip_hash))
        created, job_id = await self._guarded(store, ctx, upload.key, write)
        await self._enqueue(ctx.institution_id, job_id)
        return created

    async def _store_upload(
        self,
        ctx: TenantPrincipal,
        bot_public_id: str,
        filename: str,
        body: AsyncIterable[bytes],
        declared_length: int | None,
    ) -> _Upload:
        """Stream the body to the store after the role, bot, quota and rate checks; sniff its type
        and scan text formats for personal data on the way."""
        store = self._require_store()
        display = clean_filename(filename)
        if declared_length is not None and declared_length > self._limits.max_file_bytes:
            raise ProblemError(413, "payload_too_large")
        await self._throttle(ctx)
        cap, by_quota = await self._capacity(ctx, bot_public_id)
        sniffer, scanner = Sniffer(), PersonalDataScanner()

        async def inspected() -> AsyncIterator[bytes]:
            async for chunk in body:
                text = sniffer.feed(chunk)
                if text:
                    await asyncio.to_thread(scanner.feed, text)  # pure Python per chunk: off the loop
                yield chunk

        key = new_key(ctx.institution_id)
        try:
            async with asyncio.timeout(self._limits.timeout_seconds):
                stored = await store.put(key, ctx.institution_id, inspected(), max_bytes=cap)
        except ObjectTooLarge:
            if by_quota:
                raise ProblemError(409, "storage_quota_exceeded") from None
            raise ProblemError(413, "payload_too_large") from None
        except BaseException as error:
            # The deadline (or a cancellation) may land after the object was already in place.
            await self._discard(store, key, ctx.institution_id)
            if isinstance(error, TimeoutError):
                raise ProblemError(408, "request_timeout") from None
            raise
        try:
            content_type = sniffer.finish(display)
            check_extension(display, content_type)
        except SniffRejected as rejected:
            logger.info("upload_rejected code=%s bytes=%d", rejected.code, stored.size)
            await self._discard(store, key, ctx.institution_id)
            raise ProblemError(SNIFF_STATUS[rejected.code], rejected.code) from None
        personal = scanner.found if FAMILY[content_type] == "text" else []
        return _Upload(display, key, stored.size, stored.sha256, content_type, personal)

    # --- notes ------------------------------------------------------------------------------

    async def create_note(
        self,
        ctx: TenantPrincipal,
        bot_public_id: str,
        *,
        title: str,
        body_markdown: str,
        pinned: bool,
        ip_hash: str | None,
        within: NoteHook | None = None,
    ) -> SourceCreated:
        """`within` runs in the transaction that writes the note, with its document id: what it
        writes commits with the note, and what it raises leaves no note behind."""
        store = self._require_store()
        clean_title = clean_text(title, min_length=1, max_length=MAX_TITLE)
        body = clean_text(body_markdown, min_length=1, max_length=NOTE_MAX_CHARS, multiline=True)
        check_note_markdown(body)
        data = body.encode("utf-8")
        await self._throttle(ctx)
        cap, _ = await self._capacity(ctx, bot_public_id)
        if len(data) > cap:
            raise ProblemError(409, "storage_quota_exceeded")
        key = new_key(ctx.institution_id)

        async def one() -> AsyncIterator[bytes]:
            yield data

        try:
            stored = await store.put(key, ctx.institution_id, one(), max_bytes=len(data))
        except BaseException:
            await self._discard(store, key, ctx.institution_id)
            raise
        created, job_id = await self._record_or_discard(
            store,
            ctx,
            bot_public_id,
            kind="note",
            tier=NOTE_TIER,
            title=clean_title,
            filename=None,
            content_type="note",
            pinned=pinned,
            key=key,
            size=stored.size,
            sha256=stored.sha256,
            personal=scan(body),
            within=within,
            ip_hash=ip_hash,
        )
        await self._enqueue(ctx.institution_id, job_id)
        return created

    # --- originals --------------------------------------------------------------------------

    async def original(self, ctx: TenantPrincipal, bot_public_id: str, document_public_id: str) -> OriginalFile:
        store = self._require_store()
        if not is_public_id(bot_public_id, "bot") or not is_public_id(document_public_id, "doc"):
            raise _not_found()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            row = (
                await s.execute(
                    select(
                        Document.title,
                        Document.original_filename,
                        Document.content_type,
                        DocumentVersion.storage_key,
                        DocumentVersion.byte_size,
                    )
                    .join(Bot, (Bot.id == Document.bot_id) & (Bot.institution_id == Document.institution_id))
                    .join(
                        DocumentVersion,
                        (DocumentVersion.id == Document.current_version_id)
                        & (DocumentVersion.document_id == Document.id)
                        & (DocumentVersion.institution_id == Document.institution_id),
                    )
                    .where(
                        Document.institution_id == ctx.institution_id,
                        Document.public_id == document_public_id,
                        Bot.public_id == bot_public_id,
                    )
                )
            ).first()
        if row is None or row.storage_key is None or row.content_type not in DOWNLOAD_EXTENSIONS:
            raise _not_found()
        try:
            chunks = await store.get(row.storage_key, ctx.institution_id)
        except ObjectNotFound:
            logger.warning("original_missing content_type=%s", row.content_type)
            raise _not_found() from None
        name, ascii_name = download_names(row.original_filename, row.title, row.content_type)
        return OriginalFile(
            name, ascii_name, MEDIA_TYPES.get(row.content_type, TEXT_MEDIA_TYPE), row.byte_size, chunks
        )

    # --- helpers ----------------------------------------------------------------------------

    def _require_store(self) -> ObjectStore:
        if self._store is None:
            raise ProblemError(503, "service_degraded")
        return self._store

    async def _throttle(self, ctx: TenantPrincipal) -> None:
        decision = await self._limiter.hit(
            f"upload:user:{ctx.user_public_id}", limit=self._limits.rate_per_minute, window=RATE_WINDOW
        )
        if not decision.allowed:
            raise ProblemError(429, "rate_limited", decision.headers())

    async def _capacity(self, ctx: TenantPrincipal, bot_public_id: str) -> tuple[int, bool]:
        """Before any body byte: the role, the bot, and how much may be stored. Returns the cap
        and whether the quota (rather than the per-file limit) sets it."""
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await _check_role(s, ctx)
            await _bot_id(s, ctx.institution_id, bot_public_id)
            used = await _used_bytes(s, ctx.institution_id)
        remaining = self._limits.quota_bytes - used
        if remaining <= 0:
            raise ProblemError(409, "storage_quota_exceeded")
        if remaining < self._limits.max_file_bytes:
            return remaining, True
        return self._limits.max_file_bytes, False

    async def _record_or_discard(
        self, store: ObjectStore, ctx: TenantPrincipal, bot_public_id: str, **values: Any
    ) -> tuple[SourceCreated, uuid.UUID]:
        """Write the rows; delete the stored bytes only when the write certainly did not commit.

        The write runs as its own task: a cancelled request (client gone) waits for it rather
        than cutting a commit in half, so rows never point at deleted bytes. If even that wait
        is cut short, the bytes stay (an orphan the sweep removes, #45) rather than risk it."""
        write = asyncio.ensure_future(self._record(ctx, bot_public_id, **values))
        return await self._guarded(store, ctx, values["key"], write)

    async def _guarded(self, store: ObjectStore, ctx: TenantPrincipal, key: str, write: asyncio.Future) -> Any:
        """Await the row write; delete the stored bytes only when it certainly did not commit."""
        try:
            return await asyncio.shield(write)
        except asyncio.CancelledError:
            with contextlib.suppress(BaseException):
                await asyncio.wait({write})
            if write.done() and not write.cancelled() and write.exception() is not None:
                await self._discard(store, key, ctx.institution_id)
            raise
        except BaseException:
            await self._discard(store, key, ctx.institution_id)
            raise

    async def _record(
        self,
        ctx: TenantPrincipal,
        bot_public_id: str,
        *,
        kind: str,
        tier: int,
        title: str,
        filename: str | None,
        content_type: str,
        pinned: bool,
        key: str,
        size: int,
        sha256: str,
        personal: list[str],
        ip_hash: str | None,
        within: NoteHook | None = None,
    ) -> tuple[SourceCreated, uuid.UUID]:
        now = self._clock()
        source_id, document_id, version_id = uuid7(), uuid7(), uuid7()
        source_public, document_public = public_id("src"), public_id("doc")
        quality: dict[str, Any] = {"personal_data": personal} if personal else {}
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            if await _used_bytes(s, ctx.institution_id) + size > self._limits.quota_bytes:
                raise ProblemError(409, "storage_quota_exceeded")
            if kind == "file" and await _duplicate(s, bot_id, sha256):
                raise ProblemError(409, "duplicate_document")
            s.add(
                Source(
                    id=source_id,
                    public_id=source_public,
                    institution_id=ctx.institution_id,
                    bot_id=bot_id,
                    kind=kind,
                    tier=tier,
                    title=title,
                    status="pending",
                    created_by=ctx.user_id,
                    created_at=now,
                    updated_at=now,
                )
            )
            await s.flush()
            s.add(
                Document(
                    id=document_id,
                    public_id=document_public,
                    institution_id=ctx.institution_id,
                    source_id=source_id,
                    bot_id=bot_id,
                    title=title,
                    original_filename=filename,
                    content_type=content_type,
                    pinned=pinned,
                    created_at=now,
                    updated_at=now,
                )
            )
            await s.flush()
            s.add(
                DocumentVersion(
                    id=version_id,
                    institution_id=ctx.institution_id,
                    document_id=document_id,
                    bot_id=bot_id,
                    version_no=1,
                    storage_key=key,
                    original_filename=filename,
                    sha256=sha256,
                    byte_size=size,
                    status="pending",
                    quality=quality,
                    created_at=now,
                )
            )
            await s.flush()
            await s.execute(update(Document).where(Document.id == document_id).values(current_version_id=version_id))
            job_id, job_public = await create_job(
                s,
                institution_id=ctx.institution_id,
                bot_id=bot_id,
                kind="ingest",
                document_version_id=version_id,
                created_by=ctx.user_id,
                now=now,
            )
            metadata: dict[str, Any] = {"kind": kind, "content_type": content_type, "byte_size": size}
            if personal:
                metadata["personal_data"] = True
            await BotService._audit(s, ctx, f"source.{kind}_added", source_public, metadata, ip_hash)
            if within is not None:
                await within(s, document_id, document_public)
        created = SourceCreated(
            source_public, kind, tier, title, "pending", document_public, content_type, filename, size, pinned,
            job_public, personal, now,
        )
        return created, job_id

    async def _record_version(
        self, ctx: TenantPrincipal, bot_public_id: str, document_public_id: str, upload: _Upload, ip_hash: str | None
    ) -> tuple[VersionCreated, uuid.UUID]:
        now = self._clock()
        version_id = uuid7()
        quality: dict[str, Any] = {"personal_data": upload.personal} if upload.personal else {}
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            document = (
                await s.execute(
                    select(Document.id, Document.content_type, Source.kind)
                    .join(Source, Source.id == Document.source_id)
                    .where(
                        Document.institution_id == ctx.institution_id,
                        Document.bot_id == bot_id,
                        Document.public_id == document_public_id,
                    )
                    .with_for_update(of=Document)
                )
            ).one_or_none()
            if document is None:
                raise _not_found()
            if document.kind != "file" or document.content_type != upload.content_type:
                raise ProblemError(409, "version_type_mismatch")
            if await _used_bytes(s, ctx.institution_id) + upload.size > self._limits.quota_bytes:
                raise ProblemError(409, "storage_quota_exceeded")
            if await _duplicate(s, bot_id, upload.sha256):
                raise ProblemError(409, "duplicate_document")
            latest = (
                await s.execute(
                    select(func.max(DocumentVersion.version_no)).where(
                        DocumentVersion.document_id == document.id, DocumentVersion.institution_id == ctx.institution_id
                    )
                )
            ).scalar_one()
            version_no = (latest or 0) + 1
            s.add(
                DocumentVersion(
                    id=version_id,
                    institution_id=ctx.institution_id,
                    document_id=document.id,
                    bot_id=bot_id,
                    version_no=version_no,
                    storage_key=upload.key,
                    original_filename=upload.filename,
                    sha256=upload.sha256,
                    byte_size=upload.size,
                    status="pending",
                    quality=quality,
                    created_at=now,
                )
            )
            await s.flush()
            job_id, job_public = await create_job(
                s,
                institution_id=ctx.institution_id,
                bot_id=bot_id,
                kind="ingest",
                document_version_id=version_id,
                created_by=ctx.user_id,
                now=now,
            )
            metadata: dict[str, Any] = {"version": version_no, "byte_size": upload.size}
            if upload.personal:
                metadata["personal_data"] = True
            await BotService._audit(s, ctx, "document.version_added", document_public_id, metadata, ip_hash)
        created = VersionCreated(
            document_public_id, version_no, upload.content_type, upload.filename, upload.size, job_public,
            upload.personal, now,
        )
        return created, job_id

    async def _enqueue(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> None:
        if self._queue is None:
            return
        try:
            await self._queue.enqueue(institution_id, job_id)
        except Exception as error:  # noqa: BLE001 - the recovery loop enqueues it later
            logger.warning("job_enqueue_failed error=%s", type(error).__name__)

    @staticmethod
    async def _discard(store: ObjectStore, key: str, institution_id: uuid.UUID) -> None:
        try:
            await asyncio.shield(store.delete(key, institution_id))
        except BaseException as error:  # noqa: BLE001 - best effort; the original error matters
            logger.warning("upload_discard_failed error=%s", type(error).__name__)


async def _check_role(s: AsyncSession, ctx: TenantPrincipal) -> None:
    role = (
        await s.execute(
            select(Membership.role).where(
                Membership.institution_id == ctx.institution_id, Membership.user_id == ctx.user_id
            )
        )
    ).scalar_one_or_none()
    if role is None:
        raise _not_found()
    if role not in EDITOR_UP:
        raise ProblemError(403, "forbidden")


async def _bot_id(s: AsyncSession, institution_id: uuid.UUID, bot_public_id: str) -> uuid.UUID:
    if not is_public_id(bot_public_id, "bot"):
        raise _not_found()
    found = (
        await s.execute(select(Bot.id).where(Bot.institution_id == institution_id, Bot.public_id == bot_public_id))
    ).scalar_one_or_none()
    if found is None:
        raise _not_found()
    return found


async def _used_bytes(s: AsyncSession, institution_id: uuid.UUID) -> int:
    total = (
        await s.execute(
            select(func.coalesce(func.sum(DocumentVersion.byte_size), 0)).where(
                DocumentVersion.institution_id == institution_id
            )
        )
    ).scalar_one()
    return int(total)


async def _duplicate(s: AsyncSession, bot_id: uuid.UUID, sha256: str) -> bool:
    """The same bytes already a file of this bot (still pending or ready; a failed one may be retried)."""
    found = (
        await s.execute(
            select(DocumentVersion.id)
            .join(Document, Document.id == DocumentVersion.document_id)
            .join(Source, Source.id == Document.source_id)
            .where(
                DocumentVersion.bot_id == bot_id,
                DocumentVersion.sha256 == sha256,
                DocumentVersion.status != "failed",
                Source.kind == "file",
            )
            .limit(1)
        )
    ).first()
    return found is not None
