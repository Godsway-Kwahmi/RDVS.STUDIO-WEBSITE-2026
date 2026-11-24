#!/usr/bin/env python3
"""Upgrade remaining portfolio images across rdvs.studio:
Stage A: Generate 10-bit AVIF (yuv420p10le), WebP (Q88 method 6), and Progressive JPEG
         responsive width rungs for remaining work.html cards (640w, 1280w) and
         project hero plates (640w, 1280w, 1920w, 2560w capped at native width).
Stage B: Generate .webp (Q88 method 5) siblings for all remaining tracked + live-HTML
         raster images lacking .webp (preserving ICC profiles & EXIF orientation).
Stage C: Rebuild js/webp-manifest.js and emit scratch/portfolio_media_report.json.

Never overwrites existing JPG/PNG fallback masters or showreel.html assets.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from urllib.parse import unquote
import uuid

import imageio_ffmpeg
from PIL import Image, ImageOps


ROOT = Path(__file__).resolve().parent.parent
BACKUP_ROOT = ROOT / "scratch" / "media_backup_originals"
MANIFEST_PATH = ROOT / "js" / "webp-manifest.js"
REPORT_PATH = ROOT / "scratch" / "portfolio_media_report.json"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

HERO_WIDTHS = (640, 1280, 1920, 2560)
CARD_WIDTHS = (640, 1280)
MAX_WEBP_DIM = 2560
GRAPHIC_SLUGS = ("elo-tv", "ceeander", "rdvs-intro", "trumpet-africa", "bfa")

IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
SRC_ATTR_RE = re.compile(r'\b(?:data-src|src)=["\']([^"\']+)["\']', re.IGNORECASE)
CLS_ATTR_RE = re.compile(r'\bclass=["\']([^"\']*)["\']', re.IGNORECASE)
IMG_REF_RE = re.compile(
    r"""(assets/images/[^"'`<>()\r\n]+?\.(?:jpe?g|png))(?=["'`\s?#,)\\]|$)""",
    re.IGNORECASE,
)
QUOTED_IMG_REF_RE = re.compile(
    r"""(["'`])(assets/images/[^"'`<>\r\n]+?\.(?:jpe?g|png))(?:\?[^"'`\r\n]*)?\1""",
    re.IGNORECASE,
)
VID_REF_RE = re.compile(r'assets/videos/[^"\'\s`<>?)]+\.mp4', re.IGNORECASE)
RUNG_NAME_RE = re.compile(r"\.\d+w\.(?:avif|webp|jpg)$", re.IGNORECASE)


def extract_img_refs(text: str) -> set[str]:
    """Return resolved non-rung asset relative paths from quoted strings (including parens/spaces) and unquoted CSS URLs."""
    refs: set[str] = set()
    for match in QUOTED_IMG_REF_RE.finditer(text):
        p = resolve_asset_path(match.group(2))
        if p is not None and not RUNG_NAME_RE.search(p.name):
            refs.add(p.relative_to(ROOT).as_posix())
    for match in IMG_REF_RE.finditer(text):
        p = resolve_asset_path(match.group(1))
        if p is not None and not RUNG_NAME_RE.search(p.name):
            refs.add(p.relative_to(ROOT).as_posix())
    return refs


def unique_temp_path(suffix: str) -> str:
    return os.path.join(
        tempfile.gettempdir(),
        f"rdvs_port_{os.getpid()}_{uuid.uuid4().hex[:10]}{suffix}",
    )


def safe_copy(src: Path, dst: Path) -> None:
    """Copy src -> dst resiliently under Windows/Dropbox file-mapping locks."""
    data = src.read_bytes()
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".__cp_{os.getpid()}_{threading.get_ident()}_{dst.name}"
    last_err: Exception | None = None
    for attempt in range(10):
        try:
            tmp.write_bytes(data)
            os.replace(tmp, dst)
            return
        except OSError as exc:
            last_err = exc
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            try:
                with open(dst, "wb") as fh:
                    fh.write(data)
                return
            except OSError as exc2:
                last_err = exc2
            time.sleep(0.25 * (attempt + 1))
    raise OSError(f"Failed copying {src} -> {dst}: {last_err}")


def safe_move(src: Path | str, dst: Path | str) -> None:
    src_p = Path(src)
    dst_p = Path(dst)
    try:
        safe_copy(src_p, dst_p)
    finally:
        if src_p.exists():
            try:
                src_p.unlink()
            except OSError:
                pass


def resolve_asset_path(raw_ref: str) -> Path | None:
    clean = raw_ref.split("?", 1)[0].split("#", 1)[0].replace("\\", "/").lstrip("./")
    for cand in (unquote(clean), clean):
        p = ROOT / cand
        if p.is_file():
            return p
    return None


def compute_rungs(orig_w: int, target_widths: tuple[int, ...]) -> list[int]:
    rungs = [w for w in target_widths if w <= orig_w]
    cap = target_widths[-1]
    if orig_w < cap and orig_w not in rungs:
        rungs = [w for w in rungs if (orig_w - w) > 40]
        rungs.append(orig_w)
    elif not rungs:
        rungs = [orig_w]
    return sorted(set(rungs))


def detect_alpha(im: Image.Image) -> bool:
    if im.mode == "P" and "transparency" in im.info:
        alpha_band = im.convert("RGBA").getchannel("A")
        return alpha_band.getextrema()[0] < 255
    if im.mode in ("RGBA", "LA"):
        alpha_band = im.getchannel("A")
        return alpha_band.getextrema()[0] < 255
    return False


def normalize_for_webp(im: Image.Image, has_alpha: bool) -> Image.Image:
    if has_alpha:
        return im.convert("RGBA") if im.mode != "RGBA" else im
    if im.mode in ("RGB", "RGBA"):
        return im
    if im.mode == "P" and "transparency" in im.info:
        return im.convert("RGBA")
    if im.mode == "LA":
        return im.convert("RGBA")
    return im.convert("RGB")


def normalize_for_jpeg(im: Image.Image) -> Image.Image:
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return im.convert("RGB") if im.mode != "RGB" else im


def encode_10bit_avif_ffmpeg(im: Image.Image, out_path: Path) -> None:
    tmp_png = unique_temp_path(".png")
    tmp_avif = unique_temp_path(".avif")
    try:
        rgb = im.convert("RGB") if im.mode != "RGB" else im
        rgb.save(tmp_png, format="PNG", compress_level=1)
        proc = subprocess.run(
            [
                FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                "-i", tmp_png,
                "-frames:v", "1",
                "-vf", "format=yuv420p10le",
                "-c:v", "libaom-av1", "-still-picture", "1",
                "-crf", "24", "-b:v", "0", "-cpu-used", "6", "-row-mt", "1",
                "-color_range", "pc", "-colorspace", "bt709",
                "-color_primaries", "bt709", "-color_trc", "iec61966-2-1",
                "-f", "avif", tmp_avif,
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg AVIF failed: {proc.stderr.strip()}")
        with Image.open(tmp_avif) as verify:
            verify.load()
        safe_move(tmp_avif, out_path)
    finally:
        for f in (tmp_png, tmp_avif):
            if os.path.exists(f):
                try:
                    os.unlink(f)
                except OSError:
                    pass


def encode_pillow_avif(im: Image.Image, out_path: Path, icc_profile: bytes | None) -> None:
    tmp_avif = unique_temp_path(".avif")
    try:
        rgba = im.convert("RGBA") if im.mode != "RGBA" else im
        av_kwargs: dict[str, object] = {"format": "AVIF", "quality": 80, "speed": 6}
        if icc_profile:
            av_kwargs["icc_profile"] = icc_profile
        rgba.save(tmp_avif, **av_kwargs)
        with Image.open(tmp_avif) as verify:
            verify.load()
        safe_move(tmp_avif, out_path)
    finally:
        if os.path.exists(tmp_avif):
            try:
                os.unlink(tmp_avif)
            except OSError:
                pass


def encode_webp_to_path(im: Image.Image, out_path: Path, has_alpha: bool, icc_profile: bytes | None, method: int) -> None:
    tmp_webp = unique_temp_path(".webp")
    try:
        w_im = normalize_for_webp(im, has_alpha)
        w_kwargs: dict[str, object] = {"format": "WEBP", "quality": 88, "method": method}
        if icc_profile:
            w_kwargs["icc_profile"] = icc_profile
        w_im.save(tmp_webp, **w_kwargs)
        with Image.open(tmp_webp) as verify:
            verify.load()
        safe_move(tmp_webp, out_path)
    finally:
        if os.path.exists(tmp_webp):
            try:
                os.unlink(tmp_webp)
            except OSError:
                pass


def encode_jpeg_to_path(im: Image.Image, out_path: Path, is_graphic: bool, icc_profile: bytes | None) -> None:
    tmp_jpg = unique_temp_path(".jpg")
    try:
        j_im = normalize_for_jpeg(im)
        j_kwargs: dict[str, object] = {
            "format": "JPEG",
            "quality": 88,
            "progressive": True,
            "optimize": True,
            "subsampling": 0 if is_graphic else 2,
        }
        if icc_profile:
            j_kwargs["icc_profile"] = icc_profile
        j_im.save(tmp_jpg, **j_kwargs)
        with Image.open(tmp_jpg) as verify:
            verify.load()
        safe_move(tmp_jpg, out_path)
    finally:
        if os.path.exists(tmp_jpg):
            try:
                os.unlink(tmp_jpg)
            except OSError:
                pass


def discover_stage_a_targets(force: bool) -> tuple[list[tuple[str, bool]], int, int]:
    """Return ([(rel_path, is_hero), ...], total_union, already_upgraded)."""
    hero_refs: set[str] = set()
    work_card_refs: set[str] = set()

    for html_p in sorted(ROOT.glob("*.html")):
        if html_p.name == "showreel.html":
            continue
        txt = html_p.read_text(encoding="utf-8", errors="ignore")
        for m in IMG_TAG_RE.finditer(txt):
            tag = m.group(0)
            sm = SRC_ATTR_RE.search(tag)
            cm = CLS_ATTR_RE.search(tag)
            if not sm or not cm:
                continue
            tokens = set(cm.group(1).split())
            p = resolve_asset_path(sm.group(1))
            if p is None or p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            rel = p.relative_to(ROOT).as_posix()
            if "project-hero-img" in tokens:
                hero_refs.add(rel)
            if html_p.name == "work.html" and "card-img" in tokens:
                work_card_refs.add(rel)

    union = sorted(hero_refs | work_card_refs)
    targets: list[tuple[str, bool]] = []
    skipped = 0
    for rel in union:
        p = ROOT / rel
        has_avif = any(p.parent.glob(f"{p.name}.*w.avif"))
        if has_avif and not force:
            skipped += 1
            continue
        targets.append((rel, rel in hero_refs))
    return targets, len(union), skipped


def process_stage_a_item(item: tuple[str, bool], force: bool) -> dict[str, object]:
    rel_path, is_hero = item
    src_path = ROOT / rel_path
    backup_path = BACKUP_ROOT / rel_path
    master_path = backup_path if backup_path.is_file() else src_path
    is_jpeg = src_path.suffix.lower() in (".jpg", ".jpeg")
    is_graphic = any(slug in rel_path.lower() for slug in GRAPHIC_SLUGS)
    target_widths = HERO_WIDTHS if is_hero else CARD_WIDTHS

    with Image.open(master_path) as raw_im:
        icc_profile = raw_im.info.get("icc_profile")
        im = ImageOps.exif_transpose(raw_im)
        im.load()
        orig_w, orig_h = im.size
        has_alpha = detect_alpha(im)

    rungs = compute_rungs(orig_w, target_widths)
    rung_records: list[dict[str, object]] = []

    for w in rungs:
        if w == orig_w:
            resized = im
            h = orig_h
        else:
            h = max(1, round(orig_h * (w / orig_w)))
            resized = im.resize((w, h), Image.Resampling.LANCZOS)

        avif_out = src_path.with_name(f"{src_path.name}.{w}w.avif")
        webp_out = src_path.with_name(f"{src_path.name}.{w}w.webp")
        jpg_out = src_path.with_name(f"{src_path.name}.{w}w.jpg") if is_jpeg else None

        if force or not avif_out.is_file() or avif_out.stat().st_size == 0:
            if has_alpha:
                encode_pillow_avif(resized, avif_out, icc_profile)
            else:
                encode_10bit_avif_ffmpeg(resized, avif_out)

        if force or not webp_out.is_file() or webp_out.stat().st_size == 0:
            encode_webp_to_path(resized, webp_out, has_alpha, icc_profile, method=6)

        jpg_bytes = None
        if jpg_out is not None:
            if force or not jpg_out.is_file() or jpg_out.stat().st_size == 0:
                encode_jpeg_to_path(resized, jpg_out, is_graphic, icc_profile)
            jpg_bytes = jpg_out.stat().st_size

        rung_records.append({
            "width": w,
            "height": h,
            "avif": avif_out.relative_to(ROOT).as_posix(),
            "avif_bytes": avif_out.stat().st_size,
            "webp": webp_out.relative_to(ROOT).as_posix(),
            "webp_bytes": webp_out.stat().st_size,
            "jpg": jpg_out.relative_to(ROOT).as_posix() if jpg_out else None,
            "jpg_bytes": jpg_bytes,
        })

    # Ensure <src>.webp sibling exists at full hero/card resolution without disturbing existing fallbacks
    top_webp_sib = src_path.with_name(f"{src_path.name}.webp")
    if not top_webp_sib.is_file() or top_webp_sib.stat().st_size == 0:
        if is_hero:
            top_rung_webp = ROOT / str(rung_records[-1]["webp"])
            safe_copy(top_rung_webp, top_webp_sib)
        else:
            max_side = max(orig_w, orig_h)
            if max_side > MAX_WEBP_DIM:
                sc = MAX_WEBP_DIM / max_side
                full_im = im.resize((max(1, round(orig_w * sc)), max(1, round(orig_h * sc))), Image.Resampling.LANCZOS)
            else:
                full_im = im
            encode_webp_to_path(full_im, top_webp_sib, has_alpha, icc_profile, method=5)

    return {
        "rel_path": rel_path,
        "role": "hero" if is_hero else "card-only",
        "orig_w": orig_w,
        "orig_h": orig_h,
        "src_bytes": src_path.stat().st_size,
        "rungs": rung_records,
    }


def collect_stage_b_targets(force: bool) -> tuple[list[str], set[str], int]:
    """Return (missing_webp_list, referenced_in_live_site, total_raster_count)."""
    tracked_out = subprocess.check_output(
        ["git", "-c", "core.quotepath=false", "ls-files", "assets/images"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    )
    all_rasters: set[str] = set()
    for line in tracked_out.splitlines():
        rel = line.strip()
        if not rel:
            continue
        if RUNG_NAME_RE.search(rel) or rel.lower().endswith((".webp", ".avif")):
            continue
        p = ROOT / rel
        if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png"):
            all_rasters.add(p.relative_to(ROOT).as_posix())

    referenced: set[str] = set()
    scan_files = [ROOT / "js" / "main.js"]
    if (ROOT / "js" / "slide-pool.json").is_file():
        scan_files.append(ROOT / "js" / "slide-pool.json")
    scan_files += [p for p in sorted(ROOT.glob("*.html")) if p.name != "showreel.html"]

    for sf in scan_files:
        txt = sf.read_text(encoding="utf-8", errors="ignore")
        for rel in extract_img_refs(txt):
            referenced.add(rel)
            all_rasters.add(rel)

    targets: list[str] = []
    for rel in sorted(all_rasters):
        webp_sib = (ROOT / rel).with_name((ROOT / rel).name + ".webp")
        if force or not webp_sib.is_file() or webp_sib.stat().st_size == 0:
            targets.append(rel)

    return targets, referenced, len(all_rasters)


def process_stage_b_item(rel_path: str) -> dict[str, object]:
    src_path = ROOT / rel_path
    webp_out = src_path.with_name(f"{src_path.name}.webp")
    orig_bytes = src_path.stat().st_size
    try:
        with Image.open(src_path) as raw_im:
            icc_profile = raw_im.info.get("icc_profile")
            im = ImageOps.exif_transpose(raw_im)
            im.load()
            has_alpha = detect_alpha(im)
            w, h = im.size
    except Exception as exc:
        return {
            "rel_path": rel_path,
            "orig_bytes": orig_bytes,
            "webp_bytes": 0,
            "error": f"decode failed: {exc}",
        }

    max_side = max(w, h)
    if max_side > MAX_WEBP_DIM:
        sc = MAX_WEBP_DIM / max_side
        work_im = im.resize((max(1, round(w * sc)), max(1, round(h * sc))), Image.Resampling.LANCZOS)
    else:
        work_im = im

    try:
        encode_webp_to_path(work_im, webp_out, has_alpha, icc_profile, method=5)
        return {
            "rel_path": rel_path,
            "orig_bytes": orig_bytes,
            "webp_bytes": webp_out.stat().st_size,
            "error": None,
        }
    except Exception as exc:
        return {
            "rel_path": rel_path,
            "orig_bytes": orig_bytes,
            "webp_bytes": 0,
            "error": f"webp encode failed: {exc}",
        }


def rebuild_manifest() -> tuple[int, int, int, int]:
    """Scan index.html, js/main.js, js/slide-pool.json, and live HTML to emit complete js/webp-manifest.js."""
    pool_files = [ROOT / "index.html", ROOT / "js" / "main.js"]
    if (ROOT / "js" / "slide-pool.json").is_file():
        pool_files.append(ROOT / "js" / "slide-pool.json")

    pool_img_refs: set[str] = set()
    for pf in pool_files:
        txt = pf.read_text(encoding="utf-8", errors="ignore")
        pool_img_refs |= extract_img_refs(txt)

    webp_set: set[str] = set()
    responsive_media: dict[str, dict[str, object]] = {}
    rung_pat_cache: dict[str, list[int]] = {}

    for rel in sorted(pool_img_refs):
        src_p = ROOT / rel
        if src_p.with_name(f"{src_p.name}.webp").is_file():
            webp_set.add(rel)

        # Discover responsive AVIF+WebP rungs if present on disk
        prefix = f"{src_p.name}."
        avif_widths: set[int] = set()
        webp_widths: set[int] = set()
        jpg_widths: set[int] = set()
        rung_re = re.compile(rf"^{re.escape(prefix)}(\d+)w\.(avif|webp|jpg)$", re.IGNORECASE)
        for sib in src_p.parent.iterdir():
            rm = rung_re.match(sib.name)
            if not rm or not sib.is_file():
                continue
            w = int(rm.group(1))
            fmt = rm.group(2).lower()
            if fmt == "avif":
                avif_widths.add(w)
            elif fmt == "webp":
                webp_widths.add(w)
            elif fmt == "jpg":
                jpg_widths.add(w)
        common_widths = sorted(avif_widths & webp_widths)
        if common_widths:
            responsive_media[rel] = {
                "widths": common_widths,
                "avif": True,
                "webp": True,
                "jpg": set(common_widths).issubset(jpg_widths),
            }
            rung_pat_cache[rel] = common_widths

    # Preserve/discover video WebM & posters across live site + main.js + slide-pool.json
    mp4_refs: set[str] = set()
    all_scan_files = list(pool_files) + [
        p for p in sorted(ROOT.glob("*.html")) if p.name not in ("index.html", "showreel.html")
    ]
    for sf in all_scan_files:
        txt = sf.read_text(encoding="utf-8", errors="ignore")
        for vm in VID_REF_RE.finditer(txt):
            vrel = vm.group(0)
            if (ROOT / vrel).is_file():
                mp4_refs.add(vrel)

    webm_enabled: list[str] = []
    posters_map: dict[str, dict[str, str]] = {}
    for vrel in sorted(mp4_refs):
        mp4_p = ROOT / vrel
        webm_p = mp4_p.with_suffix(".webm")
        if webm_p.is_file() and 0 < webm_p.stat().st_size < mp4_p.stat().st_size:
            webm_enabled.append(vrel)
        p_entry: dict[str, str] = {}
        for ext in ("jpg", "webp", "avif"):
            pf = mp4_p.with_suffix(f".poster.{ext}")
            if pf.is_file():
                p_entry[ext] = pf.relative_to(ROOT).as_posix()
        if p_entry:
            posters_map[vrel] = p_entry
            if "jpg" in p_entry and "webp" in p_entry:
                webp_set.add(p_entry["jpg"])

    content = (
        "// Auto-generated by scripts/upgrade_portfolio_media.py (with homepage/video metadata preserved)\n"
        "// Lists portfolio WebP siblings, responsive 10-bit AVIF/WebP/JPEG rungs, and dual-codec video metadata.\n"
        f"window.RDVS_WEBP_SET = new Set({json.dumps(sorted(webp_set), indent=2, ensure_ascii=False)});\n"
        f"window.RDVS_RESPONSIVE_MEDIA = {json.dumps(responsive_media, indent=2, ensure_ascii=False)};\n"
        f"window.RDVS_VIDEO_WEBM_SET = new Set({json.dumps(sorted(webm_enabled), indent=2, ensure_ascii=False)});\n"
        f"window.RDVS_VIDEO_POSTERS = {json.dumps(posters_map, indent=2, ensure_ascii=False)};\n"
    )
    MANIFEST_PATH.write_bytes(content.replace("\r\n", "\n").encode("utf-8"))
    return len(webp_set), len(responsive_media), len(webm_enabled), len(posters_map)


def main() -> int:
    parser = argparse.ArgumentParser(description="Upgrade remaining portfolio images with 10-bit AVIF rungs + WebP.")
    parser.add_argument("--force", action="store_true", help="Re-encode even when AVIF/WebP targets already exist.")
    parser.add_argument("--stage-a-workers", type=int, default=6)
    parser.add_argument("--stage-b-workers", type=int, default=8)
    args = parser.parse_args()

    t0 = time.monotonic()

    # Stage A
    stage_a_targets, a_union, a_skipped = discover_stage_a_targets(args.force)
    print(
        f"[Stage A] Hero+Card union={a_union}, already_avif={a_skipped}, encoding={len(stage_a_targets)} "
        f"(workers={args.stage_a_workers})...",
        flush=True,
    )
    stage_a_results: list[dict[str, object]] = []
    if stage_a_targets:
        with ThreadPoolExecutor(max_workers=args.stage_a_workers) as pool:
            futs = {pool.submit(process_stage_a_item, item, args.force): item for item in stage_a_targets}
            for i, fut in enumerate(as_completed(futs), 1):
                res = fut.result()
                stage_a_results.append(res)
                if i % 25 == 0 or i == len(stage_a_targets):
                    top = res["rungs"][-1]  # type: ignore[index]
                    print(
                        f"  [Stage A {i:03d}/{len(stage_a_targets)}] {Path(str(res['rel_path'])).name} "
                        f"({res['role']}): top {top['width']}w AVIF={int(top['avif_bytes'])/1024:.0f}KB, "
                        f"WebP={int(top['webp_bytes'])/1024:.0f}KB",
                        flush=True,
                    )
    stage_a_results.sort(key=lambda r: str(r["rel_path"]))

    # Stage B
    stage_b_targets, referenced_live, total_rasters = collect_stage_b_targets(args.force)
    print(
        f"\n[Stage B] Tracked+live rasters={total_rasters}, missing .webp={len(stage_b_targets)} "
        f"(workers={args.stage_b_workers})...",
        flush=True,
    )
    stage_b_results: list[dict[str, object]] = []
    if stage_b_targets:
        with ThreadPoolExecutor(max_workers=args.stage_b_workers) as pool:
            futs = {pool.submit(process_stage_b_item, rel): rel for rel in stage_b_targets}
            for i, fut in enumerate(as_completed(futs), 1):
                res = fut.result()
                stage_b_results.append(res)
                if i % 250 == 0 or i == len(stage_b_targets):
                    print(f"  [Stage B {i:04d}/{len(stage_b_targets)}] encoded...", flush=True)

    b_errors = [r for r in stage_b_results if r["error"]]
    b_ref_errors = [r for r in b_errors if str(r["rel_path"]) in referenced_live]
    b_unref_skipped = [r for r in b_errors if str(r["rel_path"]) not in referenced_live]
    b_ok = [r for r in stage_b_results if not r["error"]]

    # Stage C
    w_count, r_count, webm_count, poster_count = rebuild_manifest()
    elapsed = round(time.monotonic() - t0, 1)

    a_rungs_total = sum(len(r["rungs"]) for r in stage_a_results)  # type: ignore[arg-type]
    a_src_bytes = sum(int(r["src_bytes"]) for r in stage_a_results)
    a_top_avif = sum(int(r["rungs"][-1]["avif_bytes"]) for r in stage_a_results)  # type: ignore[index]
    a_top_webp = sum(int(r["rungs"][-1]["webp_bytes"]) for r in stage_a_results)  # type: ignore[index]

    b_orig_bytes = sum(int(r["orig_bytes"]) for r in b_ok)
    b_webp_bytes = sum(int(r["webp_bytes"]) for r in b_ok)

    report = {
        "elapsed_sec": elapsed,
        "stage_a": {
            "union": a_union,
            "already_upgraded": a_skipped,
            "upgraded_this_run": len(stage_a_results),
            "rungs_generated": a_rungs_total,
            "src_bytes": a_src_bytes,
            "top_avif_bytes": a_top_avif,
            "top_webp_bytes": a_top_webp,
            "items": stage_a_results,
        },
        "stage_b": {
            "total_rasters": total_rasters,
            "targeted": len(stage_b_targets),
            "encoded_ok": len(b_ok),
            "orig_bytes": b_orig_bytes,
            "webp_bytes": b_webp_bytes,
            "skipped_unreferenced_warnings": b_unref_skipped,
            "referenced_errors": b_ref_errors,
        },
        "manifest": {
            "webp_set": w_count,
            "responsive_media": r_count,
            "video_webm_set": webm_count,
            "video_posters": poster_count,
        },
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_bytes(json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8"))

    mb = 1_048_576
    print(f"\n=== PORTFOLIO MEDIA UPGRADE COMPLETE ({elapsed}s) ===", flush=True)
    print(
        f"Stage A: {len(stage_a_results)} plates -> {a_rungs_total} responsive AVIF/WebP rungs "
        f"(src {a_src_bytes/mb:.2f} MB -> top AVIF {a_top_avif/mb:.2f} MB | top WebP {a_top_webp/mb:.2f} MB)",
        flush=True,
    )
    print(
        f"Stage B: {len(b_ok)}/{len(stage_b_targets)} .webp siblings created "
        f"(orig {b_orig_bytes/mb:.2f} MB -> WebP {b_webp_bytes/mb:.2f} MB, saved {(b_orig_bytes-b_webp_bytes)/mb:.2f} MB)",
        flush=True,
    )
    if b_unref_skipped:
        print(f"Stage B skipped unreferenced decode warnings ({len(b_unref_skipped)}):")
        for e in b_unref_skipped:
            print(f"  - {e['rel_path']}: {e['error']}")
    print(
        f"Manifest js/webp-manifest.js: {w_count} WebP entries, {r_count} responsive AVIF entries, "
        f"{webm_count} WebMs, {poster_count} posters",
        flush=True,
    )

    if b_ref_errors:
        print(f"ERROR: {len(b_ref_errors)} referenced image(s) failed Stage B:")
        for e in b_ref_errors:
            print(f"  - {e['rel_path']}: {e['error']}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
