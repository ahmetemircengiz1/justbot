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
    assert sorted(p.name for p in written) == [".public-docs", "index.html", "openapi.json", "style.css", "widget.html"]
    for page in ("index.html", "widget.html"):
        text = (tmp_path / "site" / page).read_text(encoding="utf-8")
        assert "<script" not in text and "default-src 'none'" in text
    guide = (tmp_path / "site" / "widget.html").read_text(encoding="utf-8")
    assert "docs/kararlar" not in guide and "loader-release" not in guide  # internal blocks dropped
    assert "&lt;!--" not in guide and "data-widget" in guide


def test_the_build_replaces_its_own_earlier_output(tmp_path) -> None:
    out = tmp_path / "site"
    docs.build(out)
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


@pytest.mark.parametrize(
    "source",
    [
        "a\n<!-- internal -->\nsecret\n<!-- /Internal -->\nb",  # misspelt close
        "a\n<!--internal-->\nsecret\n<!--/internal-->\nb",  # no spaces
        "a\n<!-- internal -->\nsecret\nb",  # never closed
    ],
)
def test_a_broken_internal_marker_stops_the_build(source) -> None:
    with pytest.raises(docs.LeakError):
        docs.markdown(source)


def test_comments_inside_code_fences_are_kept() -> None:
    assert "&lt;!-- keep me --&gt;" in docs.markdown("```html\n<!-- keep me -->\n<div></div>\n```")


def test_a_list_that_starts_indented_stays_well_formed() -> None:
    out = docs.markdown("  - x\n- y")
    assert out.count("<ul>") == out.count("</ul>") and out.count("<li>") == out.count("</li>")


def test_bold_may_hold_code() -> None:
    assert docs._inline("**Sitenin `X`'i:** ok") == "<strong>Sitenin <code>X</code>&#x27;i:</strong> ok"


def test_two_models_with_one_public_name_are_refused() -> None:
    doc = {
        "paths": {"/v1/x": {"post": op(ref="app__a__Out")}},
        "components": {"schemas": {
            "app__a__Out": {"properties": {"b": {"$ref": "#/components/schemas/app__b__Out"}}},
            "app__b__Out": {"properties": {}},
        }},
    }
    with pytest.raises(docs.LeakError):
        docs.public_schema(doc, "1")


def test_the_key_header_is_the_security_scheme_not_an_optional_parameter() -> None:
    doc = json.loads(json.dumps(APP_DOC))
    doc["paths"]["/v1/bots/{bot_id}/messages"]["post"]["parameters"] = [
        {"name": "authorization", "in": "header", "required": False, "schema": {"type": "string"}},
        {"name": "bot_id", "in": "path", "required": True, "schema": {"type": "string"}},
    ]
    params = docs.public_schema(doc, "1")["paths"]["/v1/bots/{bot_id}/messages"]["post"]["parameters"]
    assert [p["name"] for p in params] == ["bot_id"]


@pytest.mark.parametrize("where", ["root", "docs", "parent", "build"])
def test_the_output_may_never_be_the_repository(where) -> None:
    # Only the guard is called: a build is never pointed at the repository in a test.
    out = {"root": docs.ROOT, "docs": docs.ROOT / "docs", "parent": docs.ROOT.parent, "build": docs.ROOT / "build"}[where]
    with pytest.raises(SystemExit):
        docs.safe_target(out)


def test_a_folder_under_build_or_outside_the_repository_is_allowed(tmp_path) -> None:
    assert docs.safe_target(docs.ROOT / "build" / "public-docs") == (docs.ROOT / "build" / "public-docs").resolve()
    assert docs.safe_target(tmp_path / "new") == (tmp_path / "new").resolve()


def test_a_foreign_directory_is_not_emptied(tmp_path) -> None:
    out = tmp_path / "mine"
    out.mkdir()
    (out / "photo.jpg").write_text("x")
    with pytest.raises(SystemExit):
        docs.build(out)
    assert (out / "photo.jpg").exists()


def test_the_streamed_answer_is_documented() -> None:
    schema = json.loads(docs.SCHEMA.read_text(encoding="utf-8"))
    content = schema["paths"]["/v1/bots/{bot_id}/messages"]["post"]["responses"]["200"]["content"]
    assert {"application/json", "text/event-stream"} <= set(content)


def test_a_fence_the_two_passes_read_differently_cannot_leak() -> None:
    # A no-break space before a fence: both passes read the same fences, so the marked lines are
    # code in both (and a built page showing a marker stops the build, below), never prose.
    out = docs.markdown("\u00a0```\nx\n```\n<!-- internal -->\nsecret\n<!-- /internal -->\n```\ny\n```\n")
    assert "<p>&lt;!-- internal" not in out and "<pre><code>&lt;!-- internal --&gt;" in out


def test_an_internal_marker_on_a_built_page_stops_the_build(tmp_path) -> None:
    guide = tmp_path / "guide.md"
    guide.write_text("```\n<!-- internal -->\n```\n", encoding="utf-8")  # shown as code
    with pytest.raises(docs.LeakError):
        docs.build(tmp_path / "site", guide_path=guide)
