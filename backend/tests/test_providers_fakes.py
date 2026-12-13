# covers: ARC-001, ING-050, CON-028, CON-032
"""Fake providers: deterministic, normalized, scriptable, with latency and error injection."""

from __future__ import annotations

import asyncio
import math

import pytest

from app.providers import fake_providers
from app.providers.base import ProviderError, ProviderErrorKind, check_model_id
from app.providers.embedding import EMBEDDING_DIM, EmbeddingTask, cosine, l2_normalize, reduce_dimension
from app.providers.fakes import FakeEmbedding, FakeHumanCheck, FakeLLM, FakeMailer, FakeReranker, FakeResponse, _Injection
from app.providers.llm import Finished, GenerationConfig, LLMMessage, LLMRequest, TextDelta
from app.providers.mailer import MailMessage
from app.providers.reranker import RerankCandidate


def request(text: str = "Kayıt yenileme ne zaman?") -> LLMRequest:
    return LLMRequest(system="sys", messages=(LLMMessage("user", text),), prompt_version="answer.v1")


# ---------------------------------------------------------------- embedding


async def test_fake_embedding_is_deterministic_normalized_768() -> None:
    a, b = FakeEmbedding(), FakeEmbedding()
    va = await a.embed(["Ders kayıtları eylülde başlar."], EmbeddingTask.DOCUMENT)
    vb = await b.embed(["Ders kayıtları eylülde başlar."], EmbeddingTask.DOCUMENT)
    assert va == vb
    assert len(va[0]) == EMBEDDING_DIM
    assert math.isclose(math.fsum(x * x for x in va[0]), 1.0, rel_tol=1e-9)


async def test_fake_embedding_is_meaningful_for_turkish_variants() -> None:
    emb = FakeEmbedding()
    doc, ascii_typo, unrelated = await emb.embed(
        ["Ders kayıt yenileme tarihleri", "ders kayit yenilme tarihleri", "Yemekhane menüsü bugün mercimek çorbası"],
        EmbeddingTask.QUERY,
    )
    assert cosine(doc, ascii_typo) > cosine(doc, unrelated) + 0.3


async def test_fake_embedding_records_task_and_rejects_big_batches() -> None:
    emb = FakeEmbedding(max_batch=2)
    await emb.embed(["a"], EmbeddingTask.QUERY)
    assert emb.calls == [(1, EmbeddingTask.QUERY)]
    with pytest.raises(ProviderError) as exc:
        await emb.embed(["a", "b", "c"], EmbeddingTask.DOCUMENT)
    assert exc.value.kind is ProviderErrorKind.BAD_REQUEST


async def test_fake_embedding_error_injection() -> None:
    emb = FakeEmbedding(injection=_Injection(fail_with=ProviderError(ProviderErrorKind.RATE_LIMITED, "fake", retry_after_s=2)))
    with pytest.raises(ProviderError) as exc:
        await emb.embed(["x"], EmbeddingTask.QUERY)
    assert exc.value.retryable and exc.value.retry_after_s == 2


def test_reduce_dimension_renormalizes() -> None:
    reduced = reduce_dimension([3.0, 4.0, 12.0], dim=2)
    assert reduced == (0.6, 0.8)
    with pytest.raises(ValueError):
        reduce_dimension([1.0], dim=2)
    with pytest.raises(ValueError):
        l2_normalize([0.0, 0.0])


# ---------------------------------------------------------------- LLM


async def test_fake_llm_streams_chunks_then_finished() -> None:
    llm = FakeLLM(responses=[FakeResponse(text="Birinci cümle [S1]. İkinci cümle [S2].", chunk_chars=5)])
    events = [e async for e in llm.stream(request())]
    deltas = [e.text for e in events if isinstance(e, TextDelta)]
    assert "".join(deltas) == "Birinci cümle [S1]. İkinci cümle [S2]."
    assert all(len(d) <= 5 for d in deltas)
    assert isinstance(events[-1], Finished) and events[-1].finish_reason == "stop"
    assert events[-1].usage.output_tokens > 0
    assert llm.calls[0].prompt_version == "answer.v1"


async def test_fake_llm_scripted_sequence_and_responder() -> None:
    llm = FakeLLM(responses=[FakeResponse(text="one"), FakeResponse(text="two")])
    assert [(await llm.generate(request())).text for _ in range(3)] == ["one", "two", "two"]
    echo = FakeLLM(responder=lambda req: FakeResponse(text=req.messages[-1].text.upper()))
    assert (await echo.generate(request("abc"))).text == "ABC"


@pytest.mark.parametrize("fail_after", [0, 2])
async def test_fake_llm_error_injection_mid_stream(fail_after: int) -> None:
    err = ProviderError(ProviderErrorKind.TIMEOUT, "fake-llm")
    llm = FakeLLM(responses=[FakeResponse(text="abcdefghij", chunk_chars=2, fail_after_chunks=fail_after, error=err)])
    seen: list[str] = []
    with pytest.raises(ProviderError) as exc:
        async for event in llm.stream(request()):
            if isinstance(event, TextDelta):
                seen.append(event.text)
    assert exc.value.kind is ProviderErrorKind.TIMEOUT
    assert len(seen) == fail_after


async def test_fake_llm_latency_injection_respects_timeouts() -> None:
    llm = FakeLLM(responses=[FakeResponse(first_token_delay_s=0.5)])
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(llm.generate(request()), timeout=0.05)


def test_llm_request_validation() -> None:
    with pytest.raises(ValueError):
        LLMRequest(system="s", messages=())
    with pytest.raises(ValueError):
        LLMRequest(system="s", messages=(LLMMessage("model", "hi"),))
    with pytest.raises(ValueError):
        GenerationConfig(temperature=3)


# ---------------------------------------------------------------- reranker, mail, captcha


async def test_fake_reranker_orders_by_overlap_stably() -> None:
    rr = FakeReranker()
    scores = await rr.rerank(
        "yaz okulu ücreti",
        [RerankCandidate("c1", "Kütüphane saatleri"), RerankCandidate("c2", "Yaz okulu ücreti 2026"), RerankCandidate("c3", "Kütüphane saatleri")],
    )
    assert [s.id for s in scores] == ["c2", "c1", "c3"]
    assert scores[0].score > scores[1].score and scores[1].score == scores[2].score


async def test_fake_reranker_scores_content_word_coverage_squared() -> None:
    """Suffixes match by their first five letters; question words alone match nothing."""
    rr = FakeReranker()
    [suffix] = await rr.rerank("Bütünleme sınavına hangi öğrenciler girer?", [RerankCandidate("s", "Bütünleme sınavında başarısız olan öğrencilerin girmesi")])
    assert suffix.score == 0.5625  # butun, sinav, ogren found by prefix; "girer" not ("girme"); "hangi" is a stopword
    [only_question_words] = await rr.rerank("Ne nedir nasıl burs?", [RerankCandidate("q", "Ne nedir nasıl")])
    assert only_question_words.score == 0.0
    [half] = await rr.rerank("yaz okulu ücreti kampüs", [RerankCandidate("h", "Yaz okulu takvimi")])
    assert half.score == 0.25


async def test_fake_mailer_and_human_check() -> None:
    mailer = FakeMailer()
    await mailer.send(MailMessage(to="a@example.edu", subject="s", text="t", tag="invite"))
    assert [m.tag for m in mailer.outbox] == ["invite"]
    hc = FakeHumanCheck()
    assert (await hc.verify("fake-pass", action="widget_session")).ok
    bad = await hc.verify("forged", action="widget_session")
    assert not bad.ok and bad.reason == "invalid_token"


def test_fake_providers_container() -> None:
    p = fake_providers()
    assert p.embedding.dim == EMBEDDING_DIM and p.llm.model_id == "fake-llm-1"


@pytest.mark.parametrize("model_id", ["gemini-embedding-001", "gemini-3.1-flash-lite-preview-06-17"])
def test_pinned_model_ids_accepted(model_id: str) -> None:
    assert check_model_id(model_id) == model_id


@pytest.mark.parametrize(
    "model_id", ["gemini-flash-latest", "gemini_latest", "gemini-flash@latest", "gemini.latest", "gemini-2.0-flash", "auto", "", " x"]
)
def test_alias_model_ids_refused(model_id: str) -> None:
    with pytest.raises(ValueError):
        check_model_id(model_id)


@pytest.mark.parametrize(("text", "fail_after"), [("short", 3), ("", 1)])
def test_fake_response_refuses_injection_that_can_never_fire(text: str, fail_after: int) -> None:
    with pytest.raises(ValueError, match="can never trigger"):
        FakeResponse(text=text, chunk_chars=12, fail_after_chunks=fail_after)


async def test_fake_llm_failure_on_last_chunk_still_raises() -> None:
    llm = FakeLLM(responses=[FakeResponse(text="abcd", chunk_chars=2, fail_after_chunks=2)])
    with pytest.raises(ProviderError):
        await llm.generate(request())


def test_normalize_rejects_nan_anywhere() -> None:
    with pytest.raises(ValueError):
        l2_normalize([1.0, float("nan")])


async def test_fake_llm_follows_the_real_error_contract() -> None:
    # covers: ARC-001 (fakes behave like the real adapter)
    early = ProviderError(ProviderErrorKind.TIMEOUT, "fake-llm")
    llm = FakeLLM(responses=[FakeResponse(text="abcd", chunk_chars=2, fail_after_chunks=0, error=early)])
    with pytest.raises(ProviderError) as exc:
        await llm.generate(request())
    assert exc.value.retryable and not exc.value.partial
    late = ProviderError(ProviderErrorKind.TIMEOUT, "fake-llm")
    llm = FakeLLM(responses=[FakeResponse(text="abcd", chunk_chars=2, fail_after_chunks=1, error=late)])
    with pytest.raises(ProviderError) as exc:
        await llm.generate(request())
    assert exc.value.partial and not exc.value.retryable  # text was out: never retried
    blank = FakeLLM(responses=[FakeResponse(text="  \n ", chunk_chars=2)])
    with pytest.raises(ProviderError) as exc:
        await blank.generate(request())
    assert exc.value.kind is ProviderErrorKind.EMPTY and not exc.value.retryable


async def test_fake_llm_errors_do_not_leak_between_calls_and_delays_apply() -> None:
    shared = ProviderError(ProviderErrorKind.TIMEOUT, "fake-llm")
    llm = FakeLLM(responses=[
        FakeResponse(text="abcd", chunk_chars=2, fail_after_chunks=1, error=shared),
        FakeResponse(text="abcd", chunk_chars=2, fail_after_chunks=0, error=shared),
    ])
    with pytest.raises(ProviderError) as first:
        await llm.generate(request())
    with pytest.raises(ProviderError) as second:
        await llm.generate(request())
    assert first.value.partial and not shared.partial and second.value.retryable
    slow = FakeLLM(responses=[FakeResponse(text="abcdef", chunk_chars=2, chunk_delay_s=0.2)])
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.3):
            await slow.generate(request())


async def test_fake_llm_blocked_without_text_is_blocked_like_the_real_adapter() -> None:
    llm = FakeLLM(responses=[FakeResponse(text=" ", finish_reason="blocked")])
    with pytest.raises(ProviderError) as exc:
        await llm.generate(request())
    assert exc.value.kind is ProviderErrorKind.BLOCKED

