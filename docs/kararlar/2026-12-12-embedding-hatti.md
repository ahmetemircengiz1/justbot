# Embedding hattı: toplu çağrı, hız, yeniden deneme ve tekrar kullanım

- **Tarih:** 2026-12-12
- **Durum:** kabul
- **Gereksinimler:** ING-050, ING-051, ING-052, ING-053; SEC-080

## Bağlam

Chunk'lar aranabilir olmadan önce `gemini-embedding-001` ile belge vektörüne dönüşmeli. Sağlayıcının istek ve token hız sınırları var. Geçici hatalar olağan. Aynı içerik yeni sürümle ya da başka bir belgede yeniden gelebilir; her seferinde ödeme yapılmamalı.

## Karar

- **Bağdaştırıcı (`providers/gemini_embedding.py`):**
  - Toplu çağrı `batchEmbedContents`, `taskType` ve `outputDimensionality=768` ile gidiyor.
  - Yalnız paylaşılan dış istemci kullanılıyor (https, izinli ana makine, yönlendirme yok, yanıt sınırı 8 MB).
  - Anahtar `x-goog-api-key` başlığında. URL'de, logda, hata metninde ve `repr`'de yer almıyor. Sağlayıcının hata gövdesi hiçbir yere taşınmıyor.
  - Her vektör denetleniyor: sayı, sayısal ve sonlu değer. Sonra 768'e kesilip L2 normalize ediliyor (Matryoshka kesmesi yeniden normalizasyon ister).
  - Bozuk yanıt `unavailable` sayılıyor ve yeniden denenebiliyor.
- **Hat (`services/content/embedding.py`):**
  - Anahtar `content_sha`, yani `sha256(bağlam başlığı + metin)`. Aynı çağrıda aynı içerik bir kez embed ediliyor.
  - Kurumun daha önce aynı model etiketiyle sakladığı vektör yeniden kullanılıyor (ING-053). Arama kurumun kiracı oturumunda ve açık `institution_id` filtresiyle yapılıyor; kurumlar arası paylaşım yok.
  - Toplu çağrının sınırları: en çok 100 metin ve `EMBEDDING_BATCH_TOKENS` tahmini token. Sınırdan uzun bir metin tek başına gidiyor.
  - İki token kovası var: dakikada istek ve dakikada token. Kovalar süreç başına; ayarlar her worker'ın payıdır.
  - Geçici hatalarda (timeout, 429, 5xx) üstel geri çekilme uygulanıyor: 1, 2, 4… sn, üst sınır 60 sn, [yarı, tam] aralığında jitter, `Retry-After` (≤ 300 sn) uyuluyor. Toplam 5 deneme.
  - Kendi bütçemizin reddi (`quota`) ve bütün denemeleri aşan 429, işi `embedding_quota` ile bitiriyor. Diğer kalıcı hatalar iş çalıştırıcısına gidiyor (yeniden deneme, sonra `internal`).
  - Çıkan her vektör yeniden denetleniyor: boyut, sonluluk ve birim uzunluk (1e-6).
  - İlerleme her toplu çağrıdan sonra bildiriliyor (embed edilen / toplam).
- **Model etiketi (ING-052):** `embedding_model = "<model kimliği>@<boyut>"`, örneğin `gemini-embedding-001@768`. Tekrar kullanım yalnız aynı etiketle oluyor. Model değişince her şey yeniden embed ediliyor; karışık model yok.
- **Ayarlar:** `GEMINI_API_KEY` (real modda zorunlu, başlangıçta denetleniyor), `EMBEDDING_REQUESTS_PER_MINUTE=60`, `EMBEDDING_TOKENS_PER_MINUTE=30000`, `EMBEDDING_BATCH_TOKENS=20000`. Varsayılanlar ücretsiz katmanın altında kalacak şekilde temkinli seçildi; üretim değeri OPEN-1 (barındırma) ile birlikte ayarlanacak.
- **Hatta bağlanma:** `embedding` aşaması, kalıcılaştırma ve indeksleme #45'te.

## Bilinen sınırlar ve açık noktalar

- **Toplu çağrı üst sınırı:** belgelerde açıkça yazmıyor; yaygın uygulanan sınır olan 100 kullanılıyor. **OPEN**: ilk canlı koşuda doğrulanacak.
- **Token tahmini:** çevrimdışı ve bilerek fazla sayıyor. Gerçek tokenizer ile kalibrasyon **OPEN** (kullanıcı kararı: şimdilik yapılmıyor). Fazla sayım kovaları güvenli tarafta tutuyor.
- **Canlı test:** `tests/test_gemini_embedding.py::test_live_dimension_and_normalization` (`@pytest.mark.live`). Bu işte koşulmadı (kullanıcı kararı).
- **Kovalar süreç başına:** birden çok worker sınırları paylaşmıyor. Gerekirse Redis'te ortak kova sonraki iş olur.

## Alternatifler

- **Google SDK:** proje kuralına göre kod doğrudan SDK çağırmıyor; tek dış istemci politikası (SEC-080) korunuyor.
- **Tekrar kullanımın kurumlar arası yapılması:** maliyeti biraz daha düşürürdü. Ancak bir kurumun içeriği hakkında başka kuruma yan kanal açar (P3). Reddedildi.
- **Redis'te paylaşılan kova:** şimdilik gereksiz karmaşıklık; tek worker ile başlanıyor.

## Sonuçlar

- Sahte sağlayıcıyla bütün yollar test ediliyor.
- Gerçek modelle doğrulama kullanıcı onayına bağlı.
- Model değişimi göçü (ING-052 ikinci yarısı) ayrı bir iş.
