"""A deterministic Turkish retrieval set for RAG-030 (synthetic passages in the style of a student
regulation; no real user data). Each question names the passage it must find, and its kind:
`inflection` (suffixes the passage does not use), `ascii` (no Turkish letters) or `typo` (one
letter wrong, added or missing)."""

from __future__ import annotations

CORPUS: dict[str, tuple[str, str]] = {
    # key: (heading, text)
    "kayit": ("Kayıt yenileme", "MADDE 5 – Öğrenciler her yarıyıl başında akademik takvimde belirtilen tarihlerde kayıt yenileme işlemini öğrenci bilgi sistemi üzerinden yapar. Kayıt yenilemeyen öğrenci o yarıyıl ders alamaz."),
    "harc": ("Katkı payı ve öğrenim ücreti", "MADDE 6 – Katkı payı veya öğrenim ücreti, kayıt yenileme haftasının sonuna kadar bankaya yatırılır. Ücretini ödemeyen öğrencinin ders seçimi onaylanmaz."),
    "danisman": ("Akademik danışmanlık", "MADDE 7 – Her öğrenciye bölüm başkanlığınca bir akademik danışman atanır. Danışman, ders seçimini onaylar ve öğrenciye eğitim süreci boyunca rehberlik eder."),
    "devam": ("Derslere devam zorunluluğu", "MADDE 12 – Teorik derslerin en az yüzde yetmişine, uygulamalı derslerin en az yüzde seksenine devam zorunludur. Devamsızlık sınırını aşan öğrenci final sınavına giremez."),
    "butunleme": ("Bütünleme sınavı", "MADDE 18 – Dersten başarısız olan öğrenci, akademik takvimde ilan edilen tarihlerde bütünleme sınavına girebilir. Bütünleme notu final notunun yerine geçer."),
    "mazeret": ("Mazeret sınavı", "MADDE 19 – Sağlık raporu veya belgelenmiş haklı bir nedenle ara sınava katılamayan öğrenciye mazeret sınavı hakkı verilir. Başvuru, mazeretin bitiminden itibaren beş iş günü içinde dekanlığa yapılır."),
    "not": ("Harf notları ve katsayılar", "MADDE 21 – Başarı notları AA, BA, BB, CB, CC, DC, DD, FD ve FF harf notlarıyla gösterilir. AA notunun katsayısı dört, FF notunun katsayısı sıfırdır."),
    "ortalama": ("Genel not ortalaması", "MADDE 22 – Genel not ortalaması, alınan tüm derslerin kredileri ile katsayılarının çarpımları toplamının toplam krediye bölünmesiyle hesaplanır."),
    "yatay": ("Yatay geçiş", "MADDE 30 – Kurum içi ve kurumlar arası yatay geçiş başvuruları, Yükseköğretim Kurulu kontenjanları ilan edildikten sonra fakülte yönetim kurulunca değerlendirilir."),
    "cap": ("Çift anadal programı", "MADDE 33 – Genel not ortalaması en az üç olan ve bölümünün ilk yüzde yirmisinde bulunan öğrenciler çift anadal programına başvurabilir."),
    "staj": ("Zorunlu staj", "MADDE 36 – Öğrenciler mezuniyetten önce en az yirmi iş günü zorunlu staj yapar. Staj defteri, stajın bitiminden sonra bir ay içinde bölüm staj komisyonuna teslim edilir."),
    "izin": ("Kayıt dondurma", "MADDE 40 – Sağlık, askerlik veya ailevi nedenlerle öğrenciye en fazla iki yarıyıl kayıt dondurma izni verilebilir. İzinli geçen süre öğrenim süresinden sayılmaz."),
    "mezuniyet": ("Mezuniyet koşulları", "MADDE 44 – Programındaki tüm dersleri başaran, genel not ortalaması en az iki olan ve stajını tamamlayan öğrenci mezun olur. Diploma töreni bahar yarıyılı sonunda yapılır."),
    "diploma": ("Diploma ve geçici mezuniyet belgesi", "MADDE 45 – Diploma hazırlanıncaya kadar mezunlara geçici mezuniyet belgesi verilir. Diploma kaybında gazete ilanı ile ikinci nüsha talep edilir."),
    "burs": ("Burslar", "MADDE 50 – Başarı bursu, her yarıyıl sonunda bölümünde ilk üç sırada yer alan öğrencilere sekiz ay süreyle ödenir. İhtiyaç bursu başvuruları Sağlık Kültür ve Spor Dairesine yapılır."),
    "yurt": ("Yurt başvuruları", "MADDE 52 – Üniversite yurtlarına başvurular güz yarıyılı öncesinde çevrim içi yapılır. Yerleştirme, ailenin gelir durumu ve ikamet edilen ilin uzaklığına göre puanlanır."),
    "disiplin": ("Disiplin işlemleri", "MADDE 55 – Sınavda kopya çeken öğrenci hakkında disiplin soruşturması açılır. Soruşturma sonucunda kınama veya uzaklaştırma cezası verilebilir."),
    "ingilizce": ("İngilizce hazırlık sınıfı", "MADDE 58 – İngilizce hazırlık sınıfı muafiyet sınavından yetmiş ve üzeri puan alan öğrenciler doğrudan lisans programına başlar."),
    "kimlik": ("Öğrenci kimlik kartı", "MADDE 60 – Öğrenci kimlik kartını kaybeden öğrenci, öğrenci işleri daire başkanlığına dilekçe ile başvurarak yeni kart çıkarabilir."),
    "erasmus": ("Değişim programları", "MADDE 62 – Erasmus değişim programına başvuracak öğrencinin genel not ortalaması en az iki buçuk olmalı ve yabancı dil sınavından geçerli puan almalıdır."),
}

QUESTIONS: list[tuple[str, str, str]] = [
    # (question, expected key, kind)
    ("Kayıtlarımızı ne zaman yenileyeceğiz?", "kayit", "inflection"),
    ("kayit yenileme ne zaman yapiliyor", "kayit", "ascii"),
    ("kayıt yenilme nasıl yapılır", "kayit", "typo"),
    ("Katkı paylarını nereye yatırıyoruz?", "harc", "inflection"),
    ("ogrenim ucreti ne zamana kadar odenir", "harc", "ascii"),
    ("katki payi odenmezse ne olur", "harc", "ascii"),
    ("Danışmanlarımızı kim atıyor?", "danisman", "inflection"),
    ("akademik danisman ders secimini onayliyor mu", "danisman", "ascii"),
    ("Derslerdeki devamsızlıklarımın sınırı nedir?", "devam", "inflection"),
    ("devamsizlik siniri asilirsa finale girilir mi", "devam", "ascii"),
    ("devam zorunlulugu yüzde kaç", "devam", "ascii"),
    ("Bütünlemelere hangi öğrenciler girebiliyor?", "butunleme", "inflection"),
    ("butunleme notu finalin yerine gecer mi", "butunleme", "ascii"),
    ("bütünlme sınavı tarihleri", "butunleme", "typo"),
    ("Mazeretlerimizi nereye bildirmeliyiz?", "mazeret", "inflection"),
    ("saglik raporu ile mazeret sinavi", "mazeret", "ascii"),
    ("mazaret sınavı başvurusu", "mazeret", "typo"),
    ("Harf notlarının katsayıları nelerdir?", "not", "inflection"),
    ("FF notunun katsayisi kac", "not", "ascii"),
    ("Genel ortalamalarımız nasıl hesaplanıyor?", "ortalama", "inflection"),
    ("genel not ortalamasi hesaplama", "ortalama", "ascii"),
    ("ortalma nasıl hesaplanır", "ortalama", "typo"),
    ("Yatay geçişlerde başvurular ne zaman değerlendiriliyor?", "yatay", "inflection"),
    ("kurumlar arasi yatay gecis basvurusu", "yatay", "ascii"),
    ("yatay geçş kontenjanı", "yatay", "typo"),
    ("Çift anadallara kimler başvurabiliyor?", "cap", "inflection"),
    ("cift anadal icin ortalama sarti", "cap", "ascii"),
    ("Stajlarımızı kaç gün yapacağız?", "staj", "inflection"),
    ("staj defteri ne zaman teslim edilir", "staj", "ascii"),
    ("zorunlu stja kaç iş günü", "staj", "typo"),
    ("Kaydımı dondurabilir miyim?", "izin", "inflection"),
    ("kayit dondurma izni kac yariyil", "izin", "ascii"),
    ("kayıt dondrma nedenleri", "izin", "typo"),
    ("Mezuniyetimiz için hangi koşullar gerekiyor?", "mezuniyet", "inflection"),
    ("mezun olmak icin ortalama kac olmali", "mezuniyet", "ascii"),
    ("Diplomamı kaybedersem ne yapmalıyım?", "diploma", "inflection"),
    ("gecici mezuniyet belgesi nereden alinir", "diploma", "ascii"),
    ("diplma ikinci nüsha", "diploma", "typo"),
    ("Başarı burslarını kimler alabiliyor?", "burs", "inflection"),
    ("ihtiyac bursu basvurusu nereye yapilir", "burs", "ascii"),
    ("Yurtlarımızdaki yerleştirmeler nasıl yapılıyor?", "yurt", "inflection"),
    ("universite yurdu basvurusu ne zaman", "yurt", "ascii"),
    ("yurd başvuruları", "yurt", "typo"),
    ("Kopya çekenlere hangi cezalar veriliyor?", "disiplin", "inflection"),
    ("disiplin sorusturmasi kopya", "disiplin", "ascii"),
    ("İngilizce hazırlıktan nasıl muaf oluyoruz?", "ingilizce", "inflection"),
    ("hazirlik muafiyet sinavi puani", "ingilizce", "ascii"),
    ("Kimlik kartlarımı kaybettim, ne yapmalıyım?", "kimlik", "inflection"),
    ("ogrenci kimlik karti kaybi", "kimlik", "ascii"),
    ("erasmus başvursu için ortalama", "erasmus", "typo"),
]

assert len(QUESTIONS) == 50
assert all(key in CORPUS for _, key, _ in QUESTIONS)
