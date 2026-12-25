# Alarmlar

Kaynak: Spec 07 §5.4, kurallar `deploy/monitoring/alerts.yml`, karar `docs/kararlar/2026-12-21-izleme.md`. Grafana sunucuda yalnız `127.0.0.1:3000`; erişim SSH tüneliyle (`ssh -L 3000:127.0.0.1:3000 sunucu`). Pano: "justbot overview".

Her alarmda ilk adım: Grafana'da ilgili paneli aç, zamanı alarmın başladığı ana getir, `deploy/compose.sh logs --since 30m api` ile `event_name` satırlarına bak. Log ve metriklerde kullanıcı metni yoktur; olay kaydı `docs/olaylar/` altına.

## ApiDown

P1. Prometheus api'yi 2 dk okuyamıyor.
- `deploy/compose.sh ps api` — konteyner ayakta mı, `healthy` mi?
- Ayakta değilse `logs api` → başlangıç hatası (çoğu zaman eksik `.env` değeri ya da migration).
- Ayaktaysa `HEALTH_DEEP_TOKEN` değişmiş olabilir: Prometheus'un secret'ı ile api'ninki aynı olmalı (ikisi de `.env`'den).

## HighErrorRate

P1. 5 dk boyunca isteklerin %2'sinden fazlası 5xx.
- Panel "Requests by status class" ve "Slowest routes": tek rota mı, hepsi mi?
- Hepsi: `curl -H "X-Internal-Token: …" http://127.0.0.1:8000/health/deep` (sunucu içinden) → Postgres/Redis.
- Tek rota: son sürümde değiştiyse geri al (`dagitim.md` → Geri alma).

## PromptLeak

P1. Çıktı koruması bir canary ya da prompt sızıntısı yakaladı (SEC-020); cevap kullanıcıya gösterilmedi.
- Kayıt: `prompt_leak_attempt bot_id=… kind=…` log satırı ve iz (`query_traces.flags` içinde `prompt_leak`).
- Aynı bot için tekrar ediyorsa: kaynaklardan biri modeli yönlendiriyor olabilir; içerik enjeksiyon taramasının işaretlerine bak, botu duraklat. Birden çok botta dalga hâlinde ise platform yalnız-arama modunu aç (LlmCircuitOpen başlığı).

## LlmCircuitOpen

P2. LLM devre kesicisi 2 dk'dan uzun açık; cevaplar bozulma kipinde.
- Sağlayıcının durum sayfası; `logs api` içinde `llm_` olayları.
- Kota/anahtar sorunu ise `.env` → `GEMINI_API_KEY`; sağlayıcı kesintisiyse bekle, kullanıcılar kaynak listesi alır.
- Uzun sürecekse ya da maliyet/güvenlik nedeniyle LLM'i bilerek kapatmak gerekiyorsa: platform yalnız-arama modu (`PUT /platform/api/switches/search-only` `{"enabled": true, "reason": "..."}`, admin + TOTP; en geç 5 sn'de bütün worker'larda). Olay bitince kapat.

## SlowFirstToken

P2. İlk token p95 > 2,5 sn, 15 dk.
- Panel "RAG stage p95": hangi aşama uzadı? `retrieve` → Postgres yükü/HNSW; `rerank` → reranker; `generate` → sağlayıcı.
- Ölçüm ve karar `docs/perf/` kuralıyla (iddia → komut + çıktı).

## GroundingReplaceRate

P2. Son 1 saatte cevapların %5'inden fazlası dayanaksız diye değiştirildi (en az 20 cevapta).
- Tek bot mu? `query_traces` üzerinden bot bazında (`refusal_reason` yok; iz bayrakları ve cevap mesajındaki ret nedeni).
- Yeni prompt/model sürümüyle başladıysa geri al; içerik değiştiyse yayın kapısını yeniden koş (canlı değerlendirme kullanıcı onayıyla).

## AttackSignalSpike

P2. Saldırı sinyalleri haftalık oranın 5 katı.
- Panel "Guard and attack signals": hangi bayrak? Limitler ve bekleme (SEC-012) çalışıyor mu?
- Tek widget/anahtardan geliyorsa anahtarı iptal et ya da widget'ı "her zaman sor" Turnstile kipine al.

## BackupStale

P2. Son 26 saatte biten yedek yok (ya da hiç yedek alınmamış).
- `systemctl status justbot-backup.timer` ve `journalctl -u justbot-backup --since -2d`.
- Postgres: `deploy/compose.sh exec postgres pgbackrest info`; arşiv takılıysa `pgbackrest check`.
- Dosyalar: `deploy/compose.sh run --rm backup-files` elle; hata çoğu zaman nesne deposu erişimi ya da parola.
- Ayrıntı: `docs/runbooks/yedekleme.md`.

## SyntheticIsolationFailed

P1. Saatlik sonda: sentetik kurum A'nın anahtarı, sentetik kurum B'nin botundan **cevap (2xx) aldı**. Kiracı izolasyonu mutlaktır (P3): olay gibi ele al, `docs/runbooks/kiraci-sizintisi.md`.
- `journalctl -u justbot-synthetic --since -3h`: `synthetic_isolation_failed status=…` satırı.
- Kesinti ya da anahtar sorunu bu alarmı çaldırmaz; onlar `SyntheticCheckFailed` (`isolation_reach`).
- Kanıt: sondanın çıktısı ve api logu (istek kimliği) olay kaydına.

## SyntheticCheckFailed

P2. Saatlik uçtan uca sohbet (`chat`), güvenlik başlıkları (`headers`) kontrolü kenardan (Cloudflare → Caddy → api) geçemedi ya da izolasyon sondası bir sonuca varamadı (`isolation_reach`: 404 yerine 401/429/5xx, cevapsızlık ya da B'nin botu kendi anahtarına cevap vermiyor).
- `journalctl -u justbot-synthetic --since -3h`: hangi kontrol, hangi durum kodu ya da eksik başlık.
- `chat`: 429/503 bütçe ya da sağlayıcı kesintisi olabilir (`LlmCircuitOpen`, bütçe alarmlarına bak); 401: sentetik anahtar iptal edilmiş.
- `headers`: son dağıtımda Caddy ya da ara katman değişti mi; `curl -sI https://$API_HOST/health`.
- `isolation_reach`: anahtarlar ve bot kimlikleri (`docs/runbooks/sentetik-kontroller.md`); B'nin botu hâlâ yayında mı.

## SyntheticStale

P3. Sentetik kontroller iki saattir çalışmadı: yukarıdaki iki alarm artık bir şey söylemiyor.
- `systemctl status justbot-synthetic.timer`, `journalctl -u justbot-synthetic --since -6h`.
- Ortam dosyası eksik ya da bozuksa betik `error: … is not set` ile çıkar.

## WalArchiveFailing

P2. Postgres WAL'ı yedek deposuna gönderemiyor: RPO (15 dk) kaçıyor, `pg_wal` büyüyor.
- `deploy/compose.sh exec postgres pgbackrest check` hatayı söyler (erişim, anahtar, `stanza-create` yapılmamış).
- Depo anahtarı değiştiyse `.env` → `BACKUP_S3_*`, sonra `up -d postgres`. Düzelince bekleyen segmentler kendiliğinden gider.
- Disk de doluyorsa önce bunu çöz; `pg_wal`'dan dosya elle silinmez.

## WalArchiveUnchecked

P2. Arşiv durumu 30 dk'dır okunmuyor: `justbot-wal-status.timer` çalışmıyor ya da node-exporter dizini yanlış.
- `systemctl status justbot-wal-status.timer`, `journalctl -u justbot-wal-status --since -1h`.

## LogArchiveStale

P3. Günlük hata log arşivi 26 saattir çalışmadı (`justbot-log-archive.timer`, `loglar.md`). Hata satırları journald'da 30 gün durduğu için kayıp yok; o süre içinde düzeltin.
- `systemctl status justbot-log-archive.timer`, `journalctl -u justbot-log-archive --since -2d`.
- Kaçan gün elle: `python3 deploy/logs/archive_errors.py --day YYYY-MM-DD`.

## ScheduledJobStale

P2. Bir zamanlanmış işçi işi (etiket `name`) üç aralığı boyunca başarıyla bitmedi; etiketsizse hiçbir iş kaydı okunamıyor (işçi hiç başlamadı ya da veritabanı okunamıyor).
- `deploy/compose.sh ps worker`, `deploy/compose.sh logs --since 1h worker | grep scheduled_job_` (`scheduled_job_failed name=<iş>` hatanın türünü söyler).
- İşler tek seferlik kilitle koşar: kilit tutan işçi öldüyse kilit en geç 10 dk içinde düşer, asılı koşu sınırında (aralığın %90'ı, en az 15 dk) kesilir; elle silinmez. Hiçbir işçinin artık koşmadığı iş 7 gün sonra metriklerden kendiliğinden düşer.
- `conversation_retention` duruyorsa SEC-132 (90 gün) aşılabilir: düzelince ilk geçiş birikmişi parça parça siler.

## ScheduledJobBacklog

P2. Bir iş (etiket `name`) bir gündür her geçişte zaman bütçesini bitirip işi yarım bırakıyor: birikim erimiyor. `conversation_retention` ise SEC-132 (90 gün) aşılıyor demektir.
- `deploy/compose.sh logs --since 6h worker | grep scheduled_job_budget_spent` her geçişte ne kadar silindiğini söyler; sayı düşmüyorsa silme hızı yetmiyor.
- Veritabanı yükü (`pg_stat_activity`, kilit beklemeleri) ve yavaş sorgular incelenir; gerekirse geçici olarak işçi sayısı değil, bütçe (`retention.BUDGET`) bir sürümle artırılır.

## DiskFilling

P2. Bir disk %80'in üstünde.
- `df -h`, `docker system df` (silmeden yalnız bak). Büyüyen çoğu zaman `pgdata`, `objects` ya da Prometheus (30 gün tutulur).
- Veri silen Docker komutları yasak; eski yedekleri yedek politikasına göre temizle (#158).
