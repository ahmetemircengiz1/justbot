"""Question preparation: length, normalization, language and search terms (RAG-010, RAG-011).

The question is cleaned with the same function as documents (ING-024), so a
hidden character or a decomposed letter cannot split a word on one side only.
Search terms are the folded words only: punctuation, quotes and operator words
are dropped, so a question can never act as text search syntax.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.errors import ProblemError
from app.services.text.normalize import fold, normalize_text

Language = Literal["tr", "en"]

MAX_QUESTION_CHARS = 1000
MAX_TERMS = 32
RAW_QUESTION_CHARS = 4 * MAX_QUESTION_CHARS  # invisible characters the normalizer removes
# A word as Postgres' parser keeps it whole: an email address, a host ("sdu.edu.tr"), digits
# joined by dots ("2.50", "15.09.2025"), or letters and digits. Never "-", quotes or spaces.
WORD = re.compile(r"[^\W_]+(?:\.[^\W_]+)*@[^\W_]+(?:\.[^\W_]+)+|[^\W_]+(?:\.[^\W_]+)+|[^\W_]+")
_DOTTED_NUMBER = re.compile(r"\d+(?:\.\d+)*")
_TURKISH_LETTERS = frozenset("çğıöşüÇĞİÖŞÜ")
# Folded, so they match with or without Turkish letters.
_TR_WORDS = frozenset(
    "ne nasil nedir neden niye mi mu mudur midir ve ile icin bu bir hangi nerede nereye kac zaman"
    " kim var yok olur olarak gibi daha en ya da de da ben benim".split()
)
_EN_WORDS = frozenset(
    # Not "a", "an", "on", "at", "is", "can", "i": Turkish words or suffixes once folded ("on" = ten).
    "the what how when where why which who are was do does could should my me to of for"
    " and or in with about there please need have has will this that you your get apply open".split()
)
STOPWORDS = _TR_WORDS | _EN_WORDS
# The only word websearch_to_tsquery reads as an operator ("and"/"not" are plain words, and
# "not" is Turkish for a grade); the leading "-" goes with the punctuation.
_OPERATOR_WORDS = frozenset({"or"})


@dataclass(frozen=True)
class PreparedQuery:
    text: str  # normalized question, as the user wrote it
    folded: str
    terms: tuple[str, ...]  # folded words, in order, without duplicates or operator words
    words: tuple[str, ...]  # the same words as typed (the stemmed arm; Postgres lowercases them as it did `tsv`)
    language: Language


def prepare_query(question: str, *, default_language: Language = "tr") -> PreparedQuery:
    # Far over the limit: refused before any per-character work (a 5 MB body costs nothing).
    if len(question) > RAW_QUESTION_CHARS:
        raise ProblemError(422, "question_too_long")
    text = normalize_text(question).strip()
    if not text:
        raise ProblemError(422, "question_empty")
    if len(text) > MAX_QUESTION_CHARS:
        raise ProblemError(422, "question_too_long")
    folded = fold(text)
    terms = _words(folded)
    words = _words(text)
    return PreparedQuery(text, folded, terms, words, detect_language(text, terms, default_language))


def _words(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(w for w in WORD.findall(text) if fold(w) not in _OPERATOR_WORDS))[:MAX_TERMS]


def is_number(term: str) -> bool:
    """Digits, or digits joined by dots: a date or an amount, never a typo."""
    return _DOTTED_NUMBER.fullmatch(term) is not None


def detect_language(text: str, terms: tuple[str, ...], default: Language) -> Language:
    """Votes: common words of each language, and for Turkish every word with a Turkish letter
    except capitalised ones inside the sentence (a proper name in an English
    question). A tie keeps the default."""
    words = WORD.findall(text)
    lettered = sum(
        1
        for i, w in enumerate(words)
        if any(ch in _TURKISH_LETTERS for ch in w) and (i == 0 or not w[0].isupper())
    )
    tr = lettered + sum(1 for t in terms if t in _TR_WORDS)
    en = sum(1 for t in terms if t in _EN_WORDS)
    if tr > en:
        return "tr"
    if en > tr:
        return "en"
    return default
