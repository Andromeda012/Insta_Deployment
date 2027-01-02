#!/usr/bin/env python3
"""Global Kapak Katalog Fabrikası — Blender Headless 3D Stüdyo & ControlNet Harita Üreticisi.

Kullanım:
  blender --background --python scripts/blender_render.py -- --series-json <series_resolved.json> --out-dir <output_dir>

Ürettiği dosyalar:
  - studio_doors.png   : 4 kapaklı (sol Boy Kapak, sağ üstten alta Camlı, Çekmece, Standart) beyaz fon teknik render
  - layout_coords.json : Her kapağın piksel / yüzde konumları (build_catalog.py çizgi etiketleri için)
  - depth_map.png      : Seçili mutfak şablonu perspektif/maskesine hizalı ControlNet Z-Depth haritası
  - canny_map.png      : Seçili mutfak şablonuna hizalı Freestyle/Canny kenar haritası
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
from collections import deque
from pathlib import Path

import bmesh
import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from mesh_analyzer import (
        analyze_blender_object_relief,
        compute_relative_luminance,
        is_light_color,
        save_mesh_analysis,
        summarize_series_geometry,
    )
except Exception:
    analyze_blender_object_relief = None
    save_mesh_analysis = None
    summarize_series_geometry = None
    compute_relative_luminance = None
    is_light_color = None

from config import (
    ASSETS_DIR,
    CONTROL_MAP_SETTINGS,
    DOOR_SPECS,
    DRAWER_DOOR_FAMILY,
    LIGHT_COLOR_CONFIG,
    STUDIO_RENDER_SETTINGS,
    VARIATION_SPECS,
    VERTICAL_DOOR_FAMILY,
)


def parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []
    parser = argparse.ArgumentParser(description="Blender Headless Katalog 3D Render Aracı")
    parser.add_argument("--series-json", required=True, help="Çözümlenmiş seri metadata JSON yolu")
    parser.add_argument("--out-dir", required=True, help="Çıktı klasörü")
    parser.add_argument("--samples", type=int, default=STUDIO_RENDER_SETTINGS["samples"])
    parser.add_argument("--width", type=int, default=STUDIO_RENDER_SETTINGS["width"])
    parser.add_argument("--height", type=int, default=STUDIO_RENDER_SETTINGS["height"])
    parser.add_argument("--max-px", type=int, default=STUDIO_RENDER_SETTINGS.get("piece_max_px", 2400))
    parser.add_argument("--lens-mm", type=float, default=STUDIO_RENDER_SETTINGS.get("camera_lens_mm", 135.0))
    parser.add_argument("--only-doors-rgba", action="store_true", help="Yalnızca kitchen_doors_rgba.png üret (Depth/Canny atla)")
    parser.add_argument("--skip-kitchen-maps", action="store_true", help="Mutfak ön-giydirme ve haritaları atla (yalnızca stüdyo parça renderları üret)")
    parser.add_argument("--tuning-json", default=None, help="Claude AI ışık/materyal optimizasyon JSON dosyası")
    parser.add_argument("--probe-only", action="store_true", help="Hızlı kalibrasyon probe geçişi: yalnızca stüdyo parça PNG'leri + 3B derinlik analizi")
    return parser.parse_args(argv)


def srgb_channel_to_linear(c: float) -> float:
    """IEC 61966-2-1 sRGB [0..1] kanal değerini doğrusal (Linear) RGB uzayına çevirir."""
    c_clamped = max(0.0, min(1.0, float(c)))
    return c_clamped / 12.92 if c_clamped <= 0.04045 else ((c_clamped + 0.055) / 1.055) ** 2.4


def srgb_hex_to_linear_rgb(hex_str: str) -> tuple[float, float, float, float]:
    """ERP sRGB Hex renk kodunu Principled BSDF Base Color için Linear RGBA değerine dönüştürür."""
    clean = str(hex_str or "#D8DCE0").strip().lstrip("#")
    if len(clean) == 3:
        clean = "".join(ch * 2 for ch in clean)
    if len(clean) != 6:
        clean = "D8DCE0"
    try:
        r_srgb = int(clean[0:2], 16) / 255.0
        g_srgb = int(clean[2:4], 16) / 255.0
        b_srgb = int(clean[4:6], 16) / 255.0
    except ValueError:
        r_srgb, g_srgb, b_srgb = 0.847, 0.863, 0.878
    return (
        srgb_channel_to_linear(r_srgb),
        srgb_channel_to_linear(g_srgb),
        srgb_channel_to_linear(b_srgb),
        1.0,
    )


def hex_to_linear_rgba(hex_str: str) -> tuple[float, float, float, float]:
    """Geriye dönük uyumlu sRGB Hex -> Linear RGBA sarmalayıcısı."""
    return srgb_hex_to_linear_rgb(hex_str)


def _is_light_color_hex(hex_str: str) -> bool:
    """Açık/pastel tonları algılar; mevcut koyu/orta modellerde False döner."""
    if is_light_color is not None:
        return bool(is_light_color(hex_str))
    r, g, b, _ = srgb_hex_to_linear_rgb(hex_str)
    rel_lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if rel_lum >= float(LIGHT_COLOR_CONFIG.get("relative_luminance_threshold", 0.52)):
        return True
    # BT.709 CIE a/b yaklaşık kroma kontrolü (pastel vizon / açık soft gri vb.)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = rel_lum
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883
    eps = 216.0 / 24389.0
    kap = 24389.0 / 27.0
    fx = x ** (1.0 / 3.0) if x > eps else (kap * x + 16.0) / 116.0
    fy = y ** (1.0 / 3.0) if y > eps else (kap * y + 16.0) / 116.0
    fz = z ** (1.0 / 3.0) if z > eps else (kap * z + 16.0) / 116.0
    chroma = math.hypot(500.0 * (fx - fy), 200.0 * (fy - fz))
    return bool(
        rel_lum >= float(LIGHT_COLOR_CONFIG.get("pastel_relative_luminance_threshold", 0.33))
        and chroma <= float(LIGHT_COLOR_CONFIG.get("pastel_max_chroma", 15.0))
    )


def neutral_studio_light_linear_rgb(kelvin: float = 6500.0) -> tuple[float, float, float]:
    """1. sayfa stüdyo ışığını 5500K-6500K nötr beyaz gün ışığı aralığında sabit Linear RGB olarak döndürür.

    sRGB/Standard görüntülemede D65 beyaz noktası 6500K=(1.0, 1.0, 1.0) olup açık krem/aytaşı tonları sarartmaz.
    """
    k = max(5500.0, min(6500.0, float(kelvin or 6500.0)))
    # D65 (6500K) tam nötr beyaz (1,1,1); 5500K..6500K arasında yalnızca çok hafif nötr normalizasyon (sararma önlenir)
    if k >= 6350.0:
        return (1.0, 1.0, 1.0)
    t = (k - 5500.0) / 1000.0  # 0.0 (5500K) .. 1.0 (6500K)
    r_s = 1.0
    g_s = 0.985 + 0.015 * t
    b_s = 0.968 + 0.032 * t
    return (
        srgb_channel_to_linear(r_s),
        srgb_channel_to_linear(g_s),
        srgb_channel_to_linear(b_s),
    )


def reset_scene(scene_name: str = "Scene") -> bpy.types.Scene:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = scene_name
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    return scene


def configure_render_engine(scene: bpy.types.Scene, samples: int = 512, prefer_cycles: bool = True) -> None:
    if prefer_cycles:
        try:
            scene.render.engine = "CYCLES"
            prefs = bpy.context.preferences.addons.get("cycles")
            used_gpu = False
            if prefs and hasattr(prefs, "preferences"):
                cp = prefs.preferences
                for backend in ("OPTIX", "CUDA"):
                    try:
                        cp.compute_device_type = backend
                        cp.get_devices()
                        gpu_devs = [d for d in cp.devices if d.type == backend]
                        if gpu_devs:
                            for d in cp.devices:
                                d.use = d.type == backend
                            scene.cycles.device = "GPU"
                            used_gpu = True
                            print(f"[Blender] Cycles GPU aktif: {backend} ({len(gpu_devs)} cihaz)")
                            break
                    except Exception:
                        continue
            if not used_gpu:
                scene.cycles.device = "CPU"
                print("[Blender] GPU bulunamadı, Cycles CPU modunda çalışıyor.")

            scene.cycles.samples = max(16, int(samples))
            scene.cycles.use_adaptive_sampling = True
            if hasattr(scene.cycles, "adaptive_threshold"):
                scene.cycles.adaptive_threshold = 0.008
            scene.cycles.use_denoising = True
            if hasattr(scene.cycles, "denoiser"):
                scene.cycles.denoiser = "OPENIMAGEDENOISE"
            if hasattr(scene.cycles, "denoising_input_passes"):
                scene.cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"
            if hasattr(scene.cycles, "denoising_prefilter"):
                scene.cycles.denoising_prefilter = "ACCURATE"
            # Yumuşak beyaz ışık çadırı + cam içi duvarlarda doğal sekme ışığı için yüksek diffuse bounce
            for attr, val in (
                ("max_bounces", 10),
                ("diffuse_bounces", 8),
                ("glossy_bounces", 4),
                ("transmission_bounces", 6),
                ("transparent_max_bounces", 8),
                ("sample_clamp_direct", 10.0),
                ("sample_clamp_indirect", 5.0),
            ):
                if hasattr(scene.cycles, attr):
                    setattr(scene.cycles, attr, val)
            return
        except Exception as exc:
            print(f"[Blender] Cycles başlatılamadı ({exc}), EEVEE deneniyor.")

    if (4, 2, 0) <= bpy.app.version < (5, 0, 0):
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    else:
        scene.render.engine = "BLENDER_EEVEE"


def ensure_node_tree(datablock) -> bpy.types.NodeTree:
    """Blender 3.x/4.x/5.x uyumlu node_tree erişimi (Blender 5.0+ use_nodes uyarısını önler)."""
    if bpy.app.version < (5, 0, 0) and hasattr(datablock, "use_nodes"):
        datablock.use_nodes = True
    elif getattr(datablock, "node_tree", None) is None and hasattr(datablock, "use_nodes"):
        datablock.use_nodes = True
    return datablock.node_tree


def render_still_safe(scene: bpy.types.Scene) -> None:
    """Cycles GPU kernel hatası olursa otomatik CPU fallback ile render tamamlar."""
    try:
        bpy.ops.render.render(write_still=True)
    except RuntimeError as exc:
        if scene.render.engine == "CYCLES" and scene.cycles.device == "GPU":
            print(f"[Blender] GPU render hatası ({exc}), otomatik CPU moduna geçiliyor...")
            scene.cycles.device = "CPU"
            bpy.ops.render.render(write_still=True)
        else:
            raise


def set_bsdf_input(bsdf: bpy.types.Node, names: tuple[str, ...], value) -> None:
    for name in names:
        if name in bsdf.inputs:
            bsdf.inputs[name].default_value = value
            return


def import_3d_model(filepath: str, base_name: str) -> bpy.types.Object:
    """STL, GLB/GLTF, OBJ, FBX veya PLY dosyasını Blender sürümünden bağımsız olarak içe alır ve tek mesh'te birleştirir."""
    before = set(bpy.data.objects)
    ext = Path(filepath).suffix.lower()
    if ext == ".stl":
        if hasattr(bpy.ops.wm, "stl_import"):
            bpy.ops.wm.stl_import(filepath=filepath)
        else:
            bpy.ops.import_mesh.stl(filepath=filepath)
    elif ext in {".glb", ".gltf"}:
        bpy.ops.import_scene.gltf(filepath=filepath)
    elif ext == ".obj":
        if hasattr(bpy.ops.wm, "obj_import"):
            bpy.ops.wm.obj_import(filepath=filepath)
        else:
            bpy.ops.import_scene.obj(filepath=filepath)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=filepath)
    elif ext == ".ply":
        if hasattr(bpy.ops.wm, "ply_import"):
            bpy.ops.wm.ply_import(filepath=filepath)
        else:
            bpy.ops.import_mesh.ply(filepath=filepath)
    else:
        raise ValueError(
            f"Desteklenmeyen 3D format: {ext}. Lütfen .stl, .glb, .obj veya .fbx kullanın."
        )

    imported_meshes = [o for o in set(bpy.data.objects) - before if o.type == "MESH"]
    if not imported_meshes:
        raise RuntimeError(f"İçe aktarılan dosyada 3D mesh bulunamadı: {filepath}")

    bpy.ops.object.select_all(action="DESELECT")
    for o in imported_meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = imported_meshes[0]
    try:
        bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    except Exception:
        pass
    if len(imported_meshes) > 1:
        bpy.ops.object.join()

    obj = bpy.context.view_layer.objects.active
    obj.name = base_name
    # Gereksiz Empty/Light/Camera GLB yan objelerini temizle
    for extra in set(bpy.data.objects) - before - {obj}:
        bpy.data.objects.remove(extra, do_unlink=True)
    return obj


def world_bounds(obj: bpy.types.Object) -> tuple[Vector, Vector]:
    bpy.context.view_layer.update()
    pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs = [p.x for p in pts]
    ys = [p.y for p in pts]
    zs = [p.z for p in pts]
    return Vector((min(xs), min(ys), min(zs))), Vector((max(xs), max(ys), max(zs)))


def local_bounds(obj: bpy.types.Object) -> tuple[Vector, Vector]:
    """Objeye ait mesh köşe sınırlarını dünya konumundan (location) bağımsız olarak yerel uzayda hesaplar."""
    verts = obj.data.vertices
    if not verts:
        return Vector((0.0, 0.0, 0.0)), Vector((0.0, 0.0, 0.0))
    xs = [v.co.x for v in verts]
    ys = [v.co.y for v in verts]
    zs = [v.co.z for v in verts]
    return Vector((min(xs), min(ys), min(zs))), Vector((max(xs), max(ys), max(zs)))


def apply_piece_manual_transform(obj: bpy.types.Object, tf: dict | None) -> None:
    """Kullanıcının arayüzden verdiği opsiyonel 90° döndürme / ön-arka çevirme ayarlarını uygular."""
    if not isinstance(tf, dict):
        return
    rot_deg = int(tf.get("rotate_deg") or 0) % 360
    flip_front = bool(tf.get("flip_front"))
    if rot_deg:
        obj.rotation_euler = (0.0, math.radians(float(rot_deg)), 0.0)
        apply_transforms(obj, rotation=True)
    if flip_front:
        obj.rotation_euler = (0.0, 0.0, math.radians(180.0))
        apply_transforms(obj, rotation=True)
    if rot_deg or flip_front:
        bmin, bmax = world_bounds(obj)
        obj.location.x -= (bmin.x + bmax.x) * 0.5
        obj.location.y -= bmax.y
        obj.location.z -= bmin.z
        apply_transforms(obj, location=True, rotation=False, scale=False)


def mesh_has_hollow_center(obj: bpy.types.Object) -> bool:
    """Yüklenen camlı kapağın iç penceresi zaten açık mı (kayıt çıtalı 4/6/8 cam dahil) alan oranıyla kontrol eder."""
    bmin, bmax = local_bounds(obj)
    cx = (bmin.x + bmax.x) * 0.5
    cz = (bmin.z + bmax.z) * 0.5
    w = max(1e-6, bmax.x - bmin.x)
    h = max(1e-6, bmax.z - bmin.z)
    # Orta %58 x %62 bölgede ön bakan yüzey alanını topla; açık camlı kapakta yalnızca ince kayıt çıtaları kalır (<%45 dolu)
    rx = w * 0.29
    rz = h * 0.31
    center_area = (2.0 * rx) * (2.0 * rz)
    solid_front_area = 0.0
    for poly in obj.data.polygons:
        if poly.normal.y < -0.5:
            c = poly.center
            if abs(c.x - cx) < rx and abs(c.z - cz) < rz:
                solid_front_area += float(poly.area)
    return solid_front_area < (center_area * 0.48)


def mesh_has_cad_recess_detail(obj: bpy.types.Object) -> bool:
    """Özel yüklenen camlı/kare camlı STL'nin içinde gerçek derin cam cebi/oyuğu var mı alan-ağırlıklı kontrol eder."""
    bmin, bmax = local_bounds(obj)
    w = max(1e-6, bmax.x - bmin.x)
    h = max(1e-6, bmax.z - bmin.z)
    cx = (bmin.x + bmax.x) * 0.5
    cz = (bmin.z + bmax.z) * 0.5
    front_y = float(bmin.y)
    flush_area = 0.0
    recessed_area = 0.0
    for poly in obj.data.polygons:
        if poly.normal.y >= -0.5:
            continue
        pc = poly.center
        if abs(pc.x - cx) < w * 0.30 and abs(pc.z - cz) < h * 0.32:
            if float(pc.y) >= front_y + 0.0020:
                recessed_area += float(poly.area)
            elif float(pc.y) <= front_y + 0.0012:
                flush_area += float(poly.area)
    center_area = (w * 0.60) * (h * 0.64)
    # Ön düzlemde geniş cam bölgeleri gerçekten açık/boş (ince kayıtlar < %42) ve geniş iç taban >= 2mm gerideyse derin cep kabul edilir
    return recessed_area > (w * h * 0.08) and flush_area < (center_area * 0.42) and recessed_area > (flush_area * 1.6)


def carve_cad_islands_hollow(
    door_obj: bpy.types.Object,
    target_w: float,
    target_h: float,
    target_d: float,
    variation_type: str = "camli",
    door_mat: bpy.types.Material | None = None,
    recessed_only: bool = False,
) -> tuple[bool, list[bpy.types.Object]]:
    """Düz V-kanallı veya derin cepli CAD camlı/kare camlı STL iç adalarını (1/4/6/8 kare)
    arka yüzle birlikte oyup içi boş çerçeve (mavi dolgusuz boşluklu sunum) haline getirir."""
    bmin, bmax = local_bounds(door_obj)
    front_y = float(bmin.y)

    bm = bmesh.new()
    bm.from_mesh(door_obj.data)
    bm.faces.ensure_lookup_table()

    if recessed_only:
        front_faces = {
            f
            for f in bm.faces
            if f.normal.y < -0.55 and float(f.calc_center_median().y) >= (front_y + 0.0016)
        }
    else:
        front_faces = {
            f
            for f in bm.faces
            if f.normal.y < -0.65 and abs(float(f.calc_center_median().y) - front_y) <= 0.00025
        }
    if not front_faces:
        bm.free()
        return False, []

    visited: set = set()
    valid_components: list[tuple[float, float, float, float, float]] = []
    door_area = max(1e-6, target_w * target_h)
    min_island_area = door_area * 0.015
    border_margin_x = max(0.020, target_w * 0.062)
    border_margin_z = max(0.020, target_h * 0.062)

    for seed in front_faces:
        if seed in visited:
            continue
        q = deque([seed])
        visited.add(seed)
        touches_border = False
        comp_area = 0.0
        min_x = float("inf")
        max_x = float("-inf")
        min_z = float("inf")
        max_z = float("-inf")
        while q:
            cf = q.popleft()
            comp_area += float(cf.calc_area())
            for v in cf.verts:
                vx = float(v.co.x)
                vz = float(v.co.z)
                if vx < min_x:
                    min_x = vx
                if vx > max_x:
                    max_x = vx
                if vz < min_z:
                    min_z = vz
                if vz > max_z:
                    max_z = vz
                if (
                    vx < (-target_w * 0.5 + border_margin_x)
                    or vx > (target_w * 0.5 - border_margin_x)
                    or vz < border_margin_z
                    or vz > (target_h - border_margin_z)
                ):
                    touches_border = True
            for e in cf.edges:
                for nf in e.link_faces:
                    if nf in front_faces and nf not in visited:
                        visited.add(nf)
                        q.append(nf)

        if touches_border or comp_area < min_island_area:
            continue
        iw = max(0.0, max_x - min_x)
        ih = max(0.0, max_z - min_z)
        if iw < target_w * 0.11 or ih < target_h * 0.09:
            continue
        aspect = max(iw / max(1e-6, ih), ih / max(1e-6, iw))
        if aspect > 4.0:
            continue
        # Çevresel ince oyma kanalı bileşenlerini dışla (pencere içi doluluk >= %45)
        fill_ratio = comp_area / max(1e-6, iw * ih)
        if fill_ratio < 0.45:
            continue
        valid_components.append((comp_area, min_x, max_x, min_z, max_z))

    if not valid_components:
        bm.free()
        return False, []

    valid_components.sort(key=lambda item: item[0], reverse=True)
    max_area = valid_components[0][0]
    vt = str(variation_type or "").lower()
    if vt in {"camli", "camli_kapak"} and max_area >= door_area * 0.14:
        valid_components = [valid_components[0]]
    else:
        valid_components = [c for c in valid_components if c[0] >= max_area * 0.38]

    carve_boxes: list[tuple[float, float, float, float]] = []
    inset = 0.0004
    for _, bx0, bx1, bz0, bz1 in valid_components:
        x0 = bx0 + inset
        x1 = bx1 - inset
        z0 = bz0 + inset
        z1 = bz1 - inset
        if (x1 - x0) < 0.015 or (z1 - z0) < 0.015:
            continue
        carve_boxes.append((x0, x1, z0, z1))
        for p_co, p_no in (
            (Vector((x0, 0.0, 0.0)), Vector((1.0, 0.0, 0.0))),
            (Vector((x1, 0.0, 0.0)), Vector((1.0, 0.0, 0.0))),
            (Vector((0.0, 0.0, z0)), Vector((0.0, 0.0, 1.0))),
            (Vector((0.0, 0.0, z1)), Vector((0.0, 0.0, 1.0))),
        ):
            geom = list(bm.verts) + list(bm.edges) + list(bm.faces)
            bmesh.ops.bisect_plane(bm, geom=geom, dist=1e-5, plane_co=p_co, plane_no=p_no, clear_inner=False, clear_outer=False)

    if not carve_boxes:
        bm.free()
        return False, []

    tol = 1e-4
    del_faces = []
    for f in bm.faces:
        c = f.calc_center_median()
        if any((x0 + tol) < c.x < (x1 - tol) and (z0 + tol) < c.z < (z1 - tol) for (x0, x1, z0, z1) in carve_boxes):
            del_faces.append(f)
    if del_faces:
        bmesh.ops.delete(bm, geom=del_faces, context="FACES")
    loose_edges = [e for e in bm.edges if not e.link_faces]
    if loose_edges:
        bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
    loose_verts = [v for v in bm.verts if not v.link_faces]
    if loose_verts:
        bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")

    bm.normal_update()
    bm.to_mesh(door_obj.data)
    bm.free()
    return True, []


def assign_glass_material_to_cad_islands(
    door_obj: bpy.types.Object,
    target_w: float,
    target_h: float,
    variation_type: str = "camli",
) -> bool:
    """Geriye dönük uyumluluk sarmalayıcısı: artık mavi cam atamak yerine adaları boşluklu oyar."""
    bmin, bmax = local_bounds(door_obj)
    target_d = max(0.012, float(bmax.y - bmin.y))
    mat = door_obj.data.materials[0] if door_obj.data.materials else None
    ok, _ = carve_cad_islands_hollow(
        door_obj, target_w, target_h, target_d, variation_type=variation_type, door_mat=mat, recessed_only=False
    )
    return ok


def insert_recessed_cad_glass_overlay(door_obj: bpy.types.Object, target_w: float, target_h: float, target_d: float) -> bpy.types.Object:
    """Gerçek CAD camlı/kare camlı STL geometrisini kesmeden, iç oyuk tabanının hemen önüne saten cam tabakası yerleştirir."""
    bmin, bmax = local_bounds(door_obj)
    cx = (bmin.x + bmax.x) * 0.5
    cz = (bmin.z + bmax.z) * 0.5
    inner_front_ys = [
        float(poly.center.y)
        for poly in door_obj.data.polygons
        if abs(poly.center.x - cx) < target_w * 0.24 and abs(poly.center.z - cz) < target_h * 0.28 and poly.normal.y < -0.5
    ]
    # En gerideki ön bakan taban Y düzlemini bul; cam paneli kanal içine 1.5mm güvenli boşlukla yerleştir
    floor_y = max(inner_front_ys) if inner_front_ys else (-target_d * 0.42)
    pane_y = min(-0.0020, floor_y - 0.0021)

    rail_x = min(target_w * 0.19, 0.078)
    rail_z = min(target_h * 0.15, 0.078)
    win_w = max(0.06, target_w - 2.0 * rail_x - 0.004)
    win_h = max(0.06, target_h - 2.0 * rail_z - 0.004)

    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, pane_y, target_h * 0.5))
    pane = bpy.context.active_object
    pane.name = f"GlassPane_{door_obj.name}"
    pane.scale = (win_w, 0.0012, win_h)
    apply_transforms(pane, scale=True)
    pane.visible_shadow = False
    pane.data.materials.append(build_glass_material())
    pane.parent = door_obj
    pane.matrix_parent_inverse = door_obj.matrix_world.inverted()
    return pane


def apply_transforms(obj: bpy.types.Object, location=False, rotation=True, scale=True) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=location, rotation=rotation, scale=scale)


def normalize_door_orientation(
    obj: bpy.types.Object,
    expect_wide_drawer: bool = False,
    skip_aspect_flip: bool = False,
) -> bpy.types.Object:
    """Kapak modelini otomatik döndürür: kalınlık Y ekseninde, ön oyma yüzü -Y'de, taban Z=0'da, merkez X=0'da."""
    apply_transforms(obj, location=False, rotation=True, scale=True)
    bmin, bmax = world_bounds(obj)
    dims = bmax - bmin
    axes = [(dims.x, 0), (dims.y, 1), (dims.z, 2)]
    thin_axis = min(axes, key=lambda t: t[0])[1]

    if thin_axis == 2:
        obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
        apply_transforms(obj, rotation=True)
    elif thin_axis == 0:
        obj.rotation_euler = (0.0, 0.0, math.radians(90.0))
        apply_transforms(obj, rotation=True)

    bmin, bmax = world_bounds(obj)
    dims = bmax - bmin
    # Dikey/yatay düzeltme (davlumbaz/aksesuar hariç istenen oran yönüne göre)
    if not skip_aspect_flip:
        if not expect_wide_drawer and dims.x > dims.z * 1.15:
            obj.rotation_euler = (0.0, math.radians(90.0), 0.0)
            apply_transforms(obj, rotation=True)
        elif expect_wide_drawer and dims.z > dims.x * 1.15:
            obj.rotation_euler = (0.0, math.radians(90.0), 0.0)
            apply_transforms(obj, rotation=True)

    # Hangi yüzey (-Y mi +Y mi) CNC oyma detayına sahip? Hem poligon yönelim karmaşıklığı hem iç derinlik noktalarını kontrol et.
    bmin, bmax = world_bounds(obj)
    dy = max(1e-6, bmax.y - bmin.y)
    ymid = (bmin.y + bmax.y) * 0.5
    mw3 = obj.matrix_world.to_3x3()
    neg_faces = 0
    pos_faces = 0
    for poly in obj.data.polygons:
        ny_world = float((mw3 @ poly.normal).normalized().y)
        if ny_world < -0.45:
            neg_faces += 1
        elif ny_world > 0.45:
            pos_faces += 1

    ys = np.array([(obj.matrix_world @ v.co).y for v in obj.data.vertices], dtype=np.float64)
    front_neg = 0
    front_pos = 0
    if ys.size > 0:
        interior_mask = (ys > bmin.y + dy * 0.008) & (ys < bmax.y - dy * 0.008)
        front_neg = int(np.sum(interior_mask & (ys <= ymid)))
        front_pos = int(np.sum(interior_mask & (ys > ymid)))

    if pos_faces > neg_faces * 1.20 or (abs(pos_faces - neg_faces) <= max(2, int(min(pos_faces, neg_faces) * 0.20)) and front_pos > front_neg * 1.15):
        obj.rotation_euler = (0.0, 0.0, math.radians(180.0))
        apply_transforms(obj, rotation=True)

    # Köşe orijinini hizala: X merkezi = 0, Y arka yüzeyi = 0 (oymalı ön yüzeyi -dy..0), Z tabanı = 0
    bmin, bmax = world_bounds(obj)
    cx = (bmin.x + bmax.x) * 0.5
    obj.location.x -= cx
    obj.location.y -= bmax.y
    obj.location.z -= bmin.z
    apply_transforms(obj, location=True, rotation=False, scale=False)
    return obj


def _remap_1d_preserve_borders(val: float, v_min: float, v_max: float, target_len: float, border_ratio: float = 0.22) -> float:
    """9-Slice doğrusal yeniden haritalama: Dış çerçeve genişliğini bozmadan orta göbeği ölçekler."""
    orig_len = max(1e-6, v_max - v_min)
    margin = min(orig_len * border_ratio, target_len * 0.38)
    ratio_scale = margin / max(1e-6, orig_len * border_ratio)
    new_margin = (orig_len * border_ratio) * ratio_scale

    inner_orig_min = v_min + orig_len * border_ratio
    inner_orig_max = v_max - orig_len * border_ratio
    inner_orig_span = max(1e-6, inner_orig_max - inner_orig_min)
    inner_target_span = max(1e-5, target_len - 2.0 * new_margin)

    out_min = -target_len * 0.5
    if val <= inner_orig_min:
        t = (val - v_min) / max(1e-6, orig_len * border_ratio)
        return out_min + t * new_margin
    if val >= inner_orig_max:
        t = (val - inner_orig_max) / max(1e-6, orig_len * border_ratio)
        return (out_min + target_len - new_margin) + t * new_margin
    t = (val - inner_orig_min) / inner_orig_span
    return (out_min + new_margin) + t * inner_target_span


def set_smooth_sharp(obj: bpy.types.Object, angle_deg: float = 28.0) -> None:
    """Düz kapak yüzlerinde üçgen gölge izi bırakmadan yalnız kavisli CNC yaylarını yumuşatır; geometriyi silmez/bozmaz."""
    if obj.type != "MESH" or not obj.data or len(obj.data.polygons) == 0:
        return

    for mname in ("EdgeSplit_Catalog", "CatalogBevel", "CatalogWeightedNormal"):
        if mname in obj.modifiers:
            obj.modifiers.remove(obj.modifiers[mname])

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    min_curve_rad = math.radians(0.8)
    max_curve_rad = math.radians(float(angle_deg))
    curved_edges = set()

    for e in bm.edges:
        if len(e.link_faces) == 2:
            ang = e.calc_face_angle(0.0)
            if min_curve_rad < ang < max_curve_rad:
                e.smooth = True
                curved_edges.add(e)
            else:
                e.smooth = False
        else:
            e.smooth = False

    bm.normal_update()
    for f in bm.faces:
        n = f.normal
        if abs(n.y) >= 0.994 or abs(n.x) >= 0.994 or abs(n.z) >= 0.994:
            f.smooth = False
        else:
            f.smooth = any(e in curved_edges for e in f.edges)

    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def build_glass_material(name: str = "Glazed_Door_Glass", flush_tint: bool = False) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    nt = ensure_node_tree(mat)
    nodes = nt.nodes
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    if flush_tint:
        # Düz ön düzlemde doğrudan stüdyo ışığını kıran parlak-saten mavi-gri mimari cam (Camlı Kapak ile uyumlu ton)
        set_bsdf_input(bsdf, ("Base Color",), (0.37, 0.52, 0.63, 1.0))
        set_bsdf_input(bsdf, ("Metallic",), 0.05)
        set_bsdf_input(bsdf, ("Roughness",), 0.26)
        set_bsdf_input(bsdf, ("Specular IOR Level", "Specular"), 0.34)
        set_bsdf_input(bsdf, ("Coat Weight", "Clearcoat"), 0.24)
        set_bsdf_input(bsdf, ("Coat Roughness", "Clearcoat Roughness"), 0.08)
    else:
        # Oyuk içindeki cam panel: derinlik gölgesi ile doğal saten mavi-gri yansıma
        set_bsdf_input(bsdf, ("Base Color",), (0.52, 0.67, 0.77, 1.0))
        set_bsdf_input(bsdf, ("Metallic",), 0.16)
        set_bsdf_input(bsdf, ("Roughness",), 0.14)
        set_bsdf_input(bsdf, ("Coat Weight", "Clearcoat"), 0.70)
        set_bsdf_input(bsdf, ("Coat Roughness", "Clearcoat Roughness"), 0.04)
    set_bsdf_input(bsdf, ("IOR",), 1.45)
    set_bsdf_input(bsdf, ("Transmission Weight", "Transmission"), 0.0)
    set_bsdf_input(bsdf, ("Alpha",), 1.0)
    if hasattr(mat, "shadow_method"):
        mat.shadow_method = "NONE"
    # Cycles gölge ışınlarını camdan tamamen geçir (Shadow Mode: None eşleniği)
    out_node = next((n for n in nodes if n.type == "OUTPUT_MATERIAL"), None)
    if out_node is not None and bsdf.outputs.get("BSDF") is not None:
        lp = nodes.new("ShaderNodeLightPath")
        transp = nodes.new("ShaderNodeBsdfTransparent")
        mix_sh = nodes.new("ShaderNodeMixShader")
        links = nt.links
        links.new(lp.outputs["Is Shadow Ray"], mix_sh.inputs["Fac"])
        links.new(bsdf.outputs["BSDF"], mix_sh.inputs[1])
        links.new(transp.outputs["BSDF"], mix_sh.inputs[2])
        links.new(mix_sh.outputs["Shader"], out_node.inputs["Surface"])
    return mat


def _build_mullion_grid(
    door_obj: bpy.types.Object,
    win_w: float,
    win_h: float,
    target_h: float,
    target_d: float,
    variation_type: str,
    door_mat: bpy.types.Material | None,
) -> list[bpy.types.Object]:
    """Tek ana kapaktan türetilen 4/6/8 kare cam modelleri için iç kayıt çıtaları oluşturur."""
    rows_map = {"4karecam": 2, "6karecam": 3, "8karecam": 4}
    rows = rows_map.get(str(variation_type or "").lower(), 0)
    if rows <= 1:
        return []
    cols = 2
    bar_w = min(0.015, max(0.009, win_w * 0.045))
    bar_d = max(0.008, target_d * 0.72)
    z0 = target_h * 0.5 - win_h * 0.5
    mullions: list[bpy.types.Object] = []

    def add_bar(name_suffix: str, loc: tuple[float, float, float], scale: tuple[float, float, float]):
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
        bar = bpy.context.active_object
        bar.name = f"Mullion_{door_obj.name}_{name_suffix}"
        bar.scale = scale
        apply_transforms(bar, scale=True)
        if door_mat is not None:
            bar.data.materials.append(door_mat)
        bar.parent = door_obj
        bar.matrix_parent_inverse = door_obj.matrix_world.inverted()
        mullions.append(bar)

    for c_idx in range(1, cols):
        bx = -win_w * 0.5 + win_w * (c_idx / cols)
        add_bar(f"V{c_idx}", (bx, -target_d * 0.5, target_h * 0.5), (bar_w, bar_d, win_h + 0.002))
    # Yatay kayıtları ön yüz ve arka yüzde Z-fighting olmaması için derinlikten %12 incelt
    h_bar_d = max(0.006, bar_d * 0.88)
    for r_idx in range(1, rows):
        bz = z0 + win_h * (r_idx / rows)
        add_bar(f"H{r_idx}", (0.0, -target_d * 0.5, bz), (win_w + 0.002, h_bar_d, bar_w))
    return mullions


def cut_glass_window_and_insert_pane(
    door_obj: bpy.types.Object,
    target_w: float,
    target_h: float,
    target_d: float,
    variation_type: str = "camli",
    door_mat: bpy.types.Material | None = None,
    insert_pane: bool = False,
) -> list[bpy.types.Object]:
    """Camlı kapak için iç göbeği 4 düzlem bmesh kesimiyle CNC serenini hiç bozmadan oyar."""
    rail_x = min(target_w * 0.21, 0.082)
    rail_z = min(target_h * 0.16, 0.082)
    win_w = max(0.08, target_w - 2.0 * rail_x)
    win_h = max(0.08, target_h - 2.0 * rail_z)

    hx = win_w * 0.5
    z0 = (target_h - win_h) * 0.5
    z1 = (target_h + win_h) * 0.5

    bm = bmesh.new()
    bm.from_mesh(door_obj.data)
    planes = [
        (Vector((-hx, 0.0, 0.0)), Vector((1.0, 0.0, 0.0))),
        (Vector((hx, 0.0, 0.0)), Vector((1.0, 0.0, 0.0))),
        (Vector((0.0, 0.0, z0)), Vector((0.0, 0.0, 1.0))),
        (Vector((0.0, 0.0, z1)), Vector((0.0, 0.0, 1.0))),
    ]
    for p_co, p_no in planes:
        geom = list(bm.verts) + list(bm.edges) + list(bm.faces)
        bmesh.ops.bisect_plane(bm, geom=geom, dist=1e-5, plane_co=p_co, plane_no=p_no, clear_inner=False, clear_outer=False)

    tol = 1e-4
    del_faces = []
    for f in bm.faces:
        c = f.calc_center_median()
        if (-hx + tol) < c.x < (hx - tol) and (z0 + tol) < c.z < (z1 - tol):
            del_faces.append(f)
    if del_faces:
        bmesh.ops.delete(bm, geom=del_faces, context="FACES")
    loose_verts = [v for v in bm.verts if not v.link_faces]
    if loose_verts:
        bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")

    bm.normal_update()
    bm.to_mesh(door_obj.data)
    bm.free()

    created: list[bpy.types.Object] = []

    if insert_pane:
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, -target_d * 0.42 - 0.0015, target_h * 0.5))
        pane = bpy.context.active_object
        pane.name = f"GlassPane_{door_obj.name}"
        pane.scale = (max(0.04, win_w - 0.003), 0.0024, max(0.04, win_h - 0.003))
        apply_transforms(pane, scale=True)
        pane.visible_shadow = False
        pane.data.materials.append(build_glass_material())
        pane.parent = door_obj
        pane.matrix_parent_inverse = door_obj.matrix_world.inverted()
        created.append(pane)

    created.extend(_build_mullion_grid(door_obj, win_w, win_h, target_h, target_d, variation_type, door_mat))
    return created


def clone_and_resize_door(
    src_obj: bpy.types.Object,
    target_w: float,
    target_h: float,
    target_d: float,
    new_name: str,
    preserve_frame_9slice: bool = True,
    make_glazed: bool = False,
    variation_type: str = "kapak",
    door_mat: bpy.types.Material | None = None,
    insert_pane: bool = False,
) -> tuple[bpy.types.Object, list[bpy.types.Object]]:
    """Ana kapak modelinden yeni kapak üretir (yerel mesh sınırlarını kullanır; konum kayması yapmaz)."""
    mesh_copy = src_obj.data.copy()
    new_obj = bpy.data.objects.new(new_name, mesh_copy)
    bpy.context.collection.objects.link(new_obj)

    # KRİTİK: Daima local_bounds kullan (src_obj stüdyoda taşınmış olsa bile yerel orijin bozulmaz)
    bmin, bmax = local_bounds(src_obj)
    w0 = max(1e-6, bmax.x - bmin.x)
    d0 = max(1e-6, bmax.y - bmin.y)
    h0 = max(1e-6, bmax.z - bmin.z)

    bm = bmesh.new()
    bm.from_mesh(new_obj.data)
    for v in bm.verts:
        p = v.co
        if preserve_frame_9slice:
            nx = _remap_1d_preserve_borders(p.x, bmin.x, bmax.x, target_w, border_ratio=0.22)
            nz = _remap_1d_preserve_borders(p.z, bmin.z, bmax.z, target_h, border_ratio=0.22) + target_h * 0.5
        else:
            nx = ((p.x - (bmin.x + bmax.x) * 0.5) / w0) * target_w
            nz = ((p.z - bmin.z) / h0) * target_h
        # Arka yüzey Y=0, ön CNC yüzeyi Y=-target_d
        ny = (p.y / d0) * target_d if bmax.y == 0 else ((p.y - bmax.y) / d0) * target_d
        v.co = Vector((nx, ny, nz))
    bm.normal_update()
    bm.to_mesh(new_obj.data)
    bm.free()

    new_obj.data.materials.clear()
    if door_mat is not None:
        new_obj.data.materials.append(door_mat)

    extras: list[bpy.types.Object] = []
    if make_glazed:
        if mesh_has_hollow_center(new_obj):
            if insert_pane:
                # İnce kayıt/çerçeveli açık camlı kapaklarda cam tabakasını dış çerçeve içine oturt (beyaz kenar boşluğu kalmaz)
                rail_x = target_w * 0.075
                rail_z = target_h * 0.055
                win_w = max(0.08, target_w - 2.0 * rail_x)
                win_h = max(0.08, target_h - 2.0 * rail_z)
                bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, -target_d * 0.35, target_h * 0.5))
                pane = bpy.context.active_object
                pane.name = f"GlassPane_{new_obj.name}"
                pane.scale = (max(0.04, win_w - 0.003), 0.0024, max(0.04, win_h - 0.003))
                apply_transforms(pane, scale=True)
                pane.visible_shadow = False
                pane.data.materials.append(build_glass_material())
                pane.parent = new_obj
                pane.matrix_parent_inverse = new_obj.matrix_world.inverted()
                extras.append(pane)
        elif (not preserve_frame_9slice) and mesh_has_cad_recess_detail(new_obj):
            # Derin cepli CAD camlı modelde mavi cam atma -> iç oyuk ceplerini temizce oyup boşluklu çerçeve sun
            ok_recess, jambs_recess = carve_cad_islands_hollow(
                new_obj,
                target_w,
                target_h,
                target_d,
                variation_type=variation_type,
                door_mat=door_mat,
                recessed_only=True,
            )
            if ok_recess:
                extras.extend(jambs_recess)
            elif insert_pane:
                extras.append(insert_recessed_cad_glass_overlay(new_obj, target_w, target_h, target_d))
            else:
                extras.extend(
                    cut_glass_window_and_insert_pane(
                        new_obj,
                        target_w,
                        target_h,
                        target_d,
                        variation_type=variation_type,
                        door_mat=door_mat,
                        insert_pane=False,
                    )
                )
        elif not preserve_frame_9slice:
            # Düz ön yüzde V-kanalla ayrılmış 4/6/8 kare cam adalarını oyup mavi dolgusuz boşluklu çerçeve oluştur
            ok_flush, jambs_flush = carve_cad_islands_hollow(
                new_obj,
                target_w,
                target_h,
                target_d,
                variation_type=variation_type,
                door_mat=door_mat,
                recessed_only=False,
            )
            if ok_flush:
                extras.extend(jambs_flush)
            else:
                extras.extend(
                    cut_glass_window_and_insert_pane(
                        new_obj,
                        target_w,
                        target_h,
                        target_d,
                        variation_type=variation_type,
                        door_mat=door_mat,
                        insert_pane=insert_pane,
                    )
                )
        else:
            extras.extend(
                cut_glass_window_and_insert_pane(
                    new_obj,
                    target_w,
                    target_h,
                    target_d,
                    variation_type=variation_type,
                    door_mat=door_mat,
                    insert_pane=insert_pane,
                )
            )
    set_smooth_sharp(new_obj)
    return new_obj, extras


def _clamp_rgb_tuple(rgba: tuple[float, float, float, float], factor: float) -> tuple[float, float, float, float]:
    return (
        max(0.0, min(1.0, rgba[0] * factor)),
        max(0.0, min(1.0, rgba[1] * factor)),
        max(0.0, min(1.0, rgba[2] * factor)),
        1.0,
    )


def _mix_rgba_multiply(nodes, links, color_socket_or_rgba, other_socket, factor: float, target_input) -> None:
    """Blender 3.x/4.x/5.x uyumlu RGBA çarpım harmanlama."""
    try:
        mix_node = nodes.new("ShaderNodeMix")
        mix_node.data_type = "RGBA"
        mix_node.blend_type = "MULTIPLY"
        mix_node.clamp_result = True
        mix_node.inputs[0].default_value = factor
        if hasattr(color_socket_or_rgba, "type"):
            links.new(color_socket_or_rgba, mix_node.inputs[6])
        else:
            mix_node.inputs[6].default_value = color_socket_or_rgba
        links.new(other_socket, mix_node.inputs[7])
        links.new(mix_node.outputs[2], target_input)
    except Exception:
        mix_rgb = nodes.new("ShaderNodeMixRGB")
        mix_rgb.blend_type = "MULTIPLY"
        mix_rgb.use_clamp = True
        mix_rgb.inputs["Fac"].default_value = factor
        if hasattr(color_socket_or_rgba, "type"):
            links.new(color_socket_or_rgba, mix_rgb.inputs["Color1"])
        else:
            mix_rgb.inputs["Color1"].default_value = color_socket_or_rgba
        links.new(other_socket, mix_rgb.inputs["Color2"])
        links.new(mix_rgb.outputs["Color"], target_input)


def _attach_crevice_ao(
    nodes,
    links,
    color_socket_or_rgba,
    bsdf,
    base_roughness_socket_or_val: float | object = 0.50,
    factor: float = 0.36,
    distance: float = 0.012,
    crevice_rough_boost: float = 0.05,
    ao_min_shade: float = 0.68,
) -> None:
    """İnce CNC oyuk ve kabartma köşelerinde net 12mm mikro derinlik ekler; geniş cam boşluğu iç duvarlarını karartmaz."""
    ao = nodes.new("ShaderNodeAmbientOcclusion")
    ao.samples = 8
    ao.only_local = True
    ao.inputs["Distance"].default_value = distance
    if hasattr(color_socket_or_rgba, "type"):
        links.new(color_socket_or_rgba, ao.inputs["Color"])
    else:
        ao.inputs["Color"].default_value = color_socket_or_rgba

    min_v = max(0.55, min(0.96, float(ao_min_shade)))
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = "EASE"
    ramp.color_ramp.elements[0].position = 0.15
    ramp.color_ramp.elements[0].color = (min_v, min_v, min_v, 1.0)
    ramp.color_ramp.elements[1].position = 0.88
    ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    links.new(ao.outputs["AO"], ramp.inputs["Fac"])
    _mix_rgba_multiply(nodes, links, color_socket_or_rgba, ramp.outputs["Color"], factor, bsdf.inputs["Base Color"])

    if "Roughness" in bsdf.inputs:
        if crevice_rough_boost > 0.0:
            crevice_map = nodes.new("ShaderNodeMapRange")
            crevice_map.clamp = True
            crevice_map.inputs["From Min"].default_value = 0.25
            crevice_map.inputs["From Max"].default_value = 0.95
            crevice_map.inputs["To Min"].default_value = crevice_rough_boost
            crevice_map.inputs["To Max"].default_value = 0.0
            links.new(ao.outputs["AO"], crevice_map.inputs["Value"])

            add_r = nodes.new("ShaderNodeMath")
            add_r.operation = "ADD"
            add_r.use_clamp = True
            if hasattr(base_roughness_socket_or_val, "type"):
                links.new(base_roughness_socket_or_val, add_r.inputs[0])
            else:
                add_r.inputs[0].default_value = float(base_roughness_socket_or_val)
            links.new(crevice_map.outputs["Result"], add_r.inputs[1])
            links.new(add_r.outputs["Value"], bsdf.inputs["Roughness"])
        elif hasattr(base_roughness_socket_or_val, "type"):
            links.new(base_roughness_socket_or_val, bsdf.inputs["Roughness"])
        else:
            bsdf.inputs["Roughness"].default_value = float(base_roughness_socket_or_val)


def _resolve_item_finishes_dict(it: dict | None, meta: dict) -> dict:
    """Parça satırında özel yüzey bitişi belirtilmişse onu, aksi halde genel meta['finishes'] ayarını döndürür."""
    base = dict(meta.get("finishes") or {})
    if not isinstance(it, dict):
        return base
    if isinstance(it.get("finishes"), dict):
        return dict(it["finishes"])
    fin_mode = str(it.get("finish") or "").strip().lower()
    if fin_mode == "parlak":
        return {"parlak": True, "soft_touch": False, "hareli": False}
    if fin_mode == "hareli":
        return {"parlak": False, "soft_touch": False, "hareli": True}
    if fin_mode == "soft_touch":
        return {"parlak": False, "soft_touch": True, "hareli": False}
    return base


def build_door_pbr_material(
    meta: dict,
    color_hex_override: str | None = None,
    finishes_override: dict | None = None,
    mat_name_suffix: str = "",
    tuning: dict | None = None,
) -> bpy.types.Material:
    """meta.json veya parça bazlı renk (color_hex) ve yüzey bitişlerine göre Soft Touch / Parlak / Hareli PBR materyal üretir."""
    t = tuning or {}
    finishes = finishes_override if finishes_override is not None else (meta.get("finishes") or {})
    is_parlak = bool(finishes.get("parlak", False))
    is_hareli = bool(finishes.get("hareli", False))
    is_soft = bool(finishes.get("soft_touch", True)) and not is_parlak

    eff_hex = str(color_hex_override or meta.get("color_hex") or "#D8DCE0").strip() or "#D8DCE0"
    is_light_tone = _is_light_color_hex(eff_hex)
    base_rgba = srgb_hex_to_linear_rgb(eff_hex)
    l_comp = float(t.get("albedo_l_comp", 1.0))
    c_comp = float(t.get("albedo_chroma_comp", 1.0))
    if abs(l_comp - 1.0) > 1e-4 or abs(c_comp - 1.0) > 1e-4:
        r0, g0, b0, a0 = base_rgba
        lum = 0.2126 * r0 + 0.7152 * g0 + 0.0722 * b0
        base_rgba = (
            max(0.0, min(1.0, (lum + (r0 - lum) * c_comp) * l_comp)),
            max(0.0, min(1.0, (lum + (g0 - lum) * c_comp) * l_comp)),
            max(0.0, min(1.0, (lum + (b0 - lum) * c_comp) * l_comp)),
            a0,
        )
    mat_code = re.sub(r"[^A-Za-z0-9_-]+", "_", str(meta.get("model_code") or "GKM")).strip("_") or "GKM"
    mat = bpy.data.materials.new(name=f"DoorFinish_{mat_code}{mat_name_suffix}")
    nt = ensure_node_tree(mat)
    nodes = nt.nodes
    links = nt.links
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    # Principled BSDF Base Color soketinin temel değerini her zaman doğrusal (Linear) RGBA olarak ata
    set_bsdf_input(bsdf, ("Base Color",), base_rgba)

    tex_coord = nodes.new("ShaderNodeTexCoord")

    # Gövdeli, ışık altında yıkanmayan taban renk + ColorRamp ile hafif makro ton geçişi
    tone_noise = nodes.new("ShaderNodeTexNoise")
    tone_noise.inputs["Scale"].default_value = 3.2
    tone_noise.inputs["Detail"].default_value = 2.0
    tone_noise.inputs["Roughness"].default_value = 0.50
    links.new(tex_coord.outputs["Object"], tone_noise.inputs["Vector"])

    tone_ramp = nodes.new("ShaderNodeValToRGB")
    tone_ramp.color_ramp.interpolation = "EASE"
    tone_ramp.color_ramp.elements[0].position = 0.25
    tone_ramp.color_ramp.elements[0].color = _clamp_rgb_tuple(base_rgba, 0.992)
    tone_ramp.color_ramp.elements[1].position = 0.78
    tone_ramp.color_ramp.elements[1].color = _clamp_rgb_tuple(base_rgba, 1.008)
    links.new(tone_noise.outputs["Fac"], tone_ramp.inputs["Fac"])

    bevel = nodes.new("ShaderNodeBevel")
    bevel.samples = 12
    bevel.inputs["Radius"].default_value = 0.00045

    if is_parlak:
        set_bsdf_input(bsdf, ("Specular IOR Level", "Specular"), 0.58)
        set_bsdf_input(bsdf, ("IOR",), 1.50)
        set_bsdf_input(bsdf, ("Coat Weight", "Clearcoat"), 0.88)
        set_bsdf_input(bsdf, ("Coat Roughness", "Clearcoat Roughness"), 0.03)

        gloss_noise = nodes.new("ShaderNodeTexNoise")
        gloss_noise.inputs["Scale"].default_value = 240.0
        gloss_noise.inputs["Detail"].default_value = 3.0
        links.new(tex_coord.outputs["Object"], gloss_noise.inputs["Vector"])

        rough_map = nodes.new("ShaderNodeMapRange")
        rough_map.clamp = True
        rough_map.inputs["From Min"].default_value = 0.25
        rough_map.inputs["From Max"].default_value = 0.75
        rough_map.inputs["To Min"].default_value = 0.05
        rough_map.inputs["To Max"].default_value = 0.09
        links.new(gloss_noise.outputs["Fac"], rough_map.inputs["Value"])

        _attach_crevice_ao(
            nodes,
            links,
            tone_ramp.outputs["Color"],
            bsdf,
            base_roughness_socket_or_val=rough_map.outputs["Result"],
            factor=0.16,
            distance=0.014,
            crevice_rough_boost=0.03,
            ao_min_shade=0.84,
        )
        links.new(bevel.outputs["Normal"], bsdf.inputs["Normal"])

    elif is_hareli:
        set_bsdf_input(bsdf, ("Specular IOR Level", "Specular"), 0.28)
        set_bsdf_input(bsdf, ("IOR",), 1.45)
        set_bsdf_input(bsdf, ("Sheen Weight", "Sheen"), 0.10)
        set_bsdf_input(bsdf, ("Sheen Roughness",), 0.65)

        mapping = nodes.new("ShaderNodeMapping")
        mapping.inputs["Scale"].default_value = (12.0, 12.0, 1.4)
        wave = nodes.new("ShaderNodeTexWave")
        wave.wave_type = "BANDS"
        wave.bands_direction = "X"
        wave.inputs["Scale"].default_value = 7.5
        wave.inputs["Distortion"].default_value = 3.2
        wave.inputs["Detail"].default_value = 4.0

        ramp = nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].color = _clamp_rgb_tuple(base_rgba, 0.92)
        ramp.color_ramp.elements[1].color = _clamp_rgb_tuple(base_rgba, 1.03)

        rough_map = nodes.new("ShaderNodeMapRange")
        rough_map.clamp = True
        rough_map.inputs["From Min"].default_value = 0.0
        rough_map.inputs["From Max"].default_value = 1.0
        rough_map.inputs["To Min"].default_value = 0.42
        rough_map.inputs["To Max"].default_value = 0.54

        bump = nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 0.038
        bump.inputs["Distance"].default_value = 0.0014

        links.new(tex_coord.outputs["Object"], mapping.inputs["Vector"])
        links.new(mapping.outputs["Vector"], wave.inputs["Vector"])
        links.new(wave.outputs["Fac"], ramp.inputs["Fac"])
        links.new(wave.outputs["Fac"], rough_map.inputs["Value"])
        _attach_crevice_ao(
            nodes,
            links,
            ramp.outputs["Color"],
            bsdf,
            base_roughness_socket_or_val=rough_map.outputs["Result"],
            factor=0.24,
            distance=0.015,
            crevice_rough_boost=0.05,
            ao_min_shade=0.82,
        )
        links.new(bevel.outputs["Normal"], bump.inputs["Normal"])
        links.new(wave.outputs["Fac"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    else:
        # Gerçek canlı kadifemsi Soft Touch membran/mat lake (plastik parlama yapmadan net CNC kabartma okunurluğu)
        r_off = float(t.get("roughness_offset", 0.0))
        if is_light_tone:
            # Açık/pastel tonlarda (ör. Soft Vizon, Soft Aytaşı) aşırı parlamayı ve plastik yansımayı kes
            spec_default = float(LIGHT_COLOR_CONFIG.get("soft_touch_specular_ior_level", 0.24))
            spec_raw = float(t.get("specular_ior_level", spec_default)) if "specular_ior_level" in t else spec_default
            spec_lvl = max(0.20, min(0.30, spec_raw))
            sheen_w = min(0.04, float(t.get("sheen_weight", 0.02)) if "sheen_weight" in t else 0.02)
            ao_fac = float(t.get("crevice_ao_factor", 0.42))
            ao_min = float(t.get("crevice_ao_min_shade", 0.62))
            light_r_min = max(0.55, min(0.68, float(LIGHT_COLOR_CONFIG.get("soft_touch_roughness_min", 0.58))))
            light_r_max = max(light_r_min + 0.02, min(0.70, float(LIGHT_COLOR_CONFIG.get("soft_touch_roughness_max", 0.66))))
            # tuning roughness_offset pozitif geldiyse aralığı 0.55-0.70 içinde tutarak ince ayar uygula
            adj_off = r_off * 0.35 if r_off > 0.08 else r_off * 0.5
            r_lo = max(0.55, min(0.68, light_r_min + adj_off))
            r_hi = max(r_lo + 0.02, min(0.70, light_r_max + adj_off))
        else:
            spec_lvl = float(t.get("specular_ior_level", 0.25)) if "specular_ior_level" in t else (0.25 if is_soft else 0.34)
            sheen_w = float(t.get("sheen_weight", 0.08)) if "sheen_weight" in t else (0.08 if is_soft else 0.03)
            ao_fac = float(t.get("crevice_ao_factor", 0.36))
            ao_min = float(t.get("crevice_ao_min_shade", 0.68))
            r_lo = max(0.24, min(0.75, (0.46 if is_soft else 0.38) + r_off))
            r_hi = max(r_lo + 0.02, min(0.80, (0.54 if is_soft else 0.46) + r_off))

        set_bsdf_input(bsdf, ("Specular IOR Level", "Specular"), spec_lvl)
        set_bsdf_input(bsdf, ("IOR",), 1.45 if is_soft else 1.47)
        set_bsdf_input(bsdf, ("Coat Weight", "Clearcoat"), 0.0)
        set_bsdf_input(bsdf, ("Coat Roughness", "Clearcoat Roughness"), 0.35)
        set_bsdf_input(bsdf, ("Sheen Weight", "Sheen"), sheen_w)
        set_bsdf_input(bsdf, ("Sheen Roughness",), 0.65 if is_soft else 0.55)
        if "Sheen Tint" in bsdf.inputs:
            st_inp = bsdf.inputs["Sheen Tint"]
            try:
                if getattr(st_inp, "type", "") == "RGBA":
                    st_inp.default_value = (1.0, 1.0, 1.0, 1.0)
                else:
                    st_inp.default_value = 0.0
            except Exception:
                pass

        micro_noise = nodes.new("ShaderNodeTexNoise")
        micro_noise.inputs["Scale"].default_value = 420.0
        micro_noise.inputs["Detail"].default_value = 5.0
        micro_noise.inputs["Roughness"].default_value = 0.55
        links.new(tex_coord.outputs["Object"], micro_noise.inputs["Vector"])

        rough_map = nodes.new("ShaderNodeMapRange")
        rough_map.clamp = True
        rough_map.inputs["From Min"].default_value = 0.25
        rough_map.inputs["From Max"].default_value = 0.75
        rough_map.inputs["To Min"].default_value = r_lo
        rough_map.inputs["To Max"].default_value = r_hi
        links.new(micro_noise.outputs["Fac"], rough_map.inputs["Value"])

        _attach_crevice_ao(
            nodes,
            links,
            tone_ramp.outputs["Color"],
            bsdf,
            base_roughness_socket_or_val=rough_map.outputs["Result"],
            factor=ao_fac,
            distance=0.012,
            crevice_rough_boost=0.05,
            ao_min_shade=ao_min,
        )

        bump = nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 0.016 if is_soft else 0.014
        bump.inputs["Distance"].default_value = 0.00025
        links.new(micro_noise.outputs["Fac"], bump.inputs["Height"])
        links.new(bevel.outputs["Normal"], bump.inputs["Normal"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    return mat


def _build_studio_hdri_world(scene: bpy.types.Scene, tuning: dict | None = None) -> None:
    """Harici veya prosedürel softbox HDRI dünya ortamı kurar; kamera ışını saf beyaz/şeffaf kalır."""
    t = tuning or {}
    world = bpy.data.worlds.new("StudioHDRIWorld")
    wnt = ensure_node_tree(world)
    wnt.nodes.clear()

    lp = wnt.nodes.new("ShaderNodeLightPath")
    bg_cam = wnt.nodes.new("ShaderNodeBackground")
    bg_cam.inputs[0].default_value = (1.0, 1.0, 1.0, 1.0)
    bg_cam.inputs[1].default_value = 1.0

    custom_hdri = next(
        (p for p in (ASSETS_DIR / "studio.hdr", ASSETS_DIR / "studio.exr") if p.exists() and p.is_file()),
        None,
    )
    if custom_hdri is not None:
        tc = wnt.nodes.new("ShaderNodeTexCoord")
        env = wnt.nodes.new("ShaderNodeTexEnvironment")
        env.image = bpy.data.images.load(str(custom_hdri), check_existing=True)
        # Harici HDRI sıcak ton taşıyorsa bile 1. sayfa ışığını %100 nötr beyaz (chroma=0) tut
        hsat = wnt.nodes.new("ShaderNodeHueSaturation")
        hsat.inputs["Saturation"].default_value = 0.0
        hsat.inputs["Value"].default_value = 1.0
        bg_light = wnt.nodes.new("ShaderNodeBackground")
        bg_light.inputs[1].default_value = 0.35
        wnt.links.new(tc.outputs["Generated"], env.inputs["Vector"])
        wnt.links.new(env.outputs["Color"], hsat.inputs["Color"])
        wnt.links.new(hsat.outputs["Color"], bg_light.inputs["Color"])
    else:
        # Prosedürel Stüdyo Softbox & Pencere Geçişli HDRI Kubbesi (parlama yapmayan yönlü stüdyo kontrastı)
        tc = wnt.nodes.new("ShaderNodeTexCoord")
        dir_vec = tc.outputs["Generated"]

        def add_studio_panel(
            acc_socket,
            dir_xyz: tuple[float, float, float],
            dot_min: float,
            dot_max: float,
            rgb: tuple[float, float, float],
            intensity: float,
        ):
            vlen = math.sqrt(dir_xyz[0] ** 2 + dir_xyz[1] ** 2 + dir_xyz[2] ** 2) or 1.0
            nx, ny, nz = dir_xyz[0] / vlen, dir_xyz[1] / vlen, dir_xyz[2] / vlen
            dot_node = wnt.nodes.new("ShaderNodeVectorMath")
            dot_node.operation = "DOT_PRODUCT"
            dot_node.inputs[1].default_value = (nx, ny, nz)
            wnt.links.new(dir_vec, dot_node.inputs[0])

            mrange = wnt.nodes.new("ShaderNodeMapRange")
            mrange.interpolation_type = "SMOOTHSTEP"
            mrange.clamp = True
            mrange.inputs["From Min"].default_value = dot_min
            mrange.inputs["From Max"].default_value = dot_max
            mrange.inputs["To Min"].default_value = 0.0
            mrange.inputs["To Max"].default_value = 1.0
            wnt.links.new(dot_node.outputs["Value"], mrange.inputs["Value"])

            scale_node = wnt.nodes.new("ShaderNodeVectorMath")
            scale_node.operation = "SCALE"
            scale_node.inputs[0].default_value = (rgb[0] * intensity, rgb[1] * intensity, rgb[2] * intensity)
            wnt.links.new(mrange.outputs["Result"], scale_node.inputs["Scale"])

            add_node = wnt.nodes.new("ShaderNodeVectorMath")
            add_node.operation = "ADD"
            if hasattr(acc_socket, "type"):
                wnt.links.new(acc_socket, add_node.inputs[0])
            else:
                add_node.inputs[0].default_value = acc_socket
            wnt.links.new(scale_node.outputs["Vector"], add_node.inputs[1])
            return add_node.outputs["Vector"]

        # Çift Bölgeli Stüdyo HDRI Kubbesi:
        # - Ön yarıküre kontrollü ve sade (0.36) -> mat CNC kabartma gölgelerini soldurmaz, net 3B derinlik bırakır
        # - Sağ-üst hafif yansıtıcı panel -> sağ-üst ana ışık yönüyle uyumlu doğal mat yüzey geçişi
        # - Arka yarıküre (+Y) parlak beyaz yansıtıcı (+0.95) -> ön yüzü hiç soldurmadan yalnızca camlı kapakların 18mm iç duvarlarını aydınlatır!
        f_base = float(t.get("hdri_front_base", 0.36))
        p_int = float(t.get("hdri_panel_intensity", 0.16))
        b_boost = float(t.get("hdri_back_glass_boost", 0.95))
        bg_str = float(t.get("hdri_bg_strength", 0.48))
        studio_kelvin = float(STUDIO_RENDER_SETTINGS.get("studio_light_kelvin", 6500.0))
        nw_rgb = neutral_studio_light_linear_rgb(studio_kelvin)
        acc = (f_base * nw_rgb[0], f_base * nw_rgb[1], f_base * nw_rgb[2])
        acc = add_studio_panel(acc, (0.62, -0.72, 0.35), 0.10, 0.92, nw_rgb, p_int)
        acc = add_studio_panel(acc, (0.0, 1.0, 0.0), 0.0, 0.85, nw_rgb, b_boost)

        bg_light = wnt.nodes.new("ShaderNodeBackground")
        bg_light.inputs[1].default_value = bg_str
        wnt.links.new(acc, bg_light.inputs["Color"])

    mix_sh = wnt.nodes.new("ShaderNodeMixShader")
    w_out = wnt.nodes.new("ShaderNodeOutputWorld")
    wnt.links.new(lp.outputs["Is Camera Ray"], mix_sh.inputs["Fac"])
    wnt.links.new(bg_light.outputs["Background"], mix_sh.inputs[1])
    wnt.links.new(bg_cam.outputs["Background"], mix_sh.inputs[2])
    wnt.links.new(mix_sh.outputs["Shader"], w_out.inputs["Surface"])
    scene.world = world


def _configure_color_management(
    scene: bpy.types.Scene,
    look_name: str = "None",
    exposure: float = 0.0,
    view_transform: str | None = None,
) -> None:
    """1. sayfa için sabit `Standard` sRGB renk yönetimi uygular (AgX/Filmic renk kaymasını önler)."""
    target_vt = str(view_transform or STUDIO_RENDER_SETTINGS.get("view_transform", "Standard") or "Standard").strip() or "Standard"
    if hasattr(scene, "display_settings") and hasattr(scene.display_settings, "display_device"):
        try:
            scene.display_settings.display_device = "sRGB"
        except Exception:
            pass
    try:
        scene.view_settings.view_transform = target_vt
    except Exception:
        scene.view_settings.view_transform = "Standard"
    try:
        scene.view_settings.look = "None" if scene.view_settings.view_transform == "Standard" else look_name
    except Exception:
        scene.view_settings.look = "None"
    scene.view_settings.exposure = float(exposure)
    if hasattr(scene.view_settings, "gamma"):
        scene.view_settings.gamma = 1.0
    if hasattr(scene.view_settings, "use_curve_mapping"):
        scene.view_settings.use_curve_mapping = False


def _ensure_scale_invariant_studio_rig(
    tuning: dict | None = None,
    is_light: bool | None = None,
) -> None:
    """Ölçekten tamamen bağımsız (sıfır mesafe düşümlü) sabit nötr beyaz (5500K-6500K) stüdyo softbox ışık rigi kurar.
    200mm çekmece, 600mm standart/camlı ve 1800mm boy kapak her milimetrede %100 özdeş ışık ve kontrast alır."""
    t = tuning or {}
    light_mode = bool(t.get("is_light_color", False)) if is_light is None else bool(is_light)
    # Eski ışık objeleri kalmışsa temizle
    for old_name in (
        "Area_Key_Grazing_UpperLeft",
        "Area_Rim_Grazing_Right",
        "Area_Fill_BottomRight",
        "Studio_Softbox_Key_UpperLeft",
        "Studio_Softbox_Fill_LowerRight",
    ):
        old_obj = bpy.data.objects.get(old_name)
        if old_obj is not None:
            bpy.data.objects.remove(old_obj, do_unlink=True)

    origin = Vector((0.0, 0.0, 0.0))
    if light_mode:
        # Açık tonlarda derz/kordon gölgelerini patlatmadan net okumak için 30-45 deg yandan (side/raking) ana ışık
        default_az = float(LIGHT_COLOR_CONFIG.get("raking_key_azimuth_deg", 36.0))
        default_el = float(LIGHT_COLOR_CONFIG.get("raking_key_elevation_deg", 22.0))
        az_deg = max(30.0, min(45.0, float(t.get("key_azimuth_deg", default_az))))
        el_deg = float(t.get("key_elevation_deg", default_el))
        key_energy = min(float(t.get("key_energy", 5.85)), 6.10)
        fill_energy = min(float(t.get("fill_energy", 0.48)), 0.56)
    else:
        az_deg = float(t.get("key_azimuth_deg", 60.1))
        el_deg = float(t.get("key_elevation_deg", 32.15))
        key_energy = float(t.get("key_energy", 6.85))
        fill_energy = float(t.get("fill_energy", 0.72))

    az = math.radians(az_deg)
    el = math.radians(el_deg)
    key_from = Vector((math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)))
    key_angle = float(t.get("key_angle_deg", 11.8))
    fill_angle = float(t.get("fill_angle_deg", 55.0))
    studio_kelvin = float(STUDIO_RENDER_SETTINGS.get("studio_light_kelvin", 6500.0))
    neutral_white = neutral_studio_light_linear_rgb(studio_kelvin)
    specs = (
        (
            "Studio_Softbox_Key_UpperRight",
            key_from,
            key_energy,
            key_angle,
            neutral_white,
        ),
        (
            "Studio_Softbox_Fill_LowerLeft",
            Vector((-0.78, -0.50, -0.58)),
            fill_energy,
            fill_angle,
            neutral_white,
        ),
    )
    for name, from_dir, energy, angle_deg, color in specs:
        lobj = bpy.data.objects.get(name)
        if lobj is None or lobj.type != "LIGHT":
            ldata = bpy.data.lights.new(name=name, type="SUN")
            lobj = bpy.data.objects.new(name, ldata)
            bpy.context.collection.objects.link(lobj)
        else:
            ldata = lobj.data
            ldata.type = "SUN"
        ldata.energy = float(energy)
        ldata.color = color
        # Blender 4.3+/5.0 siyah-cisim renk sıcaklığı açık kalmışsa sarı/sıcak sapmayı önlemek için kapat
        if hasattr(ldata, "use_temperature"):
            ldata.use_temperature = False
        if hasattr(ldata, "temperature"):
            ldata.temperature = max(5500.0, min(6500.0, studio_kelvin))
        if hasattr(ldata, "angle"):
            ldata.angle = math.radians(float(angle_deg))
        if hasattr(lobj, "visible_camera"):
            lobj.visible_camera = False
        lobj.location = from_dir * 3.0
        ray_dir = origin - from_dir
        lobj.rotation_euler = ray_dir.to_track_quat("-Z", "Y").to_euler()


def _ensure_studio_grazing_area_rig(center_z: float = 0.35, target_h: float = 0.60) -> None:
    """Geriye dönük uyumluluk sarmalayıcısı -> ölçekten bağımsız stüdyo softbox rigini kurar."""
    _ = (center_z, target_h)
    _ensure_scale_invariant_studio_rig()


def _setup_studio_lights_and_world(
    scene: bpy.types.Scene,
    samples: int,
    transparent_bg: bool = True,
    tuning: dict | None = None,
    is_light: bool | None = None,
) -> None:
    """Cycles + sabit Standard view_transform + nötr 5500K-6500K beyaz ışık çadırı HDRI + ölçekten bağımsız softbox rigi uygular."""
    t = tuning or {}
    light_mode = bool(t.get("is_light_color", False)) if is_light is None else bool(is_light)
    default_exp = float(LIGHT_COLOR_CONFIG.get("exposure_offset", -0.38)) if light_mode else 0.0
    exposure = float(t.get("exposure", default_exp))
    if light_mode:
        # Açık modellerde koyu modellere göre ~0.3-0.5 stop daha düşük pozlama garantisi
        exposure = min(exposure, -0.30)
    configure_render_engine(scene, samples=samples, prefer_cycles=True)
    _build_studio_hdri_world(scene, tuning=t)
    _configure_color_management(
        scene,
        look_name="None",
        exposure=exposure,
        view_transform="Standard",
    )
    scene.render.film_transparent = bool(transparent_bg)
    scene.render.use_freestyle = False
    scene.render.use_compositing = False
    _ensure_scale_invariant_studio_rig(tuning=t, is_light=light_mode)


def _clear_lights_and_cameras() -> None:
    for obj in list(bpy.data.objects):
        if obj.type in {"LIGHT", "CAMERA"}:
            bpy.data.objects.remove(obj, do_unlink=True)


def prepare_and_render_variation_items(
    scene: bpy.types.Scene,
    meta: dict,
    out_dir: Path,
    samples: int,
    max_px: int = 2400,
    lens_mm: float = 135.0,
    tuning: dict | None = None,
    probe_only: bool = False,
) -> tuple[list[dict], dict[str, list[tuple[bpy.types.Object, list[bpy.types.Object]]]]]:
    """meta['items'] içindeki her varyasyonu/modeli ayrı şeffaf stüdyo PNG olarak render eder
    ve mutfak yerleştirme için varyasyon tipine göre gruplanmış 3D objeleri döndürür."""
    items = list(meta.get("items") or [])
    if not items:
        return [], {}

    pieces_dir = out_dir / "pieces"
    pieces_dir.mkdir(parents=True, exist_ok=True)
    for old_png in pieces_dir.glob("*.png"):
        old_png.unlink(missing_ok=True)
    mat_cache: dict[tuple[str, bool, bool, bool], bpy.types.Material] = {}
    piece_transforms = dict(meta.get("piece_transforms") or {})
    mesh_records: list[dict] = []

    # Önce tüm 3D objeleri oluştur ve stüdyoda gizli tut (tek seferde tek obje görünür)
    built_items: list[tuple[int, dict, bpy.types.Object | None, list[bpy.types.Object]]] = []
    by_type: dict[str, list[tuple[bpy.types.Object, list[bpy.types.Object]]]] = {}

    for idx, it in enumerate(items):
        item_id = str(it.get("id") or f"v{idx + 1}")
        vtype = str(it.get("variation_type") or "kapak")
        item_hex = (str(it.get("color_hex") or meta.get("color_hex") or "#D8DCE0").strip() or "#D8DCE0").upper()
        item_fin = _resolve_item_finishes_dict(it, meta)
        mat_key = (
            item_hex,
            bool(item_fin.get("parlak", False)),
            bool(item_fin.get("soft_touch", True)),
            bool(item_fin.get("hareli", False)),
        )
        if mat_key not in mat_cache:
            mat_cache[mat_key] = build_door_pbr_material(
                meta,
                color_hex_override=item_hex,
                finishes_override=item_fin,
                mat_name_suffix=f"_{len(mat_cache) + 1}",
                tuning=tuning,
            )
        door_mat = mat_cache[mat_key]
        w_mm = float(it.get("width_mm") or VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])["width_mm"])
        h_mm = float(it.get("height_mm") or VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])["height_mm"])
        d_mm = float(it.get("depth_mm") or VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])["depth_mm"])
        rot_deg_manual = int(it.get("rotate_deg") or 0) % 360
        if rot_deg_manual % 180 == 0:
            if vtype in DRAWER_DOOR_FAMILY and h_mm > w_mm * 1.05:
                w_mm, h_mm = h_mm, w_mm
            elif vtype in VERTICAL_DOOR_FAMILY and w_mm > h_mm * 1.05:
                w_mm, h_mm = h_mm, w_mm

        model_path = str(it.get("file") or "").strip()
        png_src = str(it.get("png_file") or "").strip()

        if png_src and Path(png_src).exists() and not (model_path and Path(model_path).exists()):
            built_items.append((idx, it, None, []))
            continue

        if not model_path or not Path(model_path).exists():
            built_items.append((idx, it, None, []))
            continue

        raw = import_3d_model(model_path, f"Raw_{item_id}_{vtype}")
        expect_wide = w_mm > h_mm * 1.08
        skip_flip = vtype in {"davlumbaz", "aksesuar", "rozet", "kulp"}
        normalize_door_orientation(raw, expect_wide_drawer=expect_wide, skip_aspect_flip=skip_flip)

        # Kullanıcı satır içi veya slot bazlı manuel döndürme vermişse uygula
        tf = {
            "rotate_deg": it.get("rotate_deg") or (piece_transforms.get(vtype) or {}).get("rotate_deg", 0),
            "flip_front": it.get("flip_front") or (piece_transforms.get(vtype) or {}).get("flip_front", False),
        }
        apply_piece_manual_transform(raw, tf)

        if skip_flip:
            bmin_r, bmax_r = local_bounds(raw)
            w_raw = max(1e-6, float(bmax_r.x - bmin_r.x))
            h_raw = max(1e-6, float(bmax_r.z - bmin_r.z))
            d_raw = max(1e-6, float(bmax_r.y - bmin_r.y))
            if rot_deg_manual % 180 == 0 and (
                (w_raw > h_raw * 1.15 and h_mm > w_mm * 1.15)
                or (h_raw > w_raw * 1.15 and w_mm > h_mm * 1.15)
            ):
                w_mm, h_mm = h_mm, w_mm
                it["width_mm"] = w_mm
                it["height_mm"] = h_mm
                it["dimensions"] = f"{int(round(w_mm))} × {int(round(h_mm))} mm"
            scale_xz = max((w_mm / 1000.0) / w_raw, (h_mm / 1000.0) / h_raw)
            d_mm = max(6.0, min(420.0, d_raw * scale_xz * 1000.0))

        is_derived = bool(it.get("derived_from_master"))
        # Camlı modellerde görsel üstüne kare blok/oyma atılmaz: yüklenen .stl/.glb modeli doğrudan yerleştirilir
        obj, extras = clone_and_resize_door(
            raw,
            w_mm / 1000.0,
            h_mm / 1000.0,
            d_mm / 1000.0,
            f"Var_{idx}_{item_id}_{vtype}",
            preserve_frame_9slice=is_derived,
            make_glazed=False,
            variation_type=vtype,
            door_mat=door_mat,
            insert_pane=False,
        )
        bpy.data.objects.remove(raw, do_unlink=True)
        if len(obj.data.materials) == 0:
            obj.data.materials.append(door_mat)
        else:
            obj.data.materials[0] = door_mat
        obj.location = (0.0, 0.0, 0.0)
        if analyze_blender_object_relief is not None and not (out_dir / "mesh_analysis.json").exists():
            try:
                is_glz = "camli" in vtype.lower() or "karecam" in vtype.lower()
                rec = analyze_blender_object_relief(
                    obj,
                    variation_type=vtype,
                    target_hex=item_hex,
                    is_glazed=is_glz,
                    piece_code=str(it.get("model_code") or meta.get("model_code") or ""),
                )
                mesh_records.append(rec)
            except Exception as exc:
                print(f"[MeshAnalyzer] Uyarı ({vtype}): {exc}", flush=True)
        obj.hide_render = True
        for ex in extras:
            ex.hide_render = True

        built_items.append((idx, it, obj, extras))
        by_type.setdefault(vtype, []).append((obj, extras))
        print(f"[Blender] Varyasyon hazır ({idx + 1}/{len(items)}: {vtype} | {int(w_mm)}x{int(h_mm)}mm | {len(obj.data.vertices)}v/{len(obj.data.polygons)}f)", flush=True)

    if mesh_records and save_mesh_analysis is not None and summarize_series_geometry is not None:
        try:
            mesh_sum = summarize_series_geometry(mesh_records, meta)
            save_mesh_analysis(mesh_sum, out_dir)
            print(f"[MeshAnalyzer] 3B rölyef analizi kaydedildi: max={mesh_sum.get('max_relief_depth_mm')}mm, kademe={mesh_sum.get('dominant_frame_tiers')}, sinif={mesh_sum.get('depth_class')}", flush=True)
        except Exception as exc:
            print(f"[MeshAnalyzer] Özet kayıt hatası: {exc}", flush=True)

    # Stüdyo HDRI ve ışıkları kur
    meta_hex = (str(meta.get("color_hex") or "#D8DCE0").strip() or "#D8DCE0").upper()
    active_light_mode = _is_light_color_hex(meta_hex)
    _clear_lights_and_cameras()
    _setup_studio_lights_and_world(scene, samples=samples, transparent_bg=True, tuning=tuning, is_light=active_light_mode)

    tpl_code_upper = str(meta.get("template_type") or "").strip().upper()
    is_angled_e1 = tpl_code_upper in {"E", "E1"}
    lens_val = 85.0 if is_angled_e1 else max(50.0, min(200.0, float(lens_mm or 135.0)))
    cam_data = bpy.data.cameras.new("PieceTelephotoCam")
    cam_data.type = "PERSP"
    cam_data.lens = lens_val
    cam_data.sensor_fit = "AUTO"
    cam_data.sensor_width = 36.0
    cam_data.clip_start = 0.05
    cam_data.clip_end = 250.0
    cam_obj = bpy.data.objects.new("PieceTelephotoCam", cam_data)
    bpy.context.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    manifest_items: list[dict] = []
    max_px_val = max(480 if probe_only else 600, int(max_px or (900 if probe_only else 2400)))

    for idx, it, obj, extras in built_items:
        item_id = str(it.get("id") or f"v{idx + 1}")
        vtype = str(it.get("variation_type") or "kapak")
        out_png = pieces_dir / f"{idx + 1:02d}_{item_id}_{vtype}.png"
        png_src = str(it.get("png_file") or "").strip()

        if obj is None:
            if png_src and Path(png_src).exists():
                shutil.copyfile(png_src, out_png)
                manifest_items.append({
                    **it,
                    "png_relpath": f"pieces/{out_png.name}",
                })
                print(f"[Blender] Hazır PNG kopyalandı: {out_png.name}")
            continue

        bmin, bmax = world_bounds(obj)
        bw = max(0.02, float(bmax.x - bmin.x))
        bh = max(0.02, float(bmax.z - bmin.z))
        bd = max(0.014, float(bmax.y - bmin.y))
        cx = float(bmin.x + bmax.x) * 0.5
        cy = float(bmin.y + bmax.y) * 0.5
        cz = float(bmin.z + bmax.z) * 0.5
        front_y = float(bmin.y)

        if is_angled_e1:
            # Şablon E1 (15'li Standart Kapak): Hafif sağdan (~18.5°) 3B showroom perspektif açısı
            yaw_rad = math.radians(18.5)
            pitch_rad = math.radians(1.8)
            bw_proj = bw * math.cos(yaw_rad) + bd * math.sin(yaw_rad)
            bh_proj = bh * math.cos(pitch_rad) + bd * math.sin(pitch_rad)
            pad_x = bw_proj * 0.065
            pad_z = bh_proj * 0.055
            view_w = bw_proj + 2.0 * pad_x
            view_h = bh_proj + 2.0 * pad_z
        else:
            # Sıkı temiz kenar payı (%1.2) -> yan ölçü çizgileri doğrudan kapağa hizalanır
            pad_x = bw * 0.012
            pad_z = bh * 0.012
            view_w = bw + 2.0 * pad_x
            view_h = bh + 2.0 * pad_z

        if view_w >= view_h:
            res_w = max_px_val
            res_h = max(160, int(round(max_px_val * (view_h / view_w))))
            sensor_w_eff = 36.0
            sensor_h_eff = 36.0 * (res_h / res_w)
        else:
            res_h = max_px_val
            res_w = max(160, int(round(max_px_val * (view_w / view_h))))
            # Boy Kapak gibi çok ince dikey parçalarda yatay CNC kabartma detayının keskin kalması için min kısa kenar 800px
            if max_px_val >= 1600 and res_w < 800:
                scale_up = min(1.5, 800.0 / max(1, res_w))
                res_w = int(round(res_w * scale_up))
                res_h = int(round(res_h * scale_up))
            sensor_h_eff = 36.0
            sensor_w_eff = 36.0 * (res_w / res_h)

        if is_angled_e1:
            cam_dist = max(view_w * (lens_val / sensor_w_eff), view_h * (lens_val / sensor_h_eff)) * 1.035
            target_pt = Vector((cx, cy, cz))
            cam_loc = Vector((
                cx + cam_dist * math.sin(yaw_rad) * math.cos(pitch_rad),
                cy - cam_dist * math.cos(yaw_rad) * math.cos(pitch_rad),
                cz + cam_dist * math.sin(pitch_rad),
            ))
            cam_obj.location = cam_loc
            cam_obj.rotation_euler = (target_pt - cam_loc).to_track_quat("-Z", "Y").to_euler()
        else:
            # 135mm uzun telefoto kamera mesafesi: perspektif taşmasını en aza indirip camlı iç duvarı zarif 3B gösterir
            cam_dist = max(view_w * (lens_val / sensor_w_eff), view_h * (lens_val / sensor_h_eff)) * 1.004
            cam_obj.location = (cx, front_y - cam_dist, cz)
            cam_obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)

        scene.render.resolution_x = res_w
        scene.render.resolution_y = res_h
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        scene.render.image_settings.color_depth = "8"
        if hasattr(scene.render.image_settings, "compression"):
            scene.render.image_settings.compression = 15
        scene.render.filepath = str(out_png)

        item_hex_eff = (str(it.get("color_hex") or meta.get("color_hex") or "#D8DCE0").strip() or "#D8DCE0").upper()
        item_is_light = _is_light_color_hex(item_hex_eff)
        if not tuning and item_is_light != active_light_mode:
            active_light_mode = item_is_light
            exp_item = float(LIGHT_COLOR_CONFIG.get("exposure_offset", -0.38)) if active_light_mode else 0.0
            scene.view_settings.exposure = exp_item
            _ensure_scale_invariant_studio_rig(tuning=None, is_light=active_light_mode)

        obj.hide_render = False
        for ex in extras:
            ex.hide_render = False
        bpy.context.view_layer.update()
        render_still_safe(scene)
        obj.hide_render = True
        for ex in extras:
            ex.hide_render = True

        manifest_items.append({
            **it,
            "png_relpath": f"pieces/{out_png.name}",
            "pixel_width": res_w,
            "pixel_height": res_h,
        })
        print(f"[Blender] Parça PNG kaydedildi: {out_png.name} ({res_w}x{res_h} | {lens_val:.0f}mm | {samples}s)", flush=True)

    manifest_path = out_dir / "pieces_manifest.json"
    manifest_path.write_text(json.dumps({"items": manifest_items}, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest_items, by_type


def compute_projected_bbox_ratios(scene: bpy.types.Scene, cam_obj: bpy.types.Object, objects: list[bpy.types.Object]) -> dict:
    """3D objelerin render görüntüsü üzerindeki üstten-aşağıya normalize edilmiş [0..1] kutusunu hesaplar."""
    bpy.context.view_layer.update()
    xs: list[float] = []
    ys: list[float] = []
    for obj in objects:
        for corner in obj.bound_box:
            co_world = obj.matrix_world @ Vector(corner)
            ndc = world_to_camera_view(scene, cam_obj, co_world)
            xs.append(float(ndc.x))
            # world_to_camera_view Y=0 taban, Y=1 tepe -> HTML SVG için top=0 altta=1'e çevir
            ys.append(float(1.0 - ndc.y))
    return {
        "x_min": round(min(xs), 5),
        "x_max": round(max(xs), 5),
        "y_min": round(min(ys), 5),
        "y_max": round(max(ys), 5),
        "y_mid": round((min(ys) + max(ys)) * 0.5, 5),
    }


def render_studio_doors(
    scene: bpy.types.Scene,
    doors: dict[str, tuple[bpy.types.Object, list[bpy.types.Object]]],
    out_dir: Path,
    res_w: int,
    res_h: int,
    samples: int,
    lens_mm: float = 80.0,
) -> dict:
    """Output A: Bembeyaz stüdyo fonda 4'lü teknik kapak sunumu (studio_doors.png + layout_coords.json)."""
    configure_render_engine(scene, samples=samples, prefer_cycles=True)
    _build_studio_hdri_world(scene)
    _configure_color_management(scene, look_name="None", exposure=0.0, view_transform="Standard")
    scene.render.film_transparent = False
    scene.render.use_freestyle = False
    scene.render.use_compositing = False

    # Kapak yerleşimi: Sol tarafta Boy Kapak (2.10m), sağ tarafta üstten alta Camlı, Çekmece, Standart Kapak
    boy_h = DOOR_SPECS["boy_kapak"]["height_mm"] / 1000.0
    std_h = DOOR_SPECS["standart_kapak"]["height_mm"] / 1000.0
    camli_h = DOOR_SPECS["camli_kapak"]["height_mm"] / 1000.0
    cek_h = DOOR_SPECS["cekmece"]["height_mm"] / 1000.0

    # Sağ sütunda üst = 2.10m, alt = 0.00m olacak şekilde simetrik dikey boşluk
    gap_v = (boy_h - (camli_h + cek_h + std_h)) * 0.5
    positions = {
        "boy_kapak": (-0.36, 0.0, 0.0),
        "camli_kapak": (0.34, 0.0, std_h + gap_v + cek_h + gap_v),
        "cekmece": (0.34, 0.0, std_h + gap_v),
        "standart_kapak": (0.34, 0.0, 0.0),
    }
    for key, (obj, _extras) in doors.items():
        obj.location = positions[key]

    _ensure_studio_grazing_area_rig(boy_h * 0.5, boy_h)

    lens_val = max(50.0, min(85.0, float(lens_mm or 80.0)))
    cam_data = bpy.data.cameras.new("StudioTelephotoCam")
    cam_data.type = "PERSP"
    cam_data.lens = lens_val
    cam_data.sensor_fit = "AUTO"
    cam_data.sensor_width = 36.0
    cam_obj = bpy.data.objects.new("StudioTelephotoCam", cam_data)
    view_w = 2.55
    view_h = view_w * (res_h / max(1, res_w))
    sensor_h_eff = 36.0 if res_h >= res_w else 36.0 * (res_h / max(1, res_w))
    sensor_w_eff = 36.0 * (res_w / max(1, res_h)) if res_h >= res_w else 36.0
    cam_dist = max(view_w * (lens_val / sensor_w_eff), view_h * (lens_val / sensor_h_eff))
    cam_obj.location = (0.02, -cam_dist, boy_h * 0.5)
    cam_obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    bpy.context.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    out_png = out_dir / "studio_doors.png"
    scene.render.resolution_x = res_w
    scene.render.resolution_y = res_h
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "8"
    if hasattr(scene.render.image_settings, "compression"):
        scene.render.image_settings.compression = 15
    scene.render.filepath = str(out_png)
    render_still_safe(scene)

    coords = {"image_width": res_w, "image_height": res_h, "pieces": {}}
    for key, (obj, _extras) in doors.items():
        coords["pieces"][key] = compute_projected_bbox_ratios(scene, cam_obj, [obj])

    coords_path = out_dir / "layout_coords.json"
    coords_path.write_text(json.dumps(coords, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[Blender] Output A kaydedildi: {out_png}")
    return coords


def extract_door_slots_from_mask_png(mask_path: str) -> tuple[int, int, list[dict]]:
    """Açık mutfak maskesi (mask.png) içindeki beyaz dolap dikdörtgenlerini otomatik algılar."""
    img = bpy.data.images.load(mask_path, check_existing=True)
    w, h = img.size[0], img.size[1]
    pixels = np.array(img.pixels[:], dtype=np.float32).reshape((h, w, 4))
    # Blender pixel satırları alttan üste sıralıdır; üstten aşağıya çevir
    gray = np.flipud(pixels[:, :, 0])

    # Hız için ölçeklenebilir ızgara üzerinde bağlı bileşen analizi
    ds = max(1, min(w, h) // 256)
    small = gray[::ds, ::ds] > 0.55
    sh, sw = small.shape
    visited = np.zeros_like(small, dtype=bool)
    slots: list[dict] = []

    for r in range(sh):
        for c in range(sw):
            if not small[r, c] or visited[r, c]:
                continue
            q = deque([(r, c)])
            visited[r, c] = True
            r_min = r_max = r
            c_min = c_max = c
            area = 0
            while q:
                cr, cc = q.popleft()
                area += 1
                if cr < r_min:
                    r_min = cr
                if cr > r_max:
                    r_max = cr
                if cc < c_min:
                    c_min = cc
                if cc > c_max:
                    c_max = cc
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nr, nc = cr + dr, cc + dc
                    if 0 <= nr < sh and 0 <= nc < sw and small[nr, nc] and not visited[nr, nc]:
                        visited[nr, nc] = True
                        q.append((nr, nc))

            if area < 12:
                continue
            x0, x1 = c_min / sw, (c_max + 1) / sw
            y0, y1 = r_min / sh, (r_max + 1) / sh
            bw = x1 - x0
            bh = y1 - y0
            aspect = bw / max(1e-6, bh)
            if bh > 0.45 and bh > bw * 1.8:
                piece = "boy_kapak"
            elif aspect >= 1.5:
                piece = "cekmece"
            elif y0 < 0.36:
                piece = "camli_kapak"
            else:
                piece = "standart_kapak"
            slots.append({"x": x0, "y": y0, "w": bw, "h": bh, "piece": piece})

    slots.sort(key=lambda s: (round(s["y"], 2), round(s["x"], 2)))
    return w, h, slots


def pick_room_slot_source(
    slot: dict,
    slot_idx: int,
    all_slots: list[dict],
    by_type: dict[str, list[tuple[bpy.types.Object, list[bpy.types.Object]]]],
) -> tuple[bpy.types.Object, list[bpy.types.Object]] | None:
    """Mutfaktaki her kapak yuvasını kullanıcının yüklediği 9/11 varyasyonla en akıllı şekilde eşleştirir."""
    raw_role = str(slot.get("piece") or "standart_kapak").strip().lower()
    # Eğer şablonda eski sabit isim varsa kanonik role çevir
    role_aliases = {
        "boy_kapak": ("boy_kapak", "kapak", "standart_kapak"),
        "boy": ("boy_kapak", "kapak", "standart_kapak"),
        "camli_kapak": ("4karecam", "6karecam", "8karecam", "camli", "camli_kapak", "kapak", "standart_kapak"),
        "camli": ("4karecam", "6karecam", "8karecam", "camli", "camli_kapak", "kapak", "standart_kapak"),
        "4karecam": ("4karecam", "camli", "6karecam", "8karecam", "kapak"),
        "6karecam": ("6karecam", "4karecam", "8karecam", "camli", "kapak"),
        "8karecam": ("8karecam", "6karecam", "4karecam", "camli", "kapak"),
        "davlumbaz": ("davlumbaz", "kapak", "standart_kapak"),
        "dar_cekmece": ("dar_cekmece", "cekmece", "kapak"),
        "cekmece": ("cekmece", "dar_cekmece", "kapak"),
        "sag": ("sag", "kapak", "standart_kapak", "sol"),
        "sol": ("sol", "kapak", "standart_kapak", "sag"),
        "standart_kapak": ("kapak", "standart_kapak", "sag", "sol"),
        "kapak": ("kapak", "standart_kapak", "sag", "sol"),
    }

    # Eğer çekmece sığ ise (h < 0.065) ve kullanıcı dar_cekmece yüklediyse onu tercih et
    if raw_role == "cekmece" and float(slot.get("h", 0.1)) < 0.068 and "dar_cekmece" in by_type:
        candidates = ("dar_cekmece", "cekmece", "kapak")
    # Yan yana duran standart_kapak çiftinde hem sol hem sağ varsa sol->sol, sağ->sağ ata
    elif raw_role in {"standart_kapak", "kapak"} and ("sol" in by_type and "sag" in by_type):
        sx = float(slot.get("x", 0.5))
        sy = float(slot.get("y", 0.5))
        same_row_neighbors = [
            (j, s) for j, s in enumerate(all_slots)
            if j != slot_idx and abs(float(s.get("y", 0)) - sy) < 0.03 and str(s.get("piece", "")) in {"standart_kapak", "kapak", "sol", "sag"}
        ]
        has_right_neighbor = any(float(s.get("x", 0)) > sx for _, s in same_row_neighbors)
        has_left_neighbor = any(float(s.get("x", 0)) < sx for _, s in same_row_neighbors)
        if has_right_neighbor and not has_left_neighbor:
            candidates = ("sol", "kapak", "standart_kapak")
        elif has_left_neighbor and not has_right_neighbor:
            candidates = ("sag", "kapak", "standart_kapak")
        else:
            candidates = role_aliases.get(raw_role, ("kapak",))
    else:
        candidates = role_aliases.get(raw_role, (raw_role, "kapak", "standart_kapak"))

    for cand in candidates:
        lst = by_type.get(cand)
        if lst:
            return lst[0]
    for lst in by_type.values():
        if lst:
            return lst[0]
    return None


def build_template_door_meshes(
    by_type: dict[str, list[tuple[bpy.types.Object, list[bpy.types.Object]]]],
    room_assets: dict,
) -> tuple[int, int, list[bpy.types.Object]]:
    """Mutfak şablonunun _layout.json veya _mask.png koordinatlarına göre kapakları 3B sahneye dizer."""
    layout_path = room_assets.get("layout_path", "")
    mask_path = room_assets.get("mask_path", "")
    map_w, map_h = CONTROL_MAP_SETTINGS["width"], CONTROL_MAP_SETTINGS["height"]
    slots: list[dict] = []

    if layout_path and Path(layout_path).exists():
        data = json.loads(Path(layout_path).read_text(encoding="utf-8-sig"))
        map_w = int(data.get("image_width", map_w))
        map_h = int(data.get("image_height", map_h))
        slots = list(data.get("slots", []))
    elif mask_path and Path(mask_path).exists():
        map_w, map_h, slots = extract_door_slots_from_mask_png(mask_path)

    if not slots:
        slots = [
            {"x": 0.08, "y": 0.12, "w": 0.14, "h": 0.72, "piece": "boy_kapak"},
            {"x": 0.25, "y": 0.12, "w": 0.18, "h": 0.28, "piece": "camli_kapak"},
            {"x": 0.45, "y": 0.12, "w": 0.18, "h": 0.28, "piece": "camli_kapak"},
            {"x": 0.65, "y": 0.12, "w": 0.18, "h": 0.28, "piece": "camli_kapak"},
            {"x": 0.25, "y": 0.56, "w": 0.28, "h": 0.08, "piece": "cekmece"},
            {"x": 0.55, "y": 0.56, "w": 0.28, "h": 0.08, "piece": "cekmece"},
            {"x": 0.25, "y": 0.66, "w": 0.18, "h": 0.24, "piece": "standart_kapak"},
            {"x": 0.45, "y": 0.66, "w": 0.18, "h": 0.24, "piece": "standart_kapak"},
            {"x": 0.65, "y": 0.66, "w": 0.18, "h": 0.24, "piece": "standart_kapak"},
        ]

    # Kamera düzlemi: Ortografik X ∈ [-aspect/2, +aspect/2], Z ∈ [-0.5, +0.5] (1.0 birim yüksekliğinde sanal duvar)
    aspect = map_w / max(1, map_h)
    placed: list[bpy.types.Object] = []

    # Ön plan ada / alt dolapların arka duvar kapaklarıyla aynı Y düzleminde Z-fighting (siyah kare) yapmasını önle
    fg_flags = [False] * len(slots)
    for i, a in enumerate(slots):
        ax0, ay0, ax1, ay1 = float(a["x"]), float(a["y"]), float(a["x"]) + float(a["w"]), float(a["y"]) + float(a["h"])
        for j, b in enumerate(slots):
            if i == j:
                continue
            bx0, by0, bx1, by1 = float(b["x"]), float(b["y"]), float(b["x"]) + float(b["w"]), float(b["y"]) + float(b["h"])
            if min(ax1, bx1) - max(ax0, bx0) > 0.002 and min(ay1, by1) - max(ay0, by0) > 0.002:
                if ay1 > by1 + 0.002 or (abs(ay1 - by1) <= 0.002 and i > j):
                    fg_flags[i] = True

    for idx, sl in enumerate(slots):
        piece_key = str(sl.get("piece", "standart_kapak")).strip().lower()
        is_vitrine = piece_key in {"camli_kapak", "camli", "4karecam", "6karecam", "8karecam"} or bool(sl.get("vitrine_frame_only"))
        # Eğer kullanıcı camlı STL yüklediyse doğrudan o modeli kullan ve üzerine kare blok/kesim atma
        has_uploaded_glazed = any(k in by_type for k in ("camli", "camli_kapak", "4karecam", "6karecam", "8karecam"))
        if is_vitrine and not has_uploaded_glazed:
            picked = (
                by_type.get("kapak", [None])[0]
                or by_type.get("standart_kapak", [None])[0]
                or pick_room_slot_source(sl, idx, slots, by_type)
            )
            should_carve_glazed = True
        else:
            picked = pick_room_slot_source(sl, idx, slots, by_type)
            should_carve_glazed = False
        if not picked:
            continue
        src_obj, _ = picked

        # Bitişik kapaklar arasında ~2mm doğal derz boşluğu bırak
        gap = 0.0022
        target_w = max(0.02, float(sl["w"]) * aspect - gap)
        target_h = max(0.02, float(sl["h"]) - gap)
        target_d = 0.065 if piece_key == "davlumbaz" else 0.018

        cx = (float(sl["x"]) + float(sl["w"]) * 0.5 - 0.5) * aspect
        cz_bottom = 0.5 - (float(sl["y"]) + float(sl["h"])) + gap * 0.5
        slot_y = -0.028 if fg_flags[idx] else 0.0

        base_mat = src_obj.data.materials[0] if src_obj.data.materials else None
        clone_obj, _extras = clone_and_resize_door(
            src_obj,
            target_w,
            target_h,
            target_d,
            f"RoomSlot_{idx}_{piece_key}",
            preserve_frame_9slice=(piece_key != "davlumbaz"),
            make_glazed=should_carve_glazed,
            variation_type="6karecam" if piece_key == "6karecam" else ("4karecam" if piece_key == "4karecam" else "camli"),
            door_mat=base_mat,
            insert_pane=False,
        )
        if base_mat is not None:
            clone_obj.data.materials.clear()
            clone_obj.data.materials.append(base_mat)
        clone_obj.location = (cx, slot_y, cz_bottom)
        if sl.get("rot_z_deg"):
            clone_obj.rotation_euler = (0.0, 0.0, math.radians(float(sl["rot_z_deg"])))
        placed.append(clone_obj)
        placed.extend(_extras)

    return map_w, map_h, placed


def render_controlnet_maps(
    by_type: dict[str, list[tuple[bpy.types.Object, list[bpy.types.Object]]]],
    meta: dict,
    out_dir: Path,
    samples: int = 32,
    only_doors_rgba: bool = False,
) -> None:
    """Output B: Mutfak şablonuna milimetrik hizalı 3B kapak katmanı (kitchen_doors_rgba.png),
    ControlNet Z-Depth (depth_map.png) ve Freestyle Canny (canny_map.png) üretir."""
    room_assets = meta.get("room_assets") or {}

    _clear_lights_and_cameras()

    # Stüdyo varyasyon objelerini gizle (yalnızca mutfak slot klonları görünecek)
    for lst in by_type.values():
        for obj, extras in lst:
            obj.hide_render = True
            for ex in extras:
                ex.hide_render = True

    scene = bpy.context.scene
    map_w, map_h, placed = build_template_door_meshes(by_type, room_assets)
    if not placed:
        print("[Blender] Mutfak sahnesi için 3D kapak bulunamadı, ön-giydirme atlandı.")
        return
    aspect = map_w / max(1, map_h)

    cam_data = bpy.data.cameras.new("ControlNetOrthoCam")
    cam_data.type = "ORTHO"
    cam_data.sensor_fit = "HORIZONTAL"
    cam_data.ortho_scale = aspect
    cam_obj = bpy.data.objects.new("ControlNetOrthoCam", cam_data)
    cam_obj.location = (0.0, -2.0, 0.0)
    cam_obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    bpy.context.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    scene.render.resolution_x = map_w
    scene.render.resolution_y = map_h
    scene.render.resolution_percentage = 100
    scene.render.use_compositing = False
    scene.render.use_freestyle = False
    bpy.context.view_layer.use_freestyle = False

    # ── 0. 3B ÖN-GİYDİRME KATMANI (kitchen_doors_rgba.png) ───────────────────
    # Gerçek renk/yüzey PBR materyali + doğal showroom ışığı ile şeffaf PNG (cam içi açık kalır!)
    configure_render_engine(scene, samples=max(16, min(32, int(samples))), prefer_cycles=True)
    room_world = bpy.data.worlds.new("ShowroomDoorWorld")
    rw_nt = ensure_node_tree(room_world)
    rw_nt.nodes.clear()
    nw_light = neutral_studio_light_linear_rgb(float(STUDIO_RENDER_SETTINGS.get("studio_light_kelvin", 6500.0)))
    rw_bg = rw_nt.nodes.new("ShaderNodeBackground")
    rw_bg.inputs[0].default_value = (nw_light[0], nw_light[1], nw_light[2], 1.0)
    rw_bg.inputs[1].default_value = 0.24
    rw_out = rw_nt.nodes.new("ShaderNodeOutputWorld")
    rw_nt.links.new(rw_bg.outputs[0], rw_out.inputs[0])
    scene.world = room_world

    def add_room_light(name: str, loc: tuple, rot_deg: tuple, energy: float, size: float, color=nw_light):
        ldata = bpy.data.lights.new(name=name, type="AREA")
        ldata.energy = energy
        ldata.size = size
        ldata.color = color
        if hasattr(ldata, "use_temperature"):
            ldata.use_temperature = False
        lobj = bpy.data.objects.new(name, ldata)
        lobj.location = loc
        lobj.rotation_euler = tuple(math.radians(a) for a in rot_deg)
        bpy.context.collection.objects.link(lobj)

    add_room_light("Room_Key_RightWindow", (1.6, -1.6, 0.65), (72, 0, 44), 38.0, 1.3, nw_light)
    add_room_light("Room_Fill_Left", (-1.8, -1.8, 0.15), (84, 0, -42), 18.0, 1.8, nw_light)
    add_room_light("Room_Top_Ceiling", (0.0, -0.9, 1.8), (30, 0, 0), 16.0, 1.6, nw_light)

    _configure_color_management(scene, look_name="None", exposure=0.0, view_transform="Standard")
    scene.render.film_transparent = True
    doors_rgba_path = out_dir / "kitchen_doors_rgba.png"
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.filepath = str(doors_rgba_path)
    render_still_safe(scene)
    print(f"[Blender] Output B0 (3D Mutfak Kapak Katmanı) kaydedildi: {doors_rgba_path}")

    if only_doors_rgba:
        print("[Blender] Gemini API modu aktif — Depth/Canny harita renderları hızlandırma için atlandı.")
        return

    # B0 ışıklarını kaldır, Depth ve Canny için saf siyah dünya kur
    for obj in list(bpy.data.objects):
        if obj.type == "LIGHT":
            bpy.data.objects.remove(obj, do_unlink=True)

    scene.render.film_transparent = False
    world = bpy.data.worlds.new("BlackMapWorld")
    bw_nt = ensure_node_tree(world)
    bw_nt.nodes.clear()
    bg = bw_nt.nodes.new("ShaderNodeBackground")
    bg.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
    bg.inputs[1].default_value = 0.0
    bw_out = bw_nt.nodes.new("ShaderNodeOutputWorld")
    bw_nt.links.new(bg.outputs[0], bw_out.inputs[0])
    scene.world = world

    # ── 1. Z-DEPTH HARİTASI (depth_map.png) ──────────────────────────────────
    # Blender 4.x ve 5.x+ compositor farklarından tamamen bağımsız, pürüzsüz Shader Z-Depth render
    configure_render_engine(scene, samples=8, prefer_cycles=True)
    scene.render.use_freestyle = False
    scene.render.use_compositing = False
    bpy.context.view_layer.use_freestyle = False

    bmin_all = [world_bounds(p)[0].y for p in placed]
    bmax_all = [world_bounds(p)[1].y for p in placed]
    near_y = min(bmin_all) if bmin_all else -0.02
    far_y = max(bmax_all) if bmax_all else 0.0
    if abs(far_y - near_y) < 1e-5:
        far_y = near_y + 0.01

    depth_mat = bpy.data.materials.new("ControlNetDepthShader")
    dnt = ensure_node_tree(depth_mat)
    dnt.nodes.clear()
    geom = dnt.nodes.new("ShaderNodeNewGeometry")
    sep = dnt.nodes.new("ShaderNodeSeparateXYZ")
    mr = dnt.nodes.new("ShaderNodeMapRange")
    mr.clamp = True
    mr.inputs["From Min"].default_value = near_y - 0.001
    mr.inputs["From Max"].default_value = far_y + 0.002
    mr.inputs["To Min"].default_value = 1.0
    mr.inputs["To Max"].default_value = 0.25
    em_d = dnt.nodes.new("ShaderNodeEmission")
    em_d.inputs["Strength"].default_value = 1.0
    out_d = dnt.nodes.new("ShaderNodeOutputMaterial")

    dnt.links.new(geom.outputs["Position"], sep.inputs["Vector"])
    dnt.links.new(sep.outputs["Y"], mr.inputs["Value"])
    dnt.links.new(mr.outputs["Result"], em_d.inputs["Color"])
    dnt.links.new(em_d.outputs["Emission"], out_d.inputs["Surface"])

    for p in placed:
        p.data.materials.clear()
        p.data.materials.append(depth_mat)

    scene.view_settings.view_transform = "Raw"
    scene.view_settings.look = "None"
    depth_path = out_dir / "depth_map.png"
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.filepath = str(depth_path)
    render_still_safe(scene)
    print(f"[Blender] Output B1 (Depth) kaydedildi: {depth_path}")

    # ── 2. FREESTYLE / CANNY KENAR HARİTASI (canny_map.png) ──────────────────
    black_mat = bpy.data.materials.new("PureBlackHoldout")
    black_nt = ensure_node_tree(black_mat)
    black_nt.nodes.clear()
    em = black_nt.nodes.new("ShaderNodeEmission")
    em.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
    em.inputs[1].default_value = 0.0
    out_node = black_nt.nodes.new("ShaderNodeOutputMaterial")
    black_nt.links.new(em.outputs[0], out_node.inputs[0])

    for p in placed:
        p.data.materials.clear()
        p.data.materials.append(black_mat)

    try:
        scene.view_settings.view_transform = "AgX"
        try:
            scene.view_settings.look = "AgX - Medium High Contrast"
        except Exception:
            scene.view_settings.look = "None"
    except Exception:
        scene.view_settings.view_transform = "Standard"
        scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.32
    scene.render.use_compositing = False
    scene.render.use_freestyle = True
    view_layer = bpy.context.view_layer
    view_layer.use_freestyle = True
    fs = view_layer.freestyle_settings
    fs.crease_angle = math.radians(158.0)
    while len(fs.linesets) > 0:
        fs.linesets.remove(fs.linesets[0])
    ls = fs.linesets.new("CatalogCannyLines")
    ls.select_silhouette = True
    ls.select_border = True
    ls.select_crease = True
    ls.select_contour = True
    ls.select_external_contour = True
    ls.linestyle.color = (1.0, 1.0, 1.0)
    ls.linestyle.thickness = 1.6
    ls.linestyle.alpha = 1.0

    canny_path = out_dir / "canny_map.png"
    scene.render.filepath = str(canny_path)
    render_still_safe(scene)
    print(f"[Blender] Output B2 (Canny) kaydedildi: {canny_path}")


def main() -> None:
    args = parse_args()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = json.loads(Path(args.series_json).read_text(encoding="utf-8-sig"))

    tuning = None
    if args.tuning_json and Path(args.tuning_json).exists():
        try:
            tuning = json.loads(Path(args.tuning_json).read_text(encoding="utf-8-sig"))
            print(f"[Blender] Claude Tuning JSON yüklendi: {args.tuning_json}", flush=True)
        except Exception as exc:
            print(f"[Blender] Tuning JSON okunamadı, varsayılan ışık kullanılıyor: {exc}", flush=True)

    scene = reset_scene("StudioScene")
    _manifest_items, by_type = prepare_and_render_variation_items(
        scene,
        meta,
        out_dir,
        args.samples,
        max_px=args.max_px,
        lens_mm=args.lens_mm,
        tuning=tuning,
        probe_only=bool(args.probe_only),
    )

    if args.probe_only:
        print("[Blender] Probe-only geçişi tamamlandı (mutfak haritaları atlandı).", flush=True)
        return

    tpl_type = str(meta.get("template_type") or "A").upper()
    items = list(meta.get("items") or [])
    has_ready_hood = bool(meta.get("hood_image_path") and Path(meta["hood_image_path"]).exists())
    default_needs = (tpl_type == "A" and len(items) >= 4) or (tpl_type == "C" and not has_ready_hood)
    needs_kitchen = bool(meta.get("needs_kitchen_scene")) if "needs_kitchen_scene" in meta else default_needs
    if needs_kitchen and by_type and not bool(args.skip_kitchen_maps):
        render_controlnet_maps(by_type, meta, out_dir, samples=args.samples, only_doors_rgba=bool(args.only_doors_rgba))
    else:
        print(f"[Blender] Şablon {tpl_type} ({len(items)} parça): Yalnızca stüdyo parça render'ları üretildi.")


if __name__ == "__main__":
    main()
