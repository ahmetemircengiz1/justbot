# covers: OPS-031
"""Log retention: every production container logs to journald under one tag, journald keeps 30
days with daily rotation, and the nightly archive keeps error records for 90 days."""

from __future__ import annotations

import configparser
import gzip
import importlib.util
import json
import os
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "logs" / "archive_errors.py"
spec = importlib.util.spec_from_file_location("archive_errors", SCRIPT)
assert spec and spec.loader
archive = importlib.util.module_from_spec(spec)
sys.modules["archive_errors"] = archive
spec.loader.exec_module(archive)


def _compose(path: str) -> dict:
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["services"]


def test_every_production_service_logs_to_journald_under_the_tag() -> None:
    base, prod, monitoring = _compose("docker-compose.yml"), _compose("deploy/docker-compose.prod.yml"), _compose("deploy/docker-compose.monitoring.yml")
    for name in set(base) | set(prod):
        logging = (prod.get(name) or {}).get("logging")
        assert logging == {"driver": "journald", "options": {"tag": archive.TAG}}, name
    for name, service in monitoring.items():
        if name in prod:
            continue  # an overlay of a production service: the production logging stays
        assert service.get("logging") == {"driver": "journald", "options": {"tag": archive.TAG}}, name


def test_journald_keeps_thirty_days_with_daily_rotation() -> None:
    conf = configparser.ConfigParser()
    conf.optionxform = str  # type: ignore[assignment,method-assign]
    conf.read(ROOT / "deploy" / "logs" / "journald-justbot.conf", encoding="utf-8")
    journal = conf["Journal"]
    assert journal["Storage"] == "persistent"
    assert journal["MaxRetentionSec"] == "30day"
    assert journal["MaxFileSec"] == "1day"
    assert journal["SystemMaxUse"]


def _entry(message: str, priority: str = "6", name: str = "justbot-api-1") -> dict[str, object]:
    return {"MESSAGE": message, "PRIORITY": priority, "CONTAINER_NAME": name, "__REALTIME_TIMESTAMP": "1766534400000000"}


@pytest.mark.parametrize(
    ("message", "priority", "expected"),
    [
        (json.dumps({"level": "ERROR", "event": "x"}), "6", True),
        (json.dumps({"level": "CRITICAL", "event": "x"}), "6", True),
        (json.dumps({"level": "INFO", "event": "x"}), "6", False),
        (json.dumps({"level": "WARNING", "event": "x"}), "3", False),
        (json.dumps({"level": "error", "msg": "caddy"}), "3", True),
        (json.dumps({"level": "info", "msg": "caddy"}), "3", False),
        ("2026-12-24 00:00:01 UTC [1] ERROR:  duplicate key value", "3", True),
        ("2026-12-24 00:00:01 UTC [1] FATAL:  password authentication failed", "3", True),
        ("2026-12-24 00:00:01 UTC [1] LOG:  checkpoint complete", "3", False),
        ("2026-12-24 00:00:01 UTC [1] DETAIL:  Key (id)=(1) already exists.", "3", False),
        ("Traceback (most recent call last):", "3", True),
        ("1:M 24 Dec 2026 00:00:01.000 * Ready to accept connections", "6", False),
        ("", "3", False),
    ],
)
def test_what_counts_as_an_error(message: str, priority: str, expected: bool) -> None:
    assert archive.is_error(_entry(message, priority)) is expected


def test_a_day_is_written_owner_only_with_only_its_errors(tmp_path: Path) -> None:
    lines = [
        json.dumps(_entry(json.dumps({"level": "ERROR", "event": "boom"}))),
        json.dumps(_entry(json.dumps({"level": "INFO", "event": "fine"}))),
        "not json",
        json.dumps({**_entry("x"), "MESSAGE": [1, 2]}),  # journald's binary form
    ]
    target, count = archive.write_day(tmp_path, date(2026, 12, 23), archive.records(lines))
    assert count == 1 and target.name == "errors-2026-12-23.jsonl.gz"
    rows = [json.loads(line) for line in gzip.decompress(target.read_bytes()).decode("utf-8").splitlines()]
    assert rows == [{"ts": "2025-12-24T00:00:00.000+00:00", "container": "justbot-api-1", "message": json.dumps({"level": "ERROR", "event": "boom"})}]
    if os.name == "posix":
        assert target.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == [target.name]  # no temporary file left


def test_a_failed_read_leaves_no_archive(tmp_path: Path) -> None:
    def broken():
        yield json.dumps(_entry(json.dumps({"level": "ERROR", "event": "boom"})))
        raise RuntimeError("journalctl failed exit=1")

    with pytest.raises(RuntimeError):
        archive.write_day(tmp_path, date(2026, 12, 23), archive.records(broken()))
    assert list(tmp_path.iterdir()) == []


def test_prune_keeps_ninety_days_and_only_touches_its_own_files(tmp_path: Path) -> None:
    today = date(2026, 12, 24)
    for name in ["errors-2026-09-25.jsonl.gz", "errors-2026-09-24.jsonl.gz", "errors-2026-01-01.jsonl.gz", "notes.txt", "errors-2026-02-30.jsonl.gz", "errors-2020-01-01.jsonl.gz.bak"]:
        (tmp_path / name).write_bytes(b"x")
    removed = {p.name for p in archive.prune(tmp_path, today)}
    assert removed == {"errors-2026-09-24.jsonl.gz", "errors-2026-01-01.jsonl.gz"}
    assert {p.name for p in tmp_path.iterdir()} == {"errors-2026-09-25.jsonl.gz", "notes.txt", "errors-2026-02-30.jsonl.gz", "errors-2020-01-01.jsonl.gz.bak"}


def test_the_metric_the_alert_reads_is_written(tmp_path: Path) -> None:
    archive.write_metric(tmp_path, 3, 1_766_534_400.0)
    text = (tmp_path / "justbot_logs.prom").read_text(encoding="utf-8")
    assert "justbot_log_archive_last_ok_timestamp_seconds 1766534400" in text
    alerts = (ROOT / "deploy" / "monitoring" / "alerts.yml").read_text(encoding="utf-8")
    assert "justbot_log_archive_last_ok_timestamp_seconds" in alerts


_json_values = st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=20), lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=8), c, max_size=3), max_leaves=8)


@settings(max_examples=300, deadline=None)
@given(st.dictionaries(st.sampled_from(["MESSAGE", "PRIORITY", "CONTAINER_NAME", "__REALTIME_TIMESTAMP", "OTHER"]), _json_values | st.text(max_size=80)))
def test_any_journald_record_is_judged_without_crashing(entry: dict[str, object]) -> None:
    assert archive.is_error(entry) in (True, False)
    row = archive.archived(entry)
    assert set(row) == {"ts", "container", "message"}


@settings(max_examples=200, deadline=None)
@given(st.text(max_size=200))
def test_any_line_is_read_without_crashing(line: str) -> None:
    for entry in archive.records([line]):
        assert isinstance(entry, dict)
