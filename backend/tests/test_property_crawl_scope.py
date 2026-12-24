# covers: ING-070, ING-081, ING-082, ING-083, ING-085
"""The crawl's pure parts over any input: patterns, links, robots.txt, sitemaps, encodings, dates."""

from __future__ import annotations

import fnmatch
import re
from urllib.parse import parse_qsl, urlsplit
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.services.crawl.page import PageInfo, published_at, to_utf8, url_date
from app.services.crawl.scope import (
    MAX_DELAY, NOTHING_ALLOWED, Robots, Scope, clean_patterns, file_kind, normalize_url, parse_robots, sitemap_urls, wildcard,
)

DOMAIN = "okul.edu.tr"
HOME = "https://www.okul.edu.tr/"

_small = st.text(alphabet="ab/*", max_size=12)


@given(_small, st.text(alphabet="ab/", max_size=14))
def test_wildcards_mean_what_the_shell_means(pattern, value) -> None:
    assert wildcard(pattern, value, anchored=True) == fnmatch.fnmatchcase(value, pattern)
    assert wildcard(pattern, value, anchored=False) == fnmatch.fnmatchcase(value, pattern + "*")


@given(st.lists(st.text(max_size=30), max_size=5))
def test_kept_patterns_are_paths_and_stay_as_they_are(values) -> None:
    kept = clean_patterns(values)
    if kept is not None:
        assert all(p.startswith("/") and " " not in p for p in kept) and clean_patterns(kept) == kept


_links = st.one_of(
    st.text(max_size=60),
    st.builds(
        "{}{}{}".format,
        st.sampled_from(["", "/", "//", "https://okul.edu.tr/", "http://www.okul.edu.tr:80/", "https://baska.com/", "javascript:", "mailto:a@b.c", "../"]),
        st.text(alphabet="ab\u015f/.-?=&%#; ", max_size=20),
        st.sampled_from(["", "?utm_source=x&id=3", "#bolum", "?id=1&fbclid=z"]),
    ),
)


@given(_links)
def test_a_links_one_form_is_stable_and_inside_the_domain(link) -> None:
    url = normalize_url(link, DOMAIN, HOME + "a/b")
    if url is None:
        return
    assert re.match(r"https?://(?:[a-z0-9-]+\.)*okul\.edu\.tr(?:[/?]|$)", url)
    parsed = urlsplit(url)
    assert "#" not in url
    assert not {key for key, _ in parse_qsl(parsed.query, keep_blank_values=True)} & {"utm_source", "fbclid"}
    assert normalize_url(url, DOMAIN) == url


def test_a_link_too_long_to_keep_is_not_followed() -> None:
    assert normalize_url(HOME + "a" * 1900, DOMAIN) is not None
    assert normalize_url(HOME + "\u015f" * 400, DOMAIN) is None  # percent-encoded past 2000 characters


def test_the_scope_of_a_target() -> None:
    scope = Scope.build(DOMAIN, [HOME + "duyurular"], ["/duyuru*"], ["/duyurular/arsiv/*"])
    assert scope.keeps(HOME + "duyuru/42") and scope.keeps("https://okul.edu.tr/duyurular")
    assert scope.follows(HOME + "hakkinda") and not scope.keeps(HOME + "hakkinda")
    assert not scope.follows(HOME + "duyurular/arsiv/2019")
    assert not scope.follows("https://kutuphane.okul.edu.tr/duyuru/1")  # another site
    assert scope.keeps("https://dosya.okul.edu.tr/ek/burs.pdf")  # but its documents are read
    assert not scope.follows(HOME + "logo.PNG")
    assert file_kind(HOME + "a/B.DOCX") == "docx" and file_kind(HOME + "pdf") is None


def test_robots_groups_and_the_longest_rule() -> None:
    robots = parse_robots(
        "User-agent: *\nDisallow: /\n\nUser-agent: Baska\nUser-agent: JustBot/1.0\nDisallow: /ozel\nAllow: /ozel/acik$\n"
        "Disallow: /*.php\nCrawl-delay: 2.5 # yavas\nSitemap: https://okul.edu.tr/harita.xml\n"
    )
    assert robots.delay == 2.5 and robots.sitemaps == ("https://okul.edu.tr/harita.xml",)
    assert robots.allows("/") and robots.allows("/ozel/acik")
    assert not robots.allows("/ozel/acik/x") and not robots.allows("/a/b.php?x=1")
    assert parse_robots("User-agent: *\nDisallow:\n").allows("/a")
    assert not parse_robots("User-agent: *\nDisallow: /a\n").allows("/a")
    assert not NOTHING_ALLOWED.allows("/") and Robots().allows("/")


@given(st.lists(st.sampled_from(["User-agent: *", "user-agent:justbot", "Disallow: /a*b", "Allow: /", "Crawl-delay: nan", "Crawl-delay: 1e999", "Crawl-delay: -4", "Sitemap:", "# x", ":", "\ufeff"]) | st.text(max_size=30), max_size=15), st.text(max_size=30))
def test_any_robots_file_gives_rules(lines, path) -> None:
    robots = parse_robots("\n".join(lines))
    assert isinstance(robots.allows("/" + path), bool)
    assert robots.delay is None or 0 <= robots.delay <= MAX_DELAY


def test_sitemaps() -> None:
    assert sitemap_urls("<urlset><url><loc> https://okul.edu.tr/a?x=1&amp;y=2 </loc></url><url><loc><![CDATA[https://okul.edu.tr/b]]></loc></url></urlset>") == (
        False, ["https://okul.edu.tr/a?x=1&y=2", "https://okul.edu.tr/b"],
    )
    assert sitemap_urls('<?xml version="1.0"?><sitemapindex><sitemap><loc>https://okul.edu.tr/s1.xml</loc></sitemap></sitemapindex>') == (True, ["https://okul.edu.tr/s1.xml"])


@given(st.text(max_size=200), st.sampled_from(["", "text/html; charset=windows-1254", "text/html;charset=utf-16", "text/html; charset=yok"]))
def test_any_bytes_become_utf8(text, content_type) -> None:
    to_utf8(text.encode("utf-8", "replace"), content_type).decode("utf-8")
    to_utf8(text.encode("utf-16", "replace"), content_type).decode("utf-8")


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        ("<p>Şubat ığ</p>".encode("cp1254"), "text/html; charset=ISO-8859-9"),
        ('<meta charset="windows-1254"><p>Şubat ığ</p>'.encode("cp1254"), "text/html"),
        ("<p>Şubat ığ</p>".encode("cp1254"), "text/html; charset=utf-8"),  # the header is wrong
        ("<p>Şubat ığ</p>".encode(), "text/html"),
    ],
)
def test_turkish_pages_in_old_encodings(body, content_type) -> None:
    assert "Şubat ığ" in to_utf8(body, content_type).decode()


def test_the_order_of_dates() -> None:
    now = datetime(2026, 8, 20, tzinfo=UTC)

    def date_of(path="/", **dates):
        found = published_at(PageInfo("t", None, (), dates, False, 0, 5, "0" * 64), path, now)
        return found and found.date().isoformat()

    assert date_of("/2026/02/03/", structured="2026-01-01", time="2026-01-02", text="2026-01-04") == "2026-01-01"
    assert date_of("/2026/02/03/", time="2026-01-02", text="2026-01-04") == "2026-01-02"
    assert date_of("/2026/02/03/", text="2026-01-04") == "2026-02-03"
    assert date_of(text="2026-01-04") == "2026-01-04"
    assert date_of(text="2026-09-01") is None  # a deadline ahead, not a publication
    assert date_of() is None


@given(st.text(alphabet="0123456789/-_.a", max_size=40))
def test_a_url_date_is_a_real_date(path) -> None:
    found = url_date(path)
    assert found is None or datetime.fromisoformat(found).year >= 1900
