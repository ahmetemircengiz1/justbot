# covers: SEC-090, SEC-091, SEC-093
"""Properties of secret keys: nothing a caller sends escapes as another error, and an address
list never admits an address outside it."""

from __future__ import annotations

import ipaddress

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.errors import ProblemError
from app.logging_setup import redact
from app.security.api_key_auth import bearer_key
from app.services.api_keys.keys import SecretKeys, well_formed
from app.services.api_keys.service import address_allowed, networks

KEYS = SecretKeys(b"k" * 32, live=False)
addresses = st.ip_addresses().map(str)


@given(st.text(max_size=80))
@example("sk_test_" + "é" * 36)
def test_any_text_is_looked_up_only_when_it_is_a_key(text) -> None:
    digest = KEYS.lookup_digest(text)
    assert (digest is not None) == (well_formed(text) and text.startswith("sk_test_"))
    found = bearer_key(f"Bearer {text}")
    assert found is None or found == text


@given(st.integers(0, 31), st.sampled_from("0Az"))
def test_a_changed_character_is_no_key(position, letter) -> None:
    key, prefix, digest = KEYS.new()
    assert KEYS.lookup_digest(key) == digest and key.startswith(prefix)
    assert SecretKeys(b"k" * 32, live=True).lookup_digest(key) is None
    assert key not in redact(f"refused {key}")
    at = 8 + position
    changed = key[:at] + letter + key[at + 1 :]
    assert changed == key or KEYS.lookup_digest(changed) is None


@given(st.lists(st.one_of(st.text(max_size=20), addresses), max_size=4))
def test_an_address_list_is_read_or_refused(values) -> None:
    try:
        found = networks(values)
    except ProblemError as error:
        assert error.status == 400
    else:
        assert all(n.prefixlen > 0 for n in found)


@given(st.ip_addresses(v=4), st.integers(1, 32), st.one_of(addresses, st.text(max_size=20), st.none()))
def test_only_an_address_inside_a_network_is_allowed(base, prefix, ip) -> None:
    network = ipaddress.ip_network(f"{base}/{prefix}", strict=False)
    try:
        expected = ipaddress.ip_address(ip) in network if ip else False
    except (ValueError, TypeError):
        expected = None  # a form a proxy may write, such as with a port
    allowed = address_allowed(ip, [network])
    if expected is not None and ":" not in (ip or ""):
        assert allowed == expected
    assert address_allowed(str(base), [network])
    assert address_allowed(f"::ffff:{base}", [network])


def test_an_unknown_address_is_in_no_list() -> None:
    [network] = networks(["10.0.0.0/8"])
    assert not address_allowed(None, [network]) and not address_allowed("", [network])
    assert address_allowed(None, [])
    with pytest.raises(ProblemError):
        networks([f"10.0.0.{n}" for n in range(21)])
