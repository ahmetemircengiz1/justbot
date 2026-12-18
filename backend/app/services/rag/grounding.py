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

The output guard (canary, n-gram leak, personal data; Spec 04 section 5,
`services/guard/output_guard.py`) reads each sentence before it is released: a
leak withdraws the answer (`output_guard`, `leak` names its kind), and personal
data no source holds is masked in what is shown.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, fields
from itertools import accumulate
from datetime import datetime
from decimal import Context, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from app.i18n.messages import Lang
from app.services.guard.output_guard import LeakGuard, PiiFilter
from app.services.guard.sanitizer import LinkAllowlist, strip_markup
from app.services.privacy import pii
from app.services.rag.answerability import Refusal, refusal, safe_url
from app.services.rag.retrieval import Candidate
from app.services.rag.prompt import (
    MODEL_NO_ANSWER,
    AnswerPrompt,
    PromptSource,
    MAX_ATTRIBUTE_CHARS,
    _date as source_day,  # the day the prompt shows for a source
    _visible,
    has_no_answer_marker,
    is_no_answer,
    unescape_model_text,
)
from app.services.text.normalize import fold, lower_tr

GROUNDING_FAILED = "grounding_failed"
# The provider's safety filter stopped the answer, or the output guard found a leak (`leak`).
OUTPUT_BLOCKED = "output_guard"
SNIPPET_CHARS = 300
MAX_SENTENCE_CHARS = 1200  # a "sentence" longer than this is released at a space, so the buffer stays small
MAX_ABBREVIATION_CHARS = 16  # how far back a word before a dot is read
_INITIALISM_RE = re.compile(r"(?:[A-Za-z]{1,2}\.)+[A-Za-z]{1,3}")

_ENDERS = ".!?…"
_CLOSERS = "\"'”’)»*_"
# A citation bracket: one or more source ids, maybe with a note ("[S1, duyuru 10.08.2026]").
# A citation bracket: one or more source ids or id ranges ("[S1-S3]"), maybe with a note.
_ID_ITEM = r"S\d{1,3}(?:\s*[-\u2013]\s*S\d{1,3})?"
# "[S1]", "[S1, S3]", "[S1 S2]", "[S1-S3]", and a note after a comma or a space: "[S1, madde 4]", "[S1 s. 3]".
# Separators are unambiguous (a comma or semicolon, or spaces alone): a run of ids cannot be split
# in many ways, so matching stays linear on model output ("[S1 S1 S1 ... [x").
# After the first id, only a capital "S" starts another: "[S1, s12]" is S1 and page 12.
_NEXT_ID_ITEM = r"(?-i:S)\d{1,2}(?!\d)(?:\s*[-\u2013]\s*(?-i:S)\d{1,2}(?!\d))?"  # "S205" is a room
_CITATION_RE = re.compile(
    rf"\[\s*({_ID_ITEM}(?:(?:\s*[,;]\s*|\s+){_NEXT_ID_ITEM})*)(?:(?:\s*,|\s+)[^\[\]\n]{{0,80}})?\s*\](?!\()", re.IGNORECASE
)
# A page in a citation note ("[S1, s. 3]", "[S1 p. 3-4]") points into the document; the citation
# shows the chunk's own pages, so it is no fact to ground.
_PAGE_NOTE_RE = re.compile(r"(?i)\b(?:s|sf|sayfa|p|pp|page|pages)\.?\s*\d+(?:\s*[-\u2013]\s*\d+)?")
# Inside a note, a page ("s12", "s. 12", "S. 12", "sayfa 12") is no source id: a lowercase "s"
# with digits, or any "s" with a dot. "S12" stays an id.
_NOTE_PAGE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:(?i:sf|sayfa|pp|p|pages|page)\.?\s*|(?i:s)\.\s*|s(?=\d))\d+(?:\s*[-\u2013]\s*\d+)?"
)
_BARE_ID_RE = re.compile(r"(?i)(?<![A-Za-z0-9])S(\d{1,3})(?!\d)")  # bounded: int() of a huge run raises
_BARE_CITATION_RES = (
    # Up to two digits: a prompt holds a few sources; "S205'e gore" is a room or a course.
    re.compile(r"(?i)\(\s*S\d{1,2}(?:\s*[,;]\s*S\d{1,2})*\s*\)"),
    re.compile(r"(?i)(?<![A-Za-z0-9])S\d{1,2}(?!\d)['\u2019]?\w*\s+(?:g\u00f6re|gore)\b"),
    re.compile(r"(?i)according\s+to\s+S\d{1,2}(?!\d)"),
)
_ID_BRACKET_RE = re.compile(
    r"(?i)\[\s*(?:(?:bkz|bak\u0131n\u0131z|kaynak|kaynaklar|see|source|sources|ref|cf)\.?\s*:?\s*)?S\d"
)
# The leading id of such a bracket with up to three digits ("[bkz. S100]"), and a three-digit id
# standing as a list item ("[S1, S100]", "[S1; S100-S101]"): source ids, never rooms. A room
# carries words ("[S1, S205 nolu derslik]").
_LEAD_ID_RE = re.compile(
    r"(?i)\[\s*(?:(?:bkz|bak\u0131n\u0131z|kaynak|kaynaklar|see|source|sources|ref|cf)\.?\s*:?\s*)?S(\d{1,3})(?!\d)"
)
_ITEM_ID_RE = re.compile(r"[,;\-\u2013]\s*(?-i:S)(\d{3})(?!\d)(?=\s*[\],;\-\u2013])")  # "[S1, salon S205]" is a room
_LONG_ID_RE = re.compile(r"\[[^\[\]\n]{0,120}?(?<![A-Za-z0-9])S\d{4,}")  # "s1200" in a note is a page
# A cut reply keeps its last piece only if it closes with a citation ("... [S1]." ) or a line
# break: "Harc ucreti 1." may be "1.500" cut at the dot.
_ENDED_RE = re.compile(r"(?:\][.!?\u2026:;]?|\n)[\s*_`\"']*\Z")
_BRACKET_RE = re.compile(r"\[[^\[\]\n]{0,120}\](?!\()")  # a Markdown link's text ("[S205](...)") is no citation
_ID_RE = re.compile(r"S(\d{1,3})(?:\s*[-\u2013]\s*S(\d{1,3}))?", re.IGNORECASE)
# An id named in a note or a plain bracket: up to two digits ("[S1 ve S3]", "[bkz. S2]"); "S205" there
# is a room or a course code, a fact.
_SID_RE = re.compile(r"(?<![A-Za-z0-9])S\d{1,2}(?![0-9])", re.IGNORECASE)
MAX_ID_RANGE = 20
_ABBREVIATIONS = frozenset(
    "prof dr doc doç ogr öğr gor gör yrd ars arş vb vs md bkz orn örn no nr tel mah cad sok sk st "
    "ltd sti şti as aş tc t.c a.ş yy sy s bl blm böl bol mr mrs ms e.g i.e etc vol fig approx sn "
    "jan feb mar apr jun jul aug sep sept oct nov dec".split()
)
# Also ordinary English words: an abbreviation only when capitalized ("No. 5", "St. Mary") or
# followed by a digit ("s. 3"); "The answer is no. Fees ..." ends a sentence.
_WORD_ABBREVIATIONS = frozenset("no as st ms s tel bol sk".split())  # "yer bol." ends a sentence
# A list's end ("belgeler vb."): an abbreviation unless a capitalized word follows ("vb. Harc ...").
_LIST_END_ABBREVIATIONS = frozenset("vb vs etc".split())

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
# English month names count only capitalized: "18 may apply" is no date. Turkish names do not need it.
_ENGLISH_MONTHS = frozenset(
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep sept oct nov dec".split()
)
_WORD_RE = re.compile(r"\w+")
_ENGLISH_WORDS = frozenset("the of and is are to for with in on be will by from per at or this that".split())
_TURKISH_WORDS = frozenset(
    "ve bir bu i\u00e7in ile olan olarak da de veya her g\u00f6re kadar ise ya \u015fu gibi \u00e7ok daha".split()
)
_FOLDED_TURKISH_WORDS = frozenset(
    "ve bir bu icin ile olan olarak veya her gore kadar ise gibi cok daha ucret ucreti tarih tarihinde "
    "son gun kayit basvuru ogrenci olarak belirlenmistir yapilir edilir".split()
)
_TURKISH_LETTERS_RE = re.compile("[\u00e7\u011f\u0131\u00f6\u015f\u00fc\u00c7\u011e\u0130\u00d6\u015e\u00dc]")
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_NUM_DATE_RE = re.compile(r"(?<![\d.,/])(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2})(?![\d])")
# The year only right after the month ("15 Agustos 2026'da"): "15 Agustos'ta 2100 TL" is an amount.
# A Turkish case suffix may follow the month, with or without an apostrophe ("15 Agustosta",
# "1 Ekim'den"); folded, so dotless and dotted vowels are one. English days may carry an
# ordinal ("5th of May", "May 5th").
_LABEL_BEFORE_RE = re.compile(r"(?<![a-z])(?:madde|md|article|art|no|nr|sayi|bolum|kat|sinif|fikra)\.?\s*\Z")
_CURRENCY_BEFORE_RE = re.compile(r"[$\u20ba\u20ac\u00a3]\s?\Z")
_SENTENCE_START_RE = re.compile(r"(?:\A|[.!?:]\s+|\n)[\s*_#>-]*\Z")
_MONTH_SUFFIX = r"(?:['\u2019]?(?:n?d[ae]n?|t[ae]n?|n[ae]|y?[ae]|n?[iu]n|y?[iu]))?(?![a-z])"
_ORDINAL = r"(?:st|nd|rd|th)?"
_DAY_MONTH_RE = re.compile(
    rf"(?<!\d)(\d{{1,2}}){_ORDINAL}\s+(?:of\s+)?({_MONTH_ALT}){_MONTH_SUFFIX}(?:,?\s+(\d{{4}})(?!\d))?"
)
_DAY_RANGE_RE = re.compile(
    rf"(?<!\d)(\d{{1,2}})(?:\s*[-\u2013]\s*|\s+(?:ile|ve|and|to)\s+)(\d{{1,2}})\s+({_MONTH_ALT}){_MONTH_SUFFIX}(?:,?\s+(\d{{4}})(?!\d))?"
)
_SAAT_RE = re.compile(r"(?<![a-z])saat\s+([01]?\d|2[0-3])(?![\d,:]|\.\d)")  # "saat 14." ends a sentence
# "saat 9'dan 17'ye", "saat 9-17", "saat 9 ile 17 arasi": both are times on the hour.
_SAAT_RANGE_RE = re.compile(
    r"(?<![a-z])saat\s+([01]?\d|2[0-3])(?:['\u2019][dt][ae]n\s+|\s*[-\u2013]\s*|\s+(?:ile|ve)\s+)([01]?\d|2[0-3])(?![\d,:]|\.\d)"
)
_MONTH_GENITIVE_RE = re.compile(rf"(?<![a-z])({_MONTH_ALT})['\u2019]?(?:n?[iu]n)\s+(\d{{1,2}})['\u2019]")
# "October 1-5, 2026", "Oct. 1-5": a month-first range.
_MONTH_RANGE_RE = re.compile(
    rf"(?<![a-z])({_MONTH_ALT})\.?\s+(\d{{1,2}})\s*[-\u2013]\s*(\d{{1,2}})(?!\d|[.,:]\d)(?:,?\s+(\d{{4}})(?!\d))?"
)
_MONTH_DAY_RE = re.compile(rf"(?<![a-z])({_MONTH_ALT})\.?\s+(\d{{1,2}}){_ORDINAL}(?![\da-z])(?:,?\s+(\d{{4}})(?!\d))?")
# "2 p.m.", "10:30 am": English answers may convert the source's 24-hour times.
_AMPM_RE = re.compile(r"(?<![\d.,:])(1[0-2]|0?[1-9])(?:[:.]([0-5]\d))?\s*([ap])\.?\s?m\b\.?")
# A 4-digit number right after a date is its year unless a unit follows: "2100 TL" is an amount.
# Turkish units take case suffixes: "2000 kisiye", "30 kredilik", "5 adette".
_CURRENCY_AFTER_RE = re.compile(r"\s*(?:(?:tl|try|lira|usd|euros?|eur|gbp|dolar|dollars?)\b|[$\u20ba\u20ac])")
_UNIT_RE = re.compile(r"\s*(?:(?:tl|try|lira|usd|euros?|eur|gbp|akts|dolar|dollars?)\b|(?:kisi|ogrenci|adet|kredi|sayfa)[a-z]*|[$\u20ba\u20ac])")
# Where a source states a year outright: "2026-2027", "2026 yili", "2026 Guz", "academic year 2026".
_YEAR = r"(?<!\d)(19\d{2}|2[01]\d{2})(?!\d)"
_YEAR_RANGE_RE = re.compile(rf"{_YEAR}\s*[-\u2013/]\s*{_YEAR}")
# Numbers are compared exactly: the default 28 digits would round two long reference numbers
# to the same value.
_EXACT = Context(prec=400)
_TAIL_CHARS = 2000  # a link or a marker spans far less; a list's intro line too
# On `pii.number_view` (digits of any script as ASCII, any dash or other punctuation as "-" or
# "*"): a digit, maybe followed by what may join it to more digits ("0532 (", "123\u2013").
_DIGIT_END_RE = re.compile(r"[0-9][\s.,:/()+*\-]*$")
_PENDING_CHARS = 4 * MAX_SENTENCE_CHARS
# The text read around a piece for personal data: an address region is at most five words of
# 40 characters, the neighbourhood word, 80 characters and a door number (about 400).
_PII_CONTEXT_CHARS = 512
# An address begun on the piece's last line, with no door number after it yet.
_OPEN_ADDRESS_RE = re.compile(r"(?i)(?<!\w)(?:mah(?:alle\w*|ale\w*)?|mh)(?!\w)\.?(?P<rest>[^\n]{0,80})$")
_DOOR_RE = re.compile(r"(?i)\bno[ \t]{0,3}[:.]?[ \t]{0,3}[0-9]")
_CITATION_BRACKET_RE = re.compile(r"\[\s*S[0-9]{1,3}(?:\s*[,;-]\s*S[0-9]{1,3})*\s*\]")


def _may_go_on(text: str) -> bool:
    """The piece may end inside personal data that goes on in the next piece."""
    # A citation ends a digit run, as its letter does for `pii.detect`: "No 5 [S1]." ends a
    # sentence, not a number.
    if _DIGIT_END_RE.search(pii.number_view(_CITATION_BRACKET_RE.sub("S", text))):
        return True
    address = _OPEN_ADDRESS_RE.search(text)
    return address is not None and _DOOR_RE.search(address["rest"]) is None


@dataclass(frozen=True)
class _Piece:
    """A checked piece of the answer: its text, the unmasked text before it, its citations."""

    text: str
    before: str
    cited: tuple[str, ...]


def _from_word(tail: str) -> str:
    """A full window starts at its first whitespace: never mid-link ("ttps://..." is no scheme)."""
    if len(tail) < _TAIL_CHARS:
        return tail
    cut = re.search(r"\s", tail)
    return tail[cut.end() :] if cut else ""
_DIGIT_MARKUP_RE = re.compile(r"(?<=[\d.,])[*_`\\]+(?=[\d.,])")
_SHORT_YEAR_RANGE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*[-\u2013/]\s*(\d{2})(?!\d|[-/.]\d)")  # "2026-27", never "2011-12-05"
_YEAR_WORD_RE = re.compile(
    rf"{_YEAR}(?=\s*(?:yil|year|akademik|egitim|ogretim|guz|bahar|yaz|donem|fall|spring|summer|academic))"
    rf"|(?:yil|year)\w*\s+{_YEAR}"
)
MAX_CITATION_WAIT = 100  # characters to wait for a "]" after an end mark before giving up on a citation
_TIME_RE = re.compile(r"(?<![\d.,])([01]?\d|2[0-3])[:.]([0-5]\d)(?![\d])")
_NUMBER_RE = re.compile(r"(?<![\d])\d+(?:[.,]\d+)*")
# Digit groups of a phone or reference number, regrouped freely by writers: "(0312) 210 50 00".
# A month named alone, with a Turkish case suffix ("Eylul'de", "Ekimden") or before "ay".
_MONTH_ONLY_RE = re.compile(rf"(?<![a-z])({_MONTH_ALT}){_MONTH_SUFFIX}")
# Numbers written as words: Turkish in a Turkish answer, English in an English one, both in sources.
# "bir" and "one" alone are articles as often as numbers and are left out.
_TR_NUMBER_WORDS = {
    "bir": 1, "iki": 2, "\u00fc\u00e7": 3, "d\u00f6rt": 4, "be\u015f": 5, "alt\u0131": 6, "yedi": 7, "sekiz": 8,
    "dokuz": 9, "on": 10, "yirmi": 20, "otuz": 30, "k\u0131rk": 40, "elli": 50, "altm\u0131\u015f": 60,
    "yetmi\u015f": 70, "seksen": 80, "doksan": 90, "y\u00fcz": 100, "bin": 1000,
    # Scraped text without Turkish letters ("uc hafta", "dort yil").
    "uc": 3, "dort": 4, "bes": 5, "alti": 6, "kirk": 40, "altmis": 60, "yetmis": 70, "yuz": 100,
}
_EN_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
}
# Magnitudes: "2 milyon", "iki milyar", "1,5 million". Never left out: "2 milyar" for a source's
# "2 milyon" must fail, so the word scales the number before it.
_SCALES = {"milyon": 10**6, "milyar": 10**9, "trilyon": 10**12, "million": 10**6, "billion": 10**9, "trillion": 10**12}
_TR_NUMBER_WORDS.update({"milyon": 10**6, "milyar": 10**9, "trilyon": 10**12})
_EN_NUMBER_WORDS.update({"million": 10**6, "billion": 10**9, "trillion": 10**12})
# A digit number with a scale word: "2 bin" is 2000, "2,5 milyon" 2500000; never 2 and 1000.
_SCALED_RE = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[.,]\d{1,3})?)\s+(bin|thousand|milyon|milyar|trilyon|million|billion|trillion)(?!\w)"
)
_TR_UNIT_WORD_RE = re.compile(
    r"\s+(?:i\u015f\s+g\u00fcn|is\s+gun|g\u00fcn|gun|hafta|ay|y\u0131l|yil|saat|dakika|kez|defa|kere|ki\u015fi|kisi|\u00f6\u011frenci|ogrenci|"
    r"kredi|akts|ders|d\u00f6nem|donem|yar\u0131y\u0131l|yariyil|tl|lira|sayfa|adet|madde|kat|puan)"
)
_EN_UNIT_WORD_RE = re.compile(
    r"\s+(?:day|week|month|year|hour|minute|time|student|credit|page|course|semester|term|percent|dollar|lira|"
    r"point|seat|place)"
)
# Number words that are also common words: "bir" (a), "on" (on), "yedi" (ate), "yuz" (face),
# "bin" (ride), "one" (someone).
# "alt\u0131" (the bottom of), "uc" (a tip).
_AMBIGUOUS_NUMBER_WORDS = frozenset({"bir", "on", "yedi", "y\u00fcz", "yuz", "bin", "alt\u0131", "alti", "uc", "one"})
_NUMBER_WORD_ALT = "|".join(sorted({*_TR_NUMBER_WORDS, *_EN_NUMBER_WORDS}, key=len, reverse=True))
_NUMBER_WORDS_RE = re.compile(rf"(?<!\w)(?:{_NUMBER_WORD_ALT})(?:(?:\s+|-)(?:{_NUMBER_WORD_ALT}))*(?!\w)")


def _number_word_values(phrase: str, words: str) -> list[int]:
    """"on bes" [15], "iki bin" [2000], "twenty-five" [25]. A phrase that mixes languages
    ("twenty-five on") is read as its runs of one language's words: [25]. A lone "bir"/"one" is
    no number."""
    tokens = re.split(r"[\s-]+", phrase)
    tables = {"tr": (_TR_NUMBER_WORDS,), "en": (_EN_NUMBER_WORDS,), "both": (_TR_NUMBER_WORDS, _EN_NUMBER_WORDS)}
    values: list[int] = []
    for table in tables.get(words, ()):
        run: list[str] = []
        for token in [*tokens, ""]:
            if token in table:
                run.append(token)
                continue
            if run and run not in (["bir"], ["one"]):
                values += _spoken_values(run, table)
            run = []
    return values


def _spoken_values(tokens: list[str], table: dict[str, int]) -> list[int]:
    """A smaller word after a larger one adds ("on bes" 15, "yuz iki" 102); one not smaller
    starts a new number ("iki uc gun": 2 and 3, a range, never 5)."""
    found: list[int] = []
    total = current = 0
    last = None  # the last added word since a multiplier
    scale = None  # the last scale word since the number began
    for token in tokens:
        value = table[token]
        if value == 100:
            current = (current or 1) * 100
            last = None
        elif value >= 1000:  # bin, milyon, milyar: "iki milyon bes yuz bin" 2500000
            if scale is not None and value >= scale:
                found.append(total)  # "iki bin uc bin": 2000 and 3000, never 5000
                total = 0
            total += (current or 1) * value
            current, last, scale = 0, None, value
        else:
            if last is not None and value >= last:
                found.append(total + current)
                total = current = 0
            current += value
            last = value
    return [*found, total + current]


_GROUPED_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u202f\u2009]\d{3})+(?!\d|[.,]\d)")
_RUN_RE = re.compile(r"(?<![\d.,])(?:\(\d{3,4}\)|\d{3,4})(?:[ -]\d{2,8}){1,3}(?!\d|[.,]\d)")  # a sentence's end mark may follow
MIN_RUN_DIGITS = 7
# "12.10" or "02.05": a time, a decimal or a day.month. "2.5" or "1.5" is a decimal only: a date
# written with dots has two-digit parts.
_DOTTED_RE = re.compile(r"^(\d{2})[.](\d{2})$")
# A list marker at the start of a line, bare or emphasized ("1.", "2)", "**3.**").
# A list item starts with a capital, a digit or a mark; "3. katta" (a lowercase word) is an ordinal.
_LIST_MARKER_RE = re.compile(
    r"(?m)^(\s*(?:[#>]+\s*)?[*_]{0,2})(\d{1,2})[.)]([*_]{0,2})(?=\s+[^\sa-z\u00e7\u011f\u0131\u00f6\u015f\u00fc])"
)
# Any line-start "N." or "N)": an item before a lowercase word ("1. kimlik fotokopisi") only in a
# list the stream has seen start (see AnswerVerifier._release); "1. sinif" alone is an ordinal.
_LIST_ITEM_RE = re.compile(r"(?m)^(\s*(?:[#>]+\s*)?[*_]{0,2})(\d{1,2})[.)]([*_]{0,2})(?=\s+\S)")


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
    numbers: list[frozenset[Reading]] = field(default_factory=list)  # each: what the token can mean
    # Each numeric date with its readings and its written form (day-or-month, month-or-day, year):
    # "04/03/2026" may be 4 March or April 3. A source's ambiguous one grounds only the same form.
    date_choices: list[tuple[frozenset[DateFact], tuple[int, int, int | None]]] = field(default_factory=list)
    months: set[int] = field(default_factory=set)  # a month named without a day: "Eylul 2026'da"
    # A source's whole amount written with zero decimals ("2,00", "10.00 TL"): only it grounds an
    # answer's "2.00" outside a time context; a bare "17" ("Madde 17") never grounds "17.00".
    zero_decimals: set[Decimal] = field(default_factory=set)
    # (all digits, each group, each group as written: leading zeros kept)
    runs: list[tuple[Decimal, tuple[Decimal, ...], tuple[str, ...]]] = field(default_factory=list)
    years: set[int] = field(default_factory=set)  # years stated outright (ranges, "2026 yili"), not amounts
    # Times written "14.30" outside a time context: they may be a decimal or a day and month too.
    # "14:30" or "saat 14.30" is a time only.
    dotted: set[tuple[int, int]] = field(default_factory=set)
    # Of those, the ones that may be a day and month: in a source any, in an answer only where a
    # date stands ("12.10'da", "12.10 tarihinde"); a plain "12.10" is a decimal.
    dated: set[tuple[int, int]] = field(default_factory=set)
    # A month word that is also a common word ("1-5 aralikta": interval; "May 5 students"): held
    # as the dates, or as the plain day numbers.
    loose: list[tuple[frozenset[DateFact], tuple[Decimal, ...]]] = field(default_factory=list)
    # The source's publication (year, month): a yearless date in a month before it may be the next
    # year's ("15 Ocak" in a December notice). Never a fact itself.
    published: tuple[int, int] | None = None
    grouped: list[tuple[Decimal, tuple[Decimal, ...]]] = field(default_factory=list)  # "5 120": joined or parts



def _year(raw: str | None) -> int | None:
    if raw is None:
        return None
    value = int(raw)
    if value >= 100:
        return value
    return value + (2000 if value <= 50 else 1900)  # "01.09.98" is 1998, "01.09.26" is 2026


def _date(day: int, month: int, year: int | None) -> DateFact | None:
    if 1 <= day <= 31 and 1 <= month <= 12 and (year is None or 1900 <= year <= 2200):
        return DateFact(day, month, year)
    return None


def _day_month(a: int, b: int) -> tuple[str, int, int] | None:
    """The day-month reading of "a.b", as a pool value; None if it is no calendar day."""
    return ("dm", a, b) if 1 <= a <= 31 and 1 <= b <= 12 else None


Reading = Decimal | tuple[str, int, int] | tuple[str, str]


def source_convention(text: str) -> str:
    """How a source writes numbers: Turkish ("1.500" thousands, "1,5" decimal) when it holds
    Turkish letters and is not mostly English words (an English text may name "Hacettepe
    Universitesi"); otherwise unknown ("any"): a lone three-digit group keeps both readings."""
    if not _TURKISH_LETTERS_RE.search(text):
        # Scraped text may drop Turkish letters ("Harc ucreti ... olarak belirlenmistir"): its words
        # still tell.
        folded = _WORD_RE.findall(fold(text))
        ascii_turkish = sum(word in _FOLDED_TURKISH_WORDS for word in folded)
        ascii_english = sum(word in _ENGLISH_WORDS for word in folded)
        if ascii_english >= 3 and ascii_english > 2 * ascii_turkish:
            return "en"  # clearly English: "1,500 students" is 1500, never 1.5
        return "tr" if ascii_turkish >= 2 and ascii_turkish > ascii_english else "any"
    words = _WORD_RE.findall(text.lower())
    english = sum(word in _ENGLISH_WORDS for word in words)
    turkish = sum(word in _TURKISH_WORDS for word in words)
    if english >= 3 and english > 2 * turkish:
        return "en"
    return "any" if english > turkish else "tr"


def _number_values(token: str, convention: str = "tr", *, day_month: bool = True) -> frozenset[Reading]:
    """What a written number means in the writer's convention: "1.500" is 1500 in Turkish and 1.5
    in English, never both. The token as written is a reading too, so a number copied verbatim
    from a source always matches it."""
    values: set[Decimal] = set()
    parts = re.split(r"([.,])", token)
    digits, seps = parts[0::2], parts[1::2]
    thousands = "." if convention == "tr" else ","
    try:
        if not seps:
            values.add(Decimal(token))
        elif len(seps) == 1:
            if len(digits[1]) == 3 and (seps[0] == thousands or convention == "any"):
                values.add(Decimal(digits[0] + digits[1]))
            if len(digits[1]) != 3 or seps[0] != thousands or convention == "any":
                values.add(Decimal(f"{digits[0]}.{digits[1]}"))
        elif all(len(group) == 3 for group in digits[1:]) and len(set(seps)) == 1:
            values.add(Decimal("".join(digits)))
        elif len(set(seps[:-1])) == 1 and seps[-1] != seps[0] and all(len(g) == 3 for g in digits[1:-1]):
            values.add(Decimal("".join(digits[:-1]) + "." + digits[-1]))
    except InvalidOperation:
        pass
    if not values:
        values.add(Decimal("".join(digits)))  # a phone or reference number: its digits
    readings: set[Reading] = {v.normalize(_EXACT) for v in values}
    readings.add(("raw", token))
    dotted = _DOTTED_RE.match(token)
    if day_month and dotted and (reading := _day_month(int(dotted[1]), int(dotted[2]))):
        readings.add(reading)  # "12.10'da" may be 12 October; "12.10 TL" never
    return frozenset(readings)


_TIME_WORD_RE = re.compile(r"(?:saat|at|from|until|between|kadar|itibaren)\W{0,3}$")


def _time_context(folded: str, start: int, end: int) -> bool:
    before = folded[max(0, start - 12) : start]
    after = folded[end : end + 4]
    return bool(_TIME_WORD_RE.search(before)) or after[:1] in ("'", "\u2019") or bool(re.match(r"\s*[ap]\.?m\b", after))


def extract_facts(
    text: str, *, convention: str = "tr", us_dates: bool = False, source: bool = False, words: str = ""
) -> Facts:
    """Dates, times and numbers, each span read once: a date is not also three numbers. Numbers
    are read in the writer's `convention`; a slash date may be month first only with `us_dates`
    (an English answer), and a source's slash date is read day first unless that is impossible."""
    facts = Facts()
    folded = fold(text)  # length-preserving: spans line up with the text
    for match in _YEAR_RANGE_RE.finditer(folded):
        facts.years.update((int(match[1]), int(match[2])))
    for match in _SHORT_YEAR_RANGE_RE.finditer(folded):
        first = int(match[1])
        if int(match[2]) == (first + 1) % 100:
            facts.years.update((first, first + 1))
    for match in _YEAR_WORD_RE.finditer(folded):
        facts.years.add(int(match[1] or match[2]))
    taken = [False] * len(folded)

    def claim(start: int, end: int) -> bool:
        if any(taken[start:end]):
            return False
        for i in range(start, end):
            taken[i] = True
        return True

    def source_day_month(token: str) -> None:
        """A source's "24.10" outside a time or an amount is a day and month: it grounds "24 Ekim"."""
        if (dotted := _DOTTED_RE.match(token)) and (found := _date(int(dotted[1]), int(dotted[2]), None)):
            facts.dates.add(found)

    for match in _SHORT_YEAR_RANGE_RE.finditer(folded):  # "2026-27" states 2026 and 2027, not 27
        first = int(match[1])
        if int(match[2]) == (first + 1) % 100 and claim(match.start(), match.end()):
            facts.numbers += [frozenset({Decimal(first)}), frozenset({Decimal(first + 1)})]

    def year_of(match: re.Match[str], group: int, date_end: int) -> tuple[int | None, int]:
        """The year a written date carries, and where the date ends. A year out of range or
        followed by a unit is not the date's: the date ends before it, and the number is read
        on its own later."""
        raw = match[group]
        if raw is None:
            return None, match.end()
        year = _year(raw)
        if year is None or not 1900 <= year <= 2200 or _UNIT_RE.match(folded, match.end(group)):
            return None, date_end
        return year, match.end()

    def lowercase_english(match: re.Match[str], group: int) -> bool:
        return match[group] in _ENGLISH_MONTHS and not text[match.start(group)].isupper()

    def ambiguous(match: re.Match[str], group: int, is_range: bool) -> bool:
        """"1-5 aralikta" (an interval: only a range reads so) and "May 5 students" (only where a
        sentence starts); "15 aralikta" and "is May 5" are dates."""
        word = match[group]
        if word == "aralik":
            return is_range and not text[match.start(group)].isupper()
        return word == "may" and bool(_SENTENCE_START_RE.search(text, 0, match.start()))

    def add_dates(match: re.Match[str], group: int, found: set[DateFact], days: tuple[int, ...]) -> None:
        if ambiguous(match, group, len(days) > 1) and all(date.year is None for date in found):  # "May 5, 2027" is a date
            facts.loose.append((frozenset(found), tuple(Decimal(day) for day in days)))
        else:
            facts.dates |= found

    for match in _DAY_RANGE_RE.finditer(folded):
        if lowercase_english(match, 3):
            continue
        worded = any(c.isalpha() for c in folded[match.end(1) : match.start(2)])
        if worded and _LABEL_BEFORE_RE.search(folded, 0, match.start()):
            continue  # "Madde 4 ve 5 Ekim": an article and a date, read below
        month = _MONTHS[match[3]]
        year, end = year_of(match, 4, match.end(3))
        first, last = _date(int(match[1]), month, year), _date(int(match[2]), month, year)
        if first and last and claim(match.start(), end):
            add_dates(match, 3, {first, last}, (int(match[1]), int(match[2])))
    for match in _MONTH_RANGE_RE.finditer(folded):
        if lowercase_english(match, 1):
            continue
        month = _MONTHS[match[1]]
        year, end = year_of(match, 4, match.end(3))
        first, last = _date(int(match[2]), month, year), _date(int(match[3]), month, year)
        if first and last and claim(match.start(), end):
            add_dates(match, 1, {first, last}, (int(match[2]), int(match[3])))
    for match in _ISO_DATE_RE.finditer(folded):
        found = _date(int(match[3]), int(match[2]), int(match[1]))
        if found and claim(match.start(), match.end()):
            facts.dates.add(found)
    for match in _NUM_DATE_RE.finditer(folded):
        a, b, year = int(match[1]), int(match[2]), _year(match[3])
        readings = {_date(a, b, year)}
        if "/" in match.group() and (us_dates or None in readings):  # US English writes month first
            readings.add(_date(b, a, year))
        readings.discard(None)
        if readings and claim(match.start(), match.end()):
            facts.date_choices.append((frozenset(readings), (a, b, year)))
    for match in _DAY_MONTH_RE.finditer(folded):
        if lowercase_english(match, 2):
            continue
        year, end = year_of(match, 3, match.end(2))
        found = _date(int(match[1]), _MONTHS[match[2]], year)
        if found and claim(match.start(), end):
            add_dates(match, 2, {found}, (int(match[1]),))
    for match in _MONTH_DAY_RE.finditer(folded):
        if lowercase_english(match, 1):
            continue
        year, end = year_of(match, 3, match.end(2))
        found = _date(int(match[2]), _MONTHS[match[1]], year)
        if found and claim(match.start(), end):
            add_dates(match, 1, {found}, (int(match[2]),))
    for match in _SAAT_RANGE_RE.finditer(folded):
        if claim(match.start(), match.end()):
            facts.times |= {(int(match[1]), 0), (int(match[2]), 0)}
    for match in _SAAT_RE.finditer(folded):  # "saat 9'da", "saat 14": a time on the hour
        if claim(match.start(), match.end()):
            facts.times.add((int(match[1]), 0))
    for match in _MONTH_GENITIVE_RE.finditer(folded):  # "Agustos'un 15'i"
        if lowercase_english(match, 1):
            continue
        found = _date(int(match[2]), _MONTHS[match[1]], None)
        if found and claim(match.start(), match.end()):
            facts.dates.add(found)
    for match in _AMPM_RE.finditer(folded):
        hour = int(match[1]) % 12 + (12 if match[3] == "p" else 0)
        if claim(match.start(), match.end()):
            facts.times.add((hour, int(match[2] or 0)))
    for match in _TIME_RE.finditer(folded):
        if _UNIT_RE.match(folded, match.end()) or _CURRENCY_BEFORE_RE.search(folded, 0, match.start()):
            continue  # "10.00 TL", "$10.00": an amount, read as a number below
        if claim(match.start(), match.end()):
            facts.times.add((int(match[1]), int(match[2])))
            # "12.10'da" may be a date too; "saat 12.10", "at 2.30 pm" and "14:30" are times only.
            if "." in match.group() and not (
                _TIME_WORD_RE.search(folded[max(0, match.start() - 12) : match.start()])
                or re.match(r"\s*[ap]\.?m\b", folded[match.end() : match.end() + 4])
            ):
                facts.dotted.add((int(match[1]), int(match[2])))
                if source or re.match(r"['\u2019]|\s+tarih", folded[match.end() :]):
                    facts.dated.add((int(match[1]), int(match[2])))
            # In a source, "$10.00" or "GPA 3.00" outside a time context is also an amount.
            if source and "." in match.group() and not _time_context(folded, match.start(), match.end()):
                token = text[match.start() : match.end()]
                # "Sinav 14.00": "14.00" or "14,00", never a bare 14. An amount with a unit
                # ("$10.00", "10.00 TL") is read as a plain number, not here.
                if match[2] == "00":
                    facts.zero_decimals.add(Decimal(match[1]))
                    facts.numbers.append(frozenset({("raw", token)}))
                else:
                    facts.numbers.append(frozenset({Decimal(f"{match[1]}.{match[2]}").normalize(_EXACT), ("raw", token)}))
                source_day_month(token)
    for match in _RUN_RE.finditer(folded):
        digits = re.findall(r"\d+", match.group())
        if len(digits) == 2 and "-" in match.group():
            continue  # "1500-2000": a range of two numbers, not a phone number
        if any(len(g) == 4 and 1950 <= int(g) <= 2099 for g in digits[1:]):
            continue  # "150 2026-2027": numbers next to a year, read one by one
        if len("".join(digits)) >= MIN_RUN_DIGITS and claim(match.start(), match.end()):
            facts.runs.append((Decimal("".join(digits)).normalize(_EXACT), tuple(Decimal(g) for g in digits), tuple(digits)))
    for match in _MONTH_ONLY_RE.finditer(folded):  # "Eylul 2026'da", "eylul ayinda": the month is a fact
        word = match[1]
        named = text[match.start(1)].isupper() or bool(re.match(r"\s+ay", folded[match.end() :]))
        if word == "may" or not named or (word == "aralik" and not re.match(r"\s+ay", folded[match.end() :])):
            continue
        honorific = re.match(r"\s+(?:bey|hanim|hoca)\b", folded[match.end() :])
        surname = re.match(r"\s+[A-Z\u00c7\u011e\u0130\u00d6\u015e\u00dc][a-z\u00e7\u011f\u0131\u00f6\u015f\u00fc]", text[match.end() :])
        if honorific or surname:
            continue  # "Kasim Bey", "Nisan Yilmaz": a name, no month
        if claim(match.start(), match.end()):
            facts.months.add(_MONTHS[word])
    if source:
        facts.zero_decimals |= {Decimal(m[1]) for m in re.finditer(r"(?<![\d.,:])(\d{1,6})[.,]00(?![\d.,:])", folded)}
    for match in _SCALED_RE.finditer(folded):
        if claim(match.start(), match.end()):
            scale = _SCALES.get(match[2], 1000)
            digits = match[1]
            # In the writer's convention: Turkish "2,5 milyon" is 2.5 and "1.500 bin" 1500 of them;
            # an unknown one keeps both readings.
            readings = {r for r in _number_values(digits, convention, day_month=False) if isinstance(r, Decimal)}
            facts.numbers.append(frozenset((reading * scale).normalize(_EXACT) for reading in readings))
    # English words lowercase the English way: "FIVE" is "five", never "f\u0131ve".
    english = text.replace("\u0130", "i").lower()  # "Istanbul", "THIRTY" keep their length and letters
    passes = [(english if words == "en" else lower_tr(text), words, False)]
    if words == "both" and english != passes[0][0]:
        passes.append((english, "en", False))  # an English source in capitals: "THIRTY DAYS", never "th\u0131rty"
    if words in ("tr", "en"):
        # The other language's words too ("within otuz is gunu" in an English answer), but a lone
        # one only before a unit of its own language: "ten rengi", "nine" are no numbers in Turkish.
        other = "en" if words == "tr" else "tr"
        passes.append((english if other == "en" else lower_tr(text), other, True))
    for lowered, words, foreign in passes:
        if not words or len(lowered) != len(text):
            continue
        for match in _NUMBER_WORDS_RE.finditer(lowered):
            values = _number_word_values(match.group(), words)
            # A lone word that is also a common word counts only before a unit ("yedi gun",
            # "on kisi") or after "yuzde": "yuz yuze", "on Monday", "yemek yedi" are no numbers.
            # Any other lone word is one ("otuz is gunu", "thirty working days").
            word = match.group()
            if word == "iki" and re.search(r"(?<!\w)her\s+$", lowered[: match.start()]):
                continue  # "her iki belge": both, no count
            if word in _AMBIGUOUS_NUMBER_WORDS or (foreign and not re.search(r"[\s-]", word)):
                unit = _TR_UNIT_WORD_RE if word in _TR_NUMBER_WORDS else _EN_UNIT_WORD_RE
                if not (unit.match(lowered, match.end()) or re.search(r"(?:y\u00fczde|yuzde|%)\s*$", lowered[: match.start()])):
                    continue  # "on time" is no ten: a Turkish word needs a Turkish unit
            if values and claim(match.start(), match.end()):
                facts.numbers += [frozenset({Decimal(value)}) for value in values]
    for match in _GROUPED_RE.finditer(folded):  # "1 500", "25\u00a0000": one number, never "1" and "500"
        if claim(match.start(), match.end()):
            groups = re.findall(r"\d+", match.group())
            joined = Decimal("".join(groups))
            facts.numbers.append(frozenset({joined, ("raw", match.group())}))
            if source:  # "Madde 5 120 gun" in a source may be two numbers
                facts.numbers += [frozenset({Decimal(group)}) for group in groups]
            elif " " in match.group() and not (
                _CURRENCY_AFTER_RE.match(folded, match.end()) or _CURRENCY_BEFORE_RE.search(folded, 0, match.start())
            ):
                # An answer's "5 120" with a plain space and no currency: 5120, or 5 and 120
                # ("Madde 4 100 kisilik"). An amount ("1 500 TL"), a no-break space or a thin
                # space makes it one number only.
                facts.numbers.pop()
                facts.grouped.append((joined, tuple(Decimal(group) for group in groups)))
    for match in _NUMBER_RE.finditer(folded):
        if claim(match.start(), match.end()):
            amount = bool(_UNIT_RE.match(folded, match.end()) or _CURRENCY_BEFORE_RE.search(folded, 0, match.start()))
            # An answer's "12.10" is a day and month only where a date stands ("12.10'da", "12.10
            # tarihinde"); a plain "12.10" is a decimal, never grounded by a source's 12 Ekim.
            dated = source or bool(re.match(r"['\u2019]|\s+tarih", folded[match.end() :]))
            facts.numbers.append(_number_values(text[match.start() : match.end()], convention, day_month=not amount and dated))
            if source and not amount:  # "24.10 tarihinde"; "$12.10", "12.10 TL" never a date
                source_day_month(text[match.start() : match.end()])
    return facts


@dataclass
class _Pool:
    """What a set of sources states: their dates, times and number values."""

    dates: set[DateFact] = field(default_factory=set)
    day_months: set[tuple[int, int]] = field(default_factory=set)
    times: set[tuple[int, int]] = field(default_factory=set)
    numbers: set[Reading] = field(default_factory=set)
    anchored: set[DateFact] = field(default_factory=set)  # a yearless date with a year of its own source
    run_groups: set[tuple[str, ...]] = field(default_factory=set)  # each phone/reference number's groups
    date_forms: set[tuple[int, int, int | None]] = field(default_factory=set)  # numeric dates as written
    months: set[int] = field(default_factory=set)
    zero_decimals: set[Decimal] = field(default_factory=set)

    def add(self, facts: Facts) -> None:
        self.zero_decimals |= facts.zero_decimals
        # One call is one source: its yearless dates take only the years that source states.
        # Years from its dates and from where it states a year outright; never an amount ("2000 TL").
        years = {d.year for d in facts.dates if d.year is not None} | facts.years
        years |= {d.year for choices, _ in facts.date_choices for d in choices if d.year is not None}
        for date in facts.dates:
            if date.year is None:
                anchor_years = set(years)
                if facts.published and date.month < facts.published[1]:
                    anchor_years.add(facts.published[0] + 1)
                self.anchored.update(DateFact(date.day, date.month, year) for year in anchor_years)
        self.months |= facts.months
        for date in facts.dates:
            self.dates.add(date)
            self.months.add(date.month)
            self.day_months.add((date.day, date.month))
            self.numbers.add(("dm", date.day, date.month))
            if date.year is not None:
                self.numbers.add(Decimal(date.year))  # "2026" alone may come from a date; its day and month never a count
        for hour, minute in facts.times:
            self.times.add((hour, minute))
            # "2.50" written outside a time context may be a decimal; "saat 14.30", "14:30"
            # never an amount, "10.00" never a bare 10.
            if minute and (hour, minute) in facts.dotted:
                self.numbers.add(Decimal(f"{hour}.{minute:02d}").normalize(_EXACT))
            self._add_day_month(hour, minute)  # "12.10" may be 12 October
        for values in facts.numbers:
            self.numbers.update(values)
            for value in values:
                if isinstance(value, tuple) and value[0] == "dm":
                    self._add_day_month(value[1], value[2])
        for joined, groups, raw in facts.runs:
            self.numbers.add(joined)
            # Its groups are no facts on their own: "210" of "(0312) 210 50 00" is no amount.
            self.run_groups.add(raw)
        self.numbers.update(Decimal(year) for year in facts.years)  # "2026-27" states 2027
        for choices, form in facts.date_choices:
            self.date_forms.add(form)
            self.months |= {date.month for date in choices}
            if len(choices) == 1:  # yearless readings take this source's years too
                self.add(Facts(dates=set(choices), years=set(years), published=facts.published))
            # "04/03/2026" in a source that may be US English: neither reading is a date it states,
            # only the same written form holds; its year is stated either way.
            self.numbers.update(Decimal(date.year) for date in choices if date.year is not None)
        for dates, days in facts.loose:  # a source's "1-5 aralikta": both readings are there
            self.months |= {date.month for date in dates}
            self.add(Facts(dates=set(dates), years=set(years), published=facts.published))
            self.numbers.update(days)

    def absorb(self, other: _Pool) -> None:
        """Every fact of another pool (already anchored there): each field is a set."""
        for name in (f.name for f in fields(self)):
            getattr(self, name).update(getattr(other, name))

    def _add_day_month(self, day: int, month: int) -> None:
        if (reading := _day_month(day, month)) is not None:
            # A "12.10" or a time may be read as a day and month, but only against another such
            # token: a written date ("12 Ekim") holds only against a real source date.
            self.numbers.add(reading)

    def _holds_date(self, date: DateFact) -> bool:
        if (date.day, date.month) not in self.day_months:
            return False
        years = {d.year for d in self.dates if (d.day, d.month) == (date.day, date.month)}
        if date.year is None or date.year in years:
            return True
        # A source date without a year grounds a year the same source states elsewhere ("2026-2027
        # Guz donemi ... 15 Agustos"), never one it does not mention or another source's year.
        return date in self.anchored

    def holds(self, facts: Facts) -> bool:
        if not all(self._holds_date(date) for date in facts.dates):
            return False
        for choices, form in facts.date_choices:
            # "04/03/2026" in an English answer is 4 March to one reader and April 3 to another:
            # every reading must hold, unless a source writes the very same form.
            if form not in self.date_forms and not all(self._holds_date(date) for date in choices):
                return False
        for joined, parts in facts.grouped:
            if joined not in self.numbers and not all(part in self.numbers for part in parts):
                return False
        if not facts.months <= self.months:
            return False  # "Eylul 2026'da" against a source's "Agustos 2026"
        for dates, days in facts.loose:
            if not (all(self._holds_date(d) for d in dates) or all(day in self.numbers for day in days)):
                return False
        for time in facts.times:
            # A source time is always read as one ("10.30"); "10:00" is never the bare number "10".
            # A time like "12.10" may be a day and month the source gives.
            # "2.50" in an English answer may be a decimal the source gives ("2,50"), and "2.00"
            # outside a time context the source's "2,00".
            decimal = Decimal(f"{time[0]}.{time[1]:02d}").normalize(_EXACT)
            if not time[1] and decimal not in self.zero_decimals:
                decimal = None
            if time in self.times:
                continue
            as_date = time in facts.dated and _day_month(*time) in self.numbers
            if time not in facts.dotted or not (as_date or decimal in self.numbers):
                return False
        # A phone or reference number holds only as a whole (regrouped freely), or as its local
        # part: the source's groups from a group boundary to the end ("210 50 00" of
        # "(0312) 210 50 00"). A cut number ("0312 210 50") or scattered groups do not.
        # A run of years only ("2028 2026 2027") is a list: each year must be there.
        for joined, groups, raw in facts.runs:
            digits = "".join(raw)
            if joined in self.numbers or any(
                digits == "".join(source[k:]) for source in self.run_groups for k in range(len(source))
            ):
                continue
            if not (all(1900 <= g <= 2200 for g in groups) and all(g in self.numbers for g in groups)):
                return False
        return all(values & self.numbers for values in facts.numbers)


@dataclass(frozen=True)
class SourceView:
    """What the model saw of a source: its text and the attributes the prompt shows."""

    text: str
    title: str | None = None
    header: str | None = None
    article_no: str | None = None
    published_at: datetime | None = None

    @classmethod
    def of(cls, candidate: Candidate) -> SourceView:
        return cls(candidate.text, candidate.document_title, candidate.context_header, candidate.article_no, candidate.published_at)


def _source_facts(source: PromptSource, zone: ZoneInfo) -> Facts:
    return _view_facts(SourceView.of(source.candidate), zone)


def _view_facts(view: SourceView, zone: ZoneInfo) -> Facts:
    # The chunk's own text tells its number convention; titles and headers may be in another language.
    convention = source_convention(view.text)
    # A slash date in a source that is not clearly Turkish may be month first (US English).
    # Number words of both languages; a lone word counts only before a unit of its own language.
    facts = extract_facts(
        _view_text(view, zone), convention=convention, us_dates=convention != "tr", source=True, words="both"
    )
    if view.published_at is not None:
        day = source_day(view.published_at, zone)  # "2025-12-20"
        facts.published = (int(day[:4]), int(day[5:7]))
    return facts


def _answer_facts(
    text: str, lang: str, *, at_line_start: bool = True, markers: Collection[int] | None = None
) -> Facts:
    """An answer text's facts as the sentence check reads them: citation ids are no facts, nor
    a list marker (by the stream's list order when known); numbers follow the answer's language."""
    fact_text = _DIGIT_MARKUP_RE.sub(
        "", _without_citation_ids(_visible(text), at_line_start=at_line_start, markers=markers)
    )
    return extract_facts(fact_text, convention=lang, us_dates=lang == "en", words=lang)


def facts_grounded(
    sentence: str,
    lang: str,
    sources: Iterable[SourceView],
    zone: ZoneInfo,
    *,
    at_line_start: bool = True,
    markers: Collection[int] | None = None,
) -> bool:
    """Whether every date, time and number of an answer sentence appears in these sources, read
    as the answer check reads them (RAG-101): the sentence as `check` reads it, each source as
    the prompt showed it (URLs and institution names are no facts; title, header, article
    number and day count, the day in the institution's `zone`). `at_line_start` and `markers`
    are what the stream passed for this sentence (its list order). For evaluation (Spec 06
    section 3): its faithfulness proxy uses the live gate's reading. `lang` is the sentence's
    language ("tr" or "en")."""
    pool = _Pool()
    for view in sources:
        pool.add(_view_facts(view, zone))
    return pool.holds(_answer_facts(sentence, lang, at_line_start=at_line_start, markers=markers))


def fact_words() -> frozenset[str]:
    """The words the fact reader may read as facts: month and number names of both languages,
    as written in its tables (Turkish letters included; fold them to compare)."""
    return frozenset({*_MONTHS, *_TR_NUMBER_WORDS, *_EN_NUMBER_WORDS})


def states(text: str, needle: str, lang: str, needle_lang: str | None = None) -> bool:
    """Whether every date, time and number of `needle` is one of `text`, both read as answer text
    in its language (`lang`; the needle in `needle_lang` when it was written in another), a key
    fact against an answer (Spec 06 section 3). Citation ids in the text are no
    facts; nothing is taken for a list marker, on any line of either, so "2. term" keeps its 2."""
    stated = _answer_facts(text, lang, markers=frozenset())
    # What the text writes as a date ("25.10'da", "25.10 tarihinde") states that date: it holds
    # a needle's "25 Ekim", as a source's would.
    written = {(v[1], v[2]) for values in stated.numbers for v in values if isinstance(v, tuple) and v[0] == "dm"}
    stated.dates |= {d for day, month in written | stated.dated if (d := _date(day, month, None)) is not None}
    pool = _Pool()
    pool.add(stated)
    return pool.holds(_answer_facts(needle, needle_lang or lang, markers=frozenset()))


def _link_text(source: PromptSource) -> str:
    """Where a source's links and phones may stand: what the model saw of it (text, title,
    header, article number), as `_source_text` reads it for facts."""
    candidate = source.candidate
    parts = [candidate.text, candidate.document_title, candidate.context_header, candidate.article_no]
    return _visible("\n".join(part or "" for part in parts))


def _source_text(source: PromptSource, zone: ZoneInfo) -> str:
    return _view_text(SourceView.of(source.candidate), zone)


def _view_text(view: SourceView, zone: ZoneInfo) -> str:
    # What the model saw: control and format characters are dropped in the prompt (soft hyphens,
    # zero-width spaces), and the date is the day in the institution's zone, a naive one as UTC.
    def attribute(value: str | None, limit: int = MAX_ATTRIBUTE_CHARS) -> str:
        return " ".join(_visible(value or "").split())[:limit]  # as the prompt's attributes show it

    parts = [
        _INSTITUTION_RE.sub(" ", _URL_RE.sub(" ", view.text)),  # "/duyuru/1500" is a page id, never a fee
        attribute(view.title),
        attribute(view.header),
        attribute(view.article_no, 40),
    ]
    if view.published_at is not None:
        parts.append(source_day(view.published_at, zone))
    return _visible("\n".join(parts))


# ------------------------------------------------------------------ sentences


def _is_abbreviation(buffer: str, dot: int, at_line_start: bool = True) -> bool:
    start = dot
    while start > 0 and dot - start < MAX_ABBREVIATION_CHARS and (buffer[start - 1].isalnum() or buffer[start - 1] == "."):
        start -= 1
    word = buffer[start:dot]
    if not word:
        return False
    if _INITIALISM_RE.fullmatch(word):
        # "a.m", "p.m", "Ph.D", "e.g": no end unless a capitalized word follows.
        after = buffer[dot + 1 :].lstrip(" \t")
        return not (after and after[0].isupper())
    if word.isdigit():
        newline = buffer.rfind("\n", 0, start)
        # The buffer may begin mid-line, after a sentence already released ("... [S2]. 20.").
        if (newline != -1 or at_line_start) and not buffer[newline + 1 : start].strip(" \t*_#>"):
            return True  # "1. Yurt ..." or "**1.** Yurt" at the start of a line: a list marker
        # "3. sinif", "10. madde": an ordinal unless the next word starts a new sentence.
        rest = buffer[dot + 1 :].lstrip()
        return bool(rest) and rest[0].islower()
    rest = buffer[dot + 1 :].lstrip(" \t")
    if word.lower() in _LIST_END_ABBREVIATIONS:
        return not (rest and rest[0].isupper())
    if word.lower() in _WORD_ABBREVIATIONS or (len(word) == 1 and word.isalpha()):
        # An initial ("A. Yilmaz") or a word abbreviation: capitalized, or before a digit.
        return word[0].isupper() or (bool(rest) and rest[0].isdigit())
    return word.lower().rstrip(".") in _ABBREVIATIONS


def split_sentences(buffer: str, *, final: bool, at_line_start: bool = True) -> tuple[list[str], str]:
    sentences, rest, _ = _split(buffer, final=final, at_line_start=at_line_start)
    return sentences, rest


class _Cut(str):
    """A piece `_split` released for length, not at a boundary: held and checked with the rest of
    its sentence ("... Dr. " at the bound is no sentence end)."""


def _split(buffer: str, *, final: bool, at_line_start: bool = True, scan_from: int = 0) -> tuple[list[str], str, int]:
    """Complete sentences from the front of `buffer`, and the rest. Joined, they give back the
    buffer exactly. A boundary is a newline, or an end mark followed by whitespace; a citation
    written after the end mark ("... gunudur. [S1]") stays with its sentence. Without `final`, a
    boundary that more text could still change is not taken yet."""
    sentences: list[str] = []
    start = 0
    # A stream resumes where the last call stopped: everything before it held no boundary, and
    # each call is linear in the new text, not in the whole buffer (a long run of digits).
    i = scan_from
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
            elif buffer[j].isspace() or buffer[j] == "[":
                cited = False  # a citation right after the end mark closes the sentence, abbreviation or not
                glued = buffer[j] == "["  # "basla.[S1] Harc": a citation with no space before it
                k = j
                while k < n and buffer[k] in " \t":
                    k += 1
                if k < n and buffer[k] == "\n":  # a citation on the next line still belongs here
                    after = k + 1
                    while after < n and buffer[after] in " \t":
                        after += 1
                    if after == n and not final:
                        break
                    if after < n and buffer[after] == "[":
                        k = after
                if k == n and not final:
                    if k - j <= MAX_CITATION_WAIT:
                        break  # a citation may still follow
                    end = j  # a long run of blanks: no citation is coming, the sentence ends here
                if k < n and buffer[k] == "[":
                    close = buffer.find("]", k, k + MAX_CITATION_WAIT)
                    waiting = close == -1 and n - k < MAX_CITATION_WAIT and "\n" not in buffer[k:]
                    if waiting and not final:
                        break  # a citation may still close; past the bound it is ordinary text
                    if close != -1 and _CITATION_RE.fullmatch(buffer, k, close + 1):
                        j = close + 1
                        cited = True
                        # Brackets right after it belong here too: "... baslar. [S1][S2] Sonra".
                        stalled = False
                        while True:
                            nxt = j
                            while nxt < n and buffer[nxt] in " \t,;":
                                nxt += 1
                            if nxt == n:
                                # A chain of citations waits for more, but only so long: past
                                # the bound the sentence ends with the ones already there.
                                stalled = not final and nxt - i <= 4 * MAX_CITATION_WAIT
                                break
                            if buffer[nxt] != "[":
                                break
                            more = buffer.find("]", nxt, nxt + MAX_CITATION_WAIT)
                            if more == -1:
                                stalled = not final and n - nxt < MAX_CITATION_WAIT and "\n" not in buffer[nxt:]
                                break
                            if not _CITATION_RE.fullmatch(buffer, nxt, more + 1):
                                break
                            j = more + 1
                        if stalled:
                            break
                if glued and not cited:
                    i += 1  # ".[1]" or ".[" still open: no boundary here
                    continue
                if char == "." and not cited and _is_abbreviation(buffer, i, at_line_start):
                    if k == n and final:
                        end = n
                    else:
                        i += 1
                        continue
                if end is None:
                    end = j
        if end is None and i - start >= MAX_SENTENCE_CHARS:
            # No end mark for too long: release at a space that does not split a fact ("15
            # Agustos"), past twice the bound at any non-digit, past three times anywhere.
            if i + 1 == n and not final:
                break  # the next character decides whether this space splits a fact ("August 15")
            near_digit = buffer[i - 1].isdigit() or (i + 1 < n and buffer[i + 1].isdigit())
            opened = buffer.rfind("[", max(start, i - MAX_CITATION_WAIT), i + 1)
            in_bracket = opened != -1 and buffer.find("]", opened, i + 1) == -1  # "[S1, madde 4]" stays whole
            if (char.isspace() and not near_digit and not in_bracket) or (
                not in_bracket and i - start >= 2 * MAX_SENTENCE_CHARS and not char.isdigit() and not near_digit
            ) or i - start >= 3 * MAX_SENTENCE_CHARS:
                sentences.append(_Cut(buffer[start : i + 1]))
                start = i = i + 1
                continue
        if end is not None:
            sentences.append(buffer[start:end])
            start = end
            i = end
            continue
        i += 1
    if final and start < n:
        sentences.append(buffer[start:])
        start = n
    return sentences, buffer[start:], max(0, min(i, n) - start)


# ------------------------------------------------------------------ verdicts and events


def _bracket_ids(bracket: str) -> str:
    """The bracket with page notes taken out of its note: "[S1, s12]" names S1 and page 12."""
    match = _CITATION_RE.fullmatch(bracket)
    if match:
        return match[1] + " " + _NOTE_PAGE_RE.sub(" ", bracket[match.end(1) :])
    return _NOTE_PAGE_RE.sub(" ", bracket)


def cited_ids(sentence: str) -> list[str]:
    ids: list[str] = []
    for match in _CITATION_RE.finditer(sentence):
        for first, last in _ID_RE.findall(match[1]):
            low = int(first)
            high = int(last) if last else low
            if low <= high <= low + MAX_ID_RANGE:
                ids.extend(f"S{n}" for n in range(low, high + 1))
            else:
                ids.extend(f"S{n}" for n in (low, high))  # a reversed or huge range: its ends only
        # An id named in the note counts too: "[S1 ve S2]", "[S1 and S2]".
        note = _NOTE_PAGE_RE.sub(" ", match.group()[match.end(1) - match.start() :])
        ids.extend(f"S{int(m[1:])}" for m in _SID_RE.findall(note))
    return ids


# A link is no fact: "/duyuru/1500" is a page id. Sources leave their URL out of the fact text too.
# A link character, or a balanced "(...)" inside a path ("/form(2)/x"), as autolinks read it.
_LINK_CHAR = r"(?:[^\s<>()\[\]]|\([^\s<>()\[\]]*\))"
_URL_RE = re.compile(
    rf"(?i)(?:https?:)?//{_LINK_CHAR}+|\\\\{_LINK_CHAR}+|www\.{_LINK_CHAR}+"
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|(?<![\w@./-])(?:[\w-]+\.)+(?:com|org|net|edu|gov|tr|info|io|eu|uk|de|online|site|xyz|app|ly|me|co|link|"
    r"click|top|shop|biz|ai|us|ru|cn|cc|tk|ml|ga|cf|gq|live|store|tech|space|website|club|pw|ws)(?![\w-])"
    rf"(?:/{_LINK_CHAR}*)?"
    rf"|(?<![\w@./-])(?:[\w-]+\.)+[a-z]{{2,24}}/{_LINK_CHAR}*"  # any host with a path: "bit.ly/x", "a.online/form"
    # Any other host ("basvuru.university.academy", "KAYIT-UNI.ACADEMY", "kay\u0131t-uni.academy"):
    # labels of any letters, a top label of two or more ASCII letters in one case. "e.g", "i.e"
    # (one letter), "Prof.Dr" (a title), "yap\u0131l\u0131r.Ayr\u0131ca" (mixed case, non-ASCII) stay text.
    r"|(?<![\w@./'\u2019-])(?!(?:no|nr|uzm|prof|dr|do[c\u00e7]|yrd|ar[s\u015f]|[o\u00f6][g\u011f]r|g[o\u00f6]r|vb|vs|bkz|[o\u00f6]rn)\.)"
    # A top label that is a common word or a file type ("card.the office", "Node.js", "form.pdf")
    # is no host; with a path it still is ("x.js/..." above).
    r"(?=[\w-]*[^\W\d_])[\w-]{1,63}(?:\.[\w-]+)*\.(?!(?i:the|and|for|but|you|our|ve|ile|bu|da|de|ki|mi|of|or|an|"
    r"js|ts|py|md|txt|pdf|docx?|xlsx?|pptx?|html?|jpe?g|png|gif|zip|rar|exe|csv|json|xml)(?![\w-]))"
    # Any ASCII case ("Kayit.Academy" is a link to a renderer); case-sensitive so that "\u0131"
    # never folds into [a-z] ("yapilir.Ayr\u0131ca" stays text).
    r"(?-i:[a-zA-Z]{2,24})(?![\w-]|\.\w)"
)


_MD_TARGET_RE = re.compile(r"\]\(\s*<?([^)\s>]+)")
# "(<https://uni.edu.tr/x evil/path>)": an angle-bracket target may hold blanks, and the whole of it
# is the link. Only its first word would be checked, so any blank in one fails.
_ANGLE_BLANK_RE = re.compile(r"(?m)(?:\]\(|^\s{0,3}\[[^\]\n]+\]:)\s*<[^>\n]*\s[^>\n]*>")
# A reference definition only where the target looks like a link (a scheme, "/", "<", a dotted
# host): "[S1]: Onlisans Yonetmeligi" is a sources line, its words stay text and facts.
_REF_TARGET = r"(?:<|/|[a-zA-Z][a-zA-Z0-9+.-]*:|[\w-]+\.[\w-])"
_REF_DEF_RE = re.compile(rf"(?m)^\s{{0,3}}\[[^\]\n]+\]:\s*(?={_REF_TARGET})<?([^\s>]+)")  # "[1]: https://..."
_REF_DEF_LINE_RE = re.compile(rf"(?m)^\s{{0,3}}\[[^\]\n]+\]:\s*(?={_REF_TARGET})\S+")
_AUTOLINK_RE = re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]{1,31}:[^>\s]+)>")  # "<https://...>", "<javascript:...>"
# One number: digits with at most two separators between them ("(0312) 210 50 00"); " - " or "/"
# between two numbers ends it.
# Digit groups joined on one line: a line break ends a number ("Tel:\n0312 210 50 00\n0312 ...").
_PHONE_RE = re.compile(r"\+?\(?\d(?:[ \t\u00a0().-]{0,2}\d){6,13}")


def _phone_prefixes(found: str) -> set[str]:
    """A phone match and its prefixes at group boundaries: "0312 210 50 00 15" (a phone, then
    a day) holds the phone "0312 210 50 00". A prefix shorter than a national number (ten digits)
    is no phone: "0312 210 50" is a wrong number."""
    ends = [m.end() for m in re.finditer(r"\d+", found)]
    prefixes = {_phone_digits(found[:end]) for end in ends[:-1]}
    return {p for p in prefixes if len(p) >= 10} | {_phone_digits(found)}


def _phone_digits(text: str) -> str:
    digits = re.sub(r"\D", "", text)
    if digits.startswith("90") and len(digits) > 10:
        digits = digits[2:]
    return digits.lstrip("0")


def _links(text: str, *, insecure: bool = False) -> set[str]:
    """Links and e-mail addresses, normalized: no scheme, no "www.", no trailing slash or mark;
    the host is lowercased, the path keeps its case ("/Docs/Form.pdf" is another page than
    "/docs/form.pdf"). With `insecure`, only those not written with "https:"."""
    found = set()
    for raw in _URL_RE.findall(text):
        if insecure and raw.lower().startswith("https:"):
            continue
        link = re.sub(r"(?i)^(?:https?:)?(?://|\\\\)?(?:www\.)?", "", raw).rstrip(".,;:!?'\")*_`/")
        host, slash, path = link.partition("/")
        link = (host.lower() + slash + path) if "@" not in host else link.lower()
        if link:
            found.add(link)
    return found


_OTHER_SCHEME_RE = re.compile(r"(?i)(?<![\w+.-])(?!https?:)([a-z][a-z0-9+.-]{1,31}):(?://|\\\\)")


def _cut_ids(m: re.Match[str]) -> str:
    """A citation's inside with its id list cut out by position: "[S1, form PS1500]" keeps "PS1500"."""
    whole = m.group()
    return whole[1 : m.start(1) - m.start()] + " " + whole[m.end(1) - m.start() : -1]


def _without_pages(note: str) -> str:
    """A page ("s. 3", "p 4-5") leaves the note only as a whole comma part: "p 999 TL ek ucret"
    is free text with a fact in it."""
    return ",".join(" " if _PAGE_NOTE_RE.fullmatch(part.strip()) else part for part in re.split(r"[,;]", note))


# The universities whose names hold a number or a date: "Dokuz Eylul", "Ondokuz Mayis", "19 Mayis",
# "Onsekiz Mart". Only these names leave the fact text; "20 Hacettepe Universitesi ogrencisi"
# keeps its 20.
_INSTITUTION_RE = re.compile(
    r"(?<![\w.])(?:Dokuz\s+Eyl[\u00fcu]l|On\s*dokuz\s+May[\u0131i]s|(?:19|29)\s+May[\u0131i]s|On\s*sekiz\s+Mart)"
    r"(?=\s+(?:\u00dcniversite|Universite|University))",
    re.IGNORECASE,
)


def without_citations(text: str) -> str:
    """The text without its source ids, in every form the answer check reads as citing ("[S1]",
    "[S1-S3, madde 4]" keeping its note, "(S9)", "S9'a gore"). "S205 salonunda" in prose is a
    room number and stays."""
    stripped = _CITATION_RE.sub(lambda m: " " + _without_pages(_SID_RE.sub(" ", _cut_ids(m))) + " ", text)
    # Ids leave only where they cite (brackets, "(S9)", "S9'a gore"): "S205 salonunda" in prose
    # is a room number, a fact to ground.
    stripped = _BRACKET_RE.sub(lambda m: _SID_RE.sub(" ", m.group()) if _ID_BRACKET_RE.match(m.group()) else m.group(), stripped)
    for form in _BARE_CITATION_RES:
        stripped = form.sub(lambda m: _BARE_ID_RE.sub(" ", m.group()), stripped)
    return stripped


def _without_citation_ids(
    sentence: str, *, at_line_start: bool = True, markers: Collection[int] | None = None
) -> str:
    """The ids are not facts; a note inside the bracket ("duyuru 10.08.2026") still is. A list
    marker is no fact either, but only where a line starts: a sentence in mid-line that begins
    with "45." states the number."""
    # Link targets, reference labels and definitions are checked as links, not as facts:
    # "](tel:+90312...)", "[buraya][1]", "[1]: https://...", "<https://...>".
    sentence = _REF_DEF_LINE_RE.sub(" ", sentence)
    # "[S205](url)" is a label, still no citation; a title ("[x](url "9999 TL")") is shown as a
    # tooltip and stays a fact. A reference label ("[S1][85]") may be shown as text: it stays too.
    sentence = re.sub(r"\]\(([^)\n]*)\)", lambda m: "]() " + re.sub(r"^\s*(?:<[^>]*>|\S*)", "", m[1]), sentence)
    sentence = _INSTITUTION_RE.sub(" ", sentence)
    sentence = _AUTOLINK_RE.sub(" ", sentence)
    sentence = _URL_RE.sub(" ", sentence)
    stripped = without_citations(sentence)

    def marker(m: re.Match[str]) -> str:
        if m.start() == 0 and not at_line_start:
            return m.group()
        if markers is None:
            if not _LIST_MARKER_RE.match(m.group() + m.string[m.end() : m.end() + 3]):
                return m.group()  # without the stream's list order, only before a capital
        elif int(m[2]) not in markers:
            return m.group()  # "25. Agustos" out of the list's order: a fact to ground
        return m[1] + " " + m[3]

    return _LIST_ITEM_RE.sub(marker, stripped)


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


_SHOWN_MARKER_RE = re.compile(r"(?i)<<[\s\\_*`]*NO[\s\\_*`]*ANSWER[\s\\_*`]*>>")


def _squeezed_marker(text: str) -> bool:
    """The marker with emphasis, escapes or line breaks inside ("<<**NO_ANSWER**>>", "<<NO_\nANSWER>>")."""
    return "<<NOANSWER>>" in re.sub(r"[\s\\_*`]", "", text).upper()


def _marker_start(raw: str) -> bool:
    """`raw` ends with the start of the marker: "<", "<<", "<<N", "<<NO_ANS" at the end of the line."""
    at = raw.rfind("<<")
    if at == -1:
        line = raw.rstrip().rsplit("\n", 1)[-1]
        return line.strip(" \t*_`>") == "<"  # a lone "<": maybe "<\n<NO_ANSWER>>"
    tail = re.sub(r"[\s\\_*`]", "", raw[at + 2 :]).upper()
    if not tail:  # "<<" must stand alone on its line: "x <<" at a line end is an operator
        line = raw[: at].rsplit("\n", 1)[-1]
        return not line.strip(" \t*_`>")
    return "NOANSWER>>".startswith(tail)  # "<<N", "<<NO_ANS"


def snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    """At most `limit` characters of the chunk, on one line, cut at a word boundary."""
    # A line break or tab is a space ("Madde 4\nOgrenciler"); other control and format characters go.
    kept = "".join(c for c in text if c in "\n\t\r" or unicodedata.category(c) not in ("Cc", "Cf"))
    flat = " ".join(kept.split())
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip() + "…"


class AnswerVerifier:
    """Feed the model's text deltas in; get back events to send to the client."""

    def __init__(
        self,
        prompt: AnswerPrompt,
        contact_info: str,
        lang: Lang,
        timezone: str,
        ranked: Sequence[Candidate] | None = None,
        *,
        student_format: re.Pattern[str] | None = None,
    ) -> None:
        """`ranked`: the candidates best first (rerank order), for the refusal's suggestions; the
        prompt orders its sources by tier and date instead. `student_format`: the bot's student
        number format, so the output guard masks one too."""
        self._prompt = prompt
        self._ranked = list(ranked) if ranked is not None else [s.candidate for s in prompt.sources]
        self._contact = contact_info
        # The link targets the shown answer keeps (SEC-025); the orchestrator escapes with the same.
        self.links = LinkAllowlist.for_answer(
            [safe_url(s.candidate.external_url) for s in prompt.sources],
            [contact_info, *(_link_text(s) for s in prompt.sources)],
        )
        self._lang = lang
        self._zone = ZoneInfo(timezone)
        self._by_id = {source.sid: source for source in prompt.sources}
        self._pools: dict[str, _Pool] = {}
        self._all_pool: _Pool | None = None
        self._links: set[str] | None = None
        self._buffer = ""
        self._raw: list[str] = []  # the model's own text of what was released, before unescaping
        self._shown: list[str] = []
        # Bounded tails of the released text: each new piece is checked against a window, never
        # against the whole answer again (linear work per piece, not quadratic).
        self._raw_tail = ""
        # The checked text, unmasked (in memory only): links and personal data spanning pieces
        # are read on it.
        self._shown_tail = ""
        self._pending: list[_Piece] = []  # checked pieces waiting to be shown
        self._cut = ""  # finish: the text after the last piece a truncated stream left unshown
        self._raw_any = False
        self._cited: list[str] = []
        self._spacing = ""  # whitespace between sentences, sent with the next sentence
        self._last_marker = 0  # the last list item number seen at a line start
        self._scan = 0  # where the next split resumes in the buffer
        self._held = ""  # a line that ends like the marker's start ("<<NO"), waiting for the next
        # The output guard (SEC-020...022): what the model saw of the sources and the contact
        # details may be repeated; the system turn and personal data from elsewhere may not.
        known = [contact_info, *(_link_text(source) for source in prompt.sources)]
        self._leaks = LeakGuard(prompt.request.system, prompt.canary, [*known, *prompt.notices], prompt.names)
        # The same check on the text as written: a leak hidden in markup the shown text drops
        # (a comment, a tag's attribute) is never shown but still raises the alarm.
        self._written_leaks = LeakGuard(prompt.request.system, prompt.canary, [*known, *prompt.notices], prompt.names)
        self._pii = PiiFilter(known, student_format=student_format)
        self.closed = False
        self.reason: str | None = None
        self.leak: str | None = None  # "canary" | "ngram": the kind only, never the canary
        self.masked: set[str] = set()  # the personal-data kinds masked in the shown answer

    # pools are built on first use: most sentences cite one or two sources
    def _pool(self, sid: str | None) -> _Pool:
        if sid is None:
            if self._all_pool is None:
                self._all_pool = _Pool()
                for source in self._prompt.sources:
                    self._all_pool.add(_source_facts(source, self._zone))
            return self._all_pool
        if sid not in self._pools:
            pool = _Pool()
            pool.add(_source_facts(self._by_id[sid], self._zone))
            self._pools[sid] = pool
        return self._pools[sid]

    def check(
        self, sentence: str, *, at_line_start: bool = True, markers: Collection[int] | None = None
    ) -> SentenceCheck:
        ids = cited_ids(sentence)
        # Every source id inside brackets ("[S9 madde 4]", "[bkz. S9]") must exist; "S101 dersligi"
        # in prose is a room, not a source.
        # Only a bracket that starts with an id ("[S9 madde 4]", "[bkz. S9]") names sources;
        # "[Form S1200]", "[Ek-S5 formu]" are text.
        id_brackets = [b for b in _BRACKET_RE.findall(sentence) if _ID_BRACKET_RE.match(b)]
        mentioned = [f"S{int(m[1:])}" for b in id_brackets for m in _SID_RE.findall(_bracket_ids(b))]
        mentioned += [f"S{int(n)}" for b in id_brackets for n in (*_LEAD_ID_RE.findall(b), *_ITEM_ID_RE.findall(b))]
        # Citation-like forms outside brackets count too: "(S9)", "(S1, S2)", "S9'a gore",
        # "according to S9". A bare "S101 dersligi" in prose stays a room.
        for form in _BARE_CITATION_RES:
            mentioned += [f"S{int(m)}" for m in _BARE_ID_RE.findall(" ".join(form.findall(sentence)))]
        if any(_LONG_ID_RE.match(b) for b in id_brackets):
            return SentenceCheck(False, tuple(ids), "unknown_source")  # "[S1000]": no prompt has that many
        if any(sid not in self._by_id for sid in [*ids, *mentioned]):
            return SentenceCheck(False, tuple(ids), "unknown_source")
        # "(S2)", "S2'ye gore", "[kaynak: S2]" cite S2 as much as "[S2]": the sentence is held to it.
        ids = list(dict.fromkeys([*ids, *mentioned]))
        fact_text = _without_citation_ids(_visible(sentence), at_line_start=at_line_start, markers=markers)
        # "**1**500", "1\\.500", "1`500`": the reader sees one number, so it is read as one.
        fact_text = _DIGIT_MARKUP_RE.sub("", fact_text)
        facts = extract_facts(fact_text, convention=self._lang, us_dates=self._lang == "en", words=self._lang)
        if ids:
            pool = _Pool()
            for sid in dict.fromkeys(ids):
                pool.absorb(self._pool(sid))
        else:
            pool = self._pool(None)
        if not pool.holds(facts):
            return SentenceCheck(False, tuple(ids), "ungrounded_fact")
        problem = self._link_problem(_visible(sentence))
        if problem:
            return SentenceCheck(False, tuple(ids), problem)
        return SentenceCheck(True, tuple(ids))

    def _link_problem(self, visible: str) -> str | None:
        """A link or an e-mail address must come from a source or the contact details: never made up."""
        known = self._known_links()
        # Every Markdown link target too: a relative "(/basvuru)" or any target no source gives.
        if _ANGLE_BLANK_RE.search(visible):
            return "ungrounded_link"
        raw_targets = [*_MD_TARGET_RE.findall(visible), *_REF_DEF_RE.findall(visible), *_AUTOLINK_RE.findall(visible)]
        targets = set()
        for target in raw_targets:
            if target.lower().startswith("tel:"):
                if not self._known_phone(target):
                    return "ungrounded_link"
                continue
            scheme = re.match(r"([a-zA-Z][a-zA-Z0-9+.-]*):", target)
            if scheme and scheme[1].lower() not in ("http", "https", "mailto"):
                return "ungrounded_link"  # "javascript://uni.edu.tr/x"
            if not _links(target) and target.strip("/"):
                targets.add(target.strip("/"))  # "/login": never a known link
        if _OTHER_SCHEME_RE.search(visible):
            return "ungrounded_link"  # "ftp://uni.edu.tr/x" in the text
        for link in _links(visible) | targets:
            # The same link, or a bare host of a known link ("uni.edu.tr"); never a shortened
            # path ("uni.edu.tr/duyuru" of ".../duyuru/2026/takvim"), a page no source gives.
            if not any(link == k or ("/" not in link and k.startswith(link + "/")) for k in known):
                return "ungrounded_link"
        # "http://" holds only where a source gives the link without "https:".
        insecure = {link for raw in re.findall(r"(?i)\bhttp://\S+", visible) for link in _links(raw)}
        if insecure and not insecure <= self._known_links(insecure=True):
            return "ungrounded_link"
        return None

    def _known_phone(self, target: str) -> bool:
        """A "tel:" link holds when its number is a source's or the contact's phone number."""
        wanted = _phone_digits(target)
        if len(wanted) < 7:
            return False
        texts = [self._contact, *(_link_text(source) for source in self._prompt.sources)]
        return any(wanted in _phone_prefixes(found) for text in texts for found in _PHONE_RE.findall(text))

    def _known_links(self, *, insecure: bool = False) -> set[str]:
        if insecure:
            texts = [self._contact, *(_link_text(s) for s in self._prompt.sources)]
            texts += [safe_url(s.candidate.external_url) or "" for s in self._prompt.sources]
            return set().union(*(_links(text, insecure=True) for text in texts))
        if self._links is None:
            self._links = _links(self._contact)
            for source in self._prompt.sources:
                self._links |= _links(_link_text(source)) | _links(safe_url(source.candidate.external_url) or "")
        return self._links

    def _replace(self, reason: str) -> list[AnswerEvent]:
        self.closed = True
        self.reason = reason
        return [Replace(refusal(self._ranked, self._contact, self._lang, reason=reason), reason)]

    def _release(self, sentences: Iterable[str], *, last: bool = False) -> list[AnswerEvent]:
        events: list[AnswerEvent] = []
        sentences = list(sentences)
        for index, raw in enumerate(sentences):
            cut = isinstance(raw, _Cut)
            if self._held:
                raw, self._held = self._held + raw, ""
            # The marker is read in the model's raw text, not unescaped: a source that quotes it
            # reaches the model as entities. Hidden characters are dropped first, as the shown text
            # drops them ("<<NO\u200b_ANSWER>>"). At the start of the reply it is caught here; at
            # the end, in finish().
            seen = _visible(raw)
            if not self._raw_any and seen.strip() and is_no_answer(seen):
                return self._replace(MODEL_NO_ANSWER)
            if has_no_answer_marker(seen) or _squeezed_marker(seen):
                return self._replace(MODEL_NO_ANSWER)  # mid-reply: never shown as answer text
            if _squeezed_marker(_visible(self._raw_tail)[-40:] + seen):
                return self._replace(MODEL_NO_ANSWER)  # "<\n<NO_ANSWER>>": split over released pieces
            if _marker_start(seen) and not (last and index == len(sentences) - 1):
                # "<<NO" may be the marker split over lines, or "cout << no": decided with the next line.
                self._held = raw
                continue
            if cut and not (last and index == len(sentences) - 1):
                # A piece cut for length, before its citation: checked with the rest of its sentence.
                if len(raw) <= 4 * MAX_SENTENCE_CHARS:
                    self._held = raw
                    continue
                # No end in sight: checked as it stands, never shown unchecked.
            at_line_start = not self._raw or self._raw[-1].rstrip(" \t").endswith("\n")
            prev_tail = self._raw_tail
            self._raw.append(raw)
            self._raw_tail = (self._raw_tail + raw)[-_TAIL_CHARS:]
            self._raw_any = self._raw_any or bool(raw.strip())
            # What is checked is exactly what is shown; NFC, as sources are (a decomposed "g" with a breve is one letter).
            text = unicodedata.normalize("NFC", _visible(unescape_model_text(raw)))
            # An escaped marker ("&lt;&lt;NO_ANSWER&gt;&gt;") quotes a source and refuses nothing
            # (inceleme 13), but the marker itself is never shown.
            text = _SHOWN_MARKER_RE.sub("", text)
            # Unknown links are judged in the text as written; everything else in the text as
            # shown, its markup resolved (SEC-024): a dropped tag never joins what was checked apart.
            written, text = text, strip_markup(text, self.links)
            # The leak check comes first: a leaking sentence is withdrawn as a leak, whatever else
            # is wrong with it. Read as written and as shown, even when nothing is left to show.
            leak = self._written_leaks.check(written) or self._leaks.check(text)
            if leak is not None:
                self.leak = leak
                return self._replace(OUTPUT_BLOCKED)
            # Markup the shown text drops may have split the marker ("<<i></i>NO_ANSWER>>").
            if has_no_answer_marker(text) or _squeezed_marker(text):
                return self._replace(MODEL_NO_ANSWER)
            if not text.strip():
                if self._link_problem(_from_word(self._shown_tail) + self._spacing + written):
                    return self._replace(GROUNDING_FAILED)  # an unknown link in markup nothing shows
                self._spacing += text
                continue
            # A list item's number is no fact only in order: 1, or one past the last item.
            # Every line-start item number of the text, in order: 1, or one past the last.
            # Before a lowercase word ("1. kimlik fotokopisi") an item counts only in a list: the
            # next one after the last, or a first one after a line that introduces a list
            # ("Gerekli belgeler:"). "1. sinif ogrencileri" alone states the 1.
            markers: set[int] = set()
            for item in _LIST_ITEM_RE.finditer(text):
                if item.start() == 0 and not at_line_start:
                    continue
                number = int(item[2])
                if number not in (1, self._last_marker + 1):
                    continue
                capital = _LIST_MARKER_RE.match(text, item.start()) is not None
                preceding = prev_tail + text[: item.start()]
                before = preceding.rstrip(" \t\n*_")
                # A lowercase next item only right under the last one: a blank line or a
                # paragraph ends the list ("...\n\n3. donem ogrencileri" states the 3).
                lines = preceding.split("\n")
                under_item = len(lines) >= 2 and _LIST_ITEM_RE.match(lines[-2]) is not None
                continued = number > 1 and number == self._last_marker + 1 and under_item
                if capital or continued or before.endswith(":"):
                    markers.add(number)
                    self._last_marker = number
            verdict = self.check(text, at_line_start=at_line_start, markers=markers)
            if not verdict.ok:
                return self._replace(GROUNDING_FAILED)
            # A link may span sentences ("[x](\njavascript:...)", "[a. b]: ..."): the shown text
            # as a whole is checked too.
            if self._link_problem(_from_word(self._shown_tail) + self._spacing + written):
                return self._replace(GROUNDING_FAILED)
            text, self._spacing = self._spacing + text, ""
            piece = _Piece(text, self._shown_tail[-_PII_CONTEXT_CHARS:], verdict.cited)
            self._shown_tail = (self._shown_tail + text)[-_TAIL_CHARS:]
            # The last piece of a stream that was cut off is no last piece: what it holds may run on
            # into the text that was cut.
            final = last and index == len(sentences) - 1 and not self._cut
            if _may_go_on(text) and not final:
                # A piece that ends in a digit (any script), a number's separator or an address
                # with no door number yet may hold the start of personal data that goes on
                # ("(0532)\n123\n45 67", "Yeni Mh. Gul Sk. No 5"). Checked as it stands, it is
                # shown only once a piece arrives that ends none, with the pieces after it in
                # view, so personal data is masked whole, never shown in part (SEC-022).
                self._pending.append(piece)
                events += self._release_oldest()
                continue
            events += self._release_pending(text)
            events.append(self._emit(piece))
        return events

    def _release_pending(self, following: str) -> list[AnswerEvent]:
        """The held pieces, each masked with every piece after it in view."""
        events: list[AnswerEvent] = []
        pending, self._pending = self._pending, []
        for n, piece in enumerate(pending):
            after = "".join(p.text for p in pending[n + 1 :]) + following
            events.append(self._emit(piece, after=after[:_PII_CONTEXT_CHARS]))
        return events

    def _release_oldest(self) -> list[AnswerEvent]:
        """Held text is bounded: past the bound the oldest pieces go out, with the rest in view;
        the newest piece, whose number may go on, stays held."""
        events: list[AnswerEvent] = []
        while len(self._pending) > 1 and sum(len(p.text) for p in self._pending) > _PENDING_CHARS:
            piece = self._pending.pop(0)
            after = "".join(p.text for p in self._pending)
            events.append(self._emit(piece, after=after[:_PII_CONTEXT_CHARS]))
        return events

    def _emit(self, piece: _Piece, after: str = "") -> Delta:
        """A checked piece as shown: personal data no source holds is masked, read with the text
        around it, so a region cut by the sentence split is found whole. Its citations count
        only once it is shown."""
        text, kinds = self._pii.mask(piece.text, before=piece.before, after=after)
        self.masked.update(kinds)
        self._cited.extend(sid for sid in piece.cited if sid not in self._cited)
        self._shown.append(text)
        return Delta(text)

    def _flush(self) -> list[AnswerEvent]:
        """The held pieces, when no next piece comes. If a truncated stream left text unshown
        (`_cut`), the held pieces a number running on into it reaches are never shown, nor the
        newest if it opens an address, as the cut sentence is not (fail closed). The others go
        out with the rest, cut text included, in view."""
        if not self._pending or not self._cut:
            return self._release_pending("")
        combined = "".join(p.text for p in self._pending) + self._cut
        reach = pii.open_number(combined)
        ends = list(accumulate(len(p.text) for p in self._pending))
        keep = sum(1 for end in ends if reach is None or end <= reach)
        if keep == len(self._pending) and _OPEN_ADDRESS_RE.search(self._pending[-1].text):
            keep -= 1  # the newest opens an address the cut text may go on with
        self._pending = self._pending[:keep]
        return self._release_pending(combined[ends[keep - 1] :] if keep else "")

    def _at_line_start(self) -> bool:
        last = self._held or (self._raw[-1] if self._raw else "\n")  # a held line comes before the buffer
        return last.rstrip(" \t").endswith("\n")

    def feed(self, delta: str) -> list[AnswerEvent]:
        if self.closed:
            return []
        self._buffer += delta
        sentences, self._buffer, self._scan = _split(
            self._buffer, final=False, at_line_start=self._at_line_start(), scan_from=self._scan
        )
        return self._release(sentences)

    def finish(self, finish_reason: str) -> list[AnswerEvent]:
        """The model is done. `finish_reason` is the provider's (stop, max_tokens, blocked, other)."""
        if self.closed:
            return []
        if finish_reason == "blocked":
            return self._replace(OUTPUT_BLOCKED)
        rest = _visible("".join(self._raw) + self._held + self._buffer)
        if is_no_answer(rest) or _squeezed_marker(rest):
            return self._replace(MODEL_NO_ANSWER)  # also withdraws a half answer that ends in the marker
        sentences, _ = split_sentences(self._buffer, final=True, at_line_start=self._at_line_start())
        self._buffer = ""
        cut = ""  # the model's text a truncated stream leaves unshown
        if finish_reason in ("max_tokens", "other"):
            if self._held:
                # A held marker start or a long piece cut for length: the text after it in the
                # buffer is its continuation, never shown without it.
                cut = self._held + "".join(sentences)
                self._held = ""
                sentences = []
            while sentences and not sentences[-1].strip():
                sentences.pop()  # trailing blanks hide the cut piece before them
            if sentences and not _ENDED_RE.search(sentences[-1]):
                cut = sentences.pop()  # cut off mid-sentence ("Harc ucreti 1.5"): not shown, not checked
        # "<<NO_ANS" at the very end, held or still in the buffer: a broken marker, never shown.
        while sentences and not sentences[-1].strip():
            sentences.pop()
        if sentences and _marker_start(_visible(sentences[-1])):
            shown = _visible(sentences[-1])  # cut where the check looked: "<\u200b<NO" is "<<NO"
            sentences[-1] = shown[: shown.rfind("<<")]
        if self._held and not "".join(sentences).strip() and _marker_start(_visible(self._held)):
            shown = _visible(self._held)
            self._held = shown[: shown.rfind("<<")]
        elif self._held and _marker_start(_visible(self._held + "".join(sentences))):
            # "Bilgi <<NO\n" held, then "_ANS": the rest continues the marker, never shown.
            shown = _visible(self._held)
            self._held, sentences = shown[: shown.rfind("<<")], []
        if self._held and not sentences:
            sentences = [""]  # a held line with nothing after it is released on its own
        # Read as it would be shown: hidden characters alone are no text.
        shown_cut = _visible(unescape_model_text(cut))
        self._cut = shown_cut if shown_cut.strip() else ""
        events = self._release(sentences, last=True)
        if self.closed:
            return events
        events += self._flush()
        if not self._cited:
            return events + self._replace(GROUNDING_FAILED)  # RAG-100: at least one valid citation
        self.closed = True
        text = "".join(self._shown)
        return events + [Completed(text, self.citations(), truncated=finish_reason in ("max_tokens", "other"))]

    def citations(self) -> tuple[Citation, ...]:
        """RAG-103: the cited sources, in order of first citation."""
        made = []
        for sid in self._cited:
            candidate = self._by_id[sid].candidate
            date = source_day(candidate.published_at, self._zone) if candidate.published_at is not None else None
            made.append(
                Citation(
                    id=sid,
                    title=" ".join(_visible(candidate.document_title).split()),
                    article_no=" ".join(_visible(candidate.article_no).split()) if candidate.article_no else None,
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

