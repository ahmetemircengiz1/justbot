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
2. **Taban: bir mandal (ratchet).** `eval/baselines/ci.json` depoda duruyor. PR, ölçülen ağacın üzerine kurulduğu taban commit'inin (birleştirme commit'inin ilk ebeveyni, `HEAD^1`) dosyasıyla karşılaştırılıyor; `main`'e push ise bir önceki `main`'le. Taban dalın şimdiki ucu kullanılmıyor, çünkü yeniden koşulan bir iş onu ilerlemiş görebilir. PR'ın işlediği taban dosyası **beklenen taban** olmalı (`--committed`): her metrikte taban değeriyle bu koşunun büyüğü. Bir karar kaydı düşüşü kabul ediyorsa bu koşunun değeri. Kapı dosyayı yazabiliyor (`--write-expected`). Böylece küçük kalite düşüşleri birikmiyor: her PR, son kabul edilen değişiklikten bu yana ulaşılan en iyi değere karşı ölçülüyor. Taban hareket ettiğinde değişiklik diff'te görünür.
3. **Kapı (`scripts/eval_regression.py`).** Şunlar CI'ı kırmızı yapar:
   - kalitede 0,02'den büyük düşüş;
   - güvenlikte herhangi bir düşüş;
   - tabanda olup bu koşuda olmayan metrik.

   Yeni metrik not edilir. Taban dalda taban dosyası yoksa kapı bunu açıkça yazıp geçer; sessizce geçmez.

   **Kabul edilen düşüş.** Bilinçli bir düşüş ya da metrik kaldırma (kategori adının değişmesi gibi) mümkün olmalı: sete kaçan yeni saldırılar eklemek ya da yanlış pozitifleri azaltan bir muhafız ödünleşimi. Bunun tek yolu bir karar kaydı (EVL-020: eşik karar kaydı olmadan gevşetilmez). PR'ın eklediği ya da değiştirdiği bir `docs/kararlar/*.md` dosyası metriği ``Kabul edilen düşüş: `<metrik>` `` satırında adlandırırsa düşüş hata değil, not olur. Sayım esastır: metrik, kayıtlardaki kabul satırlarında PR'ın ayrıldığı noktadakinden daha çok anılıyorsa kabul edilmiş olur. Eski bir kabulü yeniden yazmak, kaydı taşımak ya da adını değiştirmek sayıyı değiştirmez ve yeni bir düşüşü kabul etmez. Aynı metriğin ikinci, yeni bir kabulü ise sayılır.

   **Kapının kendisi.** Kapı script'i PR gövdesi kapısı gibi taban dalın kopyasından koşar. Taban dalda yoksa `main`'in kopyası koşar; PR'ın kendi kopyası yalnız `main`'de kapı henüz yokken (bu PR) koşar. Böylece kurallar ve karşılaştırılan sayılar PR'ın kendisinin değildir. Ölçüm (`eval/ci.py`) ve iş adımı (`ci.yml`) ise PR'ın içindedir: onları değiştiren PR her kod gibi gözden geçirmeden geçer. Kapı bu ikisine karşı bir güvence değildir.
4. **CI.** Postgres'i olan backend işinde, pytest'ten sonra koşuyor. Sıra dosyası yazılmamışsa ölçüm hata verip kapıyı kırmızı yapar. Özet tablo iş özetine yazılıyor.
5. **Yerelde taban güncelleme:**
   ```bash
   cd backend && JUSTBOT_EVAL_CI_RANKS=<ranks.json> python -m pytest -q tests/test_eval_ci_retrieval.py
   cd .. && PYTHONPATH=backend python -m eval.ci --retrieval <ranks.json> --out <out.json>
   python scripts/eval_regression.py --current <out.json> --base-ref origin/main --write-expected eval/baselines/ci.json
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
- **Tekrarlanabilirlik:** iki rastgelelik kaynağı kapatıldı.
  - Eşitlikler parça kimliğiyle bozuluyor: RRF'de ve metin kollarında zaten öyleydi, vektör kolunun dış sıralamasına da eklendi (`retrieval.py`; indeksin hizmet ettiği iç sıralama yalnız mesafe kalır). Ölçüm testi parça kimliklerini pasaj anahtarından türetiyor (`uuid5`).
  - HNSW grafiği yaklaşık ve şekli önceki testlerin eklediği parçalara bağlı. Ölçüm, indeks taraması kapalı bir bağlantıyla (`enable_indexscan=off`) tam vektör araması yapıyor.

  Doğrulama (CONFIRMED, `cmp`): test tek başına koşunca ve diğer retrieval testlerinden sonra koşunca (41 test) sıra dosyaları bayt bayt aynı ve ilk tabana eşit.
- **Taban dalda taban yoksa** (bu PR'dan önce kesilmiş bir dal) karşılaştırma `main`'in tabanıyla yapılır (`--fallback-ref origin/main`).
- **Backend işi:** zaman aşımı 20 dakikadan 25 dakikaya çıktı ve iş tam geçmişle (`fetch-depth: 0`) çekiliyor.

## Ek inceleme 1

`/code-review medium`, 2 önemli ve 2 küçük bulgu:
1. **Hiçbir güvenlik düşüşü merge edilemiyordu.** Sete yeni, kaçan saldırılar eklemek de buna dahil. Düzeltme: karar kaydıyla kabul edilen düşüş (yukarıda).
2. **Rastgele parça kimlikleri eşitlikleri koşudan koşuya değiştirebiliyordu**, bu da taban eşitliğini rastgele kırabilirdi. Düzeltme: sabit kimlikler (`uuid5`).
3. **"PR kapıyı gevşetemez" ifadesi fazlaydı.** Düzeltme: sınır yukarıda açıkça yazıldı.
4. **Kapı her `git show` hatasında PR'ın kopyasına düşüyordu.** Düzeltme: önce taban dalın, sonra `main`'in kopyası; PR'ın kopyası yalnız `main`'de kapı yokken.

## Ek inceleme 2

`/code-review medium`, 3 önemli bulgu:
1. **Eski bir kaydı düzenlemek, içindeki kabul satırını yeniden geçerli kılıyordu.** Düzeltme: yalnız eklenen satırlar sayılıyor (`git diff -U0`).
2. **HNSW grafiği test sırasına bağlıydı.** Düzeltme: tam arama.
3. **Tabanı olmayan bir taban dal karşılaştırmayı atlıyordu.** Düzeltme: `main`'e geri düşme.

## Ek inceleme 3

`/code-review medium`, 4 önemli bulgu:
1. **Ölçüm havuzu tek bağlantılıydı**, oysa arama iki kolu eşzamanlı koşuyor. Zaman aşımında vektör kolu sessizce düşebilirdi. Düzeltme: iki bağlantı; bayrak varsa test kırılıyor.
2. **Kaybolan bir metrik hiçbir şekilde kabul edilemiyordu.** Düzeltme: karar kaydı kaybolmayı da kabul ediyor.
3. **Küçük kalite düşüşleri PR'dan PR'a birikebiliyordu.** Düzeltme: mandal taban.
4. **Türkçe harf ya da boşluk içeren kayıt adları okunmuyordu**, çünkü git yolu tırnaklıyordu. Düzeltme: `core.quotePath=false` ve sondaki sekmenin atılması.

## Ek inceleme 4

`/code-review medium`, 1 önemli bulgu: eski bir kabul satırını yeniden yazmak, diff'te "eklenen satır" olarak görünüp yeni düşüşü kabul ediyordu. Düzeltme: satır yerine anma sayısı karşılaştırılıyor (`git grep`, ayrılma noktası ve HEAD).

## Ek inceleme 5

`/code-review medium`, 2 önemli bulgu:
1. **Vektör kolunda eşit mesafeler kimlikle sıralanmıyordu**, bu yüzden yığın sırası teste göre değişebiliyordu. Düzeltme: dış sıralamaya `id` eklendi. Test eşitliği kuruyor; düzeltme geri alınınca test kırılıyor (CONFIRMED).
2. **PR'da taban, taban dalın şimdiki ucundan okunuyordu.** Düzeltme: birleştirme commit'inin ilk ebeveyni.

## Ek inceleme 6

`/code-review medium`, 1 küçük bulgu: aynı satırda bir metriği tekrarlamak sayıyı artırıyordu. Düzeltme: bir satırda her metrik bir kez sayılıyor.

## Push sırasında bulunan hata

Kapı testleri geçici depolarda `git` çalıştırıyor. Pre-push kancası `GIT_DIR`, `GIT_INDEX_FILE` gibi değişkenleri dışa aktardığı için bu çağrılar gerçek depoya gitti:
- paylaşılan `.git/config` içinde `core.bare = true` ve sahte bir `user` bölümü oluştu;
- worktree index'i geçici deponun dosyalarıyla doldu.

Commit, dal ya da çalışma ağacı dosyası etkilenmedi. Diğer worktree'ler temiz kaldı.

**Onarım:**
- `core.bare = false`;
- `user` bölümü silindi;
- `git reset` (index HEAD'e).

**Düzeltme:** testlerde her `GIT_*` değişkenini silen bir autouse fixture.

**Doğrulama:** değişkenler geçici bir sahte depoya yöneltildi. Testler geçti, sahte deponun config'i ve durumu değişmedi.
