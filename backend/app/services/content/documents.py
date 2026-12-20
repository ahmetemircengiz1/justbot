"""A bot's documents in the panel: list, detail with versions and quality report, delete
(Spec 05 Kaynaklar, ING-025; decision record 2026-12-12-belge-silme-ve-depo-temizligi).

Reading is open to every member, like jobs and originals; deleting is for owners
and editors. A delete removes the rows in one transaction under the institution
lock (the chunks leave search at once, the bot's `content_version` goes up) and
the stored files after the commit. An uploaded file or a note is its own
source, so the source goes with it; a document of a source with several (a
crawl section, later) goes alone.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id
from app.models import Bot, Chunk, Document, DocumentVersion, Source
from app.providers.object_store import ObjectStore
from app.security.cursor import CursorCodec, Position
from app.services.content.bots import EDITOR_UP, BotService
from app.services.content.storage import remove_objects
from app.services.content.vocabulary import content_changed, lock_bot
from app.services.identity.members import Page, TenantPrincipal, _paged

SINGLE_DOCUMENT_SOURCES = ("file", "note", "push")
MAX_VERSIONS_SHOWN = 50


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


@dataclass(frozen=True)
class VersionView:
    version_no: int
    status: str
    error_code: str | None
    byte_size: int
    page_count: int | None
    quality: dict[str, Any]
    current: bool
    created_at: datetime
    parsed_at: datetime | None


@dataclass(frozen=True)
class DocumentView:
    public_id: str
    title: str
    filename: str | None
    content_type: str
    pinned: bool
    expires_at: datetime | None
    source_public_id: str
    source_kind: str
    source_status: str
    tier: int
    current: VersionView | None
    latest: VersionView | None
    searchable_chunks: int
    pending_review: int
    created_at: datetime
    versions: list[VersionView] | None = None  # the detail only


_DOCUMENT_COLUMNS = (
    Document.id,
    Document.public_id,
    Document.title,
    Document.original_filename,
    Document.content_type,
    Document.pinned,
    Document.expires_at,
    Document.current_version_id,
    Document.created_at,
    Source.public_id.label("source_public_id"),
    Source.kind.label("source_kind"),
    Source.status.label("source_status"),
    Source.tier,
)
_VERSION_COLUMNS = (
    DocumentVersion.id,
    DocumentVersion.document_id,
    DocumentVersion.version_no,
    DocumentVersion.status,
    DocumentVersion.error_code,
    DocumentVersion.byte_size,
    DocumentVersion.page_count,
    DocumentVersion.quality,
    DocumentVersion.created_at,
    DocumentVersion.parsed_at,
)


class DocumentService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock, store: ObjectStore | None) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock
        self._store = store

    async def list(
        self, ctx: TenantPrincipal, bot_public_id: str, *, limit: int, cursor: str | None, newest: bool = False
    ) -> Page[DocumentView]:
        # The cursor is bound to the order, so a page of one cannot continue the other.
        name = f"documents/{ctx.institution_public_id}/{bot_public_id}" + ("/newest" if newest else "")
        after: Position | None = None
        if cursor is not None:
            after = self._cursors.decode(name, cursor)
            if after is None:
                raise ProblemError(400, "invalid_request")
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            query = _documents(ctx.institution_id, bot_id)
            rows = (await s.execute(_paged(query, Document.created_at, Document.id, after, limit, newest=newest))).all()
            page = rows[:limit]
            views = await _views(s, ctx.institution_id, page, all_versions=False)
        next_cursor = None
        if len(rows) > limit:
            next_cursor = self._cursors.encode(name, Position(page[-1].created_at, page[-1].id))
        return Page(views, next_cursor)

    async def get(self, ctx: TenantPrincipal, bot_public_id: str, document_public_id: str) -> DocumentView:
        if not is_public_id(document_public_id, "doc"):
            raise _not_found()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            row = (
                await s.execute(_documents(ctx.institution_id, bot_id).where(Document.public_id == document_public_id))
            ).first()
            if row is None:
                raise _not_found()
            [view] = await _views(s, ctx.institution_id, [row], all_versions=True)
        return view

    async def delete(self, ctx: TenantPrincipal, bot_public_id: str, document_public_id: str, *, ip_hash: str | None) -> None:
        if not is_public_id(document_public_id, "doc"):
            raise _not_found()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            await lock_bot(s, ctx.institution_id, bot_id)  # the bot row first (see vocabulary.py)
            row = (
                await s.execute(
                    select(Document.id, Document.source_id, Source.kind)
                    .join(Source, Source.id == Document.source_id)
                    .where(
                        Document.institution_id == ctx.institution_id,
                        Document.bot_id == bot_id,
                        Document.public_id == document_public_id,
                    )
                    .with_for_update(of=Document)
                )
            ).one_or_none()
            if row is None:
                raise _not_found()
            keys = list(
                (
                    await s.execute(
                        select(DocumentVersion.storage_key).where(
                            DocumentVersion.institution_id == ctx.institution_id,
                            DocumentVersion.document_id == row.id,
                            DocumentVersion.storage_key.is_not(None),
                        )
                    )
                ).scalars()
            )
            if row.kind in SINGLE_DOCUMENT_SOURCES:
                await s.execute(
                    delete(Source).where(Source.id == row.source_id, Source.institution_id == ctx.institution_id)
                )
            else:
                await s.execute(
                    delete(Document).where(Document.id == row.id, Document.institution_id == ctx.institution_id)
                )
            await content_changed(s, ctx.institution_id, bot_id)
            await BotService._audit(
                s, ctx, "document.deleted", document_public_id, {"versions": len(keys), "source_kind": row.kind}, ip_hash
            )
        await remove_objects(self._store, ctx.institution_id, keys)


# --- queries --------------------------------------------------------------------------------


async def _bot_id(s: AsyncSession, institution_id: uuid.UUID, bot_public_id: str) -> uuid.UUID:
    if not is_public_id(bot_public_id, "bot"):
        raise _not_found()
    bot_id = await s.scalar(select(Bot.id).where(Bot.institution_id == institution_id, Bot.public_id == bot_public_id))
    if bot_id is None:
        raise _not_found()
    return bot_id


def _documents(institution_id: uuid.UUID, bot_id: uuid.UUID):
    return (
        select(*_DOCUMENT_COLUMNS)
        .join(Source, and_(Source.id == Document.source_id, Source.institution_id == Document.institution_id))
        .where(Document.institution_id == institution_id, Document.bot_id == bot_id)
    )


def _version(row, current_id: uuid.UUID | None) -> VersionView:
    return VersionView(
        version_no=row.version_no,
        status=row.status,
        error_code=row.error_code,
        byte_size=row.byte_size,
        page_count=row.page_count,
        quality=dict(row.quality or {}),
        current=row.id == current_id,
        created_at=row.created_at,
        parsed_at=row.parsed_at,
    )


async def _views(s: AsyncSession, institution_id: uuid.UUID, rows, *, all_versions: bool) -> list[DocumentView]:
    if not rows:
        return []
    ids = [row.id for row in rows]
    versions: dict[uuid.UUID, list] = {i: [] for i in ids}
    for version in (
        await s.execute(
            select(*_VERSION_COLUMNS)
            .where(DocumentVersion.institution_id == institution_id, DocumentVersion.document_id.in_(ids))
            .order_by(DocumentVersion.document_id, DocumentVersion.version_no.desc())
        )
    ).all():
        versions[version.document_id].append(version)
    counts: dict[uuid.UUID, tuple[int, int]] = {}
    for document_id, searchable, pending in (
        await s.execute(
            select(
                DocumentVersion.document_id,
                func.count().filter(Chunk.is_active.is_(True)),
                func.count().filter(Chunk.review_status == "pending"),
            )
            .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
            .where(Chunk.institution_id == institution_id, DocumentVersion.document_id.in_(ids))
            .group_by(DocumentVersion.document_id)
        )
    ).all():
        counts[document_id] = (searchable, pending)
    views = []
    for row in rows:
        own = versions[row.id]
        current = next((v for v in own if v.id == row.current_version_id), None)
        searchable, pending = counts.get(row.id, (0, 0))
        views.append(
            DocumentView(
                public_id=row.public_id,
                title=row.title,
                filename=row.original_filename,
                content_type=row.content_type,
                pinned=row.pinned,
                expires_at=row.expires_at,
                source_public_id=row.source_public_id,
                source_kind=row.source_kind,
                source_status=row.source_status,
                tier=row.tier,
                current=_version(current, row.current_version_id) if current is not None else None,
                latest=_version(own[0], row.current_version_id) if own else None,
                searchable_chunks=searchable,
                pending_review=pending,
                created_at=row.created_at,
                versions=[_version(v, row.current_version_id) for v in own[:MAX_VERSIONS_SHOWN]] if all_versions else None,
            )
        )
    return views
