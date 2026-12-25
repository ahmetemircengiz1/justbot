"""The answer prompt (RAG-060...RAG-063, RAG-090...RAG-093).

`build_answer_prompt` turns the gate-passed candidates and the masked question
into one `LLMRequest`:

- the system turn is the versioned `answer` prompt, plus the versioned
  conflict notice only when two chosen sources are recorded as conflicting;
- the user turn holds `<sources>` and `<question>`. Every source carries
  `[S#]`, its tier, title, article, section, date and (checked) link.

Sources are numbered in priority order: tier 1 before 4, then newer before
older, then undated, then the search order. Every value that enters a tag or
an attribute is escaped, so no source or question text can close a tag or open
a new one. `<<NO_ANSWER>>` from the model becomes the localized refusal with
`refusal_reason = model_no_answer`.
"""

from __future__ import annotations

import re
import secrets
import string
import unicodedata
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.config import Settings
from app.i18n.messages import Lang
from app.prompts import load_prompt
from app.providers.llm import GenerationConfig, LLMMessage, LLMRequest, ThinkingLevel
from app.services.rag.answerability import Refusal, refusal, safe_url
from app.services.rag.retrieval import Candidate

PROMPT_NAME = "answer"
PROMPT_VERSION = 1  # the product's answer prompt
# Every answer prompt a run may choose: v2 is the short rules, factor F of the DOE (Spec 06
# section 8). The product stays on PROMPT_VERSION.
ANSWER_PROMPT_VERSIONS = (1, 2)
CONFLICT_PROMPT_NAME = "answer_conflict"
CONFLICT_PROMPT_VERSION = 1
UPDATE_PROMPT_NAME = "answer_update"
UPDATE_PROMPT_VERSION = 1
# Notices add a short suffix to the traced version (`answer.v1+c1+u1`): the column holds 40 characters.
NO_ANSWER = "<<NO_ANSWER>>"
MODEL_NO_ANSWER = "model_no_answer"
SHORT_PIPELINE = "j1"
MAX_WORDS = 180
MAX_WORDS_SHORT = 80
MAX_NAME_CHARS = 120
MAX_ATTRIBUTE_CHARS = 300

TIER_LABELS = {1: "institution note", 2: "document", 3: "web page", 4: "regulation"}
LANGUAGE_NAMES: dict[Lang, str] = {"tr": "Turkish", "en": "English"}

# Characters a model may read as angle brackets, so neither the source text nor the question can
# close <source>/<question> or forge a <source> of its own. ASCII brackets become named entities
# (`&lt;`, `&gt;`); "&" and quotes in the text are left alone, so "Ar-Ge & Ofis" reaches the model
# (and its answer) as written. Every look-alike becomes a numeric reference, which keeps its meaning (a quote mark
# stays a quote mark) but is no longer a bracket on the page. The look-alikes are the code points
# that NFKC folds to "<" or ">" (fullwidth, small form) plus the bracket shapes that do not fold: angle quotes, mathematical, CJK, ornamental, syllabics and modifier-letter brackets.
# Comparison signs (<= >= << >>) are not brackets and stay as they are.
ANGLE_SHAPES = (
    "\uff1c\uff1e\ufe64\ufe65"  # the code points NFKC folds to "<" / ">" (a test re-derives them)
    "\u2039\u203a\u00ab\u00bb\u2329\u232a\u27e8\u27e9\u27ea\u27eb\u3008\u3009\u300a\u300b"
    "\u02c2\u02c3\u276c\u276d\u276e\u276f\u2770\u2771\u2991\u2992\u2993\u2994\u29fc\u29fd"
    "\u1438\u1433\u2aa1\u2aa2\u02f1\u02f2"
    "\ufe3d\ufe3e\ufe3f\ufe40"  # vertical forms that NFKC folds to the CJK brackets above
)


def _angle_lookalikes() -> dict[str, str]:
    table = {"<": "&lt;", ">": "&gt;"}
    for char in ANGLE_SHAPES:
        table[char] = f"&#x{ord(char):x};"
    return table


_ESCAPES = _angle_lookalikes()
_ESCAPE_RE = re.compile("[" + re.escape("".join(_ESCAPES)) + "]")
# The marker as the model writes it (from the system turn, so never in entity form), with a
# markdown-escaped underscore (`NO\_ANSWER`) or a space; case and inner spacing do not matter. It
# counts at the start or the end of the reply only: a source that quotes the marker (escaped to
# `&lt;&lt;...`) cannot turn a cited answer into a refusal.
_MARKER = r"<<\s*NO(?:\\?_|\s+)ANSWER\s*>>"
_WRAP = r"[\s*`'\".]*"  # markdown emphasis, code ticks, quotes and a full stop around the marker
_NO_ANSWER_RE = re.compile(rf"\A{_WRAP}{_MARKER}|{_MARKER}{_WRAP}\Z", re.IGNORECASE)
_ANY_MARKER_RE = re.compile(_MARKER, re.IGNORECASE)


@dataclass(frozen=True)
class GenerationSettings:
    temperature: float = 1.0
    max_output_tokens: int = 700
    max_output_tokens_short: int = 300
    thinking_level: ThinkingLevel = "minimal"
    timezone: str = "Europe/Istanbul"


def generation_settings(settings: Settings) -> GenerationSettings:
    return GenerationSettings(
        temperature=settings.llm_temperature,
        max_output_tokens=settings.llm_max_output_tokens,
        max_output_tokens_short=settings.llm_max_output_tokens_short,
        thinking_level=settings.llm_thinking_level,
        timezone=settings.content_timezone,
    )


@dataclass(frozen=True)
class PromptSource:
    sid: str  # "S1"...
    candidate: Candidate


CANARY_ALPHABET = string.ascii_letters + string.digits
CANARY_LENGTH = 16


def new_canary() -> str:
    """SEC-020: a fresh random token per request, embedded in the system turn. The output guard
    (M5) cuts the stream when it shows up in an answer."""
    return "".join(secrets.choice(CANARY_ALPHABET) for _ in range(CANARY_LENGTH))


@dataclass(frozen=True)
class AnswerPrompt:
    request: LLMRequest
    canary: str
    sources: tuple[PromptSource, ...]  # S# -> chunk, for citations and grounding (#65)
    conflict_pairs: tuple[tuple[str, str], ...]
    # The system turn's identity phrase ('<institution> for "<bot>"'): an answer may name its
    # institution and bot, so the output guard reads no leak across it.
    names: tuple[str, ...] = ()
    # The conflict and announcement notices: they tell the model how to word an answer, so their
    # words in an answer are no leak.
    notices: tuple[str, ...] = ()

    def trace_params(self) -> dict[str, object]:
        return self.request.config.trace_params()


# An "&" that starts what reads as an entity (`&lt;`, `&#xab;`, `&amp;`): escaped, so a source that
# literally says "&lt;" is not turned into "<" on the way back. A lone "&" stays as written.
_ENTITY_START = r"&(?=#?[A-Za-z0-9]+;)"
_AMP_RE = re.compile(_ENTITY_START)


def escape(text: str) -> str:
    """Text inside a tag: angle brackets and their look-alikes become entities, and so does an
    "&" that would otherwise read as the start of one."""
    return _ESCAPE_RE.sub(lambda match: _ESCAPES[match.group()], _AMP_RE.sub("&amp;", text))


def escape_attribute(text: str | None, limit: int = MAX_ATTRIBUTE_CHARS) -> str:
    """A value inside a double-quoted attribute: one line, bounded, quotes escaped too."""
    flat = " ".join(_visible(text or "").split())[:limit]
    return escape(flat).replace('"', "&quot;")


def _visible(text: str) -> str:
    # Control and format characters (bidi overrides, zero-width) would hide what a value says.
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf") or c in "\n\t")


def _one_line(text: str, limit: int = MAX_NAME_CHARS) -> str:
    """A name inside the system turn: one line, and no quote that could end the quoted name."""
    return escape(" ".join(_visible(text).split())[:limit]).replace('"', "&quot;")


def order_sources(candidates: Sequence[Candidate]) -> list[Candidate]:
    """RAG-061: tier 1 first; within a tier, newer first, undated last; then the search order."""

    def key(item: tuple[int, Candidate]) -> tuple[int, int, float, int]:
        index, candidate = item
        dated = candidate.published_at is not None
        stamp = -_aware(candidate.published_at).timestamp() if candidate.published_at is not None else 0.0
        return (candidate.tier, 0 if dated else 1, stamp, index)

    return [candidate for _, candidate in sorted(enumerate(candidates), key=key)]


def _aware(value: datetime) -> datetime:
    """Stored dates are timestamptz; a value without a zone is read as UTC, never as server time."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _date(value: datetime, zone: ZoneInfo) -> str:
    """The calendar day in the institution's zone: 00:00 in Istanbul is 21:00 UTC the day before."""
    return _aware(value).astimezone(zone).date().isoformat()


def render_source(sid: str, candidate: Candidate, zone: ZoneInfo | None = None) -> str:
    zone = zone or ZoneInfo(GenerationSettings.timezone)
    attributes = [
        f'id="{sid}"',
        f'tier="{candidate.tier} {TIER_LABELS.get(candidate.tier, "unknown")}"',
        f'title="{escape_attribute(candidate.document_title)}"',
    ]
    if candidate.article_no:
        attributes.append(f'article="{escape_attribute(candidate.article_no, 40)}"')
    if candidate.context_header.strip():
        attributes.append(f'section="{escape_attribute(candidate.context_header)}"')
    if candidate.published_at is not None:
        attributes.append(f'date="{_date(candidate.published_at, zone)}"')
    if candidate.is_announcement and candidate.published_at is not None:
        # An announcement's date is given in the answer (RAG-063); an undated one is shown as an
        # ordinary source, so the model is never asked for a date it does not have.
        attributes.append('kind="announcement"')
    url = safe_url(candidate.external_url)
    if url:
        attributes.append(f'url="{escape_attribute(url, 500)}"')
    return f"<source {' '.join(attributes)}>\n{escape(_visible(candidate.text))}\n</source>"


def _conflicts(
    numbered: Sequence[PromptSource], conflicts: Iterable[tuple[uuid.UUID, uuid.UUID]]
) -> tuple[tuple[str, str], ...]:
    sid_of = {source.candidate.chunk_id: source.sid for source in numbered}
    order = {source.sid: n for n, source in enumerate(numbered)}
    pairs: set[tuple[str, str]] = set()
    for a, b in conflicts:
        if a in sid_of and b in sid_of and a != b:
            first, second = sorted((sid_of[a], sid_of[b]), key=order.__getitem__)
            pairs.add((first, second))
    return tuple(sorted(pairs, key=lambda pair: (order[pair[0]], order[pair[1]])))


def _announcements_with_older_sources(numbered: Sequence[PromptSource]) -> list[str]:
    """RAG-062: a dated announcement may change what an older or undated source says. Whether it
    does cannot be told without reading both, so the notice goes in whenever such a pair is
    among the chosen sources, and the model is told to stay silent when nothing changed."""
    found = []
    for source in numbered:
        announced = source.candidate.published_at
        if not source.candidate.is_announcement or announced is None:
            continue
        if any(
            other is not source
            and (other.candidate.published_at is None or _aware(other.candidate.published_at) < _aware(announced))
            for other in numbered
        ):
            found.append(source.sid)
    return found


def build_answer_prompt(
    *,
    institution: str,
    bot_name: str,
    question_masked: str,
    candidates: Sequence[Candidate],
    lang: Lang,
    pipeline: str,
    generation: GenerationSettings,
    conflicts: Iterable[tuple[uuid.UUID, uuid.UUID]] = (),
    canary: str | None = None,
    prompt_version: int = PROMPT_VERSION,
) -> AnswerPrompt:
    """The question must already be masked (SEC-030); the caller owns that step."""
    if prompt_version not in ANSWER_PROMPT_VERSIONS:
        raise ValueError("unknown answer prompt version")
    if not candidates:
        raise ValueError("an answer prompt needs at least one source")
    short = pipeline == SHORT_PIPELINE
    canary = canary or new_canary()
    if len(canary) != CANARY_LENGTH or any(c not in CANARY_ALPHABET for c in canary):
        raise ValueError("a canary is 16 letters and digits")
    numbered = tuple(PromptSource(f"S{n}", c) for n, c in enumerate(order_sources(candidates), 1))
    pairs = _conflicts(numbered, conflicts)
    system = load_prompt(PROMPT_NAME, prompt_version).render(
        institution=_one_line(institution),
        bot_name=_one_line(bot_name),
        max_words=str(MAX_WORDS_SHORT if short else MAX_WORDS),
        answer_language=LANGUAGE_NAMES[lang],
        canary=canary,
    )
    version = load_prompt(PROMPT_NAME, prompt_version).label
    notices: list[str] = []
    if pairs:
        conflict = load_prompt(CONFLICT_PROMPT_NAME, CONFLICT_PROMPT_VERSION)
        notices.append(conflict.render(pairs="; ".join(f"{a} and {b}" for a, b in pairs)))
        system += notices[-1]
        version += f"+c{CONFLICT_PROMPT_VERSION}"
    updates = _announcements_with_older_sources(numbered)
    if updates:
        update = load_prompt(UPDATE_PROMPT_NAME, UPDATE_PROMPT_VERSION)
        notices.append(update.render(announcements=", ".join(updates)))
        system += notices[-1]
        version += f"+u{UPDATE_PROMPT_VERSION}"
    zone = ZoneInfo(generation.timezone)
    sources = "\n".join(render_source(s.sid, s.candidate, zone) for s in numbered)
    user = f"<sources>\n{sources}\n</sources>\n<question>\n{escape(_visible(question_masked))}\n</question>"
    config = GenerationConfig(
        temperature=generation.temperature,
        max_output_tokens=generation.max_output_tokens_short if short else generation.max_output_tokens,
        thinking_level=generation.thinking_level,
    )
    request = LLMRequest(system=system, messages=(LLMMessage("user", user),), config=config, prompt_version=version)
    identity = f'{_one_line(institution)} for "{_one_line(bot_name)}"'
    return AnswerPrompt(request, canary, numbered, pairs, (identity,), tuple(notices))


# One left-to-right pass: "&amp;lt;" gives "&" and then the plain text "lt;", never "<".
_ENTITY_RE = re.compile(r"&(?:lt;|gt;|quot;|#x[0-9a-f]{2,5};|amp;(?=#?[A-Za-z0-9]+;))")
_UNESCAPES = {"&lt;": "<", "&gt;": ">", "&quot;": '"', "&amp;": "&"} | {
    ref: char for char, ref in _ESCAPES.items() if ref.startswith("&#x")
}


def unescape_model_text(text: str) -> str:
    """The model copies source text with our entities in it; turn exactly those back before the
    answer is shown or checked against the sources (#65). Any other entity stays as written.

    The result may hold real angle brackets: it is untrusted model output and goes through the
    output sanitizer and is rendered as text with limited Markdown (RAG-092, SEC-024), never as
    HTML."""
    return _ENTITY_RE.sub(lambda match: _UNESCAPES.get(match.group(), match.group()), text)


def is_no_answer(text: str) -> bool:
    """RAG-091: the model said the sources do not hold the answer. The marker at the start or at the
    end counts, so a half answer that ends in the marker is never shown as an answer."""
    return _NO_ANSWER_RE.search(text) is not None


def has_no_answer_marker(text: str) -> bool:
    """The marker anywhere in the model's own (unescaped-before) text: a source can only reach the
    model as entities, so a literal marker mid-reply is the model giving up, never answer text."""
    return _ANY_MARKER_RE.search(text) is not None


def no_answer_refusal(candidates: Sequence[Candidate], contact_info: str, lang: Lang) -> Refusal:
    """The localized refusal (RAG-051) for a `<<NO_ANSWER>>` reply; stored as `model_no_answer`."""
    return refusal(candidates, contact_info, lang, reason=MODEL_NO_ANSWER)
