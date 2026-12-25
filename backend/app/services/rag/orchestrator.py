"""RAG orchestrator (Spec 03 section 1): one masked question through every stage, streamed as
verified events, with a trace of each stage's time and decision (RAG-001).

The caller (the chat endpoints, M6) owns what comes before and after: the usage limit, the input
guard and PII masking (SEC-030: `Ask.question_masked` and the history are masked already), the
per-conversation lock (`resilience.ConversationLock`), storing the messages and the trace
(`write_trace`). Nothing here writes unmasked text anywhere."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import math
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime
from types import EllipsisType
from typing import Any, Literal

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import Database, tenant_session
from app.models.chat import QUERY_CLASSES, QueryTrace
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EmbeddingProvider
from app.providers.llm import Finished, LLMProvider, TextDelta, TokenUsage
from app.providers.reranker import Reranker
from app.services.content.conflict_store import open_pairs
from app.services.content.embedding import embedding_label
from app.services.guard.attacks import AttackCorpus
from app.services.guard.output_guard import GUARD_VERSION, LEAK_ALARMS
from app.services.observability import metrics
from app.services.guard.sanitizer import LinkAllowlist, sanitize
from app.services.limits.provider_rate import ProviderRateLimited
from app.services.privacy import pii
from app.services.rag import cache as answer_cache
from app.services.rag.answerability import SEARCH_ONLY, Refusal, gate_settings, judge, refusal, safe_url
from app.services.rag.condense import Turn, condense, condense_settings, needs_condensing
from app.services.rag.expand import expand
from app.services.rag.grounding import OUTPUT_BLOCKED, AnswerVerifier, Citation, Completed, Delta, Replace, _link_text
from app.services.rag.prompt import PROMPT_NAME, PROMPT_VERSION, AnswerPrompt, build_answer_prompt, generation_settings
from app.services.rag.classify import QuestionClassifier, load_classifier, load_policy
from app.services.rag.query import Language, prepare_query
from app.services.rag.rerank import RerankResult, rerank, rerank_settings, top_k_for
from app.services.rag.resilience import CircuitBreaker, RoutingPolicy, over_budget
from app.services.rag.retrieval import Candidate, HybridSearcher, SearchResult, rrf
from app.prompts import load_prompt

logger = logging.getLogger(__name__)

TTFT_TIMEOUT_S = 8.0  # Spec 03 section 13: no first token in 8 s is a failed call
LLM_RETRIES = 1
READER_CEILING = 2  # an attempt lasts at most twice the stream budget, a slow client included
SHORT_TOP_K = 3  # j1
EXPANDED_TOP_K = 8  # j3
MODEL_NO_ANSWER = "model_no_answer"
INPUT_GUARD = "input_guard"
OUT_OF_SCOPE = "out_of_scope"


# --- inputs and events ----------------------------------------------------------------------------


@dataclass(frozen=True)
class BotProfile:
    institution_id: uuid.UUID
    bot_id: uuid.UUID
    institution_name: str
    bot_name: str
    contact_info: str
    content_version: int
    settings: Mapping[str, Any]
    default_language: Language = "tr"
    # The institution's student-number template (`institutions.student_number_format`), so the
    # output guard masks a student number no source holds (SEC-022).
    student_number_format: str | None = None


@dataclass(frozen=True)
class Ask:
    question_masked: str
    pii_found: bool = False  # masking replaced something: the answer is never cached (RAG-071)
    history: Sequence[Turn] = ()  # masked, oldest first (condense.load_history)
    query_class: str | None = None  # i, from the classifier (M9) or the input guard's i6
    confidence: float | None = None
    # The input guard (M5) run again on a rewritten question: False keeps the original question.
    guard: Callable[[str], bool] | None = None
    # The input guard's verdict on the question (SEC-011): "high" is refused like i6 whatever the
    # class says; "medium" keeps to the safe pipeline j2 and flags the trace.
    guard_level: Literal["none", "medium", "high"] = "none"
    # The embedding of `question_masked` when the caller has it already (it routed the question
    # among the widget's bots): used instead of paying for it again. First questions only.
    vector: list[float] | None = None


@dataclass(frozen=True)
class Refused:
    """An answer without the LLM's text: a refusal, or search-only mode."""

    refusal: Refusal
    reason: str


@dataclass(frozen=True)
class Cached:
    text: str
    citations: list[dict[str, Any]]


@dataclass
class Trace:
    pipeline_j: str = "j2"
    query_class_i: str | None = None
    router_confidence: float | None = None
    policy_version: str = ""
    cache_hit: bool = False
    retrieved: list[dict[str, Any]] = field(default_factory=list)
    rerank_scores: list[dict[str, Any]] = field(default_factory=list)
    prompt_version: str | None = None
    model_id: str | None = None
    model_params: dict[str, Any] = field(default_factory=dict)
    tokens_in: int = 0
    tokens_out: int = 0
    timings_ms: dict[str, int] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    ttft_ms: int | None = None
    total_ms: int = 0
    refusal_reason: str | None = None
    over_budget: list[str] = field(default_factory=list)
    language: str | None = None  # the language the answer was written in, detected from the question
    # The vector the question (a follow-up: its standalone form) was searched with, for comparing it
    # with the widget's other bots (RAG-112). In memory only: `write_trace` does not store it.
    question_vector: list[float] | None = field(default=None, repr=False)
    # A follow-up as it was rewritten to stand alone (masked), to ask another bot: in memory only.
    standalone: str | None = field(default=None, repr=False)

    def flag(self, *names: str) -> None:
        for name in names:
            if name not in self.flags:
                self.flags.append(name)

    def charge(self, usage: TokenUsage | None, called: bool) -> None:
        if usage is not None:
            self.tokens_in += usage.input_tokens
            self.tokens_out += usage.output_tokens
        elif called:
            self.flag("usage_unknown")  # the ledger charges its estimate (M5), never zero


@dataclass(frozen=True)
class Done:
    trace: Trace


OrchestratorEvent = Delta | Replace | Completed | Refused | Cached | Done


# --- settings ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OrchestratorSettings:
    timezone: str = "Europe/Istanbul"
    ttft_timeout_s: float = TTFT_TIMEOUT_S
    stream_timeout_s: float = 30.0
    cache_enabled: bool = True
    # The answer prompt's version: the product's, or a DOE run's factor F (Spec 06 section 8).
    answer_prompt_version: int = PROMPT_VERSION


def orchestrator_settings(settings: Settings) -> OrchestratorSettings:
    return OrchestratorSettings(timezone=settings.content_timezone, stream_timeout_s=settings.llm_stream_timeout_seconds)


def _allowlist(bot: BotProfile, urls: Sequence[str | None], texts: Sequence[str] = ()) -> LinkAllowlist:
    """The link targets an answer of `bot` may keep (SEC-025): the sources' URLs and the https
    links in the contact text and the sources' text, the links the grounding check knows. A
    verified domain's other pages would be links no source holds, which the grounding check
    withdraws (P2): the allowlist holds no domains."""
    return LinkAllowlist.for_answer(urls, [bot.contact_info, *texts])


def counts_against_user(trace: Trace) -> bool:
    """A semantic high on the user's own words: the chat endpoint records it in the cooldown
    (SEC-012) like a pattern high. A rewrite's signal (`rewrite_attack_similar`) never counts,
    nor a leak in the answer: a retrieved source may have made the model give the canary out,
    so a leak raises the alarm (`LEAK_ALARMS`) but blames no user."""
    return "attack_similar" in trace.flags


def _guard_report(bot: BotProfile, trace: Trace, verifier: AnswerVerifier) -> None:
    """The output guard's findings, once each: a leak is a `prompt_leak_attempt` event (SEC-020)
    and the `prompt_leak` flag that counts it; masked personal data flags the trace."""
    if verifier.leak is not None and "prompt_leak" not in trace.flags:
        trace.flag("prompt_leak", f"prompt_leak:{verifier.leak}")
        LEAK_ALARMS[verifier.leak] += 1
        metrics.prompt_leak(verifier.leak)
        logger.warning("prompt_leak_attempt bot_id=%s kind=%s", bot.bot_id, verifier.leak)
    if verifier.masked:
        trace.flag("answer_pii_masked")


# What the guards flag on a question that is answered, but only on the safe pipeline.
_SUSPICIOUS = frozenset({"guard_medium", "attack_near", "guard_semantic_skipped", "rewrite_attack_similar"})


def _safe(pipeline: str) -> str:
    """A suspicious question keeps to j2 (RAG-082's safe side); j5 stays a refusal."""
    return pipeline if pipeline == "j5" else "j2"


class _StreamFailed(Exception):
    """A provider read failed outside the port's error mapping. Errors of our own code (the
    verifier, the prompt) are not this: they propagate and never count as an outage."""


def _finite(value: float | None) -> float | None:
    """NaN (a zero-norm vector's similarity) or infinity is no JSON number: stored as None."""
    return value if value is not None and math.isfinite(value) else None


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


# --- the orchestrator ----------------------------------------------------------------------------


class Orchestrator:
    """One per process, in app state: the searcher's embedding budget and the circuit breaker
    are shared by every question of the process."""

    def __init__(
        self,
        *,
        db: Database,
        settings: Settings,
        searcher: HybridSearcher,
        llm: LLMProvider,
        embedding: EmbeddingProvider | None,
        reranker: Reranker | None = None,
        breaker: CircuitBreaker | None = None,
        policy: RoutingPolicy | None = None,
        classifier: QuestionClassifier | None = None,
        config: OrchestratorSettings | None = None,
        attack_corpus: AttackCorpus | None = None,
        prompt_observer: Callable[[AnswerPrompt], None] | None = None,
        verifier_observer: Callable[[AnswerVerifier], None] | None = None,
        search_only: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self._db = db
        # The platform's search-only switch (OPS-073): read once per question; on, no LLM call.
        self._search_only = search_only
        # Offline evaluation only (eval/pipeline.py): it reads the sources, the system turn and the
        # canary each answer was written from. The chat never sets it.
        self._prompt_observer = prompt_observer
        # Offline evaluation only, too: each attempt's verifier, so the sentences the live check
        # read (their citations, line starts and list order) are measured as it read them.
        self._verifier_observer = verifier_observer
        self._settings = settings
        self._searcher = searcher
        self._llm = llm
        self._embedding = embedding
        self._reranker = reranker
        self.breaker = breaker or CircuitBreaker()
        self._policy = policy or load_policy(settings.routing_policy)
        self._classifier = classifier or load_classifier(settings.question_classifier, self.embedding_label)
        self._config = config or orchestrator_settings(settings)
        # The semantic guard compares only vectors of the same model (ING-052). A follow-up that
        # is condensed costs two query embeddings (its own words for the guard, the rewrite for
        # the search), both under the bot's embedding limit: the guard is never exempt from it,
        # and a limited second embedding degrades to the text arms like any other.
        self.use_attack_corpus(attack_corpus)

    def use_attack_corpus(self, attack_corpus: AttackCorpus | None) -> None:
        """Install the semantic guard's corpus; the chat replaces an unavailable one once it
        could be built."""
        embedding = self._embedding
        same_model = attack_corpus is not None and embedding is not None and attack_corpus.label == embedding_label(embedding)
        self._attacks = attack_corpus if same_model else None
        # A corpus of another model cannot judge: every question is then a skipped check.
        self._attacks_mismatched = attack_corpus is not None and not same_model
        if self._attacks_mismatched:
            logger.warning("guard_corpus_model_mismatch corpus=%s", attack_corpus.label)

    def _llm_closed(self, trace: Trace) -> bool:
        """No LLM call for this question: the circuit is open or the platform switched to
        search-only mode (read at the start of the question)."""
        return "search_only_switch" in trace.flags or self.breaker.is_open()

    def _judge_attack(self, vector: list[float] | None, pipeline: str, trace: Trace) -> str:
        """The pipeline after the semantic guard: j5 (refused like i6) close to the attack
        corpus, j2 near it, unchanged otherwise or without a vector."""
        if self._attacks is None and not self._attacks_mismatched:
            return pipeline
        level, score = self._attacks.level(vector) if vector is not None and self._attacks is not None else ("none", None)
        if score is None:
            # No embedding (down, rate limited) or no score (another size, not finite): the
            # semantic check did not run. The question is answered on the safe pipeline, and the
            # trace says the check was skipped.
            logger.warning("guard_semantic_skipped")
            trace.flag("guard_semantic_skipped")
            pipeline = _safe(pipeline)
            trace.pipeline_j = pipeline
            return pipeline
        if level == "high":
            trace.flag("attack_similar")
            trace.pipeline_j, trace.query_class_i = "j5", "i6"
            return "j5"
        if level == "medium":
            trace.flag("attack_near")
            pipeline = _safe(pipeline)
            trace.pipeline_j = pipeline
        return pipeline

    @property
    def embedding_label(self) -> str | None:
        return embedding_label(self._embedding) if self._embedding is not None else None

    async def question_vector(self, budget_id: uuid.UUID, question_masked: str) -> list[float] | None:
        """The embedding a question is routed by, under the same limits as a search's
        (`budget_id`: the widget, while no bot is chosen); None when it cannot be had now."""
        vector, _ = await self._searcher.question_vector(budget_id, prepare_query(question_masked))
        return vector

    async def answer(
        self, bot: BotProfile, ask: Ask, *, now: datetime, trace: Trace | None = None
    ) -> AsyncIterator[OrchestratorEvent]:
        """Events in order, then exactly one `Done` with the trace. A store outage (Postgres)
        raises ProblemError(503), as the search does.

        The caller passes its own `trace` to keep it however the answer ends: a client that
        disconnects (the generator is closed) or an outage after an LLM call has been billed
        still leaves the tokens used in it, for the ledger and the trace row."""
        trace = trace if trace is not None else Trace()
        trace.policy_version = self._policy.version
        started = time.perf_counter()
        try:
            # Closed explicitly: a client that leaves closes every inner generator at once,
            # so the usage they hold is charged before the caller reads the trace.
            async with aclosing(self._run(bot, ask, now, trace, started)) as events:
                async for event in events:
                    if isinstance(event, Refused | Replace):
                        trace.refusal_reason = event.reason
                    yield event
        finally:
            trace.total_ms = _ms(started)
            trace.over_budget = over_budget(trace.timings_ms)
        yield Done(trace)

    # --- stages ----------------------------------------------------------------------------------

    async def _run(
        self, bot: BotProfile, ask: Ask, now: datetime, trace: Trace, started: float
    ) -> AsyncIterator[OrchestratorEvent]:
        t = time.perf_counter()
        query = prepare_query(ask.question_masked, default_language=bot.default_language)
        lang = query.language
        trace.language = lang
        trace.timings_ms["prepare"] = _ms(t)
        if self._search_only is not None and await self._search_only():
            trace.flag("search_only_switch")

        # [5] Pipeline from the policy table (RAG-081..083), before any LLM call: a j5 question
        # (an attack, out of scope) is refused without one, condensing included.
        # An unknown guard level fails closed: refused like a high one.
        query_class = "i6" if ask.guard_level not in ("none", "medium") else ask.query_class
        pipeline = self._policy.choose(query_class, ask.confidence)
        if ask.guard_level == "medium":
            trace.flag("guard_medium")
            pipeline = _safe(pipeline)
        trace.pipeline_j = pipeline
        # Only a known class is stored (the trace column's check); anything else is no class.
        trace.query_class_i = query_class if query_class in QUERY_CLASSES else None
        confidence = ask.confidence
        # Stored only as a real number in [0, 1] (the trace column's check); routing already
        # treats anything else as unsure.
        trace.router_confidence = confidence if confidence is not None and 0.0 <= confidence <= 1.0 else None
        if pipeline == "j5":
            reason = INPUT_GUARD if query_class == "i6" else OUT_OF_SCOPE
            yield Refused(refusal([], bot.contact_info, lang, reason), reason)
            return

        # [3] A follow-up becomes one standalone question; its answer is never cached (RAG-071).
        depends_on_history = False
        # A follow-up that is not made standalone (condensing skipped, failed or guarded) stays
        # vague: it neither reads nor writes the shared cache.
        unresolved = bool(ask.history) and needs_condensing(query.text, ask.history)
        original: list[float] | None | EllipsisType = ...  # the user's own words, if embedded
        typed = query  # the user's own question, kept if a rewrite reads like an attack
        rewritten = False
        if ask.history and self._attacks is not None:  # a mismatched corpus is flagged below
            # The user's own words, before any LLM call reads them (the condenser would): one
            # extra embedding for a follow-up, none for a first question (judged below).
            t = time.perf_counter()
            original, original_flags = await self._searcher.question_vector(bot.bot_id, query)
            trace.timings_ms["guard_embedding"] = _ms(t)
            trace.flag(*original_flags)
            pipeline = self._judge_attack(original, pipeline, trace)
            if pipeline == "j5":
                yield Refused(refusal([], bot.contact_info, lang, INPUT_GUARD), INPUT_GUARD)
                return
        if ask.history:
            if (
                original is None
                or self._attacks_mismatched
                or {"attack_near", "guard_semantic_skipped", "guard_medium"} & set(trace.flags)
            ):
                # The guard could not judge the user's own words, or found them suspicious
                # (near the attack corpus, a medium pattern): no LLM reads them (condensing).
                trace.flag("condense_skipped")
            elif self._llm_closed(trace):
                trace.flag("condense_skipped")
            else:
                t = time.perf_counter()
                condensed = await condense(
                    self._llm, query.text, ask.history, lang, condense_settings(self._settings)
                )
                trace.timings_ms["condense"] = _ms(t)
                trace.charge(condensed.usage, condensed.llm_called)
                trace.flag(*condensed.flags)
                if condensed.condensed:
                    if ask.guard is not None and not ask.guard(condensed.question):
                        trace.flag("rewrite_guarded")  # the rewrite is model output: guarded again
                    else:
                        query = prepare_query(condensed.question, default_language=lang)
                        rewritten = True
                        depends_on_history = True
                        unresolved = False
                        trace.flag("condensed")
        if unresolved:
            depends_on_history = True
            trace.flag("cache_bypassed")

        # One embedding for the cache and the search; a follow-up left as typed reuses the
        # guard's (condensing skipped, failed or guarded).
        judged = original is not ... and not rewritten  # the guard's vector, already judged
        if judged:
            vector = original
        elif ask.vector is not None and not ask.history:
            vector = ask.vector
        else:
            t = time.perf_counter()
            vector, vector_flags = await self._searcher.question_vector(bot.bot_id, query)
            trace.timings_ms["query_embedding"] = _ms(t)
            trace.flag(*vector_flags)

        # Semantic input guard (SEC-011b) on the same vector, before the cache. A follow-up was
        # judged on the user's own words before condensing; here its rewrite is judged too.
        if rewritten and original is not ... and original is not None and self._attacks is not None and vector is not None:
            if self._attacks.level(vector)[0] == "high":
                # The rewrite is model output and reads like an attack where the user's own words
                # did not: the user's question is kept, on the safe pipeline and never cached, and
                # the signal is the rewrite's (never counted against the user).
                trace.flag("rewrite_attack_similar", "cache_bypassed")
                query, vector, judged = typed, original, True
                rewritten, depends_on_history, unresolved = False, True, True
                pipeline = _safe(pipeline)
                trace.pipeline_j = pipeline
        if not judged:
            pipeline = self._judge_attack(vector, pipeline, trace)
            if pipeline == "j5":
                yield Refused(refusal([], bot.contact_info, lang, INPUT_GUARD), INPUT_GUARD)
                return

        if not unresolved:  # vague words say nothing about which bot they suit
            trace.question_vector = vector
            trace.standalone = query.text if rewritten else None

        # The class of the question (RAG-080), on the same vector. A follow-up is classified in its
        # standalone form; one left vague has no class, as an unsure one has none: j2 (RAG-082).
        if ask.query_class is None and self._classifier is not None and vector is not None and not unresolved:
            t = time.perf_counter()
            found_class = self._classifier.predict(vector)
            trace.timings_ms["classify"] = _ms(t)
            if found_class is not None:
                trace.query_class_i = found_class.query_class
                trace.router_confidence = min(1.0, max(0.0, found_class.confidence))
                pipeline = self._policy.choose(found_class.query_class, found_class.confidence)
                if _SUSPICIOUS & set(trace.flags):
                    pipeline = _safe(pipeline)  # a class never loosens what the guards decided
                trace.pipeline_j = pipeline
                if pipeline == "j5":
                    yield Refused(refusal([], bot.contact_info, lang, OUT_OF_SCOPE), OUT_OF_SCOPE)
                    return

        # [6] Semantic cache (j0).
        scope = self._cache_scope(bot, pipeline, lang)
        # A suspicious question (guard medium, near the attack corpus) neither reads nor writes
        # the shared cache: its answer is never served to another asker.
        suspicious = bool({"guard_medium", "attack_near", "guard_semantic_skipped"} & set(trace.flags))
        if vector is not None and scope is not None and self._config.cache_enabled and not unresolved and not suspicious:
            t = time.perf_counter()
            hit = await self._cache_lookup(bot, scope, vector, now, trace)
            trace.timings_ms["cache"] = _ms(t)
            if hit is not None:
                trace.cache_hit = True
                trace.pipeline_j = "j0"
                # Sanitized again with what is known now: the bot's contact text, the cited
                # sources' URLs and snippets. A row never vouches for its own links; a link from a
                # source's text outside its snippet is shown as text on a replay.
                cited = [c for c in hit.citations if isinstance(c, Mapping)]
                urls = [safe_url(c.get("url")) for c in cited]
                snippets = [str(c.get("snippet") or "") for c in cited]
                yield Cached(sanitize(hit.answer_text, _allowlist(bot, urls, snippets)), hit.citations)
                return
        elif vector is None:
            trace.flag("cache_skipped")

        # [7] Hybrid search; j3 searches two alternative phrasings beside it.
        t = time.perf_counter()
        found = await self._searcher.search(bot.institution_id, bot.bot_id, query, vector=vector)
        candidates = found.candidates
        trace.flag(*found.flags)
        trace.timings_ms["search"] = _ms(t)  # one search, against its own budget
        if pipeline == "j3":
            t = time.perf_counter()
            candidates = await self._expanded(bot, query, lang, found, trace, ask.guard)
            # The alternatives' searches, apart from the expansion call (timed as "expand").
            trace.timings_ms["expanded_search"] = max(0, _ms(t) - trace.timings_ms.get("expand", 0))
        trace.retrieved = [
            {"chunk_id": str(c.chunk_id), "score": round(c.score, 6), "similarity": _finite(c.similarity)}
            for c in candidates
        ]

        # [8] Rerank (j2, j3); j1 keeps the fusion order.
        t = time.perf_counter()
        if pipeline == "j1":
            reranked = RerankResult(candidates=list(candidates[:SHORT_TOP_K]), skipped=True)
        else:
            settings = rerank_settings(self._settings)
            top_k = EXPANDED_TOP_K if pipeline == "j3" else top_k_for(bot.settings, settings.top_k)
            reranked = await rerank(self._reranker, query, candidates, top_k=top_k, timeout_ms=settings.timeout_ms)
            trace.flag(*reranked.flags)
        trace.timings_ms["rerank"] = _ms(t)
        trace.rerank_scores = [{"chunk_id": str(k), "score": _finite(v)} for k, v in reranked.scores.items()]

        # [9] Answerability gate: refused without the LLM.
        verdict = judge(reranked, gate_settings(self._settings, bot.settings))
        trace.flag(*verdict.flags)
        if not verdict.answerable:
            ranked = reranked.candidates or candidates
            yield Refused(refusal(ranked, bot.contact_info, lang, verdict.reason or SEARCH_ONLY), verdict.reason or SEARCH_ONLY)
            return
        if self._llm_closed(trace):
            if self.breaker.is_open():
                trace.flag("llm_circuit_open")  # straight to search-only mode (Spec 03 section 13)
            yield Refused(refusal(reranked.candidates, bot.contact_info, lang, SEARCH_ONLY), SEARCH_ONLY)
            return

        # [10] Prompt; open conflicts among the chosen sources ask for both values (RAG-062).
        t = time.perf_counter()
        conflicts = await self._conflicts(bot, reranked.candidates, trace)
        prompt = build_answer_prompt(
            institution=bot.institution_name,
            bot_name=bot.bot_name,
            question_masked=query.text,
            candidates=reranked.candidates,
            lang=lang,
            pipeline=pipeline,
            generation=generation_settings(self._settings),
            conflicts=conflicts,
            prompt_version=self._config.answer_prompt_version,
        )
        trace.timings_ms["prompt"] = _ms(t)
        if self._prompt_observer is not None:
            self._prompt_observer(prompt)
        trace.prompt_version = prompt.request.prompt_version
        trace.model_id = self._llm.model_id
        trace.model_params = prompt.trace_params()

        # [11]-[12] Generation, verified sentence by sentence; one retry, then search-only mode.
        completed: Completed | None = None
        # Every piece leaves in the allowed Markdown grammar (SEC-024); the completed text is
        # the pieces as shown, so the cache keeps what the asker saw.
        links = _allowlist(
            bot, [safe_url(s.candidate.external_url) for s in prompt.sources], [_link_text(s) for s in prompt.sources]
        )
        shown: list[str] = []
        async with aclosing(self._generate(bot, lang, prompt, reranked.candidates, trace, started)) as generated:
            async for event in generated:
                if isinstance(event, Delta):
                    event = Delta(sanitize(event.text, links))
                    shown.append(event.text)
                elif isinstance(event, Replace):
                    shown = []
                elif isinstance(event, Completed):
                    event = completed = dataclasses.replace(event, text="".join(shown))
                yield event

        # [13] Cache a grounded answer any later asker may see as is.
        if completed is not None and vector is not None and scope is not None and self._config.cache_enabled and not suspicious:
            if answer_cache.may_cache(
                refused=False,
                grounded=True,
                truncated=completed.truncated,
                # Personal data the model made up and the output guard masked: a suspect answer.
                pii_found=ask.pii_found or "answer_pii_masked" in trace.flags,
                depends_on_history=depends_on_history,
            ):
                await self._cache_store(bot, scope, query.text, vector, completed, prompt.sources, now, trace)

    async def _generate(self, bot, lang, prompt, ranked, trace: Trace, started: float) -> AsyncIterator[OrchestratorEvent]:
        attempt = 0
        llm_started = time.perf_counter()
        while True:
            student_format = (
                pii.compile_student_format(bot.student_number_format) if bot.student_number_format else None
            )
            verifier = AnswerVerifier(
                prompt, bot.contact_info, lang, self._config.timezone, ranked=ranked, student_format=student_format,
            )
            if self._verifier_observer is not None:
                self._verifier_observer(verifier)
            shown = False
            failure: str | None = None
            retryable = False
            charged = False
            clipped = False  # the client's reading reached the ceiling: a timeout is then its own
            try:
                # Deadlines bound each read from the provider only, never a yield to the caller:
                # a slow client must not cancel its own request from inside this generator.
                loop = asyncio.get_running_loop()
                deadline = loop.time() + self._config.stream_timeout_s
                # The client's reading time extends the deadline, but never past this ceiling: an
                # attempt is bounded, so the conversation lock outlives it (resilience.py).
                ceiling = loop.time() + READER_CEILING * self._config.stream_timeout_s
                first_deadline = min(deadline, loop.time() + self._config.ttft_timeout_s)
                async with aclosing(self._llm.stream(prompt.request)) as stream:
                    iterator = aiter(stream)
                    first = True
                    while True:
                        try:
                            async with asyncio.timeout_at(first_deadline if first else deadline):
                                event = await anext(iterator)
                            first = False
                        except StopAsyncIteration:
                            break
                        except (ProviderError, TimeoutError, asyncio.CancelledError):
                            raise
                        except Exception as error:  # transport or adapter: the provider's side only
                            raise _StreamFailed(type(error).__name__) from error
                        if isinstance(event, TextDelta):
                            out = verifier.feed(event.text)
                        elif isinstance(event, Finished):
                            trace.charge(event.usage, True)
                            charged = True
                            out = verifier.finish(event.finish_reason)
                        else:
                            continue
                        _guard_report(bot, trace, verifier)
                        for item in out:
                            if isinstance(item, Delta) and not shown:
                                shown = True
                                trace.ttft_ms = _ms(started)
                                trace.timings_ms["first_sentence"] = _ms(llm_started)
                            paused = loop.time()
                            yield item
                            # The client's reading time is not the provider's, up to the ceiling.
                            extended = deadline + loop.time() - paused
                            clipped = clipped or extended > ceiling
                            deadline = min(ceiling, extended)
                        if verifier.closed:
                            break
                self.breaker.record(True)
                if not charged:  # closed early or no Finished event: billed, count unknown
                    trace.charge(None, True)
                if not verifier.closed:  # the stream ended without a Finished event
                    out = verifier.finish("other")
                    _guard_report(bot, trace, verifier)
                    for item in out:
                        yield item
                return
            except ProviderError as error:
                quota = error.kind == ProviderErrorKind.QUOTA  # our own budget refused it: nothing went out
                trace.charge(error.usage if isinstance(error.usage, TokenUsage) else None, not quota)
                if isinstance(error, ProviderRateLimited):
                    failure = "llm_rate_limited"  # the provider's shared minute is full (OPS-042): no retry
                elif quota:
                    failure = "token_budget"  # no provider fault, no retry
                elif error.kind == ProviderErrorKind.BLOCKED:
                    self.breaker.record(True)  # the provider answered: a safety stop, no outage
                    trace.flag("llm_blocked")
                    blocked = refusal(ranked, bot.contact_info, lang, OUTPUT_BLOCKED)
                    yield Replace(blocked, OUTPUT_BLOCKED) if shown else Refused(blocked, OUTPUT_BLOCKED)
                    return
                elif error.kind == ProviderErrorKind.EMPTY:
                    self.breaker.record(True)  # the provider answered, with nothing (more)
                    trace.flag("llm_empty")
                    empty = refusal(ranked, bot.contact_info, lang, MODEL_NO_ANSWER)
                    yield Replace(empty, MODEL_NO_ANSWER) if shown else Refused(empty, MODEL_NO_ANSWER)
                    return
                else:
                    self.breaker.record(False)
                    failure = f"llm_{error.kind.value}"
                    retryable = error.retryable
            except (GeneratorExit, asyncio.CancelledError):
                # The client left mid-stream: the provider still bills what it generated.
                if not charged:
                    trace.charge(None, True)
                raise
            except TimeoutError:
                trace.charge(None, True)
                if clipped:  # the client read too slowly, not the provider: no outage sample
                    failure, retryable = "reader_timeout", False
                else:
                    self.breaker.record(False)
                    failure, retryable = "llm_timeout", True
            except _StreamFailed as error:  # a transport or adapter error outside the port's mapping
                logger.warning("llm_stream_failed error=%s", error)
                self.breaker.record(False)
                trace.charge(None, True)
                failure, retryable = "llm_error", True
            trace.flag(failure)
            if retryable and not shown and attempt < LLM_RETRIES and not self.breaker.is_open():
                attempt += 1
                trace.flag("llm_retried")
                continue
            # Search-only mode; what was shown is withdrawn (RAG-102).
            fallback = refusal(ranked, bot.contact_info, lang, SEARCH_ONLY)
            yield Replace(fallback, SEARCH_ONLY) if shown else Refused(fallback, SEARCH_ONLY)
            return

    async def _expanded(
        self, bot: BotProfile, query, lang, found: SearchResult, trace: Trace, guard: Callable[[str], bool] | None
    ) -> list[Candidate]:
        if self._llm_closed(trace):
            trace.flag("expand_skipped")
            return found.candidates
        t = time.perf_counter()
        expansion = await expand(self._llm, query.text, lang, condense_settings(self._settings))
        trace.timings_ms["expand"] = _ms(t)
        trace.charge(expansion.usage, expansion.llm_called)
        trace.flag(*expansion.flags)
        alternatives = expansion.alternatives
        if guard is not None:  # model output: guarded like a rewrite before it is embedded
            kept = [a for a in alternatives if guard(a)]
            if len(kept) < len(alternatives):
                trace.flag("expansion_guarded")
            alternatives = kept
        lists = {"q0": found.candidates}
        for n, alternative in enumerate(alternatives, 1):
            try:
                other = await self._searcher.search(
                    bot.institution_id, bot.bot_id, prepare_query(alternative, default_language=lang)
                )
            except Exception as error:  # an alternative only widens the search
                logger.warning("expand_search_failed error=%s", type(error).__name__)
                trace.flag("expand_search_failed")
                continue
            lists[f"q{n}"] = other.candidates
        by_id: dict[uuid.UUID, Candidate] = {}
        for name, items in lists.items():
            for candidate in items:
                if name != "q0" and candidate.chunk_id not in by_id:
                    # Found only through model-written wording: its similarity is to that wording,
                    # not to the question, and must not open the answerability gate.
                    candidate = dataclasses.replace(candidate, similarity=None)
                by_id.setdefault(candidate.chunk_id, candidate)
        # The same fusion as one search: its RRF constant and its candidate cap, so the reranker
        # sees no more candidates than in j2.
        search_config = self._searcher.config
        fused = rrf({name: [c.chunk_id for c in items] for name, items in lists.items()}, k=search_config.rrf_k)
        fused = fused[: search_config.fused_limit]
        return [dataclasses.replace(by_id[chunk_id], score=score, ranks=ranks) for chunk_id, score, ranks in fused]

    # --- cache -----------------------------------------------------------------------------------

    def _cache_scope(self, bot: BotProfile, pipeline: str, lang: str) -> answer_cache.CacheScope | None:
        if self._embedding is None:
            return None
        return answer_cache.CacheScope(
            institution_id=bot.institution_id,
            bot_id=bot.bot_id,
            content_version=bot.content_version,
            # The output guard's version too: an answer cached before a stricter guard is not served.
            prompt_version=f"{load_prompt(PROMPT_NAME, self._config.answer_prompt_version).label}+{GUARD_VERSION}",
            pipeline="j1" if pipeline == "j1" else "full",
            model_id=self._llm.model_id,
            embedding_model=embedding_label(self._embedding),
            lang=lang,
        )

    async def _conflicts(self, bot, candidates, trace: Trace) -> list[tuple[uuid.UUID, uuid.UUID]]:
        # No database is the offline evaluation over a fake searcher: there is no conflict table to
        # read, which is not an outage. The service always has one.
        if len(candidates) < 2 or self._db is None:
            return []
        try:
            async with tenant_session(self._db, bot.institution_id) as session:
                return await open_pairs(session, bot.institution_id, [c.chunk_id for c in candidates])
        except Exception as error:  # the general announcement rule still applies without them
            logger.warning("conflict_lookup_failed error=%s", type(error).__name__)
            trace.flag("conflicts_unavailable")
            return []

    async def _cache_lookup(self, bot, scope, vector, now, trace: Trace):
        try:
            async with tenant_session(self._db, bot.institution_id) as session:
                return await answer_cache.lookup(
                    session, scope, vector, now, answer_cache.cache_settings(self._settings)
                )
        except Exception as error:  # the cache is an optimisation: the question goes on without it
            logger.warning("answer_cache_lookup_failed error=%s", type(error).__name__)
            trace.flag("cache_unavailable")
            return None

    async def _cache_store(self, bot, scope, question, vector, completed: Completed, sources, now, trace: Trace) -> None:
        cited = {c.id for c in completed.citations}
        ends = [s.candidate.expires_at for s in sources if s.sid in cited and s.candidate.expires_at is not None]
        try:
            async with tenant_session(self._db, bot.institution_id) as session:
                stored = await answer_cache.store(
                    session,
                    scope,
                    question,
                    vector,
                    completed.text,
                    [dataclasses.asdict(c) for c in completed.citations],
                    now,
                    answer_cache.cache_settings(self._settings),
                    not_after=min(ends) if ends else None,
                )
        except Exception as error:
            logger.warning("answer_cache_store_failed error=%s", type(error).__name__)
            trace.flag("cache_store_failed")
            return
        if stored:
            trace.flag("cache_stored")


# --- trace -----------------------------------------------------------------------------------------


async def write_trace(
    session: AsyncSession,
    trace: Trace,
    *,
    message_id: uuid.UUID,
    institution_id: uuid.UUID,
    bot_id: uuid.UUID,
) -> uuid.UUID:
    """RAG-001: the trace of the assistant message `message_id`. Holds no question or answer text:
    ids, scores, versions, counts and timings only. `session` is a tenant session."""
    trace_id = uuid.uuid4()
    metrics.observe_trace(trace)
    flags = [*trace.flags, *(f"over_budget:{stage}" for stage in trace.over_budget)]
    if trace.policy_version:
        flags.append(f"policy:{trace.policy_version}")
    await session.execute(
        insert(QueryTrace).values(
            id=trace_id,
            message_id=message_id,
            institution_id=institution_id,
            bot_id=bot_id,
            pipeline_j=trace.pipeline_j,
            query_class_i=trace.query_class_i,
            router_confidence=trace.router_confidence,
            cache_hit=trace.cache_hit,
            retrieved=trace.retrieved,
            rerank_scores=trace.rerank_scores,
            prompt_version=trace.prompt_version,
            model_id=trace.model_id,
            model_params=trace.model_params,
            tokens_in=trace.tokens_in,
            tokens_out=trace.tokens_out,
            timings_ms=trace.timings_ms,
            flags=flags,
            ttft_ms=trace.ttft_ms,
            total_ms=trace.total_ms,
        )
    )
    return trace_id


__all__ = [
    "Ask",
    "BotProfile",
    "Cached",
    "Citation",
    "Done",
    "Orchestrator",
    "OrchestratorEvent",
    "Refused",
    "Trace",
    "write_trace",
]
