"""Prometheus metrics of the api (Spec 07 section 5.2, OPS-032).

One registry of our own (not the library's global one), read by `GET /metrics` behind the
internal token. Labels are bounded by the code: route templates, methods, status classes,
stage names, refusal reasons and flag names. Never a user, question, institution or bot value:
per-institution figures belong to the daily usage report (#161), not to labels.
"""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from app.services.ops.schedule import JobState
    from app.services.rag.orchestrator import Trace

REGISTRY = CollectorRegistry(auto_describe=True)
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
# A label value from code: lower-case words, digits, dots and dashes, short. Anything else is
# counted as "other", so no runtime string can grow the series.
_TOKEN = re.compile(r"^[a-z][a-z0-9_.-]{0,47}$")
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"})
_SECONDS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)

HTTP_REQUESTS = Counter(
    "justbot_http_requests", "Requests answered", ("route", "method", "status_class"), registry=REGISTRY
)
HTTP_SECONDS = Histogram(
    "justbot_http_request_seconds", "Time to the response head", ("route",), buckets=_SECONDS, registry=REGISTRY
)
RAG_STAGE_SECONDS = Histogram(
    "justbot_rag_stage_seconds", "Time per RAG stage (RAG-001)", ("stage",), buckets=_SECONDS, registry=REGISTRY
)
RAG_TTFT_SECONDS = Histogram(
    "justbot_rag_ttft_seconds", "Time to the first answer token", buckets=_SECONDS, registry=REGISTRY
)
RAG_ANSWERS = Counter(
    "justbot_rag_answers", "Questions answered by outcome", ("pipeline", "outcome"), registry=REGISTRY
)
RAG_REFUSALS = Counter("justbot_rag_refusals", "Refusals by reason", ("reason",), registry=REGISTRY)
RAG_FLAGS = Counter("justbot_rag_flags", "Trace flags (guards, degradation, rerank skips)", ("flag",), registry=REGISTRY)
LLM_TOKENS = Counter("justbot_llm_tokens", "LLM tokens", ("direction",), registry=REGISTRY)
PROMPT_LEAKS = Counter("justbot_prompt_leaks", "Canary or prompt leaks caught (SEC-020)", ("kind",), registry=REGISTRY)


def label(value: object) -> str:
    """A bounded label value: the token itself, or "other"."""
    text = str(value)
    return text if _TOKEN.fullmatch(text) else "other"


def observe_trace(trace: Trace) -> None:
    """One answered question, from its trace (no text in it: ids, timings, flags)."""
    pipeline = label(trace.pipeline_j)
    outcome = "cache" if trace.cache_hit else ("refused" if trace.refusal_reason else "answered")
    RAG_ANSWERS.labels(pipeline, outcome).inc()
    if trace.refusal_reason:
        RAG_REFUSALS.labels(label(trace.refusal_reason)).inc()
    for stage, ms in trace.timings_ms.items():
        if isinstance(ms, int | float) and not isinstance(ms, bool) and ms >= 0:
            RAG_STAGE_SECONDS.labels(label(stage)).observe(ms / 1000)
    if trace.ttft_ms is not None and trace.ttft_ms >= 0:
        RAG_TTFT_SECONDS.observe(trace.ttft_ms / 1000)
    for flag in trace.flags:
        # "prompt_leak:<kind>" and the like: the name before the colon is the series.
        RAG_FLAGS.labels(label(flag.split(":", 1)[0])).inc()
    if trace.tokens_in > 0:
        LLM_TOKENS.labels("in").inc(trace.tokens_in)
    if trace.tokens_out > 0:
        LLM_TOKENS.labels("out").inc(trace.tokens_out)


def prompt_leak(kind: str) -> None:
    PROMPT_LEAKS.labels(label(kind)).inc()


# Worker health (OPS-060): read from `scheduled_jobs` at each scrape; the job names are fixed in
# the worker's code. A job that never succeeded reads 0, so its staleness alert fires.
JOB_LAST_OK = Gauge(
    "justbot_scheduled_job_last_ok_timestamp_seconds", "Last success of a scheduled job", ("name",), registry=REGISTRY
)
JOB_BACKLOG_SINCE = Gauge(
    "justbot_scheduled_job_backlog_since_timestamp_seconds",
    "Since when a scheduled job's passes stop on their budget with work left (0: none)",
    ("name",),
    registry=REGISTRY,
)
JOB_INTERVAL = Gauge(
    "justbot_scheduled_job_interval_seconds", "Interval of a scheduled job", ("name",), registry=REGISTRY
)


def scheduled_jobs(states: list[JobState]) -> None:
    """Replace the job series: a job no worker runs any more leaves them."""
    JOB_LAST_OK.clear()
    JOB_INTERVAL.clear()
    JOB_BACKLOG_SINCE.clear()
    for state in states:
        name = label(state.name)
        JOB_LAST_OK.labels(name).set(state.last_ok_at.timestamp() if state.last_ok_at else 0)
        JOB_INTERVAL.labels(name).set(state.every_seconds)
        JOB_BACKLOG_SINCE.labels(name).set(state.backlog_since.timestamp() if state.backlog_since else 0)


def exposition() -> bytes:
    return generate_latest(REGISTRY)


class MetricsMiddleware:
    """Counts every HTTP request by its route template (not its path: ids stay out). Pure ASGI,
    so streamed answers are not buffered; the time is taken at the response head."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        # "none": no response head went out (the client left, the server is stopping); never a 5xx.
        status_class = "none"
        left = False

        async def receiving() -> Message:
            nonlocal left
            message = await receive()
            if message["type"] == "http.disconnect":
                left = True
            return message

        async def sending(message: Message) -> None:
            nonlocal status_class
            if message["type"] == "http.response.start":
                status_class = f"{int(message['status']) // 100}xx"
                HTTP_SECONDS.labels(_route(scope)).observe(time.perf_counter() - started)
            await send(message)

        try:
            await self.app(scope, receiving, sending)
        except Exception:
            # Unhandled: Starlette's outer error middleware answers 500 after this one, unless the
            # client had already left (its read or write failed): then nothing was answered.
            if status_class == "none" and not left:
                status_class = "5xx"
            raise
        finally:
            method = scope.get("method", "")
            HTTP_REQUESTS.labels(_route(scope), method if method in _METHODS else "other", status_class).inc()


def _route(scope: Scope) -> str:
    """The matched route's template (`/admin/api/institutions/{institution_id}/bots`), or
    "unmatched" (a 404 of no route, a static file): never the raw path."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) and len(path) <= 160 else "unmatched"
