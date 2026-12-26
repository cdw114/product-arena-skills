#!/usr/bin/env python3
"""Multi-format scientific source extraction, template/deck inspection, and PDF figure auto-cropping."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

# OOXML namespaces
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

CAPTION_RE = re.compile(
    r"^\s*(?:Fig(?:ure)?\.?\s*\d+[A-Za-z]?|图\s*\d+[A-Za-z]?|Scheme\s*\d+|Table\s*\d+|表\s*\d+)\b",
    re.IGNORECASE,
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def linux_safe_env(work_root: Path | None = None) -> dict[str, str]:
    """Return an execution environment safe under read-only $HOME and headless Linux containers."""
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env.setdefault("SAL_USE_VCLPLUGIN", "svp")
    base = (work_root / "_runtime_tmp") if work_root is not None else Path(tempfile.gettempdir()) / "pptkit_rt"
    for var, sub in (
        ("HOME", "home"),
        ("XDG_CONFIG_HOME", "xdg_config"),
        ("XDG_CACHE_HOME", "xdg_cache"),
        ("MPLCONFIGDIR", "mpl"),
    ):
        cur = env.get(var, "")
        writable = False
        if cur:
            try:
                p = Path(cur)
                p.mkdir(parents=True, exist_ok=True)
                probe = p / f".wtest_{os.getpid()}"
                probe.write_text("", encoding="utf-8")
                probe.unlink(missing_ok=True)
                writable = True
            except OSError:
                writable = False
        if not writable:
            target = base / sub
            target.mkdir(parents=True, exist_ok=True)
            env[var] = str(target)
    return env


def run_cmd(cmd: list[str], timeout: int = 120, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except Exception as exc:
        return 1, "", str(exc)


def read_text_safe(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def detect_environment(work_root: Path | None = None) -> dict[str, Any]:
    env = linux_safe_env(work_root)
    pkgs: dict[str, bool] = {}
    for mod in ("pptx", "lxml", "PIL", "pymupdf", "pypdf", "matplotlib", "jsonschema"):
        try:
            __import__(mod)
            pkgs[mod] = True
        except Exception:
            pkgs[mod] = False
    pkgs["fitz"] = pkgs["pymupdf"]

    tools: dict[str, str | None] = {}
    for t in ("soffice", "libreoffice", "pdftoppm", "pdftotext", "pdffonts", "pdfimages", "fc-match", "tesseract"):
        tools[t] = shutil.which(t)

    cjk_font = "DejaVu Sans"
    latin_font = "Carlito"
    if tools["fc-match"]:
        for cand in ("Noto Sans CJK SC", "Noto Sans CJK", "WenQuanYi Micro Hei", "Source Han Sans SC", "Droid Sans Fallback"):
            rc, out, _ = run_cmd(["fc-match", "-f", "%{family}", cand], timeout=10, env=env)
            if rc == 0 and out.strip():
                fam = out.split(",")[0].strip()
                if any(k in fam.lower() for k in ("cjk", "han", "wenquanyi", "hei", "song", "kai", "ming", "yahei", "sim")):
                    cjk_font = fam
                    break
        for cand in ("Carlito", "Liberation Sans", "DejaVu Sans"):
            rc, out, _ = run_cmd(["fc-match", "-f", "%{family}", cand], timeout=10, env=env)
            if rc == 0 and out.strip():
                latin_font = out.split(",")[0].strip()
                break

    return {
        "python_packages": pkgs,
        "cli_tools": {k: bool(v) for k, v in tools.items()},
        "soffice_bin": tools["soffice"] or tools["libreoffice"],
        "preferred_cjk_font": cjk_font,
        "preferred_latin_font": latin_font,
    }


def potx_to_pptx_bytes(path: Path) -> bytes:
    """Convert .potx template content-type to .pptx presentation content-type in memory."""
    raw = path.read_bytes()
    if path.suffix.lower() != ".potx":
        return raw
    src_buf = io.BytesIO(raw)
    dst_buf = io.BytesIO()
    with zipfile.ZipFile(src_buf, "r") as zin, zipfile.ZipFile(dst_buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                txt = data.decode("utf-8", errors="replace")
                txt = txt.replace(
                    "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                )
                data = txt.encode("utf-8")
            zout.writestr(item, data)
    return dst_buf.getvalue()


def _hex_luma(hex_str: str) -> float:
    h = hex_str.lstrip("#")
    if len(h) != 6:
        return 255.0
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _extract_theme_and_bg(raw_bytes: bytes) -> dict[str, Any]:
    theme_colors: dict[str, str] = {}
    bg_hex: str | None = None
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        names = zf.namelist()
        theme_parts = sorted(n for n in names if n.startswith("ppt/theme/theme") and n.endswith(".xml"))
        if theme_parts:
            try:
                root = ET.fromstring(zf.read(theme_parts[0]))
                clr_scheme = root.find(f".//{{{A_NS}}}clrScheme")
                if clr_scheme is not None:
                    for child in clr_scheme:
                        tag = child.tag.split("}")[-1]
                        srgb = child.find(f"{{{A_NS}}}srgbClr")
                        sys_c = child.find(f"{{{A_NS}}}sysClr")
                        if srgb is not None and srgb.attrib.get("val"):
                            theme_colors[tag] = srgb.attrib["val"].upper()
                        elif sys_c is not None and sys_c.attrib.get("lastClr"):
                            theme_colors[tag] = sys_c.attrib["lastClr"].upper()
            except Exception:
                pass

        # Inspect slideMaster / first layout / first slide for explicit solid background
        check_order = (
            sorted(n for n in names if n.startswith("ppt/slideMasters/slideMaster") and n.endswith(".xml"))[:1]
            + sorted(n for n in names if n.startswith("ppt/slideLayouts/slideLayout") and n.endswith(".xml"))[:2]
            + sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))[:1]
        )
        for part in check_order:
            try:
                root = ET.fromstring(zf.read(part))
                bg = root.find(f".//{{{P_NS}}}bg")
                if bg is None:
                    continue
                srgb = bg.find(f".//{{{A_NS}}}srgbClr")
                if srgb is not None and srgb.attrib.get("val"):
                    bg_hex = srgb.attrib["val"].upper()
                    break
                sch = bg.find(f".//{{{A_NS}}}schemeClr")
                if sch is not None:
                    val = sch.attrib.get("val", "")
                    mapped = {"bg1": "lt1", "bg2": "lt2", "tx1": "dk1", "tx2": "dk2"}.get(val, val)
                    if mapped in theme_colors:
                        bg_hex = theme_colors[mapped]
                        break
            except Exception:
                pass

    if not bg_hex:
        bg_hex = theme_colors.get("lt1", "FFFFFF")
    is_dark = _hex_luma(bg_hex) < 128.0
    return {
        "bg_hex": f"#{bg_hex}",
        "is_dark": is_dark,
        "theme_colors": {k: f"#{v}" for k, v in theme_colors.items()},
    }


def _is_vertical_layout_xml(xml_bytes: bytes, layout_name: str) -> bool:
    low = layout_name.lower()
    if any(k in low for k in ("vertical", "verttx", "竖排")):
        return True
    try:
        txt = xml_bytes.decode("utf-8", errors="ignore")
        if 'vert="eaVert"' in txt or 'vert="vert"' in txt or 'vert="mongolianVert"' in txt:
            return True
    except Exception:
        pass
    return False


def inspect_deck(deck_path: Path, extract_media_dir: Path | None = None) -> dict[str, Any]:
    """Inspect a .pptx or .potx file: canvas, theme, layouts, slides, shapes, notes, embedded media."""
    from pptx import Presentation

    raw = potx_to_pptx_bytes(deck_path)
    theme_info = _extract_theme_and_bg(raw)
    prs = Presentation(io.BytesIO(raw))

    w_in = round(prs.slide_width.inches, 3)
    h_in = round(prs.slide_height.inches, 3)
    ratio = w_in / h_in if h_in else 1.777
    aspect = "16:9" if abs(ratio - 16 / 9) < 0.08 else ("4:3" if abs(ratio - 4 / 3) < 0.08 else f"{ratio:.2f}:1")

    layouts: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        for idx, lay in enumerate(prs.slide_layouts):
            part_name = lay.part.partname.lstrip("/")
            xml_b = zf.read(part_name) if part_name in zf.namelist() else b""
            vert = _is_vertical_layout_xml(xml_b, lay.name or "")
            phs = [
                {"idx": ph.placeholder_format.idx, "type": str(ph.placeholder_format.type).split(".")[-1].split(" ")[0]}
                for ph in lay.placeholders
            ]
            layouts.append({"index": idx, "name": lay.name or f"Layout {idx}", "vertical": vert, "placeholders": phs})

        # Collect media bytes for optional extraction
        extracted_media: list[dict[str, Any]] = []
        if extract_media_dir is not None:
            extract_media_dir.mkdir(parents=True, exist_ok=True)

        slides_info: list[dict[str, Any]] = []
        for s_idx, slide in enumerate(prs.slides, 1):
            spart = slide.part.partname.lstrip("/")
            s_sha = sha256_bytes(zf.read(spart)) if spart in zf.namelist() else ""
            title_txt = ""
            if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
                title_txt = slide.shapes.title.text_frame.text.strip()

            shapes_out: list[dict[str, Any]] = []
            slide_media: list[str] = []
            for sh in slide.shapes:
                item: dict[str, Any] = {
                    "id": sh.shape_id,
                    "name": sh.name,
                    "bbox_in": [
                        round(sh.left / 914400, 2),
                        round(sh.top / 914400, 2),
                        round(sh.width / 914400, 2),
                        round(sh.height / 914400, 2),
                    ],
                }
                if sh.has_table:
                    tbl = sh.table
                    item["kind"] = "table"
                    item["rows"] = len(tbl.rows)
                    item["cols"] = len(tbl.columns)
                    item["preview"] = [
                        [cell.text.strip()[:40] for cell in row.cells]
                        for row in list(tbl.rows)[:4]
                    ]
                elif sh.shape_type == 13:  # PICTURE
                    item["kind"] = "picture"
                    try:
                        img = sh.image
                        ext = img.ext or "png"
                        fname = f"{deck_path.stem}_s{s_idx}_sh{sh.shape_id}.{ext}"
                        if extract_media_dir is not None:
                            out_p = extract_media_dir / fname
                            out_p.write_bytes(img.blob)
                            w_px, h_px = _image_dimensions(out_p)
                            extracted_media.append(
                                {
                                    "slide": s_idx,
                                    "shape_id": sh.shape_id,
                                    "path": str(out_p),
                                    "width_px": w_px,
                                    "height_px": h_px,
                                    "aspect": round(w_px / h_px, 2) if h_px else 1.0,
                                }
                            )
                            item["extracted_path"] = str(out_p)
                            slide_media.append(str(out_p))
                    except Exception:
                        pass
                elif sh.has_text_frame:
                    txt = sh.text_frame.text.strip()
                    if not txt:
                        continue
                    item["kind"] = "text"
                    item["text"] = txt[:260]
                    if not title_txt and sh.top < prs.slide_height * 0.25 and len(txt) > 3:
                        title_txt = txt.splitlines()[0].strip()
                else:
                    continue
                shapes_out.append(item)

            notes_txt = ""
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                notes_txt = slide.notes_slide.notes_text_frame.text.strip()

            slides_info.append(
                {
                    "slide_number": s_idx,
                    "part": spart,
                    "sha256": s_sha,
                    "title": title_txt[:140],
                    "shapes": shapes_out,
                    "notes": notes_txt[:400],
                    "media": slide_media,
                }
            )

    return {
        "path": str(deck_path),
        "filename": deck_path.name,
        "is_potx": deck_path.suffix.lower() == ".potx",
        "width_in": w_in,
        "height_in": h_in,
        "aspect": aspect,
        "theme": theme_info,
        "slide_count": len(slides_info),
        "layouts": layouts,
        "slides": slides_info,
        "extracted_media": extracted_media,
    }


def _image_dimensions(path: Path) -> tuple[int, int]:
    try:
        from PIL import Image

        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:
        return 0, 0


def _trim_white_border(img_path: Path, pad_px: int = 8) -> tuple[int, int]:
    """Trim pure-white outer whitespace around a cropped PDF figure cleanly."""
    try:
        from PIL import Image, ImageChops

        with Image.open(img_path) as im:
            rgb = im.convert("RGB")
            bg = Image.new("RGB", rgb.size, (255, 255, 255))
            diff = ImageChops.difference(rgb, bg)
            # Threshold subtle JPEG/AA noise (< 14)
            mask = diff.convert("L").point(lambda p: 255 if p > 14 else 0)
            bbox = mask.getbbox()
            if bbox:
                x0 = max(0, bbox[0] - pad_px)
                y0 = max(0, bbox[1] - pad_px)
                x1 = min(rgb.width, bbox[2] + pad_px)
                y1 = min(rgb.height, bbox[3] + pad_px)
                if (x1 - x0) >= 80 and (y1 - y0) >= 60:
                    cropped = rgb.crop((x0, y0, x1, y1))
                    cropped.save(img_path, format="PNG")
                    return cropped.width, cropped.height
            return rgb.width, rgb.height
    except Exception:
        return _image_dimensions(img_path)


def _open_pymupdf():
    try:
        import pymupdf as mod
    except ImportError:
        import fitz as mod
    try:
        mod.TOOLS.mupdf_display_errors(False)
        mod.TOOLS.mupdf_display_warnings(False)
    except Exception:
        pass
    return mod


def crop_pdf_region(pdf_path: Path, page_1based: int, bbox_norm: tuple[float, float, float, float], out_path: Path, dpi: int = 250) -> dict[str, Any]:
    """Crop a normalized bbox (x0, y0, x1, y1 in [0, 1]) from a PDF page at high DPI."""
    fitz = _open_pymupdf()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(str(pdf_path))
    try:
        if page_1based < 1 or page_1based > len(doc):
            raise ValueError(f"page {page_1based} out of range 1..{len(doc)}")
        page = doc[page_1based - 1]
        r = page.rect
        x0, y0, x1, y1 = bbox_norm
        clip = fitz.Rect(
            r.x0 + max(0.0, min(1.0, x0)) * r.width,
            r.y0 + max(0.0, min(1.0, y0)) * r.height,
            r.x0 + max(0.0, min(1.0, x1)) * r.width,
            r.y0 + max(0.0, min(1.0, y1)) * r.height,
        )
        pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
        pix.save(str(out_path))
    finally:
        doc.close()
    w, h = _trim_white_border(out_path)
    return {"path": str(out_path), "page": page_1based, "width_px": w, "height_px": h, "aspect": round(w / h, 2) if h else 1.0}


def _auto_crop_pdf_figures(pdf_path: Path, fig_dir: Path, dpi: int = 220, max_figs: int = 12) -> list[dict[str, Any]]:
    """Locate figure captions in a PDF and crop the associated graphic region above/beside each caption."""
    try:
        fitz = _open_pymupdf()
    except Exception:
        return []

    fig_dir.mkdir(parents=True, exist_ok=True)
    crops: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    doc = fitz.open(str(pdf_path))
    try:
        for p_idx in range(len(doc)):
            if len(crops) >= max_figs:
                break
            page = doc[p_idx]
            pw, ph = page.rect.width, page.rect.height
            blocks = page.get_text("blocks")
            cap_blocks: list[tuple[tuple[float, float, float, float], str, str]] = []
            for b in blocks:
                if len(b) < 5 or not isinstance(b[4], str):
                    continue
                txt = " ".join(b[4].split())
                m = re.match(r"^(Fig(?:ure)?\.?\s*\d+|图\s*\d+|Scheme\s*\d+)(?=[\s.:|·\-–—(])", txt, re.IGNORECASE)
                if m and len(txt) >= 10:
                    rest = txt[m.end():].lstrip(" .:|·-–—")
                    if rest and not re.match(r"^(?:shows|illustrates|presents|compares|displays|summarizes|depicts|demonstrates|is|are|was|were|and|in|of|for)\b", rest, re.IGNORECASE):
                        label = re.sub(r"\s+", "", m.group(1)).replace("Figure", "Fig").replace(".", "")
                        cap_blocks.append(((b[0], b[1], b[2], b[3]), label, txt[:180]))

            if not cap_blocks:
                continue

            # Collect large embedded images first; also scan vector drawings so multi-panel figures (raster + vector) are complete
            img_rects: list[Any] = []
            for img in page.get_images(full=True):
                try:
                    for r in page.get_image_rects(img[0]):
                        if r.width >= pw * 0.14 and r.height >= ph * 0.08:
                            img_rects.append(r)
                except Exception:
                    pass
            # Detect page running-header bottom and right/left vertical margin watermarks (e.g. Science/arXiv stamps)
            header_floor = ph * 0.052
            margin_left_wall = pw * 0.015
            margin_right_wall = pw * 0.985
            for b in blocks:
                if len(b) < 5 or not isinstance(b[4], str):
                    continue
                bx0, by0, bx1, by1 = b[0], b[1], b[2], b[3]
                btxt = " ".join(b[4].split())
                if by1 < ph * 0.065 and len(btxt) < 120:
                    header_floor = max(header_floor, by1 + 10.0)
                if (by1 - by0) > ph * 0.12 and (bx1 - bx0) < pw * 0.045:
                    if bx0 > pw * 0.90:
                        margin_right_wall = min(margin_right_wall, bx0 - 4.0)
                    elif bx1 < pw * 0.08:
                        margin_left_wall = max(margin_left_wall, bx1 + 4.0)

            draw_rects: list[Any] = []
            try:
                drawings = page.get_drawings()
                step = max(1, len(drawings) // 3000)
                for d in drawings[::step]:
                    r = d.get("rect")
                    if r is not None and r.width >= 6 and r.height >= 6 and r.width < pw * 0.96 and r.height < ph * 0.92:
                        # Skip thin page running-header/footer rules
                        if r.y1 < max(ph * 0.065, header_floor) or r.y0 > ph * 0.95:
                            continue
                        if r.x0 > margin_right_wall or r.x1 < margin_left_wall:
                            continue
                        draw_rects.append(r)
            except Exception:
                pass
            gfx_rects = img_rects + draw_rects

            for cap_box, label, cap_txt in cap_blocks:
                if len(crops) >= max_figs:
                    break
                key = f"{pdf_path.stem}_{label.lower()}"
                if key in seen_labels:
                    continue
                cx0, cy0, cx1, cy1 = cap_box
                above_limit = max(header_floor, cy0 - ph * 0.65)
                # Never reach above an earlier figure's caption stacked on the same page
                for obox, _, _ in cap_blocks:
                    if obox != cap_box and obox[3] < cy0 - 15 and obox[2] > cx0 - pw * 0.15 and obox[0] < cx1 + pw * 0.15:
                        above_limit = max(above_limit, obox[3] + 4.0)
                band_x0 = margin_left_wall
                band_x1 = margin_right_wall
                is_above_caption = False
                # 1. Directly above caption (must span meaningful height so stray lines never hijack side-caption figures)
                matched = [
                    r for r in gfx_rects
                    if r.y1 <= cy0 + 12 and r.y0 >= above_limit - 10
                    and (r.x1 > cx0 - pw * 0.20 and r.x0 < cx1 + pw * 0.20)
                ]
                if matched and (max(r.y1 for r in matched) - min(r.y0 for r in matched)) < ph * 0.10:
                    matched = []
                # If a real figure sits above the caption, expand horizontally across multi-panel bands when no body-prose column occupies the side
                if matched:
                    is_above_caption = True
                    band_y0 = min(r.y0 for r in matched)
                    band_y1 = cy0 - 4
                    left_prose = [
                        b[2] for b in blocks
                        if len(b) >= 5 and isinstance(b[4], str)
                        and len(" ".join(b[4].split())) > 55
                        and b[1] < band_y1 and b[3] > band_y0 + 12
                        and b[2] <= cx0 + 12
                    ]
                    right_prose = [
                        b[0] for b in blocks
                        if len(b) >= 5 and isinstance(b[4], str)
                        and len(" ".join(b[4].split())) > 55
                        and b[1] < band_y1 and b[3] > band_y0 + 12
                        and b[0] >= cx1 - 12
                    ]
                    band_x0 = max(margin_left_wall, (max(left_prose) + 8) if left_prose else margin_left_wall)
                    band_x1 = min(margin_right_wall, (min(right_prose) - 8) if right_prose else margin_right_wall)
                    expanded = [
                        r for r in gfx_rects
                        if r.y1 <= cy0 + 12 and r.y0 >= max(above_limit - 10, band_y0 - 24)
                        and r.x0 >= band_x0 - 8 and r.x1 <= band_x1 + 8
                    ]
                    if expanded:
                        matched = expanded
                # 2. Overlapping or side-column caption (e.g. Science/Nature left caption beside wide graphic)
                if not matched:
                    matched = [
                        r for r in gfx_rects
                        if r.y1 >= cy0 - ph * 0.25 and r.y0 <= cy1 + ph * 0.15
                        and (r.width >= pw * 0.20 or r.height >= ph * 0.12)
                    ]
                # 3. Top caption -> look below
                if not matched and cy0 < ph * 0.28:
                    matched = [
                        r for r in gfx_rects
                        if r.y0 >= cy1 - 8 and r.y1 <= min(ph * 0.94, cy1 + ph * 0.62)
                    ]
                if not matched:
                    continue

                # If matched is dominated by a single large pre-composited embedded image (e.g. Science Fig. 1), use tight padding so side caption & running header are excluded
                big_imgs = [r for r in matched if r in img_rects and r.width >= pw * 0.50 and r.height >= ph * 0.30]
                if big_imgs and len(big_imgs) == 1:
                    r0 = big_imgs[0]
                    ux0 = max(margin_left_wall, r0.x0 - 4)
                    uy0 = max(header_floor, r0.y0 - 4)
                    ux1 = min(margin_right_wall, r0.x1 + 4)
                    uy1 = min(ph * 0.96, r0.y1 + 4)
                else:
                    # Vector or multi-panel plot: expand to include axis ticks, rotated y-labels, x-labels, legends, and panel headers
                    raw_x0 = min(r.x0 for r in matched)
                    raw_y0 = min(r.y0 for r in matched)
                    raw_x1 = max(r.x1 for r in matched)
                    raw_y1 = max(r.y1 for r in matched)
                    if is_above_caption:
                        # A figure above its caption naturally spans at least its caption's column width (bounded by neighbor prose columns)
                        raw_x0 = min(raw_x0, max(band_x0, cx0 - 6))
                        raw_x1 = max(raw_x1, min(band_x1, cx1 + 4))
                    top_floor = above_limit if is_above_caption else header_floor
                    for b in blocks:
                        if len(b) < 5 or not isinstance(b[4], str):
                            continue
                        bx0, by0, bx1, by1 = b[0], b[1], b[2], b[3]
                        btxt = " ".join(b[4].split())
                        # Include short panel/axis labels inside the vertical band of the figure (exclude running header, margin stamps, long prose/captions)
                        if by0 >= max(top_floor, raw_y0 - 24) and by1 <= (cy0 - 3 if cy0 > raw_y0 + ph * 0.12 else raw_y1 + 22):
                            if len(btxt) <= 85 and not CAPTION_RE.match(btxt):
                                if bx0 >= max(band_x0, raw_x0 - 55) and bx1 <= min(band_x1, raw_x1 + 55):
                                    raw_x0 = min(raw_x0, bx0)
                                    raw_y0 = min(raw_y0, by0)
                                    raw_x1 = max(raw_x1, bx1)
                                    raw_y1 = max(raw_y1, by1)
                    ux0 = max(band_x0, raw_x0 - 24)
                    uy0 = max(top_floor, raw_y0 - 16)
                    ux1 = min(band_x1, raw_x1 + 20)
                    uy1 = min(ph * 0.96, raw_y1 + 14)
                    # When caption sits directly below the plot, reach down to cy0-3 so bottom x-axis labels & ticks are never clipped (_trim_white_border trims excess whitespace)
                    if is_above_caption and cy0 > uy0 + ph * 0.12:
                        if cy0 - raw_y1 <= 48:
                            uy1 = max(uy1, cy0 - 3)
                        if uy1 > cy0 - 3:
                            uy1 = max(uy0 + ph * 0.10, cy0 - 3)
                    # Only clip side-column caption out when caption vertically overlaps the figure region
                    if cy0 < uy1 - 12 and cy1 > uy0 + 12 and (cx1 - cx0) < pw * 0.38:
                        if ux0 < cx1 and ux1 > cx1 + pw * 0.25:
                            ux0 = max(ux0, cx1 + 4)
                        elif ux1 > cx0 and ux0 < cx0 - pw * 0.25:
                            ux1 = min(ux1, cx0 - 4)
                    # Also never bleed into an adjacent body-prose column beside the figure
                    for b in blocks:
                        if len(b) < 5 or not isinstance(b[4], str):
                            continue
                        btxt = " ".join(b[4].split())
                        if len(btxt) > 55 and b[1] < uy1 - 10 and b[3] > uy0 + 10:
                            if b[0] >= raw_x1 - 4 and ux1 > b[0] - 8:
                                ux1 = max(ux0 + pw * 0.15, b[0] - 8)
                            elif b[2] <= raw_x0 + 4 and ux0 < b[2] + 8:
                                ux0 = min(ux1 - pw * 0.15, b[2] + 8)
                if (ux1 - ux0) < pw * 0.20 or (uy1 - uy0) < ph * 0.10:
                    continue

                clip = fitz.Rect(ux0, uy0, ux1, uy1)
                safe_lbl = re.sub(r"[^A-Za-z0-9_-]", "", label.lower()) or f"p{p_idx+1}"
                out_p = fig_dir / f"{pdf_path.stem}_{safe_lbl}_p{p_idx+1}.png"
                pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
                pix.save(str(out_p))
                w_px, h_px = _trim_white_border(out_p)
                if w_px < 180 or h_px < 120:
                    out_p.unlink(missing_ok=True)
                    continue
                seen_labels.add(key)
                crops.append(
                    {
                        "label": label,
                        "page": p_idx + 1,
                        "path": str(out_p),
                        "width_px": w_px,
                        "height_px": h_px,
                        "aspect": round(w_px / h_px, 2) if h_px else 1.0,
                        "caption": cap_txt,
                    }
                )

        # Fallback: if caption matching found < 2 figures, render page regions around large embedded images (composite pixmap preserves axis labels!)
        if len(crops) < 2:
            for p_idx in range(len(doc)):
                if len(crops) >= max_figs:
                    break
                page = doc[p_idx]
                pw, ph = page.rect.width, page.rect.height
                im_rects = []
                for img in page.get_images(full=True):
                    try:
                        for r in page.get_image_rects(img[0]):
                            if r.width >= pw * 0.22 and r.height >= ph * 0.12:
                                im_rects.append(r)
                    except Exception:
                        pass
                if not im_rects:
                    continue
                ux0 = max(pw * 0.02, min(r.x0 for r in im_rects) - 24)
                uy0 = max(ph * 0.04, min(r.y0 for r in im_rects) - 18)
                ux1 = min(pw * 0.98, max(r.x1 for r in im_rects) + 18)
                uy1 = min(ph * 0.96, max(r.y1 for r in im_rects) + 18)
                out_p = fig_dir / f"{pdf_path.stem}_region_p{p_idx+1}.png"
                page.get_pixmap(dpi=dpi, clip=fitz.Rect(ux0, uy0, ux1, uy1), alpha=False).save(str(out_p))
                w_px, h_px = _trim_white_border(out_p)
                if w_px < 220 or h_px < 150:
                    out_p.unlink(missing_ok=True)
                    continue
                crops.append(
                    {
                        "label": f"Region-p{p_idx+1}",
                        "page": p_idx + 1,
                        "path": str(out_p),
                        "width_px": w_px,
                        "height_px": h_px,
                        "aspect": round(w_px / h_px, 2) if h_px else 1.0,
                        "caption": f"Composite figure region from {pdf_path.name} p.{p_idx+1}",
                    }
                )
    finally:
        doc.close()
    return crops


def extract_pdf(pdf_path: Path, out_dir: Path, fig_dir: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Extract page-indexed text, captions, and auto-cropped figures from a PDF; detect corrupt PDFs cleanly."""
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_head = pdf_path.read_bytes()[:64] if pdf_path.exists() else b""
    pages_text: list[str] = []
    method = "none"
    err_msg = ""

    # Attempt PyMuPDF first
    mupdf_err_text = ""
    total_images = 0
    try:
        fitz = _open_pymupdf()
        try:
            fitz.TOOLS.reset_mupdf_warnings()
        except Exception:
            pass
        doc = fitz.open(str(pdf_path))
        try:
            for p in doc:
                pages_text.append(p.get_text("text") or "")
                total_images += len(p.get_images(full=True))
            method = "pymupdf"
        finally:
            doc.close()
        try:
            mupdf_err_text = (fitz.TOOLS.mupdf_warnings() or "").strip()
        except Exception:
            pass
    except Exception as exc:
        err_msg = f"pymupdf: {exc}"

    # Fallback to pdftotext if PyMuPDF failed or extracted 0 chars
    if not pages_text or sum(len(t.strip()) for t in pages_text) == 0:
        rc, out, err = run_cmd(["pdftotext", "-layout", str(pdf_path), "-"], timeout=60, env=env)
        if rc == 0 and out.strip():
            pages_text = out.split("\x0c")
            if pages_text and not pages_text[-1].strip():
                pages_text.pop()
            method = "pdftotext"
        elif rc != 0:
            err_msg = (err_msg + "; " if err_msg else "") + f"pdftotext rc={rc}: {err.strip()[:160]}"

    total_chars = sum(len(t.strip()) for t in pages_text)
    if not pages_text or total_chars == 0:
        is_pdf_header = b"%PDF-" in raw_head
        has_mupdf_error = bool(mupdf_err_text and "error" in mupdf_err_text.lower())
        is_scanned = is_pdf_header and len(pages_text) > 0 and (not has_mupdf_error) and total_images > 0
        if is_scanned:
            ocr_pages: list[str] = []
            page_imgs: list[dict[str, Any]] = []
            tess_bin = shutil.which("tesseract")
            try:
                fitz = _open_pymupdf()
                doc = fitz.open(str(pdf_path))
                try:
                    if fig_dir is not None:
                        fig_dir.mkdir(parents=True, exist_ok=True)
                    for i, pg in enumerate(doc[:6], 1):
                        if fig_dir is not None:
                            pp = fig_dir / f"{pdf_path.stem}_scan_p{i}.png"
                            pg.get_pixmap(dpi=200, alpha=False).save(str(pp))
                            w_px, h_px = _image_dimensions(pp)
                            page_imgs.append({"label": f"Scan-p{i}", "page": i, "path": str(pp), "width_px": w_px, "height_px": h_px, "aspect": round(w_px / h_px, 2) if h_px else 1.0, "caption": f"Scanned page {i} from {pdf_path.name}"})
                            if tess_bin:
                                rc_o, out_o, _ = run_cmd([tess_bin, str(pp), "stdout"], timeout=30, env=env)
                                if rc_o == 0 and out_o.strip():
                                    ocr_pages.append(f"=== PAGE {i} (OCR) ===\n{out_o.strip()}\n")
                finally:
                    doc.close()
            except Exception:
                pass
            pages_txt_p = None
            if ocr_pages:
                pages_txt_p = out_dir / f"{pdf_path.stem}_pages.txt"
                pages_txt_p.write_text("\n".join(ocr_pages), encoding="utf-8")
            return {
                "path": str(pdf_path),
                "filename": pdf_path.name,
                "corrupt": False,
                "scanned_pdf": True,
                "pages": len(pages_text),
                "total_chars": sum(len(x) for x in ocr_pages),
                "method": "tesseract_ocr" if ocr_pages else "scanned_image_only",
                "error": "" if ocr_pages else "Image-only scanned PDF (0 text layer; OCR unavailable — declare limitation honestly)",
                "pages_txt": str(pages_txt_p) if pages_txt_p else None,
                "captions": [],
                "cropped_figures": page_imgs,
            }
        is_corrupt = (not is_pdf_header) or (not pages_text) or has_mupdf_error or (total_images == 0)
        return {
            "path": str(pdf_path),
            "filename": pdf_path.name,
            "corrupt": is_corrupt,
            "scanned_pdf": False,
            "pages": len(pages_text),
            "total_chars": 0,
            "method": method,
            "error": err_msg or mupdf_err_text or "PDF has 0 extractable pages/characters and 0 images",
            "pages_txt": None,
            "captions": [],
            "cropped_figures": [],
        }

    # Write linear page-marked text
    pages_txt = out_dir / f"{pdf_path.stem}_pages.txt"
    parts: list[str] = []
    captions: list[dict[str, Any]] = []
    low_text_pages: list[int] = []
    for i, txt in enumerate(pages_text, 1):
        clean = txt.strip()
        if len(clean) < 80:
            low_text_pages.append(i)
        parts.append(f"=== PAGE {i} ===\n{clean}\n")
        for ln in clean.splitlines():
            s = ln.strip()
            if CAPTION_RE.match(s) and len(s) >= 10:
                captions.append({"page": i, "text": s[:200]})
    pages_txt.write_text("\n".join(parts), encoding="utf-8")

    cropped = _auto_crop_pdf_figures(pdf_path, fig_dir) if fig_dir is not None else []
    return {
        "path": str(pdf_path),
        "filename": pdf_path.name,
        "corrupt": False,
        "pages": len(pages_text),
        "total_chars": total_chars,
        "low_text_pages": low_text_pages,
        "method": method,
        "pages_txt": str(pages_txt),
        "captions": captions[:30],
        "cropped_figures": cropped,
    }


def extract_non_pdf(path: Path, out_dir: Path) -> dict[str, Any]:
    """Extract structured text/tables from JATS XML, LaTeX, DOCX, CSV/TSV, Markdown, or JSON."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = path.suffix.lower()
    info: dict[str, Any] = {"path": str(path), "filename": path.name, "ext": ext}

    if ext == ".xml":
        txt, enc = read_text_safe(path)
        try:
            root = ET.fromstring(txt)
            lines: list[str] = []
            for elem in root.iter():
                tag = elem.tag.split("}")[-1].lower()
                if tag in ("article-title", "title", "sec-title"):
                    val = " ".join("".join(elem.itertext()).split())
                    if val:
                        lines.append(f"\n## {val}")
                elif tag in ("p", "caption", "label"):
                    val = " ".join("".join(elem.itertext()).split())
                    if val and len(val) > 2:
                        lines.append(val)
                elif tag == "table":
                    rows = []
                    for tr in elem.iter():
                        if tr.tag.split("}")[-1].lower() == "tr":
                            cells = [
                                " ".join("".join(td.itertext()).split())
                                for td in tr
                                if td.tag.split("}")[-1].lower() in ("td", "th")
                            ]
                            if cells:
                                rows.append(" | ".join(cells))
                    if rows:
                        lines.append("\n[TABLE]\n" + "\n".join(rows) + "\n[/TABLE]")
            extracted = "\n".join(lines) if lines else " ".join("".join(root.itertext()).split())
            out_txt = out_dir / f"{path.stem}_xml.txt"
            out_txt.write_text(extracted, encoding="utf-8")
            info.update({"encoding": enc, "chars": len(extracted), "extracted_txt": str(out_txt)})
        except Exception as exc:
            info["error"] = f"xml parse failed: {exc}"
        return info

    if ext in (".csv", ".tsv"):
        txt, enc = read_text_safe(path)
        delim = "\t" if ext == ".tsv" else ","
        rows = list(csv.reader(io.StringIO(txt), delimiter=delim))
        out_txt = out_dir / f"{path.stem}_table.txt"
        out_txt.write_text("\n".join(" | ".join(r) for r in rows[:200]), encoding="utf-8")
        info.update(
            {
                "encoding": enc,
                "rows": len(rows),
                "headers": rows[0] if rows else [],
                "preview_rows": rows[1:6],
                "extracted_txt": str(out_txt),
            }
        )
        return info

    if ext == ".docx":
        try:
            lines = []
            with zipfile.ZipFile(path, "r") as zf:
                root = ET.fromstring(zf.read("word/document.xml"))
                for p in root.iter(f"{{{W_NS}}}p"):
                    t = "".join(n.text or "" for n in p.iter(f"{{{W_NS}}}t")).strip()
                    if t:
                        lines.append(t)
                for tbl in root.iter(f"{{{W_NS}}}tbl"):
                    lines.append("[TABLE]")
                    for tr in tbl.findall(f"{{{W_NS}}}tr"):
                        cells = [
                            "".join(n.text or "" for n in tc.iter(f"{{{W_NS}}}t")).strip()
                            for tc in tr.findall(f"{{{W_NS}}}tc")
                        ]
                        lines.append(" | ".join(cells))
                    lines.append("[/TABLE]")
            extracted = "\n".join(lines)
            out_txt = out_dir / f"{path.stem}_docx.txt"
            out_txt.write_text(extracted, encoding="utf-8")
            info.update({"chars": len(extracted), "extracted_txt": str(out_txt)})
        except Exception as exc:
            info["error"] = f"docx parse failed: {exc}"
        return info

    if ext in (".md", ".txt", ".tex", ".json"):
        txt, enc = read_text_safe(path)
        info.update({"encoding": enc, "chars": len(txt), "preview": txt[:400]})
        return info

    return info


def _summarize_contract(case_obj: dict[str, Any]) -> dict[str, Any]:
    """Summarize output_contract or output_schema so the Agent sees exact required keys & enums at a glance."""
    schema = case_obj.get("output_schema") or case_obj.get("output_contract")
    summary: dict[str, Any] = {
        "case_id": case_obj.get("case_id"),
        "deliverable_filename": case_obj.get("deliverable_filename", "presentation.pptx"),
        "constraints": case_obj.get("constraints") or {},
    }
    if isinstance(schema, list):
        summary["contract_kind"] = "list"
        summary["required_keys"] = [str(k) for k in schema]
        summary["additional_properties"] = True
    elif isinstance(schema, dict):
        if schema.get("type") == "object" or "properties" in schema or "required" in schema:
            summary["contract_kind"] = "json_schema"
            summary["required_keys"] = list(schema.get("required") or [])
            summary["additional_properties"] = schema.get("additionalProperties", True)
            props = schema.get("properties") or {}
            st_prop = props.get("status")
            if isinstance(st_prop, dict) and "enum" in st_prop:
                summary["status_enum"] = st_prop["enum"]
            if "expected_files" in schema:
                summary["expected_files"] = schema["expected_files"]
        else:
            summary["contract_kind"] = "dict"
            summary["required_keys"] = list(schema.keys())
            summary["additional_properties"] = True
    else:
        summary["contract_kind"] = "default"
        summary["required_keys"] = ["case_id", "status", "editable_source", "content_map", "compliance_checks", "exceptions"]
    return summary


def probe_case(input_dir: Path, work_dir: Path) -> dict[str, Any]:
    """One-call full inspection of /input: case contract, task.md, workorders, templates, starting decks, and sources."""
    work_dir.mkdir(parents=True, exist_ok=True)
    src_dir = work_dir / "sources"
    fig_dir = work_dir / "figs"
    media_dir = work_dir / "deck_media"
    env_info = detect_environment(work_dir)
    safe_env = linux_safe_env(work_dir)

    all_files = sorted(p for p in input_dir.rglob("*") if p.is_file())
    case_obj: dict[str, Any] = {}
    task_md = ""
    workorders: list[dict[str, Any]] = []
    material_json: dict[str, Any] | None = None
    decks: list[dict[str, Any]] = []
    pdfs: list[dict[str, Any]] = []
    non_pdfs: list[dict[str, Any]] = []
    raw_images: list[dict[str, Any]] = []
    corrupt_sources: list[dict[str, Any]] = []

    for p in all_files:
        rel = str(p.relative_to(input_dir)).replace("\\", "/")
        low = p.name.lower()
        ext = p.suffix.lower()
        if low == "case.json":
            try:
                case_obj = json.loads(read_text_safe(p)[0])
            except Exception as exc:
                corrupt_sources.append({"file": rel, "error": f"case.json invalid: {exc}"})
        elif low == "task.md":
            task_md = read_text_safe(p)[0]
        elif low == "material.json":
            try:
                material_json = json.loads(read_text_safe(p)[0])
            except Exception:
                pass
        elif "workorder" in low and ext == ".json":
            try:
                workorders.append({"file": rel, "content": json.loads(read_text_safe(p)[0])})
            except Exception:
                pass
        elif ext in (".pptx", ".potx"):
            try:
                d_info = inspect_deck(p, extract_media_dir=media_dir)
                d_info["relpath"] = rel
                decks.append(d_info)
            except Exception as exc:
                corrupt_sources.append({"file": rel, "error": f"deck inspect failed: {exc}"})
        elif ext == ".pdf":
            p_info = extract_pdf(p, src_dir, fig_dir=fig_dir, env=safe_env)
            p_info["relpath"] = rel
            pdfs.append(p_info)
            if p_info.get("corrupt"):
                corrupt_sources.append({"file": rel, "error": p_info.get("error", "corrupt PDF")})
        elif ext in (".png", ".jpg", ".jpeg"):
            w, h = _image_dimensions(p)
            raw_images.append({"relpath": rel, "path": str(p), "width_px": w, "height_px": h, "aspect": round(w / h, 2) if h else 1.0})
        elif ext in (".xml", ".csv", ".tsv", ".docx", ".tex", ".md", ".txt", ".json"):
            np_info = extract_non_pdf(p, src_dir)
            np_info["relpath"] = rel
            non_pdfs.append(np_info)

    # Identify template vs starting_deck cleanly
    constraints = case_obj.get("constraints") or {}
    tpl_hint = str(constraints.get("target_template") or case_obj.get("template_path") or "").lower()
    start_hint = str(constraints.get("starting_deck") or case_obj.get("starting_deck") or "").lower()
    template_deck = None
    starting_deck = None
    for d in decks:
        fn = d["filename"].lower()
        if (tpl_hint and fn == Path(tpl_hint).name.lower()) or "template" in fn or d["is_potx"]:
            template_deck = d
        elif (start_hint and fn == Path(start_hint).name.lower()) or "starting" in fn or "draft" in fn:
            starting_deck = d
    if template_deck is None and len(decks) == 1 and not start_hint and "starting" not in decks[0]["filename"].lower():
        template_deck = decks[0]
    if starting_deck is None and len(decks) == 1 and template_deck is None:
        starting_deck = decks[0]

    # Recommend execution track clearly
    if corrupt_sources and any(s["file"].lower().endswith(".pdf") for s in corrupt_sources) and not any(not p.get("corrupt") for p in pdfs) and not non_pdfs:
        recommended_track = "REFUSE_CORRUPT_SOURCE"
    elif starting_deck is not None and template_deck is None:
        recommended_track = "TRACK_B_SURGICAL_EDIT"
    else:
        recommended_track = "TRACK_A_BUILD"

    probe = {
        "input_dir": str(input_dir),
        "work_dir": str(work_dir),
        "recommended_track": recommended_track,
        "contract_summary": _summarize_contract(case_obj),
        "task_md_preview": task_md[:1800],
        "workorders": workorders,
        "material_json_keys": list(material_json.keys()) if isinstance(material_json, dict) else None,
        "environment": env_info,
        "template_deck": template_deck,
        "starting_deck": starting_deck,
        "pdfs": pdfs,
        "non_pdf_sources": non_pdfs,
        "raw_images": raw_images,
        "corrupt_sources": corrupt_sources,
    }
    (work_dir / "probe.json").write_text(json.dumps(probe, ensure_ascii=False, indent=2), encoding="utf-8")
    return probe
