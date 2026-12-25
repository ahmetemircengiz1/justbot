# covers: SEC-081, ING-081
"""The crawler connects only to public addresses of the verified domain (Spec 04 section 10)."""

from __future__ import annotations

import gzip
import ipaddress

import httpx
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.services import http
from app.services.crawl.fetcher import MAX_PAGE_BYTES, Fetcher, FetchFailed
from app.services.crawl.guard import FetchBlocked, address_public, check_addresses, check_url, covers, normalize_hostname
from app.services.crawl.scope import normalize_url

DOMAIN = "okul.edu.tr"
PUBLIC = "93.184.216.34"


def streamed(response: httpx.Response) -> httpx.Response:
    """As a network answer comes: its body not read yet."""
    return httpx.Response(response.status_code, headers=response.headers, stream=response.stream)


class Site:
    """A fake internet: names resolve as told, requests land on the address they were sent to."""

    def __init__(self, names: dict[str, list[list[str]]], handler) -> None:
        self.names = names
        self.lookups: list[str] = []
        self.requests: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return streamed(handler(request))

        self.fetcher = Fetcher(http.build_crawl_client(httpx.MockTransport(answer)), self.resolve)

    async def resolve(self, host: str, port: int) -> list[str]:
        self.lookups.append(host)
        answers = self.names.get(host, [[]])
        return answers.pop(0) if len(answers) > 1 else answers[0]


def ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text="<p>merhaba</p>")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/", "http://[::1]/", "http://169.254.169.254/latest/meta-data/", "http://2130706433/",
        "http://0177.0.0.1/", "http://0x7f000001/", "http://0x7f.1/", "http://127.1/", "http://[::ffff:127.0.0.1]/",
        "http://localhost/", "http://okul.edu.tr:8080/", "http://okul.edu.tr:22/", "ftp://okul.edu.tr/",
        "file:///etc/passwd", "gopher://okul.edu.tr/", "javascript:alert(1)", "//okul.edu.tr/", "/yol",
        "http://user:pass@okul.edu.tr/", "http://okul.edu.tr@127.0.0.1/", "http://127.0.0.1#okul.edu.tr/",
        "http://kotuokul.edu.tr/", "http://okul.edu.tr.kotu.com/", "http://okul.edu.tr\\@127.0.0.1/",
        "http://okul.edu.tr/\r\nHost: x", "http://okul.edu.tr/" + "a" * 3000, "",
    ],
)
def test_urls_outside_the_policy_are_refused(url) -> None:
    with pytest.raises(FetchBlocked):
        check_url(url, DOMAIN)


def test_the_domain_and_its_subdomains_are_allowed() -> None:
    assert str(check_url("https://OKUL.edu.tr/a?b=1#c", DOMAIN)) == "https://okul.edu.tr/a?b=1"
    assert check_url("http://ogrenci.okul.edu.tr:80/", DOMAIN).raw_host == b"ogrenci.okul.edu.tr"


def test_a_dotted_capital_i_is_a_plain_i_as_in_the_panel() -> None:
    assert normalize_hostname("İSTANBUL.EDU.TR") == "istanbul.edu.tr"
    assert normalize_hostname("YILDIZ.EDU.TR") == "yildiz.edu.tr"
    assert normalize_hostname("i\u0307stanbul.edu.tr") is None
    assert check_url("https://İSTANBUL.EDU.TR/İlan", "istanbul.edu.tr").raw_host == b"istanbul.edu.tr"
    # A link on a page and a redirect are joined to their base: the same reading applies.
    assert normalize_url("https://İSTANBUL.EDU.TR/ilan", "istanbul.edu.tr", "https://istanbul.edu.tr/") == "https://istanbul.edu.tr/ilan"
    assert normalize_url("//İSTANBUL.EDU.TR/a", "istanbul.edu.tr", "https://istanbul.edu.tr/") == "https://istanbul.edu.tr/a"


@pytest.mark.parametrize(
    "address",
    [
        "0.0.0.0", "10.1.2.3", "100.64.0.1", "127.0.0.1", "169.254.169.254", "172.16.0.1", "172.31.255.255", "192.168.1.1",
        "192.0.0.8", "198.18.0.1", "224.0.0.1", "240.0.0.1", "255.255.255.255", "::", "::1", "fc00::1", "fd12::1",
        "fe80::1", "fe80::1%eth0", "::ffff:10.0.0.1", "::ffff:8.8.8.8", "::7f00:1", "64:ff9b::7f00:1", "2002:7f00:1::",
        "2001:0:1::1", "ff02::1", "2001:db8::1",
    ],
)
def test_addresses_that_are_not_public_are_refused(address) -> None:
    with pytest.raises(FetchBlocked):
        check_addresses([PUBLIC, address])


def test_public_addresses_pass_ipv4_first() -> None:
    assert [str(a) for a in check_addresses(["2a00:1450:4017:80f::200e", PUBLIC, PUBLIC])] == [PUBLIC, "2a00:1450:4017:80f::200e"]
    with pytest.raises(FetchBlocked):
        check_addresses([])


async def test_the_connection_goes_to_the_checked_address_under_the_sites_name() -> None:
    site = Site({DOMAIN: [[PUBLIC]]}, ok)
    page = await site.fetcher.get(f"https://{DOMAIN}/duyuru?id=1", DOMAIN)
    request = site.requests[0]
    assert (request.url.host, request.headers["host"], request.extensions["sni_hostname"]) == (PUBLIC, DOMAIN, DOMAIN)
    assert (page.url, page.content_type, page.body) == (f"https://{DOMAIN}/duyuru?id=1", "text/html", b"<p>merhaba</p>")


async def test_a_name_that_changes_its_address_is_never_asked_twice_for_one_request() -> None:
    """DNS rebinding: the checked answer is the one connected to."""
    site = Site({DOMAIN: [[PUBLIC], ["127.0.0.1"]]}, ok)
    await site.fetcher.get(f"http://{DOMAIN}/", DOMAIN)
    assert site.lookups == [DOMAIN] and site.requests[0].url.host == PUBLIC
    with pytest.raises(FetchBlocked):  # the next request checks the new answer
        await site.fetcher.get(f"http://{DOMAIN}/", DOMAIN)
    assert len(site.requests) == 1


@pytest.mark.parametrize(
    "location",
    ["http://127.0.0.1/", "http://169.254.169.254/", "http://ic.okul.edu.tr/", "https://baska.com/", "//baska.com/", "file:///etc/passwd", "http://[::1"],
)
async def test_a_redirect_is_checked_like_the_first_url(location) -> None:
    site = Site({DOMAIN: [[PUBLIC]], "ic.okul.edu.tr": [["10.0.0.5"]]}, lambda r: httpx.Response(302, headers={"location": location}))
    with pytest.raises((FetchBlocked, FetchFailed)):  # an unreadable address fails in the client itself
        await site.fetcher.get(f"https://{DOMAIN}/", DOMAIN)
    assert len(site.requests) == 1


async def test_redirects_inside_the_domain_are_followed_up_to_five() -> None:
    def hops(request: httpx.Request) -> httpx.Response:
        step = int(request.url.path[1:])
        return ok(request) if step == 5 else httpx.Response(301, headers={"location": f"/{step + 1}"})

    site = Site({DOMAIN: [[PUBLIC]]}, hops)
    assert (await site.fetcher.get(f"https://{DOMAIN}/0", DOMAIN)).url == f"https://{DOMAIN}/5"
    loop = Site({DOMAIN: [[PUBLIC]]}, lambda r: httpx.Response(302, headers={"location": "/"}))
    with pytest.raises(FetchFailed):
        await loop.fetcher.get(f"https://{DOMAIN}/", DOMAIN)
    assert len(loop.requests) == 6


async def test_a_redirect_to_the_dotted_capital_i_host_stays_in_the_domain() -> None:
    def moved(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/new":
            return ok(request)
        return httpx.Response(301, headers={b"location": "https://İSTANBUL.EDU.TR/new".encode()})

    site = Site({"istanbul.edu.tr": [[PUBLIC]]}, moved)
    assert (await site.fetcher.get("https://istanbul.edu.tr/old", "istanbul.edu.tr")).url == "https://istanbul.edu.tr/new"


async def test_no_cookie_is_kept_or_sent() -> None:
    def setting(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"set-cookie": "sid=1; Path=/"}, text="x")

    site = Site({DOMAIN: [[PUBLIC]]}, setting)
    for _ in range(2):
        await site.fetcher.get(f"https://{DOMAIN}/", DOMAIN)
    assert all("cookie" not in r.headers for r in site.requests)


async def test_oversized_bodies_are_refused_compressed_or_not() -> None:
    big = b"a" * (MAX_PAGE_BYTES + 1)
    html = {"content-type": "text/html"}
    for response in (
        lambda r: httpx.Response(200, headers=html, content=big),
        lambda r: httpx.Response(200, headers={**html, "content-encoding": "gzip"}, stream=httpx.ByteStream(gzip.compress(big))),
        lambda r: httpx.Response(200, headers={"content-type": "application/pdf"}, content=big),
    ):
        site = Site({DOMAIN: [[PUBLIC]]}, response)
        with pytest.raises(FetchFailed):
            await site.fetcher.get(f"https://{DOMAIN}/", DOMAIN, max_file_bytes=1000)


async def test_a_body_compressed_unasked_is_read() -> None:
    site = Site(
        {DOMAIN: [[PUBLIC]]},
        lambda r: httpx.Response(
            200, headers={"content-type": "text/html", "content-encoding": "gzip"}, stream=httpx.ByteStream(gzip.compress(b"merhaba"))
        ),
    )
    assert (await site.fetcher.get(f"https://{DOMAIN}/", DOMAIN)).body == b"merhaba"


async def test_the_next_address_is_tried_when_one_refuses() -> None:
    def half(request: httpx.Request) -> httpx.Response:
        if request.url.host == PUBLIC:
            raise httpx.ConnectError("refused")
        return ok(request)

    site = Site({DOMAIN: [[PUBLIC, "93.184.216.35"]]}, half)
    assert (await site.fetcher.get(f"https://{DOMAIN}/", DOMAIN)).status == 200


# --- properties --------------------------------------------------------------------------------

_hosts = st.one_of(
    st.from_regex(r"[a-z0-9.\-]{1,40}", fullmatch=True),
    st.ip_addresses().map(str),
    st.integers(0, 2**32 - 1).map(str),
    st.integers(0, 2**32 - 1).map(hex),
    st.sampled_from([DOMAIN, "a." + DOMAIN, "x" + DOMAIN, DOMAIN + ".com", "OKUL.EDU.TR", "\u2460.edu.tr", "okul\u3002edu.tr"]),
)
_urls = st.one_of(
    st.text(max_size=80),
    st.builds(
        "{}://{}{}{}".format,
        st.sampled_from(["http", "https", "HTTP", "ftp", "file", ""]),
        _hosts,
        st.sampled_from(["", ":80", ":443", ":8080", ":0", ":x", "@127.0.0.1"]),
        st.text(max_size=20),
    ),
)


@given(_urls)
@example("http://[")
@example("http://okul.edu.tr:99999/")
def test_a_url_passes_only_inside_the_policy(value: str) -> None:
    try:
        url = check_url(value, DOMAIN)
    except FetchBlocked:
        return
    host = url.raw_host.decode()
    assert url.scheme in ("http", "https") and url.port in (None, 80, 443) and not url.userinfo
    assert covers(DOMAIN, host)
    assert check_url(str(url), DOMAIN) == url


@given(st.ip_addresses())
def test_no_private_address_is_public(address) -> None:
    if address_public(address):
        assert address.is_global and not address.is_private and not address.is_multicast and not address.is_loopback
        assert getattr(address, "ipv4_mapped", None) is None and getattr(address, "sixtofour", None) is None


@given(st.one_of(st.text(max_size=300), _hosts))
def test_host_names_normalize_once_and_are_never_addresses(value: str) -> None:
    host = normalize_hostname(value)
    if host is None:
        return
    assert normalize_hostname(host) == host and "." in host and host.isascii()
    with pytest.raises(ValueError):
        ipaddress.ip_address(host)
