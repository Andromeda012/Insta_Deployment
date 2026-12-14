#!/usr/bin/env python3
"""Global Kapak Katalog Fabrikası — HTML/CSS + Playwright Katalog Sayfa Dizgi Motoru.

Her kapak serisi için baskıya/dijitale hazır 2 sayfalık A4 katalog spread'i üretir:
  - Sol Sayfa (Çift Sayfa No): Tam sayfa kitchen_scene.png + sol üst logo + sol alt sayfa no
  - Sağ Sayfa (Tek Sayfa No) : Dikey seri adı, renk bilgisi, lake/membran notu, işaretli bitiş kutucukları,
                               4'lü teknik render + kapaklara hizalı ölçü/isim çizgileri + sağ alt sayfa no
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import BRAND_NAME, DOOR_SPECS, FOOTER_DISCLAIMER, LOGO_PATH

FALLBACK_COORDS = {
    "boy_kapak": {"x_min": 0.22, "x_max": 0.43, "y_min": 0.08, "y_max": 0.92, "y_mid": 0.50},
    "camli_kapak": {"x_min": 0.56, "x_max": 0.77, "y_min": 0.08, "y_max": 0.37, "y_mid": 0.225},
    "cekmece": {"x_min": 0.54, "x_max": 0.79, "y_min": 0.44, "y_max": 0.53, "y_mid": 0.485},
    "standart_kapak": {"x_min": 0.56, "x_max": 0.77, "y_min": 0.63, "y_max": 0.92, "y_mid": 0.775},
}


def encode_image_data_uri(path: Path) -> str:
    if not path.exists():
        return ""
    ext = path.suffix.lower().lstrip(".")
    mime = "image/png" if ext == "png" else ("image/jpeg" if ext in {"jpg", "jpeg"} else f"image/{ext}")
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_callout_svg(coords: dict) -> str:
    """studio_doors.png üzerindeki 4 kapağa hizalı teknik isim & ölçü çizgilerini (3:4 SVG) oluşturur."""
    pieces = coords.get("pieces") or FALLBACK_COORDS

    def pt(key: str) -> dict:
        return pieces.get(key) or FALLBACK_COORDS[key]

    boy = pt("boy_kapak")
    cam = pt("camli_kapak")
    cek = pt("cekmece")
    std = pt("standart_kapak")

    # 3:4 oranlı SVG uzayı (750 x 1000) -> 3:4 görsel kutusunda sıfır yazı uzaması/büzülmesi
    W_SVG = 750.0
    H_SVG = 1000.0
    lines: list[str] = []

    # 1. Boy Kapak (sol tarafta, etiketi ölçü çizgisinin tamamen soluna alınmış)
    bx_line = max(58, int(boy["x_min"] * W_SVG) - 22)
    by1, by2, by_mid = int(boy["y_min"] * H_SVG), int(boy["y_max"] * H_SVG), int(boy["y_mid"] * H_SVG)
    lines.append(
        f'<line x1="{bx_line}" y1="{by1}" x2="{bx_line}" y2="{by2}" stroke="#1E293B" stroke-width="1.5"/>'
        f'<line x1="{bx_line - 6}" y1="{by1}" x2="{bx_line + 12}" y2="{by1}" stroke="#1E293B" stroke-width="1.4"/>'
        f'<line x1="{bx_line - 6}" y1="{by2}" x2="{bx_line + 12}" y2="{by2}" stroke="#1E293B" stroke-width="1.4"/>'
        f'<line x1="{bx_line - 12}" y1="{by_mid}" x2="{bx_line}" y2="{by_mid}" stroke="#1E293B" stroke-width="1.4"/>'
        f'<circle cx="{bx_line}" cy="{by_mid}" r="3.2" fill="#1E293B"/>'
        f'<g transform="translate({max(20, bx_line - 34)}, {by_mid}) rotate(-90)">'
        f'  <text x="0" y="0" text-anchor="middle" font-size="17" font-weight="700" fill="#0F172A">{html.escape(DOOR_SPECS["boy_kapak"]["tr_label"])}</text>'
        f'  <text x="0" y="17" text-anchor="middle" font-size="12.5" font-weight="500" fill="#64748B">{html.escape(DOOR_SPECS["boy_kapak"]["en_label"])}</text>'
        f'</g>'
    )

    # 2-4. Sağ sütundaki 3 parça (Camlı, Çekmece, Kapak)
    right_specs = [
        ("camli_kapak", cam, DOOR_SPECS["camli_kapak"]),
        ("cekmece", cek, DOOR_SPECS["cekmece"]),
        ("standart_kapak", std, DOOR_SPECS["standart_kapak"]),
    ]
    for _key, box, spec in right_specs:
        rx_edge = int(box["x_max"] * W_SVG)
        rx_line = min(618, rx_edge + 20)
        ry1, ry2, ry_mid = int(box["y_min"] * H_SVG), int(box["y_max"] * H_SVG), int(box["y_mid"] * H_SVG)
        lines.append(
            f'<line x1="{rx_line}" y1="{ry1}" x2="{rx_line}" y2="{ry2}" stroke="#1E293B" stroke-width="1.5"/>'
            f'<line x1="{rx_edge + 6}" y1="{ry1}" x2="{rx_line + 6}" y2="{ry1}" stroke="#1E293B" stroke-width="1.3"/>'
            f'<line x1="{rx_edge + 6}" y1="{ry2}" x2="{rx_line + 6}" y2="{ry2}" stroke="#1E293B" stroke-width="1.3"/>'
            f'<line x1="{rx_line}" y1="{ry_mid}" x2="{rx_line + 14}" y2="{ry_mid}" stroke="#1E293B" stroke-width="1.3"/>'
            f'<circle cx="{rx_line}" cy="{ry_mid}" r="3.2" fill="#1E293B"/>'
            f'<text x="{rx_line + 20}" y="{ry_mid - 3}" text-anchor="start" font-size="17" font-weight="700" fill="#0F172A">{html.escape(spec["tr_label"])}</text>'
            f'<text x="{rx_line + 20}" y="{ry_mid + 15}" text-anchor="start" font-size="12.5" font-weight="500" fill="#64748B">{html.escape(spec["en_label"])}</text>'
        )

    return (
        '<svg class="callout-svg" viewBox="0 0 750 1000" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">'
        + "\n".join(lines)
        + "</svg>"
    )


def render_catalog_html(meta: dict, out_dir: Path) -> str:
    kitchen_path = out_dir / "kitchen_scene.png"
    if not kitchen_path.exists():
        # ComfyUI atlandıysa önce Blender 3B ön-giydirme sahnesini, o yoksa ham şablonu kullan
        precomp = out_dir / "kitchen_precomp.png"
        fallback_room = Path((meta.get("room_assets") or {}).get("image_path", ""))
        if precomp.exists():
            kitchen_path = precomp
        elif fallback_room.exists():
            kitchen_path = fallback_room
        else:
            kitchen_path = out_dir / "studio_doors.png"

    studio_path = out_dir / "studio_doors.png"
    coords_path = out_dir / "layout_coords.json"
    coords = json.loads(coords_path.read_text(encoding="utf-8-sig")) if coords_path.exists() else {}

    kitchen_uri = encode_image_data_uri(kitchen_path)
    studio_uri = encode_image_data_uri(studio_path)
    logo_uri = encode_image_data_uri(LOGO_PATH)

    finishes = meta.get("finishes") or {}
    check_rows = [
        ("Parlak", bool(finishes.get("parlak", False))),
        ("Soft Touch", bool(finishes.get("soft_touch", True))),
        ("Hareli", bool(finishes.get("hareli", False))),
    ]
    checks_html = "".join(
        f'<div class="finish-item">'
        f'  <span class="check-box {"checked" if checked else ""}">{"✓" if checked else ""}</span>'
        f'  <span>{html.escape(label)}</span>'
        f"</div>"
        for label, checked in check_rows
    )

    page_left = int(meta.get("page_left_number", 6))
    page_right = int(meta.get("page_right_number", page_left + 1))
    series_name = str(meta.get("series_name", "özel seri 1"))
    model_code = str(meta.get("model_code", "GKM-101"))
    color_name = str(meta.get("color_name", "soft gri"))
    color_hex = str(meta.get("color_hex", "#D8DCE0"))
    callout_svg = build_callout_svg(coords)

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <title>{html.escape(model_code)} — {html.escape(series_name)} Katalog</title>
  <style>
    @page {{
      size: A4 portrait;
      margin: 0;
    }}
    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }}
    html, body {{
      width: 210mm;
      background: #ffffff;
      font-family: "Segoe UI", "Montserrat", "Helvetica Neue", Arial, sans-serif;
      color: #0F172A;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}
    .catalog-page {{
      position: relative;
      width: 210mm;
      height: 297mm;
      overflow: hidden;
      page-break-after: always;
      background: #ffffff;
    }}
    .catalog-page:last-child {{
      page-break-after: auto;
    }}

    /* ── SOL SAYFA (SANAL MUTFAK SHOWROOM) ───────────────────────────── */
    .left-kitchen-bg {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      object-fit: cover;
      object-position: center;
    }}
    .left-logo-badge {{
      position: absolute;
      top: 12mm;
      left: 12mm;
      background: rgba(255, 255, 255, 0.92);
      backdrop-filter: blur(6px);
      padding: 3.5mm 5mm;
      border-radius: 3mm;
      box-shadow: 0 4mm 12mm rgba(15, 23, 42, 0.16);
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }}
    .left-logo-badge img {{
      height: 16mm;
      width: auto;
      display: block;
    }}
    .page-number-left {{
      position: absolute;
      left: 12mm;
      bottom: 10mm;
      background: rgba(15, 23, 42, 0.78);
      color: #ffffff;
      font-size: 11pt;
      font-weight: 700;
      letter-spacing: 0.08em;
      padding: 2mm 4.5mm;
      border-radius: 2mm;
    }}

    /* ── SAĞ SAYFA (TEKNİK SUNUM) ────────────────────────────────────── */
    .right-sheet {{
      display: grid;
      grid-template-columns: 48mm 1fr;
      padding: 14mm 10mm 14mm 12mm;
      height: 100%;
      gap: 3mm;
      background: #ffffff;
    }}
    .meta-column {{
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      border-right: 0.35mm solid #E2E8F0;
      padding-right: 6mm;
      height: 100%;
    }}
    .model-code-pill {{
      display: inline-block;
      align-self: flex-start;
      background: #1B2A4A;
      color: #ffffff;
      font-size: 9.5pt;
      font-weight: 700;
      letter-spacing: 0.14em;
      padding: 1.8mm 3.5mm;
      border-radius: 1.2mm;
    }}
    .vertical-title-wrap {{
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: flex-start;
      padding: 6mm 0;
    }}
    .vertical-series-title {{
      writing-mode: vertical-rl;
      transform: rotate(180deg);
      font-size: 36pt;
      font-weight: 800;
      line-height: 1.05;
      letter-spacing: 0.03em;
      color: #1B2A4A;
      text-transform: lowercase;
    }}
    .meta-footer-specs {{
      display: flex;
      flex-direction: column;
      gap: 4mm;
    }}
    .color-row {{
      display: flex;
      align-items: center;
      gap: 2.8mm;
    }}
    .color-swatch {{
      width: 6.5mm;
      height: 6.5mm;
      border-radius: 1.5mm;
      border: 0.35mm solid #94A3B8;
      background: {html.escape(color_hex)};
      flex-shrink: 0;
    }}
    .color-name {{
      font-size: 13pt;
      font-weight: 700;
      color: #334155;
      text-transform: lowercase;
    }}
    .disclaimer-note {{
      font-size: 8.5pt;
      line-height: 1.45;
      color: #475569;
      padding-top: 2.5mm;
      border-top: 0.3mm solid #E2E8F0;
    }}
    .finishes-list {{
      display: flex;
      flex-direction: column;
      gap: 2.4mm;
      margin-top: 1mm;
    }}
    .finish-item {{
      display: flex;
      align-items: center;
      gap: 2.5mm;
      font-size: 9.5pt;
      font-weight: 600;
      color: #1E293B;
    }}
    .check-box {{
      width: 4.5mm;
      height: 4.5mm;
      border: 0.4mm solid #334155;
      border-radius: 0.8mm;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-size: 8.5pt;
      font-weight: 800;
      line-height: 1;
      color: #ffffff;
      background: #ffffff;
    }}
    .check-box.checked {{
      background: #1B2A4A;
      border-color: #1B2A4A;
    }}

    /* Orta/Sağ 4'lü teknik render + hizalı çizgi katmanı */
    .doors-stage {{
      position: relative;
      display: flex;
      align-items: center;
      justify-content: center;
      width: 100%;
      height: 100%;
    }}
    .doors-frame {{
      position: relative;
      width: 100%;
      aspect-ratio: 3 / 4;
      max-height: 256mm;
    }}
    .doors-render-img {{
      width: 100%;
      height: 100%;
      object-fit: contain;
      display: block;
    }}
    .callout-svg {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      pointer-events: none;
    }}
    .right-footer-bar {{
      position: absolute;
      right: 12mm;
      bottom: 9mm;
      display: flex;
      align-items: center;
      gap: 4mm;
      font-size: 8.5pt;
      color: #64748B;
      letter-spacing: 0.08em;
    }}
    .page-number-right {{
      font-size: 11pt;
      font-weight: 800;
      color: #1B2A4A;
      border-left: 0.35mm solid #CBD5E1;
      padding-left: 3.5mm;
    }}
  </style>
</head>
<body>
  <!-- SOL SAYFA: SANAL MUTFAK ORTAMI -->
  <section class="catalog-page" id="page-left">
    <img class="left-kitchen-bg" src="{kitchen_uri}" alt="{html.escape(series_name)} Mutfak Sahnesi" />
    {f'<div class="left-logo-badge"><img src="{logo_uri}" alt="Global Kapak" /></div>' if logo_uri else ''}
    <div class="page-number-left">{page_left:02d}</div>
  </section>

  <!-- SAĞ SAYFA: TEKNİK 4'LÜ KAPAK SUNUMU -->
  <section class="catalog-page" id="page-right">
    <div class="right-sheet">
      <aside class="meta-column">
        <div class="model-code-pill">{html.escape(model_code)}</div>
        <div class="vertical-title-wrap">
          <div class="vertical-series-title">{html.escape(series_name)}</div>
        </div>
        <div class="meta-footer-specs">
          <div class="color-row">
            <span class="color-swatch"></span>
            <span class="color-name">{html.escape(color_name)}</span>
          </div>
          <p class="disclaimer-note">{html.escape(FOOTER_DISCLAIMER)}</p>
          <div class="finishes-list">
            {checks_html}
          </div>
        </div>
      </aside>

      <div class="doors-stage">
        <div class="doors-frame">
          <img class="doors-render-img" src="{studio_uri}" alt="{html.escape(series_name)} 4'lü Kapak Seti" />
          {callout_svg}
        </div>
      </div>
    </div>

    <div class="right-footer-bar">
      <span>{html.escape(BRAND_NAME)}</span>
      <span class="page-number-right">{page_right:02d}</span>
    </div>
  </section>
</body>
</html>
"""


def build_series_catalog_pdf(series_json_path: Path, out_dir: Path) -> Path:
    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    html_str = render_catalog_html(meta, out_dir)

    html_path = out_dir / "catalog_spread.html"
    pdf_path = out_dir / f"{meta['series_slug']}.pdf"
    left_png = out_dir / "page_left.png"
    right_png = out_dir / "page_right.png"
    html_path.write_text(html_str, encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 794, "height": 1123}, device_scale_factor=2)
            page.goto(html_path.resolve().as_uri(), wait_until="load")
            page.pdf(
                path=str(pdf_path),
                format="A4",
                print_background=True,
                margin={"top": "0mm", "right": "0mm", "bottom": "0mm", "left": "0mm"},
                prefer_css_page_size=True,
            )
            # Sayfa bazlı yüksek çözünürlüklü PNG önizlemeleri
            page.locator("#page-left").screenshot(path=str(left_png))
            page.locator("#page-right").screenshot(path=str(right_png))
        finally:
            browser.close()

    print(f"[CatalogPDF] Çift sayfa PDF üretildi: {pdf_path}")
    return pdf_path


def main() -> None:
    parser = argparse.ArgumentParser(description="HTML/CSS + Playwright Katalog Dizgi Üreticisi")
    parser.add_argument("--series-json", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()
    build_series_catalog_pdf(Path(args.series_json), Path(args.out_dir))


if __name__ == "__main__":
    main()
