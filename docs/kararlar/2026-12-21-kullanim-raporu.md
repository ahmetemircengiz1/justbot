# Günlük kullanım ve maliyet raporu (#161)

Tarih: 2026-12-21 · Gereksinimler: OPS-080, OPS-081, OPS-060, SEC-002, SEC-049

## Bağlam

Gösterge (#112) son 7/30 günü her istekte mesajlardan sayıyor; saklama süresi dolan konuşmalar silinince o günlerin kullanımı da kayboluyor. OPS-080 kurum ve bot bazında kalıcı günlük rapor, panelde gösterge ve Owner'a aylık özet istiyor; OPS-081 birim ekonomisini (soru başına maliyet, önbellek isabeti, LLM'siz ret oranı) LP modelinin cᵢⱼ ve hᵢ girdisi olarak istiyor (#138).

## Karar

- **Tablo `usage_daily`** (migration 031): kurum × bot × yerel gün başına bir satır; soru, cevaplanan, reddedilen, LLM'siz ret (izi token faturalamamış ret), yalnız-arama, yarıda kalan, önbellek isabeti, giriş/çıkış token, maliyet. FORCE RLS, kiracı politikası; bot yabancı anahtarı yok: silinen botun kullanımı ay toplamında kalır, panelde "Silinmiş bot" olarak görünür.
- **Hesap:** işçi saatte bir her kurumun son 3 yerel gününü mesajlardan ve izlerden yeniden sayar ve satırları upsert eder (aynı girdi → aynı satır; yarıda kalan geçişi bir sonraki tamamlar). Yeniden sayım kayıtlı bir günü asla küçültmez (her sayı `GREATEST`; maliyet tutulan tokenlardan): kurum konuşmaları 1 gün saklayabilir, silinen mesaj harcanmış kullanımı geri almaz. Gün sınırı içerik saat dilimidir (bütçelerle aynı). Kurumlar `usage_institutions()` (SECURITY DEFINER, yalnız kimlik, yalnız kiracısız oturumda) ile listelenir; her kurum kendi kiracı oturumunda, `pg_try_advisory_xact_lock(6002, kurum)` ile hesaplanır: kilidi başka işçi tutuyorsa atlanır (OPS-060).
- **Maliyet:** geçiş anındaki liste fiyatı × token; fiyat tanımlı değilse NULL ("–"), asla sahte sıfır değil. Bir dönemde fiyatsız bir gün varsa dönemin maliyeti de bilinmiyor sayılır (kısmi toplam gösterilmez).
- **Panel:** `GET /admin/api/institutions/{id}/usage?days=7|30` (her üye, göstergeyle aynı); günlük ve bot bazında sayılar, soru başına maliyet, son hesaplama zamanı. Gösterge sayfasında bot tablosu ve toplam satırı (önbellek isabeti ve LLM'siz ret oranı cevaplara oranla).
- **Aylık özet:** yeni ayın 3. gününden itibaren (son günün geç gelen izleri sayılmış olsun diye), kurumun kilidi altında ve önce ayın **her günü** saklamanın tuttuğu mesajlardan gün gün (günde bir sınırlı sorgu) yeniden sayılarak: saatlik geçişlerin kaçırdığı ya da yarım saydığı günler tamamlanır, hiçbir sayı küçülmez; kayıtlı tokenlar hesaplandıkları fiyatta kalır, yalnız sonradan bulunan tokenlar (ya da hiç fiyatlanmamış gün) o günkü fiyatla eklenir Owner'lara TR+EN e-posta: yalnız sayılar, soru metni yok. `usage_reports` satırı e-postadan önce yazılır: bir ay en fazla bir kez gönderilir (gönderilemeyen adres günlüğe yazılır, yeniden denenmez). Kullanımı olmayan ay işaretlenir, e-posta gitmez.

## Alternatifler

- Her soruda sayaç artırmak: sohbet yoluna yazma ve kilit ekler, silinen/yeniden denenen cevaplarda kayar; reddedildi.
- Redis'te tutmak: kalıcı değil, RLS dışı; reddedildi.
- Göstergeyi doğrudan bu tablodan okumak: gösterge anlık kalmalı (soru sayısı); rapor bir saate kadar gecikmeli. İkisi ayrı bölüm.

## Sonuçlar

- Saklama 1 gün olsa da günler küçülmez (yukarıda); bir gün yalnız saklama içindeki mesajlarla büyüyebilir.
- Fiyat değişince yalnız son 3 gün yeni fiyatla yeniden hesaplanır; eski günler hesaplandıkları fiyatta kalır.
- `tests/test_usage_daily.py` (idempotentlik, yerel gün, LLM'siz ret, fiyatsız maliyet, kilit, kurum listesi kiracıya kapalı, aylık özet bir kez, panel uç ve başka kurum 404), `tests/test_property_usage.py`, `tests/test_tenant_isolation.py` kanaryaları, `panel/test/usage.test.tsx`.

## Ek inceleme 1: 3 bulgu, düzeltildi

- Özet yalnız son 3 günü sayan satırlarla gidebiliyordu (dağıtımdan sonraki ilk ay, günlerce kapalı kalan worker): ay, göndermeden önce baştan sayılır.
- Özet kilit almıyordu; bir worker son günü yeniden sayarken öteki ayı işaretleyip gönderebilirdi: aynı danışma kilidi alınır, alınamazsa bir sonraki geçiş dener.
- Özet ayın ilk saatinde gidiyordu; son günün geç izleri eksik kalabilirdi: 3. günden önce gönderilmez.

## Ek inceleme 2: 2 bulgu, düzeltildi

- Ay sonu yeniden sayımı kayıtlı günlerin maliyetini o günkü fiyatla (ya da fiyat yoksa NULL ile) eziyordu: yalnız satırı olmayan günler yazılır (`ON CONFLICT DO NOTHING`).
- Bütün ayı tek sorguda saymak büyük kurumda zaman aşımına düşüp her saat yinelenebilirdi: eksik günler gün gün, sınırlı sorgularla sayılır; normalde hiç eksik gün yoktur ve sorgu çalışmaz.

## Ek inceleme 3: 2 bulgu, düzeltildi

- Yalnız satırı olmayan günleri doldurmak, erken ve yarım sayılmış günü düzeltmiyordu: ay sonunda her gün gün gün yeniden sayılır (`GREATEST`).
- Fiyatsız kaydedilmiş gün ayın maliyetini kalıcı olarak "bilinmiyor" bırakıyordu: fiyatlanmamış gün o günkü fiyatla fiyatlanır; fiyatlı günün eski tokenları eski fiyatında kalır, yalnız fark yeni fiyatla eklenir (test).

## Ek inceleme 4: 2 bulgu, düzeltildi

- Mesajları saklamadan düşmüş, fiyatsız kaydedilmiş gün ayın maliyetini bilinmez bırakıyordu: ay sonunda, fiyat varsa, kalan fiyatsız günler kayıtlı tokenlarından fiyatlanır.
- Fiyat yokken tokenları artan fiyatlı gün eski maliyetini koruyup eksik ama "bilinen" maliyet gösteriyordu: tokenlar arttıysa maliyet bilinmiyor (NULL) olur.

## Ek inceleme 5 (M11 son inceleme): 1 bulgu, düzeltildi

- Bütün kurumlar hata verse de geçiş başarılı sayılıyor, durma alarmı hiç çalmıyordu: geçiş diğer kurumları yine sayar, sonunda hata verir; zamanlayıcı başarısız kaydeder (test).

## Ek inceleme 6 ve 7: geri alındı, karar

- 6. turda "bir kısmı hata verirse birikim" kuralı denendi; 7. tur 5 sorun buldu (bütçe dolunca hepsi başarısız olsa da başarılı sayılması, kesinti ortasında başarısızlığın gizlenmesi, alarmın 3 saatten 25 saate kayması, birikim alarmının yanlış yönlendirmesi, dönüşümlü hata verenin hiç alarm vermemesi).
- **Karar:** tek kurumun hatası da koşuyu başarısız sayar. Diğer kurumlar yine işlenir, log hatalı kurumu adıyla söyler, kalıcı hata birkaç saatte alarm verir. SEC-132 için tek kurumun silinmemesi de alarm gerektirir; "herkes için alarm" bedeli kabul. `Partial` yalnız bütçe dolduğunda.
- 8. tur: testler hata mesajını eşleştirir, saklama testinde hatalı kurum önce gelir (yoksa erken duran döngü testten kaçardı); hem bütçe dolup hem kurum hatası olan geçiş `..._unfinished` loglar.
