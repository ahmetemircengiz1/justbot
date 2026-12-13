# RAG orkestratörü, izler ve bozulma modları

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §1, §9, §13, §14; RAG-001, RAG-081…083, RAG-120, RAG-130; issue #68

## Bağlam

M4'ün parçaları ayrı ayrı yazıldı: takip sorusu (#66), önbellek (#67), hibrit arama (#61), rerank (#62), cevaplanabilirlik kapısı (#63), prompt ve LLM (#64), cümle tamponlu doğrulama (#65). Bu karar, bir sorunun bu aşamalardan hangi sırayla, hangi hata davranışıyla geçtiğini ve izinin nasıl tutulduğunu belirliyor.

## Karar

- **Sınır:** `services/rag/orchestrator.py` maskeli soruyla başlıyor.
  - **Çağıranın sorumluluğu (sohbet uçları, M6):**
    - kullanım limiti;
    - giriş muhafızı ve PII maskeleme (M5);
    - konuşma kilidi;
    - mesajları ve izi (`write_trace`) aynı işlemde yazmak.
  - **Orkestratör hiçbir yere maskesiz metin yazmıyor.** İz satırı metin değil, yalnız kimlik, skor, sürüm, sayı ve süre tutuyor (SEC-031).
- **Sıra (Spec 03 §1):**
  1. Hazırlık.
  2. Takip sorusu yeniden yazımı. Yeniden yazılan soru `Ask.guard` ile yeniden muhafızdan geçiyor; reddedilirse özgün soru kullanılıyor.
  3. Politika tablosundan pipeline seçimi.
  4. Tek embedding, önbellek ve arama için ortak (`HybridSearcher.question_vector` + `search(vector=...)`).
  5. Önbellek (j0).
  6. Arama; j3'te iki alternatif soru, sonuçlar RRF ile birleşiyor.
  7. Rerank: j1'de yok; j2'de botun `top_k` değeri; j3'te 8.
  8. Cevaplanabilirlik kapısı.
  9. Prompt.
  10. Akış ve `AnswerVerifier`.
  11. Önbelleğe yazma.
- **Politika tablosu (RAG-081/082):** `RoutingPolicy` sürümlü (`default-v1`); i1→j1, i2/i3→j2, i4→j3, i5/i6→j5.
  - Sınıf yoksa (sınıflandırıcı M9'da) ya da güven < 0,5 ise j2.
  - j5 LLM'siz reddediyor: i6 için `input_guard`, i5 için `out_of_scope`.
  - Seçilen i, j ve güven izde; politika sürümü izin bayraklarında (`policy:default-v1`).
- **Bozulma modları (§13):**
  - **LLM hatası ya da 8 sn içinde ilk olay yok:**
    - Kullanıcıya henüz bir şey gösterilmediyse bir kez yeniden deneniyor.
    - Yine başarısızsa yalnız-arama modu: `Refused(search_only)`.
    - Gösterilmiş metin varsa `Replace(search_only)` ile geri çekiliyor (RAG-102); kısmi akış yeniden denenmiyor (`ProviderError.partial`).
  - **Devre kesici:**
    - Son 60 sn'de çağrıların yarısından fazlası başarısızsa açılıyor; karar için en az 4 çağrı gerekiyor.
    - Açıkken doğrudan yalnız-arama moduna geçiliyor; takip sorusu yeniden yazımı ve j3 genişletmesi de atlanıyor.
    - Yeni örnek gelmediği için pencere kayınca kendiliğinden kapanıyor.
    - Bellek sınırlı (10.000 örnek).
  - **Token bütçesi (`QUOTA`):** yeniden deneme yok ve devre kesiciye sayılmıyor (sağlayıcı arızası değil). Yalnız-arama modu çalışıyor; önbellek isabetleri gelmeye devam ediyor.
  - **Sağlayıcının güvenlik durdurması (`BLOCKED`):** metin yokken `output_guard` reddi. **Boş cevap (`EMPTY`):** `model_no_answer`. İkisi de sağlayıcının çalıştığını gösteriyor; devre kesiciye başarı olarak sayılıyor.
  - **Embedding düşük:** arama metin kollarıyla yapılıyor, önbellek atlanıyor (`cache_skipped`). **Reranker düşük:** RRF sırası kullanılıyor (`rerank_skipped`).
  - **Postgres düşük:** aramanın 503'ü yukarı çıkıyor. Önbellek okuma ya da yazma hatası soruyu durdurmuyor (`cache_unavailable`, `cache_store_failed`).
  - **Redis düşük:** `ConversationLock` kapalı başarısız; 503 `maintenance`.
- **Konuşma kilidi:** Redis `SET NX PX` (120 sn) ve yalnız sahibinin silebildiği Lua bırakma betiği. Meşgul konuşma 409 `conversation_busy` alıyor. Takip sorusu yeniden yazımının dayandığı geçmiş, o sorudan öncekiyle aynı kalıyor.
- **Önbellek:**
  - Kapsamın prompt sürümü ana prompt etiketi (`answer.v1`). Çatışma ve güncelleme ekleri kaynak kümesine bağlı ve soru anında bilinmiyor; içerik değişince `content_version` zaten artıyor.
  - Pipeline kapsamı: `j1` ya da `full`.
  - `not_after`: atıf yapılan sabitlenmemiş duyuruların en erken bitişi. Bunun için `Candidate.expires_at` eklendi.
  - Takip sorusu cevabı ve PII içeren soru önbelleğe girmiyor (RAG-071).
- **İz (RAG-001):**
  - Aşama süreleri: `prepare`, `condense`, `query_embedding`, `cache`, `search`, `expand`, `rerank`, `prompt`, `first_sentence`.
  - TTFT, toplam süre, tokenlar ve bayraklar da izde. Sağlayıcı kullanım bildirmezse `usage_unknown` işaretleniyor.
  - Model parametreleri yeni `query_traces.model_params` kolonunda (migration 015, RAG-093).
- **Bütçe aşımı (RAG-130):** her aşama §14 bütçesiyle karşılaştırılıyor. Aşım iz bayrağına (`over_budget:<aşama>`) ve `metric stage_over_budget` log olayına yazılıyor. Metrik altyapısı (Spec 07) gelince sayaca bağlanacak.

## Alternatifler

- **Konuşma kilidini Postgres advisory lock ile tutmak:** reddedildi. Akış boyunca havuzdan bir bağlantıyı tutardı.
- **Devre kesiciyi Redis'te paylaşmak:** şimdilik süreç içi. Her süreç kendi hata oranını görüyor ve ilk birkaç çağrıdan sonra o da açılıyor. Çok süreçli dağıtımda paylaşım M11'de değerlendirilecek.
- **Her LLM hatasında yeniden denemek:** reddedildi. Kısmi akışı yeniden denemek gösterilmiş metni tekrarlardı; kota hatasını yeniden denemek bütçeyi aşardı.

## Sonuçlar

- Sohbet uçları (M6) yalnız `Orchestrator.answer` olaylarını SSE'ye çevirip mesajları ve izi yazacak.
- Maliyet (`cost_micro_usd`) şimdilik 0; kota defteri M5'te tokenlardan hesaplayacak.
- Canlı LLM ile uçtan uca ölçüm kullanıcı kararıyla atlandı; M12 deneylerinden önce sorulacak.

## Ek (inceleme 1)

- **Çözülmemiş takip sorusu önbelleğe dokunmuyor.** Takip sorusu yeniden yazılamadıysa önbellek ne okunuyor ne yazılıyor (`cache_bypassed`). Bunun nedenleri: devre kesici açık, yeniden yazım başarısız ya da muhafızdan dönmüş. Bağımsız soruyu belirleyen yine `needs_condensing`.
- **Akışta beklenmeyen hata** (taşıma ya da bağdaştırıcı hatası) sağlayıcı hatası gibi işleniyor: devre kesiciye sayılıyor, gösterilmemişse bir kez yeniden deneniyor, ardından yalnız-arama moduna geçiliyor. Gösterilmiş metin `Replace` ile geri çekiliyor. İptal (`CancelledError`) yukarı çıkıyor.
- **İzde sonlu olmayan sayı yok:** NaN ya da sonsuz benzerlik ve skor `null` yazılıyor. [0, 1] dışındaki ya da NaN güven değeri `null` oluyor; yönlendirme zaten j2.
- **Kendi bütçemizin reddi (`QUOTA`)** çağrı sayılmıyor (`usage_unknown` yok). Genişletmede de `llm_called=False`.
- **Akış ortasında güvenlik durdurması** başarı sayılıyor (sağlayıcı çalışıyor). Gösterilen metin `Replace(output_guard)` ile geri çekiliyor.
- **j3 alternatifleri** `Ask.guard`'dan geçiyor (`expansion_guarded`); model çıktısı muhafızsız embedding'e gitmiyor.

## Ek (inceleme 2)

- **Akış süresi yalnız sağlayıcıdan okumayı sınırlıyor:** her okuma için ayrı son tarih (`asyncio.timeout_at`) var; çağırana teslim (yield) sırasında süre işlemiyor. Yavaş okuyan istemci kendi isteğini iptal etmiyor.
- **Giriş muhafızının i6 kararı güven istemiyor:** her zaman j5 ve `input_guard` reddi. Sınıflandırıcının i5'i hâlâ ≥ 0,5 güven istiyor.
- **Bilinmeyen sınıf** (i1…i6 dışı) izde `null`.
- **Erken kapanan ya da `Finished` olmadan biten akış** `usage_unknown` ile işaretleniyor; defter tahmini ücretlendiriyor, sıfır değil.
- **Konuşma kilidinin ömrü** ayarlardan türetiliyor (`conversation_lock_ttl_ms`): iki akış denemesi, iki yardımcı LLM çağrısı ve 30 sn pay; en az 120 sn. Sohbet uçları kilidi bu değerle kuracak.
- **j3'te yalnız alternatiflerle bulunan parçaların benzerliği `null`.** Benzerlik model yazımına göre ölçülmüş; cevaplanabilirlik kapısını açamaz.

## Ek (inceleme 3)

- **Yönlendirme takip sorusu yeniden yazımından önce yapılıyor:** j5 sorusu (saldırı, kapsam dışı) hiçbir LLM çağrısı olmadan reddediliyor.
- **Akış son tarihine istemcinin okuma süresi sayılmıyor:** son tarih, her teslimde (yield) beklenen süre kadar ileri alınıyor. Yalnız sağlayıcıyı bekleme süresi sayılıyor; yavaş istemci ne cevabını kaybediyor ne devre kesiciyi açıyor.
- **j3 birleştirmesi tek aramanınkiyle aynı:** aramanın RRF sabiti (`rrf_k`) ve aday sınırı (`fused_limit`) kullanılıyor; `HybridSearcher.config` dışa açıldı.

## Ek (inceleme 4)

- **İstemcinin okuma süresi sınırsız uzatmıyor:** bir deneme en çok akış bütçesinin iki katı sürebilir (`READER_CEILING = 2`), yavaş istemci dahil.
- **Kilit ömrü bu tavana göre hesaplanıyor:** `ConversationLock(redis, settings)` ömrünü `conversation_lock_ttl_ms` ile ayarlardan alıyor. Hesap: iki deneme × 2 × akış süresi, artı iki yardımcı çağrı, artı 30 sn pay. Sabit ömürlü kurucu kaldırıldı.
- **İz çağıranın elinde:** `answer(..., trace=Trace())` ile çağıran izi kendisi veriyor. İstemci akış ortasında ayrılırsa ya da LLM çağrısından sonra 503 gelirse kullanılan tokenlar yine izde kalıyor. İç üreteçler `aclosing` ile hemen kapanıyor. Erken kapanmada `usage_unknown` işaretleniyor, `total_ms` `finally` içinde yazılıyor.

## Ek (inceleme 5)

- **Konuşma kilidi tutulduğu sürece yenileniyor:** ömür artık süre tahminine dayanmıyor; inceleme 2 ve 4'teki hesap (`conversation_lock_ttl_ms`) kaldırıldı. Kilit 60 sn ömürle alınıyor ve ömrünün üçte birinde bir yenileniyor. Yenileme Lua ile yapılıyor ve yalnız sahibi uzatabiliyor; kilidi başkası almışsa yenileme durup kaydediliyor. Yavaş istemci, uzun akış ya da art arda embedding çağrıları kilidi aşamıyor. Yalnız ölen bir süreç yenilemeyi bırakır; onun kilidi de bir ömür sonra düşüyor.
- **Yavaş istemcinin sınırı** sohbet ucunun yazma zaman aşımı (SSE); orkestratör yalnız sağlayıcıyı bekleme süresini sınırlıyor (`READER_CEILING`).

## Ek (inceleme 6)

- **Okuma tavanına istemci yüzünden ulaşılırsa** zaman aşımı istemcinindir (`reader_timeout`). Bu durumda devre kesiciye örnek yazılmıyor, yeniden deneme yapılmıyor ve gösterilen metin geri çekiliyor. Yavaş istemciler devre kesiciyi açamıyor.
- **Kaybedilen kilit tutanı durduruyor (kapalı başarısızlık):** kilit başkasına geçtiyse ya da yenilemeler TTL dolmadan başaramayacaksa tutan görev iptal ediliyor ve `ProblemError(503, "maintenance")` alıyor. Dışarıdan gelen iptal (`uncancel` ile ayırt ediliyor) olduğu gibi yukarı çıkıyor.
- **Boş yanıt (EMPTY) her zaman sağlayıcının cevabı sayılıyor:** devre kesiciye başarı yazılıyor. Metin gösterilmişse `Replace(model_no_answer)`, gösterilmemişse `Refused` dönüyor.
- **Kendi kodumuzun hatası kesinti sayılmıyor:** genel hata yakalama yalnız sağlayıcıdan okumayı (`anext`) kapsıyor (`_StreamFailed`). Doğrulayıcı ya da istem hatası yukarı çıkıyor; yeniden deneme yok, devre kesiciye örnek yok.

## Ek (inceleme 7)

- **Kaybedilen kilit her durumda 503 ile bitiyor:** iptal gövdede, serbest bırakmada ya da gövde tarafından yutulmuş olarak gelebilir. Her üç durumda da kendi iptal isteğimiz geri alınıyor (`uncancel`) ve `ProblemError(503, "maintenance")` yükseltiliyor. Göreve iptal artığı kalmıyor.
- **j3'te `search` yalnız ilk aramanın süresi:** genişletme `expand` olarak, alternatif aramalar `expanded_search` olarak ayrı ölçülüyor. Bütçe aşımı metriği her j3 sorusunda yanlışlıkla tetiklenmiyor.
