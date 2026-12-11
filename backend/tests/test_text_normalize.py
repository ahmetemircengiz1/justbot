# covers: ING-024, ING-037, RAG-010
"""Unit tests for text normalization and Turkish folding."""

from __future__ import annotations

import sys
import unicodedata

import pytest

from app.services.text.normalize import (
    DEFAULT_IGNORABLE_RANGES,
    REMOVED_CODE_POINTS,
    SCANNED_PLANES,
    SPEC_INVISIBLE_RANGES,
    fold,
    is_removed,
    lower_tr,
    normalize_text,
    upper_tr,
)

ALL_CODE_POINTS = range(sys.maxunicode + 1)
TURKISH_LETTERS = "abcçdefgğhıijklmnoöprsştuüvyzâîûABCÇDEFGĞHIİJKLMNOÖPRSŞTUÜVYZÂÎÛ"


def test_every_invisible_character_named_by_the_spec_is_removed() -> None:
    for lo, hi in SPEC_INVISIBLE_RANGES:
        for code in range(lo, hi + 1):
            assert code in REMOVED_CODE_POINTS
            assert normalize_text("a" + chr(code) + "b") == "ab"


@pytest.mark.parametrize(
    "code",
    [
        0x00AD,  # soft hyphen
        0x2060,  # word joiner
        0x2064,  # invisible plus
        0x061C,  # arabic letter mark
        0x180E,  # mongolian vowel separator
        0x034F,  # combining grapheme joiner
        0x3164,  # hangul filler
        0xFE0F,  # variation selector 16
        0xE0001,  # language tag
        0xE0041,  # tag latin capital A (ASCII smuggling)
        0xE007F,  # cancel tag
        0xE0100,  # variation selector 17
        0x2065,  # unassigned, default-ignorable
        0xFFF0,  # unassigned, default-ignorable
        0xE0000,  # unassigned tag block
        0xE0002,  # unassigned tag block
        0xE0FFF,  # end of the reserved ignorable block
        0x0000,  # NUL, which Postgres text cannot hold
        0x001B,  # escape
        0x007F,  # delete
        0xD800,  # lone surrogate
        0xDFFF,
    ],
)
def test_other_hidden_characters_are_removed(code: int) -> None:
    assert normalize_text("a" + chr(code) + "b") == "ab"


def test_tab_and_newline_are_kept() -> None:
    assert normalize_text("a\tb\nc") == "a\tb\nc"


@pytest.mark.parametrize("brk", ["\r\n", "\r", "\x0b", "\x0c", "\x85", chr(0x2028), chr(0x2029)])
def test_line_breaks_become_a_newline(brk: str) -> None:
    assert normalize_text("a" + brk + "b") == "a\nb"


def test_crlf_becomes_one_newline_not_two() -> None:
    assert normalize_text("a\r\n\r\nb") == "a\n\nb"


def test_text_is_composed_to_nfc() -> None:
    assert normalize_text("s" + chr(0x327) + "e" + chr(0x301)) == "şé"


def test_removal_runs_before_composition() -> None:
    # A zero-width space between a letter and its combining mark would block NFC.
    assert normalize_text("s" + chr(0x200B) + chr(0x327)) == "ş"


def test_clean_table_matches_the_reference_rule_on_every_plane() -> None:
    expected = {code for code in ALL_CODE_POINTS if is_removed(code)}
    assert expected == REMOVED_CODE_POINTS


def test_removed_categories_live_only_in_the_scanned_planes() -> None:
    planes = {code >> 16 for code in ALL_CODE_POINTS if unicodedata.category(chr(code)) in ("Cf", "Cc", "Cs")}
    assert planes <= set(SCANNED_PLANES)


def test_composition_never_produces_a_removed_character_or_carriage_return() -> None:
    for code in ALL_CODE_POINTS:
        if code in REMOVED_CODE_POINTS or code == 0x0D:
            continue
        composed = unicodedata.normalize("NFC", chr(code))
        assert not any(ord(c) in REMOVED_CODE_POINTS or c == "\r" for c in composed), hex(code)


@pytest.mark.parametrize(
    ("text", "lower"),
    [("İSTANBUL", "istanbul"), ("IĞDIR", "ığdır"), ("ISPARTA", "ısparta"), ("Çağ ÖĞRENCİ", "çağ öğrenci")],
)
def test_lower_tr_maps_dotted_and_dotless_i(text: str, lower: str) -> None:
    assert lower_tr(text) == lower


@pytest.mark.parametrize(("text", "upper"), [("istanbul", "İSTANBUL"), ("ığdır", "IĞDIR"), ("şiir", "ŞİİR")])
def test_upper_tr_maps_dotted_and_dotless_i(text: str, upper: str) -> None:
    assert upper_tr(text) == upper


def test_lower_tr_never_changes_length() -> None:
    for code in ALL_CODE_POINTS:
        assert len(lower_tr(chr(code))) == 1, hex(code)


@pytest.mark.parametrize(
    ("letter", "folded"),
    [("ç", "c"), ("ğ", "g"), ("ı", "i"), ("ö", "o"), ("ş", "s"), ("ü", "u"), ("â", "a"), ("î", "i"), ("û", "u")],
)
def test_fold_maps_the_spec_letters_in_both_cases(letter: str, folded: str) -> None:
    assert fold(letter) == folded
    assert fold(upper_tr(letter)) == folded


@pytest.mark.parametrize(
    ("text", "folded"),
    [
        ("Öğrenci Belgesi", "ogrenci belgesi"),
        ("İSTANBUL", "istanbul"),
        ("ISTANBUL", "istanbul"),
        ("Iğdır'da 3. sınıf, %50!", "igdir'da 3. sinif, %50!"),
        ("âlim îman Ûmit", "alim iman umit"),
        ("café naïve", "cafe naive"),
    ],
)
def test_fold_examples(text: str, folded: str) -> None:
    assert fold(text) == folded


def test_fold_of_the_turkish_alphabet_is_ascii() -> None:
    assert fold(TURKISH_LETTERS).isascii()


def test_fold_never_changes_length() -> None:
    for code in ALL_CODE_POINTS:
        assert len(fold(chr(code))) == 1, hex(code)


def test_every_default_ignorable_code_point_is_removed_whatever_its_category() -> None:
    for lo, hi in DEFAULT_IGNORABLE_RANGES:
        assert all(code in REMOVED_CODE_POINTS for code in range(lo, hi + 1))


@pytest.mark.parametrize(
    ("text", "normalized"),
    [
        ("i" + chr(0x307) + "stanbul", "istanbul"),
        ("I" + chr(0x307) + "STANBUL", "İSTANBUL"),
        ("i" + chr(0x307) * 2, "i"),
        ("i" + chr(0x307) + chr(0x301), "í"),
        ("i" + chr(0x200B) + chr(0x307), "i"),
    ],
)
def test_small_i_with_combining_dot_becomes_plain_i(text: str, normalized: str) -> None:
    assert normalize_text(text) == normalized
    assert fold(normalize_text(text)) == fold(normalized)


def test_lowercased_dotted_capital_i_folds_like_istanbul() -> None:
    assert fold(normalize_text("İSTANBUL".lower())) == "istanbul"
