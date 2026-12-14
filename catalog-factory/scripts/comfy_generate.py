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

import requests
from PIL import Image, ImageFilter

try:
    import websocket  # type: ignore
except ImportError:
    websocket = None

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import COMFY_CONFIG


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


def main() -> None:
    parser = argparse.ArgumentParser(description="ComfyUI Flux.1 Dev ControlNet Sahne Giydirme İstemcisi")
    parser.add_argument("--series-json", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--comfy-url", default=None)
    args = parser.parse_args()
    run_comfy_scene_generation(Path(args.series_json), Path(args.out_dir), args.comfy_url)


if __name__ == "__main__":
    main()
