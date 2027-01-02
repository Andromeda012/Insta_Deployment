"""3D mesh relief, CNC carving depth, tier/fluting topology, and glazed cutout analyzer.

Runs cleanly inside Blender (using mathutils.bvhtree) and can also be imported
outside Blender for schema/summary helpers without requiring bpy.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any


def parse_hex_rgb(hex_str: str) -> tuple[int, int, int]:
    """Parse #RRGGBB or RRGGBB into integer 0..255 RGB tuple."""
    s = str(hex_str or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return (216, 220, 224)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (216, 220, 224)


def srgb_to_linear_channel(c_255: float) -> float:
    c = max(0.0, min(1.0, float(c_255) / 255.0))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rgb_to_lab(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert sRGB (0..255) to CIE L*a*b* (D65/2 deg)."""
    r = srgb_to_linear_channel(rgb[0])
    g = srgb_to_linear_channel(rgb[1])
    b = srgb_to_linear_channel(rgb[2])

    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.00000
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    eps = 216.0 / 24389.0
    kap = 24389.0 / 27.0

    def f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > eps else (kap * t + 16.0) / 116.0

    fx, fy, fz = f(x), f(y), f(z)
    L = 116.0 * fy - 16.0
    a = 500.0 * (fx - fy)
    b_val = 200.0 * (fy - fz)
    return (round(L, 3), round(a, 3), round(b_val, 3))


def hex_to_lab(hex_str: str) -> tuple[float, float, float]:
    return rgb_to_lab(parse_hex_rgb(hex_str))


def compute_relative_luminance(hex_str: str) -> float:
    """Compute ITU-R BT.709 / IEC 61966-2-1 perceptual relative luminance Y in [0.0, 1.0]."""
    r, g, b = parse_hex_rgb(hex_str)
    y = (
        0.2126 * srgb_to_linear_channel(r)
        + 0.7152 * srgb_to_linear_channel(g)
        + 0.0722 * srgb_to_linear_channel(b)
    )
    return round(y, 5)


def is_light_color(
    hex_str: str,
    *,
    lum_threshold: float | None = None,
    pastel_lum_threshold: float | None = None,
    pastel_max_chroma: float | None = None,
) -> bool:
    """Detect light/pastel lacquer tones (e.g. Soft Aytaşı, Soft Vizon, Krem, Beyaz).

    Leaves darker/medium and rich warm tones (e.g. GK-713 Soft Gri #969992,
    GK-709 Cappucino #CDBA88) False so their working calibration stays intact.
    """
    if lum_threshold is None or pastel_lum_threshold is None or pastel_max_chroma is None:
        try:
            from config import LIGHT_COLOR_CONFIG  # type: ignore
            if lum_threshold is None:
                lum_threshold = float(LIGHT_COLOR_CONFIG.get("relative_luminance_threshold", 0.52))
            if pastel_lum_threshold is None:
                pastel_lum_threshold = float(LIGHT_COLOR_CONFIG.get("pastel_relative_luminance_threshold", 0.33))
            if pastel_max_chroma is None:
                pastel_max_chroma = float(LIGHT_COLOR_CONFIG.get("pastel_max_chroma", 15.0))
        except Exception:
            lum_threshold = 0.52 if lum_threshold is None else lum_threshold
            pastel_lum_threshold = 0.33 if pastel_lum_threshold is None else pastel_lum_threshold
            pastel_max_chroma = 15.0 if pastel_max_chroma is None else pastel_max_chroma

    rel_lum = compute_relative_luminance(hex_str)
    if rel_lum >= float(lum_threshold):
        return True
    _, a, b = hex_to_lab(hex_str)
    chroma = math.hypot(a, b)
    return bool(rel_lum >= float(pastel_lum_threshold) and chroma <= float(pastel_max_chroma))


def classify_color_lab(lab: tuple[float, float, float], hex_str: str | None = None) -> dict[str, Any]:
    L, a, b = lab
    chroma = math.hypot(a, b)
    if L >= 85.0:
        b_class = "very_light"
    elif L >= 68.0:
        b_class = "light"
    elif L >= 42.0:
        b_class = "medium"
    else:
        b_class = "dark"

    if chroma <= 6.0:
        c_class = "neutral"
    elif chroma <= 22.0:
        c_class = "muted"
    else:
        c_class = "saturated"

    if hex_str:
        light_flag = is_light_color(hex_str)
        rel_lum = compute_relative_luminance(hex_str)
    else:
        # Approximate relative luminance Y from CIE L* when called with lab tuple only
        fy = (L + 16.0) / 116.0
        eps = 216.0 / 24389.0
        kap = 24389.0 / 27.0
        rel_lum = round(fy ** 3 if fy ** 3 > eps else (116.0 * fy - 16.0) / kap, 5)
        light_flag = bool(rel_lum >= 0.52 or (rel_lum >= 0.33 and chroma <= 15.0))

    return {
        "L": round(L, 2),
        "a": round(a, 2),
        "b": round(b, 2),
        "chroma": round(chroma, 2),
        "relative_luminance": rel_lum,
        "is_light_color": light_flag,
        "brightness_class": b_class,
        "chroma_class": c_class,
        "cache_l_bucket": b_class,
        "cache_c_bucket": c_class,
    }


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * max(0.0, min(100.0, pct)) / 100.0
    lo = int(math.floor(idx))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _count_profile_ridges_and_valleys(profile: list[float], step_thresh_mm: float = 0.45) -> dict[str, Any]:
    """Count stepped terraces/ridges and repeating CNC valleys along a 1D depth scanline."""
    if len(profile) < 12:
        return {"step_count": 0, "valley_count": 0, "ridge_tiers": 0}

    # Look at outer-to-center half-profile for concentric frame tiers
    half = profile[: len(profile) // 2 + 1]
    n_half = len(half)

    # Smooth slightly with 3-tap median-like filter to remove STL facet micro-jitter
    smooth = []
    for i, v in enumerate(half):
        nb = [half[j] for j in range(max(0, i - 1), min(n_half, i + 2)) if half[j] is not None]
        if not nb:
            smooth.append(0.0)
        else:
            nb.sort()
            smooth.append(nb[len(nb) // 2])

    # Significant monotonic transitions (> step_thresh_mm) from outer flat stile inward
    steps = 0
    direction = 0  # +1 deeper, -1 shallower
    anchor = smooth[0]
    for val in smooth[1:]:
        diff = val - anchor
        if abs(diff) >= step_thresh_mm:
            new_dir = 1 if diff > 0 else -1
            if new_dir != direction or abs(diff) >= step_thresh_mm * 1.45:
                steps += 1
                direction = new_dir
                anchor = val
            else:
                anchor = val if (new_dir == 1 and val > anchor) or (new_dir == -1 and val < anchor) else anchor

    # Full scanline valley count for Tarama / fluted channels
    valid_full = [0.0 if v is None else v for v in profile]
    valleys = 0
    i = 2
    n_full = len(valid_full)
    while i < n_full - 2:
        cur = valid_full[i]
        left = max(valid_full[max(0, i - 3) : i])
        right = max(valid_full[i + 1 : min(n_full, i + 4)])
        if (left - cur) < -step_thresh_mm and (right - cur) < -step_thresh_mm:
            # cur is deeper (+mm) than neighbors
            valleys += 1
            i += 2
            continue
        i += 1

    # Concentric tier count = downward transitions or distinct carved plateaus (clamp sensible 0..6)
    ridge_tiers = max(0, min(6, int(round(steps / 1.5)) if steps >= 2 else (1 if steps == 1 else 0)))
    return {
        "step_count": int(steps),
        "valley_count": int(valleys),
        "ridge_tiers": int(ridge_tiers),
    }


def _extract_molding_cross_section(profile: list[float], half_width_mm: float = 200.0) -> dict[str, Any]:
    """Extract exact outer-to-center relief transitions (grooves + proud raised bead ridges + center panel)."""
    if len(profile) < 20:
        return {
            "groove_valleys": 0,
            "raised_beads": 0,
            "outer_stile_pct": 14.0,
            "center_panel_type": "recessed_flat",
            "profile_topology_str": "stepped recessed frame perimeter with flat inner center panel",
        }

    half = [0.0 if v is None else float(v) for v in profile[: len(profile) // 2 + 1]]
    n = len(half)
    # 3-tap median smoothing strips STL facet chatter while preserving sharp 2mm steps/beads
    sm: list[float] = []
    for i in range(n):
        win = sorted(half[max(0, i - 1) : min(n, i + 2)])
        sm.append(win[len(win) // 2])

    # Identify outer flat stile width (% of full door width = idx/n * 50%)
    outer_ref = sm[0]
    first_cut_idx = n // 4
    for i in range(1, n):
        if abs(sm[i] - outer_ref) >= 0.40:
            first_cut_idx = i
            break
    outer_stile_pct = round((first_cut_idx / float(max(1, n))) * 50.0, 1)

    # Walk from first_cut_idx toward center to build discrete up/down feature sequence
    # Positive depth (+mm) = deeper recessed groove; smaller depth (-step) = proud raised bead stepping back toward front face
    extrema: list[tuple[str, float, int]] = []  # ("VALLEY"|"BEAD", depth_mm, idx)
    anchor_d = outer_ref
    trend = 0  # +1 deepening (+mm), -1 rising (-mm)
    best_idx = first_cut_idx
    best_val = sm[first_cut_idx]

    for i in range(first_cut_idx, n):
        v = sm[i]
        if trend == 0:
            if v - anchor_d >= 0.40:
                trend = 1
                best_idx, best_val = i, v
            elif anchor_d - v >= 0.40:
                trend = -1
                best_idx, best_val = i, v
        elif trend == 1:
            if v > best_val:
                best_val, best_idx = v, i
            elif best_val - v >= 0.35:
                extrema.append(("GROOVE", round(best_val, 1), best_idx))
                trend = -1
                best_idx, best_val = i, v
        elif trend == -1:
            if v < best_val:
                best_val, best_idx = v, i
            elif v - best_val >= 0.35:
                extrema.append(("RAISED_BEAD", round(best_val, 1), best_idx))
                trend = 1
                best_idx, best_val = i, v

    # Final inner center plateau height vs outer frame (sm[0]) and deepest groove
    center_d = round(sum(sm[max(0, n - 5) :]) / float(len(sm[max(0, n - 5) :])), 1)
    max_d = max(sm) if sm else 0.0
    if trend == 1 and best_val - center_d >= 0.40:
        extrema.append(("GROOVE", round(best_val, 1), best_idx))
    elif (
        trend == 1
        and extrema
        and extrema[-1][0] == "RAISED_BEAD"
        and center_d - extrema[-1][1] >= 0.40
    ):
        # GK-710 Country style: outer groove -> PROUD RAISED BEAD -> inner step-down onto flat recessed center panel!
        step_ix = min(n - 4, max(extrema[-1][2] + 1, best_idx))
        extrema.append(("INNER_STEP", round(max(best_val, center_d), 1), step_ix))

    # Do not count tiny end-zone before center twice
    cleaned = []
    for kind, dv, ix in extrema:
        if ix < n - 3:
            cleaned.append((kind, dv, ix))
        elif kind in {"GROOVE", "INNER_STEP"}:
            cleaned.append((kind, dv, ix))

    # Every emitted RAISED_BEAD already stepped back down >=0.35mm on its inner side (line 215), so every one is a true proud bead!
    groove_valleys = sum(1 for k, _dv, _ix in cleaned if k in {"GROOVE", "INNER_STEP"})
    if groove_valleys == 0 and max_d >= 0.8:
        groove_valleys = 1
    raised_beads = sum(1 for k, _dv, _ix in cleaned if k == "RAISED_BEAD")

    if max_d < 0.7:
        center_type = "flush_flat"
    elif abs(center_d - outer_ref) < 0.6 and groove_valleys >= 1:
        center_type = "raised_pillow_flush_with_frame"
    elif max_d - center_d >= 0.8:
        center_type = "raised_stepped_center_panel"
    else:
        center_type = "recessed_flat_center_panel"

    tokens = [f"flat outer border rail (~{outer_stile_pct:.0f}%/{max(12, int(round(half_width_mm * 2 * outer_stile_pct / 100.0)))}mm wide)"]
    for kind, dv, _ix in cleaned[:6]:
        if kind == "GROOVE":
            tokens.append(f"recessed CNC groove (-{dv:.1f}mm)")
        elif kind == "INNER_STEP":
            tokens.append(f"inner stepped rebate drop (-{dv:.1f}mm)")
        else:
            tokens.append(f"PROUD RAISED INTERMEDIATE BEAD MOLDING (-{dv:.1f}mm)")
    if center_type == "raised_pillow_flush_with_frame":
        tokens.append("raised center panel level with outer frame")
    elif center_type == "raised_stepped_center_panel":
        tokens.append(f"inner raised center panel (-{center_d:.1f}mm)")
    elif center_type == "recessed_flat_center_panel":
        tokens.append(f"flat recessed center field (-{center_d:.1f}mm)")

    return {
        "groove_valleys": int(groove_valleys),
        "raised_beads": int(raised_beads),
        "outer_stile_pct": float(outer_stile_pct),
        "center_panel_type": center_type,
        "profile_topology_str": " -> ".join(tokens),
    }


def _detect_corner_silhouette(depth_grid: list[list[float | None]]) -> str:
    """Detect whether the inner CNC molding top perimeter is straight miter, arched crown, or corner-notched."""
    nz = len(depth_grid)
    nx = len(depth_grid[0]) if nz else 0
    if nz < 24 or nx < 24:
        return "rectangular_miter"

    def _first_top_cut_z(col_frac: float) -> float | None:
        ix = max(2, min(nx - 3, int(nx * col_frac)))
        vals = [depth_grid[r][ix] for r in range(nz)]
        outer = vals[-1] if vals[-1] is not None else 0.0
        for r in range(nz - 3, nz // 2, -1):
            v = vals[r]
            if v is not None and abs(v - outer) >= 0.45:
                return (nz - 1 - r) / float(nz)
        return None

    z_mid = _first_top_cut_z(0.50)
    z_qtr = _first_top_cut_z(0.28)
    z_corner = _first_top_cut_z(0.18)
    if z_mid is not None and z_qtr is not None and z_corner is not None:
        if z_mid + 0.035 < z_qtr and z_qtr + 0.015 < z_corner:
            return "arched_top_crown"
        if abs(z_corner - z_qtr) >= 0.035 and z_mid <= z_qtr + 0.02:
            return "stepped_notched_corners"
    return "rectangular_miter"


def _detect_glazed_grid(cutout_grid: list[list[bool]]) -> dict[str, Any]:
    """Detect whether through-cutouts exist and estimate pane grid rows x cols."""
    rows = len(cutout_grid)
    cols = len(cutout_grid[0]) if rows else 0
    if rows == 0 or cols == 0:
        return {"has_cutouts": False, "cutout_ratio": 0.0, "pane_rows": 0, "pane_cols": 0, "pane_count": 0}

    total = rows * cols
    cut_cells = sum(1 for r in cutout_grid for c in r if c)
    ratio = cut_cells / float(total)
    if ratio < 0.06:
        return {"has_cutouts": False, "cutout_ratio": round(ratio, 4), "pane_rows": 0, "pane_cols": 0, "pane_count": 0}

    # Project onto X (cols) and Z (rows) to count continuous mullion gaps
    row_fractions = [sum(1 for c in row if c) / float(cols) for row in cutout_grid]
    col_fractions = [sum(1 for r in range(rows) if cutout_grid[r][c]) / float(rows) for c in range(cols)]

    def count_segments(fracs: list[float], on_thr: float = 0.25) -> int:
        segs = 0
        in_seg = False
        for f in fracs:
            if f >= on_thr and not in_seg:
                segs += 1
                in_seg = True
            elif f < on_thr * 0.5 and in_seg:
                in_seg = False
        return max(1 if segs > 0 else 0, segs)

    pane_rows = count_segments(row_fractions)
    pane_cols = count_segments(col_fractions)
    return {
        "has_cutouts": True,
        "cutout_ratio": round(ratio, 4),
        "pane_rows": int(pane_rows),
        "pane_cols": int(pane_cols),
        "pane_count": int(pane_rows * pane_cols),
    }


def analyze_blender_object_relief(
    obj: Any,
    variation_type: str,
    target_hex: str,
    is_glazed: bool = False,
    piece_code: str = "",
) -> dict[str, Any]:
    """Cast an orthographic -Y -> +Y ray grid across a Blender mesh object to quantify CNC relief."""
    color_info = classify_color_lab(hex_to_lab(target_hex), hex_str=target_hex)
    fallback = {
        "piece_code": piece_code,
        "variation_type": variation_type,
        "is_glazed": bool(is_glazed),
        "width_mm": 0.0,
        "height_mm": 0.0,
        "thickness_mm": 0.0,
        "max_relief_depth_mm": 3.5,
        "mean_groove_depth_mm": 1.2,
        "p90_relief_depth_mm": 3.0,
        "depth_class": "medium_stepped",
        "estimated_frame_tiers": 2,
        "horizontal_ridge_count": 2,
        "vertical_ridge_count": 2,
        "has_vertical_fluting": False,
        "flute_count": 0,
        "has_horizontal_grooves": False,
        "has_scrollwork_ornament": False,
        "glazed_grid": {"has_cutouts": bool(is_glazed), "cutout_ratio": 0.0, "pane_rows": 0, "pane_cols": 0, "pane_count": 0},
        "target_color_hex": str(target_hex or "").strip(),
        "target_color_lab": [color_info["L"], color_info["a"], color_info["b"]],
        "color_info": color_info,
    }

    try:
        from mathutils import Vector
        from mathutils.bvhtree import BVHTree
    except Exception:
        return fallback

    if obj is None or getattr(obj, "type", None) != "MESH" or not getattr(obj, "data", None):
        return fallback

    mesh = obj.data
    if len(mesh.vertices) < 3 or len(mesh.polygons) < 1:
        return fallback

    mat = obj.matrix_world
    verts = [mat @ v.co for v in mesh.vertices]
    polys = [tuple(p.vertices) for p in mesh.polygons]
    if not verts or not polys:
        return fallback

    xs = [v.x for v in verts]
    ys = [v.y for v in verts]
    zs = [v.z for v in verts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)

    w_mm = (max_x - min_x) * 1000.0
    h_mm = (max_z - min_z) * 1000.0
    d_mm = max(1.0, (max_y - min_y) * 1000.0)
    if w_mm < 10.0 or h_mm < 10.0:
        return fallback

    bvh = BVHTree.FromPolygons(verts, polys)

    nx, nz = 112, 112
    margin_x = max(0.002, (max_x - min_x) * 0.015)
    margin_z = max(0.002, (max_z - min_z) * 0.015)
    ray_dir = Vector((0.0, 1.0, 0.0))
    ray_start_y = min_y - 0.04
    ray_max_dist = (max_y - min_y) + 0.08

    hit_y_grid: list[list[float | None]] = []
    outer_hits_y: list[float] = []
    for iz in range(nz):
        fz = iz / float(nz - 1)
        z = (min_z + margin_z) + fz * max(1e-4, (max_z - min_z) - 2.0 * margin_z)
        row: list[float | None] = []
        for ix in range(nx):
            fx = ix / float(nx - 1)
            x = (min_x + margin_x) + fx * max(1e-4, (max_x - min_x) - 2.0 * margin_x)
            loc, _norm, _idx, _dist = bvh.ray_cast(Vector((x, ray_start_y, z)), ray_dir, ray_max_dist)
            if loc is None:
                row.append(None)
            else:
                hy = float(loc.y)
                row.append(hy)
                if fx <= 0.08 or fx >= 0.92 or fz <= 0.08 or fz >= 0.92:
                    outer_hits_y.append(hy)
        hit_y_grid.append(row)

    outer_hits_y.sort()
    front_y = _percentile(outer_hits_y, 20.0) if outer_hits_y else min_y

    all_depths: list[float] = []
    inner_depths: list[float] = []
    depth_grid: list[list[float | None]] = []
    cutout_grid: list[list[bool]] = []

    through_thresh_mm = max(10.0, d_mm * 0.72)
    for iz in range(nz):
        fz = iz / float(nz - 1)
        d_row: list[float | None] = []
        c_row: list[bool] = []
        for ix in range(nx):
            fx = ix / float(nx - 1)
            hy = hit_y_grid[iz][ix]
            if hy is None:
                d_row.append(None)
                c_row.append(True)
                continue
            rel_mm = (hy - front_y) * 1000.0
            if rel_mm >= through_thresh_mm:
                d_row.append(None)
                c_row.append(True)
                continue
            c_row.append(False)
            d_val = max(0.0, rel_mm)
            d_row.append(d_val)
            all_depths.append(d_val)
            if 0.14 <= fx <= 0.86 and 0.14 <= fz <= 0.86:
                inner_depths.append(d_val)
        depth_grid.append(d_row)
        cutout_grid.append(c_row)

    glazed_grid = _detect_glazed_grid(cutout_grid)
    non_zero = sorted(v for v in all_depths if v > 0.25)
    p90 = _percentile(sorted(all_depths), 90.0)
    p98 = _percentile(sorted(all_depths), 98.0)
    max_relief = round(min(d_mm * 0.70, p98), 2)
    mean_groove = round(sum(non_zero) / float(len(non_zero)), 2) if non_zero else 0.0

    if max_relief < 0.8:
        depth_class = "flat"
    elif max_relief < 3.0:
        depth_class = "shallow_fluted"
    elif max_relief <= 5.5:
        depth_class = "medium_stepped"
    else:
        depth_class = "deep_carved"

    # Choose horizontal scanline row(s) that hit carved interior best (for boy_kapak try 25% and 70% too)
    candidate_rows = [int(nz * 0.50)]
    if "boy" in variation_type.lower() or "full" in variation_type.lower():
        candidate_rows = [int(nz * 0.25), int(nz * 0.72), int(nz * 0.50)]
    best_h_stats = {"step_count": 0, "valley_count": 0, "ridge_tiers": 0}
    best_profile_seq = {"groove_valleys": 0, "raised_beads": 0, "outer_stile_pct": 14.0, "center_panel_type": "recessed_flat_center_panel", "profile_topology_str": ""}
    for r_idx in candidate_rows:
        r_idx = max(0, min(nz - 1, r_idx))
        prof = [0.0 if v is None else v for v in depth_grid[r_idx]]
        st = _count_profile_ridges_and_valleys(prof)
        if (st["step_count"], st["valley_count"]) >= (best_h_stats["step_count"], best_h_stats["valley_count"]):
            best_h_stats = st
            best_profile_seq = _extract_molding_cross_section(prof, half_width_mm=w_mm * 0.5)

    corner_shape = _detect_corner_silhouette(depth_grid) if not is_glazed else "rectangular_miter"

    # Vertical scanlines at 50%, 30%, 70% X
    best_v_stats = {"step_count": 0, "valley_count": 0, "ridge_tiers": 0}
    for fx_try in (0.50, 0.30, 0.70):
        c_idx = max(0, min(nx - 1, int(nx * fx_try)))
        v_prof = [0.0 if depth_grid[r][c_idx] is None else depth_grid[r][c_idx] for r in range(nz)]
        st = _count_profile_ridges_and_valleys(v_prof)
        if (st["step_count"], st["valley_count"]) > (best_v_stats["step_count"], best_v_stats["valley_count"]):
            best_v_stats = st

    # Tarama / vertical fluting detection across interior cols
    center_h_band = []
    r0, r1 = int(nz * 0.35), int(nz * 0.65)
    for ix in range(int(nx * 0.16), int(nx * 0.84)):
        vals = [depth_grid[r][ix] for r in range(r0, r1) if depth_grid[r][ix] is not None]
        center_h_band.append(sum(vals) / len(vals) if vals else 0.0)
    flute_valleys = _count_profile_ridges_and_valleys(center_h_band, step_thresh_mm=0.35)["valley_count"]
    has_vertical_fluting = flute_valleys >= 5

    # Horizontal grooves (panjur / yatay tarama)
    center_v_band = []
    c0, c1 = int(nx * 0.35), int(nx * 0.65)
    for iz in range(int(nz * 0.16), int(nz * 0.84)):
        vals = [depth_grid[iz][c] for c in range(c0, c1) if depth_grid[iz][c] is not None]
        center_v_band.append(sum(vals) / len(vals) if vals else 0.0)
    h_valleys = _count_profile_ridges_and_valleys(center_v_band, step_thresh_mm=0.35)["valley_count"]
    has_horizontal_grooves = h_valleys >= 5

    # Baroque / top-bottom ornament check: high roughness inside top/bottom border bands vs mid field
    def _band_hf_energy(z_lo: float, z_hi: float) -> float:
        diffs = []
        for iz in range(max(1, int(nz * z_lo)), min(nz - 1, int(nz * z_hi))):
            for ix in range(int(nx * 0.25), int(nx * 0.75) - 1):
                a_v = depth_grid[iz][ix]
                b_v = depth_grid[iz][ix + 1]
                if a_v is not None and b_v is not None:
                    diffs.append(abs(b_v - a_v))
        return (sum(diffs) / len(diffs)) if diffs else 0.0

    top_bot_hf = max(_band_hf_energy(0.10, 0.25), _band_hf_energy(0.75, 0.90))
    center_hf = _band_hf_energy(0.42, 0.58)
    has_scrollwork = (not has_vertical_fluting) and (not is_glazed) and (top_bot_hf > max(0.28, center_hf * 2.1))

    tiers = max(best_h_stats["ridge_tiers"], best_v_stats["ridge_tiers"])
    if max_relief < 0.8:
        tiers = 0
    elif tiers == 0 and max_relief >= 1.2:
        tiers = 1

    if has_vertical_fluting:
        best_profile_seq["center_panel_type"] = "vertically_fluted_tarama"
    elif has_horizontal_grooves:
        best_profile_seq["center_panel_type"] = "horizontally_slatted"

    return {
        "piece_code": piece_code,
        "variation_type": variation_type,
        "is_glazed": bool(is_glazed or glazed_grid["has_cutouts"]),
        "width_mm": round(w_mm, 1),
        "height_mm": round(h_mm, 1),
        "thickness_mm": round(d_mm, 1),
        "max_relief_depth_mm": max_relief,
        "mean_groove_depth_mm": mean_groove,
        "p90_relief_depth_mm": round(p90, 2),
        "depth_class": depth_class,
        "estimated_frame_tiers": int(tiers),
        "groove_valleys": int(best_profile_seq.get("groove_valleys", 0)),
        "raised_beads": int(best_profile_seq.get("raised_beads", 0)),
        "outer_stile_pct": float(best_profile_seq.get("outer_stile_pct", 14.0)),
        "corner_shape": corner_shape,
        "center_panel_type": str(best_profile_seq.get("center_panel_type", "recessed_flat_center_panel")),
        "profile_topology_str": str(best_profile_seq.get("profile_topology_str", "")),
        "horizontal_ridge_count": int(best_h_stats["step_count"]),
        "vertical_ridge_count": int(best_v_stats["step_count"]),
        "has_vertical_fluting": bool(has_vertical_fluting),
        "flute_count": int(flute_valleys) if has_vertical_fluting else 0,
        "has_horizontal_grooves": bool(has_horizontal_grooves),
        "has_scrollwork_ornament": bool(has_scrollwork),
        "glazed_grid": glazed_grid,
        "target_color_hex": str(target_hex or "").strip(),
        "target_color_lab": [color_info["L"], color_info["a"], color_info["b"]],
        "color_info": color_info,
    }


def summarize_series_geometry(records: list[dict[str, Any]], meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Summarize piece measurements into concise geometric facts & cache keys."""
    meta = meta or {}
    if not records:
        color_hex = str(meta.get("color_hex") or "#D8DCE0")
        cinfo = classify_color_lab(hex_to_lab(color_hex), hex_str=color_hex)
        return {
            "piece_count": 0,
            "pieces": {},
            "max_relief_depth_mm": 3.5,
            "depth_class": "medium_stepped",
            "dominant_frame_tiers": 2,
            "has_vertical_fluting": False,
            "flute_count": 0,
            "has_horizontal_grooves": False,
            "has_scrollwork_ornament": False,
            "glazed_pane_summary": "",
            "target_color_hex": color_hex,
            "color_info": cinfo,
            "cache_key": f"{cinfo['cache_l_bucket']}|{cinfo['cache_c_bucket']}|medium_stepped",
            "geometry_facts_en": "Keep exact cabinet door geometry shown in Page 1.",
        }

    pieces_map: dict[str, Any] = {}
    max_relief = 0.0
    tiers_list: list[int] = []
    has_fluting = False
    max_flutes = 0
    has_h_grooves = False
    has_scroll = False
    glazed_desc = ""

    for rec in records:
        vtype = str(rec.get("variation_type") or "standart")
        pieces_map[vtype] = rec
        max_relief = max(max_relief, float(rec.get("max_relief_depth_mm") or 0.0))
        if rec.get("estimated_frame_tiers"):
            tiers_list.append(int(rec["estimated_frame_tiers"]))
        if rec.get("has_vertical_fluting"):
            has_fluting = True
            max_flutes = max(max_flutes, int(rec.get("flute_count") or 0))
        if rec.get("has_horizontal_grooves"):
            has_h_grooves = True
        if rec.get("has_scrollwork_ornament"):
            has_scroll = True
        gg = rec.get("glazed_grid") or {}
        if rec.get("is_glazed") and gg.get("pane_count"):
            glazed_desc = f"{gg.get('pane_rows', 1)}x{gg.get('pane_cols', 1)} ({gg.get('pane_count')} panes)"

    if max_relief < 0.8:
        depth_class = "flat"
    elif max_relief < 3.0:
        depth_class = "shallow_fluted"
    elif max_relief <= 5.5:
        depth_class = "medium_stepped"
    else:
        depth_class = "deep_carved"

    dom_tiers = max(tiers_list) if tiers_list else (1 if max_relief >= 0.8 else 0)
    target_hex = str(meta.get("color_hex") or records[0].get("target_color_hex") or "#D8DCE0")
    first_cinfo = records[0].get("color_info") or classify_color_lab(hex_to_lab(target_hex), hex_str=target_hex)
    if "is_light_color" not in first_cinfo:
        first_cinfo = {**first_cinfo, "is_light_color": is_light_color(target_hex)}

    finishes = meta.get("finishes") if isinstance(meta.get("finishes"), dict) else {}
    finish_key = "soft_touch"
    if finishes.get("parlak"):
        finish_key = "parlak"
    elif finishes.get("hareli"):
        finish_key = "hareli"

    facts_parts = [
        f"Measured CNC relief depth: {max_relief:.1f} mm ({depth_class}).",
    ]
    # Pick primary solid door record for exact cross-section molding blueprint
    primary_rec = (
        pieces_map.get("kapak")
        or pieces_map.get("standart_kapak")
        or pieces_map.get("boy_kapak")
        or (records[0] if records else {})
    )
    g_valleys = int(primary_rec.get("groove_valleys") or 0)
    r_beads = int(primary_rec.get("raised_beads") or 0)
    corner_shp = str(primary_rec.get("corner_shape") or "rectangular_miter")
    center_tp = str(primary_rec.get("center_panel_type") or "")
    topo_str = str(primary_rec.get("profile_topology_str") or "").strip()

    if dom_tiers > 0:
        facts_parts.append(f"Concentric stepped frame tiers/ridges: EXACTLY {dom_tiers} stepped tiers -- do not simplify to {max(1, dom_tiers - 1)} or add extra steps.")
    if g_valleys >= 2 or r_beads >= 1:
        facts_parts.append(
            f"MULTI-STEPPED PROFILE LOCK: Contains {g_valleys} recessed perimeter grooves separated by {r_beads} PROUD RAISED INTERMEDIATE BEAD RIDGE(S) -- EVERY groove and raised bead lip MUST appear cleanly in EVERY door (NEVER collapse into a single Shaker groove!)."
        )
    if topo_str:
        facts_parts.append(f"Outer-to-center cross-section blueprint: [{topo_str}].")
    if corner_shp and corner_shp != "rectangular_miter":
        facts_parts.append(f"Inner corner profile shape: {corner_shp} -- preserve exact corner contour.")
    if has_fluting:
        facts_parts.append(f"Vertical fluting (tarama) grooves present (~{max_flutes} vertical channels) -- keep crisp parallel spacing.")
    if has_h_grooves:
        facts_parts.append("Horizontal slat/louvered grooves present -- keep uniform horizontal alignment.")
    if has_scroll:
        facts_parts.append("Top/bottom ornate scrollwork relief present -- preserve exact filigree silhouette.")
    if glazed_desc:
        facts_parts.append(f"Glazed door muntin layout measured from 3D STL: {glazed_desc} with transparent backing.")
    facts_parts.append(
        f"Exact lacquer CIELAB target: HEX {target_hex} (L*={first_cinfo['L']:.1f}, a*={first_cinfo['a']:.1f}, b*={first_cinfo['b']:.1f})."
    )

    return {
        "piece_count": len(records),
        "pieces": pieces_map,
        "max_relief_depth_mm": round(max_relief, 2),
        "depth_class": depth_class,
        "dominant_frame_tiers": int(dom_tiers),
        "groove_valleys": g_valleys,
        "raised_beads": r_beads,
        "corner_shape": corner_shp,
        "center_panel_type": center_tp,
        "profile_topology_str": topo_str,
        "has_vertical_fluting": bool(has_fluting),
        "flute_count": int(max_flutes),
        "has_horizontal_grooves": bool(has_h_grooves),
        "has_scrollwork_ornament": bool(has_scroll),
        "glazed_pane_summary": glazed_desc,
        "target_color_hex": target_hex,
        "is_light_color": bool(first_cinfo.get("is_light_color")),
        "color_info": first_cinfo,
        "cache_key": f"std|{first_cinfo['cache_l_bucket']}|{first_cinfo['cache_c_bucket']}|{finish_key}|{depth_class}",
        "geometry_facts_en": " ".join(facts_parts),
    }


def save_mesh_analysis(summary: dict[str, Any], out_dir: Path | str) -> Path:
    p = Path(out_dir) / "mesh_analysis.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def load_mesh_analysis(out_dir: Path | str) -> dict[str, Any]:
    p = Path(out_dir) / "mesh_analysis.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
