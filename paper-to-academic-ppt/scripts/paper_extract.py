#!/usr/bin/env python3
"""paper_extract.py — Multi-backend research paper indexer, visual registry, and figure cropper."""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from contract_utils import read_text, sha256_file, write_json

_FIG_CAPTION_RE = re.compile(
    r"^(?:(Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?\.?|图)\s*([A-Za-z]?\d+))\s*([:.：|—–\-])\s*(.*)",
    re.I | re.S,
)
_TAB_CAPTION_RE = re.compile(
    r"^(?:(Extended\s+Data\s+|Supplementary\s+)?(?:Table|Tab\.?|表)\s*([A-Za-z]?\d+))\s*([:.：|—–\-])\s*(.*)",
    re.I | re.S,
)
_IN_TEXT_FIG_RE = re.compile(
    r"\b(?:(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?s?\.?)|图)\s*([A-Za-z]?\d+)\b",
    re.I,
)
_IN_TEXT_TAB_RE = re.compile(
    r"\b(?:(?:Extended\s+Data\s+|Supplementary\s+)?(?:Tables?|Tabs?\.?)|表)\s*([A-Za-z]?\d+)\b",
    re.I,
)
_EQ_NUM_RE = re.compile(r"(?:\(\s*(\d{1,3})\s*\)\s*$|\bEq(?:uation)?\.?\s*\(?(\d{1,3})\)?)", re.I)

_SCHEMATIC_CUES = re.compile(
    r"\b(overview|architecture|pipeline|framework|schematic|illustration|workflow|diagram|concept|conceptual|"
    r"design|structure|topology|mechanism|setup|apparatus|system\s+diagram|block\s+diagram|protocol)\b|"
    r"(示意图|架构图|框架图|流程图|原理图|结构示意|总体架构|系统框图)",
    re.I,
)
_EXP_PLOT_CUES = re.compile(
    r"\b(accuracy|error|loss|curve|ablation|comparison|benchmark|measured|measurement|performance|results?|"
    r"yield|efficiency|selectivity|faradaic|overpotential|spectrum|spectra|distribution|histogram|scatter|"
    r"correlation|scaling|latency|throughput|f1|bleu|auc|roc|survival|hazard|mortality|p\s*[<≤=]|"
    r"confidence\s+interval|error\s+bars?|std|s\.d\.|s\.e\.m\.|mean\s+±)\b|"
    r"(实验结果|消融|对比|精度|准确率|曲线|误差棒|分布|光谱|产率|效率|显著性|延迟|吞吐)",
    re.I,
)
_QUAL_CUES = re.compile(
    r"\b(qualitative|visualiz|case\s+study|examples?\s+of|sample\s+outputs?|gallery|micrograph|tem|sem|afm)\b|"
    r"(定性|案例展示|示例|显微图像)",
    re.I,
)
_HEADING_KEYWORDS = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+)?"
    r"(abstract|introduction|background|related\s+work|preliminaries|problem\s+formulation|"
    r"method(?:ology|s)?|approach|model|architecture|experiments?|experimental\s+setup|"
    r"evaluation|results?|analysis|ablation|discussion|limitations?|broader\s+impact|"
    r"conclusions?|future\s+work|acknowledg(?:e)?ments?|references|appendix|supplementary|"
    r"摘要|引言|相关工作|研究背景|方法|模型|实验|结果|结果与讨论|讨论|局限性|结论|参考文献)\b",
    re.I,
)


def _clean_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("\u00ad", "").replace("\ufeff", "").replace("\u200b", "")  # soft hyphen / BOM / ZWSP
    s = re.sub(r"-\n([a-z])", r"\1", s)  # de-hyphenate wrapped English words
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _canonical_ref_id(kind: str, prefix: str | None, num: str) -> str:
    p = (prefix or "").strip()
    if p:
        p = re.sub(r"\s+", " ", p).strip() + " "
    base = "Fig." if kind == "figure" else "Table"
    return f"{p}{base} {num.strip()}"


def classify_visual_type(kind: str, caption: str) -> tuple[str, str]:
    """Classify a figure/table conservatively so schematics are never mistaken for experimental data."""
    if kind == "table":
        return "table_quantitative", "Table caption detected; verify units/rows before summarizing."
    has_sch = bool(_SCHEMATIC_CUES.search(caption))
    has_exp = bool(_EXP_PLOT_CUES.search(caption))
    has_qual = bool(_QUAL_CUES.search(caption))
    if has_sch and not has_exp:
        return "schematic_or_diagram", "Schematic/architecture cues only; DO NOT present as quantitative experimental proof."
    if has_exp and not has_sch:
        return "experimental_or_quantitative_plot", "Quantitative/experimental plot cues detected; verify exact numbers and error bars."
    if has_qual and not has_exp:
        return "qualitative_example", "Qualitative visualization/micrograph cues detected; state qualitative scope."
    if has_sch and has_exp:
        return "mixed_schematic_and_data", "Contains both schematic and quantitative cues (likely multi-panel); label each subpanel honestly."
    return "ambiguous_verify_visually", "Visual type unclear from caption alone; inspect cropped PNG before attributing experimental claims."


def _sort_blocks_reading_order(blocks: list[dict[str, Any]], page_w: float) -> list[dict[str, Any]]:
    """Column-aware reading-order sort for 1-column and 2-column academic PDFs."""
    if not blocks or page_w <= 0:
        return blocks

    mid = page_w * 0.5
    narrow = [b for b in blocks if (b["bbox"][2] - b["bbox"][0]) < page_w * 0.56]
    left_cnt = sum(1 for b in narrow if b["bbox"][2] <= mid + page_w * 0.06)
    right_cnt = sum(1 for b in narrow if b["bbox"][0] >= mid - page_w * 0.06)
    is_two_col = left_cnt >= 3 and right_cnt >= 3

    if not is_two_col:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))

    # Partition into top full-width banner, two-column body, and bottom full-width band
    full_width = [b for b in blocks if (b["bbox"][2] - b["bbox"][0]) >= page_w * 0.56]
    col_blocks = [b for b in blocks if (b["bbox"][2] - b["bbox"][0]) < page_w * 0.56]
    if not col_blocks:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))

    col_top = min(b["bbox"][1] for b in col_blocks)
    col_bot = max(b["bbox"][3] for b in col_blocks)

    top_full = sorted([b for b in full_width if b["bbox"][3] <= col_top + 15], key=lambda b: b["bbox"][1])
    bot_full = sorted([b for b in full_width if b["bbox"][1] >= col_bot - 15], key=lambda b: b["bbox"][1])
    mid_full = sorted([b for b in full_width if b not in top_full and b not in bot_full], key=lambda b: b["bbox"][1])

    left_col = sorted([b for b in col_blocks if (b["bbox"][0] + b["bbox"][2]) / 2.0 < mid], key=lambda b: b["bbox"][1])
    right_col = sorted([b for b in col_blocks if (b["bbox"][0] + b["bbox"][2]) / 2.0 >= mid], key=lambda b: b["bbox"][1])

    return top_full + left_col + right_col + mid_full + bot_full


_RUNNING_NOISE_RE = re.compile(
    r"^(?:arXiv:\s*\d{4}\.\d+|Article\s+https?://|https?://doi\.org/|Nature\s+Communications\b|"
    r"Published\s+as\s+a\s+conference|Preprint\.|Provided\s+proper\s+attribution|"
    r"Received\s*:|Accepted\s*:|Published\s+online\s*:|Open\s+access\b|Check\s+for\s+updates\b|"
    r"Peer\s+review\s+information|Reprints\s+and\s+permissions|Publisher.s\s+note|©\s*The\s+Author)",
    re.I,
)
_TOP_JOURNAL_FIRST_LINE_RE = re.compile(
    r"^(?:Abstract|Introduction|Results|Discussion|Methods|Online\s+Methods|Conclusion|Conclusions|"
    r"Limitations|Model\s+limitations|Data\s+availability|Code\s+availability|References|Acknowledgements?|"
    r"摘要|引言|结果|结果与讨论|讨论|方法|实验方法|结论|参考文献)\s*$",
    re.I,
)


def _norm_heading_key(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower()
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _detect_heading(text: str, max_font_size: float, body_font_size: float, is_bold: bool, bbox: list[float], page_h: float) -> bool:
    line = text.strip().replace("\n", " ")
    if not line or len(line) > 120 or len(line) < 3:
        return False
    # Ignore running headers/footers near top/bottom margins and arXiv/DOI/Nature metadata stamps
    if page_h > 0 and (bbox[1] < page_h * 0.055 or bbox[3] > page_h * 0.945):
        return False
    if _RUNNING_NOISE_RE.match(line):
        return False
    # Ignore isolated figure subpanel letters ("a c", "d AF-M 2.3 AF3", "e Ground truth") or equations/stars
    if re.fullmatch(r"[a-z](?:\s+[a-z]){0,5}", line):
        return False
    if re.match(r"^[a-z]\s+[A-Z]", line):
        return False
    if any(sym in line for sym in ("=", "·", "∑", "∫", "√", "≤", "≥", "∝", "", "", "", "", "***")):
        return False
    non_ws = re.sub(r"\s+", "", line)
    alpha_cnt = len(re.findall(r"[A-Za-z\u4e00-\u9fff]", non_ws))
    if not non_ws or (alpha_cnt / len(non_ws)) < 0.55:
        return False
    # Ignore printed Table-of-Contents lines ending with a page number ("1 Introduction 2")
    if re.search(r"(?:\.{2,}|\s{2,}|\s)\d{1,3}$", line) and not re.match(r"^(?:Part|Section|Chapter)\s+\d+$", line, re.I):
        if len(line) >= 8 and re.search(r"[A-Za-z\u4e00-\u9fff]\s+\d{1,3}$", line):
            return False
    if _FIG_CAPTION_RE.match(line) or _TAB_CAPTION_RE.match(line):
        return False
    # Reject sentence-like fragments ending with period
    if line.endswith(".") and not re.match(r"^(?:[1-9]\d?(?:\.\d+)*|[IVX]+)\.$", line):
        return False
    if _TOP_JOURNAL_FIRST_LINE_RE.match(line):
        return True
    if _HEADING_KEYWORDS.match(line) and len(line) <= 68 and not re.search(r"\b(?:were|was|are|have|has|showed|found)\b", line, re.I):
        return True
    # Numbered heading like "2.1 Method Overview"
    if re.match(r"^(?:[1-9]\d?(?:\.\d+){0,2}|[IVX]{1,4}\.)\s+[A-Z\u4e00-\u9fff]", line):
        if len(line) <= 90 and (max_font_size >= body_font_size * 1.03 or is_bold):
            return True
    if max_font_size >= body_font_size * 1.18 and len(line) <= 80 and len(line.split()) >= 2:
        return True
    return False


_TOC_VIS_BOOKMARK_RE = re.compile(
    r"^(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?\.?|Table|Tab\.?|图|表)\s*[A-Za-z]?\d+\b",
    re.I,
)


def _extract_booktabs_table_fitz(page: Any, table_bbox: list[float]) -> list[list[str]]:
    """Extract multi-column rows from borderless/booktabs tables using PyMuPDF word-x gaps."""
    if not table_bbox or len(table_bbox) != 4:
        return []
    x0, y0, x1, y1 = [float(v) for v in table_bbox]
    try:
        words = [
            w for w in page.get_text("words")
            if w[0] >= x0 - 2.0 and w[2] <= x1 + 2.0 and w[1] >= y0 - 2.0 and w[3] <= y1 + 2.0
        ]
    except Exception:
        return []
    if len(words) < 4:
        return []
    words.sort(key=lambda w: (round((w[1] + w[3]) / 2.0, 1), w[0]))
    rows: list[list[Any]] = []
    for wd in words:
        yc = (wd[1] + wd[3]) / 2.0
        if not rows or abs(yc - rows[-1][0]) > 4.2:
            rows.append([yc, [wd]])
        else:
            rows[-1][1].append(wd)
    parsed: list[list[str]] = []
    for _, rws in rows:
        rws.sort(key=lambda w: w[0])
        cells: list[list[str]] = [[rws[0][4]]]
        prev_x1 = rws[0][2]
        for wd in rws[1:]:
            if wd[0] - prev_x1 >= 8.5:
                cells.append([wd[4]])
            else:
                cells[-1].append(wd[4])
            prev_x1 = max(prev_x1, wd[2])
        row_strs = [_clean_text(" ".join(c)) for c in cells]
        if any(row_strs):
            parsed.append(row_strs)
    max_cols = max((len(r) for r in parsed), default=0)
    if len(parsed) >= 2 and max_cols >= 2:
        return parsed
    return []


def _crop_visual_region_fitz(
    page: Any,
    cap_bbox: list[float],
    page_blocks: list[dict[str, Any]],
    kind: str,
    out_path: Path,
    dpi: int = 200,
    body_font_size: float = 9.5,
    cap_font_size: float | None = None,
) -> dict[str, Any]:
    """Crop a figure or table region cleanly, handling Nature wide multi-panel figures and 2-column gutters."""
    pw, ph = float(page.rect.width), float(page.rect.height)
    cx0, cy0, cx1, cy1 = cap_bbox
    margin = 6.0
    cap_fs = float(cap_font_size) if cap_font_size is not None else body_font_size

    # Compute dynamic top header floor from actual running-header text/rules on this page
    header_floor = ph * 0.045
    for b in page_blocks:
        bb = b["bbox"]
        btxt = b["text"].strip()
        if bb[1] < ph * 0.055 and bb[3] < ph * 0.072:
            if _RUNNING_NOISE_RE.match(btxt) or (18 <= len(btxt) <= 130 and bb[3] <= ph * 0.065) or (len(btxt) <= 95 and bb[3] <= ph * 0.052):
                header_floor = max(header_floor, bb[3] + 3.5)

    # Collect visual primitives (embedded images + vector drawing clusters), filtering page header/footer rules
    vis_boxes: list[tuple[float, float, float, float]] = []
    small_glyph_boxes: list[tuple[float, float, float, float]] = []
    try:
        for img in page.get_image_info(xrefs=False):
            bbox = img.get("bbox")
            if bbox and (bbox[2] - bbox[0]) > 14 and (bbox[3] - bbox[1]) > 14:
                if (bbox[2] - bbox[0]) < pw * 0.99 and (bbox[3] - bbox[1]) < ph * 0.94:
                    vis_boxes.append((float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])))
    except Exception:
        pass

    try:
        for drw in page.get_drawings():
            r = drw.get("rect")
            if r is None:
                continue
            rx0_d, ry0_d, rx1_d, ry1_d = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
            w, h = rx1_d - rx0_d, ry1_d - ry0_d
            # Detect and exclude full-width decorative page header/footer rules (e.g. Nature top rule at y~44.8)
            if h <= 2.5 and w >= pw * 0.65 and ry0_d < ph * 0.075:
                header_floor = max(header_floor, ry1_d + 1.5)
                continue
            if h <= 2.5 and w >= pw * 0.65 and ry0_d > ph * 0.92:
                continue
            if (w > 8 or h > 8) and w < pw * 0.98 and h < ph * 0.90 and ry0_d >= header_floor - 2.0:
                vis_boxes.append((rx0_d, ry0_d, rx1_d, ry1_d))
            elif 1.0 <= max(w, h) <= 14.0 and ry0_d >= header_floor - 2.0 and ry1_d <= ph * 0.94:
                small_glyph_boxes.append((rx0_d, ry0_d, rx1_d, ry1_d))
    except Exception:
        pass

    # Identify genuine body prose paragraphs (long + body font size, excluding figure legends/captions)
    prose_blocks = [
        b["bbox"] for b in page_blocks
        if len(b["text"]) >= 165
        and b.get("median_font_size", body_font_size) >= body_font_size * 0.88
        and b["bbox"] != cap_bbox
        and not (
            abs(b["bbox"][1] - cy0) < 6.0
            and (b["bbox"][2] - b["bbox"][0]) < pw * 0.55
            and b.get("median_font_size", body_font_size) <= min(cap_fs + 0.6, body_font_size * 0.94)
        )
        and not _FIG_CAPTION_RE.match(b["text"].replace("\n", " "))
        and not _TAB_CAPTION_RE.match(b["text"].replace("\n", " "))
    ]
    label_blocks = [
        b["bbox"] for b in page_blocks
        if b["bbox"] not in prose_blocks
        and b["bbox"] != cap_bbox
        and b["bbox"][1] >= header_floor - 1.0
        and b["bbox"][3] <= ph * 0.945
        and not _RUNNING_NOISE_RE.match(b["text"].strip())
        and not _FIG_CAPTION_RE.match(b["text"].replace("\n", " "))
        and not _TAB_CAPTION_RE.match(b["text"].replace("\n", " "))
        and len(b["text"]) < 180
    ]

    # Detect whether figure spans across both columns (e.g. Nature 2-column caption or full-width visual)
    cap_w = cx1 - cx0
    mid_x = pw * 0.50
    prefer_below = (kind == "table")
    cap_in_left = (cx0 + cx1) / 2.0 < mid_x

    # Check if caption continues in the opposite column at the exact same y0 with caption-sized font (Nature wide caption)
    has_twin_caption_col = any(
        b["bbox"] != cap_bbox
        and abs(b["bbox"][1] - cy0) < 6.0
        and ((cx1 < mid_x + 12 and b["bbox"][0] > mid_x - 12) or (cx0 > mid_x - 12 and b["bbox"][2] < mid_x + 12))
        and len(b["text"]) >= 80
        and b.get("median_font_size", body_font_size) <= min(cap_fs + 0.6, body_font_size * 0.94)
        for b in page_blocks
    )

    # Check if opposite column contains body-font prose inside the figure's vertical region
    opp_col_prose = [
        pb for pb in prose_blocks
        if (pb[2] - pb[0]) < pw * 0.54
        and ((pb[0] > mid_x - 12) if cap_in_left else (pb[2] < mid_x + 12))
        and (
            (pb[1] < ph * 0.94 and pb[3] > cy1 + 20)
            if prefer_below
            else (pb[1] < cy0 - 20 and pb[3] > header_floor + 20)
        )
    ]

    # Check visual primitives in the vertical band above (or below) the caption across the full page
    cand_vis = [
        b for b in vis_boxes
        if ((b[1] >= cy1 + 1.0 and b[3] <= ph * 0.94) if prefer_below else (b[3] <= cy0 - 1.0 and b[1] >= header_floor - 2.0))
    ]
    has_midline_vis = any(b[0] < pw * 0.44 and b[2] > pw * 0.56 for b in cand_vis)
    has_left_vis = any(b[2] < pw * 0.52 and (b[2] - b[0]) > 25 for b in cand_vis)
    has_right_vis = any(b[0] > pw * 0.48 and (b[2] - b[0]) > 25 for b in cand_vis)

    is_full_width = (
        cap_w >= pw * 0.48
        or has_twin_caption_col
        or (not opp_col_prose and (has_midline_vis or (has_left_vis and has_right_vis) or cap_w >= pw * 0.44))
    )
    if is_full_width:
        band_x0, band_x1 = pw * 0.02, pw * 0.98
    elif cap_in_left:
        # Strictly stay inside left column so right-column prose never contaminates crop or upper_limit
        band_x0, band_x1 = pw * 0.02, min(mid_x, cx1 + 8.0)
    else:
        # Strictly stay inside right column so left-column prose never contaminates crop or upper_limit
        band_x0, band_x1 = max(mid_x, cx0 - 8.0), pw * 0.98

    def horiz_overlap(b: tuple[float, float, float, float], min_pt: float = 10.0) -> bool:
        ov = min(b[2], band_x1) - max(b[0], band_x0)
        if ov <= min_pt:
            return False
        if not is_full_width:
            # Reject stray page-wide primitives spilling far across the column gutter
            if b[0] < band_x0 - 18.0 or b[2] > band_x1 + 18.0:
                return False
        return True

    def prose_in_band(pb: list[float]) -> bool:
        ov = min(pb[2], band_x1) - max(pb[0], band_x0)
        return ov > max(24.0, (pb[2] - pb[0]) * 0.30)

    # Find vertical prose & sibling-caption barriers so stacked figures on the same page never merge
    other_caption_blocks = [
        b["bbox"] for b in page_blocks
        if b["bbox"] != cap_bbox
        and (
            _FIG_CAPTION_RE.match(b["text"].replace("\n", " "))
            or _TAB_CAPTION_RE.match(b["text"].replace("\n", " "))
        )
    ]
    other_cap_above_y = [cb[3] + 4.0 for cb in other_caption_blocks if cb[3] <= cy0 - 20.0 and prose_in_band(cb)]
    other_cap_below_y = [cb[1] - 4.0 for cb in other_caption_blocks if cb[1] >= cy1 + 20.0 and prose_in_band(cb)]
    hard_min_y0 = max([header_floor] + other_cap_above_y)
    hard_max_y1 = min([ph * 0.94] + other_cap_below_y)

    prose_above_y = [pb[3] for pb in prose_blocks if pb[3] <= cy0 - 30 and prose_in_band(pb)]
    upper_limit = max([hard_min_y0] + prose_above_y)
    prose_below_y = [pb[1] for pb in prose_blocks if pb[1] >= cy1 + 30 and prose_in_band(pb)]
    lower_limit = min([hard_max_y1] + prose_below_y)

    above_boxes = [
        b for b in vis_boxes
        if horiz_overlap(b) and b[3] <= cy0 - 1.0 and b[1] >= max(hard_min_y0, upper_limit - 8.0)
    ]
    below_boxes = [
        b for b in vis_boxes
        if horiz_overlap(b) and b[1] >= cy1 + 1.0 and b[3] <= min(hard_max_y1, ph - margin, lower_limit + 8.0)
    ]

    going_below = bool(prefer_below and below_boxes) or (not above_boxes and bool(below_boxes))
    chosen = below_boxes if going_below else above_boxes

    confidence = "medium"
    if chosen:
        rx0 = min(b[0] for b in chosen)
        ry0 = min(b[1] for b in chosen)
        rx1 = max(b[2] for b in chosen)
        ry1 = max(b[3] for b in chosen)

        # Expand to include nearby figure/axis/title/subpanel text labels sitting cleanly in the figure band
        for lb in label_blocks:
            lx0, ly0, lx1, ly1 = lb
            if going_below:
                in_y = (ly0 >= cy1 + 1.0) and (ly1 <= min(hard_max_y1, lower_limit, ry1 + 32.0)) and (ly0 >= ry0 - 30.0)
            else:
                in_y = (ly1 <= cy0 - 2.5) and (ly0 >= max(hard_min_y0, upper_limit - 4.0, ry0 - 36.0)) and (ly1 <= ry1 + 28.0)
            in_x = (lx1 >= rx0 - 65.0) and (lx0 <= rx1 + 65.0) and (lx0 >= band_x0 - 8.0) and (lx1 <= band_x1 + 8.0)
            if in_y and in_x:
                rx0 = min(rx0, lx0)
                ry0 = min(ry0, ly0)
                rx1 = max(rx1, lx1)
                ry1 = max(ry1, ly1)

        # Also include nearby vector-outlined axis ticks / rotated y-axis titles (e.g. outlined S/N labels)
        if kind == "figure" and small_glyph_boxes:
            gx_lo, gx_hi = max(band_x0 - 4.0, rx0 - 40.0), min(band_x1 + 4.0, rx1 + 34.0)
            gy_lo = (cy1 + 1.0) if going_below else max(hard_min_y0, upper_limit - 2.0, ry0 - 22.0)
            gy_hi = min(hard_max_y1, lower_limit, ry1 + 22.0) if going_below else min(cy0 - 2.0, ry1 + 22.0)
            for gx0, gy0, gx1, gy1 in small_glyph_boxes:
                if gx0 >= gx_lo and gx1 <= gx_hi and gy0 >= gy_lo and gy1 <= gy_hi:
                    rx0 = min(rx0, gx0)
                    ry0 = min(ry0, gy0)
                    rx1 = max(rx1, gx1)
                    ry1 = max(ry1, gy1)

        left_pad = 10.0 if kind == "figure" else 8.0
        right_pad = 12.0 if kind == "table" else 8.0
        rx0 = max(margin, (band_x0 - 4.0) if not is_full_width else margin, rx0 - left_pad)
        ry0 = max(hard_min_y0, ry0 - 6.0)
        rx1 = min(pw - margin, (band_x1 + 4.0) if not is_full_width else (pw - margin), rx1 + right_pad)
        if going_below:
            ry0 = max(cy1 + 2.0, ry0)
            ry1 = min(hard_max_y1, ph - margin, ry1 + 8.0)
        else:
            ry1 = min(cy0 - 3.0, ry1 + 6.0)

        if (rx1 - rx0) >= 80 and (ry1 - ry0) >= 55:
            confidence = "high" if (ry1 - ry0) <= ph * 0.85 else "medium"
        else:
            chosen = []

    if not chosen:
        if prefer_below:
            ry0 = max(margin, cy1 + 3.0)
            ry1 = min(hard_max_y1, ph - margin, lower_limit - 6.0)
        else:
            ry1 = min(ph - margin, cy0 - 3.0)
            ry0 = max(hard_min_y0, upper_limit + 6.0)
        rx0, rx1 = max(margin, band_x0), min(pw - margin, band_x1)
        if (ry1 - ry0) < 60:
            rx0, ry0, rx1, ry1 = 0.0, 0.0, pw, ph
            confidence = "page_fallback"
        else:
            confidence = "medium"

    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    rect = fitz.Rect(rx0, ry0, rx1, ry1)
    scale = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=rect, alpha=False)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pix.save(str(out_path))
    return {
        "crop_path": str(out_path),
        "bbox_pt": [round(rx0, 1), round(ry0, 1), round(rx1, 1), round(ry1, 1)],
        "bbox_norm": [round(rx0 / pw, 4), round(ry0 / ph, 4), round(rx1 / pw, 4), round(ry1 / ph, 4)],
        "width_px": pix.width,
        "height_px": pix.height,
        "aspect_ratio": round(pix.width / max(1, pix.height), 4),
        "crop_confidence": confidence,
    }


def crop_pdf_region(pdf_path: Path, page_num: int, bbox_norm: list[float], out_path: Path, dpi: int = 220) -> dict[str, Any]:
    """Explicit manual/refined crop helper (1-based page_num, normalized [x0,y0,x1,y1] in 0..1)."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    doc = fitz.open(str(pdf_path))
    try:
        if page_num < 1 or page_num > len(doc):
            raise ValueError(f"Page {page_num} out of range 1..{len(doc)}")
        page = doc[page_num - 1]
        pw, ph = float(page.rect.width), float(page.rect.height)
        x0, y0, x1, y1 = [max(0.0, min(1.0, float(v))) for v in bbox_norm]
        if x1 <= x0 or y1 <= y0:
            raise ValueError(f"Invalid bbox_norm: {bbox_norm}")
        rect = fitz.Rect(x0 * pw, y0 * ph, x1 * pw, y1 * ph)
        scale = dpi / 72.0
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=rect, alpha=False)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(out_path))
        return {
            "crop_path": str(out_path),
            "page": page_num,
            "bbox_norm": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
            "width_px": pix.width,
            "height_px": pix.height,
            "aspect_ratio": round(pix.width / max(1, pix.height), 4),
            "crop_confidence": "manual_refined",
        }
    finally:
        doc.close()


def _extract_pdf_fitz(pdf_path: Path, assets_dir: Path, max_crops: int = 24) -> dict[str, Any]:
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    warnings: list[str] = []
    try:
        doc = fitz.open(str(pdf_path))
    except Exception as exc:
        return {
            "extract_status": "refused",
            "refusal_reason": f"pdf_open_failed: {exc}",
            "backend": "pymupdf",
            "pages": 0,
            "blocks": [],
            "sections": [],
            "visual_registry": [],
            "equations": [],
            "warnings": [f"Cannot open PDF: {exc}"],
        }

    try:
        if doc.is_encrypted and doc.needs_pass:
            return {
                "extract_status": "refused",
                "refusal_reason": "encrypted_pdf_requires_password",
                "backend": "pymupdf",
                "pages": 0,
                "blocks": [],
                "sections": [],
                "visual_registry": [],
                "equations": [],
                "warnings": ["PDF is encrypted and requires a password; refusing instead of fabricating content."],
            }

        num_pages = len(doc)
        metadata = doc.metadata or {}
        toc = doc.get_toc() or []

        raw_pages: list[dict[str, Any]] = []
        all_font_sizes: list[float] = []
        scanned_pages: list[int] = []
        formula_image_pages: list[int] = []

        for p_idx in range(num_pages):
            page = doc[p_idx]
            pw, ph = float(page.rect.width), float(page.rect.height)
            pdict = page.get_text("dict")
            page_blocks: list[dict[str, Any]] = []
            text_chars = 0

            for blk in pdict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                lines_text: list[str] = []
                sizes: list[float] = []
                bold_spans = 0
                total_spans = 0
                lines_meta: list[tuple[str, float, bool, list[float]]] = []
                for ln in blk.get("lines", []):
                    spans_text = []
                    ln_sizes: list[float] = []
                    ln_bold = 0
                    ln_tot = 0
                    for sp in ln.get("spans", []):
                        t = sp.get("text", "")
                        if t:
                            spans_text.append(t)
                            sz = float(sp.get("size", 10.0))
                            sizes.append(sz)
                            ln_sizes.append(sz)
                            all_font_sizes.append(round(sz, 1))
                            total_spans += 1
                            ln_tot += 1
                            if (sp.get("flags", 0) & 16) or ("bold" in str(sp.get("font", "")).lower()):
                                bold_spans += 1
                                ln_bold += 1
                    line_str = "".join(spans_text).strip()
                    if line_str:
                        lines_text.append(line_str)
                        lbbox = [round(float(x), 1) for x in ln.get("bbox", blk.get("bbox", [0, 0, 0, 0]))]
                        lines_meta.append((line_str, max(ln_sizes) if ln_sizes else 10.0, ln_bold > 0 and ln_bold >= ln_tot * 0.5, lbbox))
                joined = _clean_text("\n".join(lines_text))
                if not joined:
                    continue
                text_chars += len(re.sub(r"\s+", "", joined))
                bbox = [round(float(x), 1) for x in blk.get("bbox", [0, 0, 0, 0])]
                # Split merged top-journal lead heading lines (e.g. "Results\nSubheading\nBody...") into standalone heading blocks
                lead_emitted = 0
                while len(lines_meta) - lead_emitted >= 2 and lead_emitted < 2:
                    ltxt, lsz, lbold, lbbox = lines_meta[lead_emitted]
                    lclean = _clean_text(ltxt)
                    is_lead_h = (
                        _TOP_JOURNAL_FIRST_LINE_RE.match(lclean)
                        or (
                            lbold
                            and 6 <= len(lclean) <= 78
                            and not lclean.endswith(".")
                            and not _FIG_CAPTION_RE.match(lclean)
                            and not _TAB_CAPTION_RE.match(lclean)
                            and not _RUNNING_NOISE_RE.match(lclean)
                            and len(lines_meta) - lead_emitted >= 3
                            and not lines_meta[lead_emitted + 1][2]
                        )
                    )
                    if is_lead_h and lbbox[1] >= ph * 0.055 and lbbox[3] <= ph * 0.945:
                        page_blocks.append({
                            "page": p_idx + 1,
                            "bbox": lbbox,
                            "text": lclean,
                            "max_font_size": round(lsz, 2),
                            "median_font_size": round(lsz, 2),
                            "is_bold": True,
                            "split_lead_heading": True,
                        })
                        lead_emitted += 1
                    else:
                        break
                if lead_emitted > 0:
                    rem_lines = [m[0] for m in lines_meta[lead_emitted:]]
                    rem_sizes = [m[1] for m in lines_meta[lead_emitted:]]
                    rem_joined = _clean_text("\n".join(rem_lines))
                    if rem_joined:
                        rem_bbox = [
                            round(min(m[3][0] for m in lines_meta[lead_emitted:]), 1),
                            round(min(m[3][1] for m in lines_meta[lead_emitted:]), 1),
                            round(max(m[3][2] for m in lines_meta[lead_emitted:]), 1),
                            round(max(m[3][3] for m in lines_meta[lead_emitted:]), 1),
                        ]
                        page_blocks.append({
                            "page": p_idx + 1,
                            "bbox": rem_bbox,
                            "text": rem_joined,
                            "max_font_size": round(max(rem_sizes) if rem_sizes else 10.0, 2),
                            "median_font_size": round(sorted(rem_sizes)[len(rem_sizes) // 2] if rem_sizes else 10.0, 2),
                            "is_bold": False,
                        })
                else:
                    page_blocks.append({
                        "page": p_idx + 1,
                        "bbox": bbox,
                        "text": joined,
                        "max_font_size": round(max(sizes) if sizes else 10.0, 2),
                        "median_font_size": round(sorted(sizes)[len(sizes) // 2] if sizes else 10.0, 2),
                        "is_bold": bold_spans > 0 and bold_spans >= total_spans * 0.5,
                    })

            # Detect formula-as-image suspects (small inline/display equation bitmaps)
            img_infos = page.get_image_info(xrefs=False)
            small_eq_imgs = [
                im for im in img_infos
                if im.get("bbox")
                and 40 <= (im["bbox"][2] - im["bbox"][0]) <= pw * 0.85
                and 12 <= (im["bbox"][3] - im["bbox"][1]) <= 95
                and (im["bbox"][2] - im["bbox"][0]) / max(1.0, (im["bbox"][3] - im["bbox"][1])) >= 2.2
            ]
            if small_eq_imgs:
                formula_image_pages.append(p_idx + 1)

            # OCR fallback check for scanned / image-only pages
            if text_chars < 40:
                scanned_pages.append(p_idx + 1)
                if shutil.which("tesseract"):
                    tmp_png = assets_dir / f"ocr_page_{p_idx + 1}.png"
                    tmp_png.parent.mkdir(parents=True, exist_ok=True)
                    pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
                    pix.save(str(tmp_png))
                    try:
                        proc = subprocess.run(
                            ["tesseract", str(tmp_png), "stdout", "-l", "eng+chi_sim"],
                            capture_output=True, text=True, timeout=30,
                        )
                        if proc.returncode != 0:
                            proc = subprocess.run(
                                ["tesseract", str(tmp_png), "stdout"],
                                capture_output=True, text=True, timeout=30,
                            )
                        ocr_txt = _clean_text(proc.stdout or "")
                        if ocr_txt:
                            page_blocks.append({
                                "page": p_idx + 1,
                                "bbox": [0.0, 0.0, round(pw, 1), round(ph, 1)],
                                "text": ocr_txt,
                                "max_font_size": 10.0,
                                "median_font_size": 10.0,
                                "is_bold": False,
                                "ocr": True,
                            })
                    except Exception as exc:
                        warnings.append(f"OCR failed on page {p_idx + 1}: {exc}")

            ordered = _sort_blocks_reading_order(page_blocks, pw)
            raw_pages.append({"page": p_idx + 1, "width": pw, "height": ph, "blocks": ordered})

        if scanned_pages:
            if shutil.which("tesseract"):
                warnings.append(f"Scanned/low-text pages detected and OCR attempted: {scanned_pages}")
            else:
                warnings.append(f"Scanned/low-text pages detected without tesseract OCR available: {scanned_pages}")
        if formula_image_pages:
            warnings.append(f"Formula-as-image candidates detected on pages {formula_image_pages[:10]}; verify equations via cropped page snapshots.")

        # Estimate body font size (mode of font sizes)
        body_font = 10.0
        if all_font_sizes:
            freq: dict[float, int] = {}
            for sz in all_font_sizes:
                freq[sz] = freq.get(sz, 0) + 1
            body_font = max(freq.items(), key=lambda kv: kv[1])[0]

        # Build canonical anchored blocks, sections, visual_registry, and equations
        blocks: list[dict[str, Any]] = []
        sections: list[dict[str, Any]] = [{"id": "S0", "title": "Front Matter / Title & Abstract", "page": 1, "anchor": "p1:b1", "block_ids": []}]
        cur_sec = sections[0]
        visual_registry: list[dict[str, Any]] = []
        seen_vis_ids: set[str] = set()
        equations: list[dict[str, Any]] = []
        crops_done = 0

        # Detect paper title from page 1 (or page 2 when page 1 is an institutional repository cover sheet)
        _repo_cover_re = re.compile(
            r"electronic\s+reprint|publisher'?s\s+pdf|version\s+of\s+record|please\s+cite\s+the\s+original|"
            r"downloaded\s+from|institutional\s+repository|powered\s+by\s+tcpdf",
            re.I,
        )
        _repo_author_re = re.compile(r"^[A-Z][A-Za-z\-]+,\s+[A-Z][A-Za-z.\-]+(?:\s+[A-Z][A-Za-z.\-]+)?(?:\s*;\s*.+)$")

        def _extract_page_title_candidate(rp_obj: dict[str, Any]) -> tuple[float, str]:
            pw_t, ph_t = rp_obj["width"], rp_obj["height"]
            cands = [
                b for b in rp_obj["blocks"]
                if b["bbox"][1] < ph_t * 0.42
                and (b["bbox"][2] - b["bbox"][0]) > pw_t * 0.12
                and len(b["text"].strip()) >= 8
                and not _RUNNING_NOISE_RE.match(b["text"].strip())
                and not _repo_author_re.match(b["text"].replace("\n", " ").strip())
                and not re.match(r"^(?:this\s+is\s+an\s+electronic\s+reprint|published\s+in\s*:|doi\s*:|document\s+version)", b["text"].strip(), re.I)
            ]
            if not cands:
                return 0.0, ""
            best_b = max(cands, key=lambda b: (b["max_font_size"], -b["bbox"][1]))
            parts = [best_b["text"].replace("\n", " ").strip()]
            cur_y1 = best_b["bbox"][3]
            best_fs = best_b["max_font_size"]
            for nb in sorted(cands, key=lambda b: b["bbox"][1]):
                if nb is best_b:
                    continue
                if abs(nb["max_font_size"] - best_fs) <= 0.6 and -2.0 <= (nb["bbox"][1] - cur_y1) <= 8.0:
                    ntxt = nb["text"].replace("\n", " ").strip()
                    if len(" ".join(parts)) + len(ntxt) <= 200:
                        parts.append(ntxt)
                        cur_y1 = nb["bbox"][3]
            return best_fs, " ".join(parts).strip()

        detected_title = (metadata.get("title") or "").strip()
        if raw_pages and (
            not detected_title
            or len(detected_title) < 6
            or detected_title.lower().startswith(("microsoft word", "arxiv:", "untitled"))
            or _RUNNING_NOISE_RE.match(detected_title)
        ):
            p1_fs, p1_title = _extract_page_title_candidate(raw_pages[0])
            detected_title = p1_title
            if len(raw_pages) >= 2:
                p1_blob = " ".join(b["text"] for b in raw_pages[0]["blocks"])
                if _repo_cover_re.search(p1_blob):
                    p2_fs, p2_title = _extract_page_title_candidate(raw_pages[1])
                    if p2_title and p2_fs > p1_fs:
                        detected_title = p2_title

        # Identify repeated running headers/footers across >=2 pages
        header_counts: dict[str, int] = {}
        for rp in raw_pages:
            for blk in rp["blocks"]:
                one_h = blk["text"].replace("\n", " ").strip()
                if len(one_h) <= 120:
                    header_counts[one_h] = header_counts.get(one_h, 0) + 1
        repeated_headers = {k for k, cnt in header_counts.items() if cnt >= 2}

        # Build normalized PDF TOC index when TOC is genuinely populated (>=3 substantive section entries)
        clean_toc: list[dict[str, Any]] = []
        for entry in toc:
            if len(entry) >= 3:
                lvl, ttitle, tpage = int(entry[0]), _clean_text(str(entry[1])), int(entry[2])
                if (
                    ttitle
                    and 1 <= tpage <= num_pages
                    and len(ttitle) >= 2
                    and lvl <= 3
                    and not _TOC_VIS_BOOKMARK_RE.match(ttitle)
                    and not _RUNNING_NOISE_RE.match(ttitle)
                ):
                    clean_toc.append({"level": lvl, "title": ttitle, "norm": _norm_heading_key(ttitle), "page": tpage, "matched": False})
        use_toc = len(clean_toc) >= 3
        toc_by_page: dict[int, list[dict[str, Any]]] = {}
        for te in clean_toc:
            toc_by_page.setdefault(te["page"], []).append(te)

        crops_skipped = 0
        for rp in raw_pages:
            pno = rp["page"]
            page_obj = doc[pno - 1]
            page_toc_entries = toc_by_page.get(pno, [])
            for b_idx, blk in enumerate(rp["blocks"], start=1):
                anchor = f"p{pno}:b{b_idx}"
                txt = blk["text"]
                one_check = txt.replace("\n", " ").strip()
                norm_check = _norm_heading_key(one_check)

                matched_toc_title: str | None = None
                if use_toc and page_toc_entries and len(one_check) <= 140 and norm_check:
                    for te in page_toc_entries:
                        if te["matched"] or not te["norm"]:
                            continue
                        tn = te["norm"]
                        if (
                            norm_check == tn
                            or norm_check.startswith(tn + " ")
                            or (len(tn) >= 6 and tn in norm_check and len(norm_check) <= len(tn) + 18)
                        ):
                            te["matched"] = True
                            matched_toc_title = te["title"]
                            break

                is_sec_heading = False
                sec_title_str = one_check
                if matched_toc_title is not None:
                    is_sec_heading = True
                    sec_title_str = matched_toc_title
                elif not use_toc:
                    if (
                        one_check not in repeated_headers
                        and (
                            blk.get("split_lead_heading")
                            or _detect_heading(txt, blk["max_font_size"], body_font, blk["is_bold"], blk["bbox"], rp["height"])
                        )
                        and not (pno == 1 and b_idx <= 2)
                    ):
                        is_sec_heading = True

                if is_sec_heading:
                    sec_id = f"S{len(sections)}"
                    cur_sec = {
                        "id": sec_id,
                        "title": sec_title_str,
                        "page": pno,
                        "anchor": anchor,
                        "block_ids": [],
                    }
                    sections.append(cur_sec)

                rec = {
                    "anchor": anchor,
                    "page": pno,
                    "section_id": cur_sec["id"],
                    "bbox": blk["bbox"],
                    "text": txt,
                    "is_heading": (cur_sec["anchor"] == anchor),
                    "ocr": bool(blk.get("ocr", False)),
                }
                blocks.append(rec)
                cur_sec["block_ids"].append(anchor)

                # Detect Figure or Table caption
                one_line = txt.replace("\n", " ").strip()
                m_fig = _FIG_CAPTION_RE.match(one_line)
                m_tab = _TAB_CAPTION_RE.match(one_line) if not m_fig else None
                if m_fig or m_tab:
                    kind = "figure" if m_fig else "table"
                    m = m_fig or m_tab
                    assert m is not None
                    ref_id = _canonical_ref_id(kind, m.group(1), m.group(2))
                    cap_body = one_line
                    # Only treat as real caption if substantive and starts cleanly with caption separator
                    if ref_id not in seen_vis_ids and len(cap_body) >= 14:
                        seen_vis_ids.add(ref_id)
                        vtype, vnote = classify_visual_type(kind, cap_body)
                        crop_info: dict[str, Any] = {"crop_path": None, "crop_confidence": "skipped_limit"}
                        if crops_done < max_crops:
                            slug = re.sub(r"[^A-Za-z0-9]+", "_", ref_id.lower()).strip("_")
                            crop_out = assets_dir / f"{slug}_p{pno}.png"
                            try:
                                crop_info = _crop_visual_region_fitz(
                                    page_obj, blk["bbox"], rp["blocks"], kind, crop_out,
                                    body_font_size=body_font, cap_font_size=blk.get("median_font_size", body_font),
                                )
                                crops_done += 1
                            except Exception as exc:
                                crop_info = {"crop_path": None, "crop_confidence": "failed", "error": str(exc)}
                                warnings.append(f"Figure crop failed for {ref_id} on p{pno}: {exc}")
                        else:
                            crops_skipped += 1

                        visual_registry.append({
                            "ref_id": ref_id,
                            "kind": kind,
                            "page": pno,
                            "caption_anchor": anchor,
                            "caption": cap_body[:1200],
                            "auto_visual_type": vtype,
                            "visual_type_guidance": vnote,
                            "crop": crop_info,
                            "discussed_in_anchors": [],
                        })

                # Detect numbered equations
                if len(txt) <= 320 and ("=" in txt or "∑" in txt or "∫" in txt or "∈" in txt):
                    meq = _EQ_NUM_RE.search(txt)
                    if meq:
                        eq_num = meq.group(1) or meq.group(2)
                        equations.append({
                            "eq_id": f"Eq. ({eq_num})",
                            "page": pno,
                            "anchor": anchor,
                            "text": one_line[:300],
                        })

            # Fallback for TOC entries on this page whose exact heading line did not match a standalone block
            if use_toc and page_toc_entries and rp["blocks"]:
                first_p_anc = f"p{pno}:b1"
                for te in page_toc_entries:
                    if not te["matched"] and te["level"] <= 2:
                        te["matched"] = True
                        sec_id = f"S{len(sections)}"
                        cur_sec = {
                            "id": sec_id,
                            "title": te["title"],
                            "page": pno,
                            "anchor": first_p_anc,
                            "block_ids": [],
                        }
                        sections.append(cur_sec)

        if crops_skipped > 0:
            warnings.append(
                f"{crops_skipped} visual(s) exceeded auto-crop cap ({max_crops}) and were marked skipped_limit; "
                "use `run.py crop --work WORK --page P --bbox x0,y0,x1,y1 --name out.png` to extract any needed figure on demand."
            )

        # Link in-text mentions to visual_registry
        vis_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for v in visual_registry:
            mnum = re.search(r"([A-Za-z]?\d+)$", v["ref_id"])
            if mnum:
                vis_by_key.setdefault((v["kind"], mnum.group(1).lower()), []).append(v)

        for blk in blocks:
            for m in _IN_TEXT_FIG_RE.finditer(blk["text"]):
                for v in vis_by_key.get(("figure", m.group(1).lower()), []):
                    if blk["anchor"] != v["caption_anchor"] and blk["anchor"] not in v["discussed_in_anchors"]:
                        v["discussed_in_anchors"].append(blk["anchor"])
            for m in _IN_TEXT_TAB_RE.finditer(blk["text"]):
                for v in vis_by_key.get(("table", m.group(1).lower()), []):
                    if blk["anchor"] != v["caption_anchor"] and blk["anchor"] not in v["discussed_in_anchors"]:
                        v["discussed_in_anchors"].append(blk["anchor"])

        # Extract structured table previews via pdfplumber + PyMuPDF booktabs word-gap fallback
        table_visuals = [v for v in visual_registry if v["kind"] == "table"]
        table_pages = sorted({v["page"] for v in table_visuals})
        extracted_tables: list[dict[str, Any]] = []
        if table_pages:
            plumber_by_page: dict[int, list[dict[str, Any]]] = {}
            try:
                import pdfplumber  # type: ignore
                with pdfplumber.open(str(pdf_path)) as plumber_doc:
                    for tp in table_pages[:12]:
                        if 1 <= tp <= len(plumber_doc.pages):
                            pp = plumber_doc.pages[tp - 1]
                            raw_tabs = pp.extract_tables() or []
                            max_cols = max((max((len(r) for r in rt if r), default=0) for rt in raw_tabs), default=0)
                            strategy_used = "default_lines"
                            if not raw_tabs or max_cols <= 1:
                                alt_tabs = pp.extract_tables(table_settings={"vertical_strategy": "text", "horizontal_strategy": "lines"}) or []
                                alt_cols = max((max((len(r) for r in rt if r), default=0) for rt in alt_tabs), default=0)
                                if alt_cols > max_cols:
                                    raw_tabs = alt_tabs
                                    max_cols = alt_cols
                                    strategy_used = "text_vertical_lines_horizontal"
                            page_entries: list[dict[str, Any]] = []
                            for t_i, rt in enumerate(raw_tabs[:4], start=1):
                                clean_rows = [
                                    [(_clean_text(c) if isinstance(c, str) else "") for c in row]
                                    for row in rt if row and any(isinstance(c, str) and c.strip() for c in row)
                                ]
                                if clean_rows:
                                    ncols = max(len(r) for r in clean_rows)
                                    page_entries.append({
                                        "page": tp,
                                        "table_index_on_page": t_i,
                                        "strategy": strategy_used,
                                        "low_confidence_single_col": ncols <= 1,
                                        "rows_count": len(clean_rows),
                                        "cols_count": ncols,
                                        "preview_rows": clean_rows[:12],
                                    })
                            plumber_by_page[tp] = page_entries
            except Exception as exc:
                warnings.append(f"pdfplumber table extraction skipped: {exc}")

            for tp in table_pages[:12]:
                p_entries = plumber_by_page.get(tp, [])
                best_p_cols = max((e["cols_count"] for e in p_entries), default=0)
                if p_entries and best_p_cols >= 2:
                    extracted_tables.extend(p_entries)
                    continue
                # Fallback for borderless/booktabs tables: PyMuPDF word-x-gap parser inside detected table crop bbox
                tp_vis = [v for v in table_visuals if v["page"] == tp]
                fitz_entries: list[dict[str, Any]] = []
                for t_i, tv in enumerate(tp_vis[:4], start=1):
                    bb = (tv.get("crop") or {}).get("bbox_pt")
                    if bb:
                        bt_rows = _extract_booktabs_table_fitz(doc[tp - 1], bb)
                        if bt_rows:
                            ncols = max(len(r) for r in bt_rows)
                            fitz_entries.append({
                                "ref_id": tv["ref_id"],
                                "page": tp,
                                "table_index_on_page": t_i,
                                "strategy": "fitz_booktabs_word_gap",
                                "low_confidence_single_col": ncols <= 1,
                                "rows_count": len(bt_rows),
                                "cols_count": ncols,
                                "preview_rows": bt_rows[:12],
                            })
                if fitz_entries:
                    extracted_tables.extend(fitz_entries)
                elif p_entries:
                    extracted_tables.extend(p_entries)

        total_chars = sum(len(b["text"]) for b in blocks)
        extract_status = "ok"
        if total_chars < 150:
            extract_status = "partial" if blocks else "refused"
            warnings.append("Very little text extracted from PDF; document may be scanned or image-only.")

        return {
            "extract_status": extract_status,
            "refusal_reason": "no_extractable_text" if extract_status == "refused" else None,
            "backend": "pymupdf",
            "source_path": str(pdf_path.resolve()),
            "source_sha256": sha256_file(pdf_path),
            "paper_title": detected_title or pdf_path.stem,
            "pages": num_pages,
            "toc_entries": len(toc),
            "heading_method": "toc" if use_toc else "font-size+pattern",
            "scanned_pages": scanned_pages,
            "formula_image_pages": formula_image_pages,
            "blocks": blocks,
            "sections": sections,
            "visual_registry": visual_registry,
            "extracted_tables": extracted_tables,
            "equations": equations[:60],
            "warnings": warnings,
        }
    finally:
        doc.close()


def _extract_pdf_fallback(pdf_path: Path) -> dict[str, Any]:
    """Fallback PDF extractor using pypdf or pdftotext when PyMuPDF is unavailable."""
    warnings: list[str] = []
    pages_text: list[str] = []
    backend = "none"

    try:
        from pypdf import PdfReader  # type: ignore
        reader = PdfReader(str(pdf_path))
        if reader.is_encrypted:
            return {
                "extract_status": "refused",
                "refusal_reason": "encrypted_pdf_requires_password",
                "backend": "pypdf",
                "pages": 0,
                "blocks": [],
                "sections": [],
                "visual_registry": [],
                "equations": [],
                "warnings": ["PDF is encrypted and requires a password."],
            }
        for page in reader.pages:
            pages_text.append(_clean_text(page.extract_text() or ""))
        backend = "pypdf"
    except Exception as exc:
        warnings.append(f"pypdf unavailable/failed: {exc}")
        if shutil.which("pdftotext"):
            try:
                proc = subprocess.run(["pdftotext", str(pdf_path), "-"], capture_output=True, text=True, timeout=60)
                if proc.returncode == 0 and proc.stdout:
                    pages_text = [_clean_text(p) for p in proc.stdout.split("\x0c") if p.strip()]
                    backend = "pdftotext"
            except Exception as exc2:
                warnings.append(f"pdftotext failed: {exc2}")

    if not pages_text:
        # Heuristic byte scan for /Encrypt marker even when all PDF libraries are absent
        try:
            sz = pdf_path.stat().st_size
            with open(pdf_path, "rb") as fb:
                head = fb.read(min(sz, 65536))
                tail = b""
                if sz > 65536:
                    fb.seek(max(0, sz - 131072))
                    tail = fb.read(131072)
            if re.search(rb"/Encrypt\b", head) or re.search(rb"/Encrypt\b", tail):
                return {
                    "extract_status": "refused",
                    "refusal_reason": "encrypted_pdf_requires_password",
                    "backend": "byte-heuristic",
                    "source_path": str(pdf_path.resolve()),
                    "source_sha256": sha256_file(pdf_path),
                    "paper_title": None,
                    "pages": 0,
                    "blocks": [],
                    "sections": [],
                    "visual_registry": [],
                    "equations": [],
                    "warnings": warnings + ["PDF contains /Encrypt marker (encrypted/password-protected); refusing instead of fabricating content."],
                }
        except Exception:
            pass
        return {
            "extract_status": "refused",
            "refusal_reason": "no_pdf_extractor_succeeded",
            "backend": backend,
            "source_path": str(pdf_path.resolve()),
            "source_sha256": sha256_file(pdf_path),
            "paper_title": None,
            "pages": 0,
            "blocks": [],
            "sections": [],
            "visual_registry": [],
            "equations": [],
            "warnings": warnings + ["No PDF text extractor succeeded."],
        }

    blocks: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = [{"id": "S0", "title": "Front Matter", "page": 1, "anchor": "p1:b1", "block_ids": []}]
    cur_sec = sections[0]
    visual_registry: list[dict[str, Any]] = []
    seen_vis: set[str] = set()

    for pno, ptxt in enumerate(pages_text, start=1):
        paras = [p.strip() for p in re.split(r"\n{2,}", ptxt) if p.strip()]
        for b_idx, para in enumerate(paras, start=1):
            anchor = f"p{pno}:b{b_idx}"
            if _HEADING_KEYWORDS.match(para) and len(para) <= 100:
                cur_sec = {"id": f"S{len(sections)}", "title": para, "page": pno, "anchor": anchor, "block_ids": []}
                sections.append(cur_sec)
            blocks.append({"anchor": anchor, "page": pno, "section_id": cur_sec["id"], "bbox": None, "text": para, "is_heading": cur_sec["anchor"] == anchor, "ocr": False})
            cur_sec["block_ids"].append(anchor)
            one = para.replace("\n", " ")
            mf = _FIG_CAPTION_RE.match(one)
            mt = _TAB_CAPTION_RE.match(one) if not mf else None
            if mf or mt:
                kind = "figure" if mf else "table"
                m = mf or mt
                assert m is not None
                ref_id = _canonical_ref_id(kind, m.group(1), m.group(2))
                if ref_id not in seen_vis:
                    seen_vis.add(ref_id)
                    vtype, vnote = classify_visual_type(kind, one)
                    visual_registry.append({
                        "ref_id": ref_id, "kind": kind, "page": pno, "caption_anchor": anchor,
                        "caption": one[:1200], "auto_visual_type": vtype, "visual_type_guidance": vnote,
                        "crop": {"crop_path": None, "crop_confidence": "unavailable_without_pymupdf"},
                        "discussed_in_anchors": [],
                    })

    return {
        "extract_status": "partial",
        "refusal_reason": None,
        "backend": backend,
        "source_path": str(pdf_path.resolve()),
        "source_sha256": sha256_file(pdf_path),
        "paper_title": (blocks[0]["text"].splitlines()[0][:160] if blocks else pdf_path.stem),
        "pages": len(pages_text),
        "toc_entries": 0,
        "heading_method": "pattern-only",
        "scanned_pages": [],
        "formula_image_pages": [],
        "blocks": blocks,
        "sections": sections,
        "visual_registry": visual_registry,
        "extracted_tables": [],
        "equations": [],
        "warnings": warnings + ["Fallback text-only PDF backend used; visual figure cropping unavailable without PyMuPDF."],
    }


def _extract_xml_jats(xml_path: Path) -> dict[str, Any]:
    """Extract structured blocks (including nested lists), sections, figures, and full tables from JATS XML."""
    raw = read_text(xml_path)
    root = ET.fromstring(raw)

    def local_tag(tag: str) -> str:
        return tag.split("}")[-1].lower() if isinstance(tag, str) else ""

    def elem_text(el: ET.Element | None, skip_tags: set[str] | None = None) -> str:
        if el is None:
            return ""
        skip = skip_tags or set()
        parts: list[str] = []

        def walk(node: ET.Element) -> None:
            if node.text:
                parts.append(node.text)
            for child in node:
                lt = local_tag(child.tag)
                if lt in skip:
                    if child.tail:
                        parts.append(" " + child.tail)
                    continue
                if lt in ("p", "title", "tr", "br", "label", "list-item"):
                    parts.append(" ")
                walk(child)
                if child.tail:
                    parts.append(child.tail)

        walk(el)
        return _clean_text("".join(parts))

    def parse_xml_table(tw: ET.Element) -> list[list[str]]:
        rows_out: list[list[str]] = []
        for tr in tw.findall(".//tr"):
            cells: list[str] = []
            for cell in tr:
                if local_tag(cell.tag) in ("th", "td"):
                    cells.append(elem_text(cell))
            if any(c.strip() for c in cells):
                rows_out.append(cells)
        return rows_out

    title = elem_text(root.find(".//article-title")) or xml_path.stem
    blocks: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = [{"id": "S0", "title": "Abstract & Front Matter", "page": 1, "anchor": "p1:b1", "block_ids": []}]
    cur_sec = sections[0]
    visual_registry: list[dict[str, Any]] = []
    extracted_tables: list[dict[str, Any]] = []
    b_idx = 0
    seen_p_ids: set[int] = set()

    def add_block(text: str, is_heading: bool = False) -> str:
        nonlocal b_idx
        b_idx += 1
        anc = f"p1:b{b_idx}"
        blocks.append({"anchor": anc, "page": 1, "section_id": cur_sec["id"], "bbox": None, "text": text, "is_heading": is_heading, "ocr": False})
        cur_sec["block_ids"].append(anc)
        return anc

    _NESTED_BLOCK_CONTAINERS = {"list", "list-item", "boxed-text", "notes", "def-list", "def-item", "def", "disp-quote", "ack", "app-group", "app"}

    def walk_container(container: ET.Element) -> None:
        nonlocal cur_sec
        for child in container:
            lt = local_tag(child.tag)
            if lt == "sec":
                stitle = elem_text(child.find("title"))
                if stitle:
                    cur_sec = {"id": f"S{len(sections)}", "title": stitle, "page": 1, "anchor": f"p1:b{b_idx + 1}", "block_ids": []}
                    sections.append(cur_sec)
                    add_block(stitle, is_heading=True)
                walk_container(child)
            elif lt == "p":
                if id(child) in seen_p_ids:
                    continue
                seen_p_ids.add(id(child))
                has_nested = any(local_tag(sub.tag) in _NESTED_BLOCK_CONTAINERS for sub in child)
                if has_nested:
                    # Emit <p>'s own intro prose without swallowing nested protocol lists/disp-quotes, then recurse
                    own_t = elem_text(child, skip_tags={"fig", "table-wrap"} | _NESTED_BLOCK_CONTAINERS)
                    if own_t:
                        add_block(own_t, is_heading=False)
                    walk_container(child)
                else:
                    # Skip embedded <fig> and <table-wrap> inside <p> to prevent caption/table cell concatenation
                    t = elem_text(child, skip_tags={"fig", "table-wrap"})
                    if t:
                        add_block(t, is_heading=False)
            elif lt in _NESTED_BLOCK_CONTAINERS:
                walk_container(child)

    for ab_sec in root.findall(".//abstract"):
        walk_container(ab_sec)

    body = root.find(".//body")
    if body is not None:
        walk_container(body)

    all_figs = list(root.findall(".//fig"))
    explicit_fig_labels = {elem_text(f.find("label")) for f in all_figs if elem_text(f.find("label"))}
    used_fig_labels: set[str] = set()
    fig_seq = 0
    unnum_fig_seq = 0
    for fig in all_figs:
        fig_seq += 1
        raw_label = elem_text(fig.find("label"))
        xml_id = fig.attrib.get("id", "")
        if raw_label:
            label = raw_label
        elif explicit_fig_labels:
            unnum_fig_seq += 1
            label = f"Unnumbered Fig. {unnum_fig_seq}"
        else:
            label = f"Fig. {fig_seq}"
        while label in used_fig_labels:
            unnum_fig_seq += 1
            label = f"Unnumbered Fig. {unnum_fig_seq}"
        used_fig_labels.add(label)
        cap = elem_text(fig.find("caption"))
        full_cap = f"{label}: {cap}".strip(": ") if cap else f"{label} (caption not provided in XML; id={xml_id or fig_seq})"
        anc = add_block(full_cap, is_heading=False)
        vtype, vnote = classify_visual_type("figure", full_cap)
        visual_registry.append({
            "ref_id": label, "xml_id": xml_id or None, "kind": "figure", "page": 1, "caption_anchor": anc,
            "caption": full_cap[:1200], "auto_visual_type": vtype, "visual_type_guidance": vnote,
            "crop": {"crop_path": None, "crop_confidence": "xml_no_raster"}, "discussed_in_anchors": [],
        })

    all_tws = list(root.findall(".//table-wrap"))
    explicit_tab_labels = {elem_text(tw.find("label")) for tw in all_tws if elem_text(tw.find("label"))}
    used_tab_labels: set[str] = set()
    tab_seq = 0
    unnum_tab_seq = 0
    for tw in all_tws:
        tab_seq += 1
        raw_label = elem_text(tw.find("label"))
        xml_id = tw.attrib.get("id", "")
        if raw_label:
            label = raw_label
        elif explicit_tab_labels:
            unnum_tab_seq += 1
            label = f"Unnumbered Table {unnum_tab_seq}"
        else:
            label = f"Table {tab_seq}"
        while label in used_tab_labels:
            unnum_tab_seq += 1
            label = f"Unnumbered Table {unnum_tab_seq}"
        used_tab_labels.add(label)
        cap = elem_text(tw.find("caption"))
        rows_2d = parse_xml_table(tw)
        full_cap = f"{label}: {cap}".strip(": ") if cap else f"{label} (XML table; id={xml_id or tab_seq})"
        cap_anc = add_block(full_cap, is_heading=False)
        if rows_2d:
            # Also store a clean pipe-delimited block so inspect/search/evidence_audit can cite table cells verbatim
            row_lines = [" | ".join(r) for r in rows_2d[:40]]
            add_block(f"{label} data:\n" + "\n".join(row_lines), is_heading=False)
            extracted_tables.append({
                "ref_id": label,
                "xml_id": xml_id or None,
                "page": 1,
                "table_index_on_page": tab_seq,
                "caption": full_cap[:400],
                "rows_count": len(rows_2d),
                "cols_count": max(len(r) for r in rows_2d),
                "preview_rows": rows_2d[:15],
            })
        visual_registry.append({
            "ref_id": label, "xml_id": xml_id or None, "kind": "table", "page": 1, "caption_anchor": cap_anc,
            "caption": full_cap[:1200], "auto_visual_type": "table_quantitative",
            "visual_type_guidance": "JATS XML table with parsed row/column data.", "crop": {"crop_path": None, "crop_confidence": "xml_table"},
            "discussed_in_anchors": [],
        })

    return {
        "extract_status": "ok" if blocks else "refused",
        "refusal_reason": None if blocks else "empty_xml",
        "backend": "jats-xml",
        "source_path": str(xml_path.resolve()),
        "source_sha256": sha256_file(xml_path),
        "paper_title": title,
        "pages": 1,
        "toc_entries": len(sections),
        "heading_method": "jats-xml",
        "scanned_pages": [],
        "formula_image_pages": [],
        "blocks": blocks,
        "sections": sections,
        "visual_registry": visual_registry,
        "extracted_tables": extracted_tables,
        "equations": [],
        "warnings": [],
    }


def _extract_text_like(text_path: Path) -> dict[str, Any]:
    raw = read_text(text_path)
    lines = raw.splitlines()
    blocks: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = [{"id": "S0", "title": "Front Matter", "page": 1, "anchor": "p1:b1", "block_ids": []}]
    cur_sec = sections[0]
    visual_registry: list[dict[str, Any]] = []
    seen_vis: set[str] = set()
    title = text_path.stem

    buf: list[str] = []
    b_idx = 0

    def flush() -> None:
        nonlocal b_idx, cur_sec, title
        txt = _clean_text("\n".join(buf))
        buf.clear()
        if not txt:
            return
        b_idx += 1
        anc = f"p1:b{b_idx}"
        m_md = re.match(r"^(#{1,4})\s+(.+)$", txt)
        m_tex = re.match(r"^\\(?:sub)*section\*?\{([^}]+)\}", txt)
        is_h = False
        if m_md:
            is_h = True
            if m_md.group(1) == "#" and title == text_path.stem:
                title = m_md.group(2).strip()
            else:
                cur_sec = {"id": f"S{len(sections)}", "title": m_md.group(2).strip(), "page": 1, "anchor": anc, "block_ids": []}
                sections.append(cur_sec)
        elif m_tex:
            is_h = True
            cur_sec = {"id": f"S{len(sections)}", "title": m_tex.group(1).strip(), "page": 1, "anchor": anc, "block_ids": []}
            sections.append(cur_sec)
        blocks.append({"anchor": anc, "page": 1, "section_id": cur_sec["id"], "bbox": None, "text": txt, "is_heading": is_h, "ocr": False})
        cur_sec["block_ids"].append(anc)
        one = txt.replace("\n", " ")
        mf = _FIG_CAPTION_RE.match(one)
        mt = _TAB_CAPTION_RE.match(one) if not mf else None
        if mf or mt:
            kind = "figure" if mf else "table"
            m = mf or mt
            assert m is not None
            ref_id = _canonical_ref_id(kind, m.group(1), m.group(2))
            if ref_id not in seen_vis:
                seen_vis.add(ref_id)
                vtype, vnote = classify_visual_type(kind, one)
                visual_registry.append({
                    "ref_id": ref_id, "kind": kind, "page": 1, "caption_anchor": anc,
                    "caption": one[:1200], "auto_visual_type": vtype, "visual_type_guidance": vnote,
                    "crop": {"crop_path": None, "crop_confidence": "text_source"}, "discussed_in_anchors": [],
                })

    for ln in lines:
        if not ln.strip():
            flush()
        elif re.match(r"^#{1,4}\s+", ln) or re.match(r"^\\(?:sub)*section\*?\{", ln):
            flush()
            buf.append(ln)
            flush()
        else:
            buf.append(ln)
    flush()

    return {
        "extract_status": "ok" if blocks else "refused",
        "refusal_reason": None if blocks else "empty_text_source",
        "backend": text_path.suffix.lower().lstrip(".") or "text",
        "source_path": str(text_path.resolve()),
        "source_sha256": sha256_file(text_path),
        "paper_title": title,
        "pages": 1,
        "toc_entries": len(sections),
        "heading_method": "markdown-or-text",
        "scanned_pages": [],
        "formula_image_pages": [],
        "blocks": blocks,
        "sections": sections,
        "visual_registry": visual_registry,
        "extracted_tables": [],
        "equations": [],
        "warnings": [],
    }


def extract_paper(paper_path: Path, assets_dir: Path, max_crops: int = 24) -> dict[str, Any]:
    """Dispatch paper extraction across PDF, JATS XML, Markdown, TeX, and JSON."""
    if not paper_path.is_file():
        return {
            "extract_status": "refused",
            "refusal_reason": f"paper_file_not_found: {paper_path}",
            "backend": "none",
            "pages": 0,
            "blocks": [],
            "sections": [],
            "visual_registry": [],
            "equations": [],
            "warnings": [f"Paper file does not exist: {paper_path}"],
        }
    ext = paper_path.suffix.lower()
    if ext == ".pdf":
        try:
            try:
                import pymupdf as fitz  # noqa: F401
            except ImportError:
                import fitz  # noqa: F401
            return _extract_pdf_fitz(paper_path, assets_dir, max_crops=max_crops)
        except ImportError:
            return _extract_pdf_fallback(paper_path)
    if ext == ".xml":
        try:
            return _extract_xml_jats(paper_path)
        except Exception as exc:
            res = _extract_text_like(paper_path)
            res["warnings"].append(f"XML parse fell back to plain text: {exc}")
            return res
    return _extract_text_like(paper_path)


def search_paper_index(paper_index: dict[str, Any], query: str, limit: int = 12) -> list[dict[str, Any]]:
    """Case-insensitive keyword/phrase search over indexed blocks."""
    tokens = [t.lower() for t in re.findall(r"[\w.%±-]+|[\u4e00-\u9fff]+", query) if len(t) >= 2]
    q_low = query.lower().strip()
    scored: list[tuple[float, dict[str, Any]]] = []
    for blk in paper_index.get("blocks", []):
        tl = blk["text"].lower()
        score = 0.0
        if q_low and q_low in tl:
            score += 5.0
        for tok in tokens:
            if tok in tl:
                score += 1.0
        if score > 0:
            scored.append((score, blk))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["page"], pair[1]["anchor"]))
    return [
        {
            "score": round(sc, 2),
            "anchor": b["anchor"],
            "page": b["page"],
            "section_id": b["section_id"],
            "text": b["text"][:600],
        }
        for sc, b in scored[:limit]
    ]
