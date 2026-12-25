#!/usr/bin/env python3
"""visual_components.py — Pure-stdlib OOXML Publication-Grade Visual Component Engine (v6).

Generates 100% native, editable PowerPoint shapes, cards, KPI strips, process flow
diagrams, white-canvas framed figures, styled academic tables, and takeaway footers
while preserving target template slideMasters / slideLayouts / theme byte-for-byte.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as X
from pathlib import Path
from typing import Any

_FONT_CACHE: tuple[str, str, float] | None = None


def _detect_container_fonts() -> tuple[str, str, float]:
    """Linux-first container font discovery via Fontconfig so LibreOffice never suffers unexpected font-substitution overflow.
    Returns (font_latin, font_ea, width_safety_mult)."""
    global _FONT_CACHE
    if _FONT_CACHE is not None:
        return _FONT_CACHE
    fc = shutil.which("fc-list") or ("/usr/bin/fc-list" if Path("/usr/bin/fc-list").is_file() else None)
    if not fc:
        _FONT_CACHE = ("Carlito", "Noto Sans CJK SC", 1.02)
        return _FONT_CACHE
    try:
        out = subprocess.check_output([fc, ":", "family"], text=True, encoding="utf-8", errors="replace", timeout=5)
        fams = {p.strip().lower(): p.strip() for ln in out.splitlines() for p in ln.split(",") if p.strip()}
    except Exception:
        fams = {}

    latin_order = [
        ("Carlito", 1.00),
        ("Liberation Sans", 1.04),
        ("Noto Sans", 1.05),
        ("DejaVu Sans", 1.12),
    ]
    ea_order = [
        ("Noto Sans CJK SC", 1.02),
        ("Noto Sans SC", 1.02),
        ("Source Han Sans SC", 1.02),
        ("WenQuanYi Zen Hei", 1.06),
        ("WenQuanYi Micro Hei", 1.06),
        ("Droid Sans Fallback", 1.06),
        ("AR PL UMing CN", 1.08),
    ]
    chosen_lat, w_lat = "DejaVu Sans", 1.10
    for name, w in latin_order:
        if name.lower() in fams:
            chosen_lat, w_lat = fams[name.lower()], w
            break
    chosen_ea, w_ea = "", 1.04
    for name, w in ea_order:
        if name.lower() in fams:
            chosen_ea, w_ea = fams[name.lower()], w
            break
    if not chosen_ea:
        fc_m = shutil.which("fc-match") or ("/usr/bin/fc-match" if Path("/usr/bin/fc-match").is_file() else None)
        if fc_m:
            try:
                m_out = subprocess.check_output([fc_m, "-f", "%{family}\n", ":lang=zh:sans-serif"], text=True, encoding="utf-8", errors="replace", timeout=5)
                cand = (m_out.splitlines()[0].split(",")[0].strip() if m_out.strip() else "")
                if cand:
                    chosen_ea, w_ea = cand, 1.06
            except Exception:
                pass
        if not chosen_ea:
            chosen_ea, w_ea = "Noto Sans CJK SC", 1.04
    _FONT_CACHE = (chosen_lat, chosen_ea, max(w_lat, w_ea))
    return _FONT_CACHE

EMU = 12700
NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
}


def _tag(s: str) -> str:
    p, n = s.split(":")
    return "{%s}%s" % (NS[p], n)


def _sub(parent: X.Element, s: str, **kw: Any) -> X.Element:
    return X.SubElement(parent, _tag(s), {k: str(v) for k, v in kw.items() if v is not None})


def _hex_rgb(hx: str, default: tuple[int, int, int] = (27, 54, 93)) -> tuple[int, int, int]:
    h = re.sub(r"[^0-9A-Fa-f]", "", str(hx or ""))
    if len(h) == 6:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    return default


def _rgb_hex(rgb: tuple[int, int, int]) -> str:
    return "%02X%02X%02X" % tuple(max(0, min(255, int(round(c)))) for c in rgb)


def _luminance(hx: str) -> float:
    r, g, b = [c / 255.0 for c in _hex_rgb(hx)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(h1: str, h2: str) -> float:
    l1, l2 = _luminance(h1), _luminance(h2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _blend(h1: str, h2: str, t: float) -> str:
    r1, g1, b1 = _hex_rgb(h1)
    r2, g2, b2 = _hex_rgb(h2)
    return _rgb_hex((r1 + (r2 - r1) * t, g1 + (g2 - g1) * t, b1 + (b2 - b1) * t))


def _extract_master_brand_colors(z: dict[str, bytes]) -> list[str]:
    """Read explicit srgbClr accents from slideMaster1 shapes (e.g. top accent stripes)."""
    found: list[str] = []
    for k, raw in sorted(z.items()):
        if not k.startswith("ppt/slideMasters/slideMaster") or not k.endswith(".xml"):
            continue
        try:
            root = X.fromstring(raw)
        except Exception:
            continue
        sp_tree = root.find(".//p:spTree", NS)
        if sp_tree is None:
            continue
        for sp in sp_tree.findall("p:sp", NS):
            clr = sp.find(".//p:spPr/a:solidFill/a:srgbClr", NS)
            if clr is not None and clr.get("val"):
                v = clr.get("val", "").upper()
                # Skip near-white, near-black, or pure gray divider lines
                r, g, b = _hex_rgb(v)
                sat = max(r, g, b) - min(r, g, b)
                if sat >= 25 and v not in found:
                    found.append(v)
    return found


def derive_palette(theme_ctx: dict[str, Any], z: dict[str, bytes] | None = None) -> dict[str, Any]:
    """Compute a harmonious WCAG-AA palette anchored in the target template's real theme & master."""
    is_dark = bool(theme_ctx.get("is_dark", False))
    bg = str(theme_ctx.get("bg1") or ("0F172A" if is_dark else "F8FAFC")).upper()
    brand_master = _extract_master_brand_colors(z or {})

    raw_a1 = brand_master[0] if len(brand_master) >= 1 else str(theme_ctx.get("accent1") or "").upper()
    raw_a2 = brand_master[1] if len(brand_master) >= 2 else str(theme_ctx.get("accent2") or "").upper()
    raw_a3 = str(theme_ctx.get("accent3") or "").upper()

    if is_dark:
        accent1 = raw_a1 if (len(raw_a1) == 6 and _contrast(raw_a1, bg) >= 4.5) else "38BDF8"
        accent2 = raw_a2 if (len(raw_a2) == 6 and _contrast(raw_a2, bg) >= 4.5 and raw_a2 != accent1) else "2DD4BF"
        accent3 = raw_a3 if (len(raw_a3) == 6 and _contrast(raw_a3, bg) >= 4.5 and raw_a3 not in (accent1, accent2)) else "FBBF24"
        card_bg = _blend(bg, "FFFFFF", 0.08)
        card_bg_alt = _blend(bg, accent1, 0.12)
        card_border = _blend(bg, "FFFFFF", 0.22)
        banner_bg = _blend(bg, accent1, 0.14)
        banner_border = _blend(bg, accent1, 0.40)
        return {
            "is_dark": True,
            "bg": bg,
            "accent1": accent1,
            "accent2": accent2,
            "accent3": accent3,
            "title_fg": "F8FAFC",
            "body_fg": "E2E8F0",
            "muted_fg": "CBD5E1",
            "card_bg": card_bg,
            "card_bg_alt": card_bg_alt,
            "card_border": card_border,
            "banner_bg": banner_bg,
            "banner_border": banner_border,
            "pill_fg": "0F172A",
            "table_head_bg": _blend(bg, accent1, 0.28),
            "table_head_fg": "F8FAFC",
            "table_row_even": card_bg,
            "table_row_odd": _blend(bg, "FFFFFF", 0.04),
            "table_base_bg": _blend(bg, "FFFFFF", 0.14),
            "table_hi_bg": _blend(bg, accent2, 0.24),
            "table_border": card_border,
            "fig_frame_bg": "FFFFFF",
            "fig_frame_border": "475569",
            "font_latin": _detect_container_fonts()[0],
            "font_ea": _detect_container_fonts()[1],
            "font_width_mult": _detect_container_fonts()[2],
        }
    else:
        accent1 = raw_a1 if (len(raw_a1) == 6 and _contrast(raw_a1, "FFFFFF") >= 4.5) else "1B365D"
        accent2 = raw_a2 if (len(raw_a2) == 6 and _contrast(raw_a2, "FFFFFF") >= 4.2 and raw_a2 != accent1) else "0D7377"
        accent3 = raw_a3 if (len(raw_a3) == 6 and _contrast(raw_a3, "FFFFFF") >= 4.2 and raw_a3 not in (accent1, accent2)) else "B45309"
        bg_is_pure_white = _luminance(bg) > 0.96
        card_bg = "F8FAFC" if bg_is_pure_white else "FFFFFF"
        card_bg_alt = _blend("FFFFFF", accent1, 0.05)
        card_border = "CBD5E1"
        banner_bg = _blend("FFFFFF", accent1, 0.08)
        banner_border = _blend("FFFFFF", accent1, 0.25)
        return {
            "is_dark": False,
            "bg": bg,
            "accent1": accent1,
            "accent2": accent2,
            "accent3": accent3,
            "title_fg": "0F172A",
            "body_fg": "1E293B",
            "muted_fg": "334155",
            "card_bg": card_bg,
            "card_bg_alt": card_bg_alt,
            "card_border": card_border,
            "banner_bg": banner_bg,
            "banner_border": banner_border,
            "pill_fg": "FFFFFF",
            "table_head_bg": accent1,
            "table_head_fg": "FFFFFF",
            "table_row_even": "FFFFFF",
            "table_row_odd": "F1F5F9",
            "table_base_bg": "DBEAFE",
            "table_hi_bg": "FEF3C7",
            "table_border": "CBD5E1",
            "fig_frame_bg": "FFFFFF",
            "fig_frame_border": "CBD5E1",
            "font_latin": _detect_container_fonts()[0],
            "font_ea": _detect_container_fonts()[1],
            "font_width_mult": _detect_container_fonts()[2],
        }


def _has_cjk(lines: list[str] | str) -> bool:
    if isinstance(lines, str):
        return any(ord(ch) > 0x2E7F for ch in lines)
    return any(ord(ch) > 0x2E7F for s in lines for ch in str(s or ""))


def _vis_units(text: str) -> float:
    mult = _detect_container_fonts()[2]
    u = 0.0
    for ch in str(text or ""):
        if ord(ch) > 0x2E7F:
            u += 1.14 * mult
        elif ch.isupper():
            u += 0.68 * mult
        else:
            u += 0.56 * mult
    return u


def _est_wrapped_lines(lines: list[str], box_w: float, pt: float, pad_x: float = 12.0, bullet_extra: float = 0.0) -> int:
    usable_w = max(24.0, box_w - pad_x)
    cpl = max(4.0, usable_w / max(1.0, pt * 1.0))
    total = 0
    for ln in lines:
        s = str(ln or "").strip()
        if not s:
            total += 1
        else:
            total += max(1, math.ceil((_vis_units(s) + bullet_extra) / cpl))
    return max(1, total)


def fit_pt(lines: list[str], box_w: float, box_h: float, start_pt: float, min_pt: float, line_mult: float = 1.38, pad_x: float = 12.0, pad_y: float = 10.0, bullet_extra: float = 0.0) -> float:
    usable_h = max(10.0, box_h - pad_y)
    pt = float(start_pt)
    while pt > float(min_pt):
        n = _est_wrapped_lines(lines, box_w, pt, pad_x=pad_x, bullet_extra=bullet_extra)
        need = n * pt * line_mult + max(0, len(lines) - 1) * (pt * 0.34)
        if need <= usable_h:
            return round(pt, 1)
        pt = round(pt - 0.5, 1)
    return float(min_pt)


def _next_id(sp_tree: X.Element) -> int:
    used = {
        int(e.get("id", "0"))
        for e in sp_tree.iter()
        if e.tag.endswith("}cNvPr") and str(e.get("id", "")).isdigit()
    }
    n = max(max(used, default=9) + 1, 10)
    while n in used:
        n += 1
    return n


def _apply_xfrm(spPr: X.Element, box: list[float]) -> None:
    xf = _sub(spPr, "a:xfrm")
    _sub(xf, "a:off", x=round(box[0] * EMU), y=round(box[1] * EMU))
    _sub(xf, "a:ext", cx=max(EMU, round(box[2] * EMU)), cy=max(EMU, round(box[3] * EMU)))


def add_rect(
    sp_tree: X.Element,
    box: list[float],
    fill_hex: str | None,
    border_hex: str | None = None,
    border_pt: float = 0.75,
    prst: str = "rect",
    radius: int | None = None,
    name: str = "Shape",
) -> X.Element:
    sp = _sub(sp_tree, "p:sp")
    nv = _sub(sp, "p:nvSpPr")
    _sub(nv, "p:cNvPr", id=_next_id(sp_tree), name=name)
    _sub(nv, "p:cNvSpPr")
    _sub(nv, "p:nvPr")
    spPr = _sub(sp, "p:spPr")
    _apply_xfrm(spPr, box)
    geom = _sub(spPr, "a:prstGeom", prst=prst)
    avl = _sub(geom, "a:avLst")
    if prst == "roundRect" and radius is not None:
        _sub(avl, "a:gd", name="adj", fmla=f"val {int(radius)}")
    if fill_hex:
        sf = _sub(spPr, "a:solidFill")
        _sub(sf, "a:srgbClr", val=fill_hex.upper())
    else:
        _sub(spPr, "a:noFill")
    ln = _sub(spPr, "a:ln", w=round(border_pt * EMU) if border_hex else None)
    if border_hex:
        sf2 = _sub(ln, "a:solidFill")
        _sub(sf2, "a:srgbClr", val=border_hex.upper())
    else:
        _sub(ln, "a:noFill")
    return sp


_SUP_CHARS = str.maketrans("0123456789+-n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ⁿ")


def normalize_sci_text(text: str) -> str:
    """Normalize plain-text scientific unit exponents (e.g. cm^-2, s^-1, 10^-9) into clean Unicode superscripts without altering domain terms or formulas."""
    s = str(text or "")
    _unit_pat = (
        r"(?<![A-Za-z0-9])"
        r"(min|ms|cm|mm|nm|μm|µm|um|km|kg|mg|μg|µg|ug|mmol|μmol|µmol|mol|mL|μL|µL|day|hr|yr|atoms|atom|meV|eV|kJ|mA|mV|GHz|MHz|kHz|Hz|m|s|L|g|h|d|K|J|A|V|10)"
    )
    s = re.sub(_unit_pat + r"\^(-?\d+)", lambda m: m.group(1) + m.group(2).translate(_SUP_CHARS), s)
    s = re.sub(_unit_pat + r"\u2212(\d+)", lambda m: m.group(1) + "⁻" + m.group(2).translate(_SUP_CHARS), s)
    return s


def _has_orphan_last_line(text: str, box_w: float, pt: float, pad_x: float = 8.0, bold: bool = True) -> bool:
    """Detect awkward 1-4 character CJK orphan trailing wrap on titles/subtitles (calibrated to Linux Noto Sans CJK SC + Carlito)."""
    usable_w = max(24.0, box_w - pad_x)
    eff_w = _vis_units(text) * pt * (0.98 if bold else 0.93)
    if eff_w <= usable_w * 0.94:
        return False
    if eff_w <= usable_w * 1.24:
        return True
    rem_ratio = (eff_w % usable_w) / usable_w
    return 0.01 < rem_ratio <= 0.22


def fit_pt_no_orphan(lines: list[str], box_w: float, box_h: float, start_pt: float, min_pt: float, line_mult: float = 1.25, pad_x: float = 8.0, pad_y: float = 4.0, max_step_down: float = 3.5) -> float:
    pt = fit_pt(lines, box_w, box_h, start_pt, min_pt, line_mult=line_mult, pad_x=pad_x, pad_y=pad_y)
    # Slightly tighten font size if a single-line title/subtitle wraps 1-2 orphan chars
    if len(lines) == 1:
        test_pt = pt
        floor_orphan = max(min_pt, pt - max_step_down)
        while test_pt >= floor_orphan and _has_orphan_last_line(lines[0], box_w, test_pt, pad_x=pad_x):
            test_pt = round(test_pt - 0.5, 1)
        if not _has_orphan_last_line(lines[0], box_w, test_pt, pad_x=pad_x):
            pt = test_pt
    return pt


def compact_source_badge(sources: list[str], primary_sources: list[str] | None = None, max_chars: int = 74) -> str:
    """Prioritize primary figure/table evidence, merge same-file page numbers cleanly, and keep ZERO '...' truncation."""
    _DOC_PREFIX_RE = re.compile(
        r"^([A-Za-z0-9_.\-\u4e00-\u9fff]+\.(?:pdf|docx|xml|csv|tsv|pptx))\b[\s,:/·\-–]*",
        re.IGNORECASE,
    )
    _ANCHOR_RE = re.compile(
        r"(?:SI\s*(?:Table|Tab\.?|Figs?\.?)\s*[A-Za-z]?\d+[A-Za-z0-9\-–]*|"
        r"Author\s+Correction|"
        r"Extended\s+Data\s+(?:Figs?\.?|Tables?)\s*\d+[A-Za-z0-9\-–]*|"
        r"Supplementary\s+(?:Figs?\.?|Tables?)\s*[A-Za-z]?\d+[A-Za-z0-9\-–]*|"
        r"Figs?\.?\s*[A-Za-z]?\d+[A-Za-z0-9\-–]*|"
        r"Tables?\s*[A-Za-z]?\d+[A-Za-z0-9\-–]*|"
        r"Eqs?\.?\s*\(?\d+(?:\s*[-–]\s*\d+)?\)?|"
        r"(?:扩展(?:数据)?|补充)?[图表]\s*[A-Za-z]?\d+)",
        re.IGNORECASE,
    )
    _PAGE_RE = re.compile(r"pp?\.?\s*(\d+(?:\s*[-–]\s*\d+)?)", re.IGNORECASE)
    _GENERIC_MAIN_RE = re.compile(r"^(?:paper(?:_main)?|main(?:_paper)?|manuscript|source|article)\.pdf$", re.IGNORECASE)

    ordered_raw: list[tuple[str, bool]] = []
    seen_raw: set[str] = set()
    for p_src in (primary_sources or []):
        for seg in re.split(r"\s*[;；]\s*", str(p_src or "")):
            ps = re.sub(r"\s+", " ", seg).strip()
            if ps and ps.lower() not in seen_raw:
                seen_raw.add(ps.lower())
                ordered_raw.append((ps, True))
    for raw in (sources or []):
        for seg in re.split(r"\s*[;；]\s*", str(raw or "")):
            rs = re.sub(r"\s+", " ", seg).strip()
            if rs and rs.lower() not in seen_raw:
                seen_raw.add(rs.lower())
                ordered_raw.append((rs, bool(_ANCHOR_RE.search(rs))))

    if not ordered_raw:
        return ""

    doc_order: list[str] = []
    doc_display: dict[str, str] = {}
    doc_anchors: dict[str, list[str]] = {}
    doc_anchor_pages: dict[str, set[str]] = {}
    doc_bare_pages: dict[str, list[str]] = {}
    doc_misc: dict[str, list[str]] = {}

    for s, is_prim in ordered_raw:
        m_doc = _DOC_PREFIX_RE.match(s)
        doc_orig = m_doc.group(1) if m_doc else ""
        doc_k = doc_orig.lower()
        rest = s[m_doc.end():].strip() if m_doc else s
        rest_norm = re.sub(r"(pp?\.?\s*\d+\s*[-–])\s*pp?\.?\s*(\d+)", r"\1\2", rest, flags=re.IGNORECASE)
        if doc_k not in doc_display:
            doc_order.append(doc_k)
            doc_display[doc_k] = doc_orig
            doc_anchors[doc_k] = []
            doc_anchor_pages[doc_k] = set()
            doc_bare_pages[doc_k] = []
            doc_misc[doc_k] = []

        anchors = [re.sub(r"\s+", " ", a).strip() for a in _ANCHOR_RE.findall(rest_norm)]
        pages = list(dict.fromkeys(re.sub(r"\s+", "", pg) for pg in _PAGE_RE.findall(rest_norm)))
        is_si_doc = bool(re.search(r"\b(?:SI|Supporting|Supplement|补充材料)\b", s, flags=re.IGNORECASE))

        if anchors:
            for pg in pages:
                doc_anchor_pages[doc_k].add(pg)
            pg_part = (f"pp.{pages[0]}" if ("-" in pages[0] or "–" in pages[0]) else f"p.{pages[0]}") if len(pages) == 1 else (
                "pp." + ", ".join(pages) if pages else ""
            )
            anc_dedup = list(dict.fromkeys(anchors))
            loc = (" ".join([pg_part, *anc_dedup])).strip() if pg_part else " ".join(anc_dedup)
            if is_si_doc and not doc_orig and not re.search(r"\b(?:SI|Supp)\b", loc, re.I):
                loc = "SI " + loc
            if loc and loc not in doc_anchors[doc_k]:
                if is_prim:
                    doc_anchors[doc_k].append(loc)
                else:
                    doc_anchors[doc_k].append(loc)
        elif pages:
            for pg in pages:
                if pg not in doc_bare_pages[doc_k]:
                    doc_bare_pages[doc_k].append(pg)
        else:
            misc_tok = rest or doc_orig
            if misc_tok and misc_tok not in doc_misc[doc_k]:
                doc_misc[doc_k].append(misc_tok)

    # Merge bare pages into the single named document if some entries omitted the repeated filename (e.g. "Fig. 1 p.2" + "paper.pdf p.4")
    non_empty_docs = [dk for dk in doc_order if dk]
    if len(non_empty_docs) == 1 and "" in doc_display:
        sole_dk = non_empty_docs[0]
        for a in doc_anchors[""]:
            if a not in doc_anchors[sole_dk]:
                doc_anchors[sole_dk].insert(0, a)
        doc_anchor_pages[sole_dk].update(doc_anchor_pages[""])
        for bp in doc_bare_pages[""]:
            if bp not in doc_bare_pages[sole_dk]:
                doc_bare_pages[sole_dk].append(bp)
        for mc in doc_misc[""]:
            if mc not in doc_misc[sole_dk]:
                doc_misc[sole_dk].append(mc)
        doc_order = [sole_dk]

    omit_single_generic_doc = (
        len(doc_order) == 1
        and bool(doc_order[0])
        and bool(_GENERIC_MAIN_RE.match(doc_display[doc_order[0]]))
    )

    def _abbr_loc(s_loc: str) -> str:
        s_loc = re.sub(r"\bSupplementary\s+Figs?\.?(?!\w)", "Supp. Fig.", s_loc, flags=re.IGNORECASE)
        s_loc = re.sub(r"\bSupplementary\s+Tables?(?!\w)", "Supp. Table", s_loc, flags=re.IGNORECASE)
        s_loc = re.sub(r"\bExtended\s+Data\s+Figs?\.?(?!\w)", "ED Fig.", s_loc, flags=re.IGNORECASE)
        s_loc = re.sub(r"\bExtended\s+Data\s+Tables?(?!\w)", "ED Table", s_loc, flags=re.IGNORECASE)
        return s_loc

    def _dedup_anchors(alist: list[str]) -> list[str]:
        out_a: list[str] = []
        seen_k: set[str] = set()
        for a in alist:
            ak = re.sub(r"\s+", " ", a.strip()).lower()
            if ak and ak not in seen_k:
                seen_k.add(ak)
                out_a.append(a)
        return out_a

    def _build_groups(include_bare_pages: bool, abbreviate: bool = False, max_anchors_per_doc: int | None = None) -> list[str]:
        groups: list[str] = []
        for dk in doc_order:
            d_lbl = "" if (not dk or omit_single_generic_doc) else doc_display[dk]
            raw_ancs = _dedup_anchors(doc_anchors[dk])
            if abbreviate:
                raw_ancs = _dedup_anchors([_abbr_loc(a) for a in raw_ancs])
            if max_anchors_per_doc is not None and len(raw_ancs) > max_anchors_per_doc:
                raw_ancs = raw_ancs[:max_anchors_per_doc]
            segs: list[str] = list(raw_ancs)
            if include_bare_pages:
                rem_pages = [pg for pg in doc_bare_pages[dk] if pg not in doc_anchor_pages[dk]]
                if rem_pages:
                    if len(rem_pages) == 1 and "-" not in rem_pages[0] and "–" not in rem_pages[0]:
                        segs.append(f"p.{rem_pages[0]}")
                    else:
                        segs.append("pp." + ", ".join(rem_pages))
            elif not segs and doc_bare_pages[dk]:
                rem_pages = doc_bare_pages[dk]
                segs.append(f"p.{rem_pages[0]}" if len(rem_pages) == 1 else ("pp." + ", ".join(rem_pages)))
            for mc in doc_misc[dk]:
                if mc != d_lbl:
                    segs.append(mc)
            if not segs and d_lbl:
                groups.append(d_lbl)
            elif segs:
                body_s = ", ".join(segs) if d_lbl else "; ".join(segs)
                groups.append(f"{d_lbl} {body_s}".strip() if d_lbl else body_s)
        return groups

    full_groups = _build_groups(include_bare_pages=True)
    joined = "; ".join(full_groups)
    if len(joined) > max_chars:
        # Progressive compression that NEVER drops a referenced document filename!
        for cfg in (
            (True, True, None),
            (False, False, None),
            (False, True, None),
            (False, True, 2),
            (False, True, 1),
        ):
            cand = "; ".join(_build_groups(include_bare_pages=cfg[0], abbreviate=cfg[1], max_anchors_per_doc=cfg[2]))
            joined = cand
            if len(joined) <= max_chars:
                break
        if len(joined) > max_chars and len(doc_order) > 1:
            # Final compact multi-doc floor: keep every filename + its single core locator
            min_groups = _build_groups(include_bare_pages=False, abbreviate=True, max_anchors_per_doc=1)
            joined = "; ".join(min_groups)
    return ("Source: " + joined) if joined else ""


_INLINE_SUBSUP_RE = re.compile(
    # 1. Braced subscript + optional chained superscript: X_{sub}^{sup} or X_{sub}^sup
    r"(?<![A-Za-z0-9_])([A-Za-z]{1,3}|[\u0370-\u03ff]+)_\{([^}]{1,8})\}"
    r"(?:\^\{([^}]{1,8})\}|\^([+-]?\d+(?:\.\d+)?[+-]?|[+-](?![A-Za-z0-9(])))?"
    r"(?!\.[A-Za-z0-9]{2,5}\b)"
    # 2. Chemical element/group digit subscript + optional chained superscript (SO_4^2-, Fe_3O_4, Ca_3(PO_4)_2)
    r"|(?<![a-z_])([A-Z][a-z]?|[A-Z]{2}|\))_(\d{1,3})"
    r"(?:\^\{([^}]{1,8})\}|\^(\d+[+-]|[+-]\d+|[+-](?![A-Za-z0-9(])))?"
    r"(?=[A-Z\)\(\s,.;:!?/·•\-–—\+\=]|$)"
    # 3. Single-letter or Greek math variable subscript + optional chained superscript (p_det, ε_7, T_c, x_1^2)
    #    Excludes multi-letter lowercase snake_case IDs (doc_001, fig_01, top_1, err_rate, si_, paper_main_v2.pdf)
    r"|(?<![A-Za-z0-9_])([A-Za-z]|[\u0370-\u03ff]+)_([A-Za-z0-9,]{1,4})"
    r"(?:\^\{([^}]{1,8})\}|\^(\d+[+-]|[+-]?\d+(?:\.\d+)?|[+-](?![A-Za-z0-9(])))?"
    r"(?![A-Za-z0-9_]|(?:\.[A-Za-z0-9]{2,5}\b))"
    # 4. Standalone braced superscript
    r"|([A-Za-z0-9\)\u0370-\u03ff]+)\^\{([^}]{1,8})\}"
    # 5. Standalone bare superscript (x^2+y^2, 10^-3, Ca^2+)
    r"|([A-Za-z0-9\)\u0370-\u03ff]+)\^([+-]?\d+(?:\.\d+)?(?:[+-](?![A-Za-z0-9(]))?|[A-Za-z](?![A-Za-z0-9])|[+-](?![A-Za-z0-9(]))"
)


def _append_xml_run(p_el: X.Element, text: str, pt: float, color_hex: str, pal: dict[str, Any], bold: bool = False, baseline: int | None = None) -> None:
    if not text:
        return
    r = _sub(p_el, "a:r")
    rPr = _sub(r, "a:rPr", lang="zh-CN", sz=round(pt * 100), b=1 if bold else 0, baseline=baseline, dirty=0)
    sf = _sub(rPr, "a:solidFill")
    _sub(sf, "a:srgbClr", val=color_hex.upper())
    _sub(rPr, "a:latin", typeface=pal["font_latin"])
    _sub(rPr, "a:ea", typeface=pal["font_ea"])
    _sub(rPr, "a:cs", typeface=pal["font_latin"])
    t = _sub(r, "a:t")
    t.text = text


def _add_run(p_el: X.Element, text: str, pt: float, color_hex: str, pal: dict[str, Any], bold: bool = False) -> None:
    norm = normalize_sci_text(text)
    pos = 0
    for m in _INLINE_SUBSUP_RE.finditer(norm):
        if m.start() > pos:
            _append_xml_run(p_el, norm[pos:m.start()], pt, color_hex, pal, bold=bold)
        if m.group(1) is not None:
            base_s, sub_s, sup_s = m.group(1), m.group(2), m.group(3) or m.group(4)
            _append_xml_run(p_el, base_s, pt, color_hex, pal, bold=bold)
            _append_xml_run(p_el, sub_s, max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=-25000)
            if sup_s:
                _append_xml_run(p_el, sup_s, max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=30000)
        elif m.group(5) is not None:
            base_s, sub_s, sup_s = m.group(5), m.group(6), m.group(7) or m.group(8)
            _append_xml_run(p_el, base_s, pt, color_hex, pal, bold=bold)
            _append_xml_run(p_el, sub_s, max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=-25000)
            if sup_s:
                _append_xml_run(p_el, sup_s, max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=30000)
        elif m.group(9) is not None:
            base_s, sub_s, sup_s = m.group(9), m.group(10), m.group(11) or m.group(12)
            _append_xml_run(p_el, base_s, pt, color_hex, pal, bold=bold)
            _append_xml_run(p_el, sub_s, max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=-25000)
            if sup_s:
                _append_xml_run(p_el, sup_s, max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=30000)
        else:
            base_s = m.group(13) if m.group(13) is not None else m.group(15)
            sup_s = m.group(14) if m.group(13) is not None else m.group(16)
            _append_xml_run(p_el, base_s, pt, color_hex, pal, bold=bold)
            _append_xml_run(p_el, sup_s, max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=30000)
        pos = m.end()
    if pos < len(norm):
        _append_xml_run(p_el, norm[pos:], pt, color_hex, pal, bold=bold)


def add_rich_textbox(
    sp_tree: X.Element,
    box: list[float],
    lines: list[str],
    pt: float,
    color_hex: str,
    pal: dict[str, Any],
    bold: bool = False,
    align: str = "l",
    anchor: str = "t",
    bullet: bool = False,
    bullet_color: str | None = None,
    bold_leadin: bool = False,
    leadin_color: str | None = None,
    pad_lr: float = 6.0,
    pad_tb: float = 4.0,
    line_spc_pct: int | None = None,
    spc_after_pt: float = 4.0,
    ph_slot: dict[str, Any] | None = None,
    name: str = "TextBox",
) -> X.Element:
    sp = _sub(sp_tree, "p:sp")
    nv = _sub(sp, "p:nvSpPr")
    _sub(nv, "p:cNvPr", id=_next_id(sp_tree), name=name)
    _sub(nv, "p:cNvSpPr", txBox=None if ph_slot else 1)
    nvPr = _sub(nv, "p:nvPr")
    if ph_slot:
        ph_kw: dict[str, Any] = {}
        if ph_slot.get("type"):
            ph_kw["type"] = ph_slot["type"]
        if ph_slot.get("explicit_idx", True) and ph_slot.get("idx") is not None:
            ph_kw["idx"] = ph_slot["idx"]
        _sub(nvPr, "p:ph", **ph_kw)
    spPr = _sub(sp, "p:spPr")
    _apply_xfrm(spPr, box)
    _sub(_sub(spPr, "a:prstGeom", prst="rect"), "a:avLst")
    _sub(spPr, "a:noFill")
    _sub(_sub(spPr, "a:ln"), "a:noFill")

    tb = _sub(sp, "p:txBody")
    _sub(
        tb,
        "a:bodyPr",
        wrap="square",
        anchor=anchor,
        lIns=round(pad_lr * EMU),
        rIns=round(pad_lr * EMU),
        tIns=round(pad_tb * EMU),
        bIns=round(pad_tb * EMU),
    )
    _sub(tb, "a:lstStyle")

    eff_line_spc = (
        min(int(line_spc_pct), 114000) if (line_spc_pct is not None and _has_cjk(lines))
        else (int(line_spc_pct) if line_spc_pct is not None else (108000 if _has_cjk(lines) else 118000))
    )
    for raw in lines:
        s = str(raw or "").strip()
        if not s:
            continue
        # Strip redundant leading markdown bullet symbols ONLY for bulleted lists (never titles!)
        if bullet:
            s = re.sub(r"^[•\-▪▸\*]\s+", "", s)
        p = _sub(tb, "a:p")
        pPr = _sub(p, "a:pPr", algn=align)
        _sub(_sub(pPr, "a:lnSpc"), "a:spcPct", val=eff_line_spc)
        if spc_after_pt > 0:
            _sub(_sub(pPr, "a:spcAft"), "a:spcPts", val=round(spc_after_pt * 100))
        if bullet:
            _add_run(p, "▸\u00A0", max(9.0, pt - 0.5), bullet_color or pal["accent1"], pal, bold=True)

        if bold_leadin and not bold:
            # Match Chinese fullwidth '：' or ASCII ': ' (requiring whitespace so ratios like 1:20 or A:B never split)
            m = re.match(r"^([^:：(（]{2,26}(?:：\s*|:\s+))(.+)$", s)
            if m:
                _add_run(p, m.group(1), pt, leadin_color or pal["title_fg"], pal, bold=True)
                _add_run(p, m.group(2), pt, color_hex, pal, bold=False)
                continue
        _add_run(p, s, pt, color_hex, pal, bold=bold)
    return sp


def add_pill_badge(
    sp_tree: X.Element,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    fill_hex: str,
    fg_hex: str,
    pal: dict[str, Any],
    pt: float = 9.5,
) -> None:
    add_rect(sp_tree, [x, y, w, h], fill_hex=fill_hex, border_hex=None, prst="roundRect", radius=50000, name="PillBadge")
    p_pt = fit_pt(
        [text], max(16.0, w - 6.0), max(10.0, h - 1.5),
        start_pt=pt, min_pt=6.8, line_mult=1.35 if _has_cjk(text) else 1.12, pad_x=2.0, pad_y=0.5,
    )
    add_rich_textbox(
        sp_tree, [x, y, w, h], [text], pt=p_pt, color_hex=fg_hex, pal=pal,
        bold=True, align="ctr", anchor="ctr", pad_lr=3.0, pad_tb=0.5,
        line_spc_pct=100000, spc_after_pt=0.0, name="PillText",
    )


def detect_master_safe_zone(z: dict[str, bytes], master_path: str, layout_path: str, W: float, H: float) -> tuple[float, float]:
    """Detect non-placeholder decorative top ribbons/logos and bottom footers on slideMaster/slideLayout
    so generated content never overlaps institutional headers or footers. Returns (safe_top_pt, safe_bottom_pt)."""
    safe_top = 0.0
    safe_bottom = H - (34.0 if H >= 460.0 else 28.0)
    for part in (master_path, layout_path):
        if not part or part not in z:
            continue
        try:
            root = X.fromstring(z[part])
        except Exception:
            continue
        sp_tree = root.find(".//p:spTree", NS)
        if sp_tree is None:
            continue
        for sp in list(sp_tree.findall("p:sp", NS)) + list(sp_tree.findall("p:pic", NS)):
            nv_pr = sp.find("./p:nvSpPr/p:nvPr", NS)
            ph = nv_pr.find("p:ph", NS) if nv_pr is not None else None
            ph_type = ph.get("type", "") if ph is not None else ""
            # Ignore title/body/obj/subTitle placeholders (those are content slots, not obstacles)
            if ph is not None and ph_type not in ("ftr", "sldNum", "dt", "hdr"):
                continue
            xf = sp.find("./p:spPr/a:xfrm", NS)
            if xf is None:
                continue
            off, ext = xf.find("a:off", NS), xf.find("a:ext", NS)
            if off is None or ext is None:
                continue
            y0 = int(off.get("y", "0")) / EMU
            y1 = y0 + int(ext.get("cy", "0")) / EMU
            h_el = y1 - y0
            w_el = int(ext.get("cx", "0")) / EMU
            # Ignore full-slide background fills
            if h_el > H * 0.40:
                continue
            # Top decorative band / logo (in top 15% of slide, height <= 14% of slide)
            if y0 <= H * 0.08 and y1 <= H * 0.16 and h_el >= 8.0 and w_el >= 30.0:
                safe_top = max(safe_top, y1)
            # Bottom decorative rule / institutional footer (in bottom 16% of slide)
            if y0 >= H * 0.84 and y1 <= H + 2.0 and w_el >= 30.0:
                safe_bottom = min(safe_bottom, y0)
    return (round(min(safe_top, H * 0.14), 1), round(max(safe_bottom, H * 0.84), 1))


def sanitize_visible_source_for_lang(src_text: str, lang: str = "zh") -> str:
    """Keep visible English slide footers free of CJK characters when an input companion filename contains CJK."""
    if not src_text or str(lang).lower().startswith("zh"):
        return src_text
    if not re.search(r"[\u4e00-\u9fff]", src_text):
        return src_text

    def _clean_pdf_tok(m: re.Match) -> str:
        tok = m.group(0)
        if not re.search(r"[\u4e00-\u9fff]", tok):
            return tok
        low = tok.lower()
        stem = re.sub(r"[_\-\s]*[\u4e00-\u9fff]+[\w\u4e00-\u9fff\-]*", "", Path(tok).stem).strip(" _-")
        if any(k in tok for k in ("更正", "勘误")):
            tag_e = "Author Correction"
        elif any(k in tok for k in ("补充", "附图", "附表", "附件")):
            tag_e = "SI"
        else:
            tag_e = "Supplement"
        return f"{stem} ({tag_e})" if stem else tag_e

    out = re.sub(r"[A-Za-z0-9_.\-\u4e00-\u9fff]+\.pdf", _clean_pdf_tok, src_text, flags=re.I)
    out = re.sub(r"[\u4e00-\u9fff]+", "", out)
    return re.sub(r"\s{2,}", " ", out).strip(" ;,")


def crop_image_bytes(img_bytes: bytes, crop_frac: list[float]) -> bytes:
    """Crop PNG/JPEG bytes by normalized [x0, y0, x1, y1] fractions in [0, 1]."""
    from io import BytesIO
    try:
        from PIL import Image
    except Exception:
        return img_bytes
    x0, y0, x1, y1 = [max(0.0, min(1.0, float(v))) for v in crop_frac]
    if x1 <= x0 or y1 <= y0:
        return img_bytes
    with Image.open(BytesIO(img_bytes)) as im:
        w, h = im.size
        box = (int(round(x0 * w)), int(round(y0 * h)), max(int(round(x0 * w)) + 4, int(round(x1 * w))), max(int(round(y0 * h)) + 4, int(round(y1 * h))))
        cropped = im.convert("RGB").crop(box)
        buf = BytesIO()
        cropped.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def render_data_chart_png(chart_spec: dict[str, Any], pal: dict[str, Any]) -> tuple[bytes | None, dict[str, Any] | None]:
    """Render a publication-grade 300-DPI chart from verified numeric arrays (bar / grouped_bar / line).
    If matplotlib is unavailable, returns (None, fallback_table_spec) for lossless native-table fallback."""
    cats = [str(c) for c in (chart_spec.get("categories") or chart_spec.get("labels") or chart_spec.get("x") or [])]
    series_raw = chart_spec.get("series") or []
    if not cats or not series_raw:
        return (None, None)
    x_lbl = chart_spec.get("x_label") or chart_spec.get("xlabel") or ""
    y_lbl = chart_spec.get("y_label") or chart_spec.get("ylabel") or ""
    # Build lossless fallback table spec upfront
    hdrs = [str(x_lbl or "Category")] + [str(sr.get("name") or f"S{i+1}") for i, sr in enumerate(series_raw)]
    t_rows = [hdrs]
    for ci, cat in enumerate(cats):
        row = [cat]
        for sr in series_raw:
            vals = sr.get("values") or []
            errs = sr.get("errors") or []
            v = vals[ci] if ci < len(vals) else ""
            e = errs[ci] if ci < len(errs) and errs[ci] is not None else None
            row.append(f"{v} ± {e}" if (e is not None and str(v) != "") else _cell_str(v))
        t_rows.append(row)
    fallback_tbl = {
        "rows": t_rows,
        "headers": hdrs,
        "_headers_merged": True,
        "caption": str(chart_spec.get("caption") or chart_spec.get("title") or ""),
        "source": str(chart_spec.get("source") or ""),
        "highlight_rows": [],
        "baseline_rows": [],
    }
    try:
        import tempfile as _tf
        os.environ.setdefault("MPLCONFIGDIR", str(Path(_tf.gettempdir()) / "mpl_cache"))
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from io import BytesIO
        cjk_f = pal.get("font_ea") or _detect_container_fonts()[1]
        lat_f = pal.get("font_latin") or _detect_container_fonts()[0]
        plt.rcParams["font.sans-serif"] = list(dict.fromkeys([cjk_f, lat_f, "Noto Sans CJK SC", "Noto Sans SC", "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "DejaVu Sans"]))
        plt.rcParams["axes.unicode_minus"] = False
    except Exception:
        return (None, fallback_tbl)

    try:
        ctype = str(chart_spec.get("type") or "bar").lower().strip()
        colors = [f"#{pal['accent1']}", f"#{pal['accent2']}", f"#{pal['accent3']}", "#7C3AED", "#DC2626"]
        fig, ax = plt.subplots(figsize=(6.4, 3.8), dpi=300)
        fig.patch.set_facecolor("#FFFFFF")
        ax.set_facecolor("#FFFFFF")
        n_s = len(series_raw)
        xs = list(range(len(cats)))

        if ctype == "barh":
            total_h = 0.72
            bh = total_h / max(1, n_s)
            for si, sr in enumerate(series_raw):
                vals = [float(v) for v in (sr.get("values") or [])[:len(cats)]]
                errs = sr.get("errors")
                offs = [x - total_h / 2.0 + (si + 0.5) * bh for x in xs[:len(vals)]]
                col = colors[si % len(colors)]
                xerr = [float(e or 0) for e in errs[:len(vals)]] if (errs and len(errs) >= len(vals)) else None
                bars = ax.barh(offs, vals, height=bh * 0.9, color=col, xerr=xerr, capsize=3, edgecolor="none", label=str(sr.get("name") or f"Series {si+1}"))
                if len(vals) * n_s <= 14:
                    for b_el, v_el in zip(bars, vals):
                        ax.text(b_el.get_width(), b_el.get_y() + b_el.get_height() / 2.0, f" {v_el:g}", ha="left", va="center", fontsize=7.5, color="#1E293B")
            ax.set_yticks(xs)
            ax.set_yticklabels(cats, fontsize=9)
            ax.invert_yaxis()
        elif ctype == "line":
            for si, sr in enumerate(series_raw):
                vals = [float(v) for v in (sr.get("values") or [])[:len(cats)]]
                errs = sr.get("errors")
                col = colors[si % len(colors)]
                if errs and len(errs) >= len(vals):
                    ax.errorbar(xs[:len(vals)], vals, yerr=[float(e or 0) for e in errs[:len(vals)]], marker="o", linewidth=2.0, capsize=3, color=col, label=str(sr.get("name") or f"Series {si+1}"))
                else:
                    ax.plot(xs[:len(vals)], vals, marker="o", linewidth=2.0, color=col, label=str(sr.get("name") or f"Series {si+1}"))
            ax.set_xticks(xs)
            ax.set_xticklabels(cats, fontsize=9)
        else:
            total_w = 0.72
            bw = total_w / max(1, n_s)
            for si, sr in enumerate(series_raw):
                vals = [float(v) for v in (sr.get("values") or [])[:len(cats)]]
                errs = sr.get("errors")
                offs = [x - total_w / 2.0 + (si + 0.5) * bw for x in xs[:len(vals)]]
                col = colors[si % len(colors)]
                yerr = [float(e or 0) for e in errs[:len(vals)]] if (errs and len(errs) >= len(vals)) else None
                bars = ax.bar(offs, vals, width=bw * 0.9, color=col, yerr=yerr, capsize=3, edgecolor="none", label=str(sr.get("name") or f"Series {si+1}"))
                if len(vals) * n_s <= 14:
                    for b_el, v_el in zip(bars, vals):
                        ax.text(b_el.get_x() + b_el.get_width() / 2.0, b_el.get_height(), f"{v_el:g}", ha="center", va="bottom", fontsize=7.5, color="#1E293B")
            ax.set_xticks(xs)
            ax.set_xticklabels(cats, fontsize=9)

        if y_lbl:
            ax.set_ylabel(str(y_lbl), fontsize=9.5, fontweight="bold", color="#0F172A")
        if x_lbl:
            ax.set_xlabel(str(x_lbl), fontsize=9.5, color="#334155")
        if chart_spec.get("title"):
            ax.set_title(str(chart_spec["title"]), fontsize=10.5, fontweight="bold", color="#0F172A", pad=8)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#94A3B8")
        ax.spines["bottom"].set_color("#94A3B8")
        ax.grid(axis="y", linestyle="--", alpha=0.35, color="#CBD5E1")
        ax.set_axisbelow(True)
        if n_s > 1:
            ax.legend(frameon=False, fontsize=8.5, loc="best")
        fig.tight_layout(pad=0.8)
        buf = BytesIO()
        fig.savefig(buf, format="png", dpi=300, facecolor="#FFFFFF")
        plt.close(fig)
        return (buf.getvalue(), None)
    except Exception:
        return (None, fallback_tbl)


def draw_slide_header(
    sp_tree: X.Element,
    W: float,
    title_text: str,
    kicker: str,
    pal: dict[str, Any],
    title_slot: dict[str, Any] | None,
    records: list[dict[str, Any]],
    safe_top: float = 0.0,
) -> float:
    """Render crisp academic header: kicker badge + full-width bold title + accent rule. Adapts cleanly to 16:9, 4:3, and branded top ribbons."""
    mx = 26.0 if W < 820.0 else 40.0
    uw = W - 2 * mx
    base_y = max(14.0, safe_top + 6.0)
    is_cjk_t = _has_cjk(title_text)
    if kicker:
        kw = min(uw * 0.48, max(90.0, _vis_units(kicker) * 9.5 + 26.0))
        add_pill_badge(sp_tree, mx, base_y, kw, 18.0, kicker, pal["banner_bg"], pal["accent1"], pal, pt=9.2)
        ty = base_y + 21.0
        th = 36.0 if safe_top >= 18.0 else 38.0
        if is_cjk_t and _est_wrapped_lines([title_text], uw, 18.0, pad_x=6.0) >= 2:
            th = 44.0 if safe_top >= 18.0 else 46.0
    else:
        ty = base_y + 4.0
        th = 48.0 if (is_cjk_t and _est_wrapped_lines([title_text], uw, 18.0, pad_x=6.0) >= 2) else 42.0

    tbox = [mx, ty, uw, th]
    if is_cjk_t:
        tpt = fit_pt_no_orphan([title_text], uw, th, start_pt=22.5, min_pt=13.5, line_mult=1.50, pad_x=6.0, pad_y=2.0)
        t_spc = 102000
    else:
        tpt = fit_pt_no_orphan([title_text], uw, th, start_pt=23.0, min_pt=16.5, line_mult=1.18, pad_x=6.0, pad_y=2.0)
        t_spc = 116000
    add_rich_textbox(
        sp_tree, tbox, [title_text], pt=tpt, color_hex=pal["title_fg"], pal=pal,
        bold=True, align="l", anchor="ctr", pad_lr=2.0, pad_tb=1.0,
        line_spc_pct=t_spc, spc_after_pt=0.0,
        ph_slot=title_slot, name="SlideTitle",
    )
    records.append({"role": "title", "box": tbox, "idx": title_slot["idx"] if title_slot else None, "pt": tpt})

    rule_y = ty + th + (4.0 if is_cjk_t else 3.0)
    add_rect(sp_tree, [mx, rule_y, uw, 1.2], fill_hex=pal["card_border"], name="HeaderRule")
    add_rect(sp_tree, [mx, rule_y, 72.0, 2.2], fill_hex=pal["accent1"], name="HeaderAccentBar")
    return rule_y + 9.0


def draw_takeaway_bar(
    sp_tree: X.Element,
    W: float,
    y: float,
    h: float,
    claim_text: str,
    source_text: str,
    pal: dict[str, Any],
    records: list[dict[str, Any]],
    lang: str = "zh",
) -> None:
    """Unified bottom takeaway + compact source bar sitting cleanly above the master footer. Adapts cleanly to 4:3 and 16:9."""
    mx = 26.0 if W < 820.0 else 40.0
    uw = W - 2 * mx
    bar_box = [mx, y, uw, h]
    add_rect(sp_tree, bar_box, fill_hex=pal["banner_bg"], border_hex=pal["banner_border"], border_pt=0.75, prst="roundRect", radius=14000, name="TakeawayBar")

    pill_w = (64.0 if W < 820.0 else 72.0) if lang == "zh" else (72.0 if W < 820.0 else 80.0)
    pill_lbl = "核心结论" if lang == "zh" else "TAKEAWAY"
    add_pill_badge(sp_tree, mx + 8.0, y + (h - 22.0) / 2.0, pill_w, 22.0, pill_lbl, pal["accent1"], pal["pill_fg"], pal, pt=9.0 if W < 820.0 else 9.5)

    max_src_w = min(225.0, uw * 0.34) if W < 820.0 else 355.0
    src_w = min(max_src_w, max(120.0, _vis_units(source_text) * 9.0 + 20.0)) if source_text else 0.0
    claim_x = mx + 10.0 + pill_w + 10.0
    claim_w = max(120.0, uw - (pill_w + 26.0) - (src_w + 12.0 if src_w else 6.0))
    is_cjk_c = _has_cjk(claim_text)
    cpt = fit_pt_no_orphan(
        [claim_text], claim_w, h - 4.0,
        start_pt=12.0, min_pt=7.8 if is_cjk_c else 9.5,
        line_mult=1.48 if is_cjk_c else 1.18, pad_x=4.0, pad_y=2.0, max_step_down=2.0,
    )
    add_rich_textbox(
        sp_tree, [claim_x, y + 2.0, claim_w, h - 4.0], [claim_text], pt=cpt, color_hex=pal["title_fg"], pal=pal,
        bold=True, align="l", anchor="ctr", pad_lr=2.0, pad_tb=1.0,
        line_spc_pct=102000 if is_cjk_c else 114000, spc_after_pt=0.0, name="TakeawayClaim",
    )
    if src_w > 0:
        src_x = mx + uw - src_w - 8.0
        # Never truncate with ugly '...' or drop secondary source filenames; allow clean 2-line wrap when needed!
        is_cjk_s = _has_cjk(source_text)
        spt = fit_pt(
            [source_text], src_w, h - 4.0,
            start_pt=9.6, min_pt=7.5 if is_cjk_s else 8.0,
            line_mult=1.44 if is_cjk_s else 1.14, pad_x=4.0, pad_y=1.5,
        )
        add_rich_textbox(
            sp_tree, [src_x, y + 2.0, src_w, h - 4.0], [source_text], pt=spt, color_hex=pal["muted_fg"], pal=pal,
            bold=False, align="r", anchor="ctr", pad_lr=2.0, pad_tb=1.0,
            line_spc_pct=102000 if is_cjk_s else 112000, spc_after_pt=0.0, name="TakeawaySource",
        )
    records.append({"role": "takeaway_bar", "box": bar_box, "pt": cpt})


def _first_present_str(d: dict[str, Any], *keys: str) -> str:
    """Return stringified value for the first present non-None key, preserving 0, 0.0, and False."""
    for k in keys:
        if k in d and d[k] is not None:
            s = _cell_str(d[k])
            if s != "":
                return s
    return ""


def draw_kpi_strip(
    sp_tree: X.Element,
    box: list[float],
    kpis: list[dict[str, Any]],
    pal: dict[str, Any],
    records: list[dict[str, Any]],
) -> None:
    """Horizontal strip of 1-4 crisp quantitative KPI highlight cards preserving 0/0.0/False."""
    if not kpis:
        return
    items = kpis[:4]
    x, y, w, h = box
    gap = 12.0 if len(items) <= 4 else 8.0
    cw = (w - gap * (len(items) - 1)) / len(items)
    accents = [pal["accent1"], pal["accent2"], pal["accent3"], pal["accent1"]]

    top_pad = 6.0 if h >= 80.0 else 5.0
    inner_h = max(24.0, h - top_pad - 3.0)
    vh = inner_h * 0.45
    lh = inner_h * 0.27
    sh = inner_h * 0.28

    for idx, k in enumerate(items):
        cx = x + idx * (cw + gap)
        ac = accents[idx % len(accents)]
        cbox = [cx, y, cw, h]
        add_rect(sp_tree, cbox, fill_hex=pal["card_bg"], border_hex=pal["card_border"], border_pt=0.85, prst="roundRect", radius=5000, name=f"KpiCard{idx+1}")
        add_rect(sp_tree, [cx + 6.0, y + 1.5, max(10.0, cw - 12.0), 3.2], fill_hex=ac, name=f"KpiBar{idx+1}")

        val_txt = _first_present_str(k, "value", "metric")
        lbl_txt = _first_present_str(k, "label", "title")
        sub_txt = _first_present_str(k, "sub", "delta", "detail")

        vpt = fit_pt([val_txt], cw - 16.0, vh, start_pt=24.0 if h >= 82.0 else 19.0, min_pt=12.0, line_mult=1.42 if _has_cjk(val_txt) else 1.1, pad_x=4.0, pad_y=2.0)
        l_cjk = _has_cjk(lbl_txt)
        lpt = fit_pt([lbl_txt], cw - 16.0, lh, start_pt=11.5 if h >= 82.0 else 10.0, min_pt=7.8 if l_cjk else 8.0, line_mult=1.48 if l_cjk else 1.15, pad_x=6.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [cx + 8.0, y + top_pad, cw - 16.0, vh], [val_txt], pt=vpt, color_hex=ac, pal=pal,
            bold=True, align="l", anchor="ctr", pad_lr=2.0, pad_tb=0.0, line_spc_pct=104000, spc_after_pt=0.0, name=f"KpiVal{idx+1}",
        )
        add_rich_textbox(
            sp_tree, [cx + 8.0, y + top_pad + vh, cw - 16.0, lh], [lbl_txt], pt=lpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="t", pad_lr=2.0, pad_tb=0.0, line_spc_pct=104000 if l_cjk else 110000, spc_after_pt=0.0, name=f"KpiLbl{idx+1}",
        )
        if sub_txt:
            s_cjk = _has_cjk(sub_txt)
            spt = fit_pt([sub_txt], cw - 16.0, sh, start_pt=10.0 if h >= 82.0 else 8.8, min_pt=7.2 if s_cjk else 7.5, line_mult=1.48 if s_cjk else 1.15, pad_x=6.0, pad_y=1.0)
            add_rich_textbox(
                sp_tree, [cx + 8.0, y + top_pad + vh + lh, cw - 16.0, sh], [sub_txt], pt=spt, color_hex=pal["muted_fg"], pal=pal,
                bold=False, align="l", anchor="t", pad_lr=2.0, pad_tb=0.0, line_spc_pct=103000 if s_cjk else 110000, spc_after_pt=0.0, name=f"KpiSub{idx+1}",
            )
        records.append({"role": f"kpi_{idx+1}", "box": cbox, "pt": vpt})


def draw_card(
    sp_tree: X.Element,
    box: list[float],
    card: dict[str, Any],
    accent_hex: str,
    pal: dict[str, Any],
    records: list[dict[str, Any]],
    role_name: str = "card",
    accent_side: str = "top",
    compact: bool = False,
) -> None:
    """Render one publication-styled rounded card with colored accent strip, header, and bold-leadin bullets."""
    x, y, w, h = box
    fill = pal["card_bg_alt"] if card.get("highlight") else pal["card_bg"]
    border = accent_hex if card.get("highlight") else pal["card_border"]
    add_rect(sp_tree, box, fill_hex=fill, border_hex=border, border_pt=1.0 if card.get("highlight") else 0.75, prst="roundRect", radius=4500, name=f"{role_name}_bg")

    if accent_side == "left":
        add_rect(sp_tree, [x + 1.5, y + 7.0, 3.6, max(12.0, h - 14.0)], fill_hex=accent_hex, name=f"{role_name}_bar")
        ix, iy, iw, ih = x + 12.0, y + 6.0, max(30.0, w - 20.0), max(16.0, h - 12.0)
    else:
        add_rect(sp_tree, [x + 7.0, y + 1.5, max(12.0, w - 14.0), 3.4], fill_hex=accent_hex, name=f"{role_name}_bar")
        ix, iy, iw, ih = x + 12.0, y + 9.0, max(30.0, w - 24.0), max(16.0, h - 15.0)

    hdr = str(card.get("title") or card.get("header") or "").strip()
    tag_txt = str(card.get("tag") or "").strip()
    formula_txt = str(card.get("formula") or "").strip()
    raw_items = card.get("bullets") or card.get("points") or card.get("items") or card.get("body") or []
    if isinstance(raw_items, str):
        raw_items = [ln for ln in raw_items.splitlines() if ln.strip()]
    items = [str(it).strip() for it in raw_items if str(it).strip()]

    cur_y = iy
    inline_tag_hdr = bool(tag_txt and hdr and (compact or h < 126.0))
    hdr_cjk = _has_cjk(hdr)
    if inline_tag_hdr:
        tag_h = 16.0
        tw = min(iw * 0.36, max(44.0, _vis_units(tag_txt) * 8.0 + 14.0))
        hx = ix + tw + 6.0
        hw = max(40.0, iw - tw - 6.0)
        # Dynamically expand inline header box when compact card title wraps to 2 lines so it NEVER touches the separator rule
        hlm = 1.48 if hdr_cjk else 1.18
        hpt = fit_pt([hdr], hw, 26.0 if hdr_cjk else 24.0, start_pt=12.4 if hdr_cjk else 12.6, min_pt=8.8 if hdr_cjk else 9.4, line_mult=hlm, pad_x=4.0, pad_y=1.0)
        n_hdr_ln = _est_wrapped_lines([hdr], hw, hpt, pad_x=4.0)
        if n_hdr_ln >= 2:
            hh = min(max(26.0, h * 0.34), max(26.0, round(n_hdr_ln * hpt * (1.50 if hdr_cjk else 1.22) + 3.0, 1)))
            hpt = fit_pt([hdr], hw, hh, start_pt=hpt, min_pt=8.4 if hdr_cjk else 9.0, line_mult=hlm, pad_x=4.0, pad_y=1.0)
        else:
            hh = 19.0
        pill_y = cur_y + max(0.5, (hh - tag_h) / 2.0)
        add_pill_badge(sp_tree, ix, pill_y, tw, tag_h, tag_txt, accent_hex, pal["pill_fg"], pal, pt=8.0)
        add_rich_textbox(
            sp_tree, [hx, cur_y, hw, hh], [hdr], pt=hpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="ctr", pad_lr=1.0, pad_tb=0.0,
            line_spc_pct=103000 if hdr_cjk else 114000, spc_after_pt=0.0, name=f"{role_name}_hdr",
        )
        cur_y += hh + 3.5
        add_rect(sp_tree, [ix, cur_y, iw, 0.75], fill_hex=pal["card_border"], name=f"{role_name}_sep")
        cur_y += 3.5
    else:
        if tag_txt:
            tag_h = 15.5 if compact else 17.0
            tw = min(iw * 0.55, max(50.0, _vis_units(tag_txt) * 8.2 + 16.0))
            add_pill_badge(sp_tree, ix, cur_y, tw, tag_h, tag_txt, accent_hex, pal["pill_fg"], pal, pt=8.0 if compact else 8.5)
            cur_y += tag_h + 3.5

        if hdr:
            hh = 19.5 if compact else 25.0
            hpt = fit_pt([hdr], iw, hh, start_pt=13.5 if compact else 15.5, min_pt=9.5 if hdr_cjk else 10.5, line_mult=1.48 if hdr_cjk else 1.15, pad_x=4.0, pad_y=1.0)
            add_rich_textbox(
                sp_tree, [ix, cur_y, iw, hh], [hdr], pt=hpt, color_hex=pal["title_fg"], pal=pal,
                bold=True, align="l", anchor="ctr", pad_lr=1.0, pad_tb=0.0,
                line_spc_pct=103000 if hdr_cjk else 114000, spc_after_pt=0.0, name=f"{role_name}_hdr",
            )
            cur_y += hh + 2.0
            add_rect(sp_tree, [ix, cur_y, iw, 0.75], fill_hex=pal["card_border"], name=f"{role_name}_sep")
            cur_y += 4.0

    # Dedicated highlighted formula pill on its own line (never buried inside cramped bullets!)
    if formula_txt:
        fh = 24.0 if compact else 28.0
        fbox = [ix, cur_y, iw, fh]
        add_rect(sp_tree, fbox, fill_hex=pal["banner_bg"], border_hex=pal["banner_border"], border_pt=0.6, prst="roundRect", radius=6000, name=f"{role_name}_fbox")
        fpt = fit_pt([formula_txt], iw - 12.0, fh - 4.0, start_pt=13.0 if compact else 14.5, min_pt=10.0, line_mult=1.15, pad_x=4.0, pad_y=2.0)
        add_rich_textbox(
            sp_tree, [ix + 6.0, cur_y + 2.0, iw - 12.0, fh - 4.0], [formula_txt], pt=fpt, color_hex=accent_hex, pal=pal,
            bold=True, align="ctr", anchor="ctr", pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0, name=f"{role_name}_ftxt",
        )
        records.append({"role": f"{role_name}_formula", "box": fbox, "pt": fpt})
        cur_y += fh + 5.0

    rem_h = max(14.0, (y + h - 7.0) - cur_y)
    if items:
        has_cjk_items = _has_cjk(items)
        tight = compact and rem_h < 96.0
        start_b = 11.6 if tight else (12.0 if compact else (14.5 if rem_h >= 150.0 and len(items) <= 3 else 13.5))
        if has_cjk_items:
            lspc_card = 104000 if tight else (106000 if compact else (114000 if rem_h >= 140.0 else 110000))
            lm_card = 1.56 if tight else (1.60 if compact else (1.68 if rem_h >= 140.0 else 1.64))
            py_card = 6.0 if tight else 8.0
            min_b = 7.4 if tight else (8.0 if compact else 8.8)
            sa_card = 1.2 if tight else (2.0 if compact else (5.5 if rem_h >= 140.0 else 3.8))
        else:
            lspc_card = 114000 if tight else (124000 if (not compact and rem_h >= 140.0) else (118000 if compact else 120000))
            lm_card = 1.38
            py_card = 4.0 if tight else 6.0
            min_b = 8.0 if tight else 8.8
            sa_card = 1.5 if tight else (2.5 if compact else (6.5 if rem_h >= 140.0 else 4.5))
        bpt = fit_pt(items, iw, rem_h, start_pt=start_b, min_pt=min_b, line_mult=lm_card, pad_x=12.0, pad_y=py_card, bullet_extra=2.2)
        add_rich_textbox(
            sp_tree, [ix, cur_y, iw, rem_h], items, pt=bpt, color_hex=pal["body_fg"], pal=pal,
            bold=False, align="l", anchor="t", bullet=True, bullet_color=accent_hex,
            bold_leadin=True, leadin_color=pal["title_fg"], pad_lr=1.0, pad_tb=1.0,
            line_spc_pct=lspc_card, spc_after_pt=sa_card, name=f"{role_name}_body",
        )
        records.append({"role": role_name, "box": box, "pt": bpt})
    else:
        records.append({"role": role_name, "box": box, "pt": 12.0})


def _estimate_card_natural_height(card: dict[str, Any], card_w: float, compact: bool = False) -> float:
    """Estimate natural height needed by a card so concise cards don't trap giant empty voids."""
    iw = max(40.0, card_w - 24.0)
    h = 22.0
    if str(card.get("tag") or "").strip():
        h += 20.0
    if str(card.get("title") or card.get("header") or "").strip():
        h += 31.0
    if str(card.get("formula") or "").strip():
        h += 32.0
    raw_items = card.get("bullets") or card.get("points") or card.get("items") or card.get("body") or []
    if isinstance(raw_items, str):
        raw_items = [ln for ln in raw_items.splitlines() if ln.strip()]
    items = [str(it).strip() for it in raw_items if str(it).strip()]
    if items:
        pt = 12.0 if compact else 14.0
        n_ln = _est_wrapped_lines(items, iw, pt, pad_x=12.0, bullet_extra=2.2)
        lm_est = 1.60 if _has_cjk(items) else 1.42
        h += n_ln * pt * lm_est + max(0, len(items) - 1) * 6.5 + 16.0
    return h


def draw_horizontal_band_card(
    sp_tree: X.Element,
    box: list[float],
    card: dict[str, Any],
    accent_hex: str,
    pal: dict[str, Any],
    records: list[dict[str, Any]],
    role_name: str = "band_card",
) -> None:
    """2-zone executive horizontal band card: left tinted title/tag zone (30%) + right generous evidence bullets (70%).
    Eliminates empty right-half void on stacked_rows conclusion/synthesis slides!"""
    x, y, w, h = box
    fill = pal["card_bg_alt"] if card.get("highlight") else pal["card_bg"]
    border = accent_hex if card.get("highlight") else pal["card_border"]
    add_rect(sp_tree, box, fill_hex=fill, border_hex=border, border_pt=1.0 if card.get("highlight") else 0.75, prst="roundRect", radius=4500, name=f"{role_name}_bg")
    add_rect(sp_tree, [x + 1.5, y + 7.0, 4.0, max(12.0, h - 14.0)], fill_hex=accent_hex, name=f"{role_name}_bar")

    left_w = min(210.0 if w < 720.0 else 265.0, max(155.0, w * 0.29))
    # Vertical hairline divider separating left title anchor from right evidence column
    div_x = x + left_w + 10.0
    add_rect(sp_tree, [div_x, y + 10.0, 0.85, max(16.0, h - 20.0)], fill_hex=pal["card_border"], name=f"{role_name}_vdiv")

    tag_txt = str(card.get("tag") or "").strip()
    hdr = str(card.get("title") or card.get("header") or "").strip()
    lx, lw = x + 14.0, left_w - 14.0
    hdr_cjk_b = _has_cjk(hdr)
    if tag_txt and hdr:
        tw = min(lw, max(54.0, _vis_units(tag_txt) * 8.5 + 18.0))
        hdr_box_h = max(34.0, min(52.0, h - 38.0))
        top_blk = max(y + 8.0, y + (h - (22.0 + hdr_box_h)) / 2.0)
        add_pill_badge(sp_tree, lx, top_blk, tw, 18.0, tag_txt, accent_hex, pal["pill_fg"], pal, pt=8.5)
        hpt = fit_pt([hdr], lw, hdr_box_h, start_pt=14.5 if hdr_cjk_b else 15.0, min_pt=10.5 if hdr_cjk_b else 11.5, line_mult=1.48 if hdr_cjk_b else 1.18, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [lx, top_blk + 22.0, lw, hdr_box_h], [hdr], pt=hpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="t", pad_lr=1.0, pad_tb=0.0,
            line_spc_pct=104000 if hdr_cjk_b else 114000, spc_after_pt=0.0, name=f"{role_name}_hdr",
        )
    elif hdr:
        hpt = fit_pt([hdr], lw, h - 16.0, start_pt=15.0 if hdr_cjk_b else 15.5, min_pt=10.5 if hdr_cjk_b else 11.5, line_mult=1.48 if hdr_cjk_b else 1.2, pad_x=4.0, pad_y=2.0)
        add_rich_textbox(
            sp_tree, [lx, y + 8.0, lw, h - 16.0], [hdr], pt=hpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="ctr", pad_lr=1.0, pad_tb=1.0,
            line_spc_pct=104000 if hdr_cjk_b else 114000, spc_after_pt=0.0, name=f"{role_name}_hdr",
        )

    formula_txt = _cell_str(card.get("formula"))
    raw_items = card.get("bullets") or card.get("points") or card.get("items") or card.get("body") or []
    if isinstance(raw_items, str):
        raw_items = [ln for ln in raw_items.splitlines() if ln.strip()]
    items = [str(it).strip() for it in raw_items if str(it).strip()]
    rx = div_x + 14.0
    rw = max(80.0, (x + w - 12.0) - rx)
    cur_ry = y + 7.0
    rem_rh = max(16.0, h - 14.0)
    if formula_txt:
        fh = min(26.0, max(18.0, rem_rh * (0.36 if items else 0.72)))
        fbox = [rx, cur_ry, rw, fh]
        add_rect(sp_tree, fbox, fill_hex=pal["banner_bg"], border_hex=pal["banner_border"], border_pt=0.6, prst="roundRect", radius=6000, name=f"{role_name}_fbox")
        fpt = fit_pt([formula_txt], rw - 12.0, fh - 3.0, start_pt=13.0, min_pt=9.5, line_mult=1.12, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [rx + 6.0, cur_ry + 1.5, rw - 12.0, fh - 3.0], [formula_txt], pt=fpt, color_hex=accent_hex, pal=pal,
            bold=True, align="ctr", anchor="ctr", pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0, name=f"{role_name}_ftxt",
        )
        records.append({"role": f"{role_name}_formula", "box": fbox, "pt": fpt})
        cur_ry += fh + 4.0
        rem_rh = max(14.0, (y + h - 7.0) - cur_ry)
    if items:
        is_cjk_bi = _has_cjk(items)
        bpt = fit_pt(
            items, rw, rem_rh,
            start_pt=13.5 if (is_cjk_bi and not formula_txt) else (14.0 if not formula_txt else 12.5),
            min_pt=8.2 if is_cjk_bi else 9.5,
            line_mult=1.58 if is_cjk_bi else 1.28, pad_x=10.0, pad_y=6.0 if is_cjk_bi else 4.0, bullet_extra=2.2,
        )
        add_rich_textbox(
            sp_tree, [rx, cur_ry, rw, rem_rh], items, pt=bpt, color_hex=pal["body_fg"], pal=pal,
            bold=False, align="l", anchor="t" if formula_txt else "ctr", bullet=True, bullet_color=accent_hex,
            bold_leadin=True, leadin_color=pal["title_fg"], pad_lr=2.0, pad_tb=1.0,
            line_spc_pct=(106000 if formula_txt else 108000) if is_cjk_bi else (118000 if formula_txt else 120000),
            spc_after_pt=(2.2 if formula_txt else 3.0) if is_cjk_bi else (3.0 if formula_txt else 4.0),
            name=f"{role_name}_body",
        )
        records.append({"role": role_name, "box": box, "pt": bpt})
    else:
        records.append({"role": role_name, "box": box, "pt": 13.0})


def draw_cards_grid(
    sp_tree: X.Element,
    box: list[float],
    cards: list[dict[str, Any]],
    pal: dict[str, Any],
    records: list[dict[str, Any]],
    cols: int | None = None,
    accent_side: str = "top",
    compact: bool = False,
    auto_snug: bool = False,
) -> None:
    if not cards:
        return
    x, y, w, h = box
    n = len(cards)
    if cols is None:
        cols = 2 if n in (2, 4) else (3 if n == 3 else 1)
    rows = math.ceil(n / cols)
    gap_x = 14.0
    gap_y = 12.0
    cw = (w - gap_x * (cols - 1)) / cols
    ch = (h - gap_y * (rows - 1)) / rows
    y_offset = 0.0
    # Prevent giant half-empty bordered boxes on single-row conclusion/comparison cards!
    if auto_snug and rows == 1 and ch >= 165.0:
        max_nat = max(_estimate_card_natural_height(c, cw, compact=compact) for c in cards)
        snug_h = min(ch, max(128.0, max_nat + 20.0))
        if snug_h < ch * 0.84:
            y_offset = (ch - snug_h) * 0.38
            ch = snug_h
    accents = [pal["accent1"], pal["accent2"], pal["accent3"], pal["accent1"]]
    # Proportional vertical card stack allocation when single-column stack contains formula or unequal natural heights
    if cols == 1 and n >= 2:
        has_formula = any(isinstance(c, dict) and str(c.get("formula") or "").strip() for c in cards)
        nat_hs = [max(64.0, _estimate_card_natural_height(c, cw, compact=compact or rows > 1)) for c in cards]
        if has_formula or (max(nat_hs) / max(1.0, min(nat_hs)) >= 1.35):
            usable_h = max(48.0 * n, h - gap_y * (n - 1))
            w_sum = sum(nat_hs)
            min_frac = 0.24 if n == 2 else (0.20 if n == 3 else 0.16)
            alloc_hs = [max(usable_h * min_frac, usable_h * (nh / max(1.0, w_sum))) for nh in nat_hs]
            scale_a = usable_h / max(1.0, sum(alloc_hs))
            alloc_hs = [ah * scale_a for ah in alloc_hs]
            cur_cy = y
            for idx, c in enumerate(cards):
                draw_card(sp_tree, [x, cur_cy, cw, alloc_hs[idx]], c, accents[idx % len(accents)], pal, records, role_name=f"card_{idx+1}", accent_side=accent_side, compact=compact or rows > 1)
                cur_cy += alloc_hs[idx] + gap_y
            return
    for idx, c in enumerate(cards):
        r, col = idx // cols, idx % cols
        cx = x + col * (cw + gap_x)
        cy = y + y_offset + r * (ch + gap_y)
        draw_card(sp_tree, [cx, cy, cw, ch], c, accents[idx % len(accents)], pal, records, role_name=f"card_{idx+1}", accent_side=accent_side, compact=compact or rows > 1)


def draw_process_flow(
    sp_tree: X.Element,
    box: list[float],
    steps: list[dict[str, Any]],
    pal: dict[str, Any],
    records: list[dict[str, Any]],
    auto_snug: bool = True,
) -> None:
    """Horizontal 3-5 step native vector workflow diagram with step badges and arrow connectors."""
    if not steps:
        return
    items = steps[:5]
    x, y, w, h = box
    k = len(items)
    arrow_w = 18.0
    gap = 6.0
    step_w = (w - (k - 1) * (arrow_w + 2 * gap)) / k
    accents = [pal["accent1"], pal["accent2"], pal["accent3"], pal["accent1"], pal["accent2"]]

    # Vertical auto_snug prevents >55% empty void inside tall step cards while preserving healthy coverage
    if auto_snug and h >= 210.0:
        max_nat_h = 0.0
        for st in items:
            raw_d = st.get("bullets") or st.get("detail") or st.get("points") or []
            d_lines = [raw_d] if isinstance(raw_d, str) else [str(v) for v in raw_d if str(v).strip()]
            b_ex_est = 2.2 if len(d_lines) > 1 else 0.0
            n_ln = _est_wrapped_lines(d_lines, max(40.0, step_w - 20.0), 12.0, pad_x=8.0, bullet_extra=b_ex_est) if d_lines else 1
            lm_snug = 1.56 if _has_cjk(d_lines) else 1.32
            nat_h = 78.0 + n_ln * 12.0 * lm_snug + max(0, len(d_lines) - 1) * 4.5 + 18.0
            max_nat_h = max(max_nat_h, nat_h)
        snug_h = min(h, max(170.0, h * 0.58, max_nat_h + 24.0))
        if snug_h < h * 0.86:
            y = y + (h - snug_h) * 0.36
            h = snug_h

    for idx, st in enumerate(items):
        sx = x + idx * (step_w + arrow_w + 2 * gap)
        ac = accents[idx % len(accents)]
        sbox = [sx, y, step_w, h]
        add_rect(sp_tree, sbox, fill_hex=pal["card_bg"], border_hex=pal["card_border"], border_pt=0.85, prst="roundRect", radius=5000, name=f"FlowStep{idx+1}")
        add_rect(sp_tree, [sx + 6.0, y + 1.5, max(10.0, step_w - 12.0), 3.2], fill_hex=ac, name=f"FlowBar{idx+1}")

        badge_lbl = str(st.get("step") or f"{idx + 1:02d}")
        add_pill_badge(sp_tree, sx + 10.0, y + 11.0, 34.0, 20.0, badge_lbl, ac, pal["pill_fg"], pal, pt=10.0)

        st_title = str(st.get("title") or f"Step {idx+1}")
        st_cjk = _has_cjk(st_title)
        th = 30.0 if st_cjk else 28.0
        tpt = fit_pt([st_title], step_w - 20.0, th, start_pt=13.0 if st_cjk else 13.5, min_pt=9.0 if st_cjk else 10.5, line_mult=1.48 if st_cjk else 1.15, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [sx + 10.0, y + 35.0, step_w - 20.0, th], [st_title], pt=tpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="ctr", pad_lr=1.0, pad_tb=0.0,
            line_spc_pct=103000 if st_cjk else 112000, spc_after_pt=0.0, name=f"FlowTitle{idx+1}",
        )
        sep_y = y + 35.0 + th + 2.0
        add_rect(sp_tree, [sx + 10.0, sep_y, step_w - 20.0, 0.75], fill_hex=pal["card_border"], name=f"FlowSep{idx+1}")

        raw_d = st.get("bullets") or st.get("detail") or st.get("points") or []
        d_lines = [raw_d] if isinstance(raw_d, str) else [str(v) for v in raw_d if str(v).strip()]
        body_top = sep_y + 4.5
        dh = max(20.0, (y + h - 7.0) - body_top)
        if d_lines:
            d_cjk = _has_cjk(d_lines)
            b_ex = 2.2 if len(d_lines) > 1 else 0.0
            d_lm = 1.58 if d_cjk else 1.28
            d_min = 7.6 if d_cjk else 9.0
            d_spc = 105000 if d_cjk else 116000
            d_sa = 2.0 if (d_cjk and dh < 155.0) else (2.8 if d_cjk else 3.5)
            if len(d_lines) == 1:
                dpt = fit_pt_no_orphan(d_lines, step_w - 20.0, dh, start_pt=12.0, min_pt=d_min, line_mult=d_lm, pad_x=8.0, pad_y=6.0 if d_cjk else 4.0, max_step_down=2.0)
            else:
                dpt = fit_pt(d_lines, step_w - 20.0, dh, start_pt=11.8 if d_cjk else 12.0, min_pt=d_min, line_mult=d_lm, pad_x=8.0, pad_y=6.0 if d_cjk else 4.0, bullet_extra=b_ex)
            add_rich_textbox(
                sp_tree, [sx + 10.0, body_top, step_w - 20.0, dh], d_lines, pt=dpt, color_hex=pal["body_fg"], pal=pal,
                bold=False, align="l", anchor="t", bullet=len(d_lines) > 1, bullet_color=ac,
                bold_leadin=True, leadin_color=pal["title_fg"], pad_lr=1.0, pad_tb=1.0,
                line_spc_pct=d_spc, spc_after_pt=d_sa, name=f"FlowBody{idx+1}",
            )
        records.append({"role": f"flow_step_{idx+1}", "box": sbox, "pt": tpt})

        if idx < k - 1:
            ax = sx + step_w + gap
            ay = y + h / 2.0 - 9.0
            add_rect(sp_tree, [ax, ay, arrow_w, 18.0], fill_hex=ac, border_hex=None, prst="rightArrow", name=f"FlowArrow{idx+1}")


def _cell_str(c: Any) -> str:
    """Convert any table cell to string without destroying 0, 0.0, False, or negative values."""
    if c is None:
        return ""
    if isinstance(c, bool):
        return "True" if c else "False"
    return str(c).strip()


def normalize_table_spec(t_raw: Any, slide_dict: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Idempotently normalize table payloads supporting both inline row-0 headers and separate headers+rows."""
    if not t_raw:
        return None
    s = slide_dict or {}
    if isinstance(t_raw, dict):
        raw_rows = t_raw.get("rows") if "rows" in t_raw else t_raw.get("table")
        raw_headers = t_raw.get("headers") or t_raw.get("columns")
        already_merged = bool(t_raw.get("_headers_merged"))
        t_cap = str(t_raw.get("caption") or s.get("table_caption") or "").strip()
        t_hi_raw = t_raw.get("highlight_rows") if "highlight_rows" in t_raw else s.get("highlight_rows")
        t_base_raw = t_raw.get("baseline_rows") if "baseline_rows" in t_raw else s.get("baseline_rows")
        t_src = str(t_raw.get("source") or (s.get("sources") or [""])[0] or "").strip()
    elif isinstance(t_raw, list):
        raw_rows = t_raw
        raw_headers = None
        already_merged = False
        t_cap = str(s.get("table_caption") or "").strip()
        t_hi_raw = s.get("highlight_rows")
        t_base_raw = s.get("baseline_rows")
        t_src = str((s.get("sources") or [""])[0] or "").strip()
    else:
        return None

    norm_rows: list[list[str]] = []
    for r in (raw_rows or []):
        if isinstance(r, (list, tuple)) and len(r) > 0:
            norm_rows.append([_cell_str(c) for c in r])

    norm_headers: list[str] = []
    if isinstance(raw_headers, (list, tuple)) and len(raw_headers) > 0:
        norm_headers = [_cell_str(c) for c in raw_headers]

    hi_list = [int(i) for i in (t_hi_raw or []) if (isinstance(i, int) and not isinstance(i, bool)) or (isinstance(i, str) and i.strip().lstrip("-").isdigit())]
    base_list = [int(i) for i in (t_base_raw or []) if (isinstance(i, int) and not isinstance(i, bool)) or (isinstance(i, str) and i.strip().lstrip("-").isdigit())]

    if norm_headers:
        if not already_merged and (not norm_rows or norm_rows[0] != norm_headers):
            data_n = len(norm_rows)
            hi_list = [(data_n + i if i < 0 else i) + 1 for i in hi_list]
            base_list = [(data_n + i if i < 0 else i) + 1 for i in base_list]
            norm_rows = [norm_headers] + norm_rows
        else:
            tot_n = len(norm_rows)
            hi_list = [(tot_n + i if i < 0 else i) for i in hi_list]
            base_list = [(tot_n + i if i < 0 else i) for i in base_list]
        already_merged = True
    else:
        tot_n = len(norm_rows)
        hi_list = [(tot_n + i if i < 0 else i) for i in hi_list]
        base_list = [(tot_n + i if i < 0 else i) for i in base_list]

    if not norm_rows:
        return None

    ncols = max(len(r) for r in norm_rows)
    if ncols <= 0:
        return None
    norm_rows = [r + [""] * (ncols - len(r)) for r in norm_rows]
    nrows = len(norm_rows)
    hi_list = [i for i in hi_list if 1 <= i < nrows]
    base_list = [i for i in base_list if 1 <= i < nrows]
    return {
        "rows": norm_rows,
        "headers": norm_rows[0],
        "_headers_merged": already_merged,
        "caption": t_cap,
        "highlight_rows": hi_list,
        "baseline_rows": base_list,
        "source": t_src,
    }


def draw_styled_table(
    sp_tree: X.Element,
    box: list[float],
    rows: list[list[Any]],
    pal: dict[str, Any],
    records: list[dict[str, Any]],
    highlight_rows: list[int] | None = None,
    baseline_rows: list[int] | None = None,
    caption: str = "",
    source: str = "",
) -> dict[str, Any]:
    """Render a publication-grade editable OOXML table with theme header, baseline row tint, and champion highlight."""
    x, y, w, h = box
    cap_h = 24.0 if caption else 0.0
    th = max(40.0, h - cap_h - (4.0 if caption else 0.0))
    clean_rows = [[_cell_str(c) for c in r] for r in rows if r is not None and len(r) > 0]
    if not clean_rows:
        return {"rows": 0, "cols": 0, "pt": 11.0, "caption": caption, "source": source}
    ncols = max(len(r) for r in clean_rows)
    clean_rows = [r + [""] * (ncols - len(r)) for r in clean_rows]
    nrows = len(clean_rows)
    def _resolve_row_set(idxs: list[int] | None) -> set[int]:
        out_s: set[int] = set()
        for it in (idxs or []):
            if isinstance(it, bool):
                continue
            if isinstance(it, int):
                v = nrows + it if it < 0 else it
            elif isinstance(it, str) and it.strip().lstrip("-").isdigit():
                iv = int(it.strip())
                v = nrows + iv if iv < 0 else iv
            else:
                continue
            if 0 <= v < nrows:
                out_s.add(v)
        return out_s

    hi_set = _resolve_row_set(highlight_rows)
    base_set = _resolve_row_set(baseline_rows)

    # Smart proportional column widths based on content width
    col_weights = []
    for c_i in range(ncols):
        mx_u = max(_vis_units(r[c_i]) for r in clean_rows)
        col_weights.append(max(4.5, min(28.0, mx_u + 2.0)))
    w_sum = sum(col_weights)
    col_ws = [w * (cw / w_sum) for cw in col_weights]

    # Fit readable font size across cells (calibrated to Linux LibreOffice Noto Sans CJK SC row expansion!)
    wide = ncols >= 6
    has_cjk_tbl = any(_has_cjk(c) for r in clean_rows for c in r)
    tbl_lm = 1.54 if has_cjk_tbl else 1.22
    tbl_pad_x = 6.0 if wide else 10.5
    pt = 11.5 if not wide else 10.0
    min_pt = 7.5

    def _calc_row_hs(pt_val: float, pad_v: float) -> list[float]:
        hs = []
        for r in clean_rows:
            ml = max(_est_wrapped_lines([r[c_i]], col_ws[c_i], pt_val, pad_x=tbl_pad_x) for c_i in range(ncols))
            hs.append(ml * pt_val * tbl_lm + pad_v)
        return hs

    pad_v_est = 7.0 if has_cjk_tbl else 6.5
    est_row_h = _calc_row_hs(pt, pad_v_est)
    while pt > min_pt and sum(est_row_h) > th:
        pt = round(pt - 0.5, 1)
        pad_v_est = 4.6 if pt <= 9.0 else 6.2
        est_row_h = _calc_row_hs(pt, pad_v_est)

    total_est_h = sum(est_row_h)
    table_overflow = total_est_h > th * 1.28
    row_hs = [th * (eh / max(1.0, total_est_h)) for eh in est_row_h]

    gf = _sub(sp_tree, "p:graphicFrame")
    nv = _sub(gf, "p:nvGraphicFramePr")
    _sub(nv, "p:cNvPr", id=_next_id(sp_tree), name="AcademicTable")
    _sub(_sub(nv, "p:cNvGraphicFramePr"), "a:graphicFrameLocks", noGrp=1)
    _sub(nv, "p:nvPr")
    xf = _sub(gf, "p:xfrm")
    _sub(xf, "a:off", x=round(x * EMU), y=round(y * EMU))
    _sub(xf, "a:ext", cx=round(w * EMU), cy=round(th * EMU))

    gd = _sub(_sub(gf, "a:graphic"), "a:graphicData", uri="http://schemas.openxmlformats.org/drawingml/2006/table")
    tbl = _sub(gd, "a:tbl")
    _sub(tbl, "a:tblPr", firstRow=1, bandRow=1)
    grid = _sub(tbl, "a:tblGrid")
    for cw in col_ws:
        _sub(grid, "a:gridCol", w=round(cw * EMU))

    pad_lr = round((2.2 if wide else 4.5) * EMU)
    pad_tb = round((1.8 if pt <= 9.0 else 2.8) * EMU)
    hdr_contrasts: list[float] = []
    body_contrasts: list[float] = []

    for r_idx, r in enumerate(clean_rows):
        tr = _sub(tbl, "a:tr", h=round(row_hs[r_idx] * EMU))
        is_hdr = r_idx == 0
        is_hi = (r_idx in hi_set) and not is_hdr
        is_base = (r_idx in base_set) and not is_hdr and not is_hi
        bg_hex = (
            pal["table_head_bg"] if is_hdr else (
                pal["table_hi_bg"] if is_hi else (
                    pal["table_base_bg"] if is_base else (
                        pal["table_row_even"] if r_idx % 2 == 1 else pal["table_row_odd"]
                    )
                )
            )
        )
        fg_hex = pal["table_head_fg"] if is_hdr else (pal["title_fg"] if (is_hi or is_base) else pal["body_fg"])
        cr = _contrast(fg_hex, bg_hex)
        if cr < 4.5:
            cand_fg = "F8FAFC" if _contrast("F8FAFC", bg_hex) >= _contrast("0F172A", bg_hex) else "0F172A"
            fg_hex = cand_fg
            cr = _contrast(fg_hex, bg_hex)
        if is_hdr:
            hdr_contrasts.append(cr)
        else:
            body_contrasts.append(cr)

        for c_i, cell_val in enumerate(r):
            tc = _sub(tr, "a:tc")
            txb = _sub(tc, "a:txBody")
            _sub(txb, "a:bodyPr", wrap="square", anchor="ctr")
            _sub(txb, "a:lstStyle")
            p = _sub(txb, "a:p")
            al = "l" if c_i == 0 else "ctr"
            pPr_t = _sub(p, "a:pPr", algn=al)
            if has_cjk_tbl:
                _sub(_sub(pPr_t, "a:lnSpc"), "a:spcPct", val=103000)
            _add_run(p, cell_val, pt, fg_hex, pal, bold=(is_hdr or is_hi or c_i == 0))

            tcPr = _sub(tc, "a:tcPr", marL=pad_lr, marR=pad_lr, marT=pad_tb, marB=pad_tb, anchor="ctr")
            # Clean horizontal academic borders (no heavy noisy vertical gridlines)
            for side, show, bw in (
                ("lnL", False, 0),
                ("lnR", False, 0),
                ("lnT", is_hdr or r_idx == 1, 1.25 if is_hdr else 0.75),
                ("lnB", is_hdr or r_idx == nrows - 1 or True, 1.25 if (is_hdr or r_idx == nrows - 1) else 0.5),
            ):
                ln = _sub(tcPr, f"a:{side}", w=round(bw * EMU) if show else None)
                if show:
                    _sub(_sub(ln, "a:solidFill"), "a:srgbClr", val=(pal["accent1"] if (is_hdr or r_idx == nrows - 1) else pal["table_border"]))
                else:
                    _sub(ln, "a:noFill")
            _sub(_sub(tcPr, "a:solidFill"), "a:srgbClr", val=bg_hex)

    hdr_c = round(min(hdr_contrasts), 2) if hdr_contrasts else round(_contrast(pal["table_head_fg"], pal["table_head_bg"]), 2)
    body_c = round(min(body_contrasts), 2) if body_contrasts else round(_contrast(pal["body_fg"], pal["table_row_even"]), 2)
    header_single_line_ok = all(
        _est_wrapped_lines([clean_rows[0][c_i]], col_ws[c_i], pt, pad_x=(5.0 if wide else 11.0)) <= 1
        for c_i in range(ncols)
    )
    records.append({"role": "table", "box": [x, y, w, th], "pt": pt})
    if caption:
        cpt = fit_pt([caption], w, cap_h, start_pt=10.8, min_pt=9.5, line_mult=1.18, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [x, y + th + 3.0, w, cap_h], [caption], pt=cpt, color_hex=pal["muted_fg"], pal=pal,
            bold=False, align="l", anchor="t", bold_leadin=True, leadin_color=pal["title_fg"],
            pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0, name="TableCaption",
        )
        records.append({"role": "table_caption", "box": [x, y + th + 3.0, w, cap_h], "pt": cpt})
    return {
        "rows": nrows,
        "cols": ncols,
        "pt": pt,
        "headers": clean_rows[0],
        "caption": caption,
        "source": source,
        "header_contrast": hdr_c,
        "body_contrast": body_c,
        "header_single_line_ok": header_single_line_ok,
        "wcag_aa_ok": (hdr_c >= 4.5 and body_c >= 4.5),
        "overflow": table_overflow,
        "est_height_pt": round(total_est_h, 1),
        "box_height_pt": round(th, 1),
    }


def draw_framed_figure(
    sp_tree: X.Element,
    box: list[float],
    img_bytes: bytes,
    hint: str,
    caption: str,
    pal: dict[str, Any],
    z: dict[str, bytes],
    rels: X.Element,
    slide_path: str,
    add_picture_fn: Any,
    image_size_fn: Any,
    flags: list[str],
    records: list[dict[str, Any]],
    is_light_bg: bool = True,
    role_name: str = "figure",
) -> dict[str, Any]:
    """Draw a shrink-wrapped white-canvas backing frame tightly fitted around the aspect-locked figure + readable caption."""
    x, y, w, h = box
    cap_lines = [caption] if caption else []
    cap_pt = 10.8
    cap_h = 0.0
    if caption:
        cap_cjk = _has_cjk(caption)
        n_ln = _est_wrapped_lines(cap_lines, w - 8.0, cap_pt, pad_x=4.0)
        cap_h = min(h * 0.25, max(22.0, n_ln * cap_pt * (1.50 if cap_cjk else 1.25) + 6.0))
    avail_frame_h = max(48.0, h - cap_h - (4.0 if cap_h else 0.0))

    # Pre-compute exact rendered image rect so the white backing frame NEVER wastes huge empty left/right slabs!
    pad = 5.0
    inner_max_w = max(24.0, w - 2 * pad)
    inner_max_h = max(24.0, avail_frame_h - 2 * pad)
    try:
        _, iw, ih = image_size_fn(img_bytes, hint=hint)
        ar = iw / max(1, ih)
    except Exception:
        ar = inner_max_w / max(1.0, inner_max_h)

    if inner_max_w / max(1.0, inner_max_h) >= ar:
        fit_h = inner_max_h
        fit_w = fit_h * ar
    else:
        fit_w = inner_max_w
        fit_h = fit_w / max(0.05, ar)

    # Tightly wrap the white card around actual image + pad (centered horizontally inside slot)
    frame_w = min(w, fit_w + 2 * pad)
    frame_h = min(avail_frame_h, fit_h + 2 * pad)
    fx = x + (w - frame_w) / 2.0
    fy = y + (avail_frame_h - frame_h) / 2.0
    frame_box = [fx, fy, frame_w, frame_h]

    if is_light_bg or pal["is_dark"]:
        add_rect(
            sp_tree, frame_box,
            fill_hex=pal["fig_frame_bg"] if is_light_bg else pal["card_bg"],
            border_hex=pal["fig_frame_border"], border_pt=0.85,
            prst="roundRect", radius=4000, name=f"{role_name}_frame",
        )
    inner_box = [fx + pad, fy + pad, max(20.0, frame_w - 2 * pad), max(20.0, frame_h - 2 * pad)]
    pic_info = add_picture_fn(sp_tree, inner_box, img_bytes, z, rels, slide_path, caption or role_name, flags, None, hint=hint)
    records.append({"role": role_name, "box": frame_box, "pt": cap_pt})

    if caption and cap_h > 0:
        cap_cjk = _has_cjk(caption)
        cap_w = max(frame_w, min(w, frame_w + 80.0))
        cap_x = x + (w - cap_w) / 2.0
        cap_y = fy + frame_h + 4.0
        actual_pt = fit_pt(cap_lines, cap_w - 4.0, cap_h, start_pt=cap_pt, min_pt=8.4 if cap_cjk else 9.2, line_mult=1.50 if cap_cjk else 1.20, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [cap_x + 2.0, cap_y, cap_w - 4.0, cap_h], cap_lines, pt=actual_pt,
            color_hex=pal["muted_fg"], pal=pal, bold=False, align="ctr" if frame_w < w * 0.85 else "l", anchor="t",
            bold_leadin=True, leadin_color=pal["title_fg"], pad_lr=2.0, pad_tb=0.0,
            line_spc_pct=104000 if cap_cjk else 114000, spc_after_pt=0.0,
            name=f"{role_name}_caption",
        )
        records.append({"role": f"{role_name}_caption", "box": [cap_x + 2.0, cap_y, cap_w - 4.0, cap_h], "pt": actual_pt})
    return pic_info


def draw_hero_cover(
    sp_tree: X.Element,
    W: float,
    H: float,
    s: dict[str, Any],
    pal: dict[str, Any],
    title_slot: dict[str, Any] | None,
    sub_slot: dict[str, Any] | None,
    records: list[dict[str, Any]],
    lang: str = "zh",
    safe_top: float = 0.0,
    safe_bottom: float | None = None,
) -> None:
    """Redesigned academic hero cover: scales proportionally and respects branded master top ribbons and footers."""
    mx = 36.0 if W < 820.0 else 52.0
    uw = W - 2 * mx
    sy = min(1.0, H / 540.0)
    top_base = max(round(56.0 * sy, 1), safe_top + 14.0)
    bot_limit = min(H - (46.0 if H >= 500.0 else max(30.0, round(42.0 * sy, 1))), (safe_bottom - 8.0) if safe_bottom else H)

    # Bottom metadata text pre-check so KPI strip and subtitle can anchor cleanly above it
    meta_parts = []
    meta_raw = s.get("meta") or s.get("meta_line")
    if meta_raw:
        meta_parts.extend([str(x) for x in meta_raw] if isinstance(meta_raw, list) else [str(meta_raw)])
    else:
        srcs = s.get("sources") or []
        if srcs:
            src_lbl = "来源：" if str(lang).lower().startswith("zh") else "Source: "
            meta_parts.append(src_lbl + " · ".join(sanitize_visible_source_for_lang(str(x), lang) for x in srcs[:2]))
    meta_txt = "   |   ".join(meta_parts) if meta_parts else ""

    meta_h = round(44.0 * sy, 1)
    meta_y = round(bot_limit - meta_h, 1)

    # Left vertical brand accent rail (always strictly inside safe canvas)
    rail_y = top_base
    rail_h = max(80.0, bot_limit - rail_y)
    add_rect(sp_tree, [20.0 if W < 820.0 else 34.0, rail_y, 5.5, rail_h], fill_hex=pal["accent1"], name="CoverAccentRail")

    kicker = str(s.get("kicker") or s.get("venue") or "ACADEMIC PRESENTATION").strip()
    kicker_y = round(top_base + 4.0, 1)
    kicker_h = max(18.0, round(24.0 * sy, 1))
    kicker_pt = max(8.5, round(10.0 * sy, 1))
    kw = min(uw * 0.65, max(110.0, _vis_units(kicker) * kicker_pt + 26.0))
    add_pill_badge(sp_tree, mx, kicker_y, kw, kicker_h, kicker, pal["accent1"], pal["pill_fg"], pal, pt=kicker_pt)

    title_txt = str(s.get("title") or "")
    is_cjk_cov = _has_cjk(title_txt)
    title_y = round(kicker_y + kicker_h + 14.0 * sy, 1)
    title_h = round((106.0 if is_cjk_cov else 98.0) * sy, 1)
    tbox = [mx, title_y, uw, title_h]
    tpt = fit_pt_no_orphan(
        [title_txt], uw, title_h,
        start_pt=round(31.0 * sy, 1), min_pt=max(16.0, round((18.5 if is_cjk_cov else 22.0) * sy, 1)),
        line_mult=1.52 if is_cjk_cov else 1.22, pad_x=6.0, pad_y=4.0, max_step_down=6.0,
    )
    add_rich_textbox(
        sp_tree, tbox, [title_txt], pt=tpt, color_hex=pal["title_fg"], pal=pal,
        bold=True, align="l", anchor="ctr", pad_lr=2.0, pad_tb=2.0,
        line_spc_pct=104000 if is_cjk_cov else 114000, spc_after_pt=0.0,
        ph_slot=title_slot, name="CoverTitle",
    )
    records.append({"role": "title", "box": tbox, "idx": title_slot["idx"] if title_slot else None, "pt": tpt})

    rule_y = round(title_y + title_h + 6.0 * sy, 1)
    add_rect(sp_tree, [mx, rule_y, 96.0, 3.0], fill_hex=pal["accent2"], name="CoverRule")

    # Subtitle / Core Claim
    sub_lines = []
    if s.get("subtitle"):
        sub_lines.append(str(s["subtitle"]))
    elif s.get("claim"):
        sub_lines.append(str(s["claim"]))
    for b in (s.get("bullets") or s.get("body") or []):
        bs = str(b).strip()
        if bs and bs not in sub_lines:
            sub_lines.append(bs)
    sub_lines = sub_lines[:3]

    kpis = s.get("kpis") or []
    kpi_h = round(96.0 * sy, 1)
    kpi_gap = round(18.0 * sy, 1)
    kpi_y = round((meta_y - kpi_gap - kpi_h) if meta_txt else (bot_limit - kpi_h), 1)

    sub_y = round(rule_y + 14.0 * sy, 1)
    if kpis:
        sub_h = max(44.0, round(kpi_y - round(10.0 * sy, 1) - sub_y, 1))
    else:
        sub_limit = (meta_y - round(14.0 * sy, 1)) if meta_txt else bot_limit
        sub_h = max(60.0, min(round(130.0 * sy, 1), round(sub_limit - sub_y, 1)))
    sbox = [mx, sub_y, uw, sub_h]
    is_cjk_sub = _has_cjk(sub_lines)
    spt = fit_pt_no_orphan(
        sub_lines or [" "], uw, sub_h,
        start_pt=round(15.5 * sy, 1) if sy < 0.95 else 15.5,
        min_pt=max(9.5, round((11.0 if is_cjk_sub else 12.0) * sy, 1)),
        line_mult=1.52 if is_cjk_sub else 1.28, pad_x=6.0, pad_y=4.0,
    )
    if sub_lines:
        add_rich_textbox(
            sp_tree, sbox, sub_lines, pt=spt, color_hex=pal["body_fg"], pal=pal,
            bold=False, align="l", anchor="t", bold_leadin=True, leadin_color=pal["accent1"],
            pad_lr=2.0, pad_tb=2.0, line_spc_pct=108000 if is_cjk_sub else 118000,
            spc_after_pt=round(6.0 * sy, 1), ph_slot=sub_slot, name="CoverSubtitle",
        )
        records.append({"role": "subtitle", "box": sbox, "idx": sub_slot["idx"] if sub_slot else None, "pt": spt})

    if kpis:
        draw_kpi_strip(sp_tree, [mx, kpi_y, uw, kpi_h], kpis, pal, records)

    # Bottom structured metadata card
    if meta_txt:
        mbox = [mx, meta_y, uw, meta_h]
        add_rect(sp_tree, mbox, fill_hex=pal["banner_bg"], border_hex=pal["banner_border"], border_pt=0.75, prst="roundRect", radius=12000, name="CoverMetaCard")
        inner_mh = max(20.0, meta_h - 6.0)
        mpt = fit_pt([meta_txt], uw - 24.0, inner_mh, start_pt=max(9.5, round(11.5 * sy, 1)), min_pt=8.0, line_mult=1.18, pad_x=6.0, pad_y=2.0)
        add_rich_textbox(
            sp_tree, [mx + 12.0, meta_y + 3.0, uw - 24.0, inner_mh], [meta_txt], pt=mpt, color_hex=pal["muted_fg"], pal=pal,
            bold=False, align="l", anchor="ctr", pad_lr=2.0, pad_tb=1.0, spc_after_pt=0.0, name="CoverMetaText",
        )
        records.append({"role": "cover_meta", "box": mbox, "pt": mpt})


def compose_component_slide(
    z: dict[str, bytes],
    meta: dict[str, Any],
    slide_path: str,
    s: dict[str, Any],
    page_idx: int,
    total_slides: int,
    cfg: dict[str, Any],
    base: Path,
    old_z: dict[str, bytes],
    add_picture_fn: Any,
    image_size_fn: Any,
    choose_layout_fn: Any,
    link_fn: Any,
    tree_fn: Any,
    nvshape_fn: Any,
    textbox_fn: Any,
) -> tuple[X.Element, X.Element, X.Element, dict[str, Any]]:
    """Compose one high-density academic slide using native OOXML components while inheriting target master/layout."""
    W, H = meta["size_pt"]
    flags: list[str] = []
    advisories: list[str] = []
    records: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    tables_meta: list[dict[str, Any]] = []

    ltype = str(s.get("layout_type") or s.get("role") or ("cover" if page_idx == 1 else "auto")).lower().strip()
    is_cover = (ltype == "cover") or (page_idx == 1 and ltype in ("auto", "title"))

    # Normalize visuals / figures
    visuals = []
    for v in (s.get("visuals") or []) + (s.get("figures") or []):
        if isinstance(v, str):
            visuals.append({"file": v, "caption": "", "source": ""})
        elif isinstance(v, dict):
            visuals.append(dict(v))
    table_spec = None
    if s.get("table") and not any("table" in v for v in visuals):
        table_spec = normalize_table_spec(s["table"], s)
    else:
        for v in visuals:
            if "table" in v:
                table_spec = normalize_table_spec(v, s)
                break
        visuals = [v for v in visuals if "table" not in v]

    # Pick genuine template slideLayout (preserving 100% master/layout/theme SHA-256!)
    l = choose_layout_fn(meta["layouts"], s, is_cover, visuals)
    slots = l["slots"]
    theme_ctx = dict(meta.get("masters", {}).get(l["master"], {}))
    if "bg1" in l:
        theme_ctx["bg1"] = l["bg1"]
    if "is_dark" in l:
        theme_ctx["is_dark"] = l["is_dark"]
    pal = derive_palette(theme_ctx, z)
    safe_top, safe_bottom = detect_master_safe_zone(z, l["master"], l["path"], W, H)

    # Optional precision data-chart rendering (verified tabular arrays -> 300 DPI PNG; falls back to native table without matplotlib)
    if isinstance(s.get("chart"), dict) and not visuals:
        chart_png, chart_tbl_fb = render_data_chart_png(s["chart"], pal)
        if chart_png is not None:
            visuals.append({
                "_bytes": chart_png,
                "hint": "data_chart.png",
                "caption": str(s["chart"].get("caption") or s["chart"].get("title") or s.get("title") or "Quantitative chart"),
                "source": str(s["chart"].get("source") or (s.get("sources") or ["Source data"])[0] or "Source data"),
                "visual_type": "experimental_or_quantitative_plot",
                "is_light_bg": True,
            })
        elif chart_tbl_fb is not None and table_spec is None:
            table_spec = chart_tbl_fb
            advisories.append("chart_fallback_to_table: matplotlib unavailable; rendered verified native table instead")

    title_slot = next((a for a in slots if a["type"] in ("title", "ctrTitle")), None)
    sub_slot = next((a for a in slots if a["type"] in ("subTitle", "body", "obj")), None)
    num_slot = next((a for a in slots if a["type"] == "sldNum"), None)

    root, sp_tree = tree_fn("sld")
    rels = X.Element("{http://schemas.openxmlformats.org/package/2006/relationships}Relationships")
    link_fn(rels, slide_path, l["path"], "slideLayout")

    kpis = list(s.get("kpis") or [])
    cards = list(s.get("cards") or [])
    steps = list(s.get("steps") or s.get("flow_steps") or [])
    raw_bullets = list(s.get("bullets") or s.get("body") or [])
    if isinstance(raw_bullets, str):
        raw_bullets = [ln for ln in raw_bullets.splitlines() if ln.strip()]

    lang = str(s.get("language") or cfg.get("language") or "zh").lower()
    is_zh = lang.startswith("zh")

    # Convert loose bullets into clean structured cards if LLM didn't explicitly structure `cards`
    if not is_cover and not cards and not steps and raw_bullets:
        if len(raw_bullets) >= 4 and not visuals and not table_spec:
            mid = (len(raw_bullets) + 1) // 2
            cards = [
                {"title": "核心要点（上）" if is_zh else "Key Points", "bullets": raw_bullets[:mid]},
                {"title": "关键分析与证据（下）" if is_zh else "Analysis & Evidence", "bullets": raw_bullets[mid:]},
            ]
        else:
            cards = [{"title": str(s.get("panel_title") or ("核心要点与定量解读" if is_zh else "Key Quantitative Findings")), "bullets": raw_bullets}]

    mx = 26.0 if W < 820.0 else 40.0
    uw = W - 2 * mx

    if is_cover:
        draw_hero_cover(sp_tree, W, H, s, pal, title_slot, sub_slot, records, lang=lang, safe_top=safe_top, safe_bottom=safe_bottom)
        used_mode = "hero_cover"
    else:
        kicker = str(s.get("kicker") or f"{page_idx:02d} / {total_slides:02d}").strip()
        body_y = draw_slide_header(sp_tree, W, str(s.get("title") or ""), kicker, pal, title_slot, records, safe_top=safe_top)

        takeaway_h = 40.0 if H >= 460.0 else 34.0
        default_ty = H - (86.0 if H >= 460.0 else 66.0)
        takeaway_y = min(default_ty, safe_bottom - takeaway_h - 6.0)
        avail_h = max(120.0, takeaway_y - 10.0 - body_y)

        # Optional top KPI strip on any content slide
        if kpis and (cards or steps or visuals or table_spec):
            kpi_h = min(94.0, avail_h * 0.29)
            draw_kpi_strip(sp_tree, [mx, body_y, uw, kpi_h], kpis, pal, records)
            body_y += kpi_h + 10.0
            avail_h = max(100.0, takeaway_y - 10.0 - body_y)

        # Optional compact top process flow strip when combined with figures or tables on the same slide
        if steps and (visuals or table_spec):
            fh_top = min(115.0, max(82.0, avail_h * 0.30))
            draw_process_flow(sp_tree, [mx, body_y, uw, fh_top], steps, pal, records, auto_snug=False)
            body_y += fh_top + 8.0
            avail_h = max(90.0, takeaway_y - 10.0 - body_y)

        def _load_img(v: dict[str, Any]) -> tuple[bytes, str, float, bool]:
            if "_bytes" in v and isinstance(v["_bytes"], (bytes, bytearray)):
                b = bytes(v["_bytes"])
                hint = str(v.get("hint") or "chart.png")
            elif "part" in v and v["part"] in old_z:
                b = old_z[v["part"]]
                hint = v["part"]
            else:
                fp = Path(v["file"])
                if not fp.is_absolute():
                    fp = (base / fp).resolve()
                b = fp.read_bytes()
                hint = str(fp)
            if isinstance(v.get("crop_frac"), (list, tuple)) and len(v["crop_frac"]) == 4:
                b = crop_image_bytes(b, list(v["crop_frac"]))
                hint = "cropped.png"
            _, iw, ih = image_size_fn(b, hint=hint)
            ar = iw / max(1, ih)
            is_lbg = bool(v.get("is_light_bg", True))
            return b, hint, ar, is_lbg

        def _fig_caption(v: dict[str, Any]) -> str:
            cap = sanitize_visible_source_for_lang(str(v.get("caption") or "").strip(), lang)
            vt = str(v.get("visual_type") or "").strip().lower()
            if vt == "schematic_or_diagram" and cap and not re.search(r"schematic|diagram|示意|架构|流程", cap, re.I):
                tag_s = "[示意图] " if is_zh else "[Schematic] "
                return tag_s + cap
            return cap

        def _draw_tbl(tbox: list[float]) -> None:
            t_cap_vis = sanitize_visible_source_for_lang(str(table_spec.get("caption", "")), lang)
            tmeta = draw_styled_table(
                sp_tree, tbox, table_spec["rows"], pal, records,
                table_spec.get("highlight_rows"), table_spec.get("baseline_rows"),
                t_cap_vis, source=table_spec.get("source", ""),
            )
            if tmeta.get("overflow"):
                advisories.append(
                    f"compact_table_density: estimated {tmeta.get('est_height_pt')}pt vs box {tmeta.get('box_height_pt')}pt "
                    f"({tmeta.get('rows')}x{tmeta.get('cols')} at {tmeta.get('pt')}pt)"
                )
            tables_meta.append(tmeta)

        # Route to best visual component layout (ZERO silent dropping of any figure, table, or card!)
        if len(visuals) >= 2:
            n_v = len(visuals)
            used_mode = "multi_figures_combo" if (table_spec and cards) else ("two_figures" if n_v == 2 else "multi_figures")
            has_bot = bool(cards or table_spec)
            if table_spec:
                n_tr_m = len(table_spec.get("rows") or [])
                need_bot = min(avail_h * 0.58, max(avail_h * (0.44 if cards else 0.34), n_tr_m * 19.0 + 30.0))
                fig_h = max(avail_h * 0.38, avail_h - need_bot - 8.0)
            else:
                fig_h = avail_h * (0.66 if has_bot else 1.0)
            gap = 12.0 if n_v > 2 else 14.0
            fw = (uw - gap * (n_v - 1)) / float(n_v)
            for j, v in enumerate(visuals):
                b, hint, _, is_lbg = _load_img(v)
                pinfo = draw_framed_figure(
                    sp_tree, [mx + j * (fw + gap), body_y, fw, fig_h], b, hint, _fig_caption(v),
                    pal, z, rels, slide_path, add_picture_fn, image_size_fn, flags, records, is_light_bg=is_lbg, role_name=f"figure_{j+1}",
                )
                images.append(dict(pinfo, visual_index=j))
            if has_bot:
                bot_y = body_y + fig_h + 8.0
                bot_h = max(72.0, avail_h - fig_h - 8.0)
                if table_spec and cards:
                    tw_b = (uw - 12.0) * 0.56
                    cw_b = (uw - 12.0) * 0.44
                    _draw_tbl([mx, bot_y, tw_b, bot_h])
                    draw_cards_grid(sp_tree, [mx + tw_b + 12.0, bot_y, cw_b, bot_h], cards, pal, records, cols=1 if len(cards) <= 2 else 2, accent_side="left", compact=True)
                elif table_spec:
                    _draw_tbl([mx, bot_y, uw, bot_h])
                else:
                    draw_cards_grid(sp_tree, [mx, bot_y, uw, bot_h], cards, pal, records, cols=min(3, len(cards)), accent_side="left", compact=True)
        elif len(visuals) == 1:
            v = visuals[0]
            b, hint, ar, is_lbg = _load_img(v)
            # Geometry maximization:
            # - Only ultra-wide figures (AR >= 2.35) go full-width TOP hero
            # - Medium-wide / multi-panel figures go WIDE SIDE-SPLIT
            # - When BOTH table_spec AND cards are declared alongside a figure, render ALL THREE cleanly (ZERO silent drop!)
            if ar >= 2.35 and (cards or table_spec):
                used_mode = "figure_top_table_cards" if (table_spec and cards) else "figure_top_wide"
                max_card_bullets = max((len(c.get("bullets") or c.get("points") or []) for c in cards), default=2)
                top_cap = 0.54 if (table_spec and cards) else (0.66 if max_card_bullets >= 3 else 0.70)
                top_h = min(avail_h * top_cap, max(165.0 if (table_spec and cards) else 210.0, uw / max(2.1, ar) + 28.0))
                pinfo = draw_framed_figure(
                    sp_tree, [mx, body_y, uw, top_h], b, hint, _fig_caption(v),
                    pal, z, rels, slide_path, add_picture_fn, image_size_fn, flags, records, is_light_bg=is_lbg, role_name="figure_1",
                )
                images.append(dict(pinfo, visual_index=0))
                bot_y = body_y + top_h + 7.0
                bot_h = max(72.0, takeaway_y - 9.0 - bot_y)
                if table_spec and cards:
                    tw_b = (uw - 12.0) * 0.56
                    cw_b = (uw - 12.0) * 0.44
                    _draw_tbl([mx, bot_y, tw_b, bot_h])
                    draw_cards_grid(sp_tree, [mx + tw_b + 12.0, bot_y, cw_b, bot_h], cards, pal, records, cols=1 if len(cards) <= 2 else 2, accent_side="left", compact=True)
                elif table_spec:
                    _draw_tbl([mx, bot_y, uw, bot_h])
                elif cards:
                    draw_cards_grid(sp_tree, [mx, bot_y, uw, bot_h], cards, pal, records, cols=min(3, len(cards)), accent_side="left", compact=True)
            elif cards or table_spec:
                fig_left = str(s.get("figure_side", "right")).lower() == "left"
                gap = 12.0
                if table_spec and cards:
                    n_trows = len(table_spec.get("rows") or [])
                    fig_frac_3 = 0.44 if W < 820.0 else 0.48
                    fig_w = (uw - gap) * fig_frac_3
                    side_w = (uw - gap) * (1.0 - fig_frac_3)
                    fx = mx if fig_left else (mx + side_w + gap)
                    sx = (mx + fig_w + gap) if fig_left else mx
                    if len(cards) >= 3:
                        # 3+ cards with figure + table: full-width bottom cards strip prevents 2-row crushing!
                        used_mode = "figure_table_top_cards_bottom"
                        top_h_3 = min(avail_h * 0.64, max(avail_h * 0.52, n_trows * 21.0 + 34.0))
                        pinfo = draw_framed_figure(
                            sp_tree, [fx, body_y, fig_w, top_h_3], b, hint, _fig_caption(v),
                            pal, z, rels, slide_path, add_picture_fn, image_size_fn, flags, records, is_light_bg=is_lbg, role_name="figure_1",
                        )
                        images.append(dict(pinfo, visual_index=0))
                        _draw_tbl([sx, body_y, side_w, top_h_3])
                        draw_cards_grid(
                            sp_tree, [mx, body_y + top_h_3 + 8.0, uw, max(78.0, avail_h - top_h_3 - 8.0)],
                            cards, pal, records, cols=min(3, len(cards)), accent_side="left", compact=True,
                        )
                    else:
                        used_mode = "figure_table_cards_split"
                        pinfo = draw_framed_figure(
                            sp_tree, [fx, body_y, fig_w, avail_h], b, hint, _fig_caption(v),
                            pal, z, rels, slide_path, add_picture_fn, image_size_fn, flags, records, is_light_bg=is_lbg, role_name="figure_1",
                        )
                        images.append(dict(pinfo, visual_index=0))
                        t_max_share = 0.62 if W < 820.0 else 0.68
                        t_share = min(t_max_share, max(0.48, 0.30 + n_trows * 0.055))
                        th_s = avail_h * t_share
                        _draw_tbl([sx, body_y, side_w, th_s])
                        draw_cards_grid(sp_tree, [sx, body_y + th_s + 8.0, side_w, max(60.0, avail_h - th_s - 8.0)], cards, pal, records, cols=min(2, len(cards)), accent_side="left", compact=True)
                else:
                    used_mode = "figure_split"
                    fig_frac = 0.66 if ar >= 1.75 else (0.61 if ar >= 1.15 else 0.55)
                    fig_w = (uw - gap) * fig_frac
                    side_w = (uw - gap) * (1.0 - fig_frac)
                    fx = mx if fig_left else (mx + side_w + gap)
                    sx = (mx + fig_w + gap) if fig_left else mx
                    pinfo = draw_framed_figure(
                        sp_tree, [fx, body_y, fig_w, avail_h], b, hint, _fig_caption(v),
                        pal, z, rels, slide_path, add_picture_fn, image_size_fn, flags, records, is_light_bg=is_lbg, role_name="figure_1",
                    )
                    images.append(dict(pinfo, visual_index=0))
                    if table_spec:
                        _draw_tbl([sx, body_y, side_w, avail_h])
                    else:
                        draw_cards_grid(sp_tree, [sx, body_y, side_w, avail_h], cards, pal, records, cols=1, accent_side="left", compact=len(cards) >= 3)
            else:
                used_mode = "figure_hero"
                pinfo = draw_framed_figure(
                    sp_tree, [mx, body_y, uw, avail_h], b, hint, _fig_caption(v),
                    pal, z, rels, slide_path, add_picture_fn, image_size_fn, flags, records, is_light_bg=is_lbg, role_name="figure_1",
                )
                images.append(dict(pinfo, visual_index=0))
        elif table_spec:
            ncols_t = max((len(r) for r in table_spec["rows"]), default=3)
            if cards and ncols_t >= 5:
                used_mode = "table_top_cards"
                th = avail_h * 0.60
                _draw_tbl([mx, body_y, uw, th])
                draw_cards_grid(sp_tree, [mx, body_y + th + 10.0, uw, avail_h - th - 10.0], cards, pal, records, cols=min(3, len(cards)), accent_side="left", compact=True)
            elif cards:
                used_mode = "table_split"
                gap = 14.0
                tw = (uw - gap) * 0.60
                sw = (uw - gap) * 0.40
                _draw_tbl([mx, body_y, tw, avail_h])
                draw_cards_grid(sp_tree, [mx + tw + gap, body_y, sw, avail_h], cards, pal, records, cols=1, accent_side="left", compact=len(cards) >= 3)
            else:
                used_mode = "table_full"
                _draw_tbl([mx, body_y, uw, avail_h])
        elif steps:
            used_mode = "process_flow"
            if cards:
                fh = avail_h * 0.58
                draw_process_flow(sp_tree, [mx, body_y, uw, fh], steps, pal, records)
                draw_cards_grid(sp_tree, [mx, body_y + fh + 12.0, uw, avail_h - fh - 12.0], cards, pal, records, cols=min(3, len(cards)), accent_side="left", compact=True)
            else:
                draw_process_flow(sp_tree, [mx, body_y, uw, avail_h], steps, pal, records)
        elif cards:
            n_c = len(cards)
            if ltype in ("stacked_rows", "horizontal_rows", "conclusion_rows"):
                used_mode = "stacked_rows_2zone"
                items_b = cards
                gap_b = 12.0 if len(items_b) <= 3 else 8.0
                bh = (avail_h - gap_b * (len(items_b) - 1)) / max(1, len(items_b))
                accents_b = [pal["accent1"], pal["accent2"], pal["accent3"]]
                for idx_b, cb in enumerate(items_b):
                    draw_horizontal_band_card(
                        sp_tree, [mx, body_y + idx_b * (bh + gap_b), uw, bh], cb,
                        accents_b[idx_b % len(accents_b)], pal, records, role_name=f"band_{idx_b+1}",
                    )
            else:
                cols_c = 3 if (ltype == "three_col_cards" or n_c == 3) else (2 if n_c >= 2 else 1)
                used_mode = f"cards_{cols_c}col"
                draw_cards_grid(sp_tree, [mx, body_y, uw, avail_h], cards, pal, records, cols=cols_c, accent_side="top", compact=n_c >= 4, auto_snug=True)
        elif kpis:
            used_mode = "kpi_only"
            draw_kpi_strip(sp_tree, [mx, body_y + 40.0, uw, min(180.0, avail_h - 60.0)], kpis, pal, records)
        else:
            used_mode = "empty_fallback"
            flags.append("underfilled slide: no visual component (cards/kpis/steps/figure/table) supplied")

        # Bottom takeaway bar on every content slide (prioritize primary figure/table evidence, merge same-file pages, ZERO '...' truncation!)
        src_list = [str(x).strip() for x in (s.get("sources") or []) if str(x).strip()]
        prim_srcs: list[str] = [str(v.get("source") or "").strip() for v in visuals if str(v.get("source") or "").strip()]
        if table_spec and str(table_spec.get("source") or "").strip():
            prim_srcs.append(str(table_spec["source"]).strip())
        src_badge = sanitize_visible_source_for_lang(
            compact_source_badge(src_list, primary_sources=prim_srcs, max_chars=112), lang=lang
        )
        claim_txt = str(s.get("takeaway") or s.get("claim") or "").strip()
        if claim_txt:
            draw_takeaway_bar(sp_tree, W, takeaway_y, takeaway_h, claim_txt, src_badge, pal, records, lang=lang)

    # Respect template master sldNum slot geometry when present so slide numbers never collide with bottom-right logos
    use_num_slot = bool(
        num_slot and isinstance(num_slot.get("box"), list) and len(num_slot["box"]) == 4
        and num_slot["box"][2] >= 24.0 and num_slot["box"][3] >= 10.0
        and 0.0 <= num_slot["box"][0] <= W - 20.0 and 0.0 <= num_slot["box"][1] <= H - 8.0
    )
    if use_num_slot:
        nx, ny, nw, nh = [float(v) for v in num_slot["box"]]
        num_w = min(W - 8.0, max(44.0, nw))
        num_h = min(H - 4.0, max(16.0, nh))
        nx = max(4.0, min(nx, W - num_w - 4.0))
        ny = max(2.0, min(ny, H - num_h - 2.0))
        num_box = [nx, ny, num_w, num_h]
        num_cx = nx + num_w / 2.0
        num_align = "r" if num_cx > W * 0.62 else ("l" if num_cx < W * 0.38 else "ctr")
        bound_num_slot = num_slot
    else:
        num_box = [W - 110.0, H - 30.0, 70.0, 20.0]
        num_align = "r"
        bound_num_slot = None
    add_rich_textbox(
        sp_tree, num_box, [f"{page_idx} / {total_slides}"], pt=9.5, color_hex=pal["muted_fg"], pal=pal,
        bold=False, align=num_align, anchor="ctr", pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0,
        ph_slot=bound_num_slot, name="SlideNumber",
    )

    # Compute visual coverage ratio of main body canvas (anti-empty-slide telemetry)
    canvas_area = max(1.0, (W - 80.0) * (H - 160.0))
    body_recs = [r for r in records if r["role"] not in ("title", "takeaway_bar")]
    cov_area = sum(max(0.0, r["box"][2]) * max(0.0, r["box"][3]) for r in body_recs)
    visual_coverage = round(min(1.0, cov_area / canvas_area), 3)
    if not is_cover and visual_coverage < 0.32:
        flags.append(f"underfilled slide: visual_coverage={visual_coverage} < 0.32 (add cards/kpis/steps/figure/table)")

    sources = s.get("sources") or []
    if not sources or not all(isinstance(a, str) and a.strip() for a in sources):
        flags.append("missing page source")
    if not str(s.get("notes") or "").strip():
        flags.append("missing speaker notes")
    if not str(s.get("claim") or "").strip():
        flags.append("missing claim")

    # Speaker notes XML
    claim_lbl = "核心主张：" if is_zh else "Claim: "
    src_note_lbl = "来源：" if is_zh else "Sources: "
    unc_lbl = "局限/不确定性：" if is_zh else "Limitations: "
    notes_txt = "\n".join(
        str(x) for x in [
            s.get("notes", ""),
            f"{claim_lbl}{s.get('claim', '')}" if s.get("claim") else "",
            (src_note_lbl + "; ".join(sources)) if sources else "",
            f"{unc_lbl}{s.get('uncertainty', '')}" if s.get("uncertainty") else "",
        ] if x
    )
    nr, nt = tree_fn("notes")
    nvshape_fn(nt, "sp", "Slide Image", dict(type="sldImg", idx=2))
    _sub(nt[-1], "p:spPr")
    textbox_fn(nt, None, notes_txt.splitlines(), "notes", 12, {}, dict(type="body", idx=cfg.get("notes_idx", 1)), True)

    # Content-completeness integrity audit: ZERO silent dropping of declared figures/tables/cards/steps/kpis/formulas!
    rendered_cards_n = sum(1 for r in records if str(r.get("role") or "").startswith(("card_", "band_")) and not str(r.get("role") or "").endswith("_formula"))
    rendered_steps_n = sum(1 for r in records if str(r.get("role") or "").startswith("flow_step_"))
    rendered_kpis_n = sum(1 for r in records if str(r.get("role") or "").startswith("kpi_"))
    rendered_formulas_n = sum(1 for r in records if str(r.get("role") or "").endswith("_formula"))
    decl_formulas_n = sum(1 for c in cards if isinstance(c, dict) and _cell_str(c.get("formula")))
    decl_counts = {
        "figures": len(visuals),
        "tables": 1 if table_spec else 0,
        "cards": len(cards),
        "steps": len(steps),
        "kpis": len(kpis),
        "formulas": decl_formulas_n,
    }
    rend_counts = {
        "figures": len(images),
        "tables": len(tables_meta),
        "cards": rendered_cards_n,
        "steps": rendered_steps_n,
        "kpis": rendered_kpis_n,
        "formulas": rendered_formulas_n,
    }
    completeness_ok = all(rend_counts[k] == decl_counts[k] for k in decl_counts)
    if not completeness_ok:
        flags.append(f"content dropped during layout: declared={decl_counts} rendered={rend_counts}")

    # Generated-object canvas bounds check across shapes, pictures, and tables (prevents off-canvas spill on 720x405 templates)
    oob_shapes: list[str] = []
    for xpath_o, xf_path_o, cnv_path_o, kind_o in (
        ("./p:sp", "./p:spPr/a:xfrm", "./p:nvSpPr/p:cNvPr", "shape"),
        ("./p:pic", "./p:spPr/a:xfrm", "./p:nvPicPr/p:cNvPr", "pic"),
        ("./p:graphicFrame", "./p:xfrm", "./p:nvGraphicFramePr/p:cNvPr", "graphicFrame"),
    ):
        for el_o in sp_tree.findall(xpath_o, NS):
            xf_el = el_o.find(xf_path_o, NS)
            if xf_el is None:
                continue
            off_el = xf_el.find("a:off", NS)
            ext_el = xf_el.find("a:ext", NS)
            if off_el is None or ext_el is None:
                continue
            sx_r = (int(off_el.get("x", "0")) + int(ext_el.get("cx", "0"))) / EMU
            sy_b = (int(off_el.get("y", "0")) + int(ext_el.get("cy", "0"))) / EMU
            if sy_b > H + 0.5 or sx_r > W + 0.5:
                cnv = el_o.find(cnv_path_o, NS)
                sname = cnv.get("name", kind_o) if cnv is not None else kind_o
                oob_shapes.append(f"{sname}(x2={sx_r:.1f},y2={sy_b:.1f})")
    if oob_shapes:
        flags.append(f"generated shapes out of bounds ({W:.0f}x{H:.0f}pt): {', '.join(oob_shapes[:5])}")

    rec = dict(
        page=page_idx,
        layout=l["path"],
        layout_name=l["name"],
        master=l["master"],
        theme_mode="dark" if pal["is_dark"] else "light",
        footer_mode="takeaway_bar_plus_slide_number",
        visual_layout_mode=used_mode,
        visual_coverage=visual_coverage,
        content_completeness={"declared": decl_counts, "rendered": rend_counts, "ok": completeness_ok},
        elements=records,
        images=images,
        flags=list(dict.fromkeys(flags)),
        advisories=list(dict.fromkeys(advisories)),
        **{
            k: (normalize_sci_text(s[k]) if k == "title" else s[k])
            for k in (
                "title", "body", "bullets", "claim", "takeaway", "notes", "notes_structured",
                "sources", "uncertainty", "changes", "from", "seconds", "role", "layout_type",
                "narrative_stage", "attribution", "evidence",
            )
            if k in s
        },
    )
    if visuals:
        rec["visuals"] = [{vk: vv for vk, vv in v.items() if vk != "_bytes"} for v in visuals]
    if table_spec:
        rec["tables"] = tables_meta
    return root, rels, nr, rec
