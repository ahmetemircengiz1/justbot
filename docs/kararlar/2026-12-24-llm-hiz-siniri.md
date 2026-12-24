# LLM sağlayıcı hız sınırları ve LP kapasitesi (OPS-042, #175)

## Bağlam

OPS-042, sağlayıcının dakika başına istek (RPM) ve token (TPM) sınırlarının yapılandırmada tutulmasını, LP'nin kapasite parametresine ve kota defterine girdi olmasını istiyor. Yalnız embedding'in süreç başına kovası vardı (ING-051). LLM için sınır yoktu: tepe yükte sağlayıcı 429 döner, devre kesici açılır, bütün sohbetler birlikte "yalnız arama" moduna düşerdi. LP'de her hat (j1–j3) kendi K_j'sine sahipti, oysa üçü aynı modeli aynı hesapla çağırıyor.

## Karar

- `LLM_REQUESTS_PER_MINUTE` (varsayılan 1.000) ve `LLM_TOKENS_PER_MINUTE` (varsayılan 1.000.000). Sağlayıcı konsolundaki hesap sınırlarının altında, pay bırakılarak ayarlanır.
- Sınır **bütün süreçler için ortak**: Redis'te dakikanın iki sayacı (istek, tahmini token). Tek Lua betiği ikisinde de yer varsa ayırır; eşzamanlı çağrılar hiçbir sunucuda sınırı aşamaz. Token tahmini kota defterininkidir (`estimate_llm`: girdi uzunluktan, çıktı tavanından), sonradan düşürülmez (temkinli).
- Sınırlayıcı (`RateLimitedLLM`) defterin `MeteredLLM`'inin dışında: dolu dakikada bütçe hiç ayrılmaz, sağlayıcıya hiçbir şey gitmez.
- Dakika doluysa sohbet sırada beklemez, hemen "yalnız arama" cevabı verir; iz bayrağı `llm_rate_limited` (bütçe dolmasından, `token_budget`, ayrı). Devre kesiciye hata sayılmaz. Redis yoksa çağrı reddedilir (SEC-065, kapalı başarısız).
- Yayın kapısı (worker) aynı ortak dakikayı kullanır; dolu dakika "bütçe bitti" değil kesinti sayılır, yeniden deneme önerilir.
- LP: parametre dosyasına isteğe bağlı `provider` bloğu (RPM, TPM, hat başına çağrı tokenı t_j). Ortak iki kısıt eklenir: (6r) Σ yük ≤ RPM, (6t) Σ yük·t_j ≤ TPM. `--provider-from-settings` sınırları sohbetin uyguladığı ayarlardan okur; rapor tepedeki sağlayıcı yükünü gösterir.

## Alternatifler

- Süreç başına kova (embedding gibi): N süreç N katı gönderir; hesabın sınırı ortak.
- Dolu dakikada kısa bekleme kuyruğu: tepe yükte bekleyen istekler bağlantı ve kilitleri tutar, TTFT bütçesini aşar; "yalnız arama" hızlı ve bilinen bir bozulma modu.
- Kayan pencere: sağlayıcının kendi penceresi bilinmiyor; sabit dakika ve paylı ayar yeterli.

## Sonuçlar

- Sabit dakika, dakika sınırında kısa süreli en çok 2 katı yük üretebilir; ayarlar bu yüzden sağlayıcı sınırının altında tutulur.
- Çevrimdışı değerlendirme (`eval/`) sınırlayıcıyı kullanmıyor; canlı koşular zaten bütçe onayıyla ve düşük hızla yapılıyor.
- OPEN: gerçek hesap sınırları ve t_j değerleri canlı ölçümden sonra (fiyat ve sunucu kararıyla birlikte).
