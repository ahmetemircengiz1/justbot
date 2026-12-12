# PDF ayrıştırma: sezgiler, `corrupt_document` kodu, test belgeleri

- **Tarih:** 2026-12-12
- **Durum:** kabul edildi
- **İlgili:** Spec 02 §3 ING-020, ING-021, §12 hata kodları; Spec 04 SEC-071; issue #39

## Bağlam

ING-020 PDF'ten metin (pypdfium2), Markdown tablo (pdfplumber), üst/alt bilgi temizliği, tireleme birleştirme ve sayfa numarası istiyor. Spec ayrıntıyı (paragraf sınırı, tablonun metinden ayrılması, "aynı satır"ın tanımı) bırakıyor. Ayrıca bayt sniff'inden geçmiş ama PDFium'un açamadığı dosya için uygun kod yoktu; `unsupported_type` ("tür desteklenmiyor") yanıltıcı olurdu.

## Karar

- **Metin:** PDFium metin katmanı. PDFium'un satır sonu tirelemesi için koyduğu U+FFFE işareti, sonraki harf küçükse kaldırılır, değilse `-` olur; düz `-` ile biten satır da küçük harfle devam ediyorsa birleştirilir ("Ar-Ge" korunur).
- **Tablolar:** pdfplumber yalnız en az 4 çizim yolu (path) içeren sayfalarda çalışır (çizgisiz sayfada çizgili tablo olamaz; 300 sayfalık belgede süreyi korur). Metin içeren sütun sayısı 2'den az olan "tablo" çerçeveli paragraftır, düz metin kalır. Tablonun içindeki karakterler PDFium karakter kutularıyla akan metinden çıkarılır; tablo, metindeki dikey konumuna yerleşir. **Güvenlik ağı:** çıkarılan her karakter tablo hücrelerinde yoksa (döndürülmüş sayfa, alışılmadık sayfa kutusu) metin olduğu gibi bırakılır, tablo arkasına eklenir: tekrar, kayıptan iyidir.
- **Üst/alt bilgi:** sayfaların ≥%60'ında geçen satır silinir (en az 3 sayfalı belgede). Karşılaştırmada rakamlar yok sayılır ("Sayfa 3/31" ile "Sayfa 4/31" aynı); `MADDE n` ve `(n)`/`a)` ile başlayan satırlar rakamlarını korur, böylece madde başlıkları asla "tekrarlanan satır" sayılmaz. Satırın sayfadaki konumuna bakılmaz: PDFium metni içerik akışı sırasıyla verir, gerçek bir YTÜ yönergesinde alt bilgi metnin ortasından çıktı.
- **Bloklar:** tamamı büyük harf, ≤120 karakter satır → başlık; madde işareti → `list`; `MADDE n`, `(n)`, `a)`, `1.` yeni paragraf başlatır; belgenin tipik satır uzunluğunun %75'inden kısa satır paragrafı bitirir. Paragraf sayfa sınırını geçmez (chunker #42 komşu blokları birleştirir).
- **Güvenlik (SEC-071):** parola isteyen PDF → `encrypted_pdf`; yalnız sahip kısıtlı (parolasız açılan) PDF okunur. Form/JavaScript ortamı hiç başlatılmaz, ekler ve notlar okunmaz. >300 sayfa → `too_many_pages`.
- **Yeni hata kodu `corrupt_document`:** PDFium belgeyi ya da bir sayfasını açamıyorsa. Spec 02 §12'ye, i18n'e, iki tarafın kod listesine ve `jobs` CHECK kısıtına (migration 010) eklendi. Migration 010'un downgrade'i bu işleri `internal`'a çevirir; `jobs` FORCE RLS taşıdığı için bu tek UPDATE süresince FORCE aynı transaction içinde kaldırılıp geri konur (test, satırlı veritabanında doğrular).
- **Zayıf metinli sayfa** (<50 harf/rakam) `pages_without_text` uyarısıyla raporlanır; OCR #40'ta.
- **Test belgeleri:** pikepdf (MPL-2.0) yalnız test bağımlılığı (imaja girmez): Türkçe harfli Helvetica, tablo, parola, JavaScript, ek. Açık iki YTÜ belgesi kaynağıyla `parser/tests/fixtures/ytu/` altında; altın çıktı (snapshot) Windows ve Linux'ta aynı.

## Alternatifler

- **pdfplumber ile tüm metin:** spec PDFium diyor; pdfminer saf Python, 300 sayfada yavaş.
- **Yalnız sayfa kenarındaki satırlara bakmak:** gerçek belgede alt bilgi metnin ortasından çıktığı için kaçırıldı; reddedildi.
- **Bozuk PDF için `unsupported_type`:** kullanıcıya yanlış neden söyler; reddedildi.
- **Yazı tipi boyutuyla başlık tespiti:** daha isabetli olabilir ama karakter başına ek C çağrısı gerekir; şimdilik büyük harf sezgisi, kalite raporu (ING-025) ile birlikte yeniden bakılabilir.

## Sonuçlar

- 31 sayfalık YTÜ yönergesi ≈4 sn (Windows geliştirme makinesi); 300 sayfa sınırında süre sınırı (120 sn) içinde kalması bekleniyor — ölçüm deploy hedefinde tekrarlanmalı (OPEN-1).
- Başlık sezgisi "Amaç", "Kapsam" gibi küçük harfli başlıkları paragraf sayar; chunker madde yapısından gider.
