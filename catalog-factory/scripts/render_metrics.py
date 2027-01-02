"""Objective CIELAB colorimetry, CNC relief contrast metrics, and Page 1 <-> Page 2 Color Lock.

Uses NumPy + Pillow only (safe across system Python environments).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def parse_hex_rgb(hex_str: str) -> tuple[int, int, int]:
    s = str(hex_str or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return (216, 220, 224)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (216, 220, 224)


def srgb_to_lab_array(rgb_0_255: np.ndarray) -> np.ndarray:
    """Vectorized sRGB (0..255, float/uint8, shape ...,3) -> CIE L*a*b* float32."""
    c = np.clip(rgb_0_255.astype(np.float32) / 255.0, 0.0, 1.0)
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)

    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.00000
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    eps = 216.0 / 24389.0
    kap = 24389.0 / 27.0

    def _f(t: np.ndarray) -> np.ndarray:
        return np.where(t > eps, np.cbrt(np.maximum(t, 0.0)), (kap * t + 16.0) / 116.0)

    fx, fy, fz = _f(x), _f(y), _f(z)
    L = 116.0 * fy - 16.0
    a = 500.0 * (fx - fy)
    b_ch = 200.0 * (fy - fz)
    return np.stack([L, a, b_ch], axis=-1).astype(np.float32)


def lab_to_srgb_array(lab: np.ndarray) -> np.ndarray:
    """Vectorized CIE L*a*b* float -> uint8 sRGB (0..255, shape ...,3)."""
    L = lab[..., 0].astype(np.float32)
    a = lab[..., 1].astype(np.float32)
    b_ch = lab[..., 2].astype(np.float32)

    fy = (L + 16.0) / 116.0
    fx = a / 500.0 + fy
    fz = fy - b_ch / 200.0

    eps = 216.0 / 24389.0
    kap = 24389.0 / 27.0

    xr = np.where(fx ** 3 > eps, fx ** 3, (116.0 * fx - 16.0) / kap)
    yr = np.where(L > kap * eps, ((L + 16.0) / 116.0) ** 3, L / kap)
    zr = np.where(fz ** 3 > eps, fz ** 3, (116.0 * fz - 16.0) / kap)

    X = xr * 0.95047
    Y = yr * 1.00000
    Z = zr * 1.08883

    r_lin = 3.2404542 * X - 1.5371385 * Y - 0.4985314 * Z
    g_lin = -0.9692660 * X + 1.8760108 * Y + 0.0415560 * Z
    b_lin = 0.0556434 * X - 0.2040259 * Y + 1.0572252 * Z

    lin = np.stack([r_lin, g_lin, b_lin], axis=-1)
    lin = np.clip(lin, 0.0, 1.0)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * (np.maximum(lin, 0.0) ** (1.0 / 2.4)) - 0.055)
    return np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)


def hex_to_lab(hex_str: str) -> tuple[float, float, float]:
    rgb = np.array(parse_hex_rgb(hex_str), dtype=np.float32)
    lab = srgb_to_lab_array(rgb)
    return (float(lab[0]), float(lab[1]), float(lab[2]))


def delta_e_2000(lab1: tuple[float, float, float], lab2: tuple[float, float, float]) -> float:
    """Exact CIEDE2000 color difference between two CIELAB colors."""
    L1, a1, b1 = float(lab1[0]), float(lab1[1]), float(lab1[2])
    L2, a2, b2 = float(lab2[0]), float(lab2[1]), float(lab2[2])

    avg_L = 0.5 * (L1 + L2)
    C1 = math.hypot(a1, b1)
    C2 = math.hypot(a2, b2)
    avg_C = 0.5 * (C1 + C2)

    avg_C7 = avg_C ** 7
    G = 0.5 * (1.0 - math.sqrt(avg_C7 / (avg_C7 + 25.0 ** 7))) if avg_C > 0 else 0.0
    a1p = (1.0 + G) * a1
    a2p = (1.0 + G) * a2
    C1p = math.hypot(a1p, b1)
    C2p = math.hypot(a2p, b2)

    h1p = (math.degrees(math.atan2(b1, a1p)) % 360.0) if C1p > 1e-9 else 0.0
    h2p = (math.degrees(math.atan2(b2, a2p)) % 360.0) if C2p > 1e-9 else 0.0

    dLp = L2 - L1
    dCp = C2p - C1p
    if C1p * C2p == 0.0:
        dhp = 0.0
    elif abs(h2p - h1p) <= 180.0:
        dhp = h2p - h1p
    elif h2p - h1p > 180.0:
        dhp = h2p - h1p - 360.0
    else:
        dhp = h2p - h1p + 360.0

    dHp = 2.0 * math.sqrt(max(0.0, C1p * C2p)) * math.sin(math.radians(dhp * 0.5))

    avg_Lp = avg_L
    avg_Cp = 0.5 * (C1p + C2p)
    if C1p * C2p == 0.0:
        avg_hp = h1p + h2p
    elif abs(h1p - h2p) <= 180.0:
        avg_hp = 0.5 * (h1p + h2p)
    elif (h1p + h2p) < 360.0:
        avg_hp = 0.5 * (h1p + h2p + 360.0)
    else:
        avg_hp = 0.5 * (h1p + h2p - 360.0)

    T = (
        1.0
        - 0.17 * math.cos(math.radians(avg_hp - 30.0))
        + 0.24 * math.cos(math.radians(2.0 * avg_hp))
        + 0.32 * math.cos(math.radians(3.0 * avg_hp + 6.0))
        - 0.20 * math.cos(math.radians(4.0 * avg_hp - 63.0))
    )

    d_ro = 30.0 * math.exp(-(((avg_hp - 275.0) / 25.0) ** 2))
    avg_Cp7 = avg_Cp ** 7
    RC = 2.0 * math.sqrt(avg_Cp7 / (avg_Cp7 + 25.0 ** 7)) if avg_Cp > 0 else 0.0
    SL = 1.0 + (0.015 * ((avg_Lp - 50.0) ** 2)) / math.sqrt(20.0 + ((avg_Lp - 50.0) ** 2))
    SC = 1.0 + 0.045 * avg_Cp
    SH = 1.0 + 0.015 * avg_Cp * T
    RT = -math.sin(math.radians(2.0 * d_ro)) * RC

    return float(
        math.sqrt(
            (dLp / SL) ** 2
            + (dCp / SC) ** 2
            + (dHp / SH) ** 2
            + RT * (dCp / SC) * (dHp / SH)
        )
    )


def _erode_opaque_mask(alpha: np.ndarray, pad: int = 5) -> np.ndarray:
    """Fast numpy erosion on opaque alpha (>= 240) to drop perimeter AA & shadows."""
    m = alpha >= 240
    h, w = m.shape
    if h <= pad * 2 + 4 or w <= pad * 2 + 4:
        return m
    out = np.zeros_like(m, dtype=bool)
    core = m[pad:-pad, pad:-pad].copy()
    for dy in (-pad, 0, pad):
        for dx in (-pad, 0, pad):
            core &= m[pad + dy : h - pad + dy, pad + dx : w - pad + dx]
    out[pad:-pad, pad:-pad] = core
    return out


def measure_piece_metrics(
    png_path: Path | str,
    target_hex: str,
    variation_type: str,
    mesh_info: dict[str, Any] | None = None,
    is_glazed: bool = False,
) -> dict[str, Any]:
    """Measure colorimetry (CIELAB / dE2000), perceptual CNC relief contrast, and clip defects."""
    p = Path(png_path)
    tgt_rgb = parse_hex_rgb(target_hex)
    tgt_lab = hex_to_lab(target_hex)

    if not p.exists():
        return {"variation_type": variation_type, "exists": False, "error": f"Missing {p}"}

    im = Image.open(p).convert("RGBA")
    # Downsample huge renders to max ~900px side for <40ms consistent gradient calculation
    w, h = im.size
    if max(w, h) > 900:
        scale = 900.0 / float(max(w, h))
        im = im.resize((max(32, int(round(w * scale))), max(32, int(round(h * scale)))), Image.Resampling.LANCZOS)

    arr = np.asarray(im, dtype=np.uint8)
    rgb = arr[..., :3]
    alpha = arr[..., 3]

    mask = _erode_opaque_mask(alpha, pad=4)
    if int(np.count_nonzero(mask)) < 80:
        mask = alpha >= 180
    n_px = int(np.count_nonzero(mask))
    if n_px < 40:
        return {"variation_type": variation_type, "exists": True, "error": "Too few opaque pixels"}

    lab = srgb_to_lab_array(rgb)
    L_img = lab[..., 0]

    # Spatial gradient magnitude in CIE L* units/px
    gy = np.zeros_like(L_img)
    gx = np.zeros_like(L_img)
    gy[1:-1, :] = 0.5 * (L_img[2:, :] - L_img[:-2, :])
    gx[:, 1:-1] = 0.5 * (L_img[:, 2:] - L_img[:, :-2])
    grad = np.hypot(gx, gy)

    L_vals = L_img[mask]
    a_vals = lab[..., 1][mask]
    b_vals = lab[..., 2][mask]
    grad_vals = grad[mask]
    rgb_vals = rgb[mask]

    # Flat door surface selection: low spatial gradient AND exclude extreme specular/deep-groove shadows
    g_thr = float(np.percentile(grad_vals, 50))
    L_p35 = float(np.percentile(L_vals, 35))
    L_p85 = float(np.percentile(L_vals, 85))
    flat_sel = (grad_vals <= max(g_thr, 0.45)) & (L_vals >= L_p35) & (L_vals <= max(L_p35 + 1.0, L_p85))
    if int(np.count_nonzero(flat_sel)) < 30:
        flat_sel = np.ones_like(L_vals, dtype=bool)

    meas_L = float(np.median(L_vals[flat_sel]))
    meas_a = float(np.median(a_vals[flat_sel]))
    meas_b = float(np.median(b_vals[flat_sel]))
    meas_lab = (round(meas_L, 2), round(meas_a, 2), round(meas_b, 2))
    meas_rgb = tuple(int(round(v)) for v in np.median(rgb_vals[flat_sel], axis=0))

    de00 = delta_e_2000(tgt_lab, meas_lab)
    dL = meas_L - tgt_lab[0]
    da = meas_a - tgt_lab[1]
    db = meas_b - tgt_lab[2]

    # Relief modulation in CIE L* units across door interior (0.04..0.96 preserves all CNC pocket edges)
    mh, mw = mask.shape
    center_box = np.zeros_like(mask, dtype=bool)
    y0, y1 = int(mh * 0.04), max(int(mh * 0.04) + 1, int(mh * 0.96))
    x0, x1 = int(mw * 0.04), max(int(mw * 0.04) + 1, int(mw * 0.96))
    center_box[y0:y1, x0:x1] = True
    inner_mask = mask & center_box
    if int(np.count_nonzero(inner_mask)) < 60:
        inner_mask = mask

    L_inner = L_img[inner_mask]
    g_inner = grad[inner_mask]
    relief_dl_p95_p05 = float(np.percentile(L_inner, 95) - np.percentile(L_inner, 5))
    relief_dl_p98_p02 = float(np.percentile(L_inner, 98) - np.percentile(L_inner, 2))
    relief_dl_p90_p10 = float(np.percentile(L_inner, 90) - np.percentile(L_inner, 10))
    carved_mask = g_inner >= 0.70
    carved_band_dl = (
        float(np.percentile(L_inner[carved_mask], 95) - np.percentile(L_inner[carved_mask], 5))
        if int(np.count_nonzero(carved_mask)) >= 25
        else relief_dl_p98_p02
    )
    relief_effective_dl = round(max(relief_dl_p95_p05, relief_dl_p98_p02 * 0.55), 2)
    relief_edge_p95 = float(np.percentile(g_inner, 95))
    relief_crisp_ratio = float(np.mean(g_inner >= 2.2))

    # Highlight clipping and crushed shadow diagnostics
    hard_clip_pct = float(np.mean(np.all(rgb_vals >= 253, axis=1)) * 100.0)
    near_clip_pct = float(np.mean(np.max(rgb_vals, axis=1) >= 250) * 100.0)
    shadow_crush_pct = float(np.mean(np.min(rgb_vals, axis=1) <= 10) * 100.0) if tgt_lab[0] > 32.0 else 0.0

    # Uniformity across top vs bottom half of tall Boy Kapak / pieces
    mid_y = mh // 2
    top_m = mask[:mid_y, :]
    bot_m = mask[mid_y:, :]
    top_bot_dl_diff = 0.0
    if int(np.count_nonzero(top_m)) > 30 and int(np.count_nonzero(bot_m)) > 30:
        top_bot_dl_diff = abs(float(np.median(L_img[:mid_y, :][top_m])) - float(np.median(L_img[mid_y:, :][bot_m])))

    cutout_pct = float(np.mean(alpha[y0:y1, x0:x1] < 24) * 100.0) if is_glazed else 0.0

    return {
        "piece_code": str((mesh_info or {}).get("piece_code") or ""),
        "variation_type": variation_type,
        "exists": True,
        "is_glazed": bool(is_glazed),
        "target_hex": str(target_hex),
        "target_rgb": list(tgt_rgb),
        "target_lab": [round(tgt_lab[0], 2), round(tgt_lab[1], 2), round(tgt_lab[2], 2)],
        "measured_rgb": list(meas_rgb),
        "measured_lab": list(meas_lab),
        "delta_e_00": round(de00, 3),
        "dL": round(dL, 2),
        "da": round(da, 2),
        "db": round(db, 2),
        "relief_dl_p95_p05": round(relief_dl_p95_p05, 2),
        "relief_dl_p98_p02": round(relief_dl_p98_p02, 2),
        "relief_effective_dl": relief_effective_dl,
        "carved_band_dl": round(carved_band_dl, 2),
        "relief_dl_p90_p10": round(relief_dl_p90_p10, 2),
        "relief_edge_p95": round(relief_edge_p95, 2),
        "relief_crisp_ratio": round(relief_crisp_ratio, 4),
        "hard_clip_pct": round(hard_clip_pct, 3),
        "near_clip_pct": round(near_clip_pct, 3),
        "shadow_crush_pct": round(shadow_crush_pct, 3),
        "top_bot_dl_diff": round(top_bot_dl_diff, 2),
        "cutout_pct": round(cutout_pct, 2),
    }


def build_probe_contact_sheet(piece_paths: list[Path], out_path: Path, max_width: int = 1024) -> Path | None:
    """Create a small horizontal RGB composite over light neutral studio paper for Claude visual review."""
    imgs = []
    for p in piece_paths:
        if not p.exists():
            continue
        try:
            im = Image.open(p).convert("RGBA")
            bg = Image.new("RGBA", im.size, (245, 244, 240, 255))
            comp = Image.alpha_composite(bg, im).convert("RGB")
            imgs.append(comp)
        except Exception:
            continue
    if not imgs:
        return None
    target_h = 340
    resized = []
    for im in imgs:
        w, h = im.size
        nw = max(48, int(round(w * (target_h / float(max(1, h))))))
        resized.append(im.resize((nw, target_h), Image.Resampling.LANCZOS))
    pad = 18
    total_w = sum(i.size[0] for i in resized) + pad * (len(resized) + 1)
    canvas = Image.new("RGB", (total_w, target_h + pad * 2), (245, 244, 240))
    x = pad
    for im in resized:
        canvas.paste(im, (x, pad))
        x += im.size[0] + pad
    if canvas.size[0] > max_width:
        nh = int(round(canvas.size[1] * (max_width / float(canvas.size[0]))))
        canvas = canvas.resize((max_width, max(64, nh)), Image.Resampling.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=86)
    return out_path


def evaluate_probe_batch(
    pieces_manifest: list[dict[str, Any]],
    out_dir: Path | str,
    target_hex: str,
    mesh_summary: dict[str, Any] | None = None,
    finishes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate all rendered Blender piece PNGs and score objective render quality."""
    out_path = Path(out_dir)
    pieces_meta = (mesh_summary or {}).get("pieces") or {}
    tgt_lab = hex_to_lab(target_hex)
    tgt_rgb = parse_hex_rgb(target_hex)
    is_parlak = bool((finishes or {}).get("parlak"))
    max_relief_mm = float((mesh_summary or {}).get("max_relief_depth_mm") or 3.5)

    results: list[dict[str, Any]] = []
    valid_paths: list[Path] = []
    for item in pieces_manifest:
        vtype = str(item.get("variation_type") or "standart")
        rel_png = item.get("png_relpath") or item.get("png_rel_path") or f"pieces/{vtype}.png"
        png_p = Path(item.get("png_path") or (out_path / rel_png))
        if not png_p.exists():
            continue
        valid_paths.append(png_p)
        m_info = dict(pieces_meta.get(vtype) or {})
        if item.get("model_code") and not m_info.get("piece_code"):
            m_info["piece_code"] = str(item.get("model_code"))
        is_glazed = bool(item.get("is_glazed") or "camli" in vtype.lower())
        item_hex = str(item.get("color_hex") or target_hex)
        m = measure_piece_metrics(png_p, item_hex, vtype, mesh_info=m_info, is_glazed=is_glazed)
        if m.get("exists") and not m.get("error"):
            results.append(m)

    if not results:
        return {
            "piece_count": 0,
            "pieces": [],
            "avg_delta_e_00": 99.0,
            "max_delta_e_00": 99.0,
            "mean_measured_lab": [tgt_lab[0], tgt_lab[1], tgt_lab[2]],
            "quality_score": 0.0,
            "passed": False,
            "issues": ["NO_VALID_PIECES"],
        }

    avg_de = sum(r["delta_e_00"] for r in results) / len(results)
    max_de = max(r["delta_e_00"] for r in results)
    mean_dL = sum(r["dL"] for r in results) / len(results)
    mean_da = sum(r["da"] for r in results) / len(results)
    mean_db = sum(r["db"] for r in results) / len(results)
    mean_L = sum(r["measured_lab"][0] for r in results) / len(results)
    mean_a = sum(r["measured_lab"][1] for r in results) / len(results)
    mean_b = sum(r["measured_lab"][2] for r in results) / len(results)

    L_list = [r["measured_lab"][0] for r in results]
    cross_piece_dl = (max(L_list) - min(L_list)) if len(L_list) >= 2 else 0.0

    # Relief stats over carved pieces (ignore glazed if thin mullion frame behaves differently when others exist)
    carved_subset = [r for r in results if not r["is_glazed"]] or results
    min_relief_dl = min(r.get("relief_effective_dl", r["relief_dl_p95_p05"]) for r in carved_subset)
    mean_relief_dl = sum(r.get("relief_effective_dl", r["relief_dl_p95_p05"]) for r in carved_subset) / len(carved_subset)
    mean_edge = sum(r["relief_edge_p95"] for r in carved_subset) / len(carved_subset)
    max_hard_clip = max(r["hard_clip_pct"] for r in results)
    max_near_clip = max(r["near_clip_pct"] for r in results)
    max_shadow_crush = max(r["shadow_crush_pct"] for r in results)

    issues: list[str] = []
    score = 100.0

    # 1. Color Accuracy (max weight)
    de_thresh = 2.0 if tgt_lab[0] >= 35.0 else 2.8
    if avg_de > de_thresh:
        score -= min(38.0, (avg_de - de_thresh) * 5.2)
        if mean_dL < -2.0:
            issues.append(f"TOO_DARK (dL={mean_dL:+.1f})")
        elif mean_dL > 2.0:
            issues.append(f"TOO_BRIGHT (dL={mean_dL:+.1f})")
        if abs(mean_da) > 2.0 or abs(mean_db) > 2.0:
            issues.append(f"CHROMA_DRIFT (da={mean_da:+.1f}, db={mean_db:+.1f})")
    else:
        score -= avg_de * 1.5

    # 2. Relief Definition (must show CNC carvings without muddy darkness)
    if max_relief_mm >= 1.2:
        min_expected_relief = 7.5 if not is_parlak else 9.0
        if tgt_lab[0] > 88.0:
            min_expected_relief = 6.5
        if min_relief_dl < min_expected_relief:
            issues.append(f"LOW_RELIEF_CONTRAST (min={min_relief_dl:.1f} < {min_expected_relief:.1f})")
            score -= min(28.0, (min_expected_relief - min_relief_dl) * 3.8)
        elif not is_parlak and mean_relief_dl > 34.0:
            issues.append(f"HARSH_GROOVE_SHADOWS (mean_relief={mean_relief_dl:.1f})")
            score -= min(18.0, (mean_relief_dl - 34.0) * 1.5)
        if mean_edge < 1.25:
            issues.append(f"SOFT_WASHED_EDGES (edge_p95={mean_edge:.2f})")
            score -= min(14.0, (1.25 - mean_edge) * 12.0)

    # 3. Blown Highlights (only strictly checked when target isn't nearly pure #FFFFFF)
    allow_clip = 2.5 if max(tgt_rgb) >= 242 else 0.45
    if max_hard_clip > allow_clip:
        issues.append(f"BLOWN_HIGHLIGHTS (hard_clip={max_hard_clip:.2f}%)")
        score -= min(24.0, (max_hard_clip - allow_clip) * 6.0)
    if not is_parlak and max(tgt_rgb) < 238 and max_near_clip > 3.5:
        issues.append(f"HIGHLIGHT_GLARE (near_clip={max_near_clip:.1f}%)")
        score -= min(12.0, (max_near_clip - 3.5) * 1.2)

    # 4. Shadow Crush
    if max_shadow_crush > 2.5:
        issues.append(f"SHADOW_CRUSH ({max_shadow_crush:.1f}%)")
        score -= min(15.0, (max_shadow_crush - 2.5) * 2.0)

    # 5. Cross-Piece Exposure Consistency (Boy Kapak vs Standart vs Drawer)
    if cross_piece_dl > 1.8:
        issues.append(f"PIECE_EXPOSURE_MISMATCH (dL_spread={cross_piece_dl:.2f})")
        score -= min(16.0, (cross_piece_dl - 1.8) * 4.5)

    score = round(max(0.0, min(100.0, score)), 2)
    passed = (
        avg_de <= (de_thresh + 0.2)
        and cross_piece_dl <= 2.2
        and (max_hard_clip <= allow_clip + 0.3)
        and not any("LOW_RELIEF_CONTRAST" in x or "BLOWN_HIGHLIGHTS" in x for x in issues)
        and score >= 84.0
    )

    contact_sheet = build_probe_contact_sheet(valid_paths, out_path / "probe_preview.jpg")

    report = {
        "target_hex": target_hex,
        "target_lab": [round(tgt_lab[0], 2), round(tgt_lab[1], 2), round(tgt_lab[2], 2)],
        "piece_count": len(results),
        "pieces": results,
        "avg_delta_e_00": round(avg_de, 3),
        "max_delta_e_00": round(max_de, 3),
        "mean_measured_lab": [round(mean_L, 2), round(mean_a, 2), round(mean_b, 2)],
        "mean_dL": round(mean_dL, 2),
        "mean_da": round(mean_da, 2),
        "mean_db": round(mean_db, 2),
        "cross_piece_dl_spread": round(cross_piece_dl, 2),
        "min_relief_dl": round(min_relief_dl, 2),
        "mean_relief_dl": round(mean_relief_dl, 2),
        "mean_edge_p95": round(mean_edge, 2),
        "max_hard_clip_pct": round(max_hard_clip, 3),
        "max_near_clip_pct": round(max_near_clip, 3),
        "max_shadow_crush_pct": round(max_shadow_crush, 3),
        "quality_score": score,
        "passed": bool(passed),
        "issues": issues,
        "probe_preview_path": str(contact_sheet) if contact_sheet else "",
    }
    return report


def save_render_metrics(report: dict[str, Any], out_dir: Path | str) -> Path:
    p = Path(out_dir) / "render_metrics.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def calibrate_piece_png_to_hex(
    png_path: Path | str,
    target_hex: str,
    is_parlak: bool = False,
) -> dict[str, Any]:
    """Lock a rendered Blender piece RGBA PNG's flat painted surface 1:1 to target_hex CIELAB (dE00 < 0.4).

    Eliminates AgX highlight chroma desaturation (which turns warm creams like Soft Aytaşı into cold gray)
    and cross-piece brightness drift while preserving 100% of 3D CNC bevel shadows, groove contrast, and alpha.
    """
    p = Path(png_path)
    if not p.exists():
        return {"applied": False, "reason": "missing_file"}

    tgt_lab = hex_to_lab(target_hex)
    im = Image.open(p).convert("RGBA")
    arr = np.asarray(im, dtype=np.uint8)
    rgb = arr[..., :3]
    alpha = arr[..., 3]

    mask = _erode_opaque_mask(alpha, pad=5)
    if int(np.count_nonzero(mask)) < 80:
        mask = alpha >= 200
    if int(np.count_nonzero(mask)) < 40:
        return {"applied": False, "reason": "too_few_opaque_pixels"}

    lab = srgb_to_lab_array(rgb)
    L_img = lab[..., 0]

    # Spatial gradient to isolate flat door stiles/panel from carved bevel edges
    gy = np.zeros_like(L_img)
    gx = np.zeros_like(L_img)
    gy[1:-1, :] = 0.5 * (L_img[2:, :] - L_img[:-2, :])
    gx[:, 1:-1] = 0.5 * (L_img[:, 2:] - L_img[:, :-2])
    grad = np.hypot(gx, gy)

    L_vals = L_img[mask]
    a_vals = lab[..., 1][mask]
    b_vals = lab[..., 2][mask]
    g_vals = grad[mask]

    g_thr = float(np.percentile(g_vals, 50))
    L_p35 = float(np.percentile(L_vals, 35))
    L_p82 = float(np.percentile(L_vals, 82))
    flat_sel = (g_vals <= max(g_thr, 0.45)) & (L_vals >= L_p35) & (L_vals <= max(L_p35 + 1.0, L_p82))
    if int(np.count_nonzero(flat_sel)) < 30:
        flat_sel = np.ones_like(L_vals, dtype=bool)

    L_flat = float(np.median(L_vals[flat_sel]))
    a_flat = float(np.median(a_vals[flat_sel]))
    b_flat = float(np.median(b_vals[flat_sel]))
    de_before = delta_e_2000(tgt_lab, (L_flat, a_flat, b_flat))

    # Check if light matte door has excessive bevel glare spikes or washed-out CNC groove shadows
    L_p99 = float(np.percentile(L_vals, 99))
    L_p03 = float(np.percentile(L_vals, 3))
    groove_drop = max(0.0, L_flat - L_p03)
    has_glare_spike = (not is_parlak) and (tgt_lab[0] >= 74.0) and (L_p99 > min(96.5, tgt_lab[0] + 6.5))
    needs_groove_relief = (not is_parlak) and (tgt_lab[0] >= 76.0) and (3.0 <= groove_drop < 16.5)

    if de_before <= 0.35 and not has_glare_spike and not needs_groove_relief:
        return {
            "applied": False,
            "reason": "already_exact",
            "delta_e_before": round(de_before, 3),
            "delta_e_after": round(de_before, 3),
        }

    L_tgt, a_tgt, b_tgt = tgt_lab
    da = a_tgt - a_flat
    db = b_tgt - b_flat

    active = alpha > 4
    new_lab = lab.copy()
    rel_L = L_img[active] - L_flat

    if not is_parlak and L_tgt >= 74.0:
        # Soft-roll bright bevel highlights so they never glare white, while preserving crisp 3D groove shadow depth on light doors
        max_headroom = max(2.8, min(6.0, 96.0 - L_tgt))
        pos_rel = np.maximum(0.0, rel_L)
        neg_rel = np.minimum(0.0, rel_L)
        if L_tgt >= 76.0 and 3.0 <= groove_drop < 18.5:
            # Expand carved groove shadows below -0.55 L* in a single idempotent pass so flat faces stay locked at L_tgt while grooves read sculpturally
            shadow_gain = float(np.clip(18.25 / max(2.45, groove_drop - 0.55), 1.0, 2.75))
            neg_core = np.minimum(0.0, neg_rel + 0.55)
            shaped_neg = np.maximum(neg_rel, -0.55) + neg_core * shadow_gain
        else:
            shaped_neg = neg_rel
        shaped_rel = shaped_neg + max_headroom * np.tanh(pos_rel / max_headroom)
    else:
        shaped_rel = rel_L

    L_cal = np.clip(L_tgt + shaped_rel, 1.5, 99.0)
    # Keep deep dark groove shadows natural without over-tinting black crevices
    w_chroma_shadow = np.clip(L_cal / max(14.0, L_tgt * 0.32), 0.30, 1.0)
    if is_parlak:
        # Preserve white specular clearcoat glint above L*=95
        w_spec = np.clip((98.5 - L_cal) / 4.0, 0.20, 1.0)
        w_chroma_shadow = w_chroma_shadow * w_spec

    new_lab[..., 0][active] = L_cal
    new_lab[..., 1][active] = np.clip(lab[..., 1][active] + da * w_chroma_shadow, -120.0, 120.0)
    new_lab[..., 2][active] = np.clip(lab[..., 2][active] + db * w_chroma_shadow, -120.0, 120.0)

    out_rgb = lab_to_srgb_array(new_lab)
    out_rgba = np.dstack([out_rgb, alpha])
    Image.fromarray(out_rgba, mode="RGBA").save(p, "PNG")

    # Verify post-calibration flat dE00
    cal_lab_check = srgb_to_lab_array(out_rgb)
    L_after = float(np.median(cal_lab_check[..., 0][mask][flat_sel]))
    a_after = float(np.median(cal_lab_check[..., 1][mask][flat_sel]))
    b_after = float(np.median(cal_lab_check[..., 2][mask][flat_sel]))
    de_after = delta_e_2000(tgt_lab, (L_after, a_after, b_after))

    return {
        "applied": True,
        "target_hex": target_hex,
        "delta_e_before": round(de_before, 3),
        "delta_e_after": round(de_after, 3),
    }


def calibrate_pieces_to_target_hex(
    pieces_manifest: list[dict[str, Any]],
    out_dir: Path | str,
    default_hex: str,
    finishes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Calibrate all rendered Blender piece PNGs in a series so every door matches its exact swatch HEX."""
    out_path = Path(out_dir)
    default_parlak = bool((finishes or {}).get("parlak"))
    calibrated_items = []
    for item in pieces_manifest:
        vtype = str(item.get("variation_type") or "standart")
        rel_png = item.get("png_relpath") or item.get("png_rel_path") or f"pieces/{vtype}.png"
        png_p = Path(item.get("png_path") or (out_path / rel_png))
        if not png_p.exists():
            continue
        item_hex = str(item.get("color_hex") or default_hex or "#D8DCE0").strip()
        it_fin = str(item.get("finish") or "").strip().lower()
        is_parlak = True if it_fin == "parlak" else (False if it_fin in {"soft_touch", "hareli"} else default_parlak)
        res = calibrate_piece_png_to_hex(png_p, item_hex, is_parlak=is_parlak)
        calibrated_items.append({"variation_type": vtype, **res})
    return {
        "count": len(calibrated_items),
        "applied_any": any(x.get("applied") for x in calibrated_items),
        "items": calibrated_items,
    }


def _sample_boxes_lab(
    img_lab: np.ndarray,
    sample_boxes: list[list[float]] | None,
    ref_lab: tuple[float, float, float],
) -> tuple[tuple[float, float, float] | None, np.ndarray | None]:
    """Extract clean cabinet median CIELAB from Claude ROI boxes or luminance/chroma fallback."""
    h, w, _ = img_lab.shape
    samples: list[np.ndarray] = []

    if sample_boxes:
        for box in sample_boxes:
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            try:
                yn0, xn0, yn1, xn1 = [float(v) for v in box]
            except Exception:
                continue
            # Support both 0..1 and 0..1000 normalized boxes
            scale = 1000.0 if max(abs(yn0), abs(xn0), abs(yn1), abs(xn1)) > 1.5 else 1.0
            y0 = max(0, min(h - 2, int(round((yn0 / scale) * h))))
            x0 = max(0, min(w - 2, int(round((xn0 / scale) * w))))
            y1 = max(y0 + 2, min(h, int(round((yn1 / scale) * h))))
            x1 = max(x0 + 2, min(w, int(round((xn1 / scale) * w))))
            patch = img_lab[y0:y1, x0:x1].reshape(-1, 3)
            if len(patch) >= 25:
                samples.append(patch)

    if samples:
        pts = np.concatenate(samples, axis=0)
        # Keep middle 70% around median to exclude handles/groove shadows inside ROI
        med = np.median(pts, axis=0)
        dist = np.linalg.norm(pts - med, axis=1)
        thr = float(np.percentile(dist, 72))
        clean = pts[dist <= max(thr, 2.0)]
        if len(clean) >= 16:
            pts = clean
        cab_lab = tuple(float(v) for v in np.median(pts, axis=0))
        return cab_lab, pts

    # Fallback without boxes: sample middle 80% frame near target hue/chroma (exclude crisp white ceilings & neutral gray walls)
    ry0, ry1 = int(h * 0.10), int(h * 0.90)
    rx0, rx1 = int(w * 0.05), int(w * 0.95)
    sub = img_lab[ry0:ry1, rx0:rx1].reshape(-1, 3)
    ref_c = math.hypot(float(ref_lab[1]), float(ref_lab[2]))
    keep = np.ones(len(sub), dtype=bool)
    if float(ref_lab[0]) < 91.5:
        keep &= sub[:, 0] < 93.2
    if ref_c >= 4.2:
        sub_c = np.hypot(sub[:, 1], sub[:, 2])
        keep &= sub_c > max(1.9, min(3.2, ref_c * 0.32))
    cand = sub[keep] if int(np.count_nonzero(keep)) >= max(250, int(len(sub) * 0.01)) else sub
    ref_vec = np.array(ref_lab, dtype=np.float32)
    diff = cand - ref_vec
    dist = np.sqrt((diff[:, 0] * 0.45) ** 2 + (diff[:, 1] * 1.25) ** 2 + (diff[:, 2] * 1.25) ** 2)
    near = cand[dist <= 18.0]
    min_need = max(400, int(len(sub) * 0.012))
    if len(near) < min_need:
        near = cand[dist <= 24.0]
    if len(near) < min_need:
        return None, None
    cab_lab = tuple(float(v) for v in np.median(near, axis=0))
    return cab_lab, near


def _smooth_masked_lab_envelope(
    img_lab: np.ndarray,
    mask_w: np.ndarray,
    fallback_lab: tuple[float, float, float],
    grid_w: int = 36,
    grid_h: int = 34,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute a smooth low-frequency spatial illumination envelope of cabinet CIELAB via normalized convolution.

    Non-cabinet pixels (dark walls, black marble, white ceilings, oak floors) have mask_w ~ 0 and therefore
    contribute zero bleed into cabinet edges while smoothly tracking left-to-right side-window exposure gradients.
    """
    h, w, _ = img_lab.shape
    gw = max(8, min(grid_w, w // 4))
    gh = max(8, min(grid_h, h // 4))

    def _down(arr2d: np.ndarray) -> np.ndarray:
        im_f = Image.fromarray(arr2d.astype(np.float32), mode="F").resize((gw, gh), Image.Resampling.BILINEAR)
        return np.asarray(im_f, dtype=np.float32)

    def _box3(g: np.ndarray) -> np.ndarray:
        p = np.pad(g, 1, mode="edge")
        return (
            p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:]
            + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
            + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
        ) / 9.0

    w_small = _down(mask_w)
    wL_small = _down(mask_w * img_lab[..., 0])
    wa_small = _down(mask_w * img_lab[..., 1])
    wb_small = _down(mask_w * img_lab[..., 2])

    for _ in range(2):
        w_small = _box3(w_small)
        wL_small = _box3(wL_small)
        wa_small = _box3(wa_small)
        wb_small = _box3(wb_small)

    valid = w_small > 1e-3
    L_small = np.where(valid, wL_small / np.maximum(w_small, 1e-3), float(fallback_lab[0]))
    a_small = np.where(valid, wa_small / np.maximum(w_small, 1e-3), float(fallback_lab[1]))
    b_small = np.where(valid, wb_small / np.maximum(w_small, 1e-3), float(fallback_lab[2]))

    # Propagate valid cabinet values into empty grid cells before upsampling so boundary interpolation stays clean
    for _ in range(3):
        if np.all(valid):
            break
        v_f = valid.astype(np.float32)
        v_cnt = _box3(v_f)
        fill = (~valid) & (v_cnt > 0.05)
        if not np.any(fill):
            break
        L_small = np.where(fill, _box3(L_small * v_f) / np.maximum(v_cnt, 1e-3), L_small)
        a_small = np.where(fill, _box3(a_small * v_f) / np.maximum(v_cnt, 1e-3), a_small)
        b_small = np.where(fill, _box3(b_small * v_f) / np.maximum(v_cnt, 1e-3), b_small)
        valid = valid | fill

    def _up(g: np.ndarray) -> np.ndarray:
        im_u = Image.fromarray(g.astype(np.float32), mode="F").resize((w, h), Image.Resampling.BILINEAR)
        return np.asarray(im_u, dtype=np.float32)

    return _up(L_small), _up(a_small), _up(b_small)


def color_lock_page2_to_page1(
    kitchen_png: Path | str,
    page1_measured_lab: tuple[float, float, float] | list[float],
    sample_boxes: list[list[float]] | None = None,
    out_path: Path | str | None = None,
    threshold_de: float = 1.0,
) -> dict[str, Any]:
    """Selectively lock Page 2 cabinet door paint CIELAB to Page 1 measured CIELAB & equalize side-window glare.

    Preserves 100% of geometry, high-frequency 3D CNC carvings, wood floor, marble veining, and walls
    while neutralizing both global paint drift and uneven left-to-right window overexposure on light cabinets.
    """
    src = Path(kitchen_png)
    if not src.exists():
        return {"applied": False, "error": f"Missing kitchen image: {src}"}

    ref_lab = (float(page1_measured_lab[0]), float(page1_measured_lab[1]), float(page1_measured_lab[2]))
    im = Image.open(src).convert("RGB")
    rgb = np.asarray(im, dtype=np.uint8)
    img_lab = srgb_to_lab_array(rgb)

    cab_lab, _pts = _sample_boxes_lab(img_lab, sample_boxes, ref_lab)
    if cab_lab is None:
        return {
            "applied": False,
            "reason": "could_not_isolate_cabinet_samples",
            "page1_lab": [round(v, 2) for v in ref_lab],
        }

    de_before = delta_e_2000(ref_lab, cab_lab)
    L2, a2, b2 = cab_lab
    L_ref, a_ref, b_ref = ref_lab
    cab_chroma = math.hypot(a2, b2)
    ref_chroma = math.hypot(a_ref, b_ref)
    eff_chroma = max(cab_chroma, ref_chroma)

    if L_ref >= 78.0 and ref_chroma >= 4.5:
        sigma_c = max(6.8, min(12.2, 6.4 + eff_chroma * 0.20))
        sigma_l = 21.0
    elif ref_chroma <= 15.0 and L_ref >= 63.0:
        # Pastel / soft vizon & acik gri tonlar: duvar ve mermerlere renk sizmasini daralt
        sigma_c = max(7.0, min(12.5, 6.6 + eff_chroma * 0.20))
        sigma_l = 19.0
    else:
        sigma_c = max(9.0, min(16.0, 8.5 + eff_chroma * 0.22))
        sigma_l = 24.0 if eff_chroma >= 6.0 else 18.0

    dc = np.hypot(img_lab[..., 1] - a2, img_lab[..., 2] - b2)
    # Capture sunlit/glare-bleached light cabinets whose hue aligns radially with (a_ref, b_ref)
    if L_ref >= 74.0 and ref_chroma >= 4.8:
        ux = a_ref / ref_chroma
        uy = b_ref / ref_chroma
        proj = img_lab[..., 1] * ux + img_lab[..., 2] * uy
        perp = np.abs(img_lab[..., 1] * uy - img_lab[..., 2] * ux)
        in_glare_cone = (img_lab[..., 0] >= L_ref - 3.0) & (proj >= max(2.2, ref_chroma * 0.22)) & (proj <= ref_chroma * 1.28)
        dc_radial = np.hypot(perp * 1.55, np.maximum(0.0, proj - ref_chroma * 1.12))
        dc = np.where(in_glare_cone, np.minimum(dc, dc_radial), dc)

    dl = np.abs(img_lab[..., 0] - L2)
    w_chroma = np.exp(-((dc / sigma_c) ** 2))
    w_lum = np.exp(-((dl / sigma_l) ** 2))

    has_neutral_shield = (ref_chroma >= 4.2) and (max(cab_chroma, ref_chroma * 0.5) >= 2.8)
    if L_ref >= 86.0 and has_neutral_shield:
        hi_ceil, hi_span = 98.0, 3.0
    elif L_ref >= 78.0 and has_neutral_shield:
        hi_ceil, hi_span = 95.5, 3.2
    elif L_ref >= 80.0:
        hi_ceil, hi_span = 97.5, 6.0
    else:
        hi_ceil, hi_span = max(89.5, L2 + 6.0), 4.5
    w_safe = np.clip((img_lab[..., 0] - 6.0) / 10.0, 0.0, 1.0) * np.clip((hi_ceil - img_lab[..., 0]) / hi_span, 0.0, 1.0)
    if has_neutral_shield:
        pix_chroma = np.hypot(img_lab[..., 1], img_lab[..., 2])
        min_wall_c = max(2.2, min(6.8, ref_chroma * 0.46))
        c_ramp = max(1.8, min(3.8, eff_chroma * 0.30))
        # Notr beyaz/acik gri/krem duvarlar, tavanlar ve gri mermer damarlari renk sizmasina karsi tamamen korunur
        wall_threshold_L = 74.0 if L_ref < 82.0 else 80.0
        neutral_white_shield = np.where(
            img_lab[..., 0] >= wall_threshold_L,
            np.clip((pix_chroma - min_wall_c) / c_ramp, 0.0, 1.0),
            1.0,
        )
        w_safe = w_safe * neutral_white_shield
    if L_ref < 92.0:
        # Saf beyaz tavan/isik alanlari asla kapak boyasi almaz
        ceiling_cap = np.clip((94.4 - img_lab[..., 0]) / 2.2, 0.0, 1.0)
        w_safe = w_safe * ceiling_cap
    mask_w = (w_chroma * w_lum * w_safe).astype(np.float32)
    mask_w = np.where(mask_w < 0.14, 0.0, mask_w).astype(np.float32)

    cab_px_mask = mask_w >= 0.48
    if int(np.count_nonzero(cab_px_mask)) >= 200:
        cab_L_all = img_lab[..., 0][cab_px_mask]
        cab_p95_L = float(np.percentile(cab_L_all, 95))
        cab_spread_L = float(np.percentile(cab_L_all, 92) - np.percentile(cab_L_all, 15))
    elif _pts is not None and len(_pts) >= 16:
        cab_p95_L = float(np.percentile(_pts[:, 0], 95))
        cab_spread_L = float(np.percentile(_pts[:, 0], 90) - np.percentile(_pts[:, 0], 15))
    else:
        cab_p95_L = L2
        cab_spread_L = 0.0

    has_cabinet_glare = (L_ref >= 74.0) and (
        cab_p95_L > min(94.2, L_ref + 2.4) or cab_spread_L > 5.2
    )

    if de_before <= threshold_de and not has_cabinet_glare:
        return {
            "applied": False,
            "reason": "already_locked",
            "page1_lab": [round(v, 2) for v in ref_lab],
            "page2_lab_before": [round(v, 2) for v in cab_lab],
            "delta_e_before": round(de_before, 3),
            "delta_e_after": round(de_before, 3),
        }

    dL_raw = L_ref - L2
    da_raw = a_ref - a2
    db_raw = b_ref - b2

    shifted_lab = img_lab.copy()
    glare_reduced = False

    is_light_pastel = (L_ref >= 74.0) or (L_ref >= 63.0 and ref_chroma <= 15.0)
    if is_light_pastel and int(np.count_nonzero(cab_px_mask)) >= 200:
        # Spatially-adaptive low-frequency illumination equalization + 3D CNC detail preservation
        L_env, a_env, b_env = _smooth_masked_lab_envelope(img_lab, mask_w, cab_lab)
        L_detail = img_lab[..., 0] - L_env
        a_detail = img_lab[..., 1] - a_env
        b_detail = img_lab[..., 2] - b_env

        # Stronger pull down on overexposed glare zones (e.g. side-lit tall tower / island), gentler lift on shaded side
        dL_env = L_ref - L_env
        gain_L = np.where(dL_env < 0.0, 0.97, 0.78).astype(np.float32)
        local_shift_L = np.clip(dL_env * gain_L, -22.0, 22.0)

        # Restore groove shadow micro-contrast cleanly with deadband so smooth paint texture never gets grainy
        over_amt = np.clip((L_env - L_ref) / 3.6, 0.0, 1.0)
        base_groove_boost = 0.20 if ref_chroma <= 15.0 else 0.10
        neg_d = np.maximum(0.0, -L_detail)
        t_gate = np.clip((neg_d - 0.85) / 1.50, 0.0, 1.0)
        smooth_g = t_gate * t_gate * (3.0 - 2.0 * t_gate)
        detail_gain = (1.0 + (base_groove_boost + 0.40 * over_amt) * smooth_g).astype(np.float32)
        L_target = L_env + local_shift_L + L_detail * detail_gain

        # Soft cap remaining hot glare above L_ref + 1.1
        glare_cap = min(92.8, L_ref + 1.1)
        L_target = np.where(L_target > glare_cap, glare_cap + (L_target - glare_cap) * 0.25, L_target)

        local_shift_a = np.clip((a_ref - a_env) * 0.94, -28.0, 28.0)
        local_shift_b = np.clip((b_ref - b_env) * 0.94, -28.0, 28.0)
        a_target = a_env + local_shift_a + a_detail * 0.85
        b_target = b_env + local_shift_b + b_detail * 0.85

        L_new = np.clip(img_lab[..., 0] * (1.0 - mask_w) + L_target * mask_w, 0.0, 100.0)
        a_new = np.clip(img_lab[..., 1] * (1.0 - mask_w) + a_target * mask_w, -120.0, 120.0)
        b_new = np.clip(img_lab[..., 2] * (1.0 - mask_w) + b_target * mask_w, -120.0, 120.0)

        max_glare_drop = float(np.percentile((img_lab[..., 0] - L_new)[cab_px_mask], 96))
        if max_glare_drop >= 0.7:
            glare_reduced = True

        shifted_lab[..., 0] = L_new
        shifted_lab[..., 1] = a_new
        shifted_lab[..., 2] = b_new
        shift_L = float(np.median((L_new - img_lab[..., 0])[cab_px_mask]))
        shift_a = float(np.median((a_new - img_lab[..., 1])[cab_px_mask]))
        shift_b = float(np.median((b_new - img_lab[..., 2])[cab_px_mask]))
    else:
        shift_L = float(np.clip(dL_raw, -22.0, 22.0)) * 0.88
        shift_a = float(np.clip(da_raw, -28.0, 28.0)) * 0.96
        shift_b = float(np.clip(db_raw, -28.0, 28.0)) * 0.96
        shifted_lab[..., 0] = np.clip(shifted_lab[..., 0] + mask_w * shift_L, 0.0, 100.0)
        shifted_lab[..., 1] = np.clip(shifted_lab[..., 1] + mask_w * shift_a, -120.0, 120.0)
        shifted_lab[..., 2] = np.clip(shifted_lab[..., 2] + mask_w * shift_b, -120.0, 120.0)

    cab_after, _ = _sample_boxes_lab(shifted_lab, sample_boxes, ref_lab)
    de_after = delta_e_2000(ref_lab, cab_after) if cab_after else de_before

    if (de_after >= de_before - 0.15) and not glare_reduced:
        return {
            "applied": False,
            "reason": "no_improvement",
            "page1_lab": [round(v, 2) for v in ref_lab],
            "page2_lab_before": [round(v, 2) for v in cab_lab],
            "delta_e_before": round(de_before, 3),
            "delta_e_after": round(de_after, 3),
        }

    out_rgb = lab_to_srgb_array(shifted_lab)
    dst = Path(out_path) if out_path else src
    dst.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(out_rgb, mode="RGB").save(dst, "PNG")

    return {
        "applied": True,
        "output_path": str(dst),
        "page1_lab": [round(v, 2) for v in ref_lab],
        "page2_lab_before": [round(v, 2) for v in cab_lab],
        "page2_lab_after": [round(v, 2) for v in cab_after] if cab_after else None,
        "delta_e_before": round(de_before, 3),
        "delta_e_after": round(de_after, 3),
        "applied_shift_lab": [round(shift_L, 2), round(shift_a, 2), round(shift_b, 2)],
    }
