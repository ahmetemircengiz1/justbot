"""The public documentation of the institution API (Spec 05 API-007).

Only the `/v1` institution API (routes tagged `institution-api`) and the widget embedding guide
are published; the panel's `/admin/api`, the widget's own `/v1/chat` and `/v1/widget` routes and
every internal endpoint stay out.

    python scripts/public_api_docs.py export          # app schema -> docs/api/openapi-v1.json
    python scripts/public_api_docs.py build --out DIR # static site from the committed files

`export` needs the backend's environment (it builds the app); `build` is standard library only
and writes plain HTML with a CSP that allows no script at all. Every text from the schema and the
guide is escaped: nothing is copied into the page as markup. Where the site is hosted is left to
the hosting decision (OPEN-1); the build output is the artefact.
"""

from __future__ import annotations

import argparse
import copy
import html
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "docs" / "api" / "openapi-v1.json"
GUIDE = ROOT / "docs" / "runbooks" / "widget-gomme.md"
PUBLIC_TAG = "institution-api"
METHODS = ("get", "post", "put", "patch", "delete")
INTERNAL = re.compile(r"<!-- internal -->.*?<!-- /internal -->\n?", re.S)
COMMENT = re.compile(r"<!--.*?-->\n?", re.S)  # notes for the repository's readers
MARKER = re.compile(r"<!--\s*/?\s*internal", re.I)  # a marker the exact pair did not take
FENCE = re.compile(r"^[ \t]*```.*?^[ \t]*```[^\n]*\n?", re.S | re.M)
BUILD_MARK = ".public-docs"  # written into every build: only such a directory is emptied
PRIVATE_WORDS = ("backend/", "docs/kararlar", "loader-release", "/admin/api", "x-internal-token")
CSP = "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'"
TITLE = "justbot kurum API'si"
DESCRIPTION = (
    "Kurumun kendi sistemlerinden botlarına soru sorması ve kaynak eklemesi için API. "
    "Her istek panelden alınan kurum API anahtarıyla (`Authorization: Bearer sk_...`) yapılır; "
    "anahtarın kapsamı (`chat`, `sources:write`) hangi uçların kullanılabileceğini belirler. "
    "Başka bir kurumun kaynağı her zaman 404 döner. Hatalar `application/problem+json`."
)


class LeakError(ValueError):
    """The public schema would hold something that is not the institution API."""


# --- the schema ----------------------------------------------------------------------------------


def _refs(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            found.add(ref.rsplit("/", 1)[1])
        for value in node.values():
            found |= _refs(value)
    elif isinstance(node, list):
        for value in node:
            found |= _refs(value)
    return found


def _public_names(names: set[str]) -> dict[str, str]:
    """FastAPI names a model defined twice after its module (`app__routers__x__Out`): the public
    name drops the module path, which says how the code is laid out. Two models left with one
    name would overwrite each other: refused, the code renames one."""
    short = {name: name.rsplit("__", 1)[-1] for name in names}
    if len(set(short.values())) != len(short):
        clash = sorted(v for v in set(short.values()) if list(short.values()).count(v) > 1)
        raise LeakError(f"two public models would share a name: {', '.join(clash)}")
    return short


def _renamed(node: Any, names: dict[str, str]) -> Any:
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str) and value.startswith("#/components/schemas/"):
                value = "#/components/schemas/" + names[value.rsplit("/", 1)[1]]
            elif key == "title" and isinstance(value, str) and value in names:
                value = names[value]
            out[key] = _renamed(value, names)
        return out
    if isinstance(node, list):
        return [_renamed(value, names) for value in node]
    return node


def public_schema(doc: dict[str, Any], version: str) -> dict[str, Any]:
    """The application's OpenAPI document cut down to the institution API: its operations, and
    only the component schemas they reach."""
    paths: dict[str, Any] = {}
    for path, item in doc.get("paths", {}).items():
        for method, op in item.items():
            if method not in METHODS or PUBLIC_TAG not in op.get("tags", []):
                continue
            if not path.startswith("/v1/"):
                raise LeakError(f"an institution-api route outside /v1: {path}")
            kept = copy.deepcopy(op)
            # The key is the security scheme below; FastAPI also lists the header it reads.
            kept["parameters"] = [p for p in kept.get("parameters", []) if p.get("name", "").lower() != "authorization"]
            if not kept["parameters"]:
                del kept["parameters"]
            kept["tags"] = [PUBLIC_TAG]
            kept["security"] = [{"institutionKey": []}]
            paths.setdefault(path, {})[method] = kept
    schemas = doc.get("components", {}).get("schemas", {})
    needed: set[str] = set()
    todo = _refs(paths)
    while todo:
        name = todo.pop()
        if name in needed:
            continue
        if name not in schemas:
            raise LeakError(f"a schema the API names is missing: {name}")
        needed.add(name)
        todo |= _refs(schemas[name]) - needed
    names = _public_names(needed)
    paths = _renamed(paths, names)
    out = {
        "openapi": doc.get("openapi", "3.1.0"),
        "info": {"title": TITLE, "version": version, "description": DESCRIPTION},
        "paths": dict(sorted(paths.items())),
        "components": {
            "schemas": {names[name]: _renamed(schemas[name], names) for name in sorted(needed, key=names.get)},
            "securitySchemes": {
                "institutionKey": {"type": "http", "scheme": "bearer", "description": "Kurum API anahtarı (sk_...)"}
            },
        },
    }
    check(out)
    return out


def check(schema: dict[str, Any]) -> None:
    """The public schema holds the institution API alone."""
    for path, item in schema.get("paths", {}).items():
        if not path.startswith("/v1/") or path.startswith(("/v1/chat", "/v1/widget")):
            raise LeakError(f"not an institution API path: {path}")
        for method, op in item.items():
            if method not in METHODS or op.get("tags") != [PUBLIC_TAG]:
                raise LeakError(f"not an institution API operation: {method} {path}")
    text = json.dumps(schema).lower()
    for word in ("/admin", "x-internal-token", "/metrics", "/health", "app__", "backend/"):
        if word in text:
            raise LeakError(f"the public schema names {word}")


def export(target: Path = SCHEMA) -> None:
    """Writes the public schema from the app (run in the backend's environment)."""
    import secrets

    sys.path.insert(0, str(ROOT / "backend"))
    from app.config import SECRET_FIELDS, Environment, Settings
    from app.main import create_app

    # Throwaway secrets: the schema does not depend on them, and none is written anywhere.
    settings = Settings(justbot_env=Environment.TEST, **{name: secrets.token_hex(32) for name in SECRET_FIELDS})
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    schema = public_schema(create_app(settings).openapi(), version)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


# --- the site ------------------------------------------------------------------------------------


def _inline(text: str) -> str:
    """Escaped text with `code` and **bold** (bold may hold code); nothing else becomes markup."""
    codes: list[str] = []

    def keep(match: re.Match[str]) -> str:
        codes.append(f"<code>{html.escape(match.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"

    held = re.sub(r"`([^`]*)`", keep, text.replace("\x00", ""))
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html.escape(held))
    return re.sub("\x00(\\d+)\x00", lambda m: codes[int(m.group(1))], out)


def _without_notes(text: str) -> str:
    """Internal blocks and repository notes removed, outside code fences only. A marker left
    over (a typo, an unclosed block) stops the build rather than publish what it guards."""
    out, last = [], 0
    for fence in FENCE.finditer(text):
        out.append(text[last : fence.start()])
        out.append(fence.group(0))
        last = fence.end()
    out.append(text[last:])
    for n in range(0, len(out), 2):  # the even pieces are outside fences
        part = INTERNAL.sub("", out[n])
        if MARKER.search(part):
            raise LeakError("an internal marker is not closed or is misspelt")
        out[n] = COMMENT.sub("", part)
    return "".join(out)


def markdown(text: str) -> str:
    """The small Markdown the guide uses: headings, paragraphs, lists (nested by indent), fenced
    code. Internal blocks (`<!-- internal -->`) are dropped; raw HTML is shown as text."""
    text = _without_notes(text)
    lines = text.splitlines()
    out: list[str] = []
    depth: list[int] = []  # indents of the open lists
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append(f"<p>{_inline(' '.join(para))}</p>")
            para.clear()

    def close_lists(to: int = -1) -> None:
        while depth and depth[-1] > to:
            depth.pop()
            out.append("</li></ul>")

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if line.lstrip(" \t").startswith("```"):  # the same rule as FENCE
            flush()
            code: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].lstrip(" \t").startswith("```"):
                code.append(lines[i][indent:] if lines[i][:indent].strip() == "" else lines[i])
                i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(code))}</code></pre>")
            i += 1
            continue
        if not stripped:
            flush()
            i += 1
            continue
        heading = re.match(r"(#{1,4}) (.*)", stripped)
        if heading and indent == 0:
            flush()
            close_lists()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif stripped.startswith(("- ", "* ")):
            flush()
            if depth and indent <= depth[-1]:
                close_lists(indent)
            if not depth or indent > depth[-1]:
                depth.append(indent)
                out.append("<ul><li>")
            else:
                out.append("</li><li>")
            out.append(_inline(stripped[2:]))
        elif depth and indent > depth[-1]:
            out.append(" " + _inline(stripped))  # a list item's continued line
        else:
            close_lists()
            para.append(stripped)
        i += 1
    flush()
    close_lists()
    return "\n".join(out)


def _type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[1]
        return f'<a href="#schema-{html.escape(name)}">{html.escape(name)}</a>'
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return " | ".join(_type(s) for s in schema[key])
    kind = schema.get("type", "any")
    if kind == "array":
        return f"{_type(schema.get('items', {}))}[]"
    if "enum" in schema:
        return " | ".join(f"<code>{html.escape(json.dumps(v))}</code>" for v in schema["enum"])
    shown = html.escape(str(kind))
    if "format" in schema:
        shown += f" ({html.escape(str(schema['format']))})"
    return shown


def _limits(schema: dict[str, Any]) -> str:
    keys = ("minLength", "maxLength", "minimum", "maximum", "maxItems", "pattern")
    found = [f"{k}: {html.escape(str(schema[k]))}" for k in keys if k in schema]
    return ", ".join(found)


def api_page(schema: dict[str, Any]) -> str:
    parts = [f"<h1>{html.escape(schema['info']['title'])}</h1>", f"<p>{_inline(schema['info']['description'])}</p>"]
    parts.append(f"<p>Sürüm {html.escape(schema['info']['version'])} · <a href=\"openapi.json\">OpenAPI şeması</a></p>")
    for path, item in schema["paths"].items():
        for method, op in item.items():
            anchor = html.escape(op.get("operationId", f"{method}-{path}"))
            parts.append(f'<section id="{anchor}"><h2><span class="method">{method.upper()}</span> <code>{html.escape(path)}</code></h2>')
            if op.get("summary"):
                parts.append(f"<p><strong>{_inline(op['summary'])}</strong></p>")
            if op.get("description"):
                parts.append(f"<p>{_inline(op['description'])}</p>")
            params = op.get("parameters", [])
            if params:
                rows = "".join(
                    f"<tr><td><code>{html.escape(p['name'])}</code></td><td>{html.escape(p.get('in', ''))}</td>"
                    f"<td>{'evet' if p.get('required') else 'hayır'}</td><td>{_type(p.get('schema', {}))}</td>"
                    f"<td>{_limits(p.get('schema', {}))}</td></tr>"
                    for p in params
                )
                parts.append(f"<table><tr><th>Parametre</th><th>Yer</th><th>Zorunlu</th><th>Tür</th><th>Sınır</th></tr>{rows}</table>")
            body = op.get("requestBody", {}).get("content", {})
            for media, content in body.items():
                parts.append(f"<p>Gövde (<code>{html.escape(media)}</code>): {_type(content.get('schema', {}))}</p>")
            rows = "".join(
                f"<tr><td>{html.escape(code)}</td><td>{_inline(r.get('description', ''))}</td>"
                f"<td>{', '.join(_type(c.get('schema', {})) for c in r.get('content', {}).values())}</td></tr>"
                for code, r in sorted(op.get("responses", {}).items())
            )
            parts.append(f"<table><tr><th>Durum</th><th>Anlam</th><th>Gövde</th></tr>{rows}</table></section>")
    parts.append("<h2>Şemalar</h2>")
    for name, model in schema["components"]["schemas"].items():
        parts.append(f'<section id="schema-{html.escape(name)}"><h3>{html.escape(name)}</h3>')
        if model.get("description"):
            parts.append(f"<p>{_inline(model['description'])}</p>")
        required = set(model.get("required", []))
        rows = "".join(
            f"<tr><td><code>{html.escape(field)}</code></td><td>{_type(spec)}</td>"
            f"<td>{'evet' if field in required else 'hayır'}</td><td>{_limits(spec)}</td>"
            f"<td>{_inline(spec.get('description', ''))}</td></tr>"
            for field, spec in model.get("properties", {}).items()
        )
        if rows:
            parts.append(f"<table><tr><th>Alan</th><th>Tür</th><th>Zorunlu</th><th>Sınır</th><th>Açıklama</th></tr>{rows}</table>")
        parts.append("</section>")
    return "\n".join(parts)


def page(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html>\n<html lang=\"tr\"><head><meta charset=\"utf-8\">"
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta name="referrer" content="no-referrer">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><link rel=\"stylesheet\" href=\"style.css\"></head><body>"
        '<nav><a href="index.html">API</a> · <a href="widget.html">Widget gömme</a></nav>'
        f"<main>{body}</main></body></html>\n"
    )


STYLE = """body{font:16px/1.5 system-ui,sans-serif;margin:0;color:#1f2328;background:#fff}
nav{padding:12px 24px;border-bottom:1px solid #d0d7de}main{max-width:960px;margin:0 auto;padding:24px}
code,pre{font-family:ui-monospace,monospace;font-size:14px}pre{background:#f6f8fa;padding:12px;overflow:auto}
table{border-collapse:collapse;margin:8px 0 24px;width:100%}td,th{border:1px solid #d0d7de;padding:4px 8px;text-align:left;vertical-align:top}
.method{font-family:ui-monospace,monospace;background:#ddf4ff;padding:2px 6px;border-radius:4px}section{margin-bottom:32px}
"""


def safe_target(out: Path) -> Path:
    """The output directory, if it may be emptied: never the repository, one of its parents or
    any folder of it but build/, and never a non-empty folder that no earlier build wrote."""
    target = out.resolve()
    inside = target == ROOT or ROOT in target.parents
    if target in (ROOT, *ROOT.parents) or (inside and ROOT / "build" not in (target, *target.parents)):
        raise SystemExit(f"error: refusing to build into {out}: use a directory under build/ or outside the repository")
    if target == ROOT / "build":
        raise SystemExit("error: build/ itself is shared: use a directory under it")
    if target.exists() and (not target.is_dir() or (any(target.iterdir()) and not (target / BUILD_MARK).is_file())):
        raise SystemExit(f"error: {out} is not empty and holds no earlier build: not emptied")
    return target


def build(out: Path, schema_path: Path = SCHEMA, guide_path: Path = GUIDE) -> list[Path]:
    """Writes the site into `out` (emptied first) and returns the files written."""
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    check(schema)
    target = safe_target(out)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    out = target
    files = {
        "index.html": page(TITLE, api_page(schema)),
        "widget.html": page("Widget gömme", markdown(guide_path.read_text(encoding="utf-8"))),
        "openapi.json": json.dumps(schema, ensure_ascii=False, indent=2) + "\n",
        "style.css": STYLE,
    }
    for name in ("index.html", "widget.html"):
        lowered = files[name].lower()
        if re.search(r"&lt;!--\s*/?\s*internal", lowered):
            raise LeakError(f"{name} shows an internal marker")
        for word in PRIVATE_WORDS:
            if word in lowered:
                raise LeakError(f"{name} names {word}")
    files[BUILD_MARK] = "justbot public docs build\n"
    written = []
    for name, content in files.items():
        (out / name).write_text(content, encoding="utf-8", newline="\n")
        written.append(out / name)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("export", help="write docs/api/openapi-v1.json from the app")
    site = sub.add_parser("build", help="build the static site from the committed files")
    site.add_argument("--out", type=Path, default=ROOT / "build" / "public-docs")
    args = parser.parse_args(argv)
    if args.command == "export":
        export()
        print(f"public_api_schema_written path={SCHEMA.relative_to(ROOT)}")
    else:
        written = build(args.out)
        print(f"public_docs_built files={len(written)} out={args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
