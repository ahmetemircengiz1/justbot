"""The committed public API schema is the app's own (Spec 05 API-007): a route or a model that
changes without `python scripts/public_api_docs.py export` fails here.
covers: API-007
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("public_api_docs", ROOT / "scripts" / "public_api_docs.py")
assert spec is not None and spec.loader is not None
docs = importlib.util.module_from_spec(spec)
sys.modules["public_api_docs"] = docs
spec.loader.exec_module(docs)


def test_the_committed_public_schema_matches_the_app(settings) -> None:
    from app.main import create_app

    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    built = docs.public_schema(create_app(settings).openapi(), version)
    committed = json.loads(docs.SCHEMA.read_text(encoding="utf-8"))
    assert built == committed, "run: python scripts/public_api_docs.py export"


def test_every_institution_api_route_is_documented_and_nothing_else(settings) -> None:
    from app.main import create_app

    app_doc = create_app(settings).openapi()
    ours = {
        (path, method)
        for path, item in app_doc["paths"].items()
        for method, op in item.items()
        if "institution-api" in op.get("tags", [])
    }
    committed = json.loads(docs.SCHEMA.read_text(encoding="utf-8"))
    published = {(path, method) for path, item in committed["paths"].items() for method in item}
    assert published == ours and ours
