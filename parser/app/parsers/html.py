"""HTML documents (ING-023).

The page is parsed with lxml, everything a browser would not show is removed
(`markup.clean`: hidden text never reaches the model), then trafilatura keeps
the main content and drops menus, footers, cookie banners and sidebars. Its
XML output (headings with their level, paragraphs, lists, tables) is mapped to
HTML tags and read with the same walker as Markdown. When trafilatura finds no
main content, or keeps less than a fifth of the visible text (an index page
made of link lists, which it takes for navigation), the whole cleaned page is
read: for an uploaded document, losing content is worse than keeping a menu.

trafilatura's table handling costs about the square of a row's width (with
column spans padded) for every row: a page whose tables would cost more than a
budget skips it and is read whole, in linear time.
"""

from __future__ import annotations

import warnings
from typing import Any

import lxml.html
from lxml import etree

from app.parsers import markup
from app.parsers.structure import Builder, decode

with warnings.catch_warnings():
    # urllib3, imported by trafilatura's downloader that is never used here, warns about SOCKS.
    warnings.simplefilter("ignore")
    import trafilatura

MIN_KEPT_SHARE = 0.2
# Sum over table rows of (cells, column spans counted) squared. 50 rows of 256 cells cost
# trafilatura 2.3 s; ordinary regulation tables are far below (1,000 rows x 10 columns: 100,000).
MAX_EXTRACTION_TABLE_COST = 2_000_000
TRAFILATURA_MAX_SPAN = 100  # trafilatura's own cap on colspan

# trafilatura XML element -> the HTML tag the walker understands
_TRAFILATURA_TAGS = {
    "p": "p", "list": "ul", "item": "li", "table": "table", "row": "tr", "cell": "td", "quote": "blockquote",
    "code": "pre", "lb": "br", "hi": "span", "ref": "span", "del": "span", "main": "div", "doc": "div",
    "comments": "div", "graphic": "span",
}


def parse_html(data: bytes | bytearray) -> dict[str, Any]:
    root = markup.clean(markup.parse_document(decode(data)))
    builder = Builder()
    main = None if _tables_too_costly(root) else _main_content(root)
    if main is not None and _visible_chars(main) < MIN_KEPT_SHARE * _visible_chars(root):
        main = None
    markup.blocks_from_tree(main if main is not None else root, builder)
    return builder.finish()


def _tables_too_costly(root: Any) -> bool:
    cost = 0
    for row in root.iter("tr"):
        width = 0
        for cell in row:
            if isinstance(cell.tag, str) and cell.tag.lower() in ("td", "th"):
                value = cell.get("colspan", "1")
                digits = value.strip()
                number = int(digits) if digits.isdecimal() and len(digits) <= 6 else 1
                width += min(max(number, 1), TRAFILATURA_MAX_SPAN)
        cost += width * width
        if cost > MAX_EXTRACTION_TABLE_COST:
            return True
    return False


def _visible_chars(root: Any) -> int:
    return sum(not char.isspace() for char in markup.inline_text(root))


def _main_content(root: Any) -> Any:
    """The main content as an HTML tree, or None when trafilatura finds none."""
    try:
        extracted = trafilatura.extract(
            lxml.html.tostring(root, encoding="unicode"),
            output_format="xml",
            include_tables=True,
            include_comments=False,
            include_links=False,
            include_images=False,
            include_formatting=False,
            favor_recall=True,
            deduplicate=False,
            with_metadata=False,
        )
    except (RecursionError, ValueError, etree.LxmlError):
        return None
    if not extracted:
        return None
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        tree = etree.fromstring(extracted.encode("utf-8"), parser=parser)
    except etree.XMLSyntaxError:
        return None
    return _as_html(tree)


def _as_html(element: Any) -> Any:
    """trafilatura's XML with HTML tag names, so the walker reads it like a page."""
    for node in element.iter():
        if not isinstance(node.tag, str):
            continue
        name = etree.QName(node).localname
        if name == "head":
            rend = (node.get("rend") or "h2").lower()
            node.tag = rend if rend in markup.HEADINGS else "h2"
        elif name == "list":
            node.tag = "ol" if (node.get("rend") or "").lower() == "ol" else "ul"
        else:
            node.tag = _TRAFILATURA_TAGS.get(name, "span")
        for key in list(node.attrib):
            if key not in ("rend",):
                del node.attrib[key]
    return element
