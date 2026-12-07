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

### Yerel veritabanı (Postgres 17 + pgvector)

`.env.example`'ı `.env`'e kopyala, `change-me` değerlerinin her birine ayrı rastgele değer ver (`python -c "import secrets; print(secrets.token_urlsafe(48))"`), `JUSTBOT_ENV=local`, `POSTGRES_HOST=127.0.0.1`.

```bash
docker run -d --name justbot-dev-postgres --restart unless-stopped \
  -e POSTGRES_PASSWORD="<.env'deki POSTGRES_SUPERUSER_PASSWORD>" -e POSTGRES_DB=justbot \
  -p 127.0.0.1:5432:5432 -v justbot-dev-pgdata:/var/lib/postgresql/data pgvector/pgvector:pg17
cd backend
../.venv/Scripts/python manage.py db-bootstrap --env-file ../.env      # roller, veritabanı, uzantılar (idempotent)
../.venv/Scripts/python -m alembic -x env_file=../.env upgrade head      # şema (owner rolüyle)
../.venv/Scripts/python -m pytest -q                                     # db testleri geçici bir veritabanı açıp siler
```

Docker Compose ile tam geliştirme ortamı issue #4'te gelecek; o zamana kadar bu konteyner yeterli.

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
