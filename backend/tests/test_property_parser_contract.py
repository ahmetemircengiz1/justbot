# covers: ARC-010, ING-012
"""The worker's copy of the sandbox protocol and result schema stays in step with parser/app."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.services.content import parsed, parser_client
from app.services.crawl import page
from app.services.content.job_states import FAILURE_CODES

PARSER_APP = Path(__file__).resolve().parents[2] / "parser" / "app"


def _load(name: str) -> ModuleType:
    """A parser module by file: both packages are called `app`, so no import by name."""
    spec = importlib.util.spec_from_file_location(f"sandbox_{name}", PARSER_APP / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sandbox_protocol = _load("protocol")
sandbox_blocks = _load("blocks")
sandbox_page = _load("page")


def test_protocol_constants_match():
    assert parser_client.PROTOCOL_VERSION == sandbox_protocol.VERSION
    assert parser_client.MAX_HEADER_BYTES == sandbox_protocol.MAX_HEADER_BYTES
    assert parser_client.KINDS == sandbox_protocol.KINDS
    assert parser_client.ERROR_CODES == sandbox_protocol.ERROR_CODES


def test_every_sandbox_code_is_a_job_failure_code():
    assert set(sandbox_protocol.ERROR_CODES) <= FAILURE_CODES


@pytest.mark.parametrize(
    "name",
    ["BLOCK_TYPES", "BLOCK_KEYS", "META_KEYS", "MAX_BLOCKS", "MAX_TEXT_CHARS", "MAX_TOTAL_CHARS", "MAX_LEVEL",
     "MAX_PAGE", "MAX_ATTRS", "MAX_ATTR_KEY", "MAX_ATTR_TEXT", "MAX_WARNINGS", "META_COUNTS", "WARNINGS"],
)
def test_schema_constants_match(name):
    assert getattr(parsed, name) == getattr(sandbox_blocks, name)


@pytest.mark.parametrize(
    "name", ["PAGE_KEYS", "DATE_PLACES", "MAX_LINKS", "MAX_LINK_CHARS", "MAX_PAGE_TITLE", "MAX_COUNT"]
)
def test_page_schema_constants_match(name):
    assert getattr(page, name) == getattr(sandbox_page, name)


def test_page_patterns_match():
    assert page.ISO_DATE.pattern == sandbox_page.ISO_DATE.pattern
    assert page._UNPRINTABLE.pattern == sandbox_page._UNPRINTABLE.pattern


_page_values = st.fixed_dictionaries(
    {
        "title": st.one_of(st.text(max_size=5), st.just("x" * 301), st.integers()),
        "links": st.one_of(st.lists(st.one_of(st.text(max_size=8), st.just("base https://a.b/")), max_size=3), st.text(max_size=2)),
        "dates": st.dictionaries(
            st.sampled_from(["structured", "time", "text", "other"]),
            st.one_of(st.sampled_from(["2026-11-01", "2026-13-01", "1899-01-01", ""]), st.integers()),
            max_size=3,
        ),
        "noindex": st.one_of(st.booleans(), st.integers(min_value=0, max_value=1)),
        "scripts": st.one_of(st.integers(min_value=-1, max_value=3), st.booleans()),
        "chars": st.integers(min_value=-1, max_value=3),
        "sha256": st.one_of(st.none(), st.just("a" * 64), st.just("A" * 64), st.text(max_size=3)),
    },
    optional={"extra": st.integers()},
)


@given(_page_values)
def test_a_page_description_is_accepted_or_refused_never_crashes(value):
    try:
        info = page.check_page({"page": value})
    except ValueError:
        return
    assert (info.sha256 is None) == (info.chars == 0)
    assert all(not link.startswith("base ") for link in info.links)


_names = st.one_of(st.sampled_from(["article", "ocr", "row_count", "x" * 32, "x" * 33, "", "bad key", "ş", "a_b"]), st.text(max_size=4))
_scalars = st.one_of(
    st.none(), st.booleans(), st.integers(min_value=-(2**54), max_value=2**54), st.floats(allow_nan=True),
    st.text(max_size=3), st.just("x" * 200), st.just("x" * 201), st.lists(st.integers(), max_size=1),
)
_blocks = st.fixed_dictionaries(
    {
        "type": st.sampled_from(["heading", "paragraph", "list", "table", "article", "image"]),
        "level": st.one_of(st.none(), st.integers(min_value=-1, max_value=10), st.booleans()),
        "text": st.one_of(st.text(max_size=20), st.integers()),
        "page": st.one_of(st.none(), st.integers(min_value=-1, max_value=100_001), st.just("1")),
        "attrs": st.one_of(st.dictionaries(_names, _scalars, max_size=3), st.lists(st.integers(), max_size=1)),
    },
    optional={"extra": st.integers()},
)
_meta = st.fixed_dictionaries(
    {},
    optional={
        "pages": st.one_of(st.none(), st.integers(min_value=-1, max_value=10**8), st.booleans()),
        "ocr_pages": st.integers(min_value=-1, max_value=5),
        "ocr_low_confidence_pages": st.one_of(st.integers(min_value=-1, max_value=100_001), st.floats(max_value=3)),
        "tables": st.integers(min_value=0, max_value=5),
        "articles": st.one_of(st.none(), st.integers(min_value=-1, max_value=100_001), st.booleans()),
        "warnings": st.one_of(
            st.lists(st.one_of(_names, st.sampled_from(["pages_without_text", "poorly_structured", "ocr_low_confidence"])), max_size=3),
            st.text(max_size=3),
        ),
        "unknown": st.integers(),
    },
)
_documents = st.one_of(
    st.fixed_dictionaries({"blocks": st.lists(_blocks, max_size=3), "meta": _meta}),
    st.fixed_dictionaries({"blocks": st.lists(_blocks, max_size=1)}),
    st.none(),
    st.lists(st.integers(), max_size=1),
)


def _verdict(check, document) -> bool:
    try:
        check(document)
    except ValueError:
        return False
    return True


@given(_documents)
def test_both_sides_accept_and_refuse_the_same_documents(document):
    assert _verdict(parsed.check_document, document) == _verdict(sandbox_blocks.check_document, document)


@given(_documents)
def test_accepted_documents_survive_json(document):
    if _verdict(parsed.check_document, document):
        again = json.loads(json.dumps(document))
        assert _verdict(parsed.check_document, again)
