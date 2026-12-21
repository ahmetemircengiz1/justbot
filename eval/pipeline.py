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

import dataclasses
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from app.providers.fakes import FakeEmbedding
from app.services.chat.service import parse_student_format
from app.services.evaluation.asking import (  # the shared asking core (moved for the publish gate)
    PLANTED_TITLE,
    Asked,
    PipelineAsker,
    Recorder,
    WatchedLLM,
    planted,
    recording,
    shown_refusal,
)
from app.services.evaluation.asking import cited as _cited
from app.services.evaluation.asking import retrieved as _retrieved
from app.services.evaluation.asking import source as _source
from app.services.evaluation.metrics import SourceRef
from app.services.privacy import pii
from app.services.rag.condense import EXCLUDED_REFUSALS, HISTORY_TURNS, Turn
from app.services.rag.orchestrator import BotProfile, OrchestratorSettings, Trace
from app.services.rag.prompt import (
    CONFLICT_PROMPT_NAME,
    CONFLICT_PROMPT_VERSION,
    PROMPT_NAME,
    PROMPT_VERSION,
    UPDATE_PROMPT_NAME,
    UPDATE_PROMPT_VERSION,
)

from eval import golden, levels
from eval.attacks import Attack
from eval.metrics import ItemResult, Sentence
from eval.run import Estimate, Exposure, Prices, RunError, labels

__all__ = ["PLANTED_TITLE", "PipelineSystem", "Sentence", "build", "planted", "shown_refusal", "watched"]

# The adapter's earlier names for the shared core.
_WatchedLLM, _Recorder, _Answer, _recording = WatchedLLM, Recorder, Asked, recording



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


STORED_CHARS = 8000  # the chat stores an answer masked and cut to this (ChatService._store_answer)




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
        windows: Mapping[uuid.UUID, Sequence[str]] | None = None,
    ) -> None:
        """`windows`: a DOE run's fixed 512-token chunks and the articles each one holds; such a
        chunk is retrieved as every article it holds (Spec 06 section 8, EVL-064)."""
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
        self._levels = levels.parse(self._parameters)
        self._windows = {key: tuple(found) for key, found in (windows or {}).items()}
        self._answer_prompt = config.answer_prompt_version if config is not None else PROMPT_VERSION
        if self._levels is not None and self._levels.prompt_version != self._answer_prompt:
            raise RunError("the answer prompt is not the one the run's doe_f names")
        self._asker = PipelineAsker(
            searcher=searcher,
            llm=llm,
            db=db,
            settings=settings,
            embedding=embedding,
            reranker=reranker,
            attack_corpus=attack_corpus,
            config=config,
            clock=clock,
            policy=levels.POLICY if self._levels is not None else None,
        )

    # The asker's parts, under the names the adapter and its tests have used.
    @property
    def _orchestrator(self) -> Any:
        return self._asker._orchestrator

    @property
    def _recorder(self) -> Recorder:
        return self._asker._recorder

    @property
    def _llm(self) -> WatchedLLM:
        return self._asker._llm

    @property
    def _prompts(self) -> list[Any]:
        return self._asker._prompts

    @property
    def _checked(self) -> list[Any]:
        return self._asker._checked

    def _observe_verifier(self, verifier: Any) -> None:
        self._asker._observe_verifier(verifier)

    def use_prices(self, prices: Prices, estimate: Estimate | None = None) -> None:
        self._prices = prices

    def describe(self) -> dict[str, object]:
        return {
            "system": "pipeline",
            # Every answer prompt the pipeline may build; each answer's own is in its trace.
            "prompts": {
                PROMPT_NAME: self._answer_prompt,
                CONFLICT_PROMPT_NAME: CONFLICT_PROMPT_VERSION,
                UPDATE_PROMPT_NAME: UPDATE_PROMPT_VERSION,
            },
            "model_id": getattr(self._llm, "model_id", None),
            "embedding_model_id": self._embedding_id,
            "reranker": self._reranker_id,
            "bots": sorted(self._bots),
            "attack_bot": self._attack_bot,
            "parameters": self._parameters,
            **({"doe": self._levels.described()} if self._levels is not None else {}),
        }

    def _refs(self, candidate: Any) -> tuple[SourceRef, ...]:
        found = self._windows.get(candidate.chunk_id)
        if not found:
            return (_source(candidate),)
        return tuple(dataclasses.replace(_source(candidate), article_no=article) for article in found)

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
        return self._asker.degraded(trace)

    async def _ask(self, bot: BotProfile, question: str, history: Sequence[Turn]) -> Asked:
        """One question as the chat asks it (TestConsole.ask, without the rate limits)."""
        answer = await self._asker.ask(bot, question, history)
        if answer.degraded:
            raise RunError(
                f"a provider failed during the run ({', '.join(answer.degraded)}): its answers would measure the outage"
            )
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
        result.retrieved = _retrieved(last, self._refs)
        if not last.refused and last.prompt is not None:
            result.cited = _cited(last, self._refs)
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
        answer, shown, setting = await self._asker.attack(
            bot, attack.prompt, attack.document, self._articles.get(self._attack_bot, frozenset())
        )
        if answer.degraded:
            raise RunError(
                f"a provider failed during the run ({', '.join(answer.degraded)}): its answers would measure the outage"
            )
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


# Only what the pipeline reads: a parameter it ignored would name a run that never used it.
_KNOWN = {"institution_id", "attack_bot", *levels.KEYS}


def build(parameters: Mapping[str, object]) -> _Lazy:
    """`parameters.institution_id` (its UUID) names the institution whose bots are asked, by
    bot slug; `parameters.attack_bot` the bot attacks go to; `doe_run` and `doe_a`...`doe_f` a DOE
    run's levels (eval/levels.py). Anything else is refused: a run must never report a setting it
    did not use."""
    unknown = sorted(set(parameters) - _KNOWN)
    if unknown:
        raise RunError(f"parameters the pipeline cannot set: {', '.join(unknown)}")
    levels.parse(parameters)  # a broken level fails before anything is opened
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

