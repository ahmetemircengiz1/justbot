# Yedekleme ve geri yükleme provası (#158)

Tarih: 2026-12-21 · Gereksinimler: OPS-050…053, SEC-132

## Bağlam

Spec 07 §7: günlük tam yedek + sürekli WAL arşivi, istemci tarafı şifreleme, farklı lokasyonda S3 uyumlu depo, RPO ≤ 15 dk, RTO ≤ 4 sa, 7 günlük + 4 haftalık saklama (≤ 35 gün), aylık prova. Depo sağlayıcısı barındırma kararına (OPEN-1) bağlı; araçlar ve prova şimdiden hazır olmalı.

## Karar

- **Postgres: pgBackRest** (MIT), pgvector imajının güvendiği imzalı PGDG apt deposundan, sürüm sabit (`deploy/postgres/Dockerfile`). Pazar tam, diğer günler fark yedeği; `retention-full=4` + `retention-diff=7` doğrudan "4 haftalık + 7 günlük"tür. WAL `archive_command` ile sürekli, `archive_timeout=300` (en geç 5 dk, RPO 15 dk'nın içinde). Şifreleme `aes-256-cbc`, yüklemeden önce sunucuda; parola `.env`'den ve sunucu dışında da saklanır.
- **Yüklenen dosyalar: restic** (BSD-2), resmî imaj digest'le, `backup` profilinde yalnız yedek anında çalışır; `objects` hacmini salt okunur bağlar, api'nin kullanıcısıyla (10001) okur. `--keep-daily 7 --keep-weekly 4 --prune`.
- **Ağ:** Postgres yedek deposuna ulaşmak için `backup` köprüsüne (`jb-backup`) de girer: port yayımlanmaz, ağda yalnız postgres ve `backup-files` var. Docker köprüsü kendi başına her yere çıkış verir; sunucu güvenlik duvarı bu köprüden yalnız deponun adresine 443'e izin verir (runbook). Arşivin Postgres'in yanında çalışması WAL'ı kaybetmemenin en sade yolu.
- **Zamanlama:** sunucuda systemd zamanlayıcısı `deploy/backup/backup.sh`'yi koşar; başarılı çalışma sonunda zamanı node-exporter'ın textfile dizinine yazar, `BackupStale` alarmı 26 saati geçince çalar (Spec 07 §5.4).
- **Prova:** `deploy/backup/restore_drill.py` (yalnız standart kütüphane) kendi compose projesinde (`justbot-drill`) boş hacme geri yükler, `--archive-mode=off` ve `archive_mode=off` ile açar (prova kopyası depoya asla yazmaz), denetler: `alembic_version`, bütün tabloların tam satır sayısı, rastgele 20 chunk'ın kendi embedding'iyle (uzaklık 0) ve kendi lexeme'iyle bulunması. Sonuç satırı `docs/runbooks/restore-log.md`'ye. Yalnız kendi hacimlerini adıyla siler.

## Alternatifler

- WAL-G: tek ikili, ama Debian paketi yok (GitHub'dan indirip doğrulamak gerekir) ve "4 haftalık + 7 günlük" saklamayı doğal olarak ifade etmiyor; reddedildi.
- Günlük `pg_dump`: WAL yok, RPO 24 sa; reddedildi.
- Yerel prova için MinIO: resmî imajları artık yayımlanmıyor; yerel kanıt pgBackRest/restic'in `posix` deposuyla (aynı şifreleme) yapılır, S3 yolu sunucuda aynı betikle.

## Sonuçlar

- Yerel kanıt (`python deploy/backup/restore_drill.py --local`): kaynak veritabanına 150 chunk, tam yedek, ardından 50 chunk daha (yalnız WAL'dan dönebilir) → geri yüklenen kopyada 200 chunk, 20/20 aranabilir, 7 sn. `restore-log.md`'de `local` satırı; aylık provanın yerini tutmaz.
- `backend/tests/test_compose_prod.py` arşiv ayarlarını, şifreleme/saklama sabitlerini, `backup` ağının üyelerini ve provanın depoya yazmadığını kilitler.
- Açık: depo sağlayıcısı ve konumu (OPEN-1); ilk gerçek prova sunucu kurulunca.

## Ek inceleme 1: 5 bulgu, düzeltildi

- Prova sunucuda repo kökündeki `.env`'i okumuyordu (compose proje dizini ilk `-f` dosyasının klasörü): S3 modunda `--env-file <kök>/.env` verilir; imaj `--image`, ortam ya da çalışan sürümün `current.env`'inden gelir, depo modunda dev etiketine düşmez.
- Chunk denetimi yaklaşık HNSW indeksiyle kendini kaçırabiliyordu: tam arama (indeks taraması kapalı); `tsv`'si boş chunk örneklenmez.
- `dt.UTC` Python 3.10'da yok: `dt.timezone.utc`.
- WAL arşivi bozulursa 26 saat alarm yoktu: `archive_status.sh` (5 dk'da bir) `pg_stat_archiver`'ı node-exporter'a yazar; `WalArchiveFailing` (son hata son başarıdan yeni, 15 dk) ve `WalArchiveUnchecked` alarmları.
- `backup` ağı "yalnız depoya" değil genel çıkış veriyordu: yorum ve karar düzeltildi, köprü adı sabit (`jb-backup`), runbook'a güvenlik duvarı kuralı eklendi.
