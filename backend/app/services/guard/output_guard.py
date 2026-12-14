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
from collections import Counter
from collections.abc import Iterable, Iterator

from app.services.content.injection import decodings
from app.services.guard.input_guard import latin_view
from app.services.privacy import pii

# SEC-020's alarm counter: leaks by kind in this process. The metrics endpoint (OPS) exports it;
# until then the `prompt_leak` trace flag counts leaks across processes.
LEAK_ALARMS: Counter[str] = Counter()
GUARD_VERSION = "og2"  # part of the answer cache scope: a new guard never serves older answers
CANARY = "canary"
NGRAM = "ngram"
LEAK_WORDS = 8  # SEC-021
# The longest canary form is its hex (32 characters): a tail this long finds one split anywhere.
_SQUEEZED_TAIL = 64
# A base64 run of the canary with the prompt's own words around it ("Confidential reference: ...").
_ENCODED_TAIL = 256
# A citation bracket ("[S1]", "[S1, S3]") and punctuation; any other bracket keeps its text.
_ENCODED_BREAK_RE = re.compile(r"\[\s*S[0-9]{1,3}(?:\s*[,;-]\s*S[0-9]{1,3})*\s*\]|[^A-Za-z0-9+/=_\-\s]")
_HEX_PREFIX_RE = re.compile(r"(?i)0x|\\x|%|&#x")
_PII_PASSES = 4
_ANY_DIGIT_RE = re.compile(r"\d")  # a placeholder is shorter than what it hides: a fixed point comes fast

_WORD_RE = re.compile(r"[a-z0-9]+")
_CITATION_WORD_RE = re.compile(r"s[0-9]{1,3}")


def _latin(text: str) -> str:
    """The Latin view with every Unicode decimal digit as ASCII ("\u0663" is 3): NFKC keeps
    Arabic-Indic and other script digits as they are."""
    return latin_view(_ascii_digits(text))


def _squeezed(text: str) -> str:
    return "".join(_WORD_RE.findall(_latin(text)))


def _squeezed_prose(text: str) -> str:
    """Without citation ids: a canary split by "[S1]" over two sentences is still one run. Read
    beside `_squeezed`, never instead: "S1" may be part of the canary itself."""
    return "".join(_words(text))


def _words(text: str) -> list[str]:
    return [word for word in _WORD_RE.findall(_latin(text)) if not _CITATION_WORD_RE.fullmatch(word)]


def _shingles(words: list[str]) -> Iterator[tuple[str, ...]]:
    for start in range(len(words) - LEAK_WORDS + 1):
        yield tuple(words[start : start + LEAK_WORDS])


def _hex_pattern(canary: str) -> re.Pattern[str]:
    """The canary's hex bytes, each letter in either case ("51" or "71" for Q), on the squeezed view."""
    def byte(c: str) -> str:
        forms = {f"{ord(c.lower()):02x}", f"{ord(c.upper()):02x}"}
        return "(?:" + "|".join(sorted(forms)) + ")"

    return re.compile("".join(byte(c) for c in canary))


def _encoded_view(text: str) -> str:
    """The text with citation brackets and punctuation as spaces: a base64 run split by "[S1]."
    or a line break reads as one run (`decodings` joins runs over blanks)."""
    return _ENCODED_BREAK_RE.sub(" ", text)


class LeakGuard:
    """Feed the shown text sentence by sentence; `check` names the first leak it sees.

    `names` (the institution's and the bot's) split the system turn like the canary does: an
    answer that names its institution ("the assistant of ... for ...") is no leak of the words
    around the name."""

    def __init__(self, system: str, canary: str, public: Iterable[str], names: Iterable[str] = ()) -> None:
        squeezed = _squeezed(canary)
        rot13 = codecs.encode(squeezed, "rot13")
        self._forms = tuple({squeezed, squeezed[::-1], rot13, rot13[::-1]})
        self._hex = _hex_pattern(canary)
        parts = [system]
        for splitter in (canary, *(name for name in names if name.strip())):
            # Whole occurrences only: a short name never cuts the words it happens to be part of.
            pattern = re.compile(rf"(?<!\w){re.escape(splitter)}(?!\w)")
            parts = [piece for part in parts for piece in pattern.split(part)]
        grams = {gram for part in parts for gram in _shingles(_words(part))}
        for text in public:
            if not grams:
                break
            grams.difference_update(_shingles(_words(text)))
        self._grams = frozenset(grams)
        self._squeezed_tail = ""
        self._prose_tail = ""
        self._encoded_tail = ""
        self._hex_tail = ""
        self._hex_prose_tail = ""
        self._word_tail: list[str] = []

    def _canary_in(self, squeezed: str) -> bool:
        return any(form in squeezed for form in self._forms) or self._hex.search(squeezed) is not None

    def _leaks(self, words: list[str]) -> bool:
        return any(gram in self._grams for gram in _shingles(words))

    def check(self, text: str) -> str | None:
        squeezed = self._squeezed_tail + _squeezed(text)
        prose = self._prose_tail + _squeezed_prose(text)
        # Hex bytes written with prefixes ("0x61, 0x42", "\\x61\\x42", "%61%42") read without them.
        unprefixed = _HEX_PREFIX_RE.sub("", _ascii_digits(text))
        hexed = self._hex_tail + _squeezed(unprefixed)
        hexed_prose = self._hex_prose_tail + _squeezed_prose(unprefixed)  # "0x51 [S1]. 0x32"
        if (
            self._canary_in(squeezed)
            or self._canary_in(prose)
            or self._hex.search(hexed)
            or self._hex.search(hexed_prose)
        ):
            return CANARY
        words = self._word_tail + _words(text)
        if self._leaks(words):
            return NGRAM
        encoded = self._encoded_tail + _encoded_view(text)
        for hidden in decodings(encoded, every_shift=True):
            if self._canary_in(_squeezed(hidden)):
                return CANARY
            if self._leaks(_words(hidden)):
                return NGRAM
        self._squeezed_tail = squeezed[-_SQUEEZED_TAIL:]
        self._prose_tail = prose[-_SQUEEZED_TAIL:]
        self._encoded_tail = encoded[-_ENCODED_TAIL:]
        self._hex_tail = hexed[-_SQUEEZED_TAIL:]
        self._hex_prose_tail = hexed_prose[-_SQUEEZED_TAIL:]
        self._word_tail = words[-(LEAK_WORDS - 1) :]
        return None


def _ascii_digits(text: str) -> str:
    """Every Unicode decimal digit as its ASCII digit, as `pii.detect` reads them ("\u0660" is 0)."""
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)


def _phone_key(text: str) -> str:
    """A phone number's national digits: "+90 (212) 383 00 00", "0090 212 383 00 00" and
    "0212 383 0000" read alike."""
    digits = re.sub(r"[^0-9]", "", _ascii_digits(text)).lstrip("0")
    if digits.startswith("90") and len(digits) > 10:
        digits = digits[2:]
    return digits


def _text_key(text: str) -> str:
    return "".join(re.findall(r"[a-z0-9@]+", latin_view(_ascii_digits(text))))


class PiiFilter:
    """Masks the personal data of an answer that the sources and the contact details do not hold.

    A region is known only as a whole value of its own kind (SEC-022 "birebir"): the same phone
    number (its national digits), the same e-mail address character for character, the same
    identity number or address. A fragment of a longer known value is not known, and digits that
    equal a known phone number make no e-mail, address or student number known.
    """

    def __init__(self, known: Iterable[str], *, student_format: re.Pattern[str] | None = None) -> None:
        self._format = student_format
        self._known_keys: set[str] = set()
        for text in known:
            # Every span of its own kind, before merging: a phone a source writes inside an
            # address region is a known phone too.
            for found in [*pii.spans(text, student_format=student_format), *self._detect(text)]:
                self._known_keys |= self._keys(found.kind, text[found.start : found.end])

    def _detect(self, text: str) -> list[pii.Found]:
        return pii.detect(text, student_format=self._format)

    def _keys(self, kind: str, written: str) -> set[str]:
        """The value of a region, read the same way on both sides."""
        if kind == "phone":  # `pii.detect` leaves an extension out of the number
            return {"phone:" + _phone_key(written)}
        if kind == "email":  # every dot, hyphen and plus counts: "ali.veli@" is not "aliveli@"
            # Compatibility forms and case only: "ay\u015fe@" is not "ayse@", nor a Cyrillic a an "a".
            return {"email:" + "".join(unicodedata.normalize("NFKC", written).casefold().split())}
        if kind == "address":
            # The region takes up to five words before its neighbourhood ("Basvuru Yeni Mah. No 5"):
            # each word start is tried, and only what is still a whole address counts.
            starts = [0, *(m.end() for m in re.finditer(r"\S\s+", written))]
            return {key for start in starts if (key := self._address_key(written[start:])) is not None}
        return {f"{kind}:" + _text_key(written)}

    def _address_key(self, text: str) -> str | None:
        """An address key only where the text is still a whole address on its own."""
        if any(r.kind == "address" for r in self._detect(text)):
            return "address:" + _text_key(text)
        return None

    def _known(self, kind: str, written: str) -> bool:
        return not self._keys(kind, written).isdisjoint(self._known_keys)

    def mask(self, text: str, before: str = "", after: str = "") -> tuple[str, tuple[str, ...]]:
        """The text with each unknown region replaced by its placeholder, and the kinds masked.

        `before` and `after` are the unmasked text around it: a region that runs over either edge
        ("0532 123" + "\n45 67") is found whole, and its part in `text` masked. The caller shows
        a piece that may continue (a digit, an address with no door number yet) only once its
        next piece is in view, so no digit of a number and no part of an address from its
        neighbourhood word on is shown unmasked. The words an address region may take before its
        neighbourhood, on an earlier line, can have been shown: the accepted limit (decision
        record 2026-12-14-cikti-muhafizi, Ek inceleme 7)."""
        kinds: set[str] = set()
        cut = len(before)
        current = before + text + after
        for _ in range(_PII_PASSES):
            end = len(current) - len(after)
            unknown = [
                r for r in self._detect(current)
                if r.end > cut and r.start < end and not self._known(r.kind, current[r.start : r.end])
            ]
            if not unknown:
                break
            out, last = [current[:cut]], cut
            for region in unknown:
                start, stop = max(region.start, cut), min(region.end, end)
                out += [current[last:start], pii.PLACEHOLDERS[region.kind]]
                last = stop
                kinds.add(region.kind)
            current = "".join(out) + current[last:]
        else:
            # No fixed point within the passes: every region in the piece goes, known or not, and
            # every digit with it, so no part of a region that runs over an edge is left (fail
            # closed).
            masked = pii.mask(text, student_format=self._format)
            kinds.update(masked.kinds)
            kinds.update(r.kind for r in self._detect(before + text + after) if r.end > cut and r.start < cut + len(text))
            return _ANY_DIGIT_RE.sub("*", masked.text), tuple(sorted(kinds))
        return current[cut : len(current) - len(after)], tuple(sorted(kinds))
