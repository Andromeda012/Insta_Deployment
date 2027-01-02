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
import os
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
    CLAUDE_QA_CONFIG,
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
    tuning_json_path: Path | None = None,
    probe_only: bool = False,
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
    if tuning_json_path and tuning_json_path.exists():
        cmd.extend(["--tuning-json", str(tuning_json_path)])
    if probe_only:
        cmd.append("--probe-only")
    print(f"[Blender] Çalıştırılıyor: {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def auto_tune_blender_lighting(
    blender_exe: str,
    series_json: Path,
    series_out: Path,
    meta: dict,
    max_iters: int = 3,
    probe_samples: int = 64,
    probe_max_px: int = 900,
    lens_mm: float = 135.0,
    claude_api_key: str = "",
    claude_model: str = "",
) -> tuple[Path | None, dict, dict]:
    """Claude AI + CIELAB numarik probe döngüsü ile (en fazla 3 hızlı deneme) en iyi ışık ayarını bulur."""
    from scripts.claude_qa import (
        build_initial_tuning_for_series,
        clamp_tuning,
        has_claude_backend,
        load_cached_tuning,
        propose_blender_tuning,
        save_cached_tuning,
    )
    from scripts.mesh_analyzer import classify_color_lab, hex_to_lab, load_mesh_analysis, save_mesh_analysis, summarize_series_geometry
    from scripts.render_metrics import evaluate_probe_batch, save_render_metrics

    probe_dir = series_out / "_claude_probe"
    if probe_dir.exists():
        shutil.rmtree(probe_dir, ignore_errors=True)
    probe_dir.mkdir(parents=True, exist_ok=True)

    target_hex = str(meta.get("color_hex") or "#D8DCE0")
    finishes = meta.get("finishes") or {}
    cinfo = classify_color_lab(hex_to_lab(target_hex))
    fin_key = "parlak" if finishes.get("parlak") else ("hareli" if finishes.get("hareli") else "soft_touch")
    cache_path = Path(str(CLAUDE_QA_CONFIG.get("calibration_cache_file") or (ROOT_DIR / "calibration_cache.json")))

    # Eğer önceden mesh_analysis.json varsa direkt başlangıç prior + cache çek
    existing_mesh = load_mesh_analysis(series_out)
    init_mesh = existing_mesh or summarize_series_geometry([], meta)
    cur_tuning = build_initial_tuning_for_series(init_mesh, finishes)

    for depth_guess in (init_mesh.get("depth_class") or "medium_stepped", "deep_carved", "shallow_fluted"):
        guess_key = f"std|{cinfo['cache_l_bucket']}|{cinfo['cache_c_bucket']}|{fin_key}|{depth_guess}"
        cached = load_cached_tuning(cache_path, guess_key)
        if cached and float(cached.get("quality_score") or 0.0) >= 88.0:
            cur_tuning = clamp_tuning(cached["tuning"])
            print(f"[ClaudeQA-Cache] Benzer seri/renk kalibrasyonu bulundu ({guess_key}, skor={cached['quality_score']}): önden yüklendi.")
            break

    tuning_file = probe_dir / "render_tuning.json"
    best_score = -1.0
    best_tuning = dict(cur_tuning)
    mesh_summary: dict = existing_mesh or {}
    last_metrics: dict = {}
    backend_name = has_claude_backend(claude_api_key)

    print(
        f"\n[ClaudeQA-Aşama 2] Blender Oto-Işık & CIELAB Kalibrasyonu başlıyor "
        f"(motor={backend_name}, max_deneme={max_iters}, probe={probe_samples}s/{probe_max_px}px)..."
    )

    for step_idx in range(1, max(1, int(max_iters)) + 1):
        tuning_file.write_text(json.dumps(cur_tuning, ensure_ascii=False, indent=2), encoding="utf-8")
        run_blender_stage(
            blender_exe,
            series_json,
            probe_dir,
            probe_samples,
            max_px=probe_max_px,
            lens_mm=lens_mm,
            only_doors_rgba=True,
            skip_kitchen_maps=True,
            tuning_json_path=tuning_file,
            probe_only=True,
        )
        mesh_summary = load_mesh_analysis(probe_dir) or mesh_summary
        if mesh_summary:
            save_mesh_analysis(mesh_summary, series_out)

        manifest_p = probe_dir / "pieces_manifest.json"
        probe_items = json.loads(manifest_p.read_text(encoding="utf-8")).get("items", []) if manifest_p.exists() else []
        last_metrics = evaluate_probe_batch(
            probe_items,
            probe_dir,
            target_hex,
            mesh_summary=mesh_summary,
            finishes=finishes,
        )
        score = float(last_metrics.get("quality_score") or 0.0)
        print(
            f"[ClaudeQA-Probe {step_idx}/{max_iters}] skor={score:.1f}/100 | "
            f"dE00={last_metrics.get('avg_delta_e_00')} | dL={last_metrics.get('mean_dL')} | "
            f"parca_farki={last_metrics.get('cross_piece_dl_spread')} | rolyef={last_metrics.get('min_relief_dl')} | "
            f"sorunlar={last_metrics.get('issues') or 'yok'}"
        )

        if score > best_score:
            best_score = score
            best_tuning = dict(cur_tuning)

        if last_metrics.get("passed") and score >= 87.5:
            print(f"[ClaudeQA-Probe] Hedef kalite yakalandı ({score:.1f}/100) — final render'a geçiliyor.")
            break

        # Doğrulanan cache anahtarı varsa ve henüz denemediğimiz daha iyi bir kayıt duruyorsa dene
        exact_key = str(mesh_summary.get("cache_key") or "")
        if step_idx == 1 and exact_key:
            exact_cached = load_cached_tuning(cache_path, exact_key)
            if exact_cached and float(exact_cached.get("quality_score") or 0.0) > score + 4.0:
                cur_tuning = clamp_tuning(exact_cached["tuning"])
                print(f"[ClaudeQA-Cache] Tam 3B rölyef eşleşmesi ({exact_key}) uygulanıyor...")
                continue

        if step_idx < max_iters:
            prop = propose_blender_tuning(
                mesh_summary,
                last_metrics,
                cur_tuning,
                finishes=finishes,
                api_key=claude_api_key,
                model=claude_model,
            )
            cur_tuning = clamp_tuning(prop["tuning"])
            print(f"[ClaudeQA-Optimizasyon -> {prop['backend']}] {cur_tuning.get('reasoning', '')}")

    final_tuning_path = series_out / "render_tuning.json"
    final_tuning_path.write_text(json.dumps(best_tuning, ensure_ascii=False, indent=2), encoding="utf-8")
    if mesh_summary and mesh_summary.get("cache_key"):
        save_cached_tuning(cache_path, str(mesh_summary["cache_key"]), best_tuning, best_score)
    if last_metrics:
        save_render_metrics(last_metrics, series_out)
        prev_jpg = probe_dir / "probe_preview.jpg"
        if prev_jpg.exists():
            try:
                shutil.copy2(prev_jpg, series_out / "probe_preview.jpg")
            except Exception:
                pass

    return final_tuning_path, mesh_summary, last_metrics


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
    parser.add_argument("--claude-key", default=None, help="Anthropic Claude API Key (opsiyonel)")
    parser.add_argument("--skip-claude", action="store_true", help="Claude AI ışık oto-optimizasyon, derinlik kilidi ve Sayfa 2 denetimini atla")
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
        build_cnc_macro_reference_sheet,
        collect_reference_pieces,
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
    from scripts.claude_qa import audit_page2_scene, compile_antigravity_directives, has_claude_backend
    from scripts.mesh_analyzer import hex_to_lab, load_mesh_analysis, summarize_series_geometry
    from scripts.render_metrics import (
        calibrate_pieces_to_target_hex,
        color_lock_page2_to_page1,
        evaluate_probe_batch,
        save_render_metrics,
    )

    eff_claude_key = str(args.claude_key or os.environ.get("ANTHROPIC_API_KEY", "")).strip()
    if eff_claude_key:
        os.environ["ANTHROPIC_API_KEY"] = eff_claude_key
    claude_enabled = bool(CLAUDE_QA_CONFIG.get("enable", True)) and not bool(args.skip_claude)
    claude_model = str(CLAUDE_QA_CONFIG.get("model") or "")
    claude_fast_model = str(CLAUDE_QA_CONFIG.get("fast_model") or "")
    color_lock_enabled = bool(CLAUDE_QA_CONFIG.get("enable_page2_color_lock", True))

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
                series_out / "mesh_analysis.json",
                series_out / "render_metrics.json",
                series_out / "qa_report.json",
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

        winning_tuning_path: Path | None = (series_out / "render_tuning.json") if (series_out / "render_tuning.json").exists() else None
        mesh_summary: dict = load_mesh_analysis(series_out)
        final_metrics: dict = {}
        metrics_json_path = series_out / "render_metrics.json"
        if metrics_json_path.exists():
            try:
                final_metrics = json.loads(metrics_json_path.read_text(encoding="utf-8"))
            except Exception:
                final_metrics = {}

        if not args.only_pdf:
            if skip_kitchen_maps:
                has_blender_done = manifest_pieces.exists()
            else:
                has_maps = True if only_doors_rgba else (depth_png.exists() and canny_png.exists())
                has_blender_done = manifest_pieces.exists() and (not needs_kitchen or (doors_rgba_png.exists() and has_maps))

            if args.force or not has_blender_done:
                if claude_enabled and effective_samples >= 128:
                    try:
                        winning_tuning_path, mesh_summary, _probe_m = auto_tune_blender_lighting(
                            blender_exe=blender_exe,
                            series_json=series_json,
                            series_out=series_out,
                            meta=meta,
                            max_iters=int(CLAUDE_QA_CONFIG.get("max_probe_iters", 3)),
                            probe_samples=int(CLAUDE_QA_CONFIG.get("probe_samples", 64)),
                            probe_max_px=int(CLAUDE_QA_CONFIG.get("probe_max_px", 900)),
                            lens_mm=float(args.lens_mm),
                            claude_api_key=eff_claude_key,
                            claude_model=claude_fast_model,
                        )
                    except Exception as t_exc:
                        print(f"[UYARI-CLAUDE] Oto-kalibrasyon atlandı, standart Blender ışığı kullanılıyor: {t_exc}")

                run_blender_stage(
                    blender_exe,
                    series_json,
                    series_out,
                    effective_samples,
                    max_px=int(args.max_px),
                    lens_mm=float(args.lens_mm),
                    only_doors_rgba=only_doors_rgba,
                    skip_kitchen_maps=skip_kitchen_maps,
                    tuning_json_path=winning_tuning_path,
                )
                if needs_kitchen and not skip_kitchen_maps:
                    build_kitchen_precomposite(meta, series_out)
            else:
                if needs_kitchen and not skip_kitchen_maps and not precomp_png.exists():
                    build_kitchen_precomposite(meta, series_out)
                print("[Atlandı] Blender parça render'ları zaten mevcut.")

            if manifest_pieces.exists():
                mesh_summary = load_mesh_analysis(series_out) or summarize_series_geometry([], meta)
                try:
                    p_items = json.loads(manifest_pieces.read_text(encoding="utf-8")).get("items", [])
                    cal_res = calibrate_pieces_to_target_hex(
                        p_items,
                        series_out,
                        default_hex=str(meta.get("color_hex") or "#D8DCE0"),
                        finishes=meta.get("finishes") or {},
                    )
                    if cal_res.get("applied_any"):
                        # Swatch kilidi parça renklerini güncellediyse Sayfa 1 önbelleğini de yenile
                        page1_lit_png.unlink(missing_ok=True)
                        sample_de = [
                            f"{it['variation_type']}:{it.get('delta_e_before')}->{it.get('delta_e_after')}"
                            for it in (cal_res.get("items") or [])
                            if it.get("applied")
                        ]
                        print(f"[SwatchColorLock] Sayfa 1 kapakları renk kutucuğuna birebir kilitlendi: {', '.join(sample_de)}")
                    final_metrics = evaluate_probe_batch(
                        p_items,
                        series_out,
                        str(meta.get("color_hex") or "#D8DCE0"),
                        mesh_summary=mesh_summary,
                        finishes=meta.get("finishes") or {},
                    )
                    save_render_metrics(final_metrics, series_out)
                    print(
                        f"[RenderMetrics] Sayfa 1 Nihai Kalite: skor={final_metrics.get('quality_score')}/100 | "
                        f"dE00={final_metrics.get('avg_delta_e_00')} | rolyef={final_metrics.get('min_relief_dl')} | "
                        f"parca_farki={final_metrics.get('cross_piece_dl_spread')}"
                    )
                except Exception as m_exc:
                    print(f"[UYARI-METRICS] Parça kalite ölçümü atlandı: {m_exc}")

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
        kitchen_raw_png = series_out / "kitchen_scene_raw.png"
        if kitchen_png.exists() and is_white_studio_backdrop_image(kitchen_png):
            print("[Sistem] Eski hatalı Sayfa 2 (beyaz stüdyo görseli) tespit edilip temizlendi; mutfak yeniden üretilecek.")
            kitchen_png.unlink(missing_ok=True)
            kitchen_raw_png.unlink(missing_ok=True)
            kitchen_print_png.unlink(missing_ok=True)
        if kitchen_print_png.exists() and is_white_studio_backdrop_image(kitchen_print_png):
            kitchen_print_png.unlink(missing_ok=True)

        claude_directives = None
        agy_generated_fresh = False
        if needs_kitchen and not args.only_pdf and not skip_ai:
            if args.force or not kitchen_png.exists():
                prev_k_mtime = kitchen_png.stat().st_mtime_ns if kitchen_png.exists() else 0
                if ai_engine == "antigravity":
                    render_page1_preview_only(series_json, series_out)
                    if claude_enabled:
                        try:
                            mesh_sum_eff = mesh_summary or load_mesh_analysis(series_out) or summarize_series_geometry([], meta)
                            piece_refs_tmp = collect_reference_pieces(meta, series_out)
                            macro_ref_p, _glazed_ref_p = build_cnc_macro_reference_sheet(piece_refs_tmp, series_out)
                            claude_directives = compile_antigravity_directives(
                                meta,
                                mesh_sum_eff,
                                render_metrics=final_metrics,
                                api_key=eff_claude_key,
                                model=claude_fast_model,
                                macro_ref_path=macro_ref_p,
                            )
                            print(f"[ClaudeQA-PromptCompiler] Antigravity talimatları + 3.2x Makro hazırlandı ({claude_directives.get('backend', 'heuristic')}).")
                        except Exception as d_exc:
                            print(f"[UYARI-CLAUDE] Prompt derleyici atlandı: {d_exc}")
                    try:
                        run_antigravity_scene_generation(
                            series_json,
                            series_out,
                            agy_exe_override=args.agy_exe,
                            force=bool(args.force),
                            claude_directives=claude_directives,
                        )
                        if kitchen_png.exists() and kitchen_png.stat().st_mtime_ns != prev_k_mtime:
                            agy_generated_fresh = True
                    except (AntigravityUnavailableError, Exception) as aexc:
                        print(f"[UYARI-AGY] {aexc}")
                        if kitchen_png.exists() and kitchen_png.stat().st_size > 512:
                            print("[Bilgi] Önceki sağlam Antigravity mutfak görseli korundu (üzerine yazılmadı).")
                        else:
                            print("[Yedek] Antigravity CLI görseli oluşturulamadı; yedek arka plan ile Kare PDF derleniyor.")
                elif ai_engine == "gemini":
                    try:
                        run_gemini_scene_generation(series_json, series_out, api_key_override=args.gemini_key, force=bool(args.force))
                        if kitchen_png.exists() and kitchen_png.stat().st_mtime_ns != prev_k_mtime:
                            agy_generated_fresh = True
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
                        if kitchen_png.exists() and kitchen_png.stat().st_mtime_ns != prev_k_mtime:
                            agy_generated_fresh = True
                    except (ComfyUnavailableError, Exception) as cexc:
                        if precomp_png.exists():
                            print(f"[UYARI-COMFY] {cexc}")
                            print("[Yedek] ComfyUI/Flux erişilemediği için Blender 3B ön-giydirme sahnesi (kitchen_precomp.png) ile Kare PDF oluşturuldu.")
                        else:
                            raise
            else:
                print(f"[Atlandı] {ai_engine.upper()} mutfak sahnesi zaten mevcut.")

        # 2.25 Claude AI Sayfa 2 Kalite Denetimi (Sadece Rapor, SIFIR oto-yeniden üretim) + Sayfa 1 <-> Sayfa 2 CIELAB Renk Kilidi
        qa_report_path = series_out / "qa_report.json"
        if (
            claude_enabled
            and needs_kitchen
            and not args.only_pdf
            and kitchen_png.exists()
            and not is_white_studio_backdrop_image(kitchen_png)
            and (agy_generated_fresh or args.force or not qa_report_path.exists())
        ):
            if agy_generated_fresh or not kitchen_raw_png.exists():
                try:
                    shutil.copy2(kitchen_png, kitchen_raw_png)
                except Exception:
                    pass
            page1_ref = (series_out / "page_left.png") if (series_out / "page_left.png").exists() else (series_out / "page1_studio_lit.png")
            mesh_sum_eff = mesh_summary or load_mesh_analysis(series_out) or summarize_series_geometry([], meta)
            audit_res = audit_page2_scene(
                page1_path=page1_ref,
                kitchen_path=kitchen_raw_png if kitchen_raw_png.exists() else kitchen_png,
                meta=meta,
                mesh_summary=mesh_sum_eff,
                render_metrics=final_metrics,
                api_key=eff_claude_key,
                model=claude_model,
            )
            print(
                f"[ClaudeQA-Sayfa2 Denetim ({audit_res.get('backend')})] "
                f"sadakat_skoru={audit_res.get('fidelity_score')}/100 | "
                f"boy_kapak_butun={audit_res.get('boy_kapak_unsplit')} | "
                f"camli_uyum={audit_res.get('glazed_ok')} | "
                f"sorunlar={audit_res.get('defects') or 'temiz'}"
            )
            if audit_res.get("suggested_manual_prompt_fix"):
                print(f"[ClaudeQA-Manuel Not] {audit_res['suggested_manual_prompt_fix']}")

            color_lock_res: dict = {"applied": False, "reason": "disabled_mask_free"}
            if color_lock_enabled:
                p1_lab = final_metrics.get("mean_measured_lab") or list(hex_to_lab(str(meta.get("color_hex") or "#D8DCE0")))
                color_lock_res = color_lock_page2_to_page1(
                    kitchen_raw_png if kitchen_raw_png.exists() else kitchen_png,
                    page1_measured_lab=p1_lab,
                    sample_boxes=audit_res.get("cabinet_sample_boxes") or None,
                    out_path=kitchen_png,
                )
                print(
                    f"[ClaudeQA-Renk Kilidi] uygulandi={color_lock_res.get('applied')} | "
                    f"dE_once={color_lock_res.get('delta_e_before')} -> dE_sonra={color_lock_res.get('delta_e_after')} "
                    f"({color_lock_res.get('reason', '')})"
                )
                if color_lock_res.get("applied") and kitchen_print_png.exists():
                    try:
                        kitchen_print_png.unlink(missing_ok=True)
                    except Exception:
                        pass
            elif kitchen_raw_png.exists() and kitchen_raw_png.stat().st_size > 512:
                # Maske devre dışı: ham Antigravity/Gemini sahnesini bozmadan koru
                try:
                    shutil.copy2(kitchen_raw_png, kitchen_png)
                except Exception:
                    pass

            qa_report = {
                "model_code": meta.get("model_code"),
                "claude_backend": has_claude_backend(eff_claude_key),
                "auto_retry_antigravity": False,
                "mesh_analysis": {
                    k: mesh_sum_eff.get(k)
                    for k in ("max_relief_depth_mm", "depth_class", "dominant_frame_tiers", "glazed_pane_summary", "cache_key")
                },
                "page1_render_metrics": final_metrics,
                "antigravity_directives": claude_directives,
                "page2_audit": audit_res,
                "page2_color_lock": color_lock_res,
                "page2_mask_free": not bool(color_lock_res.get("applied")),
            }
            qa_report_path.write_text(json.dumps(qa_report, ensure_ascii=False, indent=2), encoding="utf-8")

        # Onceki maskeli Sayfa 2 uretimi varsa AGY token harcamadan ham Antigravity sahnesini geri yukle
        if (
            needs_kitchen
            and (not color_lock_enabled)
            and kitchen_raw_png.exists()
            and kitchen_raw_png.stat().st_size > 512
            and not is_white_studio_backdrop_image(kitchen_raw_png)
        ):
            _prev_qa = {}
            if qa_report_path.exists():
                try:
                    _prev_qa = json.loads(qa_report_path.read_text(encoding="utf-8")) or {}
                except Exception:
                    _prev_qa = {}
            _had_old_mask = bool((_prev_qa.get("page2_color_lock") or {}).get("applied")) or not bool(_prev_qa.get("page2_mask_free", False))
            if _had_old_mask:
                try:
                    shutil.copy2(kitchen_raw_png, kitchen_png)
                    if kitchen_print_png.exists():
                        kitchen_print_png.unlink(missing_ok=True)
                    _prev_qa["page2_color_lock"] = {"applied": False, "reason": "restored_raw_mask_free"}
                    _prev_qa["page2_mask_free"] = True
                    qa_report_path.write_text(json.dumps(_prev_qa, ensure_ascii=False, indent=2), encoding="utf-8")
                    print("[Sistem] Maskesiz Sayfa 2 aktif: ham Antigravity sahnesi AGY harcanmadan geri yuklendi.")
                except Exception:
                    pass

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
            if (
                needs_kitchen
                and (not color_lock_enabled)
                and kitchen_raw_png.exists()
                and kitchen_raw_png.stat().st_size > 512
                and not is_white_studio_backdrop_image(kitchen_raw_png)
            ):
                p2_src = kitchen_raw_png
            elif needs_kitchen and kitchen_png.exists() and kitchen_png.stat().st_size > 512 and not is_white_studio_backdrop_image(kitchen_png):
                p2_src = kitchen_png
            elif tpl_type == "C1" and hood_path and hood_path.exists():
                p2_src = hood_path
            elif needs_kitchen and precomp_png.exists():
                p2_src = precomp_png

            if p2_src and p2_src.exists() and (args.force or not kitchen_print_png.exists()):
                print("\n[Katman 2 — ComfyUI GPU] Sayfa 2 mekan görseli 315 DPI baskı netliğine yükseltiliyor...")
                try:
                    p2_boxes = None
                    if qa_report_path.exists():
                        try:
                            p2_boxes = (json.loads(qa_report_path.read_text(encoding="utf-8")).get("page2_audit") or {}).get("cabinet_sample_boxes")
                        except Exception:
                            p2_boxes = None
                    run_comfy_print_upscale(
                        p2_src,
                        kitchen_print_png,
                        is_studio_white_page=False,
                        alpha_mask_path=None,
                        meta=meta,
                        server_url=comfy_url,
                        enable_color_match=bool(COMFY_PRINT_ENHANCE_CONFIG.get("enable_hex_color_match", False)),
                        sample_boxes=p2_boxes,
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
