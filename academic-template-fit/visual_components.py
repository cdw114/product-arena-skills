#!/usr/bin/env python3
"""visual_components.py — Pure-stdlib OOXML Publication-Grade Visual Component Engine (v5).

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
import sys
import xml.etree.ElementTree as X
from pathlib import Path
from typing import Any

_FONT_CACHE: tuple[str, str, float] | None = None


def _detect_container_fonts() -> tuple[str, str, float]:
    """Detect actually installed sans-serif Latin + CJK fonts so Linux LibreOffice never suffers unexpected font-substitution overflow.
    Returns (font_latin, font_ea, width_safety_mult)."""
    global _FONT_CACHE
    if _FONT_CACHE is not None:
        return _FONT_CACHE
    if sys.platform == "win32":
        _FONT_CACHE = ("Calibri", "Microsoft YaHei", 1.0)
        return _FONT_CACHE
    fc = shutil.which("fc-list")
    if not fc:
        _FONT_CACHE = ("DejaVu Sans", "Noto Sans CJK SC", 1.08)
        return _FONT_CACHE
    try:
        out = subprocess.check_output([fc, ":", "family"], text=True, encoding="utf-8", errors="replace", timeout=5)
        fams = {p.strip().lower(): p.strip() for ln in out.splitlines() for p in ln.split(",") if p.strip()}
    except Exception:
        fams = {}

    latin_order = [
        ("Carlito", 1.00),
        ("Calibri", 1.00),
        ("Liberation Sans", 1.04),
        ("Noto Sans", 1.05),
        ("Arial", 1.04),
        ("DejaVu Sans", 1.12),
    ]
    ea_order = [
        ("Noto Sans CJK SC", 1.02),
        ("Source Han Sans SC", 1.02),
        ("Microsoft YaHei", 1.00),
        ("WenQuanYi Zen Hei", 1.06),
        ("WenQuanYi Micro Hei", 1.06),
        ("Droid Sans Fallback", 1.06),
    ]
    chosen_lat, w_lat = "DejaVu Sans", 1.10
    for name, w in latin_order:
        if name.lower() in fams:
            chosen_lat, w_lat = fams[name.lower()], w
            break
    chosen_ea, w_ea = "Noto Sans CJK SC", 1.04
    for name, w in ea_order:
        if name.lower() in fams:
            chosen_ea, w_ea = fams[name.lower()], w
            break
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
            "table_base_bg": "E2E8F0",
            "table_hi_bg": "FEF3C7",
            "table_border": "CBD5E1",
            "fig_frame_bg": "FFFFFF",
            "fig_frame_border": "CBD5E1",
            "font_latin": _detect_container_fonts()[0],
            "font_ea": _detect_container_fonts()[1],
            "font_width_mult": _detect_container_fonts()[2],
        }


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
    used = {int(e.get("id", "0")) for e in sp_tree.findall(".//p:cNvPr", NS) if str(e.get("id", "")).isdigit()}
    n = 10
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


_SCI_SUB_MAP = {
    "CO2": "CO₂", "H2O": "H₂O", "D2O": "D₂O", "H2": "H₂", "D2": "D₂",
    "O2": "O₂", "N2": "N₂", "CH4": "CH₄", "NH3": "NH₃", "NH2": "NH₂",
    "M-N4": "M–N₄", "M–N4": "M–N₄",
}


def normalize_sci_text(text: str) -> str:
    """Apply consistent scientific subscripts/superscripts & symbols without altering math structure."""
    s = str(text or "")
    # Chemical & clinical formulas as clean Unicode subscripts
    s = re.sub(r"\bCO2(?=RR|\b|[^0-9])", "CO₂", s)
    s = re.sub(r"(?:\b|(?<=[\dx·•]))H2O2\b", "H₂O₂", s)
    s = re.sub(r"(?:\b|(?<=[\dx·•]))H2O\b", "H₂O", s)
    s = re.sub(r"(?:\b|(?<=[\dx·•]))D2O\b", "D₂O", s)
    s = re.sub(r"\bH2\b", "H₂", s)
    s = re.sub(r"\bD2\b", "D₂", s)
    s = re.sub(r"\bO2\b", "O₂", s)
    s = re.sub(r"\bN2\b", "N₂", s)
    s = re.sub(r"\bSpO2\b", "SpO₂", s)
    s = re.sub(r"\bCH4\b", "CH₄", s)
    s = re.sub(r"\bNH3\b", "NH₃", s)
    s = re.sub(r"\bHNO3\b", "HNO₃", s)
    s = re.sub(r"\bH2SO4\b", "H₂SO₄", s)
    s = re.sub(r"\bZrOCl2\b", "ZrOCl₂", s)
    s = re.sub(r"\bRuCl3\b", "RuCl₃", s)
    s = re.sub(r"\bM[-–]N4\b", "M–N₄", s)
    # Clean scientific exponents (cm^-2, s^-1, 10^-9)
    sup_tbl = str.maketrans("0123456789+-n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ⁿ")
    s = re.sub(r"(cm|s|mol|m|L|10)\^(-?\d+)", lambda m: m.group(1) + m.group(2).translate(sup_tbl), s)
    return s


def _has_orphan_last_line(text: str, box_w: float, pt: float, pad_x: float = 8.0, bold: bool = True) -> bool:
    """Detect awkward 1-4 character CJK orphan trailing wrap on titles/subtitles."""
    usable_w = max(24.0, box_w - pad_x)
    # PowerPoint Microsoft YaHei Bold actual CJK glyph advance is ~1.02*pt; _vis_units uses 1.14 -> eff_w ≈ u * pt * 0.92
    eff_w = _vis_units(text) * pt * (0.93 if bold else 0.88)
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


def compact_source_badge(sources: list[str], max_chars: int = 64) -> str:
    """Keep all page numbers and Fig./Table/Eq. locators completely intact with ZERO '...' truncation."""
    parts: list[str] = []
    for raw in sources:
        s = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not s:
            continue
        # Strip repeated filename prefixes (paper.pdf / manuscript.pdf) for concise corner badge
        s = re.sub(r"^(?:paper|manuscript|source|article)\.pdf\s*", "", s, flags=re.IGNORECASE)
        # Keep key locators (p.X, Fig. Y, Table Z, Eq. W), trim verbose Chinese prose inside parentheses if needed
        m_loc = re.findall(r"(?:pp?\.?\s*\d+(?:\s*[-–]\s*\d+)?|Fig\.?\s*\d+[A-Za-z0-9\-–]*|Table\s*\d+[A-Za-z0-9\-–]*|Eq\.?\s*\(?\d+(?:\s*[-–]\s*\d+)?\)?|SI\s*Figs?\.?\s*\d+[-–\d]*)", s, flags=re.IGNORECASE)
        if len(s) > 28 and m_loc:
            dedup_loc = list(dict.fromkeys(m_loc))
            s = " ".join(dedup_loc)
        if s and s not in parts:
            parts.append(s)
    joined = "; ".join(parts)
    if len(joined) > max_chars and len(parts) > 1:
        # Compact further by stripping duplicate "p." labels while keeping every locator readable
        out = []
        cur = 0
        for p in parts:
            add = ("; " if out else "") + p
            if cur + len(add) <= max_chars:
                out.append(p)
                cur += len(add)
        joined = "; ".join(out) if out else parts[0][:max_chars]
    return ("Source: " + joined) if joined else ""


_INLINE_SUBSUP_RE = re.compile(
    r"([A-Za-z]+)_([A-Za-z0-9,\+\-]{1,4})\b"
    r"|(\b[A-Za-z0-9\)]+)\^([A-Za-z0-9\+\-]{1,3})"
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
            # Native OOXML subscript (e.g. j_H -> j with subscript H, TOF_CO -> TOF with subscript CO)
            _append_xml_run(p_el, m.group(1), pt, color_hex, pal, bold=bold)
            _append_xml_run(p_el, m.group(2), max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=-25000)
        else:
            # Native OOXML superscript (e.g. Z^n -> Z with superscript n)
            _append_xml_run(p_el, m.group(3), pt, color_hex, pal, bold=bold)
            _append_xml_run(p_el, m.group(4), max(7.5, pt * 0.84), color_hex, pal, bold=bold, baseline=30000)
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
    line_spc_pct: int = 122000,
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

    for raw in lines:
        s = str(raw or "").strip()
        if not s:
            continue
        # Strip redundant leading markdown bullet symbols
        s = re.sub(r"^[•\-▪▸\*]\s+", "", s)
        p = _sub(tb, "a:p")
        pPr = _sub(p, "a:pPr", algn=align)
        _sub(_sub(pPr, "a:lnSpc"), "a:spcPct", val=line_spc_pct)
        if spc_after_pt > 0:
            _sub(_sub(pPr, "a:spcAft"), "a:spcPts", val=round(spc_after_pt * 100))
        if bullet:
            _add_run(p, "▸ ", max(9.0, pt - 0.5), bullet_color or pal["accent1"], pal, bold=True)

        if bold_leadin and not bold:
            # Match Chinese fullwidth '：' or ASCII ': ' (requiring whitespace so ratios like 1:20, ZrOCl2:BA, HNO3:HCl never split)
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
    add_rich_textbox(
        sp_tree, [x, y, w, h], [text], pt=pt, color_hex=fg_hex, pal=pal,
        bold=True, align="ctr", anchor="ctr", pad_lr=4.0, pad_tb=1.0, spc_after_pt=0.0, name="PillText",
    )


def draw_slide_header(
    sp_tree: X.Element,
    W: float,
    title_text: str,
    kicker: str,
    pal: dict[str, Any],
    title_slot: dict[str, Any] | None,
    records: list[dict[str, Any]],
) -> float:
    """Render crisp academic header: kicker badge + full-width bold title + accent rule. Adapts cleanly to 16:9 and 4:3."""
    mx = 26.0 if W < 820.0 else 40.0
    uw = W - 2 * mx
    if kicker:
        kw = min(uw * 0.48, max(90.0, _vis_units(kicker) * 9.5 + 26.0))
        add_pill_badge(sp_tree, mx, 16.0, kw, 19.0, kicker, pal["banner_bg"], pal["accent1"], pal, pt=9.5)
        ty, th = 38.0, 38.0
    else:
        ty, th = 22.0, 44.0

    tbox = [mx, ty, uw, th]
    tpt = fit_pt_no_orphan([title_text], uw, th, start_pt=23.5, min_pt=17.0, line_mult=1.18, pad_x=6.0, pad_y=2.0)
    add_rich_textbox(
        sp_tree, tbox, [title_text], pt=tpt, color_hex=pal["title_fg"], pal=pal,
        bold=True, align="l", anchor="ctr", pad_lr=2.0, pad_tb=1.0, spc_after_pt=0.0,
        ph_slot=title_slot, name="SlideTitle",
    )
    records.append({"role": "title", "box": tbox, "idx": title_slot["idx"] if title_slot else None, "pt": tpt})

    rule_y = ty + th + 3.0
    add_rect(sp_tree, [mx, rule_y, uw, 1.2], fill_hex=pal["card_border"], name="HeaderRule")
    add_rect(sp_tree, [mx, rule_y, 72.0, 2.2], fill_hex=pal["accent1"], name="HeaderAccentBar")
    return rule_y + 10.0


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

    max_src_w = min(200.0, uw * 0.30) if W < 820.0 else 290.0
    src_w = min(max_src_w, max(120.0, _vis_units(source_text) * 9.2 + 20.0)) if source_text else 0.0
    claim_x = mx + 10.0 + pill_w + 10.0
    claim_w = max(120.0, uw - (pill_w + 26.0) - (src_w + 12.0 if src_w else 6.0))
    cpt = fit_pt([claim_text], claim_w, h - 4.0, start_pt=12.0, min_pt=9.5, line_mult=1.18, pad_x=4.0, pad_y=2.0)
    add_rich_textbox(
        sp_tree, [claim_x, y + 2.0, claim_w, h - 4.0], [claim_text], pt=cpt, color_hex=pal["title_fg"], pal=pal,
        bold=True, align="l", anchor="ctr", pad_lr=2.0, pad_tb=1.0, spc_after_pt=0.0, name="TakeawayClaim",
    )
    if src_w > 0:
        src_x = mx + uw - src_w - 8.0
        # Never truncate with ugly '...' — compact_source_badge already keeps full page/Fig/Table locators clean!
        spt = fit_pt([source_text], src_w, h - 4.0, start_pt=9.8, min_pt=8.4, line_mult=1.15, pad_x=4.0, pad_y=2.0)
        add_rich_textbox(
            sp_tree, [src_x, y + 2.0, src_w, h - 4.0], [source_text], pt=spt, color_hex=pal["muted_fg"], pal=pal,
            bold=False, align="r", anchor="ctr", pad_lr=2.0, pad_tb=1.0, spc_after_pt=0.0, name="TakeawaySource",
        )
    records.append({"role": "takeaway_bar", "box": bar_box, "pt": cpt})


def draw_kpi_strip(
    sp_tree: X.Element,
    box: list[float],
    kpis: list[dict[str, Any]],
    pal: dict[str, Any],
    records: list[dict[str, Any]],
) -> None:
    """Horizontal strip of 2-4 crisp quantitative KPI highlight cards."""
    if not kpis:
        return
    items = kpis[:4]
    x, y, w, h = box
    gap = 12.0
    cw = (w - gap * (len(items) - 1)) / len(items)
    accents = [pal["accent1"], pal["accent2"], pal["accent3"], pal["accent1"]]

    for idx, k in enumerate(items):
        cx = x + idx * (cw + gap)
        ac = accents[idx % len(accents)]
        cbox = [cx, y, cw, h]
        add_rect(sp_tree, cbox, fill_hex=pal["card_bg"], border_hex=pal["card_border"], border_pt=0.85, prst="roundRect", radius=5000, name=f"KpiCard{idx+1}")
        add_rect(sp_tree, [cx + 6.0, y + 1.5, max(10.0, cw - 12.0), 3.2], fill_hex=ac, name=f"KpiBar{idx+1}")

        val_txt = str(k.get("value") or k.get("metric") or "")
        lbl_txt = str(k.get("label") or k.get("title") or "")
        sub_txt = str(k.get("sub") or k.get("delta") or k.get("detail") or "")

        vh = h * 0.44
        lh = h * 0.24
        sh = h * 0.24
        vpt = fit_pt([val_txt], cw - 16.0, vh, start_pt=24.0, min_pt=14.0, line_mult=1.1, pad_x=4.0, pad_y=2.0)
        lpt = fit_pt([lbl_txt], cw - 16.0, lh, start_pt=11.5, min_pt=9.0, line_mult=1.15, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [cx + 8.0, y + 7.0, cw - 16.0, vh], [val_txt], pt=vpt, color_hex=ac, pal=pal,
            bold=True, align="l", anchor="ctr", pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0, name=f"KpiVal{idx+1}",
        )
        add_rich_textbox(
            sp_tree, [cx + 8.0, y + 7.0 + vh, cw - 16.0, lh], [lbl_txt], pt=lpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="t", pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0, name=f"KpiLbl{idx+1}",
        )
        if sub_txt:
            spt = fit_pt([sub_txt], cw - 16.0, sh, start_pt=10.0, min_pt=8.0, line_mult=1.15, pad_x=4.0, pad_y=0.0)
            add_rich_textbox(
                sp_tree, [cx + 8.0, y + 7.0 + vh + lh, cw - 16.0, sh], [sub_txt], pt=spt, color_hex=pal["muted_fg"], pal=pal,
                bold=False, align="l", anchor="t", pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0, name=f"KpiSub{idx+1}",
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
    if inline_tag_hdr:
        tag_h = 16.0
        tw = min(iw * 0.36, max(44.0, _vis_units(tag_txt) * 8.0 + 14.0))
        add_pill_badge(sp_tree, ix, cur_y + 1.5, tw, tag_h, tag_txt, accent_hex, pal["pill_fg"], pal, pt=8.0)
        hx = ix + tw + 6.0
        hw = max(40.0, iw - tw - 6.0)
        hh = 19.0
        hpt = fit_pt([hdr], hw, hh, start_pt=13.0, min_pt=10.0, line_mult=1.15, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [hx, cur_y, hw, hh], [hdr], pt=hpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="ctr", pad_lr=1.0, pad_tb=0.0, spc_after_pt=0.0, name=f"{role_name}_hdr",
        )
        cur_y += hh + 2.5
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
            hpt = fit_pt([hdr], iw, hh, start_pt=13.5 if compact else 15.5, min_pt=10.5, line_mult=1.15, pad_x=4.0, pad_y=1.0)
            add_rich_textbox(
                sp_tree, [ix, cur_y, iw, hh], [hdr], pt=hpt, color_hex=pal["title_fg"], pal=pal,
                bold=True, align="l", anchor="ctr", pad_lr=1.0, pad_tb=0.0, spc_after_pt=0.0, name=f"{role_name}_hdr",
            )
            cur_y += hh + 2.0
            add_rect(sp_tree, [ix, cur_y, iw, 0.75], fill_hex=pal["card_border"], name=f"{role_name}_sep")
            cur_y += 4.0

    # Dedicated highlighted formula pill on its own line (never buried inside cramped bullets!)
    if formula_txt:
        fh = 24.0 if compact else 28.0
        add_rect(sp_tree, [ix, cur_y, iw, fh], fill_hex=pal["banner_bg"], border_hex=pal["banner_border"], border_pt=0.6, prst="roundRect", radius=6000, name=f"{role_name}_fbox")
        fpt = fit_pt([formula_txt], iw - 12.0, fh - 4.0, start_pt=13.0 if compact else 14.5, min_pt=10.0, line_mult=1.15, pad_x=4.0, pad_y=2.0)
        add_rich_textbox(
            sp_tree, [ix + 6.0, cur_y + 2.0, iw - 12.0, fh - 4.0], [formula_txt], pt=fpt, color_hex=accent_hex, pal=pal,
            bold=True, align="ctr", anchor="ctr", pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0, name=f"{role_name}_ftxt",
        )
        cur_y += fh + 5.0

    rem_h = max(14.0, (y + h - 6.0) - cur_y)
    if items:
        tight = compact and rem_h < 82.0
        start_b = 11.5 if tight else (12.0 if compact else (14.5 if rem_h >= 150.0 and len(items) <= 3 else 13.5))
        bpt = fit_pt(items, iw, rem_h, start_pt=start_b, min_pt=7.8 if tight else 8.8, line_mult=1.36, pad_x=12.0, pad_y=4.0 if tight else 6.0, bullet_extra=2.0)
        add_rich_textbox(
            sp_tree, [ix, cur_y, iw, rem_h], items, pt=bpt, color_hex=pal["body_fg"], pal=pal,
            bold=False, align="l", anchor="t", bullet=True, bullet_color=accent_hex,
            bold_leadin=True, leadin_color=pal["title_fg"], pad_lr=1.0, pad_tb=1.0,
            line_spc_pct=114000 if tight else (124000 if (not compact and rem_h >= 140.0) else (118000 if compact else 120000)),
            spc_after_pt=1.5 if tight else (2.5 if compact else (6.5 if rem_h >= 140.0 else 4.5)), name=f"{role_name}_body",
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
        n_ln = _est_wrapped_lines(items, iw, pt, pad_x=12.0, bullet_extra=2.0)
        h += n_ln * pt * 1.42 + max(0, len(items) - 1) * 6.5 + 16.0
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
    if tag_txt and hdr:
        tw = min(lw, max(54.0, _vis_units(tag_txt) * 8.5 + 18.0))
        top_blk = max(y + 10.0, y + (h - 54.0) / 2.0)
        add_pill_badge(sp_tree, lx, top_blk, tw, 18.0, tag_txt, accent_hex, pal["pill_fg"], pal, pt=8.5)
        hpt = fit_pt([hdr], lw, 34.0, start_pt=15.0, min_pt=11.5, line_mult=1.18, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [lx, top_blk + 22.0, lw, 34.0], [hdr], pt=hpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="t", pad_lr=1.0, pad_tb=0.0, spc_after_pt=0.0, name=f"{role_name}_hdr",
        )
    elif hdr:
        hpt = fit_pt([hdr], lw, h - 16.0, start_pt=15.5, min_pt=11.5, line_mult=1.2, pad_x=4.0, pad_y=2.0)
        add_rich_textbox(
            sp_tree, [lx, y + 8.0, lw, h - 16.0], [hdr], pt=hpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="ctr", pad_lr=1.0, pad_tb=1.0, spc_after_pt=0.0, name=f"{role_name}_hdr",
        )

    raw_items = card.get("bullets") or card.get("points") or card.get("items") or card.get("body") or []
    if isinstance(raw_items, str):
        raw_items = [ln for ln in raw_items.splitlines() if ln.strip()]
    items = [str(it).strip() for it in raw_items if str(it).strip()]
    rx = div_x + 14.0
    rw = max(80.0, (x + w - 12.0) - rx)
    if items:
        bpt = fit_pt(items, rw, h - 14.0, start_pt=14.0, min_pt=10.0, line_mult=1.32, pad_x=10.0, pad_y=6.0, bullet_extra=2.0)
        add_rich_textbox(
            sp_tree, [rx, y + 7.0, rw, h - 14.0], items, pt=bpt, color_hex=pal["body_fg"], pal=pal,
            bold=False, align="l", anchor="ctr", bullet=True, bullet_color=accent_hex,
            bold_leadin=True, leadin_color=pal["title_fg"], pad_lr=2.0, pad_tb=1.0,
            line_spc_pct=120000, spc_after_pt=4.0, name=f"{role_name}_body",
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

    for idx, st in enumerate(items):
        sx = x + idx * (step_w + arrow_w + 2 * gap)
        ac = accents[idx % len(accents)]
        sbox = [sx, y, step_w, h]
        add_rect(sp_tree, sbox, fill_hex=pal["card_bg"], border_hex=pal["card_border"], border_pt=0.85, prst="roundRect", radius=5000, name=f"FlowStep{idx+1}")
        add_rect(sp_tree, [sx + 6.0, y + 1.5, max(10.0, step_w - 12.0), 3.2], fill_hex=ac, name=f"FlowBar{idx+1}")

        badge_lbl = str(st.get("step") or f"{idx + 1:02d}")
        add_pill_badge(sp_tree, sx + 10.0, y + 11.0, 34.0, 20.0, badge_lbl, ac, pal["pill_fg"], pal, pt=10.0)

        st_title = str(st.get("title") or f"Step {idx+1}")
        th = 28.0
        tpt = fit_pt([st_title], step_w - 20.0, th, start_pt=13.5, min_pt=10.5, line_mult=1.15, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [sx + 10.0, y + 36.0, step_w - 20.0, th], [st_title], pt=tpt, color_hex=pal["title_fg"], pal=pal,
            bold=True, align="l", anchor="ctr", pad_lr=1.0, pad_tb=0.0, spc_after_pt=0.0, name=f"FlowTitle{idx+1}",
        )
        add_rect(sp_tree, [sx + 10.0, y + 66.0, step_w - 20.0, 0.75], fill_hex=pal["card_border"], name=f"FlowSep{idx+1}")

        raw_d = st.get("bullets") or st.get("detail") or st.get("points") or []
        d_lines = [raw_d] if isinstance(raw_d, str) else [str(v) for v in raw_d if str(v).strip()]
        dh = max(20.0, h - 76.0)
        if d_lines:
            dpt = fit_pt(d_lines, step_w - 20.0, dh, start_pt=12.0, min_pt=9.5, line_mult=1.26, pad_x=8.0, pad_y=4.0)
            add_rich_textbox(
                sp_tree, [sx + 10.0, y + 71.0, step_w - 20.0, dh], d_lines, pt=dpt, color_hex=pal["body_fg"], pal=pal,
                bold=False, align="l", anchor="t", bullet=len(d_lines) > 1, bullet_color=ac,
                bold_leadin=True, leadin_color=pal["title_fg"], pad_lr=1.0, pad_tb=1.0, spc_after_pt=3.5, name=f"FlowBody{idx+1}",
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

    hi_list = [int(i) for i in (t_hi_raw or []) if isinstance(i, int) or (isinstance(i, str) and i.strip().lstrip("-").isdigit())]
    base_list = [int(i) for i in (t_base_raw or []) if isinstance(i, int) or (isinstance(i, str) and i.strip().lstrip("-").isdigit())]

    if norm_headers:
        if not already_merged and (not norm_rows or norm_rows[0] != norm_headers):
            norm_rows = [norm_headers] + norm_rows
            hi_list = [i + 1 for i in hi_list if i >= 0]
            base_list = [i + 1 for i in base_list if i >= 0]
        already_merged = True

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
    hi_set = {int(i) for i in (highlight_rows or []) if isinstance(i, int) or str(i).isdigit()}
    base_set = {int(i) for i in (baseline_rows or []) if isinstance(i, int) or str(i).isdigit()}

    # Smart proportional column widths based on content width
    col_weights = []
    for c_i in range(ncols):
        mx_u = max(_vis_units(r[c_i]) for r in clean_rows)
        col_weights.append(max(4.5, min(28.0, mx_u + 2.0)))
    w_sum = sum(col_weights)
    col_ws = [w * (cw / w_sum) for cw in col_weights]

    # Fit readable font size across cells
    wide = ncols >= 6
    pt = 11.5 if not wide else 10.0
    min_pt = 9.0
    while pt > min_pt:
        est_row_h = []
        for r_idx, r in enumerate(clean_rows):
            ml = max(_est_wrapped_lines([r[c_i]], col_ws[c_i], pt, pad_x=8.0) for c_i in range(ncols))
            est_row_h.append(ml * pt * 1.28 + 8.0)
        if sum(est_row_h) <= th:
            break
        pt = round(pt - 0.5, 1)

    row_h = th / max(1, nrows)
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

    pad_lr = round((2.5 if wide else 5.5) * EMU)
    pad_tb = round(3.0 * EMU)
    hdr_contrasts: list[float] = []
    body_contrasts: list[float] = []

    for r_idx, r in enumerate(clean_rows):
        tr = _sub(tbl, "a:tr", h=round(row_h * EMU))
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
            _sub(p, "a:pPr", algn=al)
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
        n_ln = _est_wrapped_lines(cap_lines, w - 8.0, cap_pt, pad_x=4.0)
        cap_h = min(h * 0.24, max(22.0, n_ln * cap_pt * 1.25 + 6.0))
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
        cap_w = max(frame_w, min(w, frame_w + 80.0))
        cap_x = x + (w - cap_w) / 2.0
        cap_y = fy + frame_h + 4.0
        actual_pt = fit_pt(cap_lines, cap_w - 4.0, cap_h, start_pt=cap_pt, min_pt=9.2, line_mult=1.20, pad_x=4.0, pad_y=1.0)
        add_rich_textbox(
            sp_tree, [cap_x + 2.0, cap_y, cap_w - 4.0, cap_h], cap_lines, pt=actual_pt,
            color_hex=pal["muted_fg"], pal=pal, bold=False, align="ctr" if frame_w < w * 0.85 else "l", anchor="t",
            bold_leadin=True, leadin_color=pal["title_fg"], pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0,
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
) -> None:
    """Redesigned academic hero cover: accent rail, badge, full-width bold title, optional KPI strip, metadata panel."""
    mx = 36.0 if W < 820.0 else 52.0
    uw = W - 2 * mx

    # Left vertical brand accent rail (subtle editorial polish)
    add_rect(sp_tree, [20.0 if W < 820.0 else 34.0, 56.0, 5.5, H - 120.0], fill_hex=pal["accent1"], name="CoverAccentRail")

    kicker = str(s.get("kicker") or s.get("venue") or "ACADEMIC PRESENTATION").strip()
    kw = min(uw * 0.65, max(130.0, _vis_units(kicker) * 10.0 + 28.0))
    add_pill_badge(sp_tree, mx, 62.0, kw, 24.0, kicker, pal["accent1"], pal["pill_fg"], pal, pt=10.0)

    title_txt = str(s.get("title") or "")
    tbox = [mx, 102.0, uw, 104.0]
    tpt = fit_pt_no_orphan([title_txt], uw, 104.0, start_pt=31.0, min_pt=22.0, line_mult=1.22, pad_x=6.0, pad_y=4.0, max_step_down=6.0)
    add_rich_textbox(
        sp_tree, tbox, [title_txt], pt=tpt, color_hex=pal["title_fg"], pal=pal,
        bold=True, align="l", anchor="ctr", pad_lr=2.0, pad_tb=2.0, spc_after_pt=0.0,
        ph_slot=title_slot, name="CoverTitle",
    )
    records.append({"role": "title", "box": tbox, "idx": title_slot["idx"] if title_slot else None, "pt": tpt})

    add_rect(sp_tree, [mx, 212.0, 96.0, 3.0], fill_hex=pal["accent2"], name="CoverRule")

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
    sub_h = 84.0 if kpis else 130.0
    sbox = [mx, 226.0, uw, sub_h]
    spt = fit_pt_no_orphan(sub_lines or [" "], uw, sub_h, start_pt=15.5, min_pt=12.0, line_mult=1.30, pad_x=6.0, pad_y=4.0)
    if sub_lines:
        add_rich_textbox(
            sp_tree, sbox, sub_lines, pt=spt, color_hex=pal["body_fg"], pal=pal,
            bold=False, align="l", anchor="t", bold_leadin=True, leadin_color=pal["accent1"],
            pad_lr=2.0, pad_tb=2.0, spc_after_pt=6.0, ph_slot=sub_slot, name="CoverSubtitle",
        )
        records.append({"role": "subtitle", "box": sbox, "idx": sub_slot["idx"] if sub_slot else None, "pt": spt})

    if kpis:
        draw_kpi_strip(sp_tree, [mx, 320.0, uw, 96.0], kpis, pal, records)

    # Bottom structured metadata card
    meta_parts = []
    meta_raw = s.get("meta") or s.get("meta_line")
    if meta_raw:
        meta_parts.extend([str(x) for x in meta_raw] if isinstance(meta_raw, list) else [str(meta_raw)])
    else:
        srcs = s.get("sources") or []
        if srcs:
            src_lbl = "来源：" if str(lang).lower().startswith("zh") else "Source: "
            meta_parts.append(src_lbl + " · ".join(str(x) for x in srcs[:2]))
    meta_txt = "   |   ".join(meta_parts) if meta_parts else ""
    if meta_txt:
        mbox = [mx, 434.0, uw, 48.0]
        add_rect(sp_tree, mbox, fill_hex=pal["banner_bg"], border_hex=pal["banner_border"], border_pt=0.75, prst="roundRect", radius=12000, name="CoverMetaCard")
        mpt = fit_pt([meta_txt], uw - 24.0, 42.0, start_pt=11.5, min_pt=9.5, line_mult=1.2, pad_x=6.0, pad_y=2.0)
        add_rich_textbox(
            sp_tree, [mx + 12.0, 437.0, uw - 24.0, 42.0], [meta_txt], pt=mpt, color_hex=pal["muted_fg"], pal=pal,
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

    title_slot = next((a for a in slots if a["type"] in ("title", "ctrTitle")), None)
    sub_slot = next((a for a in slots if a["type"] in ("subTitle", "body", "obj")), None)
    num_slot = next((a for a in slots if a["type"] == "sldNum"), None)

    root, sp_tree = tree_fn("sld")
    rels = X.Element(_tag("b:Relationships").replace("b:", "") if False else "{http://schemas.openxmlformats.org/package/2006/relationships}Relationships")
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
        draw_hero_cover(sp_tree, W, H, s, pal, title_slot, sub_slot, records, lang=lang)
        used_mode = "hero_cover"
    else:
        kicker = str(s.get("kicker") or f"{page_idx:02d} / {total_slides:02d}").strip()
        body_y = draw_slide_header(sp_tree, W, str(s.get("title") or ""), kicker, pal, title_slot, records)

        takeaway_h = 42.0
        takeaway_y = H - 88.0  # y=452 on 540pt canvas -> ends at 494, well above master footer at 508
        avail_h = max(120.0, takeaway_y - 10.0 - body_y)

        # Optional top KPI strip on any content slide
        if kpis and (cards or steps or visuals or table_spec):
            kpi_h = min(94.0, avail_h * 0.29)
            draw_kpi_strip(sp_tree, [mx, body_y, uw, kpi_h], kpis, pal, records)
            body_y += kpi_h + 10.0
            avail_h = max(100.0, takeaway_y - 10.0 - body_y)

        def _load_img(v: dict[str, Any]) -> tuple[bytes, str, float, bool]:
            if "part" in v and v["part"] in old_z:
                b = old_z[v["part"]]
                hint = v["part"]
            else:
                fp = Path(v["file"])
                if not fp.is_absolute():
                    fp = (base / fp).resolve()
                b = fp.read_bytes()
                hint = str(fp)
            _, iw, ih = image_size_fn(b, hint=hint)
            ar = iw / max(1, ih)
            is_lbg = bool(v.get("is_light_bg", True))
            return b, hint, ar, is_lbg

        def _draw_tbl(tbox: list[float]) -> None:
            tmeta = draw_styled_table(
                sp_tree, tbox, table_spec["rows"], pal, records,
                table_spec.get("highlight_rows"), table_spec.get("baseline_rows"),
                table_spec.get("caption", ""), source=table_spec.get("source", ""),
            )
            tables_meta.append(tmeta)

        # Route to best visual component layout (ZERO silent dropping of any figure, table, or card!)
        if len(visuals) >= 2:
            n_v = len(visuals)
            used_mode = "multi_figures_combo" if (table_spec and cards) else ("two_figures" if n_v == 2 else "multi_figures")
            has_bot = bool(cards or table_spec)
            fig_h = avail_h * (0.56 if (table_spec and cards) else (0.66 if has_bot else 1.0))
            gap = 12.0 if n_v > 2 else 14.0
            fw = (uw - gap * (n_v - 1)) / float(n_v)
            for j, v in enumerate(visuals):
                b, hint, _, is_lbg = _load_img(v)
                pinfo = draw_framed_figure(
                    sp_tree, [mx + j * (fw + gap), body_y, fw, fig_h], b, hint, v.get("caption", ""),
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
                    sp_tree, [mx, body_y, uw, top_h], b, hint, v.get("caption", ""),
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
                    used_mode = "figure_table_cards_split"
                    fig_w = (uw - gap) * 0.48
                    side_w = (uw - gap) * 0.52
                    fx = mx if fig_left else (mx + side_w + gap)
                    sx = (mx + fig_w + gap) if fig_left else mx
                    pinfo = draw_framed_figure(
                        sp_tree, [fx, body_y, fig_w, avail_h], b, hint, v.get("caption", ""),
                        pal, z, rels, slide_path, add_picture_fn, image_size_fn, flags, records, is_light_bg=is_lbg, role_name="figure_1",
                    )
                    images.append(dict(pinfo, visual_index=0))
                    th_s = avail_h * 0.54
                    _draw_tbl([sx, body_y, side_w, th_s])
                    draw_cards_grid(sp_tree, [sx, body_y + th_s + 8.0, side_w, max(64.0, avail_h - th_s - 8.0)], cards, pal, records, cols=min(2, len(cards)), accent_side="left", compact=True)
                else:
                    used_mode = "figure_split"
                    fig_frac = 0.66 if ar >= 1.75 else (0.61 if ar >= 1.15 else 0.55)
                    fig_w = (uw - gap) * fig_frac
                    side_w = (uw - gap) * (1.0 - fig_frac)
                    fx = mx if fig_left else (mx + side_w + gap)
                    sx = (mx + fig_w + gap) if fig_left else mx
                    pinfo = draw_framed_figure(
                        sp_tree, [fx, body_y, fig_w, avail_h], b, hint, v.get("caption", ""),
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
                    sp_tree, [mx, body_y, uw, avail_h], b, hint, v.get("caption", ""),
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

        # Bottom takeaway bar on every content slide (compact full locators, ZERO '...' truncation!)
        src_list = [str(x).strip() for x in (s.get("sources") or []) if str(x).strip()]
        src_badge = compact_source_badge(src_list, max_chars=66)
        claim_txt = str(s.get("takeaway") or s.get("claim") or "").strip()
        if claim_txt:
            draw_takeaway_bar(sp_tree, W, takeaway_y, takeaway_h, claim_txt, src_badge, pal, records, lang=lang)

    # Clean bottom-right slide number cleanly aligned with master footer
    num_box = [W - 110.0, H - 30.0, 70.0, 20.0]
    add_rich_textbox(
        sp_tree, num_box, [f"{page_idx} / {total_slides}"], pt=9.5, color_hex=pal["muted_fg"], pal=pal,
        bold=False, align="r", anchor="ctr", pad_lr=2.0, pad_tb=0.0, spc_after_pt=0.0,
        ph_slot=num_slot if (num_slot and num_slot["box"][0] > W * 0.7) else None, name="SlideNumber",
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

    # Content-completeness integrity audit: ZERO silent dropping of declared figures/tables/cards/steps!
    rendered_cards_n = sum(1 for r in records if str(r.get("role") or "").startswith(("card_", "band_")))
    rendered_steps_n = sum(1 for r in records if str(r.get("role") or "").startswith("flow_step_"))
    decl_counts = {
        "figures": len(visuals),
        "tables": 1 if table_spec else 0,
        "cards": 0 if is_cover else len(cards),
        "steps": 0 if is_cover else len(steps),
    }
    rend_counts = {
        "figures": len(images),
        "tables": len(tables_meta),
        "cards": rendered_cards_n,
        "steps": rendered_steps_n,
    }
    completeness_ok = all(rend_counts[k] == decl_counts[k] for k in decl_counts)
    if not completeness_ok:
        flags.append(f"content dropped during layout: declared={decl_counts} rendered={rend_counts}")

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
            for k in ("title", "body", "bullets", "claim", "takeaway", "notes", "sources", "uncertainty", "changes", "from", "seconds", "role", "layout_type")
            if k in s
        },
    )
    if visuals:
        rec["visuals"] = visuals
    if table_spec:
        rec["tables"] = tables_meta
    return root, rels, nr, rec
