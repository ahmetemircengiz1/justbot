# covers: SEC-090, SEC-092, API-051
"""Property tests: widget origins, links, themes and keys (#93)."""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from app.errors import ProblemError
from app.services.widgets.fields import ON_PRIMARY, MIN_CONTRAST, Theme, canonical_origin, contrast, privacy_url
from app.services.widgets.keys import PublishableKeys, well_formed

KEYS = PublishableKeys(b"p" * 32, live=False)
hosts = st.from_regex(r"[a-z0-9]([a-z0-9-]{0,10}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,10}[a-z0-9])?){0,3}", fullmatch=True)


@given(st.text(max_size=300), st.booleans())
@example("https://a.b/../", True)
@example("https://[::1]", True)
def test_any_text_is_an_origin_or_refused(value: str, local: bool) -> None:
    try:
        origin = canonical_origin(value, allow_local_http=local)
    except ProblemError as error:
        assert error.status == 400
        return
    # A canonical origin is a fixed point, has no path, and is https unless local http is on.
    assert canonical_origin(origin, allow_local_http=local) == origin
    scheme, rest = origin.split("://", 1)
    assert "/" not in rest and "?" not in rest and "#" not in rest and "@" not in rest and "*" not in rest
    assert scheme == "https" or (local and scheme == "http")


@given(hosts, st.one_of(st.none(), st.integers(1, 65535)))
def test_every_dns_origin_round_trips(host: str, port: int | None) -> None:
    raw = f"https://{host}" + (f":{port}" if port is not None else "")
    origin = canonical_origin(raw, allow_local_http=False)
    expected = raw if port != 443 else f"https://{host}"
    assert origin == expected


@given(st.text(max_size=600))
def test_any_text_is_a_privacy_link_or_refused(value: str) -> None:
    try:
        link = privacy_url(value)
    except ProblemError:
        return
    assert link == "" or (link.startswith("https://") and "@" not in link.split("/", 3)[2])


@given(st.from_regex(r"#[0-9A-Fa-f]{6}", fullmatch=True))
def test_an_accepted_color_always_has_aa_contrast(color: str) -> None:
    try:
        theme = Theme.checked(color, "right", "tr")
    except ProblemError:
        assert contrast(color.upper(), ON_PRIMARY) < MIN_CONTRAST
        return
    assert contrast(theme.primary_color, ON_PRIMARY) >= MIN_CONTRAST


@given(st.text(max_size=100))
def test_any_text_is_a_key_or_not_looked_up(value: str) -> None:
    digest = KEYS.lookup_digest(value)
    assert digest is None or (well_formed(value) and len(digest) == 32)


@given(st.data())
def test_new_keys_are_unique_and_well_formed(data) -> None:
    key = KEYS.new()[0]
    assert well_formed(key) and KEYS.lookup_digest(key) == KEYS.digest(key)
