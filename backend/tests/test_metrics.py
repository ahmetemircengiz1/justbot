# covers: OPS-032 (Spec 07 section 5.2)
"""Prometheus metrics: internal only, counted by route template, labels bounded by the code."""

from __future__ import annotations

import httpx
from hypothesis import given
from hypothesis import strategies as st

from app.services.observability import metrics
from app.services.rag.orchestrator import Trace


async def test_metrics_are_hidden_without_the_internal_token(client: httpx.AsyncClient) -> None:
    assert (await client.get("/metrics")).status_code == 404
    assert (await client.get("/metrics", headers={"x-internal-token": "wrong"})).status_code == 404


async def test_requests_are_counted_by_route_template_never_by_path(app, client: httpx.AsyncClient) -> None:
    token = app.state.settings.health_deep_token.get_secret_value()
    await client.get("/health")
    await client.get("/admin/api/institutions/inst_" + "Z" * 22 + "/bots")  # no session: 401
    await client.get("/nothing/here/inst_secret")
    body = (await client.get("/metrics", headers={"x-internal-token": token})).text
    assert 'justbot_http_requests_total{method="GET",route="/health",status_class="2xx"}' in body
    assert 'route="/admin/api/institutions/{institution_id}/bots"' in body
    assert 'route="unmatched"' in body
    assert "inst_" not in body and "secret" not in body


def test_a_trace_counts_its_stages_outcome_and_flag_names() -> None:
    before = metrics.RAG_REFUSALS.labels("no_sources")._value.get()
    trace = Trace(
        pipeline_j="j2",
        timings_ms={"retrieve": 120, "generate": 900},
        ttft_ms=400,
        refusal_reason="no_sources",
        flags=["prompt_leak", "prompt_leak:canary", "policy:Some Text"],
        tokens_in=10,
        tokens_out=5,
    )
    metrics.observe_trace(trace)
    assert metrics.RAG_REFUSALS.labels("no_sources")._value.get() == before + 1
    body = metrics.exposition().decode()
    assert 'justbot_rag_stage_seconds_count{stage="retrieve"}' in body
    assert 'justbot_rag_flags_total{flag="prompt_leak"}' in body
    assert 'justbot_rag_flags_total{flag="policy"}' in body
    assert "Some Text" not in body and "canary" not in body


@given(st.text(max_size=80))
def test_a_label_is_a_code_token_or_other(value: str) -> None:
    out = metrics.label(value)
    assert out == "other" or (out == value and len(value) <= 48 and value.isascii() and value == value.lower())
