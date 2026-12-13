# Cümle tamponlu akış ve deterministik dayanak kontrolü

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §10–11; RAG-094, RAG-100…103; P2; issue #65

## Bağlam

Model çıktısı kullanıcıya gösterilmeden önce cümle cümle doğrulanmalı. Uydurma kaynak kimliği ya da kaynakta olmayan bir tarih veya sayı görülürse cevap geri çekilmeli. Kontrol LLM'siz ve deterministik olmalı.

## Karar

- **Cümle sınırı** (`split_sentences`):
  - Satır sonu; ya da `. ! ? …` (arkasında kapanış tırnağı/parantez/vurgu olabilir) ve ardından boşluk.
  - Sondaki nokta, ardından ne geleceği bilinmeden sınır sayılmıyor; böylece noktadan sonra gelen atıf (`… günüdür. [S1]`) kendi cümlesinde kalıyor.
  - Sınır sayılmayanlar: kısaltmalar (`Prof.`, `Dr.`, `vb.`, `md.` …), tek harfli baş harfler (`A.`), sıra sayıları (`3. sınıf`; arkasından küçük harf gelirse), ondalıklar (`2.5`).
  - Sınır işareti olmadan 1200 karakteri geçen metin bir boşlukta bırakılıyor; tampon sınırlı kalıyor.
  - Cümleler arasındaki boşluk bir sonraki cümleyle birlikte gönderiliyor.
- **Atıf (RAG-100):**
  - `[S1]`, `[S1, S2]` ve not taşıyan `[S1, duyuru 10.08.2026]` biçimleri tanınıyor.
  - Bilinmeyen kimlik ihlal.
  - Cevabın tamamında en az bir geçerli atıf yoksa ihlal.
- **Sayısal dayanak (RAG-101):**
  - Tarih, saat ve sayı ifadeleri normalize ediliyor. Tarih biçimleri: `10.08.2026`, `10/08/26`, `2026-08-10`, `10 Ağustos 2026`, `10 Ağustos'a`, `August 10`. Saat: `14:30` / `14.30`. Sayılar: `1.500`, `1,5`, `%20`.
  - Her ifade bir kez okunuyor: bir tarih ayrıca üç sayı sayılmıyor.
  - İfade, cümlenin atıf verdiği kaynaklarda (atıf yoksa herhangi bir kaynakta) geçmeli. Kaynak metnine başlık, bölüm başlığı, madde no ve yayım tarihi de dahil.
  - Bilerek kabul edilen esneklikler:
    - `1.500` hem 1500 hem 1,5 sayılıyor: Türkçe ve İngilizce yazım birbirini tutsun diye.
    - Yılsız `22 Ağustos`, aynı gün ve ayı taşıyan kaynak tarihiyle eşleşiyor.
    - Tek başına bir yıl ya da gün, kaynaktaki bir tarihin parçasıyla eşleşebiliyor.

    Bunların hiçbiri kaynakta olmayan bir değeri geçirmiyor; yalnızca aynı değerin farklı yazımlarını tanıyor.
  - Numaralı liste işaretleri (`1.` satır başında) ve kaynak kimlikleri sayı sayılmıyor. Sözle yazılmış sayılar ("yirmi") kontrol edilmiyor (AÇIK).
- **İhlal (RAG-102):**
  - İhlalli cümle hiç gösterilmiyor. `Replace` olayı daha önce gösterilenleri geri çekiyor ve güvenli reti ("kaynaklarıma dayanan güvenilir bir cevap oluşturamadım") ilgili kaynak başlıklarıyla birlikte koyuyor; sebep `grounding_failed`.
  - Bundan sonra gelen model metni yok sayılıyor.
- **`<<NO_ANSWER>>`:** işaret modelin ham metninde aranıyor, entity'leri geri çevrilmiş metinde değil; işareti alıntılayan bir kaynak rete zorlayamıyor.
  - Cevabın başındaysa (ilk cümle) hiçbir şey gösterilmeden `model_no_answer` ile ret. İşaretin sınır işareti yok, bu yüzden tamamlanana kadar zaten bekleniyor.
  - Cevabın sonundaysa gösterilen her şey geri çekiliyor.
  - Ortadaki bir cümlede geçmesi ret sayılmıyor.
  - Satır başındaki `1.` gibi liste işaretleri cümle sınırı değil.
- **Sağlayıcı güvenlik durdurması** (`finish_reason=blocked`): gösterilen metin geri çekiliyor, güvenli ret gösteriliyor; sebep `output_guard`. Kendi çıktı muhafızımız (canary, n-gram) M5'te aynı noktaya, cümle bırakılmadan önceye bağlanacak.
- **Kesilen cevap** (`max_tokens`): son parça da kontrol ediliyor; cevap `truncated` işaretiyle tamamlanıyor.
- **Atıflar (RAG-103):** `{id, title, article_no, page, date, url, snippet}`. Snippet chunk metninden, tek satır, en çok 300 karakter, kelime sınırında `…` ile kesiliyor. URL `safe_url`'den geçiyor; tarih kurum saat diliminde.
- **Metin:** gösterilen ve kontrol edilen metin, modelin kopyaladığı entity'leri geri çevrilmiş metin (`unescape_model_text`). Düz metin ve sınırlı Markdown olarak gösteriliyor, HTML olarak değil.

## Alternatifler

- **LLM ile doğrulama (NLI):** P2'nin deterministik kontrol şartına ve gecikme bütçesine uymuyor. Anlamsal dayanak M8 değerlendirmesinde ölçülüyor.
- **Cümlesiz, belirteç belirteç gösterim:** doğrulanmamış metni gösterirdi (RAG-094 izin vermiyor).
- **Sayıları yalnız tek yazımla eşlemek:** doğru cevapları yanlış reddederdi (Türkçe binlik noktası).

## Sonuçlar

- Yanlış ret oranı ve sözle yazılmış sayılar M8 dev golden set'inde ölçülecek.
- Orkestratör (#68) olayları SSE'ye çevirecek ve sebebi ize yazacak.

## Ek (inceleme 1)

- **Kaynak tarafı modelin gördüğüyle aynı okunuyor:** kontrol ve biçim karakterleri (yumuşak tire, sıfır genişlikli boşluk) atılıyor; yayım tarihi prompt'taki gün (kurum saat dilimi, saat dilimsiz değer UTC). Cevap cümlesi de aynı süzgeçten geçiyor.
- **Gün aralığı** (`15-19 Eylül 2026`) iki ucunu da tarih olarak veriyor; aradaki günler sayılmıyor.
- **Yıl yalnız ayın hemen ardından** okunuyor (`15 Ağustos 2026'da`). `15 Ağustos'ta 2100 TL`'deki 2100 bir tutar.
- **`12.10`** saat, ondalık ya da gün.ay olabilir; üç okuma da kaynaktaki karşılığıyla eşleşebiliyor (`12 Ekim` ↔ `12.10`).
- **Telefon/numara grupları** (`(0312) 210 50 00`) tek bir rakam dizisi olarak da okunuyor; farklı gruplanmış aynı rakamlar eşleşiyor. Her grup tek başına da kaynakta varsa geçiyor.
- **Atıf:**
  - `[S1-S3]` aralığı kabul ediliyor (en çok 20). Ters ya da çok büyük aralıkta yalnız uçlar alınıyor.
  - Köşeli parantez dışındaki `S1` gibi kimlikler sayı sayılmıyor.
- **Liste işaretleri:**
  - Satır başında vurgulu işaretler (`**1.**`) de sayılmıyor ve cümle sınırı değil.
  - Satır içi numaralandırma ("Belgeler: 1. Kimlik 2. Diploma") cümle bölücü tarafından cümle sonu olarak okunuyor; numaralar kaynakta yoksa ret. Bilerek kabul edildi (yanlış ret, uydurma değil). Cümle sonundaki sayıyı atmak gerçek bir sayıyı denetimsiz bırakırdı.
- **İşaret:** cevap boş satırla başlasa da `<<NO_ANSWER>>` hiç gösterilmiyor.
