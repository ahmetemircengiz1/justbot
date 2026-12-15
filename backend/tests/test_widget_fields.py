# covers: SEC-090, SEC-092, API-051, SEC-060
"""Publishable keys and widget field validation (units)."""

from __future__ import annotations

import pytest

from app.errors import ProblemError
from app.services.widgets.fields import (
    ON_PRIMARY,
    Theme,
    UsageLimit,
    canonical_origin,
    canonical_origins,
    contrast,
    privacy_url,
)
from app.services.widgets.keys import PublishableKeys, _checksum, well_formed


def keys(live: bool = False) -> PublishableKeys:
    return PublishableKeys(b"k" * 32, live=live)


def test_a_new_key_is_well_formed_prefixed_and_hashed() -> None:
    key, prefix, digest = keys().new()
    assert well_formed(key) and key.startswith("pk_test_") and len(key) == 8 + 28
    assert prefix == key[:12] and len(digest) == 32 and digest == keys().digest(key)
    assert keys(live=True).new()[0].startswith("pk_live_")
    assert key not in repr(keys())


def test_a_typo_breaks_the_checksum() -> None:
    key = keys().new()[0]
    body = key[8:32]
    flipped = ("A" if body[0] != "A" else "B") + body[1:]
    assert not well_formed(key[:8] + flipped + key[32:])
    assert well_formed(key[:8] + body + _checksum(body))


@pytest.mark.parametrize("bad", ["", "pk_live_", "sk_live_" + "a" * 28, "pk_prod_" + "a" * 28, "pk_test_" + "a" * 27, "x" * 500])
def test_malformed_keys_are_not_looked_up(bad: str) -> None:
    assert keys().lookup_digest(bad) is None


def test_a_key_of_the_other_environment_is_not_looked_up() -> None:
    live_key = keys(live=True).new()[0]
    assert keys(live=False).lookup_digest(live_key) is None
    assert keys(live=True).lookup_digest(live_key) == keys(live=True).digest(live_key)


def test_different_peppers_give_different_hashes() -> None:
    key = keys().new()[0]
    assert PublishableKeys(b"a" * 32, live=False).digest(key) != PublishableKeys(b"b" * 32, live=False).digest(key)


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("https://www.ytu.edu.tr", "https://www.ytu.edu.tr"),
        ("HTTPS://WWW.YTU.EDU.TR", "https://www.ytu.edu.tr"),
        ("https://www.ytu.edu.tr:443", "https://www.ytu.edu.tr"),
        ("https://www.ytu.edu.tr:8443", "https://www.ytu.edu.tr:8443"),
        ("https://xn--rnek-4qa.edu.tr", "https://xn--rnek-4qa.edu.tr"),
        ("https://[2001:db8::1]", "https://[2001:db8::1]"),
        ("http://localhost:5173", "http://localhost:5173"),
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
    ],
)
def test_origins_have_one_canonical_form(raw: str, canonical: str) -> None:
    assert canonical_origin(raw, allow_local_http=True) == canonical


@pytest.mark.parametrize(
    "bad",
    [
        "https://*.ytu.edu.tr",
        "*",
        "https://www.ytu.edu.tr/",
        "https://www.ytu.edu.tr/a",
        "https://www.ytu.edu.tr?q",
        "https://www.ytu.edu.tr#f",
        "https://u@www.ytu.edu.tr",
        "ftp://www.ytu.edu.tr",
        "www.ytu.edu.tr",
        "https://",
        "https://www ytu.edu.tr",
        "https://örnek.edu.tr",
        "https://www.ytu.edu.tr\\",
        "https://-bad-.edu.tr",
        "null",
        "http://www.ytu.edu.tr",
    ],
)
def test_non_origins_are_refused(bad: str) -> None:
    with pytest.raises(ProblemError):
        canonical_origin(bad, allow_local_http=True)


def test_local_http_needs_the_environment() -> None:
    with pytest.raises(ProblemError):
        canonical_origin("http://localhost:5173", allow_local_http=False)


def test_an_ipv6_site_is_refused_as_it_could_never_frame_the_page() -> None:
    for site in ("https://[2001:db8::1]", "https://[::1]:8443", "http://[::1]"):
        with pytest.raises(ProblemError):
            canonical_origins(["https://a.edu.tr", site], allow_local_http=True)
    assert canonical_origins(["https://10.0.0.1", "http://localhost:3000"], allow_local_http=True) == [
        "https://10.0.0.1",
        "http://localhost:3000",
    ]


def test_duplicates_after_canonicalization_and_too_many_are_refused() -> None:
    with pytest.raises(ProblemError):
        canonical_origins(["https://a.edu.tr", "https://A.edu.tr:443"], allow_local_http=False)
    with pytest.raises(ProblemError):
        canonical_origins([f"https://a{i}.edu.tr" for i in range(21)], allow_local_http=False)


@pytest.mark.parametrize("bad", ["http://ytu.edu.tr/kvkk", "javascript:alert(1)", "https://u:p@ytu.edu.tr", "data:text/html,x", "https://ytu.edu.tr/a b", "https://"])
def test_privacy_links_are_https_without_credentials(bad: str) -> None:
    with pytest.raises(ProblemError):
        privacy_url(bad)
    assert privacy_url("") == "" and privacy_url("https://www.ytu.edu.tr/kvkk") == "https://www.ytu.edu.tr/kvkk"


def test_the_theme_color_needs_aa_contrast_with_white() -> None:
    assert contrast("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert Theme.checked("#1f4e79", "left", "en").primary_color == "#1F4E79"
    assert contrast("#767676", ON_PRIMARY) >= 4.5
    Theme.checked("#767676", "right", "tr")
    for weak in ("#777777", "#FFFF00", "#FFFFFF"):
        with pytest.raises(ProblemError):
            Theme.checked(weak, "right", "tr")


def test_stored_themes_and_limits_read_tolerantly() -> None:
    assert Theme.from_json({"primary_color": "#FFFFFF"}) == Theme()
    assert Theme.from_json({"primary_color": 5}) == Theme()
    assert UsageLimit.from_json({"question_allowance": True, "question_window_hours": -1}) == UsageLimit()
    assert UsageLimit.from_json({"question_allowance": 7}).to_json() == {"question_allowance": 7}


def test_usage_limits_stay_under_the_platform_caps() -> None:
    assert UsageLimit.checked(50, 24, max_allowance=50, max_hours=24).to_json() == {
        "question_allowance": 50,
        "question_window_hours": 24,
    }
    for allowance, hours in ((51, None), (None, 25), (0, None), (True, None)):
        with pytest.raises(ProblemError):
            UsageLimit.checked(allowance, hours, max_allowance=50, max_hours=24)
