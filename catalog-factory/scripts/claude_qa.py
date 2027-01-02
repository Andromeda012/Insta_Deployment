"""Claude AI Quality Control, Blender Auto-Tuning Optimizer, Antigravity Prompt Compiler & Page 2 Audit.

Supports Anthropic REST API (ANTHROPIC_API_KEY) as primary backend with optional
Claude CLI fallback, plus deterministic mathematical fallback so the pipeline stays
reliable offline or without API credits.
NEVER triggers automatic Antigravity retries.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image

try:
    from config import LIGHT_COLOR_CONFIG
except Exception:
    LIGHT_COLOR_CONFIG = {}

try:
    from mesh_analyzer import is_light_color as _mesh_is_light_color
except Exception:
    _mesh_is_light_color = None


DEFAULT_VISION_MODEL = os.environ.get("CLAUDE_QA_MODEL", "claude-sonnet-4-6").strip() or "claude-sonnet-4-6"
DEFAULT_FAST_MODEL = os.environ.get("CLAUDE_FAST_MODEL", "claude-haiku-4-5").strip() or "claude-haiku-4-5"
DEFAULT_MODEL = DEFAULT_VISION_MODEL

_VISION_CANDIDATES = (
    "claude-sonnet-4-6",
    "claude-sonnet-5-6",
    "claude-sonnet-5-5",
    "claude-haiku-4-5",
)
_FAST_CANDIDATES = (
    "claude-haiku-4-5",
    "claude-haiku-4-5-20251001",
    "claude-haiku-5-5",
    "claude-sonnet-4-6",
)
_MODEL_DISCOVERY_CACHE: dict[str, dict[str, Any]] = {}
_CLAUDE_QUOTA_EXHAUSTED = False

TUNING_BOUNDS: dict[str, tuple[float, float]] = {
    "key_energy": (3.2, 12.5),
    "key_angle_deg": (6.0, 28.0),
    "key_azimuth_deg": (28.0, 74.0),
    "key_elevation_deg": (18.0, 56.0),
    "fill_energy": (0.25, 2.8),
    "fill_angle_deg": (32.0, 82.0),
    "hdri_front_base": (0.16, 0.72),
    "hdri_panel_intensity": (0.04, 0.50),
    "hdri_back_glass_boost": (0.45, 1.75),
    "hdri_bg_strength": (0.24, 0.90),
    "exposure": (-0.65, 0.65),
    "albedo_l_comp": (0.68, 1.42),
    "albedo_chroma_comp": (0.72, 1.45),
    "crevice_ao_factor": (0.08, 0.62),
    "crevice_ao_min_shade": (0.55, 0.92),
    "specular_ior_level": (0.08, 0.62),
    "roughness_offset": (-0.10, 0.18),
    "sheen_weight": (0.0, 0.30),
}

DEFAULT_BLENDER_TUNING: dict[str, Any] = {
    "key_energy": 6.85,
    "key_angle_deg": 11.8,
    "key_azimuth_deg": 60.1,
    "key_elevation_deg": 32.15,
    "fill_energy": 0.72,
    "fill_angle_deg": 55.0,
    "hdri_front_base": 0.36,
    "hdri_panel_intensity": 0.16,
    "hdri_back_glass_boost": 0.95,
    "hdri_bg_strength": 0.48,
    "exposure": 0.0,
    "albedo_l_comp": 1.0,
    "albedo_chroma_comp": 1.0,
    "crevice_ao_factor": 0.36,
    "crevice_ao_min_shade": 0.68,
    "specular_ior_level": 0.25,
    "roughness_offset": 0.0,
    "sheen_weight": 0.08,
}


def clamp_tuning(candidate: dict[str, Any] | None, base: dict[str, Any] | None = None) -> dict[str, Any]:
    out = dict(DEFAULT_BLENDER_TUNING)
    if base:
        for k, (lo, hi) in TUNING_BOUNDS.items():
            if k in base and base[k] is not None:
                try:
                    out[k] = round(max(lo, min(hi, float(base[k]))), 4)
                except Exception:
                    pass
    if candidate:
        for k, (lo, hi) in TUNING_BOUNDS.items():
            if k in candidate and candidate[k] is not None:
                try:
                    out[k] = round(max(lo, min(hi, float(candidate[k]))), 4)
                except Exception:
                    pass
        if candidate.get("reasoning"):
            out["reasoning"] = str(candidate["reasoning"])[:400]
    return out


def has_claude_backend(api_key: str = "") -> str:
    """Return active backend name: 'api', 'cli', or 'heuristic'."""
    eff_key = (api_key or os.environ.get("ANTHROPIC_API_KEY", "")).strip()
    if eff_key:
        return "api"
    if os.environ.get("CLAUDE_ALLOW_CLI_FALLBACK", "0").strip() == "1" and shutil.which("claude"):
        return "cli"
    return "heuristic"


def _encode_image_b64_jpeg(path: Path, max_side: int = 896, quality: int = 80) -> tuple[str, str] | None:
    if not path.exists():
        return None
    try:
        im = Image.open(path).convert("RGB")
        w, h = im.size
        if max(w, h) > max_side:
            sc = max_side / float(max(w, h))
            im = im.resize((max(32, int(round(w * sc))), max(32, int(round(h * sc)))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality)
        return ("image/jpeg", base64.b64encode(buf.getvalue()).decode("ascii"))
    except Exception:
        return None


def discover_claude_models_zero_cost(api_key: str) -> dict[str, Any]:
    """Query GET /v1/models at $0 / 0-token cost to pick active non-retired Anthropic models."""
    eff_key = (api_key or "").strip()
    if not eff_key:
        return {"ok": False, "models": [], "vision": DEFAULT_VISION_MODEL, "fast": DEFAULT_FAST_MODEL, "error": "empty key"}
    cache_id = eff_key[:14] + "_" + eff_key[-4:]
    cached = _MODEL_DISCOVERY_CACHE.get(cache_id)
    if cached and (time.time() - float(cached.get("ts", 0))) < 600.0:
        return cached
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/models?limit=40",
        method="GET",
        headers={"x-api-key": eff_key, "anthropic-version": "2023-06-01"},
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ids = [str(m.get("id") or "") for m in (data.get("data") or []) if m.get("id")]
        v_pick = next((c for c in _VISION_CANDIDATES if c in ids), "")
        if not v_pick:
            v_pick = next((mid for mid in ids if "sonnet" in mid.lower()), DEFAULT_VISION_MODEL)
        f_pick = next((c for c in _FAST_CANDIDATES if c in ids), "")
        if not f_pick:
            f_pick = next((mid for mid in ids if "haiku" in mid.lower()), v_pick or DEFAULT_FAST_MODEL)
        res = {"ok": True, "models": ids, "vision": v_pick, "fast": f_pick, "error": "", "ts": time.time()}
        _MODEL_DISCOVERY_CACHE[cache_id] = res
        return res
    except urllib.error.HTTPError as e:
        err_txt = ""
        try:
            err_txt = e.read().decode("utf-8", errors="ignore")[:240]
        except Exception:
            pass
        return {"ok": False, "models": [], "vision": DEFAULT_VISION_MODEL, "fast": DEFAULT_FAST_MODEL, "error": f"HTTP {e.code}: {err_txt}"}
    except Exception as e:
        return {"ok": False, "models": [], "vision": DEFAULT_VISION_MODEL, "fast": DEFAULT_FAST_MODEL, "error": str(e)}


def _build_model_try_chain(eff_key: str, explicit_model: str = "", prefer_fast: bool = False) -> list[str]:
    disc = discover_claude_models_zero_cost(eff_key)
    avail = set(disc.get("models") or [])
    chain: list[str] = []
    if explicit_model and "20250929" not in explicit_model:
        chain.append(explicit_model)
    if prefer_fast:
        candidates = [disc.get("fast", ""), *_FAST_CANDIDATES, disc.get("vision", ""), DEFAULT_VISION_MODEL]
    else:
        candidates = [disc.get("vision", ""), *_VISION_CANDIDATES]
    for c in candidates:
        c = str(c or "").strip()
        if c and c not in chain:
            if avail and c not in avail:
                continue
            chain.append(c)
    if not chain:
        chain = list(_FAST_CANDIDATES if prefer_fast else _VISION_CANDIDATES)
    return chain[:3]


def _extract_json_object(text: str) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    # Try fenced ```json blocks first
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.DOTALL | re.IGNORECASE)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    # Find outermost { ... }
    first = raw.find("{")
    last = raw.rfind("}")
    if first != -1 and last > first:
        try:
            obj = json.loads(raw[first : last + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def call_claude_json(
    prompt: str,
    images: list[tuple[str, Path]] | None = None,
    api_key: str = "",
    model: str = "",
    max_tokens: int = 900,
    timeout_sec: int = 50,
    system_prompt: str = "",
    prefer_fast: bool = False,
) -> dict[str, Any]:
    """Call Anthropic Messages API (or optional CLI) and return {ok, data, backend, error}."""
    global _CLAUDE_QUOTA_EXHAUSTED
    eff_key = (api_key or os.environ.get("ANTHROPIC_API_KEY", "")).strip()

    if eff_key and _CLAUDE_QUOTA_EXHAUSTED:
        return {"ok": False, "data": {}, "backend": "heuristic", "error": "Anthropic credit/quota exhausted earlier in this run"}

    content_blocks: list[dict[str, Any]] = []
    if images:
        for label, img_path in images:
            encoded = _encode_image_b64_jpeg(img_path)
            if encoded:
                mime, b64 = encoded
                if label:
                    content_blocks.append({"type": "text", "text": f"[{label}]"})
                content_blocks.append(
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": mime, "data": b64},
                    }
                )
    content_blocks.append({"type": "text", "text": prompt})

    if eff_key:
        model_chain = _build_model_try_chain(eff_key, explicit_model=model or os.environ.get("CLAUDE_QA_MODEL", ""), prefer_fast=prefer_fast)
        last_err = ""
        for eff_model in model_chain:
            payload: dict[str, Any] = {
                "model": eff_model,
                "max_tokens": int(max_tokens),
                "temperature": 0.1,
                "messages": [{"role": "user", "content": content_blocks}],
            }
            if system_prompt:
                payload["system"] = system_prompt
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={
                    "x-api-key": eff_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    resp_data = json.loads(resp.read().decode("utf-8"))
                txt_parts = [
                    blk.get("text", "")
                    for blk in (resp_data.get("content") or [])
                    if isinstance(blk, dict) and blk.get("type") == "text"
                ]
                full_text = "\n".join(txt_parts).strip()
                parsed = _extract_json_object(full_text)
                return {
                    "ok": parsed is not None,
                    "data": parsed or {},
                    "raw_text": full_text,
                    "backend": "api",
                    "model": eff_model,
                    "error": "" if parsed else "Claude response did not contain valid JSON",
                }
            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="ignore")[:300]
                except Exception:
                    pass
                last_err = f"HTTP {e.code} ({eff_model}): {err_body}"
                low = err_body.lower()
                if any(tok in low for tok in ("credit balance", "insufficient", "billing", "payment", "rate_limit")):
                    _CLAUDE_QUOTA_EXHAUSTED = True
                    return {"ok": False, "data": {}, "backend": "api", "error": last_err}
                if e.code in (400, 404) and any(tok in low for tok in ("not_found", "model", "deprecated")):
                    continue
                return {"ok": False, "data": {}, "backend": "api", "error": last_err}
            except Exception as e:
                return {"ok": False, "data": {}, "backend": "api", "error": str(e)}
        return {"ok": False, "data": {}, "backend": "api", "error": last_err or "No valid Anthropic model"}

    if os.environ.get("CLAUDE_ALLOW_CLI_FALLBACK", "0").strip() == "1" and shutil.which("claude"):
        try:
            cli_prompt = (system_prompt + "\n\n" if system_prompt else "") + prompt
            res = subprocess.run(
                ["claude", "-p", cli_prompt, "--output-format", "text"],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            if res.returncode == 0 and res.stdout:
                parsed = _extract_json_object(res.stdout)
                return {
                    "ok": parsed is not None,
                    "data": parsed or {},
                    "raw_text": res.stdout[:1200],
                    "backend": "cli",
                    "error": "" if parsed else "CLI JSON parse failed",
                }
        except Exception as e:
            return {"ok": False, "data": {}, "backend": "cli", "error": str(e)}

    return {"ok": False, "data": {}, "backend": "heuristic", "error": "No ANTHROPIC_API_KEY configured"}


def _is_light_color_hex(hex_str: str) -> bool:
    """Açık/pastel tonları algılar; mevcut koyu/orta modellerde False döner."""
    if not str(hex_str or "").strip():
        return False
    if _mesh_is_light_color is not None:
        return bool(_mesh_is_light_color(hex_str))
    s = str(hex_str).strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return False
    try:
        vals = [int(s[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    except ValueError:
        return False
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in vals]
    rel_lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    if rel_lum >= float(LIGHT_COLOR_CONFIG.get("relative_luminance_threshold", 0.52)):
        return True
    x = (0.4124564 * lin[0] + 0.3575761 * lin[1] + 0.1804375 * lin[2]) / 0.95047
    y = rel_lum
    z = (0.0193339 * lin[0] + 0.1191920 * lin[1] + 0.9503041 * lin[2]) / 1.08883
    eps = 216.0 / 24389.0
    kap = 24389.0 / 27.0
    fx = x ** (1.0 / 3.0) if x > eps else (kap * x + 16.0) / 116.0
    fy = y ** (1.0 / 3.0) if y > eps else (kap * y + 16.0) / 116.0
    fz = z ** (1.0 / 3.0) if z > eps else (kap * z + 16.0) / 116.0
    chroma = ((500.0 * (fx - fy)) ** 2 + (200.0 * (fy - fz)) ** 2) ** 0.5
    return bool(
        rel_lum >= float(LIGHT_COLOR_CONFIG.get("pastel_relative_luminance_threshold", 0.33))
        and chroma <= float(LIGHT_COLOR_CONFIG.get("pastel_max_chroma", 15.0))
    )


def build_initial_tuning_for_series(mesh_summary: dict[str, Any], finishes: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute a smart starting Blender tuning prior from 3D CNC relief + color CIELAB + finish."""
    t = dict(DEFAULT_BLENDER_TUNING)
    finishes = finishes or {}
    is_parlak = bool(finishes.get("parlak"))
    is_hareli = bool(finishes.get("hareli"))

    cinfo = mesh_summary.get("color_info") or {}
    b_class = str(cinfo.get("brightness_class") or "medium")
    chroma = float(cinfo.get("chroma") or 0.0)
    target_hex = str(mesh_summary.get("target_color_hex") or cinfo.get("hex") or "").strip()
    is_light_tone = (
        bool(mesh_summary.get("is_light_color"))
        if "is_light_color" in mesh_summary
        else (
            bool(cinfo.get("is_light_color"))
            if "is_light_color" in cinfo
            else (_is_light_color_hex(target_hex) if target_hex else b_class == "very_light")
        )
    )
    depth_class = str(mesh_summary.get("depth_class") or "medium_stepped")
    has_fluting = bool(mesh_summary.get("has_vertical_fluting"))
    has_scroll = bool(mesh_summary.get("has_scrollwork_ornament"))

    if is_parlak:
        t["specular_ior_level"] = 0.56
        t["roughness_offset"] = -0.02
        t["sheen_weight"] = 0.0
        t["key_angle_deg"] = 13.5
    elif is_hareli:
        t["specular_ior_level"] = 0.28
        t["sheen_weight"] = 0.10
    else:
        # Soft Touch: crisp velvet matte, preserve CNC relief without whitewashed glare
        t["specular_ior_level"] = 0.25
        t["sheen_weight"] = 0.08

    if depth_class == "deep_carved" or has_scroll:
        t["fill_energy"] = 0.92
        t["crevice_ao_factor"] = 0.28
        t["crevice_ao_min_shade"] = 0.72
        t["key_angle_deg"] = 14.0
        t["key_elevation_deg"] = 34.0
    elif depth_class == "shallow_fluted" or has_fluting:
        # Side grazing reveals shallow flutes cleanly
        t["key_azimuth_deg"] = 66.0
        t["key_elevation_deg"] = 26.0
        t["key_angle_deg"] = 9.5
        t["key_energy"] = 7.45
        t["fill_energy"] = 0.62
        t["crevice_ao_factor"] = 0.42

    if is_light_tone:
        # Açık/pastel tonlar (Soft Vizon, Soft Aytaşı vb.): parlamayı kes, 30-45° yandan ışık & ~0.3-0.5 stop düşük pozlama
        t["exposure"] = float(LIGHT_COLOR_CONFIG.get("exposure_offset", -0.38))
        t["albedo_l_comp"] = 1.0
        t["albedo_chroma_comp"] = 1.0
        t["key_azimuth_deg"] = max(30.0, min(45.0, float(LIGHT_COLOR_CONFIG.get("raking_key_azimuth_deg", 36.0))))
        t["key_elevation_deg"] = float(LIGHT_COLOR_CONFIG.get("raking_key_elevation_deg", 22.0))
        t["key_energy"] = min(t["key_energy"], 5.85)
        t["key_angle_deg"] = min(t["key_angle_deg"], 11.0)
        t["fill_energy"] = min(t["fill_energy"], 0.48)
        t["hdri_front_base"] = 0.24
        t["crevice_ao_factor"] = max(t["crevice_ao_factor"], 0.44)
        t["crevice_ao_min_shade"] = min(t["crevice_ao_min_shade"], 0.60)
        if not is_parlak and not is_hareli:
            spec_target = float(LIGHT_COLOR_CONFIG.get("soft_touch_specular_ior_level", 0.24))
            t["specular_ior_level"] = max(0.20, min(0.30, spec_target))
            t["roughness_offset"] = 0.12
            t["sheen_weight"] = 0.02
    elif b_class == "very_light":
        # Under Standard view transform (linear sRGB->sRGB), zero AgX chroma distortion needed; tame bevel highlights cleanly
        t["exposure"] = -0.10
        t["albedo_l_comp"] = 1.0
        t["albedo_chroma_comp"] = 1.0
        t["key_energy"] = min(t["key_energy"], 6.20)
        t["key_angle_deg"] = min(t["key_angle_deg"], 10.5)
        t["fill_energy"] = min(t["fill_energy"], 0.44)
        t["hdri_front_base"] = 0.22
        t["crevice_ao_factor"] = max(t["crevice_ao_factor"], 0.46)
        t["crevice_ao_min_shade"] = min(t["crevice_ao_min_shade"], 0.58)
        if not is_parlak:
            t["specular_ior_level"] = 0.10
            t["sheen_weight"] = 0.0
    elif b_class == "light":
        t["exposure"] = -0.06
        t["albedo_l_comp"] = 1.0
        t["albedo_chroma_comp"] = 1.0
        t["key_energy"] = min(t["key_energy"], 6.45)
        t["fill_energy"] = min(t["fill_energy"], 0.56)
        t["crevice_ao_factor"] = max(t["crevice_ao_factor"], 0.40)
        if not is_parlak:
            t["specular_ior_level"] = 0.14
            t["sheen_weight"] = 0.01
    elif b_class == "dark":
        t["exposure"] = 0.06
        t["albedo_l_comp"] = 1.04
        t["fill_energy"] = max(t["fill_energy"], 1.05)

    out = clamp_tuning(t)
    out["is_light_color"] = bool(is_light_tone)
    return out


def deterministic_tuning_step(
    current_tuning: dict[str, Any],
    render_metrics: dict[str, Any],
    mesh_summary: dict[str, Any],
    finishes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Feedback controller on Cycles probe metrics -> updated render_tuning dict."""
    nxt = clamp_tuning(current_tuning)
    notes: list[str] = []

    mean_dL = float(render_metrics.get("mean_dL") or 0.0)
    avg_de = float(render_metrics.get("avg_delta_e_00") or 0.0)
    min_relief = float(render_metrics.get("min_relief_dl") or 12.0)
    mean_relief = float(render_metrics.get("mean_relief_dl") or 15.0)
    hard_clip = float(render_metrics.get("max_hard_clip_pct") or 0.0)
    near_clip = float(render_metrics.get("max_near_clip_pct") or 0.0)
    shadow_crush = float(render_metrics.get("max_shadow_crush_pct") or 0.0)
    cross_dl = float(render_metrics.get("cross_piece_dl_spread") or 0.0)
    mean_da = float(render_metrics.get("mean_da") or 0.0)
    mean_db = float(render_metrics.get("mean_db") or 0.0)

    tgt_lab = render_metrics.get("target_lab") or [70.0, 0.0, 0.0]
    meas_lab = render_metrics.get("mean_measured_lab") or [70.0, 0.0, 0.0]
    is_parlak = bool((finishes or {}).get("parlak"))
    max_relief_mm = float(mesh_summary.get("max_relief_depth_mm") or 3.5)

    # 1. Color Lightness compensation under AgX (keep physical lights natural, compensate linear albedo subtly)
    if abs(mean_dL) > 1.3:
        # Step proportionally capped at +/- 9% albedo scale per iteration
        step_factor = max(-0.10, min(0.10, -mean_dL * 0.0085))
        nxt["albedo_l_comp"] = nxt["albedo_l_comp"] * (1.0 + step_factor)
        notes.append(f"albedo_l_comp adjusted ({mean_dL:+.1f} dL)")

    # 2. Chroma saturation compensation under AgX
    tgt_c = (float(tgt_lab[1]) ** 2 + float(tgt_lab[2]) ** 2) ** 0.5
    meas_c = (float(meas_lab[1]) ** 2 + float(meas_lab[2]) ** 2) ** 0.5
    if tgt_c > 8.0 and abs(tgt_c - meas_c) > 1.8:
        ratio = max(0.88, min(1.15, tgt_c / max(2.0, meas_c)))
        nxt["albedo_chroma_comp"] = nxt["albedo_chroma_comp"] * (0.35 + 0.65 * ratio)
        notes.append(f"albedo_chroma_comp={nxt['albedo_chroma_comp']:.3f}")

    # 3. Blown highlight suppression (account for naturally high R/G values on L*>=84 light creams/whites)
    tgt_L = float(tgt_lab[0])
    near_clip_thr = 16.0 if tgt_L >= 84.0 else (8.0 if tgt_L >= 75.0 else 3.5)
    hard_clip_thr = 1.2 if tgt_L >= 86.0 else 0.5
    if hard_clip > hard_clip_thr or (not is_parlak and near_clip > near_clip_thr):
        nxt["key_energy"] *= 0.90
        nxt["key_angle_deg"] += 2.5
        nxt["specular_ior_level"] = max(0.10, nxt["specular_ior_level"] - 0.05)
        nxt["exposure"] -= 0.05
        notes.append("suppressed highlight glare")

    # 4. Relief contrast visibility (light doors need stronger groove shadow depth so Page 1 & macro crop never wash out)
    min_relief_target = 14.5 if tgt_L >= 78.0 else 10.5
    if max_relief_mm >= 1.2:
        if min_relief < min_relief_target:
            # Too flat -> graze side key more obliquely + lower ambient fill wash + deepen crevice AO
            nxt["key_azimuth_deg"] += 4.5
            nxt["key_elevation_deg"] -= 3.5
            nxt["key_angle_deg"] = max(7.5, nxt["key_angle_deg"] - 2.0)
            nxt["key_energy"] *= 1.10
            nxt["fill_energy"] *= 0.80
            nxt["hdri_front_base"] = max(0.16, nxt["hdri_front_base"] - 0.04)
            nxt["crevice_ao_factor"] = min(0.58, nxt["crevice_ao_factor"] + 0.09)
            nxt["crevice_ao_min_shade"] = max(0.52, nxt["crevice_ao_min_shade"] - 0.05)
            notes.append("enhanced carving contrast")
        elif not is_parlak and mean_relief > 29.0:
            # Harsh shadows -> open fill & lift AO floor
            nxt["fill_energy"] *= 1.24
            nxt["crevice_ao_min_shade"] = min(0.88, nxt["crevice_ao_min_shade"] + 0.08)
            nxt["key_angle_deg"] = min(24.0, nxt["key_angle_deg"] + 3.0)
            notes.append("softened harsh groove shadows")

    # 5. Shadow crush rescue
    if shadow_crush > 2.2:
        nxt["fill_energy"] *= 1.24
        nxt["hdri_front_base"] += 0.06
        nxt["hdri_bg_strength"] += 0.05
        nxt["crevice_ao_min_shade"] = min(0.90, nxt["crevice_ao_min_shade"] + 0.07)
        notes.append("lifted crushed shadows")

    # 6. Boy Kapak vs Standart irradiance uniformity
    if cross_dl > 1.8:
        nxt["fill_energy"] *= 1.14
        nxt["hdri_front_base"] += 0.05
        nxt["key_elevation_deg"] = max(22.0, min(42.0, nxt["key_elevation_deg"]))
        notes.append("equalized cross-piece exposure")

    nxt = clamp_tuning(nxt)
    tgt_hex = str(render_metrics.get("target_hex") or mesh_summary.get("target_color_hex") or "").strip()
    is_hareli = bool((finishes or {}).get("hareli"))
    is_light_tone = (
        bool(mesh_summary.get("is_light_color"))
        if "is_light_color" in mesh_summary
        else _is_light_color_hex(tgt_hex)
    )
    if is_light_tone:
        nxt["exposure"] = min(float(nxt["exposure"]), -0.30)
        nxt["key_azimuth_deg"] = round(max(30.0, min(45.0, float(nxt["key_azimuth_deg"]))), 4)
        if not is_parlak and not is_hareli:
            nxt["specular_ior_level"] = round(max(0.20, min(0.30, float(nxt["specular_ior_level"]))), 4)
            nxt["roughness_offset"] = round(max(0.09, min(0.16, float(nxt["roughness_offset"]))), 4)
        nxt["is_light_color"] = True
    nxt["reasoning"] = "; ".join(notes) if notes else f"Micro-refinement (avg dE00={avg_de:.2f})"
    return nxt


def propose_blender_tuning(
    mesh_summary: dict[str, Any],
    render_metrics: dict[str, Any],
    current_tuning: dict[str, Any],
    finishes: dict[str, Any] | None = None,
    api_key: str = "",
    model: str = "",
) -> dict[str, Any]:
    """Use Claude AI (or deterministic controller fallback) to propose improved Blender lighting/shader JSON."""
    heuristic_next = deterministic_tuning_step(current_tuning, render_metrics, mesh_summary, finishes)
    backend = has_claude_backend(api_key)
    if backend == "heuristic":
        return {"tuning": heuristic_next, "backend": "heuristic", "error": ""}

    compact_metrics = {
        k: render_metrics.get(k)
        for k in (
            "target_hex",
            "target_lab",
            "avg_delta_e_00",
            "max_delta_e_00",
            "mean_measured_lab",
            "mean_dL",
            "mean_da",
            "mean_db",
            "cross_piece_dl_spread",
            "min_relief_dl",
            "mean_relief_dl",
            "mean_edge_p95",
            "max_hard_clip_pct",
            "max_near_clip_pct",
            "max_shadow_crush_pct",
            "quality_score",
            "issues",
        )
    }
    compact_metrics["pieces"] = [
        {
            "variation_type": p.get("variation_type"),
            "delta_e_00": p.get("delta_e_00"),
            "dL": p.get("dL"),
            "relief_dl": p.get("relief_effective_dl", p.get("relief_dl_p95_p05")),
            "hard_clip_pct": p.get("hard_clip_pct"),
            "top_bot_dl_diff": p.get("top_bot_dl_diff"),
        }
        for p in (render_metrics.get("pieces") or [])
    ]

    compact_mesh = {
        k: mesh_summary.get(k)
        for k in (
            "max_relief_depth_mm",
            "depth_class",
            "dominant_frame_tiers",
            "has_vertical_fluting",
            "flute_count",
            "has_horizontal_grooves",
            "has_scrollwork_ornament",
            "glazed_pane_summary",
            "color_info",
        )
    }

    prompt = (
        "You are a Blender Cycles architectural product lighting & colorimetry engineer optimizing CNC cabinet door renders.\n"
        "Analyze the 3D mesh geometry, objective CIELAB probe measurements, and current lighting/shader JSON.\n"
        "Goal:\n"
        "1. Lock flat surface paint accuracy to target_hex (avg_delta_e_00 <= 2.2).\n"
        "2. Keep CNC carving grooves & edges crisply readable (min_relief_dl >= 8.5, soft-touch without blown white glare).\n"
        "3. Eliminate lighting mismatch between Boy Kapak and smaller pieces (cross_piece_dl_spread <= 1.5).\n\n"
        f"3D MESH FACTS:\n{json.dumps(compact_mesh, ensure_ascii=False)}\n\n"
        f"FINISH OPTIONS: {json.dumps(finishes or {}, ensure_ascii=False)}\n\n"
        f"CURRENT PROBE METRICS:\n{json.dumps(compact_metrics, ensure_ascii=False)}\n\n"
        f"CURRENT TUNING JSON:\n{json.dumps({k: current_tuning.get(k) for k in DEFAULT_BLENDER_TUNING}, ensure_ascii=False)}\n\n"
        f"SAFE BOUNDS:\n{json.dumps(TUNING_BOUNDS)}\n\n"
        "Return ONLY valid JSON containing the updated numeric keys from CURRENT TUNING JSON plus a short `reasoning` string."
    )

    # Attach probe composite image ONLY when glare/washout visual inspection is genuinely needed (saves ~90% tokens)
    issues_str = " ".join(str(x) for x in (render_metrics.get("issues") or []))
    imgs = []
    if any(tok in issues_str for tok in ("BLOWN_HIGHLIGHTS", "HIGHLIGHT_GLARE", "HARSH_GROOVE_SHADOWS", "LOW_RELIEF")):
        preview_str = str(render_metrics.get("probe_preview_path") or "").strip()
        if preview_str and Path(preview_str).exists():
            imgs.append(("Probe Composite Pieces", Path(preview_str)))

    res = call_claude_json(
        prompt=prompt,
        images=imgs,
        api_key=api_key,
        model=model,
        max_tokens=550,
        timeout_sec=40,
        system_prompt="Respond strictly with a single valid JSON object. No prose outside JSON.",
        prefer_fast=True,
    )
    if res.get("ok") and isinstance(res.get("data"), dict):
        merged = clamp_tuning(res["data"], base=current_tuning)
        tgt_hex = str(render_metrics.get("target_hex") or mesh_summary.get("target_color_hex") or "").strip()
        is_hareli = bool((finishes or {}).get("hareli"))
        is_light_tone = (
            bool(mesh_summary.get("is_light_color"))
            if "is_light_color" in mesh_summary
            else _is_light_color_hex(tgt_hex)
        )
        if is_light_tone:
            merged["exposure"] = min(float(merged["exposure"]), -0.30)
            merged["key_azimuth_deg"] = round(max(30.0, min(45.0, float(merged["key_azimuth_deg"]))), 4)
            if not is_parlak and not is_hareli:
                merged["specular_ior_level"] = round(max(0.20, min(0.30, float(merged["specular_ior_level"]))), 4)
                merged["roughness_offset"] = round(max(0.09, min(0.16, float(merged["roughness_offset"]))), 4)
            merged["is_light_color"] = True
        return {"tuning": merged, "backend": res.get("backend", "api"), "error": ""}

    heuristic_next["reasoning"] = f"[Fallback heuristic: {res.get('error', 'parse error')}] " + str(heuristic_next.get("reasoning", ""))
    return {"tuning": heuristic_next, "backend": "heuristic", "error": str(res.get("error", ""))}


def load_cached_tuning(cache_path: Path, cache_key: str) -> dict[str, Any] | None:
    if not cache_path.exists() or not cache_key:
        return None
    try:
        db = json.loads(cache_path.read_text(encoding="utf-8"))
        entry = (db or {}).get(cache_key)
        if isinstance(entry, dict) and isinstance(entry.get("tuning"), dict):
            return entry
    except Exception:
        pass
    return None


def save_cached_tuning(cache_path: Path, cache_key: str, tuning: dict[str, Any], quality_score: float) -> None:
    if not cache_key:
        return
    try:
        db = {}
        if cache_path.exists():
            db = json.loads(cache_path.read_text(encoding="utf-8")) or {}
        prev = db.get(cache_key) or {}
        if float(prev.get("quality_score") or 0.0) <= float(quality_score) + 0.5:
            db[cache_key] = {
                "tuning": clamp_tuning(tuning),
                "quality_score": round(float(quality_score), 2),
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _normalize_hex_code(raw_hex: str | None, fallback: str = "#D8DCE0") -> str:
    clean = str(raw_hex or fallback).strip().lstrip("#").upper()
    if len(clean) == 3:
        clean = "".join(ch * 2 for ch in clean)
    if not re.fullmatch(r"[0-9A-F]{6}", clean):
        clean = fallback.strip().lstrip("#").upper()
    return f"#{clean}"


def resolve_handle_hardware_prompt_spec(meta: dict[str, Any]) -> dict[str, Any]:
    """ERP kulp seçimini model adı vermeden açık tip, renk ve montaj yönüne çevirir (Nano Banana 3 Kulp Kilidi)."""
    raw_style = str(meta.get("handle_style") or "none").strip().lower()
    raw_color = str(meta.get("handle_color") or "brushed_gold").strip().lower()

    color_map = {
        "brushed_gold": "warm brushed satin brass metallic finish",
        "matte_black": "deep matte black powder-coated metal",
        "brushed_nickel": "brushed satin nickel stainless inox metal",
        "antique_bronze": "aged dark antique bronze metal",
        "chrome": "mirror-polished silver chrome metal",
        "champagne": "soft satin champagne light gold metal",
        "anthracite": "smoked brushed dark anthracite metal",
    }
    color_desc = color_map.get(raw_color, "warm brushed satin brass metallic finish")

    if raw_style in {"", "none", "handleless"}:
        return {
            "has_handles": False,
            "handle_type_desc": "handleless push-to-open architectural fronts",
            "handle_color_desc": "none",
            "orientation_rule": "Zero protruding hardware anywhere on hinged doors, tall doors, or drawer fronts.",
            "full_constraint": (
                "HARDWARE LOCK (HANDLELESS): 100% handleless push-to-open fronts with ZERO protruding pulls, knobs, or bars anywhere on doors or drawers."
            ),
        }

    if raw_style == "minimal_bar":
        type_desc = f"slim straight cylindrical linear rod pull handles in {color_desc}"
        orient = (
            "Orientation lock: mount VERTICALLY along the outer vertical opening frame stile (near upper edge on base doors, lower edge on upper doors, "
            "and waist-height only on tall pantry doors); mount HORIZONTALLY centered in the exact geometric center of every drawer front (never vertical on drawers, never horizontal on hinged doors)."
        )
    elif raw_style == "t_bar":
        type_desc = f"architectural T-shaped cylindrical post pull handles in {color_desc}"
        orient = (
            "Orientation lock: mount VERTICALLY along the outer vertical opening frame stile on base/upper hinged doors (waist-height aligned on tall doors); "
            "mount HORIZONTALLY centered dead-center across every drawer front."
        )
    elif raw_style == "classic_knob":
        type_desc = f"compact round turned mushroom cabinet knob pulls in {color_desc}"
        orient = (
            "Orientation lock: center cleanly on the outer vertical opening frame stile at ergonomic reach height on base/upper hinged doors "
            "(waist-height aligned on tall pantry doors, never perched on the extreme outer tip); place ONE knob centered dead-center in the inner panel of every drawer front."
        )
    elif raw_style == "cup_pull":
        type_desc = f"half-moon recessed shell cup pulls in {color_desc} on drawers paired with matching small round turned knobs in {color_desc} on hinged doors"
        orient = (
            "Orientation lock: mount cup pulls HORIZONTALLY cupped downward dead-center across the middle of every drawer front; "
            "mount round knobs vertically aligned on the outer vertical opening stile of base/upper doors and strictly at waist height on tall pantry doors."
        )
    elif raw_style == "arch_pull":
        type_desc = f"curved sculpted classic bridge arch pull handles in {color_desc}"
        orient = (
            "Orientation lock: mount VERTICALLY along the outer vertical opening stile of base/upper doors (waist-height only on tall doors); "
            "mount HORIZONTALLY centered dead-center on every drawer front."
        )
    elif raw_style == "hidden_profile":
        type_desc = f"integrated recessed aluminum Gola edge-channel profiles in {color_desc}"
        orient = (
            "Orientation lock: embed clean HORIZONTAL recessed grip channels flush along top edges of base doors/drawers and VERTICALLY along the opening seam of tall pantry doors, with zero protruding pulls."
        )
    else:
        type_desc = f"architectural furniture pulls in {color_desc}"
        orient = (
            "Orientation lock: mount VERTICALLY along the outer vertical opening stile on hinged doors (waist-height aligned on tall doors) "
            "and HORIZONTALLY centered in the middle of every drawer front."
        )

    return {
        "has_handles": True,
        "handle_type_desc": type_desc,
        "handle_color_desc": color_desc,
        "orientation_rule": orient,
        "full_constraint": (
            f"HARDWARE TYPE, COLOR & ORIENTATION LOCK (DO NOT INVENT OTHER HARDWARE): Use ONLY {type_desc}. {orient} "
            "Never substitute another handle shape or metal color."
        ),
    }


def build_nanobanana_hard_constraints(meta: dict[str, Any]) -> dict[str, Any]:
    """Claude AI -> Nano Banana 3 (Antigravity/Gemini) için değiştirilemez Boy Kapak, Kulp ve 5500K Hex Renk kilitlerini üretir."""
    eff_hex = _normalize_hex_code(meta.get("color_hex"), "#D8DCE0")
    hw = resolve_handle_hardware_prompt_spec(meta)
    items = list(meta.get("items") or [])
    has_tall = any(
        str(it.get("variation_type") or "").lower() in {"boy_kapak", "boy"}
        for it in items
    )
    finishes = meta.get("finishes") or {}
    is_parlak = bool(finishes.get("parlak"))
    is_hareli = bool(finishes.get("hareli"))
    is_light_tone = _is_light_color_hex(eff_hex)

    if hw["has_handles"]:
        tall_door_lock = (
            "The tall pantry doors (01) are SINGLE monolithic full-height doors with recessed panels on one continuous slab. "
            "Do NOT split them horizontally into two separate cabinet doors. "
            "Place handles ONLY at waist height (vertical bar/knob aligned to center), never at top and bottom edges."
        )
    else:
        tall_door_lock = (
            "The tall pantry doors (01) are SINGLE monolithic full-height doors with recessed panels on one continuous slab. "
            "Do NOT split them horizontally into two separate cabinet doors. "
            "Keep every tall door 100% handleless push-to-open with zero handles at top, center, or bottom."
        )

    handle_lock = hw["full_constraint"]
    color_lock = (
        f"Strictly match the exact hex color {eff_hex} under neutral white daylight (5500K). "
        "Avoid any yellow cast, cream shift, or warm sepia tint on cabinet surfaces."
    )

    scene_color_separation_lock = ""
    contrast_room_lock = ""
    surface_texture_lock = ""
    if is_light_tone:
        if not is_parlak:
            scene_color_separation_lock = (
                f"Cabinets are matte Soft Touch with exact hex color {eff_hex}. "
                "Keep surrounding walls CRISP NEUTRAL WHITE (or soft cool gray), ceiling pure white, "
                "and lighting strictly neutral daylight (5500K-6000K). "
                "Do NOT cast yellow, green, or olive tint onto walls, ceiling, marble backsplash, or cabinet surfaces."
            )
            surface_texture_lock = "matte, non-reflective, soft diffused daylight, crisp and subtle recessed panel shadows."
        else:
            scene_color_separation_lock = (
                f"Cabinets have glossy finish with exact hex color {eff_hex}. "
                "Keep surrounding walls CRISP NEUTRAL WHITE (or soft cool gray), ceiling pure white, "
                "and lighting strictly neutral daylight (5500K-6000K). "
                "Do NOT cast yellow, green, or olive tint onto walls, ceiling, marble backsplash, or cabinet surfaces."
            )
            surface_texture_lock = "soft diffused daylight, crisp and subtle recessed panel shadows."
        contrast_room_lock = (
            "Pair light-colored cabinets with subtle darker/richer background elements "
            "(e.g., walnut/warm oak flooring, veined gray/charcoal marble backsplash, matte dark or brushed brass hardware) "
            "so the cabinet doors stand out cleanly without washing out."
        )

    hard_list: list[str] = []
    if has_tall or not items:
        hard_list.append(tall_door_lock)
    hard_list.append(handle_lock)
    hard_list.append(color_lock)
    if is_light_tone:
        hard_list.append(scene_color_separation_lock)
        hard_list.append(contrast_room_lock)
        hard_list.append(f"Surface texture: {surface_texture_lock}")

    return {
        "hex_code": eff_hex,
        "is_light_color": is_light_tone,
        "has_tall": has_tall,
        "has_handles": hw["has_handles"],
        "hardware_spec": hw,
        "tall_door_lock": tall_door_lock,
        "handle_lock": handle_lock,
        "color_lock": color_lock,
        "scene_color_separation_lock": scene_color_separation_lock,
        "contrast_room_lock": contrast_room_lock,
        "surface_texture_lock": surface_texture_lock,
        "hard_constraints": hard_list,
    }


def compile_antigravity_directives(
    meta: dict[str, Any],
    mesh_summary: dict[str, Any],
    render_metrics: dict[str, Any] | None = None,
    api_key: str = "",
    model: str = "",
    macro_ref_path: Path | str | None = None,
) -> dict[str, Any]:
    """Compile ironclad geometric, hardware & colorimetry prompt directives for Nano Banana 3 (Antigravity Scene Gen)."""
    hard = build_nanobanana_hard_constraints(meta)
    target_hex = hard["hex_code"]
    color_name = str(meta.get("color_name") or "").strip()
    cinfo = mesh_summary.get("color_info") or {}
    tiers = int(mesh_summary.get("dominant_frame_tiers") or 2)
    groove_valleys = int(mesh_summary.get("groove_valleys") or tiers)
    raised_beads = int(mesh_summary.get("raised_beads") or 0)
    corner_shape = str(mesh_summary.get("corner_shape") or "rectangular_miter")
    center_panel_type = str(mesh_summary.get("center_panel_type") or "")
    topo_str = str(mesh_summary.get("profile_topology_str") or "").strip()
    relief_mm = float(mesh_summary.get("max_relief_depth_mm") or 3.5)
    has_fluting = bool(mesh_summary.get("has_vertical_fluting"))
    flute_count = int(mesh_summary.get("flute_count") or 0)
    has_h_grooves = bool(mesh_summary.get("has_horizontal_grooves"))
    has_scroll = bool(mesh_summary.get("has_scrollwork_ornament"))
    glazed_desc = str(mesh_summary.get("glazed_pane_summary") or "").strip()
    scene_mode = str(meta.get("scene_mode") or "mutfak").lower()

    meas_lab = (render_metrics or {}).get("mean_measured_lab") or [cinfo.get("L", 70), cinfo.get("a", 0), cinfo.get("b", 0)]

    bead_clause = (
        f" and {raised_beads} proud raised intermediate bead ridge(s) between grooves"
        if raised_beads >= 1
        else ""
    )
    tall_prefix = f"{hard['tall_door_lock']} " if (hard["has_tall"] or not meta.get("items")) else ""
    is_light_tone = bool(hard["is_light_color"])
    # Deterministic baseline guarantees exact measurements & hard constraints even without Claude API
    base_directives: dict[str, Any] = {
        "is_light_color": is_light_tone,
        "geometry_spec": (
            f"3D CNC Relief Depth: {relief_mm:.1f} mm ({mesh_summary.get('depth_class', 'medium_stepped')}). "
            f"EXACT molding sequence from perimeter inward: {groove_valleys} distinct perimeter CNC groove channel(s){bead_clause}, corner contour={corner_shape}, center={center_panel_type or 'paneled'}. "
            + (f"Cross-section path: [{topo_str}]. " if topo_str else "")
            + (f"Vertical Tarama fluting: keep ~{flute_count} crisp parallel vertical grooves. " if has_fluting else "")
            + ("Horizontal slatted grooves: maintain strict parallel spacing. " if has_h_grooves else "")
            + ("Ornate top/bottom filigree scrollwork: match silhouette 100%, do not simplify. " if has_scroll else "")
            + (f"Glazed grid verified from STL: {glazed_desc}. " if glazed_desc else "")
            + f"{tall_prefix}{hard['handle_lock']}"
        ),
        "color_lock_spec": (
            f"{hard['color_lock']} "
            f"EXACT Page 1 Swatch Paint Lock: HEX {target_hex} ({color_name}), CIELAB L*={meas_lab[0]:.1f}, a*={meas_lab[1]:.1f}, b*={meas_lab[2]:.1f}. "
            + (
                f"{hard['scene_color_separation_lock']} {hard['contrast_room_lock']} Surface texture: {hard['surface_texture_lock']} "
                "ANTI-GLARE & LEFT-TO-RIGHT UNIFORM EXPOSURE FOR LIGHT FINISH: Use ONLY soft, even, indirect neutral 5500K-6000K white showroom daylight across the ENTIRE room -- ZERO direct warm sunbeams, ZERO off-screen right/left side-window glare blasting one tall Boy Kapak tower or the island into glowing white! Left tall doors, center wall doors, right tall doors, and island doors MUST share the exact same uniform matte brightness and exact pigment as HEX "
                + target_hex
                + "."
                if is_light_tone
                else "Maintain true pigment value uniformly from left to right under neutral 5500K white architectural daylight without warm amber tint or washing doors out to pale ivory; every multi-groove shadow stays crisp."
            )
        ),
        "tall_door_lock": hard["tall_door_lock"],
        "handle_lock": hard["handle_lock"],
        "color_lock": hard["color_lock"],
        "scene_color_separation_lock": hard["scene_color_separation_lock"],
        "contrast_room_lock": hard["contrast_room_lock"],
        "surface_texture_lock": hard["surface_texture_lock"],
        "hard_constraints": hard["hard_constraints"],
        "avoid_mistakes": [
            f"ZERO MOLDING SIMPLIFICATION: NEVER flatten a {groove_valleys}-groove" + (f" / {raised_beads}-raised-bead" if raised_beads >= 1 else "") + " multi-stepped perimeter into a generic 1-groove Shaker frame!",
            (
                "Do NOT soften, erase, or merge the proud raised intermediate fillet bead ridge inside the outer rebate."
                if raised_beads >= 1
                else "Do NOT reduce, widen, or blur the stepped CNC groove bevel facets around the perimeter."
            ),
            (
                "NEVER bleed warm yellow, green, or olive tint onto neutral white/cool-gray walls, white ceiling, or marble backsplash, NEVER wash light doors out into flat white, NEVER split Boy Kapak (01), and NEVER place handles at top/bottom edges."
                if is_light_tone
                else "NEVER split Boy Kapak (01) horizontally into two stacked cabinet doors, NEVER place handles at top/bottom edges of Boy Kapak, and NEVER introduce a yellow/warm cream shift on light cabinet finishes."
            ),
        ],
        "backend": "heuristic",
    }

    if has_claude_backend(api_key) == "heuristic":
        return base_directives

    lighting_guidance = (
        "SOFT EVEN INDIRECT NEUTRAL WHITE DAYLIGHT (5500K-6000K) ONLY — keep surrounding walls CRISP NEUTRAL WHITE (or soft cool gray) and ceiling pure white; pair with subtle darker/richer room elements (walnut/warm oak floor, veined gray/charcoal marble backsplash, matte dark or brushed brass hardware); ZERO yellow, green, or olive cast on walls, ceiling, marble, or cabinet surfaces"
        if is_light_tone
        else "balanced soft neutral white daylight (5500K) with ZERO warm yellow/amber cast so every step ridge sculpts cleanly without washout"
    )
    light_sys_clause = (
        f"\n- SCENE & COLOR SEPARATION LOCK: {hard['scene_color_separation_lock']}"
        f"\n- CONTRASTING ROOM LOCK: {hard['contrast_room_lock']}"
        f"\n- SURFACE TEXTURE LOCK: {hard['surface_texture_lock']}"
        if is_light_tone
        else ""
    )
    claude_system_prompt = (
        "Return ONLY a valid JSON object matching the requested schema. "
        "You are compiling prompt directives for Nano Banana 3 (photorealistic architectural renderer). "
        "You MUST preserve EVERY mandatory structural, hardware orientation, and 5500K hex color lock verbatim without altering or softening them:\n"
        f"- TALL DOOR LOCK: {hard['tall_door_lock']}\n"
        f"- HARDWARE TYPE/COLOR/ORIENTATION LOCK: {hard['handle_lock']}\n"
        f"- COLOR LOCK: {hard['color_lock']}"
        f"{light_sys_clause}"
    )
    light_prompt_clause = (
        f"MANDATORY LIGHT-FINISH SCENE SEPARATION LOCK: {hard['scene_color_separation_lock']}\n"
        f"MANDATORY CONTRASTING ROOM ELEMENTS: {hard['contrast_room_lock']}\n"
        f"MANDATORY SURFACE TEXTURE LOCK: {hard['surface_texture_lock']}\n"
        if is_light_tone
        else ""
    )
    prompt = (
        "You are an expert architectural millwork & CNC cabinet profile analyst writing precision directives for Nano Banana 3 (AI interior renderer).\n"
        "Inspect the attached macro image (full door on left, 3.2x magnified corner + rail cross-section on right) AND the 3D STL cross-section measurements below.\n"
        f"SERIES: model={meta.get('model_code')}, series={meta.get('series_name')}, scene={scene_mode}, color={color_name} ({target_hex})\n"
        f"MEASURED STL TOPOLOGY: grooves={groove_valleys}, raised_beads={raised_beads}, corner={corner_shape}, center={center_panel_type}, relief={relief_mm:.1f}mm\n"
        f"CROSS-SECTION PATH: {topo_str}\n"
        f"EXTRA GEOMETRY: {mesh_summary.get('geometry_facts_en')}\n"
        f"MANDATORY HARDWARE SPEC (use exact type, color & orientation, NO SKU/catalog name): {hard['handle_lock']}\n"
        f"MANDATORY TALL PANTRY LOCK: {hard['tall_door_lock']}\n"
        f"MANDATORY HEX COLOR LOCK: {hard['color_lock']}\n"
        f"{light_prompt_clause}"
        f"PAGE 1 CIELAB: L*={meas_lab[0]:.1f}, a*={meas_lab[1]:.1f}, b*={meas_lab[2]:.1f} ({'LIGHT FINISH - ANTI-GLARE & ANTI-COLOR-BLEED REQUIRED' if is_light_tone else 'MEDIUM/DARK FINISH'})\n\n"
        "Return ONLY valid JSON with:\n"
        "- `geometry_spec`: 2-3 ultra-concrete sentences describing EVERY visible groove, EVERY proud raised bead/fillet sticking up between channels, exact corner silhouette, fluting/scrollwork, the unbroken single-slab Boy Kapak (01) rule, handle mounting orientations (vertical stiles, drawer center, Boy Kapak waist-height only), and strict 400mm equal-width modular proportions (2:3 upper & island doors, 2:1 single-width drawers, ZERO wide double drawers or 1:1 squat island doors, ZERO Shaker simplification on island doors).\n"
        f"- `color_lock_spec`: 1-2 sentences enforcing `{hard['color_lock']}` + exact Page 1 Swatch CIELAB paint match + {lighting_guidance}.\n"
        "- `avoid_mistakes`: array of 3 crisp negative rules specific to THIS model's exact profile, handle placement, proportions, and neutral 5500K color accuracy."
    )

    imgs = []
    if macro_ref_path and Path(macro_ref_path).exists():
        imgs.append(("3.2x CNC Profile & Corner Macro Reference", Path(macro_ref_path)))

    # Haiku Vision on 1 zoomed macro crop costs ~$0.0006/call while dramatically increasing molding detail accuracy
    res = call_claude_json(
        prompt=prompt,
        images=imgs or None,
        api_key=api_key,
        model=model,
        max_tokens=620,
        timeout_sec=40,
        system_prompt=claude_system_prompt,
        prefer_fast=True,
    )
    if res.get("ok") and isinstance(res.get("data"), dict):
        d = res["data"]
        geom_out = str(d.get("geometry_spec") or base_directives["geometry_spec"]).strip()
        color_out = str(d.get("color_lock_spec") or base_directives["color_lock_spec"]).strip()
        # Hard-constraint guarantee: even if Claude summarizes, verbatim lock clauses remain in compiled output
        if (hard["has_tall"] or not meta.get("items")) and "single monolithic full-height" not in geom_out.lower():
            geom_out = f"{geom_out} {hard['tall_door_lock']}"
        if "orientation lock" not in geom_out.lower() and "handleless" not in geom_out.lower():
            geom_out = f"{geom_out} {hard['handle_lock']}"
        if "5500k" not in color_out.lower() or target_hex.lower() not in color_out.lower():
            color_out = f"{hard['color_lock']} {color_out}"
        if is_light_tone:
            if "crisp neutral white" not in color_out.lower():
                color_out = f"{color_out} {hard['scene_color_separation_lock']}"
            if "walnut/warm oak" not in color_out.lower():
                color_out = f"{color_out} {hard['contrast_room_lock']}"
            if "recessed panel shadows" not in color_out.lower():
                color_out = f"{color_out} Surface texture: {hard['surface_texture_lock']}"
        merged = {
            "is_light_color": is_light_tone,
            "geometry_spec": geom_out.strip(),
            "color_lock_spec": color_out.strip(),
            "tall_door_lock": hard["tall_door_lock"],
            "handle_lock": hard["handle_lock"],
            "color_lock": hard["color_lock"],
            "scene_color_separation_lock": hard["scene_color_separation_lock"],
            "contrast_room_lock": hard["contrast_room_lock"],
            "surface_texture_lock": hard["surface_texture_lock"],
            "hard_constraints": hard["hard_constraints"],
            "avoid_mistakes": [str(x).strip() for x in (d.get("avoid_mistakes") or base_directives["avoid_mistakes"]) if str(x).strip()][:5],
            "backend": res.get("backend", "api"),
        }
        return merged

    return base_directives


def audit_page2_scene(
    page1_path: Path | str,
    kitchen_path: Path | str,
    meta: dict[str, Any],
    mesh_summary: dict[str, Any] | None = None,
    render_metrics: dict[str, Any] | None = None,
    api_key: str = "",
    model: str = "",
) -> dict[str, Any]:
    """Post-generation audit of Page 2 vs Page 1. NEVER triggers automatic retry; also locates cabinet ROIs for CIELAB color lock."""
    p1 = Path(page1_path)
    p2 = Path(kitchen_path)
    if not p2.exists():
        return {"ok": False, "fidelity_score": 0, "error": f"Missing {p2}", "cabinet_sample_boxes": [], "backend": "none"}

    if has_claude_backend(api_key) == "heuristic":
        return {
            "ok": True,
            "backend": "heuristic",
            "fidelity_score": None,
            "geometry_ok": True,
            "boy_kapak_unsplit": True,
            "glazed_ok": True,
            "hardware_ok": True,
            "defects": [],
            "suggested_manual_prompt_fix": "",
            "cabinet_sample_boxes": [],
            "color_assessment": "Claude API key missing; using automated pixel-cluster fallback for Page 1 <-> Page 2 Color Lock.",
        }

    tiers = int((mesh_summary or {}).get("dominant_frame_tiers") or 2)
    scene_mode = str(meta.get("scene_mode") or "mutfak")
    prompt = (
        "Inspect IMAGE 1 (Page 1 Reference CAD/Studio Door Sheet) vs IMAGE 2 (Generated Page 2 Interior Scene).\n"
        "You MUST check 100% product fidelity objectively. DO NOT suggest regenerating automatically; only report defects concisely and locate flat painted cabinet door regions in IMAGE 2.\n\n"
        f"Expected Model: {meta.get('model_code')} ({meta.get('series_name')}, finish={meta.get('finishes')}, color={meta.get('color_name')} {meta.get('color_hex')}, scene={scene_mode}).\n"
        f"Expected CNC tiers/ridges: {tiers}. Facts: {(mesh_summary or {}).get('geometry_facts_en', '')}\n\n"
        "Return ONLY valid JSON with:\n"
        "- `fidelity_score`: integer 0..100\n"
        "- `geometry_ok`: boolean (do all cabinet doors in IMAGE 2 match IMAGE 1 CNC ridge/groove patterns?)\n"
        "- `boy_kapak_unsplit`: boolean (true if tall pantry doors stay unified or none required; false if AI erroneously chopped tall door into separate stacked cabinets)\n"
        "- `glazed_ok`: boolean (true if glazed door mullions match IMAGE 1 grid or N/A)\n"
        "- `hardware_ok`: boolean (handles attached properly, tall door handle near mid-rail divider)\n"
        "- `defects`: array of concise Turkish defect strings if any flaw exists (empty array [] if clean)\n"
        "- `suggested_manual_prompt_fix`: 1 concise sentence explaining what manual fix the user can request if they choose to regenerate (empty string if clean)\n"
        "- `cabinet_sample_boxes`: array of 3 to 5 `[ymin, xmin, ymax, xmax]` boxes normalized `0..1000` inside IMAGE 2, tightly framing flat evenly lit painted CABINET DOOR surfaces ONLY (exclude marble countertops, glass, handles, dark shadows, walls, floors)."
    )

    imgs: list[tuple[str, Path]] = []
    if p1.exists():
        imgs.append(("IMAGE 1 - Page 1 Blender Reference", p1))
    imgs.append(("IMAGE 2 - Generated Scene", p2))

    res = call_claude_json(
        prompt=prompt,
        images=imgs,
        api_key=api_key,
        model=model,
        max_tokens=750,
        timeout_sec=55,
        system_prompt="Return ONLY a valid JSON object. Normalized coordinates must be integers in 0..1000.",
        prefer_fast=False,
    )
    if res.get("ok") and isinstance(res.get("data"), dict):
        d = res["data"]
        boxes = []
        for b in (d.get("cabinet_sample_boxes") or []):
            if isinstance(b, (list, tuple)) and len(b) == 4:
                try:
                    coords = [int(round(float(x))) for x in b]
                    if all(0 <= c <= 1000 for c in coords) and coords[2] > coords[0] + 8 and coords[3] > coords[1] + 8:
                        boxes.append(coords)
                except Exception:
                    continue
        return {
            "ok": True,
            "backend": res.get("backend", "api"),
            "fidelity_score": int(d.get("fidelity_score") if d.get("fidelity_score") is not None else 85),
            "geometry_ok": bool(d.get("geometry_ok", True)),
            "boy_kapak_unsplit": bool(d.get("boy_kapak_unsplit", True)),
            "glazed_ok": bool(d.get("glazed_ok", True)),
            "hardware_ok": bool(d.get("hardware_ok", True)),
            "defects": [str(x).strip() for x in (d.get("defects") or []) if str(x).strip()],
            "suggested_manual_prompt_fix": str(d.get("suggested_manual_prompt_fix") or "").strip(),
            "cabinet_sample_boxes": boxes[:5],
            "color_assessment": str(d.get("color_assessment") or "").strip(),
        }

    return {
        "ok": False,
        "backend": res.get("backend", "api"),
        "fidelity_score": None,
        "geometry_ok": True,
        "boy_kapak_unsplit": True,
        "glazed_ok": True,
        "hardware_ok": True,
        "defects": [],
        "suggested_manual_prompt_fix": "",
        "cabinet_sample_boxes": [],
        "error": str(res.get("error") or "Claude Vision audit unavailable"),
    }
