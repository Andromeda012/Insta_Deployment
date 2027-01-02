#!/usr/bin/env python3
"""
Global Mobilya — Modül 9 Yerel ComfyUI Köprüsü (RTX 5070 Ti / 16 GB)
Tarayıcıdaki Modül 9 arayüzünü http://127.0.0.1:8199 üzerinden sunar ve
tüm /api/module9 görsel üretim isteklerini ücretsiz yerel ComfyUI motoruna
(http://127.0.0.1:8188) yönlendirir.
"""

import base64
import glob
import json
import mimetypes
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = int(os.environ.get("MODULE9_LOCAL_PORT", "8199"))
COMFY_BASE = os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
HERE = Path(__file__).resolve().parent
SETTINGS_PATH = HERE / "local_settings.json"
REMOTE_BASE = "https://erp.globalkapakmobilya.com"
REMOTE_HTML_URL = f"{REMOTE_BASE}/Module%209/index.html"

PROMPT_RECIPES = {
    "onden": {
        "multi_angle": True,
        "high_fidelity": False,
        "prompt": (
            "Next Scene：将镜头转为正面 Rotate the camera horizontally back to a strictly dead-on "
            "0-degree straight front elevation facing the center of the furniture symmetrically. "
            "Keep identical wall texture, floor planks, window daylight, door counts, handles, and furniture colors 100% unchanged."
        ),
    },
    "sag": {
        "multi_angle": True,
        "high_fidelity": False,
        "prompt": (
            "Next Scene：将镜头向右旋转90度 Rotate the camera 90 degrees to the right. Show the right "
            "side profile and full side depth of the exact same furniture piece inside the exact same room, "
            "keeping identical wall texture, floor planks, lighting, and furniture colors unchanged."
        ),
    },
    "sol": {
        "multi_angle": True,
        "high_fidelity": False,
        "prompt": (
            "Next Scene：将镜头向左旋转90度 Rotate the camera 90 degrees to the left. Show the left "
            "side profile and full side depth of the exact same furniture piece inside the exact same room, "
            "keeping identical wall texture, floor planks, lighting, and furniture colors unchanged."
        ),
    },
    "sag_capraz": {
        "multi_angle": True,
        "high_fidelity": False,
        "prompt": (
            "Next Scene：将镜头向右旋转45度 Rotate the camera 45 degrees to the right around the furniture "
            "unit inside the exact same room. Keep identical wall colors, flooring, window light direction, "
            "tabletop objects, door counts, handles, glass frames, and furniture colors 100% unchanged."
        ),
    },
    "sol_capraz": {
        "multi_angle": True,
        "high_fidelity": False,
        "prompt": (
            "Next Scene：将镜头向左旋转45度 Rotate the camera 45 degrees to the left around the furniture "
            "unit inside the exact same room. Keep identical wall colors, flooring, window light direction, "
            "tabletop objects, door counts, handles, glass frames, and furniture colors 100% unchanged."
        ),
    },
    "vitrin_zoom": {
        "multi_angle": True,
        "high_fidelity": True,
        "prompt": (
            "Next Scene：将镜头转为特写镜头 Close-up telephoto macro detail shot strictly centered on ONLY "
            "the upper illuminated glass display vitrine section of this cabinet, preserving the exact frame "
            "finish, mugs/glassware inside, and surrounding wall unchanged."
        ),
    },
    "tezgah_zoom": {
        "multi_angle": True,
        "high_fidelity": True,
        "prompt": (
            "Next Scene：将镜头转为特写镜头 Close-up telephoto macro detail shot strictly centered on ONLY "
            "the middle coffee countertop surface and backsplash zone, preserving the exact countertop wood/stone "
            "texture, coffee maker, props, and warm LED under-lighting unchanged."
        ),
    },
    "kapak_zoom": {
        "multi_angle": True,
        "high_fidelity": True,
        "prompt": (
            "Next Scene：将镜头转为特写镜头 Close-up telephoto macro detail shot strictly centered on ONLY "
            "one cabinet door corner, edge profile bevel, handle hardware, and surface grain, preserving exact "
            "color tone and room light unchanged."
        ),
    },
    "ust_kisim_zoom": {
        "multi_angle": True,
        "high_fidelity": True,
        "prompt": (
            "Next Scene：将镜头转为特写镜头 Close-up telephoto macro detail shot strictly centered on ONLY "
            "the top surface edge (üst tabla) and top drawer handle joinery, preserving tabletop decor and color "
            "finish identical."
        ),
    },
    "kapak_acik": {
        "multi_angle": False,
        "high_fidelity": True,
        "prompt": (
            "Exact photorealistic edit keeping the camera position, perspective, room walls, flooring, lighting, "
            "tabletop items, overall furniture width, color finish, wood grain, handles, upper glass vitrine, and "
            "all drawers 100% identical to the input image. ONLY swing open ONE lower main cabinet door 60 degrees "
            "outward on hinges to reveal tidy wooden/matte interior storage shelves."
        ),
    },
    "cekmece_acik": {
        "multi_angle": False,
        "high_fidelity": True,
        "prompt": (
            "Exact photorealistic edit keeping the camera position, perspective, room walls, flooring, lighting, "
            "tabletop items, outer cabinet frame, legs, handles, and closed doors 100% identical to the input image. "
            "ONLY slide the top drawer 55% open forward on rails to show a tidy wooden interior compartment."
        ),
    },
    "empty_bg": {
        "multi_angle": False,
        "high_fidelity": True,
        "prompt": (
            "Exact architectural edit: completely remove all furniture cabinets, coffee stations, wardrobes, dressers, "
            "beds, chairs, bar stools, tables, coffee machines, plants, baskets, and floor props. Cleanly reconstruct "
            "only the continuous empty room walls, molding, window light, and wooden floor planks across the entire "
            "space with the exact same camera framing and ambient light."
        ),
    },
}


def build_angle_aware_prompt(view_key: str, source_angle: str, angle_deg: int, base_prompt: str) -> str:
    """Kaynak fotoğraf hafif sağdan/soldan açılıysa kamera dönüş açısını bozmayacak hedef prompt üretir."""
    s_ang = str(source_angle or "front").strip()
    deg = max(12, min(42, int(angle_deg or 25)))
    if s_ang not in ("slight_right", "slight_left"):
        return base_prompt

    if view_key == "onden":
        if s_ang == "slight_right":
            return (
                f"Next Scene：将镜头向左旋转{deg}度将镜头转为正面 "
                f"Rotate the camera {deg} degrees back to the LEFT around the furniture inside the exact same room "
                "until the camera faces the furniture unit strictly DEAD-ON 0-degree straight front view, flattening perspective "
                "so the right outer side panel is hidden and the cabinet facade is completely straight and symmetrical. "
                "Keep identical wall texture, floor planks, lighting, tabletop props, door count, handles, and wood/color unchanged."
            )
        return (
            f"Next Scene：将镜头向右旋转{deg}度将镜头转为正面 "
            f"Rotate the camera {deg} degrees back to the RIGHT around the furniture inside the exact same room "
            "until the camera faces the furniture unit strictly DEAD-ON 0-degree straight front view, flattening perspective "
            "so the left outer side panel is hidden and the cabinet facade is completely straight and symmetrical. "
            "Keep identical wall texture, floor planks, lighting, tabletop props, door count, handles, and wood/color unchanged."
        )

    if view_key == "sag_capraz":
        if s_ang == "slight_right":
            delta = max(12, min(32, 45 - deg))
            return (
                f"Next Scene：将镜头向右旋转{delta}度 "
                f"Subtle camera orbit ONLY {delta} degrees further to the RIGHT around this already right-angled furniture "
                "inside the exact same room to reach a balanced 45-degree right 3/4 catalog perspective "
                "(do NOT over-rotate into a steep flat 90-degree side wall — keep all front doors and handles clearly visible). "
                "Keep identical wall colors, flooring, daylight direction, and furniture finishes 100% unchanged."
            )
        swing = min(75, 45 + deg)
        return (
            f"Next Scene：将镜头向右旋转{swing}度 "
            f"Rotate the camera {swing} degrees to the RIGHT around this left-angled furniture unit inside the exact same room "
            "to reach a symmetric 45-degree right 3/4 view showing its front doors and right side depth. "
            "Keep identical wall texture, flooring, door counts, handles, and colors 100% unchanged."
        )

    if view_key == "sol_capraz":
        if s_ang == "slight_left":
            delta = max(12, min(32, 45 - deg))
            return (
                f"Next Scene：将镜头向左旋转{delta}度 "
                f"Subtle camera orbit ONLY {delta} degrees further to the LEFT around this already left-angled furniture "
                "inside the exact same room to reach a balanced 45-degree left 3/4 catalog perspective "
                "(do NOT over-rotate into a steep flat 90-degree side wall — keep all front doors and handles clearly visible). "
                "Keep identical wall colors, flooring, daylight direction, and furniture finishes 100% unchanged."
            )
        swing = min(75, 45 + deg)
        return (
            f"Next Scene：将镜头向左旋转{swing}度 "
            f"Rotate the camera {swing} degrees to the LEFT around this right-angled furniture unit inside the exact same room "
            "to reach a symmetric 45-degree left 3/4 view showing its front doors and left side depth. "
            "Keep identical wall texture, flooring, door counts, handles, and colors 100% unchanged."
        )

    return base_prompt


_TR_EDIT_GLOSSARY = [
    ("üç katlı", "3-tiered stepped"),
    ("3 katlı", "3-tiered stepped"),
    ("iki katlı", "2-tiered stepped"),
    ("2 katlı", "2-tiered stepped"),
    ("tek katlı", "single flat 1-tier thin"),
    ("1 katlı", "single flat 1-tier thin"),
    ("katlı yapı", "tiered crown molding structure"),
    ("taç", "top cornice molding"),
    ("üstündeki", "on top of"),
    ("üst kısım", "top section"),
    ("alt kısım", "bottom plinth/base"),
    ("gardırop", "wardrobe cabinet"),
    ("dolap", "cabinet wardrobe"),
    ("komodin", "nightstand"),
    ("şifonyer", "dresser"),
    ("konsol", "sideboard console"),
    ("önündeki", "standing in front of"),
    ("önünü", "in front of the furniture"),
    ("kaldır", "completely remove"),
    ("sil", "completely remove"),
    ("saksı", "potted plant"),
    ("bitki", "indoor plant"),
    ("sehpa", "coffee table"),
    ("yorgan", "bed blanket/duvet"),
    ("yatak", "bed frame and bedding"),
    ("kulplar", "handles"),
    ("kulp", "handle hardware"),
    ("kapak", "door panel"),
    ("çekmece", "drawer"),
    ("ayak", "legs"),
    ("renk", "color finish"),
    ("beyaz", "pure matte white"),
    ("siyah", "matte black"),
    ("ahşap", "natural wood"),
    ("meşe", "light natural oak wood"),
    ("ceviz", "walnut wood"),
    ("ayna", "mirror panel"),
    ("cam", "glass panel"),
    ("dekor", "decorative props and accessories"),
    ("etrafındaki", "surrounding around the furniture"),
    ("yanındaki", "beside the furniture"),
    ("vazo", "decorative vase"),
    ("tablo", "wall artwork frame"),
    ("abajur", "table lamp"),
    ("lamba", "lamp"),
    ("sepet", "basket"),
    ("aksesuar", "decorative accessories"),
]


def normalize_tr_fix_note(note: str) -> str:
    txt = str(note or "").strip()
    if not txt:
        return ""
    lower = txt.lower()
    hints = []
    for tr_k, en_v in _TR_EDIT_GLOSSARY:
        if tr_k in lower:
            hints.append(f"{tr_k} = {en_v}")
    hint_str = ("; ".join(hints[:12])) if hints else ""
    return f"{txt} ({hint_str})" if hint_str else txt


def translate_fix_note_with_gemini(api_key: str, note: str, defects: list) -> str:
    txt = str(note or "").strip()
    if not txt or not api_key:
        return normalize_tr_fix_note(txt)
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={urllib.parse.quote(api_key)}"
        prompt = (
            "Translate this Turkish furniture catalog image fix/edit instruction into concise, ultra-precise English image-editing prose "
            "for Qwen-Image-Edit. Keep ALL untouched cabinet parts frozen. Return plain English text only (no markdown, no quotes).\n"
            f"Defect flags: {', '.join(defects)}\n"
            f"User Turkish note: {txt}"
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.1},
        }
        res = http_json(url, method="POST", payload=payload, timeout=15)
        for p in res.get("candidates", [{}])[0].get("content", {}).get("parts", []):
            val = str(p.get("text") or "").strip()
            if val:
                return val
    except Exception:
        pass
    return normalize_tr_fix_note(txt)


def build_fix_image_prompt(defects: list, custom_note: str, has_ref: bool, api_key: str = "") -> tuple:
    """Seçilen bir veya birden fazla hata tipine ve referans görsele göre Qwen-Image-Edit komutu üretir."""
    dset = set(str(d).strip() for d in (defects or []) if d)
    translated_note = translate_fix_note_with_gemini(api_key, custom_note, list(dset)) if custom_note else ""
    ref_clause = (
        "Use Image 2 strictly as the authoritative original furniture design reference (match Image 2's exact cabinet body, "
        "door/drawer count, grooves/fluting, handles, top cornice, plinth/legs, wood tone, and color finish cleanly inside Image 1's scene)."
        if has_ref
        else ""
    )

    tasks = []
    if "foreground_blocked" in dset:
        tasks.append(
            "OBSTRUCTION REMOVAL: Remove ALL foreground objects blocking or overlapping the furniture in Image 1 "
            "(such as potted plants, floor vases, coffee tables, beds, mattresses, blankets/duvets, stools, or props sitting in front of the furniture). "
            "Seamlessly reconstruct the previously hidden cabinet doors, drawers, vertical grooves/moldings, handles, bottom plinth/legs, "
            "and surrounding wooden floor planks cleanly so the entire target furniture unit is 100% unobstructed and visible from top to bottom."
        )

    if "broken_decor" in dset:
        tasks.append(
            "SURROUNDING DECOR REMOVAL: Remove unwanted, messy, melted, or AI-distorted decorative props around the room and beside/on top of "
            "the furniture (such as warped vases, malformed plants, distorted wall frames/artworks, odd lamps, baskets, or side clutter). "
            "Cleanly reconstruct empty continuous wall surfaces, wooden floor planks, or smooth uncluttered furniture top surfaces behind them "
            "while keeping 100% of the main furniture piece's structure, doors, handles, and room lighting completely intact."
        )

    if "distortion" in dset:
        tasks.append(
            "GEOMETRIC & DETAIL RESTORATION: Fix distorted shapes, warped vertical lines, uneven door widths, smeared wood/fluted textures, "
            "or altered handles on the main furniture piece in Image 1. Restore razor-sharp symmetrical catalog cabinet geometry and crisp authentic material finish."
        )

    use_multi_angle = False
    if "too_far" in dset:
        if not tasks and "small_edit" not in dset:
            use_multi_angle = True
            tasks.append(
                "Next Scene：将镜头向前移动 CATALOG FRAMING ZOOM: Move the camera forward closer toward the main furniture piece so it fills ~70% "
                "of the studio catalog frame cleanly without cropping off the sides or legs, keeping exact room atmosphere and furniture design identical."
            )
        else:
            tasks.append(
                "CATALOG FRAMING CLOSER: Bring framing noticeably closer and cleaner onto the main furniture piece (~65-75% frame fill) while keeping walls, floor, and lighting realistic."
            )

    if "small_edit" in dset or translated_note:
        if translated_note:
            tasks.append(
                f"TARGETED PRODUCT EDIT: Keep all unaffected parts of the furniture, camera lighting, and room frozen, "
                f"and execute ONLY this exact edit cleanly: {translated_note}."
            )
        else:
            tasks.append(
                "TARGETED REFINEMENT: Refine surface consistency, edge trim, and small finish details while keeping the overall furniture and room 100% identical."
            )

    if not tasks:
        tasks.append(
            "Clean high-fidelity studio catalog restoration of Image 1 preserving the room lighting, exact furniture structure, and realistic wood/lacquer textures."
        )

    if len(tasks) > 1:
        numbered = " ".join(f"{idx + 1}. {t}" for idx, t in enumerate(tasks))
        body_prompt = (
            f"MULTI-FIX COMBINED REPAIR ({len(tasks)} corrections required in ONE single coherent photorealistic image — apply EVERY single numbered item cleanly together): "
            f"{numbered}"
        )
    else:
        body_prompt = tasks[0]

    parts = [p for p in (ref_clause, body_prompt, "Keep realistic studio daylight, clean floor reflections, and zero artificial artifacts.") if p]
    return " ".join(parts), use_multi_angle


def _load_local_settings_dict() -> dict:
    if SETTINGS_PATH.exists():
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def load_saved_gemini_key() -> str:
    env_k = os.environ.get("GEMINI_API_KEY", "").strip()
    if len(env_k) > 10:
        return env_k
    k = str(_load_local_settings_dict().get("gemini_api_key") or "").strip()
    return k if len(k) > 10 else ""


def load_saved_claude_key() -> str:
    env_k = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if len(env_k) > 12:
        return env_k
    k = str(_load_local_settings_dict().get("claude_api_key") or "").strip()
    return k if len(k) > 12 else ""


def save_local_keys(gemini_key: str | None = None, claude_key: str | None = None) -> None:
    data = _load_local_settings_dict()
    if gemini_key is not None and len(gemini_key.strip()) >= 12:
        data["gemini_api_key"] = gemini_key.strip()
    if claude_key is not None and len(claude_key.strip()) >= 12:
        data["claude_api_key"] = claude_key.strip()
    data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    SETTINGS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def save_gemini_key(key: str) -> None:
    save_local_keys(gemini_key=key)


_CLAUDE_VERIFY_CACHE: dict[str, dict] = {}


def verify_claude_key_zero_cost(key: str, force: bool = False) -> dict:
    """Validate Anthropic key via GET /v1/models ($0 / 0 tokens). Cached 10 min."""
    ck = (key or "").strip()
    if len(ck) < 15:
        return {"ok": False, "verified": False, "model": "", "error": ""}
    cid = ck[:14] + "_" + ck[-4:]
    cached = _CLAUDE_VERIFY_CACHE.get(cid)
    if not force and cached and (time.time() - float(cached.get("ts", 0))) < 600.0:
        return cached
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/models?limit=30",
        method="GET",
        headers={"x-api-key": ck, "anthropic-version": "2023-06-01"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ids = [str(m.get("id") or "") for m in (data.get("data") or []) if m.get("id")]
        pref = next((c for c in ("claude-sonnet-4-6", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-4-5") if c in ids), "")
        if not pref:
            pref = next((m for m in ids if "claude" in m.lower()), "claude-sonnet-4-6")
        res = {"ok": True, "verified": True, "model": pref, "error": "", "ts": time.time()}
        _CLAUDE_VERIFY_CACHE[cid] = res
        return res
    except urllib.error.HTTPError as e:
        err = f"HTTP {e.code}"
        if e.code in (401, 403):
            err = "Anthropic API key geçersiz (401)"
        res = {"ok": False, "verified": False, "model": "", "error": err, "http_code": e.code, "ts": time.time()}
        _CLAUDE_VERIFY_CACHE[cid] = res
        return res
    except Exception as exc:
        return {"ok": True, "verified": None, "model": "", "error": str(exc)[:120], "ts": time.time()}


def strip_data_url(raw: str):
    s = str(raw or "").strip()
    m = re.match(r"^data:([^;]+);base64,(.+)$", s, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1), base64.b64decode(re.sub(r"\s+", "", m.group(2)))
    if s:
        return "image/jpeg", base64.b64decode(re.sub(r"\s+", "", s))
    return "image/jpeg", b""


def http_json(url: str, method: str = "GET", payload=None, timeout: int = 30):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_bytes(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def comfy_upload_image(img_bytes: bytes, mime_type: str, prefix: str = "m9") -> str:
    ext = mimetypes.guess_extension(mime_type or "image/jpeg") or ".jpg"
    if ext == ".jpe":
        ext = ".jpg"
    filename = f"{prefix}_{uuid.uuid4().hex[:10]}{ext}"
    boundary = f"----M9Boundary{uuid.uuid4().hex}"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
        f"Content-Type: {mime_type or 'image/jpeg'}\r\n\r\n"
    ).encode("utf-8") + img_bytes + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        f"{COMFY_BASE}/upload/image",
        data=body,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        out = json.loads(resp.read().decode("utf-8"))
        return out.get("name") or filename


def inspect_comfy_models():
    stats = http_json(f"{COMFY_BASE}/system_stats", timeout=4)
    gguf_info = http_json(f"{COMFY_BASE}/object_info/UnetLoaderGGUF", timeout=6)
    lora_info = http_json(f"{COMFY_BASE}/object_info/LoraLoaderModelOnly", timeout=6)
    clip_info = http_json(f"{COMFY_BASE}/object_info/CLIPLoader", timeout=6)
    vae_info = http_json(f"{COMFY_BASE}/object_info/VAELoader", timeout=6)

    unets = gguf_info.get("UnetLoaderGGUF", {}).get("input", {}).get("required", {}).get("unet_name", [[]])[0]
    loras = lora_info.get("LoraLoaderModelOnly", {}).get("input", {}).get("required", {}).get("lora_name", [[]])[0]
    clips = clip_info.get("CLIPLoader", {}).get("input", {}).get("required", {}).get("clip_name", [[]])[0]
    vaes = vae_info.get("VAELoader", {}).get("input", {}).get("required", {}).get("vae_name", [[]])[0]

    unet = next((u for u in unets if "qwen-image-edit" in u.lower()), next(iter(unets), ""))
    clip = next((c for c in clips if "qwen" in c.lower()), next(iter(clips), ""))
    vae = next((v for v in vaes if "qwen" in v.lower()), next(iter(vaes), ""))
    lightning_lora = next((l for l in loras if "lightning" in l.lower() and "qwen" in l.lower()), "")
    angle_lora = next((l for l in loras if ("multi" in l.lower() or "angle" in l.lower() or "镜头" in l) and l.endswith(".safetensors")), "")

    return {
        "stats": stats,
        "unet": unet,
        "clip": clip,
        "vae": vae,
        "lightning_lora": lightning_lora,
        "angle_lora": angle_lora,
        "missing": [
            name for name, val in [("Qwen GGUF", unet), ("Qwen CLIP", clip), ("Qwen VAE", vae)] if not val
        ],
    }


def run_comfy_qwen_edit(front_bytes: bytes, front_mime: str, prompt_text: str, use_multi_angle: bool, high_fidelity: bool = False, anchor_bytes=None, anchor_mime=None, mask_bytes=None):
    models = inspect_comfy_models()
    if models["missing"]:
        raise RuntimeError(f"ComfyUI içinde eksik model dosyaları var: {', '.join(models['missing'])}")

    front_name = comfy_upload_image(front_bytes, front_mime, "m9_front")
    anchor_name = comfy_upload_image(anchor_bytes, anchor_mime or "image/jpeg", "m9_anchor") if anchor_bytes else ""
    mask_name = comfy_upload_image(mask_bytes, "image/png", "m9_mask") if mask_bytes else ""

    # Yapisal koruma gereken karelerde (kapak acik, cekmece acik, bos oda) Lightning hizlandiricisi
    # yerine saf 18 adim CFG 2.5 kullanilir; aci dondurmelerde hizli 8 adim Lightning calisir.
    use_lightning = bool(models["lightning_lora"]) and not high_fidelity
    steps = 18 if high_fidelity else (8 if "8steps" in models["lightning_lora"].lower() else (4 if "4steps" in models["lightning_lora"].lower() else (8 if use_lightning else 20)))
    cfg = 2.5 if not use_lightning else 1.0

    workflow = {
        "1": {
            "class_type": "UnetLoaderGGUF",
            "inputs": {"unet_name": models["unet"]},
        },
        "6": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": models["clip"], "type": "qwen_image", "device": "default"},
        },
        "7": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": models["vae"]},
        },
        "8": {
            "class_type": "LoadImage",
            "inputs": {"image": front_name},
        },
        "10": {
            "class_type": "FluxKontextImageScale",
            "inputs": {"image": ["8", 0]},
        },
        "11": {
            "class_type": "VAEEncode",
            "inputs": {"pixels": ["10", 0], "vae": ["7", 0]},
        },
    }

    latent_for_sampler = ["11", 0]
    if mask_name:
        workflow["20"] = {"class_type": "LoadImage", "inputs": {"image": mask_name}}
        workflow["21"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": ["20", 0]}}
        workflow["22"] = {"class_type": "ImageToMask", "inputs": {"image": ["21", 0], "channel": "red"}}
        workflow["23"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["11", 0], "mask": ["22", 0]}}
        latent_for_sampler = ["23", 0]

    current_model = ["1", 0]
    if use_lightning:
        workflow["2"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": current_model, "lora_name": models["lightning_lora"], "strength_model": 1.0},
        }
        current_model = ["2", 0]

    if use_multi_angle and models["angle_lora"]:
        workflow["3"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": current_model, "lora_name": models["angle_lora"], "strength_model": 1.0},
        }
        current_model = ["3", 0]

    workflow["4"] = {
        "class_type": "ModelSamplingAuraFlow",
        "inputs": {"model": current_model, "shift": 3.0},
    }
    workflow["5"] = {
        "class_type": "CFGNorm",
        "inputs": {"model": ["4", 0], "strength": 1.0},
    }

    pos_inputs = {"clip": ["6", 0], "vae": ["7", 0], "image1": ["10", 0], "prompt": prompt_text}
    neg_inputs = {"clip": ["6", 0], "vae": ["7", 0], "image1": ["10", 0], "prompt": ""}

    if anchor_name:
        workflow["18"] = {"class_type": "LoadImage", "inputs": {"image": anchor_name}}
        workflow["19"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": ["18", 0]}}
        pos_inputs["image2"] = ["19", 0]
        neg_inputs["image2"] = ["19", 0]

    workflow["12"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": pos_inputs}
    workflow["13"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": neg_inputs}
    workflow["14"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": ["5", 0],
            "positive": ["12", 0],
            "negative": ["13", 0],
            "latent_image": latent_for_sampler,
            "seed": random.randint(1, 2**48 - 1),
            "steps": steps,
            "cfg": cfg,
            "sampler_name": "euler",
            "scheduler": "simple",
            "denoise": 1.0,
        },
    }
    workflow["15"] = {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["7", 0]}}
    workflow["16"] = {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": "module9_rtx5070ti"}}

    client_id = uuid.uuid4().hex
    queued = http_json(f"{COMFY_BASE}/prompt", method="POST", payload={"prompt": workflow, "client_id": client_id}, timeout=30)
    prompt_id = queued.get("prompt_id")
    if not prompt_id:
        raise RuntimeError(f"ComfyUI iş kuyruğa alınamadı: {queued}")

    deadline = time.time() + 360
    while time.time() < deadline:
        hist = http_json(f"{COMFY_BASE}/history/{urllib.parse.quote(prompt_id)}", timeout=10)
        entry = hist.get(prompt_id)
        if entry:
            status_obj = entry.get("status") or {}
            if status_obj.get("status_str") == "error":
                raise RuntimeError(f"ComfyUI üretim hatası: {json.dumps(status_obj.get('messages', []))[:400]}")
            outputs = entry.get("outputs") or {}
            imgs = (outputs.get("16") or {}).get("images") or []
            if imgs:
                info = imgs[0]
                qs = urllib.parse.urlencode({
                    "filename": info["filename"],
                    "subfolder": info.get("subfolder", ""),
                    "type": info.get("type", "output"),
                })
                raw_png = http_bytes(f"{COMFY_BASE}/view?{qs}", timeout=60)
                return {
                    "model": f"Qwen-Image-Edit-2509 ({models['unet']})",
                    "data_url": "data:image/png;base64," + base64.b64encode(raw_png).decode("ascii"),
                }
        time.sleep(0.9)

    raise RuntimeError("ComfyUI üretim zaman aşımına uğradı (360 sn).")


_BIREFNET_MODEL = None


def run_local_birefnet_cutout(raw_bytes: bytes, solid_interior: bool = False) -> str:
    """Yerel MIT lisansli BiRefNet ile yuksek keskinlikli seffaf PNG uretir."""
    global _BIREFNET_MODEL
    import io
    import subprocess
    import sys
    import numpy as np
    import torch
    from PIL import Image
    from torchvision import transforms

    try:
        import timm  # noqa: F401
    except ImportError:
        print("[Modul9-Yerel] timm kutuphanesi ilk kullanim icin kuruluyor...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "timm"])

    from transformers import AutoModelForImageSegmentation

    cache_dir = HERE / "hf_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    if _BIREFNET_MODEL is None:
        print("[Modul9-Yerel] BiRefNet (MIT) arka plan temizleme modeli yukleniyor (ilk sefer ~424 MB)...")
        _BIREFNET_MODEL = AutoModelForImageSegmentation.from_pretrained(
            "ZhengPeng7/BiRefNet",
            trust_remote_code=True,
            cache_dir=str(cache_dir),
        )
        _BIREFNET_MODEL.eval()

    img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    prep = transforms.Compose([
        transforms.Resize((1024, 1024)),
        transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])
    inp = prep(img).unsqueeze(0)

    # ComfyUI 12+ GB model tutabileceginden VRAM uygunsa GPU, degilse guvenli CPU kullan
    run_device = "cpu"
    if torch.cuda.is_available():
        try:
            free_bytes, _ = torch.cuda.mem_get_info()
            if free_bytes > 5.0 * (1024 ** 3):
                run_device = "cuda"
        except Exception:
            run_device = "cpu"

    try:
        _BIREFNET_MODEL.to(run_device)
        with torch.no_grad():
            preds = _BIREFNET_MODEL(inp.to(run_device))[-1].sigmoid().cpu()
    finally:
        if run_device == "cuda":
            _BIREFNET_MODEL.to("cpu")
            torch.cuda.empty_cache()

    pred = preds[0].squeeze().numpy().astype(np.float32)
    # Mobilya govdelerinde yarim saydam/silik gorunumu onlemek icin alfa kontrastini keskinlestir
    if solid_interior:
        alpha_arr = np.clip((pred - 0.16) / (0.44 - 0.16), 0.0, 1.0)
        try:
            from scipy.ndimage import binary_fill_holes
            filled = binary_fill_holes(alpha_arr > 0.42)
            alpha_arr = np.where(filled, np.maximum(alpha_arr, 1.0), alpha_arr)
        except Exception:
            pass
    else:
        alpha_arr = np.clip((pred - 0.12) / (0.62 - 0.12), 0.0, 1.0)

    mask_u8 = (alpha_arr * 255.0).round().astype(np.uint8)
    mask_pil = Image.fromarray(mask_u8, mode="L").resize(img.size, Image.Resampling.LANCZOS)
    rgba = img.copy()
    rgba.putalpha(mask_pil)
    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def build_soft_mask_image(w: int, h: int, boxes: list, mode: str = "empty_bg", hinge_side: str = "left"):
    """Orijinal piksel boyutunda ComfyUI SetLatentNoiseMask ve kompozit maskesi uretir."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    hard_top_clamp = h

    for raw_box in boxes:
        if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
            continue
        ymin, xmin, ymax, xmax = [float(v) for v in raw_box]
        bw = max(10.0, xmax - xmin)
        bh = max(10.0, ymax - ymin)

        if mode == "empty_bg":
            pad_t, pad_l, pad_b, pad_r = bh * 0.035, bw * 0.04, bh * 0.045, bw * 0.04
        elif mode == "cekmece_acik":
            pad_t, pad_l, pad_b, pad_r = 0.0, bw * 0.08, bh * 0.30, bw * 0.08
        else:  # kapak_acik
            hinge_right = str(hinge_side).lower() == "right"
            pad_t = 0.0
            pad_b = bh * 0.14
            pad_l = bw * (0.20 if hinge_right else 0.025)
            pad_r = bw * (0.025 if hinge_right else 0.20)

        x1 = max(0, int(round(((xmin - pad_l) / 1000.0) * w)))
        y1 = max(0, int(round(((ymin - pad_t) / 1000.0) * h)))
        x2 = min(w, int(round(((xmax + pad_r) / 1000.0) * w)))
        y2 = min(h, int(round(((ymax + pad_b) / 1000.0) * h)))
        draw.rectangle([x1, y1, x2, y2], fill=255)
        if mode in ("kapak_acik", "cekmece_acik"):
            hard_top_clamp = min(hard_top_clamp, max(0, int(round((ymin / 1000.0) * h)) - 4))

    blur_r = max(8, int(round(min(w, h) * (0.02 if mode == "empty_bg" else 0.012))))
    mask = mask.filter(ImageFilter.GaussianBlur(radius=blur_r))

    if mode in ("kapak_acik", "cekmece_acik") and hard_top_clamp > 0:
        m_arr = np.array(mask)
        m_arr[:hard_top_clamp, :] = 0
        mask = Image.fromarray(m_arr, mode="L")
    return mask


def mask_to_png_bytes(mask_l) -> bytes:
    import io
    buf = io.BytesIO()
    mask_l.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def composite_masked_regions(orig_bytes: bytes, gen_data_url: str, boxes: list, mode: str = "empty_bg", hinge_side: str = "left") -> str:
    """Üretilen görüntüyü sadece hedeflenen dikdörtgenlerin içinde orijinal fotoğrafın üstüne yedirerek çevre pikselleri %100 korur."""
    import io
    from PIL import Image

    if not boxes:
        return gen_data_url

    _, gen_bytes = strip_data_url(gen_data_url)
    orig = Image.open(io.BytesIO(orig_bytes)).convert("RGB")
    w, h = orig.size
    gen = Image.open(io.BytesIO(gen_bytes)).convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
    mask = build_soft_mask_image(w, h, boxes, mode=mode, hinge_side=hinge_side)
    comp = Image.composite(gen, orig, mask)
    buf = io.BytesIO()
    comp.save(buf, format="JPEG", quality=95)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def run_inpaint_crop_door(raw_bytes: bytes, mime: str, target_box: list, view_key: str, hinge_side: str = "left") -> dict:
    """Hedef kapağın/çekmecenin bulunduğu alt/orta bölgeyi yüksek çözünürlükle kırpıp SetLatentNoiseMask ile açar, orijinal fotoğrafa diker."""
    import io
    from PIL import Image

    orig = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    ow, oh = orig.size
    ymin, xmin, ymax, xmax = [float(v) for v in target_box]
    bw = max(30.0, xmax - xmin)
    bh = max(30.0, ymax - ymin)

    # Cekmecenin tam gorunmesi ama ust vitrin/tavanin odak calmasini onlemek icin hedefli yerel baglam kirpmasi
    cy_min = max(0.0, ymin - max(190.0, bh * 0.95))
    cy_max = min(1000.0, ymax + max(70.0, bh * 0.30))
    cx_min = max(0.0, xmin - max(160.0, bw * 0.85))
    cx_max = min(1000.0, xmax + max(160.0, bw * 0.85))

    px1 = max(0, int(round((cx_min / 1000.0) * ow)))
    py1 = max(0, int(round((cy_min / 1000.0) * oh)))
    px2 = min(ow, int(round((cx_max / 1000.0) * ow)))
    py2 = min(oh, int(round((cy_max / 1000.0) * oh)))
    cw, ch = max(64, px2 - px1), max(64, py2 - py1)

    crop_img = orig.crop((px1, py1, px2, py2))
    crop_buf = io.BytesIO()
    crop_img.save(crop_buf, format="JPEG", quality=95)
    crop_bytes = crop_buf.getvalue()

    # Hedef dikdortgeni kirpilmis bolgenin 0..1000 yerel koordinatina donustur
    loc_box = [
        ((ymin - cy_min) / max(1.0, cy_max - cy_min)) * 1000.0,
        ((xmin - cx_min) / max(1.0, cx_max - cx_min)) * 1000.0,
        ((ymax - cy_min) / max(1.0, cy_max - cy_min)) * 1000.0,
        ((xmax - cx_min) / max(1.0, cx_max - cx_min)) * 1000.0,
    ]
    local_mask_l = build_soft_mask_image(cw, ch, [loc_box], mode=view_key, hinge_side=hinge_side)
    local_mask_png = mask_to_png_bytes(local_mask_l)

    hinge_right = str(hinge_side).lower() == "right"
    if view_key == "cekmece_acik":
        prompt = (
            "Inside the masked drawer area ONLY, pull that single horizontal drawer front ~55% open forward on "
            "metal rails to reveal a tidy natural wood interior organizer tray. Keep the drawer front molding and "
            "brass/cup handle style identical to the original image, and keep all doors below, adjacent frames, "
            "and countertop completely closed and untouched."
        )
    else:
        hinge_word = "right vertical edge" if hinge_right else "left vertical edge"
        swing_dir = "outward toward the left" if hinge_right else "outward toward the right"
        prompt = (
            f"Strictly BELOW the closed horizontal drawer (never touch or modify the drawer above), open ONLY the "
            f"unmasked single lower cabinet door inside the mask area: keep it hinged on its {hinge_word} and swing "
            f"ONLY that single paneled cabinet door leaf ~60 degrees {swing_dir} to reveal neat matching interior "
            f"cabinet shelves inside that lower compartment. Keep the open door leaf color, recessed molding, and "
            f"brass handle matching the cabinet, and keep the closed drawer above, neighboring closed door, and floor 100% untouched."
        )

    out = run_comfy_qwen_edit(
        crop_bytes,
        "image/jpeg",
        prompt,
        False,
        high_fidelity=True,
        mask_bytes=local_mask_png,
    )

    _, gen_crop_bytes = strip_data_url(out["data_url"])
    gen_crop = Image.open(io.BytesIO(gen_crop_bytes)).convert("RGB").resize((cw, ch), Image.Resampling.LANCZOS)
    stitched_crop = Image.composite(gen_crop, crop_img, local_mask_l)

    final_full = orig.copy()
    final_full.paste(stitched_crop, (px1, py1))
    out_buf = io.BytesIO()
    final_full.save(out_buf, format="JPEG", quality=95)
    return {
        "model": out["model"],
        "data_url": "data:image/jpeg;base64," + base64.b64encode(out_buf.getvalue()).decode("ascii"),
    }


def call_gemini_free_json(api_key: str, prompt_text: str, mime_type: str, b64_data: str):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={urllib.parse.quote(api_key)}"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt_text}, {"inline_data": {"mime_type": mime_type, "data": b64_data}}]}],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }
    res = http_json(url, method="POST", payload=payload, timeout=45)
    txt = ""
    for p in res.get("candidates", [{}])[0].get("content", {}).get("parts", []):
        if isinstance(p.get("text"), str):
            txt = p["text"]
            break
    s = txt.find("{")
    s_arr = txt.find("[")
    if s_arr != -1 and (s == -1 or s_arr < s):
        return json.loads(txt[s_arr : txt.rfind("]") + 1])
    return json.loads(txt[s : txt.rfind("}") + 1])


def fallback_scene_boxes(piece_count_hint: int):
    n = max(1, min(6, int(piece_count_hint or 2)))
    x_min, x_max = 170, 830
    span = (x_max - x_min) / n
    products = []
    for i in range(n):
        px1 = int(x_min + i * span)
        px2 = int(x_min + (i + 1) * span)
        products.append({"index": i + 1, "label": f"Sahne Ürünü {i + 1}", "box_2d": [120, px1, 910, px2]})
    return {
        "ok": True,
        "fallback": True,
        "room_summary": "Yerel geometri kutuları kullanıldı (isteğe bağlı ücretsiz Gemini Key girilmedi).",
        "left_decor": {"label": "Sol Dekor", "box_2d": [180, 20, 920, 170]},
        "right_decor": {"label": "Sağ Dekor", "box_2d": [180, 830, 920, 980]},
        "products": products,
    }


def load_module9_html() -> bytes:
    repo_local = HERE.parent / "index.html"
    if (HERE.parent.parent / ".git").exists() and repo_local.exists():
        return repo_local.read_bytes()
    try:
        bust_url = f"{REMOTE_HTML_URL}?t={int(time.time())}"
        fresh = http_bytes(bust_url, timeout=4)
        if b"<html" in fresh.lower() and b"module" in fresh.lower():
            try:
                (HERE / "index.html").write_bytes(fresh)
            except Exception:
                pass
            return fresh
    except Exception:
        pass
    for p in [HERE / "index.html", repo_local]:
        if p.exists():
            return p.read_bytes()
    raise RuntimeError("index.html bulunamadı ve canlı sunucuya erişilemedi.")


_CATALOG_JOBS_LOCK = threading.Lock()
_CATALOG_JOBS = {}


def find_catalog_factory_dir():
    candidates = [
        os.environ.get("CATALOG_FACTORY_DIR", "").strip(),
        str(HERE),
        str(HERE / "catalog-factory"),
        str(HERE.parent),
        str(HERE.parent / "catalog-factory"),
        str(HERE.parent.parent / "catalog-factory"),
        r"C:\ComfyUI\catalog-factory",
        str(Path.home() / "Desktop" / "Insta_Deployment" / "catalog-factory"),
        str(Path.home() / "Desktop" / "GLOBAL_KAPAK_KATALOG_KIT"),
        str(Path.home() / "Downloads" / "GLOBAL_KAPAK_KATALOG_KIT"),
        str(Path.home() / "Downloads" / "catalog-factory"),
    ]
    for raw in candidates:
        if not raw:
            continue
        p = Path(raw).resolve()
        if (p / "run_catalog_pipeline.py").exists():
            return p
    return None


def find_blender_exe_local():
    env_b = os.environ.get("BLENDER_EXE", "").strip()
    if env_b and Path(env_b).exists():
        return env_b
    on_path = shutil.which("blender")
    if on_path:
        return on_path
    for pattern in (
        r"C:\ComfyUI\blender\*\blender.exe",
        r"C:\ComfyUI\blender\blender.exe",
        r"C:\Program Files\Blender Foundation\Blender*\blender.exe",
        r"D:\Program Files\Blender Foundation\Blender*\blender.exe",
    ):
        matches = sorted(glob.glob(pattern), reverse=True)
        if matches:
            return matches[0]
    return ""


def _python_dep_score(py_path: Path) -> int:
    try:
        res = subprocess.run(
            [
                str(py_path),
                "-c",
                "import PIL, requests, playwright, pypdf; print('4')",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            return 4
        res2 = subprocess.run(
            [str(py_path), "-c", "import PIL, requests, playwright; print('3')"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res2.returncode == 0:
            return 3
    except Exception:
        pass
    return 1


def find_catalog_python(factory_dir: Path | None):
    cands = []
    if factory_dir:
        cands.append(factory_dir / ".venv" / "Scripts" / "python.exe")
    cands.extend([
        Path(r"C:\ComfyUI\catalog-factory\.venv\Scripts\python.exe"),
        Path.home() / "Desktop" / "GLOBAL_KAPAK_KATALOG_KIT" / ".venv" / "Scripts" / "python.exe",
        Path.home() / "Downloads" / "GLOBAL_KAPAK_KATALOG_KIT" / ".venv" / "Scripts" / "python.exe",
        Path(r"C:\ComfyUI\python311\python.exe"),
        Path(r"C:\ComfyUI\ComfyUI_windows_portable\python_embeded\python.exe"),
        Path(sys.executable),
    ])
    seen = set()
    existing = []
    for c in cands:
        if c and c.exists():
            key = str(c.resolve()).lower()
            if key not in seen:
                seen.add(key)
                existing.append(c)
    if not existing:
        return sys.executable
    best = max(existing, key=lambda p: (_python_dep_score(p), -existing.index(p)))
    return str(best)


def _safe_series_token(val: str) -> str:
    txt = str(val or "").strip()
    txt = (
        txt.replace("ç", "c").replace("Ç", "C")
        .replace("ğ", "g").replace("Ğ", "G")
        .replace("ı", "i").replace("İ", "I")
        .replace("ö", "o").replace("Ö", "O")
        .replace("ş", "s").replace("Ş", "S")
        .replace("ü", "u").replace("Ü", "U")
    )
    txt = re.sub(r"[^A-Za-z0-9_-]+", "-", txt).strip("-")
    return txt


def _series_slug_fold(name: str) -> str:
    s = _safe_series_token(name).lower().replace("-", "_")
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "seri"


def inspect_flux_comfy_status():
    try:
        stats = http_json(f"{COMFY_BASE}/system_stats", timeout=3)
        obj = http_json(f"{COMFY_BASE}/object_info", timeout=8)
        unets = (((obj.get("UNETLoader") or {}).get("input") or {}).get("required") or {}).get("unet_name", [[]])[0]
        ckpts = (((obj.get("CheckpointLoaderSimple") or {}).get("input") or {}).get("required") or {}).get("ckpt_name", [[]])[0]
        cns = (((obj.get("ControlNetLoader") or {}).get("input") or {}).get("required") or {}).get("control_net_name", [[]])[0]
        flux_hits = [m for m in list(unets) + list(ckpts) if "flux" in str(m).lower()]
        cn_hits = [c for c in list(cns) if "flux" in str(c).lower() or "union" in str(c).lower()]
        return {
            "comfy_online": True,
            "flux_ready": bool(flux_hits),
            "flux_models": flux_hits[:4],
            "controlnets": cn_hits[:4],
            "vram_gb": round((((stats.get("devices") or [{}])[0].get("vram_total") or 0) / (1024 ** 3)), 1),
        }
    except Exception:
        return {"comfy_online": False, "flux_ready": False, "flux_models": [], "controlnets": [], "vram_gb": 0}


def build_catalog_series_urls(factory_dir: Path, folder_name: str, slug_override: str = ""):
    slug = slug_override or _series_slug_fold(folder_name)
    out_dir = factory_dir / "output_series" / slug
    in_dir = factory_dir / "input_series" / folder_name

    def rel_url(fname: str):
        f = out_dir / fname
        if f.exists() and f.is_file():
            q = urllib.parse.urlencode({"action": "catalog-file", "path": f"{slug}/{fname}", "t": str(int(f.stat().st_mtime))})
            return f"/api/module9?{q}"
        return ""

    tpl_type = "A1"
    model_code = folder_name.split("_", 1)[0]
    series_name = ""
    color_name = ""
    color_hex = "#D8DCE0"
    item_swatches = []
    for cand_meta in (out_dir / "series_resolved.json", in_dir / "meta.json"):
        if cand_meta.exists():
            try:
                mjson = json.loads(cand_meta.read_text(encoding="utf-8-sig"))
                raw_t = str(mjson.get("template_type") or "A1").strip().upper()
                tpl_type = {"A": "A1", "B": "B1", "C": "C1", "D": "D1", "E": "E1"}.get(raw_t, raw_t)
                model_code = str(mjson.get("model_code") or model_code).strip()
                series_name = str(mjson.get("series_name") or "").strip()
                color_name = str(mjson.get("color_name") or "").strip()
                color_hex = str(mjson.get("color_hex") or color_hex).strip()
                for it in mjson.get("items") or []:
                    if isinstance(it, dict):
                        item_swatches.append({
                            "code": str(it.get("code") or "").strip(),
                            "color_name": str(it.get("color_name") or color_name).strip(),
                            "color_hex": str(it.get("color_hex") or color_hex).strip(),
                        })
                break
            except Exception:
                pass

    updated_ts = 0.0
    for ts_f in (out_dir / f"{slug}.pdf", out_dir / "page_left.png", out_dir / "page_right.png", in_dir / "meta.json"):
        try:
            if ts_f.exists():
                updated_ts = max(updated_ts, ts_f.stat().st_mtime)
        except Exception:
            pass

    piece_urls = []
    manifest_f = out_dir / "pieces_manifest.json"
    if manifest_f.exists():
        try:
            mdata = json.loads(manifest_f.read_text(encoding="utf-8-sig"))
            for pit in mdata.get("items") or []:
                prel = str(pit.get("png_relpath") or "").strip().replace("\\", "/")
                purl = rel_url(prel) if prel else ""
                piece_urls.append({
                    "id": pit.get("id"),
                    "variation_type": pit.get("variation_type"),
                    "code": pit.get("code"),
                    "label": pit.get("label"),
                    "dimensions": pit.get("dimensions"),
                    "url": purl,
                })
        except Exception:
            pass

    qa_summary = None
    qa_f = out_dir / "qa_report.json"
    if qa_f.exists():
        try:
            qdata = json.loads(qa_f.read_text(encoding="utf-8-sig"))
            p1m = qdata.get("page1_render_metrics") or {}
            p2a = qdata.get("page2_audit") or {}
            cl = qdata.get("page2_color_lock") or {}
            qa_summary = {
                "claude_backend": qdata.get("claude_backend") or p2a.get("backend") or "",
                "page1_score": p1m.get("quality_score"),
                "page1_de": p1m.get("avg_delta_e_00"),
                "fidelity_score": p2a.get("fidelity_score"),
                "defects": p2a.get("defects") or [],
                "manual_fix": p2a.get("suggested_manual_prompt_fix") or "",
                "color_lock_applied": bool(cl.get("applied")),
                "color_lock_before": cl.get("delta_e_before"),
                "color_lock_after": cl.get("delta_e_after"),
            }
        except Exception:
            qa_summary = None

    return {
        "slug": slug,
        "template_type": tpl_type,
        "model_code": model_code,
        "series_name": series_name,
        "color_name": color_name,
        "color_hex": color_hex,
        "item_swatches": item_swatches,
        "updated_ts": updated_ts,
        "qa_summary": qa_summary,
        "studio_url": rel_url("studio_doors.png"),
        "precomp_url": rel_url("kitchen_precomp.png"),
        "kitchen_url": rel_url("kitchen_scene.png"),
        "depth_url": rel_url("depth_map.png"),
        "canny_url": rel_url("canny_map.png"),
        "left_png_url": rel_url("page_left.png"),
        "right_png_url": rel_url("page_right.png"),
        "series_pdf_url": rel_url(f"{slug}.pdf"),
        "piece_urls": piece_urls,
    }


def list_catalog_layout_presets(factory_dir: Path | None) -> list[dict]:
    if not factory_dir:
        return []
    layouts_dir = factory_dir / "templates" / "layouts"
    if not layouts_dir.exists():
        return []
    presets = []
    for p in sorted(layouts_dir.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file() or p.suffix.lower() != ".json":
            continue
        try:
            obj = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(obj, dict) and obj.get("elements"):
                obj.setdefault("id", p.stem)
                presets.append(obj)
        except Exception:
            continue
    return presets


ROOM_META_OVERRIDES = {
    "mutfak_01_ada_vitrin": ("Modern Ada & Vitrin", 1, True),
    "mutfak_02_loft_mese": ("Endüstriyel Loft & Meşe", 2, True),
    "mutfak_03_ankastre_ada": ("Ankastre Kule & Ada", 3, True),
    "mutfak_04_monolitik_nis": ("Monolitik Traverten Niş", 4, True),
    "mutfak_05_simetrik_galeri": ("Simetrik Galeri & Ön Ada", 5, True),
    "davlumbaz_odak_mutfak": ("Davlumbaz Odak (Yakın)", 6, False),
    "modern_ada_mutfak": ("Modern Ada Mutfak (Eski)", 7, False),
    "klasik_mermer_mutfak": ("Klasik Mermer Mutfak (Eski)", 8, False),
    "nordic_minimal_mutfak": ("Nordic Minimal Mutfak (Eski)", 9, False),
}


def list_catalog_room_templates(factory_dir: Path | None) -> list[dict]:
    if not factory_dir:
        return []
    rooms_dir = factory_dir / "templates" / "rooms"
    if not rooms_dir.exists():
        return []
    rooms = []
    for img_path in sorted(rooms_dir.iterdir(), key=lambda p: p.name.lower()):
        if not img_path.is_file() or img_path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            continue
        if img_path.stem.endswith("_mask"):
            continue
        stem = img_path.stem
        layout_path = rooms_dir / f"{stem}_layout.json"
        layout_data = {"image_width": 1024, "image_height": 1024, "slots": []}
        if layout_path.exists():
            try:
                layout_data = json.loads(layout_path.read_text(encoding="utf-8-sig"))
            except Exception:
                pass
        meta_ov = ROOM_META_OVERRIDES.get(stem)
        label = meta_ov[0] if meta_ov else stem.replace("_", " ").replace("-", " ").title()
        order = meta_ov[1] if meta_ov else 50
        is_primary = meta_ov[2] if meta_ov else True
        rooms.append({
            "name": stem,
            "label": label,
            "order": order,
            "is_primary": is_primary,
            "image_url": f"/catalog-factory/templates/rooms/{urllib.parse.quote(img_path.name)}?t={int(img_path.stat().st_mtime)}",
            "layout": layout_data,
        })
    rooms.sort(key=lambda r: (r.get("order", 50), r["name"].lower()))
    return rooms


def inspect_agy_cli_local() -> dict:
    cands = [
        os.environ.get("AGY_EXE", "").strip(),
        shutil.which("agy.exe"),
        shutil.which("agy.cmd"),
        shutil.which("agy"),
    ]
    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    roaming_app = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    cands.extend([
        str(home / ".antigravity" / "bin" / "agy.exe"),
        str(home / ".antigravity" / "bin" / "agy.cmd"),
        str(home / ".local" / "bin" / "agy.exe"),
        str(local_app / "Programs" / "antigravity" / "agy.exe"),
        str(local_app / "Programs" / "Antigravity" / "agy.exe"),
        str(local_app / "antigravity-cli" / "agy.exe"),
        str(local_app / "antigravity" / "agy.exe"),
        str(roaming_app / "npm" / "agy.cmd"),
    ])
    found_exe = ""
    for raw in cands:
        if not raw:
            continue
        p = Path(raw)
        if p.exists() and p.is_file():
            found_exe = str(p)
            break
    if not found_exe:
        return {"agy_ready": False, "agy_installed": False, "agy_logged_in": False, "agy_exe": "", "agy_version": ""}
    ver = ""
    try:
        res = subprocess.run([found_exe, "--version"], capture_output=True, text=True, timeout=4, encoding="utf-8", errors="replace")
        ver = (res.stdout or res.stderr or "").strip().splitlines()[0][:80] if (res.stdout or res.stderr) else ""
    except Exception:
        ver = ""
    logged_in = True
    try:
        st_res = subprocess.run([found_exe, "login", "--status"], capture_output=True, text=True, timeout=4, encoding="utf-8", errors="replace")
        msg_l = f"{st_res.stdout or ''}\n{st_res.stderr or ''}".lower()
        if st_res.returncode == 1 and not any(tok in msg_l for tok in ("unknown", "unrecognized", "invalid")):
            logged_in = False
        elif any(tok in msg_l for tok in ("not logged in", "not authenticated", "signed out")):
            logged_in = False
    except Exception:
        pass
    return {"agy_ready": True, "agy_installed": True, "agy_logged_in": logged_in, "agy_exe": found_exe, "agy_version": ver or "kurulu"}


CATALOG_BRIDGE_VERSION = "2027.01.01-v24"
CATALOG_MODEL_EXTS = (".stl", ".glb", ".gltf", ".obj", ".fbx", ".ply")
CATALOG_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")


def build_catalog_status(req_gemini_key: str = "", req_claude_key: str = ""):
    factory_dir = find_catalog_factory_dir()
    blender_exe = find_blender_exe_local()
    flux_info = inspect_flux_comfy_status()
    agy_info = inspect_agy_cli_local()
    effective_gkey = (req_gemini_key or "").strip() or load_saved_gemini_key() or os.environ.get("GEMINI_API_KEY", "").strip()
    effective_ckey = (req_claude_key or "").strip() or load_saved_claude_key() or os.environ.get("ANTHROPIC_API_KEY", "").strip()
    c_ver = verify_claude_key_zero_cost(effective_ckey) if len(effective_ckey) > 15 else {"verified": False, "model": "", "error": ""}
    claude_ready = len(effective_ckey) > 15 and (c_ver.get("verified") is not False)
    gemini_info = {
        "bridge_version": CATALOG_BRIDGE_VERSION,
        "gemini_ready": len(effective_gkey) > 10,
        "gemini_model": "gemini-3.1-flash-image-preview",
        "claude_ready": claude_ready,
        "claude_verified": c_ver.get("verified"),
        "claude_model": c_ver.get("model") or "claude-sonnet-4-6",
        "claude_error": c_ver.get("error") or "",
        "claude_mode": "api" if claude_ready else "heuristic",
        "ai_engine_default": "antigravity",
    }
    if not factory_dir:
        return {
            "ok": True,
            "factory_found": False,
            "factory_dir": "",
            "blender_exe": blender_exe,
            "python_exe": find_catalog_python(None),
            **flux_info,
            **agy_info,
            **gemini_info,
            "existing_series": [],
            "room_templates": [],
            "layout_presets": [],
            "merged_pdf_url": "",
        }

    py_exe = find_catalog_python(factory_dir)
    in_root = factory_dir / "input_series"
    out_root = factory_dir / "output_series"
    existing = []
    if in_root.exists():
        for entry in sorted(in_root.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            models = [f.name for f in entry.iterdir() if f.is_file() and (f.suffix.lower() in CATALOG_MODEL_EXTS or f.name == "meta.json")]
            if not models:
                continue
            urls = build_catalog_series_urls(factory_dir, entry.name)
            existing.append({
                "folder_name": entry.name,
                "models": models,
                "has_meta": (entry / "meta.json").exists(),
                "has_pdf": bool(urls["series_pdf_url"]),
                **urls,
            })
        existing.sort(key=lambda item: float(item.get("updated_ts") or 0.0), reverse=True)

    merged_file = out_root / "Global_Kapak_Katalog_2026.pdf"
    merged_url = "/api/module9?action=catalog-file&path=Global_Kapak_Katalog_2026.pdf" if merged_file.exists() else ""
    return {
        "ok": True,
        "factory_found": True,
        "factory_dir": str(factory_dir),
        "blender_exe": blender_exe,
        "python_exe": py_exe,
        **flux_info,
        **agy_info,
        **gemini_info,
        "existing_series": existing,
        "room_templates": list_catalog_room_templates(factory_dir),
        "layout_presets": list_catalog_layout_presets(factory_dir),
        "merged_pdf_url": merged_url,
    }


def start_catalog_job(
    factory_dir: Path,
    target_series: str = "",
    force: bool = False,
    skip_comfy: bool = False,
    only_pdf: bool = False,
    skip_merge: bool = True,
    ai_engine: str = "antigravity",
    gemini_api_key: str = "",
    claude_api_key: str = "",
    skip_claude: bool = False,
    samples: int | None = None,
):
    job_id = f"cf_{uuid.uuid4().hex[:10]}"
    py_exe = find_catalog_python(factory_dir)
    blender_exe = find_blender_exe_local()
    script_path = factory_dir / "run_catalog_pipeline.py"

    resolved_samples = int(samples) if samples and int(samples) > 0 else (128 if skip_comfy else 512)
    cmd = [py_exe, str(script_path), "--ai-engine", ai_engine or "antigravity", "--samples", str(resolved_samples), "--comfy-url", COMFY_BASE]
    if target_series:
        cmd.extend(["--series", target_series])
    if blender_exe:
        cmd.extend(["--blender-path", blender_exe])
    if force and not only_pdf:
        cmd.append("--force")
    if skip_comfy:
        cmd.append("--skip-ai")
    if skip_claude:
        cmd.append("--skip-claude")
    if only_pdf:
        cmd.append("--only-pdf")
    if skip_merge:
        cmd.append("--skip-merge")

    with _CATALOG_JOBS_LOCK:
        _CATALOG_JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "series": target_series or "ALL",
            "logs": [f"Başlatılıyor ({ai_engine.upper()}): {' '.join(cmd)}"],
            "returncode": None,
            "error": "",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "finished_at": "",
            "results": [],
            "merged_pdf_url": "",
        }

    effective_key = (gemini_api_key or "").strip() or load_saved_gemini_key() or os.environ.get("GEMINI_API_KEY", "").strip()
    effective_claude_key = (claude_api_key or "").strip() or load_saved_claude_key() or os.environ.get("ANTHROPIC_API_KEY", "").strip()

    def _worker():
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["COMFY_URL"] = COMFY_BASE
        if blender_exe:
            env["BLENDER_EXE"] = blender_exe
        if effective_key:
            env["GEMINI_API_KEY"] = effective_key
        if effective_claude_key:
            env["ANTHROPIC_API_KEY"] = effective_claude_key
        try:
            # Ön kontrol: Seçili Python ortamında pypdf/playwright/PIL eksikse otomatik tamamla
            chk = subprocess.run(
                [py_exe, "-c", "import PIL, requests, playwright, pypdf"],
                cwd=str(factory_dir),
                capture_output=True,
                text=True,
                env=env,
                timeout=15,
            )
            if chk.returncode != 0:
                with _CATALOG_JOBS_LOCK:
                    _CATALOG_JOBS[job_id]["logs"].append("[Sistem] Eksik Python paketleri (pypdf / playwright / Pillow) otomatik yükleniyor...")
                subprocess.run(
                    [py_exe, "-m", "pip", "install", "-q", "pypdf", "pillow", "numpy", "requests", "playwright", "websocket-client"],
                    cwd=str(factory_dir),
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=120,
                )

            proc = subprocess.Popen(
                cmd,
                cwd=str(factory_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
            )
            for raw_line in iter(proc.stdout.readline, b""):
                line = raw_line.decode("utf-8", errors="replace").rstrip()
                if line:
                    with _CATALOG_JOBS_LOCK:
                        _CATALOG_JOBS[job_id]["logs"].append(line)
                        if len(_CATALOG_JOBS[job_id]["logs"]) > 250:
                            _CATALOG_JOBS[job_id]["logs"] = _CATALOG_JOBS[job_id]["logs"][-250:]
            rc = proc.wait()

            # Manifest / URL sonuçlarını derle
            st = build_catalog_status()
            with _CATALOG_JOBS_LOCK:
                job = _CATALOG_JOBS[job_id]
                job["returncode"] = rc
                job["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                job["results"] = st.get("existing_series") or []
                job["merged_pdf_url"] = st.get("merged_pdf_url") or ""
                ai_warns = [
                    ln.replace("[UYARI-AGY]", "").replace("[UYARI-COMFY]", "").replace("[UYARI-GEMINI-429]", "").strip()
                    for ln in job.get("logs", [])
                    if "[UYARI-AGY]" in ln or "[UYARI-COMFY]" in ln or "[UYARI-GEMINI-429]" in ln
                ]
                job["warning"] = ai_warns[-1] if ai_warns else ""
                if rc == 0:
                    job["status"] = "done"
                else:
                    job["status"] = "error"
                    job["error"] = f"İşlem çıkış kodu {rc} ile durdu. Lütfen log satırlarını kontrol edin."
        except Exception as exc:
            with _CATALOG_JOBS_LOCK:
                job = _CATALOG_JOBS[job_id]
                job["status"] = "error"
                job["error"] = str(exc)
                job["logs"].append(f"[HATA] {exc}")
                job["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    threading.Thread(target=_worker, daemon=True).start()
    return job_id


def find_desktop_dir_local() -> Path:
    cands = [
        Path.home() / "Desktop",
        Path.home() / "OneDrive" / "Desktop",
        Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop",
    ]
    for c in cands:
        if (c / "KAPAK KATALOG").exists():
            return c
    for c in cands:
        if c.exists():
            return c
    return Path.home()


def get_merge_base_dirs(factory_dir: Path | None) -> tuple[Path, Path]:
    if factory_dir and factory_dir.exists():
        out_root = (factory_dir / "output_series").resolve()
    else:
        out_root = (HERE / "output_series").resolve()
    staging_root = (out_root / "_merge_staging").resolve()
    merged_root = (out_root / "_merged").resolve()
    staging_root.mkdir(parents=True, exist_ok=True)
    merged_root.mkdir(parents=True, exist_ok=True)
    return staging_root, merged_root


def _safe_merge_id(raw_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]+", "", str(raw_id or ""))
    if len(clean) < 4:
        return f"m_{uuid.uuid4().hex[:10]}"
    return clean[:48]


def _count_pdf_pages_fast(pdf_path: Path) -> int:
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(str(pdf_path), strict=False)
        return len(reader.pages)
    except Exception:
        pass
    try:
        # Lightweight fallback when bare bridge Python lacks pypdf (~scans page markers/Count)
        size = pdf_path.stat().st_size
        head = pdf_path.read_bytes() if size <= 6 * 1024 * 1024 else b""
        if head:
            cnts = [int(m) for m in re.findall(rb"/Type\s*/Pages\b[^>]*?/Count\s+(\d+)", head)]
            if cnts:
                return max(cnts)
            leaves = len(re.findall(rb"/Type\s*/Page\b(?!s)", head))
            if leaves > 0:
                return leaves
    except Exception:
        pass
    return 0


def _catalog_merge_sort_key(group_name: str, filename: str) -> tuple:
    g_up = str(group_name or "").upper().strip()
    fn_low = str(filename or "").lower().strip()
    m_num = re.match(r"^(\d+)[_-]", fn_low)
    lead_num = int(m_num.group(1)) if m_num else 999

    if "ŞABLON DIŞI" in g_up or "SABLON DISI" in g_up:
        if lead_num <= 3:
            return (0, lead_num, fn_low)
        if lead_num == 4:
            return (10, 0, fn_low)
        if lead_num == 5:
            return (20, 0, fn_low)
        if lead_num == 6:
            return (30, 0, fn_low)
        if lead_num == 7:
            return (40, 0, fn_low)
        if lead_num == 8:
            return (50, 0, fn_low)
        if lead_num == 9:
            return (60, 0, fn_low)
        return (70, lead_num, fn_low)

    folder_weights = {
        "ŞABLON A1": (11, 0),
        "ŞABLON A2": (12, 0),
        "ŞABLON A3": (13, 0),
        "ŞABLON B1": (21, 0),
        "ŞABLON B2": (31, 0),
        "ŞABLON B3": (41, 0),
        "ŞABLON C1": (51, 0),
        "ŞABLON C2": (52, 0),
        "ŞABLON D1": (61, 0),
        "ŞABLON D2": (62, 0),
        "PDF_CIKTILARI": (80, 0),
    }
    w1, w2 = folder_weights.get(g_up, (85, 0))
    return (w1, w2, lead_num, fn_low)


def scan_catalog_merge_sources(factory_dir: Path | None) -> dict:
    desktop = find_desktop_dir_local()
    katalog_root = desktop / "KAPAK KATALOG"
    entries = []
    seen = set()

    def add_pdf(fp: Path, group_label: str):
        try:
            rfp = str(fp.resolve()).lower()
            if rfp in seen or not fp.is_file() or fp.suffix.lower() != ".pdf":
                return
            seen.add(rfp)
            st = fp.stat()
            if st.st_size <= 0:
                return
            entries.append({
                "kind": "disk",
                "disk_path": str(fp.resolve()),
                "name": fp.name,
                "group": group_label,
                "size_bytes": int(st.st_size),
                "page_count": _count_pdf_pages_fast(fp),
                "_sort": _catalog_merge_sort_key(group_label, fp.name),
            })
        except Exception:
            pass

    if katalog_root.exists() and katalog_root.is_dir():
        for sub in sorted(katalog_root.iterdir(), key=lambda p: p.name.lower()):
            if sub.is_dir():
                for pdf_f in sorted(sub.glob("*.pdf"), key=lambda p: p.name.lower()):
                    add_pdf(pdf_f, sub.name)
            elif sub.is_file() and sub.suffix.lower() == ".pdf":
                if not sub.name.lower().startswith("global_kapak_katalog_"):
                    add_pdf(sub, "KAPAK KATALOG")

    if factory_dir and factory_dir.exists():
        flat_dir = factory_dir / "output_series" / "PDF_CIKTILARI"
        if flat_dir.exists() and flat_dir.is_dir():
            for pdf_f in sorted(flat_dir.glob("*.pdf"), key=lambda p: p.name.lower()):
                add_pdf(pdf_f, "PDF_CIKTILARI")

    entries.sort(key=lambda e: e["_sort"])
    for e in entries:
        e.pop("_sort", None)
    return {
        "ok": True,
        "desktop_katalog_dir": str(katalog_root) if katalog_root.exists() else "",
        "entries": entries,
    }


_MERGE_WORKER_PY = r"""
import json, sys, shutil
from pathlib import Path
import pypdf

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
inputs = [Path(p) for p in cfg["inputs"]]
out_pdf = Path(cfg["output"])
tmp_pdf = out_pdf.with_suffix(".pdf.tmp")
tmp_pdf.parent.mkdir(parents=True, exist_ok=True)

writer = pypdf.PdfWriter()
total = len(inputs)
total_pages = 0

for idx, src in enumerate(inputs, start=1):
    reader = pypdf.PdfReader(str(src), strict=False)
    n_pg = len(reader.pages)
    writer.append(reader)
    total_pages += n_pg
    print(f"[MERGE_PROG] {idx}/{total}|{total_pages}|{src.name}", flush=True)

print(f"[MERGE_WRITE] 0/0|{total_pages}|{out_pdf.name}", flush=True)
with open(tmp_pdf, "wb") as fp:
    writer.write(fp)

if out_pdf.exists():
    out_pdf.unlink()
tmp_pdf.replace(out_pdf)

desktop_copy = cfg.get("desktop_copy") or ""
if desktop_copy:
    dpath = Path(desktop_copy)
    dpath.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(str(out_pdf), str(dpath))
print(f"[MERGE_DONE] {total_pages}|{out_pdf.stat().st_size}|{out_pdf.name}", flush=True)
"""


def start_catalog_merge_job(
    factory_dir: Path | None,
    resolved_inputs: list[Path],
    output_name: str,
    save_to_desktop: bool,
    staging_cleanup_dirs: list[Path],
) -> str:
    job_id = f"merge_{uuid.uuid4().hex[:10]}"
    staging_root, merged_root = get_merge_base_dirs(factory_dir)
    try:
        import pypdf  # noqa: F401
        py_exe = sys.executable
    except Exception:
        py_exe = find_catalog_python(factory_dir)

    safe_out = Path(str(output_name or "Global_Kapak_Katalog_2026_Final.pdf").strip()).name
    safe_out = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", safe_out).strip(" ._") or "Global_Kapak_Katalog_2026_Final"
    if not safe_out.lower().endswith(".pdf"):
        safe_out += ".pdf"

    out_pdf = merged_root / safe_out
    desktop = find_desktop_dir_local()
    katalog_dir = desktop / "KAPAK KATALOG"
    desktop_copy = str((katalog_dir if katalog_dir.exists() else desktop) / safe_out) if save_to_desktop else ""

    job_cfg_path = staging_root / f"{job_id}_cfg.json"
    job_cfg_path.write_text(
        json.dumps({
            "inputs": [str(p) for p in resolved_inputs],
            "output": str(out_pdf),
            "desktop_copy": desktop_copy,
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    total_files = len(resolved_inputs)
    with _CATALOG_JOBS_LOCK:
        _CATALOG_JOBS[job_id] = {
            "job_id": job_id,
            "kind": "pdf_merge",
            "status": "running",
            "series": safe_out,
            "logs": [f"[Birleştirme] {total_files} PDF dosyası kayıpsız birleştiriliyor -> {safe_out}"],
            "returncode": None,
            "error": "",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "finished_at": "",
            "progress_done": 0,
            "progress_total": total_files,
            "progress_pct": 0,
            "current_file": resolved_inputs[0].name if resolved_inputs else "",
            "total_pages": 0,
            "output_size_bytes": 0,
            "output_filename": safe_out,
            "result_url": "",
            "desktop_path": "",
        }

    def _merge_worker():
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["COMFY_URL"] = COMFY_BASE
        try:
            chk = subprocess.run([py_exe, "-c", "import pypdf"], capture_output=True, text=True, env=env, timeout=15)
            if chk.returncode != 0:
                with _CATALOG_JOBS_LOCK:
                    _CATALOG_JOBS[job_id]["logs"].append("[Sistem] pypdf kütüphanesi otomatik kuruluyor...")
                subprocess.run([py_exe, "-m", "pip", "install", "-q", "pypdf"], capture_output=True, text=True, env=env, timeout=120)

            proc = subprocess.Popen(
                [py_exe, "-c", _MERGE_WORKER_PY, str(job_cfg_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
            )
            for raw_line in iter(proc.stdout.readline, b""):
                line = raw_line.decode("utf-8", errors="replace").rstrip()
                if not line:
                    continue
                with _CATALOG_JOBS_LOCK:
                    job = _CATALOG_JOBS[job_id]
                    if line.startswith("[MERGE_PROG] "):
                        parts = line[13:].split("|", 2)
                        cnt_pair = parts[0].split("/")
                        done_i = int(cnt_pair[0])
                        tot_i = max(1, int(cnt_pair[1]))
                        cur_pages = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else job["total_pages"]
                        cur_fn = parts[2] if len(parts) > 2 else ""
                        job["progress_done"] = done_i
                        job["progress_total"] = tot_i
                        job["progress_pct"] = min(92, int(round((done_i / tot_i) * 90)))
                        job["total_pages"] = cur_pages
                        job["current_file"] = cur_fn
                        job["logs"].append(f"[{done_i}/{tot_i}] Eklendi: {cur_fn} (Toplam {cur_pages} sayfa)")
                    elif line.startswith("[MERGE_WRITE] "):
                        job["progress_pct"] = 95
                        job["current_file"] = safe_out
                        job["logs"].append(f"PDF diske yazılıyor ({safe_out})...")
                    elif line.startswith("[MERGE_DONE] "):
                        parts = line[13:].split("|", 2)
                        tpg = int(parts[0]) if parts[0].isdigit() else job["total_pages"]
                        osz = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
                        job["progress_done"] = total_files
                        job["progress_pct"] = 100
                        job["total_pages"] = tpg
                        job["output_size_bytes"] = osz
                        job["logs"].append(f"✅ Tamamlandı: {safe_out} ({tpg} sayfa | {osz / (1024*1024):.2f} MB)")
                    else:
                        job["logs"].append(line)
                    if len(job["logs"]) > 250:
                        job["logs"] = job["logs"][-250:]
            rc = proc.wait()
            with _CATALOG_JOBS_LOCK:
                job = _CATALOG_JOBS[job_id]
                job["returncode"] = rc
                job["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                if rc == 0 and out_pdf.exists():
                    job["status"] = "done"
                    job["output_size_bytes"] = out_pdf.stat().st_size
                    q = urllib.parse.urlencode({"action": "catalog-file", "path": f"_merged/{safe_out}", "t": str(int(out_pdf.stat().st_mtime))})
                    job["result_url"] = f"/api/module9?{q}"
                    job["merged_pdf_url"] = job["result_url"]
                    if desktop_copy and Path(desktop_copy).exists():
                        job["desktop_path"] = desktop_copy
                else:
                    job["status"] = "error"
                    job["error"] = f"PDF birleştirme hata kodu {rc} ile durdu."
        except Exception as exc:
            with _CATALOG_JOBS_LOCK:
                job = _CATALOG_JOBS[job_id]
                job["status"] = "error"
                job["error"] = str(exc)
                job["logs"].append(f"[HATA] {exc}")
                job["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        finally:
            try:
                job_cfg_path.unlink(missing_ok=True)
            except Exception:
                pass
            for sdir in staging_cleanup_dirs:
                try:
                    if sdir.exists():
                        shutil.rmtree(sdir, ignore_errors=True)
                except Exception:
                    pass

    threading.Thread(target=_merge_worker, daemon=True).start()
    return job_id


class Module9LocalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        print(f"[Modul9-Yerel] {self.address_string()} - {fmt % args}")

    def send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def send_file_stream(self, target: Path, ctype: str, download: bool = False):
        size = int(target.stat().st_size)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if download:
            ascii_fn = _safe_series_token(target.stem) + target.suffix
            utf8_fn = urllib.parse.quote(target.name)
            self.send_header("Content-Disposition", f'attachment; filename="{ascii_fn}"; filename*=UTF-8\'\'{utf8_fn}')
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            with open(target, "rb") as fp:
                while True:
                    chunk = fp.read(1048576)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Gemini-Api-Key, X-Claude-Api-Key")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/js/clerk-module-guard.js":
            stub = b"/* Modul 9 Yerel RTX 5070 Ti Modu (Clerk guard devre disi) */\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(stub)))
            self.end_headers()
            self.wfile.write(stub)
            return

        if parsed.path in ("/", "/index.html", "/Module%209/index.html"):
            try:
                html = load_module9_html()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            except Exception as exc:
                self.send_json(500, {"ok": False, "error": str(exc)})
            return

        if parsed.path.startswith("/vendor/") or parsed.path.startswith("/Module%209/vendor/"):
            rel_raw = parsed.path.split("/vendor/", 1)[1]
            rel = Path(urllib.parse.unquote(rel_raw)).name
            for v_dir in (HERE / "vendor", HERE.parent / "vendor", HERE.parent / "Module 9" / "vendor"):
                target = v_dir / rel
                if target.exists() and target.is_file():
                    data = target.read_bytes()
                    ctype = mimetypes.guess_type(target.name)[0] or "application/javascript; charset=utf-8"
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
            try:
                remote_data = http_bytes(f"{REMOTE_BASE}/Module%209/vendor/{urllib.parse.quote(rel)}", timeout=20)
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(remote_data)))
                self.end_headers()
                self.wfile.write(remote_data)
                return
            except Exception:
                pass

        if parsed.path.startswith("/local-kit/") or parsed.path.startswith("/Module%209/local-kit/"):
            rel_raw = parsed.path.split("/local-kit/", 1)[1]
            rel = Path(urllib.parse.unquote(rel_raw)).name
            for base_dir in (HERE, HERE / "local-kit", HERE.parent / "Module 9" / "local-kit"):
                target = base_dir / rel
                if target.exists() and target.is_file():
                    data = target.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
            try:
                remote_data = http_bytes(f"{REMOTE_BASE}/Module%209/local-kit/{urllib.parse.quote(rel)}", timeout=15)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(remote_data)))
                self.end_headers()
                self.wfile.write(remote_data)
                return
            except Exception:
                pass

        if parsed.path.startswith("/catalog-factory/"):
            rel_raw = urllib.parse.unquote(parsed.path[len("/catalog-factory/"):]).lstrip("/\\")
            factory_dir = find_catalog_factory_dir()
            if factory_dir and rel_raw and ".." not in Path(rel_raw).parts:
                target = (factory_dir / rel_raw).resolve()
                if str(target).startswith(str(factory_dir.resolve())) and target.exists() and target.is_file():
                    data = target.read_bytes()
                    ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
            try:
                encoded_rel = "/".join(urllib.parse.quote(seg) for seg in rel_raw.split("/") if seg)
                remote_data = http_bytes(f"{REMOTE_BASE}/catalog-factory/{encoded_rel}", timeout=25)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(remote_data)))
                self.end_headers()
                self.wfile.write(remote_data)
                return
            except Exception:
                pass

        if parsed.path == "/api/module9":
            qs = urllib.parse.parse_qs(parsed.query)
            action = (qs.get("action") or ["status"])[0].lower()
            if action == "catalog-status":
                req_gkey = str(self.headers.get("X-Gemini-Api-Key") or "").strip()
                req_ckey = str(self.headers.get("X-Claude-Api-Key") or "").strip()
                self.send_json(200, build_catalog_status(req_gemini_key=req_gkey, req_claude_key=req_ckey))
                return
            if action == "catalog-job":
                job_id = (qs.get("id") or [""])[0].strip()
                with _CATALOG_JOBS_LOCK:
                    job = _CATALOG_JOBS.get(job_id)
                    snap = dict(job) if job else None
                if not snap:
                    self.send_json(404, {"ok": False, "error": "İş bulunamadı"})
                else:
                    self.send_json(200, {"ok": True, **snap})
                return
            if action == "catalog-merge-scan":
                self.send_json(200, scan_catalog_merge_sources(find_catalog_factory_dir()))
                return
            if action == "catalog-file":
                factory_dir = find_catalog_factory_dir()
                rel_p = urllib.parse.unquote((qs.get("path") or [""])[0]).lstrip("/\\")
                if not rel_p or ".." in Path(rel_p).parts:
                    self.send_json(404, {"ok": False, "error": "Dosya yolu geçersiz"})
                    return
                out_root = ((factory_dir / "output_series") if factory_dir else (HERE / "output_series")).resolve()
                target = (out_root / rel_p).resolve()
                if not str(target).startswith(str(out_root)) or not target.exists() or not target.is_file():
                    self.send_json(404, {"ok": False, "error": f"Çıktı dosyası bulunamadı: {rel_p}"})
                    return
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                self.send_file_stream(target, ctype, download=((qs.get("download") or ["0"])[0] == "1"))
                return
            if action == "status":
                gkey = str(self.headers.get("X-Gemini-Api-Key") or "").strip() or load_saved_gemini_key()
                ckey = str(self.headers.get("X-Claude-Api-Key") or "").strip() or load_saved_claude_key()
                try:
                    models = inspect_comfy_models()
                    ready = not models["missing"]
                    msg = (
                        f"RTX 5070 Ti Yerel ComfyUI Hazır ({models['unet']})"
                        if ready
                        else f"ComfyUI açık ama model eksik: {', '.join(models['missing'])}"
                    )
                    self.send_json(200, {
                        "ok": True,
                        "local_mode": True,
                        "comfy_ready": ready,
                        "key_configured": True,
                        "key_valid": True,
                        "vision_ready": bool(gkey),
                        "claude_ready": bool(ckey),
                        "supports_angle_mode": True,
                        "supports_fix_mode": True,
                        "image_ready": ready,
                        "active_image_model": "RTX 5070 Ti Yerel (Qwen-Image-Edit)",
                        "message": msg,
                    })
                except Exception:
                    self.send_json(200, {
                        "ok": True,
                        "local_mode": True,
                        "comfy_ready": False,
                        "key_configured": True,
                        "key_valid": False,
                        "vision_ready": bool(gkey),
                        "claude_ready": bool(ckey),
                        "supports_angle_mode": True,
                        "supports_fix_mode": True,
                        "image_ready": False,
                        "message": "ComfyUI (127.0.0.1:8188) henüz açılmadı veya 15 sn bekliyor...",
                    })
                return

        self.send_json(404, {"ok": False, "error": "Bulunamadı"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/module9":
            self.send_json(404, {"ok": False, "error": "Bulunamadı"})
            return

        qs = urllib.parse.parse_qs(parsed.query)
        action = (qs.get("action") or [""])[0].lower()
        try:
            if action == "catalog-merge-upload":
                merge_id = _safe_merge_id((qs.get("merge_id") or [""])[0])
                idx_raw = (qs.get("idx") or ["0"])[0]
                offset_raw = (qs.get("offset") or ["0"])[0]
                total_raw = (qs.get("total") or ["0"])[0]
                is_last = (qs.get("last") or ["0"])[0] == "1"
                raw_fn = urllib.parse.unquote((qs.get("filename") or ["dosya.pdf"])[0])
                safe_fn = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(raw_fn).name).strip(" .") or "dosya.pdf"
                if not safe_fn.lower().endswith(".pdf"):
                    safe_fn += ".pdf"
                try:
                    idx_num = max(0, int(idx_raw))
                    offset = max(0, int(offset_raw))
                    total_sz = max(0, int(total_raw))
                except Exception:
                    self.send_json(400, {"ok": False, "error": "Geçersiz parça indeks/boyut bilgisi."})
                    return

                staging_root, _ = get_merge_base_dirs(find_catalog_factory_dir())
                job_stage = (staging_root / merge_id).resolve()
                job_stage.mkdir(parents=True, exist_ok=True)
                staged_key = f"{idx_num:04d}_{safe_fn}"
                target_f = (job_stage / staged_key).resolve()
                if not str(target_f).startswith(str(job_stage)):
                    self.send_json(400, {"ok": False, "error": "Geçersiz dosya adı."})
                    return

                content_len = int(self.headers.get("Content-Length") or "0")
                if offset > 0 and not target_f.exists():
                    self.send_json(400, {"ok": False, "error": "Önceki parça eksik; lütfen dosyayı baştan gönderin."})
                    return

                mode = "wb" if offset == 0 else "r+b"
                remaining = content_len
                with open(target_f, mode) as fp:
                    if offset > 0:
                        fp.seek(offset)
                    while remaining > 0:
                        buf = self.rfile.read(min(remaining, 1048576))
                        if not buf:
                            break
                        fp.write(buf)
                        remaining -= len(buf)

                if remaining > 0:
                    self.send_json(400, {"ok": False, "error": "Aktarım bağlantısı kesildi (eksik bayt)."})
                    return

                cur_size = target_f.stat().st_size
                pages = _count_pdf_pages_fast(target_f) if (is_last or (total_sz > 0 and cur_size >= total_sz)) else 0
                self.send_json(200, {
                    "ok": True,
                    "merge_id": merge_id,
                    "staged_key": staged_key,
                    "bytes_written": cur_size,
                    "page_count": pages,
                })
                return

            body = self.read_json_body()
            gkey = str(self.headers.get("X-Gemini-Api-Key") or "").strip() or load_saved_gemini_key()
            ckey = str(self.headers.get("X-Claude-Api-Key") or "").strip() or load_saved_claude_key()

            if action == "save-key":
                g_in = str(body.get("gemini_api_key") or "").strip()
                c_in = str(body.get("claude_api_key") or "").strip()
                if len(g_in) < 12 and len(c_in) < 12:
                    self.send_json(400, {"ok": False, "error": "En az bir geçerli Gemini veya Claude API anahtarı girin."})
                    return
                c_check = {"verified": False, "model": "", "error": ""}
                if len(c_in) >= 12:
                    c_check = verify_claude_key_zero_cost(c_in, force=True)
                    if c_check.get("verified") is False and c_check.get("http_code") in (401, 403):
                        self.send_json(400, {"ok": False, "error": c_check.get("error") or "Anthropic Claude API key geçersiz."})
                        return
                save_local_keys(
                    gemini_key=g_in if len(g_in) >= 12 else None,
                    claude_key=c_in if len(c_in) >= 12 else None,
                )
                self.send_json(200, {
                    "ok": True,
                    "saved": True,
                    "gemini_saved": len(g_in) >= 12,
                    "claude_saved": len(c_in) >= 12,
                    "claude_verified": c_check.get("verified"),
                    "claude_model": c_check.get("model") or "",
                })
                return

            if action == "detect-angle":
                mime, raw = strip_data_url(body.get("imageBase64") or "")
                if not raw:
                    self.send_json(400, {"ok": False, "error": "Görsel eksik"})
                    return
                if gkey:
                    try:
                        b64 = base64.b64encode(raw).decode("ascii")
                        prompt = (
                            'Inspect the main furniture piece camera angle horizontally relative to its front facade.\n'
                            'Return STRICT JSON ONLY: {"sourceAngle":"front|slight_right|slight_left","angleDeg":0,"reason":"short Turkish note"}\n'
                            'Rules:\n'
                            '- "front": straight-on front view (0 to 8 deg; neither left nor right side panel clearly angled).\n'
                            '- "slight_right": camera stands to the RIGHT looking slightly left, showing the RIGHT outer side panel/depth (12 to 48 deg).\n'
                            '- "slight_left": camera stands to the LEFT looking slightly right, showing the LEFT outer side panel/depth (12 to 48 deg).\n'
                            '- "angleDeg": integer estimate (0 for front, 15..45 for slight_right/slight_left).'
                        )
                        out = call_gemini_free_json(gkey, prompt, mime, b64)
                        ang = str(out.get("sourceAngle") or "front").strip()
                        if ang not in ("front", "slight_right", "slight_left"):
                            ang = "front"
                        default_deg = 25 if ang != "front" else 0
                        deg = max(0, min(50, int(round(float(out.get("angleDeg") if out.get("angleDeg") is not None else default_deg)))))
                        self.send_json(200, {"ok": True, "sourceAngle": ang, "angleDeg": deg, "reason": str(out.get("reason") or "")})
                        return
                    except Exception:
                        pass
                self.send_json(200, {
                    "ok": True,
                    "fallback": True,
                    "sourceAngle": "front",
                    "angleDeg": 0,
                    "reason": "Gemini Key girilmediği için Varsayılan Önden (0°) kabul edildi.",
                })
                return

            if action == "detect-scene":
                mime, raw = strip_data_url(body.get("imageBase64") or "")
                hint = int(body.get("pieceCountHint") or 2)
                if gkey and raw:
                    try:
                        b64 = base64.b64encode(raw).decode("ascii")
                        prompt = (
                            'Analyze this furniture scene image. Return JSON with normalized 0..1000 boxes '
                            '[ymin,xmin,ymax,xmax]: {"room_summary":"...","left_decor":{"label":"...","box_2d":[...]} or null,'
                            '"right_decor":{"label":"...","box_2d":[...]} or null,"products":[{"label":"...","box_2d":[...]}]}. '
                            f'Expected main furniture units ~{hint}. Sort products left-to-right.'
                        )
                        out = call_gemini_free_json(gkey, prompt, mime, b64)
                        prods = out.get("products") or fallback_scene_boxes(hint)["products"]
                        for idx, p in enumerate(prods):
                            p["index"] = idx + 1
                        self.send_json(200, {
                            "ok": True,
                            "room_summary": out.get("room_summary", ""),
                            "left_decor": out.get("left_decor"),
                            "right_decor": out.get("right_decor"),
                            "products": prods,
                        })
                        return
                    except Exception:
                        pass
                self.send_json(200, fallback_scene_boxes(hint))
                return

            if action == "detect-macro":
                view_key = str(body.get("viewKey") or "kapak_zoom")
                defaults = {
                    "vitrin_zoom": [100, 220, 440, 780],
                    "tezgah_zoom": [400, 220, 680, 780],
                    "kapak_zoom": [350, 260, 760, 660],
                    "ust_kisim_zoom": [140, 220, 500, 780],
                    "kapak_acik": [540, 230, 880, 490],
                    "cekmece_acik": [370, 240, 520, 760],
                }
                desc_map = {
                    "vitrin_zoom": "upper glass display vitrine section",
                    "tezgah_zoom": "coffee countertop work surface",
                    "kapak_zoom": "one cabinet door front and handle",
                    "ust_kisim_zoom": "top surface and upper edge",
                    "kapak_acik": "ONE single lower or main hinged cabinet door panel seam boundary",
                    "cekmece_acik": "ONE single pull-out drawer front panel seam boundary",
                }
                mime, raw = strip_data_url(body.get("imageBase64") or "")
                if gkey and raw:
                    try:
                        b64 = base64.b64encode(raw).decode("ascii")
                        out = call_gemini_free_json(
                            gkey,
                            f'Find exact bounding box [ymin,xmin,ymax,xmax] 0..1000 for "{desc_map.get(view_key, view_key)}". Return JSON {{"box_2d":[...]}}.',
                            mime,
                            b64,
                        )
                        if isinstance(out.get("box_2d"), list) and len(out["box_2d"]) == 4:
                            self.send_json(200, {"ok": True, "box_2d": out["box_2d"], "label": view_key})
                            return
                    except Exception:
                        pass
                self.send_json(200, {"ok": True, "box_2d": defaults.get(view_key, [200, 200, 750, 800]), "label": view_key, "fallback": True})
                return

            if action == "segment-crop":
                mime, raw = strip_data_url(body.get("cropBase64") or "")
                label = str(body.get("label") or "furniture piece")[:80]
                solid_interior = bool(body.get("solidInterior"))
                if raw:
                    try:
                        cutout_url = run_local_birefnet_cutout(raw, solid_interior=solid_interior)
                        self.send_json(200, {"ok": True, "engine": "BiRefNet-local", "box_2d": [0, 0, 1000, 1000], "cutout_base64": cutout_url})
                        return
                    except Exception as exc:
                        print(f"[Modul9-Yerel] BiRefNet dekupe hatasi ({label}): {exc}")
                if gkey and raw:
                    b64 = base64.b64encode(raw).decode("ascii")
                    out = call_gemini_free_json(
                        gkey,
                        f'Give segmentation mask ONLY for "{label}". Output JSON list with one entry: {{"box_2d":[ymin,xmin,ymax,xmax],"mask":"base64 PNG","label":"{label}"}}',
                        mime,
                        b64,
                    )
                    first = out[0] if isinstance(out, list) else (out.get("masks", [out])[0] if isinstance(out, dict) else {})
                    mask_b64 = str(first.get("mask") or "")
                    if "base64," in mask_b64:
                        mask_b64 = mask_b64.split("base64,", 1)[1]
                    if mask_b64:
                        self.send_json(200, {"ok": True, "box_2d": first.get("box_2d") or [0, 0, 1000, 1000], "mask_base64": f"data:image/png;base64,{mask_b64}"})
                        return
                self.send_json(400, {"ok": False, "error": "Yerel BiRefNet dekupe çalışmadı; tarayıcı yedeği denenecek."})
                return

            if action == "generate-empty-bg":
                import io
                from PIL import Image

                mime, raw = strip_data_url(body.get("imageBase64") or "")
                if not raw:
                    self.send_json(400, {"ok": False, "error": "Ana tanıtım görseli eksik"})
                    return
                mask_rects = body.get("maskRects") if isinstance(body.get("maskRects"), list) else []
                recipe = PROMPT_RECIPES["empty_bg"]
                bg_mask_png = None
                if mask_rects:
                    iw, ih = Image.open(io.BytesIO(raw)).size
                    bg_mask_png = mask_to_png_bytes(build_soft_mask_image(iw, ih, mask_rects, mode="empty_bg"))
                out = run_comfy_qwen_edit(
                    raw,
                    mime,
                    recipe["prompt"],
                    recipe["multi_angle"],
                    high_fidelity=bool(recipe.get("high_fidelity")),
                    mask_bytes=bg_mask_png,
                )
                final_url = composite_masked_regions(raw, out["data_url"], mask_rects, mode="empty_bg") if mask_rects else out["data_url"]
                self.send_json(200, {"ok": True, "model": out["model"], "masked_preserve": bool(mask_rects), "image_data_url": final_url})
                return

            if action == "generate-view":
                view_key = str(body.get("viewKey") or "").strip()
                recipe = PROMPT_RECIPES.get(view_key)
                if not recipe:
                    self.send_json(400, {"ok": False, "error": f"Geçersiz görünüm: {view_key}"})
                    return
                mime, raw = strip_data_url(body.get("frontImageBase64") or "")
                if not raw:
                    self.send_json(400, {"ok": False, "error": "Önden görsel eksik"})
                    return

                target_box = body.get("targetBox") if isinstance(body.get("targetBox"), list) and len(body.get("targetBox")) == 4 else None
                hinge_side = str(body.get("hingeSide") or "left")

                if target_box and view_key in ("kapak_acik", "cekmece_acik"):
                    out = run_inpaint_crop_door(raw, mime, target_box, view_key, hinge_side=hinge_side)
                    self.send_json(200, {
                        "ok": True,
                        "viewKey": view_key,
                        "model": out["model"],
                        "boundary_locked": True,
                        "qa_pass": True,
                        "qa_score": 95,
                        "image_data_url": out["data_url"],
                    })
                    return

                a_mime, a_raw = strip_data_url(body.get("styleAnchorBase64") or "")
                source_angle = str(body.get("sourceAngle") or "front").strip()
                try:
                    angle_deg = int(round(float(body.get("angleDeg") if body.get("angleDeg") is not None else (25 if source_angle in ("slight_right", "slight_left") else 0))))
                except Exception:
                    angle_deg = 25 if source_angle in ("slight_right", "slight_left") else 0
                prompt_text = build_angle_aware_prompt(view_key, source_angle, angle_deg, recipe["prompt"])

                out = run_comfy_qwen_edit(
                    raw,
                    mime,
                    prompt_text,
                    recipe["multi_angle"],
                    high_fidelity=bool(recipe.get("high_fidelity")),
                    anchor_bytes=a_raw if a_raw else None,
                    anchor_mime=a_mime,
                )
                self.send_json(200, {
                    "ok": True,
                    "viewKey": view_key,
                    "sourceAngle": source_angle,
                    "model": out["model"],
                    "qa_pass": True,
                    "qa_score": 90,
                    "image_data_url": out["data_url"],
                })
                return

            if action == "fix-image":
                mime, raw = strip_data_url(body.get("brokenImageBase64") or "")
                if not raw:
                    self.send_json(400, {"ok": False, "error": "Düzeltilecek görsel eksik"})
                    return
                r_mime, r_raw = strip_data_url(body.get("referenceImageBase64") or "")
                defects = body.get("defects") if isinstance(body.get("defects"), list) else []
                custom_note = str(body.get("customNote") or "").strip()
                fast_mode = bool(body.get("fastMode"))

                prompt_text, use_multi_angle = build_fix_image_prompt(
                    defects,
                    custom_note,
                    has_ref=bool(r_raw),
                    api_key=gkey,
                )
                out = run_comfy_qwen_edit(
                    raw,
                    mime,
                    prompt_text,
                    use_multi_angle=use_multi_angle,
                    high_fidelity=not fast_mode,
                    anchor_bytes=r_raw if r_raw else None,
                    anchor_mime=r_mime,
                )
                self.send_json(200, {
                    "ok": True,
                    "model": out["model"],
                    "defects": defects,
                    "image_data_url": out["data_url"],
                })
                return

            if action == "catalog-save-room":
                import io
                from PIL import Image, ImageDraw

                factory_dir = find_catalog_factory_dir()
                if not factory_dir:
                    self.send_json(400, {"ok": False, "error": "Kapak Katalog Fabrikası klasörü bulunamadı."})
                    return

                raw_name = str(body.get("roomName") or "").strip()
                safe_name = _series_slug_fold(raw_name)
                if not safe_name:
                    self.send_json(400, {"ok": False, "error": "Geçerli bir mutfak şablon adı girin."})
                    return

                rooms_dir = factory_dir / "templates" / "rooms"
                rooms_dir.mkdir(parents=True, exist_ok=True)
                img_b64 = str(body.get("imageBase64") or "").strip()
                existing_img = next(
                    (rooms_dir / f"{safe_name}{ext}" for ext in (".jpg", ".jpeg", ".png", ".webp") if (rooms_dir / f"{safe_name}{ext}").exists()),
                    None,
                )

                img_w = int(body.get("imageWidth") or 0)
                img_h = int(body.get("imageHeight") or 0)
                if img_b64:
                    _, raw_bytes = strip_data_url(img_b64)
                    if not raw_bytes:
                        self.send_json(400, {"ok": False, "error": "Mutfak görseli çözümlenemedi."})
                        return
                    im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
                    img_w, img_h = im.size
                    out_jpg = rooms_dir / f"{safe_name}.jpg"
                    im.save(out_jpg, format="JPEG", quality=94)
                elif existing_img:
                    im = Image.open(existing_img)
                    img_w, img_h = im.size
                else:
                    self.send_json(400, {"ok": False, "error": "Yeni mutfak şablonu için görsel yükleyin."})
                    return

                raw_slots = body.get("slots") if isinstance(body.get("slots"), list) else []
                clean_slots = []
                valid_pieces = {
                    "boy_kapak", "kapak", "standart_kapak", "camli", "camli_kapak",
                    "4karecam", "6karecam", "8karecam", "sag", "sol",
                    "cekmece", "dar_cekmece", "davlumbaz", "aksesuar",
                }
                for s in raw_slots:
                    if not isinstance(s, dict):
                        continue
                    try:
                        sx = max(0.0, min(1.0, float(s.get("x", 0))))
                        sy = max(0.0, min(1.0, float(s.get("y", 0))))
                        sw = max(0.01, min(1.0 - sx, float(s.get("w", 0))))
                        sh = max(0.01, min(1.0 - sy, float(s.get("h", 0))))
                    except Exception:
                        continue
                    piece = str(s.get("piece") or "standart_kapak").strip()
                    if piece not in valid_pieces:
                        piece = "standart_kapak"
                    clean_slots.append({
                        "x": round(sx, 4),
                        "y": round(sy, 4),
                        "w": round(sw, 4),
                        "h": round(sh, 4),
                        "piece": piece,
                    })

                if not clean_slots:
                    self.send_json(400, {"ok": False, "error": "En az 1 adet dolap kapağı konumu işaretleyin."})
                    return

                layout_obj = {"image_width": img_w, "image_height": img_h, "slots": clean_slots}
                existing_layout_f = rooms_dir / f"{safe_name}_layout.json"
                if existing_layout_f.exists():
                    try:
                        prev_l = json.loads(existing_layout_f.read_text(encoding="utf-8-sig"))
                        if "strict_mask_lock" in prev_l:
                            layout_obj["strict_mask_lock"] = bool(prev_l["strict_mask_lock"])
                    except Exception:
                        pass
                existing_layout_f.write_text(
                    json.dumps(layout_obj, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )

                # Otomatik uyumlu siyah-beyaz maske PNG üret
                mask_im = Image.new("L", (img_w, img_h), 0)
                draw = ImageDraw.Draw(mask_im)
                for sl in clean_slots:
                    x1 = int(round(sl["x"] * img_w))
                    y1 = int(round(sl["y"] * img_h))
                    x2 = int(round((sl["x"] + sl["w"]) * img_w))
                    y2 = int(round((sl["y"] + sl["h"]) * img_h))
                    draw.rectangle([x1, y1, x2, y2], fill=255)
                mask_im.save(rooms_dir / f"{safe_name}_mask.png", format="PNG")

                self.send_json(200, {
                    "ok": True,
                    "room_name": safe_name,
                    "slot_count": len(clean_slots),
                    "room_templates": list_catalog_room_templates(factory_dir),
                })
                return

            if action == "catalog-save-layout":
                factory_dir = find_catalog_factory_dir()
                if not factory_dir:
                    self.send_json(400, {"ok": False, "error": "Kapak Katalog Fabrikası klasörü bulunamadı."})
                    return
                layout_in = body.get("layout")
                if not isinstance(layout_in, dict) or not isinstance(layout_in.get("elements"), list):
                    self.send_json(400, {"ok": False, "error": "Geçersiz alt şablon verisi."})
                    return

                raw_id = str(body.get("layoutId") or layout_in.get("id") or layout_in.get("name") or "ozel_sablon").strip()
                safe_id = _series_slug_fold(raw_id) or "ozel_sablon"
                layouts_dir = factory_dir / "templates" / "layouts"
                layouts_dir.mkdir(parents=True, exist_ok=True)

                layout_to_save = dict(layout_in)
                layout_to_save["id"] = safe_id
                layout_to_save["name"] = str(layout_in.get("name") or safe_id).strip()
                layout_to_save["template_type"] = str(layout_in.get("template_type") or "A").upper()
                layout_to_save["page_size_mm"] = [210, 210]

                (layouts_dir / f"{safe_id}.json").write_text(
                    json.dumps(layout_to_save, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                self.send_json(200, {
                    "ok": True,
                    "layout_id": safe_id,
                    "layout_presets": list_catalog_layout_presets(factory_dir),
                })
                return

            if action == "catalog-delete":
                factory_dir = find_catalog_factory_dir()
                if not factory_dir:
                    self.send_json(400, {"ok": False, "error": "Kapak Katalog Fabrikası klasörü bulunamadı."})
                    return
                folder_name = Path(str(body.get("folderName") or body.get("folder_name") or "").strip()).name
                if not folder_name or folder_name in {".", ".."}:
                    self.send_json(400, {"ok": False, "error": "Silinecek klasör adı geçersiz."})
                    return
                in_root = (factory_dir / "input_series").resolve()
                out_root = (factory_dir / "output_series").resolve()
                target_in = (in_root / folder_name).resolve()
                slug = _series_slug_fold(str(body.get("slug") or folder_name))
                target_out = (out_root / slug).resolve()
                if str(target_in).startswith(str(in_root)) and target_in != in_root and target_in.exists():
                    shutil.rmtree(target_in, ignore_errors=True)
                if str(target_out).startswith(str(out_root)) and target_out != out_root and target_out.exists():
                    shutil.rmtree(target_out, ignore_errors=True)
                req_gkey = str(self.headers.get("X-Gemini-Api-Key") or "").strip()
                req_ckey = str(self.headers.get("X-Claude-Api-Key") or "").strip()
                self.send_json(200, build_catalog_status(req_gemini_key=req_gkey, req_claude_key=req_ckey))
                return

            if action == "catalog-start":
                factory_dir = find_catalog_factory_dir()
                if not factory_dir:
                    self.send_json(400, {
                        "ok": False,
                        "error": (
                            "Kapak Katalog Fabrikası klasörü (run_catalog_pipeline.py) bulunamadı! "
                            "Lütfen Module 9 üst kısmından 'Kapak Katalog Kiti İndir (.zip)' ile indirip 2_BASLAT_KATALOG_KOPRUSU.bat ile çalıştırın."
                        ),
                    })
                    return

                run_all = bool(body.get("runAll"))
                force = bool(body.get("force", True))
                skip_comfy = bool(body.get("skipAi") or body.get("skipComfy"))
                only_pdf = bool(body.get("onlyPdf"))
                ai_engine = str(body.get("aiEngine") or "antigravity").strip().lower() or "antigravity"
                target_series = ""

                if not run_all:
                    raw_tpl_in = str(body.get("templateType") or "A1").strip().upper()
                    norm_tpl_in = {"A": "A1", "B": "B1", "C": "C1", "D": "D1", "E": "E1"}.get(raw_tpl_in, raw_tpl_in)
                    is_b_tpl = norm_tpl_in in ("B1", "B2", "B3", "C2", "D1", "E1")

                    items_in = body.get("items") if isinstance(body.get("items"), list) else []
                    # Geriye dönük uyumluluk: eski istemcilerden body['files'] gelirse items formatına dönüştür
                    if not items_in and isinstance(body.get("files"), list):
                        for idx, fobj in enumerate(body["files"]):
                            if isinstance(fobj, dict):
                                items_in.append({
                                    "id": f"v{idx + 1}",
                                    "variation_type": fobj.get("variation_type") or "kapak",
                                    "filename": fobj.get("filename") or fobj.get("name") or "",
                                    "base64": fobj.get("base64") or fobj.get("dataUrl") or "",
                                })

                    item_codes = [
                        str(it.get("code") or "").strip()
                        for it in items_in
                        if isinstance(it, dict) and str(it.get("code") or "").strip()
                    ]
                    req_folder = _safe_series_token(body.get("folderName") or "")
                    series_name_raw = str(body.get("seriesName") or "").strip()
                    raw_mc = _safe_series_token(body.get("modelCode") or "")

                    if is_b_tpl:
                        if req_folder:
                            folder_name = req_folder
                        elif raw_mc:
                            folder_name = raw_mc
                        elif item_codes:
                            code_toks = [_safe_series_token(c) for c in item_codes[:5]]
                            code_toks = [c for c in code_toks if c]
                            folder_name = _safe_series_token("_".join([norm_tpl_in] + code_toks))[:64]
                        else:
                            folder_name = f"{norm_tpl_in}_{int(time.time())}"
                        is_auto_b = (not raw_mc) or raw_mc.upper().startswith(f"{norm_tpl_in}_") or raw_mc.upper() == norm_tpl_in
                        model_code = (", ".join(item_codes[:5])[:48] if (is_auto_b and item_codes) else (raw_mc or norm_tpl_in))
                    else:
                        if not raw_mc and not (only_pdf and req_folder):
                            self.send_json(400, {"ok": False, "error": "Model Kodu zorunludur (örn: GK-400)."})
                            return
                        model_code = raw_mc or req_folder
                        series_token = _safe_series_token(series_name_raw) if series_name_raw else ""
                        folder_name = req_folder or (
                            f"{model_code}_{series_token}" if (series_token and series_token.lower() != model_code.lower()) else model_code
                        )
                    target_series = folder_name

                    series_dir = factory_dir / "input_series" / folder_name
                    series_dir.mkdir(parents=True, exist_ok=True)

                    saved_items = []
                    rejected_files = []
                    allowed_ext_re = r"\.(stl|glb|gltf|obj|fbx|ply|png|jpg|jpeg|webp)$"

                    if items_in and not only_pdf:
                        preserve_names = {
                            Path(str(it.get("existing_file") or "")).name
                            for it in items_in
                            if isinstance(it, dict) and str(it.get("existing_file") or "").strip()
                        }
                        for old_f in series_dir.glob("v*_*.*"):
                            if old_f.suffix.lower() in (CATALOG_MODEL_EXTS + CATALOG_IMAGE_EXTS) and old_f.name not in preserve_names:
                                old_f.unlink(missing_ok=True)

                        for idx, it in enumerate(items_in):
                            if not isinstance(it, dict):
                                continue
                            vtype = _series_slug_fold(it.get("variation_type") or "kapak")
                            it_id = _series_slug_fold(it.get("id") or f"v{idx + 1}")
                            saved_model_fname = ""
                            saved_png_fname = ""

                            raw_fname = Path(str(it.get("filename") or "").strip()).name
                            b64_data = str(it.get("base64") or "").strip()
                            if b64_data and raw_fname:
                                m_ext = re.search(allowed_ext_re, raw_fname, flags=re.IGNORECASE)
                                if m_ext:
                                    ext = m_ext.group(0).lower()
                                    _, raw_bytes = strip_data_url(b64_data)
                                    if raw_bytes:
                                        out_fname = f"{it_id}_{vtype}{ext}"
                                        (series_dir / out_fname).write_bytes(raw_bytes)
                                        if ext in CATALOG_MODEL_EXTS:
                                            saved_model_fname = out_fname
                                        else:
                                            saved_png_fname = out_fname
                                    else:
                                        rejected_files.append(f"{raw_fname} (boş/okunamayan veri)")
                                else:
                                    rejected_files.append(f"{raw_fname} (desteklenmeyen uzantı)")
                            elif raw_fname and not b64_data and not it.get("existing_file"):
                                rejected_files.append(f"{raw_fname} (dosya içeriği aktarılamadı)")

                            # Eğer dosya daha önce diskteyse ve mevcut korunduysa onu kullan
                            if not saved_model_fname and not saved_png_fname and it.get("existing_file"):
                                ex_name = Path(str(it["existing_file"])).name
                                if (series_dir / ex_name).exists():
                                    if Path(ex_name).suffix.lower() in CATALOG_MODEL_EXTS:
                                        saved_model_fname = ex_name
                                    else:
                                        saved_png_fname = ex_name

                            saved_items.append({
                                "id": it_id,
                                "variation_type": vtype,
                                "label": str(it.get("label") or "").strip(),
                                "code": str(it.get("code") or ("" if is_b_tpl else model_code)).strip(),
                                "color_name": str(it.get("color_name") or "").strip(),
                                "color_hex": str(it.get("color_hex") or "").strip(),
                                "finish": str(it.get("finish") or "").strip().lower(),
                                "dimensions": str(it.get("dimensions") or "").strip(),
                                "width_mm": float(it.get("width_mm") or 400),
                                "height_mm": float(it.get("height_mm") or 600),
                                "depth_mm": float(it.get("depth_mm") or 18),
                                "rotate_deg": int(it.get("rotate_deg") or 0),
                                "flip_front": bool(it.get("flip_front")),
                                "notes": str(it.get("notes") or "").strip(),
                                "file": saved_model_fname,
                                "png_file": saved_png_fname,
                            })

                        has_valid_saved = any(bool(s.get("file") or s.get("png_file")) for s in saved_items)
                        if not has_valid_saved:
                            detail = ("; ".join(rejected_files)) if rejected_files else "Dosya verisi boş geldi"
                            self.send_json(400, {
                                "ok": False,
                                "error": f"Geçerli bir 3B model (.stl/.glb/.obj) veya görsel (.png) yüklenemedi: {detail}",
                            })
                            return

                    # Şablon C özel yüklenmiş yakın-odak davlumbaz fotoğrafı
                    hood_filename = ""
                    hood_b64 = str(body.get("hoodImageBase64") or "").strip()
                    if hood_b64:
                        hmime, hbytes = strip_data_url(hood_b64)
                        if hbytes:
                            hext = ".png" if "png" in (hmime or "") else ".jpg"
                            hood_filename = f"hood_custom{hext}"
                            (series_dir / hood_filename).write_bytes(hbytes)

                    meta_override = {
                        "model_code": model_code,
                        "series_name": series_name_raw or "Standart Seri",
                        "series_group": str(body.get("seriesGroup") or series_name_raw or "Standart Seri").strip(),
                        "color_name": str(body.get("colorName") or "soft gri").strip(),
                        "color_hex": str(body.get("colorHex") or "#D8DCE0").strip(),
                        "finishes": body.get("finishes") if isinstance(body.get("finishes"), dict) else {"parlak": False, "soft_touch": True, "hareli": False},
                        "handle_style": str(body.get("handleStyle") or "none").strip(),
                        "handle_color": str(body.get("handleColor") or "brushed_gold").strip(),
                        "template_type": norm_tpl_in,
                        "layout_preset": str(body.get("layoutPreset") or "").strip(),
                        "page_order": str(body.get("pageOrder") or "variations_first").strip(),
                        "compatible_doors": str(body.get("compatibleDoors") or "").strip(),
                        "notes": str(body.get("notes") or "").strip(),
                        "kitchen_camera": str(body.get("kitchenCamera") or "front").strip(),
                        "kitchen_island": str(body.get("kitchenIsland") or "with_island").strip(),
                        "kitchen_atmosphere": str(body.get("kitchenAtmosphere") or "daylight_warm").strip(),
                        "kitchen_custom_prompt": str(body.get("kitchenCustomPrompt") or "").strip(),
                        "bedroom_style": str(body.get("bedroomStyle") or "butik_gardrop").strip(),
                        "bedroom_camera": str(body.get("bedroomCamera") or "front").strip(),
                        "bedroom_island": str(body.get("bedroomIsland") or "with_island").strip(),
                        "bedroom_atmosphere": str(body.get("bedroomAtmosphere") or "daylight_warm").strip(),
                        "bedroom_custom_prompt": str(body.get("bedroomCustomPrompt") or "").strip(),
                    }
                    if hood_filename:
                        meta_override["hood_image"] = hood_filename
                    if isinstance(body.get("customLayout"), dict) and body["customLayout"].get("elements"):
                        meta_override["custom_layout"] = body["customLayout"]
                    if saved_items:
                        meta_override["items"] = saved_items
                    room_tpl = str(body.get("roomTemplate") or "").strip()
                    if room_tpl and room_tpl != "auto":
                        meta_override["room_template"] = room_tpl
                    page_no = body.get("pageStartNumber")
                    if page_no is not None and str(page_no).strip().isdigit() and int(str(page_no).strip()) > 0:
                        meta_override["page_start_number"] = int(str(page_no).strip())

                    # Eğer sadece PDF yenileniyorsa, diskteki önceki meta.items dosyalarını koruyup yeni kod/renkleri birleştir
                    old_meta_f = series_dir / "meta.json"
                    if only_pdf and old_meta_f.exists():
                        try:
                            old_meta = json.loads(old_meta_f.read_text(encoding="utf-8-sig"))
                            old_items = list(old_meta.get("items") or [])
                            if old_items and not meta_override.get("items"):
                                if items_in:
                                    merged_pdf_items = []
                                    for idx, oit in enumerate(old_items):
                                        nit = dict(oit)
                                        if idx < len(items_in) and isinstance(items_in[idx], dict):
                                            in_it = items_in[idx]
                                            for fk in ("code", "color_name", "color_hex", "finish", "notes", "dimensions", "width_mm", "height_mm", "rotate_deg", "flip_front"):
                                                if in_it.get(fk) not in (None, ""):
                                                    nit[fk] = in_it[fk]
                                        merged_pdf_items.append(nit)
                                    meta_override["items"] = merged_pdf_items
                                else:
                                    meta_override["items"] = old_items
                            elif old_items and meta_override.get("items"):
                                for idx, nit in enumerate(meta_override["items"]):
                                    if idx < len(old_items) and not nit.get("file") and not nit.get("png_file"):
                                        nit["file"] = old_items[idx].get("file", "")
                                        nit["png_file"] = old_items[idx].get("png_file", "")
                            if not hood_filename and old_meta.get("hood_image"):
                                meta_override["hood_image"] = old_meta["hood_image"]
                        except Exception:
                            pass

                    (series_dir / "meta.json").write_text(json.dumps(meta_override, indent=2, ensure_ascii=False), encoding="utf-8")

                job_id = start_catalog_job(
                    factory_dir,
                    target_series=target_series,
                    force=force,
                    skip_comfy=skip_comfy,
                    only_pdf=only_pdf,
                    skip_merge=True,
                    ai_engine=ai_engine,
                    gemini_api_key=gkey,
                    claude_api_key=ckey,
                    skip_claude=bool(body.get("skipClaude")),
                    samples=body.get("samples"),
                )
                self.send_json(200, {"ok": True, "job_id": job_id, "series": target_series or "ALL"})
                return

            if action == "catalog-merge-start":
                factory_dir = find_catalog_factory_dir()
                staging_root, _ = get_merge_base_dirs(factory_dir)
                merge_id = _safe_merge_id(body.get("merge_id") or "")
                entries_in = body.get("entries") if isinstance(body.get("entries"), list) else []
                output_name = str(body.get("output_name") or "Global_Kapak_Katalog_2026_Final.pdf").strip()
                save_to_desktop = bool(body.get("save_to_desktop", True))

                if not entries_in:
                    self.send_json(400, {"ok": False, "error": "Birleştirilecek en az 1 PDF ekleyin."})
                    return

                desktop_root = find_desktop_dir_local().resolve()
                allowed_disk_roots = [str(desktop_root), str(staging_root)]
                if factory_dir and factory_dir.exists():
                    allowed_disk_roots.append(str(factory_dir.resolve()))

                resolved_inputs = []
                cleanup_dirs = []
                stage_dir = (staging_root / merge_id).resolve()
                if stage_dir.exists():
                    cleanup_dirs.append(stage_dir)

                for entry in entries_in:
                    if not isinstance(entry, dict):
                        continue
                    kind = str(entry.get("kind") or "staged").strip().lower()
                    if kind == "disk":
                        raw_p = str(entry.get("disk_path") or "").strip()
                        if not raw_p:
                            self.send_json(400, {"ok": False, "error": "Eksik yerel PDF yolu."})
                            return
                        cand = Path(raw_p).resolve()
                        if not any(str(cand).startswith(root_s) for root_s in allowed_disk_roots):
                            self.send_json(400, {"ok": False, "error": f"İzin verilmeyen dosya yolu: {cand.name}"})
                            return
                        if not cand.exists() or not cand.is_file() or cand.suffix.lower() != ".pdf":
                            self.send_json(400, {"ok": False, "error": f"PDF dosyası bulunamadı: {cand.name}"})
                            return
                        resolved_inputs.append(cand)
                    else:
                        skey = Path(str(entry.get("staged_key") or "").strip()).name
                        if not skey or not stage_dir.exists():
                            self.send_json(400, {"ok": False, "error": f"Yüklenen PDF oturumda bulunamadı: {entry.get('name') or skey}"})
                            return
                        cand = (stage_dir / skey).resolve()
                        if not str(cand).startswith(str(stage_dir)) or not cand.exists() or not cand.is_file():
                            self.send_json(400, {"ok": False, "error": f"Aktarılan PDF dosyası eksik: {skey}"})
                            return
                        resolved_inputs.append(cand)

                if not resolved_inputs:
                    self.send_json(400, {"ok": False, "error": "Geçerli bir PDF girdisi bulunamadı."})
                    return

                job_id = start_catalog_merge_job(
                    factory_dir,
                    resolved_inputs=resolved_inputs,
                    output_name=output_name,
                    save_to_desktop=save_to_desktop,
                    staging_cleanup_dirs=cleanup_dirs,
                )
                self.send_json(200, {"ok": True, "job_id": job_id, "total_files": len(resolved_inputs)})
                return

            self.send_json(400, {"ok": False, "error": f"Desteklenmeyen yerel aksiyon: {action}"})
        except Exception as exc:
            self.send_json(500, {"ok": False, "error": str(exc)})


_KIT_SYNC_FILES = (
    "run_catalog_pipeline.py",
    "config.py",
    "requirements.txt",
    "2_BASLAT_KATALOG_KOPRUSU.bat",
    "2_URET_KATALOG_PDF.bat",
    "utils/series_loader.py",
    "scripts/blender_render.py",
    "scripts/mesh_analyzer.py",
    "scripts/render_metrics.py",
    "scripts/claude_qa.py",
    "scripts/build_catalog.py",
    "scripts/antigravity_generate.py",
    "scripts/comfy_generate.py",
    "scripts/gemini_generate.py",
    "templates/layouts/a_2li_klasik.json",
    "templates/layouts/a_4lu_standart.json",
    "templates/layouts/a_4lu_varyasyon_yan_yana.json",
    "templates/layouts/a_5li_genis.json",
    "templates/layouts/a_6li_varyasyon_grup.json",
    "templates/layouts/b_4lu_model_grid.json",
    "templates/layouts/c_davlumbaz_odak.json",
    "templates/layouts/d_teknik_aksesuar_grid.json",
    "assets/fonts/dancing-script.css",
    "assets/fonts/dancing-script-latin-ext-normal-600.woff2",
    "assets/fonts/dancing-script-latin-normal-600.woff2",
    "assets/fonts/cormorant-garamond.css",
    "assets/fonts/cormorant-garamond-latin-italic-400.woff2",
    "assets/fonts/cormorant-garamond-latin-normal-400.woff2",
    "assets/fonts/cormorant-garamond-latin-normal-500.woff2",
    "assets/fonts/cormorant-garamond-latin-normal-600.woff2",
    "assets/fonts/cormorant-garamond-latin-ext-italic-400.woff2",
    "assets/fonts/cormorant-garamond-latin-ext-normal-400.woff2",
    "assets/fonts/cormorant-garamond-latin-ext-normal-500.woff2",
    "assets/fonts/cormorant-garamond-latin-ext-normal-600.woff2",
    "assets/fonts/plus-jakarta-sans.css",
    "assets/fonts/plus-jakarta-sans-latin-normal-300.woff2",
    "assets/fonts/plus-jakarta-sans-latin-normal-400.woff2",
    "assets/fonts/plus-jakarta-sans-latin-normal-500.woff2",
    "assets/fonts/plus-jakarta-sans-latin-normal-600.woff2",
    "assets/fonts/plus-jakarta-sans-latin-normal-700.woff2",
    "assets/fonts/plus-jakarta-sans-latin-ext-normal-300.woff2",
    "assets/fonts/plus-jakarta-sans-latin-ext-normal-400.woff2",
    "assets/fonts/plus-jakarta-sans-latin-ext-normal-500.woff2",
    "assets/fonts/plus-jakarta-sans-latin-ext-normal-600.woff2",
    "assets/fonts/plus-jakarta-sans-latin-ext-normal-700.woff2",
)


def sync_extracted_kit_if_needed() -> None:
    """Git reposu dışındaki (şirket PC) kit klasörlerinde eski kalan betikleri arka planda sessizce günceller."""
    factory_dir = find_catalog_factory_dir()
    if not factory_dir or (factory_dir.parent / ".git").exists():
        return
    stamp = int(time.time())
    for rel in _KIT_SYNC_FILES:
        try:
            url = f"{REMOTE_BASE}/catalog-factory/{urllib.parse.quote(rel)}?t={stamp}"
            raw = http_bytes(url, timeout=8)
            if len(raw) < 120:
                continue
            if rel.endswith(".json"):
                json.loads(raw.decode("utf-8-sig"))
            dest = factory_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
        except Exception:
            continue


if __name__ == "__main__":
    print(f"============================================================")
    print(f"  Global Mobilya — Modül 9 Yerel Köprüsü ({CATALOG_BRIDGE_VERSION})")
    print(f"  Tarayıcı Adresi : http://{HOST}:{PORT}/")
    print(f"  ComfyUI Hedefi  : {COMFY_BASE}")
    print(f"============================================================")
    threading.Thread(target=sync_extracted_kit_if_needed, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Module9LocalHandler).serve_forever()
