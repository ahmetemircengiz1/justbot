"""EVL-080 load test against a running justbot (PROVIDER_MODE=fake, FAKE_PROFILE=load).

    LOADTEST_KEY=pk_test_... LOADTEST_SCENARIO=steady LOADTEST_OUT=run.jsonl \
        locust -f loadtest/locustfile.py --headless --host http://127.0.0.1:8000

Each simulated visitor opens a widget session as the page would (its own address through
X-Forwarded-For; uvicorn trusts it from FORWARDED_ALLOW_IPS), asks questions carrying a
marker the paced fake LLM reads, and records one JSON line per question in LOADTEST_OUT for
`loadtest/passrule.py`. The abuse scenario uses one address for everything and records a
`limit` line whenever more got through than the limits allow.

Settings: LOADTEST_KEY (the seed's publishable key, required), LOADTEST_CHAT_ORIGIN (default
the host), LOADTEST_EMBED_ORIGIN (default https://loadtest.localhost), LOADTEST_SCENARIO
(steady, spike, streams, abuse), LOADTEST_SCALE (a fraction for a smaller run),
LOADTEST_SESSION_LIMIT and LOADTEST_ALLOWANCE (the server's per-address session limit a
minute and questions per session, for the abuse check).
"""

from __future__ import annotations

import importlib.util
import ipaddress
import itertools
import json
import os
import random
import sys
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

from locust import HttpUser, between, constant, constant_pacing, events, task

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from shapes import PACING_S, SHAPES  # noqa: E402


def _pace_module():
    """The server's pacing module, loaded by path: stdlib only, without the app package."""
    spec = importlib.util.spec_from_file_location("load_pace", HERE.parent / "backend" / "app" / "providers" / "load_pace.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_pace = _pace_module()
llm_seconds, marker = _pace.llm_seconds, _pace.marker

SCENARIO = os.environ.get("LOADTEST_SCENARIO", "steady")
if SCENARIO not in SHAPES:
    raise SystemExit(f"LOADTEST_SCENARIO must be one of {sorted(SHAPES)}")
Shape = SHAPES[SCENARIO]  # the one shape Locust sees

KEY = os.environ.get("LOADTEST_KEY", "")
EMBED_ORIGIN = os.environ.get("LOADTEST_EMBED_ORIGIN", "https://loadtest.localhost")
SESSION_LIMIT = int(os.environ.get("LOADTEST_SESSION_LIMIT", "300"))
ALLOWANCE = int(os.environ.get("LOADTEST_ALLOWANCE", "10"))
OUT = Path(os.environ.get("LOADTEST_OUT", f"loadtest-{SCENARIO}.jsonl"))
QUESTIONS = ("Harç ücreti ne kadar?", "Burs başvurusu ne zaman?", "Yurt başvuruları ne zaman açılır?", "Mezuniyet için kaç AKTS gerekir?")
ABUSER = "198.18.0.1"  # RFC 2544 benchmarking range: never a real visitor

_numbers = itertools.count(random.randrange(2**31))
_addresses = (str(ipaddress.IPv4Address(int(ipaddress.IPv4Address("198.18.1.0")) + i)) for i in itertools.count())
_lock = threading.Lock()
_lines: list[str] = []
_opened_by_minute: dict[int, int] = defaultdict(int)


def _record(item: dict) -> None:
    with _lock:
        _lines.append(json.dumps(item))


@events.test_start.add_listener
def _check(environment, **_kwargs) -> None:
    if not KEY.startswith("pk_"):
        raise SystemExit("LOADTEST_KEY must be the seed's publishable key (manage.py loadtest-seed)")


@events.test_stop.add_listener
def _write(environment, **_kwargs) -> None:
    with _lock:
        OUT.write_text("\n".join(_lines) + "\n", encoding="utf-8")


def _events(lines) -> list[tuple[str, dict]]:
    out, name = [], None
    for raw in lines:
        line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        if line.startswith("event: "):
            name = line[7:]
        elif line.startswith("data: ") and name:
            out.append((name, json.loads(line[6:])))
            name = None
    return out


class Visitor(HttpUser):
    wait_time = constant(0) if SCENARIO == "streams" else (between(0, 0.2) if SCENARIO == "abuse" else constant_pacing(PACING_S))

    def on_start(self) -> None:
        self.chat_origin = os.environ.get("LOADTEST_CHAT_ORIGIN", self.host)
        self.address = ABUSER if SCENARIO == "abuse" else next(_addresses)
        self.token: str | None = None
        self.asked = 0
        self.answered = 0

    def _headers(self, **more: str) -> dict:
        return {"Origin": self.chat_origin, "X-Forwarded-For": self.address, **more}

    def _open(self) -> bool:
        body = {
            "key": KEY,
            "embed_origin": EMBED_ORIGIN,
            "subject_id": str(uuid.uuid4()),
            "human_check_token": f"load-pass-{uuid.uuid4().hex}",
        }
        with self.client.post("/v1/widget/sessions", json=body, headers=self._headers(), name="open session", catch_response=True) as response:
            if response.status_code == 201:
                self.token, self.asked, self.answered = response.json()["session_token"], 0, 0
                if SCENARIO == "abuse":
                    minute = int(time.time() // 60)
                    with _lock:
                        _opened_by_minute[minute] += 1
                        over = _opened_by_minute[minute] > SESSION_LIMIT
                    _record({"kind": "limit", "ok": not over, "what": "sessions_per_address"})
                return True
            if response.status_code == 429 and SCENARIO == "abuse":
                response.success()  # the limit holding is the expected outcome
                return False
            response.failure(f"session {response.status_code}")
            _record({"kind": "answer", "ok": False, "status": response.status_code, "total_s": 0})
            return False

    @task
    def ask(self) -> None:
        if self.token is None or (SCENARIO != "abuse" and self.asked >= ALLOWANCE):
            if not self._open():
                return
        n = next(_numbers) % 2**32
        self.asked += 1
        message = f"{random.choice(QUESTIONS)} {marker(n)}"
        start = time.perf_counter()
        with self.client.post(
            "/v1/chat/messages",
            json={"message": message},
            headers=self._headers(Authorization=f"Bearer {self.token}"),
            stream=True,
            name="question",
            catch_response=True,
        ) as response:
            if response.status_code == 429 and SCENARIO == "abuse":
                response.success()
                self.token = None
                return
            if response.status_code != 200:
                response.failure(f"question {response.status_code}")
                _record({"kind": "answer", "ok": False, "status": response.status_code, "total_s": time.perf_counter() - start})
                return
            got = _events(response.iter_lines())
            total = time.perf_counter() - start
        names = [name for name, _ in got]
        done = dict(got).get("done") or {}
        ok = bool(names) and names[-1] == "done" and "error" not in names
        streamed = "delta" in names and not done.get("cached")
        if ok:
            self.answered += 1
        else:
            response.failure("stream without done")
        _record({"kind": "answer", "ok": ok, "status": 200, "total_s": total, "llm_s": llm_seconds(n) if streamed else None})
        if SCENARIO == "abuse":
            _record({"kind": "limit", "ok": self.answered <= ALLOWANCE, "what": "questions_per_session"})
