# Test konsolu: izli deneme ucu

- **Tarih:** 2026-12-17
- **Durum:** Kabul
- **İlgili:** Spec 05 §6.1 (Bot ayrıntısı › Test konsolu), RAG-001, SEC-011, SEC-030, SEC-063, API-060; issue #109

## Bağlam
Editör, botu yayınlamadan önce kendi içeriğiyle denemek ve cevabın neden öyle çıktığını (hangi parçalar, hangi skorlar, hangi aşama ne kadar sürdü) görmek istiyor. Widget yalnız yayımlanmış botla ve anonim oturumla konuşuyor.

## Karar
- **Uç:** `POST /admin/api/institutions/{id}/bots/{bot}/console` (Owner, Editor; CSRF). Gövde `{question ≤1000, language?}`. Akış değil, tek JSON cevap: konsol bir okuma aracı, akış gerektirmiyor.
- **Aynı hat:** widget'ın orkestratörü kullanılıyor. Giriş muhafızı, kişisel veri maskeleme (LLM'e giden metin maskeli), cevap muhafızları, kurumun ve botun token bütçesi (`metered`) aynen geçerli; bütçe bitince arama modu. Bot taslakta da olsa içerik aranıyor ("taslak içerikle deneme").
- **Saklama yok:** konuşma, mesaj ve `query_traces` satırı yazılmıyor. Deneme son kullanıcı trafiği değil; analitiği, bilgi boşluklarını ve konuşma listesini kirletmesin. İz yalnız cevapta dönüyor. Log satırı (`console_answered`) yalnız kimlik, hat ve sayılar taşıyor.
- **İz:** soru ve cevap metni dışında hat, sorgu sınıfı, önbellek isabeti, prompt/model sürümü, token, ilk token ve toplam süre, aşama süreleri, bütçe aşımları, bayraklar, getirilen parçalar (en çok 50). Parçalar iç chunk kimliğiyle değil, belgenin genel kimliği, başlığı ve parça sırasıyla adlandırılıyor; başka bota ait ya da silinmiş parça adsız, yalnız skorlarıyla.
- **Sınırlar:** üye başına dakikada `RATE_CONSOLE_PER_MINUTE` (varsayılan 10); platform, kurum ve bot katmanları widget'la ortak, böylece denemeler son kullanıcıların payını aşamaz. Soğuma (cooldown) yok: sorgulayan kimliği bilinen bir panel üyesi; saldırı sorusu yine reddediliyor.
- **Panel:** Bot ayrıntısından "Test konsolu" (yalnız Owner/Editor; viewer'a bağlantı yok, ekran açıklama gösteriyor). Cevap düz metin olarak gösteriliyor: modelin yazdığı hiçbir şey panelde işaretleme ya da bağlantı olmuyor (SEC-026; widget'taki Markdown görünümü burada gereksiz, `[S#]` işaretleri olduğu gibi okunuyor). Atıf bağlantısı yalnız http(s) ve belgenin kendi adresinden. İzdeki parçalar belge sayfasına bağlanıyor. Bot iki dil sunuyorsa cevap dili seçilebiliyor.
- **Önbellek:** cevap önbelleği widget'takiyle aynı (anahtar bot + içerik sürümü + prompt + model + dil); izde `cache_hit` görünüyor.

## Alternatifler
- *Konsol sorularını `channel = "panel"` konuşması olarak saklamak:* migration ve analitikte ayıklama gerektirir; denemenin değeri anlık.
- *Akışlı (SSE) cevap:* widget'taki deneyimi taklit eder ama iz zaten sonda; konsolda gereksiz karmaşıklık.
- *Ayrı, önbelleksiz hat:* izin üretimdeki davranışı göstermesi amaçlanıyor; ayrı hat yanıltır.

## Sonuçlar
- Konsol gerçek LLM çağırır ve bütçeden harcar; sınır üye başına.
- İz alanları ileride `query_traces`'e eklenen alanlarla genişletilebilir; panel bilinmeyen aşama adlarını olduğu gibi gösterir.

## Ek inceleme 1 (code review medium, 1 bulgu)
- **Platform katmanı:** konsol, widget isteklerinin saydığı platform geneli (`global`) katmanı atlıyordu; olay anında ya da yük altında konsol soruları sağlayıcıyı korumak için konan tavanı geçebilirdi. Konsol artık `global`, `institution`, üye ve `bot` katmanlarının hepsine sayılıyor. Test: platform ya da kurum katmanında yer bir soruluk olduğunda ikinci soru 429. Mutasyon: katman çıkarılınca test kırılıyor.

## Ek inceleme 2 (code review medium, 1 bulgu)
- **Cevap dili:** orkestratör cevabın dilini sorudan algılıyor; istenen dil yalnız algılanamazsa kullanılıyor. Konsol ise istenen dili cevap dili diye bildiriyordu: iki dilli botta "İngilizce" seçilip Türkçe sorulduğunda cevap Türkçe, yanıt `language="en"`. Algılanan dil artık izde (`Trace.language`) taşınıyor ve konsol onu döndürüyor; seçici "Varsayılan dil" olarak açıklamasıyla adlandırıldı, iz özeti kullanılan dili gösteriyor. Seçimi bağlayıcı yapmak widget'la farklı davranış olurdu (konsolun amacı aynı hattı göstermek), o yüzden seçilmedi. Test: iki dilli botta `en` istenip Türkçe sorulunca `tr`, İngilizce sorulunca `en`. Mutasyon: iki değişiklikten biri geri alınınca test kırılıyor.

## Ek inceleme 3 (code review medium, 1 bulgu)
- **Önbellekteki bozuk atıf:** önbellekten gelen cevabın atıf listesi JSON; eski ya da bozuk bir satırda nesne olmayan öğe (ör. `null`) olabilir. Orkestratör bunları atlıyor, konsol ise `.get` çağırıp 500 veriyordu. `console_out` artık yalnız nesne öğeleri alıyor, numaralar sırayla kalıyor. Test: `test_property_console.py` atıf öğesi olarak her JSON değerini üretiyor; `@example([None, "x", {...}])` sabit. Mutasyon: süzgeç çıkarılınca test kırılıyor. Widget'ın `citations_out` yardımcısında aynı kusur bu PR'dan önce de var; kapsam dışı, ayrı iş olarak raporlandı.
