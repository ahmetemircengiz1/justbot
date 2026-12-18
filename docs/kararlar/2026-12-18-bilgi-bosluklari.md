# Bilgi boşlukları: kümeleme, saklama ve kapatma

- **Tarih:** 2026-12-18
- **Issue:** #114 (RAG-141; Spec 01 §5.4, Spec 05 §6.1, Spec 07 saatlik iş)

## Bağlam

RAG-141, cevaplanamayan soruların maskelenip kümelenmesini ve panelde "not ekleyerek kapat" eylemini istiyor. Spec 01, `knowledge_gaps` için `normalized_question_masked` ve `count` kolonlarını öngörüyordu.

Bu tasarımın üç sorunu vardı:
- Soru metni ayrı bir tabloya kopyalanırsa, konuşma süresi (SEC-132, en çok 90 gün, kurum kısaltabilir) dolduktan sonra da yaşar.
- `count` kolonu, silinen konuşmalarla birlikte azalmaz.
- Kiracılar arası çalışan bir iş, bütün kurumların mesajlarını okumak zorunda kalır.

## Karar

1. **Hangi cevaplar boşluk sayılır:**
   - Bilgi eksikliğiyle biten retler sayılır: `low_relevance`, `model_no_answer`, `grounding_failed`, `out_of_scope`.
   - 👎 alan cevaplar da sayılır.
   - Güvenlik retleri (`input_guard`, `output_guard`), `search_only` ve `interrupted` sayılmaz. Bunlar bilgi eksikliği değildir; saldırı içeriğini panele taşımamak da bir amaçtır.
   - Test konsolu konuşma saklamadığı için zaten dışarıda kalır.
2. **Metin kopyalanmaz:**
   - `knowledge_gap_members`, cevap mesajını ve ondan önceki soru mesajını gösterir. Panel soruyu `messages` tablosundan okur ve kurumun güncel desenine göre yeniden maskeler (#111 gibi).
   - Konuşma silinince üyeler cascade ile gider. Son üyesi giden boşluğu bir tetikleyici hemen siler.
   - Süresi dolmuş ama henüz silinmemiş konuşmanın sorusu ne kümelenir ne gösterilir.
   - Her üye kendi sorusunun embedding'ini (maskeli metinden türetilir) tutar ve onunla birlikte silinir. `knowledge_gaps` yalnız embedding modelini, durumu ve kapatma bilgisini tutar.
3. **Sayı ve son görülme saklanmaz;** okurken canlı üyelerden hesaplanır.
4. **Kümeleme:**
   - İş saatte bir worker'da çalışır.
   - Sorular kurumun güncel desenine göre yeniden maskelenir; ardından embedding alınır (`RETRIEVAL_QUERY`) ve bütçeye yazılır (SEC-063). Bütçe doluysa cevaplar sonraki geçişi bekler.
   - Bir soru, aynı botun **açık** ve aynı embedding modeliyle kurulmuş bir kümesine bir üyesine kosinüs ≥ 0,9 ise katılır (tek bağlantı); değilse yeni bir küme açar.
   - Kapatılmış küme yeni soru almaz. Not eklendikten sonra hâlâ cevaplanamayan bir soru yeni bir açık küme olarak görünür.
   - Her worker döngüyü çalıştırır, ama bir geçişi Redis'teki `knowledge_gaps:pass` kilidini alan tek worker yapar; böylece aynı soru iki kez embed edilip faturalanmaz. Bunun yanında `_store`, `pg_advisory_xact_lock` ile kurum başına sıraya girer. Üye birincil anahtarı (cevap mesajı) çift saymayı önler.
   - Bekleyen cevaplar bot başına ve en yeniden eskiye okunur. Bütçesi dolan bot atlanır, diğer botlar devam eder. Embed edilemeyen eski bir cevap, yenileri bekletmez.
5. **Kiracılar arası tarama:**
   - `knowledge_gap_backlog(limit)` adlı `SECURITY DEFINER` fonksiyon yalnız kurum kimliklerini döndürür; yalnız süresi dolmamış konuşmaları sayar ve kurumları en yeni bekleyen cevaba göre sıralar. Her kurum ayrıca kendi tenant oturumunda işlenir.
   - Fonksiyon owner rolüyle çalışır; owner rolü de FORCE RLS'e bağlıdır. Bu yüzden owner rolüne yalnız gerekeni okuyan dört dar politika verildi: ret almış ya da 👎 almış asistan mesajları, 👎 puanları, süresi dolmamış konuşmalar ve üye kimlikleri.
   - Fonksiyon, `test_db_identity` izin listesine gerekçesiyle eklendi.
6. **Kapatma:**
   - Editor+ notu yazar. Not, kaynak servisinin `create_note` yolundan geçer: başlık/gövde denetimi, HTML reddi, kota, hız sınırı, kişisel veri taraması.
   - Not, kümenin botuna eklenir; küme `resolved` olur ve `resolved_document_id` ile nota bağlanır.
   - Denetim kaydı `knowledge_gap.resolved` yazılır; metadata yalnız kimlikleri içerir, metin içermez.
   - Not, kümenin kapatılması ve denetim kaydı **tek transaction**'da yazılır (`create_note`'un `within` kancası). Ya hepsi commit olur ya hiçbiri: yarım kalmış bir kapatma ya da bağlantısız bir not olamaz.
   - Kapatma koşulludur (`open` → `resolved`). Aynı anda ikinci bir editörün kapatması kümeyi kapalı bulur, 409 `gap_resolved` alır ve kendi notu da geri alınır.
7. **Liste:**
   - Liste sayfalı değildir: en çok 100 küme döner. Açık kümeler en çok sorulandan, kapatılanlar en yeniden sıralanır.
   - Her kümede son üç farklı soru, 300 karaktere kesilerek gösterilir. Kesmeden önce maskelenir.

## Alternatifler

- **Metni `knowledge_gaps` içine kopyalamak (Spec 01'in ilk hâli):** Reddedildi; saklama süresini aşar.
- **Kümelemeyi sohbet yolunda yapmak:** Reddedildi; istek yoluna embedding ve DB yazımı ekler (ARC-011).
- **Sohbet sırasında hesaplanan sorgu embedding'ini saklayıp yeniden kullanmak:** Reddedildi; her mesaja vektör kolonu eklemek pahalı. Saatlik iş az sayıda soruyu yeniden embed ediyor.
- **HNSW indeksi:** Şimdilik yok. Kümeler bot başına az sayıda; `answer_cache` de indeksiz. Ölçüm: OPEN.

## Sonuçlar

- Spec 01 ve Spec 05 güncellendi; yeni hata kodu `gap_resolved`.
- Saatlik tarama, bekleyen cevabı olmayan kurumlara dokunmaz. Süresi dolmuş ama silinmemiş konuşmalar backlog'da kalabilir; bunlar ucuz bir boş sorgu üretir. Saklama süresi dolan konuşmaları silecek iş henüz yok; ayrı bir iş olarak kullanıcıya soruldu.
- 👎 sonradan 👍'e çevrilirse üye kalır. Nadir bir durum; kabul edildi.

## Panel ekranı

- **Görünürlük:** `/admin/i/{id}/gaps` yalnız Owner ve Editor için menüde. Viewer açarsa bilgi metni görür ve istek gitmez. Asıl denetim sunucudadır (API-060).
- **Liste:** bot ve durum (Açık/Kapatılan) filtresi var. Her küme bir kart: son sorular düz metin (HTML işlenmez), bot, soru sayısı, son görülme.
- **Kapatma:**
  - "Not ekleyerek kapat" kartın içinde formu açar: başlık + Markdown not + önizleme.
  - Notu, Kaynaklar ekranındaki not formuyla aynı denetimler süzer (`noteFormSchema`, `noteProblem`). Sabitleme seçeneği yok; uç da kabul etmez.
  - Soru metni başlığa önceden doldurulmaz. Böylece son kullanıcı metni, editör bilerek yazmadıkça kurum belgesine girmez.
  - Başarıda liste, botun belge ve iş listeleri tazelenir. 409/404 gelirse liste tazelenir; boşluğu başkası kapatmışsa kaybolur.
- **Kapatılanlar:** kapatılma zamanı ve notun belge sayfasına bağlantı gösterilir. Not silinmişse "Eklenen not artık yok." yazılır.

## Ek inceleme 1 (code review, medium)

Beş önemli bulgu vardı; hepsi düzeltildi. Her biri için bir regresyon testi eklendi ve mutant denendi (10/10 öldü).

1. **Üyesiz boşluk kalıyordu.** Temizlik yalnız yeni cevabı olan kurumda çalışıyordu; konuşmaları biten bir boşluk embedding'iyle sonsuza dek kalabiliyordu.
   - **Düzeltme:** `knowledge_gap_members` üzerinde AFTER DELETE tetikleyicisi, son üyesi giden boşluğu hemen siler.
2. **Takılma.** Bekleyen cevaplar en eskiden 100'lük gruplar hâlinde okunuyordu. Bütçesi biten ya da embed edilemeyen eski cevaplar her saat aynı grubu dolduruyordu.
   - **Düzeltme:** cevaplar bot başına ve en yeniden okunur; bütçesi biten bot atlanır.
3. **Backlog adaleti.** Süresi dolmuş konuşmalar sayılıyordu ve sıralama yoktu.
   - **Düzeltme:** yalnız canlı konuşmalar sayılır; kurumlar en yeni bekleyen cevaba göre sıralanır. 👎 alan ama reddedilmemiş cevap da artık sayılıyor (owner politikası buna göre genişletildi).
4. **Çok worker, çok fatura.** Her worker aynı soruları embed ediyordu.
   - **Düzeltme:** Redis geçiş kilidi (SET NX + belirteçli bırakma).
5. **Eşzamanlı kapatma iki not yazıyordu.**
   - **Düzeltme:** önce sahiplenme, sonra not; not yazılamazsa küme geri verilir. `resolved` alanı ve "bu arada kapatılmış" mesajı kaldırıldı; artık gerekmiyor.

## Ek inceleme 2 (code review, medium)

İki önemli bulgu vardı; ikisi de düzeltildi. Regresyon testleri eklendi; mutantlar 4/4 öldü.

1. **Toplu embedding ya hep ya hiç çalışıyordu.** Tek bir reddedilen soru ya da 100 soruya yetmeyen bir bütçe botu sürekli durduruyordu.
   - **Düzeltme:** toplu çağrı başarısız olursa sorular tek tek embed edilir. Reddedilen soru yalnız kendini bekletir; bütçe reddi botun o geçişteki sırasını bitirir. Boş sorular gönderilmez.
2. **Not yazıldıktan sonraki iptal kümeyi yeniden açıyordu.** Bu, ikinci bir nota yol açabiliyordu.
   - **Düzeltme:** küme yalnız `ProblemError` ile geri verilir; diğer her hata kümeyi kapalı bırakır.

## Ek inceleme 3 (code review, medium)

Dört önemli bulgu ve bir nit vardı; hepsi düzeltildi. Regresyon testleri eklendi; mutantlar 7/7 öldü.

1. **Not yazılmadan önceki hatalar kümeyi kalıcı olarak kapatıyordu** (Redis, depolama, veritabanı).
   - **Düzeltme:** beklenmeyen bir hatadan sonra botun not sayısı, sahiplenme anındaki sayıyla karşılaştırılır. Sayı değişmemişse küme geri verilir. Emin olunamıyorsa (başka bir not eklenmişse ya da kontrol de başarısız olduysa) küme kapalı kalır; ikinci not riski bu tarafta değil.
2. **Toplu çağrı hata alınca tek tek gönderim, kısıtlanan sağlayıcıya ani yük bindiriyordu.**
   - **Düzeltme:** tek tek gönderim yalnız bütçe reddinde ve BAD_REQUEST'te yapılır. Hız sınırı, kesinti ve zaman aşımı botun sırasını bitirir.
3. **Hiç kümelenemeyecek cevaplar sonsuza dek bekliyordu:** önünde soru olmayan, sorusu boş olan ya da sağlayıcının hep reddettiği cevaplar backlog'u ve 100'lük grubu tıkıyordu.
   - **Düzeltme:** bunlar kümesiz bir üye olarak "bakıldı" diye işaretlenir. Hem bekleyen sorgu hem backlog aynı `NOT EXISTS` koşulunu kullandığı için ikisi de artık onları görmez.
4. **Geçiş sırasında silinen bir konuşma bütün grubu geri aldırıyordu;** ödenmiş embedding'ler boşa gidiyordu.
   - **Düzeltme:** her cevap kendi savepoint'inde yerleştirilir. Seçilen küme `FOR UPDATE` ile kilitlenir; son üyesinin silinmesi, kümeyi bu üyenin altından götüremez.
5. **Nit: owner politikası bütün kiracıların ret almış mesajlarını owner'a açıyor.**
   - **Düzeltme:** `messages` okuyan tek definer fonksiyonun `knowledge_gap_backlog` olduğu bir testle kilitlendi. Yeni bir definer fonksiyon `messages` okursa test kırmızıya döner.

## Ek inceleme 4 (code review, medium)

Dört önemli bulgu vardı. Yamalamak yerine tasarım iki yerde değişti. Regresyon testleri eklendi; mutantlar 3/4 öldü. Kalan mutant (erken 409 kontrolü kaldırıldı) aynı sonucu veriyor: kapatma transaction'ı da 409 döndürüyor. Erken kontrol yalnız gereksiz bayt yazmayı önleyen bir kısayol.

1. **Kümenin çapası silinen sorudan türetilmiş embedding'i saklıyordu (SEC-132).**
   - **Düzeltme:** embedding üyeye taşındı. Üye silinince sorunun embedding'i de gider. Yeni soru, açık kümenin en yakın üyesiyle karşılaştırılır (tek bağlantı).
2. **Tetikleyici yarışı:** boşalan kümeyi silen tetikleyici, aynı anda eklenen üyeyi görmüyordu.
   - **Düzeltme:** tetikleyici önce küme satırını kilitler, sonra üye var mı diye yeni bir snapshot ile bakar.
3. ve 4. **Not sayısıyla "yazıldı mı" tahmini ve bağlama adımının ayrı transaction'da olması.**
   - **Düzeltme:** sahiplenme, geri verme ve not sayımı kaldırıldı. Not, kapatma ve denetim kaydı aynı transaction'da.

## Ek inceleme 5 (code review, medium)

Üç önemli bulgu ve bir önceden var olan bulgu vardı. Regresyon testleri eklendi; mutantlar 5/5 öldü.

1. **Bütçe reddi tanınmıyordu.** Gerçek sağlayıcı bütçe reddini `ProviderError(QUOTA)` olarak bildiriyor; tek tek gönderime geçiş hiç çalışmıyordu.
   - **Düzeltme:** QUOTA türü de bütçe reddi sayılır (`LedgerUnavailable` hariç; o bir kesinti). Test sahtesi artık üretimdeki biçimi kullanıyor.
2. **Yanlış model ayarı bütün soruları "reddedildi" diye işaretliyordu.** Bilinmeyen model de BAD_REQUEST olarak dönüyor.
   - **Düzeltme:** bir soru yalnız aynı çağrıdaki başka bir soru embed edildiyse reddedilmiş sayılır. Hepsi reddedilirse hata yapılandırmada sayılır ve sorular bekler.
3. **Yoğun bir botta eski sorular hiç sıraya giremiyordu.**
   - **Düzeltme:** bir geçişte bot başına en çok 10 grup (1000 cevap) işlenir. Geri tutulan (bütçe, kesinti) bir cevap varsa botun sırası biter; aynı satırlar yeniden okunmaz.
4. **Önceden var olan: süresi dolan konuşmalar silinmiyor.** Bu ayrı bir iş (saklama süresi temizliği) ve kullanıcıya soruldu.
   - **Bu PR'daki önlem:** süresi dolmuş üyeler yeni soruları çekmez; eşleşme yalnız canlı konuşmaların üyelerine yapılır.

## Ek inceleme 6 (code review, medium)

Bir önemli bulgu vardı: kümeleme geçişi ile konuşmasını silen kullanıcı kilitlenebiliyordu. Geçiş bütün grubu tek transaction'da yerleştirip birden çok küme kilidini tutuyordu; silme ise önce mesajları, sonra kümeyi kilitliyor.

- **Düzeltme:** her cevap kendi kısa transaction'ında yerleştirilir ve en çok bir küme kilidi tutulur. Geçiş bir kilidi en çok 200 ms bekler (`lock_timeout`). Bu süre Postgres'in kilitlenme denetiminden (1 sn) kısa olduğu için hep geçiş geri çekilir: kullanıcının silmesi asla başarısız olmaz, o cevap da bir sonraki geçişi bekler. Herhangi bir veritabanı hatası yalnız o cevabı etkiler.
- Mesaj satırlarını önce kilitlemek (`FOR KEY SHARE`) düşünüldü ama reddedildi: uygulama rolünün `messages` üzerinde UPDATE yetkisi yok ve bu kilit o yetkiyi gerektiriyor. Rol yetkisini genişletmek yerine zaman aşımı seçildi.
- Mutantlar 3/3 öldü.

## Ek inceleme 7 (code review, medium)

İki önemli bulgu ve bir nit vardı; hepsi düzeltildi. Mutantlar 4/4 öldü. Gereksiz kalan ikinci bir "kilit kaybedildi" denetimi kaldırıldı.

1. **Yazılamayan cevaplar aynı geçişte yeniden embed ediliyordu.**
   - **Düzeltme:** `_store` gerçekten yazdığı cevap sayısını döndürür. Biri bile yazılamadıysa botun sırası biter.
2. **Uzun bir geçiş Redis kilidini (50 dk) aşabiliyordu;** ikinci bir worker aynı soruları yeniden faturalayabiliyordu.
   - **Düzeltme:** geçiş sürerken kilit, sahiplik belirteci denetlenerek periyodik olarak yenilenir. Kilit kaybedilirse geçiş o anki grubun ardından durur; kilit başkasınınsa bırakılmaz.
3. **Nit: `knowledge_gap_backlog` her uygulama oturumundan çağrılabiliyordu.**
   - Worker ayrı bir rol değil, uygulama rolüyle bağlanıyor.
   - **Düzeltme:** fonksiyon, oturumda kiracı tanımlıysa hiçbir şey döndürmez. Her istek bir kiracı oturumunda çalıştığından, bir istek yolu başka kurumlar hakkında bilgi alamaz.
   - Ayrı bir worker rolü, daha güçlü ama daha büyük bir değişiklik olarak ileriye bırakıldı.

## Ek inceleme 8 (code review, medium)

Üç önemli bulgu vardı; hepsi düzeltildi. Mutantlar 5/5 öldü.

1. **Geri alınan 👎 cevabı kümesinde tutuyordu.**
   - **Düzeltme:** liste ve eşleşme yalnız hâlâ cevapsız olan üyeleri sayar: reddedilmiş ya da şu an 👎 almış. Geri alınan oy, cevabı kümeden düşürür.
2. **Tek başına reddedilen soru her saat yeniden gönderiliyordu.**
   - **Düzeltme:** sağlayıcının çalıştığı başka bir soruyla ya da sabit bir deneme metniyle ("probe"; kullanıcı verisi içermez) kanıtlanırsa soru reddedilmiş sayılır ve işaretlenir. Deneme de başarısız olursa hata yapılandırmada sayılır ve sorular bekler.
3. **Çağrı başına token sınırı yoktu.**
   - **Düzeltme:** sorular, ingest'teki sınırlarla (`embedding_batch_tokens`, en çok 100 metin) çağrılara bölünür. Büyük bir grup artık tek tek gönderime düşmez.
