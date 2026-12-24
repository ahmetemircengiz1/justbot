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

from sqlalchemy import select

from app.config import Settings
from app.db import create_database, tenant_session
from app.models import Bot, Chunk, Institution
from app.providers import build_embedding, build_llm, build_providers, build_reranker
from app.services import http
from app.services.content.bots import BotSettings
from app.services.guard.attacks import AttackCorpus, load_attacks
from app.services.rag.orchestrator import BotProfile, OrchestratorSettings, orchestrator_settings
from app.services.rag.retrieval import HybridSearcher, SearchSettings, search_settings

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


async def _bots(
    db: Any, institution_id: uuid.UUID
) -> tuple[dict[str, BotProfile], dict[str, frozenset[str]], dict[str, tuple[str, ...]]]:
    """The institution's bots by slug, and the article numbers each bot's active chunks have.
    Everything is read in the institution's own scope (RLS): the run needs no wider role."""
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
    bots: dict[str, BotProfile] = {}
    articles: dict[str, frozenset[str]] = {}
    languages: dict[str, tuple[str, ...]] = {}
    async with tenant_session(db, row.id) as s:
        found = (
            await s.execute(
                select(Bot.id, Bot.slug, Bot.name, Bot.settings, Bot.content_version, Bot.languages).where(
                    Bot.institution_id == row.id
                )
            )
        ).all()
        for bot in found:
            settings = bot.settings if isinstance(bot.settings, dict) else {}
            offered = [code for code in (bot.languages or []) if code in ("tr", "en")] or ["tr"]
            languages[bot.slug] = tuple(offered)
            bots[bot.slug] = BotProfile(
                institution_id=row.id,
                bot_id=bot.id,
                institution_name=row.name,
                bot_name=bot.name,
                contact_info=BotSettings.from_json(dict(settings)).contact_info,
                content_version=bot.content_version,
                settings=settings,
                default_language=offered[0],  # type: ignore[arg-type]
                student_number_format=row.student_number_format,
            )
            numbers = (
                await s.execute(
                    select(Chunk.article_no)
                    .where(Chunk.bot_id == bot.id, Chunk.is_active.is_(True), Chunk.article_no.is_not(None))
                    .distinct()
                )
            ).scalars()
            articles[bot.slug] = frozenset(str(n) for n in numbers)
    if not bots:
        raise RunError(f"institution {institution_id} has no bots")
    return bots, articles, languages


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
        reranker = build_reranker(settings, providers)
        if hasattr(reranker, "aclose"):
            resources.push_async_callback(reranker.aclose)
        if db is None:
            db = create_database(settings.database_url(), pool_size=2, max_overflow=2, application_name="justbot-eval")
            resources.push_async_callback(db.dispose)
        bots, articles, languages = await _bots(db, institution)
        try:
            corpus = await AttackCorpus.build(
                embedding, threshold=settings.guard_attack_threshold, near=settings.guard_attack_near
            )
        except Exception as exc:  # the API runs on the safe pipeline then; a run would measure that
            raise RunError(f"the guard's attack corpus could not be built ({exc.__class__.__name__})") from None
        config = orchestrator_settings(settings)
        system = PipelineSystem(
            bots=bots,
            articles=articles,
            attack_bot=attack_bot,
            languages=languages,
            searcher=HybridSearcher(db, embedding, eval_search_settings(settings)),
            llm=llm,
            db=db,
            settings=settings,
            embedding=embedding,
            reranker=reranker,
            attack_corpus=corpus,
            # Never the tenant's answer cache: no evaluation answer may be served to a user.
            config=OrchestratorSettings(**{**config.__dict__, "cache_enabled": False}),
            parameters=parameters,
        )
    except BaseException:
        await resources.aclose()
        raise
    return system, resources.aclose
