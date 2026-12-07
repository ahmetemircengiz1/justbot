"""Provider ports, fakes and the container the app wires at startup (ARC-001)."""

from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings
from app.providers.embedding import EmbeddingProvider
from app.providers.human_check import HumanCheck
from app.providers.llm import LLMProvider
from app.providers.mailer import Mailer
from app.providers.reranker import Reranker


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


def build_providers(settings: Settings) -> Providers:
    if settings.provider_mode == "fake":
        return fake_providers()
    # Real adapters (Gemini LLM + embedding, reranker service, SMTP, Turnstile) arrive with M3-M5.
    raise NotImplementedError("PROVIDER_MODE=real has no adapters yet")
