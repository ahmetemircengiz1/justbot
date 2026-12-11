"""Text normalization and Turkish folding (ING-024, ING-037, RAG-010).

One function set for both sides of retrieval: chunk text at ingestion and the
end-user question at answer time go through the same code, so a folded
question matches folded chunks.

normalize_text:
  1. Line breaks become a plain newline (CRLF, CR, NEL, VT, FF, U+2028, U+2029).
  2. Invisible and direction-control characters are removed: every format
     character (Unicode category Cf: zero-width space/joiners, bidi marks,
     embeddings and isolates, BOM, soft hyphen, word joiner, tag characters),
     every Unicode default-ignorable code point (variation selectors, the
     combining grapheme joiner, Hangul fillers, the whole tag block, assigned
     or not), the remaining control characters except tab and newline, and
     lone surrogates.
     Hidden characters carry no meaning for retrieval and are a known way to
     smuggle instructions or to make two different strings look the same.
  3. Unicode NFC. Removal runs first: a removed character between a letter
     and a combining mark would otherwise block composition, and the result
     would not be idempotent.
  4. Small i followed by a combining dot above becomes plain i. This is what
     non-Turkish lowercasing makes of a dotted capital I, NFC has no single
     character for it, and in Turkish it is just i; left alone it would keep
     "istanbul" from matching. NFC runs again if anything changed, because the
     dot could have blocked a following mark from composing with the i.

lower_tr / upper_tr: Turkish case mapping (dotted and dotless I).

fold: lower_tr, then each Latin letter with diacritics becomes its ASCII base
letter, and dotless i becomes i. Every character maps to exactly one
character, so the folded text has the same length as its input and offsets
carry over. Input should already be normalized.

The tables depend on the Unicode database of the running Python. Ingestion and
answering run the same image, so both sides always agree; a Python upgrade
that changes the Unicode version needs a re-fold of stored chunks.
"""

from __future__ import annotations

import re
import unicodedata

UNICODE_VERSION = unicodedata.unidata_version

# Required by ING-024; the broader rule below covers them, the test pins them.
SPEC_INVISIBLE_RANGES = ((0x200B, 0x200F), (0x202A, 0x202E), (0x2066, 0x2069), (0xFEFF, 0xFEFF))

# Unicode Default_Ignorable_Code_Point (DerivedCoreProperties.txt, Unicode 15.0), listed
# here rather than derived so that unassigned code points in these blocks, which Unicode
# reserves as ignorable, are removed whatever the running Unicode version calls them.
DEFAULT_IGNORABLE_RANGES = (
    (0x00AD, 0x00AD),  # soft hyphen
    (0x034F, 0x034F),  # combining grapheme joiner
    (0x061C, 0x061C),  # arabic letter mark
    (0x115F, 0x1160),  # Hangul choseong/jungseong fillers
    (0x17B4, 0x17B5),  # Khmer inherent vowels
    (0x180B, 0x180F),  # Mongolian free variation selectors and vowel separator
    (0x200B, 0x200F),  # zero-width space, joiners, directional marks
    (0x202A, 0x202E),  # bidi embeddings and overrides
    (0x2060, 0x206F),  # word joiner, invisible operators, bidi isolates, deprecated format
    (0x3164, 0x3164),  # Hangul filler
    (0xFE00, 0xFE0F),  # variation selectors
    (0xFEFF, 0xFEFF),  # byte order mark
    (0xFFA0, 0xFFA0),  # halfwidth Hangul filler
    (0xFFF0, 0xFFF8),  # unassigned specials
    (0x1BCA0, 0x1BCA3),  # shorthand format controls
    (0x1D173, 0x1D17A),  # musical symbol format controls
    (0xE0000, 0xE0FFF),  # tag characters, variation selectors supplement, reserved
)

_NEWLINES = (0x0A, 0x0B, 0x0C, 0x0D, 0x85, 0x2028, 0x2029)
_KEPT_CONTROLS = (0x09, 0x0A)

_CRLF = re.compile("\r\n")
_I_DOT_ABOVE = re.compile("i\u0307+")


_REMOVED_CATEGORIES = frozenset(("Cf", "Cc", "Cs"))


def is_removed(code: int) -> bool:
    """Reference rule for one code point; a test checks the fast table against it on every plane."""
    if code in _KEPT_CONTROLS or code in _NEWLINES:
        return False
    if any(lo <= code <= hi for lo, hi in DEFAULT_IGNORABLE_RANGES):
        return True
    return unicodedata.category(chr(code)) in _REMOVED_CATEGORIES


# Planes holding every Cf, Cc and Cs character (BMP, SMP, special-purpose plane 14).
# Scanning only these keeps the import cheap; a test checks all planes.
SCANNED_PLANES = (0, 1, 14)


def _build_clean_table() -> dict[int, str | None]:
    table: dict[int, str | None] = {}
    category = unicodedata.category
    for plane in SCANNED_PLANES:
        for code in range(plane << 16, (plane + 1) << 16):
            if category(chr(code)) in _REMOVED_CATEGORIES:
                table[code] = None
    for lo, hi in DEFAULT_IGNORABLE_RANGES:
        table.update(dict.fromkeys(range(lo, hi + 1)))
    for code in _KEPT_CONTROLS:
        table.pop(code, None)
    table.update({code: "\n" for code in _NEWLINES if code != 0x0A})
    return table


_CLEAN = _build_clean_table()
REMOVED_CODE_POINTS = frozenset(code for code, value in _CLEAN.items() if value is None)

_DOTTED_CAPITAL_I = chr(0x130)
_DOTLESS_SMALL_I = chr(0x131)

# Latin letters whose canonical decomposition is an ASCII letter plus combining marks.
_LATIN_RANGES = ((0x00C0, 0x024F), (0x1E00, 0x1EFF))


def _build_fold_table() -> dict[int, str]:
    table = {0x131: "i"}
    for lo, hi in _LATIN_RANGES:
        for code in range(lo, hi + 1):
            decomposed = unicodedata.normalize("NFD", chr(code))
            base, marks = decomposed[0], decomposed[1:]
            if base.isascii() and base.isalpha() and marks and all(unicodedata.combining(m) for m in marks):
                table[code] = base.lower()
    return table


_FOLD = _build_fold_table()


def normalize_text(text: str) -> str:
    """Clean line breaks and hidden characters, then NFC (ING-024)."""
    composed = unicodedata.normalize("NFC", _CRLF.sub("\n", text).translate(_CLEAN))
    undotted = _I_DOT_ABOVE.sub("i", composed)
    return composed if undotted == composed else unicodedata.normalize("NFC", undotted)


def lower_tr(text: str) -> str:
    """Turkish lowercase: dotted capital I to i, I to dotless i. Length-preserving."""
    return text.replace(_DOTTED_CAPITAL_I, "i").replace("I", _DOTLESS_SMALL_I).lower()


def upper_tr(text: str) -> str:
    """Turkish uppercase: i to dotted capital I, dotless i to I. May lengthen (sharp s)."""
    return text.replace("i", _DOTTED_CAPITAL_I).replace(_DOTLESS_SMALL_I, "I").upper()


def fold(text: str) -> str:
    """Lowercase and strip Latin diacritics for diacritic-free search (ING-037). Length-preserving."""
    return lower_tr(text).translate(_FOLD)
