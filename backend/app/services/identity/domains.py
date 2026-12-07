"""E-mail address and domain rules for invites (SEC-041).

An address is allowed for an institution only when its domain equals one of
the institution's `allowed_email_domains` exactly; subdomains must be listed
on their own, there are no wildcards, and an empty list allows nothing.
Domains are compared in their lowercase ASCII (IDNA) form. Every function
here accepts any string and never raises anything but `ValueError`.
"""

from __future__ import annotations

import re

MAX_EMAIL_LENGTH = 254
MAX_DOMAIN_LENGTH = 253
MAX_DOMAINS = 20
_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_LOCAL_PART = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}")


def normalize_domain(raw: str) -> str:
    """Lowercase ASCII form of a domain name; ValueError if it is not a plain multi-label hostname."""
    value = raw.strip().lower().rstrip(".") if isinstance(raw, str) else ""
    if not value or len(value) > MAX_DOMAIN_LENGTH:
        raise ValueError("invalid domain")
    try:
        ascii_form = value.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("invalid domain") from exc
    labels = ascii_form.split(".")
    if len(ascii_form) > MAX_DOMAIN_LENGTH or len(labels) < 2:
        raise ValueError("invalid domain")
    if not all(_LABEL.fullmatch(label) for label in labels) or labels[-1].isdigit():
        raise ValueError("invalid domain")
    return ascii_form


def normalize_domains(raw: list[str]) -> list[str]:
    """Normalized, de-duplicated, sorted list; ValueError on any invalid entry or too many."""
    domains = sorted({normalize_domain(d) for d in raw})
    if len(domains) > MAX_DOMAINS:
        raise ValueError("too many domains")
    return domains


def normalize_email(raw: str) -> str:
    """`local@domain` with the domain normalized; ValueError for anything else.

    The local part keeps its case (the column is citext, so lookups ignore it)
    and is limited to the RFC 5322 dot-atom characters: no quoting, no
    whitespace, nothing that could break a mail header."""
    if not isinstance(raw, str) or len(raw) > MAX_EMAIL_LENGTH:
        raise ValueError("invalid email")
    local, sep, domain = raw.strip().rpartition("@")
    if not sep or not _LOCAL_PART.fullmatch(local) or local.startswith(".") or local.endswith(".") or ".." in local:
        raise ValueError("invalid email")
    address = f"{local}@{normalize_domain(domain)}"
    if len(address) > MAX_EMAIL_LENGTH:
        raise ValueError("invalid email")
    return address


def email_allowed(email: str, allowed_domains: list[str]) -> bool:
    """True only if the address is valid and its domain is exactly one of the allowed ones."""
    try:
        domain = normalize_email(email).rpartition("@")[2]
    except ValueError:
        return False
    allowed = set()
    for entry in allowed_domains:
        try:
            allowed.add(normalize_domain(entry))
        except ValueError:
            continue
    return domain in allowed
