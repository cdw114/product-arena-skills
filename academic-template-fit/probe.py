#!/usr/bin/env python3
"""probe.py — Pure Step-1 Intelligence Extractor for academic-template-fit (v6).

Design invariants:
1. NEVER writes anything to /app/output/ and NEVER writes dummy/placeholder slide drafts.
2. In ONE fast call (<5s), extracts EVERYTHING the LLM needs to author an 85+ point deck_spec.json:
   - Exact case.json / task.md / material.json / *workorder*.json constraints & output_contract.
   - Target template (.pptx/.potx) master/layout/theme palette, font families, and wide-canvas slot audit.
   - Starting deck (if present) per-slide text, tables, notes, and embedded images.
   - Full scientific PDF extraction:
       * /app/work/sources/pages.txt       (clean physical-page-numbered full text)
       * /app/work/paper_digest.md         (compact high-signal digest: abstract, headings, all captions, quantitative findings)
       * /app/work/assets/fig_XX.png       (caption-excluded, whitespace-trimmed 300 DPI figures — raster + vector!)
       * /app/work/case_brief.json         (machine-readable inventory of all constraints, template palette, assets, tables)
3. Prints a crisp (<110-line) structured stdout brief ending with exact deck_spec.json schema & build command.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24 (no deprecation warning)
except Exception:
    try:
        import fitz
    except Exception:
        fitz = None
if fitz is not None:
    try:
        fitz.TOOLS.mupdf_display_errors(False)
    except Exception:
        pass

try:
    from PIL import Image
except Exception:
    Image = None

FIG_CAP_RE = re.compile(
    r"^\s*((?:Extended\s+Data\s+|Supplementary\s+)?Fig(?:ure)?\.?\s*[A-Za-z]?\d+[A-Za-z]?)\s*(?:([:.\-–—|｜│])\s*(.+)|\s+([A-Z][^\n]{6,}))",
    re.DOTALL | re.IGNORECASE,
)
TAB_CAP_RE = re.compile(
    r"^\s*((?:Extended\s+Data\s+|Supplementary\s+)?Table\s*[A-Za-z]?\d+[A-Za-z]?)\s*(?:([:.\-–—|｜│])\s*(.+)|\s+([A-Z][^\n]{6,}))",
    re.DOTALL | re.IGNORECASE,
)
# Domain-agnostic visual-form caption cues (advisory hint only; Agent determines final visual_type)
_SCHEMATIC_CUES = re.compile(
    r"\b(schematic|diagram|overview|workflow|pipeline|architecture|framework|illustration|flowchart|conceptual|photograph|photo)\b|"
    r"(示意图|结构图|流程图|架构图|机理示意|概念图|实物图|照片)",
    re.IGNORECASE,
)
_EXPLICIT_SCHEMATIC_CUES = re.compile(
    r"\b(schematic|diagram|workflow|pipeline|architecture|illustration|flowchart|conceptual)\b|"
    r"(示意图|结构图|流程图|架构图|概念图)",
    re.IGNORECASE,
)
_QUANT_PLOT_CUES = re.compile(
    r"\b(plot|curve|graph|chart|histogram|scatter|spectra|spectrum|vs\.?|versus|correlation|distribution|comparison|benchmark|ablation|measured|experimental\s+(?:data|results?|plot|curve|measurements?))\b|"
    r"(实验数据|曲线|光谱|分布|对比图|柱状图|折线图|散点图|消融)",
    re.IGNORECASE,
)
_ERRATUM_CUES = re.compile(
    r"\b(author\s+correction|publisher\s+correction|erratum|corrigendum|retraction\s+note|correction\s+to:)\b|(作者更正|更正声明|勘误)",
    re.IGNORECASE,
)
_FRONTMATTER_NOISE_RE = re.compile(
    r"(@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|correspond|department\s+of|university|institute\s+of|received:|accepted:|published\s+online|doi\.org)",
    re.IGNORECASE,
)


def _is_companion_pdf_name(fname: str) -> tuple[bool, bool]:
    """Return (is_si_name, is_erratum_name) using token-bounded stem & CJK cues."""
    low = Path(fname).name.lower()
    stem = Path(fname).stem.lower()
    is_err = bool(
        _ERRATUM_CUES.search(low)
        or re.search(r"(?:^|[_\-.\s])(?:errat\w*|corrigend\w*|correct\w*|retract\w*)(?:$|[_\-.\s\d])", stem)
    )
    is_si = (not is_err) and bool(
        stem in ("si", "supplement", "supplementary", "supporting", "appendix")
        or re.search(
            r"(?:^|[_\-.\s])(?:si|supp|supplement\w*|supporting|appendix|extended[_\-\s]?data)(?:$|[_\-.\s\d])",
            stem,
        )
        or any(t in low for t in ("补充", "附图", "附表", "附件"))
    )
    return is_si, is_err


def _classify_visual_type(caption: str) -> str:
    """Cautiously classify extracted figure into schematic_or_diagram, experimental_or_quantitative_plot, mixed_multi_panel, or unverified_visual."""
    cap = (caption or "").strip()
    if not cap:
        return "unverified_visual"
    has_schem = bool(_SCHEMATIC_CUES.search(cap))
    has_explicit_schem = bool(_EXPLICIT_SCHEMATIC_CUES.search(cap))
    has_quant = bool(_QUANT_PLOT_CUES.search(cap))
    if (has_explicit_schem or has_schem) and not has_quant:
        return "schematic_or_diagram"
    if has_schem and has_quant:
        if re.search(r"(?:\([a-g]\)|\b[a-g]\s*[,;:]|[;|]\s*[a-g]\b)", cap, re.IGNORECASE):
            return "mixed_multi_panel"
        if re.match(r"^(?:Extended\s+Data\s+|Supplementary\s+)?Fig(?:ure)?\.?\s*\S+\s*[:.|｜\-–—]?\s*(?:Schematic|Diagram|Overview|Workflow|Architecture)\b", cap, re.IGNORECASE):
            return "schematic_or_diagram"
        return "mixed_multi_panel"
    if has_quant:
        return "experimental_or_quantitative_plot"
    return "unverified_visual"
PROSE_VERB_START_RE = re.compile(
    r"^(?:shows?|depicts?|illustrates?|presents?|compares?|summarizes?|lists?|gives?|displays?|demonstrates?|confirms?|reveals?|indicates?|suggests?|is|are|was|were|has|have|can|also)\b",
    re.IGNORECASE,
)
QUANT_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|±|\+/-|×|fold|nm|µm|um|mm|cm|ms|min|hr|hrs|hours?|days?|K\b|°C|eV|kJ|mA|mV|V\b|Hz|M\b|mM|mol)|"
    r"\b(?:R2|R²|p\s*[<≤=]\s*0\.\d+|CI\b|SD\b|SEM\b))",
    re.IGNORECASE,
)


def _clean_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _png_or_img_size(img_path: Path) -> tuple[int, int]:
    if Image is not None:
        try:
            with Image.open(img_path) as im:
                return (int(im.width), int(im.height))
        except Exception:
            pass
    try:
        from deck import image_size
        _, w, h = image_size(img_path.read_bytes(), hint=img_path.name)
        return (int(w), int(h))
    except Exception:
        return (0, 0)


def _is_light_bg_png(png_path: Path) -> bool:
    if Image is None:
        return True
    try:
        with Image.open(png_path) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            pts = [(2, 2), (max(0, w - 3), 2), (2, max(0, h - 3)), (max(0, w - 3), max(0, h - 3))]
            lums = []
            for x, y in pts:
                r, g, b = rgb.getpixel((x, y))
                lums.append(0.2126 * r + 0.7152 * g + 0.0722 * b)
            return (sum(lums) / len(lums)) >= 175.0
    except Exception:
        return True


def _trim_white_margin(png_path: Path, pad_px: int = 12) -> tuple[int, int, float]:
    """Trim uniform white borders cleanly without touching figure content; return (w, h, ink_ratio)."""
    if Image is None:
        return (0, 0, 0.0)
    with Image.open(png_path) as im:
        rgb = im.convert("RGB")
        gray = rgb.convert("L")
        w, h = gray.size
        pix = gray.load()
        min_x, min_y, max_x, max_y = w, h, -1, -1
        ink = 0
        # Stride 2 for speed on large 300-DPI renders, exact on borders
        for y in range(h):
            row_hit = False
            for x in range(w):
                if pix[x, y] < 242:
                    ink += 1
                    row_hit = True
                    if x < min_x:
                        min_x = x
                    if x > max_x:
                        max_x = x
            if row_hit:
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
        if max_x < min_x or max_y < min_y:
            return (w, h, 0.0)
        x0 = max(0, min_x - pad_px)
        y0 = max(0, min_y - pad_px)
        x1 = min(w, max_x + pad_px + 1)
        y1 = min(h, max_y + pad_px + 1)
        cropped = rgb.crop((x0, y0, x1, y1))
        cropped.save(png_path, format="PNG", optimize=True)
        cw, ch = cropped.size
        ink_ratio = ink / max(1, cw * ch)
        return (cw, ch, round(ink_ratio, 4))


def _match_caption(text: str, kind: str = "fig") -> tuple[str, str] | None:
    s = _clean_ws(text)
    if len(s) < 12:
        return None
    rx = FIG_CAP_RE if kind == "fig" else TAB_CAP_RE
    m = rx.match(s)
    if not m:
        return None
    label = _clean_ws(m.group(1))
    sep = m.group(2)
    rest = _clean_ws(m.group(3) or m.group(4) or "")
    if not sep and PROSE_VERB_START_RE.match(rest):
        return None
    # Reject running prose that merely starts with "Fig. 3 shows..." even with period if tiny
    if PROSE_VERB_START_RE.match(rest) and len(s) < 60:
        return None
    return (label, s)


def _is_prose_block(b: tuple, page_w: float, page_h: float) -> bool:
    """Heuristic: identify multi-line narrative prose paragraphs vs short figure labels/ticks."""
    x0, y0, x1, y1, txt = b[0], b[1], b[2], b[3], _clean_ws(b[4])
    if not txt:
        return False
    bw = x1 - x0
    bh = y1 - y0
    words = txt.split()
    # Long narrative paragraph in a column
    if len(txt) >= 180 and len(words) >= 28 and bh >= 32:
        return True
    if len(txt) >= 110 and len(words) >= 18 and bw >= 0.34 * page_w and bh >= 24:
        return True
    return False


def _merge_caption_blocks(raw_blocks: list[tuple], page_w: float) -> list[dict[str, Any]]:
    """Find figure captions on a page and merge immediately-following continuation blocks."""
    text_blocks = [b for b in raw_blocks if len(b) >= 5 and isinstance(b[4], str) and _clean_ws(b[4])]
    text_blocks.sort(key=lambda b: (round(b[1], 1), round(b[0], 1)))
    caps: list[dict[str, Any]] = []
    used: set[int] = set()
    for idx, b in enumerate(text_blocks):
        if idx in used:
            continue
        m = _match_caption(b[4], kind="fig")
        if not m:
            continue
        label, full_txt = m
        x0, y0, x1, y1 = float(b[0]), float(b[1]), float(b[2]), float(b[3])
        used.add(idx)
        # Merge vertically contiguous caption continuation blocks with matching x span
        for j in range(idx + 1, len(text_blocks)):
            if j in used:
                continue
            nb = text_blocks[j]
            if _match_caption(nb[4], kind="fig") or _match_caption(nb[4], kind="tab"):
                break
            gap = nb[1] - y1
            if -2 <= gap <= 12 and abs(nb[0] - x0) <= 18 and abs(nb[2] - x1) <= 35:
                ntxt = _clean_ws(nb[4])
                if ntxt and len(ntxt) < 900:
                    full_txt = f"{full_txt} {ntxt}"
                    x0, x1, y1 = min(x0, nb[0]), max(x1, nb[2]), max(y1, nb[3])
                    used.add(j)
        caps.append({
            "label": label,
            "caption": full_txt,
            "rect": [x0, y0, x1, y1],
            "is_full_width": (x1 - x0) > 0.56 * page_w,
        })
    return caps


def _tight_text_blocks(page: Any) -> list[tuple]:
    """Build text blocks whose bboxes tightly hug non-whitespace lines (avoids blank leading lines clipping axis labels)."""
    try:
        pdict = page.get_text("dict")
    except Exception:
        return page.get_text("blocks")
    tight: list[tuple] = []
    for b_idx, blk in enumerate(pdict.get("blocks") or []):
        if blk.get("type") != 0:
            continue
        lines = blk.get("lines") or []
        nonempty = []
        txt_parts = []
        for ln in lines:
            lt = "".join(str(sp.get("text") or "") for sp in (ln.get("spans") or []))
            if lt.strip():
                lb = ln.get("bbox")
                if lb and len(lb) == 4:
                    nonempty.append(lb)
                txt_parts.append(lt)
        if not nonempty:
            continue
        x0 = min(float(lb[0]) for lb in nonempty)
        y0 = min(float(lb[1]) for lb in nonempty)
        x1 = max(float(lb[2]) for lb in nonempty)
        y1 = max(float(lb[3]) for lb in nonempty)
        tight.append((x0, y0, x1, y1, "\n".join(txt_parts), b_idx, 0))
    return tight


def _extract_pdf_figures(doc: Any, assets_dir: Path, pdf_name: str) -> list[dict[str, Any]]:
    """Caption-anchored vector+raster 300-DPI figure extractor (strictly caption-excluded)."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[dict[str, Any]] = []
    seen_labels: set[str] = set()

    for page_idx in range(doc.page_count):
        page = doc[page_idx]
        pw, ph = float(page.rect.width), float(page.rect.height)
        raw_blocks = _tight_text_blocks(page)
        caps = _merge_caption_blocks(raw_blocks, pw)
        if not caps:
            continue

        # Collect all raster image rects and significant vector drawing rects on this page
        img_rects: list[tuple[float, float, float, float]] = []
        for im in page.get_images(full=True):
            xref = im[0]
            try:
                for r in page.get_image_rects(xref):
                    ar_im = r.width / max(1.0, r.height)
                    if (
                        r.width >= 24 and r.height >= 24
                        and 0.08 <= ar_im <= 14.0
                        and not (r.width > 0.96 * pw and r.height > 0.92 * ph)
                    ):
                        img_rects.append((float(r.x0), float(r.y0), float(r.x1), float(r.y1)))
            except Exception:
                pass

        draw_rects: list[tuple[float, float, float, float]] = []
        header_rule_y = 0.0
        try:
            for dr in page.get_drawings():
                r = dr.get("rect")
                if r is None:
                    continue
                if r.width > 0.95 * pw and r.height > 0.90 * ph:
                    continue
                if r.width < 1.0 and r.height < 1.0:
                    continue
        # Ignore thin full-width running-header rules (y1 <= 65pt) and full-height column separator hairlines purely by geometry
                if r.height <= 3.0 and r.width >= 0.60 * pw and r.y1 <= 65.0:
                    header_rule_y = max(header_rule_y, float(r.y1))
                    continue
                if (r.width <= 3.0 and r.height >= 120.0) or (r.height <= 3.0 and r.width >= 0.60 * pw):
                    continue
                # Ignore running page header/footer hairlines
                if r.y1 < 32 or r.y0 > ph - 32:
                    continue
                draw_rects.append((float(r.x0), float(r.y0), float(r.x1), float(r.y1)))
        except Exception:
            pass

        page_y_ceil = max(34.0, header_rule_y + 2.5) if header_rule_y > 0.0 else 34.0
        if header_rule_y > 0.0:
            draw_rects = [r for r in draw_rects if r[3] > page_y_ceil]

        prose_blocks = [b for b in raw_blocks if len(b) >= 5 and isinstance(b[4], str) and _is_prose_block(b, pw, ph)]
        short_text_blocks = [
            b for b in raw_blocks
            if len(b) >= 5 and isinstance(b[4], str) and _clean_ws(b[4])
            and not _is_prose_block(b, pw, ph)
            and not _match_caption(b[4], "fig")
            and not _match_caption(b[4], "tab")
            and b[1] >= max(32.0, page_y_ceil) and b[3] <= ph - 30
            and not (header_rule_y > 0.0 and b[3] <= header_rule_y + 1.5)
        ]

        # Sort captions top-to-bottom
        caps.sort(key=lambda c: c["rect"][1])
        for c_idx, cap in enumerate(caps):
            cx0, cy0, cx1, cy1 = cap["rect"]
            norm_lbl = re.sub(r"\s+", "", cap["label"]).lower()
            if norm_lbl in seen_labels:
                continue

            def _collect_visuals(rx0: float, ry0: float, rx1: float, ry1: float) -> list[tuple[float, float, float, float]]:
                hits = []
                for r in img_rects + draw_rects:
                    if r[3] <= ry0 or r[1] >= ry1 or r[2] <= rx0 or r[0] >= rx1:
                        continue
                    ix0, iy0, ix1, iy1 = max(rx0, r[0]), max(ry0, r[1]), min(rx1, r[2]), min(ry1, r[3])
                    if (ix1 - ix0) >= 1.5 or (iy1 - iy0) >= 1.5:
                        hits.append((ix0, iy0, ix1, iy1))
                return hits

            # Handle Science full-block figure+caption merge (e.g. Fig. 1 where L-shaped caption wraps a large raster figure)
            if (cy1 - cy0) > 200.0 and (cx1 - cx0) > 0.56 * pw:
                fx0, fy0, fx1, fy1 = max(20.0, cx0 - 8.0), max(page_y_ceil, cy0 - 8.0), min(pw - 20.0, cx1 + 8.0), min(ph - 34.0, cy1 + 8.0)
                block_imgs = [
                    r for r in img_rects
                    if r[0] >= fx0 - 8 and r[2] <= fx1 + 8 and r[1] >= fy0 - 8 and r[3] <= fy1 + 8
                    and (r[2] - r[0]) * (r[3] - r[1]) >= 25000.0
                ]
                if block_imgs:
                    # Snap directly to the real embedded figure raster(s), cleanly excluding any L-shaped caption text!
                    sx0 = min(r[0] for r in block_imgs)
                    y_ceil = min(r[1] for r in block_imgs)
                    sx1 = max(r[2] for r in block_imgs)
                    y_floor = max(r[3] for r in block_imgs)
                    vis_hits = block_imgs
                    mode = "embedded_figure_raster_snap"
                else:
                    vis_hits = _collect_visuals(fx0, fy0, fx1, fy1)
                    if not vis_hits:
                        continue
                    sx0, y_ceil, sx1, y_floor = fx0, fy0, fx1, fy1
                    mode = "embedded_figure_block"
            else:
                if cap["is_full_width"]:
                    sx0, sx1 = max(20.0, cx0 - 12.0), min(pw - 20.0, cx1 + 12.0)
                else:
                    sx0, sx1 = max(20.0, cx0 - 16.0), min(pw - 20.0, cx1 + 16.0)

                y_ceil = page_y_ceil
                for prev_c in caps[:c_idx]:
                    px0, py0, px1, py1 = prev_c["rect"]
                    if min(sx1, px1) - max(sx0, px0) > 40.0 and py1 < cy0:
                        y_ceil = max(y_ceil, py1 + 4.0)
                for pb in prose_blocks:
                    pb_x0, pb_y0, pb_x1, pb_y1 = pb[0], pb[1], pb[2], pb[3]
                    if min(sx1, pb_x1) - max(sx0, pb_x0) > 45.0 and pb_y1 <= cy0 - 18.0:
                        has_vis_below = any(
                            r[1] >= pb_y1 - 4 and r[3] <= cy0 + 2 and (min(sx1, r[2]) - max(sx0, r[0]) > 15)
                            for r in (img_rects + draw_rects)
                        )
                        if has_vis_below:
                            y_ceil = max(y_ceil, pb_y1 + 4.0)

                y_floor = cy0 - 3.0  # STRICTLY ABOVE CAPTION!

                # Science/Nature wide top-banner figure with a narrow single-column caption underneath:
                # if no prose blocks live in the horizontal band [y_ceil, y_floor] across full page width,
                # expand sx0..sx1 to full width so multi-panel wide figures (e.g. Fig. 2A-D) are never clipped!
                if not cap["is_full_width"]:
                    band_prose = [
                        pb for pb in prose_blocks
                        if min(y_floor, pb[3]) - max(y_ceil, pb[1]) > 22.0
                    ]
                    if not band_prose:
                        full_hits = _collect_visuals(20.0, y_ceil, pw - 20.0, y_floor)
                        if full_hits:
                            sx0, sx1 = 20.0, pw - 20.0

                vis_hits = _collect_visuals(sx0, y_ceil, sx1, y_floor)
                mode = "above_caption"

                # Fallback for Science-style side-caption figures
                if not vis_hits and not cap["is_full_width"]:
                    if cx0 > pw * 0.48:
                        bx0, bx1 = 24.0, cx0 - 8.0
                    else:
                        bx0, bx1 = cx1 + 8.0, pw - 24.0
                    by0 = max(page_y_ceil, cy0 - 140.0)
                    by1 = min(ph - 34.0, cy1 + 140.0)
                    side_hits = _collect_visuals(bx0, by0, bx1, by1)
                    if side_hits:
                        vis_hits = side_hits
                        sx0, sx1, y_ceil, y_floor = bx0, bx1, by0, by1
                        mode = "beside_caption"

            if not vis_hits:
                continue

            # Clamp horizontal corridor away from adjacent prose columns (prevents 3-col Science prose bleed!)
            if not cap["is_full_width"]:
                for pb in prose_blocks:
                    pb_x0, pb_y0, pb_x1, pb_y1 = pb[0], pb[1], pb[2], pb[3]
                    if min(y_floor, pb_y1) - max(y_ceil, pb_y0) > 24.0:
                        if pb_x0 > (sx0 + sx1) / 2.0 and pb_x0 < sx1:
                            sx1 = min(sx1, pb_x0 - 6.0)
                        elif pb_x1 < (sx0 + sx1) / 2.0 and pb_x1 > sx0:
                            sx0 = max(sx0, pb_x1 + 6.0)
                vis_hits = [r for r in vis_hits if r[0] < sx1 and r[2] > sx0]
                if not vis_hits:
                    continue

            ux0 = max(sx0, min(r[0] for r in vis_hits))
            uy0 = max(y_ceil, min(r[1] for r in vis_hits))
            ux1 = min(sx1, max(r[2] for r in vis_hits))
            uy1 = min(y_floor, max(r[3] for r in vis_hits))

            # Expand to include adjacent figure-internal axis/panel labels (never caption or prose!)
            for sb in short_text_blocks:
                bx0, by0, bx1, by1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
                if by0 < y_ceil - 2 or by1 > y_floor:
                    continue
                if bx0 < sx0 - 14 or bx1 > sx1 + 14:
                    continue
                # Must be close to the graphic bounding box
                if (bx0 <= ux1 + 38 and bx1 >= ux0 - 38 and by0 <= uy1 + 28 and by1 >= uy0 - 28):
                    ux0 = min(ux0, bx0)
                    uy0 = min(uy0, by0)
                    ux1 = max(ux1, bx1)
                    uy1 = max(uy1, by1)

            clip_x0 = max(sx0 - 4.0, ux0 - 8.0)
            clip_y0 = max(y_ceil, uy0 - 8.0)
            clip_x1 = min(sx1 + 4.0, ux1 + 8.0)
            clip_y1 = min(y_floor, uy1 + 8.0)
            if (clip_x1 - clip_x0) < 60 or (clip_y1 - clip_y0) < 45:
                continue

            fig_num = re.search(r"[A-Za-z]?\d+[A-Za-z]?", cap["label"].split()[-1])
            low_lbl = cap["label"].lower()
            pref_id = "ed_fig_" if "extended" in low_lbl else ("supp_fig_" if "supp" in low_lbl else "fig_")
            num_tok = fig_num.group(0) if fig_num else str(len(extracted) + 1)
            fig_id = f"{pref_id}{num_tok.zfill(2) if num_tok.isdigit() else num_tok.lower()}"
            out_png = assets_dir / f"{fig_id}.png"
            pix = page.get_pixmap(clip=fitz.Rect(clip_x0, clip_y0, clip_x1, clip_y1), dpi=300, alpha=False)
            pix.save(str(out_png))
            w_px, h_px, ink = _trim_white_margin(out_png, pad_px=12)
            if w_px < 150 or h_px < 90 or ink < 0.006:
                out_png.unlink(missing_ok=True)
                continue

            seen_labels.add(norm_lbl)
            vtype = _classify_visual_type(cap["caption"])
            extracted.append({
                "id": fig_id,
                "label": cap["label"],
                "auto_visual_type": vtype,
                "file": str(out_png.resolve()),
                "rel_file": f"assets/{out_png.name}",
                "page": page_idx + 1,
                "bbox": [round(clip_x0, 1), round(clip_y0, 1), round(clip_x1, 1), round(clip_y1, 1)],
                "width_px": w_px,
                "height_px": h_px,
                "aspect_ratio": round(w_px / max(1, h_px), 3),
                "ink_ratio": ink,
                "is_light_bg": _is_light_bg_png(out_png),
                "extract_mode": mode,
                "source": f"{pdf_name} p.{page_idx + 1} ({cap['label']})",
                "caption": cap["caption"][:420],
            })
    return extracted


def _bbox_overlap_ratio(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / min(area_a, area_b)


def _extract_y_aligned_rows(page: Any, tb: Any, drop_sparse_cols: bool = False) -> list[list[str]]:
    """Extract 1-to-1 physically y-aligned rows inside tb.bbox so multi-line cells NEVER shift rows."""
    x0, y0, x1, y1 = [float(v) for v in tb.bbox]
    col_xs = sorted(
        {round(float(c[0]), 1) for c in (tb.cells or []) if c}
        | {round(float(c[2]), 1) for c in (tb.cells or []) if c}
    )
    bounds: list[float] = []
    for cx in col_xs:
        if not bounds or cx - bounds[-1] > 6.0:
            bounds.append(cx)
    if len(bounds) < 2:
        bounds = [x0, x1]
    ncols = len(bounds) - 1
    items: list[tuple[float, int, float, str]] = []
    for blk in page.get_text("dict", clip=fitz.Rect(x0 - 2.0, y0 - 2.0, x1 + 2.0, y1 + 2.0)).get("blocks", []):
        for ln in blk.get("lines", []):
            ltxt = _clean_ws("".join(sp.get("text", "") for sp in ln.get("spans", [])))
            if not ltxt:
                continue
            lx0, ly0, lx1, ly1 = [float(v) for v in ln["bbox"]]
            ym = 0.5 * (ly0 + ly1)
            ci = ncols - 1
            for i in range(ncols):
                if bounds[i] - 3.0 <= lx0 + 2.0 <= bounds[i + 1] + 3.0:
                    ci = i
                    break
            items.append((ym, ci, lx0, ltxt))
    items.sort(key=lambda t: (t[0], t[2]))
    grouped: list[list[Any]] = []
    for ym, ci, lx0, ltxt in items:
        if grouped and abs(ym - grouped[-1][0]) <= 4.0:
            grouped[-1][1][ci] = (grouped[-1][1][ci] + " " + ltxt).strip()
        else:
            row = [""] * ncols
            row[ci] = ltxt
            grouped.append([ym, row])
    if not grouped:
        return []
    min_hits = max(1, int(len(grouped) * 0.15)) if drop_sparse_cols else 1
    keep_c = [c for c in range(ncols) if sum(1 for r in grouped if r[1][c]) >= min_hits]
    if not keep_c:
        keep_c = [c for c in range(ncols) if any(r[1][c] for r in grouped)]
    rows_out = [[r[1][c] for c in keep_c] for r in grouped if any(r[1][c] for c in keep_c)]
    # Drop pure dotted/dashed horizontal separator rows from journal tables
    return [r for r in rows_out if not all(re.fullmatch(r"[.\-_=…·\s]*", c) for c in r)]


def _extract_pdf_tables(doc: Any, pdf_name: str, figures: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Extract genuine tables with physical y-row alignment, excluding figure-internal tables (e.g. forest plots)."""
    tables: list[dict[str, Any]] = []
    figs_by_page: dict[int, list[dict[str, Any]]] = {}
    for fg in (figures or []):
        figs_by_page.setdefault(int(fg.get("page") or 0), []).append(fg)

    for page_idx in range(doc.page_count):
        page = doc[page_idx]
        raw_blocks = page.get_text("blocks")
        tab_caps = []
        for b in raw_blocks:
            if len(b) >= 5 and isinstance(b[4], str):
                m = _match_caption(b[4], kind="tab")
                if m:
                    tab_caps.append({"label": m[0], "caption": m[1], "rect": list(b[:4])})
        page_figs = figs_by_page.get(page_idx + 1, [])
        if not tab_caps and not page_figs:
            continue
        try:
            tf = page.find_tables()
            found = list(tf.tables) if tf else []
        except Exception:
            found = []
        for tb in found:
            tb_box = [float(v) for v in tb.bbox]
            # If this detected grid overlaps an already-extracted Figure (e.g. Forest Plot),
            # attach its clean y-aligned data rows to that Figure and NEVER mislabel it as a Table!
            hit_fig = None
            for fg in page_figs:
                fbox = fg.get("bbox")
                if fbox and _bbox_overlap_ratio(tb_box, fbox) > 0.35:
                    hit_fig = fg
                    break
            if hit_fig is not None:
                fig_rows = _extract_y_aligned_rows(page, tb, drop_sparse_cols=True)
                if len(fig_rows) >= 3 and len(fig_rows[0]) >= 2:
                    hit_fig["embedded_rows"] = fig_rows[:28]
                continue
            if not tab_caps:
                continue
            clean_rows = _extract_y_aligned_rows(page, tb, drop_sparse_cols=False)
            if len(clean_rows) < 2 or len(clean_rows[0]) < 2:
                continue
            # Reject 2-column prose paragraphs or journal page-1 author/title mastheads pretending to be a table
            non_empty_cells = [c for r in clean_rows for c in r if c]
            avg_cell_len = sum(len(c) for c in non_empty_cells) / max(1, len(non_empty_cells))
            if avg_cell_len > 95:
                continue
            joined_head = " ".join(non_empty_cells[:8])
            if page_idx == 0 and (
                _FRONTMATTER_NOISE_RE.search(joined_head)
                or (tb_box[1] < float(page.rect.height) * 0.28 and not any(c["rect"][3] <= tb_box[1] + 25.0 for c in tab_caps))
            ):
                continue
            # Also reject 2-column grids where neither column has numeric/unit tokens (prose columns split by whitespace)
            if len(clean_rows[0]) == 2 and not any(re.search(r"\d", c) for c in non_empty_cells[2:]) and avg_cell_len > 36:
                continue
            # Bind to spatially closest Table caption (preferring caption above table top)
            cap_info = min(
                tab_caps,
                key=lambda c: (0 if c["rect"][3] <= tb_box[1] + 25.0 else 1, abs(tb_box[1] - c["rect"][3])),
            )
            tables.append({
                "id": f"table_{len(tables) + 1:02d}",
                "label": cap_info["label"],
                "page": page_idx + 1,
                "rows": clean_rows,
                "row_count": len(clean_rows),
                "col_count": len(clean_rows[0]),
                "source": f"{pdf_name} p.{page_idx + 1} ({cap_info['label']})",
                "caption": cap_info["caption"][:300],
            })
    return tables


def _png_wh_stdlib(path: Path) -> tuple[int, int]:
    """Read PNG width/height from IHDR header without Pillow."""
    try:
        raw = path.read_bytes()
        if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
            return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
    except Exception:
        pass
    return 0, 0


def _extract_pdf_figures_poppler(pdf_path: Path, pages_text: list[str], assets_dir: Path, pdf_name: str) -> list[dict[str, Any]]:
    """Pure-Linux Poppler (pdftohtml + pdfinfo + pdftoppm) caption-excluded figure auto-cropper when PyMuPDF is absent."""
    if not (shutil.which("pdftoppm") and shutil.which("pdftohtml")):
        return []
    try:
        xml_out = subprocess.check_output(
            ["pdftohtml", "-xml", "-i", "-stdout", str(pdf_path)],
            text=True, encoding="utf-8", errors="replace", stderr=subprocess.DEVNULL, timeout=45,
        )
        xml_out = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml_out)
        root = ET.fromstring(xml_out)
    except Exception:
        return []

    default_w_pts, default_h_pts = 612.0, 792.0
    if shutil.which("pdfinfo"):
        try:
            pi_out = subprocess.check_output(["pdfinfo", str(pdf_path)], text=True, encoding="utf-8", errors="replace", stderr=subprocess.DEVNULL, timeout=20)
            pm = re.search(r"Page size:\s+([0-9.]+)\s+x\s+([0-9.]+)\s+pts", pi_out)
            if pm:
                default_w_pts, default_h_pts = float(pm.group(1)), float(pm.group(2))
        except Exception:
            pass

    assets_dir.mkdir(parents=True, exist_ok=True)
    figures: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    dpi = 220

    for pg_el in root.findall("page"):
        try:
            pg_num = int(pg_el.get("number", "0"))
            hw = float(pg_el.get("width", "0"))
            hh = float(pg_el.get("height", "0"))
        except ValueError:
            continue
        if pg_num < 1 or hw <= 0 or hh <= 0:
            continue

        raw_nodes = []
        for t_el in pg_el.findall("text"):
            txt = _clean_ws("".join(t_el.itertext()))
            if not txt:
                continue
            try:
                l = float(t_el.get("left", "0"))
                t = float(t_el.get("top", "0"))
                w = float(t_el.get("width", "0"))
                h = float(t_el.get("height", "0"))
            except ValueError:
                continue
            raw_nodes.append((t, l, l + w, t + h, txt))
        raw_nodes.sort(key=lambda x: (round(x[0] / 4.0), x[1]))

        lines: list[dict[str, Any]] = []
        max_same_line_gap = max(14.0, hw * 0.028)
        for t, l, r, b, txt in raw_nodes:
            if lines and abs(lines[-1]["top"] - t) <= 4.5 and -6.0 <= (l - lines[-1]["right"]) <= max_same_line_gap:
                lines[-1]["right"] = max(lines[-1]["right"], r)
                lines[-1]["bottom"] = max(lines[-1]["bottom"], b)
                lines[-1]["text"] += " " + txt
            else:
                lines.append({"left": l, "top": t, "right": r, "bottom": b, "text": txt})

        cap_hits = []
        for li, ln in enumerate(lines):
            m = FIG_CAP_RE.match(ln["text"])
            if not m:
                continue
            lbl = _clean_ws(m.group(1))
            lbl_key = re.sub(r"\s+", " ", lbl).lower().replace("figure", "fig.")
            if lbl_key in seen_labels:
                continue
            cap_text = ln["text"]
            cap_l, cap_r, cap_b = ln["left"], ln["right"], ln["bottom"]
            # Gather continuation lines in the same column right below caption (handles two-column interleaving!)
            for nxt in lines[li + 1: li + 14]:
                if nxt["top"] - cap_b > 16.0:
                    if nxt["top"] - cap_b > 32.0:
                        break
                    continue
                if abs(nxt["left"] - ln["left"]) <= hw * 0.08 and not FIG_CAP_RE.match(nxt["text"]):
                    cap_text += " " + nxt["text"]
                    cap_l = min(cap_l, nxt["left"])
                    cap_r = max(cap_r, nxt["right"])
                    cap_b = max(cap_b, nxt["bottom"])
            cap_hits.append((lbl, lbl_key, _clean_ws(cap_text), cap_l, ln["top"], cap_r, cap_b))

        if not cap_hits:
            continue

        prose_lines = [
            ln for ln in lines
            if (ln["right"] - ln["left"]) >= hw * 0.30 and len(ln["text"]) >= 36 and not FIG_CAP_RE.match(ln["text"])
        ]

        pw_pts, ph_pts = default_w_pts, default_h_pts
        if shutil.which("pdfinfo"):
            try:
                pi_p = subprocess.check_output(["pdfinfo", "-f", str(pg_num), "-l", str(pg_num), str(pdf_path)], text=True, encoding="utf-8", errors="replace", stderr=subprocess.DEVNULL, timeout=15)
                pm2 = re.search(r"Page\s+\d+\s+size:\s+([0-9.]+)\s+x\s+([0-9.]+)\s+pts", pi_p)
                if pm2:
                    pw_pts, ph_pts = float(pm2.group(1)), float(pm2.group(2))
            except Exception:
                pass

        for lbl, lbl_key, cap_txt, cl, ct_y, cr, cb_y in cap_hits:
            if len(figures) >= 12:
                break
            seen_labels.add(lbl_key)
            cap_w = cr - cl
            if cap_w > hw * 0.52:
                x0_h, x1_h = hw * 0.04, hw * 0.96
            elif cl < hw * 0.45 and cr < hw * 0.56:
                x0_h, x1_h = hw * 0.03, hw * 0.51
            elif cl >= hw * 0.45:
                x0_h, x1_h = hw * 0.49, hw * 0.97
            else:
                x0_h, x1_h = hw * 0.04, hw * 0.96

            same_col_prose = [
                ln for ln in prose_lines
                if not (ln["right"] < x0_h + 10 or ln["left"] > x1_h - 10)
            ]
            above_prose_bottoms = [ln["bottom"] for ln in same_col_prose if ln["bottom"] < ct_y - 25.0]
            top_h = (max(above_prose_bottoms) + 6.0) if above_prose_bottoms else (hh * 0.05)
            bot_h = ct_y - 4.0
            if (bot_h - top_h) < hh * 0.13:
                below_prose_tops = [ln["top"] for ln in same_col_prose if ln["top"] > cb_y + 25.0]
                top_h2 = cb_y + 4.0
                bot_h2 = (min(below_prose_tops) - 6.0) if below_prose_tops else (hh * 0.94)
                if (bot_h2 - top_h2) > (bot_h - top_h) and (bot_h2 - top_h2) >= hh * 0.13:
                    top_h, bot_h = top_h2, bot_h2
                else:
                    continue

            nx0, ny0 = max(0.0, x0_h / hw), max(0.0, top_h / hh)
            nx1, ny1 = min(1.0, x1_h / hw), min(1.0, bot_h / hh)
            if nx1 - nx0 < 0.15 or ny1 - ny0 < 0.12:
                continue

            full_w_px = pw_pts * dpi / 72.0
            full_h_px = ph_pts * dpi / 72.0
            rx = max(0, int(nx0 * full_w_px))
            ry = max(0, int(ny0 * full_h_px))
            rw = max(1, min(int((nx1 - nx0) * full_w_px), int(full_w_px) - rx))
            rh = max(1, min(int((ny1 - ny0) * full_h_px), int(full_h_px) - ry))

            fig_idx = len(figures) + 1
            fig_id = f"fig_{fig_idx:02d}"
            out_base = assets_dir / fig_id
            out_png = out_base.with_suffix(".png")
            try:
                p_res = subprocess.run(
                    ["pdftoppm", "-f", str(pg_num), "-l", str(pg_num), "-singlefile", "-r", str(dpi),
                     "-x", str(rx), "-y", str(ry), "-W", str(rw), "-H", str(rh), "-png", str(pdf_path), str(out_base)],
                    capture_output=True, timeout=40, check=False,
                )
                if p_res.returncode != 0 or not out_png.is_file() or out_png.stat().st_size < 1500:
                    continue
                is_light_bg = True
                if Image is not None:
                    try:
                        with Image.open(out_png) as im_raw:
                            im_rgb = im_raw.convert("RGB")
                            from PIL import ImageChops
                            bg_im = Image.new("RGB", im_rgb.size, (255, 255, 255))
                            diff = ImageChops.difference(im_rgb, bg_im).convert("L")
                            bbox = diff.point(lambda v: 255 if v > 14 else 0).getbbox()
                            if bbox:
                                pad = 10
                                b2 = (max(0, bbox[0] - pad), max(0, bbox[1] - pad), min(im_rgb.width, bbox[2] + pad), min(im_rgb.height, bbox[3] + pad))
                                im_rgb = im_rgb.crop(b2)
                                im_rgb.save(out_png)
                            w_px, h_px = im_rgb.size
                            c_px = [im_rgb.getpixel((0, 0)), im_rgb.getpixel((w_px - 1, 0)), im_rgb.getpixel((0, h_px - 1)), im_rgb.getpixel((w_px - 1, h_px - 1))]
                            avg_lum = sum((0.299 * r + 0.587 * g + 0.114 * b) for r, g, b in c_px) / 4.0
                            is_light_bg = avg_lum >= 128.0
                    except Exception:
                        w_px, h_px = _png_wh_stdlib(out_png)
                else:
                    w_px, h_px = _png_wh_stdlib(out_png)
                if w_px < 140 or h_px < 80:
                    out_png.unlink(missing_ok=True)
                    continue
                figures.append({
                    "id": fig_id,
                    "label": lbl,
                    "page": pg_num,
                    "caption": cap_txt[:360],
                    "source": f"{pdf_name} p.{pg_num} ({lbl})",
                    "file": str(out_png.resolve()),
                    "width_px": w_px,
                    "height_px": h_px,
                    "aspect_ratio": round(w_px / max(1, h_px), 2),
                    "is_light_bg": is_light_bg,
                    "auto_visual_type": _classify_visual_type(cap_txt),
                    "extractor": "poppler_fallback",
                })
            except Exception:
                continue
    return figures


def extract_pdf_bundle(pdf_path: Path, work_dir: Path, doc_id: str | None = None) -> dict[str, Any]:
    """Extract clean page-numbered text, compact paper_digest.md, 300-DPI figures, and full structured tables.
    When doc_id is given (multi-PDF inputs), isolates outputs under sources/<doc_id>/ and assets/<doc_id>/."""
    if doc_id:
        sources_dir = work_dir / "sources" / doc_id
        assets_dir = work_dir / "assets" / doc_id
        digest_path = sources_dir / "paper_digest.md"
        rel_asset_prefix = f"assets/{doc_id}"
    else:
        sources_dir = work_dir / "sources"
        assets_dir = work_dir / "assets"
        digest_path = work_dir / "paper_digest.md"
        rel_asset_prefix = "assets"
    sources_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)

    pages_txt_path = sources_dir / "pages.txt"

    pages_text: list[str] = []
    figures: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    page_count = 0
    extract_status = "ok"
    refusal_reason: str | None = None
    is_erratum = bool(_ERRATUM_CUES.search(pdf_path.name))
    erratum_summary = ""

    figure_extract_warning: str | None = None
    table_extract_warning: str | None = None

    if fitz is not None:
        try:
            doc = fitz.open(str(pdf_path))
        except Exception as exc:
            extract_status = "refused"
            refusal_reason = f"corrupt_or_unreadable_pdf ({pdf_path.name}): open_failed ({type(exc).__name__})"
            doc = None
        if doc is not None:
            try:
                try:
                    if getattr(doc, "is_encrypted", False) or getattr(doc, "needs_pass", False):
                        if not doc.authenticate(""):
                            extract_status = "refused"
                            refusal_reason = f"encrypted_pdf_requires_password ({pdf_path.name})"
                except Exception as exc:
                    extract_status = "refused"
                    refusal_reason = f"corrupt_or_unreadable_pdf ({pdf_path.name}): auth_check_failed ({type(exc).__name__})"
                if extract_status == "ok":
                    try:
                        page_count = int(doc.page_count)
                    except Exception as exc:
                        extract_status = "refused"
                        refusal_reason = f"corrupt_pdf_page_tree ({pdf_path.name}): page_count_failed ({type(exc).__name__})"
                        page_count = 0
                    if extract_status == "ok":
                        if page_count <= 0:
                            extract_status = "refused"
                            refusal_reason = f"empty_pdf_zero_pages ({pdf_path.name})"
                        else:
                            for i in range(page_count):
                                try:
                                    pg_obj = doc[i]
                                    txt = pg_obj.get_text("text") or ""
                                    pages_text.append(txt)
                                except Exception as exc:
                                    extract_status = "refused"
                                    refusal_reason = (
                                        f"corrupt_pdf_page_tree ({pdf_path.name}): "
                                        f"page_{i + 1}_of_{page_count}_read_failed ({type(exc).__name__})"
                                    )
                                    pages_text = []
                                    page_count = 0
                                    break
                if extract_status == "ok":
                    # Separate image & table extraction error handling so page-readable docs never crash uncaught
                    try:
                        figures = _extract_pdf_figures(doc, assets_dir, pdf_path.name)
                    except Exception as exc:
                        figures = []
                        figure_extract_warning = f"figure_extraction_failed ({pdf_path.name}): {type(exc).__name__}"
                    try:
                        tables = _extract_pdf_tables(doc, pdf_path.name, figures=figures)
                    except Exception as exc:
                        tables = []
                        table_extract_warning = f"table_extraction_failed ({pdf_path.name}): {type(exc).__name__}"
            finally:
                try:
                    doc.close()
                except Exception:
                    pass
    else:
        # Fallback to pdftotext (structured error codes only, zero raw host path leakage)
        try:
            out = subprocess.check_output(
                ["pdftotext", "-layout", str(pdf_path), "-"],
                text=True, encoding="utf-8", errors="replace", stderr=subprocess.STDOUT,
            )
            pages_text = out.split("\x0c")
            if pages_text and not pages_text[-1].strip():
                pages_text.pop()
            page_count = len(pages_text)
            if page_count <= 0:
                extract_status = "refused"
                refusal_reason = f"empty_pdf_zero_pages ({pdf_path.name})"
            else:
                try:
                    figures = _extract_pdf_figures_poppler(pdf_path, pages_text, assets_dir, pdf_path.name)
                except Exception as exc:
                    figures = []
                    figure_extract_warning = f"poppler_figure_extraction_failed ({pdf_path.name}): {type(exc).__name__}"
        except Exception as exc:
            extract_status = "refused"
            refusal_reason = f"pdf_text_extraction_failed ({pdf_path.name}): {type(exc).__name__}"
            pages_text = []
            page_count = 0

    if extract_status == "ok" and pages_text:
        p1_head = pages_text[0][:1800]
        if _ERRATUM_CUES.search(p1_head):
            is_erratum = True
            erratum_summary = _clean_ws(p1_head)[:360]
        elif is_erratum:
            erratum_summary = _clean_ws(p1_head)[:360]
        total_chars = sum(len(t.strip()) for t in pages_text)
        if total_chars < 40 and not figures:
            raw_pdf_head = b""
            try:
                raw_pdf_head = pdf_path.read_bytes()
            except Exception:
                pass
            if len(raw_pdf_head) < 1024 or (b"xref" not in raw_pdf_head and b"startxref" not in raw_pdf_head):
                extract_status = "refused"
                refusal_reason = f"corrupt_or_truncated_pdf ({pdf_path.name}): zero extractable text or images"
            else:
                extract_status = "partial"
                refusal_reason = "low_text_possibly_scanned_pdf"

    if extract_status == "refused":
        pages_txt_path.write_text(f"[REFUSED: {refusal_reason}]\n", encoding="utf-8")
        digest_path.write_text(f"# Paper Extraction Refused: {pdf_path.name}\n- Reason: `{refusal_reason}`\n", encoding="utf-8")
        return {
            "pdf_path": str(pdf_path.resolve()),
            "page_count": 0,
            "extract_status": "refused",
            "refusal_reason": refusal_reason,
            "is_erratum": is_erratum,
            "erratum_summary": "",
            "pages_txt": str(pages_txt_path.resolve()),
            "paper_digest": str(digest_path.resolve()),
            "figures": [],
            "tables": [],
        }

    # Namespace figure/table IDs cleanly when multiple PDFs are present
    for f in figures:
        local_id = str(f["id"])
        f["local_id"] = local_id
        f["doc_id"] = doc_id or "doc_001"
        f["source_file"] = pdf_path.name
        f["rel_file"] = f"{rel_asset_prefix}/{Path(f['file']).name}"
        if doc_id:
            f["id"] = f"{doc_id}:{local_id}"
    for tb in tables:
        local_tid = str(tb["id"])
        tb["local_id"] = local_tid
        tb["doc_id"] = doc_id or "doc_001"
        tb["source_file"] = pdf_path.name
        if doc_id:
            tb["id"] = f"{doc_id}:{local_tid}"

    # Write physical-page-numbered full text
    chunks = []
    for i, t in enumerate(pages_text, 1):
        chunks.append(f"=== PAGE {i} ===\n{t.strip()}\n")
    pages_txt_path.write_text("\n".join(chunks), encoding="utf-8")

    # Build compact, high-signal paper_digest.md so DeepSeek absorbs the paper in 1 turn
    doc_tag = f" [{doc_id}]" if doc_id else ""
    digest_lines = [
        f"# Paper Digest{doc_tag}: {pdf_path.name} ({page_count} pages)",
        f"Full page-numbered text: `{pages_txt_path}`",
        "",
    ]
    if is_erratum:
        digest_lines.extend([
            "## ⚠️ ERRATUM / AUTHOR CORRECTION ALERT",
            f"- This companion document is an **Author Correction / Erratum**: {erratum_summary}",
            "- Verify whether any primary-paper figure, number, or table is superseded, and disclose in `cannot_determine` / caveats!",
            "",
        ])
    digest_lines.append("## 1. Page 1 Header & Abstract (verbatim excerpt)")
    if pages_text:
        p1 = re.sub(r"\n{3,}", "\n\n", pages_text[0].strip())
        digest_lines.append(p1[:2400])

    is_heavy_si_digest = bool(doc_id and doc_id != "doc_001" and page_count > 18 and not is_erratum)
    fig_digest_cap = 10 if is_heavy_si_digest else 28
    tbl_digest_cap = 8 if is_heavy_si_digest else 24

    digest_lines.extend(["", "## 2. Extracted Figures (ready-to-embed 300 DPI PNGs)"])
    if figures:
        for f in figures[:fig_digest_cap]:
            vt_tag = f.get("auto_visual_type", "unverified_visual")
            digest_lines.append(
                f"- **{f['id']}** (`{f['label']}`, p.{f['page']}, type=`{vt_tag}`, {f['width_px']}×{f['height_px']} px, AR={f['aspect_ratio']}, light_bg={f['is_light_bg']}): `{f['file']}`"
            )
            digest_lines.append(f"  Caption: {f['caption']}")
            if f.get("embedded_rows"):
                digest_lines.append(f"  Embedded figure data rows (1-to-1 y-aligned from {f['label']} vector text):")
                for r in f["embedded_rows"][:24]:
                    digest_lines.append("    | " + " | ".join(r) + " |")
        if len(figures) > fig_digest_cap:
            digest_lines.append(f"- *(... {len(figures) - fig_digest_cap} additional figures indexed in full inside `case_brief.json`)*")
    else:
        digest_lines.append("- (No captioned figures auto-detected; inspect pages.txt or starting-deck assets.)")

    if tables:
        digest_lines.extend(["", "## 3. Extracted Tables (1-to-1 y-aligned rows; full tables saved in tables.json)"])
        for tb in tables[:tbl_digest_cap]:
            digest_lines.append(f"- **{tb['id']}** (`{tb['label']}`, p.{tb['page']}, {tb['row_count']}×{tb['col_count']}): {tb['caption']}")
            for r in tb["rows"][:24]:
                digest_lines.append("  | " + " | ".join(r) + " |")
            if len(tb["rows"]) > 24:
                digest_lines.append(f"  *(... {len(tb['rows']) - 24} more rows saved in full inside `tables.json`)*")
        if len(tables) > tbl_digest_cap:
            digest_lines.append(f"- *(... {len(tables) - tbl_digest_cap} additional tables saved in full inside `tables.json`)*")

    # Collect high-density quantitative sentences & section headers across all pages (skip References tail)
    digest_lines.extend(["", "## 4. Page-by-Page Key Quantitative Findings & Section Anchors"])
    for pno, ptxt in enumerate(pages_text, 1):
        # Stop scanning dense reference lists
        if pno > max(3, page_count - 2) and re.search(r"^\s*References\b", ptxt, re.M):
            ptxt = re.split(r"^\s*References\b", ptxt, maxsplit=1, flags=re.M)[0]
        flat = re.sub(r"-\s*\n\s*", "", ptxt)
        flat = re.sub(r"\s+", " ", flat)
        sents = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\[])", flat)
        picked = []
        for s in sents:
            s_c = s.strip()
            if 45 <= len(s_c) <= 340 and QUANT_RE.search(s_c):
                if not re.match(r"^(?:Fig\.|Table|Supplementary|Received:|Accepted:)", s_c):
                    picked.append(s_c)
            if len(picked) >= 5:
                break
        if picked:
            digest_lines.append(f"### Page {pno}")
            for s in picked:
                digest_lines.append(f"- [p.{pno}] {s}")

    digest_path.write_text("\n".join(digest_lines), encoding="utf-8")
    extract_warnings = [w for w in (figure_extract_warning, table_extract_warning) if w]
    return {
        "pdf_path": str(pdf_path.resolve()),
        "page_count": page_count,
        "extract_status": extract_status,
        "refusal_reason": refusal_reason,
        "extract_warnings": extract_warnings,
        "is_erratum": is_erratum,
        "erratum_summary": erratum_summary,
        "pages_txt": str(pages_txt_path.resolve()),
        "paper_digest": str(digest_path.resolve()),
        "figures": figures,
        "tables": tables,
    }


def extract_starting_deck_assets(start_path: Path, work_dir: Path) -> dict[str, Any]:
    """Extract all text, tables, notes, and embedded images from starting-deck.pptx."""
    from deck import inspect, pkg

    z = pkg(start_path)
    meta = inspect(z)
    assets_dir = work_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    slides_summary = []
    for sl in meta.get("slides", []):
        pg = sl.get("page")
        saved_imgs = []
        for idx, part in enumerate(sl.get("images", []), 1):
            if part in z:
                ext = Path(part).suffix.lower() or ".png"
                img_id = f"start_s{pg}_img{idx}"
                out_p = assets_dir / f"{img_id}{ext}"
                out_p.write_bytes(z[part])
                w_px, h_px = _png_or_img_size(out_p)
                saved_imgs.append({
                    "id": img_id,
                    "part": part,
                    "file": str(out_p.resolve()),
                    "width_px": w_px,
                    "height_px": h_px,
                    "aspect_ratio": round(w_px / max(1, h_px), 3) if w_px and h_px else None,
                })
        raw_txts = [str(x).strip() for x in (sl.get("text") or []) if str(x).strip()]
        title_s = raw_txts[0] if raw_txts else ""
        body_s = raw_txts[1:] if len(raw_txts) > 1 else []
        notes_raw = sl.get("notes") or []
        notes_s = "\n".join(notes_raw) if isinstance(notes_raw, list) else str(notes_raw)
        # Detect native editable charts / embeddings on this starting slide so Agent knows when adapt_existing_slide preserves them
        chart_cnt = 0
        embed_cnt = 0
        try:
            from deck import slides as _deck_slides, links as _deck_links
            _sps = _deck_slides(z)
            if 1 <= pg <= len(_sps):
                for _rid, (_rt, _tp) in _deck_links(z, _sps[pg - 1]).items():
                    if _rt == "chart" or "/charts/" in _tp.lower():
                        chart_cnt += 1
                    elif _rt in ("package", "oleObject") or "/embeddings/" in _tp.lower():
                        embed_cnt += 1
        except Exception:
            pass
        slides_summary.append({
            "page": pg,
            "title": title_s,
            "body": body_s,
            "notes": notes_s,
            "tables": sl.get("tables", []),
            "charts_count": chart_cnt,
            "embeddings_count": embed_cnt,
            "images": saved_imgs,
        })
    return {
        "path": str(start_path.resolve()),
        "size_pt": meta.get("size_pt"),
        "slide_count": len(slides_summary),
        "slides": slides_summary,
    }


def _extract_docx_text(docx_path: Path) -> str:
    """Stdlib-only DOCX paragraph + table extractor (no python-docx required)."""
    out_lines = [f"## DOCX Source: {docx_path.name}"]
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return ""
            root = ET.fromstring(zf.read("word/document.xml"))
            w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            for el in root.iter():
                if el.tag == w_ns + "p":
                    txt = _clean_ws("".join(t.text or "" for t in el.iter(w_ns + "t")))
                    if txt:
                        out_lines.append(txt)
                elif el.tag == w_ns + "tbl":
                    out_lines.append("[Table]")
                    for tr in el.findall(w_ns + "tr")[:15]:
                        cells = [_clean_ws("".join(t.text or "" for t in tc.iter(w_ns + "t"))) for tc in tr.findall(w_ns + "tc")]
                        if any(cells):
                            out_lines.append("| " + " | ".join(cells) + " |")
    except Exception as e:
        out_lines.append(f"[DOCX read error: {e}]")
    return "\n".join(out_lines[:220])


def _extract_xml_jats(xml_path: Path) -> str:
    """Stdlib-only JATS / scientific XML text & table extractor."""
    out_lines = [f"## XML Scientific Source: {xml_path.name}"]
    try:
        root = ET.fromstring(xml_path.read_text(encoding="utf-8", errors="replace"))
        for el in root.iter():
            tag_l = el.tag.split("}")[-1].lower()
            if tag_l in ("article-title", "title", "p", "caption", "label"):
                txt = _clean_ws("".join(el.itertext()))
                if len(txt) >= 12:
                    prefix = "### " if tag_l in ("article-title", "title") else ""
                    out_lines.append(prefix + txt[:600])
    except Exception as e:
        out_lines.append(f"[XML read error: {e}]")
    return "\n".join(out_lines[:220])


def _extract_csv_summary(csv_path: Path) -> str:
    """Stdlib-only CSV/TSV schema & sample row extractor."""
    delim = "\t" if csv_path.suffix.lower() == ".tsv" else ","
    out_lines = [f"## Tabular Source: {csv_path.name}"]
    try:
        with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
            rows = list(csv.reader(f, delimiter=delim))
        if rows:
            out_lines.append(f"Shape: {len(rows) - 1} data rows × {len(rows[0])} cols")
            out_lines.append("| " + " | ".join(_clean_ws(c) for c in rows[0]) + " |")
            for r in rows[1:12]:
                out_lines.append("| " + " | ".join(_clean_ws(c) for c in r) + " |")
    except Exception as e:
        out_lines.append(f"[CSV read error: {e}]")
    return "\n".join(out_lines)


def _probe_container_environment() -> dict[str, Any]:
    """Detect Linux/OS rendering, Poppler, and CJK font capabilities without leaking host paths."""
    from visual_components import detect_container_fonts
    tools = {
        "libreoffice": bool(shutil.which("libreoffice") or shutil.which("soffice")),
        "pdftoppm": bool(shutil.which("pdftoppm")),
        "pdftotext": bool(shutil.which("pdftotext")),
        "pdfinfo": bool(shutil.which("pdfinfo")),
        "pdftohtml": bool(shutil.which("pdftohtml")),
        "pdffonts": bool(shutil.which("pdffonts")),
        "fc_list": bool(shutil.which("fc-list")),
    }
    lat_f, ea_f, w_mult = detect_container_fonts()
    cjk_sample: list[str] = []
    if shutil.which("fc-list"):
        try:
            out_fc = subprocess.check_output(["fc-list", ":lang=zh", "family"], text=True, encoding="utf-8", errors="replace", timeout=5)
            cjk_sample = sorted({p.strip() for ln in out_fc.splitlines() for p in ln.split(",") if p.strip()})[:12]
        except Exception:
            cjk_sample = []
    return {
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "tools": tools,
        "python_modules": {"fitz": fitz is not None, "PIL": Image is not None},
        "selected_fonts": {"latin": lat_f, "ea": ea_f, "width_safety_mult": w_mult},
        "cjk_fonts_installed": cjk_sample,
    }


def run_probe(input_dir: Path, work_dir: Path) -> dict[str, Any]:
    from deck import discover_inputs, inspect, pkg
    from visual_components import derive_palette

    work_dir.mkdir(parents=True, exist_ok=True)
    disc = discover_inputs(input_dir, inspect_decks=False)

    # Read task.md & material.json & workorders verbatim
    task_text = ""
    for cand in (input_dir / "task.md", input_dir / "TASK.md"):
        if cand.is_file():
            task_text = cand.read_text(encoding="utf-8", errors="replace")
            break

    material_data = None
    mat_file = disc.get("material_file") or disc.get("material_json")
    if mat_file and Path(mat_file).is_file():
        try:
            material_data = json.loads(Path(mat_file).read_text(encoding="utf-8-sig"))
        except Exception:
            material_data = None

    workorders = []
    for wp in disc.get("workorder_files", []):
        try:
            workorders.append({"file": wp, "content": json.loads(Path(wp).read_text(encoding="utf-8-sig"))})
        except Exception:
            pass

    # Inspect target template deeply (or fall back to starting-deck / built-in academic 16:9 template)
    template_info: dict[str, Any] = {}
    template_mode = "target_template"
    effective_tmpl_path = None
    if disc.get("target_template") and Path(disc["target_template"]).is_file():
        effective_tmpl_path = Path(disc["target_template"])
    elif disc.get("starting_deck") and Path(disc["starting_deck"]).is_file():
        effective_tmpl_path = Path(disc["starting_deck"])
        template_mode = "starting_deck_as_template"
    else:
        template_mode = "builtin_academic_16x9"

    if effective_tmpl_path is not None:
        tp = effective_tmpl_path
        tz = pkg(tp)
        tmeta = inspect(tz)
        W, H = tmeta["size_pt"]
        m_first = next(iter((tmeta.get("masters") or {}).values()), {})
        # Check if template placeholders are narrow 4:3 boxes on a 16:9 canvas
        narrow_ph_warn = False
        layouts_brief = []
        for lay in tmeta.get("layouts", []):
            body_slots = [s for s in lay.get("slots", []) if s.get("type") in ("body", "obj", "subTitle")]
            if W >= 900 and body_slots and max(s["box"][2] for s in body_slots) < 0.72 * W:
                narrow_ph_warn = True
            layouts_brief.append({
                "path": lay["path"],
                "name": lay["name"],
                "type": lay["type"],
                "is_dark": lay.get("is_dark", False),
                "bg1": lay.get("bg1", ""),
                "slots": [{"type": s["type"], "idx": s["idx"], "box": [round(v, 1) for v in s["box"]]} for s in lay.get("slots", [])],
            })
        palette = derive_palette(m_first, tz)
        template_info = {
            "path": str(tp.resolve()),
            "mode": template_mode,
            "size_pt": [round(W, 1), round(H, 1)],
            "aspect": "16:9" if (W / max(1.0, H)) >= 1.6 else "4:3",
            "is_dark": bool(m_first.get("is_dark", False)),
            "palette": palette,
            "narrow_4x3_placeholders_on_16x9": narrow_ph_warn,
            "layout_count": len(layouts_brief),
            "layouts": layouts_brief,
        }
    else:
        template_info = {
            "path": "__builtin__",
            "mode": "builtin_academic_16x9",
            "size_pt": [960.0, 540.0],
            "aspect": "16:9",
            "is_dark": False,
            "palette": {"bg": "FFFFFF", "accent1": "1D4ED8", "accent2": "0D9488"},
            "narrow_4x3_placeholders_on_16x9": False,
            "layout_count": 3,
            "layouts": [],
        }

    # Inspect starting deck if present
    starting_info = None
    if disc.get("starting_deck") and Path(disc["starting_deck"]).is_file():
        starting_info = extract_starting_deck_assets(Path(disc["starting_deck"]), work_dir)

    # Enrich constraints early so explicit source_paper / primary_paper drives PDF ranking & mandatory checks
    eff_constraints = dict(disc.get("constraints") or {})
    case_raw_obj = {}
    case_f = disc.get("case_file") or disc.get("case_json")
    if case_f and Path(case_f).is_file():
        try:
            case_raw_obj = json.loads(Path(case_f).read_text(encoding="utf-8-sig"))
        except Exception:
            case_raw_obj = {}
    c_raw = case_raw_obj.get("constraints") if isinstance(case_raw_obj.get("constraints"), dict) else {}
    for k_rng in (
        "slide_count_min", "slide_count_max", "slide_count_target", "min_slides", "max_slides",
        "duration_minutes", "source_paper", "primary_paper", "main_paper", "paper_pdf",
    ):
        val_r = c_raw.get(k_rng) if k_rng in c_raw else case_raw_obj.get(k_rng)
        if val_r is not None and k_rng not in eff_constraints:
            eff_constraints[k_rng] = val_r
    if eff_constraints.get("duration_minutes") and not eff_constraints.get("duration_seconds"):
        try:
            eff_constraints["duration_seconds"] = int(round(float(eff_constraints["duration_minutes"]) * 60))
        except Exception:
            pass

    # Discover explicitly declared primary & required PDF filenames across constraints, workorders, material.json, and task.md
    declared_primary_pdfs: list[str] = []
    declared_required_pdfs: list[str] = []

    def _reg_decl_pdf(raw_name: Any, is_primary_hint: bool = False) -> None:
        if not isinstance(raw_name, str) or not raw_name.strip():
            return
        bn = Path(raw_name.strip()).name.lower()
        if not bn.endswith(".pdf"):
            return
        deliv_stem = Path(disc.get("deliverable_filename") or "presentation.pptx").stem.lower()
        if bn in (f"{deliv_stem}.pdf", "presentation.pdf", "deck.pdf", "slides.pdf", "talk.pdf", "output.pdf", "export.pdf"):
            return
        if bn not in declared_required_pdfs:
            declared_required_pdfs.append(bn)
        if is_primary_hint and bn not in declared_primary_pdfs:
            declared_primary_pdfs.append(bn)

    meta_dicts_for_pdf = [
        eff_constraints,
        c_raw,
        case_raw_obj,
        *[wo.get("content") for wo in workorders if isinstance(wo.get("content"), dict)],
        material_data if isinstance(material_data, dict) else {},
    ]
    for md in meta_dicts_for_pdf:
        if not isinstance(md, dict):
            continue
        for pk in ("source_paper", "primary_paper", "main_paper", "paper_pdf", "article_pdf"):
            _reg_decl_pdf(md.get(pk), is_primary_hint=True)
        for lk in ("source_files", "required_files"):
            lv = md.get(lk)
            if isinstance(lv, list):
                for item in lv:
                    if isinstance(item, str) and item.strip().lower().endswith(".pdf"):
                        is_si_i, is_err_i = _is_companion_pdf_name(item)
                        _reg_decl_pdf(item, is_primary_hint=(not is_si_i and not is_err_i and not declared_primary_pdfs))
    if task_text:
        for m_tk in re.finditer(r"`(?:[^`\n]*?/)?([A-Za-z0-9_.\-]+\.pdf)`|(?:\$INPUT_DIR|/input)/([A-Za-z0-9_.\-]+\.pdf)", task_text):
            cand_pdf = m_tk.group(1) or m_tk.group(2)
            if cand_pdf:
                is_si_t, is_err_t = _is_companion_pdf_name(cand_pdf)
                _reg_decl_pdf(cand_pdf, is_primary_hint=(not is_si_t and not is_err_t and not declared_primary_pdfs))

    # Extract all PDFs (explicitly declared primary paper ALWAYS ranks #1, before main cues, general PDFs, SI, and errata!)
    def _pdf_sort_key(p: Path) -> tuple[int, int, str]:
        nl = p.name.lower()
        if nl in declared_primary_pdfs:
            return (0, declared_primary_pdfs.index(nl), nl)
        is_si_n, is_err_n = _is_companion_pdf_name(p.name)
        if is_err_n:
            return (4, 0, nl)
        if is_si_n:
            return (3, 0, nl)
        if any(tok in nl for tok in ("paper", "main", "manuscript", "article")):
            return (1, 0, nl)
        return (2, 0, nl)

    pdf_bundles = []
    pdf_files = sorted(input_dir.rglob("*.pdf"), key=_pdf_sort_key)
    multi_pdf = len(pdf_files) >= 2
    for idx_pdf, pdf_p in enumerate(pdf_files, 1):
        did = f"doc_{idx_pdf:03d}" if multi_pdf else None
        pb = extract_pdf_bundle(pdf_p, work_dir, doc_id=did)
        pb["doc_id"] = did or "doc_001"
        is_si_f, is_err_f = _is_companion_pdf_name(pdf_p.name)
        pb["is_si"] = bool(is_si_f and pdf_p.name.lower() not in declared_primary_pdfs)
        if is_err_f and not pb.get("is_erratum") and pdf_p.name.lower() not in declared_primary_pdfs:
            pb["is_erratum"] = True
        pdf_bundles.append(pb)

    errata_alerts = [
        f"Author Correction / Erratum detected in {Path(pb['pdf_path']).name} ({pb['doc_id']}): {pb.get('erratum_summary', '')[:220]}"
        for pb in pdf_bundles if pb.get("is_erratum")
    ]

    # When multiple PDFs exist, write a combined top-level paper_digest.md (never overwriting doc_001 with doc_002!)
    if multi_pdf:
        combined_dig = []
        if errata_alerts:
            combined_dig.append("## ⚠️ COMPANION ERRATUM / AUTHOR CORRECTION ALERT\n" + "\n".join(f"- {a}" for a in errata_alerts))
        for pb in pdf_bundles:
            dp = Path(pb["paper_digest"])
            if dp.is_file():
                combined_dig.append(dp.read_text(encoding="utf-8", errors="replace"))
        (work_dir / "paper_digest.md").write_text("\n\n---\n\n".join(combined_dig), encoding="utf-8")

    # Save full untruncated extracted tables across all PDFs into tables.json
    all_full_tables = []
    for pb in pdf_bundles:
        for tb in pb.get("tables", []):
            all_full_tables.append(tb)
    tables_json_path = work_dir / "tables.json"
    tables_json_path.write_text(json.dumps(all_full_tables, ensure_ascii=False, indent=2), encoding="utf-8")

    # Extract non-PDF scientific sources (.docx, .xml JATS, .csv/.tsv, .md/.txt beyond task.md), checking real content coverage
    extra_sections: list[str] = []
    non_pdf_sources: list[dict[str, Any]] = []
    skip_text_names = {"task.md", "readme.md", "prompt.md", "instructions.md", "brief.md", "output-contract.md"}
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        suf = p.suffix.lower()
        name_l = p.name.lower()
        if suf == ".docx":
            txt = _extract_docx_text(p)
            body_only = "\n".join(txt.splitlines()[1:]).strip()
            is_sub = len(body_only) >= 80 and not body_only.startswith("[DOCX read error:")
            if body_only:
                extra_sections.append(txt)
            non_pdf_sources.append({"kind": "docx", "file": str(p.resolve()), "chars": len(body_only), "substantive": is_sub})
        elif suf == ".xml" and not name_l.endswith(".rels"):
            txt = _extract_xml_jats(p)
            body_only = "\n".join(txt.splitlines()[1:]).strip()
            is_sub = len(body_only) >= 80 and not body_only.startswith("[XML read error:")
            if body_only:
                extra_sections.append(txt)
            non_pdf_sources.append({"kind": "xml", "file": str(p.resolve()), "chars": len(body_only), "substantive": is_sub})
        elif suf in (".csv", ".tsv"):
            txt = _extract_csv_summary(p)
            body_lines = [ln for ln in txt.splitlines()[1:] if ln.strip()]
            is_sub = len(body_lines) >= 2 and not body_lines[0].startswith("[CSV read error:")
            if body_lines:
                extra_sections.append(txt)
            non_pdf_sources.append({"kind": "table", "file": str(p.resolve()), "chars": sum(len(x) for x in body_lines), "substantive": is_sub})
        elif suf in (".md", ".txt") and name_l not in skip_text_names:
            raw = p.read_text(encoding="utf-8", errors="replace")[:5000]
            raw_clean = raw.strip()
            if raw_clean:
                extra_sections.append(f"## Text Source: {p.name}\n{raw_clean}")
                non_pdf_sources.append({"kind": "text", "file": str(p.resolve()), "chars": len(raw_clean), "substantive": len(raw_clean) >= 80})

    # Always write unified /app/work/source_digest.md so non-PDF cases have a guaranteed digest file!
    source_digest_path = work_dir / "source_digest.md"
    sd_parts: list[str] = [f"# Source Digest ({disc.get('case_id') or input_dir.name})"]
    if material_data:
        sd_parts.append("## material.json\n```json\n" + json.dumps(material_data, ensure_ascii=False, indent=2)[:3500] + "\n```")
    if starting_info:
        sd_parts.append(f"## starting-deck.pptx ({starting_info['slide_count']} slides, {starting_info['size_pt']})")
        for sl in starting_info["slides"]:
            sd_parts.append(f"### Old Slide {sl['page']}: {sl['title']}")
            for ln in sl["body"]:
                sd_parts.append(f"- {ln}")
            if sl["tables"]:
                sd_parts.append(f"- [Contains {len(sl['tables'])} native table(s)]")
            if sl["images"]:
                sd_parts.append("- Extracted old images: " + ", ".join(Path(im["file"]).name for im in sl["images"]))
    for pb in pdf_bundles:
        if Path(pb["paper_digest"]).is_file():
            sd_parts.append(Path(pb["paper_digest"]).read_text(encoding="utf-8", errors="replace"))
    sd_parts.extend(extra_sections)
    source_digest_path.write_text("\n\n".join(sd_parts), encoding="utf-8")

    # Loose standalone raster/vector images in /input (flag SVGs needing 300-DPI PNG rasterization)
    loose_images = []
    svg_images = []
    for ext in ("*.png", "*.jpg", "*.jpeg"):
        for im_p in sorted(input_dir.rglob(ext)):
            w_px = h_px = 0
            if Image is not None:
                try:
                    with Image.open(im_p) as im:
                        w_px, h_px = im.size
                except Exception:
                    pass
            loose_images.append({
                "id": f"input_{im_p.stem}",
                "file": str(im_p.resolve()),
                "width_px": w_px,
                "height_px": h_px,
                "aspect_ratio": round(w_px / max(1, h_px), 3) if h_px else 0.0,
                "is_light_bg": _is_light_bg_png(im_p) if im_p.suffix.lower() == ".png" else True,
            })
    for svg_p in sorted(input_dir.rglob("*.svg")):
        svg_images.append(str(svg_p.resolve()))

    # Detect primary paper refusal or missing required main article:
    # Old draft slides, metadata (material.json/task.md), empty notes, SI, or errata NEVER substitute for an unreadable/missing main paper!
    substantive_non_pdf = [ns for ns in non_pdf_sources if ns.get("substantive")]
    present_pdf_names = {Path(pb["pdf_path"]).name.lower() for pb in pdf_bundles}
    missing_primary_pdfs = [fn for fn in declared_primary_pdfs if fn not in present_pdf_names]
    only_companion_pdfs = bool(
        pdf_bundles
        and not declared_primary_pdfs
        and not substantive_non_pdf
        and not starting_info
        and all(pb.get("is_erratum") or pb.get("is_si") for pb in pdf_bundles)
    )

    extract_status = "ok"
    refusal_reason = None
    partial_reason = None
    has_readable_alt_source = bool(substantive_non_pdf)

    if missing_primary_pdfs or only_companion_pdfs:
        miss_name = missing_primary_pdfs[0] if missing_primary_pdfs else "primary_article.pdf"
        has_readable_alt_source = False
        if not substantive_non_pdf:
            extract_status = "refused"
            refusal_reason = f"missing_required_primary_pdf ({miss_name})"
        else:
            extract_status = "partial"
            partial_reason = f"missing_required_primary_pdf ({miss_name})"
    elif pdf_bundles:
        primary_pb = pdf_bundles[0]
        primary_name_low = Path(primary_pb["pdf_path"]).name.lower()
        primary_is_mandatory = (primary_name_low in declared_primary_pdfs) or (not substantive_non_pdf)
        if primary_pb.get("extract_status") == "refused":
            has_readable_alt_source = False
            if primary_is_mandatory:
                extract_status = "refused"
                refusal_reason = primary_pb.get("refusal_reason") or f"primary_pdf_unreadable ({Path(primary_pb['pdf_path']).name})"
            else:
                extract_status = "partial"
                partial_reason = primary_pb.get("refusal_reason") or f"primary_pdf_unreadable ({Path(primary_pb['pdf_path']).name})"
        elif any(pb.get("extract_status") in ("partial", "refused") for pb in pdf_bundles):
            extract_status = "partial"
            partial_reasons = [
                f"{Path(pb.get('pdf_path', 'paper.pdf')).name}: {pb.get('refusal_reason') or 'low_text_possibly_scanned_pdf'}"
                for pb in pdf_bundles
                if pb.get("extract_status") in ("partial", "refused")
            ]
            partial_reason = "; ".join(partial_reasons)
            has_readable_alt_source = bool(substantive_non_pdf) and (primary_pb.get("extract_status") == "ok")
        else:
            has_readable_alt_source = True
    else:
        has_standalone_material = bool(
            substantive_non_pdf
            or starting_info
            or (
                isinstance(material_data, dict)
                and not declared_required_pdfs
                and len(json.dumps(material_data, ensure_ascii=False)) >= 200
            )
        )
        has_readable_alt_source = has_standalone_material
        if not has_standalone_material:
            extract_status = "refused"
            refusal_reason = "no_readable_source_material_found"

    brief = {
        "probe_status": "REFUSED_UNREADABLE_SOURCE" if extract_status == "refused" else "PROBE_ONLY_NO_OUTPUT_WRITTEN",
        "extract_status": extract_status,
        "refusal_reason": refusal_reason,
        "partial_reason": partial_reason,
        "has_readable_alt_source": has_readable_alt_source,
        "declared_primary_pdfs": declared_primary_pdfs,
        "declared_required_pdfs": declared_required_pdfs,
        "errata_alerts": errata_alerts,
        "case_id": disc.get("case_id"),
        "case_json": case_f,
        "deliverable_filename": disc.get("deliverable_filename") or "presentation.pptx",
        "constraints": eff_constraints,
        "required_keys": (disc.get("output_contract") or {}).get("required_keys") or [],
        "material": material_data,
        "workorders": workorders,
        "target_template": template_info,
        "starting_deck": starting_info,
        "pdfs": pdf_bundles,
        "tables_json": str(tables_json_path.resolve()),
        "non_pdf_sources": non_pdf_sources,
        "source_digest": str(source_digest_path.resolve()),
        "loose_images": loose_images,
        "svg_images": svg_images,
        "environment": _probe_container_environment(),
        "task_md_excerpt": task_text[:2000],
    }

    brief_path = work_dir / "case_brief.json"
    brief_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
    return brief


def _sanitize_reason_str(s: str) -> str:
    """Strip any accidental Windows or POSIX absolute directory prefixes from refusal/error messages."""
    out_s = str(s or "").strip()
    out_s = re.sub(r"[A-Za-z]:[\\/](?:[^\\/\s\"'`:]+[\\/])+([^\\/\s\"'`:]+)", r"\1", out_s)
    out_s = re.sub(r"/(?:tmp|var|private|Users|home|root|mnt|opt|app|input|skills)(?:/[^/\s\"'`:]+)+/([^/\s\"'`:]+)", r"\1", out_s)
    return out_s


def write_refusal_outputs(brief: dict[str, Any], out_dir: Path) -> None:
    """When primary source is encrypted/corrupt/unreadable, write an honest refused checkpoint with zero fabricated slides."""
    import hashlib as _hashlib
    from deck import resolve_effective_contract, resolve_refusal_status, dump, write_utf8_lf

    out_dir.mkdir(parents=True, exist_ok=True)
    case_obj = {}
    inp_root_p = None
    if brief.get("case_json") and Path(brief["case_json"]).is_file():
        inp_root_p = Path(brief["case_json"]).resolve().parent
        try:
            case_obj = json.loads(Path(brief["case_json"]).read_text(encoding="utf-8-sig"))
        except Exception:
            case_obj = {}
    contract = resolve_effective_contract(brief.get("case_json"), case_data=case_obj) if brief.get("case_json") else {"required_keys": [], "allowed_keys": None, "status_enum": None}
    reason = _sanitize_reason_str(str(brief.get("refusal_reason") or "primary_source_unreadable"))
    status_val = resolve_refusal_status(contract.get("status_enum"), default="refused")

    refused_inputs_sha256: dict[str, str] = {}
    for pb in brief.get("pdfs", []):
        pp_s = pb.get("pdf_path")
        if pp_s and Path(pp_s).is_file():
            refused_inputs_sha256[Path(pp_s).name] = _hashlib.sha256(Path(pp_s).read_bytes()).hexdigest()
    if inp_root_p and inp_root_p.is_dir():
        for fp_in in sorted(inp_root_p.rglob("*")):
            if fp_in.is_file() and fp_in.suffix.lower() in (".pdf", ".docx", ".xml", ".csv", ".tsv", ".txt", ".md"):
                rel_k = str(fp_in.relative_to(inp_root_p)).replace("\\", "/")
                refused_inputs_sha256.setdefault(rel_k, _hashlib.sha256(fp_in.read_bytes()).hexdigest())

    ev_md = out_dir / "evidence_map.md"
    write_utf8_lf(
        ev_md,
        f"# Page-Level Evidence Map — Refused\n\n- **Case ID**: `{brief.get('case_id')}`\n- **Status**: `{status_val}`\n"
        f"- **Reason**: `{reason}`\n- **Action**: Refused honestly without fabricating slides or scientific data.\n",
    )
    dump(out_dir / "evidence_map.json", {"case_id": brief.get("case_id"), "status": status_val, "reason": reason, "slides": []})
    dump(out_dir / "validation.json", {
        "case_id": brief.get("case_id"),
        "honest_refusal": True,
        "final_status": status_val,
        "final_reason": reason,
        "fabricated_slides": False,
        "refused_inputs_sha256": refused_inputs_sha256,
        "declared_primary_pdfs": brief.get("declared_primary_pdfs") or [],
    })

    props = contract.get("properties") if isinstance(contract.get("properties"), dict) else {}
    exp_prop_type = str((props.get("export_artifact") or {}).get("type") or "").lower()
    if exp_prop_type in ("string", "str", "file", "path", "filepath", "artifact"):
        export_artifact_val: Any = f"refused: {reason}"
    else:
        export_artifact_val = {"pdf_path": None, "render_status": "refused", "reason": reason}

    case_id_val = brief.get("case_id") or case_obj.get("case_id") or "CASE"
    refusal_deliverables = {
        "evidence_map_md": "evidence_map.md",
        "evidence_map_json": "evidence_map.json",
        "validation": "validation.json",
    }
    refusal_render_rec = {
        "case_id": case_id_val,
        "render_status": "refused",
        "reason": reason,
        "fabricated_slides": False,
        "deliverables": refusal_deliverables,
    }
    alias_map: dict[str, Any] = {
        "case_id": case_id_val,
        "status": status_val,
        "status_reason": reason,
        "summary": f"Honest refusal without fabricated slides: {reason}.",
        "deck_title": f"Refused ({case_id_val})",
        "editable_source": None,
        "presentation_path": None,
        "pptx_path": None,
        "export_artifact": export_artifact_val,
        "deliverables": refusal_deliverables,
        "artifacts": refusal_deliverables,
        "plan": {"case_id": case_id_val, "status": status_val, "slide_count": 0, "slides": [], "reason": reason},
        "content_map": [],
        "evidence_map": [],
        "page_evidence_map": [],
        "claim_source_map": [],
        "time_allocation": {"total_seconds": 0, "expected_seconds": None, "per_slide": []},
        "template_inheritance": {"template_path": None, "refused": True, "reason": reason},
        "render_status": "refused",
        "evidence_map_path": "evidence_map.md",
        "evidence_path": "evidence_map.json",
        "speaker_notes_path": "evidence_map.md",
        "render_log_path": "validation.json",
        "render_and_version_record": refusal_render_rec,
        "render_record": refusal_render_rec,
        "slides": [],
        "pages": [],
        "slide_count": 0,
        "speaker_notes": [],
        "compliance_checks": {"overall_ok": False, "refused": True, "reason": reason},
        "exceptions": [f"refused: {reason}"],
        "errors": [f"refused: {reason}"],
        "warnings": [f"refused: {reason}"],
        "missing_materials": [f"Primary source unreadable/refused: {reason}"],
        "cannot_determine": [f"Scientific claims, quantitative metrics, and figures cannot be determined from unreadable source: {reason}"],
        "execution_failures": [f"Source paper extraction refused: {reason}"],
        "reason": f"refused: {reason}",
        "fabricated_slides": False,
        "sources": [Path(pb["pdf_path"]).name for pb in brief.get("pdfs", []) if pb.get("pdf_path")],
        "uncertainty": [f"Source extraction refused ({reason}); zero slides fabricated."],
        "limitations": [f"Source extraction refused ({reason}); zero slides fabricated."],
        "omissions": [],
        "change_records": [],
        "changes": [f"Refused unreadable source: {reason}"],
        "change_log": [{"stage": "probe", "detail": f"Refused unreadable source: {reason}"}],
    }

    def _coerce_refusal_val(key_name: str, val: Any) -> Any:
        pspec = props.get(key_name)
        if not isinstance(pspec, dict):
            return val
        if "const" in pspec:
            return pspec["const"]
        t = str(pspec.get("type") or "").lower()
        if not t:
            return val
        if key_name in ("editable_source", "presentation_path", "pptx_path") and val is None:
            return None
        if t in ("string", "str", "file", "path", "filepath", "artifact") and not isinstance(val, str):
            return f"refused: {reason}"
        if t in ("array", "list") and not isinstance(val, list):
            return []
        if t in ("object", "dict") and not isinstance(val, dict):
            return {"refused": True, "reason": reason}
        if t in ("integer", "int") and not (isinstance(val, int) and not isinstance(val, bool)):
            return 0
        if t in ("number", "float") and not (isinstance(val, (int, float)) and not isinstance(val, bool)):
            return 0.0
        if t in ("boolean", "bool") and not isinstance(val, bool):
            return False
        return val

    allowed = set(contract["allowed_keys"]) if contract.get("allowed_keys") is not None else None
    if allowed is not None:
        result = {}
        for k in sorted(allowed):
            if k in alias_map:
                result[k] = _coerce_refusal_val(k, alias_map[k])
            elif k in contract.get("required_keys", []):
                result[k] = _coerce_refusal_val(k, f"refused: {reason}")
    else:
        result = {
            k: _coerce_refusal_val(k, alias_map[k])
            for k in (
                "case_id", "status", "status_reason", "summary", "editable_source", "export_artifact",
                "deliverables", "content_map", "evidence_map", "slides", "speaker_notes",
                "compliance_checks", "exceptions", "missing_materials", "cannot_determine",
                "execution_failures", "sources", "uncertainty", "change_log",
            )
        }
        for rk in contract.get("required_keys", []):
            if rk not in result:
                result[rk] = _coerce_refusal_val(rk, alias_map.get(rk, f"refused: {reason}"))
    from deck import scrub_public_obj
    result = scrub_public_obj(result, anchor_dirs=[out_dir, inp_root_p])
    dump(out_dir / "result.json", result)


def write_early_checkpoint(brief: dict[str, Any], out_dir: Path) -> None:
    """Write a minimal, contract-safe partial checkpoint result.json during Step-1 probe so timeouts never leave empty output.
    Automatically overwritten atomically by deck.py finalize --deliver."""
    from deck import resolve_effective_contract, dump

    if (out_dir / "result.json").exists():
        return
    out_dir.mkdir(parents=True, exist_ok=True)
    case_obj = {}
    if brief.get("case_json") and Path(brief["case_json"]).is_file():
        try:
            case_obj = json.loads(Path(brief["case_json"]).read_text(encoding="utf-8-sig"))
        except Exception:
            case_obj = {}
    contract = resolve_effective_contract(brief.get("case_json"), case_data=case_obj) if brief.get("case_json") else {"required_keys": [], "allowed_keys": None, "status_enum": None, "properties": {}}
    status_val = "partial"
    if contract.get("status_enum") and status_val not in contract["status_enum"]:
        for cand in ("partial", "incomplete", "in_progress", "needs_review"):
            if cand in contract["status_enum"]:
                status_val = cand
                break
    case_id_val = brief.get("case_id") or case_obj.get("case_id") or "CASE"
    props = contract.get("properties") if isinstance(contract.get("properties"), dict) else {}
    reason = "probe_checkpoint_in_progress: Step-1 probe succeeded; awaiting deck.py build and finalize"
    exp_type = str((props.get("export_artifact") or {}).get("type") or "").lower()
    exp_val: Any = reason if exp_type in ("string", "str", "file", "path") else {"pdf_path": None, "render_status": "pending", "reason": reason}
    alias_map: dict[str, Any] = {
        "case_id": case_id_val,
        "status": status_val,
        "status_reason": reason,
        "summary": reason,
        "editable_source": None,
        "export_artifact": exp_val,
        "content_map": [],
        "evidence_map": [],
        "compliance_checks": {"checkpoint": True, "overall_ok": False},
        "exceptions": [reason],
        "missing_materials": [],
        "cannot_determine": [],
        "execution_failures": [],
    }
    allowed = set(contract["allowed_keys"]) if contract.get("allowed_keys") is not None else None
    if allowed is not None:
        res: dict[str, Any] = {}
        for k in sorted(allowed):
            if k in alias_map:
                res[k] = alias_map[k]
            elif k in contract.get("required_keys", []):
                t = str((props.get(k) or {}).get("type") or "").lower()
                res[k] = [] if t == "array" else ({} if t == "object" else (False if t == "boolean" else (0 if t in ("integer", "number") else "")))
    else:
        res = {k: alias_map[k] for k in ("case_id", "status", "status_reason", "summary", "editable_source", "export_artifact", "content_map", "compliance_checks", "exceptions")}
        for rk in contract.get("required_keys", []):
            if rk not in res:
                res[rk] = alias_map.get(rk, "")
    dump(out_dir / "result.json", res)


def print_compact_stdout(brief: dict[str, Any], work_dir: Path, input_dir: Path, out_dir: Path | None = None) -> None:
    c = brief.get("constraints") or {}
    tmpl = brief.get("target_template") or {}
    start = brief.get("starting_deck")
    pdfs = brief.get("pdfs") or []

    print("=== [1] PROBE STATUS ===")
    print(f"status: {brief.get('probe_status')} | extract_status: {brief.get('extract_status')}")
    env_b = brief.get("environment") or {}
    if env_b:
        t_env = env_b.get("tools") or {}
        m_env = env_b.get("python_modules") or {}
        sf_env = env_b.get("selected_fonts") or {}
        print(
            f"env: {env_b.get('platform')} | lo={'yes' if t_env.get('libreoffice') else 'no'} | "
            f"pdftoppm={'yes' if t_env.get('pdftoppm') else 'no'} | pdftohtml={'yes' if t_env.get('pdftohtml') else 'no'} | "
            f"fitz={'yes' if m_env.get('fitz') else 'no'} | fonts={sf_env.get('latin')}/{sf_env.get('ea')}"
        )
    if brief.get("extract_status") == "refused":
        print(f"REFUSAL_REASON: {brief.get('refusal_reason')}")
        print("STOP IMMEDIATELY: Do NOT fabricate slides or scientific metrics. Retain honest refused result.json.")
        return
    print("output_dir: early checkpoint result.json initialized (will be atomically replaced by finalize --deliver)" if out_dir else "output_dir: EMPTY (author deck_spec.json from real evidence, then run build -> finalize -> verify)")
    print(f"case_brief: {work_dir / 'case_brief.json'}")
    if brief.get("errata_alerts"):
        print("ERRATA_ALERTS:")
        for ea in brief["errata_alerts"]:
            print(f"  [!] {ea}")
    print()
    print("=== [2] HARD CONSTRAINTS & CONTRACT ===")
    print(f"case_id: {brief.get('case_id')} | deliverable: {brief.get('deliverable_filename')}")
    slide_spec = c.get("total_slide_count") or (
        f"{c.get('slide_count_min')}-{c.get('slide_count_max')}" if (c.get("slide_count_min") or c.get("slide_count_max")) else "8-12 (recommended)"
    )
    print(f"mode: {c.get('mode')} | slides: {slide_spec} | duration_s: {c.get('duration_seconds')} | lang: {c.get('language')} | audience: {c.get('audience')}")
    if c.get("preserve_terms"):
        print(f"preserve_terms: {', '.join(c['preserve_terms'])}")
    from deck import FINALIZE_BUILTIN_KEYS as _FINALIZE_BUILTIN_KEYS
    req_keys = list(brief.get("required_keys") or [])
    print(f"required_result_keys: {req_keys}")
    _oc_obj = {}
    if brief.get("case_json") and Path(brief["case_json"]).is_file():
        try:
            _raw_oc = (json.loads(Path(brief["case_json"]).read_text(encoding="utf-8-sig")) or {}).get("output_contract")
            if isinstance(_raw_oc, dict):
                _oc_obj = _raw_oc
        except Exception:
            _oc_obj = {}
    custom_req = [k for k in req_keys if k not in _FINALIZE_BUILTIN_KEYS]
    _std_out_files = {
        str(brief.get("deliverable_filename") or "presentation.pptx"),
        "result.json", "evidence.json", "evidence_map.md", "evidence_map.json",
        "speaker_notes.md", "speaker.md", "validation.json", "render.json",
        "render_and_version_log.json", "template_mapping_report.json",
        "comparison.json", "replay.json",
    }
    extra_exp_files = [
        ef for ef in (_oc_obj.get("expected_files") or [])
        if isinstance(ef, str) and ef not in _std_out_files and not ef.endswith(".pdf") and not ef.startswith("preview-")
    ]
    if not custom_req and not extra_exp_files:
        print(f"AUTO-CONTRACT: ALL {len(req_keys)} required keys are AUTO-FILLED by deck.py finalize (0 custom keys needed; enforces additionalProperties:false & status_enum — DO NOT grep deck.py).")
    else:
        print(f"AUTO-CONTRACT: auto-filled={[k for k in req_keys if k in _FINALIZE_BUILTIN_KEYS]} | CUSTOM keys -> write to rev1/contract_values.json: {custom_req} | EXTRA expected_files to write into output dir: {extra_exp_files} (DO NOT grep deck.py).")
        oc_props = _oc_obj.get("properties") if isinstance(_oc_obj.get("properties"), dict) else {}
        for ck in custom_req:
            spec_ck = oc_props.get(ck) if isinstance(oc_props.get(ck), dict) else {}
            if spec_ck.get("required"):
                print(f"  CUSTOM schema `{ck}`: required={spec_ck.get('required')} (additionalProperties={spec_ck.get('additionalProperties', True)})")
    for wo in brief.get("workorders", []):
        wo_c = wo.get("content") or {}
        arc = wo_c.get("required_arc") or (wo_c.get("content") or {}).get("required_arc") or []
        if arc:
            print("required_arc:")
            for item in arc[:12]:
                print(f"  - {item}")
    print()
    print("=== [3] TEMPLATE, STARTING DECK & EXTRACTED ASSETS ===")
    if tmpl:
        pal = tmpl.get("palette") or {}
        print(
            f"target_template ({tmpl.get('mode', 'target')}): {tmpl.get('path')} | {tmpl.get('aspect')} {tmpl.get('size_pt')} | "
            f"{'DARK' if tmpl.get('is_dark') else 'LIGHT'} | bg={pal.get('bg')} accent1={pal.get('accent1')} accent2={pal.get('accent2')} | "
            f"layouts={tmpl.get('layout_count')}"
        )
        if tmpl.get("narrow_4x3_placeholders_on_16x9"):
            print("  [AUTO-FIX ENABLED] Template has narrow 4:3 placeholders on 16:9 canvas -> deck.py auto-expands visual components cleanly while preserving 100% SHA-256 master fidelity.")
    if start:
        print(f"starting_deck: {start.get('path')} ({start.get('slide_count')} slides, {start.get('size_pt')})")
        old_imgs = []
        for sl in start.get("slides", []):
            body_preview = " | ".join(str(b)[:60] for b in (sl.get("body") or [])[:2])
            extra_b = f" -> [{body_preview}]" if body_preview else ""
            native_tag = ""
            if sl.get("charts_count") or sl.get("embeddings_count") or sl.get("tables"):
                native_tag = f", charts={sl.get('charts_count', 0)}, tbls={len(sl.get('tables') or [])}"
            print(f"  old slide {sl['page']}: {sl['title']} (body={len(sl['body'])}, imgs={len(sl['images'])}{native_tag}){extra_b}")
            if sl.get("charts_count") or sl.get("embeddings_count"):
                print(f'    [NATIVE CHART DETECTED] Preserve cross-template via {{"adapt_existing_slide": {sl["page"]}, "sources": [...], "notes": "...", "seconds": ...}} in deck_spec.json (no need to read deck.py).')
            for im in sl.get("images", []):
                old_imgs.append((sl["page"], im))
        if old_imgs:
            print(f"  EXTRACTED OLD-DECK IMAGES ({len(old_imgs)}, ready to embed via id or path):")
            for pg, im in old_imgs:
                dim = f", {im.get('width_px')}x{im.get('height_px')}, AR={im.get('aspect_ratio')}" if im.get("width_px") else ""
                print(f"    - {im.get('id') or Path(im['file']).stem} (old slide {pg}{dim}): {im['file']}")
    for pb in pdfs:
        err_tag = " [ERRATUM]" if pb.get("is_erratum") else ""
        print(f"PDF: {Path(pb['pdf_path']).name}{err_tag} ({pb['page_count']} pages) -> digest: {pb['paper_digest']} | full_text: {pb['pages_txt']}")
        print(f"  READY-TO-EMBED FIGURES ({len(pb['figures'])} auto-cropped @ 300 DPI, caption-excluded — DO NOT re-crop manually!):")
        for f in pb["figures"]:
            vt = f.get("auto_visual_type", "unverified_visual")
            vt_short = (
                "schematic" if vt == "schematic_or_diagram"
                else ("mixed_panels" if vt == "mixed_multi_panel" else ("data" if vt == "experimental_or_quantitative_plot" else "unverified"))
            )
            print(f"    - {f['id']} ({f['label']}, p.{f['page']}, [caption_hint:{vt_short}], {f['width_px']}x{f['height_px']}, AR={f['aspect_ratio']}): {f['file']}")
            print(f"      cap: {f['caption'][:140]}")
        if pb["tables"]:
            print(f"  EXTRACTED TABLES ({len(pb['tables'])}):")
            for tb in pb["tables"]:
                print(f"    - {tb['id']} ({tb['label']}, p.{tb['page']}, {tb['row_count']}x{tb['col_count']}): {tb['caption'][:100]}")
    if brief.get("non_pdf_sources"):
        print(f"NON-PDF SOURCES ({len(brief['non_pdf_sources'])} parsed into source_digest.md):")
        for ns in brief["non_pdf_sources"]:
            print(f"  - [{ns['kind']}] {Path(ns['file']).name} ({ns['chars']} chars)")
    if brief.get("loose_images"):
        print(f"LOOSE INPUT IMAGES ({len(brief['loose_images'])}):")
        for im in brief["loose_images"]:
            print(f"  - {im['id']} ({im['width_px']}x{im['height_px']}, AR={im['aspect_ratio']}): {im['file']}")
    if brief.get("svg_images"):
        print(f"SVG IMAGES (convert to 300-DPI PNG before embedding): {brief['svg_images']}")
    print()
    print("=== [4] REQUIRED NEXT STEP ===")
    digest_to_read = (work_dir / "paper_digest.md") if pdfs else (work_dir / "source_digest.md")
    first_pages_txt = Path(pdfs[0]["pages_txt"]) if (pdfs and pdfs[0].get("pages_txt")) else (work_dir / "sources" / "pages.txt")
    full_txt_hint = f" (and exact pages in {first_pages_txt} to verify every number/unit/limit)" if pdfs else ""
    print(f"1. Read {digest_to_read}{full_txt_hint} (unified digest always at {work_dir / 'source_digest.md'}).")
    print(f"2. Write a compact (3-6 KB) {work_dir / 'deck_spec.json'} with assertion titles, real quantitative evidence, visual_type/attribution, and non-repetitive presenter notes.")
    print("   Supported `layout_type`: cover | kpi_cards | two_col_cards | three_col_cards | stacked_rows | process_flow | figure_split | two_figures | table_split")
    print(f"3. Run:")
    tmpl_arg = tmpl.get("path", "")
    tmpl_flag = f' --template "{tmpl_arg}"' if (tmpl_arg and tmpl_arg != "__builtin__") else ""
    out_arg = str(out_dir) if out_dir else "/app/output"
    print(f'   python3 -B "$S/deck.py" build "{work_dir / "deck_spec.json"}" "{work_dir / "rev1"}" --case "{input_dir / "case.json"}" && \\')
    print(f'   python3 -B "$S/deck.py" finalize "{input_dir / "case.json"}" "{work_dir / "rev1"}" --render --deliver "{out_arg}" && \\')
    print(f'   python3 -B "$S/verify.py" "{input_dir / "case.json"}" "{out_arg}"{tmpl_flag}')
    print("BUDGET GUARD: Do NOT read/grep *.py source files or unzip .pptx templates — probe.py already parsed everything. Go straight to digest/pages -> write deck_spec.json -> run the 3 commands above (target <= 15 tool calls).")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pure Step-1 probe for academic-template-fit v6.")
    ap.add_argument("input_dir", help="Input directory containing case.json, task.md, paper PDF, optional template/starting deck.")
    ap.add_argument("work_dir", help="Working directory (e.g. /app/work) for case_brief.json, paper_digest.md, assets/.")
    ap.add_argument("--out", help="Optional output directory; ONLY written if source extraction is refused (encrypted/corrupt PDF).")
    args = ap.parse_args(argv)
    in_dir = Path(args.input_dir).resolve()
    if not in_dir.is_dir():
        print(f"ERROR: input_dir does not exist or is not a directory: {args.input_dir}", file=sys.stderr)
        return 1
    wk_dir = Path(args.work_dir).resolve()
    out_p = Path(args.out).resolve() if args.out else None
    brief = run_probe(in_dir, wk_dir)
    if brief.get("extract_status") == "refused" and out_p:
        write_refusal_outputs(brief, out_p)
    elif out_p:
        write_early_checkpoint(brief, out_p)
    print_compact_stdout(brief, wk_dir, in_dir, out_dir=out_p)
    return 2 if brief.get("extract_status") == "refused" else 0


if __name__ == "__main__":
    sys.exit(main())
