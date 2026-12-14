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
    r"^(?:(Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?\.?|图)\s*([A-Za-z]?\d+[a-zA-Z]?))\s*[:.：—–\-]?\s*(.*)",
    re.I | re.S,
)
_TAB_CAPTION_RE = re.compile(
    r"^(?:(Extended\s+Data\s+|Supplementary\s+)?(?:Table|Tab\.?|表)\s*([A-Za-z]?\d+[a-zA-Z]?))\s*[:.：—–\-]?\s*(.*)",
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
    s = s.replace("\u00ad", "")  # soft hyphen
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
    r"Published\s+as\s+a\s+conference|Preprint\.|Provided\s+proper\s+attribution)",
    re.I,
)


def _detect_heading(text: str, max_font_size: float, body_font_size: float, is_bold: bool, bbox: list[float], page_h: float) -> bool:
    line = text.strip().replace("\n", " ")
    if not line or len(line) > 130 or len(line) < 3:
        return False
    # Ignore running headers/footers near top/bottom margins and arXiv/DOI stamps
    if page_h > 0 and (bbox[1] < page_h * 0.065 or bbox[3] > page_h * 0.945):
        return False
    if _RUNNING_NOISE_RE.match(line):
        return False
    # Ignore isolated figure subpanel letters like "a c" or "b d e" or equations
    if re.fullmatch(r"[a-z](?:\s+[a-z]){0,5}", line):
        return False
    if any(sym in line for sym in ("=", "·", "∑", "∫", "√", "≤", "≥")):
        return False
    if _FIG_CAPTION_RE.match(line) or _TAB_CAPTION_RE.match(line):
        return False
    if _HEADING_KEYWORDS.match(line) and len(line) <= 75:
        return True
    # Numbered heading like "2.1 Method Overview"
    if re.match(r"^(?:[1-9]\d?(?:\.\d+){0,2}|[IVX]{1,4}\.)\s+[A-Z\u4e00-\u9fff]", line):
        if len(line) <= 95 and (max_font_size >= body_font_size * 1.03 or is_bold):
            return True
    if max_font_size >= body_font_size * 1.18 and len(line) <= 90 and not line.endswith("."):
        return True
    return False


def _crop_visual_region_fitz(
    page: Any,
    cap_bbox: list[float],
    page_blocks: list[dict[str, Any]],
    kind: str,
    out_path: Path,
    dpi: int = 200,
) -> dict[str, Any]:
    """Crop a figure or table region cleanly, including figure text labels while excluding captions and body prose."""
    pw, ph = float(page.rect.width), float(page.rect.height)
    cx0, cy0, cx1, cy1 = cap_bbox
    margin = 6.0
    header_floor = ph * 0.065

    # Collect visual primitives (embedded images + vector drawing clusters)
    vis_boxes: list[tuple[float, float, float, float]] = []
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
            w, h = float(r.width), float(r.height)
            if (w > 8 or h > 8) and w < pw * 0.98 and h < ph * 0.90 and float(r.y0) >= header_floor * 0.7:
                vis_boxes.append((float(r.x0), float(r.y0), float(r.x1), float(r.y1)))
    except Exception:
        pass

    # Identify prose paragraphs (long text blocks) vs short figure labels/axes/subpanel titles
    prose_blocks = [
        b["bbox"] for b in page_blocks
        if len(b["text"]) >= 110
        and b["bbox"] != cap_bbox
        and not _FIG_CAPTION_RE.match(b["text"].replace("\n", " "))
        and not _TAB_CAPTION_RE.match(b["text"].replace("\n", " "))
    ]
    label_blocks = [
        b["bbox"] for b in page_blocks
        if 1 <= len(b["text"]) < 110
        and b["bbox"] != cap_bbox
        and b["bbox"][1] >= header_floor
        and b["bbox"][3] <= ph * 0.94
        and not _RUNNING_NOISE_RE.match(b["text"].strip())
        and not _FIG_CAPTION_RE.match(b["text"].replace("\n", " "))
        and not _TAB_CAPTION_RE.match(b["text"].replace("\n", " "))
    ]

    # Determine horizontal search band: wide figures or pages without side-by-side prose use full page width
    cap_w = cx1 - cx0
    side_prose = [
        pb for pb in prose_blocks
        if pb[3] <= cy0 + 8 and pb[1] >= header_floor
        and (pb[2] - pb[0]) < pw * 0.52
    ]
    if cap_w >= pw * 0.44 or not side_prose:
        band_x0, band_x1 = pw * 0.02, pw * 0.98
    elif (cx0 + cx1) / 2.0 < pw * 0.5:
        band_x0, band_x1 = pw * 0.02, pw * 0.52
    else:
        band_x0, band_x1 = pw * 0.48, pw * 0.98

    def horiz_overlap(b: tuple[float, float, float, float]) -> bool:
        return min(b[2], band_x1) - max(b[0], band_x0) > 10.0

    # Find vertical prose barrier above/below caption so figure crop never swallows unrelated body prose
    prose_above_y = [pb[3] for pb in prose_blocks if pb[3] <= cy0 - 30 and horiz_overlap(tuple(pb))]
    upper_limit = max([header_floor] + prose_above_y)
    prose_below_y = [pb[1] for pb in prose_blocks if pb[1] >= cy1 + 30 and horiz_overlap(tuple(pb))]
    lower_limit = min([ph * 0.94] + prose_below_y)

    above_boxes = [
        b for b in vis_boxes
        if horiz_overlap(b) and b[3] <= cy0 - 1.0 and b[1] >= max(header_floor * 0.8, upper_limit - 6.0)
    ]
    below_boxes = [
        b for b in vis_boxes
        if horiz_overlap(b) and b[1] >= cy1 + 1.0 and b[3] <= min(ph - margin, lower_limit + 6.0)
    ]

    prefer_below = (kind == "table")
    going_below = bool(prefer_below and below_boxes) or (not above_boxes and bool(below_boxes))
    chosen = below_boxes if going_below else above_boxes

    confidence = "medium"
    if chosen:
        rx0 = min(b[0] for b in chosen)
        ry0 = min(b[1] for b in chosen)
        rx1 = max(b[2] for b in chosen)
        ry1 = max(b[3] for b in chosen)

        # Expand to include nearby figure/axis/title text labels sitting cleanly in the figure band
        for lb in label_blocks:
            lx0, ly0, lx1, ly1 = lb
            if going_below:
                in_y = (ly0 >= cy1 + 1.0) and (ly1 <= min(lower_limit, ry1 + 28.0)) and (ly0 >= ry0 - 28.0)
            else:
                in_y = (ly1 <= cy0 - 2.5) and (ly0 >= max(upper_limit, ry0 - 34.0)) and (ly1 <= ry1 + 24.0)
            in_x = (lx1 >= rx0 - 55.0) and (lx0 <= rx1 + 55.0) and (lx0 >= band_x0 - 10.0) and (lx1 <= band_x1 + 10.0)
            if in_y and in_x:
                rx0 = min(rx0, lx0)
                ry0 = min(ry0, ly0)
                rx1 = max(rx1, lx1)
                ry1 = max(ry1, ly1)

        rx0 = max(margin, rx0 - 8.0)
        ry0 = max(header_floor * 0.75, ry0 - 8.0)
        rx1 = min(pw - margin, rx1 + 8.0)
        if going_below:
            ry0 = max(cy1 + 2.0, ry0)
            ry1 = min(ph - margin, ry1 + 8.0)
        else:
            ry1 = min(cy0 - 3.0, ry1 + 6.0)

        if (rx1 - rx0) >= 80 and (ry1 - ry0) >= 55:
            confidence = "high" if (ry1 - ry0) <= ph * 0.82 else "medium"
        else:
            chosen = []

    if not chosen:
        if prefer_below:
            ry0 = max(margin, cy1 + 3.0)
            ry1 = min(ph - margin, lower_limit - 6.0)
        else:
            ry1 = min(ph - margin, cy0 - 3.0)
            ry0 = max(header_floor, upper_limit + 6.0)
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
                for ln in blk.get("lines", []):
                    spans_text = []
                    for sp in ln.get("spans", []):
                        t = sp.get("text", "")
                        if t:
                            spans_text.append(t)
                            sz = float(sp.get("size", 10.0))
                            sizes.append(sz)
                            all_font_sizes.append(round(sz, 1))
                            total_spans += 1
                            if (sp.get("flags", 0) & 16) or ("bold" in str(sp.get("font", "")).lower()):
                                bold_spans += 1
                    line_str = "".join(spans_text).strip()
                    if line_str:
                        lines_text.append(line_str)
                joined = _clean_text("\n".join(lines_text))
                if not joined:
                    continue
                text_chars += len(re.sub(r"\s+", "", joined))
                bbox = [round(float(x), 1) for x in blk.get("bbox", [0, 0, 0, 0])]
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

        # Detect paper title from page 1 largest non-stamp font block
        detected_title = (metadata.get("title") or "").strip()
        if raw_pages and (
            not detected_title
            or len(detected_title) < 6
            or detected_title.lower().startswith(("microsoft word", "arxiv:", "untitled"))
            or _RUNNING_NOISE_RE.match(detected_title)
        ):
            p1_w, p1_h = raw_pages[0]["width"], raw_pages[0]["height"]
            p1_top = [
                b for b in raw_pages[0]["blocks"]
                if b["bbox"][1] < p1_h * 0.42
                and (b["bbox"][2] - b["bbox"][0]) > p1_w * 0.12
                and len(b["text"]) >= 8
                and not _RUNNING_NOISE_RE.match(b["text"].strip())
            ]
            if p1_top:
                best = max(p1_top, key=lambda b: (b["max_font_size"], -b["bbox"][1]))
                detected_title = best["text"].replace("\n", " ").strip()

        # Identify repeated running headers/footers across >=2 pages
        header_counts: dict[str, int] = {}
        for rp in raw_pages:
            for blk in rp["blocks"]:
                one_h = blk["text"].replace("\n", " ").strip()
                if len(one_h) <= 120:
                    header_counts[one_h] = header_counts.get(one_h, 0) + 1
        repeated_headers = {k for k, cnt in header_counts.items() if cnt >= 2}

        for rp in raw_pages:
            pno = rp["page"]
            page_obj = doc[pno - 1]
            for b_idx, blk in enumerate(rp["blocks"], start=1):
                anchor = f"p{pno}:b{b_idx}"
                txt = blk["text"]
                one_check = txt.replace("\n", " ").strip()

                if (
                    one_check not in repeated_headers
                    and _detect_heading(txt, blk["max_font_size"], body_font, blk["is_bold"], blk["bbox"], rp["height"])
                    and not (pno == 1 and b_idx <= 2)
                ):
                    sec_id = f"S{len(sections)}"
                    cur_sec = {
                        "id": sec_id,
                        "title": txt.replace("\n", " ").strip(),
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
                    # Only treat as real caption if reasonably substantive or starts cleanly
                    if ref_id not in seen_vis_ids and len(cap_body) >= 12:
                        seen_vis_ids.add(ref_id)
                        vtype, vnote = classify_visual_type(kind, cap_body)
                        crop_info: dict[str, Any] = {"crop_path": None, "crop_confidence": "skipped_limit"}
                        if crops_done < max_crops:
                            slug = re.sub(r"[^A-Za-z0-9]+", "_", ref_id.lower()).strip("_")
                            crop_out = assets_dir / f"{slug}_p{pno}.png"
                            try:
                                crop_info = _crop_visual_region_fitz(page_obj, blk["bbox"], rp["blocks"], kind, crop_out)
                                crops_done += 1
                            except Exception as exc:
                                crop_info = {"crop_path": None, "crop_confidence": "failed", "error": str(exc)}
                                warnings.append(f"Figure crop failed for {ref_id} on p{pno}: {exc}")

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

        # Optionally extract structured table previews via pdfplumber for detected table pages
        table_pages = sorted({v["page"] for v in visual_registry if v["kind"] == "table"})
        extracted_tables: list[dict[str, Any]] = []
        if table_pages:
            try:
                import pdfplumber  # type: ignore
                with pdfplumber.open(str(pdf_path)) as plumber_doc:
                    for tp in table_pages[:12]:
                        if 1 <= tp <= len(plumber_doc.pages):
                            raw_tabs = plumber_doc.pages[tp - 1].extract_tables() or []
                            for t_i, rt in enumerate(raw_tabs[:4], start=1):
                                clean_rows = [
                                    [(_clean_text(c) if isinstance(c, str) else "") for c in row]
                                    for row in rt if row
                                ]
                                if clean_rows:
                                    extracted_tables.append({
                                        "page": tp,
                                        "table_index_on_page": t_i,
                                        "rows_count": len(clean_rows),
                                        "cols_count": max(len(r) for r in clean_rows),
                                        "preview_rows": clean_rows[:12],
                                    })
            except Exception as exc:
                warnings.append(f"pdfplumber table extraction skipped: {exc}")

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
            "heading_method": "toc+font+pattern" if toc else "font-size+pattern",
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
        return {
            "extract_status": "refused",
            "refusal_reason": "no_pdf_extractor_succeeded",
            "backend": backend,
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
    """Extract structured blocks, sections, and figures/tables from JATS XML papers."""
    raw = read_text(xml_path)
    root = ET.fromstring(raw)

    def elem_text(el: ET.Element | None) -> str:
        if el is None:
            return ""
        return _clean_text("".join(el.itertext()))

    title = elem_text(root.find(".//article-title")) or xml_path.stem
    blocks: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = [{"id": "S0", "title": "Abstract & Front Matter", "page": 1, "anchor": "p1:b1", "block_ids": []}]
    cur_sec = sections[0]
    visual_registry: list[dict[str, Any]] = []
    b_idx = 0

    for ab in root.findall(".//abstract//p"):
        t = elem_text(ab)
        if t:
            b_idx += 1
            anc = f"p1:b{b_idx}"
            blocks.append({"anchor": anc, "page": 1, "section_id": "S0", "bbox": None, "text": t, "is_heading": False, "ocr": False})
            cur_sec["block_ids"].append(anc)

    for sec in root.findall(".//body//sec"):
        stitle = elem_text(sec.find("title"))
        if stitle:
            b_idx += 1
            anc = f"p1:b{b_idx}"
            cur_sec = {"id": f"S{len(sections)}", "title": stitle, "page": 1, "anchor": anc, "block_ids": [anc]}
            sections.append(cur_sec)
            blocks.append({"anchor": anc, "page": 1, "section_id": cur_sec["id"], "bbox": None, "text": stitle, "is_heading": True, "ocr": False})
        for p in sec.findall("p"):
            t = elem_text(p)
            if t:
                b_idx += 1
                anc = f"p1:b{b_idx}"
                blocks.append({"anchor": anc, "page": 1, "section_id": cur_sec["id"], "bbox": None, "text": t, "is_heading": False, "ocr": False})
                cur_sec["block_ids"].append(anc)

    for fig in root.findall(".//fig"):
        label = elem_text(fig.find("label")) or fig.attrib.get("id", "Fig.")
        cap = elem_text(fig.find("caption"))
        full_cap = f"{label}: {cap}".strip(": ")
        b_idx += 1
        anc = f"p1:b{b_idx}"
        blocks.append({"anchor": anc, "page": 1, "section_id": cur_sec["id"], "bbox": None, "text": full_cap, "is_heading": False, "ocr": False})
        vtype, vnote = classify_visual_type("figure", full_cap)
        visual_registry.append({
            "ref_id": label, "kind": "figure", "page": 1, "caption_anchor": anc,
            "caption": full_cap[:1200], "auto_visual_type": vtype, "visual_type_guidance": vnote,
            "crop": {"crop_path": None, "crop_confidence": "xml_no_raster"}, "discussed_in_anchors": [],
        })

    for tw in root.findall(".//table-wrap"):
        label = elem_text(tw.find("label")) or tw.attrib.get("id", "Table")
        cap = elem_text(tw.find("caption"))
        full_cap = f"{label}: {cap}".strip(": ")
        b_idx += 1
        anc = f"p1:b{b_idx}"
        blocks.append({"anchor": anc, "page": 1, "section_id": cur_sec["id"], "bbox": None, "text": full_cap, "is_heading": False, "ocr": False})
        visual_registry.append({
            "ref_id": label, "kind": "table", "page": 1, "caption_anchor": anc,
            "caption": full_cap[:1200], "auto_visual_type": "table_quantitative",
            "visual_type_guidance": "JATS XML table caption.", "crop": {"crop_path": None, "crop_confidence": "xml_table"},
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
        "extracted_tables": [],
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


def extract_paper(paper_path: Path, assets_dir: Path) -> dict[str, Any]:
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
            return _extract_pdf_fitz(paper_path, assets_dir)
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
