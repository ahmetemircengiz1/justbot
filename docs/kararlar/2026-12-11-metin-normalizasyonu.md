# Metin normalizasyonu: temizlik kapsamı ve katlama

- **Tarih:** 2026-12-11
- **Durum:** kabul edildi
- **İlgili:** Spec 02 §3 ING-024, §4 ING-037, Spec 03 RAG-010, issue #38

## Bağlam

ING-024 dört aralık sayıyordu (U+200B–U+200F, U+202A–U+202E, U+2066–U+2069, U+FEFF). Gizli talimat kaçırmada kullanılan başka görünmez karakterler de var: etiket karakterleri (U+E0000–U+E007F, "ASCII smuggling"), varyasyon seçiciler, yumuşak tire, kelime birleştirici, Hangul dolguları. Bunlar retrieval için anlam taşımıyor, iki farklı metni aynı göstermeye ve modele görünmez komut taşımaya yarıyor. Ayrıca NUL gibi kontrol karakterleri Postgres `text`'e yazılamıyor; JSON'dan gelen soru eşsiz vekil (`\ud800`) taşıyabiliyor.

## Karar

- `backend/app/services/text/normalize.py` tek kaynak; ingestion ve soru (RAG-010) aynı fonksiyonu kullanır.
- **Temizlik:** spec'teki aralıklar + tüm Cf kategorisi + Unicode `Default_Ignorable_Code_Point` listesinin tamamı (varyasyon seçiciler, U+034F, Hangul dolguları, U+E0000–U+E0FFF etiket/ayrılmış blok) + sekme/satır sonu dışındaki Cc + Cs. Varsayılan-yok-sayılır aralıklar kodda elle yazılı: atanmamış kod noktaları (ör. U+E0000, U+2065) çalışan Unicode sürümü onları henüz tanımasa da silinir; yeni Unicode sürümü bu bloklara karakter eklerse de silinmeye devam eder. Satır sonları (`\r\n`, `\r`, VT, FF, NEL, U+2028, U+2029) `\n`'e çevrilir.
- **Sıra:** temizlik → NFC. Tersi idempotent değil: harf ile birleşen işaret arasındaki görünmez karakter NFC birleşimini engelliyor, sonra silinince metin NFC olmaktan çıkıyor (testte sabit).
- **`i` + U+0307:** NFC'nin tek karşılığı olmayan bu dizi Türkçe dışı küçültmenin "İ" çıktısıdır (Python/JS `lower`, bazı dışa aktarıcılar); NFC'den sonra düz `i`'ye çevrilir, bir şey değiştiyse NFC yeniden koşar. Yoksa "i̇stanbul" katlamada "istanbul" ile eşleşmez.
- **Büyük/küçük harf:** `İ→i`, `I→ı` önce değiştirilir, sonra `str.lower()`; Python'da küçültmede uzayan tek karakter U+0130, böylece küçültme uzunluk korur (tüm kod noktalarında test edildi).
- **Katlama:** Türkçe küçültme + Latin harflerin aksanlarını atma (kanonik ayrışımı "ASCII harf + birleşen işaret" olanlar, U+00C0–U+024F ve U+1E00–U+1EFF) + `ı→i`. Spec'teki dokuz eşleme bunun alt kümesi; "café" gibi yabancı sözcükler de katlanır. Her karakter tek karaktere gider, uzunluk korunur (ofsetler `text` ile `text_folded` arasında aynı).
- **Hız:** tablo yalnız Cf/Cc/Cs içeren düzlemler (0, 1, 14) taranarak kurulur (içe aktarma ≈35 ms, tüm düzlem taraması ≈1,1 sn idi); bir test tablonun 17 düzlemin tamamında referans kuralla aynı olduğunu doğrular.

## Alternatifler

- **Yalnız spec'teki dört aralık:** etiket karakterleri ve varyasyon seçicilerle gizli metin taşınabilir; reddedildi (P1).
- **NFKC:** tam genişlik/stilize harfleri de düzleştirir ama "ﬁ" gibi bağlarda uzunluğu değiştirir ve kaynak metni gösterimde bozar; spec NFC diyor. Gerekirse yalnız katlanmış sürüme ayrı karar ile eklenebilir.
- **Katlamada eşlenemeyen karakteri silmek:** uzunluk korunmaz; reddedildi.

## Sonuçlar

- Unicode tabloları çalışan Python'un sürümüne bağlı (`UNICODE_VERSION`, şu an 15.0). Ingestion ve cevaplama aynı imajı koştuğu için iki taraf hep uyumlu; Unicode sürümünü değiştiren Python yükseltmesi saklı chunk'ların yeniden katlanmasını gerektirir.
- Emoji sunum seçicisi (U+FE0F) ve ZWJ dizileri silindiği için bileşik emojiler parçalarına ayrılır; retrieval açısından önemsiz.
- Fonksiyonların ingestion hattına bağlanması #42/#45'te, soruya uygulanması RAG hattı işinde.
