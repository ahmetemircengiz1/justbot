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
  - Reranker atlandıysa, füzyondaki **tüm** adaylar arasındaki en iyi vektör benzerliği karar veriyor. Bu aday `top_k`'nin dışında da kalabilir.
  - Hiç skor yoksa (embedding ve reranker ikisi de düşük, ama tam metin kolları aday bulmuş) soru `answerability_unknown` bayrağıyla devam ediyor. Uydurmaya karşı koruma üretim aşamasında: model ya kaynak etiketli cevap ya da `<<NO_ANSWER>>` üretmek zorunda (RAG-091), dayanak kontrolü de çalışıyor (RAG-100). Kesinti sırasında her soruyu reddetmek, çalışan tam metin aramasını boşa çıkarırdı.
  - Hiç aday yoksa soru reddediliyor (`low_relevance`).
- **Bot bazında ayar:** bot ayarındaki `answerable_rerank_threshold` ve `answerable_vector_threshold` (0–1) platform değerinin yerine geçiyor (ARC-042). Geçersiz değer (aralık dışı, bool, metin, NaN) yok sayılıyor.
- **Ret cevabı (RAG-051):**
  - yerelleştirilmiş ret metni (TR/EN);
  - botun iletişim bilgisi, boş değilse;
  - en yakın iki **farklı** belgenin başlığı (ve varsa bağlantısı). Sırayı rerank belirliyor, reranker atlandıysa füzyon.

  Bütün parçalar botun kendi kayıtlarından geliyor, sorudan ya da modelden değil. İstemci bunları düz metin olarak gösteriyor.

## Alternatifler

- **Skor yokken reddetmek (fail-closed):** uydurmaya karşı ek koruma sağlamıyor, çünkü üretim aşamasının denetimleri zaten var; kesinti boyunca da bütün soruları cevapsız bırakıyor. Reddedildi.
- **Rerank ve vektör skorlarının ağırlıklı birleşimi:** iki ölçeği birlikte kalibre etmek gerekirdi ve spec'te yok. Reddedildi; M12 DOE'de faktör olabilir.

## Sonuçlar

- Eşik değişikliği bu kayda ek bir karar kaydıyla yapılıyor (EVL-020). Kalibrasyon M8'de yapılacak, sonuçları `docs/perf/` ya da eval raporunda olacak.
- Kapının "LLM çağrılmaz" garantisi orkestratörde (#68) testle kilitlenecek; bu PR yalnızca kararı veriyor.
