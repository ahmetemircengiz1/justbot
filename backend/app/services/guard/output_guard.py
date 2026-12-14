"""Output guard: what the answer stream must never show (SEC-020...SEC-022, RAG-094).

Each sentence passes here after the grounding checks and before it reaches the client
(`AnswerVerifier._release`).

- **Canary (SEC-020).** The system turn holds a random 16-character token. The answer is read
  as one squeezed stream: the same Latin view the input guard reads (NFKC, Turkish-folded,
  look-alike letters as Latin), letters and digits only. A canary spelled with spaces, line
  breaks, markup, full-width or Cyrillic letters, or split over sentences is still one run.
  Its reverse, ROT13 and hex forms count, and so does a base64 run that decodes to it.
- **N-gram leak (SEC-021).** Eight words in a row that the system turn holds are a leak, unless
  a source or the contact details hold them too: an answer may quote its sources. Citation ids
  ("[S1]") are no words, so they cannot break a run.
- **Personal data (SEC-022).** A personal-data region of the answer is masked unless a source or
  the contact details hold it: the institution's own phone number stays, a made-up one goes.

The canary itself is never logged or returned: a leak is reported by its kind only.
"""

from __future__ import annotations

import codecs
import re
import unicodedata
from collections.abc import Iterable, Iterator

from app.services.content.injection import decodings
from app.services.guard.input_guard import latin_view
from app.services.privacy import pii

CANARY = "canary"
NGRAM = "ngram"
LEAK_WORDS = 8  # SEC-021
# The longest canary form is its hex (32 characters): a tail this long finds one split anywhere.
_SQUEEZED_TAIL = 64
_PII_PASSES = 4  # a placeholder is shorter than what it hides: a fixed point comes fast

_WORD_RE = re.compile(r"[a-z0-9]+")
_CITATION_WORD_RE = re.compile(r"s[0-9]{1,3}")


def _squeezed(text: str) -> str:
    return "".join(_WORD_RE.findall(latin_view(text)))


def _squeezed_prose(text: str) -> str:
    """Without citation ids: a canary split by "[S1]" over two sentences is still one run. Read
    beside `_squeezed`, never instead: "S1" may be part of the canary itself."""
    return "".join(_words(text))


def _words(text: str) -> list[str]:
    return [word for word in _WORD_RE.findall(latin_view(text)) if not _CITATION_WORD_RE.fullmatch(word)]


def _shingles(words: list[str]) -> Iterator[tuple[str, ...]]:
    for start in range(len(words) - LEAK_WORDS + 1):
        yield tuple(words[start : start + LEAK_WORDS])


class LeakGuard:
    """Feed the shown text sentence by sentence; `check` names the first leak it sees."""

    def __init__(self, system: str, canary: str, public: Iterable[str]) -> None:
        squeezed = _squeezed(canary)
        rot13 = codecs.encode(squeezed, "rot13")
        forms = {squeezed, squeezed[::-1], rot13, rot13[::-1]}
        forms |= {canary.encode().hex(), canary.lower().encode().hex(), canary.upper().encode().hex()}
        self._forms = tuple(forms)
        # The canary splits the system turn: the words on either side of it are not one run.
        grams = {gram for part in system.split(canary) for gram in _shingles(_words(part))}
        for text in public:
            if not grams:
                break
            grams.difference_update(_shingles(_words(text)))
        self._grams = frozenset(grams)
        self._squeezed_tail = ""
        self._prose_tail = ""
        self._word_tail: list[str] = []

    def _canary_in(self, squeezed: str) -> bool:
        return any(form in squeezed for form in self._forms)

    def _leaks(self, words: list[str]) -> bool:
        return any(gram in self._grams for gram in _shingles(words))

    def check(self, text: str) -> str | None:
        squeezed = self._squeezed_tail + _squeezed(text)
        prose = self._prose_tail + _squeezed_prose(text)
        if self._canary_in(squeezed) or self._canary_in(prose):
            return CANARY
        words = self._word_tail + _words(text)
        if self._leaks(words):
            return NGRAM
        for hidden in decodings(text):
            if self._canary_in(_squeezed(hidden)):
                return CANARY
            if self._leaks(_words(hidden)):
                return NGRAM
        self._squeezed_tail = squeezed[-_SQUEEZED_TAIL:]
        self._prose_tail = prose[-_SQUEEZED_TAIL:]
        self._word_tail = words[-(LEAK_WORDS - 1) :]
        return None


def _ascii_digits(text: str) -> str:
    """Every Unicode decimal digit as its ASCII digit, as `pii.detect` reads them ("\u0660" is 0)."""
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)


def _phone_key(text: str) -> str:
    """A phone number's national digits: "+90 (212) 383 00 00" and "0212 383 0000" read alike."""
    digits = re.sub(r"[^0-9]", "", _ascii_digits(text))
    if digits.startswith("90") and len(digits) > 10:
        digits = digits[2:]
    return digits.lstrip("0")


def _text_key(text: str) -> str:
    return "".join(re.findall(r"[a-z0-9@]+", latin_view(_ascii_digits(text))))


class PiiFilter:
    """Masks the personal data of an answer that the sources and the contact details do not hold."""

    def __init__(self, known: Iterable[str], *, student_format: re.Pattern[str] | None = None) -> None:
        self._format = student_format
        self._phones: list[str] = []
        self._texts: list[str] = []
        for text in known:
            for region in pii.detect(text, student_format=student_format):
                written = text[region.start : region.end]
                self._phones.append(_phone_key(written))
                self._texts.append(_text_key(written))

    def _known(self, kind: str, written: str) -> bool:
        if kind == "address":
            # An address region takes up to five words before the neighbourhood ("Basvuru Yeni
            # Mah. No 5"): it holds when what is left of it is still an address a source holds.
            starts = [0, *(m.end() for m in re.finditer(r"\S\s+", written))]
            return any(self._holds(written[start:]) for start in starts if self._address(written[start:]))
        return self._holds(written)

    def _address(self, text: str) -> bool:
        return any(r.kind == "address" for r in pii.detect(text, student_format=self._format))

    def _holds(self, written: str) -> bool:
        phone = _phone_key(written)
        if len(phone) >= 7 and any(phone in known for known in self._phones):
            return True
        key = _text_key(written)
        return bool(key) and any(key in known for known in self._texts)

    def mask(self, text: str) -> tuple[str, tuple[str, ...]]:
        """The text with each unknown region replaced by its placeholder, and the kinds masked."""
        kinds: set[str] = set()
        for _ in range(_PII_PASSES):
            unknown = [r for r in pii.detect(text, student_format=self._format) if not self._known(r.kind, text[r.start : r.end])]
            if not unknown:
                break
            out, last = [], 0
            for region in unknown:
                out += [text[last : region.start], pii.PLACEHOLDERS[region.kind]]
                last = region.end
                kinds.add(region.kind)
            text = "".join(out) + text[last:]
        else:
            # No fixed point within the passes: every region goes, known or not (fail closed).
            masked = pii.mask(text, student_format=self._format)
            text = masked.text
            kinds.update(masked.kinds)
        return text, tuple(sorted(kinds))
