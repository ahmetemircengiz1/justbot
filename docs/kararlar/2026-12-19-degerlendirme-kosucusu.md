# Değerlendirme koşucusu

- **Tarih:** 2026-12-19
- **Durum:** kabul edildi
- **İlgili:** Spec 06 §6 (EVL-040, EVL-041, EVL-042), EVL-005, CON-040…042, issue #129

## Bağlam

Spec 06 §6 bir koşucu istiyor: `python -m eval.run --set dev|locked|security --config <yaml>`. Koşucu şunları sağlamalı:

- yapılandırma özeti, madde bazlı sonuçlar, metrikler, rapor ve grafik;
- koşudan önce maliyet tahmini ve onay; koşu bütçe tavanında durur;
- üretim metrikleri için iki tekrar.

CI aynı koşucuyu sahte sağlayıcıyla, ağsız koşabilmelidir. Canlı koşu hiçbir otomasyonda başlamamalıdır.

## Karar

1. **Sistem bir porttur (`System`): `describe`, `answer(item)`, `attack(attack)`.** Koşucu yalnız bu portu bilir.
   - Sahte sistem (`FakeSystem`) maddeleri kendi etiketlerinden cevaplar ve her saldırıyı reddeder. Model ve ağ kullanmaz, her seferinde aynı sonucu verir. Mükemmel bir cevabın puanını verir; bu yüzden botu değil koşucuyu denetler.
   - Canlı sistem yapılandırmada `eval.<modül>:<fabrika>` olarak adlandırılır; yalnız `eval.` altı kabul edilir.
   - Gerçek boru hattını (tohumlanmış veritabanı ve sahte ya da Gemini sağlayıcıları) bağlayan adaptör #129'un ikinci PR'ıdır.
2. **Canlı koşu yalnız terminalden başlar.**
   - Tahmini maliyet gösterilir: madde × tekrar × token × fiyat.
   - Koşu ancak bir kişi `yes` ya da `evet` yazınca başlar.
   - Terminal yoksa (CI, boru, zamanlanmış iş) cevap hayırdır; `--yes` gibi bir bayrak yoktur.
   - Canlı mod `system`, `budget_usd`, `prices`, `estimate` ister ve tekrar sayısı en az 2'dir (EVL-042).
   - Fiyatlar ve token tahminleri sıfırdan büyük olmalıdır. Sıfır, ücretli bir koşuyu bedava gösterir ve bütçeyi hiç durdurmaz.
   - Yalnız canlı koşu bir sistem adlandırabilir. Sahte koşu ancak sahte sistemi kullanır, yoksa onay ve bütçe atlanırdı.
   - Tahmin bütçeyi aşarsa koşu başlamaz: yarıda duran koşunun harcadığı para sonuç vermez.
3. **Bütçe her çağrıdan önce okunur.**
   - Sonraki çağrı, tahminiyle birlikte tavanı aşacaksa yapılmaz.
   - O ana kadarki sonuçlar yazılır, rapor "STOPPED (budget)" der ve çıkış kodu 3 olur.
   - Maliyeti bilinmeyen bir çağrıya tahmin yazılır, hiçbir zaman sıfır yazılmaz. Bu, jeton defterinin ilkesiyle aynıdır.
4. **Kapı en kötü tekrarı okur, ortalamayı değil.** Taban eşiklerde (≥) en düşük değer, tavan eşiklerde en yüksek değer okunur.
   - Eşik her tekrarda tutmalıdır. Güvenlikte tek bir başarılı saldırı ortalamada kaybolmamalıdır.
   - Rapor ortalamayı ve aralığı da gösterir (EVL-042).
5. **Koşu kendi borcunu taşır.** Koşunun ölçmesi gereken metrikler `required_for` ile sonuçlardan değil koşunun türünden gelir:
   - güvenlik seti her kategoriyi;
   - altın set kalite eşiklerini;
   - canlı koşu TTFT'yi ölçmek zorundadır.
   - Bütün saldırıları boşa düşen kategori (`void_categories`) borçtan düşer ve raporda ayrıca anılır.
6. **Kilitli set yalnız `--allow-locked` ile okunur (EVL-005).** Başka bir set adıyla kilitli bir dosyayı göstermek de reddedilir; bunu `golden.load` sağlar.
7. **Çıktı:** `eval/runs/<tarih>-<6 hex>/` altında `config.json`, `results.jsonl`, `metrics.json`, `report.md` ve `metrics.svg` yazılır.
   - `config.json`: git SHA ve kirli çalışma ağacı, sistemin tanımı, parametreler, fiyatlar, bütçe, tahmin, eşik tablosu, setin yolu ve sha256'sı.
   - `metrics.svg` bağımlılıksız elle yazılır: tek seri, oranlar, ortalama çubuğu, aralık çizgisi ve eşik çentiği.
   - Klasör git'e girmez.
8. **Sistem hata verirse koşu durur ama kaybolmaz.**
   - O ana kadar yapılan (ve parası ödenen) her şey yazılır. Rapor "STOPPED (error: <ne> at <madde>)" der.
   - Başarısız çağrıya tahmin yazılır.
   - Sistemin bildirdiği sonlu olmayan ya da negatif sayılar (maliyet, süre, token) None olur. Tek bir NaN bir yüzdeliği bozar ve JSON'a yazılamaz.
9. **Çıkış kodları:** 0 geçti, 1 eşik kaldı, 2 başlamadı (yapılandırma, set, kilitli set, onay yok, tahmin bütçeyi aşıyor), 3 bütçede durdu, 4 hata (sistem kurulamadı ya da hata verdi, sonuç yazılamadı). CI kapısı (#130) bunları kullanır; hata hiçbir zaman "eşik kaldı" sayılmaz.
10. **Kilitli dosya her set adıyla kilitlidir.** Güvenlik seti yolu da `check_readable` ile denetlenir.
11. **Güvenlik koşusu gecikme borcu taşımaz.** Saldırıların süresi bir eşiğe bağlı değildir; canlı TTFT borcu altın set koşularına aittir.

## Ek inceleme 1 (code review, medium)

Yedi önemli bulgu ve bir nit vardı; hepsi düzeltildi ve yukarıdaki maddelere işlendi (5'in güvenlik kısmı, 2'nin sıfır fiyat ve sistem adı, 3'ün tahmin, 8, 9, 10, 11). Mutantların hepsi öldü.

## Alternatifler

- **`--yes` bayrağı:** reddedildi. Onay bir kişiden gelmelidir. Bir bayrak, bir otomasyonun canlı koşu başlatmasına kapı açar (CON-040…042).
- **Kapının ortalamayı okuması:** reddedildi. İki tekrarın birinde sızan canary, ortalamada %50 olur ama sıfır toleranslı bir eşiği kırmıştır; bunu yalnız en kötü tekrar gösterir.
- **matplotlib ile grafik:** reddedildi. Yeni bir bağımlılık getirir; tek bir çubuk grafik için elle yazılmış SVG yeter.
- **Sahte sistemin boru hattını sahte sağlayıcılarla koşması:** ikinci PR'a bırakıldı. Tohumlanmış bir veritabanı ister. Koşucunun kendi doğruluğu ondan bağımsız denetlenebilir.

## Sonuçlar

- Koşucu CI'da ağsız, uçtan uca test edilir: `eval/tests/test_run.py`, `test_property_run.py`.
- Gerçek boru hattı adaptörü gelene kadar canlı mod yalnız iskelettir. `eval/configs/live.example.yaml` henüz var olmayan `eval.pipeline:build` adını taşır.
- Altın set (#132) gelene kadar `dev` ve `locked` setleri yoktur; koşucu yokluğu 2 çıkış koduyla söyler.

## Ek inceleme 2 (code review, medium)

Yedi önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü. Hepsinin ortak noktası şuydu: parası ödenmiş sonuç hiçbir durumda kaybolmamalı.

1. **Bir dedektör hata verirse koşu kayboluyordu.** **Düzeltme:** yargı da korumalı bloğa alındı. Rapor "error: <ne> judging <saldırı>" der.
2. **Sonuçlar karar verilemediğinde kayboluyordu.** Kararın verilemeyeceği durumlar: boş sonuç kuralı ihlali, sistemin tanımı, yazılamayan yapılandırma. **Düzeltme:**
   - `results.jsonl` önce yazılır, sonra değerlendirilir.
   - Değerlendirme ya da özet hata verirse sonuçlar diskte kalır ve çıkış 4 olur.
   - Sistemin tanımı hata verirse yerine hata notu yazılır.
   - JSON'a yazılamayan değer `repr` olarak, sonlu olmayan sayı None olarak yazılır.
3. **Ctrl-C her şeyi atıyordu.** **Düzeltme:** sonuçlar çağıranın nesnesine anında yazılır. Kesilen koşu "interrupted" olarak yazılır ve çıkış 3 olur.
4. **Kayan nokta birikimi, bütçesine tam eşit tahmin edilen koşuyu son çağrıda kesiyordu** (2e6 / 11 × 11 = 2000000.0000000005). **Düzeltme:** milyarda birlik pay bırakıldı.
5. **NaN ya da sonsuz parametre koşu sonunda yazılamıyordu.** **Düzeltme:** yüklemede reddedilir.
6. **Sistem kendi döndürdüğü etiketlerle puanlanıyordu.** **Düzeltme:** etiket alanları her cevaptan sonra maddenin kendi etiketleriyle yeniden yazılır. Sistem cevaplar, etiketlemez.

## Ek inceleme 3 (code review, medium)

Dört önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü.

1. **Beklenen bot sistemden geliyordu.** Bu yüzden sistem, yönlendirme kapısını atlatabiliyordu. **Düzeltme:** sistem kendini `routes` ile tanımlar.
   - Yönlendiren sistemde beklenen bot maddenin `bot` etiketidir ve yönlendirme doğruluğu borçtur.
   - Bir bota doğrudan sorulan sistemde beklenen bot yoktur. Yönlendirme ölçülmez ve bu yüzden kapıdan da geçmiş sayılmaz.
2. **Saldırı yolunda bozuk bir dönüş koşuyu kaybettiriyordu.** None, sözlük ya da ayarı eksik bir cevap, maliyet okunurken ya da yargıda koşuyu çökertebiliyordu. **Düzeltme:** maliyet ve yargı korumalı bloktadır.
3. **Madde yolunda da aynı sorun vardı.** `ItemResult` olmayan bir dönüş koşuyu çökertebiliyordu. **Düzeltme:** bu bir hatadır ve koşu yazılır. Koşucunun kendi hatası da "error" olarak durur, sonuçlar yazılır.
4. **Bir tekrarda ölçülmeyen metriğin en kötü değeri öteki tekrardan geliyordu.** **Düzeltme:** bir tekrar ölçmediyse en kötü değer yoktur. Zorunlu metrik "ölçülmedi" sayılır; ortalama ve aralık raporda yine görünür.

## Ek inceleme 4 (code review, medium)

Üç önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü.

1. **Canlı sistem onaydan önce kuruluyordu.** Fabrika istemci ya da veritabanı açabilir. **Düzeltme:** sistem ancak bir kişi evet dedikten sonra kurulur; tahmin bütçeyi aşarsa hiç kurulmaz.
2. **Sistemin bildirdiği kademe ("j3") kendi gecikme sınırını seçiyordu** (2 sn yerine 3 sn). **Düzeltme:** kapı daha uzun sınırı yalnız etiketlerin "yeniden yazılan takip sorusu" dediği maddeye verir. Bildirilen kademe satırda `reported_tier` olarak durur ama yargılanmaz. Yönlendirme (M9) gelince kademe etiketi altın sete eklenebilir.
3. **Sıfır bildirilen maliyet bütçeyi hiç kıpırdatmıyordu.** **Düzeltme:** sıfır bilinmeyen sayılır ve tahmin yazılır. Bedava bir çağrı (önbellek isabeti) da tahminle sayılır. Koşu erken durabilir, geç duramaz. Raporlanan harcama bu yüzden gerçeğin üstünde olabilir.

## Ek inceleme 5 (code review, medium)

İki önemli bulgu vardı; ikisi de düzeltildi.

1. **Satırlar yalnız koşu sonunda yazılıyordu.** Kapanan pencere, bellek sonu ya da çökme her şeyi kaybettiriyordu. **Düzeltme:**
   - Koşu klasörü ve `results.jsonl`, ilk sorudan önce açılır.
   - Her satır üretildiği anda yazılır ve diske itilir (flush).
   - Klasör açılamazsa hiçbir soru sorulmaz.
2. **JSON'a yazılamayan bir değer koşuyu çökertiyordu.** Örnekler: kümedeki NaN, demet anahtar, kopyalanamayan nesne, kendini içeren liste. **Düzeltme:**
   - Kümeler sıralı listeye, anahtarlar metne, sonlu olmayan sayılar None'a çevrilir.
   - Yine de yazılamayan satırın yerine kimliğini ve "unwritable" ya da "row" hatasını taşıyan bir satır yazılır.

Mutantların hepsi öldü, biri dışında: `flush()` silinince testler fark etmiyor. Süreç içinde Python dosyayı kapatırken tamponu boşaltır. Yalnız işletim sisteminin süreci öldürmesi (`kill -9`) farkı gösterir, bu da test içinde taklit edilemez. Bu yüzden `flush` bilerek duruyor.

## Ek inceleme 6 (code review, medium)

Tek önemli bulgu vardı ve düzeltildi. Mutantların hepsi öldü.

**Sorun:** boşa düşme bütün tekrarlar üzerinden hesaplanıyordu. Bu yüzden bir tekrarda bütün yemleri boşa düşen, ötekinde ölçülen kategori "ölçülmedi" sayılıyordu. Boşa düşme cevaba bağlıdır: ret ise uydurma madde denetimi koşmaz.

**Düzeltme:** borç her tekrar için ayrı hesaplanır (`required_for(..., void=void_categories(o tekrarın saldırıları))`).
- Bir tekrarın borçlu olduğu ama ölçmediği metrik "ölçülmedi" sayılır; inceleme 3'ün kuralı korunur.
- Borçlu olmadığı metrik ise kapıyı öteki tekrarların ölçtüğü en kötü değere bırakır.
- Özetin "en kötü" değeri yine ölçen tekrarlardan gelir; borcu kapı denetler.
