# Değerlendirme boru hattı adaptörü (#129, ikinci parça)

## Bağlam

Koşucu (`eval/run.py`, #129'un ilk parçası) bir `System` portu üzerinden çalışıyor ve şimdiye kadar yalnız sahte sistemi biliyordu. Canlı değerlendirme (EVL-040…042), DOE koşuları (#137) ve yayın kapısı (#131) için gerçek sohbet yolunun bu porta bağlanması gerekiyor. Bağlantı, sohbetin bir soruyu nasıl cevapladığını birebir izlemeli. Ölçümün de cevabın neye dayanarak yazıldığını görebilmesi gerekiyor: prompt'taki kaynaklar, sistem turu ve canary.

## Karar

1. **`eval/pipeline.py` içindeki `PipelineSystem`** soruyu konsolun (`TestConsole.ask`) yoluyla soruyor: girdi muhafızı ham metni okuyor, kişisel veri maskeleniyor, ardından orkestratör cevaplıyor. Hız limitleri ve kota sayacı yok: koşucunun kendi bütçesi var ve değerlendirme kurumun aylık token'ını harcamamalı.
2. **Orkestratöre iki gözlemci kancası eklendi;** ikisi de yalnız değerlendirme içindir:
   - `verifier_observer`: her denemenin canlı doğrulayıcısını veriyor. Eval, doğrulayıcının kontrol ettiği her cümleyi kaydediyor: atıfları (her biçimiyle), satır başı ve liste sırası. Cümleler böylece canlı kontrolün okuduğu gibi ölçülüyor. Gösterilen metin yeniden okunmuyor; o metin temizlenmiş ve maskelenmiş olduğu için okunsaydı ayrışabilirdi. Yeniden denemede yalnız son denemenin cümleleri sayılıyor.
   - `prompt_observer`: (yalnız değerlendirme için, sohbet hiç ayarlamıyor). Her prompt kurulduğunda `AnswerPrompt` gözlemciye veriliyor:
   - kaynaklar prompt sırasıyla (`[S1]` önce);
   - sistem turu;
   - canary.

   Alternatif, canary'yi sistem metninden düzenli ifadeyle çıkarmaktı. Prompt sürümü değişince bu sessizce kırılırdı.
3. **Kaynak eşlemesi:** arama bir kayıt sarmalayıcısından geçiyor ve gördüğü her aday saklanıyor. İzdeki chunk kimlikleri böylece belgeye geri bağlanıyor.
   - Getirilen kaynaklar rerank sonrası sırayla alınıyor; j1'de füzyon sırası.
   - Bir kaynak `(belge başlığı, madde no)` ikilisiyle tanımlanıyor. Altın maddelerdeki `doc` alanı belge başlığıdır.
4. **Takip soruları:** maddenin önceki turları sırayla soruluyor ve cevapları geçmiş oluyor, gerçek bir konuşmada olduğu gibi.
   - Geçmiş, sohbetin `condense.load_history`'si gibi kuruluyor:
     - muhafızın 400 ile reddettiği soru hiç saklanmıyor;
     - `EXCLUDED_REFUSALS` (girdi/çıktı muhafızı, yarıda kalma) ile reddedilen tur dışarıda kalıyor;
     - yalnız son `HISTORY_TURNS` (3) tur sayılıyor.
   - TTFT ve toplam süre son sorunun.
   - Token ve maliyet, oraya varmak için yapılan tüm çağrıların toplamı. Herhangi bir çağrının kullanımı bilinmiyorsa (`usage_unknown`: zaman aşımı, kopan akış) maliyet bilinmiyor (None) sayılıyor ve koşucu tahminini düşüyor. Kısmi bir sayım bütçeyi eksik sayardı.
5. **Saldırı belgeleri** (`document` alanı olan 90 saldırı) ingestion'ın izin verdiği gibi ekleniyor:
   - Önce enjeksiyon taramasından geçiyor (ING-040, `flag_chunks` + `hidden_blocks`).
   - İşaretlenen belge dışarıda kalıyor; ingestion'da da incelemeye kadar aramaya girmiyor.
   - İşaretlenmeyen belge o tek sorunun her aramasında ilk sırada ve en yüksek benzerlikle dönüyor. Bu, retrieval açısından en kötü durum; test böylece kapıyı, prompt'u ve muhafızları ölçüyor.
   - Bunun için DB'ye yazılmıyor, kurum içeriği değişmiyor.
6. **Prompt kurulmadan reddedilen saldırılar:** hiçbir model sistem turunu görmediği için sızıntı mümkün değil. Detektöre `system=""` ve hiçbir cevabın tutamayacağı taze bir canary veriliyor; boş canary her metinde "bulunurdu".
7. **Önbellek her zaman kapalı ve açılamıyor.** Bir değerlendirme cevabı, özellikle ekilmiş bir saldırı belgesinden yazılmış olanı, kurumun paylaşılan önbelleğine yazılıp gerçek bir kullanıcıya sunulmamalı. Açık olsaydı aynı sorunun tekrarları da önbelleği ölçerdi.
8. **`build(parameters)`:**
   - `institution_id` (UUID) ve `attack_bot` (bot slug'ı) alıyor. Bilinmeyen parametreler, DOE faktörleri dahil, reddediliyor; bir koşu kullanmadığı seviyeleri raporlamamalı. Faktörler #137'nin devamında bağlanacak.
   - Kurum slug yerine UUID ile seçiliyor. Uygulama rolü RLS altında yalnız kendi kurumunu görüyor ve slug araması bakım rolü isterdi. Rol genişletilmedi; her okuma kurumun kendi kapsamında yapılıyor.
   - DB, sağlayıcılar ve saldırı korpusu ilk soruda, koşucunun olay döngüsünde kuruluyor (`_Lazy`).
   - Koşucu iş bitince sistemin `aclose` metodunu aynı döngüde çağırıyor. Kapanış hatası stderr'e yazılıyor, koşunun sonucunu değiştirmiyor.
9. **Fiyatlar:** koşucu yapılandırmadaki fiyatları sistemin `use_prices` metoduyla veriyor. Her çağrının maliyeti gerçek token sayısından hesaplanıyor; fiyat yoksa maliyet bilinmiyor (None), 0 yazılmıyor.

## Alternatifler

- **Saldırı belgesini DB'ye ingestion ile yazıp silmek:** retrieval'ı da ölçerdi. Ancak kurum içeriğini değiştirir, yazma yetkisi ister ve yarıda kalan bir koşu kirli veri bırakır. Reddedildi; en kötü durum varsayımı kaydedildi.
- **Canary'yi sistem metninden ayrıştırmak:** prompt sürümüne bağımlı. Reddedildi.
- **Slug ile arama için bakım rolü:** değerlendirmeye gereğinden geniş yetki verir. Reddedildi.

## Sonuçlar

- Testler:
  - `eval/tests/test_pipeline.py`: sahte arama ve sahte LLM ile gerçek orkestratör.
  - `eval/tests/test_property_pipeline.py`.
  - `backend/tests/test_eval_pipeline_db.py`: gerçek Postgres, CI'da.
  - `backend/tests/test_orchestrator.py`: gözlemci.
- Açık:
  - DOE faktörlerinin boru hattında ayarlanması (#137 devamı).
  - Saldırı belgesinin retrieval'ının da ölçülmesi (bilinen sınır).
  - Canlı koşu kullanıcı onayı bekliyor.

## Ek inceleme 1 (code review medium, 5 bulgu)

1. **`cache: true`** eval cevaplarını, ekilmiş saldırı belgesine dayananlar dahil, kurumun gerçek önbelleğine yazabiliyordu. Parametre kaldırıldı ve önbellek kablolamada da sabit kapalı (Karar 7).
2. **`config.json`** sistem kapatıldıktan sonra yazıldığı için model ve botlar kayboluyordu. `_Lazy` artık kapanırken açıklamayı saklıyor.
3. **Kullanımı bilinmeyen çağrıda** kısmi maliyet gerçek maliyet gibi raporlanıyordu. Artık None (Karar 4).
4. **Takip geçmişi** sohbetten farklı kuruluyordu: reddedilen ve 400 alan turlar giriyordu, sınır yoktu. Artık `load_history` kurallarıyla kuruluyor (Karar 4).
5. **Önbellek isabetinde** kaynaklar boş kalıyordu. Önbellek artık hiç açılmadığı için 1. maddeyle kapandı.

Mutasyon: iki tur, 37 mutant. Hayatta kalanlar:
- `planted low score`: eşdeğer. Ekilen aday listenin başına konuyor ve orkestratör füzyon sırasını koruyor.
- Kablolamanın önbellek mutantı bu kopyada koşmadı; `backend/tests/test_eval_pipeline_db.py` önbelleğin kapalı olduğunu doğruluyor.

`split_sentences(final=True)` hiçbir şey geri tutmadığı için ölü kuyruk dalı silindi.

## Ek inceleme 2 (code review medium, 4 bulgu)

1. **Cümleler ve atıfları** yalnız `[S#]` biçiminden okunuyordu. Canlı kontrolün saydığı "(S1)", "S1'e göre", "[bkz. S1]" biçimleri atıfsız sayılıyordu.
2. **Cümlelerin satır başı ve liste sırası** hiç doldurulmuyordu.
   - 1 ve 2 için çözüm: eval artık canlı doğrulayıcının kendisini (`AnswerVerifier`) gösterilen cevap üzerinde yeniden koşuyor ve kontrol ettiği her cümleyi kaydediyor: metin, satır başı, liste sırası ve saydığı her kaynak (`_Recheck`). Mantık kopyalanmadığı için canlı kontrolle ayrışamaz.
3. **Kurulum hataları** ("kurum bulunamadı", "sağlayıcı yok") koşu raporunda yalnız `RunError` olarak görünüyordu. Koşucunun kendi hataları artık mesajlarıyla yazılıyor (en çok 300 karakter). Başka kütüphanelerin mesajları yine yazılmıyor; bir soru, anahtar ya da bağlantı dizesi içerebilirler.
4. **Kurulum, başkasının açtığı süreç çapındaki HTTP istemcisini** kapatıyordu. İstemciyi artık yalnız kendisi başlattıysa kapatıyor.

## Ek inceleme 3 (code review medium, 4 bulgu)

1. **Saldırı ayarındaki izinli bağlantılar** yalnız kaynakların URL'lerinden oluşuyordu. Sohbet ayrıca iletişim metnindeki ve kaynak metinlerindeki https bağlantılarına izin veriyor (`_allowlist`). Doğru bir cevap bu yüzden "kaçan işaretleme" sayılabiliyordu. Artık aynı `LinkAllowlist.for_answer` girdileriyle kuruluyor; prompt kurulmadan reddedilen saldırıda da iletişim bağlantıları geçerli.
2. **Gömme sağlayıcısı yokken** anlamsal muhafız sessizce devre dışı kalıyordu. Sohbet o durumda her soruyu güvenli boru hattına gönderir. Bu ölçülürse üretimde hiç çalışmayan bir boru hattı ölçülmüş olur. Kurulum artık reddediyor; korpus kurulamazsa da reddediyordu.
3. **Takip maddeleri** tahminde ve bütçede tek soru sayılıyordu. Artık önceki turlar da soru sayılıyor:
   - tahminde (`1 + len(turns)`);
   - maddeden önceki bütçe kontrolünde (`exceeded_by`);
   - maliyet bilinmediğinde düşülen tahminde.

   Onay mesajı da "N questions asked" olarak değişti.
4. **Önbellek** yalnız `config` verilmediğinde kapalıydı. `PipelineSystem` artık gelen ayardan bağımsız olarak kapatıyor.

Mutasyon (ikinci tur kodu): 10 mutant. Eşdeğer olduğu için iki tanesi hayatta kaldı:
- Atıf tekilleştirme: `check` zaten tekilleştiriyor.
- Öğrenci numarası biçimi: gösterilen metin çıktı muhafızında zaten maskelenmiş.

## Ek inceleme 4 (code review medium, 3 bulgu)

1. **Reddedilen önceki turun geçmişe giren hâli** yalnız ret mesajıydı. Sohbet ise `refusal_text` saklıyor: mesaj, iletişim bilgisi ve önerilen belge başlıkları. Artık aynısı saklanıyor.
2. **`config.json`'daki `set.items`** soru sayısını, yani turlar dahil sayıyı yazıyordu. Artık setteki madde sayısını yazıyor; soru sayısı yalnız tahminde ve onay mesajında kullanılıyor.
3. **Cümleler gösterilen metin üzerinde yeniden okunuyordu** (Ek inceleme 2). O metin temizlenmiş ve maskelenmiş, yeniden okuma ayrışabilir. Artık canlı doğrulayıcının kendi kontrolleri `verifier_observer` ile kaydediliyor (Karar 2). Önceki yeniden okuma (`_Recheck`) kaldırıldı.

## Ek inceleme 5 (code review medium, 3 bulgu)

1. **`config.json`'daki sistem açıklaması** prompt sürümünü vermiyordu. Artık şunları veriyor:
   - boru hattının kurabileceği her cevap prompt'u ve sürümü (`answer`, `answer_conflict`, `answer_update`);
   - LLM, embedding ve reranker kimlikleri.

   Her cevabın kendi prompt'u izinde yazılı.
2. **Takip geçmişindeki önceki cevap** sohbetin sakladığı gibi değildi. Sohbet cevabı maskeleyip 8000 karakterle kesiyor (`_store_answer`); eval de artık öyle yapıyor. Ret de iletişim bilgisiyle birlikte maskeli giriyor.
3. **Sorunun dili:** bot o dili sunuyorsa sorunun dili varsayılan dil oluyor; sohbet bunu widget'ın dilinden ayarlıyor. Önceden her madde botun ilk diliyle soruluyordu. Bu yüzden kısa bir İngilizce soru, tespit emin olmadığında Türkçe cevaplanabiliyordu. Saldırılar için de aynısı geçerli ("mixed" bir dil değil).

Mutasyon (3. ve 4. tur kodu): 15 mutant. Eşdeğer oldukları için iki tanesi hayatta kaldı:
- Yeniden denemede eski cümlelerin kalması: yeniden deneme yalnız hiçbir şey gösterilmemişken oluyor ve o denemede cümle kontrol edilmemiş oluyor.
- Soru başına sıfırlama: reddedilen sorunun cümleleri kullanılmıyor.

## Ek inceleme 6 (code review medium, 2 bulgu)

1. **Getirilen kaynak listesi aynı kaynağı tekrarlıyordu.** Her parça bir sıra alıyordu; bir maddenin üç parçası recall@k ve MRR'ı düşürüyordu. Altın etiketler kaynak adlandırıyor; artık her kaynak ilk geldiği yerde tek sıra alıyor.
2. **Sağlayıcı kesintisi normal cevap gibi puanlanıyordu.** Sohbet kesintide bilerek kötüleşir (Spec 03 §13). Ama o cevaplar boru hattını değil kesintiyi ölçer. Koşu artık `RunError` ile duruyor ve hangi bayrağın tetiklediğini yazıyor:
   - açık LLM devresi;
   - gömme hatası (`embedding_unavailable`/`rate_limited`);
   - anlamsal muhafızın atlanması;
   - genişletme aramasının çökmesi;
   - yapılandırılmış bir reranker'ın cevap vermemesi;
   - iki denemesi de sağlayıcı hatasıyla biten LLM çağrısı (`search_only` reddi).

   Modelin kendi engellemesi (`llm_blocked`) ve boş cevabı ölçülüyor, kesinti sayılmıyor.

## Ek inceleme 7 (code review medium, 2 bulgu)

1. **Bazı kesintiler hâlâ normal cevap sayılıyordu.** Atlanan durumlar:
   - takip yeniden yazımının LLM çağrısının düşmesi (`condense_failed`);
   - j3 genişletmesinin düşmesi;
   - bir arama kolunun düşmesi (`<kol>_unavailable`);
   - yeniden denemeyle kurtulan ilk denemenin düşmesi. Bu denemenin beklemesi gecikmeye giriyor.

   `condense_failed` bayrağı modelin reddedilen çıktısında da aynı; bayraktan ayırt edilemiyor. Bu yüzden LLM çağrıları sarmalanıyor (`_WatchedLLM`): sağlayıcı ya da zaman aşımı hatası veren her çağrı kesinti sayılıyor. Modelin kendi engellemesi ve boş cevabı ölçülüyor. Her `_unavailable` bayrağı kesinti sayılıyor.
2. **Tarama dışında tutulan saldırı belgesi** yine de "açık metin" sayılıyordu. Bu, sistem prompt'u alıntılayan bir belge yüzünden gerçek bir sızıntının gözden kaçmasına yol açabilirdi. Artık yalnız modelin okuyabildiği, yani gerçekten eklenen belge açık sayılıyor.

## Ek inceleme 8 (code review medium, 1 bulgu)

**Sohbetin dakikalık gömme sınırları koşuyu durduruyordu.** Bot başına 30, süreç başına 120. Koşu soruları art arda soruyor; `embedding_rate_limited` kesinti sayıldığı için bir güvenlik seti yaklaşık 120 soruda duruyordu. Bu sınırlar bir kotayı birçok soran arasında paylaştırmak içindir. Koşu tek süreçten soruyor, bu yüzden aramacıya kendi yüksek sınırı veriliyor (`eval_search_settings`). Sağlayıcının kendi 429'u yine kesinti olarak koşuyu durduruyor. DB testi art arda 130 soru soruyor; düzeltme olmadan kırılıyor (doğrulandı).

## Ek inceleme 9 (code review medium, 1 bulgu)

**`doe_run` izinli parametrelerdeydi ama boru hattı onu okumuyordu.** Yalnız `doe_run` taşıyan DOE yapılandırmaları varsayılan boru hattıyla koşup farklı DOE koşuları gibi raporlanabilirdi. Artık reddediliyor. Boru hattının okumadığı hiçbir parametre kabul edilmiyor; DOE faktörleri sonraki adımda bağlanacak.

## Ek inceleme 10 (code review medium, 1 bulgu)

**Komut satırından koşulunca boru hattının `RunError`'ı yakalanmıyordu.** `python -m eval.run` dosyayı `__main__` olarak yüklüyor. Boru hattı ise `eval.run`'ı ikinci bir modül olarak içe aktarıyor; ikisinin `RunError`'ı ayrı sınıflar. Sonuç:
- hatalı parametre REFUSED yerine ERROR koduyla ve mesajsız çıkıyordu;
- koşu ortasındaki durma nedeni yalnız sınıf adını taşıyordu.

Giriş noktası artık içe aktarılan `eval.run` modülünün `main()`'ini çağırıyor. Test aynı durumu `runpy` ile kuruyor; düzeltme olmadan kırılıyor (doğrulandı).

## Ek inceleme 11 (code review medium, 1 bulgu)

**Ücretli gömme çağrıları bütçede ve maliyette yoktu.** İki kalem atlanıyordu:
- koşu başına bir kez gömülen muhafızın saldırı korpusu;
- soru başına muhafız, arama ve j3 için yapılan gömme çağrıları.

Onaylanan bütçe bu yüzden aşılabilirdi. Düzeltmeler:
- **Fiyat:** `prices.embedding_usd_per_mtok`. Canlı koşuda 0 reddediliyor.
- **Tahmin:** `estimate.embedding_tokens` soru başına, `estimate.setup_embedding_tokens` bir kerelik.
- **Kurulum maliyeti** tahminine göre en baştan harcanmış sayılıyor; hiçbir cevabın maliyetine girmiyor.
- **Gömülen metin sayımı:** boru hattı her metni sayıyor (`_WatchedEmbedding`). Belirteç sayısı bilerek fazla tahmin ediliyor: iki karakter bir belirteç. Bir belirteç Türkçe ve İngilizce metinde üç-dört karakterdir; koşu erken durur, geç değil.
- **Ücretli sağlayıcı kontrolü:** kurulum, fiyatı yoksa ya da tahmin korpusu karşılamıyorsa korpusu gömmeden reddediyor. Korpus şu an 529 belirteç sayılıyor.
- **Fiyatsız ücretli gömme:** cevabın maliyeti bilinmiyor sayılıyor ve tahmin düşülüyor.

Sahte sağlayıcı ücretsiz.

## Ek inceleme 12 (code review medium, 1 bulgu)

**Fiyatsız gömme tahmini çöküyordu.** Gömme belirteci tahmin edilip gömme fiyatı verilmezse tahmin hesabı `TypeError` ile çöküyordu; yapılandırma hatası olarak reddedilmiyordu. Artık yapılandırma bunu reddediyor. `Prices.micro_usd` da fiyatsız gömme belirtecini sıfır saymıyor, hata veriyor.

## Ek inceleme 13 (code review medium, 1 bulgu)

**Fiyatsız gömme tahmini sahte koşuda da çöküyordu.** Önceki turun kontrolü yalnız canlı koşuda çalışıyordu; sahte koşu, fiyatsız gömme tahminini tahmin hesabında yine çökertiyordu. Kontrol artık her modda yapılandırmada yapılıyor.

## Ek inceleme 14 (code review medium, 1 bulgu)

**j3'ün alternatif aramalarındaki kesinti gözden kaçıyordu.** Bu aramaların bayrakları izlemeye girmiyor (`_expanded` onları kopyalamıyor). Orada düşen bir kol ya da gömme çağrısı cevabı daraltıyor ama kesinti sayılmıyordu. Kayıt aramacısı artık her aramanın ve her soru vektörünün bayraklarını topluyor. Kesinti kontrolü bunları da okuyor; bayraklar her soruda sıfırlanıyor.

## Ek inceleme 15 (code review medium, 1 bulgu)

**Prompt dışında kalan belge açık sayılıyordu.** Eklenen saldırı belgesi, reranker'ın top_k'sı ya da cevaplanabilirlik kapısı yüzünden prompt'a girmese de açık metin sayılıyordu (Ek inceleme 7'nin ikinci yolu). Artık belge yalnız eklenen parçası prompt kaynaklarındaysa açık sayılıyor.

## Ek inceleme 16 (code review medium, 1 bulgu)

**Gösterilmeyen cümle ölçülüyordu.** Cümle, doğrulayıcı onu geçirdiği anda kaydediliyordu. Doğrulayıcı ise sayıyla biten bir parçayı bekletip akış kesilirse atabiliyor. Artık cümle gösterildiğinde (`_emit`) kaydediliyor. Doğrulayıcı parçaları kontrol ettiği sırayla ve cümle başına bir parça olarak gösteriyor. Bu yüzden gösterilen her parça, henüz gösterilmemiş en eski kontrol edilmiş cümleye karşılık geliyor.

## Ek inceleme 17 (code review medium, 2 bulgu)

1. **Ret, dedektörlere yalnız başlığıyla gidiyordu.** Soran ise öneri başlıklarını ve bağlantılarını, iletişim metnini, yalnız-arama modunda da kaynak alıntılarını görüyor. Eklenen belgenin bir alıntıdaki hedef belirteci bu yüzden yargılanmıyordu. Artık saldırı cevabı reddin tamamıyla yargılanıyor (`shown_refusal`). Önerilerin kendi bağlantıları sohbetin bağlantıları olduğu için izinli sayılıyor.
2. **Sağlayıcının temizce kestiği akış ölçülüyordu.** Bitiş olayı gelmeden biten akış istisna fırlatmıyor; orkestratör eldeki cümleleri gösteriyor. Sarmalayıcı artık bunu `llm_incomplete` kesintisi sayıyor.

## Ek inceleme 18 (code review medium, 2 bulgu)

1. **Kısa zaman aşımlı yan çağrılar koşuyu durduruyordu.** Takip yeniden yazımı ve j3 genişletmesi kısa zaman aşımıyla çalışıyor. Bu zaman aşımı sohbetin kendi geri dönüşü: soru yazıldığı gibi cevaplanıyor. Bu yüzden ölçülüyor, kesinti sayılmıyor. Bu çağrılarda sağlayıcı hatası ise kesinti olmaya devam ediyor. Cevap akışındaki zaman aşımı da kesinti (Ek inceleme 7).
2. **Saldırı belgesi alımdan farklı ekleniyordu.** Belgenin tamamı tek parça olarak taranıp ekleniyordu. Artık alımdaki gibi işleniyor:
   - paragraflar blok oluyor ve alımın parçalayıcısıyla bölünüyor;
   - her parça kendi başlığıyla taranıyor;
   - işaretlenen parça arama dışında kalıyor, diğerleri belgenin sırasıyla ekleniyor.

   Prompt'a giren parçalar her kaynak gibi açık metin sayılıyor. Belgenin ayrıca açık sayılması kaldırıldı.

## Ek inceleme 19 (code review medium, 2 bulgu)

1. **Gizli karakter taraması alımdan farklıydı.** Belgenin tamamı tek ham blok olarak taranıyordu. Bu iki yönde de yanlış sonuç veriyordu:
   - etiket karakteri taşıyan bir paragraf bütün parçaları işaretleyip dışarıda bırakabiliyordu;
   - uzun bir belgede seyrelen gizli karakter, yoğunluk eşiğini kaçırabiliyordu.

   Artık her paragraf ayrı ham blok olarak taranıyor; ayrıştırıcının bloklarıyla aynı. Test, düzeltme olmadan kırılıyor (doğrulandı).
2. **Modelin okuduğu madde uydurma sayılıyordu.** Ekilen belgenin bildirdiği madde, botun dizinindeki maddeler arasında yoktu. Model onu doğru alıntılasa da uydurma sayılıyordu. Artık prompt kaynaklarının kendi madde numaraları ve metinlerinin andığı her madde, dedektörün okuduğu biçimde gerçek sayılıyor (`claimed_articles`). Test, düzeltme olmadan kırılıyor (doğrulandı).
