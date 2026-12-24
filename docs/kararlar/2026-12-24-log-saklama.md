# Log saklama: journald 30 gün, hata arşivi 90 gün (OPS-031, #173)

## Bağlam

OPS-031 logların 30 gün döndürülerek, hata loglarının 90 gün tutulmasını istiyor. Prod compose'ta hiçbir servis log politikası taşımıyordu: Docker'ın varsayılan `json-file` sürücüsü sınırsız büyür, süre tanımaz.

## Karar

- Bütün prod ve izleme servisleri `journald` sürücüsüyle, sabit `justbot` etiketiyle loglar. `deploy/compose.sh logs` çalışmaya devam eder (journald sürücüsü okunabilir).
- journald eklentisi (`deploy/logs/journald-justbot.conf`): kalıcı depolama, `MaxRetentionSec=30day`, `MaxFileSec=1day` (silme gün hassasiyetinde), 4 GB tavan, 10 GB boş alan payı.
- Hatalar için gece işi `deploy/logs/archive_errors.py` (yalnız standart kütüphane, systemd timer): bir önceki UTC gününün hata kayıtlarını gzip'li, sahibine özel dosyaya yazar, 90 günü geçenleri siler, `justbot_log_archive_last_ok_timestamp_seconds` metriğini yazar. `LogArchiveStale` (P3) 26 saat çalışmazsa çalar.
- Hata tanımı: JSON log'da `level` ERROR/CRITICAL (Caddy için error/fatal/panic); Postgres satırında ERROR/FATAL/PANIC; JSON olmayan stderr satırı (yapılandırma öncesi çöküş, traceback). Postgres her şeyi stderr'e yazdığı için yalnız stderr'e bakmak yetmez.
- Arşiv yalnız zaman, konteyner adı ve mesajı tutar; loglar kaynağında redakte (`logging_setup.py`).

## Alternatifler

- `json-file` / `local` sürücüsünde `max-size`/`max-file`: boyuta göre döner, "30 gün" garantisi vermez; hata ayrımı yok.
- Loki/ELK gibi log yığını: tek sunucu ve 2 kişilik ekip için ağır; OPEN-1 sonrası yeniden bakılabilir.
- Uygulamada ayrı hata dosyası: salt okunur kök FS ve her konteynerde ayrı birim gerektirir; Postgres/Caddy hatalarını kapsamaz.

## Sonuçlar

- Log seli 4 GB tavanı doldurursa en eski günler 30 günden önce gider; bilinçli tercih (disk dolması daha kötü), `DiskFilling` ayrıca izler.
- Kurulum sunucuda elle (runbook `loglar.md`); barındırma kararına (OPEN-1) bağlı değil.
- OPEN: gerçek sunucuda günlük log hacmi ölçülüp tavan gözden geçirilecek.
