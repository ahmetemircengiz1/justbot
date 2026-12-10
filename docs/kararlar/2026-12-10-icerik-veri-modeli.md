# İçerik veri modeli: bileşik anahtarlar ve destek kapsamı sınırı

- **Tarih:** 2026-12-10
- **Durum:** Kabul
- **İlgili:** ING-001, ING-036, ING-037, ING-041, ARC-011, ARC-020…024, SEC-002, SEC-050; issue #32; migration `008`

## Bağlam
M3 ingestion tabloları (`bots`, `sources`, `documents`, `document_versions`, `chunks`, `jobs`) kiracı tablosu. İki açık vardı:
1. Postgres'te yabancı anahtar denetimi RLS'den geçmez. Düz `bot_id` referansıyla A kurumunun oturumu, B'nin bot kimliğini bilirse kendi satırını B'nin botuna bağlayabilirdi.
2. Destek izni `metadata`/`content` kapsamı yalnız uygulama kodunda zorlanıyordu (karar 2026-12-07). İçerik tabloları gelince DB düzeyinde bir sınır eklenmesi kararlaştırılmıştı.

## Karar
- **Bileşik FK:** her üst tablo `UNIQUE (id, institution_id)` taşır; alt tablolar `(parent_id, institution_id)` ile bağlanır. Bağlantı yalnız aynı kurumun içinde kurulabilir.
- **Bot zinciri:** `bot_id` kaynak → belge → sürüm boyunca taşınır; belge, sürüm, chunk ve iş üst kayda `(parent_id, institution_id, bot_id)` ile de bağlanır. Böylece aynı kurumda bile bir chunk yalnız kendi botunun belgesine ait olabilir; bir botun silinmesi başka botun içeriğine dokunmaz. `bot_id` NULL olduğunda (yalnız platform koleksiyonu) bu anahtar atlanır, kurum anahtarı geçerli kalır.
- **Geçerli sürüm:** `documents.current_version_id` `(current_version_id, id, institution_id)` ile bağlanır; yalnız belgenin kendi sürümlerinden biri olabilir.
- **`external_id` tekilliği:** `(institution_id, bot_id, external_id) NULLS NOT DISTINCT`; platform koleksiyonları da tekilleşir.
- **Platform koleksiyonu:** `bot_id IS NULL` yalnız platform kiracısında (CHECK). Botların koleksiyonu okuması ING-111 ile gelecek.
- **Değişmezler DB'de:** işaretli chunk inceleme bitmeden aktif olamaz (`review_before_active`). İş `failed` ancak ve ancak sert hata koduyla; `injection_flagged` biten işte uyarı olarak kalabilir. Embedding ile model adı birlikte var ya da birlikte yok.
- **Arama sütunları üretilmiş:** `tsv = to_tsvector('turkish', context_header || ' ' || text)`, `tsv_folded = to_tsvector('simple', text_folded)`. Uygulama bunları yazamaz, eskiyemezler.
- **Sütun grant'leri:** kimlik, kiracı, üst bağlantı ve chunk metni uygulama rolüyle güncellenemez. Metin değişikliği yeni sürüm demektir.
- **Destek kapsamı:** `open_support_session` işlem başında istenen kapsamı `app.support_scope` olarak yazar. `app_content_readable()` `metadata` iken `document_versions` ve `chunks` politikalarını kapatır. Kapsam iznin değil isteğin kapsamıdır (en az yetki); denetim kaydı ikisini de yazar (`scope`, `grant_scope`). **Kapalı başarısız:** kapsam yazılmamışsa içeriği yalnız kurumun üyesi ya da kullanıcısız oturum (worker) okur. Başka yoldan açılmış bir personel oturumu içerik görmez. Bot, kaynak, belge üst bilgisi ve iş durumu `metadata`'dır. Konuşma/mesaj tabloları geldiğinde aynı fonksiyonu kullanacak.

## Alternatifler
- *Tetikleyiciyle kurum eşleşmesi denetimi:* çalışır, ama bileşik FK bildirimsel, daha hızlı ve atlanamaz.
- *Destek için ayrı DB rolü:* daha güçlü ayrım, fakat bağlantı havuzu ve rol yönetimi ikiye katlanır. Kapsam ayarı uygulama koduna karşı derinlemesine savunma sağlıyor. Uygulamanın kendisi ele geçirilirse ayar değiştirilebilir; bu tehdit zaten salt okunur oturum ve denetim kaydıyla sınırlı.

## Sonuçlar
- Kiracı izolasyon testi artık katalogdaki **her** kiracı tablosunda B'nin kanarya satırını şart koşuyor. Yeni bir tablo, `make_tenant` onu tohumlayana kadar testi kırmızı tutuyor.
- Mutasyonla doğrulandı: düz FK, geniş `UPDATE` grant'i, kapsam ayarının atlanması, bot zinciri anahtarının kaldırılması, açık başarısız içerik sınırı ve `NULLS NOT DISTINCT`'in kaldırılması testleri kırmızıya çeviriyor.
