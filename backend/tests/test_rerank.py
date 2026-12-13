# covers: RAG-040, RAG-041, ARC-001, ARC-042, SEC-080
"""Rerank with a time budget, the HTTP adapter to the reranker service, its client and config."""

from __future__ import annotations

import json
import secrets
import time
import uuid

import httpx
import pytest

from app.config import Environment, Settings, WeakSecretError
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.fakes import FakeReranker
from app.providers.http_reranker import HttpReranker, build_http_reranker
from app.providers.reranker import RerankCandidate, Reranker, RerankScore
from app.services.http import OutboundBlocked, build_internal_client
from app.services.rag.query import prepare_query
from app.services.rag.rerank import passage, rerank, rerank_settings, top_k_for
from app.services.rag.retrieval import Candidate
from tests.conftest import make_strong_secrets
from tests.test_config import HTTPS

QUESTION = prepare_query("Bütünleme sınavına kimler girebilir?")


def candidate(i: int, text: str, header: str = "Lisans Yönetmeliği > Sınavlar") -> Candidate:
    return Candidate(
        chunk_id=uuid.UUID(int=i + 1), score=1 / (60 + i + 1), ranks={"text": i + 1}, similarity=None, text=text,
        context_header=header, heading_path=(), article_no=None, page_from=None, page_to=None, tier=2,
        published_at=None, document_public_id="doc_x", document_title="Lisans Yönetmeliği", external_url=None,
        is_announcement=False,
    )


# Fusion order puts the relevant passage last of 20.
FUSED = [candidate(i, f"Yurt ve burs duyurusu {i}.") for i in range(19)] + [
    candidate(19, "Bütünleme sınavına dönem sonu sınavında başarısız olan öğrenciler girebilir.")
]


async def test_the_reranker_picks_the_top_k_from_the_fused_twenty() -> None:
    result = await rerank(FakeReranker(), QUESTION, FUSED, top_k=6, timeout_ms=400)
    assert not result.skipped and result.flags == []
    assert len(result.candidates) == 6 and result.candidates[0].chunk_id == FUSED[19].chunk_id
    assert set(result.scores) == {c.chunk_id for c in FUSED}
    ordered = [result.scores[c.chunk_id] for c in result.candidates]
    assert ordered == sorted(ordered, reverse=True)


async def test_a_slow_reranker_is_skipped_within_the_budget() -> None:
    slow = FakeReranker()
    slow.injection.delay_s = 5
    started = time.perf_counter()
    result = await rerank(slow, QUESTION, FUSED, top_k=6, timeout_ms=100)
    assert time.perf_counter() - started < 1
    assert result.skipped and result.flags == ["rerank_skipped"] and result.scores == {}
    assert [c.chunk_id for c in result.candidates] == [c.chunk_id for c in FUSED[:6]]  # fusion order


@pytest.mark.parametrize("reranker", [None, "down", "incomplete", "duplicate", "nan"])
async def test_no_service_a_failure_or_a_partial_answer_keeps_the_fusion_order(reranker) -> None:
    if reranker == "down":
        broken = FakeReranker()
        broken.injection.fail_with = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake", "down")
        reranker = broken
    elif reranker == "nan":

        class NotANumber(Reranker):
            name = "nan"

            async def rerank(self, query, candidates):
                return [RerankScore(c.id, float("nan")) for c in candidates]

        reranker = NotANumber()
    elif reranker in ("incomplete", "duplicate"):
        kind = reranker

        class Partial(Reranker):
            name = "partial"

            async def rerank(self, query, candidates):
                first = RerankScore(candidates[0].id, 0.9)
                return [first, first] if kind == "duplicate" else [first]

        reranker = Partial()
    result = await rerank(reranker, QUESTION, FUSED, top_k=4, timeout_ms=400)
    assert result.skipped and result.flags == ["rerank_skipped"]
    assert [c.chunk_id for c in result.candidates] == [c.chunk_id for c in FUSED[:4]]


async def test_at_most_twenty_candidates_reach_the_reranker() -> None:
    seen = []

    class Counting(Reranker):
        name = "counting"

        async def rerank(self, query, candidates):
            seen.append(len(candidates))
            return [RerankScore(c.id, 0.5) for c in candidates]

    many = FUSED + [candidate(20 + i, f"Ek {i}.") for i in range(30)]
    result = await rerank(Counting(), QUESTION, many, top_k=6, timeout_ms=400)
    assert seen == [20] and not result.skipped and len(result.scores) == 20


async def test_nothing_to_rerank_calls_nothing() -> None:
    fake = FakeReranker()
    result = await rerank(fake, QUESTION, [], top_k=6, timeout_ms=400)
    assert result.candidates == [] and not result.skipped and fake.calls == 0


def test_the_pair_is_question_and_header_plus_text() -> None:
    assert passage(candidate(0, "Metin.")) == "Lisans Yönetmeliği > Sınavlar\nMetin."
    assert passage(candidate(0, "Metin.", header="")) == "Metin."


@pytest.mark.parametrize(
    ("settings", "expected"),
    [(None, 6), ({}, 6), ({"top_k": 4}, 4), ({"top_k": 10}, 10), ({"top_k": 3}, 6), ({"top_k": 11}, 6),
     ({"top_k": True}, 6), ({"top_k": "8"}, 6), ({"top_k": 7.0}, 6)],
)
def test_top_k_is_the_bot_setting_within_four_to_ten(settings, expected) -> None:
    assert top_k_for(settings, 6) == expected


# --- HTTP adapter -----------------------------------------------------------------------------


def adapter(handler) -> HttpReranker:
    client = build_internal_client("http://reranker:8800", 1.0, 64_000, transport=httpx.MockTransport(handler))
    return HttpReranker(client, "s" * 40)


async def test_a_blocked_target_is_a_provider_error_too() -> None:
    client = build_internal_client("http://reranker:8800", 1.0, 1000, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    client.base_url = "http://elsewhere:8800"
    with pytest.raises(ProviderError) as failed:
        await HttpReranker(client, "s" * 40).rerank("q", [RerankCandidate("a", "A")])
    assert failed.value.kind is ProviderErrorKind.UNAVAILABLE


async def test_the_adapter_sends_the_secret_and_sorts_the_answer() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"scores": [0.2, 0.9, 0.2]})

    scored = await adapter(handler).rerank("soru", [RerankCandidate("a", "A"), RerankCandidate("b", "B"), RerankCandidate("c", "C")])
    assert seen == {"auth": "Bearer " + "s" * 40, "body": {"query": "soru", "passages": ["A", "B", "C"]}}
    assert [(s.id, s.score) for s in scored] == [("b", 0.9), ("a", 0.2), ("c", 0.2)]


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, {"error": "unauthorized"}, ProviderErrorKind.AUTH),
        (503, {"error": "busy"}, ProviderErrorKind.RATE_LIMITED),
        (500, {"error": "internal"}, ProviderErrorKind.UNAVAILABLE),
        (504, {"error": "deadline"}, ProviderErrorKind.TIMEOUT),
        (200, {"scores": [0.5]}, ProviderErrorKind.UNAVAILABLE),  # one score for two passages
        (200, {"scores": [0.5, 1.5]}, ProviderErrorKind.UNAVAILABLE),
        (200, {"scores": [0.5, True]}, ProviderErrorKind.UNAVAILABLE),
        (200, {"scores": [0.5, "0.4"]}, ProviderErrorKind.UNAVAILABLE),
        (200, ["not", "an", "object"], ProviderErrorKind.UNAVAILABLE),
        (200, {"scores": [10**400, 0.5]}, ProviderErrorKind.UNAVAILABLE),  # no OverflowError
        (200, {"scores": [0.5, "x" * 70_000]}, ProviderErrorKind.UNAVAILABLE),  # over the response cap
    ],
)
async def test_the_adapter_trusts_only_one_score_in_zero_to_one_per_passage(status, body, kind) -> None:
    with pytest.raises(ProviderError) as failed:
        await adapter(lambda request: httpx.Response(status, json=body)).rerank(
            "q", [RerankCandidate("a", "A"), RerankCandidate("b", "B")]
        )
    assert failed.value.kind is kind


async def test_the_adapter_maps_transport_failures() -> None:
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request):
        raise httpx.ConnectError("refused", request=request)

    for handler, kind in ((timeout, ProviderErrorKind.TIMEOUT), (refused, ProviderErrorKind.UNAVAILABLE)):
        with pytest.raises(ProviderError) as failed:
            await adapter(handler).rerank("q", [RerankCandidate("a", "A")])
        assert failed.value.kind is kind
    with pytest.raises(ProviderError):
        await adapter(lambda r: httpx.Response(200, content=b"{")).rerank("q", [RerankCandidate("a", "A")])


def test_idle_internal_connections_expire_before_the_service_drops_them() -> None:
    from app.services.http import INTERNAL_KEEPALIVE_SECONDS

    pool = build_internal_client("http://reranker:8800", 1.0, 1000)._transport._inner._pool
    assert pool._keepalive_expiry == INTERNAL_KEEPALIVE_SECONDS < 5  # reranker read_timeout_seconds


async def test_the_internal_client_reaches_only_its_service_and_follows_no_redirect() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://reranker:8800/elsewhere"})

    client = build_internal_client("http://reranker:8800", 1.0, 1000, transport=httpx.MockTransport(handler))
    for url in ("http://postgres:5432/", "https://reranker:8800/rerank", "http://reranker:9999/", "http://evil.example/"):
        with pytest.raises(OutboundBlocked):
            await client.get(url)
    response = await client.get("/rerank")
    assert response.status_code == 302 and calls == ["http://reranker:8800/rerank"]


async def test_the_factory_builds_nothing_without_a_url_and_a_bounded_client_with_one() -> None:
    assert build_http_reranker(Settings(_env_file=None)) is None
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"] = str(request.url), request.headers["authorization"]
        seen["budget"] = json.loads(request.content)["budget_ms"]
        return httpx.Response(200, json={"scores": [0.5]})

    settings = Settings(_env_file=None, reranker_url="http://reranker:8800", reranker_secret="r" * 40, rerank_timeout_ms=300)
    built = build_http_reranker(settings, transport=httpx.MockTransport(handler))
    assert built._client.timeout.read == 0.3 and not built._client.follow_redirects
    await built.rerank("q", [RerankCandidate("a", "A")])
    assert seen == {"url": "http://reranker:8800/rerank", "auth": "Bearer " + "r" * 40, "budget": 300}
    await built.aclose()


def test_the_app_builds_the_reranker_for_its_mode() -> None:
    from app.providers import build_reranker, fake_providers

    fakes = fake_providers()
    assert build_reranker(Settings(_env_file=None, provider_mode="fake"), fakes) is fakes.reranker
    assert build_reranker(Settings(_env_file=None, provider_mode="fake"), None) is None
    real = Settings(**HTTPS, justbot_env=Environment.LOCAL, reranker_url="http://reranker:8800", reranker_secret="r" * 40)
    assert isinstance(build_reranker(real, None), HttpReranker)
    assert build_reranker(Settings(**HTTPS, justbot_env=Environment.LOCAL), None) is None


# --- config -------------------------------------------------------------------------------------

def test_reranker_settings_are_bounded_and_mapped() -> None:
    mapped = rerank_settings(Settings(_env_file=None, rerank_timeout_ms=300, rerank_top_k=8))
    assert (mapped.timeout_ms, mapped.top_k) == (300, 8)
    for bad in ({"rerank_top_k": 3}, {"rerank_top_k": 11}, {"rerank_timeout_ms": 10},
                {"reranker_url": "http://reranker:8800/path"}, {"reranker_url": "file:///etc/passwd"},
                {"reranker_url": "http://user:pw@reranker:8800"}):
        with pytest.raises(ValueError):
            Settings(_env_file=None, **bad)
    assert Settings(_env_file=None, reranker_url="http://reranker:8800").reranker_url == "http://reranker:8800"


def test_a_reranker_outside_local_needs_its_own_strong_secret() -> None:
    values = make_strong_secrets()
    base = {"justbot_env": Environment.PROD, **HTTPS, **values, "reranker_url": "http://reranker:8800"}
    with pytest.raises((WeakSecretError, ValueError), match="RERANKER_SECRET"):
        Settings(**base)
    with pytest.raises((WeakSecretError, ValueError), match="different"):
        Settings(**base, reranker_secret=values["session_secret"])
    assert Settings(**base, reranker_secret=secrets.token_hex(32)).reranker_url
    # No reranker configured: no secret needed.
    assert not Settings(justbot_env=Environment.PROD, **HTTPS, **values).reranker_url
