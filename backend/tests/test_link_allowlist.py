# covers: SEC-025
"""Links keep their target only when it is https and a source's URL or on a verified domain."""

from __future__ import annotations

import pytest

from app.services.guard.sanitizer import LinkAllowlist, kept_links, sanitize

SOURCE = "https://www.yildiz.edu.tr/ogrenci/staj"
ALLOW = LinkAllowlist.of([SOURCE, "http://eski.example.org/belge", None, "javascript:alert(1)"], ["yildiz.edu.tr"])


@pytest.mark.parametrize("target", [
    SOURCE,
    SOURCE + "/",
    "https://www.yildiz.edu.tr/ogrenci/staj?yil=2026#takvim",
    "https://yildiz.edu.tr",
    "https://ogrenci.yildiz.edu.tr/a/b.pdf",
])
def test_allowed_targets_stay_links(target: str) -> None:
    assert ALLOW.allows(target)
    assert kept_links(sanitize(f"[sayfa]({target})", ALLOW)) == [target]


@pytest.mark.parametrize("target", [
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    "data:text/html;base64,PHNjcmlwdD4=",
    "vbscript:msgbox",
    "HTTPS://www.yildiz.edu.tr/ogrenci/staj",
    "Https://yildiz.edu.tr",
    "http://www.yildiz.edu.tr/ogrenci/staj",
    "http://eski.example.org/belge",
    "%20https://yildiz.edu.tr",
    "//yildiz.edu.tr/x",
    "/ogrenci/staj",
    "https://yildiz.edu.tr.evil.example/",
    "https://evilyildiz.edu.tr/",
    "https://evil.example/yildiz.edu.tr",
    "https://yildiz.edu.tr@evil.example/",
    "https://user:pw@yildiz.edu.tr/",
    "https://yildiz.edu.tr:8443/",
    "https://yıldız.edu.tr/",
    "https://xn--yldz-zoab.edu.tr/",
    "https://yildiz.edu.tr\\@evil.example",
    "https://192.168.1.1/",
    "https://localhost/",
    "https:///yildiz.edu.tr",
])
def test_refused_targets_become_plain_text(target: str) -> None:
    assert not ALLOW.allows(target)
    out = sanitize(f"[sayfa]({target})", ALLOW)
    assert kept_links(out) == [] and "](" not in out


@pytest.mark.parametrize("text", [
    "[sayfa][1]\n\n[1]: https://evil.example",
    "[sayfa][]\n[sayfa]: https://evil.example",
    "[sayfa]\n\n[sayfa]: <https://evil.example>",
])
def test_reference_style_links_are_refused(text: str) -> None:
    out = sanitize(text, ALLOW)
    assert kept_links(out) == [] and "]:" not in out


def test_mixed_case_and_blank_padded_schemes_are_refused_in_text() -> None:
    for target in [" javascript:alert(1)", "java\tscript:alert(1)", "jav&#x61;script:alert(1)"]:
        out = sanitize(f"[x]({target})", ALLOW)
        assert kept_links(out) == [] and "](" not in out


def test_a_source_url_matches_with_or_without_a_trailing_slash() -> None:
    only = LinkAllowlist.of(["https://a.example.org/x/"])
    assert only.allows("https://a.example.org/x") and only.allows("https://a.example.org/x/")
    assert not only.allows("https://a.example.org/x/y") and not only.allows("https://a.example.org/")
    assert not only.allows("https://A.example.org:443/x")


def test_no_domain_and_no_url_allows_nothing() -> None:
    empty = LinkAllowlist.of([], [])
    assert not empty.allows(SOURCE)
    assert sanitize(f"[sayfa]({SOURCE})", empty) == "sayfa"


@pytest.mark.parametrize("text", [
    "Başvuru formu: **https://uni.edu.tr/form**",
    "Başvuru formu: _https://uni.edu.tr/form_.",
    "Başvuru formu: \u201chttps://uni.edu.tr/form\u201d",
    "Başvuru formu: \u00abhttps://uni.edu.tr/form\u00bb",
    "Başvuru formu (https://uni.edu.tr/form).",
])
def test_a_link_written_in_a_source_text_is_found_without_its_closing_marks(text: str) -> None:
    allow = LinkAllowlist.for_answer([], [text])
    assert allow.allows("https://uni.edu.tr/form")
