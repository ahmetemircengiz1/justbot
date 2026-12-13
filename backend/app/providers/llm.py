"""LLM port: streaming generation (Spec 03 §10)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal

Role = Literal["user", "model"]
ThinkingLevel = Literal["", "minimal", "low", "medium", "high"]  # "" = the provider's default
FinishReason = Literal["stop", "max_tokens", "blocked", "other"]


@dataclass(frozen=True)
class LLMMessage:
    role: Role
    text: str


@dataclass(frozen=True)
class GenerationConfig:
    temperature: float = 0.1
    max_output_tokens: int = 1024
    stop_sequences: tuple[str, ...] = ()
    thinking_level: ThinkingLevel = ""

    def __post_init__(self) -> None:
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError("temperature must be within [0, 2]")
        if not 1 <= self.max_output_tokens <= 8192:
            raise ValueError("max_output_tokens must be within [1, 8192]")
        if self.thinking_level not in ("", "minimal", "low", "medium", "high"):
            raise ValueError("unknown thinking level")

    def trace_params(self) -> dict[str, object]:
        """The model parameters stored with the answer's trace (RAG-093)."""
        return {
            "temperature": self.temperature,
            "max_output_tokens": self.max_output_tokens,
            "thinking_level": self.thinking_level or "default",
        }


@dataclass(frozen=True)
class LLMRequest:
    """`system` carries the versioned prompt; user text only ever appears inside `messages`."""

    system: str
    messages: tuple[LLMMessage, ...]
    config: GenerationConfig = field(default_factory=GenerationConfig)
    prompt_version: str = ""

    def __post_init__(self) -> None:
        if not self.messages or self.messages[-1].role != "user":
            raise ValueError("an LLM request must end with a user message")


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class Finished:
    finish_reason: FinishReason
    usage: TokenUsage | None  # None = the provider reported no count: the ledger charges its estimate, never zero


LLMEvent = TextDelta | Finished


@dataclass(frozen=True)
class LLMResult:
    text: str
    finish_reason: FinishReason
    usage: TokenUsage | None


class LLMProvider(ABC):
    name: str
    model_id: str

    @abstractmethod
    def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        """Yield TextDelta events, then exactly one Finished. Raise ProviderError on failure."""

    async def generate(self, request: LLMRequest) -> LLMResult:
        parts: list[str] = []
        finished: Finished | None = None
        async for event in self.stream(request):
            if isinstance(event, TextDelta):
                parts.append(event.text)
            else:
                finished = event
        if finished is None:
            raise RuntimeError(f"{self.name} stream ended without a Finished event")
        return LLMResult(text="".join(parts), finish_reason=finished.finish_reason, usage=finished.usage)
