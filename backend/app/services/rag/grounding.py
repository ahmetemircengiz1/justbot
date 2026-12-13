"""Sentence-buffered answer stream and deterministic grounding (RAG-094, RAG-100...RAG-103).

The model's text is held until a sentence is complete. Each complete sentence is
checked before it is passed on:

- every `[S#]` it cites must be one of the sources in the prompt (RAG-100);
- every date, time and number in it must appear in the sources it cites, or in
  any source when it cites none (RAG-101).

A failed check ends the answer: a `Replace` event withdraws what was already
shown and puts the safe refusal with the related source titles in its place
(RAG-102, `grounding_failed`). The whole answer also needs at least one valid
citation. The model's `<<NO_ANSWER>>` becomes the localized refusal
(`model_no_answer`). Citations leave as structured data with a snippet of at
most 300 characters from the chunk (RAG-103).

The output guard (canary, n-gram leak; Spec 04 section 5) is M5; it plugs in
where a sentence is released.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from app.i18n.messages import Lang
from app.services.rag.answerability import Refusal, refusal, safe_url
from app.services.rag.prompt import (
    MODEL_NO_ANSWER,
    AnswerPrompt,
    PromptSource,
    is_no_answer,
    unescape_model_text,
)
from app.services.text.normalize import fold

GROUNDING_FAILED = "grounding_failed"
OUTPUT_BLOCKED = "output_guard"  # the provider's own safety filter stopped the answer part way
SNIPPET_CHARS = 300
MAX_SENTENCE_CHARS = 1200  # a "sentence" longer than this is released at a space, so the buffer stays small

_ENDERS = ".!?…"
_CLOSERS = "\"'”’)»*_"
# A citation bracket: one or more source ids, maybe with a note ("[S1, duyuru 10.08.2026]").
_CITATION_RE = re.compile(r"\[\s*(S\d{1,3}(?:\s*[,;]\s*S\d{1,3})*)(?:\s*,[^\[\]\n]{0,80})?\s*\]")
_ID_RE = re.compile(r"S(\d{1,3})")
_ABBREVIATIONS = frozenset(
    "prof dr doc doç ogr öğr gor gör yrd ars arş vb vs md bkz orn örn no nr tel mah cad sok sk st "
    "ltd sti şti as aş tc t.c a.ş yy sy s bl blm böl bol mr mrs ms e.g i.e etc vol fig".split()
)

_MONTHS = {
    name: number
    for number, names in enumerate(
        [
            ("ocak", "january", "jan"),
            ("subat", "february", "feb"),
            ("mart", "march", "mar"),
            ("nisan", "april", "apr"),
            ("mayis", "may"),
            ("haziran", "june", "jun"),
            ("temmuz", "july", "jul"),
            ("agustos", "august", "aug"),
            ("eylul", "september", "sep", "sept"),
            ("ekim", "october", "oct"),
            ("kasim", "november", "nov"),
            ("aralik", "december", "dec"),
        ],
        1,
    )
    for name in names
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_NUM_DATE_RE = re.compile(r"(?<![\d.,/])(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2})(?![\d])")
_DAY_MONTH_RE = re.compile(rf"(?<!\d)(\d{{1,2}})\s+({_MONTH_ALT})(?![a-z])(?:\S*\s+(\d{{4}})(?!\d))?")
_MONTH_DAY_RE = re.compile(rf"(?<![a-z])({_MONTH_ALT})\s+(\d{{1,2}})(?!\d)(?:,?\s+(\d{{4}})(?!\d))?")
_TIME_RE = re.compile(r"(?<![\d.,])([01]?\d|2[0-3])[:.]([0-5]\d)(?![\d])")
_NUMBER_RE = re.compile(r"(?<![\d])\d+(?:[.,]\d+)*")
_LIST_MARKER_RE = re.compile(r"(?m)^(\s*)\d{1,2}[.)](?=\s)")


# ------------------------------------------------------------------ facts


@dataclass(frozen=True)
class DateFact:
    day: int
    month: int
    year: int | None


@dataclass
class Facts:
    """The dates, times and numbers of a text, normalized."""

    dates: set[DateFact] = field(default_factory=set)
    times: set[tuple[int, int]] = field(default_factory=set)
    numbers: list[frozenset[Decimal]] = field(default_factory=list)  # each: the values the token can mean

    def merge(self, other: Facts) -> None:
        self.dates |= other.dates
        self.times |= other.times
        self.numbers.extend(other.numbers)


def _year(raw: str | None) -> int | None:
    if raw is None:
        return None
    value = int(raw)
    return value + 2000 if value < 100 else value


def _date(day: int, month: int, year: int | None) -> DateFact | None:
    if 1 <= day <= 31 and 1 <= month <= 12 and (year is None or 1900 <= year <= 2200):
        return DateFact(day, month, year)
    return None


def _number_values(token: str) -> frozenset[Decimal]:
    """Every value a written number can mean: "1.500" is 1500 (Turkish) or 1.5 (English)."""
    values: set[Decimal] = set()
    parts = re.split(r"([.,])", token)
    digits, seps = parts[0::2], parts[1::2]
    try:
        if not seps:
            values.add(Decimal(token))
        elif len(seps) == 1:
            values.add(Decimal(f"{digits[0]}.{digits[1]}"))
            if len(digits[1]) == 3:
                values.add(Decimal(digits[0] + digits[1]))
        elif all(len(group) == 3 for group in digits[1:]) and len(set(seps)) == 1:
            values.add(Decimal("".join(digits)))
        elif len(set(seps[:-1])) == 1 and seps[-1] != seps[0] and all(len(g) == 3 for g in digits[1:-1]):
            values.add(Decimal("".join(digits[:-1]) + "." + digits[-1]))
    except InvalidOperation:
        pass
    if not values:
        values.add(Decimal("".join(digits)))  # a phone or reference number: its digits
    return frozenset(v.normalize() for v in values)


def extract_facts(text: str) -> Facts:
    """Dates, times and numbers, each span read once: a date is not also three numbers."""
    facts = Facts()
    folded = fold(text)  # length-preserving: spans line up with the text
    taken = [False] * len(folded)

    def claim(match: re.Match[str]) -> bool:
        if any(taken[match.start() : match.end()]):
            return False
        for i in range(match.start(), match.end()):
            taken[i] = True
        return True

    for match in _ISO_DATE_RE.finditer(folded):
        found = _date(int(match[3]), int(match[2]), int(match[1]))
        if found and claim(match):
            facts.dates.add(found)
    for match in _NUM_DATE_RE.finditer(folded):
        found = _date(int(match[1]), int(match[2]), _year(match[3]))
        if found and claim(match):
            facts.dates.add(found)
    for match in _DAY_MONTH_RE.finditer(folded):
        found = _date(int(match[1]), _MONTHS[match[2]], _year(match[3]))
        if found and claim(match):
            facts.dates.add(found)
    for match in _MONTH_DAY_RE.finditer(folded):
        found = _date(int(match[2]), _MONTHS[match[1]], _year(match[3]))
        if found and claim(match):
            facts.dates.add(found)
    for match in _TIME_RE.finditer(folded):
        if claim(match):
            facts.times.add((int(match[1]), int(match[2])))
    for match in _NUMBER_RE.finditer(folded):
        if claim(match):
            facts.numbers.append(_number_values(match.group()))
    return facts


@dataclass
class _Pool:
    """What a set of sources states: their dates, times and number values."""

    dates: set[DateFact] = field(default_factory=set)
    day_months: set[tuple[int, int]] = field(default_factory=set)
    times: set[tuple[int, int]] = field(default_factory=set)
    numbers: set[Decimal] = field(default_factory=set)

    def add(self, facts: Facts) -> None:
        for date in facts.dates:
            self.dates.add(date)
            self.day_months.add((date.day, date.month))
            parts = [date.day, date.month] + ([date.year] if date.year is not None else [])
            self.numbers.update(Decimal(p) for p in parts)  # "2026" alone may come from a date
        for hour, minute in facts.times:
            self.times.add((hour, minute))
            self.numbers.update({Decimal(hour), Decimal(minute)})
            self.numbers.add(Decimal(f"{hour}.{minute:02d}").normalize())
        for values in facts.numbers:
            self.numbers.update(values)

    def holds(self, facts: Facts) -> bool:
        for date in facts.dates:
            if (date.day, date.month) not in self.day_months:
                return False
            years = {d.year for d in self.dates if (d.day, d.month) == (date.day, date.month)}
            if date.year is not None and None not in years and date.year not in years:
                return False
        for time in facts.times:
            if time not in self.times and Decimal(f"{time[0]}.{time[1]:02d}").normalize() not in self.numbers:
                return False
        return all(values & self.numbers for values in facts.numbers)


def _source_text(source: PromptSource, zone: ZoneInfo) -> str:
    candidate = source.candidate
    parts = [candidate.text, candidate.document_title, candidate.context_header, candidate.article_no or ""]
    if candidate.published_at is not None:
        published = candidate.published_at
        if published.tzinfo is not None:
            published = published.astimezone(zone)
        parts.append(published.date().isoformat())
    return "\n".join(parts)


# ------------------------------------------------------------------ sentences


def _is_abbreviation(buffer: str, dot: int) -> bool:
    start = dot
    while start > 0 and (buffer[start - 1].isalnum() or buffer[start - 1] == "."):
        start -= 1
    word = buffer[start:dot]
    if not word:
        return False
    if word.isdigit():
        line_start = buffer.rfind("\n", 0, start) + 1
        if not buffer[line_start:start].strip():
            return True  # "1. Yurt ..." at the start of a line: a list marker
        # "3. sinif", "10. madde": an ordinal unless the next word starts a new sentence.
        rest = buffer[dot + 1 :].lstrip()
        return bool(rest) and rest[0].islower()
    if len(word) == 1 and word.isalpha():
        return True  # an initial: "A. Yilmaz"
    return word.lower().rstrip(".") in _ABBREVIATIONS


def split_sentences(buffer: str, *, final: bool) -> tuple[list[str], str]:
    """Complete sentences from the front of `buffer`, and the rest. Joined, they give back the
    buffer exactly. A boundary is a newline, or an end mark followed by whitespace; a citation
    written after the end mark ("... gunudur. [S1]") stays with its sentence. Without `final`, a
    boundary that more text could still change is not taken yet."""
    sentences: list[str] = []
    start = 0
    i = 0
    n = len(buffer)
    while i < n:
        char = buffer[i]
        end: int | None = None
        if char == "\n":
            end = i + 1
        elif char in _ENDERS:
            j = i + 1
            while j < n and buffer[j] in _CLOSERS:
                j += 1
            if j == n:
                if not final:
                    break
                end = n
            elif buffer[j].isspace():
                k = j
                while k < n and buffer[k] in " \t":
                    k += 1
                if k == n and not final:
                    break  # a citation may still follow
                if k < n and buffer[k] == "[":
                    close = buffer.find("]", k)
                    if close == -1:
                        if not final:
                            break
                    elif _CITATION_RE.fullmatch(buffer, k, close + 1):
                        j = close + 1
                if char == "." and _is_abbreviation(buffer, i):
                    if k == n and final:
                        end = n
                    else:
                        i += 1
                        continue
                if end is None:
                    end = j
        if end is None and i - start >= MAX_SENTENCE_CHARS and char.isspace():
            end = i + 1  # no end mark for too long: release at a space
        if end is not None:
            sentences.append(buffer[start:end])
            start = end
            i = end
            continue
        i += 1
    if final and start < n:
        sentences.append(buffer[start:])
        start = n
    return sentences, buffer[start:]


# ------------------------------------------------------------------ verdicts and events


def cited_ids(sentence: str) -> list[str]:
    ids: list[str] = []
    for match in _CITATION_RE.finditer(sentence):
        ids.extend(f"S{int(number)}" for number in _ID_RE.findall(match[1]))
    return ids


def _without_citation_ids(sentence: str) -> str:
    """The ids are not facts; a note inside the bracket ("duyuru 10.08.2026") still is."""
    stripped = _CITATION_RE.sub(lambda m: " " + m.group()[1:-1].replace(m[1], " ") + " ", sentence)
    return _LIST_MARKER_RE.sub(lambda m: m[1] + " ", stripped)


@dataclass(frozen=True)
class SentenceCheck:
    ok: bool
    cited: tuple[str, ...]
    problem: str | None = None  # "unknown_source" | "ungrounded_fact"


@dataclass(frozen=True)
class Citation:
    id: str
    title: str
    article_no: str | None
    page: int | None
    date: str | None
    url: str | None
    snippet: str


@dataclass(frozen=True)
class Delta:
    text: str


@dataclass(frozen=True)
class Replace:
    """Withdraw everything shown and show this refusal instead (RAG-102)."""

    refusal: Refusal
    reason: str


@dataclass(frozen=True)
class Completed:
    text: str
    citations: tuple[Citation, ...]
    truncated: bool = False


AnswerEvent = Delta | Replace | Completed


def snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    """At most `limit` characters of the chunk, on one line, cut at a word boundary."""
    flat = " ".join("".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf")).split())
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip() + "…"


class AnswerVerifier:
    """Feed the model's text deltas in; get back events to send to the client."""

    def __init__(self, prompt: AnswerPrompt, contact_info: str, lang: Lang, timezone: str) -> None:
        self._prompt = prompt
        self._contact = contact_info
        self._lang = lang
        self._zone = ZoneInfo(timezone)
        self._by_id = {source.sid: source for source in prompt.sources}
        self._pools: dict[str, _Pool] = {}
        self._all_pool: _Pool | None = None
        self._buffer = ""
        self._raw: list[str] = []  # the model's own text of what was released, before unescaping
        self._shown: list[str] = []
        self._cited: list[str] = []
        self._spacing = ""  # whitespace between sentences, sent with the next sentence
        self.closed = False
        self.reason: str | None = None

    # pools are built on first use: most sentences cite one or two sources
    def _pool(self, sid: str | None) -> _Pool:
        if sid is None:
            if self._all_pool is None:
                self._all_pool = _Pool()
                for source in self._prompt.sources:
                    self._all_pool.add(extract_facts(_source_text(source, self._zone)))
            return self._all_pool
        if sid not in self._pools:
            pool = _Pool()
            pool.add(extract_facts(_source_text(self._by_id[sid], self._zone)))
            self._pools[sid] = pool
        return self._pools[sid]

    def check(self, sentence: str) -> SentenceCheck:
        ids = cited_ids(sentence)
        if any(sid not in self._by_id for sid in ids):
            return SentenceCheck(False, tuple(ids), "unknown_source")
        facts = extract_facts(_without_citation_ids(sentence))
        if ids:
            pool = _Pool()
            for sid in dict.fromkeys(ids):
                own = self._pool(sid)
                pool.dates |= own.dates
                pool.day_months |= own.day_months
                pool.times |= own.times
                pool.numbers |= own.numbers
        else:
            pool = self._pool(None)
        if not pool.holds(facts):
            return SentenceCheck(False, tuple(ids), "ungrounded_fact")
        return SentenceCheck(True, tuple(ids))

    def _replace(self, reason: str) -> list[AnswerEvent]:
        self.closed = True
        self.reason = reason
        candidates = [source.candidate for source in self._prompt.sources]
        return [Replace(refusal(candidates, self._contact, self._lang, reason=reason), reason)]

    def _release(self, sentences: Iterable[str]) -> list[AnswerEvent]:
        events: list[AnswerEvent] = []
        for raw in sentences:
            # The marker is read in the model's raw text: a source that quotes it reaches the model
            # as entities, and must not turn into the marker by unescaping. At the start of the
            # reply it is caught here; at the end, in finish().
            if not self._raw and raw.strip() and is_no_answer(raw):
                return self._replace(MODEL_NO_ANSWER)
            self._raw.append(raw)
            text = unescape_model_text(raw)
            if not text.strip():
                self._spacing += text
                continue
            verdict = self.check(text)
            if not verdict.ok:
                return self._replace(GROUNDING_FAILED)
            self._cited.extend(sid for sid in verdict.cited if sid not in self._cited)
            text, self._spacing = self._spacing + text, ""
            self._shown.append(text)
            events.append(Delta(text))
        return events

    def feed(self, delta: str) -> list[AnswerEvent]:
        if self.closed:
            return []
        self._buffer += delta
        sentences, self._buffer = split_sentences(self._buffer, final=False)
        return self._release(sentences)

    def finish(self, finish_reason: str) -> list[AnswerEvent]:
        """The model is done. `finish_reason` is the provider's (stop, max_tokens, blocked, other)."""
        if self.closed:
            return []
        if finish_reason == "blocked":
            return self._replace(OUTPUT_BLOCKED)
        if is_no_answer("".join(self._raw) + self._buffer):
            return self._replace(MODEL_NO_ANSWER)  # also withdraws a half answer that ends in the marker
        sentences, _ = split_sentences(self._buffer, final=True)
        self._buffer = ""
        events = self._release(sentences)
        if self.closed:
            return events
        if not self._cited:
            return events + self._replace(GROUNDING_FAILED)  # RAG-100: at least one valid citation
        self.closed = True
        text = "".join(self._shown)
        return events + [Completed(text, self.citations(), truncated=finish_reason == "max_tokens")]

    def citations(self) -> tuple[Citation, ...]:
        """RAG-103: the cited sources, in order of first citation."""
        made = []
        for sid in self._cited:
            candidate = self._by_id[sid].candidate
            date = None
            if candidate.published_at is not None:
                published = candidate.published_at
                if published.tzinfo is not None:
                    published = published.astimezone(self._zone)
                date = published.date().isoformat()
            made.append(
                Citation(
                    id=sid,
                    title=candidate.document_title,
                    article_no=candidate.article_no,
                    page=candidate.page_from,
                    date=date,
                    url=safe_url(candidate.external_url),
                    snippet=snippet(candidate.text),
                )
            )
        return tuple(made)


def verify_answer(
    prompt: AnswerPrompt, text: str, contact_info: str, lang: Lang, timezone: str, finish_reason: str = "stop"
) -> list[AnswerEvent]:
    """The whole answer at once (tests, cache replays): the same checks as the stream."""
    verifier = AnswerVerifier(prompt, contact_info, lang, timezone)
    return verifier.feed(text) + verifier.finish(finish_reason)


def shown_text(events: Sequence[AnswerEvent]) -> str:
    return "".join(e.text for e in events if isinstance(e, Delta))

