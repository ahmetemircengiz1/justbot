# Argon2id parametreleri (SEC-042)

**Hipotez:** t=3, m=64 MiB, p=1, tek vCPU'lu API konteynerinde p95 ≤ 500 ms tutar. Bu, kaba kuvvet maliyeti ile giriş gecikmesi arasında makul bir denge.

**Ortam:** dev yığını API konteyneri: `justbot-backend:dev`, Python 3.12.16, x86_64. Sınırlar: `cpus: 1.0`, bellek 768 MiB (Windows 11 + Docker Desktop, WSL2). Hedef sunucu henüz belli değil (OPEN-1).

**Komut:**
```
docker compose exec -T api python - < scripts/measure_argon2.py
```

**Çıktı (n=25):**
```
t=2 m_kib=19456 p=1 n=25 p50=19ms p95=25ms p99=37ms
t=2 m_kib=47104 p=1 n=25 p50=86ms p95=94ms p99=112ms
t=3 m_kib=65536 p=1 n=25 p50=164ms p95=286ms p99=373ms
t=2 m_kib=65536 p=1 n=25 p50=123ms p95=143ms p99=147ms
t=4 m_kib=65536 p=1 n=25 p50=192ms p95=286ms p99=412ms
t=3 m_kib=131072 p=1 n=25 p50=335ms p95=385ms p99=441ms
```

**Sonuç:** dev ortamında **CONFIRMED**: t=3, m=64 MiB, p=1 için p95 286 ms. Varsayılanlar `config.py`'de bu değerler.
- `argon2_max_concurrency = 2`: tek vCPU'da daha yüksek eşzamanlılık throughput'u artırmıyor, yalnız belleği ve kuyruk gecikmesini büyütüyor. Bellek tavanı 2 × 64 MiB = 128 MiB.
- Hedef donanım için sonuç **OPEN**: barındırma kararından (OPEN-1) sonra aynı komut hedef sunucuda koşulacak; parametreler gerekirse yükseltilecek. Mevcut hash'ler `needs_rehash` ile girişte yeni parametrelere taşınıyor.
