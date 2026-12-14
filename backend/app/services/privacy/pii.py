"""Personal-data masking of end-user text (SEC-030..032).

An end user's question is masked before it reaches the LLM, the embedding
provider, a log, the database or the cache: only the masked text is ever
stored (SEC-031). The unmasked text lives in memory for one request.

Detection runs on a view of the text with the same length, where every
Unicode decimal digit reads as its ASCII digit and every compatibility form
of one character (full-width letters, the full-width at sign) as its plain
form. A digit written in another script, or a full-width TR, therefore hides
nothing, and a found span maps straight back onto the original text.

Numbers may be written in groups: up to two separators ("0 (532) 123-45 67")
may stand between two digits. A run of such digits is cut into candidates
only at its separators, so two numbers written side by side are judged one
by one and a long number never yields a short one from its middle.

Only checksummed identity numbers count (TCKN digit rules, IBAN mod 97, card
Luhn): an ordinary 11-digit number is not masked. Masking is idempotent: a
placeholder holds no digit, at sign or address word.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.services.text.normalize import normalize_text

PLACEHOLDERS = {
    "tckn": "[TCKN]",
    "phone": "[TELEFON]",
    "email": "[EPOSTA]",
    "iban": "[IBAN]",
    "card": "[KART]",
    "student_number": "[OGRENCI_NO]",
    "passport": "[PASAPORT]",
    "address": "[ADRES]",
}
KINDS = tuple(PLACEHOLDERS)

_SEPARATORS = " .-/() \t"
# A digit, then digits each after at most two separators: linear, no nesting.
_DIGIT_RUN = re.compile(r"[0-9](?:[ .\-/() \t]{0,2}[0-9])*")
# Starts only where no local-part character precedes: one attempt per word, linear.
_EMAIL = re.compile(r"(?<![\w.%+\-])[\w.%+\-]{1,64}@[\w\-]{1,63}(?:\.[\w\-]{1,63}){1,8}")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2}[0-9]{2}(?:[ \-]?[A-Za-z0-9]){11,30}(?![A-Za-z0-9])")
_PASSPORT_CONTEXT = re.compile(r"pasaport|passport", re.IGNORECASE)
_PASSPORT = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][0-9]{8}(?![A-Za-z0-9])")
# A neighbourhood ("... Mah.", "Mahallesi") and a door number within 80 characters of it.
_ADDRESS = re.compile(
    r"(?<!\w)\w{2,40}\s+mah(?:\.|alles?i\b)[^\n]{0,80}?\bno\s*[:.]?\s*[0-9]{1,5}(?:\s*/\s*[0-9]{1,5})?",
    re.IGNORECASE,
)
_IBAN_LENGTHS = {"TR": 26}
MIN_DIGITS, MAX_DIGITS = 10, 19  # a bare mobile number .. the longest card number
_FORMAT_CHARS = re.compile(r"[#A-Za-z0-9./\-]{1,32}")  # the table's check, too
MAX_FORMAT_CHARS = 32


@dataclass(frozen=True)
class Found:
    kind: str
    start: int
    end: int


@dataclass(frozen=True)
class Masked:
    text: str
    kinds: tuple[str, ...]  # sorted, each once

    @property
    def pii_found(self) -> bool:
        return bool(self.kinds)


# --- checksums -----------------------------------------------------------------------------------


def tckn_valid(digits: str) -> bool:
    """The two check digits of a Turkish identity number."""
    if len(digits) != 11 or not digits.isascii() or not digits.isdigit() or digits[0] == "0":
        return False
    d = [int(c) for c in digits]
    tenth = ((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10
    return d[9] == tenth and d[10] == sum(d[:10]) % 10


def iban_valid(candidate: str) -> bool:
    """ISO 13616 mod-97 check; Turkish IBANs must also have their fixed length."""
    compact = candidate.replace(" ", "").replace("-", "").upper()
    if not 15 <= len(compact) <= 34 or not compact.isascii() or not compact.isalnum():
        return False
    if not (compact[:2].isalpha() and compact[2:4].isdigit()):
        return False
    expected = _IBAN_LENGTHS.get(compact[:2])
    if expected is not None and len(compact) != expected:
        return False
    rearranged = compact[4:] + compact[:4]
    number = int("".join(str(int(ch, 36)) for ch in rearranged))
    return number % 97 == 1


def luhn_valid(digits: str) -> bool:
    if not 13 <= len(digits) <= 19 or not digits.isascii() or not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _phone(digits: str) -> bool:
    """Turkish numbers: +90 or 0, then a 2xx-5xx area or mobile code; a bare 5xx mobile."""
    if len(digits) == 12:
        return digits.startswith("90") and digits[2] in "2345"
    if len(digits) == 11:
        return digits[0] == "0" and digits[1] in "2345"
    return len(digits) == 10 and digits[0] == "5"


# --- student number formats (institution setting) -----------------------------------------------


def compile_student_format(spec: str) -> re.Pattern[str]:
    """An institution's student-number format as a template, never a raw regex: `#` is a digit,
    `A` a letter, anything else itself (letters, digits, `-`, `/`, `.`). At most 32 characters,
    at least four digit places, so the pattern is linear and cannot mask ordinary words."""
    if not spec or len(spec) > MAX_FORMAT_CHARS or not _FORMAT_CHARS.fullmatch(spec):
        raise ValueError("invalid student number format")
    if spec.count("#") < 4:
        raise ValueError("a student number format needs at least four digit places")
    parts = []
    for ch in spec:
        if ch == "#":
            parts.append("[0-9]")
        elif ch == "A":
            parts.append("[A-Za-z]")
        else:
            parts.append(re.escape(ch))
    return re.compile(r"(?<![A-Za-z0-9])" + "".join(parts) + r"(?![A-Za-z0-9])", re.IGNORECASE)


# --- detection -----------------------------------------------------------------------------------


def _view(text: str) -> str:
    """Same length as `text`: digits of any script as ASCII digits, one-character compatibility
    forms (full-width letters and signs) as their plain character."""
    out = []
    for ch in text:
        if ch.isascii():
            out.append(ch)
        elif ch.isdecimal():
            out.append(str(unicodedata.decimal(ch)))
        else:
            plain = unicodedata.normalize("NFKC", ch)
            out.append(plain if len(plain) == 1 and plain.isascii() else ch)
    return "".join(out)


def _number_spans(view: str) -> list[Found]:
    found: list[Found] = []
    for run in _DIGIT_RUN.finditer(view):
        digits: list[tuple[int, str]] = []  # (position, digit)
        cuts = {0}  # digit indexes a candidate may start at
        ends = set()  # digit indexes a candidate may end at (inclusive)
        previous = None
        for pos in range(run.start(), run.end()):
            ch = view[pos]
            if ch.isdigit():
                if previous is not None and pos - previous > 1:
                    cuts.add(len(digits))
                    ends.add(len(digits) - 1)
                digits.append((pos, ch))
                previous = pos
        ends.add(len(digits) - 1)
        string = "".join(d for _, d in digits)
        for i in sorted(cuts):
            # Only 10-19 digits can be personal data: per start at most ten candidates, so a long
            # run of grouped digits costs linear time.
            for j in range(i + MIN_DIGITS - 1, min(i + MAX_DIGITS, len(digits))):
                if j not in ends:
                    continue
                candidate = string[i : j + 1]
                kind = _number_kind(candidate)
                if kind is not None:
                    start, end = digits[i][0], digits[j][0] + 1
                    if start > 0 and view[start - 1] in "+(":
                        start -= 1  # the country plus or the area bracket goes with the number
                    if end < len(view) and view[end] == ")" and "(" in view[start:end]:
                        end += 1
                    found.append(Found(kind, start, end))
    return found


def _number_kind(digits: str) -> str | None:
    if tckn_valid(digits):
        return "tckn"
    if _phone(digits):
        return "phone"
    if luhn_valid(digits) and digits.strip("0"):
        return "card"
    return None


def _iban_spans(view: str) -> list[Found]:
    """A match may run on into the next word ("TR.. 26 Merhaba" reads as more characters): the
    longest prefix that ends where a group or the match ends and passes mod 97 is the IBAN."""
    found = []
    for m in _IBAN.finditer(view):
        text = m.group(0)
        ends = [len(text)] + [i for i in range(len(text) - 1, 14, -1) if text[i] in " -"]
        for end in ends:
            if iban_valid(text[:end]):
                found.append(Found("iban", m.start(), m.start() + end))
                break
    return found


def detect(text: str, *, student_format: re.Pattern[str] | None = None) -> list[Found]:
    """Every personal-data span of `text` (already normalized), overlaps resolved: the longest
    span wins, then the earlier one."""
    view = _view(text)
    found = _number_spans(view)
    found += [Found("email", m.start(), m.end()) for m in _EMAIL.finditer(view)]
    found += _iban_spans(view)
    if student_format is not None:
        found += [Found("student_number", m.start(), m.end()) for m in student_format.finditer(view)]
    if _PASSPORT_CONTEXT.search(view):
        found += [Found("passport", m.start(), m.end()) for m in _PASSPORT.finditer(view)]
    found += [Found("address", m.start(), m.end()) for m in _ADDRESS.finditer(view)]
    chosen: list[Found] = []
    for span in sorted(found, key=lambda f: (-(f.end - f.start), f.start)):
        if all(span.end <= c.start or span.start >= c.end for c in chosen):
            chosen.append(span)
    return sorted(chosen, key=lambda f: f.start)


def mask(text: str, *, student_format: re.Pattern[str] | None = None) -> Masked:
    """The normalized text with each personal-data span replaced by its placeholder."""
    normalized = normalize_text(text)
    spans = detect(normalized, student_format=student_format)
    out, last = [], 0
    for span in spans:
        out.append(normalized[last : span.start])
        out.append(PLACEHOLDERS[span.kind])
        last = span.end
    out.append(normalized[last:])
    return Masked("".join(out), tuple(sorted({s.kind for s in spans})))
