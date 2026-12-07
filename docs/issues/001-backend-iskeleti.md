# 001 — Backend iskeleti, config ve sağlık uçları

- **GitHub:** #1 · **Status:** open · **Milestone:** M1 · **Labels:** area:backend, type:feat
- **Spec:** ARC-001, ARC-002, ARC-040, ARC-041, CON-021, CON-022, CON-024, SEC-104, OPS-030

## Goal
`backend/` paketinin iskeleti: FastAPI app fabrikası, `pydantic-settings` config, yapılandırılmış JSON log + merkezi redaksiyon filtresi, `/health` ve `/health/deep`, `problem+json` hata işleyicisi, `services/http.py` paylaşılan istemci.

## Acceptance
- Zayıf/placeholder secret ile prod'da `create_app()` hata fırlatır (ARC-041).
- Hata yanıtları `problem+json`, iç ayrıntı yok; `X-Request-Id` her yanıtta (SEC-104, API-004).
- Log redaksiyonu anahtar/token/e-posta desenlerini temizler (`test_logging_redaction.py`).
- `/docs`, `/openapi.json` prod'da kapalı.
