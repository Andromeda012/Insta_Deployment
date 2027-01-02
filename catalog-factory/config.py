"""Global Kapak Katalog Fabrikası — Merkezi Konfigürasyon."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
INPUT_DIR = Path(os.environ.get("CATALOG_INPUT_DIR", BASE_DIR / "input_series"))
OUTPUT_DIR = Path(os.environ.get("CATALOG_OUTPUT_DIR", BASE_DIR / "output_series"))
SCRIPTS_DIR = BASE_DIR / "scripts"
TEMPLATES_ROOMS_DIR = BASE_DIR / "templates" / "rooms"
TEMPLATES_LAYOUTS_DIR = BASE_DIR / "templates" / "layouts"
ASSETS_DIR = BASE_DIR / "assets"
LOGO_PATH = ASSETS_DIR / "logo.png"

MERGED_PDF_NAME = "Global_Kapak_Katalog_2026.pdf"
BRAND_NAME = "GLOBAL KAPAK VE MOBİLYA"
FOOTER_DISCLAIMER = "Tüm modellerimize lake ve membran uygulanabilmektedir."

# Katalog baskı & dijital formatı (27 cm genişlik × 26 cm yükseklik = 270×260 mm, 27:26 oran)
CATALOG_PAGE_MM = {
    "width": 270.0,
    "height": 260.0,
    "px_w_at_96dpi": 1020,
    "px_h_at_96dpi": 983,
    "px_at_96dpi": 1020,
}

# Varsayılan katalog görsel kimliği (klasörde meta.json yoksa otomatik kullanılır)
DEFAULT_SERIES_CONFIG = {
    "color_name": "Soft Gri",
    "color_hex": "#D8DCE0",
    "finishes": {
        "parlak": False,
        "soft_touch": True,
        "hareli": False,
    },
    "page_start_base": 0,
    "template_type": "A1",
    "page_order": "variations_first",
}

# Desteklenen tüm kapak ve parça varyasyonları (Modül 9 seçici + Blender ölçü/etiket standartları)
# AutoCAD çizim standardı: tüm kapak varyasyonları 400×600 mm, çekmece 600×200 mm, yalnız boy kapak & davlumbaz farklı ölçekte
VARIATION_SPECS = {
    "kapak": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Standart Kapak",
        "en_label": "Standard Door",
        "room_slot_role": "standart_kapak",
        "is_glazed": False,
    },
    "standart_kapak": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Standart Kapak",
        "en_label": "Standard Door",
        "room_slot_role": "standart_kapak",
        "is_glazed": False,
    },
    "boy_kapak": {
        "width_mm": 400.0,
        "height_mm": 1800.0,
        "depth_mm": 18.0,
        "tr_label": "Boy Kapak",
        "en_label": "Full-Size Door",
        "room_slot_role": "boy_kapak",
        "is_glazed": False,
    },
    "camli": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Camlı Kapak",
        "en_label": "Glazed Door",
        "room_slot_role": "camli_kapak",
        "is_glazed": True,
    },
    "camli_kapak": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Camlı Kapak",
        "en_label": "Glazed Door",
        "room_slot_role": "camli_kapak",
        "is_glazed": True,
    },
    "4karecam": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Camlı Kapak",
        "en_label": "Glazed Door",
        "room_slot_role": "camli_kapak",
        "is_glazed": True,
    },
    "6karecam": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Camlı Kapak",
        "en_label": "Glazed Door",
        "room_slot_role": "camli_kapak",
        "is_glazed": True,
    },
    "8karecam": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Camlı Kapak",
        "en_label": "Glazed Door",
        "room_slot_role": "camli_kapak",
        "is_glazed": True,
    },
    "sag": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Sağ Kapak",
        "en_label": "Right Door",
        "room_slot_role": "standart_kapak",
        "is_glazed": False,
    },
    "sol": {
        "width_mm": 400.0,
        "height_mm": 600.0,
        "depth_mm": 18.0,
        "tr_label": "Sol Kapak",
        "en_label": "Left Door",
        "room_slot_role": "standart_kapak",
        "is_glazed": False,
    },
    "cekmece": {
        "width_mm": 400.0,
        "height_mm": 200.0,
        "depth_mm": 18.0,
        "tr_label": "Çekmece",
        "en_label": "Drawer Front",
        "room_slot_role": "cekmece",
        "is_glazed": False,
    },
    "dar_cekmece": {
        "width_mm": 400.0,
        "height_mm": 200.0,
        "depth_mm": 18.0,
        "tr_label": "Dar Çekmece",
        "en_label": "Drawer Front",
        "room_slot_role": "cekmece",
        "is_glazed": False,
    },
    "davlumbaz": {
        "width_mm": 700.0,
        "height_mm": 300.0,
        "depth_mm": 240.0,
        "tr_label": "Davlumbaz",
        "en_label": "Range Hood Cover",
        "room_slot_role": "davlumbaz",
        "is_glazed": False,
    },
    "rozet": {
        "width_mm": 900.0,
        "height_mm": 100.0,
        "depth_mm": 20.0,
        "tr_label": "Rozet",
        "en_label": "Rosette",
        "room_slot_role": "aksesuar",
        "is_glazed": False,
    },
    "kulp": {
        "width_mm": 160.0,
        "height_mm": 48.0,
        "depth_mm": 28.0,
        "tr_label": "Kulp",
        "en_label": "Handle",
        "room_slot_role": "aksesuar",
        "is_glazed": False,
    },
    "aksesuar": {
        "width_mm": 160.0,
        "height_mm": 160.0,
        "depth_mm": 22.0,
        "tr_label": "Detay Parça",
        "en_label": "Detail / Hardware",
        "room_slot_role": "standart_kapak",
        "is_glazed": False,
    },
}

TEMPLATE_TYPES = ("A1", "A2", "A3", "B1", "B2", "B3", "C1", "C2", "D1", "D2", "E1")
TEMPLATE_TYPE_ALIASES = {"A": "A1", "B": "B1", "C": "C1", "D": "D1", "E": "E1"}
TEMPLATE_A_FAMILY = {"A", "A1", "A2", "A3"}
TEMPLATE_SHOWROOM_SCENES = {"A1", "A2", "C1"}
SERIES_NAME_OPTIONS = ("Standart Seri", "Country Seri", "Tarama Seri", "Özel Seri")

DEFAULT_BEDROOM_CONFIG = {
    "bedroom_style": "butik_gardrop",
    "bedroom_camera": "front",
    "bedroom_island": "with_island",
    "bedroom_atmosphere": "daylight_warm",
    "bedroom_custom_prompt": "",
}

STANDARD_DOOR_FAMILY = {
    "kapak",
    "standart_kapak",
    "camli",
    "camli_kapak",
    "4karecam",
    "6karecam",
    "8karecam",
    "sag",
    "sol",
}

VERTICAL_DOOR_FAMILY = STANDARD_DOOR_FAMILY | {"boy_kapak"}
DRAWER_DOOR_FAMILY = {"cekmece", "dar_cekmece"}

MIN_VARIATIONS_FOR_KITCHEN_PAGE = 4

# Geriye dönük uyumluluk için 4'lü klasik kapak seti tanımı
DOOR_SPECS = {
    "boy_kapak": VARIATION_SPECS["boy_kapak"],
    "camli_kapak": VARIATION_SPECS["camli_kapak"],
    "cekmece": VARIATION_SPECS["cekmece"],
    "standart_kapak": VARIATION_SPECS["standart_kapak"],
}

PIECE_ORDER = ["boy_kapak", "camli_kapak", "cekmece", "standart_kapak"]

STUDIO_RENDER_SETTINGS = {
    "width": 2400,
    "height": 3200,
    "piece_max_px": int(os.environ.get("BLENDER_PIECE_MAX_PX", "2400")),
    "samples": int(os.environ.get("BLENDER_STUDIO_SAMPLES", "512")),
    "preview_samples": int(os.environ.get("BLENDER_PREVIEW_SAMPLES", "128")),
    "camera_lens_mm": float(os.environ.get("BLENDER_CAMERA_LENS_MM", "135.0")),
    "engine": os.environ.get("BLENDER_ENGINE", "CYCLES"),
    "view_transform": os.environ.get("BLENDER_VIEW_TRANSFORM", "Standard").strip() or "Standard",
    "studio_light_kelvin": float(os.environ.get("BLENDER_STUDIO_LIGHT_KELVIN", "6500.0")),
}

# Açık / pastel ton algılama ve stüdyo koruma ayarları (koyu/orta modelleri etkilemez)
LIGHT_COLOR_CONFIG = {
    "relative_luminance_threshold": float(os.environ.get("CATALOG_LIGHT_LUM_THRESHOLD", "0.52")),
    "pastel_relative_luminance_threshold": float(os.environ.get("CATALOG_PASTEL_LUM_THRESHOLD", "0.33")),
    "pastel_max_chroma": float(os.environ.get("CATALOG_PASTEL_MAX_CHROMA", "15.0")),
    "soft_touch_specular_ior_level": float(os.environ.get("BLENDER_LIGHT_SPECULAR_IOR", "0.24")),
    "soft_touch_roughness_min": float(os.environ.get("BLENDER_LIGHT_ROUGHNESS_MIN", "0.58")),
    "soft_touch_roughness_max": float(os.environ.get("BLENDER_LIGHT_ROUGHNESS_MAX", "0.66")),
    "raking_key_azimuth_deg": float(os.environ.get("BLENDER_LIGHT_KEY_AZIMUTH_DEG", "36.0")),
    "raking_key_elevation_deg": float(os.environ.get("BLENDER_LIGHT_KEY_ELEVATION_DEG", "22.0")),
    "exposure_offset": float(os.environ.get("BLENDER_LIGHT_EXPOSURE_OFFSET", "-0.38")),
    "comfy_local_contrast_strength": float(os.environ.get("COMFY_LIGHT_LOCAL_CONTRAST", "0.22")),
}

# Varsayılan sahne üretim motoru ('antigravity' | 'comfy' | 'gemini')
AI_ENGINE_DEFAULT = os.environ.get("CATALOG_AI_ENGINE", "antigravity").strip().lower() or "antigravity"

ANTIGRAVITY_CONFIG = {
    "cli_exe": os.environ.get("AGY_EXE", "").strip(),
    "model": os.environ.get("AGY_CATALOG_MODEL", "").strip(),
    "mode": os.environ.get("AGY_CATALOG_MODE", "auto").strip() or "auto",
    "timeout_sec": int(os.environ.get("AGY_TIMEOUT_SEC", "420")),
    "skip_permissions": os.environ.get("AGY_SKIP_PERMISSIONS", "1").strip() != "0",
    "min_variations_for_kitchen": MIN_VARIATIONS_FOR_KITCHEN_PAGE,
}

GEMINI_CONFIG = {
    "base_url": os.environ.get("GEMINI_API_BASE", "https://generativelanguage.googleapis.com/v1beta").rstrip("/"),
    "image_models": ["gemini-3.1-flash-image-preview", "gemini-2.5-flash-image"],
    "qa_model": "gemini-2.5-flash",
    "timeout_sec": int(os.environ.get("GEMINI_TIMEOUT_SEC", "150")),
    "enable_vision_qa": os.environ.get("CATALOG_GEMINI_QA", "1").strip() != "0",
}

CLAUDE_QA_CONFIG = {
    "enable": os.environ.get("CATALOG_CLAUDE_QA", "1").strip() != "0",
    "api_key_env": "ANTHROPIC_API_KEY",
    "model": os.environ.get("CLAUDE_QA_MODEL", "claude-sonnet-4-6").strip() or "claude-sonnet-4-6",
    "fast_model": os.environ.get("CLAUDE_FAST_MODEL", "claude-haiku-4-5").strip() or "claude-haiku-4-5",
    "max_probe_iters": int(os.environ.get("CLAUDE_MAX_PROBE_ITERS", "3")),
    "probe_samples": int(os.environ.get("CLAUDE_PROBE_SAMPLES", "64")),
    "probe_max_px": int(os.environ.get("CLAUDE_PROBE_MAX_PX", "900")),
    "calibration_cache_file": str(BASE_DIR / "calibration_cache.json"),
    "enable_page2_color_lock": os.environ.get("CATALOG_PAGE2_COLOR_LOCK", "1").strip() != "0",
    "auto_retry_antigravity": False,  # Strict rule: never auto-rerun Antigravity
}

ROOM_DISPLAY_META = {
    "mutfak_01_ada_vitrin": {"label": "Modern Ada & Vitrin", "is_primary": True, "order": 1},
    "mutfak_02_loft_mese": {"label": "Endüstriyel Loft & Meşe", "is_primary": True, "order": 2},
    "mutfak_03_ankastre_ada": {"label": "Ankastre Kule & Ada", "is_primary": True, "order": 3},
    "mutfak_04_monolitik_nis": {"label": "Monolitik Traverten Niş", "is_primary": True, "order": 4},
    "mutfak_05_simetrik_galeri": {"label": "Simetrik Galeri & Ön Ada", "is_primary": True, "order": 5},
    "davlumbaz_odak_mutfak": {"label": "Davlumbaz Odak (Yakın)", "is_primary": False, "order": 6},
    "modern_ada_mutfak": {"label": "Modern Ada Mutfak (Eski)", "is_primary": False, "order": 7},
    "klasik_mermer_mutfak": {"label": "Klasik Mermer Mutfak (Eski)", "is_primary": False, "order": 8},
    "nordic_minimal_mutfak": {"label": "Nordic Minimal Mutfak (Eski)", "is_primary": False, "order": 9},
}

CONTROL_MAP_SETTINGS = {
    "width": 1024,
    "height": 1280,
}

COMFY_CONFIG = {
    "server_url": os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/"),
    "timeout_sec": int(os.environ.get("COMFY_TIMEOUT_SEC", "600")),
    "steps": int(os.environ.get("COMFY_STEPS", "26")),
    "cfg": 1.0,
    "flux_guidance": 3.5,
    "sampler_name": "euler",
    "scheduler": "simple",
    "denoise": 0.86,
    "precomp_denoise": float(os.environ.get("COMFY_PRECOMP_DENOISE", "0.54")),
    "depth_strength": 0.68,
    "canny_strength": 0.78,
    "mask_blur_px": 4,
    "enable_hex_color_match": os.environ.get("CATALOG_COMFY_HEX_MATCH", "1").strip() != "0",
    "color_match_strength": float(os.environ.get("COMFY_COLOR_MATCH_STRENGTH", "0.85")),
    "unet_candidates": [
        os.environ.get("COMFY_FLUX_UNET", "").strip(),
        "flux1-dev-fp8.safetensors",
        "flux1-dev-fp8-e4m3fn.safetensors",
        "flux/flux1-dev-fp8.safetensors",
        "flux1-dev.safetensors",
    ],
    "checkpoint_candidates": [
        os.environ.get("COMFY_FLUX_CHECKPOINT", "").strip(),
        "flux1-dev-fp8.safetensors",
        "flux1-dev-fp8-e4m3fn.safetensors",
    ],
    "clip_l_candidates": [
        os.environ.get("COMFY_CLIP_L", "").strip(),
        "clip_l.safetensors",
    ],
    "t5_candidates": [
        os.environ.get("COMFY_T5XXL", "").strip(),
        "t5xxl_fp8_e4m3fn.safetensors",
        "t5xxl_fp8_e4m3fn_scaled.safetensors",
        "t5xxl_fp16.safetensors",
    ],
    "vae_candidates": [
        os.environ.get("COMFY_VAE", "").strip(),
        "ae.safetensors",
        "flux_vae.safetensors",
    ],
    "depth_controlnet_candidates": [
        os.environ.get("COMFY_CONTROLNET_DEPTH", "").strip(),
        "FLUX.1-dev-ControlNet-Union-Pro.safetensors",
        "flux-controlnet-union-pro.safetensors",
        "shakker-labs_FLUX.1-dev-ControlNet-Union-Pro.safetensors",
        "flux-depth-controlnet-v3.safetensors",
        "flux-depth-dev.safetensors",
        "InstantX-FLUX.1-dev-Controlnet-Union.safetensors",
    ],
    "canny_controlnet_candidates": [
        os.environ.get("COMFY_CONTROLNET_CANNY", "").strip(),
        "FLUX.1-dev-ControlNet-Union-Pro.safetensors",
        "flux-controlnet-union-pro.safetensors",
        "shakker-labs_FLUX.1-dev-ControlNet-Union-Pro.safetensors",
        "flux-canny-controlnet-v3.safetensors",
        "flux-canny-dev.safetensors",
        "InstantX-FLUX.1-dev-Controlnet-Union.safetensors",
    ],
}

COMFY_PRINT_ENHANCE_CONFIG = {
    "enable": os.environ.get("CATALOG_COMFY_ENHANCE", "1").strip() != "0",
    # Sayfa 1 %100 saf Blender Cycles + deterministik 3B gölge ve 315 DPI dizgi ile üretilir (ComfyUI kapalı)
    "enable_page1_relight": os.environ.get("CATALOG_COMFY_PAGE1_RELIGHT", "0").strip() == "1",
    "enable_page1_upscale": os.environ.get("CATALOG_COMFY_PAGE1_UPSCALE", "0").strip() == "1",
    "enable_hex_color_match": os.environ.get("CATALOG_COMFY_HEX_MATCH", "1").strip() != "0",
    "color_match_strength": float(os.environ.get("COMFY_COLOR_MATCH_STRENGTH", "0.85")),
    "server_url": os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/"),
    "relight_denoise": float(os.environ.get("COMFY_RELIGHT_DENOISE", "0.22")),
    "relight_steps": int(os.environ.get("COMFY_RELIGHT_STEPS", "14")),
    "relight_cfg": float(os.environ.get("COMFY_RELIGHT_CFG", "2.2")),
    "kitchen_refine_denoise": float(os.environ.get("COMFY_KITCHEN_REFINE_DENOISE", "0.14")),
    "kitchen_refine_steps": int(os.environ.get("COMFY_KITCHEN_REFINE_STEPS", "12")),
    # 270x260 mm katalog için 3200x3081 px = ~301 DPI (300-325 DPI baskı standardı)
    "print_target_px": int(os.environ.get("COMFY_PRINT_TARGET_PX", "3200")),
    "pdf_kitchen_jpeg_quality": int(os.environ.get("CATALOG_PDF_KITCHEN_JPEG_Q", "95")),
    "pdf_page1_jpeg_quality": int(os.environ.get("CATALOG_PDF_PAGE1_JPEG_Q", "0")),
    "upscale_model_candidates": [
        os.environ.get("COMFY_UPSCALE_MODEL", "").strip(),
        "4x-UltraSharp.pth",
        "RealESRGAN_x4plus.pth",
        "4x_NMKD-Siax_200k.pth",
        "4x_foolhardy_Remacri.pth",
        "SwinIR_4x.pth",
    ],
}

BLENDER_SEARCH_PATHS = [
    os.environ.get("BLENDER_EXE", "").strip(),
    r"C:\Program Files\Blender Foundation\Blender 5.0\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 4.5\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 4.4\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 4.3\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 4.2\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 4.1\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 4.0\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 3.6\blender.exe",
]


def discover_room_templates() -> list[dict]:
    """templates/rooms altında görsel + maske ikilisi olan mutfak şablonlarını döndürür."""
    if not TEMPLATES_ROOMS_DIR.exists():
        return []

    rooms: list[dict] = []
    seen_names: set[str] = set()
    for p in sorted(TEMPLATES_ROOMS_DIR.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file():
            continue
        if p.name.endswith("_mask.png") or p.name.endswith("_layout.json"):
            continue
        if p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            continue
        stem = p.stem
        if stem in seen_names:
            continue
        mask_path = TEMPLATES_ROOMS_DIR / f"{stem}_mask.png"
        if not mask_path.exists():
            continue
        layout_path = TEMPLATES_ROOMS_DIR / f"{stem}_layout.json"
        seen_names.add(stem)
        rmeta = ROOM_DISPLAY_META.get(stem, {})
        rooms.append({
            "name": stem,
            "label": rmeta.get("label") or stem.replace("_", " ").title(),
            "order": int(rmeta.get("order", 50)),
            "is_primary": bool(rmeta.get("is_primary", stem.startswith("mutfak_"))),
            "image_path": str(p),
            "mask_path": str(mask_path),
            "layout_path": str(layout_path) if layout_path.exists() else "",
        })
    rooms.sort(key=lambda r: (r["order"], r["name"].lower()))
    return rooms


def discover_layout_presets() -> list[dict]:
    """templates/layouts altında kayıtlı kare katalog alt şablon JSON dosyalarını döndürür."""
    if not TEMPLATES_LAYOUTS_DIR.exists():
        return []
    presets: list[dict] = []
    for p in sorted(TEMPLATES_LAYOUTS_DIR.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file() or p.suffix.lower() != ".json":
            continue
        presets.append({"id": p.stem, "path": str(p)})
    return presets
