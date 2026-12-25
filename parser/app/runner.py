"""Runs one document through a fresh child process under limits (ING-012). POSIX only.

The child gets: an address-space cap (memory), a CPU-time cap, a cap on file
size, open files and processes, no core dumps, its own session (so the whole
process group can be killed), an empty environment apart from a few locale
variables, a private temporary directory, and stderr discarded. The
supervisor feeds stdin and reads stdout without blocking, under a wall-clock
deadline and an output cap. Afterwards the process group is killed and the
temporary directory removed, whatever happened.

Outcome codes: a timeout or the CPU cap -> `parse_timeout`; the memory cap
(MemoryError in the child) or too much output -> `too_large`; a crash, a
non-zero exit or output that is not a valid document -> `internal`.
"""

from __future__ import annotations

import ctypes
import json
import os
import resource
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from app.blocks import check_document
from app.page import check_page
from app.config import Limits
from app.protocol import ERROR_CODES

APP_DIR = Path(__file__).resolve().parents[1]
CHILD_COMMAND = (sys.executable, "-E", "-s", "-B", "-m", "app.child")
PIPE_CHUNK = 64 * 1024
OCR_BUDGET_SHARE = 0.8
EXIT_POLL_SECONDS = 0.1
_TIMEOUT_SIGNALS = frozenset({signal.SIGXCPU})


@dataclass(frozen=True)
class Outcome:
    document: dict[str, Any] | None
    code: str | None

    @property
    def ok(self) -> bool:
        return self.document is not None


def failed(code: str) -> Outcome:
    return Outcome(None, code)


def apply_limits(limits: Limits) -> None:
    """Runs in the child between fork and exec."""
    resource.setrlimit(resource.RLIMIT_AS, (limits.memory_bytes, limits.memory_bytes))
    cpu = limits.timeout_seconds + 1
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (limits.max_file_bytes, limits.max_file_bytes))
    resource.setrlimit(resource.RLIMIT_NOFILE, (limits.max_open_files, limits.max_open_files))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NPROC, (limits.max_processes, limits.max_processes))


def child_environment(workdir: str, limits: Limits | None = None) -> dict[str, str]:
    limits = limits or Limits()
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": workdir,
        "TMPDIR": workdir,
        "OMP_THREAD_LIMIT": "1",
        # OCR stops here and the document comes back with what was read (`ocr_incomplete`),
        # leaving the rest of the deadline for layout and output.
        "PARSER_OCR_BUDGET_SECONDS": str(max(1, int(limits.timeout_seconds * OCR_BUDGET_SHARE))),
    }


def run_child(
    kind: str, data: bytes | bytearray, limits: Limits, work_root: str, command: tuple[str, ...] = CHILD_COMMAND
) -> Outcome:
    workdir = tempfile.mkdtemp(prefix="job-", dir=work_root)
    os.chmod(workdir, 0o700)
    process: subprocess.Popen[bytes] | None = None
    try:
        process = subprocess.Popen(
            [*command, kind],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(APP_DIR),
            env=child_environment(workdir, limits),
            close_fds=True,
            start_new_session=True,
            preexec_fn=partial(apply_limits, limits),  # noqa: PLW1509 - the supervisor is single-threaded
        )
        return _collect(process, data, limits)
    except (OSError, subprocess.SubprocessError):  # cannot start the child (limits, missing binary)
        return failed("internal")
    finally:
        if process is not None:
            _kill_group(process)
        shutil.rmtree(workdir, ignore_errors=True)


def _collect(process: subprocess.Popen[bytes], data: bytes | bytearray, limits: Limits) -> Outcome:
    assert process.stdin is not None and process.stdout is not None
    deadline = time.monotonic() + limits.timeout_seconds
    output = bytearray()
    view = memoryview(data)
    written = 0
    with selectors.DefaultSelector() as selector:
        stdin_fd, stdout_fd = process.stdin.fileno(), process.stdout.fileno()
        os.set_blocking(stdout_fd, False)
        selector.register(stdout_fd, selectors.EVENT_READ)
        if data:
            os.set_blocking(stdin_fd, False)
            selector.register(stdin_fd, selectors.EVENT_WRITE)
        else:
            process.stdin.close()
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return failed("parse_timeout")
            if process.poll() is not None:
                # The child is gone. Whatever it wrote is in the pipe now; a descendant that
                # inherited stdout must not keep the job waiting for an end of file.
                if not _drain(stdout_fd, output, limits.max_output_bytes):
                    return failed("too_large")
                break
            for key, _ in selector.select(min(remaining, EXIT_POLL_SECONDS)):
                if key.fd == stdin_fd:
                    try:
                        written += os.write(stdin_fd, view[written : written + PIPE_CHUNK])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        written = len(data)  # the child stopped reading; its answer decides
                    if written >= len(data):
                        selector.unregister(stdin_fd)
                        process.stdin.close()
                else:
                    try:
                        chunk = os.read(stdout_fd, PIPE_CHUNK)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(stdout_fd)
                        if stdin_fd in selector.get_map():
                            selector.unregister(stdin_fd)
                            process.stdin.close()
                        continue
                    output += chunk
                    if len(output) > limits.max_output_bytes:
                        return failed("too_large")
    try:
        returncode = process.wait(timeout=max(deadline - time.monotonic(), 0.01))
    except subprocess.TimeoutExpired:
        return failed("parse_timeout")
    if returncode < 0:
        return failed("parse_timeout" if -returncode in _TIMEOUT_SIGNALS else "internal")
    if returncode != 0:
        return failed("internal")
    return _interpret(bytes(output))


def _drain(fd: int, output: bytearray, cap: int) -> bool:
    """Read what is already in the pipe without waiting; False when it passes the cap."""
    while True:
        try:
            chunk = os.read(fd, PIPE_CHUNK)
        except (BlockingIOError, OSError):
            return True
        if not chunk:
            return True
        output += chunk
        if len(output) > cap:
            return False


def _interpret(output: bytes) -> Outcome:
    try:
        result = json.loads(output)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return failed("internal")
    if not isinstance(result, dict):
        return failed("internal")
    if result.get("ok") is False:
        code = result.get("code")
        return failed(code if code in ERROR_CODES and set(result) == {"ok", "code"} else "internal")
    if result.get("ok") is not True:
        return failed("internal")
    document = {k: v for k, v in result.items() if k != "ok"}
    try:
        (check_page if set(document) == {"page"} else check_document)(document)
    except (ValueError, RecursionError):
        return failed("internal")
    return Outcome(document, None)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    for stream in (process.stdin, process.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def reap_strays() -> int:
    """Kill what a job left behind in the container: processes whose parent is PID 1 (an
    orphan, e.g. a child that escaped its process group with setsid and then lost its
    parent) or this supervisor. Processes started from outside (`docker exec`, ppid 0) are
    left alone. Repeated so that descendants re-parented to PID 1 are caught too. Only
    inside the sandbox container."""
    me, killed = os.getpid(), 0
    for _ in range(10):
        found = False
        for entry in os.listdir("/proc"):
            if not entry.isdigit() or int(entry) in (1, me):
                continue
            try:
                with open(f"/proc/{entry}/stat", "rb") as stat:
                    fields = stat.read().rsplit(b")", 1)[1].split()
                state, parent = fields[0], int(fields[1])
            except (OSError, IndexError, ValueError):
                continue
            if state == b"Z" or parent not in (1, me):
                continue  # a zombie (PID 1 reaps it) or not ours
            try:
                os.kill(int(entry), signal.SIGKILL)
            except OSError:
                continue
            found, killed = True, killed + 1
        if not found:
            break
        time.sleep(0.05)
    return killed


def forbid_ptrace() -> None:
    """Mark the supervisor non-dumpable: a compromised child (same user) cannot attach to it."""
    if not sys.platform.startswith("linux"):
        return
    libc = ctypes.CDLL(None, use_errno=True)
    pr_set_dumpable = 4
    if libc.prctl(pr_set_dumpable, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_DUMPABLE) failed")
