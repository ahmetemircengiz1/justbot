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

## Ek inceleme 1: 8 bulgu (yedekleme ve sürüm hattı birlikte), düzeltildi

- `if start && healthy` içinde `set -e` kapanıyordu: başarısız pull/migration `up`'a gidiyordu. Adımlar `&&` ile zincirli.
- İmaj digest'leri `.env`'den çıkınca yedek betikleri compose'u başlatamıyordu: sunucudaki her komut tek sarmalayıcıdan (`deploy/compose.sh`: `.env` + `current.env` + prod dosyaları); runbook komutları da.
- Geri dönüş yeni sürümün compose dosyalarıyla çalışıyordu: her sürümün commit'i `current.ref`'te; geri dönüş önce o commit'e geçer. Betik bu yüzden kendi kopyasından çalışır.
- Staging'i geçmemiş sürüm prod'a alınabiliyordu: promote, etiketin release koşusundaki staging işinin `success` olduğunu denetler.
- Güvenlik duvarı kuralı tek IP'ye izin veriyordu: DNS + güncel `ipset` (ya da ad tabanlı çıkış vekili) ve ardından `pgbackrest check`.
- Herhangi bir daldaki `v*` etiketi sürüm üretebiliyordu: etiketli commit `main`'de olmalı.
- Sunucu özel GHCR imajlarını çekemezdi: runbook'a `read:packages` token'lı `docker login` eklendi.
- İlk dağıtım hattan yapılamıyordu: `current.env` yoksa ilk dağıtım sayılır, yedek kontrol noktası atlanır.

## Ek inceleme 2: 4 bulgu, düzeltildi

- Eski betikle dağıtılmış sunucuda `current.ref` yoktu ve kopyalama sessizce durduruyordu: yalnız varsa kopyalanır; yoksa geri dönüş hedefi yok sayılır.
- `back()` `&&` listesinde çağrıldığı için içinde `set -e` geçersizdi: adımlar zincirli; başarısız checkout geri dönüş sayılmaz.
- İki denetim etiketli commit'in kendi iş akışında olduğundan o commit'te silinebilirdi: promote yalnız `main`'den çalışır ve release koşusunun commit'inin `main`'de olduğunu kendisi denetler. Korunan etiket kuralları özel depoda ücretli (runbook'ta not).
- "İlk dağıtım" `current.env`'den çıkarılıyordu; başarısız ilk dağıtım sonraki denemeyi kilitlerdi: ilk sağlıklı dağıtım `deployed` yazar, kontrol noktası ondan sonra zorunlu.

## Ek inceleme 3: 2 bulgu

- Eski betikle dağıtılmış sunucuda `deployed` olmadığı için kontrol noktası atlanırdı: uygulanmaz, bu betikten önce hiçbir sunucuya dağıtım yapılmadı (henüz sürüm yok); o duruma bakan ölü dal kaldırıldı.
- Promote, koşunun commit'ini denetliyor ama sunucu etiketi checkout ediyordu (etiket sonradan taşınabilir): etiket hâlâ o commit'i göstermeli, sunucu etiketi değil doğrulanmış commit'i (`$SHA`; staging'de `$GITHUB_SHA`) checkout eder.

## Ek inceleme 4: 2 bulgu, düzeltildi

- Elle geri yazılmış durum dizininde `current.ref` eksikse dağıtım yedekten sonra yarıda kalıyordu: iki dosya da yedekten önce denetlenir, eksikse `deploy_failed reason=incomplete_state`.
- `release.env` sürüm varlığından indiriliyordu; varlık staging'den sonra değiştirilebilir: release koşusu onu artefakt olarak da saklar (90 gün), staging ve promote yalnız koşunun artefaktını kullanır. Promote bu yüzden 90 gün içinde yapılır.
