"""A crawled page described for the crawler (see app.page); its text is read by `html` as usual."""

from __future__ import annotations

import datetime
import hashlib
import json
import re
from typing import Any

from app.errors import ParseError
from app.page import DATE_PLACES, MAX_LINK_CHARS, MAX_LINKS, MAX_PAGE_TITLE
from app.parsers import markup
from app.parsers.html import parse_html
from app.parsers.structure import decode, squeeze

MAX_JSON_CHARS = 200_000
MAX_JSON_NODES = 5_000
TEXT_SEARCH_CHARS = 20_000
MIN_YEAR, MAX_YEAR = 1990, 2099

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("ocak", "january", "jan", "oca"), ("\u015fubat", "february", "feb", "\u015fub"), ("mart", "march", "mar"),
            ("nisan", "april", "apr", "nis"), ("may\u0131s", "may"), ("haziran", "june", "jun", "haz"),
            ("temmuz", "july", "jul", "tem"), ("a\u011fustos", "august", "aug", "a\u011fu"),
            ("eyl\u00fcl", "september", "sep", "sept", "eyl"), ("ekim", "october", "oct", "eki"),
            ("kas\u0131m", "november", "nov", "kas"), ("aral\u0131k", "december", "dec", "ara"),
        ),
        1,
    )
    for name in names
}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE = re.compile(
    r"(?<![\d.])(?:"
    r"(?P<y1>(?:19|20)\d\d)-(?P<m1>\d\d)-(?P<d1>\d\d)"
    r"|(?P<d2>\d{1,2})[./](?P<m2>\d{1,2})[./](?P<y2>(?:19|20)\d\d)"
    rf"|(?P<d3>\d{{1,2}})\s{{1,3}}(?P<m3>{_MONTH})\.?,?\s{{1,3}}(?P<y3>(?:19|20)\d\d)"
    r")(?!\d)"
    rf"|\b(?P<m4>{_MONTH})\.?\s{{1,3}}(?P<d4>\d{{1,2}}),?\s{{1,3}}(?P<y4>(?:19|20)\d\d)(?!\d)"
)


def _lower(text: str) -> str:
    """Lower case by the Turkish rule for the capital letters month names use."""
    return text.replace("\u0130", "i").replace("I", "\u0131").lower()


def find_date(text: str) -> str | None:
    """The first calendar date in a text, as ISO; day before month where both are numbers."""
    for candidate in (_lower(text), text.lower()):
        for match in _DATE.finditer(candidate):
            for form in "1234":
                if match[f"y{form}"] is None:
                    continue
                month = match[f"m{form}"]
                number = _MONTHS[month] if month in _MONTHS else int(month)
                date = _valid(int(match[f"y{form}"]), number, int(match[f"d{form}"]))
                if date is not None:
                    return date
    return None


def _valid(year: int, month: int, day: int) -> str | None:
    if not MIN_YEAR <= year <= MAX_YEAR:
        return None
    try:
        return datetime.date(year, month, day).isoformat()
    except ValueError:
        return None


def _json_date(text: str) -> str | None:
    """The first `datePublished` of a JSON-LD block."""
    if len(text) > MAX_JSON_CHARS:
        return None
    try:
        root = json.loads(text)
    except (ValueError, RecursionError):
        return None
    queue: list[Any] = [root]
    for _ in range(MAX_JSON_NODES):
        if not queue:
            return None
        node = queue.pop(0)
        if isinstance(node, dict):
            value = node.get("datePublished")
            if isinstance(value, str) and (date := find_date(value[:40])):
                return date
            queue.extend(v for v in node.values() if isinstance(v, dict | list))
        elif isinstance(node, list):
            queue.extend(v for v in node if isinstance(v, dict | list))
    return None


def _structured_date(root: Any) -> str | None:
    for script in root.iter("script"):
        if (script.get("type") or "").strip().lower() == "application/ld+json" and (date := _json_date(script.text or "")):
            return date
    for element in root.iter("meta"):
        name = (element.get("property") or element.get("name") or element.get("itemprop") or "").strip().lower()
        if name in ("article:published_time", "datepublished", "og:published_time"):
            if date := find_date((element.get("content") or "")[:40]):
                return date
    for element in root.iter():
        if isinstance(element.tag, str) and (element.get("itemprop") or "").strip().lower() == "datepublished":
            if date := find_date((element.get("datetime") or element.get("content") or markup.inline_text(element))[:60]):
                return date
    return None


def _time_date(root: Any) -> str | None:
    for element in root.iter("time"):
        if date := find_date((element.get("datetime") or "")[:40]):
            return date
    return None


def _clean(text: str, limit: int) -> str:
    return squeeze(re.sub("[\x00-\x1f\x7f\ud800-\udfff]", " ", text))[:limit].strip()


def _title(root: Any) -> str:
    for element in root.iter("meta"):
        if (element.get("property") or "").strip().lower() == "og:title" and (title := _clean(element.get("content") or "", MAX_PAGE_TITLE)):
            return title
    for tag in ("title", "h1"):
        for element in root.iter(tag):
            if title := _clean("".join(element.itertext()), MAX_PAGE_TITLE):
                return title
    return ""


def _noindex(root: Any) -> bool:
    for element in root.iter("meta"):
        if (element.get("name") or "").strip().lower() in ("robots", "justbot"):
            if {"noindex", "none"} & {part.strip() for part in (element.get("content") or "").lower().split(",")}:
                return True
    return False


def _links(root: Any) -> list[str]:
    base = ""
    for element in root.iter("base"):
        base = (element.get("href") or "").strip()
        break
    found: dict[str, None] = {}
    for element in root.iter("a", "area"):
        href = (element.get("href") or "").strip()
        rel = (element.get("rel") or "").lower().split()
        if not href or href.startswith("#") or "nofollow" in rel or len(href) > MAX_LINK_CHARS:
            continue
        if not re.search("[\x00-\x1f\x7f\ud800-\udfff]", href):
            found[href] = None
            if len(found) >= MAX_LINKS - 1:
                break
    # The document's base comes first, as an absolute link of its own form: "base " cannot be one.
    if base and len(base) <= MAX_LINK_CHARS - 5 and not re.search("[\x00-\x1f\x7f\ud800-\udfff]", base):
        return ["base " + base, *found]
    return list(found)


def parse_page(data: bytes | bytearray) -> dict[str, Any]:
    root = markup.parse_document(decode(data))
    dates = {"structured": _structured_date(root), "time": _time_date(root)}
    page: dict[str, Any] = {
        "title": _title(root),
        "links": _links(root),
        "noindex": _noindex(root),
        "scripts": sum(1 for _ in root.iter("script")),
    }
    try:
        blocks = parse_html(data)["blocks"]
    except ParseError as error:
        if error.code != "empty_document":
            raise
        blocks = []
    text = "\n".join(f"{b['type']}|{b['text']}" for b in blocks)
    dates["text"] = find_date("\n".join(b["text"] for b in blocks)[:TEXT_SEARCH_CHARS])
    page["dates"] = {place: dates[place] for place in DATE_PLACES if dates[place] is not None}
    page["chars"] = sum(len(b["text"]) for b in blocks)
    page["sha256"] = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest() if page["chars"] else None
    return {"page": page}
