# covers: ARC-010, ING-012
"""The supervisor over a real socket on 127.0.0.1."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from collections.abc import Iterator

import pytest

from app.config import Limits, Settings

pytestmark = pytest.mark.posix

if os.name == "posix":
    import app.server as server_module
    from app.server import Server


@pytest.fixture
def served(tmp_path) -> Iterator[tuple[int, Server]]:
    settings = Settings(
        port=0,
        read_timeout_seconds=2,
        work_root=str(tmp_path),
        reap_strays=False,
        limits=Limits(timeout_seconds=5, max_input_bytes=64 * 1024),
    )
    server = Server(settings, host="127.0.0.1")
    port = server.bind()
    stop = threading.Event()
    thread = threading.Thread(target=server.serve_forever, args=(stop,), daemon=True)
    thread.start()
    yield port, server
    stop.set()
    thread.join(timeout=5)
    server.close()


def exchange(port: int, payload: bytes, *, shutdown: bool = True) -> tuple[dict, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
        connection.sendall(payload)
        if shutdown:
            connection.shutdown(socket.SHUT_WR)
        data = bytearray()
        while chunk := connection.recv(65536):
            data += chunk
    ready, _, rest = bytes(data).partition(b"\n")
    assert json.loads(ready) == {"v": 1, "ready": True}  # always first, before the request is read
    if not rest:
        return {}, b""
    line, _, body = rest.partition(b"\n")
    return json.loads(line), body


def request(kind: str, data: bytes) -> bytes:
    return json.dumps({"v": 1, "op": "parse", "kind": kind, "size": len(data)}).encode() + b"\n" + data


def test_ping(served):
    port, _ = served
    assert exchange(port, b'{"v":1,"op":"ping"}\n') == ({"v": 1, "ok": True, "pong": True}, b"")


def test_parse_round_trip(served):
    port, _ = served
    header, body = exchange(port, request("txt", "Bir\n\nİki".encode()))
    assert header["ok"] is True and header["size"] == len(body)
    document = json.loads(body)
    assert [b["text"] for b in document["blocks"]] == ["Bir", "İki"]
    assert set(document) == {"blocks", "meta"}


def test_parse_failure_code(served):
    port, _ = served
    assert exchange(port, request("txt", b"   "))[0] == {"v": 1, "ok": False, "code": "empty_document"}


@pytest.mark.parametrize("payload", [b"garbage\n", b'{"v":1,"op":"exec"}\n', b'{"v":1,"op":"parse","kind":"exe","size":1}\nx', b"x" * 5000])
def test_bad_requests_are_internal(served, payload):
    port, _ = served
    assert exchange(port, payload)[0] == {"v": 1, "ok": False, "code": "internal"}


def test_over_the_input_cap_is_refused_without_reading(served):
    port, _ = served
    header = json.dumps({"v": 1, "op": "parse", "kind": "txt", "size": 64 * 1024 + 1}).encode() + b"\n"
    assert exchange(port, header, shutdown=False)[0] == {"v": 1, "ok": False, "code": "too_large"}


def test_closed_without_header_is_dropped(served):
    port, _ = served
    assert exchange(port, b"") == ({}, b"")
    assert exchange(port, b'{"v":1,"op":"ping"}\n')[0]["pong"] is True


@pytest.mark.parametrize("payload", [b'{"v":1,"op":"pi', request("txt", b"abc")[:-1], request("txt", b"abc") + b"extra"])
def test_short_or_long_bodies_are_dropped(served, payload):
    port, _ = served
    assert exchange(port, payload) == ({}, b"")


def test_slow_client_is_dropped_and_the_next_one_served(served):
    port, _ = served
    slow = socket.create_connection(("127.0.0.1", port), timeout=10)
    slow.sendall(b'{"v":1,"op":"parse","kind":"txt","size":10}\nabc')
    started = time.monotonic()
    assert exchange(port, b'{"v":1,"op":"ping"}\n')[0]["pong"] is True
    assert time.monotonic() - started < 5  # the read deadline (2 s) freed the supervisor
    received = bytearray()
    while chunk := slow.recv(100):
        received += chunk
    assert bytes(received) == b'{"v":1,"ready":true}\n'  # dropped without an answer
    slow.close()


def test_one_job_at_a_time(served):
    port, _ = served
    results: list[dict] = []

    def job() -> None:
        results.append(exchange(port, request("txt", b"ok"))[0])

    threads = [threading.Thread(target=job) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert len(results) == 5 and all(r["ok"] for r in results)


def test_a_failing_job_does_not_stop_the_service(served, monkeypatch):
    port, _ = served

    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(server_module, "run_child", broken)
    assert exchange(port, request("txt", b"x")) == ({}, b"")
    monkeypatch.undo()
    assert exchange(port, request("txt", b"x"))[0]["ok"] is True


def test_ready_comes_first_and_only_when_the_supervisor_is_free(served, monkeypatch):
    port, _ = served
    started = threading.Event()
    release = threading.Event()
    real = server_module.run_child

    def slow(*args, **kwargs):
        started.set()
        release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(server_module, "run_child", slow)
    first = threading.Thread(target=exchange, args=(port, request("txt", b"x")))
    first.start()
    assert started.wait(10)
    queued = socket.create_connection(("127.0.0.1", port), timeout=10)
    queued.settimeout(0.5)
    with pytest.raises(TimeoutError):
        queued.recv(100)  # no ready while the first job runs: queue time is not job time
    release.set()
    first.join(10)
    queued.settimeout(10)
    assert json.loads(queued.recv(100).split(b"\n")[0]) == {"v": 1, "ready": True}
    queued.close()


def test_an_unencodable_result_is_answered_internal(served, monkeypatch):
    from app.runner import Outcome

    port, _ = served
    lone = chr(0xD800)
    document = {"blocks": [{"type": "paragraph", "level": None, "text": lone, "page": None, "attrs": {}}], "meta": {}}
    monkeypatch.setattr(server_module, "run_child", lambda *a, **k: Outcome(document, None))
    assert exchange(port, request("txt", b"x"))[0] == {"v": 1, "ok": False, "code": "internal"}


def test_reader_hands_the_body_over_without_keeping_a_copy():
    left, right = socket.socketpair()
    with left, right:
        right.sendall(b'{"v":1}\nbody')
        reader = server_module._Reader(left, time.monotonic() + 5)
        assert reader.line() == b'{"v":1}\n'
        body = reader.exact(4)
        assert body == b"body" and reader._buffer == b""
