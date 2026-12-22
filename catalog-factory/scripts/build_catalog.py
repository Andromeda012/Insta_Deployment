#!/usr/bin/env python3
"""Global Kapak Katalog Fabrikası — Evrensel Kare Format (210×210 mm) HTML/CSS + Playwright PDF Motoru.

Desteklediği şablonlar:
  - Şablon A (2 Kare Sayfa) : Tek modelin N varyasyonu (özelleştirilebilir A4-kare dizgi) + Gerçekçi Mutfak Sahnesi
  - Şablon B (1 Kare Sayfa) : Çoklu Model Grid (varsayılan 4 model yan yana, Kod + Ölçü)
  - Şablon C (1 Kare Sayfa) : Mimari Odak / Davlumbaz (Model + Uyumlu Kapaklar + Yakın Odak Mutfak)
  - Şablon D (1 Kare Sayfa) : Teknik Grid (Rozetler, Kulplar, Aksesuarlar milimetrik zemin üzerinde)

Özel veya kaydedilmiş tüm `templates/layouts/*.json` alt şablonlarıyla %100 WYSIWYG uyumludur.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import math
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import (
    BRAND_NAME,
    CATALOG_PAGE_MM,
    COMFY_PRINT_ENHANCE_CONFIG,
    FOOTER_DISCLAIMER,
    LOGO_PATH,
    MIN_VARIATIONS_FOR_KITCHEN_PAGE,
    TEMPLATES_LAYOUTS_DIR,
    VARIATION_SPECS,
)
from utils.series_loader import canonical_template_type

# Yalnızca HTML attribute içinde güvenli (tek tırnaklı) editoryal font yığınları
SAFE_FONT_STACKS = {
    "Plus Jakarta Sans": "'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif",
    "Cormorant Garamond": "'Cormorant Garamond', Georgia, 'Times New Roman', serif",
    "Segoe UI": "'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif",
    "Bahnschrift": "Bahnschrift, 'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif",
    "Georgia": "'Cormorant Garamond', Georgia, 'Times New Roman', serif",
    "Times New Roman": "'Times New Roman', Georgia, serif",
    "Trebuchet MS": "'Plus Jakarta Sans', 'Trebuchet MS', 'Segoe UI', Arial, sans-serif",
    "Consolas": "Consolas, 'Courier New', monospace",
}


def _build_embedded_font_face_css() -> str:
    """catalog-factory/assets/fonts altındaki WOFF2 fontları çevrimdışı PDF için @font-face olarak bağlar."""
    fonts_dir = LOGO_PATH.parent / "fonts"
    if not fonts_dir.exists():
        return ""
    css_chunks: list[str] = []
    for css_name in ("plus-jakarta-sans.css", "cormorant-garamond.css"):
        css_file = fonts_dir / css_name
        if not css_file.exists():
            continue
        raw = css_file.read_text(encoding="utf-8", errors="ignore")
        for woff in fonts_dir.glob("*.woff2"):
            raw = raw.replace(f"url('{woff.name}')", f"url('{woff.resolve().as_uri()}')")
        css_chunks.append(raw)
    return "\n".join(css_chunks)


def encode_image_data_uri(path: Path, print_jpeg_quality: int = 0) -> str:
    if not path or not path.exists() or not path.is_file():
        return ""
    if int(print_jpeg_quality or 0) > 0:
        try:
            import io
            from PIL import Image

            with Image.open(path) as im:
                rgb = im.convert("RGB")
                buf = io.BytesIO()
                rgb.save(
                    buf,
                    format="JPEG",
                    quality=max(75, min(98, int(print_jpeg_quality))),
                    subsampling=0,
                    optimize=True,
                )
            return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            pass
    ext = path.suffix.lower().lstrip(".")
    mime = "image/png" if ext == "png" else ("image/jpeg" if ext in {"jpg", "jpeg"} else f"image/{ext}")
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def encode_kitchen_logo_data_uri(path: Path) -> str:
    """Logo çevresindeki boş beyaz kenarları kırparak mutfak köşesinde zarif ve kompakt görünmesini sağlar."""
    if not path or not path.exists() or not path.is_file():
        return ""
    try:
        import io
        from PIL import Image

        im = Image.open(path).convert("RGBA")
        px = im.load()
        w, h = im.size
        min_x, min_y, max_x, max_y = w, h, -1, -1
        for y in range(h):
            for x in range(w):
                r, g, b, a = px[x, y]
                if a > 20 and (r < 245 or g < 245 or b < 245):
                    if x < min_x:
                        min_x = x
                    if x > max_x:
                        max_x = x
                    if y < min_y:
                        min_y = y
                    if y > max_y:
                        max_y = y
        if max_x > min_x and max_y > min_y:
            pad = max(4, int(round(min(max_x - min_x, max_y - min_y) * 0.04)))
            im = im.crop((max(0, min_x - pad), max(0, min_y - pad), min(w, max_x + pad + 1), min(h, max_y + pad + 1)))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return encode_image_data_uri(path)


def font_css(name: str | None) -> str:
    clean = str(name or "Plus Jakarta Sans").strip()
    return SAFE_FONT_STACKS.get(clean, SAFE_FONT_STACKS["Plus Jakarta Sans"])


def resolve_semantic_slot_indices(layout: dict, items: list[dict], custom_override: bool = False) -> dict:
    """a_4lu_standart gibi rol tanımlı alt şablonlarda kullanıcının eklediği satır sırasından bağımsız olarak
    Boy Kapak -> Boy yuvaya, Camlı -> Camlı yuvaya, Çekmece -> Çekmece yuvasına, Standart -> Kapak yuvasına eşlenir."""
    if custom_override or not items:
        return layout
    elements = list(layout.get("elements") or [])
    role_slots = [e for e in elements if isinstance(e, dict) and e.get("kind") == "piece_slot" and e.get("slot_role")]
    if not role_slots:
        return layout

    def _matches_role(it: dict, role: str) -> bool:
        vt = str(it.get("variation_type") or "").lower()
        if role == "boy_kapak":
            return vt == "boy_kapak"
        if role == "glazed":
            return "cam" in vt or bool(it.get("is_glazed"))
        if role == "drawer":
            return vt in {"cekmece", "dar_cekmece"}
        if role == "standard":
            return vt in {"kapak", "standart_kapak", "sag", "sol"}
        return False

    used: set[int] = set()
    assigned: dict[str, int] = {}
    for sl in role_slots:
        role = str(sl.get("slot_role") or "")
        for idx, it in enumerate(items):
            if idx not in used and _matches_role(it, role):
                assigned[str(sl.get("id"))] = idx
                used.add(idx)
                break
    for sl in role_slots:
        sid = str(sl.get("id"))
        if sid not in assigned:
            for idx in range(len(items)):
                if idx not in used:
                    assigned[sid] = idx
                    used.add(idx)
                    break
    for sl in role_slots:
        sid = str(sl.get("id"))
        if sid in assigned:
            sl["slot_index"] = assigned[sid]
    layout["elements"] = elements
    return layout


_PROGRAMMATIC_TITLES = {
    "B1": "STANDART KAPAKLAR",
    "B2": "BOY KAPAKLAR",
    "B3": "CAMLI KAPAKLAR",
    "C2": "DAVLUMBAZLAR",
    "D1": "ROZETLER",
    "D2": "KULPLAR",
}


def build_programmatic_layout(tpl_type: str, items: list[dict], meta: dict) -> dict:
    """B1/B2/B3 (2x2, 2+3 ve dikey 1xN çoklu-renk vitrin) ile C2/D1/D2 için dinamik kare sayfa düzeni kurar."""
    t = canonical_template_type(tpl_type)
    has_page_no = int(meta.get("page_left_number", meta.get("page_start_number", 0)) or 0) > 0
    n = max(1, len(items))
    slot_indices = list(range(len(items)))

    if t in {"B1", "B2", "B3", "C2", "D1"}:
        elements: list[dict] = [
            {
                "id": "el_logo",
                "kind": "image",
                "source": "logo",
                "trim_logo": True,
                "object_fit": "contain",
                "multiply": True,
                "x": 0.036,
                "y": 0.030,
                "w": 0.145,
                "h": 0.042,
                "visible": True,
            }
        ]

        if t == "B2":
            # Boy Kapaklar — Görsel 2 formatı: Üstte logo, altında 1x4 / 1x5 tam boy dikey kapaklar
            if n <= 5:
                cols = n
                if n == 4:
                    left_m, right_m, gap_x, y0, sh, fsize = 0.096, 0.044, 0.052, 0.106, 0.796, 13.8
                    sw = (1.0 - left_m - right_m - gap_x * 3.0) / 4.0
                    xs = [left_m + c * (sw + gap_x) for c in range(4)]
                elif n == 5:
                    left_m, right_m, gap_x, y0, sh, fsize = 0.088, 0.038, 0.044, 0.140, 0.740, 11.8
                    sw = (1.0 - left_m - right_m - gap_x * 4.0) / 5.0
                    xs = [left_m + c * (sw + gap_x) for c in range(5)]
                else:
                    sw, gap_x, y0, sh, fsize = 0.178, 0.072, 0.106, 0.796, 14.0
                    span_w = n * sw + max(0, n - 1) * gap_x
                    start_x = max(0.115, (1.0 - span_w) * 0.5 + 0.025)
                    xs = [start_x + c * (sw + gap_x) for c in range(n)]

                for idx in slot_indices:
                    elements.append({
                        "id": f"slot_{idx}",
                        "kind": "piece_slot",
                        "slot_index": idx,
                        "x": round(xs[idx], 4),
                        "y": round(y0, 4),
                        "w": round(sw, 4),
                        "h": round(sh, 4),
                        "valign": "center",
                        "halign": "center",
                        "callout_side": "left",
                        "callout_mode": "b_tall_vertical",
                        "b_join": "single",
                        "dot_bottom_pct": 15,
                        "callout_angle": 0,
                        "font_family": "Plus Jakarta Sans",
                        "font_size_pt": fsize,
                        "color": "#262930",
                        "visible": True,
                    })
            else:
                cols = 4
                rows = math.ceil(n / cols)
                left_m, right_m, gap_x, gap_y = 0.090, 0.040, 0.048, 0.045
                sw = (1.0 - left_m - right_m - gap_x * (cols - 1)) / cols
                sh = (0.790 - gap_y * (rows - 1)) / rows
                for idx in slot_indices:
                    r, c = idx // cols, idx % cols
                    elements.append({
                        "id": f"slot_{idx}",
                        "kind": "piece_slot",
                        "slot_index": idx,
                        "x": round(left_m + c * (sw + gap_x), 4),
                        "y": round(0.106 + r * (sh + gap_y), 4),
                        "w": round(sw, 4),
                        "h": round(sh, 4),
                        "valign": "center",
                        "halign": "center",
                        "callout_side": "left",
                        "callout_mode": "b_tall_vertical",
                        "b_join": "single",
                        "dot_bottom_pct": 15,
                        "callout_angle": 0,
                        "font_family": "Plus Jakarta Sans",
                        "font_size_pt": 11.4,
                        "color": "#262930",
                        "visible": True,
                    })

            elements.extend([
                {
                    "id": "el_disclaimer",
                    "kind": "text",
                    "field": "disclaimer",
                    "x": 0.042,
                    "y": 0.940,
                    "w": 0.58,
                    "h": 0.028,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": 7.4,
                    "font_weight": 400,
                    "color": "#767B84",
                    "bg_color": "transparent",
                    "text_align": "left",
                    "rotate_deg": 0,
                    "visible": True,
                },
                {
                    "id": "el_page_no",
                    "kind": "text",
                    "field": "page_no",
                    "x": 0.892,
                    "y": 0.936,
                    "w": 0.064,
                    "h": 0.032,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": 11.5,
                    "font_weight": 400,
                    "color": "#262930",
                    "bg_color": "transparent",
                    "text_align": "right",
                    "rotate_deg": 0,
                    "visible": has_page_no,
                },
            ])
        elif t == "C2":
            # Şablon C2 (Davlumbazlar): Yatay (700×300) ise dikey 2'li hero yığın, dikey (300×700) ise 1×2 / 2×2
            tall_cnt = sum(
                1
                for it in items
                if float(it.get("height_mm") or 300.0) > float(it.get("width_mm") or 700.0) * 1.25
            )
            is_tall_hoods = bool(items) and tall_cnt > (len(items) / 2.0)
            c2_specs: list[tuple[float, float, float, float, str, str, float, float]] = []

            if is_tall_hoods:
                if n == 1:
                    c2_specs.append((0.340, 0.145, 0.340, 0.680, "center", "single", 22.0, 15.5))
                elif n == 2:
                    for idx, sx in enumerate((0.195, 0.615)):
                        c2_specs.append((sx, 0.135, 0.295, 0.695, "center", "single", 20.0, 15.0))
                elif n == 3:
                    for idx, sx in enumerate((0.110, 0.415, 0.720)):
                        c2_specs.append((sx, 0.165, 0.230, 0.625, "center", "single", 20.0, 13.5))
                elif n == 4:
                    xs, ys = (0.190, 0.624), (0.044, 0.502)
                    for idx in slot_indices:
                        r, c = idx // 2, idx % 2
                        c2_specs.append((xs[c], ys[r], 0.282, 0.415, "left", "top" if r == 0 else "bot", 22.0, 14.5))
                elif n == 5:
                    top_xs, bot_xs = (0.190, 0.624), (0.106, 0.415, 0.724)
                    for idx in slot_indices:
                        if idx < 2:
                            c2_specs.append((top_xs[idx], 0.044, 0.284, 0.426, "center", "single", 25.0, 14.2))
                        else:
                            c2_specs.append((bot_xs[idx - 2], 0.548, 0.232, 0.348, "center", "single", 23.0, 12.8))
                else:
                    cols = 3
                    rows = math.ceil(n / cols)
                    col_xs = (0.106, 0.415, 0.724)
                    gap_y = 0.050
                    sh = (0.830 - gap_y * (rows - 1)) / rows
                    for idx in slot_indices:
                        r, c = idx // cols, idx % cols
                        c2_specs.append((col_xs[c], 0.075 + r * (sh + gap_y), 0.232, sh, "center", "single", 22.0, 11.8))
            else:
                if n == 1:
                    c2_specs.append((0.200, 0.250, 0.720, 0.440, "center", "single", 25.0, 16.0))
                elif n == 2:
                    # 2'li davlumbaz en estetik kare sunum: her biri ~150×64 mm genişlikte alt alta
                    for ry in (0.130, 0.515):
                        c2_specs.append((0.200, ry, 0.720, 0.315, "center", "single", 25.0, 15.0))
                elif n == 3:
                    for ry in (0.115, 0.382, 0.649):
                        c2_specs.append((0.215, ry, 0.690, 0.225, "center", "single", 24.0, 13.5))
                elif n == 4:
                    xs, ys = (0.175, 0.600), (0.135, 0.525)
                    for idx in slot_indices:
                        r, c = idx // 2, idx % 2
                        c2_specs.append((xs[c], ys[r], 0.340, 0.300, "left", "top" if r == 0 else "bot", 22.0, 13.0))
                else:
                    cols = 2
                    rows = math.ceil(n / cols)
                    col_xs = (0.175, 0.600)
                    gap_y = 0.048
                    sh = (0.785 - gap_y * (rows - 1)) / rows
                    for idx in slot_indices:
                        r, c = idx // cols, idx % cols
                        c2_specs.append((col_xs[c], 0.110 + r * (sh + gap_y), 0.340, sh, "center", "single", 22.0, 11.8))

            for idx, (sx, sy, sw, sh, hal, join_role, dot_pct, fsz) in enumerate(c2_specs):
                elements.append({
                    "id": f"slot_{idx}",
                    "kind": "piece_slot",
                    "slot_index": idx,
                    "x": round(sx, 4),
                    "y": round(sy, 4),
                    "w": round(sw, 4),
                    "h": round(sh, 4),
                    "valign": "center",
                    "halign": hal,
                    "callout_side": "left",
                    "callout_mode": "b_vertical",
                    "b_join": join_role,
                    "dot_bottom_pct": dot_pct,
                    "callout_angle": 0,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": fsz,
                    "color": "#262930",
                    "visible": True,
                })

            elements.extend([
                {
                    "id": "el_disclaimer",
                    "kind": "text",
                    "field": "disclaimer",
                    "x": 0.430,
                    "y": 0.942,
                    "w": 0.525,
                    "h": 0.026,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": 7.4,
                    "font_weight": 400,
                    "color": "#767B84",
                    "bg_color": "transparent",
                    "text_align": "right",
                    "rotate_deg": 0,
                    "visible": True,
                },
                {
                    "id": "el_page_no",
                    "kind": "text",
                    "field": "page_no",
                    "x": 0.042,
                    "y": 0.938,
                    "w": 0.065,
                    "h": 0.032,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": 11.5,
                    "font_weight": 400,
                    "color": "#262930",
                    "bg_color": "transparent",
                    "text_align": "left",
                    "rotate_deg": 0,
                    "visible": has_page_no,
                },
            ])
        elif t == "D1":
            # Şablon D1 (Rozetler): 900×100 gibi geniş taç/rozet şeritlerinde tam enli yatay sıralama
            ratios = [
                max(10.0, float(it.get("width_mm") or 900.0)) / max(10.0, float(it.get("height_mm") or 100.0))
                for it in items
            ] or [9.0]
            avg_ratio = sum(ratios) / len(ratios)

            if avg_ratio >= 2.2:
                y_top, y_bot = 0.118, 0.892
                avail_h = y_bot - y_top
                row_h = min(0.140, max(0.082, (avail_h - max(0, n - 1) * 0.040) / max(1, n)))
                gap_y = min(0.105, max(0.024, (avail_h - n * row_h) / max(1, n - 1))) if n > 1 else 0.0
                total_h = n * row_h + max(0, n - 1) * gap_y
                y_start = y_top + max(0.0, (avail_h - total_h) * 0.5)
                fsz = 12.2 if n <= 5 else 10.6
                for idx in slot_indices:
                    sy = y_start + idx * (row_h + gap_y)
                    elements.append({
                        "id": f"slot_{idx}",
                        "kind": "piece_slot",
                        "slot_index": idx,
                        "x": 0.202,
                        "y": round(sy, 4),
                        "w": 0.736,
                        "h": round(row_h, 4),
                        "valign": "center",
                        "halign": "center",
                        "callout_side": "left",
                        "callout_mode": "b_horizontal_left",
                        "callout_angle": 0,
                        "font_family": "Plus Jakarta Sans",
                        "font_size_pt": fsz,
                        "color": "#262930",
                        "visible": True,
                    })
            elif avg_ratio <= 0.65:
                cols = n if n <= 5 else 4
                left_m, right_m, gap_x = 0.095, 0.044, 0.048
                sw = (1.0 - left_m - right_m - gap_x * max(0, cols - 1)) / max(1, cols)
                rows = math.ceil(n / cols)
                gap_y = 0.045
                sh = (0.790 - gap_y * max(0, rows - 1)) / max(1, rows)
                for idx in slot_indices:
                    r, c = idx // cols, idx % cols
                    elements.append({
                        "id": f"slot_{idx}",
                        "kind": "piece_slot",
                        "slot_index": idx,
                        "x": round(left_m + c * (sw + gap_x), 4),
                        "y": round(0.106 + r * (sh + gap_y), 4),
                        "w": round(sw, 4),
                        "h": round(sh, 4),
                        "valign": "center",
                        "halign": "center",
                        "callout_side": "left",
                        "callout_mode": "b_tall_vertical",
                        "b_join": "single",
                        "dot_bottom_pct": 15.0,
                        "callout_angle": 0,
                        "font_family": "Plus Jakarta Sans",
                        "font_size_pt": 12.6 if cols <= 4 else 11.4,
                        "color": "#262930",
                        "visible": True,
                    })
            else:
                cols = 2 if n <= 4 else 3
                rows = math.ceil(n / cols)
                col_xs = (0.190, 0.624) if cols == 2 else (0.106, 0.415, 0.724)
                sw = 0.282 if cols == 2 else 0.232
                gap_y = 0.060
                sh = min(0.410, (0.810 - gap_y * max(0, rows - 1)) / max(1, rows))
                for idx in slot_indices:
                    r, c = idx // cols, idx % cols
                    elements.append({
                        "id": f"slot_{idx}",
                        "kind": "piece_slot",
                        "slot_index": idx,
                        "x": round(col_xs[c], 4),
                        "y": round(0.085 + r * (sh + gap_y), 4),
                        "w": round(sw, 4),
                        "h": round(sh, 4),
                        "valign": "center",
                        "halign": "center",
                        "callout_side": "left",
                        "callout_mode": "b_vertical",
                        "b_join": "single",
                        "dot_bottom_pct": 22.0,
                        "callout_angle": 0,
                        "font_family": "Plus Jakarta Sans",
                        "font_size_pt": 13.8 if cols == 2 else 12.0,
                        "color": "#262930",
                        "visible": True,
                    })

            elements.extend([
                {
                    "id": "el_disclaimer",
                    "kind": "text",
                    "field": "disclaimer",
                    "x": 0.430,
                    "y": 0.942,
                    "w": 0.525,
                    "h": 0.026,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": 7.4,
                    "font_weight": 400,
                    "color": "#767B84",
                    "bg_color": "transparent",
                    "text_align": "right",
                    "rotate_deg": 0,
                    "visible": True,
                },
                {
                    "id": "el_page_no",
                    "kind": "text",
                    "field": "page_no",
                    "x": 0.042,
                    "y": 0.938,
                    "w": 0.065,
                    "h": 0.032,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": 11.5,
                    "font_weight": 400,
                    "color": "#262930",
                    "bg_color": "transparent",
                    "text_align": "left",
                    "rotate_deg": 0,
                    "visible": has_page_no,
                },
            ])
        else:
            # Şablon B1 (Standart) & B3 (Camlı): 4'lü = 2x2 (Görsel 1), 5'li = 2 Üst + 3 Alt (Görsel 3)
            slot_specs: list[tuple[float, float, float, float, str, str, float, float]] = []
            if n == 4:
                # 2x2: her sütunda üst/alt sol kenarlar hizalanır ve ince dikey çizgi kesintisiz iner
                xs = (0.190, 0.624)
                ys = (0.038, 0.498)
                for idx in slot_indices:
                    r, c = idx // 2, idx % 2
                    join_role = "top" if r == 0 else "bot"
                    slot_specs.append((xs[c], ys[r], 0.282, 0.422, "left", join_role, 22.0, 15.0))
            elif n == 5:
                # 5'li: üstte 2 büyük kapak, altta 3 kapak (Görsel 3)
                top_xs = (0.190, 0.624)
                bot_xs = (0.106, 0.415, 0.724)
                for idx in slot_indices:
                    if idx < 2:
                        slot_specs.append((top_xs[idx], 0.044, 0.284, 0.426, "center", "single", 26.0, 14.5))
                    else:
                        slot_specs.append((bot_xs[idx - 2], 0.548, 0.232, 0.348, "center", "single", 23.0, 13.0))
            elif n == 1:
                slot_specs.append((0.340, 0.175, 0.360, 0.580, "center", "single", 24.0, 16.0))
            elif n == 2:
                for idx, sx in enumerate((0.190, 0.624)):
                    slot_specs.append((sx, 0.200, 0.282, 0.540, "center", "single", 24.0, 15.0))
            elif n == 3:
                for idx, sx in enumerate((0.106, 0.415, 0.724)):
                    slot_specs.append((sx, 0.260, 0.232, 0.420, "center", "single", 24.0, 13.2))
            else:
                cols = 3
                rows = math.ceil(n / cols)
                col_xs = (0.106, 0.415, 0.724)
                gap_y = 0.052
                sh = (0.830 - gap_y * (rows - 1)) / rows
                for idx in slot_indices:
                    r, c = idx // cols, idx % cols
                    slot_specs.append((col_xs[c], 0.075 + r * (sh + gap_y), 0.232, sh, "center", "single", 22.0, 11.8))

            for idx, (sx, sy, sw, sh, hal, join_role, dot_pct, fsz) in enumerate(slot_specs):
                elements.append({
                    "id": f"slot_{idx}",
                    "kind": "piece_slot",
                    "slot_index": idx,
                    "x": round(sx, 4),
                    "y": round(sy, 4),
                    "w": round(sw, 4),
                    "h": round(sh, 4),
                    "valign": "center",
                    "halign": hal,
                    "callout_side": "left",
                    "callout_mode": "b_vertical",
                    "b_join": join_role,
                    "dot_bottom_pct": dot_pct,
                    "callout_angle": 0,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": fsz,
                    "color": "#262930",
                    "visible": True,
                })

            elements.extend([
                {
                    "id": "el_disclaimer",
                    "kind": "text",
                    "field": "disclaimer",
                    "x": 0.430,
                    "y": 0.942,
                    "w": 0.525,
                    "h": 0.026,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": 7.4,
                    "font_weight": 400,
                    "color": "#767B84",
                    "bg_color": "transparent",
                    "text_align": "right",
                    "rotate_deg": 0,
                    "visible": True,
                },
                {
                    "id": "el_page_no",
                    "kind": "text",
                    "field": "page_no",
                    "x": 0.042,
                    "y": 0.938,
                    "w": 0.065,
                    "h": 0.032,
                    "font_family": "Plus Jakarta Sans",
                    "font_size_pt": 11.5,
                    "font_weight": 400,
                    "color": "#262930",
                    "bg_color": "transparent",
                    "text_align": "left",
                    "rotate_deg": 0,
                    "visible": has_page_no,
                },
            ])

        return {
            "id": f"auto_{t.lower()}",
            "name": f"Şablon {t}",
            "template_type": t,
            "proportional_mm": True,
            "fit_each_slot": True,
            "row_proportional": True,
            "page_size_mm": [210, 210],
            "background_style": "clean_white",
            "background_color": "#FFFFFF",
            "elements": elements,
        }

    is_tech = t in {"D1", "D2"}
    bg_style = "technical_grid" if is_tech else "clean_white"
    bg_color = "#F8FAFC" if is_tech else "#FFFFFF"
    has_notes = bool(str(meta.get("notes") or "").strip())

    elements = [
        {
            "id": "el_template_title",
            "kind": "text",
            "field": "template_title",
            "x": 0.052,
            "y": 0.044,
            "w": 0.56,
            "h": 0.042,
            "font_family": "Cormorant Garamond",
            "font_size_pt": 18.5,
            "font_weight": 500,
            "color": "#1F2227",
            "bg_color": "transparent",
            "text_align": "left",
            "letter_spacing_em": 0.07,
            "text_transform": "uppercase",
            "rotate_deg": 0,
            "visible": True,
        },
        {
            "id": "el_series_name",
            "kind": "text",
            "field": "series_name",
            "x": 0.052,
            "y": 0.086,
            "w": 0.34,
            "h": 0.024,
            "font_family": "Plus Jakarta Sans",
            "font_size_pt": 8.4,
            "font_weight": 500,
            "color": "#767B84",
            "bg_color": "transparent",
            "text_align": "left",
            "letter_spacing_em": 0.04,
            "rotate_deg": 0,
            "visible": True,
        },
        {
            "id": "el_color_swatch",
            "kind": "color_swatch",
            "x": 0.705,
            "y": 0.049,
            "w": 0.243,
            "h": 0.044,
            "font_family": "Plus Jakarta Sans",
            "font_size_pt": 10.0,
            "font_weight": 700,
            "color": "#475569",
            "rotate_deg": 0,
            "visible": True,
        },
        {
            "id": "el_divider_top",
            "kind": "divider",
            "x": 0.052,
            "y": 0.118,
            "w": 0.896,
            "h": 0.0018,
            "color": "#CBD5E1" if is_tech else "#E3E5EA",
            "visible": True,
        },
    ]

    if has_notes:
        elements.append({
            "id": "el_notes",
            "kind": "text",
            "field": "notes",
            "x": 0.30,
            "y": 0.086,
            "w": 0.39,
            "h": 0.024,
            "font_family": "Plus Jakarta Sans",
            "font_size_pt": 8.0,
            "font_weight": 500,
            "color": "#767B84",
            "bg_color": "transparent",
            "text_align": "left",
            "rotate_deg": 0,
            "visible": True,
        })

    if t == "C2":
        cols = n if n <= 5 else 4
        rows = math.ceil(n / cols)
        margin_x = 0.045
        gap_x = 0.024 if cols <= 4 else 0.015
        sw = (1.0 - 2.0 * margin_x - gap_x * max(0, cols - 1)) / cols

        if rows == 1:
            y0, sh, valign = 0.240, 0.470, "center"
            row_step = sh
        else:
            y0 = 0.145
            avail_h = 0.720
            gap_y = 0.075
            sh = (avail_h - gap_y * max(0, rows - 1)) / rows
            row_step = sh + gap_y
            valign = "bottom"

        fsize = 9.8 if cols <= 4 else 8.8
        for idx in slot_indices:
            r = idx // cols
            c = idx % cols
            row_count = min(cols, n - r * cols)
            row_span = row_count * sw + max(0, row_count - 1) * gap_x
            row_x0 = (1.0 - row_span) * 0.5 if row_count < cols else margin_x
            sx = row_x0 + c * (sw + gap_x)
            sy = y0 + r * row_step
            elements.append({
                "id": f"slot_{idx}",
                "kind": "piece_slot",
                "slot_index": idx,
                "x": round(sx, 4),
                "y": round(sy, 4),
                "w": round(sw, 4),
                "h": round(sh, 4),
                "valign": valign,
                "callout_side": "bottom",
                "callout_mode": "code_dim",
                "callout_angle": 0,
                "font_family": "Plus Jakarta Sans",
                "font_size_pt": fsize,
                "color": "#1C1E22",
                "visible": True,
            })
    else:
        # D1 (Rozetler) ve D2 (Kulplar): Sıralı Teknik Grid
        if n <= 2:
            cols, rows = n, 1
        elif n == 3:
            cols, rows = 3, 1
        elif n == 4:
            cols, rows = 2, 2
        elif n <= 6:
            cols, rows = 3, 2
        elif n <= 9:
            cols, rows = 3, 3
        elif n <= 12:
            cols, rows = 4, 3
        else:
            cols = 4
            rows = math.ceil(n / cols)

        margin_x = 0.062 if cols <= 3 else 0.052
        gap_x = 0.045 if cols <= 2 else (0.032 if cols == 3 else 0.024)
        sw = (1.0 - 2.0 * margin_x - gap_x * max(0, cols - 1)) / cols
        y_top = 0.250 if rows == 1 else 0.155
        avail_h = 0.440 if rows == 1 else 0.700
        gap_y = 0.080 if rows <= 2 else (0.068 if rows == 3 else 0.058)
        sh = max(0.095, (avail_h - gap_y * max(0, rows - 1)) / rows)
        fsize = 9.2 if cols <= 3 else 8.2

        for idx in slot_indices:
            r = idx // cols
            c = idx % cols
            sx = margin_x + c * (sw + gap_x)
            sy = y_top + r * (sh + gap_y)
            elements.append({
                "id": f"slot_{idx}",
                "kind": "piece_slot",
                "slot_index": idx,
                "x": round(sx, 4),
                "y": round(sy, 4),
                "w": round(sw, 4),
                "h": round(sh, 4),
                "valign": "center",
                "callout_side": "bottom",
                "callout_mode": "code_dim",
                "callout_angle": 0,
                "font_family": "Consolas",
                "font_size_pt": fsize,
                "color": "#1C1E22",
                "visible": True,
            })

    elements.extend([
        {
            "id": "el_disclaimer",
            "kind": "text",
            "field": "disclaimer",
            "x": 0.052,
            "y": 0.922,
            "w": 0.52,
            "h": 0.032,
            "font_family": "Plus Jakarta Sans",
            "font_size_pt": 7.4,
            "font_weight": 500,
            "color": "#767B84",
            "bg_color": "transparent",
            "text_align": "left",
            "rotate_deg": 0,
            "visible": True,
        },
        {
            "id": "el_brand_footer",
            "kind": "text",
            "field": "brand",
            "x": 0.58 if has_page_no else 0.62,
            "y": 0.922,
            "w": 0.285 if has_page_no else 0.328,
            "h": 0.032,
            "font_family": "Plus Jakarta Sans",
            "font_size_pt": 6.9,
            "font_weight": 500,
            "color": "#868B94",
            "bg_color": "transparent",
            "text_align": "right",
            "letter_spacing_em": 0.16,
            "rotate_deg": 0,
            "visible": True,
        },
        {
            "id": "el_page_no",
            "kind": "text",
            "field": "page_no",
            "x": 0.885,
            "y": 0.919,
            "w": 0.063,
            "h": 0.038,
            "font_family": "Cormorant Garamond",
            "font_size_pt": 12.5,
            "font_weight": 500,
            "color": "#23262C",
            "bg_color": "transparent",
            "text_align": "right",
            "rotate_deg": 0,
            "visible": has_page_no,
        },
    ])

    return {
        "id": f"auto_{t.lower()}",
        "name": f"Şablon {t}",
        "template_type": t,
        "proportional_mm": True,
        "page_size_mm": [210, 210],
        "background_style": bg_style,
        "background_color": bg_color,
        "elements": elements,
    }


def load_active_layout(meta: dict) -> dict:
    """Şablona göre (A1/A2/A3 -> Şablon A dizgisi, B1..D2 -> programatik grid, C1 -> davlumbaz odak) aktif düzeni döndürür."""
    is_custom = isinstance(meta.get("custom_layout"), dict) and bool(meta["custom_layout"].get("elements"))
    if is_custom:
        return json.loads(json.dumps(meta["custom_layout"]))

    t = canonical_template_type(meta.get("template_type"))
    items = list(meta.get("items") or [])
    if t in {"B1", "B2", "B3", "C2", "D1", "D2"}:
        return build_programmatic_layout(t, items, meta)

    preset_id = str(meta.get("layout_preset") or "a_4lu_standart").strip()
    cand = TEMPLATES_LAYOUTS_DIR / f"{preset_id}.json"
    if not cand.exists():
        fallback_name = "c_davlumbaz_odak.json" if t == "C1" else "a_4lu_standart.json"
        cand = TEMPLATES_LAYOUTS_DIR / fallback_name
    if cand.exists():
        loaded = json.loads(cand.read_text(encoding="utf-8-sig"))
        return resolve_semantic_slot_indices(loaded, items, custom_override=False)
    return {"id": "fallback", "template_type": t, "background_style": "clean_white", "elements": []}


def ensure_all_items_have_slots(layout: dict, items: list[dict], template_type: str) -> dict:
    """Kullanıcının eklediği varyasyon sayısı alt şablondaki slot sayısından fazlaysa taşanlar için otomatik düzgün slot açar."""
    t = canonical_template_type(template_type)
    if layout.get("allow_overflow_slots") is False or t == "C1":
        layout["elements"] = list(layout.get("elements") or [])
        return layout
    elements = list(layout.get("elements") or [])
    existing_slots = [e for e in elements if e.get("kind") == "piece_slot"]
    used_indices = {int(e.get("slot_index", 0)) for e in existing_slots}
    missing_indices = [i for i in range(len(items)) if i not in used_indices]
    if not missing_indices:
        layout["elements"] = elements
        return layout

    # Taşan parçaları alt-sağ veya ızgarada temizce konumlandır
    is_grid = t in {"B1", "B2", "B3", "C2", "D1", "D2"}
    cols = 4 if t in {"B1", "B2", "B3", "C2"} else 3
    is_tech = t in {"D1", "D2"}
    for k, item_idx in enumerate(missing_indices):
        row = (len(existing_slots) + k) // cols
        col = (len(existing_slots) + k) % cols
        cell_w = 0.20 if (is_grid and not is_tech) else 0.24
        cell_h = 0.24 if not is_grid else 0.20
        x = min(0.72, 0.29 + col * 0.22) if not is_grid else (0.06 + col * 0.23)
        y = min(0.70, 0.14 + row * 0.27) if not is_grid else min(0.70, 0.16 + row * 0.24)
        elements.append({
            "id": f"slot_auto_{item_idx}",
            "kind": "piece_slot",
            "slot_index": item_idx,
            "x": round(x, 4),
            "y": round(y, 4),
            "w": round(cell_w, 4),
            "h": round(cell_h, 4),
            "callout_side": "bottom",
            "callout_mode": "code_dim" if is_grid else "bracket_en",
            "callout_angle": 0,
            "font_family": "Consolas" if is_tech else "Plus Jakarta Sans",
            "font_size_pt": 9,
            "color": "#1C1E22",
            "visible": True,
        })
    layout["elements"] = elements
    return layout


def resolve_piece_items_with_uris(meta: dict, out_dir: Path, prefer_lit_pieces: bool = False) -> list[dict]:
    """pieces_manifest.json ile meta['items'] listesini birleştirip Base64 görsel URI'larını yükler."""
    meta_items = list(meta.get("items") or [])
    manifest_path = out_dir / "pieces_manifest.json"
    if manifest_path.exists():
        manifest_items = json.loads(manifest_path.read_text(encoding="utf-8-sig")).get("items") or []
    else:
        manifest_items = list(meta_items)

    resolved: list[dict] = []
    for idx, it in enumerate(manifest_items):
        meta_it = meta_items[idx] if idx < len(meta_items) and isinstance(meta_items[idx], dict) else {}
        merged_it = {
            **it,
            **{
                k: meta_it[k]
                for k in ("width_mm", "height_mm", "dimensions", "label", "en_label", "code", "notes", "color_name", "color_hex", "finish")
                if meta_it.get(k)
            },
        }
        vkey = str(merged_it.get("variation_type") or "kapak")
        spec = VARIATION_SPECS.get(vkey, VARIATION_SPECS["kapak"])
        png_rel = str(merged_it.get("png_relpath") or "").strip()
        uri = ""
        lit_cand = (out_dir / "pieces_lit" / Path(png_rel).name) if (prefer_lit_pieces and png_rel) else None
        if lit_cand and lit_cand.exists():
            uri = encode_image_data_uri(lit_cand)
        elif png_rel and (out_dir / png_rel).exists():
            uri = encode_image_data_uri(out_dir / png_rel)
        elif merged_it.get("png_file") and Path(merged_it["png_file"]).exists():
            uri = encode_image_data_uri(Path(merged_it["png_file"]))
        resolved.append({
            **merged_it,
            "tr_label": str(merged_it.get("label") or spec["tr_label"]),
            "en_label": str(merged_it.get("en_label") or spec["en_label"]),
            "code": str(merged_it.get("code") or meta.get("model_code") or ""),
            "color_name": str(merged_it.get("color_name") or meta.get("color_name") or "").strip(),
            "color_hex": str(merged_it.get("color_hex") or meta.get("color_hex") or "#D8DCE0").strip(),
            "dimensions": str(merged_it.get("dimensions") or f"{int(merged_it.get('width_mm', 400))} × {int(merged_it.get('height_mm', 600))} mm"),
            "uri": uri,
            "slot_idx": idx,
        })
    return resolved


def resolve_kitchen_image_path(meta: dict, out_dir: Path) -> Path:
    for cand_name in ("kitchen_print.png", "kitchen_scene.png", "kitchen_precomp.png"):
        p = out_dir / cand_name
        if p.exists():
            return p
    hood_custom = Path(str(meta.get("hood_image_path") or ""))
    if canonical_template_type(meta.get("template_type")) == "C1" and hood_custom.is_file():
        return hood_custom
    room_img = Path((meta.get("room_assets") or {}).get("image_path", ""))
    if room_img.exists():
        return room_img
    return out_dir / "studio_doors.png"


def resolve_page1_baked_image_path(out_dir: Path) -> Path | None:
    for cand_name in ("page1_print.png", "page1_studio_lit.png"):
        p = out_dir / cand_name
        if p.exists() and p.is_file():
            return p
    return None


def render_callout_html(el: dict, item: dict) -> str:
    side = str(el.get("callout_side") or "bottom").lower()
    if side == "none":
        return ""
    mode = str(el.get("callout_mode") or "bracket_en")
    angle = int(el.get("callout_angle") or 0)
    ff = font_css(el.get("font_family"))
    fsize = float(el.get("font_size_pt") or 9.5)
    color = str(el.get("color") or "#0F172A")

    tr_txt = html.escape(item.get("tr_label") or "Kapak")
    en_txt = html.escape(item.get("en_label") or "")
    code_txt = html.escape(item.get("code") or "")
    color_txt = html.escape(item.get("color_name") or "")
    dim_txt = html.escape(item.get("dimensions") or "")
    note_txt = html.escape(item.get("notes") or "")

    if mode == "b_horizontal_left":
        c_sz = max(7.0, fsize * 0.64)
        return (
            f'<div class="co-wrap co-b-hleft">'
            f'  <div class="co-b-hline"></div>'
            f'  <div class="co-b-hdot"></div>'
            f'  <div class="co-b-htext" style="font-family:{ff};color:{color};">'
            f'    <div class="co-b-hcode" style="font-size:{fsize:.1f}pt;">{code_txt}</div>'
            + (f'    <div class="co-b-hcolor" style="font-size:{c_sz:.1f}pt;">{color_txt}</div>' if color_txt else "")
            + f'  </div>'
            f'</div>'
        )

    if mode in {"b_vertical", "b_tall_vertical"}:
        dot_bottom = float(el.get("dot_bottom_pct") or (15.0 if mode == "b_tall_vertical" else 23.0))
        b_join = str(el.get("b_join") or "single").lower()
        join_cls = {"top": "co-b-join-top", "bot": "co-b-join-bot"}.get(b_join, "co-b-join-single")
        if mode == "b_tall_vertical":
            c_sz = max(7.2, fsize * 0.58)
            txt_block = (
                f'<div class="co-b-text-inline" style="font-family:{ff};color:{color};">'
                f'<span class="co-b-code" style="font-size:{fsize:.1f}pt;">{code_txt}</span>'
                + (f'<span class="co-b-color-in" style="font-size:{c_sz:.1f}pt;">{color_txt}</span>' if color_txt else "")
                + '</div>'
            )
        else:
            c_sz = max(7.2, fsize * 0.55)
            txt_block = (
                f'<div class="co-b-text-stacked" style="font-family:{ff};color:{color};">'
                f'  <div class="co-b-code" style="font-size:{fsize:.1f}pt;">{code_txt}</div>'
                + (f'  <div class="co-b-color" style="font-size:{c_sz:.1f}pt;">{color_txt}</div>' if color_txt else "")
                + '</div>'
            )
        return (
            f'<div class="co-wrap co-b-left {join_cls}">'
            f'  <div class="co-b-line"></div>'
            f'  <div class="co-b-anchor" style="bottom:{dot_bottom:.1f}%;">'
            f'    {txt_block}'
            f'    <div class="co-b-dot"></div>'
            f'  </div>'
            f'</div>'
        )

    if mode == "code_dim":
        sub = f"{dim_txt}" + (f" • {note_txt}" if note_txt else "")
        inner = (
            f'<div class="co-code" style="font-family:{ff};font-size:{fsize}pt;color:{color};">{code_txt}</div>'
            f'<div class="co-sub" style="font-family:{ff};font-size:{max(7.2, fsize - 1.8):.1f}pt;">{sub}</div>'
        )
    elif mode == "minimal_dim":
        inner = (
            f'<div class="co-tr" style="font-family:{ff};font-size:{fsize}pt;color:{color};">{tr_txt}</div>'
            f'<div class="co-sub" style="font-family:{ff};font-size:{max(7.2, fsize - 1.6):.1f}pt;">{dim_txt}</div>'
        )
    else:
        inner = (
            f'<div class="co-tr" style="font-family:{ff};font-size:{fsize}pt;color:{color};">{tr_txt}</div>'
            f'<div class="co-en" style="font-family:{ff};font-size:{max(7.0, fsize - 2.0):.1f}pt;">{en_txt}</div>'
        )

    if side == "left":
        rot_style = f"transform:rotate({angle}deg);transform-origin:center center;" if angle else ""
        return (
            f'<div class="co-wrap co-left">'
            f'  <div class="co-bracket-v"></div>'
            f'  <div class="co-dot"></div>'
            f'  <div class="co-label" style="{rot_style}">{inner}</div>'
            f'</div>'
        )
    if side == "right":
        return (
            f'<div class="co-wrap co-right">'
            f'  <div class="co-bracket-v"></div>'
            f'  <div class="co-dot"></div>'
            f'  <div class="co-label">{inner}</div>'
            f'</div>'
        )
    if side == "top":
        return f'<div class="co-wrap co-top"><div class="co-label">{inner}</div></div>'

    # default bottom
    bracket_div = '<div class="co-bracket-h"></div>' if mode == "bracket_en" else ""
    return (
        f'<div class="co-wrap co-bottom">'
        f'  {bracket_div}'
        f'  <div class="co-label">{inner}</div>'
        f'</div>'
    )


def resolve_text_field_value(el: dict, meta: dict, page_number: int) -> str:
    field = str(el.get("field") or "custom")
    if field == "model_code":
        val = str(meta.get("model_code") or "")
    elif field == "series_name":
        val = str(meta.get("series_name") or meta.get("model_code") or "")
    elif field == "template_title":
        t = canonical_template_type(meta.get("template_type"))
        val = _PROGRAMMATIC_TITLES.get(t, str(meta.get("series_name") or ""))
    elif field == "series_group":
        val = str(meta.get("series_group") or meta.get("series_name") or "Standart Seri")
    elif field == "disclaimer":
        val = str(meta.get("disclaimer") or FOOTER_DISCLAIMER)
    elif field == "compatible_doors":
        raw = str(meta.get("compatible_doors") or "").strip()
        val = f"Uyumlu Kapaklar: {raw}" if raw else ""
    elif field == "notes":
        val = str(meta.get("notes") or "")
    elif field == "brand":
        val = BRAND_NAME
    elif field == "page_no":
        pnum = int(page_number or 0)
        val = f"{pnum:02d}" if pnum > 0 else ""
    else:
        val = str(el.get("custom_text") or "")

    tf = str(el.get("text_transform") or "none").lower()
    if tf == "uppercase":
        val = val.upper()
    elif tf == "lowercase":
        val = val.lower()
    return val


def render_designed_page_html(
    layout: dict,
    meta: dict,
    items: list[dict],
    hood_or_kitchen_uri: str,
    logo_uri: str,
    page_number: int,
    page_dom_id: str,
    render_mode: str = "full",
    baked_bg_uri: str = "",
    trimmed_logo_uri: str = "",
) -> str:
    """Şablon JSON içindeki her öğeyi 210×210 mm kare sayfaya %100 WYSIWYG konumlandırır.

    render_mode:
      - 'full'          : Parça görselleri + tüm yazılar birlikte
      - 'models_only'   : Yalnız 3B kapak görselleri (ComfyUI stüdyo ışığı/gölgesi için yazısız ham katman)
      - 'overlays_only' : Altta baked_bg_uri (ComfyUI baskı görseli), üstte vektörel yazılar & ölçü çizgileri
    """
    bg_style = str(layout.get("background_style") or "clean_white")
    bg_color = "#FFFFFF" if render_mode == "models_only" else str(layout.get("background_color") or "#FFFFFF")
    grid_cls = "tech-grid-bg" if (bg_style == "technical_grid" and render_mode != "models_only") else ""
    models_only = render_mode == "models_only"
    overlays_only = render_mode == "overlays_only" and bool(baked_bg_uri)

    chunks: list[str] = []
    if overlays_only:
        blend_css = ' style="mix-blend-mode:multiply;"' if bg_style == "technical_grid" else ""
        chunks.append(
            f'<img class="full-baked-page1-bg"{blend_css} src="{baked_bg_uri}" alt="Stüdyo Katalog Sayfası" />'
        )

    for el in layout.get("elements") or []:
        if el.get("visible") is False:
            continue
        kind = str(el.get("kind") or "text")
        if models_only and kind != "piece_slot":
            continue

        x = float(el.get("x", 0.05)) * 100.0
        y = float(el.get("y", 0.05)) * 100.0
        w = float(el.get("w", 0.20)) * 100.0
        h = float(el.get("h", 0.10)) * 100.0
        if kind == "text" and el.get("field") == "brand" and int(page_number or 0) <= 0 and x > 45.0 and (x + w) < 92.0:
            w = 95.5 - x
        rot = float(el.get("rotate_deg", 0.0) or 0.0)
        rot_css = f"transform:rotate({rot}deg);transform-origin:center center;" if abs(rot) > 0.01 else ""
        base_pos = f"left:{x:.3f}%;top:{y:.3f}%;width:{w:.3f}%;height:{h:.3f}%;{rot_css}"

        if kind == "divider":
            col = html.escape(str(el.get("color") or "#E2E8F0"))
            chunks.append(f'<div class="el-abs el-divider" style="{base_pos}background:{col};"></div>')
            continue

        if kind == "text":
            txt = resolve_text_field_value(el, meta, page_number)
            if not txt:
                continue
            ff = font_css(el.get("font_family"))
            fsize = float(el.get("font_size_pt") or 10.0)
            fw = int(el.get("font_weight") or 600)
            col = html.escape(str(el.get("color") or "#0F172A"))
            bg = html.escape(str(el.get("bg_color") or "transparent"))
            br = float(el.get("border_radius_mm") or 0.0)
            align = str(el.get("text_align") or "left")
            jc = {"left": "flex-start", "center": "center", "right": "flex-end"}.get(align, "flex-start")
            ls = float(el.get("letter_spacing_em") or 0.0)
            pad_css = "padding:1mm 2.2mm;" if bg != "transparent" else ""
            chunks.append(
                f'<div class="el-abs el-text" style="{base_pos}font-family:{ff};font-size:{fsize}pt;'
                f'font-weight:{fw};color:{col};background:{bg};border-radius:{br}mm;'
                f'justify-content:{jc};text-align:{align};letter-spacing:{ls}em;{pad_css}">'
                f'<span>{html.escape(txt)}</span></div>'
            )
            continue

        if kind == "color_swatch":
            ff = font_css(el.get("font_family"))
            fsize = float(el.get("font_size_pt") or 10.5)
            fw = int(el.get("font_weight") or 700)
            col = html.escape(str(el.get("color") or "#334155"))
            chex = html.escape(str(meta.get("color_hex") or "#D8DCE0"))
            cname = html.escape(str(meta.get("color_name") or "soft gri").lower())
            chunks.append(
                f'<div class="el-abs el-swatch" style="{base_pos}font-family:{ff};font-size:{fsize}pt;font-weight:{fw};color:{col};">'
                f'  <span class="swatch-box" style="background:{chex};"></span>'
                f'  <span>{cname}</span>'
                f'</div>'
            )
            continue

        if kind == "finishes_box":
            ff = font_css(el.get("font_family"))
            fsize = float(el.get("font_size_pt") or 8.4)
            col = html.escape(str(el.get("color") or "#1C1E22"))
            accent = html.escape(str(el.get("accent_color") or "#23262C"))
            ldir = "row" if str(el.get("layout_dir") or "column") == "row" else "column"
            finishes = meta.get("finishes") or {}
            rows = [
                ("Parlak", bool(finishes.get("parlak", False))),
                ("Soft Touch", bool(finishes.get("soft_touch", True))),
                ("Hareli", bool(finishes.get("hareli", False))),
            ]
            tick_svg = '<svg viewBox="0 0 10 10" width="76%" height="76%"><path d="M1.8 5.2L4.2 7.5L8.4 2.6" fill="none" stroke="#FFFFFF" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>'
            items_html = "".join(
                f'<div class="finish-item {"is-active" if ch else "is-muted"}">'
                f'  <span class="check-box {"checked" if ch else ""}" style="{"background:" + accent + ";border-color:" + accent + ";" if ch else ""}">{tick_svg if ch else ""}</span>'
                f'  <span>{html.escape(lbl)}</span>'
                f'</div>'
                for lbl, ch in rows
            )
            chunks.append(
                f'<div class="el-abs el-finishes" style="{base_pos}flex-direction:{ldir};font-family:{ff};font-size:{fsize}pt;color:{col};">'
                f'{items_html}</div>'
            )
            continue

        if kind == "image":
            src_kind = str(el.get("source") or "hood_scene")
            if src_kind == "logo":
                uri = (trimmed_logo_uri or logo_uri) if el.get("trim_logo") else logo_uri
            else:
                uri = hood_or_kitchen_uri
            if not uri:
                continue
            fit = "contain" if str(el.get("object_fit")) == "contain" else "cover"
            br = float(el.get("border_radius_mm") or 0.0)
            blend_style = "mix-blend-mode:multiply;" if el.get("multiply") else ""
            chunks.append(
                f'<div class="el-abs el-image" style="{base_pos}border-radius:{br}mm;overflow:hidden;">'
                f'  <img src="{uri}" style="width:100%;height:100%;object-fit:{fit};display:block;{blend_style}" alt="" />'
                f'</div>'
            )
            continue

        if kind == "piece_slot":
            s_idx = int(el.get("slot_index", 0))
            if s_idx < 0 or s_idx >= len(items):
                continue
            item = items[s_idx]
            uri = item.get("uri") or ""
            co_html = "" if models_only else render_callout_html(el, item)
            st_w = item.get("_stage_w_pct")
            st_h = item.get("_stage_h_pct")
            s_valign = item.get("_slot_valign")
            if (not st_w or not st_h) and s_idx in _ACTIVE_SLOT_PROPORTIONS:
                st_w, st_h, s_valign = _ACTIVE_SLOT_PROPORTIONS[s_idx]
            valign_mode = el.get("valign") or s_valign or "center"
            halign_mode = str(el.get("halign") or "center")
            align_css = "flex-start" if halign_mode == "left" else ("flex-end" if halign_mode == "right" else "center")
            valign_css = "object-position:center bottom;" if valign_mode == "bottom" else ""
            if overlays_only:
                raw_inner = '<div class="piece-baked-spacer" style="width:100%;height:100%;"></div>'
            elif uri:
                raw_inner = f'<img class="piece-img" src="{uri}" style="{valign_css}" alt="{html.escape(item.get("tr_label") or "")}" />'
            else:
                raw_inner = f'<div class="piece-placeholder">{html.escape(item.get("code") or item.get("tr_label") or "")}</div>'
            if st_w and st_h:
                flex_justify = "flex-end" if valign_mode == "bottom" else ("flex-start" if valign_mode == "top" else "center")
                img_tag = (
                    f'<div class="piece-slot-flex" style="justify-content:{flex_justify};align-items:{align_css};">'
                    f'<div class="piece-stage" style="width:{float(st_w):.2f}%;height:{float(st_h):.2f}%;">'
                    f'{raw_inner}{co_html}</div></div>'
                )
                co_html = ""
            else:
                img_tag = raw_inner
            chunks.append(
                f'<div class="el-abs el-slot" style="{base_pos}">'
                f'  <div class="piece-img-box">{img_tag}</div>'
                f'  {co_html}'
                f'</div>'
            )

    return f"""
  <section class="catalog-page {grid_cls}" id="{html.escape(page_dom_id)}" style="background-color:{html.escape(bg_color)};">
    {''.join(chunks)}
  </section>"""


def render_kitchen_fullpage_html(
    meta: dict,
    kitchen_uri: str,
    logo_uri: str,
    page_number: int,
    page_dom_id: str,
) -> str:
    """Şablon A'nın gerçekçi mutfak ortamı (210×210 mm tam kare showroom) sayfasını zarif editoryal mizanpajla üretir."""
    series_name = str(meta.get("series_name") or meta.get("model_code") or "Kapak").strip()
    color_name = str(meta.get("color_name") or "soft gri").strip()
    tpl_type = canonical_template_type(meta.get("template_type"))
    scene_alt = "Yatak Odası Sahnesi" if tpl_type == "A2" else "Mutfak Sahnesi"
    is_right_page = page_dom_id == "page-right"
    folio_cls = "folio-right" if is_right_page else "folio-left"
    pnum = int(page_number or 0)
    num_html = (
        f'<span class="folio-num">{pnum:02d}</span><span class="folio-sep"></span>'
        if pnum > 0
        else ""
    )
    return f"""
  <section class="catalog-page" id="{html.escape(page_dom_id)}">
    <img class="full-kitchen-bg" src="{kitchen_uri}" alt="{html.escape(series_name)} {scene_alt}" />
    {f'<div class="kitchen-logo-badge"><img src="{logo_uri}" alt="Global Kapak" /></div>' if logo_uri else ''}
    <div class="kitchen-bottom-scrim"></div>
    <div class="kitchen-folio {folio_cls}">
      {num_html}
      <span class="folio-meta">{html.escape(series_name.lower())} &bull; {html.escape(color_name.lower())}</span>
    </div>
  </section>"""


def render_catalog_html(
    meta: dict,
    out_dir: Path,
    force_page1_only: bool = False,
    page1_render_mode: str = "auto",
    prefer_lit_pieces: bool = False,
) -> str:
    tpl_type = canonical_template_type(meta.get("template_type"))
    page_order = str(meta.get("page_order") or "variations_first").lower()
    items = resolve_piece_items_with_uris(meta, out_dir, prefer_lit_pieces=prefer_lit_pieces)
    needs_kitchen = (
        bool(meta.get("needs_kitchen_scene"))
        if "needs_kitchen_scene" in meta
        else (tpl_type in {"A1", "A2"} and len(items) >= int(MIN_VARIATIONS_FOR_KITCHEN_PAGE))
    )
    kitchen_jpeg_q = int(COMFY_PRINT_ENHANCE_CONFIG.get("pdf_kitchen_jpeg_quality", 95))
    page1_jpeg_q = int(COMFY_PRINT_ENHANCE_CONFIG.get("pdf_page1_jpeg_quality", 0))
    kitchen_uri = (
        encode_image_data_uri(resolve_kitchen_image_path(meta, out_dir), print_jpeg_quality=kitchen_jpeg_q)
        if (not force_page1_only and (needs_kitchen or tpl_type == "C1"))
        else ""
    )
    logo_uri = encode_image_data_uri(LOGO_PATH)
    kitchen_logo_uri = encode_kitchen_logo_data_uri(LOGO_PATH)

    baked_uri = ""
    effective_p1_mode = page1_render_mode
    if page1_render_mode == "auto":
        baked_path = resolve_page1_baked_image_path(out_dir)
        if baked_path is not None:
            baked_uri = encode_image_data_uri(baked_path, print_jpeg_quality=page1_jpeg_q)
            effective_p1_mode = "overlays_only" if baked_uri else "full"
        else:
            effective_p1_mode = "full"

    layout = load_active_layout(meta)
    layout = ensure_all_items_have_slots(layout, items, tpl_type)

    page_1_no = int(meta.get("page_left_number", meta.get("page_start_number", 0)) or 0)
    page_2_no = int(meta.get("page_right_number", (page_1_no + 1 if page_1_no > 0 else 0)) or 0)

    pages_html: list[str] = []
    if force_page1_only:
        pages_html.append(
            render_designed_page_html(
                layout,
                meta,
                items,
                kitchen_uri,
                logo_uri,
                page_1_no,
                "page-left",
                render_mode=effective_p1_mode,
                baked_bg_uri=baked_uri,
                trimmed_logo_uri=kitchen_logo_uri,
            )
        )
    elif tpl_type in {"A1", "A2"} and needs_kitchen:
        if page_order == "kitchen_first":
            pages_html.append(render_kitchen_fullpage_html(meta, kitchen_uri, kitchen_logo_uri, page_1_no, "page-left"))
            pages_html.append(
                render_designed_page_html(
                    layout,
                    meta,
                    items,
                    kitchen_uri,
                    logo_uri,
                    page_2_no,
                    "page-right",
                    render_mode=effective_p1_mode,
                    baked_bg_uri=baked_uri,
                    trimmed_logo_uri=kitchen_logo_uri,
                )
            )
        else:
            pages_html.append(
                render_designed_page_html(
                    layout,
                    meta,
                    items,
                    kitchen_uri,
                    logo_uri,
                    page_1_no,
                    "page-left",
                    render_mode=effective_p1_mode,
                    baked_bg_uri=baked_uri,
                    trimmed_logo_uri=kitchen_logo_uri,
                )
            )
            pages_html.append(render_kitchen_fullpage_html(meta, kitchen_uri, kitchen_logo_uri, page_2_no, "page-right"))
    else:
        # Şablon A (<4 varyasyon) ve Şablon B, C, D: Tek kare sayfa (210×210 mm)
        pages_html.append(
            render_designed_page_html(
                layout,
                meta,
                items,
                kitchen_uri,
                logo_uri,
                page_1_no,
                "page-left",
                render_mode=effective_p1_mode,
                baked_bg_uri=baked_uri,
                trimmed_logo_uri=kitchen_logo_uri,
            )
        )

    pw_mm = float(CATALOG_PAGE_MM["width"])
    ph_mm = float(CATALOG_PAGE_MM["height"])
    model_code = str(meta.get("model_code") or "GKM")
    series_name = str(meta.get("series_name") or model_code)
    fonts_css = _build_embedded_font_face_css()

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <title>{html.escape(model_code)} — {html.escape(series_name)} Kare Katalog</title>
  <style>
{fonts_css}
    @page {{
      size: {pw_mm:.0f}mm {ph_mm:.0f}mm;
      margin: 0;
    }}
    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }}
    html, body {{
      width: {pw_mm:.0f}mm;
      background: #ffffff;
      font-family: 'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif;
      color: #1C1E22;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}
    .catalog-page {{
      position: relative;
      width: {pw_mm:.0f}mm;
      height: {ph_mm:.0f}mm;
      overflow: hidden;
      page-break-after: always;
      background: #ffffff;
    }}
    .catalog-page:last-child {{
      page-break-after: auto;
    }}
    .tech-grid-bg {{
      background-color: #F8FAFC;
      background-image:
        linear-gradient(to right, rgba(148, 163, 184, 0.22) 0.25mm, transparent 0.25mm),
        linear-gradient(to bottom, rgba(148, 163, 184, 0.22) 0.25mm, transparent 0.25mm),
        linear-gradient(to right, rgba(148, 163, 184, 0.10) 0.2mm, transparent 0.2mm),
        linear-gradient(to bottom, rgba(148, 163, 184, 0.10) 0.2mm, transparent 0.2mm);
      background-size: 15mm 15mm, 15mm 15mm, 3mm 3mm, 3mm 3mm;
    }}
    .el-abs {{
      position: absolute;
      z-index: 2;
    }}
    .full-baked-page1-bg {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
      z-index: 0;
      pointer-events: none;
    }}
    .el-text {{
      display: flex;
      align-items: center;
      line-height: 1.42;
      word-break: break-word;
    }}
    .el-swatch {{
      display: flex;
      align-items: center;
      gap: 2.8mm;
    }}
    .swatch-box {{
      width: 5.0mm;
      height: 5.0mm;
      border-radius: 1.0mm;
      border: 0.26mm solid rgba(28, 30, 34, 0.22);
      flex-shrink: 0;
    }}
    .el-finishes {{
      display: flex;
      gap: 2.1mm 4mm;
      flex-wrap: wrap;
      justify-content: flex-start;
      align-items: flex-start;
    }}
    .finish-item {{
      display: inline-flex;
      align-items: center;
      gap: 2.1mm;
      font-weight: 500;
      white-space: nowrap;
      color: #1C1E22;
    }}
    .finish-item.is-muted {{
      color: #7C818A;
      font-weight: 400;
    }}
    .check-box {{
      width: 3.4mm;
      height: 3.4mm;
      border: 0.28mm solid #A1A7B3;
      border-radius: 0.65mm;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      line-height: 1;
      color: #ffffff;
      background: #ffffff;
      flex-shrink: 0;
    }}
    .el-slot {{
      position: absolute;
    }}
    .piece-img-box {{
      width: 100%;
      height: 100%;
      display: flex;
      align-items: center;
      justify-content: center;
    }}
    .piece-img {{
      width: 100%;
      height: 100%;
      object-fit: contain;
      display: block;
    }}
    .piece-placeholder {{
      width: 100%;
      height: 100%;
      border: 0.4mm dashed #94A3B8;
      display: flex;
      align-items: center;
      justify-content: center;
      color: #64748B;
      font-size: 9pt;
    }}

    /* Teknik Ölçü ve İsim Çizgileri — Editoryal Mimari Çizgi Stili */
    .co-wrap {{
      position: absolute;
      pointer-events: none;
    }}
    .co-label {{
      white-space: nowrap;
      line-height: 1.22;
    }}
    .co-tr, .co-code {{
      font-weight: 600;
      color: #1C1E22;
      letter-spacing: 0.01em;
    }}
    .co-en, .co-sub {{
      font-weight: 400;
      color: #7C818A;
      margin-top: 0.35mm;
    }}
    .co-bottom {{
      top: calc(100% + 1.8mm);
      left: 0;
      right: 0;
      text-align: center;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 1.1mm;
    }}
    .co-bracket-h {{
      width: 72%;
      height: 1.4mm;
      border-top: 0.22mm solid #B8BEC8;
      border-left: 0.22mm solid #B8BEC8;
      border-right: 0.22mm solid #B8BEC8;
    }}
    .co-top {{
      bottom: calc(100% + 1.8mm);
      left: 0;
      right: 0;
      text-align: center;
    }}
    .co-left {{
      top: 5%;
      bottom: 5%;
      right: calc(100% + 2.4mm);
      display: flex;
      align-items: center;
      justify-content: flex-end;
    }}
    .co-left .co-bracket-v {{
      width: 0;
      height: 100%;
      border-right: 0.22mm solid #C7CCD4;
      order: 3;
    }}
    .co-left .co-dot {{
      width: 1.45mm;
      height: 1.45mm;
      border-radius: 50%;
      background: #FFFFFF;
      border: 0.36mm solid #363A43;
      order: 2;
      margin-right: -0.84mm;
      z-index: 2;
    }}
    .co-left .co-label {{
      order: 1;
      text-align: center;
      margin-right: 2.2mm;
    }}
    .co-right {{
      top: 5%;
      bottom: 5%;
      left: calc(100% + 2.6mm);
      display: flex;
      align-items: center;
      justify-content: flex-start;
    }}
    .co-right .co-bracket-v {{
      width: 0;
      height: 100%;
      border-left: 0.22mm solid #C7CCD4;
      order: 1;
    }}
    .co-right .co-dot {{
      width: 1.45mm;
      height: 1.45mm;
      border-radius: 50%;
      background: #FFFFFF;
      border: 0.36mm solid #363A43;
      order: 2;
      margin-left: -0.84mm;
      z-index: 2;
    }}
    .co-right .co-label {{
      order: 3;
      text-align: left;
      margin-left: 2.4mm;
    }}

    /* Şablon B (B1/B2/B3) — Dikey İnce Çizgi, Nokta ve 90° CCW Model + Renk Etiketi */
    .co-b-left {{
      top: 0;
      bottom: 0;
      right: calc(100% + 2.4mm);
      width: 0;
    }}
    .co-b-left .co-b-line {{
      position: absolute;
      right: 0;
      width: 0;
      border-right: 0.22mm solid #9EA4AE;
    }}
    .co-b-left.co-b-join-single .co-b-line {{
      top: 6%;
      bottom: 8%;
    }}
    .co-b-left.co-b-join-top .co-b-line {{
      top: 12%;
      bottom: -4.8%;
    }}
    .co-b-left.co-b-join-bot .co-b-line {{
      top: -4.8%;
      bottom: 8%;
    }}
    .co-b-left .co-b-anchor {{
      position: absolute;
      right: 0;
      width: 0;
      height: 0;
    }}
    .co-b-left .co-b-dot {{
      position: absolute;
      right: -0.76mm;
      bottom: -0.76mm;
      width: 1.72mm;
      height: 1.72mm;
      border-radius: 50%;
      background: #3D4148;
      z-index: 2;
    }}
    .co-b-text-stacked {{
      position: absolute;
      right: 2.2mm;
      bottom: 2.1mm;
      writing-mode: vertical-rl;
      transform: rotate(180deg);
      white-space: nowrap;
      text-align: left;
    }}
    .co-b-text-stacked .co-b-code {{
      display: block;
      font-weight: 400;
      color: #262930;
      line-height: 1.04;
      letter-spacing: 0.01em;
    }}
    .co-b-text-stacked .co-b-color {{
      display: block;
      font-weight: 400;
      color: #5C626C;
      line-height: 1.12;
      margin-block-start: 0.45mm;
    }}
    .co-b-text-inline {{
      position: absolute;
      right: 2.1mm;
      bottom: 2.0mm;
      writing-mode: vertical-rl;
      transform: rotate(180deg);
      white-space: nowrap;
      text-align: left;
    }}
    .co-b-text-inline .co-b-code {{
      font-weight: 400;
      color: #262930;
      line-height: 1.02;
      vertical-align: baseline;
    }}
    .co-b-text-inline .co-b-color-in {{
      font-weight: 400;
      color: #5C626C;
      line-height: 1.05;
      margin-inline-start: 2.6mm;
      vertical-align: baseline;
    }}
    .co-b-hleft {{
      top: 0;
      bottom: 0;
      right: calc(100% + 2.4mm);
      width: 0;
    }}
    .co-b-hleft .co-b-hline {{
      position: absolute;
      right: 0;
      top: 4%;
      bottom: 4%;
      width: 0;
      border-right: 0.22mm solid #9EA4AE;
    }}
    .co-b-hleft .co-b-hdot {{
      position: absolute;
      right: -0.76mm;
      top: 50%;
      transform: translateY(-50%);
      width: 1.65mm;
      height: 1.65mm;
      border-radius: 50%;
      background: #3D4148;
      z-index: 2;
    }}
    .co-b-htext {{
      position: absolute;
      right: 2.3mm;
      top: 50%;
      transform: translateY(-50%);
      white-space: nowrap;
      text-align: right;
      line-height: 1.15;
    }}
    .co-b-htext .co-b-hcode {{
      font-weight: 400;
      color: #262930;
      letter-spacing: 0.01em;
    }}
    .co-b-htext .co-b-hcolor {{
      font-weight: 400;
      color: #5C626C;
      margin-top: 0.45mm;
    }}

    /* Mutfak Tam Sayfa (Şablon A 2. Sayfa — Editoryal Dergi Görünümü) */
    .full-kitchen-bg {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      object-fit: cover;
      object-position: 50% 48%;
    }}
    .kitchen-logo-badge {{
      position: absolute;
      top: 7.5mm;
      left: 8mm;
      background: rgba(255, 255, 255, 0.88);
      -webkit-backdrop-filter: blur(10px);
      backdrop-filter: blur(10px);
      border: 0.22mm solid rgba(255, 255, 255, 0.78);
      padding: 1.9mm 3.3mm;
      border-radius: 1.3mm;
      box-shadow: 0 1.6mm 4.5mm rgba(15, 18, 24, 0.14);
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }}
    .kitchen-logo-badge img {{
      height: 7.6mm;
      width: auto;
      display: block;
      mix-blend-mode: multiply;
    }}
    .kitchen-bottom-scrim {{
      position: absolute;
      left: 0;
      right: 0;
      bottom: 0;
      height: 25mm;
      background: linear-gradient(to top, rgba(14, 16, 20, 0.56) 0%, rgba(14, 16, 20, 0.22) 52%, rgba(14, 16, 20, 0) 100%);
      pointer-events: none;
    }}
    .kitchen-folio {{
      position: absolute;
      bottom: 7.5mm;
      display: inline-flex;
      align-items: center;
      gap: 2.8mm;
      color: rgba(255, 255, 255, 0.96);
      text-shadow: 0 0.4mm 1.8mm rgba(0, 0, 0, 0.55);
      pointer-events: none;
    }}
    .kitchen-folio.folio-left {{
      left: 8.5mm;
    }}
    .kitchen-folio.folio-right {{
      right: 8.5mm;
      flex-direction: row-reverse;
    }}
    .kitchen-folio .folio-num {{
      font-family: 'Cormorant Garamond', Georgia, serif;
      font-size: 13.5pt;
      font-weight: 500;
      letter-spacing: 0.05em;
      line-height: 1;
    }}
    .kitchen-folio .folio-sep {{
      width: 0.24mm;
      height: 3.4mm;
      background: rgba(255, 255, 255, 0.58);
    }}
    .kitchen-folio .folio-meta {{
      font-family: 'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif;
      font-size: 7.4pt;
      font-weight: 500;
      letter-spacing: 0.08em;
      text-transform: lowercase;
      color: rgba(255, 255, 255, 0.95);
    }}
    .piece-slot-flex {{
      width: 100%;
      height: 100%;
      display: flex;
      flex-direction: column;
      align-items: center;
      overflow: visible;
    }}
    .piece-stage {{
      position: relative;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: visible;
    }}
    .piece-stage .piece-placeholder {{
      width: 100%;
      height: 100%;
      box-sizing: border-box;
    }}
  </style>
</head>
<body>
  {''.join(pages_html)}
</body>
</html>
"""


def _resolve_active_layout_dict(meta: dict) -> dict:
    """Aktif şablon düzenini (özel düzen, programatik grid veya şablon ID) yükler."""
    return load_active_layout(meta)


_ACTIVE_SLOT_PROPORTIONS: dict[int, tuple[float, float, str]] = {}


def _sync_items_dims_from_manifest(meta: dict, out_dir: Path | None) -> dict:
    """pieces_manifest.json içinde Blender'ın mesh oranına göre güncellediği ölçüleri meta['items'] içine yansıtır."""
    if out_dir is None:
        return meta
    manifest_f = Path(out_dir) / "pieces_manifest.json"
    if not manifest_f.exists():
        return meta
    try:
        m_items = json.loads(manifest_f.read_text(encoding="utf-8-sig")).get("items") or []
    except Exception:
        return meta
    items = list(meta.get("items") or [])
    for idx, it in enumerate(items):
        if idx < len(m_items) and isinstance(m_items[idx], dict):
            mi = m_items[idx]
            for k in ("width_mm", "height_mm", "dimensions"):
                if mi.get(k):
                    it[k] = mi[k]
    meta["items"] = items
    return meta


def enrich_items_with_slot_proportions(meta: dict, out_dir: Path | None = None) -> dict:
    """Sayfadaki tüm piece_slot varyasyonlarının mm ölçülerine göre ortak ölçek çarpanı hesaplar.
    Böylece çekmece dışındaki Standart, 4/6/8 Camlı ve Camlı kapaklar da gerçek mm oranlarıyla çizilir."""
    _ACTIVE_SLOT_PROPORTIONS.clear()
    meta = _sync_items_dims_from_manifest(meta, out_dir)
    items = list(meta.get("items") or [])
    if not items:
        return meta
    layout = _resolve_active_layout_dict(meta)
    if layout.get("proportional_mm", True) is False:
        return meta

    elements = list(layout.get("elements") or [])
    tpl = canonical_template_type(layout.get("template_type") or meta.get("template_type") or "A1")
    used_indices = {
        int(e.get("slot_index", -1))
        for e in elements
        if isinstance(e, dict) and e.get("kind") == "piece_slot"
    }
    missing = [idx for idx in range(len(items)) if idx not in used_indices]
    if missing:
        if tpl in {"A1", "A2", "A3"} and not isinstance(meta.get("custom_layout"), dict):
            # Mevcut yuvaların üstüne çakışmayı önlemek için tüm varyasyonları 2 temiz satıra dağıt
            non_slots = [e for e in elements if not (isinstance(e, dict) and e.get("kind") == "piece_slot")]
            first_slot = next((e for e in elements if isinstance(e, dict) and e.get("kind") == "piece_slot"), {})
            base_slot_style = {
                k: first_slot[k]
                for k in ("callout_side", "callout_mode", "callout_angle", "font_family", "font_size_pt", "color")
                if k in first_slot
            }
            top_idxs = []
            bot_idxs = []
            for idx, it in enumerate(items):
                vt = str(it.get("variation_type") or "")
                w_m = float(it.get("width_mm") or 450)
                h_m = float(it.get("height_mm") or 720)
                if vt in {"cekmece", "dar_cekmece", "aksesuar"} or w_m > h_m * 1.15:
                    bot_idxs.append(idx)
                else:
                    top_idxs.append(idx)
            if not bot_idxs and len(top_idxs) > 4:
                split_at = (len(top_idxs) + 1) // 2
                bot_idxs = top_idxs[split_at:]
                top_idxs = top_idxs[:split_at]
            elif not top_idxs and len(bot_idxs) > 3:
                split_at = (len(bot_idxs) + 1) // 2
                top_idxs = bot_idxs[:split_at]
                bot_idxs = bot_idxs[split_at:]

            new_slots = []
            def _layout_row(row_idxs: list[int], y_top: float, row_h: float, valign: str):
                cnt = max(1, len(row_idxs))
                margin_x = 0.055 if cnt >= 3 else 0.14
                gap_x = 0.025 if cnt <= 5 else 0.016
                avail_w = 1.0 - 2.0 * margin_x - gap_x * (cnt - 1)
                sw = max(0.11, avail_w / cnt)
                for col_i, s_i in enumerate(row_idxs):
                    sx = margin_x + col_i * (sw + gap_x)
                    new_slots.append({
                        "id": f"slot_{s_i}",
                        "kind": "piece_slot",
                        "slot_index": s_i,
                        "x": round(sx, 4),
                        "y": round(y_top, 4),
                        "w": round(sw, 4),
                        "h": round(row_h, 4),
                        "valign": valign,
                        "callout_side": base_slot_style.get("callout_side", "bottom"),
                        "callout_mode": base_slot_style.get("callout_mode", "bracket_en"),
                        "callout_angle": base_slot_style.get("callout_angle", 0),
                        "font_family": base_slot_style.get("font_family", "Segoe UI"),
                        "font_size_pt": base_slot_style.get("font_size_pt", 8.0),
                        "color": base_slot_style.get("color", "#0F172A"),
                        "visible": True,
                    })

            if top_idxs and bot_idxs:
                _layout_row(top_idxs, 0.14, 0.43, "bottom")
                _layout_row(bot_idxs, 0.655, 0.165, "center")
            elif top_idxs:
                _layout_row(top_idxs, 0.15, 0.60, "bottom")
            else:
                _layout_row(bot_idxs, 0.25, 0.40, "center")

            elements = non_slots + new_slots
            layout["elements"] = elements
            meta["custom_layout"] = layout
        else:
            existing_slots = [e for e in elements if isinstance(e, dict) and e.get("kind") == "piece_slot"]
            max_bot = max((float(e.get("y", 0)) + float(e.get("h", 0)) for e in existing_slots), default=0.14)
            cols = 4 if tpl == "B" else 3
            start_y = max(0.16, min(0.70, max_bot + 0.04))
            for k, idx in enumerate(missing):
                row = k // cols
                col = k % cols
                x = (0.06 + col * 0.23) if tpl in {"B", "D"} else min(0.72, 0.06 + col * 0.23)
                y = min(0.76, start_y + row * 0.20)
                elements.append({
                    "id": f"slot_{idx}",
                    "kind": "piece_slot",
                    "slot_index": idx,
                    "x": round(x, 4),
                    "y": round(y, 4),
                    "w": 0.20 if tpl == "B" else 0.22,
                    "h": 0.17,
                    "valign": "bottom",
                    "callout_side": "bottom",
                    "callout_mode": "code_dim" if tpl in {"B", "D"} else "bracket_en",
                    "visible": True,
                })
            layout["elements"] = elements
            if not isinstance(meta.get("custom_layout"), dict):
                meta["custom_layout"] = layout

    slot_pairs: list[tuple[int, float, float, str, float, float]] = []
    for el in elements:
        if not isinstance(el, dict) or el.get("kind") != "piece_slot" or el.get("visible") is False:
            continue
        s_idx = int(el.get("slot_index", 0))
        if s_idx < 0 or s_idx >= len(items):
            continue
        it = items[s_idx]
        vtype = str(it.get("variation_type") or "kapak")
        spec = VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])
        w_mm = max(10.0, float(it.get("width_mm") or spec["width_mm"]))
        h_mm = max(10.0, float(it.get("height_mm") or spec["height_mm"]))
        sw = max(0.02, float(el.get("w") or 0.2))
        sh = max(0.02, float(el.get("h") or 0.2))
        slot_pairs.append((s_idx, sw, sh, str(el.get("valign") or ""), w_mm, h_mm))

    if not slot_pairs:
        return meta

    if layout.get("fit_each_slot"):
        for s_idx, sw, sh, sval, wm, hm in slot_pairs:
            item_s = min(sw / wm, sh / hm)
            stage_w_pct = max(8.0, min(100.0, ((item_s * wm) / sw) * 100.0))
            stage_h_pct = max(8.0, min(100.0, ((item_s * hm) / sh) * 100.0))
            items[s_idx]["_stage_w_pct"] = round(stage_w_pct, 3)
            items[s_idx]["_stage_h_pct"] = round(stage_h_pct, 3)
            items[s_idx]["_slot_valign"] = sval or "center"
            _ACTIVE_SLOT_PROPORTIONS[s_idx] = (round(stage_w_pct, 3), round(stage_h_pct, 3), sval or "center")

        meta["items"] = items
        return meta

    if layout.get("row_proportional"):
        tier_scales: dict[float, float] = {}
        for _, sw, sh, _, wm, hm in slot_pairs:
            tier = round(sh, 2)
            sc = min(sw / wm, sh / hm)
            tier_scales[tier] = min(tier_scales[tier], sc) if tier in tier_scales else sc

        for s_idx, sw, sh, sval, wm, hm in slot_pairs:
            tier = round(sh, 2)
            item_s = min(tier_scales[tier], sw / wm, sh / hm)
            stage_w_pct = max(8.0, min(100.0, ((item_s * wm) / sw) * 100.0))
            stage_h_pct = max(8.0, min(100.0, ((item_s * hm) / sh) * 100.0))
            items[s_idx]["_stage_w_pct"] = round(stage_w_pct, 3)
            items[s_idx]["_stage_h_pct"] = round(stage_h_pct, 3)
            items[s_idx]["_slot_valign"] = sval or "center"
            _ACTIVE_SLOT_PROPORTIONS[s_idx] = (round(stage_w_pct, 3), round(stage_h_pct, 3), sval or "center")

        meta["items"] = items
        return meta

    all_scales = [min(sw / wm, sh / hm) for _, sw, sh, _, wm, hm in slot_pairs]
    # Kısa ek yuvaya konan dev Boy Kapak diğer standart kapakları mikroskobik hale getirmesin
    normal_scales = [
        min(sw / wm, sh / hm)
        for _, sw, sh, _, wm, hm in slot_pairs
        if not (hm >= 1750.0 and sh < 0.35)
    ]
    uniform_s = min(normal_scales) if normal_scales else min(all_scales)

    for s_idx, sw, sh, sval, wm, hm in slot_pairs:
        item_s = min(uniform_s, sw / wm, sh / hm)
        stage_w_pct = max(8.0, min(100.0, ((item_s * wm) / sw) * 100.0))
        stage_h_pct = max(8.0, min(100.0, ((item_s * hm) / sh) * 100.0))
        items[s_idx]["_stage_w_pct"] = round(stage_w_pct, 3)
        items[s_idx]["_stage_h_pct"] = round(stage_h_pct, 3)
        items[s_idx]["_slot_valign"] = sval or "center"
        _ACTIVE_SLOT_PROPORTIONS[s_idx] = (round(stage_w_pct, 3), round(stage_h_pct, 3), sval or "center")

    meta["items"] = items
    return meta


def render_page1_textless_for_comfy(
    series_json_path: Path,
    out_dir: Path,
    prefer_lit_pieces: bool = False,
    target_px: int | None = None,
) -> tuple[Path, Path]:
    """Sayfa 1'in yazısız salt-model beyaz fon ve şeffaf alfa silüetini doğrudan baskı çözünürlüğünde (~315 DPI / 2600px) üretir."""
    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    meta = enrich_items_with_slot_proportions(meta, out_dir=out_dir)
    try:
        html_str = render_catalog_html(
            meta,
            out_dir,
            force_page1_only=True,
            page1_render_mode="models_only",
            prefer_lit_pieces=prefer_lit_pieces,
        )
    finally:
        _ACTIVE_SLOT_PROPORTIONS.clear()

    html_path = out_dir / "catalog_page1_models_only.html"
    models_png = out_dir / "page1_models_only.png"
    alpha_png = out_dir / "page1_models_alpha.png"
    html_path.write_text(html_str, encoding="utf-8")
    px_sz = int(CATALOG_PAGE_MM["px_at_96dpi"])
    eff_target_px = int(target_px or COMFY_PRINT_ENHANCE_CONFIG.get("print_target_px", 2600))
    # 210mm @ 96dpi = 793.7008px -> ~3.2758x ile doğrudan ~2600x2600px (314.5 DPI) saf piksel çıktı
    dsf = round(max(3.0, min(4.2, float(eff_target_px) / 793.7008)), 4)

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception:
            browser = p.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page(viewport={"width": px_sz, "height": px_sz}, device_scale_factor=dsf)
            page.goto(html_path.resolve().as_uri(), wait_until="load")
            page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
            page.locator("#page-left").screenshot(path=str(models_png))
            # Şeffaf alfa silüetini çıkarmak için arka planı geçici şeffaf yap
            page.evaluate(
                "() => { document.documentElement.style.background='transparent'; document.body.style.background='transparent'; const el=document.getElementById('page-left'); if(el) el.style.backgroundColor='transparent'; }"
            )
            page.locator("#page-left").screenshot(path=str(alpha_png), omit_background=True)
        finally:
            browser.close()

    print(f"[CatalogPDF] Yazısız 1. Sayfa 315 DPI model katmanı hazır ({dsf:.2f}x): {models_png.name}, {alpha_png.name}")
    return models_png, alpha_png


def render_page1_preview_only(series_json_path: Path, out_dir: Path, force_raw_full: bool = False) -> Path:
    """Antigravity'nin 1. sayfa ölçü ve görsellerini okuyabilmesi için page_left.png dosyasını üretir."""
    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    meta = enrich_items_with_slot_proportions(meta, out_dir=out_dir)
    try:
        html_str = render_catalog_html(
            meta,
            out_dir,
            force_page1_only=True,
            page1_render_mode="full" if force_raw_full else "auto",
        )
    finally:
        _ACTIVE_SLOT_PROPORTIONS.clear()

    html_path = out_dir / "catalog_page1_ref.html"
    left_png = out_dir / "page_left.png"
    html_path.write_text(html_str, encoding="utf-8")
    px_sz = int(CATALOG_PAGE_MM["px_at_96dpi"])

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception:
            browser = p.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page(viewport={"width": px_sz, "height": px_sz}, device_scale_factor=3)
            page.goto(html_path.resolve().as_uri(), wait_until="load")
            page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
            page.locator("#page-left").screenshot(path=str(left_png))
        finally:
            browser.close()

    print(f"[CatalogPDF] 1. Sayfa referans görseli hazır: {left_png.name}")
    return left_png


def build_series_catalog_pdf(series_json_path: Path, out_dir: Path, use_baked_enhance: bool = True) -> Path:
    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    meta = enrich_items_with_slot_proportions(meta, out_dir=out_dir)
    try:
        html_str = render_catalog_html(
            meta,
            out_dir,
            page1_render_mode="auto" if use_baked_enhance else "full",
        )
    finally:
        _ACTIVE_SLOT_PROPORTIONS.clear()

    html_path = out_dir / "catalog_spread.html"
    pdf_path = out_dir / f"{meta['series_slug']}.pdf"
    left_png = out_dir / "page_left.png"
    right_png = out_dir / "page_right.png"
    html_path.write_text(html_str, encoding="utf-8")

    px_sz = int(CATALOG_PAGE_MM["px_at_96dpi"])
    w_mm = f"{int(CATALOG_PAGE_MM['width'])}mm"
    h_mm = f"{int(CATALOG_PAGE_MM['height'])}mm"

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception:
            browser = p.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page(viewport={"width": px_sz, "height": px_sz}, device_scale_factor=3)
            page.goto(html_path.resolve().as_uri(), wait_until="load")
            page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
            page.pdf(
                path=str(pdf_path),
                width=w_mm,
                height=h_mm,
                print_background=True,
                margin={"top": "0mm", "right": "0mm", "bottom": "0mm", "left": "0mm"},
                prefer_css_page_size=True,
            )
            page.locator("#page-left").screenshot(path=str(left_png))
            if page.locator("#page-right").count() > 0:
                page.locator("#page-right").screenshot(path=str(right_png))
            elif right_png.exists():
                right_png.unlink(missing_ok=True)
        finally:
            browser.close()

    print(f"[CatalogPDF] Kare PDF üretildi ({w_mm}×{h_mm}): {pdf_path}")
    return pdf_path


def main() -> None:
    parser = argparse.ArgumentParser(description="HTML/CSS + Playwright Kare Katalog Dizgi Üreticisi")
    parser.add_argument("--series-json", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()
    build_series_catalog_pdf(Path(args.series_json), Path(args.out_dir))


if __name__ == "__main__":
    main()
