# Sohbet SSE ucu (#95)

## Bağlam

M6'nın sohbet kapısının çekirdeği `POST /v1/chat/messages`: widget oturumuyla gelen bir soruyu RAG orkestratöründen geçirip **SSE** olarak akıtıyor (Spec 05 §3.1, API-010, API-011). Bu uca kadar orkestratör, kota defteri, giriş muhafızı, soğuma, katmanlı hız sınırı ve konuşma kilidi ayrı ayrı yazılmış ve test edilmişti; hiçbiri uygulamaya bağlı değildi.

## Karar

1. **Akıştan önce bütün denetimler.** Soruyu reddedebilecek her denetim akış başlamadan çalışıyor; ret sıradan bir problem+json cevabı (401, 403, 404, 429, 503). Sıra:
   1. sohbet origin'i;
   2. oturum token'ı (widget, origin, anahtar ve mod yeniden denetleniyor, #94);
   3. sağlayıcılar (yoksa 503);
   4. bot: widget'ta olmalı ve yayında olmalı, yoksa 404;
   5. konuşma: oturumun kendi öznesinin, aynı widget ve botun, açık konuşması olmalı; değilse 404;
   6. giriş muhafızı biçim denetimi;
   7. katmanlı hız sınırı (`check_rate`);
   8. soğuma;
   9. soru hakkı (`spend_question`).
2. **Ham metin tek yerde.** Giriş muhafızı ham soruyu bir kez okuyor; logu maskeli (SEC-013). Sonrası, sağlayıcıya giden her şey dahil, yalnız `pii.mask` çıktısıyla çalışıyor. Cevap da saklanmadan önce yeniden maskeleniyor: bir kaynak, çıktı muhafızının yakalamadığı kişisel veri alıntılamış olabilir.
3. **Kota.** Orkestratör yalnız ölçülü sağlayıcıları görüyor (`MeteredLLM`, `MeteredEmbedding`); her soru `metered(QuotaScope(kurum, bot))` içinde koşuyor. Bütçe yetmezse çağrı yapılmıyor ve cevap arama modunda dönüyor. İstemci ayrılırsa sağlayıcı akışı iptal ediliyor; faturalanan miktar yine deftere yazılıyor.
4. **Akış.** Cevap kendi görevinde üretiliyor, yanıt olayları bir kuyruktan okuyor:
   - beklerken 15 sn'de bir yorum satırı;
   - 60 sn'de `error` (`request_timeout`) ile kesiliyor;
   - istemci ayrılınca görev iptal ediliyor;
   - beklenmeyen hata `error` (`internal`) olayıyla bitiyor, ayrıntısı dışarı sızmıyor.
5. **Olaylar.** Sıra `meta` → (`notice`) → `delta`… → `citations` → `done`.
   - Ret ve geri çekme tek biçimde: `replace {text, reason, refusal}`. `refusal`, istemcinin metin olarak çizdiği yapılandırılmış parçaları taşıyor.
   - Arama modunda önce `notice degraded_mode` geliyor; maskeleme olduysa `notice pii_masked`.
   - `done`, oturum cevabındaki biçimde kalan hakkı taşıyor.
6. **Birden çok botlu widget.** `bot_id` gönderilmezse tek botlu widget'ta o bot seçiliyor; birden çok botlu widget'ta 400 dönüyor. Otomatik yönlendirme (`routed`, `choose_bot`) M9'da.
7. **Soğuma (SEC-012).** Aynı özne 10 dakikada 3 yüksek saldırı sinyali üretirse 30 dakika boyunca yalnız kibar ret alıyor. Soğumadaki soru hak harcamıyor ve saklanmıyor; `done.usage` null.
8. **Konuşma kilidi.** Akış içinde alınıyor. Meşgul konuşma `error conversation_busy` olayı alıyor; bu durumda soru hakkı zaten harcanmış oluyor. Tek istemcide nadir görüldüğü için kabul edildi.
9. **Saldırı külliyatı.** Açılışta ölçüsüz sağlayıcıyla bir kez vektörleniyor (platform maliyeti). Başarısız olursa etiketsiz bir külliyat kullanılıyor; her soru güvenli hatta (j2) koşuyor ve izde "anlamsal denetim atlandı" bayrağı oluyor (kapalı başarısızlık).

## Alternatifler

- **Denetimleri akış içinde `error` olayıyla vermek:** reddedildi. İstemci her ret için akışı ayrıştırmak zorunda kalırdı; 429'un `Retry-After` başlığı da kaybolurdu.
- **Kilidi akıştan önce almak:** reddedildi. Yanıt hiç okunmazsa kilit ve yenileyici görev sahipsiz kalırdı.
- **Birden çok botta ilk botu seçmek:** reddedildi. Kullanıcı yanlış bota sorduğunu bilmeden cevap alırdı.

## Sonuçlar

- `app.state.chat` uygulamaya bağlandı: orkestratör, aramacı, ölçülü sağlayıcılar, soğuma ve kilit.
- Yeni ortam değişkeni yok; mevcut hız sınırı, soru hakkı, kota ve muhafız ayarları kullanılıyor.
- `#96` (geri bildirim, konuşma silme, atıf ayrıntısı) aynı oturum doğrulamasını kullanacak.

## Ek inceleme 1

İlk tur 3 bulgu verdi, hepsi düzeltildi.

1. **Yarıda kalan cevap da saklanıyor.** İstemci ayrılınca, 60 sn sınırı kesince ya da bir kesinti (ör. arama 503) olunca cevap satırı, iz, konuşmanın etkinliği ve anlamsal saldırı sinyali kayboluyordu.
   - Bu kayıtlar artık `finally` içinde, iptale karşı korunarak (`asyncio.shield`) yazılıyor.
   - Satır yeni `interrupted` ret sebebini taşıyor; migration 018 kısıtı genişletiyor. Downgrade, eski kısıtı `NOT VALID` olarak geri ekliyor: RLS yüzünden migration rolü mevcut satırları yeniden yazamıyor.
   - Konuşma hafızası `interrupted` satırları, muhafız retleri gibi atlıyor.
   - Eşdeğer mutant: korumayı kaldırmak testlerde fark etmiyor, çünkü tek iptal zaten kayıt bitene kadar bekleniyor. Koruma, ikinci bir iptale karşı savunma katmanı olarak kaldı.
2. **`meta` yalnız var olan konuşmayı bildiriyor.** Yeni konuşma `meta`'dan önce oluşturuluyor; kilit ya da Redis hatasında da kimlik geçerli kalıyor. Soğumadaki soru konuşma başlatmıyor ve `conversation_id` null dönüyor.
3. **Dil botun dillerinden seçiliyor.** Varsayılan dil botun ilk dili. Botun sunmadığı bir dil isteği yok sayılıyor; konuşmanın dili de botun dilleri arasında değilse yine botun ilk dili kullanılıyor.

## Ek inceleme 2

İkinci tur 4 bulgu verdi, hepsi düzeltildi.

1. **Tamamlanan cevabın kaydı da korunuyor.** Kayıt sırasında istemci ayrılırsa ya da süre dolarsa tamamlanmış cevap da kayboluyordu. Kayıt artık her iki yolda da `asyncio.shield` ile korunuyor. Görev güçlü bir referansla tutuluyor ve kapanışta bitmesi bekleniyor (`ChatService.drain`).
2. **Önce cevap, sonra sinyal.** Cevap ve iz artık saldırı sinyalinden önce yazılıyor. Redis hatasında yalnız sinyal kayboluyor (loglanıyor), cevap kaybolmuyor.
3. **Hak, muhafız kaydından sonra harcanıyor.** Muhafız kararı loglanıyor ve yüksek sinyal kaydediliyor; soru hakkı ancak bundan sonra harcanıyor. Redis hatası artık soru hakkına mal olmuyor.
4. **Hız sınırı veritabanından önce.** Kurum, widget, oturum ve IP katmanları her şeyden önce sayılıyor; böylece bilinmeyen bot ya da konuşma denemeleri de sayılıyor. Bot katmanı, bot bilinince ayrıca sayılıyor.

## Ek inceleme 3

Üçüncü tur 4 bulgu verdi, hepsi düzeltildi.

1. **Soğumada konuşma kimliği korunuyor.** Kimlik `meta`'da yalnız soğumadaki soru yeni bir konuşma başlatacak olsaydı null dönüyor; var olan konuşmanın kimliği korunuyor.
2. **Teslim edilmiş cevap kendi sonucunu koruyor.** İstemci cevabın ya da retin tamamını aldıktan sonra kesilirse (ör. önbellek yazımı sırasında) satır `interrupted` olmuyor; asıl sonucuyla saklanıyor. İzde `interrupted` bayrağı kalıyor.
3. **Pompa dış iptali yutmuyor.** Pompa üreticinin kendi iptalini yutuyor. Kendi görevine gelen iptali ise (`cancelling()`) iletiyor.
4. **Soğumadaki denemeler loglanıyor.** Muhafız kararı soğuma denetiminden önce loglanıyor. Kural gereği birim testler log satırına bakmadığı için bu madde için test yok.

## Ek inceleme 4

Dördüncü tur 3 bulgu verdi, hepsi düzeltildi.

1. **Soru hakkı, konuşma alınınca harcanıyor.** `prepare` kalan hakkı sayaç artırmadan denetliyor (`require_question`); hak yoksa yine `Retry-After`'lı sıradan bir 429 dönüyor. Asıl harcama konuşma kilidi alındıktan sonra yapılıyor; meşgul konuşma (409) ya da kilit hatası soru hakkına mal olmuyor. Bu iki adım arasında aynı özneden gelen eşzamanlı bir soru hakkı bitirirse akış `error usage_limit_reached` olayıyla bitiyor.
2. **Saldırı külliyatı yeniden kuruluyor.**
   - Açılıştaki geçici bir sağlayıcı hatasında külliyat arka planda dakikada bir yeniden kuruluyor. Bu sürede sorular güvenli hatta (j2) koşuyor ve izde "denetim atlandı" bayrağı oluyor.
   - Eşikler tutarsızsa (`GUARD_ATTACK_NEAR > GUARD_ATTACK_THRESHOLD`) uygulama açılmıyor.
3. **Kayıt güvencesi geçmiş okumasını da kapsıyor.** Kesilen cevabın kaydı, soru saklandıktan hemen sonra başlıyor; geçmiş okunurken gelen bir kesinti ya da iptal de cevap satırını ve izi bırakıyor.

## Ek inceleme 5

Beşinci tur 3 bulgu verdi, hepsi düzeltildi.

1. **Önce kayıt, sonra harcama.** Yeni konuşma ve soru tek işlemde saklanıyor, soru hakkı ondan sonra harcanıyor; başarısız ya da iptal edilen kayıt soru hakkına mal olmuyor. Kesilen cevabın kaydı, harcanmış sorudan itibaren geçerli.
2. **`meta`, soru saklanıp hak harcandıktan sonra gidiyor.** Paralel bir soru hakkı bitirirse akış yalnız `error usage_limit_reached` içeriyor; hiçbir konuşma kimliği duyurulmuyor. Saklanan soru cevapsız kalıyor ve konuşma hafızası onu atlıyor. Kilit hatası ya da meşgul konuşma da artık `meta`'sız bir `error` olayı.
3. **Atıflar da maskeli saklanıyor.** Atıfların başlık, madde ve alıntı metinleri de kaynaklardan geldiği için cevap metniyle aynı biçimde maskelenip saklanıyor. İstemciye giden atıflar değişmedi: kurumun yayımladığı içerik.

## Ek inceleme 6

Altıncı tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Kilit, kesilen cevap saklanana kadar tutuluyor.** Kayıt bir iptalden sonra da sonuna kadar bekleniyor; iptal ancak ondan sonra iletiliyor. Böylece sonraki sorunun hafızası bu turu eksiksiz görüyor.
2. **Harcama, sorunun kaydıyla aynı işlemde.** Soru hakkı, soruyu (ve yeni konuşmayı) yazan transaction'ın içinde, commit'ten hemen önce harcanıyor:
   - Hak reddedilirse satırlar geri alınıyor; geride hiçbir şey kalmıyor.
   - Ekleme başarısız olursa hak harcanmıyor.
   - Uygulama rolünün DELETE yetkisi olmadığı için sonradan silmek yerine bu yol seçildi. Transaction yalnız bir Redis çağrısı boyunca açık kalıyor.
   - Akış artık başladığı için yarışta kaybedilen hak hâlâ HTTP 429 değil, `error usage_limit_reached` olayı. Olay artık `resets_at` ve `resets_local` alanlarını taşıyor.

## Ek inceleme 7

Yedinci tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Sorunun kaydı iptale rağmen tamamlanıyor.** Soru kaydı (ve harcama) bir iptale rağmen sonuna kadar götürülüyor (`_through_cancel`). Ardından cevap satırı `interrupted` olarak yazılıyor ve iptal ondan sonra iletiliyor.
   - Kabul edilen kalan risk: hak harcandıktan sonra commit'in kendisi başarısız olursa o soru hakkı geri verilmiyor.
   - Gerekçe: sınırlayıcının iade işlemi yok ve pencere tek bir commit kadar dar.
2. **Süre dolduğunda önce kuyruk boşaltılıyor.** Süre dolduğunda üreticinin kuyruğa koyduklarını pompa önce gönderiyor. Sınırın hemen içinde biten cevap artık zaman aşımı diye bildirilmiyor.

## Ek inceleme 8

Sekizinci tur 3 bulgu verdi, hepsi düzeltildi.

1. **`done`, kilit bırakıldıktan sonra gidiyor.** `done` olayı konuşma kilidi bırakıldıktan sonra gönderiliyor, bırakma da (`ConversationLock.hold`) iptale karşı korunuyor. `done` gelir gelmez ayrılan istemci, sonraki sorusunda 409 almıyor. Süre dolduğunda boşaltılan bir `done` akışın sonu sayılıyor; ardından zaman aşımı olayı gelmiyor.
2. **Commit başarısız olursa soru hakkı geri veriliyor.** Harcama, sorunun kimliğiyle (`member`) kaydediliyor. Commit ya da sonrası başarısız olursa `refund_question` aynı kaydı sınırlayıcıdan siliyor (`TieredLimiter.forget`). Ek inceleme 7'deki kabul edilen risk böylece kapandı. İadenin kendisi de başarısız olursa yalnız loglanıyor; pencere hakkı kendiliğinden geri getiriyor.
3. **Kapanış, süren cevapları da bekliyor.** Her cevap akışı çalıştığı sürece `ChatService._pending`'de duruyor. `drain` (kapanışta, veritabanı ve Redis kapanmadan önce) süren cevapların cevap satırını ve izini yazmasını bekliyor.
