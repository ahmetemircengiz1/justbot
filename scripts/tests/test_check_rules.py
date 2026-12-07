"""Lock tests for scripts/check_rules.py: what must be caught and what must not.

covers: CON-001, CON-010, CON-020..028, SEC-026, SEC-110, SEC-112
"""

from __future__ import annotations

from pathlib import Path

import pytest

import check_rules as cr


def rules(rel: str, text: str) -> list[str]:
    return [v.rule for v in cr.check_text(rel, text)]


# --- Python app code -------------------------------------------------------

@pytest.mark.parametrize(
    "snippet",
    [
        "import requests\n",
        "import httpx\nc = httpx.Client()\n",
        "import asyncio\nasyncio.run(main())\n",
        "from sqlalchemy import create_engine\ne = create_engine('x')\n",
        "from sqlalchemy.orm import sessionmaker\nS = sessionmaker()\n",
        "from sqlalchemy.orm import Session\n",
        "rows = db.query(User).all()\n",
    ],
)
def test_sync_io_is_blocked_in_app_code(snippet: str) -> None:
    assert "R-ASYNC" in rules("backend/app/services/x.py", snippet)


def test_async_equivalents_pass() -> None:
    text = (
        "from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine\n"
        "engine = create_async_engine('postgresql+asyncpg://x')\n"
        "S = async_sessionmaker(engine)\n"
    )
    assert rules("backend/app/db.py", text) == []


def test_time_sleep_only_blocked_in_async_files() -> None:
    assert "R-ASYNC" in rules("backend/app/a.py", "import time\nasync def f():\n    time.sleep(1)\n")
    assert rules("backend/app/a.py", "import time\ndef f():\n    time.sleep(1)\n") == []


def test_http_client_only_in_http_module() -> None:
    text = "import httpx\nc = httpx.AsyncClient()\n"
    assert "R-HTTP" in rules("backend/app/services/crawl/fetch.py", text)
    assert rules("backend/app/services/http.py", text) == []


def test_print_eval_pickle_create_all_blocked() -> None:
    found = rules("backend/app/x.py", "import pickle\nprint(1)\neval('1')\npickle.loads(b'')\nmeta.create_all(e)\n")
    assert found.count("R-LOG") == 1
    assert found.count("R-INJECT") == 2
    assert "R-SCHEMA" in found


def test_print_allowed_outside_app_code() -> None:
    assert rules("scripts/tool.py", "print('ok')\n") == []


def test_formatted_raw_sql_blocked_bound_params_pass() -> None:
    assert "R-SQL" in rules("backend/app/x.py", "q = text(f'select * from t where id = {i}')\n")
    assert rules("backend/app/x.py", "q = text('select * from t where id = :id')\n") == []


def test_latest_model_alias_blocked() -> None:
    assert "R-MODEL" in rules("backend/app/config.py", "MODEL = 'gemini-flash-latest'\n")


def test_patterns_inside_comments_do_not_trigger() -> None:
    assert rules("backend/app/x.py", "# never import requests here\nx = 1\n") == []


# --- language --------------------------------------------------------------

def test_turkish_comment_and_log_blocked() -> None:
    assert "R-LANG" in rules("backend/app/x.py", "x = 1  # kullanıcı sayısı\n")
    assert "R-LANG" in rules("backend/app/x.py", 'def f():\n    """Kullanıcıyı döndür."""\n')
    assert "R-LANG" in rules("backend/app/x.py", "import logging\nlogger = logging.getLogger(__name__)\nlogger.info('giriş başarısız')\n")
    assert "R-LANG" in rules("widget/src/chat.ts", "// mesajı gönder\nconst a = 1;\n")


def test_turkish_strings_and_i18n_allowed() -> None:
    assert rules("backend/app/services/rag/normalize.py", "FOLD = {'ç': 'c', 'ğ': 'g'}\n") == []
    assert rules("widget/src/i18n/tr.ts", "// Türkçe metinler\nexport const t = 'Merhaba';\n") == []
    assert rules("widget/src/chat.ts", "const s = 'öğrenci // değil yorum';\n") == []


# --- client code -----------------------------------------------------------

@pytest.mark.parametrize(
    "snippet",
    [
        "<div dangerouslySetInnerHTML={{__html: x}} />",
        "el.innerHTML = answer;",
        "el.insertAdjacentHTML('beforeend', x);",
        "window.confirm('sure?');",
        "const f = new Function('return 1');",
    ],
)
def test_client_sinks_blocked(snippet: str) -> None:
    assert rules("panel/src/pages/Bots.tsx", snippet + "\n")


def test_safe_html_module_is_the_only_exception() -> None:
    assert rules("widget/src/lib/safeHtml.ts", "el.innerHTML = clean;\n") == []


# --- deps, compose, workflows ---------------------------------------------

def test_requirements_must_be_pinned() -> None:
    assert "R-DEPS" in rules("backend/requirements.txt", "fastapi>=0.1\n")
    assert rules("backend/requirements.txt", "# comment\nfastapi==0.115.0\n-r base.txt\n") == []


def test_package_json_exact_versions() -> None:
    assert "R-DEPS" in rules("panel/package.json", '{"dependencies": {"react": "^19.0.0"}}')
    assert rules("panel/package.json", '{"dependencies": {"react": "19.0.0"}}') == []


def test_compose_hardening() -> None:
    bad = "services:\n  api:\n    privileged: true\n    ports:\n      - \"8000:8000\"\n"
    found = rules("docker-compose.yml", bad)
    assert found.count("R-INFRA") == 2
    good = (
        "services:\n  caddy:\n    ports:\n      - \"443:443\"  # public: caddy\n"
        "  api:\n    ports:\n      - \"127.0.0.1:8000:8000\"\n    image: x\n"
    )
    assert rules("docker-compose.yml", good) == []


def test_workflow_rules() -> None:
    bad = (
        "on: pull_request_target\n"
        "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@v4\n"
        "      - run: |\n          echo \"${{ github.event.pull_request.title }}\"\n"
    )
    found = rules(".github/workflows/ci.yml", bad)
    assert found.count("R-CI") == 4  # no permissions, pull_request_target, unpinned, injection
    good = (
        "on: pull_request\npermissions:\n  contents: read\n"
        "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
        "      - env:\n          TITLE: ${{ github.event.pull_request.title }}\n        run: echo \"$TITLE\"\n"
    )
    assert rules(".github/workflows/ci.yml", good) == []


# --- conventions -----------------------------------------------------------

def test_secret_files_blocked(tmp_path: Path) -> None:
    for name in (".env", "deploy/server.key", "credentials.json"):
        assert cr.SECRET_NAMES.search(name)
    assert not cr.SECRET_NAMES.search(".env.example") or cr.SECRET_ALLOW.search(".env.example")


def test_conflict_marker_blocked() -> None:
    assert "R-CONFLICT" in rules("scripts/x.py", "<<<<<<< HEAD\nx = 1\n=======\nx = 2\n>>>>>>> b\n")


def test_prompt_and_decision_naming() -> None:
    assert "R-PROMPT" in rules("backend/app/prompts/answer.md", "x")
    assert rules("backend/app/prompts/answer.v1.md", "x") == []
    ok = "# X\n## Bağlam\na\n## Karar\nb\n## Alternatifler\nc\n## Sonuçlar\nd\n"
    assert rules("docs/kararlar/2026-12-07-ornek-karar.md", ok) == []
    assert "R-DECISION" in rules("docs/kararlar/karar.md", ok)
    assert "R-DECISION" in rules("docs/kararlar/2026-12-07-eksik.md", "## Karar\nx\n")


def test_migration_file_rules() -> None:
    good = "revision = '001'\ndown_revision = None\ndef upgrade():\n    pass\ndef downgrade():\n    pass\n"
    assert rules("backend/alembic/versions/001_baseline.py", good) == []
    assert "R-MIGRATION" in rules("backend/alembic/versions/001_baseline.py", good.replace("def downgrade():\n    pass\n", ""))
    assert "R-MIGRATION" in rules("backend/alembic/versions/baseline.py", good)


def _mig(d: Path, name: str, rev: str, down: str | None) -> None:
    down_src = "None" if down is None else repr(down)
    d.joinpath(name).write_text(f"revision = {rev!r}\ndown_revision = {down_src}\n", encoding="utf-8")


def test_migration_chain_fork_and_duplicates(tmp_path: Path) -> None:
    _mig(tmp_path, "001_a.py", "001", None)
    _mig(tmp_path, "002_b.py", "002", "001")
    assert cr.migration_chain_violations(tmp_path) == []
    _mig(tmp_path, "003_c.py", "003", "002")
    _mig(tmp_path, "003_d.py", "003", "002")
    msgs = " ".join(v.message for v in cr.migration_chain_violations(tmp_path))
    assert "duplicate revision" in msgs
    (tmp_path / "003_d.py").unlink()
    _mig(tmp_path, "004_e.py", "004", "002")
    msgs = " ".join(v.message for v in cr.migration_chain_violations(tmp_path))
    assert "fork" in msgs and "one head" in msgs


def test_released_changelog_section_locked() -> None:
    base = "# Değişiklikler\n## Yayımlanmamış\n- a\n## 0.1.0\n- old\n"
    head_ok = "# Değişiklikler\n## Yayımlanmamış\n- a\n- b\n## 0.1.0\n- old\n"
    head_bad = "# Değişiklikler\n## Yayımlanmamış\n- a\n## 0.1.0\n- old\n- sneaked in\n"
    assert cr.released_section_violations(base, head_ok) == []
    assert cr.released_section_violations(base, head_bad)


# --- branch ----------------------------------------------------------------

@pytest.mark.parametrize("name", ["feat/hybrid-retrieval", "spec/rag-pipeline-v2", "chore/repo-scaffold"])
def test_good_branch_names(name: str) -> None:
    assert cr.branch_name_error(name) is None


@pytest.mark.parametrize("name", ["main", "master", "feature/x-y", "feat/x", "feat/Upper-case", "feat/a-b-c-d-e-f"])
def test_bad_branch_names(name: str) -> None:
    assert cr.branch_name_error(name)
