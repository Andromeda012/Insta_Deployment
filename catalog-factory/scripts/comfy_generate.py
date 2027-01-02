#!/usr/bin/env python3
"""Global Kapak Katalog Fabrikası — Yerel ComfyUI API (Flux.1 Dev FP8 + ControlNet Depth & Canny) Sahne Giydirme.

Özellikler:
  - ComfyUI (http://127.0.0.1:8188) HTTP & WebSocket API üzerinden bağlanır.
  - Flux.1 Dev (FP8) + Dual ControlNet (Depth & Canny) + Masked Inpaint düğümlerini otomatik kurar.
  - Yalnızca maskeli dolap kapağı piksellerini işleyerek tezgâh, duvar, avize ve aksesuarları %100 korur.
  - Her üretim sonrası /free endpoint'ini tetikleyerek RTX 5070 Ti (16GB VRAM) belleğini temizler.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import re
import sys
import tempfile
import time
import urllib.parse
import uuid
from collections import deque
from pathlib import Path

import numpy as np
import requests
from PIL import Image, ImageChops, ImageFilter

try:
    import websocket  # type: ignore
except ImportError:
    websocket = None

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import COMFY_CONFIG, COMFY_PRINT_ENHANCE_CONFIG, LIGHT_COLOR_CONFIG
from scripts.mesh_analyzer import hex_to_lab, is_light_color
from scripts.render_metrics import (
    _sample_boxes_lab,
    _smooth_masked_lab_envelope,
    color_lock_page2_to_page1,
    delta_e_2000,
    lab_to_srgb_array,
    srgb_to_lab_array,
)


def parse_hex_srgb(color_hex: str | None, fallback_hex: str = "#D8DCE0") -> tuple[int, int, int]:
    """ERP Hex kodunu doğrulanmış sRGB (R, G, B) tam sayı üçlüsüne çevirir."""
    raw = str(color_hex or fallback_hex).strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", raw):
        raw = str(fallback_hex).strip().lstrip("#") or "D8DCE0"
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def generate_hex_swatch_image(
    color_hex: str | None,
    out_path: Path | str | None = None,
    size: tuple[int, int] = (512, 512),
) -> tuple[Image.Image, Path | None]:
    """ERP'den gelen Hex kodundan programatik olarak düz bir referans renk karesi (swatch) üretir."""
    rgb = parse_hex_srgb(color_hex)
    w = max(64, int(size[0]))
    h = max(64, int(size[1]))
    swatch_im = Image.new("RGB", (w, h), rgb)
    saved_path: Path | None = None
    if out_path is not None:
        saved_path = Path(out_path)
        saved_path.parent.mkdir(parents=True, exist_ok=True)
        swatch_im.save(saved_path, format="PNG")
    return swatch_im, saved_path


def _extract_input_choices(spec: Any) -> tuple[list[str], Any]:
    """ComfyUI legacy ([[choices], meta]) ve V3 (['COMBO', {'options': [...]}]) şema seçeneklerini okur."""
    if not isinstance(spec, list) or not spec:
        return [], None
    first = spec[0]
    meta = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    if isinstance(first, list):
        return [str(x) for x in first], meta.get("default")
    if isinstance(first, str) and first.upper() == "COMBO":
        opts = meta.get("options") if isinstance(meta.get("options"), list) else []
        return [str(x) for x in opts], meta.get("default")
    return [], meta.get("default")


def _sanitize_comfy_upload_name(dest_name: str, fallback: str = "upload.png") -> str:
    raw = Path(str(dest_name or fallback)).name
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(raw).stem)
    stem = re.sub(r"_+", "_", stem).strip("._-") or "upload"
    ext = Path(raw).suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
        ext = ".png"
    return f"{stem[:96]}{ext}"


def _populate_node_required_defaults(
    node_type: str,
    base_inputs: dict,
    object_info: dict,
    hint_strength: float | None = None,
) -> tuple[dict, bool]:
    """ComfyUI object_info şemasına göre tüm zorunlu girişleri doldurur ve sayısal/COMBO sınırlarını doğrular."""
    spec = object_info.get(node_type)
    if spec is None:
        return dict(base_inputs), False
    if not isinstance(spec, dict):
        return dict(base_inputs), True

    inp = spec.get("input") or {}
    req = inp.get("required") or {}
    opt = inp.get("optional") or {}
    all_specs = {**req, **opt}
    out = dict(base_inputs)

    resource_types = {
        "IMAGE", "MASK", "LATENT", "MODEL", "CLIP", "VAE", "CONDITIONING",
        "CONTROL_NET", "UPSCALE_MODEL", "STYLE_MODEL", "CLIP_VISION",
    }

    def _coerce_scalar(val: Any, fspec: Any) -> Any:
        if isinstance(val, list):
            return val
        choices, default_val = _extract_input_choices(fspec)
        if choices:
            sval = str(val)
            if sval in choices:
                return sval
            low_map = {c.lower(): c for c in choices}
            if sval.lower() in low_map:
                return low_map[sval.lower()]
            if default_val is not None and str(default_val) in choices:
                return str(default_val)
            return choices[0]
        if not (isinstance(fspec, list) and fspec and isinstance(fspec[0], str)):
            return val
        ftype = fspec[0].upper()
        meta = fspec[1] if len(fspec) > 1 and isinstance(fspec[1], dict) else {}
        if ftype == "BOOLEAN":
            return bool(val)
        if ftype == "STRING":
            return str(val)
        if ftype in {"INT", "FLOAT"}:
            try:
                num = float(val)
            except Exception:
                num = float(meta.get("default", 0))
            if "min" in meta and meta["min"] is not None:
                num = max(float(meta["min"]), num)
            if "max" in meta and meta["max"] is not None:
                num = min(float(meta["max"]), num)
            if ftype == "INT":
                return int(round(num))
            return round(num, 4)
        return val

    for rk, rspec in req.items():
        if rk in out and out[rk] is not None:
            out[rk] = _coerce_scalar(out[rk], rspec)
            continue
        choices, default_val = _extract_input_choices(rspec)
        if choices:
            if default_val is not None and str(default_val) in choices:
                out[rk] = str(default_val)
            else:
                out[rk] = choices[0]
            continue
        if isinstance(rspec, list) and rspec and isinstance(rspec[0], str):
            rtype = rspec[0].upper()
            meta = rspec[1] if len(rspec) > 1 and isinstance(rspec[1], dict) else {}
            if rtype in resource_types:
                return out, False
            if rk in {"strength", "factor", "weight", "blend", "blend_factor", "opacity", "alpha", "mult"} and rtype in {"INT", "FLOAT"} and hint_strength is not None:
                rmax = float(meta.get("max", 1.0)) if meta.get("max") is not None else 1.0
                cand = float(hint_strength) * 100.0 if (rtype == "INT" and rmax > 2.0) else float(hint_strength)
                out[rk] = _coerce_scalar(cand, rspec)
            elif "default" in meta and meta["default"] is not None:
                out[rk] = _coerce_scalar(meta["default"], rspec)
            elif rtype == "BOOLEAN":
                out[rk] = False
            elif rtype == "STRING":
                out[rk] = ""
            elif rtype in {"INT", "FLOAT"}:
                out[rk] = _coerce_scalar(meta.get("min", 0), rspec)
            else:
                return out, False

    for k in list(out.keys()):
        if k in all_specs and out[k] is not None:
            out[k] = _coerce_scalar(out[k], all_specs[k])
    return out, True


def _inspect_color_match_nodes(object_info: dict) -> dict | None:
    """ComfyUI içinde kurulu Color Match / Histogram Matching düğümünü algılar (legacy + V3 COMBO uyumlu)."""
    candidates = ("ColorMatch", "ImageHistogramMatch", "HistogramMatch", "ColorTransfer", "ImageColorMatch")
    for cname in candidates:
        spec = object_info.get(cname)
        if not isinstance(spec, dict):
            continue
        inp = spec.get("input") or {}
        req = inp.get("required") or {}
        opt = inp.get("optional") or {}
        all_keys = {**req, **opt}
        ref_key = next((k for k in ("image_ref", "ref_image", "reference", "source", "color_ref") if k in all_keys), "")
        tgt_key = next((k for k in ("image_target", "target_image", "target", "image", "destination") if k in all_keys), "")
        if not (ref_key and tgt_key):
            continue
        method_key = "method" if "method" in all_keys else ("mode" if "mode" in all_keys else "")
        method_val = None
        if method_key:
            choices, default_val = _extract_input_choices(all_keys[method_key])
            low_map = {c.lower(): c for c in choices}
            for pref in ("mkl", "reinhard", "hm-mkl-hm", "hm", "mvgd"):
                if pref in low_map:
                    method_val = low_map[pref]
                    break
            if method_val is None and choices:
                method_val = str(default_val) if (default_val is not None and str(default_val) in choices) else choices[0]

        probe_inputs: dict = {ref_key: ["0", 0], tgt_key: ["0", 0]}
        if method_key and method_val is not None:
            probe_inputs[method_key] = method_val
        _, req_ok = _populate_node_required_defaults(cname, probe_inputs, object_info, hint_strength=0.35)
        if not req_ok:
            continue

        return {
            "node_type": cname,
            "ref_key": ref_key,
            "tgt_key": tgt_key,
            "method_key": method_key,
            "method_val": method_val,
            "has_strength": "strength" in all_keys,
            "has_mult": "mult" in all_keys,
            "has_composite_masked": "ImageCompositeMasked" in object_info,
            "has_image_blend": "ImageBlend" in object_info,
            "has_image_to_mask": "ImageToMask" in object_info,
        }
    return None


def attach_hex_color_match_nodes(
    wf: dict,
    object_info: dict,
    target_img_ref: list,
    swatch_img_name: str | None,
    mask_ref: list | None = None,
    strength: float | None = None,
    node_base_id: int = 70,
) -> list:
    """ComfyUI workflow JSON grafiğine opsiyonel Color Match / Histogram Matching ve Maske harmanlama düğümlerini ekler.

    Düğüm yüklü değilse veya maske olmadan duvar/tezgahı bozma riski varsa mevcut referansı güvenle döndürür.
    """
    if not swatch_img_name:
        return target_img_ref
    cm = _inspect_color_match_nodes(object_info)
    if cm is None:
        return target_img_ref

    # Düz 0-varyanslı swatch doğrudan maskesiz uygulanırsa tüm sahnenin mermer/duvarını kaydırır;
    # yalnızca maske varsa ve ImageCompositeMasked destekliyorsa grafik içine ekle.
    if mask_ref is None or not cm["has_composite_masked"]:
        return target_img_ref

    nid_swatch = str(node_base_id)
    nid_cm = str(node_base_id + 1)
    nid_blend = str(node_base_id + 2)
    nid_comp = str(node_base_id + 3)

    eff_s = max(0.08, min(0.22, float(strength if strength is not None else 0.15)))
    cm_inputs: dict = {
        cm["ref_key"]: [nid_swatch, 0],
        cm["tgt_key"]: target_img_ref,
    }
    if cm["method_key"] and cm["method_val"] is not None:
        cm_inputs[cm["method_key"]] = cm["method_val"]
    if cm["has_strength"]:
        cm_inputs["strength"] = eff_s
    elif cm["has_mult"]:
        cm_inputs["mult"] = eff_s

    cm_inputs, cm_valid = _populate_node_required_defaults(cm["node_type"], cm_inputs, object_info, hint_strength=eff_s)
    if not cm_valid:
        return target_img_ref

    comp_inputs, comp_valid = _populate_node_required_defaults(
        "ImageCompositeMasked",
        {
            "destination": target_img_ref,
            "source": [nid_cm, 0],
            "x": 0,
            "y": 0,
            "resize_source": True,
            "mask": mask_ref,
        },
        object_info,
    )
    if not comp_valid:
        return target_img_ref

    wf[nid_swatch] = {"class_type": "LoadImage", "inputs": {"image": swatch_img_name}}
    wf[nid_cm] = {"class_type": cm["node_type"], "inputs": cm_inputs}
    matched_ref: list = [nid_cm, 0]

    # Node'da strength parametresi yoksa CNC gölge kontrastını ezmemek için ImageBlend ile harmanla
    if not cm["has_strength"] and not cm["has_mult"] and cm["has_image_blend"]:
        blend_inputs, blend_ok = _populate_node_required_defaults(
            "ImageBlend",
            {
                "image1": target_img_ref,
                "image2": matched_ref,
                "blend_factor": eff_s,
                "blend_mode": "normal",
            },
            object_info,
            hint_strength=eff_s,
        )
        if blend_ok:
            wf[nid_blend] = {"class_type": "ImageBlend", "inputs": blend_inputs}
            matched_ref = [nid_blend, 0]

    comp_inputs["source"] = matched_ref
    wf[nid_comp] = {"class_type": "ImageCompositeMasked", "inputs": comp_inputs}
    return [nid_comp, 0]


def apply_hex_swatch_color_match_to_image(
    image_pil: Image.Image,
    swatch_or_hex: Path | str | Image.Image,
    mask_img: Image.Image | Path | str | None = None,
    sample_boxes: list[list[float]] | None = None,
    strength: float | None = None,
) -> tuple[Image.Image, dict]:
    """Programatik düz Hex swatch referansı ile YALNIZCA maskeli kapak yüzeylerinde rölyef-korumalı CIELAB Histogram & Renk Eşleme uygular."""
    eff_s = max(0.0, min(1.0, float(strength if strength is not None else COMFY_CONFIG.get("color_match_strength", 0.85))))
    if eff_s <= 0.01:
        return image_pil, {"applied": False, "reason": "strength_zero"}

    if isinstance(swatch_or_hex, Image.Image):
        sw_rgb = np.asarray(swatch_or_hex.convert("RGB"), dtype=np.uint8)
        swatch_lab = tuple(float(x) for x in np.median(srgb_to_lab_array(sw_rgb).reshape(-1, 3), axis=0))
    elif isinstance(swatch_or_hex, Path) or (
        isinstance(swatch_or_hex, str) and not swatch_or_hex.strip().startswith("#") and Path(swatch_or_hex).exists()
    ):
        sw_rgb = np.asarray(Image.open(swatch_or_hex).convert("RGB"), dtype=np.uint8)
        swatch_lab = tuple(float(x) for x in np.median(srgb_to_lab_array(sw_rgb).reshape(-1, 3), axis=0))
    else:
        swatch_lab = hex_to_lab(str(swatch_or_hex))

    is_rgba = image_pil.mode == "RGBA"
    alpha_orig = image_pil.getchannel("A") if is_rgba else None
    rgb_pil = image_pil.convert("RGB")
    w, h = rgb_pil.size
    rgb_arr = np.asarray(rgb_pil, dtype=np.uint8)
    img_lab = srgb_to_lab_array(rgb_arr)

    if mask_img is not None:
        if isinstance(mask_img, Image.Image):
            m_pil = mask_img.convert("L")
        else:
            mp = Path(mask_img)
            if not mp.exists():
                m_pil = None
            else:
                loaded_m = Image.open(mp)
                m_pil = loaded_m.getchannel("A") if loaded_m.mode in {"RGBA", "LA"} else loaded_m.convert("L")
        if m_pil is not None:
            if m_pil.size != (w, h):
                m_pil = m_pil.resize((w, h), Image.Resampling.BILINEAR)
            mask_w = (np.asarray(m_pil, dtype=np.float32) / 255.0).clip(0.0, 1.0)
            mask_w = np.where(mask_w < 0.12, 0.0, mask_w).astype(np.float32)
            core_sel = mask_w >= 0.65
            if int(np.count_nonzero(core_sel)) < 60:
                return image_pil, {"applied": False, "reason": "empty_mask"}

            # Maske içindeki koyu metal kulpları ve derin siyah gölge oyuklarını istatistikten ayır
            core_pts = img_lab[core_sel]
            if swatch_lab[0] > 35.0:
                bright_pts = core_pts[core_pts[:, 0] >= max(24.0, swatch_lab[0] * 0.42)]
                if len(bright_pts) >= 40:
                    core_pts = bright_pts
            med_L = float(np.median(core_pts[:, 0]))
            med_a = float(np.median(core_pts[:, 1]))
            med_b = float(np.median(core_pts[:, 2]))
            de_before = delta_e_2000(swatch_lab, (med_L, med_a, med_b))
            p95_L = float(np.percentile(core_pts[:, 0], 95))
            if de_before <= 0.65 and p95_L <= min(94.2, swatch_lab[0] + 2.2):
                return image_pil, {
                    "applied": False,
                    "reason": "already_matched",
                    "swatch_lab": [round(v, 2) for v in swatch_lab],
                    "delta_e_before": round(de_before, 3),
                    "delta_e_after": round(de_before, 3),
                }

            L_env, a_env, b_env = _smooth_masked_lab_envelope(img_lab, mask_w, (med_L, med_a, med_b))
            L_detail = img_lab[..., 0] - L_env
            a_detail = img_lab[..., 1] - a_env
            b_detail = img_lab[..., 2] - b_env

            dL_env = swatch_lab[0] - L_env
            gain_L = np.where(dL_env < 0.0, 0.92, 0.78).astype(np.float32)
            L_tgt = L_env + np.clip(dL_env * gain_L * eff_s, -22.0, 22.0) + L_detail
            if swatch_lab[0] >= 74.0:
                glare_cap = min(93.8, swatch_lab[0] + 2.2)
                L_tgt = np.where(L_tgt > glare_cap, glare_cap + (L_tgt - glare_cap) * 0.30, L_tgt)

            # Düşük frekanslı sarı/sıcak ton kaymasını (histogram ortalama & yayılımı) swatch hedefine çek
            a_tgt = a_env + np.clip((swatch_lab[1] - a_env) * eff_s, -28.0, 28.0) + a_detail * 0.78
            b_tgt = b_env + np.clip((swatch_lab[2] - b_env) * eff_s, -28.0, 28.0) + b_detail * 0.78

            # Siyah kulp veya derin oluk piksellerini rengiyle ezmemek için koyu piksel koruması
            dark_protect = np.clip((img_lab[..., 0] - 10.0) / 14.0, 0.15, 1.0) if swatch_lab[0] > 35.0 else np.ones((h, w), dtype=np.float32)
            eff_mask = (mask_w * dark_protect).astype(np.float32)

            out_lab = img_lab.copy()
            out_lab[..., 0] = np.clip(img_lab[..., 0] * (1.0 - eff_mask) + L_tgt * eff_mask, 0.0, 100.0)
            out_lab[..., 1] = np.clip(img_lab[..., 1] * (1.0 - eff_mask) + a_tgt * eff_mask, -120.0, 120.0)
            out_lab[..., 2] = np.clip(img_lab[..., 2] * (1.0 - eff_mask) + b_tgt * eff_mask, -120.0, 120.0)

            out_rgb = lab_to_srgb_array(out_lab)
            out_rgb = np.where((mask_w <= 0.008)[..., None], rgb_arr, out_rgb)
            after_pts = out_lab[core_sel]
            if swatch_lab[0] > 35.0 and int(np.count_nonzero(after_pts[:, 0] >= max(24.0, swatch_lab[0] * 0.42))) >= 40:
                after_pts = after_pts[after_pts[:, 0] >= max(24.0, swatch_lab[0] * 0.42)]
            after_lab = (
                float(np.median(after_pts[:, 0])),
                float(np.median(after_pts[:, 1])),
                float(np.median(after_pts[:, 2])),
            )
            de_after = delta_e_2000(swatch_lab, after_lab)

            out_pil = Image.fromarray(out_rgb, mode="RGB")
            if is_rgba and alpha_orig is not None:
                out_pil = out_pil.convert("RGBA")
                out_pil.putalpha(alpha_orig)
            return out_pil, {
                "applied": True,
                "mode": "masked_swatch_match",
                "swatch_lab": [round(v, 2) for v in swatch_lab],
                "delta_e_before": round(de_before, 3),
                "delta_e_after": round(de_after, 3),
            }

    # Maske görseli yoksa Sayfa 2 üzerinde otomatik dolap segmentasyon maskesi üretip ROI / kapak-kilidi ile uygula
    auto_mask = build_cabinet_segmentation_mask(
        rgb_pil,
        swatch_lab_or_hex=swatch_lab,
        sample_boxes=sample_boxes,
    )
    if auto_mask is not None:
        m_arr = np.asarray(auto_mask, dtype=np.float32) / 255.0
        if int(np.count_nonzero(m_arr >= 0.50)) >= 120:
            matched_pil, matched_info = apply_hex_swatch_color_match_to_image(
                rgb_pil,
                swatch_or_hex,
                mask_img=auto_mask,
                sample_boxes=sample_boxes,
                strength=eff_s,
            )
            if is_rgba and alpha_orig is not None:
                matched_rgba = matched_pil.convert("RGBA")
                matched_rgba.putalpha(alpha_orig)
                return matched_rgba, {**matched_info, "mode": "auto_masked_cabinet_swatch_match"}
            return matched_pil, {**matched_info, "mode": "auto_masked_cabinet_swatch_match"}

    with tempfile.TemporaryDirectory() as tmp_d:
        tmp_in = Path(tmp_d) / "cm_in.png"
        tmp_out = Path(tmp_d) / "cm_out.png"
        rgb_pil.save(tmp_in, format="PNG")
        res = color_lock_page2_to_page1(
            tmp_in,
            page1_measured_lab=swatch_lab,
            sample_boxes=sample_boxes,
            out_path=tmp_out,
            threshold_de=0.75,
        )
        if res.get("applied") and tmp_out.exists():
            matched_pil = Image.open(tmp_out).convert("RGB")
            if is_rgba and alpha_orig is not None:
                matched_rgba = matched_pil.convert("RGBA")
                matched_rgba.putalpha(alpha_orig)
                return matched_rgba, {**res, "mode": "scene_cabinet_swatch_match"}
            return matched_pil, {**res, "mode": "scene_cabinet_swatch_match"}
        return image_pil, {**res, "mode": "scene_cabinet_swatch_match"}


def build_cabinet_segmentation_mask(
    image_pil: Image.Image,
    swatch_lab_or_hex: tuple[float, float, float] | str,
    sample_boxes: list[list[float]] | None = None,
) -> Image.Image | None:
    """Sayfa 2 sahnesinde yalnizca dolap kapaklarini izole eden yumusak L segmentasyon maskesi uretir.

    Notr beyaz/acik gri duvarlar, tavan, koyu/damarli mermer tezgah arasi ve ahsap zemin
    dislanir; boylece ColorMatch ve Local Contrast asla odaya renk sizdirmaz.
    """
    if isinstance(swatch_lab_or_hex, tuple):
        ref_lab = (float(swatch_lab_or_hex[0]), float(swatch_lab_or_hex[1]), float(swatch_lab_or_hex[2]))
    else:
        ref_lab = hex_to_lab(str(swatch_lab_or_hex))

    rgb_pil = image_pil.convert("RGB")
    w, h = rgb_pil.size
    if w < 32 or h < 32:
        return None
    rgb_arr = np.asarray(rgb_pil, dtype=np.uint8)
    img_lab = srgb_to_lab_array(rgb_arr)

    cab_lab, _pts = _sample_boxes_lab(img_lab, sample_boxes, ref_lab)
    anchor_lab = cab_lab if cab_lab is not None else ref_lab
    L_anc, a_anc, b_anc = anchor_lab
    L_ref, a_ref, b_ref = ref_lab
    ref_chroma = math.hypot(a_ref, b_ref)
    anc_chroma = math.hypot(a_anc, b_anc)
    eff_chroma = max(ref_chroma, anc_chroma)

    sigma_c = max(5.6, min(9.2, 4.8 + eff_chroma * 0.22))
    sigma_l = 18.0 if L_ref >= 72.0 else 20.0

    dc = np.hypot(img_lab[..., 1] - a_anc, img_lab[..., 2] - b_anc)
    if L_ref >= 74.0 and ref_chroma >= 4.5:
        ux = a_ref / ref_chroma
        uy = b_ref / ref_chroma
        proj = img_lab[..., 1] * ux + img_lab[..., 2] * uy
        perp = np.abs(img_lab[..., 1] * uy - img_lab[..., 2] * ux)
        in_glare_cone = (img_lab[..., 0] >= L_ref - 3.5) & (proj >= max(2.8, ref_chroma * 0.38)) & (proj <= ref_chroma * 1.25)
        dc_radial = np.hypot(perp * 1.75, np.maximum(0.0, proj - ref_chroma * 1.10))
        dc = np.where(in_glare_cone, np.minimum(dc, dc_radial), dc)

    dl = np.abs(img_lab[..., 0] - L_anc)
    w_col = np.exp(-((dc / sigma_c) ** 2)) * np.exp(-((dl / sigma_l) ** 2))

    # Notr beyaz, krem siva duvar, tavan ve acik mermer kalkanlari (duvarlarda kumlanma/leke olusumunu onler)
    pix_chroma = np.hypot(img_lab[..., 1], img_lab[..., 2])
    if ref_chroma >= 4.2:
        min_c = max(2.2, min(6.8, ref_chroma * 0.46))
        c_ramp = max(1.8, min(3.8, eff_chroma * 0.30))
        wall_L = 74.0 if L_ref < 82.0 else 80.0
        neutral_shield = np.where(img_lab[..., 0] >= wall_L, np.clip((pix_chroma - min_c) / c_ramp, 0.0, 1.0), 1.0)
        w_col = w_col * neutral_shield
    if L_ref < 92.0:
        w_col = w_col * np.clip((94.4 - img_lab[..., 0]) / 2.2, 0.0, 1.0)

    # Zayif kenar/siva gurultulerini maske disinda tut
    w_col = np.where(w_col < 0.16, 0.0, w_col)
    raw_u8 = np.clip(w_col * 255.0, 0.0, 255.0).astype(np.uint8)
    mask_im = Image.fromarray(raw_u8, mode="L")
    # Siva/duvar noktasal gurultulerini acma (opening) filtresi ile temizle, kapak kenarlarini yumusak tut
    mask_im = mask_im.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1.4))
    return mask_im


def apply_masked_local_groove_contrast(
    image_pil: Image.Image,
    mask_img: Image.Image | Path | str,
    target_hex: str = "",
    strength: float | None = None,
) -> tuple[Image.Image, dict]:
    """Acik/pastel kapaklarda yalnizca maske icindeki derin CNC derzlerini kumlanma olmadan netlestirir.

    32-bit kayan nokta (float32) taban haritasi ve puruz deadband egri gecisi kullanir:
    duz boya yuzeylerindeki mikro-dokuya/kuma (%0 kumlanma) ve duvarlara dokunmaz, yalnizca gercek
    derin derz golgelerini yumusakca belirginlestirir.
    """
    if target_hex and not is_light_color(target_hex):
        return image_pil, {"applied": False, "reason": "not_light_color"}

    eff_s = max(
        0.0,
        min(
            0.55,
            float(strength if strength is not None else LIGHT_COLOR_CONFIG.get("comfy_local_contrast_strength", 0.22)),
        ),
    )
    if eff_s <= 0.02:
        return image_pil, {"applied": False, "reason": "strength_zero"}

    if isinstance(mask_img, Image.Image):
        m_pil = mask_img.convert("L")
    else:
        mp = Path(mask_img)
        if not mp.exists():
            return image_pil, {"applied": False, "reason": "missing_mask"}
        loaded = Image.open(mp)
        m_pil = loaded.getchannel("A") if loaded.mode in {"RGBA", "LA"} else loaded.convert("L")

    is_rgba = image_pil.mode == "RGBA"
    alpha_orig = image_pil.getchannel("A") if is_rgba else None
    rgb_pil = image_pil.convert("RGB")
    w, h = rgb_pil.size
    if m_pil.size != (w, h):
        m_pil = m_pil.resize((w, h), Image.Resampling.BILINEAR)

    mask_w = (np.asarray(m_pil, dtype=np.float32) / 255.0).clip(0.0, 1.0)
    mask_w = np.where(mask_w < 0.10, 0.0, mask_w).astype(np.float32)
    core_sel = mask_w >= 0.50
    if int(np.count_nonzero(core_sel)) < 80:
        return image_pil, {"applied": False, "reason": "empty_mask"}

    rgb_arr = np.asarray(rgb_pil, dtype=np.uint8)
    img_lab = srgb_to_lab_array(rgb_arr)
    L_orig = img_lab[..., 0].astype(np.float32)

    # Saf 32-bit float alt-frekans taban haritasi (8-bit kuantizasyon banding ve cizirtiyi %100 onler)
    ds = max(4.0, min(14.0, min(w, h) / 110.0))
    bw = max(16, int(round(w / ds)))
    bh = max(16, int(round(h / ds)))
    l_small = np.asarray(Image.fromarray(L_orig, mode="F").resize((bw, bh), Image.Resampling.BILINEAR), dtype=np.float32)
    for _ in range(3):
        p = np.pad(l_small, 1, mode="edge")
        l_small = (
            p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:]
            + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
            + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
        ) / 9.0
    L_base = np.asarray(Image.fromarray(l_small, mode="F").resize((w, h), Image.Resampling.BICUBIC), dtype=np.float32)
    L_detail = L_orig - L_base

    # Yumusak deadband (coring): mikro-noise/doku (|L_detail| <= 0.85 L*) 1.0x korunur,
    # yalniz gercek derin CNC derzleri puruzsuz C1 egriyle belirginlestirilir (kumlanma uretmez)
    neg_depth = np.maximum(0.0, -L_detail)
    t_ramp = np.clip((neg_depth - 0.85) / 1.40, 0.0, 1.0)
    smooth_gate = t_ramp * t_ramp * (3.0 - 2.0 * t_ramp)
    groove_gain = 1.0 + (0.95 * eff_s) * smooth_gate
    L_enh = L_base + np.clip(L_detail * groove_gain, -18.0, 12.0)

    # Genel kapak rengini/parlakligini kilitle: yalniz duz yuzey (smooth_gate==0) piksellerini koru
    flat_core = core_sel & (smooth_gate <= 0.01) & (L_orig >= 24.0)
    if int(np.count_nonzero(flat_core)) >= 40:
        mean_drift = float(np.median(L_enh[flat_core] - L_orig[flat_core]))
        L_enh = L_enh - mean_drift

    target_l = float(hex_to_lab(target_hex)[0]) if target_hex else float(np.median(L_orig[core_sel]))
    L_cap = min(94.8, target_l + 3.2) if target_l >= 70.0 else 95.5
    L_enh = np.where(L_enh > L_cap, L_cap + (L_enh - L_cap) * 0.25, L_enh)
    L_enh = np.clip(L_enh, 0.0, 100.0)

    # Koyu kulp/golge icini ezme; yalniz maske ve derin derz icinde uygula (duz yuzeyde 0 mudahale -> 0 kumlanma)
    hw_guard = np.clip((L_orig - 14.0) / 14.0, 0.20, 1.0)
    eff_mask = (mask_w * hw_guard * smooth_gate).astype(np.float32)

    preserve_2d = (mask_w <= 0.008) | (smooth_gate <= 0.001)
    out_lab = img_lab.copy()
    L_final = np.where(preserve_2d, L_orig, np.clip(L_orig * (1.0 - eff_mask) + L_enh * eff_mask, 0.0, 100.0))
    out_lab[..., 0] = L_final
    # Maske disindaki VE duz panel piksellerini bit-duzeyinde koru
    out_rgb = lab_to_srgb_array(out_lab)
    out_rgb = np.where(preserve_2d[..., None], rgb_arr, out_rgb)

    groove_before = float(np.percentile(L_orig[core_sel], 96) - np.percentile(L_orig[core_sel], 3))
    groove_after = float(np.percentile(L_final[core_sel], 96) - np.percentile(L_final[core_sel], 3))

    out_pil = Image.fromarray(out_rgb, mode="RGB")
    if is_rgba and alpha_orig is not None:
        out_pil = out_pil.convert("RGBA")
        out_pil.putalpha(alpha_orig)
    return out_pil, {
        "applied": True,
        "groove_span_before": round(groove_before, 2),
        "groove_span_after": round(groove_after, 2),
    }


class ComfyUnavailableError(RuntimeError):
    """ComfyUI sunucusu çevrimdışı veya Flux/ControlNet modelleri eksik."""


class ComfyPromptError(RuntimeError):
    """ComfyUI /prompt uç noktası düğüm veya şema doğrulama hatası."""


def check_server_online(server_url: str, timeout: float = 5.0) -> dict:
    try:
        res = requests.get(f"{server_url}/system_stats", timeout=timeout)
        res.raise_for_status()
        return res.json()
    except Exception as exc:
        raise ComfyUnavailableError(
            f"ComfyUI sunucusuna ({server_url}) bağlanılamadı: {exc}. "
            "Lütfen RTX 5070 Ti yerel ComfyUI penceresinin (port 8188) açık olduğundan emin olun."
        ) from exc


def get_object_info(server_url: str) -> dict:
    res = requests.get(f"{server_url}/object_info", timeout=20)
    res.raise_for_status()
    return res.json()


def pick_available_choice(candidates: list[str], available_choices: list[str]) -> str:
    avail_map = {c.lower(): c for c in available_choices}
    for cand in candidates:
        if not cand:
            continue
        if cand in available_choices:
            return cand
        if cand.lower() in avail_map:
            return avail_map[cand.lower()]
        # Alt klasör farkını yoksayarak dosya adına göre eşleştir
        cand_base = Path(cand).name.lower()
        for choice in available_choices:
            if Path(choice).name.lower() == cand_base:
                return choice
    return available_choices[0] if available_choices else ""


def extract_node_choices(object_info: dict, node_name: str, input_key: str) -> list[str]:
    node = object_info.get(node_name) or {}
    req = (node.get("input") or {}).get("required") or {}
    opt = (node.get("input") or {}).get("optional") or {}
    spec = req.get(input_key) or opt.get(input_key)
    choices, _ = _extract_input_choices(spec)
    return choices


def upload_image(server_url: str, filepath: Path, dest_name: str) -> str:
    safe_dest = _sanitize_comfy_upload_name(dest_name, fallback=filepath.name)
    with open(filepath, "rb") as f:
        res = requests.post(
            f"{server_url}/upload/image",
            files={"image": (safe_dest, f, "image/png" if filepath.suffix.lower() == ".png" else "image/jpeg")},
            data={"overwrite": "true"},
            timeout=30,
        )
    res.raise_for_status()
    data = res.json() if res.content else {}
    saved_name = str(data.get("name") or safe_dest)
    subfolder = str(data.get("subfolder") or "").strip("/")
    return f"{subfolder}/{saved_name}" if subfolder else saved_name


def free_vram(server_url: str) -> None:
    try:
        requests.post(
            f"{server_url}/free",
            json={"unload_models": True, "free_memory": True},
            timeout=15,
        )
    except Exception as exc:
        print(f"[ComfyUI] VRAM /free uyarısı: {exc}")


def build_prompt_text(meta: dict, use_precomp: bool = True) -> tuple[str, str]:
    series_name = str(meta.get("series_name") or "").strip().lower()
    series_group = str(meta.get("series_group") or "").strip().lower()
    color_name = meta.get("color_name", "Soft Gri")
    color_hex = meta.get("color_hex", "#D8DCE0")
    finishes = meta.get("finishes") or {}
    handle_style = str(meta.get("handle_style") or "none").strip().lower()
    if finishes.get("parlak"):
        finish_desc = "ultra-smooth high-gloss mirror lacquered finish with subtle crisp showroom reflections"
    elif finishes.get("hareli"):
        finish_desc = "fine vertical woodgrain textured membrane finish with warm organic depth"
    else:
        finish_desc = "velvety matte soft-touch membrane lacquered finish with refined diffused daylight"

    if handle_style == "minimal_bar":
        handle_desc = "with ultra-slim minimalist brushed satin handles placed neatly on door edges"
    elif handle_style == "classic_knob":
        handle_desc = "with subtle refined satin brass cabinet knobs"
    else:
        handle_desc = "completely handleless clean architectural fronts with zero protruding hardware"

    profile_hint = ""
    if "tarama" in series_name or "tarama" in series_group:
        profile_hint = "Preserve fine vertical fluted CNC tarama grooves strictly along the Canny and Depth lines. "
    elif any("cam" in str(it.get("variation_type", "")) for it in (meta.get("items") or [])):
        profile_hint = "Preserve crisp CNC perimeter frames and keep interior glass vitrine shelves/dishes transparent and untouched. "

    if use_precomp:
        positive = (
            f"Photorealistic architectural interior kitchen photograph. {profile_hint}"
            f"Preserve the exact 3D CNC-routed cabinet door geometry, exact bevel depth, exact Canny groove lines, "
            f"and uniform {color_name} ({color_hex}) surface tone inside the masked areas; seamlessly harmonize natural showroom daylight, "
            f"soft realistic ambient occlusion contact shadows in door gaps and corners, and authentic {finish_desc} "
            f"material response ({handle_desc}). Keep marble/stone countertop, backsplash, oven, chandelier, stools, walls, "
            f"and glass cabinet interior shelves 100% unchanged. 8k architectural photography, razor-sharp crisp edges."
        )
    else:
        positive = (
            f"Photorealistic architectural interior kitchen photograph. {profile_hint}"
            f"Inside the masked cabinet door areas only, precision 3D CNC-routed kitchen cabinet doors in solid {color_name} "
            f"(exact tone {color_hex}), {finish_desc} ({handle_desc}), crisp carved perimeter bevel frames and recessed panels matching Depth & Canny maps, "
            f"natural ambient occlusion and soft showroom shadows seamlessly integrated with countertops and walls. "
            f"8k UHD architectural digest photography, sharp edges, zero distortions."
        )
    negative = (
        "text, watermark, logo, distorted cabinet geometry, warped straight lines, diagonal shading streaks, "
        "changing walls, changing countertop, changing oven, changing chandelier, extra handles, double moldings, "
        "blurry grooves, plastic sticker look, low resolution, artifacts"
    )
    return positive, negative


def build_flux_controlnet_inpaint_workflow(
    room_img_name: str,
    mask_img_name: str,
    depth_img_name: str,
    canny_img_name: str,
    meta: dict,
    object_info: dict,
    seed: int = 202601,
    use_precomp: bool = True,
    swatch_img_name: str | None = None,
    enable_color_match: bool | None = None,
) -> dict:
    """ComfyUI'daki kurulu Flux.1 Dev (FP8) ve ControlNet modellerine göre dinamik API grafiğini kurar."""
    positive_prompt, negative_prompt = build_prompt_text(meta, use_precomp=use_precomp)

    unets = extract_node_choices(object_info, "UNETLoader", "unet_name")
    ckpts = extract_node_choices(object_info, "CheckpointLoaderSimple", "ckpt_name")
    clips = extract_node_choices(object_info, "DualCLIPLoader", "clip_name1")
    vaes = extract_node_choices(object_info, "VAELoader", "vae_name")
    controlnets = extract_node_choices(object_info, "ControlNetLoader", "control_net_name")

    has_union_setter = "SetUnionControlNetType" in object_info
    has_flux_unet = any("flux" in u.lower() for u in unets)
    flux_ckpts = [c for c in ckpts if "flux" in c.lower()]
    use_split_flux = bool(has_flux_unet and clips and vaes)

    wf: dict = {}

    if use_split_flux:
        unet_name = pick_available_choice(COMFY_CONFIG["unet_candidates"], unets)
        clip_l_name = pick_available_choice(COMFY_CONFIG["clip_l_candidates"], clips)
        t5_name = pick_available_choice(COMFY_CONFIG["t5_candidates"], clips)
        vae_name = pick_available_choice(COMFY_CONFIG["vae_candidates"], vaes)
        wf["1"] = {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": unet_name, "weight_dtype": "fp8_e4m3fn"},
        }
        wf["2"] = {
            "class_type": "DualCLIPLoader",
            "inputs": {"clip_name1": clip_l_name, "clip_name2": t5_name, "type": "flux"},
        }
        wf["3"] = {"class_type": "VAELoader", "inputs": {"vae_name": vae_name}}
        model_ref, clip_ref, vae_ref = ["1", 0], ["2", 0], ["3", 0]
    elif flux_ckpts:
        ckpt_name = pick_available_choice(COMFY_CONFIG["checkpoint_candidates"], flux_ckpts)
        wf["1"] = {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt_name}}
        model_ref, clip_ref, vae_ref = ["1", 0], ["1", 1], ["1", 2]
    else:
        raise ComfyUnavailableError(
            "ComfyUI içinde Flux.1 Dev (FP8) UNET/Checkpoint modeli bulunamadı. "
            "Lütfen '1_KURULUM_KATALOG_FABRIKASI.bat' ile modelleri kurun."
        )

    # Girdiler: Oda şablonu, beyaz-siyah dolap maskesi, Blender Depth & Canny haritaları
    wf["10"] = {"class_type": "LoadImage", "inputs": {"image": room_img_name}}
    wf["11"] = {"class_type": "LoadImage", "inputs": {"image": mask_img_name}}
    wf["12"] = {"class_type": "LoadImage", "inputs": {"image": depth_img_name}}
    wf["13"] = {"class_type": "LoadImage", "inputs": {"image": canny_img_name}}

    # Maskeyi beyaz piksel yoğunluğundan okuyup oda boyuna hizala
    wf["14"] = {"class_type": "ImageToMask", "inputs": {"image": ["11", 0], "channel": "red"}}
    wf["15"] = {
        "class_type": "GrowMask",
        "inputs": {"mask": ["14", 0], "expand": 2, "tapered_corners": True},
    }

    # Prompt kodlama
    wf["20"] = {"class_type": "CLIPTextEncode", "inputs": {"text": positive_prompt, "clip": clip_ref}}
    wf["21"] = {"class_type": "CLIPTextEncode", "inputs": {"text": negative_prompt, "clip": clip_ref}}

    if "FluxGuidance" in object_info:
        wf["22"] = {
            "class_type": "FluxGuidance",
            "inputs": {"conditioning": ["20", 0], "guidance": COMFY_CONFIG["flux_guidance"]},
        }
        pos_cond_ref = ["22", 0]
    else:
        pos_cond_ref = ["20", 0]
    neg_cond_ref = ["21", 0]

    # Maskeli İnşaat / Inpaint Koşullandırma
    if "InpaintModelConditioning" in object_info:
        wf["25"] = {
            "class_type": "InpaintModelConditioning",
            "inputs": {
                "positive": pos_cond_ref,
                "negative": neg_cond_ref,
                "vae": vae_ref,
                "pixels": ["10", 0],
                "mask": ["15", 0],
                "noise_mask": True,
            },
        }
        pos_cond_ref = ["25", 0]
        neg_cond_ref = ["25", 1]
        latent_ref = ["25", 2]
    else:
        wf["25"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["10", 0], "vae": vae_ref}}
        wf["26"] = {
            "class_type": "SetLatentNoiseMask",
            "inputs": {"samples": ["25", 0], "mask": ["15", 0]},
        }
        latent_ref = ["26", 0]

    # ControlNet Depth & Canny Düğümleri
    if controlnets:
        depth_cn_name = pick_available_choice(COMFY_CONFIG["depth_controlnet_candidates"], controlnets)
        canny_cn_name = pick_available_choice(COMFY_CONFIG["canny_controlnet_candidates"], controlnets)

        wf["30"] = {"class_type": "ControlNetLoader", "inputs": {"control_net_name": depth_cn_name}}
        depth_cn_ref = ["30", 0]
        if has_union_setter and "union" in depth_cn_name.lower():
            wf["31"] = {
                "class_type": "SetUnionControlNetType",
                "inputs": {"control_net": depth_cn_ref, "type": "depth"},
            }
            depth_cn_ref = ["31", 0]

        wf["32"] = {
            "class_type": "ControlNetApplyAdvanced",
            "inputs": {
                "positive": pos_cond_ref,
                "negative": neg_cond_ref,
                "control_net": depth_cn_ref,
                "image": ["12", 0],
                "strength": COMFY_CONFIG["depth_strength"],
                "start_percent": 0.0,
                "end_percent": 0.85,
                "vae": vae_ref,
            },
        }
        pos_cond_ref, neg_cond_ref = ["32", 0], ["32", 1]

        wf["35"] = {"class_type": "ControlNetLoader", "inputs": {"control_net_name": canny_cn_name}}
        canny_cn_ref = ["35", 0]
        if has_union_setter and "union" in canny_cn_name.lower():
            wf["36"] = {
                "class_type": "SetUnionControlNetType",
                "inputs": {"control_net": canny_cn_ref, "type": "canny/lineart/anime_lineart/mlsd"},
            }
            canny_cn_ref = ["36", 0]

        wf["37"] = {
            "class_type": "ControlNetApplyAdvanced",
            "inputs": {
                "positive": pos_cond_ref,
                "negative": neg_cond_ref,
                "control_net": canny_cn_ref,
                "image": ["13", 0],
                "strength": COMFY_CONFIG["canny_strength"],
                "start_percent": 0.0,
                "end_percent": 0.80,
                "vae": vae_ref,
            },
        }
        pos_cond_ref, neg_cond_ref = ["37", 0], ["37", 1]
    else:
        print("[ComfyUI UYARI] ControlNet ağırlığı bulunamadı, yalnızca maskeli inpaint ile devam ediliyor.")

    effective_denoise = float(COMFY_CONFIG.get("precomp_denoise", 0.44)) if use_precomp else float(COMFY_CONFIG["denoise"])
    wf["40"] = {
        "class_type": "KSampler",
        "inputs": {
            "seed": seed,
            "steps": COMFY_CONFIG["steps"],
            "cfg": COMFY_CONFIG["cfg"],
            "sampler_name": COMFY_CONFIG["sampler_name"],
            "scheduler": COMFY_CONFIG["scheduler"],
            "denoise": effective_denoise,
            "model": model_ref,
            "positive": pos_cond_ref,
            "negative": neg_cond_ref,
            "latent_image": latent_ref,
        },
    }

    wf["50"] = {"class_type": "VAEDecode", "inputs": {"samples": ["40", 0], "vae": vae_ref}}
    final_img_ref: list = ["50", 0]
    cm_active = bool(COMFY_CONFIG.get("enable_hex_color_match", True)) if enable_color_match is None else bool(enable_color_match)
    if cm_active and swatch_img_name:
        final_img_ref = attach_hex_color_match_nodes(
            wf,
            object_info,
            target_img_ref=final_img_ref,
            swatch_img_name=swatch_img_name,
            mask_ref=["15", 0],
            strength=0.35,
            node_base_id=70,
        )
    wf["60"] = {
        "class_type": "SaveImage",
        "inputs": {"filename_prefix": f"katalog_{meta.get('model_code', 'seri')}", "images": final_img_ref},
    }
    return wf


def execute_workflow_and_download(server_url: str, workflow: dict, timeout_sec: int = 600) -> bytes:
    client_id = str(uuid.uuid4())
    ws_url = server_url.replace("https://", "wss://").replace("http://", "ws://") + f"/ws?clientId={client_id}"

    ws = websocket.create_connection(ws_url, timeout=30) if websocket is not None else None
    try:
        resp = requests.post(
            f"{server_url}/prompt",
            json={"prompt": workflow, "client_id": client_id},
            timeout=30,
        )
        if resp.status_code >= 400:
            detail = ""
            try:
                err_json = resp.json()
                detail = json.dumps(
                    {"error": err_json.get("error"), "node_errors": err_json.get("node_errors")},
                    ensure_ascii=False,
                )[:700]
            except Exception:
                detail = (resp.text or "")[:400].strip()
            raise ComfyPromptError(f"ComfyUI /prompt doğrulama hatası ({server_url}, HTTP {resp.status_code}): {detail}")
        prompt_id = resp.json()["prompt_id"]
        deadline = time.time() + timeout_sec

        while time.time() < deadline:
            if ws is None:
                time.sleep(1.5)
                hist = requests.get(f"{server_url}/history/{prompt_id}", timeout=10).json()
                if prompt_id in hist:
                    st_info = (hist.get(prompt_id) or {}).get("status") or {}
                    if st_info.get("status_str") == "error":
                        raise RuntimeError(f"ComfyUI çalıştırma hatası: {st_info}")
                    break
                continue
            ws.settimeout(15)
            try:
                raw = ws.recv()
            except Exception as exc:
                ws_timeout_cls = getattr(websocket, "WebSocketTimeoutException", TimeoutError)
                if not isinstance(exc, (ws_timeout_cls, TimeoutError)):
                    raise
                # Yedek geçmiş kontrolü
                hist = requests.get(f"{server_url}/history/{prompt_id}", timeout=10).json()
                if prompt_id in hist:
                    break
                continue

            if isinstance(raw, str):
                msg = json.loads(raw)
                mtype = msg.get("type")
                data = msg.get("data") or {}
                if mtype == "executing" and data.get("node") is None and data.get("prompt_id") == prompt_id:
                    break
                if mtype == "execution_error" and data.get("prompt_id") == prompt_id:
                    raise RuntimeError(f"ComfyUI çalıştırma hatası: {data.get('exception_message')}")
    finally:
        if ws is not None:
            ws.close()

    hist_resp = requests.get(f"{server_url}/history/{prompt_id}", timeout=20)
    hist_resp.raise_for_status()
    outputs = (hist_resp.json().get(prompt_id) or {}).get("outputs") or {}
    for node_out in outputs.values():
        imgs = node_out.get("images") or []
        if imgs:
            first = imgs[0]
            q = urllib.parse.urlencode({
                "filename": first["filename"],
                "subfolder": first.get("subfolder", ""),
                "type": first.get("type", "output"),
            })
            img_res = requests.get(f"{server_url}/view?{q}", timeout=60)
            img_res.raise_for_status()
            return img_res.content

    raise RuntimeError("ComfyUI çıktı görseli üretmedi.")


def composite_masked_pixels(room_path: Path, mask_path: Path, generated_bytes: bytes, out_path: Path) -> None:
    """Tezgâh, duvar, avize ve aksesuarların bit-düzeyinde korunması için yalnızca maskeli alanı yumuşak harmanlar."""
    base_img = Image.open(room_path).convert("RGB")
    gen_img = Image.open(io.BytesIO(generated_bytes)).convert("RGB")
    if gen_img.size != base_img.size:
        gen_img = gen_img.resize(base_img.size, Image.Resampling.LANCZOS)

    mask_img = Image.open(mask_path).convert("L")
    if mask_img.size != base_img.size:
        mask_img = mask_img.resize(base_img.size, Image.Resampling.NEAREST)

    blur_px = int(COMFY_CONFIG.get("mask_blur_px", 3))
    if blur_px > 0:
        mask_img = mask_img.filter(ImageFilter.GaussianBlur(radius=blur_px))

    final_img = Image.composite(gen_img, base_img, mask_img)
    final_img.save(out_path, format="PNG", optimize=True)


def run_comfy_scene_generation(
    series_json_path: Path,
    out_dir: Path,
    server_url: str | None = None,
    enable_color_match: bool | None = None,
) -> Path:
    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    room = meta.get("room_assets") or {}
    room_path = Path(room.get("image_path", ""))
    template_mask_path = Path(room.get("mask_path", ""))
    precomp_path = out_dir / "kitchen_precomp.png"
    door_mask_path = out_dir / "door_mask.png"
    depth_path = out_dir / "depth_map.png"
    canny_path = out_dir / "canny_map.png"
    out_kitchen = out_dir / "kitchen_scene.png"

    use_precomp = precomp_path.exists()
    input_room_path = precomp_path if use_precomp else room_path
    active_mask_path = door_mask_path if door_mask_path.exists() else template_mask_path

    if not room_path.exists() or not active_mask_path.exists():
        raise FileNotFoundError(f"Mutfak şablonu veya maske eksik: {room_path} / {active_mask_path}")
    if not depth_path.exists() or not canny_path.exists():
        raise FileNotFoundError(f"Blender ControlNet haritaları eksik: {depth_path} / {canny_path}")

    url = (server_url or COMFY_CONFIG["server_url"]).rstrip("/")
    check_server_online(url)
    object_info = get_object_info(url)

    cm_active = bool(COMFY_CONFIG.get("enable_hex_color_match", True)) if enable_color_match is None else bool(enable_color_match)
    target_hex = str(meta.get("color_hex") or "#D8DCE0").strip()
    tmp_swatch_path = out_dir / f".tmp_swatch_{uuid.uuid4().hex[:8]}.png"

    prefix = f"kcf_{meta.get('series_slug', 'seri')}_"
    try:
        room_up = upload_image(url, input_room_path, f"{prefix}room{input_room_path.suffix}")
        mask_up = upload_image(url, active_mask_path, f"{prefix}mask.png")
        depth_up = upload_image(url, depth_path, f"{prefix}depth.png")
        canny_up = upload_image(url, canny_path, f"{prefix}canny.png")

        swatch_im = None
        swatch_up: str | None = None
        if cm_active:
            swatch_im, _ = generate_hex_swatch_image(target_hex, tmp_swatch_path)
            swatch_up = upload_image(url, tmp_swatch_path, f"{prefix}swatch.png")

        workflow = build_flux_controlnet_inpaint_workflow(
            room_img_name=room_up,
            mask_img_name=mask_up,
            depth_img_name=depth_up,
            canny_img_name=canny_up,
            meta=meta,
            object_info=object_info,
            seed=202601 + int(meta.get("page_left_number", 6)),
            use_precomp=use_precomp,
            swatch_img_name=swatch_up,
            enable_color_match=cm_active,
        )
        mode_note = "3B Ön-Giydirme + Düşük Denoise Işık Kaynaştırma" if use_precomp else "Klasik Maskeli Inpaint"
        print(f"[ComfyUI] {meta['model_code']} için Flux.1 Dev (FP8) + ControlNet başlatıldı ({mode_note})...")
        try:
            raw_bytes = execute_workflow_and_download(url, workflow, timeout_sec=COMFY_CONFIG["timeout_sec"])
        except ComfyPromptError as cp_exc:
            if not (cm_active and swatch_up):
                raise
            print(f"[ComfyUI-Bilgi] Opsiyonel ColorMatch düğümü atlanıp Python maskeli renk kilidine devrediliyor: {cp_exc}")
            workflow = build_flux_controlnet_inpaint_workflow(
                room_img_name=room_up,
                mask_img_name=mask_up,
                depth_img_name=depth_up,
                canny_img_name=canny_up,
                meta=meta,
                object_info=object_info,
                seed=202601 + int(meta.get("page_left_number", 6)),
                use_precomp=use_precomp,
                swatch_img_name=None,
                enable_color_match=False,
            )
            raw_bytes = execute_workflow_and_download(url, workflow, timeout_sec=COMFY_CONFIG["timeout_sec"])
        if cm_active and swatch_im is not None:
            raw_pil = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
            matched_pil, cm_res = apply_hex_swatch_color_match_to_image(
                raw_pil,
                swatch_im,
                mask_img=active_mask_path,
            )
            if is_light_color(target_hex):
                matched_pil, lc_res = apply_masked_local_groove_contrast(
                    matched_pil,
                    active_mask_path,
                    target_hex=target_hex,
                )
                if lc_res.get("applied"):
                    print(
                        f"[ComfyUI-LocalContrast] Maskeli derz netleştirme ({target_hex}): "
                        f"dL {lc_res.get('groove_span_before')} -> {lc_res.get('groove_span_after')}"
                    )
            if cm_res.get("applied") or is_light_color(target_hex):
                buf = io.BytesIO()
                matched_pil.save(buf, format="PNG")
                raw_bytes = buf.getvalue()
                if cm_res.get("applied"):
                    print(
                        f"[ComfyUI-HexMatch] Maskeli kapak renk eşleme ({target_hex}): "
                        f"dE {cm_res.get('delta_e_before')} -> {cm_res.get('delta_e_after')}"
                    )
        composite_masked_pixels(room_path, active_mask_path, raw_bytes, out_kitchen)
        (out_dir / "comfy_raw_kitchen.png").write_bytes(raw_bytes)
        print(f"[ComfyUI] Sanal mutfak sahnesi kaydedildi: {out_kitchen}")
        return out_kitchen
    finally:
        tmp_swatch_path.unlink(missing_ok=True)
        # RTX 5070 Ti (16GB VRAM) belleğini sıradaki seri için temizle
        free_vram(url)


def _inspect_qwen_nodes(object_info: dict) -> dict | None:
    """ComfyUI üzerinde Qwen-Image-Edit-2509 düğüm ve model adlarını tespit eder."""
    required_nodes = (
        "UnetLoaderGGUF",
        "CLIPLoader",
        "VAELoader",
        "TextEncodeQwenImageEditPlus",
        "ModelSamplingAuraFlow",
        "CFGNorm",
    )
    if not all(k in object_info for k in required_nodes):
        return None
    unets = extract_node_choices(object_info, "UnetLoaderGGUF", "unet_name")
    clips = extract_node_choices(object_info, "CLIPLoader", "clip_name")
    vaes = extract_node_choices(object_info, "VAELoader", "vae_name")
    unet = next((u for u in unets if "qwen-image-edit" in u.lower()), next(iter(unets), ""))
    clip = next((c for c in clips if "qwen" in c.lower()), next(iter(clips), ""))
    vae = next((v for v in vaes if "qwen" in v.lower()), next(iter(vaes), ""))
    if not (unet and clip and vae):
        return None
    lightning_lora = ""
    if "LoraLoaderModelOnly" in object_info:
        loras = extract_node_choices(object_info, "LoraLoaderModelOnly", "lora_name")
        lightning_lora = next(
            (l for l in loras if "qwen-image-edit" in l.lower() and "lightning" in l.lower()),
            next((l for l in loras if "lightning" in l.lower() and "qwen" in l.lower()), ""),
        )
    return {
        "unet": unet,
        "clip": clip,
        "vae": vae,
        "lightning_lora": lightning_lora,
        "has_kontext_scale": "FluxKontextImageScale" in object_info,
        "has_sharpen": "ImageSharpen" in object_info,
    }


def _inspect_upscale_nodes(object_info: dict) -> dict | None:
    """ComfyUI üzerinde neural upscale modeli (4x-UltraSharp / RealESRGAN vb.) varsa döndürür."""
    if "UpscaleModelLoader" not in object_info or "ImageUpscaleWithModel" not in object_info:
        return None
    models = extract_node_choices(object_info, "UpscaleModelLoader", "model_name")
    if not models:
        return None
    picked = pick_available_choice(COMFY_PRINT_ENHANCE_CONFIG.get("upscale_model_candidates", []), models)
    if not picked:
        return None
    return {"upscale_model": picked, "has_sharpen": "ImageSharpen" in object_info}


def _resolve_item_finishes_for_relight(item: dict | None, meta: dict) -> dict:
    base = dict(meta.get("finishes") or {})
    if not isinstance(item, dict):
        return base
    if isinstance(item.get("finishes"), dict):
        return dict(item["finishes"])
    fin_mode = str(item.get("finish") or "").strip().lower()
    if fin_mode == "parlak":
        return {"parlak": True, "soft_touch": False, "hareli": False}
    if fin_mode == "hareli":
        return {"parlak": False, "soft_touch": False, "hareli": True}
    if fin_mode == "soft_touch":
        return {"parlak": False, "soft_touch": True, "hareli": False}
    return base


def _is_multi_color_catalog(meta: dict, items: list[dict] | None) -> bool:
    """Şablon B1/B2/B3/C2/D1 veya birden fazla renk içeren sayfalarda her modelin kendi rengini korur."""
    t = str(meta.get("template_type") or "A1").strip().upper()
    t = {"A": "A1", "B": "B1", "C": "C1", "D": "D1"}.get(t, t)
    if t in {"B1", "B2", "B3", "C2", "D1"}:
        return True
    hexes = {
        str(it.get("color_hex") or "").strip().upper()
        for it in (items or [])
        if isinstance(it, dict) and str(it.get("color_hex") or "").strip()
    }
    return len(hexes) > 1


def build_page1_studio_relight_prompt(meta: dict, single_piece: bool = True, item: dict | None = None) -> str:
    color_name = str((item or {}).get("color_name") or meta.get("color_name") or "Soft Gri").strip()
    color_hex = str((item or {}).get("color_hex") or meta.get("color_hex") or "#D8DCE0").strip()
    finishes = _resolve_item_finishes_for_relight(item, meta)
    if finishes.get("parlak"):
        finish_desc = "refined high-gloss lacquered surface with smooth controlled specular bevel highlights"
    elif finishes.get("hareli"):
        finish_desc = "authentic subtle woodgrain membrane finish with gentle even groove shadow depth"
    else:
        finish_desc = "silky velvety matte soft-touch lacquered membrane finish with ZERO harsh white glare or blown-out specular highlights"

    subject = "the single cabinet door model" if single_piece else "the cabinet door models"
    return (
        f"Ultra-clean commercial studio product photography relighting of {subject} centered on a pure white (#FFFFFF) backdrop. "
        f"STRICT 100% GEOMETRY LOCK: Do NOT alter, reshape, add, or remove ANY door perimeter, CNC profile ridge count, inner cove, fluted groove, arch curve, "
        f"or glazed frame cutout. Keep proportions and crisp straight edges 100% identical. "
        f"SOFT DIFFUSED STUDIO LIGHTING ONLY: Wrap the door in gentle, even, large-softbox studio daylight from upper-left with smooth velvety midtones, "
        f"delicate natural ambient occlusion inside stepped grooves, and NO harsh bright white blown-out bevel highlights. "
        f"Keep completely uniform, even studio illumination across the full height from the very top edge to the very bottom edge with ZERO dark vignette, ZERO top/bottom light falloff, and ZERO cast shadows staining the door face. "
        f"Maintain authentic {finish_desc} in exact uniform {color_name} ({color_hex}) color tone across the entire door. "
        f"Zero text, zero labels, zero extra objects, spotless pure white studio background."
    )


def build_qwen_studio_relight_workflow(
    img_name: str,
    prompt_text: str,
    qwen_info: dict,
    seed: int = 202611,
    denoise: float = 0.22,
    steps: int = 14,
    cfg: float = 2.2,
    prefix: str = "kcf_relight",
    target_size: tuple[int, int] | None = None,
    object_info: dict | None = None,
    use_lightning: bool = True,
) -> dict:
    """Qwen-Image-Edit-2509 üzerinde düşük denoise ile yumuşak stüdyo ışık/doku grafiği kurar."""
    wf: dict = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": qwen_info["unet"]}},
        "6": {"class_type": "CLIPLoader", "inputs": {"clip_name": qwen_info["clip"], "type": "qwen_image", "device": "default"}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": qwen_info["vae"]}},
        "8": {"class_type": "LoadImage", "inputs": {"image": img_name}},
    }

    if use_lightning and qwen_info.get("lightning_lora"):
        wf["2"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": ["1", 0],
                "lora_name": qwen_info["lightning_lora"],
                "strength_model": 1.0,
            },
        }
        model_src = ["2", 0]
        eff_steps = 8
        eff_cfg = 1.0
        eff_denoise = max(float(denoise), 0.28)
    else:
        model_src = ["1", 0]
        eff_steps = int(steps)
        eff_cfg = float(cfg)
        eff_denoise = float(denoise)

    if target_size and object_info and "ImageScale" in object_info:
        wf["10"] = {
            "class_type": "ImageScale",
            "inputs": {
                "image": ["8", 0],
                "upscale_method": "lanczos",
                "width": int(target_size[0]),
                "height": int(target_size[1]),
                "crop": "disabled",
            },
        }
        cond_img_ref = ["8", 0]
    elif qwen_info.get("has_kontext_scale"):
        wf["10"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": ["8", 0]}}
        cond_img_ref = ["10", 0]
    else:
        wf["10"] = {"class_type": "ImageScale", "inputs": {"image": ["8", 0], "upscale_method": "lanczos", "width": 1024, "height": 1024, "crop": "disabled"}}
        cond_img_ref = ["10", 0]

    wf["11"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["10", 0], "vae": ["7", 0]}}
    wf["4"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model_src, "shift": 3.0}}
    wf["5"] = {"class_type": "CFGNorm", "inputs": {"model": ["4", 0], "strength": 1.0}}
    wf["12"] = {
        "class_type": "TextEncodeQwenImageEditPlus",
        "inputs": {"clip": ["6", 0], "vae": ["7", 0], "image1": cond_img_ref, "prompt": prompt_text},
    }
    wf["13"] = {
        "class_type": "TextEncodeQwenImageEditPlus",
        "inputs": {"clip": ["6", 0], "vae": ["7", 0], "image1": cond_img_ref, "prompt": ""},
    }
    wf["14"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": ["5", 0],
            "positive": ["12", 0],
            "negative": ["13", 0],
            "latent_image": ["11", 0],
            "seed": int(seed),
            "steps": eff_steps,
            "cfg": eff_cfg,
            "sampler_name": "euler",
            "scheduler": "simple",
            "denoise": eff_denoise,
        },
    }
    wf["15"] = {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["7", 0]}}
    wf["16"] = {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": prefix}}
    return wf


def build_flux_img2img_relight_workflow(
    img_name: str,
    prompt_text: str,
    object_info: dict,
    seed: int = 202611,
    denoise: float = 0.24,
    steps: int = 18,
    prefix: str = "kcf_flux_relight",
) -> dict | None:
    """Qwen kurulu değilse Flux.1 Dev ile düşük denoise img2img ışıklandırma akışı kurar."""
    unets = extract_node_choices(object_info, "UNETLoader", "unet_name")
    ckpts = extract_node_choices(object_info, "CheckpointLoaderSimple", "ckpt_name")
    clips = extract_node_choices(object_info, "DualCLIPLoader", "clip_name1")
    vaes = extract_node_choices(object_info, "VAELoader", "vae_name")

    has_flux_unet = any("flux" in u.lower() for u in unets)
    flux_ckpts = [c for c in ckpts if "flux" in c.lower()]

    wf: dict = {}
    if has_flux_unet and clips and vaes:
        wf["1"] = {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": pick_available_choice(COMFY_CONFIG["unet_candidates"], unets), "weight_dtype": "fp8_e4m3fn"},
        }
        wf["2"] = {
            "class_type": "DualCLIPLoader",
            "inputs": {
                "clip_name1": pick_available_choice(COMFY_CONFIG["clip_l_candidates"], clips),
                "clip_name2": pick_available_choice(COMFY_CONFIG["t5_candidates"], clips),
                "type": "flux",
            },
        }
        wf["3"] = {"class_type": "VAELoader", "inputs": {"vae_name": pick_available_choice(COMFY_CONFIG["vae_candidates"], vaes)}}
        model_ref, clip_ref, vae_ref = ["1", 0], ["2", 0], ["3", 0]
    elif flux_ckpts:
        wf["1"] = {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": pick_available_choice(COMFY_CONFIG["checkpoint_candidates"], flux_ckpts)}}
        model_ref, clip_ref, vae_ref = ["1", 0], ["1", 1], ["1", 2]
    else:
        return None

    wf["10"] = {"class_type": "LoadImage", "inputs": {"image": img_name}}
    wf["11"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["10", 0], "vae": vae_ref}}
    wf["20"] = {"class_type": "CLIPTextEncode", "inputs": {"text": prompt_text, "clip": clip_ref}}
    wf["21"] = {"class_type": "CLIPTextEncode", "inputs": {"text": "text, watermark, distorted lines, altered cabinet profile", "clip": clip_ref}}
    pos_ref = ["20", 0]
    if "FluxGuidance" in object_info:
        wf["22"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": ["20", 0], "guidance": 2.8}}
        pos_ref = ["22", 0]
    wf["40"] = {
        "class_type": "KSampler",
        "inputs": {
            "seed": int(seed),
            "steps": int(steps),
            "cfg": 1.0,
            "sampler_name": "euler",
            "scheduler": "simple",
            "denoise": float(denoise),
            "model": model_ref,
            "positive": pos_ref,
            "negative": ["21", 0],
            "latent_image": ["11", 0],
        },
    }
    wf["50"] = {"class_type": "VAEDecode", "inputs": {"samples": ["40", 0], "vae": vae_ref}}
    wf["60"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": prefix, "images": ["50", 0]}}
    return wf


def _alpha_normalized_blur(rgb_arr: np.ndarray, alpha_01: np.ndarray, radius: float) -> np.ndarray:
    """Kapak kenarlarına ve cam boşluğu sınırlarına beyaz fon sızdırmadan maskeli Gaussian bulanıklık alır."""
    a = np.clip(alpha_01, 0.0, 1.0)
    premult = np.clip(rgb_arr * a[..., None], 0.0, 255.0).astype(np.uint8)
    a_u8 = np.clip(a * 255.0, 0.0, 255.0).astype(np.uint8)
    b_rgb = np.asarray(Image.fromarray(premult, mode="RGB").filter(ImageFilter.GaussianBlur(radius=radius)), dtype=np.float32)
    b_a = np.asarray(Image.fromarray(a_u8, mode="L").filter(ImageFilter.GaussianBlur(radius=radius)), dtype=np.float32) / 255.0
    safe_a = np.maximum(b_a, 1e-4)[..., None]
    out = np.where(b_a[..., None] > 0.02, b_rgb / safe_a, rgb_arr)
    return np.clip(out, 0.0, 255.0)


def _trimmed_door_stats(rgb_arr: np.ndarray, door_mask: np.ndarray) -> tuple[np.ndarray, float]:
    """Koyu oyuklar ve dar parlak pahları dışlayarak kapak düz yüzeyinin gerçek ortalama RGB ve parlaklığını hesaplar."""
    pixels = rgb_arr[door_mask]
    if pixels.size == 0:
        return np.array([180.0, 180.0, 180.0], dtype=np.float32), 180.0
    luma = 0.299 * pixels[:, 0] + 0.587 * pixels[:, 1] + 0.114 * pixels[:, 2]
    lo, hi = np.percentile(luma, [25.0, 75.0])
    mid = (luma >= lo) & (luma <= hi)
    if np.any(mid):
        sel = pixels[mid]
        sel_l = luma[mid]
    else:
        sel = pixels
        sel_l = luma
    return np.mean(sel, axis=0).astype(np.float32), float(np.mean(sel_l))


def _piece_highlight_contrast(rgb_arr: np.ndarray, door_mask: np.ndarray, base_luma: float) -> float:
    """Kapağın pah parlaklık kontrastını (p99 - taban) ölçer."""
    pixels = rgb_arr[door_mask]
    if pixels.size == 0:
        return 20.0
    y = 0.299 * pixels[:, 0] + 0.587 * pixels[:, 1] + 0.114 * pixels[:, 2]
    return float(max(4.0, float(np.percentile(y, 99.0)) - float(base_luma)))


def _match_piece_bevel_highlights(
    rgb_arr: np.ndarray,
    door_mask: np.ndarray,
    cur_luma: float,
    target_spec_delta: float | None,
) -> np.ndarray:
    """Boy Kapak dahil tüm parçalarda CNC pah parıltı kontrastını serideki normal kapaklarla eşitler."""
    if not target_spec_delta or target_spec_delta <= 4.0:
        return rgb_arr
    y_map = 0.299 * rgb_arr[..., 0] + 0.587 * rgb_arr[..., 1] + 0.114 * rgb_arr[..., 2]
    cur_delta = _piece_highlight_contrast(rgb_arr, door_mask, cur_luma)
    ratio = float(np.clip(float(target_spec_delta) / max(cur_delta, 4.0), 0.86, 1.32))
    if abs(ratio - 1.0) < 0.03:
        return rgb_arr

    # Yalnız düz yüzeyden belirgin şekilde parlak pah/scroll parıltı piksellerini yumuşakça ölçekle
    excess = y_map - (float(cur_luma) + 4.0)
    weight = np.clip(excess / 18.0, 0.0, 1.0) * door_mask.astype(np.float32)
    base_pt = np.mean(rgb_arr[door_mask], axis=0)
    # Tabana değil kendi p50 rengine göre parlaklık artışı uygula
    luma_vals = y_map[door_mask]
    lo, hi = np.percentile(luma_vals, [40.0, 60.0])
    mid = (luma_vals >= lo) & (luma_vals <= hi)
    if np.any(mid):
        base_pt = np.mean(rgb_arr[door_mask][mid], axis=0)
    scaled_rgb = base_pt + (rgb_arr - base_pt) * ratio
    w3 = weight[..., None]
    return np.clip(rgb_arr * (1.0 - w3) + scaled_rgb * w3, 0.0, 255.0)


def _apply_highlight_soft_knee(rgb_arr: np.ndarray, ref_luma: float) -> np.ndarray:
    """Pah kenarlarındaki parlamaları ne ham Blender gibi patlak ne çok sönük — tam orta stüdyo parlaklığında dengeler."""
    if ref_luma >= 224.0:
        return rgb_arr
    knee = min(230.0, float(ref_luma) + 72.0)
    y = 0.299 * rgb_arr[..., 0] + 0.587 * rgb_arr[..., 1] + 0.114 * rgb_arr[..., 2]
    excess = np.maximum(0.0, y - knee)
    if not np.any(excess > 0.5):
        return rgb_arr
    y_new = knee + (excess * 56.0) / (excess + 56.0)
    scale = np.where(y > knee, y_new / np.maximum(y, 1.0), 1.0)[..., None]
    return np.clip(rgb_arr * scale, 0.0, 255.0)


def equalize_piece_2d_flat_field(rgb_arr: np.ndarray, door_mask: np.ndarray) -> np.ndarray:
    """Kapak yüzeyindeki makro ışık düşümünü (üst/alt koyulaşma, çapraz gölge bandı) CNC oymalarına dokunmadan 2B polinom ile sıfırlar."""
    ph, pw = door_mask.shape
    if ph < 48 or pw < 48 or int(np.sum(door_mask)) < 400:
        return rgb_arr

    is_tall = ph > pw * 1.65
    ny_cells = 32 if is_tall else 16
    nx_cells = 12
    y_map = 0.299 * rgb_arr[..., 0] + 0.587 * rgb_arr[..., 1] + 0.114 * rgb_arr[..., 2]

    ys_valid, xs_valid = np.where(door_mask)
    y_min, y_max = int(ys_valid.min()), int(ys_valid.max()) + 1
    x_min, x_max = int(xs_valid.min()), int(xs_valid.max()) + 1
    span_y = max(1, y_max - y_min)
    span_x = max(1, x_max - x_min)

    gy_edges = np.linspace(y_min, y_max, ny_cells + 1, dtype=np.int32)
    gx_edges = np.linspace(x_min, x_max, nx_cells + 1, dtype=np.int32)

    pts_x: list[float] = []
    pts_y: list[float] = []
    pts_v: list[float] = []
    for iy in range(ny_cells):
        r0, r1 = int(gy_edges[iy]), int(gy_edges[iy + 1])
        if r1 <= r0:
            continue
        for ix in range(nx_cells):
            c0, c1 = int(gx_edges[ix]), int(gx_edges[ix + 1])
            if c1 <= c0:
                continue
            sub_m = door_mask[r0:r1, c0:c1]
            if int(np.sum(sub_m)) < 24:
                continue
            vals = y_map[r0:r1, c0:c1][sub_m]
            # Koyu CNC oyukları ve parlak ince pahları dışlayıp düz gövde parlaklığını ölç (55.-82. yüzdelik)
            lo, hi = np.percentile(vals, [55.0, 82.0])
            sel = vals[(vals >= lo) & (vals <= hi)]
            val = float(np.mean(sel)) if sel.size > 0 else float(np.median(vals))
            pts_y.append((((r0 + r1) * 0.5 - y_min) / span_y) * 2.0 - 1.0)
            pts_x.append((((c0 + c1) * 0.5 - x_min) / span_x) * 2.0 - 1.0)
            pts_v.append(val)

    min_pts = 16 if is_tall else 12
    if len(pts_v) < min_pts:
        return rgb_arr

    px = np.asarray(pts_x, dtype=np.float64)
    py = np.asarray(pts_y, dtype=np.float64)
    pv = np.asarray(pts_v, dtype=np.float64)

    if is_tall:
        A = np.column_stack([np.ones_like(px), px, py, py * py, px * py, py * py * py, px * px])
    else:
        A = np.column_stack([np.ones_like(px), px, py, py * py, px * py])

    try:
        coef, *_ = np.linalg.lstsq(A, pv, rcond=None)
    except Exception:
        return rgb_arr

    yy = (((np.arange(ph, dtype=np.float32) - y_min) / span_y) * 2.0 - 1.0)[:, None]
    xx = (((np.arange(pw, dtype=np.float32) - x_min) / span_x) * 2.0 - 1.0)[None, :]
    yy = np.clip(yy, -1.05, 1.05)
    xx = np.clip(xx, -1.05, 1.05)

    if is_tall:
        surf = (
            coef[0]
            + coef[1] * xx
            + coef[2] * yy
            + coef[3] * (yy * yy)
            + coef[4] * (xx * yy)
            + coef[5] * (yy * yy * yy)
            + coef[6] * (xx * xx)
        ).astype(np.float32)
        g_min, g_max = 0.72, 1.48
    else:
        surf = (coef[0] + coef[1] * xx + coef[2] * yy + coef[3] * (yy * yy) + coef[4] * (xx * yy)).astype(np.float32)
        g_min, g_max = 0.84, 1.22

    ref = float(np.median(surf[door_mask]))
    if ref < 15.0:
        return rgb_arr
    gain = np.clip(ref / np.maximum(surf, 12.0), g_min, g_max)[..., None]
    return np.clip(rgb_arr * gain, 0.0, 255.0)


def equalize_blender_pieces_flat_field(out_dir: Path) -> None:
    """Blender'dan çıkan tüm RGBA kapak parçalarının yüzey gölge düşümünü sıfırlar ve tüm parçaları tek parlaklığa eşitler."""
    manifest_path = out_dir / "pieces_manifest.json"
    if not manifest_path.exists():
        return
    try:
        mdata = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return

    meta: dict = {}
    resolved_json = out_dir / "series_resolved.json"
    if resolved_json.exists():
        try:
            meta = json.loads(resolved_json.read_text(encoding="utf-8-sig"))
        except Exception:
            meta = {}
    is_multi_color = _is_multi_color_catalog(meta, mdata.get("items") or [])

    loaded_pieces: list[tuple[Path, np.ndarray, np.ndarray, bool]] = []
    for it in mdata.get("items") or []:
        rel = str(it.get("png_relpath") or "").strip()
        if not rel:
            continue
        pp = out_dir / rel
        if not pp.exists():
            continue
        try:
            with Image.open(pp) as pim:
                rgba = np.asarray(pim.convert("RGBA"), dtype=np.float32)
            mask = (rgba[..., 3] / 255.0) > 0.65
            if not np.any(mask):
                continue
            eq_rgb = equalize_piece_2d_flat_field(rgba[..., :3], mask)
            rgba[..., :3] = eq_rgb
            is_tall = rgba.shape[0] > rgba.shape[1] * 1.65
            loaded_pieces.append((pp, rgba, mask, is_tall))
        except Exception:
            continue

    if not loaded_pieces:
        return

    if is_multi_color:
        # Çok renkli Şablon B1/B2/B3 sayfalarında her kapağın yalnızca yüzey gölge eğimini sıfırla; kendi rengini koru
        for pp, rgba, _, _ in loaded_pieces:
            try:
                out_arr = np.empty_like(rgba, dtype=np.uint8)
                out_arr[..., :3] = np.clip(rgba[..., :3], 0.0, 255.0).astype(np.uint8)
                out_arr[..., 3] = np.clip(rgba[..., 3], 0.0, 255.0).astype(np.uint8)
                Image.fromarray(out_arr, mode="RGBA").save(pp, format="PNG", optimize=True)
            except Exception:
                continue
        print(f"[Işık-Denge] {len(loaded_pieces)} çoklu-renk kapak parçası kendi rengi korunarak 2B düz-alanla dengelendi.", flush=True)
        return

    # Referans parlaklığı ve pah kontrastını Standart/Camlı/Çekmece (uzun olmayan) kapakların medyanından al
    ref_rgbs: list[np.ndarray] = []
    ref_lumas: list[float] = []
    ref_specs: list[float] = []
    non_tall = [p for p in loaded_pieces if not p[3]]
    ref_pool = non_tall if non_tall else loaded_pieces
    for _, rgba, mask, _ in ref_pool:
        m_rgb, m_luma = _trimmed_door_stats(rgba[..., :3], mask)
        ref_rgbs.append(m_rgb)
        ref_lumas.append(m_luma)
        ref_specs.append(_piece_highlight_contrast(rgba[..., :3], mask, m_luma))

    target_rgb = np.median(np.stack(ref_rgbs, axis=0), axis=0).astype(np.float32)
    target_luma = float(np.median(ref_lumas))
    target_spec = float(np.median(ref_specs)) if ref_specs else None

    fixed_cnt = 0
    for pp, rgba, mask, _ in loaded_pieces:
        try:
            rgb = rgba[..., :3]
            cur_rgb, cur_luma = _trimmed_door_stats(rgb, mask)
            luma_corr = float(np.clip(target_luma / max(cur_luma, 10.0), 0.72, 1.50))
            rgb = np.clip(rgb * luma_corr, 0.0, 255.0)
            cur_rgb2, cur_luma2 = _trimmed_door_stats(rgb, mask)
            rgb = np.clip(rgb + (target_rgb - cur_rgb2) * 0.60, 0.0, 255.0)
            rgb = _match_piece_bevel_highlights(rgb, mask, cur_luma2, target_spec)
            out_arr = np.empty_like(rgba, dtype=np.uint8)
            out_arr[..., :3] = np.clip(rgb, 0.0, 255.0).astype(np.uint8)
            out_arr[..., 3] = np.clip(rgba[..., 3], 0.0, 255.0).astype(np.uint8)
            Image.fromarray(out_arr, mode="RGBA").save(pp, format="PNG", optimize=True)
            fixed_cnt += 1
        except Exception:
            continue

    if fixed_cnt:
        print(f"[Işık-Denge] {fixed_cnt} kapak parçası 2B düz-alan ve ortak parlaklık ({target_luma:.1f}) ile eşitlendi.", flush=True)


def _composite_single_piece_relight(
    raw_rgba_pil: Image.Image,
    gen_crop_rgb_pil: Image.Image,
    series_target_rgb: np.ndarray,
    series_target_luma: float,
    series_target_spec: float | None = None,
) -> Image.Image:
    """Tek bir kapak parçasının CNC detayını %100 koruyup ortak seri ışığı ve yumuşak highlight kilidi uygular."""
    pw, ph = raw_rgba_pil.size
    if gen_crop_rgb_pil.size != (pw, ph):
        gen_crop_rgb_pil = gen_crop_rgb_pil.resize((pw, ph), Image.Resampling.LANCZOS)

    raw_rgba = np.asarray(raw_rgba_pil.convert("RGBA"), dtype=np.float32)
    raw_rgb = raw_rgba[..., :3]
    alpha_u8 = raw_rgba[..., 3]
    alpha_01 = alpha_u8 / 255.0
    gen_rgb = np.asarray(gen_crop_rgb_pil.convert("RGB"), dtype=np.float32)

    door_mask = alpha_01 > 0.55
    if not np.any(door_mask):
        return raw_rgba_pil.copy()

    # Fiziksel mm ölçeğini tüm parçalarda özdeş tutmak için kısa kenarı (kapak eni) referans al
    blur_r = max(2.5, round(min(pw, ph) / 175.0, 1))
    raw_env = _alpha_normalized_blur(raw_rgb, alpha_01, blur_r)
    gen_env = _alpha_normalized_blur(gen_rgb, alpha_01, blur_r)

    raw_luma_map = 0.299 * raw_env[..., 0] + 0.587 * raw_env[..., 1] + 0.114 * raw_env[..., 2]
    gen_luma_map = 0.299 * gen_env[..., 0] + 0.587 * gen_env[..., 1] + 0.114 * gen_env[..., 2]
    _, raw_mid_luma = _trimmed_door_stats(raw_env, door_mask)
    _, gen_mid_luma = _trimmed_door_stats(gen_env, door_mask)

    norm_raw = raw_luma_map / max(raw_mid_luma, 12.0)
    norm_gen = gen_luma_map / max(gen_mid_luma, 12.0)
    rel_gain = np.clip(norm_gen / np.maximum(norm_raw, 0.10), 0.92, 1.08)[..., None]

    # Yüksek frekanslı CNC oyma kanallarını ve keskin kabartmaları %100 Blender'dan koru
    high_detail = raw_rgb - raw_env
    relit_env = np.clip(raw_env * (0.64 + 0.36 * rel_gain), 0.0, 255.0)
    lit_rgb = np.clip(relit_env + high_detail, 0.0, 255.0)

    # Kapak yüzeyindeki tüm üst/alt/çapraz makro gölge eğimini 2B polinom ile sıfırla (CNC oymaları %100 korunur)
    lit_rgb = equalize_piece_2d_flat_field(lit_rgb, door_mask)

    # Modeller arası tam ışık, ton VE pah parıltısı eşitlemesi
    cur_rgb, cur_luma = _trimmed_door_stats(lit_rgb, door_mask)
    luma_corr = float(np.clip(series_target_luma / max(cur_luma, 10.0), 0.72, 1.48))
    lit_rgb = np.clip(lit_rgb * luma_corr, 0.0, 255.0)
    cur_rgb2, cur_luma2 = _trimmed_door_stats(lit_rgb, door_mask)
    lit_rgb = np.clip(lit_rgb + (series_target_rgb - cur_rgb2) * 0.65, 0.0, 255.0)
    lit_rgb = _match_piece_bevel_highlights(lit_rgb, door_mask, cur_luma2, series_target_spec)

    # Pah kenarlarında ne patlak ne sönük — tam orta seviye stüdyo parlaklığı
    lit_rgb = _apply_highlight_soft_knee(lit_rgb, series_target_luma)

    out_rgba = np.empty((ph, pw, 4), dtype=np.uint8)
    out_rgba[..., :3] = np.clip(lit_rgb, 0.0, 255.0).astype(np.uint8)
    out_rgba[..., 3] = np.clip(alpha_u8, 0.0, 255.0).astype(np.uint8)
    return Image.fromarray(out_rgba, mode="RGBA")


def _detect_enclosed_glass_holes(alpha_img: Image.Image) -> np.ndarray:
    """Kapak alfa silüeti içindeki kapalı cam pencere boşluklarını (1/4/6/8 cam) dış beyaz fondan otomatik ayırır."""
    w, h = alpha_img.size
    work_long = 720
    if w >= h:
        ww = work_long
        wh = max(64, int(round(work_long * (h / max(1, w)))))
    else:
        wh = work_long
        ww = max(64, int(round(work_long * (w / max(1, h)))))

    a_small = np.asarray(alpha_img.resize((ww, wh), Image.Resampling.BILINEAR), dtype=np.uint8)
    transp = a_small < 110
    visited = np.zeros((wh, ww), dtype=bool)
    q: deque[tuple[int, int]] = deque()

    for x in range(ww):
        if transp[0, x] and not visited[0, x]:
            visited[0, x] = True
            q.append((0, x))
        if transp[wh - 1, x] and not visited[wh - 1, x]:
            visited[wh - 1, x] = True
            q.append((wh - 1, x))
    for y in range(wh):
        if transp[y, 0] and not visited[y, 0]:
            visited[y, 0] = True
            q.append((y, 0))
        if transp[y, ww - 1] and not visited[y, ww - 1]:
            visited[y, ww - 1] = True
            q.append((y, ww - 1))

    while q:
        cy, cx = q.popleft()
        if cy > 0 and transp[cy - 1, cx] and not visited[cy - 1, cx]:
            visited[cy - 1, cx] = True
            q.append((cy - 1, cx))
        if cy + 1 < wh and transp[cy + 1, cx] and not visited[cy + 1, cx]:
            visited[cy + 1, cx] = True
            q.append((cy + 1, cx))
        if cx > 0 and transp[cy, cx - 1] and not visited[cy, cx - 1]:
            visited[cy, cx - 1] = True
            q.append((cy, cx - 1))
        if cx + 1 < ww and transp[cy, cx + 1] and not visited[cy, cx + 1]:
            visited[cy, cx + 1] = True
            q.append((cy, cx + 1))

    enclosed_small = transp & (~visited)
    if not np.any(enclosed_small):
        return np.zeros((h, w, 1), dtype=np.float32)

    enc_img = Image.fromarray((enclosed_small.astype(np.uint8) * 255), mode="L")
    enc_img = enc_img.filter(ImageFilter.MaxFilter(3)).resize((w, h), Image.Resampling.BILINEAR)
    enc_full = np.asarray(enc_img, dtype=np.float32) / 255.0
    a_full = np.asarray(alpha_img, dtype=np.float32) / 255.0
    # Yalnız kapak piksellerinin dışındaki şeffaf delik içi maskesi
    hole_mask = np.clip(enc_full * np.clip((0.92 - a_full) / 0.35, 0.0, 1.0), 0.0, 1.0)
    return hole_mask[..., None]


def _shift_alpha_no_wrap(alpha_img: Image.Image, dx: float, dy: float) -> Image.Image:
    """Alpha kanalını kenarlardan sarma (wrap-around) yapmadan tam piksel kaydırır."""
    w, h = alpha_img.size
    canvas = Image.new("L", (w, h), 0)
    canvas.paste(alpha_img, (int(round(dx)), int(round(dy))))
    return canvas


def _parse_hex_rgb_float(bg_hex: str | None, fallback: tuple[float, float, float] = (245.0, 244.0, 240.0)) -> np.ndarray:
    hx = str(bg_hex or "").strip().lstrip("#")
    if len(hx) == 6:
        try:
            return np.array(
                [[[float(int(hx[0:2], 16)), float(int(hx[2:4], 16)), float(int(hx[4:6], 16))]]],
                dtype=np.float32,
            )
        except Exception:
            pass
    return np.array([[[fallback[0], fallback[1], fallback[2]]]], dtype=np.float32)


def apply_page1_3d_studio_shadows(
    raw_models_path: Path,
    alpha_mask_path: Path,
    out_lit_path: Path,
    bg_hex: str = "#F5F4F0",
) -> Path:
    """Yazısız Sayfa 1'e sağ-üst stüdyo ışığına uyumlu sol-alt yönlü 4 katmanlı mimari 3B duvar gölgesi
    ve camlı kapak iç çerçeve gölgesi ekler (ışık alan üst/sağ kenarlarda sıfır koyu hale)."""
    alpha_rgba_pil = Image.open(alpha_mask_path).convert("RGBA")
    raw_pil = Image.open(raw_models_path).convert("RGB")
    if alpha_rgba_pil.size != raw_pil.size:
        alpha_rgba_pil = alpha_rgba_pil.resize(raw_pil.size, Image.Resampling.LANCZOS)

    w, h = raw_pil.size
    alpha_img = alpha_rgba_pil.getchannel("A")
    # Chromium omit_background=True RGBA pikselleri kenar beyaz halkası bırakmadan doğrudan kapak rengini verir
    door_rgb = np.asarray(alpha_rgba_pil, dtype=np.float32)[..., :3]
    alpha = (np.asarray(alpha_img, dtype=np.float32) / 255.0)[..., None]

    px_unit = max(1.0, w / 1000.0)
    hole_mask = _detect_enclosed_glass_holes(alpha_img)
    outer_mask = 1.0 - hole_mask
    paper_rgb = _parse_hex_rgb_float(bg_hex, fallback=(245.0, 244.0, 240.0))
    # Sıcak mimari kağıt üzerinde doğal nötr stüdyo gölge tonu
    shadow_tone = np.array([[[34.0, 32.0, 28.0]]], dtype=np.float32)

    # 1. Dış Sayfa (#F5F4F0) — Sağ-Üst Ana Işığa Uyumlu Sol-Alt (-X, +Y) Yönlü 3B Duvar Düşme Gölgesi
    # (Merkezli AO yok: üst ve sağ ışık alan kenarlar %100 temiz kalır, kapak duvardan gerçek 3B ayrışır)
    t0_micro = (
        np.asarray(
            _shift_alpha_no_wrap(alpha_img, -1.3 * px_unit, 1.4 * px_unit).filter(
                ImageFilter.GaussianBlur(radius=1.4 * px_unit)
            ),
            dtype=np.float32,
        )
        / 255.0
    ) * 0.155
    t1_contact = (
        np.asarray(
            _shift_alpha_no_wrap(alpha_img, -4.2 * px_unit, 4.6 * px_unit).filter(
                ImageFilter.GaussianBlur(radius=3.5 * px_unit)
            ),
            dtype=np.float32,
        )
        / 255.0
    ) * 0.215
    t2_mid = (
        np.asarray(
            _shift_alpha_no_wrap(alpha_img, -11.2 * px_unit, 12.2 * px_unit).filter(
                ImageFilter.GaussianBlur(radius=10.2 * px_unit)
            ),
            dtype=np.float32,
        )
        / 255.0
    ) * 0.165
    t3_penumbra = (
        np.asarray(
            _shift_alpha_no_wrap(alpha_img, -20.5 * px_unit, 22.5 * px_unit).filter(
                ImageFilter.GaussianBlur(radius=21.5 * px_unit)
            ),
            dtype=np.float32,
        )
        / 255.0
    ) * 0.085

    outer_sh = np.clip(
        1.0 - (1.0 - t0_micro) * (1.0 - t1_contact) * (1.0 - t2_mid) * (1.0 - t3_penumbra),
        0.0,
        0.38,
    )[..., None]
    outer_sh = np.where(outer_sh < 0.003, 0.0, outer_sh)
    outer_bg = paper_rgb * (1.0 - outer_sh) + shadow_tone * outer_sh

    # 2. Camlı Kapak Boşluk İçi — Sıcak Kağıt Zemini + Sol-Alta Düşen 18mm İç Çerçeve Gölgesi + Hafif Nötr Cam Yansıması
    if np.any(hole_mask > 0.01):
        in_tight = (
            np.asarray(
                _shift_alpha_no_wrap(alpha_img, -2.5 * px_unit, 2.8 * px_unit).filter(
                    ImageFilter.GaussianBlur(radius=2.3 * px_unit)
                ),
                dtype=np.float32,
            )
            / 255.0
        ) * 0.165
        in_depth = (
            np.asarray(
                _shift_alpha_no_wrap(alpha_img, -7.2 * px_unit, 8.0 * px_unit).filter(
                    ImageFilter.GaussianBlur(radius=7.5 * px_unit)
                ),
                dtype=np.float32,
            )
            / 255.0
        ) * 0.095
        hole_sh = np.clip(1.0 - (1.0 - in_tight) * (1.0 - in_depth), 0.0, 0.24)[..., None]
        hole_sh = np.where(hole_sh < 0.003, 0.0, hole_sh)
        # Mavi ton olmadan çok hafif (%3.2) diyagonal şeffaf cam yansıma bandı
        xs_lin = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
        ys_lin = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        diag = xs_lin * 0.58 + ys_lin * 0.42
        glass_sheen = (np.exp(-((diag - 0.46) ** 2) / 0.018) * 0.034)[..., None]
        glass_base = paper_rgb * (1.0 - glass_sheen) + 255.0 * glass_sheen
        hole_bg = glass_base * (1.0 - hole_sh) + shadow_tone * hole_sh
        bg_final = outer_bg * outer_mask + hole_bg * hole_mask
    else:
        bg_final = outer_bg

    final_arr = np.clip(door_rgb * alpha + bg_final * (1.0 - alpha), 0.0, 255.0).astype(np.uint8)
    Image.fromarray(final_arr, mode="RGB").save(out_lit_path, format="PNG", optimize=True)
    return out_lit_path


def relight_pieces_with_comfy(
    series_json_path: Path,
    out_dir: Path,
    server_url: str | None = None,
    enable_color_match: bool | None = None,
) -> Path:
    """Normal kapakları ComfyUI GPU'da eşit ışıklandırır; uzun Boy Kapak'ta Qwen uç kayması/gölgesi olmaması için
    Boy Kapak'ın CNC detayını %100 Blender + 2B düz-alandan koruyup birebir post-Qwen kapak parlaklığına ve Hex swatch rengine kilitler."""
    cm_active = bool(COMFY_CONFIG.get("enable_hex_color_match", True)) if enable_color_match is None else bool(enable_color_match)
    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    manifest_path = out_dir / "pieces_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Parça manifest dosyası bulunamadı: {manifest_path}")

    mdata = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    m_items = list(mdata.get("items") or [])
    is_multi_color = _is_multi_color_catalog(meta, m_items)
    piece_paths: list[Path] = []
    piece_meta_list: list[dict] = []
    for it in m_items:
        rel = str(it.get("png_relpath") or "").strip()
        if rel and (out_dir / rel).exists():
            piece_paths.append(out_dir / rel)
            piece_meta_list.append(it)
        elif it.get("png_file") and Path(it["png_file"]).exists():
            piece_paths.append(Path(it["png_file"]))
            piece_meta_list.append(it)

    if not piece_paths:
        raise FileNotFoundError(f"Işıklandırılacak parça PNG bulunamadı: {out_dir}")

    # Tüm parçalarda eşit parlaklık, ton ve pah parıltısı için normal kapakları başlangıç referans tabanı al
    non_tall_stats: list[tuple[np.ndarray, float, float]] = []
    all_stats: list[tuple[np.ndarray, float, float]] = []
    per_piece_stats: list[tuple[np.ndarray, float, float]] = []
    is_tall_flags: list[bool] = []
    for pp in piece_paths:
        with Image.open(pp) as pim:
            arr = np.asarray(pim.convert("RGBA"), dtype=np.float32)
        is_t = (arr.shape[0] > arr.shape[1] * 1.65) or (arr.shape[1] > arr.shape[0] * 3.2)
        is_tall_flags.append(is_t)
        mask = (arr[..., 3] / 255.0) > 0.55
        if np.any(mask):
            m_rgb, m_luma = _trimmed_door_stats(arr[..., :3], mask)
            m_spec = _piece_highlight_contrast(arr[..., :3], mask, m_luma)
            st_tuple = (m_rgb, m_luma, m_spec)
            per_piece_stats.append(st_tuple)
            all_stats.append(st_tuple)
            if not is_t:
                non_tall_stats.append(st_tuple)
        else:
            per_piece_stats.append((np.array([180.0, 180.0, 180.0], dtype=np.float32), 180.0, 20.0))

    stat_pool = non_tall_stats if non_tall_stats else all_stats
    if stat_pool:
        series_target_rgb = np.median(np.stack([s[0] for s in stat_pool], axis=0), axis=0).astype(np.float32)
        series_target_luma = float(np.median([s[1] for s in stat_pool]))
        series_target_spec: float | None = float(np.median([s[2] for s in stat_pool]))
    else:
        series_target_rgb = np.array([180.0, 180.0, 180.0], dtype=np.float32)
        series_target_luma = 180.0
        series_target_spec = None

    lit_dir = out_dir / "pieces_lit"
    lit_dir.mkdir(parents=True, exist_ok=True)
    for old_f in lit_dir.glob("*.png"):
        old_f.unlink(missing_ok=True)

    regular_indices = [i for i, is_t in enumerate(is_tall_flags) if not is_t]
    tall_indices = [i for i, is_t in enumerate(is_tall_flags) if is_t]
    # Seride yalnızca Boy Kapak varsa tek başına referans sayılır; normal kapaklar varsa onları önce ComfyUI'den geçir
    comfy_indices = regular_indices if regular_indices else list(range(len(piece_paths)))

    if regular_indices:
        url = (server_url or COMFY_PRINT_ENHANCE_CONFIG["server_url"]).rstrip("/")
        check_server_online(url)
        object_info = get_object_info(url)
        qwen_info = _inspect_qwen_nodes(object_info)

        fixed_seed = 202611 + int(meta.get("page_left_number", 6))
        prefix_base = f"kcf_piece_{meta.get('series_slug', 'seri')}_"

        post_qwen_stats: list[tuple[np.ndarray, float, float]] = []
        try:
            for step_i, p_idx in enumerate(comfy_indices):
                pp = piece_paths[p_idx]
                it_meta = piece_meta_list[p_idx] if p_idx < len(piece_meta_list) else None
                prompt_text = build_page1_studio_relight_prompt(meta, single_piece=True, item=it_meta)
                if is_multi_color:
                    t_rgb, t_luma, t_spec = per_piece_stats[p_idx]
                else:
                    t_rgb, t_luma, t_spec = series_target_rgb, series_target_luma, series_target_spec

                raw_rgba = Image.open(pp).convert("RGBA")
                pw, ph = raw_rgba.size
                pad = max(48, int(round(max(pw, ph) * 0.16)))
                cw, ch = pw + 2 * pad, ph + 2 * pad
                canvas = Image.new("RGB", (cw, ch), (255, 255, 255))
                canvas.paste(raw_rgba, (pad, pad), raw_rgba.getchannel("A"))
                max_up = 1280
                if max(cw, ch) > max_up:
                    up_scale = max_up / float(max(cw, ch))
                    up_canvas = canvas.resize(
                        (max(64, int(round(cw * up_scale))), max(64, int(round(ch * up_scale)))),
                        Image.Resampling.LANCZOS,
                    )
                else:
                    up_canvas = canvas
                tmp_pad_path = lit_dir / f".tmp_in_{p_idx}.png"
                up_canvas.save(tmp_pad_path, format="PNG")

                try:
                    img_up = upload_image(url, tmp_pad_path, f"{prefix_base}{p_idx}.png")
                    if qwen_info is not None:
                        workflow = build_qwen_studio_relight_workflow(
                            img_name=img_up,
                            prompt_text=prompt_text,
                            qwen_info=qwen_info,
                            seed=fixed_seed,
                            denoise=float(COMFY_PRINT_ENHANCE_CONFIG.get("relight_denoise", 0.22)),
                            steps=int(COMFY_PRINT_ENHANCE_CONFIG.get("relight_steps", 14)),
                            cfg=float(COMFY_PRINT_ENHANCE_CONFIG.get("relight_cfg", 2.2)),
                            prefix=f"{prefix_base}q{p_idx}",
                            use_lightning=True,
                        )
                        eng_tag = f"Qwen{'+Lightning' if qwen_info.get('lightning_lora') else ''}"
                    else:
                        workflow = build_flux_img2img_relight_workflow(
                            img_name=img_up,
                            prompt_text=prompt_text,
                            object_info=object_info,
                            seed=fixed_seed,
                            denoise=0.20,
                            steps=16,
                            prefix=f"{prefix_base}f{p_idx}",
                        )
                        if workflow is None:
                            raise ComfyUnavailableError("ComfyUI içinde Qwen-Image-Edit veya Flux stüdyo ışıklandırma modeli bulunamadı.")
                        eng_tag = "Flux"

                    print(f"[ComfyUI-Parça {step_i + 1}/{len(comfy_indices)}] {pp.name} eşit stüdyo ışığı ({eng_tag})...", flush=True)
                    gen_bytes = execute_workflow_and_download(url, workflow, timeout_sec=COMFY_CONFIG["timeout_sec"])
                    gen_full = Image.open(io.BytesIO(gen_bytes)).convert("RGB")
                    if gen_full.size != (cw, ch):
                        gen_full = gen_full.resize((cw, ch), Image.Resampling.LANCZOS)
                    gen_crop = gen_full.crop((pad, pad, pad + pw, pad + ph))
                    lit_piece = _composite_single_piece_relight(
                        raw_rgba,
                        gen_crop,
                        series_target_rgb=t_rgb,
                        series_target_luma=t_luma,
                        series_target_spec=t_spec,
                    )
                    if cm_active:
                        piece_hex = str((it_meta or {}).get("color_hex") or meta.get("color_hex") or "#D8DCE0").strip()
                        sw_im, _ = generate_hex_swatch_image(piece_hex, size=(256, 256))
                        lit_piece, _ = apply_hex_swatch_color_match_to_image(
                            lit_piece,
                            sw_im,
                            mask_img=lit_piece.getchannel("A"),
                        )
                    lit_piece.save(lit_dir / pp.name, format="PNG", optimize=True)

                    lit_arr = np.asarray(lit_piece.convert("RGBA"), dtype=np.float32)
                    l_mask = (lit_arr[..., 3] / 255.0) > 0.55
                    if np.any(l_mask):
                        pq_rgb, pq_luma = _trimmed_door_stats(lit_arr[..., :3], l_mask)
                        pq_spec = _piece_highlight_contrast(lit_arr[..., :3], l_mask, pq_luma)
                        post_qwen_stats.append((pq_rgb, pq_luma, pq_spec))
                finally:
                    tmp_pad_path.unlink(missing_ok=True)
        finally:
            free_vram(url)

        if post_qwen_stats and not is_multi_color:
            series_target_rgb = np.median(np.stack([s[0] for s in post_qwen_stats], axis=0), axis=0).astype(np.float32)
            series_target_luma = float(np.median([s[1] for s in post_qwen_stats]))
            series_target_spec = float(np.median([s[2] for s in post_qwen_stats]))

    # Boy Kapak'ları (ve varsa kalan uzun parçaları) post-Qwen kapak veya çok-renkli kendi tonuna kilitle
    tall_process_list = tall_indices if (regular_indices or is_multi_color) else []
    for t_idx in tall_process_list:
        pp = piece_paths[t_idx]
        raw_rgba = Image.open(pp).convert("RGBA")
        raw_arr = np.asarray(raw_rgba, dtype=np.float32)
        rgb = raw_arr[..., :3]
        alpha_u8 = raw_arr[..., 3]
        mask = (alpha_u8 / 255.0) > 0.55
        if np.any(mask):
            rgb = equalize_piece_2d_flat_field(rgb, mask)
            if is_multi_color:
                t_rgb, t_luma, t_spec = per_piece_stats[t_idx]
            else:
                t_rgb, t_luma, t_spec = series_target_rgb, series_target_luma, series_target_spec
            cur_rgb, cur_luma = _trimmed_door_stats(rgb, mask)
            luma_corr = float(np.clip(t_luma / max(cur_luma, 10.0), 0.72, 1.50))
            rgb = np.clip(rgb * luma_corr, 0.0, 255.0)
            cur_rgb2, cur_luma2 = _trimmed_door_stats(rgb, mask)
            rgb = np.clip(rgb + (t_rgb - cur_rgb2) * 0.75, 0.0, 255.0)
            rgb = _match_piece_bevel_highlights(rgb, mask, cur_luma2, t_spec)
            rgb = _apply_highlight_soft_knee(rgb, t_luma)
        out_arr = np.empty_like(raw_arr, dtype=np.uint8)
        out_arr[..., :3] = np.clip(rgb, 0.0, 255.0).astype(np.uint8)
        out_arr[..., 3] = np.clip(alpha_u8, 0.0, 255.0).astype(np.uint8)
        tall_pil = Image.fromarray(out_arr, mode="RGBA")
        if cm_active:
            it_tall = piece_meta_list[t_idx] if t_idx < len(piece_meta_list) else None
            tall_hex = str((it_tall or {}).get("color_hex") or meta.get("color_hex") or "#D8DCE0").strip()
            sw_tall, _ = generate_hex_swatch_image(tall_hex, size=(256, 256))
            tall_pil, _ = apply_hex_swatch_color_match_to_image(tall_pil, sw_tall, mask_img=tall_pil.getchannel("A"))
        tall_pil.save(lit_dir / pp.name, format="PNG", optimize=True)
        print(f"[Işık-Kilit] {pp.name} -> sıfır hayalet gölge + {'kendi rengi' if is_multi_color else 'birebir post-Qwen kapak tonu'} uygulandı.", flush=True)

    print(f"[ComfyUI-Parça] Tüm parçalar eşit stüdyo ışığıyla hazırlandı ({len(piece_paths)} adet).")
    return lit_dir


def run_comfy_page1_studio_relight(
    series_json_path: Path,
    out_dir: Path,
    server_url: str | None = None,
) -> Path:
    """Sayfa 1'deki her kapak parçasını ComfyUI'de ayrı ayrı eşit ışıklandırır, ardından 3B sayfa & cam içi gölgeyi basar."""
    from scripts.build_catalog import render_page1_textless_for_comfy

    out_lit_path = out_dir / "page1_studio_lit.png"
    relight_pieces_with_comfy(series_json_path, out_dir, server_url=server_url)
    raw_models_path, alpha_mask_path = render_page1_textless_for_comfy(
        series_json_path,
        out_dir,
        prefer_lit_pieces=True,
    )
    apply_page1_3d_studio_shadows(raw_models_path, alpha_mask_path, out_lit_path)
    print(f"[ComfyUI-Sayfa1] Eşit ışık + cam içi gölge + 3B sayfa gölgeli Sayfa 1 hazır: {out_lit_path.name}")
    return out_lit_path


def build_comfy_print_upscale_workflow(
    up_name: str,
    src_w: int,
    src_h: int,
    tgt_w: int,
    tgt_h: int,
    object_info: dict,
    is_studio_white_page: bool = False,
    meta: dict | None = None,
    prefix: str = "kcf_print_",
    swatch_img_name: str | None = None,
    mask_img_name: str | None = None,
    enable_color_match: bool | None = None,
) -> tuple[dict, str]:
    """ComfyUI 300-325 DPI baskı yükseltme + opsiyonel (varsayılan aktif) maskeli Hex Swatch Color Match grafiğini kurar."""
    up_info = _inspect_upscale_nodes(object_info)
    qwen_info = _inspect_qwen_nodes(object_info)
    has_sharpen = "ImageSharpen" in object_info
    has_scale = "ImageScale" in object_info
    cm_active = bool(COMFY_PRINT_ENHANCE_CONFIG.get("enable_hex_color_match", True)) if enable_color_match is None else bool(enable_color_match)
    light_mode = bool(
        (not is_studio_white_page)
        and (meta or {}).get("color_hex")
        and is_light_color(str((meta or {}).get("color_hex") or ""))
    )

    wf: dict = {"10": {"class_type": "LoadImage", "inputs": {"image": up_name}}}
    last_img_ref: list = ["10", 0]

    def _wire_mask_color_match(img_ref: list) -> list:
        if not (mask_img_name and cm_active and swatch_img_name and "ImageToMask" in object_info):
            return img_ref
        mask_chan_choices = extract_node_choices(object_info, "ImageToMask", "channel")
        mask_chan = "red" if ("red" in mask_chan_choices or not mask_chan_choices) else mask_chan_choices[0]
        i2m_inputs, i2m_ok = _populate_node_required_defaults(
            "ImageToMask",
            {"image": ["68", 0], "channel": mask_chan},
            object_info,
        )
        if not i2m_ok:
            return img_ref

        # Yalnizca yumusak ColorMatch uygula; ust uste binen ekstra ImageSharpen dugumu (75) kumlanmaya yol actigi icin kaldirildi
        wf["68"] = {"class_type": "LoadImage", "inputs": {"image": mask_img_name}}
        wf["69"] = {"class_type": "ImageToMask", "inputs": i2m_inputs}
        cm_strength = 0.14 if light_mode else 0.20
        after_cm = attach_hex_color_match_nodes(
            wf,
            object_info,
            target_img_ref=img_ref,
            swatch_img_name=swatch_img_name,
            mask_ref=["69", 0],
            strength=cm_strength,
            node_base_id=70,
        )
        if after_cm != img_ref:
            return after_cm
        wf.pop("68", None)
        wf.pop("69", None)
        return img_ref

    sharp_alpha = 0.10 if light_mode else 0.22
    sharp_sigma = 0.45 if light_mode else 0.55

    if up_info is not None:
        wf["20"] = {"class_type": "UpscaleModelLoader", "inputs": {"model_name": up_info["upscale_model"]}}
        wf["21"] = {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["20", 0], "image": last_img_ref}}
        last_img_ref = ["21", 0]
        if has_scale:
            wf["22"] = {
                "class_type": "ImageScale",
                "inputs": {
                    "image": last_img_ref,
                    "upscale_method": "lanczos",
                    "width": tgt_w,
                    "height": tgt_h,
                    "crop": "disabled",
                },
            }
            last_img_ref = ["22", 0]
        if has_sharpen:
            wf["23"] = {
                "class_type": "ImageSharpen",
                "inputs": {"image": last_img_ref, "sharpen_radius": 1, "sigma": sharp_sigma, "alpha": sharp_alpha},
            }
            last_img_ref = ["23", 0]
        last_img_ref = _wire_mask_color_match(last_img_ref)
        wf["60"] = {"class_type": "SaveImage", "inputs": {"images": last_img_ref, "filename_prefix": f"{prefix}esrgan"}}
        mode_desc = f"GPU Neural Upscale ({up_info['upscale_model']} -> {tgt_w}x{tgt_h})"

    elif (not is_studio_white_page) and (qwen_info is not None):
        mid_w = max(1024, min(1408, int(round(src_w / 16.0)) * 16))
        mid_h = max(1024, min(1408, int(round(src_h / 16.0)) * 16))
        _t_up = str((meta or {}).get("template_type") or "A1").strip().upper()
        _scene_kind = "bedroom showroom" if _t_up == "A2" else "kitchen"
        refine_prompt = (
            f"Ultra-crisp 8k commercial print architectural {_scene_kind} photography clarity enhancement. "
            "Strictly keep all cabinets, doors, CNC ridge profiles, surfaces, walls, lighting, and room layout 100% identical. "
            "Sharpen subtle natural stone marble veining, timber grain, satin lacquered surface texture, glass reflections, and razor-clean architectural edges."
        )
        wf = build_qwen_studio_relight_workflow(
            img_name=up_name,
            prompt_text=refine_prompt,
            qwen_info=qwen_info,
            seed=202699 + int((meta or {}).get("page_right_number", 7)),
            denoise=float(COMFY_PRINT_ENHANCE_CONFIG.get("kitchen_refine_denoise", 0.14)),
            steps=int(COMFY_PRINT_ENHANCE_CONFIG.get("kitchen_refine_steps", 12)),
            cfg=2.2,
            prefix=f"{prefix}qwen_refine",
            target_size=(mid_w, mid_h),
            object_info=object_info,
            use_lightning=False,
        )
        if has_scale:
            wf["55"] = {
                "class_type": "ImageScale",
                "inputs": {"image": ["15", 0], "upscale_method": "lanczos", "width": tgt_w, "height": tgt_h, "crop": "disabled"},
            }
            tail_ref: list = ["55", 0]
        else:
            tail_ref = ["15", 0]
        if has_sharpen:
            wf["56"] = {
                "class_type": "ImageSharpen",
                "inputs": {"image": tail_ref, "sharpen_radius": 1, "sigma": sharp_sigma, "alpha": sharp_alpha},
            }
            tail_ref = ["56", 0]
        tail_ref = _wire_mask_color_match(tail_ref)
        wf["16"] = {"class_type": "SaveImage", "inputs": {"images": tail_ref, "filename_prefix": f"{prefix}qwen_print"}}
        mode_desc = f"Qwen GPU Doku Netleştirme + {tgt_w}x{tgt_h} Baskı Ölçeği"

    elif has_scale:
        wf["22"] = {
            "class_type": "ImageScale",
            "inputs": {"image": last_img_ref, "upscale_method": "lanczos", "width": tgt_w, "height": tgt_h, "crop": "disabled"},
        }
        last_img_ref = ["22", 0]
        if has_sharpen:
            wf["23"] = {
                "class_type": "ImageSharpen",
                "inputs": {"image": last_img_ref, "sharpen_radius": 1, "sigma": sharp_sigma, "alpha": sharp_alpha},
            }
            last_img_ref = ["23", 0]
        last_img_ref = _wire_mask_color_match(last_img_ref)
        wf["60"] = {"class_type": "SaveImage", "inputs": {"images": last_img_ref, "filename_prefix": f"{prefix}gpu_sharp"}}
        mode_desc = f"GPU Lanczos + ImageSharpen ({tgt_w}x{tgt_h})"
    else:
        raise ComfyUnavailableError("ComfyUI içinde baskı büyütme düğümü bulunamadı.")

    return wf, mode_desc


def run_comfy_print_upscale(
    input_png_path: Path,
    out_png_path: Path,
    is_studio_white_page: bool = False,
    alpha_mask_path: Path | None = None,
    meta: dict | None = None,
    server_url: str | None = None,
    enable_color_match: bool | None = None,
    sample_boxes: list[list[float]] | None = None,
) -> Path:
    """Yazısız katalog görsellerini ComfyUI GPU ile 300-325 DPI baskı netliğine (~2600 px / ~315 DPI) yükseltir.

    Opsiyonel ancak varsayılan olarak aktif Hex Color Match adımı ile ERP'den gelen Hex renk kodundan
    düz bir swatch karesi üretir ve yalnızca kapak/maske yüzeylerine hedef renk eşleştirmesi uygular.
    """
    if not input_png_path.exists():
        raise FileNotFoundError(f"Baskı yükseltme girdisi bulunamadı: {input_png_path}")

    with Image.open(input_png_path) as im_src:
        src_rgb_pil = im_src.convert("RGB")
        src_w, src_h = src_rgb_pil.size
    target_long = max(2200, int(COMFY_PRINT_ENHANCE_CONFIG.get("print_target_px", 2600)))
    if src_w >= src_h:
        tgt_w = target_long
        tgt_h = max(600, int(round(target_long * (src_h / max(1, src_w)))))
    else:
        tgt_h = target_long
        tgt_w = max(600, int(round(target_long * (src_w / max(1, src_h)))))

    url = (server_url or COMFY_PRINT_ENHANCE_CONFIG["server_url"]).rstrip("/")
    check_server_online(url)
    object_info = get_object_info(url)

    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", str((meta or {}).get("series_slug") or "seri")).strip("_") or "seri"
    tag = "p1" if is_studio_white_page else "p2"
    prefix = f"kcf_print_{tag}_{slug}_"

    eff_meta = meta or {}
    is_multi_color = bool(is_studio_white_page and _is_multi_color_catalog(eff_meta, eff_meta.get("items") or []))
    cm_requested = bool(COMFY_PRINT_ENHANCE_CONFIG.get("enable_hex_color_match", True)) if enable_color_match is None else bool(enable_color_match)
    cm_active = cm_requested and not is_multi_color
    target_hex = str(eff_meta.get("color_hex") or "#D8DCE0").strip()
    is_light_tone = bool((not is_multi_color) and target_hex and is_light_color(target_hex))

    door_mask_candidate = out_png_path.parent / "door_mask.png"
    eff_mask_path: Path | None = (
        alpha_mask_path
        if (is_studio_white_page and alpha_mask_path and alpha_mask_path.exists())
        else (door_mask_candidate if (not is_studio_white_page and door_mask_candidate.exists()) else None)
    )
    eff_sample_boxes = sample_boxes
    if eff_sample_boxes is None and not is_studio_white_page:
        qa_p = out_png_path.parent / "qa_report.json"
        if qa_p.exists():
            try:
                eff_sample_boxes = (json.loads(qa_p.read_text(encoding="utf-8")).get("page2_audit") or {}).get("cabinet_sample_boxes")
            except Exception:
                eff_sample_boxes = None

    tmp_swatch_path = out_png_path.parent / f".tmp_print_swatch_{uuid.uuid4().hex[:8]}.png"
    tmp_mask_path = out_png_path.parent / f".tmp_print_mask_{uuid.uuid4().hex[:8]}.png"

    try:
        up_name = upload_image(url, input_png_path, f"{prefix}in.png")
        swatch_im = None
        swatch_up: str | None = None
        mask_up: str | None = None

        if cm_active:
            swatch_im, _ = generate_hex_swatch_image(target_hex, tmp_swatch_path)
            swatch_up = upload_image(url, tmp_swatch_path, f"{prefix}swatch.png")

        if cm_active or (is_light_tone and not is_studio_white_page):
            l_mask: Image.Image | None = None
            if eff_mask_path is not None:
                with Image.open(eff_mask_path) as mim:
                    l_mask = mim.getchannel("A") if mim.mode in {"RGBA", "LA"} else mim.convert("L")
            elif not is_studio_white_page:
                # Sayfa 2 Antigravity/Nano Banana ciktisinda door_mask.png yoksa otomatik dolap maskesi uret (duvar/tavan/mermere color bleed engellenir)
                seg_mask = build_cabinet_segmentation_mask(
                    src_rgb_pil,
                    target_hex,
                    sample_boxes=eff_sample_boxes,
                )
                if seg_mask is not None and int(np.count_nonzero(np.asarray(seg_mask) >= 128)) >= 120:
                    l_mask = seg_mask
            if l_mask is not None:
                l_mask.save(tmp_mask_path, format="PNG")
                mask_up = upload_image(url, tmp_mask_path, f"{prefix}mask.png")

        wf, mode_desc = build_comfy_print_upscale_workflow(
            up_name=up_name,
            src_w=src_w,
            src_h=src_h,
            tgt_w=tgt_w,
            tgt_h=tgt_h,
            object_info=object_info,
            is_studio_white_page=is_studio_white_page,
            meta=eff_meta,
            prefix=prefix,
            swatch_img_name=swatch_up,
            mask_img_name=mask_up,
            enable_color_match=cm_active,
        )

        print(f"[ComfyUI-Baskı] {input_png_path.name} büyütülüyor ({mode_desc})...")
        try:
            out_bytes = execute_workflow_and_download(url, wf, timeout_sec=COMFY_CONFIG["timeout_sec"])
        except ComfyPromptError as cp_exc:
            if not (swatch_up or mask_up):
                raise
            print(f"[ComfyUI-Bilgi] Maskeli Comfy düğümü atlanıp GPU ölçekleme + Python maskeli renk/derz kilidine devrediliyor: {cp_exc}")
            wf_fallback, _ = build_comfy_print_upscale_workflow(
                up_name=up_name,
                src_w=src_w,
                src_h=src_h,
                tgt_w=tgt_w,
                tgt_h=tgt_h,
                object_info=object_info,
                is_studio_white_page=is_studio_white_page,
                meta=eff_meta,
                prefix=prefix,
                swatch_img_name=None,
                mask_img_name=None,
                enable_color_match=False,
            )
            out_bytes = execute_workflow_and_download(url, wf_fallback, timeout_sec=COMFY_CONFIG["timeout_sec"])
        res_pil = Image.open(io.BytesIO(out_bytes)).convert("RGB")
        if res_pil.size != (tgt_w, tgt_h):
            res_pil = res_pil.resize((tgt_w, tgt_h), Image.Resampling.LANCZOS)

        hi_mask_img: Image.Image | Path | None = eff_mask_path
        if hi_mask_img is None and (not is_studio_white_page) and (cm_active or is_light_tone):
            hi_seg = build_cabinet_segmentation_mask(
                res_pil,
                target_hex,
                sample_boxes=eff_sample_boxes,
            )
            if hi_seg is not None and int(np.count_nonzero(np.asarray(hi_seg) >= 128)) >= 120:
                hi_mask_img = hi_seg

        if cm_active and swatch_im is not None:
            res_pil, cm_res = apply_hex_swatch_color_match_to_image(
                res_pil,
                swatch_im,
                mask_img=hi_mask_img,
                sample_boxes=eff_sample_boxes,
            )
            if cm_res.get("applied"):
                print(
                    f"[ComfyUI-HexMatch] Baskı çıktısı kapaklara kilitlendi ({target_hex}, {cm_res.get('mode')}): "
                    f"dE {cm_res.get('delta_e_before')} -> {cm_res.get('delta_e_after')}"
                )

        if is_light_tone and (not is_studio_white_page) and hi_mask_img is not None:
            res_pil, lc_res = apply_masked_local_groove_contrast(
                res_pil,
                hi_mask_img,
                target_hex=target_hex,
            )
            if lc_res.get("applied"):
                print(
                    f"[ComfyUI-LocalContrast] Maskeli kapak derz netleştirme ({target_hex}): "
                    f"dL {lc_res.get('groove_span_before')} -> {lc_res.get('groove_span_after')}"
                )

        # Sayfa 1'de kapak + 3 katmanlı 3B gölge kuşağı dışındaki beyaz kenarların saf #FFFFFF kalmasını garantile
        if is_studio_white_page and alpha_mask_path and alpha_mask_path.exists():
            a_up = Image.open(alpha_mask_path).convert("RGBA").getchannel("A").resize((tgt_w, tgt_h), Image.Resampling.LANCZOS)
            sh_ox = int(round(14.0 * tgt_w / 1000.0))
            sh_oy = int(round(18.0 * tgt_w / 1000.0))
            halo_c = a_up.filter(ImageFilter.GaussianBlur(radius=max(26.0, tgt_w / 55.0)))
            halo_s = ImageChops.offset(a_up, sh_ox, sh_oy).filter(ImageFilter.GaussianBlur(radius=max(34.0, tgt_w / 42.0)))
            halo_arr = (
                np.maximum(np.asarray(halo_c, dtype=np.float32), np.asarray(halo_s, dtype=np.float32)) / 255.0
            )[..., None]
            res_arr = np.asarray(res_pil, dtype=np.float32)
            # Yalnız 3B gölge kuşağı tamamen bittikten sonraki dış sayfa kenarlarını saf beyaza kilitle
            outer_white = halo_arr < 0.004
            res_arr = np.where(outer_white, 255.0, res_arr)
            res_pil = Image.fromarray(np.clip(res_arr, 0.0, 255.0).astype(np.uint8), mode="RGB")

        res_pil.save(out_png_path, format="PNG", optimize=True)
        print(f"[ComfyUI-Baskı] Baskı kalitesi görsel hazır: {out_png_path.name} ({tgt_w}x{tgt_h} px)")
        return out_png_path
    finally:
        tmp_swatch_path.unlink(missing_ok=True)
        tmp_mask_path.unlink(missing_ok=True)
        free_vram(url)


def main() -> None:
    parser = argparse.ArgumentParser(description="ComfyUI Flux.1 Dev ControlNet Sahne Giydirme İstemcisi")
    parser.add_argument("--series-json", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--comfy-url", default=None)
    args = parser.parse_args()
    run_comfy_scene_generation(Path(args.series_json), Path(args.out_dir), args.comfy_url)


if __name__ == "__main__":
    main()
