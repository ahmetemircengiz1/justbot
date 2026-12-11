# covers: ARC-010
from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.protocol import MAX_HEADER_BYTES, ProtocolError, decode_header, encode_header, parse_request


def test_round_trip():
    line = encode_header({"op": "parse", "kind": "txt", "size": 3})
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert parse_request(decode_header(line), 10) == ("parse", "txt", 3)


def test_ping():
    assert parse_request(decode_header(encode_header({"op": "ping"})), 10) == ("ping", None, 0)


def test_over_the_input_cap_is_answered_without_reading():
    assert parse_request({"v": 1, "op": "parse", "kind": "pdf", "size": 11}, 10) == ("too_large", "pdf", 11)
    assert parse_request({"v": 1, "op": "parse", "kind": "pdf", "size": 10}, 10) == ("parse", "pdf", 10)


@pytest.mark.parametrize(
    "line",
    [
        b'{"v":1,"op":"ping"}',  # unterminated
        b"not json\n",
        b"\xff\xfe\n",
        b"[1]\n",
        b'{"op":"ping"}\n',
        b'{"v":2,"op":"ping"}\n',
        b'{"v":1,"op":"ping","pad":"' + b"x" * MAX_HEADER_BYTES + b'"}\n',
    ],
)
def test_bad_header_lines(line):
    with pytest.raises(ProtocolError):
        decode_header(line)


@pytest.mark.parametrize(
    "header",
    [
        {"v": 1},
        {"v": 1, "op": "shell"},
        {"v": 1, "op": "parse", "kind": "exe", "size": 1},
        {"v": 1, "op": "parse", "kind": "txt"},
        {"v": 1, "op": "parse", "kind": "txt", "size": -1},
        {"v": 1, "op": "parse", "kind": "txt", "size": True},
        {"v": 1, "op": "parse", "kind": "txt", "size": 1.0},
        {"v": 1, "op": "parse", "kind": "txt", "size": "1"},
    ],
)
def test_bad_requests(header):
    with pytest.raises(ProtocolError):
        parse_request(header, 10)


def test_oversized_header_is_refused_on_encode():
    with pytest.raises(ProtocolError):
        encode_header({"pad": "x" * MAX_HEADER_BYTES})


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


@pytest.mark.parametrize("version", [True, 1.0, "1"])
def test_version_must_be_the_integer_one(version):
    with pytest.raises(ProtocolError):
        decode_header(json.dumps({"v": version, "op": "ping"}).encode() + b"\n")
