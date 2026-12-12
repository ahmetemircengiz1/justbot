# Hibrit arama: OR'lu tam metin kolları ve ilk ölçüm

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §2, §4, §13; RAG-010, RAG-011, RAG-030…RAG-034, RAG-120; issue #61

## Bağlam

Spec 03 §4 tam metin kollarını `websearch_to_tsquery` ile tanımlıyordu. Bu fonksiyon kelimeleri AND ile bağlar. Doğal bir soru ise kaynakta geçmeyen kelimeler taşır ("Staj defteri **ne zaman** teslim edilir?"). AND altında tek bir eksik kelime pasajı düşürüyor; tam metin kolları neredeyse hiç aday getirmiyordu. Embedding sağlayıcısı düşükken (Spec 03 §13) arama yalnızca bu kollara kalıyor.

Ölçümler code review düzeltmelerinden sonra yenilendi.

## Ölçüm (CONFIRMED)

Komut: `pytest tests/test_retrieval_turkish.py`. Set `tests/retrieval_set.py`: 20 sentetik yönetmelik pasajı, 50 soru (çekim eki, Türkçe harfsiz, tek harf hatası). Ölçüm sahte embedding ile yapıldı.

| Kollar | hit@1 | hit@5 | recall@20 |
|---|---|---|---|
| Yalnız tam metin, kelimeler AND | 10/50 | 16/50 | 16/50 |
| Yalnız tam metin, kelimeler **OR** | 46/50 | 48/50 | 48/50 |
| Yalnız vektör (sahte embedding) | 48/50 | 50/50 | 50/50 |
| **Hibrit (RRF)** | 48/50 | 50/50 | **50/50** |

Sahte embedding kelime ve harf üçlüsü (trigram) özetinden üretiliyor, yani kendisi de sözcüksel bir model. Bu yüzden buradaki vektör sonucu gerçek Gemini için temsil edici değil. Gerçek sağlayıcıyla ölçüm M8 golden set'te yapılacak (canlı test; kullanıcı onayıyla).

## Karar

- **Tam metin kolları kelimeleri OR ile bağlıyor.** Sıralama `ts_rank_cd` ile; daha çok kelime eşleşen chunk öne geçiyor. Sözlükte bulunmayan her kelimeye en yakın iki sözlük terimi alternatif olarak ekleniyor; özgün kelime kalıyor (RAG-031).
- **Türkçe kök kolu sorunun kelimelerini yazıldığı gibi Postgres'e veriyor.** `tsv` Türkçe harfleri koruyor; katlanmış kelimenin kökü ("ogrenc") hiçbir zaman "öğrenc" ile eşleşmiyor. Küçük harfe çevirmeyi de Postgres yapıyor, `tsv`'yi nasıl çevirdiyse öyle ("ISPARTA" ↔ "Isparta"; Python'un Türkçe çevirisi "ısparta" verirdi). Katlanmış kol katlanmış kelimeleri kullanıyor. İkisi de code review bulgusu, testli.
- **Soru kelimeleri tam metin kollarına girmiyor** ("ne", "nasıl", "what", "is"): çoğu chunk'ta geçip kolun 40 yerini dolduruyorlar. Sorunun bütün kelimeleri soru kelimesiyse hepsi kalıyor. Postgres'in `turkish` yapılandırması Türkçe olanları zaten atıyor, İngilizceleri atmıyor.
- **Soruyu Postgres bölüyor:** tam metin kolları sorunun sözcüklerini (lexeme) pasajın vektörünü kuran aynı ayrıştırıcı ve yapılandırmayla alıyor (`to_tsvector('turkish', soru)`, `to_tsvector('simple', katlanmış soru)`). E-posta ("ogr-isleri@sdu.edu.tr"), host, ondalık sayı, tarih ve "2024-2025" (→ '2024', '-2025') pasajdakiyle birebir aynı bölünüyor. Önce Python regex'iyle Postgres'i taklit etmek denendi; her turda yeni bir biçim (tireli e-posta, yıl aralığı) kaçtı.
- **Her sözcük tırnaklı olarak tsquery'ye giriyor** (`tsquery_text`, `CAST(... AS tsquery)`): "-2025", "!", ":*", "<->" ya da "or" hiçbir zaman operatör olmuyor; "not" (sınav notu) sıradan bir sözcük. `websearch_to_tsquery` artık kullanılmıyor. Property test: kurulan tsquery her girdide ayrıştırılıyor ve yalnızca kendi sözcükleriyle eşleşiyor.
- Tarih ve sayılara (işaretli olanlar dahil, "-2026") yazım düzeltmesi yapılmıyor.
- **Katlanmış kol başlığı da arıyor:** `text_folded` artık katlanmış "bağlam başlığı + metin" (ING-037 güncellendi). Önceden başlıktaki kelimeler ("Yatay Geçiş") Türkçe harfsiz yazılınca hiçbir kolda bulunmuyordu. Değişiklik yalnızca yeni indekslenen chunk'lara uygulanıyor; geriye dönük doldurma (backfill) yok. `fold` Python'da; SQL'de kopyası onunla ayrışır. Hiçbir ortamda üretim ya da hazırlık verisi yok; yerel geliştirme veritabanındaki belgeler yeniden yüklenmeli (yeni sürüm ya da sil-yükle). İlk gerçek kurulumdan önce bu not geçersizleşiyor.
- **Dil tespiti oylama ile:**
  - Her dilin sık kelimeleri birer oy.
  - Türkçe harfli her kelime Türkçeye bir oy. Cümle içinde büyük harfle başlayan kelimeler (özel isim: "Süleyman Demirel Üniversitesi") oy vermiyor.
  - Türkçe ile çakışan İngilizce kelimeler sayılmıyor ("a", "on", "is", "can", "i"): katlanınca Türkçe ek, sayı ya da isim oluyorlar.
  - Eşitlikte botun varsayılan dili kullanılıyor.
- **Bütün kollar düşerse** arama 503 `search_unavailable` veriyor (TR + EN mesaj); ham veritabanı hatası dışarı çıkmıyor.
- **Arama metninde yalnızca tam kelimeler var.** Sözlükten gelen bir alternatif "-1234" gibi bir sözcükse atılıyor; aksi hâlde NOT operatörü olarak okunur ve neredeyse her chunk'la eşleşirdi.
- **Soru kelimelerine yazım düzeltmesi yok.** "için", "neden", "nedir" gibi kelimeler sözlükte olmasa da yazım hatası değil; aksi hâlde "neden" → "nedenle" gibi alakasız alternatifler kolu dolduruyordu.
- **Vektör kolu yalnızca aynı modelin vektörlerini karşılaştırıyor** (`embedding_model` = sağlayıcı etiketi, ING-052). Model değişince eski vektörler kıyaslanmıyor; yeniden embedding gelene kadar o chunk'lar yalnız tam metin kollarından bulunuyor.
- **Arama metni yalnızca kelimelerden kuruluyor.** Tırnak, eksi işareti ve `or/and/not` gibi operatör kelimeleri atılıyor; soru tam metin sözdizimi olarak davranamıyor. Property test, kurulan metnin Postgres'te her zaman geçerli olduğunu doğruluyor.
- **Vektör kolu:** `hnsw.ef_search = 80` ve `hnsw.iterative_scan = relaxed_order` (pgvector 0.8). Filtreli tarama 40'ın altında kalmıyor; dış sorgu sırayı kesin mesafeyle düzeltiyor.
- **Embedding düşükse** arama iki tam metin koluyla sürüyor ve `embedding_unavailable` bayrağı yazılıyor. Kabul eşiği: bu durumda recall@20 ≥ %90; ölçülen 48/50. Herhangi bir kol hata verirse (zaman aşımı, eski pgvector) diğerleri cevaplıyor; bayrak `vector_unavailable`, `text_unavailable` ya da `folded_unavailable`. Tam metin kollarının bağlantısı açılamazsa da vektör sonucu korunuyor. Yalnızca bütün kollar düşerse arama hata veriyor (kesinti, boş sonuç değil).
- **Ayarlar `config.py`'de:** `SEARCH_ARM_LIMIT=40`, `SEARCH_FUSED_LIMIT=20`, `SEARCH_RRF_K=60`, `SEARCH_EF_SEARCH=80`, `SEARCH_TYPO_SIMILARITY=0.45`. Değişiklik karar kaydıyla yapılıyor.
- **Soru sınırı 1–1000 karakter:** boş soruya 422 `question_empty`, uzun soruya 422 `question_too_long` dönüyor; metinler TR ve EN.

- **Soru embedding'inin kendi bütçesi var:** `SEARCH_QUERY_EMBEDDINGS_PER_MINUTE` (varsayılan 120), API süreci başına. İndeksleme worker'ının kovasından (ING-051) ayrı. Bütçe dolunca soru beklemiyor; vektör kolu atlanıyor, bayrak `embedding_rate_limited`, tam metin kolları cevaplıyor. Süreçler arası ortak (Redis) sağlayıcı kotası OPEN: orkestratörle (#68) ve M12 yük testiyle ele alınacak.
- **Soru embedding'i tam metin kollarıyla paralel çalışıyor** ve süresi sınırlı: `SEARCH_EMBEDDING_TIMEOUT_MS` (varsayılan 1000 ms). Bu bir üst sınır; Spec 03 §14'teki 250 ms p95 hedefi M12'de ölçülecek (OPEN). Sınır aşılırsa vektör kolu düşüyor, bayrak `embedding_unavailable`. Beklerken hiçbir veritabanı bağlantısı tutulmuyor.
- **Soru kelimeleri dile göre:** İngilizce bir soruda katlanınca Türkçe olan kelimeler ("is" = iş, "on" = on, "can", "a", "an", "at", "i") de aramadan çıkıyor. Türkçe bir soruda kalıyorlar ("is yeri").
- **Bağlantı sayısı:** bir arama aynı anda en çok 2 bağlantı kullanıyor: vektör kolu bir bağlantıda, iki tam metin kolu (ve yazım düzeltme) art arda ikinci bağlantıda, her biri kendi savepoint'inde. Ardından son okuma için 1 bağlantı. Havuz boyutunun eşzamanlı sohbet yüküne yetip yetmediği M12 yük testinde ölçülecek (OPEN).
- **Platform koleksiyonları (ING-111) henüz aranmıyor.** Spec 03 §4 arama kümesine botun açtığı platform koleksiyonlarını da katıyor. Fakat botu koleksiyona bağlayan tablo ve koleksiyon yönetimi M10'da geliyor; şu an hiçbir bot koleksiyon açamıyor. Birleşim (UNION) o issue'da `_searchable` filtresine eklenecek ve aynı testlerle kilitlenecek.

## Alternatifler

- **Spec'teki gibi AND:** ölçümde tam metin recall@20 16/50. Reddedildi.
- **`websearch_to_tsquery` / `plainto_tsquery` ile OR'lu metin:** sözcükleri Python'da ayırmak gerekiyordu ve Postgres'in ayrıştırıcısıyla uyuşmadı (tireli e-posta, yıl aralığı); "-" ile başlayan sözcük olumsuzlama oldu. Reddedildi.

## Sonuçlar

- OR, yaygın kelimeleri taşıyan çok sayıda chunk'ı aday yapar; kol sınırı (40) ve RRF bunu dengeliyor. Gecikme ölçümü (p95 < 80 ms hedefi, Spec 03 §14) M12 yük testinde yapılacak.
- Kol ağırlıkları ve RRF `k` M12 DOE faktörü.
