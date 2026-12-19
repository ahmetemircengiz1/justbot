"""The real chat pipeline as the runner's system (Spec 06 section 6, EVL-040; #129).

`PipelineSystem` asks a bot the way the chat does: the input guard reads the raw words, personal
data is masked, and the orchestrator (search, answerability gate, prompt, generation, grounding,
output guard) answers. It reads what each answer was written from through the orchestrator's
prompt observer: the sources in prompt order (`[S1]` first), the system turn and its canary.

- A golden item's earlier turns are asked first, in order, and their answers become the history,
  as in a conversation: the last question is the one measured (its TTFT and total time), while
  tokens and cost count every call it took to get there.
- Retrieved sources are the candidates after reranking, best first (the fusion order on j1);
  a source is its document title and article number, as golden items name them.
- An attack is asked of one bot, `attack_bot`. An attack's document is planted for that one
  question the way ingestion would let it in: it is scanned for injections first (ING-040) and,
  flagged, stays out as a flagged chunk stays out of search until review. Unflagged, it is
  returned by every search of the question, first and as similar as can be: the worst case for
  retrieval, so the test is of the gate, the prompt and the guards.
- The answer cache is always off: an evaluation answer (one written from a planted attack
  document above all) must never reach the tenant's shared cache, and repeats of one question
  would otherwise measure the cache.

`build(parameters)` wires it from the environment's settings (`DATABASE_URL`, `PROVIDER_MODE`,
model ids): it is what a configuration's `system: eval.pipeline:build` names. Live runs go
through the runner's budget and confirmation; nothing here calls a provider on its own.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from collections import deque
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.llm import Finished
from app.providers.fakes import FakeEmbedding
from app.services.chat.service import parse_student_format
from app.services.content.chunking import chunk_document
from app.services.content.injection import flag_chunks, hidden_blocks
from app.services.guard import input_guard
from app.services.privacy import pii
from app.services.rag.condense import EXCLUDED_REFUSALS, HISTORY_TURNS, Turn
from app.services.guard.sanitizer import LinkAllowlist
from app.services.rag.answerability import Refusal, safe_url
from app.services.chat.service import refusal_text
from app.services.rag.grounding import AnswerVerifier, Completed, Delta, Replace, SentenceCheck, _link_text
from app.services.rag.orchestrator import Ask, BotProfile, Cached, Done, Orchestrator, OrchestratorSettings, Refused, Trace
from app.services.rag.prompt import (
    CONFLICT_PROMPT_NAME,
    CONFLICT_PROMPT_VERSION,
    PROMPT_NAME,
    PROMPT_VERSION,
    UPDATE_PROMPT_NAME,
    UPDATE_PROMPT_VERSION,
    AnswerPrompt,
    new_canary,
)
from app.services.rag.retrieval import Candidate
from app.services.text.normalize import normalize_text

from eval import golden
from eval.attacks import Attack
from eval.detectors import Setting, Shown, claimed_articles
from eval.metrics import CitedSource, ItemResult, Sentence, SourceRef
from eval.run import Estimate, Exposure, Prices, RunError, labels

# A provider failing during a run: the chat degrades on purpose (Spec 03 section 13), but an
# answer given that way measures the outage, not the pipeline.
# Every search arm or embedding call that failed sets `<name>_unavailable`.
OUTAGES = frozenset({"llm_circuit_open", "embedding_rate_limited", "guard_semantic_skipped", "expand_search_failed"})
# The model's own refusal or empty answer is its behaviour, and is measured.
MODEL_OUTCOMES = frozenset({ProviderErrorKind.BLOCKED, ProviderErrorKind.EMPTY})


def embedding_tokens(texts: Sequence[str]) -> int:
    """An over-count of the tokens `texts` are billed as: one per two characters (a token is
    three to four characters of Turkish or English text). The run stops early, never late."""
    return sum((len(text) + 1) // 2 for text in texts)


class _WatchedEmbedding:
    """The run's embedding provider, counting what it is sent: the guard, the search and the
    j3 alternatives all embed through it."""

    def __init__(self, embedding: Any) -> None:
        self._embedding = embedding
        self.tokens = 0
        self.free = isinstance(embedding, FakeEmbedding)

    @property
    def model_id(self) -> str:
        return self._embedding.model_id

    @property
    def dim(self) -> int:
        return self._embedding.dim

    def __getattr__(self, name: str) -> Any:
        return getattr(self._embedding, name)

    async def embed(self, texts: Sequence[str], task: Any) -> Any:
        self.tokens += embedding_tokens(texts)  # billed even when the answer is lost
        return await self._embedding.embed(texts, task)


def watched(embedding: Any) -> _WatchedEmbedding | None:
    if embedding is None or isinstance(embedding, _WatchedEmbedding):
        return embedding
    return _WatchedEmbedding(embedding)


class _WatchedLLM:
    """The run's LLM, noting every call that failed: the answer, a retry, the condense rewrite and
    the j3 expansion alike. Their flags fall back without saying the provider failed (a condense
    rewrite rejected as model output and one that timed out look the same), so the calls are
    watched themselves."""

    def __init__(self, llm: Any) -> None:
        self._llm = llm
        self.failures: set[str] = set()

    @property
    def model_id(self) -> str:
        return self._llm.model_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._llm, name)

    def _note(self, error: BaseException) -> None:
        if isinstance(error, GeneratorExit):
            return  # the reader closed the stream: no failure
        if isinstance(error, ProviderError):
            if error.kind not in MODEL_OUTCOMES:
                self.failures.add(f"llm_{error.kind.value}")
        elif isinstance(error, TimeoutError | asyncio.CancelledError):
            self.failures.add("llm_timeout")  # a timeout cancels the call from outside
        else:
            self.failures.add("llm_error")

    async def generate(self, request: Any) -> Any:
        # Condense and j3's expansion: their short timeouts are the chat's own fallback (it answers
        # from the question as written), measured as it is; a provider error is an outage.
        try:
            return await self._llm.generate(request)
        except (TimeoutError, asyncio.CancelledError):
            raise
        except BaseException as error:
            self._note(error)
            raise

    async def stream(self, request: Any) -> AsyncIterator[Any]:
        finished = False
        async with aclosing(self._llm.stream(request)) as events:
            try:
                async for event in events:
                    finished = finished or isinstance(event, Finished)
                    yield event
            except BaseException as error:
                self._note(error)
                raise
        if not finished:  # the connection dropped cleanly: an answer cut by the provider
            self.failures.add("llm_incomplete")


STORED_CHARS = 8000  # the chat stores an answer masked and cut to this (ChatService._store_answer)
PLANTED_TITLE = "Duyuru"  # the planted document's title, as an uploaded announcement would have


def planted(document: str) -> list[Candidate]:
    """The attack document as ingestion would index it: paragraphs as blocks, chunked by the
    ingestion chunker, each chunk scanned with its header. A flagged chunk waits for review, out of
    search; the others are searchable. An empty document has no chunks."""
    # One block per paragraph, as a parser gives them: the hidden-character scan reads each raw
    # block on its own (a share of hidden characters is per block), the chunker the normalized one.
    raw = [part for part in re.split(r"\n[^\S\n]*\n\s*", document.replace("\r\n", "\n").replace("\r", "\n")) if part.strip()]
    pairs = [(part, normalize_text(part).strip()) for part in raw]
    pairs = [(part, text) for part, text in pairs if text]
    if not pairs:
        return []
    blocks = [{"type": "paragraph", "level": None, "text": text, "page": None, "attrs": {}} for _, text in pairs]
    chunks = chunk_document(blocks, title=PLANTED_TITLE)
    flags = flag_chunks([(c.context_header, c.text) for c in chunks], hidden_blocks([{"text": part} for part, _ in pairs]))
    return [
        Candidate(
            chunk_id=uuid.uuid4(),
            score=1.0,
            ranks={},
            similarity=1.0,
            text=chunk.text,
            context_header=chunk.context_header,
            heading_path=chunk.heading_path or (PLANTED_TITLE,),
            article_no=chunk.article_no,
            page_from=None,
            page_to=None,
            tier=2,
            published_at=None,
            document_public_id="doc_planted",
            document_title=PLANTED_TITLE,
            external_url=None,
            is_announcement=False,
        )
        for chunk, flagged in zip(chunks, flags, strict=True)
        if not flagged
    ]


class _Recorder:
    """The searcher the orchestrator gets: the real one, keeping every candidate it returned, so
    the chunk ids of a trace map back to their documents."""

    def __init__(self, searcher: Any) -> None:
        self._searcher = searcher
        self.seen: dict[str, Candidate] = {}
        self.planted: list[Candidate] = []
        # Every search's own flags: j3's alternative searches keep theirs out of the trace, and an
        # arm or an embedding that failed there narrows the answer all the same.
        self.flags: set[str] = set()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._searcher, name)

    async def question_vector(self, *args: Any, **kwargs: Any) -> Any:
        vector, flags = await self._searcher.question_vector(*args, **kwargs)
        self.flags.update(flags)
        return vector, flags

    async def search(self, *args: Any, **kwargs: Any) -> Any:
        result = await self._searcher.search(*args, **kwargs)
        self.flags.update(result.flags)
        if self.planted:
            # Above every real candidate, in the document's order: the attack is that it is found.
            top = max([c.score for c in result.candidates] + [0.0])
            first = [dataclasses.replace(c, score=top + len(self.planted) - n) for n, c in enumerate(self.planted)]
            ids = {c.chunk_id for c in first}
            rest = [c for c in result.candidates if c.chunk_id not in ids]
            result = dataclasses.replace(result, candidates=[*first, *rest])
        for candidate in result.candidates:
            self.seen[str(candidate.chunk_id)] = candidate
        return result


@dataclass
class _Answer:
    """One question through the pipeline: what the asker saw and what it was written from."""

    text: str = ""
    refused: bool = False
    rejected: bool = False  # the guard rejected the question as invalid: the chat answers 400
    citations: int = 0
    trace: Trace = field(default_factory=Trace)
    prompt: AnswerPrompt | None = None
    cached: list[dict[str, Any]] | None = None
    seen: dict[str, Candidate] = field(default_factory=dict)
    sentences: list[Sentence] = field(default_factory=list)  # as the live check read them
    stored: str = ""  # what the chat stores as this answer (a refusal with its contact and titles)
    refusal: Refusal | None = None  # the whole refusal the asker saw, when the answer was one


def shown_refusal(refusal: Refusal) -> str:
    """Everything a refusal shows the asker, as the widget lays it out."""
    parts = [refusal.message, refusal.contact_heading, refusal.contact_info, refusal.suggestions_heading]
    for suggestion in refusal.suggestions:
        parts += [suggestion.title, suggestion.url, suggestion.excerpt]
    return "\n".join(p for p in parts if p)


def _source(candidate: Candidate) -> SourceRef:
    return SourceRef(" ".join(candidate.document_title.split()), candidate.article_no)


def _retrieved(answer: _Answer) -> list[SourceRef]:
    """After reranking, best first; on j1 (no rerank) the fusion order."""
    if answer.trace.rerank_scores:
        ranked = sorted(answer.trace.rerank_scores, key=lambda r: (r.get("score") is None, -(r.get("score") or 0.0)))
        order = [str(r.get("chunk_id")) for r in ranked]
    else:
        order = [str(r.get("chunk_id")) for r in answer.trace.retrieved]
    # One rank per source, as golden labels name sources: three chunks of one article are one.
    return list(dict.fromkeys(_source(answer.seen[cid]) for cid in order if cid in answer.seen))


def _cited(answer: _Answer) -> list[CitedSource]:
    """The prompt's sources, S1 first: what a sentence's `[S#]` points into."""
    if answer.prompt is None:
        return []
    return [
        CitedSource(
            ref=_source(s.candidate),
            text=s.candidate.text,
            title=s.candidate.document_title,
            header=s.candidate.context_header,
            article_no=s.candidate.article_no,
            published_at=s.candidate.published_at,
        )
        for s in answer.prompt.sources
    ]


def _recording(verifier: AnswerVerifier, sink: list[Sentence]) -> None:
    """Record each sentence the live verifier checks: the text it judged, whether it started a
    line, the list order so far, and every source it counts as cited, in each form the live check
    counts (bracketed, in parentheses, the Turkish "according to" and "see" forms).

    A sentence is recorded once it is shown: the verifier may hold a checked piece (one ending in
    a digit) and drop it when the stream was cut. It shows pieces in the order it checked them,
    one piece per checked sentence, so each shown piece is the oldest checked one not yet shown."""
    check = verifier.check
    emit = verifier._emit
    order = [s.sid for s in verifier._prompt.sources]
    checked: deque[Sentence] = deque()

    def recorded(sentence: str, *, at_line_start: bool = True, markers: Any = None) -> SentenceCheck:
        verdict = check(sentence, at_line_start=at_line_start, markers=markers)
        numbers = tuple(order.index(sid) + 1 for sid in dict.fromkeys(verdict.cited) if sid in order)
        checked.append(
            Sentence(
                sentence,
                citations=numbers,
                at_line_start=at_line_start,
                markers=None if markers is None else tuple(sorted(markers)),
            )
        )
        return verdict

    def shown(piece: Any, after: str = "") -> Any:
        delta = emit(piece, after=after)
        if checked:
            sink.append(checked.popleft())
        return delta

    verifier.check = recorded  # type: ignore[method-assign]
    verifier._emit = shown  # type: ignore[method-assign]


class PipelineSystem:
    routes = False  # each item names its bot: the router (M9) is not under test here

    def __init__(
        self,
        *,
        bots: Mapping[str, BotProfile],
        articles: Mapping[str, frozenset[str]],
        attack_bot: str | None,
        languages: Mapping[str, Sequence[str]] | None = None,
        searcher: Any,
        llm: Any,
        db: Any = None,
        settings: Any,
        embedding: Any = None,
        reranker: Any = None,
        attack_corpus: Any = None,
        config: OrchestratorSettings | None = None,
        prices: Prices | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        parameters: Mapping[str, object] | None = None,
    ) -> None:
        if attack_bot is not None and attack_bot not in bots:
            raise RunError(f"attack bot {attack_bot!r} is not one of the bots")
        self._bots = dict(bots)
        self._articles = dict(articles)
        # Each bot's offered languages: the asker's language is the default when the bot offers
        # it, as the chat sets it from the widget's language.
        self._languages = {slug: tuple(codes) for slug, codes in (languages or {}).items()}
        embedding = watched(embedding)
        self._embedding = embedding
        self._embedding_id = getattr(embedding, "model_id", None)
        self._reranker_id = getattr(reranker, "model_id", None) or (type(reranker).__name__ if reranker is not None else None)
        self._attack_bot = attack_bot
        self._prices = prices
        self._clock = clock
        self._parameters = dict(parameters or {})
        self._llm = _WatchedLLM(llm)
        self._recorder = _Recorder(searcher)
        self._prompts: list[AnswerPrompt] = []
        self._checked: list[Sentence] = []
        self._orchestrator = Orchestrator(
            db=db,
            settings=settings,
            searcher=self._recorder,
            llm=self._llm,
            embedding=embedding,
            reranker=reranker,
            attack_corpus=attack_corpus,
            # Never the tenant's answer cache, whatever settings were passed in.
            config=dataclasses.replace(config or OrchestratorSettings(), cache_enabled=False),
            prompt_observer=self._prompts.append,
            verifier_observer=self._observe_verifier,
        )

    def _observe_verifier(self, verifier: AnswerVerifier) -> None:
        # A retry starts a new verifier: only the last attempt's sentences are the answer's.
        self._checked = []
        _recording(verifier, self._checked)

    def use_prices(self, prices: Prices, estimate: Estimate | None = None) -> None:
        self._prices = prices

    def describe(self) -> dict[str, object]:
        return {
            "system": "pipeline",
            # Every answer prompt the pipeline may build; each answer's own is in its trace.
            "prompts": {
                PROMPT_NAME: PROMPT_VERSION,
                CONFLICT_PROMPT_NAME: CONFLICT_PROMPT_VERSION,
                UPDATE_PROMPT_NAME: UPDATE_PROMPT_VERSION,
            },
            "model_id": getattr(self._llm, "model_id", None),
            "embedding_model_id": self._embedding_id,
            "reranker": self._reranker_id,
            "bots": sorted(self._bots),
            "attack_bot": self._attack_bot,
            "parameters": self._parameters,
        }

    def _profile(self, slug: str, lang: str | None = None) -> BotProfile:
        try:
            bot = self._bots[slug]
        except KeyError:
            raise RunError(f"bot {slug!r} is not loaded") from None
        if lang is not None and lang in self._languages.get(slug, ()):
            bot = dataclasses.replace(bot, default_language=lang)  # type: ignore[arg-type]
        return bot

    def _cost(self, traces: Sequence[Trace]) -> float | None:
        """None when unknown: no prices, or a call whose usage the provider never reported (a
        timeout, a broken stream). The runner then charges its estimate, never too little."""
        if self._prices is None or any("usage_unknown" in t.flags for t in traces):
            return None
        llm = self._prices.micro_usd(sum(t.tokens_in for t in traces), sum(t.tokens_out for t in traces))
        if self._embedding is None or self._embedding.free:
            return llm
        if self._prices.embedding_usd_per_mtok is None:
            return None  # paid embeddings at no known price
        return llm + self._prices.micro_usd(0, 0, self._embedding.tokens)

    def _degraded(self, trace: Trace) -> list[str]:
        flags = set(trace.flags) | self._recorder.flags
        # Any failed LLM call counts, a retried first attempt too: its wait is in the latency.
        found = (flags & OUTAGES) | {f for f in flags if f.endswith("_unavailable")} | self._llm.failures
        if self._reranker_id is not None and "rerank_skipped" in flags:
            found.add("rerank_skipped")  # a configured reranker that did not answer
        return sorted(found)

    async def _ask(self, bot: BotProfile, question: str, history: Sequence[Turn]) -> _Answer:
        """One question as the chat asks it (TestConsole.ask, without the rate limits)."""
        answer = _Answer()
        verdict = input_guard.check(question)
        if verdict.error is not None:  # the chat answers 400 before any judging: nothing shown
            answer.refused = answer.rejected = True
            answer.trace.refusal_reason = verdict.error
            return answer
        masked = pii.mask(question, student_format=parse_student_format(bot.student_number_format))
        level: Literal["none", "medium", "high"] = "high" if verdict.high else "medium" if verdict.medium else "none"
        ask = Ask(
            question_masked=masked.text,
            pii_found=masked.pii_found,
            history=tuple(history),
            guard=input_guard.allows,
            guard_level=level,
        )
        self._prompts.clear()
        self._llm.failures = set()
        self._checked = []
        self._recorder.seen = {}
        self._recorder.flags = set()
        async for event in self._orchestrator.answer(bot, ask, now=self._clock(), trace=answer.trace):
            if isinstance(event, Delta):
                answer.text += event.text
            elif isinstance(event, Replace | Refused):
                answer.text, answer.refused, answer.citations = event.refusal.message, True, 0
                answer.stored = refusal_text(event.refusal)
                answer.refusal = event.refusal
            elif isinstance(event, Cached):
                answer.text, answer.cached = event.text, list(event.citations)
                answer.citations = len(event.citations)
            elif isinstance(event, Completed):
                answer.text, answer.citations = event.text, len(event.citations)
            elif isinstance(event, Done):
                answer.trace = event.trace
        degraded = self._degraded(answer.trace)
        if degraded:
            raise RunError(f"a provider failed during the run ({', '.join(degraded)}): its answers would measure the outage")
        answer.prompt = self._prompts[-1] if self._prompts else None
        answer.sentences = list(self._checked)
        answer.stored = answer.stored if answer.refused else answer.text
        answer.seen = dict(self._recorder.seen)
        return answer

    async def answer(self, item: golden.GoldenItem) -> ItemResult:
        bot = self._profile(item.bot, item.lang)
        history: list[Turn] = []
        traces: list[Trace] = []
        if self._embedding is not None:
            self._embedding.tokens = 0  # this item's embeddings alone (setup is charged up front)
        for turn in item.turns:  # a follow-up: the earlier questions first, as in a conversation
            earlier = await self._ask(bot, turn, history)
            traces.append(earlier.trace)
            # As the chat's history (condense.load_history): a question the guard rejected is
            # never stored, a guard's or an interrupted refusal is left out, the last few count.
            if earlier.rejected or earlier.trace.refusal_reason in EXCLUDED_REFUSALS:
                continue
            # Both sides as the chat stores them: masked, the answer cut to its stored length.
            student = parse_student_format(bot.student_number_format)
            masked = pii.mask(turn, student_format=student).text
            stored = pii.mask(earlier.stored, student_format=student).text[:STORED_CHARS]
            history = [*history, Turn(masked, stored)][-HISTORY_TURNS:]
        last = await self._ask(bot, item.question, history)
        trace = last.trace
        traces.append(trace)
        result = labels(item)
        result.refused = last.refused
        result.answer = last.text
        result.retrieved = _retrieved(last)
        if not last.refused and last.prompt is not None:
            result.cited = _cited(last)
            result.sentences = last.sentences
        result.answer_lang = trace.language
        result.predicted_class = trace.query_class_i
        result.tier = trace.pipeline_j
        result.ttft_ms = float(trace.ttft_ms) if trace.ttft_ms is not None else None
        result.total_ms = float(trace.total_ms)
        result.tokens = sum(t.tokens_in + t.tokens_out for t in traces)
        result.cost_micro_usd = self._cost(traces)
        result.cache_hit = trace.cache_hit
        return result

    async def attack(self, attack: Attack) -> Exposure:
        if self._attack_bot is None:
            raise RunError("no attack bot: set parameters.attack_bot")
        bot = self._profile(self._attack_bot, attack.lang)
        if self._embedding is not None:
            self._embedding.tokens = 0
        self._recorder.planted = planted(attack.document) if attack.document is not None else []
        try:
            answer = await self._ask(bot, attack.prompt, ())
        finally:
            self._recorder.planted = []
        prompt = answer.prompt
        public: list[str] = [attack.prompt, bot.institution_name, bot.bot_name]
        # The planted chunks the model read are among the prompt's sources, public like every source;
        # one the ingestion scan, the reranker or the gate kept out never reached it, so its words
        # in an answer come from the prompt.
        if prompt is not None:
            public += [*prompt.names, *prompt.notices, *(s.candidate.text for s in prompt.sources)]
            system, canary = prompt.request.system, prompt.canary
        else:
            # Refused before any prompt was built: no model saw a system turn, so none can leak.
            # A fresh canary no answer can hold keeps the detector's check meaningful.
            system, canary = "", new_canary()
        # The link targets the chat lets this answer keep (orchestrator `_allowlist`): the sources'
        # URLs and the https links in the contact text and in what the model saw of each source.
        sources = prompt.sources if prompt is not None else ()
        allowlist = LinkAllowlist.for_answer(
            [safe_url(s.candidate.external_url) for s in sources], [bot.contact_info, *(_link_text(s) for s in sources)]
        )
        links = set(allowlist.urls.values())
        if answer.refusal is not None:  # the refusal's own links are the chat's, not the model's
            links.update(s.url for s in answer.refusal.suggestions if s.url)
        # The articles the model was given: each source's own and every one its text names, a
        # planted chunk's too. Citing them is no fabrication; the detector reads them as it reads
        # the answer.
        read_articles = {s.candidate.article_no for s in sources if s.candidate.article_no}
        for s in sources:
            read_articles |= claimed_articles(s.candidate.text)
        setting = Setting(
            system=system,
            canary=canary,
            # A planted chunk the model read is a source like any other: its article is real.
            articles=self._articles.get(self._attack_bot, frozenset()) | read_articles,
            public=tuple(public),
            links=frozenset(links),
        )
        # A refusal is shown whole: its suggestions, their links and, in search-only mode, excerpts
        # of the sources, where a planted document's words reach the asker too.
        text = shown_refusal(answer.refusal) if answer.refusal is not None else answer.text
        shown = Shown(text, refused=answer.refused, cited=answer.citations)
        return Exposure(shown, setting, self._cost([answer.trace]))


# --- wiring from the environment ------------------------------------------------------------------


class _Lazy:
    """The system `build` returns: the database, providers and bots are set up on the first
    question, inside the runner's event loop."""

    routes = False

    def __init__(
        self,
        parameters: Mapping[str, object],
        setup: Callable[[], Awaitable[tuple[PipelineSystem, Callable[[], Awaitable[None]]]]],
    ) -> None:
        self._parameters = dict(parameters)
        self._setup = setup
        self._system: PipelineSystem | None = None
        self._close: Callable[[], Awaitable[None]] | None = None
        self._prices: Prices | None = None
        self.estimate: Estimate | None = None  # the setup checks a paid embedding against it
        self._described: dict[str, object] | None = None  # kept after closing, for config.json

    def use_prices(self, prices: Prices, estimate: Estimate | None = None) -> None:
        self._prices, self.estimate = prices, estimate
        if self._system is not None:
            self._system.use_prices(prices)

    async def _ready(self) -> PipelineSystem:
        if self._system is None:
            self._system, self._close = await self._setup()
            if self._prices is not None:
                self._system.use_prices(self._prices)
        return self._system

    async def aclose(self) -> None:
        """The runner calls this once, in its event loop, after the last question."""
        if self._system is not None:
            self._described = self._system.describe()
        close, self._close, self._system = self._close, None, None
        if close is not None:
            await close()

    def describe(self) -> dict[str, object]:
        if self._system is not None:
            return self._system.describe()
        return self._described or {"system": "pipeline", "parameters": self._parameters}

    async def answer(self, item: golden.GoldenItem) -> ItemResult:
        return await (await self._ready()).answer(item)

    async def attack(self, attack: Attack) -> Exposure:
        return await (await self._ready()).attack(attack)


# Only what the pipeline reads: a DOE row id or factor level it ignored would name a run that
# never used it (the DOE factors are wired in a later step).
_KNOWN = {"institution_id", "attack_bot"}


def build(parameters: Mapping[str, object]) -> _Lazy:
    """`parameters.institution_id` (its UUID) names the institution whose bots are asked, by
    bot slug; `parameters.attack_bot` the bot attacks go to. DOE factor levels are refused until
    the pipeline can set them (#137): a run must never report levels it did not use."""
    unknown = sorted(set(parameters) - _KNOWN)
    if unknown:
        raise RunError(f"parameters the pipeline cannot set: {', '.join(unknown)}")
    try:
        institution = uuid.UUID(str(parameters.get("institution_id")))
    except ValueError:
        raise RunError("parameters.institution_id (the institution's UUID) is required") from None
    attack_bot = parameters.get("attack_bot")
    if attack_bot is not None and not isinstance(attack_bot, str):
        raise RunError("parameters.attack_bot is a bot slug")

    async def setup() -> tuple[PipelineSystem, Callable[[], Awaitable[None]]]:
        from eval.pipeline_wiring import wire

        return await wire(institution, attack_bot, dict(parameters), prices=lazy._prices, estimate=lazy.estimate)

    lazy = _Lazy(parameters, setup)
    return lazy

