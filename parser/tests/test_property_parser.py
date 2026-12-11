# covers: ARC-010, ING-012
"""Property tests for the sandbox's inputs: the wire protocol and the plain text parser (CON-031)."""

from __future__ import annotations

import json

from hypothesis import given
from hypothesis import strategies as st

from app.blocks import check_document
from app.errors import ParseError
from app.parsers.text import parse_plain_text
from app.protocol import ERROR_CODES, MAX_HEADER_BYTES, ProtocolError, decode_header, parse_request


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
