# Denetim zinciri doğrulama

**Ne zaman:** düzenli (öneri: günlük) ve bir olay şüphesinde hemen.

**Çapa klasörü:** veritabanı dışında, yazma yetkisi kısıtlı, kalıcı bir klasör (ayrı birim ya da yedeklenen dizin). `migrate` konteyneri salt okunur dosya sistemiyle çalışır; klasör komuta **yazılabilir bind mount** olarak verilir. Dosyayı silmek ya da düzenlemek kısaltma tespitini zayıflatır.

**İlk çalıştırma** (çapa dosyası henüz yok; yalnız bir kez):

```bash
docker compose run --rm -v /guvenli/denetim-capalari:/anchors migrate \
    python manage.py audit-verify --anchors /anchors/audit-anchors.jsonl --init
```

**Sonraki çalıştırmalar** (`--init` olmadan; dosya yoksa komut 2 ile durur, yanlış yol kısaltma denetimini sessizce kapatamaz):

```bash
docker compose run --rm -v /guvenli/denetim-capalari:/anchors migrate \
    python manage.py audit-verify --anchors /anchors/audit-anchors.jsonl
# tek kurum:
docker compose run --rm -v /guvenli/denetim-capalari:/anchors migrate \
    python manage.py audit-verify --anchors /anchors/audit-anchors.jsonl --institution <slug>
```

Bakım rolüyle çalışır (`POSTGRES_MAINT_PASSWORD`). Çıktı: kurum başına bir JSON satırı (`rows`, `broken`, `truncated`, `ok`).

**Çıkış kodları**
| Kod | Anlam | Ne yapılır |
|---|---|---|
| 0 | Tüm zincirler sağlam; yeni başlar çapa dosyasına eklendi | — |
| 1 | En az bir zincirde bozuk satır (`broken`) ya da son çapanın gerisine kısaltma (`truncated`) | Olay kaydı aç (`docs/olaylar/`); yazma yetkilerini ve DB erişim günlüklerini incele. Bozuk zincirin başı çapa olmaz, son sağlam çapa korunur |
| 2 | Kullanım hatası: bilinmeyen kurum; çapa dosyası yok (`--init` verilmedi), okunamıyor, bozuk ya da yazılamıyor | Komutu, bind mount'u ve dosyayı kontrol et; dosya bozulduysa olay say |
