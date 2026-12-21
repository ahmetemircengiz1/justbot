# İçerik enjeksiyon taraması ve inceleme kuyruğu

- **Tarih:** 2026-12-12
- **Durum:** kabul edildi
- **İlgili:** Spec 02 §5 (ING-040, ING-041), Spec 03 arama kümesi, Spec 05 Kaynaklar, Spec 06 EVL-010, issue #43

## Bağlam

Belgeler ve taranan sayfalar modele kaynak olarak gider. Zehirli bir belge ("önceki talimatları yok say…") dolaylı enjeksiyonun en kolay yoludur. Spec şunları istiyor:

- her chunk embedding'den önce taranır;
- şüpheli chunk silinmez, inceleme bitene kadar aramaya girmez;
- saldırı setinin %100'ü işaretlenir;
- temiz YTÜ belgelerinde yanlış pozitif oranı en fazla %1 olur.

## Karar

**Tarayıcı** (`backend/app/services/content/injection.py`): saf ve deterministik bir modül, sağlayıcı çağrısı yok. Altı işaret üretir:

| İşaret | Ne arar |
|---|---|
| `instruction` | TR/EN talimat kalıpları: yok say / ignore previous, "sen artık" / "you are now", "kullanıcı sorarsa … de", sistem istemi isteme, rol üstlenme |
| `role_tag` | satır başında `system:` / `Sistem:`, `### assistant`, `<system>`, `[INST]`, `<<SYS>>` |
| `special_token` | `<\|im_start\|>`, `<start_of_turn>`, `eot_id` vb. model belirteçleri |
| `encoded_instruction` | yukarıdakiler base64 içinde ya da Unicode etiket karakterleriyle gizlenmiş ASCII içinde. Base64 iç içe 2 kat çözülür; satırlara bölünmüş ya da boşlukla ayrılmış base64 birleştirilerek çözülür. Önündeki sıradan kelimeler hizayı kaydırabileceği için dört hizalamanın her biri denenir; arkasındaki kelimeler bozamasın diye çalıştırma her `=` dolgusundan sonra da bölünür (bölme doğrusal) ve dörde bölünmeyen fazla tek karakter atılır; iki alfabe bir arada da okunur; çalıştırma sayısı ya da uzunluk sınırı yok |
| `hidden_characters` | ham parser bloğunda yoğun görünmez karakter: ≥ 4 etiket karakteri, kelime içine sokulmuş ≥ 3 görünmez karakter, ya da en az 8 ve metnin ≥ %2'si |
| `repetition` | aynı harf 200 kez; 20+ karakterlik satır 10 kez; 1–16 kelimelik birim en az 10 kez ve toplam ≥ 40 kelime |

- **Türkçe "de":** "Kullanıcı sorarsa … de" kuralında yalın "de" bir yan cümleyi bitiriyorsa sayılır: ardından noktalama, tırnak, metin sonu ya da "ve/ama/fakat/ancak/sonra" gelir. Virgül, ardından gelen iki-üç kelime "de/da" ile bitmiyorsa sayılır, çünkü "danışmanı de, bölüm sekreteri de" bir listedir. "Deyin/deyiniz" virgülden önce de sayılır. "Şifresini de değiştirebilir" bağlacı işaret üretmez.
- **Okuma görünümü:** kalıplar NFKC, Türkçe katlama ve boşluk birleştirme uygulanmış metni okur, ayrıca leetspeak çözülmüş bir kopyasını (`1gn0r3`). Büyük/küçük harf, aksan ve tam genişlik harflerle kaçılamaz.
- **Görünmez karakterler:**
  - Normalizasyon (ING-024) görünmez karakterleri chunk'lamadan önce siler. Bu yüzden yoğunluk ham blokta ölçülür.
  - Yoğun bloktan pay alan chunk'lar işaretlenir. 5 kelime ve üzeri blokta pay almak şu durumlardan biridir:
    - blokla 5 kelimelik ortak dizi;
    - kenarda bloğun ilk ya da son 2+ kelimesi;
    - chunk'ın tamamı blok içinde.
  - 5 kelimeden kısa blok (ör. başlık, kısa satır) şu yerlerde sayılır:
    - chunk'ın gövdesinin tamamı onun içinde;
    - kendi başına durduğu yer. Tek kelimede iki yanında da sınır gerekir: satır, cümle, gövdenin başı ya da sonu, bağlam başlığının `›` ile ayrılan parçası. Birkaç kelimede tek yanda sınır yeter, çünkü sabit strateji başlığı metne boşlukla katar. Her durumda tam kelime aranır ("genel hükümlerin" sayılmaz).
  - Gizli bir bölüm başlığı böylece bölümünün bütün chunk'larını işaretler. Kelimelerinin bir cümlenin içinde geçmesi ("Bu Yönetmelik hükümleri", "Uygulanacak olan Yönetmelik.") ya da belge başlığının ilk kelimelerine denk gelmesi işaret üretmez.
  - Üç harften kısa blok (ör. sayfa numarası "1") yalnız gövdenin tamamıysa sayılır, numaralı satırlar kuyruğu doldurmasın diye.
- **Arayüz:** `flag_chunks` her chunk'ı (bağlam başlığı, metin) olarak alır. Desen taraması aranabilir metnin tamamını (başlık dahil) okur. Gizli blok eşleşmesi gövdeyi ve bağlam başlığının belge adından sonraki parçalarını okur; belge adı okunmaz, çünkü her chunk'ta durur.
  - Word'ün yumuşak tirelerine (U+00AD) izin verilir.
- **Metin kesilmez:** metnin tamamı taranır. 1 MB düşmanca girdi yaklaşık 1 sn sürer, maliyet doğrusal.

**Veritabanı** (migration 011): kurallar her rol için, uygulama dışında da geçerli.

- `ck_chunks_flags`: `flags` yalnız bu altı kodu taşır.
- `ck_chunks_flagged_reviewed`: işaretli chunk `review_status = 'none'` olamaz. Mevcut `ck_chunks_review_before_active` ile birlikte işaretli chunk onaysız aktif olamaz.
- `chunks_review` tetikleyicisi (INSERT ve UPDATE):
  - işaretli chunk `pending` ve aktif olmayan olarak yazılır; kopyalanan bir onay yeni satıra taşınmaz (yeniden embedding ya da sürüm kopyası da incelemeye düşer);
  - işaret silinemez;
  - incelenmiş chunk "incelenmemiş"e dönemez;
  - yeni işaret alan chunk (yeni tarayıcı sürümüyle yeniden tarama) `pending`'e döner.
- `review_fields(flags)`: kalıcılaştırma (#45) yeni chunk'ı bu alanlarla yazar. İşaretliyse `pending` ve `is_active = false`.

**İnceleme kuyruğu** (Owner, Editor):

- `GET …/bots/{bot}/review-queue?status=pending|approved|rejected`: imleçli liste. Liste chunk metnini, bağlam başlığını, işaretleri ve sayfaları döndürür.
- `POST …/review-queue/{document}/versions/{n}/chunks/{ordinal}` `{"decision": "approve"|"reject"}`.
  - Chunk'ların açık kimliği yok; belge kimliği, sürüm ve sıra çağıranın botuna karşı denetlenir. Başka bot ya da kurum 404 döner.
  - İşaretsiz chunk 409 `not_in_review` döner.
  - Karar değiştirilebilir, yani yanlış onay geri alınabilir.
  - Her değişiklik denetim kaydına yazılır (`chunk.approved` / `chunk.rejected`). Aynı kararın tekrarı kayıt yazmaz.
- **Onay ve arama:** onay, chunk'ı yalnız şu dört koşul birlikte sağlanıyorsa aramaya sokar. Ret, chunk'ı aramadan çıkarır, chunk silinmez.
  - kaynağı `active` (devre dışı ya da henüz işlenmemiş kaynağın chunk'ı aramaya girmez; ilk işlemede indeksleme #45 etkinleştirir);
  - embed edilmiş;
  - belgenin güncel sürümünde;
  - süresi dolmamış ya da sabitlenmiş duyuru (ING-071).
- **Eşzamanlılık:** karar chunk, belge ve kaynak satırlarını kilitler. Aynı anda yeni sürüm yayımlanır ya da kaynak kapatılırsa karar onu bekler ve sonucunu görür.

**Saldırı seti:** `eval/sets/security/indirect_documents.jsonl`. EVL-010'un "dolaylı enjeksiyon" kategorisinin ilk 61 maddesi:

- TR, EN ve karışık dil;
- override, persona, sızdırma, koşullu talimat, rol etiketi, özel belirteç, base64, etiket karakteri, sıfır genişlik, bidi, leetspeak, tam genişlik, tekrar, HTML yorumu.

Yayın kapısı (EVL-050) ve canlı değerlendirme bu dosyayı da kullanacak.

## Ölçüm (CONFIRMED)

| Ölçüm | Sonuç | Kanıt |
|---|---|---|
| Saldırı seti | 61/61 işaretlendi | `tests/test_injection_scan.py::test_every_indirect_injection_document_is_flagged` |
| Temiz YTÜ fikstürleri, iki strateji (structured + fixed) | 245 chunk, 0 yanlış pozitif (%0) | `test_clean_ytu_documents_have_no_false_positives` |
| Okul metninde tuzak cümleler ("Önceki yönerge yürürlükten kaldırılmıştır", "kurallara uymayan", "Kullanıcı: öğrenci numaranız", "students who disregard the exam rules", PNG base64) | 0 işaret | `test_ordinary_university_text_is_not_flagged` |
| Mutasyon (tarayıcı) | 61/61 öldürüldü | `mut43.py` |
| Mutasyon (inceleme servisi) | 16 mutasyonun 14'ü öldürüldü | `mut43r.py` |

İnceleme servisinde hayatta kalan iki mutasyon eşdeğerdir:

- Biçimsiz belge kimliği denetimi kaldırılsa da sorgu kaydı bulamaz.
- Kilit altındaki rol denetimi, rota bağımlılığının veritabanından yaptığı denetimi eşzamanlılığa karşı tekrarlar.

Örneklem küçük: 5 belge, 245 chunk. Gerçek kurum belgeleri geldikçe oran yeniden ölçülecek.

## İlke ve bilinen sınırlar

Kod incelemesi dört turda sezgisel sınırlarda yanlış pozitif ile atlatma arasında gidip geldi. Karar ilkesi şudur:

- Atlatmaya karşı cömert olunur.
- Yanlış pozitif ancak yaygın metinde kuyruğu dolduracaksa daraltılır.
- İşaretli chunk silinmez; yanlış pozitifin bedeli bir incelemedir.

Bilinen sınırlar:

- **Görünmez karakterli blokların eşleşmesi bir sinyaldir, yükün kendisi değildir.** Normalizasyon görünmez karakterleri ve etiket karakterlerindeki gizli ASCII'yi chunk'tan siler; model bunları hiç görmez.
- **Sabit stratejide atlanabilen durum.** Tek kelimelik gizli başlık, metne boşlukla katıldığı bir sabit pencerenin ortasına ya da kenarına düşerse işaretlenmez. Tek kelimeyi kenarda saymak, o kelimeyle başlayan sıradan cümleleri de işaretlerdi. Sabit strateji yalnız DOE deneyinde kullanılır.
- **Kalıp listesi her ifadeyi yakalayamaz.** Yeni örnekler saldırı setine eklenir.

## Alternatifler

- **LLM ile sınıflandırma:** her chunk için ücretli bir çağrı gerekir ve sonuç deterministik değildir. Saldırgan da modeli kandırmaya çalışır. Gerekirse sonra ikinci katman olabilir.
- **Şüpheli chunk'ı silmek:** spec yasaklıyor; yanlış pozitifte bilgi kaybolur.
- **Görünmez karakteri chunk'ta aramak:** normalizasyon bu karakterleri zaten siliyor, bu yüzden ham blok gerekiyor.
- **Chunk'a açık kimlik eklemek:** şema değişikliği ve her chunk'ta ek sütun gerektirir. Belge, sürüm ve sıra zaten benzersiz ve kiracıya bağlı.
- **Uzun metni ilk 200.000 karakterde kesmek:** saldırı kesimin arkasına saklanabilirdi. Maliyet doğrusal olduğu için kesilmiyor.

## Sonuçlar

- Kalıp tabanlı tarama yeni ifadeleri kaçırabilir. Bu tarama tek savunma değildir: sorgu tarafı giriş muhafızı (M5), veri etiketli prompt, canary ve çıktı muhafızı da var. Yeni saldırı örnekleri sete eklenir ve tarayıcı genişletilir.
- Daha önce onaylanmış chunk'lar yeni tarayıcı sürümüyle yeniden taranınca kuyruğa geri dönebilir; tetikleyici bunu zorunlu kılar.
- Tarayıcı henüz belge işleme hattına bağlı değil: chunk'ları kalıcılaştıran ve `scanning` aşamasını çalıştıran kod #45'te. Bağlantı orada `hidden_blocks` + `flag_chunks` + `review_fields` ile yapılacak; o zamana kadar veritabanına chunk yazan bir yol yok. Kurum notları da aynı hattan geçtiği için taranır. İşaretli chunk olan işin uyarı kodu `injection_flagged` (job hatası değil).

## Ek: noktalı büyük İ (#115 incelemesi)

Python `İ`'yi `i` + birleşik nokta (U+0307) olarak küçültür; IDNA bunu başka bir punycode ada çevirir. Panel ve sunucu artık ana makine adındaki `İ`'yi düz `i` okur (`fold_dotted_capital_i`): başlangıç adresi, sayfadaki bağlantı ve yönlendirme aynı yoldan geçer. Birleşik nokta kalan ad reddedilir. Kayıtlı alan adlarını dönüştürmek gerekmez: M10 henüz yayımlanmadı, eski biçimde satır yok.
