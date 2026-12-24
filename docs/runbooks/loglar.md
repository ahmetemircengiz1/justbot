# Loglar: saklama ve arşiv (OPS-031)

Kaynak: Spec 07 OPS-030, OPS-031. Karar: `docs/kararlar/2026-12-24-log-saklama.md`.

## Nerede

- Bütün konteynerler (`deploy/docker-compose.prod.yml`, izleme katmanı dahil) sunucunun journald'ına yazar, etiket `justbot`.
- **30 gün:** journald günlük döner, ilk kaydı 31 günü geçen dosyayı siler (dosyanın son kayıtları en az 30 gün kalır) (`deploy/logs/journald-justbot.conf`). Disk tavanı 4 GB; log seli bu tavanı doldurursa en eski günler önce gider (`DiskFilling` alarmı ayrıca bakar).
- **Hatalar 90 gün:** `deploy/logs/archive_errors.py` her gece bir önceki UTC gününün hata kayıtlarını `/var/log/justbot/errors-YYYY-MM-DD.jsonl.gz` dosyasına yazar (dizin 0700, dosyalar 0600) ve 90 günü geçenleri siler.
- Loglar kaynağında redakte edilir (`backend/app/logging_setup.py`); kullanıcı metni log'a girmez. Arşiv yalnız zaman, konteyner adı ve mesajı tutar.

## Kurulum (sunucuda bir kez, root)

1. `install -m 0644 deploy/logs/journald-justbot.conf /etc/systemd/system/journald.conf.d/justbot.conf` (dizin yoksa `mkdir -p`), sonra `systemctl restart systemd-journald`.
2. Zamanlayıcı (`/etc/systemd/system/justbot-log-archive.service` + `.timer`):
   - service: `Type=oneshot`, `TimeoutStartSec=30min`, `ExecStart=/usr/bin/python3 /srv/justbot/deploy/logs/archive_errors.py`, `Environment=BACKUP_TEXTFILE_DIR=/var/lib/node-exporter`.
   - timer: `OnCalendar=*-*-* 00:20:00 UTC`, `Persistent=true`.
   - `systemctl daemon-reload && systemctl enable --now justbot-log-archive.timer`, sonra bir kez elle `systemctl start justbot-log-archive.service` (yoksa `LogArchiveStale` ilk gece yarısına kadar çalar).
   - Betik sunucunun `python3`'üyle çalışır (3.8 ve üstü, ek paket yok).
   - Sunucuda bir kez: `journalctl -o json SYSLOG_IDENTIFIER=yok; echo $?`. Çıkış 1 ise ve çıktı "No entries" içermiyorsa betiğin sessiz gün kuralı bu sürüme uymuyor; `LogArchiveStale` sessiz günlerde çalar, bildirin.
3. Kontrol: `deploy/compose.sh logs --since 10m api` log gösteriyor; `journalctl SYSLOG_IDENTIFIER=justbot --since -10m | head`; ertesi gün `/var/log/justbot/` altında dosya ve `LogArchiveStale` sessiz.

## Okuma

- Son 30 gün: `deploy/compose.sh logs --since 24h api worker` ya da `journalctl SYSLOG_IDENTIFIER=justbot -o cat --since "2026-12-01"`.
- Eski hatalar: `zcat /var/log/justbot/errors-2026-12-01.jsonl.gz | head`.

## Silme

Süre dolan kayıtlar kendiliğinden silinir. Elle silme yok; bir olay incelemesi için tutulması gereken kayıt varsa ilgili günün dosyası `docs/olaylar/` kaydında belirtilen güvenli yere kopyalanır (kişisel veri içermediği doğrulanarak).
