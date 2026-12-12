# covers: ARC-010, ING-012, ING-020, SEC-071
"""Property tests for the sandbox's inputs: the wire protocol, the plain text parser and the
PDF parser (CON-031)."""

from __future__ import annotations

import json

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from app.blocks import check_document
from app.errors import ParseError
from app.parsers.pdf import parse_pdf
from app.parsers.text import parse_plain_text
from app.protocol import ERROR_CODES, MAX_HEADER_BYTES, ProtocolError, decode_header, parse_request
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


def assert_document_or_code(data: bytes) -> None:
    try:
        document = parse_pdf(data)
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
