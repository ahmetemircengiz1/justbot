"""Content an institution's own systems push with a secret key (ING-100, ING-101, API-005).

The same upload line as the panel's: the byte limits and the quota while streaming, the type from
the bytes, the note subset, the personal-data scan, the ingest job. What differs is who asks (a
key, checked again under the institution lock) and that a source carries the institution's own id:
pushing an `external_id` again makes a new version of its document, and pushing what is already
the latest version changes nothing.

A source made by a push waits for an editor's approval in the panel before anything of it can be
found (`SourceApprovals`); its later versions go live on their own.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import ApiKey, Bot, Chunk, Document, DocumentVersion, Institution, Job, Source
from app.providers.object_store import new_key
from app.services.api_keys.service import KeyPrincipal
from app.services.audit.chain import record as audit_record
from app.services.content.bots import EDITOR_UP, BotService, BotSettings, clean_text
from app.services.content.ingest import needs_approval
from app.services.content.jobs import create_job
from app.services.content.personal_data import scan
from app.services.content.sources import (
    FILE_TIER,
    MAX_TITLE,
    NOTE_MAX_CHARS,
    NOTE_TIER,
    RATE_WINDOW,
    SourceService,
    _bot_id,
    _used_bytes,
    check_note_markdown,
    title_from,
)
from app.services.content.storage import remove_objects
from app.services.content.vocabulary import content_changed, lock_bot
from app.services.identity.members import TenantPrincipal
from app.services.rag.answerability import safe_url

PAGE_TIER = 3
PAGE_MAX_CHARS = 500_000
MAX_URL = 2000
# No slash, and no leading dot: the id is one path segment that no client or proxy rewrites.
EXTERNAL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:~-]{0,199}")
OLDEST_DATE = datetime(1990, 1, 1, tzinfo=UTC)
FUTURE_SLACK = timedelta(days=366)

Kind = Literal["file", "note", "push"]


@dataclass(frozen=True)
class Pushed:
    source_public_id: str
    external_id: str
    kind: str
    title: str
    document_public_id: str
    content_type: str
    version_no: int
    byte_size: int
    awaiting_approval: bool
    outcome: Literal["created", "updated", "unchanged"]
    job_public_id: str | None
    personal_data: list[str]


@dataclass(frozen=True)
class _Item:
    external_id: str
    kind: Kind
    tier: int
    title: str
    content_type: str
    filename: str | None
    pinned: bool
    url: str | None
    published_at: datetime | None
    key: str
    size: int
    sha256: str
    personal: list[str]


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def check_external_id(value: str) -> str:
    if EXTERNAL_ID.fullmatch(value) is None:
        raise _invalid()
    return value


def check_published_at(value: datetime | None, now: datetime) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise _invalid()
    try:
        moment = value.astimezone(UTC)
    except (OverflowError, ValueError):
        raise _invalid() from None
    if not OLDEST_DATE <= moment <= now + FUTURE_SLACK:
        raise _invalid()
    return moment


def page_bytes(text: str) -> bytes:
    """A pushed page as it is stored: at most `PAGE_MAX_CHARS`, valid UTF-8, not blank, no NUL."""
    if not text.strip() or len(text) > PAGE_MAX_CHARS or "\x00" in text:
        raise _invalid()
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate from a JSON escape
        raise _invalid() from None


class PushService(SourceService):
    """`SourceService`'s storing half, with a key in place of a member."""

    async def push_note(
        self,
        principal: KeyPrincipal,
        bot: str,
        *,
        external_id: str,
        title: str,
        body_markdown: str,
        pinned: bool,
        ip_hash: str | None,
    ) -> Pushed:
        check_external_id(external_id)
        clean_title = clean_text(title, min_length=1, max_length=MAX_TITLE)
        body = clean_text(body_markdown, min_length=1, max_length=NOTE_MAX_CHARS, multiline=True)
        check_note_markdown(body)
        key, size, sha256 = await self._store_bytes(principal, bot, body.encode("utf-8"))
        item = _Item(
            external_id, "note", NOTE_TIER, clean_title, "note", None, pinned, None, None, key, size, sha256, scan(body)
        )
        return await self._push(principal, bot, item, ip_hash)

    async def push_page(
        self,
        principal: KeyPrincipal,
        bot: str,
        *,
        external_id: str,
        title: str,
        url: str,
        content: str,
        content_type: Literal["html", "txt"],
        published_at: datetime | None,
        pinned: bool,
        ip_hash: str | None,
    ) -> Pushed:
        check_external_id(external_id)
        clean_title = clean_text(title, min_length=1, max_length=MAX_TITLE)
        # Shown as the citation's link, so it passes the rule the answer applies to it.
        link = safe_url(url) if len(url) <= MAX_URL else None
        if link is None:
            raise _invalid()
        date = check_published_at(published_at, self._clock())
        data = page_bytes(content)
        personal = await asyncio.to_thread(scan, content)
        key, size, sha256 = await self._store_bytes(principal, bot, data)
        item = _Item(
            external_id, "push", PAGE_TIER, clean_title, content_type, None, pinned, link, date, key, size, sha256, personal
        )
        return await self._push(principal, bot, item, ip_hash)

    async def push_file(
        self,
        principal: KeyPrincipal,
        bot: str,
        *,
        external_id: str,
        filename: str,
        title: str | None,
        body: AsyncIterable[bytes],
        declared_length: int | None,
        ip_hash: str | None,
    ) -> Pushed:
        check_external_id(external_id)
        clean_title = None if title is None else clean_text(title, min_length=1, max_length=MAX_TITLE)
        upload = await self._store_upload(principal, bot, filename, body, declared_length)  # type: ignore[arg-type]
        item = _Item(
            external_id,
            "file",
            FILE_TIER,
            clean_title or title_from(upload.filename),
            upload.content_type,
            upload.filename,
            False,
            None,
            None,
            upload.key,
            upload.size,
            upload.sha256,
            upload.personal,
        )
        return await self._push(principal, bot, item, ip_hash)

    async def remove(
        self, principal: KeyPrincipal, bot: str, external_id: str, *, notes_only: bool, ip_hash: str | None
    ) -> None:
        check_external_id(external_id)
        institution_id = principal.institution_id
        async with tenant_session(self._db, institution_id) as s:
            bot_id = await _locked_bot(s, principal, bot, self._clock())
            await lock_bot(s, institution_id, bot_id)  # the bot row first (see vocabulary.py)
            source = await _source(s, institution_id, bot_id, external_id)
            if source is None or (notes_only and source.kind != "note"):
                raise _not_found()
            keys = list(
                await s.scalars(
                    select(DocumentVersion.storage_key)
                    .join(Document, Document.id == DocumentVersion.document_id)
                    .where(
                        Document.source_id == source.id,
                        DocumentVersion.institution_id == institution_id,
                        DocumentVersion.storage_key.is_not(None),
                    )
                )
            )
            await s.execute(delete(Source).where(Source.id == source.id, Source.institution_id == institution_id))
            await content_changed(s, institution_id, bot_id)
            metadata = {"kind": source.kind, "versions": len(keys)}
            await _audit(s, principal, "source.removed", source.public_id, metadata, ip_hash)
        await remove_objects(self._store, institution_id, keys)

    # --- storing ----------------------------------------------------------------------------

    async def _throttle(self, ctx: Any) -> None:
        decision = await self._limiter.hit(
            f"upload:key:{ctx.key_public_id}", limit=self._limits.rate_per_minute, window=RATE_WINDOW
        )
        if not decision.allowed:
            raise ProblemError(429, "rate_limited", decision.headers())

    async def _capacity(self, ctx: Any, bot_public_id: str) -> tuple[int, bool]:
        async with tenant_session(self._db, ctx.institution_id) as s:
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            if not ctx.allows_bot(bot_id):
                raise _not_found()
            used = await _used_bytes(s, ctx.institution_id)
        remaining = self._limits.quota_bytes - used
        if remaining <= 0:
            raise ProblemError(409, "storage_quota_exceeded")
        if remaining < self._limits.max_file_bytes:
            return remaining, True
        return self._limits.max_file_bytes, False

    async def _store_bytes(self, principal: KeyPrincipal, bot: str, data: bytes) -> tuple[str, int, str]:
        store = self._require_store()
        await self._throttle(principal)
        cap, _ = await self._capacity(principal, bot)
        if len(data) > cap:
            raise ProblemError(409, "storage_quota_exceeded")
        key = new_key(principal.institution_id)

        async def one() -> AsyncIterator[bytes]:
            yield data

        try:
            stored = await store.put(key, principal.institution_id, one(), max_bytes=len(data))
        except BaseException:
            await self._discard(store, key, principal.institution_id)
            raise
        return key, stored.size, stored.sha256

    async def _push(self, principal: KeyPrincipal, bot: str, item: _Item, ip_hash: str | None) -> Pushed:
        store = self._require_store()
        write = asyncio.ensure_future(self._write(principal, bot, item, ip_hash))
        pushed, job_id = await self._guarded(store, principal, item.key, write)  # type: ignore[arg-type]
        if job_id is None:
            await self._discard(store, item.key, principal.institution_id)  # nothing new to keep
        else:
            await self._enqueue(principal.institution_id, job_id)
        return pushed

    # --- rows -------------------------------------------------------------------------------

    async def _write(
        self, principal: KeyPrincipal, bot: str, item: _Item, ip_hash: str | None
    ) -> tuple[Pushed, uuid.UUID | None]:
        institution_id, now = principal.institution_id, self._clock()
        async with tenant_session(self._db, institution_id) as s:
            bot_id = await _locked_bot(s, principal, bot, now)
            source = await _source(s, institution_id, bot_id, item.external_id)
            fields: dict[str, Any] = {
                "title": item.title,
                "external_url": item.url,
                "pinned": item.pinned,
                "published_at": item.published_at,
                "is_announcement": item.published_at is not None,
                "expires_at": await _expiry(s, institution_id, bot_id, item.published_at),
            }
            document, latest = None, None
            if source is not None:
                document, latest = await _document(s, institution_id, source.id)
                if source.kind != item.kind or document is None or document.content_type != item.content_type:
                    raise ProblemError(409, "version_type_mismatch")
                same = all(getattr(document, f) == fields[f] for f in ("title", "external_url", "pinned", "published_at"))
                if same and latest is not None and latest.sha256 == item.sha256 and latest.status != "failed":
                    job = await s.scalar(
                        select(Job.public_id)
                        .where(Job.document_version_id == latest.id, Job.institution_id == institution_id)
                        .order_by(Job.created_at.desc())
                        .limit(1)
                    )
                    unchanged = _pushed(
                        item, source.public_id, document.public_id, latest.version_no, source.approved_at, "unchanged", job
                    )
                    return unchanged, None
            if await _used_bytes(s, institution_id) + item.size > self._limits.quota_bytes:
                raise ProblemError(409, "storage_quota_exceeded")
            if item.kind == "file" and await _other_copy(s, bot_id, item.sha256, document.id if document else None):
                raise ProblemError(409, "duplicate_document")

            version_no = (latest.version_no if latest is not None else 0) + 1
            if source is None or document is None:
                source_id, source_public, approved_at = uuid7(), public_id("src"), None
                document_id, document_public = uuid7(), public_id("doc")
                s.add(
                    Source(
                        id=source_id,
                        public_id=source_public,
                        institution_id=institution_id,
                        bot_id=bot_id,
                        kind=item.kind,
                        tier=item.tier,
                        title=item.title,
                        status="pending",
                        external_id=item.external_id,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await s.flush()
                s.add(
                    Document(
                        id=document_id,
                        public_id=document_public,
                        institution_id=institution_id,
                        source_id=source_id,
                        bot_id=bot_id,
                        original_filename=item.filename,
                        content_type=item.content_type,
                        created_at=now,
                        updated_at=now,
                        **fields,
                    )
                )
                await s.flush()
            else:
                source_id, source_public, approved_at = source.id, source.public_id, source.approved_at
                document_id, document_public = document.id, document.public_id
                await s.execute(
                    update(Document)
                    .where(Document.id == document_id, Document.institution_id == institution_id)
                    .values(**fields, updated_at=now)
                )
                await s.execute(
                    update(Source)
                    .where(Source.id == source_id, Source.institution_id == institution_id)
                    .values(title=item.title, updated_at=now)
                )
            version_id = uuid7()
            s.add(
                DocumentVersion(
                    id=version_id,
                    institution_id=institution_id,
                    document_id=document_id,
                    bot_id=bot_id,
                    version_no=version_no,
                    storage_key=item.key,
                    original_filename=item.filename,
                    sha256=item.sha256,
                    byte_size=item.size,
                    status="pending",
                    quality={"personal_data": item.personal} if item.personal else {},
                    created_at=now,
                )
            )
            await s.flush()
            if source is None:
                await s.execute(
                    update(Document)
                    .where(Document.id == document_id, Document.institution_id == institution_id)
                    .values(current_version_id=version_id)
                )
            job_id, job_public = await create_job(
                s,
                institution_id=institution_id,
                bot_id=bot_id,
                kind="ingest",
                document_version_id=version_id,
                created_by=None,
                now=now,
            )
            metadata: dict[str, Any] = {"kind": item.kind, "version": version_no, "byte_size": item.size}
            if item.personal:
                metadata["personal_data"] = True
            await _audit(s, principal, "source.pushed", source_public, metadata, ip_hash)
        outcome: Literal["created", "updated"] = "created" if source is None else "updated"
        return _pushed(item, source_public, document_public, version_no, approved_at, outcome, job_public), job_id


class SourceApprovals:
    """An editor lets a source in that a machine brought (ING-093, ING-101)."""

    def __init__(self, db: Database, clock: Clock) -> None:
        self._db = db
        self._clock = clock

    async def approve(
        self, ctx: TenantPrincipal, bot_public_id: str, source_public_id: str, *, ip_hash: str | None
    ) -> None:
        """Its indexed chunks can be found at once, and its later versions when they are indexed.
        Approving again changes nothing."""
        if not is_public_id(source_public_id, "src"):
            raise _not_found()
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            await lock_bot(s, ctx.institution_id, bot_id)  # the bot row first (see vocabulary.py)
            mine = (
                Source.public_id == source_public_id,
                Source.bot_id == bot_id,
                Source.institution_id == ctx.institution_id,
            )
            source_id = await s.scalar(select(Source.id).where(*mine))
            if source_id is None:
                raise _not_found()
            # Documents, then the source: the order indexing takes them in.
            await s.execute(
                select(Document.id)
                .where(Document.source_id == source_id, Document.institution_id == ctx.institution_id)
                .order_by(Document.id)
                .with_for_update()
            )
            source = (
                await s.execute(
                    select(Source.kind, Source.external_id, Source.status, Source.approved_at)
                    .where(*mine)
                    .with_for_update()
                )
            ).one_or_none()
            if source is None:
                raise _not_found()
            waits = source.status == "pending" and source.approved_at is None
            if not waits or not needs_approval(source.kind, source.external_id):
                return
            await s.execute(update(Source).where(*mine).values(status="active", approved_at=now, updated_at=now))
            current = (
                select(Document.current_version_id)
                .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
                .where(
                    Document.source_id == source_id,
                    Document.institution_id == ctx.institution_id,
                    DocumentVersion.status == "ready",
                )
            )
            # The same rule as `ingest.searchable`.
            opened = list(
                await s.scalars(
                    update(Chunk)
                    .where(
                        Chunk.institution_id == ctx.institution_id,
                        Chunk.document_version_id.in_(current),
                        Chunk.review_status.in_(("none", "approved")),
                        Chunk.embedding_model.is_not(None),
                        or_(Chunk.pinned.is_(True), Chunk.expires_at.is_(None), Chunk.expires_at > now),
                    )
                    .values(is_active=True)
                    .returning(Chunk.id)
                    .execution_options(synchronize_session=False)
                )
            )
            await content_changed(s, ctx.institution_id, bot_id)
            metadata = {"kind": source.kind, "chunks": len(opened)}
            await BotService._audit(s, ctx, "source.approved", source_public_id, metadata, ip_hash)


def _pushed(
    item: _Item,
    source: str,
    document: str,
    version_no: int,
    approved_at: datetime | None,
    outcome: Literal["created", "updated", "unchanged"],
    job: str | None,
) -> Pushed:
    return Pushed(
        source_public_id=source,
        external_id=item.external_id,
        kind=item.kind,
        title=item.title,
        document_public_id=document,
        content_type=item.content_type,
        version_no=version_no,
        byte_size=item.size,
        awaiting_approval=approved_at is None,
        outcome=outcome,
        job_public_id=job,
        personal_data=item.personal,
    )


async def _locked_bot(s: AsyncSession, principal: KeyPrincipal, bot_public_id: str, now: datetime) -> uuid.UUID:
    """The institution lock bot and content writes share, then the key as it is now: one revoked
    while a file was streaming writes nothing."""
    status = await s.scalar(
        select(Institution.status).where(Institution.id == principal.institution_id).with_for_update(key_share=True)
    )
    key = (
        await s.execute(
            select(ApiKey.revoked_at, ApiKey.expires_at).where(
                ApiKey.id == principal.key_id, ApiKey.institution_id == principal.institution_id
            )
        )
    ).one_or_none()
    if status != "active" or key is None or key.revoked_at is not None or key.expires_at <= now:
        raise ProblemError(401, "unauthorized")
    bot_id = await _bot_id(s, principal.institution_id, bot_public_id)
    if not principal.allows_bot(bot_id):
        raise _not_found()
    return bot_id


async def _source(s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID, external_id: str):
    return (
        await s.execute(
            select(Source.id, Source.public_id, Source.kind, Source.approved_at).where(
                Source.institution_id == institution_id, Source.bot_id == bot_id, Source.external_id == external_id
            )
        )
    ).one_or_none()


async def _document(s: AsyncSession, institution_id: uuid.UUID, source_id: uuid.UUID):
    """(the source's document, its latest version)"""
    document = (
        await s.execute(
            select(
                Document.id,
                Document.public_id,
                Document.content_type,
                Document.title,
                Document.external_url,
                Document.pinned,
                Document.published_at,
            )
            .where(Document.source_id == source_id, Document.institution_id == institution_id)
            .with_for_update()
        )
    ).one_or_none()
    if document is None:
        return None, None
    latest = (
        await s.execute(
            select(DocumentVersion.id, DocumentVersion.version_no, DocumentVersion.sha256, DocumentVersion.status)
            .where(DocumentVersion.document_id == document.id, DocumentVersion.institution_id == institution_id)
            .order_by(DocumentVersion.version_no.desc())
            .limit(1)
        )
    ).one_or_none()
    return document, latest


async def _expiry(
    s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID, published_at: datetime | None
) -> datetime | None:
    """When an announcement leaves search (ING-071); never for a page without a date (ING-072)."""
    if published_at is None:
        return None
    settings = await s.scalar(select(Bot.settings).where(Bot.id == bot_id, Bot.institution_id == institution_id))
    return published_at + timedelta(days=BotSettings.from_json(settings or {}).announcement_ttl_days)


async def _other_copy(s: AsyncSession, bot_id: uuid.UUID, sha256: str, document_id: uuid.UUID | None) -> bool:
    """The same bytes in another file document of the bot; its own earlier versions may return."""
    query = (
        select(func.count())
        .select_from(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .join(Source, Source.id == Document.source_id)
        .where(
            DocumentVersion.bot_id == bot_id,
            DocumentVersion.sha256 == sha256,
            DocumentVersion.status != "failed",
            Source.kind == "file",
        )
    )
    if document_id is not None:
        query = query.where(Document.id != document_id)
    return bool(await s.scalar(query))


async def _audit(
    s: AsyncSession, principal: KeyPrincipal, action: str, target: str, metadata: dict[str, Any], ip_hash: str | None
) -> None:
    await audit_record(
        s,
        institution_id=principal.institution_id,
        actor_type="api_key",
        actor_id=principal.key_public_id,
        action=action,
        target=target,
        metadata=metadata,
        ip_hash=ip_hash,
    )
