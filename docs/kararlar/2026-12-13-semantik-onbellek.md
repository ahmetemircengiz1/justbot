# Semantik cevap önbelleği

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §8; RAG-070…074; ARC-020…024, ARC-032; issue #67

## Bağlam

Aynı ya da çok yakın bir soru ikinci kez sorulduğunda LLM'e yeniden gitmek gereksiz maliyet ve gecikme. Ama önbellek kiracılar arasında sızıntı yüzeyi olmamalı, içerik değişince eski cevabı vermemeli, kişiye özel cevabı başkasına göstermemeli.

## Karar

- **Depo: Postgres `answer_cache` (migration 014), Redis değil.**
  - Her kiracı tablosu gibi zorunlu RLS altında; bot'a bileşik yabancı anahtarla bağlı, bot silinince satırları da siliniyor.
  - Benzerlik pgvector kosinüs mesafesiyle ölçülüyor. Bir kapsamdaki satır sayısı küçük, bu yüzden kapsam B-ağacı indeksiyle süzülüp tam taranıyor; ANN indeksine gerek yok.
  - Redis vektör araması redis-stack ister ve RLS'in verdiği kiracı sınırını tekrar yazmak gerekirdi.
- **Anahtar (RAG-070):**
  - Kapsam: `(bot, bot.content_version, prompt sürümü, LLM model kimliği, embedding modeli, dil)`.
  - Spec'teki listeye **embedding modeli eklendi**: iki modelin vektörleri karşılaştırılamaz (ING-052'deki `same_space` ile aynı gerekçe).
  - Kapsam içindeki en yakın satır, kosinüs benzerliği ≥ `SEMANTIC_CACHE_THRESHOLD` (0,95; eşik dahil) ise isabet. Kalibrasyon Spec 06'da.
  - Sıfır, boyutu yanlış ya da sonlu olmayan vektörle ne arama ne yazma yapılıyor.
- **Kim girer (RAG-071), `may_cache`:** ret değil, kaynak doğrulamasından geçmiş, kesilmemiş (`max_tokens` değil), maskeleme PII bulmamış ve konuşmaya dayanmayan (bağımsızlaştırma gerekmemiş) soru. Tek bir koşul bile girişi engelliyor.
- **Geçersizleşme (RAG-072):**
  - İçerik değişikliği `content_version`'ı artırıyor; eski satırlar anında eşleşmez oluyor.
  - Fiziksel silme 7 gün (`SEMANTIC_CACHE_TTL_DAYS`) sonra. Worker saatte bir `purge_answer_cache(limit)` çağırıyor; birikme varsa partiler halinde devam ediyor.
  - Bu SECURITY DEFINER fonksiyonu sahip rolüyle çalışıyor. Sahip role yalnız **süresi geçmiş** satırları görme ve silme politikası verildi (FORCE RLS sahibi de bağlıyor; 013'teki `bots_owner_stale_vocabulary` ile aynı desen).
- **İzolasyon (RAG-074):**
  - RLS'e ek olarak her sorgu `institution_id` ve `bot_id` ile açıkça süzülüyor.
  - Uygulama rolü yalnız okuyup ekleyebiliyor; satırlar güncellenmiyor ve uygulama silemiyor.
  - Kiracı izolasyon testi (`test_tenant_isolation`) yeni tabloyu kendiliğinden kapsıyor; seed'e işaretli satır eklendi.
- **Limit (RAG-073):** isabet kullanıcının soru limitinden düşer, token bütçesinden düşmez. Bunu çağıran taraf (#68, M5 defteri) uygular.
- Saklanan metin yalnız maskeli soru ve doğrulanmış cevap (+ atıflar). Satır başına soru en çok 2000, cevap en çok 8000 karakter; sığmayan cevap saklanmıyor.

## Alternatifler

- **Redis + istemci tarafı kosinüs:** kiracı sınırı uygulama kodunda kalırdı; RLS savunması kaybolurdu.
- **Tam metin eşleşmesi (hash):** "staj kaç gün" / "staj kaç gündür" gibi yakın soruları kaçırırdı.
- **HNSW indeksi:** kapsam başına küçük kümelerde gereksiz; yazma maliyeti artardı.

## Sonuçlar

- Orkestratör (#68): bağımsız soru embedding'iyle arama → isabette LLM yok, iz `cache_hit=true`. Uygun cevap akış bitince yazılıyor.
- Eşik ve isabet oranı M8'de dev setiyle ölçülecek.

## Ek (inceleme 1)

- **Bağlantı #68'de:** `lookup`, `store`, `may_cache` henüz cevap yolundan çağrılmıyor; RAG-070…073'ü orkestratör (#68) karşılayacak. RAG-073 (isabet kullanım limitinden düşer, token bütçesinden düşmez) de orada. Şimdilik yalnız temizlik döngüsü çalışıyor.
- **Cevabı şekillendiren bot ayarları önbelleği emekliye ayırıyor:** konu profili, diller ya da duyuru ömrü değişince `content_version` artıyor (`content_changed`). Açıklama, örnek sorular ve iletişim bilgisi (retler önbelleğe girmez) cevabı değiştirmiyor; artırmıyor.
- **Duyurular:** #68, atıf yaptığı duyurulardan en erken bitenin bitiş anını `not_after` olarak veriyor. Cevap, kaynağı aramadan çıktığında önbellekten de çıkıyor; hiçbir zaman TTL'yi aşmıyor.
- **Tekrarlı satır yok:** aynı kapsamdaki kayıtlar işlem kilidiyle (`pg_advisory_xact_lock`, kapsam anahtarından) sıraya giriyor. Eşik üstünde yakın bir cevap zaten varsa yenisi yazılmıyor; aynı sorunun eşzamanlı patlaması tek satır bırakıyor.
- **Platform koleksiyonları (M10, ING-111):** koleksiyon değişince onu açan her botun `content_version`'ı artmalı. Bu, M10'un yükümlülüğü. O zamana kadar arama kümesi botun kendi chunk'ları.

## Ek (inceleme 2)

- **Hat (pipeline) anahtarda:** kısa hat (j1, 80 kelime) ile tam hat aynı soruya farklı uzunlukta cevap veriyor. Kapsama `pipeline` eklendi (migration 014 henüz yayımlanmadığı için yerinde değiştirildi; kapsam indeksinde de var).
- **Ad değişikliği önbelleği emekliye ayırıyor:** cevap prompt'u botun adını gösteriyor, bu yüzden bot adı değişince `content_version` artıyor (inceleme 1'deki "ad cevabı değiştirmiyor" yanlıştı).
- **Kurum adı** da prompt'ta var. Bugün kurum adını değiştiren bir uç yok; eklendiğinde kurumun bütün botlarının `content_version`'ını artırmak zorunda.

## Ek (inceleme 3)

- **Sığmayan kapsam hata değil:** `store` kapsamı kilitten önce denetliyor ve sığmayanı yazmadan atlıyor (`False` + log satırı). Denetlenenler: dil, negatif sürüm, kolon genişliğini aşan ya da boş alan, NUL baytı. Önbellek yazımı, çağıranın işlemini (mesaj ve iz satırları) asla düşürmüyor.

## Ek (inceleme 4)

- **Atıflar da denetleniyor:** `citations` jsonb'nin alacağı bir liste olmalı. Şartlar: düz JSON değerleri (tarih, UUID, NaN yok), NUL yok, 32 KB sınırı. Sığmayan atıflı cevap yazılmadan atlanıyor; çağıranın işlemi düşmüyor.
