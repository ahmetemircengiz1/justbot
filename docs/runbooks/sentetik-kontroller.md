# Sentetik kontroller (OPS-033)

Saatte bir, sunucudaki `deploy/synthetic/probe.py` dışarıdan bir ziyaretçinin geçtiği yoldan (Cloudflare → Caddy → api) üç kontrol yapar:

| Kontrol | Ne | Başarısız olursa |
|---|---|---|
| `headers` | api `/health` ve panel `/admin` güvenlik başlıklarıyla (HSTS, nosniff, CSP `frame-ancestors`, Referrer-Policy) dönüyor; sürüm bildiren `Server`/`X-Powered-By` yok | `SyntheticCheckFailed` (P2) |
| `chat` | sentetik kurum A'nın `chat` anahtarı kendi botuna sabit bir soru sorar; cevap ya da kasıtlı ret gelir (önbellekten: neredeyse bedava) | `SyntheticCheckFailed` (P2) |
| `isolation` | aynı anahtar sentetik kurum B'nin botunu sorar; **cevap (2xx) sızıntıdır** | `SyntheticIsolationFailed` (P1) |
| `isolation_reach` | o soru bot aramasına ulaşıp 404 aldı mı; 401 (döndürülmüş anahtar), 429, 5xx, kenar hatası ya da cevapsızlık hiçbir şey kanıtlamaz. B'nin anahtarı verildiyse B'nin botu kendi anahtarıyla da sorulur ve cevap vermelidir (yoksa 404 yalnız botun yok olduğunu söyler) | `SyntheticCheckFailed` (P2) |

Betik hiç çalışmazsa `SyntheticStale` (P3). Sonuçlar node-exporter'ın textfile dizinine yazılır (`justbot_synthetic_check_ok{check}`, `justbot_synthetic_last_run_timestamp_seconds`).

## Kurulum (staging ve prod, bir kez)

1. Panelde iki sentetik kurum aç: `Sentetik A`, `Sentetik B` (gerçek kurumlarla karışmasın diye adları böyle). Her birine tek bir küçük, herkese açık belgeyle bir bot kur ve yayınla. Sorunun cevabı A'nın belgesinde olsun (B'nin anahtarı da kullanılacaksa B'ninkinde de).
2. A için, ayrıca B için, kapsamı **yalnız `chat`** olan birer kurum API anahtarı (`sk_…`) oluştur. B'nin anahtarı isteğe bağlıdır ama önerilir: onsuz B'nin botu yayından kalkarsa sonda bunu göremez. B'nin belgesine de aynı sorunun cevabını koy: B'nin kendi sorusu da önbellekten cevaplanır (ret önbelleğe alınmaz, her saat yeniden ödenirdi).
3. Ortam dosyası, yalnız root okur:
   ```bash
   sudo install -m 0600 -o root -g root /dev/null /etc/justbot/synthetic.env
   sudoedit /etc/justbot/synthetic.env
   ```
   İçerik (değerler buraya, başka hiçbir yere yazılmaz):
   ```
   API_HOST=api.ornek.edu.tr
   PANEL_HOST=panel.ornek.edu.tr
   JUSTBOT_SYNTHETIC_KEY=sk_...
   JUSTBOT_SYNTHETIC_BOT=<A'nın bot kimliği>
   JUSTBOT_SYNTHETIC_OTHER_BOT=<B'nin bot kimliği>
   # B'nin anahtarı (isteğe bağlı; yorum ayrı satırda: systemd satır sonu yorumunu değerin parçası sayar)
   JUSTBOT_SYNTHETIC_OTHER_KEY=sk_...
   BACKUP_TEXTFILE_DIR=/var/lib/node-exporter
   ```
4. Metrik dizini root'un olmalı (birim yetki aşamaz: `CapabilityBoundingSet=` boş):
   ```bash
   sudo install -d -o root -g root -m 0755 /var/lib/node-exporter
   ```
5. Zamanlayıcı:
   ```ini
   # /etc/systemd/system/justbot-synthetic.service
   [Unit]
   Description=justbot synthetic checks (OPS-033)
   After=network-online.target
   Wants=network-online.target

   [Service]
   Type=oneshot
   EnvironmentFile=/etc/justbot/synthetic.env
   ExecStart=/usr/bin/python3 /srv/justbot/deploy/synthetic/probe.py
   TimeoutStartSec=5min
   NoNewPrivileges=yes
   ProtectSystem=strict
   ProtectHome=yes
   PrivateTmp=yes
   PrivateDevices=yes
   ProtectKernelTunables=yes
   ProtectKernelModules=yes
   ProtectControlGroups=yes
   RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
   CapabilityBoundingSet=
   ReadWritePaths=-/var/lib/node-exporter

   # /etc/systemd/system/justbot-synthetic.timer
   [Unit]
   Description=justbot synthetic checks, hourly

   [Timer]
   OnCalendar=hourly
   RandomizedDelaySec=5min
   Persistent=true

   [Install]
   WantedBy=timers.target
   ```
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now justbot-synthetic.timer
   sudo systemctl start justbot-synthetic.service   # ilk koşu hemen
   journalctl -u justbot-synthetic -n 20             # synthetic_done headers=ok chat=ok isolation=ok
   ```

## Notlar

- Anahtar hiçbir çıktıda görünmez; betik yalnız kontrol adını ve durum kodunu yazar.
- Sentetik kurumların kullanımı küçük ama sayılır: bütçeleri düşük tutulur (ör. aylık 200 000 token). Önbellek ilk sorudan sonra cevabı ücretsiz verir.
- Anahtar döndürülürse (`anahtar-sizintisi.md`) yenisini ortam dosyasına yaz; eskisi iptal olunca `chat` ve `isolation_reach` 401 ile düşer (P2), izolasyon alarmı (P1) çalmaz.
- Her saat ayrı bir son kullanıcı (`end_user_ref` saatle değişir) olarak sorar; soru hakkı (varsayılan 6 saatte 10) elle tekrarlanan koşularla dolmaz. Aynı saat içinde çok sayıda elle koşu yine 429 verebilir.
- Sentetik trafik gerçek trafik gibi kaydedilir: A'nın raporlarında ve kullanımında, platform metriklerinde (istek, gecikme, önbellek) saatte bir sohbet görünür. Ret önbelleğe alınmaz: sorunun cevabı A'nın belgesinde olmalı.
- Redirect izlenmez, sertifika doğrulanır: kenar HTTP'ye ya da başka bir hosta yönlendirirse kontrol başarısız olur.
