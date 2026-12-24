"""The sandbox's description of a crawled page, checked again here (the sandbox is not trusted).

The constants and rules repeat `parser/app/page.py`; `tests/test_property_parser_contract.py` keeps
the two in step. Also the one thing decided before the sandbox: the page's text encoding, since
the parser reads UTF-8 only and older Turkish sites serve windows-1254.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

PAGE_KEYS = frozenset({"title", "links", "dates", "noindex", "scripts", "chars", "sha256"})
DATE_PLACES = ("structured", "time", "text")
MAX_LINKS = 3000
MAX_LINK_CHARS = 2000
MAX_PAGE_TITLE = 300
MAX_COUNT = 50_000_000
ISO_DATE = re.compile(r"(?:19|20)[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")
_SHA256 = re.compile("[0-9a-f]{64}")
_UNPRINTABLE = re.compile("[\x00-\x1f\x7f\ud800-\udfff]")

SHELL_CHARS = 200  # less text than this on a page that runs scripts: built in the browser (ING-086)
_BASE = "base "

_CHARSETS = {
    "utf-8": "utf-8", "utf8": "utf-8", "us-ascii": "cp1252", "iso-8859-1": "cp1252", "latin1": "cp1252",
    "windows-1252": "cp1252", "iso-8859-9": "cp1254", "latin5": "cp1254", "windows-1254": "cp1254", "utf-16": "utf-16",
}
_HEADER_CHARSET = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9_-]{1,40})", re.IGNORECASE)
_META_CHARSET = re.compile(rb"<meta[^>]{0,200}?charset\s*=\s*[\"']?\s*([A-Za-z0-9_-]{1,40})", re.IGNORECASE)


@dataclass(frozen=True)
class PageInfo:
    title: str
    base: str | None
    links: tuple[str, ...]
    dates: dict[str, str]
    noindex: bool
    scripts: int
    chars: int
    sha256: str | None  # None: the page has no text

    @property
    def shell(self) -> bool:
        return self.scripts > 0 and self.chars < SHELL_CHARS


def _text_ok(value: Any, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and not _UNPRINTABLE.search(value)


def _count_ok(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_COUNT


def check_page(document: Any) -> PageInfo:
    """The page, or ValueError for anything but a valid description."""
    page = document.get("page") if isinstance(document, dict) and set(document) == {"page"} else None
    if not isinstance(page, dict) or set(page) != PAGE_KEYS:
        raise ValueError("page keys")
    if not _text_ok(page["title"], MAX_PAGE_TITLE):
        raise ValueError("page title")
    links = page["links"]
    if not isinstance(links, list) or len(links) > MAX_LINKS or not all(_text_ok(v, MAX_LINK_CHARS) for v in links):
        raise ValueError("page links")
    dates = page["dates"]
    if not isinstance(dates, dict) or not set(dates) <= set(DATE_PLACES):
        raise ValueError("page dates")
    if not all(isinstance(v, str) and ISO_DATE.fullmatch(v) for v in dates.values()):
        raise ValueError("page date")
    if not isinstance(page["noindex"], bool) or not _count_ok(page["scripts"]) or not _count_ok(page["chars"]):
        raise ValueError("page counts")
    if page["sha256"] is not None and not (isinstance(page["sha256"], str) and _SHA256.fullmatch(page["sha256"])):
        raise ValueError("page fingerprint")
    if (page["sha256"] is None) != (page["chars"] == 0):
        raise ValueError("page fingerprint")
    base = links[0][len(_BASE) :] if links and links[0].startswith(_BASE) else None
    if any(link.startswith(_BASE) for link in links[1:]):
        raise ValueError("page base")  # only the first entry names the base
    return PageInfo(
        title=page["title"],
        base=base,
        links=tuple(links if base is None else links[1:]),
        dates=dict(dates),
        noindex=page["noindex"],
        scripts=page["scripts"],
        chars=page["chars"],
        sha256=page["sha256"],
    )


def to_utf8(body: bytes, content_type: str) -> bytes:
    """The page as UTF-8, by its header's charset, its meta tag's, or what the bytes are. A byte
    that fits neither becomes a replacement character rather than losing the page."""
    named = _HEADER_CHARSET.search(content_type)
    name = named[1] if named else None
    if name is None and (meta := _META_CHARSET.search(body[:4096])):
        name = meta[1].decode("ascii")
    codec = _CHARSETS.get((name or "utf-8").lower(), "utf-8")
    for candidate in (codec, "utf-8", "cp1254"):
        try:
            return body.decode(candidate).replace("\x00", " ").encode("utf-8", "replace")
        except UnicodeError:
            continue
    return body.decode(codec, "replace").replace("\x00", " ").encode("utf-8", "replace")


_URL_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)[-/_.]?(0[1-9]|1[0-2])(?:[-/_.]?(0[1-9]|[12]\d|3[01]))?(?!\d)")


def url_date(path: str) -> str | None:
    """A date written in a URL's path (`/2026/08/10/`, `/duyuru-2026-08/`); without a day, the first."""
    for match in _URL_DATE.finditer(path):
        year, month, day = int(match[1]), int(match[2]), int(match[3] or 1)
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            continue
    return None


def published_at(page: PageInfo, path: str, now: datetime) -> datetime | None:
    """ING-070's order: structured data, `<time>`, the URL, the text. A date in the future is when
    something will happen, not when the page was published."""
    for value in (page.dates.get("structured"), page.dates.get("time"), url_date(path), page.dates.get("text")):
        if value is None:
            continue
        try:
            moment = datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=UTC)
        except ValueError:
            continue
        if moment <= now:
            return moment
    return None
