# Hibrit arama: OR'lu tam metin kolları ve ilk ölçüm

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §2, §4, §13; RAG-010, RAG-011, RAG-030…RAG-034, RAG-120; issue #61

## Bağlam

Spec 03 §4 üç kolu `websearch_to_tsquery` ile tanımlıyordu. Bu fonksiyon kelimeleri AND ile bağlar. Doğal bir soru ise kaynakta geçmeyen kelimeler taşır ("Staj defteri **ne zaman** teslim edilir?"). AND altında tek bir eksik kelime pasajı düşürüyor; tam metin kolları neredeyse hiç aday getirmiyordu. Embedding sağlayıcısı düşükken (Spec 03 §13) arama yalnızca bu kollara kalıyor.

## Ölçüm (CONFIRMED)

Komut: `pytest tests/test_retrieval_turkish.py`. Set `tests/retrieval_set.py`: 20 sentetik yönetmelik pasajı, 50 soru (çekim eki, Türkçe harfsiz, tek harf hatası). Ölçüm sahte embedding ile yapıldı.

| Kollar | hit@1 | hit@5 | recall@20 |
|---|---|---|---|
| Yalnız tam metin, kelimeler AND | 10/50 | 16/50 | 16/50 |
| Yalnız tam metin, kelimeler **OR** | 42/50 | 45/50 | 46/50 |
| Yalnız vektör (sahte embedding) | 48/50 | 50/50 | 50/50 |
| **Hibrit (RRF)** | 46/50 | 49/50 | **50/50** |

Sahte embedding kelime ve harf üçlüsü (trigram) özetinden üretiliyor, yani kendisi de sözcüksel bir model. Bu yüzden buradaki vektör sonucu gerçek Gemini için temsil edici değil. Gerçek sağlayıcıyla ölçüm M8 golden set'te yapılacak (canlı test; kullanıcı onayıyla).

## Karar

- **Tam metin kolları kelimeleri OR ile bağlıyor.** Sıralama `ts_rank_cd` ile; daha çok kelime eşleşen chunk öne geçiyor. Sözlükte bulunmayan her kelimeye en yakın iki sözlük terimi alternatif olarak ekleniyor; özgün kelime kalıyor (RAG-031).
- **Arama metni yalnızca katlanmış kelimelerden kuruluyor.** Tırnak, eksi işareti ve `or/and/not` gibi operatör kelimeleri atılıyor; soru tam metin sözdizimi olarak davranamıyor. Property test, kurulan metnin Postgres'te her zaman geçerli olduğunu doğruluyor.
- **Vektör kolu:** `hnsw.ef_search = 80` ve `hnsw.iterative_scan = relaxed_order` (pgvector 0.8). Filtreli tarama 40'ın altında kalmıyor; dış sorgu sırayı kesin mesafeyle düzeltiyor.
- **Embedding düşükse** arama iki tam metin koluyla sürüyor ve `embedding_unavailable` bayrağı yazılıyor. Kabul eşiği: bu durumda recall@20 ≥ %90; ölçülen 46/50.
- **Ayarlar `config.py`'de:** `SEARCH_ARM_LIMIT=40`, `SEARCH_FUSED_LIMIT=20`, `SEARCH_RRF_K=60`, `SEARCH_EF_SEARCH=80`, `SEARCH_TYPO_SIMILARITY=0.45`. Değişiklik karar kaydıyla yapılıyor.
- **Dil tespiti:**
  - Türkçe harf varsa soru Türkçe.
  - Yoksa iki dilin sık kelimeleri sayılıyor.
  - Eşitlikte botun varsayılan dili kullanılıyor.
- **Soru sınırı 1–1000 karakter:** boş soruya 422 `question_empty`, uzun soruya 422 `question_too_long` dönüyor; metinler TR ve EN.

## Alternatifler

- **Spec'teki gibi AND:** ölçümde tam metin recall@20 16/50. Reddedildi.
- **`plainto_tsquery` ya da elle `to_tsquery`:** websearch zaten operatörsüz kelime listesini güvenle işliyor; ek kazanç yok.

## Sonuçlar

- OR, yaygın kelimeleri taşıyan çok sayıda chunk'ı aday yapar; kol sınırı (40) ve RRF bunu dengeliyor. Gecikme ölçümü (p95 < 80 ms hedefi, Spec 03 §14) M12 yük testinde yapılacak.
- Kol ağırlıkları ve RRF `k` M12 DOE faktörü.
