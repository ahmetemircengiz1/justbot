# DOE tasarımı ve etki analizi (#137)

## Bağlam

Spec 06 §8, RAG yapılandırmasının altı faktörünü (A chunking, B arama, C reranker, D top_k, E Türkçe toleransı, F prompt) ölçmek istiyor. Gereksinimler:

- EVL-060: üretim yanıtları 2^(6−2) çözünürlük IV kesirli faktöriyelde ölçülür (16 koşu, E = ABC, F = BCD, 2 tekrar). Retrieval yanıtları 2^6 tam faktöriyelde ölçülür (64 koşu).
- EVL-062: analiz ana etkiler, etkileşimler, ANOVA, yarı-normal grafik ve Pareto grafiğinden oluşur.

Canlı koşular kullanıcı onayı ve golden set (#132) bekliyor. Tasarımı ve analizi o koşulardan önce hazır ve doğrulanmış tutmak gerekiyor.

## Karar

1. **Kod `eval/doe.py` içinde, bağımlılık eklenmiyor.**
   - ±1 sütunları üzerinde aritmetik tam.
   - F ve t kuyrukları regularize eksik beta fonksiyonuyla hesaplanıyor (Numerical Recipes 6.4).
   - Gerekçe: scipy henüz projede yok ve eklenmesi kullanıcı onayı istiyor (#138).
   - Doğrulama: kritik değerler tablo değerleriyle karşılaştırıldı. F(1,16) için 4.494'ün kuyruğu 0.05, t(16) için 0.975 kantili 2.1199 (`test_distribution_tails`).
2. **Karışma yapısı üreteçlerden hesaplanıyor, elle yazılmıyor.**
   - Tanım bağıntısı I = ABCE = ADEF = BCDF, çözünürlük 4.
   - 15 tahmin edilebilir sütun var. Her biri en kısa kelimesiyle adlandırılıyor, takma adlarıyla birlikte raporlanıyor (ör. `AE = BC = DF`).
   - Tam faktöriyelde her zincir tek kelime (üç harfe kadar 41 terim).
3. **Hata terimi:**
   - Tekrarlı tasarımda saf hata tekrarlardan alınıyor ve ANOVA'da F testi yapılıyor (α = 0.05).
   - Tekrarsız tasarımda (ör. retrieval tam faktöriyeli) Lenth yöntemi kullanılıyor: PSE ve %5 hata payı (ME), serbestlik derecesi m/3.
4. **Eksik veriyle analiz yapılmıyor.** Aşağıdaki durumlarda `DoeError` veriliyor ve satır sessizce atlanmıyor:
   - Tasarımda olmayan bir koşu.
   - Sonlu olmayan bir yanıt.
   - Yanıtı eksik bir koşu.
   - Koşular arasında farklı tekrar sayısı.
5. **Koşucuya bağlantı:** `python -m eval.doe configs BASE.yaml OUT/` her koşu için bir koşucu yapılandırması (`run-NN.yaml`) yazıyor. Faktör seviyeleri `parameters` altına konuyor, `doe_run` numarasıyla birlikte. Parametreleri sistem fabrikası okuyacak (boru hattı adaptörü, #129'un ikinci parçası).
6. **Grafikler** koşucu raporuyla aynı biçimde elle yazılmış SVG:
   - Pareto grafiğinde |etki| büyükten küçüğe sıralanıyor; tekrarsız tasarımda ME çizgisi gösteriliyor.
   - Ana etki grafiğinde her faktör için ortak y ölçeğinde bir panel var. Etkileşim grafiği her anlamlı iki faktörlü zincir için ayrı çiziliyor; paralel çizgiler etkileşim olmadığını gösteriyor. Hepsi `report.md`'den bağlanıyor.
   - Yarı-normal grafikte yalnız anlamlı işaretlenen etkiler adlandırılıyor. Hiçbiri işaretli değilse en büyük 5 etki adlandırılıyor. Küçük etkiler doğru üzerinde üst üste biniyor, adları okunmuyordu (render edilip bakıldı).

## Alternatifler

- **scipy/statsmodels ile ANOVA:** standart bir yol, ancak bağımlılık ekliyor. Bu iş için gereken tek parça iki dağılım kuyruğu. Reddedildi; LP (#138) için scipy onaylanırsa kuyruklar ona taşınabilir.
- **Karışma tablosunu elle yazmak:** üreteç değişirse sessizce yanlış kalır. Reddedildi.
- **Tekrarsız tasarımda yüksek mertebeli etkileşimleri hata olarak havuzlamak:** hangi terimlerin havuza gireceği seçimi sonuca bakarak yapılmaya açık. Lenth yöntemi bu seçimi gerektirmiyor.

## Sonuçlar

- `python -m eval.doe design|aliases|configs|analyze` komutları.
- Testler: `eval/tests/test_doe.py` ve `eval/tests/test_property_doe.py`. Kapsanan konular:
  - dengelilik ve diklik;
  - tanım bağıntısı;
  - bilinen etkilerin tam geri bulunması;
  - kareler toplamı ayrışması (property test);
  - Lenth yöntemi;
  - hatalı girdinin reddi.
- Açık: canlı DOE koşuları (kullanıcı onayı ve #132), yanıt yüzeyi yorumu (EVL-062, sonuçlar gelince) ve kilitli sette doğrulama koşusu.

## Ek inceleme 1 (code review medium, 7 bulgu)

1. **Tekrarlar birebir aynıysa** saf hata 0 oluyordu ve sıfır etkiler dahil her etki "anlamlı" çıkıyordu. Retrieval metrikleri deterministik olduğu için bu her seferinde olurdu.
   - Artık hata 0 iken SS'i 0 olan etki p = 1, F = 0 alıyor; SS'i olan etki F = ∞, p = 0 alıyor.
   - Yuvarlama artığı (ölçeğin 1e-12'si altı) 0 sayılıyor. Son bitte farklı iki tekrar da "aynı" kabul ediliyor.
2. **Lenth PSE = 0 olduğunda** (etkilerin çoğu tam 0) hiçbir etki işaretlenmiyordu. Artık 0 olmayan her etki öne çıkıyor.
3. **`aliases --full`** kesirli tasarımın tanım bağıntısını yazıyordu. Artık "tanım bağıntısı yok" yazıyor.
4. **Tekrarlı tam faktöriyelde** 4–6 faktörlü 22 sütun ANOVA'dan düşüyordu ve SS toplamı tutmuyordu.
   - Zincirler artık her kelimeyi kapsıyor: n koşuda n − 1 karşıtlık.
   - Tam faktöriyelde 63 terim var; Lenth'in serbestlik derecesi de 63/3.
5. **`parameters`** eşleme değilse ham TypeError atılıyordu. Artık DoeError veriliyor.
6. **UTF-8 olmayan CSV** (Excel cp1254) traceback veriyordu. Artık DoeError veriliyor, property testi de yalnız DoeError kabul ediyor.
7. **`configs` dolu bir klasöre** yazınca eski tasarımın `run-17…64` dosyaları kalıyordu. Artık boş olmayan klasör reddediliyor.

Mutasyon: üç tur, 52 mutant. Biri eşdeğer olduğu için hayatta kaldı (`sign >= 0`; işaret hiçbir zaman 0 değil). Geri kalanların hepsi öldürüldü. Lenth için bağımsız hesaplanmış PSE/ME değerleriyle, α için 0.05 < p < 0.5 aralığında bir etki içeren veriyle test eklendi.

## Ek inceleme 2 (code review medium, 2 bulgu)

1. **EVL-062'nin ana etki ve etkileşim grafikleri** üretilmiyordu; yardımcı fonksiyonlar yalnız testlerden çağrılıyordu.
   - `analyze` artık `main_effects.svg` dosyasını yazıyor. Her anlamlı iki faktörlü zincir için ayrıca `interaction_XY.svg` yazıyor.
   - Grafikler render edilip gözle kontrol edildi: BD etkileşimi kesişen çizgiler olarak görünüyor.
   - Seviye eşleşmesi asimetrik hücrelerle test edildi.
2. **CHANGES satırı** başlığın üstündeki açıklama paragrafına girmişti; ekleme betiği açıklamadaki `` `## Yayımlanmamış` `` metnini başlık sanmıştı. Satır başlığın altına taşındı.

Mutasyon: 6 yeni mutant var, hepsi öldürüldü. Eksen değiş tokuşu mutantı ilk denemede yaşadı; simetrik BD verisi onu ayırt etmiyordu, asimetrik hücreli testle öldürüldü.
