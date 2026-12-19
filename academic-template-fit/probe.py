#!/usr/bin/env python3
"""probe.py — Pure Step-1 Intelligence Extractor for academic-template-fit (v5).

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
    r"^\s*(Fig(?:ure)?\.?\s*\d+[A-Za-z]?)\s*(?:([:.\-–—|｜│])\s*(.+)|\s+([A-Z][^\n]{6,}))",
    re.DOTALL,
)
TAB_CAP_RE = re.compile(
    r"^\s*(Table\s*\d+[A-Za-z]?)\s*(?:([:.\-–—|｜│])\s*(.+)|\s+([A-Z][^\n]{6,}))",
    re.DOTALL,
)
PROSE_VERB_START_RE = re.compile(
    r"^(?:shows?|depicts?|illustrates?|presents?|compares?|summarizes?|lists?|gives?|displays?|demonstrates?|confirms?|reveals?|indicates?|suggests?|is|are|was|were|has|have|can|also)\b",
    re.IGNORECASE,
)
QUANT_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|mA\s*cm|mV|V\s*vs|kJ|eV|nm|µm|um|ms|min|h\b|hours?|days?|×|x\b|fold|K\b|°C|pH|pD|M\b|mM)|"
    r"\b(?:KIE|FE|TOF|TON|RMSE|ACC|R2|R²|p\s*[<≤=]\s*0\.\d+|Tafel)\b)",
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
        w, h = image_size(img_path.read_bytes())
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


def _extract_pdf_figures(doc: Any, assets_dir: Path, pdf_name: str) -> list[dict[str, Any]]:
    """Caption-anchored vector+raster 300-DPI figure extractor (strictly caption-excluded)."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[dict[str, Any]] = []
    seen_labels: set[str] = set()

    for page_idx in range(doc.page_count):
        page = doc[page_idx]
        pw, ph = float(page.rect.width), float(page.rect.height)
        raw_blocks = page.get_text("blocks")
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
        try:
            for dr in page.get_drawings():
                r = dr.get("rect")
                if r is None:
                    continue
                if r.width > 0.95 * pw and r.height > 0.90 * ph:
                    continue
                if r.width < 1.0 and r.height < 1.0:
                    continue
                # Ignore Science/Nature 3-col vertical separator rules & full-width horizontal header/footer rules
                if (r.width <= 3.0 and r.height >= 120.0) or (r.height <= 3.0 and r.width >= 0.60 * pw):
                    continue
                # Ignore running page header/footer hairlines
                if r.y1 < 32 or r.y0 > ph - 32:
                    continue
                draw_rects.append((float(r.x0), float(r.y0), float(r.x1), float(r.y1)))
        except Exception:
            pass

        prose_blocks = [b for b in raw_blocks if len(b) >= 5 and isinstance(b[4], str) and _is_prose_block(b, pw, ph)]
        short_text_blocks = [
            b for b in raw_blocks
            if len(b) >= 5 and isinstance(b[4], str) and _clean_ws(b[4])
            and not _is_prose_block(b, pw, ph)
            and not _match_caption(b[4], "fig")
            and not _match_caption(b[4], "tab")
            and b[1] >= 32 and b[3] <= ph - 30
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
                fx0, fy0, fx1, fy1 = max(20.0, cx0 - 8.0), max(34.0, cy0 - 8.0), min(pw - 20.0, cx1 + 8.0), min(ph - 34.0, cy1 + 8.0)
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

                y_ceil = 34.0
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
                    by0 = max(34.0, cy0 - 140.0)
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

            fig_num = re.search(r"\d+[A-Za-z]?", cap["label"])
            fig_id = f"fig_{fig_num.group(0).zfill(2) if fig_num and fig_num.group(0).isdigit() else (fig_num.group(0) if fig_num else len(extracted)+1)}"
            out_png = assets_dir / f"{fig_id}.png"
            pix = page.get_pixmap(clip=fitz.Rect(clip_x0, clip_y0, clip_x1, clip_y1), dpi=300, alpha=False)
            pix.save(str(out_png))
            w_px, h_px, ink = _trim_white_margin(out_png, pad_px=12)
            if w_px < 150 or h_px < 90 or ink < 0.006:
                out_png.unlink(missing_ok=True)
                continue

            seen_labels.add(norm_lbl)
            extracted.append({
                "id": fig_id,
                "label": cap["label"],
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
    return [[r[1][c] for c in keep_c] for r in grouped if any(r[1][c] for c in keep_c)]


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
            # Reject 2-column prose paragraphs pretending to be a table
            non_empty_cells = [c for r in clean_rows for c in r if c]
            avg_cell_len = sum(len(c) for c in non_empty_cells) / max(1, len(non_empty_cells))
            if avg_cell_len > 95:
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

    if fitz is not None:
        doc = fitz.open(str(pdf_path))
        page_count = doc.page_count
        for i in range(page_count):
            txt = doc[i].get_text("text") or ""
            pages_text.append(txt)
        figures = _extract_pdf_figures(doc, assets_dir, pdf_path.name)
        tables = _extract_pdf_tables(doc, pdf_path.name, figures=figures)
        doc.close()
    else:
        # Fallback to pdftotext
        try:
            out = subprocess.check_output(["pdftotext", "-layout", str(pdf_path), "-"], text=True, encoding="utf-8", errors="replace")
            pages_text = out.split("\x0c")
            if pages_text and not pages_text[-1].strip():
                pages_text.pop()
            page_count = len(pages_text)
        except Exception as e:
            pages_text = [f"[PDF text extraction failed: {e}]"]
            page_count = 1

    # Namespace figure/table IDs cleanly when multiple PDFs are present
    for f in figures:
        local_id = str(f["id"])
        f["local_id"] = local_id
        f["doc_id"] = doc_id or "doc_001"
        f["rel_file"] = f"{rel_asset_prefix}/{Path(f['file']).name}"
        if doc_id:
            f["id"] = f"{doc_id}:{local_id}"
    for tb in tables:
        local_tid = str(tb["id"])
        tb["local_id"] = local_tid
        tb["doc_id"] = doc_id or "doc_001"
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
        "## 1. Page 1 Header & Abstract (verbatim excerpt)",
    ]
    if pages_text:
        p1 = re.sub(r"\n{3,}", "\n\n", pages_text[0].strip())
        digest_lines.append(p1[:2400])

    digest_lines.extend(["", "## 2. Extracted Figures (ready-to-embed 300 DPI PNGs)"])
    if figures:
        for f in figures:
            digest_lines.append(
                f"- **{f['id']}** (`{f['label']}`, p.{f['page']}, {f['width_px']}×{f['height_px']} px, AR={f['aspect_ratio']}, light_bg={f['is_light_bg']}): `{f['file']}`"
            )
            digest_lines.append(f"  Caption: {f['caption']}")
            if f.get("embedded_rows"):
                digest_lines.append(f"  Embedded figure data rows (1-to-1 y-aligned from {f['label']} vector text):")
                for r in f["embedded_rows"][:24]:
                    digest_lines.append("    | " + " | ".join(r) + " |")
    else:
        digest_lines.append("- (No captioned figures auto-detected; inspect pages.txt or starting-deck assets.)")

    if tables:
        digest_lines.extend(["", "## 3. Extracted Tables (1-to-1 y-aligned rows; full tables saved in tables.json)"])
        for tb in tables:
            digest_lines.append(f"- **{tb['id']}** (`{tb['label']}`, p.{tb['page']}, {tb['row_count']}×{tb['col_count']}): {tb['caption']}")
            for r in tb["rows"][:24]:
                digest_lines.append("  | " + " | ".join(r) + " |")
            if len(tb["rows"]) > 24:
                digest_lines.append(f"  *(... {len(tb['rows']) - 24} more rows saved in full inside `tables.json`)*")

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
    return {
        "pdf_path": str(pdf_path.resolve()),
        "page_count": page_count,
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

    # Inspect target template deeply
    template_info: dict[str, Any] = {}
    if disc.get("target_template") and Path(disc["target_template"]).is_file():
        tp = Path(disc["target_template"])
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
            "size_pt": [round(W, 1), round(H, 1)],
            "aspect": "16:9" if (W / max(1.0, H)) >= 1.6 else "4:3",
            "is_dark": bool(m_first.get("is_dark", False)),
            "palette": palette,
            "narrow_4x3_placeholders_on_16x9": narrow_ph_warn,
            "layout_count": len(layouts_brief),
            "layouts": layouts_brief,
        }

    # Inspect starting deck if present
    starting_info = None
    if disc.get("starting_deck") and Path(disc["starting_deck"]).is_file():
        starting_info = extract_starting_deck_assets(Path(disc["starting_deck"]), work_dir)

    # Extract all PDFs (primary paper first; isolate per doc_id when >=2 PDFs so nothing ever overwrites!)
    pdf_bundles = []
    pdf_files = sorted(
        input_dir.rglob("*.pdf"),
        key=lambda p: (
            0 if any(tok in p.name.lower() for tok in ("paper", "main", "manuscript", "article")) else (
                2 if any(tok in p.name.lower() for tok in ("supp", "si_", "_si", "appendix")) else 1
            ),
            p.name.lower(),
        ),
    )
    multi_pdf = len(pdf_files) >= 2
    for idx_pdf, pdf_p in enumerate(pdf_files, 1):
        did = f"doc_{idx_pdf:03d}" if multi_pdf else None
        pb = extract_pdf_bundle(pdf_p, work_dir, doc_id=did)
        pb["doc_id"] = did or "doc_001"
        pdf_bundles.append(pb)

    # When multiple PDFs exist, write a combined top-level paper_digest.md (never overwriting doc_001 with doc_002!)
    if multi_pdf:
        combined_dig = []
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

    # Extract non-PDF scientific sources (.docx, .xml JATS, .csv/.tsv, .md/.txt beyond task.md)
    extra_sections: list[str] = []
    non_pdf_sources: list[dict[str, Any]] = []
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        suf = p.suffix.lower()
        name_l = p.name.lower()
        if suf == ".docx":
            txt = _extract_docx_text(p)
            extra_sections.append(txt)
            non_pdf_sources.append({"kind": "docx", "file": str(p.resolve()), "chars": len(txt)})
        elif suf == ".xml" and not name_l.endswith(".rels"):
            txt = _extract_xml_jats(p)
            extra_sections.append(txt)
            non_pdf_sources.append({"kind": "xml", "file": str(p.resolve()), "chars": len(txt)})
        elif suf in (".csv", ".tsv"):
            txt = _extract_csv_summary(p)
            extra_sections.append(txt)
            non_pdf_sources.append({"kind": "table", "file": str(p.resolve()), "chars": len(txt)})
        elif suf in (".md", ".txt") and name_l not in ("task.md", "readme.md"):
            raw = p.read_text(encoding="utf-8", errors="replace")[:5000]
            extra_sections.append(f"## Text Source: {p.name}\n{raw}")
            non_pdf_sources.append({"kind": "text", "file": str(p.resolve()), "chars": len(raw)})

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

    brief = {
        "probe_status": "PROBE_ONLY_NO_OUTPUT_WRITTEN",
        "case_id": disc.get("case_id"),
        "case_json": disc.get("case_file") or disc.get("case_json"),
        "deliverable_filename": disc.get("deliverable_filename") or "presentation.pptx",
        "constraints": disc.get("constraints") or {},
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
        "task_md_excerpt": task_text[:2000],
    }

    brief_path = work_dir / "case_brief.json"
    brief_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
    return brief


def print_compact_stdout(brief: dict[str, Any], work_dir: Path, input_dir: Path) -> None:
    c = brief.get("constraints") or {}
    tmpl = brief.get("target_template") or {}
    start = brief.get("starting_deck")
    pdfs = brief.get("pdfs") or []

    print("=== [1] PROBE STATUS ===")
    print("status: PROBE_ONLY_NO_OUTPUT_WRITTEN")
    print("output_dir: EMPTY (you MUST author deck_spec.json from real evidence, then run build -> finalize -> verify)")
    print(f"case_brief: {work_dir / 'case_brief.json'}")
    print()
    print("=== [2] HARD CONSTRAINTS & CONTRACT ===")
    print(f"case_id: {brief.get('case_id')} | deliverable: {brief.get('deliverable_filename')}")
    print(f"mode: {c.get('mode')} | slides: {c.get('total_slide_count')} | duration_s: {c.get('duration_seconds')} | lang: {c.get('language')} | audience: {c.get('audience')}")
    if c.get("preserve_terms"):
        print(f"preserve_terms: {', '.join(c['preserve_terms'])}")
    print(f"required_result_keys: {brief.get('required_keys')}")
    for wo in brief.get("workorders", []):
        arc = (wo.get("content") or {}).get("required_arc") or []
        if arc:
            print("required_arc:")
            for item in arc[:12]:
                print(f"  - {item}")
    print()
    print("=== [3] TEMPLATE, STARTING DECK & EXTRACTED ASSETS ===")
    if tmpl:
        pal = tmpl.get("palette") or {}
        print(
            f"target_template: {tmpl.get('path')} | {tmpl.get('aspect')} {tmpl.get('size_pt')} | "
            f"{'DARK' if tmpl.get('is_dark') else 'LIGHT'} | bg={pal.get('bg')} accent1={pal.get('accent1')} accent2={pal.get('accent2')} | "
            f"layouts={tmpl.get('layout_count')}"
        )
        if tmpl.get("narrow_4x3_placeholders_on_16x9"):
            print("  [AUTO-FIX ENABLED] Template has narrow 4:3 placeholders on 16:9 canvas -> build.py auto-expands visual components cleanly to full 16:9 width while keeping 100% SHA-256 master fidelity.")
    if start:
        print(f"starting_deck: {start.get('path')} ({start.get('slide_count')} slides, {start.get('size_pt')})")
        old_imgs = []
        for sl in start.get("slides", []):
            print(f"  old slide {sl['page']}: {sl['title']} (body lines={len(sl['body'])}, imgs={len(sl['images'])})")
            for im in sl.get("images", []):
                old_imgs.append((sl["page"], im))
        if old_imgs:
            print(f"  EXTRACTED OLD-DECK IMAGES ({len(old_imgs)}, ready to embed via id or path):")
            for pg, im in old_imgs:
                dim = f", {im.get('width_px')}x{im.get('height_px')}, AR={im.get('aspect_ratio')}" if im.get("width_px") else ""
                print(f"    - {im.get('id') or Path(im['file']).stem} (old slide {pg}{dim}): {im['file']}")
    for pb in pdfs:
        print(f"PDF: {Path(pb['pdf_path']).name} ({pb['page_count']} pages) -> digest: {pb['paper_digest']} | full_text: {pb['pages_txt']}")
        print(f"  READY-TO-EMBED FIGURES ({len(pb['figures'])} auto-cropped @ 300 DPI, caption-excluded — DO NOT re-crop manually!):")
        for f in pb["figures"]:
            print(f"    - {f['id']} ({f['label']}, p.{f['page']}, {f['width_px']}x{f['height_px']}, AR={f['aspect_ratio']}): {f['file']}")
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
        print(f"SVG IMAGES (convert to 300-DPI PNG via rsvg-convert/inkscape before embedding): {brief['svg_images']}")
    print()
    print("=== [4] REQUIRED NEXT STEP ===")
    digest_to_read = (work_dir / "paper_digest.md") if pdfs else (work_dir / "source_digest.md")
    full_txt_hint = f" (and exact pages in {work_dir / 'sources' / 'pages.txt'} to verify every number/unit/limit)" if pdfs else ""
    print(f"1. Read {digest_to_read}{full_txt_hint} (unified digest always at {work_dir / 'source_digest.md'}).")
    print(f"2. Write a compact (3-6 KB) {work_dir / 'deck_spec.json'} with real scientific content (ZERO placeholders, ZERO naked 2-line slides).")
    print("   Supported slide `layout_type`: cover | kpi_cards | two_col_cards | three_col_cards | process_flow | figure_split | two_figures | table_split")
    print("   Every slide requires: title, claim, sources (exact paper p.X/Fig.Y), notes (spoken script), seconds, from (list of old slide ints if migrating), changes, uncertainty, plus component payload (`kpis`, `cards`, `steps`, `figures`, `table`, `takeaway`).")
    print(f"3. Run:")
    print(f'   python3 -B "$S/deck.py" build "{work_dir / "deck_spec.json"}" "{work_dir / "rev1"}" --case "{input_dir / "case.json"}"')
    print(f'   python3 -B "$S/deck.py" finalize "{input_dir / "case.json"}" "{work_dir / "rev1"}" --render')
    print(f'   python3 -B "$S/verify.py" "{input_dir / "case.json"}" "{work_dir / "rev1"}" --template "{tmpl.get("path", "")}"')


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pure Step-1 probe for academic-template-fit v5 (no output written).")
    ap.add_argument("input_dir", help="Input directory containing case.json, task.md, template, paper PDF, etc.")
    ap.add_argument("work_dir", help="Working directory (e.g. /app/work) for case_brief.json, paper_digest.md, assets/.")
    args = ap.parse_args(argv)
    in_dir = Path(args.input_dir).resolve()
    wk_dir = Path(args.work_dir).resolve()
    brief = run_probe(in_dir, wk_dir)
    print_compact_stdout(brief, wk_dir, in_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
