# infra — containers, compose, CI, dependencies, config

## Invariants
- Containers non-root, read-only rootfs, cap_drop ALL, no-new-privileges, resource limits, digest-pinned images; no Docker socket (SEC-110).
- Only Caddy published; internal services on internal networks; sandbox and reranker without egress.
- CI: top-level permissions, SHA-pinned actions, no `${{ github.event.* }}` in `run:`, no `pull_request_target` (SEC-112).
- Scanners block merge: pip-audit, npm audit, bandit, gitleaks, trivy, licence check (SEC-111).
- Startup refuses weak secrets (ARC-041); secrets only in server env/Docker secrets (SEC-113).

## Check the diff
- New dependency → really needed, pinned, licence ok, no known CVE.
- New service/port → network placement and binding checked.
- New env var → in `.env.example` with placeholder and comment, validated in `config.py`.

## Known and accepted
- Hosting provider is OPEN-1; hardening rules apply regardless.
