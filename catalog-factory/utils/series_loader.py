"""Seri klasörü ayrıştırıcı — Sıfır JSON (sadece 3D model + klasör adı) ve opsiyonel meta.json desteği."""

from __future__ import annotations

import json
import re
from pathlib import Path

from config import DEFAULT_SERIES_CONFIG, PIECE_ORDER, discover_room_templates

MODEL_EXTENSIONS = {".stl", ".glb"}

PIECE_ALIASES = {
    "boy_kapak": ("boy_kapak", "boy", "full_size", "fullsize", "tall", "boy-kapak"),
    "camli_kapak": ("camli_kapak", "camli", "cam", "glazed", "vitrin", "camli-kapak"),
    "cekmece": ("cekmece", "drawer", "cekmece_kapak"),
    "standart_kapak": ("standart_kapak", "standart", "kapak", "cover", "normal", "tek_kapak"),
}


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
        raise FileNotFoundError(f"{series_dir} içinde .stl veya .glb 3D model dosyası bulunamadı.")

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


def resolve_series_metadata(
    series_dir: Path,
    series_index: int = 0,
    room_templates: list[dict] | None = None,
) -> dict:
    """Sıfır JSON kuralıyla veya opsiyonel meta.json birleştirerek tam seri metadatasını üretir."""
    rooms = room_templates if room_templates is not None else discover_room_templates()
    model_code, series_name = parse_folder_name(series_dir.name)
    models_info = discover_3d_models(series_dir)

    resolved = {
        "series_dir": str(series_dir),
        "series_slug": slugify_series(series_dir.name),
        "folder_name": series_dir.name,
        "model_code": model_code,
        "series_name": series_name,
        "color_name": DEFAULT_SERIES_CONFIG["color_name"],
        "color_hex": DEFAULT_SERIES_CONFIG["color_hex"],
        "finishes": dict(DEFAULT_SERIES_CONFIG["finishes"]),
        "room_template": rooms[series_index % len(rooms)]["name"] if rooms else "modern_ada_mutfak",
        "page_start_number": DEFAULT_SERIES_CONFIG["page_start_base"] + (series_index * 2),
        "piece_transforms": {},
        "handle_style": "none",
        "models": models_info,
        "has_manual_meta_json": False,
    }

    meta_path = series_dir / "meta.json"
    if meta_path.exists():
        raw_meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        resolved["has_manual_meta_json"] = True
        for k in ("model_code", "series_name", "color_name", "color_hex", "room_template", "handle_style"):
            if raw_meta.get(k):
                resolved[k] = str(raw_meta[k]).strip()
        if isinstance(raw_meta.get("finishes"), dict):
            for fk in ("parlak", "soft_touch", "hareli"):
                if fk in raw_meta["finishes"]:
                    resolved["finishes"][fk] = bool(raw_meta["finishes"][fk])
        if isinstance(raw_meta.get("piece_transforms"), dict):
            resolved["piece_transforms"] = raw_meta["piece_transforms"]
        if raw_meta.get("page_start_number") is not None:
            resolved["page_start_number"] = int(raw_meta["page_start_number"])

    # Çift / tek sayfa numarası garantisi (sol sayfa çift, sağ sayfa tek)
    page_left = int(resolved["page_start_number"])
    if page_left % 2 != 0:
        page_left += 1
    resolved["page_left_number"] = page_left
    resolved["page_right_number"] = page_left + 1

    # Seçilen mutfak şablonunu çözümle
    chosen_room = next((r for r in rooms if r["name"] == resolved["room_template"]), None)
    if not chosen_room and rooms:
        chosen_room = rooms[series_index % len(rooms)]
        resolved["room_template"] = chosen_room["name"]
    resolved["room_assets"] = chosen_room or {}

    return resolved


def scan_input_series(input_dir: Path) -> list[Path]:
    """input_series/ altındaki .stl/.glb içeren tüm seri klasörlerini sıralı listeler."""
    if not input_dir.exists():
        return []
    dirs = []
    for entry in sorted(input_dir.iterdir(), key=lambda x: x.name.lower()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name.startswith("_"):
            continue
        has_model = any(f.is_file() and f.suffix.lower() in MODEL_EXTENSIONS for f in entry.iterdir())
        if has_model:
            dirs.append(entry)
    return dirs
