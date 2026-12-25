# Acil durdurma anahtarları ve platform yalnız-arama modu (#160)

Tarih: 2026-12-21 · Gereksinimler: OPS-073, SEC-040, SEC-045, SEC-050

## Bağlam

OPS-073 dört anahtar ister: bot duraklat, widget duraklat, kurum askıya al, platform genelinde yalnız-arama modu. İlk üçü zaten var ve denetimli: bot `paused` (Owner, `bot.paused`), widget `disabled`, kurum `suspended` (platform admin, `institution.suspended`). Eksik olan, bütün kiracılar üzerinde LLM'i kapatan platform anahtarıydı (sağlayıcı olayı, maliyet patlaması, prompt sızıntısı dalgası).

## Karar

- **Tablo `platform_switches`** (migration 030): satır başına bir anahtar, şimdilik yalnız `search_only`, kapalı başlar. Kiracı verisi yok; her app oturumu okuyabilir (sohbet kiracı oturumunda okur). Yalnız `admin` platform personeli, kiracısız kullanıcı oturumunda değiştirebilir (migration 005'in personel politikaları); hiçbir kiracı oturumu değiştiremez (test).
- **Uç:** `GET /platform/api/switches/search-only` (her personel), `PUT` (admin + 10 dk içinde TOTP, SEC-045); platform ağ izin listesi ve CSRF arkasında. Değişiklik platform kiracısının denetim zincirine `platform.search_only_on/off` olarak yazılır; aynı değerde yalnız gerekçe değişirse `platform.search_only_reason` (kim neden dedi); hiçbir şey değişmezse kayıt yok. Gerekçe alanı serbest metin, 500 karakter, yazdırılabilir.
- **Etki:** her soru başında bir kez okunur (süreç başına 5 sn önbellek; değişikliği bütün worker'lar en geç 5 sn'de görür). Açıkken soru yeniden yazımı (condense), genişletme (j3) ve cevap üretimi LLM'e gitmez; arama ve yeniden sıralama çalışır, kullanıcı mevcut `search_only` cevabını (kaynak listesi) alır. İz bayrağı `search_only_switch`; devre kesici bayrağı (`llm_circuit_open`) yalnız devre gerçekten açıksa. Önbellekteki doğrulanmış cevaplar yine dönebilir (LLM çağrısı değil; Spec 03 §13'teki bütçe durumuyla aynı).
- Okuma hatasında son bilinen durum korunur; hiç okunmamışsa kapalı (veritabanı yoksa sohbet zaten çalışmaz).

## Alternatifler

- Redis anahtarı: daha hızlı ama kalıcı değil ve denetim zinciri dışında; reddedildi.
- Ortam değişkeni + yeniden başlatma: olay anında dakikalar sürer, denetim izi yok; reddedildi.
- LLM sağlayıcısını sarmalayıp çağrıyı reddetmek: hatayı devre kesiciye sayar ve iz anlamsızlaşır; açık bir anahtar daha net.

## Sonuçlar

- `tests/test_orchestrator.py`: anahtar açıkken takip sorusunda, j3'te ve cevapta LLM çağrısı sıfır; kapalıyken normal cevap. `tests/test_platform_switches.py`: admin açar/kapatır ve denetlenir, destek personeli okur ama değiştiremez (403), bayat TOTP 403 `step_up_required`, oturumsuz 404, kiracı oturumu okur ama güncelleyemez.
- Panelde platform ekranı yok (platform API'si ağ izin listesiyle sınırlı); anahtar `curl` ya da ileride platform paneliyle çevrilir. Runbook: `docs/runbooks/alarmlar.md` (LLM devre kesici, prompt sızıntısı).

## Ek inceleme 1: 2 bulgu, düzeltildi

- Yayın kapısı işçisi kendi LLM'ini kuruyordu ve anahtarı görmüyordu: işçinin LLM'i `SwitchedLLM` ile sarılı; anahtar açıkken her çağrı sağlayıcıya ve bütçe rezervasyonuna gitmeden kesinti hatasıyla reddedilir (kapı koşusu `provider_failed` ile biter). İşçide LLM çağıran başka yol yok.
- Açıkken yalnız gerekçeyi değiştiren PUT denetim kaydı bırakmıyordu: artık `platform.search_only_reason` yazılır. Gerekçe metni kayda girmez (denetim meta verisi yalnız düz belirteç); satırda `updated_by` ile durur.

## Ek inceleme 2: 2 bulgu, düzeltildi

- Anahtar sarmalayıcısı bütçe sayacının içindeydi: reddedilen çağrı önce tahmin kadar rezerve edilip faturalanıyordu. Sıra `SwitchedLLM(MeteredLLM(...))`: ret sayaçtan önce, rezervasyon ve fatura yok (test).
- Kapının kendi orkestratörü anahtarı görmediğinden her cevabı kesinti sayıp yeniden deneyecekti: kapı cevaplara başlamadan anahtara bakar ve açıksa koşu `provider_failed` ile hemen biter; soru üretimi zaten ilk LLM çağrısında reddedilir.

## Ek inceleme 3: 1 bulgu, düzeltildi

- Anahtar koşu ortasında açılırsa kalan sorular "bozuk cevap" sayılıp yeniden soruluyor, her denemede arama ve embedding faturalanıyordu: `PipelineAsker` anahtarı her sorudan önce okur ve açıksa hiçbir şey çalıştırmadan kesinti hatası verir; koşu yeniden denemeden `provider_failed` ile biter (test).

## Ek inceleme 4: bulgu yok
