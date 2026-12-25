"""Conflicts between a bot's passages: found after indexing, read in the panel and by the answer
prompt (ING-060, ING-061, RAG-062).

Finding: every chunk of a newly current version is compared with its 5 nearest active chunks of
other documents of the bot (cosine similarity >= 0.85, same embedding model); `conflicts.
disagreements` decides. It runs after the indexing transaction and never fails the job: a conflict
is advice, search goes on without it.

Panel: open conflicts whose two chunks are both searchable now, with their documents side by side;
an editor marks one resolved or dismissed (and may open it again). Every decision is audited.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import Chunk, Conflict, Document, DocumentVersion
from app.models.conflict import CONFLICT_STATUSES
from app.security.cursor import CursorCodec, Position
from app.services.content.bots import EDITOR_UP, BotService
from app.services.content.conflicts import disagreements
from app.services.content.documents import _bot_id
from app.services.content.vocabulary import content_changed, lock_bot
from app.services.identity.members import Page, TenantPrincipal, _paged

logger = logging.getLogger(__name__)

NEIGHBOURS = 5
MIN_SIMILARITY = 0.85
EXCERPT_CHARS = 400
EF_SEARCH = 80
INSERT_BATCH = 500  # rows per statement, well under the driver's 32767 parameters

# Bound parameters only; the nearest neighbours of each new chunk under the tenant's own rows.
_CANDIDATES = """
          SELECT c.id, c.text, c.embedding <=> n.embedding AS distance
            FROM chunks c
           WHERE c.institution_id = :institution_id
             AND c.bot_id = n.bot_id
             AND c.embedding IS NOT NULL
             AND c.embedding_model = n.embedding_model
             -- The other documents' current versions.
             AND c.document_version_id IN (
                 SELECT d.current_version_id FROM documents d
                  WHERE d.institution_id = :institution_id AND d.bot_id = n.bot_id AND d.id <> :document_id
             )
             AND {searchable}
           ORDER BY c.embedding <=> n.embedding
           LIMIT :neighbours
"""
_SEARCHABLE = "(c.is_active AND (c.pinned OR c.expires_at IS NULL OR c.expires_at > now()))"

# Bound parameters only; the nearest neighbours of each new chunk under the tenant's own rows.
# Detection runs only here, so passages that are not searchable now (pending, rejected, expired:
# a review, an approval, a pin or a new date may bring them back) are compared too, but in places
# of their own: they never push a searchable neighbour out. The panel lists only pairs that are
# searchable.
_PAIRS = """
    SELECT n.id AS new_id, n.text AS new_text, o.id AS other_id, o.text AS other_text
      FROM chunks n
      CROSS JOIN LATERAL ({candidates}) o
     WHERE n.institution_id = :institution_id
       AND n.document_version_id = :version_id
       AND n.embedding IS NOT NULL
       AND o.distance <= :max_distance
"""
# Constant fragments only; every value is a bound parameter.
_LIVE = "(" + _CANDIDATES.replace("{searchable}", _SEARCHABLE) + ")"
_HELD = "(" + _CANDIDATES.replace("{searchable}", "NOT " + _SEARCHABLE) + ")"
_NEAREST_LIVE_SQL = _PAIRS.replace("{candidates}", _LIVE)
_NEAREST_SQL = _PAIRS.replace("{candidates}", _LIVE + " UNION ALL " + _HELD)
_NEAREST_LIVE = text(_NEAREST_LIVE_SQL)
_NEAREST = text(_NEAREST_SQL)
# Whether the bot has any passage that is not searchable now: without one, the second filtered
# scan would only walk the index to its limit and find nothing.
_ANY_HELD_SQL = (
    """
    SELECT EXISTS (
        SELECT 1 FROM chunks c
         WHERE c.institution_id = :institution_id AND c.bot_id = :bot_id
           AND c.document_version_id IN (
               SELECT d.current_version_id FROM documents d
                WHERE d.institution_id = :institution_id AND d.bot_id = :bot_id AND d.id <> :document_id)
           AND NOT """
    + _SEARCHABLE
    + ")"
)
_ANY_HELD = text(_ANY_HELD_SQL)


async def find_conflicts(
    db: Database, institution_id: uuid.UUID, bot_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
) -> int:
    """Record what the version's chunks disagree on with their neighbours; how many were new."""
    params = {
        "institution_id": institution_id,
        "document_id": document_id,
        "version_id": version_id,
        "neighbours": NEIGHBOURS,
        "max_distance": 1.0 - MIN_SIMILARITY,
    }
    async with tenant_session(db, institution_id) as s:
        # The filtered HNSW scan keeps going until it has rows of this bot, in distance order
        # (strict: the LIMIT must keep the true nearest).
        await s.execute(text("SELECT set_config('hnsw.ef_search', :value, true)"), {"value": str(EF_SEARCH)})
        await s.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
        held = await s.scalar(
            _ANY_HELD, {"institution_id": institution_id, "bot_id": bot_id, "document_id": document_id}
        )
        pairs = (await s.execute(_NEAREST if held else _NEAREST_LIVE, params)).all()
        rows = []
        for pair in pairs:
            a, b = (pair.new_id, pair.other_id) if pair.new_id < pair.other_id else (pair.other_id, pair.new_id)
            text_a, text_b = (pair.new_text, pair.other_text) if a == pair.new_id else (pair.other_text, pair.new_text)
            for found in disagreements(text_a, text_b):
                rows.append(
                    {
                        "id": uuid7(),
                        "public_id": public_id("cfl"),
                        "institution_id": institution_id,
                        "bot_id": bot_id,
                        "chunk_a": a,
                        "chunk_b": b,
                        "kind": found.kind,
                        "topic": found.topic,
                        "value_a": found.value_a[:64],
                        "value_b": found.value_b[:64],
                    }
                )
        if not rows:
            return 0
        await lock_bot(s, institution_id, bot_id)  # the bot row first (see vocabulary.py)
        added = 0
        for start in range(0, len(rows), INSERT_BATCH):
            statement = insert(Conflict).values(rows[start : start + INSERT_BATCH])
            statement = statement.on_conflict_do_nothing(constraint="uq_conflicts_pair").returning(Conflict.id)
            added += len((await s.execute(statement)).all())
        if added:
            # Cached answers were written without them (RAG-062 asks for both values).
            await content_changed(s, institution_id, bot_id)
    if added:
        logger.info("conflicts_found count=%d", added)
    return added


async def open_pairs(s: AsyncSession, institution_id: uuid.UUID, chunk_ids: Iterable[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Open conflicts among these chunks, for the answer prompt (RAG-062)."""
    ids = list(dict.fromkeys(chunk_ids))
    if len(ids) < 2:
        return []
    rows = await s.execute(
        select(Conflict.chunk_a, Conflict.chunk_b).where(
            Conflict.institution_id == institution_id,
            Conflict.status == "open",
            Conflict.chunk_a.in_(ids),
            Conflict.chunk_b.in_(ids),
        )
    )
    return [(row.chunk_a, row.chunk_b) for row in rows]


# --- the panel ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class ConflictSide:
    document_public_id: str
    document_title: str
    version_no: int
    ordinal: int
    published_at: datetime | None
    value: str
    excerpt: str


@dataclass(frozen=True)
class ConflictView:
    public_id: str
    kind: str
    topic: str
    status: str
    detected_at: datetime
    resolved_at: datetime | None
    a: ConflictSide
    b: ConflictSide


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


_A, _B = aliased(Chunk), aliased(Chunk)
_VA, _VB = aliased(DocumentVersion), aliased(DocumentVersion)
_DA, _DB = aliased(Document), aliased(Document)


def _query(institution_id: uuid.UUID, bot_id: uuid.UUID):
    """Conflicts whose two chunks can both be found now: a conflict with a passage gone from
    search says nothing about the answers."""
    searchable = []
    for chunk in (_A, _B):
        searchable.append(
            and_(
                chunk.is_active.is_(True),
                or_(chunk.pinned.is_(True), chunk.expires_at.is_(None), chunk.expires_at > func.now()),
            )
        )
    return (
        select(
            Conflict,
            _A.text.label("text_a"), _A.ordinal.label("ordinal_a"), _VA.version_no.label("version_a"),
            _DA.public_id.label("doc_a"), _DA.title.label("title_a"), _DA.published_at.label("published_a"),
            _B.text.label("text_b"), _B.ordinal.label("ordinal_b"), _VB.version_no.label("version_b"),
            _DB.public_id.label("doc_b"), _DB.title.label("title_b"), _DB.published_at.label("published_b"),
        )
        .join(_A, _A.id == Conflict.chunk_a)
        .join(_VA, _VA.id == _A.document_version_id)
        .join(_DA, _DA.id == _VA.document_id)
        .join(_B, _B.id == Conflict.chunk_b)
        .join(_VB, _VB.id == _B.document_version_id)
        .join(_DB, _DB.id == _VB.document_id)
        .where(
            Conflict.institution_id == institution_id,
            Conflict.bot_id == bot_id,
            _A.institution_id == institution_id,
            _B.institution_id == institution_id,
            *searchable,
        )
    )


def _excerpt(text_value: str) -> str:
    return text_value[:EXCERPT_CHARS]


def _view(row) -> ConflictView:
    c = row.Conflict
    return ConflictView(
        public_id=c.public_id,
        kind=c.kind,
        topic=c.topic,
        status=c.status,
        detected_at=c.detected_at,
        resolved_at=c.resolved_at,
        a=ConflictSide(row.doc_a, row.title_a, row.version_a, row.ordinal_a, row.published_a, c.value_a, _excerpt(row.text_a)),
        b=ConflictSide(row.doc_b, row.title_b, row.version_b, row.ordinal_b, row.published_b, c.value_b, _excerpt(row.text_b)),
    )


class ConflictService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock

    async def list(
        self, ctx: TenantPrincipal, bot_public_id: str, *, status: str, limit: int, cursor: str | None
    ) -> Page[ConflictView]:
        if status not in CONFLICT_STATUSES:
            raise _invalid()
        name = f"conflicts/{ctx.institution_public_id}/{bot_public_id}/{status}"
        after: Position | None = None
        if cursor is not None:
            after = self._cursors.decode(name, cursor)
            if after is None:
                raise _invalid()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            query = _query(ctx.institution_id, bot_id).where(Conflict.status == status)
            rows = (await s.execute(_paged(query, Conflict.detected_at, Conflict.id, after, limit, newest=True))).all()
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1].Conflict
            next_cursor = self._cursors.encode(name, Position(last.detected_at, last.id))
        return Page([_view(row) for row in items], next_cursor)

    async def decide(
        self, ctx: TenantPrincipal, bot_public_id: str, conflict_public_id: str, *, status: str, ip_hash: str | None
    ) -> ConflictView:
        if status not in CONFLICT_STATUSES:
            raise _invalid()
        if not is_public_id(conflict_public_id, "cfl"):
            raise _not_found()
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            mine = (
                Conflict.institution_id == ctx.institution_id,
                Conflict.bot_id == bot_id,
                Conflict.public_id == conflict_public_id,
            )
            await lock_bot(s, ctx.institution_id, bot_id)  # the bot row first (see vocabulary.py)
            # Only a listed conflict (both passages searchable) is decided; checked before writing.
            listed = (await s.execute(_query(ctx.institution_id, bot_id).where(*mine).with_for_update(of=Conflict))).one_or_none()
            if listed is None:
                raise _not_found()
            current = listed.Conflict.status
            if current != status:
                done = status != "open"
                await s.execute(
                    update(Conflict)
                    .where(*mine)
                    .values(status=status, resolved_at=now if done else None, resolved_by=ctx.user_id if done else None)
                )
                # Whether answers give both values changes with it (RAG-062).
                await content_changed(s, ctx.institution_id, bot_id)
                await BotService._audit(s, ctx, f"conflict.{status}", conflict_public_id, {"was": current}, ip_hash)
            row = (
                await s.execute(_query(ctx.institution_id, bot_id).where(*mine).execution_options(populate_existing=True))
            ).one_or_none()
            if row is None:
                # Left search after the check (a writer that does not lock the bot): inside the
                # session, so the decision rolls back with the 404.
                raise _not_found()
        return _view(row)
