---
paths:
  - "backend/alembic/**"
  - "backend/app/models/**"
---

# Migration kuralları (CON-023, ARC-020…030)

- Şemanın tek kaynağı Alembic; app kodunda `create_all()` yok. Yeni tablo aynı PR'da migration ile iner.
- Dosya adı `NNN_snake_name.py`, içerideki `revision` = `NNN`. Zincir tek kök/tek baş; çatal `alembic merge` ile değil yeniden numaralandırmayla çözülür (kapı tüm klasörü denetler).
- Her `upgrade()`'in `downgrade()`'i var. `origin/main`'e girmiş migration değişmez; düzeltme takip revizyonuyla.
- İdempotent: `IF NOT EXISTS` / `insp.has_table` guard'ları, seed `ON CONFLICT DO NOTHING`.
- Şema ve veri migration'ı ayrı revizyonlarda. İleri uyumlu sıra: önce ekle → kodu geçir → en son kaldır (OPS-022).
- **Kiracı tablosu** (`institution_id NOT NULL`) aynı migration'da: `ENABLE` + `FORCE ROW LEVEL SECURITY` + politika + `justbot_app` grant'leri. `audit_log`'a UPDATE/DELETE grant'i verilmez.
- pgvector: `vector(768)` + HNSW (`vector_cosine_ops`); `pg_trgm`, `unaccent` uzantıları `CREATE EXTENSION IF NOT EXISTS`.
- Göndermeden önce taze DB ve mevcut DB'de `alembic upgrade head` + `downgrade -1` + tekrar `upgrade`.
