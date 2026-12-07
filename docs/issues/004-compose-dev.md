# 004 — Geliştirme compose ortamı

- **GitHub:** #4 · **Status:** open · **Milestone:** M1 · **Labels:** area:ops, type:chore
- **Spec:** ARC-002, SEC-110, OPS-001, OPS-002

## Goal
`docker-compose.yml` (+ dev katmanı): api, worker, postgres (pgvector), redis; sertleştirme varsayılanları (root olmayan, cap_drop, no-new-privileges, 127.0.0.1 portları). Repo yolu sorunu (`İ`) varsa tespit ve çözüm notu.

## Acceptance
- `docker compose up` ile api `/health/deep` yeşil.
- Kural kapısı compose dosyasında temiz.
