# Cevaplanabilirlik kapısı: başlangıç eşikleri ve skor yokken davranış

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi (eşikler kalibrasyona kadar geçici)
- **İlgili:** Spec 03 §6 (RAG-050, RAG-051), Spec 06 §4, ARC-042, EVL-020; issue #63

## Bağlam

RAG-050'ye göre en iyi rerank skoru `τ_answerable` altındaysa (reranker yoksa en iyi vektör benzerliği `τ_vec` altındaysa) LLM çağrılmıyor ve soru reddediliyor. Eşikler dev golden set'te kalibre edilecek (M8: doğru ret ≥ %95, yanlış ret ≤ %10). Kalibrasyona kadar başlangıç değerleri gerekiyor. Spec ayrıca iki skorun da olmadığı durumu (embedding ve reranker birlikte düşük) tanımlamıyor.

## Karar

- **Başlangıç değerleri:** `ANSWERABLE_RERANK_THRESHOLD=0.1`, `ANSWERABLE_VECTOR_THRESHOLD=0.6`. Ölçülmüş değerler değiller, kalibrasyona kadar varsayım:
  - rerank skoru, `bge-reranker-v2-m3` logit'inin sigmoid'i (0–1). İlgisiz çiftler genellikle 0,01'in altında kalıyor; 0,1 yanlış reddi düşük tutmak için temkinli bir alt sınır;
  - 0,6, `gemini-embedding-001` (768) kosinüs benzerliği için kaba bir orta değer.
- **Hangi skor karar veriyor:**
  - Reranker cevap verdiyse en iyi rerank skoru karar veriyor. Vektör benzerliği yüksek olsa bile düşük rerank skorunu kurtarmıyor; rerank daha isabetli ölçü.
  - Reranker atlandıysa en iyi vektör benzerliği karar veriyor.
  - Her iki durumda da yalnızca LLM'e gidecek adaylara (`top_k`) bakılıyor. Bağlama girmeyen yakın bir chunk, LLM'in bağlamdaki ilgisiz chunk'lardan cevap üretmesine izin vermemeli.
  - Soru vektörü varsa arama her füzyon adayının **tam** benzerliğini son okumada hesaplıyor; adayı hangi kolun bulduğu fark etmiyor (en çok 20 satır). Embedding çalışırken tam metin kollarının bulduğu chunk'lar bu yüzden yalnız-arama moduna düşmüyor.
    - Benzerlik `None` kalıyorsa iki sebep var:
      - soru vektörü yok, ya da pgvector vektörü reddetti (`DataError`, SQLSTATE 22000; örneğin "different vector dimensions"; `similarity_unavailable`). Bu durumda satırlar benzerliksiz yeniden okunuyor. Başka hiçbir hata yeniden denenmiyor (bağlantı, havuz, zaman aşımı, diğer deyim hataları), kesinti olarak tek seferde 503 dönüyor;
      - chunk başka bir embedding modeliyle gömülü (ING-052).

      İkinci durum ING-052'nin geçiş yöntemiyle oluşmuyor: önce arka planda yeniden embedding, sonra atomik geçiş, karışık modelli arama yok. Yöntem atlanırsa ve reranker da kapalıysa eski modeldeki chunk'lar yargılanamıyor, cevap yalnız-arama modunda geliyor. Bu güvenli tarafta kalıyor: uydurma yok, kaynaklar gösteriliyor.
  - Hiç skor yoksa LLM yine **çağrılmıyor**. Bu durum, tam metin kolları aday bulmuş ama embedding düşük ya da bütçesi dolmuş, reranker da kapalı ya da düşükken oluşuyor. Cevap Spec 03 §13'teki yalnız-arama modunda veriliyor: "Şu anda cevap oluşturamıyorum; ilgili kaynaklar:" ve kaynaklar. `refusal_reason = search_only`, bayrak `answerability_unknown`.
    - Gerekçe: reranker isteğe bağlı ve varsayılan kurulumda kapalı. Soruyu geçirseydik, embedding bütçesini dolduran herkes RAG-050'yi kapatabilir ve LLM maliyetini istediği gibi harcatabilirdi.
    - Bunun bedeli: bütçeyi dolduran biri başkalarını yalnız-arama moduna itebilir.
    - Bunu **sınırlamak** (tamamen önlemek değil) için süreç bütçesinin (`SEARCH_QUERY_EMBEDDINGS_PER_MINUTE`, 120) yanında bot başına bir pay var (`SEARCH_QUERY_EMBEDDINGS_PER_BOT_PER_MINUTE`, 30; süreç bütçesinden büyükse ona indiriliyor, başlangıç hatası vermiyor). Süreç bütçesi reddettiğinde botun payından harcanan hak geri veriliyor:
      - payı içindeki bot süreç bütçesinden serbestçe alıyor;
      - payını aşan bot, son 60 saniyede başka bir bot soru sorduysa, yalnızca süreç bütçesi **yedeğin** (kapasitenin yarısı) üstündeyken alabiliyor.
    - Sonuç:
      - tek başına yoğun bir bot bütün bütçeyi kullanabiliyor (örneğin kayıt haftası);
      - başka botlar etkinken yoğun bot yedeğe dokunamıyor, yedek o botlara kalıyor;
      - bir taşkından **sonra** ilk kez gelen bot, bütçe dolana kadar (dakikada süreç bütçesi kadar) yalnız-arama modunda kalabiliyor. Kabul edilen bedel bu.
    - Birçok botu aynı anda boğan bir saldırı yine bütçeyi bitirebilir. Buna karşı asıl koruma istemci başına hız sınırı (Spec 04, hız sınırı katmanı). Süreçler arası ortak kota orkestratörde (#68) ele alınacak.
    - NaN benzerlik (pgvector'da sıfır normlu vektör) karşılaştırmaya girmiyor.
  - Hiç aday yoksa soru reddediliyor (`low_relevance`).
- **Bot bazında ayar:** bot ayarındaki `answerable_rerank_threshold` ve `answerable_vector_threshold` yalnızca **daha sıkıysa** (platform değeri ile 1 arası) platform değerinin yerine geçiyor (ARC-042). Bir bot kapıyı gevşetemiyor; gevşetmek, platform değerini karar kaydıyla değiştirmek demek (EVL-020). Geçersiz değer (aralık dışı, bool, metin, NaN) yok sayılıyor.
- **Sahte reranker:** skor, sorunun içerik kelimelerinden (katlanmış, en az 3 harf, soru ve durak kelimesi değil; ilk beş harf eşleşmesi, Türkçe ekler için) pasajda bulunanların oranının karesi (0–1). Bu, gerçek modelin davranışına kabaca benziyor: cevabı içeren uzun pasaj yüksek skor alıyor, ilgisiz pasaj sıfıra yakın kalıyor. "kadar", "gibi", "olan" gibi çok sık geçen işlev kelimeleri hiç sayılmıyor. Yine de bu bir yaklaşık model: eşiklerin anlamı gerçek modelle, M8'de kalibre ediliyor. Böylece eşik sahte modda da aşağı yukarı aynı anlama geliyor.
  - Önceki iki tasarım reddedildi:
    - Jaccard: uzun pasajlarda eşiğin çok altında kaldığı için her soruyu reddettiriyordu;
    - trigram kapsaması: ortak trigramlar yüzünden ilgisiz her soruyu geçiriyordu.
- **Ret cevabı (RAG-051):**
  - yerelleştirilmiş ret metni (TR/EN);
  - botun iletişim bilgisi, boş değilse;
  - en yakın iki **farklı** belgenin başlığı (ve varsa bağlantısı). Sırayı rerank belirliyor, reranker atlandıysa füzyon.

  Bütün parçalar botun kendi kayıtlarından geliyor, sorudan ya da modelden değil. İstemci bunları düz metin olarak gösteriyor.
  - Bağlantı yalnızca host'u olan bir `http(s)` adresiyse geçiyor.
  - Şunlar düşürülüyor:
    - `javascript:` ve `data:` gibi şemalar;
    - boşluk ya da kontrol karakteri içeren adresler;
    - kullanıcı bilgili adresler (`https://uni.edu.tr@başka.example/`);
    - ASCII olmayan host'lar (homograf). Punycode (`xn--`) adresler geçiyor;
    - görünmez biçim karakterleri (yön çevirme, sıfır genişlik) içeren adresler;
    - ters bölü (`\`) içeren ya da host'unda `%` olan adresler;
    - iç adresler: IP adresi (tarayıcının IPv4 sandığı `127.1`, `0x7f.0.0.1` gibi biçimler dahil), noktasız host ve `localhost` (sondaki nokta yok sayılarak).
  - **Bilinen sınır:** denetim adresin yazılışına bakıyor, DNS çözmüyor. Genel bir DNS adı iç bir adrese çözülebilir (`127.0.0.1.nip.io` gibi). Bu kabul edildi, çünkü:
    - bağlantıyı sunucu değil kullanıcının tarayıcısı açıyor; SSRF değil;
    - `external_url`'yi kurumun kendi editörleri yazıyor;
    - çözümleme yapmak ret yolunu yavaşlatır, sonucu da açılış anında değişebilir.

    Kaynak URL'lerinin yazıldığı yerde (tarayıcı/kaynak ekleme, M5) aynı kurallar ve SEC-081 denetimi uygulanacak. Tarayıcı ters bölüyü `/` gibi okuyor, `urlsplit` okumuyor; denetlenen host ile açılan host farklı olurdu.
- **Yalnız-arama cevabı** (`search_only`): "Şu anda cevap oluşturamıyorum; ilgili kaynaklar:", en iyi üç chunk'ın belge başlığı ve kısa alıntısı (240 karakter), ve botun iletişim bilgisi.

## Alternatifler

- **Skor yokken soruyu LLM'e geçirmek (fail-open):** embedding bütçesini tüketen bir saldırgan kapıyı kapatabilirdi. Reddedildi; yerine yalnız-arama modu var.
- **Skor yokken düz ret:** kullanıcıya hiçbir şey vermiyor. Yalnız-arama modu ilgili kaynakları yine gösteriyor. Reddedildi.
- **Rerank ve vektör skorlarının ağırlıklı birleşimi:** iki ölçeği birlikte kalibre etmek gerekirdi ve spec'te yok. Reddedildi; M12 DOE'de faktör olabilir.

## Sonuçlar

- **Bot bazında eşiği yazma yolu henüz yok.** Okuma tarafı hazır ve testli, botun ayar kaydındaki diğer anahtarlar güncellemede korunuyor. Panelde alan ve API alanı açık: panel bot ayarları işinde eklenecek. O zamana kadar her bot platform değerini kullanıyor. Aynı durum `top_k` (#62) için de geçerli.
- Eşik değişikliği bu kayda ek bir karar kaydıyla yapılıyor (EVL-020). Kalibrasyon M8'de yapılacak, sonuçları `docs/perf/` ya da eval raporunda olacak.
- Kapının "LLM çağrılmaz" garantisi orkestratörde (#68) testle kilitlenecek; bu PR yalnızca kararı veriyor.
