"""Task definitions: thin shells over `services/` (decision record 2026-12-07-is-kuyrugu-taskiq).

`justbot.run_job` carries only "look at job X of institution Y"; the `jobs` row
is the source of truth and the claim in `JobRunner` makes duplicate deliveries
harmless (decision record 2026-12-10-is-durumu-ve-kuyruk). The worker also runs
the recovery loop that re-enqueues jobs a crashed worker left behind.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import uuid
from datetime import timedelta

from redis.asyncio import Redis
from taskiq import TaskiqEvents, TaskiqState

from app.clock import system_clock
from app.config import Settings, get_settings
from app.db import Database, create_database
from app.providers import build_embedding, build_mailer, build_object_store, build_providers
from app.providers.base import ProviderError, ProviderErrorKind
from app.redis_client import create_redis
from app.services import http
from app.services.chat.dashboard import Prices
from app.services.chat.gaps import CLUSTER_EVERY, GapClusterer
from app.services.chat.retention import purge_expired as purge_conversations
from app.services.content.embedding import EmbeddingPipeline, policy_from
from app.services.content.ingest import IngestPipeline, mark_version_failed
from app.services.content.jobs import FailureHook, JobRunner, RunPolicy, StageHandler, recover_jobs
from app.services.content.parser_client import ParserClient
from app.services.content.storage import sweep_orphans
from app.services.content.vocabulary import REBUILD_EVERY as VOCABULARY_EVERY
from app.services.content.vocabulary import rebuild_stale
from app.services.crawl.domains import DNS_HOST, LOOK_EVERY, DomainVerifier, ProofLookup
from app.services.crawl.fetcher import Fetcher
from app.services.crawl.runner import CrawlRunner, HostPace
from app.services.crawl.targets import EXPIRE_EVERY, SCHEDULE_EVERY, expire_announcements, schedule_due
from app.services.limits.quota import MeteredEmbedding, QuotaMeter, QuotaSettings, TokenLedger
from app.services.limits.quota_notice import OwnerBudgetNotifier
from app.services.ops.cleanup import purge_finished_jobs, purge_identity
from app.services.ops.schedule import Job, Scheduler
from app.services.privacy.contract_end import purge_ended
from app.services.rag.cache import PURGE_BATCH, PURGE_EVERY
from app.services.rag.cache import purge_expired as purge_cache
from app.services.routing.profiles import REBUILD_EVERY as PROFILES_EVERY
from app.services.routing.profiles import ProfileBuilder
from app.services.usage.daily import USAGE_EVERY, UsageAggregator
from app.workers.broker import broker

logger = logging.getLogger(__name__)

# Stage handlers by (job kind, stage), built at worker start (`stage_handlers`). A kind
# without all of its stages fails with `internal`.
STAGE_HANDLERS: dict[tuple[str, str], StageHandler] = {}
ORPHAN_SWEEP_EVERY = timedelta(hours=6)
RETENTION_EVERY = timedelta(hours=1)
CLEANUP_EVERY = timedelta(days=1)
CLEANUP_LIMIT = timedelta(minutes=30)


class TaskiqJobQueue:
    """Enqueues `justbot.run_job`; used by the recovery loop here and by the API (#36)."""

    async def enqueue(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> None:
        await run_job.kiq(str(institution_id), str(job_id))


def parser_client(settings: Settings) -> ParserClient:
    """The one connection to the parser-sandbox for this worker process (ARC-010)."""
    return ParserClient(
        settings.parser_host,
        settings.parser_port,
        timeout_seconds=settings.parser_timeout_seconds,
        max_input_bytes=settings.parser_max_input_bytes,
        max_output_bytes=settings.parser_max_output_bytes,
    )


def quota_meter(settings: Settings, db: Database, redis: Redis) -> QuotaMeter:
    """The worker's meter on the ledger in `redis`; owners are told by mail when a mailer is set."""
    mailer = build_mailer(settings, build_providers(settings))
    quota = QuotaSettings.from_settings(settings)
    notifier = OwnerBudgetNotifier(db, mailer, quota.warn_percent) if mailer is not None else None
    return QuotaMeter(TokenLedger(redis), quota, system_clock, notifier)


def stage_handlers(
    settings: Settings, db: Database, meter: QuotaMeter | None = None
) -> tuple[dict[tuple[str, str], StageHandler], FailureHook]:
    """The ingest stages over this worker's object store, parser-sandbox and embedding
    provider, every embedding booked by `meter` (SEC-063). Without a store, an embedding
    provider or a meter (not configured) ingest jobs fail with `internal` instead of the
    worker refusing to start; the failure hook is there either way, so their versions are
    marked failed too."""
    on_failed = functools.partial(mark_version_failed, db)
    store = build_object_store(settings)
    embedding = build_embedding(settings, build_providers(settings))
    if store is None or embedding is None or meter is None:
        logger.warning(
            "ingest_unavailable store=%s embedding=%s ledger=%s", store is not None, embedding is not None, meter is not None
        )
        return dict(STAGE_HANDLERS), on_failed
    embedding = MeteredEmbedding(embedding, meter)
    pipeline = IngestPipeline(
        db,
        store,
        parser_client(settings),
        EmbeddingPipeline(embedding, policy_from(settings)),
        system_clock,
        max_input_bytes=settings.parser_max_input_bytes,
    )
    return {**STAGE_HANDLERS, **pipeline.handlers()}, on_failed


async def gate_handlers(
    settings: Settings, db: Database, meter: QuotaMeter | None, resources: list, redis: Redis | None = None
) -> dict:
    """The publish gate's stage (#131): the chat's pipeline as the API builds it, every call
    booked by `meter`. Without an LLM, an embedding or a meter the gate's jobs fail with
    `internal` (the stage is missing) instead of the worker refusing to start. Clients this opens
    are added to `resources` for shutdown."""
    from app.providers import build_llm, build_reranker
    from app.services.evaluation.asking import PipelineAsker
    from app.services.gate.runner import BudgetWatch, GateEvaluator
    from app.services.guard.attacks import AttackCorpus
    from app.services.limits.provider_rate import ProviderLimits, ProviderRateLimiter, RateLimitedLLM
    from app.services.limits.quota import MeteredLLM
    from app.services.platform.switches import PlatformSwitches, SwitchedLLM
    from app.services.rag.retrieval import HybridSearcher, search_settings

    providers = build_providers(settings)
    llm, embedding = build_llm(settings, providers), build_embedding(settings, providers)
    if llm is None or embedding is None or meter is None or redis is None:
        logger.warning(
            "gate_unavailable llm=%s embedding=%s ledger=%s redis=%s",
            llm is not None, embedding is not None, meter is not None, redis is not None,
        )
        return {}
    reranker = build_reranker(settings, providers)
    if hasattr(reranker, "aclose"):
        resources.append(reranker)
    threshold, near = settings.guard_attack_threshold, settings.guard_attack_near
    built: list[AttackCorpus] = []

    async def corpus() -> AttackCorpus:
        """Built on the first run that needs it and kept; a failed build is tried again on the next
        run, so a provider outage at boot does not fail every later run (each would read as
        degraded: the semantic check skipped)."""
        if not built:
            try:
                built.append(await AttackCorpus.build(embedding, threshold=threshold, near=near))
            except Exception as error:  # noqa: BLE001 - this run then fails as degraded
                logger.error("guard_corpus_unavailable error=%s", type(error).__name__)
                return AttackCorpus("unavailable", (), threshold, near)
        return built[0]

    # The platform's search-only switch (OPS-073) holds here too: no gate call reaches the LLM,
    # and it refuses outside the meter, so a refused call reserves and bills nothing.
    switches = PlatformSwitches(db, system_clock)
    # The provider's per-minute limits are the chat's too (OPS-042): the gate takes its place in
    # the same shared minute, after its budget; it waits for the next minute between its own
    # attempts (services/gate), never inside a call.
    limited = RateLimitedLLM(llm, ProviderRateLimiter(redis, ProviderLimits.llm(settings)))
    metered_llm = BudgetWatch(SwitchedLLM(MeteredLLM(limited, meter), switches.search_only))
    metered_embedding = BudgetWatch(MeteredEmbedding(embedding, meter))

    async def asker() -> PipelineAsker:
        attacks = await corpus()
        if attacks.label == "unavailable":  # every answer would be degraded: fail before paying
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, "attack-corpus", "not built")
        if await switches.search_only():  # every answer would be search-only: fail, never retry
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, "platform-switch", "search-only")
        return PipelineAsker(
            db=db,
            settings=settings,
            searcher=HybridSearcher(db, metered_embedding, search_settings(settings)),
            llm=metered_llm,
            embedding=metered_embedding,
            reranker=reranker,
            attack_corpus=attacks,
            clock=system_clock,
            search_only=switches.search_only,
        )

    return {("gate", "evaluating"): GateEvaluator(db, metered_llm, asker, system_clock)}


def run_policy(settings: Settings) -> RunPolicy:
    return RunPolicy(
        lease=timedelta(seconds=settings.job_lease_seconds),
        max_attempts=settings.job_max_attempts,
        retry_base=timedelta(seconds=settings.job_retry_base_seconds),
    )


@broker.task(task_name="justbot.heartbeat")
async def heartbeat(sequence: int) -> int:
    """Liveness probe for the queue: echoes its input. Idempotent."""
    logger.info("worker_heartbeat sequence=%d", sequence)
    return sequence


@broker.task(task_name="justbot.run_job")
async def run_job(institution_id: str, job_id: str) -> str | None:
    """Run one ingestion job. Idempotent: a finished or elsewhere-leased job is left alone."""
    try:
        institution, job = uuid.UUID(institution_id), uuid.UUID(job_id)
    except (TypeError, ValueError, AttributeError):
        logger.warning("job_message_invalid")
        return None
    runner: JobRunner | None = getattr(broker.state, "job_runner", None)
    if runner is None:
        raise RuntimeError("job runner is not started")
    return await runner.run(institution, job)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def _start_jobs(state: TaskiqState) -> None:
    settings = get_settings()
    db = create_database(
        settings.database_url(),
        pool_size=settings.postgres_pool_size,
        max_overflow=settings.postgres_max_overflow,
        statement_timeout_ms=settings.postgres_statement_timeout_ms,
        application_name="justbot-worker",
    )
    state.job_db = db
    # Provider calls (embedding) go through the one outbound client (SEC-080).
    await http.start_client(
        [*settings.outbound_allowed_hosts, DNS_HOST],
        settings.outbound_timeout_seconds,
        settings.outbound_max_response_bytes,
    )
    # The quota ledger (SEC-063) books every embedding of an ingest job.
    state.job_redis = create_redis(settings)
    state.quota_meter = quota_meter(settings, db, state.job_redis)
    handlers, on_failed = stage_handlers(settings, db, state.quota_meter)
    state.gate_resources = []
    handlers = {**handlers, **await gate_handlers(settings, db, state.quota_meter, state.gate_resources, state.job_redis)}
    state.crawl_fetcher = Fetcher(http.build_crawl_client())  # the crawler's own guarded client (SEC-081)
    crawl_store = build_object_store(settings)
    if crawl_store is not None:
        crawler = CrawlRunner(
            db,
            crawl_store,
            TaskiqJobQueue(),
            state.crawl_fetcher,
            parser_client(settings),
            HostPace(state.job_redis),
            system_clock,
            quota_bytes=settings.institution_storage_quota_bytes,
        )
        handlers = {**handlers, **crawler.handlers()}
    state.job_runner = JobRunner(db, handlers, run_policy(settings), on_failed=on_failed)
    # Every periodic job runs through the scheduler: once per interval across workers (OPS-060).
    jobs: list[Job] = []
    # Spelling vocabularies of bots whose content changed (RAG-031).
    jobs.append(Job("vocabulary_rebuild", VOCABULARY_EVERY, lambda: rebuild_stale(db)))
    # Questions the bots could not answer, clustered hourly (RAG-141); embeddings are booked.
    gap_embedding = build_embedding(settings, build_providers(settings))
    if gap_embedding is not None:
        clusterer = GapClusterer(
            db,
            MeteredEmbedding(gap_embedding, state.quota_meter),
            system_clock,
            redis=state.job_redis,
            call_tokens=settings.embedding_batch_tokens,
        )
        jobs.append(Job("gap_clustering", CLUSTER_EVERY, clusterer.run_once))
        # The vectors questions are routed by (RAG-110).
        profiles = ProfileBuilder(db, MeteredEmbedding(gap_embedding, state.quota_meter), state.job_redis)
        jobs.append(Job("bot_profiles", PROFILES_EVERY, profiles.run_once))
    else:
        logger.warning("knowledge_gaps_unavailable embedding=False")
        logger.warning("bot_profiles_unavailable embedding=False")
    # Domain proofs, asked for and monthly (ING-080).
    mailer = build_mailer(settings, build_providers(settings))
    verifier = DomainVerifier(db, ProofLookup(http.shared_client(), state.crawl_fetcher), system_clock, mailer)
    jobs.append(Job("domain_checks", LOOK_EVERY, verifier.run_once))
    # Daily usage per bot and the owners' monthly summary (OPS-080).
    usage = UsageAggregator(
        db,
        Prices(settings.llm_price_input_micro_usd_per_mtok, settings.llm_price_output_micro_usd_per_mtok),
        settings.content_timezone,
        system_clock,
        mailer,
    )
    jobs.append(Job("usage_daily", USAGE_EVERY, usage.run_once))
    # Crawls that are due (ING-090) and announcements past their date (ING-071).
    jobs.append(Job("crawl_schedule", SCHEDULE_EVERY, lambda: schedule_due(db, TaskiqJobQueue(), system_clock)))
    jobs.append(Job("announcement_expiry", EXPIRE_EVERY, lambda: expire_announcements(db, system_clock)))
    # Expired semantic cache rows (RAG-072).
    jobs.append(Job("cache_purge", PURGE_EVERY, lambda: _purge_cache(db)))
    # Conversations past their retention, with their messages and traces (SEC-132).
    jobs.append(Job("conversation_retention", RETENTION_EVERY, lambda: purge_conversations(db)))
    # Expired sessions and invites, finished jobs past their history (Spec 07 section 8).
    # Batched and short: a hung call is cut at 30 min, not most of a day.
    jobs.append(Job("identity_cleanup", CLEANUP_EVERY, lambda: purge_identity(db), timeout=CLEANUP_LIMIT))
    jobs.append(Job("job_cleanup", CLEANUP_EVERY, lambda: purge_finished_jobs(db), timeout=CLEANUP_LIMIT))
    store = build_object_store(settings)
    if store is not None:
        # Files whose rows are gone (a failed delete, an upload that never committed).
        # Lists the whole bucket before deleting: a large one takes long (limit 5.4 h).
        jobs.append(Job("orphan_sweep", ORPHAN_SWEEP_EVERY, lambda: sweep_orphans(db, store)))
    # Ended institutions past their export window: every row and file of theirs, then the
    # owners are told (SEC-135). Daily, so the data is gone well within the 30 days allowed.
    jobs.append(
        Job("contract_end_purge", CLEANUP_EVERY, lambda: purge_ended(db, store, mailer), timeout=CLEANUP_LIMIT)
    )
    idle = timedelta(seconds=settings.job_idle_requeue_seconds)
    jobs.append(
        Job(
            "job_recovery",
            timedelta(seconds=settings.job_recovery_interval_seconds),
            lambda: recover_jobs(db, TaskiqJobQueue(), idle=idle),
        )
    )
    scheduler = Scheduler(db)
    state.scheduled = [asyncio.create_task(scheduler.forever(job)) for job in jobs]
    state.scheduled.append(asyncio.create_task(scheduler.announce(jobs)))


async def _purge_cache(db: Database) -> None:
    while await purge_cache(db) >= PURGE_BATCH:
        pass  # a backlog: keep going in batches


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def _stop_jobs(state: TaskiqState) -> None:
    for loop_task in getattr(state, "scheduled", []):
        loop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop_task
    # Ledger corrections and budget notices still running finish before the database and
    # Redis they use are closed.
    meter = getattr(state, "quota_meter", None)
    if meter is not None:
        await meter.drain()
    fetcher = getattr(state, "crawl_fetcher", None)
    if fetcher is not None:
        await fetcher.aclose()
    for client in getattr(state, "gate_resources", ()):
        await client.aclose()
    db = getattr(state, "job_db", None)
    if db is not None:
        await db.dispose()
    redis = getattr(state, "job_redis", None)
    if redis is not None:
        await redis.aclose()
    await http.close_client()
