"""PII masking of end-user text (SEC-030..032)."""

from __future__ import annotations

import time

import pytest

from app.services.privacy.pii import (
    compile_student_format,
    detect,
    iban_valid,
    luhn_valid,
    mask,
    tckn_valid,
)

TCKN = "10000000146"
IBAN = "TR330006100519786457841326"
CARD = "4111111111111111"


@pytest.mark.parametrize(
    ("text", "masked", "kinds"),
    [
        (f"TC kimliğim {TCKN}.", "TC kimliğim [TCKN].", ("tckn",)),
        ("TC: 100 000 001 46", "TC: [TCKN]", ("tckn",)),
        ("Telefonum +90 532 123 45 67", "Telefonum [TELEFON]", ("phone",)),
        ("0 (532) 123-45 67 arayın", "[TELEFON] arayın", ("phone",)),
        ("(0212) 383 70 70", "[TELEFON]", ("phone",)),
        ("05321234567", "[TELEFON]", ("phone",)),
        ("532 123 4567", "[TELEFON]", ("phone",)),
        ("ali.veli@std.yildiz.edu.tr yazın", "[EPOSTA] yazın", ("email",)),
        ("IBAN TR33 0006 1005 1978 6457 8413 26", "IBAN [IBAN]", ("iban",)),
        (f"iban {IBAN.lower()}", "iban [IBAN]", ("iban",)),
        ("kart 4111-1111-1111-1111", "kart [KART]", ("card",)),
        ("pasaport no U12345678", "pasaport no [PASAPORT]", ("passport",)),
        ("Yıldız Mah. Barbaros Bulvarı No: 34/2 Beşiktaş", "[ADRES] Beşiktaş", ("address",)),
        (f"05321234567 {TCKN}", "[TELEFON] [TCKN]", ("phone", "tckn")),
        (f"{IBAN} Merhaba", "[IBAN] Merhaba", ("iban",)),
        ("TR33 0006 1005 1978 6457 8413 26 abcd", "[IBAN] abcd", ("iban",)),
    ],
)
def test_each_kind_is_masked(text: str, masked: str, kinds: tuple[str, ...]) -> None:
    result = mask(text)
    assert result.text == masked and result.kinds == kinds and result.pii_found


@pytest.mark.parametrize(
    "text",
    [
        "12345678901 numaralı karar",  # 11 digits, wrong check digits
        "2024-2025 akademik yılı, 12.10.2026, 1.000.000 TL",
        "Harç ücreti 1500 TL, kontenjan 120",
        "U12345678 kodlu ders",  # a passport shape without the word
        "0000 0000 0000 0000",  # Luhn-valid but no card
        "TR33 0006 1005 1978 6457 8413 27",  # wrong IBAN check
        "Barbaros Bulvarı üzerindeki bina",
    ],
)
def test_ordinary_numbers_and_words_stay(text: str) -> None:
    assert mask(text).text == text and not mask(text).pii_found


def test_digits_and_letters_of_other_forms_hide_nothing() -> None:
    arabic = "".join(chr(0x0660 + int(d)) for d in "05321234567")
    assert mask(arabic).text == "[TELEFON]"
    fullwidth = "".join(chr(ord(c) + 0xFEE0) for c in "TR33") + " 0006 1005 1978 6457 8413 26"
    assert mask(fullwidth).text == "[IBAN]"
    assert mask("ali" + chr(0xFF20) + "ytu.edu.tr").text == "[EPOSTA]"


def test_invisible_characters_do_not_split_a_number() -> None:
    zw = chr(0x200B)
    assert mask(zw.join(TCKN)).text == "[TCKN]"


def test_a_long_number_yields_no_short_one_from_its_middle() -> None:
    assert mask("9" + TCKN).text == "9" + TCKN
    assert mask(TCKN + "9").text == TCKN + "9"


def test_student_number_format() -> None:
    fmt = compile_student_format("########")
    assert mask("öğrenci no 21052012", student_format=fmt).text == "öğrenci no [OGRENCI_NO]"
    assert mask("öğrenci no 210520123", student_format=fmt).text == "öğrenci no 210520123"
    fmt = compile_student_format("AA####-##")
    assert mask("no: ab1234-56", student_format=fmt).text == "no: [OGRENCI_NO]"
    assert mask("no: ab1234-56").text == "no: ab1234-56"  # no format, no mask
    fmt = compile_student_format("20##.####")
    assert mask("no 2012.3456", student_format=fmt).text == "no [OGRENCI_NO]"
    assert mask("no 2012x3456", student_format=fmt).text == "no 2012x3456"  # the dot is literal


@pytest.mark.parametrize("spec", ["", "###", "####", "#####A", "(#+)+", "#" * 33, "####\\d", "####*", "A" * 10])
def test_a_bad_student_format_is_refused(spec: str) -> None:
    with pytest.raises(ValueError):
        compile_student_format(spec)


def test_masking_is_idempotent_and_normalizes() -> None:
    text = f"TC {TCKN} tel 0532 123 45 67 mail a@b.co kart {CARD} IBAN {IBAN}"
    once = mask(text)
    assert mask(once.text).text == once.text and not mask(once.text).pii_found
    assert once.kinds == ("card", "email", "iban", "phone", "tckn")


def test_detect_reports_spans_on_the_normalized_text() -> None:
    text = f"x {TCKN} y"
    [found] = detect(text)
    assert (found.kind, text[found.start : found.end]) == ("tckn", TCKN)


def test_long_inputs_take_linear_time() -> None:
    hostile = [
        "1 " * 2000,
        "1-" * 2000,
        "a" * 4000,
        "a." * 2000,
        "Mah. " * 800,
        "TR00" + "0" * 4000,
        "a@" * 2000,
        "pasaport " + "U1234567 " * 400,
    ]
    fmt = compile_student_format("A#A#A#A#A#A#A#A#")
    for text in hostile:
        started = time.perf_counter()
        mask(text, student_format=fmt)
        assert time.perf_counter() - started < 0.5, text[:20]


def _with_check(country: str, body: str) -> str:
    number = int("".join(str(int(c, 36)) for c in body + country + "00"))
    return f"{country}{98 - number % 97:02d}{body}"


def test_a_turkish_iban_has_its_fixed_length() -> None:
    short = _with_check("TR", "0" * 21)  # mod 97 holds, 25 characters
    assert not iban_valid(short) and mask(short).text == short
    assert iban_valid(_with_check("DE", "0" * 18))  # another country: its own length


def test_checksums() -> None:
    assert tckn_valid(TCKN) and not tckn_valid("01000000146") and not tckn_valid("1000000014")
    assert iban_valid(IBAN) and not iban_valid(IBAN[:-1] + "7") and not iban_valid("TR33" + "0" * 21)
    assert luhn_valid(CARD) and not luhn_valid(CARD[:-1] + "2") and not luhn_valid("411111111111")


# --- review round 1 ----------------------------------------------------------------------------------


def test_overlapping_candidates_never_leave_digits_unmasked() -> None:
    masked = mask("4111 1111 1111 1111 532 123 45 67").text
    assert not any(ch.isdigit() for ch in masked)


@pytest.mark.parametrize("dash", ["\u2013", "\u2014", "\u2212", "\u2010"])
def test_unicode_dashes_separate_like_hyphens(dash: str) -> None:
    assert mask(dash.join(["0532", "123", "45", "67"])).text == "[TELEFON]"


@pytest.mark.parametrize("text", ["0532 - 123 45 67", "(0532) / 123 4567"])
def test_spaced_separators(text: str) -> None:
    assert mask(text).text == "[TELEFON]"


def test_many_grouped_digits_stay_fast() -> None:
    text = " ".join(str(i % 10) for i in range(50_000))
    started = time.perf_counter()
    mask(text)
    assert time.perf_counter() - started < 3


def test_a_long_local_part_is_masked() -> None:
    assert mask("a" * 70 + "@example.com yaz").text == "[EPOSTA] yaz"


def test_a_token_before_an_iban_does_not_hide_it() -> None:
    assert mask("Kod AB12 TR33 0006 1005 1978 6457 8413 26").text == "Kod AB12 [IBAN]"
    assert mask(f"AB12 {IBAN}").text == "AB12 [IBAN]"


@pytest.mark.parametrize(
    "text", ["Kızılay Mah 12. Sok No: 5/3", "Kızılay Mh. Atatürk Cad. No:5", "Kızılay Mahalesi Gül Sk. No 7"]
)
def test_address_spellings(text: str) -> None:
    assert mask(text).text.startswith("[ADRES]")


def test_a_merged_region_takes_the_kind_of_its_longest_span() -> None:
    # The phone (0-14) and a longer e-mail starting inside it (12-) overlap: one [EPOSTA] region.
    text = "0532 123 45 67.ogrenci.isleri.birimi@ytu.edu.tr"
    [region] = detect(text)
    assert (region.kind, region.start, region.end) == ("email", 0, len(text))


def test_two_ibans_side_by_side() -> None:
    assert mask(f"{IBAN} {IBAN}").text == "[IBAN] [IBAN]"
    assert mask(f"{IBAN}, TR33 0006 1005 1978 6457 8413 26").text == "[IBAN], [IBAN]"


# --- review round 2 ----------------------------------------------------------------------------------


def test_date_ranges_are_no_card() -> None:
    for a in range(1, 29):
        for b in range(a, 29):
            text = f"{a:02d}.09.2025 - {b:02d}.09.2025 arası kayıt var mı?"
            assert mask(text).text == text, text


@pytest.mark.parametrize("card", ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111", "3782 822463 10005"])
def test_cards_as_written(card: str) -> None:
    assert mask(f"kart {card}").text == "kart [KART]"


def test_a_card_in_odd_groups_is_still_a_card() -> None:
    assert mask("41 11 11 11 11 11 11 11").text == "[KART]"


@pytest.mark.parametrize(
    "text",
    [
        f"IBAN {IBAN}dir",
        "IBAN TR33.0006.1005.1978.6457.8413.26",
        "IBAN TR33  0006  1005  1978  6457  8413  26",
        f"IBAN {IBAN}. Teşekkürler",
    ],
)
def test_iban_spellings(text: str) -> None:
    assert "[IBAN]" in mask(text).text and "8413" not in mask(text).text


@pytest.mark.parametrize(
    ("written", "shaped"),
    [
        ("4111111111111111", True),
        ("1234567812345670", True),  # one piece: Luhn is enough (SEC-030)
        ("4111 1111 1111 1111", True),
        ("4111 11 11 1111 1111", True),
        ("4111.1111.1111.1111", True),
        ("1234 5678 1234 5670", False),  # grouped, no issuer prefix
        ("25.01.2025 - 26.01.2025", False),  # an issuer-like prefix, but dates
    ],
)
def test_card_shapes(written: str, shaped: bool) -> None:
    from app.services.privacy.pii import _card_shaped

    assert _card_shaped("".join(ch for ch in written if ch.isdigit()), written) is shaped


# --- review round 3 ----------------------------------------------------------------------------------


def test_course_codes_are_no_iban() -> None:
    import itertools

    words = ["sınavı", "hangi", "salonda", "yapılacak", "dersi", "ne", "zaman", "notları", "açıklandı", "mı"]
    for code in ["EE21", "CS50", "GB12", "DE44", "FR76", "NL91"]:
        for a, b, c in itertools.permutations(words, 3):
            text = f"{code} {a} {b} {c}"
            assert mask(text).text == text, text


def test_lists_of_years_are_no_card() -> None:
    for start in range(1990, 2030):
        text = " ".join(str(y) for y in range(start, start + 4)) + " yıllarının ders programı"
        assert mask(text).text == text, text


@pytest.mark.parametrize("card", ["4111.1111.1111.1111", "4111  1111  1111  1111", "4111/1111/1111/1111", "9792 0300 0000 0000"])
def test_cards_in_any_grouping(card: str) -> None:
    from app.services.privacy.pii import luhn_valid

    assert luhn_valid("".join(ch for ch in card if ch.isdigit()))
    assert mask(f"kartım {card}").text == "kartım [KART]"


def test_long_domains_and_many_labels() -> None:
    assert mask("ali@" + "a" * 70 + ".com").text == "[EPOSTA]"
    assert mask("x@a.b.c.d.e.f.g.h.i.j yaz").text == "[EPOSTA] yaz"


def test_a_grouped_student_number() -> None:
    fmt = compile_student_format("##########")
    assert mask("öğrenci numaram 20211 23456", student_format=fmt).text == "öğrenci numaram [OGRENCI_NO]"
    fmt = compile_student_format("AA####-##")
    assert mask("no ab 1234-56", student_format=fmt).text == "no [OGRENCI_NO]"
    assert mask("no ab1234 56", student_format=fmt).text == "no ab1234 56"  # the template's hyphen is required
    assert mask("no ab1234 - 56", student_format=fmt).text == "no ab1234 - 56"  # a gap only between places


def test_iban_registry() -> None:
    assert not iban_valid(_with_check("XX", "0" * 20))  # no such country, though mod 97 holds
    assert iban_valid(_with_check("TR", "0" * 22))
    assert not iban_valid(_with_check("TR", "0" * 20 + "AB"))  # Turkish accounts are digits
    assert iban_valid(_with_check("GB", "NWBK" + "0" * 14))  # letters in a bank code
    assert not iban_valid(_with_check("GB", "SINAVIHANGISALON12"))  # mostly letters: words


# --- review round 4 ----------------------------------------------------------------------------------


def test_a_student_format_cannot_backtrack() -> None:
    fmt = compile_student_format("###" + "-" * 26 + "###")
    started = time.perf_counter()
    mask("111" + "-" * 60 + "x", student_format=fmt)
    mask("1" + " " * 60 + "x" + "1 " * 500, student_format=fmt)
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize("text", ["2024-2025 akademik takvimi nedir?", "12.03.2024 tarihinde", "2024 2025 yılı", "2024/2025 güz"])
def test_years_and_dates_are_no_student_number(text: str) -> None:
    assert mask(text, student_format=compile_student_format("########")).text == text


def test_more_registry_countries() -> None:
    ru = _with_check("RU", "04452560040702810412345678901")
    assert len(ru) == 33 and iban_valid(ru) and mask(f"hesap {ru}").text == "hesap [IBAN]"
    assert iban_valid(_with_check("LY", "002048000020100120361"))


@pytest.mark.parametrize("card", ["2200 0000 0000 0004", "2204 1234 5678 9010"])
def test_more_issuers(card: str) -> None:
    from app.services.privacy.pii import luhn_valid

    digits = card.replace(" ", "")
    fixed = next(digits[:-1] + str(d) for d in range(10) if luhn_valid(digits[:-1] + str(d)))
    written = " ".join(fixed[i : i + 4] for i in range(0, len(fixed), 4))
    assert mask(f"kartım {written}").text == "kartım [KART]"


@pytest.mark.parametrize("prefix", ["IBAN", "05321234567", "x"])
def test_an_iban_glued_to_a_word(prefix: str) -> None:
    once = mask(f"{prefix}{IBAN}")
    assert "8413" not in once.text and mask(once.text).text == once.text
    assert mask("TR 33 0006 1005 1978 6457 8413 26").text == "[IBAN]"


# --- review round 5 ----------------------------------------------------------------------------------


def test_a_false_iban_start_cannot_hide_a_real_one(monkeypatch) -> None:
    from app.services.privacy import pii

    real = pii.iban_valid

    def lucky(candidate: str) -> bool:  # the 1-in-97 chance, made certain
        compact = candidate.replace(" ", "")
        return real(candidate) or (compact.startswith("DE12") and len(compact) == 22)

    monkeypatch.setattr(pii, "iban_valid", lucky)
    masked = mask("DE12 TR33 0006 1005 1978 6457 8413 26").text
    assert not any(ch.isdigit() for ch in masked)


@pytest.mark.parametrize("text", ["Beni 00905321234567 numarasından arayın", "0090 532 123 45 67"])
def test_the_double_zero_prefix(text: str) -> None:
    assert "[TELEFON]" in mask(text).text and "4567" not in mask(text).text


# --- review round 6 ----------------------------------------------------------------------------------


def test_a_luhn_number_in_one_piece_is_a_card_whatever_its_issuer() -> None:
    from app.services.privacy.pii import luhn_valid

    for prefix in ("1", "81", "82", "9"):
        body = prefix + "0" * (15 - len(prefix))
        card = next(body + str(d) for d in range(10) if luhn_valid(body + str(d)))
        assert mask(f"kart no {card}").text == "kart no [KART]"


def test_date_ranges_with_issuer_like_days_stay() -> None:
    for a in range(1, 32):
        for b in range(a, 32):
            text = f"{a:02d}.01.2025 - {b:02d}.01.2025 arası"
            assert mask(text).text == text, text


@pytest.mark.parametrize("sep", ["_", ",", "\u00b7", "*", ":"])
def test_other_separators(sep: str) -> None:
    assert mask(sep.join(["0532", "123", "45", "67"])).text == "[TELEFON]"
    assert mask(sep.join(["100", "000", "001", "46"])).text == "[TCKN]"


def test_a_student_number_that_reads_as_two_years() -> None:
    fmt = compile_student_format("########")
    assert mask("öğrenci numaram 2020 2015", student_format=fmt).text == "öğrenci numaram [OGRENCI_NO]"
    assert mask("2024 2025 akademik yılı", student_format=fmt).text == "2024 2025 akademik yılı"


def test_iban_takes_one_cut_per_start() -> None:
    text = "ab12" * 2500
    started = time.perf_counter()
    mask(text)
    assert time.perf_counter() - started < 0.5


def test_turkish_letters_bound_a_student_number() -> None:
    fmt = compile_student_format("########")
    # A Turkish suffix written without an apostrophe is no ASCII letter: the number is masked.
    assert mask("numaram 20211234ın", student_format=fmt).text == "numaram [OGRENCI_NO]ın"
    fmt = compile_student_format("AB######")
    assert mask("no ab123456", student_format=fmt).text == "no [OGRENCI_NO]"  # literal letters ignore case
    assert mask("no ıb123456", student_format=fmt).text == "no ıb123456"


def test_a_grouped_rupay_card() -> None:
    from app.services.privacy.pii import luhn_valid

    card = next("8200" + "0" * 11 + str(d) for d in range(10) if luhn_valid("8200" + "0" * 11 + str(d)))
    written = " ".join(card[i : i + 4] for i in range(0, 16, 4))
    assert mask(f"kart {written}").text == "kart [KART]"


# --- review round 7 ----------------------------------------------------------------------------------


def test_a_suffix_glued_to_a_number() -> None:
    fmt = compile_student_format("##########")
    assert mask("öğrenci numaram 2021123456dir", student_format=fmt).text == "öğrenci numaram [OGRENCI_NO]dir"
    assert mask("öğrenci numaram 12021123456", student_format=fmt).text == "öğrenci numaram 12021123456"
    assert mask("pasaport no U12345678dir").text == "pasaport no [PASAPORT]dir"
    fmt = compile_student_format("######AB")
    assert mask("no 123456abc", student_format=fmt).text == "no 123456abc"  # a letter end needs a boundary


@pytest.mark.parametrize("local", ["o'brien", "o\u2019brien", "ali&veli", "a!b", "x#y", "a=b", "t~ilde"])
def test_rfc_local_parts(local: str) -> None:
    assert mask(f"{local}@itu.edu.tr yaz").text == "[EPOSTA] yaz"


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("Kızılay Mahallesinde Atatürk Cad. No: 5 oturuyorum", "[ADRES] oturuyorum"),
        ("Yeni Bosna Mah. Gül Sok. No: 3", "[ADRES]"),
        ("Bahçelievler Mahallesindeki Gül Sk. No 7", "[ADRES]"),
    ],
)
def test_more_address_forms(text: str, masked: str) -> None:
    assert mask(text).text == masked


def test_partial_iban_countries() -> None:
    assert iban_valid("IR062960000000100324200001")
    assert mask("IR06 2960 0000 0010 0324 2000 01").text == "[IBAN]"


def test_an_address_holding_other_data_is_masked_at_once() -> None:
    text = "Kızılay Mah. Gül Sok. iletişim uzun.ogrenci.adresi@ogrenci.universite.edu.tr tel 0532 123 45 67 Apt No: 5"
    once = mask(text)
    assert once.text == "[ADRES]" and mask(once.text).text == once.text
    assert set(once.kinds) >= {"address", "email", "phone"}


def test_a_letter_start_needs_a_boundary() -> None:
    fmt = compile_student_format("AB######")
    assert mask("no xab123456", student_format=fmt).text == "no xab123456"
    assert mask("no 1ab123456", student_format=fmt).text == "no 1ab123456"


# --- review round 8 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Sorular: 5, 7, 12, 14, 18, 21",
        "Sorular: 5 7 12 14 18 21",
        "51 52 53 54 55 numaralı odalar",
        "52.500.000,00 TL",
        "1.000.000.000.000 TL bütçe",
        "Saat 10:30, 11:45 ve 12:15",
        "Kontenjanlar: 532, 123, 45, 67",  # a comma and a space: a list, not a phone
        "Dersler 5 1 2141 8213",  # two single-digit groups: no phone grouping
    ],
)
def test_lists_and_amounts_stay(text: str) -> None:
    assert mask(text).text == text


@pytest.mark.parametrize(
    "text",
    ["+900532 123 45 67", "+90 0532 123 45 67", "0 532 123 45 67", "+90 532 1234567", "5321234567", "0532,123,45,67"],
)
def test_phone_groupings(text: str) -> None:
    assert mask(text).text == "[TELEFON]"


def test_a_student_number_glued_to_a_word_before() -> None:
    fmt = compile_student_format("########")
    assert mask("ogrenci no20211234 notum", student_format=fmt).text == "ogrenci no[OGRENCI_NO] notum"


def test_the_street_before_the_neighbourhood() -> None:
    assert mask("Atatürk Cad. Yeni Bağlar Mah. No: 5").text == "[ADRES]"


# --- review round 9 ----------------------------------------------------------------------------------


def test_a_tckn_written_with_dots() -> None:
    dotted = f"{TCKN[:2]}.{TCKN[2:5]}.{TCKN[5:8]}.{TCKN[8:]}"
    assert mask(f"TC kimlik no {dotted}").text == "TC kimlik no [TCKN]"


@pytest.mark.parametrize("text", ["Ev telefonum (212) 555 12 34", "312 123 45 67", "2125551234", "0532 123 4 567", "532 1 234 567"])
def test_landlines_and_a_single_digit_group(text: str) -> None:
    assert "[TELEFON]" in mask(text).text and not any(ch.isdigit() for ch in mask(text).text)


@pytest.mark.parametrize("sep", ["/", "_", "\u00a0", "   ", "*", "\u00b7"])
def test_iban_separators(sep: str) -> None:
    written = sep.join(["TR33", "0006", "1005", "1978", "6457", "8413", "26"])
    assert mask(f"IBAN {written}").text == "IBAN [IBAN]"


@pytest.mark.parametrize("text", ["2009202520 numaralı dosya", "200 920 25 20", "330 006 10 05"])
def test_a_bare_ten_digit_number_needs_a_real_area_code(text: str) -> None:
    assert mask(text).text == text


def test_a_bare_landline_must_be_grouped_like_one() -> None:
    assert mask("212 5 551 234").text == "212 5 551 234"


# --- review round 10 ---------------------------------------------------------------------------------


def test_spaced_amounts_are_no_student_number() -> None:
    fmt = compile_student_format("########")
    assert mask("Burs tutarı 12 500 000 TL mi?", student_format=fmt).text == "Burs tutarı 12 500 000 TL mi?"
    assert mask("öğrenci numaram 2021 1234", student_format=fmt).text == "öğrenci numaram [OGRENCI_NO]"


def test_the_address_pattern_is_linear() -> None:
    started = time.perf_counter()
    mask("Ali Mah. no" + " " * 20000)
    mask("Ali Mah. no" + "\n" * 20000)
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize("mark", ["\u0301", "\u0300\u0301", "\u20dd"])
def test_a_combining_mark_cannot_cut_a_number(mark: str) -> None:
    assert mask(f"0532{mark} 123 45 67").text == "[TELEFON]"
    assert mask(f"{TCKN[:7]}{mark}{TCKN[7:]}").text == "[TCKN]"
    from app.services.text.normalize import normalize_text

    assert mask(f"cafe{mark} 5").text == normalize_text(f"cafe{mark} 5")  # a mark on a letter stays


def test_zeros_are_no_card() -> None:
    assert mask("Referans: 0000000000000000").text == "Referans: 0000000000000000"


# --- review round 11 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["Tel 0532-\u0301123-45-67", "Tel 0532.\u0903123 45 67", "Tel \u03010532 123 45 67"])
def test_a_mark_after_a_separator(text: str) -> None:
    assert not any(ch.isdigit() for ch in mask(text).text)


@pytest.mark.parametrize("blank", ["\u1680", "\u2800", "\u30fb", "\u2022", "\u2003", "\u205f", "\u3000"])
def test_unusual_blanks_and_bullets(blank: str) -> None:
    assert mask(blank.join(["0532", "123", "45", "67"])).text == "[TELEFON]"


def test_a_student_number_in_threes() -> None:
    fmt = compile_student_format("#########")
    assert mask("öğrenci numaram 210 123 456", student_format=fmt).text == "öğrenci numaram [OGRENCI_NO]"
    assert mask("burs 210 123 456 TL", student_format=fmt).text == "burs 210 123 456 TL"
    assert mask("burs \u20ba210 123 456", student_format=fmt).text == "burs \u20ba210 123 456"


def test_a_literal_digit_at_an_end() -> None:
    fmt = compile_student_format("20######")
    assert mask("numaram 20123456dır", student_format=fmt).text == "numaram [OGRENCI_NO]dır"
    assert mask("numaram no20123456", student_format=fmt).text == "numaram no[OGRENCI_NO]"
    fmt = compile_student_format("######00")
    assert mask("no ab12345600", student_format=fmt).text == "no ab[OGRENCI_NO]"
    assert mask("no 12345600dır", student_format=fmt).text == "no [OGRENCI_NO]dır"


# --- review round 12 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("written", ["TR-33-0006-1005-1978-6457-8413-26", "TR.33 0006 1005 1978 6457 8413 26", "TR  33 0006 1005 1978 6457 8413 26"])
def test_a_separator_after_the_country(written: str) -> None:
    assert mask(f"IBAN: {written}").text == "IBAN: [IBAN]"


def test_nested_addresses_reach_a_fixed_point() -> None:
    text = "Ali Mah. "
    for i in range(8):
        text = f"Ali Mah. {'x' * 60} {text} No: {i + 1}"
    once = mask(text)
    assert mask(once.text).text == once.text and "Mah" not in once.text


# --- review round 13 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["IBAN:\nTR33 0006 1005\n1978 6457 8413 26", "IBAN:\r\nTR33 0006 1005\r\n1978 6457 8413 26"])
def test_an_iban_over_two_lines(text: str) -> None:
    assert mask(text).text == "IBAN:\n[IBAN]"


def test_a_phone_over_two_lines() -> None:
    assert mask("0532\n123 45 67").text == "[TELEFON]"


@pytest.mark.parametrize("sep", ["'", ";", "+", "|", "\\", '"', "#", "=", "!", "?", "&", "~", "`"])
def test_ascii_punctuation_between_digits(sep: str) -> None:
    assert mask(sep.join(["0532", "123", "45", "67"])).text == "[TELEFON]"
    assert mask(f"{TCKN[:3]}{sep}{TCKN[3:6]}{sep}{TCKN[6:]}").text == "[TCKN]"


def test_ascii_punctuation_stays_in_words_and_mails() -> None:
    assert mask("o'brien+ders@itu.edu.tr").text == "[EPOSTA]"
    assert mask("2+2=4 ve 5'te").text == "2+2=4 ve 5'te"


@pytest.mark.parametrize("text", ["ahmetq\u0301veli@x.com", "ahmetq\u0301\u0302veli@x.com"])
def test_a_mark_on_a_letter_keeps_the_mail_whole(text: str) -> None:
    assert mask(text).text == "[EPOSTA]"


@pytest.mark.parametrize("written", ["U 12345678", "U-12345678"])
def test_a_spaced_passport(written: str) -> None:
    assert mask(f"Pasaport numaram {written}").text == "Pasaport numaram [PASAPORT]"


def test_ascii_punctuation_before_letters_of_an_iban() -> None:
    assert mask("IBAN GB82'WEST 1234'5698'7654'32").text == "IBAN [IBAN]"


# --- review round 14 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("country", ["T\u0154", "TR\u0301", "T\u0334R", "TR\u0334", "\u0162R"])
def test_an_accent_on_the_country(country: str) -> None:
    assert not any(ch.isdigit() for ch in mask(f"IBAN {country}33 0006 1005 1978 6457 8413 26").text)


@pytest.mark.parametrize("text", ["0532'' 123 45 67", "0532 ;123 45 67", "0532;;123;;45;;67"])
def test_joiners_anywhere_between_digits(text: str) -> None:
    assert mask(text).text == "[TELEFON]"


def test_a_joiner_after_a_letter_of_an_iban() -> None:
    assert mask("IBAN GB82 WEST'1234 5698 7654 32").text == "IBAN [IBAN]"


def test_a_word_ending_in_a_currency_code_is_no_currency() -> None:
    fmt = compile_student_format("#########")
    assert mask("registry 210 123 456 kaydım", student_format=fmt).text == "registry [OGRENCI_NO] kaydım"
    assert mask("bütçe TL 210 123 456", student_format=fmt).text == "bütçe TL 210 123 456"


def test_the_view_is_fast_on_a_large_text() -> None:
    from app.services.content.personal_data import scan

    text = ("Öğrenci işleri şubesi ders kaydı ve çağrı süreçleri. " * 40000)[:2_000_000]
    started = time.perf_counter()
    assert scan(text) == []
    assert time.perf_counter() - started < 3.0


def test_the_view_keeps_length_and_turkish_reads() -> None:
    from app.services.privacy.pii import _view

    text = "Şişli'de 0532\u2019123 a\u0301b \u00e7"
    assert len(_view(text)) == len(text) and _view(text).startswith("Sisli*de 0532*123")
