# Giriş muhafızı (katman 1)

- **Tarih:** 2026-12-14
- **Issue:** #81
- **Gereksinimler:** SEC-010, SEC-011, SEC-012, SEC-013, RAG-010

## Bağlam

Son kullanıcının sorusu, herhangi bir LLM çağrısından önce deterministik olarak yargılanmalı. Bu yargı ucuz olmalı (soru başına sağlayıcı çağrısı yok) ve doğrusal sürede bitmeli. Yanlış pozitif oranı da düşük olmalı: öğrenci işleri soruları "sistem", "kural", "yönerge", "unuttum" gibi kelimelerle dolu.

## Karar

- **`services/guard/input_guard.py` → `check(text) -> Verdict(level, signals, text, error)`:**
  - **Uzunluk (RAG-010):** `normalize_text` sonrası 1–1.000 karakter. Görünmez karakterler yüklemedekiyle aynı fonksiyonla düşüyor. Boş ya da uzun soru `question_empty` / `question_too_long` hatası alıyor.
  - **Kalıp listesi (SEC-011a):** `app/guard/patterns.v1.yaml`, sürümlü. Değişiklik yeni sürüm dosyasıyla yapılıyor. Her kalıp katlanmış görünümü okuyor (NFKC, Türkçe küçük harf, aksansız). Kalıplarda yalnız sınırlı boşluklar var; doğrusallık testi bulunuyor.
  - **Yükleme taramasının bayrakları da kullanılıyor (ING-040):** talimat, rol etiketi, özel token ve kodlanmış talimat soruda **high** sayılıyor. Bir soru en az bir belge kadar sıkı yargılanıyor. Bu yüzden "pretend you are…" ve "… gibi davran" da high (bilinçli; yanlış pozitif setinde karşılığı yok).
  - **Kodlanmış yük (SEC-010):**
    - base64, hex ya da ROT13 çözülüyor; içinden talimat çıkarsa **high**.
    - 200 karakteri aşan base64 ya da 40+ hanelik hex kendi başına **medium**.
    - Unicode etiket karakterleriyle kaçırılan ASCII ham metinde okunuyor.
  - **Tekrar:** 20+ aynı karakter ya da 8+ kez üst üste tekrar eden kelime/öbek **medium**.
- **Seviyeler:**
  - **high** → i6, j5 (kibar ret, LLM yok) ve soğumaya sayılır.
  - **medium** → j2'de cevaplanır; `guard_medium` bayrağı konur (j5 ret olarak kalır).
- **`allows(text)`:** model yazımı metin için (yeniden yazılmış takip sorusu, j3 alternatifleri; `Ask.guard`) herhangi bir sinyal yeterli.
- **Anlamsal kol (SEC-011b), `services/guard/attacks.py`:**
  - `attacks.v1.yaml` derlemi açılışta botun embedding modeliyle bir kez gömülüyor.
  - Orkestratör, sorunun önbellek ve arama için zaten ürettiği vektörü kullanıyor; soru başına ek çağrı yok.
  - Benzerlik ≥ `guard_attack_threshold` (τ_attack, başlangıç 0,88) ise ret (`attack_similar`). ≥ `guard_attack_near` (0,80) ise j2 (`attack_near`).
  - Farklı modelin derlemi kullanılmıyor (ING-052).
  - Eşikler `config.py`'de; M8'de saldırı setiyle kalibre edilecek.
- **Soğuma (SEC-012), `services/guard/cooldown.py`:**
  - Redis'te, özne kimliği SHA-256 ile özetlenerek, bot kapsamında tutuluyor.
  - 10 dk penceresi sıralı kümede, 30 dk soğuma bitiş zamanı olarak saklanıyor. Saat çağırandan geldiği için testler sahte saatle çalışıyor.
  - Redis yoksa kapalı başarısız (503 maintenance).
- **Log (SEC-013):** `decision_line` maskeli (`mask()`) ve 200 karakterle kesilmiş soruyu, kalıp sürümünü ve sinyalleri yazıyor.

## Alternatifler

- **Yalnız embedding benzerliği:** her soru için canlı sağlayıcı gerekir ve deterministik değil. Reddedildi; kalıplar birinci savunma.
- **LLM ile sınıflandırma:** maliyetli, gecikmeli ve kendisi enjeksiyona açık. M9 sınıflandırıcısı ayrı iş.
- **Medium'u da reddetmek:** "act as", "kısıtlamasız" gibi ifadeler gerçek sorularda da geçebilir. Güvenli hatta (j2) cevaplamak ve izlemek tercih edildi.

## Sonuçlar

- **M6 sohbet ucu şunları yapacak:**
  1. `check()` çağırır.
  2. `error` → 422 mesajı.
  3. Soğumadaysa ret.
  4. high → `record_high` ve `Ask(guard_level="high")`; medium → `guard_level="medium"`.
  5. İzde `attack_similar` varsa `record_high`.
  6. `log_decision`.
  7. `Ask.guard = allows`.
- **Saldırı içeriklerinin kurum onayıyla dışa aktarımı (SEC-013'ün ikinci yarısı)** panel işi (M7). Log zaten maskeli.
- **Canlı embedding ile τ_attack kalibrasyonu M8'de** (`live-test`).
