# Alan adı doğrulama kaybı

**Seviye:** P3 (çoğu zaman), tarama ve widget yayını etkileniyorsa P2. Kaynak: ING-080, ING-081.

## Ne olur

- Doğrulanmış alan adları ayda bir yeniden denetlenir. Kanıt (DNS TXT kaydı `justbot-verify=<belirteç>` ya da ana sayfadaki meta etiketi) kaybolursa durum "düştü" olur ve Owner'lara e-posta gider ("alan adı doğrulaması düştü").
- O alan adındaki tarama hedefleri durur; mevcut belgeler yerinde kalır.

## Adımlar

1. Panel → Alan adları: hangi kayıt, son denetim, hata türü (kayıt yok / değer yanlış / erişilemedi).
2. Kurumun BT birimi kaydı yeniden yayımlar (değer panelde gösterilir; değiştiyse yeni değer).
3. Panel → "Şimdi denetle" (`POST /admin/api/institutions/{kurum}/domains/{alan}/check`, Owner). Başarılıysa taramalar bir sonraki zamanında kendiliğinden sürer.
4. DNS yayılımı saatler sürebilir; tekrar denetim günde birkaç kez yeterli (her denetim sınırlı).

## Sonra

- Alan adı kurumun değilse (devredildi, süresi doldu) kayıt panelden silinir ve o alan adındaki tarama hedefleri kaldırılır.
