# Arka plan iş kuyruğu: arq yerine taskiq

- **Tarih:** 2026-12-07
- **Durum:** kabul edildi
- **İlgili:** Spec 01 §1 (teknoloji tablosu, [D] karar), ARC-011, issue #4

## Bağlam
Spec 01 arka plan işleri için `arq`'ı **[D]** (Claude'a devredilmiş) olarak seçmiş ve "kodlamada bakım durumu yeniden doğrulanır; yedek aday `taskiq`" notunu düşmüştü. Worker ilk kez issue #4'te kuruluyor.

Doğrulama (2026-12-07):
- `arq`'ın PyPI sayfası ve README'si projenin **yalnız bakım modunda** olduğunu söylüyor (GitHub issue #510).
- `taskiq` aktif olarak sürüm çıkarıyor: 0.12.2 (2026-04), 0.12.3 ve 0.12.4 (2026-05); Python 3.10–3.14 destekli. Redis broker'ı `taskiq-redis` eklentisi.

## Karar
Worker `taskiq` + `taskiq-redis` (Redis broker) ile yazılır. Görevler `backend/app/workers/` altında; worker süreci `taskiq worker app.workers.broker:broker`. İş durumu yine `jobs` tablosundan izlenir (ARC-011); kuyruk durum kaynağı değildir.

## Alternatifler
- **arq:** API'si basit ve async, ama yalnız bakım modunda. Yeni özellik ve uzun vadeli güvenlik düzeltmesi belirsiz; ürünleşecek bir platform için risk.
- **Celery:** olgun, ama async-native değil. Async-first kuralıyla (CON-022) sürtünme çıkarır, ağır.
- **RQ / Dramatiq:** senkron çekirdek; aynı sürtünme.
- **Kendi Redis Streams kuyruğumuz:** tam kontrol sağlar, ama yeniden deneme, zamanlama ve görünürlüğü yeniden yazmak gerekir; bakım yükü bize kalır.

## Sonuçlar
- Spec 01'in teknoloji tablosu ve bileşen diyagramı `taskiq` olarak güncellendi.
- Bağımlılıklar `==` ile sabit. Taskiq'in kendi CLI'ı olay döngüsünü kurduğu için app kodunda `asyncio.run` gerekmez.
- Görevler idempotent yazılır: taskiq varsayılan olarak "en az bir kez" teslim eder; aynı iş iki kez çalışabilir.
- Gelecekte taskiq de bakım moduna girerse bu kayıt yerine yenisi yazılır; görev gövdeleri broker'dan bağımsız tutulur (iş mantığı `services/`'te, görev yalnız ince kabuk).
