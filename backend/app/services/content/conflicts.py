"""Facts two passages may disagree on (ING-060): dates, amounts, percentages, durations and counts.

Deterministic, no LLM. A fact is a value with the topic it is about: the nearest topic word in the
same sentence ("basvuru", "son gun", "harc"... once folded). Two passages conflict on a topic when each states
exactly one value of a kind for it and the values differ. A passage that gives several values for a
topic (a table of deadlines) is not compared on it: which one would differ is not knowable.

Every pattern is a fixed regular expression without nested repetition, applied to bounded text.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

MAX_TEXT = 20_000
KINDS = ("date", "amount", "percent", "duration", "count")
MAX_CONTEXT_DISTANCE = 120  # characters between a topic word and its value

# Topic words, folded (lower case, Turkish letters to ASCII); the key is what is stored.
TOPICS: dict[str, tuple[str, ...]] = {
    "son_gun": ("son gun", "son basvuru", "son tarih"),
    "basvuru": ("basvuru",),
    "kayit": ("kayit", "kaydi", "kaydin"),
    "harc": ("harc",),
    "ucret": ("ucret", "bedel", "odeme", "odenir", "odenecek"),
    "burs": ("burs",),
    "sinav": ("sinav", "butunleme", "final", "vize"),
    "devam": ("devam",),
    "staj": ("staj",),
    "kontenjan": ("kontenjan",),
    "mezuniyet": ("mezuniyet", "mezun"),
    "itiraz": ("itiraz",),
    "ortalama": ("ortalama", "not ortalamasi", "gano", "agno"),
    "akts": ("akts", "kredi"),
    "ders": ("ders",),
    "donem": ("donem", "yariyil", "akademik takvim"),
}

_MONTHS = {
    "ocak": 1, "subat": 2, "mart": 3, "nisan": 4, "mayis": 5, "haziran": 6, "temmuz": 7, "agustos": 8,
    "eylul": 9, "ekim": 10, "kasim": 11, "aralik": 12,
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}
_DAYS_IN = {"gun": 1, "is gunu": 1, "hafta": 7, "ay": 30, "yil": 365, "day": 1, "week": 7, "month": 30, "year": 365}
_MINUTES_IN = {"saat": 60, "dakika": 1, "hour": 60, "minute": 1}
_COUNT_UNITS = ("akts", "kredi", "puan", "kisi", "ogrenci", "ders", "credits", "points", "students")

_NUMBER = r"\d{1,3}(?:[.\s]\d{3})+(?:,\d{1,2})?|\d{1,9}(?:,\d{1,2})?"
_DATE_NUMERIC = re.compile(r"(?<![\d.,])(\d{1,2})[./](\d{1,2})[./](\d{4})(?![\d.,]*\d)")
_DATE_WORDS = re.compile(r"(?<!\d)(\d{1,2})\s+(" + "|".join(_MONTHS) + r")[a-z]*(?:\s+(\d{4}))?(?!\d)")
_AMOUNT = re.compile(r"(?:(?<![a-z])(?:tl|₺)\s?(" + _NUMBER + r")|(?<![\d.,])(" + _NUMBER + r")\s?(?:tl\b|₺|lira))")
_PERCENT = re.compile(r"(?:%\s?(\d{1,3}(?:,\d{1,2})?)|yuzde\s+(\d{1,3}(?:,\d{1,2})?)|(?<![\d.,])(\d{1,3}(?:,\d{1,2})?)\s?%)")
# Up to three digits: "2026 yili" is a year, not a duration. Turkish endings are listed, so "3 ayri"
# or "2 guncel" is no duration.
_ENDINGS = (
    r"(?:lik|luk|ligi|lugu|dir|dur|tir|tur|den|dan|ten|tan|de|da|te|ta|ler|lar|leri|lari|lerde|larda"
    r"|nin|nun|in|un|nu|yi|yu|u|i|ye|ya|e|a|nde|nda|nden|ndan|ndir|ndur|(?<=u)ne|(?<=u)na"
    r"|une|una|ine|ina|si|su|sine|sina|sinde|sinda|unde|unda|inde|inda)?"
)
_DURATION = re.compile(
    r"(?<![\d.,])(\d{1,3})\s+(is gunu|gun|hafta|ay|yil|saat|dakika|days?|weeks?|months?|years?|hours?|minutes?)"
    + _ENDINGS
    + r"(?![a-z])"
)
_COUNT = re.compile(r"(?<![\d.,])(\d{1,4}(?:,\d{1,2})?)\s+(" + "|".join(_COUNT_UNITS) + r")(?![a-z])")
_SENTENCE = re.compile(r"\n+|(?<=[!?;])\s+|(?<=[a-z)])\.\s+")


@dataclass(frozen=True, order=True)
class Fact:
    kind: str
    topic: str
    value: str  # normalized: equal facts have equal values


@dataclass(frozen=True, order=True)
class Disagreement:
    kind: str
    topic: str
    value_a: str
    value_b: str


def fold(text: str) -> str:
    """Lower case with Turkish letters mapped to ASCII; one character per character, so positions
    in the folded text are positions in the original."""
    lowered = text.replace("İ", "i").replace("I", "ı").lower()
    out = []
    for char in lowered:
        if char == "ı":
            out.append("i")
            continue
        base = unicodedata.normalize("NFKD", char)[:1]
        out.append(base if base.isascii() and len(base) == 1 else char)
    return "".join(out)


def _number(raw: str) -> str | None:
    """A Turkish-written number in one canonical form ("1.500,50" -> "1500.5")."""
    digits = raw.replace(" ", "").replace("\u00a0", "")
    whole, _, fraction = digits.partition(",")
    whole = whole.replace(".", "")
    if not whole.isdigit():
        return None
    value = int(whole) + (int(fraction) / 10 ** len(fraction) if fraction.isdigit() else 0)
    return f"{value:g}" if value != int(value) else str(int(value))


def _date(day: str, month: int, year: str | None) -> str | None:
    try:
        date(int(year) if year else 2000, month, int(day))  # 2000: a leap year, so 29 February passes
    except ValueError:
        return None
    if year is not None and not 1950 <= int(year) <= 2100:
        return None
    return f"{year or '----'}-{month:02d}-{int(day):02d}"


def _values(sentence: str) -> list[tuple[int, str, str]]:
    """(position, kind, value) of every value in a folded sentence."""
    found: list[tuple[int, str, str]] = []
    taken: list[range] = []

    def add(match: re.Match[str], kind: str, value: str | None) -> None:
        if value is None or any(match.start() in span or match.end() - 1 in span for span in taken):
            return
        taken.append(range(match.start(), match.end()))
        found.append((match.start(), kind, value))

    for match in _DATE_NUMERIC.finditer(sentence):
        month = int(match[2])
        add(match, "date", _date(match[1], month, match[3]) if 1 <= month <= 12 else None)
    for match in _DATE_WORDS.finditer(sentence):
        add(match, "date", _date(match[1], _MONTHS[match[2]], match[3]))
    for match in _AMOUNT.finditer(sentence):
        number = _number(match[1] or match[2])
        add(match, "amount", None if number is None else f"{number} TRY")
    for match in _PERCENT.finditer(sentence):
        number = _number(match[1] or match[2] or match[3])
        add(match, "percent", None if number is None else f"{number}%")
    for match in _DURATION.finditer(sentence):
        count, unit = match[1], match[2]
        unit = unit.rstrip("s") if unit.endswith("s") and unit not in ("is gunu",) else unit
        if unit in _MINUTES_IN:
            add(match, "duration", f"{int(count) * _MINUTES_IN[unit]} min")
        elif unit == "is gunu":  # working days: not comparable with calendar days
            add(match, "duration", f"{count} wd")
        else:
            add(match, "duration", f"{int(count) * _DAYS_IN[unit]} d")
    for match in _COUNT.finditer(sentence):
        number = _number(match[1])
        unit = {"credits": "kredi", "points": "puan", "students": "ogrenci"}.get(match[2], match[2])
        add(match, "count", None if number is None else f"{number} {unit}")
    return found


def _topics(sentence: str) -> list[tuple[int, str]]:
    """Topic words at the start of a word; where two overlap ("son basvuru" holds "basvuru"),
    the longer one names the topic, so one phrase gets one topic in every passage."""
    matches = []
    for topic, words in TOPICS.items():
        for word in words:
            start = 0
            while (position := sentence.find(word, start)) >= 0:
                before = sentence[position - 1] if position else " "
                if not before.isalnum():  # the start of a word ("kayit", not "...kayit")
                    matches.append((position, position + len(word), topic))
                start = position + 1
    kept: list[tuple[int, int, str]] = []
    for start, end, topic in sorted(matches, key=lambda m: (m[0] - m[1], m[0])):
        if all(end <= other_start or start >= other_end for other_start, other_end, _ in kept):
            kept.append((start, end, topic))
    return [(start, topic) for start, _, topic in kept]


def facts(text: str) -> frozenset[Fact]:
    """Every value of the text with the topic nearest to it in its sentence; values without a
    topic close enough are left out."""
    folded = fold(text[:MAX_TEXT])
    out: set[Fact] = set()
    for sentence in _SENTENCE.split(folded):
        if not sentence.strip():
            continue
        topics = _topics(sentence)
        if not topics:
            continue
        for position, kind, value in _values(sentence):
            distance, topic = min((abs(position - at), name) for at, name in topics)
            if distance <= MAX_CONTEXT_DISTANCE:
                out.add(Fact(kind, topic, value))
    return frozenset(out)


def _single(found: Iterable[Fact]) -> dict[tuple[str, str], str]:
    """(kind, topic) -> its value, where the passage gives exactly one."""
    values: dict[tuple[str, str], set[str]] = {}
    for fact in found:
        values.setdefault((fact.kind, fact.topic), set()).add(fact.value)
    return {key: next(iter(v)) for key, v in values.items() if len(v) == 1}


def _differ(kind: str, a: str, b: str) -> bool:
    if kind == "date" and ("----" in a or "----" in b):
        return a[5:] != b[5:]  # a date without its year agrees with any year
    if kind == "duration" and a.rsplit(" ", 1)[-1] != b.rsplit(" ", 1)[-1]:
        return False  # working days against calendar days, minutes against days
    return a != b


def disagreements(a: str, b: str) -> list[Disagreement]:
    """What passage `a` and passage `b` state differently, in a fixed order."""
    left, right = _single(facts(a)), _single(facts(b))
    out = [
        Disagreement(kind, topic, left[(kind, topic)], right[(kind, topic)])
        for kind, topic in sorted(left.keys() & right.keys())
        if _differ(kind, left[(kind, topic)], right[(kind, topic)])
    ]
    return out
