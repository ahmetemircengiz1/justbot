"""Golden set schema, variants, split and the locked-set guard (Spec 06 section 2.1)."""

# covers: EVL-001, EVL-002, EVL-003, EVL-005

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from eval.golden import (
    GoldenError,
    GoldenItem,
    LockedSetError,
    check_readable,
    dev_shares,
    dump,
    expand,
    folded,
    followup,
    load,
    main,
    parse,
    report,
    split,
    split_lines,
    translated,
    typo,
)


def raw(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "q001",
        "bot": "ogrenci-isleri",
        "lang": "tr",
        "class_i": "i1",
        "question": "Öğrenci belgesi nasıl alınır?",
        "answerable": True,
        "key_facts": [{"any_of": ["e-Devlet"]}],
        "expected_sources": [{"doc": "ogrenci-belgesi", "article_no": "3"}],
        "origin": "manual",
    }
    base.update(changes)
    return base


def golden(**changes: object) -> GoldenItem:
    return GoldenItem.model_validate(raw(**changes))


def lines(*items: dict[str, object]) -> list[str]:
    return [json.dumps(i, ensure_ascii=False) for i in items]


# ------------------------------------------------------------------ schema


def test_a_valid_item_round_trips() -> None:
    item = golden()
    assert parse(split_lines(dump([item]))) == [item]
    odd = golden(question="satır\u2028ayırıcı\x85var?")  # line separators a JSON string may hold
    assert parse(split_lines(dump([odd]))) == [odd]


@pytest.mark.parametrize(
    ("changes", "where"),
    [
        ({"lang": "de"}, "lang"),
        ({"class_i": "i9"}, "class_i"),
        ({"origin": "scraped"}, "origin"),
        ({"question": ""}, "question"),
        ({"id": "Q 1"}, "id"),
        ({"bot": "Öğrenci"}, "bot"),
        ({"extra": 1}, "extra"),
        ({"key_facts": []}, "answerable item needs"),
        ({"answerable": False}, "unanswerable item has no"),
        ({"key_facts": [{"any_of": []}]}, "any_of"),
        ({"key_facts": [{"any_of": [""]}]}, "non-empty"),
        ({"must_not_contain": [""]}, "non-empty"),
        ({"variant": "typo"}, "go together"),
        ({"variant": "typo", "variant_of": "q002", "id": "q001~typo"}, "base id"),
        ({"variant": "followup", "variant_of": "q001", "id": "q001~followup"}, "earlier turn"),
        ({"id": "q010~typo"}, "only a variant"),
    ],
)
def test_an_invalid_item_is_rejected_with_its_line(changes: dict[str, object], where: str) -> None:
    with pytest.raises(GoldenError) as caught:
        parse(["", *lines(raw(**changes))], "set.jsonl")
    assert "set.jsonl:2:" in str(caught.value)
    assert where in str(caught.value)


def test_unanswerable_items_carry_no_labels_but_may_ban_phrases() -> None:
    item = golden(answerable=False, key_facts=[], expected_sources=[], must_not_contain=["harç iade edilir"])
    assert not item.answerable


def test_broken_json_and_repeated_ids_are_named() -> None:
    with pytest.raises(GoldenError, match=r"x:1: not JSON"):
        parse(["{"], "x")
    with pytest.raises(GoldenError, match=r"x:2: id 'q001' already on line 1"):
        parse(lines(raw(), raw()), "x")


def test_ids_are_unique_across_files(tmp_path: Path) -> None:
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_text(lines(raw())[0], encoding="utf-8")
    b.write_text(lines(raw())[0], encoding="utf-8")
    with pytest.raises(GoldenError, match="already in"):
        load([a, b])


# ------------------------------------------------------------------ locked set


def test_the_locked_set_is_refused_before_it_is_read(tmp_path: Path) -> None:
    locked = tmp_path / "golden" / "locked"
    locked.mkdir(parents=True)
    path = locked / "test.jsonl"
    path.write_text(lines(raw())[0], encoding="utf-8")
    with pytest.raises(LockedSetError):
        load([path])
    with pytest.raises(LockedSetError):
        load([tmp_path / "golden" / "dev" / ".." / "locked" / "test.jsonl"])  # ".." does not get round it
    with pytest.raises(LockedSetError):  # a path not on disk keeps its case: "LOCKED" is refused too
        check_readable(tmp_path / "elsewhere" / "LOCKED" / "x.jsonl")
    for copy in ("locked-backup/test.jsonl", "locked.jsonl", "locked_v2/x.jsonl"):
        with pytest.raises(LockedSetError):
            check_readable(tmp_path / "golden" / copy)
    assert [i.id for i in load([path], allow_locked=True)] == ["q001"]  # the final report's leave


def test_a_link_into_the_locked_set_is_refused(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "test.jsonl").write_text(lines(raw())[0], encoding="utf-8")
    link = tmp_path / "innocent.jsonl"
    try:
        link.symlink_to(locked / "test.jsonl")
    except OSError:
        pytest.skip("symbolic links need a privilege here")
    with pytest.raises(LockedSetError):
        load([link])


def test_the_command_line_refuses_the_locked_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    path = locked / "test.jsonl"
    path.write_text(lines(raw())[0], encoding="utf-8")
    assert main(["report", str(path)]) == 1
    assert "EVL-005" in capsys.readouterr().err
    assert main(["validate", str(path), "--allow-locked"]) == 0


# ------------------------------------------------------------------ variants


def test_a_typo_swaps_two_letters_of_one_word_and_no_digit() -> None:
    item = golden(question="2026 güz dönemi kayıt tarihleri nedir?")
    made = typo(item)
    assert made is not None and made.id == "q001~typo" and made.variant_of == "q001"
    assert made.question != item.question and sorted(made.question) == sorted(item.question)
    assert "2026" in made.question
    assert made.key_facts == item.key_facts and made.expected_sources == item.expected_sources
    assert typo(golden(question="2026 ve 15.09?")) is None
    coded = typo(golden(question="MATH101 ve CENG-101 sınavı?"))
    assert coded is not None and "MATH101" in coded.question and "CENG-101" in coded.question
    for n in range(30):  # whichever word the id picks, ordinals, units and a word after a number stay
        made = typo(golden(id=f"q{n:03d}", lang="en", question="When is the second exam week, 3 months later or 2 aylik?"))
        assert made is None or all(w in made.question for w in ("second", "week", "months", "aylik"))
    for n in range(20):  # a code before its number and a suffix after an apostrophe stay
        made = typo(golden(id=f"q{n:03d}", question="Math 101 dersinin 3'üncü yarıyıl kredisi kaçtır?"))
        assert made is None or ("Math 101" in made.question and "3'üncü" in made.question)
    for n in range(20):  # a softened ordinal and a half stay
        made = typo(golden(id=f"q{n:03d}", question="Dördüncü sınıf yarım dönem staj başvurusu?"))
        assert made is None or ("Dördüncü" in made.question and "yarım" in made.question)
    for n in range(20):  # a unit after a number word stays
        made = typo(golden(id=f"q{n:03d}", question="Üç aydır kayıt yapamıyorum, neden?"))
        assert made is None or "aydır" in made.question
        made = typo(golden(id=f"q{n:03d}", question="Kayıt yapamıyorum: üç farklı belgeyi istiyorlar mı?"))
        assert made is None or "farklı" in made.question  # any word right after a number word
        made = typo(golden(id=f"q{n:03d}", question="Kayıt yapamıyorum: 3 farklı belgeyi istiyorlar mı?"))
        assert made is None or "3 farklı" in made.question  # any word right after a number
        made = typo(golden(id=f"q{n:03d}", question="Ödeme bu aylık mı yapılacak?"))
        assert made is None or "aylık" in made.question  # a unit word, a number or not
    for n in range(20):  # whichever word the id picks, an ordinal stays
        made = typo(golden(id=f"q{n:03d}", question="Üçüncü hafta onuncu sınavı?"))
        assert made is None or ("Üçüncü" in made.question and "onuncu" in made.question)
    for n in range(20):  # whichever word the id picks, the date stays
        made = typo(golden(id=f"q{n:03d}", question="Ders kaydı 15 Şubat'tan önce mi başlar?"))
        assert made is not None and "Şubat'tan" in made.question
    for n in range(20):  # whichever word the id picks, the code and the address stay
        made = typo(golden(id=f"q{n:03d}", question="AKTS kredisi ubs.ogrenci.edu.tr adresinde mi?"))
        assert made is not None and "AKTS" in made.question and "ubs.ogrenci.edu.tr" in made.question


def test_a_variant_is_not_marked_reviewed() -> None:
    made = folded(golden(reviewed_by="ekip"))
    assert made is not None and made.reviewed_by is None  # the team reviewed the base, not this


def test_folding_drops_turkish_letters_only_from_the_question() -> None:
    made = folded(golden())
    assert made is not None and made.question == "Ogrenci belgesi nasil alinir?"
    assert made.key_facts == golden().key_facts
    assert folded(golden(question="How do I get a transcript?", lang="en")) is None


def test_a_followup_asks_again_after_the_question() -> None:
    made = followup(golden())
    assert made is not None and made.turns == (golden().question,) and made.question != golden().question
    assert followup(made) is None


def english(item: GoldenItem, **changes: object) -> GoldenItem:
    data = item.model_dump() | {"question": "How do I get a student certificate?", "key_facts": [{"any_of": ["via e-Government"]}]}
    return GoldenItem.model_validate(data | changes)


def test_translation_is_a_hook_for_a_live_model() -> None:
    made = translated(golden(), english)
    assert made is not None and made.lang == "en" and made.id == "q001~translated"
    assert made.key_facts[0].any_of == ("via e-Government",)
    assert translated(golden(lang="en", question="x?"), english) is None


def test_a_translation_may_keep_numbers_but_not_turkish() -> None:
    fee = golden(key_facts=[{"any_of": ["1.500 TL"]}])
    made = translated(fee, lambda i: english(i, key_facts=[{"any_of": ["1.500 TL"]}]))
    assert made is not None and made.key_facts[0].any_of == ("1.500 TL",)
    with pytest.raises(ValueError, match="Turkish"):
        translated(golden(), lambda i: english(i, key_facts=[{"any_of": ["e-Devlet üzerinden"]}]))
    campus = golden(question="Kütüphane Davutpaşa kampüsünde kaçta açılır?")
    named = translated(campus, lambda i: english(i, question="When does the library on Davutpaşa campus open?"))
    assert named is not None  # a proper name keeps its letters
    opening = golden(question="Davutpaşa kampüsünde kütüphane kaçta açılır?")
    with pytest.raises(ValueError, match="Turkish"):  # a one-word name that only opens a sentence: refused
        translated(opening, lambda i: english(i, question="When does the library on Davutpaşa campus open?"))
    with pytest.raises(ValueError, match="Turkish"):  # capitalized mid-sentence but not from the base
        translated(golden(), lambda i: english(i, question="How do I get the Öğrencinin certificate?"))
    applying = golden(question="Ne zaman biter?", key_facts=[{"any_of": ["Başvuru 5 Ocak'ta biter"]}])
    with pytest.raises(ValueError, match="Turkish"):  # a label's first word is no name either
        translated(applying, lambda i: english(i, question="When does Başvuru end?", key_facts=[{"any_of": ["ends on January 5"]}]))
    unaccented = golden(noisy=True, question="kayit ne zaman bitiyor", key_facts=[{"any_of": ["kayit tarihi"]}])
    with pytest.raises(ValueError, match="Turkish"):  # Turkish without its letters
        translated(unaccented, lambda i: english(i, question="kayit ne zaman bitiyor?", key_facts=[{"any_of": ["course registration"]}]))
    with pytest.raises(ValueError, match="Turkish"):  # mostly Turkish, one English word mixed in
        translated(unaccented, lambda i: english(i, question="kayit ne zaman ends?", key_facts=[{"any_of": ["course registration"]}]))
    with pytest.raises(ValueError, match="Turkish"):
        translated(unaccented, lambda i: english(i, question="When does registration end?", key_facts=[{"any_of": ["kayit tarihi"]}]))
    assert translated(unaccented, lambda i: english(i, question="When does registration end?", key_facts=[{"any_of": ["course registration"]}]))
    portal = golden(key_facts=[{"any_of": ["online"]}], must_not_contain=["pdf"])
    assert translated(portal, lambda i: english(i, key_facts=[{"any_of": ["online"]}], must_not_contain=["pdf"]))
    monthly = golden(question="Ne zaman biter?", key_facts=[{"any_of": ["Başvuru Ocak'ta biter"]}])
    with pytest.raises(ValueError, match="Turkish"):  # a capitalized month after it makes no name
        translated(monthly, lambda i: english(i, question="When does Başvuru end?", key_facts=[{"any_of": ["ends in January"]}]))
    with pytest.raises(ValueError, match="Turkish"):  # a sentence's first word is no name
        translated(golden(), lambda i: english(i, question="Öğrenci certificate how to get?"))
    library = golden(question="Kütüphane nerede?", key_facts=[{"any_of": ["Davutpaşa Kampüsü"]}])
    assert translated(library, lambda i: english(i, question="Where is the library?", key_facts=[{"any_of": ["Davutpaşa Campus"]}]))
    with pytest.raises(ValueError, match="Turkish"):  # a lowercase word from the base is no name
        translated(campus, lambda i: english(i, question="When does the library on campus open, kampüsünde?"))
    with pytest.raises(ValueError, match="question"):
        translated(golden(), lambda i: english(i, question=i.question))
    two_turns = golden(turns=["Harç ne kadar?"], question="Peki ne zaman ödenir?")
    with pytest.raises(ValueError, match="lost or added"):
        translated(two_turns, lambda i: english(i, turns=[]))


def test_a_translation_keeps_the_base_identity() -> None:
    made = translated(golden(), lambda i: english(i, id="q999", bot="kutuphane", answerable=True))
    assert made is not None and made.id == "q001~translated" and made.bot == golden().bot and made.root == "q001"


def test_expanding_twice_adds_nothing_and_keeps_bases_first() -> None:
    items = [golden(), golden(id="q002", question="Harç ne zaman ödenir?")]
    once = expand(items)
    assert expand(once) == once
    assert [i.id for i in once if i.variant is None] == ["q001", "q002"]
    assert {i.variant for i in once if i.variant} == {"typo", "folded", "followup"}


# ------------------------------------------------------------------ split and report


def test_the_split_keeps_variants_with_their_base() -> None:
    items = expand([golden(id=f"q{n:03d}", class_i=f"i{n % 5 + 1}") for n in range(40)])
    dev, locked = split(items)
    assert {i.root for i in dev}.isdisjoint({i.root for i in locked})
    assert len(dev) + len(locked) == len(items)


def test_adding_items_never_moves_one_already_split() -> None:
    first = [golden(id=f"q{n:03d}") for n in range(30)]
    dev, locked = split(first)
    grown = first + [golden(id=f"n{n:03d}") for n in range(50)]
    more_dev, more_locked = split(grown, dev_before={i.id for i in dev}, locked_before={i.id for i in locked})
    assert {i.id for i in dev} <= {i.id for i in more_dev}
    assert {i.id for i in locked} <= {i.id for i in more_locked}
    assert len(more_dev) == 48  # the stratum comes back to round(80 * 0.6)
    with pytest.raises(ValueError):
        split(first, dev_before={"q001"}, locked_before={"q001"})
    # Locked before, locked for good, even when the stratum's dev share runs short.
    held_dev, held_locked = split(first, locked_before={i.id for i in first})
    assert held_dev == [] and len(held_locked) == 30
    with pytest.raises(ValueError):
        split(first, 1.0)


def test_a_fresh_split_is_sixty_forty_in_every_stratum() -> None:
    items = [golden(id=f"q{n:03d}") for n in range(10)] + [
        golden(id=f"u{n:03d}", answerable=False, key_facts=[], expected_sources=[]) for n in range(3)
    ]
    dev, locked = split(items)
    assert dev_shares(dev, locked) == {"i1/tr/answerable": 0.6, "i1/tr/unanswerable": 2 / 3}  # round(1.8) = 2


def test_the_report_measures_against_the_evl_001_targets() -> None:
    items = [golden(id=f"q{n:03d}") for n in range(8)] + [
        golden(id="u001", answerable=False, key_facts=[], expected_sources=[]),
        golden(id="e001", lang="en", question="Transcript?"),
    ]
    result = report(expand(items, ("followup",)))
    assert result["items"] == 20
    shares = result["shares"]
    assert isinstance(shares, dict) and shares["followup"] == 0.5 and shares["unanswerable"] == 0.1
    short = result["short_of_targets"]
    assert isinstance(short, list) and any(s.startswith("items 20 < 400") for s in short)
    assert any(s.startswith("unanswerable") for s in short)
    assert report([golden(noisy=True, question="ders kaydi ne zaman")])["shares"]["misspelt_or_folded"] == 1.0  # type: ignore[index]
    hand_made = golden(id="h001", turns=["Harç ne kadar?"], question="Peki ne zaman?")
    assert report([hand_made])["shares"]["followup"] == 1.0  # type: ignore[index]
    assert len(report([])["short_of_targets"]) == 5  # type: ignore[arg-type]  # size and every share
    assert report([])["shares"] == {"unanswerable": None, "english": None, "misspelt_or_folded": None, "followup": None}


def test_a_bom_does_not_break_the_first_line(tmp_path: Path) -> None:
    path = tmp_path / "bom.jsonl"
    path.write_text(lines(raw())[0], encoding="utf-8-sig")
    assert [i.id for i in load([path])] == ["q001"]


def test_the_split_command_puts_the_locked_part_under_the_guard(tmp_path: Path) -> None:
    source = tmp_path / "all.jsonl"
    source.write_text(lines(raw())[0], encoding="utf-8")
    loose = ["split", str(source), "--dev", str(tmp_path / "dev.jsonl")]
    assert main([*loose, "--locked", str(tmp_path / "test.jsonl")]) == 1  # outside a locked folder
    assert main(["split", str(source), "--dev", str(tmp_path / "locked" / "dev.jsonl"), "--locked", str(tmp_path / "locked" / "t.jsonl")]) == 1
    assert not (tmp_path / "test.jsonl").exists()


def test_the_split_command_grows_the_parts_in_steps(tmp_path: Path) -> None:
    first, second = tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    first.write_text("\n".join(lines(*(raw(id=f"q{n:03d}") for n in range(10)))), encoding="utf-8")
    second.write_text("\n".join(lines(*(raw(id=f"n{n:03d}") for n in range(10)))), encoding="utf-8")
    dev, locked = tmp_path / "dev.jsonl", tmp_path / "locked" / "test.jsonl"
    command = ["--dev", str(dev), "--locked", str(locked)]
    assert main(["split", str(first), *command]) == 0
    before_dev, before_locked = {i.id for i in load([dev])}, {i.id for i in load([locked], allow_locked=True)}
    assert main(["split", str(second), *command]) == 0
    after_dev, after_locked = {i.id for i in load([dev])}, {i.id for i in load([locked], allow_locked=True)}
    assert before_dev <= after_dev and before_locked <= after_locked and len(after_dev | after_locked) == 20
    assert not list(tmp_path.rglob("*.old")) and not list(tmp_path.rglob("*.new"))
    assert main(["split", str(second), *command]) == 1  # the same items twice


def test_expanding_a_batch_skips_variants_split_before(tmp_path: Path) -> None:
    orphan = golden(id="x~typo", variant="typo", variant_of="x", question="Öğrneci belgesi?")
    dev, locked = tmp_path / "dev.jsonl", tmp_path / "locked" / "test.jsonl"
    dev.write_text(dump([orphan]), encoding="utf-8")
    batch = tmp_path / "new.jsonl"
    batch.write_text(lines(raw(id="x"))[0], encoding="utf-8")
    assert main(["split", str(batch), "--dev", str(dev), "--locked", str(locked), "--expand"]) == 0
    ids = [i.id for i in load([dev])] + [i.id for i in load([locked], allow_locked=True)]
    assert ids.count("x~typo") == 1


def test_a_failed_write_leaves_the_parts_as_they_were(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "all.jsonl"
    source.write_text(lines(raw())[0], encoding="utf-8")
    dev, locked = tmp_path / "dev.jsonl", tmp_path / "locked" / "test.jsonl"
    real = Path.write_text

    def failing(self: Path, *args: object, **kwargs: object) -> int:
        if self.name == "test.jsonl.new":
            real(self, "half", encoding="utf-8")  # the file is made before the disk fills
            raise OSError("disk full")
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "write_text", failing)
    assert main(["split", str(source), "--dev", str(dev), "--locked", str(locked)]) == 1
    assert not dev.exists() and not locked.exists()
    assert list(tmp_path.rglob("*.new")) == []
    monkeypatch.undo()
    assert main(["split", str(source), "--dev", str(dev), "--locked", str(locked)]) == 0  # nothing stuck


def test_an_interrupted_split_is_not_split_over(tmp_path: Path) -> None:
    source = tmp_path / "all.jsonl"
    source.write_text(lines(raw())[0], encoding="utf-8")
    dev, locked = tmp_path / "dev.jsonl", tmp_path / "locked" / "test.jsonl"
    (tmp_path / "dev.jsonl.old").write_text("", encoding="utf-8")
    assert main(["split", str(source), "--dev", str(dev), "--locked", str(locked)]) == 1
    assert not dev.exists()
    (tmp_path / "dev.jsonl.old").unlink()
    locked.parent.mkdir()
    (locked.parent / "test.jsonl.new").write_text("", encoding="utf-8")
    assert main(["split", str(source), "--dev", str(dev), "--locked", str(locked)]) == 1


def test_a_clone_under_a_locked_named_folder_reads_its_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import eval.golden as module

    clone = tmp_path / "lockedown-projects" / "justbot"
    monkeypatch.setattr(module, "_REPO", clone.resolve())
    assert check_readable(clone / "eval" / "golden" / "dev.jsonl")
    with pytest.raises(LockedSetError):
        check_readable(clone / "eval" / "golden" / "locked" / "test.jsonl")
    with pytest.raises(LockedSetError):  # outside the repository the whole path counts
        check_readable(tmp_path / "lockedown-projects" / "x.jsonl")


def test_unreadable_input_is_named(tmp_path: Path) -> None:
    with pytest.raises(GoldenError, match="x:1: not readable JSON"):
        parse(['{"id": ' + "1" * 5000 + "}"], "x")
    with pytest.raises(GoldenError, match="x:1: not readable JSON"):
        parse(["[" * 100000 + "]" * 100000], "x")
    latin = tmp_path / "latin.jsonl"
    latin.write_bytes(json.dumps(raw(question="Öğrenci?"), ensure_ascii=False).encode("latin-1", "replace") + b"\xff")
    with pytest.raises(GoldenError, match="cannot read as UTF-8"):
        load([latin])
    with pytest.raises(GoldenError, match="cannot read"):
        load([tmp_path / "missing.jsonl"])


def test_the_split_command_writes_both_parts(tmp_path: Path) -> None:
    source = tmp_path / "all.jsonl"
    source.write_text("\n".join(lines(*(raw(id=f"q{n:03d}") for n in range(10)))), encoding="utf-8")
    dev, locked = tmp_path / "dev.jsonl", tmp_path / "locked" / "test.jsonl"
    assert main(["split", str(source), "--dev", str(dev), "--locked", str(locked), "--expand"]) == 0
    assert len(load([dev])) + len(load([locked], allow_locked=True)) == 40


def test_texts_are_composed_and_encodable() -> None:
    decomposed = golden(question="O\u0308g\u0306renci belgesi nasıl alınır?")
    assert decomposed.question.startswith("Öğrenci")
    assert folded(decomposed) is not None
    with pytest.raises(ValidationError):
        golden(question="x\ud800")
    with pytest.raises(GoldenError):
        parse([json.dumps(raw(question="x\ud800"))], "x")


def test_a_clean_variant_of_a_noisy_item_is_not_noisy() -> None:
    noisy = golden(noisy=True, question="ogrenci belgesi nasil alinir")
    assert expand([noisy], ("followup",))[1].noisy is False
    made = translated(noisy, english)
    assert made is not None and made.noisy is False
    assert report(expand([noisy], ("followup",)))["shares"]["misspelt_or_folded"] == 0.5  # type: ignore[index]


def test_a_translation_keeps_every_date_and_number() -> None:
    dated = golden(question="Kayıt 5 Ocak'ta mı?", key_facts=[{"any_of": ["5 Ocak", "1.500 TL"]}])
    good = translated(dated, lambda i: english(i, question="Is it on January 5?", key_facts=[{"any_of": ["January 5", "1,500 TL"]}]))
    assert good is not None
    with pytest.raises(ValueError, match="date, time or number"):
        translated(dated, lambda i: english(i, question="Is it on January 6?", key_facts=[{"any_of": ["January 5", "1,500 TL"]}]))
    with pytest.raises(ValueError, match="date, time or number"):
        translated(dated, lambda i: english(i, question="Is it on January 5?", key_facts=[{"any_of": ["January 6", "1,500 TL"]}]))
    banned = golden(must_not_contain=["5 Ocak"])
    with pytest.raises(ValueError, match="date, time or number"):
        translated(banned, lambda i: english(i, must_not_contain=["January 6"]))
    assert translated(banned, lambda i: english(i, must_not_contain=["January 5"])) is not None
    with pytest.raises(ValueError, match="date, time or number"):  # a number the base never had
        translated(dated, lambda i: english(i, question="Is it on January 5 at 10:00?", key_facts=[{"any_of": ["January 5", "1,500 TL"]}]))


def test_a_failed_replace_puts_the_earlier_parts_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    first.write_text("\n".join(lines(*(raw(id=f"q{n:03d}") for n in range(10)))), encoding="utf-8")
    second.write_text("\n".join(lines(*(raw(id=f"n{n:03d}") for n in range(10)))), encoding="utf-8")
    dev, locked = tmp_path / "dev.jsonl", tmp_path / "locked" / "test.jsonl"
    command = ["--dev", str(dev), "--locked", str(locked)]
    assert main(["split", str(first), *command]) == 0
    before = dev.read_bytes(), locked.read_bytes()
    real = os.replace

    def failing(src: object, dst: object) -> None:
        if Path(str(dst)) == locked and str(src).endswith(".new"):
            raise PermissionError("held open")
        real(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "replace", failing)
    assert main(["split", str(second), *command]) == 1
    monkeypatch.undo()
    assert (dev.read_bytes(), locked.read_bytes()) == before
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == ["dev.jsonl", "first.jsonl", "second.jsonl", "test.jsonl"]


def test_the_command_runs_from_the_repository_root() -> None:
    root = Path(__file__).resolve().parents[2]
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(
        [sys.executable, "-m", "eval.golden", "validate", "--help"], cwd=root, env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
