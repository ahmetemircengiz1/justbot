# covers: OPS-001, OPS-010, SEC-110
"""The production layer: Caddy is the only published service, every service keeps the hardened
defaults, images come pinned by digest, and the edge refuses what it must."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
BASE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
PROD = yaml.safe_load((ROOT / "deploy" / "docker-compose.prod.yml").read_text(encoding="utf-8"))
CADDYFILE = (ROOT / "deploy" / "caddy" / "Caddyfile").read_text(encoding="utf-8")
RANGES = (ROOT / "deploy" / "caddy" / "cloudflare-ranges.env").read_text(encoding="utf-8")
DIGEST = re.compile(r"^[\w./-]+@sha256:[0-9a-f]{64}$")
REQUIRED_VARIABLE = re.compile(r"^\$\{[A-Z_]+:\?[^}]+\}$")


def merged(name: str) -> dict:
    service = dict(BASE["services"].get(name, {}))
    service.update(PROD["services"].get(name, {}))
    return service


def test_only_caddy_publishes_ports() -> None:
    published = {name for name in set(BASE["services"]) | set(PROD["services"]) if merged(name).get("ports")}
    assert published == {"caddy"}
    assert "# public: caddy" in (ROOT / "deploy" / "docker-compose.prod.yml").read_text(encoding="utf-8")


def test_every_service_keeps_the_hardened_defaults() -> None:
    for name in set(BASE["services"]) | set(PROD["services"]):
        service = merged(name)
        assert service.get("read_only") is True, name
        assert service.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in service.get("security_opt", []), name
        assert service.get("mem_limit") and service.get("cpus"), name
        assert not service.get("privileged") and service.get("network_mode") != "host", name
        assert not any("docker.sock" in str(v) for v in service.get("volumes", [])), name
    assert merged("caddy").get("cap_add") == ["NET_BIND_SERVICE"]


def test_images_are_pinned_or_required_digests() -> None:
    for name in PROD["services"]:
        image = merged(name)["image"]
        assert DIGEST.match(image.split(" ")[0]) or REQUIRED_VARIABLE.match(image), (name, image)


def test_the_api_trusts_only_caddy_as_a_proxy() -> None:
    caddy_ip = PROD["services"]["caddy"]["networks"]["edge"]["ipv4_address"]
    subnet = ipaddress.ip_network(PROD["networks"]["edge"]["ipam"]["config"][0]["subnet"])
    assert ipaddress.ip_address(caddy_ip) in subnet
    # Dynamic addresses come from a range that leaves Caddy's fixed one alone.
    dynamic = ipaddress.ip_network(PROD["networks"]["edge"]["ipam"]["config"][0]["ip_range"])
    assert ipaddress.ip_address(caddy_ip) not in dynamic
    assert PROD["services"]["api"]["environment"]["FORWARDED_ALLOW_IPS"] == caddy_ip
    # Postgres and Redis stay off the edge; Postgres reaches only the backup store besides.
    assert merged("redis")["networks"] == ["backend"]
    assert merged("postgres")["networks"] == ["backend", "backup"]


def test_the_edge_refuses_everyone_but_cloudflare_and_hides_internal_paths() -> None:
    ranges = RANGES.split("CLOUDFLARE_RANGES=", 1)[1].split()
    assert ranges and all(ipaddress.ip_network(r) for r in ranges)
    assert "@not_cloudflare not remote_ip {$CLOUDFLARE_RANGES}" in CADDYFILE
    assert "abort @not_cloudflare" in CADDYFILE
    # Caddy sorts directives (abort after reverse_proxy, redir before abort) except inside
    # `route`: both answering blocks open with the Cloudflare check inside one. Checked once with
    # `caddy adapt`: handlers abort, respond 404, reverse_proxy on 443; abort, redirect on 80.
    assert CADDYFILE.count("route {\n\t\timport cloudflare_only\n") == 2
    edge = CADDYFILE.split("(edge) {", 1)[1].split("\n}\n", 1)[0]
    assert edge.index("import cloudflare_only") < edge.index("respond @internal 404") < edge.index("reverse_proxy api:8000")
    assert "trusted_proxies static {$CLOUDFLARE_RANGES}" in CADDYFILE
    assert "client_ip_headers CF-Connecting-IP" in CADDYFILE
    assert "/health/deep" in CADDYFILE and "/metrics" in CADDYFILE and "respond @internal 404" in CADDYFILE
    # The api reads the visitor as Caddy resolved it, never a forwarded value the visitor sent.
    assert "header_up X-Forwarded-For {client_ip}" in CADDYFILE
    assert "admin off" in CADDYFILE
    # Plain HTTP redirects only the known hosts; any other Host is cut.
    assert "http:// {\n\tabort\n}" in CADDYFILE
    assert "redir https://{host}{uri} 308" in CADDYFILE.split("http://{$API_HOST}", 1)[1]


def test_postgres_archives_every_segment_and_only_backups_go_out() -> None:
    postgres = PROD["services"]["postgres"]
    command = " ".join(postgres["command"])
    assert "archive_mode=on" in command and "archive_command=pgbackrest archive-push %p" in command
    timeout = int(re.search(r"archive_timeout=(\d+)", command).group(1))
    assert timeout <= 300  # RPO 15 minutes (OPS-051) with room to spare
    env = postgres["environment"]
    assert env["PGBACKREST_REPO1_CIPHER_PASS"].startswith("${BACKUP_POSTGRES_PASSPHRASE:?")
    members = {name for name in set(BASE["services"]) | set(PROD["services"]) if "backup" in merged(name).get("networks", [])}
    assert members == {"postgres", "backup-files"}
    files = PROD["services"]["backup-files"]
    assert files["profiles"] == ["backup"] and files["volumes"] == ["objects:/data/objects:ro"]
    assert "--keep-daily 7 --keep-weekly 4" in files["command"][0]


def test_the_postgres_image_pins_its_backup_tool_and_retention() -> None:
    dockerfile = (ROOT / "deploy" / "postgres" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"pgbackrest=\d+\.\d+(\.\d+)?-\S+", dockerfile)
    assert "PGBACKREST_REPO1_CIPHER_TYPE=aes-256-cbc" in dockerfile
    assert "PGBACKREST_REPO1_RETENTION_FULL=4" in dockerfile and "PGBACKREST_REPO1_RETENTION_DIFF=7" in dockerfile
    assert "USER 999:999" in dockerfile
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["postgres"]["image"]
    assert base.split(" ")[0] in dockerfile  # the same pgvector image underneath


def test_the_drill_never_archives_into_the_store() -> None:
    drill = yaml.safe_load((ROOT / "deploy" / "backup" / "docker-compose.drill.yml").read_text(encoding="utf-8"))
    assert drill["name"] == "justbot-drill"
    assert "archive_mode=off" in drill["services"]["restore"]["command"]
    script = (ROOT / "deploy" / "backup" / "restore_drill.py").read_text(encoding="utf-8")
    assert '"--archive-mode=off"' in script and '"down", "-v"' not in script
