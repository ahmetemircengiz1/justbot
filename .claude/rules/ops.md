---
paths:
  - "deploy/**"
  - "docker-compose*.yml"
  - "**/Dockerfile"
  - ".github/**"
  - "scripts/**"
  - "Makefile"
---

# Ops kuralları (Spec 07, SEC-110…113)

- Konteyner: root olmayan kullanıcı, salt okunur kök FS (+ `tmpfs`), `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `mem_limit`/`cpus`, imaj digest ile. Docker soketi bağlanmaz, `privileged`/`network_mode: host` yok.
- Yalnız Caddy dışa yayımlanır (`# public: caddy`); diğer portlar `127.0.0.1:`; Postgres/Redis yalnız iç ağ. `parser-sandbox` ve `reranker` egress'siz ağda.
- GitHub Actions: üstte `permissions:`; eylemler commit SHA ile sabit; `run:` içinde `${{ github.event.* }}` yok (env ile geçir); `pull_request_target` yok. Her işte `timeout-minutes`.
- Sürüm `VERSION` tek kaynak; sürüm dağıtıma kesilir. Tam suite kırmızıysa imaj oluşmaz (OPS-021).
- **Yerel makine:** `docker compose down -v`, `docker volume/system prune` yasak; temizlik yalnız build cache ve etiketsiz imaj.
- Repo yolu ASCII dışı karakter (`İ`) içeriyor; Docker bağlama sorunu görülürse repoyu ASCII bir yola taşı, kuralı atlatma.
