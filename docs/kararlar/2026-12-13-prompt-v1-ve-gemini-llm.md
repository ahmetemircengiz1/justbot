# Cevap prompt'u v1 ve Gemini LLM adaptörü

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §7, §10; RAG-060…063, RAG-090…093; CON-028; SEC-080; issue #64

## Bağlam

Kapıyı (#63) geçen soru LLM'e gidecek. Prompt'un kaynakları önceliğe göre sunması, kaynak ve soru metninin etiketten kaçamaması, "cevap yok" sözleşmesinin kesin olması ve model parametrelerinin izlenebilmesi gerekiyor.

## Karar

- **Sürümlü dosyalar:** `backend/app/prompts/answer.v1.md` (sistem talimatı), `answer_conflict.v1.md` (çelişki notu) ve `answer_update.v1.md` (duyuru notu).
  - Yer tutucular `string.Template` ile (`$institution` gibi); eksik yer tutucu hata veriyor.
  - İzdeki sürüm `answer.v1`. Eklenen her not kısa bir ek getiriyor: `+c1` çelişki notu v1, `+u1` duyuru notu v1 (`answer.v1+c1+u1`). Kolon 40 karakter; en uzun bileşim testle denetleniyor.
- **Talimat dili İngilizce:** cevap dili ayrıca belirtiliyor ("Answer in Turkish"). Talimat modelin en iyi izlediği dilde; kullanıcıya görünen bir metin değil.
- **Katmanlar:**
  - sistem turu talimatı taşıyor;
  - tek kullanıcı turu `<sources>` ve `<question>` taşıyor;
  - konuşma geçmişi bağımsızlaştırmayla (#66) geliyor;
  - canary M5'te.
- **Canary (SEC-020):** her istekte rastgele 16 harf/rakamlık bir belirteç sistem turuna "gizli referans" olarak gömülüyor ve `AnswerPrompt.canary` ile taşınıyor. Çıktıda görülürse akışı kesen muhafız M5'te; yeri şimdiden v1'de, böylece muhafız eklenince prompt sürümü değişmiyor.
- **Kaynak sırası (RAG-061):** önce kademe (1 → 4); aynı kademede tarihli olan yeniden eskiye, sonra tarihsizler; eşitlikte arama sırası. Numara `[S#]` bu sıraya göre veriliyor. Öncelik kuralı talimatta da yazıyor.
- **Kaçış:**
  - Kaynak metni, soru ve öznitelik değerlerinde `<`, `>` adlı entity'ye (`&lt;`) çevriliyor. Tek başına `&` ve metindeki tırnaklar olduğu gibi kalıyor; "Ar-Ge & Ofis" modele de cevaba da yazıldığı gibi gidiyor. Entity başlangıcı gibi okunan bir `&` (`&lt;`, `&#xab;`) ise `&amp;` oluyor; böylece kaynakta düz metin olarak yazılmış `&lt;` dönüşte `<`'ye çevrilmiyor. Özniteliklerde ve kurum/bot adında `"` de kaçışlı; ad, şablondaki tırnağını kapatıp talimat ekleyemiyor.
  - Model kaynaktan kopyalarken bizim entity'lerimizi de kopyalayabilir. `unescape_model_text` yalnızca bizim ürettiğimiz entity'leri, soldan sağa tek geçişte geri çeviriyor; başkalarına dokunmuyor. Kaçış ve geri çevirme her girdide birbirinin tersi (property test). Cevap gösterilmeden ve dayanak kontrolünden önce #65 bunu uygulayacak. Çıkan metin gerçek `<`/`>` içerebilir. Güvenilmeyen model çıktısı olduğu için çıktı temizleyicisinden geçiyor ve yalnızca sınırlı Markdown'lı metin olarak gösteriliyor, hiçbir zaman HTML olarak değil (RAG-092, SEC-024).
  - Modelin açılı parantez sanabileceği benzerler sayısal referansa (`&#x2329;`) çevriliyor; karakterin anlamı kalıyor ama sayfada parantez olmaktan çıkıyor. Kapsam:
    - NFKC'nin `<`/`>`'ye indirdiği her kod noktası (tam genişlik, küçük biçim; bir test bütün Unicode'u tarayarak listeyi yeniden çıkarıyor);
    - indirgenmeyen parantez biçimleri: açılı tırnaklar, matematik, CJK, süslü, hece ve değiştirici harf parantezleri.
  - Karşılaştırma işaretleri (`≤ ≥ ≪ ≫`) parantez değil; olduğu gibi kalıyor.
  - Öznitelikler tek satıra indiriliyor, uzunlukları sınırlı, `"` kaçışlı.
  - Kontrol ve biçim karakterleri (bidi, sıfır genişlik) atılıyor.
  - Kurum ve bot adı tek satır, böylece talimata satır (sahte kural) ekleyemiyor.
  - Bağlantı yalnızca `safe_url`'den geçerse ekleniyor.
- **Çelişki notları (RAG-062):**
  - **Kayıtlı çelişki:** seçilen kaynaklardan ikisi arasında kayıtlı bir çelişki varsa çelişki notu ekleniyor. Kaydı üreten tespit (ING-060) henüz yok; orkestratör (#68) eldeki kayıtları veriyor.
  - **Duyuru ve daha eski kaynak:** tarihli bir duyuru, daha eski ya da tarihsiz bir kaynakla birlikte seçildiyse duyuru notu ekleniyor. Duyurunun eskisini değiştirip değiştirmediği iki metni okumadan bilinemiyor. Not bu yüzden koşullu: "değiştiriyorsa ikisini de tarihleriyle ver, değiştirmiyorsa bu nottan söz etme".
- **Tarihler (RAG-063):** kaynak tarihi `CONTENT_TIMEZONE` (varsayılan `Europe/Istanbul`) takvim günü olarak veriliyor. İstanbul'da gece yarısı UTC'de önceki günün 21:00'i; UTC günü bir gün erken gösterirdi. Bilinmeyen bölge adı başlangıçta hata veriyor.
- **`<<NO_ANSWER>>` (RAG-091):**
  - İşaret cevabın **başında ya da sonunda** geçerse cevap verilmiyor; yarım bir cevap işaretle bitse bile gösterilmiyor (P2).
  - Büyük/küçük harf, iç boşluk, Markdown vurgusu, kod tırnağı ve Markdown kaçışlı alt çizgi (`NO\_ANSWER`) da sayılıyor.
  - Ortada geçen işaret ve entity biçimi (`&lt;&lt;…`) sayılmıyor. Modelin işareti sistem turundan, kaçışsız öğreniyor; entity biçimi ancak işareti alıntılayan bir kaynaktan gelir. Böyle bir kaynak doğru, atıflı bir cevabı rete çeviremiyor.
  - Yerine yerelleştirilmiş ret gidiyor, `refusal_reason = model_no_answer`.
- **Model parametreleri (RAG-093):**
  - Sıcaklık sağlayıcının önerisi: 1.0.
  - Düşünme seviyesi `minimal`; spec'teki "sağlayıcı önerisinden başla" kuralından bilinçli sapma. Gemini'de düşünme token'ları `maxOutputTokens`'a sayılıyor, varsayılan seviye 300/700 bütçesini cevaptan önce tüketebilir. Kaynaktan cevap çıkarmak derin akıl yürütme istemiyor; TTFT de düşük kalıyor.
  - `max_output_tokens` j1'de 300, diğer hatlarda 700.
  - Hepsi config'den geliyor, değerlendirmeyle sabitlenecek (AÇIK-kalibrasyon).
  - Hiç metin üretmeden biten akış (bütçe düşünmeye gittiyse) `empty` hatası sayılıyor; boş cevap gösterilmiyor. Aynı çağrı aynı biçimde biteceği için `empty` yeniden denenmiyor.
  - Hata durum kodundan geliyor: gövdesi gelmese ya da yarıda kesilse de tür ve `Retry-After` korunuyor.
  - Gemini yanlış ya da iptal edilmiş anahtara 400 dönüyor. Gövdedeki hata kodu (`API_KEY_INVALID`, `UNAUTHENTICATED`, `PERMISSION_DENIED`) `auth` sayılıyor; gövde yalnızca bu kod için okunuyor, loglanmıyor.
  - Sağlayıcıyı beklemenin bütün çağrı için tek bir bütçesi var (`LLM_STREAM_TIMEOUT_SECONDS`, 30 sn). Başlıkların beklenmesi, hata gövdesinin okunması ve her olay için beklenen süre bu bütçeden düşüyor. Tüketicinin olaylar arasında geçirdiği süre (cümle tamponu, yavaş istemci) düşmüyor; o süre sağlayıcının değil.
  - Metin iletildikten sonraki hata `partial` işaretleniyor ve yeniden denenmiyor; yeniden deneme cevabın başını ikinci kez gönderirdi. İstemcinin okuma başına zaman aşımı, baytları yavaş yavaş gönderen bir karşı tarafı durduramaz.
  - Yarıda biten çağrının (boş cevap, engel, bağlantı kopması) o ana kadar faturalanan token'ları hatayla birlikte (`ProviderError.usage`) dönüyor; bütçe defteri (SEC-063) onları da yazabiliyor. Sağlayıcı sayı bildirmemişse değer `None` (bilinmiyor), sıfır değil; başarılı bitişte (`Finished.usage`) de aynı. Defter o zaman tahminini yazar.
  - Bitiş, akış kapandıktan sonra bildiriliyor: son kullanım bilgisi bitiş sebebinden sonraki bir olayda gelebilir. Bitişten sonra gelen metin yok sayılıyor.
- **Tarih karşılaştırması:** saklanan tarihler `timestamptz`. Bölgesi olmayan bir değer UTC sayılıyor, sunucunun saati değil; bölgeli ve bölgesiz değerler birlikte sıralanabiliyor.
  - `zoneinfo`'nun Windows'ta sistem bölge veritabanı yok; `tzdata` bağımlılığı eklendi (Apache-2.0).
  - `GenerationConfig.trace_params()` izde saklanacak değerleri veriyor.
  - `query_traces`'te bunlar için bir kolon yok: izi yazan orkestratör (#68), kolonu migration'la birlikte ekleyecek.
- **Gemini adaptörü:**
  - `streamGenerateContent?alt=sse`, paylaşılan dış istemci üzerinden; anahtar başlıkta.
  - Akış satır satır okunuyor. Satır 256 KiB, akış 1 MiB ile sınırlı. Son olay satır sonu olmadan gelirse de okunuyor.
  - Bozuk olay, birden fazla aday ya da bitiş sebebi olmadan kapanan akış hata.
  - "Düşünce" parçaları hiçbir zaman iletilmiyor.
  - Güvenlik engeli: metinden önce gelirse `blocked` hatası; metinden sonra gelirse akış `finish_reason=blocked` ile bitiyor, böylece #65 tamponladığını geri çekebiliyor.
  - Hata gövdesi okunup atılıyor, loglanmıyor (anahtar yankısı olabilir).

## Alternatifler

- **Türkçe talimat:** kullanıcı Türkçe soruyor, ama talimat kullanıcıya görünmüyor. İngilizce talimat ve açık cevap dili, iki dil için tek dosya demek.
- **Kaynakları JSON olarak vermek:** kaçış daha basit olurdu, ama spec'teki `<source>` biçimi ve `[S#]` atfı modelde daha iyi izleniyor. Kaçış kurallı ve property testli.
- **Yalnızca tam `<<NO_ANSWER>>`'ı saymak:** model işareti metnin sonuna eklerse yarım cevap gösterilirdi. Bunun yerine işaretin herhangi bir yerde geçmesi sayılıyor.
- **Resmî Gemini SDK'sı:** ağ çağrısı tek istemciden (SEC-080) ve sınırlı okumayla yapılmalı; SDK kendi istemcisini kuruyor.

## Sonuçlar

- Prompt değişikliği = yeni sürüm dosyası; eskisi silinmez.
- Canlı test ve kalibrasyon kullanıcı onayıyla; parametreler o koşuda sabitlenir.
- Cümle tamponlu akış ve dayanak kontrolü #65'te, orkestratör ve iz #68'de.

## Ek (inceleme 13–14)

- Kullanım yalnız istem sayısı ve bir çıktı sayısı birlikte bildirildiğinde biliniyor. Yalnız istem sayısı taşıyan erken olay "bilinmiyor" sayılıyor ve son tam bildirim korunuyor.
- Bitiş olayından sonra yalnız son kullanım bildirimi için okunuyor. Bu sırada bağlantı hatası, süre aşımı ya da boyut aşımı olursa tamamlanmış cevap geri çekilmiyor; `Finished` bilinen kullanımla dönüyor, olay loglanıyor.
- `LLM_THINKING_LEVEL` bir Gemini 3 parametresi. Model kimliği `gemini-3` ile başlamıyorsa ayarlar yüklenirken hata veriliyor. Boş bırakılırsa alan gönderilmiyor.
- `FakeLLM` gerçek adaptörün hata sözleşmesine uyuyor: metinden sonraki hata `partial`, metinsiz cevap `EMPTY`; her çağrı kendi hata nesnesini alıyor.
- Engelleme taşıyan olaydaki metin hiç iletilmiyor; daha önce iletilmiş metin varsa akış `blocked` ile bitiyor.
- Gemini 3 Pro yalnız `low`/`high` alıyor. Düşünme düzeyi ile model uyumu ayarlar yüklenirken değil, LLM adaptörü kurulurken (`build_llm` → `check_thinking_level`) denetleniyor; LLM çağırmayan süreçler (ingestion worker'ı) uyumsuz bir çift yüzünden açılmaz hale gelmiyor.
- Açılmış bir akışın içinde gelen hata olayı (`data: {"error": …}`) kodu üzerinden türe çevriliyor (429 → `rate_limited`, anahtar hatası → `auth`, …). Metinden sonra gelirse `partial`.
- Model hiçbir şey üretmeden reddedilen çağrı (hata durum kodu, bağlantı kurulamaması, giden istek engeli) kullanımı **bilinen sıfır** (`TokenUsage(0, 0)`) taşıyor; faturalanmıyor. İstek gönderildikten sonraki ağ hatası "bilinmiyor" (`None`) olarak kalıyor.
- Tarihsiz duyuru prompt'ta duyuru olarak işaretlenmiyor: model, elinde olmayan bir tarihi vermeye zorlanmıyor (RAG-063, P2).
- Spec 03 RAG-062'nin son cümlesi bu kayda göre güncellendi: duyuru notu, çelişki *olabilecekken* ekleniyor.
