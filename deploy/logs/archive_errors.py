#!/usr/bin/env python3
"""Daily error-log archive (OPS-031): journald keeps every container log for 30 days
(deploy/logs/journald-justbot.conf); error records are kept for 90 days here.

Run on the server by the systemd timer in docs/runbooks/loglar.md, once a day after midnight
UTC. It reads yesterday's (UTC) records of the justbot containers from journald, keeps the
error ones, writes them gzip-compressed to `<dir>/errors-YYYY-MM-DD.jsonl.gz` (owner-only),
deletes archives older than 90 days, and writes a textfile metric for node-exporter so the
LogArchiveStale alert fires when this job stops.

Logs are already redacted at the source (backend/app/logging_setup.py); nothing is added here.
Standard library only: the server's python3, no virtualenv.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

TAG = "justbot"  # the journald `tag` every service sets (deploy/docker-compose.prod.yml)
KEEP_DAYS = 90
NAME = re.compile(r"^errors-(\d{4}-\d{2}-\d{2})\.jsonl\.gz$")
ERROR_LEVELS = frozenset({"error", "critical", "fatal", "panic", "alert", "emerg", "emergency"})
# Postgres writes every line to stderr; its own level says which are errors.
POSTGRES_LEVEL = re.compile(r"\b(DEBUG\d?|LOG|INFO|NOTICE|WARNING|ERROR|FATAL|PANIC|DETAIL|HINT|STATEMENT|CONTEXT):\s")
POSTGRES_ERRORS = frozenset({"ERROR", "FATAL", "PANIC"})
STDERR_PRIORITY = "3"  # docker's journald driver: stdout 6, stderr 3


def is_error(entry: dict[str, object]) -> bool:
    """Whether one journald record (journalctl -o json) is an error."""
    message = entry.get("MESSAGE")
    if not isinstance(message, str) or not message.strip():
        return False  # binary or empty messages are not archived
    try:
        payload = json.loads(message)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        level = payload.get("level")
        return isinstance(level, str) and level.strip().lower() in ERROR_LEVELS
    found = POSTGRES_LEVEL.search(message)
    if found:
        return found.group(1) in POSTGRES_ERRORS
    # A plain line on stderr (a crash before logging was configured, a traceback) is an error.
    return entry.get("PRIORITY") == STDERR_PRIORITY


def records(lines: Iterable[str]) -> Iterator[dict[str, object]]:
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


def archived(entry: dict[str, object]) -> dict[str, object]:
    """The archived form: when, which container, the message. No other journald field."""
    stamp = entry.get("__REALTIME_TIMESTAMP")
    ts = None
    if isinstance(stamp, str) and stamp.isdigit():
        ts = datetime.fromtimestamp(int(stamp) / 1_000_000, tz=UTC).isoformat(timespec="milliseconds")
    return {"ts": ts, "container": entry.get("CONTAINER_NAME"), "message": entry.get("MESSAGE")}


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
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace") as proc:
        assert proc.stdout is not None
        yield from proc.stdout
    if proc.returncode != 0:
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
