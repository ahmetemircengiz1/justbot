# Runbook'lar

Kaynak: Spec 07 §9 (OPS-070…073). Her olayda önce önem seviyesi, sonra ilgili runbook; bittiğinde P1/P2 için `docs/olaylar/` altında suçlamasız değerlendirme (`docs/olaylar/SABLON.md`).

| Seviye | Ne | Müdahale |
|---|---|---|
| **P1** | veri sızıntısı, prompt/kiracı sızıntısı, tam kesinti | 15 dk |
| **P2** | kısmi bozulma, bütçe/maliyet anomalisi | 2 sa |
| **P3** | geri kalan | iş günü |

| Durum | Runbook |
|---|---|
| Alarm geldi | `alarmlar.md` |
| LLM sağlayıcısı yanıt vermiyor | `llm-kesintisi.md` |
| Postgres çöktü / veri kaybı | `postgres-geri-yukleme.md` (+ `yedekleme.md`) |
| Redis kaybı | `redis-kaybi.md` |
| `sk_` anahtarı sızdı | `anahtar-sizintisi.md` |
| Prompt / canary sızıntısı | `prompt-sizintisi.md` |
| Kiracı sızıntısı şüphesi | `kiraci-sizintisi.md` |
| Maliyet patlaması | `maliyet-patlamasi.md` |
| Zararlı içerik yayında | `zararli-icerik.md` |
| Alan adı doğrulaması düştü | `alan-adi-dogrulama.md` |
| Sürüm / geri alma | `dagitim.md` |
| Denetim zinciri | `denetim-zinciri-dogrulama.md` |
| Sentetik kontroller (kurulum, alarmlar) | `sentetik-kontroller.md` |
| Log saklama ve hata arşivi | `loglar.md` |

## Ortak araçlar

- **Komutlar** sunucuda repo kökünden: `deploy/compose.sh <compose komutu>` (`dagitim.md`). Örnek: `deploy/compose.sh logs --since 30m api worker`.
- **Loglar** `event_name key=value`; kullanıcı metni yok. Grafana: SSH tüneli, "justbot overview" panosu (`alarmlar.md`).
- **Acil durdurma anahtarları (OPS-073):**
  - bot: Owner, panel → Botlar → "Duraklat" (`POST /admin/api/institutions/{kurum}/bots/{bot}/pause`, gerekçe zorunlu);
  - widget: Editor+, panel → Widget'lar → durum "kapalı" (`PATCH /admin/api/institutions/{kurum}/widgets/{widget}` `{"status": "disabled"}`);
  - kurum: platform admin, `POST /platform/api/institutions/{kurum}/suspend`;
  - platform yalnız-arama (LLM kapalı): platform admin + 10 dk içinde TOTP, `PUT /platform/api/switches/search-only` `{"enabled": true, "reason": "..."}`; en geç 5 sn'de bütün worker'larda. Kapatmak için `false`.
  Hepsi denetim kaydına düşer (`denetim-zinciri-dogrulama.md`). Platform API'si yalnız platform ağ izin listesinden ve oturumla çalışır.
- **İz:** bir cevabın izi `query_traces` (bayraklar, token, model, prompt sürümü); soru metni maskeli `messages` satırında. Okuma, olay kaydına yalnız kimlik ve sayı olarak geçer.
