"""Question preparation: length, normalization and language (RAG-010, RAG-011).

The question is cleaned with the same function as documents (ING-024), so a
hidden character or a decomposed letter cannot split a word on one side only.
The text arms do not split the question here: Postgres does, with the parser
that split the passages (see `retrieval.py`).

Precondition (SEC-030, RAG-012): the question given here is already masked. The
search sends `text` to the embedding provider; the orchestrator (#68) masks
before preparing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.errors import ProblemError
from app.services.text.normalize import fold, normalize_text

Language = Literal["tr", "en"]

MAX_QUESTION_CHARS = 1000
RAW_QUESTION_CHARS = 4 * MAX_QUESTION_CHARS  # invisible characters the normalizer removes
# Words for language detection.
WORD = re.compile(r"[^\W_]+")
# A lexeme that is a number, a signed number ("-2025" of "2024-2025") or a dotted number.
_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)*")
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
# English words that are Turkish once folded ("is" = work with its letter, "on" = ten): no vote for English, and
# dropped from search only when the question is English.
_EN_AMBIGUOUS = frozenset("a an on at is can i".split())


def stopwords_for(language: str) -> frozenset[str]:
    """Question words dropped from text search for a question in `language`."""
    return STOPWORDS | _EN_AMBIGUOUS if language == "en" else STOPWORDS


@dataclass(frozen=True)
class PreparedQuery:
    text: str  # normalized question, as the user wrote it
    folded: str
    terms: tuple[str, ...]  # folded words, in order, without duplicates (language detection)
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
    terms = tuple(dict.fromkeys(WORD.findall(folded)))
    return PreparedQuery(text, folded, terms, detect_language(text, terms, default_language))


def is_number(term: str) -> bool:
    """A date, an amount or a year, never a typo."""
    return _NUMBER.fullmatch(term) is not None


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
