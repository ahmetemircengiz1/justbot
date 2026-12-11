# covers: ARC-010
from __future__ import annotations

import json

import pytest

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


@pytest.mark.parametrize("version", [True, 1.0, "1"])
def test_version_must_be_the_integer_one(version):
    with pytest.raises(ProtocolError):
        decode_header(json.dumps({"v": version, "op": "ping"}).encode() + b"\n")
