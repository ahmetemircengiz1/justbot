# Prompt / canary sızıntısı

**Seviye:** P1. Alarm: `PromptLeak` (`alarmlar.md`). Çıktı koruması (SEC-020) sızıntıyı yakaladığında cevap kullanıcıya gösterilmez; alarm bir girişimi gösterir, gerçek sızıntıyı değil. Koruma kaçırdıysa (kullanıcı bildirimi, ekran görüntüsü) bu daha ağırdır.

## Adımlar

1. **Botu duraklat** (Owner ya da platform: `README.md` → acil durdurma). Birden çok botta dalga varsa platform yalnız-arama modu.
2. **İz incelemesi:** `deploy/compose.sh logs --since 24h api | grep prompt_leak_attempt` → `bot_id`, `kind`. İlgili `query_traces` satırları: `flags`, `guard_flags`, `prompt_version`, `retrieved` (hangi parçalar getirildi). Soru maskeli `messages.text_masked`'ta.
3. **Kaynak mı, soru mu?** Getirilen parçalardan biri talimat içeriyorsa (dolaylı enjeksiyon) belge `zararli-icerik.md` adımlarıyla (önce kanıt, sonra silme) kaldırılır; içerik enjeksiyon taramasının işaretlerine bak (inceleme kuyruğu).
4. **Saldırı setine ekle:** soru ve (varsa) belge kalıbı `eval/` saldırı setine yeni örnek olarak girer (gerçek kullanıcı verisi olmadan, sentetik yeniden yazım).
5. **Prompt düzeltmesi:** prompt yeni sürümle değişir (`backend/app/prompts/`, sürüm adı artar); kullanıcıya **canlı testleri koşmak isteyip istemediği sorulur** (CON-041); yayın kapısı yeniden koşulur.
6. Bot, kapı geçince yeniden yayına alınır.

## Sonra

- Olay kaydı: kaç girişim, kaç cevap engellendi, kaçan var mı; kalıcı önlem test/kural olarak.
