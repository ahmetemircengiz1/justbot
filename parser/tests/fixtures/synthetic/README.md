# Sentetik test belgeleri

| Dosya | Nasıl üretildi |
|---|---|
| `taranmis-yonerge-ornegi.pdf` | `tests/pdf_fixtures.py::scanned_pdf` ile parser test imajında (DejaVu Sans, 300 dpi, gri tonlu JPEG, metin katmanı yok). Uydurma bir yönerge metni; gerçek bir belge değildir. |

`*.snapshot.json` OCR çıktısının altın kopyasıdır; Tesseract sürümüne bağlıdır, yalnız parser test imajında karşılaştırılır (`PARSER_UPDATE_SNAPSHOTS=1` ile yeniden üretilir).
