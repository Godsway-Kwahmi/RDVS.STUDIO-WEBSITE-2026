#!/usr/bin/env python3
"""Upgrade the 20 homepage slideshow plates (10-bit AVIF, WebP, Progressive JPEG)
and homepage/featured videos (2-pass VP9 WebM, H.264 High CRF 18 MP4, Frame-1 posters,
and 720p Grid Loop), then emit js/webp-manifest.js and scratch/homepage_upgrade_report.json.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import unquote

import imageio_ffmpeg
from PIL import Image, ImageOps


ROOT = Path(__file__).resolve().parent.parent
BACKUP_ROOT = ROOT / "scratch" / "media_backup_originals"
REPORT_PATH = ROOT / "scratch" / "homepage_upgrade_report.json"
MANIFEST_PATH = ROOT / "js" / "webp-manifest.js"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

TARGET_WIDTHS = (640, 1280, 1920, 2560)
GRAPHIC_SLUGS = ("elo-tv", "ceeander", "rdvs-intro", "trumpet-africa", "bfa")

HOMEPAGE_VIDEOS = [
    "assets/videos/dyv/dyv-film.mp4",
    "assets/videos/caustics-rnd/caustics-rnd-film.mp4",
    "assets/videos/elo-tv/elo-tv-logo-16x9-v2.mp4",
    "assets/videos/1981/1981-film.mp4",
    "assets/videos/ceeander/ceeander-motion.mp4",
    "assets/videos/mound/mound-film.mp4",
    "assets/videos/trumpet-africa-ident/trumpet-africa.mp4",
    "assets/videos/trumpet-africa-ident/trumpet-africa-moonlit.mp4",
    "assets/videos/rdvs-intro/rdvs-intro-film-desktop.mp4",
    "assets/videos/rdvs-intro/rdvs-intro-film-laptop.mp4",
    "assets/videos/rdvs-intro/rdvs-intro-film-phone.mp4",
    "assets/videos/rdvs-intro/rdvs-intro-film-phone-large.mp4",
    "assets/videos/rdvs-intro/rdvs-intro-film-tablet-landscape.mp4",
    "assets/videos/rdvs-intro/rdvs-intro-film-tablet-portrait.mp4",
    "assets/videos/villa-aggregate/villa-aggregate-film.mp4",
]

IMG_REF_RE = re.compile(
    r"""(assets/images/[^"'`<>()\r\n]+?\.(?:jpe?g|png))(?=["'`\s?#,)\\]|$)""",
    re.IGNORECASE,
)


def resolve_asset_path(raw_ref: str) -> Path | None:
    rel = unquote(raw_ref).replace("\\", "/").lstrip("./")
    p = ROOT / rel
    if p.is_file():
        return p
    raw_p = ROOT / raw_ref.replace("\\", "/").lstrip("./")
    if raw_p.is_file():
        return raw_p
    return None


def extract_index_slides() -> list[dict[str, object]]:
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    parts = re.split(r'(?=<div class="slide\b)', html)[1:21]
    slides: list[dict[str, object]] = []
    for idx, chunk in enumerate(parts, 1):
        chunk = chunk.split("</section>", 1)[0]
        alt_m = re.search(r'alt="([^"]+)"', chunk)
        title = alt_m.group(1).strip() if alt_m else f"Slide {idx:02d}"
        refs: list[str] = []
        for m in IMG_REF_RE.finditer(chunk):
            resolved = resolve_asset_path(m.group(1))
            if resolved is not None:
                rel = resolved.relative_to(ROOT).as_posix()
                if rel not in refs:
                    refs.append(rel)
        for rel in refs:
            label = title
            if len(refs) > 1:
                variant = Path(rel).stem.replace("rdvs-intro-film-frame-", "")
                label = f"{title} ({variant})"
            slides.append({
                "slide": idx,
                "title": title,
                "label": label,
                "rel_path": rel,
            })
    return slides


def unique_temp_path(suffix: str) -> str:
    return os.path.join(
        tempfile.gettempdir(),
        f"rdvs_{os.getpid()}_{threading.get_ident()}_{abs(hash(suffix)) % 100000}{suffix}",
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
    """Move src -> dst resiliently across volumes or Dropbox locks."""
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


def compute_rungs(orig_w: int) -> list[int]:
    rungs = [w for w in TARGET_WIDTHS if w <= orig_w]
    if orig_w < 2560 and orig_w not in rungs:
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


def encode_still_plate(entry: dict[str, object]) -> dict[str, object]:
    rel_path = str(entry["rel_path"])
    src_path = ROOT / rel_path
    backup_path = BACKUP_ROOT / rel_path
    master_path = backup_path if backup_path.is_file() else src_path
    ext = src_path.suffix.lower()
    is_jpeg = ext in (".jpg", ".jpeg")
    is_graphic = any(slug in rel_path for slug in GRAPHIC_SLUGS)

    orig_bytes = master_path.stat().st_size
    with Image.open(master_path) as raw_im:
        icc_profile = raw_im.info.get("icc_profile")
        im = ImageOps.exif_transpose(raw_im)
        im.load()
        orig_w, orig_h = im.size
        has_alpha = detect_alpha(im)

    rungs = compute_rungs(orig_w)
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

        # 1. 10-bit AVIF (FFmpeg libaom yuv420p10le for opaque, Pillow AVIF for alpha)
        if has_alpha:
            rgba = resized.convert("RGBA") if resized.mode != "RGBA" else resized
            av_kwargs: dict[str, object] = {"format": "AVIF", "quality": 80, "speed": 6}
            if icc_profile:
                av_kwargs["icc_profile"] = icc_profile
            rgba.save(avif_out, **av_kwargs)
            with Image.open(avif_out) as verify:
                verify.load()
        else:
            encode_10bit_avif_ffmpeg(resized, avif_out)

        # 2. WebP Q88 method 6
        if has_alpha:
            w_im = resized.convert("RGBA") if resized.mode != "RGBA" else resized
        elif resized.mode not in ("RGB", "RGBA"):
            w_im = resized.convert("RGB")
        else:
            w_im = resized
        w_kwargs: dict[str, object] = {"format": "WEBP", "quality": 88, "method": 6}
        if icc_profile:
            w_kwargs["icc_profile"] = icc_profile
        w_im.save(webp_out, **w_kwargs)

        # 3. Progressive JPEG Q88 (4:4:4 chroma for graphic/type plates)
        jpg_bytes = None
        if is_jpeg and jpg_out is not None:
            if resized.mode in ("RGBA", "LA"):
                j_im = Image.new("RGB", resized.size, (255, 255, 255))
                j_im.paste(resized, mask=resized.getchannel("A"))
            elif resized.mode != "RGB":
                j_im = resized.convert("RGB")
            else:
                j_im = resized
            j_kwargs: dict[str, object] = {
                "format": "JPEG",
                "quality": 88,
                "progressive": True,
                "optimize": True,
                "subsampling": 0 if is_graphic else 2,
            }
            if icc_profile:
                j_kwargs["icc_profile"] = icc_profile
            j_im.save(jpg_out, **j_kwargs)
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

    # Keep top .webp sibling synchronized
    top_rung = rung_records[-1]
    top_webp = ROOT / str(top_rung["webp"])
    safe_copy(top_webp, src_path.with_name(src_path.name + ".webp"))

    # Update primary fallback for JPEGs if smaller than master or downscaled from >2560
    if is_jpeg and top_rung["jpg"]:
        top_jpg = ROOT / str(top_rung["jpg"])
        if not backup_path.exists():
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            safe_copy(src_path, backup_path)
            master_path = backup_path
        if top_jpg.stat().st_size < orig_bytes or orig_w > 2560:
            safe_copy(top_jpg, src_path)

    return {
        "slide": entry["slide"],
        "title": entry["title"],
        "label": entry["label"],
        "rel_path": rel_path,
        "master_rel": master_path.relative_to(ROOT).as_posix(),
        "fallback_rel": rel_path,
        "orig_w": orig_w,
        "orig_h": orig_h,
        "orig_bytes": orig_bytes,
        "fallback_bytes": src_path.stat().st_size,
        "has_alpha": has_alpha,
        "has_icc": bool(icc_profile),
        "is_graphic": is_graphic,
        "rungs": rung_records,
    }


def probe_video_stream(path: Path) -> tuple[bool, int, int, str]:
    res = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    has_audio = "Audio:" in res.stderr
    w, h, pix = 1920, 1080, ""
    for line in res.stderr.splitlines():
        if "Video:" in line:
            dm = re.search(r"(\d{3,4})x(\d{3,4})", line)
            if dm:
                w, h = int(dm.group(1)), int(dm.group(2))
            pm = re.search(r",\s*(yuv\w+)", line)
            if pm:
                pix = pm.group(1)
            break
    return has_audio, w, h, pix


def encode_vp9_2pass(src: Path, dst: Path, vf: str, has_audio: bool, extra_args: list[str] | None = None) -> None:
    log_prefix = os.path.join(
        tempfile.gettempdir(),
        f"rdvs_vp9_{os.getpid()}_{threading.get_ident()}_{abs(hash(dst.as_posix())) % 100000}",
    )
    tmp_webm = unique_temp_path(".webm")
    extra = extra_args or []
    try:
        p1 = [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src), *extra, "-vf", vf,
            "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "24", "-pix_fmt", "yuv420p",
            "-row-mt", "1", "-tile-columns", "2", "-threads", "4", "-cpu-used", "4",
            "-pass", "1", "-passlogfile", log_prefix, "-an", "-f", "null", os.devnull,
        ]
        r1 = subprocess.run(p1, capture_output=True, text=True)
        if r1.returncode != 0:
            raise RuntimeError(f"VP9 pass 1 failed on {src.name}: {r1.stderr.strip()}")

        p2 = [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src), *extra, "-vf", vf,
            "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "24", "-pix_fmt", "yuv420p",
            "-row-mt", "1", "-tile-columns", "2", "-threads", "4", "-cpu-used", "2",
            "-pass", "2", "-passlogfile", log_prefix,
        ]
        if has_audio:
            p2.extend(["-c:a", "libopus", "-b:a", "128k"])
        else:
            p2.append("-an")
        p2.append(tmp_webm)
        r2 = subprocess.run(p2, capture_output=True, text=True)
        if r2.returncode != 0:
            raise RuntimeError(f"VP9 pass 2 failed on {src.name}: {r2.stderr.strip()}")

        safe_move(tmp_webm, dst)
    finally:
        for fn in (tmp_webm, f"{log_prefix}-0.log"):
            if os.path.exists(fn):
                try:
                    os.unlink(fn)
                except OSError:
                    pass


def encode_h264_high(src: Path, dst: Path, vf: str, has_audio: bool, extra_args: list[str] | None = None) -> None:
    tmp_mp4 = unique_temp_path(".mp4")
    extra = extra_args or []
    try:
        cmd = [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src), *extra, "-vf", vf,
            "-c:v", "libx264", "-profile:v", "high", "-level", "4.1",
            "-crf", "18", "-preset", "slow", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
        ]
        if has_audio:
            cmd.extend(["-c:a", "aac", "-b:a", "128k", "-ar", "44100"])
        else:
            cmd.append("-an")
        cmd.append(tmp_mp4)
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"H.264 encode failed on {src.name}: {res.stderr.strip()}")
        safe_move(tmp_mp4, dst)
    finally:
        if os.path.exists(tmp_mp4):
            try:
                os.unlink(tmp_mp4)
            except OSError:
                pass


def extract_frame1_posters(master_vid: Path) -> dict[str, str]:
    stem_dir = master_vid_to_live_stem(master_vid)
    tmp_png = unique_temp_path(".png")
    try:
        res = subprocess.run(
            [
                FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(master_vid),
                "-vf", "select=eq(n\\,0),scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-vframes", "1", tmp_png,
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Frame 1 extract failed on {master_vid.name}: {res.stderr.strip()}")
        with Image.open(tmp_png) as pim:
            im = pim.convert("RGB")
            im.load()

        jpg_path = Path(f"{stem_dir}.poster.jpg")
        webp_path = Path(f"{stem_dir}.poster.webp")
        avif_path = Path(f"{stem_dir}.poster.avif")

        im.save(jpg_path, format="JPEG", quality=88, progressive=True, optimize=True)
        im.save(webp_path, format="WEBP", quality=88, method=6)
        encode_10bit_avif_ffmpeg(im, avif_path)
        return {
            "jpg": jpg_path.relative_to(ROOT).as_posix(),
            "webp": webp_path.relative_to(ROOT).as_posix(),
            "avif": avif_path.relative_to(ROOT).as_posix(),
        }
    finally:
        if os.path.exists(tmp_png):
            try:
                os.unlink(tmp_png)
            except OSError:
                pass


def master_vid_to_live_stem(master_vid: Path) -> Path:
    rel = master_vid.relative_to(BACKUP_ROOT)
    live_mp4 = ROOT / rel
    return live_mp4.with_suffix("")


def process_one_video(rel_vid: str) -> dict[str, object] | None:
    live_mp4 = ROOT / rel_vid
    if not live_mp4.is_file():
        return None

    backup_mp4 = BACKUP_ROOT / rel_vid
    if not backup_mp4.is_file():
        backup_mp4.parent.mkdir(parents=True, exist_ok=True)
        safe_copy(live_mp4, backup_mp4)

    master_mp4 = backup_mp4
    orig_bytes = master_mp4.stat().st_size
    has_audio, vw, vh, pix_fmt = probe_video_stream(master_mp4)
    vf_even = "scale=trunc(iw/2)*2:trunc(ih/2)*2"

    webm_path = live_mp4.with_suffix(".webm")
    encode_vp9_2pass(master_mp4, webm_path, vf_even, has_audio)

    tmp_h264 = Path(unique_temp_path("_live.mp4"))
    h264_replaced = False
    try:
        encode_h264_high(master_mp4, tmp_h264, vf_even, has_audio)
        new_h264_bytes = tmp_h264.stat().st_size
        # Replace if smaller OR fixing incompatible yuv422p pixel format
        if new_h264_bytes < orig_bytes or (pix_fmt and pix_fmt != "yuv420p"):
            safe_move(tmp_h264, live_mp4)
            h264_replaced = True
    finally:
        if tmp_h264.exists():
            try:
                tmp_h264.unlink()
            except OSError:
                pass

    posters = extract_frame1_posters(master_mp4)

    loop_info = None
    if rel_vid == "assets/videos/villa-aggregate/villa-aggregate-film.mp4":
        loop_webm = live_mp4.parent / "villa-aggregate-loop-720p.webm"
        loop_mp4 = live_mp4.parent / "villa-aggregate-loop-720p.mp4"
        vf_loop = "scale=-2:'min(720,ih)',scale=trunc(iw/2)*2:trunc(ih/2)*2"
        encode_vp9_2pass(master_mp4, loop_webm, vf_loop, False, extra_args=["-t", "7"])
        encode_h264_high(master_mp4, loop_mp4, vf_loop, False, extra_args=["-t", "7"])
        loop_info = {
            "webm": loop_webm.relative_to(ROOT).as_posix(),
            "webm_bytes": loop_webm.stat().st_size,
            "mp4": loop_mp4.relative_to(ROOT).as_posix(),
            "mp4_bytes": loop_mp4.stat().st_size,
        }

    return {
        "rel_path": rel_vid,
        "master_rel": master_mp4.relative_to(ROOT).as_posix(),
        "width": vw,
        "height": vh,
        "orig_pix_fmt": pix_fmt,
        "has_audio": has_audio,
        "orig_bytes": orig_bytes,
        "h264_bytes": live_mp4.stat().st_size,
        "h264_replaced": h264_replaced,
        "webm_rel": webm_path.relative_to(ROOT).as_posix(),
        "webm_bytes": webm_path.stat().st_size,
        "posters": posters,
        "grid_loop": loop_info,
    }


def write_manifest(still_reports: list[dict[str, object]], video_reports: list[dict[str, object]]) -> None:
    # Keep all existing js/main.js + js/slide-pool.json portfolio WebP siblings + any video posters
    pool_text = (ROOT / "js" / "main.js").read_text(encoding="utf-8", errors="ignore")
    slide_pool_json = ROOT / "js" / "slide-pool.json"
    if slide_pool_json.is_file():
        pool_text += "\n" + slide_pool_json.read_text(encoding="utf-8", errors="ignore")
    webp_set: set[str] = set()
    for m in IMG_REF_RE.finditer(pool_text):
        p = resolve_asset_path(m.group(1))
        if p is not None and p.with_name(p.name + ".webp").is_file():
            webp_set.add(p.relative_to(ROOT).as_posix())
    for vr in video_reports:
        posters = vr.get("posters", {})
        if isinstance(posters, dict) and posters.get("jpg") and posters.get("webp"):
            webp_set.add(str(posters["jpg"]))

    responsive_media: dict[str, object] = {}
    for sr in still_reports:
        rel = str(sr["rel_path"])
        widths = [int(r["width"]) for r in sr["rungs"]]  # type: ignore[index]
        responsive_media[rel] = {
            "widths": widths,
            "avif": True,
            "webp": True,
            "jpg": any(bool(r["jpg"]) for r in sr["rungs"]),  # type: ignore[index]
        }

    video_webm_list = sorted(
        str(vr["rel_path"])
        for vr in video_reports
        if (ROOT / str(vr["webm_rel"])).is_file() and int(vr["webm_bytes"]) < int(vr["h264_bytes"])
    )
    video_posters = {
        str(vr["rel_path"]): vr["posters"]
        for vr in video_reports
    }

    content = (
        "// Auto-generated by scripts/upgrade_homepage_media.py & scripts/optimize_images.py\n"
        "// Lists portfolio WebP siblings, homepage responsive 10-bit AVIF/WebP/JPEG rungs, and dual-codec video metadata.\n"
        f"window.RDVS_WEBP_SET = new Set({json.dumps(sorted(webp_set), indent=2, ensure_ascii=False)});\n"
        f"window.RDVS_RESPONSIVE_MEDIA = {json.dumps(responsive_media, indent=2, ensure_ascii=False)};\n"
        f"window.RDVS_VIDEO_WEBM_SET = new Set({json.dumps(video_webm_list, indent=2, ensure_ascii=False)});\n"
        f"window.RDVS_VIDEO_POSTERS = {json.dumps(video_posters, indent=2, ensure_ascii=False)};\n"
    )
    MANIFEST_PATH.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Upgrade 20 homepage plates (AVIF/WebP/JPEG) and slide videos.")
    parser.add_argument("--img-workers", type=int, default=4)
    parser.add_argument("--vid-workers", type=int, default=3)
    args = parser.parse_args()

    slide_entries = extract_index_slides()
    print(f"Discovered {len(slide_entries)} homepage plate entries across 20 slides.", flush=True)

    still_reports: list[dict[str, object]] = []
    with ThreadPoolExecutor(max_workers=args.img_workers) as pool:
        futs = {pool.submit(encode_still_plate, entry): entry for entry in slide_entries}
        for i, fut in enumerate(as_completed(futs), 1):
            rep = fut.result()
            still_reports.append(rep)
            top = rep["rungs"][-1]  # type: ignore[index]
            print(
                f"  [IMG {i:02d}/{len(slide_entries)}] S{rep['slide']:02d} {Path(str(rep['rel_path'])).name}: "
                f"orig={int(rep['orig_bytes'])/1024:.0f}KB -> top AVIF={int(top['avif_bytes'])/1024:.0f}KB "
                f"({top['width']}w), WebP={int(top['webp_bytes'])/1024:.0f}KB",
                flush=True,
            )

    still_reports.sort(key=lambda r: (int(r["slide"]), str(r["rel_path"])))

    print(f"\nProcessing {len(HOMEPAGE_VIDEOS)} homepage/featured videos (2-pass VP9 + H.264 High crf 18 + Frame-1 posters)...", flush=True)
    video_reports: list[dict[str, object]] = []
    with ThreadPoolExecutor(max_workers=args.vid_workers) as pool:
        futs = {pool.submit(process_one_video, rel_v): rel_v for rel_v in HOMEPAGE_VIDEOS}
        for i, fut in enumerate(as_completed(futs), 1):
            vrep = fut.result()
            if vrep is not None:
                video_reports.append(vrep)
                print(
                    f"  [VID {i:02d}/{len(HOMEPAGE_VIDEOS)}] {Path(str(vrep['rel_path'])).name}: "
                    f"orig={int(vrep['orig_bytes'])/1048576:.2f}MB -> VP9={int(vrep['webm_bytes'])/1048576:.2f}MB, "
                    f"H264={int(vrep['h264_bytes'])/1048576:.2f}MB (replaced={vrep['h264_replaced']})",
                    flush=True,
                )

    video_reports.sort(key=lambda r: HOMEPAGE_VIDEOS.index(str(r["rel_path"])))

    write_manifest(still_reports, video_reports)

    tot_orig = sum(int(r["orig_bytes"]) for r in still_reports)
    tot_top_avif = sum(int(r["rungs"][-1]["avif_bytes"]) for r in still_reports)  # type: ignore[index]
    tot_top_webp = sum(int(r["rungs"][-1]["webp_bytes"]) for r in still_reports)  # type: ignore[index]
    tot_fallback = sum(int(r["fallback_bytes"]) for r in still_reports)

    v_orig = sum(int(v["orig_bytes"]) for v in video_reports)
    v_webm = sum(int(v["webm_bytes"]) for v in video_reports)
    v_h264 = sum(int(v["h264_bytes"]) for v in video_reports)

    report = {
        "stills_summary": {
            "count": len(still_reports),
            "orig_bytes": tot_orig,
            "top_avif_bytes": tot_top_avif,
            "top_webp_bytes": tot_top_webp,
            "fallback_bytes": tot_fallback,
        },
        "videos_summary": {
            "count": len(video_reports),
            "orig_bytes": v_orig,
            "webm_bytes": v_webm,
            "h264_bytes": v_h264,
        },
        "stills": still_reports,
        "videos": video_reports,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    mb = 1_048_576
    print("\n=== HOMEPAGE MEDIA UPGRADE COMPLETE ===", flush=True)
    print(
        f"25 Stills: orig {tot_orig/mb:.2f} MB -> top 10-bit AVIF {tot_top_avif/mb:.2f} MB | "
        f"top WebP {tot_top_webp/mb:.2f} MB | fallback {tot_fallback/mb:.2f} MB",
        flush=True,
    )
    print(
        f"{len(video_reports)} Videos: orig {v_orig/mb:.2f} MB -> 2-pass VP9 WebM {v_webm/mb:.2f} MB | "
        f"H.264 High crf 18 {v_h264/mb:.2f} MB",
        flush=True,
    )
    print(f"Manifest written: {MANIFEST_PATH}", flush=True)
    print(f"Report written:   {REPORT_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
