# Paneli yerelde çalıştırmak

Panel, backend'in `/admin` yolundan sunulan derlenmiş bir sayfa (`backend/app/static/panel`). Kaynak `panel/` altında.

## Derleme ve test

```bash
npm --prefix panel ci --ignore-scripts
npm --prefix panel run check     # tsc
npm --prefix panel run lint      # eslint, uyarı yok
npm --prefix panel run test -- --run
npm --prefix panel run build     # backend/app/static/panel'i yeniden yazar; commit'leyin
```

CI derlemeyi yeniden yapıp commit'lenen çıktıyla karşılaştırıyor; kaynağı değiştirip derlemeyi commit'lemeyi unutursanız kırmızı olur.

## Tarayıcıda açmak

- Panel yalnız `PUBLIC_PANEL_ORIGIN`'in host'unda açılır; başka host 404 alır.
- Tek backend portuyla denemek için `.env`'de `PUBLIC_PANEL_ORIGIN=http://localhost:8000` verin ve `http://localhost:8000/admin/` adresini açın.
- Çerezler `__Host-` önekli ve `Secure`; tarayıcılar `localhost`'ta bunu http üzerinde de kabul ediyor.
- İlk girişte iki adımlı doğrulama kurulumu zorunlu; bir doğrulama uygulaması hazır olsun.
