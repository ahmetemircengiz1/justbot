"""The public API documentation site (Spec 05 API-007): built from the committed schema and the
embedding guide, with nothing but the institution API in it and no markup from its sources.
covers: API-007
"""

from __future__ import annotations

import json
import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

import public_api_docs as docs


def op(tag: str = "institution-api", ref: str | None = "AskIn") -> dict:
    body = {"content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{ref}"}}}} if ref else None
    out = {"tags": [tag], "responses": {"200": {"description": "ok"}}}
    if body:
        out["requestBody"] = body
    return out


APP_DOC = {
    "openapi": "3.1.0",
    "paths": {
        "/v1/bots/{bot_id}/messages": {"post": op()},
        "/admin/api/bots": {"get": op("panel", "Secret")},
        "/v1/chat/sessions": {"post": op("chat", "Secret")},
        "/health": {"get": op("health", None)},
    },
    "components": {
        "schemas": {
            "AskIn": {"properties": {"usage": {"$ref": "#/components/schemas/app__routers__api_chat__UsageOut"}}},
            "app__routers__api_chat__UsageOut": {"title": "app__routers__api_chat__UsageOut", "properties": {}},
            "Secret": {"properties": {"password_hash": {"type": "string"}}},
        }
    },
}


def test_only_the_institution_api_and_what_it_reaches_are_kept() -> None:
    schema = docs.public_schema(APP_DOC, "1.2.3")
    assert list(schema["paths"]) == ["/v1/bots/{bot_id}/messages"]
    assert set(schema["components"]["schemas"]) == {"AskIn", "UsageOut"}  # not Secret, no module path
    text = json.dumps(schema)
    assert "app__" not in text and "password_hash" not in text and "/admin" not in text
    assert schema["info"]["version"] == "1.2.3"
    assert schema["paths"]["/v1/bots/{bot_id}/messages"]["post"]["security"] == [{"institutionKey": []}]


def test_an_institution_route_outside_v1_is_refused() -> None:
    doc = {**APP_DOC, "paths": {"/internal/x": {"get": op()}}}
    with pytest.raises(docs.LeakError):
        docs.public_schema(doc, "1")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s["paths"].update({"/admin/api/x": {"get": {"tags": ["institution-api"]}}}),
        lambda s: s["paths"].update({"/v1/widget/config": {"get": {"tags": ["institution-api"]}}}),
        lambda s: s["paths"]["/v1/bots/{bot_id}/messages"]["post"].update({"tags": ["panel"]}),
        lambda s: s["components"]["schemas"]["AskIn"].update({"description": "see x-internal-token"}),
    ],
)
def test_the_check_refuses_anything_but_the_institution_api(mutate) -> None:
    schema = docs.public_schema(APP_DOC, "1")
    mutate(schema)
    with pytest.raises(docs.LeakError):
        docs.check(schema)


def test_the_committed_schema_is_public_and_the_site_builds(tmp_path) -> None:
    schema = json.loads(docs.SCHEMA.read_text(encoding="utf-8"))
    docs.check(schema)
    assert any(path.endswith("/messages") for path in schema["paths"])
    written = docs.build(tmp_path / "site")
    assert sorted(p.name for p in written) == ["index.html", "openapi.json", "style.css", "widget.html"]
    for page in ("index.html", "widget.html"):
        text = (tmp_path / "site" / page).read_text(encoding="utf-8")
        assert "<script" not in text and "default-src 'none'" in text
    guide = (tmp_path / "site" / "widget.html").read_text(encoding="utf-8")
    assert "docs/kararlar" not in guide and "loader-release" not in guide  # internal blocks dropped
    assert "&lt;!--" not in guide and "data-widget" in guide


def test_the_build_empties_its_output_first(tmp_path) -> None:
    out = tmp_path / "site"
    out.mkdir()
    (out / "stale.html").write_text("old")
    docs.build(out)
    assert not (out / "stale.html").exists()


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("# Başlık", "<h1>Başlık</h1>"),
        ("Metin `kod` ve **kalın**.", "<p>Metin <code>kod</code> ve <strong>kalın</strong>.</p>"),
        ("- bir\n- iki", "<ul><li>\nbir\n</li><li>\niki\n</li></ul>"),
        ("```html\n<script>x</script>\n```", "<pre><code>&lt;script&gt;x&lt;/script&gt;</code></pre>"),
        ("<b>raw</b>", "<p>&lt;b&gt;raw&lt;/b&gt;</p>"),
        ("a\n<!-- internal -->\ngizli\n<!-- /internal -->\nb", "<p>a b</p>"),  # the block is gone
    ],
)
def test_the_markdown_subset(source, expected) -> None:
    assert docs.markdown(source) == expected


@given(st.text(max_size=300))
def test_no_markdown_input_produces_a_tag_it_did_not_mean(text) -> None:
    out = docs.markdown(text)
    tags = set(re.findall(r"</?([a-zA-Z0-9]+)", out))
    assert tags <= {"h1", "h2", "h3", "h4", "p", "ul", "li", "pre", "code", "strong"}


@given(st.text(max_size=80), st.text(max_size=80))
def test_schema_text_is_always_escaped(summary, field) -> None:
    schema = docs.public_schema(APP_DOC, "1")
    schema["paths"]["/v1/bots/{bot_id}/messages"]["post"]["summary"] = summary
    schema["components"]["schemas"]["AskIn"]["properties"] = {field: {"type": "string", "description": summary}}
    page = docs.api_page(schema)
    assert "<script" not in page.lower().replace("&lt;script", "")
    tags = set(re.findall(r"</?([a-zA-Z0-9]+)", page))
    assert tags <= {"h1", "h2", "h3", "p", "a", "section", "span", "code", "strong", "table", "tr", "th", "td"}
