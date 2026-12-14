"""Server-side answer sanitizer and link allowlist (SEC-024, SEC-025).

What leaves the server is Markdown in a small grammar: bold and italic (`*`, `_`), lists, line
breaks, citation brackets (`[S1]`), masks (`[TELEFON]`) and links to allowed targets. Two stages:

1. `strip_markup` resolves the structure, as it will be shown: HTML comments and tags with an
   HTML/SVG/MathML element name are dropped ("<ad soyad>" is a placeholder and stays, as text);
   Markdown images are removed whole (an image URL is a data leak channel); a link keeps its
   target only when it is `https://` (lowercase, no user info, no port, an ASCII host) and is a
   provided source's URL, a contact link or on one of the institution's verified domains (the
   domain or a subdomain), any other link keeps only its text. Repeated until nothing changes.
   The answer verifier checks this text (leak, grounding, personal data), so what is dropped
   never joins text the checks saw apart.
2. Every other Markdown or HTML character is backslash-escaped (``\\ ` [ ] ( ) < > # ! | ~ = & : @``),
   and so is the dot after a "w" ("www.") or at a piece's start, so pieces sanitized one by one
   never form a link, an image, a reference definition, an autolink (`<...>`, and GFM's bare
   `https://`, `www.` and e-mail in renderers that read the source) or a heading when the
   client joins them; a line of only `-`, `*`, `_` (a rule or a setext underline) is escaped,
   and indentation is capped below a code block. Escaping only adds backslashes.

The client renderer is part of the contract (SEC-026): CommonMark with no autolink literals
(remark-gfm's, linkify), as those also link escaped text ("www\\.x.com") and bare domains.

Sanitizing is idempotent. The LLM's text is never used as a URL here: a link target is only
compared with known URLs and echoed in the text when it matches.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from urllib.parse import quote, urlsplit

_ESCAPED = set("\\`[]()<>#!|~=&:@")
# The dot after any "w": GFM links "www." after "_", "*", "(" too, and a stream may cut the
# piece inside "www" (a dot that begins a piece is escaped in `sanitize`).
_WWW_RE = re.compile(r"(?i)(w)\.")
_HTTPS_RE = re.compile(r"(?i)^https://")
# What closes a link written in prose rather than belongs to it: punctuation, emphasis marks,
# closing quotes and brackets ("**https://x/form**", "\u201chttps://x/form\u201d").
_URL_TRAIL = ".,;:!?*_~`'\u2019\u201d\u00bb\u203a)]}>"
_BLANK_TAIL_RE = re.compile(r"(?:^|(?<=\n))[ \t]+\Z")
# A "tel:" number stays only in the label: written as a target ("+902123835000") it would be
# read as a number of its own, which the grounding check matches only as a link.
_TEXT_TARGET_RE = re.compile(r"(?i)(?P<scheme>mailto:|http://)(?P<rest>[^\s()<>\[\]]{1,300})")
_MAX_INDENT = 3  # four spaces open a code block
_STRIP_PASSES = 8
_NO_STRUCTURE = str.maketrans({c: " " for c in "<>[]()"})
# HTML, SVG and MathML element names (WHATWG, obsolete ones included): a tag with one of these
# names is markup and dropped; any other "<word>" is a placeholder and shown as text.
HTML_ELEMENTS = frozenset(
    """a abbr acronym address animate animatemotion animatetransform applet area article aside
    audio b base basefont bdi bdo bgsound big blink blockquote body br button canvas caption center
    circle cite clippath code col colgroup data datalist dd defs del desc details dfn dialog dir div
    dl dt ellipse em embed fe feblend fecolormatrix feimage feturbulence fieldset figcaption figure
    filter font footer foreignobject form frame frameset g h1 h2 h3 h4 h5 h6 head header hgroup hr
    html i iframe image img input ins isindex kbd keygen label legend li line lineargradient link
    listing main map mark marquee mask math menu menuitem meta meter mi mn mo ms mtext multicol nav
    nextid nobr noembed noframes noscript object ol optgroup option output p param path pattern
    picture plaintext polygon polyline pre progress q radialgradient rb rect rp rt rtc ruby s samp
    script search section select set slot small source spacer span stop strike strong style sub
    summary sup svg switch symbol table tbody td template text textarea textpath tfoot th thead
    time title tr track tspan tt u ul use var video view wbr xmp""".split()
)
_ESCAPE_PAIR = r"\\[!-/:-@\[-`{-~]"
_IMAGE = r"!\[[^\]\n]{0,300}\](?:\([^)\n]{0,2000}\)|\[[^\]\n]{0,300}\])"
_TAG = r"</?(?P<tagname>[A-Za-z][A-Za-z0-9-]{0,40})(?:[ \t/][^<>\n]{0,1000})?>"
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
# Path, query and fragment may hold letters of any script ("/duyuru/s\u0131nav-takvimi"), never
# a blank, a control or a format character (checked in `_url_key`).
_URL_CHARS = r"A-Za-z0-9._~!$&'*+,;=:@%/\-\u0080-\U0010ffff"
_TARGET_RE = re.compile(rf"https://[A-Za-z0-9.\-]+(?:/[{_URL_CHARS}]*)?(?:\?[{_URL_CHARS}?]*)?(?:#[{_URL_CHARS}?]*)?")
_KEY_SAFE = "/!$&'*+,;=:@-._~?%"
_PERCENT_RE = re.compile(r"%[0-9a-fA-F]{2}")


@dataclass(frozen=True)
class LinkAllowlist:
    """The link targets an answer may keep, by comparison key. Each key maps to the URL as its
    source writes it, and that is what a kept link shows: never the model's spelling of it."""

    urls: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def of(cls, urls: Iterable[str | None]) -> LinkAllowlist:
        found: dict[str, str] = {}
        for url in urls:
            if not url:
                continue
            # A source's own URL may write its scheme in capitals; a target in the answer may not.
            url = _HTTPS_RE.sub("https://", url.strip())
            key = _url_key(url)
            if key is not None:
                found.setdefault(key, url)
        return cls(MappingProxyType(found))

    @classmethod
    def for_answer(cls, urls: Iterable[str | None], texts: Iterable[str | None]) -> LinkAllowlist:
        """An answer's allowlist: the sources' URLs and the https links written in the given
        texts (the contact text, the sources' own text)."""
        found = [u.rstrip(_URL_TRAIL) for text in texts for u in re.findall(r"https://[^\s<>()\[\]\"']+", text or "")]
        return cls.of([*urls, *found])

    def resolve(self, target: str) -> str | None:
        """The known URL `target` names, or None."""
        key = _url_key(target)
        return None if key is None else self.urls.get(key)

    def allows(self, target: str) -> bool:
        return self.resolve(target) is not None


def _url_key(url: str) -> str | None:
    """The URL as compared: None unless it is a plain `https://` URL with a valid ASCII host,
    no user info and no port. Mixed-case or blank-padded schemes, `javascript:`, `data:`,
    IDN look-alikes in Unicode form and backslashes are refused here."""
    # The pattern holds the scheme to "https://" and the host to letters, digits, dots and
    # hyphens: no user info, no port, no backslash.
    if not _TARGET_RE.fullmatch(url) or any(unicodedata.category(c)[0] in "CZ" for c in url):
        return None
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if not _HOST_RE.fullmatch(host):
        return None
    # Compared with only letters beyond ASCII percent-encoded and escapes in capitals:
    # "s\u0131nav" and "s%c4%b1nav" are one page, "a%3Fb" and "a?b" are not (nothing is decoded).
    key = f"https://{host}{_encoded(parts.path).rstrip('/')}"
    if parts.query:
        key += "?" + _encoded(parts.query)
    return key


def _encoded(part: str) -> str:
    return _PERCENT_RE.sub(lambda m: m.group().upper(), quote(part, safe=_KEY_SAFE))


def _escape(text: str) -> str:
    escaped = "".join("\\" + c if c in _ESCAPED else c for c in text)
    return _WWW_RE.sub(r"\1\\.", escaped)


def _strip_once(text: str, allow: LinkAllowlist | None) -> str:
    """One pass of `strip_markup`: HTML comments, HTML element tags and images dropped, a link
    off the allowlist unwrapped to its text, an allowed one rebuilt without its title."""
    text = _COMMENT_RE.sub("", text)
    out: list[str] = []
    last = 0
    for match in _TOKEN_RE.finditer(text):
        kind = match.lastgroup
        if kind == "tag" and match["tagname"].lower() not in HTML_ELEMENTS:
            continue  # "<ad soyad>" is a placeholder, not HTML: it stays, as text
        out.append(text[last : match.start()])
        last = match.end()
        if kind in ("escape", "citation"):
            out.append(match.group())
        elif kind == "link":
            label = _strip_once(match["text"], None)
            target = match["target"]
            known = allow.resolve(target) if allow is not None else None
            out.append(f"[{label}]({known})" if known is not None else _unlinked(label, target))
        # an image or an HTML tag: dropped
    out.append(text[last:])
    return "".join(out)


def _unlinked(label: str, target: str) -> str:
    """A link that may not stay a link, as text. An e-mail or http address is no link under
    SEC-025 but still the answer: it is shown after the label ("Write (oidb@uni.edu.tr)"), as
    text the checks read (masked if no source holds it). Any other target is dropped."""
    address = _TEXT_TARGET_RE.fullmatch(target)
    if address is None:
        return label
    shown = address["rest"] if address["scheme"].lower() == "mailto:" else target
    return label if shown in label else f"{label} ({shown})"


def strip_markup(text: str, allow: LinkAllowlist) -> str:
    """The text with its markup structure resolved, as it will be shown: HTML comments, HTML
    element tags and images dropped, links off the allowlist unwrapped to their text, repeated
    until nothing changes ("<<b>i>" leaves no "<i>"). The answer checks (leak, grounding,
    personal data) read this, so dropping markup never joins text they saw apart
    ("0532 <i>123</i>"). Past `_STRIP_PASSES`, every bracket and angle becomes a space: no
    structure is left, citations included (the grounding check then refuses it)."""
    for _ in range(_STRIP_PASSES):
        stripped = _strip_once(text, allow)
        if stripped == text:
            return text
        text = stripped
    return text.translate(_NO_STRUCTURE)


def _inline(text: str, allow: LinkAllowlist | None) -> str:
    """One line of stripped text: escape pairs, citations, masks and allowed links kept, every
    other special character escaped."""
    out: list[str] = []
    last = 0
    for match in _TOKEN_RE.finditer(text):
        kind = match.lastgroup
        if kind not in ("escape", "citation", "link"):
            continue  # a tag left in stripped text is no HTML element: escaped as text
        out.append(_escape(text[last : match.start()]))
        last = match.end()
        if kind == "link":
            # Checked again, never trusted from the first stage: text the line start changed
            # may be tokenized otherwise here.
            label = _inline(match["text"], None)
            known = allow.resolve(match["target"]) if allow is not None else None
            out.append(f"[{label}]({known})" if known is not None else label)
        else:
            out.append(match.group())
    out.append(_escape(text[last:]))
    return "".join(out)


def _line_start(line: str) -> str:
    """A line's start as Markdown reads it: indentation capped below a code block, and a line
    of only rule characters (a thematic break or a setext underline) escaped."""
    lead = len(line) - len(line.lstrip(" \t"))
    line = line[:lead].replace("\t", "    ") + line[lead:]  # only the indentation: the rest stays as checked
    body = line.lstrip(" ")
    indent = min(len(line) - len(body), _MAX_INDENT)
    if _RULE_LINE_RE.fullmatch(body.rstrip("\r")):
        body = "\\" + body
    return " " * indent + body


def sanitize(text: str, allow: LinkAllowlist) -> str:
    """The answer text, or a piece of it, in the allowed grammar: `strip_markup`, then every
    special character escaped. Escaping only adds backslashes, so the words are those the
    checks read."""
    text = strip_markup(text, allow)
    # A last line of only blanks is dropped: joined with the next piece's indentation it could
    # open a code block that neither piece's own cap sees.
    text = _BLANK_TAIL_RE.sub("", text)
    if text.startswith("."):
        text = "\\" + text
    return "\n".join(_inline(_line_start(line), allow) for line in text.split("\n"))


def kept_links(text: str) -> list[str]:
    """The link targets a sanitized text holds (for tests and audits)."""
    return [m["target"] for m in _TOKEN_RE.finditer(text) if m.lastgroup == "link"]


__all__ = ["HTML_ELEMENTS", "LinkAllowlist", "kept_links", "sanitize", "strip_markup"]
