# Denetim zinciri doğrulama

**Ne zaman:** düzenli (öneri: günlük) ve bir olay şüphesinde hemen.

**Komut** (bakım rolü; `POSTGRES_MAINT_PASSWORD` gerekli):

```bash
docker compose run --rm migrate python manage.py audit-verify --anchors /anchors/audit-anchors.jsonl
# tek kurum:
docker compose run --rm migrate python manage.py audit-verify --anchors /anchors/audit-anchors.jsonl --institution <slug>
```

- Çapa dosyası **veritabanı dışında** ve yazma yetkisi kısıtlı bir yerde durmalı (ayrı birim ya da nesne deposu). Dosyayı silmek ya da düzenlemek kısaltma tespitini zayıflatır.
- Çıktı: kurum başına bir JSON satırı (`rows`, `broken`, `truncated`, `ok`).

**Çıkış kodları**
| Kod | Anlam | Ne yapılır |
|---|---|---|
| 0 | Tüm zincirler sağlam; yeni başlar çapa dosyasına eklendi | — |
| 1 | En az bir zincirde bozuk satır (`broken`) ya da son çapanın gerisine kısaltma (`truncated`) | Olay kaydı aç (`docs/olaylar/`); yazma yetkilerini ve DB erişim günlüklerini incele; bozuk zincirin başı çapa olmadı, son sağlam çapa korunuyor |
| 2 | Bilinmeyen kurum ya da bozuk çapa dosyası | Komutu ve dosyayı kontrol et; dosya bozulduysa olay say |
