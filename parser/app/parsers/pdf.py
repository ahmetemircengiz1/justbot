"""PDF parser (ING-020, SEC-071).

- Text comes from the PDF text layer through PDFium (pypdfium2). Tables are
  found with pdfplumber and written as Markdown tables; their text is taken out
  of the running text so it is not indexed twice.
- Lines repeated on at least 60% of the pages (running headers, footers, page
  numbers; digits are ignored in the comparison) are removed.
- Words hyphenated at a line end are joined again.
- Every block carries its 1-based page number.
- A password-protected PDF is refused (`encrypted_pdf`); one that opens without
  a password (owner restrictions only) is read. Nothing active runs: forms and
  JavaScript are never initialised, attachments and annotations are not read.
- More than MAX_PAGES pages: `too_many_pages`. Bytes PDFium cannot open:
  `corrupt_document`.

Pages with (almost) no text layer (fewer than 50 letters and digits) are
rendered in greyscale and read with Tesseract `tur+eng` (ING-021); their blocks
carry `attrs.ocr = true` and the page confidence. The result's `meta` is the
quality report (ING-025, app.quality).
"""

from __future__ import annotations

import io
import itertools
import math
import os
import re
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any

import pdfplumber
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw

from app import ocr, quality
from app.blocks import MAX_BLOCKS, MAX_TEXT_CHARS, MAX_TOTAL_CHARS, block
from app.errors import ParseError

MAX_PAGES = 300
WEAK_PAGE_CHARS = 50  # fewer letters and digits than this: the page needs OCR (ING-021)
REPEAT_SHARE = 0.6
MIN_PAGES_FOR_REPEATS = 3
TABLE_MIN_PATHS = 4  # pages with fewer drawn paths cannot hold a ruled table; pdfplumber is skipped
SHORT_LINE_SHARE = 0.75
HEADING_MAX_CHARS = 120
TYPICAL_LINE_QUANTILE = 0.8
OCR_DPI = 300
OCR_MAX_PIXELS = 25_000_000  # an A4 page at 300 dpi is 8.7 million; huge page boxes are scaled down
OCR_LOW_CONFIDENCE = 60.0
# OCR replaces a weak text layer only when it reads clearly more: a short but real text layer
# (a cover page, a signature line) is exact, OCR of the same page is not.
OCR_MIN_GAIN = WEAK_PAGE_CHARS // 2

WARNING_NO_TEXT = quality.NO_TEXT
OCR_BUDGET_ENV = "PARSER_OCR_BUDGET_SECONDS"  # set by the runner; unset means no budget
WARNING_TABLES_FAILED = quality.TABLES_FAILED

# PDFium marks a word hyphenated at a line end with U+FFFE in place of "-" and the line break.
HYPHEN_MARK = chr(0xFFFE)
_LINE_BREAK = re.compile("\r\n|\r|\n")
_SPACES = re.compile(r"\s+")
_DIGITS = re.compile(r"\d+")
# A page counter inside a running header or footer ("Sayfa: 4/31", "Page 2 of 9", "s. 12")
# and a line that is nothing but a page number ("4", "- 4 -", "4 / 31").
_PAGE_COUNTER = re.compile(r"\b(sayfa|page|sf\.|s\.)\s*:?\s*\d+(\s*(/|of|-)\s*\d+)?", re.IGNORECASE)
_BARE_PAGE_NUMBER = re.compile(r"^[\s()\[\]\-\u2013\u2014]*\d{1,4}(\s*(/|of)\s*\d{1,4})?[\s()\[\]\-\u2013\u2014]*$")
_BULLET = re.compile("^[" + re.escape("".join(map(chr, (0x2022, 0x25AA, 0x25CF, 0x25E6, 0x2023, 0x2043, 0x00B7, 0x2013, 0x2D, 0x2A)))) + r"]\s+")
_ARTICLE = quality.ARTICLE
_NUMBERED = re.compile(r"^(\(\d{1,3}\)|\d{1,3}[.)]\s|[a-zçğıöşü]\)\s)")


@dataclass(frozen=True)
class _Table:
    left: float
    bottom: float
    right: float
    top: float
    rows: list[list[str]]

    @property
    def markdown(self) -> str:
        width = max(len(row) for row in self.rows)
        padded = [row + [""] * (width - len(row)) for row in self.rows]
        lines = ["| " + " | ".join(padded[0]) + " |", "|" + " --- |" * width]
        lines.extend("| " + " | ".join(row) + " |" for row in padded[1:])
        return "\n".join(lines)


@dataclass
class _Page:
    number: int
    segments: list[tuple[str, Any]]  # ("text", [lines]) or ("table", _Table), in reading order
    letters: int
    ocr_confidence: float | None = None  # set when the page was read with OCR
    ocr: bool = False  # the page's text comes from OCR
    ocr_tried: bool = False  # OCR ran on the page (its text layer may have been kept)
    ink: bool = True  # the page draws something; a page with no objects is blank, not unreadable


def parse_pdf(data: bytes | bytearray) -> dict[str, Any]:
    deadline = _ocr_deadline()
    document = _open(bytes(data))
    warnings: set[str] = set()
    try:
        count = len(document)
        if count > MAX_PAGES:
            raise ParseError("too_many_pages")
        if count == 0:
            raise ParseError("empty_document")
        try:
            candidates = [index for index in range(count) if _may_hold_table(document, index)]
            tables = _find_tables(bytes(data), candidates, warnings)
            pages = [_read_page(document, index, tables.get(index, [])) for index in range(count)]
            for page in pages:
                if page.letters >= WEAK_PAGE_CHARS or any(kind == "table" for kind, _ in page.segments):
                    continue  # a table found on the page means a real text layer; OCR would flatten it
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    warnings.add(quality.OCR_INCOMPLETE)
                    continue
                read = _read_with_ocr(document, page, remaining)
                if not read and deadline is not None and time.monotonic() >= deadline:
                    warnings.add(quality.OCR_INCOMPLETE)  # out of time; an engine error only loses the page
        except pdfium.PdfiumError:
            raise ParseError("corrupt_document") from None  # a page or its text layer will not load
    finally:
        document.close()

    _remove_repeated_lines(pages)
    typical = _typical_line_length(pages)
    blocks: list[dict[str, Any]] = []
    table_count = 0
    total_chars = 0
    for page in pages:
        first = len(blocks)
        for kind, content in page.segments:
            if kind == "table":
                rows = len(content.rows)
                cols = max(len(row) for row in content.rows)
                blocks.extend(_split("table", content.markdown, page.number, {"rows": rows, "cols": cols}))
                table_count += 1
            else:
                blocks.extend(_text_blocks(content, page.number, typical, _ocr_attrs(page)))
        total_chars += sum(len(item["text"]) for item in blocks[first:])
        if len(blocks) > MAX_BLOCKS or total_chars > MAX_TOTAL_CHARS:
            raise ParseError("too_large")
    ocr_pages = [page for page in pages if page.ocr]
    if not blocks:
        # Scanned pages that OCR could not read: say so rather than "no text".
        raise ParseError("ocr_failed" if any(page.ocr_tried for page in pages) else "empty_document")
    low = sum(1 for page in ocr_pages if page.ocr_confidence is not None and page.ocr_confidence < OCR_LOW_CONFIDENCE)
    unreadable = sum(1 for page in pages if page.ink and page.letters == 0)
    meta = quality.summarize(
        blocks, warnings, pages=count, ocr_pages=len(ocr_pages), low_confidence_pages=low,
        unreadable_pages=unreadable, tables=table_count,
    )
    return {"blocks": blocks, "meta": meta}


def _ocr_deadline() -> float | None:
    raw = os.environ.get(OCR_BUDGET_ENV, "")
    return time.monotonic() + float(raw) if raw.isdigit() else None


def _read_with_ocr(document: pdfium.PdfDocument, page: _Page, timeout: float | None) -> bool:
    """Read a page whose text layer is missing or weak from its image; keep the OCR text if it
    clearly beats the text layer. False when the engine failed on the page or ran out of time."""
    pdf_page = document[page.number - 1]
    try:
        if pdfium_raw.FPDFPage_CountObjects(pdf_page.raw) == 0:
            page.ink = False  # blank: nothing to read
            return True
        page.ocr_tried = True
        width, height = pdf_page.get_size()
        scale = OCR_DPI / 72
        if width * height * scale * scale > OCR_MAX_PIXELS:
            scale = math.sqrt(OCR_MAX_PIXELS / (width * height))
        bitmap = pdf_page.render(scale=scale, grayscale=True)
        try:
            image = bitmap.to_pil()
        finally:
            bitmap.close()
    finally:
        pdf_page.close()
    handle, path = tempfile.mkstemp(suffix=".png")  # inside the job's private TMPDIR
    os.close(handle)
    try:
        image.save(path, format="PNG")
        image.close()
        result = ocr.ocr_image(path, dpi=max(1, round(scale * 72)), timeout=timeout)
    finally:
        os.unlink(path)
    if result is None:
        return False
    letters = sum(char.isalnum() for line in result.lines for char in line)
    if letters < page.letters + OCR_MIN_GAIN:
        return True
    page.segments = [("text", [line.strip() for line in result.lines])]
    page.letters = letters
    page.ocr = True
    page.ocr_confidence = result.confidence
    return True


def _ocr_attrs(page: _Page) -> dict[str, Any] | None:
    if not page.ocr:
        return None
    attrs: dict[str, Any] = {"ocr": True}
    if page.ocr_confidence is not None:
        attrs["ocr_confidence"] = round(page.ocr_confidence)
    return attrs


def _open(data: bytes) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(data)
    except pdfium.PdfiumError as error:
        if getattr(error, "err_code", None) in (pdfium_raw.FPDF_ERR_PASSWORD, pdfium_raw.FPDF_ERR_SECURITY):
            raise ParseError("encrypted_pdf") from None
        raise ParseError("corrupt_document") from None


def _may_hold_table(document: pdfium.PdfDocument, index: int) -> bool:
    page = document[index]
    try:
        paths = page.get_objects(filter=[pdfium_raw.FPDF_PAGEOBJ_PATH])
        return sum(1 for _ in itertools.islice(paths, TABLE_MIN_PATHS)) >= TABLE_MIN_PATHS
    finally:
        page.close()


def _find_tables(data: bytes, indexes: list[int], warnings: set[str]) -> dict[int, list[_Table]]:
    """Ruled tables per page index, in PDF user space (origin bottom left, like PDFium)."""
    if not indexes:
        return {}
    found: dict[int, list[_Table]] = {}
    try:
        with pdfplumber.open(io.BytesIO(data), pages=[index + 1 for index in indexes]) as pdf:
            # pdfminer may see a damaged page tree differently from PDFium: pages are matched by
            # number, and what was found before a failure is kept.
            for page in pdf.pages:
                try:
                    tables = [_table(page.height, table.bbox, table.extract()) for table in page.find_tables()]
                    found[page.page_number - 1] = [table for table in tables if table is not None]
                except MemoryError:
                    raise
                except Exception:  # noqa: BLE001 - the text layer still stands without tables
                    warnings.add(WARNING_TABLES_FAILED)
                finally:
                    page.close()  # drop the page's parsed layout; 300 pages of it would not fit
            if len(found) < len(indexes):
                warnings.add(WARNING_TABLES_FAILED)
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - pdfplumber could not read a file PDFium could
        warnings.add(WARNING_TABLES_FAILED)
    return {index: tables for index, tables in found.items() if index in set(indexes)}


def _table(height: float, bbox: tuple[float, float, float, float], rows: list[list[str | None]]) -> _Table | None:
    cleaned = [[_cell(cell) for cell in row] for row in rows if row]
    width = max((len(row) for row in cleaned), default=0)
    cleaned = [row + [""] * (width - len(row)) for row in cleaned]
    used = [column for column in range(width) if any(row[column] for row in cleaned)]
    # Fewer than two columns with text: a framed paragraph or box, which stays running text.
    if len(used) < 2:
        return None
    cleaned = [[row[column] for column in used] for row in cleaned]
    cleaned = [row for row in cleaned if any(row)]
    x0, top, x1, bottom = bbox
    # pdfplumber measures `top` down from the page top; PDFium measures y up from the bottom.
    return _Table(left=x0, bottom=height - bottom, right=x1, top=height - top, rows=cleaned)


def _cell(value: str | None) -> str:
    return _SPACES.sub(" ", value or "").strip().replace("|", "\\|")


def _read_page(document: pdfium.PdfDocument, index: int, tables: list[_Table]) -> _Page:
    page = document[index]
    try:
        textpage = page.get_textpage()
        try:
            segments = _segments(textpage, tables)
        finally:
            textpage.close()
    finally:
        page.close()
    letters = 0
    for kind, content in segments:
        text = "".join(content) if kind == "text" else "".join(itertools.chain.from_iterable(content.rows))
        letters += sum(char.isalnum() for char in text)
    return _Page(number=index + 1, segments=segments, letters=letters)


def _segments(textpage: pdfium.PdfTextPage, tables: list[_Table]) -> list[tuple[str, Any]]:
    if not tables:
        return [("text", _lines(textpage.get_text_range()))]
    tables = sorted(tables, key=lambda table: -table.top)
    count = textpage.count_chars()
    keys: list[int] = []  # band number for running text, -1 - table index for table text
    previous = 0
    for position in range(count):
        if pdfium_raw.FPDFText_IsGenerated(textpage.raw, position) == 1 or textpage.get_text_range(position, 1).isspace():
            key = previous  # line breaks and spaces stay with the text before them
        else:
            left, bottom, right, top = textpage.get_charbox(position)
            x, y = (left + right) / 2, (bottom + top) / 2
            inside = next((n for n, t in enumerate(tables) if t.left <= x <= t.right and t.bottom <= y <= t.top), None)
            key = -1 - inside if inside is not None else sum(1 for t in tables if t.bottom > y)
        keys.append(key)
        previous = key
    runs: list[tuple[int, str]] = []
    for key, group in itertools.groupby(range(count), key=keys.__getitem__):
        positions = list(group)
        runs.append((key, textpage.get_text_range(positions[0], len(positions))))

    removed: list[list[str]] = [[] for _ in tables]
    bands: list[list[str]] = [[] for _ in range(len(tables) + 1)]
    for key, text in runs:
        (removed[-1 - key] if key < 0 else bands[key]).append(text)
    if not all(_covered("".join(removed[n]), table) for n, table in enumerate(tables)):
        # The table outline and the text did not line up (a rotated page, an odd page box):
        # keep the whole text rather than lose any of it, and add the tables after it.
        return [("text", _lines(textpage.get_text_range()))] + [("table", table) for table in tables]
    segments: list[tuple[str, Any]] = [("text", _lines("".join(bands[0])))]
    for number, table in enumerate(tables):
        segments.append(("table", table))
        segments.append(("text", _lines("".join(bands[number + 1]))))
    return segments


def _covered(removed: str, table: _Table) -> bool:
    """Every character taken out of the running text appears in the table cells."""
    wanted = Counter(char for char in removed if not char.isspace() and char not in (HYPHEN_MARK, "-"))
    have = Counter(char for row in table.rows for cell in row for char in cell if not char.isspace())
    return not wanted - have


def _lines(text: str) -> list[str]:
    return [line.strip() for line in _LINE_BREAK.split(_join_marks(text))]


def _join_marks(text: str) -> str:
    """Resolve PDFium hyphen marks: dropped inside a word, a plain hyphen otherwise."""
    if HYPHEN_MARK not in text:
        return text
    parts = text.split(HYPHEN_MARK)
    out = [parts[0]]
    for part in parts[1:]:
        joined_word = bool(part) and part[0].islower() and bool(out[-1]) and out[-1][-1].isalpha()
        out.append(part if joined_word else "-" + part)
    return "".join(out)


def _line_key(line: str) -> str:
    """Comparison key for running headers and footers. Only page counters lose their digits, so
    "Sayfa 3/31" and "Sayfa 4/31" match while "Kontenjan: 5" and "Kontenjan: 15", or "MADDE 5"
    and "MADDE 6", stay different lines: content is never dropped for differing in a number."""
    folded = _SPACES.sub(" ", line).strip().casefold()
    if _BARE_PAGE_NUMBER.match(folded):
        return "#"
    return _PAGE_COUNTER.sub(lambda match: _DIGITS.sub("#", match.group()), folded)


def _remove_repeated_lines(pages: list[_Page]) -> None:
    """Drop lines found on at least REPEAT_SHARE of the pages (running headers and footers).
    Position on the page is not used: PDFium returns text in content-stream order, and a footer
    drawn first comes out at the top of the page text."""
    if len(pages) < MIN_PAGES_FOR_REPEATS:
        return
    seen: Counter[str] = Counter()
    for page in pages:
        seen.update({_line_key(line) for kind, content in page.segments if kind == "text" for line in content if line})
    needed = math.ceil(REPEAT_SHARE * len(pages))
    repeated = {key for key, pages_with_key in seen.items() if key and pages_with_key >= needed}
    if not repeated:
        return
    for page in pages:
        for kind, content in page.segments:
            if kind == "text":
                content[:] = ["" if line and _line_key(line) in repeated else line for line in content]


def _typical_line_length(pages: list[_Page]) -> int:
    lengths = sorted(
        len(line) for page in pages for kind, content in page.segments if kind == "text" for line in content if line
    )
    if not lengths:
        return 0
    return lengths[min(len(lengths) - 1, int(TYPICAL_LINE_QUANTILE * len(lengths)))]


def _is_heading(line: str) -> bool:
    letters = [char for char in line if char.isalpha()]
    return (
        len(line) <= HEADING_MAX_CHARS
        and len(letters) >= 3
        and not any(char.islower() for char in letters)
        and not _ARTICLE.match(line)
        and not line.endswith(",")
    )


def _join_lines(lines: list[str]) -> str:
    text = lines[0]
    for line in lines[1:]:
        if len(text) > 1 and text.endswith("-") and text[-2].isalnum():
            # A word split at the line end loses its hyphen ("regis-" + "tration"); a compound keeps it
            # and gets no space ("Ar-" + "Ge", "2020-" + "2021").
            text = (text[:-1] if text[-2].isalpha() and line[:1].islower() else text) + line
        else:
            text = text + " " + line
    return text


def _text_blocks(lines: list[str], page: int, typical: int, attrs: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    current: list[str] = []
    kind = "paragraph"

    def flush() -> None:
        nonlocal current, kind
        if current:
            blocks.extend(_split(kind, _join_lines(current), page, attrs))
        current, kind = [], "paragraph"

    for line in lines:
        if not line:
            flush()
            continue
        if _is_heading(line):
            flush()
            blocks.extend(_split("heading", line, page, attrs, level=1))
            continue
        bullet = _BULLET.match(line) is not None
        if bullet or _ARTICLE.match(line) or _NUMBERED.match(line.lower()):
            flush()
            kind = "list" if bullet else "paragraph"
        current.append(line)
        if len(line) < SHORT_LINE_SHARE * typical:
            flush()
    flush()
    return blocks


def _split(kind: str, text: str, page: int, attrs: dict[str, Any] | None = None, level: int | None = None) -> list[dict[str, Any]]:
    return [
        block(kind, text[start : start + MAX_TEXT_CHARS], level=level, page=page, attrs=attrs)
        for start in range(0, len(text), MAX_TEXT_CHARS)
    ]
