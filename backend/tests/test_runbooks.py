# covers: OPS-071
"""Every endpoint a runbook names exists and its SQL runs: an incident is no time to find that a
path moved or a column was renamed."""

from __future__ import annotations

import importlib
import pkgutil
import re
from pathlib import Path

import pytest

import app.routers

RUNBOOKS = Path(__file__).resolve().parents[2] / "docs" / "runbooks"
CITED = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE) (/(?:admin|platform)/api/[^\s`]+)")
REQUIRED = (
    "llm-kesintisi.md",
    "postgres-geri-yukleme.md",
    "redis-kaybi.md",
    "anahtar-sizintisi.md",
    "prompt-sizintisi.md",
    "kiraci-sizintisi.md",
    "maliyet-patlamasi.md",
    "zararli-icerik.md",
    "alan-adi-dogrulama.md",
)


def _routes() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for module in pkgutil.iter_modules(app.routers.__path__):
        router = getattr(importlib.import_module(f"app.routers.{module.name}"), "router", None)
        for route in getattr(router, "routes", []):
            shape = re.sub(r"\{[^}]+\}", "{}", route.path)
            found |= {(method, shape) for method in getattr(route, "methods", set())}
    return found


def test_every_runbook_of_spec_07_exists() -> None:
    assert [name for name in REQUIRED if not (RUNBOOKS / name).is_file()] == []
    assert (RUNBOOKS.parent / "olaylar" / "SABLON.md").is_file()


def test_every_cited_endpoint_exists() -> None:
    routes = _routes()
    cited = [
        (path.name, method, re.sub(r"\{[^}]+\}", "{}", url.rstrip(".,;)")))
        for path in sorted(RUNBOOKS.glob("*.md"))
        for method, url in CITED.findall(path.read_text(encoding="utf-8"))
    ]
    assert cited, "no endpoint is cited"
    assert [c for c in cited if (c[1], c[2]) not in routes] == []


def _block(name: str, fence: str) -> str:
    text = (RUNBOOKS / name).read_text(encoding="utf-8")
    found = re.search(rf"```{fence}\n(.*?)```", text, re.S)
    assert found, f"no {fence} block in {name}"
    return found.group(1)


@pytest.mark.db
async def test_the_rls_check_of_the_leak_runbook_runs_and_finds_nothing(superuser_conn) -> None:
    query = "\n".join(line.strip() for line in _block("kiraci-sizintisi.md", "sql").splitlines())
    assert await superuser_conn.fetch(query) == []


@pytest.mark.db
async def test_the_evidence_query_of_the_content_runbook_runs(superuser_conn) -> None:
    script = _block("zararli-icerik.md", "bash")
    query = script.split("<<'SQL'", 1)[1].split("\n", 1)[1].rsplit("SQL", 1)[0]
    query = "\n".join(line.strip() for line in query.splitlines()).replace(":'doc'", "$1").rstrip().rstrip(";")
    assert await superuser_conn.fetch(query, "doc_missing") == []
