"""HTML that may hide text, made safe to read, and turned into blocks (ING-023).

Hidden text is how a page smuggles instructions to the model past the person who
uploads it, so everything a browser would not show is removed before any text
is taken: scripts, styles, templates, embedded objects, forms' inputs, comments,
and every element hidden by
- the `hidden` attribute, `aria-hidden="true"` or `<input type="hidden">`;
- CSS that leaves no visible text (`css.hides`: display, visibility, a tiny
  font, faint opacity or colour, a zero scale, off-screen offsets, clipping, a
  tiny box with hidden overflow), from the element's inline style and the page's
  own `<style>` sheets. The sheets go through a small cascade: per property the
  declaration that wins (`!important`, inline, specificity, order) decides, so
  `.tab{display:none} .tab.active{display:block}` keeps the active tab.
  Selectors match by tag, class and id along the descendant, child and sibling
  chain (attribute selectors and pseudo-classes are treated as matching; rules
  for print only, keyframes, and rules that apply on hover or focus are ignored;
  other conditions such as screen-size queries are treated as always on, so more
  is removed rather than less). A hidden element goes with everything inside it,
  even a child that shows itself again (`visibility:visible`): more is removed
  rather than less;
- a common "hidden" utility class (`d-none`, `sr-only`, `visually-hidden`, ...).
External style sheets are not available to the parser; text they hide stays.
Matching style rules has a work budget: a page whose rules would take longer to
apply fails as `too_large` instead of being read half-cleaned.

`blocks_from_tree` walks a cleaned tree in reading order: headings h1-h6,
paragraphs, lists (nested lists indented), tables (Markdown; a one-column table
is a layout box and its content is read as running text), preformatted text.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import lxml.html
from lxml import etree

from app.errors import ParseError
from app.parsers import css
from app.parsers.structure import Builder, pad_span, squeeze

MAX_DEPTH = 200  # deeper trees are read as plain text; libxml2 stops at 256 anyway
MAX_SPAN = 64  # colspan/rowspan beyond this is an attack, not a table
# Selector match steps per page: real pages need a few thousand (the YTU index page about 2,000);
# 5,000 rules ending in "span" over 40,000 spans needed 200 million and ran out of memory.
MAX_SELECTOR_STEPS = 500_000

DROP_TAGS = frozenset(
    {
        "head", "script", "style", "noscript", "template", "iframe", "frame", "frameset", "object", "embed",
        "applet", "svg", "math", "canvas", "audio", "video", "input", "select", "option", "textarea", "button",
        "datalist", "dialog", "map", "area", "link", "meta", "base", "title", "param", "source", "track",
    }
)
HIDDEN_CLASSES = frozenset(
    {
        "hidden", "hide", "d-none", "sr-only", "visually-hidden", "visuallyhidden", "screen-reader-text",
        "screen-reader-only", "invisible", "is-hidden", "u-hidden", "display-none", "element-invisible",
        "offscreen", "sr-only-focusable", "a11y-hidden", "hidden-text",
    }
)
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
BLOCK_TAGS = frozenset(
    {
        "html", "body", "main", "article", "section", "div", "header", "footer", "aside", "nav", "p", "blockquote",
        "pre", "ul", "ol", "dl", "dt", "dd", "li", "table", "figure", "figcaption", "address", "hr", "form",
        "fieldset", "legend", "details", "summary", "center", "caption", "menu", *HEADINGS,
    }
)

_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_RULE = re.compile(r"([^{}]*)\{([^{}]*)\}")
_DYNAMIC_PSEUDO = re.compile(r":(?:hover|focus|focus-within|focus-visible|active|visited|target|checked)\b|::?(?:before|after|placeholder|marker|selection)\b")
_PSEUDO = re.compile(r"::?[\w-]+(?:\([^)]*\))?")
_ATTRIBUTE = re.compile(r"\[[^\]]*\]")
_COMPOUND = re.compile(r"^([a-z][a-z0-9-]*|\*)?((?:[.#][\w-]+)*)$")
_TAG_LIKE = re.compile(
    r"<(?:!--|/?(?:a|abbr|b|blockquote|body|br|code|del|details|div|em|font|h[1-6]|head|hr|html|i|iframe|img|ins|"
    r"li|mark|meta|noscript|object|ol|p|pre|q|s|script|section|small|span|strong|style|sub|summary|sup|table|"
    r"tbody|td|template|th|thead|tr|u|ul|svg|math|input|form|textarea|button|embed|link|title)\b[^<>]*>)",
    re.IGNORECASE,
)


def has_markup(text: str) -> bool:
    return _TAG_LIKE.search(text) is not None


_XML_DECLARATION = re.compile(r"^\s*<\?xml[^>]*\?>", re.IGNORECASE)


def parse_document(text: str) -> lxml.html.HtmlElement:
    """A whole HTML document (or a fragment) as a tree, comments and processing instructions
    dropped, no network, no huge-tree mode. An XHTML page's XML declaration is dropped first
    (lxml refuses a str that declares an encoding)."""
    parser = lxml.html.HTMLParser(remove_comments=True, remove_pis=True, no_network=True, huge_tree=False)
    try:
        root = lxml.html.document_fromstring(_XML_DECLARATION.sub("", text, count=1), parser=parser)
    except (etree.ParserError, ValueError):
        raise ParseError("empty_document") from None
    if root is None:
        raise ParseError("empty_document")
    return root


def _without_print_rules(sheet: str) -> str:
    """The sheet without `@media print { ... }` blocks (their braces balanced)."""
    out: list[str] = []
    position = 0
    lowered = sheet.lower()
    while True:
        found = re.search(r"@media[^{;]*\bprint\b[^{;]*\{", lowered[position:])
        if found is None or "screen" in found.group(0) or "all" in found.group(0):
            if found is None:
                out.append(sheet[position:])
                return "".join(out)
            out.append(sheet[position : position + found.end()])
            position += found.end()
            continue
        out.append(sheet[position : position + found.start()])
        depth, cursor = 1, position + found.end()
        while cursor < len(sheet) and depth:
            depth += {"{": 1, "}": -1}.get(sheet[cursor], 0)
            cursor += 1
        position = cursor


Compound = tuple[str | None, frozenset[str], str | None]  # (tag, classes, id)
Selector = tuple[tuple[str, Compound], ...]  # ((combinator, compound), ...); the first combinator is ""
_COMBINATOR = re.compile(r"\s*([>+~])\s*|\s+")


def _compound(text: str) -> Compound | None:
    parsed = _COMPOUND.match(text)
    if parsed is None:
        return None
    tag = parsed.group(1) if parsed.group(1) not in (None, "*") else None
    parts = re.findall(r"([.#])([\w-]+)", parsed.group(2))
    ids = [name for kind, name in parts if kind == "#"]
    return tag, frozenset(name for kind, name in parts if kind == "."), ids[0] if ids else None


def _selector(text: str) -> Selector | None:
    text = _ATTRIBUTE.sub("", _PSEUDO.sub("", text)).strip()
    if not text:
        return None
    pieces = _COMBINATOR.split(text)
    steps: list[tuple[str, Compound]] = []
    combinator = ""
    for index, piece in enumerate(pieces):
        if index % 2 == 1:  # the captured combinator, None for plain whitespace
            combinator = piece or " "
            continue
        if not piece:
            continue
        compound = _compound(piece)
        if compound is None:
            return None
        steps.append((combinator if steps else "", compound))
    if not steps or steps[-1][1] == (None, frozenset(), None):
        return None  # ends in "*" alone: too broad for this simple matcher
    return tuple(steps)


def _sheet_rules(sheet: str) -> Iterator[tuple[str, str, bool]]:
    """(selectors, declarations, nested) of a sheet's rules, @keyframes blocks skipped; `nested`
    when the rule sits inside an at-rule block (@media, @supports, ...) whose condition is not
    evaluated."""
    sheet = re.sub(r"@(?:-[a-z]+-)?keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", sheet)
    depth, position = 0, 0
    for match in _CSS_RULE.finditer(sheet):
        between = sheet[position : match.start()]
        depth = max(0, depth + between.count("{") - between.count("}"))
        position = match.end()
        yield match.group(1), match.group(2), depth > 0


@dataclass(frozen=True)
class Rule:
    selector: Selector
    specificity: tuple[int, int, int]
    order: int
    values: dict[str, tuple[str, bool]]
    may_hide: bool
    # Matched without its condition (an attribute selector, a pseudo-class, an @media block):
    # it may hide, but never shows again what the certain rules hide.
    conditional: bool = False


def _specificity(text: str) -> tuple[int, int, int]:
    """(ids, classes + attributes + pseudo-classes, types) of a selector, as CSS counts them."""
    without_pseudo_elements = re.sub(r"::[\w-]+", "", text)
    ids = without_pseudo_elements.count("#")
    classes = without_pseudo_elements.count(".") + without_pseudo_elements.count("[") + len(re.findall(r"(?<!:):[\w-]", without_pseudo_elements))
    types = len(re.findall(r"(?:^|[\s>+~])([a-z][a-z0-9-]*)", _ATTRIBUTE.sub("", without_pseudo_elements)))
    return ids, classes, types


def _sheet_index(root: lxml.html.HtmlElement) -> dict[str, list[Rule]]:
    """The rules of the page's own style sheets that set a property able to hide text, indexed
    by the id ("#x"), class (".x") or tag their last compound requires."""
    index: dict[str, list[Rule]] = {}
    order = 0
    for style in root.iter("style"):
        sheet = _without_print_rules(_CSS_COMMENT.sub("", style.text_content()))
        for selectors, block, nested in _sheet_rules(sheet):
            values = css.declarations(block)
            if not values:
                continue
            may_hide = css.may_hide({name: value for name, (value, _) in values.items()})
            for text in selectors.split(","):
                text = text.strip().lower()
                if not text or text.startswith("@") or _DYNAMIC_PSEUDO.search(text):
                    continue
                selector = _selector(text)
                if selector is None:
                    continue
                order += 1
                tag, classes, element_id = selector[-1][1]
                key = f"#{element_id}" if element_id else (f".{min(classes)}" if classes else str(tag))
                conditional = nested or bool(_ATTRIBUTE.search(text) or _PSEUDO.search(text))
                index.setdefault(key, []).append(
                    Rule(selector, _specificity(text), order, values, may_hide, conditional)
                )
    return index


def _compound_matches(element: Any, compound: Compound) -> bool:
    if not isinstance(element.tag, str):
        return False
    tag, classes, element_id = compound
    if tag is not None and element.tag.lower() != tag:
        return False
    if classes and not classes <= frozenset(element.get("class", "").lower().split()):
        return False
    return element_id is None or element.get("id", "").strip().lower() == element_id


class Memo(dict[tuple[Any, Selector, int], bool]):
    steps = 0


def _matches(element: Any, selector: Selector, position: int, memo: Memo) -> bool:
    """Does `element` match `selector[: position + 1]`? Memoized: without it a long descendant
    chain on a deep tree backtracks exponentially (".x div div div ... p" at depth 30 took 39 s)."""
    key = (element, selector, position)
    found = memo.get(key)
    if found is None:
        memo.steps += 1
        if memo.steps > MAX_SELECTOR_STEPS:
            raise ParseError("too_large")  # fail closed: never a half-cleaned page
        found = _match(element, selector, position, memo)
        memo[key] = found
    return found


def _match(element: Any, selector: Selector, position: int, memo: Memo) -> bool:
    combinator, compound = selector[position]
    if not _compound_matches(element, compound):
        return False
    if position == 0:
        return True
    if combinator == ">":
        parent = element.getparent()
        return parent is not None and _matches(parent, selector, position - 1, memo)
    if combinator == "+":
        previous = element.getprevious()
        while previous is not None and not isinstance(previous.tag, str):
            previous = previous.getprevious()
        return previous is not None and _matches(previous, selector, position - 1, memo)
    if combinator == "~":
        return any(_matches(sibling, selector, position - 1, memo) for sibling in element.itersiblings(preceding=True))
    return any(_matches(ancestor, selector, position - 1, memo) for ancestor in element.iterancestors())


def _is_hidden(element: lxml.html.HtmlElement, index: dict[str, list[Rule]], memo: Memo) -> bool:
    attrib = element.attrib
    if "hidden" in attrib or attrib.get("aria-hidden", "").strip().lower() == "true":
        return True
    classes = attrib.get("class", "").lower().split()
    if HIDDEN_CLASSES.intersection(classes):
        return True
    inline = css.declarations(attrib.get("style", "")) if "style" in attrib else {}
    inline_may_hide = bool(inline) and css.may_hide({name: value for name, (value, _) in inline.items()})
    keys = [element.tag.lower(), *(f".{name}" for name in classes)]
    element_id = attrib.get("id", "").strip().lower()
    if element_id:
        keys.append(f"#{element_id}")
    candidates = [rule for key in keys for rule in index.get(key, ())]
    # Fast path: nothing here could hide the element.
    if not inline_may_hide and not any(
        rule.may_hide and _matches(element, rule.selector, len(rule.selector) - 1, memo) for rule in candidates
    ):
        return False
    matched = [rule for rule in candidates if _matches(element, rule.selector, len(rule.selector) - 1, memo)]
    if css.hides(_cascade(matched, inline)):
        return True
    certain = [rule for rule in matched if not rule.conditional]
    return len(certain) < len(matched) and css.hides(_cascade(certain, inline))


def _cascade(rules: list[Rule], inline: dict[str, tuple[str, bool]]) -> dict[str, str]:
    """Per property the value that wins: important, then inline, then specificity, then order."""
    winners: dict[str, tuple[tuple[bool, bool, tuple[int, int, int], int], str]] = {}
    for rule in rules:
        for name, (value, important) in rule.values.items():
            rank = (important, False, rule.specificity, rule.order)
            if name not in winners or rank > winners[name][0]:
                winners[name] = (rank, value)
    for name, (value, important) in inline.items():
        rank = (important, True, (0, 0, 0), 0)
        if name not in winners or rank > winners[name][0]:
            winners[name] = (rank, value)
    return {name: value for name, (_, value) in winners.items()}


def clean(root: lxml.html.HtmlElement) -> lxml.html.HtmlElement:
    """Remove in place everything a browser would not show; the text after a removed element
    (its tail) stays."""
    index = _sheet_index(root)
    memo = Memo()
    doomed = []
    for element in root.iter():
        if not isinstance(element.tag, str):
            doomed.append(element)  # comments and processing instructions the parser kept
        elif element.tag.lower() in DROP_TAGS or _is_hidden(element, index, memo):
            doomed.append(element)
    for element in doomed:
        if element is root:
            raise ParseError("empty_document")
        parent = element.getparent()
        if parent is None:
            continue
        if isinstance(element, lxml.html.HtmlElement):
            element.drop_tree()
        else:
            _remove_keeping_tail(element)
    return root


def _remove_keeping_tail(element: Any) -> None:
    parent = element.getparent()
    tail = element.tail or ""
    previous = element.getprevious()
    if previous is not None:
        previous.tail = (previous.tail or "") + tail
    else:
        parent.text = (parent.text or "") + tail
    parent.remove(element)


# --- tree to blocks -------------------------------------------------------------------------


def _tag(element: Any) -> str:
    return element.tag.lower() if isinstance(element.tag, str) else ""


def inline_text(element: Any) -> str:
    return squeeze("".join(_texts(element)))


def _texts(element: Any) -> Iterator[str]:
    """The text of an element, a space for every line break and between block children."""
    stack: list[tuple[Any, bool]] = [(element, False)]
    while stack:
        node, closing = stack.pop()
        if closing:
            if _tag(node) in BLOCK_TAGS or _tag(node) in ("td", "th", "br"):
                yield " "
            if node is not element and node.tail:
                yield node.tail
            continue
        if _tag(node) == "br":
            yield " "
        elif _tag(node) in BLOCK_TAGS:
            yield " "
        if node.text:
            yield node.text
        stack.append((node, True))
        stack.extend((child, False) for child in reversed(list(node)))


def blocks_from_tree(root: Any, builder: Builder) -> None:
    body = root.find(".//body") if _tag(root) == "html" else root
    _walk(body if body is not None else root, builder, 0)


def _walk(element: Any, builder: Builder, depth: int) -> None:
    tag = _tag(element)
    if depth > MAX_DEPTH:
        builder.add("paragraph", inline_text(element))
        return
    if tag in HEADINGS:
        builder.add("heading", inline_text(element), level=HEADINGS[tag])
    elif tag in ("ul", "ol", "menu"):
        builder.add("list", "\n".join(_list_lines(element, 0, depth)))
    elif tag == "table":
        rows = _table_rows(element)
        if not builder.table(rows):
            for cell in _cells(element):
                _mixed(cell, builder, depth + 1)
    elif tag == "pre":
        text = "".join(element.itertext())
        builder.add("paragraph", "\n".join(line.rstrip() for line in text.splitlines()).strip("\n"))
    elif tag == "hr":
        return
    else:
        _mixed(element, builder, depth)


def _mixed(element: Any, builder: Builder, depth: int) -> None:
    """An element holding both running text and block children: the text between the blocks
    becomes paragraphs, each block child is walked."""
    buffer: list[str] = [element.text or ""]

    def flush() -> None:
        builder.add("paragraph", squeeze("".join(buffer)))
        buffer.clear()

    for child in element:
        if _tag(child) in BLOCK_TAGS:
            flush()
            if _tag(child) == "li":
                builder.add("list", "\n".join(_item_lines(child, "-", 0, depth + 1)))
            else:
                _walk(child, builder, depth + 1)
        else:
            buffer.append(" " if _tag(child) == "br" else "")
            buffer.extend(_texts(child))
        buffer.append(child.tail or "")
    flush()


def _list_lines(element: Any, indent: int, depth: int) -> list[str]:
    ordered = _tag(element) == "ol"
    try:
        number = int(element.get("start", "1"))
    except ValueError:
        number = 1
    lines: list[str] = []
    for child in element:
        if _tag(child) == "li":
            lines.extend(_item_lines(child, f"{number}." if ordered else "-", indent, depth))
            number += 1
        elif _tag(child) in ("ul", "ol", "menu"):
            lines.extend(_list_lines(child, indent + 1, depth + 1))
        else:
            text = inline_text(child)
            if text:
                lines.append("  " * indent + text)
    return lines


def _item_lines(item: Any, label: str, indent: int, depth: int) -> list[str]:
    own: list[str] = [item.text or ""]
    nested: list[str] = []
    for child in item:
        if _tag(child) in ("ul", "ol", "menu") and depth < MAX_DEPTH:
            nested.extend(_list_lines(child, indent + 1, depth + 1))
        else:
            own.extend(_texts(child))
        own.append(child.tail or "")
    text = squeeze("".join(own))
    lines = [("  " * indent + f"{label} {text}").rstrip()] if text else []
    return lines + nested


def _own_rows(table: Any) -> Iterator[Any]:
    for child in table:
        if _tag(child) == "tr":
            yield child
        elif _tag(child) in ("thead", "tbody", "tfoot"):
            yield from (row for row in child if _tag(row) == "tr")


def _cells(table: Any) -> Iterator[Any]:
    for row in _own_rows(table):
        yield from (cell for cell in row if _tag(cell) in ("td", "th"))


def _span(cell: Any, name: str) -> int:
    try:
        return max(1, min(int(cell.get(name, "1")), MAX_SPAN))
    except ValueError:
        return 1


def _table_rows(table: Any) -> list[list[str]]:
    """Rows of cell texts; a cell spanning columns fills the first and leaves the rest empty,
    a cell spanning rows repeats its text below (so every row reads on its own)."""
    rows: list[list[str]] = []
    pending: dict[int, tuple[str, int]] = {}  # column -> (text, rows still to fill)
    for row in _own_rows(table):
        out: list[str] = []

        def fill() -> None:
            while len(out) in pending:
                text, left = pending[len(out)]
                out.append(text)
                if left > 1:
                    pending[len(out) - 1] = (text, left - 1)
                else:
                    del pending[len(out) - 1]

        for cell in row:
            if _tag(cell) not in ("td", "th"):
                continue
            fill()
            text = inline_text(cell)
            column = len(out)
            out.append(text)
            pad_span(out, _span(cell, "colspan"))
            if _span(cell, "rowspan") > 1:
                pending[column] = (text, _span(cell, "rowspan") - 1)
        fill()
        rows.append(out)
    return rows
