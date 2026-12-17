"""Review queue for chunks the injection scanner flagged (ING-041; panel: editors and owners).

A flagged chunk waits in `pending` and stays out of search. An editor reads it
in the queue and approves it (it may then be searched, once it is embedded and
its version is the document's current one) or rejects it (it stays inactive,
and is kept). A decision can be changed later, so a wrong approval can be
taken back. Every decision is written to the audit log.

Chunks have no public id of their own; one is named by its document's public
id, the version number and its ordinal, all checked against the caller's bot.
The database keeps the rules for every role (migration 011): flags are never
removed, a flagged chunk is never unreviewed, and only a reviewed, approved
chunk can be active.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id
from app.models import Bot, Chunk, Document, DocumentVersion, Source
from app.security.cursor import CursorCodec, Position
from app.services.audit.chain import record as audit_record
from app.services.content.bots import EDITOR_UP, BotService
from app.services.content.ingest import searchable
from app.services.content.vocabulary import content_changed, lock_bot
from app.services.identity.members import Page, TenantPrincipal, _paged

QUEUE_STATUSES = ("pending", "approved", "rejected")
DECISIONS = {"approve": "approved", "reject": "rejected"}
MAX_VERSION_NO = 2**31 - 1
MAX_ORDINAL = 2**31 - 1


@dataclass(frozen=True)
class ReviewItem:
    document_public_id: str
    document_title: str
    version_no: int
    ordinal: int
    flags: list[str]
    review_status: str
    context_header: str
    text: str
    page_from: int | None
    page_to: int | None
    is_active: bool
    created_at: datetime


_COLUMNS = (
    Chunk.id,
    Chunk.created_at,
    Document.public_id.label("document_public_id"),
    Document.title.label("document_title"),
    DocumentVersion.version_no,
    Chunk.ordinal,
    Chunk.flags,
    Chunk.review_status,
    Chunk.context_header,
    Chunk.text,
    Chunk.page_from,
    Chunk.page_to,
    Chunk.is_active,
)


def _query(institution_id: uuid.UUID, bot_id: uuid.UUID):
    return (
        select(*_COLUMNS)
        .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            Chunk.institution_id == institution_id,
            Chunk.bot_id == bot_id,
            DocumentVersion.institution_id == institution_id,
            Document.institution_id == institution_id,
        )
    )


def _item(row: Any) -> ReviewItem:
    return ReviewItem(
        document_public_id=row.document_public_id,
        document_title=row.document_title,
        version_no=row.version_no,
        ordinal=row.ordinal,
        flags=list(row.flags),
        review_status=row.review_status,
        context_header=row.context_header,
        text=row.text,
        page_from=row.page_from,
        page_to=row.page_to,
        is_active=row.is_active,
        created_at=row.created_at,
    )


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


class ReviewService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock

    async def list(
        self,
        ctx: TenantPrincipal,
        bot_public_id: str,
        *,
        status: str,
        limit: int,
        cursor: str | None,
        newest: bool = False,
    ) -> Page[ReviewItem]:
        if status not in QUEUE_STATUSES:
            raise _invalid()
        # The cursor is bound to the bot and the status, so it cannot be replayed under others.
        name = f"review/{ctx.institution_public_id}/{bot_public_id}/{status}" + ("/newest" if newest else "")
        after: Position | None = None
        if cursor is not None:
            after = self._cursors.decode(name, cursor)
            if after is None:
                raise _invalid()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            query = _query(ctx.institution_id, bot_id).where(Chunk.review_status == status)
            rows = (await s.execute(_paged(query, Chunk.created_at, Chunk.id, after, limit, newest=newest))).all()
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = self._cursors.encode(name, Position(items[-1].created_at, items[-1].id))
        return Page([_item(row) for row in items], next_cursor)

    async def decide(
        self,
        ctx: TenantPrincipal,
        bot_public_id: str,
        document_public_id: str,
        version_no: int,
        ordinal: int,
        *,
        decision: str,
        ip_hash: str | None,
    ) -> ReviewItem:
        status = DECISIONS.get(decision)
        if status is None:
            raise _invalid()
        if not is_public_id(document_public_id, "doc") or not 1 <= version_no <= MAX_VERSION_NO or not 0 <= ordinal <= MAX_ORDINAL:
            raise _not_found()
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)  # the role again, from the database, under the lock
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            await lock_bot(s, ctx.institution_id, bot_id)  # the bot row first (see vocabulary.py)
            owner = (
                await s.execute(
                    select(Document.id, Document.source_id).where(
                        Document.institution_id == ctx.institution_id,
                        Document.bot_id == bot_id,
                        Document.public_id == document_public_id,
                    )
                )
            ).one_or_none()
            if owner is None:
                raise _not_found()
            # The document and source rows first, then the chunk: the order indexing takes them in,
            # so a version promoted or a source disabled at the same moment waits for this
            # decision (or this one for it) and the two never deadlock.
            await s.execute(
                select(Document.id)
                .where(Document.id == owner.id, Document.institution_id == ctx.institution_id)
                .with_for_update()
            )
            await s.execute(
                select(Source.id)
                .where(Source.id == owner.source_id, Source.institution_id == ctx.institution_id)
                .with_for_update()
            )
            row = (
                await s.execute(
                    select(
                        Chunk.id,
                        Chunk.review_status,
                        Chunk.is_active,
                        Chunk.flags,
                        Chunk.embedding_model,
                        Chunk.pinned,
                        Chunk.expires_at,
                        DocumentVersion.id.label("version_id"),
                        Document.current_version_id,
                        Source.status.label("source_status"),
                    )
                    .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
                    .join(Document, Document.id == DocumentVersion.document_id)
                    .join(Source, Source.id == Document.source_id)
                    .where(
                        Chunk.institution_id == ctx.institution_id,
                        Chunk.bot_id == bot_id,
                        Document.public_id == document_public_id,
                        DocumentVersion.version_no == version_no,
                        Chunk.ordinal == ordinal,
                    )
                    .with_for_update(of=Chunk)
                )
            ).one_or_none()
            if row is None:
                raise _not_found()
            if row.review_status == "none":
                raise ProblemError(409, "not_in_review")  # only flagged chunks are reviewed
            # Searchable again only where indexing would have put it: embedded, the document's
            # current version, an active source, and not an expired announcement (ING-071).
            active = row.embedding_model is not None and searchable(
                review_status=status,
                source_status=row.source_status,
                current=row.version_id == row.current_version_id,
                pinned=row.pinned,
                expires_at=row.expires_at,
                now=now,
            )
            if row.review_status != status:
                await s.execute(update(Chunk).where(Chunk.id == row.id).values(review_status=status, is_active=active))
                if active != row.is_active:
                    # What the bot can find changed: retire its cached answers (ARC-032).
                    await content_changed(s, ctx.institution_id, bot_id)
                await audit_record(
                    s,
                    institution_id=ctx.institution_id,
                    actor_type="user",
                    actor_id=ctx.user_public_id,
                    action=f"chunk.{status}",
                    target=document_public_id,
                    metadata={"version": version_no, "ordinal": ordinal, "flags": len(row.flags), "previous": row.review_status},
                    ip_hash=ip_hash,
                )
            item = (
                await s.execute(_query(ctx.institution_id, bot_id).where(Chunk.id == row.id))
            ).one()
        return _item(item)


async def _bot_id(s: AsyncSession, institution_id: uuid.UUID, bot_public_id: str) -> uuid.UUID:
    if not is_public_id(bot_public_id, "bot"):
        raise _not_found()
    bot_id = await s.scalar(select(Bot.id).where(Bot.institution_id == institution_id, Bot.public_id == bot_public_id))
    if bot_id is None:
        raise _not_found()
    return bot_id

