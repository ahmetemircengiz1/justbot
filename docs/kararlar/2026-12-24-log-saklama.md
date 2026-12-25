# Log saklama: journald 30 gün, hata arşivi 90 gün (OPS-031, #173)

## Bağlam

OPS-031 logların 30 gün döndürülerek, hata loglarının 90 gün tutulmasını istiyor. Prod compose'ta hiçbir servis log politikası taşımıyordu: Docker'ın varsayılan `json-file` sürücüsü sınırsız büyür, süre tanımaz.

## Karar

- Bütün prod ve izleme servisleri `journald` sürücüsüyle, sabit `justbot` etiketiyle loglar. `deploy/compose.sh logs` çalışmaya devam eder (journald sürücüsü okunabilir).
- journald eklentisi (`deploy/logs/journald-justbot.conf`): kalıcı depolama, `MaxRetentionSec=31day` + `MaxFileSec=1day` (journald günlük dosyayı ilk kaydının zamanına göre siler; 31 gün, dosyanın son kayıtlarının en az 30 gün kalmasını sağlar), 4 GB tavan, 10 GB boş alan payı, tek dockerd kovası için yükseltilmiş hız sınırı (200.000/30 sn).
- Hatalar için gece işi `deploy/logs/archive_errors.py` (yalnız standart kütüphane, systemd timer): bir önceki UTC gününün hata kayıtlarını gzip'li, sahibine özel dosyaya yazar, 90 günü geçenleri siler, `justbot_log_archive_last_ok_timestamp_seconds` metriğini yazar. `LogArchiveStale` (P3) 26 saat çalışmazsa çalar.
- Hata tanımı: JSON log'da `level` ERROR/CRITICAL (Caddy için error/fatal/panic); Postgres satırında ERROR/FATAL/PANIC; JSON olmayan stderr satırı (yapılandırma öncesi çöküş, traceback). Go servislerinin logfmt satırlarında `level=`; Docker'ın 16 KB'de böldüğü satırlar kapsayıcı başına birleştirilir. Postgres ve Go servisleri her şeyi stderr'e yazdığı için yalnız stderr'e bakmak yetmez.
- Arşiv yalnız zaman, konteyner adı ve mesajı tutar; loglar kaynağında redakte (`logging_setup.py`).

## Alternatifler

- `json-file` / `local` sürücüsünde `max-size`/`max-file`: boyuta göre döner, "30 gün" garantisi vermez; hata ayrımı yok.
- Loki/ELK gibi log yığını: tek sunucu ve 2 kişilik ekip için ağır; OPEN-1 sonrası yeniden bakılabilir.
- Uygulamada ayrı hata dosyası: salt okunur kök FS ve her konteynerde ayrı birim gerektirir; Postgres/Caddy hatalarını kapsamaz.

## Sonuçlar

- Log seli 4 GB tavanı doldurursa en eski günler 30 günden önce gider; bilinçli tercih (disk dolması daha kötü), `DiskFilling` ayrıca izler.
- Kurulum sunucuda elle (runbook `loglar.md`); barındırma kararına (OPEN-1) bağlı değil.
- OPEN: gerçek sunucuda günlük log hacmi ölçülüp tavan gözden geçirilecek.

## Ek inceleme 1: 7 bulgu, düzeltildi

- Go servislerinin logfmt satırları (`level=info`) stderr'den geldiği için hata sayılıyordu, Grafana'nın stdout'taki `level=error` satırları kaçıyordu → logfmt seviyesi okunuyor.
- journald günlük dosyayı ilk kaydına göre sildiğinden 30 gün tam tutulmuyordu → `MaxRetentionSec=31day`.
- Tek dockerd kovası varsayılan hız sınırında hata satırlarını düşürebilirdi → `RateLimitBurst=200000`.
- Docker'ın 16 KB'de böldüğü satırlar ve bayt dizisi mesajlar kayboluyordu → birleştiriliyor, çözülüyor.
- `datetime.UTC` Python 3.11 istiyordu → `timezone.utc` (3.8+).
- Kurulumda ilk gece yarısına kadar yanlış alarm → runbook'ta ilk çalıştırma.
- Testler: gerçek `journal()` dönüş kodu yolu, "kayıt yok" günü ve alarmın `absent` dalı eklendi.

## Ek inceleme 2: 3 bulgu, düzeltildi

- "No entries" bazı sürümlerde stdout'a yazılıyor; satır değil kayıt sayılıyor, iki akışa da bakılıyor. Sunucudaki davranış kurulumda bir komutla doğrulanıyor (runbook).
- stderr bir boru yerine geçici dosyaya: çok uyarıda kilitlenme yok; birime `TimeoutStartSec=30min`.
- Bölünmüş satırlar konteyner + akış (stdout/stderr) başına birleştiriliyor; Postgres seviyesi logfmt'tan önce okunuyor.

## Ek inceleme 3: temiz, 1 küçük öneri uygulandı

Postgres seviye deseni satır önekine (`%m [%p] `) bağlandı: başka bir servisin mesajındaki "ERROR:" kelimesi seviye sayılmıyor.

## Ek inceleme 4: temiz
