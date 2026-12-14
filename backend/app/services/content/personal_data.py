"""Personal-data patterns in uploaded content: a warning, not a block (ING-054).

Institution content (tiers 1-3) counts as what the institution publishes, so it
is stored as is; the institution agreed not to upload personal data, and an
upload that looks like it holds a Turkish identity number (TCKN) or an IBAN is
answered with a warning. Only checksummed matches count (TCKN digit rules,
IBAN: a country of the ISO 13616 registry at its fixed length, a mostly numeric
account part, mod 97), so ordinary 11-digit numbers do not raise it. The checks are
shared with end-user masking (services/privacy/pii.py), so both read an IBAN the same way.

The scanner is fed text in pieces (an upload streams); it keeps a short carry
so a match split across two pieces is still found. It reports only which
kinds were seen: matched values are never kept, returned or logged.
"""

from __future__ import annotations

import re

from app.services.privacy.pii import iban_valid, tckn_valid

__all__ = ["KINDS", "PersonalDataScanner", "iban_valid", "scan", "tckn_valid"]

KINDS = ("iban", "tckn")
_CARRY = 64  # longer than any match below, spaces included
_TCKN = re.compile(r"(?<![0-9])[1-9][0-9]{10}(?![0-9])")
# Country code, two check digits, then 11-30 letters or digits, optionally in groups of four.
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}[0-9]{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![A-Za-z0-9])", re.IGNORECASE)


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
