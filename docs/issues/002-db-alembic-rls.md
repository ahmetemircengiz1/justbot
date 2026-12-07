# 002 — Async DB, Alembic baseline ve Row-Level Security

- **GitHub:** #2 · **Status:** open · **Milestone:** M1 · **Labels:** area:backend, area:security, type:feat
- **Spec:** ARC-020…024, ARC-030, CON-023

## Goal
asyncpg + SQLAlchemy 2 async motor, `tenant_session()` bağımlılığı, `justbot_owner`/`justbot_app`/`justbot_maint` rolleri, baseline migration (uzantılar: vector, pg_trgm, unaccent; `institutions`, `audit_log`), RLS politikaları.

## Acceptance
- Kiracı ayarlanmamış oturum kiracı tablosunda 0 satır görür.
- `justbot_app` ile `SET row_security = off` başarısız; `audit_log` UPDATE/DELETE yetki hatası.
- Taze ve mevcut DB'de upgrade → downgrade → upgrade.
