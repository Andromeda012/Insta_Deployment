#!/usr/bin/env python3
"""Global Kapak Katalog Fabrikası — Antigravity CLI (agy) ile Sıfırdan 2. Sayfa Showroom Üreticisi.

Özellikler:
  - Resmî Antigravity CLI (`agy`) headless modunu (`agy --mode=auto -p ...`) kullanır.
  - Kullanıcının şirkette açık kendi Antigravity (Pro/Ultra) hesap kotasıyla çalışır; ayrı AI Studio API Key gerekmez.
  - Eski şablon üstüne kapak giydirme / maskeleme yerine 1. Sayfa (page_left.png) ve 3B stüdyo parça
    render'larını (`pieces/*.png`) referans alarak SIFIRDAN fotorealistik mutfak showroom sahnesi üretir.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import ANTIGRAVITY_CONFIG, TEMPLATE_TYPE_ALIASES, VARIATION_SPECS


class AntigravityUnavailableError(RuntimeError):
    """Antigravity CLI (agy) kurulu değil, oturum açılmamış veya görsel üretilemedi."""


def _hex_to_lightness(hex_str: str) -> float:
    """Pure-Python sRGB hex -> CIE L* (0..100) for light-finish anti-glare detection."""
    s = str(hex_str or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return 70.0
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
    except ValueError:
        return 70.0

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    y = 0.2126729 * _lin(r) + 0.7151522 * _lin(g) + 0.0721750 * _lin(b)
    eps = 216.0 / 24389.0
    fy = (y ** (1.0 / 3.0)) if y > eps else ((24389.0 / 27.0) * y + 16.0) / 116.0
    return max(0.0, min(100.0, 116.0 * fy - 16.0))


_ROOM_MOOD_DESCRIPTIONS = {
    "mutfak_01_ada_vitrin": (
        "Bright modern luxury European kitchen with a minimalist central marble island, upper illuminated glass-front "
        "display cabinets (match glazed mullion pattern from Page 1 if glazed variations exist), clean stone countertops, "
        "soft diffused natural window daylight, subtle bar stools, light oak flooring."
    ),
    "mutfak_02_loft_mese": (
        "Warm architectural loft kitchen balancing matte lacquered/membrane cabinetry with subtle natural oak accents, "
        "textured natural stone backsplash, understated brass/dark fixtures, soft even diffused architectural daylight without harsh sun streaks."
    ),
    "mutfak_03_ankastre_ada": (
        "Contemporary tall-tower built-in oven and refrigerator housing flanking a serene work counter and central "
        "waterfall island, recessed LED under-cabinet lighting, clean geometric European cabinetry layout."
    ),
    "mutfak_04_monolitik_nis": (
        "Monolithic architectural travertine stone niche kitchen with clean vertical proportions, warm indirect cove lighting, "
        "floating stone shelf styling, minimal luxury showroom styling."
    ),
    "mutfak_05_simetrik_galeri": (
        "Symmetrical gallery luxury kitchen featuring full uncropped tall pantry & built-in oven columns on left and right, honed marble "
        "work counter and compact 2:3 upper wall cabinets (with warm backlit glazed display center doors when glazed variations are listed), "
        "and a freestanding front marble-topped kitchen island divided into equal-width 400mm modular bays (2:3 Standart Kapak doors and/or 3-high stacked 400x200mm drawers of the exact same 400mm single-module width) clearly in the foreground."
    ),
    "davlumbaz_odak_mutfak": (
        "Architectural close-up focal shot centered on a custom carved range hood canopy mounted over a sleek cooktop "
        "and veined marble backsplash, flanked cleanly by matching upper cabinet doors."
    ),
}

_NO_ISLAND_ROOM_DESCRIPTIONS = {
    "mutfak_01_ada_vitrin": (
        "Bright modern luxury European L-wall / straight-wall kitchen showcasing a warm architectural living space (NO center island): "
        "upper illuminated glass-front display cabinets matching Page 1 glazed grids, rich veined stone countertop with artisan ceramic styling, "
        "tall floor-to-ceiling black steel window, a sculpted oak dining table with designer chairs tucked cleanly to a foreground corner, textured area rug, and indoor olive tree."
    ),
    "mutfak_02_loft_mese": (
        "Warm lived-in architectural loft kitchen wall composition with open walkway in front of base cabinets (NO center island), "
        "styled generously with oak bistro dining corner in foreground, sculptural ceramic vessels, hanging pendant fixture, woven wool runner rug, and warm natural wood accents."
    ),
    "mutfak_03_ankastre_ada": (
        "Contemporary architectural built-in oven & pantry tower wall flanking a richly styled veined stone work counter and base cabinetry (NO center island), "
        "finished as a generous warm living kitchen with foreground linen-draped side dining table, textured bouclé chairs, potted foliage, and culinary tabletop vignette."
    ),
    "mutfak_04_monolitik_nis": (
        "Monolithic travertine stone niche linear kitchen wall with tall clean vertical proportions, warm indirect cove light, "
        "and a warmly decorated living foreground (NO center island) featuring an oval stone coffee/dining table to the side, natural wool rug, and tall ceramic greenery."
    ),
    "mutfak_05_simetrik_galeri": (
        "Symmetrical luxury architectural kitchen elevation featuring tall pantry & built-in oven columns, richly styled marble work counter, "
        "base doors/drawers, and backlit glazed upper cabinets across an inviting lived-in European dining-kitchen foreground (NO center island)."
    ),
}

_CAMERA_ANGLE_RULES = {
    "front": (
        "CAMERA ANGLE — STRAIGHT-ON FRONTAL ELEVATION: Position camera squarely facing the main cabinetry run perpendicular to the front doors, "
        "clean symmetrical parallel verticals and horizontals, balanced architectural catalog elevation."
    ),
    "three_quarter_right": (
        "CAMERA ANGLE — RIGHT THREE-QUARTER OBLIQUE PERSPECTIVE: Shoot from a right-hand 3/4 diagonal viewpoint looking gently left "
        "across the kitchen run so cabinet depth, door reveal shadows, countertop perspective, and flanking walls read clearly."
    ),
    "three_quarter_left": (
        "CAMERA ANGLE — LEFT THREE-QUARTER OBLIQUE PERSPECTIVE: Shoot from a left-hand 3/4 diagonal viewpoint looking gently right "
        "across the kitchen run so cabinet depth, door reveal shadows, countertop perspective, and flanking walls read clearly."
    ),
    "wide_editorial": (
        "CAMERA ANGLE — WIDE EDITORIAL PERSPECTIVE: Step camera slightly back to capture a sweeping architectural showroom perspective "
        "showing full-height room volume, wide floor expanse, and complete cabinetry architecture."
    ),
}

_ISLAND_MODE_RULES = {
    "with_island": (
        "ISLAND COMPOSITION — WITH CENTRAL MARBLE ISLAND (STRICT EQUAL-WIDTH 400mm MODULAR COLUMN GRID): "
        "Place a freestanding stone waterfall island cleanly in the mid/foreground divided strictly into 4 or 5 EQUAL-WIDTH 400mm vertical columns side-by-side: "
        "every island door bay MUST be one 400x600mm (true 2:3 vertical rectangle — NEVER squat 1:1 square!) Standart Kapak rendering the EXACT SAME multi-stepped / raised-bead CNC profile as ref_cnc_macro.png (NEVER simplified into a plain 1-groove Shaker border on the island!), "
        "and every island drawer bay MUST stack 3 x (400x200mm, 2:1) Çekmece drawers totaling 600mm height and sharing the EXACT SAME 400mm single-module width as ONE Standart Kapak beside it (ZERO wide 800mm/900mm 4:1 double drawers!)."
    ),
    "no_island": (
        "ISLAND COMPOSITION — STRICTLY NO KITCHEN ISLAND & GENEROUS LIVING-SPACE DECOR: Do NOT place ANY center island, peninsula, or bar stools blocking the lower cabinets! "
        "Keep every wall, base cabinet, drawer, and pantry door clearly visible along the cabinetry run, AND BE GENEROUS WITH LIFESTYLE DECOR so the room feels like a rich lived-in luxury European home rather than a bare empty floor: "
        "place a sculpted oak or travertine round dining table cleanly off to a foreground side/corner with curated designer chairs (never blocking cabinet doors), a large textured woven wool/jute rug warming the oak planks, a tall potted olive/ficus tree by the window, architectural pendant lighting overhead, and abundant curated countertop vignettes (wooden cutting boards, stoneware ceramics, linen towel, espresso station, fresh greenery/fruit bowl)."
    ),
}

_ATMOSPHERE_RULES = {
    "daylight_warm": (
        "ATMOSPHERE & LIGHTING — WARM DIFFUSED NATURAL DAYLIGHT: Soft indirect sheer-filtered daylight through floor-to-ceiling black steel window (ZERO harsh direct sunbeams or blown-out white glare streaks on cabinet doors), honed marble/travertine stone, "
        "warm natural oak flooring, inviting Architectural Digest daylight tone."
    ),
    "bright_nordic": (
        "ATMOSPHERE & LIGHTING — CRISP NORDIC MINIMALIST: Balanced soft diffused Nordic morning daylight (even matte exposure, ZERO overexposed white glare hotspots on cabinet fronts), clean chalk-white plaster walls, "
        "white Carrara marble counters, bleached oak planks, serene gallery simplicity."
    ),
    "moody_luxury": (
        "ATMOSPHERE & LIGHTING — EVENING LUXURY SHOWROOM: Dramatic sophisticated ambiance, recessed warm 2700K indirect cove & under-cabinet LED strips, "
        "deep veined dark Pietra/Calacatta stone accents, subtle brushed brass or matte black fixtures."
    ),
    "editorial_loft": (
        "ATMOSPHERE & LIGHTING — ORGANIC LOFT & TRAVERTINE: Rich tactile natural travertine stone counters and backsplash, "
        "smoked warm walnut/oak accents, sculpted ceramic vessels, soft indirect warm architectural daylight (ZERO harsh sunbeam streaks on cabinets)."
    ),
}


def _adapt_room_mood_for_options(room_key: str, kitchen_island: str) -> str:
    if kitchen_island == "no_island" and room_key in _NO_ISLAND_ROOM_DESCRIPTIONS:
        return _NO_ISLAND_ROOM_DESCRIPTIONS[room_key]
    return _ROOM_MOOD_DESCRIPTIONS.get(room_key, _ROOM_MOOD_DESCRIPTIONS["mutfak_05_simetrik_galeri"])


_BEDROOM_STYLE_DESCRIPTIONS = {
    "butik_gardrop": (
        "Luxury European master bedroom architectural showroom featuring a tall fitted floor-to-ceiling wardrobe wall "
        "combining tall Boy Kapak wardrobe doors and warm backlit glazed vitrine display sections (ONLY if glazed variations are listed), "
        "paired with a matching wide multi-drawer chest/dresser (Şifonyer) and fluted/molded bedside nightstands (Komodin) beside a tailored upholstered bed."
    ),
    "giyinme_odasi": (
        "Refined architectural boutique walk-in dressing room (giyinme odası) showcasing symmetrical perimeter full-height fitted wardrobes "
        "clad in Boy Kapak / Standart Kapak fronts with soft interior LED closet lighting, flanked by low storage cabinets and natural travertine countertops."
    ),
    "modern_suit": (
        "Minimalist contemporary European master bedroom suite combining a seamless fitted architectural wardrobe wall, "
        "low floating drawer credenza/console clad in matching doors and drawers, soft upholstered headboard edge, warm wide-plank oak floor, and natural stone lamp."
    ),
    "klasik_yatak_odasi": (
        "Warm classic European country luxury bedroom showroom featuring tall tailored armoire cabinetry, matching chest of drawers, "
        "linen drapery framing tall natural-light windows, herringbone oak parquet flooring, and understated architectural wall panelling."
    ),
}

_BEDROOM_NO_ISLAND_STYLE_DESCRIPTIONS = {
    "butik_gardrop": (
        "Spacious luxury European master bedroom suite with an open timber-and-rug foreground (NO center dressing island blocking the doors): "
        "full architectural wardrobe wall + matching dresser (Şifonyer) cleanly unobstructed, with a tailored linen bed corner and textured lounge bench tucked to one foreground side."
    ),
    "giyinme_odasi": (
        "Architectural boutique dressing-room gallery with completely open central parquet floor (NO center dressing island), "
        "letting the full-height Boy Kapak wardrobe wall, illuminated vitrine bays, and drawer banks stand cleanly visible above a large textured wool rug and sculptural velvet bench off to the side."
    ),
    "modern_suit": (
        "Serene minimalist master suite wall showcasing unobstructed fitted wardrobes and matching drawer credenza (NO center island), "
        "generously styled with an organic travertine side table, soft bouclé armchair in the foreground corner, tall indoor olive tree, and natural linen bed edge."
    ),
    "klasik_yatak_odasi": (
        "Warm European bedroom showroom showcasing unobstructed classic wardrobe doors and chest of drawers (NO center island), "
        "framed by draped sheers, warm bedside pendant light, large woven area rug, and tailored upholstered bed edge to the foreground side."
    ),
}

_BEDROOM_ISLAND_RULES = {
    "with_island": (
        "BEDROOM DRESSING ISLAND / VANITY CONSOLE (EQUAL-WIDTH 400mm MODULAR COLUMNS) — Place a sleek freestanding boutique dressing island / low chest console cleanly in the center/foreground "
        "divided strictly into equal-width 400mm vertical columns (3-high stacked 400x200mm 2:1 Çekmece drawers and/or 400x600mm 2:3 Standart Kapak bays — ZERO wide 800mm double drawers!), topped with a honed marble tray and minimal boutique styling (never taller than waist height so behind wardrobe doors stay visible)."
    ),
    "no_island": (
        "BEDROOM FLOOR COMPOSITION — STRICTLY NO CENTER DRESSING ISLAND & GENEROUS LIFESTYLE DECOR: Do NOT place ANY center cabinet island blocking the lower wardrobe/dresser doors! "
        "Keep the fitted wardrobe, tall Boy Kapak doors, glazed bays, and dresser drawers clearly unobstructed along the main architecture, AND style the room richly like an inviting lived-in European master suite: "
        "soft upholstered bed corner or tailored bouclé bedroom bench tucked cleanly to a foreground edge (never blocking cabinet doors), large woven wool rug across warm wood parquet, sculptural floor/table lamp, ceramic vase with greenery, and framed linen artwork."
    ),
}


def _adapt_bedroom_mood(style_key: str, bedroom_island: str) -> str:
    if bedroom_island == "no_island" and style_key in _BEDROOM_NO_ISLAND_STYLE_DESCRIPTIONS:
        return _BEDROOM_NO_ISLAND_STYLE_DESCRIPTIONS[style_key]
    return _BEDROOM_STYLE_DESCRIPTIONS.get(style_key, _BEDROOM_STYLE_DESCRIPTIONS["butik_gardrop"])


_RESERVED_PIPELINE_FILENAMES = {
    "page_left.png",
    "page_right.png",
    "page1_models_only.png",
    "page1_models_alpha.png",
    "page1_studio_lit.png",
    "page1_print.png",
    "kitchen_print.png",
    "kitchen_doors_rgba.png",
    "kitchen_precomp.png",
    "depth_map.png",
    "canny_map.png",
    "studio_doors.png",
    ".kitchen_scene_backup.png",
}


def is_white_studio_backdrop_image(p: Path) -> bool:
    """Sayfa 1 beyaz zeminli stüdyo kapak görselinin yanlışlıkla Sayfa 2 mutfak diye alınmasını engeller."""
    if not p or not p.exists() or not p.is_file():
        return False
    try:
        import numpy as np

        with Image.open(p) as im:
            rgb = im.convert("RGB").resize((160, 160), Image.Resampling.BILINEAR)
            arr = np.asarray(rgb, dtype=np.uint8)
        pure_white = (arr[..., 0] >= 247) & (arr[..., 1] >= 247) & (arr[..., 2] >= 247)
        top_band = pure_white[:14, :]
        left_band = pure_white[:, :14]
        right_band = pure_white[:, -14:]
        edge_white_ratio = float(np.mean(np.concatenate([top_band.ravel(), left_band.ravel(), right_band.ravel()])))
        total_white_ratio = float(np.mean(pure_white))
        return edge_white_ratio >= 0.88 and total_white_ratio >= 0.52
    except Exception:
        return False


def find_agy_executable(explicit: str | None = None) -> str:
    """Bilgisayardaki resmî Antigravity CLI (agy) yürütücüsünü bulur."""
    candidates: list[str] = []
    for cand in (
        explicit,
        ANTIGRAVITY_CONFIG.get("cli_exe"),
        os.environ.get("AGY_EXE", ""),
        shutil.which("agy.exe"),
        shutil.which("agy.cmd"),
        shutil.which("agy"),
    ):
        if cand and str(cand).strip():
            candidates.append(str(cand).strip())

    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    roaming_app = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    extra_paths = [
        home / ".antigravity" / "bin" / "agy.exe",
        home / ".antigravity" / "bin" / "agy.cmd",
        home / ".local" / "bin" / "agy.exe",
        home / ".local" / "bin" / "agy",
        local_app / "Programs" / "antigravity" / "agy.exe",
        local_app / "Programs" / "Antigravity" / "agy.exe",
        local_app / "antigravity-cli" / "agy.exe",
        local_app / "antigravity" / "agy.exe",
        roaming_app / "npm" / "agy.cmd",
        Path("/usr/local/bin/agy"),
    ]
    candidates.extend(str(p) for p in extra_paths)

    for c in candidates:
        p = Path(c)
        if p.exists() and p.is_file():
            return str(p)

    raise AntigravityUnavailableError(
        "Antigravity CLI (agy) bilgisayarda bulunamadi. Sirket bilgisayarinda PowerShell acip şu komutu calistirin:\n"
        "  irm https://antigravity.google/cli/install.ps1 | iex\n"
        "Kurulumdan sonra 'agy' calistirip kendi Google/Antigravity hesabinizla giris yapin."
    )


def inspect_agy_status() -> dict:
    """Köprü UI durum çubuğu için Antigravity CLI ve oturum bilgisini döndürür."""
    try:
        exe = find_agy_executable()
    except AntigravityUnavailableError:
        return {"agy_ready": False, "agy_installed": False, "agy_logged_in": False, "agy_exe": "", "agy_version": ""}

    ver = ""
    try:
        res = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
        )
        ver = (res.stdout or res.stderr or "").strip().splitlines()[0][:80] if (res.stdout or res.stderr) else ""
    except Exception:
        ver = ""

    logged_in = True
    try:
        st_res = subprocess.run(
            [exe, "login", "--status"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
        )
        msg_l = f"{st_res.stdout or ''}\n{st_res.stderr or ''}".lower()
        if st_res.returncode == 1 and not any(tok in msg_l for tok in ("unknown", "unrecognized", "invalid")):
            logged_in = False
        elif any(tok in msg_l for tok in ("not logged in", "not authenticated", "signed out")):
            logged_in = False
    except Exception:
        pass

    return {
        "agy_ready": True,
        "agy_installed": True,
        "agy_logged_in": logged_in,
        "agy_exe": exe,
        "agy_version": ver or "kurulu",
    }


def collect_reference_pieces(meta: dict, out_dir: Path) -> list[tuple[dict, Path]]:
    """Sayfa 1'de üretilen gerçek 3B parça PNG dosyalarını varyasyon bilgisiyle eşler."""
    results: list[tuple[dict, Path]] = []
    manifest_path = out_dir / "pieces_manifest.json"
    if manifest_path.exists():
        try:
            mdata = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            for pit in mdata.get("items") or []:
                rel = str(pit.get("png_relpath") or "").strip()
                if rel:
                    fp = (out_dir / rel).resolve()
                    if fp.exists():
                        results.append((pit, fp))
        except Exception:
            pass
    if results:
        return results

    pieces_dir = out_dir / "pieces"
    if pieces_dir.exists():
        pngs = sorted(pieces_dir.glob("*.png"), key=lambda p: p.name.lower())
        for idx, png_f in enumerate(pngs):
            it = (meta.get("items") or [{}])[min(idx, max(0, len(meta.get("items") or []) - 1))] if meta.get("items") else {}
            results.append((it, png_f))
    return results


def _select_priority_piece_refs(piece_refs: list[tuple[dict, Path]], tpl_type: str, max_count: int = 2) -> list[tuple[dict, Path]]:
    """Aşırı çok read_file turu harcamamak için en bilgilendirici 1-2 yakın çekim parça görselini seçer."""
    if not piece_refs:
        return []
    picked: list[tuple[dict, Path]] = []
    used_paths: set[Path] = set()

    solid_priority = ("davlumbaz",) if tpl_type in {"C", "C1"} else ("kapak", "standart_kapak", "boy_kapak", "sag", "sol")
    for target_vt in solid_priority:
        hit = next(((pit, fp) for pit, fp in piece_refs if str(pit.get("variation_type") or "").lower() == target_vt), None)
        if hit:
            picked.append(hit)
            used_paths.add(hit[1].resolve())
            break

    glazed_hit = next(
        (
            (pit, fp)
            for pit, fp in piece_refs
            if fp.resolve() not in used_paths
            and ("cam" in str(pit.get("variation_type") or "").lower() or bool(pit.get("is_glazed")))
        ),
        None,
    )
    if glazed_hit and len(picked) < max_count:
        picked.append(glazed_hit)
        used_paths.add(glazed_hit[1].resolve())

    for pit, fp in piece_refs:
        if len(picked) >= max_count:
            break
        if fp.resolve() not in used_paths:
            picked.append((pit, fp))
            used_paths.add(fp.resolve())
    return picked[:max_count]


def _single_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def build_cnc_macro_reference_sheet(piece_refs: list[tuple[dict, Path]], out_dir: Path) -> tuple[Path | None, Path | None]:
    """Generate a solid-background RGB reference sheet with a 3.2x magnified corner & cross-section molding crop,
    plus an optional solid-background RGB glazed door close-up so generate_image never loses thin CNC details."""
    if not piece_refs:
        return None, None

    solid_item = None
    for target_vt in ("kapak", "standart_kapak", "boy_kapak", "sag", "sol", "davlumbaz"):
        solid_item = next(((pit, fp) for pit, fp in piece_refs if str(pit.get("variation_type") or "").lower() == target_vt and fp.exists()), None)
        if solid_item:
            break
    if solid_item is None:
        solid_item = next(((pit, fp) for pit, fp in piece_refs if "cam" not in str(pit.get("variation_type") or "").lower() and fp.exists()), None)

    glazed_item = next(
        (
            (pit, fp)
            for pit, fp in piece_refs
            if fp.exists() and ("cam" in str(pit.get("variation_type") or "").lower() or bool(pit.get("is_glazed")))
        ),
        None,
    )

    macro_path: Path | None = None
    glazed_path: Path | None = None
    bg_color = (245, 244, 240)
    border_color = (195, 192, 184)
    divider_color = (205, 202, 194)

    from PIL import ImageDraw, ImageFilter, ImageStat

    # Detect light door finishes (e.g. Soft Aytaşı, Saten Beyaz, Beyaz Huş) so macro reference card uses high-contrast slate backdrop
    probe_item = solid_item or glazed_item
    is_light_door = False
    if probe_item is not None:
        try:
            _pim = Image.open(probe_item[1]).convert("RGBA")
            _pa = _pim.getchannel("A")
            _st = ImageStat.Stat(_pim.convert("L"), mask=_pa)
            if _st.count and _st.count[0] > 40 and float(_st.mean[0]) >= 182.0:
                is_light_door = True
                bg_color = (78, 82, 88)
                border_color = (128, 133, 142)
                divider_color = (118, 122, 130)
        except Exception:
            pass

    def _to_opaque_rgb(src_p: Path) -> Image.Image:
        im = Image.open(src_p).convert("RGBA")
        # Crop tightly to opaque door bounding box
        alpha = im.getchannel("A")
        bbox = alpha.getbbox()
        if bbox:
            im = im.crop(bbox)
        bg = Image.new("RGBA", im.size, (*bg_color, 255))
        return Image.alpha_composite(bg, im).convert("RGB")

    if solid_item is not None:
        try:
            door_rgb = _to_opaque_rgb(solid_item[1])
            dw, dh = door_rgb.size
            if dw >= 80 and dh >= 80:
                canvas_w, canvas_h = 1360, 920
                canvas = Image.new("RGB", (canvas_w, canvas_h), bg_color)

                # Left column: full door proportionally fitted (100% unsharpened true color)
                left_max_w, left_max_h = 540, 840
                sc = min(left_max_w / float(dw), left_max_h / float(dh))
                fw, fh = max(40, int(round(dw * sc))), max(40, int(round(dh * sc)))
                full_resized = door_rgb.resize((fw, fh), Image.Resampling.LANCZOS)
                lx = 36 + (left_max_w - fw) // 2
                ly = (canvas_h - fh) // 2
                canvas.paste(full_resized, (lx, ly))

                # Subtle vertical Hairline Divider
                draw = ImageDraw.Draw(canvas)
                draw.line([(608, 36), (608, canvas_h - 36)], fill=divider_color, width=2)

                # Right Top: 3.2x Upper-Left Corner & Stepped Molding Macro Crop (x: 0..48%, y: 0..40%)
                c1_w = max(40, int(round(dw * 0.48)))
                c1_h = max(40, int(round(dh * 0.40)))
                corner_crop = door_rgb.crop((0, 0, c1_w, c1_h))
                q_w, q_h = 700, 412
                c1_sc = min(q_w / float(c1_w), q_h / float(c1_h))
                c1_rw, c1_rh = int(round(c1_w * c1_sc)), int(round(c1_h * c1_sc))
                corner_zoom = corner_crop.resize((c1_rw, c1_rh), Image.Resampling.LANCZOS)
                if is_light_door:
                    corner_zoom = corner_zoom.filter(ImageFilter.UnsharpMask(radius=2.2, percent=135, threshold=2))
                qx = 632 + (q_w - c1_rw) // 2
                qy = 36 + (q_h - c1_rh) // 2
                canvas.paste(corner_zoom, (qx, qy))
                draw.rectangle([qx - 1, qy - 1, qx + c1_rw + 1, qy + c1_rh + 1], outline=border_color, width=1)

                # Right Bottom: Middle-Left Cross-Section Stile -> Center Crop (x: 0..55%, y: 34..66%)
                y2_0 = max(0, min(dh - 40, int(round(dh * 0.34))))
                y2_1 = max(y2_0 + 36, min(dh, int(round(dh * 0.66))))
                x2_1 = max(40, min(dw, int(round(dw * 0.55))))
                band_crop = door_rgb.crop((0, y2_0, x2_1, y2_1))
                c2_sc = min(q_w / float(band_crop.size[0]), q_h / float(band_crop.size[1]))
                c2_rw, c2_rh = int(round(band_crop.size[0] * c2_sc)), int(round(band_crop.size[1] * c2_sc))
                band_zoom = band_crop.resize((c2_rw, c2_rh), Image.Resampling.LANCZOS)
                if is_light_door:
                    band_zoom = band_zoom.filter(ImageFilter.UnsharpMask(radius=2.2, percent=135, threshold=2))
                bx = 632 + (q_w - c2_rw) // 2
                by = 472 + (q_h - c2_rh) // 2
                canvas.paste(band_zoom, (bx, by))
                draw.rectangle([bx - 1, by - 1, bx + c2_rw + 1, by + c2_rh + 1], outline=border_color, width=1)

                macro_out = out_dir / "ref_cnc_macro.png"
                canvas.save(macro_out, "PNG")
                macro_path = macro_out
        except Exception as exc:
            print(f"[Antigravity] CNC macro referans görseli oluşturulamadı: {exc}")

    if glazed_item is not None:
        try:
            g_rgb = _to_opaque_rgb(glazed_item[1])
            gw, gh = g_rgb.size
            if max(gw, gh) > 1000:
                sc = 1000.0 / float(max(gw, gh))
                g_rgb = g_rgb.resize((max(48, int(round(gw * sc))), max(48, int(round(gh * sc)))), Image.Resampling.LANCZOS)
            g_pad = Image.new("RGB", (g_rgb.size[0] + 64, g_rgb.size[1] + 64), bg_color)
            g_pad.paste(g_rgb, (32, 32))
            glazed_out = out_dir / "ref_glazed_rgb.png"
            g_pad.save(glazed_out, "PNG")
            glazed_path = glazed_out
        except Exception:
            pass

    return macro_path, glazed_path


def build_antigravity_scene_prompt(
    meta: dict,
    page1_path: Path | None,
    piece_refs: list[tuple[dict, Path]],
    out_kitchen_path: Path,
    claude_directives: dict | None = None,
    macro_ref_path: Path | None = None,
    glazed_ref_path: Path | None = None,
) -> tuple[str, str]:
    """1. Sayfa ve en kritik 1-2 3B parça render'ından SIFIRDAN mutfak/davlumbaz üretecek tam + tek-satır talimatları hazırlar."""
    raw_tpl = str(meta.get("template_type") or "A1").strip().upper()
    tpl_type = TEMPLATE_TYPE_ALIASES.get(raw_tpl, raw_tpl)
    model_code = str(meta.get("model_code") or "GK").strip()
    series_name = str(meta.get("series_name") or model_code).strip()
    series_group = str(meta.get("series_group") or "Standart Seri").strip()
    color_name = str(meta.get("color_name") or "Soft Gri").strip()
    color_hex = str(meta.get("color_hex") or "#D8DCE0").strip()
    finishes = meta.get("finishes") or {}
    handle_style = str(meta.get("handle_style") or "none").strip().lower()
    handle_color = str(meta.get("handle_color") or "brushed_gold").strip().lower()
    room_key = str(meta.get("room_template") or "mutfak_05_simetrik_galeri").strip()
    compatible_doors = str(meta.get("compatible_doors") or "").strip()
    notes = str(meta.get("notes") or "").strip()

    if finishes.get("parlak"):
        finish_desc = "high-gloss lacquered finish with refined subtle reflections"
    elif finishes.get("hareli"):
        finish_desc = "fine vertical woodgrain textured membrane finish"
    else:
        finish_desc = "velvety matte soft-touch lacquered/membrane finish"

    handle_color_map = {
        "brushed_gold": "warm brushed satin brass / matte gold",
        "matte_black": "deep matte black anodized metal",
        "brushed_nickel": "brushed satin nickel / stainless steel inox",
        "antique_bronze": "aged antique bronze / dark patinated brass",
        "chrome": "polished mirror chrome",
        "champagne": "soft champagne satin metallic gold",
        "anthracite": "smoked anthracite / gunmetal brushed metal",
    }
    h_color_desc = handle_color_map.get(handle_color, "warm brushed satin brass / matte gold")

    handle_style_map = {
        "minimal_bar": (
            f"sleek minimalist slim linear bar handles in {h_color_desc}, mounted cleanly vertically along the outer opening stiles "
            f"of tall/wall/base doors and horizontally centered on drawers"
        ),
        "t_bar": (
            f"modern architectural cylindrical T-bar handles in {h_color_desc}, mounted cleanly on the outer stiles of doors "
            f"and centered horizontally on drawers"
        ),
        "classic_knob": (
            f"refined classic round furniture knob handles in {h_color_desc}, centered cleanly in the middle of the outer vertical opening frame stile "
            f"at ergonomic latch height on every door (NEVER perched on the extreme outer corner tip of an island or wall door!) and centered horizontally/vertically on every drawer"
        ),
        "cup_pull": (
            f"classic half-moon shell/cup pull handles in {h_color_desc} centered horizontally on drawers, paired with matching {h_color_desc} round knobs on tall and cabinet doors"
        ),
        "arch_pull": (
            f"sculpted curved classic bridge/arch handles in {h_color_desc}, mounted vertically along door outer stiles and horizontally centered on drawers"
        ),
        "hidden_profile": (
            f"sleek integrated recessed Gola / edge-lip profile handles in {h_color_desc} cleanly tucked along door/drawer edges"
        ),
    }
    if handle_style in handle_style_map:
        _has_tall_items = any(
            str(it.get("variation_type") or "").lower() in {"boy_kapak", "boy"}
            for it in (meta.get("items") or [pit for pit, _ in piece_refs])
        )
        tall_handle_note = (
            " BOY KAPAK HANDLE PLACEMENT RULE: On tall Boy Kapak doors ONLY, ALWAYS mount the handle on the outer vertical opening stile "
            "specifically aligned with the horizontal divider rail where the upper and lower panels meet (at the upper/lower split junction, NEVER at the geometric 50% vertical center of the door or over the center ornament)."
            if _has_tall_items
            else ""
        )
        handle_desc = (
            f"MANDATORY HARDWARE — {handle_style_map[handle_style]}. "
            f"Every single cabinet door, tall pantry door, glazed door, and drawer MUST clearly show this exact {handle_style} hardware in consistent {h_color_desc} finish."
            f"{tall_handle_note}"
        )
    else:
        handle_desc = "100% handleless architectural fronts (ZERO protruding handles)"

    spec_lines: list[str] = []
    compact_specs: list[str] = []
    ref_paths: list[Path] = []
    ref_file_lines: list[str] = []

    if macro_ref_path and macro_ref_path.exists():
        mp = macro_ref_path.resolve()
        ref_paths.append(mp)
        ref_file_lines.append(
            f"- PRIORITY #1 CNC MOLDING MACRO SHEET (full door + 3.2x zoomed upper-left corner & stile cross-section — MUST pass to generate_image!): {mp}"
        )

    if page1_path and page1_path.exists():
        rp = page1_path.resolve()
        ref_paths.append(rp)
        ref_file_lines.append(f"- PRIORITY #2 Full Page 1 catalog layout & dimensions/swatch (MUST pass to generate_image!): {rp}")

    if glazed_ref_path and glazed_ref_path.exists():
        gp = glazed_ref_path.resolve()
        ref_paths.append(gp)
        ref_file_lines.append(f"- PRIORITY #3 Close-up Glazed Door RGB render: {gp}")
    else:
        key_pieces = _select_priority_piece_refs(piece_refs, tpl_type, max_count=1 if (macro_ref_path and macro_ref_path.exists()) else 2)
        for pit, fp in key_pieces:
            rp = fp.resolve()
            if rp in ref_paths:
                continue
            vtype = str(pit.get("variation_type") or "kapak")
            vspec = VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])
            lbl = str(pit.get("label") or vspec["tr_label"])
            ref_paths.append(rp)
            ref_file_lines.append(f"- Close-up 3D render ({lbl}): {rp}")

    for pit, fp in piece_refs:
        vtype = str(pit.get("variation_type") or "kapak")
        vspec = VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])
        lbl = str(pit.get("label") or vspec["tr_label"])
        w_mm = int(round(float(pit.get("width_mm") or vspec["width_mm"])))
        h_mm = int(round(float(pit.get("height_mm") or vspec["height_mm"])))
        spec_lines.append(f"- {lbl} ({vtype}): {w_mm} x {h_mm} mm | {fp.resolve()}")
        compact_specs.append(f"{lbl}={w_mm}x{h_mm}mm")

    if not spec_lines:
        for it in (meta.get("items") or []):
            vtype = str(it.get("variation_type") or "kapak")
            vspec = VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])
            lbl = str(it.get("label") or vspec["tr_label"])
            w_mm = int(it.get("width_mm") or vspec["width_mm"])
            h_mm = int(it.get("height_mm") or vspec["height_mm"])
            spec_lines.append(f"- {lbl}: {w_mm} x {h_mm} mm")
            compact_specs.append(f"{lbl}={w_mm}x{h_mm}mm")

    kitchen_camera = str(meta.get("kitchen_camera") or "front").strip().lower()
    kitchen_island = str(meta.get("kitchen_island") or "with_island").strip().lower()
    kitchen_atmosphere = str(meta.get("kitchen_atmosphere") or "daylight_warm").strip().lower()
    kitchen_custom_prompt = str(meta.get("kitchen_custom_prompt") or "").strip()

    mood_desc = _adapt_room_mood_for_options(room_key, kitchen_island)
    camera_rule = _CAMERA_ANGLE_RULES.get(kitchen_camera, _CAMERA_ANGLE_RULES["front"])
    island_rule = _ISLAND_MODE_RULES.get(kitchen_island, _ISLAND_MODE_RULES["with_island"])
    atmosphere_rule = _ATMOSPHERE_RULES.get(kitchen_atmosphere, _ATMOSPHERE_RULES["daylight_warm"])
    custom_dir_rule = (
        f"USER CUSTOM ART DIRECTION (follow strictly alongside exact door geometry & inventory): {kitchen_custom_prompt}."
        if kitchen_custom_prompt
        else ""
    )
    raw_items = list(meta.get("items") or [])
    is_bedroom = (tpl_type == "A2")
    if is_bedroom:
        bedroom_style = str(meta.get("bedroom_style") or "butik_gardrop").strip().lower()
        bedroom_camera = str(meta.get("bedroom_camera") or kitchen_camera or "front").strip().lower()
        bedroom_island = str(meta.get("bedroom_island") or kitchen_island or "with_island").strip().lower()
        bedroom_atmosphere = str(meta.get("bedroom_atmosphere") or kitchen_atmosphere or "daylight_warm").strip().lower()
        bedroom_custom_prompt = str(meta.get("bedroom_custom_prompt") or kitchen_custom_prompt or "").strip()

        mood_desc = _adapt_bedroom_mood(bedroom_style, bedroom_island)
        camera_rule = _CAMERA_ANGLE_RULES.get(bedroom_camera, _CAMERA_ANGLE_RULES["front"]).replace("the kitchen run", "the bedroom wardrobe & dresser cabinetry")
        island_rule = _BEDROOM_ISLAND_RULES.get(bedroom_island, _BEDROOM_ISLAND_RULES["with_island"])
        atmosphere_rule = _ATMOSPHERE_RULES.get(bedroom_atmosphere, _ATMOSPHERE_RULES["daylight_warm"]).replace("counters and backsplash", "dressers, linen textures and stone surfaces")
        custom_dir_rule = (
            f"USER CUSTOM ART DIRECTION (follow strictly alongside exact door geometry & inventory): {bedroom_custom_prompt}."
            if bedroom_custom_prompt
            else ""
        )
        scene_direction_line = (
            f"Bedroom Style={bedroom_style} | Camera={bedroom_camera} | Dressing Island={bedroom_island} | Atmosphere={bedroom_atmosphere}"
            f"{(' | Custom=' + bedroom_custom_prompt) if bedroom_custom_prompt else ''}"
        )
    else:
        scene_direction_line = (
            f"Camera={kitchen_camera} | Island={kitchen_island} | Atmosphere={kitchen_atmosphere}"
            f"{(' | Custom=' + kitchen_custom_prompt) if kitchen_custom_prompt else ''}"
        )
    if not raw_items and piece_refs:
        raw_items = [pit for pit, _ in piece_refs]

    has_glazed = any(
        "cam" in str(it.get("variation_type") or "").lower() or bool(it.get("is_glazed"))
        for it in raw_items
    )
    has_tall = any(str(it.get("variation_type") or "").lower() in {"boy_kapak", "boy"} for it in raw_items)
    has_drawer = any("cekmece" in str(it.get("variation_type") or "").lower() for it in raw_items)

    allowed_list: list[str] = []
    allowed_ratios: list[str] = []
    glazed_locks: list[str] = []
    for it in raw_items:
        vt = str(it.get("variation_type") or "kapak").lower()
        vspec = VARIATION_SPECS.get(vt, VARIATION_SPECS["kapak"])
        lbl = str(it.get("label") or vspec["tr_label"])
        w_mm = int(round(float(it.get("width_mm") or vspec["width_mm"])))
        h_mm = int(round(float(it.get("height_mm") or vspec["height_mm"])))
        if f"{lbl} ({w_mm}x{h_mm}mm)" not in allowed_list:
            allowed_list.append(f"{lbl} ({w_mm}x{h_mm}mm)")
            ratio_desc = (
                f"{lbl}={w_mm}x{h_mm}mm (2:1 horizontal drawer matching EXACT SAME single-module width as Standart Kapak — NEVER stretched into extra-wide double drawers)"
                if "cekmece" in vt
                else (
                    f"{lbl}={w_mm}x{h_mm}mm (ONE SINGLE CONTINUOUS UNSPLIT full-height vertical door slab — NEVER cut or split horizontally into two separate stacked doors)"
                    if vt in {"boy_kapak", "boy"}
                    else f"{lbl}={w_mm}x{h_mm}mm (crisp ~2:3 vertical door panel ONLY — exact uniform module width)"
                )
            )
            allowed_ratios.append(ratio_desc)
        if vt == "4karecam":
            glazed_locks.append(f"{lbl} MUST stay a single {w_mm}x{h_mm}mm frame divided into 2x2 = 4 square panes (NEVER split into 1x2)")
        elif vt == "6karecam":
            glazed_locks.append(f"{lbl} MUST stay a single {w_mm}x{h_mm}mm frame divided into 2x3 = 6 rectangular panes (NEVER split vertically)")
        elif vt == "8karecam":
            glazed_locks.append(f"{lbl} MUST stay a single {w_mm}x{h_mm}mm frame divided into 2x4 = 8 panes (NEVER split vertically)")
        elif "cam" in vt or bool(it.get("is_glazed")):
            glazed_locks.append(
                f"{lbl} ({w_mm}x{h_mm}mm) MUST preserve the EXACT pane opening / mullion pattern visible in Page 1 (if Page 1 shows an open rectangular glass frame with no bars, keep a clean clear glass frame; if panes exist, match pane count exactly)"
            )

    allowed_summary = ", ".join(allowed_list) if allowed_list else "Standart Kapak (400x600mm)"
    ratio_summary = "; ".join(allowed_ratios) if allowed_ratios else "Standart Kapak=400x600mm (~2:3 vertical ONLY)"
    forbidden_parts: list[str] = []
    if not has_tall:
        forbidden_parts.append("NO full-height Boy Kapak tall pantry/tower doors")
    if not has_drawer:
        forbidden_parts.append("NO horizontal drawer fronts")
    if not has_glazed:
        forbidden_parts.append("NO glass vitrine doors")
    forbidden_clause = ("; ".join(forbidden_parts) + "; ") if forbidden_parts else ""

    if tpl_type == "C1":
        strict_inventory_law = (
            f"ALLOWED CABINET INVENTORY ({model_code}): Showcase the hood canopy cleanly without inventing odd small doors above it."
        )
        scene_goal = (
            f"Create ONE photorealistic architectural close-up kitchen range-hood focal photograph FROM SCRATCH showcasing "
            f"the exact 3D carved hood canopy ({model_code} - {series_name}) seen in the reference image(s), "
            f"mounted over a sleek cooktop and marble backsplash with harmonized cabinetry ({compatible_doors or series_name}). "
            f"{camera_rule} {atmosphere_rule} {custom_dir_rule} {strict_inventory_law}"
        )
        aspect_hint = "3:4 portrait or crisp vertical architectural framing (>=1024px wide)"
    else:
        room_noun = "bedroom wardrobe & dresser suite" if is_bedroom else "kitchen"
        room_hero_desc = (
            "luxury European architectural bedroom & wardrobe showroom photograph (fitted wardrobes, dressing cabinetry, chest of drawers / Şifonyer, bedside nightstands)"
            if is_bedroom
            else "luxury European kitchen showroom photograph"
        )
        glazed_rule = (
            f"GLAZED CABINET SYMMETRY & MOLDED FRAME RULE: Glazed vitrine {'wardrobe/cabinet' if is_bedroom else 'upper cabinet'} doors MUST be placed in an EVEN symmetrical hinged pair (e.g. 2 matching 400x600mm Camlı Kapak doors side-by-side, NEVER 3 odd asymmetrical glazed doors!), preserving the FULL wide outer stile/rail thickness and multi-stepped CNC perimeter molding around the glass opening visible in Page 1 02 CAMLI KAPAK (NEVER draw razor-thin unmolded glass frames!): "
            + " | ".join(glazed_locks)
            + ". NEVER slice a 2-column glazed frame in half into narrow 1-column doors!"
            if has_glazed
            else "All cabinet doors must use solid carved panels matching Standart Kapak (ZERO glass panes)."
        )
        tall_rule = (
            "MANDATORY SINGLE-PIECE UNSPLIT & UNCROPPED BOY KAPAK RULE (ZERO HORIZONTAL SPLIT, ZERO EDGE CROPPING): "
            f"Every tall {'wardrobe' if is_bedroom else 'pantry/tower'} door MUST be ONE SINGLE UNBROKEN CONTINUOUS FULL-HEIGHT VERTICAL DOOR (400x2200 mm) matching Page 1 Boy Kapak verbatim, framed COMPLETELY INSIDE the left/right edges of the photograph with clean plaster/stone architectural wall margin (NEVER slice or crop a flanking Boy Kapak tower in half at the page border!). "
            "NEVER cut, divide, or split Boy Kapak horizontally into two separate stacked doors (NO separate upper door + separate lower cabinet door seam/gap anywhere!). "
            "Preserve Page 1's exact internal upper-to-lower panel height proportion (~62% upper carved panel / ~38% lower carved panel separated by an internal rail inside ONE continuous wooden perimeter) with ZERO horizontal cut line."
            if has_tall
            else (
                "Design ONLY dresser/console drawers, bedside nightstands, and mid-height cabinetry using the allowed Page 1 modules (ZERO tall full-height wardrobe towers)."
                if is_bedroom
                else "Design ONLY upper wall cabinets and lower base/island cabinets using the allowed Page 1 modules (ZERO tall pantry towers)."
            )
        )
        drawer_rule = (
            "MANDATORY DRAWER WIDTH & RATIO RULE: Include horizontal drawer fronts (400x200 mm, exact 2:1 aspect ratio) matching the EXACT SAME single-module width (400 mm) as ONE Standart Kapak and the exact CNC carving/bevel profile of Çekmece on Page 1 "
            + ("across the chest of drawers (Şifonyer), dressing island, or nightstands. " if is_bedroom else "— 3 stacked drawers (3x200=600mm) equal the exact height and exact 400mm width of ONE adjacent 400x600mm Standart Kapak! ")
            + "NEVER invent extra-wide double-width drawers (NO 800mm/900mm wide 4:1 stretched drawers!)."
            if has_drawer
            else ""
        )
        fidelity_law = (
            "MANDATORY 100% CNC GEOMETRY & TIER FIDELITY ON EVERY DOOR INCL. ISLAND (ZERO SIMPLIFICATION): "
            "Carefully inspect and COUNT every concentric stepped frame ridge/protrusion, outer bevel, tier, inner groove, scrollwork ornament, and fluted/tarama line in ref_cnc_macro.png and Page 1. "
            f"EVERY cabinet/wardrobe door, tall door, drawer, AND foreground island door in your {room_noun} MUST clearly show ALL exact stepped ridges/beads/grooves — "
            "NEVER simplify foreground island doors or upper doors into a 1-groove Shaker flat border! Keep exact edge spacing, exact moulding tier count, exact fluting/scrollwork, color {color_name} ({color_hex}), and {finish_desc} 100% identical to the model."
        ).format(color_name=color_name, color_hex=color_hex, finish_desc=finish_desc)
        strict_inventory_law = (
            f"STRICT ALLOWED CABINET INVENTORY & PROPORTION LOCK LAW: "
            f"Every visible cabinet door and drawer in the {room_noun} MUST belong EXCLUSIVELY to this exact Page 1 module inventory & ratio list: [{ratio_summary}]. "
            f"{forbidden_clause}"
            f"ALL cabinet modules (Boy Kapak, Standart Kapak, Camlı Kapak, Çekmece) MUST share the EXACT SAME uniform single-module width (400 mm)! "
            f"UPPER WALL CABINET 2:3 STEP-DOWN LOCK: Every upper wall door (Standart Kapak & Camlı Kapak, 400x600 mm) MUST have the EXACT SAME 400x600mm (2:3 vertical ratio) size as ONE lower base Standart Kapak door — when tall Boy Kapak towers (2200mm) are present, step the upper wall cabinets' top line DOWN ~200-250mm below the Boy Kapak top crown (or place a clean solid plaster/wood soffit above the 600mm upper cabinets) so upper doors NEVER stretch into 1:2.0 skinny vertical strips! "
            f"ZERO AMERICAN DRAWER-OVER-DOOR BASE CABINETS: Every 600mm-high lower base or island column MUST be EITHER one full-height 400x600mm (2:3) Standart Kapak door (from toe-kick all the way to countertop with ONE vertical handle on its side stile — NEVER place a horizontal pull along the top of a base door and NEVER put a shallow top drawer above a short half-door!) OR a stack of 3 equal 400x200mm (2:1) Çekmece drawers! "
            f"STRICTLY FORBIDDEN (ZERO TOLERANCE): "
            f"(1) NEVER split Boy Kapak horizontally into two stacked separate doors or crop flanking Boy Kapak columns off at the left/right image border; "
            f"(2) NEVER invent extra-wide double drawers (drawers MUST match ONE 400mm Standart Kapak width, 2:1 ratio ONLY; 3 stacked drawers = 1 adjacent 400x600mm Standart Kapak); "
            f"(3) NEVER invent squat 1:1 square island doors, 1-drawer-over-short-door combo base units, odd 3-door glazed sets, or stretched 1:2.0+ skinny wall doors; "
            f"(4) NEVER simplify island Standart Kapak doors or Boy Kapak doors into a 1-line Shaker groove when ref_cnc_macro.png shows a stepped outer groove + proud raised frame bead!"
        )
        if _hex_to_lightness(color_hex) >= 73.0 and kitchen_atmosphere == "moody_luxury" and not is_bedroom:
            atmosphere_rule = (
                "ATMOSPHERE & LIGHTING — WARM ARCHITECTURAL SHOWROOM (BALANCED FOR LIGHT CABINETRY): "
                "Warm medium-tone travertine or natural stone backsplash/counters, soft indirect recessed 3000K lighting, warm oak flooring, "
                "and balanced diffused ambient room illumination (avoid dark-cave walls or harsh HDR contrast so light matte cabinets never glow or blow out to white)."
            )
        scene_goal = (
            f"Generate ONE brand-new 27:26 near-square horizontal catalog page (270x260 mm) ultra-photorealistic {room_hero_desc} COMPLETELY FROM SCRATCH. "
            f"{camera_rule} {island_rule} {atmosphere_rule} "
            f"Base architectural mood: {mood_desc} "
            f"{custom_dir_rule} "
            f"{strict_inventory_law} "
            f"{fidelity_law} "
            f"{glazed_rule} {tall_rule} {drawer_rule} Handles: {handle_desc}."
        )
        aspect_hint = "27:26 near-square slightly wider horizontal catalog format (270x260 mm, >=1024px)"

    color_L = _hex_to_lightness(color_hex)
    is_light_finish = color_L >= 73.0
    if is_light_finish:
        hero_lighting_full = (
            f"- ANTI-GLARE & LEFT-TO-RIGHT UNIFORM EXPOSURE FOR LIGHT FINISH ({color_name} {color_hex}, CIE L*={color_L:.0f}): "
            f"Light the ENTIRE room evenly with soft, indirect diffused showroom daylight — STRICTLY FORBID direct sunbeams, diagonal window light streaks, OR an off-screen right/left side window blasting one tall Boy Kapak tower or the foreground island into glowing white! "
            f"Left tall doors, center upper/base doors, right tall doors, and foreground island doors MUST all share the EXACT SAME uniform matte brightness and warm pigment ({color_hex}) with crisp micro-shadows inside every stepped CNC groove and raised bead."
        )
        hero_lighting_compact = (
            f"ANTI-GLARE & UNIFORM LEFT-TO-RIGHT EXPOSURE ({color_name} {color_hex}): Use SOFT EVEN INDIRECT DIFFUSED SHOWROOM DAYLIGHT across the whole room "
            f"(ZERO direct sunbeams, ZERO right/left side-window glare blasting one tall Boy Kapak tower or island into glowing white!) "
            f"so left tall, upper, right tall, and island doors all share the exact same uniform {color_hex} matte pigment and clear multi-groove + raised-bead shadows."
        )
    else:
        hero_lighting_full = (
            "- HERO MOLDING READABILITY: Light the cabinet fronts with balanced soft oblique architectural studio daylight (ZERO harsh blown-out sunbeam streaks) "
            "so EVERY multi-groove rebate and proud intermediate bead ridge (`çıkıntı`) in ref_cnc_macro.png casts micro-shadows and stays clearly readable across ALL foreground, tall, upper, and base doors without color washout."
        )
        hero_lighting_compact = (
            f"Use balanced soft oblique architectural daylight (ZERO harsh sunbeam glare) so multi-groove shadows read clearly and match {color_name} ({color_hex}) without washout."
        )

    target_fwd = str(out_kitchen_path.resolve()).replace("\\", "/")
    visualizer_role = "luxury bedroom & wardrobe catalog hero photograph" if is_bedroom else "luxury kitchen catalog hero photograph"

    claude_dir_full = ""
    claude_dir_compact = ""
    if isinstance(claude_directives, dict) and (claude_directives.get("geometry_spec") or claude_directives.get("color_lock_spec")):
        g_spec = str(claude_directives.get("geometry_spec") or "").strip()
        c_spec = str(claude_directives.get("color_lock_spec") or "").strip()
        avoids = [str(x).strip() for x in (claude_directives.get("avoid_mistakes") or []) if str(x).strip()]
        avoid_inline = " | ".join(avoids)
        claude_dir_full = (
            "\n- CLAUDE 3D GEOMETRY & CIELAB COLOR DIRECTIVES:\n"
            + (f"  * 3D Geometry Lock: {g_spec}\n" if g_spec else "")
            + (f"  * CIELAB Color Lock: {c_spec}\n" if c_spec else "")
            + (f"  * Avoid Defects: {avoid_inline}\n" if avoid_inline else "")
        )
        claude_dir_compact = _single_line(
            f" CLAUDE 3D GEOMETRY & CIELAB LOCK: {g_spec} {c_spec} AVOID: {avoid_inline}."
        )

    full_prompt = f"""You are a senior architectural visualizer creating a print-ready {visualizer_role}.

TASK (be fast and direct; do NOT create markdown reports or extra files):
1. Call `read_file` in parallel ONCE on these reference images:
{chr(10).join(ref_file_lines)}

2. Specs for {model_code} ({series_name} | {series_group}):
- Color & Finish: {color_name} ({color_hex}), {finish_desc}, {handle_desc}
- Scene Direction: {scene_direction_line}
- STRICT ALLOWED INVENTORY: {allowed_summary}
{('- Notes: ' + notes + chr(10)) if notes else ''}- Variations (mm):
{chr(10).join(spec_lines)}

3. Requirements:
{scene_goal}{claude_dir_full}
{hero_lighting_full}
- Photographic Quality: Architectural Digest daylight realism, natural ambient occlusion shadows, authentic natural stone/timber/linen interior surfaces, realistic flooring.
- Visual Self-Audit before Delivery: Verify 100% match with the 3.2x corner macro crop's exact multi-stepped bead count & groove spacing on ALL doors including foreground island doors (ZERO simplification into a plain 1-step Shaker border!), ZERO horizontally split or edge-cropped Boy Kapak doors, true 2:3 (400x600mm) upper wall cabinets & island doors, uniform 400mm single-module width across all doors & drawers (NO extra-wide 800mm double drawers, NO squat 1:1 square doors, NO slim filler doors), ZERO blown-out white sunbeam glare on cabinet fronts, and intact glazed pane grid.
- Framing & Cleanliness: {aspect_hint}. ZERO text, ZERO numbers, ZERO watermarks, ZERO logos anywhere in the generated image.

4. Delivery:
Call `generate_image` and DIRECTLY PASS EVERY REFERENCE IMAGE PATH ABOVE (`ImagePaths` / image input parameter — DO NOT generate from text alone! Prioritize `ref_cnc_macro.png` and `page_left.png` as visual conditioning references) and save the final PNG directly to:
{target_fwd}

Reply ONLY with JSON: {{"status": "ok", "output_file": "{target_fwd}"}}
"""

    ref_list_inline = "; ".join(str(p).replace("\\", "/") for p in ref_paths)
    ref_comma_inline = ", ".join(str(p).replace("\\", "/") for p in ref_paths)
    compact_prompt = _single_line(
        f"FAST HEADLESS TASK: 1) Call read_file in parallel ONCE on these reference images: [{ref_list_inline}]. "
        f"Notice ref_cnc_macro.png shows the full door plus 3.2x MAGNIFIED corner & side-stile cross-section crops of the exact CNC molding! "
        f"2) Series {model_code} ({series_name}, {series_group}), Color {color_name} ({color_hex}), {finish_desc}, {handle_desc}. "
        f"STRICT ALLOWED INVENTORY: [{allowed_summary}]. Pieces: {', '.join(compact_specs)}. {('Notes: ' + notes + '. ') if notes else ''}"
        f"3) {_single_line(scene_goal)}{claude_dir_compact} "
        f"MOLDING FIDELITY & LIGHTING LAW: EVERY cabinet door, tall pantry door, foreground island door, and drawer MUST strictly clone EVERY parallel CNC groove and proud intermediate raised bead ridge visible in the 3.2x zoomed corner crop of ref_cnc_macro.png -- ZERO flattening into a generic 1-groove Shaker frame! {hero_lighting_compact} Framing: {aspect_hint}, ZERO text/logos/watermarks. "
        f"NEVER SPLIT OR EDGE-CROP BOY KAPAK (every tall door MUST stay ONE continuous uncropped full-height door) and ZERO OFF-CATALOG SIZES (uniform 400mm width columns only: 2:3 400x600mm upper & island doors, 2:1 400x200mm drawers, ZERO wide double drawers, ZERO 1:1 squat doors). "
        f"4) MANDATORY IMAGE CONDITIONING: Call `generate_image` passing ALL reference image paths [{ref_comma_inline}] directly into its reference Images / ImagePaths parameter (DO NOT call generate_image with text only!) and save the resulting PNG directly to {target_fwd}. "
        f"Do not create extra docs or run tests. Finally reply ONLY JSON status=ok and output_file={target_fwd}."
    )
    return full_prompt, compact_prompt


def _is_valid_image_file(p: Path) -> bool:
    if not p or not p.exists() or not p.is_file():
        return False
    try:
        if p.stat().st_size < 512:
            return False
        with Image.open(p) as im:
            return min(im.size) >= 256
    except Exception:
        return False


def _is_reserved_pipeline_path(p: Path) -> bool:
    name_l = p.name.lower()
    if name_l in _RESERVED_PIPELINE_FILENAMES:
        return True
    if name_l.startswith(("page1_", "page_left", "page_right", "piece_", "depth_", "canny_", "ref_", "probe_", "kitchen_scene_raw")):
        return True
    return False


def _extract_image_candidates_from_text(raw_text: str, out_dir: Path) -> list[Path]:
    candidates: list[Path] = []
    if not raw_text:
        return candidates
    win_or_posix = re.findall(
        r"""(?:[A-Za-z]:[\\/][^\s"'<>|*?]+?\.(?:png|jpg|jpeg|webp)|(?:/|\.\.?/)?[^\s"'<>|*?]+\.(?:png|jpg|jpeg|webp))""",
        raw_text,
        flags=re.IGNORECASE,
    )
    for raw_p in win_or_posix:
        clean_p = raw_p.strip().strip('",.;:)]}').replace("\\\\", "\\")
        p = Path(clean_p)
        if not p.is_absolute():
            p = (out_dir / p).resolve()
        if _is_valid_image_file(p) and not _is_reserved_pipeline_path(p):
            candidates.append(p)
    return candidates


def _save_as_clean_kitchen_png(src_path: Path, dest_path: Path) -> None:
    tmp_write = dest_path.with_suffix(".saving.png")
    with Image.open(src_path) as im:
        rgb = im.convert("RGB")
        if max(rgb.size) < 1024:
            scale = 1024.0 / max(1, min(rgb.size))
            rgb = rgb.resize((int(round(rgb.width * scale)), int(round(rgb.height * scale))), Image.Resampling.LANCZOS)
        rgb.save(tmp_write, format="PNG", optimize=True)
    tmp_write.replace(dest_path)


def _find_recent_brain_images(started_at: float) -> list[Path]:
    """agy subagent/image-generator çıktıyı yalnız .gemini/antigravity/brain altına yazıp kopyalamadan durursa kurtarır."""
    hits: list[Path] = []
    brain_root = Path.home() / ".gemini" / "antigravity" / "brain"
    if not brain_root.exists():
        return hits
    try:
        for conv_dir in brain_root.iterdir():
            if not conv_dir.is_dir():
                continue
            try:
                if conv_dir.stat().st_mtime < started_at - 30.0:
                    continue
            except OSError:
                continue
            scan_dirs = [conv_dir] + [
                d for d in conv_dir.iterdir()
                if d.is_dir() and not d.name.startswith(".")
            ]
            for sdir in scan_dirs:
                for cand in sdir.iterdir():
                    if not cand.is_file():
                        continue
                    if cand.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                        continue
                    try:
                        st = cand.stat()
                        if (
                            st.st_mtime >= started_at - 0.25
                            and not _is_reserved_pipeline_path(cand)
                            and _is_valid_image_file(cand)
                            and not is_white_studio_backdrop_image(cand)
                        ):
                            hits.append(cand)
                    except OSError:
                        continue
    except Exception:
        pass
    return hits


def _harvest_generated_kitchen_image(
    target_out: Path,
    out_kitchen: Path,
    out_dir: Path,
    started_at: float,
    raw_log_text: str,
    excluded_paths: set[Path],
    pre_existing_mtimes: dict[Path, int] | None = None,
) -> Path | None:
    pre_map = pre_existing_mtimes or {}

    def _is_fresh_non_reserved(cand: Path) -> bool:
        try:
            rp = cand.resolve()
        except Exception:
            rp = cand
        if rp in excluded_paths or _is_reserved_pipeline_path(cand):
            return False
        if not _is_valid_image_file(cand):
            return False
        try:
            st = cand.stat()
        except OSError:
            return False
        prev_ns = pre_map.get(rp)
        if prev_ns is not None and st.st_mtime_ns <= prev_ns:
            return False
        if is_white_studio_backdrop_image(cand):
            return False
        return True

    if _is_valid_image_file(target_out) and not is_white_studio_backdrop_image(target_out):
        return target_out

    try:
        out_res = out_kitchen.resolve()
    except Exception:
        out_res = out_kitchen
    if (
        out_kitchen.exists()
        and out_kitchen.stat().st_mtime_ns > pre_map.get(out_res, 0)
        and out_kitchen.stat().st_mtime >= started_at
        and _is_valid_image_file(out_kitchen)
        and not is_white_studio_backdrop_image(out_kitchen)
    ):
        return out_kitchen

    # 1) Log metninde geçen üretilmiş yeni görsel yolları
    text_hits = [p for p in _extract_image_candidates_from_text(raw_log_text, out_dir) if _is_fresh_non_reserved(p)]
    if text_hits:
        return max(text_hits, key=lambda x: x.stat().st_mtime_ns)

    # 2) Brain artifact dizinine yazılmış taze mutfak görselleri
    brain_hits = [
        p for p in _find_recent_brain_images(started_at)
        if p.resolve() not in excluded_paths and not _is_reserved_pipeline_path(p)
    ]
    if brain_hits:
        return max(brain_hits, key=lambda x: x.stat().st_mtime_ns)

    # 3) Son çare: out_dir içinde çalışma sonrası yeni oluşturulan ayrılmamış görseller
    out_hits: list[Path] = []
    for cand_f in sorted(out_dir.glob("*.*"), key=lambda x: x.stat().st_mtime_ns, reverse=True):
        if cand_f.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and _is_fresh_non_reserved(cand_f):
            try:
                if cand_f.stat().st_mtime >= started_at:
                    out_hits.append(cand_f)
            except OSError:
                continue

    if not out_hits:
        return None
    return max(out_hits, key=lambda x: x.stat().st_mtime_ns)


def _run_agy_streaming(
    cmd: list[str],
    out_dir: Path,
    timeout_sec: int,
    log_path: Path,
) -> tuple[int, str, str, bool]:
    """Antigravity CLI'yi anlık stream okuyarak çalıştırır; tam stdout/stderr çıktısını diske yazar."""
    proc = subprocess.Popen(
        cmd,
        cwd=str(out_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    out_lines: list[str] = []
    err_lines: list[str] = []
    lock = threading.Lock()
    last_phase = ""

    def _pump_stdout():
        nonlocal last_phase
        assert proc.stdout is not None
        for raw_ln in iter(proc.stdout.readline, ""):
            ln = raw_ln.rstrip("\r\n")
            with lock:
                out_lines.append(ln)
            s = ln.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    ev = json.loads(s)
                    etype = str(ev.get("event") or "")
                    if etype == "init" and last_phase != "init":
                        print("[Antigravity] CLI oturumu açıldı, 3B referanslar okunuyor...")
                        last_phase = "init"
                    elif etype == "step_update":
                        su = ev.get("step_update") or {}
                        st_type = str(su.get("step_type") or "")
                        if st_type and st_type != last_phase and st_type in {"tool_call", "agent_response"}:
                            if st_type == "tool_call":
                                print("[Antigravity] Görsel referansları işleniyor ve mutfak sahnesi üretiliyor...")
                            last_phase = st_type
                    elif etype == "result":
                        dur = (ev.get("result") or {}).get("duration_seconds") or ev.get("duration_seconds")
                        if dur:
                            print(f"[Antigravity] CLI yanıtı tamamlandı ({dur} sn).")
                except Exception:
                    pass

    def _pump_stderr():
        assert proc.stderr is not None
        for raw_ln in iter(proc.stderr.readline, ""):
            ln = raw_ln.rstrip("\r\n")
            with lock:
                err_lines.append(ln)

    t_out = threading.Thread(target=_pump_stdout, daemon=True)
    t_err = threading.Thread(target=_pump_stderr, daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    deadline = time.monotonic() + float(timeout_sec)
    while proc.poll() is None:
        if time.monotonic() >= deadline:
            timed_out = True
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except Exception:
                proc.kill()
            break
        time.sleep(0.35)

    t_out.join(timeout=3)
    t_err.join(timeout=3)
    rc = int(proc.returncode if proc.returncode is not None else -1)

    out_text = "\n".join(out_lines)
    err_text = "\n".join(err_lines)
    try:
        log_path.write_text(
            f"CMD: {' '.join(cmd)}\nEXIT: {rc} | TIMED_OUT: {timed_out}\n\n--- STDOUT ---\n{out_text}\n\n--- STDERR ---\n{err_text}\n",
            encoding="utf-8",
            errors="replace",
        )
    except Exception:
        pass
    return rc, out_text, err_text, timed_out


def run_antigravity_scene_generation(
    series_json_path: Path,
    out_dir: Path,
    agy_exe_override: str | None = None,
    force: bool = True,
    claude_directives: dict | None = None,
) -> Path:
    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    out_kitchen = out_dir / "kitchen_scene.png"
    if out_kitchen.exists() and not force:
        return out_kitchen

    agy_exe = find_agy_executable(agy_exe_override)
    page1_path = out_dir / "page_left.png"
    piece_refs = collect_reference_pieces(meta, out_dir)
    if not piece_refs and not page1_path.exists():
        raise FileNotFoundError(f"Antigravity mutfak üretimi için Sayfa 1 veya parça PNG bulunamadı: {out_dir}")

    backup_kitchen = out_dir / ".kitchen_scene_backup.png"
    target_tmp = out_dir / "kitchen_scene_agy_tmp.png"
    log_path = out_dir / "agy_last_run.log"

    if out_kitchen.exists() and is_white_studio_backdrop_image(out_kitchen):
        print("[Antigravity] Mevcut kitchen_scene.png hatalı beyaz stüdyo kesiti olarak tespit edildi, temizleniyor...")
        try:
            out_kitchen.unlink(missing_ok=True)
            (out_dir / "kitchen_print.png").unlink(missing_ok=True)
        except Exception:
            pass

    if _is_valid_image_file(out_kitchen) and not is_white_studio_backdrop_image(out_kitchen):
        shutil.copy2(out_kitchen, backup_kitchen)
    target_tmp.unlink(missing_ok=True)

    macro_ref_path, glazed_ref_path = build_cnc_macro_reference_sheet(piece_refs, out_dir)
    if not claude_directives and (out_dir / "mesh_analysis.json").exists():
        try:
            mesh_sum_disk = json.loads((out_dir / "mesh_analysis.json").read_text(encoding="utf-8"))
            from scripts.claude_qa import compile_antigravity_directives
            claude_directives = compile_antigravity_directives(
                meta,
                mesh_sum_disk,
                macro_ref_path=macro_ref_path,
            )
        except Exception:
            pass

    full_prompt, compact_prompt = build_antigravity_scene_prompt(
        meta,
        page1_path if page1_path.exists() else None,
        piece_refs,
        target_tmp,
        claude_directives=claude_directives,
        macro_ref_path=macro_ref_path,
        glazed_ref_path=glazed_ref_path,
    )
    prompt_file = out_dir / "agy_scene_prompt.txt"
    prompt_file.write_text(full_prompt, encoding="utf-8")

    pre_existing_mtimes: dict[Path, int] = {}
    for cand in out_dir.glob("*.*"):
        if cand.is_file() and cand.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            try:
                pre_existing_mtimes[cand.resolve()] = cand.stat().st_mtime_ns
            except OSError:
                pass

    started_at = time.time()
    mode = str(ANTIGRAVITY_CONFIG.get("mode") or "auto").strip()
    timeout_sec = max(90, int(ANTIGRAVITY_CONFIG.get("timeout_sec") or 420))
    model_name = str(ANTIGRAVITY_CONFIG.get("model") or "").strip()
    skip_perms = bool(ANTIGRAVITY_CONFIG.get("skip_permissions", True))

    def _build_cmd(profile: str) -> list[str]:
        cmd = [agy_exe]
        if profile in {"full", "compat"}:
            if mode:
                cmd.extend(["--mode", mode])
            if skip_perms:
                cmd.append("--dangerously-skip-permissions")
        if profile == "full":
            cmd.extend(["--add-dir", str(out_dir.resolve()), "--disable-slash-commands"])
            cmd.extend(["--print-timeout", f"{max(60, timeout_sec - 15)}s"])
            cmd.extend(["--output-format", "stream-json"])
        elif profile == "compat":
            cmd.extend(["--output-format", "json"])
        if model_name:
            cmd.extend(["--model", model_name])
        cmd.extend(["-p", compact_prompt])
        return cmd

    print(
        f"[Antigravity] {meta.get('model_code')} için "
        f"{'3.2x CNC Makro + ' if macro_ref_path else ''}Sayfa 1 referansları ile "
        f"sıfırdan mutfak sahnesi üretiliyor (süre sınırı: {timeout_sec} sn)..."
    )

    excluded = {page1_path.resolve(), target_tmp.resolve()} | {fp.resolve() for _, fp in piece_refs}
    if macro_ref_path:
        excluded.add(macro_ref_path.resolve())
    if glazed_ref_path:
        excluded.add(glazed_ref_path.resolve())
    for rname in _RESERVED_PIPELINE_FILENAMES:
        excluded.add((out_dir / rname).resolve())
    if backup_kitchen.exists():
        excluded.add(backup_kitchen.resolve())
    if out_kitchen.exists():
        excluded.add(out_kitchen.resolve())

    last_out = ""
    last_err = ""
    last_rc = -1
    timed_out = False
    rescued_src: Path | None = None

    try:
        for idx, profile in enumerate(("full", "compat", "minimal")):
            cmd = _build_cmd(profile)
            last_rc, last_out, last_err, timed_out = _run_agy_streaming(cmd, out_dir, timeout_sec, log_path)
            combined = f"{last_out}\n{last_err}".lower()

            if any(tok in combined for tok in ("not authenticated", "sign in", "login", "unauthorized", "credentials", "authentication required")):
                raise AntigravityUnavailableError(
                    "Antigravity CLI oturumu açık değil. Şirket bilgisayarında PowerShell veya CMD açıp 'agy login' çalıştırın (sonra terminali kapatabilirsiniz)."
                )

            if idx < 2 and last_rc != 0 and any(tok in combined for tok in ("unknown option", "unknown flag", "unrecognized", "invalid option", "unexpected argument")):
                print(f"[Antigravity] CLI flag uyumluluk modu ({profile} -> sonraki profil) deneniyor...")
                continue

            rescued_src = _harvest_generated_kitchen_image(
                target_tmp,
                out_kitchen,
                out_dir,
                started_at,
                f"{last_out}\n{last_err}",
                excluded,
                pre_existing_mtimes=pre_existing_mtimes,
            )
            if rescued_src is not None:
                break
            if timed_out:
                break
            break

        if rescued_src is not None:
            _save_as_clean_kitchen_png(rescued_src, out_kitchen)
            target_tmp.unlink(missing_ok=True)
            backup_kitchen.unlink(missing_ok=True)
            print(f"[Antigravity] Sıfırdan mutfak sahnesi hazır: {out_kitchen}")
            return out_kitchen

        # Üretim başarısızsa veya zaman aşımına uğradıysa, önceki sağlam kitchen_scene.png varsa kesinlikle geri yükle/koru
        if _is_valid_image_file(backup_kitchen):
            shutil.copy2(backup_kitchen, out_kitchen)
            backup_kitchen.unlink(missing_ok=True)
            if timed_out:
                raise AntigravityUnavailableError(
                    f"Antigravity CLI ({timeout_sec} sn) zaman aşımına uğradı; önceki sağlam mutfak görseli korundu. Detay: {log_path.name}"
                )
            detail = (last_err or last_out or f"exit={last_rc}").strip()[:300]
            raise AntigravityUnavailableError(
                f"Antigravity yeni görsel üretemedi ({detail}); önceki sağlam mutfak görseli korundu."
            )

        if timed_out:
            raise AntigravityUnavailableError(
                f"Antigravity CLI ({timeout_sec} sn) zaman aşımına uğradı. Detay: {log_path.name}"
            )

        detail = (last_err or last_out or f"exit={last_rc}").strip()[:400]
        raise AntigravityUnavailableError(
            f"Antigravity CLI mutfak görseli oluşturamadı ({detail}). Detay: {log_path.name}"
        )
    finally:
        target_tmp.unlink(missing_ok=True)
        if not out_kitchen.exists() and _is_valid_image_file(backup_kitchen):
            shutil.copy2(backup_kitchen, out_kitchen)
        backup_kitchen.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity CLI (agy) Sıfırdan Mutfak Sahnesi Üreticisi")
    parser.add_argument("--series-json", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--agy-exe", default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    run_antigravity_scene_generation(
        Path(args.series_json),
        Path(args.out_dir),
        agy_exe_override=args.agy_exe,
        force=bool(args.force),
    )


if __name__ == "__main__":
    main()
