"""Chunking parsed documents (Spec 02 section 4: ING-030..036, ING-038).

The unit of retrieval is a piece of text that means something on its own; in
a regulation that unit is the article.

Input is the checked parse result (`parsed.ParsedDocument.blocks`); every block
text is normalized first (ING-024, `normalize_text`). Two strategies (ING-038,
a DOE factor):

structured (the default)
- A document with at least two article starts (`MADDE 12 -`, `Madde 12:`,
  `MADDE 12.`, `Article 12`, `GECICI MADDE 1`, `EK MADDE-1`) is a regulation.
  Every article is one chunk with its `article_no` (ING-030); short articles
  are never merged (ING-032). The line just before an article that reads like
  its title ("Amac", "Dayanak") belongs to the article; a section marker
  ("BIRINCI BOLUM") with its name before that becomes the heading path. An
  article over 700 tokens is split at paragraph marks `(1)`, then item marks
  `a)`, then sentences, then words; every piece repeats the article number and
  title in its context header (`MADDE 12 (devam) - Baslik`, ING-031). Text
  before the first article and after an annex heading (`EK-1`) is chunked as
  ordinary text.
- Ordinary text follows the heading hierarchy; inside a section paragraphs are
  packed towards 350 tokens and never past 500, split at paragraph, then
  sentence, then word boundaries; each piece after the first starts with the
  last sentence of the one before (ING-033).
- A table is never packed with other text. A table over the limit is split into
  row groups, each repeating the header row (ING-034).
- A question-and-answer document (FAQ) keeps every question with its answer in
  one chunk (ING-035).

fixed
- The whole text in consecutive windows of at most 512 tokens, cut at word
  boundaries; no structure, no overlap. A window records the articles its text
  comes from (`articles`), the regulation's article starts as the structured
  strategy finds them: a DOE run's recall (Spec 06 section 8) names its sources
  by article.

Every chunk carries a context header `Document > Section > MADDE n - Title`
(ING-036) kept apart from its text: the embedding and the full-text index get
both, a citation shows them apart.

Text is never lost: the chunk texts in order, each without its first
`overlap_chars` characters (the repeated sentence or table header), contain
every block's text in reading order; only whitespace may differ.

Tokens are estimated, not counted by the model's tokenizer (not available
offline): a word costs one token per started 4 characters, a punctuation mark
one. This over-counts Turkish against the Gemini tokenizer, so chunks stay
under the real limits; see docs/kararlar/2026-12-12-chunking.md.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.services.text.normalize import fold, normalize_text, upper_tr

STRATEGIES = ("structured", "fixed")
TARGET_TOKENS = 350
MAX_TOKENS = 500
MAX_ARTICLE_TOKENS = 700
FIXED_TOKENS = 512
MAX_OVERLAP_TOKENS = 100  # a longer last sentence is not repeated
MAX_TITLE_CHARS = 120
MAX_TITLE_WORDS = 10
MAX_HEADER_PART_CHARS = 120
MAX_QUESTION_CHARS = 300
MIN_FAQ_QUESTIONS = 3
HEADER_SEPARATOR = " › "

_TOKENS = re.compile(r"(\w+)|([^\w\s])")
_LETTERS_UPPER = "A-ZÇĞİÖŞÜ"
_ARTICLE = re.compile(
    r"^(?P<prefix>(?:GEÇİCİ|Geçici|geçici|EK|Ek|ek)[ \t]*)?"
    r"(?P<word>MADDE|Madde|madde|ARTICLE|Article|article)[ \t]*[-–—]?[ \t]*"
    r"(?P<no>\d{1,4}(?:/[A-Za-zÇĞİÖŞÜçğıöşü])?)"
    r"(?=[ \t]*(?:[-–—.:)]|\(|$|\n)|[ \t]+[" + _LETTERS_UPPER + r"])"
)
_INLINE_TITLE = re.compile(r"^[ \t]*[-–—.:)]?[ \t]*(?P<title>[^\W_][^()\n]{0,%d})$" % (MAX_TITLE_CHARS - 1))
# "BIRINCI BOLUM", "ON IKINCI KISIM", "BOLUM II": uppercase in the source, an ordinal or a number.
_ORDINAL = "(?:[" + _LETTERS_UPPER + "]+[ \t]+)?[" + _LETTERS_UPPER + "]*NC[\u0130I\u00dcU]"
_SECTION_MARKER = re.compile(
    rf"^(?:{_ORDINAL}[ \t]+(?P<after>B\u00d6L\u00dcM|KISIM)|(?P<before>B\u00d6L\u00dcM|KISIM)[ \t]+(?:[IVXLC]+|\d{{1,3}}))$"
)
# "EK-1", "EK- 1 Sinav Tutanagi", "Ek 2: Form"; not "Ek-1'deki form doldurulur." nor "EK MADDE 1".
_ANNEX = re.compile(r"^(?:EK|Ek)[ \t]*[-.:]?[ \t]*\d{1,3}(?:[.:)\-\u2013\u2014]?(?:[ \t]+[^\W\d_][^\n]*)?)$")
_LEADERS = re.compile(r"\.{4,}|\u2026{2,}")
_ITEM_MARK = re.compile(r"^[a-zçğıöşü]{1,2}\)")
# Split points; each consumes the whitespace it splits at, so joining with a space restores the text.
_AT_PARAGRAPH_MARK = re.compile(r"\s+(?=\(\d{1,3}\)\s)")
_AT_ITEM_MARK = re.compile(r"\s+(?=[a-zçğıöşü]{1,2}\)\s)")
_AT_SENTENCE = re.compile(r"(?<=[.!?…])\s+(?=[\"'(“‘" + _LETTERS_UPPER + r"0-9])")
_AT_LINE = re.compile(r"\n+")
_SPACES = re.compile(r"\s+")


def count_tokens(text: str) -> int:
    """Estimated tokens; additive over texts joined by whitespace."""
    return sum((len(word) + 3) // 4 if word else 1 for word, _ in _TOKENS.findall(text))


def _word_tokens(word: str) -> int:
    """count_tokens of a whitespace-free string, without the regex for plain words."""
    return (len(word) + 3) // 4 if word.isalnum() else count_tokens(word)


def _words(text: str, limit: int) -> list[str]:
    """The words of `text`, each cut to at most `limit` tokens (a word has at most one token
    per character, so a short one needs no look)."""
    return [piece for word in text.split() for piece in ((word,) if len(word) <= limit else _hard_split(word, limit))]


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    kind: str  # article, text, table, faq, window
    text: str
    text_folded: str
    context_header: str
    heading_path: tuple[str, ...]
    article_no: str | None
    page_from: int | None
    page_to: int | None
    token_count: int
    overlap_chars: int  # leading characters repeated from the chunk before (sentence or table header)
    content_sha: str  # sha256 of the context header and the text (ING-053)
    articles: tuple[str, ...] = ()  # a fixed window's articles, in reading order

    @property
    def searchable_text(self) -> str:
        """What the embedding and the full-text index read (ING-036)."""
        return f"{self.context_header}\n{self.text}" if self.context_header else self.text


@dataclass
class _Block:
    kind: str
    text: str
    page: int | None
    level: int | None


@dataclass
class _Draft:
    kind: str
    text: str
    heading_path: tuple[str, ...]
    label: str | None = None
    article_no: str | None = None
    pages: list[int] = field(default_factory=list)
    overlap_chars: int = 0
    articles: tuple[str, ...] = ()


def chunk_document(blocks: Iterable[dict[str, Any]], *, title: str, strategy: str = "structured") -> list[Chunk]:
    """Chunks of a checked parse result, in reading order; `title` is the document's name."""
    if strategy not in STRATEGIES:
        raise ValueError("strategy")
    items = [
        _Block(item["type"], text, item["page"], item["level"])
        for item in blocks
        if (text := normalize_text(item["text"]).strip())
    ]
    document_title = _header_part(normalize_text(title))
    if strategy == "fixed":
        drafts = list(_fixed(items))
    elif len(starts := _article_starts(items)) >= 2:
        drafts = list(_regulation(items, starts))
    else:
        drafts = list(_ordinary(items, ()))
    return [_finish(index, draft, document_title) for index, draft in enumerate(drafts)]


# -- pieces -------------------------------------------------------------------------------


def _hard_split(word: str, limit: int) -> list[str]:
    """A whitespace-free string cut into pieces of at most `limit` tokens."""
    pieces: list[str] = []
    current: list[str] = []
    tokens = 0
    for match in _TOKENS.finditer(word):
        part = match.group(0)
        while match.group(1) and (len(part) + 3) // 4 > limit:
            if current:
                pieces.append("".join(current))
                current, tokens = [], 0
            pieces.append(part[: 4 * limit])
            part = part[4 * limit :]
        cost = (len(part) + 3) // 4 if match.group(1) else 1
        if current and tokens + cost > limit:
            pieces.append("".join(current))
            current, tokens = [], 0
        if part:
            current.append(part)
            tokens += cost
    if current:
        pieces.append("".join(current))
    return pieces


def split_text(text: str, limit: int, splitters: Sequence[re.Pattern[str]] = ()) -> list[str]:
    """`text` in pieces of at most `limit` tokens, cut at the first splitter that helps, then
    sentences, then words; neighbouring parts are merged back up to the limit."""
    if count_tokens(text) <= limit:
        return [text]
    for position, splitter in enumerate([*splitters, _AT_LINE, _AT_SENTENCE]):
        parts = [part for part in splitter.split(text) if part.strip()]
        if len(parts) > 1:
            rest = [*splitters, _AT_LINE, _AT_SENTENCE][position + 1 :]
            return _merge([piece for part in parts for piece in split_text(part, limit, rest)], limit)
    return _merge(_words(text, limit), limit, _word_tokens)


def _merge(parts: list[str], limit: int, cost_of: Any = count_tokens) -> list[str]:
    merged: list[str] = []
    current: list[str] = []
    tokens = 0
    for part in parts:
        cost = cost_of(part)
        if current and tokens + cost > limit:
            merged.append(" ".join(current))
            current, tokens = [], 0
        current.append(part)
        tokens += cost
    if current:
        merged.append(" ".join(current))
    return merged


def _table_pieces(text: str, limit: int) -> list[tuple[str, int]]:
    """(piece, repeated header chars) of a Markdown table: whole if it fits, else row groups that
    each repeat the header row; a row too long even alone is cut at words."""
    if count_tokens(text) <= limit:
        return [(text, 0)]
    lines = text.split("\n")
    has_header = len(lines) > 2 and lines[1].startswith("|") and "---" in lines[1]
    header = "\n".join(lines[:2]) if has_header else ""
    rows = lines[2:] if has_header else lines
    header_tokens = count_tokens(header)
    if header and header_tokens > limit // 2:
        header, header_tokens, rows = "", 0, lines  # a header this big is not worth repeating
    pieces: list[tuple[str, int]] = []
    group: list[str] = []
    tokens = header_tokens
    first = True

    def flush() -> None:
        nonlocal group, tokens, first
        if group:
            if header and first:
                pieces.append(("\n".join([header, *group]), 0))
            elif header:
                pieces.append(("\n".join([header, *group]), len(header) + 1))
            else:
                pieces.append(("\n".join(group), 0))
            first = False
        group, tokens = [], header_tokens

    for row in rows:
        cost = count_tokens(row)
        if header_tokens + cost > limit:
            flush()
            if header and first:
                pieces.append((header, 0))  # the header keeps its place before the rows
                first = False
            pieces.extend((piece, 0) for piece in split_text(row, limit))
            continue
        if group and tokens + cost > limit:
            flush()
        group.append(row)
        tokens += cost
    flush()
    return pieces


# -- strategies ---------------------------------------------------------------------------


def _item_articles(items: list[_Block]) -> list[str | None]:
    """The article each block belongs to, as the structured strategy would chunk it: none
    before the first article, after an annex heading, or in a text with fewer than two."""
    starts = _article_starts(items)
    if len(starts) < 2:
        return [None] * len(items)
    opening = set(starts)
    found: list[str | None] = []
    current: str | None = None
    for index, item in enumerate(items):
        if index in opening:
            current = _article_label(item)[0]
        elif current is not None and _is_annex(item):
            current = None
        found.append(current)
    return found


def _fixed(items: list[_Block]) -> Iterator[_Draft]:
    units: list[tuple[str, int | None, str | None]] = []
    for item, article in zip(items, _item_articles(items), strict=True):
        units.extend((piece, item.page, article) for piece in _words(item.text, FIXED_TOKENS))
    current: list[str] = []
    pages: list[int] = []
    articles: dict[str, None] = {}  # ordered, once each
    tokens = 0
    for word, page, article in units:
        cost = _word_tokens(word)
        if current and tokens + cost > FIXED_TOKENS:
            yield _Draft("window", " ".join(current), (), pages=pages, articles=tuple(articles))
            current, pages, articles, tokens = [], [], {}, 0
        current.append(word)
        tokens += cost
        if page is not None:
            pages.append(page)
        if article is not None:
            articles[article] = None
    if current:
        yield _Draft("window", " ".join(current), (), pages=pages, articles=tuple(articles))


def _is_article_start(item: _Block) -> bool:
    return item.kind != "table" and _ARTICLE.match(item.text) is not None


def _title_like(item: _Block) -> bool:
    text = item.text
    if item.kind == "table" or "\n" in text or len(text) > MAX_TITLE_CHARS or _is_article_start(item):
        return False
    if text.startswith("(") or _ITEM_MARK.match(text):
        return False  # a paragraph mark, an item, or a note like "(20.03.2019 Senato)"
    return item.kind == "heading" or not text.endswith((".", ",", ";", ":"))


def _title_candidate(item: _Block) -> bool:
    """Short enough and plain enough to be an article's title: a heading, or a few words without
    digits (a body line like "Senato Karari 2020/5" stays with its article)."""
    if not _title_like(item) or _section_level(item) is not None:
        return False
    return item.kind == "heading" or (len(item.text.split()) <= MAX_TITLE_WORDS and not any(char.isdigit() for char in item.text))


def _section_level(item: _Block) -> int | None:
    """0 for a KISIM marker, 1 for a BOLUM marker, None otherwise."""
    if item.kind == "table" or len(item.text) > MAX_TITLE_CHARS:
        return None
    match = _SECTION_MARKER.match(item.text.strip())
    if match is None:
        return None
    return 0 if (match.group("after") or match.group("before")) == "KISIM" else 1


def _is_annex(item: _Block) -> bool:
    return item.kind != "table" and not item.text.endswith(".") and _ANNEX.match(item.text) is not None


def _article_starts(items: list[_Block]) -> list[int]:
    """Indexes of the real article starts: a table of contents (dot leaders, or two or more lines
    like "MADDE 2 - Kapsam" with nothing between them) lists articles without being them. Short
    real articles in a row ("MADDE 9 - (1) Yururluge girer.") have a body, not a title."""
    candidates = [index for index, item in enumerate(items) if _is_article_start(item)]
    listed: set[int] = {index for index in candidates if _LEADERS.search(items[index].text)}
    run: list[int] = []
    for index in [*candidates, -2]:
        short = index >= 0 and _article_label(items[index])[2] is not None
        if short and run and index == run[-1] + 1:
            run.append(index)
            continue
        if len(run) >= 2:
            listed.update(run)
        run = [index] if short else []
    return [index for index in candidates if index not in listed]


def _article_label(item: _Block) -> tuple[str, str, str | None]:
    """(article_no, label like "MADDE 12", inline title or None) of an article start."""
    match = _ARTICLE.match(item.text)
    assert match is not None
    prefix = upper_tr(match.group("prefix").strip()) if match.group("prefix") else ""
    number = match.group("no").upper()
    word = "Article" if match.group("word").lower() == "article" else "MADDE"
    article_no = f"{prefix} {number}" if prefix else number
    label = f"{prefix} {word} {number}" if prefix else f"{word} {number}"
    inline = _INLINE_TITLE.match(item.text[match.end() :])
    title = inline.group("title").strip() if inline and len(item.text) <= MAX_TITLE_CHARS else None
    if title and (title.endswith((".", ",", ";", ":", "!", "?")) or len(title.split()) > MAX_TITLE_WORDS):
        title = None  # "MADDE 1 - Bir." is a short article, not a title
    return article_no, label, title or None


def _regulation(items: list[_Block], starts: list[int]) -> Iterator[_Draft]:
    part: str | None = None  # KISIM
    chapter: str | None = None  # BOLUM
    # Where each article begins once its title and section lines are pulled in.
    begins: list[int] = []
    titles: list[str | None] = []
    paths: list[tuple[str, ...]] = []
    previous_end = 0
    for start in starts:
        index, title = start - 1, None
        has_inline_title = _article_label(items[start])[2] is not None
        if (
            not has_inline_title
            and index >= previous_end
            and _title_candidate(items[index])
            and not (index - 1 >= previous_end and _section_level(items[index - 1]) is not None)
        ):
            title = items[index].text
            index -= 1
        sections: list[tuple[int, str]] = []  # read backwards
        while index >= previous_end:
            level = _section_level(items[index])
            if level is not None:
                sections.append((level, items[index].text))
                index -= 1
                continue
            before = _section_level(items[index - 1]) if index - 1 >= previous_end else None
            if before is not None and _title_like(items[index]):
                sections.append((before, f"{items[index - 1].text} \u2013 {items[index].text}"))
                index -= 2
                continue
            break
        for level, name in reversed(sections):
            if level == 0:
                part, chapter = name, None
            else:
                chapter = name
        begins.append(index + 1)
        titles.append(title)
        paths.append(tuple(name for name in (part, chapter) if name))
        previous_end = start + 1
    yield from _ordinary(items[: begins[0]], ())
    for position, start in enumerate(starts):
        begin = begins[position]
        end = begins[position + 1] if position + 1 < len(starts) else len(items)
        annex = next((index for index in range(start + 1, end) if _is_annex(items[index])), None)
        body = items[begin : annex if annex is not None else end]
        article_no, label, inline_title = _article_label(items[start])
        title = titles[position] or inline_title
        yield from _article(body, article_no, label, title, paths[position])
        if annex is not None:
            yield from _ordinary(items[annex:end], paths[position])


def _article(body: list[_Block], article_no: str, label: str, title: str | None, path: tuple[str, ...]) -> Iterator[_Draft]:
    full = f"{label} – {title}" if title else label
    text = "\n\n".join(item.text for item in body)
    pages = [item.page for item in body if item.page is not None]
    if count_tokens(text) <= MAX_ARTICLE_TOKENS:
        yield _Draft("article", text, path, label=full, article_no=article_no, pages=pages)
        return
    continued = f"{label} (devam) – {title}" if title else f"{label} (devam)"
    units: list[tuple[str, int | None, int]] = []  # (text, page, repeated chars)
    for item in body:
        if item.kind == "table":
            units.extend((piece, item.page, repeated) for piece, repeated in _table_pieces(item.text, MAX_ARTICLE_TOKENS))
        else:
            units.extend(
                (piece, item.page, 0) for piece in split_text(item.text, MAX_ARTICLE_TOKENS, (_AT_PARAGRAPH_MARK, _AT_ITEM_MARK))
            )
    first = True
    for draft in _pack(units, MAX_ARTICLE_TOKENS, "article", path):
        draft.label = full if first else continued
        draft.article_no = article_no
        first = False
        yield draft


def _pack(
    units: list[tuple[str, int | None, int]], limit: int, kind: str, path: tuple[str, ...]
) -> Iterator[_Draft]:
    """Greedy packing of units (each within the limit) into drafts; a unit that repeats a table
    header always starts a draft of its own."""
    current: list[str] = []
    pages: list[int] = []
    overlap = 0
    tokens = 0
    for text, page, repeated in units:
        cost = count_tokens(text)
        if current and (repeated or tokens + cost > limit):
            yield _Draft(kind, "\n\n".join(current), path, pages=pages, overlap_chars=overlap)
            current, pages, overlap, tokens = [], [], 0, 0
        if not current:
            overlap = repeated
        current.append(text)
        tokens += cost
        if page is not None:
            pages.append(page)
    if current:
        yield _Draft(kind, "\n\n".join(current), path, pages=pages, overlap_chars=overlap)


def _is_question(item: _Block) -> bool:
    return item.kind != "table" and len(item.text) <= MAX_QUESTION_CHARS and item.text.rstrip().endswith("?")


def _ordinary(items: list[_Block], base: tuple[str, ...]) -> Iterator[_Draft]:
    """Heading sections, each packed with overlap; tables apart; FAQ pairs whole."""
    questions = [index for index, item in enumerate(items) if _is_question(item)]
    answered = sum(1 for index in questions if index + 1 < len(items) and not _is_question(items[index + 1]))
    body = sum(1 for item in items if item.kind not in ("heading", "table"))
    faq = len(questions) >= MIN_FAQ_QUESTIONS and answered * 2 >= len(questions) and len(questions) * 5 >= body
    stack: list[tuple[int, str]] = []
    section: list[_Block] = []
    has_body = False
    path = base

    def flush() -> Iterator[_Draft]:
        nonlocal has_body
        if section:
            yield from _section(section, path, faq)
        section.clear()
        has_body = False

    for item in items:
        if item.kind == "heading" and not (faq and _is_question(item)):
            # Headings with nothing under them yet go with the next section's text.
            if has_body:
                yield from flush()
            level = item.level or 1
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, _header_part(item.text)))
            path = base + tuple(name for _, name in stack)
        else:
            has_body = True
        section.append(item)
    yield from flush()


def _section(items: list[_Block], path: tuple[str, ...], faq: bool) -> Iterator[_Draft]:
    run: list[_Block] = []

    def text_run() -> Iterator[_Draft]:
        if run:
            # A question and its answer stay together up to the hard limit.
            pair = faq and any(_is_question(block) for block in run)
            yield from _overlapping(run, path, MAX_TOKENS if pair else TARGET_TOKENS, "faq" if pair else "text")
        run.clear()

    for item in items:
        if item.kind == "table":
            # Headings right above a table are its caption, read with its first piece.
            # In a FAQ, a question answered by the table leads it the same way.
            leads = run and all(block.kind == "heading" or (faq and _is_question(block)) for block in run)
            caption = "\n\n".join(block.text for block in run) if leads and sum(map(_is_question, run)) <= 1 else ""
            if caption and count_tokens(caption) > MAX_TOKENS // 4:
                caption = ""
            if caption:
                run.clear()
            yield from text_run()
            room = MAX_TOKENS - count_tokens(caption)
            for index, (piece, repeated) in enumerate(_table_pieces(item.text, room)):
                text = f"{caption}\n\n{piece}" if caption and index == 0 else piece
                yield _Draft("table", text, path, pages=[item.page] if item.page else [], overlap_chars=repeated)
        elif faq and _is_question(item):
            if not all(block.kind == "heading" for block in run):
                yield from text_run()  # a question starts a pair of its own; headings above join it
            run.append(item)
        else:
            run.append(item)
    yield from text_run()


def _overlapping(items: list[_Block], path: tuple[str, ...], target: int, kind: str) -> Iterator[_Draft]:
    """Paragraphs packed towards `target` tokens, never past MAX_TOKENS, each piece after the
    first starting with the last sentence of the one before."""
    room = MAX_TOKENS - MAX_OVERLAP_TOKENS
    units = [(piece, item.page) for item in items for piece in split_text(item.text, room)]
    current: list[str] = []
    pages: list[int] = []
    tokens = 0
    overlap = 0
    for text, page in units:
        cost = count_tokens(text)
        if current and (tokens + cost > MAX_TOKENS or tokens >= target):
            body = "\n\n".join(current)
            yield _Draft(kind, body, path, pages=pages, overlap_chars=overlap)
            last = _last_sentence(body)
            if last is not None:
                current, tokens, overlap = [last], count_tokens(last), len(last) + 2
            else:
                current, tokens, overlap = [], 0, 0
            pages = []
        current.append(text)
        tokens += cost
        if page is not None:
            pages.append(page)
    if current:
        yield _Draft(kind, "\n\n".join(current), path, pages=pages, overlap_chars=overlap)


def _last_sentence(text: str) -> str | None:
    last = _AT_SENTENCE.split(text.rsplit("\n\n", 1)[-1])[-1].strip()
    if not last or count_tokens(last) > MAX_OVERLAP_TOKENS or last == text.strip():
        return None
    return last


# -- finishing ----------------------------------------------------------------------------


def _header_part(text: str) -> str:
    text = _SPACES.sub(" ", text).strip()
    return text if len(text) <= MAX_HEADER_PART_CHARS else text[: MAX_HEADER_PART_CHARS - 1].rstrip() + "…"


def _finish(ordinal: int, draft: _Draft, document_title: str) -> Chunk:
    parts: list[str] = []
    for part in [document_title, *draft.heading_path, _header_part(draft.label) if draft.label else ""]:
        if part and (not parts or fold(parts[-1]) != fold(part)):
            parts.append(part)  # "Sinav Yonergesi > Sinav Yonergesi" says it once
    header = HEADER_SEPARATOR.join(parts)
    digest = hashlib.sha256(f"{header}\n{draft.text}".encode()).hexdigest()
    return Chunk(
        ordinal=ordinal,
        kind=draft.kind,
        text=draft.text,
        # Folded header and text: the folded arm searches what `tsv` covers (decision record
        # 2026-12-13-hibrit-arama).
        text_folded=fold(f"{header}\n{draft.text}"),
        context_header=header,
        heading_path=draft.heading_path,
        article_no=draft.article_no,
        page_from=min(draft.pages) if draft.pages else None,
        page_to=max(draft.pages) if draft.pages else None,
        token_count=count_tokens(draft.text),
        overlap_chars=draft.overlap_chars,
        content_sha=digest,
        articles=draft.articles,
    )
