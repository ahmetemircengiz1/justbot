"""EVL-080 load test against a running justbot (PROVIDER_MODE=fake, FAKE_PROFILE=load).

    LOADTEST_KEY=pk_test_... LOADTEST_SCENARIO=steady LOADTEST_OUT=run.jsonl \
        locust -f loadtest/locustfile.py --headless --host http://127.0.0.1:8000

Each simulated visitor opens a widget session as the page would (its own address through
X-Forwarded-For; uvicorn trusts it from FORWARDED_ALLOW_IPS), asks questions carrying a
marker the paced fake LLM reads, and records one JSON line per question in LOADTEST_OUT for
`loadtest/passrule.py`. The abuse scenario uses one address for everything and records each
opened session's start and end, and each session's answered questions, for the pass rule's
limit check. Each process writes its own file (`<LOADTEST_OUT stem>.<run id>.<pid>.jsonl`; LOADTEST_RUN_ID,
default the start time), so a run
with several Locust processes loses nothing; the pass rule reads them all.

Steady, spike and streams run against an app started with loadtest/load.env (raised limits
and budgets); abuse runs with the defaults it checks. LOADTEST_CHAT_ORIGIN must be the app's
PUBLIC_CHAT_ORIGIN when that is not the host.

Settings: LOADTEST_KEY (the seed's publishable key, required), LOADTEST_CHAT_ORIGIN (default
the host), LOADTEST_EMBED_ORIGIN (default https://loadtest.localhost), LOADTEST_SCENARIO
(steady, spike, streams, abuse), LOADTEST_SCALE (a fraction for a smaller run),
LOADTEST_ALLOWANCE (questions per session; the server's QUESTION_ALLOWANCE).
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
ALLOWANCE = int(os.environ.get("LOADTEST_ALLOWANCE", "10"))
OUT = Path(os.environ.get("LOADTEST_OUT", f"loadtest-{SCENARIO}.jsonl"))
# Seven words or more, no pointing words or starters: no follow-up is rewritten (RAG-021), so
# the answer is the only LLM call a question makes.
QUESTIONS = (
    "Lisans öğrencileri için harç ücreti ödeme takvimi nedir",
    "Lisans öğrencileri için burs başvurusu hangi tarihlerde yapılır",
    "Lisans öğrencileri için yurt başvuruları hangi tarihte açılır",
    "Lisans öğrencileri mezuniyet için toplam kaç AKTS tamamlamalıdır",
)
# Refusals that call no LLM: the whole time is server time, in the overhead. Any other refusal
# is left out of the overhead (its LLM time is not known); all are counted on their own.
NO_LLM = frozenset({"input_guard", "out_of_scope", "low_relevance"})  # the cooldown reads as input_guard
ABUSER = "198.18.0.1"  # RFC 2544 benchmarking range: never a real visitor

_numbers = itertools.count(random.randrange(2**31))
# A random base each run (and process): a second run within the allowance window starts fresh.
# Always inside 198.18.0.0/15 (198.18.1.0 up to 198.19.255.255): never a real visitor.
_FIRST = int(ipaddress.IPv4Address("198.18.1.0"))
_SPAN = 2**17 - 2**8
_offset = random.randrange(2**9 - 1) * 2**8
_addresses = (str(ipaddress.IPv4Address(_FIRST + (_offset + i) % _SPAN)) for i in itertools.count())
RUN_ID = os.environ.get("LOADTEST_RUN_ID") or time.strftime("%Y%m%d-%H%M%S")
_lock = threading.Lock()
_lines: list[str] = []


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
        if _lines:  # a master process asks nothing: it writes nothing
            path = OUT.with_name(f"{OUT.stem}.{RUN_ID}.{os.getpid()}{OUT.suffix or '.jsonl'}")
            path.write_text("\n".join(_lines) + "\n", encoding="utf-8")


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
    # Streams asks again as soon as an answer ends, so 2,000 streams stay open.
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
        started = time.time()
        with self.client.post("/v1/widget/sessions", json=body, headers=self._headers(), name="open session", catch_response=True) as response:
            if response.status_code == 201:
                self.token, self.asked, self.answered = response.json()["session_token"], 0, 0
                if SCENARIO == "abuse":
                    _record({"kind": "open", "start": started, "end": time.time()})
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
        sent = time.time()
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
                _record({"kind": "answer", "ok": False, "status": response.status_code, "t": sent,
                         "total_s": time.perf_counter() - start})
                return
            try:
                got = _events(response.iter_lines())
            except Exception as error:  # a broken stream or frame is an error, recorded like any other
                response.failure(f"stream {type(error).__name__}")
                _record({"kind": "answer", "ok": False, "status": 200, "t": sent, "total_s": time.perf_counter() - start})
                return
            total = time.perf_counter() - start
            names = [name for name, _ in got]
            done = dict(got).get("done") or {}
            reason = (dict(got).get("replace") or {}).get("reason")
            ok = bool(names) and names[-1] == "done" and "error" not in names
            if not ok:
                response.failure("stream without done")
        if reason is None and not done.get("cached"):
            llm_s = llm_seconds(n)
        else:
            llm_s = None  # cached or refused: no LLM time to subtract (a refusal is judged apart)
        if ok and reason is None:
            self.answered += 1
        _record({"kind": "answer", "ok": ok, "status": 200, "t": sent, "total_s": total, "llm_s": llm_s,
                 "refusal": reason, "llm_free": reason in NO_LLM, "cached": bool(done.get("cached"))})
        if SCENARIO == "abuse" and reason is None:
            _record({"kind": "limit", "ok": self.answered <= ALLOWANCE, "what": "questions_per_session"})
