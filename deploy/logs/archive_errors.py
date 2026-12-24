#!/usr/bin/env python3
"""Daily error-log archive (OPS-031): journald keeps every container log for 30 days
(deploy/logs/journald-justbot.conf); error records are kept for 90 days here.

Run on the server by the systemd timer in docs/runbooks/loglar.md, once a day after midnight
UTC. It reads yesterday's (UTC) records of the justbot containers from journald, keeps the
error ones, writes them gzip-compressed to `<dir>/errors-YYYY-MM-DD.jsonl.gz` (owner-only),
deletes archives older than 90 days, and writes a textfile metric for node-exporter so the
LogArchiveStale alert fires when this job stops.

Logs are already redacted at the source (backend/app/logging_setup.py); nothing is added here.
Standard library only, Python 3.8 or later: the server's python3, no virtualenv.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
TAG = "justbot"  # the journald `tag` every service sets (deploy/docker-compose.prod.yml)
KEEP_DAYS = 90
NAME = re.compile(r"^errors-(\d{4}-\d{2}-\d{2})\.jsonl\.gz$")
ERROR_LEVELS = frozenset({"error", "critical", "fatal", "panic", "alert", "emerg", "emergency"})
# Postgres writes every line to stderr; its own level says which are errors. Anchored to its line
# prefix (`%m [%p] `), so a word like "ERROR:" inside another service's message is not read as one.
POSTGRES_LEVEL = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)? \S+ \[\d+\] "
    r"(DEBUG\d?|LOG|INFO|NOTICE|WARNING|ERROR|FATAL|PANIC|DETAIL|HINT|STATEMENT|CONTEXT):\s"
)
POSTGRES_ERRORS = frozenset({"ERROR", "FATAL", "PANIC"})
# Go services (Prometheus, Alertmanager, node-exporter, Grafana) write logfmt: `level=info ...`.
LOGFMT_LEVEL = re.compile(r'(?:^|\s)(?:level|lvl)=("?)([A-Za-z]+)\1(?=\s|$)')
# A JSON record cut by docker's 16 KB line split still names its level near the start.
JSON_LEVEL = re.compile(r'"level"\s*:\s*"([A-Za-z]+)"')
STDERR_PRIORITY = "3"  # docker's journald driver: stdout 6, stderr 3


def is_error(entry: dict[str, object]) -> bool:
    """Whether one journald record (journalctl -o json) is an error."""
    message = text(entry.get("MESSAGE"))
    if not message.strip():
        return False
    try:
        payload = json.loads(message)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        level = payload.get("level")
        return isinstance(level, str) and level.strip().lower() in ERROR_LEVELS
    if message.lstrip().startswith("{"):
        found_json = JSON_LEVEL.search(message)
        if found_json:
            return found_json.group(1).lower() in ERROR_LEVELS
    found = POSTGRES_LEVEL.search(message)
    if found:
        return found.group(1) in POSTGRES_ERRORS
    found_logfmt = LOGFMT_LEVEL.search(message)
    if found_logfmt:
        return found_logfmt.group(2).lower() in ERROR_LEVELS | {"err", "eror", "crit"}
    # A plain line on stderr (a crash before logging was configured, a traceback) is an error.
    return entry.get("PRIORITY") == STDERR_PRIORITY


def text(value: object) -> str:
    """journald's MESSAGE: a string, or a byte array when it holds non-printable bytes (colour
    codes); anything else is no message."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(b, int) and 0 <= b < 256 for b in value):
        return bytes(value).decode("utf-8", "replace")
    return ""


def records(lines: Iterable[str]) -> Iterator[dict[str, object]]:
    """journald records in order, with docker's split long lines (CONTAINER_PARTIAL_MESSAGE)
    joined back into one record per container."""
    partial: dict[tuple[str, str], dict[str, object]] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        # stdout and stderr of one container are copied apart and may interleave: one stream each.
        container = str(entry.get("CONTAINER_ID") or entry.get("CONTAINER_NAME") or "")
        stream = (container, str(entry.get("PRIORITY") or ""))
        pending = partial.pop(stream, None) if container else None
        if pending is not None:
            entry = {**pending, "MESSAGE": text(pending.get("MESSAGE")) + text(entry.get("MESSAGE")),
                     "CONTAINER_PARTIAL_MESSAGE": entry.get("CONTAINER_PARTIAL_MESSAGE")}
        if entry.get("CONTAINER_PARTIAL_MESSAGE") == "true" and container:
            partial[stream] = entry
            continue
        yield entry
    yield from partial.values()  # a split line whose end fell past the day


def archived(entry: dict[str, object]) -> dict[str, object]:
    """The archived form: when, which container, the message. No other journald field."""
    stamp = entry.get("__REALTIME_TIMESTAMP")
    ts = None
    if isinstance(stamp, str) and stamp.isdigit():
        ts = datetime.fromtimestamp(int(stamp) / 1_000_000, tz=UTC).isoformat(timespec="milliseconds")
    return {"ts": ts, "container": entry.get("CONTAINER_NAME"), "message": text(entry.get("MESSAGE"))}


def write_day(directory: Path, day: date, entries: Iterable[dict[str, object]]) -> tuple[Path, int]:
    """Write the day's archive atomically, owner-only. Rewriting a day replaces it."""
    target = directory / f"errors-{day.isoformat()}.jsonl.gz"
    tmp = directory / f".{target.name}.{os.getpid()}.tmp"
    count = 0
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as out:
            for entry in entries:
                if is_error(entry):
                    out.write(json.dumps(archived(entry), ensure_ascii=False).encode("utf-8") + b"\n")
                    count += 1
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return target, count


def prune(directory: Path, today: date, keep_days: int = KEEP_DAYS) -> list[Path]:
    """Delete archives whose day is more than `keep_days` before today; only our own files."""
    removed = []
    for path in sorted(directory.iterdir()):
        found = NAME.match(path.name)
        if not found or not path.is_file() or path.is_symlink():
            continue
        try:
            day = date.fromisoformat(found.group(1))
        except ValueError:
            continue
        if (today - day).days > keep_days:
            path.unlink()
            removed.append(path)
    return removed


def write_metric(textfile_dir: Path, count: int, now: float) -> None:
    textfile_dir.mkdir(parents=True, exist_ok=True)
    tmp = textfile_dir / f"justbot_logs.prom.{os.getpid()}"
    tmp.write_text(
        "# TYPE justbot_log_archive_last_ok_timestamp_seconds gauge\n"
        f"justbot_log_archive_last_ok_timestamp_seconds {int(now)}\n"
        "# TYPE justbot_log_archive_errors gauge\n"
        f"justbot_log_archive_errors {count}\n",
        encoding="utf-8",
    )
    os.replace(tmp, textfile_dir / "justbot_logs.prom")


def journal(day: date) -> Iterator[str]:
    since = f"{day.isoformat()} 00:00:00 UTC"
    until = f"{(day + timedelta(days=1)).isoformat()} 00:00:00 UTC"
    command = ["journalctl", "--no-pager", "-o", "json", "--since", since, "--until", until, f"SYSLOG_IDENTIFIER={TAG}"]
    found = 0  # records, not lines: `-- No entries --` is printed to stdout by some versions
    said = ""
    # stderr goes to a file, not a pipe: many warnings (rotated or corrupt journal files) would
    # fill a pipe nobody reads while stdout is read, and both processes would wait forever.
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8", errors="replace"
        ) as proc:
            assert proc.stdout is not None
            for line in proc.stdout:
                if line.lstrip().startswith("{"):
                    found += 1
                    yield line
                else:
                    said += line[:200]
        errors.seek(0)
        said += errors.read(4096).decode("utf-8", "replace")
    if proc.returncode != 0:
        # Some journalctl versions exit 1 on a day with no matching record: a quiet day, not a failure.
        if found == 0 and "no entries" in said.lower():
            return
        raise RuntimeError(f"journalctl failed exit={proc.returncode}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", default=os.environ.get("JUSTBOT_ERROR_LOG_DIR", "/var/log/justbot"))
    parser.add_argument("--textfile-dir", default=os.environ.get("BACKUP_TEXTFILE_DIR", "/var/lib/node-exporter"))
    parser.add_argument("--day", help="UTC day to archive (YYYY-MM-DD); default yesterday")
    args = parser.parse_args(argv)
    today = datetime.now(UTC).date()
    day = date.fromisoformat(args.day) if args.day else today - timedelta(days=1)
    directory = Path(args.dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    target, count = write_day(directory, day, records(journal(day)))
    removed = prune(directory, today)
    write_metric(Path(args.textfile_dir), count, time.time())
    print(f"log_archive_done day={day.isoformat()} errors={count} file={target.name} pruned={len(removed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
