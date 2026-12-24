"""Provider ports, fakes and the container the app wires at startup (ARC-001)."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import Request

from app.config import Environment, Settings
from app.errors import ProblemError
from app.providers.embedding import EmbeddingProvider
from app.providers.human_check import HumanCheck
from app.providers.llm import LLMProvider
from app.providers.mailer import Mailer
from app.providers.object_store import ObjectStore
from app.providers.reranker import Reranker

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Providers:
    llm: LLMProvider
    embedding: EmbeddingProvider
    reranker: Reranker
    mailer: Mailer
    human_check: HumanCheck


def fake_providers() -> Providers:
    from app.providers.fakes import FakeEmbedding, FakeHumanCheck, FakeLLM, FakeMailer, FakeReranker

    return Providers(
        llm=FakeLLM(),
        embedding=FakeEmbedding(),
        reranker=FakeReranker(),
        mailer=FakeMailer(),
        human_check=FakeHumanCheck(),
    )


def load_providers(settings: Settings) -> Providers:
    """The load test's fakes (EVL-080): reachable only in fake mode, local/test only."""
    from urllib.parse import urlsplit

    from app.providers.fakes import FakeMailer, FakeReranker
    from app.providers.load import LoadEmbedding, LoadHumanCheck, LoadLLM

    return Providers(
        llm=LoadLLM(),
        embedding=LoadEmbedding(),
        reranker=FakeReranker(),
        mailer=FakeMailer(),
        human_check=LoadHumanCheck(hostname=urlsplit(settings.public_chat_origin).hostname or "localhost"),
    )


def build_providers(settings: Settings) -> Providers | None:
    """Fakes in local/test. Real adapters (Gemini, reranker service, SMTP, Turnstile) arrive with M3-M5;
    until then real mode starts without providers: features that need them answer 503 and
    /health/deep reports `providers: fail`, instead of the whole service refusing to boot."""
    if settings.provider_mode == "fake":
        return load_providers(settings) if settings.fake_profile == "load" else fake_providers()
    logger.warning("providers_unavailable mode=real reason=no_adapters")
    return None


def build_embedding(settings: Settings, providers: Providers | None) -> EmbeddingProvider | None:
    """The Gemini adapter in real mode (key and pinned model checked at settings load); the fake in
    fake mode. Calls go through the shared outbound client, looked up per call (SEC-080)."""
    if settings.provider_mode == "real":
        from app.providers.gemini_embedding import GeminiEmbedding
        from app.services.http import shared_client

        return GeminiEmbedding(settings.gemini_api_key.get_secret_value(), settings.embedding_model_id, shared_client)
    return providers.embedding if providers is not None else None


def build_llm(settings: Settings, providers: Providers | None) -> LLMProvider | None:
    """The Gemini adapter in real mode (key and pinned model checked at settings load); the fake in
    fake mode. Calls go through the shared outbound client, looked up per call (SEC-080)."""
    if settings.provider_mode == "real":
        from app.providers.gemini_llm import GeminiLLM, check_thinking_level
        from app.services.http import shared_client

        check_thinking_level(settings.llm_model_id, settings.llm_thinking_level)
        return GeminiLLM(
            settings.gemini_api_key.get_secret_value(),
            settings.llm_model_id,
            shared_client,
            deadline_s=settings.llm_stream_timeout_seconds,
        )
    return providers.llm if providers is not None else None


def build_reranker(settings: Settings, providers: Providers | None) -> Reranker | None:
    """The reranker service adapter in real mode when RERANKER_URL is set, else none (the fusion
    order is used, RAG-041); the fake in fake mode. The caller closes the adapter's client."""
    if settings.provider_mode == "real":
        from app.providers.http_reranker import build_http_reranker

        return build_http_reranker(settings)
    return providers.reranker if providers is not None else None


def build_human_check(settings: Settings, providers: Providers | None, *, always: bool = False) -> HumanCheck | None:
    """Turnstile when its secret is set; the fake in fake mode; otherwise none, and widget
    sessions cannot open (fail closed, SEC-064). Outside local/test a missing, placeholder or
    Cloudflare test secret also gives none, logged, and /health/deep reports it (the invisible
    widget's). Calls go through the shared outbound client. `always`: the interactive widget
    used for "always ask" widgets, with its own secret."""
    from app.config import turnstile_secret_problem

    field = "turnstile_always_secret_key" if always else "turnstile_secret_key"
    problem = turnstile_secret_problem(settings, field)
    if problem:
        logger.error("human_check_unavailable widget=%s reason=%s", "always" if always else "invisible", problem.replace(" ", "_"))
        return None
    secret = getattr(settings, field).get_secret_value()
    if secret:
        from app.providers.turnstile import TurnstileHumanCheck
        from app.services.http import shared_client

        return TurnstileHumanCheck(secret, shared_client)
    if providers is not None and settings.provider_mode == "fake":
        return providers.human_check
    return None


def require_providers(request: Request) -> Providers:
    """Route dependency for anything that calls an external model or service."""
    providers: Providers | None = getattr(request.app.state, "providers", None)
    if providers is None:
        raise ProblemError(503, "service_degraded")
    return providers


def build_object_store(settings: Settings) -> ObjectStore | None:
    """The local volume adapter when OBJECT_STORE_ROOT is set; in local/test with fake
    providers an in-memory store; otherwise none (upload endpoints answer 503)."""
    if settings.object_store_root:
        from datetime import timedelta

        from app.providers.local_object_store import LocalObjectStore

        # A configured but unusable root is a deployment error: fail startup loudly rather
        # than run without uploads. The message names no path (ING-120).
        try:
            store = LocalObjectStore(settings.object_store_root)
        except (OSError, ValueError):
            raise RuntimeError("OBJECT_STORE_ROOT is not an existing real directory") from None
        removed = store.sweep_partials(older_than=timedelta(hours=1))
        if removed:
            logger.warning("object_store_partials_removed count=%d", removed)
        return store
    if settings.provider_mode == "fake" and settings.justbot_env in (Environment.LOCAL, Environment.TEST):
        from app.providers.fakes import FakeObjectStore

        return FakeObjectStore()
    logger.warning("object_store_unavailable reason=not_configured")
    return None


def build_mailer(settings: Settings, providers: Providers | None) -> Mailer | None:
    """SMTP when SMTP_HOST is set (dev: Mailpit); otherwise the fake mailer of the
    providers in local/test, and no mailer elsewhere (mail-sending endpoints answer 503)."""
    if settings.smtp_host:
        from app.providers.smtp_mailer import SmtpMailer

        return SmtpMailer(
            host=settings.smtp_host,
            port=settings.smtp_port,
            security=settings.smtp_security,
            sender=settings.mail_from,
            username=settings.smtp_username,
            password=settings.smtp_password.get_secret_value(),
            timeout=settings.smtp_timeout_seconds,
        )
    if providers is not None and settings.provider_mode == "fake":
        return providers.mailer
    logger.warning("mailer_unavailable reason=smtp_not_configured")
    return None
