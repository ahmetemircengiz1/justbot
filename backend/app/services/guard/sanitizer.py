"""Server-side answer sanitizer and link allowlist (SEC-024, SEC-025).

What leaves the server is Markdown in a small grammar: bold and italic (`*`, `_`), lists, line
breaks, citation brackets (`[S1]`) and links to allowed targets. Everything else reads as plain
text in any CommonMark renderer:

- raw HTML tags and comments are dropped; Markdown images are removed whole (an image URL is a
  data leak channel);
- a link is kept only when its target is `https://` (lowercase, no user info, no port, an ASCII
  host) and is either a provided source's URL or on one of the institution's verified domains
  (the domain or a subdomain). Any other link keeps only its text;
- every other Markdown or HTML character is backslash-escaped (``\\ ` [ ] ( ) < > # ! | ~ = & : @``),
  and so is the dot after a "w" ("www.") or at a piece's start, so pieces sanitized one by one never form a link, an image, a
  reference definition, an autolink (`<...>`, GFM's bare `https://`, `www.` and e-mail) or a
  heading when the client joins them; a line of only `-`, `*`, `_` (a rule or a setext
  underline) is escaped, and indentation is capped below a code block. Every piece is read as
  if it began a line: escaping more is never less safe.

A bare domain without "www." ("uni.edu.tr") stays text here; the client renderer must not
linkify it (SEC-026).

Sanitizing is idempotent: an escaped pair stays as it is and an allowed link is rebuilt the same.
The LLM's text is never used as a URL here: a link target is only compared with known URLs and
echoed in the text when it matches.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

_ESCAPED = set("\\`[]()<>#!|~=&:@")
# The dot after any "w": GFM links "www." after "_", "*", "(" too, and a stream may cut the
# piece inside "www" (a dot that begins a piece is escaped in `sanitize`).
_WWW_RE = re.compile(r"(?i)(w)\.")
_MAX_INDENT = 3  # four spaces open a code block
_ESCAPE_PAIR = r"\\[!-/:-@\[-`{-~]"
_IMAGE = r"!\[[^\]\n]{0,300}\](?:\([^)\n]{0,2000}\)|\[[^\]\n]{0,300}\])"
_TAG = r"</?[A-Za-z][A-Za-z0-9-]{0,40}(?:[ \t/][^<>\n]{0,1000})?>"
_LINK = r"\[(?P<text>[^\[\]\n]{1,300})\]\([ \t]*<?(?P<target>[^\s()<>]{1,2000})>?(?:[ \t]+\"[^\"\n]{0,300}\")?[ \t]*\)"
# A citation ("[S1]", "[S1, S2]") or a mask ("[TELEFON]"): bracketed text with no target, which
# no renderer makes a link, as no reference definition can stand (":" is escaped).
_CITATION = r"\[S[0-9]{1,3}(?:[ \t]*[,;\-\u2013][ \t]*S[0-9]{1,3})*\]|\[[A-Z][A-Z_]{1,30}\]"
_TOKEN_RE = re.compile(
    rf"(?P<escape>{_ESCAPE_PAIR})|(?P<image>{_IMAGE})|(?P<tag>{_TAG})|(?P<link>{_LINK})|(?P<citation>{_CITATION})"
)
_COMMENT_RE = re.compile(r"<!--.{0,5000}?-->", re.DOTALL)
_RULE_LINE_RE = re.compile(r"([-*_])(?:[ \t]*\1)*[ \t]*")
_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
# A target is echoed into the text: only characters that cannot end or escape the link.
_TARGET_RE = re.compile(r"https://[A-Za-z0-9.\-]+(?:/[A-Za-z0-9._~!$&'*+,;=:@%/\-]*)?(?:\?[A-Za-z0-9._~!$&'*+,;=:@%/?\-]*)?(?:#[A-Za-z0-9._~!$&'*+,;=:@%/?\-]*)?")


@dataclass(frozen=True)
class LinkAllowlist:
    """The link targets an answer may keep: the sources' URLs and the institution's verified
    domains (lowercase ASCII)."""

    urls: frozenset[str] = frozenset()
    domains: frozenset[str] = frozenset()

    @classmethod
    def of(cls, urls: Iterable[str | None], domains: Iterable[str] = ()) -> LinkAllowlist:
        keys = {key for url in urls if url and (key := _url_key(url)) is not None}
        return cls(frozenset(keys), frozenset(d.strip().lower().rstrip(".") for d in domains if d.strip()))

    def allows(self, target: str) -> bool:
        key = _url_key(target)
        if key is None:
            return False
        host = urlsplit(key).hostname or ""
        return key in self.urls or any(host == d or host.endswith("." + d) for d in self.domains)


def _url_key(url: str) -> str | None:
    """The URL as compared: None unless it is a plain `https://` URL with a valid ASCII host,
    no user info and no port. Mixed-case or blank-padded schemes, `javascript:`, `data:`,
    IDN look-alikes in Unicode form and backslashes are refused here."""
    # The pattern holds the scheme to "https://" and the host to letters, digits, dots and
    # hyphens: no user info, no port, no backslash, no percent-escape.
    if not _TARGET_RE.fullmatch(url):
        return None
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if not _HOST_RE.fullmatch(host):
        return None
    path = parts.path.rstrip("/")
    key = f"https://{host}{path}"
    if parts.query:
        key += "?" + parts.query
    return key


def _escape(text: str) -> str:
    escaped = "".join("\\" + c if c in _ESCAPED else c for c in text)
    return _WWW_RE.sub(r"\1\\.", escaped)


def _inline(text: str, allow: LinkAllowlist | None) -> str:
    """One line: tokens kept, dropped or rebuilt, every other special character escaped.
    `allow` None: no link is kept (the text of a link)."""
    out: list[str] = []
    last = 0
    for match in _TOKEN_RE.finditer(text):
        out.append(_escape(text[last : match.start()]))
        last = match.end()
        kind = match.lastgroup
        if kind in ("escape", "citation"):
            out.append(match.group())
        elif kind == "link":
            label = _inline(match["text"], None)
            target = match["target"]
            if allow is not None and allow.allows(target):
                out.append(f"[{label}]({target})")
            else:
                out.append(label)
        # an image or a raw HTML tag: dropped
    out.append(_escape(text[last:]))
    return "".join(out)


def _line_start(line: str) -> str:
    """A line's start as Markdown reads it: indentation capped below a code block, and a line
    of only rule characters (a thematic break or a setext underline) escaped."""
    line = line.replace("\t", "    ")
    body = line.lstrip(" ")
    indent = min(len(line) - len(body), _MAX_INDENT)
    if _RULE_LINE_RE.fullmatch(body.rstrip("\r")):
        body = "\\" + body
    return " " * indent + body


def sanitize(text: str, allow: LinkAllowlist) -> str:
    """The answer text, or a piece of it, in the allowed grammar."""
    text = _COMMENT_RE.sub("", text)
    if text.startswith("."):
        text = "\\" + text
    return "\n".join(_inline(_line_start(line), allow) for line in text.split("\n"))


def kept_links(text: str) -> list[str]:
    """The link targets a sanitized text holds (for tests and audits)."""
    return [m["target"] for m in _TOKEN_RE.finditer(text) if m.lastgroup == "link"]


__all__ = ["LinkAllowlist", "kept_links", "sanitize"]
