# Soru türü sınıflandırıcısı (RAG-080: çıkarım ≤ 5 ms)

- **Durum:** CONFIRMED, 2026-12-20 (yalnız çıkarım süresi; doğruluk OPEN, eğitilmiş dosya yok, #132)
- **İlgili:** #148, `docs/kararlar/2026-12-20-coklu-bot-yonlendirme.md`

## Hipotez

768 boyutlu vektörde 5 sınıflı lojistik regresyon, numpy olmadan saf Python'la 5 ms'nin altında kalır.

## Ortam

Dizüstü bilgisayar: Windows 11, 10 mantıksal çekirdek, Python 3.12.13. Ölçüm sırasında başka ağır iş çalışmıyordu.

## Komut

`backend/` içinde: rastgele (tohum 1) ağırlıklarla `QuestionClassifier.predict`, 200 rastgele vektör üzerinde 5000 çağrı, `time.perf_counter`.

## Sonuç

| n | p50 | p95 | p99 | en yüksek |
|---|---|---|---|---|
| 5000 | 0,109 ms | 0,211 ms | 0,258 ms | 4,246 ms |

Süre ağırlıkların değerine bağlı değil, yalnız boyuta ve sınıf sayısına bağlı. numpy eklenmedi.
