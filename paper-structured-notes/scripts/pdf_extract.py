#!/usr/bin/env python3
"""pdf_extract.py — deterministic PDF & text/structured-paper → structured skeleton JSON.

Stage 1 of the pipeline. No LLM involved. Produces a skeleton that the
agent later fills in (summaries, knowledge points) using section text
that is already chunked, page-anchored, table-aware and reading-order corrected.

Usage:
    python pdf_extract.py INPUT_FILE OUT_DIR [--ocr-lang eng] [--max-pages N]

Outputs (under OUT_DIR):
    skeleton.json        full machine skeleton (sections, blocks, figures, tables)
    sections.md          one markdown block per section (for the agent to read)
    extract_report.json  run status, method used, anomalies, stats
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from dataclasses import asdict, dataclass, field
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

try:
    import pymupdf  # PyMuPDF >= 1.24 exposes `pymupdf`; older `fitz`
except ImportError:  # pragma: no cover
    try:
        import fitz as pymupdf  # type: ignore
    except ImportError:
        pymupdf = None  # type: ignore

# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

@dataclass
class Block:
    bid: str                 # anchor id, e.g. p3:b12
    page: int                # 1-based
    idx: int                 # index within page (reading order)
    kind: str                # heading | paragraph | caption | list | equation | table | artifact | figure_text | other
    text: str
    bbox: list[float] = field(default_factory=list)
    font_size: float = 0.0
    font: str = ""
    bold: bool = False
    section_path: list[str] = field(default_factory=list)
    column: int = 0
    source_para_id: str | None = None


@dataclass
class Section:
    sid: str                 # section id, e.g. "s3.2" or "s0" for preamble
    number: str              # "3.2" or "" for unnumbered
    title: str
    level: int
    anchor: str              # heading block id
    page_start: int
    page_end: int
    block_ids: list[str] = field(default_factory=list)
    parent: str = ""
    is_container: bool = False


@dataclass
class Figure:
    fid: str
    kind: str                # figure | table
    number: str              # "1", "2a", "" if unknown
    caption: str
    anchor: str
    page: int
    section_sid: str = ""
    mentioned_in_sids: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Regex & Helpers
# --------------------------------------------------------------------------- #

NUM_HEADING = re.compile(
    r"^\s*(?P<num>\d{1,2}(?:\.\d{1,2}){0,3})\.?\s+(?P<title>[A-Za-z0-9\u4e00-\u9fff][^\n]{1,80})\s*$"
)
ROMAN = re.compile(
    r"^\s*(?P<num>(?:X{1,3}|IX|IV|V?I{1,3}))(?P<sep>\.|\s)\s*(?P<title>[A-Z][^\n]{1,80})\s*$"
)
CN_HEADING = re.compile(
    r"^\s*(?P<num>(?:[一二三四五六七八九十百]+[、.．]|（[一二三四五六七八九十]+）|\([一二三四五六七八九十]+\)|第[一二三四五六七八九十\d]+[章节部分]))\s*(?P<title>[^\n]{1,60})\s*$"
)
APPENDIX_HEADING = re.compile(
    r"^\s*(?:Appendix\s+)?(?P<num>[A-Z](?:\.\d+)?)[.:\s]+\s*(?P<title>[A-Za-z0-9\u4e00-\u9fff][^\n]{2,80})\s*$"
)
CAPTION_RE = re.compile(
    r"^\s*(Figure\b|Fig\.|Table\b|Tab\.|图|表|Eq\.|Equation\b)\s*((?:[A-Z]?\d+|[IVX]+)(?:\.[0-9]+)?[a-z]?)(?P<sep>\s*[:：.|．\-–—]?)\s*(.*)$",
    re.I,
)
_CAPTION_PROSE_START_RE = re.compile(
    r"^(?:[a-z]{2,}\b|是|为|展示|给出|显示|列出|表明|比较|汇总|说明)",
)


def _match_caption(text: str) -> re.Match | None:
    """Match figure/table/equation captions while rejecting prose like 'Figure 1 shows ...'."""
    t = text.strip()
    m = CAPTION_RE.match(t)
    if not m:
        return None
    sep = (m.group("sep") or "").strip()
    rest = (m.group(4) or "").strip()
    if not sep and rest and _CAPTION_PROSE_START_RE.match(rest):
        return None
    return m
ABSTRACT_RE = re.compile(r"^\s*(abstract|summary|摘\s*要|提要)\b", re.I)
REFERENCES_RE = re.compile(r"^\s*(references|bibliography|参考文献|literature cited|works cited)\b", re.I)
ACK_RE = re.compile(r"^\s*(acknowledg(e)?ments?|致\s*谢|acknowledgements?)\b", re.I)
APPENDIX_RE = re.compile(r"^\s*(appendix|supplementary (materials?|information)|附录|补充材料)\b", re.I)
UNIT_RE = re.compile(
    r"^\s*\d+\.\d+\s*(?:GHz|MHz|kHz|Hz|nm|mm|cm|m|km|kg|g|mg|ug|µg|L|mL|dl|kV|V|mV|A|mA|W|kW|MeV|keV|eV|ns|ms|us|s|min|hr|h|ppm|ppb|wt|vol|%|°C|K|Pa|kPa|MPa|GPa|mol|mM|µM|M)\b"
)
PAGE_NUM_RE = re.compile(r"^\s*(?:[-–—]?\s*\d{1,4}\s*[-–—]?|page\s+\d+(?:\s+of\s+\d+)?|第\s*\d+\s*页)\s*$", re.I)

K_HEAD, K_PARA, K_CAPTION, K_LIST, K_EQ, K_TABLE, K_OTHER = (
    "heading paragraph caption list equation table other".split()
)
K_NOISE = "artifact"
K_FIGTEXT = "figure_text"
K_FOOTNOTE = "footnote"


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _is_cjk(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or ch in "，。！？；：、“”‘’（）【】《》—"
    )


def _join_lines(lines: list[tuple[str, list[float]]]) -> str:
    """Join lines: de-hyphenate English breaks and avoid spaces across CJK line wraps."""
    out = ""
    for txt, _bb in lines:
        txt_s = txt.strip()
        if not txt_s:
            continue
        if not out:
            out = txt_s
        elif re.search(r"[A-Za-z]-$", out) and txt_s[:1].islower():
            out = out[:-1] + txt_s
        elif _is_cjk(out[-1]) and _is_cjk(txt_s[0]):
            out = out + txt_s
        elif out.endswith(("-", "\u2010")):
            out = out + txt_s
        else:
            out = out + " " + txt_s
    return _norm(out)


def _is_numbered_title(text: str) -> tuple[str, str, int] | None:
    """Return (number, title, level) if text looks like a numbered heading."""
    m = NUM_HEADING.match(text)
    if not m or len(text) > 95:
        return None
    num = m.group("num")
    title = _norm(m.group("title"))
    top = int(num.split(".")[0])
    if num.startswith("0.") or top == 0 or top >= 50:
        return None
    if "." in num and re.match(r"^\d+\.\d+$", num) and UNIT_RE.match(text):
        return None
    if title.endswith(".") and len(title) > 35:
        return None
    level = num.count(".") + 1
    return num, title, level


def _parse_roman_heading(text: str) -> tuple[str, str, int] | None:
    m = ROMAN.match(text)
    if not m or len(text) > 90:
        return None
    num, sep, title = m.group("num"), m.group("sep"), _norm(m.group("title"))
    if num == "I" and sep != ".":
        return None
    if title.endswith(".") and len(title) > 40:
        return None
    return num, title, 1


def _parse_cn_heading(text: str) -> tuple[str, str, int] | None:
    m = CN_HEADING.match(text)
    if not m or len(text) > 70:
        return None
    num = m.group("num").rstrip("、.．")
    title = _norm(m.group("title"))
    if not title:
        return None
    level = 2 if num.startswith(("（", "(")) else 1
    return num, title, level


# --------------------------------------------------------------------------- #
# Layout detection & reading order
# --------------------------------------------------------------------------- #

def _detect_columns(page_blocks: list[dict], page_width: float) -> int:
    """Estimate column count from block x-centers (1, 2, or 3), guarding wide single-column body text."""
    xs = []
    narrow_chars = 0
    wide_chars = 0
    wide_body_blocks = 0
    for b in page_blocks:
        if b["type"] != 0:
            continue
        x0, y0, x1, _y1 = b["bbox"]
        w = x1 - x0
        chars = sum(len(s["text"].strip()) for line in b["lines"] for s in line["spans"])
        if w > page_width * 0.55 and chars >= 120:
            wide_chars += chars
            if y0 >= 120:
                wide_body_blocks += 1
        elif page_width * 0.2 <= w <= page_width * 0.52 and chars >= 80:
            narrow_chars += chars
            xs.append((x0 + x1) / 2)
    if wide_chars > narrow_chars * 1.2 or (wide_body_blocks >= 2 and len(xs) < 3):
        return 1
    if len(xs) < 2:
        return 1
    xs.sort()
    gaps = [(xs[i + 1] - xs[i], i) for i in range(len(xs) - 1)]
    gaps.sort(reverse=True)
    big = [g for g in gaps if g[0] > page_width * 0.15]
    if not big:
        return 1
    return min(3, len(big) + 1)


def _column_of(x0: float, x1: float, ncols: int, page_width: float) -> int:
    if ncols <= 1:
        return 0
    center = (x0 + x1) / 2
    span = x1 - x0
    if span > page_width * 0.6:
        return -1
    if x0 < page_width * 0.42 and x1 > page_width * 0.58:
        return -1
    if abs(center - page_width / 2) < page_width * 0.06 and span < page_width * 0.35:
        return -1
    return min(ncols - 1, max(0, int(center // (page_width / ncols))))


def _reading_order(blocks: list[Block], ncols: int) -> list[Block]:
    """Column-major order with full-width blocks (col -1) acting as band separators."""
    if ncols <= 1:
        return sorted(blocks, key=lambda b: (b.bbox[1] if b.bbox else 0, b.bbox[0] if b.bbox else 0))
    bands: list[list[Block]] = [[]]
    for b in sorted(blocks, key=lambda b: (b.bbox[1] if b.bbox else 0, b.bbox[0] if b.bbox else 0)):
        if b.column == -1:
            bands.append([b])
            bands.append([])
        else:
            bands[-1].append(b)
    out: list[Block] = []
    for band in bands:
        if not band:
            continue
        if band[0].column == -1:
            out.extend(band)
        else:
            out.extend(sorted(band, key=lambda b: (b.column, b.bbox[1], b.bbox[0])))
    return out


def _three_column_order(blocks: list[Block], page_width: float) -> list[Block]:
    for b in blocks:
        x0, _y0, x1, _y1 = b.bbox
        span = x1 - x0
        # Start a partial span in its leftmost column. Only a full span
        # separates reading bands, not a regular middle-column paragraph.
        start = x0 + page_width * 0.03 if span > page_width * 0.34 else (x0 + x1) / 2
        b.column = -1 if span >= page_width * 0.78 else min(2, max(0, int(start // (page_width / 3))))
    return _reading_order(blocks, 3)


# --------------------------------------------------------------------------- #
# Structured table extraction
# --------------------------------------------------------------------------- #

def _has_table_title(rows: list[list[str]], width: int) -> bool:
    """Recognize a single-cell title above a complete set of column headers."""
    if width < 3 or len(rows) < 2 or len(rows[0]) != 1 or len(rows[1]) != width:
        return False
    title = rows[0][0]
    headings = rows[1][1:]
    return (any(c.isalpha() for c in title) and not any(c.isdigit() for c in title)
            and all(headings)
            and not any(re.fullmatch(r"[+−-]?[.\d]+%?", cell) for cell in headings))


def _format_markdown_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    ncols = max(len(r) for r in rows)
    title = []
    if _has_table_title(rows, ncols):
        title = [rows[0][0], ""]
        rows = rows[1:]
    norm_rows = [r + [""] * (ncols - len(r)) for r in rows]
    esc = lambda c: c.replace("|", r"\|")
    header = "| " + " | ".join(esc(c) for c in norm_rows[0]) + " |"
    sep = "| " + " | ".join("---" for _ in range(ncols)) + " |"
    body = ["| " + " | ".join(esc(c) for c in r) + " |" for r in norm_rows[1:]]
    return "\n".join([*title, header, sep, *body])


def _is_table_candidate_valid(
    cleaned_rows: list[list[str]],
    bbox: list[float],
    fig_caps: list[float],
    tab_caps: list[float],
) -> bool:
    """Filter out diagram boxes, heatmaps, and header-only stubs from find_tables()."""
    if len(cleaned_rows) < 2:
        return False
    ncols = max((len(r) for r in cleaned_rows), default=0)
    if ncols < 2 or ncols > 15:
        return False
    total_cells = sum(len(r) for r in cleaned_rows)
    non_empty_cells = sum(1 for r in cleaned_rows for c in r if c)
    if non_empty_cells < 4:
        return False
    empty_ratio = (total_cells - non_empty_cells) / max(total_cells, 1)
    if empty_ratio > 0.50:
        return False
    if ncols >= 5:
        avg_len = sum(len(c) for r in cleaned_rows for c in r if c) / non_empty_cells
        if avg_len < 2.2:
            return False
    if len(cleaned_rows) <= 2 and not any(re.search(r"\d", c) for r in cleaned_rows for c in r):
        return False
    if fig_caps and len(bbox) >= 4:
        tab_cy = (bbox[1] + bbox[3]) / 2
        nearest_fig = min(abs(fc - tab_cy) for fc in fig_caps)
        nearest_tab = min((abs(tc - tab_cy) for tc in tab_caps), default=1e9)
        if (not tab_caps and nearest_fig < 180) or (nearest_fig < 80 and nearest_fig < nearest_tab):
            return False
        if not tab_caps and nearest_fig < 500 and (empty_ratio > 0.35 or len(cleaned_rows) <= 3):
            return False
    return True


def _norm_table_cell(s: str) -> str:
    txt = _norm(s)
    # Collapse LaTeX math-mode spaces around decimal points inside table cells
    return re.sub(r"(?<=\d)\s+\.\s+(?=\d)", ".", txt)


def _expand_multiline_row(r: list[Any]) -> list[list[str]]:
    """Split booktabs multi-row grouped cells when >=2 columns have the exact same line count."""
    parts = [[_norm_table_cell(ln) for ln in (c or "").splitlines() if _norm(ln)] for c in r]
    multi_lens = [len(p) for p in parts if len(p) > 1]
    if len(multi_lens) >= 2 and len(set(multi_lens)) == 1:
        k = multi_lens[0]
        expanded: list[list[str]] = []
        for i in range(k):
            row_i: list[str] = []
            for p in parts:
                if len(p) == k:
                    row_i.append(p[i])
                elif len(p) == 1:
                    row_i.append(p[0] if i == 0 else "")
                else:
                    row_i.append("")
            if any(row_i):
                expanded.append(row_i)
        if expanded:
            return expanded
    single = [_norm_table_cell(c or "") for c in r]
    return [single] if any(single) else []


def _extract_pymupdf_tables(page, raw_blocks: list[dict]) -> list[dict[str, Any]]:
    """Use PyMuPDF find_tables when available to extract structured grid tables."""
    if not hasattr(page, "find_tables"):
        return []
    fig_caps: list[float] = []
    tab_caps: list[float] = []
    for b in raw_blocks:
        if b.get("type") != 0:
            continue
        txt = _norm(" ".join("".join(s["text"] for s in l["spans"]) for l in b.get("lines", [])))
        cm = _match_caption(txt)
        if not cm:
            continue
        kw = cm.group(1).lower()
        cy = (b["bbox"][1] + b["bbox"][3]) / 2
        if kw.startswith(("tab", "表")):
            tab_caps.append(cy)
        elif kw.startswith(("fig", "图")):
            fig_caps.append(cy)

    out: list[dict[str, Any]] = []
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            finder = page.find_tables()
        raw_tables = getattr(finder, "tables", []) or []
    except Exception:
        finder = None
        raw_tables = []
    if finder is None:
        # Some PyMuPDF installations cannot initialize optional table dependencies.
        # Try the supported geometric fallback without altering source text.
        try:
            import pdfplumber
            from types import SimpleNamespace
            with pdfplumber.open(page.parent.name) as document:
                fallback_page = document.pages[page.number]
                raw_tables = []
                for table in fallback_page.find_tables():
                    rows = table.extract() or []
                    raw_tables.append(SimpleNamespace(bbox=table.bbox, extract=lambda rows=rows: rows))
        except (ImportError, OSError, ValueError):
            raw_tables = []
    for tab in raw_tables:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                raw_rows = tab.extract() or []
        except Exception:
            continue
        cleaned_rows: list[list[str]] = []
        for r in raw_rows:
            cleaned_rows.extend(_expand_multiline_row(r))
        bbox = list(tab.bbox)
        if not _is_table_candidate_valid(cleaned_rows, bbox, fig_caps, tab_caps):
            continue
        compact = " ; ".join(" | ".join(c for c in r if c) for r in cleaned_rows)
        out.append({
            "bbox": bbox,
            "rows": cleaned_rows,
            "markdown": _format_markdown_table(cleaned_rows),
            "text": compact,
        })
    return out


def _bbox_inside(inner: list[float], outer: list[float], tol: float = 3.0) -> bool:
    if len(inner) < 4 or len(outer) < 4:
        return False
    cx = (inner[0] + inner[2]) / 2
    cy = (inner[1] + inner[3]) / 2
    return (outer[0] - tol) <= cx <= (outer[2] + tol) and (outer[1] - tol) <= cy <= (outer[3] + tol)


def _rows_from_raw_lines(raw_lines: list[dict], *, align_short_rows: bool = False) -> list[list[str]]:
    """Reconstruct borderless table rows using horizontal gaps between spans."""
    rows: list[list[str]] = []
    sorted_lines = sorted(raw_lines, key=lambda l: (round(l["bbox"][1], 1), l["bbox"][0]))
    y_groups: list[list[dict]] = []
    for l in sorted_lines:
        if not y_groups or abs(l["bbox"][1] - y_groups[-1][0]["bbox"][1]) > 4.0:
            y_groups.append([l])
        else:
            y_groups[-1].append(l)
    bounds: list[list[tuple[float, float]]] = []
    for grp in y_groups:
        spans = []
        for l in grp:
            for s in l["spans"]:
                if s["text"].strip():
                    spans.append(s)
        spans.sort(key=lambda s: s["bbox"][0])
        if not spans:
            continue
        cells: list[str] = [spans[0]["text"].strip()]
        row_bounds = [(spans[0]["bbox"][0], spans[0]["bbox"][2])]
        prev_x1 = spans[0]["bbox"][2]
        for s in spans[1:]:
            if s["bbox"][0] - prev_x1 > 8.0:
                cells.append(s["text"].strip())
                row_bounds.append((s["bbox"][0], s["bbox"][2]))
            else:
                cells[-1] = _norm(cells[-1] + " " + s["text"].strip())
                row_bounds[-1] = (row_bounds[-1][0], max(row_bounds[-1][1], s["bbox"][2]))
            prev_x1 = max(prev_x1, s["bbox"][2])
        if any(cells):
            rows.append([_norm_table_cell(c) for c in cells])
            bounds.append(row_bounds)
    if align_short_rows and rows:
        width = max(len(row) for row in rows)
        full_bounds = [row for row in bounds if len(row) == width]
        if width >= 2 and len(full_bounds) >= 3:
            def horizontal_refs(left: float, right: float) -> tuple[float, float, float]:
                return left, (left + right) / 2, right

            tolerance = 3.0
            # A column can be left-, center- or right-aligned. Use only edges
            # consistently aligned by the full-width rows as reference points.
            columns = []
            for column in zip(*full_bounds):
                refs = zip(*(horizontal_refs(*cell) for cell in column))
                columns.append([
                    statistics.median(values) if max(values) - min(values) <= tolerance else None
                    for values in refs
                ])
            # Resolve later rows first, so an unlabeled stub in the column
            # header can be restored before recognizing the leading title.
            for i in reversed(range(len(rows))):
                row, row_bounds = rows[i], bounds[i]
                if len(row) == width:
                    continue
                if i == 0 and _has_table_title(rows, width):
                    continue
                hits = [
                    [j for j, column in enumerate(columns)
                     if any(ref is not None and abs(point - ref) <= tolerance
                            for point, ref in zip(horizontal_refs(*cell), column))]
                    for cell in row_bounds
                ]
                if any(len(match) != 1 for match in hits):
                    continue
                slots = [match[0] for match in hits]
                if slots != sorted(set(slots)):
                    continue
                aligned = [""] * width
                for j, cell in zip(slots, row):
                    aligned[j] = cell
                rows[i] = aligned
    return rows


def _rows_from_aligned_blocks(line_blocks: list[list[dict]]) -> list[list[str]] | None:
    """Read a logical row from each text block when recurring column starts support it."""
    if len(line_blocks) < 3:
        return None
    starts = sorted((line["bbox"][0], i) for i, lines in enumerate(line_blocks) for line in lines)
    groups: list[list[tuple[float, int]]] = []
    for x, i in starts:
        if not groups or x - groups[-1][0][0] > 3:
            groups.append([])
        groups[-1].append((x, i))
    if len(groups) < 2 or any(len({i for _, i in g}) < 2 for g in groups):
        return None

    columns = [g[0][0] for g in groups]
    rows: list[list[str]] = []
    for lines in line_blocks:
        cells: list[list[dict]] = [[] for _ in columns]
        for line in sorted(lines, key=lambda l: l["bbox"][1]):
            column = next(i for i, x in enumerate(columns) if 0 <= line["bbox"][0] - x <= 3)
            cells[column].append(line)
        occupied = [cell for cell in cells if cell]
        if len(occupied) < 2 or sum(len(cell) > 1 for cell in occupied) > 1:
            return None
        baselines = [cell[0]["bbox"][1] for cell in occupied]
        if max(baselines) - min(baselines) > 4:
            return None
        rows.append([
            _norm_table_cell(" ".join("".join(s["text"] for s in line["spans"]) for line in cell))
            for cell in cells
        ])
    return rows


def _looks_like_prose(blk: Block, raw_lines: list[dict], pw: float) -> bool:
    if not raw_lines:
        return True
    rows = _rows_from_raw_lines(raw_lines)
    multi_cell_rows = sum(1 for r in rows if len(r) >= 2)
    if multi_cell_rows >= 2:
        return False
    stops = len(re.findall(r"\b(?:the|and|that|with|from|which|we|is|are|for|this|in|of|to)\b", blk.text.lower()))
    if multi_cell_rows <= 1 and len(blk.text) >= 70:
        if re.search(r"[.?!。]\s*$", blk.text) or stops >= 3:
            return True
    if len(raw_lines) == 1 and len(rows) == 1 and len(rows[0]) == 1 and len(blk.text) >= 75:
        if stops >= 2:
            return True
    return False


def _looks_like_heading_stop(blk: Block, cap: Block) -> bool:
    """Detect section/appendix headings that must terminate borderless table absorption."""
    txt = _norm(blk.text)
    if not txt or len(txt) > 100 or "\n" in txt:
        return False
    # Heading font noticeably larger than caption font (e.g., 12pt section heading after 10pt table)
    if cap.font_size > 0 and blk.font_size >= cap.font_size + 1.2 and not re.search(r"\d\.\d+\s+\d\.\d+", txt):
        return True
    nt = _is_numbered_title(txt)
    if nt and sum(c.isalpha() for c in nt[1]) >= 3 and sum(c.isdigit() for c in nt[1]) <= 2:
        return True
    compact = _norm(re.sub(r"\b([A-Z])\s+(?=[A-Z]{2,})", r"\1", txt))
    if (APPENDIX_HEADING.match(compact) and (compact.isupper() or blk.bold or (cap.font_size > 0 and blk.font_size >= cap.font_size + 0.5) or compact.lower().startswith("appendix"))) or _parse_roman_heading(compact) or _parse_cn_heading(txt):
        return True
    return False


def _reconstruct_borderless_tables(
    ordered: list[Block],
    item_lookup: dict[int, dict],
    existing_tables: list[dict],
    pw: float,
) -> tuple[list[Block], list[dict]]:
    """Reconstruct multi-block borderless tables around Table captions (above or below)."""
    existing_bboxes = [t["bbox"] for t in existing_tables if t.get("bbox")]
    claimed: set[int] = set()
    replacements: dict[int, Block] = {}
    absorbed: set[int] = set()
    new_tables: list[dict] = []

    def compat_col(a: Block, b: Block) -> bool:
        return a.column == b.column or a.column == -1 or b.column == -1

    def eval_cands(cands: list[Block]) -> list[list[str]] | None:
        if not cands:
            return None
        line_blocks = [(item_lookup.get(id(c)) or {}).get("raw_lines") or [] for c in cands]
        rows = _rows_from_aligned_blocks(line_blocks) or _rows_from_raw_lines(
            [line for lines in line_blocks for line in lines], align_short_rows=True
        )
        if len(rows) < 2:
            return None
        max_cols = max((len(r) for r in rows), default=0)
        multi_rows = sum(1 for r in rows if len(r) >= 2)
        non_empty = sum(1 for r in rows for c in r if c)
        if max_cols < 2 or multi_rows < 2 or non_empty < 4:
            return None
        return rows

    for idx, cap in enumerate(ordered):
        cm = _match_caption(cap.text.strip())
        if not cm or not cm.group(1).lower().startswith(("tab", "表")):
            continue
        if cap.bbox and any(
            abs(((tb[1] + tb[3]) / 2) - ((cap.bbox[1] + cap.bbox[3]) / 2)) < 220
            and abs(tb[0] - cap.bbox[0]) < pw * 0.45
            for tb in existing_bboxes
        ):
            # Still allow if existing table on page clearly sits by a *different* Table caption
            other_caps = [
                c for c in ordered
                if c is not cap and _match_caption(c.text.strip())
                and _match_caption(c.text.strip()).group(1).lower().startswith(("tab", "表"))
            ]
            if not other_caps:
                continue

        # Collect below
        below: list[Block] = []
        j = idx + 1
        while j < len(ordered):
            b = ordered[j]
            if b.page != cap.page or id(b) in claimed or b.kind in (K_TABLE, K_CAPTION, K_HEAD, K_NOISE) or _match_caption(b.text.strip()):
                break
            if not compat_col(cap, b):
                break
            prev_b = ordered[j - 1]
            if b.bbox and prev_b.bbox and (b.bbox[1] - prev_b.bbox[3] > 38.0 or b.bbox[1] < prev_b.bbox[1] - 5.0):
                break
            it = item_lookup.get(id(b), {})
            if _looks_like_heading_stop(b, cap) or _looks_like_prose(b, it.get("raw_lines") or [], pw):
                break
            below.append(b)
            j += 1

        # Collect above
        above_rev: list[Block] = []
        j = idx - 1
        while j >= 0:
            b = ordered[j]
            if b.page != cap.page or id(b) in claimed or b.kind in (K_TABLE, K_CAPTION, K_HEAD, K_NOISE) or _match_caption(b.text.strip()):
                break
            if not compat_col(cap, b):
                break
            next_b = ordered[j + 1]
            if b.bbox and next_b.bbox and (next_b.bbox[1] - b.bbox[3] > 38.0 or b.bbox[1] > next_b.bbox[1] + 5.0):
                break
            it = item_lookup.get(id(b), {})
            if _looks_like_heading_stop(b, cap) or _looks_like_prose(b, it.get("raw_lines") or [], pw):
                break
            above_rev.append(b)
            j -= 1
        above = list(reversed(above_rev))

        rows_above = eval_cands(above)
        rows_below = eval_cands(below)
        chosen: list[Block] | None = None
        chosen_rows: list[list[str]] | None = None

        if rows_above and not rows_below:
            chosen, chosen_rows = above, rows_above
        elif rows_below and not rows_above:
            chosen, chosen_rows = below, rows_below
        elif rows_above and rows_below:
            # Check whether above_blocks has no Table caption above it (would otherwise be orphaned)
            first_above_idx = ordered.index(above[0])
            orphan_above = True
            if first_above_idx > 0:
                prev_blk = ordered[first_above_idx - 1]
                pm = _match_caption(prev_blk.text.strip())
                if pm and pm.group(1).lower().startswith(("tab", "表")):
                    orphan_above = False
            gap_above = (cap.bbox[1] - above[-1].bbox[3]) if (cap.bbox and above[-1].bbox) else 999.0
            gap_below = (below[0].bbox[1] - cap.bbox[3]) if (cap.bbox and below[0].bbox) else 999.0
            if orphan_above or gap_above < gap_below:
                chosen, chosen_rows = above, rows_above
            else:
                chosen, chosen_rows = below, rows_below

        if not chosen or not chosen_rows:
            continue

        for c in chosen:
            claimed.add(id(c))
            absorbed.add(id(c))

        merged_bbox = [
            min(c.bbox[0] for c in chosen if c.bbox),
            min(c.bbox[1] for c in chosen if c.bbox),
            max(c.bbox[2] for c in chosen if c.bbox),
            max(c.bbox[3] for c in chosen if c.bbox),
        ] if all(c.bbox for c in chosen) else []
        anchor_blk = chosen[0]
        table_blk = Block(
            bid=anchor_blk.bid,
            page=anchor_blk.page,
            idx=anchor_blk.idx,
            kind=K_TABLE,
            text=" ; ".join(" | ".join(c for c in r if c) for r in chosen_rows),
            bbox=merged_bbox,
            font_size=anchor_blk.font_size,
            font=anchor_blk.font,
            bold=False,
            column=anchor_blk.column,
        )
        replacements[id(anchor_blk)] = table_blk
        new_tables.append({
            "page": table_blk.page,
            "anchor_obj": table_blk,
            "bbox": merged_bbox,
            "rows": chosen_rows,
            "markdown": _format_markdown_table(chosen_rows),
            "caption": cap.text.strip(),
        })

    out_blocks: list[Block] = []
    for b in ordered:
        if id(b) in replacements:
            out_blocks.append(replacements[id(b)])
        elif id(b) not in absorbed:
            out_blocks.append(b)
    return out_blocks, new_tables


# --------------------------------------------------------------------------- #
# Page text extraction
# --------------------------------------------------------------------------- #

def _cluster_drawing_boxes(drawings: list[dict], pw: float, ph: float) -> list[list[float]]:
    """Merge nearby vector drawing strokes into compact plot region bounding boxes."""
    if len(drawings) < 15:
        return []
    boxes: list[list[float]] = []
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        x0, y0, x1, y1 = float(r[0]), float(r[1]), float(r[2]), float(r[3])
        if (x1 - x0) > pw * 0.9 or (y1 - y0) > ph * 0.85:
            continue
        boxes.append([x0, y0, x1, y1])
    if not boxes:
        return []
    boxes.sort(key=lambda b: (b[1], b[0]))
    clusters: list[list[float]] = []
    pad = 14.0
    for bx in boxes:
        merged = False
        for cl in clusters:
            if not (bx[2] < cl[0] - pad or bx[0] > cl[2] + pad or bx[3] < cl[1] - pad or bx[1] > cl[3] + pad):
                cl[0] = min(cl[0], bx[0])
                cl[1] = min(cl[1], bx[1])
                cl[2] = max(cl[2], bx[2])
                cl[3] = max(cl[3], bx[3])
                merged = True
                break
        if not merged:
            clusters.append(list(bx))
    return [c for c in clusters if (c[2] - c[0]) >= 30.0 and (c[3] - c[1]) >= 20.0][:12]


def _extract_page_items(doc, pno: int) -> dict[str, Any]:
    page = doc[pno]
    pw, ph = float(page.rect.width), float(page.rect.height)
    raw = page.get_text("dict")
    py_tables = _extract_pymupdf_tables(page, raw["blocks"])
    items: list[dict[str, Any]] = []

    for b in raw["blocks"]:
        if b["type"] != 0:
            continue
        bb = list(b["bbox"])
        if any(_bbox_inside(bb, t["bbox"]) for t in py_tables):
            continue
        lines_out = []
        sizes: list[float] = []
        fonts: list[str] = []
        bold = False
        kept_lines = []
        for l in b["lines"]:
            spans = [s for s in l["spans"] if s["text"].strip()]
            if not spans:
                continue
            txt = "".join(s["text"] for s in l["spans"])
            if re.fullmatch(r"[.\s·]{12,}", txt.strip()):
                # Some journals draw a dotted rule as text in an adjacent
                # cell. It is neither a row nor a sentence-ending period.
                continue
            kept_lines.append(l)
            lines_out.append((txt, l["bbox"]))
            for s in spans:
                sizes.append(s["size"])
                fonts.append(s["font"])
                if "bold" in s["font"].lower() or (s["flags"] & 16):
                    bold = True
        if not lines_out:
            continue
        if len(kept_lines) != len(b["lines"]):
            bb = [
                min(l["bbox"][0] for l in kept_lines),
                min(l["bbox"][1] for l in kept_lines),
                max(l["bbox"][2] for l in kept_lines),
                max(l["bbox"][3] for l in kept_lines),
            ]
        text = _join_lines(lines_out)
        items.append({
            "bbox": bb,
            "text": text,
            "size": statistics.median(sizes) if sizes else 0.0,
            "font": statistics.mode(fonts) if fonts else "",
            "bold": bold,
            "kind": K_OTHER,
            "raw_lines": kept_lines,
        })

    for t in py_tables:
        items.append({
            "bbox": t["bbox"],
            "text": t["text"],
            "size": 9.0,
            "font": "",
            "bold": False,
            "kind": K_TABLE,
            "table_rows": t["rows"],
            "table_md": t["markdown"],
        })

    raw_ncols = _detect_columns(raw["blocks"], pw)
    images = page.get_image_info() if hasattr(page, "get_image_info") else []
    drawings = page.get_drawings() if hasattr(page, "get_drawings") else []
    fig_info = [
        {"bbox": list(im["bbox"]) if "bbox" in im else None, "w": im.get("width"), "h": im.get("height")}
        for im in images
    ]
    return {
        "pno": pno,
        "pw": pw,
        "ph": ph,
        "items": items,
        "raw_ncols": raw_ncols,
        "raw_blocks": raw["blocks"],
        "images": fig_info,
        "n_drawings": len(drawings),
        "drawing_clusters": _cluster_drawing_boxes(drawings, pw, ph),
    }


def _finalize_page_blocks(page_info: dict[str, Any], ncols: int) -> tuple[list[Block], list[dict]]:
    pno = page_info["pno"]
    pw = page_info["pw"]
    blocks: list[Block] = []
    item_by_obj: dict[int, dict] = {}
    for i, it in enumerate(page_info["items"]):
        b = Block(
            bid=f"p{pno + 1}:b{i}",
            page=pno + 1,
            idx=i,
            kind=it.get("kind", K_OTHER),
            text=it["text"],
            bbox=it["bbox"],
            font_size=it["size"],
            font=it["font"],
            bold=it["bold"],
            column=_column_of(it["bbox"][0], it["bbox"][2], ncols, pw) if it["bbox"] else 0,
        )
        blocks.append(b)
        item_by_obj[id(b)] = it

    ordered = _reading_order(blocks, ncols)
    grid_tables: list[dict] = []
    for b in ordered:
        it = item_by_obj[id(b)]
        if b.kind == K_TABLE and "table_rows" in it:
            grid_tables.append({
                "page": b.page,
                "anchor_obj": b,
                "bbox": b.bbox,
                "rows": it["table_rows"],
                "markdown": it["table_md"],
                "caption": "",
            })

    ordered, borderless_tables = _reconstruct_borderless_tables(ordered, item_by_obj, grid_tables, pw)
    all_pg_tables = grid_tables + borderless_tables
    obj_to_table = {id(t["anchor_obj"]): t for t in all_pg_tables}

    page_tables: list[dict] = []
    for i, b in enumerate(ordered):
        b.idx = i
        b.bid = f"p{pno + 1}:b{i}"
        if id(b) in obj_to_table:
            t = obj_to_table[id(b)]
            page_tables.append({
                "page": b.page,
                "anchor": b.bid,
                "bbox": t["bbox"],
                "rows": t["rows"],
                "markdown": t["markdown"],
                "caption": t.get("caption", ""),
            })
    if ncols == 3:
        # Keep existing table groupings and block IDs. Only change the order
        # in which section assembly visits these already extracted blocks.
        ordered = _three_column_order(ordered, pw)
        for i, b in enumerate(ordered):
            b.idx = i
    return ordered, page_tables


# --------------------------------------------------------------------------- #
# Heading detection
# --------------------------------------------------------------------------- #

def _outline_sections(doc) -> list[dict]:
    """Use the PDF outline (bookmarks) if present and non-trivial."""
    try:
        toc = doc.get_toc(simple=True)
    except Exception:
        return []
    if not toc or len(toc) < 3:
        return []
    return [{"level": l, "title": _norm(t), "page": p} for l, t, p in toc]


def _body_font_size(blocks: list[Block]) -> float:
    sizes = [b.font_size for b in blocks if b.kind not in (K_NOISE, K_FIGTEXT, K_FOOTNOTE) and len(b.text) > 60]
    return statistics.median(sizes) if sizes else 10.0


_FACE_STYLE_RE = re.compile(r"(?:[.-](?:b|i|bi)$|bold|italic|oblique)", re.I)
_ITALIC_FACE_RE = re.compile(r"(?:[.-]i$|italic|oblique)", re.I)
_BACK_MATTER_RE = re.compile(
    r"^(?:author contributions?|competing interests?|additional information|"
    r"funding|conflicts? of interest|ethics (?:approval|declarations?))\b",
    re.I,
)


def _is_back_matter_heading(title: str) -> bool:
    return bool(
        REFERENCES_RE.match(title) or ACK_RE.match(title)
        or APPENDIX_RE.match(title) or _BACK_MATTER_RE.match(title)
    )


def _typographic_headings(blocks_by_page: dict[int, list[Block]]) -> list[tuple[Block, str, str, int]]:
    """Find recurring standalone heading faces at the neighboring prose size."""
    candidates: list[Block] = []
    for page_blocks in blocks_by_page.values():
        columns: dict[int, list[Block]] = {}
        for b in page_blocks:
            if b.bbox and b.kind in (K_PARA, K_LIST):
                columns.setdefault(b.column, []).append(b)
        for column in columns.values():
            column.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
            for b, next_block in zip(column, column[1:]):
                title = b.text.strip()
                gap = next_block.bbox[1] - b.bbox[3]
                if (
                    3 <= len(title) <= 80 and title[:1].isupper()
                    and not title.endswith((".", ";", ":", ",", "?", "!"))
                    and (b.bold or _FACE_STYLE_RE.search(b.font))
                    and b.font != next_block.font
                    and len(next_block.text) >= 65
                    and 0 < next_block.font_size * 0.87 <= b.font_size <= next_block.font_size * 1.3
                    and b.bbox[3] - b.bbox[1] <= b.font_size * 1.6
                    and abs(b.bbox[0] - next_block.bbox[0]) <= b.font_size
                    and 0 <= gap <= next_block.font_size * 1.9
                ):
                    candidates.append(b)
    faces: dict[str, set[str]] = {}
    for b in candidates:
        faces.setdefault(b.font, set()).add(b.text.casefold())
    return [
        (b, "", b.text, 2 if _ITALIC_FACE_RE.search(b.font) else 1)
        for b in sorted(candidates, key=lambda b: (b.page, b.idx))
        if len(faces[b.font]) >= 2 or _is_back_matter_heading(b.text)
    ]


def _publisher_trailer_pages(blocks_by_page: dict[int, list[Block]], title: str) -> list[int]:
    """Recognize an appended publisher landing page without discarding its source blocks."""
    title = _norm(title).casefold()
    if not title or len(blocks_by_page) < 2:
        return []
    pages = []
    for page, blocks in sorted(blocks_by_page.items(), reverse=True):
        text = " ".join(b.text.casefold() for b in blocks)
        has_title = any(_norm(b.text).casefold() == title for b in blocks[:3])
        has_publisher_link = bool(re.search(r"view the article online|reprints.and.permissions", text))
        has_notice = bool(re.search(r"editor[’']s summary|terms of (?:service|use)", text))
        if page <= 1 or not (has_title and has_publisher_link and has_notice):
            break
        pages.append(page)
    return sorted(pages)


def _heuristic_headings(blocks: list[Block], body: float) -> list[tuple[Block, str, str, int]]:
    """Font-size + pattern heading detection. Returns (block, number, title, level)."""
    found = []
    page1_sizes = [b.font_size for b in blocks if b.page == 1 and b.kind not in (K_NOISE, K_FIGTEXT, K_FOOTNOTE)]
    page1_max = max(page1_sizes, default=0)
    in_back_matter = False
    for b in blocks:
        if b.kind in (K_NOISE, K_FIGTEXT, K_FOOTNOTE, K_CAPTION, K_TABLE, K_EQ):
            continue
        t = b.text.strip()
        if len(t) > 110 or ("\n" in t and len(t) > 60):
            continue
        if b.page == 1 and page1_max > body + 3 and not _is_numbered_title(t):
            if re.search(r"arXiv|preprint|doi|©|copyright|vol\.|no\.\s*\d", t, re.I):
                continue
            if b.font_size >= body + 3 and not ABSTRACT_RE.match(t):
                continue

        num = title = None
        level = 1
        mh = _is_numbered_title(t)
        m_roman = _parse_roman_heading(t)
        m_cn = _parse_cn_heading(t)
        m_app = APPENDIX_HEADING.match(t)

        if mh and b.font_size >= body * 0.85:
            num, title, level = mh
        elif in_back_matter and m_app and b.font_size >= body * 0.85 and (
            t.isupper() or b.bold or b.font_size >= body + 0.5 or t.lower().startswith("appendix")
        ):
            num, title = m_app.group("num"), _norm(m_app.group("title"))
            level = 2 if "." in num else 1
        elif m_roman and b.font_size >= body + 0.5:
            num, title, level = m_roman
        elif m_cn:
            num, title, level = m_cn
        elif b.font_size >= body + 1.5 and b.bold and len(t) <= 80 and t[:1].isupper():
            num, title = "", t
        elif b.font_size >= body + 2.5 and len(t) <= 60 and not t.endswith((".", ",", ";", ":")) and not _match_caption(t):
            num, title = "", t
        elif len(t) <= 60 and (b.bold or b.font_size >= body + 0.5) and (
            REFERENCES_RE.match(t) or ACK_RE.match(t) or APPENDIX_RE.match(t) or ABSTRACT_RE.match(t)
        ):
            num, title = "", t
        else:
            continue

        if (
            _match_caption(t)
            or re.match(r"^\d{1,4}$", t)
            or "arXiv" in t
            or (re.search(r"(preprint|proceedings|conference|journal|vol\.|pp\.)", t, re.I) and len(t) < 90)
        ):
            continue
        if title:
            found.append((b, num or "", title, level))
            if REFERENCES_RE.match(title) or APPENDIX_RE.match(title):
                in_back_matter = True
    return found


NUM_PREFIX = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2}){1,3})\s*$")


def _find_number_prefix(target: Block, cands: list[Block]) -> str:
    if not target.bbox or len(target.bbox) < 4:
        return ""
    tx0, ty0 = target.bbox[0], target.bbox[1]
    for b in cands:
        if not b.bbox or len(b.bbox) < 4:
            continue
        m = NUM_PREFIX.match(b.text)
        if not m:
            continue
        same_line = abs(b.bbox[1] - ty0) < 6 and 0 <= (tx0 - b.bbox[2]) < 60
        just_before = 0 <= ty0 - b.bbox[3] < 14 and abs(b.bbox[0] - tx0) < 40
        if same_line or just_before:
            return m.group(1)
    return ""


def _map_outline_to_blocks(outline: list[dict], blocks_by_page: dict[int, list[Block]]) -> list[tuple[Block, str, str, int]]:
    def heading_key(text: str) -> str:
        normalized = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
        normalized = re.sub(r"^\s*\d{1,2}(?:\.\d{1,2}){0,3}\.?\s+", "", normalized)
        return re.sub(r"[\W_]+", " ", normalized.casefold()).strip()

    out = []
    used: dict[str, tuple[int, str]] = {}
    counters: dict[int, int] = {}
    for e in outline:
        if re.match(r"^\W*(?:extended data\s+)?(?:fig(?:ure)?\.?|tab(?:le)?\.?|eq(?:uation)?\.)\s+[A-Z]?\d", e["title"], re.I):
            continue
        key = heading_key(e["title"])
        if not key:
            continue
        cands = blocks_by_page.get(e["page"], []) + blocks_by_page.get(e["page"] + 1, [])
        cands = [b for b in cands if b.kind not in (K_NOISE, K_FIGTEXT, K_CAPTION, K_TABLE, K_EQ, K_FOOTNOTE)]
        best, best_score, best_tail = None, (), ""
        for b in cands:
            previous = used.get(b.bid)
            if previous and e["level"] != previous[0] + 1:
                continue
            text = previous[1] if previous else heading_key(b.text)
            if text != key and not text.startswith(key + " "):
                continue
            score = (text == key, b.page == e["page"], b.bold)
            if score > best_score:
                best, best_score, best_tail = b, score, text[len(key):].strip()
        if best is None:
            continue
        nested = best.bid in used
        used[best.bid] = (e["level"], best_tail)
        numbered = _is_numbered_title(best.text) if not nested else None
        num = numbered[0] if numbered else (_find_number_prefix(best, cands) if not nested else "")
        title = re.sub(r"^\s*\d{1,2}(?:\.\d{1,2}){0,3}\.?\s+", "", e["title"])

        is_front_or_back = bool(
            ABSTRACT_RE.match(e["title"])
            or REFERENCES_RE.match(e["title"])
            or ACK_RE.match(e["title"])
            or APPENDIX_RE.match(e["title"])
        )
        if not num and not is_front_or_back:
            counters[e["level"]] = counters.get(e["level"], 0) + 1
            for deeper in [k for k in counters if k > e["level"]]:
                del counters[deeper]
            if e["level"] == 1:
                num = str(counters[1])
            else:
                parent_num = ".".join(str(counters.get(i, 1)) for i in range(1, e["level"]))
                num = f"{parent_num}.{counters[e['level']]}" if parent_num else str(counters[e["level"]])
        elif num and "." not in num and num.isdigit():
            counters[1] = max(counters.get(1, 0), int(num))

        out.append((best, num, title, e["level"]))
    return out


# --------------------------------------------------------------------------- #
# Noise & vector-chart label filtering
# --------------------------------------------------------------------------- #

_VENUE_FOOTER_RE = re.compile(
    r"(?:Proceedings of|Conference on|Association for Computational Linguistics|"
    r"\b(?:NeurIPS|NIPS|ICML|ICLR|CVPR|ACL|NAACL|EMNLP|IEEE|ACM)\b|"
    r"Springer|Elsevier|©|c⃝|Copyright|Under review)",
    re.I,
)


def _short_figure_label(text: str) -> bool:
    """Short non-sentence text in the drawing area or adjacent to a caption."""
    return (len(text) <= 40 and len(text.split()) <= 4
            and not re.search(r"[.!?。！？:：;；]$|[,，;；]", text))


def _bbox_overlaps_pad(a: list[float], b: list[float], pad: float = 8.0) -> bool:
    if len(a) < 4 or len(b) < 4:
        return False
    return not (a[2] < b[0] - pad or a[0] > b[2] + pad or a[3] < b[1] - pad or a[1] > b[3] + pad)


def _tag_noise_and_figtext(
    blocks_by_page: dict[int, list[Block]],
    page_meta: dict[int, dict],
    body: float,
    page_heights: dict[int, float],
    drawing_clusters_by_page: dict[int, list[list[float]]] | None = None,
) -> None:
    """Tag running headers/footers, venue footers, footnotes, page numbers, and chart tick fragments."""
    n_pages = len(blocks_by_page)
    edge_counts: dict[str, set[int]] = {}
    for pno, bls in blocks_by_page.items():
        ph = page_heights.get(pno, 800.0)
        for b in bls:
            t = b.text.strip()
            if not b.bbox or len(b.bbox) < 4:
                continue
            in_edge = b.bbox[1] < ph * 0.12 or b.bbox[3] > ph * 0.88
            if in_edge and len(t) <= 120:
                norm_edge = re.sub(r"\d+", "#", _norm(t)).casefold()
                if len(norm_edge) >= 3:
                    edge_counts.setdefault(norm_edge, set()).add(pno)

    repeated_edges = {
        k for k, pages_set in edge_counts.items()
        if n_pages >= 3 and (
            len(pages_set) >= max(3, (n_pages + 1) // 2)
            or (len(pages_set) >= 3 and k in {"article", "research article", "research | research article"})
        )
    }

    for pno, bls in blocks_by_page.items():
        ph = page_heights.get(pno, 800.0)
        meta = page_meta.get(pno, {})
        has_graphics = bool(meta.get("images")) or meta.get("n_drawings", 0) >= 15
        clusters = (drawing_clusters_by_page or {}).get(pno, [])

        for b in bls:
            if b.kind == K_TABLE:
                continue
            t = b.text.strip()
            if re.match(r"^arXiv:\d{4}\.\d+", t, re.I):
                b.kind = K_NOISE
                continue
            if b.bbox and len(b.bbox) >= 4:
                in_edge = b.bbox[1] < ph * 0.12 or b.bbox[3] > ph * 0.88
                in_bottom = b.bbox[1] > ph * 0.85 or b.bbox[3] > ph * 0.90
                if in_edge:
                    if PAGE_NUM_RE.match(t):
                        b.kind = K_NOISE
                        continue
                    norm_edge = re.sub(r"\d+", "#", _norm(t)).casefold()
                    if norm_edge in repeated_edges and len(t) <= 120:
                        b.kind = K_NOISE
                        continue
                if in_bottom and len(t) <= 240 and _VENUE_FOOTER_RE.search(t):
                    b.kind = K_NOISE
                    continue
                if (
                    b.bbox[1] > ph * 0.70
                    and 0 < b.font_size < body * 0.92
                    and not _match_caption(t)
                    and (re.match(r"^[∗*†‡§]", t) or (re.match(r"^\d{1,2}\s*[A-Z]", t) and len(t) >= 20))
                ):
                    b.kind = K_FOOTNOTE
                    continue
                if (
                    clusters
                    and b.kind not in (K_HEAD, K_CAPTION, K_TABLE, K_NOISE)
                    and len(t) <= 45
                    and any(_bbox_overlaps_pad(b.bbox, cl, pad=8.0) for cl in clusters)
                    and (
                        bool(re.fullmatch(r"[\d.\-−+,%\s/()]+", t))
                        or _short_figure_label(t)
                    )
                ):
                    b.kind = K_FIGTEXT
                    continue
            elif PAGE_NUM_RE.match(t) and len(t) <= 15:
                b.kind = K_NOISE

        if has_graphics:
            for idx, b in enumerate(bls):
                cm = _match_caption(b.text.strip())
                if not cm:
                    continue
                kw = cm.group(1).lower()
                if not kw.startswith(("fig", "图")):
                    continue
                j = idx - 1
                while j >= 0:
                    prev = bls[j]
                    if prev.kind in (K_NOISE, K_FIGTEXT):
                        j -= 1
                        continue
                    if prev.kind in (K_HEAD, K_CAPTION, K_TABLE):
                        break
                    pt = prev.text.strip()
                    if len(pt) >= 120 or len(pt.split()) >= 20:
                        break
                    is_tick = (
                        len(pt) <= 45
                        and (
                            bool(re.fullmatch(r"[\d.\-−+,%\s/()]+", pt))
                            or (prev.font_size <= body and _short_figure_label(pt))
                            or (prev.font_size > 0 and prev.font_size < body * 0.92 and len(pt.split()) <= 5)
                        )
                    )
                    if is_tick:
                        prev.kind = K_FIGTEXT
                        j -= 1
                    else:
                        break


# --------------------------------------------------------------------------- #
# Shared skeleton builder (used by PyMuPDF, fallback PDF, and non-PDF readers)
# --------------------------------------------------------------------------- #

def _build_skeleton_from_blocks(
    source_path: str,
    n_pages: int,
    blocks_by_page: dict[int, list[Block]],
    page_meta: dict[int, dict],
    report: dict[str, Any],
    *,
    outline: list[dict] | None = None,
    preset_heads: list[tuple[Block, str, str, int]] | None = None,
    preset_method: str | None = None,
    preset_tables: list[dict] | None = None,
    page_heights: dict[int, float] | None = None,
    drawing_clusters_by_page: dict[int, list[list[float]]] | None = None,
    ocr_used: bool = False,
) -> dict[str, Any]:
    all_blocks = [b for p in sorted(blocks_by_page) for b in blocks_by_page[p]]
    if not all_blocks or sum(len(b.text) for b in all_blocks) < 50:
        report["anomalies"].append({
            "kind": "INSUFFICIENT_TEXT",
            "detail": f"Only {sum(len(b.text) for b in all_blocks)} characters extracted.",
        })
        return {"status": "refused", "reason": "insufficient text extracted", "skeleton": None, "report": report}

    trailer_pages = _publisher_trailer_pages(blocks_by_page, (report.get("metadata") or {}).get("title") or "")
    if trailer_pages:
        report["publisher_trailer_pages"] = trailer_pages
        for page in trailer_pages:
            for b in blocks_by_page[page]:
                b.kind = K_NOISE

    body = _body_font_size(all_blocks)
    report["body_font_size"] = round(body, 2)

    if page_heights:
        _tag_noise_and_figtext(blocks_by_page, page_meta, body, page_heights, drawing_clusters_by_page)

    # classify remaining blocks
    for b in all_blocks:
        if b.kind in (K_NOISE, K_FIGTEXT, K_FOOTNOTE, K_TABLE, K_HEAD):
            continue
        t = b.text.strip()
        if _match_caption(t):
            b.kind = K_CAPTION
        elif re.search(r"(?<!\w)\(\d{1,3}\)\s*$", t) and len(t) < 400 and re.search(r"[=∑∫∂√±×÷≈≤≥]", t):
            b.kind = K_EQ
        elif re.match(r"^(\(?[a-z]\)|[•·\-–]|\d+\.)\s+", t) and len(t) < 600 and not _is_numbered_title(t):
            b.kind = K_LIST
        if b.kind == K_OTHER:
            b.kind = K_PARA

    # headings
    heads: list[tuple[Block, str, str, int]] = []
    method = "none"
    if preset_heads is not None:
        heads = preset_heads
        method = preset_method or ("markdown" if heads else "none")
    else:
        if outline and not ocr_used:
            heads = _map_outline_to_blocks(outline, blocks_by_page)
            if heads:
                method = "outline"
        heuristic = _heuristic_headings(all_blocks, body) if not ocr_used else []
        if heads:
            covered = [(h[0].page, h[0].bbox) for h in heads]

            def _key(s: str) -> str:
                return re.sub(r"^[\d.\s]+", "", s.lower()).strip(" .:")

            outline_keys = [(h[0].page, _key(h[2])) for h in heads]

            def _covered(b: Block) -> bool:
                k = _key(b.text)
                for p, bb in covered:
                    if p != b.page:
                        continue
                    if bb and b.bbox and not (b.bbox[2] < bb[0] or b.bbox[0] > bb[2] or b.bbox[3] < bb[1] or b.bbox[1] > bb[3]):
                        return True
                for op, ok in outline_keys:
                    if ok and abs(op - b.page) <= 1 and (ok in k or k in ok) and min(len(ok), len(k)) >= 6:
                        return True
                return False

            extra = [h for h in heuristic if not _covered(h[0]) and not any(h[0] is x[0] for x in heads)]
            if extra:
                method = "outline+font"
                heads = sorted(heads + extra, key=lambda h: (h[0].page, h[0].idx))
        else:
            heads = heuristic
            if heads:
                method = "font-size+pattern"
            if not ocr_used and not any(
                not (ABSTRACT_RE.match(title) or _is_back_matter_heading(title))
                for _b, _num, title, _level in heads
            ):
                typographic = _typographic_headings(blocks_by_page)
                if typographic:
                    found_ids = {b.bid for b, *_rest in heads}
                    heads = sorted(
                        heads + [h for h in typographic if h[0].bid not in found_ids],
                        key=lambda h: (h[0].page, h[0].idx),
                    )
                    method = "font-size+pattern"

    if heads:
        # Keep all source blocks; rejected headings become continuation text.
        filtered = []
        in_references = False
        rejected = []
        for h in heads:
            b, num, title, level = h
            raw = b.text.strip()
            explicit_appendix = bool(re.match(r"^appendix\b|^附录", raw, re.I))
            if not num and filtered and re.match(r"^(and|or|with)\s", title):
                previous = filtered[-1]
                filtered[-1] = (previous[0], previous[1], previous[2] + " " + title, previous[3])
                if b.kind == K_HEAD:
                    b.kind = K_PARA
                rejected.append({"anchor": b.bid, "text": raw, "reason": "continued heading"})
                continue
            if REFERENCES_RE.match(title):
                in_references = True
            elif explicit_appendix:
                in_references = False
            words = re.findall(r"[A-Za-z]{3,}|[\u4e00-\u9fff]{2,}", title)
            formula_like = not words or (not any(len(w) >= 4 for w in words) and bool(re.search(r"\d", title))) or (len(words) < 3 and bool(re.search(r"[=∑∫∂√±×÷≈≤≥^{}]", title)))
            bibliographic = bool(re.search(r"Phys\.|Lett\.|hep-th/|\bvol\.|\bpp\.|\b(?:19|20)\d{2}\b.*\d", title))
            running_header = bool(re.search(r"^[A-Z .]+\s+\d{2,4}$", raw))
            if b.kind in (K_TABLE, K_EQ) or formula_like or bibliographic or running_header or (in_references and not _is_back_matter_heading(title)):
                rejected.append({"anchor": b.bid, "text": raw, "reason": "equation, running header, or back-matter continuation"})
                if b.kind == K_HEAD:
                    b.kind = K_PARA
                continue
            filtered.append(h)
        heads = filtered
        report["rejected_headings"] = rejected
    if not heads:
        method = "none"
    if heads:
        for b, _num, _title, _lvl in heads:
            b.kind = K_HEAD
    report["heading_method"] = method
    report["headings_found"] = len(heads)

    # detect paper title if metadata lacks one
    meta_dict = dict(report.get("metadata") or {})
    if not meta_dict.get("title"):
        p1_cands = [
            b for b in blocks_by_page.get(1, [])
            if b.kind not in (K_NOISE, K_FIGTEXT, K_HEAD)
            and not re.search(r"arXiv|preprint|doi|©|copyright|@", b.text, re.I)
            and len(b.text.strip()) >= 4
        ]
        if p1_cands:
            max_sz = max(b.font_size for b in p1_cands)
            if max_sz > body + 1.5:
                title_parts = [b.text.strip() for b in p1_cands if b.font_size >= max_sz - 0.5 and len(b.text.strip()) <= 180]
                if title_parts:
                    meta_dict["detected_title"] = " ".join(title_parts[:2])
    report["metadata"] = meta_dict

    # sections
    sections: list[Section] = []
    preamble_blocks = [
        b for b in all_blocks
        if b.page < (heads[0][0].page if heads else 1)
        or (heads and b is not heads[0][0] and (b.page, b.idx) < (heads[0][0].page, heads[0][0].idx))
    ]
    sections.append(Section(
        sid="s0",
        number="",
        title="Preamble (title, authors, abstract)",
        level=0,
        anchor=preamble_blocks[0].bid if preamble_blocks else (heads[0][0].bid if heads else all_blocks[0].bid),
        page_start=1,
        page_end=(heads[0][0].page if heads else n_pages),
    ))
    used_sids = {"s0"}
    for i, (b, num, title, lvl) in enumerate(heads):
        sid = f"s{num}" if num else f"h{i + 1}"
        if sid in used_sids:
            report["warnings"].append(f"Repeated section number {num} at {b.bid}; assigned h{i + 1}.")
            sid = f"h{i + 1}"
        used_sids.add(sid)
        title_l = title.lower()
        title_norm = "References" if (REFERENCES_RE.match(title_l) or title_l in ("references", "bibliography")) else title
        sections.append(Section(
            sid=sid, number=num, title=title_norm, level=lvl, anchor=b.bid, page_start=b.page, page_end=b.page
        ))

    head_to_sec = {h[0].bid: s for h, s in zip(heads, sections[1:])}
    cur_sec = sections[0]
    block_to_sid: dict[str, str] = {}
    for b in all_blocks:
        if b.page in trailer_pages:
            continue
        if b.bid in head_to_sec:
            cur_sec = head_to_sec[b.bid]
        cur_sec.block_ids.append(b.bid)
        cur_sec.page_end = max(cur_sec.page_end, b.page)
        b.section_path = ([cur_sec.number] if cur_sec.number else []) if cur_sec.sid != "s0" else []
        block_to_sid[b.bid] = cur_sec.sid

    hierarchy = [sections[0]]
    for s in sections[1:]:
        while hierarchy[-1].level >= s.level and len(hierarchy) > 1:
            hierarchy.pop()
        if s.number and "." in s.number:
            parent_num = s.number.rsplit(".", 1)[0]
            for p in sections:
                if p.number == parent_num:
                    s.parent = p.sid
                    break
        else:
            s.parent = hierarchy[-1].sid
        hierarchy.append(s)
    report["sections"] = len(sections) - 1

    # figures & tables from captions
    figs: list[Figure] = []
    for b in all_blocks:
        if b.kind in (K_NOISE, K_FIGTEXT):
            continue
        m = _match_caption(b.text.strip())
        if m:
            kw = m.group(1).lower()
            if kw.startswith(("eq.", "equation")):
                continue
            kind = "table" if kw.startswith(("tab", "表")) else "figure"
            figs.append(Figure(
                fid=f"{'T' if kind == 'table' else 'F'}{m.group(2)}",
                kind=kind,
                number=m.group(2),
                caption=b.text.strip(),
                anchor=b.bid,
                page=b.page,
                section_sid=block_to_sid.get(b.bid, ""),
            ))
    seen: dict[str, Figure] = {}
    for f in figs:
        seen.setdefault(f.fid, f)
    figs = list(seen.values())

    # cross-reference figure/table mentions in prose
    for f in figs:
        num_esc = re.escape(f.number)
        if f.kind == "table":
            pat = re.compile(rf"(?:\bTable\s+{num_esc}\b|\bTab\.\s*{num_esc}\b|表\s*{num_esc}(?!\d))", re.I)
        else:
            pat = re.compile(rf"(?:\bFigure\s+{num_esc}\b|\bFig\.\s*{num_esc}\b|图\s*{num_esc}(?!\d))", re.I)
        mentioned: list[str] = []
        for s in sections[1:]:
            if any(
                b.kind not in (K_CAPTION, K_NOISE, K_FIGTEXT) and pat.search(b.text)
                for b in all_blocks if b.bid in set(s.block_ids)
            ):
                mentioned.append(s.sid)
        f.mentioned_in_sids = mentioned

    # attach captions and IDs to extracted tables by nearest vertical distance on same page
    block_map = {b.bid: b for b in all_blocks}
    tables_out: list[dict] = []
    table_figs = [f for f in figs if f.kind == "table"]
    used_tfigs: set[str] = set()
    for idx, tab in enumerate(preset_tables or [], 1):
        t_page = tab.get("page")
        t_anchor = tab.get("anchor", "")
        cap_text = tab.get("caption", "")
        tid = tab.get("tid") or f"TAB-{idx}"
        tb = tab.get("bbox") or block_map.get(t_anchor, Block("", 0, 0, "", "")).bbox
        t_cy = ((tb[1] + tb[3]) / 2) if tb and len(tb) >= 4 else None

        same_page_figs = [tf for tf in table_figs if tf.page == t_page]
        best_tf: Figure | None = None
        if cap_text:
            for tf in same_page_figs:
                if tf.caption == cap_text:
                    best_tf = tf
                    break
        if best_tf is None and same_page_figs:
            avail = [tf for tf in same_page_figs if tf.fid not in used_tfigs] or same_page_figs
            if t_cy is not None:
                def _cap_dist(tf: Figure) -> float:
                    cb = block_map.get(tf.anchor, Block("", 0, 0, "", "")).bbox
                    if cb and len(cb) >= 4:
                        return abs(((cb[1] + cb[3]) / 2) - t_cy)
                    return 1e6
                best_tf = min(avail, key=_cap_dist)
            else:
                best_tf = avail[0]
        if best_tf is not None:
            tid = best_tf.fid
            cap_text = best_tf.caption
            used_tfigs.add(best_tf.fid)
        tables_out.append({
            "tid": tid,
            "page": t_page,
            "anchor": t_anchor,
            "section_sid": block_to_sid.get(t_anchor, ""),
            "caption": cap_text,
            "rows": tab.get("rows", []),
            "markdown": tab.get("markdown", ""),
        })

    merged_tables = {}
    for table in tables_out:
        tid = table["tid"]
        if tid not in merged_tables:
            merged_tables[tid] = {**table, "part_anchors": [table["anchor"]]}
            continue
        existing = merged_tables[tid]
        existing["part_anchors"].append(table["anchor"])
        existing["rows"].extend(row for row in table["rows"] if row not in existing["rows"])
        existing["markdown"] = _format_markdown_table(existing["rows"])
    tables_out = list(merged_tables.values())
    report["figures"] = sum(1 for f in figs if f.kind == "figure")
    report["tables"] = max(sum(1 for f in figs if f.kind == "table"), len(tables_out))
    report["structured_tables"] = len(tables_out)
    caption_tables = sum(1 for f in figs if f.kind == "table")
    if caption_tables > len(tables_out):
        report["warnings"].append(f"{caption_tables - len(tables_out)} table caption(s) have no structured cells; inspect the rendered source before using their numbers.")

    parent_ids = {s.parent for s in sections[1:] if s.parent}
    for s in sections[1:]:
        sub_chars = sum(
            len(block_map[bid].text)
            for bid in s.block_ids
            if bid in block_map and block_map[bid].kind not in (K_HEAD, K_NOISE, K_FIGTEXT, K_FOOTNOTE)
        )
        if s.sid in parent_ids and sub_chars < 25:
            s.is_container = True

    # per-section stats & flags
    sec_stats = []
    for s in sections:
        bls = [block_map[bid] for bid in s.block_ids if bid in block_map and block_map[bid].kind != K_NOISE]
        nchar = sum(len(b.text) for b in bls)
        has_eq = any(b.kind == K_EQ for b in bls)
        has_tab = any(b.kind == K_TABLE for b in bls)
        has_img = any(page_meta.get(p, {}).get("images") for p in range(s.page_start, s.page_end + 1))
        sec_stats.append({
            "sid": s.sid,
            "title": s.title,
            "chars": nchar,
            "blocks": len(bls),
            "pages": [s.page_start, s.page_end],
            "equations": has_eq,
            "tables": has_tab,
            "images_nearby": has_img,
            "is_container": s.is_container,
        })

    if method == "none":
        report["anomalies"].append({
            "kind": "NO_HEADINGS",
            "detail": "No headings detected via outline or font heuristics; treating whole document as one section.",
        })
    if any(st["chars"] < 150 and not st.get("is_container") for st in sec_stats[1:]) and len(sec_stats) > 3:
        report["warnings"].append(
            "Some sections are very short (<150 chars); they may be heading-detection false positives or genuinely short sections."
        )
    if n_pages >= 40:
        report["warnings"].append(f"Long document ({n_pages} pages); consider reading sections in batches.")
    if any(page_meta.get(p, {}).get("ncols", 1) >= 2 for p in page_meta):
        report["layout"] = "multi-column detected; reading order corrected column-major"
    n_imgs = sum(len(page_meta.get(p, {}).get("images", [])) for p in page_meta)
    if n_imgs > len(figs) * 2 and n_imgs > 4:
        report["warnings"].append(
            f"{n_imgs} embedded images but only {len(figs)} captions found; some figures may lack captions or be logos."
        )

    skeleton = {
        "source": os.path.abspath(source_path),
        "metadata": meta_dict,
        "pages": n_pages,
        "body_font_size": round(body, 2),
        "heading_method": method,
        "sections": [asdict(s) for s in sections],
        "section_stats": sec_stats,
        "blocks": [asdict(b) for b in all_blocks],
        "figures": [asdict(f) for f in figs],
        "tables": tables_out,
        "page_meta": {str(k): v for k, v in page_meta.items()},
    }
    return {"status": "success", "skeleton": skeleton, "report": report}


# --------------------------------------------------------------------------- #
# PDF Fallback Backends & Non-PDF Readers
# --------------------------------------------------------------------------- #

def _text_pages_to_blocks(pages_text: list[str]) -> dict[int, list[Block]]:
    blocks_by_page: dict[int, list[Block]] = {}
    for pno, txt in enumerate(pages_text, 1):
        paras = [p for p in re.split(r"\n\s*\n", txt or "") if p.strip()]
        bls = []
        for idx, p in enumerate(paras):
            lines = [(ln, []) for ln in p.splitlines() if ln.strip()]
            joined = _join_lines(lines) if lines else _norm(p)
            if joined:
                bls.append(Block(bid=f"p{pno}:b{len(bls)}", page=pno, idx=len(bls), kind=K_OTHER, text=joined))
        blocks_by_page[pno] = bls
    return blocks_by_page


def _extract_pdf_stdlib(pdf_path: str, max_pages: int | None) -> tuple[list[str], str] | None:
    """Lightweight pure-stdlib fallback for uncompressed or ASCII FlateDecode PDFs."""
    try:
        raw = open(pdf_path, "rb").read()
    except OSError:
        return None
    if re.search(rb"/Encrypt\b", raw):
        return [], "ENCRYPTED"

    def _decode_pdf_str(b: bytes) -> str:
        out = bytearray()
        i = 0
        while i < len(b):
            ch = b[i]
            if ch == 92 and i + 1 < len(b):  # backslash
                nxt = b[i + 1]
                esc = {110: 10, 114: 13, 116: 9, 98: 8, 102: 12, 40: 40, 41: 41, 92: 92}
                if nxt in esc:
                    out.append(esc[nxt])
                    i += 2
                    continue
                if 48 <= nxt <= 55:
                    oct_digits = b[i + 1 : i + 4]
                    m_oct = re.match(rb"[0-7]{1,3}", oct_digits)
                    if m_oct:
                        out.append(int(m_oct.group(0), 8) & 0xFF)
                        i += 1 + len(m_oct.group(0))
                        continue
            out.append(ch)
            i += 1
        return out.decode("latin-1", errors="ignore")

    streams: list[bytes] = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", raw, re.S):
        chunk = m.group(1)
        try:
            chunk = zlib.decompress(chunk)
        except Exception:
            pass
        if b"BT" in chunk and (b"Tj" in chunk or b"TJ" in chunk):
            streams.append(chunk)

    if not streams:
        return None

    pages_text: list[str] = []
    for st in streams[: (max_pages or len(streams))]:
        parts: list[str] = []
        for bt in re.finditer(rb"BT(.*?)ET", st, re.S):
            block_txt: list[str] = []
            for tok in re.finditer(rb"\(((?:\\.|[^\\()])*)\)\s*Tj|\[(.*?)\]\s*TJ", bt.group(1), re.S):
                if tok.group(1) is not None:
                    block_txt.append(_decode_pdf_str(tok.group(1)))
                elif tok.group(2) is not None:
                    segs = [_decode_pdf_str(sm.group(1)) for sm in re.finditer(rb"\(((?:\\.|[^\\()])*)\)", tok.group(2))]
                    block_txt.append("".join(segs))
            joined = _norm("".join(block_txt))
            if joined:
                parts.append(joined)
        if parts:
            pages_text.append("\n\n".join(parts))

    combined = "\n".join(pages_text)
    if len(combined) < 100:
        return None
    printable = sum(1 for ch in combined if ch.isprintable() or ch in "\n\r\t")
    alpha = sum(1 for ch in combined if ch.isalpha() or "\u4e00" <= ch <= "\u9fff")
    if printable / max(len(combined), 1) < 0.85 or alpha < 40:
        return None
    return pages_text, "stdlib-pdf"


def _extract_pdf_fallback(pdf_path: str, max_pages: int | None, report: dict[str, Any]) -> dict[str, Any]:
    pages_text: list[str] = []
    tables_raw: list[dict] = []
    backend = None

    # 1. pdfplumber
    try:
        import pdfplumber  # type: ignore
        with pdfplumber.open(pdf_path) as pdf:
            n_total = len(pdf.pages)
            n = min(n_total, max_pages) if max_pages else n_total
            report["pages"] = n
            report["total_pages_in_file"] = n_total
            for i in range(n):
                pg = pdf.pages[i]
                pages_text.append(pg.extract_text() or "")
                try:
                    for tb in pg.extract_tables() or []:
                        rows = [[_norm(c or "") for c in r] for r in tb if any(c for c in r)]
                        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
                            tables_raw.append({
                                "page": i + 1, "anchor": f"p{i + 1}:b0", "rows": rows,
                                "markdown": _format_markdown_table(rows),
                            })
                except Exception:
                    pass
        backend = "pdfplumber"
    except ImportError:
        pass
    except Exception as e:
        if "password" in str(e).lower() or "encrypt" in str(e).lower():
            report["anomalies"].append({"kind": "ENCRYPTED", "detail": str(e)})
            return {"status": "refused", "reason": "encrypted PDF requires a password", "skeleton": None, "report": report}

    # 2. pypdf / PyPDF2
    if backend is None:
        for mod_name in ("pypdf", "PyPDF2"):
            try:
                mod = __import__(mod_name)
                reader = mod.PdfReader(pdf_path)
                if getattr(reader, "is_encrypted", False):
                    try:
                        ok = reader.decrypt("")
                    except Exception:
                        ok = 0
                    if not ok:
                        report["anomalies"].append({"kind": "ENCRYPTED", "detail": "PDF is password protected."})
                        return {"status": "refused", "reason": "encrypted PDF requires a password", "skeleton": None, "report": report}
                n_total = len(reader.pages)
                n = min(n_total, max_pages) if max_pages else n_total
                report["pages"] = n
                report["total_pages_in_file"] = n_total
                for i in range(n):
                    pages_text.append(reader.pages[i].extract_text() or "")
                backend = mod_name
                break
            except ImportError:
                continue
            except Exception as e:
                return {"status": "failed", "reason": f"cannot open PDF via {mod_name}: {e}", "skeleton": None, "report": report}

    # 3. pdftotext CLI
    if backend is None and shutil.which("pdftotext"):
        try:
            proc = subprocess.run(["pdftotext", "-layout", pdf_path, "-"], capture_output=True, check=True)
            raw = proc.stdout.decode("utf-8", "replace")
            split_pages = raw.split("\f")
            if split_pages and not split_pages[-1].strip():
                split_pages = split_pages[:-1]
            n_total = len(split_pages)
            n = min(n_total, max_pages) if max_pages else n_total
            report["pages"] = n
            report["total_pages_in_file"] = n_total
            pages_text = split_pages[:n]
            backend = "pdftotext"
        except Exception as e:
            return {"status": "failed", "reason": f"pdftotext failed: {e}", "skeleton": None, "report": report}

    # 4. pure-stdlib fallback for simple ASCII/FlateDecode PDFs
    if backend is None:
        std_res = _extract_pdf_stdlib(pdf_path, max_pages)
        if std_res is not None:
            std_pages, std_tag = std_res
            if std_tag == "ENCRYPTED":
                report["anomalies"].append({"kind": "ENCRYPTED", "detail": "PDF appears encrypted."})
                return {"status": "refused", "reason": "encrypted PDF requires a password", "skeleton": None, "report": report}
            pages_text = std_pages
            report["pages"] = len(pages_text)
            report["total_pages_in_file"] = len(pages_text)
            backend = std_tag
            report["warnings"].append("Used pure-stdlib PDF text fallback; install pymupdf for layout and table extraction.")

    if backend is None:
        return {
            "status": "failed",
            "reason": "No PDF backend available (install pymupdf, pdfplumber, pypdf, or pdftotext)",
            "skeleton": None,
            "report": report,
        }

    report["backend"] = backend
    blocks_by_page = _text_pages_to_blocks(pages_text)
    if sum(len(b.text) for bls in blocks_by_page.values() for b in bls) < 100:
        report["anomalies"].append({"kind": "NO_TEXT_LAYER", "detail": "Fallback PDF backend extracted no usable text."})
        return {"status": "refused", "reason": "no text layer and OCR unavailable", "skeleton": None, "report": report}

    page_meta = {p: {"ncols": 1, "fallback": backend} for p in blocks_by_page}
    return _build_skeleton_from_blocks(
        pdf_path,
        len(blocks_by_page),
        blocks_by_page,
        page_meta,
        report,
        preset_tables=tables_raw,
    )


def _split_page_markers(text: str) -> list[tuple[int, str]]:
    """Split text with optional '=== page N ===' or form-feed markers into [(page, chunk)]."""
    if "=== page " in text:
        pages: list[tuple[int, str]] = []
        cur_page = 1
        buf: list[str] = []
        for line in text.splitlines():
            m = re.match(r"^\s*===\s*page\s+(\d+)\s*===\s*$", line, re.I)
            if m:
                if buf:
                    pages.append((cur_page, "\n".join(buf)))
                    buf = []
                cur_page = int(m.group(1))
            else:
                buf.append(line)
        if buf:
            pages.append((cur_page, "\n".join(buf)))
        return pages or [(1, text)]
    if "\f" in text:
        parts = [p for p in text.split("\f") if p.strip()]
        return [(i + 1, p) for i, p in enumerate(parts)] or [(1, text)]
    return [(1, text)]


def _extract_non_pdf(path: str, max_pages: int | None, report: dict[str, Any]) -> dict[str, Any]:
    """Ingest Markdown, plain text, JSON/JSONL paper passages, or JATS XML into skeleton schema."""
    ext = os.path.splitext(path)[1].lower()
    report["backend"] = f"native:{ext.lstrip('.') or 'text'}"
    blocks_by_page: dict[int, list[Block]] = {}
    preset_heads: list[tuple[Block, str, str, int]] = []
    preset_tables: list[dict] = []
    preset_method: str | None = None

    if ext in (".json", ".jsonl"):
        raw_text = open(path, encoding="utf-8-sig", errors="replace").read()
        records: list[dict] = []
        if ext == ".jsonl":
            for ln in raw_text.splitlines():
                if ln.strip():
                    obj = json.loads(ln)
                    if isinstance(obj, dict):
                        records.append(obj)
        else:
            data = json.loads(raw_text)
            if isinstance(data, list):
                records = [x for x in data if isinstance(x, dict)]
            elif isinstance(data, dict):
                if data.get("title") and isinstance(data.get("title"), str):
                    report["metadata"] = {"title": data["title"]}
                for key in ("sections", "paragraphs", "blocks", "passages", "content"):
                    if isinstance(data.get(key), list):
                        for item in data[key]:
                            if isinstance(item, dict):
                                records.append(item)
                            elif isinstance(item, str):
                                records.append({"text": item})
                        break
                if not records and isinstance(data.get("text"), str):
                    records = [{"text": data["text"]}]

        # Flatten section containers that hold nested paragraphs/blocks
        flat_paras: list[dict] = []
        for rec in records:
            sec_title = rec.get("heading") or rec.get("section_title") or rec.get("title") or rec.get("section") or ""
            nested = None
            for k in ("paragraphs", "blocks", "passages"):
                if isinstance(rec.get(k), list):
                    nested = rec[k]
                    break
            if nested is not None:
                if sec_title:
                    flat_paras.append({"_heading": str(sec_title), "page": rec.get("page") or 1})
                for sub in nested:
                    if isinstance(sub, dict):
                        flat_paras.append({"section": sec_title, **sub})
                    elif isinstance(sub, str):
                        flat_paras.append({"section": sec_title, "text": sub, "page": rec.get("page") or 1})
            else:
                flat_paras.append(rec)

        last_sec = ""
        for rec in flat_paras:
            page = int(rec.get("page") or rec.get("page_number") or 1)
            if max_pages and page > max_pages:
                continue
            bls = blocks_by_page.setdefault(page, [])
            if "_heading" in rec:
                ht = _norm(rec["_heading"])
                b = Block(bid=f"p{page}:b{len(bls)}", page=page, idx=len(bls), kind=K_HEAD, text=ht, font_size=12.0, bold=True)
                bls.append(b)
                mh = _is_numbered_title(ht)
                preset_heads.append((b, mh[0] if mh else "", mh[1] if mh else ht, mh[2] if mh else 1))
                last_sec = ht
                continue
            sec = _norm(str(rec.get("section") or rec.get("section_path") or ""))
            if sec and sec != last_sec:
                b_h = Block(bid=f"p{page}:b{len(bls)}", page=page, idx=len(bls), kind=K_HEAD, text=sec, font_size=12.0, bold=True)
                bls.append(b_h)
                mh = _is_numbered_title(sec)
                preset_heads.append((b_h, mh[0] if mh else "", mh[1] if mh else sec, mh[2] if mh else 1))
                last_sec = sec
            txt = _norm(str(rec.get("text") or rec.get("content") or rec.get("body") or rec.get("paragraph") or ""))
            if not txt:
                continue
            pid = rec.get("paragraph_id") or rec.get("id") or rec.get("pid")
            b = Block(
                bid=f"p{page}:b{len(bls)}", page=page, idx=len(bls), kind=K_PARA, text=txt, font_size=10.0,
                source_para_id=str(pid) if pid is not None else None,
            )
            bls.append(b)
        preset_method = "structured-json" if preset_heads else None

    elif ext == ".xml":
        tree = ET.parse(path)
        root = tree.getroot()
        def _el_text(el) -> str:
            return _norm("".join(el.itertext()))
        title_el = root.find(".//article-title")
        if title_el is not None and _el_text(title_el):
            report["metadata"] = {"title": _el_text(title_el)}
        bls = blocks_by_page.setdefault(1, [])
        if report.get("metadata", {}).get("title"):
            bls.append(Block(bid=f"p1:b{len(bls)}", page=1, idx=len(bls), kind=K_PARA, text=report["metadata"]["title"], font_size=14.0, bold=True))
        abs_el = root.find(".//abstract")
        if abs_el is not None:
            bh = Block(bid=f"p1:b{len(bls)}", page=1, idx=len(bls), kind=K_HEAD, text="Abstract", font_size=12.0, bold=True)
            bls.append(bh)
            preset_heads.append((bh, "", "Abstract", 1))
            for p in abs_el.findall(".//p"):
                pt = _el_text(p)
                if pt:
                    bls.append(Block(bid=f"p1:b{len(bls)}", page=1, idx=len(bls), kind=K_PARA, text=pt, font_size=10.0))
        def _walk_sec_node(sec, lvl: int) -> None:
            t_el = sec.find("title")
            ht = _el_text(t_el) if t_el is not None else "Untitled section"
            bh = Block(bid=f"p1:b{len(bls)}", page=1, idx=len(bls), kind=K_HEAD, text=ht, font_size=12.0, bold=True)
            bls.append(bh)
            mh = _is_numbered_title(ht)
            preset_heads.append((bh, mh[0] if mh else "", mh[1] if mh else ht, mh[2] if mh else lvl))
            for child in sec:
                tag = child.tag.split("}")[-1]
                if tag == "p":
                    pt = _el_text(child)
                    if pt:
                        bls.append(Block(bid=f"p1:b{len(bls)}", page=1, idx=len(bls), kind=K_PARA, text=pt, font_size=10.0))
                elif tag in ("fig", "table-wrap"):
                    cap = child.find("caption")
                    ct = _el_text(cap) if cap is not None else _el_text(child)
                    if ct:
                        bls.append(Block(bid=f"p1:b{len(bls)}", page=1, idx=len(bls), kind=K_CAPTION, text=ct, font_size=9.0))
                elif tag == "sec":
                    _walk_sec_node(child, lvl + 1)

        body_el = root.find(".//body")
        if body_el is not None:
            for top_sec in body_el.findall("sec"):
                _walk_sec_node(top_sec, 1)
        preset_method = "jats-xml" if preset_heads else None

    else:
        raw_text = open(path, encoding="utf-8-sig", errors="replace").read()
        chunks = _split_page_markers(raw_text)
        if max_pages:
            chunks = chunks[:max_pages]
        for page, chunk in chunks:
            bls = blocks_by_page.setdefault(page, [])
            para_buf: list[str] = []
            lines = chunk.splitlines()
            i = 0

            def flush_para() -> None:
                if not para_buf:
                    return
                joined = _join_lines([(ln, []) for ln in para_buf])
                para_buf.clear()
                if joined:
                    bls.append(Block(bid=f"p{page}:b{len(bls)}", page=page, idx=len(bls), kind=K_OTHER, text=joined, font_size=10.0))

            while i < len(lines):
                ln = lines[i].rstrip()
                stripped = ln.strip()
                if not stripped:
                    flush_para()
                    i += 1
                    continue
                md_h = re.match(r"^(#{1,4})\s+(.+?)\s*$", stripped)
                if md_h:
                    flush_para()
                    lvl = len(md_h.group(1))
                    ht = _norm(md_h.group(2))
                    if lvl == 1 and not report.get("metadata", {}).get("title") and len(bls) == 0:
                        report["metadata"] = {"title": ht}
                        bls.append(Block(bid=f"p{page}:b{len(bls)}", page=page, idx=len(bls), kind=K_PARA, text=ht, font_size=14.0, bold=True))
                    else:
                        b = Block(bid=f"p{page}:b{len(bls)}", page=page, idx=len(bls), kind=K_HEAD, text=ht, font_size=12.0, bold=True)
                        bls.append(b)
                        mh = _is_numbered_title(ht) or _parse_cn_heading(ht) or _parse_roman_heading(ht)
                        if mh:
                            preset_heads.append((b, mh[0], mh[1], mh[2]))
                        else:
                            preset_heads.append((b, "", ht, max(1, lvl - 1)))
                    i += 1
                    continue
                # Markdown pipe table block
                if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
                    flush_para()
                    tab_lines = [stripped]
                    j = i + 1
                    while j < len(lines) and lines[j].strip().startswith("|"):
                        tab_lines.append(lines[j].strip())
                        j += 1
                    rows = []
                    for idx_row, tl in enumerate(tab_lines):
                        if idx_row == 1 and re.match(r"^\|[\s:|-]+\|$", tl):
                            continue
                        cells = [_norm(c) for c in tl.strip("|").split("|")]
                        if any(cells):
                            rows.append(cells)
                    if rows:
                        bid = f"p{page}:b{len(bls)}"
                        compact = " ; ".join(" | ".join(c for c in r if c) for r in rows)
                        bls.append(Block(bid=bid, page=page, idx=len(bls), kind=K_TABLE, text=compact, font_size=9.5))
                        preset_tables.append({"page": page, "anchor": bid, "rows": rows, "markdown": _format_markdown_table(rows)})
                    i = j
                    continue
                para_buf.append(stripped)
                i += 1
            flush_para()
        preset_method = "markdown" if preset_heads else None

    n_pages = len(blocks_by_page) or 1
    report["pages"] = n_pages
    report["total_pages_in_file"] = n_pages
    page_meta = {p: {"ncols": 1, "native_text": True} for p in blocks_by_page}
    return _build_skeleton_from_blocks(
        path,
        n_pages,
        blocks_by_page,
        page_meta,
        report,
        preset_heads=preset_heads if preset_heads else None,
        preset_method=preset_method,
        preset_tables=preset_tables,
    )


# --------------------------------------------------------------------------- #
# Main extraction
# --------------------------------------------------------------------------- #

def _is_pdf_file(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"%PDF"
    except OSError:
        return False


def extract(pdf_path: str, ocr_lang: str = "eng", max_pages: int | None = None, force_ocr: bool = False) -> dict[str, Any]:
    report: dict[str, Any] = {"input": os.path.abspath(pdf_path), "anomalies": [], "warnings": []}
    if not os.path.exists(pdf_path):
        return {"status": "failed", "reason": f"file not found: {pdf_path}", "skeleton": None, "report": report}

    if not _is_pdf_file(pdf_path) and os.path.splitext(pdf_path)[1].lower() in (".md", ".txt", ".json", ".jsonl", ".xml"):
        return _extract_non_pdf(pdf_path, max_pages, report)

    if pymupdf is None:
        return _extract_pdf_fallback(pdf_path, max_pages, report)

    try:
        doc = pymupdf.open(pdf_path)
    except Exception as e:
        return {"status": "failed", "reason": f"cannot open PDF: {e}", "skeleton": None, "report": report}

    if doc.is_encrypted:
        try:
            ok = doc.authenticate("")
        except Exception:
            ok = False
        if not ok:
            report["anomalies"].append({
                "kind": "ENCRYPTED",
                "detail": "PDF is password protected; text cannot be extracted without the password.",
            })
            return {"status": "refused", "reason": "encrypted PDF requires a password", "skeleton": None, "report": report}
        report["warnings"].append("PDF was encrypted with an empty user password; opened without a password.")

    n_pages = len(doc)
    if max_pages:
        n_pages = min(n_pages, max_pages)
    report["pages"] = n_pages
    report["total_pages_in_file"] = len(doc)
    report["metadata"] = {k: v for k, v in (doc.metadata or {}).items() if v}
    report["backend"] = "pymupdf"

    # Quick text-layer check
    sample = list(range(0, len(doc), max(1, len(doc) // 8)))
    chars = sum(len(doc[i].get_text().strip()) for i in sample)
    ocr_used = False
    if chars < 20 * len(sample) or force_ocr:
        if chars < 20 * len(sample):
            report["anomalies"].append({
                "kind": "NO_TEXT_LAYER",
                "detail": "Sampled pages contain almost no embedded text (scanned or image-only PDF).",
            })
        try:
            import pytesseract  # type: ignore
            from PIL import Image  # type: ignore
        except ImportError:
            report["anomalies"].append({
                "kind": "OCR_UNAVAILABLE",
                "detail": "pytesseract/Pillow not installed; OCR not possible in this environment.",
            })
            return {"status": "refused", "reason": "no text layer and OCR unavailable", "skeleton": None, "report": report}

        tess_cmd = getattr(getattr(pytesseract, "pytesseract", None), "tesseract_cmd", "tesseract") or "tesseract"
        if not (os.path.isfile(tess_cmd) or shutil.which(tess_cmd)):
            report["anomalies"].append({
                "kind": "OCR_UNAVAILABLE",
                "detail": f"Tesseract binary ({tess_cmd!r}) not found on PATH; OCR unavailable.",
            })
            return {"status": "refused", "reason": "no text layer and OCR unavailable", "skeleton": None, "report": report}

        ocr_used = True
        report["ocr"] = {"used": True, "lang": ocr_lang}

    blocks_by_page: dict[int, list[Block]] = {}
    page_meta: dict[int, dict] = {}
    page_heights: dict[int, float] = {}
    drawing_clusters_by_page: dict[int, list[list[float]]] = {}
    all_tables: list[dict] = []

    if ocr_used:
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
        for pno in range(n_pages):
            pix = doc[pno].get_pixmap(dpi=200)
            try:
                text = pytesseract.image_to_string(Image.open(io.BytesIO(pix.tobytes("png"))), lang=ocr_lang)
            except Exception as e:
                report["anomalies"].append({
                    "kind": "OCR_UNAVAILABLE",
                    "detail": f"OCR execution failed on page {pno + 1}: {e}",
                })
                return {"status": "refused", "reason": "no text layer and OCR unavailable", "skeleton": None, "report": report}
            paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
            bls = [Block(bid=f"p{pno + 1}:b{i}", page=pno + 1, idx=i, kind=K_OTHER, text=_norm(p)) for i, p in enumerate(paras)]
            blocks_by_page[pno + 1] = bls
            page_meta[pno + 1] = {"ncols": 1, "ocr": True}
            page_heights[pno + 1] = float(doc[pno].rect.height)
    else:
        raw_pages = [_extract_page_items(doc, pno) for pno in range(n_pages)]
        multi_counts = [rp["raw_ncols"] for rp in raw_pages if rp["raw_ncols"] >= 2]
        doc_ncols = 1
        if len(multi_counts) >= 2 or (n_pages > 0 and len(multi_counts) >= max(1, n_pages * 0.4)):
            doc_ncols = statistics.mode(multi_counts)

        for rp in raw_pages:
            ncols = rp["raw_ncols"]
            pw = rp["pw"]
            if ncols == 1 and doc_ncols >= 2:
                xs = []
                wide_chars = 0
                narrow_chars = 0
                for b in rp["raw_blocks"]:
                    if b["type"] != 0:
                        continue
                    w = b["bbox"][2] - b["bbox"][0]
                    ch = sum(len(s["text"].strip()) for ln in b["lines"] for s in ln["spans"])
                    if w > pw * 0.55 and ch >= 120:
                        wide_chars += ch
                    elif pw * 0.18 <= w <= pw * 0.52 and ch >= 40:
                        narrow_chars += ch
                        xs.append((b["bbox"][0] + b["bbox"][2]) / 2)
                if wide_chars <= narrow_chars and xs and min(xs) < pw * 0.45 and max(xs) > pw * 0.55:
                    ncols = doc_ncols

            ordered, pg_tables = _finalize_page_blocks(rp, ncols)
            pno1 = rp["pno"] + 1
            blocks_by_page[pno1] = ordered
            page_heights[pno1] = rp["ph"]
            page_meta[pno1] = {"ncols": ncols, "images": rp["images"], "n_drawings": rp["n_drawings"]}
            if rp.get("drawing_clusters"):
                drawing_clusters_by_page[pno1] = rp["drawing_clusters"]
            all_tables.extend(pg_tables)

    outline = _outline_sections(doc)
    return _build_skeleton_from_blocks(
        pdf_path,
        n_pages,
        blocks_by_page,
        page_meta,
        report,
        outline=outline,
        preset_tables=all_tables,
        page_heights=page_heights,
        drawing_clusters_by_page=drawing_clusters_by_page,
        ocr_used=ocr_used,
    )


def write_sections_md(skeleton: dict, path: str, max_chars_per_section: int = 6000) -> None:
    blocks = {b["bid"]: b for b in skeleton["blocks"]}
    tables_by_anchor = {t["anchor"]: t for t in skeleton.get("tables", []) if t.get("anchor")}
    lines = [f"# {os.path.basename(skeleton['source'])} — sections (machine skeleton)\n"]
    for s in skeleton["sections"]:
        bls = [blocks[i] for i in s["block_ids"] if i in blocks]
        rendered: list[str] = []
        fig_run: list[str] = []

        def flush_fig_run() -> None:
            if not fig_run:
                return
            if len(fig_run) == 1:
                b_single = blocks[fig_run[0]]
                rendered.append(f"[{b_single['bid']}|{b_single['kind']}] {b_single['text']}")
            else:
                rendered.append(f"[... {len(fig_run)} figure axis/label blocks omitted: {fig_run[0]}..{fig_run[-1]}]")
            fig_run.clear()

        for b in bls:
            if b["kind"] == K_NOISE:
                continue
            if b["kind"] == K_FIGTEXT:
                fig_run.append(b["bid"])
                continue
            flush_fig_run()
            if b["kind"] == K_TABLE and b["bid"] in tables_by_anchor and tables_by_anchor[b["bid"]].get("markdown"):
                rendered.append(f"[{b['bid']}|{b['kind']}]\n{tables_by_anchor[b['bid']]['markdown']}")
            else:
                rendered.append(f"[{b['bid']}|{b['kind']}] {b['text']}")
        flush_fig_run()

        text = "\n\n".join(rendered)
        truncated = False
        if len(text) > max_chars_per_section:
            text = text[:max_chars_per_section] + f"\n\n[... truncated {len(text) - max_chars_per_section} chars; use `inspect --section {s['sid']}` or read skeleton.json]"
            truncated = True
        lines.append(
            f"\n## {s['sid']} {('§' + s['number'] + ' ') if s['number'] else ''}{s['title']}  "
            f"(pp.{s['page_start']}–{s['page_end']}, anchor {s['anchor']}){'  [TRUNCATED]' if truncated else ''}\n\n{text}\n"
        )
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf")
    ap.add_argument("out_dir")
    ap.add_argument("--ocr-lang", default="eng+chi_sim" if os.name != "nt" else "eng")
    ap.add_argument("--max-pages", type=int, default=None)
    ap.add_argument("--force-ocr", action="store_true")
    ap.add_argument("--max-chars", type=int, default=6000)
    a = ap.parse_args(argv)
    os.makedirs(a.out_dir, exist_ok=True)
    res = extract(a.pdf, ocr_lang=a.ocr_lang, max_pages=a.max_pages, force_ocr=a.force_ocr)
    rep = res.get("report", {})
    rep["status"] = res["status"]
    if res.get("reason"):
        rep["reason"] = res["reason"]
    with open(os.path.join(a.out_dir, "extract_report.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    if res["status"] != "success":
        print(json.dumps({"status": res["status"], "reason": res.get("reason"), "report": rep}, ensure_ascii=False, indent=1))
        return 2
    with open(os.path.join(a.out_dir, "skeleton.json"), "w", encoding="utf-8") as f:
        json.dump(res["skeleton"], f, ensure_ascii=False, indent=1)
    write_sections_md(res["skeleton"], os.path.join(a.out_dir, "sections.md"), a.max_chars)
    print(json.dumps({
        "status": "success",
        "out_dir": a.out_dir,
        "pages": rep["pages"],
        "sections": rep["sections"],
        "heading_method": rep["heading_method"],
        "backend": rep.get("backend"),
        "figures": rep["figures"],
        "tables": rep["tables"],
        "structured_tables": rep.get("structured_tables", 0),
        "anomalies": rep["anomalies"],
        "warnings": rep["warnings"],
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
