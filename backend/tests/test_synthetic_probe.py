"""The hourly synthetic checks (Spec 07 OPS-033): their judgements, without a network.
covers: OPS-033
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("synthetic_probe", ROOT / "deploy" / "synthetic" / "probe.py")
assert spec is not None and spec.loader is not None
probe = importlib.util.module_from_spec(spec)
sys.modules["synthetic_probe"] = probe
spec.loader.exec_module(probe)

GOOD_HEADERS = {
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
    "referrer-policy": "strict-origin-when-cross-origin",
}
PANEL_HEADERS = {**GOOD_HEADERS, "content-security-policy": "default-src 'self'; frame-ancestors 'none'"}
# Built, not written out: a literal "sk_live_..." reads as a Stripe key to the secret scan.
KEY = "sk_live_" + "0" * 24

ENV = {
    "API_HOST": "api.example.edu",
    "PANEL_HOST": "panel.example.edu",
    "JUSTBOT_SYNTHETIC_KEY": KEY,
    "JUSTBOT_SYNTHETIC_BOT": "bot_a",
    "JUSTBOT_SYNTHETIC_OTHER_BOT": "bot_b",
}


def answer(text: str = "Takvim web sitesinde yayımlanır [S1].", refusal: object = None) -> bytes:
    return json.dumps({"answer": text, "refusal": refusal, "citations": []}).encode()


class Edge:
    """A scripted edge: each route answers as told; every request is kept."""

    def __init__(self, **routes: object) -> None:
        self.routes = {
            "GET /health": probe.Reply(200, GOOD_HEADERS, b'{"status":"ok"}'),
            "GET /admin": probe.Reply(200, PANEL_HEADERS, b"<html></html>"),
            "POST /v1/bots/bot_a/messages": probe.Reply(200, GOOD_HEADERS, answer()),
            "POST /v1/bots/bot_b/messages": probe.Reply(404, GOOD_HEADERS, b"{}"),
        }
        self.routes.update(routes)  # type: ignore[arg-type]
        self.seen: list[tuple[str, str, dict[str, str]]] = []
        self.bodies: list[bytes] = []

    def __call__(self, method, url, headers, body):  # type: ignore[no-untyped-def]
        path = "/" + url.split("/", 3)[3]
        self.seen.append((method, url, dict(headers)))
        if body is not None:
            self.bodies.append(body)
        reply = self.routes[f"{method} {path}"]
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_all_checks_pass_on_a_healthy_edge(tmp_path, capsys) -> None:
    edge = Edge()
    code = probe.main({**ENV, "BACKUP_TEXTFILE_DIR": str(tmp_path)}, edge)
    assert code == 0
    metrics = (tmp_path / "justbot_synthetic.prom").read_text()
    for check in probe.CHECKS:
        assert f'justbot_synthetic_check_ok{{check="{check}"}} 1' in metrics
    assert "justbot_synthetic_last_run_timestamp_seconds " in metrics
    assert all(url.startswith("https://") for _, url, _ in edge.seen)
    out = capsys.readouterr()
    assert KEY not in out.out + out.err  # the key is never printed


def metrics_of(tmp_path) -> dict[str, int]:
    found = {}
    for line in (tmp_path / "justbot_synthetic.prom").read_text().splitlines():
        if line.startswith("justbot_synthetic_check_ok"):
            found[line.split('"')[1]] = int(line.rsplit(" ", 1)[1])
    return found


@pytest.mark.parametrize("status", [200, 201, 204])
def test_an_answer_from_the_other_tenant_s_bot_is_a_leak(tmp_path, status) -> None:
    edge = Edge(**{"POST /v1/bots/bot_b/messages": probe.Reply(status, GOOD_HEADERS, answer())})
    assert probe.main({**ENV, "BACKUP_TEXTFILE_DIR": str(tmp_path)}, edge) == 1
    assert metrics_of(tmp_path)["isolation"] == 0


@pytest.mark.parametrize(
    "reply",
    [
        probe.Reply(401, {}, b"{}"),  # a rotated key
        probe.Reply(403, {}, b"{}"),
        probe.Reply(429, {}, b"{}"),
        probe.Reply(503, {}, b"{}"),
        probe.Reply(522, {}, b""),  # the edge could not reach the origin
        TimeoutError(),
        ConnectionResetError(),
    ],
)
def test_an_outage_never_pages_as_a_leak(tmp_path, reply) -> None:
    edge = Edge(**{"POST /v1/bots/bot_b/messages": reply})
    assert probe.main({**ENV, "BACKUP_TEXTFILE_DIR": str(tmp_path)}, edge) == 1
    found = metrics_of(tmp_path)
    assert found["isolation"] == 1 and found["isolation_reach"] == 0


def test_the_other_institution_s_key_proves_its_bot_exists(tmp_path) -> None:
    env = {**ENV, "JUSTBOT_SYNTHETIC_OTHER_KEY": "sk_other_value", "BACKUP_TEXTFILE_DIR": str(tmp_path)}

    class ByKey(Edge):
        def __call__(self, method, url, headers, body):  # type: ignore[no-untyped-def]
            if url.endswith("/bot_b/messages") and "sk_other_value" in headers.get("Authorization", ""):
                self.seen.append((method, url, dict(headers)))
                return self.own
            return super().__call__(method, url, headers, body)

    edge = ByKey()
    edge.own = probe.Reply(200, {}, answer())
    assert probe.main(env, edge) == 0
    edge = ByKey()
    edge.own = probe.Reply(404, {}, b"{}")  # the other bot is gone: its 404 proves nothing
    assert probe.main(env, edge) == 1
    assert metrics_of(tmp_path) == {"headers": 1, "chat": 1, "isolation": 1, "isolation_reach": 0}


@pytest.mark.parametrize(
    ("reply", "ok"),
    [
        (probe.Reply(200, {}, answer()), True),
        (probe.Reply(200, {}, answer("", {"reason": "no_source", "message": "x"})), True),  # a refusal on purpose
        (probe.Reply(200, {}, answer("   ")), False),
        (probe.Reply(200, {}, b"not json"), False),
        (probe.Reply(200, {}, b"[]"), False),
        (probe.Reply(429, {}, answer()), False),
        (probe.Reply(503, {}, b"{}"), False),
    ],
)
def test_the_chat_check(reply, ok) -> None:
    assert probe.chat_ok(reply) is ok


@pytest.mark.parametrize("missing", list(GOOD_HEADERS))
def test_a_missing_security_header_fails(missing) -> None:
    headers = {k: v for k, v in GOOD_HEADERS.items() if k != missing}
    assert probe.header_problems(probe.Reply(200, headers, b""), html=False)


def test_a_server_version_or_framework_banner_fails() -> None:
    assert probe.header_problems(probe.Reply(200, {**GOOD_HEADERS, "server": "uvicorn/0.30"}, b""), html=False)
    assert probe.header_problems(probe.Reply(200, {**GOOD_HEADERS, "x-powered-by": "x"}, b""), html=False)
    assert not probe.header_problems(probe.Reply(200, {**GOOD_HEADERS, "server": "cloudflare"}, b""), html=False)
    # The panel's HTML has its own CSP, without default-src 'none'; the API's must have it.
    assert not probe.header_problems(probe.Reply(200, PANEL_HEADERS, b""), html=True)
    assert probe.header_problems(probe.Reply(200, PANEL_HEADERS, b""), html=False)


@pytest.mark.parametrize("error", [ConnectionResetError(), ValueError("bad"), RuntimeError("x")])
def test_any_error_fails_its_check_and_not_the_others(tmp_path, error) -> None:
    # Not only OSError: http.client's IncompleteRead and others must not leave an old file.
    (tmp_path / "justbot_synthetic.prom").write_text('justbot_synthetic_check_ok{check="headers"} 1\n')
    edge = Edge(**{"GET /admin": error, "POST /v1/bots/bot_a/messages": error})
    assert probe.main({**ENV, "BACKUP_TEXTFILE_DIR": str(tmp_path)}, edge) == 1
    assert metrics_of(tmp_path) == {"headers": 0, "chat": 0, "isolation": 1, "isolation_reach": 1}


def test_each_hour_asks_as_its_own_subject() -> None:
    edge = Edge()
    config = probe.Config.from_env(ENV)
    probe.run(config, edge, 3600 * 10)
    probe.run(config, edge, 3600 * 11)
    refs = {json.loads(b)["end_user_ref"] for b in edge.bodies}
    assert len(refs) == 2


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("API_HOST", ""),
        ("API_HOST", "api.example.edu/evil"),
        ("API_HOST", "localhost"),
        ("PANEL_HOST", "a b.example"),
        ("JUSTBOT_SYNTHETIC_KEY", "pk_public"),
        ("JUSTBOT_SYNTHETIC_BOT", "../admin"),
        ("JUSTBOT_SYNTHETIC_OTHER_BOT", "bot_a"),  # the same bot proves nothing about isolation
        ("JUSTBOT_SYNTHETIC_OTHER_KEY", KEY),  # the same key proves nothing either
        ("JUSTBOT_SYNTHETIC_OTHER_KEY", "sk_other   # B'nin anahtarı"),  # a comment copied into the value
        ("JUSTBOT_SYNTHETIC_KEY", "sk_a\u0131"),
    ],
)
def test_a_bad_configuration_is_refused_before_any_request(name, value) -> None:
    edge = Edge()
    with pytest.raises(SystemExit) as stopped:
        probe.main({**ENV, name: value}, edge)
    assert KEY not in str(stopped.value)
    assert edge.seen == []


def test_plain_http_is_never_fetched() -> None:
    with pytest.raises(ValueError):
        probe.https_fetch("GET", "http://api.example.edu/health", {}, None)


@given(status=st.integers(100, 599))
def test_only_an_answer_is_a_leak_and_only_404_a_verdict(status) -> None:
    reply = probe.Reply(status, {}, b"")
    assert probe.isolation_ok(reply) is not (200 <= status < 300)
    assert probe.isolation_reached(reply) is (status == 404)


@given(body=st.binary(max_size=200))
def test_the_chat_judge_never_raises(body) -> None:
    assert probe.chat_ok(probe.Reply(200, {}, body)) in (True, False)


@given(headers=st.dictionaries(st.sampled_from([*GOOD_HEADERS, "server", "x-powered-by", "other"]), st.text(max_size=40)))
def test_the_header_judge_never_raises(headers) -> None:
    assert isinstance(probe.header_problems(probe.Reply(200, headers, b""), html=False), list)
