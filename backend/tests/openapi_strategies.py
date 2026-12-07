"""Hypothesis strategies built from the app's OpenAPI document (CON-031).

Every operation in the schema becomes a request strategy: declared path,
query and header parameters get values shaped by their schema (plus hostile
text), bodies follow the declared JSON schema or are raw junk, and some
requests use an undeclared method or extra parameters. Nothing here is
route-specific, so a new endpoint is covered as soon as it is in the schema.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from hypothesis import strategies as st

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
HOSTILE_TEXT = st.sampled_from(
    ["", " ", "null", "0", "-1", "1e309", "NaN", "../../etc/passwd", "%00", "' OR 1=1 --", "<script>", "İıŞşĞğ", "‮", "a" * 5000]
)
# Header values must be encodable on the wire (latin-1, no CR/LF/NUL).
HEADER_TEXT = st.text(
    alphabet=st.characters(min_codepoint=0x20, max_codepoint=0xFF, exclude_characters="\x7f"), max_size=200
)
JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False) | st.text(max_size=50),
    lambda inner: st.lists(inner, max_size=5) | st.dictionaries(st.text(max_size=10), inner, max_size=5),
    max_leaves=20,
)


@dataclass
class GeneratedRequest:
    method: str
    path: str
    template: str
    query: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    content: bytes | None = None


def _resolve(schema: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        node: Any = doc
        for part in schema["$ref"].removeprefix("#/").split("/"):
            node = node[part]
        schema = node
    return schema


def from_schema(schema: dict[str, Any] | None, doc: dict[str, Any], depth: int = 0) -> st.SearchStrategy[Any]:
    """Values that mostly match the schema, mixed with arbitrary JSON so validation paths run too."""
    if not schema or depth > 4:
        return JSON_VALUES
    schema = _resolve(schema, doc)
    if "enum" in schema:
        return st.sampled_from(schema["enum"]) | JSON_VALUES
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            return st.one_of([from_schema(s, doc, depth + 1) for s in schema[key]])
    kind = schema.get("type")
    if kind == "string":
        base: st.SearchStrategy[Any] = st.text(max_size=schema.get("maxLength", 200) + 5) | HOSTILE_TEXT
    elif kind == "integer":
        base = st.integers(-(2**63), 2**63)
    elif kind == "number":
        base = st.floats(allow_nan=False, allow_infinity=False)
    elif kind == "boolean":
        base = st.booleans()
    elif kind == "array":
        base = st.lists(from_schema(schema.get("items"), doc, depth + 1), max_size=5)
    elif kind == "object" or "properties" in schema:
        props = schema.get("properties", {})
        base = st.fixed_dictionaries(
            {}, optional={name: from_schema(sub, doc, depth + 1) for name, sub in props.items()}
        ) | st.dictionaries(st.text(max_size=10), JSON_VALUES, max_size=5)
    else:
        base = JSON_VALUES
    return base | JSON_VALUES


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def operations(doc: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (method.upper(), path, op)
        for path, item in sorted(doc.get("paths", {}).items())
        for method, op in sorted(item.items())
        if method.upper() in METHODS + ("HEAD", "OPTIONS")
    ]


@st.composite
def requests(
    draw: st.DrawFn,
    doc: dict[str, Any],
    known_header_values: dict[str, list[str]],
    operation: tuple[str, str, dict[str, Any]] | None = None,
) -> GeneratedRequest:
    """One request against one operation of the schema (a given one, or any)."""
    method, template, op = operation if operation is not None else draw(st.sampled_from(operations(doc)))
    if draw(st.integers(0, 9)) == 0:
        method = draw(st.sampled_from(METHODS))
    path = template
    query: dict[str, str] = {}
    headers: dict[str, str] = {}
    for param in op.get("parameters", []):
        param = _resolve(param, doc)
        name, where = param["name"], param["in"]
        if where == "path":
            value = draw(from_schema(param.get("schema"), doc))
            path = path.replace("{" + name + "}", quote(_as_text(value), safe="") or "x")
        elif where == "query" and (param.get("required") or draw(st.booleans())):
            query[name] = _as_text(draw(from_schema(param.get("schema"), doc)))
        elif where == "header" and (param.get("required") or draw(st.booleans())):
            known = known_header_values.get(name.lower(), [])
            headers[name] = draw(st.sampled_from(known) | HEADER_TEXT if known else HEADER_TEXT)
    query.update(draw(st.dictionaries(st.text(min_size=1, max_size=10), st.text(max_size=20), max_size=2)))
    content: bytes | None = None
    body = op.get("requestBody")
    if body or draw(st.integers(0, 4)) == 0:
        schema = (body or {}).get("content", {}).get("application/json", {}).get("schema")
        if draw(st.integers(0, 3)) == 0:
            content = draw(st.binary(max_size=500))
            headers["content-type"] = draw(st.sampled_from(["application/json", "text/plain", "multipart/form-data"]))
        else:
            content = json.dumps(draw(from_schema(schema, doc))).encode()
            headers["content-type"] = "application/json"
    return GeneratedRequest(method=method, path=path, template=template, query=query, headers=headers, content=content)
