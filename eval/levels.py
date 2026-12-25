"""A DOE run's factor levels, as the pipeline sets them (Spec 06 section 8, EVL-064; #168).

`python -m eval.doe design` writes one configuration per run with `doe_run` and `doe_a` ...
`doe_f` (each -1 or +1) among its parameters. `parse` reads them; `Levels` says what each level
changes:

| Factor | -1 | +1 |
|---|---|---|
| A chunking | the bot's fixed 512-token twin | the bot itself (article-based) |
| B search | the vector arm alone | hybrid RRF |
| C reranker | off (the fusion order) | on |
| D top_k | 4 | 8 |
| E Turkish tolerance | no folded arm (no folding, no typo tolerance) | the folded arm |
| F answer prompt | v1 (detailed rules) | v2 (short rules) |

Every answered question of a DOE run takes j2 (`POLICY`): j1 never reranks and keeps 3 chunks,
j3 keeps 8, so on those C and D would not be the levels the run reports. Out-of-scope questions
and attacks stay refused (j5).

E acts through the folded arm, a text arm: with B at -1 there is no text arm, so E changes
nothing there (the B x E interaction is structural, decision record 2026-12-21-doe-baglama).

A run without any `doe_*` parameter runs the product's settings. A run with some of them needs
all six factors: a level the pipeline did not set must never be reported as used.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass

from app.services.rag.resilience import RoutingPolicy
from app.services.rag.retrieval import SearchSettings

from eval.run import RunError

FACTORS = ("a", "b", "c", "d", "e", "f")
KEYS = frozenset({"doe_run", *(f"doe_{f}" for f in FACTORS)})
TOP_K = {-1: 4, 1: 8}
PROMPT = {-1: 1, 1: 2}
TWIN_SETTING = "eval_twin_of"  # a twin bot's settings name the bot it copies
FIXED = "fixed"
STRUCTURED = "structured"
POLICY = RoutingPolicy(
    version="doe-j2", table={"i1": "j2", "i2": "j2", "i3": "j2", "i4": "j2", "i5": "j5", "i6": "j5"}
)


@dataclass(frozen=True)
class Levels:
    run: int | None
    a: int
    b: int
    c: int
    d: int
    e: int
    f: int

    @property
    def twin(self) -> bool:
        """A at -1: every bot answers through its fixed 512-token twin."""
        return self.a == -1

    @property
    def chunking(self) -> str:
        return FIXED if self.twin else STRUCTURED

    @property
    def text_arm(self) -> bool:
        return self.b == 1

    @property
    def folded_arm(self) -> bool:
        return self.b == 1 and self.e == 1

    @property
    def rerank(self) -> bool:
        return self.c == 1

    @property
    def top_k(self) -> int:
        return TOP_K[self.d]

    @property
    def prompt_version(self) -> int:
        return PROMPT[self.f]

    def search(self, settings: SearchSettings) -> SearchSettings:
        return dataclasses.replace(settings, text_arm=self.text_arm, folded_arm=self.folded_arm)

    def bot_settings(self, settings: Mapping[str, object]) -> dict[str, object]:
        """The bot's settings with the run's top_k (the orchestrator reads it per bot)."""
        return {**settings, "top_k": self.top_k}

    def described(self) -> dict[str, object]:
        """What the run set, for its config.json: the levels and what each one meant."""
        arms = ["vector", *(["text"] if self.text_arm else []), *(["folded"] if self.folded_arm else [])]
        return {
            "run": self.run,
            "levels": {f"doe_{f}": getattr(self, f) for f in FACTORS},
            "chunking": self.chunking,
            "search_arms": arms,
            "rerank": self.rerank,
            "top_k": self.top_k,
            "answer_prompt": self.prompt_version,
            "routing_policy": POLICY.version,
        }


def _level(parameters: Mapping[str, object], factor: str) -> int:
    key = f"doe_{factor}"
    if key not in parameters:
        raise RunError(f"a DOE run sets every factor: {key} is missing")
    value = parameters[key]
    if isinstance(value, bool) or not isinstance(value, int) or value not in (-1, 1):
        raise RunError(f"{key} is -1 or +1")
    return value


def parse(parameters: Mapping[str, object]) -> Levels | None:
    """The run's levels, or None when it names none (the product's settings)."""
    if not KEYS & set(parameters):
        return None
    run = parameters.get("doe_run")
    if run is not None and (isinstance(run, bool) or not isinstance(run, int) or run < 1):
        raise RunError("doe_run is a run number from 1")
    levels = {f: _level(parameters, f) for f in FACTORS}
    return Levels(run=run, **levels)  # type: ignore[arg-type]
