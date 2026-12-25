---
paths:
  - "**"
---

# SDLC — kesişen kurallar

Kaynak: Spec 00 §7. Ayrıntılı akış skill'lerde: `pr-flow`, `issue-protocol`, `decision-record`.

- **Spec önce:** her iş bir ya da daha fazla gereksinim kimliğine bağlanır (`RAG-030`). Spec'te olmayan davranış → önce spec değişikliği + karar kaydı.
- **Dal:** `<feat|fix|chore|refactor|docs|test|spec>/<2-5 kelime>`; `main`'e doğrudan commit yok (kapı `--branch`). Tek istisna: deponun ilk (bootstrap) commit'i.
- **Issue:** her iş bir GitHub issue'suna bağlı; `docs/issues/` yalnız arşiv (001–005 → #1–#5).
- **PR:** şablon bölümleri CI'da `scripts/pr_review_gate.py` ile denetlenir; her PR'da `/code-review`; yalnız merge commit; CI yeşil + çakışmasız olmadan merge yok; `main` kırmızıysa yeni merge durur. CI dakikası sınırlı: commit'leri biriktirip push'la; testler başka bir klasörü okumaya başlarsa `scripts/ci_scope.py` tablosuna ekle.
- **Kapı:** `scripts/check_rules.py` üç katmanda (Claude kancası, pre-commit, CI). Kuralı değiştirmek gerekiyorsa kural dosyası + `check_rules.py` + kilit testi aynı PR'da; sessizce atlatmak yok. `--no-verify` yasak.
- **Kod:** iş mantığı `services/`, `routers/` ince kabuk; app kodunda `print()` yok; şema yalnız Alembic; secret kodda/env'de/PR'da yok (`.env.example` kanonik liste).
- **CHANGES.md:** yalnız `## Yayımlanmamış` altına tek satır; yayımlanmış bölümler kilitli.
- **DoD:** PR şablonundaki liste.
