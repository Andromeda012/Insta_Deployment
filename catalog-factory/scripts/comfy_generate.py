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
import sys
import time
import urllib.parse
import uuid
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

from config import COMFY_CONFIG, COMFY_PRINT_ENHANCE_CONFIG


class ComfyUnavailableError(RuntimeError):
    """ComfyUI sunucusu çevrimdışı veya Flux/ControlNet modelleri eksik."""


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
    spec = req.get(input_key)
    if isinstance(spec, list) and len(spec) > 0 and isinstance(spec[0], list):
        return [str(x) for x in spec[0]]
    return []


def upload_image(server_url: str, filepath: Path, dest_name: str) -> str:
    with open(filepath, "rb") as f:
        res = requests.post(
            f"{server_url}/upload/image",
            files={"image": (dest_name, f, "image/png" if filepath.suffix.lower() == ".png" else "image/jpeg")},
            data={"overwrite": "true"},
            timeout=30,
        )
    res.raise_for_status()
    return res.json().get("name", dest_name)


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
    wf["60"] = {
        "class_type": "SaveImage",
        "inputs": {"filename_prefix": f"katalog_{meta.get('model_code', 'seri')}", "images": ["50", 0]},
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
        resp.raise_for_status()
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


def run_comfy_scene_generation(series_json_path: Path, out_dir: Path, server_url: str | None = None) -> Path:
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

    prefix = f"kcf_{meta.get('series_slug', 'seri')}_"
    try:
        room_up = upload_image(url, input_room_path, f"{prefix}room{input_room_path.suffix}")
        mask_up = upload_image(url, active_mask_path, f"{prefix}mask.png")
        depth_up = upload_image(url, depth_path, f"{prefix}depth.png")
        canny_up = upload_image(url, canny_path, f"{prefix}canny.png")

        workflow = build_flux_controlnet_inpaint_workflow(
            room_img_name=room_up,
            mask_img_name=mask_up,
            depth_img_name=depth_up,
            canny_img_name=canny_up,
            meta=meta,
            object_info=object_info,
            seed=202601 + int(meta.get("page_left_number", 6)),
            use_precomp=use_precomp,
        )
        mode_note = "3B Ön-Giydirme + Düşük Denoise Işık Kaynaştırma" if use_precomp else "Klasik Maskeli Inpaint"
        print(f"[ComfyUI] {meta['model_code']} için Flux.1 Dev (FP8) + ControlNet başlatıldı ({mode_note})...")
        raw_bytes = execute_workflow_and_download(url, workflow, timeout_sec=COMFY_CONFIG["timeout_sec"])
        composite_masked_pixels(room_path, active_mask_path, raw_bytes, out_kitchen)
        (out_dir / "comfy_raw_kitchen.png").write_bytes(raw_bytes)
        print(f"[ComfyUI] Sanal mutfak sahnesi kaydedildi: {out_kitchen}")
        return out_kitchen
    finally:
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
    return {
        "unet": unet,
        "clip": clip,
        "vae": vae,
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


def build_page1_studio_relight_prompt(meta: dict) -> str:
    color_name = str(meta.get("color_name") or "Soft Gri").strip()
    color_hex = str(meta.get("color_hex") or "#D8DCE0").strip()
    finishes = meta.get("finishes") or {}
    if finishes.get("parlak"):
        finish_desc = "refined high-gloss lacquered surface with clean subtle specular bevel highlights"
    elif finishes.get("hareli"):
        finish_desc = "authentic subtle woodgrain membrane finish with crisp groove shadow depth"
    else:
        finish_desc = "silky velvety matte soft-touch lacquered membrane finish"

    return (
        f"Studio commercial architectural product photography relighting of the exact cabinet door models shown on pure white (#FFFFFF) background. "
        f"STRICT GEOMETRY LOCK: Do NOT alter, reshape, add, or remove ANY door perimeter, CNC profile ridge count, inner cove, fluted groove, arch curve, "
        f"beadboard slat, or glazed cutout. Preserve 100% exact proportions and layout placement. "
        f"Enhance ONLY photographic studio lighting and depth: apply directional softbox daylight from the upper-left with delicate natural specular highlights along bevel edges, "
        f"authentic {finish_desc} in true uniform {color_name} ({color_hex}) tone, deeper natural ambient occlusion inside stepped grooves, "
        f"and add a very soft, subtle realistic 3D contact and floating drop shadow just behind the lower-right edges of each door onto the clean pure white studio backdrop so the doors feel genuinely 3-dimensional. "
        f"Zero text, zero labels, zero extra objects, spotless pure white outer studio background."
    )


def build_qwen_studio_relight_workflow(
    img_name: str,
    prompt_text: str,
    qwen_info: dict,
    seed: int = 202611,
    denoise: float = 0.28,
    steps: int = 16,
    cfg: float = 2.5,
    prefix: str = "kcf_relight",
    target_size: tuple[int, int] | None = None,
    object_info: dict | None = None,
) -> dict:
    """Qwen-Image-Edit-2509 üzerinde düşük denoise ile stüdyo ışık/gölge veya doku netleştirme grafiği kurar."""
    wf: dict = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": qwen_info["unet"]}},
        "6": {"class_type": "CLIPLoader", "inputs": {"clip_name": qwen_info["clip"], "type": "qwen_image", "device": "default"}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": qwen_info["vae"]}},
        "8": {"class_type": "LoadImage", "inputs": {"image": img_name}},
    }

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
    wf["4"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}}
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
            "steps": int(steps),
            "cfg": float(cfg),
            "sampler_name": "euler",
            "scheduler": "simple",
            "denoise": float(denoise),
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


def composite_page1_studio_relight(
    raw_models_path: Path,
    alpha_mask_path: Path,
    gen_bytes: bytes,
    out_lit_path: Path,
) -> None:
    """ComfyUI stüdyo ışığını ve 3B sayfa gölgesini taşırırken CNC kapak geometrisini %100 piksel kilidiyle korur."""
    raw_pil = Image.open(raw_models_path).convert("RGB")
    gen_pil = Image.open(io.BytesIO(gen_bytes)).convert("RGB")
    if gen_pil.size != raw_pil.size:
        gen_pil = gen_pil.resize(raw_pil.size, Image.Resampling.LANCZOS)

    alpha_img = Image.open(alpha_mask_path).convert("RGBA").getchannel("A")
    if alpha_img.size != raw_pil.size:
        alpha_img = alpha_img.resize(raw_pil.size, Image.Resampling.LANCZOS)

    w, h = raw_pil.size
    blur_r = max(3.5, round(w / 290.0, 1))
    raw_env_pil = raw_pil.filter(ImageFilter.GaussianBlur(radius=blur_r))
    gen_env_pil = gen_pil.filter(ImageFilter.GaussianBlur(radius=blur_r))

    raw_arr = np.asarray(raw_pil, dtype=np.float32)
    gen_arr = np.asarray(gen_pil, dtype=np.float32)
    raw_env = np.asarray(raw_env_pil, dtype=np.float32)
    gen_env = np.asarray(gen_env_pil, dtype=np.float32)
    alpha = (np.asarray(alpha_img, dtype=np.float32) / 255.0)[..., None]

    # 1. Kapak İçi: CNC yüksek-frekans çizgi detayını korurken ComfyUI ışık/kontrast geçişini aktar
    door_mask = alpha[..., 0] > 0.45
    if np.any(door_mask):
        raw_luma = 0.299 * raw_env[..., 0] + 0.587 * raw_env[..., 1] + 0.114 * raw_env[..., 2]
        gen_luma = 0.299 * gen_env[..., 0] + 0.587 * gen_env[..., 1] + 0.114 * gen_env[..., 2]

        raw_mean_luma = float(np.mean(raw_luma[door_mask]))
        gen_mean_luma = float(np.mean(gen_luma[door_mask]))
        norm_raw = raw_luma / max(raw_mean_luma, 12.0)
        norm_gen = gen_luma / max(gen_mean_luma, 12.0)
        rel_gain = np.clip(norm_gen / np.maximum(norm_raw, 0.08), 0.84, 1.18)[..., None]

        # Kapak ortalama rengini %68 referansa kilitleyerek renk sapmasını engelle
        raw_mean_rgb = np.mean(raw_arr[door_mask], axis=0)
        gen_mean_rgb = np.mean(gen_arr[door_mask], axis=0)
        gen_color_locked = np.clip(gen_arr + (raw_mean_rgb - gen_mean_rgb) * 0.72, 0.0, 255.0)

        high_detail = raw_arr - raw_env
        relit_env = np.clip(raw_env * (0.52 + 0.48 * rel_gain), 0.0, 255.0)
        relit_base = np.clip(relit_env + high_detail, 0.0, 255.0)
        lit_doors = np.clip(0.76 * relit_base + 0.24 * gen_color_locked, 0.0, 255.0)
    else:
        lit_doors = raw_arr

    # 2. Sayfa Dışı (#FFFFFF Zemin) + Doğal 3B Temas ve Yumuşak Düşme Gölgesi
    px_unit = max(1, int(round(w / 1000.0)))
    contact_shift = ImageChops.offset(alpha_img, 2 * px_unit, 3 * px_unit).filter(ImageFilter.GaussianBlur(radius=3.5 * px_unit))
    drop_shift = ImageChops.offset(alpha_img, 7 * px_unit, 10 * px_unit).filter(ImageFilter.GaussianBlur(radius=12.0 * px_unit))
    shadow_zone_mask = alpha_img.filter(ImageFilter.GaussianBlur(radius=16.0 * px_unit))

    contact_arr = (np.asarray(contact_shift, dtype=np.float32) / 255.0) * 0.135
    drop_arr = (np.asarray(drop_shift, dtype=np.float32) / 255.0) * 0.075
    zone_arr = np.clip((np.asarray(shadow_zone_mask, dtype=np.float32) / 255.0) * 1.35, 0.0, 1.0)

    # ComfyUI'dan gelen gölge yoğunluğunu sadece kapak çevresindeki beyaz zeminde yumuşak harmanla
    gen_bg_luma = 0.299 * gen_arr[..., 0] + 0.587 * gen_arr[..., 1] + 0.114 * gen_arr[..., 2]
    ai_shadow_density = np.clip((253.0 - gen_bg_luma) / 140.0, 0.0, 0.16) * zone_arr
    combined_shadow = np.clip(np.maximum(contact_arr + drop_arr, ai_shadow_density * 0.85 + drop_arr * 0.5), 0.0, 0.22)[..., None]

    # Nötr soğuk-gri stüdyo gölgesi üzerinde saf #FFFFFF arka plan kilidi
    shadow_tone = np.array([[[26.0, 30.0, 36.0]]], dtype=np.float32)
    white_bg = np.full_like(raw_arr, 255.0)
    bg_with_shadow = white_bg * (1.0 - combined_shadow) + shadow_tone * combined_shadow

    final_arr = np.clip(lit_doors * alpha + bg_with_shadow * (1.0 - alpha), 0.0, 255.0).astype(np.uint8)
    Image.fromarray(final_arr, mode="RGB").save(out_lit_path, format="PNG", optimize=True)


def run_comfy_page1_studio_relight(
    series_json_path: Path,
    out_dir: Path,
    server_url: str | None = None,
) -> Path:
    """Yazısız Sayfa 1 modellerine ComfyUI GPU ile stüdyo çekimi ışıklandırma & hafif 3B gölge ekler."""
    raw_models_path = out_dir / "page1_models_only.png"
    alpha_mask_path = out_dir / "page1_models_alpha.png"
    out_lit_path = out_dir / "page1_studio_lit.png"
    if not raw_models_path.exists():
        raise FileNotFoundError(f"Yazısız Sayfa 1 görseli bulunamadı: {raw_models_path}")

    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    url = (server_url or COMFY_PRINT_ENHANCE_CONFIG["server_url"]).rstrip("/")
    check_server_online(url)
    object_info = get_object_info(url)

    qwen_info = _inspect_qwen_nodes(object_info)
    prompt_text = build_page1_studio_relight_prompt(meta)
    prefix = f"kcf_p1lit_{meta.get('series_slug', 'seri')}_"

    try:
        img_up = upload_image(url, raw_models_path, f"{prefix}raw.png")
        seed = 202611 + int(meta.get("page_left_number", 6))
        if qwen_info is not None:
            workflow = build_qwen_studio_relight_workflow(
                img_name=img_up,
                prompt_text=prompt_text,
                qwen_info=qwen_info,
                seed=seed,
                denoise=float(COMFY_PRINT_ENHANCE_CONFIG.get("relight_denoise", 0.28)),
                steps=int(COMFY_PRINT_ENHANCE_CONFIG.get("relight_steps", 16)),
                cfg=float(COMFY_PRINT_ENHANCE_CONFIG.get("relight_cfg", 2.5)),
                prefix=f"{prefix}qwen",
            )
            engine_label = f"Qwen-Image-Edit ({qwen_info['unet']})"
        else:
            workflow = build_flux_img2img_relight_workflow(
                img_name=img_up,
                prompt_text=prompt_text,
                object_info=object_info,
                seed=seed,
                denoise=0.24,
                steps=18,
                prefix=f"{prefix}flux",
            )
            if workflow is None:
                raise ComfyUnavailableError("ComfyUI içinde Qwen-Image-Edit veya Flux stüdyo ışıklandırma modeli bulunamadı.")
            engine_label = "Flux.1 Dev Img2Img"

        print(f"[ComfyUI-Sayfa1] GPU Stüdyo Işık & 3B Gölge Katmanı başlatıldı ({engine_label})...")
        gen_bytes = execute_workflow_and_download(url, workflow, timeout_sec=COMFY_CONFIG["timeout_sec"])
        if alpha_mask_path.exists():
            composite_page1_studio_relight(raw_models_path, alpha_mask_path, gen_bytes, out_lit_path)
        else:
            Image.open(io.BytesIO(gen_bytes)).convert("RGB").save(out_lit_path, format="PNG", optimize=True)
        print(f"[ComfyUI-Sayfa1] Stüdyo ışıklandırılmış Sayfa 1 hazır: {out_lit_path.name}")
        return out_lit_path
    finally:
        free_vram(url)


def run_comfy_print_upscale(
    input_png_path: Path,
    out_png_path: Path,
    is_studio_white_page: bool = False,
    alpha_mask_path: Path | None = None,
    meta: dict | None = None,
    server_url: str | None = None,
) -> Path:
    """Yazısız katalog görsellerini ComfyUI GPU ile maksimum baskı netliğine (~3500 px / ~423 DPI) yükseltir."""
    if not input_png_path.exists():
        raise FileNotFoundError(f"Baskı yükseltme girdisi bulunamadı: {input_png_path}")

    with Image.open(input_png_path) as im:
        src_w, src_h = im.size
    target_long = max(2400, int(COMFY_PRINT_ENHANCE_CONFIG.get("print_target_px", 3500)))
    if src_w >= src_h:
        tgt_w = target_long
        tgt_h = max(600, int(round(target_long * (src_h / max(1, src_w)))))
    else:
        tgt_h = target_long
        tgt_w = max(600, int(round(target_long * (src_w / max(1, src_h)))))

    url = (server_url or COMFY_PRINT_ENHANCE_CONFIG["server_url"]).rstrip("/")
    check_server_online(url)
    object_info = get_object_info(url)

    up_info = _inspect_upscale_nodes(object_info)
    qwen_info = _inspect_qwen_nodes(object_info)
    has_sharpen = "ImageSharpen" in object_info
    has_scale = "ImageScale" in object_info
    slug = (meta or {}).get("series_slug", "seri")
    tag = "p1" if is_studio_white_page else "p2"
    prefix = f"kcf_print_{tag}_{slug}_"

    try:
        up_name = upload_image(url, input_png_path, f"{prefix}in.png")
        wf: dict = {"10": {"class_type": "LoadImage", "inputs": {"image": up_name}}}
        last_img_ref = ["10", 0]

        if up_info is not None:
            # Yol A: Neural 4x ESRGAN / UltraSharp GPU Süper-Çözünürlük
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
                    "inputs": {"image": last_img_ref, "sharpen_radius": 1, "sigma": 0.55, "alpha": 0.22},
                }
                last_img_ref = ["23", 0]
            wf["60"] = {"class_type": "SaveImage", "inputs": {"images": last_img_ref, "filename_prefix": f"{prefix}esrgan"}}
            mode_desc = f"GPU Neural Upscale ({up_info['upscale_model']} -> {tgt_w}x{tgt_h})"

        elif (not is_studio_white_page) and (qwen_info is not None):
            # Yol B (Sayfa 2 Mutfak, ESRGAN yoksa): Qwen GPU Düşük-Denoise Doku Netleştirme + GPU Lanczos + Sharpen
            mid_w = max(1024, min(1408, int(round(src_w / 16.0)) * 16))
            mid_h = max(1024, min(1408, int(round(src_h / 16.0)) * 16))
            refine_prompt = (
                "Ultra-crisp 8k commercial print architectural kitchen photography clarity enhancement. "
                "Strictly keep all cabinets, doors, CNC ridge profiles, counters, walls, lighting, and room layout 100% identical. "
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
            )
            if has_scale:
                wf["55"] = {
                    "class_type": "ImageScale",
                    "inputs": {"image": ["15", 0], "upscale_method": "lanczos", "width": tgt_w, "height": tgt_h, "crop": "disabled"},
                }
                tail_ref = ["55", 0]
            else:
                tail_ref = ["15", 0]
            if has_sharpen:
                wf["56"] = {
                    "class_type": "ImageSharpen",
                    "inputs": {"image": tail_ref, "sharpen_radius": 1, "sigma": 0.60, "alpha": 0.25},
                }
                tail_ref = ["56", 0]
            wf["16"] = {"class_type": "SaveImage", "inputs": {"images": tail_ref, "filename_prefix": f"{prefix}qwen_print"}}
            mode_desc = f"Qwen GPU Doku Netleştirme + {tgt_w}x{tgt_h} Baskı Ölçeği"

        elif has_scale:
            # Yol C (Sayfa 1 Beyaz Zemin, ESRGAN yoksa): Çizgileri hiç eritmeden GPU Lanczos + ImageSharpen
            wf["22"] = {
                "class_type": "ImageScale",
                "inputs": {"image": last_img_ref, "upscale_method": "lanczos", "width": tgt_w, "height": tgt_h, "crop": "disabled"},
            }
            last_img_ref = ["22", 0]
            if has_sharpen:
                wf["23"] = {
                    "class_type": "ImageSharpen",
                    "inputs": {"image": last_img_ref, "sharpen_radius": 1, "sigma": 0.62, "alpha": 0.26},
                }
                last_img_ref = ["23", 0]
            wf["60"] = {"class_type": "SaveImage", "inputs": {"images": last_img_ref, "filename_prefix": f"{prefix}gpu_sharp"}}
            mode_desc = f"GPU Lanczos + ImageSharpen ({tgt_w}x{tgt_h})"
        else:
            raise ComfyUnavailableError("ComfyUI içinde baskı büyütme düğümü bulunamadı.")

        print(f"[ComfyUI-Baskı] {input_png_path.name} büyütülüyor ({mode_desc})...")
        out_bytes = execute_workflow_and_download(url, wf, timeout_sec=COMFY_CONFIG["timeout_sec"])
        res_pil = Image.open(io.BytesIO(out_bytes)).convert("RGB")
        if res_pil.size != (tgt_w, tgt_h):
            res_pil = res_pil.resize((tgt_w, tgt_h), Image.Resampling.LANCZOS)

        # Sayfa 1'de kapak + 3B gölge bölgesi dışındaki beyaz kenarların saf #FFFFFF kalmasını garantile
        if is_studio_white_page and alpha_mask_path and alpha_mask_path.exists():
            a_up = Image.open(alpha_mask_path).convert("RGBA").getchannel("A").resize((tgt_w, tgt_h), Image.Resampling.LANCZOS)
            halo = a_up.filter(ImageFilter.GaussianBlur(radius=max(16.0, tgt_w / 110.0)))
            halo_arr = (np.asarray(halo, dtype=np.float32) / 255.0)[..., None]
            res_arr = np.asarray(res_pil, dtype=np.float32)
            # Yalnız kenarlarda (>99% beyaz bölgede) kesin saf beyaz kilitle
            outer_white = halo_arr < 0.015
            res_arr = np.where(outer_white, 255.0, res_arr)
            res_pil = Image.fromarray(np.clip(res_arr, 0.0, 255.0).astype(np.uint8), mode="RGB")

        res_pil.save(out_png_path, format="PNG", optimize=True)
        print(f"[ComfyUI-Baskı] Baskı kalitesi görsel hazır: {out_png_path.name} ({tgt_w}x{tgt_h} px)")
        return out_png_path
    finally:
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
