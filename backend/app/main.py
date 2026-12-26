"""Application factory (ARC-040, SEC-104)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import asyncio
import logging
import re

from fastapi import FastAPI

from app.body_limit import BodyLimitMiddleware
from app.cors import ChatCors
from app.clock import system_clock
from app.config import Environment, Settings, get_settings
from app.db import create_database
from app.errors import install_error_handlers
from app.logging_setup import configure_logging
from app.middleware import RequestContextMiddleware
from app.services.observability.metrics import MetricsMiddleware
from app.providers import Providers, build_human_check, build_providers, build_reranker
from app.redis_client import create_redis, redis_ping
from app.security.route_auth import route_auth_violations
from app.routers import (
    api_chat,
    api_sources,
    health,
    panel_api_keys,
    panel_audit,
    panel_export,
    panel_bots,
    panel_console,
    panel_conversations,
    panel_dashboard,
    panel_gate,
    panel_widgets,
    panel_documents,
    panel_collections,
    panel_conflicts,
    panel_crawl,
    panel_domains,
    panel_gaps,
    panel_jobs,
    panel_review,
    panel_invites,
    panel_members,
    panel_mfa,
    panel_sessions,
    panel_sources,
    panel_settings,
    panel_support,
    platform_institutions,
    platform_support,
    platform_switches,
    widget_public,
    hosted_page,
    panel_page,
    widget_loader,
    chat_public,
)
from app.services import http
from app.security.keys import (
    IP_HASH_PURPOSE,
    LIST_CURSOR_PURPOSE,
    LOGIN_THROTTLE_PURPOSE,
    RECOVERY_CODE_PURPOSE,
    TOTP_SECRET_PURPOSE,
    IpHasher,
    derive_key,
    resolve_secret,
    MissingSecretError,
    resolve_session_secret,
)
from app.services.auth import mfa, totp
from app.services.auth.mfa import MfaService
from app.services.auth import login
from app.services.auth.login import LoginService
from app.services.auth.passwords import PasswordService
from app.services.auth.sessions import SessionService
from app.services.limits import AccountLockout, SlidingWindowLimiter
from app.services.limits.human import HumanGate
from app.services.limits.quota import QuotaSettings, TokenLedger
from app.services.limits.tiers import AllowanceSettings, RateSettings, TieredLimiter
from app.providers import build_mailer, build_object_store
from app.security.cursor import CursorCodec
from app.security.platform_auth import parse_networks
from app.services.identity.institutions import InstitutionService
from app.services.identity.invites import InviteService
from app.services.identity.members import MemberService
from app.services.audit.log import AuditLogService
from app.services.privacy.contract_end import ContractExport
from app.services.content.bots import BotService
from app.services.api_keys.keys import SecretKeys
from app.services.api_keys.idempotency import IdempotentRequests
from app.services.api_keys.service import ApiKeyService
from app.services.content.push import PushService, SourceApprovals
from app.services.widgets.keys import PublishableKeys
from app.services.widgets.fields import canonical_origin
from app.services.widgets.service import WidgetRules, WidgetService
from app.services.widgets.sessions import (
    SESSION_PURPOSE,
    SUBJECT_PURPOSE,
    SessionCodec,
    WidgetSessionRules,
    WidgetSessionService,
)
from app.services.content.jobs import JobQueue, JobService
from app.services.chat.conversations import ConversationBrowser
from app.services.chat.gaps import GapBrowser
from app.services.chat.dashboard import DashboardService, Prices
from app.services.usage.report import UsageReportService
from app.services.content.collections import CollectionService
from app.services.content.conflict_store import ConflictService
from app.services.crawl.domains import DomainService
from app.services.crawl.targets import CrawlService
from app.services.content.documents import DocumentService
from app.services.content.review import ReviewService
from app.services.content.sources import SourceService, UploadLimits
from app.services.identity.settings import SettingsService
from app.services.identity.support import SupportService


# Every JSON body the API accepts is far below this; uploads get the per-file limit.
JSON_BODY_LIMIT = 1024 * 1024
# The raw-file uploads: a new source and a new version of a document both take a whole file.
UPLOAD_PATH = re.compile(
    r"/admin/api/institutions/[^/]+/bots/[^/]+/(?:sources/files|documents/[^/]+/versions)|/v1/bots/[^/]+/sources/files"
)
PAGE_PATH = re.compile(r"/v1/bots/[^/]+/sources/pages")
# A pushed page's 500,000 characters, escaped as JSON; read only up to this before the key is checked.
PAGE_BODY_LIMIT = 4 * 1024 * 1024


async def _start_job_queue(settings: Settings, resources: AsyncExitStack) -> JobQueue:
    """The taskiq queue the worker reads. Tests get an in-memory recorder instead, so they
    never push messages into a real queue."""
    if settings.justbot_env == Environment.TEST:
        from app.providers.fakes import RecordingJobQueue

        return RecordingJobQueue()
    from app.workers.broker import broker
    from app.workers.tasks import TaskiqJobQueue

    await broker.startup()
    resources.push_async_callback(broker.shutdown)
    return TaskiqJobQueue()


logger = logging.getLogger(__name__)

def canonical_chat_origin(settings: Settings) -> str:
    """The chat origin in the form the session gate and CORS compare with. Settings already
    require https in production; other environments may serve it over http."""
    outside_prod = settings.justbot_env != Environment.PROD
    return canonical_origin(settings.public_chat_origin, allow_local_http=outside_prod, allow_any_http=outside_prod)


def create_app(settings: Settings | None = None, providers: Providers | None = None) -> FastAPI:
    """Build the app. Settings validation (weak secrets refused) happens before anything starts."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        _enforce_route_auth(app, settings)
        # Built first: a failure here must not leave the DB pool or HTTP client open.
        app.state.providers = providers if providers is not None else build_providers(settings)

        async def providers_ready() -> bool:
            return app.state.providers is not None

        app.state.health_checks.setdefault("providers", providers_ready)
        # Widget sessions need a human check (SEC-064): without one they cannot open, and the
        # deep health check says so instead of the API failing only at the first visitor.
        app.state.human_check = build_human_check(settings, app.state.providers)

        async def human_check_ready() -> bool:
            return app.state.human_check is not None

        app.state.health_checks.setdefault("human_check", human_check_ready)
        # Each resource registers its own cleanup as soon as it exists: a failure while
        # starting a later one, or while closing any one, still closes all the others.
        async with AsyncExitStack() as resources:
            await http.start_client(
                settings.outbound_allowed_hosts,
                settings.outbound_timeout_seconds,
                settings.outbound_max_response_bytes,
            )
            resources.push_async_callback(http.close_client)
            app.state.reranker = build_reranker(settings, app.state.providers)
            if hasattr(app.state.reranker, "aclose"):
                resources.push_async_callback(app.state.reranker.aclose)
            db = create_database(
                settings.database_url(),
                pool_size=settings.postgres_pool_size,
                max_overflow=settings.postgres_max_overflow,
                statement_timeout_ms=settings.postgres_statement_timeout_ms,
            )
            resources.push_async_callback(db.dispose)
            app.state.db = db
            app.state.health_checks.setdefault("postgres", db.ping)
            redis = create_redis(settings)
            resources.push_async_callback(redis.aclose)
            app.state.redis = redis
            app.state.job_queue = await _start_job_queue(settings, resources)
            _build_auth(app, settings, resources)
            await _build_chat(app, settings, resources)

            async def redis_ready() -> bool:
                return await redis_ping(redis)

            app.state.health_checks.setdefault("redis", redis_ready)
            yield

    docs = settings.expose_api_docs
    app = FastAPI(
        title="justbot",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.health_checks = {}
    app.state.clock = system_clock
    install_error_handlers(app)
    # Inside the request-context middleware, so its 413 carries the request id and headers.
    app.add_middleware(
        BodyLimitMiddleware,
        default_limit=JSON_BODY_LIMIT,
        overrides=((UPLOAD_PATH, settings.upload_max_file_bytes), (PAGE_PATH, PAGE_BODY_LIMIT)),
    )
    app.add_middleware(
        RequestContextMiddleware,
        hsts=settings.is_production,
        csp_exempt_prefixes=("/docs",) if docs else (),
        frame_exempt_prefixes=("/w/",),  # the hosted page: its own CSP frame-ancestors decide (SEC-100)
        no_store_prefixes=("/admin/api", "/platform/api"),
    )
    # Outermost: a preflight is answered before anything else runs (SEC-102).
    app.add_middleware(
        ChatCors,
        chat_origin=canonical_chat_origin(settings),
    )
    # Around everything, so a preflight and a 413 are counted too (Spec 07 section 5.2).
    app.add_middleware(MetricsMiddleware)
    # The hosted page answers on this origin's Host only (routers/hosted_page.py).
    app.state.chat_origin = canonical_chat_origin(settings)
    app.include_router(health.router)
    app.include_router(panel_sessions.router)
    app.include_router(panel_mfa.router)
    app.include_router(panel_invites.router)
    app.include_router(panel_members.router)
    app.include_router(panel_settings.router)
    app.include_router(panel_gaps.router)
    app.include_router(panel_support.router)
    app.include_router(panel_audit.router)
    app.include_router(panel_export.router)
    app.include_router(panel_bots.router)
    app.include_router(panel_gate.router)
    app.include_router(panel_widgets.router)
    app.include_router(panel_api_keys.router)
    app.include_router(api_sources.router)
    app.include_router(api_chat.router)
    app.include_router(widget_public.router)
    app.include_router(hosted_page.router)
    app.include_router(widget_loader.router)
    app.include_router(chat_public.router)
    app.include_router(panel_jobs.router)
    app.include_router(panel_sources.router)
    app.include_router(panel_review.router)
    app.include_router(panel_console.router)
    app.include_router(panel_conversations.router)
    app.include_router(panel_dashboard.router)
    app.include_router(panel_documents.router)
    app.include_router(panel_domains.router)
    app.include_router(panel_crawl.router)
    app.include_router(panel_collections.router)
    app.include_router(panel_conflicts.router)
    app.include_router(platform_institutions.router)
    app.include_router(platform_support.router)
    app.include_router(platform_switches.router)
    # Last: its /admin/{page} shell must not shadow any /admin/api route.
    app.include_router(panel_page.router)
    _enforce_route_auth(app, settings)
    if settings.justbot_env == Environment.PROD:
        widget_loader.require_released_loader()  # a live snippet pins its file for good
    panel_page.shell()  # a broken or stale panel build stops the boot, not the first visit
    return app


async def _build_chat(app: FastAPI, settings: Settings, resources: AsyncExitStack) -> None:
    """The chat gate (#95). Every LLM and embedding call of a question is booked on the quota
    ledger (SEC-063): the orchestrator only ever sees the metered providers. Without providers
    the chat answers 503. The attack corpus is embedded once at startup with the unmetered
    provider (a platform cost); if that fails, the corpus carries no model label, so every
    question runs on the safe pipeline with the semantic check flagged as skipped."""
    from app.services.chat.helpers import ChatHelpers
    from app.services.chat.service import API_SUBJECT_PURPOSE, ChatRules, ChatService
    from app.services.guard.attacks import AttackCorpus
    from app.services.guard.cooldown import GuardCooldown
    from app.services.limits.provider_rate import ProviderLimits, ProviderRateLimiter, RateLimitedLLM
    from app.services.limits.quota import MeteredEmbedding, MeteredLLM, QuotaMeter, QuotaSettings, TokenLedger
    from app.services.limits.quota_notice import OwnerBudgetNotifier
    from app.services.limits.tiers import RateSettings
    from app.services.rag.orchestrator import Orchestrator
    from app.services.rag.resilience import ConversationLock
    from app.services.rag.retrieval import HybridSearcher, search_settings
    from app.services.routing.router import RouteSettings
    from app.security.keys import GUARD_COOLDOWN_PURPOSE

    def clock():
        return app.state.clock()

    from app.services.platform.switches import PlatformSwitches

    app.state.switches = PlatformSwitches(app.state.db, clock)
    providers = app.state.providers
    orchestrator = None
    if providers is not None:
        quota = QuotaSettings.from_settings(settings)
        mailer = build_mailer(settings, providers)
        notifier = OwnerBudgetNotifier(app.state.db, mailer, quota.warn_percent) if mailer is not None else None
        meter = QuotaMeter(TokenLedger(app.state.redis), quota, clock, notifier)
        resources.push_async_callback(meter.drain)
        embedding = MeteredEmbedding(providers.embedding, meter)
        threshold, near = settings.guard_attack_threshold, settings.guard_attack_near
        if not 0.0 < near <= threshold <= 1.0:  # a configuration error stops the boot
            raise ValueError("GUARD_ATTACK_NEAR must not exceed GUARD_ATTACK_THRESHOLD")

        async def build_corpus() -> AttackCorpus:
            return await AttackCorpus.build(providers.embedding, threshold=threshold, near=near)

        try:
            corpus = await build_corpus()
        except Exception as error:  # fail safe: no label matches, every question takes j2
            logger.error("guard_corpus_unavailable error=%s", type(error).__name__)
            corpus = None
        orchestrator = Orchestrator(
            db=app.state.db,
            settings=settings,
            searcher=HybridSearcher(app.state.db, embedding, search_settings(settings)),
            llm=MeteredLLM(RateLimitedLLM(providers.llm, ProviderRateLimiter(app.state.redis, ProviderLimits.llm(settings))), meter),
            embedding=embedding,
            reranker=app.state.reranker,
            attack_corpus=corpus or AttackCorpus("unavailable", (), threshold, near),
            search_only=app.state.switches.search_only,
        )
        if corpus is None:
            # Built again in the background until it succeeds: one provider failure at boot
            # must not leave the semantic check off for the life of the process.
            retry = asyncio.create_task(_rebuild_corpus(orchestrator, build_corpus))
            resources.push_async_callback(_cancelled, retry)
    app.state.chat = chat = ChatService(
        db=app.state.db,
        clock=clock,
        sessions=app.state.widget_sessions,
        limiter=app.state.tiered_limiter,
        cooldown=GuardCooldown(
            app.state.redis, key=derive_key(resolve_secret(settings, "widget_token_secret"), GUARD_COOLDOWN_PURPOSE)
        ),
        lock=ConversationLock(app.state.redis),
        orchestrator=orchestrator,
        rules=ChatRules(
            rates=RateSettings.from_settings(settings),
            allowance=AllowanceSettings.from_settings(settings),
            zone=settings.content_timezone,
            routing=RouteSettings.from_settings(settings),
        ),
        api_subject_key=derive_key(resolve_secret(settings, "widget_token_secret"), API_SUBJECT_PURPOSE),
    )
    resources.push_async_callback(chat.drain)  # answers still being stored finish before shutdown
    from app.services.chat.console import TestConsole

    app.state.console = TestConsole(
        db=app.state.db,
        clock=clock,
        limiter=app.state.tiered_limiter,
        chat=chat,
        rates=RateSettings.from_settings(settings),
        per_minute=settings.rate_console_per_minute,
    )
    app.state.chat_helpers = ChatHelpers(
        db=app.state.db,
        clock=clock,
        sessions=app.state.widget_sessions,
        limiter=app.state.tiered_limiter,
        rates=RateSettings.from_settings(settings),
        lock=ConversationLock(app.state.redis),
    )


CORPUS_RETRY_S = 60.0


async def _rebuild_corpus(orchestrator, build, *, every_s: float | None = None) -> None:
    while True:
        await asyncio.sleep(CORPUS_RETRY_S if every_s is None else every_s)
        try:
            orchestrator.use_attack_corpus(await build())
        except Exception as error:
            logger.error("guard_corpus_unavailable error=%s", type(error).__name__)
            continue
        logger.info("guard_corpus_rebuilt")
        return


async def _cancelled(task: asyncio.Task) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def _build_auth(app: FastAPI, settings: Settings, resources: AsyncExitStack) -> None:
    """Panel auth services. The clock is read through app.state so tests can freeze it."""

    def clock():
        return app.state.clock()

    secret = resolve_session_secret(settings)
    passwords = PasswordService.from_settings(settings)
    resources.callback(passwords.close)
    app.state.passwords = passwords
    app.state.sessions = SessionService.from_secret(secret, app.state.db, clock)
    app.state.limiter = SlidingWindowLimiter(app.state.redis, clock)
    # Chat request tiers and the question allowance (SEC-060, SEC-062); the chat endpoint (M6) uses it.
    app.state.tiered_limiter = TieredLimiter(app.state.redis, clock)
    app.state.login = LoginService(
        app.state.db,
        passwords,
        app.state.sessions,
        app.state.limiter,
        AccountLockout(
            app.state.redis,
            clock,
            key_prefix=login.LOCK_KEY_PREFIX,
            threshold=login.LOCK_THRESHOLD,
            schedule=login.LOCK_SCHEDULE,
            attempt_window=login.ATTEMPT_WINDOW,
            level_ttl=login.LOCK_LEVEL_TTL,
        ),
        subject_key=derive_key(secret, LOGIN_THROTTLE_PURPOSE),
        ip_hash=IpHasher(derive_key(secret, IP_HASH_PURPOSE)),
        ip_limit_per_minute=settings.login_ip_limit_per_minute,
        clock=clock,
    )
    # No ephemeral fallback here (unlike SESSION_SECRET): secrets sealed under a temporary
    # key would be unreadable after a restart and lock every enrolled user out.
    totp_master = settings.totp_encryption_key.get_secret_value()
    if not totp_master:
        raise MissingSecretError("TOTP_ENCRYPTION_KEY is required (set it in .env, also locally)")
    app.state.mfa = MfaService(
        app.state.db,
        totp.SecretBox(derive_key(totp_master, TOTP_SECRET_PURPOSE)),
        derive_key(totp_master, RECOVERY_CODE_PURPOSE),
        app.state.sessions,
        AccountLockout(
            app.state.redis,
            clock,
            key_prefix=mfa.LOCK_KEY_PREFIX,
            threshold=mfa.LOCK_THRESHOLD,
            schedule=mfa.LOCK_SCHEDULE,
            attempt_window=mfa.ATTEMPT_WINDOW,
            level_ttl=mfa.LOCK_LEVEL_TTL,
        ),
        clock,
    )
    app.state.platform_networks = parse_networks(settings.platform_allowed_cidrs)
    app.state.mailer = build_mailer(settings, app.state.providers)
    app.state.object_store = build_object_store(settings)
    app.state.invites = InviteService(
        app.state.db,
        passwords,
        app.state.sessions,
        app.state.limiter,
        app.state.mailer,
        panel_origin=settings.public_panel_origin,
        ip_limit_per_minute=settings.invite_ip_limit_per_minute,
        clock=clock,
    )
    list_cursors = CursorCodec(derive_key(secret, LIST_CURSOR_PURPOSE))
    app.state.members = MemberService(app.state.db, list_cursors, clock)
    app.state.institution_settings = SettingsService(app.state.db, clock)
    app.state.audit = AuditLogService(app.state.db, list_cursors, clock)
    app.state.contract_export = ContractExport(app.state.db)
    app.state.bots = BotService(app.state.db, list_cursors, clock, app.state.object_store)
    widget_secret = resolve_secret(settings, "widget_token_secret")
    # One instance: an unset KEY_PEPPER resolves to a random one per call in local/test, and the
    # panel (hashing new keys) and the session gate (looking them up) must share it.
    publishable_keys = PublishableKeys.from_settings(settings)
    checks = {
        "invisible": app.state.human_check,
        "always": build_human_check(settings, app.state.providers, always=True),
    }
    app.state.widget_sessions = WidgetSessionService(
        app.state.db,
        SessionCodec(derive_key(widget_secret, SESSION_PURPOSE)),
        publishable_keys,
        derive_key(widget_secret, SUBJECT_PURPOSE),
        {mode: HumanGate(check, app.state.redis) if check is not None else None for mode, check in checks.items()},
        app.state.limiter,
        app.state.tiered_limiter,
        WidgetSessionRules(
            chat_origin=canonical_chat_origin(settings),
            open_ip_limit_per_minute=settings.widget_session_ip_limit_per_minute,
            allowance=AllowanceSettings.from_settings(settings),
        ),
        clock,
    )
    app.state.api_keys = ApiKeyService(
        app.state.db, list_cursors, clock, SecretKeys.from_settings(settings), max_rate=settings.rate_api_key_per_minute
    )
    app.state.chat_rates = RateSettings.from_settings(settings)
    app.state.domains = DomainService(app.state.db, clock)
    app.state.widgets = WidgetService(
        app.state.db,
        list_cursors,
        clock,
        publishable_keys,
        WidgetRules(
            allow_local_http=settings.justbot_env in (Environment.LOCAL, Environment.TEST),
            max_allowance=settings.question_allowance_max,
            max_window_hours=settings.question_window_hours_max,
        ),
    )
    app.state.jobs = JobService(app.state.db, list_cursors, clock)
    app.state.conversations = ConversationBrowser(app.state.db, list_cursors, clock)
    app.state.dashboard = DashboardService(
        app.state.db,
        TokenLedger(app.state.redis),
        QuotaSettings.from_settings(settings),
        Prices(settings.llm_price_input_micro_usd_per_mtok, settings.llm_price_output_micro_usd_per_mtok),
        clock,
    )
    app.state.usage_report = UsageReportService(app.state.db, settings.content_timezone, clock)
    from app.services.gate.service import GateService

    app.state.gate = GateService(
        app.state.db,
        clock,
        app.state.job_queue,
        Prices(settings.llm_price_input_micro_usd_per_mtok, settings.llm_price_output_micro_usd_per_mtok),
    )
    app.state.review = ReviewService(app.state.db, list_cursors, clock)
    app.state.conflicts = ConflictService(app.state.db, list_cursors, clock)
    app.state.collections = CollectionService(app.state.db, clock)
    app.state.documents = DocumentService(app.state.db, list_cursors, clock, app.state.object_store)
    upload_limits = UploadLimits(
        max_file_bytes=settings.upload_max_file_bytes,
        quota_bytes=settings.institution_storage_quota_bytes,
        timeout_seconds=settings.upload_timeout_seconds,
        rate_per_minute=settings.upload_rate_per_minute,
    )
    content = (app.state.db, app.state.object_store, app.state.job_queue, app.state.limiter, upload_limits, clock)
    app.state.sources = SourceService(*content)
    app.state.push = PushService(*content)
    app.state.approvals = SourceApprovals(app.state.db, clock)
    app.state.crawl = CrawlService(
        app.state.db, app.state.object_store, app.state.job_queue, app.state.limiter, clock
    )
    app.state.idempotent = IdempotentRequests(app.state.redis, running_seconds=settings.upload_timeout_seconds + 120)
    app.state.gaps = GapBrowser(app.state.db, app.state.sources, clock)
    app.state.support = SupportService(app.state.db, app.state.redis, app.state.mailer, list_cursors, clock)
    app.state.institutions = InstitutionService(
        app.state.db, list_cursors, clock
    )


def _enforce_route_auth(app: FastAPI, settings: Settings) -> None:
    """Default-deny (SEC-001): outside local/test an unprotected route stops the boot.
    Runs in create_app and again at lifespan startup, so routes added after
    create_app are checked too. Locally the route table test reports instead."""
    if settings.justbot_env in (Environment.LOCAL, Environment.TEST):
        return
    problems = route_auth_violations(app)
    if problems:
        raise RuntimeError("unprotected routes: " + "; ".join(problems))
