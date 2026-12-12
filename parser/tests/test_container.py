# covers: ARC-010, ING-012, SEC-110
"""The real sandbox container, driven through docker compose (PARSER_CONTAINER_TESTS=1).

Needs the images built (`docker compose build parser migrate`) and a `.env` next to the
compose file. Starts the `parser` service; never removes volumes.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

from app.parsers.pdf import parse_pdf

pytestmark = pytest.mark.container

REPO = Path(__file__).resolve().parents[2]
COMPOSE = ["docker", "compose", "-f", "docker-compose.yml", "-f", "docker-compose.dev.yml"]


def compose(*args: str, stdin: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    return subprocess.run(
        [*COMPOSE, *args], cwd=REPO, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env, check=False
    )


def in_sandbox(code: str) -> dict:
    """Run a Python snippet in a fresh sandbox container; it prints one JSON line last."""
    result = compose("run", "--rm", "--no-deps", "-T", "parser", "python", "-", stdin=textwrap.dedent(code))
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module", autouse=True)
def parser_service():
    result = compose("up", "-d", "--wait", "parser", timeout=300)
    assert result.returncode == 0, result.stderr[-2000:]
    yield


def test_no_way_out_of_the_sandbox():
    report = in_sandbox(
        """
        import json, socket
        out = {}
        for name, target in {
            "internet_ip": ("1.1.1.1", 443),
            "internet_name": ("example.com", 443),
            "postgres": ("postgres", 5432),
            "redis": ("redis", 6379),
            "api": ("api", 8000),
            "mailpit": ("mailpit", 1025),
            "metadata": ("169.254.169.254", 80),
        }.items():
            try:
                socket.create_connection(target, timeout=3).close()
                out[name] = "connected"
            except OSError as error:
                out[name] = type(error).__name__
        print(json.dumps(out))
        """
    )
    assert "connected" not in report.values(), report


def test_runs_unprivileged_on_a_read_only_root():
    report = in_sandbox(
        """
        import json, os
        status = open("/proc/self/status").read()
        caps = [line.split()[1] for line in status.splitlines() if line.startswith(("CapEff", "CapPrm", "CapBnd"))]
        nnp = [line.split()[1] for line in status.splitlines() if line.startswith("NoNewPrivs")]
        try:
            open("/app/app/injected.py", "w")
            root_writable = True
        except OSError:
            root_writable = False
        print(json.dumps({"uid": os.getuid(), "gid": os.getgid(), "caps": caps, "nnp": nnp, "root_writable": root_writable, "env": sorted(os.environ)}))
        """
    )
    assert report["uid"] == 10002 and report["gid"] == 10002
    assert set(report["caps"]) == {"0000000000000000"}
    assert report["nnp"] == ["1"]
    assert report["root_writable"] is False
    # none of the platform's settings (every secret is one) reaches the sandbox
    platform = {line.split("=", 1)[0] for line in (REPO / ".env.example").read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#")}
    platform = {name for name in platform if not name.startswith("PARSER_")}  # the sandbox's own limits
    assert platform and not platform & set(report["env"]), platform & set(report["env"])
    # GPG_KEY is the base image's public CPython release key fingerprint
    assert not [k for k in report["env"] if k != "GPG_KEY" and any(w in k for w in ("PASSWORD", "SECRET", "KEY", "TOKEN"))]


def test_worker_parses_through_the_sandbox():
    """The worker's real client against the real sandbox, over the `sandbox` network."""
    code = textwrap.dedent(
        """
        import asyncio, json
        from types import SimpleNamespace
        from app.services.content.job_states import JobFailure
        from app.workers.tasks import parser_client

        async def main():
            # the compose defaults, without the platform secrets get_settings() would need
            settings = SimpleNamespace(parser_host="parser", parser_port=8700, parser_timeout_seconds=120,
                                       parser_max_input_bytes=26214400, parser_max_output_bytes=67108864)
            client = parser_client(settings)
            parsed = await client.parse("txt", "Birinci\\n\\nİkinci".encode())
            try:
                await client.parse("txt", b"   ")
                empty = None
            except JobFailure as failure:
                empty = failure.code
            print(json.dumps({"texts": [b["text"] for b in parsed.blocks], "empty": empty}))

        asyncio.run(main())
        """
    )
    result = compose("run", "--rm", "--no-deps", "-T", "worker", "python", "-", stdin=code)
    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"texts": ["Birinci", "İkinci"], "empty": "empty_document"}


def parse_in_worker(kind: str, data: bytes) -> dict:
    """Parse through the real sandbox with the worker's real client; a summary of the result."""
    code = textwrap.dedent(
        """
        import asyncio, base64, json, sys
        from types import SimpleNamespace
        from app.workers.tasks import parser_client

        async def main():
            settings = SimpleNamespace(parser_host="parser", parser_port=8700, parser_timeout_seconds=120,
                                       parser_max_input_bytes=26214400, parser_max_output_bytes=67108864)
            parsed = await parser_client(settings).parse(sys.argv[1], base64.b64decode(sys.stdin.readline()))
            print(json.dumps({"blocks": [[b["text"], b["attrs"]] for b in parsed.blocks], "meta": parsed.meta}))

        asyncio.run(main())
        """
    )
    result = compose(
        "run", "--rm", "--no-deps", "-T", "worker", "python", "-c", code, kind, stdin=base64.b64encode(data).decode() + "\n"
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_worker_parses_a_real_pdf_through_the_sandbox():
    """A real YTU regulation: PDFium and pdfplumber run under the sandbox's limits, and the worker
    accepts the result; the same document as a local parse."""
    data = (Path(__file__).parent / "fixtures" / "ytu" / "gecis-cift-anadal-yan-dal-yonergesi-2026.pdf").read_bytes()
    remote = parse_in_worker("pdf", data)
    local = parse_pdf(data)
    assert remote["blocks"] == [[item["text"], item["attrs"]] for item in local["blocks"]]
    assert remote["meta"] == local["meta"]


@pytest.mark.parametrize(
    ("kind", "name", "parse"),
    [("docx", "sinav-yonergesi.docx", "parse_docx"), ("html", "ogi-mevzuat-sayfasi.html", "parse_html")],
)
def test_worker_parses_word_and_html_through_the_sandbox(kind, name, parse):
    """lxml and trafilatura load and run under the sandbox's limits; same result as a local parse."""
    from app.parsers import docx, html

    data = (Path(__file__).parent / "fixtures" / "ytu" / name).read_bytes()
    remote = parse_in_worker(kind, data)
    local = getattr({"parse_docx": docx, "parse_html": html}[parse], parse)(data)
    assert remote["blocks"] == [[item["text"], item["attrs"]] for item in local["blocks"]]
    assert remote["meta"] == local["meta"]


def test_scanned_pdf_is_ocred_inside_the_sandbox():
    """Tesseract ships in the sandbox image and works on its read-only root and small /tmp."""
    data = (Path(__file__).parent / "fixtures" / "synthetic" / "taranmis-yonerge-ornegi.pdf").read_bytes()
    remote = parse_in_worker("pdf", data)
    assert remote["meta"]["ocr_pages"] == 1
    assert all(attrs["ocr"] is True and attrs["ocr_confidence"] >= 80 for _, attrs in remote["blocks"])
    assert any("Davutpa" in text for text, _ in remote["blocks"])


def test_a_job_that_escapes_its_process_group_is_reaped():
    report = in_sandbox(
        """
        import json, os, sys, time
        from app.config import Limits
        from app.runner import reap_strays, run_child

        escape = (
            "import os, sys, time\\n"
            "if os.fork() == 0:\\n"
            "    os.setsid()\\n"
            "    if os.fork() == 0:\\n"
            "        open('/tmp/daemon.pid', 'w').write(str(os.getpid()))\\n"
            "        time.sleep(600)\\n"
            "    os._exit(0)\\n"
            "time.sleep(0.5)\\n"
            "sys.stdout.write('{\\"ok\\": false, \\"code\\": \\"internal\\"}')\\n"
        )
        outcome = run_child("txt", b"x", Limits(timeout_seconds=10), "/tmp", (sys.executable, "-c", escape))
        pid = int(open("/tmp/daemon.pid").read())
        alive_before = os.path.exists(f"/proc/{pid}")
        killed = reap_strays()
        time.sleep(0.3)
        state = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] if os.path.exists(f"/proc/{pid}") else "gone"
        print(json.dumps({"code": outcome.code, "alive_before": alive_before, "killed": killed, "after": state}))
        """
    )
    assert report["code"] == "internal"
    assert report["alive_before"] is True and report["killed"] >= 1
    assert report["after"] in {"gone", "Z"}


def test_time_and_memory_limits_inside_the_container():
    report = in_sandbox(
        """
        import json, sys
        from app.config import Limits
        from app.runner import run_child

        limits = Limits(timeout_seconds=3)
        hog = "from app import child\\nimport sys\\ndef parser(d):\\n    return bytearray(3 * 1024 ** 3)\\nsys.exit(child.main({'txt': parser}))"
        out = {
            "timeout": run_child("txt", b"x", limits, "/tmp", (sys.executable, "-c", "while True: pass")).code,
            "memory": run_child("txt", b"x", limits, "/tmp", (sys.executable, "-c", hog)).code,
            "ok": run_child("txt", b"Merhaba", limits, "/tmp").ok,
        }
        print(json.dumps(out))
        """
    )
    assert report == {"timeout": "parse_timeout", "memory": "too_large", "ok": True}
