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

## Ek inceleme 1 (medium: 8 bulgu, hepsi düzeltildi)

1. Bot değiştirme önerisi takip sorusunu eksik hâliyle soruyordu. `suggest_switch` artık sorunun bağımsız (maskeli) hâlini taşıyor.
2. Skorlar güvenilmezken ilk üç bot dışındakiler gizleniyordu. Artık bütün botlar sunuluyor.
3. Embedding modeli değişince eski profiller güncel sayılıyordu. Model etiketi farklıysa profil yeniden kuruluyor.
4. Soru hakkı bitmiş kullanıcı yine de ücretli embedding yaptırabiliyordu. Hak kontrolü öne alındı.
5. Eski seçim kartları yeni sorudan sonra basılabiliyordu; kapatılıyor.
6. Belirsiz kalan takip sorusu başka bot öneriyordu; önermiyor.
7. Bot adı boşken gelen `meta` olayı widget'ta bot adını güncellemiyordu.
8. Seçim akışında, saklanmayan mesaj için geri bildirim düğmesi çıkıyordu.

Tam koşu (6361630, üç parça): 3.979 geçti, 2 kaldı. Biri `.env.example`'da boş değerin ardındaki yorumdu (düzeltildi). Diğeri süre testiydi (`test_many_grouped_digits_stay_fast`); makine yükü altında kalmıştı, sonraki koşuda geçti.

## Ek inceleme 2 (medium: 3 bulgu, hepsi düzeltildi)

1. Yönlendirme öncesi hak kontrolü IP tavanını yanlış kimlikle okuyordu, yani hiç işlemiyordu. Artık widget'ın botlarına tek tek bakılıyor: soru hakkı olan bir bot yeter, hiçbirinde yoksa ücretli çağrıdan önce 429.
2. Embedding modeli değişince profil, henüz yeniden embed edilmemiş parçalar olmadan kuruluyor ve güncel sayılıyordu. Eski modelden parça kaldıkça profil kurulmuyor; widget yönlendirmek yerine soruyor.
3. Yeni soru başarısız olunca önceki sorunun bot seçimi kapalı kalıyordu; geri açılıyor.

## Ek inceleme 3 (medium: 5 bulgu, hepsi düzeltildi)

1. Süresi geçmiş eski parça profili sonsuza dek bekletiyordu; artık sayılmıyor.
2. Eski modelden parçası kalan botun önceki profili siliniyor: eski vektörle yönlendirilmiyor, pencere soruyor. Bekleyen bot log'a yazılıyor.
3. Bekleyen botlar kuyruğun başını tutuyordu; sıra artık rastgele.
4. 429, en erken yenilenen botun saatini söylüyor.

Bilinen sınır: model değişince içerik kendiliğinden yeniden embed edilmiyor (`reembed` işi henüz yazılmadı). O zamana dek bu botlar yönlendirilmez, seçtirilir.

## Ek inceleme 4 (medium: 2 bulgu, ikisi de düzeltildi)

1. Bekleyen botun yalnız bugünkü modelle kurulmuş profili siliniyor; başka modelinki, hâlâ o modeli kullanan sunucular için duruyor.
2. Profili yeniden kurulan bottan başka bota geçiş önerilmesin denmişti; Ek inceleme 5'te geri alındı.

## Ek inceleme 5 (medium: 2 bulgu, ikisi de düzeltildi)

1. Bot cevap veremediğinde daha uygun botu önermek RAG-112'nin kuralı; profilin hazır olmaması bunu engellemiyor. Cevap verdiyse profilsiz bottan geçiş önerilmiyor.
2. Başka modelin profili yalnız içeriğe yetiştiği sürece duruyor; geride kaldıysa siliniyor.

## Ek inceleme 6 (medium: 1 bulgu, kabul edildi)

Eski ve yeni embedding modeli yan yana çalışırken içeriği değişen botun eski profili, eski worker yenileyene dek silinmiş kalabilir. Bilerek böyle: o sürede pencere yönlendirmez, sorar. Alternatifi, içeriği izlemeyen vektörle yönlendirmekti.
