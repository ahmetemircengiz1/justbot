# Değişiklikler

Kullanıcıya dönük her değişiklik `## Yayımlanmamış` altına tek satır olarak eklenir. Yayımlanmış sürüm bölümleri kilitlidir (CON-052).

## Yayımlanmamış

- Belge parçaları aramaya girmeden önce enjeksiyon taramasından geçiyor; şüpheli parçalar silinmeden inceleme kuyruğuna düşüyor ve Editor ya da Owner onaylayana kadar aranmıyor.
- Belgeler madde bazlı parçalanıyor: her madde ayrı parça ve madde numarası taşıyor; mevzuat dışı metin başlıklara göre, tablolar ve SSS çiftleri bütün olarak bölünüyor; her parçanın başında belge › bölüm › madde bağlam başlığı var.
- Word (DOCX), HTML, Markdown ve düz metin belgeleri artık yapısıyla okunuyor: başlıklar (kalın başlık satırları dahil), numaralı listeler ve tablolar korunuyor; HTML'de menü ve alt bilgi gibi kalıp kısımlar atılıyor. Sayfada ya da belgede gizlenmiş metin (gizli öğeler, sıfır punto, Word'de gizli yazı, silinmiş revizyonlar) hiçbir zaman okunmuyor.
- Taranmış PDF'ler için OCR ve belge kalite raporu: metin katmanı olmayan sayfalar Türkçe+İngilizce OCR ile okunuyor ve OCR'lı olarak işaretleniyor; her belge için sayfa, OCR'lı sayfa, tablo ve madde sayısı ile uyarılar (okunamayan sayfa, düşük OCR güveni) çıkarılıyor; iyi yapılandırılmamış belgeler için daha iyi bir sürüm yükleme önerisi hazırlanıyor.
- PDF ayrıştırma: yüklenen PDF'lerin metni sayfa numarasıyla okunuyor; tablolar Markdown tabloya çevriliyor; her sayfada tekrar eden üst/alt bilgi ve sayfa numaraları atılıyor; satır sonunda bölünmüş kelimeler birleştiriliyor. Parolalı PDF ve 300 sayfadan uzun belge anlaşılır mesajla reddediliyor; bozuk dosya için yeni "dosya bozuk ya da okunamıyor" mesajı var; PDF içindeki JavaScript ve ekler hiç çalıştırılmıyor ya da okunmuyor.
- Metin normalizasyonu ve Türkçe katlama: belge metni ve sorular aynı işlemden geçiyor; görünmez ve yön değiştiren karakterler (gizli talimat kaçırmada kullanılan etiket karakterleri dahil) temizleniyor, `İ/I` Türkçe kurallarla küçültülüyor ve "ogrenci belgesi" gibi Türkçe karakter kullanmadan yazılan aramalar için katlanmış sürüm üretiliyor.
- Güvenli belge ayrıştırma kutusu: yüklenen belgeler internete ve veritabanına erişimi olmayan ayrı bir konteynerde, her biri kendi sürecinde ve belge başına 120 sn / 1 GB sınırıyla işleniyor; sınırı aşan belge anlaşılır bir hata koduyla (ör. zaman aşımı, belge çok büyük) başarısız oluyor, sistemin geri kalanı etkilenmiyor.
- Dosya yükleme ve kurum notları: Owner ve Editor bir bota PDF, DOCX, TXT, Markdown ya da HTML yükleyebiliyor (dosya başına 25 MB, kurum başına depolama kotası) ve Markdown not ekleyebiliyor; tür dosya adından değil içerikten belirleniyor, sahte uzantılı dosyalar ve arşiv bombaları reddediliyor; içerikte T.C. kimlik no ya da IBAN görünürse uyarı veriliyor; orijinal belge yalnız indirme olarak açılıyor.
- Belge işleme işleri: panelde işlerin durumu (sıradaki, işleniyor, bitti, başarısız) ve başarısızlık nedeni Türkçe/İngilizce görünüyor; çöken ya da takılan işler otomatik olarak yeniden deneniyor, aynı iş iki kez işlenmiyor.
- Yüklenen dosyalar için nesne deposu: dosyalar ayrı `objects` biriminde, kurum başına klasörde, sunucunun ürettiği rastgele adlarla saklanıyor (`OBJECT_STORE_ROOT`); bir kurum başka kurumun dosyasına erişemiyor, dosyaların üzerine yazılamıyor.
- Bot yönetimi: kurum üyeleri botları görüyor; Owner ve Editor taslak bot oluşturup düzenliyor (Türkçe uyumlu kısa ad, diller, örnek sorular, duyuru süresi, iletişim bilgisi); Owner botu yeniden doğrulama ve adını yazarak siliyor; destek personeli `metadata` izniyle bot listesini görüyor.
- İçerik veri modeli (botlar, kaynaklar, belgeler, sürümler, chunk'lar, işler): her tablo kiracı sınırında, kurumlar arası bağlantı veritabanında imkânsız; `metadata` destek izniyle açılan oturum belge içeriğini veritabanı düzeyinde de göremiyor.
- Denetim kaydı ekranı: Owner kaydı eylem, kişi ve tarihe göre süzüp sayfalayabiliyor, CSV/JSONL olarak dışa aktarabiliyor (yeniden doğrulamayla, kişisel veri olmadan); `manage.py audit-verify` zincirleri doğruluyor ve zincir başını dışarı yazıyor.
- Destek erişimi: Owner, belirli bir platform personeline kapsamı ve süresi (en çok 72 sa) belli izin veriyor ve iptal edebiliyor; personel yalnız geçerli izinle erişiyor, her erişim denetim kaydında ve Owner'a e-postayla bildiriliyor.
- Roller ve üyeler: kurum seçimi, Owner/Editor/Viewer yetkisi her istekte DB'den, üye listesi, davet/iptal, rol değiştirme ve çıkarma (yeniden doğrulama ve e-posta onayıyla), son Owner koruması; askıdaki kurumun paneli kapalı.
- Platform kapısı (`/platform/api`, IP allowlist, personel rolü): kurum oluşturma/onay/askıya alma, ilk Owner daveti; davetle katılım (72 sa, tek kullanımlık, alan adı kontrollü), kabulde e-posta doğrulaması; SMTP posta adaptörü ve geliştirme için Mailpit; `manage.py` ile ilk personel kurulumu.
- Zorunlu TOTP 2FA: ilk girişte kayıt, şifreli saklanan sır, tekrar oynatma koruması, 10 tek kullanımlık kurtarma kodu, hassas işlemler için 10 dakikalık yeniden doğrulama ve kod denemelerinde artan kilit.
- Panel girişi: e-posta + parola, IP başına 10/dk sınır, 5 hatalı denemede artan kilit (1/5/15/60 dk; var olmayan e-postada da aynı), Redis yoksa kapalı başarısız; Redis kayan pencere sınırlayıcısı.
- Panel oturumları: 15 dk erişim token'ı, her kullanımda dönen refresh token ve çalınma tespitinde ailenin iptali; `__Host-` çerezler, CSRF koruması, oturum listesi ve "tüm oturumlardan çık".
- Parola servisi: Argon2id (ölçülmüş parametreler), en az 12 karakter / en çok 128 bayt, en yaygın 100k sızmış parolaya karşı kontrol.
- Kimlik veri modeli: kullanıcılar, üyelikler, davetler, oturumlar, kurtarma kodları, platform personeli ve destek erişimi tabloları; satır düzeyi güvenlik ve sütun düzeyi yetkilerle.
- Varsayılan-reddet rota kapısı (staging/prod'da korumasız uçla açılış yok) ve tüm API'yi OpenAPI şemasından tarayan property testi.
- Docker Compose yığını (postgres, redis, migrate, api, worker): sertleştirilmiş konteynerler, `/health/deep` uçtan uca yeşil; iş kuyruğu taskiq.
- Sağlayıcı arayüzleri (LLM, embedding, reranker, e-posta, bot doğrulama) ve testler için deterministik sahte sürümleri; testlerde dış ağ soket seviyesinde kapalı.
- Veritabanı katmanı: üç ayrı rol (owner/app/maint), Alembic baseline, kiracı izolasyonu için Row-Level Security, yalnız eklemeye açık ve hash zincirli denetim kaydı.
- Backend iskeleti: ayarlar (zayıf secret reddi), JSON log + redaksiyon, problem+json hatalar, güvenlik başlıkları, `/health` ve `/health/deep`, allowlist'li dış HTTP istemcisi.
- Spec v1 (00–07) ve repo iskeleti: kural kapısı, kancalar, CI, PR şablonu.
- Kanca kurulumu ASCII dışı repo yollarında da çalışıyor (`scripts/install_hooks.py`); issue takibi GitHub'a taşındı.
