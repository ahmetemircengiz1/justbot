---
name: release
description: Cut a justbot release and move it through staging to production, or roll it back. Use when the user asks to release, tag, deploy, promote or roll back.
---

# Release (Spec 07 OPS-020…023)

Runbook with the details: `docs/runbooks/dagitim.md`. `VERSION` is the single source of the version.

1. **Release PR** (normal PR flow, `pr-flow`): bump `VERSION` (SemVer); in `CHANGES.md` move everything under `## Yayımlanmamış` to `## X.Y.Z — YYYY-MM-DD` and leave `## Yayımlanmamış` empty. Published sections are locked afterwards. Merge only on green CI, merge commit.
2. **Tag on `main`** (only after the user says so; the tag starts the pipeline): `git tag vX.Y.Z && git push origin vX.Y.Z`. The tagged commit must be on `main`.
3. **Release workflow** (`.github/workflows/release.yml`): tag = `VERSION` = `CHANGES` heading → full suite → four images (backend, parser, reranker, postgres) → trivy (fixable HIGH/CRITICAL stops it) + SBOM → GHCR by digest → GitHub release with `release.env` → staging + smoke test (only when the staging variables exist).
4. **Check staging** (`/health` 200; `/health/deep` and `/metrics` 404 through the edge; synthetic checks `docs/runbooks/sentetik-kontroller.md`).
5. **Promote** by hand: Actions → "Promote to production" (`release-promote.yml`) with the tag. It runs only if that tag's staging job succeeded. Ask the user before starting it.
6. **Rollback**: on the server `deploy/release/deploy.sh rollback` (previous digests; the schema is not rolled back, migrations are backward compatible). A failed health check rolls back by itself.

Rules
- Never tag, promote or run anything on a server without the user's explicit go-ahead in chat.
- No live LLM tests in the pipeline (CON-040); ask with `eval-run` before a release that changes RAG behaviour.
- Secrets (SSH keys, registry tokens) live in GitHub secrets or the password manager, never in the repo, `.env` examples or the chat.
