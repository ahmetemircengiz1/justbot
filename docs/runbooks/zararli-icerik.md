# Zararlı içerik yayında

**Seviye:** P1 (yanlış/zararlı bilgi kurum adına veriliyor) ya da P2 (tek, düşük etkili belge). Kaynak: belge bir saldırı içeriyor, yanlış yüklendi ya da taranan sayfa değiştirildi.

## Adımlar

1. **Botu duraklat** (Owner: panel → Botlar → "Duraklat"; gerekçe zorunlu). Yayın dışı bot cevap vermez.
2. **Kaynağı bul:** şikâyet edilen cevabın izi (`query_traces.retrieved`) hangi parçaları getirdi → belge. Panel → Kaynaklar → belge ayrıntısı (sürümler, kaynak URL'si).
3. **Karantina:** ayrı bir "karantina" durumu henüz yok (OPEN); belge kaldırılır: panel → belge → "Sil" (`POST /admin/api/institutions/{kurum}/bots/{bot}/documents/{belge}/delete`). Parçalar ve aranabilir dizin aynı işlemde gider; önbellekteki cevaplar içerik sürümü değiştiği için kullanılmaz (RAG-070).
   - Tarama kaynaklıysa ilgili tarama hedefi durdurulur (panel → Tarama → hedefi kapat) ki bir sonraki tarama geri getirmesin.
   - Paylaşılan mevzuat koleksiyonundaysa platform tarafında koleksiyon belgesi düzeltilir; botlar koleksiyonu kapatarak geçici olarak ayrılabilir.
4. Enjeksiyon içeriyorsa `prompt-sizintisi.md` → saldırı setine ekle.
5. Doğru belge yüklenir, inceleme kuyruğu (varsa) temizlenir, **yayın kapısı yeniden koşulur**, bot yeniden yayına alınır.

## Sonra

- Kuruma bildirim (kim, hangi belge, hangi aralıkta yayındaydı). P1 ise olay kaydı.
