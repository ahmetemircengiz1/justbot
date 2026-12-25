"""The pipeline system wired from the environment's settings, as the API wires the chat
(app/main.py `_build_chat`), without the quota meter and the rate limits: an evaluation run
has its own budget (the runner's) and must not spend a tenant's monthly tokens.

Fake providers when `PROVIDER_MODE=fake`; Gemini and the reranker service when `real`.
Nothing here runs on import: `wire` is called on the run's first question.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from typing import Any

from sqlalchemy import and_, func, or_, select

from app.config import Settings
from app.db import create_database, tenant_session
from app.models import Bot, BotCollection, Chunk, Document, DocumentVersion, Institution
from app.providers import build_embedding, build_llm, build_providers, build_reranker
from app.services import http
from app.services.content.bots import BotSettings
from app.services.content.ingest import strategy_of
from app.services.guard.attacks import AttackCorpus, load_attacks
from app.services.rag.orchestrator import BotProfile, OrchestratorSettings, orchestrator_settings
from app.services.rag.retrieval import HybridSearcher, SearchSettings, search_settings

from eval import levels as doe
from eval.pipeline import PipelineSystem, embedding_tokens, watched
from eval.run import Estimate, Prices, RunError

logger = logging.getLogger(__name__)


# The chat's per-minute embedding limits share one provider quota among many askers; a run asks
# one question after another from a single process, so its limit is the provider's own (a 429 is
# an outage and stops the run).
EVAL_EMBEDDINGS_PER_MINUTE = 1_000_000


def eval_search_settings(settings: Settings) -> SearchSettings:
    return dataclasses.replace(
        search_settings(settings),
        query_embeddings_per_minute=EVAL_EMBEDDINGS_PER_MINUTE,
        query_embeddings_per_bot_per_minute=EVAL_EMBEDDINGS_PER_MINUTE,
    )


def paid_embeddings(embedding: Any, prices: Prices | None, estimate: Estimate | None) -> None:
    """A paid embedding provider runs only priced and estimated: its tokens are in each answer's
    cost, and the guard's attack corpus, embedded once before the first question, is in the
    estimate's setup, so the budget the person confirmed covers both."""
    if embedding is None or embedding.free:
        return
    if prices is None or prices.embedding_usd_per_mtok is None:
        raise RunError("the embedding provider is paid: set prices.embedding_usd_per_mtok")
    corpus = embedding_tokens(load_attacks())
    if estimate is None or estimate.embedding_tokens <= 0 or estimate.setup_embedding_tokens < corpus:
        raise RunError(
            "the embedding provider is paid: set estimate.embedding_tokens (per question) and "
            f"estimate.setup_embedding_tokens (at least {corpus}, the guard's attack corpus)"
        )


@dataclasses.dataclass
class _Loaded:
    bots: dict[str, BotProfile]
    articles: dict[str, frozenset[str]]
    languages: dict[str, tuple[str, ...]]
    windows: dict[uuid.UUID, tuple[str, ...]] = dataclasses.field(default_factory=dict)


async def _contents(s: Any, bot_id: uuid.UUID) -> frozenset[tuple[str, str]]:
    """The bot's documents as (title, sha256 of the current file): a twin holds the same."""
    rows = await s.execute(
        select(Document.title, DocumentVersion.sha256)
        .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .where(Document.bot_id == bot_id)
    )
    return frozenset((title, sha) for title, sha in rows.all())


async def _windows(s: Any, bot_id: uuid.UUID) -> dict[uuid.UUID, tuple[str, ...]]:
    """A fixed-chunked bot's active chunks and the articles each one holds (`attrs.articles`)."""
    rows = await s.execute(select(Chunk.id, Chunk.attrs).where(Chunk.bot_id == bot_id, Chunk.is_active.is_(True)))
    found: dict[uuid.UUID, tuple[str, ...]] = {}
    for chunk_id, attrs in rows.all():
        articles = attrs.get("articles") if isinstance(attrs, dict) else None
        if isinstance(articles, list):
            found[chunk_id] = tuple(str(a) for a in articles if isinstance(a, str))
    return found


@dataclasses.dataclass(frozen=True)
class _Held:
    """What a bot's chunks of its current files name: the titles with any chunk, the (title,
    article) pairs (a structured chunk's `article_no`, a window's `attrs.articles`) and the
    chunk kinds; all of them (ingested) and those search can find now (`found_*`, the rule of
    retrieval's `_searchable`); and how many wait for the injection review or were rejected."""

    titles: frozenset[str]
    pairs: frozenset[tuple[str, str]]
    kinds: frozenset[str]
    found_titles: frozenset[str]
    found_pairs: frozenset[tuple[str, str]]
    pending: int  # waiting for the injection review
    rejected: int  # rejected in it (final: never approved for a run)


async def _held(s: Any, bot_id: uuid.UUID) -> _Held:
    searchable = and_(
        Chunk.is_active.is_(True),
        or_(Chunk.pinned.is_(True), Chunk.expires_at.is_(None), Chunk.expires_at > func.now()),
    )
    rows = await s.execute(
        select(Document.title, Chunk.article_no, Chunk.attrs, Chunk.review_status, searchable.label("found"))
        .join(Document, Document.current_version_id == Chunk.document_version_id)
        .where(Chunk.bot_id == bot_id, Document.bot_id == bot_id)
    )
    titles: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    kinds: set[str] = set()
    found_titles: set[str] = set()
    found_pairs: set[tuple[str, str]] = set()
    pending = rejected = 0
    for title, article_no, attrs, review, found in rows.all():
        attrs = attrs if isinstance(attrs, dict) else {}
        named = {str(article_no)} if article_no is not None else set()
        listed = attrs.get("articles")
        if isinstance(listed, list):
            named.update(str(a) for a in listed if isinstance(a, str))
        titles.add(title)
        kinds.add(str(attrs.get("kind")))
        pairs.update((title, a) for a in named)
        pending += review == "pending"
        rejected += review == "rejected"
        if found:
            found_titles.add(title)
            found_pairs.update((title, a) for a in named)
    return _Held(
        frozenset(titles), frozenset(pairs), frozenset(kinds), frozenset(found_titles), frozenset(found_pairs), pending, rejected
    )


async def _collections(s: Any, bot_id: uuid.UUID) -> frozenset[uuid.UUID]:
    rows = await s.execute(select(BotCollection.collection_id).where(BotCollection.bot_id == bot_id))
    return frozenset(rows.scalars())


async def _check_twin(s: Any, slug: str, original: Any, twin: Any) -> None:
    """A twin answers for A -1 only when the two levels differ in the chunking alone: the same
    files and collections; the twin fully ingested as windows naming the original's articles
    (a window from before windows recorded their articles would never match a golden label);
    nothing in the injection review on either side, waiting or rejected (a window covers other
    text than an article chunk, so the scanner may flag one and not the other; which text is out
    of search would then differ by level, and no comparison of articles can tell); and search
    finding the same documents and articles in both now (source status, expiry).

    A rejection is final and is never approved for a run. The way on is a new version of the
    document without the injected text, uploaded to both bots: the rejected chunks then leave the
    current files. Deleting the document would take it from a live bot's users and from what the
    golden set can find; copies under other slugs are not the bots the golden set asks."""
    twin_settings = twin.settings if isinstance(twin.settings, dict) else {}
    if twin.status != "draft" or strategy_of(twin_settings) != doe.FIXED:
        raise RunError(f"the twin of {slug!r} must be a draft bot chunked fixed")
    if await _contents(s, twin.id) != await _contents(s, original.id):
        raise RunError(f"the twin of {slug!r} does not hold the same files")
    if await _collections(s, twin.id) != await _collections(s, original.id):
        # Retrieval searches the answering bot's collections (ING-111): the twin's must be the same.
        raise RunError(f"the twin of {slug!r} does not have the same collections turned on")
    held, copy = await _held(s, original.id), await _held(s, twin.id)
    if copy.titles != held.titles:
        raise RunError(f"the twin of {slug!r} has not ingested the same documents (yet)")
    if copy.kinds - {"window"}:
        raise RunError(f"the twin of {slug!r} holds chunks that are not fixed windows: ingest it again")
    if copy.pairs != held.pairs:
        raise RunError(f"the twin of {slug!r} does not name the original's articles: ingest it again")
    if held.pending or copy.pending:
        raise RunError(
            f"{slug!r} or its twin has chunks waiting for the injection review ({held.pending} and {copy.pending}): review them first"
        )
    if held.rejected or copy.rejected:
        raise RunError(
            f"{slug!r} or its twin has chunks rejected in the injection review ({held.rejected} and "
            f"{copy.rejected}): never approve them for a run; upload a version of the document without the "
            "injected text to both bots (do not delete it from a live bot)"
        )
    if copy.found_titles != held.found_titles or copy.found_pairs != held.found_pairs:
        raise RunError(f"search finds other documents or articles in {slug!r} and its twin (source status, expiry)")


async def _bots(db: Any, institution_id: uuid.UUID, run: doe.Levels | None = None) -> _Loaded:
    """The institution's bots by slug, and the article numbers each bot's active chunks have.
    Everything is read in the institution's own scope (RLS): the run needs no wider role.

    A DOE run (`run`) asks each bot at its levels: with A at -1 through the bot's twin (a draft
    bot whose settings name it in `eval_twin_of`, chunked fixed, holding the same files), with A
    at +1 the bot itself, chunked by article; a bot that cannot take the level is not loaded, so
    a question to it stops the run. Its top_k is the run's. A twin answers with its own chunks
    (bot id, content version) and the original's everything else (name, settings, contact,
    languages): factor A changes the chunking alone."""
    async with tenant_session(db, institution_id) as s:
        row = (
            await s.execute(
                select(Institution.id, Institution.name, Institution.student_number_format).where(
                    Institution.id == institution_id
                )
            )
        ).one_or_none()
    if row is None:
        raise RunError(f"institution {institution_id} not found")
    async with tenant_session(db, row.id) as s:
        found = (
            await s.execute(
                select(
                    Bot.id, Bot.slug, Bot.name, Bot.settings, Bot.content_version, Bot.languages, Bot.status
                ).where(Bot.institution_id == row.id)
            )
        ).all()
        asked: dict[str, tuple[Any, Any]] = {}  # slug -> (the bot, the row whose chunks answer)
        twins: dict[str, list[Any]] = {}
        for bot in found:
            settings = bot.settings if isinstance(bot.settings, dict) else {}
            if isinstance(settings.get(doe.TWIN_SETTING), str):
                twins.setdefault(settings[doe.TWIN_SETTING], []).append(bot)
        for bot in found:
            settings = bot.settings if isinstance(bot.settings, dict) else {}
            if run is None:
                asked[bot.slug] = (bot, bot)
            elif doe.TWIN_SETTING in settings or strategy_of(settings) != doe.STRUCTURED:
                continue  # a twin, or a bot that is not chunked by article: neither is a level
            elif not run.twin:
                asked[bot.slug] = (bot, bot)
            else:
                candidates = twins.get(bot.slug, [])
                if len(candidates) != 1:
                    logger.warning("doe_twin_missing bot=%s twins=%d", bot.slug, len(candidates))
                    continue
                await _check_twin(s, bot.slug, bot, candidates[0])
                asked[bot.slug] = (bot, candidates[0])
        loaded = _Loaded({}, {}, {})
        for slug, (bot, chunks) in asked.items():
            settings = bot.settings if isinstance(bot.settings, dict) else {}
            if run is not None:
                settings = run.bot_settings(settings)
            offered = [code for code in (bot.languages or []) if code in ("tr", "en")] or ["tr"]
            loaded.languages[slug] = tuple(offered)
            loaded.bots[slug] = BotProfile(
                institution_id=row.id,
                bot_id=chunks.id,
                institution_name=row.name,
                bot_name=bot.name,
                contact_info=BotSettings.from_json(dict(settings)).contact_info,
                content_version=chunks.content_version,
                settings=settings,
                default_language=offered[0],  # type: ignore[arg-type]
                student_number_format=row.student_number_format,
            )
            numbers = (
                await s.execute(
                    select(Chunk.article_no)
                    .where(Chunk.bot_id == chunks.id, Chunk.is_active.is_(True), Chunk.article_no.is_not(None))
                    .distinct()
                )
            ).scalars()
            known = {str(n) for n in numbers}
            if run is not None and run.twin:
                windows = await _windows(s, chunks.id)
                loaded.windows.update(windows)
                known.update(article for found_in in windows.values() for article in found_in)
            loaded.articles[slug] = frozenset(known)
    if not loaded.bots:
        raise RunError(f"institution {institution_id} has no bots" + (" at the run's levels" if run else ""))
    return loaded


async def wire(
    institution: uuid.UUID,
    attack_bot: str | None,
    parameters: dict[str, object],
    *,
    settings: Settings | None = None,
    db: Any = None,
    prices: Prices | None = None,
    estimate: Estimate | None = None,
) -> tuple[PipelineSystem, Callable[[], Awaitable[None]]]:
    """The system and the callable that closes what it opened. `settings` and `db` are the
    environment's and a new pool unless given (a test passes its own; a given pool stays open)."""
    settings = settings if settings is not None else Settings()
    run = doe.parse(parameters)
    resources = AsyncExitStack()
    try:
        providers = build_providers(settings)
        # The process-wide outbound client: closed here only if this call started it.
        if http._client is None:
            await http.start_client(
                settings.outbound_allowed_hosts, settings.outbound_timeout_seconds, settings.outbound_max_response_bytes
            )
            resources.push_async_callback(http.close_client)
        llm, embedding = build_llm(settings, providers), build_embedding(settings, providers)
        if llm is None:
            raise RunError("no LLM provider: set PROVIDER_MODE (fake, or real with GEMINI_API_KEY)")
        if embedding is None:
            # Without an embedding the semantic guard cannot run: the chat would then send every
            # question down the safe pipeline. A measurement of anything else measures nothing real.
            raise RunError("no embedding provider: the semantic input guard cannot run")
        embedding = watched(embedding)
        paid_embeddings(embedding, prices, estimate)  # before the corpus is embedded
        # Factor C at -1: no reranker at all (the fusion order), so none is opened either.
        reranker = build_reranker(settings, providers) if run is None or run.rerank else None
        if hasattr(reranker, "aclose"):
            resources.push_async_callback(reranker.aclose)
        if run is not None and run.rerank and reranker is None:
            raise RunError("doe_c is +1 but no reranker is configured (RERANKER_URL)")
        if db is None:
            db = create_database(settings.database_url(), pool_size=2, max_overflow=2, application_name="justbot-eval")
            resources.push_async_callback(db.dispose)
        loaded = await _bots(db, institution, run)
        try:
            corpus = await AttackCorpus.build(
                embedding, threshold=settings.guard_attack_threshold, near=settings.guard_attack_near
            )
        except Exception as exc:  # the API runs on the safe pipeline then; a run would measure that
            raise RunError(f"the guard's attack corpus could not be built ({exc.__class__.__name__})") from None
        config = orchestrator_settings(settings)
        search = eval_search_settings(settings)
        if run is not None:
            search = run.search(search)
        system = PipelineSystem(
            bots=loaded.bots,
            articles=loaded.articles,
            attack_bot=attack_bot,
            languages=loaded.languages,
            searcher=HybridSearcher(db, embedding, search),
            llm=llm,
            db=db,
            settings=settings,
            embedding=embedding,
            reranker=reranker,
            attack_corpus=corpus,
            # Never the tenant's answer cache: no evaluation answer may be served to a user.
            config=OrchestratorSettings(
                **{
                    **config.__dict__,
                    "cache_enabled": False,
                    **({"answer_prompt_version": run.prompt_version} if run is not None else {}),
                }
            ),
            parameters=parameters,
            windows=loaded.windows,
        )
    except BaseException:
        await resources.aclose()
        raise
    return system, resources.aclose
