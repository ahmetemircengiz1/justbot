#!/usr/bin/env python3
"""justbot rule gate.

Enforces the mechanically checkable rules from `.claude/rules/*.md` and
`docs/specs/00-anayasa-ve-kapsam.md` section 7. Runs in three layers:
Claude Code hook, pre-commit and CI. Any violation exits non-zero.

Usage:
    python scripts/check_rules.py [files...]   # scan the given files
    python scripts/check_rules.py --all        # scan the whole repo (CI, session start)
    python scripts/check_rules.py --branch     # branch name only
    (no arguments: scan git-staged files)

Repo-wide checks (migration chain, released changelog lock) run on every
invocation because they compare files against each other, not one file.
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str
    message: str

    def __str__(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"{loc}: [{self.rule}] {self.message}"


def rel_path(p: Path | str) -> str:
    """POSIX-style repo-relative path so filters also work on Windows."""
    p = Path(p)
    try:
        rp = p.resolve().relative_to(ROOT) if p.is_absolute() else p
    except ValueError:
        rp = p
    return str(rp).replace("\\", "/")


# ---------------------------------------------------------------------------
# Path classification
# ---------------------------------------------------------------------------

SECRET_NAMES = re.compile(
    r"(^|/)(\.env(\.[a-z0-9_-]+)?|.*\.pem|.*\.key|.*\.p12|.*\.pfx|id_rsa.*|id_ed25519.*"
    r"|service_account.*\.json|client_secret.*\.json|secrets\..*|credentials\..*)$"
)
SECRET_ALLOW = re.compile(r"(^|/)\.env\.example$")

PY_APP_ROOTS = ("backend/app/", "parser/app/", "reranker/app/")
CODE_ROOTS = (
    "backend/", "parser/", "reranker/", "scripts/", "eval/", "loadtest/",
    "panel/src/", "widget/src/", ".github/", "deploy/",
)
CLIENT_ROOTS = ("panel/src/", "widget/src/")
TURKISH_EXEMPT = (
    "/i18n/", "/locales/", "/fixtures/", "eval/golden/", "eval/security/",
    "scripts/check_rules.py", "scripts/tests/test_check_rules.py",
)
SAFE_HTML_MODULES = ("panel/src/lib/safeHtml.ts", "widget/src/lib/safeHtml.ts")
HTTP_CLIENT_MODULE = "backend/app/services/http.py"
LOGGING_SETUP_MODULES = ("backend/app/logging_setup.py",)
MIGRATION_DIR = "backend/alembic/versions"
PROMPT_DIR = "backend/app/prompts/"
DECISION_DIR = "docs/kararlar/"

SCAN_SUFFIXES = {
    ".py", ".ts", ".tsx", ".js", ".mjs", ".sh", ".yml", ".yaml", ".txt", ".json", ".md",
}
SCAN_EXCLUDE_PARTS = {"node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".git"}


def is_py_app(rel: str) -> bool:
    return rel.endswith(".py") and rel.startswith(PY_APP_ROOTS)


def is_code(rel: str) -> bool:
    return rel.startswith(CODE_ROOTS) or (rel.startswith("docker-compose") and rel.endswith((".yml", ".yaml")))


def is_client_source(rel: str) -> bool:
    return rel.startswith(CLIENT_ROOTS) and rel.endswith((".ts", ".tsx", ".js", ".mjs"))


# ---------------------------------------------------------------------------
# Generic text checks
# ---------------------------------------------------------------------------

CONFLICT_MARKER = re.compile(r"^(<{7} |={7}$|>{7} )")
TURKISH_LETTER = re.compile("[ğüşıöçĞÜŞİÖÇ]")


def conflict_marker_violations(rel: str, lines: list[str]) -> list[Violation]:
    return [
        Violation(rel, i, "R-CONFLICT", "merge conflict marker left in file")
        for i, line in enumerate(lines, 1)
        if CONFLICT_MARKER.match(line)
    ]


def python_comments(text: str) -> list[tuple[int, str]]:
    """Comments and docstrings of a Python file as (line, text)."""
    out: list[tuple[int, str]] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                out.append((tok.start[0], tok.string))
    except (tokenize.TokenError, SyntaxError, ValueError):
        pass
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return out
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                value = body[0].value.value
                if isinstance(value, str):
                    out.append((body[0].lineno, value))
    return out


_JS_STRING = re.compile(r"""("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)""", re.S)


def script_comments(text: str) -> list[tuple[int, str]]:
    """Line and block comments of a TS/JS file. String literals are blanked first."""
    blanked = _JS_STRING.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    out: list[tuple[int, str]] = []
    for m in re.finditer(r"//[^\n]*|/\*.*?\*/", blanked, re.S):
        line = blanked.count("\n", 0, m.start()) + 1
        out.append((line, text[m.start():m.end()]))
    return out


def hash_comments(text: str) -> list[tuple[int, str]]:
    """`#` comments of shell/YAML files (naive: a `#` preceded by start or whitespace)."""
    out: list[tuple[int, str]] = []
    for i, line in enumerate(text.splitlines(), 1):
        m = re.search(r"(^|\s)#(.*)$", line)
        if m:
            out.append((i, m.group(2)))
    return out


def comments_for(rel: str, text: str) -> list[tuple[int, str]]:
    if rel.endswith(".py"):
        return python_comments(text)
    if rel.endswith((".ts", ".tsx", ".js", ".mjs")):
        return script_comments(text)
    if rel.endswith((".sh", ".yml", ".yaml")):
        return hash_comments(text)
    return []


def turkish_comment_violations(rel: str, text: str) -> list[Violation]:
    if not is_code(rel) or any(x in rel for x in TURKISH_EXEMPT):
        return []
    return [
        Violation(rel, line, "R-LANG", "code comments/docstrings must be English (CON-020)")
        for line, comment in comments_for(rel, text)
        if TURKISH_LETTER.search(comment)
    ]


# ---------------------------------------------------------------------------
# Python application code
# ---------------------------------------------------------------------------

PY_LINE_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("R-ASYNC", re.compile(r"^\s*(import requests\b|from requests\b)"), "`requests` is sync; use the shared httpx client"),
    ("R-ASYNC", re.compile(r"\bhttpx\.Client\("), "sync httpx client is forbidden; use services/http.py"),
    ("R-ASYNC", re.compile(r"\basyncio\.(run|new_event_loop|get_event_loop)\(|\basyncio\.Runner\b"), "app code must not create or run its own event loop"),
    ("R-ASYNC", re.compile(r"(?<![\w.])create_engine\("), "sync SQLAlchemy engine is forbidden; use create_async_engine"),
    ("R-ASYNC", re.compile(r"(?<!async_)sessionmaker\("), "sync sessionmaker is forbidden; use async_sessionmaker"),
    ("R-ASYNC", re.compile(r"from sqlalchemy\.orm import [^#\n]*\bSession\b|\borm\.Session\b"), "sync ORM Session is forbidden; the type is AsyncSession"),
    ("R-ASYNC", re.compile(r"\b(db|session)\.query\("), "legacy Query API does not work on AsyncSession; use select()"),
    ("R-SCHEMA", re.compile(r"\.create_all\("), "schema comes from alembic only (CON-023)"),
    ("R-SQL", re.compile(r"\btext\(\s*[fF][\"']|\btext\([^)]*\.format\(|\btext\([^)]*%\s*\("), "raw SQL must use bound parameters, never string formatting"),
    ("R-MODEL", re.compile(r"[\"'][A-Za-z0-9._/-]*-latest[\"']"), "model ids must be pinned to a full version, no `-latest` alias (CON-028)"),
]


def python_app_violations(rel: str, text: str, lines: list[str]) -> list[Violation]:
    out: list[Violation] = []
    has_async = "async def" in text
    code_lines = _code_only_lines(text, lines)
    for i, line in enumerate(code_lines, 1):
        for rule, pattern, msg in PY_LINE_RULES:
            if pattern.search(line):
                out.append(Violation(rel, i, rule, msg))
        if has_async and re.search(r"\btime\.sleep\(", line):
            out.append(Violation(rel, i, "R-ASYNC", "time.sleep blocks the event loop; use await asyncio.sleep"))
        if rel != HTTP_CLIENT_MODULE and re.search(r"\bhttpx\.AsyncClient\(", line):
            out.append(Violation(rel, i, "R-HTTP", "build HTTP clients only in services/http.py (SEC-080)"))
        if rel not in LOGGING_SETUP_MODULES and re.search(r"\blogging\.basicConfig\(", line):
            out.append(Violation(rel, i, "R-LOG", "configure logging only in logging_setup.py"))
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        out.append(Violation(rel, exc.lineno or 0, "R-SYNTAX", "file does not parse"))
        return out
    except ValueError:
        out.append(Violation(rel, 0, "R-SYNTAX", "file does not parse"))
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == "print":
                out.append(Violation(rel, node.lineno, "R-LOG", "no print() in app code; use logging (CON-021)"))
            if isinstance(fn, ast.Name) and fn.id in {"eval", "exec"}:
                out.append(Violation(rel, node.lineno, "R-INJECT", f"{fn.id}() is forbidden in app code"))
            if isinstance(fn, ast.Attribute) and fn.attr in {"loads", "load"} and isinstance(fn.value, ast.Name) and fn.value.id in {"pickle", "marshal"}:
                out.append(Violation(rel, node.lineno, "R-INJECT", "pickle/marshal deserialisation is forbidden in app code"))
            if _is_logger_call(fn) and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) and TURKISH_LETTER.search(first.value):
                    out.append(Violation(rel, node.lineno, "R-LANG", "log messages must be English `event_name key=value`"))
    return out


def _is_logger_call(fn: ast.expr) -> bool:
    return (
        isinstance(fn, ast.Attribute)
        and fn.attr in {"debug", "info", "warning", "error", "exception", "critical"}
        and isinstance(fn.value, (ast.Name, ast.Attribute))
        and ("log" in ast.unparse(fn.value).lower())
    )


def _code_only_lines(text: str, lines: list[str]) -> list[str]:
    """Lines with comments and string contents blanked, so patterns match code only."""
    out = list(lines)
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError, ValueError):
        return out
    for tok in tokens:
        if tok.type not in (tokenize.COMMENT, tokenize.STRING):
            continue
        (srow, scol), (erow, ecol) = tok.start, tok.end
        keep_quotes = tok.type == tokenize.STRING
        for row in range(srow, erow + 1):
            if row - 1 >= len(out):
                break
            line = out[row - 1]
            start = scol if row == srow else 0
            end = ecol if row == erow else len(line)
            if keep_quotes and row == srow and row == erow:
                # keep the literal for rules that inspect it (model ids, text(f"..."))
                continue
            out[row - 1] = line[:start] + " " * (end - start) + line[end:]
    return out


# ---------------------------------------------------------------------------
# Client code (panel, widget)
# ---------------------------------------------------------------------------

CLIENT_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("R-XSS", re.compile(r"dangerouslySetInnerHTML"), "dangerouslySetInnerHTML is forbidden (SEC-026)"),
    ("R-XSS", re.compile(r"\.(innerHTML|outerHTML)\s*\+?=(?!=)|\binsertAdjacentHTML\(|\bdocument\.write\("), "raw HTML sinks only in lib/safeHtml.ts (SEC-026)"),
    ("R-INJECT", re.compile(r"(?<![\w.])eval\(|\bnew Function\("), "eval/new Function are forbidden"),
    ("R-UX", re.compile(r"\bwindow\.(alert|confirm|prompt)\(|^\s*(alert|confirm)\("), "browser dialogs are forbidden (API-061)"),
]


def client_violations(rel: str, text: str) -> list[Violation]:
    if rel in SAFE_HTML_MODULES:
        return []
    blanked = _JS_STRING.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    blanked = re.sub(r"//[^\n]*|/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)), blanked, flags=re.S)
    out: list[Violation] = []
    for i, line in enumerate(blanked.splitlines(), 1):
        for rule, pattern, msg in CLIENT_RULES:
            if pattern.search(line):
                out.append(Violation(rel, i, rule, msg))
    return out


# ---------------------------------------------------------------------------
# Dependencies, compose, workflows
# ---------------------------------------------------------------------------

def requirements_violations(rel: str, lines: list[str]) -> list[Violation]:
    out: list[Violation] = []
    for i, raw in enumerate(lines, 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-r ", "-c ", "--")):
            continue
        if line.startswith("\\") or line.startswith("--hash"):
            continue
        if "==" not in line:
            out.append(Violation(rel, i, "R-DEPS", "dependencies must be pinned with == (CON-025)"))
    return out


def package_json_violations(rel: str, text: str) -> list[Violation]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return [Violation(rel, 0, "R-DEPS", "package.json does not parse")]
    if not isinstance(data, dict):
        return [Violation(rel, 0, "R-DEPS", "package.json must be a JSON object")]
    out: list[Violation] = []
    for section in ("dependencies", "devDependencies", "optionalDependencies"):
        deps = data.get(section) or {}
        if not isinstance(deps, dict):
            out.append(Violation(rel, 0, "R-DEPS", f"{section} must be an object"))
            continue
        for name, spec in deps.items():
            if not isinstance(spec, str) or not re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?", spec):
                out.append(Violation(rel, 0, "R-DEPS", f"{section}.{name} must be an exact version, got {spec!r}"))
    return out


COMPOSE_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"privileged:\s*true"), "privileged containers are forbidden (SEC-110)"),
    (re.compile(r"/var/run/docker\.sock"), "never mount the Docker socket (SEC-110)"),
    (re.compile(r"network_mode:\s*[\"']?host"), "host networking is forbidden"),
    (re.compile(r"down\s+-v\b|volume\s+prune|system\s+prune"), "destructive Docker cleanup is forbidden (OPS-002)"),
]
PORT_ENTRY = re.compile(r"^\s*-\s*[\"']?([^\"'#\s]+)[\"']?\s*(#.*)?$")


def compose_violations(rel: str, lines: list[str]) -> list[Violation]:
    out: list[Violation] = []
    in_ports = False
    ports_indent = 0
    for i, line in enumerate(lines, 1):
        for pattern, msg in COMPOSE_RULES:
            if pattern.search(line.split("#", 1)[0]):
                out.append(Violation(rel, i, "R-INFRA", msg))
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if stripped.startswith("ports:"):
            in_ports, ports_indent = True, indent
            continue
        if in_ports:
            if stripped and indent <= ports_indent and not stripped.startswith("-"):
                in_ports = False
            else:
                m = PORT_ENTRY.match(line)
                if m and not m.group(1).startswith("127.0.0.1:") and "public: caddy" not in (m.group(2) or ""):
                    out.append(Violation(rel, i, "R-INFRA", "published ports bind 127.0.0.1 only (except caddy, marked `# public: caddy`)"))
    return out


SHA_PIN = re.compile(r"uses:\s*[\w.-]+/[\w./-]+@[0-9a-f]{40}\b")


def workflow_violations(rel: str, lines: list[str]) -> list[Violation]:
    out: list[Violation] = []
    text = "\n".join(lines)
    if not re.search(r"^permissions:", text, re.M):
        out.append(Violation(rel, 1, "R-CI", "workflow needs a top-level `permissions:` block (SEC-112)"))
    run_indent: int | None = None
    for i, line in enumerate(lines, 1):
        code = line.split(" #", 1)[0]
        if re.search(r"\bpull_request_target\b", code):
            out.append(Violation(rel, i, "R-CI", "pull_request_target is forbidden (SEC-112)"))
        m = re.search(r"\buses:\s*(\S+)", code)
        if m and not m.group(1).startswith("./") and not SHA_PIN.search(code):
            out.append(Violation(rel, i, "R-CI", "third-party actions must be pinned to a commit SHA"))
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if run_indent is not None and stripped and indent <= run_indent:
            run_indent = None
        rm = re.match(r"(-\s*)?run:\s*(.*)$", stripped)
        in_run = run_indent is not None
        if rm:
            in_run = True
            if rm.group(2).strip() in {"|", ">", "|-", ">-"}:
                run_indent = indent
        if in_run and re.search(r"\$\{\{\s*github\.(event|head_ref)", code):
            out.append(Violation(rel, i, "R-CI", "no untrusted `${{ github.event.* }}` inside run:; pass it via env"))
    return out


# ---------------------------------------------------------------------------
# Repo conventions: migrations, prompts, decision records
# ---------------------------------------------------------------------------

MIGRATION_NAME = re.compile(r"^(\d{3,4})_[a-z0-9_]+\.py$")


def migration_identity(text: str) -> tuple[str | None, tuple[str, ...] | None]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None, None
    revision: str | None = None
    down: tuple[str, ...] | None = None
    for node in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if "revision" in names and isinstance(value, ast.Constant) and isinstance(value.value, str):
            revision = value.value
        if "down_revision" in names:
            if isinstance(value, ast.Constant):
                down = () if value.value is None else (str(value.value),)
            elif isinstance(value, (ast.Tuple, ast.List)):
                down = tuple(str(e.value) for e in value.elts if isinstance(e, ast.Constant))
    return revision, down


def migration_file_violations(rel: str, text: str) -> list[Violation]:
    name = rel.rsplit("/", 1)[-1]
    if name == "__init__.py":
        return []
    out: list[Violation] = []
    m = MIGRATION_NAME.match(name)
    if not m:
        out.append(Violation(rel, 0, "R-MIGRATION", "migration file name must be NNN_snake_name.py"))
    if not re.search(r"^def downgrade\(", text, re.M):
        out.append(Violation(rel, 0, "R-MIGRATION", "every migration needs downgrade() (CON-023)"))
    revision, _ = migration_identity(text)
    if m and revision is not None and revision != m.group(1):
        out.append(Violation(rel, 0, "R-MIGRATION", f"revision {revision!r} must match the file number {m.group(1)!r}"))
    return out


def migration_chain_violations(directory: Path | None = None) -> list[Violation]:
    """The alembic revisions must form one chain: one root, one head, no forks."""
    directory = directory or ROOT / MIGRATION_DIR
    if not directory.is_dir():
        return []
    nodes: dict[str, tuple[str, ...]] = {}
    files: dict[str, str] = {}
    out: list[Violation] = []
    for path in sorted(directory.glob("*.py")):
        if path.name == "__init__.py":
            continue
        rel = rel_path(path)
        revision, down = migration_identity(path.read_text(encoding="utf-8"))
        if revision is None or down is None:
            out.append(Violation(rel, 0, "R-MIGRATION", "migration must define both revision and down_revision"))
            continue
        if revision in nodes:
            out.append(Violation(rel, 0, "R-MIGRATION", f"duplicate revision {revision!r} (also {files[revision]})"))
            continue
        nodes[revision], files[revision] = down, rel
    if not nodes:
        return out
    children: dict[str, list[str]] = {r: [] for r in nodes}
    roots = []
    for rev, parents in nodes.items():
        if not parents:
            roots.append(rev)
        for parent in parents:
            if parent not in nodes:
                out.append(Violation(files[rev], 0, "R-MIGRATION", f"parent revision {parent!r} does not exist"))
            else:
                children[parent].append(rev)
    for parent, kids in children.items():
        if len(kids) > 1:
            out.append(Violation(files[parent], 0, "R-MIGRATION", f"fork: {sorted(kids)} share parent {parent!r}; renumber, do not merge"))
    heads = [r for r, kids in children.items() if not kids]
    if len(roots) != 1:
        out.append(Violation(MIGRATION_DIR, 0, "R-MIGRATION", f"expected exactly one root, found {sorted(roots)}"))
    if len(heads) != 1:
        out.append(Violation(MIGRATION_DIR, 0, "R-MIGRATION", f"expected exactly one head, found {sorted(heads)}"))
    return out


PROMPT_NAME = re.compile(r"^[a-z0-9_]+\.v\d+\.(md|txt|yaml)$")


def prompt_violations(rel: str) -> list[Violation]:
    name = rel.rsplit("/", 1)[-1]
    if name in {"__init__.py", "README.md"} or name.endswith(".py"):
        return []
    if not PROMPT_NAME.match(name):
        return [Violation(rel, 0, "R-PROMPT", "prompt files are versioned: <name>.v<N>.md (CON-028)")]
    return []


DECISION_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9-]+\.md$")
DECISION_HEADINGS = ("## Bağlam", "## Karar", "## Alternatifler", "## Sonuçlar")


def decision_violations(rel: str, text: str) -> list[Violation]:
    name = rel.rsplit("/", 1)[-1]
    if name.startswith("_") or name == "README.md":
        return []
    out: list[Violation] = []
    if not DECISION_NAME.match(name):
        out.append(Violation(rel, 0, "R-DECISION", "decision file name must be YYYY-MM-DD-slug.md"))
    for heading in DECISION_HEADINGS:
        if not re.search(rf"^{re.escape(heading)}\s*$", text, re.M):
            out.append(Violation(rel, 0, "R-DECISION", f"missing heading `{heading}` (CON-051)"))
    return out


# ---------------------------------------------------------------------------
# Changelog: released sections are locked
# ---------------------------------------------------------------------------

RELEASED_HEADING = re.compile(r"^## (\d+\.\d+\.\d+)\b")


def changelog_sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        m = RELEASED_HEADING.match(line)
        if m:
            current = m.group(1)
            sections[current] = []
        elif line.startswith("## "):
            current = None
        elif current is not None and line.strip():
            sections[current].append(line.rstrip())
    return sections


def released_section_violations(base_text: str, head_text: str) -> list[Violation]:
    base, head = changelog_sections(base_text), changelog_sections(head_text)
    out: list[Violation] = []
    for version, lines in head.items():
        if version not in base:
            continue
        added = [line for line in lines if line not in base[version]]
        for line in added:
            out.append(Violation("CHANGES.md", 0, "R-CHANGELOG", f"released section {version} is locked; add `{line[:60]}` under `## Yayımlanmamış`"))
    return out


def changelog_violations() -> list[Violation]:
    base_ref = os.environ.get("JUSTBOT_BASE_REF", "origin/main")
    try:
        base_text = subprocess.run(
            ["git", "show", f"{base_ref}:CHANGES.md"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []
    head = ROOT / "CHANGES.md"
    if not head.exists():
        return []
    return released_section_violations(base_text, head.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Branch name
# ---------------------------------------------------------------------------

BRANCH_TYPES = ("feat", "fix", "chore", "refactor", "docs", "test", "spec")
BRANCH_PATTERN = re.compile(rf"^({'|'.join(BRANCH_TYPES)})/[a-z0-9]+(-[a-z0-9]+){{1,4}}$")
PROTECTED_BRANCHES = frozenset({"main", "master"})


def branch_name_error(name: str | None) -> str | None:
    """None when the branch name is acceptable for committing."""
    if not name or name == "HEAD":
        return None  # detached HEAD (CI checkout) or unknown
    if name in PROTECTED_BRANCHES:
        return f"no direct commits to {name}; create a branch <type>/<slug> (CON-010)"
    if not BRANCH_PATTERN.match(name):
        return f"branch {name!r} must match <{'|'.join(BRANCH_TYPES)}>/<2-5 lowercase words with hyphens> (CON-010)"
    return None


def current_branch() -> str | None:
    try:
        res = subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return res.stdout.strip() or None


def repo_has_commits() -> bool:
    res = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    return res.returncode == 0


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def check_file(path: Path) -> list[Violation]:
    rel = rel_path(path)
    if any(part in SCAN_EXCLUDE_PARTS for part in rel.split("/")):
        return []
    out: list[Violation] = []
    if SECRET_NAMES.search(rel) and not SECRET_ALLOW.search(rel):
        out.append(Violation(rel, 0, "R-SECRET", "secret-looking file must never be committed (CON-026)"))
        return out
    if path.suffix not in SCAN_SUFFIXES or not path.is_file():
        return out
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [Violation(rel, 0, "R-ENCODING", "text files must be UTF-8")]
    return check_text(rel, text)


def check_text(rel: str, text: str) -> list[Violation]:
    """All per-file rules for a repo-relative path and its content."""
    out: list[Violation] = []
    lines = text.splitlines()
    out += conflict_marker_violations(rel, lines)
    out += turkish_comment_violations(rel, text)
    if is_py_app(rel):
        out += python_app_violations(rel, text, lines)
    if is_client_source(rel):
        out += client_violations(rel, text)
    name = rel.rsplit("/", 1)[-1]
    if re.match(r"requirements.*\.txt$", name):
        out += requirements_violations(rel, lines)
    if name == "package.json":
        out += package_json_violations(rel, text)
    if (name.startswith("docker-compose") or rel.startswith("deploy/")) and name.endswith((".yml", ".yaml")):
        out += compose_violations(rel, lines)
    if rel.startswith(".github/workflows/") and name.endswith((".yml", ".yaml")):
        out += workflow_violations(rel, lines)
    if rel.startswith(MIGRATION_DIR + "/") and name.endswith(".py"):
        out += migration_file_violations(rel, text)
    if rel.startswith(PROMPT_DIR):
        out += prompt_violations(rel)
    if rel.startswith(DECISION_DIR) and name.endswith(".md"):
        out += decision_violations(rel, text)
    return out


def iter_repo_files() -> list[Path]:
    res = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    return [ROOT / p for p in res.stdout.split("\0") if p and (ROOT / p).exists()]


def staged_files() -> list[Path]:
    res = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    return [ROOT / p for p in res.stdout.split("\0") if p]


def run(files: list[Path], *, check_branch: bool) -> list[Violation]:
    out: list[Violation] = []
    for path in files:
        out += check_file(path)
    out += migration_chain_violations()
    out += changelog_violations()
    if check_branch and repo_has_commits():
        err = branch_name_error(current_branch())
        if err:
            out.append(Violation("<branch>", 0, "R-BRANCH", err))
    return out


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if argv == ["--branch"]:
        err = branch_name_error(current_branch()) if repo_has_commits() else None
        if err:
            print(f"<branch>: [R-BRANCH] {err}", file=sys.stderr)
            return 1
        return 0
    if argv == ["--all"]:
        files, check_branch = iter_repo_files(), False
    elif argv:
        files, check_branch = [Path(a) if Path(a).is_absolute() else ROOT / a for a in argv], False
    else:
        files, check_branch = staged_files(), True
    violations = run(files, check_branch=check_branch)
    for v in violations:
        print(v, file=sys.stderr)
    if violations:
        print(f"\nrule gate: {len(violations)} violation(s). Fix them; do not bypass the gate (CON-002).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
