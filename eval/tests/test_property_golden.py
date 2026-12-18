"""Property tests of the golden set tools (CON-031): parsing never fails undocumented, variants
are deterministic and idempotent, the split loses nothing and keeps the strata."""

# covers: EVL-002, EVL-003, EVL-005

from __future__ import annotations

from collections import Counter

from hypothesis import example, given
from hypothesis import strategies as st

from eval.golden import GoldenError, GoldenItem, dump, expand, folded, parse, split, split_lines, typo

texts = st.text(min_size=1, max_size=80).filter(lambda t: t.strip() != "")
ids = st.from_regex(r"[a-z0-9][a-z0-9_-]{0,10}", fullmatch=True)


@st.composite
def items(draw: st.DrawFn) -> GoldenItem:
    answerable = draw(st.booleans())
    return GoldenItem(
        id=draw(ids),
        bot=draw(st.sampled_from(["ogrenci-isleri", "kutuphane"])),
        lang=draw(st.sampled_from(["tr", "en"])),
        class_i=draw(st.sampled_from(["i1", "i2", "i3", "i4", "i5"])),
        question=draw(texts),
        answerable=answerable,
        key_facts=({"any_of": (draw(texts),)},) if answerable else (),
        expected_sources=({"doc": "d"},) if answerable else (),
        origin="manual",
    )


def unique(values: list[GoldenItem]) -> list[GoldenItem]:
    seen: set[str] = set()
    return [v for v in values if not (v.id in seen or seen.add(v.id))]


@given(st.lists(st.text(max_size=200), max_size=5))
@example(["{}"])
@example(['{"id": 1}'])
@example(["[1, 2]"])
@example(["null"])
def test_parsing_raises_only_golden_errors(found: list[str]) -> None:
    try:
        parse(found)
    except GoldenError:
        pass


@given(items())
def test_variants_are_deterministic_and_keep_the_labels(item: GoldenItem) -> None:
    for make in (typo, folded):
        first, second = make(item), make(item)
        assert first == second
        if first is not None:
            assert first.key_facts == item.key_facts and first.expected_sources == item.expected_sources
            assert first.answerable == item.answerable and first.lang == item.lang


@given(items())
def test_folding_is_idempotent(item: GoldenItem) -> None:
    once = folded(item)
    if once is not None:
        assert folded(once.model_copy(update={"id": item.id, "variant": None, "variant_of": None})) is None


@given(st.lists(items(), max_size=12).map(unique))
@example([GoldenItem(id="0", bot="kutuphane", lang="tr", class_i="i1", question="0\x850", answerable=False, origin="manual")])
def test_expanding_is_idempotent_and_round_trips(found: list[GoldenItem]) -> None:
    once = expand(found)
    assert expand(once) == once
    assert parse(split_lines(dump(once))) == once


@given(st.lists(items(), max_size=30).map(unique), st.lists(items(), max_size=10).map(unique))
def test_the_split_loses_nothing_keeps_strata_and_never_moves_an_item(
    found: list[GoldenItem], extra: list[GoldenItem]
) -> None:
    every = expand(found)
    dev, locked = split(every)
    assert sorted(i.id for i in dev + locked) == sorted(i.id for i in every)
    assert {i.root for i in dev}.isdisjoint({i.root for i in locked})
    bases = Counter(i.stratum for i in found)
    in_dev = Counter(i.stratum for i in dev if i.variant is None)
    for stratum, count in bases.items():
        assert in_dev[stratum] == round(count * 0.6)
    known = {i.id for i in found}
    grown = expand(found + [e for e in extra if e.id not in known])
    more_dev, more_locked = split(grown, dev_before={i.root for i in dev}, locked_before={i.root for i in locked})
    assert {i.id for i in dev} <= {i.id for i in more_dev}
    assert {i.id for i in locked} <= {i.id for i in more_locked}
