# LLM sağlayıcı hız sınırları ve LP kapasitesi (OPS-042, #175)

## Bağlam

OPS-042, sağlayıcının dakika başına istek (RPM) ve token (TPM) sınırlarının yapılandırmada tutulmasını, LP'nin kapasite parametresine ve kota defterine girdi olmasını istiyor. Yalnız embedding'in süreç başına kovası vardı (ING-051). LLM için sınır yoktu: tepe yükte sağlayıcı 429 döner, devre kesici açılır, bütün sohbetler birlikte "yalnız arama" moduna düşerdi. LP'de her hat (j1–j3) kendi K_j'sine sahipti, oysa üçü aynı modeli aynı hesapla çağırıyor.

## Karar

- `LLM_REQUESTS_PER_MINUTE` (varsayılan 1.000) ve `LLM_TOKENS_PER_MINUTE` (varsayılan 1.000.000). Sağlayıcı konsolundaki hesap sınırlarının altında, pay bırakılarak ayarlanır.
- Sınır **bütün süreçler için ortak**: Redis'te dakikanın iki sayacı (istek, tahmini token). Tek Lua betiği ikisinde de yer varsa ayırır; eşzamanlı çağrılar hiçbir sunucuda sınırı aşamaz. Dakika Redis'in kendi saatinden (`TIME`) alınır: saatleri biraz farklı sunucular aynı dakikayı paylaşır. Token tahmini kota defterininkidir (`estimate_llm`: girdi uzunluktan, çıktı tavanından), sonradan düşürülmez (temkinli).
- Sınırlayıcı (`RateLimitedLLM`) defterin `MeteredLLM`'inin **içinde**: önce botun bütçesi, sonra ortak dakika. Bütçesi bitmiş bir bot ortak dakikada yer tutamaz (başka kurumların sohbetini düşüremez); dakikanın reddettiği çağrının ayrılan bütçesi sıfırla kapanır.
- Dakika doluysa sohbet sırada beklemez, hemen "yalnız arama" cevabı verir; iz bayrağı `llm_rate_limited` (bütçe dolmasından, `token_budget`, ayrı). Devre kesiciye hata sayılmaz. Redis yoksa çağrı reddedilir (SEC-065, kapalı başarısız).
- Yayın kapısı (worker) aynı ortak dakikayı kullanır. Sınırlayıcı hiç beklemez; kapı, bir sonraki dakikayı **kendi denemeleri arasında** bekler (cevap: en çok 2 bekleme, soru üretimi: çağrının zaman aşımının dışında). Bekleme bir çağrının zaman aşımının ya da bütçe ayrımının içinde olsaydı kesilir, gönderilmemiş çağrı harcanmış sayılırdı. Yine dolarsa koşu "bütçe bitti" değil kesinti olarak biter; sahip yeniden başlatabilir.
- LP: parametre dosyasına isteğe bağlı `provider` bloğu (RPM, TPM, hat başına çağrı tokenı t_j). Ortak iki kısıt eklenir: (6r) Σ yük ≤ RPM, (6t) Σ yük·t_j ≤ TPM. `--provider-from-settings` sınırları sohbetin uyguladığı ayarlardan okur; rapor tepedeki sağlayıcı yükünü gösterir.

## Alternatifler

- Süreç başına kova (embedding gibi): N süreç N katı gönderir; hesabın sınırı ortak.
- Dolu dakikada kısa bekleme kuyruğu: tepe yükte bekleyen istekler bağlantı ve kilitleri tutar, TTFT bütçesini aşar; "yalnız arama" hızlı ve bilinen bir bozulma modu.
- Kayan pencere: sağlayıcının kendi penceresi bilinmiyor; sabit dakika ve paylı ayar yeterli.

## Sonuçlar

- Sabit dakika, dakika sınırında kısa süreli en çok 2 katı yük üretebilir; ayarlar bu yüzden sağlayıcı sınırının altında tutulur.
- Çevrimdışı değerlendirme (`eval/`) sınırlayıcıyı kullanmıyor; canlı koşular zaten bütçe onayıyla ve düşük hızla yapılıyor.
- OPEN: gerçek hesap sınırları ve t_j değerleri canlı ölçümden sonra (fiyat ve sunucu kararıyla birlikte).

## Ek inceleme 1: 4 bulgu + test eksiği, düzeltildi

- Sınırlayıcı bütçenin dışındaydı: bütçesi bitmiş bir botun reddedilen çağrıları ortak dakikayı doldurup diğer kurumları "yalnız arama"ya düşürebilirdi → sıra değişti (bütçe önce), test.
- Yayın kapısı dolu dakikada aynı dakika içinde yeniden deniyor ve koşu düşüyordu → bir sonraki dakikaya kadar bekleme (en çok 3), test.
- Dakika her sürecin kendi saatinden geliyordu → Redis `TIME`.
- Anahtarlar betikte kuruluyor; Redis tek sunucu (küme değil), diğer sınırlayıcılar gibi.

## Ek inceleme 2: 1 önemli + 2 küçük bulgu, düzeltildi

- Kapının beklemesi çağıranların zaman aşımlarının (TTFT 8 sn, condense 2 sn, soru 30 sn) ve bütçe ayrımının içindeydi: bekleme kesiliyor, çağrı zaman aşımı ve sağlayıcı hatası sayılıyor, gönderilmemiş çağrı tahminiyle bütçeye yazılıyordu → sınırlayıcı beklemez; kapı denemeler arasında bekler (`llm_rate_limited`), testler gerçek sarmalayıcıyla.
- Testler: bütçe reddi tam türüyle doğrulanıyor; iki sürecin Redis saatindeki aynı dakikayı paylaştığı test ediliyor.

## Ek inceleme 3: engelleyici yok; 2 küçük not + test eksiği, düzeltildi

- Kapının beklemesi sürecin kendi saatinden hesaplanıyordu; Redis'in saati birkaç saniye farklıysa bekleme erken biter, bir deneme boşa giderdi → Redis'in söylediği süre (`retry_after_ms`) cevaba taşınır, yerel saat yalnız yedek.
- İçe aktarma sırası düzeltildi.
- Zincir testi: dolu dakika → `llm_rate_limited` → kapı bekler ve yeniden sorar → koşu "bütçe bitti" sayılmaz.

