"""Property tests of PII masking (SEC-030 acceptance)."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from app.services.privacy.pii import iban_valid, luhn_valid, mask, tckn_valid


@st.composite
def tckns(draw) -> str:
    d = [draw(st.integers(1, 9))] + [draw(st.integers(0, 9)) for _ in range(8)]
    tenth = ((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10
    d.append(tenth)
    d.append(sum(d) % 10)
    return "".join(map(str, d))


@st.composite
def ibans(draw) -> str:
    body = "".join(str(draw(st.integers(0, 9))) for _ in range(22))
    number = int("".join(str(int(c, 36)) for c in body + "TR00"))
    check = 98 - number % 97
    return f"TR{check:02d}{body}"


@st.composite
def cards(draw) -> str:
    length = draw(st.integers(13, 19))
    prefix = draw(st.sampled_from(["4", "51", "55", "2221", "2720", "34", "37", "35", "36", "6011", "65", "9792"]))
    digits = [int(c) for c in prefix] + [draw(st.integers(0, 9)) for _ in range(length - 1 - len(prefix))]
    for last in range(10):
        candidate = "".join(map(str, digits)) + str(last)
        if luhn_valid(candidate):
            return candidate
    raise AssertionError


phones = st.builds(
    lambda prefix, code, rest: f"{prefix}{code}{rest}",
    st.sampled_from(["0", "+90 ", "0 ", "+90"]),
    st.sampled_from(["532", "505", "212", "312", "462"]),
    st.from_regex(r"\A[0-9]{3} ?[0-9]{2} ?[0-9]{2}\Z"),
)
emails = st.from_regex(r"\A[a-z][a-z0-9._]{0,12}@[a-z]{2,10}\.(edu\.tr|com|org)\Z")
values = st.one_of(tckns(), ibans(), cards(), phones, emails)
# Words, never digits, letters or signs that could join a value.
filler = st.lists(st.sampled_from(["Merhaba", "numaram", "şudur:", "lütfen", "yardım", "edin", "ve", "?"]), max_size=6).map(
    " ".join
)


@settings(max_examples=300, deadline=None)
@given(before=filler, value=values, after=filler)
def test_every_valid_value_is_masked(before: str, value: str, after: str) -> None:
    text = f"{before} {value} {after}"
    result = mask(text)
    compact = value.replace(" ", "")
    assert compact not in result.text.replace(" ", "") and result.pii_found
    assert mask(result.text).text == result.text  # idempotent


@settings(max_examples=300, deadline=None)
@given(digits=st.from_regex(r"\A[1-9][0-9]{10}\Z"))
def test_an_eleven_digit_number_is_masked_only_with_valid_check_digits(digits: str) -> None:
    masked = mask(f"no {digits}").text
    assert (masked == "no [TCKN]") == tckn_valid(digits)


@settings(max_examples=300, deadline=None)
@given(st.text(max_size=300))
def test_any_text_is_masked_without_error_and_idempotently(text: str) -> None:
    once = mask(text)
    assert mask(once.text).text == once.text


@settings(max_examples=50, deadline=None)
@given(tckn=tckns(), iban=ibans(), card=cards())
def test_generators_make_valid_values(tckn: str, iban: str, card: str) -> None:
    assert tckn_valid(tckn) and iban_valid(iban) and luhn_valid(card)


@settings(max_examples=200, deadline=None)
@given(value=values, street=st.sampled_from(["Gül Sok.", "Atatürk Cad.", "Lale Sk."]), door=st.integers(1, 999))
def test_personal_data_inside_an_address(value: str, street: str, door: int) -> None:
    once = mask(f"Kızılay Mah. {street} {value} No: {door}")
    assert once.text == "[ADRES]" and mask(once.text).text == once.text
