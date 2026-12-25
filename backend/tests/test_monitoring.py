# covers: OPS-032, SEC-110 (Spec 07 sections 5.2-5.4)
"""The monitoring layer: every alert and panel reads a metric the code defines, every alert has a
runbook entry, nothing is public and no secret sits in the repo."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from app.services.observability import metrics

ROOT = Path(__file__).resolve().parents[2]
MON = ROOT / "deploy" / "monitoring"
COMPOSE = yaml.safe_load((ROOT / "deploy" / "docker-compose.monitoring.yml").read_text(encoding="utf-8"))
ALERTS = yaml.safe_load((MON / "alerts.yml").read_text(encoding="utf-8"))["groups"][0]["rules"]
DASHBOARD = json.loads((MON / "grafana" / "dashboards" / "overview.json").read_text(encoding="utf-8"))
RUNBOOK = (ROOT / "docs" / "runbooks" / "alarmlar.md").read_text(encoding="utf-8")
DIGEST = re.compile(r"^[\w./-]+@sha256:[0-9a-f]{64}$")
SUFFIXES = ("_total", "_bucket", "_count", "_sum")
# Written by a script into node-exporter's textfile directory, not by the api.
EXTERNAL = {
    "justbot_backup_last_success_timestamp_seconds",
    "justbot_wal_last_archived_timestamp_seconds",
    "justbot_wal_last_failed_timestamp_seconds",
    "justbot_wal_checked_timestamp_seconds",
    "justbot_synthetic_check_ok",
    "justbot_synthetic_last_run_timestamp_seconds",
    "justbot_log_archive_last_ok_timestamp_seconds",
}


def _ours() -> set[str]:
    names: set[str] = set()
    for collector in metrics.REGISTRY._collector_to_names:  # the registry's own index
        names.update(metrics.REGISTRY._collector_to_names[collector])
    return names


def _used(expr: str) -> set[str]:
    return set(re.findall(r"\b(justbot_[a-z_]+|node_[a-z_]+)\b", expr))


def test_every_alert_and_panel_reads_a_defined_metric() -> None:
    ours = _ours()
    exprs = [rule["expr"] for rule in ALERTS]
    exprs += [target["expr"] for panel in DASHBOARD["panels"] for target in panel["targets"]]
    for expr in exprs:
        for name in _used(expr):
            if name.startswith("node_") or name in EXTERNAL:
                continue  # node-exporter's
            assert name in ours or any(name == base + s for base in ours for s in SUFFIXES), name


def test_every_alert_has_a_severity_and_a_runbook_entry() -> None:
    for rule in ALERTS:
        assert rule["labels"]["severity"] in {"P1", "P2", "P3"}, rule["alert"]
        anchor = rule["annotations"]["runbook"].split("#", 1)[1]
        assert anchor == rule["alert"].lower()
        assert f"\n## {rule['alert']}\n" in RUNBOOK, rule["alert"]


def test_the_backup_script_writes_the_metric_the_alert_reads() -> None:
    script = (ROOT / "deploy" / "backup" / "backup.sh").read_text(encoding="utf-8")
    assert "justbot_backup_last_success_timestamp_seconds" in script
    assert "--collector.textfile.directory=/host/var/lib/node-exporter" in COMPOSE["services"]["node-exporter"]["command"]
    # Written last, and atomically: a failed run never moves the time.
    assert script.index("pgbackrest backup") < script.index("backup-files") < script.index("mv ")


def test_only_grafana_publishes_and_only_on_loopback() -> None:
    published = {name: s["ports"] for name, s in COMPOSE["services"].items() if s.get("ports")}
    assert published == {"grafana": ["127.0.0.1:3000:3000"]}
    assert COMPOSE["networks"]["metrics"] == {"internal": True}


def test_images_are_pinned_and_services_hardened() -> None:
    for name, service in COMPOSE["services"].items():
        if name == "api":
            assert set(service) == {"networks"}  # only joins the scrape network
            continue
        assert DIGEST.match(service["image"].split(" ")[0]), name
        assert service["read_only"] is True and service["cap_drop"] == ["ALL"], name
        assert "no-new-privileges:true" in service["security_opt"], name
        assert service["mem_limit"] and service["cpus"], name


def test_no_secret_is_written_in_the_repo() -> None:
    assert COMPOSE["secrets"]["metrics_token"] == {"environment": "HEALTH_DEEP_TOKEN"}
    prometheus = (MON / "prometheus.yml").read_text(encoding="utf-8")
    assert "files: [/run/secrets/metrics_token]" in prometheus
    example = (MON / "alertmanager.example.yml").read_text(encoding="utf-8")
    assert "smtp_auth_password_file:" in example and "url_file:" in example
    assert not re.search(r"(?m)^\s*(smtp_auth_password|url):", example)
    grafana = COMPOSE["services"]["grafana"]["environment"]
    assert "GF_SECURITY_ADMIN_PASSWORD" not in grafana and grafana["GF_AUTH_ANONYMOUS_ENABLED"] == "false"


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_alert_rules_fire_as_specified() -> None:
    image = COMPOSE["services"]["prometheus"]["image"].split(" ")[0]
    try:
        run = subprocess.run(  # noqa: S603 - fixed arguments, our own pinned image
            ["docker", "run", "--rm", "--entrypoint", "promtool", "-v", f"{MON}:/m:ro", "-w", "/m", image, "test", "rules", "alerts.test.yml"],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.skip("docker did not answer")
    if "Cannot connect to the Docker daemon" in run.stderr or "error during connect" in run.stderr:
        pytest.skip("docker is not running")
    assert run.returncode == 0, run.stdout + run.stderr
