# Cevap prompt'u v1 ve Gemini LLM adaptörü

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §7, §10; RAG-060…063, RAG-090…093; CON-028; SEC-080; issue #64

## Bağlam

Kapıyı (#63) geçen soru LLM'e gidecek. Prompt'un kaynakları önceliğe göre sunması, kaynak ve soru metninin etiketten kaçamaması, "cevap yok" sözleşmesinin kesin olması ve model parametrelerinin izlenebilmesi gerekiyor.

## Karar

- **Sürümlü dosyalar:** `backend/app/prompts/answer.v1.md` (sistem talimatı) ve `answer_conflict.v1.md` (çelişki notu).
  - Yer tutucular `string.Template` ile (`$institution` gibi); eksik yer tutucu hata veriyor.
  - İzdeki sürüm `answer.v1`; çelişki notu eklendiğinde `answer.v1+answer_conflict.v1`.
- **Talimat dili İngilizce:** cevap dili ayrıca belirtiliyor ("Answer in Turkish"). Talimat modelin en iyi izlediği dilde; kullanıcıya görünen bir metin değil.
- **Katmanlar:**
  - sistem turu talimatı taşıyor;
  - tek kullanıcı turu `<sources>` ve `<question>` taşıyor;
  - konuşma geçmişi bağımsızlaştırmayla (#66) geliyor;
  - canary M5'te.
- **Kaynak sırası (RAG-061):** önce kademe (1 → 4); aynı kademede tarihli olan yeniden eskiye, sonra tarihsizler; eşitlikte arama sırası. Numara `[S#]` bu sıraya göre veriliyor. Öncelik kuralı talimatta da yazıyor.
- **Kaçış:**
  - Kaynak metni, soru ve öznitelik değerlerinde `&`, `<`, `>` entity'ye çevriliyor. Modelin köşeli parantez sanabileceği benzerler de çevriliyor: tam genişlik, küçük biçim, tek açılı tırnak, CJK açılı parantez.
  - Öznitelikler tek satıra indiriliyor, uzunlukları sınırlı, `"` kaçışlı.
  - Kontrol ve biçim karakterleri (bidi, sıfır genişlik) atılıyor.
  - Kurum ve bot adı tek satır, böylece talimata satır (sahte kural) ekleyemiyor.
  - Bağlantı yalnızca `safe_url`'den geçerse ekleniyor.
- **Çelişki notu (RAG-062):** yalnızca seçilen kaynaklardan ikisi arasında kayıtlı bir çelişki varsa ekleniyor. Çelişki kaydını üreten tespit (ING-060) henüz yok; orkestratör (#68) eldeki kayıtları veriyor.
- **`<<NO_ANSWER>>` (RAG-091):**
  - İşaret cevabın **herhangi bir yerinde** geçerse (büyük/küçük harf ve boşluk farkı dahil) cevap verilmiyor; yarım bir cevap işaretle bitse bile gösterilmiyor (P2).
  - Yerine yerelleştirilmiş ret gidiyor, `refusal_reason = model_no_answer`.
- **Model parametreleri (RAG-093):** başlangıç değerleri sağlayıcının önerisi: sıcaklık 1.0, düşünme seviyesi modelin varsayılanı. `max_output_tokens` j1'de 300, diğer hatlarda 700. Hepsi config'den geliyor, değerlendirmeyle sabitlenecek (AÇIK-kalibrasyon).
  - `GenerationConfig.trace_params()` izde saklanacak değerleri veriyor.
  - `query_traces`'te bunlar için bir kolon yok: izi yazan orkestratör (#68), kolonu migration'la birlikte ekleyecek.
- **Gemini adaptörü:**
  - `streamGenerateContent?alt=sse`, paylaşılan dış istemci üzerinden; anahtar başlıkta.
  - Akış satır satır okunuyor. Satır 256 KiB, akış 1 MiB ile sınırlı.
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
