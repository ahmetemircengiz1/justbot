# Redis kaybı

**Seviye:** P2. Redis kalıcı veri tutmaz (OPS-053): limit sayaçları, kuyruk iletileri, token defteri, kısa önbellekler.

## Ne olur

- Limitler kapalı başarısız (SEC-065): Redis yokken yeni sohbet açılmaz, istekler 503 döner. Bu doğru davranış; limitsiz çalıştırmak yasak.
- Kuyruk iletileri kaybolur; işlerin kaynağı Postgres'teki `jobs` tablosu. Worker'ın kurtarma döngüsü bekleyen işleri kendiliğinden yeniden kuyruğa alır (`JOB_RECOVERY_INTERVAL_SECONDS`).
- **Token defteri sıfırlanır:** içinde bulunulan gün/ayın harcanan bütçesi sıfırdan sayılır. Gerçek kullanım Postgres'te kalır (`usage_daily`, panel → Gösterge → "Bot bazında kullanım ve maliyet").

## Adımlar

1. `deploy/compose.sh ps redis`, `deploy/compose.sh logs --since 30m redis` (bellek sınırı? OOM?).
2. `deploy/compose.sh up -d redis`; sağlıklı olunca api ve worker kendiliğinden bağlanır (gerekirse `deploy/compose.sh restart api worker`).
3. `GET /health/deep` yeşil mi; yeni sohbet açılıyor mu?
4. Defter sıfırlandığı için ay sonuna kadar bütçe fazla harcanabilir: panelin kullanım raporunda o ayın toplamına bak; sınırın yakınındaki kurumlarda aylık bütçeyi o ay için geçici olarak düşür (`PUT /platform/api/institutions/{kurum}/budget`, `maliyet-patlamasi.md`); ay dönünce eski değere getir.

## Sonra

- OOM ise Redis `mem_limit` ve `maxmemory` ayarı; olay kaydı.
