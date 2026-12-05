#!/usr/bin/env python3
"""Generate canonical/OG/Twitter/JSON-LD SEO tags, WebP <picture> wrappers, and sitemap.xml.

Covers all live root HTML pages while leaving showreel.html untouched and excluded.
Idempotent: can be re-run safely at any time.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import struct
import subprocess
from urllib.parse import quote, unquote
import xml.sax.saxutils as xmlutils


ROOT = Path(__file__).resolve().parent.parent
SITE_URL = "https://rdvs.studio"
ORG_ID = f"{SITE_URL}/#organization"
WEBSITE_ID = f"{SITE_URL}/#website"
DEFAULT_HERO = "assets/images/macord/macord-3.jpg"
CSS_VERSION = "20261124a"

SEO_BEGIN = "<!-- RDVS-SEO:BEGIN -->"
SEO_END = "<!-- RDVS-SEO:END -->"

CORE_PAGES = {
    "index.html": ("1.0", "weekly"),
    "work.html": ("0.9", "weekly"),
    "expertise.html": ("0.9", "monthly"),
    "our-process.html": ("0.9", "monthly"),
    "about.html": ("0.9", "monthly"),
    "contact.html": ("0.9", "monthly"),
    "rdvschool.html": ("0.9", "monthly"),
    "archive.html": ("0.7", "monthly"),
    "news.html": ("0.7", "weekly"),
    "we-have-updated-our-website.html": ("0.7", "monthly"),
}

ORG_SCHEMA = {
    "@type": ["Organization", "ProfessionalService"],
    "@id": ORG_ID,
    "name": "RDVS Studios",
    "alternateName": ["RDVS", "RDVS Studio"],
    "url": f"{SITE_URL}/",
    "description": (
        "Revival Design + VFX Studios (RDVS) is a multidisciplinary design, 3D visualization, VFX, "
        "and design + build studio based in Accra, Ghana. RDVS is not an architectural firm or "
        "architecture studio; on architecture projects, RDVS partners with licensed architects "
        "and architects of record."
    ),
    "disambiguatingDescription": (
        "Multidisciplinary design, CGI/VFX, and design + build studio — not a licensed "
        "architectural firm or architecture studio; partners with licensed architects on "
        "architecture projects."
    ),
    "knowsAbout": [
        "Interior Design",
        "Spatial Design",
        "3D Architectural Visualization",
        "CGI",
        "Visual Effects (VFX)",
        "Design + Build",
        "Industrial & Furniture Design",
        "Graphic Design",
        "BIM Coordination",
        "Motion Design",
    ],
    "email": "projects@rdvs.studio",
    "telephone": "+233505624184",
    "address": {
        "@type": "PostalAddress",
        "streetAddress": "Adams Street, Pantang West",
        "addressLocality": "Accra",
        "addressRegion": "Greater Accra",
        "addressCountry": "GH",
    },
    "openingHoursSpecification": [
        {
            "@type": "OpeningHoursSpecification",
            "dayOfWeek": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
            "opens": "09:00",
            "closes": "18:00",
        }
    ],
    "sameAs": [
        "https://www.instagram.com/rdvs.studio/",
        "https://x.com/RDVS_DESIGN",
        "https://www.facebook.com/RDVS.DESIGN/",
        "https://www.youtube.com/@rdvs.studio",
    ],
}

RDVSCHOOL_COURSES = [
    {
        "@type": "Course",
        "name": "01. Photoreal 3D Architectural Visualization & Lighting",
        "description": "Ray-traced lighting models, PBR physical shaders, composition, daylight studies, and camera calibration.",
    },
    {
        "@type": "Course",
        "name": "02. Real-Time Spatial Environments (Unreal Engine 5)",
        "description": "Dynamic Lumen illumination, Nanite mesh optimization, interactive walkthroughs, and cinematic film output.",
    },
    {
        "@type": "Course",
        "name": "03. Interior Detailing & Millwork Modeling",
        "description": "Translating spatial interior concepts into buildable shop drawings, custom cabinetry joinery, and fabrication plans.",
    },
]


class PageMetadataParser(HTMLParser):
    """Extract title, description, h1, project specs, and raster images without third-party libs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.title_done = False
        self.title_parts: list[str] = []
        self.description = ""
        self.in_h1 = False
        self.h1_parts: list[str] = []
        self.h1_done = False

        self.in_main = False
        self.main_depth = 0
        self.hero_media_depth = 0
        self.gallery_depth = 0

        self.in_spec_item = False
        self.spec_item_depth = 0
        self.capture_spec_label = False
        self.capture_spec_val = False
        self.current_label: list[str] = []
        self.current_val: list[str] = []
        self.specs: dict[str, str] = {}

        self.hero_img_candidates: list[str] = []
        self.hero_poster_candidates: list[str] = []
        self.gallery_img_candidates: list[str] = []
        self.body_img_candidates: list[str] = []
        self.grid_card_count = 0
        self.archive_row_count = 0

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        cls = set(attrs.get("class", "").split())

        if tag == "title" and not self.title_done:
            self.in_title = True
        elif tag == "meta" and attrs.get("name", "").lower() == "description":
            if not self.description:
                self.description = " ".join(attrs.get("content", "").split())
        elif tag == "h1" and not self.h1_done:
            self.in_h1 = True
        elif tag == "main":
            self.in_main = True
            self.main_depth += 1

        if tag == "a" and "grid-card" in cls:
            self.grid_card_count += 1
        elif tag == "article" and "grid-card" in cls:
            self.grid_card_count += 1
        elif tag in ("a", "tr", "div", "li") and "archive-item" in cls:
            self.archive_row_count += 1

        if "project-hero-media" in cls or self.hero_media_depth > 0:
            if tag not in ("img", "source", "br", "hr", "meta", "link"):
                self.hero_media_depth += 1

        if "project-gallery-grid" in cls or self.gallery_depth > 0:
            if tag not in ("img", "source", "br", "hr", "meta", "link"):
                self.gallery_depth += 1

        if "project-spec-item" in cls:
            self.in_spec_item = True
            self.spec_item_depth = 1
            self.current_label = []
            self.current_val = []
        elif self.in_spec_item and tag not in ("img", "source", "br", "hr", "meta", "link"):
            self.spec_item_depth += 1

        if self.in_spec_item:
            if "project-spec-label" in cls:
                self.capture_spec_label = True
            elif "project-spec-val" in cls:
                self.capture_spec_val = True

        if tag == "img":
            src = attrs.get("src") or attrs.get("data-src") or ""
            if is_raster_portfolio_img(src):
                if "project-hero-img" in cls or self.hero_media_depth > 0:
                    self.hero_img_candidates.append(src)
                elif self.gallery_depth > 0 or "gallery-img" in cls:
                    self.gallery_img_candidates.append(src)
                elif self.in_main:
                    self.body_img_candidates.append(src)
        elif tag == "video":
            poster = attrs.get("poster") or ""
            if is_raster_portfolio_img(poster):
                if "project-hero-video" in cls or self.hero_media_depth > 0:
                    self.hero_poster_candidates.append(poster)
                elif self.in_main:
                    self.body_img_candidates.append(poster)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self.in_title:
            self.in_title = False
            self.title_done = True
        elif tag == "h1" and self.in_h1:
            self.in_h1 = False
            self.h1_done = True
        elif tag == "main" and self.main_depth > 0:
            self.main_depth -= 1
            if self.main_depth == 0:
                self.in_main = False

        if self.hero_media_depth > 0 and tag not in ("img", "source", "br", "hr", "meta", "link"):
            self.hero_media_depth -= 1

        if self.gallery_depth > 0 and tag not in ("img", "source", "br", "hr", "meta", "link"):
            self.gallery_depth -= 1

        if self.capture_spec_label and tag == "span":
            self.capture_spec_label = False
        if self.capture_spec_val and tag == "span":
            self.capture_spec_val = False

        if self.in_spec_item and tag not in ("img", "source", "br", "hr", "meta", "link"):
            self.spec_item_depth -= 1
            if self.spec_item_depth == 0:
                self.in_spec_item = False
                label = " ".join("".join(self.current_label).split()).rstrip(":")
                val = " ".join("".join(self.current_val).split())
                if label and val and label not in self.specs:
                    self.specs[label] = val

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.in_h1:
            self.h1_parts.append(data)
        if self.capture_spec_label:
            self.current_label.append(data)
        if self.capture_spec_val:
            self.current_val.append(data)


def is_raster_portfolio_img(ref: str) -> bool:
    low = ref.lower().split("?", 1)[0].split("#", 1)[0]
    return low.startswith("assets/images/") and low.endswith((".jpg", ".jpeg", ".png"))


def resolve_disk_file(ref: str) -> Path | None:
    clean = ref.split("?", 1)[0].split("#", 1)[0].lstrip("./")
    for cand in (clean, unquote(clean)):
        p = ROOT / cand
        if p.is_file():
            return p
    return None


def webp_ref_if_exists(raster_ref: str) -> str | None:
    disk_file = resolve_disk_file(raster_ref)
    if disk_file is None:
        return None
    webp_disk = disk_file.with_name(disk_file.name + ".webp")
    if not webp_disk.is_file():
        return None
    base, sep, suffix = raster_ref.partition("?")
    return f"{base}.webp{sep}{suffix}"


def discover_responsive_rungs(raster_ref: str) -> dict[str, list[tuple[int, str]]]:
    """Return sorted [(width, ref), ...] per format ('avif', 'webp', 'jpg') when multi-width rungs exist."""
    disk_file = resolve_disk_file(raster_ref)
    result: dict[str, list[tuple[int, str]]] = {"avif": [], "webp": [], "jpg": []}
    if disk_file is None:
        return result
    base, sep, suffix = raster_ref.partition("?")
    prefix = f"{disk_file.name}."
    rung_pat = re.compile(rf"^{re.escape(prefix)}(\d+)w\.(avif|webp|jpg)$", re.IGNORECASE)
    for sib in disk_file.parent.iterdir():
        m = rung_pat.match(sib.name)
        if not m or not sib.is_file():
            continue
        w = int(m.group(1))
        fmt = m.group(2).lower()
        result[fmt].append((w, f"{base}.{w}w.{fmt}{sep}{suffix}"))
    for fmt in result:
        result[fmt].sort(key=lambda pair: pair[0])
    return result


def infer_sizes_for_tag(tag_text: str) -> str:
    cls_m = re.search(r'\bclass=["\']([^"\']*)["\']', tag_text, re.IGNORECASE)
    cls_tokens = set(cls_m.group(1).split()) if cls_m else set()
    if "slide-img" in cls_tokens or "project-hero-img" in cls_tokens:
        return "100vw"
    if "project-nav-thumb-img" in cls_tokens:
        return "320px"
    if "card-img" in cls_tokens:
        return "(max-width: 640px) 100vw, (max-width: 1024px) 50vw, 33vw"
    return "(max-width: 768px) 100vw, 90vw"


HAS_WIDTH_RE = re.compile(r'\bwidth\s*=\s*["\']?\d+', re.IGNORECASE)
HAS_HEIGHT_RE = re.compile(r'\bheight\s*=\s*["\']?\d+', re.IGNORECASE)


def ensure_img_dimensions(img_tag: str, img_val: str) -> str:
    """Attach intrinsic HTML width/height attributes to prevent CLS before CSS/image decode."""
    has_w = bool(HAS_WIDTH_RE.search(img_tag))
    has_h = bool(HAS_HEIGHT_RE.search(img_tag))
    if has_w and has_h:
        return img_tag
    disk = resolve_disk_file(img_val)
    if disk is None:
        return img_tag
    dims = read_image_dimensions(disk)
    if dims is None or dims[0] <= 0 or dims[1] <= 0:
        return img_tag
    parts: list[str] = []
    if not has_w:
        parts.append(f'width="{dims[0]}"')
    if not has_h:
        parts.append(f'height="{dims[1]}"')
    attr_str = " ".join(parts)
    return re.sub(r'(\s*/?)>\s*$', lambda m: f' {attr_str}{m.group(1)}>', img_tag)


def enhance_img_tag_attrs(
    img_tag: str,
    attr_name: str,
    jpg_rungs: list[tuple[int, str]],
    sizes: str,
    img_val: str,
) -> str:
    """Keep idempotent decoding/srcset and intrinsic width/height on <img> without touching fetchpriority rules."""
    cleaned = re.sub(r'\s+(?:data-srcset|srcset|sizes)=["\'][^"\']*["\']', "", img_tag, flags=re.IGNORECASE)
    cleaned = ensure_img_dimensions(cleaned, img_val)
    extra = []
    if jpg_rungs:
        srcset_attr = "data-srcset" if attr_name.lower() == "data-src" else "srcset"
        jpg_val = ", ".join(f"{srcset_url_esc(u)} {w}w" for w, u in jpg_rungs)
        extra.append(f'{srcset_attr}="{jpg_val}"')
        extra.append(f'sizes="{sizes}"')
    if re.search(r'\bloading=["\']lazy["\']', cleaned, re.IGNORECASE) and not re.search(r'\bdecoding=', cleaned, re.IGNORECASE):
        extra.append('decoding="async"')
    if extra:
        cleaned = re.sub(r'(\s*/?)>\s*$', lambda m: f' {" ".join(extra)}{m.group(1)}>', cleaned)
    return cleaned


def encode_abs_url(rel_ref: str) -> str:
    clean = unquote(rel_ref.split("?", 1)[0].split("#", 1)[0].lstrip("./"))
    return f"{SITE_URL}/{quote(clean, safe='/')}"


def read_image_dimensions(path: Path) -> tuple[int, int] | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        w, h = struct.unpack("<HH", data[6:10])
        return (w, h)
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return (w, h)
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i + 4 <= n:
            if data[i] != 0xFF:
                break
            marker = data[i + 1]
            i += 2
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i : i + 2])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 7 <= n:
                    h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                    return (w, h)
                break
            i += seg_len
    return None


def pick_hero_ref(parsed: PageMetadataParser) -> str:
    for group in (
        parsed.hero_img_candidates,
        parsed.hero_poster_candidates,
        parsed.gallery_img_candidates,
        parsed.body_img_candidates,
    ):
        for ref in group:
            if resolve_disk_file(ref) is not None:
                return ref
    return DEFAULT_HERO


def collect_page_images_for_sitemap(parsed: PageMetadataParser, hero_ref: str) -> list[str]:
    seen: list[str] = []
    for ref in (
        [hero_ref]
        + parsed.hero_img_candidates
        + parsed.hero_poster_candidates
        + parsed.gallery_img_candidates[:8]
    ):
        if resolve_disk_file(ref) is None:
            continue
        url = encode_abs_url(ref)
        if url not in seen:
            seen.append(url)
        if len(seen) >= 8:
            break
    return seen


def get_git_lastmod_map() -> dict[str, str]:
    out = subprocess.check_output(
        ["git", "--no-pager", "log", "--name-only", "--pretty=format:__DATE__%cs", "--", "*.html"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )
    dates: dict[str, str] = {}
    cur_date = ""
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("__DATE__"):
            cur_date = line[len("__DATE__") :]
        elif line and line.endswith(".html") and "/" not in line and line not in dates and cur_date:
            dates[line] = cur_date
    return dates


def build_json_ld(
    filename: str,
    canonical: str,
    title: str,
    h1_title: str,
    desc: str,
    hero_url: str,
    parsed: PageMetadataParser,
) -> dict[str, object]:
    org_node = dict(ORG_SCHEMA)
    if (ROOT / "assets/favicon/apple-touch-icon.png").is_file():
        org_node["logo"] = f"{SITE_URL}/assets/favicon/apple-touch-icon.png"
    org_node["image"] = hero_url

    website_node = {
        "@type": "WebSite",
        "@id": WEBSITE_ID,
        "url": f"{SITE_URL}/",
        "name": "RDVS Studios",
        "publisher": {"@id": ORG_ID},
        "potentialAction": {
            "@type": "SearchAction",
            "target": f"{SITE_URL}/work.html?q={{search_term_string}}",
            "query-input": "required name=search_term_string",
        },
    }

    if filename == "index.html":
        return {
            "@context": "https://schema.org",
            "@graph": [org_node, website_node],
        }

    if filename == "rdvschool.html":
        school_node = {
            "@type": "EducationalOrganization",
            "@id": f"{SITE_URL}/rdvschool.html#school",
            "name": "RDVSchool",
            "url": canonical,
            "description": desc,
            "email": "academy@rdvs.studio",
            "telephone": "+233505624184",
            "parentOrganization": {"@id": ORG_ID},
            "address": ORG_SCHEMA["address"],
            "hasOfferCatalog": {
                "@type": "OfferCatalog",
                "name": "Core Masterclass Tracks",
                "itemListElement": RDVSCHOOL_COURSES,
            },
        }
        courses = [
            {
                **course,
                "provider": {"@id": f"{SITE_URL}/rdvschool.html#school"},
            }
            for course in RDVSCHOOL_COURSES
        ]
        return {
            "@context": "https://schema.org",
            "@graph": [
                org_node,
                school_node,
                {
                    "@type": "WebPage",
                    "@id": f"{canonical}#webpage",
                    "url": canonical,
                    "name": title,
                    "description": desc,
                    "primaryImageOfPage": hero_url,
                    "isPartOf": {"@id": WEBSITE_ID},
                },
                *courses,
            ],
        }

    if filename in ("about.html", "contact.html", "our-process.html", "expertise.html"):
        page_type = {
            "about.html": "AboutPage",
            "contact.html": "ContactPage",
        }.get(filename, "WebPage")
        return {
            "@context": "https://schema.org",
            "@graph": [
                org_node,
                {
                    "@type": page_type,
                    "@id": f"{canonical}#webpage",
                    "url": canonical,
                    "name": title,
                    "description": desc,
                    "primaryImageOfPage": hero_url,
                    "isPartOf": {"@id": WEBSITE_ID},
                    "about": {"@id": ORG_ID},
                },
            ],
        }

    if filename in ("work.html", "archive.html", "news.html"):
        node: dict[str, object] = {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "@id": f"{canonical}#collection",
            "url": canonical,
            "name": title,
            "description": desc,
            "primaryImageOfPage": hero_url,
            "isPartOf": {"@id": WEBSITE_ID},
            "publisher": {"@type": "Organization", "@id": ORG_ID, "name": "RDVS Studios", "url": f"{SITE_URL}/"},
        }
        if filename == "work.html" and parsed.grid_card_count > 0:
            node["numberOfItems"] = parsed.grid_card_count
        return node

    # Project / dispatch pages
    work_type = "Article" if filename == "we-have-updated-our-website.html" else "CreativeWork"
    work_name = h1_title or title.replace(" — RDVS Studios", "").strip()
    specs = parsed.specs

    gallery_urls: list[str] = [hero_url]
    for ref in parsed.gallery_img_candidates[:7]:
        if resolve_disk_file(ref) is not None:
            u = encode_abs_url(ref)
            if u not in gallery_urls:
                gallery_urls.append(u)

    work_node: dict[str, object] = {
        "@context": "https://schema.org",
        "@type": work_type,
        "@id": f"{canonical}#work",
        "url": canonical,
        "name": work_name,
        "headline": title,
        "description": desc,
        "image": gallery_urls[0] if len(gallery_urls) == 1 else gallery_urls,
        "creator": {"@type": "Organization", "@id": ORG_ID, "name": "RDVS Studios", "url": f"{SITE_URL}/"},
        "publisher": {"@type": "Organization", "@id": ORG_ID, "name": "RDVS Studios", "url": f"{SITE_URL}/"},
        "isPartOf": {"@id": WEBSITE_ID},
    }

    completion = specs.get("Completion") or specs.get("Year")
    if completion:
        work_node["dateCreated"] = completion
    location = specs.get("Location")
    if location:
        work_node["locationCreated"] = {"@type": "Place", "name": location}
    typology = specs.get("Typology") or specs.get("Category")
    if typology:
        work_node["genre"] = typology
    services = specs.get("Services") or specs.get("Disciplines")
    if services:
        work_node["keywords"] = services
    client = specs.get("Client")
    if client:
        work_node["accountablePerson" if client.lower().startswith("rdvs") else "sponsor"] = {
            "@type": "Organization",
            "name": client,
        }

    return work_node


def attr_esc(value: str) -> str:
    return html.escape(value, quote=True)


def render_seo_block(
    filename: str,
    canonical: str,
    title: str,
    desc: str,
    hero_ref: str,
    h1_title: str,
    parsed: PageMetadataParser,
) -> str:
    hero_url = encode_abs_url(hero_ref)
    hero_disk = resolve_disk_file(hero_ref)
    dims = read_image_dimensions(hero_disk) if hero_disk else None
    og_type = "article" if filename == "we-have-updated-our-website.html" else "website"
    alt_text = h1_title or title

    schema_obj = build_json_ld(filename, canonical, title, h1_title, desc, hero_url, parsed)
    json_ld = json.dumps(schema_obj, indent=2, ensure_ascii=False).replace("</", "<\\/")

    lines = [
        f"  {SEO_BEGIN}",
        f'  <link rel="canonical" href="{attr_esc(canonical)}">',
        '  <meta property="og:site_name" content="RDVS Studios">',
        f'  <meta property="og:type" content="{og_type}">',
        f'  <meta property="og:title" content="{attr_esc(title)}">',
        f'  <meta property="og:description" content="{attr_esc(desc)}">',
        f'  <meta property="og:url" content="{attr_esc(canonical)}">',
        f'  <meta property="og:image" content="{attr_esc(hero_url)}">',
    ]
    if dims:
        lines.append(f'  <meta property="og:image:width" content="{dims[0]}">')
        lines.append(f'  <meta property="og:image:height" content="{dims[1]}">')
    lines.extend([
        f'  <meta property="og:image:alt" content="{attr_esc(alt_text)}">',
        '  <meta name="twitter:card" content="summary_large_image">',
        f'  <meta name="twitter:title" content="{attr_esc(title)}">',
        f'  <meta name="twitter:description" content="{attr_esc(desc)}">',
        f'  <meta name="twitter:image" content="{attr_esc(hero_url)}">',
        '  <script type="application/ld+json">',
    ])
    for jline in json_ld.splitlines():
        lines.append(f"  {jline}")
    lines.append("  </script>")
    lines.append(f"  {SEO_END}")
    return "\n".join(lines)


EXISTING_SEO_RE = re.compile(
    r"[ \t]*" + re.escape(SEO_BEGIN) + r".*?" + re.escape(SEO_END) + r"[ \t]*\r?\n?",
    re.DOTALL,
)
META_DESC_RE = re.compile(r'([ \t]*<meta\s+[^>]*name=["\']description["\'][^>]*>[ \t]*\r?\n?)', re.IGNORECASE)
HEAD_CLOSE_RE = re.compile(r'([ \t]*</head>)', re.IGNORECASE)
CSS_LINK_RE = re.compile(r'(href=["\']css/styles\.css)(?:\?v=[^"\']*)?(["\'])')
PICTURE_BLOCK_RE = re.compile(r'(<picture\b[^>]*>)(.*?)(</picture>)', re.DOTALL | re.IGNORECASE)
NEXTGEN_SOURCE_LINE_RE = re.compile(
    r'[ \t]*<source\b[^>]*type=["\']image/(?:avif|webp)["\'][^>]*>\s*\r?\n?',
    re.IGNORECASE,
)
SOURCE_TAG_RE = re.compile(
    r'([ \t]*)(<source\b([^>]*?)\b(data-srcset|srcset)=["\']([^"\']+)["\']([^>]*)>)',
    re.IGNORECASE,
)
IMG_TAG_RE = re.compile(
    r'([ \t]*)(<img\b([^>]*?)\b(data-src|src)=["\']([^"\']+)["\']([^>]*)>)',
    re.IGNORECASE,
)


def srcset_url_esc(value: str) -> str:
    return attr_esc(value.replace(" ", "%20"))


def build_sources_for_ref(
    indent: str,
    ref: str,
    srcset_attr: str,
    sizes: str | None,
    media_attr: str,
) -> tuple[list[str], list[tuple[int, str]], int]:
    rungs = discover_responsive_rungs(ref)
    lines: list[str] = []
    count = 0
    if rungs["avif"] and rungs["webp"]:
        sizes_attr = f' sizes="{sizes}"' if sizes else ""
        avif_val = ", ".join(f"{srcset_url_esc(u)} {w}w" for w, u in rungs["avif"])
        webp_val = ", ".join(f"{srcset_url_esc(u)} {w}w" for w, u in rungs["webp"])
        lines.append(f'{indent}<source{media_attr} {srcset_attr}="{avif_val}"{sizes_attr} type="image/avif">')
        lines.append(f'{indent}<source{media_attr} {srcset_attr}="{webp_val}"{sizes_attr} type="image/webp">')
        count += 2
        return lines, rungs["jpg"], count

    webp_ref = webp_ref_if_exists(ref)
    if webp_ref:
        lines.append(f'{indent}<source{media_attr} {srcset_attr}="{srcset_url_esc(webp_ref)}" type="image/webp">')
        count += 1
    return lines, [], count


def upgrade_picture_block(block_match: re.Match[str], added_counter: list[int]) -> str:
    open_tag, inner, close_tag = block_match.group(1), block_match.group(2), block_match.group(3)
    # Strip previous auto-injected or old avif/webp sources so re-running stays idempotent
    cleaned = NEXTGEN_SOURCE_LINE_RE.sub("", inner)

    # Homepage slideshow plates must NOT receive `w`-descriptor `srcset`/`sizes="100vw"` overrides because
    # Chromium sets img.naturalWidth to 100vw, breaking anchorContainSlide() & object-fit: scale-down sizing.
    if re.search(r'\bclass=["\'][^"\']*\bslide-picture\b', open_tag, re.IGNORECASE):
        def strip_slide_img_srcset(m: re.Match[str]) -> str:
            indent, full_tag, _pre, _attr, img_val, _post = (
                m.group(1), m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)
            )
            no_srcset = re.sub(r'\s+(?:data-srcset|srcset|sizes)=["\'][^"\']*["\']', "", full_tag, flags=re.IGNORECASE)
            no_srcset = ensure_img_dimensions(no_srcset, img_val)
            return indent + no_srcset

        cleaned = IMG_TAG_RE.sub(strip_slide_img_srcset, cleaned)
        return f"{open_tag}{cleaned}{close_tag}"

    has_non_nextgen_source = bool(SOURCE_TAG_RE.search(cleaned))

    def inject_before_source(m: re.Match[str]) -> str:
        indent, full_tag, pre_attrs, srcset_attr, src_val, post_attrs = (
            m.group(1), m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)
        )
        first_url = src_val.strip().split()[0]
        if not is_raster_portfolio_img(first_url):
            return indent + full_tag
        media_m = re.search(r'\bmedia=(["\'][^"\']+["\'])', pre_attrs + " " + post_attrs, re.IGNORECASE)
        media_attr = f" media={media_m.group(1)}" if media_m else ""
        sizes = None if media_attr else "100vw"
        src_lines, _jpg_rungs, cnt = build_sources_for_ref(indent, first_url, srcset_attr, sizes, media_attr)
        added_counter[0] += cnt
        if not src_lines:
            return indent + full_tag
        return "\n".join(src_lines) + f"\n{indent}{full_tag}"

    def inject_before_img(m: re.Match[str]) -> str:
        indent, full_tag, _pre, attr_name, img_val, _post = (
            m.group(1), m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)
        )
        if not is_raster_portfolio_img(img_val):
            return indent + ensure_img_dimensions(full_tag, img_val)
        srcset_attr = "data-srcset" if attr_name.lower() == "data-src" else "srcset"
        sizes = infer_sizes_for_tag(full_tag)
        src_lines, jpg_rungs, cnt = build_sources_for_ref(indent, img_val, srcset_attr, sizes, "")
        added_counter[0] += cnt
        updated_img = enhance_img_tag_attrs(full_tag, attr_name, jpg_rungs, sizes, img_val)
        if not src_lines:
            return indent + updated_img
        return "\n".join(src_lines) + f"\n{indent}{updated_img}"

    if has_non_nextgen_source:
        cleaned = SOURCE_TAG_RE.sub(inject_before_source, cleaned)
    cleaned = IMG_TAG_RE.sub(inject_before_img, cleaned)
    return f"{open_tag}{cleaned}{close_tag}"


def rewrite_webp_pictures(text: str) -> tuple[str, int]:
    """Ensure portfolio <img> tags have <picture> + next-gen AVIF/WebP <source> tags when siblings exist."""
    added_counter = [0]

    # Step 1: upgrade existing <picture>...</picture> blocks and protect them with placeholders
    placeholders: list[str] = []

    def stash_picture(m: re.Match[str]) -> str:
        upgraded = upgrade_picture_block(m, added_counter)
        token = f"__RDVS_PICTURE_PLACEHOLDER_{len(placeholders)}__"
        placeholders.append(upgraded)
        return token

    protected = PICTURE_BLOCK_RE.sub(stash_picture, text)

    # Step 2: wrap any remaining standalone <img ...> outside <picture> blocks
    def wrap_standalone_img(m: re.Match[str]) -> str:
        indent, full_tag, _pre, attr_name, img_val, _post = (
            m.group(1), m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)
        )
        if not is_raster_portfolio_img(img_val):
            return indent + ensure_img_dimensions(full_tag, img_val)
        srcset_attr = "data-srcset" if attr_name.lower() == "data-src" else "srcset"
        sizes = infer_sizes_for_tag(full_tag)
        src_lines, jpg_rungs, cnt = build_sources_for_ref(f"{indent}  ", img_val, srcset_attr, sizes, "")
        if not src_lines:
            return indent + ensure_img_dimensions(full_tag, img_val)
        added_counter[0] += cnt
        updated_img = enhance_img_tag_attrs(full_tag, attr_name, jpg_rungs, sizes, img_val)
        sources_block = "\n".join(src_lines)
        return (
            f"{indent}<picture>\n"
            f"{sources_block}\n"
            f"{indent}  {updated_img}\n"
            f"{indent}</picture>"
        )

    rewritten = IMG_TAG_RE.sub(wrap_standalone_img, protected)

    # Step 3: restore <picture> blocks
    for idx, block in enumerate(placeholders):
        rewritten = rewritten.replace(f"__RDVS_PICTURE_PLACEHOLDER_{idx}__", block, 1)

    return rewritten, added_counter[0]


SKIP_LINK_EXISTS_RE = re.compile(r'class=["\'][^"\']*\bskip-link\b', re.IGNORECASE)
HEADER_START_RE = re.compile(
    r'^([ \t]*)(<header\b[^>]*class=["\'][^"\']*\bsite-header\b[^>]*>)',
    re.IGNORECASE | re.MULTILINE,
)
MAIN_OPEN_RE = re.compile(r'<main\b([^>]*)>', re.IGNORECASE)
NAV_THUMB_LINK_RE = re.compile(
    r'<a\b[^>]*class=["\'][^"\']*\bproject-nav-thumb\b[^"\']*["\'][^>]*>[\s\S]*?</a>',
    re.IGNORECASE,
)


def ensure_skip_navigation(text: str) -> str:
    """Inject keyboard skip link before .site-header and ensure <main id="main-content" tabindex="-1">."""
    if not SKIP_LINK_EXISTS_RE.search(text):
        text = HEADER_START_RE.sub(
            r'\1<a href="#main-content" class="skip-link">Skip to main content</a>\n\1\2',
            text,
            count=1,
        )

    def add_main_attrs(m: re.Match[str]) -> str:
        attrs = m.group(1)
        if not re.search(r'\bid\s*=', attrs, re.IGNORECASE):
            attrs = f' id="main-content"{attrs}'
        if not re.search(r'\btabindex\s*=', attrs, re.IGNORECASE):
            attrs = f'{attrs} tabindex="-1"'
        return f'<main{attrs}>'

    return MAIN_OPEN_RE.sub(add_main_attrs, text, count=1)


def normalize_decorative_nav_thumbs(text: str) -> str:
    """Tag decorative prev/next nav thumbnails inside hidden .project-nav-thumb anchors with an explicit class."""
    def patch_anchor(m: re.Match[str]) -> str:
        block = m.group(0)
        return re.sub(
            r'<img\b(?![^>]*\bclass\s*=)\s*',
            '<img class="project-nav-thumb-img" ',
            block,
            flags=re.IGNORECASE,
        )

    return NAV_THUMB_LINK_RE.sub(patch_anchor, text)


def write_sitemap(entries: list[dict[str, object]]) -> None:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
        '        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">',
    ]
    for entry in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{xmlutils.escape(str(entry['loc']))}</loc>")
        lines.append(f"    <lastmod>{xmlutils.escape(str(entry['lastmod']))}</lastmod>")
        lines.append(f"    <changefreq>{xmlutils.escape(str(entry['changefreq']))}</changefreq>")
        lines.append(f"    <priority>{xmlutils.escape(str(entry['priority']))}</priority>")
        for img_url in entry["images"]:  # type: ignore[attr-defined]
            lines.append("    <image:image>")
            lines.append(f"      <image:loc>{xmlutils.escape(str(img_url))}</image:loc>")
            lines.append(f"      <image:title>{xmlutils.escape(str(entry['image_title']))}</image:title>")
            lines.append("    </image:image>")
        lines.append("  </url>")
    lines.append("</urlset>\n")
    (ROOT / "sitemap.xml").write_bytes("\n".join(lines).encode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Inject SEO/JSON-LD, WebP <picture> markup, and generate sitemap.xml.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect without writing HTML or sitemap.xml.")
    parser.add_argument("--write", action="store_true", help="Write changes to HTML files and sitemap.xml.")
    args = parser.parse_args()

    write_mode = args.write and not args.dry_run
    project_status_raw = json.loads((ROOT / "data" / "project-status.json").read_text(encoding="utf-8"))
    status_by_file = project_status_raw.get("projects", {})
    lastmod_map = get_git_lastmod_map()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    html_files = sorted(p for p in ROOT.glob("*.html") if p.name != "showreel.html")
    sitemap_entries: list[dict[str, object]] = []
    files_changed = 0
    total_webp_sources = 0

    for path in html_files:
        raw_bytes = path.read_bytes()
        newline = "\r\n" if b"\r\n" in raw_bytes else "\n"
        text = raw_bytes.decode("utf-8")

        parsed = PageMetadataParser()
        parsed.feed(text)

        title = " ".join("".join(parsed.title_parts).split()) or f"{path.stem} — RDVS Studios"
        h1_title = " ".join("".join(parsed.h1_parts).split())
        desc = parsed.description or title
        canonical = f"{SITE_URL}/" if path.name == "index.html" else f"{SITE_URL}/{path.name}"
        hero_ref = pick_hero_ref(parsed)

        seo_block = render_seo_block(path.name, canonical, title, desc, hero_ref, h1_title, parsed)

        # Normalize line endings temporarily (also strips stray extra \r from CRLF)
        norm = EXISTING_SEO_RE.sub("", re.sub(r"\r+\n", "\n", text)).replace("\r", "")
        if META_DESC_RE.search(norm):
            norm = META_DESC_RE.sub(lambda m: m.group(1) + seo_block + "\n", norm, count=1)
        elif HEAD_CLOSE_RE.search(norm):
            norm = HEAD_CLOSE_RE.sub(lambda m: seo_block + "\n" + m.group(1), norm, count=1)
        else:
            raise RuntimeError(f"Could not find injection target in {path.name}")

        norm = CSS_LINK_RE.sub(rf"\1?v={CSS_VERSION}\2", norm)
        norm = ensure_skip_navigation(norm)
        norm = normalize_decorative_nav_thumbs(norm)
        norm, webp_count = rewrite_webp_pictures(norm)
        total_webp_sources += webp_count

        final_bytes = norm.replace("\n", newline).encode("utf-8")
        if final_bytes != raw_bytes:
            files_changed += 1
            if write_mode:
                path.write_bytes(final_bytes)

        if path.name in CORE_PAGES:
            prio, freq = CORE_PAGES[path.name]
        else:
            st = status_by_file.get(path.name, {})
            vis = st.get("visibility", "live")
            prio, freq = ("0.8", "monthly") if vis == "live" else ("0.6", "yearly")

        sitemap_entries.append({
            "loc": canonical,
            "lastmod": lastmod_map.get(path.name, today),
            "changefreq": freq,
            "priority": prio,
            "images": collect_page_images_for_sitemap(parsed, hero_ref),
            "image_title": h1_title or title,
        })

    if write_mode:
        write_sitemap(sitemap_entries)

    mode_label = "WRITTEN" if write_mode else "DRY-RUN"
    print(f"[{mode_label}] HTML files scanned: {len(html_files)} | Modified: {files_changed} | WebP <source> tags wired: {total_webp_sources} | Sitemap URLs: {len(sitemap_entries)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
