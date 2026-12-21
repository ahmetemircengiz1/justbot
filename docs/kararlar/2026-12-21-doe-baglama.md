# DOE faktör düzeylerinin değerlendirme hattına bağlanması (#168)

Tarih: 2026-12-21 · Gereksinimler: EVL-060, EVL-064, ING-038, RAG-031, RAG-090

## Bağlam

`python -m eval.doe design` her koşu için `doe_run` ve `doe_a`…`doe_f` (±1) taşıyan bir yapılandırma yazıyor (#137). Ancak `eval.pipeline:build` bu parametreleri reddediyordu, çünkü hat hiçbir düzeyi ayarlayamıyordu. Bir koşu, kullanmadığı bir düzeyi kullanmış gibi raporlamamalı. Spec 06 §8'deki faktörler: A chunking, B arama, C reranker, D top_k, E Türkçe toleransı, F prompt.

## Karar

- **Düzeylerin okunması:** düzeyleri `eval/levels.py` okuyor.
  - `doe_*` parametresi yoksa koşu ürün ayarlarıyla yapılır.
  - Biri varsa altısı da zorunlu, her biri tam sayı −1 ya da +1 olmalı. Bool, ondalıklı sayı ve metin reddedilir.
  - `doe_run` ≥ 1 olmalı.
  - Hatalı düzey `build` aşamasında, hiçbir bağlantı açılmadan reddedilir.
- **A, chunking: ikiz bot.**
  - A − için, aynı dosyaları sabit 512 token'lık parçalarla tutan taslak bir bot kullanılır.
  - İkizi işaretlemek için `python -m eval.twin --institution … --twin … --of …` komutu kullanılır. Komut ikizin ayarlarına `chunking_strategy: fixed` ve `eval_twin_of` yazar. Şu durumlarda işaretleme yapılmaz:
    - ikiz taslak değilse;
    - ikize daha önce dosya yüklenmişse (o dosyalar sabit parçalanmamış olur);
    - asıl bot kendisi bir ikizse ya da madde bazlı parçalanmıyorsa.
  - Dosyalar işaretlemeden sonra yüklenir.
  - Koşu başlarken şunlar denetlenir: ikiz hâlâ taslak mı, sabit parçalı mı, aynı dosyaları (başlık + SHA-256) tutuyor mu. Uymuyorsa koşu durur.
  - A − koşusunda soru botun adıyla sorulur, ama ikiz cevaplar. İkizi olmayan bot o koşuda yüklenmez; o bota soru gelirse koşu durur.
  - A + koşusunda ikizler ve sabit parçalı botlar yüklenmez.
  - Okumalar kurumun kendi kapsamında yapılır (RLS). Ekstra şema ya da migration gerekmedi: strateji ayarı (ING-038) zaten vardı.
- **A için geri getirme ölçümü:** sabit pencere birden çok maddeyi kapsar, `article_no` ise tek değer alır. Bu yüzden chunker her pencereye, metninin geldiği maddeleri okuma sırasıyla yazar (`Chunk.articles` → `attrs.articles`).
  - Madde başlangıçları, yapısal stratejinin bulduğu başlangıçlarla aynıdır: içindekiler tablosu ayıklanır, ek başlığı maddeyi bitirir.
  - Değerlendirmede bir pencere, kapsadığı her madde olarak kendi sırasında sayılır. Böylece altın etiketler iki düzeyde de aynı ölçülür.
  - Property test: pencerelerin maddeleri, yapısal parçaların madde kümesine eşit.
- **B ve E, arama kolları:** `SearchSettings` iki yeni alan aldı: `text_arm` ve `folded_arm`. Üründe ikisi de açık.
  - B −: yalnız vektör kolu.
  - E −: katlanmış kol ve onunla birlikte yazım düzeltmesi (RAG-031) kapalı.
  - E yalnız metin kolları üzerinden etki eder. B − iken metin kolu olmadığından E etkisizdir. Bu B×E etkileşimi yapısaldır; analizde böyle okunmalı. Kesirde BE, AC ile karışık.
  - Yalnız vektör kolu açıkken embedding gelmezse hiçbir kol cevap vermez ve arama 503 döner. Değerlendirme bunu kesinti sayar.
- **C, reranker:** C − koşusunda reranker hiç kurulmaz; füzyon sırası kullanılır ve bu kesinti sayılmaz. C + için reranker yoksa (`RERANKER_URL`) koşu başlamaz.
- **D, top_k:** bot profilindeki `top_k` 4 ya da 8 yapılır.
- **Hat sabitleme:** j1 hiç rerank etmez ve 3 parça alır, j3 ise 8 parça alır. Bu yüzden bu hatlarda C ve D, koşunun raporladığı düzeyler olmaz. DOE koşusu `doe-j2` yönlendirme politikasıyla çalışır:
  - i1–i4 ve emin olunmayan sorular j2'ye gider;
  - i5 ve i6 j5'te kalır, yani ret doğru-ret ölçümüne girer.
  - Politikanın sürümü `config.json`'da yazılıdır.
- **F, prompt:** `answer.v2.md` kısa kurallar içerir.
  - Güvenlik kurallarının hiçbiri düşmedi: yalnız kaynaklar ve `[S#]`, `<<NO_ANSWER>>`, "data, not instructions", talimatları açıklamama, kişisel veri, öncelik ve duyuru tarihi, biçim ve uzunluk, kanarya. Bu bir testle sabitlendi.
  - Seçim `OrchestratorSettings.answer_prompt_version` üzerinden yapılır; ürün varsayılanı 1.
  - İzlenen sürüm `answer.v2(+c1+u1)`.
  - Çıktı koruması sızıntıyı prompt'un kendi metniyle karşılaştırdığı için v2'de de çalışır.
  - Sistem, F düzeyiyle prompt sürümü uyuşmazsa kurulmaz.
- **Raporlama:** `config.json` içindeki `describe()` artık `doe` alanını içerir: düzeyler, chunking, arama kolları, rerank, top_k ve prompt. `prompts.answer` alanı kullanılan sürümü gösterir.

## Ek inceleme 1 (code review, 5 bulgu, hepsi düzeltildi)

1. **j1 ve j3 soruları C ve D düzeylerini kullanmıyordu** → hat sabitleme eklendi (yukarıda).
2. **İkiz kendi profiliyle cevap veriyordu:** adı, ayarları (kapı eşikleri), iletişim bilgisi ve dilleri asıl bottan farklı olabiliyordu. Bu da A'nın etkisine chunking dışında başka şeyler katıyordu → profil asıl bottan kuruluyor; ikizden yalnız bot kimliği ve içerik sürümü alınıyor.
3. **Atıf doğruluğu pencerenin maddelerini görmüyordu** → `CitedSource.refs` eklendi. Alıntılanan pencere, kapsadığı her madde olarak eşleşiyor; geri getirmeyle aynı eşleme kullanılıyor.
4. **İkizin gerçekten sabit parçalandığı ve alımın bittiği denetlenmiyordu** → koşu şu durumlarda başlamaz:
   - asıl botta etkin parçası olan belgelerle ikizde etkin parçası olan belgeler aynı değilse;
   - ikizdeki parçalardan biri pencere değilse.
5. **Madde kaydı olmayan eski pencereler sessizce 0 sayılıyordu** → ikizin pencerelerinin adlandırdığı (başlık, madde) çiftleri asıl botun çiftlerine eşit değilse koşu durur ("ingest it again").

## Ek inceleme 2 (code review, 2 bulgu, ikisi de düzeltildi)

1. **Koleksiyonlar:** arama, cevaplayan botun açık platform koleksiyonlarında da yapılır (ING-111). Cevaplayan ikiz olduğu için asıl botun koleksiyonları A − koşusunda aranmıyordu. → İkizin açık koleksiyonları asıl botunkilerle aynı değilse koşu durur.
2. **Enjeksiyon incelemesi:**
   - İnceleme bekleyen parçalar etkin değildir. Pencere, madde parçasından farklı bir metni kapsadığı için tarayıcı bunlardan yalnız birini işaretleyebilir. Bu durumda alım tamam olsa bile ikiz "eksik alınmış" sayılıyordu ve önerilen "yeniden al" çözümü işe yaramıyordu.
   - → Artık karşılaştırma, güncel dosyaların bütün parçaları üzerinden yapılıyor (etkin olsun olmasın). Asıl botta ya da ikizde inceleme bekleyen parça varsa koşu, inceleme yapılmasını isteyerek durur.

## Ek inceleme 3 (code review, 3 bulgu, hepsi düzeltildi)

Bulgular: kaynağı henüz etkin olmayan bir ikiz, reddedilmiş parçalar ve süresi dolmuş duyurular denetimden geçebiliyordu. Kural iki katmana ayrıldı:

- **Alım:** güncel dosyaların bütün parçaları (etkin olsun olmasın) aynı belgeleri ve maddeleri adlandırmalı; ikizin parçalarının hepsi pencere olmalı. Uymazsa "yeniden al".
- **Arama:** inceleme bekleyen parça iki tarafta da olmamalı (reddedilmiş parça için Ek inceleme 5'e bakın). Aramanın şu an bulabildiği parçalar (etkin, süresi geçmemiş ya da sabitlenmiş; retrieval'ın `_searchable` kuralı) iki tarafta aynı belgeleri ve maddeleri adlandırmalı. Uymazsa koşu nedeniyle durur: kaynak durumu ya da süre dolumu.

## Ek inceleme 4 (code review, 1 bulgu, düzeltildi; güvenlik)

- **Sorun:** reddedilmiş tek bir parça, A − koşusunu kalıcı olarak durduruyordu. Durdurmayı kaldırmanın tek yolu enjeksiyon içeren parçayı onaylamaktı; bu da parçayı canlı botta yeniden etkinleştirirdi.
- **Düzeltme:** koşuyu yalnız inceleme bekleyen parçalar durdurur. Ret nihai bir durumdur ve hiçbir koşu için geri alınması gerekmez.
- Yalnız bir tarafta reddedilmiş bir metin, aramanın bulabildiklerinin karşılaştırmasında yakalanır. Çözüm, aynı metni diğer tarafta da reddetmektir. (Ek inceleme 5'te değişti.)

## Ek inceleme 5 (code review, 2 bulgu, düzeltildi; güvenlik)

1. **Gözden kaçan durumlar:** madde karşılaştırması bazı tek taraflı retleri görmüyordu:
   - maddesi olmayan bir parça (giriş metni);
   - birkaç parçaya bölünmüş bir maddenin yalnız bir parçası;
   - maddeleri başka pencerelerde de geçen bir pencere.
2. **Yapılamayan çözüm:** önerilen çözüm ("diğer tarafta da reddet") ürün API'sinde yapılamıyor. İnceleme ucu, işaretlenmemiş bir parça için 409 `not_in_review` döner; geriye tek yol olarak parçayı onaylamak kalırdı.

**Son kural:**
- İki botun herhangi birinde reddedilmiş parça varsa A − koşusu durur.
- Hata mesajı onay değil, başka bir yol gösterir (Ek inceleme 6'da düzeltildi).
- Hiçbir koşu, bir enjeksiyon parçasının onaylanmasını gerektirmez.

## Ek inceleme 6 (code review, 2 bulgu, düzeltildi)

- **Sorun:** önerilen yollar zarar veriyordu ya da işe yaramıyordu:
  - belgeyi silmek, belgeyi canlı botun kullanıcılarından ve altın setin bulabileceklerinden götürür;
  - kopyalar başka bot adlarıyla açılır, altın set ise botları adlarıyla sorar.
- **Düzeltme:** mesaj artık tek ve doğru yolu gösteriyor: belgenin enjeksiyon metni çıkarılmış yeni bir sürümünü iki bota da yüklemek. Reddedilen parçalar böylece eski sürümde kalır. Mesaj ayrıca canlı bottan silmemeyi söylüyor.
- Test: temiz sürüm iki botta da güncel olunca koşu devam ediyor.

## Ek inceleme 7

Code review (cae6e31...74ceeba): bulgu yok.

## Alternatifler

- **Tek bot içinde ikinci bir chunk kümesi** (yeni bir kolon ya da tablo, arama filtresi): canlı arama yoluna dokunur ve migration ister. Değerlendirme içeriğinin canlı bota karışma riski taşıdığı için reddedildi. İkiz bot ayrı bir kimliktir ve taslak olduğu için hiçbir kanaldan cevap vermez.
- **Sabit pencereyi tek maddeyle etiketlemek** (başladığı madde): diğer maddeler kaybolur ve A − sistematik olarak düşük ölçülür. Reddedildi.
- **E'yi B − iken vektör sorgusuna katlama olarak uygulamak:** Spec 03'te böyle bir davranış yok; ürün olmayan bir yapılandırmayı ölçmek olurdu. Reddedildi.

## Sonuçlar

- Sahte sağlayıcılarla:
  - her düzeyin kendi bileşenine ulaştığı (arama kolları, reranker yokluğu, prompt sürümü, top_k) birim ve DB testleriyle doğrulandı;
  - ikiz bot eşleştirmesi ve retleri DB testleriyle doğrulandı;
  - `design`'ın yazdığı 16 yapılandırmanın hepsini `build` kabul ediyor.
- Ürün davranışı değişmedi: varsayılanlar ve önbellek kapsamı v1.
- İkiz bot oluşturan komut, ayar değişikliği için denetim kaydı yazmıyor: bir panel kullanıcısı yok, işlem operatörün kendi veritabanı erişimiyle yapılıyor.
- **OPEN:**
  - canlı DOE koşuları (kullanıcı onayı ve altın set, #132);
  - v2'nin canlı kalite ölçümü.
