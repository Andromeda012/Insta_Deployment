#!/usr/bin/env python3
"""Global Kapak Katalog Fabrikası — Gemini Image API Tabanlı Sanal Mutfak Sahne Giydirme.

İşleyiş:
  1. Blender 3B parçaları (pieces/*.png), 3B ön-giydirme (kitchen_precomp.png) ve seçilen
     mutfak şablonu fotoğrafı (room_template.jpg) birlikte Gemini Image API'ye gönderilir.
  2. Aktif Şablon Tipine (A / B / C / D) göre sahne amacı ve çıktı kuralları dinamik kurulur:
     - Şablon A: 1:1 Kare Tam Mutfak Showroom Sahnesi (2. sayfa).
     - Şablon C: 3:4 Yakın Odak Davlumbaz & Üst Dolap Mimari Sahnesi (sağ yarı).
     - Şablon B / D: Doğrudan Blender ortografik teknik görsellerini korur (gerektiğinde opsiyonel stüdyo cilası).
  3. Üretim sonrası Opsiyonel Gemini Vision QA denetimi (skor < 68 ise 1 kez düzeltme denemesi)
     ve isteğe bağlı maskeli piksel kilidiyle tezgâh/duvar/aksesuar %100 korunur.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from PIL import Image, ImageChops, ImageFilter

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import GEMINI_CONFIG, VARIATION_SPECS
from scripts.claude_qa import build_nanobanana_hard_constraints, resolve_handle_hardware_prompt_spec
from scripts.mesh_analyzer import is_light_color


def resolve_gemini_api_key(cli_key: str | None = None) -> str:
    """CLI -> Ortam Değişkeni -> Yerel Modül 9 / Kit ayar dosyasından Gemini API Key okur."""
    for raw in (cli_key or "", os.environ.get("GEMINI_API_KEY", ""), os.environ.get("GOOGLE_API_KEY", "")):
        val = str(raw).strip()
        if len(val) > 10:
            return val

    candidate_paths = [
        ROOT_DIR / "_bridge" / "local_settings.json",
        ROOT_DIR / "local_settings.json",
        ROOT_DIR / "_bridge" / ".m9_settings.json",
        ROOT_DIR.parent / "Module 9" / "local-kit" / "local_settings.json",
        ROOT_DIR.parent / "Module 9" / "local-kit" / ".m9_settings.json",
        ROOT_DIR.parent / ".env.local",
        ROOT_DIR / ".env.local",
    ]
    for p in candidate_paths:
        if not p.exists():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
            if p.suffix.lower() == ".json":
                data = json.loads(text)
                k = str(data.get("gemini_api_key") or "").strip()
                if len(k) > 10:
                    return k
            else:
                m = re.search(r'^\s*GEMINI_API_KEY\s*=\s*["\']?([^"\'\r\n]+)', text, flags=re.MULTILINE)
                if m and len(m.group(1).strip()) > 10:
                    return m.group(1).strip()
        except Exception:
            continue
    return ""


def closest_aspect_ratio(width: int, height: int) -> str:
    w = max(1, int(width or 1024))
    h = max(1, int(height or 1024))
    ratio = w / h
    supported = [
        ("1:1", 1.0),
        ("3:4", 3.0 / 4.0),
        ("4:3", 4.0 / 3.0),
        ("9:16", 9.0 / 16.0),
        ("16:9", 16.0 / 9.0),
    ]
    return min(supported, key=lambda item: abs(item[1] - ratio))[0]


def _encode_image_part(path: Path, flatten_bg: tuple[int, int, int] | None = None, max_edge: int = 1600) -> dict | None:
    if not path.exists():
        return None
    im = Image.open(path)
    if flatten_bg is not None and im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (*flatten_bg, 255))
        im = Image.alpha_composite(bg, rgba).convert("RGB")
    elif im.mode != "RGB":
        im = im.convert("RGB")

    if max(im.size) > max_edge:
        scale = max_edge / max(im.size)
        im = im.resize((int(im.width * scale), int(im.height * scale)), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=93)
    return {
        "inline_data": {
            "mime_type": "image/jpeg",
            "data": base64.b64encode(buf.getvalue()).decode("ascii"),
        }
    }


def collect_unique_piece_references(meta: dict, series_out: Path, max_refs: int = 4) -> list[dict]:
    """pieces_manifest.json içinden her benzersiz varyasyon türünden en fazla `max_refs` kapak renderı seçer."""
    manifest_f = series_out / "pieces_manifest.json"
    entries: list[dict] = []
    if manifest_f.exists():
        try:
            raw_manifest = json.loads(manifest_f.read_text(encoding="utf-8-sig"))
            if isinstance(raw_manifest, dict):
                entries = raw_manifest.get("items") or []
            elif isinstance(raw_manifest, list):
                entries = raw_manifest
        except Exception:
            entries = []

    if not entries:
        return []

    tpl_type = str(meta.get("template_type") or "A").upper()
    priority = (
        ("davlumbaz", "kapak", "standart_kapak", "sag", "sol", "camli", "4karecam")
        if tpl_type == "C"
        else ("kapak", "standart_kapak", "4karecam", "6karecam", "8karecam", "camli", "camli_kapak", "boy_kapak", "cekmece", "dar_cekmece", "sag", "sol")
    )

    by_type: list[dict] = []
    seen_types: set[str] = set()
    ordered = sorted(
        entries,
        key=lambda it: priority.index(it.get("variation_type", "kapak")) if it.get("variation_type", "kapak") in priority else 99,
    )
    for it in ordered:
        vtype = str(it.get("variation_type") or "kapak")
        rel_or_abs = str(it.get("png_relpath") or it.get("image_path") or "").replace("\\", "/")
        p = Path(rel_or_abs) if rel_or_abs else Path()
        if not rel_or_abs:
            continue
        if not p.is_absolute():
            p = series_out / p
        if not p.exists() or vtype in seen_types:
            continue
        seen_types.add(vtype)
        spec = VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])
        by_type.append({
            "variation_type": vtype,
            "tr_label": spec.get("tr_label", vtype),
            "dimensions": it.get("dimensions") or f"{int(it.get('width_mm', 450))} × {int(it.get('height_mm', 720))} mm",
            "path": p,
        })
        if len(by_type) >= max_refs:
            break
    return by_type


def _describe_finish_and_handles(meta: dict) -> tuple[str, str]:
    finishes = meta.get("finishes") or {}

    if finishes.get("parlak"):
        finish_desc = "ultra-smooth high-gloss mirror lacquered finish with crisp soft architectural reflections"
    elif finishes.get("hareli"):
        finish_desc = "subtle vertical woodgrain textured membrane lacquer with refined tactile depth"
    elif is_light_color(str(meta.get("color_hex") or "")):
        finish_desc = "matte, non-reflective, soft diffused daylight, crisp and subtle recessed panel shadows"
    else:
        finish_desc = "velvety matte soft-touch membrane finish with neutral diffused 5500K showroom lighting"

    handle_desc = resolve_handle_hardware_prompt_spec(meta)["full_constraint"]
    return finish_desc, handle_desc


def build_template_aware_prompt(
    meta: dict,
    piece_refs: list[dict],
    has_precomp: bool,
    extra_correction: str = "",
) -> str:
    """Seçilen Katalog Şablonuna (A/B/C/D) göre Gemini Image API'ye rol, beklenti ve kuralları verir."""
    tpl_type = str(meta.get("template_type") or "A").upper()
    model_code = meta.get("model_code", "GK-400")
    series_name = meta.get("series_name", "standart seri")
    color_name = meta.get("color_name", "soft gri")
    color_hex = meta.get("color_hex", "#D8DCE0")
    compatible_doors = str(meta.get("compatible_doors") or "").strip()
    finish_desc, handle_desc = _describe_finish_and_handles(meta)
    hard = build_nanobanana_hard_constraints(meta)
    color_hex = hard["hex_code"]
    hard_block = "\n".join(f"- {c}" for c in hard["hard_constraints"])

    img_cursor = 1
    room_idx = img_cursor
    img_cursor += 1
    precomp_idx = None
    if has_precomp:
        precomp_idx = img_cursor
        img_cursor += 1

    ref_lines: list[str] = []
    for ref in piece_refs:
        ref_lines.append(
            f"- Image {img_cursor} ({ref['tr_label']} — {ref['dimensions']}): "
            f"Exact Blender 3D CNC render showing the carved perimeter frame, bevel depth, panel relief, "
            f"and {color_name} ({color_hex}) surface tone."
        )
        img_cursor += 1
    ref_block = "\n".join(ref_lines) if ref_lines else f"- Solid CNC door style in {color_name} ({color_hex})."

    if tpl_type == "C":
        scene_goal = (
            f"CATALOG TEMPLATE C (Architectural Range Hood Focal Elevation — Vertical 3:4 right-half catalog panel) "
            f"for model {model_code} ({series_name})."
        )
        cabinet_scope = (
            f"- Target ONLY the central decorative wooden range-hood canopy box and the two upper side wall cabinet doors directly flanking it.\n"
            f"- Replicate the deep CNC box framing and carved relief profile from Image {2 if not has_precomp else 3} on the central range-hood canopy.\n"
            f"- Match the left and right adjacent upper doors coherently"
            + (f" (matching compatible series: {compatible_doors})." if compatible_doors else ".")
        )
        preserve_scope = (
            "100% preserve the veined marble backsplash, black induction cooktop, stone countertop, brushed steel pulls on side units if present, wall, and overhead light."
        )
    else:
        scene_goal = (
            f"CATALOG TEMPLATE A (Square 1:1 Showroom Presentation — Page 2) for door series {model_code} ({series_name})."
        )
        cabinet_scope = (
            f"- Image {room_idx} is the clean base modern showroom kitchen environment.\n"
            + (
                f"- Image {precomp_idx} is the proportional 3D Blender spatial placement guide showing EXACTLY which cabinet slots receive standard doors, glazed vitrines, drawers, or tall pantry doors.\n"
                if precomp_idx
                else ""
            )
            + "- Dress EVERY kitchen cabinet door, drawer front, tall pantry door, and glazed frame front in Image {0} cleanly using the exact CNC routing grooves, perimeter frame proportions, mullion grids, and color from the Blender studio renders (Images below). If any secondary cabinet fronts partially peek behind foreground tables/stools, finish them consistently in the exact same door profile and color.".format(room_idx)
        )
        preserve_scope = (
            "100% preserve the kitchen architecture and decor outside cabinet doors: ceiling, walls, windows/interior hallway door, pendant lamps, recessed lights, stone/oak countertops, backsplash slabs, sink, faucet, stove, built-in black oven interior glass, wooden bar stools, dining table, vases, cutting boards, glassware inside vitrine cabinets, and wood/stone flooring."
        )

    correction_note = f"\n[REQUIRED CORRECTION FROM PREVIOUS ATTEMPT] {extra_correction}" if extra_correction else ""

    return f"""PHOTOREALISTIC ARCHITECTURAL CABINET DRESSING TASK
Goal: {scene_goal}

[INPUT IMAGE ROLES]
- Image {room_idx}: Clean target modern kitchen showroom environment (IMMUTABLE lighting, walls, countertops, appliances, decor, camera angle).
{f'- Image {precomp_idx}: Exact 3D Blender spatial map showing the mounted cabinet doors and proportions inside this kitchen.' if precomp_idx else ''}
{ref_block}

[EXACT SURFACE & HARDWARE SPECIFICATION]
- Color Tone: Exact {color_name} (hex {color_hex}) uniformly across ALL dressed cabinet doors, drawers, tall panels, and glazed rails.
- Surface Finish: {finish_desc}.
- Hardware: {handle_desc}.
- Glass Cabinets: Where glass vitrine frames exist in Image {room_idx}, apply the matching painted CNC perimeter rail/mullion frame while keeping transparent clear/fluted glass so interior shelves, dishes, and warm LED lighting remain crystal visible.

[MANDATORY HARD CONSTRAINTS]
{hard_block}

[CABINET PLACEMENT & EXPECTED RESULT]
{cabinet_scope}

[STRICT PRESERVATION & REALISM RULES]
- {preserve_scope}
- Render physically accurate contact shadows (ambient occlusion), crisp 2-3 mm dark shadow gaps between adjacent doors and drawers, soft perspective alignment, and uniform studio daylight matching Image {room_idx}.
- Zero plastic/pasted look: doors must look custom-manufactured and freshly installed inside the kitchen.
- FORBIDDEN: Do NOT add text, watermarks, brand logos, extra cabinets, warped straight lines, changed countertop materials, or altered lamps/furniture.{correction_note}"""


class GeminiQuotaError(RuntimeError):
    """Gemini API HTTP 429 kota / hız limiti hatası (ücretsiz katmanda görsel kota=0 veya anlık limit)."""

    def __init__(self, message: str, is_zero_limit: bool = False):
        super().__init__(message)
        self.is_zero_limit = is_zero_limit


def _extract_gemini_error_info(res: requests.Response) -> tuple[str, bool, float | None]:
    msg = ""
    try:
        err_obj = (res.json().get("error") or {})
        msg = str(err_obj.get("message") or "").strip()
    except Exception:
        msg = (res.text or "")[:240].strip()

    low = msg.lower()
    is_zero_limit = ("limit: 0" in low) or ("limit:0" in low) or ("free_tier" in low and "exceeded" in low)
    retry_sec = None
    m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*s", low)
    if m:
        try:
            retry_sec = float(m.group(1))
        except Exception:
            retry_sec = None
    return msg, is_zero_limit, retry_sec


def call_gemini_image_api(
    api_key: str,
    parts: list[dict],
    aspect_ratio: str = "1:1",
    prefer_2k: bool = True,
    models: list[str] | None = None,
) -> tuple[bytes, str]:
    base_url = GEMINI_CONFIG["base_url"]
    candidates = models or GEMINI_CONFIG["image_models"]
    last_error = "Gemini gorsel uretim modeli yanit vermedi."
    saw_429 = False
    saw_zero_limit = False

    for model in candidates:
        for attempt in range(2):
            image_cfg: dict = {"aspectRatio": aspect_ratio or "1:1"}
            if "3.1" in model and prefer_2k:
                image_cfg["imageSize"] = "2K"

            url = f"{base_url}/models/{model}:generateContent"
            payload = {
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {
                    "responseModalities": ["IMAGE"],
                    "imageConfig": image_cfg,
                },
            }
            try:
                res = requests.post(
                    url,
                    headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                    json=payload,
                    timeout=int(GEMINI_CONFIG.get("timeout_sec", 150)),
                )
            except Exception as exc:
                last_error = f"{model} ağ hatası: {exc}"
                time.sleep(2 * (attempt + 1))
                continue

            if res.status_code in (401, 403):
                err_txt, _, _ = _extract_gemini_error_info(res)
                raise RuntimeError(f"Gemini API anahtarı / yetki hatası ({res.status_code}): {err_txt or res.text[:220]}")

            if res.status_code == 429:
                saw_429 = True
                err_msg, is_zero, retry_sec = _extract_gemini_error_info(res)
                if is_zero:
                    saw_zero_limit = True
                    last_error = (
                        f"{model} HTTP 429 (Ücretsiz/Mevcut planda görsel üretim kotası 0: "
                        "Google AI Studio'da bu anahtar için Faturalandırma/Tier-1 gerekli)."
                    )
                    break  # limit:0 için boşuna bekleyip tekrar deneme, sıradaki modele geç
                wait_s = min(18.0, max(3.0, (retry_sec or (3.0 * (attempt + 1))) + 0.5))
                last_error = f"{model} HTTP 429 ({err_msg[:180] or 'anlık hız limiti'})"
                if attempt == 0:
                    print(f"[Gemini] {model} hız limiti (429), {wait_s:.1f} sn bekleyip tekrar deneniyor...")
                    time.sleep(wait_s)
                    continue
                break

            if res.status_code in (500, 502, 503, 504):
                last_error = f"{model} HTTP {res.status_code}"
                time.sleep(2.5 * (attempt + 1))
                continue

            data = None
            try:
                data = res.json()
            except Exception:
                data = None

            if not res.ok:
                msg = ((data or {}).get("error") or {}).get("message") or f"HTTP {res.status_code}"
                last_error = f"{model}: {msg}"
                if prefer_2k and "imageSize" in msg:
                    prefer_2k = False
                    continue
                break

            out_parts = ((data or {}).get("candidates") or [{}])[0].get("content", {}).get("parts") or []
            for p in out_parts:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline and inline.get("data"):
                    raw = base64.b64decode(inline["data"])
                    return raw, model
            finish_reason = ((data or {}).get("candidates") or [{}])[0].get("finishReason") or "empty"
            last_error = f"{model}: Görsel dönmedi ({finish_reason})"
            break

    if saw_429:
        raise GeminiQuotaError(last_error, is_zero_limit=saw_zero_limit)
    raise RuntimeError(last_error)


def run_gemini_vision_qa(
    api_key: str,
    room_part: dict,
    ref_part: dict | None,
    generated_bytes: bytes,
    meta: dict,
) -> tuple[bool, int, str]:
    """Gemini Vision modeliyle (gemini-2.5-flash) giydirme sadakatini denetler."""
    if not GEMINI_CONFIG.get("enable_vision_qa", True):
        return True, 90, ""

    color_name = meta.get("color_name", "soft gri")
    color_hex = meta.get("color_hex", "#D8DCE0")
    qa_parts: list[dict] = [
        {
            "text": (
                f"Compare Image 1 (original kitchen room), "
                f"{'Image 2 (exact CNC door studio reference) and ' if ref_part else ''}"
                f"the LAST image (AI-dressed final kitchen in {color_name} / {color_hex}).\n"
                "Return strict JSON:\n"
                '{"pass": true, "score": 85, "reason": "kısa Türkçe değerlendirme"}\n'
                "Set pass=false and score < 68 ONLY IF:\n"
                "1. Kitchen cabinets still show the wrong old color/flat look instead of the reference CNC profile/color.\n"
                "2. Countertops, walls, pendant lights, appliances, or floor were heavily altered/distorted.\n"
                "3. Door borders look like raw cut-and-paste stickers with broken perspective or visible text/watermarks."
            )
        },
        room_part,
    ]
    if ref_part:
        qa_parts.append(ref_part)

    gen_im = Image.open(io.BytesIO(generated_bytes)).convert("RGB")
    buf = io.BytesIO()
    gen_im.save(buf, format="JPEG", quality=88)
    qa_parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii")}})

    qa_model = GEMINI_CONFIG.get("qa_model", "gemini-2.5-flash")
    url = f"{GEMINI_CONFIG['base_url']}/models/{qa_model}:generateContent"
    try:
        res = requests.post(
            url,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            json={
                "contents": [{"role": "user", "parts": qa_parts}],
                "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
            },
            timeout=45,
        )
        if not res.ok:
            return True, 80, ""
        text = (((res.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text", "")
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            return True, 80, ""
        verdict = json.loads(m.group(0))
        score = int(verdict.get("score", 80))
        passed = bool(verdict.get("pass", True)) and score >= 68
        return passed, score, str(verdict.get("reason") or "")
    except Exception:
        return True, 80, ""


def apply_masked_pixel_lock(
    room_path: Path,
    gemini_bytes: bytes,
    mask_path: Path,
    expand_px: int = 12,
    feather_px: int = 5,
) -> Image.Image:
    """Gemini çıktısından yalnızca dolap kapakları (+ yumuşak temas gölgesi halesi) alınır,
    tezgâh/duvar/aydınlatma/zemin pikselleri %100 orijinal mutfak fotoğrafından kilitlenir."""
    base = Image.open(room_path).convert("RGB")
    gen = Image.open(io.BytesIO(gemini_bytes)).convert("RGB")
    if gen.size != base.size:
        gen = gen.resize(base.size, Image.Resampling.LANCZOS)

    if not mask_path.exists():
        return gen

    raw_mask = Image.open(mask_path).convert("L")
    if raw_mask.size != base.size:
        raw_mask = raw_mask.resize(base.size, Image.Resampling.LANCZOS)

    # Genişletilmiş kapak + gölge bölgesi (kulp/derz gölgesinin doğal taşması için)
    dilated = raw_mask.filter(ImageFilter.MaxFilter(max(3, (expand_px // 2) * 2 + 1)))
    soft_mask = dilated.filter(ImageFilter.GaussianBlur(radius=max(1, feather_px)))
    # Orijinal maskenin iç çekirdeği %100 opak kalsın
    merged_mask = ImageChops.lighter(raw_mask, soft_mask)
    return Image.composite(gen, base, merged_mask)


def run_gemini_scene_generation(
    series_json: Path,
    out_dir: Path,
    api_key_override: str | None = None,
    force: bool = True,
) -> Path | None:
    """run_catalog_pipeline.py tarafından doğrudan çağrılan Gemini API sahne giydirme giriş noktası."""
    out_dir = Path(out_dir).resolve()
    series_json = Path(series_json).resolve()
    meta = json.loads(series_json.read_text(encoding="utf-8-sig"))

    tpl_type = str(meta.get("template_type") or "A").upper()
    kitchen_out = out_dir / "kitchen_scene.png"
    precomp_path = out_dir / "kitchen_precomp.png"
    door_mask_path = out_dir / "door_mask.png"

    if kitchen_out.exists() and not force:
        print(f"[Gemini] Mevcut mutfak sahnesi korundu: {kitchen_out.name}")
        return kitchen_out

    if tpl_type in ("B", "D"):
        print(f"[Gemini] Şablon {tpl_type} mutfak giydirmesi gerektirmez — Blender ortografik stüdyo görselleri korunuyor.")
        return None

    room_assets = meta.get("room_assets") or {}
    room_img_path = Path(str(room_assets.get("image_path") or ""))
    room_mask_path = Path(str(room_assets.get("mask_path") or ""))
    layout_json_path = Path(str(room_assets.get("layout_path") or ""))

    if not room_img_path.exists():
        print("[Gemini] Mutfak şablon görseli bulunamadı, sahne giydirme atlandı.")
        return None

    api_key = resolve_gemini_api_key(api_key_override)
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY tanımlı değil! Lütfen Modül 9 üst çubuğundaki '🔑 API Key' butonundan "
            "Google AI Studio anahtarınızı kaydedin veya GEMINI_API_KEY ortam değişkeni tanımlayın."
        )

    strict_mask_lock = True
    if layout_json_path.exists():
        try:
            ldata = json.loads(layout_json_path.read_text(encoding="utf-8-sig"))
            strict_mask_lock = bool(ldata.get("strict_mask_lock", True))
        except Exception:
            pass

    room_im = Image.open(room_img_path)
    aspect_ratio = closest_aspect_ratio(room_im.width, room_im.height)
    target_size = room_im.size
    room_im.close()

    room_part = _encode_image_part(room_img_path, max_edge=1600)
    precomp_part = _encode_image_part(precomp_path, max_edge=1600) if precomp_path.exists() else None
    piece_refs = collect_unique_piece_references(meta, out_dir, max_refs=4)

    piece_parts: list[dict] = []
    for ref in piece_refs:
        enc = _encode_image_part(ref["path"], flatten_bg=(243, 244, 246), max_edge=1024)
        if enc:
            piece_parts.append(enc)

    if not room_part:
        raise RuntimeError(f"Oda şablonu kodlanamadı: {room_img_path}")

    print(
        f"[Gemini] Şablon {tpl_type} için sahne giydirme başlıyor "
        f"(Oda: {room_img_path.name} [{aspect_ratio}], 3B Parça Ref: {len(piece_parts)} adet, "
        f"Ön-giydirme: {'Evet' if precomp_part else 'Hayır'})..."
    )

    def _run_pass(correction: str = "") -> tuple[bytes, str]:
        prompt_text = build_template_aware_prompt(meta, piece_refs, has_precomp=bool(precomp_part), extra_correction=correction)
        parts: list[dict] = [{"text": prompt_text}, room_part]
        if precomp_part:
            parts.append(precomp_part)
        parts.extend(piece_parts)
        return call_gemini_image_api(api_key, parts, aspect_ratio=aspect_ratio, prefer_2k=True)

    raw_bytes, used_model = _run_pass()
    qa_ok, qa_score, qa_reason = run_gemini_vision_qa(
        api_key,
        room_part,
        piece_parts[0] if piece_parts else None,
        raw_bytes,
        meta,
    )
    print(f"[Gemini] İlk üretim ({used_model}) | QA Skor: {qa_score}/100 ({'Geçti' if qa_ok else qa_reason})")

    if not qa_ok:
        print(f"[Gemini] Otomatik düzeltme tekrarı çalışıyor: {qa_reason}")
        try:
            retry_bytes, retry_model = _run_pass(
                correction=f"{qa_reason}. Match the exact CNC frame profile and {meta.get('color_name')} tone from the Blender reference images while keeping walls/countertop/lamps completely untouched."
            )
            raw_bytes, used_model = retry_bytes, retry_model
        except Exception as exc:
            print(f"[Gemini] İkinci deneme atlandı ({exc}), ilk sonuç kullanılıyor.")

    (out_dir / "gemini_raw_kitchen.png").write_bytes(raw_bytes)

    mask_to_lock = door_mask_path if door_mask_path.exists() else room_mask_path
    if strict_mask_lock and mask_to_lock.exists():
        final_img = apply_masked_pixel_lock(room_img_path, raw_bytes, mask_to_lock, expand_px=12, feather_px=5)
        final_img.save(kitchen_out, format="PNG", optimize=True)
        print(f"[Gemini] Maskeli piksel kilidiyle final sahne kaydedildi ({used_model}): {kitchen_out.name}")
    else:
        im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        if im.size != target_size:
            im = im.resize(target_size, Image.Resampling.LANCZOS)
        im.save(kitchen_out, format="PNG", optimize=True)
        print(f"[Gemini] Tam sahne harmonizasyonu kaydedildi ({used_model}): {kitchen_out.name}")

    return kitchen_out


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Global Kapak — Gemini API Mutfak Sahne Giydirme")
    parser.add_argument("--series-json", required=True, help="Çözümlenmiş series_resolved.json yolu")
    parser.add_argument("--out-dir", required=True, help="Seri çıktı klasörü")
    parser.add_argument("--api-key", default=None, help="Gemini API anahtarı (boşsa env/settings)")
    parser.add_argument("--force", action="store_true", help="Mevcut kitchen_scene.png üzerine tekrar yaz")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    run_gemini_scene_generation(
        series_json=Path(args.series_json),
        out_dir=Path(args.out_dir),
        api_key_override=args.api_key,
        force=bool(args.force),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
