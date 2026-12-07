# AGENTS.md

Instructions for non-Claude coding agents. The canonical rules are in `CLAUDE.md` (Turkish) and `docs/specs/00-anayasa-ve-kapsam.md` §7. Summary:

- Specs in `docs/specs/` are the source of truth; list requirement ids (e.g. `RAG-030`) in every PR.
- Application code is English only; user-facing text lives in i18n files (TR + EN).
- Never commit to `main`; branch `<feat|fix|chore|refactor|docs|test|spec>/<2-5-words>`; PR body follows `.github/pull_request_template.md`.
- Run `python scripts/check_rules.py --all` and `python scripts/verify_local.py` before pushing; never use `--no-verify`.
- Backend is fully async (SQLAlchemy 2 async + asyncpg, httpx via `services/http.py`).
- Every input-handling endpoint/helper gets a property-based test.
- Tests that call a real LLM or embedding API are marked `live` and are never run by automation; ask the user before running them.
- Never commit or log secrets; never render unsanitised HTML; never use LLM output as a URL, SQL or filter.
