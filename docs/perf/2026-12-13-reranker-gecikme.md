# Reranker gecikmesi (RAG-041: 400 ms bütçe)

- **Durum:** OPEN — ölçülmedi.
- **İlgili:** issue #62, karar kaydı `docs/kararlar/2026-12-13-reranker.md`

## Ne ölçülecek

- 20 aday (soru + bağlam başlığı + chunk metni, chunk başına ~300–600 token, 512 token kesmeli). Konteyner sınırları: `RERANKER_THREADS=2`, `cpus: 2.0`. p50, p95 ve p99 gecikme.
- Aynı ölçüm `RERANKER_THREADS=4` ile de yapılacak.
- Eşzamanlı iki istekte ikincinin `busy` (503) oranı.

## Nasıl

```bash
# .env: RERANKER_SECRET=<32+ rastgele karakter>, RERANKER_URL=http://reranker:8800
docker compose --profile rerank build reranker     # resmî ağırlıkları indirir (~2,3 GB), dönüştürür, doğrular
docker compose --profile rerank up -d reranker
# ölçüm betiği: loadtest/ altında (#62 sonrası), sonuç bu dosyaya komut + çıktıyla
```

## Beklenti (doğrulanmadı)

568M parametreli bir cross-encoder'ın int8 hâli CPU'da 20 çifti 400 ms'de bitirmeyebilir. Bitirmezse bütçe aşılır ve füzyon sırası kullanılır (`rerank_skipped`), yani cevap yine gelir. Ölçüm sonucu karar seçeneklerini belirleyecek:

- aday sayısını 20'den azaltmak;
- `max_tokens` değerini 256'ya düşürmek;
- iş parçacığı sayısını artırmak;
- daha küçük bir model kullanmak (yeni karar kaydı).
