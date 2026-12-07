---
paths:
  - "backend/**/*.py"
  - "parser/**/*.py"
  - "reranker/**/*.py"
---

# Async-first (CON-022)

Backend her an binlerce eşzamanlı isteği taşıyacakmış gibi yazılır.

- Motor `create_async_engine` (asyncpg), oturum `async_sessionmaker(..., expire_on_commit=False)`, tip `AsyncSession`, sorgu `select()` + `await session.execute/scalars`.
- **Yasak (kapı `R-ASYNC`/`R-HTTP`):** `requests`, `httpx.Client(`, async dosyada `time.sleep(`, app kodunda `asyncio.run/new_event_loop/get_event_loop`, senkron `create_engine`/`sessionmaker`/`orm.Session`, `db.query(`, `services/http.py` dışında `httpx.AsyncClient(`.
- CPU-yoğun iş (Argon2, rerank ön işleme, ağır regex, numpy) `await asyncio.to_thread(...)` ya da worker'da.
- Dış servisi (LLM, embedding, reranker) beklemeden önce DB transaction'ını bitir; bağlantıyı dış bekleme boyunca tutma.
- Uzun iş (ingestion, tarama, toplu embedding, değerlendirme) istek yolunda değil, kuyrukta (ARC-011).
- Async oturumda tembel ilişki yükleme yok (`MissingGreenlet`); `selectinload` kullan.
- pgvector + asyncpg: `register_vector` kaydedilmez; SQLAlchemy `Vector` tipi kullanılır. pgvector `float32` döndürür; JSON'a yazmadan önce `float()`.
- Havuz: `pool_pre_ping=True`, `pool_recycle`; toplam bağlantı Postgres `max_connections`'ı aşmaz. PgBouncer transaction modunda `statement_cache_size=0`.
