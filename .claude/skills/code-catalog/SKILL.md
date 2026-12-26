---
name: code-catalog
description: Where things live in justbot and which existing helper to reuse. Use before writing new code, when looking for the module that owns a behaviour, or when unsure whether a helper already exists.
---

# Code catalog (Spec 01 §3)

Search before writing: `rg -n "<name or event>" backend/app` and read a sibling file in the same folder first. Business logic lives in `services/`; `routers/` are thin.

| Need | Use |
|---|---|
| Settings, env names | `backend/app/config.py` (`Settings`; `.env.example` is canonical) |
| DB session per tenant | `tenant_session()` (RLS `app.institution_id`); maintenance work as `justbot_maint` via SECURITY DEFINER functions (migrations; allowlist `backend/tests/test_db_identity.py`) |
| Outbound HTTP | `backend/app/services/http.py` only (SSRF-safe crawler client is separate) |
| LLM / embedding / reranker | provider ports in `backend/app/providers/`, fakes in `providers/fakes.py` for tests |
| Budgets and limits | `services/limits/` (token ledger `quota.py`, provider minute `provider_rate.py`, Redis calls via `call_redis`, fail closed) |
| Guards, masking | `services/guard/` (input/output guard, sanitizer), `services/privacy/pii.py` |
| RAG pipeline | `services/rag/` (orchestrator, condense, answerability, grounding, prompt) |
| Content and ingestion | `services/content/` (chunking, sources, injection scan), parser sandbox `parser/` |
| Crawling | `services/crawl/` |
| Audit log | `services/audit/` (hash chain; verify with `manage.py audit-verify`) |
| Widget / chat gate | `services/widgets/`, `services/chat/`, routers `chat_public.py`, `widget_public.py` |
| Institution API (`sk_`) | `services/api_keys/`, routers `api_chat.py`, `api_sources.py`; public docs `scripts/public_api_docs.py` |
| Background jobs | `backend/app/workers/tasks.py` (taskiq), scheduled jobs per `docs/kararlar/2026-12-21-zamanlanmis-isler.md` |
| Metrics, alerts | `services/observability/`, `deploy/monitoring/alerts.yml` (+ `alerts.test.yml`, runbook section in `docs/runbooks/alarmlar.md`) |
| Prompts | `backend/app/prompts/` versioned files; never edit an old version |
| User-facing text | `backend/app/i18n/`, `panel/src/i18n/`, `widget/src/i18n/` (TR + EN) |
| Evaluation, DOE, LP | `eval/` (`eval.run`, `eval/doe`, `eval/lp`) |
| Rule gate, PR gate | `scripts/check_rules.py`, `scripts/pr_review_gate.py`, `scripts/security_surface.py` |

When a module grows a new responsibility, add its row here in the same PR.
