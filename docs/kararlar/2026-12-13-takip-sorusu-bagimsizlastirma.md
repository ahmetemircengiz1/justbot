# Takip sorusu bağımsızlaştırma

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §3; RAG-020, RAG-021, RAG-022; SEC-030; issue #66

## Bağlam

"Peki ya yaz okulunda?" gibi bir takip sorusu kendi başına aranamaz. Konuşmaya dayanan soru, aramadan önce tek ve bağımsız bir soruya çevrilmeli. Bağımsız sorular ise LLM maliyeti ve gecikmesi taşımamalı.

## Karar

- **Hafıza (RAG-020):**
  - Aynı konuşmanın son 3 soru-cevap çifti, eskiden yeniye, saklandığı gibi maskeli (`text_masked`).
  - Cevaplanmamış (bekleyen) soru çift sayılmıyor.
  - Konuşma son etkinlikten 30 dk sonra (ya da `expires_at`'te) kapalı sayılıyor; kapalı konuşma hafıza getirmiyor.
  - Sorgu tenant oturumunda; RLS'e ek olarak `institution_id` + `bot_id` açık filtre.
- **Bağımlılık sezgiseli (RAG-021):** geçmiş varsa ve şunlardan biri doğruysa soru bağımlı:
  - (katlanmış metinde) ≤ 6 kelime;
  - `peki`, `ya`, `and`, `what about`, `how about` ile başlıyor (tam kelime; "yapay" eşleşmiyor);
  - işaret zamiri içeriyor (o/bu/şu ve çekimleri, `orası/burası`, `it/this/that/they/them` …);
  - ya da önceki soruyla embedding kosinüsü ≥ 0,6. Benzerliği orkestratör (#68) verir.

  Bağımsız soruda LLM çağrılmıyor.
- **Prompt (RAG-022):**
  - `condense.v1.md`, kısa ve İngilizce. Konuşma ve soru veri etiketleri içinde, kaçışlı; her öğe en çok 600 karakter.
  - Çıktı yalnız soru metni.
  - Kabul şartı: `stop` ile bitmiş, tek satır, ≤ 300 karakter, `<`/`>` yok.
  - Aksi halde, ya da sağlayıcı hatası veya `CONDENSE_TIMEOUT_MS` (vars. 2000 ms) aşımında orijinal soru kullanılıyor; izde `condense_failed` bayrağı.
- **Maskeleme:** girdi zaten maskeli (SEC-030); bu modül maskesiz metin görmüyor. Kullanım ve prompt sürümü sonuçla dönüyor; deftere ve ize #68 yazacak.

## Alternatifler

- **Her soruyu yeniden yazmak:** bağımsız sorularda gereksiz gecikme ve maliyet; RAG-021 açıkça yasaklıyor.
- **Geçmişi doğrudan cevap prompt'una koymak:** arama yine bağlamsız soruyla yapılır; erişim kalitesi düşer.

## Sonuçlar

- Sezgiselin yanlış pozitifleri (kısa ama bağımsız sorular) yalnız bir ek LLM çağrısına mal oluyor. M8'de dev setiyle ölçülecek.

## Ek (inceleme 1)

- **Düşünme düzeyi:** bağımsızlaştırma, cevap hattının düzeyinden bağımsız olarak modelin kabul ettiği en düşük düzeyle çalışıyor (Flash: `minimal`, Gemini 3 Pro: `low`; boşsa boş). Düşünme token'ları çıktı sınırından düştüğü için sınır 512.
- **Her hata geri dönüş:** sağlayıcı hatası, süre aşımı ya da beklenmeyen bir istisna orijinal soruya düşüyor. İptal (`CancelledError`) yayılmaya devam ediyor.
- **Kullanım:** LLM çağrıldıysa sonuç `llm_called=True` taşıyor. Süre aşımında kullanım `None`, yani bilinmiyor; defter tahmini yazar (sıfır değil).
- **Hafıza sırası:** aynı transaction'da yazılan soru ve cevap aynı `created_at`'i paylaşabilir. Eşitlikte cevap daha yeni sayılıyor, çift rastgele kimlikle bölünmüyor.
- **Hafıza penceresi:** cevapsız kalan sorular çiftleri dışarı itmesin diye son 40 mesaj okunuyor.

## Ek (inceleme 2)

- **Eşleştirme:** mesajlar cevapladıkları soruya bağlı değil. Bir çift, yeniden eskiye okurken bir cevabın hemen ardından gelen soru. Art arda iki ya da daha fazla cevap, turların üst üste bindiğini gösteriyor; o bölüm (sonraki soruya kadar) yanlış eşlenmek yerine atlanıyor.
  - **#68 için şart:** sohbet yolu bir konuşmada aynı anda tek soru işler. Böylece her soru, sıradakinden önce kendi cevabını (ya da retini) alır.
  - Cevapsız bir sorunun ardından gelen cevap, bu kuralla ayırt edilemiyor (AÇIK). Kalıcı çözüm cevap satırına soru kimliği eklemek; gerekirse #68'de migration'la gelir.
- **Muhafız retleri hafızaya girmiyor:** cevabı `input_guard` ya da `output_guard` olan tur atlanıyor; güvensiz bulunmuş soru bağımsızlaştırma prompt'una taşınmıyor.
- **Uzun soru:** 300 karakteri geçen soru bağımsızlaştırılmıyor. Kendi bağlamını taşıyor; yeniden yazmak onu ancak kısaltır.
- **Yeniden yazım:** herhangi bir satır sonu (`\r`, U+2028/2029, U+0085), kontrol ya da biçim karakteri (bidi, sıfır genişlik) içeriyorsa reddediliyor.
- **Pro:** `low` düşünme düzeyinde çıktı sınırı 1024. Süre ve başarı oranı ölçülmedi (AÇIK).

## Ek (inceleme 3)

- **Hareketsizlik son cevaptan ölçülüyor**, `last_activity_at`'ten değil. Sohbet yolu gelen soruyu hafızayı okumadan önce de sonra da yazsa, 30 dakika sessiz kalan konuşma hafıza getirmiyor. `now` saat dilimli olmak zorunda.
- **Yeniden yazım muhafızdan yeniden geçer:** yeniden yazılmış soru, önceki turlardan derlenmiş model çıktısı. #68 onu aramadan ve cevap prompt'una koymadan önce giriş muhafızından bir daha geçirir.
- Geçmiş metni de kontrol ve biçim karakterlerinden arındırılıyor (gizli metin yeniden yazıma taşınmıyor).
- Modelin varsayılan düşünme düzeyinde (boş ayar) çıktı sınırı da 1024.

## Ek (inceleme 4)

- **Hareketsizlik (RAG-020)** artık her iki rolün en yeni mesajından ölçülüyor; cevabı başarısız olan soru da etkinlik sayılıyor. Gelen soru henüz etkinlik değil: onu önce yazan çağıran `pending_message_id` verir; o soru ne kapalı konuşmayı açar ne de hafızaya girer. İnceleme 3'teki "son cevaptan ölçülür" kuralının yerini aldı.
- **300 karakteri aşan soru** bağımlı sayılmıyor; Spec 03 RAG-021'e eklendi.
- **Yeniden yazımda `<`:** yalnız etiket (`<harf`, `</`) ve `<<`/`>>` işaretçisi reddediliyor; "GANO < 2.00" geçiyor. Yeniden yazım prompt'a girerken yine kaçışlanır.
- **İstek kurulamazsa** (eksik prompt dosyası, bilinmeyen dil) çağrı yapılmıyor ve özgün soruyla devam ediliyor (RAG-022).
- **Kendi kotamızın reddi** (QUOTA) çağrı sayılmıyor (`llm_called=False`), defter tahmini ücret yazmıyor. Diğer sağlayıcı hataları çağrı sayılmaya devam ediyor.

## Ek (inceleme 5)

- **İşaret sözcükleri** Türkçe küçük harfle, işaretleriyle karşılaştırılıyor; "su" (yurtta su kesintisi) "şu" sayılmıyor. İngilizce "that" listeden çıktı: çoğunlukla ilgi zamiri.
- **Yeniden yazım soru olmalı:**
  - `?` ile bitmeyen yeniden yazım reddediliyor. Bitmeyen ancak kullanıcının sorusunun aynısıysa kabul.
  - Cevap veren model ("…20 iş günüdür.") arama sorgusuna iddia sokamıyor.
  - Kalan risk açık: soru kılığında iddia ("…20 iş günü mü?") şekil denetimiyle yakalanamıyor. Etkisi yalnız arama sorgusuna; cevap yine kaynaklara ve dayanak denetimine bağlı.
- **Dil:** prompt, konuşma dili yerine kullanıcının son sorusunun yazıldığı dili istiyor.
- **Eşleştirme:** cevaptan önce ikinci bir soru varsa ("U2, U3, A2") o çift hafızaya alınmıyor; hangi soruyu cevapladığı bilinemez. #68'in konuşma başına tek soru kuralı yine geçerli.

## Ek (inceleme 6)

- **Eşleştirme geri alındı:**
  - İnceleme 5'teki "cevaptan önce ikinci soru varsa çifti at" kuralı kaldırıldı.
  - #68 konuşma başına tek soru işlediği için cevaptan hemen önceki soru cevaplanan sorudur.
  - Cevapsız eski soru (başarısız istek) atlanıyor ve çift kaybettirmiyor. Bu, #68'in sıralama kuralına bağlı; o kural değişirse cevaba soru kimliği eklenmeli.
- **İşaret sözcükleri** hem Türkçe hem düz küçük harfle karşılaştırılıyor ("It" → "it", "ONLARIN" → "onların").
- **Düşünme düzeyi:** cevap modelin varsayılan düzeyinde (boş ayar) çalışsa da yeniden yazım en düşük düzeyde (Flash: minimal, Pro: low). Düzeyi olmayan model (Gemini 3 dışı) boş kalıyor.
