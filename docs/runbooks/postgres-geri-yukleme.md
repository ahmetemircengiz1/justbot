# Postgres çökmesi / geri yükleme

**Seviye:** P1 (tam kesinti). Ayrıntılı yedek düzeni ve prova: `yedekleme.md`; prova kayıtları `restore-log.md`.

## Önce teşhis (veri silmeden)

1. `deploy/compose.sh ps postgres` ve `deploy/compose.sh logs --since 1h postgres`.
2. Disk dolu mu (`DiskFilling` alarmı, `df -h`)? Doluysa önce yer aç (eski imajlar: `docker image prune` **etiketsiz imajlar için**; veri birimlerine dokunma). Postgres çoğu zaman kendiliğinden toparlanır.
3. Konteyner sağlıklı ama veri bozuk/silinmişse geri yükleme gerekir. **Asla** `docker compose down -v` ya da birim silme.

## Geri yükleme (PITR)

`yedekleme.md` → "Gerçek geri yükleme" adımları: hedef zamanı seç (olaydan hemen önce), api ve worker'ı durdur (`deploy/compose.sh stop api worker`), pgBackRest ile geri yükle, `alembic_version` ve satır sayılarını doğrula, sonra `deploy/compose.sh up -d`.

## Sonra

- `GET /health/deep` (iç ağdan, `X-Internal-Token`) yeşil; panelde son konuşmalar görünüyor.
- Geri yüklenen ana kadar olan veri kaybı (RPO) olay kaydına; kurumlara bildirim gerekiyorsa `kiraci-sizintisi.md` → bildirim.
- Yeni bir prova `restore-log.md`'ye.
