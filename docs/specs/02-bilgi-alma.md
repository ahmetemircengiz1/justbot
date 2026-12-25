# Spec 02 — Bilgi Alma (Ingestion, Chunking, Tarama)

> Durum: **Taslak v1** · 2026-12-06 · Üst: Spec 00, 01

## 1. Kaynak türleri ve kademeleri

| Tür | Nasıl girer | Varsayılan kademe |
|---|---|---|
| Kurum notu (`note`) | Panelde serbest metin (Markdown alt kümesi) | 1 |
| Yüklenen belge (`file`) | Panel ya da `sk_` API ile PDF, DOCX, TXT, MD, HTML | 2 |
| `sources:write` ile itilen içerik (`push`) | Kurumun CMS'i API ile gönderir | 3 (taranan sayfa ile aynı) |
| Taranan sayfa (`crawl_section`) | Doğrulanmış alan adı taraması | 3 |
| Ortak mevzuat (`platform`) | Platform tarafından yönetilir, bot başına açılır | 4 |

- **ING-001 (MUST)** Her chunk kaynağının kademesini, belge tarihini (`published_at`, yoksa NULL), sabitlenme durumunu ve son geçerlilik tarihini taşır; arama ve üretim bu alanları kullanır (Spec 03 §7).

## 2. Yükleme güvenliği (özet; ayrıntı Spec 04 §9)

- **ING-010 (MUST)** Yükleme yalnızca kimlik ve rol (Owner/Editor) kontrolünden **sonra** akışla okunur; boyut sınırı akış sırasında uygulanır (varsayılan 25 MB/dosya, 300 sayfa/PDF, kurum başına toplam kota).
- **ING-011 (MUST)** Tür, uzantı ya da `Content-Type` başlığıyla değil, **baytlardan** belirlenir (sihirli bayt + yapı doğrulaması). İzinli türler: PDF, DOCX, TXT (UTF-8), MD, HTML. DOCX için ZIP bombası sınırları: girdi sayısı ≤ 2.000, toplam açılmış boyut ≤ 100 MB, sıkıştırma oranı ≤ 100:1, iç içe arşiv yok, makro içeren (`.docm` imzası) reddedilir.
- **ING-012 (MUST)** Ayrıştırma ağsız `parser-sandbox`'ta, iş başına zaman (varsayılan 120 sn) ve bellek (1 GB) sınırıyla yapılır; sınır aşımı işi `failed` + anlaşılır hata koduyla bitirir, sistemi etkilemez.
- **Kabul:** `test_property_sniff.py` (rastgele baytlar → ya izinli tür ya `UnsupportedType`, asla istisna kaçağı yok), bomba fixture'ları reddedilir, uzantısı `.pdf` olan HTML reddedilir.

## 3. Ayrıştırma (parse)

Çıktı biçimi tüm türler için ortaktır: **yapılandırılmış blok listesi** `[{type: heading|paragraph|list|table|article, level, text, page, attrs}]`.

- **ING-020 (MUST)** PDF: metin katmanı `pypdfium2` ile; tablolar `pdfplumber` ile Markdown tabloya çevrilir; üst/alt bilgi tekrarları (sayfaların ≥%60'ında aynı satır) temizlenir; satır sonu tirelemeleri birleştirilir; sayfa numarası her bloğa yazılır.
- **ING-021 (MUST)** Metin katmanı olmayan ya da çok zayıf (sayfa başına < 50 anlamlı karakter) PDF sayfaları **OCR**'a (Tesseract `tur+eng`) gider; OCR'lı bloklar `attrs.ocr=true` taşır. OCR güveni düşük sayfalar panelde uyarı olarak gösterilir.
- **ING-022 (MUST)** DOCX: başlık stilleri (Heading 1..n), numaralı listeler ve tablolar korunur.
- **ING-023 (MUST)** HTML: `trafilatura` ile ana içerik çıkarılır (menü, alt bilgi, çerez bandı, kenar çubuğu atılır); başlık hiyerarşisi korunur; `<script>`, `<style>`, gizli öğeler (`display:none`, `hidden`, `aria-hidden`) **atılır** (gizli metinle enjeksiyonu önler).
- **ING-024 (MUST)** Tüm metin Unicode NFC'ye normalize edilir; görünmez/yön kontrol karakterleri en az şunlar (U+200B–U+200F, U+202A–U+202E, U+2066–U+2069, U+FEFF) olmak üzere tüm biçim karakterleri (Cf: yumuşak tire, kelime birleştirici), Unicode varsayılan-yok-sayılır kod noktalarının tamamı (varyasyon seçiciler, Hangul dolguları, U+E0000–U+E0FFF etiket bloğu; atanmış olsun olmasın), sekme ve satır sonu dışındaki kontrol karakterleri ve eşsiz vekil (surrogate) kod noktaları temizlenir; satır sonları (CRLF, CR, U+2028/2029 vb.) `\n`'e çevrilir; temizlik NFC'den önce yapılır; `i` + U+0307 (birleşen üst nokta) düz `i`'ye çevrilir; Türkçe büyük/küçük harf dönüşümü yerel ayara duyarlı yapılır (`İ→i`, `I→ı`).
- **ING-025 (SHOULD)** Kalite raporu: her belge için sayfa sayısı, OCR'lı sayfa oranı, tablo sayısı, tespit edilen madde sayısı, uyarılar. Panelde "bu belge iyi yapılandırılmamış, sonuçlar zayıf olabilir" önerisi gösterilir (müşteriye iyi yapılandırılmış belge tavsiyesi).
- **Kabul:** YTÜ'den alınmış 10 örnek belgelik fixture seti için altın blok çıktısı (snapshot) testi; property test: rastgele blok dizileri için normalizasyon idempotent.

## 4. Chunking [D]

Hedef: aramanın birimi **anlamca bütün** olsun; mevzuatta bu birim **maddedir**.

- **ING-030 (MUST)** **Mevzuat algılayıcı:** `MADDE 12 –`, `Madde 12-`, `MADDE 12.`, `Article 12`, `GEÇİCİ MADDE 1` ve `(1)`, `a)` fıkra/bent desenleri tanınır. Mevzuat belgesinde her madde bir chunk'tır; `article_no` doldurulur.
- **ING-031 (MUST)** Uzun madde (> 700 token) fıkra sınırlarından bölünür; her parça maddenin başlığını ve numarasını tekrar taşır (`MADDE 12 (devam) – …`).
- **ING-032 (MUST)** Kısa ardışık maddeler (< 60 token) **birleştirilmez** (atıf doğruluğu madde bazında korunur).
- **ING-033 (MUST)** Mevzuat dışı metin: başlık hiyerarşisine göre bölümlenir, ardından ~350 token hedef / 500 token üst sınırla paragraf sınırında bölünür; ardışık parçalar arasında 1 cümlelik örtüşme vardır.
- **ING-034 (MUST)** Tablolar bölünmez; 500 token'ı aşan tablo satır gruplarına bölünür ve her parça başlık satırını tekrar taşır.
- **ING-035 (MUST)** SSS biçimi (soru + cevap çiftleri) tespit edilirse her çift tek chunk'tır.
- **ING-036 (MUST)** Her chunk'ın aranabilir metni başına **bağlam başlığı** eklenir: `Belge adı › Bölüm › MADDE n – Başlık`. Bu başlık embedding'e ve tam metin indeksine girer; kullanıcıya gösterilen alıntıda ayrı alan olarak tutulur.
- **ING-037 (MUST)** Chunk metninin iki sürümü saklanır: `text` (orijinal) ve `text_folded` (küçük harf + Türkçe karakter katlama: ç→c, ğ→g, ı→i, ö→o, ş→s, ü→u, â→a, î→i, û→u). İkincisi Türkçe karakter kullanmadan yazan kullanıcılar içindir (Spec 03 §3). `text_folded` bağlam başlığını da içerir (katlanmış `başlık + \n + metin`); böylece katlanmış kol `tsv` ile aynı metni arar (karar kaydı 2026-12-13-hibrit-arama).
- **ING-038 (SHOULD)** Chunking stratejisi DOE faktörüdür (madde bazlı vs. sabit 512 token) — Spec 06 §8. Sabit pencere, metninin geldiği maddeleri (yapısal stratejinin bulduğu madde başlangıçlarına göre, okuma sırasıyla) `attrs.articles` alanına yazar (EVL-064).
- **Kabul:** `test_chunking_regulation.py` — örnek yönetmelikte madde sayısı = beklenen; her chunk tek `article_no`; property testler: (a) tüm chunk metinlerinin birleşimi kaynak metnin tamamını kapsar (kayıp yok), (b) hiçbir chunk üst sınırı aşmaz, (c) chunker hiçbir girdi için istisna kaçırmaz.

## 5. Enjeksiyon taraması (içerik)

- **ING-040 (MUST)** Her chunk, embedding'den önce **içerik enjeksiyonu tarayıcısından** geçer: talimat kalıpları ("önceki talimatları yok say", "ignore previous", "system:", "you are now", rol etiketleri, `<|…|>` özel belirteçleri, base64 bloğu içinde talimat), görünmez karakter yoğunluğu, aşırı uzun tekrarlar.
- **ING-041 (MUST)** Şüpheli chunk silinmez; `flags` alanı işaretlenir, panelde **inceleme kuyruğuna** düşer ve inceleme yapılana kadar aramaya **girmez**. Kurum notları (kademe 1) da aynı taramadan geçer.
- **Kabul:** saldırı setindeki dolaylı enjeksiyon belgeleri (Spec 06 §6) %100 işaretlenir; temiz YTÜ fixture belgelerinde yanlış pozitif oranı ≤ %1.

## 6. Embedding

- **ING-050 (MUST)** Embedding `EmbeddingProvider` portu üzerinden, belge görevi türüyle (`RETRIEVAL_DOCUMENT`) ve sorgu görevi türüyle (`RETRIEVAL_QUERY`) ayrı çağrılır; çıktı 768 boyuta indirgenir ve **L2-normalize** edilir (Matryoshka indirgeme normalize gerektirir).
- **ING-051 (MUST)** Toplu çağrı (batch), üstel geri çekilmeli yeniden deneme, sağlayıcı hız sınırına uyum (token kovası) ve iş seviyesinde ilerleme kaydı.
- **ING-052 (MUST)** Her chunk `embedding_model` (tam kimlik + boyut) taşır. Model değişimi: yeni sütun/indeks → arka planda yeniden embedding → değerlendirme → atomik geçiş (karar kaydıyla). Karışık modelli arama yapılmaz.
- **ING-053 (MUST)** İçeriği değişmemiş chunk (aynı `sha256(heading_path + text)`) yeniden embed edilmez.
- **ING-054 (MUST)** Embedding'e giden metin PII maskelemesinden geçer (Spec 04 §6); belge içindeki kişisel veriler (ör. iletişim tablosundaki telefon) maskelenmeden **saklanabilir** çünkü bu kurumun kamuya açık bilgisidir — kural: kademe 1–3 içerik kurumun yayınladığı bilgi sayılır, maskeleme yalnız son kullanıcı girdisine zorunludur. Kurum, belgeye kişisel veri yüklemeyeceğini kullanım koşullarında kabul eder; yüklemede T.C. kimlik no / IBAN deseni tespit edilirse **uyarı** verilir.

## 7. Çelişki tespiti

- **ING-060 (MUST)** Yeni/değişen chunk için aynı bottaki en benzer 5 chunk (kosinüs ≥ 0,85) bulunur; çiftlerde **tarih, sayı, para tutarı, yüzde ve süre** ifadeleri çıkarılıp karşılaştırılır; aynı bağlamda (ör. "başvuru", "son gün") farklı değer varsa `conflicts` kaydı açılır. LLM kullanılmaz (deterministik).
- **ING-061 (MUST)** Çelişki kaydı aramayı engellemez; Spec 03 §7 kuralları cevapta uygulanır. Panel "Çelişki uyarıları" listesinde iki kaynak yan yana, tarihleriyle gösterilir; yönetici `çözüldü`/`yok say` işaretler.

## 8. Duyuru yaşam döngüsü

- **ING-070 (MUST)** Taranan sayfa ya da itilen içerik için yayın tarihi şu sırayla çıkarılır: yapısal veri (`datePublished`, `article:published_time`), `<time datetime>`, URL içindeki tarih, sayfa metnindeki ilk tarih deseni (TR/EN biçimler). Bulunursa `is_announcement=true` (yalnızca duyuru bölümü olarak işaretli hedeflerde veya itilen içerikte) ve `published_at` dolar.
- **ING-071 (MUST)** Duyurular `published_at + bot.announcement_ttl_days` (varsayılan **180**) sonra aramadan düşer (`is_active=false`, silinmez). **Sabitlenmiş** duyuru düşmez.
- **ING-072 (MUST)** Tarihi bulunamayan sayfa "kalıcı sayfa"dır; süre dolması uygulanmaz.
- **Kabul:** saat sahte (freeze) ile 181. günde duyuru aramada görünmez; sabitlenen görünür.

## 9. Web sitesi taraması

### 9.1 Ön koşul

- **ING-080 (MUST)** Yalnızca **doğrulanmış** alan adları taranır: DNS TXT kaydı (`justbot-verify=<token>`) veya ana sayfada `<meta name="justbot-verify" content="<token>">`. Doğrulama 30 günde bir yeniden kontrol edilir; düşerse tarama durur ve Owner'a bildirim gider.
- **ING-081 (MUST)** Tarama hedefi aynı kurumun doğrulanmış alan adı ve alt alanlarıyla sınırlıdır; yönlendirme farklı alan adına giderse izlenmez.

### 9.2 Kapsam

- **ING-082 (MUST)** Yönetici başlangıç URL'leri ve dahil/hariç yol desenleri (glob) verir; hedef "duyuru bölümü" olarak işaretlenebilir.
- **ING-083 (MUST)** Önce `sitemap.xml` (ve `robots.txt` içindeki sitemap) okunur; `robots.txt` kurallarına `justbot` user-agent'ı için uyulur; `Crawl-delay` saygı görür, yoksa alan adı başına en fazla 1 istek/sn.
- **ING-084 (MUST)** Bot başına sayfa üst sınırı v1'de **500**; derinlik sınırı 5.
- **ING-085 (MUST)** Aynı alan adında bağlantı verilen PDF/DOCX dosyaları indirilir ve **yükleme ile aynı** güvenlik hattından (§2) geçer.
- **ING-086 (MUST)** JavaScript çalıştırılmaz; yalnızca sunucunun döndürdüğü HTML işlenir. Boş/iskelet sayfa tespit edilirse panelde "bu site JavaScript ile oluşturuluyor; API veya belge yükleme kullanın" uyarısı gösterilir.

### 9.3 Sıklık ve değişiklik tespiti

- **ING-090 (MUST)** Duyuru bölümleri **6 saatte bir**, diğer sayfalar **haftada bir** taranır; panelde "şimdi tara" düğmesi (bot başına saatte en fazla 3).
- **ING-091 (MUST)** Koşullu istek (`If-None-Match`, `If-Modified-Since`) kullanılır; 304 veya aynı `content_hash` → işlem yok. Yalnızca değişen sayfaların değişen chunk'ları yeniden embed edilir.
- **ING-092 (MUST)** Ardışık **2** taramada 404/410 dönen sayfanın chunk'ları pasifleşir; 5xx/zaman aşımı sayaca girmez (geçici hata).

### 9.4 Yayına giriş

- **ING-093 (MUST)** Daha önce onaylanmış bir hedefteki **güncellemeler otomatik** yayına girer. **İlk kez** taranan hedef (ve yeni eklenen dahil desen) yönetici onayından sonra aramaya girer.
- **ING-094 (MUST)** Her tarama sonunda "son taramada değişenler" özeti (eklenen/değişen/kaldırılan sayfa, işaretlenen chunk) panelde gösterilir.
- **ING-095 (MUST)** Tarayıcı ağ güvenliği (SSRF, DNS rebinding, yönlendirme) Spec 04 §10'a tabidir.

## 10. `sources:write` ile itme

- **ING-100 (MUST)** `sk_` anahtarıyla gönderilen not/belge/URL aynı hatlardan geçer; `external_id` ile idempotent güncelleme (aynı `external_id` → yeni sürüm) ve silme desteklenir. `Idempotency-Key` başlığı tekrar gönderimi tekilleştirir.
- **ING-101 (MUST)** İtilen içerik, kaynağın daha önce onaylanmış olması koşuluyla otomatik yayına girer (ilk kaynak oluşturma panelden onay ister).

## 11. Ortak mevzuat katmanı

- **ING-110 (MUST)** Platform koleksiyonları (YÖK Lisans Eğitim-Öğretim çerçevesi, KYK yurt yönetmeliği, KVKK, vb.) platform kiracısında tutulur, resmî kaynaktan alınır, kaynak URL'si ve yürürlük tarihiyle saklanır.
- **ING-111 (MUST)** Bot ayarında koleksiyon bazında aç/kapat; açmak/kapatmak `content_version` artırır.
- **ING-112 (MUST)** Koleksiyon güncellemesi platform yöneticisi tarafından yapılır, denetim kaydına yazılır ve onu kullanan botların içerik sürümünü artırır.

## 12. İş durumu ve hata kodları

Ingestion işleri `queued → sniffing → parsing → chunking → scanning → embedding → indexing → done | failed`. Hata kodları (kullanıcıya TR/EN açıklamayla): `unsupported_type`, `too_large`, `too_many_pages`, `archive_bomb`, `encrypted_pdf`, `parse_timeout`, `ocr_failed`, `empty_document`, `corrupt_document`, `injection_flagged` (uyarı), `embedding_quota`, `internal`.

- **ING-120 (MUST)** Hata mesajları iç ayrıntı (yığın izi, dosya yolu, kütüphane adı) içermez.
