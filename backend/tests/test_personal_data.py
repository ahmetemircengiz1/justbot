# covers: ING-054
"""Personal-data warning patterns: checksummed TCKN and IBAN only; kinds reported, values never kept."""

from __future__ import annotations

import pytest

from app.services.content.personal_data import PersonalDataScanner, iban_valid, scan, tckn_valid

# Synthetic numbers that pass the checksums (not real people or accounts).
TCKN = "10000000146"
IBAN = "TR330006100519786457841326"
IBAN_SPACED = "TR33 0006 1005 1978 6457 8413 26"
DE_IBAN = "DE89370400440532013000"


def test_checksums() -> None:
    assert tckn_valid(TCKN)
    assert not tckn_valid("10000000147")
    assert not tckn_valid("01234567890")
    assert not tckn_valid("１0000000146")  # full-width digit
    assert iban_valid(IBAN) and iban_valid(IBAN_SPACED) and iban_valid(DE_IBAN)
    assert not iban_valid("TR330006100519786457841327")
    assert not iban_valid("TR3300061005197864578413")  # a Turkish IBAN of the wrong length


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"Öğrenci {TCKN} numaralı", ["tckn"]),
        (f"IBAN: {IBAN_SPACED}.", ["iban"]),
        (f"iban {IBAN.lower()}", ["iban"]),
        (f"{TCKN} ve {DE_IBAN}", ["iban", "tckn"]),
        ("Telefon 02123834000, oda 12345678901", []),  # 11 digits without a valid checksum
        (f"9{TCKN}", []),  # part of a longer number
        (f"{IBAN}9", ["iban"]),  # masking cuts at the registry length too: the same reading
        ("Ders kodu END1234 ve yıl 2026", []),
    ],
)
def test_scan(text: str, expected: list[str]) -> None:
    assert scan(text) == expected


def test_a_match_split_between_pieces_is_found() -> None:
    for cut in range(1, len(IBAN_SPACED)):
        scanner = PersonalDataScanner()
        scanner.feed("x" * 500 + " " + IBAN_SPACED[:cut])
        scanner.feed(IBAN_SPACED[cut:] + " sonu")
        assert scanner.found == ["iban"], cut


def test_a_carry_inside_a_long_number_does_not_invent_a_match() -> None:
    # The 64-character carry starts exactly where the valid digits begin, inside a longer run.
    first = "5" * 20 + TCKN + " " + "x" * 52
    assert len(first) - 64 == 20
    scanner = PersonalDataScanner()
    scanner.feed(first)
    scanner.feed(" son")
    assert scanner.found == []
    assert scan(first + " son") == []


def test_a_long_run_split_before_a_valid_tail_gives_the_same_answer_as_one_piece() -> None:
    text = "9" * 70 + TCKN
    assert scan(text) == []
    for cut in (1, 60, 64, 65, 70, 75):
        scanner = PersonalDataScanner()
        scanner.feed(text[:cut])
        scanner.feed(text[cut:])
        assert scanner.found == [], cut
    # An underscore-joined run before a real IBAN does not hide it.
    joined = "a_" * 40 + " " + IBAN_SPACED
    for cut in (70, 81, 85):
        scanner = PersonalDataScanner()
        scanner.feed(joined[:cut])
        scanner.feed(joined[cut:])
        assert scanner.found == ["iban"], cut


def test_the_upload_warning_reads_an_iban_like_masking_does() -> None:
    """ING-054 shares the IBAN rule of SEC-030: a registry country at its length, a mostly
    numeric account part (Turkey: all digits), mod 97."""

    def with_check(country: str, body: str) -> str:
        number = int("".join(str(int(c, 36)) for c in body + country + "00"))
        return f"{country}{98 - number % 97:02d}{body}"

    assert scan(f"hesap {with_check('DE', '0' * 18)}") == ["iban"]
    assert scan(f"hesap {with_check('IR', '0' * 22)}") == ["iban"]  # partial IBAN users too
    assert scan(f"hesap {with_check('XX', '0' * 20)}") == []  # no such country
    assert scan(f"hesap {with_check('TR', '0' * 20 + 'AB')}") == []  # a Turkish account is digits
    assert scan(f"hesap {with_check('GB', 'ABCDEFGHIJKLMNOP12')}") == []  # words, not an account


@pytest.mark.parametrize(
    "text",
    ["TR33-0006-1005-1978-6457-8413-26", "TR33.0006.1005.1978.6457.8413.26", "BE68 5390 0754 7034 ve", "IBAN:\nTR33 0006 1005\n1978 6457 8413 26"],
)
def test_the_upload_warning_reads_every_spelling_masking_reads(text: str) -> None:
    assert scan(f"hesap {text} tamam") == ["iban"]


def test_a_spelled_iban_split_between_pieces() -> None:
    scanner = PersonalDataScanner()
    for piece in ["x" * 300 + " TR33-0006-10", "05-1978-6457-8413-26 son"]:
        scanner.feed(piece)
    assert scanner.found == ["iban"]


def test_a_long_spelling_split_between_pieces() -> None:
    body = "0" * 29
    number = int("".join(str(int(c, 36)) for c in body + "RU00"))
    iban = f"RU{98 - number % 97:02d}{body}"
    written = iban[:4] + " - " + " - ".join(iban[4:])  # three between each: past the old 64 carry
    assert scan(written) == ["iban"]
    scanner = PersonalDataScanner()
    for piece in ["x" * 300 + " " + written[:90], written[90:] + " son"]:
        scanner.feed(piece)
    assert scanner.found == ["iban"]


def test_the_upload_warning_reads_a_mark_on_the_country() -> None:
    assert scan("hesap T\u0334R33 0006 1005 1978 6457 8413 26 tamam") == ["iban"]
