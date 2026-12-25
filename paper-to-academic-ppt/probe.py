#!/usr/bin/env python3
"""probe.py — Pure Step-1 Intelligence Extractor for paper-to-academic-ppt (v6).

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
_SCHEMATIC_CUES = re.compile(
    r"\b(schematic|diagram|overview|workflow|pipeline|architecture|framework|illustration|cartoon|conceptual|proposed\s+mechanism|"
    r"setup|apparatus|layout|structure\s+of|block\s+diagram|system\s+design|photograph|photo)\b|"
    r"(示意图|结构图|流程图|架构图|机理示意|概念图|装置|框架图|实物图|照片)",
    re.IGNORECASE,
)
_EXPLICIT_SCHEMATIC_CUES = re.compile(
    r"\b(schematic|diagram|workflow|pipeline|architecture|illustration|cartoon|conceptual|proposed\s+mechanism)\b|"
    r"(示意图|结构图|流程图|架构图|机理示意|概念图)",
    re.IGNORECASE,
)
_QUANT_PLOT_CUES = re.compile(
    r"\b(plots?|curves?|charts?|graphs?|histograms?|scatter|box\s+plot|bar\s+chart|spectra|spectrum|"
    r"efficiency|accuracy|error\s+rates?|error\s+bars?|confidence\s+interval|loss|convergence|vs\.?|versus|correlation|"
    r"distribution|benchmark|ablation|comparison|measured|median\s+of|performance|throughput|latency|"
    r"experimental\s+(?:data|results?|plots?|curves?|measurements?|values?)|(?:training|test|validation)\s+set)\b|"
    r"(实验数据|曲线|误差|对比|相关性|分布|消融|基准|统计)",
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
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|±|\+/-|ms|min|h\b|hours?|days?|mm|cm|µm|um|nm|kg|mg|mL|kJ|eV|Hz|K\b|°C|×|x\b|fold)|"
    r"\b(?:n\s*=\s*\d+|SD|SEM|CI|R2|R²|RMSE|MAE|p\s*[<≤=]\s*0\.\d+)\b)",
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
        w, h = _png_or_img_size(png_path)
        if w <= 0 or h <= 0:
            return (0, 0, 0.0)
        try:
            from deck import inspect_png_blank
            chk = inspect_png_blank(png_path, force_stdlib=True)
            ratio = float(chk.get("non_bg_ratio") or 0.0)
            return (w, h, round(ratio, 4))
        except Exception:
            return (w, h, 0.05)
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
    # Long narrative paragraph in a column (never a narrow <24%-width figure legend / formula stack)
    if len(txt) >= 180 and len(words) >= 28 and bw >= 0.24 * page_w and bh >= 32:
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
                # Detect top running-header divider rules (full-width thin rule near top margin)
                if r.height <= 3.0 and r.width >= 0.60 * pw and r.y1 <= 65.0:
                    header_rule_y = max(header_rule_y, float(r.y1))
                    continue
                # Ignore multi-column vertical separator rules & full-width horizontal header/footer rules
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

        _HEADER_TEXT_RE = re.compile(
            r"^(?:Article|Letter|Review|Perspective|Analysis|Brief\s+Communication|Research\s+Article|Original\s+Article|Short\s+Communication)\b",
            re.IGNORECASE,
        )
        prose_blocks = [b for b in raw_blocks if len(b) >= 5 and isinstance(b[4], str) and _is_prose_block(b, pw, ph)]
        short_text_blocks = [
            b for b in raw_blocks
            if len(b) >= 5 and isinstance(b[4], str) and _clean_ws(b[4])
            and not _is_prose_block(b, pw, ph)
            and not _match_caption(b[4], "fig")
            and not _match_caption(b[4], "tab")
            and b[1] >= max(32.0, page_y_ceil) and b[3] <= ph - 30
            and not (header_rule_y > 0.0 and b[3] <= header_rule_y + 1.5)
            and not (b[3] < 55.0 and _HEADER_TEXT_RE.match(_clean_ws(b[4])))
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

                y_floor = cy0 - 1.5  # STRICTLY ABOVE CAPTION (keep bottom x-axis labels intact!)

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
            # Allow multi-word axis titles sitting right above the caption top (y_floor = cy0 - 1.5).
            for sb in short_text_blocks:
                bx0, by0, bx1, by1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
                if by0 < y_ceil - 2.0 or by1 > cy0 - 0.5:
                    continue
                if bx0 < sx0 - 18.0 or bx1 > sx1 + 18.0:
                    continue
                # Must be close to the graphic bounding box (generous vertical reach for bottom x-axis labels)
                if (bx0 <= ux1 + 42.0 and bx1 >= ux0 - 42.0 and by0 <= uy1 + 44.0 and by1 >= uy0 - 30.0):
                    ux0 = min(ux0, bx0)
                    uy0 = min(uy0, by0)
                    ux1 = max(ux1, bx1)
                    uy1 = max(uy1, by1)

            clip_x0 = max(sx0 - 4.0, ux0 - 9.0)
            clip_y0 = max(y_ceil, uy0 - 8.0)
            clip_x1 = min(sx1 + 4.0, ux1 + 9.0)
            clip_y1 = min(cy0 - 1.0, uy1 + 10.0)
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


def _extract_tex_source(tex_path: Path) -> str:
    """Stdlib-only LaTeX (.tex or .tar.gz) section, caption, and tabular extractor."""
    import tarfile

    out_lines = [f"## LaTeX Source: {tex_path.name}"]
    tex_texts: list[tuple[str, str]] = []
    try:
        if tex_path.suffix.lower() == ".tex":
            tex_texts.append((tex_path.name, tex_path.read_text(encoding="utf-8", errors="replace")))
        elif tex_path.name.lower().endswith((".tar.gz", ".tgz")):
            with tarfile.open(tex_path, "r:gz") as tf:
                for mem in sorted(tf.getmembers(), key=lambda m: m.name):
                    if mem.isfile() and mem.name.lower().endswith(".tex") and mem.size < 2_000_000:
                        fobj = tf.extractfile(mem)
                        if fobj:
                            tex_texts.append((mem.name, fobj.read().decode("utf-8", errors="replace")))
        for name_t, raw in tex_texts[:12]:
            clean = re.sub(r"(?m)(?<!\\)%.*$", "", raw)
            out_lines.append(f"### File: {name_t}")
            for m in re.finditer(r"\\(?:title|section|subsection|caption)\*?\{([^{}]{4,400})\}", clean):
                out_lines.append("- " + _clean_ws(m.group(1)))
            for m in re.finditer(r"\\begin\{tabular\}.*?\\end\{tabular\}", clean, re.S):
                out_lines.append("[LaTeX Table]")
                for row_s in m.group(0).split(r"\\")[:12]:
                    if "&" in row_s:
                        cells = [_clean_ws(re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", "", c)) for c in row_s.split("&")]
                        if any(cells):
                            out_lines.append("| " + " | ".join(cells) + " |")
            body_txt = _clean_ws(re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?(?:\{[^{}]*\})?", " ", clean))
            if body_txt:
                out_lines.append(body_txt[:2200])
    except Exception as e:
        out_lines.append(f"[LaTeX read error: {e}]")
    return "\n".join(out_lines[:240])


def _try_ocr_pdf_pages(doc: Any = None, pdf_path: Path | None = None, page_count: int = 0, max_pages: int = 8) -> list[str]:
    """Linux-first container tesseract OCR fallback for scanned image-only PDFs (works with fitz OR pure pdftoppm)."""
    import tempfile as _tempfile

    tess = shutil.which("tesseract") or ("/usr/bin/tesseract" if Path("/usr/bin/tesseract").is_file() else None)
    if not tess:
        return []
    pdftoppm = shutil.which("pdftoppm") or ("/usr/bin/pdftoppm" if Path("/usr/bin/pdftoppm").is_file() else None)
    n_pages = min(int(doc.page_count if doc is not None else page_count), max_pages)
    if n_pages <= 0 or (doc is None and (pdf_path is None or not pdftoppm)):
        return []
    ocr_texts: list[str] = []
    with _tempfile.TemporaryDirectory(prefix="ppt_ocr_") as td:
        for i in range(n_pages):
            img_p = Path(td) / f"p{i+1}.png"
            try:
                if doc is not None:
                    pix = doc[i].get_pixmap(dpi=200)
                    pix.save(str(img_p))
                else:
                    subprocess.run(
                        [pdftoppm, "-png", "-r", "200", "-f", str(i + 1), "-l", str(i + 1), "-singlefile", str(pdf_path), str(img_p.with_suffix(""))],
                        check=True, capture_output=True, timeout=30,
                    )
                if not img_p.is_file():
                    ocr_texts.append("")
                    continue
                try:
                    txt = subprocess.check_output(
                        [tess, str(img_p), "stdout", "-l", "eng+chi_sim"],
                        text=True, encoding="utf-8", errors="replace", stderr=subprocess.DEVNULL, timeout=30,
                    )
                except Exception:
                    txt = subprocess.check_output(
                        [tess, str(img_p), "stdout"],
                        text=True, encoding="utf-8", errors="replace", stderr=subprocess.DEVNULL, timeout=30,
                    )
            except Exception:
                txt = ""
            ocr_texts.append(txt.strip())
    return ocr_texts


def _check_mupdf_fatal_warnings(warnings_str: str) -> bool:
    low = (warnings_str or "").lower()
    return any(
        tok in low
        for tok in (
            "format error",
            "non-page object",
            "cannot find",
            "broken",
            "syntax error",
            "corrupt",
            "damaged",
            "xref",
            "trailer",
            "eof",
        )
    )


def _poppler_page_size_pt(pdf_path: Path, page_num: int) -> tuple[float, float]:
    """Read PDF page dimensions in points via pdfinfo when PyMuPDF is absent."""
    pdfinfo = shutil.which("pdfinfo") or ("/usr/bin/pdfinfo" if Path("/usr/bin/pdfinfo").is_file() else None)
    if pdfinfo:
        try:
            out = subprocess.check_output(
                [pdfinfo, "-f", str(page_num), "-l", str(page_num), str(pdf_path)],
                text=True, encoding="utf-8", errors="replace", stderr=subprocess.DEVNULL, timeout=15,
            )
            m = re.search(r"Page\s+\d+\s+size:\s*([0-9.]+)\s*x\s*([0-9.]+)\s*pts", out) or re.search(
                r"Page\s+size:\s*([0-9.]+)\s*x\s*([0-9.]+)\s*pts", out
            )
            if m:
                return (float(m.group(1)), float(m.group(2)))
        except Exception:
            pass
    return (612.0, 792.0)


def _extract_pdf_figures_poppler(pdf_path: Path, assets_dir: Path, pdf_name: str, dpi: int = 300) -> list[dict[str, Any]]:
    """Pure-stdlib + Poppler (`pdftotext -bbox-layout` + `pdftoppm`) caption-anchored figure extractor when PyMuPDF is absent."""
    pdftotext = shutil.which("pdftotext") or ("/usr/bin/pdftotext" if Path("/usr/bin/pdftotext").is_file() else None)
    pdftoppm = shutil.which("pdftoppm") or ("/usr/bin/pdftoppm" if Path("/usr/bin/pdftoppm").is_file() else None)
    if not pdftotext or not pdftoppm:
        return []
    try:
        raw_xml = subprocess.check_output(
            [pdftotext, "-bbox-layout", str(pdf_path), "-"],
            text=True, encoding="utf-8", errors="replace", stderr=subprocess.DEVNULL, timeout=60,
        )
    except Exception:
        return []
    clean_xml = re.sub(r"<!DOCTYPE[^>]*>", "", raw_xml, count=1)
    clean_xml = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", clean_xml)
    try:
        root = ET.fromstring(clean_xml)
    except Exception:
        return []

    assets_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    scale = float(dpi) / 72.0
    pages_els = [el for el in root.iter() if el.tag.endswith("}page") or el.tag == "page"]

    for page_idx, pg_el in enumerate(pages_els):
        pw = float(pg_el.get("width") or 612.0)
        ph = float(pg_el.get("height") or 792.0)
        # Split horizontal gaps (>20pt) inside lines so wrapfigures & 2-col captions never merge with adjacent prose
        segs: list[tuple[float, float, float, float, str]] = []
        for ln in pg_el.iter():
            if not (ln.tag.endswith("}line") or ln.tag == "line"):
                continue
            w_items: list[tuple[float, float, float, float, str]] = []
            for w_el in ln:
                if not (w_el.tag.endswith("}word") or w_el.tag == "word"):
                    continue
                wt = (w_el.text or "").strip()
                if not wt:
                    continue
                try:
                    w_items.append((
                        float(w_el.get("xMin") or 0.0), float(w_el.get("yMin") or 0.0),
                        float(w_el.get("xMax") or 0.0), float(w_el.get("yMax") or 0.0), wt,
                    ))
                except Exception:
                    continue
            if not w_items:
                continue
            w_items.sort(key=lambda t: t[0])
            cur = [w_items[0]]
            for wi in w_items[1:]:
                hgap = wi[0] - cur[-1][2]
                is_cap_tok = bool(re.match(r"^(?:Fig(?:ure)?\.?|Table|Extended|Supplementary)$", wi[4], re.I))
                if hgap > 18.0 or (hgap > 7.5 and is_cap_tok):
                    segs.append((
                        min(t[0] for t in cur), min(t[1] for t in cur),
                        max(t[2] for t in cur), max(t[3] for t in cur),
                        " ".join(t[4] for t in cur),
                    ))
                    cur = [wi]
                else:
                    cur.append(wi)
            segs.append((
                min(t[0] for t in cur), min(t[1] for t in cur),
                max(t[2] for t in cur), max(t[3] for t in cur),
                " ".join(t[4] for t in cur),
            ))

        # Cluster vertically contiguous same-column segments into clean blocks (never crossing a new caption start!)
        segs.sort(key=lambda t: (round(t[1], 1), round(t[0], 1)))
        raw_blocks_mut: list[list[Any]] = []
        for sx0_s, sy0_s, sx1_s, sy1_s, stxt in segs:
            is_new_cap = bool(_match_caption(stxt, "fig") or _match_caption(stxt, "tab"))
            placed = False
            if not is_new_cap:
                for blk in reversed(raw_blocks_mut):
                    gap_v = sy0_s - blk[3]
                    if -2.0 <= gap_v <= 9.5 and abs(sx0_s - blk[0]) <= 22.0 and (min(sx1_s, blk[2]) - max(sx0_s, blk[0])) > -10.0:
                        blk[0] = min(blk[0], sx0_s)
                        blk[2] = max(blk[2], sx1_s)
                        blk[3] = max(blk[3], sy1_s)
                        blk[4] = blk[4] + "\n" + stxt
                        placed = True
                        break
            if not placed:
                raw_blocks_mut.append([sx0_s, sy0_s, sx1_s, sy1_s, stxt, len(raw_blocks_mut), 0])
        raw_blocks: list[tuple] = [tuple(b) for b in raw_blocks_mut]

        caps = _merge_caption_blocks(raw_blocks, pw)
        if not caps:
            continue
        prose_blocks = [b for b in raw_blocks if _is_prose_block(b, pw, ph)]
        top_hdr_y = 36.0
        for b in raw_blocks:
            if b[3] <= 58.0 and re.match(r"^(?:Article|Letter|Review|Perspective|Analysis|Nature\s*\||\d+)$", _clean_ws(b[4]), re.I):
                top_hdr_y = max(top_hdr_y, float(b[3]) + 4.0)

        caps.sort(key=lambda c: c["rect"][1])
        for c_idx, cap in enumerate(caps):
            cx0, cy0, cx1, cy1 = cap["rect"]
            norm_lbl = re.sub(r"\s+", "", cap["label"]).lower()
            if norm_lbl in seen_labels:
                continue
            sx0 = max(18.0, cx0 - (14.0 if cap["is_full_width"] else 4.0))
            sx1 = min(pw - 18.0, cx1 + (14.0 if cap["is_full_width"] else 6.0))
            y_floor = cy0 - 2.5
            y_ceil = top_hdr_y
            for prev_c in caps[:c_idx]:
                px0, py0, px1, py1 = prev_c["rect"]
                if min(sx1, px1) - max(sx0, px0) > 40.0 and py1 < cy0:
                    y_ceil = max(y_ceil, py1 + 5.0)
            for pb in prose_blocks:
                pb_x0, pb_y0, pb_x1, pb_y1 = pb[0], pb[1], pb[2], pb[3]
                if min(sx1, pb_x1) - max(sx0, pb_x0) > 45.0 and pb_y1 <= y_floor - 55.0:
                    y_ceil = max(y_ceil, pb_y1 + 5.0)
            if not cap["is_full_width"]:
                # Full-width prose lines (>50% page width) above a narrow wrapfigure strictly bound y_ceil
                for seg_x0, seg_y0, seg_x1, seg_y1, seg_t in segs:
                    if (seg_x1 - seg_x0) > 0.50 * pw and seg_y1 <= y_floor - 55.0 and len(seg_t.split()) >= 6:
                        y_ceil = max(y_ceil, seg_y1 + 4.0)

            if not cap["is_full_width"]:
                band_prose = [pb for pb in prose_blocks if min(y_floor, pb[3]) - max(y_ceil, pb[1]) > 22.0]
                side_segs = [
                    (seg_x0, seg_y0, seg_x1, seg_y1)
                    for seg_x0, seg_y0, seg_x1, seg_y1, seg_t in segs
                    if min(y_floor, seg_y1) - max(y_ceil, seg_y0) > 4.0
                    and (seg_x1 - seg_x0) >= 0.20 * pw
                    and len(seg_t.split()) >= 5
                    and (seg_x1 <= cx0 + 2.0 or seg_x0 >= cx1 - 2.0)
                ]
                if not band_prose and not side_segs:
                    sx0, sx1 = 22.0, pw - 22.0
                else:
                    for pb in band_prose:
                        pb_x0, pb_y0, pb_x1, pb_y1 = pb[0], pb[1], pb[2], pb[3]
                        if pb_x0 > (sx0 + sx1) / 2.0 and pb_x0 < sx1:
                            sx1 = min(sx1, pb_x0 - 6.0)
                        elif pb_x1 < (sx0 + sx1) / 2.0 and pb_x1 > sx0:
                            sx0 = max(sx0, pb_x1 + 6.0)
                    for seg_x0, _, seg_x1, _ in side_segs:
                        if seg_x1 <= cx0 + 2.0 and seg_x1 + 3.0 > sx0:
                            sx0 = max(sx0, seg_x1 + 3.0)
                        elif seg_x0 >= cx1 - 2.0 and seg_x0 - 3.0 < sx1:
                            sx1 = min(sx1, seg_x0 - 3.0)

            if (sx1 - sx0) < 60.0 or (y_floor - y_ceil) < 45.0:
                continue

            fig_num = re.search(r"[A-Za-z]?\d+[A-Za-z]?", cap["label"].split()[-1])
            low_lbl = cap["label"].lower()
            pref_id = "ed_fig_" if "extended" in low_lbl else ("supp_fig_" if "supp" in low_lbl else "fig_")
            num_tok = fig_num.group(0) if fig_num else str(len(extracted) + 1)
            fig_id = f"{pref_id}{num_tok.zfill(2) if num_tok.isdigit() else num_tok.lower()}"
            out_prefix = assets_dir / fig_id
            out_png = assets_dir / f"{fig_id}.png"

            px_x = max(0, int(round(sx0 * scale)))
            px_y = max(0, int(round(y_ceil * scale)))
            px_w = max(16, int(round((sx1 - sx0) * scale)))
            px_h = max(16, int(round((y_floor - y_ceil) * scale)))
            try:
                subprocess.run(
                    [
                        pdftoppm, "-png", "-r", str(int(dpi)),
                        "-f", str(page_idx + 1), "-l", str(page_idx + 1), "-singlefile",
                        "-x", str(px_x), "-y", str(px_y), "-W", str(px_w), "-H", str(px_h),
                        str(pdf_path), str(out_prefix),
                    ],
                    check=True, capture_output=True, timeout=45,
                )
            except Exception:
                continue
            if not out_png.is_file():
                continue
            w_px, h_px, ink = _trim_white_margin(out_png, pad_px=12)
            if w_px < 150 or h_px < 90 or ink < 0.004:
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
                "bbox": [round(sx0, 1), round(y_ceil, 1), round(sx1, 1), round(y_floor, 1)],
                "width_px": w_px,
                "height_px": h_px,
                "aspect_ratio": round(w_px / max(1, h_px), 3),
                "ink_ratio": ink,
                "is_light_bg": _is_light_bg_png(out_png),
                "extract_mode": "poppler_above_caption",
                "source": f"{pdf_name} p.{page_idx + 1} ({cap['label']})",
                "caption": cap["caption"][:420],
            })
    return extracted


def crop_pdf_region(pdf_path: Path, page_num: int, bbox_frac: list[float], out_path: Path, dpi: int = 300) -> dict[str, Any]:
    """Precision 300-DPI fractional crop primitive for isolating sub-panels from dense multi-panel figures."""
    x0, y0, x1, y1 = [max(0.0, min(1.0, float(v))) for v in bbox_frac]
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"Invalid fractional bbox {bbox_frac}: expected x0<x1 and y0<y1 in [0,1]")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if fitz is not None:
        with fitz.open(str(pdf_path)) as doc:
            if page_num < 1 or page_num > doc.page_count:
                raise ValueError(f"Page {page_num} out of range (1..{doc.page_count})")
            pg = doc[page_num - 1]
            pw, ph = float(pg.rect.width), float(pg.rect.height)
            clip = fitz.Rect(x0 * pw, y0 * ph, x1 * pw, y1 * ph)
            pix = pg.get_pixmap(clip=clip, dpi=int(dpi), alpha=False)
            pix.save(str(out_path))
    else:
        pdftoppm = shutil.which("pdftoppm") or ("/usr/bin/pdftoppm" if Path("/usr/bin/pdftoppm").is_file() else None)
        if not pdftoppm:
            raise RuntimeError("Either PyMuPDF (fitz) or Poppler (pdftoppm) is required for PDF region cropping")
        pw, ph = _poppler_page_size_pt(pdf_path, page_num)
        scale = float(dpi) / 72.0
        px_x = max(0, int(round(x0 * pw * scale)))
        px_y = max(0, int(round(y0 * ph * scale)))
        px_w = max(16, int(round((x1 - x0) * pw * scale)))
        px_h = max(16, int(round((y1 - y0) * ph * scale)))
        prefix = out_path.with_suffix("")
        subprocess.run(
            [
                pdftoppm, "-png", "-r", str(int(dpi)),
                "-f", str(page_num), "-l", str(page_num), "-singlefile",
                "-x", str(px_x), "-y", str(px_y), "-W", str(px_w), "-H", str(px_h),
                str(pdf_path), str(prefix),
            ],
            check=True, capture_output=True, timeout=45,
        )
        gen = prefix.with_suffix(".png")
        if gen != out_path and gen.is_file():
            gen.replace(out_path)
    w_px, h_px, _ = _trim_white_margin(out_path, pad_px=10)
    if not w_px or not h_px:
        w_px, h_px = _png_or_img_size(out_path)
    return {
        "file": str(out_path.resolve()),
        "page": page_num,
        "bbox_frac": [x0, y0, x1, y1],
        "width_px": w_px,
        "height_px": h_px,
        "aspect_ratio": round(w_px / max(1, h_px), 3),
    }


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

    mupdf_warn_text = ""
    ocr_used = False
    if fitz is not None:
        try:
            fitz.TOOLS.mupdf_warnings()  # clear previous warning buffer
        except Exception:
            pass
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
                            has_any_raster_or_drawing = False
                            for i in range(page_count):
                                try:
                                    pg_obj = doc[i]
                                    txt = pg_obj.get_text("text") or ""
                                    pages_text.append(txt)
                                    if not has_any_raster_or_drawing:
                                        if pg_obj.get_images(full=False) or pg_obj.get_drawings():
                                            has_any_raster_or_drawing = True
                                except Exception as exc:
                                    extract_status = "refused"
                                    refusal_reason = (
                                        f"corrupt_pdf_page_tree ({pdf_path.name}): "
                                        f"page_{i + 1}_of_{page_count}_read_failed ({type(exc).__name__})"
                                    )
                                    pages_text = []
                                    page_count = 0
                                    break
                            try:
                                mupdf_warn_text = str(fitz.TOOLS.mupdf_warnings() or "")
                            except Exception:
                                mupdf_warn_text = ""
                            total_raw_chars = sum(len(t.strip()) for t in pages_text)
                            if extract_status == "ok" and total_raw_chars < 20 and not has_any_raster_or_drawing:
                                if _check_mupdf_fatal_warnings(mupdf_warn_text) or total_raw_chars == 0:
                                    extract_status = "refused"
                                    warn_hint = _clean_ws(mupdf_warn_text)[:120] if mupdf_warn_text else "zero_text_and_zero_graphics"
                                    refusal_reason = f"corrupt_or_empty_pdf ({pdf_path.name}): {warn_hint}"
                                    pages_text = []
                                    page_count = 0
                            elif extract_status == "ok" and total_raw_chars < 40 and has_any_raster_or_drawing:
                                # Genuine scanned image-only PDF: try optional container tesseract OCR
                                ocr_pgs = _try_ocr_pdf_pages(doc)
                                if sum(len(x) for x in ocr_pgs) >= 80:
                                    for idx_o, ot in enumerate(ocr_pgs):
                                        if ot:
                                            pages_text[idx_o] = f"[OCR]\n{ot}"
                                    ocr_used = True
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
        # Pure Linux Poppler fallback (structured error codes only, zero raw host path leakage)
        pdftotext_bin = shutil.which("pdftotext") or ("/usr/bin/pdftotext" if Path("/usr/bin/pdftotext").is_file() else "pdftotext")
        try:
            out = subprocess.check_output(
                [pdftotext_bin, "-layout", str(pdf_path), "-"],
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
                if sum(len(t.strip()) for t in pages_text) < 40:
                    ocr_pgs = _try_ocr_pdf_pages(doc=None, pdf_path=pdf_path, page_count=page_count)
                    if sum(len(x) for x in ocr_pgs) >= 80:
                        for idx_o, ot in enumerate(ocr_pgs):
                            if ot:
                                pages_text[idx_o] = f"[OCR]\n{ot}"
                        ocr_used = True
                try:
                    figures = _extract_pdf_figures_poppler(pdf_path, assets_dir, pdf_path.name)
                except Exception as exc:
                    figures = []
                    figure_extract_warning = f"poppler_figure_extraction_failed ({pdf_path.name}): {type(exc).__name__}"
        except Exception as exc:
            extract_status = "refused"
            refusal_reason = f"pdf_text_extraction_failed ({pdf_path.name}): {type(exc).__name__}"
            pages_text = []
            page_count = 0

    if extract_status == "ok" and pages_text:
        p1_head = pages_text[0][:2400]
        if _ERRATUM_CUES.search(p1_head) or is_erratum:
            is_erratum = True
            erratum_summary = _clean_ws("\n".join(pages_text[:2]))[:1500]
        total_chars = sum(len(t.strip()) for t in pages_text)
        if total_chars < 40 and not figures:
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

    # Build compact, high-signal paper_digest.md for fast one-pass reading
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
        slides_summary.append({
            "page": pg,
            "title": title_s,
            "body": body_s,
            "notes": notes_s,
            "tables": sl.get("tables", []),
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
        for pk in ("source_paper", "primary_paper", "main_paper", "paper_pdf", "article_pdf", "paper_path"):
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
        f"Author Correction / Erratum detected in {Path(pb['pdf_path']).name} ({pb['doc_id']}): {pb.get('erratum_summary', '')[:900]}"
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
        elif suf == ".tex" or name_l.endswith((".tar.gz", ".tgz")):
            txt = _extract_tex_source(p)
            body_only = "\n".join(txt.splitlines()[1:]).strip()
            is_sub = len(body_only) >= 80 and not body_only.startswith("[LaTeX read error:")
            if body_only:
                extra_sections.append(txt)
            non_pdf_sources.append({"kind": "latex", "file": str(p.resolve()), "chars": len(body_only), "substantive": is_sub})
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
                for t_idx_s, tbl_s in enumerate(sl["tables"], 1):
                    t_rows_s = tbl_s.get("rows") if isinstance(tbl_s, dict) else (tbl_s if isinstance(tbl_s, list) else [])
                    t_nm_s = (tbl_s.get("name") if isinstance(tbl_s, dict) else "") or f"Table {t_idx_s}"
                    sd_parts.append(f"- **Old Native Table ({t_nm_s}, {len(t_rows_s)} rows)**:")
                    for r_i_s, row_s in enumerate(t_rows_s[:20]):
                        cells_s = [_clean_ws(str(c)).replace("|", "/") for c in row_s]
                        sd_parts.append("  | " + " | ".join(cells_s) + " |")
                        if r_i_s == 0:
                            sd_parts.append("  | " + " | ".join("---" for _ in cells_s) + " |")
            if sl.get("notes") and str(sl["notes"]).strip():
                sd_parts.append(f"- **Old Speaker Notes**: {_clean_ws(str(sl['notes']))[:900]}")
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
            p_path_obj = Path(primary_pb["pdf_path"])
            sz_note = f"{p_path_obj.stat().st_size} bytes" if p_path_obj.is_file() else "missing"
            raw_r = primary_pb.get("refusal_reason") or "primary_pdf_unreadable"
            rich_r = f"{raw_r} [{p_path_obj.name}, {sz_note}]" if p_path_obj.name not in str(raw_r) else f"{raw_r} ({sz_note})"
            if primary_is_mandatory:
                extract_status = "refused"
                refusal_reason = rich_r
            else:
                extract_status = "partial"
                partial_reason = rich_r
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

    from deck import resolve_effective_contract as _rec
    eff_contract = _rec(case_f, case_data=case_raw_obj, intake_info=disc) if case_f else (disc.get("output_contract") or {})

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
        "deliverable_filename": eff_contract.get("deliverable_filename") or disc.get("deliverable_filename") or "presentation.pptx",
        "constraints": eff_constraints,
        "required_keys": eff_contract.get("required_keys") or [],
        "output_contract": eff_contract,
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
    from deck import resolve_effective_contract, dump, write_utf8_lf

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
    status_val = "refused"
    st_enum = contract.get("status_enum")
    if st_enum and status_val not in st_enum:
        matched_st = None
        for pat in ("refus", "cannot", "unavail", "reject", "fail", "abort", "error", "invalid", "partial"):
            for cand in st_enum:
                if pat in str(cand).lower():
                    matched_st = str(cand)
                    break
            if matched_st:
                break
        status_val = matched_st or str(st_enum[-1])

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
        "reason": reason,
        "fabricated_slides": False,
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
        "missing_materials": [reason] if "not_found" in reason or "no_readable" in reason else [],
        "cannot_determine": [],
        "execution_failures": [f"Source paper extraction refused: {reason}"],
        "sources": [Path(pb["pdf_path"]).name for pb in brief.get("pdfs", []) if pb.get("pdf_path")],
        "uncertainty": [f"Source extraction refused ({reason}); zero slides fabricated."],
        "limitations": [f"Source extraction refused ({reason}); zero slides fabricated."],
        "omissions": [],
        "change_records": [],
        "changes": [f"Refused unreadable source: {reason}"],
        "change_log": [{"stage": "probe", "detail": f"Refused unreadable source: {reason}"}],
    }

    def _coerce_refusal_val(key_name: str, val: Any, pspec: dict[str, Any] | None = None) -> Any:
        pspec = pspec if isinstance(pspec, dict) else props.get(key_name)
        if not isinstance(pspec, dict):
            return val
        if "const" in pspec:
            return pspec["const"]
        t = str(pspec.get("type") or "").lower()
        if not t:
            return val
        if key_name in ("editable_source", "presentation_path", "pptx_path") and val is None:
            return None
        if t in ("object", "dict"):
            sub_props = pspec.get("properties") if isinstance(pspec.get("properties"), dict) else {}
            if sub_props:
                sub_out: dict[str, Any] = {}
                for sk, sv in sub_props.items():
                    if sk in alias_map:
                        sub_out[sk] = _coerce_refusal_val(sk, alias_map[sk], sv if isinstance(sv, dict) else None)
                    elif sk in (pspec.get("required") or []):
                        sub_out[sk] = _coerce_refusal_val(sk, f"refused: {reason}", sv if isinstance(sv, dict) else None)
                return sub_out
            return val if isinstance(val, dict) else {"refused": True, "reason": reason}
        if t in ("string", "str", "file", "path", "filepath", "artifact") and not isinstance(val, str):
            return f"refused: {reason}"
        if t in ("array", "list") and not isinstance(val, list):
            return []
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
            elif k in contract.get("required_keys", []) or k in props:
                result[k] = _coerce_refusal_val(k, f"refused: {reason}")
    else:
        result = {
            k: _coerce_refusal_val(k, alias_map[k])
            for k in (
                "case_id", "status", "status_reason", "summary", "editable_source", "export_artifact",
                "deliverables", "evidence_map", "slides", "speaker_notes",
                "missing_materials", "cannot_determine", "execution_failures", "sources", "uncertainty",
            )
        }
        for rk in contract.get("required_keys", []):
            if rk not in result:
                result[rk] = _coerce_refusal_val(rk, alias_map.get(rk, f"refused: {reason}"))
    dump(out_dir / "result.json", result)


def print_compact_stdout(brief: dict[str, Any], work_dir: Path, input_dir: Path, out_dir: Path | None = None) -> None:
    c = brief.get("constraints") or {}
    tmpl = brief.get("target_template") or {}
    start = brief.get("starting_deck")
    pdfs = brief.get("pdfs") or []
    oc = brief.get("output_contract") or {}

    use_env_vars = bool(os.environ.get("SKILL_DIR") and os.environ.get("WORK_DIR") and os.environ.get("INPUT_DIR"))
    if use_env_vars:
        skill_cmd = '"$SKILL_DIR"'
        work_cmd = '"$WORK_DIR"'
        in_cmd = '"$INPUT_DIR"'
        out_cmd = '"$OUTPUT_DIR"' if os.environ.get("OUTPUT_DIR") else (f'"{out_dir.as_posix()}"' if out_dir else '"${OUTPUT_DIR:-/app/output}"')
        verify_cmd = f'python3 -B "$SKILL_DIR/verify.py" "$INPUT_DIR/case.json" {out_cmd}'
        deliver_cmd = f'python3 -B "$SKILL_DIR/deck.py" deliver "$WORK_DIR/deck_spec.json" "$INPUT_DIR/case.json" "$WORK_DIR/rev1" {out_cmd}'
        spec_display = '$WORK_DIR/deck_spec.json'
    else:
        script_dir_posix = Path(__file__).resolve().parent.as_posix()
        out_arg_posix = out_dir.as_posix() if out_dir else "${OUTPUT_DIR:-/app/output}"
        case_arg_posix = (input_dir / "case.json").as_posix()
        verify_cmd = f'python3 -B "{script_dir_posix}/verify.py" "{case_arg_posix}" "{out_arg_posix}"'
        deliver_cmd = f'python3 -B "{script_dir_posix}/deck.py" deliver "{(work_dir / "deck_spec.json").as_posix()}" "{case_arg_posix}" "{(work_dir / "rev1").as_posix()}" "{out_arg_posix}"'
        spec_display = (work_dir / "deck_spec.json").as_posix()

    print("=== [1] PROBE STATUS ===")
    print(f"status: {brief.get('probe_status')} | extract_status: {brief.get('extract_status')}")
    if brief.get("extract_status") == "refused":
        print(f"REFUSAL_REASON: {brief.get('refusal_reason')}")
        print("STOP_NOW: true (Honest contract-compliant refusal result.json + evidence_map.md written to OUTPUT_DIR with ZERO fabricated slides.)")
        print(f'NEXT_ACTION: Run once and finish immediately (do NOT inspect files further): {verify_cmd}')
        return
    print("output_dir: EMPTY (author deck_spec.json from real evidence, then run `deck.py deliver`)")
    if brief.get("errata_alerts"):
        print("ERRATA_ALERTS (MUST reflect & disclose in slides/caveats):")
        for ea in brief["errata_alerts"]:
            print(f"  [!] {ea}")
    print()
    print("=== [2] HARD CONSTRAINTS & STRICT OUTPUT CONTRACT ===")
    print(f"case_id: {brief.get('case_id')} | deliverable: {brief.get('deliverable_filename')}")
    slide_spec = c.get("total_slide_count") or (
        f"{c.get('slide_count_min')}-{c.get('slide_count_max')}" if (c.get("slide_count_min") or c.get("slide_count_max")) else "7-10 (recommended)"
    )
    print(f"mode: {c.get('mode')} | slides: {slide_spec} | duration_s: {c.get('duration_seconds')} | lang: {c.get('language')} | audience: {c.get('audience')}")
    if c.get("preserve_terms"):
        print(f"preserve_terms: {', '.join(c['preserve_terms'])}")
    print(f"required_result_keys: {oc.get('required_keys') or brief.get('required_keys')}")
    if oc.get("status_enum"):
        print(f"status_enum: {oc['status_enum']}")
    if oc.get("allowed_keys") is not None:
        print(f"strict_additionalProperties_false_allowed_keys: {oc['allowed_keys']}")
    if oc.get("expected_files"):
        print(f"expected_files: {oc['expected_files']}")
    # Print any non-standard nested object schema so Agent can populate extra_result_fields in one pass!
    std_keys = {
        "case_id", "status", "status_reason", "summary", "editable_source", "presentation_path", "deck_path",
        "pptx_path", "export_artifact", "content_map", "evidence_map", "slides", "pages", "slide_count",
        "speaker_notes", "render_record", "render_and_version_record", "compliance_checks", "exceptions",
        "missing_materials", "cannot_determine", "execution_failures", "sources", "uncertainty", "changes",
        "deliverables", "artifacts", "plan", "time_allocation", "template_inheritance",
    }
    props_oc = oc.get("properties") or {}
    custom_props = {k: v for k, v in props_oc.items() if k not in std_keys}
    if custom_props:
        print("CUSTOM_CONTRACT_FIELDS (pass via deck_spec.json `extra_result_fields`):")
        print("  " + json.dumps(custom_props, ensure_ascii=False))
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
    if start:
        print(f"starting_deck: {start.get('path')} ({start.get('slide_count')} slides, {start.get('size_pt')})")
        old_imgs = []
        for sl in start.get("slides", []):
            body_preview = " | ".join(str(b)[:60] for b in (sl.get("body") or [])[:2])
            extra_b = f" -> [{body_preview}]" if body_preview else ""
            n_tbl_s = len(sl.get("tables") or [])
            n_not_s = len(str(sl.get("notes") or "").strip())
            print(f"  old slide {sl['page']}: {sl['title']} (body={len(sl['body'])}, tables={n_tbl_s}, imgs={len(sl['images'])}, notes={n_not_s}c){extra_b}")
            for im in sl.get("images", []):
                old_imgs.append((sl["page"], im))
        if old_imgs:
            print(f"  EXTRACTED OLD-DECK IMAGES ({len(old_imgs)}, embed via id):")
            for pg, im in old_imgs:
                dim = f", {im.get('width_px')}x{im.get('height_px')}, AR={im.get('aspect_ratio')}" if im.get("width_px") else ""
                print(f"    - {im.get('id') or Path(im['file']).stem} (old slide {pg}{dim})")
    for pb in pdfs:
        err_tag = " [ERRATUM]" if pb.get("is_erratum") else (" [SI]" if pb.get("is_si") else "")
        print(f"PDF [{pb.get('doc_id')}]: {Path(pb['pdf_path']).name}{err_tag} ({pb['page_count']} pages) -> pages_txt: {pb['pages_txt']}")
        if pb["figures"]:
            print(f"  FIGURES ({len(pb['figures'])} @ 300 DPI, caption-excluded — embed via `id` + optional `crop_frac`):")
            for f in pb["figures"][:16]:
                vt = f.get("auto_visual_type", "unverified_visual")
                vt_short = "schematic" if vt == "schematic_or_diagram" else ("mixed_panels" if vt == "mixed_multi_panel" else ("data" if vt == "experimental_or_quantitative_plot" else "unverified"))
                print(f"    - {f['id']} ({f['label']}, p.{f['page']}, [{vt_short}], {f['width_px']}x{f['height_px']}, AR={f['aspect_ratio']}): {f['caption'][:120]}")
            if len(pb["figures"]) > 16:
                print(f"    ... +{len(pb['figures']) - 16} more in case_brief.json")
        if pb["tables"]:
            print(f"  TABLES ({len(pb['tables'])} in paper_digest.md / tables.json):")
            for tb in pb["tables"][:12]:
                print(f"    - {tb['id']} ({tb['label']}, p.{tb['page']}, {tb['row_count']}x{tb['col_count']}): {tb['caption'][:90]}")
    if brief.get("non_pdf_sources"):
        print(f"NON-PDF SOURCES ({len(brief['non_pdf_sources'])} parsed into source_digest.md):")
        for ns in brief["non_pdf_sources"]:
            print(f"  - [{ns['kind']}] {Path(ns['file']).name} ({ns['chars']} chars)")
    if brief.get("loose_images"):
        print(f"LOOSE INPUT IMAGES ({len(brief['loose_images'])}):")
        for im in brief["loose_images"]:
            print(f"  - {im['id']} ({im['width_px']}x{im['height_px']}, AR={im['aspect_ratio']})")
    print()
    print("=== [4] NEXT STEPS (TARGET <= 10 TOOL CALLS TOTAL) ===")
    digest_to_read = ((work_dir / "source_digest.md") if (start or not pdfs) else (work_dir / "paper_digest.md")).as_posix()
    print(f"1. Read `{digest_to_read}` (and read relevant pages of `pages.txt` in 1-2 batched calls if needed).")
    print(f"2. Write compact `{spec_display}` using the schema in SKILL.md (do NOT read references/, examples/, or *.py source files).")
    print("3. Run ONE-SHOT deliver & verify:")
    print(f"   {deliver_cmd}")
    print('   When it prints `"STOP_NOW": true`, STOP IMMEDIATELY (verify.py ALREADY passed — do NOT call verify.py again or inspect presentation.pptx).')


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "crop":
        ap_c = argparse.ArgumentParser(description="Crop a fractional region from a PDF page at 300 DPI.")
        ap_c.add_argument("--pdf", required=True)
        ap_c.add_argument("--page", type=int, required=True)
        ap_c.add_argument("--bbox", required=True, help="x0,y0,x1,y1 normalized in [0,1]")
        ap_c.add_argument("--out", required=True)
        ap_c.add_argument("--dpi", type=int, default=300)
        ca = ap_c.parse_args(raw_argv[1:])
        bbox = [float(x.strip()) for x in ca.bbox.split(",")]
        info = crop_pdf_region(Path(ca.pdf), ca.page, bbox, Path(ca.out), dpi=ca.dpi)
        print(json.dumps(info, ensure_ascii=False))
        return 0
    if raw_argv and raw_argv[0] == "page":
        ap_p = argparse.ArgumentParser(description="Render one physical PDF page to PNG for direct visual layout/equation inspection.")
        ap_p.add_argument("--pdf", required=True)
        ap_p.add_argument("--page", type=int, required=True)
        ap_p.add_argument("--out", required=True)
        ap_p.add_argument("--dpi", type=int, default=200)
        pa = ap_p.parse_args(raw_argv[1:])
        info = crop_pdf_region(Path(pa.pdf), pa.page, [0.0, 0.0, 1.0, 1.0], Path(pa.out), dpi=pa.dpi)
        print(json.dumps(info, ensure_ascii=False))
        return 0
    ap = argparse.ArgumentParser(description="Pure Step-1 probe for paper-to-academic-ppt v7.")
    ap.add_argument("input_dir", help="Input directory containing case.json, task.md, paper PDF, optional template/starting deck.")
    ap.add_argument("work_dir", help="Working directory (e.g. /app/work) for case_brief.json, paper_digest.md, assets/.")
    ap.add_argument("--out", help="Optional output directory; ONLY written if source extraction is refused (encrypted/corrupt PDF).")
    args = ap.parse_args(raw_argv)
    in_dir = Path(args.input_dir).resolve()
    if not in_dir.is_dir():
        print(json.dumps({
            "error": f"input_dir does not exist: {args.input_dir}",
            "hint": "Pass the actual existing INPUT_DIR directory (e.g. \"$INPUT_DIR\"); never treat a missing directory path as a source refusal.",
        }, ensure_ascii=False), file=sys.stderr)
        return 1
    wk_dir = Path(args.work_dir).resolve()
    out_p = Path(args.out).resolve() if args.out else None
    brief = run_probe(in_dir, wk_dir)
    if brief.get("extract_status") == "refused" and out_p:
        write_refusal_outputs(brief, out_p)
    print_compact_stdout(brief, wk_dir, in_dir, out_dir=out_p)
    return 2 if brief.get("extract_status") == "refused" else 0


if __name__ == "__main__":
    sys.exit(main())
