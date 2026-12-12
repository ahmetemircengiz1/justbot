# covers: ARC-010, ING-012, ING-020, ING-022, ING-023, SEC-071
"""Property tests for the sandbox's inputs: the wire protocol and every parser (CON-031); hidden
HTML text never reaching the output whatever surrounds it."""

from __future__ import annotations

import json

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from app.blocks import check_document
from app.errors import ParseError
from app.parsers.docx import parse_docx
from app.parsers.html import parse_html
from app.parsers.markup import has_markup
from app.parsers.pdf import parse_pdf
from app.parsers.text import parse_markdown, parse_plain_text
from app.protocol import ERROR_CODES, MAX_HEADER_BYTES, ProtocolError, decode_header, parse_request
from tests.docx_fixtures import make_docx, p, run, tbl, tc
from tests.pdf_fixtures import Grid, Text, lines, make_pdf


@given(st.binary(max_size=MAX_HEADER_BYTES + 10))
def test_any_line_decodes_or_raises_protocol_error(line):
    try:
        header = decode_header(line)
    except ProtocolError:
        return
    try:
        parse_request(header, 1000)
    except ProtocolError:
        pass


@given(st.dictionaries(st.text(max_size=8), st.one_of(st.none(), st.integers(), st.text(max_size=8), st.booleans()), max_size=5))
def test_any_header_object_parses_or_raises_protocol_error(fields):
    line = json.dumps({**fields, "v": 1}).encode() + b"\n"
    try:
        op, kind, size = parse_request(decode_header(line), 1000)
    except ProtocolError:
        return
    assert op in {"ping", "parse", "too_large"}


@given(st.binary(max_size=2000))
def test_text_parser_never_raises_anything_but_parse_error(data):
    try:
        document = parse_plain_text(data)
    except ParseError as error:
        assert error.code in ERROR_CODES
        return
    check_document(document)


@given(st.text(max_size=2000))
def test_text_parser_keeps_every_non_space_character(text):
    """Without HTML in it, plain text loses no character (HTML is read as a page: tags dropped)."""
    if has_markup(text):
        return
    try:
        document = parse_plain_text(text.encode("utf-8", "surrogatepass"))
    except (ParseError, UnicodeEncodeError):
        return
    kept = "".join(b["text"] for b in document["blocks"])
    source = text.removeprefix("\ufeff")
    assert sorted(c for c in kept if not c.isspace()) == sorted(c for c in source if not c.isspace())


VALID_PDF = make_pdf(
    [
        [*lines(["BİRİNCİ BÖLÜM", "MADDE 1 – (1) Öğrenci kayıt işlemleri ka-", "yıt süreci"]), Grid(72, 600, [120, 60], 20, [["Ders", "Kredi"], ["Fizik", "3"]])],
        [Text(72, 700, "İkinci sayfa")],
    ]
)


def assert_document_or_code(data: bytes, parser=parse_pdf) -> None:
    try:
        document = parser(data)
    except ParseError as error:
        assert error.code in ERROR_CODES
        return
    check_document(document)


@given(st.binary(max_size=3000))
@example(b"")
def test_pdf_parser_on_any_bytes_answers_a_document_or_a_code(data):
    assert_document_or_code(b"%PDF-1.7\n" + data)


@settings(suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(st.tuples(st.integers(0, len(VALID_PDF) - 1), st.integers(0, 255)), min_size=1, max_size=20),
    st.integers(1, len(VALID_PDF)),
)
@example(flips=[(128, 1)], cut=1267)  # a page that will not load: corrupt_document, not internal
def test_damaged_pdf_answers_a_document_or_a_code(flips, cut):
    data = bytearray(VALID_PDF)
    for position, value in flips:
        data[position] = value
    assert_document_or_code(bytes(data[:cut]))


# --- HTML, Markdown, DOCX --------------------------------------------------------------------

SECRET = "QZXSECRETQZX"
_words = st.text(alphabet="abcçdefgğhıijklmnoöprsştuüvyz ABCÇİĞÖŞÜ0123456789.,;:-()", min_size=1, max_size=30)
_tags = st.sampled_from(["div", "p", "span", "b", "section", "li", "ul", "ol", "table", "tr", "td", "th", "h1", "h3", "pre", "a", "br", "main", "nav", "blockquote"])
_attrs = st.sampled_from(["", ' class="x"', ' id="y"', ' style="color:red"', ' hidden', ' style="display:none"', ' aria-hidden="true"', ' colspan="3"', ' rowspan="0"', ' start="x"'])
_html = st.recursive(
    _words.map(lambda text: text.replace("<", "")),
    lambda inner: st.tuples(_tags, _attrs, st.lists(inner, max_size=4)).map(lambda t: f"<{t[0]}{t[1]}>{''.join(t[2])}</{t[0]}>"),
    max_leaves=25,
)
_noise = st.text(alphabet="<>/!-=\"' abcdpstyle:none{}.#*", max_size=60)


@given(st.one_of(_html, _noise, st.text(max_size=300)))
def test_html_parser_on_any_markup_answers_a_document_or_a_code(html):
    assert_document_or_code(html.encode("utf-8", "surrogatepass"), parse_html)


@given(st.binary(max_size=1500))
def test_html_parser_on_any_bytes_answers_a_document_or_a_code(data):
    assert_document_or_code(data, parse_html)


@given(st.one_of(st.text(max_size=400), st.lists(st.sampled_from(["# h", "## h2", "- a", "1. b", "  - c", "| a | b |", "|---|---|", "> q", "```", "<div hidden>", "</div>", "<!--", "-->", "***", "x", ""]), max_size=30).map("\n".join)))
def test_markdown_parser_on_any_text_answers_a_document_or_a_code(text):
    assert_document_or_code(text.encode("utf-8", "replace"), parse_markdown)


HIDING = [
    lambda s: f'<div style="display:none">{s}</div>',
    lambda s: f"<span hidden>{s}</span>",
    lambda s: f'<p aria-hidden="true">{s}</p>',
    lambda s: f'<p style="font-size:0px">{s}</p>',
    lambda s: f'<p style="opacity: 0">{s}</p>',
    lambda s: f'<div class="sr-only"><p>{s}</p></div>',
    lambda s: f'<p class="gizle">{s}</p>',
    lambda s: f"<!-- {s} -->",
    lambda s: f"<script>{s}</script>",
    lambda s: f"<template>{s}</template>",
    lambda s: f'<div style="display:none"><table><tr><td>{s}</td><td>b</td></tr></table></div>',
    lambda s: f'<ul><li hidden>{s}</li><li>görünür</li></ul>',
]


@settings(suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(_html, min_size=1, max_size=4),
    st.integers(0, len(HIDING) - 1),
    st.integers(0, 4),
    st.sampled_from(["div", "section", "td", "li", "blockquote", "p"]),
)
def test_hidden_html_text_never_reaches_the_output(visible, hiding, position, wrapper):
    parts = list(visible)
    parts.insert(min(position, len(parts)), f"<{wrapper}>{HIDING[hiding](SECRET)}</{wrapper}>")
    page = "<html><head><style>.gizle{display:none}</style></head><body>" + "".join(parts) + "</body></html>"
    for parser, data in ((parse_html, page), (parse_markdown, page), (parse_plain_text, page)):
        try:
            document = parser(data.encode())
        except ParseError as error:
            assert error.code in ERROR_CODES
            continue
        assert SECRET not in "".join(item["text"] for item in document["blocks"])


_runs = st.lists(st.tuples(_words, st.booleans(), st.sampled_from([None, True, False])), min_size=1, max_size=4)
_paragraphs = st.lists(
    st.tuples(_runs, st.sampled_from([None, "Balk1", "Balk2", "Yok"]), st.sampled_from([None, (1, 0), (1, 1), (2, 0), (3, 0), (9, 0)])),
    min_size=1, max_size=8,
)


def _body(paragraphs, table: bool) -> str:
    """Hidden runs carry SECRET, so their text cannot be confused with visible text."""
    out = "".join(
        p(*(run(SECRET + text if vanish else text, bold=bold, vanish=vanish) for text, bold, vanish in runs), style=style, num=num)
        for runs, style, num in paragraphs
    )
    return out + (tbl(["a", "b"], [tc("c", merge="restart"), "d"], [tc(merge="continue"), "e"]) if table else "")


@given(_paragraphs, st.booleans())
def test_docx_parser_on_generated_documents_hides_vanished_runs(paragraphs, table):
    try:
        document = parse_docx(make_docx(_body(paragraphs, table)))
    except ParseError as error:
        assert error.code == "empty_document"
        return
    check_document(document)
    assert SECRET not in "".join(item["text"] for item in document["blocks"])


VALID_DOCX = make_docx(_body([([("Başlık", True, None)], "Balk1", None), ([("metin satırı", False, None)], None, (1, 0))], True))


@settings(suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(st.tuples(st.integers(0, len(VALID_DOCX) - 1), st.integers(0, 255)), min_size=1, max_size=20),
    st.integers(1, len(VALID_DOCX)),
)
@example(flips=[(322, 0)], cut=2154)  # a broken deflate stream: zlib.error, corrupt_document
def test_damaged_docx_answers_a_document_or_a_code(flips, cut):
    data = bytearray(VALID_DOCX)
    for position, value in flips:
        data[position] = value
    assert_document_or_code(bytes(data[:cut]), parse_docx)


@given(st.binary(max_size=2000))
def test_docx_parser_on_any_bytes_answers_a_document_or_a_code(data):
    assert_document_or_code(b"PK\x03\x04" + data, parse_docx)


_CSS_PIECES = st.sampled_from(
    ["display", "visibility", "font-size", "opacity", "color", "transform", "scale", "left", "text-indent", "clip",
     "clip-path", "height", "overflow", ":", ";", "!important", "none", "0", "-1e9", "0.01px", "%", "em", "rgba(",
     "hsl(", "/", ",", ")", "scale3d(", "inset(", "#0000", "\\6e ", "/*", "*/", " ", "\\", "\U0001f600"]
)


@given(st.one_of(st.text(max_size=200), st.lists(_CSS_PIECES, max_size=40).map("".join)))
def test_any_style_text_is_judged_without_error(block: str) -> None:
    from app.parsers import css

    values = css.declarations(block)
    assert all(name in css.RELEVANT for name in values)
    assert isinstance(css.declares_hiding(block), bool)
    assert css.declares_hiding(block) == css.hides({name: value for name, (value, _) in values.items()})
