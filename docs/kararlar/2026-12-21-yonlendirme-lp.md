# Sorgu yönlendirme LP'si ve politika dosyası (#138)

Tarih: 2026-12-21 · Gereksinimler: EVL-070, EVL-071, EVL-072, EVL-073, RAG-081, RAG-082, SEC-011

## Bağlam

Spec 06 §9'daki LP (kısıtlar 1–7) çevrimdışı çözülüp RAG-081'in okuduğu politika tablosunu üretecek. İki uyumsuzluk vardı: EVL-070 çıktıyı `routing_policy.v<N>.yaml` diye adlandırıyordu, oysa M9'da yazılan yükleyici `routing_policy.<sürüm>.json` okuyor; ve tablo bir sınıfa tek pipeline veriyordu, LP ise bir sınıfı bölebiliyor (EVL-070'in kendi örneği: i3'ün bir kısmı j2, bir kısmı j3).

## Karar

- **Araç:** `python -m eval.lp.solve --params … --version lp-vN [--write] [--report …]` (`eval/lp/`: `model.py` kurulum ve çözüm, `policy.py` deterministik kural ve dosya, `analysis.py` Pareto, duyarlılık ve senaryo). Çözücü `scipy.optimize.linprog` (HiGHS). scipy ve numpy yalnız geliştirme bağımlılığı (`requirements-dev`), ürün imajına girmez.
- **Dosya:** JSON, yükleyicinin biçimi; spec düzeltildi. Yazılan dosya arka ucun kendi `load_policy`'siyle geri okunur, okunamazsa silinir. Bir sürüm iki kez yazılmaz. `--write` olmadan arka uç klasörüne hiçbir şey yazılmaz.
- **Bölünmüş sınıf → güven bantları:** politika dosyası isteğe bağlı `bands` taşır: `{"i3": [{"below": 0.62, "pipeline": "j3"}, {"pipeline": "j2"}]}`. En düşük güvenli sorular en kaliteli cevaplayan pipeline'a gider; eşikler dev setindeki güven değerlerinden (`params.yaml` → `confidence`) seçilir, böylece her pipeline sınıfın tamamı üzerinden LP payını alır. 0,5 altındaki güven RAG-082 gereği j2'dir ve j2'nin payından düşülür. Bir eşik bir örneğin kendi değeridir (yuvarlanmaz); eşit güvenler bölünemez, daha iyi pipeline'ın bandı alır (güvenli taraf). Eşikler (0,5; 1] içinde artar. Yükleyici bozuk bandı reddeder (açılış durur).
- **j5 bantta:** j5 üründe LLM'siz ret + iletişimdir. Kapsam dışı sınıf i5'te en emin soruları alır. i1–i4'te hiçbir bant reddetmez: ortadaki güveni reddedip iki ucu cevaplamak tutarlı bir kural değil (0,5 altı zaten j2); LP'nin j5 payı kullandığı en iyi cevaplayan pipeline'a aktarılır ve rapor bunu yazar.
- **Güven verisi yoksa:** LP'nin kullandığı en kaliteli cevaplayan pipeline seçilir (RAG-082'nin "güvenli taraf"ı; ret değil); kapsam dışı i5'te güvenli taraf ret: LP j5 kullanıyorsa j5; rapor bunu ve kuralın hangi kısıtı ihlal ettiğini (varsa) yazar.
- **Olurluluk:** olurlu olmayan model `Infeasible` verir, araç 3 ile çıkar, politika yazılmaz. Pareto ve duyarlılık olurlu olmayan noktayı tabloda "infeasible" olarak gösterir.
- **Saldırı:** i6'nın j5 dışındaki değişkenleri modelde sıfıra sabit (SEC-011); parametre dosyası aksini söylese de, yükleyici de ayrıca reddeder.
- **Gölge fiyat:** kısıt (2)'nin HiGHS çift değişkeni, "bir kalite puanının (yüzde) aylık marjinal maliyeti"ne çevrilir: −λ·Σdᵢ(1−hᵢ)/100.
- **Duyarlılık:** her parametre tek başına %1 adımlarla hareket ettirilir; politikanın kararı (sınıf → pipeline listesi; eşik değerleri hariç) ilk değiştiği çarpan kırılma noktasıdır. Eşik kaymaları karar değişikliği sayılmaz.
- **j4 senaryosu:** `scenarios.j4` ölçümleriyle J'ye eklenir; maliyet farkı ve politika raporlanır, dosyası hiç yazılmaz.
- `eval/lp/params.example.yaml` **sentetik**; gerçek değerler (talep, insan maliyeti, kalite, gecikme) kayıt verisi, anket ve DOE'den gelecek (kapsam dışı).

## Alternatifler

- Kesirli payı soru başına rastgele çekmek: aynı soru iki kez farklı pipeline'a gider, iz ve önbellek tutarsız; EVL-070 deterministik kural istiyor. Reddedildi.
- Güven verisi yokken en büyük payı seçmek: örnek dosyada kalite hedefinin altına düştü (0,896 < 0,90). Reddedildi.
- YAML çıktı: yükleyici JSON okuyor ve `parse_constant` ile NaN/Infinity reddediyor; ikinci bir ayrıştırıcı eklemek yerine spec düzeltildi.

## Sonuçlar

- Elle çözülen küçük model (maliyet 200, gölge fiyat puan başına 10) test edildi; rastgele 5000 parametre setinde LP çözümü her kısıtı sağlıyor ve yazılan politika yükleniyor (`HYPOTHESIS_PROFILE=deep`).
- Örnek dosyada çözüm + 20 Pareto noktası + 13 duyarlılık parametresi + j4 ~3,5 sn.

## Ek inceleme 1: 5 bulgu, düzeltildi

- Güven verisi yokken "en kaliteli" seçim j5'i (kalite 1,0) seçip i3'ün tamamını reddedebiliyordu: seçim yalnız cevaplayan pipeline'lar arasında.
- j5 en düşük güven bandına düşüp kapsam içi soruları "kapsam dışı" diye reddedebiliyordu: i1–i4'te j5 bandı yok (yukarıda).
- Rapor 0,5 altındaki soruları (üründe j2) saymıyordu; kural payları ve kısıt denetimi artık tüm sınıf üzerinden, 0,5 altı j2.
- Eşitlik ya da 1,0 güvenli örnekler bir bandı atlatınca payı daha kötü pipeline'a kayıyordu: bant sınırı bir örnek değeri, eşitlik daha iyi pipeline'ın; "1,0'ın altı" geçerli sınır.
- Tüm talep önbellekteyse (toplam akış 0) çözüm sıfıra bölüyordu: `parse` reddeder.

## Ek inceleme 2: 1 bulgu, düzeltildi

- Güven verisi olmayan i5 bölünmüşse cevaplayan pipeline'a gidiyordu; kapsam dışı sorular LLM'e gider, maliyet ve saldırı yüzeyi büyürdü. i5'te güvenli taraf j5.

## Ek inceleme 3: bulgu yok

Son tur (DOE düzeltmesiyle birlikte) temiz.
