"""Provider ports, fakes and the container the app wires at startup (ARC-001)."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import Request

from app.config import Settings
from app.errors import ProblemError
from app.providers.embedding import EmbeddingProvider
from app.providers.human_check import HumanCheck
from app.providers.llm import LLMProvider
from app.providers.mailer import Mailer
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


def build_providers(settings: Settings) -> Providers | None:
    """Fakes in local/test. Real adapters (Gemini, reranker service, SMTP, Turnstile) arrive with M3-M5;
    until then real mode starts without providers: features that need them answer 503 and
    /health/deep reports `providers: fail`, instead of the whole service refusing to boot."""
    if settings.provider_mode == "fake":
        return fake_providers()
    logger.warning("providers_unavailable mode=real reason=no_adapters")
    return None


def require_providers(request: Request) -> Providers:
    """Route dependency for anything that calls an external model or service."""
    providers: Providers | None = getattr(request.app.state, "providers", None)
    if providers is None:
        raise ProblemError(503, "service_degraded")
    return providers
