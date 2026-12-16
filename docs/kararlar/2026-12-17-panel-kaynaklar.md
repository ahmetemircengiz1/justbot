# Panel: kaynaklar ekranı

- **Tarih:** 2026-12-17
- **Durum:** Kabul
- **İlgili:** Spec 05 §6.1 (Bot ayrıntısı › Kaynaklar), ING-010, ING-025, ING-041, SEC-026, SEC-072, API-060, API-061; issue #108

## Bağlam
Backend yükleme, not, belge, iş ve inceleme kuyruğu uçlarını M3–M4'te kurdu; panelde bunları kullanacak ekran yoktu.

## Karar
- **Yükleme:** dosya ham gövde olarak (`application/octet-stream`), adı `X-Filename`'de yüzde kodlu gidiyor (backend sözleşmesi). Panel tür (uzantı) ve 25 MB sınırını önceden denetliyor; asıl karar sunucunun bayt denetimi, sunucu reddi kendi yerelleştirilmiş cümlesiyle gösteriliyor. Kişisel veri uyarısı (`warnings`) yüklemeden sonra görünüyor. Yeni sürüm yalnız belgenin türünde kabul ediliyor; notlar dosyayla güncellenemiyor.
- **İş durumu:** botun son 20 işi, en az biri sürerken 3 sn'de bir yoklanıyor; iş sürerken belge listesi de yenileniyor; bitince yoklama duruyor. Belge ayrıntısı işlenen sürüm varken yoklanıyor.
- **Not önizlemesi:** `panel/src/lib/safeHtml.ts`, notun Markdown alt kümesini (başlık, paragraf, liste, alıntı, kod, vurgu, bağlantı) HTML ayrıştırmadan doğrudan DOM düğümüyle kuruyor; bağlantı yalnız http(s)/mailto/tel, `rel="noopener noreferrer nofollow"`. Önizleme yaklaşık: indekslenen metni backend ayrıştırır. Sunucunun not kuralları (ham HTML, görsel, bağlantı şeması) gönderilmeden önce aynı desenlerle denetleniyor.
- **Belge silme:** spec (API-061) adı yazarak onayı bot, anahtar ve üye için şart koşuyor; belge silme geri alınamaz olduğu için panel de başlığın yazılmasını istiyor. Bu yalnız arayüz onayı; uç gövde almıyor (Owner/Editor yetkisi sunucuda).
- **İnceleme kuyruğu:** Owner/Editor için; parça metni düz metin (biçimlendirme yok, `<b>` metin olarak), işaretler Türkçe/İngilizce adlarıyla, bilinmeyen işaret "Diğer işaret". Viewer kuyruğu görmüyor ve istemiyor (uç 403).
- **Orijinal:** `…/original` bağlantısı `download` ile; sunucu ek olarak, `nosniff` ve sandbox CSP ile veriyor (SEC-072).

## Alternatifler
- *Markdown kütüphanesi (ör. marked + DOMPurify):* bağımlılık ve HTML ayrıştırma getirir; kural "ham HTML yalnız `lib/safeHtml.ts`" ve not alt kümesi küçük.
- *Sunucu tarafı önizleme ucu:* yeni bir uç ve gidiş-dönüş; önizleme yalnız yazarın kendi metni.
- *SSE ile iş durumu:* iş sayısı az ve yükleme anında; yoklama yeterli ve basit.

## Sonuçlar
- Belge listesi ilk 100 belgeyi gösteriyor (daha fazlası varsa söyleniyor); sayfalama gerektiğinde eklenecek.
- Tarama hedefleri ve ortak mevzuat koleksiyonları M10'da (#115).

## Ek inceleme 1 (code review medium, 6 bulgu + 1 tarayıcı bulgusu)
- **Son iş bitince eski liste:** belge yoklaması `running` ile duruyordu, son durumu kaçırabiliyordu; inceleme kuyruğu hiç yenilenmiyordu. Son iş bitince belgeler, belge ayrıntıları ve kuyruk bir kez daha okunuyor. Test: iş bittikten sonra kuyruk yeniden isteniyor.
- **Yükleme ve oturum yenileme:** 401 sonrası istek kilit içinde 15 sn sınırla tekrarlanıyordu; 25 MB'lık dosya için hem süre yetmez hem dosya üç kez gider. Yüklemede kilit içi tekrar yok: oturum yenilenir, dosya sınırsız süreyle bir kez daha gider. Test: çağrı sırası `/up`, `/auth/refresh`, `/up` ve tekrarda zaman sınırı yok.
- **Derin alıntı:** her `>` düzeyi metni yeniden okuyordu; 15.000 `>` yığını taşırıp paneli ve taslağı düşürebilirdi. Alıntı en çok 8 düzey iç içe; daha derini metin. Test: 15.000 `>` çiziliyor, derinlik 8.
- **Silme yarışı:** bir silme sürerken başka belgenin onayı açılabiliyordu, ilk silmenin sonucu onu kapatıyordu. Silme sürerken Sil düğmeleri kilitli. Test: ikinci belgenin düğmesi istek sürerken pasif.
- **Belge ayrıntısının önbelleği:** inceleme kararı belge ayrıntısını bayat bırakıyordu; artık o da geçersiz sayılıyor. Test: karar sonrası sorgu geçersiz.
- **Orijinali indirme:** düz bağlantı oturum yenilemeden geçmiyordu; erişim çerezi bitince 401 gövdesi dosya diye kaydedilirdi. İndirme istemciden (`Api.blob`, yenilemeli) geçip nesne URL'siyle kaydediliyor; hata ekranda. Test: 401'de yenileyip indiriyor, 404'te hata gösteriyor, dosya adı belgeninki. Tarayıcıda dosya iniyor, CSP ihlali yok.
- **Tarayıcı bulgusu (önizleme):** bağlantı hedefi ilk `)` ile bitiyordu; `wiki/A_(b)` kırılıyordu. Dengeli parantez (CommonMark) destekleniyor. Test eklendi.
- Mutasyon: 8 mutantın 7'si öldü; kalanı (silme sonrası yalnız silinen belgenin onayını kapatan koruma) düğmeler kilitli olduğundan erişilemez koddu, kaldırıldı.
