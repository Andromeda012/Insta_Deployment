"""Seri klasörü ayrıştırıcı — Dinamik N-varyasyon, Şablon A1..D2 ve sıfır-JSON desteği."""

from __future__ import annotations

import json
import re
from pathlib import Path

from config import (
    DEFAULT_BEDROOM_CONFIG,
    DEFAULT_SERIES_CONFIG,
    DRAWER_DOOR_FAMILY,
    MIN_VARIATIONS_FOR_KITCHEN_PAGE,
    PIECE_ORDER,
    TEMPLATE_A_FAMILY,
    TEMPLATE_TYPES,
    TEMPLATE_TYPE_ALIASES,
    VARIATION_SPECS,
    VERTICAL_DOOR_FAMILY,
    discover_layout_presets,
    discover_room_templates,
)

MODEL_EXTENSIONS = {".stl", ".glb", ".gltf", ".obj", ".fbx", ".ply"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def canonical_template_type(raw: str | None) -> str:
    t = str(raw or "A1").strip().upper()
    t = TEMPLATE_TYPE_ALIASES.get(t, t)
    return t if t in TEMPLATE_TYPES else "A1"


VARIATION_ALIASES = {
    "kapak": ("kapak", "standart_kapak", "standart", "cover", "normal", "tek_kapak"),
    "boy_kapak": ("boy_kapak", "boy", "full_size", "fullsize", "tall", "boy-kapak"),
    "camli": ("camli", "camli_kapak", "cam", "glazed", "vitrin", "camli-kapak"),
    "4karecam": ("4karecam", "4_kare_cam", "4kare", "4cam", "4_cam"),
    "6karecam": ("6karecam", "6_kare_cam", "6kare", "6cam", "6_cam"),
    "8karecam": ("8karecam", "8_kare_cam", "8kare", "8cam", "8_cam"),
    "sag": ("sag", "sag_kapak", "right", "right_door"),
    "sol": ("sol", "sol_kapak", "left", "left_door"),
    "cekmece": ("cekmece", "drawer", "cekmece_kapak"),
    "dar_cekmece": ("dar_cekmece", "darcekmece", "narrow_drawer", "dar"),
    "davlumbaz": ("davlumbaz", "hood", "range_hood"),
    "rozet": ("rozet", "rosette", "arma", "gobek"),
    "kulp": ("kulp", "handle", "pull", "knob"),
    "aksesuar": ("aksesuar", "detail", "hardware"),
}

# Geriye dönük eski 4'lü eşleme için aliaslar
PIECE_ALIASES = {
    "boy_kapak": VARIATION_ALIASES["boy_kapak"],
    "camli_kapak": VARIATION_ALIASES["camli"],
    "cekmece": VARIATION_ALIASES["cekmece"],
    "standart_kapak": VARIATION_ALIASES["kapak"],
}


def canonical_variation_key(raw_key: str) -> str:
    k = re.sub(r"[^a-z0-9_]+", "_", fold_tr(raw_key)).strip("_")
    if k in VARIATION_SPECS:
        return k
    for canon, aliases in VARIATION_ALIASES.items():
        if k == canon or k in aliases:
            return canon
    return "kapak"


def parse_dimensions_mm(raw_dim: str | None, fallback_w: float, fallback_h: float, fallback_d: float = 18.0) -> tuple[float, float, float]:
    nums = re.findall(r"\d+(?:[.,]\d+)?", str(raw_dim or ""))
    vals = [float(n.replace(",", ".")) for n in nums]
    if len(vals) >= 3:
        return max(10.0, vals[0]), max(10.0, vals[1]), max(4.0, vals[2])
    if len(vals) == 2:
        return max(10.0, vals[0]), max(10.0, vals[1]), fallback_d
    return fallback_w, fallback_h, fallback_d


def fold_tr(text: str) -> str:
    table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    return str(text or "").translate(table).lower().strip()


def slugify_series(text: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "_", fold_tr(text)).strip("_")
    return s or "seri"


def parse_folder_name(folder_name: str) -> tuple[str, str]:
    """Klasör adından model kodu ve okunabilir seri adını çıkarır.

    Örnekler:
      'GKM-101'              -> ('GKM-101', 'GKM-101')
      'GKM-101_Ozel-Seri-1'  -> ('GKM-101', 'ozel seri 1')
      'GK-700_Bosphorus'    -> ('GK-700', 'bosphorus')
    """
    clean = str(folder_name or "").strip()
    if "_" in clean:
        first, rest = clean.split("_", 1)
        model_code = first.strip()
        human_series = re.sub(r"[-_]+", " ", rest).strip()
        series_name = human_series.lower() if human_series else model_code
        return model_code, series_name
    return clean, clean


def discover_3d_models(series_dir: Path) -> dict:
    """Klasörde 4 parça model mi yoksa tek ana kapak modeli mi olduğunu tespit eder."""
    all_models = sorted(
        [
            p for p in series_dir.iterdir()
            if p.is_file() and p.suffix.lower() in MODEL_EXTENSIONS
        ],
        key=lambda x: x.name.lower(),
    )
    if not all_models:
        return {
            "mode": "images_only",
            "master_model": "",
            "pieces": {},
            "all_models": [],
        }

    pieces: dict[str, str] = {}
    for piece_key in PIECE_ORDER:
        aliases = PIECE_ALIASES[piece_key]
        # Önce tam dosya kökü eşleşmesi ara (örn. boy_kapak.stl)
        exact = next((p for p in all_models if fold_tr(p.stem) == piece_key), None)
        if exact:
            pieces[piece_key] = str(exact)
            continue
        # Sonra takma ad / parça anahtar kelimesi eşleşmesi
        for p in all_models:
            stem_norm = fold_tr(p.stem)
            if any(alias == stem_norm or stem_norm.startswith(alias + "_") or stem_norm.startswith(alias + "-") for alias in aliases):
                # Tek dosya kapak.stl hem standart hem master olabilir; başka parça yoksa aşağıda single moda düşer
                if piece_key not in pieces:
                    pieces[piece_key] = str(p)
                    break

    unique_files = {str(p) for p in all_models}
    distinct_matched = len(set(pieces.values()))
    preferred = (
        pieces.get("standart_kapak")
        or pieces.get("boy_kapak")
        or str(all_models[0])
    )
    if len(pieces) == 4 and distinct_matched >= 3:
        mode = "four_pieces"
    elif distinct_matched >= 2:
        mode = "hybrid_pieces"
    else:
        mode = "single_master_auto_slice"

    return {
        "mode": mode,
        "master_model": preferred,
        "pieces": pieces,
        "all_models": [str(p) for p in all_models],
    }


def canonicalize_piece_dimensions(vkey: str, w_mm: float, h_mm: float) -> tuple[float, float, bool]:
    """Standart dikey kapakları En<=Boy, çekmeceleri En>=Boy yönünde kilitler (GK-507 en/boy karışma koruması)."""
    if vkey in DRAWER_DOOR_FAMILY and h_mm > w_mm * 1.05:
        return h_mm, w_mm, True
    if vkey in VERTICAL_DOOR_FAMILY and w_mm > h_mm * 1.05:
        return h_mm, w_mm, True
    return w_mm, h_mm, False


def _enforce_template_a_canonical_size(
    template_type: str,
    vkey: str,
    w_mm: float,
    h_mm: float,
    raw_dim: str | None,
) -> tuple[float, float, bool]:
    """Şablon A (A1/A2/A3) için tüm standart/camlı kapakları 400×600 mm, tüm çekmeceleri 400×200 mm ve boy kapağı 400×1800 mm sabitler;
    Şablon B (B1/B2/B3), C2 ve D1 için ise cm/birim kaynaklı anormal ölçüleri standart mm'ye çevirir."""
    t = canonical_template_type(template_type)
    if t in {"B1", "B2", "B3", "E1"}:
        if vkey in {"boy_kapak", "kapak", "standart_kapak", "camli", "camli_kapak", "4karecam", "6karecam", "8karecam", "sag", "sol"}:
            if max(w_mm, h_mm) < 250.0 and min(w_mm, h_mm) >= 12.0:
                nw, nh = w_mm * 10.0, h_mm * 10.0
                if 140.0 <= min(nw, nh) and max(nw, nh) <= 2600.0:
                    return nw, nh, True
            if min(w_mm, h_mm) < 120.0 or max(w_mm, h_mm) > 2600.0:
                if vkey == "boy_kapak":
                    return 400.0, 1800.0, True
                return 400.0, 600.0, True
        return w_mm, h_mm, False

    if t == "C2" or vkey == "davlumbaz":
        if max(w_mm, h_mm) < 120.0 and min(w_mm, h_mm) >= 12.0:
            return w_mm * 10.0, h_mm * 10.0, True
        if min(w_mm, h_mm) < 80.0 or max(w_mm, h_mm) > 2600.0:
            return 700.0, 300.0, True
        return w_mm, h_mm, False

    if t == "D1" or vkey == "rozet":
        if max(w_mm, h_mm) < 120.0 and min(w_mm, h_mm) >= 5.0:
            return w_mm * 10.0, h_mm * 10.0, True
        if min(w_mm, h_mm) < 30.0 or max(w_mm, h_mm) > 2600.0:
            return 900.0, 100.0, True
        return w_mm, h_mm, False

    if t not in {"A1", "A2", "A3"}:
        return w_mm, h_mm, False
    if vkey in {"kapak", "standart_kapak", "camli", "camli_kapak", "4karecam", "6karecam", "8karecam", "sag", "sol"}:
        if (round(w_mm), round(h_mm)) != (400, 600):
            return 400.0, 600.0, True
    elif vkey in DRAWER_DOOR_FAMILY:
        if (round(w_mm), round(h_mm)) != (400, 200):
            return 400.0, 200.0, True
    elif vkey == "boy_kapak":
        if (round(w_mm), round(h_mm)) != (400, 1800):
            return 400.0, 1800.0, True
    return w_mm, h_mm, False


def normalize_items_list(series_dir: Path, raw_items: list | None, models_info: dict, model_code: str, template_type: str = "A") -> list[dict]:
    """Katalogda sergilenecek varyasyon/parça listesini (items) standart hale getirir."""
    normalized: list[dict] = []

    def resolve_local_file(fname: str) -> str:
        if not fname:
            return ""
        p = Path(fname)
        if p.is_absolute() and p.exists():
            return str(p)
        cand = series_dir / p.name
        if cand.exists():
            return str(cand)
        return ""

    if isinstance(raw_items, list) and len(raw_items) > 0:
        resolved_by_role: dict[str, str] = {}
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            rk = canonical_variation_key(it.get("variation_type") or it.get("type") or "kapak")
            rf = resolve_local_file(str(it.get("file") or ""))
            if rf and rk not in resolved_by_role:
                resolved_by_role[rk] = rf
        item_master = ""
        for pkey in ("kapak", "standart_kapak", "sag", "sol", "boy_kapak", "boy", "cekmece"):
            if resolved_by_role.get(pkey):
                item_master = resolved_by_role[pkey]
                break
        if not item_master:
            item_master = models_info.get("master_model") or ""
        for idx, it in enumerate(raw_items):
            if not isinstance(it, dict):
                continue
            vkey = canonical_variation_key(it.get("variation_type") or it.get("type") or "kapak")
            spec = VARIATION_SPECS.get(vkey, VARIATION_SPECS["kapak"])
            fw, fh, fd = parse_dimensions_mm(
                it.get("dimensions"),
                spec["width_mm"],
                spec["height_mm"],
                spec["depth_mm"],
            )
            w_mm = float(it.get("width_mm") or fw)
            h_mm = float(it.get("height_mm") or fh)
            d_mm = float(it.get("depth_mm") or fd)
            rot_deg = int(it.get("rotate_deg") or 0) % 360
            swapped = False
            if rot_deg % 180 == 0:
                new_w, new_h, swapped = canonicalize_piece_dimensions(vkey, w_mm, h_mm)
                if swapped:
                    print(f"[Yön Düzeltme] {spec['tr_label']} ölçüsü otomatik düzeltildi: {int(round(w_mm))}x{int(round(h_mm))} -> {int(round(new_w))}x{int(round(new_h))} mm")
                    w_mm, h_mm = new_w, new_h
                a_w, a_h, a_locked = _enforce_template_a_canonical_size(template_type, vkey, w_mm, h_mm, it.get("dimensions"))
                if a_locked:
                    print(f"[Şablon A Sabit Ölçü] {spec['tr_label']}: {int(round(w_mm))}x{int(round(h_mm))} -> {int(round(a_w))}x{int(round(a_h))} mm")
                    w_mm, h_mm = a_w, a_h
                    swapped = True
            model_file = resolve_local_file(str(it.get("file") or ""))
            png_file = resolve_local_file(str(it.get("png_file") or it.get("image") or ""))
            had_own_file = bool(model_file or png_file)
            if not model_file and not png_file:
                model_file = item_master
            dim_text = (
                f"{int(round(w_mm))} × {int(round(h_mm))} mm"
                if (swapped or not str(it.get("dimensions") or "").strip())
                else str(it.get("dimensions") or "").strip()
            )
            raw_fin = it.get("finishes") if isinstance(it.get("finishes"), dict) else None
            fin_mode = str(it.get("finish") or "").strip().lower()
            normalized.append({
                "id": str(it.get("id") or f"v{idx + 1}"),
                "variation_type": vkey,
                "label": str(it.get("label") or spec["tr_label"]).strip(),
                "en_label": str(it.get("en_label") or spec["en_label"]).strip(),
                "code": str(it.get("code") or model_code).strip(),
                "color_name": str(it.get("color_name") or "").strip(),
                "color_hex": str(it.get("color_hex") or "").strip(),
                "finish": fin_mode,
                "finishes": raw_fin,
                "dimensions": dim_text,
                "width_mm": w_mm,
                "height_mm": h_mm,
                "depth_mm": d_mm,
                "file": model_file,
                "png_file": png_file,
                "rotate_deg": rot_deg,
                "flip_front": bool(it.get("flip_front")),
                "notes": str(it.get("notes") or "").strip(),
                "is_glazed": bool(it.get("is_glazed") if "is_glazed" in it else spec["is_glazed"]),
                "room_slot_role": spec["room_slot_role"],
                "derived_from_master": (not had_own_file) and bool(model_file),
            })
        if normalized:
            return normalized

    # Geriye dönük: meta.json içinde items yoksa 4 standart parçayı otomatik üret
    pieces = models_info.get("pieces") or {}
    fallback_order = [
        ("boy_kapak", "boy_kapak"),
        ("camli", "camli_kapak"),
        ("cekmece", "cekmece"),
        ("kapak", "standart_kapak"),
    ]
    for idx, (vkey, legacy_key) in enumerate(fallback_order):
        spec = VARIATION_SPECS[vkey]
        fpath = pieces.get(legacy_key) or pieces.get(vkey) or ""
        normalized.append({
            "id": f"v{idx + 1}",
            "variation_type": vkey,
            "label": spec["tr_label"],
            "en_label": spec["en_label"],
            "code": model_code,
            "dimensions": f"{int(spec['width_mm'])} × {int(spec['height_mm'])} mm",
            "width_mm": spec["width_mm"],
            "height_mm": spec["height_mm"],
            "depth_mm": spec["depth_mm"],
            "file": fpath or models_info.get("master_model") or "",
            "png_file": "",
            "rotate_deg": 0,
            "flip_front": False,
            "notes": "",
            "is_glazed": spec["is_glazed"],
            "room_slot_role": spec["room_slot_role"],
            "derived_from_master": not bool(fpath),
        })
    return normalized


def pick_best_layout_preset(
    template_type: str,
    item_count: int,
    requested_id: str | None,
    items: list[dict] | None = None,
) -> str:
    presets = discover_layout_presets()
    avail_ids = {p["id"] for p in presets}
    t = canonical_template_type(template_type)
    if requested_id and requested_id in avail_ids and t in {"A1", "A2", "A3"}:
        return requested_id
    if t == "B1":
        return "b1_standart_grid"
    if t == "B2":
        return "b2_boy_kapak_grid"
    if t == "B3":
        return "b3_camli_grid"
    if t == "C1":
        return "c_davlumbaz_odak"
    if t == "C2":
        return "c2_davlumbaz_grid"
    if t == "D1":
        return "d1_rozet_grid"
    if t == "D2":
        return "d2_kulp_grid"
    if t == "E1":
        return "e1_standart_15li_acili"
    # Şablon A1/A2/A3 için varyasyon sayısına ve parça tiplerine göre en uygun varsayılan
    vtypes = {str(it.get("variation_type") or "") for it in (items or [])}
    if item_count <= 2 and "a_2li_klasik" in avail_ids:
        return "a_2li_klasik"
    if item_count <= 3 and "boy_kapak" not in vtypes and "a_2li_klasik" in avail_ids:
        return "a_2li_klasik"
    if item_count == 4 and "a_4lu_standart" in avail_ids:
        if "boy_kapak" in vtypes or "cekmece" in vtypes or "dar_cekmece" in vtypes:
            return "a_4lu_standart"
        if "a_4lu_varyasyon_yan_yana" in avail_ids:
            return "a_4lu_varyasyon_yan_yana"
    if item_count >= 6 and "a_6li_varyasyon_grup" in avail_ids:
        return "a_6li_varyasyon_grup"
    if item_count >= 5 and "a_5li_genis" in avail_ids:
        return "a_5li_genis"
    return "a_4lu_standart"


def resolve_series_metadata(
    series_dir: Path,
    series_index: int = 0,
    room_templates: list[dict] | None = None,
) -> dict:
    """Sıfır JSON kuralıyla veya opsiyonel meta.json birleştirerek tam seri metadatasını üretir."""
    rooms = room_templates if room_templates is not None else discover_room_templates()
    model_code, series_name = parse_folder_name(series_dir.name)
    models_info = discover_3d_models(series_dir)

    primary_rooms = [r for r in rooms if r.get("is_primary") or r["name"].startswith("mutfak_")]
    pool_rooms = primary_rooms or rooms
    default_room = pool_rooms[series_index % len(pool_rooms)]["name"] if pool_rooms else "mutfak_01_ada_vitrin"

    resolved = {
        "series_dir": str(series_dir),
        "series_slug": slugify_series(series_dir.name),
        "folder_name": series_dir.name,
        "model_code": model_code,
        "series_name": series_name,
        "series_group": "Standart Seri",
        "color_name": DEFAULT_SERIES_CONFIG["color_name"],
        "color_hex": DEFAULT_SERIES_CONFIG["color_hex"],
        "finishes": dict(DEFAULT_SERIES_CONFIG["finishes"]),
        "room_template": default_room,
        "page_start_number": DEFAULT_SERIES_CONFIG["page_start_base"] + (series_index * 2),
        "template_type": DEFAULT_SERIES_CONFIG["template_type"],
        "layout_preset": "",
        "page_order": DEFAULT_SERIES_CONFIG["page_order"],
        "compatible_doors": "",
        "notes": "",
        "kitchen_camera": "front",
        "kitchen_island": "with_island",
        "kitchen_atmosphere": "daylight_warm",
        "kitchen_custom_prompt": "",
        "hood_image": "",
        "custom_layout": None,
        "piece_transforms": {},
        "handle_style": "none",
        "handle_color": "brushed_gold",
        "models": models_info,
        "has_manual_meta_json": False,
    }

    raw_meta: dict = {}
    raw_items = None
    meta_path = series_dir / "meta.json"
    if meta_path.exists():
        raw_meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        resolved["has_manual_meta_json"] = True
        if raw_meta.get("model_code") is not None and str(raw_meta.get("model_code")).strip() == "":
            resolved["model_code"] = ""
        for k in (
            "model_code",
            "series_name",
            "series_group",
            "color_name",
            "color_hex",
            "room_template",
            "handle_style",
            "handle_color",
            "template_type",
            "layout_preset",
            "page_order",
            "compatible_doors",
            "notes",
            "kitchen_camera",
            "kitchen_island",
            "kitchen_atmosphere",
            "kitchen_custom_prompt",
            "hood_image",
        ):
            if raw_meta.get(k) is not None and str(raw_meta.get(k)).strip() != "":
                resolved[k] = str(raw_meta[k]).strip()
        if isinstance(raw_meta.get("finishes"), dict):
            for fk in ("parlak", "soft_touch", "hareli"):
                if fk in raw_meta["finishes"]:
                    resolved["finishes"][fk] = bool(raw_meta["finishes"][fk])
        if isinstance(raw_meta.get("piece_transforms"), dict):
            resolved["piece_transforms"] = raw_meta["piece_transforms"]
        if isinstance(raw_meta.get("custom_layout"), dict):
            resolved["custom_layout"] = raw_meta["custom_layout"]
        if isinstance(raw_meta.get("items"), list):
            raw_items = raw_meta["items"]
        if raw_meta.get("page_start_number") is not None:
            resolved["page_start_number"] = int(raw_meta["page_start_number"])
        for bk in DEFAULT_BEDROOM_CONFIG:
            if raw_meta.get(bk) is not None and str(raw_meta.get(bk)).strip() != "":
                resolved[bk] = str(raw_meta[bk]).strip()
            else:
                resolved.setdefault(bk, DEFAULT_BEDROOM_CONFIG[bk])
    else:
        for bk, bv in DEFAULT_BEDROOM_CONFIG.items():
            resolved.setdefault(bk, bv)

    if int(DEFAULT_SERIES_CONFIG.get("page_start_base", 0) or 0) <= 0 and not (
        resolved.get("has_manual_meta_json") and raw_meta.get("page_start_number") is not None
    ):
        resolved["page_start_number"] = 0

    t = canonical_template_type(resolved.get("template_type"))
    resolved["template_type"] = t
    if t in {"B1", "B2", "B3", "C2", "D1", "E1"} and not str(resolved.get("model_code") or "").strip():
        item_codes = [str(it.get("code") or "").strip() for it in (raw_items or []) if isinstance(it, dict) and str(it.get("code") or "").strip()]
        resolved["model_code"] = (", ".join(item_codes[:5])[:48] if item_codes else f"Sablon-{t}")
    if t == "C1" and not (resolved.get("has_manual_meta_json") and raw_meta.get("room_template")):
        if any(r["name"] == "davlumbaz_odak_mutfak" for r in rooms):
            resolved["room_template"] = "davlumbaz_odak_mutfak"

    # Davlumbaz özel görseli (C1 için varsa mutfak yerine doğrudan veya ek olarak kullanılır)
    hood_raw = resolved.get("hood_image") or ""
    if hood_raw:
        hp = Path(hood_raw)
        if not hp.is_absolute():
            hp = series_dir / hp.name
        resolved["hood_image_path"] = str(hp) if hp.exists() else ""
    else:
        resolved["hood_image_path"] = ""

    resolved["items"] = normalize_items_list(
        series_dir,
        raw_items,
        models_info,
        resolved["model_code"],
        template_type=t,
    )
    resolved["layout_preset"] = pick_best_layout_preset(
        t,
        len(resolved["items"]),
        resolved.get("layout_preset"),
        items=resolved["items"],
    )

    # Şablon A1/A2 için 4+ varyasyonda 2. sayfa AI mekanı (Mutfak/Yatak Odası); C1 için hazır foto yoksa AI davlumbaz;
    # A3, B1, B2, B3, C2, D1, D2 -> örnek AI mekan görseli YOK (1 sayfa).
    if t in {"A1", "A2"}:
        needs_kitchen = len(resolved["items"]) >= int(MIN_VARIATIONS_FOR_KITCHEN_PAGE)
    elif t == "C1":
        needs_kitchen = not bool(resolved["hood_image_path"] and Path(resolved["hood_image_path"]).exists())
    else:
        needs_kitchen = False
    resolved["needs_kitchen_scene"] = needs_kitchen

    # Sayfa numaraları (0 ise PDF'e sahte sabit numara basılmaz)
    page_left = int(resolved.get("page_start_number") or 0)
    resolved["page_left_number"] = page_left
    resolved["page_right_number"] = (page_left + 1) if (page_left > 0 and t in {"A1", "A2"} and needs_kitchen) else page_left

    # Seçilen mutfak şablonunu çözümle
    chosen_room = next((r for r in rooms if r["name"] == resolved["room_template"]), None)
    if not chosen_room and rooms:
        chosen_room = rooms[series_index % len(rooms)]
        resolved["room_template"] = chosen_room["name"]
    resolved["room_assets"] = chosen_room or {}

    return resolved


def scan_input_series(input_dir: Path) -> list[Path]:
    """input_series/ altındaki .stl/.glb içeren veya meta.json + görsel tanımlı seri klasörlerini sıralı listeler."""
    if not input_dir.exists():
        return []
    dirs = []
    for entry in sorted(input_dir.iterdir(), key=lambda x: x.name.lower()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name.startswith("_"):
            continue
        has_model = any(
            f.is_file() and (f.suffix.lower() in MODEL_EXTENSIONS or f.name == "meta.json")
            for f in entry.iterdir()
        )
        if has_model:
            dirs.append(entry)
    return dirs
