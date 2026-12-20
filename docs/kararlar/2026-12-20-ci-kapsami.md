# CI kapsamı: yalnız etkilenen işler, main'de yinelenen koşu yok

- **Tarih:** 2026-12-20
- **Durum:** kabul edildi
- **İlgili:** Spec 00 §7 (CON-002, CON-013), Spec 07 OPS-090, issue #143

## Bağlam

Depo özel; GitHub'ın ücretsiz planı ayda 2.000 Actions dakikası veriyor ve her işi tam dakikaya yuvarlıyor. Aralık ayında 20 günde yaklaşık 1.960 dakika harcandı ve CI durdu. Ölçüm (işlerin süreleri, GitHub API):

| Nereye | Dakika |
|---|---|
| Birleştirmeden sonra `main` koşuları | 871 |
| Backend testleri (PR ve main) | 1.011 |
| Sır taraması + kural kapısı (iki ayrı iş) | 286 |

Kullanıcı ödeme yapmak istemiyor, CI'ın çalışmasını istiyor.

## Karar

1. **Kapsam:** `scripts/ci_scope.py` değişen dosyalardan hangi işlerin gerektiğini çıkarır. Tabloda olmayan bir yol, CI'ın kendisi ya da okunamayan bir diff **bütün işleri** koşturur. Testlerin başka klasörlerden okuduğu dosyalar tablodadır; bir test backend testlerinin okuduklarını denetler.
2. **Her zaman koşanlar:** sır taraması, kural kapısı ve script testleri. Tek işte birleşti ve ilk sırada; kırmızıysa pahalı işler başlamaz.
3. **`main` yinelenmez:** birleşen dal `main`'in ucunu içeriyorsa, birleşme ağacı PR'da test edilen ağaçla birebir aynıdır. PR'ın son koşusu yeşilse `main` yalnız 2. maddedekileri koşar. Ağaç farklıysa, son koşu yeşil değilse ya da API'ye ulaşılamıyorsa etkilenen işler koşar.
4. **`main` koşuları birbirini iptal etmez:** her koşu yalnız kendi birleşmesini test ettiği için iptal edilen bir koşu değişikliği testsiz bırakırdı.
5. **Üst üste PR'lar `main`'e göre ölçülür:** tabanı sonradan `main`'e çevrilen bir PR yeni koşu başlatmaz.

## Alternatifler

- **Ücretli plan ya da harcama limiti:** kullanıcı istemedi.
- **Kendi makinemizde runner:** bellek yetmiyor (tam suite 40 dakika) ve OPS-092 almıyor.
- **`paths:` filtresi:** tüm akışı atlar, iş bazında ayıramaz ve kural kapısını da atlardı.
- **Üçüncü taraf yol filtresi eylemi:** yeni tedarik zinciri riski; gereken mantık kısa.
- **Taslak PR'da testleri atlamak:** taslağın "yeşil" koşusu 3. maddeyi yanıltırdı.

## Sonuçlar

- Aynı kurallar Aralık ayının koşularına geriye dönük uygulandığında CI 1.867 dakikadan 869 dakikaya iniyor (%53). PR gate (93 dakika) aynı kaldı.
- `main` kırmızıyken yeşil görünen bir sonraki koşu onu düzeltmiş sayılmaz; CON-013'ün "main kırmızıysa merge durur" kuralı bu yüzden daha da önemli.
- Yeni bir klasör, tabloya eklenene kadar bütün işleri koşturur.
- Sonraki aday: backend testlerini hızlandırmak (koşu başına ~11 dakika).
