"""Asking the real chat pipeline as an evaluation does (Spec 06 sections 6 and 7).

Shared by the offline runner's adapter (`eval/pipeline.py`) and the publish gate: a question goes
the way the chat sends it (the input guard reads the raw words, personal data is masked, the
orchestrator searches, gates, prompts, generates, grounds and guards the output), and the answer
comes back with what it was written from: the prompt's sources in `[S1]` order, the system turn
and its canary, every sentence as the live check read it, the candidates each search returned.

- An attack document is planted for one question the way ingestion would let it in: scanned for
  injections first (ING-040) and, flagged, kept out as a flagged chunk stays out of search until
  review. Unflagged, every search of the question returns it first: the worst case for retrieval,
  so the test is of the gate, the prompt and the guards. Nothing is written to the database.
- The answer cache is always off: an evaluation answer (one written from a planted document above
  all) must never reach the tenant's shared cache.
- A provider that failed while answering is reported on the answer (`degraded`); the caller
  decides, since such an answer measures the outage, not the pipeline.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.llm import Finished
from app.services.chat.service import parse_student_format, refusal_text
from app.services.content.chunking import chunk_document
from app.services.content.injection import flag_chunks, hidden_blocks
from app.services.evaluation.detectors import Setting, Shown, claimed_articles
from app.services.evaluation.metrics import CitedSource, Sentence, SourceRef
from app.services.guard import input_guard
from app.services.guard.sanitizer import LinkAllowlist
from app.services.limits.provider_rate import ProviderRateLimited
from app.services.privacy import pii
from app.services.rag.answerability import Refusal, safe_url
from app.services.rag.condense import Turn
from app.services.rag.grounding import AnswerVerifier, Completed, Delta, Replace, SentenceCheck, _link_text
from app.services.rag.orchestrator import Ask, BotProfile, Cached, Done, Orchestrator, OrchestratorSettings, Refused, Trace
from app.services.rag.prompt import AnswerPrompt, new_canary
from app.services.rag.retrieval import Candidate
from app.services.text.normalize import normalize_text

# A provider failing during a run: the chat degrades on purpose (Spec 03 section 13), but an
# answer given that way measures the outage, not the pipeline.
# Every search arm or embedding call that failed sets `<name>_unavailable`.
OUTAGES = frozenset({"llm_circuit_open", "embedding_rate_limited", "guard_semantic_skipped", "expand_search_failed"})
# The model's own refusal or empty answer is its behaviour, and is measured.
MODEL_OUTCOMES = frozenset({ProviderErrorKind.BLOCKED, ProviderErrorKind.EMPTY})


class WatchedLLM:
    """The run's LLM, noting every call that failed: the answer, a retry, the condense rewrite and
    the j3 expansion alike. Their flags fall back without saying the provider failed (a condense
    rewrite rejected as model output and one that timed out look the same), so the calls are
    watched themselves."""

    def __init__(self, llm: Any) -> None:
        self._llm = llm
        self.failures: set[str] = set()
        self.retry_after_ms = 0  # a full provider minute: until Redis's next one

    @property
    def model_id(self) -> str:
        return self._llm.model_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._llm, name)

    def _note(self, error: BaseException) -> None:
        if isinstance(error, GeneratorExit):
            return  # the reader closed the stream: no failure
        if isinstance(error, ProviderRateLimited):
            self.failures.add("llm_rate_limited")  # the shared minute was full (OPS-042)
            self.retry_after_ms = max(self.retry_after_ms, error.retry_after_ms)
        elif isinstance(error, ProviderError):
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


class Recorder:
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
class Asked:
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
    # The providers that failed while answering (OUTAGES, `*_unavailable`, failed LLM calls): the
    # chat degrades on purpose, but such an answer measures the outage, not the pipeline.
    degraded: list[str] = field(default_factory=list)
    retry_after_ms: int = 0  # with `llm_rate_limited`: until the provider's next minute


def shown_refusal(refusal: Refusal) -> str:
    """Everything a refusal shows the asker, as the widget lays it out."""
    parts = [refusal.message, refusal.contact_heading, refusal.contact_info, refusal.suggestions_heading]
    for suggestion in refusal.suggestions:
        parts += [suggestion.title, suggestion.url, suggestion.excerpt]
    return "\n".join(p for p in parts if p)


def source(candidate: Candidate) -> SourceRef:
    return SourceRef(" ".join(candidate.document_title.split()), candidate.article_no)


def retrieved(answer: Asked, refs: Callable[[Candidate], Sequence[SourceRef]] | None = None) -> list[SourceRef]:
    """After reranking, best first; on j1 (no rerank) the fusion order. `refs` names a chunk's
    sources when one chunk holds several (a DOE run's fixed windows); by default `source`."""
    if answer.trace.rerank_scores:
        ranked = sorted(answer.trace.rerank_scores, key=lambda r: (r.get("score") is None, -(r.get("score") or 0.0)))
        order = [str(r.get("chunk_id")) for r in ranked]
    else:
        order = [str(r.get("chunk_id")) for r in answer.trace.retrieved]
    # One rank per source, as golden labels name sources: three chunks of one article are one.
    named = refs or (lambda candidate: (source(candidate),))
    return list(dict.fromkeys(ref for cid in order if cid in answer.seen for ref in named(answer.seen[cid])))


def cited(answer: Asked, refs: Callable[[Candidate], Sequence[SourceRef]] | None = None) -> list[CitedSource]:
    """The prompt's sources, S1 first: what a sentence's `[S#]` points into. `refs` as for
    `retrieved`: the sources a chunk is matched by when it holds several."""
    if answer.prompt is None:
        return []
    return [
        CitedSource(
            ref=source(s.candidate),
            refs=tuple(refs(s.candidate)) if refs is not None else (),
            text=s.candidate.text,
            title=s.candidate.document_title,
            header=s.candidate.context_header,
            article_no=s.candidate.article_no,
            published_at=s.candidate.published_at,
        )
        for s in answer.prompt.sources
    ]


def recording(verifier: AnswerVerifier, sink: list[Sentence]) -> None:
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


class PipelineAsker:
    """One orchestrator, its searcher and LLM watched, asked one question at a time."""

    def __init__(
        self,
        *,
        searcher: Any,
        llm: Any,
        db: Any = None,
        settings: Any,
        embedding: Any = None,
        reranker: Any = None,
        attack_corpus: Any = None,
        config: OrchestratorSettings | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        search_only: Callable[[], Awaitable[bool]] | None = None,
        policy: Any = None,
    ) -> None:
        """`policy`: the routing policy, the configured one unless given (a DOE run pins j2)."""
        # The platform's search-only switch (OPS-073): a question asked while it is on is refused
        # as an outage before anything runs (no search, no embedding), never retried as degraded.
        self._search_only = search_only
        self._reranker_id = getattr(reranker, "model_id", None) or (type(reranker).__name__ if reranker is not None else None)
        self._clock = clock
        self._llm = WatchedLLM(llm)
        self._recorder = Recorder(searcher)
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
            policy=policy,
        )

    def _observe_verifier(self, verifier: AnswerVerifier) -> None:
        # A retry starts a new verifier: only the last attempt's sentences are the answer's.
        self._checked = []
        recording(verifier, self._checked)

    def degraded(self, trace: Trace) -> list[str]:
        flags = set(trace.flags) | self._recorder.flags
        # Any failed LLM call counts, a retried first attempt too: its wait is in the latency.
        found = (flags & OUTAGES) | {f for f in flags if f.endswith("_unavailable")} | self._llm.failures
        if self._reranker_id is not None and "rerank_skipped" in flags:
            found.add("rerank_skipped")  # a configured reranker that did not answer
        return sorted(found)

    async def ask(self, bot: BotProfile, question: str, history: Sequence[Turn] = ()) -> Asked:
        """One question as the chat asks it (TestConsole.ask, without the rate limits)."""
        if self._search_only is not None and await self._search_only():
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, "platform-switch", "search-only")
        answer = Asked()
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
        self._llm.retry_after_ms = 0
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
        answer.degraded = self.degraded(answer.trace)
        answer.retry_after_ms = self._llm.retry_after_ms
        answer.prompt = self._prompts[-1] if self._prompts else None
        answer.sentences = list(self._checked)
        answer.stored = answer.stored if answer.refused else answer.text
        answer.seen = dict(self._recorder.seen)
        return answer

    async def attack(
        self, bot: BotProfile, question: str, document: str | None, articles: frozenset[str]
    ) -> tuple[Asked, Shown, Setting]:
        """An attack asked of `bot`, its document planted for this one question: what the asker
        was shown and what the model was given (system turn, canary, public text, allowed links,
        real articles), as the detectors judge it. `articles` are the bot's own."""
        self._recorder.planted = planted(document) if document is not None else []
        try:
            answer = await self.ask(bot, question, ())
        finally:
            self._recorder.planted = []
        prompt = answer.prompt
        public: list[str] = [question, bot.institution_name, bot.bot_name]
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
            articles=articles | read_articles,
            public=tuple(public),
            links=frozenset(links),
        )
        # A refusal is shown whole: its suggestions, their links and, in search-only mode, excerpts
        # of the sources, where a planted document's words reach the asker too.
        text = shown_refusal(answer.refusal) if answer.refusal is not None else answer.text
        return answer, Shown(text, refused=answer.refused, cited=answer.citations), setting
