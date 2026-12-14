"""Personal-data masking of end-user text (SEC-030..032).

An end user's question is masked before it reaches the LLM, the embedding
provider, a log, the database or the cache: only the masked text is ever
stored (SEC-031). The unmasked text lives in memory for one request.

Detection runs on a view of the text with the same length, where every
Unicode decimal digit reads as its ASCII digit and every compatibility form
of one character (full-width letters, the full-width at sign) as its plain
form. A digit written in another script, or a full-width TR, therefore hides
nothing, and a found span maps straight back onto the original text.

Numbers may be written in groups: up to four separators ("0 (532) 123-45 67",
"(0532) / 123 4567") may stand between two digits; any Unicode dash reads as a
hyphen. A run of such digits is cut into candidates only at its separators, so two numbers written side by side are judged one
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

# A digit, then digits each after at most two separators: linear, no nesting.
# A comma or a colon joins only when no space follows it: "0532,123,45,67" is one number,
# "5, 7, 12, 14" is a list.
# What may stand between two digits of one number (see `_DIGIT_RUN`).
_RUN_SEPARATORS = " ._*+-/()\u00a0\u00b7\t\r\n,:"
_DIGIT_RUN = re.compile(r"[0-9](?:(?:[ ._*+\-/()\u00a0\u00b7\t\r\n]|[,:](?! )){0,4}[0-9])*")  # e.g. "(0532) / 123"
# "12 500 000": an amount grouped in thousands with spaces, never a student number.
_AMOUNT_SPACED = re.compile(r"[0-9]{1,3}(?:[ \u00a0][0-9]{3})+")
_CURRENCY_AFTER = re.compile(r"\s{0,2}(?:tl\b|try\b|lira|usd\b|eur\b|euro|dolar|\u20ba|\$|\u20ac)", re.IGNORECASE)
_CURRENCY_BEFORE = re.compile(r"(?:\u20ba|\$|\u20ac|(?<![A-Za-z])(?:tl|try|usd|eur))\s{0,2}$", re.IGNORECASE)
_AMOUNT = re.compile(r"[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]+)?")  # "52.500.000,00": money, never personal data
# Starts only where no local-part character precedes: one attempt per word, linear.
# The local part takes every RFC 5322 atext character and the typographic apostrophe a phone
# keyboard types ("o\u2019brien"); it starts only where no such character precedes: linear.
_LOCAL = r"[\w.!#$%&'*+/=?^`{|}~\-\u2019]"
_EMAIL = re.compile(rf"(?<!{_LOCAL}){_LOCAL}+@[\w\-]+(?:\.[\w\-]+)+")  # dots delimit: linear
# No word boundary before: "IBANTR33..." or a number glued in front hides nothing; the
# registry length and mod 97 keep the false starts out.
# The separators a number may be grouped with, except comma and colon (a list or a time).
_IBAN_SEPARATORS = r"[ .\-/_*()\u00a0\u00b7\t\r\n]"  # a line break too: pasted from an app
# ASCII punctuation the reading view turns into the `*` separator ("0532'123", "123;;456",
# "WEST'1234"). `*` is e-mail atext, so an e-mail holding one still reads as one.
_ASCII_VIEW = str.maketrans({ch: "*" for ch in "'\";|\\#=!?&^~<>[]{}`"})  # "+" stays: "+90"
_NON_ASCII = re.compile(r"[^\x00-\x7f]+")
_IBAN_START = re.compile(r"[A-Za-z]\*{0,4}[A-Za-z]" + _IBAN_SEPARATORS + r"{0,4}[0-9]{2}")  # "TR-33", "TR 33"
# Groups split by up to two of space, dot or hyphen ("TR33.0006...", "TR33  0006 ...").
_IBAN = re.compile(r"[A-Za-z]\*{0,4}[A-Za-z]" + _IBAN_SEPARATORS + r"{0,4}[0-9]{2}(?:" + _IBAN_SEPARATORS + r"{0,4}[A-Za-z0-9]){11,30}")
_PASSPORT_CONTEXT = re.compile(r"pasaport|passport", re.IGNORECASE)
_PASSPORT = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][ \-]?[0-9]{8}(?![0-9])")  # a suffix may follow ("...78dir")
# A neighbourhood of up to three words ("Yeni Bosna Mah.", an inflected "Mahallesinde") and a door
# number within 80 characters of it.
_ADDRESS = re.compile(
    r"(?<!\w)(?:\w{2,40}\.?\s+){1,5}?(?:mah(?:alle\w*|ale\w*|\.|\b)|mh\.)[^\n]{0,80}?\bno[ \t]{0,3}[:.]?[ \t]{0,3}[0-9]{1,5}(?:[ \t]{0,3}/[ \t]{0,3}[0-9]{1,5})?",  # bounded: linear
    re.IGNORECASE,
)
# ISO 13616 registry (SWIFT IBAN registry, 2025 release): an IBAN has its country's fixed length (a random code passes mod 97
# once in 97 tries, at one length only).
_IBAN_LENGTHS = {
    # Countries using IBANs outside the SWIFT registry (partial IBAN users), so an upload or a
    # question holding one is still flagged and masked.
    "IR": 26, "DZ": 26, "MA": 28, "AO": 25, "BF": 28, "BJ": 28, "CI": 28, "CM": 27, "CV": 25, "GA": 27, "GQ": 27, "KM": 27, "MG": 27, "ML": 28, "MZ": 25, "NE": 28, "SN": 28, "TD": 27, "TG": 28, "CF": 27, "CG": 27, "GW": 25,
    "RU": 33, "LY": 25, "SD": 18, "OM": 23, "MN": 20, "NI": 28, "YE": 30, "SO": 23, "FK": 18, "DJ": 27, "BI": 27, "HN": 28,
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22, "BR": 29,
    "BY": 28, "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DK": 18, "DO": 28, "EE": 20, "EG": 29,
    "ES": 24, "FI": 18, "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23, "GL": 18, "GR": 27, "GT": 28,
    "HR": 21, "HU": 28, "IE": 22, "IL": 23, "IQ": 23, "IS": 26, "IT": 27, "JO": 30, "KW": 30, "KZ": 20,
    "LB": 28, "LC": 32, "LI": 21, "LT": 20, "LU": 20, "LV": 21, "MC": 27, "MD": 24, "ME": 22, "MK": 19,
    "MR": 27, "MT": 31, "MU": 30, "NL": 18, "NO": 15, "PK": 24, "PL": 28, "PS": 29, "PT": 25, "QA": 29,
    "RO": 24, "RS": 22, "SA": 24, "SC": 31, "SE": 24, "SI": 19, "SK": 24, "SM": 27, "ST": 25, "SV": 28,
    "TL": 23, "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20,
}
# Turkish geographic area codes (BTK numbering plan).
_AREA_CODES = frozenset(
    """212 216 222 224 226 228 232 236 242 246 248 252 256 258 262 264
    266 272 274 276 282 284 286 288 312 318 322 324 326 328 332 338
    342 344 346 348 352 354 356 358 362 364 366 368 370 372 374 376
    378 380 382 384 386 388 392 412 414 416 422 424 426 428 432 434
    436 438 442 446 452 454 456 458 462 464 466 472 474 476 478 482
    484 486 488""".split()
)
MIN_DIGITS, MAX_DIGITS = 10, 19  # a bare mobile number .. the longest card number
_FORMAT_CHARS = re.compile(r"[#A-Za-z0-9./\-]{1,32}")  # the table's check, too
MAX_FORMAT_CHARS = 32
MIN_FORMAT_DIGITS = 6  # fewer would mask years and amounts ("2024", "1500")
# One space between two places: no template character is a space, so a gap and a literal never
# match the same character and the pattern stays linear. Hyphens and dots are no gap: a date
# or an academic year ("2024-2025") is no student number.
_STUDENT_GAP = r"[ \u00a0]?"
_YEARS = re.compile(r"(?:19|20)[0-9]{2}")
_DATE = re.compile(r"(?<![0-9])[0-9]{1,2}[./][0-9]{1,2}[./][0-9]{2,4}(?![0-9])")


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
    compact = re.sub(_IBAN_SEPARATORS, "", candidate).upper()
    if not compact.isascii() or not compact.isalnum() or not compact[2:4].isdigit():
        return False
    if len(compact) != _IBAN_LENGTHS.get(compact[:2]):
        return False
    bban = compact[4:]
    # Account numbers are digits (Turkey: all of them); words read on from a question are not.
    if compact[:2] == "TR" and not bban.isdigit():
        return False
    if sum(ch.isdigit() for ch in bban) * 2 < len(bban):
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


def _phone_grouped(written: str) -> bool:
    """A list of small numbers ("5 7 12 14 18 21") joins into ten digits starting with 5: a
    phone must also be grouped like one. The country code and trunk zero (the digits before the
    last ten) may stand alone or lead the first group."""
    lengths = [len(g) for g in re.findall(r"[0-9]+", written)]
    prefix = sum(lengths) - 10
    while prefix > 0 and lengths:
        if lengths[0] <= prefix:
            prefix -= lengths.pop(0)
        else:
            lengths[0] -= prefix
            prefix = 0
    # The ten core digits in at most four groups, at most one of them a single digit
    # ("532 123 45 67", "0532 123 4 567"): a list of small numbers has more groups or singles.
    return 1 <= len(lengths) <= 4 and sum(n == 1 for n in lengths) <= 1


def _landline(digits: str, written: str) -> bool:
    """A landline written without its trunk zero has nothing but its area code to tell it from a
    joined date or a student number: a real area code, and written in one piece or grouped as
    a phone book does ("212 555 12 34", "(212) 555 1234")."""
    if digits[:3] not in _AREA_CODES:
        return False
    lengths = tuple(len(g) for g in re.findall(r"[0-9]+", written))
    return lengths in {(10,), (3, 7), (3, 3, 4), (3, 3, 2, 2)}


def _phone(digits: str) -> bool:
    """Turkish numbers: +90, 0090 or 0, then a 2xx-5xx area or mobile code, or that code bare."""
    if len(digits) == 14:
        return digits.startswith("0090") and digits[4] in "2345"
    if len(digits) == 13:  # "+90 0532 ...": the trunk zero kept after the country code
        return digits.startswith("900") and digits[3] in "2345"
    if len(digits) == 12:
        return digits.startswith("90") and digits[2] in "2345"
    if len(digits) == 11:
        return digits[0] == "0" and digits[1] in "2345"
    # Without the trunk zero: a mobile (5xx) or a landline area code (2xx-4xx).
    return len(digits) == 10 and digits[0] in "2345"


# --- student number formats (institution setting) -----------------------------------------------


def compile_student_format(spec: str) -> re.Pattern[str]:
    """An institution's student-number format as a template, never a raw regex: `#` is a digit,
    `A` a letter, anything else itself (letters, digits, `-`, `/`, `.`). At most 32 characters,
    at least six digit places, so the pattern is linear and cannot mask years or amounts."""
    if not spec or len(spec) > MAX_FORMAT_CHARS or not _FORMAT_CHARS.fullmatch(spec):
        raise ValueError("invalid student number format")
    if spec.count("#") < MIN_FORMAT_DIGITS:
        raise ValueError("a student number format needs at least six digit places")
    parts = []
    for i, ch in enumerate(spec):
        if ch == "#":
            parts.append("[0-9]")
        elif ch == "A":
            parts.append("[A-Za-z]")
        elif ch.isalpha():
            parts.append(f"(?i:{ch})")  # only literal letters ignore case (no dotless-i or Kelvin-sign surprises)
        else:
            parts.append(re.escape(ch))
        # Between two places of the template a user may group ("20211 23456").
        if i + 1 < len(spec) and ch in "#A" and spec[i + 1] in "#A":
            parts.append(_STUDENT_GAP)
    # A number may be glued to a Turkish suffix ("2021123456dir"): a digit place at an end only
    # needs no digit beside it; a letter place needs no letter or digit.
    before = r"(?<![0-9])" if spec[0] == "#" or spec[0].isdigit() else r"(?<![A-Za-z0-9])"
    after = r"(?![0-9])" if spec[-1] == "#" or spec[-1].isdigit() else r"(?![A-Za-z0-9])"
    return re.compile(before + "".join(parts) + after)


# --- detection -----------------------------------------------------------------------------------


def _view(text: str, letter_mark: str = "a") -> str:
    """Same length as `text`, read so that no character between two digits can cut a number:
    digits of any script as ASCII digits; one-character compatibility forms (full-width letters
    and signs) as their plain character; an accented letter whose base is ASCII as that base
    ("T\u0154" reads "TR"); any other blank as a space; ASCII punctuation outside e-mail and
    address syntax, and any other punctuation or symbol but currency, as `*` (a separator); a
    combining mark on a digit or a separator as a space, one on a letter as `letter_mark` ("a":
    "q\u0301" has no composed form and stays one word for an e-mail; the IBAN view passes "*").
    ASCII text is read by one translate call: an upload of mostly ASCII stays fast."""
    out = text.translate(_ASCII_VIEW)
    if out.isascii():
        return out
    return _NON_ASCII.sub(lambda m: _view_run(m.group(0), out[m.start() - 1 : m.start()].isalpha(), letter_mark), out)


def spans(text: str, *, student_format: re.Pattern[str] | None = None) -> list[Found]:
    """Every personal-data span of `text`, each of its own kind, before `detect` merges
    overlapping ones: the output guard learns each value a source holds (a phone inside an
    address region too)."""
    view = _view(text)
    found = _number_spans(view)
    found += [Found("email", m.start(), m.end()) for m in _EMAIL.finditer(view)]
    # The IBAN view reads a mark on a letter as a separator ("T\u0334R33"): a country stays two letters.
    found += _iban_spans(view if text.isascii() else _view(text, letter_mark="*"))
    if student_format is not None:
        found += [
            Found("student_number", m.start(), m.end())
            for m in student_format.finditer(view)
            if not _only_years(m.group(0)) and not _money(view, m)
        ]
    if _PASSPORT_CONTEXT.search(view):
        found += [Found("passport", m.start(), m.end()) for m in _PASSPORT.finditer(view)]
    found += [Found("address", m.start(), m.end()) for m in _ADDRESS.finditer(view)]
    return found


def open_number(text: str) -> int | None:
    """Where the digit run that ends `text` starts, read as `detect` reads numbers; None when
    `text` does not end in one. Separators after its last digit ("0532 123 ", "123-") still
    leave it open: a number cut off there may go on."""
    view = _view(text)
    end = len(view.rstrip(_RUN_SEPARATORS))
    for run in _DIGIT_RUN.finditer(view, 0, end):
        if run.end() == end:
            return run.start()
    return None


def number_view(text: str) -> str:
    """The view `detect` reads numbers on (see `_view`): for callers that must judge, as
    `detect` would, whether text can still join a number (the output guard)."""
    return _view(text)


def _view_run(run: str, on_letter: bool, letter_mark: str) -> str:
    out: list[str] = []
    for ch in run:
        category = unicodedata.category(ch)
        if category in ("Mn", "Me", "Mc"):
            out.append(letter_mark if on_letter else " ")
            continue
        on_letter = ch.isalpha()
        if ch.isdecimal():
            out.append(str(unicodedata.decimal(ch)))
        elif category == "Pd" or ch == "\u2212":
            out.append("-")  # en and em dashes, the minus sign: a phone app's hyphen
        else:
            plain = unicodedata.normalize("NFKC", ch)
            base = unicodedata.normalize("NFD", ch)[0]
            if len(plain) == 1 and plain.isascii():
                out.append(plain)
            elif on_letter and base.isascii() and base.isalpha():
                out.append(base)
            elif category[0] == "Z" or ch.isspace():
                out.append(" ")  # any blank (ogham space, ideographic space): a space
            elif category[0] in "PS" and category != "Sc":
                out.append("*")  # other punctuation or symbols (bullets, braille blank), not currency
            else:
                out.append(ch)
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
                kind = _number_kind(candidate, view[digits[i][0] : digits[j][0] + 1])
                if kind is not None:
                    start, end = digits[i][0], digits[j][0] + 1
                    if start > 0 and view[start - 1] in "+(":
                        start -= 1  # the country plus or the area bracket goes with the number
                    if end < len(view) and view[end] == ")" and "(" in view[start:end]:
                        end += 1
                    found.append(Found(kind, start, end))
    return found


def _number_kind(digits: str, written: str) -> str | None:
    if tckn_valid(digits):  # a checksum first: "12.345.678.901" may be a TCKN written with dots
        return "tckn"
    if _AMOUNT.fullmatch(written):
        return None
    if _phone(digits) and _phone_grouped(written) and (len(digits) != 10 or digits[0] == "5" or _landline(digits, written)):
        return "phone"
    if luhn_valid(digits) and digits.strip("0") and _card_shaped(digits, written):  # zeros pass Luhn
        return "card"
    return None


def _issued(digits: str) -> bool:
    """A card number starts with an issuer prefix (IIN): Visa 4; Mastercard 51-55 and 2221-2720;
    Amex 34/37; Diners 30/36/38; JCB 35; Discover, UnionPay and Maestro 6, 50, 56-58; Troy
    9792. Years and amounts ("2021 2022 2023 2024") rarely do."""
    # UATP (1) is left out on purpose: years 19xx would read as airline cards.
    if digits[0] in "46":  # Visa 4; Discover, UnionPay, RuPay, Maestro 6
        return True
    two, four = int(digits[:2]), int(digits[:4])
    # RuPay 81/82 too.
    return two in (30, 34, 35, 36, 37, 38, 50, 51, 52, 53, 54, 55, 56, 57, 58, 81, 82) or 2200 <= four <= 2204 or 2221 <= four <= 2720 or four == 9792


def _card_shaped(digits: str, written: str) -> bool:
    """SEC-030 asks for 13-19 digits and Luhn. Written in one piece that is all: such a number is
    never a year, a date or an amount. Grouped, Luhn passes one joined list in ten, so a grouped
    card also needs an issuer prefix and must not contain a written date ("25.01.2025")."""
    if written.isdigit():
        return True
    return _issued(digits) and not _DATE.search(written)


def _money(view: str, m: re.Match[str]) -> bool:
    """"12 500 000 TL": thousands groups with a currency beside them. Without one, "210 123 456"
    is the student's number."""
    if not _AMOUNT_SPACED.fullmatch(m.group(0)):
        return False
    return bool(_CURRENCY_AFTER.match(view, m.end()) or _CURRENCY_BEFORE.search(view[max(0, m.start() - 8) : m.start()]))


def _only_years(written: str) -> bool:
    """"2024 2025" fits an eight-digit format but reads as an academic year: two consecutive
    years. Any other pair ("2020 2015") may be the student's number and is masked."""
    groups = re.findall(r"[0-9]+", written)
    if len(groups) != 2 or re.search(r"[A-Za-z]", written) or not all(_YEARS.fullmatch(g) for g in groups):
        return False
    return int(groups[1]) == int(groups[0]) + 1


def iban_spans(text: str) -> list[tuple[int, int]]:
    """Where `text` holds a valid IBAN, read as masking reads it (the upload warning shares it)."""
    return [(f.start, f.end) for f in _iban_spans(_view(text, letter_mark="*"))]


def _iban_spans(view: str) -> list[Found]:
    """A match may run on into the next word ("TR.. 26 Merhaba", "...26dir"): the IBAN is the
    prefix holding exactly the registry length of its country, if it passes mod 97."""
    found: list[Found] = []
    # Every possible start, even inside an accepted span: a false start ("DE12 TR33 ...") that
    # passes by chance must not hide the real IBAN's start; overlaps merge in detect(). Each try
    # reads at most ~70 characters: linear.
    for start in _IBAN_START.finditer(view):
        m = _IBAN.match(view, start.start())
        if m is None:
            continue
        text = m.group(0)
        length = _IBAN_LENGTHS.get(re.sub(r"[^A-Za-z]", "", text)[:2].upper())
        if length is None:
            continue
        # One cut per start: where the alphanumeric count reaches the country's length.
        count = 0
        for end, ch in enumerate(text, 1):
            if ch.isalnum():
                count += 1
                if count == length:
                    if iban_valid(text[:end]):
                        found.append(Found("iban", m.start(), m.start() + end))
                    break
    return found


def detect(text: str, *, student_format: re.Pattern[str] | None = None) -> list[Found]:
    """Every personal-data region of `text` (already normalized). Overlapping spans are merged
    into one region, never dropped: a spurious candidate overlapping a real number cannot leave
    part of it unmasked. A region takes the kind of its longest span."""
    found = spans(text, student_format=student_format)
    regions: list[Found] = []
    longest = Found("", 0, 0)
    for span in sorted(found, key=lambda f: (f.start, -f.end)):  # one sort, one pass
        if regions and span.start < regions[-1].end:
            if span.end - span.start > longest.end - longest.start:
                longest = span
            regions[-1] = Found(longest.kind, regions[-1].start, max(regions[-1].end, span.end))
        else:
            longest = span
            regions.append(span)
    return regions


def mask(text: str, *, student_format: re.Pattern[str] | None = None) -> Masked:
    """The normalized text with each personal-data span replaced by its placeholder, repeated
    until nothing more is found: a placeholder is shorter than what it hides, so an address
    whose gap held an e-mail fits its 80 characters on the next pass. The result is a fixed
    point, so masking is idempotent."""
    current = normalize_text(text)
    kinds: set[str] = set()
    # Placeholders hold no digit, '@' or "Mah"/"No": a later pass only finds spans that take in
    # characters of the input, so each pass removes some and the loop ends; real text settles in two.
    while True:
        spans = detect(current, student_format=student_format)
        if not spans:
            break
        out, last = [], 0
        for span in spans:
            out.append(current[last : span.start])
            out.append(PLACEHOLDERS[span.kind])
            last = span.end
        out.append(current[last:])
        current = "".join(out)
        kinds.update(s.kind for s in spans)
    return Masked(current, tuple(sorted(kinds)))
