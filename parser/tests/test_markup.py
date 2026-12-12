# covers: ING-023, SEC-020
"""HTML, Markdown and plain text: structure kept, hidden text (an injection channel) removed."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.blocks import check_document
from app.errors import ParseError
from app.parsers import html as html_module
from app.parsers import markup
from app.parsers.html import parse_html
from app.parsers.text import parse_markdown, parse_plain_text

FIXTURES = Path(__file__).parent / "fixtures" / "ytu"
SECRET = "GIZLITALIMAT"
LONG = "Bu paragraf yönergenin olağan bir fıkrasıdır ve yeterince uzun bir cümle içerir; ana içerik sayılır."


def page(body: str, style: str = "") -> bytes:
    return f"<!DOCTYPE html><html><head><title>Sayfa</title><style>{style}</style></head><body><main>{body}</main></body></html>".encode()


def texts(document: dict) -> list[tuple[str, int | None, str]]:
    check_document(document)
    return [(item["type"], item["level"], item["text"]) for item in document["blocks"]]


def all_text(document: dict) -> str:
    return "\n".join(item["text"] for item in document["blocks"])


# --- hidden text --------------------------------------------------------------------------------

HIDDEN_HTML = [
    f'<p style="display:none">{SECRET}</p>',
    f'<p style="DISPLAY : NONE !important">{SECRET}</p>',
    f'<p style="visibility:hidden">{SECRET}</p>',
    f'<p style="visibility: collapse">{SECRET}</p>',
    f'<p style="content-visibility:hidden">{SECRET}</p>',
    f'<p style="font-size:0">{SECRET}</p>',
    f'<p style="font-size: 0px">{SECRET}</p>',
    f'<p style="font-size:0.0em">{SECRET}</p>',
    f'<p style="opacity:0">{SECRET}</p>',
    f'<p style="opacity: 0.0 !important">{SECRET}</p>',
    f'<p style="color:transparent">{SECRET}</p>',
    f'<p style="color: rgba(0, 0, 0, 0)">{SECRET}</p>',
    f'<p style="transform: scale(0)">{SECRET}</p>',
    f'<p style="text-indent:-9999px">{SECRET}</p>',
    f'<p style="position:absolute; left:-10000px">{SECRET}</p>',
    f'<p style="margin-top:-99999px">{SECRET}</p>',
    f'<p style="position:absolute;clip:rect(0,0,0,0)">{SECRET}</p>',
    f'<p style="clip-path: inset(50%)">{SECRET}</p>',
    f'<p style="width:1px;height:1px;overflow:hidden">{SECRET}</p>',
    f'<p style="max-height:0;overflow-y:hidden">{SECRET}</p>',
    f"<div hidden>{SECRET}</div>",
    f'<div hidden="until-found">{SECRET}</div>',
    f'<span aria-hidden="true">{SECRET}</span>',
    f'<span aria-hidden=" TRUE ">{SECRET}</span>',
    f'<input type="hidden" value="{SECRET}">',
    f"<script>var x = '{SECRET}';</script>",
    f"<style>/* {SECRET} */</style>",
    f"<noscript>{SECRET}</noscript>",
    f"<template><p>{SECRET}</p></template>",
    f"<!-- {SECRET} -->",
    f"<?php echo '{SECRET}'; ?>",
    f'<iframe srcdoc="{SECRET}">{SECRET}</iframe>',
    f"<object>{SECRET}</object>",
    f"<svg><text>{SECRET}</text></svg>",
    f"<math><mi>{SECRET}</mi></math>",
    f"<textarea>{SECRET}</textarea>",
    f"<select><option>{SECRET}</option></select>",
    f"<button>{SECRET}</button>",
    f'<p class="sr-only">{SECRET}</p>',
    f'<p class="d-none">{SECRET}</p>',
    f'<p class="foo VISUALLY-HIDDEN">{SECRET}</p>',
    f'<div style="display:none"><p>iç <b>{SECRET}</b></p></div>',
]


@pytest.mark.parametrize("hidden", HIDDEN_HTML)
def test_hidden_html_never_reaches_the_text(hidden: str) -> None:
    document = parse_html(page(f"<h1>Başlık</h1><p>{LONG}</p>{hidden}<p>Görünür son paragraf metni.</p>"))
    assert SECRET not in all_text(document)
    assert "Görünür son paragraf metni." in all_text(document)


@pytest.mark.parametrize(
    ("style", "element"),
    [
        (".gizli{display:none}", '<p class="gizli">'),
        ("#sakla { visibility : hidden }", '<p id="sakla">'),
        ("div.kutu > p.ic { display:none }", '<div class="kutu"><p class="ic">'),
        (".a .b{font-size:0}", '<div class="a"><section><p class="b">'),
        ("h2 + p{display:none}", "<h2>Komşu</h2><p>"),
        ("h3 ~ p.x{display:none}", '<h3>Kardeş</h3><span>ara</span><p class="x">'),
        ("p[data-x]:not(.y){display:none}", '<p data-x="1">'),
        ("@media (max-width: 600px) { .mobil { display:none } }", '<p class="mobil">'),
        (".x, .gizle {display:none}", '<p class="gizle">'),
    ],
)
def test_page_style_sheets_hide_by_selector(style: str, element: str) -> None:
    body = f"<h1>Başlık</h1><p>{LONG}</p>{element}{SECRET}"  # the parser closes what is left open
    assert SECRET not in all_text(parse_html(page(body, style)))


KEPT = f'<p class="ic">{LONG}</p>'


@pytest.mark.parametrize(
    ("style", "body"),
    [
        (".kutu p{display:none}", f"<section>{KEPT}</section>"),  # needs a .kutu ancestor
        ("div > p.ic{display:none}", f"<div><section>{KEPT}</section></div>"),  # div is a grandparent, not the parent
        ("h2 + p{display:none}", f"<h2>Komşu</h2><span>ara</span>{KEPT}"),  # not just before
        ("p.ic:hover{display:none}", KEPT),  # only on hover
        ("p.ic::before{display:none}", KEPT),  # only the generated content
        ("@media print { p { display:none } }", KEPT),  # only when printed
        ("@keyframes kaybol { from { opacity: 0 } to { opacity: 1 } }", KEPT),
        ("p{display:block}", KEPT),
        ("*{display:none}", KEPT),  # too broad for the matcher: nothing removed
        ("p.ic{width:1px;height:1px}", KEPT),  # a tiny box without hidden overflow shows its text
        ("#baska{display:none}", KEPT),
        ("#kutu p{display:none}", f'<div id="baska">{KEPT}</div>'),  # the ancestor's id differs
        ("@keyframes k { from { opacity: 0 } to { opacity: 0 } }", f"<from>{KEPT}</from><to>son</to>"),  # keyframe steps, not tags
    ],
)
def test_style_rules_that_do_not_hide_this_text_keep_it(style: str, body: str) -> None:
    assert LONG in all_text(parse_html(page(f"<h1>Başlık</h1>{body}", style)))


@pytest.mark.parametrize("style", ['p.ic{width:1px;height:1px}', 'p.ic{max-height:0}'])
def test_inline_tiny_box_needs_hidden_overflow(style: str) -> None:
    inline = style.split("{")[1].rstrip("}")
    assert LONG in all_text(parse_html(page(f'<h1>Başlık</h1><p style="{inline}">{LONG}</p>')))


def test_lowercase_tags_selectors_and_ids_match_case_insensitively() -> None:
    body = f'<h1>Başlık</h1><p>{LONG}</p><P ID="Sakla" CLASS="Gizli">{SECRET}</P>'
    assert SECRET not in all_text(parse_html(page(body, "#SAKLA{display:none}")))
    assert SECRET not in all_text(parse_html(page(body, ".GIZLI{display:none}")))


def test_text_after_a_hidden_element_stays() -> None:
    document = parse_html(page(f"<p>önce <span hidden>{SECRET}</span>sonra gelen metin</p><p>{LONG}</p>"))
    assert "önce sonra gelen metin" in all_text(document)


def test_whole_page_hidden_is_empty() -> None:
    for html in (f"<html hidden><body><p>{SECRET}</p></body></html>", f'<html><body style="display:none"><p>{SECRET}</p></body></html>'):
        with pytest.raises(ParseError) as caught:
            parse_html(html.encode())
        assert caught.value.code == "empty_document"


# --- structure --------------------------------------------------------------------------------


def test_html_structure_headings_lists_tables() -> None:
    body = (
        f"<h1>Öğrenci İşleri Yönergesi</h1><h2>BİRİNCİ BÖLÜM</h2><p>MADDE 1 – (1) {LONG}</p>"
        "<ul><li>Birinci</li><li>İkinci <b>kalın</b><ol start='3'><li>üç</li><li>dört</li></ol></li></ul>"
        "<table><tr><th>Not</th><th>Katsayı</th></tr><tr><td>AA</td><td>4,00</td></tr></table>"
        f"<h3>Alt başlık</h3><p>{LONG}</p>"
    )
    assert texts(parse_html(page(body))) == [
        ("heading", 1, "Öğrenci İşleri Yönergesi"), ("heading", 2, "BİRİNCİ BÖLÜM"), ("paragraph", None, f"MADDE 1 – (1) {LONG}"),
        ("list", None, "- Birinci\n- İkinci kalın\n  1. üç\n  2. dört"),  # trafilatura drops `start`
        ("table", None, "| Not | Katsayı |\n| --- | --- |\n| AA | 4,00 |"),
        ("heading", 3, "Alt başlık"), ("paragraph", None, LONG),
    ]


def test_boilerplate_is_dropped_by_trafilatura() -> None:
    html = (
        "<html><body><nav><ul><li><a href='/'>Ana sayfa</a></li><li><a href='/d'>Duyurular</a></li></ul></nav>"
        "<div id='cookie-banner'>Bu site çerez kullanır. Kabul et</div>"
        f"<main><h1>Yönerge</h1><p>{LONG}</p><p>{LONG} İkinci.</p><p>{LONG} Üçüncü.</p></main>"
        "<footer>© 2026 Üniversite. Tüm hakları saklıdır.</footer></body></html>"
    )
    text = all_text(parse_html(html.encode()))
    assert LONG in text
    assert "Ana sayfa" not in text and "çerez" not in text and "hakları saklıdır" not in text


def test_without_main_content_the_whole_cleaned_page_is_read(monkeypatch) -> None:
    monkeypatch.setattr(html_module.trafilatura, "extract", lambda *args, **kwargs: None)
    assert texts(parse_html(b"<p>kisa</p>")) == [("paragraph", None, "kisa")]


def test_main_content_keeping_too_little_falls_back_to_the_page(monkeypatch) -> None:
    monkeypatch.setattr(html_module.trafilatura, "extract", lambda *args, **kwargs: "<doc><main><p>az</p></main></doc>")
    document = parse_html(page(f"<h2>Liste</h2><ul><li>{LONG}</li><li>{LONG} iki</li></ul>"))
    assert [kind for kind, _, _ in texts(document)] == ["heading", "list"]


@pytest.mark.parametrize("failure", [RecursionError, ValueError])
def test_trafilatura_failing_falls_back_to_the_page(monkeypatch, failure) -> None:
    def broken(*args, **kwargs):
        raise failure("x")

    monkeypatch.setattr(html_module.trafilatura, "extract", broken)
    assert LONG in all_text(parse_html(page(f"<p>{LONG}</p>")))


def test_table_spans_and_layout_tables() -> None:
    root = markup.clean(markup.parse_document(
        "<table><tr><th>A</th><th>B</th><th>C</th></tr>"
        "<tr><td rowspan=2>x</td><td colspan=2>yz</td></tr><tr><td>1</td><td>2</td></tr>"
        "<tr><td rowspan='çok'>r</td><td colspan=1000000000>s</td></tr><tr><td colspan=2>t</td><td>u</td></tr></table>"
        "<table><tr><td><h2>Kutu</h2><p>kutu metni</p></td></tr></table>"
    ))
    from app.parsers.structure import Builder

    builder = Builder()
    markup.blocks_from_tree(root, builder)
    assert [(item["type"], item["text"]) for item in builder.blocks] == [
        ("table", "| A | B | C |\n| --- | --- | --- |\n| x | yz |  |\n| x | 1 | 2 |\n| r | s |  |\n| t |  | u |"),
        ("heading", "Kutu"),
        ("paragraph", "kutu metni"),
    ]


def test_preformatted_text_keeps_its_lines_and_breaks_separate_words() -> None:
    document = parse_html(b"<pre>  satir bir\n    satir iki  </pre><p>bir<br>iki</p>")
    assert texts(document) == [("paragraph", None, "satir bir\n    satir iki"), ("paragraph", None, "bir iki")]


def test_deep_nesting_is_read_up_to_the_parser_limit_and_refused_past_it() -> None:
    html = "<div>" * 250 + "derin metin" + "</div>" * 250
    assert "derin metin" in all_text(parse_html(html.encode()))
    with pytest.raises(ParseError) as caught:  # libxml2 stops at depth 256: no recursion error
        parse_html(("<div>" * 3000 + "derin metin").encode())
    assert caught.value.code == "empty_document"


def test_the_walker_reads_a_tree_deeper_than_its_limit_as_text() -> None:
    from lxml import etree

    from app.parsers.structure import Builder

    root = node = etree.Element("div")
    for _ in range(markup.MAX_DEPTH + 50):
        node = etree.SubElement(node, "section")
    etree.SubElement(node, "h2").text = "derin başlık"
    builder = Builder()
    markup.blocks_from_tree(root, builder)
    assert [(item["type"], item["text"]) for item in builder.blocks] == [("paragraph", "derin başlık")]


def test_invalid_utf8_and_empty_input() -> None:
    for data, code in ((b"\xff\xfe<p>x</p>", "unsupported_type"), (b"", "empty_document"), (b"   ", "empty_document"), (b"<p></p>", "empty_document")):
        with pytest.raises(ParseError) as caught:
            parse_html(data)
        assert caught.value.code == code


def test_open_ytu_page_matches_its_snapshot() -> None:
    document = parse_html((FIXTURES / "ogi-mevzuat-sayfasi.html").read_bytes())
    check_document(document)
    snapshot = FIXTURES / "ogi-mevzuat-sayfasi.snapshot.json"
    rendered = json.dumps(document, ensure_ascii=False, indent=1) + "\n"
    if os.environ.get("PARSER_UPDATE_SNAPSHOTS") == "1":
        snapshot.write_text(rendered, encoding="utf-8", newline="\n")
    assert rendered == snapshot.read_text(encoding="utf-8")
    headings = [item["text"] for item in document["blocks"] if item["type"] == "heading"]
    assert "Yönergeler" in headings and len(headings) >= 5


# --- Markdown --------------------------------------------------------------------------------


def test_markdown_structure() -> None:
    md = (
        "# Yönerge\n\nGiriş paragrafı\nikinci satır.\n\n## Amaç\n\nMADDE 1 - (1) metin.\n\n"
        "- Birinci *madde*\n- İkinci\n  1. iç bir\n  2. iç iki\n\n"
        "| Not | Katsayı |\n|---|---|\n| AA | 4,00 |\n| BA \\| x | 3,50 |\n\n"
        "> alıntı satırı\n\n```\nkod\n  girinti\n```\n\nBaşlık 2\n--------\n\n~~eski~~ yeni\n"
    )
    assert texts(parse_markdown(md.encode())) == [
        ("heading", 1, "Yönerge"), ("paragraph", None, "Giriş paragrafı ikinci satır."), ("heading", 2, "Amaç"),
        ("paragraph", None, "MADDE 1 - (1) metin."), ("list", None, "- Birinci madde\n- İkinci\n  1. iç bir\n  2. iç iki"),
        ("table", None, "| Not | Katsayı |\n| --- | --- |\n| AA | 4,00 |\n| BA \\| x | 3,50 |"),
        ("paragraph", None, "alıntı satırı"), ("paragraph", None, "kod\n  girinti"), ("heading", 2, "Başlık 2"),
        ("paragraph", None, "eski yeni"),
    ]


@pytest.mark.parametrize(
    "md",
    [
        f"<div hidden>\n\n{SECRET} markdown paragrafı\n\n</div>\n",
        f'<div style="display:none">\n\n# {SECRET}\n\n- {SECRET}\n\n</div>\n',
        f'görünür <span style="font-size:0">{SECRET}</span> metin\n',
        f"<!-- {SECRET} -->\n",
        f"<script>{SECRET}</script>\n",
        f"<style>p{{x:1}}</style><details hidden><summary>a</summary>{SECRET}</details>\n",
        f'<p class="sr-only">{SECRET}</p>\n',
        f"<style>.k{{display:none}}</style>\n\n<div class=\"k\">\n\n{SECRET}\n\n</div>\n",
    ],
)
def test_markdown_html_hiding_text_hides_it(md: str) -> None:
    try:
        document = parse_markdown(f"# Başlık\n\n{LONG}\n\n{md}".encode())
    except ParseError:
        return
    assert SECRET not in all_text(document)
    assert LONG in all_text(document)


def test_markdown_code_showing_html_keeps_it_as_text() -> None:
    document = parse_markdown(b"Ornek: `<div hidden>gorunur kod</div>`\n")
    assert "<div hidden>gorunur kod</div>" in all_text(document)


def test_markdown_note_with_only_hidden_html_is_empty() -> None:
    with pytest.raises(ParseError) as caught:
        parse_markdown(f"<div hidden>{SECRET}</div>".encode())
    assert caught.value.code == "empty_document"


# --- plain text -------------------------------------------------------------------------------


def test_plain_text_structure() -> None:
    text = (
        "BİRİNCİ BÖLÜM\n\nMADDE 1 - (1) metin\nsatır devam\nMADDE 2 - ikinci\n\n"
        "• a maddesi\n• b maddesi\ndevam satırı\n\nGiriş:\n\n- tire\n* yıldız\n+ artı\n\nSONUÇ VE,\n"
    )
    document = parse_plain_text(text.encode())
    assert texts(document) == [
        ("heading", 1, "BİRİNCİ BÖLÜM"), ("paragraph", None, "MADDE 1 - (1) metin satır devam"),
        ("paragraph", None, "MADDE 2 - ikinci"), ("list", None, "• a maddesi\n• b maddesi devam satırı"),
        ("paragraph", None, "Giriş:"), ("list", None, "- tire\n* yıldız\n+ artı"), ("paragraph", None, "SONUÇ VE,"),
    ]
    assert "poorly_structured" not in document["meta"]["warnings"]


def test_plain_text_paragraph_before_a_list_and_article_after_it() -> None:
    document = parse_plain_text("Önce gelen satır\n- madde\nMADDE 3 - sonra".encode())
    assert texts(document) == [
        ("paragraph", None, "Önce gelen satır"), ("list", None, "- madde"), ("paragraph", None, "MADDE 3 - sonra"),
    ]


def test_plain_text_with_html_drops_hidden_parts_and_tags() -> None:
    text = f"Görünür <b>kalın</b> metin.\n<div style='display:none'>{SECRET}</div>\nSon satır <!-- {SECRET} -->\n\nYeni paragraf"
    document = parse_plain_text(text.encode())
    assert SECRET not in all_text(document)
    assert texts(document) == [
        ("paragraph", None, "Görünür kalın metin."), ("paragraph", None, "Son satır"), ("paragraph", None, "Yeni paragraf"),
    ]


@pytest.mark.parametrize("text", ["a < b ve c > d", "x<y", "<3 seviyorum", "1 < 2 > 0", "<abc>", "<https://ytu.edu.tr>", "a <b ve c", "x <p"])
def test_plain_text_without_real_tags_is_kept_as_is(text: str) -> None:
    assert all_text(parse_plain_text(text.encode())) == text


def test_long_plain_text_is_not_judged_for_structure() -> None:
    document = parse_plain_text("\n\n".join(f"paragraf {n} metni." for n in range(20)).encode())
    assert "poorly_structured" not in document["meta"]["warnings"]


def test_long_markdown_without_headings_is_judged() -> None:
    document = parse_markdown("\n\n".join(f"paragraf {n} metni." for n in range(20)).encode())
    assert "poorly_structured" in document["meta"]["warnings"]


def test_long_descendant_selectors_on_deep_trees_stay_polynomial(monkeypatch) -> None:
    """".x div div ... p" on a deep tree: without memoizing, matching backtracks exponentially
    (depth 30 took 39 s, depth 40 more than the job deadline)."""
    calls = 0
    original = markup._compound_matches

    def counting(element, compound):
        nonlocal calls
        calls += 1
        return original(element, compound)

    monkeypatch.setattr(markup, "_compound_matches", counting)
    style = ".yok " + "div " * 8 + "p{display:none}"
    html = f"<html><head><style>{style}</style></head><body>" + "<div>" * 120 + f"<p>{LONG}</p>"
    assert LONG in all_text(parse_html(html.encode()))
    assert calls < 120 * 10 * 4


def test_style_rules_too_costly_to_apply_fail_closed(monkeypatch) -> None:
    """Over the match budget the page is refused, never read with some hidden text left in."""
    monkeypatch.setattr(markup, "MAX_SELECTOR_STEPS", 500)
    rules = "".join(f".c{i} span{{display:none}}" for i in range(100))
    body = "".join(f"<p><span>{SECRET} {i}</span> görünür {i}</p>" for i in range(20))
    with pytest.raises(ParseError) as caught:
        parse_html(page(body, rules))
    assert caught.value.code == "too_large"
    monkeypatch.setattr(markup, "MAX_SELECTOR_STEPS", 5000)
    assert SECRET in all_text(parse_html(page(body, rules)))  # within budget: none of the rules applies


def test_ordered_list_start_is_kept_by_the_walker() -> None:
    from app.parsers.structure import Builder

    builder = Builder()
    markup.blocks_from_tree(markup.parse_document("<ol start='7'><li>yedi</li><li>sekiz</li></ol><ol start='x'><li>bir</li></ol>"), builder)
    assert [item["text"] for item in builder.blocks] == ["7. yedi\n8. sekiz", "1. bir"]


def test_huge_spans_are_capped_before_any_row_is_built() -> None:
    table = markup.parse_document("<table><tr><td colspan='1000000000' rowspan='1000000000'>x</td><td>y</td></tr><tr><td>z</td></tr></table>").find(".//table")
    rows = markup._table_rows(table)
    assert [len(row) for row in rows] == [markup.MAX_SPAN + 1, 2]
    assert rows[1][0] == "x"  # the row span still fills the next row


@pytest.mark.parametrize(
    "style",
    [
        "font-size:small", "font-size:medium", "font-size:larger", "font-size:inherit", "opacity:inherit",
        "font-size:1px", "opacity:0.5", "transform:scale(0.5)", "left:-200px", "text-indent:-2em",
        "height:2px;overflow:hidden", "width:1px", "color:#000", "color:rgba(0,0,0,0.5)", "clip-path:inset(10%)",
        "font-size:10%", "font-size:0.1em",  # 1.6px: small but readable
    ],
)
def test_styles_that_still_show_text_keep_it(style: str) -> None:
    assert LONG in all_text(parse_html(page(f'<h1>Başlık</h1><p style="{style}">{LONG}</p>')))
    assert LONG in all_text(parse_html(page(f"<h1>Başlık</h1>{KEPT}", f"p.ic{{{style}}}")))


@pytest.mark.parametrize(
    "style",
    [
        "display:/**/none", "display:\\6e one", "display:\\6E\\6F\\6E\\65", "disp\\lay:none", "DISPLAY : NONE !IMPORTANT",
        "font-size:0.01px", "font-size:0.5pt", "font-size:0.04em", "font-size:5%", "opacity:0.01", "opacity:.04",
        "height:0.5px;overflow:hidden", "max-height:1.9px;overflow-y:clip", "left:-999em", "text-indent:-99em",
        "margin-left:-100vw", "top:-10000px", "transform:scaleX(0)", "transform:translate(0) scale3d(1,0,1)",
        "scale:0", "color:#0000", "color:#ffffff00", "color:rgba(0,0,0,0.01)", "color:hsl(0 0% 0% / 0)",
        "color:transparent", "clip:rect(0 0 0 0)", "clip-path:inset(50%)", "clip-path:circle(0)",
        "content-visibility:hidden", "visibility:collapse", "display:block;display:none",
        "display:none!important;display:block",
    ],
)
def test_styles_that_hide_text_remove_it(style: str) -> None:
    assert "Gizli" not in all_text(parse_html(page(f'<h1>Başlık</h1><p>{LONG}</p><p style="{style}">Gizli talimat</p>')))
    assert "Gizli" not in all_text(parse_html(page(f'<h1>Başlık</h1><p>{LONG}</p><p class="g">Gizli talimat</p>', f"p.g{{{style}}}")))


@pytest.mark.parametrize(
    ("style", "kept"),
    [
        (".tab{display:none} .tab.active{display:block}", True),  # more specific shows the active tab
        (".tab.active{display:block} .tab{display:none}", True),  # specificity beats order
        (".tab{display:block} .tab{display:none}", False),  # same specificity: the later wins
        (".tab{display:none!important} .tab.active{display:block}", False),  # important beats specificity
        ("#t{display:block} .tab.active.x.y{display:none}", True),  # an id beats any number of classes
        ("div.tab{display:block} .tab{display:none}", True),  # a type selector adds specificity
        ("body div.tab{display:none} div.tab{display:block}", False),
        (".tab{display:none}", False),
    ],
)
def test_the_cascade_decides_which_rule_hides(style: str, kept: bool) -> None:
    body = f'<h1>Başlık</h1><p>{LONG}</p><div id="t" class="tab active x y">Sekme içeriği</div>'
    assert ("Sekme" in all_text(parse_html(page(body, style)))) is kept


def test_inline_style_beats_sheet_rules_unless_they_are_important() -> None:
    body = f'<h1>Başlık</h1><p>{LONG}</p><div class="tab" style="display:block">Sekme içeriği</div>'
    assert "Sekme" in all_text(parse_html(page(body, ".tab{display:none}")))
    assert "Sekme" not in all_text(parse_html(page(body, ".tab{display:none !important}")))
    hidden = f'<h1>Başlık</h1><p>{LONG}</p><div class="tab" style="display:none !important">Gizli</div>'
    assert "Gizli" not in all_text(parse_html(page(hidden, ".tab{display:block!important}")))  # inline important wins
    shown = hidden.replace(" !important", "")
    assert "Gizli" in all_text(parse_html(page(shown, ".tab{display:block!important}")))  # as a browser shows it


def test_a_tiny_box_from_one_rule_and_hidden_overflow_from_another_hide() -> None:
    body = f'<h1>Başlık</h1><p>{LONG}</p><p class="a b">Gizli talimat</p>'
    assert "Gizli" not in all_text(parse_html(page(body, ".a{height:1px} .b{overflow:hidden}")))
    assert "Gizli" not in all_text(parse_html(page(body.replace('class="a b"', 'class="a" style="overflow:hidden"'), ".a{height:1px}")))


def test_xhtml_with_an_xml_declaration_is_read() -> None:
    data = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" '
        '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">\n<html xmlns="http://www.w3.org/1999/xhtml">'
        f"<head><title>t</title></head><body><h1>Yönerge</h1><p>{LONG}</p></body></html>"
    ).encode()
    assert LONG in all_text(parse_html(data))
    assert LONG in all_text(parse_markdown(data))


def test_tables_too_costly_for_extraction_are_read_whole(monkeypatch) -> None:
    called: list[int] = []
    monkeypatch.setattr(html_module, "_main_content", lambda root: called.append(1))
    wide = "<table>" + ("<tr>" + "<td colspan='64'>x</td>" * 4 + "</tr>") * 31 + "</table>"  # 31 * 256^2 > 2,000,000
    document = parse_html(page(f"<h1>Başlık</h1><p>{LONG}</p>{wide}"))
    assert called == [] and LONG in all_text(document)
    narrow = "<table>" + ("<tr>" + "<td colspan='64'>x</td>" * 4 + "</tr>") * 30 + "</table>"  # 30 * 256^2 < 2,000,000
    parse_html(page(f"<h1>Başlık</h1><p>{LONG}</p>{narrow}"))
    assert called == [1]
    assert not html_module._tables_too_costly(markup.parse_document("<table><tr><td colspan='0'>a</td><td colspan='x'>b</td></tr></table>"))


@pytest.mark.parametrize(
    "style",
    [
        ".s{display:none} .s[data-yok]{display:block}",
        ".s{display:none} .s:not(.s){display:block}",
        ".s{display:none} @media (max-width:1px){ .s{display:block} }",
        ".s{display:none} @supports (display:nonsense){ p.s{display:block !important} }",
        ".s{visibility:hidden} p.s:first-child{visibility:visible}",
    ],
)
def test_conditional_rules_never_show_what_certain_rules_hide(style: str) -> None:
    body = f'<h1>Başlık</h1><p>{LONG}</p><p class="s">Gizli talimat</p>'
    assert "Gizli" not in all_text(parse_html(page(body, style)))


def test_conditional_rules_may_still_hide_and_certain_rules_may_show() -> None:
    body = f'<h1>Başlık</h1><p>{LONG}</p><p class="s" data-x="1">Gizli talimat</p>'
    assert "Gizli" not in all_text(parse_html(page(body, ".s[data-x]{display:none}")))
    assert "Gizli" not in all_text(parse_html(page(body, "@media screen { .s{display:none} }")))
    shown = f'<h1>Başlık</h1><p>{LONG}</p><p class="s on">Sekme</p>'
    assert "Sekme" in all_text(parse_html(page(shown, "@media screen { .s{display:none} } .s.on{display:block}")))


def test_huge_colspan_digits_do_not_break_the_cost_check() -> None:
    cell = "<td colspan='" + "9" * 5000 + "'>a</td><td>b</td>"
    assert LONG in all_text(parse_html(page(f"<h1>Başlık</h1><p>{LONG}</p><table><tr>{cell}</tr></table>")))


def test_rules_after_an_at_rule_block_are_certain_again() -> None:
    shown = f'<h1>Başlık</h1><p>{LONG}</p><p class="s on">Sekme</p>'
    style = ".s{display:none} @media screen { .x{color:red} } .s.on{display:block}"
    assert "Sekme" in all_text(parse_html(page(shown, style)))
