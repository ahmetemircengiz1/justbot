"""Which URLs a crawl reads (ING-081, ING-082, ING-085) and what `robots.txt` allows (ING-083).

Pure functions over text a website sent: every pattern is matched in linear time, with no regular
expression built from it.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode

import httpx

from app.services.crawl.guard import FetchBlocked, check_url, fold_dotted_capital_i

ROBOT = "justbot"
MAX_PATTERNS = 50
MAX_PATTERN_CHARS = 200
MAX_ROBOTS_CHARS = 500_000
MAX_RULES = 2000
MAX_SITEMAP_URLS = 5000
MAX_DELAY = 30.0
MAX_URL = 2000
FILE_SUFFIXES = {".pdf": "pdf", ".docx": "docx"}
# Never pages: not worth a request each.
_SKIPPED = frozenset(
    "jpg jpeg png gif svg webp ico bmp tif tiff css js mjs json xml rss atom woff woff2 ttf eot mp3 mp4 avi mov wmv webm mkv "
    "zip rar 7z gz tar exe dmg apk iso doc xls xlsx ppt pptx odt ods odp rtf csv ics vcf txt".split()
)
_TRACKING = re.compile(r"(?:utm_[a-z]+|fbclid|gclid|yclid|msclkid|_ga|phpsessid|jsessionid|sid)", re.IGNORECASE)
_LOC = re.compile(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<>\s\]]{1,2000})\s*(?:\]\]>)?\s*</loc>", re.IGNORECASE)


def wildcard(pattern: str, value: str, *, anchored: bool) -> bool:
    """`*` matches any run of characters; the rest is literal. `anchored`: to the end as well."""
    first, *rest = pattern.split("*")
    if not value.startswith(first):
        return False
    position = len(first)
    if not rest:
        return not anchored or position == len(value)
    *middle, last = rest
    for piece in middle:
        found = value.find(piece, position)
        if found < 0:
            return False
        position = found + len(piece)
    if anchored:
        return len(value) - len(last) >= position and value.endswith(last)
    return value.find(last, position) >= 0


def clean_patterns(values: Sequence[str]) -> list[str] | None:
    """Path patterns as they are kept, or None when one is not a path pattern."""
    out: list[str] = []
    for value in values:
        value = value.strip()
        if not value.startswith("/") or len(value) > MAX_PATTERN_CHARS or re.search(r"[\x00-\x20\x7f#\\]", value):
            return None
        value = re.sub(r"\*{2,}", "*", value)
        if value not in out:
            out.append(value)
    return out if len(out) <= MAX_PATTERNS else None


def normalize_url(value: str, domain: str, base: str | None = None) -> str | None:
    """A link's one form: absolute, inside the domain, without fragment, default port or tracking
    parameters. None for what the crawler never requests."""
    value = value.strip()
    try:
        if base is not None:
            value = str(httpx.URL(base).join(fold_dotted_capital_i(value)))
        url = check_url(value, domain)
        if url.port is not None and url.port == {"http": 80, "https": 443}[url.scheme]:
            url = url.copy_with(port=None)
        if url.query:
            kept = [(k, v) for k, v in parse_qsl(url.query.decode("ascii", "replace"), keep_blank_values=True) if not _TRACKING.fullmatch(k)]
            url = url.copy_with(query=urlencode(kept).encode() if kept else None)
        out = str(check_url(str(url), domain))
        return out if len(out) <= MAX_URL else None  # what a page row holds
    except (FetchBlocked, httpx.InvalidURL, UnicodeError, ValueError):
        return None


def _suffix(path: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    return name[name.rfind(".") :] if "." in name else ""


def file_kind(url: str) -> str | None:
    """`pdf` or `docx` for a link to a document, by its path."""
    return FILE_SUFFIXES.get(_suffix(httpx.URL(url).path))


@dataclass(frozen=True)
class Scope:
    domain: str
    hosts: frozenset[str]  # the start URLs' own; other subdomains are other sites
    include: tuple[str, ...]
    exclude: tuple[str, ...]

    @classmethod
    def build(cls, domain: str, start_urls: Iterable[str], include: Iterable[str], exclude: Iterable[str]) -> Scope:
        hosts: set[str] = set()
        for url in start_urls:
            host = httpx.URL(url).raw_host.decode("ascii")
            bare = host.removeprefix("www.")
            hosts |= {host, bare, "www." + bare}
        return cls(domain, frozenset(hosts), tuple(include), tuple(exclude))

    def follows(self, url: str) -> bool:
        """Whether a URL may be requested at all: of these sites and not excluded, or a document
        anywhere in the domain (universities keep files on a host of their own)."""
        parsed = httpx.URL(url)
        path = parsed.raw_path.decode("ascii")
        if any(wildcard(p, path, anchored=True) or wildcard(p, parsed.path, anchored=True) for p in self.exclude):
            return False
        if file_kind(url) is not None:
            return True
        return parsed.raw_host.decode("ascii") in self.hosts and _suffix(parsed.path)[1:] not in _SKIPPED

    def keeps(self, url: str) -> bool:
        """Whether its content is taken; a page followed but not kept is read for its links."""
        if not self.follows(url):
            return False
        if not self.include or file_kind(url) is not None:
            return True
        parsed = httpx.URL(url)
        path = parsed.raw_path.decode("ascii")
        return any(wildcard(p, path, anchored=True) or wildcard(p, parsed.path, anchored=True) for p in self.include)


# --- robots.txt and sitemaps -----------------------------------------------------------------


@dataclass(frozen=True)
class Robots:
    rules: tuple[tuple[bool, str], ...] = ()  # (allow, pattern)
    delay: float | None = None
    sitemaps: tuple[str, ...] = field(default=())

    def allows(self, path: str) -> bool:
        """RFC 9309: the longest matching rule decides, allow on a tie."""
        best, allowed = -1, True
        for allow, pattern in self.rules:
            anchored = pattern.endswith("$")
            body = pattern[:-1] if anchored else pattern
            if len(pattern) < best or not wildcard(body, path, anchored=anchored):
                continue
            if len(pattern) > best or allow:
                best, allowed = len(pattern), allow
        return allowed


NOTHING_ALLOWED = Robots(rules=((False, "/"),))


def parse_robots(text: str) -> Robots:
    """The rules for `justbot`: its own groups when there are any, else those for `*`."""
    groups: dict[str, tuple[list[tuple[bool, str]], list[float]]] = {}
    agents: list[str] = []
    sitemaps: list[str] = []
    open_group = False
    for line in text.removeprefix("\ufeff")[:MAX_ROBOTS_CHARS].splitlines():
        name, separator, value = line.split("#", 1)[0].partition(":")
        name, value = name.strip().lower(), value.strip()
        if not separator:
            continue
        if name == "sitemap":
            if value and len(sitemaps) < 20:
                sitemaps.append(value)
        elif name == "user-agent":
            if not open_group:
                agents = []
            open_group = True
            agent = value.lower().split("/", 1)[0]
            agents.append(agent)
            groups.setdefault(agent, ([], []))
        elif name in ("allow", "disallow", "crawl-delay"):
            open_group = False
            for agent in agents:
                rules, delays = groups[agent]
                if name == "crawl-delay":
                    try:
                        delays.append(min(max(float(value), 0.0), MAX_DELAY))
                    except ValueError:
                        continue
                elif value and len(rules) < MAX_RULES:
                    rules.append((name == "allow", value[:MAX_LINE]))
    rules, delays = groups.get(ROBOT) or groups.get("*") or ([], [])
    delay = delays[0] if delays and delays[0] == delays[0] else None  # not NaN
    return Robots(tuple(rules), delay, tuple(sitemaps))


MAX_LINE = 2000


def sitemap_urls(text: str) -> tuple[bool, list[str]]:
    """(whether it is an index of sitemaps, its URLs). Read by pattern, not by an XML parser: no
    entities, no external references."""
    found = [html.unescape(match[1]) for _, match in zip(range(MAX_SITEMAP_URLS), _LOC.finditer(text), strict=False)]
    return "<sitemapindex" in text[:2000].lower(), found
