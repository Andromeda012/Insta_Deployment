#!/usr/bin/env python3
"""Global Kapak Katalog Fabrikası — Ana Uçtan Uca Orkestratör CLI.

Kullanım:
  python run_catalog_pipeline.py
  python run_catalog_pipeline.py --series GKM-101_Ozel-Seri-1 --force
  python run_catalog_pipeline.py --skip-comfy   # Sadece Blender + HTML-to-PDF testi
  python run_catalog_pipeline.py --only-pdf     # Mevcut renderlardan PDF birleştirir
"""

from __future__ import annotations

import argparse
import glob
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import (
    AI_ENGINE_DEFAULT,
    BLENDER_SEARCH_PATHS,
    COMFY_PRINT_ENHANCE_CONFIG,
    INPUT_DIR,
    MERGED_PDF_NAME,
    MIN_VARIATIONS_FOR_KITCHEN_PAGE,
    OUTPUT_DIR,
    SCRIPTS_DIR,
    STUDIO_RENDER_SETTINGS,
    discover_room_templates,
)
from utils.series_loader import canonical_template_type, resolve_series_metadata, scan_input_series


def ensure_runtime_packages(need_merge: bool = False) -> None:
    """Pillow, numpy, requests, playwright (ve birleştirme gerekirse pypdf) eksikse otomatik kurar."""
    checks = [
        ("PIL", "Pillow"),
        ("numpy", "numpy"),
        ("requests", "requests"),
        ("playwright", "playwright"),
    ]
    if need_merge:
        checks.append(("pypdf", "pypdf"))
    missing = []
    for mod, pkg in checks:
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    if missing:
        print(f"[Sistem] Eksik Python paketleri otomatik kuruluyor: {', '.join(missing)}...")
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q", *missing],
            check=True,
        )


def find_blender_executable(override_path: str | None = None) -> str:
    if override_path:
        p = Path(override_path)
        if p.exists():
            return str(p)
        raise FileNotFoundError(f"Belirtilen Blender çalıştırıcısı bulunamadı: {override_path}")

    on_path = shutil.which("blender")
    if on_path:
        return on_path

    for cand in BLENDER_SEARCH_PATHS:
        if cand and Path(cand).exists():
            return cand

    # Program Files + C:\ComfyUI\blender altında dinamik wildcard arama (ör. Blender 4.x / 5.x / portable)
    for pattern in (
        r"C:\ComfyUI\blender\*\blender.exe",
        r"C:\ComfyUI\blender\blender.exe",
        r"C:\Program Files\Blender Foundation\Blender*\blender.exe",
        r"D:\Program Files\Blender Foundation\Blender*\blender.exe",
    ):
        matches = sorted(glob.glob(pattern), reverse=True)
        if matches:
            return matches[0]

    raise FileNotFoundError(
        "Blender bulunamadı! Lütfen Blender 4.x/5.x kurun veya '--blender-path' / BLENDER_EXE ayarlayın."
    )


def run_blender_stage(
    blender_exe: str,
    series_json_path: Path,
    out_dir: Path,
    samples: int,
    max_px: int = 2400,
    lens_mm: float = 135.0,
    only_doors_rgba: bool = False,
    skip_kitchen_maps: bool = False,
) -> None:
    script = SCRIPTS_DIR / "blender_render.py"
    cmd = [
        blender_exe,
        "--background",
        "--python-exit-code",
        "1",
        "--python",
        str(script),
        "--",
        "--series-json",
        str(series_json_path),
        "--out-dir",
        str(out_dir),
        "--samples",
        str(samples),
        "--max-px",
        str(max_px),
        "--lens-mm",
        str(lens_mm),
    ]
    if only_doors_rgba:
        cmd.append("--only-doors-rgba")
    if skip_kitchen_maps:
        cmd.append("--skip-kitchen-maps")
    print(f"[Blender] Çalıştırılıyor: {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def build_kitchen_precomposite(meta: dict, series_out: Path) -> None:
    """Blender'ın ürettiği şeffaf 3B kapakları (kitchen_doors_rgba.png) doğrudan mutfak şablonuna
    yumuşak temas gölgesiyle giydirir (kitchen_precomp.png) ve hassas kapak maskesini (door_mask.png) üretir."""
    from PIL import Image, ImageChops, ImageFilter

    doors_rgba_path = series_out / "kitchen_doors_rgba.png"
    room_path = Path((meta.get("room_assets") or {}).get("image_path", ""))
    if not doors_rgba_path.exists() or not room_path.exists():
        return

    base = Image.open(room_path).convert("RGBA")
    doors = Image.open(doors_rgba_path).convert("RGBA")
    if doors.size != base.size:
        doors = doors.resize(base.size, Image.Resampling.LANCZOS)

    # Ön plandaki mermer ada tablası vb. engellerin üstüne kapak taşmasını piksel düzeyinde maskele (fg_occluders)
    layout_path = Path((meta.get("room_assets") or {}).get("layout_path", ""))
    if layout_path.exists():
        try:
            ldata = json.loads(layout_path.read_text(encoding="utf-8-sig"))
            occluders = ldata.get("fg_occluders") or []
            if occluders:
                from PIL import ImageDraw
                bw, bh = base.size
                alpha_edit = doors.getchannel("A")
                adraw = ImageDraw.Draw(alpha_edit)
                for occ in occluders:
                    ox1 = int(round(float(occ["x"]) * bw))
                    oy1 = int(round(float(occ["y"]) * bh))
                    ox2 = int(round((float(occ["x"]) + float(occ["w"])) * bw))
                    oy2 = int(round((float(occ["y"]) + float(occ["h"])) * bh))
                    adraw.rectangle([ox1, oy1, ox2, oy2], fill=0)
                doors.putalpha(alpha_edit)
        except Exception:
            pass

    alpha = doors.getchannel("A")
    # 1. Hassas 3B kapak maskesi (camlı kapakların içi SİYAH kalır -> raflar %100 korunur!)
    door_mask_path = series_out / "door_mask.png"
    alpha.convert("L").save(door_mask_path, format="PNG")

    # 2. Doğal temas gölgesi (ambient occlusion / drop shadow) ile ön-giydirme
    shadow_alpha = alpha.filter(ImageFilter.GaussianBlur(radius=4))
    shadow_alpha = shadow_alpha.point(lambda v: int(v * 0.34))
    shadow_layer = Image.new("RGBA", base.size, (18, 16, 14, 0))
    shifted_shadow = ImageChops.offset(shadow_alpha, 2, 3)
    shadow_layer.putalpha(shifted_shadow)

    composed = Image.alpha_composite(base, shadow_layer)
    composed = Image.alpha_composite(composed, doors)
    precomp_path = series_out / "kitchen_precomp.png"
    composed.convert("RGB").save(precomp_path, format="PNG", optimize=True)
    print(f"[PreComp] 3B mutfak ön-giydirme ve maske hazır: {precomp_path.name}, {door_mask_path.name}")


def merge_pdfs(pdf_paths: list[Path], merged_path: Path) -> None:
    if not pdf_paths:
        print("[MergePDF] Birleştirilecek seri PDF'i bulunamadı.")
        return
    try:
        from pypdf import PdfWriter
    except ImportError:
        try:
            from PyPDF2 import PdfWriter
        except ImportError:
            print("[Sistem] PDF birleştirme için pypdf kuruluyor...")
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pypdf"], check=True)
            from pypdf import PdfWriter

    writer = PdfWriter()
    for p in pdf_paths:
        if p.exists():
            writer.append(str(p))
    merged_path.parent.mkdir(parents=True, exist_ok=True)
    with open(merged_path, "wb") as f:
        writer.write(f)
    print(f"\n[BAŞARILI] Birleşik Katalog PDF hazır: {merged_path} ({len(pdf_paths)} seri)")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Global Kapak — Otomatik Kapak Katalog Fabrikası")
    parser.add_argument("--input-dir", default=str(INPUT_DIR))
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR))
    parser.add_argument("--series", default=None, help="Sadece belirli bir seri klasör adını işle")
    parser.add_argument("--blender-path", default=None, help="blender.exe yolu")
    parser.add_argument("--ai-engine", default=AI_ENGINE_DEFAULT, choices=["antigravity", "comfy", "gemini", "none"], help="Sahne üretim motoru (varsayılan: antigravity)")
    parser.add_argument("--agy-exe", default=None, help="Antigravity CLI (agy) çalıştırıcı yolu (opsiyonel)")
    parser.add_argument("--gemini-key", default=None, help="Gemini API Key (opsiyonel)")
    parser.add_argument("--comfy-url", default=None, help="ComfyUI API adresi (varsayılan http://127.0.0.1:8188)")
    parser.add_argument("--samples", type=int, default=None, help="Blender Cycles sample (önizleme: 128, final: 512)")
    parser.add_argument("--max-px", type=int, default=STUDIO_RENDER_SETTINGS.get("piece_max_px", 2400), help="Parça render uzun kenar piksel boyutu")
    parser.add_argument("--lens-mm", type=float, default=STUDIO_RENDER_SETTINGS.get("camera_lens_mm", 135.0), help="Telefoto kamera odak uzaklığı (mm)")
    parser.add_argument("--force", action="store_true", help="Mevcut çıktıları silmeden baştan üret")
    parser.add_argument("--skip-ai", action="store_true", help="AI sahne üretimini atla (yalnızca Blender + PDF)")
    parser.add_argument("--skip-comfy", action="store_true", help="Geriye dönük: AI sahne üretimini atla")
    parser.add_argument(
        "--skip-comfy-enhance",
        action="store_true",
        help="ComfyUI GPU stüdyo ışıklandırma ve baskı netliği yükseltme katmanlarını atla",
    )
    parser.add_argument("--only-pdf", action="store_true", help="Sadece HTML-to-PDF aşamasını ve sayfa önizlemelerini çalıştır")
    parser.add_argument("--skip-merge", action="store_true", help="Birleşik PDF oluşturma (yalnızca tekli model PDF'leri çıkar)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    ensure_runtime_packages(need_merge=not bool(args.skip_merge))
    from scripts.antigravity_generate import (
        AntigravityUnavailableError,
        is_white_studio_backdrop_image,
        run_antigravity_scene_generation,
    )
    from scripts.build_catalog import (
        build_series_catalog_pdf,
        load_active_layout,
        render_page1_preview_only,
        render_page1_textless_for_comfy,
    )
    from scripts.comfy_generate import (
        ComfyUnavailableError,
        apply_page1_3d_studio_shadows,
        run_comfy_page1_studio_relight,
        run_comfy_print_upscale,
    )
    from scripts.gemini_generate import GeminiQuotaError, run_gemini_scene_generation

    in_dir = Path(args.input_dir).resolve()
    out_root = Path(args.output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    ai_engine = str(args.ai_engine or AI_ENGINE_DEFAULT).lower()
    skip_ai = bool(args.skip_ai or args.skip_comfy or ai_engine == "none")
    comfy_enhance_enabled = (
        bool(COMFY_PRINT_ENHANCE_CONFIG.get("enable", True))
        and not bool(args.skip_comfy_enhance)
        and not skip_ai
    )
    page1_comfy_relight = bool(COMFY_PRINT_ENHANCE_CONFIG.get("enable_page1_relight", False)) and comfy_enhance_enabled
    page1_comfy_upscale = bool(COMFY_PRINT_ENHANCE_CONFIG.get("enable_page1_upscale", False)) and comfy_enhance_enabled
    print_target_px = int(COMFY_PRINT_ENHANCE_CONFIG.get("print_target_px", 2600))
    comfy_url = str(args.comfy_url or COMFY_PRINT_ENHANCE_CONFIG.get("server_url") or "http://127.0.0.1:8188")
    effective_samples = int(args.samples) if args.samples is not None else int(
        STUDIO_RENDER_SETTINGS["preview_samples"] if skip_ai else STUDIO_RENDER_SETTINGS["samples"]
    )

    rooms = discover_room_templates()
    series_dirs = scan_input_series(in_dir)
    if args.series:
        series_dirs = [d for d in series_dirs if d.name.lower() == args.series.lower()]

    if not series_dirs:
        print(f"[UYARI] {in_dir} altında .stl/.glb içeren seri klasörü bulunamadı.")
        return 1

    blender_exe = None
    if not args.only_pdf:
        blender_exe = find_blender_executable(args.blender_path)
        print(f"[Sistem] Blender: {blender_exe} | AI Motoru: {'Atlandı (Yalnız 3B + PDF)' if skip_ai else ai_engine.upper()}")
        print(f"[Sistem] Mutfak Stilleri: {[r['name'] for r in rooms]}")

    series_pdfs: list[Path] = []
    manifest: list[dict] = []

    for idx, sdir in enumerate(series_dirs):
        meta = resolve_series_metadata(sdir, series_index=idx, room_templates=rooms)
        series_out = out_root / meta["series_slug"]
        series_out.mkdir(parents=True, exist_ok=True)

        series_json = series_out / "series_resolved.json"
        series_json.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

        tpl_type = canonical_template_type(meta.get("template_type"))
        item_cnt = len(meta.get("items") or [])
        has_ready_hood = bool(meta.get("hood_image_path") and Path(meta["hood_image_path"]).exists())
        needs_kitchen = (
            bool(meta.get("needs_kitchen_scene"))
            if "needs_kitchen_scene" in meta
            else ((tpl_type in {"A1", "A2"} and item_cnt >= int(MIN_VARIATIONS_FOR_KITCHEN_PAGE)) or (tpl_type == "C1" and not has_ready_hood))
        )
        scene_tr = "Yatak Odası" if tpl_type == "A2" else ("Davlumbaz Mutfak" if tpl_type == "C1" else "Mutfak")

        print(
            f"\n=== [{idx + 1}/{len(series_dirs)}] {meta['model_code']} | Şablon {tpl_type} ({meta['layout_preset']}) "
            f"| {item_cnt} parça"
            + (f" | Sayfa: {meta['page_left_number']}{('-' + str(meta['page_right_number'])) if (tpl_type in {'A1', 'A2'} and needs_kitchen) else ''}" if int(meta.get("page_left_number") or 0) > 0 else "")
            + " ==="
        )
        if tpl_type in {"A1", "A2"} and not needs_kitchen:
            print(f"[Bilgi] Şablon {tpl_type}'de 4'ten az varyasyon ({item_cnt} adet) bulunduğu için 2. sayfa {scene_tr.lower()} üretilmeyecek (1 Kare Sayfa).")
        elif tpl_type == "A3":
            print("[Bilgi] Şablon A3 seçildi — mekan sahnesi olmadan 1 sayfa seri sunumu üretiliyor.")

        # 1. Blender Stüdyo Parça Render'ları (ve yalnız Comfy/Gemini gerekiyorsa eski mutfak katmanı)
        manifest_pieces = series_out / "pieces_manifest.json"
        doors_rgba_png = series_out / "kitchen_doors_rgba.png"
        precomp_png = series_out / "kitchen_precomp.png"
        depth_png = series_out / "depth_map.png"
        canny_png = series_out / "canny_map.png"
        page1_lit_png = series_out / "page1_studio_lit.png"
        page1_print_png = series_out / "page1_print.png"
        kitchen_png = series_out / "kitchen_scene.png"
        kitchen_print_png = series_out / "kitchen_print.png"
        skip_kitchen_maps = (ai_engine == "antigravity") or skip_ai or (not needs_kitchen)
        only_doors_rgba = (ai_engine != "comfy")

        if args.force and not args.only_pdf:
            for stale_file in (
                page1_lit_png,
                page1_print_png,
                kitchen_print_png,
                series_out / "page1_models_only.png",
                series_out / "page1_models_alpha.png",
            ):
                try:
                    stale_file.unlink(missing_ok=True)
                except Exception:
                    pass
            lit_pieces_dir = series_out / "pieces_lit"
            if lit_pieces_dir.exists():
                for old_lit in lit_pieces_dir.glob("*.png"):
                    try:
                        old_lit.unlink(missing_ok=True)
                    except Exception:
                        pass

        if not args.only_pdf:
            if skip_kitchen_maps:
                has_blender_done = manifest_pieces.exists()
            else:
                has_maps = True if only_doors_rgba else (depth_png.exists() and canny_png.exists())
                has_blender_done = manifest_pieces.exists() and (not needs_kitchen or (doors_rgba_png.exists() and has_maps))

            if args.force or not has_blender_done:
                run_blender_stage(
                    blender_exe,
                    series_json,
                    series_out,
                    effective_samples,
                    max_px=int(args.max_px),
                    lens_mm=float(args.lens_mm),
                    only_doors_rgba=only_doors_rgba,
                    skip_kitchen_maps=skip_kitchen_maps,
                )
                if needs_kitchen and not skip_kitchen_maps:
                    build_kitchen_precomposite(meta, series_out)
            else:
                if needs_kitchen and not skip_kitchen_maps and not precomp_png.exists():
                    build_kitchen_precomposite(meta, series_out)
                print("[Atlandı] Blender parça render'ları zaten mevcut.")

        # 1.5 Sayfa 1 Stüdyo Kompozisyonu — Saf Blender Cycles (~301 DPI / 27×26 cm) + Sağ-Üst Işığa Uyumlu Sol-Alt 3B Duvar Gölgesi
        # (ComfyUI Sayfa 1 ışıklandırması varsayılan olarak kapalıdır; tüm parçalar Blender'dan %100 özdeş çıkar)
        active_bg_hex = str(load_active_layout(meta).get("background_color") or "#F5F4F0")
        if not args.only_pdf:
            if args.force or not page1_lit_png.exists():
                if page1_comfy_relight:
                    print("\n[Katman 1 — Opsiyonel ComfyUI] Parça bazlı ComfyUI ışıklandırma ve 3B gölge uygulanıyor...")
                    try:
                        run_comfy_page1_studio_relight(series_json, series_out, server_url=comfy_url)
                    except (ComfyUnavailableError, Exception) as cexc:
                        print(f"[UYARI-COMFY] Parça bazlı ComfyUI atlandı, saf Blender + 3B gölge uygulanıyor: {cexc}")
                        raw_m, raw_a = render_page1_textless_for_comfy(
                            series_json,
                            series_out,
                            prefer_lit_pieces=False,
                            target_px=print_target_px,
                        )
                        apply_page1_3d_studio_shadows(raw_m, raw_a, page1_lit_png, bg_hex=active_bg_hex)
                else:
                    print(f"\n[Sayfa 1 — Saf Blender Cycles + 27×26 cm 3B Duvar Gölgesi] ComfyUI olmadan doğrudan {print_target_px}px baskı katmanı hazırlanıyor...")
                    try:
                        raw_m, raw_a = render_page1_textless_for_comfy(
                            series_json,
                            series_out,
                            prefer_lit_pieces=False,
                            target_px=print_target_px,
                        )
                        apply_page1_3d_studio_shadows(raw_m, raw_a, page1_lit_png, bg_hex=active_bg_hex)
                        if not page1_comfy_upscale:
                            page1_print_png.unlink(missing_ok=True)
                    except Exception as s_exc:
                        print(f"[UYARI] Sayfa 1 3B gölge katmanı atlandı: {s_exc}")
            else:
                print(f"[Atlandı] Saf Blender 3B gölgeli Sayfa 1 zaten mevcut: {page1_lit_png.name}")

        # 2. Sayfa 2 Mutfak Sahnesi (Varsayılan: Antigravity CLI ile Sayfa 1'den sıfırdan mutfak üretimi)
        if kitchen_png.exists() and is_white_studio_backdrop_image(kitchen_png):
            print("[Sistem] Eski hatalı Sayfa 2 (beyaz stüdyo görseli) tespit edilip temizlendi; mutfak yeniden üretilecek.")
            kitchen_png.unlink(missing_ok=True)
            kitchen_print_png.unlink(missing_ok=True)
        if kitchen_print_png.exists() and is_white_studio_backdrop_image(kitchen_print_png):
            kitchen_print_png.unlink(missing_ok=True)

        if needs_kitchen and not args.only_pdf and not skip_ai:
            if args.force or not kitchen_png.exists():
                if ai_engine == "antigravity":
                    render_page1_preview_only(series_json, series_out)
                    try:
                        run_antigravity_scene_generation(
                            series_json,
                            series_out,
                            agy_exe_override=args.agy_exe,
                            force=bool(args.force),
                        )
                    except (AntigravityUnavailableError, Exception) as aexc:
                        print(f"[UYARI-AGY] {aexc}")
                        if kitchen_png.exists() and kitchen_png.stat().st_size > 512:
                            print("[Bilgi] Önceki sağlam Antigravity mutfak görseli korundu (üzerine yazılmadı).")
                        else:
                            print("[Yedek] Antigravity CLI görseli oluşturulamadı; yedek arka plan ile Kare PDF derleniyor.")
                elif ai_engine == "gemini":
                    try:
                        run_gemini_scene_generation(series_json, series_out, api_key_override=args.gemini_key, force=bool(args.force))
                    except GeminiQuotaError as qexc:
                        if precomp_png.exists():
                            print(f"[UYARI-GEMINI-429] {qexc}")
                            print("[Yedek] Blender 3B mutfak ön-giydirme sahnesi (kitchen_precomp.png) ile Kare PDF oluşturuluyor...")
                        else:
                            raise
                else:
                    from scripts.comfy_generate import run_comfy_scene_generation
                    try:
                        run_comfy_scene_generation(series_json, series_out, args.comfy_url)
                    except (ComfyUnavailableError, Exception) as cexc:
                        if precomp_png.exists():
                            print(f"[UYARI-COMFY] {cexc}")
                            print("[Yedek] ComfyUI/Flux erişilemediği için Blender 3B ön-giydirme sahnesi (kitchen_precomp.png) ile Kare PDF oluşturuldu.")
                        else:
                            raise
            else:
                print(f"[Atlandı] {ai_engine.upper()} mutfak sahnesi zaten mevcut.")

        # 2.5 Katman 2 — Baskı Netliği Yükseltme (Sayfa 1 doğrudan saf Blender 315 DPI; ComfyUI yalnız Sayfa 2 mekan görseli için opsiyonel)
        if not args.only_pdf and not skip_ai and comfy_enhance_enabled:
            if page1_comfy_upscale:
                print("\n[Katman 2 — Opsiyonel ComfyUI] Sayfa 1 baskı netliğine yükseltiliyor...")
                p1_alpha = series_out / "page1_models_alpha.png"
                p1_src = page1_lit_png if page1_lit_png.exists() else (series_out / "page1_models_only.png")
                if not p1_src.exists() or not p1_alpha.exists():
                    try:
                        raw_m, raw_a = render_page1_textless_for_comfy(series_json, series_out, target_px=print_target_px)
                        if not p1_src.exists():
                            p1_src = raw_m
                        p1_alpha = raw_a
                    except Exception as r_exc:
                        print(f"[UYARI-COMFY] Sayfa 1 yazısız tuval hazırlanamadı: {r_exc}")

                if p1_src.exists() and (args.force or not page1_print_png.exists()):
                    try:
                        run_comfy_print_upscale(
                            p1_src,
                            page1_print_png,
                            is_studio_white_page=True,
                            alpha_mask_path=p1_alpha if p1_alpha.exists() else None,
                            meta=meta,
                            server_url=comfy_url,
                        )
                    except (ComfyUnavailableError, Exception) as uexc1:
                        print(f"[UYARI-COMFY] Katman 2 (Sayfa 1 Baskı Yükseltme) atlandı: {uexc1}")

            hood_path = Path(meta["hood_image_path"]) if meta.get("hood_image_path") else None
            p2_src = None
            if needs_kitchen and kitchen_png.exists() and kitchen_png.stat().st_size > 512 and not is_white_studio_backdrop_image(kitchen_png):
                p2_src = kitchen_png
            elif tpl_type == "C1" and hood_path and hood_path.exists():
                p2_src = hood_path
            elif needs_kitchen and precomp_png.exists():
                p2_src = precomp_png

            if p2_src and p2_src.exists() and (args.force or not kitchen_print_png.exists()):
                print("\n[Katman 2 — ComfyUI GPU] Sayfa 2 mekan görseli 315 DPI baskı netliğine yükseltiliyor...")
                try:
                    run_comfy_print_upscale(
                        p2_src,
                        kitchen_print_png,
                        is_studio_white_page=False,
                        alpha_mask_path=None,
                        meta=meta,
                        server_url=comfy_url,
                    )
                except (ComfyUnavailableError, Exception) as uexc2:
                    print(f"[UYARI-COMFY] Katman 2 (Sayfa 2/Mutfak Baskı Yükseltme) atlandı: {uexc2}")

        # 3. Playwright HTML-to-PDF Kare Dizgi (210×210 mm, 315 DPI saf Blender görseli üstüne vektör yazı bindirme)
        pdf_path = series_out / f"{meta['series_slug']}.pdf"
        if args.force or not pdf_path.exists() or args.only_pdf:
            pdf_path = build_series_catalog_pdf(
                series_json,
                series_out,
                use_baked_enhance=True,
            )
        else:
            print(f"[Atlandı] Seri PDF'i zaten mevcut: {pdf_path.name}")

        # Tekli PDF arşiv klasörüne de kopyala (100+ model PDF'i tek klasörde hazır)
        flat_pdf_dir = out_root / "PDF_CIKTILARI"
        flat_pdf_dir.mkdir(parents=True, exist_ok=True)
        if pdf_path.exists():
            safe_code = re.sub(r'[\\/:*?"<>|,\s]+', "-", str(meta.get("model_code") or "")).strip("-")
            flat_name = f"{meta['series_slug']}.pdf" if tpl_type in {"B1", "B2", "B3", "C2", "D1", "E1"} else f"{safe_code}_{meta['series_slug']}.pdf"
            shutil.copyfile(pdf_path, flat_pdf_dir / flat_name)

        series_pdfs.append(pdf_path)
        manifest.append({
            "model_code": meta["model_code"],
            "series_name": meta["series_name"],
            "template_type": tpl_type,
            "layout_preset": meta["layout_preset"],
            "room_template": meta["room_template"],
            "pages": [meta["page_left_number"], meta["page_right_number"]] if (tpl_type in {"A1", "A2"} and needs_kitchen) else [meta["page_left_number"]],
            "pdf": str(pdf_path),
        })

    merged_pdf = out_root / MERGED_PDF_NAME
    if not args.skip_merge and len(series_pdfs) > 1:
        merge_pdfs(series_pdfs, merged_pdf)
    (out_root / "catalog_manifest.json").write_text(
        json.dumps({"merged_pdf": str(merged_pdf) if merged_pdf.exists() else "", "series": manifest}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
