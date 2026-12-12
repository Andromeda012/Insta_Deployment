# Global Kapak — Otomatik Kapak Katalog Fabrikası (RTX 5070 Ti Yerel İş İstasyonu)

Bu proje; 3D kapak modellerinden (`.stl` / `.glb`) **hiçbir JSON veya sayfa numarası ayarı gerektirmeden** uçtan uca:
1. **Blender Headless** ile 4'lü teknik kapak renderı (`studio_doors.png`) + ControlNet haritaları (`depth_map.png`, `canny_map.png`),
2. **Yerel ComfyUI API (Flux.1 Dev FP8 + ControlNet Depth & Canny)** ile maskeli sanal mutfak showroom görseli (`kitchen_scene.png`),
3. **HTML/CSS + Playwright Chromium** ile çift/tek sayfa dizgili 2 sayfalık spread PDF ve sonunda birleşik `Global_Kapak_Katalog_2026.pdf`

üreten tam otomatik yerel üretim hattıdır.

---

## Hızlı Kurulum (Yalnızca RTX 5070 Ti Şirket Bilgisayarında)

1. `1_KURULUM_KATALOG_FABRIKASI.bat` dosyasına çift tıklayın.
   - Python `.venv` + `requirements.txt` + Playwright Chromium kurulur.
   - Blender 4.x/5.x yoksa Blender 4.2 LTS portable indirilir.
   - `C:\ComfyUI\ComfyUI_windows_portable\ComfyUI\models\` altına Flux.1 Dev (FP8), CLIP-L, T5-XXL FP8 ve Flux ControlNet Union ağırlıkları indirilir.

---

## Sıfır-JSON Kullanım Kuralı (Yalnızca 3D Model + Klasör Adı)

`input_series/` altına seri koduyla yeni bir klasör açmanız yeterlidir:

```text
input_series/
├── GKM-101_Ozel-Seri-1/      <-- Klasör adından Model Kodu ("GKM-101") + Seri Adı ("ozel seri 1") okunur
│   └── kapak.stl             <-- Tek dosya konursa Blender CNC çerçeveyi koruyarak 4 parçayı otomatik üretir!
└── GKM-102_Klasik-Seri/
    ├── boy_kapak.stl         <-- Veya 4 parça ayrı ayrı da konabilir (.stl / .glb)
    ├── camli_kapak.stl
    ├── cekmece.stl
    └── standart_kapak.stl
```

* İsteğe bağlı olarak bir seri için özel renk, yüzey bitişi (`parlak`, `soft_touch`, `hareli`), oda şablonu veya sayfa başlangıcı belirtmek isterseniz aynı klasöre opsiyonel `meta.json` koyabilirsiniz; **koymazsanız `config.py` varsayılanları (Soft Gri `#D8DCE0`, Soft Touch, döngüsel mutfak şablonları ve otomatik sayfa numaraları `06-07, 08-09...`) uygulanır.**

---

## Çalıştırma Komutları

- **Tek Tıkla Üretim:** `2_URET_KATALOG_PDF.bat`
- **Komut Satırından:**
  ```powershell
  python run_catalog_pipeline.py
  python run_catalog_pipeline.py --series GKM-101_Ozel-Seri-1 --force
  python run_catalog_pipeline.py --skip-comfy   # Yalnızca Blender + PDF yerleşimini test etmek için
  python run_catalog_pipeline.py --only-pdf     # Mevcut görsellerden yalnızca PDF sayfalarını yenilemek için
  ```

---

## Çıktılar (`output_series/`)

- `output_series/<seri>/studio_doors.png` — Beyaz fonda 4'lü teknik kapak renderı
- `output_series/<seri>/depth_map.png` & `canny_map.png` — ControlNet 3D haritaları
- `output_series/<seri>/kitchen_scene.png` — Sanal mutfak showroom giydirmesi
- `output_series/<seri>/page_left.png` & `page_right.png` — Çift/Tek sayfa önizlemeleri
- `output_series/<seri>/<seri>.pdf` — Seri özel 2 sayfalık PDF
- `output_series/Global_Kapak_Katalog_2026.pdf` — Tüm serilerin birleştirilmiş baskı/dijital kataloğu
