---
paths:
  - "backend/**"
  - "parser/**"
  - "reranker/**"
  - "panel/src/**"
  - "widget/src/**"
  - "deploy/**"
  - "docker-compose*.yml"
  - ".github/**"
  - ".env.example"
  - "**/requirements*.txt"
  - "**/package.json"
  - "**/Dockerfile"
---

# Güvenlik kuralları (Spec 04)

> **Değişiklik bazlı denetim:** güvenlik yüzeyindeki bir dosyayı düzenlediğinde kanca sınıfı söyler (`auth · access · uploads · outbound · injection · llm-output · web · abuse · privacy · infra`). Skill `security-check` → o sınıfın `references/<sınıf>.md` listesi **yalnız diff'e** uygulanır. PR gövdesinde her sınıf için `Security: <sınıf> — …` satırı (CI zorlar).

## Değişmezler
1. **Varsayılan-reddet:** her rota bir kimlik bağımlılığı taşır ya da `# PUBLIC ENDPOINT: <gerekçe>`; `test_route_auth_table.py` kilitler (SEC-001).
2. **Kiracı izolasyonu:** her istek `tenant_session()` ile `SET LOCAL app.institution_id`; RLS + açık `bot_id/institution_id` filtresi; başka kiracı kimliği → 404 (ARC-020…024, SEC-002).
3. **Yetki DB satırından** (üyelik, rol, anahtar kapsamı), token iddiasından değil. Rol matrisi SEC-049 tablosu.
4. **Girdi:** açık Pydantic şemaları (`**body` yok); SQL yalnız bağlı parametre; `eval/exec/pickle` yok.
5. **LLM:** kaynaklar ve soru veri etiketleri içinde; canary + n-gram sızıntı + dayanak kontrolü cümle bazında; çıktı yalnız izinli Markdown, görsel yok, link allowlist; **LLM çıktısı asla URL/SQL/filtre/dosya yolu olmaz** (SEC-020…026).
6. **PII:** son kullanıcı girdisi her kalıcı depodan ve dış çağrıdan önce maskelenir; maskelenmemiş metin hiçbir yere yazılmaz (SEC-030…031).
7. **Secret:** commit/log/hata mesajı/PR'da yok; anahtarlar HMAC'li, yalnız önek görünür; sağlayıcı anahtarı başlıkta.
8. **Dış istek:** yalnız `services/http.py`; tarayıcı ayrı, SSRF korumalı istemci (SEC-080…081).
9. **Yükleme:** auth sonrası akışla, bayt sniff, bomba sınırları, ağsız sandbox'ta ayrıştırma (ING-010…012, SEC-070…072).
10. **Web:** sıkı CSP, `frame-ancestors` widget başına, `__Host-` çerezler `SameSite=Strict`, CORS allowlist, `problem+json` genel hatalar, prod'da `/docs` kapalı.
11. **Limitler kapalı başarısız:** Redis yoksa yeni sohbet yok (SEC-065).
12. **Bağımlılık:** `==` ile sabit; CVE'li sürüm merge'i bloklar; AGPL/GPL/SSPL yasak (PyMuPDF kullanılmaz).

## Sık tuzaklar
- Router öneki güvenlik sınırı sanmak; bağımlılık şart.
- ORM nesnesini doğrudan döndürmek (gizli kolon sızar).
- Auth hatasında istisna mesajını döndürmek; logla + genel 401.
- Önbellek anahtarına kiracı/bot/içerik sürümü koymayı unutmak (RAG-070).
- Hata/log satırına kullanıcı metni yazmak.
