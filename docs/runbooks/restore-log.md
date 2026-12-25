# Geri yükleme provası kaydı (OPS-052)

Her prova bir satır: `deploy/backup/restore_drill.py` çıktısı. `local` satırları yalnız betiğin kanıtıdır, aylık provanın yerini tutmaz.

| Tarih | Kaynak | Alembic | Veri | Chunk | Süre | Sonuç |
|---|---|---|---|---|---|---|
| 2026-12-21 | local | drill_local | 2 tables, 201 rows | 20/20 chunks | 7 s | OK |
