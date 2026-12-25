# Zararlı içerik yayında

**Seviye:** P1 (yanlış/zararlı bilgi kurum adına veriliyor) ya da P2 (tek, düşük etkili belge). Kaynak: belge bir saldırı içeriyor, yanlış yüklendi ya da taranan sayfa değiştirildi.

## Adımlar

1. **Botu duraklat** (Owner: panel → Botlar → "Duraklat"; gerekçe zorunlu). Yayın dışı bot cevap vermez.
2. **Kaynağı bul:** şikâyet edilen cevabın izi (`query_traces.retrieved`) hangi parçaları getirdi → belge. Panel → Kaynaklar → belge ayrıntısı (sürümler, kaynak URL'si).
3. **Kanıtı koru:** silme belgeyi, bütün sürümlerini ve dosyasını geri dönüşsüz kaldırır; yalnız denetim kaydı kalır. Bot duraklatılmışken belge kimseye sunulmaz. Panel parça metnini ve kaynak adresini göstermez; kanıt sunucuda süper kullanıcıyla, yetkili olay dizinine alınır (`<belge>`: panel adresindeki belge kimliği):
   ```bash
   deploy/compose.sh exec -T postgres psql -U postgres -d justbot -v ON_ERROR_STOP=1 -v doc='<belge>' <<'SQL' > /guvenli/olaylar/<tarih>-belge.txt
   SELECT d.public_id, d.title, d.external_url, v.version_no, v.created_at, v.storage_key, c.ordinal, c.text
     FROM documents d JOIN document_versions v ON v.document_id = d.id
     LEFT JOIN chunks c ON c.document_version_id = v.id
    WHERE d.public_id = :'doc' ORDER BY v.version_no, c.ordinal;
   SQL
   ```
   Komut hata verirse ya da dosyada belgenin satırları yoksa (`(0 rows)`: kimlik yanlış) **silmeye geçilmez**; kimlik düzeltilip yeniden alınır. Dosyanın kendisi gerekiyorsa `storage_key` ile nesne deposundan kopyalanır. Kanıt kişisel veri içerebilir: yalnız olay ekibi erişir. Ardından olay kaydı yazılır.
4. **Karantina:** ayrı bir "karantina" durumu henüz yok (OPEN); kanıt alındıktan sonra belge kaldırılır: panel → belge → "Sil" (`POST /admin/api/institutions/{kurum}/bots/{bot}/documents/{belge}/delete`). Parçalar ve aranabilir dizin aynı işlemde gider; önbellekteki cevaplar içerik sürümü değiştiği için kullanılmaz (RAG-070).
   - Tarama kaynaklıysa ilgili tarama hedefi durdurulur (panel → Tarama → hedefi kapat) ki bir sonraki tarama geri getirmesin.
   - Paylaşılan mevzuat koleksiyonundaysa platform tarafında koleksiyon belgesi düzeltilir; botlar koleksiyonu kapatarak geçici olarak ayrılabilir.
5. Enjeksiyon içeriyorsa `prompt-sizintisi.md` → saldırı setine ekle (kanıttaki metinden, sentetik yeniden yazımla).
6. Doğru belge yüklenir, inceleme kuyruğu (varsa) temizlenir, **yayın kapısı yeniden koşulur**, bot yeniden yayına alınır.

## Sonra

- Kuruma bildirim (kim, hangi belge, hangi aralıkta yayındaydı). P1 ise olay kaydı.
