"""Hybrid search over a bot's searchable chunks (RAG-030...RAG-034).

Three arms: the vector arm on one tenant session, the two text arms after each
other on a second one (at most two pooled connections per search, then one for
the final read). Every query names the institution and the bot explicitly on
top of RLS (RAG-033):

1. vector: the question's `RETRIEVAL_QUERY` embedding against the HNSW index;
2. Turkish full text over `tsv` (stemmed);
3. folded full text over `tsv_folded`, where each question lexeme missing from
   the bot's vocabulary gets its two nearest vocabulary terms by trigram
   similarity as alternatives (typo tolerance, RAG-031); the original stays.

The text arms take the question's lexemes from Postgres itself, with the parser
and configuration that built the passage's vector (`to_tsvector`), so emails,
hosts, dates and "2024-2025" split exactly as in the passage. Question words
("ne", "what") are dropped, the lexemes are ORed (`tsquery_text`) and ranked by
`ts_rank_cd`.

Reciprocal Rank Fusion (k = 60) merges the arms; a chunk counts once. The
question embedding is fetched before any database session opens, so no
connection waits on the provider. If the provider is down, search goes on with
the two text arms and says so (`embedding_unavailable`, Spec 03 §13); a failing
vector query does the same (`vector_unavailable`), and so does a failing text
arm (`text_unavailable`, `folded_unavailable`). Only when every arm fails does
the search raise. The vector arm compares only chunks embedded by the same
model (ING-052).

Platform collections (ING-111) are not searched yet: no bot can open one until
the collections arrive (M10); decision record 2026-12-13-hibrit-arama.

The query text reaches the database only as bound parameters, and every lexeme
enters the tsquery quoted, so a question cannot use text search syntax.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import EllipsisType

from sqlalchemy import and_, case, cast, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Database, tenant_session
from app.ids import PLATFORM_INSTITUTION_ID
from app.models import BotCollection, Chunk, Collection, Document, DocumentVersion
from app.providers.base import ProviderError
from app.providers.embedding import EmbeddingProvider, EmbeddingTask
from app.services.content.embedding import TokenBucket, embedding_label
from app.errors import ProblemError
from app.services.rag.query import PreparedQuery, is_number, stopwords_for
from app.services.text.normalize import fold

logger = logging.getLogger(__name__)

TYPO_ALTERNATIVES = 2
MIN_TYPO_TERM = 3
MAX_TYPO_TERMS = 8
MAX_LEXEMES = 32


MAX_BOT_BUDGETS = 10_000
ACTIVE_WINDOW_SECONDS = 60.0  # a bot that asked within this window keeps the reserve held for it
PGVECTOR_DATA_EXCEPTION = "22000"  # pgvector raises its vector errors as data_exception

@dataclass(frozen=True)
class SearchSettings:
    """Starting values of Spec 03 §4; `search_settings(settings)` reads them from the config."""

    arm_limit: int = 40
    fused_limit: int = 20
    rrf_k: int = 60
    ef_search: int = 80
    typo_similarity: float = 0.45
    query_embeddings_per_minute: int = 120
    # A bot within this share takes from the process budget freely; past it, only while the
    # process budget stays above its reserve (half). A lone busy bot can use the spare budget, and
    # one flooded bot cannot drain the reserve the others answer from (RAG-050 search-only).
    query_embeddings_per_bot_per_minute: int = 30
    embedding_timeout_ms: int = 1000
    # The text arms, both on in the product. A DOE run (Spec 06 section 8, EVL-064) turns them
    # off: factor B's low level is the vector arm alone, factor E's the plain text arm without
    # folding and typo tolerance.
    text_arm: bool = True
    folded_arm: bool = True


def search_settings(settings) -> SearchSettings:
    return SearchSettings(
        arm_limit=settings.search_arm_limit,
        fused_limit=settings.search_fused_limit,
        rrf_k=settings.search_rrf_k,
        ef_search=settings.search_ef_search,
        typo_similarity=settings.search_typo_similarity,
        query_embeddings_per_minute=settings.search_query_embeddings_per_minute,
        # A share above the process budget means "no share limit": clamped, never a boot error.
        query_embeddings_per_bot_per_minute=min(
            settings.search_query_embeddings_per_bot_per_minute, settings.search_query_embeddings_per_minute
        ),
        embedding_timeout_ms=settings.search_embedding_timeout_ms,
    )


@dataclass(frozen=True)
class Candidate:
    chunk_id: uuid.UUID
    score: float  # RRF score
    ranks: dict[str, int]  # arm -> 1-based rank
    similarity: float | None  # cosine similarity of the vector arm, when it found the chunk
    text: str
    context_header: str
    heading_path: tuple[str, ...]
    article_no: str | None
    page_from: int | None
    page_to: int | None
    tier: int
    published_at: datetime | None
    document_public_id: str
    document_title: str
    external_url: str | None
    is_announcement: bool
    # When the chunk leaves search (an unpinned announcement's end): an answer citing it must
    # not outlive it in the cache (RAG-072).
    expires_at: datetime | None = None


@dataclass
class SearchResult:
    candidates: list[Candidate]
    flags: list[str] = field(default_factory=list)
    corrections: dict[str, list[str]] = field(default_factory=dict)
    timings_ms: dict[str, int] = field(default_factory=dict)


def bot_chunks(institution_id: uuid.UUID, bot_id: uuid.UUID):
    """The bot's own chunks and those of the platform collections it turned on (ING-111)."""
    turned_on = (
        select(BotCollection.collection_id)
        .join(Collection, Collection.id == BotCollection.collection_id)
        .where(
            BotCollection.institution_id == institution_id,
            BotCollection.bot_id == bot_id,
            Collection.status == "active",
        )
    )
    return or_(
        and_(Chunk.institution_id == institution_id, Chunk.bot_id == bot_id),
        and_(Chunk.institution_id == PLATFORM_INSTITUTION_ID, Chunk.collection_id.in_(turned_on)),
    )


def _searchable(institution_id: uuid.UUID, bot_id: uuid.UUID):
    """Searchable now: active, not an expired unpinned announcement, of this bot (RAG-033)."""
    return and_(
        bot_chunks(institution_id, bot_id),
        Chunk.is_active.is_(True),
        or_(Chunk.pinned.is_(True), Chunk.expires_at.is_(None), Chunk.expires_at > func.now()),
    )


def rrf(arms: dict[str, Sequence[uuid.UUID]], *, k: int = 60) -> list[tuple[uuid.UUID, float, dict[str, int]]]:
    """Reciprocal Rank Fusion; ties go to the better best rank, then the id (deterministic)."""
    scores: dict[uuid.UUID, float] = {}
    ranks: dict[uuid.UUID, dict[str, int]] = {}
    for arm, ids in arms.items():
        for rank, chunk_id in enumerate(dict.fromkeys(ids), 1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
            ranks.setdefault(chunk_id, {})[arm] = rank
    return sorted(
        ((chunk_id, scores[chunk_id], ranks[chunk_id]) for chunk_id in scores),
        key=lambda item: (-item[1], min(item[2].values()), str(item[0])),
    )


def tsquery_text(lexemes: Sequence[str], alternatives: dict[str, list[str]] | None = None) -> str:
    """A tsquery literal ORing the lexemes (with each one's typo alternatives): a chunk matching
    any of them is a candidate and `ts_rank_cd` puts the ones matching more first. AND would drop
    a passage for one question word it lacks; measured in the decision record
    2026-12-13-hibrit-arama. Every lexeme is quoted, so none can act as an operator ("-2025")."""
    alternatives = alternatives or {}
    items = dict.fromkeys(x for lexeme in lexemes for x in [lexeme, *alternatives.get(lexeme, [])] if x)
    return " | ".join("'" + x.replace("\\", "\\\\").replace("'", "''") + "'" for x in items)


def content_words(words: Sequence[str], language: str = "tr") -> list[str]:
    """The words without question words ("ne", "nasil", "the"), which match most chunks and
    would crowd the arm's 40 places; all of them when nothing else is left."""
    stop = stopwords_for(language)
    kept = [w for w in words if fold(w) not in stop]
    return kept or list(words)


async def lexemes(s: AsyncSession, config: str, question: str) -> list[str]:
    """The question's lexemes as `to_tsvector(config, ...)` makes them, in question order."""
    rows = await s.execute(
        text(
            "SELECT lexeme FROM unnest(to_tsvector(CAST(:config AS regconfig), :question))"
            " ORDER BY positions[1] LIMIT :n"
        ),
        {"config": config, "question": question, "n": MAX_LEXEMES},
    )
    return list(rows.scalars())


class HybridSearcher:
    """One searcher per process (the orchestrator keeps it in app state): its bucket is the
    process's budget of question embeddings, apart from the ingestion worker's (ING-051).

    Precondition (SEC-030): the prepared question is already masked; its text goes to the
    embedding provider as it is."""

    def __init__(self, db: Database, embedding: EmbeddingProvider | None, config: SearchSettings | None = None) -> None:
        self._db = db
        self._embedding = embedding
        self._config = config or SearchSettings()
        per_minute = self._config.query_embeddings_per_minute
        self._budget = TokenBucket(per_minute / 60, per_minute)
        self._reserve = per_minute / 2  # held back for bots still within their share
        self._bot_budgets: OrderedDict[uuid.UUID, TokenBucket] = OrderedDict()  # least recently used first
        self._bot_seen: dict[uuid.UUID, float] = {}  # monotonic time of each bot's last question
        self._monotonic = time.monotonic

    @property
    def config(self) -> SearchSettings:
        return self._config

    async def question_vector(self, bot_id: uuid.UUID, query: PreparedQuery) -> tuple[list[float] | None, list[str]]:
        """The question's embedding under the same budget as a search, with its flags: the
        orchestrator embeds once for the cache and the search (Spec 03 section 8)."""
        holder = SearchResult(candidates=[])
        vector = await self._query_vector(bot_id, query, holder)
        return vector, holder.flags

    async def search(
        self,
        institution_id: uuid.UUID,
        bot_id: uuid.UUID,
        query: PreparedQuery,
        *,
        vector: list[float] | None | EllipsisType = ...,
    ) -> SearchResult:
        """With `vector` given (from `question_vector`; None = no embedding), the question is not
        embedded again."""
        config = self._config
        result = SearchResult(candidates=[])
        started = time.perf_counter()
        arms: dict[str, list[uuid.UUID]] = {}
        query_vector: list[list[float]] = []  # set once the embedding answered
        given = vector

        failures: list[BaseException] = []

        def failed(arm: str, error: Exception) -> None:
            # One arm down leaves the others answering (Spec 03 section 13).
            logger.warning("search_arm_failed arm=%s error=%s", arm, type(error).__name__)
            result.flags.append(f"{arm}_unavailable")
            failures.append(error)

        async def vector_arm() -> None:
            # The embedding call runs beside the text arms and holds no connection while it waits.
            if given is ...:
                vector = await self._query_vector(bot_id, query, result)
                result.timings_ms["query_embedding"] = _ms(started)
            else:
                vector = given
            if vector is None:
                return
            query_vector.append(vector)
            try:
                rows = await self._vector(institution_id, bot_id, vector)
            except Exception as error:
                failed("vector", error)
                return
            arms["vector"] = [row[0] for row in rows]

        text_on = [arm for arm, on in (("text", config.text_arm), ("folded", config.folded_arm)) if on]

        async def text_arms() -> None:
            # Both text arms on one connection, each behind a savepoint: a search holds at most
            # two pooled connections at a time.
            if not text_on:
                return
            try:
                async with tenant_session(self._db, institution_id) as s:
                    if config.text_arm:
                        try:
                            async with s.begin_nested():
                                arms["text"] = await self._text(s, institution_id, bot_id, query)
                        except Exception as error:
                            failed("text", error)
                    if config.folded_arm:
                        try:
                            async with s.begin_nested():
                                arms["folded"], result.corrections = await self._folded(s, institution_id, bot_id, query)
                        except Exception as error:
                            failed("folded", error)
            except Exception as error:  # the connection itself (pool timeout, lost connection, commit)
                for arm in text_on:
                    if f"{arm}_unavailable" not in result.flags:
                        arms.pop(arm, None)
                        failed(arm, error)

        await asyncio.gather(text_arms(), vector_arm())
        if not arms:  # nothing answered: an outage, not an empty result (Spec 03 section 13)
            # With the text arms off (a DOE run), a missing embedding leaves no arm and no error.
            raise ProblemError(503, "search_unavailable") from (failures[0] if failures else None)
        result.timings_ms["search"] = _ms(started)

        fused = rrf(arms, k=config.rrf_k)[: config.fused_limit]
        started = time.perf_counter()
        ids = [chunk_id for chunk_id, _, _ in fused]
        try:
            try:
                details = await self._details(institution_id, bot_id, ids, query_vector[0] if query_vector else None)
            except DataError as error:
                # Only pgvector's own refusal of the vector (SQLSTATE 22000, e.g. "different vector
                # dimensions", as the vector arm saw): the rows still answer, without similarities.
                # Any other error, connection and pool ones included, fails once, as an outage.
                code = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
                if not query_vector or code != PGVECTOR_DATA_EXCEPTION:
                    raise
                logger.warning("search_similarity_failed error=%s", type(error).__name__)
                result.flags.append("similarity_unavailable")
                details = await self._details(institution_id, bot_id, ids, None)
        except Exception as error:  # the final read is not optional: an outage
            logger.warning("search_hydrate_failed error=%s", type(error).__name__)
            raise ProblemError(503, "search_unavailable") from error
        result.timings_ms["hydrate"] = _ms(started)
        for chunk_id, score, ranks in fused:
            row = details.get(chunk_id)
            if row is None:  # removed between the arms and now
                continue
            result.candidates.append(
                Candidate(
                    chunk_id=chunk_id,
                    score=score,
                    ranks=ranks,
                    similarity=float(row.similarity) if row.similarity is not None else None,
                    text=row.text,
                    context_header=row.context_header,
                    heading_path=tuple(row.heading_path or ()),
                    article_no=row.article_no,
                    page_from=row.page_from,
                    page_to=row.page_to,
                    tier=row.tier,
                    published_at=row.published_at,
                    document_public_id=row.document_public_id,
                    document_title=row.title,
                    external_url=row.external_url,
                    is_announcement=row.is_announcement,
                    expires_at=row.expires_at,
                )
            )
        return result

    # --- arms -----------------------------------------------------------------------------------

    def _bot_budget(self, bot_id: uuid.UUID) -> TokenBucket:
        bucket = self._bot_budgets.pop(bot_id, None)
        if bucket is None:
            per_minute = self._config.query_embeddings_per_bot_per_minute
            bucket = TokenBucket(per_minute / 60, per_minute)
            if len(self._bot_budgets) >= MAX_BOT_BUDGETS:  # bounded memory: forget the idlest bot
                idlest, _ = self._bot_budgets.popitem(last=False)
                self._bot_seen.pop(idlest, None)
        self._bot_budgets[bot_id] = bucket
        self._bot_seen[bot_id] = self._monotonic()
        return bucket

    def _another_bot_active(self, bot_id: uuid.UUID) -> bool:
        """Did any other bot ask within the last minute? The table is in recency order, so the
        most recent other bot is the only one to look at."""
        for other in reversed(self._bot_budgets):
            if other != bot_id:
                return self._monotonic() - self._bot_seen.get(other, float("-inf")) < ACTIVE_WINDOW_SECONDS
        return False

    async def _query_vector(self, bot_id: uuid.UUID, query: PreparedQuery, result: SearchResult) -> list[float] | None:
        if self._embedding is None:
            result.flags.append("embedding_unavailable")
            return None
        # Within its share a bot takes from the process budget; past it, only above the reserve,
        # and only while another bot is active (a lone busy bot may use the whole budget). Over
        # budget, the text arms answer at once (no queue).
        share = self._bot_budget(bot_id)
        within_share = share.try_take(1)
        hold_reserve = not within_share and self._another_bot_active(bot_id)
        if not self._budget.try_take(1, keep=self._reserve if hold_reserve else 0.0):
            if within_share:
                share.give_back(1)  # no vector, no share spent
            logger.warning("query_embedding_rate_limited")
            result.flags.append("embedding_rate_limited")
            return None
        try:
            # A slow provider must not hold the question: past the cap the text arms answer alone.
            [vector] = await asyncio.wait_for(
                self._embedding.embed([query.text], EmbeddingTask.QUERY), self._config.embedding_timeout_ms / 1000
            )
        except ProviderError as error:
            logger.warning("query_embedding_failed kind=%s", error.kind)
            result.flags.append("embedding_unavailable")
            return None
        except Exception as error:  # a transport error or timeout outside the port's mapping
            logger.warning("query_embedding_failed error=%s", type(error).__name__)
            result.flags.append("embedding_unavailable")
            return None
        return list(vector)

    async def _vector(self, institution_id: uuid.UUID, bot_id: uuid.UUID, vector: list[float]):
        distance = Chunk.embedding.cosine_distance(vector)
        nearest = (
            select(Chunk.id, distance.label("distance"))
            .where(
                _searchable(institution_id, bot_id),
                Chunk.embedding.is_not(None),
                # Vectors of another model live in another space (ING-052): never compared.
                Chunk.embedding_model == embedding_label(self._embedding),
            )
            .order_by(distance)
            .limit(self._config.arm_limit)
            .subquery()
        )
        async with tenant_session(self._db, institution_id) as s:
            # A filtered HNSW scan may stop short of the limit; the iterative scan keeps going, and
            # the outer ORDER BY restores the exact order its relaxed mode may bend. Equal distances
            # are ordered by id, as the text arms are, so a tie ranks the same on every run (the
            # inner ORDER BY stays the distance alone: only that one is served by the index).
            await s.execute(
                text("SELECT set_config('hnsw.ef_search', :value, true)"), {"value": str(int(self._config.ef_search))}
            )
            await s.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
            return (await s.execute(select(nearest.c.id, nearest.c.distance).order_by(nearest.c.distance, nearest.c.id))).all()

    async def _text(
        self, s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID, query: PreparedQuery
    ) -> list[uuid.UUID]:
        # The text as typed: Postgres lowercases and stems it exactly as it did `tsv`, Turkish
        # letters included (a folded stem never matches the stems of `tsv`).
        found = content_words(await lexemes(s, "turkish", query.text), query.language)
        if not found:
            return []
        return await self._ranked(s, institution_id, bot_id, Chunk.tsv, cast(tsquery_text(found), TSQUERY))

    async def _folded(
        self, s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID, query: PreparedQuery
    ) -> tuple[list[uuid.UUID], dict[str, list[str]]]:
        found = content_words(await lexemes(s, "simple", query.folded), query.language)
        if not found:
            return [], {}
        corrections = await _corrections(
            s, institution_id, bot_id, found, self._config.typo_similarity, stopwords_for(query.language)
        )
        tsquery = cast(tsquery_text(found, corrections), TSQUERY)
        return await self._ranked(s, institution_id, bot_id, Chunk.tsv_folded, tsquery), corrections

    async def _ranked(
        self, s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID, column, tsquery
    ) -> list[uuid.UUID]:
        rank = func.ts_rank_cd(column, tsquery)
        statement = (
            select(Chunk.id)
            .where(_searchable(institution_id, bot_id), column.op("@@")(tsquery))
            .order_by(rank.desc(), Chunk.id)
            .limit(self._config.arm_limit)
        )
        return list((await s.execute(statement)).scalars())

    async def _details(
        self, institution_id: uuid.UUID, bot_id: uuid.UUID, ids: list[uuid.UUID], vector: list[float] | None
    ):
        """The fused candidates' rows. With a question vector, every candidate's exact similarity
        too, whichever arm found it (the answerability gate judges the LLM's context by it); None
        only without a vector or for a chunk embedded by another model (ING-052)."""
        if not ids:
            return {}
        if vector is None:
            similarity = literal(None).label("similarity")
        else:
            same_space = and_(Chunk.embedding.is_not(None), Chunk.embedding_model == embedding_label(self._embedding))
            similarity = case((same_space, 1.0 - Chunk.embedding.cosine_distance(vector)), else_=None).label("similarity")
        statement = (
            select(
                similarity,
                Chunk.id,
                Chunk.text,
                Chunk.context_header,
                Chunk.heading_path,
                Chunk.article_no,
                Chunk.page_from,
                Chunk.page_to,
                Chunk.tier,
                Chunk.published_at,
                case((Chunk.pinned.is_(True), None), else_=Chunk.expires_at).label("expires_at"),
                Document.public_id.label("document_public_id"),
                Document.title,
                Document.external_url,
                Document.is_announcement,
            )
            .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(_searchable(institution_id, bot_id), Chunk.id.in_(ids))
        )
        async with tenant_session(self._db, institution_id) as s:
            return {row.id: row for row in (await s.execute(statement)).all()}


async def _corrections(
    s: AsyncSession,
    institution_id: uuid.UUID,
    bot_id: uuid.UUID,
    terms: Sequence[str],
    similarity: float,
    stopwords: frozenset[str],
) -> dict[str, list[str]]:
    """For each question word the bot's vocabulary lacks, its nearest terms (RAG-031)."""
    # Question words ("nedir", "hangi") are rarely in a vocabulary and are no typos.
    candidates = [t for t in terms if len(t) >= MIN_TYPO_TERM and not is_number(t) and t not in stopwords]
    if not candidates:
        return {}
    known = set(
        (
            await s.execute(
                text(
                    "SELECT term_folded FROM bot_vocabulary"
                    " WHERE institution_id = :institution AND bot_id = :bot AND term_folded = ANY(:terms)"
                ),
                {"institution": institution_id, "bot": bot_id, "terms": candidates},
            )
        ).scalars()
    )
    unknown = [t for t in candidates if t not in known][:MAX_TYPO_TERMS]
    if not unknown:
        return {}
    # The % operator uses the trigram index with this threshold.
    await s.execute(text("SELECT set_config('pg_trgm.similarity_threshold', :value, true)"), {"value": str(float(similarity))})
    corrections: dict[str, list[str]] = {}
    for term in unknown:
        near = (
            await s.execute(
                text(
                    "SELECT term_folded FROM bot_vocabulary"
                    " WHERE institution_id = :institution AND bot_id = :bot AND term_folded % :term"
                    " ORDER BY similarity(term_folded, :term) DESC, frequency DESC, term_folded LIMIT :n"
                ),
                {"institution": institution_id, "bot": bot_id, "term": term, "n": TYPO_ALTERNATIVES},
            )
        ).scalars()
        found = list(near)
        if found:
            corrections[term] = found
    return corrections


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
