"""Validation of the fields an editor sets on a widget (SEC-092, SEC-100, API-051, SEC-060).

Every value is checked and stored in one canonical form, because the stored form is what the
session gate compares byte for byte (an embedding page's origin) and what the hosted page
writes into its `frame-ancestors` header: an origin is `scheme://host[:port]` with a lower-case
host, no default port, no path, query, fragment, credentials or wildcard. Only https, except
`http://localhost` and `http://127.0.0.1` where the environment allows local origins.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.errors import ProblemError
from app.models.widget import MAX_ALLOWED_ORIGINS

MAX_ORIGIN_LEN = 255
MAX_PRIVACY_URL_LEN = 500
POSITIONS = ("right", "left")
LANGUAGES = ("tr", "en")
DEFAULT_THEME = {"primary_color": "#1F4E79", "position": "right", "default_language": "tr"}
MIN_CONTRAST = 4.5  # WCAG 2.1 AA, normal text
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
# A DNS name: dot-separated labels of letters, digits and inner dashes (IDNs arrive as punycode).
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _host_ok(host: str) -> bool:
    if not host or len(host) > 253:
        return False
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        pass
    labels = host.split(".")
    return all(_LABEL.fullmatch(label) for label in labels)


def canonical_origin(value: str, *, allow_local_http: bool, allow_any_http: bool = False) -> str:
    """The canonical form of one embedding origin; 400 for anything that is not an origin.
    `allow_any_http` is for the platform's own chat origin outside production only, which
    may be served over http on any host (settings refuse that in production)."""
    if not isinstance(value, str) or not value or len(value) > MAX_ORIGIN_LEN or not value.isascii():
        raise _invalid()
    if any(c.isspace() or c in "*\\" for c in value):
        raise _invalid()
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError):
        raise _invalid() from None
    # raw_host keeps an IDN as its punycode form (url.host decodes it to Unicode).
    scheme, host = url.scheme, url.raw_host.decode("ascii").lower()
    if url.userinfo or url.query or url.fragment or url.raw_path not in (b"", b"/") or value.endswith("/"):
        raise _invalid()
    if not _host_ok(host):
        raise _invalid()
    if scheme == "https":
        pass
    elif scheme == "http" and (allow_any_http or (allow_local_http and host in _LOCAL_HOSTS)):
        pass
    else:
        raise _invalid()
    shown_host = f"[{host}]" if ":" in host else host
    port = f":{url.port}" if url.port is not None else ""
    return f"{scheme}://{shown_host}{port}"


def origin_of_page(value: str) -> str:
    """The origin part of a page address as the chat page reports it: `ancestorOrigins` gives
    a bare origin, `document.referrer` a URL with a path (`https://uni.edu/` at least). Only the
    scheme, host and port are kept; a URL carrying credentials or anything unparseable gives
    the value unchanged, so `canonical_origin` refuses it."""
    if not isinstance(value, str) or not value.isascii() or any(c.isspace() or c in "*\\" for c in value):
        return value
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError):
        return value
    if url.userinfo or not url.raw_host:
        return value
    host = url.raw_host.decode("ascii")
    shown_host = f"[{host}]" if ":" in host else host
    port = f":{url.port}" if url.port is not None else ""
    return f"{url.scheme}://{shown_host}{port}"


def canonical_origins(values: list[str], *, allow_local_http: bool) -> list[str]:
    if len(values) > MAX_ALLOWED_ORIGINS:
        raise _invalid()
    out = [canonical_origin(v, allow_local_http=allow_local_http) for v in values]
    # An embedding site is named in the page's CSP frame-ancestors (SEC-100), whose host grammar
    # has no IPv6 literal: such a site could never frame the widget, so it is refused here.
    if any("[" in origin for origin in out):
        raise _invalid()
    if len(set(out)) != len(out):
        raise _invalid()
    return out


def privacy_url(value: str) -> str:
    """The institution's privacy notice link (SEC-131): https, no credentials; '' for none."""
    if value == "":
        return ""
    if len(value) > MAX_PRIVACY_URL_LEN or not value.isascii() or any(c.isspace() or c == "\\" for c in value):
        raise _invalid()
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError):
        raise _invalid() from None
    if url.scheme != "https" or url.userinfo or not _host_ok(url.raw_host.decode("ascii").lower()):
        raise _invalid()
    return str(url)


def _luminance(color: str) -> float:
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


ON_PRIMARY = "#FFFFFF"


@dataclass(frozen=True)
class Theme:
    primary_color: str = DEFAULT_THEME["primary_color"]
    position: str = DEFAULT_THEME["position"]
    default_language: str = DEFAULT_THEME["default_language"]

    @classmethod
    def checked(cls, primary_color: str, position: str, default_language: str) -> Theme:
        """400 for a color without AA contrast against white (API-051): the hosted page draws
        white text on it (buttons, the user's bubbles) and uses it as text on a white page
        (links, badges), so both uses need it. Testing against black as well would make the
        check vacuous: every color reaches 4.5:1 against one of the two."""
        if not _COLOR.fullmatch(primary_color) or position not in POSITIONS or default_language not in LANGUAGES:
            raise _invalid()
        color = primary_color.upper()
        if contrast(color, ON_PRIMARY) < MIN_CONTRAST:
            raise _invalid()
        return cls(color, position, default_language)

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Theme:
        """Tolerant: a stored value this module would refuse reads as the default."""
        try:
            return cls.checked(
                raw.get("primary_color", cls.primary_color),
                raw.get("position", cls.position),
                raw.get("default_language", cls.default_language),
            )
        except (ProblemError, TypeError, AttributeError):
            return cls()

    def to_json(self) -> dict[str, str]:
        return {"primary_color": self.primary_color, "position": self.position, "default_language": self.default_language}


@dataclass(frozen=True)
class UsageLimit:
    """A widget's own question allowance (SEC-060); None leaves the platform default. Read by
    the allowance under the same keys as a bot's settings, so the platform caps apply."""

    question_allowance: int | None = None
    question_window_hours: int | None = None

    @classmethod
    def checked(cls, allowance: int | None, hours: int | None, *, max_allowance: int, max_hours: int) -> UsageLimit:
        for value, top in ((allowance, max_allowance), (hours, max_hours)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= top):
                raise _invalid()
        return cls(allowance, hours)

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> UsageLimit:
        def positive(v: Any) -> int | None:
            return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else None

        return cls(positive(raw.get("question_allowance")), positive(raw.get("question_window_hours")))

    def to_json(self) -> dict[str, int]:
        out = {}
        if self.question_allowance is not None:
            out["question_allowance"] = self.question_allowance
        if self.question_window_hours is not None:
            out["question_window_hours"] = self.question_window_hours
        return out
