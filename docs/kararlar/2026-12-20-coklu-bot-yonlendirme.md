# Çoklu bot ve yönlendirme

- **Tarih:** 2026-12-20
- **Durum:** kabul edildi (eşikler OPEN: canlı kalibrasyon yapılmadı)
- **İlgili:** Spec 03 §12 (RAG-110…114), ING-052, SEC-012, SEC-063; Spec 05 §3.1; #145, #146, #147, #148

## Bağlam

Bir widget birden çok bot sunabiliyor, ama kullanıcı kart seçmeden yazamıyordu. `bots.profile_embedding` kolonu 008'den beri vardı ve hiç doldurulmuyordu. Yanlış bota giden soru, yanlış birimin cevabı demektir; bu yüzden emin olunmayan her durumda seçim kullanıcıya bırakılıyor.

## Karar

### Bot profilleri (#145)

1. **İçerik.** Profil, üç parçanın normalize ortalaması: açıklamanın embedding'i, her örnek sorunun embedding'i, etkin parçaların normalize merkezi. Hiçbiri yoksa vektör boş kalır: o bota yönlendirme yapılmaz, yalnız kartla seçilir.
2. **Ne zaman.** `profile_version` profilin hangi içerik sürümünden kurulduğunu tutuyor. Açıklama ya da örnek soru değişince sıfırlanıyor. Worker dakikada bir, geride kalanları yeniden kuruyor.
3. **Model etiketi.** `profile_model` olmadan vektör yazılamıyor (veritabanı kısıtı). Farklı modellerin vektörleri karşılaştırılmıyor (ING-052).
4. **Yarış.** Sağlayıcı çağrısı sırasında açık işlem yok. Yazmadan önce bot kilitle yeniden okunuyor; girdiler değiştiyse profil atılıyor.
5. **Maliyet.** Embedding'ler botun kurum bütçesinden düşüyor. Başarısız bot 5 dakika sonra yeniden deneniyor.
6. **Geride kalanları bulma.** `stale_bot_profiles` SECURITY DEFINER fonksiyonu yalnız kurum ve bot kimliği döndürüyor.

### Yönlendirme (#146)

1. **Sıra.** Oturum ve istek sınırları, girdi muhafızı, maskeleme, soğuma, sonra embedding. Saldırı sayılan soru embedding'e gitmiyor. Henüz bot olmadığı için soğuma widget adına sayılıyor.
2. **Sonuçlar.**
   - En iyi skor ≥ `τ_route` ve ikinciyle fark ≥ `δ_route`: bot cevaplıyor, `meta`'dan sonra `routed` gidiyor.
   - Emin değilse: `choose_bot` ile en olası 2–3 bot.
   - Hiçbiri `τ_min` üstünde değilse: ret ve bütün bot listesi.
   - Embedding alınamıyorsa ya da bir botun profili güncel modelle kurulmamışsa: `choose_bot`.
3. **Bedel.** Bot seçilmeden biten soru kaydedilmiyor ve soru hakkından düşmüyor. İstek sınırlarına ise sayılıyor. Yönlendirilen sorunun vektörü aramada yeniden kullanılıyor.
4. **Konuşma botunu korur (RAG-112).** `bot_id` gönderilmeden sürdürülen konuşma kendi botuyla cevaplanıyor, yeniden yönlendirilmiyor.
5. **Öneri.** Başka bot en az `δ_switch` öndeyse cevabın ardından `suggest_switch` gidiyor. Bot cevaplayamadıysa yalnız daha iyi olması yetiyor; iki durumda da önerilen bot `τ_route`'u geçmeli. Muhafız reddinde ve kesintide öneri yok.
6. **Kapatma (RAG-114).** `auto_routing` kapalıysa yönlendirme de öneri de yok; seçimsiz soru bugünkü gibi 400.
7. **Başlangıç eşikleri:** `τ_route` 0,65 · `δ_route` 0,05 · `τ_min` 0,45 · `δ_switch` 0,10. Ölçülmedi: **OPEN**. Golden set'in yönlendirme sorularıyla (#132) kalibre edilecek; kabul ölçütü ≥ %95.

### Soru türü ve politika dosyası (#148)

1. **Model.** Soru embedding'i üzerinde lojistik regresyon, saf Python (p99 0,26 ms: `docs/perf/2026-12-20-soru-siniflandirici.md`). i1–i5'i tanıyor; i6'yı (saldırı) yalnız girdi muhafızı söyleyebilir.
2. **Dosyalar.** `services/rag/policies/` altında sürümlü JSON. Ayarlar dosya yolu değil sürüm adı alıyor. Bozuk dosya açılışı durduruyor. Politikada i6 her zaman j5.
3. **Sınıf yoksa j2.** Dosya seçilmemişse, yoksa, başka embedding modelininse ya da güven < 0,5 ise. Bugünkü durum bu: eğitilmiş dosya yok (#132).
4. **Yeri.** Saldırı denetiminden sonra, aynı vektörle. Sınıf, muhafızın j2'ye çektiği soruyu gevşetemez. Takip sorusu bağımsız hâliyle sınıflandırılıyor; belirsiz kalırsa sınıfı olmuyor.
5. **Eğitim.** `python -m eval.train_classifier`: kilitli seti açmadan reddediyor, ücretli sağlayıcıda önce terminalde soruyor, aynı sürüm adını iki kez yazmıyor. Doğruluk çapraz doğrulamayla; bir sorunun varyantları aynı katta.

## Alternatifler

- **LLM'e sordurmak:** her soruya gecikme ve maliyet ekler, kararı açıklanamaz. Reddedildi.
- **Bütün botlarda arayıp birleştirmek:** kaynakları karıştırır (RAG-113). Reddedildi.
- **Profili içerik işleminin içinde kurmak:** sağlayıcı beklenirken işlem açık kalırdı. Reddedildi.
- **Profili eksik botu yok saymak:** soru, asıl sahibi varken başka bota gidebilirdi. Reddedildi.

## Sonuçlar

- Yeni bot, profili kurulana kadar (normalde bir iki dakika) widget'ında yönlendirmeyi durdurur; kullanıcı kartla seçer.
- Yönlendirme doğruluğu ölçülene kadar ≥ %95 iddiası yok.
- j5'e düşen kapsam dışı soru LLM'e gitmiyor; sınıflandırıcı açılmadan önce yanlış ret oranı ölçülmeli.
