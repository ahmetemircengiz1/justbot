"""Property tests for the public API documentation site (Spec 05 API-007): no Markdown input and
no schema text puts markup into the pages that the builder did not mean.
covers: API-007, CON-031
"""

from __future__ import annotations

import re

from hypothesis import given
from hypothesis import strategies as st

import public_api_docs as docs
from test_public_api_docs import APP_DOC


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
