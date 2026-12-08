# Denetim kaydı ekranı, dışa aktarma ve zincir doğrulama

- **Tarih:** 2026-12-08
- **Durum:** Kabul
- **İlgili:** ARC-030, API-006, SEC-031, SEC-045, SEC-049, Spec 05 §6.1, issue #20

## Bağlam
Denetim kaydı (`audit_log`) yalnız eklemeye açık ve kurum başına hash zinciriyle bağlı (ARC-030). Owner'ın kaydı görmesi, süzmesi ve dışa aktarması; operatörün de zincirin bozulmadığını düzenli doğrulaması gerekiyor. Dışa aktarılan dosya sistemden çıkıyor; içinde maskelenmemiş kişisel veri olmamalı.

## Karar
- **Liste:** yalnız Owner. En yeni önce, zincir sırasıyla (`chain_index`). Filtreler: eylem (tam ad ya da `member` gibi kategori), aktör (`usr_…`/`key_…`), tarih aralığı (`since` dahil, `until` hariç). Biçimi bozuk filtre 400.
- **İmleç:** son verilen satırın kimliği; imzalı ve kurumun listesine bağlı. Değiştirilmiş, başka kurumun ya da başka listenin imleci 400.
- **Dışa aktarma:** CSV ya da JSONL, Owner + son 10 dk TOTP (SEC-045). Kendi denetim satırını yazdığı için **POST** (CSRF arkasında; ön yükleme ya da düz bağlantı tetikleyemez). Zincirin ekleme kilidi tutulurken filtreye uyan satırlar sayılıyor ve dışa aktarma `audit.exported` (biçim, filtre, satır sayısı) olarak kaydediliyor; o satır ve sonrası dosyaya girmiyor. Sayı `X-Audit-Export-Rows` başlığında. 100 000 satırı aşan dışa aktarma kesilmiyor, 400 `export_too_large` ile reddediliyor. Satırlar 500'lük kısa transaction'larla akıtılıyor; sayıdan az satır gelirse gövde yarıda kesiliyor (istemci eksik dosyayı tam sanmıyor).
- **Dışarı çıkan alanlar:** `chain_index`, `created_at`, `actor_type`, `actor_id`, `action`, `target`, `metadata`. `ip_hash`, `prev_hash`, `row_hash` çıkmıyor.
- **Metadata kuralı:** yalnız kısa belirteç (`[A-Za-z0-9_.:-]{0,64}`: rol, kapsam, slug, durum), sayı, boolean. `record()` başka bir şeyi yazmayı reddediyor (programlama hatası); okuma tarafı ikinci savunma olarak uymayan değeri `[redacted]` yapıyor. Böylece e-posta, ad ya da serbest metin kayda da dosyaya da giremiyor.
- **CSV formül enjeksiyonu:** `= + - @` ya da sekme/satır başıyla başlayan hücre `'` ile başlatılıyor.
- **`manage.py audit-verify --anchors DOSYA [--institution slug] [--init]`:** çapa dosyası yoksa yalnız `--init` (ilk çalıştırma) ile devam ediyor; okunamayan, bozuk ya da yazılamayan dosya da kullanım hatası (2), böylece 1 yalnız zincir sorunu anlamına geliyor. Bakım rolüyle her kurumun zincirini doğruluyor. Çapa dosyasındaki (JSON lines, veritabanı dışında tutulur) son çapayı beklenen baş olarak kullanıyor; sağlam zincirlerin yeni başını dosyaya ekliyor. Bozuk zincirin başı çapa olmuyor. Çıkış: 0 hepsi sağlam, 1 bozuk ya da kısaltılmış zincir var, 2 kullanım hatası (bilinmeyen kurum, bozuk çapa dosyası).

## Alternatifler
- *Tarih/kimlik sıralı imleç:* `created_at` transaction başlangıcı; zincir sırasıyla birebir aynı değil. Zincir sırası seçildi.
- *Dışa aktarmada `ip_hash`:* takma adlı kişisel veri; Owner'ın ihtiyacı değil. Çıkarıldı.
- *Metadata'yı yalnız okurken maskelemek:* yazımda reddetmek hatayı kaynağında yakalıyor; okuma tarafı yalnız eski/elle yazılmış satırlar için.

## Sonuçlar
- Çapa dosyası operatör sorumluluğunda: düzenli çalıştırma (ör. günlük) ve dosyanın veritabanından ayrı, yazma yetkisi kısıtlı bir yerde saklanması gerekiyor (runbook: `docs/runbooks/denetim-zinciri-dogrulama.md`). Prod zamanlaması OPEN-1 (barındırma) ile belirlenecek.
