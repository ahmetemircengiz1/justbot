# Sürüm hattı (#159)

Tarih: 2026-12-21 · Gereksinimler: OPS-020…023, SEC-111

## Bağlam

Spec 07 §3: sürüm dağıtıma kesilir; etiketten prod'a tek hat; tam suite kırmızıysa imaj yok; otomatik ve tek komutla geri dönüş. CI dakikaları kısıtlı (#143): hat yalnız sürüm etiketinde çalışmalı. Depo özel ve ücretsiz planda: GitHub ortam onayları (required reviewers) kullanılamıyor. Sunucu (OPEN-1) henüz yok.

## Karar

- `release.yml` yalnız `v*` etiketiyle. İlk iş etiket = `VERSION` ve `CHANGES.md`'de o sürümün başlığı. Sonra `ci.yml` olduğu gibi çağrılır (`workflow_call`): PR'daki suite'in aynısı; yeşil olmadan imaj işi başlamaz.
- İmajlar: backend (panel ve widget derlemesi içinde, repoya commit'li), parser, reranker, postgres (pgBackRest'li). Her biri trivy ile taranır (düzeltilebilir HIGH/CRITICAL → durur), syft ile SPDX SBOM; ancak sonra GHCR'a itilir. Araçlar digest'le sabit konteynerler; Actions eylemleri SHA'yla.
- Digest'ler `release.env` olarak GitHub release'ine eklenir; dağıtım her zaman bu dosyadan (etiket değil, digest).
- Staging ve prod: SSH ile sunucudaki `deploy/release/deploy.sh`. Etiket uzak komuta girmeden önce `vX.Y.Z` kalıbıyla doğrulanır. Prod ayrı `release-promote.yml`, elle tetiklenir: onay adımı budur.
- `deploy.sh`: dosya tam dört satır, her biri `JUSTBOT_*_IMAGE=registry/ad@sha256:…` değilse reddeder (dışarıdan gelen dosya); yedek kontrol noktası → pull → migrate → up → `/health/deep`; başarısızsa önceki digest'ler. `rollback` tek komut. Şema geri alınmaz.

## Alternatifler

- Ortam onaylı tek iş akışı: ücretli plan ister; reddedildi.
- Her merge'de imaj: dakika tüketir ve "sürüm dağıtıma kesilir" ilkesine ters; reddedildi.
- Sunucuda imaj derlemek: digest'le izlenebilirlik ve tarama kaybolur; reddedildi.

## Sonuçlar

- `backend/tests/test_release.py` tetikleyiciyi, suite → imaj sırasını, tarama → itme sırasını, izinleri ve etiket doğrulamasını kilitler; `deploy.sh`'nin dosya doğrulamasını POSIX kabukta (CI) örneklerle ve rastgele metinle sınar. Yerelde Git Bash ile elle de denendi.
- Hat GitHub'da ilk `v*` etiketinde çalışacak; CI ödeme/dakika sorunu (#143) çözülmeden etiket atılmaz.
- Açık: sunucu, SSH kullanıcısı ve deploy anahtarı (OPEN-1); `CHANGES.md`'yi sürüm başlığına çeviren yardımcı yok (elle, PR'da).
