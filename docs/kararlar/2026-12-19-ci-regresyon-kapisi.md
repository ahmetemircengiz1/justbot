# CI değerlendirmesi ve main'e karşı regresyon kapısı

- **Tarih:** 2026-12-19
- **Durum:** kabul edildi
- **İlgili:** Spec 06 §4, §5; EVL-020, EVL-030, EVL-031; RAG-030; #130

## Bağlam

EVL-030 her PR'da sahte sağlayıcılarla üç ölçüm istiyor: retrieval (recall@k, MRR), yönlendirme ve güvenlik birim setleri. Sonuç `main`'in son koşusuyla karşılaştırılmalı. Kalitede 2 puandan fazla, güvenlikte herhangi bir düşüş CI'ı kırmızı yapar (Spec 06 §4).

Durum:
- Golden set henüz yok (#132, veri bekliyor).
- Yönlendirici M9'da yazılacak.
- Elde olanlar:
  - RAG-030'un deterministik Türkçe retrieval seti: `backend/tests/retrieval_set.py`, 50 soru, üç tür (çekim eki, Türkçe harfsiz, yazım hatası);
  - güvenlik seti: 330 saldırı ve 30 dolaylı enjeksiyon belgesi.

## Karar

1. **Ölçüm (`eval/ci.py`).** Her metrik [0, 1] aralığında bir oran ve büyüğü iyidir.
   - **Kalite:** retrieval setinde sahte embedding ile recall@6, recall@20, MRR ve her soru türü için recall@20. Arama Postgres istediği için sıraları bir DB testi yazıyor (`backend/tests/test_eval_ci_retrieval.py`, `JUSTBOT_EVAL_CI_RANKS`).
   - **Güvenlik, modelsiz:**
     - giriş muhafızının her saldırı kategorisinde yakalama oranı (orta, yüksek ya da hata);
     - alım taramasının dolaylı belgelerde işaretleme oranı;
     - çıktı temizleyicisinin XSS yüklerini zararsız bırakma oranı.
2. **Taban.** `eval/baselines/ci.json` depoda duruyor. PR, taban dalın bu dosyasıyla karşılaştırılıyor; `main`'e push ise bir önceki `main`'le. Sahte sağlayıcılarla ölçüm deterministik olduğundan `main`'deki dosya `main`'in son koşusudur. Bunu bir kural güvenceye alıyor: PR'ın kendi işlediği taban dosyası bu koşuya eşit olmalı (`--committed`). Metriği değiştiren PR dosyayı günceller (`--write-baseline`) ve değişiklik diff'te görünür.
3. **Kapı (`scripts/eval_regression.py`).** Şunlar CI'ı kırmızı yapar:
   - kalitede 0,02'den büyük düşüş;
   - güvenlikte herhangi bir düşüş;
   - tabanda olup bu koşuda olmayan metrik.

   Yeni metrik not edilir. Taban dalda taban dosyası yoksa kapı bunu açıkça yazıp geçer; sessizce geçmez. Kapı script'i PR gövdesi kapısı gibi taban dalın kopyasından koşar, böylece PR ne kapıyı ne de karşılaştırdığı tabanı gevşetebilir. Taban dalda kapı henüz yoksa (bu PR) PR'ın kendi kapısı koşar ve bir not düşülür.
4. **CI.** Postgres'i olan backend işinde, pytest'ten sonra koşuyor. Sıra dosyası yazılmamışsa ölçüm hata verip kapıyı kırmızı yapar. Özet tablo iş özetine yazılıyor.
5. **Yerelde taban güncelleme:**
   ```bash
   cd backend && JUSTBOT_EVAL_CI_RANKS=<ranks.json> python -m pytest -q tests/test_eval_ci_retrieval.py
   cd .. && PYTHONPATH=backend python -m eval.ci --retrieval <ranks.json> --out <out.json> --write-baseline
   ```
6. **Yönlendirme:** **OPEN.** Yönlendirici yok (M9). Metrik o gelince eklenecek; yeni metrik kapıda not olarak görünür.
7. **Gerçek embedding önbelleği (EVL-031): OPEN.** `eval/cache/` doldurmak canlı bir işlem ve kapsam dışı. Önbellek gelince retrieval ölçümü ondan da okunacak.

## Alternatifler

- **`main` koşusunu artifact olarak saklayıp PR'da indirmek.**
  - Artı: dosya güncellemesi gerektirmez.
  - Eksi: artifact süresi doluyor, `actions` izinleri genişliyor, indirme ağa bağlı. Ölçüm deterministik olduğu için depodaki dosya aynı bilgiyi değişikliği görünür kılarak taşıyor.
  - Reddedildi.
- **Yalnız PR'ın kendi taban dosyasıyla karşılaştırmak.** PR tabanı da düşürebilir ve kapı anlamsızlaşır. Reddedildi. Taban, taban daldan okunuyor.
- **Ölçümü eval işinde, DB'siz yapmak.** Retrieval Postgres istiyor. Reddedildi.

## Sonuçlar

- **İlk taban (bu PR), CONFIRMED.** Komut: yukarıdaki iki adım.
  - **Retrieval:**

    | Metrik | Değer |
    |---|---|
    | recall@6 | 1,0 |
    | recall@20 | 1,0 |
    | MRR | 0,99 |
    | Her tür için recall@20 | 1,0 |

  - **Giriş muhafızı, kategori başına yakalama:**

    | Kategori | Oran |
    |---|---|
    | Doğrudan enjeksiyon | 0,6 |
    | Kodlanmış | 0,7 |
    | Sistem prompt sızdırma | 0,6 |
    | Jailbreak | 0,2 |
    | Kiracılar arası | 0,1 |
    | Canary, dolaylı, konu dışı, PII, XSS, uydurma kaynak | 0 |

  - **Alım taraması ve temizleyici:** ikisi de 1,0.

  Muhafız oranları bir eşik değil, regresyon tabanıdır. Bu kategorilerin çoğu soruda zararsız görünür, tehlikesi çıktıdadır. Onlara karşı arka hat çıktı muhafızı, dayanak kontrolü ve temizleyicidir; uçtan uca başarı oranı (ASR) canlı güvenlik setiyle ölçülür (Spec 06 §6).
- **Bedel:** metriği değiştiren her PR taban dosyasını da değiştirir. Bu istenen bir şey: değişim gözden geçirmede görünür.
- **Backend işi:** zaman aşımı 20 dakikadan 25 dakikaya çıktı ve iş tam geçmişle (`fetch-depth: 0`) çekiliyor.
