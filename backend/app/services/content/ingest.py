"""The ingest job's stages (ARC-010, ARC-011, ING-001, ING-041, ING-053; Spec 01 section 7).

One handler per state of the `ingest` path; the job runner calls them in order
and hands what one stage produced to the next in `StageContext.data`. A retry
starts the path over, so no stage relies on an earlier run:

- **sniffing:** read the stored file (the version's key, under the
  institution) and, for DOCX, run the whole-archive check (`inspect_docx`)
  that the streaming upload check could not.
- **parsing:** the parser-sandbox turns the bytes into checked blocks. The
  quality report (ING-025) and, for PDF and DOCX, the personal-data warning
  (ING-054) are stored on the version right away, so the panel shows them even
  if a later stage fails.
- **chunking:** `chunk_document` with the bot's strategy (ING-038).
- **scanning:** the injection scan (ING-040). A flagged chunk is stored
  waiting for review and out of search; the job finishes with the
  `injection_flagged` warning (ING-041, ING-090).
- **embedding:** document vectors; vectors the institution already stored for
  the same content and model are reused (ING-053).
- **indexing:** one transaction under the document's row lock: the version's
  chunks are replaced, the version becomes current unless a newer one already
  is, the other versions' chunks leave the index, the source turns active, and
  the bot's `content_version` goes up (ARC-032). A chunk is searchable only
  when it is not waiting for review, has a vector, belongs to the current
  version of an active source and has not expired: the same rule as approval
  in the review queue.

A job that fails for good marks its version failed (`mark_failed`, the job
runner's failure hook).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, insert, select, text, update

from app.clock import Clock
from app.db import Database, tenant_session
from app.ids import PLATFORM_INSTITUTION_ID, uuid7
from app.models import Bot, Chunk, Collection, Document, DocumentVersion, Institution, Job, Source
from app.providers.object_store import ObjectStore, ObjectStoreError
from app.services.content.chunking import STRATEGIES, chunk_document
from app.services.content.conflict_store import find_conflicts
from app.services.content.vocabulary import content_changed, lock_bot
from app.services.limits.quota import QuotaScope, metered
from app.services.content.embedding import EmbeddingPipeline, EmbedItem, stored_embeddings
from app.services.content.injection import flag_chunks, hidden_blocks, review_fields
from app.services.content.job_states import FAILURE_CODES, JobFailure, LeaseLost
from app.services.content.jobs import StageContext, StageHandler
from app.services.content.parsed import ParsedDocument
from app.services.content.personal_data import PersonalDataScanner
from app.services.content.quality import quality_report
from app.services.content.sniff import REJECT_CODES, SniffRejected, inspect_docx
from app.services.text.normalize import normalize_text

logger = logging.getLogger(__name__)

if not REJECT_CODES <= FAILURE_CODES:
    raise RuntimeError("sniff rejection codes must be job failure codes")

STRATEGY_SETTING = "chunking_strategy"
# Formats whose text the upload could not scan for personal data while streaming (ING-054).
SCANNED_AFTER_PARSING = ("pdf", "docx")


class Parser(Protocol):
    async def parse(self, kind: str, data: bytes) -> ParsedDocument: ...


@dataclass(frozen=True)
class Target:
    """The version a job works on, read once at the start of a run."""

    version_id: uuid.UUID
    version_no: int
    status: str
    document_id: uuid.UUID
    source_id: uuid.UUID
    bot_id: uuid.UUID | None  # None: a platform collection's document (ARC-024)
    storage_key: str
    content_type: str
    title: str
    tier: int
    pinned: bool
    published_at: datetime | None
    expires_at: datetime | None
    strategy: str
    quality: dict[str, Any]
    collection_id: uuid.UUID | None = None


def strategy_of(settings: Mapping[str, Any] | None) -> str:
    value = (settings or {}).get(STRATEGY_SETTING)
    return value if isinstance(value, str) and value in STRATEGIES else "structured"


def needs_approval(kind: str, external_id: str | None) -> bool:
    """Whether a source waits for an editor before anything of it is found (ING-093, ING-101):
    what an API key pushed or the crawler brought, not what a member added in the panel."""
    return kind in ("push", "crawl_section") or external_id is not None


def searchable(*, review_status: str, source_status: str, current: bool, pinned: bool,
               expires_at: datetime | None, now: datetime) -> bool:
    """Whether an embedded chunk may be found (the review queue's approval uses the same rule)."""
    return (
        review_status in ("none", "approved")
        and source_status == "active"
        and current
        and (pinned or expires_at is None or expires_at > now)
    )


class IngestPipeline:
    def __init__(
        self,
        db: Database,
        store: ObjectStore,
        parser: Parser,
        embedding: EmbeddingPipeline,
        clock: Clock,
        *,
        max_input_bytes: int,
    ) -> None:
        self._db = db
        self._store = store
        self._parser = parser
        self._embedding = embedding
        self._clock = clock
        self._max_input = max_input_bytes

    def handlers(self) -> dict[tuple[str, str], StageHandler]:
        return {
            ("ingest", "sniffing"): self.sniffing,
            ("ingest", "parsing"): self.parsing,
            ("ingest", "chunking"): self.chunking,
            ("ingest", "scanning"): self.scanning,
            ("ingest", "embedding"): self.embedding,
            ("ingest", "indexing"): self.indexing,
        }

    # --- stages ---------------------------------------------------------------------------

    async def sniffing(self, ctx: StageContext) -> None:
        target = await self._target(ctx)
        ctx.data["target"] = target
        if target.status == "ready":
            # An earlier run already indexed this version and only its move to `done` was lost:
            # indexing again would replace the chunks and throw away review decisions made since.
            ctx.data["indexed"] = True
            logger.info("ingest_already_indexed")
            return
        data = await self._read(ctx.institution_id, target.storage_key)
        if target.content_type == "docx":
            try:
                await asyncio.to_thread(inspect_docx, data)
            except SniffRejected as rejected:
                raise JobFailure(rejected.code) from None
        ctx.data["bytes"] = data
        await ctx.report(bytes=len(data))

    async def parsing(self, ctx: StageContext) -> None:
        if ctx.data.get("indexed"):
            return
        target: Target = ctx.data["target"]
        parsed = await self._parser.parse(target.content_type, ctx.data.pop("bytes"))
        quality = {**quality_report(parsed)}
        personal = list(target.quality.get("personal_data", []))
        if target.content_type in SCANNED_AFTER_PARSING:
            personal = sorted(set(personal) | set(await asyncio.to_thread(_personal_data, parsed)))
        if personal:
            quality["personal_data"] = personal
        async with tenant_session(self._db, ctx.institution_id) as s:
            await s.execute(
                update(DocumentVersion)
                .where(DocumentVersion.id == target.version_id, DocumentVersion.institution_id == ctx.institution_id)
                .values(quality=quality, page_count=parsed.meta.get("pages"), parsed_at=self._clock())
            )
        ctx.data["parsed"] = parsed
        await ctx.report(pages=parsed.meta.get("pages") or 0, blocks=len(parsed.blocks))

    async def chunking(self, ctx: StageContext) -> None:
        if ctx.data.get("indexed"):
            return
        target: Target = ctx.data["target"]
        parsed: ParsedDocument = ctx.data["parsed"]
        chunks = await asyncio.to_thread(chunk_document, parsed.blocks, title=target.title, strategy=target.strategy)
        if not chunks:
            raise JobFailure("empty_document")
        ctx.data["chunks"] = chunks
        await ctx.report(chunks=len(chunks))

    async def scanning(self, ctx: StageContext) -> None:
        if ctx.data.get("indexed"):
            return
        parsed: ParsedDocument = ctx.data.pop("parsed")
        chunks = ctx.data["chunks"]

        def scan() -> list[tuple[str, ...]]:
            return flag_chunks([(c.context_header, c.text) for c in chunks], hidden_blocks(parsed.blocks))

        flags = await asyncio.to_thread(scan)
        ctx.data["flags"] = flags
        flagged = sum(1 for item in flags if item)
        await ctx.report(flagged=flagged)
        if flagged:
            await ctx.flag("injection_flagged")

    async def embedding(self, ctx: StageContext) -> None:
        if ctx.data.get("indexed"):
            return
        chunks = ctx.data["chunks"]
        items = [EmbedItem(c.content_sha, c.searchable_text) for c in chunks]
        # The lookup's transaction ends before the provider is called (no connection held).
        async with tenant_session(self._db, ctx.institution_id) as s:
            known = await stored_embeddings(s, ctx.institution_id, [i.content_sha for i in items], self._embedding.label)
            scope = await self._quota_scope(s, ctx)

        async def progress(done: int, total: int) -> None:
            await ctx.report(embedded=done, to_embed=total)

        # The embeddings are paid calls: booked on the bot's and the institution's budgets (SEC-063).
        with metered(scope):
            ctx.data["vectors"] = await self._embedding.embed(items, known=known, progress=progress)

    async def indexing(self, ctx: StageContext) -> None:
        if ctx.data.get("indexed"):
            return
        target: Target = ctx.data["target"]
        chunks = ctx.data["chunks"]
        flags = ctx.data["flags"]
        vectors = ctx.data["vectors"]
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id) as s:
            if target.bot_id is not None:
                await lock_bot(s, ctx.institution_id, target.bot_id)  # the bot row first (see vocabulary.py)
            document = (
                await s.execute(
                    select(Document.current_version_id)
                    .where(Document.id == target.document_id, Document.institution_id == ctx.institution_id)
                    .with_for_update()
                )
            ).one_or_none()
            source = (
                await s.execute(
                    select(Source.status, Source.kind, Source.external_id, Source.approved_at)
                    .where(Source.id == target.source_id, Source.institution_id == ctx.institution_id)
                    .with_for_update()
                )
            ).one_or_none()
            if document is None or source is None:
                raise JobFailure("internal")  # removed while the job ran
            # Under the same transaction as the writes: this run must still hold the job (a run
            # whose lease ran out and was replaced writes nothing), and a version another run
            # already indexed is left with its chunks and their review decisions.
            held = (
                await s.execute(
                    select(Job.id)
                    .where(
                        Job.id == ctx.job_id,
                        Job.institution_id == ctx.institution_id,
                        Job.attempts == ctx.attempt,
                        Job.locked_until > func.now(),
                    )
                    .with_for_update()
                )
            ).one_or_none()
            if held is None:
                raise LeaseLost()
            version = (
                await s.execute(
                    select(DocumentVersion.status, DocumentVersion.original_filename)
                    .where(DocumentVersion.id == target.version_id, DocumentVersion.institution_id == ctx.institution_id)
                    .with_for_update()
                )
            ).one_or_none()
            if version is None or version.status == "ready":
                logger.info("ingest_already_indexed")
                return
            current = await self._becomes_current(s, document.current_version_id, target, ctx.institution_id)
            waits = source.approved_at is None and needs_approval(source.kind, source.external_id)
            source_status = "active" if source.status == "pending" and not waits else source.status
            if source_status != source.status:
                await s.execute(
                    update(Source)
                    .where(Source.id == target.source_id, Source.institution_id == ctx.institution_id)
                    .values(status=source_status, updated_at=now)
                )
            await s.execute(
                delete(Chunk).where(
                    Chunk.document_version_id == target.version_id, Chunk.institution_id == ctx.institution_id
                )
            )
            rows = []
            for chunk, chunk_flags in zip(chunks, flags, strict=True):
                review = review_fields(chunk_flags)
                active = searchable(
                    review_status=review["review_status"], source_status=source_status, current=current,
                    pinned=target.pinned, expires_at=target.expires_at, now=now,
                )
                rows.append(
                    {
                        "id": uuid7(),
                        "institution_id": ctx.institution_id,
                        "bot_id": target.bot_id,
                        "collection_id": target.collection_id,
                        "document_version_id": target.version_id,
                        "ordinal": chunk.ordinal,
                        "heading_path": list(chunk.heading_path),
                        "context_header": chunk.context_header,
                        "article_no": chunk.article_no,
                        "page_from": chunk.page_from,
                        "page_to": chunk.page_to,
                        "text": chunk.text,
                        "text_folded": chunk.text_folded,
                        "token_count": chunk.token_count,
                        "content_sha": chunk.content_sha,
                        "embedding": list(vectors[chunk.content_sha]),
                        "embedding_model": self._embedding.label,
                        "tier": target.tier,
                        "published_at": target.published_at,
                        "expires_at": target.expires_at,
                        "pinned": target.pinned,
                        "flags": review["flags"],
                        "review_status": review["review_status"],
                        "is_active": active,
                        "attrs": {
                            "kind": chunk.kind,
                            "overlap_chars": chunk.overlap_chars,
                            # A fixed window's articles (Spec 06 section 8): a DOE run's recall.
                            **({"articles": list(chunk.articles)} if chunk.articles else {}),
                        },
                        "created_at": now,
                    }
                )
            for start in range(0, len(rows), 500):
                await s.execute(insert(Chunk), rows[start : start + 500])
            if current:
                switch: dict[str, Any] = {"current_version_id": target.version_id, "updated_at": now}
                if version.original_filename is not None:
                    switch["original_filename"] = version.original_filename  # the name follows the served bytes
                await s.execute(
                    update(Document)
                    .where(Document.id == target.document_id, Document.institution_id == ctx.institution_id)
                    .values(**switch)
                )
                await s.execute(
                    update(Chunk)
                    .where(
                        Chunk.document_version_id.in_(
                            select(DocumentVersion.id).where(
                                DocumentVersion.document_id == target.document_id,
                                DocumentVersion.institution_id == ctx.institution_id,
                                DocumentVersion.id != target.version_id,
                            )
                        ),
                        Chunk.institution_id == ctx.institution_id,
                        Chunk.is_active.is_(True),
                    )
                    .values(is_active=False)
                )
            await s.execute(
                update(DocumentVersion)
                .where(DocumentVersion.id == target.version_id, DocumentVersion.institution_id == ctx.institution_id)
                .values(status="ready", error_code=None)
            )
            if target.bot_id is not None:
                await content_changed(s, ctx.institution_id, target.bot_id)
            elif target.collection_id is not None:
                # Every bot reading the collection, in whichever institution (ING-112).
                await s.execute(text("SELECT collection_changed(:collection)"), {"collection": target.collection_id})
        await ctx.report(indexed=len(rows), searchable=sum(1 for row in rows if row["is_active"]))
        if current and target.bot_id is not None:
            try:  # advice for the editor (ING-061): never fails the job, search goes on without it
                await find_conflicts(self._db, ctx.institution_id, target.bot_id, target.document_id, target.version_id)
            except Exception as error:  # noqa: BLE001
                logger.warning("conflict_check_failed error=%s", type(error).__name__)

    # --- failure hook ---------------------------------------------------------------------

    async def mark_failed(self, institution_id: uuid.UUID, kind: str, version_id: uuid.UUID | None, code: str) -> None:
        await mark_version_failed(self._db, institution_id, kind, version_id, code)

    # --- helpers --------------------------------------------------------------------------

    @staticmethod
    async def _quota_scope(s, ctx: StageContext) -> QuotaScope:
        """The bot's, or for a platform collection the platform tenant's (no bot of its own)."""
        row = (
            await s.execute(
                select(Bot.id, Bot.settings, Institution.monthly_token_budget)
                .select_from(DocumentVersion)
                .join(Document, Document.id == DocumentVersion.document_id)
                .join(Institution, Institution.id == Document.institution_id)
                .outerjoin(Bot, Bot.id == Document.bot_id)
                .where(
                    DocumentVersion.id == ctx.document_version_id,
                    DocumentVersion.institution_id == ctx.institution_id,
                )
            )
        ).one_or_none()
        if row is None or (row.id is None and ctx.institution_id != PLATFORM_INSTITUTION_ID):
            raise JobFailure("internal")
        return QuotaScope(
            institution_id=str(ctx.institution_id),
            bot_id=str(row.id) if row.id is not None else "platform",
            institution_monthly=int(row.monthly_token_budget or 0),
            bot_settings=dict(row.settings or {}),
        )

    async def _target(self, ctx: StageContext) -> Target:
        if ctx.document_version_id is None:
            raise JobFailure("internal")
        async with tenant_session(self._db, ctx.institution_id) as s:
            row = (
                await s.execute(
                    select(
                        DocumentVersion.id,
                        DocumentVersion.version_no,
                        DocumentVersion.status,
                        DocumentVersion.storage_key,
                        DocumentVersion.quality,
                        Document.id.label("document_id"),
                        Document.source_id,
                        Document.title,
                        Document.content_type,
                        Document.pinned,
                        Document.published_at,
                        Document.expires_at,
                        Source.tier,
                        Bot.id.label("bot_id"),
                        Bot.settings,
                        Collection.id.label("collection_id"),
                    )
                    .join(Document, Document.id == DocumentVersion.document_id)
                    .join(Source, Source.id == Document.source_id)
                    .outerjoin(Bot, Bot.id == Document.bot_id)
                    .outerjoin(Collection, Collection.source_id == Source.id)
                    .where(
                        DocumentVersion.id == ctx.document_version_id,
                        DocumentVersion.institution_id == ctx.institution_id,
                    )
                )
            ).one_or_none()
        if row is None or row.storage_key is None:
            raise JobFailure("internal")
        platform = row.collection_id is not None and ctx.institution_id == PLATFORM_INSTITUTION_ID
        if row.bot_id is None and not platform:
            raise JobFailure("internal")  # a document without a bot is a platform collection's only
        return Target(
            version_id=row.id,
            version_no=row.version_no,
            status=row.status,
            document_id=row.document_id,
            source_id=row.source_id,
            bot_id=row.bot_id,
            storage_key=row.storage_key,
            content_type=row.content_type,
            title=row.title,
            tier=row.tier,
            pinned=row.pinned,
            published_at=row.published_at,
            expires_at=row.expires_at,
            strategy=strategy_of(row.settings),
            quality=dict(row.quality or {}),
            collection_id=row.collection_id if platform else None,
        )

    async def _read(self, institution_id: uuid.UUID, key: str) -> bytes:
        try:
            stream = await self._store.get(key, institution_id)
            parts: list[bytes] = []
            total = 0
            async for part in stream:
                total += len(part)
                if total > self._max_input:
                    raise JobFailure("too_large")
                parts.append(part)
        except ObjectStoreError as error:  # missing, foreign or unreadable: retrying will not help
            logger.warning("ingest_object_unreadable error=%s", type(error).__name__)
            raise JobFailure("internal") from None
        return b"".join(parts)

    @staticmethod
    async def _becomes_current(s, current_id: uuid.UUID | None, target: Target, target_institution: uuid.UUID) -> bool:
        """This version takes over unless a newer version is already current."""
        if current_id is None or current_id == target.version_id:
            return True
        current_no = (
            await s.execute(
                select(DocumentVersion.version_no).where(
                    DocumentVersion.id == current_id, DocumentVersion.institution_id == target_institution
                )
            )
        ).scalar_one_or_none()
        return current_no is None or current_no < target.version_no


def _personal_data(parsed: ParsedDocument) -> list[str]:
    scanner = PersonalDataScanner()
    for block in parsed.blocks:
        scanner.feed(normalize_text(block["text"]) + "\n")
    return scanner.found


async def mark_version_failed(
    db: Database, institution_id: uuid.UUID, kind: str, version_id: uuid.UUID | None, code: str
) -> None:
    """The job runner's failure hook: a failed ingest leaves its version failed with the job's
    code; a version that already became ready (an earlier run indexed it) stays ready. Needs
    only the database, so it is installed even when the ingest stages are not."""
    if kind != "ingest" or version_id is None:
        return
    async with tenant_session(db, institution_id) as s:
        await s.execute(
            update(DocumentVersion)
            .where(
                DocumentVersion.id == version_id,
                DocumentVersion.institution_id == institution_id,
                DocumentVersion.status == "pending",
            )
            .values(status="failed", error_code=code)
        )
