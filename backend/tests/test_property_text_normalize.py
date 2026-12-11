# covers: ING-024, ING-037, RAG-010, CON-031
"""Property tests: normalization and folding are idempotent, leave no hidden characters,
folding keeps length and turns Turkish text into ASCII, and visible clean text survives."""

from __future__ import annotations

import unicodedata

from hypothesis import assume, example, given
from hypothesis import strategies as st

from app.services.text.normalize import REMOVED_CODE_POINTS, fold, lower_tr, normalize_text, upper_tr

TURKISH_LETTERS = "abcçdefgğhıijklmnoöprsştuüvyzâîûABCÇDEFGĞHIİJKLMNOÖPRSŞTUÜVYZÂÎÛ"
DIGITS_AND_PUNCTUATION = "0123456789 .,;:!?'\"()[]-/%&\n\t"
TURKISH_SPECIALS = set("çğıöşüâîûÇĞIİÖŞÜÂÎÛ") - {"I"}

# Any code point, surrogates included, with hidden characters and combining marks drawn often.
HIDDEN = st.sampled_from(sorted(REMOVED_CODE_POINTS)).map(chr)
COMBINING = st.sampled_from([0x300, 0x301, 0x302, 0x306, 0x307, 0x308, 0x323, 0x327]).map(chr)
ANY_CHAR = st.one_of(st.characters(codec=None, exclude_categories=()), HIDDEN, COMBINING, st.sampled_from(TURKISH_LETTERS))
ANY_TEXT = st.lists(ANY_CHAR, max_size=60).map("".join)
TURKISH_TEXT = st.text(alphabet=TURKISH_LETTERS + DIGITS_AND_PUNCTUATION, max_size=80)


@given(ANY_TEXT)
@example("a" + chr(0x200B) + chr(0x301))
@example("I" + chr(0x307))
@example("\r\n\r")
@example("i" + chr(0x307) * 2 + chr(0x308))
@example("i" + chr(0x323) + chr(0x307))
def test_normalize_is_idempotent_and_leaves_nothing_hidden(text: str) -> None:
    once = normalize_text(text)
    assert normalize_text(once) == once
    assert unicodedata.is_normalized("NFC", once)
    assert "\r" not in once
    assert not any(ord(c) in REMOVED_CODE_POINTS for c in once)
    once.encode("utf-8")  # no lone surrogate survives


CHANGED_BY_NORMALIZE = REMOVED_CODE_POINTS | {0x0B, 0x0C, 0x0D, 0x85, 0x2028, 0x2029}


@given(ANY_TEXT)
@example("a" + chr(0x2028) + "b" + chr(0x2029))
def test_clean_visible_text_survives_unchanged(text: str) -> None:
    visible = "".join(c for c in text if ord(c) not in CHANGED_BY_NORMALIZE)
    visible = unicodedata.normalize("NFC", visible.replace("i" + chr(0x307), "i"))
    assume("i" + chr(0x307) not in visible)
    assert normalize_text(visible) == visible


@given(ANY_TEXT)
def test_fold_is_idempotent_and_keeps_length(text: str) -> None:
    clean = normalize_text(text)
    folded = fold(clean)
    assert len(folded) == len(clean)
    assert fold(folded) == folded
    assert not TURKISH_SPECIALS & set(folded)


@given(ANY_TEXT)
def test_lower_tr_keeps_length(text: str) -> None:
    assert len(lower_tr(text)) == len(text)


@given(TURKISH_TEXT)
@example("İIıi")
def test_folded_turkish_text_is_ascii_and_case_blind(text: str) -> None:
    folded = fold(normalize_text(text))
    assert folded.isascii()
    assert folded == fold(normalize_text(upper_tr(text)))
    assert folded == fold(normalize_text(lower_tr(text)))
