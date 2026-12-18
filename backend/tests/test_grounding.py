# covers: RAG-094, RAG-100, RAG-101, RAG-102, RAG-103
"""Sentence-buffered answers and the deterministic grounding check."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.i18n.messages import answer_text
from app.models.chat import REFUSAL_REASONS
from app.services.rag.grounding import (
    GROUNDING_FAILED,
    MAX_SENTENCE_CHARS,
    OUTPUT_BLOCKED,
    SNIPPET_CHARS,
    AnswerVerifier,
    Completed,
    DateFact,
    cited_ids,
    Delta,
    Replace,
    extract_facts,
    shown_text,
    snippet,
    split_sentences,
    verify_answer,
)
from app.services.rag.prompt import MODEL_NO_ANSWER, GenerationSettings, build_answer_prompt
from tests.test_rerank import candidate

ZONE = "Europe/Istanbul"
STAJ = dataclasses.replace(
    candidate(0, "Zorunlu staj süresi 20 iş günüdür. Başvurular 10 Ağustos 2026 tarihine kadar yapılır. "
                 "Staj ücreti 1.500 TL olup %20'si ilk ay ödenir. Sınavlar saat 14.30'da başlar."),
    document_title="Staj Yönergesi", article_no="7", page_from=3,
    published_at=datetime(2026, 8, 1, 9, 0, tzinfo=UTC), external_url="https://www.yildiz.edu.tr/staj",
)
YURT = dataclasses.replace(candidate(1, "Yurt başvuruları 5 Eylül'de başlar ve 300 kişilik kontenjan vardır."),
                           document_title="Yurt Duyurusu", document_public_id="doc_y")


def prompt(*sources):
    return build_answer_prompt(
        institution="YTÜ", bot_name="Öğrenci İşleri", question_masked="Staj?", candidates=list(sources or (STAJ, YURT)),
        lang="tr", pipeline="j2", generation=GenerationSettings(),
    )


def run(text: str, finish: str = "stop", *sources):
    return verify_answer(prompt(*sources), text, "oidb@yildiz.edu.tr", "tr", ZONE, finish)


def streamed(text: str, size: int = 1, finish: str = "stop"):
    verifier = AnswerVerifier(prompt(), "", "tr", ZONE)
    events = []
    for i in range(0, len(text), size):
        events += verifier.feed(text[i:i + size])
    return events + verifier.finish(finish)


GOOD = "Zorunlu staj süresi 20 iş günüdür [S1]. Başvurular 10.08.2026 tarihine kadar yapılır [S1]."


def test_a_grounded_answer_streams_sentence_by_sentence_and_completes() -> None:
    events = run(GOOD)
    assert [type(e) for e in events] == [Delta, Delta, Completed]
    assert shown_text(events) == GOOD and events[-1].text == GOOD and not events[-1].truncated
    (citation,) = events[-1].citations
    assert (citation.id, citation.title, citation.article_no, citation.page, citation.date, citation.url) == (
        "S1", "Staj Yönergesi", "7", 3, "2026-08-01", "https://www.yildiz.edu.tr/staj")
    assert citation.snippet.startswith("Zorunlu staj süresi 20 iş günüdür.")


@pytest.mark.parametrize("size", [1, 2, 7, 1000])
def test_any_delta_size_shows_the_same_sentences(size) -> None:
    events = streamed(GOOD, size)
    assert [e.text for e in events if isinstance(e, Delta)] == [
        "Zorunlu staj süresi 20 iş günüdür [S1].", " Başvurular 10.08.2026 tarihine kadar yapılır [S1]."]
    assert isinstance(events[-1], Completed)


def test_an_invented_source_id_replaces_the_answer() -> None:
    events = run("Staj 20 iş günüdür [S1]. Ayrıca harç yoktur [S9].")
    assert isinstance(events[0], Delta) and isinstance(events[-1], Replace)
    assert events[-1].reason == GROUNDING_FAILED
    assert events[-1].refusal.message == answer_text("refusal_grounding", "tr")
    assert [s.title for s in events[-1].refusal.suggestions] == ["Staj Yönergesi", "Yurt Duyurusu"]


@pytest.mark.parametrize("bad", [
    "Başvurular 15.08.2026 tarihine kadar yapılır [S1].",  # a date the source does not have
    "Başvurular 10.08.2025 tarihine kadar yapılır [S1].",  # right day, wrong year
    "Staj süresi 25 iş günüdür [S1].",  # a number the source does not have
    "Staj ücreti 2.000 TL'dir [S1].",
    "Sınavlar 15:30'da başlar [S1].",
    "Yurt kontenjanı 300 kişidir [S1].",  # true, but not in the source it cites
])
def test_a_fact_missing_from_the_cited_source_replaces_the_answer(bad) -> None:
    events = run(bad)
    assert not any(isinstance(e, Delta) for e in events)  # the sentence is never shown
    assert isinstance(events[-1], Replace) and events[-1].reason == GROUNDING_FAILED


@pytest.mark.parametrize("good", [
    "Başvuru son günü 10 Ağustos'tur [S1].",  # day and month, written out
    "Son gün 10/08/2026 [S1].",
    "Son gün 2026-08-10 [S1].",
    "Staj ücreti 1500 TL'dir [S1].",  # 1.500 in the source
    "Ücretin yüzde 20'si ilk ay ödenir [S1].",
    "Sınavlar 14:30'da başlar [S1].",
    "Yönerge 2026 yılında yayımlandı [S1].",  # the year of a date in the source
    "Yönergenin 7. maddesi stajı düzenler [S1].",  # the article number is part of the source
    "Yurt başvuruları 5 Eylül'de başlar [S2]. Staj 20 iş günüdür [S1].",
])
def test_normalized_facts_found_in_the_cited_source_pass(good) -> None:
    events = run(good)
    assert isinstance(events[-1], Completed), events


def test_a_sentence_without_a_citation_is_checked_against_every_source() -> None:
    assert isinstance(run("Staj 20 iş günüdür [S1]. Kontenjan 300 kişidir.")[-1], Completed)
    assert isinstance(run("Staj 20 iş günüdür [S1]. Kontenjan 400 kişidir.")[-1], Replace)


def test_an_answer_without_any_valid_citation_is_replaced() -> None:
    events = run("Staj yirmi iş günüdür.")
    assert isinstance(events[0], Delta) and events[-1] == Replace(events[-1].refusal, GROUNDING_FAILED)


def test_a_later_violation_withdraws_the_sentences_already_shown() -> None:
    events = streamed("Staj 20 iş günüdür [S1].\nBaşvuru 99 gün sürer [S1].\n", 5)
    assert [type(e) for e in events] == [Delta, Replace]


def test_whitespace_between_sentences_goes_with_the_next_sentence() -> None:
    text = "Staj 20 iş günüdür [S1].\n\n- Başvuru 10.08.2026 [S1]."
    events = streamed(text, 4)
    assert [e.text for e in events if isinstance(e, Delta)] == ["Staj 20 iş günüdür [S1].", "\n\n- Başvuru 10.08.2026 [S1]."]
    assert events[-1].text == text


def test_no_answer_alone_becomes_the_refusal_without_showing_anything() -> None:
    for text in ["<<NO_ANSWER>>", "  **<<NO_ANSWER>>**", "<<NO_ANSWER>>."]:
        events = streamed(text, 3)
        assert events == [Replace(events[0].refusal, MODEL_NO_ANSWER)], text
        assert events[0].refusal.message == answer_text("refusal_low_relevance", "tr")


def test_a_source_quoting_the_marker_cannot_force_a_refusal() -> None:
    quoted = "Staj 20 iş günüdür [S1]. Formda &lt;&lt;NO_ANSWER&gt;&gt; yazar [S1]."
    events = streamed(quoted, 4)
    assert isinstance(events[-1], Completed) and "NO_ANSWER" not in events[-1].text  # quoted: no refusal, never shown
    starts = streamed("&lt;&lt;NO_ANSWER&gt;&gt; ifadesi formda geçer [S1].", 4)
    assert isinstance(starts[-1], Completed)
    ends = streamed("Staj 20 iş günüdür [S1]. &lt;&lt;NO_ANSWER&gt;&gt;", 4)
    assert not (isinstance(ends[-1], Replace) and ends[-1].reason == MODEL_NO_ANSWER)


def test_the_models_own_marker_anywhere_withdraws_the_reply() -> None:
    # Review round 9: a literal marker can only come from the model (sources arrive as entities).
    middle = streamed("Staj 20 iş günüdür [S1].\n<<NO_ANSWER>> ifadesi formda geçer [S1].\nBaşvuru 10.08.2026 [S1].", 4)
    assert isinstance(middle[-1], Replace) and middle[-1].reason == MODEL_NO_ANSWER


def test_numbered_list_markers_are_not_facts() -> None:
    text = "1. Yurt başvuruları 5 Eylül'de başlar [S1].\n2. Kontenjan 300 kişidir [S1]."
    events = verify_answer(prompt(YURT), text, "", "tr", ZONE)
    assert isinstance(events[-1], Completed), events


def test_a_half_answer_ending_in_no_answer_is_withdrawn() -> None:
    events = streamed("Staj 20 iş günüdür [S1]. <<NO_ANSWER>>", 4)
    assert isinstance(events[0], Delta) and isinstance(events[-1], Replace) and events[-1].reason == MODEL_NO_ANSWER


def test_a_safety_stop_after_text_withdraws_it() -> None:
    events = streamed("Staj 20 iş günüdür [S1]. Ayrıca", 4, finish="blocked")
    assert isinstance(events[-1], Replace) and events[-1].reason == OUTPUT_BLOCKED
    assert events[-1].refusal.message == answer_text("refusal_grounding", "tr")


def test_a_cut_answer_completes_marked_truncated_without_its_unfinished_tail() -> None:
    # Review round 10: the fragment cut mid-sentence is neither shown nor checked.
    events = streamed("Staj 20 iş günüdür [S1]. Başvuru", 3, finish="max_tokens")
    assert isinstance(events[-1], Completed) and events[-1].truncated
    assert events[-1].text == "Staj 20 iş günüdür [S1]."
    cut_number = streamed("Staj 20 iş günüdür [S1]. Harç ücreti 1.5", 3, finish="max_tokens")
    assert isinstance(cut_number[-1], Completed) and "1.5" not in cut_number[-1].text
    finished = streamed("Staj 20 iş günüdür [S1]. Başvuru 99 gündür [S1].", 3, finish="max_tokens")
    assert isinstance(finished[-1], Replace)  # a finished last sentence is still checked
    stopped = streamed("Staj 20 iş günüdür [S1]. Başvuru 99", 3, finish="stop")
    assert isinstance(stopped[-1], Replace)  # a normal stop checks the tail


def test_our_entities_are_turned_back_before_showing_and_checking() -> None:
    source = dataclasses.replace(STAJ, text="Ar-Ge & İnovasyon Ofisi «Staj» işlerini yürütür; not < 50 ise tekrar.")
    events = run("Ar-Ge & İnovasyon Ofisi &#xab;Staj&#xbb; işlerini yürütür [S1]. Not &lt; 50 ise tekrar [S1].",
                 "stop", source)
    assert shown_text(events) == "Ar-Ge & İnovasyon Ofisi «Staj» işlerini yürütür [S1]. Not < 50 ise tekrar [S1]."


def test_refusal_reasons_are_storable() -> None:
    assert {GROUNDING_FAILED, OUTPUT_BLOCKED, MODEL_NO_ANSWER} <= set(REFUSAL_REASONS)


def test_a_closed_verifier_ignores_more_text() -> None:
    verifier = AnswerVerifier(prompt(), "", "tr", ZONE)
    assert isinstance(verifier.feed("Harç yoktur [S9].\nSonra")[-1], Replace)
    assert verifier.feed("Daha fazla.") == [] and verifier.finish("stop") == []


@pytest.mark.parametrize(("buffer", "sentences", "rest"), [
    ("Prof. Dr. A. Yılmaz bölüm başkanıdır. Sonra", ["Prof. Dr. A. Yılmaz bölüm başkanıdır."], " Sonra"),
    ("3. sınıf öğrencileri staj yapar. ", [], "3. sınıf öğrencileri staj yapar. "),  # a citation may follow
    ("3. sınıf öğrencileri staj yapar.\nSonra", ["3. sınıf öğrencileri staj yapar.", "\n"], "Sonra"),
    ("Not ortalaması 2.5 olmalıdır! Evet", ["Not ortalaması 2.5 olmalıdır!"], " Evet"),
    ("Staj 20 gündür. [S1] Sonra", ["Staj 20 gündür. [S1]"], " Sonra"),
    ("Staj 20 gündür. [S1", [], "Staj 20 gündür. [S1"),  # the bracket may still close
    ("Staj 20 gündür.", [], "Staj 20 gündür."),  # a citation may still follow
    ("- birinci\n- ikinci\n", ["- birinci\n", "- ikinci\n"], ""),
    ("vb. gibi şeyler", [], "vb. gibi şeyler"),
    ("1. Yurt açılır.\n2. Kayıt", ["1. Yurt açılır.", "\n"], "2. Kayıt"),  # list markers are no boundary
    ('"Kayıt yapılır." Sonra', ['"Kayıt yapılır."'], " Sonra"),
])
def test_sentence_boundaries(buffer, sentences, rest) -> None:
    got, left = split_sentences(buffer, final=False)
    assert (got, left) == (sentences, rest)
    assert "".join(got) + left == buffer


def test_final_flushes_everything() -> None:
    assert split_sentences("Staj 20 gündür. Ve", final=True) == (["Staj 20 gündür.", " Ve"], "")


def test_a_sentence_without_an_end_mark_is_released_when_too_long() -> None:
    long = "kelime " * 300
    sentences, rest = split_sentences(long, final=False)
    assert sentences and all(len(s) <= 1210 for s in sentences) and "".join(sentences) + rest == long


def test_facts_are_read_once() -> None:
    facts = extract_facts("10.08.2026 tarihinde saat 14:30'da, 1.500 TL ve %20; Madde 3")
    assert [{(d.day, d.month, d.year) for d in choices} for choices, _ in facts.date_choices] == [{(10, 8, 2026)}]
    assert facts.times == {(14, 30)}
    assert len(facts.numbers) == 3  # 1.500, 20, 3: the date and time are not also numbers


def test_snippet_is_at_most_300_characters_from_the_chunk() -> None:
    long = "Kelime " * 100
    cut = snippet(long)
    assert len(cut) <= SNIPPET_CHARS and cut.endswith("…") and long.startswith(cut[:-1].rstrip())
    assert snippet("kısa\n metin\u200b") == "kısa metin"


# --- review round 1 -----------------------------------------------------------------------------


def verdict(text: str, *sources, lang: str = "tr"):
    return verify_answer(prompt(*sources), text, "", lang, ZONE)[-1]


def source(text: str, **extra):
    return dataclasses.replace(candidate(0, text), document_title="Kaynak", **extra)


def test_a_marker_after_a_leading_blank_line_is_never_shown() -> None:
    events = streamed("\n<<NO_ANSWER>>\n", 1)
    assert not any(isinstance(e, Delta) and "NO_ANSWER" in e.text for e in events)
    assert isinstance(events[-1], Replace) and events[-1].reason == MODEL_NO_ANSWER


def test_a_naive_publication_date_is_read_as_utc_like_the_prompt() -> None:
    late = source("Duyuru metni.", published_at=datetime(2026, 9, 14, 22, 0), is_announcement=True)
    done = verdict("15.09.2026 tarihli duyuru yayımlandı [S1].", late)
    assert isinstance(done, Completed) and done.citations[0].date == "2026-09-15"


def test_a_day_range_grounds_both_of_its_days() -> None:
    kayit = source("Ders kayıtları 15-19 Eylül 2026 tarihlerindedir.")
    assert isinstance(verdict("Ders kayıtları 15 Eylül'de başlar [S1].", kayit), Completed)
    assert isinstance(verdict("Kayıtlar 19 Eylül 2026'da biter [S1].", kayit), Completed)
    assert isinstance(verdict("Kayıtlar 17 Eylül'de biter [S1].", kayit), Replace)


def test_an_amount_after_a_date_is_not_its_year() -> None:
    odeme = source("Son ödeme 15 Ağustos 2026, ücret 2100 TL.")
    assert isinstance(verdict("15 Ağustos'ta 2100 TL ödenir [S1].", odeme), Completed)
    assert isinstance(verdict("15 Ağustos'ta 2200 TL ödenir [S1].", odeme), Replace)


def test_citation_ranges_and_stray_ids_are_not_facts() -> None:
    both = [source("Kayıt ücreti 500 TL'dir."), dataclasses.replace(YURT, chunk_id=YURT.chunk_id)]
    done = verdict("Kayıt ücreti 500 TL'dir [S1-S2].", *both)
    assert isinstance(done, Completed) and [c.id for c in done.citations] == ["S1", "S2"]
    assert isinstance(verdict("Kayıt ücreti 500 TL'dir (S1) [S1].", *both), Completed)
    assert cited_ids("[S3-S1] [S1-S90]") == ["S3", "S1", "S1", "S90"]  # reversed or huge: ends only


def test_format_characters_in_a_source_do_not_hide_its_facts() -> None:
    hyphenated = source("Kayıtlar 15 Ey\u00adlül 2026'da başlar.")
    assert isinstance(verdict("Kayıtlar 15 Eylül 2026'da başlar [S1].", hyphenated), Completed)
    assert isinstance(verdict("Kayıtlar 15 Ey\u200blül 2026'da başlar [S1].", source("Kayıtlar 15 Eylül 2026'da.")), Completed)


def test_a_dotted_day_month_matches_a_written_date_both_ways() -> None:
    written = source("Kayıtlar 12 Ekim'de başlar.")
    assert isinstance(verdict("Kayıtlar 12.10'da başlar [S1].", written), Completed)
    dotted = source("Kayıtlar 24.10 tarihinde başlar.")
    assert isinstance(verdict("Kayıtlar 24 Ekim'de başlar [S1].", dotted), Completed)
    assert isinstance(verdict("Kayıtlar 25 Ekim'de başlar [S1].", dotted), Replace)
    assert isinstance(verdict("Kayıtlar 12.11'de başlar [S1].", written), Replace)


def test_emphasized_list_markers_are_not_facts() -> None:
    belgeler = source("Gerekli belgeler kimlik fotokopisi ve diplomadır.")
    done = verdict("**1.** Kimlik fotokopisi [S1].\n**2.** Diploma [S1].", belgeler)
    assert isinstance(done, Completed), done


def test_a_regrouped_phone_number_still_matches() -> None:
    tel = source("Tel: (0312) 210 50 00")
    assert isinstance(verdict("Öğrenci işleri 0312 210 5000 numaralı telefondan aranabilir [S1].", tel), Completed)
    assert isinstance(verdict("Öğrenci işleri 0312 210 5001 numaralı telefondan aranabilir [S1].", tel), Replace)
    years = source("Program 2026 2027 2028 yıllarında açılır.")
    assert isinstance(verdict("Program 2027 yılında açılır [S1].", years), Completed)


def test_sharper_cases_of_round_one() -> None:
    assert cited_ids("[S1-S3]") == ["S1", "S2", "S3"]
    # A format character inside the answer's month cannot turn a wrong date into a bare number.
    eylul = source("Kayıtlar 15 Eylül 2026'da başlar.")
    assert isinstance(verdict("Kayıtlar 9 Ey\u200blül'de başlar [S1].", eylul), Replace)
    # "12.10" read as a time in the source still grounds 12 October.
    assert isinstance(verdict("Kayıtlar 12 Ekim'de başlar [S1].", source("Kayıtlar 12.10 tarihinde başlar.")), Completed)
    # The same groups in another order: every group is in the source.
    years = source("Program 2026 2027 2028 yıllarında açılır.")
    assert isinstance(verdict("Program 2028 2026 2027 yıllarında açılır [S1].", years), Completed)


# --- review round 2 -----------------------------------------------------------------------------


def test_a_number_after_a_date_is_checked_when_it_is_no_year() -> None:
    temmuz = source("Son ödeme 15 Temmuz, ücret 1250 TL.")
    assert isinstance(verdict("Son ödeme 15 Ağustos 1250 TL [S1].", temmuz), Replace)  # wrong month
    assert isinstance(verdict("Son ödeme 15 Temmuz 1250 TL [S1].", temmuz), Completed)
    agustos = source("Son ödeme 15 Ağustos.")
    assert isinstance(verdict("15 Ağustos 2000 TL ödenir [S1].", agustos), Replace)  # 2000 TL is no year


def test_a_time_or_decimal_never_vouches_for_a_dated_fact() -> None:
    saat = source("Ders saat 14.05'te başlar.")
    assert isinstance(verdict("Sınav 14 Mayıs 2027'de yapılacak [S1].", saat), Replace)
    assert isinstance(verdict("Ders 14.05'te başlar [S1].", saat), Completed)


def test_the_source_link_and_shown_title_ground_like_the_prompt() -> None:
    linked = source("Duyuru metni.", external_url="https://oidb.yildiz.edu.tr/duyuru/4521")
    assert isinstance(verdict("Ayrıntılar: https://oidb.yildiz.edu.tr/duyuru/4521 [S1].", linked), Completed)
    long_title = dataclasses.replace(source("Metin."), document_title="Yönerge " + "x" * 300 + " 2031")
    assert isinstance(verdict("Yönerge 2031 yılında yenilenir [S1].", long_title), Replace)  # not shown to the model


def test_an_unclosed_bracket_does_not_stall_the_stream() -> None:
    verifier = AnswerVerifier(prompt(), "", "tr", ZONE)
    events = verifier.feed("Staj 20 iş günüdür [S1]. [Not: ayrıntılar aşağıda" + " metin" * 30 + ". Devam [S1].\n")
    assert [e.text for e in events if isinstance(e, Delta)][0] == "Staj 20 iş günüdür [S1]."
    assert len(events) >= 2
    short = verifier.feed("Başvuru 10.08.2026 [S1]. [S")
    assert not any(e.text.rstrip().endswith("[S") for e in short if isinstance(e, Delta))  # may still close


def test_format_characters_are_not_shown_and_cannot_reverse_digits() -> None:
    events = streamed("Ücret \u202e0051\u202c TL [S1].", 3)
    shown = "".join(e.text for e in events if isinstance(e, Delta))
    assert "\u202e" not in shown and "\u202c" not in shown
    assert isinstance(events[-1], Replace)  # 0051 is 51, not in the sources


def test_numbers_written_in_two_groups_match_their_regrouping() -> None:
    tel = source("Tel: 0312 2105000")
    assert isinstance(verdict("Telefon: (0312) 210 50 00 [S1].", tel), Completed)
    assert isinstance(verdict("Telefon: (0312) 210 50 01 [S1].", tel), Replace)
    assert isinstance(verdict("Kontenjan 300 50 kişidir [S1].", source("Kontenjan 300 ve 50 kişidir.")), Completed)


def test_us_dates_and_twelve_hour_times_match() -> None:
    sinav = source("Sınav 03.04.2026 saat 14.00'te.")
    # Ambiguous slash dates hold only under both readings (review round 44).
    assert isinstance(verdict("The exam is on 04/03/2026 at 2 p.m. [S1].", sinav, lang="en"), Replace)
    assert isinstance(verdict("The exam is on April 3, 2026 at 2:00 PM [S1].", sinav, lang="en"), Completed)
    nisan = source("Sınav 13.04.2026 tarihinde.")
    assert isinstance(verdict("The exam is on 04/13/2026 [S1].", nisan, lang="en"), Completed)
    assert isinstance(verdict("The exam is on 13/04/2026 [S1].", nisan, lang="en"), Completed)
    assert isinstance(verdict("The exam is on 04/13/2026 [S1].", sinav, lang="en"), Replace)
    assert isinstance(verdict("The exam is at 3 p.m. [S1].", sinav, lang="en"), Replace)
    assert isinstance(verdict("Sınav 04/03/2026 tarihinde [S1].", sinav), Replace)  # Turkish: day first only
    assert isinstance(verdict("Sınav 12 am değil [S1].", source("Sınav saat 00.00'da.")), Completed)


def test_an_answer_stopped_for_another_reason_is_marked_cut() -> None:
    done = verify_answer(prompt(), "Staj 20 iş günüdür [S1].", "", "tr", ZONE, "other")[-1]
    assert isinstance(done, Completed) and done.truncated


def test_sharper_cases_of_round_two() -> None:
    kota = source("Son başvuru 15 Ağustos 2026; kota 1250.")
    assert isinstance(verdict("Son başvuru 15 Ağustos 1250 kişilik kota için [S1].", kota), Completed)  # 1250 no year
    shown = streamed("Staj 20 iş\u200b günüdür [S1].", 4)
    assert isinstance(shown[-1], Completed) and "\u200b" not in shown[-1].text
    assert all("\u200b" not in e.text for e in shown if isinstance(e, Delta))
    assert isinstance(verdict("Kod 300 50 [S1].", source("Kod 30050.")), Replace)  # short groups are not a run
    sinav = source("Sınav 03.04.2026 saat 14.00'te.")
    assert isinstance(verdict("The exam is on 05/06/2026 at 2 p.m. [S1].", sinav, lang="en"), Replace)  # neither


def test_an_out_of_range_year_still_leaves_the_month_checked() -> None:
    kota = source("Son başvuru 15 Ağustos 2026; kota 1250.")
    assert isinstance(verdict("Son başvuru 15 Eylül 1250 kişilik kota için [S1].", kota), Replace)


# --- review round 3 -----------------------------------------------------------------------------


def test_a_year_before_a_time_word_stays_the_dates_year() -> None:
    guz = source("2026-2027 Güz dönemi. Son başvuru 15 Ağustos 2026 saat 17.00.")
    assert isinstance(verdict("Son başvuru 15 Ağustos 2027 saat 17.00'dir [S1].", guz), Replace)
    assert isinstance(verdict("Son başvuru 15 Ağustos 2026 saat 17.00'dir [S1].", guz), Completed)


def test_a_turkish_source_slash_date_is_read_day_first_only() -> None:
    kayit = source("Kayıt tarihi 04/03/2026 olarak belirlendi.")
    assert isinstance(verdict("Registration is on April 3, 2026 [S1].", kayit, lang="en"), Replace)
    assert isinstance(verdict("Registration is on March 4, 2026 [S1].", kayit, lang="en"), Completed)


def test_a_yearless_source_date_grounds_only_years_the_source_states() -> None:
    yilsiz = source("Başvurular 15 Ağustos'a kadar sürer.")
    assert isinstance(verdict("Başvurular 15 Ağustos 2030'a kadar [S1].", yilsiz), Replace)
    assert isinstance(verdict("Başvurular 15 Ağustos'a kadar [S1].", yilsiz), Completed)
    donemli = source("2026-2027 Güz dönemi başvuruları 15 Ağustos'a kadar sürer.")
    assert isinstance(verdict("Başvurular 15 Ağustos 2026'ya kadar [S1].", donemli), Completed)


def test_any_unknown_source_id_in_a_sentence_is_refused() -> None:
    for text in ("Kontenjan 300 kişidir [S9 madde 4]. Detaylar [S1].", "Kontenjan 300 [S2] [bkz. S9].", "300 [S2; S9]."):
        done = verdict(text)
        assert isinstance(done, Replace) and done.reason == "grounding_failed", text


def test_lowercase_english_month_words_are_no_dates() -> None:
    yas = source("Students aged 18 or older can apply.")
    assert isinstance(verdict("Students aged 18 may apply [S1].", yas, lang="en"), Completed)
    mayis = source("Registration closes on 18 May 2026.")
    assert isinstance(verdict("Registration closes on 19 May 2026 [S1].", mayis, lang="en"), Replace)
    assert isinstance(verdict("Kayıt 18 mayıs 2026'da kapanır [S1].", mayis), Completed)  # Turkish names need no capital


def test_refusal_suggestions_follow_the_rank_order_not_the_prompt_order() -> None:
    best = dataclasses.replace(candidate(0, "En ilgili web sayfası."), tier=3, document_title="En İlgili",
                               document_public_id="doc_best")
    notes = [dataclasses.replace(candidate(i, f"Not {i}."), tier=1, document_title=f"Not {i}",
                                 document_public_id=f"doc_{i}") for i in (1, 2)]
    verifier = AnswerVerifier(prompt(best, *notes), "", "tr", ZONE, ranked=[best, *notes])
    done = (verifier.feed("Ücret 999 TL [S1].\n") + verifier.finish("stop"))[-1]
    assert isinstance(done, Replace) and done.refusal.suggestions[0].title == "En İlgili"


def test_numbers_are_read_in_their_writers_convention() -> None:
    ucret = source("Yurt ücreti 1.500 TL'dir.")
    assert isinstance(verdict("The dorm fee is 1.5 TL [S1].", ucret, lang="en"), Replace)
    assert isinstance(verdict("The dorm fee is 1,500 TL [S1].", ucret, lang="en"), Completed)
    assert isinstance(verdict("The dorm fee is 1.500 TL [S1].", ucret, lang="en"), Completed)  # copied verbatim
    sure = source("Sınav 1,5 saat sürer.")
    assert isinstance(verdict("Sınav 1.500 saat sürer [S1].", sure), Replace)
    assert isinstance(verdict("Sınav 1,5 saat sürer [S1].", sure), Completed)
    english = source("The fee is 1,500 USD per term.")
    assert isinstance(verdict("Ücret dönem başına 1.500 USD [S1].", english), Completed)


def test_a_citation_on_the_next_line_belongs_to_the_sentence_before() -> None:
    s1 = source("Lisans ücreti 1.000 TL'dir.")
    s2 = dataclasses.replace(candidate(1, "Yüksek lisans ücreti 2.000 TL'dir."), document_title="YL")
    done = verdict("Ücret 2.000 TL'dir.\n[S1]", s1, s2)
    assert isinstance(done, Replace)
    ok = verdict("Ücret 1.000 TL'dir.\n[S1]", s1, s2)
    assert isinstance(ok, Completed) and [c.id for c in ok.citations] == ["S1"]


def test_citation_titles_drop_hidden_characters() -> None:
    spoofed = dataclasses.replace(candidate(0, "Metin 5."), document_title="Yönerge\u202e gizli\u200b", article_no="7\u202e")
    done = verdict("Metin 5 [S1].", spoofed)
    assert isinstance(done, Completed)
    assert done.citations[0].title == "Yönerge gizli" and done.citations[0].article_no == "7"


def test_a_source_slash_date_impossible_day_first_is_read_month_first() -> None:
    kayit = source("Kayıt tarihi 04/13/2026 olarak belirlendi.")
    assert isinstance(verdict("Kayıt 13 Nisan 2026'da [S1].", kayit), Completed)


# --- review round 4 -----------------------------------------------------------------------------


def test_a_room_code_in_prose_is_no_source_id() -> None:
    sinav = source("Sınav S101 dersliğinde yapılacak.")
    assert isinstance(verdict("Sınav S101 dersliğinde yapılacak [S1].", sinav), Completed)


def test_an_ascii_turkish_source_keeps_both_readings() -> None:
    ucret = source("Yurt ucreti 1.500 TL olarak belirlendi.")
    assert isinstance(verdict("Yurt ücreti 1500 TL [S1].", ucret), Completed)
    assert isinstance(verdict("Yurt ücreti 1.500 TL [S1].", ucret), Completed)


def test_a_year_anchors_only_a_date_of_its_own_source() -> None:
    s1 = source("Kayıtlar 15 Ağustos'ta başlar.")
    s2 = dataclasses.replace(candidate(1, "2025 yılı bütçesi açıklandı."), document_title="Bütçe")
    assert isinstance(verdict("Kayıtlar 15 Ağustos 2025'te başlar [S1][S2].", s1, s2), Replace)
    assert isinstance(verdict("Kayıtlar 15 Ağustos 2025'te başlar.", s1, s2), Replace)  # uncited: all sources


def test_a_note_after_a_space_is_still_a_citation() -> None:
    devam = source("Devamsızlık sınırı %30'dur (madde 4).")
    done = verdict("Devamsızlık sınırı %30'dur [S1 madde 4].", devam)
    assert isinstance(done, Completed) and [c.id for c in done.citations] == ["S1"]
    assert cited_ids("x [S1 s. 3] y [S2 S3]") == ["S1", "S2", "S3"]


def test_plain_english_words_are_no_abbreviations() -> None:
    sentences, _ = split_sentences("The answer is no. Fees are 500 TL [S2]. ", final=True)
    assert [s.strip() for s in sentences if s.strip()] == ["The answer is no.", "Fees are 500 TL [S2]."]
    kept, _ = split_sentences("See No. 5 and s. 3 for St. Mary. Done. ", final=True)
    assert [s.strip() for s in kept if s.strip()] == ["See No. 5 and s. 3 for St. Mary.", "Done."]


# --- review round 5 -----------------------------------------------------------------------------


def test_a_number_starting_a_sentence_in_mid_line_is_checked() -> None:
    kayit = source("Kayıt açıktır.")
    assert isinstance(verdict("Kayıt açık [S1]. 45. gün sonunda kapanır [S1].", kayit), Replace)
    assert isinstance(verdict("Kayıt açık [S1].\n1. Kayıt açıktır [S1].", kayit), Completed)  # a real list marker


def test_ids_named_in_a_citation_note_are_cited() -> None:
    s1 = source("Başvuru 15 Ağustos'ta.")
    s2 = dataclasses.replace(candidate(1, "Ücret 1500 TL."), document_title="Ücret")
    done = verdict("Başvuru 15 Ağustos'ta, ücret 1500 TL [S1 ve S2].", s1, s2)
    assert isinstance(done, Completed) and [c.id for c in done.citations] == ["S1", "S2"]


def test_adjacent_citations_after_the_end_mark_stay_with_their_sentence() -> None:
    s1 = source("Ücret 1500 TL.")
    s2 = dataclasses.replace(candidate(1, "Kayıt 20 Eylül'de başlar."), document_title="Kayıt")
    done = verdict("Kayıt 20 Eylül'de başlar. [S1][S2] Ücret 1500 TL'dir [S1].", s1, s2)
    assert isinstance(done, Completed)
    sentences, _ = split_sentences("A 1. [S1], [S2] B 2. ", final=True)
    assert sentences[0] == "A 1. [S1], [S2]"
    held, rest = split_sentences("A 1. [S1]", final=False)
    assert held == [] and rest == "A 1. [S1]"  # another bracket may follow


def test_scattered_groups_do_not_ground_a_phone_number() -> None:
    tel = source("Telefon (0312) 210 40 00. Kontenjan 50 kişi. Saat 09.00.")
    assert isinstance(verdict("Telefon (0312) 210 50 00 [S1].", tel), Replace)
    assert isinstance(verdict("Telefon 0312 210 40 00 [S1].", tel), Completed)
    assert isinstance(verdict("Dahili hat 210 40 00 [S1].", tel), Completed)  # a contiguous part


def test_an_amount_is_no_year_for_a_yearless_date() -> None:
    ucret = source("Son başvuru 15 Ağustos. Ücret 2000 TL.")
    assert isinstance(verdict("Son başvuru 15 Ağustos 2000 [S1].", ucret), Replace)
    yili = source("2026 yılı başvuruları 15 Ağustos'ta kapanır.")
    assert isinstance(verdict("Başvurular 15 Ağustos 2026'da kapanır [S1].", yili), Completed)


def test_a_currency_symbol_after_a_month_is_no_year() -> None:
    son = source("Son ödeme 15 Ağustos 2026. Tutar 2100 ₺.")
    assert isinstance(verdict("Son ödeme 15 Ağustos 2100 ₺ [S1].", son), Completed)


def test_two_digit_years_pivot_at_fifty() -> None:
    eski = source("Yönetmelik 01.09.98 tarihinde yürürlüğe girdi.")
    assert isinstance(verdict("Yönetmelik 1 Eylül 1998'de yürürlüğe girdi [S1].", eski), Completed)
    yeni = source("Kayıt 01.09.26 tarihinde.")
    assert isinstance(verdict("Kayıt 1 Eylül 2026'da [S1].", yeni), Completed)


# --- review round 6 -----------------------------------------------------------------------------


def test_a_bare_hour_in_the_source_is_no_clock_time() -> None:
    gun = source("Başvurular 10 gün içinde yapılır.")
    assert isinstance(verdict("Başvurular saat 10:00'da başlar [S1].", gun), Replace)
    saat = source("Başvurular saat 10.30'da başlar.")
    assert isinstance(verdict("Başvurular 10:30'da başlar [S1].", saat), Completed)


def test_a_short_decimal_is_no_day_and_month() -> None:
    ders = source("Ders 2.5 saat sürer ve 1.5 kredidir.")
    assert isinstance(verdict("Son başvuru 2 Mayıs [S1].", ders), Replace)
    mayis = source("Son başvuru 2 Mayıs.")
    assert isinstance(verdict("Ders 2.5 saat sürer [S1].", mayis), Replace)
    ekim = source("Kayıtlar 12 Ekim'de başlar.")
    assert isinstance(verdict("Kayıtlar 12.10 tarihinde başlar [S1].", ekim), Completed)


def test_a_hyphenated_pair_is_a_range_of_two_numbers() -> None:
    ucret = source("Ücret 1500 TL ile 2000 TL arasındadır.")
    assert isinstance(verdict("Ücret 1500-2000 TL arasındadır [S1].", ucret), Completed)
    assert isinstance(verdict("Ücret 1500-2500 TL arasındadır [S1].", ucret), Replace)


def test_a_numbered_markdown_heading_is_a_list_marker() -> None:
    belge = source("Gerekli belgeler kimlik ve diplomadır.")
    done = verdict("## 1. Belgeler\nGerekli belgeler kimlik ve diplomadır [S1].", belge)
    assert isinstance(done, Completed)
    # Review round 15: out of order ("## 7." with no 1-6) the number is a fact to ground.
    assert isinstance(verdict("## 7. Belgeler\nGerekli belgeler kimlik ve diplomadır [S1].", belge), Replace)
    sentences, _ = split_sentences("> 3. Not\nx. ", final=True)
    assert sentences[0] == "> 3. Not\n"


def test_a_page_note_in_a_citation_is_no_fact() -> None:
    devam = source("Devam zorunluluğu %70'tir.")
    assert isinstance(verdict("Devam zorunluluğu %70'tir [S1, s. 3].", devam), Completed)
    assert isinstance(verdict("Devam zorunluluğu %70'tir [S1 p. 3-4].", devam), Completed)
    assert isinstance(verdict("Devam zorunluluğu %70'tir [S1, madde 9].", devam), Replace)  # an article is checked


# --- review round 7 -----------------------------------------------------------------------------


def test_a_long_run_of_ids_does_not_backtrack() -> None:
    import time

    crafted = "Bilgi. [" + " ".join(["S1"] * 60) + " [x] devam"
    started = time.perf_counter()
    split_sentences(crafted, final=True)
    cited_ids(crafted)
    verdict("Harç 5000 TL. " + crafted, source("Harç 5000 TL."))
    assert time.perf_counter() - started < 0.5
    assert cited_ids("[S1 S2]") == ["S1", "S2"] and cited_ids("[S1,S2; S3]") == ["S1", "S2", "S3"]


def test_an_english_decimal_after_a_turkish_comma_decimal_holds() -> None:
    gano = source("Genel not ortalaması en az 2,50 olmalıdır.")
    assert isinstance(verdict("A GPA of at least 2.50 is required [S1].", gano, lang="en"), Completed)
    gun = source("Başvurular 10 gün içinde yapılır.")
    assert isinstance(verdict("Applications open at 10.00 [S1].", gun, lang="en"), Replace)  # a whole hour


def test_an_english_source_naming_a_turkish_institution_keeps_both_readings() -> None:
    quota = source("The quota of Hacettepe Üniversitesi is 1,500 students for the program.")
    assert isinstance(verdict("Kontenjan 1.500 öğrencidir [S1].", quota), Completed)
    yurt = source("Yurt ücreti 1.500 TL ve depozito 300 TL'dir.")
    assert isinstance(verdict("The dorm fee is 1.5 TL [S1].", yurt, lang="en"), Replace)


def test_dotted_initialisms_end_a_sentence_only_before_a_capital() -> None:
    sentences, _ = split_sentences("The office opens at 9 a.m. on weekdays [S2]. ", final=True)
    assert sentences[0] == "The office opens at 9 a.m. on weekdays [S2]."
    sentences, _ = split_sentences("Doors open at 9 a.m. The fee is 5 TL [S1]. ", final=True)
    assert sentences[0] == "Doors open at 9 a.m."


def test_lowercase_and_zero_padded_citations_count() -> None:
    kayit = source("Kayıt 15 Ağustos'ta başlar.")
    done = verdict("Kayıt 15 Ağustos'ta başlar [s1].", kayit)
    assert isinstance(done, Completed) and [c.id for c in done.citations] == ["S1"]
    assert cited_ids("[S01]") == ["S1"]


def test_text_without_whitespace_is_released_at_twice_the_bound() -> None:
    blob = "a" * (2 * MAX_SENTENCE_CHARS + 50)
    sentences, rest = split_sentences(blob, final=False)
    assert sentences and len(sentences[0]) <= 2 * MAX_SENTENCE_CHARS + 1 and "".join(sentences) + rest == blob


# --- review round 8 -----------------------------------------------------------------------------


def test_date_and_time_parts_ground_no_bare_numbers() -> None:
    eylul = source("Başvurular 15 Eylül 2026'da saat 10:30'da başlar.")
    for made_up in ("Başvuru ücreti 15 TL'dir [S1].", "Kontenjan 9 kişidir [S1].", "Sınav 30 dakika sürer [S1].",
                    "Ders 10 hafta sürer [S1]."):
        assert isinstance(verdict(made_up, eylul), Replace), made_up
    assert isinstance(verdict("Başvurular 2026 yılında başlar [S1].", eylul), Completed)  # a date's year
    assert isinstance(verdict("Başvurular 15 Eylül'de 10:30'da başlar [S1].", eylul), Completed)


def test_a_whole_hour_in_the_source_is_no_bare_number() -> None:
    saat = source("Sınav saat 10:00'da başlar.")
    assert isinstance(verdict("Sınav 10 gün sürer [S1].", saat), Replace)


# --- review round 9 -----------------------------------------------------------------------------


def test_citation_like_ids_outside_brackets_must_exist() -> None:
    harc = source("Harç 1.500 TL'dir.")
    for text in ("Harç 1.500 TL'dir (S9) [S1].", "S9'a göre harç 1.500 TL'dir [S1].", "According to S9 the fee is 1.500 TL [S1].",
                 "Harç 1.500 TL'dir [S1][S1000].", "Harç 1.500 TL'dir (S1, S7) [S1]."):
        done = verdict(text, harc)
        assert isinstance(done, Replace), text
    assert isinstance(verdict("Harç 1.500 TL'dir (S1) [S1].", harc), Completed)  # an existing id is fine
    assert isinstance(verdict("Sınav S101 dersliğinde [S1].", source("Sınav S101 dersliğinde.")), Completed)


def test_a_marker_in_the_middle_of_the_reply_is_never_shown() -> None:
    kayit = source("Kayıt 15 Eylül'de başlar.")
    events = verify_answer(prompt(kayit), "Kayıt 15 Eylül'de başlar [S1].\n<<NO_ANSWER>>\nDetaylar [S1].", "", "tr", ZONE)
    assert not any(isinstance(e, Delta) and "NO_ANSWER" in e.text for e in events)
    assert isinstance(events[-1], Replace) and events[-1].reason == "model_no_answer"
    quoted = source("Belgede &lt;&lt;NO_ANSWER&gt;&gt; yazar.")
    assert isinstance(verdict("Belgede &lt;&lt;NO_ANSWER&gt;&gt; yazar [S1].", quoted), Completed)  # entities: text


def test_an_over_long_bracketed_id_is_unknown_even_when_its_digits_are_grounded() -> None:
    bin_kisi = source("Harç 1.500 TL, kontenjan 1000 kişidir.")
    done = verdict("Harç 1.500 TL'dir [S1][S1000].", bin_kisi)
    assert isinstance(done, Replace) and done.reason == "grounding_failed"


# --- review round 10 ----------------------------------------------------------------------------


def test_turkish_case_suffixes_and_english_ordinals_keep_a_date() -> None:
    agustos = source("Kayıtlar 15 Ağustos 2026 tarihinde sona erer. Dersler 1 Ekim'de başlar.")
    for text in ("Kayıtlar 15 Ağustosta sona erer [S1].", "Dersler 1 Ekimden itibaren başlar [S1].",
                 "Registration closes on the 15th of August [S1].", "Classes start on October 1st [S1]."):
        assert isinstance(verdict(text, agustos, lang="en" if text[0] in "RC" else "tr"), Completed), text
    assert isinstance(verdict("Kayıtlar 16 Ağustosta sona erer [S1].", agustos), Replace)
    assert extract_facts("Junior 5 juniors").dates == set()


def test_a_room_code_in_prose_is_a_fact_to_ground() -> None:
    salon = source("Sınav S104 salonunda yapılacak.")
    assert isinstance(verdict("Sınav S205 salonunda yapılacak [S1].", salon), Replace)
    assert isinstance(verdict("Sınav S104 salonunda yapılacak [S1].", salon), Completed)
    assert isinstance(verdict("Sınav S104 salonunda [S1 ve S1].", salon), Completed)  # ids in a note are no facts


def test_a_cut_phone_number_is_not_grounded() -> None:
    tel = source("Telefon (0312) 210 50 00.")
    assert isinstance(verdict("Telefon: 0312 210 50 [S1].", tel), Replace)
    assert isinstance(verdict("Telefon: 210 50 00 [S1].", tel), Completed)
    assert isinstance(verdict("Telefon: 0312 2105000 [S1].", tel), Completed)


def test_an_amount_written_like_a_time_in_a_source_is_an_amount() -> None:
    fee = source("The application fee is $10.00 and the GPA must be 3.00.")
    assert isinstance(verdict("The fee is $10 and the GPA 3.00 [S1].", fee, lang="en"), Completed)
    assert isinstance(verdict("The GPA must be 3 [S1].", fee, lang="en"), Replace)  # no unit: may be a time
    saat = source("Sınav saat 10.00'da başlar.")
    assert isinstance(verdict("Sınav 10 gün sürer [S1].", saat), Replace)  # a time context: no amount


def test_a_short_academic_year_range_states_both_years() -> None:
    guz = source("2026-27 Güz dönemi kayıtları başladı.")
    assert isinstance(verdict("2026-2027 Güz dönemi kayıtları başladı [S1].", guz), Completed)
    assert isinstance(verdict("2026-2028 Güz dönemi [S1].", guz), Replace)


def test_a_line_start_ordinal_is_a_fact() -> None:
    kat = source("Ofis 5. katta bulunur.")
    assert isinstance(verdict("Başvuru:\n3. katta bulunan ofise başvurun [S1].", kat), Replace)
    assert isinstance(verdict("Başvuru:\n5. katta bulunan ofise başvurun [S1].", kat), Completed)
    assert isinstance(verdict("Belgeler:\n1. Kimlik fotokopisi [S1].", source("Kimlik fotokopisi gerekir.")), Completed)


def test_an_ambiguous_source_slash_date_grounds_only_its_written_form() -> None:
    # Review round 21: "04/03/2026" in an English source may be 4 March or April 3; neither
    # reading is a date it states, so only the same written form holds.
    deadline = source("Deadline: 04/03/2026 for all applicants.")
    assert isinstance(verdict("The deadline is April 3, 2026 [S1].", deadline, lang="en"), Replace)
    assert isinstance(verdict("The deadline is March 4, 2026 [S1].", deadline, lang="en"), Replace)
    assert isinstance(verdict("The deadline is 04/03/2026 [S1].", deadline, lang="en"), Completed)
    assert isinstance(verdict("Son gün 04/03/2026 [S1].", deadline), Completed)
    kayit = source("Kayıt tarihi 04/03/2026 olarak belirlendi.")
    assert isinstance(verdict("Registration is on April 3, 2026 [S1].", kayit, lang="en"), Replace)  # Turkish: day first


def test_a_month_prefix_of_a_capitalized_word_is_no_date() -> None:
    assert extract_facts("Grade 5 Juniors apply.").dates == set()
    assert extract_facts("Class of 3 Marches").dates == set()


def test_ids_named_in_a_note_are_no_numbers() -> None:
    s1 = source("Sınav A blokta yapılır.")
    s2 = dataclasses.replace(candidate(1, "Bina A blok."), document_title="Bina")
    s3 = dataclasses.replace(candidate(2, "Ek bilgi yok."), document_title="Ek")
    assert isinstance(verdict("Sınav A blokta yapılır [S1 ve S3].", s1, s2, s3), Completed)


# --- review round 11 ----------------------------------------------------------------------------


def test_an_ascii_source_comma_group_keeps_both_readings() -> None:
    not_ort = source("Not ortalamasi en az 2,500 olmali.")
    assert isinstance(verdict("Not ortalaması en az 2,5 olmalı [S1].", not_ort), Completed)
    assert isinstance(verdict("Not ortalaması en az 2500 olmalı [S1].", not_ort), Completed)


def test_a_cut_reply_drops_a_last_piece_without_a_citation() -> None:
    cut = streamed("Staj 20 iş günüdür [S1]. Harç ücreti 1.", 3, finish="max_tokens")
    assert isinstance(cut[-1], Completed) and cut[-1].text == "Staj 20 iş günüdür [S1]."
    kept = streamed("Staj 20 iş günüdür [S1]. Ücret yoktur [S1].", 3, finish="max_tokens")
    assert isinstance(kept[-1], Completed) and kept[-1].text.endswith("Ücret yoktur [S1].")


def test_spoken_hours_and_genitive_dates_are_times_and_dates() -> None:
    ders = source("Dersler 09.00'da başlar. Kayıt 15 Ağustos'ta biter.")
    assert isinstance(verdict("Dersler saat 9'da başlar [S1].", ders), Completed)
    assert isinstance(verdict("Dersler saat 10'da başlar [S1].", ders), Replace)
    assert isinstance(verdict("Kayıt Ağustos'un 15'inde biter [S1].", ders), Completed)
    assert isinstance(verdict("Kayıt Ağustos'un 16'sında biter [S1].", ders), Replace)


def test_a_marker_split_across_lines_is_never_shown() -> None:
    verifier = AnswerVerifier(prompt(source("Harç 1.500 TL'dir.")), "", "tr", ZONE)
    text = "Harç 1.500 TL'dir [S1].\n<<NO\nANSWER>>\nDiğer [S1]."
    events = [e for i in range(0, len(text), 2) for e in verifier.feed(text[i : i + 2])] + verifier.finish("stop")
    assert not any(isinstance(e, Delta) and "<<" in e.text for e in events)
    assert isinstance(events[-1], Replace) and events[-1].reason == MODEL_NO_ANSWER


def test_a_long_sentence_is_not_split_inside_a_fact() -> None:
    long = "Kayıt " + "çok " * (MAX_SENTENCE_CHARS // 4 - 2) + "15 Ağustos'ta biter [S1]. "
    sentences, _ = split_sentences(long, final=True)
    assert not any(s.rstrip().endswith("15") for s in sentences)
    assert isinstance(verdict(long, source("Kayıt 15 Ağustos'ta biter.")), Completed)


def test_a_course_code_before_gore_is_no_citation() -> None:
    prog = source("Sınav programı S205'e göre düzenlenmiştir.")
    assert isinstance(verdict("Sınav programı S205'e göre düzenlenmiştir [S1].", prog), Completed)
    assert isinstance(verdict("Sınav programı S9'a göre düzenlenmiştir [S1].", prog), Replace)


def test_snippets_keep_line_breaks_as_spaces() -> None:
    assert snippet("Kayıt tarihleri\n15 Ağustos\tson") == "Kayıt tarihleri 15 Ağustos son"
    assert snippet("a​b\u0007c") == "abc"


def test_an_all_digit_blob_is_released_at_three_times_the_bound() -> None:
    blob = "7" * (3 * MAX_SENTENCE_CHARS + 50)
    sentences, rest = split_sentences(blob, final=False)
    assert sentences and len(sentences[0]) <= 3 * MAX_SENTENCE_CHARS + 1 and "".join(sentences) + rest == blob


# --- review round 12 ----------------------------------------------------------------------------


def test_a_shift_operator_is_not_the_marker() -> None:
    cpp = source("Çıktı için cout << x kullanılır.")
    assert isinstance(verdict("Çıktı için `cout << x` kullanılır [S1].", cpp), Completed)
    # Review round 17: a line that starts the marker is decided with the next line.
    for half, rest in (("<<", "NO_ANSWER>>"), ("<<NO", "ANSWER>>"), ("<< no", "answer>>")):
        start = "Bilgi yok [S1].\n" + half
        assert isinstance(verdict(start + "\nDevamı [S1].", cpp), Completed), half
        assert isinstance(verdict(start + "\n" + rest + "\nDevamı [S1].", cpp), Replace), half


def test_trailing_blanks_do_not_hide_a_cut_piece() -> None:
    cut = streamed("Staj 20 iş günüdür [S1]. Kayıt 3. \n ", 3, finish="max_tokens")
    assert isinstance(cut[-1], Completed) and cut[-1].text.rstrip() == "Staj 20 iş günüdür [S1]."


def test_a_citation_after_an_abbreviation_ends_the_sentence() -> None:
    sentences, _ = split_sentences("Ofis 2 p.m. [S1] Harç 9000 TL'dir [S2].", final=True)
    assert len(sentences) == 2
    sentences, _ = split_sentences("Yurt, burs vb. [S1] Harç 9000 TL'dir [S2].", final=True)
    assert len(sentences) == 2


def test_a_yearless_date_takes_the_year_of_an_ambiguous_slash_date() -> None:
    reg = source("Registration opens 04/03/2026; the deadline is March 15.")
    assert isinstance(verdict("The deadline is March 15, 2026 [S1].", reg, lang="en"), Completed)


def test_a_forced_split_never_cuts_a_citation() -> None:
    long = "Liste " + "öğe " * (MAX_SENTENCE_CHARS // 4 - 3) + "son [S1, madde 4] devam eder"
    sentences, rest = split_sentences(long, final=True)
    assert any("[S1, madde 4]" in s for s in sentences + [rest])


# --- review round 13 ----------------------------------------------------------------------------

KAYIT = dataclasses.replace(candidate(0, "Kayıt 15 Eylül 2026 tarihinde başlar."), document_title="Kayıt")
HARC = dataclasses.replace(candidate(1, "Harç 2.500 TL'dir."), document_title="Harç")
KONT = dataclasses.replace(candidate(2, "Kontenjan 45 kişidir."), document_title="Kontenjan")


def test_a_citation_glued_to_the_full_stop_ends_the_sentence() -> None:
    sentences, _ = split_sentences("Kayıt başlar.[S1] Harç 2.500 TL [S2].", final=True)
    assert len(sentences) == 2 and sentences[0].endswith("[S1]")
    bad = "Kayıt 15 Eylül 2026 tarihinde başlar.[S1] Harç 15 Eylül 2026 tarihinde 2.500 TL [S2]."
    assert isinstance(verdict(bad, KAYIT, HARC), Replace)
    sentences, _ = split_sentences("Bkz. dipnot 3.[1] devam eder.", final=True)
    assert len(sentences) == 1  # a footnote mark is no citation: no boundary


def test_bare_citation_forms_hold_the_sentence_to_their_source() -> None:
    for text in ("Kontenjan 45 kişidir [S3]. Harç 45 TL'dir (S2).",
                 "Kontenjan 45 kişidir [S3]. S2'ye göre harç 45 TL'dir.",
                 "Kontenjan 45 kişidir [S3]. Harç 45 TL'dir [kaynak: S2]."):
        assert isinstance(verdict(text, KAYIT, HARC, KONT), Replace), text
    events = verify_answer(prompt(KAYIT, HARC, KONT), "Harç 2.500 TL'dir (S2).", "", "tr", ZONE)
    assert isinstance(events[-1], Completed) and [c.id for c in events[-1].citations] == ["S2"]


def test_the_marker_in_entity_form_is_a_quoted_source() -> None:
    # Review round 13 (rejected): entities reach the model only inside sources, so this is a quote;
    # a document must not be able to force refusals. It is shown as the source's text.
    events = verify_answer(prompt(KONT), "Kontenjan 45 kişidir [S1]. &lt;&lt;NO_ANSWER&gt;&gt;", "", "tr", ZONE)
    assert not (isinstance(events[-1], Replace) and events[-1].reason == MODEL_NO_ANSWER)


def test_a_shift_at_a_line_end_is_not_the_marker() -> None:
    harc = source("Harç 2.500 TL'dir; x << n ve x <<.")
    for text in ("Harç 2.500 TL'dir [S1] ve x << n\nok [S1].", "Harç 2.500 TL'dir [S1] ve x <<\nok [S1]."):
        assert isinstance(verdict(text, harc), Completed), text
    assert isinstance(verdict("Harç 2.500 TL'dir [S1].\n<<\nNO_ANSWER>>", harc), Replace)


def test_a_common_word_that_names_a_month_may_be_plain_numbers() -> None:
    puan = source("Puanlar 1-5 aralığında verilir.")
    assert isinstance(verdict("Puanlar 1-5 aralıkta verilir [S1].", puan), Completed)
    assert isinstance(verdict("Puanlar 1-7 aralıkta verilir [S1].", puan), Replace)
    assert isinstance(verdict("Kayıt 15 Aralık'ta biter [S1].", source("Kayıt 15 kişi.")), Replace)  # capitalised: a date
    may = source("May 5 students apply.", )
    assert isinstance(verdict("May 5 students apply [S1].", source("Five groups of 5 students apply."), lang="en"), Completed)
    assert isinstance(verdict("May 6 students apply [S1].", may, lang="en"), Replace)


def test_a_source_common_word_month_also_states_its_numbers() -> None:
    puan = source("Puanlar 1-5 aralıkta verilir.")
    assert isinstance(verdict("Puanlar 1 ile 5 arasında verilir [S1].", puan), Completed)


# --- review round 14 ----------------------------------------------------------------------------


def test_a_may_date_with_a_year_is_a_date() -> None:
    reg = source("Registration opens June 5, 2026. Fee is 5 USD.")
    assert isinstance(verdict("Registration opens May 5, 2027 [S1].", reg, lang="en"), Replace)
    assert isinstance(verdict("Kayıt 5 aralık 2027'de açılır [S1].", source("Ücret 5 TL.")), Replace)


def test_numbers_next_to_a_year_are_not_a_phone_number() -> None:
    kont = source("Kontenjan 150 kişidir. 2026-2027 güz dönemi için geçerlidir.")
    assert isinstance(verdict("Kontenjan 150 2026-2027 döneminde geçerlidir [S1].", kont), Completed)


def test_a_loose_source_date_takes_its_sources_years() -> None:
    sinav = source("2026 yılı ara sınavları 1-5 aralıkta yapılır.")
    assert isinstance(verdict("Ara sınavlar 1-5 Aralık 2026 tarihlerindedir [S1].", sinav), Completed)
    assert isinstance(verdict("Ara sınavlar 1-5 Aralık 2027 tarihlerindedir [S1].", sinav), Replace)


def test_a_suffixed_unit_after_a_date_is_an_amount() -> None:
    basvuru = source("Başvurular 15 Ağustos 2026'da açılır; kontenjan 2000 kişi.")
    assert isinstance(verdict("Başvurular 15 Ağustos'ta 2000 kişiye açılır [S1].", basvuru), Completed)
    assert extract_facts("15 Ağustos 30 kredilik").dates == {DateFact(15, 8, None)}


def test_a_december_source_dates_january_in_the_next_year() -> None:
    ocak = source("Kayıtlar 15 Ocak'ta başlar.", published_at=datetime(2025, 12, 20, 12, tzinfo=UTC))
    assert isinstance(verdict("Kayıtlar 15 Ocak 2026'da başlar [S1].", ocak), Completed)
    assert isinstance(verdict("Kayıtlar 15 Ocak 2027'de başlar [S1].", ocak), Replace)


def test_a_page_note_is_no_source_id() -> None:
    staj = source("Staj 20 gündür.")
    for text in ("Staj 20 gündür [S1, s12].", "Staj 20 gündür [S1 s12].", "Staj 20 gündür [S1, S. 12]."):
        events = verify_answer(prompt(staj), text, "", "tr", ZONE)
        assert isinstance(events[-1], Completed) and [c.id for c in events[-1].citations] == ["S1"], text
    assert isinstance(verdict("Staj 20 gündür [S1, S12].", staj), Replace)  # a capital S12 is an id


# --- review round 15 ----------------------------------------------------------------------------


def test_a_line_start_number_out_of_list_order_is_a_fact() -> None:
    staj = source("Staj 20 iş günüdür. Başvurular 10 Ağustos'ta kapanır.")
    for text in ("Staj 20 iş günüdür [S1].\n25. Ağustos'ta başvurular kapanır [S1].",
                 "Staj 20 iş günüdür [S1].\n**99.** Gün staj biter [S1]."):
        assert isinstance(verdict(text, staj), Replace), text
    listed = "Adımlar:\n1. Staj 20 iş günüdür [S1].\n2. Başvurular 10 Ağustos'ta kapanır [S1].\n3. Belge verilir [S1]."
    assert isinstance(verdict(listed, staj), Completed)


def test_the_verdict_does_not_depend_on_chunking() -> None:
    text = "Yurt 300 kişiliktir [S2]. 20. Kontenjan 300 kişidir [S2]."
    whole = type(run(text)[-1])
    for size in (1, 3, 7):
        assert type(streamed(text, size)[-1]) is whole, size


def test_english_month_abbreviations_keep_a_date_whole() -> None:
    kapanis = source("Başvurular 10 Ağustos 2026 tarihinde kapanır. Yurt 5 Eylül'de açılır.")
    assert isinstance(verdict("Applications close Aug. 10 [S1].", kapanis, lang="en"), Completed)
    assert isinstance(verdict("Dorms open on Sept. 5 [S1].", kapanis, lang="en"), Completed)
    assert isinstance(verdict("Dorms open on Sept. 6 [S1].", kapanis, lang="en"), Replace)


def test_month_first_and_worded_day_ranges_are_dates() -> None:
    kayit = source("Kayıt 1-5 Ekim 2026 tarihleri arasındadır.")
    for text, lang in (("Registration runs October 1-5, 2026 [S1].", "en"), ("Kayıt 1 ile 5 Ekim arasındadır [S1].", "tr"),
                       ("Registration runs Oct. 1-5 [S1].", "en")):
        assert isinstance(verdict(text, kayit, lang=lang), Completed), text
    assert isinstance(verdict("Registration runs October 1-6, 2026 [S1].", kayit, lang="en"), Replace)


def test_spoken_hour_ranges_are_times() -> None:
    ofis = source("Ofis 09:00-17:00 arasında açıktır.")
    for text in ("Ofis saat 9'dan 17'ye kadar açıktır [S1].", "Ofis saat 9-17 arası açıktır [S1].",
                 "Ofis saat 9 ile 17 arasında açıktır [S1]."):
        assert isinstance(verdict(text, ofis), Completed), text
    assert isinstance(verdict("Ofis saat 9'dan 18'e kadar açıktır [S1].", ofis), Replace)


def test_decomposed_letters_are_read_as_composed() -> None:
    import unicodedata
    kapanis = source("Başvurular 10 Ağustos 2026 tarihine kadar yapılır.")
    nfd = unicodedata.normalize("NFD", "Başvurular 10 Ağustos 2026 tarihine kadar yapılır [S1].")
    done = verdict(nfd, kapanis)
    assert isinstance(done, Completed) and done.text == unicodedata.normalize("NFC", nfd)


# --- review round 16 ----------------------------------------------------------------------------


def test_may_mid_sentence_and_a_single_aralik_are_strict_dates() -> None:
    deadline = source("The deadline is 20 May. Article 5 applies.")
    assert isinstance(verdict("The deadline is May 5 [S1].", deadline, lang="en"), Replace)
    on_beş = source("Kontenjan 15 kişidir.")
    assert isinstance(verdict("Kayıt 15 aralıkta biter [S1].", on_beş), Replace)


def test_a_time_or_amount_is_no_written_date() -> None:
    ders = source("Ders saat 12.10'da başlar, ücret 15.08 TL.")
    assert isinstance(verdict("Kayıt 12 Ekim'de başlar [S1].", ders), Replace)
    assert isinstance(verdict("Kayıt 15 Ağustos'ta başlar [S1].", ders), Replace)


def test_a_short_year_range_in_the_answer_states_both_years() -> None:
    yil = source("2026-2027 akademik yılı kayıtları başladı.")
    assert isinstance(verdict("2026-27 akademik yılında kayıtlar başladı [S1].", yil), Completed)
    assert isinstance(verdict("2027-28 akademik yılında kayıtlar başladı [S1].", yil), Replace)


def test_an_amount_written_like_a_time_in_the_answer_is_an_amount() -> None:
    fee = source("Başvuru ücreti 10,00 TL'dir.")
    assert isinstance(verdict("The application fee is 10.00 TL [S1].", fee, lang="en"), Completed)
    assert isinstance(verdict("The application fee is 11.00 TL [S1].", fee, lang="en"), Replace)


def test_an_article_number_before_a_date_is_no_range() -> None:
    madde = source("Madde 4 kapsamındaki değişiklik 5 Ekim'de yürürlüğe girdi.")
    assert isinstance(verdict("Madde 4 ve 5 Ekim'de yürürlüğe giren değişiklik [S1].", madde), Completed)
    assert isinstance(verdict("Değişiklik 4 ve 5 Ekim'de yürürlüğe girdi [S1].", madde), Replace)


def test_a_link_text_is_no_citation() -> None:
    salon = source("Sınav S205 dersliğinde yapılır.", external_url="https://example.org/salon")
    assert isinstance(verdict("Sınav [S205 dersliği](https://example.org/salon) salonunda yapılır [S1].", salon), Completed)
    assert isinstance(verdict("Sınav [S207 dersliği](https://example.org/x) salonunda yapılır [S1].", salon), Replace)


# --- review round 17 ----------------------------------------------------------------------------


def test_a_price_does_not_ground_a_clock_time() -> None:
    ucret = source("Ücret 14,30 TL.")
    for text in ("Sınav saat 14:30'da başlar [S1].", "Sınav 14:30'da başlar [S1].", "Sınav saat 14.30'da başlar [S1]."):
        assert isinstance(verdict(text, ucret), Replace), text
    assert isinstance(verdict("Ücret 14.30 [S1].", ucret, lang="en"), Completed)  # a dotted decimal


def test_a_marker_with_a_hidden_character_is_never_shown() -> None:
    harc = source("Harç 500 TL.")
    events = verify_answer(prompt(harc), "Harç 500 TL [S1].\n<<NO​_ANSWER>>", "", "tr", ZONE)
    assert not any(isinstance(e, Delta) and "NO" in e.text and "ANSWER" in e.text for e in events)
    assert isinstance(events[-1], Replace) and events[-1].reason == MODEL_NO_ANSWER
    mid = verify_answer(prompt(harc), "Harç 500 TL [S1].\n<<NO​_ANSWER>>\nDevam [S1].", "", "tr", ZONE)
    assert isinstance(mid[-1], Replace) and mid[-1].reason == MODEL_NO_ANSWER


def test_a_space_grouped_number_is_one_number() -> None:
    kayit = source("Kayıt 1 yıl sürer, ücret 500 TL.")
    for text in ("Ücret 1 500 TL'dir [S1].", "Ücret 1 500 TL'dir [S1].", "Ücret 1 500 TL'dir [S1]."):
        assert isinstance(verdict(text, kayit), Replace), repr(text)
    assert isinstance(verdict("Ücret 25 000 TL'dir [S1].", source("Ücret 25.000 TL.")), Completed)


def test_free_text_in_a_citation_note_is_checked() -> None:
    harc = source("Harç 500 TL.")
    assert isinstance(verdict("Harç 500 TL [S1 p 999 TL ek ücret].", harc), Replace)
    assert isinstance(verdict("Harç 500 TL [S1, s. 3].", harc), Completed)
    assert isinstance(verdict("Harç 500 TL [S1 p. 3-4].", harc), Completed)


def test_an_hour_at_a_sentence_end_is_a_time() -> None:
    sinav = source("Sınav saat 14:00'te başlar. Ofis 09:00-17:00 arasında açıktır.")
    assert isinstance(verdict("Sınav saat 14. [S1]", sinav), Completed)
    assert isinstance(verdict("Ofis saat 9-17. [S1]", sinav), Completed)


def test_a_currency_before_cents_is_an_amount() -> None:
    fee = source("The fee is $10 per page.")
    assert isinstance(verdict("The fee is $10.00 [S1].", fee, lang="en"), Completed)
    assert isinstance(verdict("The fee is $12.00 [S1].", fee, lang="en"), Replace)


def test_streaming_cost_stays_linear() -> None:
    import time
    for text in ("1 " * 1800 + "[S1].", ("1." * 50 + "[") * 40):
        verifier = AnswerVerifier(prompt(), "", "tr", ZONE)
        started = time.perf_counter()
        for i in range(0, len(text), 2):
            verifier.feed(text[i : i + 2])
        verifier.finish("stop")
        assert time.perf_counter() - started < 0.5, text[:10]


def test_a_shift_with_no_on_a_line_end_is_text() -> None:
    harc = source("Harç 500 TL. Kod: cout << no ve x << NO.")
    for text in ("Harç 500 TL [S1].\nOk << no", "Harç 500 TL [S1].\n```\nx << NO\n```"):
        assert isinstance(verdict(text, harc), Completed), text


# --- review round 18 ----------------------------------------------------------------------------


def test_a_phone_group_is_no_amount() -> None:
    tel = source("Bilgi: (0312) 210 50 00")
    assert isinstance(verdict("Harç ücreti 210 TL'yi aşmaz [S1].", tel), Replace)
    assert isinstance(verdict("Bilgi için 210 50 00 aranabilir [S1].", tel), Completed)


def test_a_forced_split_waits_for_the_next_character() -> None:
    kayit = source("Registration closes on August 15, 2026.")
    text = "R" * (MAX_SENTENCE_CHARS - 3) + " August 15, 2026 [S1]."  # the bound falls on "August "
    cut = text.index("August ") + len("August ")
    verifier = AnswerVerifier(prompt(kayit), "", "en", ZONE)
    events = verifier.feed(text[:cut]) + verifier.feed(text[cut:]) + verifier.finish("stop")
    assert isinstance(verdict(text, kayit, lang="en"), Completed)
    assert isinstance(events[-1], Completed)


def test_an_ascii_turkish_source_keeps_the_turkish_convention() -> None:
    harc = source("Harc ucreti 1.500 TL olarak belirlenmistir, son gun 04/03/2026.")
    assert isinstance(verdict("Ücret 1,5 TL'dir [S1].", harc), Replace)
    assert isinstance(verdict("Ücret 1.500 TL'dir [S1].", harc), Completed)
    assert isinstance(verdict("Son gün 3 Nisan 2026 [S1].", harc), Replace)
    assert isinstance(verdict("Son gün 4 Mart 2026 [S1].", harc), Completed)


def test_only_the_cited_id_leaves_a_note() -> None:
    form = source("Form PS1500 ile başvurulur, ücret 500 TL.")
    assert isinstance(verdict("Ücret 500 TL [S1, form PS1500].", form), Completed)
    assert isinstance(verdict("Ücret 500 TL [S1, form PS1600].", source("Ücret 500 TL.")), Replace)


def test_a_held_marker_start_before_a_cut_is_never_shown() -> None:
    kayit = source("Kayıt 15 Ağustos'ta başlar.")
    events = verify_answer(prompt(kayit), "Kayıt 15 Ağustos'ta başlar [S1].\n<<NO\n_ANSW", "", "tr", ZONE, "max_tokens")
    assert not any(isinstance(e, Delta) and "<<" in e.text for e in events)
    assert isinstance(events[-1], Completed) and "<<" not in events[-1].text


def test_an_id_inside_a_note_word_stays_part_of_it() -> None:
    ucret = source("Ücret 500 TL.")
    assert isinstance(verdict("Ücret 500 TL [S1, form PS1500].", ucret), Replace)  # 1500, not 500


# --- review round 19 ----------------------------------------------------------------------------


def test_a_marker_with_emphasis_inside_is_never_shown() -> None:
    kayit = source("Kayıt 15 Eylül'de başlar.")
    for tail in ("<<**NO_ANSWER**>>", "<<NO_\nANSWER>>", "<<`NO_ANSWER`>>"):
        events = verify_answer(prompt(kayit), "Kayıt 15 Eylül'de başlar [S1].\n" + tail, "", "tr", ZONE)
        assert isinstance(events[-1], Replace) and events[-1].reason == MODEL_NO_ANSWER, tail
        assert not any(isinstance(e, Delta) and "ANSWER" in e.text for e in events), tail


def test_a_piece_cut_for_length_is_checked_with_its_citation() -> None:
    s1 = dataclasses.replace(candidate(0, "Harç 1.500 TL'dir."), document_title="Harç")
    s2 = dataclasses.replace(candidate(1, "Yurt ücreti 2.000 TL'dir."), document_title="Yurt")
    text = "Harç " + "çok " * (MAX_SENTENCE_CHARS // 4) + "uzun olsa da 2.000 TL tutar " + "ve " * 30 + "[S1]."
    assert isinstance(verdict(text, s1, s2), Replace)  # 2.000 is S2's, not S1's
    good = text.replace("2.000", "1.500")
    assert isinstance(verdict(good, s1, s2), Completed)
    # A piece with no end in sight is checked as it stands (review round 46): grounded words pass,
    # an uncited or ungrounded number still fails.
    endless = "Harç " + "çok " * (5 * MAX_SENTENCE_CHARS // 4) + "[S1]."
    assert isinstance(verdict(endless, s1, s2), Completed)
    assert isinstance(verdict("Harç 9.999 TL " + endless, s1, s2), Replace)


def test_digits_of_a_source_url_are_no_facts() -> None:
    haber = source("Harç ücretleri açıklandı.", external_url="https://x.edu.tr/haber/1500")
    assert isinstance(verdict("Harç ücreti 1500 TL [S1].", haber), Replace)
    link = "Ayrıntılar https://x.edu.tr/haber/1500 adresindedir [S1]."
    assert isinstance(verdict(link, haber), Completed)  # a link in the answer is no fact either


def test_a_room_code_in_a_note_is_no_source_id() -> None:
    salon = source("Sınav S205 salonundadır.")
    assert isinstance(verdict("Sınav S205 salonundadır [S1, salon S205].", salon), Completed)
    assert isinstance(verdict("Sınav S205 salonundadır [Derslik: S205] [S1].", salon), Completed)
    assert isinstance(verdict("Sınav S205 salonundadır [S1, salon S207].", salon), Replace)


def test_a_held_line_is_dropped_on_a_cut_with_more_text() -> None:
    kayit = source("Kayıt 15 Eylül'de başlar.")
    verifier = AnswerVerifier(prompt(kayit), "", "tr", ZONE)
    # The line after the held one is still in the buffer when the cut comes.
    events = verifier.feed("Kayıt 15 Eylül'de başlar [S1].\n<<NO\n") + verifier.feed("Kayıt 15 Eylül [S1].")
    events += verifier.finish("max_tokens")
    assert isinstance(events[-1], Completed) and "<<" not in events[-1].text
    assert not any(isinstance(e, Delta) and "<<" in e.text for e in events)


def test_an_emphasized_marker_mid_stream_is_caught_before_more_text() -> None:
    verifier = AnswerVerifier(prompt(source("Kayıt 15 Eylül'de başlar.")), "", "tr", ZONE)
    events = verifier.feed("Kayıt 15 Eylül'de başlar [S1].\n<<**NO_ANSWER**>>\nDevam ediyor")
    assert events and isinstance(events[-1], Replace) and events[-1].reason == MODEL_NO_ANSWER


# --- review round 20 ----------------------------------------------------------------------------


def test_a_huge_digit_run_after_an_id_does_not_crash() -> None:
    text = "S1'S" + "9" * 4400 + " göre."
    events = verify_answer(prompt(), text, "", "tr", ZONE)
    assert isinstance(events[-1], (Replace, Completed))


def test_a_cut_long_sentence_shows_no_tail_half() -> None:
    harc = source("Harç 1500 TL'dir.")
    text = "Harç " + "çok " * (MAX_SENTENCE_CHARS // 4 + 50) + "1500 TL [S1]."
    events = verify_answer(prompt(harc), "Ücret yoktur [S1].\n" + text, "", "tr", ZONE, "max_tokens")
    shown = "".join(e.text for e in events if isinstance(e, Delta))
    assert "1500 TL [S1]." not in shown


# --- review round 21 ----------------------------------------------------------------------------


def test_a_month_named_without_a_day_is_a_fact() -> None:
    kayit = source("Kayıtlar Ağustos 2026'da başlar.")
    assert isinstance(verdict("Kayıtlar Eylül 2026'da başlar [S1].", kayit), Replace)
    assert isinstance(verdict("Kayıtlar Ağustos 2026'da başlar [S1].", kayit), Completed)
    assert isinstance(verdict("Kayıtlar eylül ayında başlar [S1].", kayit), Replace)
    assert isinstance(verdict("Registration opens in September [S1].", kayit, lang="en"), Replace)
    assert isinstance(verdict("Registration opens in August [S1].", kayit, lang="en"), Completed)
    assert isinstance(verdict("Students may apply [S1].", kayit, lang="en"), Completed)  # "may" is no month


def test_numbers_written_as_words_are_facts() -> None:
    itiraz = source("İtiraz süresi 7 gündür, ücret 20 TL.")
    assert isinstance(verdict("İtiraz süresi on beş gündür [S1].", itiraz), Replace)
    assert isinstance(verdict("İtiraz süresi yedi gündür [S1].", itiraz), Completed)
    assert isinstance(verdict("The appeal period is seven days [S1].", itiraz, lang="en"), Completed)
    assert isinstance(verdict("The appeal period is fifteen days [S1].", source("İtiraz 7 gün."), lang="en"), Replace)
    assert isinstance(verdict("Bir dilekçe verilir [S1].", itiraz), Completed)  # "bir" alone is an article
    words = source("İtiraz süresi on beş gündür.")
    assert isinstance(verdict("İtiraz süresi 15 gündür [S1].", words), Completed)


def test_a_link_must_come_from_a_source_or_the_contact() -> None:
    staj = source("Başvurular https://staj.yildiz.edu.tr/basvuru adresinden yapılır.")
    assert isinstance(verdict("Başvuru için https://uni-basvuru.example.com/login adresini kullanın [S1].", staj), Replace)
    assert isinstance(verdict("Başvuru staj.yildiz.edu.tr/basvuru adresinden yapılır [S1].", staj), Completed)
    assert isinstance(verdict("Başvuru https://staj.yildiz.edu.tr adresinden yapılır [S1].", staj), Completed)
    contact = verify_answer(prompt(staj), "Sorular için oidb@yildiz.edu.tr yazın [S1].", "oidb@yildiz.edu.tr", "tr", ZONE)
    assert isinstance(contact[-1], Completed)
    assert isinstance(verdict("Sorular için sahte@example.com yazın [S1].", staj), Replace)


def test_a_bare_link_copied_from_the_source_url_holds() -> None:
    duyuru = source("Duyuru metni.", external_url="https://uni.edu.tr/duyuru/1500")
    assert isinstance(verdict("Ayrıntılar uni.edu.tr/duyuru/1500 sayfasında [S1].", duyuru), Completed)
    assert isinstance(verdict("Harç 1500 TL [S1].", duyuru), Replace)


def test_a_source_spaced_pair_keeps_its_parts() -> None:
    madde = source("Madde 5 120 gün içinde başvuru yapılır.")
    assert isinstance(verdict("Başvuru 120 gün içinde yapılır [S1].", madde), Completed)


def test_common_words_that_spell_a_month_are_no_month() -> None:
    kayit = source("Kayıtlar Ağustos 2026'da başlar.")
    assert isinstance(verdict("May students apply early [S1].", kayit, lang="en"), Completed)
    assert isinstance(verdict("Bahçede ekim yapılır [S1].", kayit), Completed)  # "ekim": sowing


# --- review round 22 ----------------------------------------------------------------------------


def test_english_on_is_no_ten() -> None:
    fee = source("Applications open on Monday; the fee is 15 USD. Arrive on time.")
    assert isinstance(verdict("The fee is 10 USD [S1].", fee, lang="en"), Replace)


def test_common_turkish_words_are_no_numbers() -> None:
    orgun = source("Dersler örgün olarak yapılır, kontenjan 40 kişidir.")
    assert isinstance(verdict("Dersler yüz yüze yapılır [S1].", orgun), Completed)
    assert isinstance(verdict("Öğrenciler yemek yedi [S1].", orgun), Completed)
    assert isinstance(verdict("Kontenjan yüz kişidir [S1].", orgun), Replace)  # before a unit: 100
    assert isinstance(verdict("Kontenjan kırk kişidir [S1].", orgun), Completed)


def test_a_protocol_relative_or_unknown_link_target_is_refused() -> None:
    staj = source("Başvurular staj sayfasından yapılır.", external_url="https://staj.yildiz.edu.tr/basvuru")
    for text in ("Başvuru için [buraya tıklayın](//phish.com/login) [S1].",
                 "Başvuru için [buraya tıklayın](/basvuru/login) [S1].",
                 "Başvuru için \\\\phish.com\\login adresini kullanın [S1]."):
        assert isinstance(verdict(text, staj), Replace), text
    assert isinstance(verdict("Başvuru için [sayfa](https://staj.yildiz.edu.tr/basvuru) [S1].", staj), Completed)


# --- review round 23 ----------------------------------------------------------------------------


def test_a_number_phrase_mixing_languages_is_read_by_its_runs() -> None:
    liste = source("The waiting list has 12 names.")
    assert isinstance(verdict("There are twenty-five on the waiting list [S1].", liste, lang="en"), Replace)
    assert isinstance(verdict("There are ten on the waiting list [S1].", liste, lang="en"), Replace)
    assert isinstance(verdict("There are twelve on the waiting list [S1].", liste, lang="en"), Completed)


def test_the_next_year_anchors_only_months_before_publication() -> None:
    agustos = source("Son başvuru 15 Ağustos.", published_at=datetime(2026, 1, 10, 12, tzinfo=UTC))
    assert isinstance(verdict("Son başvuru 15 Ağustos 2027 [S1].", agustos), Replace)
    assert isinstance(verdict("Son başvuru 15 Ağustos 2026 [S1].", agustos), Completed)


# --- review round 24 ----------------------------------------------------------------------------


def test_reference_definitions_and_autolinks_are_checked() -> None:
    staj = source("Başvurular staj sayfasından yapılır.", external_url="https://staj.yildiz.edu.tr/basvuru")
    for text in ("Başvuru için [buraya][1] bakın [S1].\n[1]: javascript:alert(1)",
                 "Başvuru için [buraya][1] bakın [S1].\n[1]: /login",
                 "Başvuru için <javascript:alert(1)> bakın [S1]."):
        assert isinstance(verdict(text, staj), Replace), text
    good = "Başvuru için [buraya][basvuru] bakın [S1].\n[basvuru]: https://staj.yildiz.edu.tr/basvuru"
    assert isinstance(verdict(good, staj), Completed)


def test_a_tel_link_holds_against_a_known_phone() -> None:
    staj = source("Öğrenci işleri telefonu 0312 210 50 00.")
    good = verify_answer(prompt(staj), "Öğrenci işleri: [0312 210 50 00](tel:+903122105000) [S1].", "", "tr", ZONE)
    assert isinstance(good[-1], Completed)
    bad = verify_answer(prompt(staj), "Öğrenci işleri: [0312 210 50 00](tel:+903129999999) [S1].", "", "tr", ZONE)
    assert isinstance(bad[-1], Replace)


def test_a_list_after_a_held_line_keeps_its_markers() -> None:
    yurt = source("Yurt ücreti aylık 3000 TL'dir. Depozito 500 TL'dir.")
    text = "Bilgi [S1]. <<\n1. Yurt ücreti aylık 3000 TL'dir [S1].\n2. Depozito 500 TL'dir [S1]."
    events = verify_answer(prompt(yurt), text, "", "tr", ZONE)
    assert isinstance(events[-1], Completed)
    listed = "Adımlar:\n1. Yurt ücreti 3000 TL [S1].\n2. Depozito 500 TL [S1].\n3. Belge verilir [S1]."
    assert isinstance(verdict(listed, yurt), Completed)


def test_a_form_code_in_brackets_is_no_source_id() -> None:
    form = source("Başvuru Form S1200 ile yapılır, Ek-S5 formu doldurulur.")
    assert isinstance(verdict("Başvuru [Form S1200] ile yapılır [S1].", form), Completed)
    assert isinstance(verdict("[Ek-S5 formu] doldurulur [S1].", form), Completed)
    assert isinstance(verdict("Başvuru [bkz. S5] ile yapılır [S1].", form), Replace)  # names S5


def test_an_answer_spaced_pair_without_a_unit_may_be_two_numbers() -> None:
    madde = source("Madde 5 kapsamında başvuru 120 gün içinde yapılır.")
    assert isinstance(verdict("Madde 5 120 gün içinde başvuru yapılır [S1].", madde), Completed)
    ucret = source("Kayıt 1 yıl sürer, ücret 500 TL.")
    assert isinstance(verdict("Ücret 1 500 TL'dir [S1].", ucret), Replace)  # a unit: one number


def test_link_syntax_cannot_hide_a_fact() -> None:
    harc = source("Harç 500 TL.")
    assert isinstance(verdict("Harç 500 TL [buraya][999 TL ek] [S1].", harc), Replace)
    assert isinstance(verdict("Harç 500 TL [S1](ücret 999 TL).", harc), Replace)


def test_a_code_in_a_text_bracket_is_a_fact() -> None:
    form = source("Ek-S7 formu doldurulur.")
    assert isinstance(verdict("[Ek-S5 formu] doldurulur [S1].", form), Replace)


# --- review round 25 ----------------------------------------------------------------------------


def test_a_whole_decimal_in_an_english_answer_matches_the_source() -> None:
    gpa = source("Genel not ortalaması en az 2,00 olmalıdır. Ücret 10,00 Euro.")
    assert isinstance(verdict("The minimum GPA is 2.00 [S1].", gpa, lang="en"), Completed)
    assert isinstance(verdict("The fee is 10.00 euros [S1].", gpa, lang="en"), Completed)
    assert isinstance(verdict("The minimum GPA is 3.00 [S1].", gpa, lang="en"), Replace)


def test_number_words_in_a_row_may_be_a_range() -> None:
    gun = source("Başvurular 2-3 gün içinde sonuçlanır.")
    assert isinstance(verdict("Başvurular iki üç gün içinde sonuçlanır [S1].", gun), Completed)
    assert isinstance(verdict("Başvurular beş altı gün içinde sonuçlanır [S1].", gun), Replace)
    yirmi = source("Kontenjan 22 kişidir, ücret 2500 TL.")
    assert isinstance(verdict("Kontenjan yirmi iki kişidir [S1].", yirmi), Completed)
    assert isinstance(verdict("Ücret iki bin beş yüz TL [S1].", yirmi), Completed)


def test_a_plain_word_ending_a_sentence_is_no_abbreviation() -> None:
    assert split_sentences("Kontenjan 40 kişi ve yer bol. Harç 1500 TL'dir [S2].", final=True)[0][0].strip() == (
        "Kontenjan 40 kişi ve yer bol."
    )


def test_number_word_edges_and_euro_amounts() -> None:
    assert isinstance(verdict("Ödev iki yüz iki sayfadır [S1].", source("Ödev 202 sayfadır.")), Completed)
    assert isinstance(verdict("Kontenjan beş beş kişi [S1].", source("Kontenjan 10 kişi.")), Replace)
    saat = source("Gişe saat 10.00'da açılır.")
    assert isinstance(verdict("The fee is 10.00 euros [S1].", saat, lang="en"), Replace)  # an amount, no time


# --- review round 26 ----------------------------------------------------------------------------


def test_a_link_with_another_scheme_never_passes() -> None:
    basvuru = source("Başvuru: https://uni.edu.tr/basvuru")
    for text in ("[Başvuru](javascript://uni.edu.tr/basvuru) [S1].", "[Başvuru](ftp://uni.edu.tr/basvuru) [S1].",
                 "Başvuru ftp://uni.edu.tr/basvuru adresinden [S1]."):
        assert isinstance(verdict(text, basvuru), Replace), text
    assert isinstance(verdict("[Başvuru](https://uni.edu.tr/basvuru) [S1].", basvuru), Completed)


def test_digits_in_a_source_link_ground_nothing() -> None:
    duyuru = source("Ayrıntılar: https://uni.edu.tr/duyuru/1500")
    assert isinstance(verdict("Harç ücreti 1500 TL'dir [S1].", duyuru), Replace)


def test_a_room_code_after_the_first_id_is_a_note() -> None:
    sinav = source("Sınav S205 salonundadır.")
    assert isinstance(verdict("Sınav S205 salonundadır [S1, S205 salonu].", sinav), Completed)


def test_an_escaped_marker_is_never_shown() -> None:
    kayit = source("Kayıt 1 Eylül'de başlar.")
    events = verify_answer(prompt(kayit), "Kayıt 1 Eylül'de başlar [S1]. &lt;&lt;NO_ANSWER&gt;&gt;", "", "tr", ZONE)
    assert isinstance(events[-1], Completed) and "NO_ANSWER" not in events[-1].text
    assert not any(isinstance(e, Delta) and "NO_ANSWER" in e.text for e in events)


def test_a_lone_number_word_is_checked() -> None:
    staj = source("Staj 20 iş günü sürer, katkı yüzde 20.")
    assert isinstance(verdict("Staj otuz iş günü sürer [S1].", staj), Replace)
    assert isinstance(verdict("Staj yirmi iş günü sürer [S1].", staj), Completed)
    assert isinstance(verdict("Katkı yüzde on [S1].", staj), Replace)
    assert isinstance(verdict("The internship lasts thirty working days [S1].", staj, lang="en"), Replace)
    assert isinstance(verdict("Yemek yedi, staj 20 iş günü sürer [S1].", staj), Completed)


def test_a_link_path_keeps_its_case_and_https() -> None:
    form = source("Form: https://uni.edu.tr/Docs/Form.pdf")
    assert isinstance(verdict("Form: https://uni.edu.tr/docs/form.pdf [S1].", form), Replace)
    assert isinstance(verdict("Form: http://uni.edu.tr/Docs/Form.pdf [S1].", form), Replace)
    assert isinstance(verdict("Form: https://UNI.edu.tr/Docs/Form.pdf [S1].", form), Completed)
    bare = source("Form: uni.edu.tr/Docs/Form.pdf")
    assert isinstance(verdict("Form: http://uni.edu.tr/Docs/Form.pdf [S1].", bare), Completed)


def test_a_scheme_without_slashes_never_passes() -> None:
    basvuru = source("Başvuru: https://uni.edu.tr/basvuru")
    assert isinstance(verdict("[Başvuru](javascript:uni.edu.tr/basvuru) [S1].", basvuru), Replace)


# --- review round 27 ----------------------------------------------------------------------------


def test_alti_as_the_bottom_of_is_no_number() -> None:
    form = source("Başvuru formu imzalanmalıdır.")
    assert isinstance(verdict("Formun altı imzalanmalıdır [S1].", form), Completed)
    assert isinstance(verdict("Form altı gün içinde imzalanır [S1].", form), Replace)


def test_number_words_without_turkish_letters() -> None:
    staj = source("Staj suresi uc haftadir, egitim dort yil surer.")
    assert isinstance(verdict("Staj üç haftadır [S1].", staj), Completed)
    assert isinstance(verdict("Eğitim beş yıl sürer [S1].", staj), Replace)
    assert isinstance(verdict("Egitim bes yil surer [S1].", staj), Replace)
    assert isinstance(verdict("Egitim dort yil surer [S1].", staj), Completed)


def test_an_ambiguous_folded_word_before_a_folded_unit() -> None:
    itiraz = source("Itiraz uc gun icinde yapilir.")
    assert isinstance(verdict("İtiraz üç gün içinde yapılır [S1].", itiraz), Completed)


# --- review round 28 ----------------------------------------------------------------------------


def test_a_whole_hour_never_rides_on_a_bare_number() -> None:
    madde = source("Madde 17 uyarınca başvurular saat 16.00'ya kadar yapılır.")
    assert isinstance(verdict("Başvurular 17.00'ye kadar yapılır [S1].", madde), Replace)
    gpa = source("Genel not ortalaması en az 2,00 olmalıdır.")
    assert isinstance(verdict("The minimum GPA is 2.00 [S1].", gpa, lang="en"), Completed)


def test_a_made_up_domain_with_any_tld_is_a_link() -> None:
    basvuru = source("Başvurular öğrenci işleri sayfasından yapılır.")
    for text in ("Başvuru için basvuru-uni.online/form adresini kullanın [S1].",
                 "Başvuru için bit.ly/xyz adresini kullanın [S1].",
                 "Başvuru için basvuru-uni.online adresini kullanın [S1]."):
        assert isinstance(verdict(text, basvuru), Replace), text


def test_capital_english_number_words_are_checked() -> None:
    itiraz = source("Appeals are made within 10 working days.")
    assert isinstance(verdict("You have FIVE working days to appeal [S1].", itiraz, lang="en"), Replace)
    assert isinstance(verdict("You have TEN working days to appeal [S1].", itiraz, lang="en"), Completed)


def test_an_unlisted_tld_with_a_path_is_a_link() -> None:
    basvuru = source("Başvurular öğrenci işleri sayfasından yapılır.")
    assert isinstance(verdict("Başvuru için kayit-uni.events/form adresini kullanın [S1].", basvuru), Replace)


# --- review round 29 ----------------------------------------------------------------------------


def test_english_number_words_next_to_a_dotted_capital_i() -> None:
    kayit = source("Applications close in ten days.")
    assert isinstance(verdict("Applications for the İstanbul campus close in twenty days [S1].", kayit, lang="en"), Replace)


def test_a_bare_domain_with_any_tld_is_a_link() -> None:
    basvuru = source("Başvurular öğrenci işleri sayfasından yapılır.")
    assert isinstance(verdict("Başvuru için basvuru.university.academy adresini ziyaret edin [S1].", basvuru), Replace)
    assert isinstance(verdict("Başvuruyu Prof.Dr. Ayşe Kaya onaylar, ör. dilekçe ile [S1].", basvuru), Completed)


def test_a_url_with_parentheses_is_read_whole() -> None:
    form = source("Form: https://uni.edu.tr/form")
    assert isinstance(verdict("Form: https://uni.edu.tr/form(evil)/x [S1].", form), Replace)


def test_a_link_label_is_still_checked() -> None:
    sinav = source("Sınav ana salonda yapılır: https://uni.edu.tr/sinav")
    assert isinstance(verdict("Sınav [S205](https://uni.edu.tr/sinav) salonunda yapılır [S1].", sinav), Replace)
    assert isinstance(verdict("Sınav [ana salonda](https://uni.edu.tr/sinav) yapılır [S1].", sinav), Completed)


def test_short_latin_abbreviations_are_no_links() -> None:
    staj = source("Staj belgeleri teslim edilir.")
    assert isinstance(verdict("Staj belgeleri, e.g. the forms, are submitted [S1].", staj, lang="en"), Completed)


def test_a_one_letter_host_is_a_link() -> None:
    basvuru = source("Başvurular öğrenci işleri sayfasından yapılır.")
    assert isinstance(verdict("Başvuru için x.academy adresini ziyaret edin [S1].", basvuru), Replace)


# --- review round 30 ----------------------------------------------------------------------------


def test_a_link_split_across_sentences_is_checked_whole() -> None:
    basvuru = source("Başvuru: https://uni.edu.tr/basvuru")
    for text in ("Başvuru [S1]. [Basvuru](\njavascript:alert(1)) yapılır [S1].",
                 "Başvuru [S1].\n[a. b]: javascript:x\nBitti [S1]."):
        events = verify_answer(prompt(basvuru), text, "", "tr", ZONE)
        assert isinstance(events[-1], Replace), text


def test_reference_labels_and_link_titles_stay_facts() -> None:
    kontenjan = source("Kontenjan duyurusu: https://uni.edu.tr/form")
    assert isinstance(verdict("Kontenjan [S1][85] kişidir.", kontenjan), Replace)
    # A link title is never shown (the sanitizer drops it, SEC-024): no fact of the answer.
    titled = verdict('Bkz. [form](https://uni.edu.tr/form "Ücret 9999 TL") [S1].', kontenjan)
    assert isinstance(titled, Completed) and titled.text == "Bkz. [form](https://uni.edu.tr/form) [S1]."
    assert isinstance(verdict('Bkz. [form](https://uni.edu.tr/form "Başvuru formu") [S1].', kontenjan), Completed)


def test_a_university_name_is_no_fact() -> None:
    birim = source("Öğrenci işleri başvuruları alır.")
    for text in ("Dokuz Eylül Üniversitesi öğrenci işleri başvuruları alır [S1].",
                 "Ondokuz Mayıs Üniversitesi öğrenci işleri başvuruları alır [S1].",
                 "19 Mayıs Üniversitesi öğrenci işleri başvuruları alır [S1]."):
        assert isinstance(verdict(text, birim), Completed), text
    ad = source("19 Mayıs Üniversitesi öğrenci işleri başvuruları alır.")
    assert isinstance(verdict("Başvurular 19 Mayıs'ta başlar [S1].", ad), Replace)  # the name grounds no date


def test_a_marker_fragment_at_the_end_is_never_shown() -> None:
    kayit = source("Kayıt 1 Eylül'de başlar.")
    events = verify_answer(prompt(kayit), "Kayıt 1 Eylül'de başlar [S1].\n<<NO_ANS", "", "tr", ZONE)
    assert isinstance(events[-1], Completed) and "<<" not in events[-1].text
    assert not any(isinstance(e, Delta) and "<<" in e.text for e in events)


def test_an_ambiguous_source_date_still_states_its_year() -> None:
    takvim = source("The term starts on 04/03/2026.")
    assert isinstance(verdict("The 2026 academic year starts soon [S1].", takvim, lang="en"), Completed)


def test_a_held_marker_fragment_at_the_end_is_never_shown() -> None:
    verifier = AnswerVerifier(prompt(source("Kayıt 1 Eylül'de başlar.")), "", "tr", ZONE)
    events = verifier.feed("Kayıt 1 Eylül'de başlar [S1].\n<<NO_ANS\n") + verifier.finish("stop")
    assert isinstance(events[-1], Completed) and "<<" not in events[-1].text


# --- review round 31 ----------------------------------------------------------------------------


def test_a_number_before_a_university_name_is_a_fact() -> None:
    burs = source("Hacettepe Üniversitesi öğrencilerine burs verilir.")
    assert isinstance(verdict("Her yıl 20 Hacettepe Üniversitesi öğrencisine burs verilir [S1].", burs), Replace)
    assert isinstance(verdict("Başvurular 30 Eylül Hacettepe Üniversitesi birimine yapılır [S1].", burs), Replace)
    assert isinstance(verdict("Onsekiz Mart Üniversitesi öğrencilerine de burs verilir [S1].", burs), Completed)


def test_an_ordinal_without_a_space_is_no_link() -> None:
    kat = source("Öğrenci İşleri binanın 5. katındadır.")
    assert isinstance(verdict("Öğrenci İşleri binanın 5.katındadır [S1].", kat), Completed)


def test_a_link_problem_is_reported_as_its_reason() -> None:
    verifier = AnswerVerifier(prompt(source("Başvuru sayfası yoktur.")), "", "tr", ZONE)
    assert verifier.check("Başvuru https://evil.example/x adresinden [S1].").problem == "ungrounded_link"


def test_neighbouring_phone_numbers_are_read_apart() -> None:
    tel = source("Tel: 0312 210 50 00 - 0312 210 50 01")
    good = verify_answer(prompt(tel), "Arayın: [0312 210 50 00](tel:+903122105000) [S1].", "", "tr", ZONE)
    assert isinstance(good[-1], Completed)


def test_an_ordinal_with_a_suffix_is_no_link() -> None:
    kat = source("Öğrenci İşleri binanın 5. katındadır, 10. madde uygulanır.")
    assert isinstance(verdict("Öğrenci İşleri binanın 5.kat'ındadır [S1].", kat), Completed)
    assert isinstance(verdict("Bu durumda 10.madde uygulanır [S1].", kat), Completed)


# --- review round 32 ----------------------------------------------------------------------------


def test_her_iki_is_no_count() -> None:
    belge = source("Kimlik ve transkript 15 Ağustos'a kadar teslim edilir.")
    assert isinstance(verdict("Her iki belgeyi de 15 Ağustos'a kadar teslim edin [S1].", belge), Completed)


def test_a_sources_footer_is_no_link_definition() -> None:
    harc = source("Harç 1500 TL'dir. Önlisans Yönetmeliği.")
    text = "Harç 1500 TL'dir [S1].\nKaynaklar:\n[S1]: Önlisans Yönetmeliği"
    assert isinstance(verify_answer(prompt(harc), text, "", "tr", ZONE)[-1], Completed)
    fact = "Harç 1500 TL'dir [S1].\n[S1]: Yönetmelik madde 99"
    assert isinstance(verify_answer(prompt(harc), fact, "", "tr", ZONE)[-1], Replace)  # its words stay facts


def test_an_iso_date_is_no_short_year_range() -> None:
    yonetmelik = source("Yönetmelik 2011-12-05 tarihinde yürürlüğe girdi. Başvuru 15 Ağustos.")
    assert isinstance(verdict("Yönetmelik 5 Aralık 2011'de yürürlüğe girdi [S1].", yonetmelik), Completed)
    assert isinstance(verdict("Başvuru 15 Ağustos 2012'de [S1].", yonetmelik), Replace)


def test_a_suffix_glued_after_a_full_stop_is_no_link() -> None:
    ucret = source("Ücret 1500 TL'dir. Ödeme banka ile yapılır.")
    assert isinstance(verdict("Ücret 1500 TL'dir.odeme banka ile yapılır [S1].", ucret), Completed)


def test_a_month_word_as_a_name_is_no_month() -> None:
    birim = source("Başvurular öğrenci işlerine yapılır.")
    assert isinstance(verdict("Kasım Bey'e başvurabilirsiniz [S1].", birim), Completed)
    assert isinstance(verdict("Nisan Yılmaz başvuruları alır [S1].", birim), Completed)
    assert isinstance(verdict("Başvurular Kasım'da alınır [S1].", birim), Replace)


def test_a_list_end_abbreviation_before_a_capital_ends_the_sentence() -> None:
    sentences, _ = split_sentences("Belgeler kimlik vb. Harç 9000 TL'dir [S2].", final=True)
    assert len(sentences) == 2
    sentences, _ = split_sentences("Kimlik vb. belgeler istenir [S2].", final=True)
    assert len(sentences) == 1


def test_a_hidden_character_in_a_marker_fragment_is_cut() -> None:
    kayit = source("Kayıt 1 Eylül'de başlar.")
    events = verify_answer(prompt(kayit), "Kayıt 1 Eylül'de başlar [S1].\n<​<NO", "", "tr", ZONE)
    assert isinstance(events[-1], Completed) and "<" not in events[-1].text


def test_a_count_after_a_small_number_may_be_two_numbers() -> None:
    madde = source("Madde 4: Program 100 kişilik kontenjan tanır.")
    assert isinstance(verdict("Madde 4 100 kişilik kontenjan tanır [S1].", madde), Completed)


def test_a_labelled_line_keeps_its_facts_and_honorifics_mark_names() -> None:
    harc = source("Harç 1500 TL'dir.")
    text = "Harç 1500 TL'dir [S1].\n[Not]: 99 TL ek ücret"
    assert isinstance(verify_answer(prompt(harc), text, "", "tr", ZONE)[-1], Replace)
    birim = source("Başvurular öğrenci işlerine yapılır.")
    assert isinstance(verdict("Başvuruları Kasım hoca alır [S1].", birim), Completed)


# --- review round 33 ----------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Bilgi yok.\n<\n<NO_ANSWER>>\nDiğer cümle [S1].",
    "Bilgi yok.\n<<N\nO_ANSWER>>\nDiğer cümle [S1].",
])
def test_a_marker_split_over_lines_is_never_shown(text: str) -> None:
    kayit = source("Diğer cümle.")
    for size in (1, 3, 7):
        events = streamed_with(kayit, text, size)
        assert not any(isinstance(e, Delta) and "<" in e.text for e in events), (text, size)
        assert isinstance(events[-1], Replace)


def streamed_with(candidate, text: str, size: int):
    verifier = AnswerVerifier(prompt(candidate), "", "tr", ZONE)
    events = []
    for i in range(0, len(text), size):
        events += verifier.feed(text[i : i + size])
    return events + verifier.finish("stop")


def test_a_marker_split_after_text_on_its_line_is_caught() -> None:
    events = streamed_with(source("Bilgi."), "Bilgi yok [S1] <\n<NO_ANSWER>>\nDevam [S1].", 4)
    assert not any(isinstance(e, Delta) and "NO_ANSWER" in e.text for e in events)
    assert isinstance(events[-1], Replace)


# --- review round 34 ----------------------------------------------------------------------------


def test_a_lowercase_list_after_an_intro_line_is_a_list() -> None:
    belge = source("Kimlik fotokopisi ve öğrenci belgesi istenir.")
    text = "Gerekli belgeler:\n1. kimlik fotokopisi [S1]\n2. öğrenci belgesi [S1]"
    for size in (1, 5, 200):
        assert isinstance(streamed_with(belge, text, size)[-1], Completed), size


def test_a_lowercase_ordinal_alone_is_a_fact() -> None:
    sinif = source("Dördüncü sınıf öğrencileri staj yapar.")
    events = verify_answer(prompt(sinif), "Bilgi [S1].\n1. sınıf öğrencileri staj yapar [S1].", "", "tr", ZONE)
    assert isinstance(events[-1], Replace)


def test_a_direct_check_keeps_a_lowercase_ordinal() -> None:
    verifier = AnswerVerifier(prompt(source("Dördüncü sınıf öğrencileri staj yapar.")), "", "tr", ZONE)
    assert verifier.check("1. sınıf öğrencileri staj yapar [S1].").problem == "ungrounded_fact"
    assert verifier.check("1. Dördüncü sınıf öğrencileri staj yapar [S1].").ok


# --- review round 35 ----------------------------------------------------------------------------


def test_an_answer_amount_never_reads_as_a_day_and_month() -> None:
    kayit = source("Kayıtlar 12 Ekim'de başlar.")
    assert isinstance(verdict("Harç ücreti 12.10 TL'dir [S1].", kayit), Replace)
    assert isinstance(verdict("Kayıtlar 12.10'da başlar [S1].", kayit), Completed)


def test_a_source_clock_time_is_no_amount() -> None:
    ofis = source("Ofis saat 14:30'da açılır.")
    assert isinstance(verdict("Ücret 14,30 TL'dir [S1].", ofis), Replace)
    gpa = source("Not ortalaması en az 2.50 olmalıdır.")
    assert isinstance(verdict("Not ortalaması en az 2,50 olmalıdır [S1].", gpa), Completed)


def test_long_numbers_are_compared_exactly() -> None:
    ref = source("Referans 1234567890123456789012345678999")
    assert isinstance(verdict("Referans numaranız 1234567890123456789012345678901 [S1].", ref), Replace)
    assert isinstance(verdict("Referans numaranız 1234567890123456789012345678999 [S1].", ref), Completed)


# --- review round 36 ----------------------------------------------------------------------------


def test_emphasis_between_digits_joins_them() -> None:
    form = source("1 adet form ve 500 kişilik salon.")
    for text in ("Harç ücreti **1**500 TL [S1].", "Harç ücreti 1\\.500 TL [S1].", "Harç ücreti 1`500` TL [S1]."):
        assert isinstance(verdict(text, form), Replace), text


def test_a_list_ends_at_a_blank_line_for_lowercase_items() -> None:
    staj = source("Başvuru formu ve kimlik istenir. Öğrenciler staj yapar.")
    text = "1. Başvuru formu [S1]\n2. Kimlik [S1]\n\n3. dönem öğrencileri staj yapar [S1]."
    assert isinstance(streamed_with(staj, text, 4)[-1], Replace)
    listed = "Gerekli belgeler:\n1. başvuru formu [S1]\n2. kimlik [S1]"
    assert isinstance(streamed_with(staj, listed, 4)[-1], Completed)


# --- review round 37 ----------------------------------------------------------------------------


def test_uppercase_and_unicode_hosts_are_links() -> None:
    basvuru = source("Başvurular öğrenci işleri sayfasından yapılır.")
    for text in ("Başvuru için KAYIT-UNI.ACADEMY adresine gidin [S1].",
                 "Başvuru kayıt-üniversite.com adresinden yapılır [S1].",
                 "Başvuru kayıt-üniversite.academy adresinden yapılır [S1]."):
        assert isinstance(verdict(text, basvuru), Replace), text
    for text in ("Başvuruyu Prof.Dr. Ayşe Kaya onaylar [S1].", "Başvurular yapılır.Ayrıca form doldurulur [S1].",
                 "Belgeler T.C. kimlik kartı ile verilir [S1]."):
        assert isinstance(verdict(text, basvuru), Completed), text


def test_a_cut_after_an_abbreviation_waits_for_its_citation() -> None:
    harc = source("Harç 1500 TL.")
    ucret = source("Ücret 9000 TL.")
    long = "Harç " + "çok " * ((MAX_SENTENCE_CHARS - 20) // 4) + "Dr. " + "uzun " * 30 + "ücreti 9000 TL [S2]."
    events = verify_answer(prompt(harc, ucret), long, "", "tr", ZONE)
    assert isinstance(events[-1], Completed)
    wrong = long.replace("9000 TL [S2]", "1500 TL [S2]").replace("Harç ", "Ücret 1500 ", 1)
    assert isinstance(verify_answer(prompt(harc, ucret), wrong, "", "tr", ZONE)[-1], Replace)


def test_a_long_answer_of_short_lines_is_checked_in_linear_time() -> None:
    import time

    kayit = source("Kayıt yapılır.")
    text = "Kayıt yapılır [S1].\n" * 3000
    started = time.perf_counter()
    events = verify_answer(prompt(kayit), text, "", "tr", ZONE)
    assert isinstance(events[-1], Completed)
    assert time.perf_counter() - started < 15


def test_a_cut_right_after_dr_waits_for_its_citation() -> None:
    harc = source("Harç 1500 TL.")
    onay = source("Kaya onaylar.")
    text = "Harç 1500 " + "a" * (MAX_SENTENCE_CHARS - 14) + " Dr. Kaya onaylar [S2]."
    assert isinstance(verify_answer(prompt(harc, onay), text, "", "tr", ZONE)[-1], Replace)


def test_lowercase_titles_and_mixed_case_known_tlds() -> None:
    basvuru = source("Başvurular öğrenci işleri sayfasından yapılır.")
    assert isinstance(verdict("Başvuruyu prof.dr. ayşe kaya onaylar [S1].", basvuru), Completed)
    assert isinstance(verdict("Başvuru kayıt-üniversite.Com adresinden yapılır [S1].", basvuru), Replace)


# --- review round 38 ----------------------------------------------------------------------------


def test_a_link_cut_by_the_window_edge_is_no_problem() -> None:
    duyuru = source("Duyuru: https://www.uni.edu.tr/duyuru/123 Kayıt yapılır.")
    text = "Duyuru: https://www.uni.edu.tr/duyuru/123 [S1].\n" + "Kayıt yapılır [S1].\n" * 120
    assert isinstance(verify_answer(prompt(duyuru), text, "", "tr", ZONE)[-1], Completed)


def test_a_source_hour_is_no_bare_count() -> None:
    sinav = source("Sınav 14.00 başlar.")
    assert isinstance(verdict("Sınava 14 öğrenci katılabilir [S1].", sinav), Replace)
    assert isinstance(verdict("Sınav 14.00'te başlar [S1].", sinav), Completed)


def test_numbered_room_abbreviation_is_no_link() -> None:
    amfi = source("Sınav 1 Nolu Amfi'de yapılır.")
    assert isinstance(verdict("Sınav 1 No.lu Amfi'de yapılır [S1].", amfi), Completed)


def test_a_shortened_path_of_a_known_link_is_unknown() -> None:
    takvim = source("Takvim: https://uni.edu.tr/duyuru/2026/kayit-takvimi")
    assert isinstance(verdict("[başvuru](https://uni.edu.tr/duyuru) [S1].", takvim), Replace)
    assert isinstance(verdict("Ayrıntı uni.edu.tr sitesinde [S1].", takvim), Completed)


def test_capital_english_number_words_in_a_source() -> None:
    kapanis = source("Applications close within THIRTY DAYS.")
    assert isinstance(verdict("Applications close within 30 days [S1].", kapanis, lang="en"), Completed)


def test_the_window_never_starts_inside_a_link() -> None:
    from app.services.rag import grounding

    assert grounding._from_word("ttps://uni.edu.tr/x " + "a" * grounding._TAIL_CHARS)[:5] == "aaaaa"
    duyuru = source("Duyuru: https://www.uni.edu.tr/duyuru/123 Kayıt yapılır.")
    for pad in range(20):  # one of them puts the window's edge right after the "h" of "https"
        shift = "Kayıt yapılır [S1]." + " " * pad + "\n"  # moves the edge, not the link
        text = "Duyuru: https://www.uni.edu.tr/duyuru/123 [S1].\n" + shift + "Kayıt yapılır [S1].\n" * 100
        assert isinstance(verify_answer(prompt(duyuru), text, "", "tr", ZONE)[-1], Completed), pad


# --- review round 39 ----------------------------------------------------------------------------


def test_a_currency_amount_in_a_source_is_no_date() -> None:
    ucret = source("Application fee: $12.10")
    assert isinstance(verdict("Applications close on October 12 [S1].", ucret, lang="en"), Replace)


def test_a_long_run_after_an_end_mark_never_stalls_the_stream() -> None:
    import time

    harc = source("Ücret 1500 TL'dir.")
    for tail in (" " * 30000, "[S1]" * 8000):
        verifier = AnswerVerifier(prompt(harc), "", "tr", ZONE)
        started = time.perf_counter()
        events = verifier.feed("Ücret 1500 TL'dir [S1].")
        for i in range(0, len(tail), 16):
            events += verifier.feed(tail[i : i + 16])
        assert any(isinstance(e, Delta) for e in events)  # released before the end
        assert len(verifier._buffer) < 5000
        assert time.perf_counter() - started < 10


# --- review round 40 ----------------------------------------------------------------------------


def test_links_in_a_source_header_are_known() -> None:
    burs = dataclasses.replace(source("Burs başvuruları alınır."), context_header="bkz. www.uni.edu.tr/burs")
    assert isinstance(verdict("Ayrıntı www.uni.edu.tr/burs adresinde [S1].", burs), Completed)
    assert isinstance(verdict("Ayrıntı www.uni.edu.tr/kredi adresinde [S1].", burs), Replace)


def test_words_and_file_types_after_a_dot_are_no_hosts() -> None:
    kart = source("Bring your student ID card. The office opens at 9. Uzm. Dr. Kaya sees students.")
    for text in ("Bring your student ID card.the office opens at 9 [S1].",
                 "Forms are processed with Node.js tools [S1].",
                 "UZM.DR Kaya sees students [S1].",
                 "Fill in form.pdf at the office [S1]."):
        assert isinstance(verdict(text, kart, lang="en"), Completed), text
    assert isinstance(verdict("Apply at kart.academy today [S1].", kart, lang="en"), Replace)


def test_number_words_of_the_other_language_are_checked() -> None:
    itiraz = source("İtirazlar 15 iş günü içinde yapılır.")
    assert isinstance(verdict("Objections are filed within otuz iş günü [S1].", itiraz, lang="en"), Replace)
    assert isinstance(verdict("Objections are filed within on beş iş günü [S1].", itiraz, lang="en"), Completed)
    ten = source("Kimlik kartı gerekir.")
    assert isinstance(verdict("Ten rengi önemli değil, kimlik kartı gerekir [S1].", ten), Completed)
    assert isinstance(verdict("Bring twenty five forms [S1].", ten, lang="tr"), Replace)


def test_a_phone_in_a_source_header_is_known() -> None:
    iletisim = dataclasses.replace(source("Burs başvuruları alınır."), context_header="İletişim 0212 383 70 00")
    assert isinstance(verdict("Arayın: [telefon](tel:+902123837000) [S1].", iletisim), Completed)
    assert isinstance(verdict("Arayın: [telefon](tel:+902123837001) [S1].", iletisim), Replace)


# --- review round 41 ----------------------------------------------------------------------------


def test_an_angle_bracket_target_with_a_blank_is_unknown() -> None:
    sayfa = source("Başvuru: https://uni.edu.tr/x")
    assert isinstance(verdict("[Başvuru](<https://uni.edu.tr/x>) [S1].", sayfa), Completed)
    assert isinstance(verdict("[Başvuru](<https://uni.edu.tr/x evil/path>) [S1].", sayfa), Replace)
    assert isinstance(verdict("Bkz. [b].\n\n[b]: <https://uni.edu.tr/x evil> [S1]", sayfa), Replace)


# --- review round 42 ----------------------------------------------------------------------------


def test_a_scale_word_changes_the_number() -> None:
    butce = source("Bütçe 2 milyon TL olarak belirlendi.")
    assert isinstance(verdict("Bütçe 2 milyar TL'dir [S1].", butce), Replace)
    assert isinstance(verdict("Bütçe 2 milyon TL'dir [S1].", butce), Completed)
    assert isinstance(verdict("Bütçe iki milyar TL'dir [S1].", butce), Replace)
    assert isinstance(verdict("Bütçe 2.000.000 TL'dir [S1].", butce), Completed)
    fund = source("The fund is 1.5 million dollars.")
    assert isinstance(verdict("The fund is 1.5 billion dollars [S1].", fund, lang="en"), Replace)
    assert isinstance(verdict("The fund is 1.5 million dollars [S1].", fund, lang="en"), Completed)


def test_a_digit_and_bin_are_one_amount() -> None:
    harc = source("Harç ücreti 2.000 TL'dir.")
    assert isinstance(verdict("Harç ücreti 2 bin TL'dir [S1].", harc), Completed)
    assert isinstance(verdict("Harç ücreti 3 bin TL'dir [S1].", harc), Replace)
    bin_tl = source("Harç ücreti 2 bin TL'dir.")
    assert isinstance(verdict("Harç ücreti 2.000 TL'dir [S1].", bin_tl), Completed)
    assert isinstance(verdict("Harç ücreti 2 TL'dir [S1].", bin_tl), Replace)


def test_a_three_digit_id_in_a_citation_list_must_exist() -> None:
    kontenjan = source("Kontenjan 100 kişidir.")
    assert isinstance(verdict("Kontenjan 100 kişidir [S1, S100].", kontenjan), Replace)
    assert isinstance(verdict("Kontenjan 100 kişidir [bkz. S100].", kontenjan), Replace)
    derslik = source("Sınav S205 nolu derslikte yapılır.")
    assert isinstance(verdict("Sınav S205 dersliğinde yapılır [S1, S205 nolu derslik].", derslik), Completed)


def test_scale_words_read_with_the_number_before_them() -> None:
    butce = source("Bütçe 2 milyon TL, süre 2 yıl.")
    assert isinstance(verdict("Bütçe iki milyar TL'dir [S1].", butce), Replace)  # never a bare 2
    assert isinstance(verdict("Bütçe iki milyon TL'dir [S1].", butce), Completed)
    fon = source("Fon 1,5 milyon TL'dir.")
    assert isinstance(verdict("Fon 1.500.000 TL'dir [S1].", fon), Completed)
    kontenjan = source("Kontenjan 100 kişidir.")
    assert isinstance(verdict("Kontenjan 100 kişidir [S1] [bkz. S100].", kontenjan), Replace)


# --- review round 43 ----------------------------------------------------------------------------


def test_a_mixed_case_host_is_a_link() -> None:
    form = source("Başvuru formu doldurulur.")
    for text in ("Başvuru için Kayit.Academy adresine gidin [S1].", "Başvuru için Kayit.Help/form adresine gidin [S1].",
                 "Başvuru için kayit.aCaDemy adresine gidin [S1]."):
        assert isinstance(verdict(text, form), Replace), text


# --- review round 44 ----------------------------------------------------------------------------


def test_a_marker_split_over_held_lines_is_never_shown() -> None:
    harc = source("Harç 1500 TL'dir.")
    verifier = AnswerVerifier(prompt(harc), "", "tr", ZONE)
    events = verifier.feed("Harç 1500 TL [S1].\nBilgi <<NO\n") + verifier.feed("_ANS")
    events += verifier.finish("stop")
    shown = "".join(e.text for e in events if isinstance(e, Delta))
    assert "<<" not in shown and "_ANS" not in shown
    assert "Harç 1500 TL" in shown


def test_an_ambiguous_slash_date_must_hold_both_ways() -> None:
    sinav = source("Sınav 4 Mart 2026.")
    assert isinstance(verdict("The exam is on 04/03/2026 [S1].", sinav, lang="en"), Replace)
    assert isinstance(verdict("The exam is on 03/04/2026 [S1].", source("Sınav 03/04/2026."), lang="en"), Completed)


def test_phones_on_separate_lines_stay_apart() -> None:
    tel = source("Tel:\n0312 210 50 00\n0312 210 50 01")
    assert isinstance(verdict("[Arayın](tel:+903122105000) [S1].", tel), Completed)
    assert isinstance(verdict("[Arayın](tel:+903122105001) [S1].", tel), Completed)  # the second line's
    tarih = source("Telefon: 0312 210 50 00 15 Ağustos")
    assert isinstance(verdict("[Arayın](tel:+903122105000) [S1].", tarih), Completed)
    assert isinstance(verdict("[Arayın](tel:0312-210-50) [S1].", tarih), Replace)  # too short a part


# --- review round 45 ----------------------------------------------------------------------------


def test_a_held_marker_lookalike_keeps_the_sentence_after_it() -> None:
    kayit = source("Kayıt 15 Eylül'de başlar.")
    verifier = AnswerVerifier(prompt(kayit), "", "tr", ZONE)
    events = verifier.feed("Hesap: a << No\nKayıt 15 Eylül'de başlar [S1].") + verifier.finish("stop")
    assert isinstance(events[-1], Completed)
    assert "Kayıt 15 Eylül'de başlar" in events[-1].text


# --- review round 46 ----------------------------------------------------------------------------


def test_a_scaled_number_is_read_in_the_writers_convention() -> None:
    butce = source("Bütçe 25 milyon TL'dir.")
    assert isinstance(verdict("Bütçe 2,5 milyon TL'dir [S1].", butce), Replace)
    assert isinstance(verdict("Bütçe 25 milyon TL'dir [S1].", butce), Completed)
    harc = source("Harç 1.500 TL'dir.")
    assert isinstance(verdict("Harç 1.500 bin TL'dir [S1].", harc), Replace)
    fon = source("Fon 2,5 milyon TL'dir.")
    assert isinstance(verdict("Fon 2,5 milyon TL'dir [S1].", fon), Completed)


def test_an_english_source_reads_commas_as_thousands() -> None:
    cap = source("Capacity is 1,500 students for the program and the fee is paid in full.")
    assert isinstance(verdict("Capacity is 1.5 students [S1].", cap, lang="en"), Replace)
    assert isinstance(verdict("Capacity is 1,500 students [S1].", cap, lang="en"), Completed)
    from app.services.rag.grounding import source_convention

    assert source_convention("Capacity is 1,500 students for the program and the fee is paid.") == "en"
    assert source_convention("Capacity: 1,500 students") == "any"  # too few words to tell


def test_adjacent_scale_words_are_separate_numbers() -> None:
    aralik = source("Katılım 2000 ile 3000 kişi arasındadır.")
    assert isinstance(verdict("Katılım iki bin üç bin kişi arasındadır [S1].", aralik), Completed)
    toplam = source("Katılım 5000 kişidir.")
    assert isinstance(verdict("Katılım iki bin üç bin kişidir [S1].", toplam), Replace)
    assert isinstance(verdict("Katılım iki milyon beş yüz bin kişidir [S1].", source("Katılım 2.500.000 kişidir.")), Completed)


def test_a_plain_decimal_is_no_date() -> None:
    kayit = source("Kayıtlar 12 Ekim'de başlar.")
    assert isinstance(verdict("Ortalama not 12.10 olmalıdır [S1].", kayit), Replace)
    assert isinstance(verdict("Kayıtlar 12.10 tarihinde başlar [S1].", kayit), Completed)


def test_source_convention_with_turkish_names_and_day_months_past_hours() -> None:
    from app.services.rag.grounding import source_convention

    assert source_convention("Capacity at Boğaziçi is 1,500 students for the program and the fee.") == "en"
    assert source_convention("Boğaziçi capacity: 1,500 students in the hall") == "any"
    kayit = source("Kayıtlar 25 Ekim'de başlar.")
    assert isinstance(verdict("Ortalama 25.10 olmalıdır [S1].", kayit), Replace)
    assert isinstance(verdict("Kayıtlar 25.10 tarihinde başlar [S1].", kayit), Completed)


@pytest.mark.parametrize(
    ("sentence", "lang", "sources", "held"),
    [
        ("Harç 1500 TL [S1].", "tr", ["Harç ücreti 1.500,00 TL'dir."], True),
        ("Son gün 5 Ocak [S1].", "tr", ["Son ödeme 5 Ocak 2027"], True),
        ("The deadline is January 5, 2027 [S1].", "en", ["Son ödeme 5 Ocak 2027"], True),
        ("1. Belgeleri hazırlayın [S1].", "tr", ["Belgeler hazırlanır."], True),
        ("Harç 2000 TL [S1].", "tr", ["Harç 1.500 TL"], False),
        ("GANO 2.5 olmalı [S1].", "tr", ["2 yarıyıl"], False),
        ("Harç 1500 TL [S1].", "tr", ["Genel bilgi.", "1.500 TL"], True),
        ("Harç 1500 TL [S1].", "tr", [], False),
    ],
)
def test_facts_grounded_reads_as_the_answer_check(sentence: str, lang: str, sources: list[str], held: bool) -> None:
    """The evaluation's reading (Spec 06 section 3) is the live check's (RAG-101)."""
    from app.services.rag.grounding import SourceView, facts_grounded

    assert facts_grounded(sentence, lang, [SourceView(text) for text in sources], ZoneInfo("Europe/Istanbul")) is held


def test_facts_grounded_reads_a_source_as_the_prompt_showed_it() -> None:
    from app.services.rag.grounding import SourceView, facts_grounded

    # A URL's digits are a page id, never a fee; the title's year counts.
    zone = ZoneInfo("Europe/Istanbul")
    assert not facts_grounded("Harç 1500 TL [S1].", "tr", [SourceView("Bkz. https://x.edu.tr/duyuru/1500")], zone)
    assert facts_grounded("Takvim 2026 yılı için [S1].", "tr", [SourceView("Ders kayıtları", title="2026 Akademik Takvim")], zone)
    # The day is the institution's: 22:30 UTC on 31 December is 1 January in Istanbul.
    late = SourceView("Duyuru", published_at=datetime(2025, 12, 31, 22, 30, tzinfo=UTC))
    assert facts_grounded("Duyuru 1 Ocak 2026'da yayımlandı [S1].", "tr", [late], zone)
    assert not facts_grounded("Duyuru 1 Ocak 2026'da yayımlandı [S1].", "tr", [late], ZoneInfo("UTC"))
    # The stream's list order: a lowercase item's marker is no fact when it is in the list.
    assert facts_grounded("1. belgeleri hazırlayın [S1].", "tr", [SourceView("Belgeler.")], zone, markers={1})
    assert not facts_grounded("1. belgeleri hazırlayın [S1].", "tr", [SourceView("Belgeler.")], zone)


@pytest.mark.parametrize(
    ("text", "needle", "lang", "stated"),
    [
        ("Staj bir yarıyıl sürer [S2].", "2 yarıyıl", "tr", False),  # S2 is a citation id
        ("The fee is 1,500 TL.", "1.5", "en", False),  # read in the answer's convention
        ("1. öğretim ücreti 500 TL [S1].", "2. Öğretim", "tr", False),  # the needle keeps its 2
        ("2. öğretim ücreti 500 TL [S1].", "2. Öğretim", "tr", True),
        ("Harç 1.500,00 TL.", "1500 TL", "tr", True),
        ("Ücretler:\n2. Öğretim ücreti 500 TL [S1].", "2. Öğretim", "tr", True),  # no line drops its number
    ],
)
def test_states_reads_both_as_answer_text(text: str, needle: str, lang: str, stated: bool) -> None:
    from app.services.rag.grounding import states

    assert states(text, needle, lang) is stated


def test_fact_words_are_the_readers_month_and_number_names() -> None:
    from app.services.rag.grounding import fact_words

    words = fact_words()
    assert {"mart", "march", "may", "iki", "two", "milyon"} <= words
    assert "harç" not in words


def test_states_reads_the_needle_in_its_own_language() -> None:
    from app.services.rag.grounding import states

    assert states("The fee is 1,500 TL.", "1.500 TL", "en", "tr")
    assert not states("The fee is 1,500 TL.", "1.500 TL", "en")


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("Harç [S1] ödenir.", True),
        ("Harç (S1) ödenir.", True),
        ("S205 salonunda.", False),  # a room number in prose
    ],
)
def test_without_citations_drops_only_citing_ids(text: str, gone: bool) -> None:
    import re as _re

    from app.services.rag.grounding import without_citations

    left = without_citations(text)
    assert (_re.search(r"S\d", left) is None) is gone
    assert "Harç" in left or "salonunda" in left


def test_states_reads_a_date_the_text_writes_as_one() -> None:
    from app.services.rag.grounding import states

    assert states("Kayıtlar 25.10'da başlar.", "25 Ekim", "tr")
    assert not states("Ders 12.10 saat sürer.", "12 Ekim", "tr")
