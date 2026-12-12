"""Word documents (DOCX, ING-022): headings, numbered lists and tables kept.

The archive is read with zipfile under the same bomb limits the worker checks
before (ING-011; defence in depth, the worker's check is not trusted here
either): at most 2,000 entries, 100 MB unpacked in all, 100:1 per entry, no
macros, and only the parts needed are read, each with a bounded read (zipfile
checks the CRC). XML is parsed with no DTD, no entities and no network.

Reading order is the body's: paragraphs, tables, content controls. A paragraph
is a heading when its style (followed through `basedOn`) is "heading n" or
"Title", or has an outline level. Many regulations use no heading styles and
set their headings as short bold lines ("Amac ve Kapsam"), so a short
paragraph that is bold throughout, ends without punctuation and does not start
an article is a heading too (level 1 when it is all capitals, else 2), also
when Word numbers it with digits ("3.1."). A numbered or bulleted paragraph (directly or
by its style) joins a list block, with its label ("1.", "a)", "-") worked out
from the numbering definitions. Tables become Markdown tables; a one-column
table is a layout box and its content is read as running text.

Text a reader cannot see is not taken: hidden runs (`w:vanish`, directly, by
character style or by paragraph style), deleted revisions, field codes, and
the fallback copy of alternate content. Text boxes are read after the
paragraph that anchors them. Headers, footers, footnotes and comments are not
read.
"""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

from app.errors import ParseError
from app.parsers.structure import Builder, pad_span, squeeze
from app.quality import ARTICLE

MAX_ENTRIES = 2000
MAX_UNPACKED = 100 * 1000 * 1000
MAX_RATIO = 100
MAX_STYLE_DEPTH = 20
MAX_NESTING = 50
BOLD_HEADING_MAX_CHARS = 100

_W = ("http://schemas.openxmlformats.org/wordprocessingml/2006/main", "http://purl.oclc.org/ooxml/wordprocessingml/main")
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_OFFICE_DOCUMENT = re.compile(r"/officeDocument$")
_HEADING_NAME = re.compile(r"^heading\s*([1-9])$")
_MACRO_PARTS = ("vbaproject.bin", "vbadata.xml")
_FALSE = ("0", "false", "off")

_ROMAN = [(1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]


def _local(element: Any) -> str:
    tag = element.tag
    if not isinstance(tag, str):
        return ""
    namespace, _, name = tag[1:].partition("}") if tag.startswith("{") else ("", "", tag)
    return name if namespace in _W else ("mc:" + name if namespace == _MC else "?" + name)


def _attr(element: Any, name: str) -> str | None:
    if element is None:
        return None
    for namespace in _W:
        value = element.get(f"{{{namespace}}}{name}")
        if value is not None:
            return value
    return None


def _child(element: Any, name: str) -> Any:
    if element is None:
        return None
    for child in element:
        if _local(child) == name:
            return child
    return None


def _on(element: Any) -> bool:
    """A toggle property (w:vanish, ...) that is present and not switched off."""
    return element is not None and (_attr(element, "val") or "true").lower() not in _FALSE


def _on_value(value: str | None) -> bool:
    """An on/off attribute (w:default="1") that is present and on."""
    return value is not None and value.lower() not in _FALSE


# --- archive ---------------------------------------------------------------------------------


class _Package:
    def __init__(self, data: bytes) -> None:
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(data))
            infos = self.zip.infolist()
        except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, EOFError):
            raise ParseError("corrupt_document") from None
        if len(infos) > MAX_ENTRIES:
            raise ParseError("archive_bomb")
        total = 0
        self.names: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            if info.flag_bits & 0x1:
                raise ParseError("unsupported_type")  # encrypted entry
            if info.file_size and (info.compress_size == 0 or info.file_size > MAX_RATIO * info.compress_size):
                raise ParseError("archive_bomb")
            total += info.file_size
            if total > MAX_UNPACKED:
                raise ParseError("archive_bomb")
            name = info.filename.lower()
            if name.rsplit("/", 1)[-1] in _MACRO_PARTS:
                raise ParseError("unsupported_type")
            self.names[name] = info
        self.read_total = 0

    def read(self, name: str) -> bytes | None:
        info = self.names.get(name.lower().lstrip("/"))
        if info is None:
            return None
        try:
            # zipfile reads no more than the declared size and checks the CRC: a stream that
            # would grow past its declaration fails here instead of filling memory.
            with self.zip.open(info) as member:
                content = member.read()
        except (zipfile.BadZipFile, zlib.error, NotImplementedError, OSError, EOFError, RuntimeError):
            raise ParseError("corrupt_document") from None
        self.read_total += len(content)
        if self.read_total > MAX_UNPACKED:
            raise ParseError("archive_bomb")
        return content


def _xml(content: bytes | None) -> Any:
    if content is None:
        return None
    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True, remove_pis=True
    )
    try:
        root = etree.fromstring(content, parser=parser)
    except etree.XMLSyntaxError:
        raise ParseError("corrupt_document") from None
    if root.getroottree().docinfo.doctype:
        raise ParseError("corrupt_document")  # OOXML never declares a DTD
    return root


def _relations(package: _Package, part: str) -> dict[str, tuple[str, str]]:
    """Relationship id -> (type, target path) of a part."""
    folder, _, base = part.rpartition("/")
    root = _xml(package.read(f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"))
    found: dict[str, tuple[str, str]] = {}
    if root is None:
        return found
    for relation in root:
        target = relation.get("Target") or ""
        if relation.get("TargetMode") == "External":
            continue
        path = target.lstrip("/") if target.startswith("/") else _join_path(folder, target)
        found[relation.get("Id") or ""] = (relation.get("Type") or "", path)
    return found


def _join_path(folder: str, target: str) -> str:
    parts = [part for part in folder.split("/") if part]
    for piece in target.split("/"):
        if piece == "..":
            if parts:
                parts.pop()
        elif piece and piece != ".":
            parts.append(piece)
    return "/".join(parts)


# --- styles and numbering ---------------------------------------------------------------------


@dataclass
class _Style:
    name: str = ""
    based_on: str | None = None
    outline: int | None = None
    num_id: str | None = None
    ilvl: int | None = None
    vanish: bool | None = None
    bold: bool | None = None


@dataclass
class _Level:
    fmt: str = "decimal"
    text: str = "%1."
    start: int = 1


@dataclass
class _Numbering:
    abstract: dict[str, dict[int, _Level]] = field(default_factory=dict)
    nums: dict[str, tuple[str, dict[int, int]]] = field(default_factory=dict)  # numId -> (abstract, start overrides)
    counters: dict[str, list[int]] = field(default_factory=dict)

    def label(self, num_id: str, level: int) -> str | None:
        """The label of the next item at `level` of list `num_id`; None when it has no numbering."""
        if num_id not in self.nums:
            return None
        abstract_id, overrides = self.nums[num_id]
        levels = self.abstract.get(abstract_id, {})
        definition = levels.get(level, _Level())
        counters = self.counters.setdefault(num_id, [])
        while len(counters) <= level:
            depth = len(counters)
            counters.append(overrides.get(depth, levels.get(depth, _Level()).start) - 1)
        counters[level] += 1
        for deeper in range(level + 1, len(counters)):
            counters[deeper] = overrides.get(deeper, levels.get(deeper, _Level()).start) - 1
        if definition.fmt == "bullet":
            return "-"
        if definition.fmt == "none":
            return ""

        def number(match: re.Match[str]) -> str:
            index = int(match.group(1)) - 1
            if index >= len(counters):
                return ""
            fmt = levels.get(index, _Level()).fmt
            return _format(max(counters[index], 0), fmt)

        return re.sub(r"%([1-9])", number, definition.text).strip()


def _format(value: int, fmt: str) -> str:
    if fmt in ("lowerLetter", "upperLetter"):
        letters = ""
        while value > 0:
            value, rest = divmod(value - 1, 26)
            letters = chr(ord("a") + rest) + letters
        return letters.upper() if fmt == "upperLetter" else letters
    if fmt in ("lowerRoman", "upperRoman") and 0 < value < 4000:
        roman = ""
        for amount, digits in _ROMAN:
            while value >= amount:
                roman, value = roman + digits, value - amount
        return roman.upper() if fmt == "upperRoman" else roman
    if fmt == "decimalZero":
        return f"{value:02d}"
    return str(value)


def _int(value: str | None, default: int | None = None) -> int | None:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


class _Styles(dict[str, _Style]):
    """Styles by id, plus what applies without one: the document defaults (`w:docDefaults`)
    and the default paragraph and character styles (`w:default="1"`)."""

    def __init__(self) -> None:
        super().__init__()
        self.defaults = _Style(name="")
        self.default_paragraph: str | None = None
        self.default_character: str | None = None


def _styles(root: Any) -> _Styles:
    styles = _Styles()
    if root is None:
        return styles
    defaults = _child(_child(_child(root, "docDefaults"), "rPrDefault"), "rPr")
    vanish, bold = _child(defaults, "vanish"), _child(defaults, "b")
    styles.defaults.vanish = _on(vanish) if vanish is not None else None
    styles.defaults.bold = _on(bold) if bold is not None else None
    for element in root:
        if _local(element) != "style":
            continue
        if _on_value(_attr(element, "default")):
            kind = _attr(element, "type")
            if kind == "paragraph" and styles.default_paragraph is None:
                styles.default_paragraph = _attr(element, "styleId")
            elif kind == "character" and styles.default_character is None:
                styles.default_character = _attr(element, "styleId")
        style = _Style(name=(_attr(_child(element, "name"), "val") or "").strip().lower())
        style.based_on = _attr(_child(element, "basedOn"), "val")
        paragraph = _child(element, "pPr")
        outline = _int(_attr(_child(paragraph, "outlineLvl"), "val"))
        style.outline = outline if outline is not None and 0 <= outline < 9 else None
        numbering = _child(paragraph, "numPr")
        style.num_id = _attr(_child(numbering, "numId"), "val")
        style.ilvl = _int(_attr(_child(numbering, "ilvl"), "val"))
        vanish = _child(_child(element, "rPr"), "vanish")
        style.vanish = _on(vanish) if vanish is not None else None
        bold = _child(_child(element, "rPr"), "b")
        style.bold = _on(bold) if bold is not None else None
        styles[_attr(element, "styleId") or ""] = style
    return styles


def _numbering(root: Any) -> _Numbering:
    numbering = _Numbering()
    if root is None:
        return numbering
    for element in root:
        if _local(element) == "abstractNum":
            levels: dict[int, _Level] = {}
            for level in element:
                if _local(level) != "lvl":
                    continue
                index = _int(_attr(level, "ilvl"), 0) or 0
                levels[index] = _Level(
                    fmt=_attr(_child(level, "numFmt"), "val") or "decimal",
                    text=_attr(_child(level, "lvlText"), "val") or "",
                    start=_int(_attr(_child(level, "start"), "val"), 1) or 0,
                )
            numbering.abstract[_attr(element, "abstractNumId") or ""] = levels
        elif _local(element) == "num":
            overrides: dict[int, int] = {}
            for override in element:
                if _local(override) == "lvlOverride":
                    start = _int(_attr(_child(override, "startOverride"), "val"))
                    if start is not None:
                        overrides[_int(_attr(override, "ilvl"), 0) or 0] = start
            numbering.nums[_attr(element, "numId") or ""] = (_attr(_child(element, "abstractNumId"), "val") or "", overrides)
    return numbering


# --- document ----------------------------------------------------------------------------------


class _Reader:
    def __init__(self, styles: _Styles, numbering: _Numbering, builder: Builder) -> None:
        self.styles = styles
        self.numbering = numbering
        self.builder = builder
        self.list_lines: list[str] = []

    def _style_chain(self, style_id: str | None) -> list[_Style]:
        chain: list[_Style] = []
        seen: set[str] = set()
        while style_id and style_id in self.styles and style_id not in seen and len(chain) < MAX_STYLE_DEPTH:
            seen.add(style_id)
            chain.append(self.styles[style_id])
            style_id = self.styles[style_id].based_on
        return chain

    def _paragraph_chain(self, properties: Any) -> list[_Style]:
        """The paragraph's style chain; the default paragraph style when it names none."""
        return self._style_chain(_attr(_child(properties, "pStyle"), "val") or self.styles.default_paragraph)

    def _inherited(self, chain: list[_Style], name: str) -> bool:
        """A run property set by the paragraph's styles, else by the document defaults."""
        found = next((getattr(style, name) for style in chain if getattr(style, name) is not None), None)
        if found is None:
            found = getattr(self.styles.defaults, name)
        return bool(found)

    def _character_chain(self, properties: Any) -> list[_Style]:
        return self._style_chain(_attr(_child(properties, "rStyle"), "val") or self.styles.default_character)

    def flush_list(self) -> None:
        if self.list_lines:
            self.builder.add("list", "\n".join(self.list_lines))
            self.list_lines = []

    def body(self, container: Any, depth: int = 0) -> None:
        for element in container:
            name = _local(element)
            if name == "p":
                self.paragraph(element, depth)
            elif name == "tbl":
                self.flush_list()
                self.table(element, depth)
            elif name == "sdt" and depth < MAX_NESTING:
                content = _child(element, "sdtContent")
                if content is not None:
                    self.body(content, depth + 1)
            elif name in ("customXml", "sdtContent", "smartTag", "ins") and depth < MAX_NESTING:
                self.body(element, depth + 1)
            elif name == "mc:AlternateContent" and depth < MAX_NESTING:
                choice = next((child for child in element if _local(child) == "mc:Choice"), None)
                if choice is not None:
                    self.body(choice, depth + 1)
        if depth == 0:
            self.flush_list()

    def paragraph(self, element: Any, depth: int) -> None:
        properties = _child(element, "pPr")
        chain = self._paragraph_chain(properties)
        paragraph_hidden = self._inherited(chain, "vanish")
        paragraph_bold = self._inherited(chain, "bold")
        boxes: list[Any] = []
        weight = {"bold": 0, "plain": 0}
        text = squeeze(self._text(element, paragraph_hidden, boxes, 0, (paragraph_bold, weight)))
        level = self._heading_level(properties, chain)
        numbering = _child(properties, "numPr")
        num_id = _attr(_child(numbering, "numId"), "val")
        ilvl = _int(_attr(_child(numbering, "ilvl"), "val"))
        for style in chain:
            if num_id is None and style.num_id is not None:
                num_id = style.num_id
            if ilvl is None and style.ilvl is not None:
                ilvl = style.ilvl
        label = self.numbering.label(num_id, max(0, min(ilvl or 0, 8))) if num_id not in (None, "0") and text else None
        if level is None and _looks_like_bold_heading(text, weight) and (label is None or any(c.isdigit() for c in label)):
            level = 1 if not any(char.islower() for char in text) else 2  # "3.1. Genel" numbered by Word too
        if level is not None:
            self.flush_list()
            self.builder.add("heading", f"{label} {text}" if label else text, level=level)
        elif label is not None:
            self.list_lines.append("  " * max(0, min(ilvl or 0, 8)) + (f"{label} {text}" if label else text))
        elif text:
            self.flush_list()
            self.builder.add("paragraph", text)
        for box in boxes:
            if depth < MAX_NESTING:
                self.body(box, depth + 1)

    def _heading_level(self, properties: Any, chain: list[_Style]) -> int | None:
        outline = _int(_attr(_child(properties, "outlineLvl"), "val"))
        if outline is not None:
            return outline + 1 if 0 <= outline < 9 else None
        for style in chain:
            found = _HEADING_NAME.match(style.name)
            if found:
                return int(found.group(1))
            if style.name == "title":
                return 1
            if style.outline is not None:
                return style.outline + 1
        return None

    def _run_bold(self, run: Any, paragraph_bold: bool) -> bool:
        properties = _child(run, "rPr")
        bold = _child(properties, "b")
        if bold is not None:
            return _on(bold)
        for style in self._character_chain(properties):
            if style.bold is not None:
                return style.bold
        return paragraph_bold

    def _run_hidden(self, run: Any, paragraph_hidden: bool) -> bool:
        properties = _child(run, "rPr")
        vanish = _child(properties, "vanish")
        if vanish is not None:
            return _on(vanish)
        for style in self._character_chain(properties):
            if style.vanish is not None:
                return style.vanish
        return paragraph_hidden

    def _text(
        self, element: Any, paragraph_hidden: bool, boxes: list[Any], depth: int,
        weight: tuple[bool, dict[str, int]] = (False, {"bold": 0, "plain": 0}),
    ) -> str:
        """The visible text of a paragraph; `weight` counts its bold and plain letters."""
        parts: list[str] = []
        paragraph_bold, counts = weight
        for child in element:
            name = _local(child)
            if name == "r":
                if self._run_hidden(child, paragraph_hidden):
                    continue
                bold = self._run_bold(child, paragraph_bold)
                for piece in child:
                    piece_name = _local(piece)
                    if piece_name == "t":
                        parts.append(piece.text or "")
                        counts["bold" if bold else "plain"] += sum(char.isalnum() for char in piece.text or "")
                    elif piece_name in ("tab", "ptab"):
                        parts.append(" ")
                    elif piece_name in ("br", "cr"):
                        parts.append(" ")
                    elif piece_name == "noBreakHyphen":
                        parts.append("-")
                    elif piece_name in ("drawing", "pict", "mc:AlternateContent", "object") and depth < MAX_NESTING:
                        boxes.extend(_text_boxes(piece))
            # Anything not named here is skipped: deleted and moved-away revisions (w:del,
            # w:moveFrom), comment and bookmark marks, properties.
            elif name == "mc:AlternateContent" and depth < MAX_NESTING:
                choice = next((item for item in child if _local(item) == "mc:Choice"), None)
                if choice is not None:
                    parts.append(self._text(choice, paragraph_hidden, boxes, depth + 1, weight))
            elif name in ("hyperlink", "ins", "moveTo", "smartTag", "customXml", "sdt", "sdtContent", "fldSimple", "dir", "bdo") and depth < MAX_NESTING:
                parts.append(self._text(child, paragraph_hidden, boxes, depth + 1, weight))
        return "".join(parts)

    def table(self, element: Any, depth: int) -> None:
        rows: list[list[str]] = []
        cells: list[Any] = []
        above: dict[int, str] = {}
        for row in _rows(element, depth):
            out: list[str] = []
            for cell in row:
                if _local(cell) == "sdt":
                    content = _child(cell, "sdtContent")
                    cell = next((item for item in content if _local(item) == "tc"), None) if content is not None else None
                if cell is None or _local(cell) != "tc":
                    continue
                properties = _child(cell, "tcPr")
                span = max(1, min(_int(_attr(_child(properties, "gridSpan"), "val"), 1) or 1, 64))
                merge = _child(properties, "vMerge")
                column = len(out)
                if merge is not None and (_attr(merge, "val") or "continue") == "continue":
                    text = above.get(column, "")
                else:
                    text = squeeze(" ".join(self._cell_text(cell, depth)))
                    cells.append(cell)
                above[column] = text
                out.append(text)
                pad_span(out, span)
            rows.append(out)
        if not self.builder.table(rows):
            for cell in cells:  # a layout box: its content is running text
                if depth < MAX_NESTING:
                    self.body(cell, depth + 1)
                    self.flush_list()

    def _cell_text(self, cell: Any, depth: int) -> list[str]:
        texts: list[str] = []
        for element in cell:
            name = _local(element)
            if name == "p":
                hidden = self._inherited(self._paragraph_chain(_child(element, "pPr")), "vanish")
                texts.append(self._text(element, hidden, [], depth + 1))
            elif name == "tbl" and depth < MAX_NESTING:
                for row in _rows(element, depth):
                    for inner in row:
                        if _local(inner) == "tc":
                            texts.extend(self._cell_text(inner, depth + 1))
            elif name in ("sdt", "customXml") and depth < MAX_NESTING:
                content = _child(element, "sdtContent") if name == "sdt" else element
                if content is not None:
                    texts.extend(self._cell_text(content, depth + 1))
        return texts


def _rows(container: Any, depth: int) -> Iterator[Any]:
    """A table's rows, including those inside content controls and custom XML (a repeating
    section of a form)."""
    for element in container:
        name = _local(element)
        if name == "tr":
            yield element
        elif name in ("sdt", "customXml", "sdtContent") and depth < MAX_NESTING:
            inner = _child(element, "sdtContent") if name == "sdt" else element
            if inner is not None:
                yield from _rows(inner, depth + 1)


def _looks_like_bold_heading(text: str, weight: dict[str, int]) -> bool:
    return (
        0 < len(text) <= BOLD_HEADING_MAX_CHARS
        and weight["bold"] >= 3
        and weight["plain"] == 0
        and not text.endswith((".", ",", ";", ":"))
        and ARTICLE.match(text) is None
        and not re.match(r"^(\(\d{1,3}\)|\d{1,3}[.)]\s|[a-zçğıöşü]\)\s?)", text)
    )


def _text_boxes(element: Any) -> list[Any]:
    """Text box contents inside a drawing, the alternate content's fallback copy skipped."""
    found: list[Any] = []
    stack = [element]
    while stack:
        node = stack.pop()
        name = _local(node)
        if name == "mc:Fallback":
            continue
        if name == "txbxContent":
            found.append(node)
            continue
        stack.extend(reversed(list(node)))
    return found


def parse_docx(data: bytes | bytearray) -> dict[str, Any]:
    package = _Package(bytes(data))
    main = next(
        (target for kind, target in _relations(package, "").values() if _OFFICE_DOCUMENT.search(kind)),
        "word/document.xml",
    )
    document = _xml(package.read(main))
    if document is None:
        raise ParseError("corrupt_document")
    parts = _relations(package, main)
    styles_part = next((target for kind, target in parts.values() if kind.endswith("/styles")), None)
    numbering_part = next((target for kind, target in parts.values() if kind.endswith("/numbering")), None)
    styles = _styles(_xml(package.read(styles_part)) if styles_part else None)
    numbering = _numbering(_xml(package.read(numbering_part)) if numbering_part else None)
    body = _child(document, "body")
    if body is None:
        raise ParseError("corrupt_document")
    builder = Builder()
    _Reader(styles, numbering, builder).body(body)
    return builder.finish()
