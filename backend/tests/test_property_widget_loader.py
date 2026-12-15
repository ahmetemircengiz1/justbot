"""Property tests of widget.js's endpoints' input handling (#98): the version in the path, the
Origin that decides who gets the theme, and the CORS header on a busy answer."""

# covers: SEC-103, API-033

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from app.routers.widget_loader import admits, readable_headers, loader_files

SITES = ["https://www.uni.edu.tr", "https://kutuphane.uni.edu.tr:8443", "http://localhost:8080"]
origins = st.one_of(st.none(), st.text(max_size=80), st.sampled_from(SITES), st.sampled_from(SITES).map(lambda s: s + "/"))


@given(version=st.text(max_size=12))
@example(version="v1")
@example(version="../v1")
@example(version="V1")
def test_only_a_published_version_is_found(version) -> None:
    found = loader_files().get(version)
    assert (found is not None) == (version in loader_files())
    if found is not None:
        assert version.startswith("v") and version[1:].isdigit()


@given(origin=origins)
@example(origin="https://www.uni.edu.tr\r\nSet-Cookie: x=1")
@example(origin="https://a.edu.tr, https://b.edu.tr")
@example(origin="null")
@example(origin="*")
def test_the_busy_header_echoes_only_a_bare_origin(origin) -> None:
    headers = readable_headers(origin)
    if headers:
        value = headers["Access-Control-Allow-Origin"]
        assert value == origin and headers["Vary"] == "Origin"
        assert value.startswith(("https://", "http://")) and value.count("/") == 2
        assert not any(c in value for c in "\r\n ,;*\t")
    if origin in SITES:
        assert headers  # a real site still learns it is busy


@given(origin=origins, allowed=st.lists(st.sampled_from(SITES), max_size=3, unique=True))
@example(origin=None, allowed=[])
@example(origin="null", allowed=SITES)
@example(origin="HTTPS://WWW.UNI.EDU.TR", allowed=SITES)
def test_the_theme_goes_to_an_exactly_listed_site_alone(origin, allowed) -> None:
    assert admits(origin, allowed) == (origin is not None and any(origin == site for site in allowed))
