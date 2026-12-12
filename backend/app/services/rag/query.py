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
# A word, or digits joined by dots ("2.50", "15.09.2025"), which Postgres keeps as one lexeme.
WORD = re.compile(r"\d+(?:\.\d+)+|[^\W_]+")
_TURKISH_LETTERS = frozenset("çğıöşüÇĞİÖŞÜ")
# Folded, so they match with or without Turkish letters.
_TR_WORDS = frozenset(
    "ne nasil nedir neden niye mi mu mudur midir ve ile icin bu bir hangi nerede nereye kac zaman"
    " kim var yok olur olarak gibi daha en ya da de da ben benim".split()
)
_EN_WORDS = frozenset(
    # Not "a", "an", "on", "at", "is", "can", "i": Turkish words or suffixes once folded ("on" = ten).
    "the what how when where why which who are was do does could should my me to of for"
    " and or in with about".split()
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


def detect_language(text: str, terms: tuple[str, ...], default: Language) -> Language:
    """Turkish letters decide; otherwise common words of each language; a tie keeps the default."""
    if any(ch in _TURKISH_LETTERS for ch in text):
        return "tr"
    tr = sum(1 for t in terms if t in _TR_WORDS)
    en = sum(1 for t in terms if t in _EN_WORDS)
    if tr > en:
        return "tr"
    if en > tr:
        return "en"
    return default
