#!/usr/bin/env python3
"""Optimize high-resolution portfolio images and generate WebP siblings.

Scope:
- Images referenced in index.html, work.html, and js/main.js
- Git-tracked images under assets/images/ larger than 1 MB
- Images larger than 1 MB referenced by any live root HTML page (excluding showreel.html)

Pristine originals of any re-encoded JPG/PNG fallback are backed up once under
scratch/media_backup_originals/<rel_path> before replacement.
Also generates js/webp-manifest.js listing js/main.js asset paths that have .webp siblings.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import unquote

from PIL import Image, ImageOps


ROOT = Path(__file__).resolve().parent.parent
BACKUP_ROOT = ROOT / "scratch" / "media_backup_originals"
MANIFEST_PATH = ROOT / "js" / "webp-manifest.js"

ONE_MB = 1_048_576
HOMEPAGE_THRESHOLD = 400 * 1024
MAX_DIM = 2560
JPEG_QUALITY = 86
WEBP_QUALITY = 88
WEBP_METHOD = 5

IMG_REF_RE = re.compile(
    r"""(assets/images/[^"'`<>()\r\n]+?\.(?:jpe?g|png))(?=["'`\s?#,)\\]|$)""",
    re.IGNORECASE,
)


@dataclass
class ProcessResult:
    rel_path: str
    orig_bytes: int
    fallback_bytes: int
    webp_bytes: int
    fallback_updated: bool
    webp_created: bool
    dims_before: tuple[int, int]
    dims_after: tuple[int, int]
    error: str | None = None


def resolve_asset_path(raw_ref: str) -> Path | None:
    rel = unquote(raw_ref).replace("\\", "/").lstrip("./")
    p = ROOT / rel
    if p.is_file():
        return p
    raw_p = ROOT / raw_ref.replace("\\", "/").lstrip("./")
    if raw_p.is_file():
        return raw_p
    return None


def extract_refs_from_file(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    refs: set[str] = set()
    for match in IMG_REF_RE.finditer(text):
        resolved = resolve_asset_path(match.group(1))
        if resolved is not None:
            refs.add(resolved.relative_to(ROOT).as_posix())
    return refs


def get_tracked_images_over_1mb() -> set[str]:
    out = subprocess.check_output(
        ["git", "-c", "core.quotepath=false", "ls-files", "assets/images"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    )
    large: set[str] = set()
    for line in out.splitlines():
        rel = line.strip()
        if not rel or rel.lower().endswith(".webp"):
            continue
        p = ROOT / rel
        if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png"}:
            if p.stat().st_size > ONE_MB:
                large.add(p.relative_to(ROOT).as_posix())
    return large


def collect_target_set() -> tuple[set[str], set[str], set[str], set[str]]:
    index_refs = extract_refs_from_file(ROOT / "index.html")
    work_refs = extract_refs_from_file(ROOT / "work.html")
    main_js_refs = extract_refs_from_file(ROOT / "js" / "main.js")
    slide_pool_json = ROOT / "js" / "slide-pool.json"
    if slide_pool_json.is_file():
        main_js_refs |= extract_refs_from_file(slide_pool_json)
    tracked_large = get_tracked_images_over_1mb()

    all_html_refs: set[str] = set()
    live_html_large: set[str] = set()
    for html_path in sorted(ROOT.glob("*.html")):
        if html_path.name == "showreel.html":
            continue
        for rel in extract_refs_from_file(html_path):
            all_html_refs.add(rel)
            p = ROOT / rel
            if p.is_file() and p.stat().st_size > ONE_MB:
                live_html_large.add(rel)

    referenced = index_refs | work_refs | main_js_refs | all_html_refs
    targets = index_refs | work_refs | main_js_refs | tracked_large | live_html_large
    return targets, index_refs, main_js_refs, referenced


def normalize_image_mode(im: Image.Image, target_fmt: str) -> Image.Image:
    if target_fmt == "JPEG":
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            return bg
        if im.mode != "RGB":
            return im.convert("RGB")
        return im

    if target_fmt == "WEBP":
        if im.mode in ("RGBA", "RGB"):
            return im
        if im.mode == "P" and "transparency" in im.info:
            return im.convert("RGBA")
        if im.mode in ("LA",):
            return im.convert("RGBA")
        if im.mode == "L":
            return im.convert("RGB")
        return im.convert("RGB")

    # PNG
    if im.mode == "P" and "transparency" in im.info:
        return im.convert("RGBA")
    if im.mode == "CMYK":
        return im.convert("RGB")
    return im


def process_one(rel_path: str, is_index_plate: bool, force: bool = False) -> ProcessResult:
    src_path = ROOT / rel_path
    webp_path = src_path.with_name(src_path.name + ".webp")
    ext = src_path.suffix.lower()
    orig_bytes = src_path.stat().st_size

    try:
        with Image.open(src_path) as raw_im:
            icc_profile = raw_im.info.get("icc_profile")
            im = ImageOps.exif_transpose(raw_im)
            im.load()
            dims_before = im.size
    except Exception as exc:
        return ProcessResult(
            rel_path=rel_path,
            orig_bytes=orig_bytes,
            fallback_bytes=orig_bytes,
            webp_bytes=webp_path.stat().st_size if webp_path.is_file() else 0,
            fallback_updated=False,
            webp_created=False,
            dims_before=(0, 0),
            dims_after=(0, 0),
            error=f"decode failed: {exc}",
        )

    w, h = dims_before
    max_side = max(w, h)
    if max_side > MAX_DIM:
        scale = MAX_DIM / max_side
        dims_after = (max(1, round(w * scale)), max(1, round(h * scale)))
        work_im = im.resize(dims_after, Image.Resampling.LANCZOS)
    else:
        dims_after = dims_before
        work_im = im

    should_opt_fallback = (
        orig_bytes > ONE_MB
        or max_side > MAX_DIM
        or (is_index_plate and orig_bytes > HOMEPAGE_THRESHOLD)
    )

    fallback_bytes = orig_bytes
    fallback_updated = False

    if should_opt_fallback:
        tmp_fallback = src_path.with_name(f".__opt__{os.getpid()}__{src_path.name}")
        try:
            if ext in (".jpg", ".jpeg"):
                jpg_im = normalize_image_mode(work_im, "JPEG")
                save_kwargs: dict[str, object] = {
                    "format": "JPEG",
                    "quality": JPEG_QUALITY,
                    "optimize": True,
                    "progressive": True,
                }
                if icc_profile:
                    save_kwargs["icc_profile"] = icc_profile
                jpg_im.save(tmp_fallback, **save_kwargs)
            else:
                png_im = normalize_image_mode(work_im, "PNG")
                save_kwargs = {
                    "format": "PNG",
                    "optimize": True,
                    "compress_level": 9,
                }
                if icc_profile:
                    save_kwargs["icc_profile"] = icc_profile
                png_im.save(tmp_fallback, **save_kwargs)

            opt_bytes = tmp_fallback.stat().st_size
            # Only replace PNG if strictly smaller; for JPEG replace if smaller or resized from >2560px
            should_replace = (
                (opt_bytes < orig_bytes)
                if ext == ".png"
                else (opt_bytes < orig_bytes or max_side > MAX_DIM)
            )
            if should_replace:
                backup_path = BACKUP_ROOT / rel_path
                if not backup_path.exists():
                    backup_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_path, backup_path)
                shutil.move(str(tmp_fallback), str(src_path))
                fallback_bytes = opt_bytes
                fallback_updated = True
            else:
                tmp_fallback.unlink(missing_ok=True)
        except Exception as exc:
            tmp_fallback.unlink(missing_ok=True)
            return ProcessResult(
                rel_path=rel_path,
                orig_bytes=orig_bytes,
                fallback_bytes=fallback_bytes,
                webp_bytes=0,
                fallback_updated=False,
                webp_created=False,
                dims_before=dims_before,
                dims_after=dims_after,
                error=f"fallback optimize failed: {exc}",
            )

    webp_created = False
    webp_bytes = webp_path.stat().st_size if webp_path.is_file() else 0

    if force or not webp_path.is_file() or fallback_updated:
        tmp_webp = src_path.with_name(f".__webp__{os.getpid()}__{src_path.name}.webp")
        try:
            webp_im = normalize_image_mode(work_im, "WEBP")
            w_kwargs: dict[str, object] = {
                "format": "WEBP",
                "quality": WEBP_QUALITY,
                "method": WEBP_METHOD,
            }
            if icc_profile:
                w_kwargs["icc_profile"] = icc_profile
            webp_im.save(tmp_webp, **w_kwargs)

            with Image.open(tmp_webp) as verify_im:
                verify_im.verify()

            webp_bytes = tmp_webp.stat().st_size
            shutil.move(str(tmp_webp), str(webp_path))
            webp_created = True
        except Exception as exc:
            tmp_webp.unlink(missing_ok=True)
            return ProcessResult(
                rel_path=rel_path,
                orig_bytes=orig_bytes,
                fallback_bytes=fallback_bytes,
                webp_bytes=0,
                fallback_updated=fallback_updated,
                webp_created=False,
                dims_before=dims_before,
                dims_after=dims_after,
                error=f"webp failed: {exc}",
            )

    return ProcessResult(
        rel_path=rel_path,
        orig_bytes=orig_bytes,
        fallback_bytes=fallback_bytes,
        webp_bytes=webp_bytes,
        fallback_updated=fallback_updated,
        webp_created=webp_created,
        dims_before=dims_before,
        dims_after=dims_after,
    )


def write_webp_manifest(main_js_refs: set[str]) -> int:
    available: list[str] = []
    for rel in sorted(main_js_refs):
        src = ROOT / rel
        webp = src.with_name(src.name + ".webp")
        if src.is_file() and webp.is_file():
            available.append(rel)

    payload = json.dumps(available, indent=2, ensure_ascii=False)
    content = (
        "// Auto-generated by scripts/optimize_images.py\n"
        "// Lists assets referenced by js/main.js that have pre-generated .webp siblings.\n"
        f"window.RDVS_WEBP_SET = new Set({payload});\n"
    )
    MANIFEST_PATH.write_text(content, encoding="utf-8")
    return len(available)


def mb(n: int) -> str:
    return f"{n / ONE_MB:.2f} MB"


def main() -> int:
    parser = argparse.ArgumentParser(description="Optimize RDVS portfolio images and generate WebP.")
    parser.add_argument("--force", action="store_true", help="Regenerate existing .webp siblings.")
    parser.add_argument("--workers", type=int, default=max(2, min(8, (os.cpu_count() or 4))), help="Thread pool size.")
    args = parser.parse_args()

    targets, index_refs, main_js_refs, referenced_refs = collect_target_set()
    print(f"Target images collected: {len(targets)} (index.html: {len(index_refs)}, js/main.js: {len(main_js_refs)})")

    results: list[ProcessResult] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(process_one, rel, rel in index_refs, args.force): rel
            for rel in sorted(targets)
        }
        for i, fut in enumerate(as_completed(futures), 1):
            res = fut.result()
            results.append(res)
            if i % 100 == 0 or i == len(targets):
                print(f"Processed {i}/{len(targets)} images...")

    errors = [r for r in results if r.error]
    ref_errors = [r for r in errors if r.rel_path in referenced_refs]
    skipped_unreferenced = [r for r in errors if r.rel_path not in referenced_refs]
    total_orig = sum(r.orig_bytes for r in results)
    total_fallback = sum(r.fallback_bytes for r in results)
    total_webp = sum(r.webp_bytes for r in results)
    updated_fallbacks = sum(1 for r in results if r.fallback_updated)
    created_webps = sum(1 for r in results if r.webp_created)
    existing_webps = sum(1 for r in results if r.webp_bytes > 0)

    index_results = [r for r in results if r.rel_path in index_refs]
    idx_orig = sum(r.orig_bytes for r in index_results)
    idx_fallback = sum(r.fallback_bytes for r in index_results)
    idx_webp = sum(r.webp_bytes for r in index_results)

    manifest_count = write_webp_manifest(main_js_refs)

    print("\n=== IMAGE OPTIMIZATION SUMMARY ===")
    print(f"Total target files:      {len(results)}")
    print(f"Decode/encode errors:    {len(ref_errors)} (skipped unreferenced: {len(skipped_unreferenced)})")
    print(f"Fallbacks re-encoded:    {updated_fallbacks}")
    print(f"WebPs created this run:  {created_webps} (total WebP siblings present: {existing_webps})")
    print(f"Original fallback total: {mb(total_orig)}")
    print(f"New fallback total:      {mb(total_fallback)} (saved {mb(total_orig - total_fallback)})")
    print(f"WebP total (target set): {mb(total_webp)} (vs orig {mb(total_orig)}, saved {mb(total_orig - total_webp)})")
    print(f"index.html deck ({len(index_results)} imgs): orig {mb(idx_orig)} -> fallback {mb(idx_fallback)} -> WebP {mb(idx_webp)}")
    print(f"js/webp-manifest.js:     {manifest_count} entries")

    for r in index_results:
        if "macord-3.jpg" in r.rel_path:
            print(
                f"Hero check [{r.rel_path}]: {r.dims_before} -> {r.dims_after}, "
                f"orig {mb(r.orig_bytes)} -> fallback {mb(r.fallback_bytes)} -> webp {mb(r.webp_bytes)}"
            )

    if skipped_unreferenced:
        print("\nSkipped unreferenced decode warnings:")
        for e in skipped_unreferenced[:20]:
            print(f"  {e.rel_path}: {e.error}")

    if ref_errors:
        print("\nErrors:")
        for e in ref_errors[:20]:
            print(f"  {e.rel_path}: {e.error}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
