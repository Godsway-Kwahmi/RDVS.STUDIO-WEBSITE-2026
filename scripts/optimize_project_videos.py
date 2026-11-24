#!/usr/bin/env python3
"""Optimize the 23 live >10 MB project videos and generate 7s 720p Grid Loops for work.html.

Part 1: Encodes the 23 live unoptimized >10 MB project .mp4 videos into resolution-tuned
        H.264 High L4.1 + strict-smaller 2-pass VP9 .webm + Frame-1 posters.
Part 2: Generates 7-second 720p audio-stripped Grid Loops (-loop-720p.webm & .mp4)
        for heavy autoplaying video cards on work.html.

Untouched masters are backed up once under scratch/media_backup_originals/.
Leaves showreel.html and rdvs-showreel-2026.mp4 untouched.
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

import imageio_ffmpeg
from PIL import Image


ROOT = Path(__file__).resolve().parent.parent
BACKUP_ROOT = ROOT / "scratch" / "media_backup_originals"
REPORT_PATH = ROOT / "scratch" / "project_videos_report.json"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

TARGET_PROJECT_VIDEOS = [
    {"rel": "assets/videos/41-barham/barham-360-walkthrough.mp4", "is_360": True},
    {"rel": "assets/videos/advantage-place/advantage-place-anim.mp4"},
    {"rel": "assets/videos/of-sunsets/of-sunsets-film.mp4"},
    {"rel": "assets/videos/tower-cascades/tower-cascades-film.mp4"},
    {"rel": "assets/videos/jhk-investment/jhk-investment-flythrough.mp4"},
    {"rel": "assets/videos/jm-spots/jm-spots-film.mp4"},
    {"rel": "assets/videos/1hive/1hive-villas.mp4"},
    {"rel": "assets/videos/1hive/1hive-vr-tour.mp4", "low_bitrate_long": True},
    {"rel": "assets/videos/tedxharambee/tedxharambee-film.mp4"},
    {"rel": "assets/videos/emerge-ident/emerge-showreel.mp4"},
    {"rel": "assets/videos/akyea-residence/akyea-residence-film.mp4"},
    {"rel": "assets/videos/beautiful-choices/beautiful-choices-anim.mp4"},
    {"rel": "assets/videos/watsons-place/watsons-place-film.mp4"},
    {"rel": "assets/videos/funko-ridge/funko-bedroom.mp4"},
    {"rel": "assets/videos/ttd/ttd-film.mp4"},
    {"rel": "assets/videos/funko-ridge/funko-kitchen.mp4"},
    {"rel": "assets/videos/six-acres/six-acres-film.mp4", "cap_1080": True},
    {"rel": "assets/videos/jhk-investment/jhk-investment-wip-environment-rigs.mp4", "low_bitrate_long": True},
    {"rel": "assets/videos/funko-ridge/funko-terrace.mp4"},
    {"rel": "assets/videos/elo-conference/elo-conference-film.mp4"},
    {"rel": "assets/videos/moty/moty-intro.mp4"},
    {"rel": "assets/videos/ahero/ahero-film.mp4"},
    {"rel": "assets/videos/ackon-desk/ackon-desk-film.mp4"},
]

GRID_LOOP_SOURCES = [
    "assets/videos/trumpet-africa-ident/trumpet-africa.mp4",
    "assets/videos/hfc-tvc/hfc-commercial.mp4",
    "assets/videos/funko-ridge/funko-kitchen.mp4",
    "assets/videos/d-e-t-a-i-l-s/details-film.mp4",
    "assets/videos/ceeander/ceeander-motion.mp4",
    "assets/videos/caustics-rnd/caustics-rnd-film.mp4",
    "assets/videos/ackon-desk/ackon-desk-film.mp4",
    "assets/videos/ahero/ahero-film.mp4",
    "assets/videos/line-e-float-i/line-e-float-i-film.mp4",
]


def unique_temp_path(tag: str, suffix: str) -> str:
    return os.path.join(
        tempfile.gettempdir(),
        f"rdvs_proj_{os.getpid()}_{threading.get_ident()}_{abs(hash(tag)) % 100000}{suffix}",
    )


def safe_copy(src: Path, dst: Path) -> None:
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
            if tmp.exists():
                try:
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


def ensure_backup(rel: str) -> Path:
    live = ROOT / rel
    bak = BACKUP_ROOT / rel
    if not bak.is_file():
        bak.parent.mkdir(parents=True, exist_ok=True)
        safe_copy(live, bak)
    return bak


def probe_video_stream(path: Path) -> tuple[bool, int, int, str, float]:
    res = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    has_audio = "Audio:" in res.stderr
    w, h, pix = 1920, 1080, ""
    dur = 0.0
    dm_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", res.stderr)
    if dm_dur:
        dur = int(dm_dur.group(1)) * 3600 + int(dm_dur.group(2)) * 60 + float(dm_dur.group(3))
    for line in res.stderr.splitlines():
        if "Video:" in line:
            dm = re.search(r"(\d{3,4})x(\d{3,4})", line)
            if dm:
                w, h = int(dm.group(1)), int(dm.group(2))
            pm = re.search(r",\s*(yuv\w+)", line)
            if pm:
                pix = pm.group(1)
            break
    return has_audio, w, h, pix, dur


def h264_params_for(w: int, h: int, is_360: bool, low_bitrate_long: bool, cap_1080: bool) -> tuple[str, str, str]:
    crf = "23" if low_bitrate_long else "21"
    if is_360:
        return crf, "6M", "12M"
    if cap_1080 or min(w, h) >= 1080 or max(w, h) >= 1920:
        return crf, "5M", "10M"
    if max(w, h) >= 1280:
        return crf, "2500k", "5M"
    return crf, "1200k", "2400k"


def encode_h264_mp4(
    src: Path,
    out_tmp: Path,
    vf: str,
    crf: str,
    maxrate: str | None,
    bufsize: str | None,
    has_audio: bool,
    extra_args: list[str] | None = None,
) -> None:
    extra = extra_args or []
    cmd = [
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src), *extra, "-vf", vf,
        "-c:v", "libx264", "-profile:v", "high", "-level", "4.1",
        "-crf", crf, "-preset", "slow", "-pix_fmt", "yuv420p",
    ]
    if maxrate and bufsize:
        cmd.extend(["-maxrate", maxrate, "-bufsize", bufsize])
    cmd.extend(["-movflags", "+faststart"])
    if has_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "128k", "-ar", "44100"])
    else:
        cmd.append("-an")
    cmd.append(str(out_tmp))
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"H.264 encode failed on {src.name}: {res.stderr.strip()}")


def encode_vp9_2pass_tmp(
    src: Path,
    out_tmp: Path,
    vf: str,
    crf: str,
    has_audio: bool,
    extra_args: list[str] | None = None,
) -> None:
    log_prefix = unique_temp_path(f"{src.name}_{out_tmp.name}", "_vp9")
    extra = extra_args or []
    try:
        p1 = [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src), *extra, "-vf", vf,
            "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", crf, "-pix_fmt", "yuv420p",
            "-row-mt", "1", "-tile-columns", "2", "-threads", "4", "-cpu-used", "4",
            "-pass", "1", "-passlogfile", log_prefix, "-an", "-f", "null", os.devnull,
        ]
        r1 = subprocess.run(p1, capture_output=True, text=True)
        if r1.returncode != 0:
            raise RuntimeError(f"VP9 pass 1 failed on {src.name}: {r1.stderr.strip()}")

        p2 = [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src), *extra, "-vf", vf,
            "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", crf, "-pix_fmt", "yuv420p",
            "-row-mt", "1", "-tile-columns", "2", "-threads", "4", "-cpu-used", "3",
            "-pass", "2", "-passlogfile", log_prefix,
        ]
        if has_audio:
            p2.extend(["-c:a", "libopus", "-b:a", "96k"])
        else:
            p2.append("-an")
        p2.append(str(out_tmp))
        r2 = subprocess.run(p2, capture_output=True, text=True)
        if r2.returncode != 0:
            raise RuntimeError(f"VP9 pass 2 failed on {src.name}: {r2.stderr.strip()}")
    finally:
        for fn in (f"{log_prefix}-0.log",):
            if os.path.exists(fn):
                try:
                    os.unlink(fn)
                except OSError:
                    pass


def ensure_posters(master: Path, live_mp4: Path) -> dict[str, str]:
    stem = live_mp4.with_suffix("")
    jpg_path = Path(f"{stem}.poster.jpg")
    webp_path = Path(f"{stem}.poster.webp")
    if not (jpg_path.is_file() and webp_path.is_file()):
        tmp_png = unique_temp_path(f"{master.name}_poster", ".png")
        try:
            res = subprocess.run(
                [
                    FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(master),
                    "-vf", "select=eq(n\\,0),scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    "-vframes", "1", tmp_png,
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise RuntimeError(f"Poster extract failed on {master.name}: {res.stderr.strip()}")
            with Image.open(tmp_png) as pim:
                im = pim.convert("RGB")
                im.load()
            tmp_jpg = Path(unique_temp_path(f"{master.name}_pjpg", ".jpg"))
            tmp_webp = Path(unique_temp_path(f"{master.name}_pwebp", ".webp"))
            try:
                im.save(tmp_jpg, format="JPEG", quality=88, progressive=True, optimize=True)
                im.save(tmp_webp, format="WEBP", quality=88, method=6)
                safe_move(tmp_jpg, jpg_path)
                safe_move(tmp_webp, webp_path)
            finally:
                for t in (tmp_jpg, tmp_webp):
                    if t.exists():
                        t.unlink(missing_ok=True)
        finally:
            if os.path.exists(tmp_png):
                try:
                    os.unlink(tmp_png)
                except OSError:
                    pass
    return {
        "jpg": jpg_path.relative_to(ROOT).as_posix(),
        "webp": webp_path.relative_to(ROOT).as_posix(),
    }


def process_project_video(spec: dict[str, object]) -> dict[str, object]:
    rel = str(spec["rel"])
    is_360 = bool(spec.get("is_360", False))
    low_bitrate_long = bool(spec.get("low_bitrate_long", False))
    cap_1080 = bool(spec.get("cap_1080", False))

    live_mp4 = ROOT / rel
    if not live_mp4.is_file():
        raise FileNotFoundError(f"Missing target video: {rel}")

    master = ensure_backup(rel)
    orig_bytes = master.stat().st_size
    has_audio, vw, vh, pix_fmt, dur = probe_video_stream(master)

    vf = (
        "scale=-2:'min(1080,ih)',scale=trunc(iw/2)*2:trunc(ih/2)*2"
        if cap_1080
        else "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    )
    h_crf, maxrate, bufsize = h264_params_for(vw, vh, is_360, low_bitrate_long, cap_1080)

    tmp_mp4 = Path(unique_temp_path(f"{rel}_mp4", ".mp4"))
    h264_replaced = False
    try:
        encode_h264_mp4(master, tmp_mp4, vf, h_crf, maxrate, bufsize, has_audio)
        cand_bytes = tmp_mp4.stat().st_size
        if cand_bytes < orig_bytes * 0.95 or (pix_fmt and pix_fmt != "yuv420p"):
            safe_move(tmp_mp4, live_mp4)
            h264_replaced = True
    finally:
        if tmp_mp4.exists():
            tmp_mp4.unlink(missing_ok=True)

    final_mp4_bytes = live_mp4.stat().st_size
    webm_path = live_mp4.with_suffix(".webm")
    webm_kept = False
    webm_bytes: int | None = None

    if not is_360:
        vp9_crf = "31" if low_bitrate_long else "28"
        tmp_webm = Path(unique_temp_path(f"{rel}_vp9", ".webm"))
        try:
            encode_vp9_2pass_tmp(master, tmp_webm, vf, vp9_crf, has_audio)
            cand_webm_bytes = tmp_webm.stat().st_size
            if cand_webm_bytes < final_mp4_bytes * 0.90:
                safe_move(tmp_webm, webm_path)
                webm_kept = True
                webm_bytes = webm_path.stat().st_size
            elif webm_path.is_file():
                webm_path.unlink(missing_ok=True)
        finally:
            if tmp_webm.exists():
                tmp_webm.unlink(missing_ok=True)

    posters = ensure_posters(master, live_mp4)

    return {
        "rel_path": rel,
        "master_rel": master.relative_to(ROOT).as_posix(),
        "width": vw,
        "height": vh,
        "duration_s": round(dur, 1),
        "has_audio": has_audio,
        "is_360": is_360,
        "orig_bytes": orig_bytes,
        "h264_bytes": final_mp4_bytes,
        "h264_replaced": h264_replaced,
        "webm_rel": webm_path.relative_to(ROOT).as_posix() if webm_kept else None,
        "webm_bytes": webm_bytes,
        "posters": posters,
    }


def generate_grid_loop(rel: str) -> dict[str, object]:
    live_mp4 = ROOT / rel
    if not live_mp4.is_file():
        raise FileNotFoundError(f"Missing grid loop source: {rel}")

    master = ensure_backup(rel)
    stem = live_mp4.stem
    base_name = stem[:-5] if stem.endswith("-film") else stem
    # Keep consistent "-loop-720p" naming derived from the source filename stem
    # e.g. trumpet-africa.mp4 -> trumpet-africa-loop-720p.{webm,mp4}
    #      caustics-rnd-film.mp4 -> caustics-rnd-film-loop-720p.{webm,mp4}
    loop_stem = f"{stem}-loop-720p"
    out_webm = live_mp4.parent / f"{loop_stem}.webm"
    out_mp4 = live_mp4.parent / f"{loop_stem}.mp4"
    _ = base_name

    vf_loop = "scale=-2:'min(720,ih)',scale=trunc(iw/2)*2:trunc(ih/2)*2"
    tmp_webm = Path(unique_temp_path(f"{rel}_loop_webm", ".webm"))
    tmp_mp4 = Path(unique_temp_path(f"{rel}_loop_mp4", ".mp4"))
    try:
        encode_vp9_2pass_tmp(master, tmp_webm, vf_loop, "28", False, extra_args=["-t", "7"])
        safe_move(tmp_webm, out_webm)

        encode_h264_mp4(master, tmp_mp4, vf_loop, "22", "2500k", "5M", False, extra_args=["-t", "7"])
        safe_move(tmp_mp4, out_mp4)
    finally:
        for t in (tmp_webm, tmp_mp4):
            if t.exists():
                t.unlink(missing_ok=True)

    return {
        "source_rel": rel,
        "source_bytes": master.stat().st_size,
        "loop_webm": out_webm.relative_to(ROOT).as_posix(),
        "loop_webm_bytes": out_webm.stat().st_size,
        "loop_mp4": out_mp4.relative_to(ROOT).as_posix(),
        "loop_mp4_bytes": out_mp4.stat().st_size,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Optimize >10 MB project videos and build 720p Grid Loops.")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()

    print(f"=== PART 1: Optimizing {len(TARGET_PROJECT_VIDEOS)} >10 MB project videos ===", flush=True)
    video_results: list[dict[str, object]] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(process_project_video, spec): spec["rel"] for spec in TARGET_PROJECT_VIDEOS}
        for i, fut in enumerate(as_completed(futs), 1):
            rep = fut.result()
            video_results.append(rep)
            mb = 1_048_576
            wb = f"{int(rep['webm_bytes'])/mb:.2f}MB" if rep["webm_bytes"] is not None else "skipped"
            print(
                f"  [VID {i:02d}/{len(TARGET_PROJECT_VIDEOS)}] {Path(str(rep['rel_path'])).name}: "
                f"orig={int(rep['orig_bytes'])/mb:.2f}MB -> H264={int(rep['h264_bytes'])/mb:.2f}MB "
                f"(replaced={rep['h264_replaced']}), VP9={wb}",
                flush=True,
            )

    order_map = {str(s["rel"]): idx for idx, s in enumerate(TARGET_PROJECT_VIDEOS)}
    video_results.sort(key=lambda r: order_map[str(r["rel_path"])])

    print(f"\n=== PART 2: Generating {len(GRID_LOOP_SOURCES)} 720p 7s work.html Grid Loops ===", flush=True)
    loop_results: list[dict[str, object]] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(generate_grid_loop, rel): rel for rel in GRID_LOOP_SOURCES}
        for i, fut in enumerate(as_completed(futs), 1):
            lrep = fut.result()
            loop_results.append(lrep)
            mb = 1_048_576
            print(
                f"  [LOOP {i:02d}/{len(GRID_LOOP_SOURCES)}] {Path(str(lrep['loop_webm'])).name}: "
                f"src={int(lrep['source_bytes'])/mb:.2f}MB -> webm={int(lrep['loop_webm_bytes'])/mb:.2f}MB, "
                f"mp4={int(lrep['loop_mp4_bytes'])/mb:.2f}MB",
                flush=True,
            )

    loop_order = {rel: idx for idx, rel in enumerate(GRID_LOOP_SOURCES)}
    loop_results.sort(key=lambda r: loop_order[str(r["source_rel"])])

    mb = 1_048_576
    tot_orig = sum(int(r["orig_bytes"]) for r in video_results)
    tot_h264 = sum(int(r["h264_bytes"]) for r in video_results)
    tot_best = sum(int(r["webm_bytes"]) if r["webm_bytes"] is not None else int(r["h264_bytes"]) for r in video_results)

    report = {
        "summary": {
            "project_video_count": len(video_results),
            "orig_bytes": tot_orig,
            "h264_bytes": tot_h264,
            "best_served_bytes": tot_best,
            "webm_wins": sum(1 for r in video_results if r["webm_bytes"] is not None),
            "grid_loop_count": len(loop_results),
        },
        "videos": video_results,
        "grid_loops": loop_results,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n=== PROJECT VIDEO OPTIMIZATION SUMMARY ===", flush=True)
    print(
        f"23 Project Videos: orig {tot_orig/mb:.2f} MB -> H.264 {tot_h264/mb:.2f} MB | "
        f"Best-served (VP9 where <90% MP4) {tot_best/mb:.2f} MB "
        f"(saved {(tot_orig - tot_best)/mb:.2f} MB, {(1 - tot_best/tot_orig)*100:.1f}%)",
        flush=True,
    )
    print(f"Report written: {REPORT_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
