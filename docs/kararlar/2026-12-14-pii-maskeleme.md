# Son kullanıcı metninde PII maskeleme

- **Tarih:** 2026-12-14
- **Durum:** kabul edildi
- **İlgili:** Spec 04 §6, SEC-030, SEC-031, SEC-032, SEC-022 (yardımcı); issue #80

## Bağlam

Son kullanıcı sorusu LLM'e, embedding sağlayıcısına, loga, veritabanına ya da önbelleğe gitmeden önce maskelenmeli (SEC-030). Maskelenmemiş metin hiçbir kalıcı depoya yazılmamalı (SEC-031). Kullanıcılar numaraları farklı biçimlerde yazıyor: gruplu, tireli, parantezli, başka yazı sistemlerinin rakamlarıyla, tam genişlikli harflerle. Gizli karakter de ekleyebiliyorlar.

## Karar

- **Servis:** `app/services/privacy/pii.py`. `mask(text, student_format=)` → `Masked(text, kinds)`; `detect()` aynı normalize edilmiş metin üzerinde aralıkları veriyor (çıktı muhafızı #82 kullanacak).
- **Önce normalizasyon** (`normalize_text`): gizli karakterler rakamları bölemiyor.
- **Aynı uzunlukta okuma görünümü:** her yazı sisteminin ondalık rakamı ASCII rakam, tek karakterlik uyumluluk biçimleri (tam genişlikli harf ve @) düz karakter okunuyor. Bulunan aralık doğrudan özgün metne eşleniyor.
- **Sayılar:**
  - İki rakam arasında en çok iki ayırıcı olabiliyor (` .-/()`, sekme, bölünmez boşluk).
  - Bir rakam dizisi adaylara yalnız ayırıcılarda bölünüyor. Yan yana iki sayı ayrı ayrı değerlendiriliyor; uzun bir sayının ortasından kısa bir sayı çıkmıyor.
  - Aday uzunluğu 10–19 rakam: başlangıç başına en çok on aday, süre doğrusal.
- **Türler:**
  - TCKN: sağlama.
  - Telefon: `+90`/`90` + 2xx–5xx, `0` + 2xx–5xx ya da çıplak 5xx cep.
  - Kart: 13–19 hane + Luhn; tamamı sıfır sayılmıyor.
  - E-posta: yerel kısım, kelime başından tek deneme.
  - IBAN: mod-97; TR'de uzunluk 26. Eşleşme sonraki kelimeye taşarsa grup sınırında en uzun geçerli önek alınıyor.
  - Pasaport: harf + 8 rakam, yalnız metinde "pasaport/passport" geçiyorsa.
  - Adres: "… Mah." ile 80 karakter içindeki "No: n[/n]".
  - Kişi adı (NER): bu işte yok (SHOULD; değerlendirmede ölçülecek).
- **Çakışmalar:** en uzun aralık kazanıyor, eşitlikte önceki.
- **Öğrenci numarası** kurum ayarı (`institutions.student_number_format`, migration 016):
  - Ham regex değil, şablon: `#` rakam, `A` harf, diğer karakterler kendisi (harf, rakam, `- / .`).
  - En çok 32 karakter, en az 6 rakam yeri (inceleme 5'te 4'ten yükseltildi).
  - Tablo CHECK'i servisle aynı kuralı uyguluyor; testle eşitlendi. Panel yazma yolu M7'de.
- **Idempotent:** yer tutucularda rakam, @ ya da adres sözcüğü yok.
- **SEC-031 sorumluluğu:** maskeyi sohbet ucu (M6) uyguluyor. Orkestratör ve bütün depolar yalnız `Ask.question_masked`'i görüyor; maskelenmemiş metin istek ömrüyle bellekte kalıyor.
- **SEC-032:** uyarı metni widget'ta (M6). Sunucu yalnız `pii_found` bayrağını iletiyor.
- **Yükleme tarafı:** `services/content/personal_data.py` (yükleme uyarısı) sağlama fonksiyonlarını bu modülden alıyor.

## Alternatifler

- **Hazır kütüphane (Presidio vb.):** Türkçe biçimler ve sağlamalar zayıf, bağımlılık ağır. Reddedildi.
- **Tek büyük regex:** gruplu numaralarda ya geri izleme ya kaçırma riski taşıyor. Rakam dizisi + aday kesimi daha öngörülebilir.
- **Kurumun regex girmesi:** ReDoS riski. Yerine şablon dili seçildi.
- **Her 10–19 haneli sayıyı maskeleme:** sağlamasız 11 hane, tarih ve tutar sorularını bozardı (spec: geçersiz sağlama maskelenmez).

## Sonuçlar

- **Telefon için bilinçli geniş tutum:** 10 haneli, 5 ile başlayan çıplak sayılar telefon sayılıyor; nadir yanlış pozitif kabul edildi. 2xx–4xx sabit hatlar önek olmadan maskelenmiyor.
- **Kapsam dışı:** "ali at gmail dot com" gibi gizlenmiş e-postalar yakalanmıyor (SHOULD değil).
- **Test:**
  - `tests/test_pii_masking.py`, `tests/test_property_masking.py`: Hypothesis ile geçerli değerler %100 maskeleniyor, geçersiz sağlamalı 11 hane maskelenmiyor, idempotent.
  - `tests/test_pii_db.py`: tablo kuralı = servis kuralı.

## Ek (inceleme 1)

- **Çakışan adaylar birleştiriliyor, atılmıyor:** birleşen bölge, en uzun aralığın türünü alıyor. Sahte bir Luhn adayı gerçek bir numaranın parçasını açıkta bırakamıyor. Birleştirme tek sıralama ve tek geçiş (O(n log n)); önceki "her aday her seçilenle" karşılaştırması karesel idi.
- **Unicode tireler (Pd) ve eksi işareti (U+2212) kısa çizgi okunuyor.** İki rakam arasında dört ayırıcıya kadar izin var ("0532 - 123", "(0532) / 123").
- **E-posta yerel kısmında uzunluk sınırı yok:** başlangıç yalnız kelime başında, süre yine doğrusal.
- **IBAN her olası başlangıçtan deneniyor:** önündeki "AB12" gibi bir parça IBAN'ı yutamıyor. Bulunan IBAN'ın içi atlanıyor.
- **Adres yazımları:** "Mah" (noktasız), "Mh.", "Mahalesi".

## Ek (inceleme 2)

- **Kart için Luhn yetmiyor, yazım da kart gibi olmalı:**
  - kabul edilenler: tek parça, dörtlü gruplar ya da Amex 4-6-5 / 4-6-4;
  - ayırıcı: tek boşluk ya da tek tire, hepsi aynı.

  Birleşmiş tarih aralıkları ("01.09.2025 - 05.09.2025") artık `[KART]` olmuyor: Eylül'ün bütün gün çiftleri testli.
- **IBAN:**
  - gruplar arasında en çok iki boşluk, nokta ya da tire olabiliyor;
  - ayırıcısız bir ek ("…26dir") gelirse geçerli en uzun önek aranıyor, uzunluk 15'e kadar her konumda deneniyor;
  - sondaki ayırıcı metinde kalıyor.

## Ek (inceleme 3)

- **IBAN kaydı:** ülke kodu ISO 13616 kaydında olmalı ve uzunluk o ülkenin sabit uzunluğuna eşit olmalı.
  - BBAN'ın en az yarısı rakam olmalı; TR'de tamamı rakam.
  - Böylece "EE21 sınavı…" ya da "CS50 dersi…" gibi ders kodları rastgele mod-97 ile IBAN olamıyor; altı kod × kelime permütasyonları testli.
- **Kart:**
  - Luhn ve yazım şeklinin yanında **ihraççı öneki (IIN)** de şart: Visa 4, MC 51–55/2221–2720, Amex 34/37, Diners 30/36/38, JCB 35, 6, 50, 56–58, Troy 9792. Yıl listeleri ("2021 2022 2023 2024") kart olmuyor; 1990–2029 testli.
  - Önek denetimi olduğu için gruplar artık runun herhangi bir ayırıcısıyla bölünebiliyor (nokta, eğik çizgi, çift boşluk); 8+8 de kabul.
  - İnceleme 2'deki "tek boşluk ya da tek tire" kuralı kaldırıldı.
- **E-posta etiketlerinde uzunluk ve sayı sınırı yok:** noktalar ayırdığı için süre doğrusal.
- **Öğrenci no şablonu:** şablonun her iki karakteri arasında en çok iki ayırıcıya izin var ("20211 23456", "AB1234 - 56"). Şablondaki sabit karakter yine zorunlu.

## Ek (inceleme 4)

- **Öğrenci no şablonunda boşluk:**
  - Yalnız iki yer (`#`/`A`) arasında tek boşluğa izin var. Şablon karakterleri arasında boşluk olmadığından boşluk ile sabit karakter aynı şeyi eşleyemiyor; desen doğrusal ve ReDoS yok. İnceleme 3'teki "her iki karakter arasında iki ayırıcı" kuralı kaldırıldı.
  - Tire ve nokta boşluk sayılmıyor: "2024-2025" ve "12.03.2024" öğrenci no olmuyor.
  - Yalnız yıllardan oluşan eşleşme ("2024 2025") atlanıyor.
- **IBAN:**
  - Kayıt 2025 sürümüyle tamamlandı (RU, LY, SD, OM, MN, NI, YE, SO, FK, DJ, BI, HN).
  - Başlangıçta kelime sınırı aranmıyor: "IBANTR33…" ve öne yapışmış numaralar artık gizleyemiyor, maskeleme yine idempotent.
  - Ülke kodundan sonra bir boşluk olabilir ("TR 33 …").
- **Kart:**
  - Mir (2200–2204) öneki eklendi.
  - Üç ve daha uzun haneli her gruplama kabul. İki haneli gruplar tarih sayılıyor.
  - UATP (1) bilerek dışarıda: 19xx yıl listeleri kart sanılırdı.
- **Spec'ten bilinçli sapma:** SEC-030 kart için yalnız "13–19 hane + Luhn" diyor. Biz ayrıca ihraççı öneki ve yazım şekli istiyoruz, çünkü Luhn tek başına her on sayıdan birini geçiriyor ve yıl, tutar, tarih sorularını bozuyordu. Bu öneklerin dışındaki kart türleri maskelenmiyor; kabul edilen risk.
- **Yükleme uyarısı** (`personal_data.py`) aynı katı `iban_valid`'i kullanıyor: kayıtta olmayan ülke ya da harf ağırlıklı BBAN uyarı vermiyor.

## Ek (inceleme 5)

- **IBAN için her başlangıç deneniyor; kabul edilmiş bir aralığın içi de dahil.** Şans eseri geçen sahte bir başlangıç ("DE12 TR33 …") gerçek IBAN'ın başlangıcını gizleyemiyor; çakışmalar `detect` içinde birleşiyor.
- **Öğrenci no şablonu en az 6 rakam yeri istiyor**, serviste de tabloda da. "####" gibi bir şablon her yılı ve tutarı maskelerdi.
- **Telefon:** `0090` + 2xx–5xx (14 hane) da telefon sayılıyor.

## Ek (inceleme 6)

- **Kart kuralı yeniden (inceleme 3–4'teki kuralın yerine):**
  - **Tek parça yazılmış 13–19 hane:** yalnız Luhn yeterli (SEC-030'un harfiyen kuralı). Böyle bir sayı yıl, tarih ya da tutar olmuyor; UATP, RuPay ve bilinmeyen ihraççılar da maskeleniyor.
  - **Gruplu yazılmış kart:** her gruplama kabul (iki haneli gruplar dahil). Ek olarak ihraççı öneki (RuPay 81/82 eklendi) şart ve metinde yazılı bir tarih (`gg.aa.yyyy`) olmamalı. Bu, inceleme 4'teki "spec'ten bilinçli sapma"yı yalnız gruplu yazıma daraltıyor. Ay içindeki bütün gün çifti tarih aralıkları testli.
- **Ayırıcılar:** virgül, alt çizgi, yıldız, iki nokta ve orta nokta (U+00B7) da sayının parçalarını birleştiriyor.
- **Öğrenci no ve yıl:** yalnız ardışık iki yıl ("2024 2025", akademik yıl) atlanıyor. Başka bir yıl çifti ("2020 2015") öğrencinin numarası olabilir, maskeleniyor.
- **IBAN:** her başlangıçta tek kesim yapılıyor; harf-rakam sayısı o ülkenin kayıt uzunluğuna ulaştığı yerde kesiliyor. "ab12ab12…" gibi girdilerde karesel iş yok.
- **Öğrenci no şablonu artık `re.IGNORECASE` kullanmıyor:** yalnız şablondaki sabit harfler büyük-küçük harf ayrımı yapmıyor. `ı`/`İ`/`ſ` ASCII harf sayılmıyor; kesmesiz Türkçe ek ("20211234ın") numaranın maskelenmesini engellemiyor.

## Ek (inceleme 7)

- **Rakama yapışmış ek:**
  - Öğrenci no şablonu `#` ile bitiyorsa sonunda yalnız rakam aranmıyor ("2021123456dir" maskeleniyor). Harfle biten şablon sınır istiyor.
  - Pasaportta da aynı kural geçerli.
- **E-posta yerel kısmı:** RFC 5322 atext karakterlerinin hepsi kabul ediliyor, telefon klavyesinin tipografik kesmesi (U+2019) de dahil. Kısmi maskeleme kalmıyor ("o'[EPOSTA]" olmuyor).
- **Adres:**
  - Mahalle adı en çok üç kelime olabiliyor ("Yeni Bosna Mah.").
  - Ek almış biçimler de kabul ("Mahallesinde", "Mahallesindeki").
- **IBAN:** kayıt dışı kısmi IBAN kullanan ülkeler eklendi (IR, DZ, MA ve Batı/Orta Afrika). Yükleme uyarısı bunları yine yakalıyor.
- **Maskeleme sabit noktaya kadar tekrarlanıyor (en çok 4 tur):** yer tutucu, gizlediği metinden kısa. Arasında e-posta ya da telefon olan bir adres, 80 karakter sınırına ikinci turda sığıyor. Sonuç sabit nokta olduğu için idempotentlik garanti; property testi adres içine PII gömüyor.

## Ek (inceleme 8)

- **Listeler ve tutarlar korunuyor:**
  - Virgül ve iki nokta, arkasından boşluk gelmiyorsa birleştiriyor ("0532,123,45,67" telefon; "5, 7, 12, 14" liste).
  - "52.500.000,00" gibi binlik noktalı tutarlar hiçbir tür sayılmıyor.
  - Telefon gruplaması da şart: ülke kodu ve baştaki sıfır çıkınca kalan on hane en çok dört gruptan oluşmalı, her grup en az iki haneli. "5 7 12 14 18 21" ve "51 52 53 54 55" telefon değil.
- **Telefon:** "+90 0532 …" (ülke kodundan sonra baştaki sıfır korunmuş, 13 hane) de telefon sayılıyor.
- **Adres:** önceki beş kelimeye kadar geriye uzanıyor, noktalı kısaltmalar dahil ("Atatürk Cad. Yeni Bağlar Mah. No: 5" tamamı). Cümlenin başından birkaç kelimenin fazladan maskelenmesi kabul edildi.
- **Öğrenci no:** `#` ile başlayan şablon önünde yalnız rakam istemiyor ("no20211234"). Bu, inceleme 7'den beri böyle; testle sabitlendi.

## Ek (inceleme 9)

- **Önce sağlama:** "12.345.678.901" biçimindeki TCKN, tutar istisnasından önce denetleniyor. Tutar istisnası yalnız telefon ve kart için geçerli.
- **Baştaki sıfır olmadan sabit hat:**
  - Gerçek bir alan kodu (BTK numaralandırma planı) şart.
  - Ya tek parça ya da rehber gruplaması gerekiyor (3-7, 3-3-4, 3-3-2-2).
  - Böylece birleşmiş tarihler, yanlış IBAN parçaları ve öğrenci numaraları telefon sayılmıyor.
  - Önceki "çıplak 2xx–4xx maskelenmez" kabulü kaldırıldı.
- **Telefon gruplaması:** en çok bir tek haneli gruba izin var ("0532 123 4 567").
- **IBAN ayırıcıları:** sayılarla aynı ayırıcılar geçerli (eğik çizgi, alt çizgi, bölünmez boşluk, orta nokta, yıldız, parantez; arka arkaya en çok dört). Virgül ve iki nokta hariç.
- **Yükleme uyarısı (ING-054):** `iban_valid` maskelemeyle aynı kuralı kullanıyor. Kayıtta olmayan ülke, harf ağırlıklı BBAN ve harfli TR hesabı uyarı vermiyor. Bu bilinçli bir daraltma; `test_personal_data.py` testinde sabitlendi, docstring güncellendi.

## Ek (inceleme 10)

- **Öğrenci no:** binlik gruplu ve boşluklu tutarlar ("12 500 000") atlanıyor.
- **Adres:** "No"dan sonraki boşluklar sınırlı (`[ \t]{0,3}`); desen doğrusal.
- **Rakamın üstündeki birleşik işaret** (Mn/Me; normalizasyon bunu koruyor) okuma görünümünde boşluk sayılıyor, numarayı bölemiyor. Harf üstündeki işaret olduğu gibi kalıyor.
- **Tamamı sıfır olan dizi** Luhn'u geçse de kart sayılmıyor.

## Ek (inceleme 11)

- **Okuma görünümü genişledi:**
  - Harf üstünde olmayan her birleşik işaret (Mn/Me/Mc) boşluk sayılıyor.
  - Her boşluk türü (Z*, isspace; ogham ve ideografik boşluk dahil) boşluk sayılıyor.
  - Para birimi dışındaki her noktalama ve sembol (madde imi, katakana orta noktası, braille boşluğu) `*` ayırıcı sayılıyor.
  - Sonuç: iki rakam arasına giren hiçbir karakter numarayı bölemiyor.
- **Öğrenci no ve tutar ayrımı:** binlik gruplu dizi ancak yanında para birimi varsa (TL, ₺, $, €, lira, dolar…) tutar sayılıyor. Yoksa "210 123 456" öğrenci numarası olarak maskeleniyor.
- **Şablon ucundaki sabit rakam** `#` gibi davranıyor: önünde ya da arkasında yalnız rakam olamaz, ek bitişik yazılabilir.

## Ek (inceleme 12)

- **IBAN:** ülke kodu ile kontrol hanesi arasına da aynı ayırıcılar girebilir ("TR-33-…", "TR.33 …").
- **Maskeleme döngüsü:** sabit 4 tur yerine artık hiçbir şey bulunamayana kadar sürüyor.
  - Döngü her zaman biter: yer tutucularda rakam, "@" ya da "Mah…No" yok. Bu yüzden her yeni tur girdiden en az bir karakter kaldırmak zorunda.
  - İç içe adresler de sabit noktaya ulaşıyor.
- **Gruplu kartta kurum öneki şartı (bilinçli sapma, değişmedi):** SEC-030'dan sapma ilk eklemede kayda geçti. UATP ve listede olmayan başka bir IIN ile başlayan gruplu yazım maskelenmiyor; tek parça yazım maskeleniyor. Tarih ve sayı listelerindeki yanlış pozitifler bunun bedeli olarak kabul edildi.

## Ek (inceleme 13)

- **Satır sonu da ayırıcı:** uygulamadan kopyalanan iki satıra bölünmüş IBAN ya da telefon maskeleniyor.
- **ASCII noktalama:** rakamdan sonra gelen `'`, `;`, `+`, `|`, `#`, `=` gibi işaretler okuma görünümünde ayırıcı sayılıyor. E-posta ve kelime içindeki noktalama olduğu gibi kalıyor.
- **Birleşik işaret:** harf üstündeki işaret harf gibi okunuyor, böylece e-postanın bir parçası açıkta kalmıyor.
- **Pasaport:** harften sonra tek boşluk ya da tire olabiliyor.
- **Yükleme uyarısı (ING-054):** artık maskelemenin IBAN okumasını (`iban_spans`) birebir kullanıyor.
  - Taşıma payı 200 karaktere çıktı.
  - Yan etki: sonuna fazladan rakam yapışmış bir IBAN da uyarı veriyor (maskeleme de onu maskeliyor). Güvenlik yönünde bir değişiklik.

## Ek (inceleme 14)

- **Hız:**
  - Okuma görünümü ASCII kısmı tek bir `translate` çağrısıyla, ASCII dışı kısımları ise ayrı parçalar halinde okuyor.
  - Yükleme taramasında (`scanner.feed`) her parça `asyncio.to_thread` ile olay döngüsünün dışında işleniyor. 2 MB Türkçe metin birkaç saniyenin altında taranıyor; bunun testi var.
- **Aksanlı harf:**
  - Tabanı ASCII olan aksanlı harf, tabanı olarak okunuyor ("TŔ33" → TR; Türkçe "ş" → s).
  - IBAN görünümünde harf üstündeki birleşik işaret ayırıcı sayılıyor ("T\u0334R33"). Ülke kodundaki iki harf arasında bu ayırıcıdan dört taneye kadar olabiliyor.
- **ASCII noktalama:**
  - E-posta ve adres sözdizimi dışındaki işaretler her yerde `*` olarak okunuyor; `*` e-posta atext'ine dahil.
  - "+" olduğu gibi kalıyor (+90 öneki), rakam dizisinde ayırıcı sayılıyor.
- **Para birimi kodu:** önünde harf olmamalı. "registry" kelimesi "try" sayılmıyor.
