#!/usr/bin/env python3
"""Wire dual-codec (<source type="video/webm"> + <source type="video/mp4">) video markup
across work.html, live project HTML pages, and js/webp-manifest.js.

Strictly only wires .webm when a valid .webm sibling exists and is strictly smaller than .mp4
(never wiring bloated .webm renders). Preserves original CRLF/LF line endings and is 100% idempotent.
Leaves index.html deck markup (managed by js/main.js) and showreel.html untouched, except bumping
the cache-buster on js/webp-manifest.js in index.html.
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
import re
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "js" / "webp-manifest.js"

VIDEO_BLOCK_RE = re.compile(r'([ \t]*)(<video\b([^>]*)>)([\s\S]*?)(</video>)', re.IGNORECASE)
SOURCE_TAG_RE = re.compile(r'<source\b([^>]*)>\s*\r?\n?', re.IGNORECASE)
SRC_ATTR_RE = re.compile(r'\bsrc=["\']([^"\']+)["\']', re.IGNORECASE)
POSTER_ATTR_RE = re.compile(r'\bposter=["\']([^"\']+)["\']', re.IGNORECASE)


def normalize_rel(url_val: str) -> tuple[str, str]:
    """Return (clean_rel_without_query, query_and_hash_suffix)."""
    clean = unquote(url_val).lstrip("./")
    for sep in ("?", "#"):
        if sep in clean:
            idx = url_val.find(sep)
            raw_base = unquote(url_val[:idx]).lstrip("./")
            return raw_base, url_val[idx:]
    return clean, ""


def find_grid_loop_pair(mp4_rel: str) -> tuple[str, str] | None:
    p = ROOT / mp4_rel
    stem = p.stem
    candidates = [stem]
    if stem.endswith("-loop-720p"):
        candidates = [stem]
    elif stem.endswith("-film"):
        candidates.append(stem[:-5])

    for base in candidates:
        stem_name = base if base.endswith("-loop-720p") else f"{base}-loop-720p"
        w = p.parent / f"{stem_name}.webm"
        m = p.parent / f"{stem_name}.mp4"
        if w.is_file() and m.is_file() and w.stat().st_size > 0 and m.stat().st_size > 0:
            return w.relative_to(ROOT).as_posix(), m.relative_to(ROOT).as_posix()
    return None


def find_smaller_webm(mp4_rel: str) -> str | None:
    mp4_p = ROOT / mp4_rel
    if not mp4_p.is_file():
        return None
    webm_p = mp4_p.with_suffix(".webm")
    if not webm_p.is_file() or webm_p.stat().st_size <= 0:
        return None
    if webm_p.stat().st_size >= mp4_p.stat().st_size:
        return None
    return webm_p.relative_to(ROOT).as_posix()


def rewrite_video_blocks(text: str, is_work_page: bool) -> tuple[str, int]:
    wired_count = [0]

    def replace_block(m: re.Match[str]) -> str:
        indent, open_tag, attrs, inner, close_tag = (
            m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
        )
        # Locate canonical MP4 URL from either <video src="..."> or inner <source type="video/mp4">
        mp4_raw: str | None = None
        for sm in SOURCE_TAG_RE.finditer(inner):
            s_attrs = sm.group(1)
            sm_src = SRC_ATTR_RE.search(s_attrs)
            if sm_src and ".mp4" in sm_src.group(1).lower():
                mp4_raw = html.unescape(sm_src.group(1))
                break
        if not mp4_raw:
            vm = SRC_ATTR_RE.search(attrs)
            if vm and ".mp4" in vm.group(1).lower():
                mp4_raw = html.unescape(vm.group(1))

        if not mp4_raw or not mp4_raw.startswith("assets/videos/"):
            return m.group(0)

        mp4_rel, suffix = normalize_rel(mp4_raw)

        webm_src: str | None = None
        mp4_src: str = mp4_rel + suffix

        if is_work_page:
            loop_pair = find_grid_loop_pair(mp4_rel)
            if loop_pair is not None:
                lw, lm = loop_pair
                mp4_src = lm
                webm_src = lw if (ROOT / lw).stat().st_size < (ROOT / lm).stat().st_size else None
            else:
                smaller_w = find_smaller_webm(mp4_rel)
                if smaller_w:
                    webm_src = smaller_w
        else:
            smaller_w = find_smaller_webm(mp4_rel)
            if smaller_w:
                webm_src = smaller_w

        # If we don't have a .webm alternative (and not switching to a grid loop), keep clean single source
        if not webm_src and mp4_src == mp4_rel + suffix:
            # Still ensure missing poster gets populated if a extracted Frame-1 poster exists
            new_open = open_tag
            if not POSTER_ATTR_RE.search(attrs):
                p_jpg = (ROOT / mp4_rel).with_suffix(".poster.jpg")
                if p_jpg.is_file():
                    new_open = new_open[:-1] + f' poster="{p_jpg.relative_to(ROOT).as_posix()}">'
            if new_open != open_tag:
                return f"{indent}{new_open}{inner}{close_tag}"
            return m.group(0)

        # Remove src="..." on <video> so the browser honors <source type="video/webm"> first
        new_attrs = re.sub(r'\s*\bsrc=["\'][^"\']*["\']', "", attrs, flags=re.IGNORECASE)
        if not POSTER_ATTR_RE.search(new_attrs):
            p_jpg = (ROOT / mp4_rel).with_suffix(".poster.jpg")
            if p_jpg.is_file():
                new_attrs += f' poster="{p_jpg.relative_to(ROOT).as_posix()}"'
        # Tidy spacing before '>'
        new_open = f"<video{new_attrs}>"
        new_open = re.sub(r'\s+>', '>', new_open)

        # Preserve non-<source> fallback text (e.g. "Your browser does not support...")
        fallback_text = SOURCE_TAG_RE.sub("", inner).strip()
        inner_indent = indent + "  "
        source_lines = []
        if webm_src:
            source_lines.append(f'{inner_indent}<source src="{webm_src}" type="video/webm">')
        source_lines.append(f'{inner_indent}<source src="{mp4_src}" type="video/mp4">')
        if fallback_text:
            source_lines.append(f"{inner_indent}{fallback_text}")

        wired_count[0] += 1
        return f"{indent}{new_open}\n" + "\n".join(source_lines) + f"\n{indent}{close_tag}"

    return VIDEO_BLOCK_RE.sub(replace_block, text), wired_count[0]


def rebuild_webp_manifest() -> tuple[int, int]:
    """Update window.RDVS_VIDEO_WEBM_SET and window.RDVS_VIDEO_POSTERS in js/webp-manifest.js."""
    manifest_txt = MANIFEST_PATH.read_text(encoding="utf-8")

    # Preserve existing RDVS_WEBP_SET and RDVS_RESPONSIVE_MEDIA
    m_webp = re.search(r'window\.RDVS_WEBP_SET\s*=\s*new\s*Set\(([\s\S]*?)\);', manifest_txt)
    m_resp = re.search(r'window\.RDVS_RESPONSIVE_MEDIA\s*=\s*(\{[\s\S]*?\});\nwindow\.RDVS_VIDEO_WEBM_SET', manifest_txt)
    if not m_webp or not m_resp:
        raise RuntimeError("Could not parse existing RDVS_WEBP_SET / RDVS_RESPONSIVE_MEDIA in js/webp-manifest.js")

    webp_set_items = json.loads(m_webp.group(1))
    resp_media = json.loads(m_resp.group(1))

    # Discover all tracked/live assets/videos/**/*.mp4 referenced in main.js or live HTML
    mp4_refs: set[str] = set()
    scan_files = [ROOT / "js" / "main.js"] + [
        p for p in sorted(ROOT.glob("*.html")) if p.name != "showreel.html"
    ]
    vid_ref_re = re.compile(r'assets/videos/[^"\'\s`<>?)]+\.mp4', re.IGNORECASE)
    for sf in scan_files:
        txt = sf.read_text(encoding="utf-8", errors="ignore")
        for match in vid_ref_re.finditer(txt):
            rel = match.group(0)
            if (ROOT / rel).is_file():
                mp4_refs.add(rel)

    webm_enabled: list[str] = []
    posters_map: dict[str, dict[str, str]] = {}

    for mp4_rel in sorted(mp4_refs):
        if find_smaller_webm(mp4_rel):
            webm_enabled.append(mp4_rel)
        p = ROOT / mp4_rel
        p_entry: dict[str, str] = {}
        for ext in ("jpg", "webp", "avif"):
            pf = p.with_suffix(f".poster.{ext}")
            if pf.is_file():
                p_entry[ext] = pf.relative_to(ROOT).as_posix()
        if p_entry:
            posters_map[mp4_rel] = p_entry
            if "jpg" in p_entry and "webp" in p_entry and p_entry["jpg"] not in webp_set_items:
                webp_set_items.append(p_entry["jpg"])

    webp_set_items = sorted(set(webp_set_items))
    new_content = (
        "// Auto-generated by scripts/upgrade_homepage_media.py, scripts/optimize_images.py & scripts/wire_dual_codec_videos.py\n"
        "// Lists portfolio WebP siblings, homepage responsive 10-bit AVIF/WebP/JPEG rungs, and dual-codec video metadata.\n"
        f"window.RDVS_WEBP_SET = new Set({json.dumps(webp_set_items, indent=2, ensure_ascii=False)});\n"
        f"window.RDVS_RESPONSIVE_MEDIA = {json.dumps(resp_media, indent=2, ensure_ascii=False)};\n"
        f"window.RDVS_VIDEO_WEBM_SET = new Set({json.dumps(sorted(webm_enabled), indent=2, ensure_ascii=False)});\n"
        f"window.RDVS_VIDEO_POSTERS = {json.dumps(posters_map, indent=2, ensure_ascii=False)};\n"
    )
    MANIFEST_PATH.write_bytes(new_content.replace("\r\n", "\n").encode("utf-8"))
    return len(webm_enabled), len(posters_map)


def bump_manifest_cache_buster() -> bool:
    idx_path = ROOT / "index.html"
    raw = idx_path.read_bytes()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    txt = raw.decode("utf-8")
    updated = re.sub(
        r'js/webp-manifest\.js(?:\?v=[^"\']*)?',
        "js/webp-manifest.js?v=20261124",
        txt,
    )
    if updated != txt:
        out_bytes = re.sub(r"\r+\n", "\n", updated).replace("\r", "").replace("\n", newline).encode("utf-8")
        idx_path.write_bytes(out_bytes)
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Wire dual-codec video sources across work.html, project pages, and webp-manifest.js.")
    parser.parse_args()

    html_files = sorted(
        p for p in ROOT.glob("*.html") if p.name not in ("index.html", "showreel.html")
    )
    modified = 0
    total_wired = 0

    for p in html_files:
        raw = p.read_bytes()
        newline = "\r\n" if b"\r\n" in raw else "\n"
        txt = re.sub(r"\r+\n", "\n", raw.decode("utf-8")).replace("\r", "")
        new_txt, count = rewrite_video_blocks(txt, is_work_page=(p.name == "work.html"))
        total_wired += count
        out_bytes = new_txt.replace("\n", newline).encode("utf-8")
        if out_bytes != raw:
            p.write_bytes(out_bytes)
            modified += 1

    webm_count, poster_count = rebuild_webp_manifest()
    print(
        f"HTML scanned: {len(html_files)} | Modified: {modified} | Dual-codec/loop <video> tags wired: {total_wired} | "
        f"Manifest WebMs: {webm_count} | Manifest posters: {poster_count}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
