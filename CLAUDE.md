# CLAUDE.md — justbot

Üniversitelerin kendi belgelerinden **kaynak gösteren, uydurmayan** sohbet botları kurup sitelerine/sistemlerine gömdüğü çok kiracılı RAG platformu. Python/FastAPI (async) + Postgres/pgvector + Redis + Docker; panel React+TS, widget saf TS. LLM Gemini 3.1 Flash Lite, embedding `gemini-embedding-001` (768). 2 geliştirici, ikisi de Claude Code ile çalışır. **Bu proje vibecoding değildir.**

## Önce spec

Tüm davranışın kaynağı `docs/specs/00–07`. Bir alana dokunmadan önce ilgili spec bölümünü oku; gereksinim kimliklerini (`RAG-030`, `SEC-024`…) PR'da listele. Spec'le çelişen kod yazılmaz: önce spec + karar kaydı (`docs/kararlar/`), sonra kod. Anayasa ve ilkeler: `docs/specs/00-anayasa-ve-kapsam.md` (P1 güvenlik pazarlık konusu değildir, P2 uydurma yok, P3 kiracı izolasyonu mutlak).

## Kurallar nasıl yüklenir

- **Dosyaya göre:** `.claude/rules/*.md` `paths:` taşır, eşleşen dosyayı okuyunca kural bağlama girer: `backend/` → async, güvenlik, test, RAG · `backend/alembic/`, `models/` → migration · `panel/`, `widget/` → frontend · compose/CI/scripts/deploy → ops · her yerde → sdlc, language.
- **İşe göre (skill):** PR/commit/merge → `pr-flow` · issue → `issue-protocol` · karar → `decision-record` · güvenlik yüzeyi (auth, yeni uç, upload/parser, dış istek, sorgu/filtre, prompt/guard, CI/compose/bağımlılık) → `security-check` · performans iddiası → `perf-measurement` · canlı LLM değerlendirmesi → `eval-run`.
- **Yeni dosya yazmadan önce** aynı klasördeki bir örneği oku.

## Her zaman geçerli

1. **Kapı kırmızıysa iş yapılmaz.** SessionStart kancası `python scripts/check_rules.py --all` koşar; kırmızıysa önce onu düzelt.
2. **Her adım bitince kısa rapor; kritik kararda sor.** Varsayımla ilerleme.
3. **Dil:** uygulama kodu tamamen İngilizce (tanımlayıcı, yorum, docstring, log `event_name key=value`, test adı, commit, dal). Türkçe yalnızca kullanıcıya görünen metin (i18n TR+EN), `docs/`, `CHANGES.md`, `.claude/rules/`.
4. **Git:** `main`'e doğrudan commit yok; dal `<feat|fix|chore|refactor|docs|test|spec>/<2-5-kelime>`. Her iş bir GitHub issue'suna bağlı (https://github.com/ahmetemircengiz1/justbot/issues; `docs/issues/` yalnız arşiv). PR gövdesi şablona uyar; **her PR'da `/code-review`** ve sonucu `## Code review`'a; CI yeşil olmadan merge yok; yalnız merge commit. `--no-verify` yasak.
5. **Test:** davranış değişince test şart; testi susturmak yasak. Girdi işleyen her uç/yardımcı **property test** (Hypothesis / fast-check) alır. Push'tan önce `scripts/verify_local.py` (pre-push kancası). LLM ve embedding testlerde **sahte sağlayıcı** ile.
6. **Canlı LLM testleri (kullanıcı kuralı, CON-040…042):** gerçek LLM/embedding çağıran testler `@pytest.mark.live` ile işaretlenir ve **hiçbir otomasyonda koşmaz** (CI, gece, PR yok). Prompt, retrieval, generation, guard ya da model konfigürasyonu değiştiğinde, bir bot yayınlanmadan önce ve final deneylerden önce kullanıcıya **"Canlı testleri koşmak ister misiniz?"** diye sor. Onaylarsa koş, sonucu PR'ın `## Live test` bölümüne yaz; onaylamazsa `atlandı (kullanıcı kararı)` yaz.
7. **Güvenlik tabanı:** secret commit'lenmez/loglanmaz; kimliksiz her uç `# PUBLIC ENDPOINT: <gerekçe>` taşır; yetki DB satırından; başka kiracının kimliği → 404; ORM nesnesi dönmez; LLM çıktısı asla URL/SQL/filtre olarak kullanılmaz; ham HTML yalnız `lib/safeHtml.ts`.
8. **Ölçüm:** performans/kalite iddiası CONFIRMED (komut + çıktı) / REFUTED / OPEN; `docs/perf/`.
9. **Kararlar:** mimari/ürün/geri dönüşü zor karar → `docs/kararlar/YYYY-MM-DD-slug.md` (Bağlam · Karar · Alternatifler · Sonuçlar). Eşikler (Spec 06 §4) karar kaydı olmadan gevşetilmez.
10. **Doküman:** kısa yaz: bulgu, kanıt (komut ya da `dosya:satır`), karar. Kullanıcıya dönük değişiklik `CHANGES.md` → `## Yayımlanmamış`.
11. **Yerel makine:** veri silen Docker komutları (`down -v`, `volume/system prune`) yasak.

Kurallar üç katmanda zorlanır: Claude kancası (`scripts/claude_check_hook.py`) + pre-commit + CI — hepsi `scripts/check_rules.py`. PR gövdesi `scripts/pr_review_gate.py` ile, taban dalın kopyasından denetlenir.

## Komutlar

```bash
make hooks                                  # kancaları kur (scripts/install_hooks.py)
python scripts/check_rules.py --all         # kural kapısı
python scripts/verify_local.py              # dokunulan alanların suite'i (pre-push)
python scripts/security_surface.py --diff   # PR'ın güvenlik sınıfları
python -m pytest -q scripts/tests           # kapı script'lerinin testleri
```

## Klasör düzeni

Spec 01 §3: `backend/app/{models,schemas,routers,services,providers,prompts,workers,i18n}` · `parser/` · `reranker/` · `panel/` · `widget/` · `eval/` · `loadtest/` · `deploy/` · `scripts/` · `docs/{specs,kararlar,issues,perf,runbooks,olaylar}`.
