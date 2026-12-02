#!/usr/bin/env python3
"""
papertrans.parse — PDF → structured blocks with page/bbox/font hints.

Backend priority: PyMuPDF (best layout) → pypdf (text-only, layout mode) → pdftotext CLI.
Every block gets: id (P{page:02d}B{idx:02d}), page, bbox, font hints, role.

Usage:
  python -m papertrans.parse INPUT.pdf --out work/doc.json [--backend auto|pymupdf|pypdf|pdftotext] [--max-pages N]
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
from collections import Counter
import subprocess
import sys
from pathlib import Path
from typing import Any

from .formula import recover_display_fractions
from .layout_tables import CONTENTS_LEADER_RE, bold_span, recover_segmented_rule_tables

# ---------------------------------------------------------------------------------------------
# Role classification regexes
# ---------------------------------------------------------------------------------------------
CAPTION_RE = re.compile(
    r"^\s*(?:Fig(?:ure)?\.?|Table|Scheme|Chart|Algorithm|Box)\s*\.?\s*(?:S?\d+[a-z]?|[IVXLCDM]+)"
    r"(?:\s*[:.\-–—|]|\s+(?=(?-i:[A-Z])))",
    re.I,
)
TABLE_LABEL_RE = re.compile(
    r"^Table\s*\.?\s*(S?\d+[a-z]?|[IVXLCDM]+)(?:\s*[:.\-–—|]|\s+(?=(?-i:[A-Z])))",
    re.I,
)
REF_START_RE = re.compile(r"^\s*(?:\[\d+\]|\d{1,3}\.\s+|[A-Z][A-Za-z'’\-]+\s+(?:et al\.|and\s+[A-Z]))")
DOI_RE = re.compile(r"\b10\.\d{4,9}/\S+", re.I)
ARXIV_RE = re.compile(r"arXiv:\d{4}\.\d{4,5}(v\d+)?", re.I)
CITE_RE = re.compile(r"\[\d+(?:\s*[,–-]\s*\d+)*[a-z]?\]|\(\s*[A-Z][^()]{1,40}\d{4}[a-z]?\s*(?:;[^()]*)?\)")
EQUATION_HINT_RE = re.compile(r"\\begin\{|\\frac\{|\\sum_|\\int_|\\mathbf\{|\\mathrm\{|\$\$|\\\[\s*$")
MATH_SYM_RE = re.compile(r"[∫≈≤≥≠±×÷∂∇∞√∝∈ℝℕℤ⇌∑∏]")
SUBSCRIPT_RE = re.compile(r"\b[A-Za-z]_\{?[A-Za-z0-9]+\}?")
RELATION_RE = re.compile(r"(?<![A-Za-z<>=])[A-Za-z]\s*(?:=|≤|≥|<|>|≈)\s*[\d(]|10\^?\{?[-−]?\d+|\d+\s*±\s*\d+")
LIST_RE = re.compile(r"^\s*(?:\(\d{1,2}\)|[a-z]\)|[•·▪–-]|\d+\.)\s+")
PAGE_NUM_RE = re.compile(r"^\s*\d{1,4}\s*$")
HEADER_FOOT_RE = re.compile(
    r"(?:arXiv:|doi:|DOI|ISSN|Proceedings|Journal of|Vol\.|Received|Accepted|Published|"
    r"Downloaded|Copyright|©|Licensed under|Creative Commons|Preprint|Manuscript|"
    r"Running head|in review|Not for distribution|page \d+ of \d+|hereby grants|attribution is provided|"
    r"licen[cs]ed under|open access|This article is|downloaded from)", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
NUMBERED_HEADING_RE = re.compile(r"^(?:(?:\d+(?:\.\d+)*|[A-Z]|[IVX]{1,5})\.?\s+)[A-Za-z]")
FOOTNOTE_START_RE = re.compile(r"^\s*(?:\^\{(\d{1,3})\}|(\d{1,3}))[.)]?\s*(?=[A-Z]|https?://)")
JOURNAL_BANNER_RE = re.compile(
    r"^(?:ARTICLES?|LETTERS?|REVIEWS?|RESEARCH(?:\s*\|\s*RESEARCH)?\s+ARTICLES?|BRIEF\s+COMMUNICATIONS?|COMMUNICATIONS?|PERSPECTIVES?|ANALYSIS)$",
    re.I,
)
GLYPH_STRIP_RE = re.compile(r"^1234567890[():,;.\s]*$")
UPPER_RATIO_MIN = 0.85  # ALL CAPS detection


# ---------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------
def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z]+", text)


def _upper_ratio(text: str) -> float:
    w = _words(text)
    if not w:
        return 0.0
    return sum(1 for x in w if len(x) > 1 and x.isupper()) / len(w)


def _digits(text: str) -> list[str]:
    return re.findall(r"(?<![A-Za-z])[-−]?\d+(?:[.,]\d+)?", text)


_LIGATURES = str.maketrans({
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl",
    "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st",
})


def _clean(text: str) -> str:
    text = text.translate(_LIGATURES).replace("\u00ad\n", "").replace("\u00ad", "")  # ligatures + soft hyphen
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


_KEEP_HYPHEN_PREFIX = {
    "non", "pre", "post", "anti", "self", "cross", "over", "under", "multi", "semi", "sub", "inter", "intra",
    "well", "high", "low", "five", "four", "three", "two", "one", "rate", "weak", "strong", "largely", "highly",
    "defect", "oxide", "hydroxyl", "polymer", "catalyst", "proton", "electron", "metal", "carbon", "axial",
    "inverse", "single", "double", "triple", "half", "full", "zero", "near", "far", "long", "short", "fine",
    "open", "closed", "real", "solid", "state", "time", "step", "layer", "size", "scale", "based", "free", "rich",
}
_KEEP_HYPHEN_SUFFIX = {
    "based", "rich", "free", "like", "dependent", "independent", "induced", "mediated", "catalyzed", "assisted",
    "driven", "bound", "linked", "doped", "coated", "modified", "supported", "coordinated", "encapsulated",
    "selective", "determining", "limiting", "scale", "level", "type", "step", "site", "sites", "atom", "atoms",
    "layer", "layers", "coordinate", "coordination", "isotope", "transfer", "relay", "channel", "defect",
    "defects", "oxide", "hydrophobic", "hydrophilic", "training", "tuning", "order", "term", "range", "distance",
    "width", "length", "dimension", "dimensional",
}


def _merge_lines(lines: list[str], known_hyphenated: set[str] | None = None) -> str:
    """Join PDF lines into one paragraph; keep compound/proper hyphens at EOL while stripping soft word breaks."""
    out = ""
    for ln in lines:
        ln = ln.rstrip()
        if not ln:
            continue
        if out.endswith("-") and not out.endswith(" -"):
            nxt = ln.lstrip()
            left_m = re.search(r"([A-Za-z0-9()]+)-$", out)
            right_m = re.match(r"([A-Za-z0-9()]+)", nxt)
            if right_m and right_m.group(1).lower() in ("and", "or"):
                out = out + " " + nxt
            elif left_m and right_m:
                lw, rw = left_m.group(1), right_m.group(1)
                keep = (
                    (known_hyphenated and f"{lw}-{rw}".lower() in known_hyphenated)
                    or any(c.isupper() or c.isdigit() for c in lw)
                    or rw[0].isupper()
                    or rw[0].isdigit()
                    or lw.lower() in _KEEP_HYPHEN_PREFIX
                    or rw.lower() in _KEEP_HYPHEN_SUFFIX
                )
                out = (out + nxt) if keep else (out[:-1] + nxt)
            else:
                out = out[:-1] + nxt
        else:
            out = (out + " " + ln).strip() if out else ln
    return _clean(out)


# ---------------------------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------------------------
def _join_spans(spans: list[dict], gap_em: float = 0.18) -> str:
    """Concatenate spans on one line, inserting a space where the horizontal gap between spans indicates one
    (PyMuPDF often omits inter-word spaces in span text)."""
    out = ""
    prev = None
    base_span = None
    i = 0
    while i < len(spans):
        s = spans[i]
        txt = s.get("text", "")
        if not txt:
            i += 1
            continue
        # Leading superscript footnote letter at start of line (e.g. 'a' + 'Polymer-catalyst...')
        if prev is None and re.fullmatch(r"[a-z]", txt.strip()):
            ns = next((spans[k] for k in range(i + 1, len(spans)) if spans[k].get("text", "").strip()), None)
            if ns is not None:
                lead_size = s.get("size") or 10.0
                lead_origin = s.get("origin")
                ns_size = ns.get("size") or lead_size
                ns_origin = ns.get("origin")
                if lead_size <= 0.88 * ns_size and lead_origin and ns_origin and lead_origin[1] < ns_origin[1] - 0.12 * ns_size:
                    out += txt.strip() + " "
                    prev = s
                    i += 1
                    continue
        base_size = (base_span.get("size") if base_span else None) or (prev.get("size") if prev else None) or 10.0
        base_y = (base_span.get("origin") or [None, None])[1] if base_span else None
        s_size = s.get("size") or base_size
        s_origin = s.get("origin")
        is_elevated = (base_y is not None and s_origin is not None and s_origin[1] < base_y - 0.15 * base_size)
        if not is_elevated and base_span is not None and s_size <= 0.82 * base_size and s.get("bbox") and base_span.get("bbox"):
            is_elevated = (s["bbox"][3] < base_span["bbox"][3] - 0.15 * base_size
                           and s["bbox"][1] <= base_span["bbox"][1] + 0.25 * base_size)
        is_smaller = s_size <= 0.88 * base_size
        is_sup_span = (
            prev is not None
            and out.rstrip() != ""
            and ((bool(s.get("flags", 0) & 1) and is_smaller) or (is_elevated and s_size <= 0.85 * base_size))
        )
        if is_sup_span and re.fullmatch(r"[a-g]", txt.strip()):
            ns = next((spans[k] for k in range(i + 1, len(spans)) if spans[k].get("text", "").strip()), None)
            sep_after = " " if (ns is not None and re.match(r"^[−\-+0-9A-Z]", ns.get("text", "").lstrip())) else ""
            out += txt.strip() + sep_after
            prev = s
            i += 1
            continue
        if is_sup_span:
            sup_group = [s]
            j = i + 1
            while j < len(spans):
                ns = spans[j]
                ntxt = ns.get("text", "")
                if not ntxt:
                    j += 1
                    continue
                ns_size = ns.get("size") or base_size
                ns_origin = ns.get("origin")
                ns_elevated = (base_y is not None and ns_origin is not None and ns_origin[1] < base_y - 0.15 * base_size)
                ns_smaller = ns_size <= 0.88 * base_size
                if ((bool(ns.get("flags", 0) & 1) and ns_smaller) or (ns_elevated and ns_size <= 0.85 * base_size)) and re.fullmatch(r"[−\-+.\d,–]+", ntxt.strip()):
                    sup_group.append(ns)
                    j += 1
                else:
                    break
            sup_txt = "".join(g.get("text", "").strip() for g in sup_group)
            stripped_out = out.rstrip()
            if re.fullmatch(r"[−\-]?\d+(?:[.,–\-]\d+)*", sup_txt) and not stripped_out.endswith(("·", "×", "=", "+", "(", "[", "/")):
                if out and out[-1] in "-−" and len(out) >= 2 and re.search(r"(?:10|[A-Za-z)])$", out[:-1]):
                    sup_txt = out[-1] + sup_txt
                    out = out[:-1]
                out += "^{" + sup_txt + "}"
                prev = sup_group[-1]
                i = j
                continue
        if prev is not None and not txt[0].isspace() and out and not out[-1].isspace():
            size = s.get("size") or prev.get("size") or 10.0
            gap = s["bbox"][0] - prev["bbox"][2]
            if gap > gap_em * size and not (out.endswith("(") or txt[0] in ")],.;:"):
                out += " "
        out += txt
        prev = s
        if not (s.get("flags", 0) & 1) or not is_smaller:
            base_span = s
        i += 1
    return out


def _table_regions(page, blocks: list[dict]) -> None:
    """Label the text inside horizontally ruled tables anchored 1-to-1 by table captions."""
    captions = [(b, TABLE_LABEL_RE.match(b["lines"][0])) for b in blocks if b.get("bbox")
                and not CONTENTS_LEADER_RE.search(_merge_lines(b["lines"]))]
    captions = [(b, m[1].upper()) for b, m in captions if m]
    structured = {b["table_id"] for b in blocks if b.get("table_id")}
    captions = [(b, label) for b, label in captions if label not in structured]
    if not captions:
        return
    page_h = page.rect.height or 792.0
    rules = sorted(
        [drawing["rect"] for drawing in page.get_drawings()
         if drawing["rect"].height <= 2.5 and drawing["rect"].width >= 50
         and drawing["rect"].y0 >= 0.05 * page_h],
        key=lambda r: (round(r.x0 / 3), round(r.x1 / 3), r.y0),
    )
    if len(rules) < 2:
        return

    # Cluster horizontal rules into candidate table grids (splitting across captions or large vertical gaps)
    groups: list[list] = []
    for r in rules:
        if not groups or abs(r.x0 - groups[-1][0].x0) > 2.5 or abs(r.x1 - groups[-1][0].x1) > 2.5:
            groups.append([r])
        else:
            prev_r = groups[-1][-1]
            if abs(r.y0 - prev_r.y0) < 1.5:
                continue  # skip double-stroked duplicate rules at the same y
            split_here = (r.y0 < prev_r.y0 - 1.0) or ((r.y0 - prev_r.y0) > 180)
            if not split_here:
                for cap, _ in captions:
                    cx, cy, cx1, cy1 = cap["bbox"]
                    cap_mid = 0.5 * (cy + cy1)
                    if prev_r.y0 < cap_mid < r.y0 and (min(cx1, r.x1) - max(cx, r.x0)) >= 20:
                        split_here = True
                        break
            if split_here:
                groups.append([r])
            else:
                groups[-1].append(r)

    grids = [sorted(g, key=lambda r: r.y0) for g in groups if len(g) >= 2]
    if not grids:
        return

    # Build valid (grid_idx, cap_idx, dist) pairs where no other caption separates grid and caption
    pairs: list[tuple[int, int, float]] = []
    for gi, g in enumerate(grids):
        gx0 = min(r.x0 for r in g)
        gx1 = max(r.x1 for r in g)
        gy0, gy1 = g[0].y0, g[-1].y0
        for ci, (cap, _) in enumerate(captions):
            cx, cy, cx1, cy1 = cap["bbox"]
            if min(cx1, gx1) - max(cx, gx0) < 20:
                continue
            if gy0 >= cy1 - 6:
                dist = abs(gy0 - cy1)
                lo, hi = cy1, gy0
                box_y0 = cy1 + 1 if (gy0 > cy1 + 8 and gy0 - cy1 <= 55) else gy0 - 2
            elif gy1 <= cy + 6:
                dist = abs(cy - gy1)
                lo, hi = gy1, cy
                box_y0 = gy0 - 2
            else:
                continue
            if dist > 55:
                continue
            has_content = any(
                b is not cap and b.get("bbox")
                and (min(b["bbox"][2], gx1 + 3) - max(b["bbox"][0], gx0 - 3)) >= 10
                and (min(b["bbox"][3], gy1 + 2) - max(b["bbox"][1], box_y0)) >= 4
                for b in blocks
            )
            if not has_content:
                continue
            blocked = any(
                oi != ci
                and lo < 0.5 * (ocap["bbox"][1] + ocap["bbox"][3]) < hi
                and (min(ocap["bbox"][2], gx1) - max(ocap["bbox"][0], gx0)) >= 20
                for oi, (ocap, _) in enumerate(captions)
            )
            if not blocked:
                pairs.append((gi, ci, dist))

    # 1-to-1 assignment: grids with fewer candidate captions first, then shortest distance
    cand_count: dict[int, int] = {}
    for gi, _, _ in pairs:
        cand_count[gi] = cand_count.get(gi, 0) + 1
    pairs.sort(key=lambda item: (cand_count[item[0]], item[2]))
    used_grids: set[int] = set()
    used_caps: set[int] = set()
    assigned: list[tuple[list, dict, str]] = []
    for gi, ci, _ in pairs:
        if gi in used_grids or ci in used_caps:
            continue
        used_grids.add(gi)
        used_caps.add(ci)
        assigned.append((grids[gi], captions[ci][0], captions[ci][1]))

    rect = type(page.rect)

    for g, caption, label in assigned:
        gx0 = min(r.x0 for r in g)
        gx1 = max(r.x1 for r in g)
        _, _, _, cap_y1 = caption["bbox"]
        box_y0 = cap_y1 + 1 if (g[0].y0 > cap_y1 + 8 and g[0].y0 - cap_y1 <= 55) else g[0].y0 - 2
        box = rect(gx0 - 3, box_y0, gx1 + 3, g[-1].y0 + 2)
        region = page.get_text("dict", clip=box)
        spans = [s for block in region["blocks"] for line in block.get("lines", [])
                 for s in line["spans"] if s["text"].strip()]
        raw_baselines = sorted({round(s["origin"][1], 1) for s in spans if not s.get("flags", 0) & 1})
        baselines: list[float] = []
        for y in raw_baselines:
            if not baselines or y - baselines[-1] > 3.5:
                baselines.append(y)
        rows = {}
        for s in spans:
            if not baselines:
                break
            y = min(baselines, key=lambda y: abs(y - s["origin"][1]))
            rows.setdefault(y, []).append(s)
        cells_by_row = []
        for y, row in sorted(rows.items()):
            groups_row = []
            for s in sorted(row, key=lambda s: s["bbox"][0]):
                if groups_row and s["bbox"][0] - groups_row[-1][-1]["bbox"][2] < 0.85 * s["size"]:
                    groups_row[-1].append(s)
                else:
                    groups_row.append([s])
            cells_by_row.append({"y": y, "cells": [
                {"x": round(grp[0]["bbox"][0], 1), "text": _join_spans(grp).strip()} for grp in groups_row
            ]})
        if len(cells_by_row) < 2:
            continue
        consumed = []
        for b in blocks:
            if b is caption or not b.get("bbox"):
                continue
            bx0, by0, bx1, by1 = b["bbox"]
            r = rect(bx0, by0, bx1, by1)
            inter_w = max(0.0, min(box.x1, bx1) - max(box.x0, bx0))
            inter_h = max(0.0, min(box.y1, by1) - max(box.y0, by0))
            area = max(1e-6, (bx1 - bx0) * (by1 - by0))
            if box.contains(r) or (inter_w * inter_h) / area >= 0.5:
                consumed.append(b)
        if not consumed:
            continue
        all_xs = sorted(cell["x"] for row in cells_by_row for cell in row["cells"])
        col_clusters: list[list[float]] = []
        for cx in all_xs:
            if not col_clusters or cx - col_clusters[-1][-1] > 14.0:
                col_clusters.append([cx])
            else:
                col_clusters[-1].append(cx)
        col_xs = [statistics.median(cl) for cl in col_clusters]
        lines = []
        for row in cells_by_row:
            slots = [""] * len(col_xs)
            for cell in row["cells"]:
                ci = min(range(len(col_xs)), key=lambda k: abs(col_xs[k] - cell["x"]))
                slots[ci] = (slots[ci] + " " + cell["text"]).strip() if slots[ci] else cell["text"]
            lines.append("\t".join(slots))
        template = consumed[0]
        blocks[:] = [b for b in blocks if b not in consumed]
        blocks.append(dict(template, bbox=[round(box.x0, 1), round(box.y0, 1), round(box.x1, 1), round(box.y1, 1)],
                           lines=lines, nchars=sum(map(len, lines)), table_id=label, table_rows=cells_by_row))


def _make_raw_block(pno: int, W: float, H: float, bbox: list[float], line_records: list[dict]) -> dict[str, Any]:
    lines = [rec["text"] for rec in line_records]
    tab_lines: list[str] = []
    prev_y0: float | None = None
    prev_x1: float | None = None
    for rec in line_records:
        ly0, lx0, lx1 = rec["bbox"][1], rec["bbox"][0], rec["bbox"][2]
        lsize = rec["size"] or 10.0
        if tab_lines and prev_y0 is not None and abs(ly0 - prev_y0) <= 4.0 and prev_x1 is not None and (lx0 - prev_x1) >= max(6.0, 0.7 * lsize):
            tab_lines[-1] = tab_lines[-1] + "\t" + rec["text"].strip()
        else:
            tab_lines.append(rec["text"].strip())
        prev_y0 = ly0
        prev_x1 = lx1
    sizes = [s for rec in line_records for s in rec["sizes"]]
    bold = sum(rec["bold"] for rec in line_records)
    ital = sum(rec["ital"] for rec in line_records)
    mono = sum(rec["mono"] for rec in line_records)
    n = sum(rec["n"] for rec in line_records)
    return {
        "page": pno + 1,
        "bbox": [round(x, 1) for x in bbox],
        "first_x0": round(line_records[0]["bbox"][0], 1),
        "last_x1": round(line_records[-1]["bbox"][2], 1),
        "width": W, "height": H,
        "lines": lines,
        "_line_bboxes": [rec["bbox"] for rec in line_records],
        "_tabular_lines": tab_lines,
        "size": round(sum(sizes) / len(sizes), 2) if sizes else None,
        "bold": round(bold / n, 2) if n else 0.0,
        "italic": round(ital / n, 2) if n else 0.0,
        "mono": round(mono / n, 2) if n else 0.0,
        "nchars": sum(len(x) for x in lines),
    }



def _recover_framed_tables(page, blocks, captions):
    """Recover a table enclosed with its bottom caption from the positioned text."""
    Rect = type(page.rect)

    for caption, label in captions:
        if any(b.get("table_id") == label for b in blocks):
            continue
        cap = Rect(caption["bbox"])
        frames = [d["rect"] for d in page.get_drawings() if d["rect"].width >= 90
                  and d["rect"].height >= 45 and cap in d["rect"] + (-1, -1, 1, 1)
                  and d["rect"].y1 - cap.y1 <= 22]
        if not frames:
            continue
        frame = min(frames, key=lambda r: r.get_area())
        content = [b for b in blocks if b is not caption and b.get("bbox")
                   and Rect(b["bbox"]) in frame + (-1, -1, 1, 1) and b["bbox"][3] <= cap.y0]
        if not content:
            continue

        # Positioned text lines with a shared baseline form a row even when they
        # come from distinct PDF blocks. A wide cell is left in its own column.
        clip = Rect(frame.x0, frame.y0, frame.x1, cap.y0)
        region = page.get_text("dict", clip=clip)
        by_baseline: dict[float, list[dict]] = {}
        for block in region["blocks"]:
            for line in block.get("lines", []):
                spans = [s for s in line["spans"] if s["text"].strip()]
                if spans:
                    y = spans[0]["origin"][1]
                    band = next((known for known in by_baseline if abs(known - y) <= 1.5), y)
                    by_baseline.setdefault(band, []).extend(spans)
        positioned = []
        for y, spans in sorted(by_baseline.items()):
            cells: list[list[dict]] = []
            for span in sorted(spans, key=lambda s: s["bbox"][0]):
                if cells and span["bbox"][0] - cells[-1][-1]["bbox"][2] < max(4, span["size"]):
                    cells[-1].append(span)
                else:
                    cells.append([span])
            positioned.append((y, [(cell[0]["bbox"][0], _join_spans(cell).strip()) for cell in cells]))
        widths = Counter(len(cells) for _, cells in positioned if len(cells) >= 3)
        if not widths:
            continue
        ncols, frequency = widths.most_common(1)[0]
        if frequency < 3:
            continue
        complete = [(i, cells) for i, (_, cells) in enumerate(positioned) if len(cells) == ncols]
        col_xs = [statistics.median(cell[j][0] for _, cell in complete) for j in range(ncols)]
        first, last = complete[0][0], complete[-1][0]

        def project(cells):
            slots = [""] * ncols
            for x, value in cells:
                col = min(range(ncols), key=lambda j: abs(x - col_xs[j]))
                slots[col] = " ".join(filter(None, (slots[col], value)))
            return slots

        # Header lines may wrap independently. Group headings in column one
        # and data rows retain their original order after the combined header.
        prefix = [project(cells) for _, cells in positioned[:first]]
        headers = [i for i, slots in enumerate(prefix) if not slots[0] and any(slots[1:])]
        if not headers:
            continue
        end = headers[-1] + 1
        header = [" ".join(slots[j] for slots in prefix[:end] if slots[j]) for j in range(ncols)]
        if sum(bool(s) for s in header) < ncols - 1:
            continue
        rows = [header, *prefix[end:], *(project(cells) for _, cells in positioned[first:last + 1])]
        cutoff = positioned[last][0] + 3
        consumed = [b for b in content if b["bbox"][1] <= cutoff]
        notes = [b for b in content if b["bbox"][1] > cutoff]
        if not consumed:
            continue
        for b in notes:
            b["table_note_id"] = label
        box = [min(b["bbox"][0] for b in consumed), min(b["bbox"][1] for b in consumed),
               max(b["bbox"][2] for b in consumed), max(b["bbox"][3] for b in consumed)]
        lines = ["\t".join(row) for row in rows]
        blocks[:] = [b for b in blocks if b not in consumed]
        blocks.append(dict(consumed[0], bbox=box, lines=lines, nchars=sum(map(len, lines)),
                           table_id=label, table_rows=[{"cells": [{"text": c} for c in row]} for row in rows]))


def _recover_partial_table_grids(page, blocks):
    """Join aligned native table fragments near a numbered caption."""
    captions = [(b, TABLE_LABEL_RE.match(b["lines"][0])) for b in blocks if b.get("lines")
                and not CONTENTS_LEADER_RE.search(_merge_lines(b["lines"]))]
    captions = [(b, m[1].upper()) for b, m in captions if m]
    if not captions or all(any(b.get("table_id") == label for b in blocks) for _, label in captions):
        return
    import contextlib
    import io
    if hasattr(page, "find_tables"):
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                tables = getattr(page.find_tables(), "tables", [])
        except (AttributeError, ImportError, RuntimeError, ValueError):
            tables = []
    else:
        tables = []
    for caption, label in captions:
        if any(b.get("table_id") == label for b in blocks):
            continue
        cx, cy, cx1, cy1 = caption["bbox"]
        candidates = [t for t in tables if t.col_count >= 3 and
                      abs(t.bbox[0] - cx) < 20 and 0 < cy - t.bbox[3] < 160]
        if not candidates:
            continue
        nearest = min(candidates, key=lambda t: cy - t.bbox[3])
        aligned = sorted([t for t in candidates if abs(t.bbox[0] - nearest.bbox[0]) < 3
                          and abs(t.bbox[2] - nearest.bbox[2]) < 3
                          and t.col_count == nearest.col_count], key=lambda t: t.bbox[1])
        top, bottom = aligned[0].bbox[1], aligned[-1].bbox[3]
        x0, _, x1, _ = nearest.bbox
        headers = [b for b in blocks if b is not caption and b.get("bbox") and
                   x0 - 2 <= b["bbox"][0] < b["bbox"][2] <= x1 + 2 and
                   top - 48 <= b["bbox"][1] < b["bbox"][3] <= top]
        # A multi-column header above data is required to avoid absorbing prose.
        header_cells = [b for b in headers if b["bbox"][2] - b["bbox"][0] < (x1 - x0) * .45]
        if len(header_cells) < nearest.col_count - 1:
            continue
        boundaries = [cell[0] for cell in nearest.rows[0].cells if cell]
        if len(boundaries) != nearest.col_count:
            continue
        header = [""] * nearest.col_count
        header_cells = [b for b in header_cells if b["bbox"][0] >= boundaries[1] - 3]
        for b in header_cells:
            column = max(i for i, x in enumerate(boundaries) if x <= b["bbox"][0] + 3)
            header[column] = (header[column] + " " + _merge_lines(b["lines"])).strip()
        if not header_cells:
            continue
        y0 = min(b["bbox"][1] for b in header_cells)
        timed_rows = [(t.rows[i].bbox[1], [cell or "" for cell in row])
                      for t in aligned for i, row in enumerate(t.extract())]
        labels = [b for b in blocks if b.get("bbox") and b["bbox"][0] < boundaries[1] - 3
                  and x0 - 2 <= b["bbox"][0] and b["bbox"][2] <= x1 + 2
                  and y0 <= b["bbox"][1] < b["bbox"][3] <= bottom
                  and not any(max(b["bbox"][1], t.bbox[1]) < min(b["bbox"][3], t.bbox[3]) for t in aligned)]
        timed_rows.extend((b["bbox"][1], [_merge_lines(b["lines"])] + [""] * (nearest.col_count - 1)) for b in labels)
        rows = [header] + [row for _, row in sorted(timed_rows, key=lambda pair: pair[0])]
        consumed = [b for b in blocks if b is not caption and b.get("bbox") and
                    x0 - 2 <= b["bbox"][0] < b["bbox"][2] <= x1 + 2
                    and y0 - 1 <= b["bbox"][1] < b["bbox"][3] <= bottom + 2]
        if not consumed:
            continue
        lines = ["\t".join(row) for row in rows]
        template = consumed[0]
        blocks[:] = [b for b in blocks if b not in consumed]
        blocks.append(dict(template, bbox=[x0, y0, x1, bottom], lines=lines, nchars=sum(map(len, lines)),
                           table_id=label, table_rows=[{"cells": [{"text": c} for c in row]} for row in rows]))
        for b in blocks:
            if b is not caption and b.get("bbox") and x0-2 <= b["bbox"][0] and b["bbox"][2] <= x1+2:
                if bottom < b["bbox"][1] < b["bbox"][3] < cy:
                    b["table_note_id"] = label
    _recover_framed_tables(page, blocks, captions)


def _caption_columns(blocks, width):
    """Join same-font caption text that continues below the label or in the next column."""
    consumed = set()
    for cap in blocks:
        text = _merge_lines(cap["lines"])
        if not CAPTION_RE.match(text) or TABLE_LABEL_RE.match(text) or CONTENTS_LEADER_RE.search(text):
            continue
        size = cap.get("size") or 0
        if not size:
            continue
        fragments = [cap]
        left, top, _, _ = cap["bbox"]
        options = [
            b for b in blocks if b is not cap and id(b) not in consumed and b["nchars"] >= 35
            and abs((b.get("size") or 0) - size) <= .25 and not b.get("_role_hint")
            and not CAPTION_RE.match(_merge_lines(b["lines"]))
        ]
        same_column = sorted((b for b in options if abs(b["bbox"][0] - left) <= 5),
                             key=lambda b: b["bbox"][1])
        for b in same_column:
            previous = fragments[-1]
            if not -1 <= b["bbox"][1] - previous["bbox"][3] <= size * .8:
                continue
            if _merge_lines(previous["lines"]).endswith((".", "!", "?")) and b["bold"] > .4:
                break
            fragments.append(b)
        bottom = fragments[-1]["bbox"][3]
        next_column = sorted(
            (b for b in options if b["bbox"][0] - left >= .22 * width and abs(b["bbox"][1] - top) <= size
             and abs(b["bbox"][3] - bottom) <= 2.5 * size and len(b["lines"]) >= 2),
            key=lambda b: b["bbox"][0],
        )
        if next_column and (
                not _merge_lines(fragments[-1]["lines"]).endswith((".", "!", "?"))
                or re.match(r"^\(?[A-Za-z][).,]\s", next_column[0]["lines"][0].strip())):
            fragments.append(next_column[0])
        if len(fragments) > 1:
            cap["_source_boxes"] = [b["bbox"] for b in fragments]
            cap["bbox"] = [min(b["bbox"][0] for b in fragments), top,
                           max(b["bbox"][2] for b in fragments), max(b["bbox"][3] for b in fragments)]
            cap["lines"] = [line for b in fragments for line in b["lines"]]
            cap["nchars"] = sum(map(len, cap["lines"]))
            consumed.update(id(b) for b in fragments[1:])
    return [b for b in blocks if id(b) not in consumed]


def _short_subheading_line(line, following_line):
    """Detect a short, left-aligned typographic change on its own line."""
    title = _clean(line["text"])
    body = _clean(following_line["text"])
    return (
        7 <= len(title) <= 90 and len(_words(title)) <= 12
        and bool(re.match(r"^[A-Z]", title)) and not title.endswith((".", ",", "?", "!", ":", ";", "–", "-"))
        and not CAPTION_RE.match(title) and not JOURNAL_BANNER_RE.fullmatch(title)
        and len(body) >= 15 and bool(re.match(r"^[A-Z]", body))
        and abs(line["bbox"][0] - following_line["bbox"][0]) <= 2
        and following_line["bbox"][1] > line["bbox"][1] + 4
        and ((line["bold_ratio"] >= .7 and following_line["bold_ratio"] < .3)
             or (0.36 <= line["size"] - following_line["size"] <= 1.2
                 and line["font"] != following_line["font"] and line["bbox"][2] < following_line["bbox"][2] - 20))
    )


def _paragraph_line_groups(lines):
    """Use an indented first line after a terminated paragraph as a reliable break."""
    if len(lines) < 3:
        return [lines]
    left = statistics.median(r["bbox"][0] for r in lines)
    width = max(r["bbox"][2] for r in lines) - left
    if width < 100 or CAPTION_RE.match(lines[0]["text"]):
        return [lines]
    starts = [0]
    for i in range(1, len(lines) - 1):
        previous, first, following = lines[i - 1:i + 2]
        indent = first["bbox"][0] - left
        if (5 <= indent <= 20 and abs(following["bbox"][0] - left) <= 2
                and previous["text"].rstrip().endswith((".", "!", "?"))
                and previous["bbox"][2] < left + .94 * width
                and re.match(r"^[A-Z]", first["text"].strip()) and first["bbox"][2] > left + .72 * width):
            starts.append(i)
    return [lines[start:end] for start, end in zip(starts, starts[1:] + [len(lines)])]


def _line_group_box(lines):
    return [min(r["bbox"][0] for r in lines), min(r["bbox"][1] for r in lines),
            max(r["bbox"][2] for r in lines), max(r["bbox"][3] for r in lines)]


def _verified_title_range(lines, title):
    def key(text):
        return "".join(c for c in text.casefold() if c.isalnum())

    expected = key(title)
    if len(expected) < 15:
        return None
    for start in range(len(lines)):
        seen = ""
        for end in range(start, len(lines)):
            seen += key(lines[end]["text"])
            if seen == expected:
                return start, end + 1
            if not expected.startswith(seen):
                break
    return None


def _parse_pymupdf(pdf: Path, max_pages: int | None) -> list[dict[str, Any]]:
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    doc = fitz.open(str(pdf))
    pdf_title = _clean((doc.metadata or {}).get("title") or "").lstrip("\ufeff")
    pages = []
    for pno in range(len(doc)):
        if max_pages and pno >= max_pages:
            break
        page = doc[pno]
        W, H = page.rect.width, page.rect.height
        d = recover_display_fractions(page, page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT))
        raw = []
        for b in d.get("blocks", []):
            if b.get("type") != 0:
                continue
            line_recs = []
            for ln in b.get("lines", []):
                spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
                if not spans:
                    continue
                ln_bbox = list(ln.get("bbox") or (spans[0]["bbox"][0], spans[0]["bbox"][1], spans[-1]["bbox"][2], spans[-1]["bbox"][3]))
                lsizes, lbold, lital, lmono, ln_n = [], 0, 0, 0, 0
                for s in spans:
                    L = len(s["text"])
                    lsizes += [s["size"]] * max(1, L)
                    if bold_span(s):
                        lbold += L
                    if "italic" in s.get("font", "").lower() or "oblique" in s.get("font", "").lower() or (s.get("flags", 0) & 2):
                        lital += L
                    if "mono" in s.get("font", "").lower() or "courier" in s.get("font", "").lower():
                        lmono += L
                    ln_n += max(1, L)
                line_recs.append({
                    "text": _join_spans(spans),
                    "bbox": ln_bbox,
                    "sizes": lsizes,
                    "size": sum(lsizes) / len(lsizes) if lsizes else 10.0,
                    "font": max(spans, key=lambda span: len(span["text"]))["font"],
                    "bold": lbold, "bold_ratio": lbold / max(1, ln_n),
                    "ital": lital, "mono": lmono, "n": ln_n,
                })
            if not line_recs:
                continue
            if b.get("papertrans_equation"):
                recovered = _make_raw_block(pno, W, H, list(b["bbox"]), line_recs)
                recovered["_role_hint"] = "equation"
                if b.get("papertrans_formula_uncertain"):
                    recovered["_formula_issue"] = b.get("papertrans_formula_issue") or "Check the original displayed formula."
                raw.append(recovered)
                continue
            title_range = _verified_title_range(line_recs, pdf_title) if pno == 0 and pdf_title else None
            if title_range:
                start, end = title_range
                for records, role in ((line_recs[:start], "pageheader"), (line_recs[start:end], "title"),
                                      (line_recs[end:], "")):
                    if records:
                        part = _make_raw_block(pno, W, H, _line_group_box(records), records)
                        if role:
                            part["_role_hint"] = role
                        if role == "title":
                            part["lines"] = [pdf_title]
                            part["nchars"] = len(pdf_title)
                        raw.append(part)
                continue
            # Split leading bold/heading lines from following body lines if grouped in one PyMuPDF block
            split_idx = None
            leading_subheading = len(line_recs) >= 2 and _short_subheading_line(*line_recs[:2])
            if leading_subheading:
                split_idx = 1
            elif len(line_recs) >= 2:
                cum_chars = 0
                for idx in range(len(line_recs) - 1):
                    cur_r = line_recs[idx]
                    nxt_r = line_recs[idx + 1]
                    cum_chars += len(cur_r["text"])
                    same_band = abs(nxt_r["bbox"][1] - cur_r["bbox"][1]) <= 4.0
                    bold_drop = cur_r["bold_ratio"] >= 0.7 and nxt_r["bold_ratio"] < 0.3
                    size_drop = (cur_r["size"] - nxt_r["size"]) >= 0.8 and cur_r["size"] >= 10.5
                    if not same_band and cum_chars <= 140 and (bold_drop or size_drop) and len(nxt_r["text"].strip()) >= 15:
                        if all(line_recs[k]["bold_ratio"] >= 0.7 or (line_recs[k]["size"] - nxt_r["size"]) >= 0.8 for k in range(idx + 1)):
                            split_idx = idx + 1
            if split_idx is not None:
                head_recs = line_recs[:split_idx]
                body_recs = line_recs[split_idx:]
                head = _make_raw_block(pno, W, H, _line_group_box(head_recs), head_recs)
                if leading_subheading:
                    head["_role_hint"] = "heading"
                raw.append(head)
            else:
                body_recs = line_recs
            for group in _paragraph_line_groups(body_recs):
                block = _make_raw_block(pno, W, H, _line_group_box(group), group)
                if group[0] is not body_recs[0]:
                    block["_paragraph_start"] = True
                raw.append(block)
        recover_segmented_rule_tables(page, raw, d["blocks"], TABLE_LABEL_RE, _join_spans, _merge_lines)
        _table_regions(page, raw)
        _recover_partial_table_grids(page, raw)
        raw = _caption_columns(raw, W)
        if raw and page.rect.width > 0 and page.rect.height > 0:
            page_area = page.rect.width * page.rect.height
            try:
                is_scanned = any(
                    (ib.width * ib.height) >= 0.75 * page_area
                    for img in page.get_images()
                    for ib in page.get_image_rects(img[0])
                )
            except Exception:  # noqa: BLE001
                is_scanned = False
            if is_scanned:
                raw[0]["_scanned_ocr"] = True
        pages.append(raw)
    doc.close()
    return pages


def _parse_pypdf(pdf: Path, max_pages: int | None) -> list[dict[str, Any]]:
    import pypdf  # type: ignore

    reader = pypdf.PdfReader(str(pdf))
    pages = []
    for pno, page in enumerate(reader.pages):
        if max_pages and pno >= max_pages:
            break
        try:
            text = page.extract_text(extraction_mode="layout") or ""
        except Exception:  # noqa: BLE001
            text = page.extract_text() or ""
        raw = []
        for para in re.split(r"\n\s*\n", text):
            lines = [ln for ln in para.splitlines() if ln.strip()]
            if not lines:
                continue
            raw.append({
                "page": pno + 1, "bbox": None, "width": None, "height": None,
                "lines": lines, "size": None, "bold": None, "italic": None, "mono": None,
                "nchars": sum(len(x) for x in lines),
            })
        pages.append(raw)
    return pages


def _parse_pdftotext(pdf: Path, max_pages: int | None) -> list[dict[str, Any]]:
    exe = shutil.which("pdftotext")
    if not exe:
        raise RuntimeError("pdftotext not found")
    cmd = [exe, "-layout", "-enc", "UTF-8"]
    if max_pages:
        cmd += ["-f", "1", "-l", str(max_pages)]
    cmd += [str(pdf), "-"]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    pages = []
    for pno, ptext in enumerate(out.split("\f")):
        raw = []
        for para in re.split(r"\n\s*\n", ptext):
            lines = [ln for ln in para.splitlines() if ln.strip()]
            if not lines:
                continue
            raw.append({
                "page": pno + 1, "bbox": None, "width": None, "height": None,
                "lines": lines, "size": None, "bold": None, "italic": None, "mono": None,
                "nchars": sum(len(x) for x in lines),
            })
        pages.append(raw)
    return pages


# ---------------------------------------------------------------------------------------------
# Role classification
# ---------------------------------------------------------------------------------------------
GHOST_RE = re.compile(r"^(?:(?:the|just|this|are|will|but|my|we|be|its|in|is|of|a|and|to|it|that|for|on|with|as|was|at|by|an|or|not|from|have|has|had|you|they|he|she|which|their|our|all|can|may|do|does|did|if|then|than|so|such|no|nor|only|own|same|too|very|s|t|o|d|ll|re|ve|m)\b[\s]*)+$", re.I)
_GHOST_SINGLE = set(GHOST_RE.pattern.split("(?:")[1].split(")")[0].replace("\\b", "").split("|"))


def _is_ghost(text: str) -> bool:
    """Invisible filler text some PDF generators embed (e.g. the 40 most common English words repeated)."""
    if len(text) > 200:
        return False
    return bool(GHOST_RE.match(text.strip())) and len(re.findall(r"[A-Za-z]+", text)) >= 2


def classify(block: dict[str, Any], ctx: dict[str, Any]) -> str:
    text = _merge_lines(block["lines"])
    n = block["nchars"]
    size = block.get("size") or ctx.get("body_size") or 10.0
    bold = block.get("bold") or 0.0
    page = block["page"]
    bbox = block.get("bbox")

    if _is_ghost(text) or GLYPH_STRIP_RE.match(text.strip()):
        return "boilerplate"
    if page == 1 and text.strip().casefold() == "check for updates":
        return "boilerplate"
    if len(_words(text)) == 1 and _words(text)[0].lower() in _GHOST_SINGLE and not re.search(r"[.,;:!?()]", text):
        return "boilerplate"

    # Position: page header/footer bands (only if font info available); long text in bands = body/footnote
    if bbox and block.get("height") and ctx.get("body_size"):
        H = block["height"]
        is_running = bool(HEADER_FOOT_RE.search(text)) or bool(PAGE_NUM_RE.match(text))
        if is_running and bbox[3] - bbox[1] > 4 * (bbox[2] - bbox[0]) and n < 240:
            return "pageheader"
        if bbox[1] < 0.22 * H and JOURNAL_BANNER_RE.match(text.strip()):
            return "pageheader"
        if bbox[1] < 0.08 * H and bbox[3] < 0.14 * H and n < 200 and size <= ctx["body_size"] * 1.05 and is_running:
            return "pageheader"
        if bbox[3] > 0.93 * H and size <= ctx["body_size"] * 1.05 and (n < 80 or (is_running and n < 240)):
            return "pagefooter"

    if n <= 3 and PAGE_NUM_RE.match(text):
        if not bbox or not block.get("height") or bbox[1] < 0.10 * block["height"] or bbox[3] > 0.90 * block["height"]:
            return "pagefooter"
    if EQUATION_HINT_RE.search(text) and (MATH_SYM_RE.search(text) or len(_words(text)) <= 4):
        return "equation"
    if CAPTION_RE.match(text) and not CONTENTS_LEADER_RE.search(text) and not re.match(
        r"^\s*(?:Fig(?:ure)?\.?|Table)\s+\d+\s+(?:shows|presents|summarizes|lists|compares|illustrates|demonstrates)\b",
        text,
    ):
        return "caption"
    if DOI_RE.search(text) and n < 400 and not CITE_RE.search(text[:60]):
        # DOI/isolated citation string
        pass
    if REF_START_RE.match(text) and (DOI_RE.search(text) or ARXIV_RE.search(text) or re.search(r"\d{4}[a-z]?\.", text[-200:])):
        return "reference"
    if n < 400 and re.search(
        r"(?:Copyright\s*©|©\s*\d{4}\s+The\s+Author|Published\s+by\s+Elsevier|Open\s+Access\s+article\s+under\s+the\s+CC\s+BY)",
        text, re.I,
    ):
        return "boilerplate"
    if HEADER_FOOT_RE.search(text) and n < 250 and (EMAIL_RE.search(text) or n < 120) and page <= 2:
        return "pageheader"
    if page <= 2 and n < 600 and (
        re.match(r"^(?:Published\s+Online|Lancet\s+\d{4}|N\s+Engl\s+J\s+Med|BMJ\s+\d{4}|JAMA\s+\d{4})\b", text, re.I)
        or (HEADER_FOOT_RE.search(text) and DOI_RE.search(text))
        or (bbox and block.get("height") and bbox[1] < 0.2 * block["height"] and HEADER_FOOT_RE.search(text) and n < 400)
    ):
        return "pageheader"  # arXiv / license / journal banner at top of first pages
    # Title / headings by font
    if HEADING_KEYWORDS.match(text.strip()) and n < 60:
        return "heading"
    if size >= 1.25 * ctx.get("body_size", 10) and bold >= 0.5 and n < 400:
        return "heading"
    if size >= 1.15 * ctx.get("body_size", 10) and n < 80 and not text.endswith((".", ",", ";", ":")) and _words(text) and _words(text)[0][0].isupper():
        return "heading"
    if bold >= 0.75 and size >= 0.92 * ctx.get("body_size", 10) and 4 <= n <= 180 and not text.endswith((".", ",", ";", ":")) and (NUMBERED_HEADING_RE.match(text) or n >= 12):
        return "heading"
    if _upper_ratio(text) >= UPPER_RATIO_MIN and 10 <= n <= 200:
        return "heading"
    if LIST_RE.match(text) or text.startswith(("\u2022", "\u25aa", "\u2013")):
        return "list"
    is_eq_num = bool(re.search(r"\(\d+\)\s*$", text))
    has_eq_func = bool(re.search(r"(?:softmax|erf|tanh|min|max|log|exp)\s*\(", text))
    if (n < 220 and bold < 0.6 and "=" in text and not text.endswith((".", "!", "?", ",", ";"))
            and (is_eq_num or MATH_SYM_RE.search(text) or has_eq_func or len(_words(text)) <= 6)):
        return "equation"
    body_size = ctx.get("body_size", 10.0)
    if bbox and block.get("height"):
        H = block["height"]
        if size < 0.93 * body_size and n < 700 and bbox[1] > 0.60 * H:
            return "footnote"
        if bbox[1] > 0.78 * H and n < 600 and bold < 0.6 and re.match(r"^(?:[*†‡§¶∗]|\d+[A-Z]|\[\d+\])", text):
            return "footnote"
        if bbox[1] > 0.88 * H and size < 0.97 * body_size and n < 300 and bold < 0.5:
            return "footnote"
    if RELATION_RE.search(text) or SUBSCRIPT_RE.search(text):
        return "body"  # body with math — still body, marked by flag
    return "body"


def _estimate_body_size(blocks: list[dict[str, Any]]) -> float:
    sizes = [b["size"] for b in blocks if b.get("size") and b["nchars"] > 80]
    if not sizes:
        sizes = [b["size"] for b in blocks if b.get("size")]
    if not sizes:
        return 10.0
    # mode with 0.5 bin
    from collections import Counter

    c = Counter(round(s * 2) / 2 for s in sizes)
    return float(c.most_common(1)[0][0])


# ---------------------------------------------------------------------------------------------
# Paragraph merging (PyMuPDF gives line-level or fragment-level blocks)
# ---------------------------------------------------------------------------------------------
def _same_column(a: dict, b: dict, W: float) -> bool:
    """Blocks share a column if x-centers are on the same side of the page midline, or overlap horizontally ≥ 60%."""
    ax0, ay0, ax1, ay1 = a["bbox"]
    bx0, by0, bx1, by1 = b["bbox"]
    ov = max(0, min(ax1, bx1) - max(ax0, bx0))
    wa, wb = ax1 - ax0, bx1 - bx0
    if wa > 0 and wb > 0 and ov / min(wa, wb) >= 0.6:
        return True
    mid = W / 2
    return (ax1 <= mid + 15 and bx1 <= mid + 15) or (ax0 >= mid - 15 and bx0 >= mid - 15)


def _has_unclosed_delim(text: str) -> bool:
    for left, right in (("(", ")"), ("[", "]"), ("{", "}")):
        depth = 0
        for ch in text:
            if ch == left:
                depth += 1
            elif ch == right and depth > 0:
                depth -= 1
        if depth > 0:
            return True
    return False


def _merge_inline_formula_fragments(raw: list[dict], W: float, body_size: float, line_h: float) -> list[dict]:
    """Rejoin horizontally adjacent or stacked formula fragments broken across PyMuPDF blocks."""
    out: list[dict] = []
    for raw_b in raw:
        b = dict(raw_b)
        b["lines"] = list(raw_b["lines"])
        if out and out[-1].get("bbox") and b.get("bbox") and not any(
                block.get("table_id") or block.get("table_note_id") or block.get("_role_hint")
                for block in (b, out[-1])):
            a = out[-1]
            ax0, ay0, ax1, ay1 = a["bbox"]
            bx0, by0, bx1, by1 = b["bbox"]
            ta = _merge_lines(a["lines"]).rstrip()
            tb = _merge_lines(b["lines"]).strip()
            ha, hb = max(1.0, ay1 - ay0), max(1.0, by1 - by0)
            ov_y = min(ay1, by1) - max(ay0, by0)
            horiz_adj = (ov_y >= 0.4 * min(ha, hb) and bx0 >= ax1 - 5 and (bx0 - ax1) <= 3.0 * body_size
                         and not ((ax1 - ax0) > 0.55 * W and (bx1 - bx0) > 0.55 * W))
            a_open = _has_unclosed_delim(ta) or bool(re.search(r"[=<>≤≥≈+\-−*/·×√(]\s*$", ta))
            a_frac_num = bool(re.search(r"[·×=+\-−(]\s*\d+$", ta))
            b_close = bool(re.match(r"^(?:[)\]}√/=]|[\d.]+\s*[)\]}]|h\s+1\s*\+)", tb))
            same_x_band = (min(ax1, bx1) - max(ax0, bx0) >= -20) and not (ax1 <= W / 2 - 10 and bx0 >= W / 2 + 10 and (bx0 - ax1) > 20)
            stacked_denom = (a_frac_num and re.fullmatch(r"\d+", tb)
                             and -1.2 * line_h <= by0 - ay1 <= 1.2 * line_h
                             and bx0 >= ax1 - 25 and bx1 <= ax1 + 15)
            stacked_eq = (-1.6 * line_h <= by0 - ay1 <= 1.4 * line_h and same_x_band and a_open
                          and (tb.startswith(("√", ")", "]", "}")) or bool(re.match(r"^\d+/\s*[π\w(]", tb)) or bool(re.fullmatch(r"\d+", tb))))
            if stacked_denom:
                a["lines"][-1] = a["lines"][-1].rstrip() + "/" + tb
                a["bbox"] = [round(min(ax0, bx0), 1), round(min(ay0, by0), 1),
                             round(max(ax1, bx1), 1), round(max(ay1, by1), 1)]
                a["last_x1"] = round(max(a.get("last_x1") or ax1, b.get("last_x1") or bx1), 1)
                a["nchars"] = sum(len(x) for x in a["lines"])
                continue
            if (horiz_adj and (a_open or b_close or bool(re.search(r"\d+/\d+$", ta)))) or stacked_eq:
                last_line = a["lines"][-1].rstrip()
                sep = "" if last_line.endswith(("√", "(", "[", "{", "/")) or tb.startswith((")", "]", "}", ",", ".", ";", ":")) else " "
                if stacked_eq and not horiz_adj and len(b["lines"]) > 1:
                    a["lines"][-1] = (last_line + sep + b["lines"][0].strip()).strip()
                    a["lines"].extend(b["lines"][1:])
                else:
                    a["lines"][-1] = (last_line + sep + tb).strip()
                a["bbox"] = [round(min(ax0, bx0), 1), round(min(ay0, by0), 1),
                             round(max(ax1, bx1), 1), round(max(ay1, by1), 1)]
                a["last_x1"] = round(max(a.get("last_x1") or ax1, b.get("last_x1") or bx1), 1)
                a["nchars"] = sum(len(x) for x in a["lines"])
                continue
        out.append(b)
    return out


def _should_merge(a: dict, b: dict, W: float, body_size: float, line_h: float) -> bool:
    if b.get("_paragraph_start") or any(
            block.get("table_id") or block.get("table_note_id") or block.get("_role_hint") for block in (a, b)):
        return False
    if not a.get("bbox") or not b.get("bbox"):
        return False
    if not _same_column(a, b, W):
        return False
    if b["bbox"][1] < a["bbox"][3] - 2:          # not below → different column flow
        return False
    gap = b["bbox"][1] - a["bbox"][3]
    if gap > 1.2 * line_h:                        # blank line = paragraph break
        return False
    sa, sb = a.get("size") or body_size, b.get("size") or body_size
    if abs(sa - sb) > 0.6:
        return False
    ta = _merge_lines(a["lines"])
    tb = _merge_lines(b["lines"])
    # don't merge across role boundaries: caption, heading-ish (bold), list start, equation, numbered sub-heading
    if any(CAPTION_RE.match(t) or JOURNAL_BANNER_RE.fullmatch(t) for t in (ta, tb)):
        return False
    if (a.get("bold", 0) >= 0.7 and b.get("bold", 0) < 0.35 and a["nchars"] < 140) or (
        NUMBERED_HEADING_RE.match(ta) and a.get("bold", 0) >= 0.5 and a["nchars"] < 140 and b.get("bold", 0) < 0.35
    ):
        return False
    if b.get("bold", 0) > 0.6 and b["nchars"] < 120:
        return False
    if re.match(r"^\d+(?:\.\d+)+\s+[A-Z]", tb) and b.get("bold", 0) >= 0.25 and len(tb) < 120:
        return False
    if HEADING_KEYWORDS.match(tb.strip()) and len(tb) < 80:
        return False
    if LIST_RE.match(tb) or LIST_RE.match(ta):
        return False
    if EQUATION_HINT_RE.search(tb) and len(_words(tb)) <= 4:
        return False
    if _upper_ratio(tb) >= UPPER_RATIO_MIN and 10 <= len(tb) <= 120:
        return False
    # indent-start (new paragraph starts with indented x0), unless continuing an incomplete sentence into a centered formula
    b_x0 = b.get("first_x0") if b.get("first_x0") is not None else b["bbox"][0]
    centered_formula = (
        b_x0 > a["bbox"][0] + 20
        and not ta.rstrip().endswith((".", "!", "?", ":", '."', '.”'))
        and (bool(RELATION_RE.search(tb)) or bool(MATH_SYM_RE.search(tb)) or bool(re.match(r"^(?:\d|[A-Za-z]\(|[=+\-−(])", tb)))
    )
    if b_x0 - a["bbox"][0] > 6 and len(tb) > 40 and not centered_formula:
        return False
    if re.match(r"^(?:Background|Methods|Findings|Interpretation|Funding)\s+[A-Z]", tb) and (b.get("size") or body_size) <= body_size * 1.05:
        return False
    # short previous line (< 78% of column width with terminal punctuation) = paragraph ended
    if a.get("_short_last") and not ta.endswith(("-", ",")):
        return False
    return True


def _merge_fragments(raw: list[dict], W: float, body_size: float) -> list[dict]:
    """Merge consecutive line/fragment blocks in the same column into paragraphs (geometry-aware blocks only)."""
    geo = [b for b in raw if b.get("bbox")]
    if not geo:
        return raw
    hs = [b["bbox"][3] - b["bbox"][1] for b in geo if len(b["lines"]) == 1]
    line_h = statistics.median(hs) if hs else 12.0
    raw = _merge_inline_formula_fragments(raw, W, body_size, line_h)

    col_bounds: dict[str, tuple[float, float]] = {}
    mid = W / 2
    for col_key, col_blocks in (
        ("L", [b for b in raw if b.get("bbox") and b["nchars"] >= 15 and (b.get("size") or body_size) >= 0.9 * body_size and b["bbox"][2] <= mid + 15]),
        ("R", [b for b in raw if b.get("bbox") and b["nchars"] >= 15 and (b.get("size") or body_size) >= 0.9 * body_size and b["bbox"][0] >= mid - 15]),
        ("F", [b for b in raw if b.get("bbox") and b["nchars"] >= 15 and (b.get("size") or body_size) >= 0.9 * body_size]),
    ):
        if len(col_blocks) >= 2:
            cx0 = min(b["bbox"][0] for b in col_blocks)
            cx1 = max(b["bbox"][2] for b in col_blocks)
            if cx1 - cx0 >= 0.35 * W:
                col_bounds[col_key] = (cx1, max(80.0, cx1 - cx0))

    def _is_short_last(blk: dict) -> bool:
        if not blk.get("bbox"):
            return False
        bx0, _, bx1, _ = blk["bbox"]
        col_key = "L" if bx1 <= mid + 15 and "L" in col_bounds else ("R" if bx0 >= mid - 15 and "R" in col_bounds else "F")
        if col_key not in col_bounds:
            return False
        cx1, cw = col_bounds[col_key]
        lx1 = blk.get("last_x1") if blk.get("last_x1") is not None else bx1
        t = _merge_lines(blk["lines"]).rstrip()
        return lx1 < cx1 - 0.22 * cw and t.endswith((".", "!", "?", '."', '.”', ".)", ".]"))

    merged: list[dict] = []
    for b in raw:
        b = dict(b)
        b["_short_last"] = _is_short_last(b)
        if merged and _should_merge(merged[-1], b, W, body_size, line_h):
            a = merged[-1]
            a["lines"] = a["lines"] + b["lines"]
            a["_line_bboxes"] = a.get("_line_bboxes", []) + b.get("_line_bboxes", [])
            a["bbox"] = [min(a["bbox"][0], b["bbox"][0]), a["bbox"][1], max(a["bbox"][2], b["bbox"][2]), b["bbox"][3]]
            a["last_x1"] = b.get("last_x1") if b.get("last_x1") is not None else b["bbox"][2]
            a["_short_last"] = b["_short_last"]
            a["nchars"] += b["nchars"]
            # weighted averages for font hints
            na, nb = len(" ".join(a["lines"])), b["nchars"]
            for k in ("size", "bold", "italic", "mono"):
                if a.get(k) is not None and b.get(k) is not None:
                    a[k] = round((a[k] * na + b[k] * nb) / (na + nb), 2)
        else:
            merged.append(b)
    return merged


def _detect_line_height(raw: list[dict]) -> float:
    hs = [b["bbox"][3] - b["bbox"][1] for b in raw if b.get("bbox") and len(b["lines"]) == 1]
    return statistics.median(hs) if hs else 12.0


SUBHEAD_RE = re.compile(r"^((?:\d+(?:\.\d+)+|[A-Z]\.\d+)\s+[A-Z][^\n]{2,70}?)(?=\s+[A-Z][a-z]|\s+[A-Z]{2,}\b|$)")
NUM_ONLY_RE = re.compile(r"^\d+(?:\.\d+)*\.?$")


def _merge_drop_caps(page: list[dict], body_size: float) -> list[dict]:
    """Attach oversized single-letter drop-caps (e.g. Nature's 'T' + 'he selective...') to the following body block."""
    drop_indices: set[int] = set()
    for idx, dc in enumerate(page):
        lines = dc.get("lines") or []
        t = " ".join(lines).strip()
        if not (len(t) == 1 and t.isupper() and (dc.get("size") or 0) >= 2.0 * body_size and dc.get("bbox")):
            continue
        dx0, dy0, dx1, dy1 = dc["bbox"]
        best = None
        best_dist = 1e9
        for j, b in enumerate(page):
            if j == idx or not b.get("bbox") or b["nchars"] < 40 or not b.get("lines"):
                continue
            bx0, by0, bx1, by1 = b["bbox"]
            first_ln = b["lines"][0].lstrip()
            if not (first_ln[:1].islower() and dy0 - 6 <= by0 <= dy1 + 4 and dx0 - 6 <= bx0 <= dx1 + 18):
                continue
            dist = abs(by0 - dy0) + max(0.0, bx0 - dx1)
            if dist < best_dist:
                best_dist = dist
                best = b
        if best is not None:
            best["lines"] = [t + best["lines"][0].lstrip(), *best["lines"][1:]]
            best["nchars"] = sum(len(x) for x in best["lines"])
            bx0, by0, bx1, by1 = best["bbox"]
            best["bbox"] = [round(min(dx0, bx0), 1), round(min(dy0, by0), 1), round(max(dx1, bx1), 1), round(max(dy1, by1), 1)]
            drop_indices.add(idx)
    return [b for i, b in enumerate(page) if i not in drop_indices]


def _split_structured_abstract(page: list[dict]) -> list[dict]:
    """Split multi-section medical abstract blocks (Background/Methods/Findings/Interpretation/Funding) at inline section labels."""
    out: list[dict] = []
    sub_re = re.compile(r"^(?:Background|Methods|Findings|Interpretation|Funding)\s+[A-Z]")
    for b in page:
        lines = b.get("lines") or []
        if not b.get("bbox") or len(lines) < 2 or not sub_re.match(lines[0].strip()):
            out.append(b)
            continue
        cuts = [i for i in range(1, len(lines)) if sub_re.match(lines[i].strip())]
        if not cuts:
            out.append(b)
            continue
        pts = [0, *cuts, len(lines)]
        bx0, by0, bx1, by1 = b["bbox"]
        total_h = max(1.0, by1 - by0)
        for s_idx, e_idx in zip(pts, pts[1:]):
            chunk = dict(b)
            chunk["lines"] = lines[s_idx:e_idx]
            chunk["nchars"] = sum(len(x) for x in chunk["lines"])
            chunk["bbox"] = [
                round(bx0, 1),
                round(by0 + total_h * s_idx / len(lines), 1),
                round(bx1, 1),
                round(by0 + total_h * e_idx / len(lines), 1),
            ]
            out.append(chunk)
    return out


def _split_leading_subheading(page: list[dict]) -> list[dict]:
    """A merged paragraph starting with a numbered sub-heading ('3.2.3' / 'Applications of Attention …' or
    '3.5 Positional Encoding Since …') is split into a heading block + body block."""
    out = []
    for b in page:
        lines = b.get("lines") or []
        if b.get("bbox") and not (b.get("table_id") or b.get("table_note_id") or b.get("_role_hint")) and len(lines) >= 2 and b["nchars"] > 20:
            l0 = lines[0].strip()
            l1 = lines[1].strip()
            consumed = 1
            if (re.fullmatch(r"(?:\d+(?:\.\d+)*\.?\s+)?[A-Z][A-Z –-]{4,75}", l0)
                    and (re.match(r"^\d", l0) or l0 == "ABSTRACT")
                    and re.match(r"^[A-Z]", l1)):
                head_txt, rest_first = l0, ""
            elif HEADING_KEYWORDS.match(l0) and len(l0) < 60 and not l0.endswith((".", ":", ";")):
                head_txt, rest_first = l0, ""
            elif NUM_ONLY_RE.match(l0) and re.match(r"^[A-Z]", l1):
                l1_is_title = 3 <= len(l1) <= 90 and not l1.endswith((".", ";", ":")) and not re.search(r"[.:;]\s+[a-z]", l1)
                if l1_is_title:
                    # number on its own line: the whole next line is the title (never split inside it)
                    head_txt = (l0 + " " + l1).strip()
                    rest_first = ""
                    consumed = 2
                    # two-line title: following short, unpunctuated, Capitalized line
                    if (len(lines) >= 4 and 4 <= len(lines[2].strip()) <= 50 and not lines[2].strip().endswith("-")
                            and len(re.findall(r"[A-Za-z]+", lines[2])) <= 6
                            and re.match(r"^[A-Z][a-z]", lines[2].strip())
                            and not lines[2].strip().endswith((".", ",", ";", ":"))
                            and not re.search(r"[.:;]\s+[a-z]", lines[2])):
                        head_txt = head_txt + " " + lines[2].strip()
                        consumed = 3
                else:
                    # number line + body line: try to cut the inline title at the first sentence start
                    joined = l0 + " " + l1
                    m2 = SUBHEAD_RE.match(joined)
                    if m2 and len(m2.group(1)) <= 90 and len(joined) > len(m2.group(1)):
                        head_txt = m2.group(1).strip()
                        rest_first = joined[m2.end():].strip()
                        consumed = 2
                    else:
                        out.append(b)
                        continue
            else:
                m = SUBHEAD_RE.match(l0)
                if not (m and len(m.group(1)) <= 90 and len(l0) > len(m.group(1))):
                    out.append(b)
                    continue
                head_txt = m.group(1).strip()
                rest_first = l0[m.end():].strip()
            head = dict(b)
            head["lines"] = [head_txt]
            head["nchars"] = len(head_txt)
            head["bbox"] = [round(b["bbox"][0], 1), round(b["bbox"][1], 1), round(b["bbox"][2], 1),
                            round(b["bbox"][1] + (b["bbox"][3] - b["bbox"][1]) * consumed / max(1, len(lines)), 1)]
            head["bold"] = 1.0
            body = dict(b)
            body["lines"] = ([rest_first] if rest_first else []) + lines[consumed:]
            body["nchars"] = sum(len(x) for x in body["lines"])
            body["bbox"] = [round(b["bbox"][0], 1), head["bbox"][3], round(b["bbox"][2], 1), round(b["bbox"][3], 1)]
            out.append(head)
            if body["nchars"] > 0:
                out.append(body)
            continue
        out.append(b)
    return _split_structured_abstract(out)


# ---------------------------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------------------------
HEADING_KEYWORDS = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:Abstract|Introduction|Related Work|Background|Methods?|Materials and Methods|"
    r"Methodology|Experiments?|Experimental Setup|Results(?: and Discussion)?|Discussion|Conclusions?|"
    r"Acknowledg(e)?ments?|References|Bibliography|Supplementary(?: Material| Information)?|Appendix|"
    r"Limitations|Data Availability|Author Contributions?|Conflict of Interest|Declaration|Funding|"
    r"Additional Information|Competing Interests?|"
    r"Theoretical Background|Model|Architecture|Training|Inference|Evaluation|Ablation Stud(?:y|ies)|"
    r"Analysis|Implementation Details?|Future Work|Keywords)\b\.?\s*$", re.I)
AUTHOR_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\b(?:University|Institute|Research|Laborator|Department|Dept\.|College|School of|Inc\.|Corp\.|GmbH|Academy|Centre|Center)\b")
SECTION_REF_ROLES = ("title", "heading")
NAME_LINE_RE = re.compile(r"^(?:[A-Z][\w.'’\-]+(?:\s+[A-Z][\w.'’\-]+){1,3}(?:\s*[∗†‡§¶\d]{1,3})?\s*,?\s*){2,}$")
_FUNC_WORDS = set("""the a an of in on at to for from with without by as is are was were be been being this that these those
it its and or but we our their there which who whom what when where why how not no can could may might must shall should
will would has have had do does did using used use based via per also both each into onto over under between among within
during after before while until since about against more most less least very much many few some any all other another""".split())


def _page_geometry(raw: list[dict]) -> tuple[float, float]:
    W = next((b["width"] for b in raw if b.get("width")), 612.0)
    H = next((b["height"] for b in raw if b.get("height")), 792.0)
    return W, H


def _three_column_starts(raw, width):
    candidates = [b["bbox"] for b in raw if b.get("bbox") and b["nchars"] >= 120
                  and len(b["lines"]) >= 4 and .21 * width <= b["bbox"][2] - b["bbox"][0] <= .34 * width
                  and not b.get("table_id") and not CAPTION_RE.match(_merge_lines(b["lines"]))]
    starts = []
    for box in sorted(candidates, key=lambda b: b[0]):
        if not starts or box[0] - starts[-1][0][0] > 14:
            starts.append([])
        starts[-1].append(box)
    for left, middle, right in zip(starts, starts[1:], starts[2:]):
        xs = [min(box[0] for box in group) for group in (left, middle, right)]
        if (all(.24 * width <= b - a <= .35 * width for a, b in zip(xs, xs[1:]))
                and any(min(a[3], b[3], c[3]) - max(a[1], b[1], c[1]) > 20
                        for a in left for b in middle for c in right)):
            return xs
    return []


def _mark_figure_regions(doc_pages: list[dict], body_size: float) -> None:
    """Mark small/numeric/rotated plot labels and diagram tokens above Figure captions as figure_text."""
    for p in doc_pages:
        W = p.get("width") or 612.0
        blks = p["blocks"]
        for cap in blks:
            if cap["role"] != "caption" or not re.match(r"^\s*Fig(?:ure)?\.?", cap["text"], re.I) or not cap.get("bbox"):
                continue
            cx, cy, cx1, cy1 = cap["bbox"]
            c_mid = 0.5 * (cx + cx1)
            full_width_cap = bool(p.get("two_column")) and (
                (cx < W / 2 - 20 and cx1 > W / 2 + 20) or (cx1 - cx) > 0.55 * W
            )
            narrow_side_cap = (not p.get("two_column")) and ((cx1 - cx) < 0.65 * W)
            cands = []
            for b in blks:
                if b is cap or not b.get("bbox"):
                    continue
                bx0, by0, bx1, by1 = b["bbox"]
                if by1 > cy + 4 or cy - by1 > 580:
                    continue
                if narrow_side_cap and not (bx1 > cx - 4 and bx0 < cx1 + 4):
                    continue
                if p.get("two_column") and not full_width_cap:
                    b_span = (bx0 < W / 2 - 20 and bx1 > W / 2 + 20)
                    if not b_span and (0.5 * (bx0 + bx1) < W / 2) != (c_mid < W / 2):
                        continue
                cands.append(b)
            cands.sort(key=lambda b: -b["bbox"][3])
            stopped_cols: set[str] = set()
            for b in cands:
                bx0, by0, bx1, by1 = b["bbox"]
                if full_width_cap:
                    col = "full" if (bx0 < W / 2 - 20 and bx1 > W / 2 + 20) else ("L" if 0.5 * (bx0 + bx1) < W / 2 else "R")
                else:
                    col = "single"
                if "full" in stopped_cols or col in stopped_cols:
                    continue
                t = b["text"].strip()
                bsize = b.get("size") or body_size
                is_prose_stop = (
                    b["role"] in ("heading", "caption", "table")
                    or (bsize >= 0.93 * body_size and t.endswith((".", "!", "?", ":")) and (b["n_chars"] >= 80 or len(t.split()) >= 8))
                )
                if is_prose_stop:
                    if col == "full":
                        stopped_cols.update(("L", "R", "full"))
                    else:
                        stopped_cols.add(col)
                    continue
                is_plot_label = (
                    bsize < 0.88 * body_size
                    or len(re.sub(r"\W+", "", t)) == 0
                    or (b["n_chars"] <= 40 and (
                        bool(PAGE_NUM_RE.match(t))
                        or bool(re.fullmatch(r"[+\-−.\d\s,]+", t))
                        or (not t.endswith((".", "!", "?")) and len(t.split()) <= 6)
                    ))
                )
                if is_plot_label:
                    b["role"] = "figure_text"
        for b in blks:
            t = b["text"].strip()
            bsize = b.get("size") or body_size
            if b["role"] in ("body", "footnote") and bsize < 0.78 * body_size and b["n_chars"] <= 30 and re.fullmatch(r"[+\-−.\d\s,]+", t):
                b["role"] = "figure_text"


def parse_pdf(pdf: Path, backend: str = "auto", max_pages: int | None = None,
              ocr_dir: Path | None = None) -> dict[str, Any]:
    backend_err: dict[str, str] = {}
    order = ["pymupdf", "pypdf", "pdftotext"] if backend == "auto" else [backend]
    pages_raw = None
    used = None
    for be in order:
        try:
            if be == "pymupdf":
                pages_raw = _parse_pymupdf(pdf, max_pages)
            elif be == "pypdf":
                pages_raw = _parse_pypdf(pdf, max_pages)
            else:
                pages_raw = _parse_pdftotext(pdf, max_pages)
            used = be
            break
        except Exception as e:  # noqa: BLE001
            backend_err[be] = f"{type(e).__name__}: {e}"
    if pages_raw is None:
        raise RuntimeError("No PDF backend available: " + json.dumps(backend_err, ensure_ascii=False))

    ocr_used: list[int] = []
    if ocr_dir and Path(ocr_dir).is_dir():
        # OCR text files P{n}.txt (or page-{n}.txt) override pages that have no/little text layer
        for f in sorted(Path(ocr_dir).glob("*.txt")):
            m = re.search(r"(\d+)", f.stem)
            if not m:
                continue
            pno = int(m.group(1)) - 1
            if 0 <= pno < len(pages_raw):
                text = f.read_text(encoding="utf-8-sig", errors="replace")
                if not text.strip():
                    continue
                cur_chars = sum(b["nchars"] for b in pages_raw[pno])
                if cur_chars >= 200:
                    continue  # page already has a text layer; keep layout-aware parse
                blocks = []
                for para in re.split(r"\n\s*\n", text):
                    lines = [ln for ln in para.splitlines() if ln.strip()]
                    if not lines:
                        continue
                    blocks.append({"page": pno + 1, "bbox": None, "width": None, "height": None, "lines": lines,
                                   "size": None, "bold": None, "italic": None, "mono": None,
                                   "nchars": sum(len(x) for x in lines)})
                if blocks:
                    pages_raw[pno] = blocks
                    ocr_used.append(pno + 1)

    all_blocks = [b for p in pages_raw for b in p]
    scanned_pages = sorted({b["page"] for b in all_blocks if b.pop("_scanned_ocr", False)})
    known_hyphenated = {
        m.lower()
        for b in all_blocks
        for ln in b.get("lines", [])
        for m in re.findall(r"[A-Za-z0-9()]+-[A-Za-z0-9()]+", ln)
    }
    body_size = _estimate_body_size(all_blocks) if used == "pymupdf" else 10.0
    ctx = {"body_size": body_size}

    # merge line-level fragments into paragraphs (PyMuPDF only; pypdf/pdftotext already give paragraphs)
    if used == "pymupdf":
        pages_raw = [_merge_drop_caps(p, body_size) for p in pages_raw]
        pages_raw = [_merge_fragments(p, W, body_size) for p in pages_raw for W, H in [_page_geometry(p)]]
        pages_raw = [_split_leading_subheading(p) for p in pages_raw]
    all_blocks = [b for p in pages_raw for b in p]
    known_hyphenated = {
        m.lower()
        for b in all_blocks
        for ln in b.get("lines", [])
        for m in re.findall(r"[A-Za-z0-9()]+-[A-Za-z0-9()]+", ln)
    }
    body_size = _estimate_body_size(all_blocks) if used == "pymupdf" else 10.0
    ctx = {"body_size": body_size}

    doc_pages = []
    for pno, raw in enumerate(pages_raw):
        W, H = _page_geometry(raw)
        # Column detection: body blocks on a page clustering into 2 x-ranges (or vertically overlapping L/R columns)
        x0s = sorted(b["bbox"][0] for b in raw if b.get("bbox") and b["nchars"] > 100)
        two_col = False
        if x0s:
            mid = (min(x0s) + max(x0s)) / 2
            left = [x for x in x0s if x < mid - 20]
            right = [x for x in x0s if x > mid + 20]
            two_col = bool(left and right and len(left) >= 2 and len(right) >= 2)
        if not two_col:
            l_prose = [b["bbox"] for b in raw if b.get("bbox") and b["nchars"] >= 150 and b["bbox"][2] <= W / 2 + 15]
            r_prose = [b["bbox"] for b in raw if b.get("bbox") and b["nchars"] >= 150 and b["bbox"][0] >= W / 2 - 15]
            two_col = any(min(lb[3], rb[3]) > max(lb[1], rb[1]) for lb in l_prose for rb in r_prose)

        column_starts = _three_column_starts(raw, W)
        two_col = two_col or bool(column_starts)

        def _is_fw_band(b: dict) -> bool:
            bb = b.get("bbox")
            if not bb or not two_col:
                return False
            return (
                bb[0] < W / 2 - 20 and bb[2] > W / 2 + 20
                and (bb[2] - bb[0]) > (0.75 if column_starts else 0.55) * W
                and bb[1] >= 0.08 * H and bb[3] <= 0.93 * H
            )

        fw_bands: list[list[float]] = []
        for y0, y1 in sorted((b["bbox"][1], b["bbox"][3]) for b in raw if _is_fw_band(b)):
            if fw_bands and y0 <= fw_bands[-1][1] + 6:
                fw_bands[-1][1] = max(fw_bands[-1][1], y1)
            else:
                fw_bands.append([y0, y1])

        def key(b):
            bb = b["bbox"] or [0, 0, 0, 0]
            if not two_col:
                return (0, 0, bb[1])
            ymid = 0.5 * (bb[1] + bb[3])
            if _is_fw_band(b):
                fw_idx = next((idx for idx, (fy0, fy1) in enumerate(fw_bands) if fy0 - 1 <= ymid <= fy1 + 1), 0)
                return (fw_idx * 2 + 1, 0, bb[1])
            slot = sum(1 for _, fy1 in fw_bands if fy1 <= ymid + 2) * 2
            if column_starts:
                col = min(range(len(column_starts)), key=lambda i: abs(column_starts[i] - bb[0]))
            else:
                col = 1 if (bb[2] > W / 2 + 15 and bb[0] > W / 2 - 25) else 0
            return (slot, col, bb[1])

        blocks = []
        for b in sorted(raw, key=key):
            text = "\n".join(b["lines"]) if b.get("table_id") else _merge_lines(b["lines"], known_hyphenated)
            if not text:
                continue
            role = b.get("_role_hint") or ("table" if b.get("table_id") else
                                          "footnote" if b.get("table_note_id") else classify(b, ctx))
            if role == "caption" and not TABLE_LABEL_RE.match(text):
                text = re.sub(r"(?<=[.!?])(?=[a-z],\s)", " ", text)
            if role == "footnote" and not b.get("table_note_id"):
                lines = b["lines"]
                starts = [(i, m) for i, line in enumerate(lines) if (m := FOOTNOTE_START_RE.match(line))]
                if starts and starts[0][0] == 0:
                    line_boxes = b.get("_line_bboxes", [])
                    for (i, marker), j in zip(starts, [start for start, _ in starts[1:]] + [len(lines)]):
                        number = marker[1] or marker[2]
                        contents = [lines[i][marker.end():], *lines[i + 1:j]]
                        note = f"{number} " + _merge_lines(contents, known_hyphenated)
                        box = b["bbox"]
                        if len(line_boxes) == len(lines):
                            coords = line_boxes[i:j]
                            box = [round(min(c[0] for c in coords), 1), round(min(c[1] for c in coords), 1),
                                   round(max(c[2] for c in coords), 1), round(max(c[3] for c in coords), 1)]
                        blocks.append({
                            "id": f"P{b['page']:02d}B{len(blocks)+1:02d}", "page": b["page"], "bbox": box,
                            "n_chars": len(note), "size": b.get("size"), "role": "footnote", "text": note,
                            "flags": {"footnote_number": number},
                        })
                    continue
            bid = f"P{b['page']:02d}B{len(blocks)+1:02d}"
            blocks.append({
                "id": bid,
                "page": b["page"],
                "bbox": b["bbox"],
                "n_chars": b["nchars"],
                "size": b.get("size"),
                "bold": b.get("bold"),
                "italic": b.get("italic"),
                "mono": b.get("mono"),
                "role": role,
                "text": text,
                "flags": {
                    "math": bool(RELATION_RE.search(text) or MATH_SYM_RE.search(text) or SUBSCRIPT_RE.search(text)),
                    "citations": len(CITE_RE.findall(text)),
                    "digits": len(_digits(text)),
                    "caption_label": bool(CAPTION_RE.match(text)),
                    **({"table_id": b["table_note_id"]} if b.get("table_note_id") else {}),
                    **({"table_id": b["table_id"], "table_rows": b["table_rows"]} if b.get("table_rows") else {}),
                    **({"source_boxes": b["_source_boxes"]} if b.get("_source_boxes") else {}),
                    **({"source_review_required": True, "source_formula_annotation": b["_formula_issue"]}
                       if b.get("_formula_issue") else {}),
                },
                **({"_tabular_lines": b["_tabular_lines"]} if b.get("_tabular_lines") else {}),
            })
        structured = []
        for block in blocks:
            text = block["text"]
            # Split numbered subsection labels from their first body sentence.
            match = re.match(r"^(\d+(?:\.\d+)+)\.?\s+(.{3,100}?)\s+(?=(?:We|The|Our|Each|In|To|A)\s)", text)
            if match and block["role"] in ("body", "list"):
                head = dict(block, id=block["id"] + "H", text=match[0].strip(), role="heading",
                            n_chars=len(match[0].strip()))
                body = dict(block, text=text[match.end():], n_chars=len(text[match.end():]))
                structured.extend([head, body])
                continue
            if re.fullmatch(r"\d+(?:\.\d+)*\.?\s+[A-Z][^.!?]{3,100}", text) and len(text.split()) <= 13:
                block["role"] = "heading"
            if block["role"] == "heading" and re.search(r"(?:=|≤|≥)", text) and re.search(r"[_^]|[₀-₉]", text):
                block["role"] = "equation"
            structured.append(block)
        blocks = structured
        doc_pages.append({"page": pno + 1, "width": W, "height": H,
                          "two_column": two_col, "blocks": blocks,
                          **({"column_starts": column_starts} if column_starts else {})})

    # ---- Title: largest-size short block on page 1 above the first body text
    first = doc_pages[0]["blocks"] if doc_pages else []
    title = next((b for b in first if b["role"] == "title"), None)
    title_verified = title is not None
    short_title = (first[0] if len(first) > 1 and 3 <= first[0]["n_chars"] < 15
                   and (first[0].get("bold") or 0) >= 0.75 and len(first[0]["text"].split()) >= 2
                   and first[1].get("size") and (first[0].get("size") or 0) >= 1.2 * first[1]["size"]
                   and (first[1].get("bold") or 0) < 0.5 else None)
    cands = [b for b in first if (b is short_title or (b.get("size") and b["size"] >= 1.2 * body_size
                  and 15 <= b["n_chars"] <= 300))
             and b["role"] not in ("pageheader", "pagefooter")]
    if title is None and cands:
        title = max(cands, key=lambda b: (b["size"], -b["bbox"][1]))
        title["role"] = "title"
    elif title is None and first:
        # no font geometry (pypdf/pdftotext): title = first short block before the first heading that is not a banner
        for b in first[:6]:
            t = b["text"].strip()
            if (b["role"] in ("pageheader", "pagefooter") or HEADER_FOOT_RE.search(t) or b["n_chars"] > 300
                    or AUTHOR_RE.search(t) or "\n" in t):
                continue
            if 15 <= b["n_chars"] <= 300:
                b["role"] = "title"
                title = b
                break
        if title is None:
            for b in first[:3]:
                if b["n_chars"] > 20 and b["role"] not in ("pageheader", "pagefooter"):
                    b["role"] = "title"
                    title = b
                    break

    # ---- Title continuation line(s): same size, directly below, short, no terminal period (multi-line titles)
    if not title_verified and title is not None and title.get("size"):
        for b in first:
            if b is title or b["role"] in ("pageheader", "pagefooter"):
                continue
            if (b.get("size") and abs(b["size"] - title["size"]) < 0.6
                    and 0 <= b["bbox"][1] - title["bbox"][3] < 1.6 * title["size"]
                    and b["n_chars"] < 200 and not b["text"].rstrip().endswith((".", "?", "!"))):
                title["text"] = title["text"].rstrip().rstrip(",") + " " + b["text"].strip()
                title["n_chars"] = len(title["text"])
                title["bbox"] = [min(title["bbox"][0], b["bbox"][0]), title["bbox"][1],
                                 max(title["bbox"][2], b["bbox"][2]), b["bbox"][3]]
                b["role"] = "boilerplate"  # merged away
                break  # at most one continuation line (covers 2-line titles; 3-line titles rare)

    # ---- Authors / affiliations on page 1: blocks between title and first heading/abstract that look like names
    if first:
        seen_title = False
        for b in first:
            if b is title:
                seen_title = True
                continue
            if not seen_title or b["role"] in ("pageheader", "pagefooter", "title", "boilerplate"):
                continue
            t = b["text"].strip()
            if HEADING_KEYWORDS.match(t) or NUMBERED_HEADING_RE.match(t):
                if HEADING_KEYWORDS.match(t):
                    b["role"] = "heading"
                break
            t1 = re.sub(r"\s+", " ", t)
            FUNC_RATIO = 0.35
            words = re.findall(r"[A-Za-z]+", t)
            func = sum(1 for w in words if w.lower() in _FUNC_WORDS)
            single_name = bool(re.match(r"^[A-Z][\w.'’\-]+(?:\s+[A-Z]\.?)?(?:\s+[A-Z][\w.'’\-]+){1,2}(?:\s*[∗†‡§¶\d,]{1,4})?$", t1))
            looks_author = (
                (AUTHOR_RE.search(t) and not t.endswith((".", "?", "!")))       # emails / institutions
                or (bool(NAME_LINE_RE.match(t1)) and len(t1) <= 120
                    and not re.search(r"\b(?:Is|Are|Was|The|Of|And|For|To|In|On|With|By|A|An)\b", t1))  # "Jacob Devlin Ming-Wei Chang ..."
                or (single_name and len(t1) <= 60 and not re.search(r"\b(?:Is|Are|Was|The|Of|And|For|To|In|On|With|By|A|An)\b", t1))
                or (b.get("bbox") and title.get("bbox") and b["bbox"][1] < title["bbox"][3] + 0.22 * (doc_pages[0].get("height") or 792) and not t.endswith((".", "?", "!", ":"))
                    and b["n_chars"] < 300 and words and func / len(words) <= FUNC_RATIO
                    and sum(1 for w in re.findall(r"\b[A-Z][\w.'’\-]+", t)) >= 2)
            )
            if looks_author:
                b["role"] = "author"
                continue
            if b["role"] == "heading" or b["n_chars"] > 400:
                break

    # ---- Headings by keyword (e.g. "3.2 Applications") on all pages; mark "Abstract" paragraph
    for p in doc_pages:
        for b in p["blocks"]:
            if b["role"] in ("pageheader", "pagefooter", "caption", "reference", "equation", "table"):
                continue
            t = b["text"].strip()
            if HEADING_KEYWORDS.match(t) and b["n_chars"] < 60:
                b["role"] = "heading"
            elif t.startswith("Abstract") and b["n_chars"] > 60 and b["page"] == 1:
                b["role"] = "abstract"

    # Some first pages place an unlabelled summary next to publication
    # metadata, above the first full-width band of two-column article text.
    if title and title.get("bbox") and not any(
            b["role"] == "abstract" or b["text"].casefold().strip() == "abstract" for b in first):
        left, _, _, title_bottom = title["bbox"]
        meta = [b["bbox"] for b in first if b["role"] == "pageheader" and b.get("bbox")
                and re.search(r"(?:doi\.org|^Published\s+online|^Received:)", b["text"], re.I)]
        for b in first:
            if b["role"] != "body" or not b.get("bbox") or b["n_chars"] < 200 or (b.get("size") or 0) < 1.08 * body_size:
                continue
            x0, y0, _, y1 = b["bbox"]
            if x0 > left + 90 and y0 > title_bottom and any(m[2] < x0 and title_bottom < m[1] <= y1 for m in meta):
                if any(p["role"] == "body" and p.get("bbox") and p["n_chars"] >= 200
                       and abs(p["bbox"][0] - left) <= 15 and 4 <= p["bbox"][1] - y1 <= 70 for p in first):
                    b["role"] = "abstract"
                    break

    # ---- Reclassify small-font section body paragraphs (e.g. Nature Methods) mistakenly flagged as footnote
    for p in doc_pages:
        W = p.get("width") or 612.0
        last_body: dict[str, dict] = {}
        for b in p["blocks"]:
            if not b.get("bbox"):
                continue
            bx0, by0, bx1, by1 = b["bbox"]
            col = "F" if not p.get("two_column") else ("L" if 0.5 * (bx0 + bx1) < W / 2 else "R")
            if b["role"] == "body":
                last_body[col] = b
            elif b["role"] == "footnote" and col in last_body:
                pb = last_body[col]
                if (abs((b.get("size") or body_size) - (pb.get("size") or body_size)) <= 0.4
                        and by0 - pb["bbox"][3] <= 3.0 * body_size
                        and not re.match(r"^(?:[*†‡§¶∗]|\d+\s+[A-Z]|\[?\d+\]?|[a-f]\s+[A-Z])", b["text"].strip())):
                    b["role"] = "body"
                    last_body[col] = b

    # ---- Figure-internal plot ticks & axis labels
    _mark_figure_regions(doc_pages, body_size)

    # ---- Table grids: rows of ≥3 short blocks side by side (same y-band, different x) on ≥3 rows → role "table"
    for p in doc_pages:
        table_captions = []
        for b in p["blocks"]:
            match = TABLE_LABEL_RE.match(b["text"])
            if match and b["role"] == "caption":
                b["flags"]["table_id"] = match.group(1).upper()
                if b["bbox"]:
                    table_captions.append(b)
        shorts = [b for b in p["blocks"] if b["role"] in ("body", "list") and 0 < b["n_chars"] <= 60 and b["bbox"]]
        if table_captions and len(shorts) >= 9:
            rows: dict[int, list] = {}
            for b in shorts:
                rows.setdefault(round(b["bbox"][1] / 6), []).append(b)   # 6pt y-bands
            grid_rows = [r for r in rows.values() if len({round(b["bbox"][0] / 15) for b in r}) >= 3
                         and max(b["n_chars"] for b in r) <= 40]
            if len(grid_rows) >= 3:
                cell_ids = {b["id"] for r in grid_rows for b in r}
                for b in shorts:
                    if b["id"] in cell_ids:
                        b["role"] = "table"
                        b["flags"]["table_cell"] = True
                        x, y, x1, y1 = b["bbox"]
                        nearby = []
                        for caption in table_captions:
                            cx, cy, cx1, cy1 = caption["bbox"]
                            distance = max(cy - y1, y - cy1, 0)
                            if distance <= 150:
                                if not p["two_column"] or (x + x1 < p["width"]) == (cx + cx1 < p["width"]):
                                    nearby.append((distance, caption["flags"]["table_id"]))
                        nearby.sort()
                        if nearby and (len(nearby) == 1 or nearby[1][0] - nearby[0][0] > 15):
                            b["flags"]["table_id"] = nearby[0][1]
        # Fallback for unruled tables (e.g., narrow/centered table blocks immediately below Table N caption)
        existing_table_ids = {b["flags"].get("table_id") for b in p["blocks"] if b["role"] == "table" and b["flags"].get("table_id")}
        for caption in table_captions:
            tid = caption["flags"]["table_id"]
            if tid in existing_table_ids:
                continue
            cx, cy, cx1, cy1 = caption["bbox"]
            candidates = []
            for b in p["blocks"]:
                if b is caption or not b.get("bbox") or b["role"] in ("pageheader", "pagefooter", "caption", "table", "figure_text"):
                    continue
                bx0, by0, bx1, by1 = b["bbox"]
                if by0 < cy1 - 4 or by0 - cy1 > 260:
                    continue
                if p["two_column"] and (bx0 + bx1 < p["width"]) != (cx + cx1 < p["width"]):
                    continue
                t = b["text"].strip()
                if b["role"] == "heading" and (HEADING_KEYWORDS.match(t) or NUMBERED_HEADING_RE.match(t) or (b.get("size") or 10) > body_size * 1.03):
                    break
                if not candidates:
                    if by0 - cy1 <= 28 and (b["role"] == "heading" or bx0 > 125 or bx1 < p["width"] - 125):
                        candidates.append(b)
                    else:
                        break
                else:
                    prev_y1 = candidates[-1]["bbox"][3]
                    if by0 - prev_y1 <= 45 and (bx0 > 125 or bx1 < p["width"] - 125 or not t.endswith((".", "!", "?"))):
                        candidates.append(b)
                    else:
                        break
            if candidates and (len(candidates) >= 2 or (candidates[0]["n_chars"] >= 40 and candidates[0]["flags"].get("digits", 0) >= 4)):
                for b in candidates:
                    b["role"] = "table"
                    b["flags"]["table_id"] = tid
                    tab_lines = b.pop("_tabular_lines", None)
                    if tab_lines and any("\t" in ln for ln in tab_lines):
                        b["text"] = "\n".join(tab_lines)
                        b["n_chars"] = len(b["text"])
                        b["flags"]["table_rows"] = len(tab_lines)
                existing_table_ids.add(tid)
        for b in p["blocks"]:
            b.pop("_tabular_lines", None)
        tbl_blocks = [b for b in p["blocks"] if b["role"] == "table" and b.get("bbox")]
        if tbl_blocks:
            for b in p["blocks"]:
                if b["role"] != "body" or not b.get("bbox") or (b.get("size") or body_size) > 0.85 * body_size:
                    continue
                bx0, by0, bx1, by1 = b["bbox"]
                bw = max(1.0, bx1 - bx0)
                for tb in tbl_blocks:
                    tx0, ty0, tx1, ty1 = tb["bbox"]
                    tw = max(1.0, tx1 - tx0)
                    if 0 <= by0 - ty1 <= 18 and (min(bx1, tx1) - max(bx0, tx0)) >= 0.5 * min(bw, tw):
                        b["role"] = "footnote"
                        break

    # ---- Reference section: everything after the "References" heading is reference material
    in_refs = False
    for p in doc_pages:
        for b in p["blocks"]:
            if b["role"] == "heading" and re.match(r"^(?:\d+\.?\s+)?References?\s*$", b["text"], re.I):
                in_refs = True
                continue
            if b["role"] == "heading" and in_refs and not re.match(r"^(?:\d+\.?\s+)?References?\s*$", b["text"], re.I):
                in_refs = False  # e.g. "Appendix" after references
            if in_refs and b["role"] not in ("pageheader", "pagefooter", "heading"):
                b["role"] = "reference"

    n_blocks = sum(len(p["blocks"]) for p in doc_pages)
    empty_pages = [p["page"] for p in doc_pages if not p["blocks"]]
    warnings: list[str] = []
    if empty_pages:
        warnings.append(f"text layer missing/empty on pages {empty_pages} (OCR needed)")
    low_text = [p["page"] for p in doc_pages if sum(b["n_chars"] for b in p["blocks"]) < 200 and p["blocks"]]
    if low_text:
        warnings.append(f"very little extractable text on pages {low_text} (scanned/figure-heavy?)")
    if scanned_pages:
        warnings.append(f"scanned PDF with embedded OCR text layer detected on pages {scanned_pages} (verify equations/symbols against page images)")
    if used != "pymupdf":
        warnings.append(f"layout analysis degraded: backend={used} (no font/position info)")
    if ocr_used:
        warnings.append(f"OCR text substituted for pages without text layer: {ocr_used} (no layout/font info on these pages)")
    return {
        "source": str(pdf),
        "backend": used,
        "backend_errors": backend_err,
        "n_pages": len(doc_pages),
        "body_size": body_size,
        "n_blocks": n_blocks,
        "title": title["text"] if title else None,
        "scanned_pages": scanned_pages,
        "empty_pages": empty_pages,
        "ocr_pages": ocr_used,
        "warnings": warnings,
        "pages": doc_pages,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="papertrans.parse", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf")
    ap.add_argument("--out", required=True)
    ap.add_argument("--backend", default="auto", choices=["auto", "pymupdf", "pypdf", "pdftotext"])
    ap.add_argument("--max-pages", type=int, default=None)
    ap.add_argument("--ocr-dir", default=None, help="dir with P{n}.txt OCR text to substitute for text-less pages")
    a = ap.parse_args(argv)
    doc = parse_pdf(Path(a.pdf), a.backend, a.max_pages, Path(a.ocr_dir) if a.ocr_dir else None)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[parse] backend={doc['backend']} pages={doc['n_pages']} blocks={doc['n_blocks']} "
          f"empty_pages={doc['empty_pages'] or 'none'} → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
