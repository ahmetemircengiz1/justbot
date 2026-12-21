"""What the crawler may connect to (SEC-081, ING-081): names, URLs and addresses.

Everything here is pure, so it can be tested over any input. The fetcher applies it to every
request and every redirect hop: the URL must be http(s) on 80/443 with a host inside the verified
domain, every address the host resolves to must be public, and the connection goes to one of those
checked addresses, not to the name.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from urllib.parse import urlsplit, urlunsplit

import httpx

MAX_URL_CHARS = 2000
PORTS = {"http": 80, "https": 443}

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# At least two labels and a last one that is not a number: no IP address in any notation
# (127.0.0.1, 2130706433, 0177.0.0.1, 0x7f.1) is a name.
_HOSTNAME = re.compile(rf"(?:{_LABEL}\.)+(?=[a-z])(?!0x[0-9a-f]*$){_LABEL}")
# Names that never belong to the public internet, whatever a resolver answers.
_LOCAL_SUFFIXES = (
    "localhost", "local", "internal", "intranet", "lan", "home", "corp", "private", "localdomain", "arpa",
    "test", "example", "invalid", "onion",
)

Address = ipaddress.IPv4Address | ipaddress.IPv6Address

_BLOCKED = tuple(
    ipaddress.ip_network(net)
    for net in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
        "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
        "224.0.0.0/4", "240.0.0.0/4",
        # IPv6: loopback, unspecified, unique local, link and site local, multicast, documentation,
        # and every form that carries an IPv4 address inside (mapped, compatible, NAT64, Teredo, 6to4).
        "::/96", "::ffff:0:0/96", "::ffff:0:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48", "100::/64", "2001::/23",
        "2001:db8::/32", "2002::/16", "3fff::/20", "5f00::/16", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8",
    )
)


class FetchBlocked(Exception):
    """The target is not allowed; `reason` is a short code for logs, never shown with the URL."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _dotted_capital_i(host: str) -> str:
    """The dotted capital I as a plain "i", as the panel sends it: Python lower-cases it to "i"
    plus a combining dot, which IDNA would turn into another (punycode) name."""
    return host.replace("\u0130", "i")


def fold_dotted_capital_i(value: str) -> str:
    """A URL or link with any dotted capital I in its host read as a plain "i". Called before
    httpx parses or joins it: httpx would encode the host to another punycode name first. The
    path is left alone (its case is the site's)."""
    if "\u0130" not in value:
        return value
    parts = urlsplit(value)
    if "\u0130" not in parts.netloc:
        return value
    return urlunsplit(parts._replace(netloc=_dotted_capital_i(parts.netloc)))


def normalize_hostname(value: str) -> str | None:
    """The DNS form of a public host name (lower case, IDNA), or None when it is not one: an
    address, a single label, a local name, anything with a scheme, port, path or user part."""
    value = _dotted_capital_i(value.strip().rstrip("."))
    if "\u0307" in value.lower():
        return None
    if not value or len(value) > 253 or re.search(r"[\s/\\:@?#%\[\]_*]", value):
        return None
    try:
        host = httpx.URL(scheme="https", host=value).raw_host.decode("ascii").lower()
    except (httpx.InvalidURL, UnicodeError, ValueError):
        return None
    if len(host) > 253 or not _HOSTNAME.fullmatch(host) or host.rsplit(".", 1)[-1] in _LOCAL_SUFFIXES:
        return None
    return host


def covers(domain: str, host: str) -> bool:
    """Whether a host is the domain itself or one of its subdomains (ING-081)."""
    return host == domain or host.endswith("." + domain)


def check_url(value: str, domain: str) -> httpx.URL:
    """The URL to request, without its fragment; `FetchBlocked` when the policy refuses it."""
    if len(value) > MAX_URL_CHARS or any(ord(c) < 0x21 or ord(c) == 0x7F for c in value) or "\\" in value:
        raise FetchBlocked("url")
    try:
        url = httpx.URL(fold_dotted_capital_i(value))
        host = url.raw_host.decode("ascii").lower()
        port = url.port
    except (httpx.InvalidURL, UnicodeError, ValueError):
        raise FetchBlocked("url") from None
    if url.scheme not in PORTS:
        raise FetchBlocked("scheme")
    if url.userinfo:
        raise FetchBlocked("userinfo")
    if port not in (None, *PORTS.values()):
        raise FetchBlocked("port")
    if normalize_hostname(host) != host:
        raise FetchBlocked("host")
    if not covers(domain, host):
        raise FetchBlocked("domain")
    return url.copy_with(fragment=None)


def address_public(address: Address) -> bool:
    if any(address.version == net.version and address in net for net in _BLOCKED):
        return False
    return address.is_global and not address.is_multicast


def check_addresses(values: Iterable[str]) -> list[Address]:
    """Every resolved address, IPv4 first. One that is not public refuses them all: a name that
    also points inside is not a public site."""
    found: list[Address] = []
    for value in values:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            raise FetchBlocked("address") from None
        if not address_public(address):
            raise FetchBlocked("address")
        if address not in found:
            found.append(address)
    if not found:
        raise FetchBlocked("address")
    return sorted(found, key=lambda a: a.version)
