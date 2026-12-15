#!/usr/bin/env python3
"""Global Kapak Katalog Fabrikası — Antigravity CLI (agy) ile Sıfırdan 2. Sayfa Showroom Üreticisi.

Özellikler:
  - Resmî Antigravity CLI (`agy`) headless modunu (`agy --mode=auto -p ...`) kullanır.
  - Kullanıcının şirkette açık kendi Antigravity (Pro/Ultra) hesap kotasıyla çalışır; ayrı AI Studio API Key gerekmez.
  - Eski şablon üstüne kapak giydirme / maskeleme yerine 1. Sayfa (page_left.png) ve 3B stüdyo parça
    render'larını (`pieces/*.png`) referans alarak SIFIRDAN fotorealistik mutfak showroom sahnesi üretir.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import ANTIGRAVITY_CONFIG, VARIATION_SPECS


class AntigravityUnavailableError(RuntimeError):
    """Antigravity CLI (agy) kurulu değil, oturum açılmamış veya görsel üretilemedi."""


_ROOM_MOOD_DESCRIPTIONS = {
    "mutfak_01_ada_vitrin": (
        "Bright modern luxury European kitchen with a minimalist central marble island, upper illuminated glass-front "
        "display cabinets (match glazed mullion pattern from Page 1 if glazed variations exist), clean stone countertops, "
        "soft natural side window daylight, subtle bar stools, light oak flooring."
    ),
    "mutfak_02_loft_mese": (
        "Warm architectural loft kitchen balancing matte lacquered/membrane cabinetry with subtle natural oak accents, "
        "textured natural stone backsplash, understated brass/dark fixtures, soft morning sunbeams across floor."
    ),
    "mutfak_03_ankastre_ada": (
        "Contemporary tall-tower built-in oven and refrigerator housing flanking a serene work counter and central "
        "waterfall island, recessed LED under-cabinet lighting, clean geometric European cabinetry layout."
    ),
    "mutfak_04_monolitik_nis": (
        "Monolithic architectural travertine stone niche kitchen with clean vertical proportions, warm indirect cove lighting, "
        "floating stone shelf styling, minimal luxury showroom styling."
    ),
    "mutfak_05_simetrik_galeri": (
        "Symmetrical gallery luxury kitchen featuring tall pantry & built-in oven columns on left and right, sunlit marble "
        "work counter and wall cabinets (with warm backlit glazed display center doors when glazed variations are listed), "
        "and a freestanding front marble-topped kitchen island showing three base cabinet doors clearly in the foreground."
    ),
    "davlumbaz_odak_mutfak": (
        "Architectural close-up focal shot centered on a custom carved range hood canopy mounted over a sleek cooktop "
        "and veined marble backsplash, flanked cleanly by matching upper cabinet doors."
    ),
}


def find_agy_executable(explicit: str | None = None) -> str:
    """Bilgisayardaki resmî Antigravity CLI (agy) yürütücüsünü bulur."""
    candidates: list[str] = []
    for cand in (
        explicit,
        ANTIGRAVITY_CONFIG.get("cli_exe"),
        os.environ.get("AGY_EXE", ""),
        shutil.which("agy.exe"),
        shutil.which("agy.cmd"),
        shutil.which("agy"),
    ):
        if cand and str(cand).strip():
            candidates.append(str(cand).strip())

    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    roaming_app = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    extra_paths = [
        home / ".antigravity" / "bin" / "agy.exe",
        home / ".antigravity" / "bin" / "agy.cmd",
        home / ".local" / "bin" / "agy.exe",
        home / ".local" / "bin" / "agy",
        local_app / "Programs" / "antigravity" / "agy.exe",
        local_app / "Programs" / "Antigravity" / "agy.exe",
        local_app / "antigravity-cli" / "agy.exe",
        local_app / "antigravity" / "agy.exe",
        roaming_app / "npm" / "agy.cmd",
        Path("/usr/local/bin/agy"),
    ]
    candidates.extend(str(p) for p in extra_paths)

    for c in candidates:
        p = Path(c)
        if p.exists() and p.is_file():
            return str(p)

    raise AntigravityUnavailableError(
        "Antigravity CLI (agy) bilgisayarda bulunamadi. Sirket bilgisayarinda PowerShell acip şu komutu calistirin:\n"
        "  irm https://antigravity.google/cli/install.ps1 | iex\n"
        "Kurulumdan sonra 'agy' calistirip kendi Google/Antigravity hesabinizla giris yapin."
    )


def inspect_agy_status() -> dict:
    """Köprü UI durum çubuğu için Antigravity CLI hazır bilgisini döndürür."""
    try:
        exe = find_agy_executable()
    except AntigravityUnavailableError:
        return {"agy_ready": False, "agy_installed": False, "agy_exe": "", "agy_version": ""}

    ver = ""
    try:
        res = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
        )
        ver = (res.stdout or res.stderr or "").strip().splitlines()[0][:80] if (res.stdout or res.stderr) else ""
    except Exception:
        ver = ""

    return {
        "agy_ready": True,
        "agy_installed": True,
        "agy_exe": exe,
        "agy_version": ver or "kurulu",
    }


def collect_reference_pieces(meta: dict, out_dir: Path) -> list[tuple[dict, Path]]:
    """Sayfa 1'de üretilen gerçek 3B parça PNG dosyalarını varyasyon bilgisiyle eşler."""
    results: list[tuple[dict, Path]] = []
    manifest_path = out_dir / "pieces_manifest.json"
    if manifest_path.exists():
        try:
            mdata = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            for pit in mdata.get("items") or []:
                rel = str(pit.get("png_relpath") or "").strip()
                if rel:
                    fp = (out_dir / rel).resolve()
                    if fp.exists():
                        results.append((pit, fp))
        except Exception:
            pass
    if results:
        return results

    pieces_dir = out_dir / "pieces"
    if pieces_dir.exists():
        pngs = sorted(pieces_dir.glob("*.png"), key=lambda p: p.name.lower())
        for idx, png_f in enumerate(pngs):
            it = (meta.get("items") or [{}])[min(idx, max(0, len(meta.get("items") or []) - 1))] if meta.get("items") else {}
            results.append((it, png_f))
    return results


def build_antigravity_scene_prompt(
    meta: dict,
    page1_path: Path | None,
    piece_refs: list[tuple[dict, Path]],
    out_kitchen_path: Path,
) -> str:
    """1. Sayfadaki ölçüler ve 3B kapak görsellerinden SIFIRDAN mutfak/davlumbaz üretecek talimatı hazırlar."""
    tpl_type = str(meta.get("template_type") or "A").upper()
    model_code = str(meta.get("model_code") or "GK").strip()
    series_name = str(meta.get("series_name") or model_code).strip()
    series_group = str(meta.get("series_group") or "Standart Seri").strip()
    color_name = str(meta.get("color_name") or "Soft Gri").strip()
    color_hex = str(meta.get("color_hex") or "#D8DCE0").strip()
    finishes = meta.get("finishes") or {}
    handle_style = str(meta.get("handle_style") or "none").strip().lower()
    room_key = str(meta.get("room_template") or "mutfak_05_simetrik_galeri").strip()
    compatible_doors = str(meta.get("compatible_doors") or "").strip()
    notes = str(meta.get("notes") or "").strip()

    if finishes.get("parlak"):
        finish_desc = "mirror high-gloss lacquered finish with crisp subtle specular showroom reflections"
    elif finishes.get("hareli"):
        finish_desc = "fine vertical woodgrain textured membrane finish with warm natural tactile depth"
    else:
        finish_desc = "velvety matte soft-touch lacquered/membrane finish with refined diffused daylight"

    if handle_style == "minimal_bar":
        handle_desc = "ultra-slim minimalist brushed satin bar handles placed neatly on cabinet door/drawer edges"
    elif handle_style == "classic_knob":
        handle_desc = "refined small satin brass cabinet knobs"
    else:
        handle_desc = "100% handleless minimalist architectural fronts (clean edges, ZERO protruding handles)"

    spec_lines: list[str] = []
    ref_file_lines: list[str] = []
    if page1_path and page1_path.exists():
        ref_file_lines.append(f"- Full Page 1 catalog technical layout (inspect first!): {page1_path.resolve()}")

    seen_types: set[str] = set()
    for pit, fp in piece_refs:
        vtype = str(pit.get("variation_type") or "kapak")
        vspec = VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])
        lbl = str(pit.get("label") or vspec["tr_label"])
        w_mm = int(round(float(pit.get("width_mm") or vspec["width_mm"])))
        h_mm = int(round(float(pit.get("height_mm") or vspec["height_mm"])))
        spec_lines.append(f"- {lbl} ({vtype}): {w_mm} x {h_mm} mm | render file: {fp.resolve()}")
        if vtype not in seen_types and len(ref_file_lines) < 7:
            ref_file_lines.append(f"- Close-up 3D render ({lbl}, {w_mm}x{h_mm}mm): {fp.resolve()}")
            seen_types.add(vtype)

    if not spec_lines:
        for it in (meta.get("items") or []):
            vtype = str(it.get("variation_type") or "kapak")
            vspec = VARIATION_SPECS.get(vtype, VARIATION_SPECS["kapak"])
            spec_lines.append(f"- {it.get('label') or vspec['tr_label']}: {int(it.get('width_mm') or vspec['width_mm'])} x {int(it.get('height_mm') or vspec['height_mm'])} mm")

    mood_desc = _ROOM_MOOD_DESCRIPTIONS.get(room_key, _ROOM_MOOD_DESCRIPTIONS["mutfak_05_simetrik_galeri"])
    has_glazed = any(
        "cam" in str(it.get("variation_type") or "").lower() or bool(it.get("is_glazed"))
        for it in (meta.get("items") or [])
    )
    has_tall = any(str(it.get("variation_type") or "") == "boy_kapak" for it in (meta.get("items") or []))
    has_drawer = any("cekmece" in str(it.get("variation_type") or "") for it in (meta.get("items") or []))

    if tpl_type == "C":
        scene_goal = (
            f"Create ONE photorealistic architectural close-up kitchen range-hood focal photograph FROM SCRATCH showcasing "
            f"the exact 3D carved hood canopy ({model_code} — {series_name}) seen in the reference render(s). "
            f"Mount the custom range hood canopy realistically above a modern stove/cooktop and veined marble backsplash, "
            f"harmonized with adjacent upper cabinetry ({compatible_doors or series_name})."
        )
        aspect_hint = "portrait 3:4 or crisp architectural vertical framing (at least 1024px wide)"
    else:
        glazed_rule = (
            "Include realistic upper glass-front vitrine cabinet doors matching the EXACT glazed pane layout seen in the Page 1 glazed render(s) (e.g., 4-pane grid, 6-pane grid, or single wide frame), softly backlit inside with glassware/ceramics visible through subtle satin glass."
            if has_glazed
            else "All cabinet doors should use solid carved/grooved panels matching Standart Kapak (no glass panes unless specified)."
        )
        tall_rule = (
            "Include tall pantry / built-in appliance tower doors matching the tall Boy Kapak proportions."
            if has_tall
            else "Focus on coordinated upper wall doors, base cabinets, and a balanced architectural island."
        )
        drawer_rule = (
            "Include horizontal drawer fronts matching the exact horizontal carved/bevel profile and wide proportions of Çekmece (600x200 mm) in Page 1."
            if has_drawer
            else ""
        )
        scene_goal = (
            f"Design and generate ONE brand-new 1:1 square ultra-photorealistic luxury European kitchen showroom photograph "
            f"COMPLETELY FROM SCRATCH (DO NOT composite/paste onto an old screenshot) built specifically around the Page 1 cabinet door family.\n"
            f"- Kitchen layout & lighting atmosphere inspiration: {mood_desc}\n"
            f"- Every single cabinet front MUST faithfully reproduce the exact CNC carved frame, perimeter bevels, flute/tarama lines (if present in renders), "
            f"color {color_name} ({color_hex}), and {finish_desc} seen in the reference files.\n"
            f"- {glazed_rule}\n"
            f"- {tall_rule}\n"
            f"{('- ' + drawer_rule + chr(10)) if drawer_rule else ''}"
            f"- Hardware/Handles: {handle_desc}."
        )
        aspect_hint = "exact 1:1 square image (e.g. 1024x1024 or higher resolution, aspect_ratio='1:1')"

    prompt = f"""You are a senior architectural visualizer creating a print-ready luxury kitchen catalog hero photograph.

TASK:
1. First, inspect ALL reference image files listed below using your file reading tool (`read_file`) so you can visually study both Page 1 of the catalog and the close-up 3D Blender renders (exact CNC bevels, grooves, glass muntin/mullion divisions, proportions, and surface color):
{chr(10).join(ref_file_lines)}

2. Catalog Specifications for {model_code} ({series_name} | {series_group}):
- Door Color: {color_name} (Hex: {color_hex})
- Surface Finish: {finish_desc}
- Handle Style: {handle_desc}
{('- Additional Notes: ' + notes + chr(10)) if notes else ''}- Page 1 Variations & Exact CAD Proportions (mm):
{chr(10).join(spec_lines)}

3. Image Generation Requirements:
{scene_goal}
- Photographic Quality: 8K Architectural Digest interior photography, natural daylight coming softly from side windows, accurate ambient occlusion in cabinet gaps, realistic soft shadow under countertop overhang and base plinth, subtle natural stone marble/travertine counters, realistic parquet/stone floor.
- Framing & Cleanliness: {aspect_hint}. STRICTLY ZERO text, ZERO dimension numbers, ZERO watermarks, ZERO company logos, ZERO labels anywhere inside the image.
- Pass the inspected Page 1 and/or close-up 3D piece image(s) as visual reference inputs to `generate_image` so the generated doors stay 100% faithful to this exact door design!

4. Delivery:
Call your built-in `generate_image` tool to generate the image, then save or copy the final PNG image directly to this exact absolute path:
{out_kitchen_path.resolve()}

Finally, reply ONLY with a single compact JSON object:
{{"status": "ok", "output_file": "{str(out_kitchen_path.resolve()).replace(chr(92), '/')}"}}
"""
    return prompt


def _extract_image_candidates_from_text(raw_text: str, out_dir: Path) -> list[Path]:
    candidates: list[Path] = []
    if not raw_text:
        return candidates
    # JSON içinde veya metinde geçen .png/.jpg/.jpeg/.webp yollarını yakala
    win_or_posix = re.findall(
        r"""(?:[A-Za-z]:[\\/][^\s"'<>|*?]+?\.(?:png|jpg|jpeg|webp)|(?:/|\.\.?/)?[^\s"'<>|*?]+\.(?:png|jpg|jpeg|webp))""",
        raw_text,
        flags=re.IGNORECASE,
    )
    for raw_p in win_or_posix:
        clean_p = raw_p.strip().strip('",.;:)]}')
        p = Path(clean_p)
        if not p.is_absolute():
            p = (out_dir / p).resolve()
        if p.exists() and p.is_file() and p.stat().st_size > 8192:
            candidates.append(p)
    return candidates


def _save_as_clean_kitchen_png(src_path: Path, dest_path: Path) -> None:
    with Image.open(src_path) as im:
        rgb = im.convert("RGB")
        if max(rgb.size) < 1024:
            scale = 1024.0 / max(1, min(rgb.size))
            rgb = rgb.resize((int(round(rgb.width * scale)), int(round(rgb.height * scale))), Image.Resampling.LANCZOS)
        rgb.save(dest_path, format="PNG", optimize=True)


def run_antigravity_scene_generation(
    series_json_path: Path,
    out_dir: Path,
    agy_exe_override: str | None = None,
    force: bool = True,
) -> Path:
    meta = json.loads(series_json_path.read_text(encoding="utf-8-sig"))
    out_kitchen = out_dir / "kitchen_scene.png"
    if out_kitchen.exists() and not force:
        return out_kitchen

    agy_exe = find_agy_executable(agy_exe_override)
    page1_path = out_dir / "page_left.png"
    piece_refs = collect_reference_pieces(meta, out_dir)
    if not piece_refs and not page1_path.exists():
        raise FileNotFoundError(f"Antigravity mutfak üretimi için Sayfa 1 veya parça PNG bulunamadı: {out_dir}")

    prompt_text = build_antigravity_scene_prompt(meta, page1_path if page1_path.exists() else None, piece_refs, out_kitchen)
    prompt_file = out_dir / "agy_scene_prompt.txt"
    prompt_file.write_text(prompt_text, encoding="utf-8")

    out_kitchen.unlink(missing_ok=True)
    started_at = time.time()

    short_prompt = (
        f"Read the instruction file '{prompt_file.resolve()}' carefully and execute every step "
        f"(inspect the referenced Page 1 + 3D piece PNG files, generate the photorealistic kitchen image from scratch, "
        f"and save the PNG to '{out_kitchen.resolve()}')."
    )

    mode = str(ANTIGRAVITY_CONFIG.get("mode") or "auto").strip()
    timeout_sec = int(ANTIGRAVITY_CONFIG.get("timeout_sec") or 240)
    model_name = str(ANTIGRAVITY_CONFIG.get("model") or "").strip()

    def _build_cmd(use_mode: bool, use_json: bool) -> list[str]:
        cmd = [agy_exe]
        if use_mode and mode:
            cmd.extend(["--mode", mode])
        if model_name:
            cmd.extend(["--model", model_name])
        if use_json:
            cmd.extend(["--output-format", "json"])
        cmd.extend(["-p", short_prompt])
        return cmd

    print(f"[Antigravity] {meta.get('model_code')} için Sayfa 1 + {len(piece_refs)} parça görseliyle sıfırdan mutfak sahnesi üretiliyor...")

    attempts = [
        _build_cmd(True, True),
        _build_cmd(False, False),
    ]
    last_out = ""
    last_err = ""
    last_rc = -1

    for idx, cmd in enumerate(attempts):
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(out_dir),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                encoding="utf-8",
                errors="replace",
            )
            last_rc = proc.returncode
            last_out = proc.stdout or ""
            last_err = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            raise AntigravityUnavailableError(
                f"Antigravity CLI ({timeout_sec} sn) zaman aşımına uğradı."
            ) from exc

        combined = f"{last_out}\n{last_err}".lower()
        if any(tok in combined for tok in ("not authenticated", "sign in", "login", "unauthorized", "credentials")):
            raise AntigravityUnavailableError(
                "Antigravity CLI oturumu açık değil. Şirket bilgisayarında terminalde 'agy' yazıp Google hesabınızla giriş yapın."
            )
        if last_rc == 0 or out_kitchen.exists():
            break
        # Eğer flag uyumsuzluğu yoksa tekrar denemeye gerek kalmaz; varsa 2. basit komut dener
        if idx == 0 and any(tok in combined for tok in ("unknown", "unrecognized", "invalid option", "unexpected argument")):
            continue
        break

    # 1. Hedef dosya doğrudan yazıldıysa doğrula ve kaydet
    if out_kitchen.exists() and out_kitchen.stat().st_size > 8192:
        _save_as_clean_kitchen_png(out_kitchen, out_kitchen)
        print(f"[Antigravity] Sıfırdan mutfak sahnesi hazır: {out_kitchen}")
        return out_kitchen

    # 2. Yanıttan JSON veya düz metin içinden dosya yolunu bul
    found_paths: list[Path] = []
    try:
        parsed_json = json.loads(last_out.strip())
        if isinstance(parsed_json, dict):
            for k in ("output_file", "image_path", "path", "result", "text", "response"):
                val = parsed_json.get(k)
                if isinstance(val, str):
                    found_paths.extend(_extract_image_candidates_from_text(val, out_dir))
    except Exception:
        pass
    found_paths.extend(_extract_image_candidates_from_text(f"{last_out}\n{last_err}", out_dir))

    # Yalnız referans parçalar ve page_left.png HARİÇ gerçek yeni çıktıları seç
    excluded = {page1_path.resolve()} | {fp.resolve() for _, fp in piece_refs}
    valid_hits = [p for p in found_paths if p.resolve() not in excluded]
    if not valid_hits:
        # Çıktı klasöründe sonradan oluşturulmuş herhangi bir PNG/JPG var mı kontrol et
        for cand_f in sorted(out_dir.glob("*.*"), key=lambda x: x.stat().st_mtime, reverse=True):
            if cand_f.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and cand_f.stat().st_mtime >= started_at - 1.0:
                if cand_f.resolve() not in excluded and cand_f.stat().st_size > 8192:
                    valid_hits.append(cand_f)
                    break

    if valid_hits:
        best_src = max(valid_hits, key=lambda x: x.stat().st_mtime)
        _save_as_clean_kitchen_png(best_src, out_kitchen)
        print(f"[Antigravity] Üretilen görsel alındı ({best_src.name}) -> {out_kitchen}")
        return out_kitchen

    detail = (last_err or last_out or f"exit={last_rc}").strip()[:400]
    raise AntigravityUnavailableError(
        f"Antigravity CLI mutfak görseli oluşturamadı ({detail}). "
        "Sirket bilgisayarinda 'agy' oturumunuzun aktif ve yazma izninin acik oldugunu kontrol edin."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity CLI (agy) Sıfırdan Mutfak Sahnesi Üreticisi")
    parser.add_argument("--series-json", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--agy-exe", default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    run_antigravity_scene_generation(
        Path(args.series_json),
        Path(args.out_dir),
        agy_exe_override=args.agy_exe,
        force=bool(args.force),
    )


if __name__ == "__main__":
    main()
