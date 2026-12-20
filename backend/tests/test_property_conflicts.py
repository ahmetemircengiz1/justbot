# covers: ING-060
"""The conflict finder's fact extraction: never crashes, deterministic, symmetric (#154)."""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.content.conflicts import KINDS, Disagreement, Fact, disagreements, facts, fold

_words = st.sampled_from(
    [
        "Başvuru", "son gün", "kayıt", "harç", "ücreti", "devam", "staj", "burs", "AKTS", "ders", "%", "yüzde",
        "TL", "₺", "lira", "gün", "iş günü", "hafta", "ay", "yıl", "saat", "Ağustos", "Eylül", "2026", "15", "1.500,50",
        "70", "15.08.2026", "31/02/2026", ".", "\n", ";", "İ", "ı", "\u0130", "\x00", "🙂",
    ]
)
_texts = st.one_of(st.text(max_size=200), st.lists(_words, max_size=40).map(" ".join))


@given(_texts)
@example("Kayıt 15.08.2026 tarihinde. Kayıt 1.08.2026.")
@example("%" * 50 + " devam")
def test_facts_never_crash_and_are_deterministic(text) -> None:
    found = facts(text)
    assert found == facts(text)
    for fact in found:
        assert fact.kind in KINDS and fact.topic and fact.value and len(fact.value) <= 64


@given(_texts, _texts)
def test_disagreement_is_symmetric(a, b) -> None:
    there = disagreements(a, b)
    back = disagreements(b, a)
    assert [(d.kind, d.topic, d.value_b, d.value_a) for d in back] == [(d.kind, d.topic, d.value_a, d.value_b) for d in there]


@given(_texts)
def test_a_passage_never_disagrees_with_itself(text) -> None:
    assert disagreements(text, text) == []


@given(st.text(max_size=100))
def test_folding_keeps_positions(text) -> None:
    assert len(fold(text)) == len(text)


def test_what_counts_as_a_disagreement() -> None:
    old = "Güz dönemi ders kaydı 15 Eylül 2026 tarihinde başlar. Katkı payı 1.500,50 TL olarak ödenir. Derslere devam zorunluluğu %70'tir."
    new = "Ders kayıtları 22.09.2026 tarihinde başlayacaktır. Katkı payı ücreti 1750 TL. Devam zorunluluğu yüzde 80."
    assert disagreements(old, new) == [
        Disagreement("amount", "ucret", "1500.5 TRY", "1750 TRY"),
        Disagreement("date", "kayit", "2026-09-15", "2026-09-22"),
        Disagreement("percent", "devam", "70%", "80%"),
    ]
    # The same values written otherwise, a date without its year, durations in other units.
    assert disagreements("Ders kaydı 15.09.2026.", "Ders kaydı 15 Eylül'de başlar.") == []
    assert disagreements("Staj 2 hafta sürer.", "Staj süresi 14 gün.") == []
    assert disagreements("Staj süresi 20 iş günüdür.", "Staj 4 hafta sürer.") == []
    assert disagreements("Staj 3 hafta sürer.", "Staj süresi 30 gün.") == [Disagreement("duration", "staj", "21 d", "30 d")]
    # A passage listing several values for a topic is not compared on it.
    assert disagreements("Kayıt 1 Eylül 2026, geç kayıt 8 Eylül 2026.", "Kayıt 3 Eylül 2026.") == []
    # No topic close enough: no fact.
    assert facts("Bu yönetmelik 12.08.2026 tarihinde yayımlandı.") == frozenset()
    # Review round 1: years are no durations, other words after a number are no units, "try" is no
    # currency, and "son basvuru" is one topic wherever it is written.
    assert disagreements("2025 yılı kayıt ücreti 100 TL.", "2026 yılı kayıt ücreti 100 TL.") == []
    assert disagreements("Staj için 2 ayrı rapor verilir.", "Staj süresi 30 gün.") == []
    assert facts("You can try 3 times to pay the fee.") == frozenset()
    assert disagreements("Son başvuru 15 Mart 2026.", "Son gün 20 Mart 2026.") == [
        Disagreement("date", "son_gun", "2026-03-15", "2026-03-20")
    ]
    # Review round 2: the common case endings still count.
    assert disagreements("Staj 20 günden az olamaz.", "Staj süresi 30 gün.") == [Disagreement("duration", "staj", "20 d", "30 d")]
    assert facts("Bu dönem 3 aynı ders alınamaz.") == frozenset()  # "ayni" is no month
    assert facts("Staj 10 gününe kadar uzar.") == frozenset({Fact("duration", "staj", "10 d")})
    assert facts("Staj 2 haftasına sığar.") == frozenset({Fact("duration", "staj", "14 d")})
    assert facts("Staj 10 iş gününe kadar uzar.") == frozenset({Fact("duration", "staj", "10 wd")})
    assert facts("Staj 10 iş gününde biter.") == frozenset({Fact("duration", "staj", "10 wd")})
    assert disagreements("Staj 2 haftadır.", "Staj süresi 3 haftalık.") == [Disagreement("duration", "staj", "14 d", "21 d")]
    assert disagreements("Mezuniyet için 240 AKTS gerekir.", "Mezuniyet için 30 AKTS gerekir.") == [
        Disagreement("count", "akts", "240 akts", "30 akts")
    ]
