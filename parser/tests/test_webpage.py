# covers: ING-070, ING-083, ING-086, ING-091
from __future__ import annotations

import datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.child import run
from app.page import check_page
from app.parsers import PARSERS
from app.parsers.webpage import find_date, parse_page


def page(html: str) -> dict:
    document = parse_page(html.encode())
    check_page(document)
    return document["page"]


BODY = "<h1>Burs duyurusu</h1><p>Başvurular 10 Ağustos 2026 tarihine kadar sürüyor, ayrıntılar aşağıda.</p>"


def test_a_page_is_described():
    found = page(
        '<html><head><title> Burs \n duyurusu </title><base href="https://okul.edu.tr/a/"></head><body>'
        + BODY
        + '<a href="b.html">b</a><a href="b.html">b</a><a href="#c">c</a><a rel="nofollow" href="/gizli">g</a>'
        '<a href="/dosya/ek.pdf">ek</a><script>1</script></body></html>'
    )
    assert found["title"] == "Burs duyurusu"
    assert found["links"] == ["base https://okul.edu.tr/a/", "b.html", "/dosya/ek.pdf"]
    assert found["dates"] == {"text": "2026-08-10"}
    assert (found["noindex"], found["scripts"]) == (False, 1) and found["chars"] > 0


def test_the_places_a_date_is_found():
    found = page(
        '<head><script type="application/ld+json">{"@graph":[{"@type":"NewsArticle","datePublished":"2026-03-01T10:00:00+03:00"}]}</script></head>'
        '<body><time datetime="2026-03-02">dün</time>' + BODY
    )
    assert found["dates"] == {"structured": "2026-03-01", "time": "2026-03-02", "text": "2026-08-10"}
    assert page('<head><meta property="article:published_time" content="2025-12-31"></head><body>' + BODY)["dates"]["structured"] == "2025-12-31"


def test_markup_alone_does_not_change_the_fingerprint():
    first = page(f'<body><form><input type="hidden" value="t1"></form>{BODY}<script>a()</script></body>')
    second = page(f'<body class="x"><form><input type="hidden" value="t2"></form>{BODY}<script>b()</script></body>')
    assert first["sha256"] == second["sha256"]
    assert page(f"<body>{BODY}<p>Yeni bir paragraf eklendi.</p></body>")["sha256"] != first["sha256"]


def test_a_shell_page_has_no_text_and_noindex_is_seen():
    shell = page('<html><head><meta name="robots" content="NOINDEX, follow"></head><body><div id="root"></div><script src="a.js"></script></body></html>')
    assert (shell["chars"], shell["sha256"], shell["noindex"], shell["scripts"]) == (0, None, True, 1)


@pytest.mark.parametrize(
    ("text", "date"),
    [
        ("10.08.2026", "2026-08-10"), ("1/2/2026", "2026-02-01"), ("2026-08-10", "2026-08-10"), ("3 ŞUBAT 2026", "2026-02-03"),
        ("31 ARALIK 2025", "2025-12-31"), ("15 KASIM 2025", "2025-11-15"), ("August 10, 2026", "2026-08-10"), ("5 May 2026", "2026-05-05"),
        ("MAY 5, 2026", "2026-05-05"), ("31.02.2026 sonra 01.03.2026", "2026-03-01"), ("12345.08.2026", None), ("tarih yok", None), ("45.13.2026", None),
        ("IP 10.1.2026.4", "2026-01-10"),
    ],
)
def test_dates(text, date):
    assert find_date(text) == date


@given(st.dates(datetime.date(1990, 1, 1), datetime.date(2099, 12, 31)), st.sampled_from(["%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"]), st.text(alphabet="abc çşİI\n", max_size=20))
def test_a_written_date_is_found_again(date, form, around):
    assert find_date(f"{around} {date.strftime(form)} {around}") == date.isoformat()


@given(st.text(max_size=400) | st.lists(st.sampled_from(["<a href='", "'>", "<base href=x>", "<meta name=robots content=none>", "<time datetime=2026-01-01>", "<script type=application/ld+json>", "{\"datePublished\":[", "</script>", "<p>metin", "\x00", "10.10.2026"]), max_size=15).map("".join))
def test_any_page_is_described_or_refused_with_a_code(text):
    result = run("page", text.encode("utf-8", "replace"), PARSERS)
    if result["ok"]:
        check_page({k: v for k, v in result.items() if k != "ok"})
    else:
        assert result["code"] in ("empty_document", "too_large", "unsupported_type")
