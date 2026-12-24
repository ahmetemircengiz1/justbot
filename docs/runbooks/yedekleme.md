# Yedekleme ve geri yükleme

Kaynak: Spec 07 §7 (OPS-050…053), karar `docs/kararlar/2026-12-21-yedekleme.md`. Nesne deposu sağlayıcısı barındırma kararıyla (OPEN-1) seçilecek; S3 uyumlu olması yeter, sunucudan farklı lokasyonda olmalı.

## Ne, nasıl

| Veri | Araç | Sıklık | Saklama | Şifreleme |
|---|---|---|---|---|
| Postgres | pgBackRest (postgres konteynerinde) | Pazar tam, diğer günler fark; WAL sürekli, en geç 5 dk | 4 haftalık tam + 7 günlük fark (≤ 35 gün, SEC-132) | aes-256-cbc, sunucuda yüklemeden önce |
| Yüklenen dosyalar (`objects`) | restic (`backup-files`, profil `backup`) | günlük | 7 günlük + 4 haftalık | restic (AES-256), yüklemeden önce |
| Redis | — | — | — | kalıcı veri yok (OPS-053) |

RPO: WAL en geç 5 dk'da arşivlenir (≤ 15 dk). RTO: provada ölçülür, `restore-log.md`'de (hedef ≤ 4 sa).

## Kurulum (bir kez)

1. `.env`: `BACKUP_S3_*`, `BACKUP_POSTGRES_PASSPHRASE`, `BACKUP_FILES_PASSPHRASE` (`.env.example`). İki parola rastgele (`openssl rand -base64 48`) ve **sunucu dışında da** saklanır (parola yöneticisi); parolasız yedek geri açılmaz.
2. Depo: `deploy/compose.sh exec postgres pgbackrest stanza-create`, sonra `deploy/compose.sh exec postgres pgbackrest check`.
3. Zamanlayıcı (`/etc/systemd/system/justbot-backup.service` + `.timer`, her gün 03:30 UTC): `ExecStart=/srv/justbot/deploy/backup/backup.sh`, `OnCalendar=*-*-* 03:30:00 UTC`, `Persistent=true`. `BACKUP_TEXTFILE_DIR` node-exporter'ın okuduğu dizin (`/var/lib/node-exporter`).
4. İzleme: `BackupStale` alarmı son başarılı çalışma 26 saati geçince çalar. WAL için ikinci zamanlayıcı `justbot-wal-status.timer` her 5 dk `deploy/backup/archive_status.sh`'yi koşar; `WalArchiveFailing` / `WalArchiveUnchecked` alarmları (`alarmlar.md`).
5. Güvenlik duvarı: `backup` köprüsü (`jb-backup`) dışarıya yalnız DNS'e (53) ve yedek deposunun adres aralıklarına 443 çıkabilir, gerisi düşer. Nesne depolarının IP'leri değişir: sağlayıcının yayımladığı aralıklar bir `ipset`'te tutulur ve düzenli güncellenir (ör. `-m set ! --match-set backup-store dst -j DROP`, DNS için önce bir `ACCEPT`). Kuraldan sonra mutlaka `deploy/compose.sh exec postgres pgbackrest check`; arşiv bozulursa `WalArchiveFailing` çalar. Sağlayıcı aralık yayımlamıyorsa yerine ad tabanlı bir çıkış vekili (ör. yalnız depo adına izin veren bir CONNECT proxy) kullanılır.

## Aylık prova (OPS-052)

```
python3 deploy/backup/restore_drill.py
```

Boş bir hacme son yedeği geri yükler, WAL'ı sonuna kadar oynatır, arşivlemesiz açar ve denetler: `alembic_version`, bütün tabloların satır sayısı, rastgele 20 chunk'ın kendi embedding'iyle (uzaklık 0) ve kendi metnindeki bir kelimeyle bulunması. Çıktı satırı `restore-log.md`'ye eklenir ve commit'lenir. Prova kendi compose projesinde (`justbot-drill`) çalışır; çalışan sisteme dokunmaz, yalnız kendi hacimlerini siler. **Provası yapılmamış yedek yok sayılır.**

Yerelde (depo gerekmeden) kanıt: `docker build -t justbot-postgres:dev deploy/postgres && python deploy/backup/restore_drill.py --local`.

## Gerçek geri yükleme

1. Uygulamayı durdur (`api`, `worker`); `postgres`'i durdur.
2. Boş veri hacmiyle: `deploy/compose.sh run --rm --no-deps postgres pgbackrest restore` (belirli an için `--type=time --target="2026-12-21 10:00:00+00"`).
3. `postgres`'i başlat, `/health/deep` yeşil olunca `api` ve `worker`.
4. Dosyalar: `restic restore latest --target /` (`backup-files` ortamıyla, `objects` hacmi yazılabilir bağlanarak).
5. Olay kaydı `docs/olaylar/`.
