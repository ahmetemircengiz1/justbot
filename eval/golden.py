"""The golden set (Spec 06 section 2.1): item schema and validator (EVL-002), deterministic
variants (EVL-003 d), the stratified dev / locked split and its read guard (EVL-005), and the
distribution report against the EVL-001 targets.

Items live in JSON Lines files under `eval/golden/`. The locked test set (`eval/golden/locked/`)
is read only for the final report and the large comparison experiment: `load` refuses any
path with a `locked` segment unless the caller says `allow_locked=True`, and CI and DOE never
do. The path is resolved first, so a link or ".." does not get round the guard.

Variants are pure functions of an item: the same item always gives the same variant, a
variant's id is its base id with "~<kind>", and expanding a set twice adds nothing. A variant
never changes a number, date or key fact. Translation needs a live model and is only a hook
(`Translator`).

    python -m eval.golden validate eval/golden/*.jsonl
    python -m eval.golden report eval/golden/*.jsonl
    python -m eval.golden split SOURCE.jsonl --dev eval/golden/dev.jsonl --locked eval/golden/locked/test.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import unicodedata
import re
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Literal, Protocol

from app.services.rag.grounding import fact_words, states
from app.services.text.normalize import fold
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

Lang = Literal["tr", "en"]
QuestionClass = Literal["i1", "i2", "i3", "i4", "i5"]
Origin = Literal["generated", "survey", "registrar", "manual"]
VariantKind = Literal["typo", "folded", "followup", "translated"]

MAX_TEXT = 2000
_ID = r"^[a-z0-9][a-z0-9_-]{0,63}(~(typo|folded|followup|translated))*$"
_SLUG = r"^[a-z0-9][a-z0-9-]{0,63}$"

# EVL-001: shares of the set (of all items) and the minimum per routed bot.
TARGETS = {"unanswerable": 0.20, "english": 0.15, "misspelt_or_folded": 0.15, "followup": 0.10}
MIN_ITEMS = 400
MIN_PER_BOT = 30
DEV_SHARE = 0.60


def _nfc(value: object) -> object:
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        return {key: _nfc(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_nfc(item) for item in value)
    return value


_REPO = Path(__file__).resolve().parents[1]


class GoldenError(ValueError):
    """An invalid golden file: the message names the file and line."""


class LockedSetError(PermissionError):
    """A read of the locked test set without leave (EVL-005)."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @model_validator(mode="before")
    @classmethod
    def _composed(cls, data: object) -> object:
        """Every text in NFC: Turkish letters written decomposed ("O" + U+0308) are the same
        letters for folding, translation checks and typos. (A lone surrogate, which could not
        be written back as UTF-8, is refused by pydantic's own string check.)"""
        return _nfc(data)


class KeyFact(_Strict):
    any_of: tuple[str, ...] = Field(min_length=1)

    @field_validator("any_of")
    @classmethod
    def _filled(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not v or len(v) > MAX_TEXT for v in values):
            raise ValueError("each alternative is non-empty text")
        return values


class ExpectedSource(_Strict):
    doc: str = Field(min_length=1, max_length=200)
    article_no: str | None = Field(default=None, max_length=40)


class GoldenItem(_Strict):
    """One question with its labels (EVL-002). `turns` are the earlier user turns of a
    follow-up, oldest first; labels are written in `lang`."""

    id: str = Field(pattern=_ID)
    bot: str = Field(pattern=_SLUG)
    lang: Lang
    class_i: QuestionClass
    turns: tuple[str, ...] = ()
    question: str = Field(min_length=1, max_length=MAX_TEXT)
    answerable: bool
    key_facts: tuple[KeyFact, ...] = ()
    expected_sources: tuple[ExpectedSource, ...] = ()
    must_not_contain: tuple[str, ...] = ()
    origin: Origin
    reviewed_by: str | None = Field(default=None, max_length=100)
    variant_of: str | None = Field(default=None, pattern=_ID)
    noisy: bool = False  # written misspelt or without Turkish letters by hand (a survey's own wording)
    variant: VariantKind | None = None

    @field_validator("turns", "must_not_contain")
    @classmethod
    def _texts(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not v or len(v) > MAX_TEXT for v in values):
            raise ValueError("each entry is non-empty text")
        return values

    @model_validator(mode="after")
    def _consistent(self) -> GoldenItem:
        if self.answerable and not (self.key_facts and self.expected_sources):
            raise ValueError("an answerable item needs key_facts and expected_sources")
        if not self.answerable and (self.key_facts or self.expected_sources):
            raise ValueError("an unanswerable item has no key_facts or expected_sources")
        if (self.variant is None) != (self.variant_of is None):
            raise ValueError("variant and variant_of go together")
        if self.variant is not None and self.id != f"{self.variant_of}~{self.variant}":
            raise ValueError("a variant's id is its base id with ~<variant>")
        if self.variant is None and "~" in self.id:
            raise ValueError("only a variant's id holds ~")
        if self.variant == "followup" and not self.turns:
            raise ValueError("a follow-up has an earlier turn")
        return self

    @property
    def root(self) -> str:
        """The id of the hand-made item this one comes from (itself when not a variant)."""
        return self.id.split("~", 1)[0]

    @property
    def stratum(self) -> tuple[str, str, bool]:
        return (self.class_i, self.lang, self.answerable)


# ------------------------------------------------------------------ reading


def check_readable(path: Path, *, allow_locked: bool = False) -> Path:
    """The resolved path, or LockedSetError when it lies in a locked set and no leave was given."""
    resolved = Path(path).resolve()
    # Any segment that starts with "locked": "locked/", "locked-backup/", "locked.jsonl". Inside
    # the repository only the segments below its root count (a clone under "lockedown/" reads
    # its files); a path outside it is checked whole.
    parts = resolved.relative_to(_REPO).parts if resolved.is_relative_to(_REPO) else resolved.parts
    if not allow_locked and any(part.lower().startswith("locked") for part in parts):
        raise LockedSetError(f"the locked test set is read only for the final report (EVL-005): {path}")
    return resolved


def parse(lines: Iterable[str], name: str = "<input>") -> list[GoldenItem]:
    """Items of JSON Lines text; blank lines are skipped. Any invalid line or a repeated id is a
    GoldenError naming the line."""
    items: list[GoldenItem] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = GoldenItem.model_validate(json.loads(line))
        except (ValueError, RecursionError) as exc:  # bad JSON, a huge number, deep nesting, schema
            raise GoldenError(f"{name}:{number}: {_reason(exc)}") from None
        if item.id in seen:
            raise GoldenError(f"{name}:{number}: id {item.id!r} already on line {seen[item.id]}")
        seen[item.id] = number
        items.append(item)
    return items


def load(paths: Iterable[Path | str], *, allow_locked: bool = False) -> list[GoldenItem]:
    """Every item of these files, ids unique across them. A locked path raises LockedSetError
    before it is opened."""
    resolved = [check_readable(Path(p), allow_locked=allow_locked) for p in paths]
    items: list[GoldenItem] = []
    owner: dict[str, str] = {}
    for path in resolved:
        # "utf-8-sig": a BOM some Windows editors write is no part of the first line.
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise GoldenError(f"{path}: cannot read as UTF-8 ({exc.__class__.__name__})") from None
        for item in parse(split_lines(text), str(path)):
            if item.id in owner:
                raise GoldenError(f"{path}: id {item.id!r} already in {owner[item.id]}")
            owner[item.id] = str(path)
            items.append(item)
    return items


def split_lines(text: str) -> list[str]:
    """JSON Lines records: split at "\n" only. `str.splitlines` would also cut at U+0085 or
    U+2028, which a JSON string may hold unescaped."""
    return text.split("\n")


def dump(items: Iterable[GoldenItem]) -> str:
    """JSON Lines, one item per line, keys in schema order, defaults left out."""
    return "".join(
        json.dumps(item.model_dump(mode="json", exclude_defaults=True), ensure_ascii=False) + "\n" for item in items
    )


def _reason(exc: BaseException) -> str:
    if isinstance(exc, ValidationError):
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "item"
        return f"{where}: {first['msg']}"
    if isinstance(exc, json.JSONDecodeError):
        return f"not JSON ({exc})"
    return f"not readable JSON ({exc.__class__.__name__})"


# ------------------------------------------------------------------ variants

_TURKISH_FOLD = str.maketrans("çÇğĞıİöÖşŞüÜâÂîÎûÛ", "cCgGiIoOsSuUaAiIuU")
# A whole word of letters only: never the letters of a code ("MATH101", "CENG-101") or a part
# of an address ("ubs.ogrenci.edu.tr", "x@y", "a/b"); all-capital words are skipped apart.
# Nor the suffix after an apostrophe ("3'uncu", "Ekim'deki"), nor a word right before a number
# ("Math 101", "Oda 204": a code or a reference).
_LETTERS_ONLY = re.compile(r"(?<![\w\-./@:'\u2019])[^\W\d_]{4,}(?![\w\-/@:]|[.]\w|\s+\d)")
_TURKISH_LETTERS = re.compile("[çğıöşüÇĞİÖŞÜ]")
_WORD = re.compile(r"[^\W\d_]+")
# Date words stay as written: a misspelt month changes the date the question asks about.
_DATE_WORDS = frozenset(fold(w) for w in fact_words()) | frozenset(
    "pazartesi sali carsamba persembe cuma cumartesi pazar monday tuesday wednesday thursday friday "
    "saturday sunday".split()
)
# English ordinals that start with no number name, and the unit words the fact reader ties to a
# number ("3 months", "2 kredi"): a typo in them changes the fact as well.
_FACT_WORDS = _DATE_WORDS | frozenset(
    "first second third fifth eighth ninth twelfth twentieth thirtieth fortieth fiftieth sixtieth seventieth "
    "eightieth ninetieth hundredth thousandth day week month year hour minute time student credit page course "
    "semester term percent dollar lira point seat place gun hafta yil saat dakika kez defa kere kisi ogrenci kredi "
    "akts ders donem yariyil sayfa adet madde puan ay kat tl dord yarim bucuk".split()  # dord: "dorduncu"
)
_AFTER_NUMBER = re.compile(r"(?<![\w-])\d[\d.,:]*['\u2019]?\w*\s+$")  # a number, not a code's digits
_FOLLOWUP = {"tr": "Bunu kısaca tekrar söyler misin?", "en": "Could you say that again briefly?"}


class Translator(Protocol):
    """Live translation for the English variant (EVL-003 d); none runs in tests or CI."""

    def __call__(self, item: GoldenItem) -> GoldenItem: ...


def _digest(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")


def _derived(item: GoldenItem, kind: VariantKind, **changes: object) -> GoldenItem:
    data = item.model_dump()
    # A follow-up or a translation asks a new, clean question: the base's noisy wording is gone.
    noisy = item.noisy and kind in ("typo", "folded")
    data.update(changes, id=f"{item.id}~{kind}", variant=kind, variant_of=item.id, reviewed_by=None, noisy=noisy)
    return GoldenItem.model_validate(data)


def _is_date_word(word: str) -> bool:
    """A month, weekday, number or unit name, with any ending ("Subat'tan", "Ocakta",
    ordinals like "ucuncu", "onuncu"). Short names count too: a word that merely starts like one
    ("onay") is left alone as well, which only narrows the choice, never changes a fact."""
    folded = fold(word)
    return any(folded.startswith(name) for name in _FACT_WORDS)


def _after_number_word(before: str) -> bool:
    words = _WORD.findall(before[-40:])
    return bool(words) and before.rstrip() != before and _is_date_word(words[-1])


def typo(item: GoldenItem) -> GoldenItem | None:
    """Two inner letters of one letters-only word swapped, the word picked by the item's id; a
    number, date or code is never touched. None when no word can take a typo."""
    words = [
        m
        for m in _LETTERS_ONLY.finditer(item.question)
        if m.group()[1] != m.group()[2]
        and not m.group().isupper()
        and not _is_date_word(m.group())
        and not _AFTER_NUMBER.search(item.question[: m.start()])  # "3 aylik", "15 Mart'ta" ...
        and not _after_number_word(item.question[: m.start()])  # "uc aydir"
    ]
    if not words:
        return None
    word = words[_digest(item.id) % len(words)]
    text = word.group()
    swapped = text[0] + text[2] + text[1] + text[3:]
    return _derived(item, "typo", question=item.question[: word.start()] + swapped + item.question[word.end() :])


def folded(item: GoldenItem) -> GoldenItem | None:
    """The question without Turkish letters (Turkish letters to their plain forms), as many users type it;
    None when it has none. The labels keep their letters: the answer check folds them."""
    question = item.question.translate(_TURKISH_FOLD)
    if question == item.question:
        return None
    return _derived(item, "folded", question=question)


def followup(item: GoldenItem) -> GoldenItem | None:
    """A two-turn item: the question first, then a follow-up that only makes sense with it, so
    the answer depends on decontextualization (RAG-020). None for an item that is already one."""
    if item.turns:
        return None
    return _derived(item, "followup", turns=(item.question,), question=_FOLLOWUP[item.lang])


def _named(text: str, word: re.Match[str]) -> bool:
    """A capitalized word that does not open a sentence: a name, not a capital by position. An
    opening word counts when the next word is a capitalized one too, no date word: a name of
    several words ("Davutpasa Kampusu", "Ogrenci Isleri")."""
    if not word.group()[0].isupper():
        return False
    opening = not text[: word.start()].strip() or re.search(r"[.?!:]\s*$", text[: word.start()]) is not None
    if not opening:
        return True
    after = re.match(r"\s+([^\W\d_]+)", text[word.end() :])
    return after is not None and after.group(1)[0].isupper() and not _is_date_word(after.group(1))


def translated(item: GoldenItem, translator: Translator) -> GoldenItem | None:
    """The live English variant; None for an item already in English. Only the texts come from
    the translator (question, earlier turns, key facts, banned phrases); id, bot, class,
    answerability and sources stay the base item's, so the variant keeps its side of the split.
    Labels are written in the item's language: a question left as it was, or a label still
    holding Turkish letters, is an error, never an English item with Turkish labels. A label
    without them ("1.500 TL", "05.01.2027", "MATH101") may stay as it is."""
    if item.lang == "en":
        return None
    result = translator(item)
    if result.question == item.question:
        raise ValueError(f"the translation of {item.id} left the question untranslated")
    counts = ((len(item.turns), len(result.turns)), (len(item.key_facts), len(result.key_facts)),
              (len(item.must_not_contain), len(result.must_not_contain)))
    if any(before != after for before, after in counts):
        raise ValueError(f"the translation of {item.id} lost or added turns or labels")
    texts = [result.question, *result.turns, *result.must_not_contain]
    texts += [alt for fact in result.key_facts for alt in fact.any_of]
    # A proper name keeps its letters (a campus or person's name): a word the base item writes
    # capitalized where position does not explain it (`_named`), in its question, turns or labels.
    # Any other word with Turkish letters was left untranslated: a capital that opens a sentence
    # is no name, even where the English text moves the word mid-sentence ("When does Basvuru
    # end?"), so a one-word name that only ever opens a base sentence is refused too.
    names = {m.group() for text in (item.question, *item.turns) for m in _WORD.finditer(text) if _named(text, m)}
    labels = [*item.must_not_contain, *(alt for fact in item.key_facts for alt in fact.any_of)]
    names |= {m.group() for text in labels for m in _WORD.finditer(text) if _named(text, m)}
    for text in texts:
        if any(_TURKISH_LETTERS.search(w) and w not in names for w in _WORD.findall(text)):
            raise ValueError(f"the translation of {item.id} left Turkish text")
    # Turkish written without its letters ("kayit ne zaman bitiyor"): a text of two plain words or
    # more (lowercase, 3 letters or more, no number or unit) that are mostly the base item's own
    # words. One word alone ("online", "pdf") is often the same in both languages: only its
    # letters are checked.
    base_words = {fold(w) for text in (item.question, *item.turns, *labels) for w in _WORD.findall(text)}
    for text in texts:
        plain = [fold(w) for w in _WORD.findall(text) if w.islower() and len(w) >= 3 and not _is_date_word(w)]
        if len(plain) >= 2 and sum(w in base_words for w in plain) * 2 > len(plain):
            raise ValueError(f"the translation of {item.id} left Turkish text")
    # Every date, time and number stays: the same facts, read in each text's own language. A
    # translated key-fact alternative matches one of its base fact's alternatives.
    def same(before: str, after: str) -> bool:
        return states(after, before, "en", item.lang) and states(before, after, item.lang, "en")

    plain = [(item.question, result.question), *zip(item.turns, result.turns)]
    texts_kept = all(same(b, a) for b, a in [*plain, *zip(item.must_not_contain, result.must_not_contain)])
    facts_kept = all(
        any(same(b, a) for b in base.any_of) for base, done in zip(item.key_facts, result.key_facts) for a in done.any_of
    )
    if not (texts_kept and facts_kept):
        raise ValueError(f"the translation of {item.id} changed a date, time or number")
    return _derived(
        item,
        "translated",
        lang="en",
        question=result.question,
        turns=result.turns,
        key_facts=[fact.model_dump() for fact in result.key_facts],
        must_not_contain=result.must_not_contain,
    )


VARIANTS = {"typo": typo, "folded": folded, "followup": followup}


def expand(
    items: Sequence[GoldenItem], kinds: Sequence[str] = ("typo", "folded", "followup"), *, existing: Iterable[str] = ()
) -> list[GoldenItem]:
    """The items and their deterministic variants of these kinds, each base followed by its
    variants. Variants are not varied again, expanding twice adds nothing, and no variant is
    made whose id is in `existing` (items split before)."""
    have = {item.id for item in items} | set(existing)
    out: list[GoldenItem] = []
    for item in items:
        out.append(item)
        if item.variant is not None:
            continue
        for kind in kinds:
            made = VARIANTS[kind](item)
            if made is not None and made.id not in have:
                have.add(made.id)
                out.append(made)
    return out


# ------------------------------------------------------------------ split


def split(
    items: Sequence[GoldenItem],
    dev_share: float = DEV_SHARE,
    *,
    dev_before: Iterable[str] = (),
    locked_before: Iterable[str] = (),
) -> tuple[list[GoldenItem], list[GoldenItem]]:
    """The stratified dev / locked split (EVL-005), by question class x language x answerable.

    A hand-made item split before keeps its side (`dev_before`, `locked_before`: their root
    ids), so a question used in dev experiments never moves into the locked set. The new ones
    of each stratum, in the order of a hash of their id, fill dev up to the rounded share of
    the whole stratum, the rest go to the locked set: a fresh split is exact per stratum, a
    grown one comes as close as the earlier sides allow. A variant goes where its base goes,
    so no question leaks into both."""
    if not 0.0 < dev_share < 1.0:
        raise ValueError("dev_share is between 0 and 1")
    kept_dev, kept_locked = set(dev_before), set(locked_before)
    if kept_dev & kept_locked:
        raise ValueError("an item cannot have been on both sides")
    bases: dict[str, GoldenItem] = {}
    for item in items:
        if item.root not in bases or item.id == item.root:
            bases[item.root] = item
    strata: dict[tuple[str, str, bool], list[str]] = {}
    for root, base in bases.items():
        strata.setdefault(base.stratum, []).append(root)
    dev_roots: set[str] = set()
    for roots in strata.values():
        dev_roots.update(r for r in roots if r in kept_dev)
        fresh = sorted((r for r in roots if r not in kept_dev and r not in kept_locked), key=lambda r: (_digest(r), r))
        wanted = round(len(roots) * dev_share) - sum(r in kept_dev for r in roots)
        dev_roots.update(fresh[: max(0, wanted)])
    dev = [item for item in items if item.root in dev_roots]
    locked = [item for item in items if item.root not in dev_roots]
    return dev, locked


def dev_shares(dev: Sequence[GoldenItem], locked: Sequence[GoldenItem]) -> dict[str, float]:
    """Each stratum's share of hand-made items in dev, "i1/tr/answerable" style."""
    def key(item: GoldenItem) -> str:
        return f"{item.class_i}/{item.lang}/{'answerable' if item.answerable else 'unanswerable'}"

    in_dev = Counter(key(i) for i in dev if i.variant is None)
    total = in_dev + Counter(key(i) for i in locked if i.variant is None)
    return {name: in_dev[name] / count for name, count in sorted(total.items())}


# ------------------------------------------------------------------ report


def report(items: Sequence[GoldenItem]) -> dict[str, object]:
    """Counts and shares against EVL-001: size, the class balance, the unanswerable, English,
    misspelt-or-folded and follow-up shares, and items per bot."""
    total = len(items)

    def share(count: int) -> float | None:
        return None if total == 0 else count / total

    shares = {
        "unanswerable": share(sum(not i.answerable for i in items)),
        "english": share(sum(i.lang == "en" for i in items)),
        "misspelt_or_folded": share(sum(i.variant in ("typo", "folded") or i.noisy for i in items)),
        "followup": share(sum(bool(i.turns) for i in items)),
    }
    per_bot = Counter(i.bot for i in items)
    short: list[str] = []
    if total < MIN_ITEMS:
        short.append(f"items {total} < {MIN_ITEMS}")
    for name, target in TARGETS.items():
        value = shares[name]
        if value is None or value < target:
            short.append(f"{name} {0.0 if value is None else value:.3f} < {target:.2f}")
    if len(per_bot) > 1:  # routing items only count where there is more than one bot
        short.extend(f"bot {bot} {n} < {MIN_PER_BOT}" for bot, n in sorted(per_bot.items()) if n < MIN_PER_BOT)
    return {
        "items": total,
        "classes": dict(sorted(Counter(i.class_i for i in items).items())),
        "shares": shares,
        "targets": dict(TARGETS),
        "per_bot": dict(sorted(per_bot.items())),
        "short_of_targets": short,
    }


# ------------------------------------------------------------------ command line


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.golden", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "report"):
        cmd = sub.add_parser(name)
        cmd.add_argument("paths", nargs="+", type=Path)
        cmd.add_argument("--allow-locked", action="store_true", help="final report only (EVL-005)")
    cut = sub.add_parser("split")
    cut.add_argument("paths", nargs="+", type=Path)
    cut.add_argument("--dev", type=Path, required=True)
    cut.add_argument("--locked", type=Path, required=True)
    cut.add_argument("--expand", action="store_true", help="add the deterministic variants first")
    args = parser.parse_args(argv)
    try:
        items = load(args.paths, allow_locked=getattr(args, "allow_locked", False))
    except (GoldenError, LockedSetError) as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.command == "validate":
        print(f"{len(items)} items valid")
        return 0
    if args.command == "report":
        print(json.dumps(report(items), ensure_ascii=False, indent=2))
        return 0
    # The locked part must land where `load` refuses it, the dev part where it does not.
    try:
        check_readable(args.locked)
    except LockedSetError:
        pass
    else:
        print(f"--locked must lie in a 'locked' folder (EVL-005): {args.locked}", file=sys.stderr)
        return 1
    try:
        check_readable(args.dev)
    except LockedSetError:
        print(f"--dev must not lie in a 'locked' folder: {args.dev}", file=sys.stderr)
        return 1
    # A part left aside by an interrupted run is the only copy of an earlier split: a person
    # looks at it before anything is split again.
    stale = [p for part in (args.dev, args.locked) for p in (part.with_name(part.name + ".old"), part.with_name(part.name + ".new")) if p.exists()]
    if stale:
        print(f"an earlier split was interrupted; restore or remove first: {', '.join(map(str, stale))}", file=sys.stderr)
        return 1
    # A set grows in steps: the earlier parts are read back (the locked one only here) and
    # their items keep their sides.
    try:
        dev_before = load([args.dev]) if args.dev.exists() else []
        locked_before = load([args.locked], allow_locked=True) if args.locked.exists() else []
    except (GoldenError, LockedSetError) as exc:
        print(exc, file=sys.stderr)
        return 1
    known = {i.id for i in dev_before + locked_before}
    repeated = sorted(known & {i.id for i in items})
    if repeated:
        print(f"already split: {', '.join(repeated[:5])}", file=sys.stderr)
        return 1
    if args.expand:
        items = expand(items, existing=known)
    dev, locked = split(
        [*dev_before, *locked_before, *items],
        dev_before={i.root for i in dev_before},
        locked_before={i.root for i in locked_before},
    )
    # Both parts are written aside first and put in place only when both are written: a failed
    # write leaves the earlier parts as they were, never half a split.
    staged: list[tuple[Path, Path]] = []
    try:
        for path, part in ((args.dev, dev), (args.locked, locked)):
            path.parent.mkdir(parents=True, exist_ok=True)
            aside = path.with_name(path.name + ".new")
            staged.append((aside, path))  # before the write: a half-written file is removed too
            aside.write_text(dump(part), encoding="utf-8")
    except (OSError, ValueError) as exc:  # ValueError: text that cannot be encoded
        for aside, _ in staged:
            aside.unlink(missing_ok=True)
        print(f"split not written: {exc}", file=sys.stderr)
        return 1
    # Put in place one by one, each earlier part kept aside until both are in: when a later
    # replace fails, the ones done go back, so the parts stay the earlier split.
    kept: list[tuple[Path, Path | None]] = []
    try:
        for aside, path in staged:
            backup = path.with_name(path.name + ".old") if path.exists() else None
            if backup is not None:
                os.replace(path, backup)
            kept.append((path, backup))
            os.replace(aside, path)
    except OSError as exc:
        for path, backup in reversed(kept):
            if backup is not None:
                os.replace(backup, path)
            else:
                path.unlink(missing_ok=True)
        for aside, _ in staged:
            aside.unlink(missing_ok=True)
        print(f"split not written: {exc}", file=sys.stderr)
        return 1
    for _, backup in kept:
        if backup is not None:
            backup.unlink()
    print(f"dev {len(dev)}, locked {len(locked)}")
    print(json.dumps(dev_shares(dev, locked), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
