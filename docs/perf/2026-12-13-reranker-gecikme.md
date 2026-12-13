# Reranker gecikmesi (RAG-041: 400 ms bütçe)

- **Durum:** ÖLÇÜLDÜ, 2026-12-13. Bütçe tutmuyor. **Karar (kullanıcı, 2026-12-13): seçenek 3**, canlıda varsayılan kapalı; yalnız deneylerde açılır.
- **İlgili:** issue #62, karar kaydı `docs/kararlar/2026-12-13-reranker.md`

## Ortam

- Dizüstü bilgisayar: Windows 11, 10 mantıksal çekirdek, 15,3 GB RAM. Docker Desktop (WSL2) 12 GB ve 8 çekirdek ile çalıştı.
- İmaj `justbot-reranker:dev`: BAAI/bge-reranker-v2-m3 (568M), ONNX dinamik int8, CPU.
- Dönüşüm denetimi: int8 ile fp32 skorları arasındaki en büyük fark 0,00185 (sınır 0,05). Türkçe ve İngilizce çiftlerde sıralama korundu.
- Konteyner sınırları: `--memory 1536m`, salt okunur kök. Port yalnız 127.0.0.1'e açıldı, sır rastgele üretildi.

## Komut

```bash
docker compose --profile rerank build reranker
# her satır için: docker run ... -e RERANKER_THREADS=<t> --cpus <c> -p 127.0.0.1:18800:8800 justbot-reranker:dev
BENCH_WORDS=<w> RERANKER_SECRET=... python loadtest/rerank_bench.py http://127.0.0.1:18800 <runs> <passages>
```

Parçalar Türkçe yönetmelik cümleleri ve bir bağlam başlığından oluşuyor. ~250 kelime yaklaşık 400–500 token (512 sınırı), ~120 kelime yaklaşık 200 token. Soru Türkçe. 3 ısınma çağrısından sonra ölçüldü.

## Sonuç

| İş parçacığı / CPU | Aday | Kelime | Ölçüm | p50 | p95 |
|---|---|---|---|---|---|
| 2 / 2,0 | 20 | ~250 | 30 | 22 640 ms | 23 866 ms |
| 4 / 4,0 | 20 | ~250 | 3 | 16 020 ms | 16 103 ms |
| 8 / 8,0 | 20 | ~250 | 3 | 12 305 ms | 12 363 ms |
| 4 / 4,0 | 20 | ~120 | 3 | 7 486 ms | 7 490 ms |
| 4 / 4,0 | 10 | ~120 | 3 | 3 872 ms | 4 143 ms |
| 4 / 4,0 | 1 | ~250 | 10 | 824 ms | 863 ms |
| 4 / 4,0 | 1 | ~120 | 10 | 373 ms | 416 ms |

- Aynı anda iki çağrı yapıldığında ikincisi her seferinde 503 `busy` aldı (10/10). Kuyruk yok; tasarım böyle.
- Bellek kullanımı ~1,0 GB, 1,5 GB sınırının içinde.

## Değerlendirme

568M parametreli cross-encoder CPU'da tek bir kısa çifti ancak ~370 ms'de puanlıyor. 20 adayı 400 ms'de puanlamak bu donanımda mümkün değil; en iyi ayar bile (8 çekirdek) bütçenin 30 katı. Bu hâliyle her istekte bütçe aşılır ve sistem füzyon sırasıyla devam eder (`rerank_skipped`), yani reranker yalnız CPU harcar. Seçenekler:

1. **Daha küçük çok dilli bir cross-encoder** (ör. ~118M parametreli bir MiniLM). Lisansı uygun olmalı ve Türkçe kalitesi J setinde ölçülmeli. Yeni karar kaydı gerekir.
2. **Bütçeyi ve aday sayısını değiştirmek** (ör. 10 aday, ~2 s). Cevap süresi uzar.
3. **Reranker varsayılan olarak kapalı.** Yalnız deneylerde (RAG-042, DOE faktörü) bütçesiz açılır ve katkısı ölçülür. Canlıda GPU ya da ayrı makine gelince yeniden açılır (Spec 01 ölçekleme adımı 4).
