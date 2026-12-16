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
