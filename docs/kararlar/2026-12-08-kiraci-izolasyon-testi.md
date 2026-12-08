# Kiracı izolasyon testinin kapsamı

- **Tarih:** 2026-12-08
- **Durum:** Kabul
- **İlgili:** ARC-020…024, SEC-002, issue #21

## Bağlam
ARC-020…024'ün kabul testi, bir kurumun hiçbir yoldan başka kurumun verisine ulaşamadığını göstermeli ve yeni uçları kendiliğinden kapsamalı.

## Karar
`backend/tests/test_tenant_isolation.py`:
- **HTTP:** OpenAPI'deki her işlem A'nın Owner'ı olarak ve yalnız A'ya izni olan personel olarak çalıştırılıyor.
  - Okumalar A'nın kimlikleriyle yapılıyor; her metin sorgu parametresi B'nin kimlikleriyle de deneniyor. Yanıtta B'nin işareti asla görünmüyor.
  - Path'inde B'nin kimliği olan her işlem 404 dönüyor ve B'nin satırları birebir aynı kalıyor (tam satır karşılaştırması).
  - Personelde platform admin uçları bu kuralın dışında: bu uçlar tasarım gereği tüm kurumları görüyor ve destek rolüne zaten 403 dönüyor.
- **İmleçler:** sayfalı her kurum listesinde B'den alınan imleç A'da reddediliyor. Her listenin gerçekten imleç ürettiği de doğrulanıyor.
- **Veritabanı:** `institutions` ile `institution_id` sütunu taşıyan her tablo katalogdan bulunuyor. Hepsinde zorunlu RLS var; kiracısız oturum 0 satır görüyor, A'nın oturumu B'nin hiçbir satırını görmüyor.
- **Mutasyon:** sızdıran politika (`memberships`, `institutions`), `NO FORCE` ve atlanan üyelik kontrolü testi kırmızıya çeviriyor. Bu testlerin şemaya yaptığı değişiklik fixture tarafından her durumda geri alınıyor.
- **Kapsam sınırı:** test kimlikleri path ve sorgu dizgisinde deniyor. **Başka bir nesnenin kimliğini JSON gövdesinde alan her uç, o alan için kendi izolasyon testini getirmek zorunda.** Bugün bu durumda olan bir kurum ucu yok. Bu kural PR incelemesinde (`security-check` access listesi) aranacak.

## Alternatifler
- *Gövdeleri şemadan otomatik üretmek:* A'nın verisini değiştiren isteklerle (oturum kapatma, davet oluşturma) taramanın kendi önkoşullarını bozuyor ve sonuç kararsızlaşıyor. Bu yüzden uç başına açık test seçildi.

## Sonuçlar
- M3'te gelen her uç (belgeler, arama, önbellek, dışa aktarma) HTTP taramasına kendiliğinden giriyor. Yeni bir kimlik türü `PATH_PARAMS`'a işaret eklenene kadar testi kırmızı tutuyor.
