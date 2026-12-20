# Ortak mevzuat koleksiyonları (#155)

Tarih: 2026-12-20 · Gereksinimler: ING-110, ING-111, ING-112, ARC-024, RAG-074 · Spec 03 §4

## Bağlam

KVKK, YÖK mevzuatı gibi metinler her üniversitede aynı. Her kurumun bunları ayrı ayrı yüklemesi hem emek hem tutarsızlık demek. Spec, bunların platform kiracısında tek kopya tutulmasını, botun açıp kapatmasını ve kiracının yalnız okuyabilmesini istiyor.

## Karar

- **Veri:** `collections` (platform kataloğu; kiracı tablosu değil, yalnız `justbot_maint` yazar) ve her koleksiyonun platform kiracısında bir kaynağı. Belgeler, sürümler ve parçalar normal içerik tablolarında, `bot_id` boş. `chunks.collection_id` parçayı koleksiyona bağlar.
- **Bot başına açma:** `bot_collections` (kiracı tablosu, RLS). Açmak/kapatmak botun içerik sürümünü artırır (önbellek botun içerik sürümüyle anahtarlanır, RAG-074) ve denetim kaydına yazılır. Editor ve Owner yapar.
- **Okuma politikası (ARC-024):** app rolüne yalnız `SELECT` politikaları eklendi: kiracı, kendi botlarından birinin açtığı koleksiyonların platform satırlarını (kaynak, belge, sürüm, parça) okur. Yazma politikaları değişmedi; kiracı oturumunda platform satırına yazma 0 satır etkiler. Tenantsız oturum hiçbir şey görmez.
- **Arama:** botun aranabilir kümesi = botun etkin parçaları ∪ açtığı etkin koleksiyonların etkin parçaları. Sorgu bunu açıkça da filtreliyor (RLS'e ek olarak). Aynı kural çalışma konsolundaki parça adlarında da kullanılıyor.
- **Güncelleme (ING-112):** platform yöneticisi `manage.py collection-import` ile (bakım rolü) belge ya da yeni sürüm ekler; işlem platform kiracısının denetim zincirine yazılır, ingest işi kuyruğa girer (kurtarma döngüsü alır). İndeksleme bitince `collection_changed` (SECURITY DEFINER) koleksiyonu okuyan bütün botların içerik sürümünü artırır. Fonksiyon yalnız platform kiracısının oturumunda çalışır; başka kiracı çağırırsa reddedilir.
- Aynı baytlar yeniden yüklenirse yeni sürüm oluşmaz.

## Alternatifler

- Koleksiyonu her kiracıya kopyalamak: basit RLS, ama depolama ve güncelleme yükü N katı; reddedildi.
- `bots.settings` içinde koleksiyon listesi: RLS politikası JSON okumak zorunda kalırdı, denetim ve indeks zor; ayrı tablo seçildi.

## Sonuçlar

- Panelde koleksiyon ekranı #115 ile gelecek; uçlar hazır.
- Platform koleksiyonlarının çelişki taraması ve sözlüğü (yazım düzeltme) şimdilik yalnız botun kendi içeriği için; koleksiyon parçaları aramaya girer ama çelişki karşılaştırmasına girmez. M11'de değerlendirilecek.
- Koleksiyon belgesinin ingest maliyeti platformun kotasına yazılır (`bot_id` yerine `platform`).
