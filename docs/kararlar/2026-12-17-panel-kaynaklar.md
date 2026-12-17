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

## Ek inceleme 2 (code review medium, 6 bulgu)
- **Listeler en eskiden sıralıydı:** `jobs?limit=20` ve `documents?limit=100` botun ilk kayıtlarını döndürüyordu. 20 işten ya da 100 belgeden sonra yeni iş ve belge panelde hiç görünmüyor, yoklama başlamıyordu. Backend'e geriye uyumlu `order=oldest|newest` eklendi (iş, belge, inceleme kuyruğu); varsayılan aynı. İmleç sıraya bağlı, bir sıranın imleci ötekinde 400. Panel en yeniyi istiyor; liste notu "En yeni 100 belge". Spec 05 API-006 güncellendi. Test: üç uçta ters sıra, sayfalama ve imleç bağı; panelde `order=newest`.
- **Başlık kalıbı:** `^(#{1,6})\s+(.*?)\s*#*\s*$` uzun boşluk dizisinde kübik geri izliyordu; önizleme sekmesi dakikalarca donabilirdi. Kalıp `^(#{1,6})\s+(.*)$` oldu, kapanış `#`'leri dize işlemiyle atılıyor. `.` satır ayırıcıyla (` `) eşleşmediği için blok kalıplarına `s` bayrağı eklendi; yoksa `\s+(.*)$` yine karesel geri izliyordu. Ölçüm: 20.000 karakterlik kötü niyetli 20 girdide en kötüsü 335 ms. Test: 5.000 boşluklu başlık ve ` ` satırları 1 sn altında; kapanış `#` kuralları.
- **Hızlı biten iş:** iş, işler yeniden okunmadan bittiyse `running` hiç doğru olmuyordu; belge "İşleniyor"da kalıyordu. Artık son sürümü işlenmekte olan belge de "süren iş" sayılıyor; işler ve belgeler bu sürece birlikte yoklanıyor. Test: iş baştan bitti, belge ikinci okumada hazır, kuyruk yeniden okunuyor.
- **Taranan veya gönderilen belgeye yeni sürüm:** form her türde görünüyordu, sunucu ise yalnız dosya kaynağına sürüm kabul ediyor. Form yalnız `source_kind = file` iken görünüyor, ötekilerde açıklama var. Test eklendi.
- **Tür eşlemesi:** belge türü baytlardan çıkıyor (başlıklı `.txt` Markdown sayılıyor). Metin türlerinde (txt/md/html) her metin uzantısı kabul ediliyor ve kararı sunucunun sniff'i veriyor; PDF ve DOCX panelde denetleniyor. Test: Markdown belgeye `.txt` sürüm gidiyor.
- Mutasyon: panelde 7/7, backend'de 5/5 öldü.

## Ek inceleme 3 (code review medium, 2 bulgu)
- **Sonsuz yoklama:** işlenmekte görünen sürüm tek başına yoklamayı açık tutuyordu; işi kaybolan ya da hata kancası başarısız olan sürüm sayfa açık kaldıkça 3 sn'de bir iki istek demekti. Bekleyen sürüm yoklamayı artık yalnız bir yüklemeden ya da işlerin bitişinden sonraki 30 sn içinde açık tutuyor (`GRACE_MS`); süren iş her zaman tutuyor. Belge sayfası bekleyen sürümü sayfa açıldıktan ya da son yüklemeden sonra en çok 15 dk izliyor (`POLL_LIMIT_MS`). Test: işi olmayan bekleyen sürümde 40 sn'de yeni istek yok; belge sayfası sınırdan sonra duruyor; yeni notun hızlı biten işi yine izleniyor.
- **Boşlukla biten başlık:** onay, kırpılmış yazılanı kırpılmamış başlıkla karşılaştırıyordu; 300 karakterde boşlukla kesilen başlıklı belge hiç silinemezdi. İki taraf da kırpılıyor. Test eklendi.
- Mutasyon: 5/5 öldü.

## Ek inceleme 4 (code review medium, 2 bulgu)
- **İndirilen dosyanın adı:** panel adı belgenin dosya adından kuruyordu; sunucu ise sniff edilen türün uzantısını ekliyor (`notlar.txt` Markdown ise `notlar.txt.md`). Ad artık sunucunun `Content-Disposition` başlığından okunuyor (önce UTF-8 `filename*`, sonra `filename`); başlık yoksa belgenin adı. Test: başlıktaki ad kullanılıyor; bozuk kaçışta düz ada düşülüyor. Tarayıcıda `yönetmelik.pdf` olarak indi.
- **Bitmiş oturumla büyük yükleme:** sunucu yetkiyi gövdeyi okumadan reddedip bağlantıyı kapatırsa tarayıcı 401 yerine ağ hatası görür, oturum yenilenmez. Yüklemeden önce küçük bir oturum yoklaması (`GET /institutions?limit=1`) gidiyor: oturum bitmişse dosya gönderilmeden yenileniyor. Yoklamayla yükleme arasında çerez biterse 1. turdaki yol (yenile, bir kez daha gönder) geçerli. Test: yoklama 401 aldığında yenileme dosyadan önce, dosya bir kez gidiyor.
- Mutasyon: 4/4 öldü.

## Ek inceleme 5 (code review medium, 1 bulgu)
- **Yeni sürüm 1 MiB'ta takılıyordu (önceden vardı, panel görünür kıldı):** gövde sınırı ara katmanı dosya sınırını yalnız `/sources/files`'a tanıyordu; `/documents/{doc}/versions` 1 MiB JSON sınırına düşüyor, gerçek boyutlu PDF/DOCX sürümü 413 alıyordu. `UPLOAD_PATH` iki yolu kapsıyor. Test: 2 MiB'tan büyük sürüm 201, beyan edilen boyut dosya sınırını aşınca 413. Mutasyon: eski kalıpla test kırılıyor.
