# covers: RAG-040, RAG-041, SEC-001
from __future__ import annotations

import dataclasses
import http.client
import json
import socket
import threading
import time
from collections.abc import Iterator

import pytest

from app.config import Settings
from app.server import RerankServer

SECRET = "s" * 40
AUTH = {"Authorization": f"Bearer {SECRET}", "Content-Type": "application/json"}


class Overlap:
    """Stand-in scorer: share of query words in the passage."""

    def __init__(self) -> None:
        self.fail = False
        self.calls = 0
        self.batches: list[int] = []
        self.delay_s = 0.0

    def score(self, query, passages):
        self.calls += 1
        self.batches.append(len(passages))
        time.sleep(self.delay_s)
        if self.fail:
            raise RuntimeError("secret passage text")
        words = set(query.lower().split())
        return [len(words & set(p.lower().split())) / len(words) for p in passages]


@pytest.fixture
def service() -> Iterator[tuple[RerankServer, Overlap]]:
    scorer = Overlap()
    server = RerankServer(dataclasses.replace(Settings(secret=SECRET), port=0), scorer, host="127.0.0.1")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, scorer
    server.shutdown()
    server.server_close()


def call(server, method, path, payload=None, headers=None, raw=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    data = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
    connection.request(method, path, body=data, headers=headers or {})
    response = connection.getresponse()
    status, text = response.status, response.read()
    connection.close()
    return status, json.loads(text) if text else None


def test_scores_come_back_in_input_order(service) -> None:
    server, _ = service
    status, answer = call(server, "POST", "/rerank", {"query": "staj defteri", "passages": ["yurt", "staj defteri", "staj"]}, AUTH)
    assert status == 200 and answer == {"scores": [0.0, 1.0, 0.5]}


@pytest.mark.parametrize("header", [None, "Bearer wrong", f"Bearer {SECRET}x", f"bearer {SECRET}", SECRET])
def test_without_the_secret_nothing_is_scored(service, header) -> None:
    server, scorer = service
    headers = {"Content-Type": "application/json"} | ({"Authorization": header} if header else {})
    status, answer = call(server, "POST", "/rerank", {"query": "q", "passages": ["p"]}, headers)
    assert status == 401 and answer == {"error": "unauthorized"} and scorer.calls == 0


def test_health_says_nothing_else_and_other_paths_are_404(service) -> None:
    server, _ = service
    assert call(server, "GET", "/health") == (200, {"status": "ok"})
    assert call(server, "GET", "/rerank")[0] == 404
    assert call(server, "POST", "/other", {"query": "q", "passages": ["p"]}, AUTH)[0] == 404


def test_bad_bodies_get_codes_and_the_model_is_not_touched(service) -> None:
    server, scorer = service
    assert call(server, "POST", "/rerank", raw=b"{", headers=AUTH) == (400, {"error": "invalid_json"})
    assert call(server, "POST", "/rerank", {"query": "q", "passages": []}, AUTH) == (400, {"error": "invalid_passages"})
    assert scorer.calls == 0


def test_an_oversized_body_is_refused_by_its_declared_length_unread(service) -> None:
    # Only the headers are sent: the server must answer 413 without waiting for (or reading) the body.
    server, scorer = service
    port = server.server_address[1]
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
        raw.sendall(
            f"POST /rerank HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {SECRET}\r\n"
            f"Content-Length: {server.settings.max_body_bytes + 1}\r\n\r\n".encode()
        )
        answer = b""
        while chunk := raw.recv(4096):  # the server closes after a refusal
            answer += chunk
    assert b" 413 " in answer.split(b"\r\n")[0] and answer.endswith(b'{"error": "too_large"}')
    assert scorer.calls == 0


def test_a_body_must_say_its_length(service) -> None:
    server, scorer = service
    port = server.server_address[1]
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
        raw.sendall(
            f"POST /rerank HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {SECRET}\r\n"
            "Transfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n".encode()
        )
        assert b" 411 " in raw.recv(1024).split(b"\r\n")[0]
    assert scorer.calls == 0


def test_a_failing_model_answers_a_code_never_its_message(service) -> None:
    server, scorer = service
    scorer.fail = True
    status, answer = call(server, "POST", "/rerank", {"query": "q", "passages": ["p"]}, AUTH)
    assert status == 500 and answer == {"error": "internal"}


def test_a_second_request_is_told_busy_instead_of_queueing(service) -> None:
    server, scorer = service
    assert server.model_lock.acquire()
    try:
        status, answer = call(server, "POST", "/rerank", {"query": "q", "passages": ["p"]}, AUTH)
    finally:
        server.model_lock.release()
    assert status == 503 and answer == {"error": "busy"} and scorer.calls == 0
    assert call(server, "POST", "/rerank", {"query": "q", "passages": ["q"]}, AUTH)[0] == 200


def test_passages_are_scored_in_batches_and_the_order_holds(service) -> None:
    server, scorer = service
    passages = [f"staj {i}" if i % 3 == 0 else f"yurt {i}" for i in range(10)]
    status, answer = call(server, "POST", "/rerank", {"query": "staj", "passages": passages, "budget_ms": 5000}, AUTH)
    assert status == 200 and scorer.batches == [4, 4, 2]
    assert answer == {"scores": [1.0 if i % 3 == 0 else 0.0 for i in range(10)]}


def test_past_the_budget_the_model_is_freed_and_the_answer_is_deadline(service) -> None:
    """The caller gave up: no more batches are scored, so the next question does not meet `busy`."""
    server, scorer = service
    scorer.delay_s = 0.15
    started = time.monotonic()
    status, answer = call(server, "POST", "/rerank", {"query": "q", "passages": ["p"] * 32, "budget_ms": 200}, AUTH)
    assert (status, answer) == (504, {"error": "deadline"})
    assert scorer.calls == 2 and time.monotonic() - started < 1  # 8 batches would take 1.2 s
    scorer.delay_s = 0
    assert server.model_lock.acquire(blocking=False)
    server.model_lock.release()
    assert call(server, "POST", "/rerank", {"query": "q", "passages": ["q"], "budget_ms": 200}, AUTH)[0] == 200


def test_the_server_names_no_version(service) -> None:
    server, _ = service
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    connection.request("GET", "/health")
    assert connection.getresponse().getheader("Server") == "reranker"
    connection.close()
