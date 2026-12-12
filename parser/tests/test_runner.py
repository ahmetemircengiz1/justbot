# covers: ING-012, ARC-010
"""The child process under limits. Each misbehaving child is a small script run in place of app.child."""

from __future__ import annotations

import os
import sys
import textwrap
import time
from dataclasses import replace
from pathlib import Path

import pytest

from app.config import Limits

pytestmark = pytest.mark.posix

if os.name == "posix":
    from app.runner import CHILD_COMMAND, child_environment, run_child

FAST = Limits(timeout_seconds=3, memory_bytes=512 * 1024 * 1024, max_output_bytes=1024 * 1024, max_file_bytes=1024 * 1024)


def script(body: str) -> tuple[str, ...]:
    return (sys.executable, "-c", textwrap.dedent(body))


def with_parser(body: str) -> tuple[str, ...]:
    """The real child with one test parser for `txt`."""
    return script(
        "import sys\nfrom app import child\n"
        + textwrap.dedent(body)
        + "\nsys.exit(child.main({'txt': parser}))\n"
    )


@pytest.fixture
def work(tmp_path: Path) -> str:
    root = tmp_path / "work"
    root.mkdir()
    return str(root)


def test_real_child_parses_text(work):
    outcome = run_child("txt", "Merhaba\n\ndünya".encode(), FAST, work, CHILD_COMMAND)
    assert outcome.ok
    assert [b["text"] for b in outcome.document["blocks"]] == ["Merhaba", "dünya"]


def test_real_child_reports_parse_errors(work):
    assert run_child("txt", b"  ", FAST, work).code == "empty_document"
    assert run_child("pdf", b"%PDF-1.7", FAST, work).code == "corrupt_document"


def test_real_child_parses_a_pdf_under_the_production_limits(work):
    """PDFium and pdfplumber both load and work inside the default address-space limit."""
    data = (Path(__file__).parent / "fixtures" / "ytu" / "gecis-cift-anadal-yan-dal-yonergesi-2026.pdf").read_bytes()
    outcome = run_child("pdf", data, Limits(), work)
    assert outcome.ok, outcome.code
    assert outcome.document["meta"]["pages"] == 31
    assert outcome.document["meta"]["tables"] > 0


def test_large_input_streams_through_the_pipes(work):
    data = (b"x" * 1000 + b"\n\n") * 3000  # about 3 MB, far beyond a pipe buffer both ways
    outcome = run_child("txt", data, Limits(timeout_seconds=30, max_output_bytes=16 * 1024 * 1024), work)
    assert outcome.ok and len(outcome.document["blocks"]) == 3000


def test_wall_clock_timeout_kills_the_child(work):
    started = time.monotonic()
    outcome = run_child("txt", b"x", FAST, work, script("import time\nwhile True: time.sleep(1)"))
    assert outcome.code == "parse_timeout"
    assert time.monotonic() - started < FAST.timeout_seconds + 5


def test_busy_loop_times_out(work):
    assert run_child("txt", b"x", FAST, work, script("while True: pass")).code == "parse_timeout"


def test_child_that_never_reads_stdin_still_times_out(work):
    data = b"x" * (4 * 1024 * 1024)
    outcome = run_child("txt", data, FAST, work, script("import time\ntime.sleep(60)"))
    assert outcome.code == "parse_timeout"


def test_cpu_limit_signal_is_a_timeout(work):
    outcome = run_child("txt", b"x", FAST, work, script("import os, signal\nos.kill(os.getpid(), signal.SIGXCPU)"))
    assert outcome.code == "parse_timeout"


def test_memory_cap_ends_the_job_as_too_large(work):
    command = with_parser("def parser(data):\n    hog = bytearray(2 * 1024 ** 3)\n    return hog")
    assert run_child("txt", b"x", FAST, work, command).code == "too_large"


def test_memory_cap_applies_to_raw_children_too(work):
    outcome = run_child("txt", b"x", FAST, work, script("x = bytearray(2 * 1024 ** 3)\nprint('{}')"))
    assert outcome.code == "internal"  # MemoryError escaped: non-zero exit


def test_crash_is_internal(work):
    assert run_child("txt", b"x", FAST, work, script("import os\nos.abort()")).code == "internal"
    assert run_child("txt", b"x", FAST, work, script("import sys\nsys.exit(3)")).code == "internal"


@pytest.mark.parametrize(
    "output",
    [
        "",
        "not json",
        "[]",
        '{"ok": "yes"}',
        '{"ok": false, "code": "disk full at /var/x"}',
        '{"ok": false, "code": "too_large", "detail": "x"}',
        '{"ok": true, "blocks": [{"type": "script"}], "meta": {}}',
        '{"ok": true, "blocks": []}',
        "[" * 100000,
    ],
)
def test_untrusted_output_is_checked(work, output):
    command = script(f"import sys\nsys.stdout.write({output!r})")
    assert run_child("txt", b"x", FAST, work, command).code == "internal"


def test_valid_failure_codes_pass_through(work):
    command = script('import sys\nsys.stdout.write(\'{"ok": false, "code": "encrypted_pdf"}\')')
    assert run_child("txt", b"x", FAST, work, command).code == "encrypted_pdf"


def test_too_much_output_is_too_large(work):
    command = script("import sys\nwhile True: sys.stdout.write('x' * 65536)")
    assert run_child("txt", b"x", FAST, work, command).code == "too_large"


def test_child_environment_is_empty_of_secrets(work, monkeypatch):
    monkeypatch.setenv("REDIS_PASSWORD", "must-not-leak")
    command = with_parser(
        "import os, json\n"
        "def parser(data):\n"
        "    return {'blocks': [{'type': 'paragraph', 'level': None, 'text': json.dumps(sorted(os.environ)), 'page': None, 'attrs': {}}], 'meta': {}}"
    )
    outcome = run_child("txt", b"x", FAST, work, command)
    names = outcome.document["blocks"][0]["text"]
    assert "REDIS_PASSWORD" not in names
    assert set(child_environment("/w")) == {"PATH", "LANG", "LC_ALL", "HOME", "TMPDIR", "OMP_THREAD_LIMIT", "PARSER_OCR_BUDGET_SECONDS"}


def test_file_size_cap(work):
    command = with_parser(
        "import os\n"
        "def parser(data):\n"
        "    with open(os.path.join(os.environ['TMPDIR'], 'big'), 'wb') as f:\n"
        "        f.write(b'x' * (4 * 1024 * 1024))\n"
        "    return {'blocks': [], 'meta': {}}"
    )
    # Python ignores SIGXFSZ, so the write fails with EFBIG and the parser error is `internal`
    assert run_child("txt", b"x", FAST, work, command).code == "internal"


def test_private_workdir_is_removed_afterwards(work):
    command = with_parser(
        "import os\n"
        "def parser(data):\n"
        "    d = os.environ['TMPDIR']\n"
        "    open(os.path.join(d, 'left-behind'), 'wb').write(b'secret')\n"
        "    mode = oct(os.stat(d).st_mode & 0o777)\n"
        "    return {'blocks': [{'type': 'paragraph', 'level': None, 'text': mode, 'page': None, 'attrs': {}}], 'meta': {}}"
    )
    outcome = run_child("txt", b"x", FAST, work, command)
    assert outcome.document["blocks"][0]["text"] == "0o700"
    assert os.listdir(work) == []


def test_workdir_is_removed_after_a_timeout(work):
    run_child("txt", b"x", FAST, work, script("import os, time\nopen(os.environ['TMPDIR'] + '/f', 'w').write('x')\ntime.sleep(60)"))
    assert os.listdir(work) == []


def test_process_group_is_killed(work, tmp_path):
    marker = tmp_path / "grandchild.pid"
    command = script(
        f"""
        import os, subprocess, sys, time
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        open({str(marker)!r}, "w").write(str(p.pid))
        sys.stdout.write('{{"ok": false, "code": "internal"}}')
        sys.stdout.flush()
        os.close(1)
        time.sleep(60)
        """
    )
    # room for one grandchild whatever else the test user runs
    import resource

    run_child("txt", b"x", replace(FAST, max_processes=resource.getrlimit(resource.RLIMIT_NPROC)[1]), work, command)
    pid = int(marker.read_text())
    _assert_gone(pid)


def _assert_gone(pid: int) -> None:
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        if Path(f"/proc/{pid}/stat").exists() and Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
            return
        time.sleep(0.1)
    pytest.fail(f"process {pid} survived")


def test_open_files_are_capped(work):
    command = with_parser(
        "import os\n"
        "def parser(data):\n"
        "    files = [open(os.devnull) for _ in range(1000)]\n"
        "    return {'blocks': [], 'meta': {}}"
    )
    assert run_child("txt", b"x", FAST, work, command).code == "internal"


def test_core_dumps_are_off(work):
    command = with_parser(
        "import resource\n"
        "def parser(data):\n"
        "    soft, hard = resource.getrlimit(resource.RLIMIT_CORE)\n"
        "    return {'blocks': [{'type': 'paragraph', 'level': None, 'text': f'{soft},{hard}', 'page': None, 'attrs': {}}], 'meta': {}}"
    )
    assert run_child("txt", b"x", FAST, work, command).document["blocks"][0]["text"] == "0,0"


def test_missing_executable_is_internal(work):
    assert run_child("txt", b"x", FAST, work, ("/nonexistent/python",)).code == "internal"
    assert os.listdir(work) == []


def test_descendant_holding_stdout_does_not_stall_the_job(work, tmp_path):
    import resource

    marker = tmp_path / "holder.pid"
    command = script(
        f"""
        import subprocess, sys
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        open({str(marker)!r}, "w").write(str(p.pid))
        sys.stdout.write('{{"ok": false, "code": "encrypted_pdf"}}')
        """
    )
    started = time.monotonic()
    limits = replace(FAST, timeout_seconds=10, max_processes=resource.getrlimit(resource.RLIMIT_NPROC)[1])
    assert run_child("txt", b"x", limits, work, command).code == "encrypted_pdf"
    assert time.monotonic() - started < 5
    _assert_gone(int(marker.read_text()))


def test_lone_surrogate_in_child_output_is_internal(work):
    command = script(
        "import sys\n"
        "sys.stdout.write('{\"ok\": true, \"blocks\": [{\"type\": \"paragraph\", \"level\": null, \"text\": \"' + chr(92) + 'ud800\", \"page\": null, \"attrs\": {}}], \"meta\": {}}')"
    )
    assert run_child("txt", b"x", FAST, work, command).code == "internal"


@pytest.mark.parametrize(("timeout", "budget"), [(120, "96"), (1, "1"), (3600, "2880")])
def test_ocr_budget_leaves_a_fifth_of_the_deadline(timeout, budget):
    assert child_environment("/w", Limits(timeout_seconds=timeout))["PARSER_OCR_BUDGET_SECONDS"] == budget
