"""What the crawler needs to know about a page, besides its text (kind `page`, ING-070, ING-083).

`{"page": {"title", "links", "dates", "noindex", "scripts", "chars", "sha256"}}`: the links as they
are written (the worker resolves and checks them), the dates by where they were found, whether the
page asks not to be indexed, and the size and fingerprint of its main text, so a page whose markup
alone changed (a counter, a form token) counts as unchanged. `check_page` is the schema; the worker
checks the same rules again (backend/app/services/crawl/page.py).
"""

from __future__ import annotations

import re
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


def _text_ok(value: Any, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and not _UNPRINTABLE.search(value)


def _count_ok(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_COUNT


def check_page(document: Any) -> None:
    """Raise ValueError unless `document` is a valid page description."""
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
