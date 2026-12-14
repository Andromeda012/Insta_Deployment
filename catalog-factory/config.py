"""Global Kapak Katalog Fabrikası — Merkezi Konfigürasyon."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
INPUT_DIR = Path(os.environ.get("CATALOG_INPUT_DIR", BASE_DIR / "input_series"))
OUTPUT_DIR = Path(os.environ.get("CATALOG_OUTPUT_DIR", BASE_DIR / "output_series"))
SCRIPTS_DIR = BASE_DIR / "scripts"
TEMPLATES_ROOMS_DIR = BASE_DIR / "templates" / "rooms"
ASSETS_DIR = BASE_DIR / "assets"
LOGO_PATH = ASSETS_DIR / "logo.png"

MERGED_PDF_NAME = "Global_Kapak_Katalog_2026.pdf"
BRAND_NAME = "GLOBAL KAPAK ve MOBİLYA"
FOOTER_DISCLAIMER = "Bütün modellerimize lake ve membran uygulanmaktadır."

# Varsayılan katalog görsel kimliği (klasörde meta.json yoksa otomatik kullanılır)
DEFAULT_SERIES_CONFIG = {
    "color_name": "Soft Gri",
    "color_hex": "#D8DCE0",
    "finishes": {
        "parlak": False,
        "soft_touch": True,
        "hareli": False,
    },
    "page_start_base": 6,
}

# Standart kapak ölçüleri (milimetre -> Blender'da 1 birim = 1m kullanıldığı için /1000 ölçeklenir)
DOOR_SPECS = {
    "boy_kapak": {
        "width_mm": 450.0,
        "height_mm": 2100.0,
        "depth_mm": 18.0,
        "tr_label": "Boy Kapak",
        "en_label": "Full Size Cover",
    },
    "camli_kapak": {
        "width_mm": 450.0,
        "height_mm": 720.0,
        "depth_mm": 18.0,
        "tr_label": "Camlı Kapak",
        "en_label": "Glazed Cover",
    },
    "cekmece": {
        "width_mm": 540.0,
        "height_mm": 210.0,
        "depth_mm": 18.0,
        "tr_label": "Çekmece",
        "en_label": "Drawer",
    },
    "standart_kapak": {
        "width_mm": 450.0,
        "height_mm": 720.0,
        "depth_mm": 18.0,
        "tr_label": "Kapak",
        "en_label": "Cover",
    },
}

PIECE_ORDER = ["boy_kapak", "camli_kapak", "cekmece", "standart_kapak"]

STUDIO_RENDER_SETTINGS = {
    "width": 2400,
    "height": 3200,
    "samples": int(os.environ.get("BLENDER_STUDIO_SAMPLES", "64")),
    "engine": os.environ.get("BLENDER_ENGINE", "CYCLES"),
}

CONTROL_MAP_SETTINGS = {
    "width": 1024,
    "height": 1280,
}

COMFY_CONFIG = {
    "server_url": os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/"),
    "timeout_sec": int(os.environ.get("COMFY_TIMEOUT_SEC", "600")),
    "steps": int(os.environ.get("COMFY_STEPS", "24")),
    "cfg": 1.0,
    "flux_guidance": 3.5,
    "sampler_name": "euler",
    "scheduler": "simple",
    "denoise": 0.86,
    "precomp_denoise": float(os.environ.get("COMFY_PRECOMP_DENOISE", "0.44")),
    "depth_strength": 0.65,
    "canny_strength": 0.72,
    "mask_blur_px": 3,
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
        rooms.append({
            "name": stem,
            "image_path": str(p),
            "mask_path": str(mask_path),
            "layout_path": str(layout_path) if layout_path.exists() else "",
        })
    return rooms
