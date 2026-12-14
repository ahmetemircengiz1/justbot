# Kota defteri (SEC-063)

## Bağlam

SEC-063'e göre her ücretli çağrıdan (LLM, embedding) önce tahmini token ayrılmalı, çağrıdan sonra gerçek değerle düzeltilmeli, ayrılamazsa çağrı yapılmamalı. Üç bütçe var: bot günlük, kurum aylık, platform günlük. Bütçenin %80'inde Owner'a bildirim gidiyor. RAG §13 bütçe modu: yeni üretim yok; önbellek isabetleri ve yalnız-arama modu çalışıyor. Orkestratör ve embedding hattı `ProviderError(QUOTA)` türünü zaten tanıyordu (`token_budget`, `embedding_quota`).

## Karar

- **Defter Redis'te** (`app/services/limits/quota.py`).
  - Tek bir Lua betiği üç bütçeyi birlikte denetleyip yazıyor: ya hepsine ya hiçbirine. Eşzamanlı rezervasyonlar tavanı aşamıyor.
  - Sayaç anahtarı dönemi taşıyor (`quota:bot:<id>:YYYY-MM-DD`, `quota:institution:<id>:YYYY-MM`, `quota:platform:YYYY-MM-DD`). Dönemler içerik saat diliminde (`CONTENT_TIMEZONE`).
  - Sayaçlar dönem bitiminden bir gün sonra siliniyor; geç gelen bir düzeltme yine aynı döneme yazılıyor.
- **Sağlayıcı sarmalayıcıları.** `MeteredLLM` ve `MeteredEmbedding` portun kendisini sarıyor; böylece her çağrı yolu, yeniden denemeler dahil, rezervasyondan geçiyor.
  - Kimin ödeyeceği bağlamdan (`metered(scope)`, ContextVar) okunuyor.
  - Kapsam dışında yapılan çağrı reddediliyor (kapalı başarısız).
- **Tahmin.**
  - LLM: girdi karakter sayısı / 3, artı çıktı tavanı (`max_output_tokens`). Bu, çağrının faturalayabileceği en çok miktar.
  - Embedding: karakter sayısı / 3. Sağlayıcı kullanım bildirmediği için tahmin olduğu gibi kalıyor.
- **Düzeltme.**
  - Akış biterse bildirilen kullanım yazılıyor.
  - Hata bir sayı taşıyorsa o sayı yazılıyor.
  - Kullanım bilinmiyorsa tahmin kalıyor, hiçbir zaman sıfır yazılmıyor. Bu durumlar: sağlayıcı sayı vermedi, istemci ayrıldı, akış yarıda bırakıldı, 503.
  - Düzeltme `asyncio.shield` altında koşuyor; istek iptal edilse de tamamlanıyor.
- **Reddetme.**
  - Bütçe doluysa çağrı yapılmıyor ve `ProviderError(QUOTA)` dönüyor.
  - Redis yoksa da aynısı oluyor (SEC-065).
  - Sohbette bu `token_budget` (bütçe modu), yüklemede `embedding_quota` oluyor.
- **Uyarı.**
  - Yalnız düzeltme adımında, yani faturalanan toplamla veriliyor; tahmin tek başına uyarı vermiyor.
  - Dönem başına bir kez: `SET NX` bayrağı dönemle birlikte siliniyor.
  - Kurum ve bot bütçesinde kurumun Owner'larına TR+EN e-posta gidiyor.
  - Platform bütçesi kuruma gönderilmiyor; operatör alarmı olarak `quota_platform_warning` loglanıyor.
  - Bildirim başarısız olursa çağrı bozulmuyor.
- **Bütçe değerleri.**
  - Kurum: `institutions.monthly_token_budget`; 0 ise platform varsayılanı (`QUOTA_INSTITUTION_MONTHLY_TOKENS`).
  - Bot: kendi `daily_token_budget` ayarı (pozitif tam sayı) `QUOTA_BOT_DAILY_TOKENS_MAX` ile kırpılıyor; yoksa `QUOTA_BOT_DAILY_TOKENS`.
  - Platform: `QUOTA_PLATFORM_DAILY_TOKENS`.
  - Başlangıç değerleri yapılandırmada; fiyat ve trafik bilindiğinde güncellenecek.
- **Bağlama.**
  - Yükleme hattı bu PR'da bağlandı: worker deftere Redis ile bağlanıyor, embedding aşaması belgenin botu ve kurumu adına rezervasyon yapıyor. Defter yoksa yükleme aşamaları kurulmuyor; işler `internal` ile bitiyor.
  - Sohbet ucu M6'da bağlanacak: `MeteredLLM` ve `MeteredEmbedding` ile istek başına `metered(scope)`.

## Alternatifler

- **Postgres'te defter satırı:** kalıcı ve denetlenebilir. Ama her çağrıda bir satır kilidi gerekiyor; sıcak yolda kilit çekişmesi ve gecikme yaratıyor. Redis zaten sınırlar için zorunlu ve kapalı başarısız. Kalıcı kullanım raporu M7'de izlerden (`query_traces`) üretilecek.
- **Yalnız çağrı sonrası sayma:** eşzamanlı çağrılar bütçeyi aşar. SEC-063 rezervasyon istiyor.
- **Orkestratör içinde sayma:** yeniden denemeyi, yoğunlaştırmayı (condense), genişletmeyi (expand) ve yüklemeyi ayrı ayrı ele almak gerekirdi. Port sarmalayıcısı hepsini tek yerde kapsıyor.

## Sonuçlar

- Tahmin çıktı tavanını içerdiği için bütçe dolmaya yakınken bazı çağrılar, gerçekte sığacak olsalar da reddediliyor. Bu güvenli taraf.
- Redis verisi kaybolursa o dönemin sayaçları sıfırlanıyor; platform tavanı yine de günlük olarak sınırlıyor.
- Embedding için sağlayıcı sayısı olmadığından tahmin kalıcı; karakter/3 Türkçe metinde fazla sayıyor (güvenli taraf).

## Ek inceleme 1

İlk tur 3 bulgu verdi, hepsi düzeltildi.

1. **Redis kesintisi geçici.** `LedgerUnavailable` QUOTA türünde bir hata. Sohbette bütçe modu gibi davranıyor ve sağlayıcı hatası sayılmıyor (devre kesici etkilenmiyor). Yükleme işinde ise yeniden deneniyor; `embedding_quota` ile bitmiyor.
2. **Uyarı faturalanan toplamdan.** Her bütçenin ayrı bir "faturalanan" sayacı var; yalnız düzeltmeler ona yazıyor. Uyarı bu sayaçtan veriliyor. Sürmekte olan çağrıların tahminleri hiçbir zaman uyarı tetiklemiyor; tavan denetimi yine rezervasyonlarla yapılıyor.
3. **Reddedilen deneme ücretsiz.** Sağlayıcı işe başlamadan reddettiyse (429, 4xx) ve çıktı gönderilmediyse düzeltme sıfır. 5xx, zaman aşımı ya da yarıda kesilen akışta ücretlendirilip ücretlendirilmediği bilinmiyor; tahmin kalıyor, hiçbir zaman sıfır yazılmıyor.

## Ek inceleme 2

İkinci tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Defter kesintisi belgenin ortasında.** `LedgerUnavailable` artık embedding hattının kendi yeniden deneme döngüsünde bekleniyor (geri çekilmeyle, sağlayıcı aksaması gibi). Böylece o ana kadar hesaplanmış partiler kaybolmuyor ve tekrar ödenmiyor. Ancak son denemeden sonra iş yeniden deneniyor.
   - **Kabul edilen sınır:** belgenin ortasında bütçe dolarsa iş `embedding_quota` ile bitiyor. Belge sonradan yeniden yüklendiğinde önceki partiler yeniden hesaplanıyor, çünkü vektörler yalnız indekslenen parçalarda saklanıyor. Belgeyi baştan bütünüyle rezerve etmek, büyük belgelerde bütçeyi gereksiz yere kilitlerdi.
2. **Sahip başına bildirim.** Her sahibe ayrı gönderiliyor; bir adresin başarısızlığı diğerlerini durdurmuyor. Hata adres olmadan loglanıyor.

## Ek inceleme 3

Üçüncü tur tek bulgu verdi, düzeltildi. Worker'ın sayacı (`QuotaMeter`) artık worker durumunda tutuluyor. Kapanışta veritabanı ve Redis kapatılmadan önce bekleyen düzeltmeler ve bütçe bildirimleri tamamlanıyor (`drain`). Dönem bayrağı ayarlanmış bir uyarı böylece kapanışta kaybolmuyor.
