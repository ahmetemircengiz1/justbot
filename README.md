# justbot (kod adı)

Üniversitelerin kendi belgelerinden kaynak gösteren, uydurmayan sohbet botları oluşturup web sitelerine ve sistemlerine yerleştirdiği çok kiracılı RAG platformu.

Durum: **M0 tamam** (spec v1 + repo iskeleti ve süreç). Sıradaki: M1 backend çekirdeği — bkz. [yol haritası](docs/yol-haritasi.md), [issue'lar](docs/issues/).

## Geliştirici kurulumu

```bash
uv venv .venv --python 3.12
uv pip install -r requirements-tools.txt --python .venv/Scripts/python.exe   # Linux/mac: .venv/bin/python
.venv/Scripts/python scripts/install_hooks.py   # pre-commit + pre-push, ASCII dışı yol düzeltmesi dahil (ya da: make hooks)
.venv/Scripts/python scripts/check_rules.py --all
.venv/Scripts/python scripts/verify_local.py --all
```

### Yerel yığın (Docker Compose)

`.env.example`'ı `.env`'e kopyala ve `change-me` değerlerinin her birine ayrı bir rastgele değer ver (`python -c "import secrets; print(secrets.token_urlsafe(48))"`). Ayrıca `JUSTBOT_ENV=local`, `POSTGRES_HOST=127.0.0.1`, `REDIS_HOST=127.0.0.1` yap. Bu host değerleri testlerin makineden bağlanması içindir; konteynerler kendi aralarında `postgres`/`redis` adlarını kullanır.

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
# postgres, redis → migrate (roller + şema, bir kez çalışıp çıkar) → api (127.0.0.1:8000) + worker
curl -s http://127.0.0.1:8000/health
curl -s -H "X-Internal-Token: <.env'deki HEALTH_DEEP_TOKEN>" http://127.0.0.1:8000/health/deep
cd backend && ../.venv/Scripts/python -m pytest -q   # db/redis testleri bu yığına bağlanır
```

- Portlar yalnız `127.0.0.1`'e açılır. Postgres ve Redis üretimde dışarıya hiç açılmaz; bu portları yalnız `docker-compose.dev.yml` açar.
- Tüm konteynerler root olmayan kullanıcıyla, salt okunur dosya sistemiyle, `cap_drop: ALL` ve bellek sınırıyla çalışır.
- Durdurmak için `docker compose down` (veriler volume'de kalır). `down -v` ve `prune` yasaktır (OPS-002).
- Repo yolundaki `İ` derlemeyi etkilemiyor; bind-mount kullanılmadığı için sorun yok. Bind-mount gerekirse repo ASCII bir yola taşınır.

Claude Code kancaları `.claude/settings.json` ile kendiliğinden devreye girer. Kurallar: [CLAUDE.md](CLAUDE.md).

## Spec'ler

| # | Spec |
|---|---|
| 00 | [Anayasa ve kapsam](docs/specs/00-anayasa-ve-kapsam.md) |
| 01 | [Mimari ve veri modeli](docs/specs/01-mimari-ve-veri-modeli.md) |
| 02 | [Bilgi alma (ingestion, chunking, tarama)](docs/specs/02-bilgi-alma.md) |
| 03 | [RAG hattı](docs/specs/03-rag-hatti.md) |
| 04 | [Güvenlik, tehdit modeli ve KVKK](docs/specs/04-guvenlik.md) |
| 05 | [API, widget ve panel](docs/specs/05-api-widget-panel.md) |
| 06 | [Değerlendirme, DOE ve LP](docs/specs/06-degerlendirme.md) |
| 07 | [Operasyon](docs/specs/07-operasyon.md) |
