"""Personal-data patterns in uploaded content: a warning, not a block (ING-054).

Institution content (tiers 1-3) counts as what the institution publishes, so it
is stored as is; the institution agreed not to upload personal data, and an
upload that looks like it holds a Turkish identity number (TCKN) or an IBAN is
answered with a warning. Only checksummed matches count (TCKN digit rules,
IBAN mod 97), so ordinary 11-digit numbers do not raise it.

The scanner is fed text in pieces (an upload streams); it keeps a short carry
so a match split across two pieces is still found. It reports only which
kinds were seen: matched values are never kept, returned or logged.
"""

from __future__ import annotations

import re

KINDS = ("iban", "tckn")
_CARRY = 64  # longer than any match below, spaces included
_TCKN = re.compile(r"(?<![0-9])[1-9][0-9]{10}(?![0-9])")
# Country code, two check digits, then 11-30 letters or digits, optionally in groups of four.
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}[0-9]{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![A-Za-z0-9])", re.IGNORECASE)
_IBAN_LENGTHS = {"TR": 26}


def tckn_valid(digits: str) -> bool:
    """The two check digits of a Turkish identity number."""
    if len(digits) != 11 or not digits.isascii() or not digits.isdigit() or digits[0] == "0":
        return False
    d = [int(c) for c in digits]
    tenth = ((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10
    return d[9] == tenth and d[10] == sum(d[:10]) % 10


def iban_valid(candidate: str) -> bool:
    """ISO 13616 mod-97 check; Turkish IBANs must also have their fixed length."""
    compact = candidate.replace(" ", "").upper()
    if not 15 <= len(compact) <= 34 or not compact.isascii() or not compact.isalnum():
        return False
    expected = _IBAN_LENGTHS.get(compact[:2])
    if expected is not None and len(compact) != expected:
        return False
    rearranged = compact[4:] + compact[:4]
    try:
        number = int("".join(str(int(ch, 36)) for ch in rearranged))
    except ValueError:
        return False
    return number % 97 == 1


class PersonalDataScanner:
    def __init__(self) -> None:
        self._before = ""  # the character just before the carry, so lookbehinds see real context
        self._carry = ""
        self._found: set[str] = set()

    def feed(self, text: str) -> None:
        if not text or len(self._found) == len(KINDS):
            return
        window = self._before + self._carry + text
        # A match starting on `before` lay wholly inside the previous window: already judged.
        skip = len(self._before)
        if "tckn" not in self._found and any(
            m.start() >= skip and tckn_valid(m.group(0)) for m in _TCKN.finditer(window)
        ):
            self._found.add("tckn")
        if "iban" not in self._found and any(
            m.start() >= skip and iban_valid(m.group(0)) for m in _IBAN.finditer(window)
        ):
            self._found.add("iban")
        tail = window[-(_CARRY + 1) :]
        if len(tail) > _CARRY:
            self._before, self._carry = tail[0], tail[1:]
        else:
            self._before, self._carry = "", tail

    @property
    def found(self) -> list[str]:
        return sorted(self._found)


def scan(text: str) -> list[str]:
    scanner = PersonalDataScanner()
    scanner.feed(text)
    return scanner.found
