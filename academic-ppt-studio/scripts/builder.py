#!/usr/bin/env python3
"""Clean, template-inheriting academic PPTX builder powered by python-pptx + lxml."""

from __future__ import annotations

import io
import json
import math
import re
from pathlib import Path
from typing import Any

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData, XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from sources import _open_pymupdf, _trim_white_border, detect_environment, potx_to_pptx_bytes, sha256_file

# ---------------------------------------------------------------------------
# Color & Typography Helpers
# ---------------------------------------------------------------------------


def _rgb(hex_str: str) -> RGBColor:
    h = hex_str.lstrip("#")
    if len(h) != 6:
        h = "1E293B"
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _hex_tuple(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    if len(h) != 6:
        return (30, 41, 59)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _luma(hex_str: str) -> float:
    r, g, b = _hex_tuple(hex_str)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _rel_luma(hex_str: str) -> float:
    def _c(v: int) -> float:
        x = v / 255.0
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_tuple(hex_str)
    return 0.2126 * _c(r) + 0.7152 * _c(g) + 0.0722 * _c(b)


def contrast_ratio(h1: str, h2: str) -> float:
    l1, l2 = _rel_luma(h1), _rel_luma(h2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _blend(h1: str, h2: str, alpha: float) -> str:
    r1, g1, b1 = _hex_tuple(h1)
    r2, g2, b2 = _hex_tuple(h2)
    r = int(round(r1 * (1 - alpha) + r2 * alpha))
    g = int(round(g1 * (1 - alpha) + g2 * alpha))
    b = int(round(b1 * (1 - alpha) + b2 * alpha))
    return f"#{r:02X}{g:02X}{b:02X}"


def visual_units(text: str) -> float:
    """Estimate character width in em-units (CJK=1.02, Latin/digit=0.55, space=0.30)."""
    total = 0.0
    for ch in text:
        code = ord(ch)
        if ch.isspace():
            total += 0.30
        elif code >= 0x2E80 or (0xFF00 <= code <= 0xFFEF):
            total += 1.04
        elif ch.isupper():
            total += 0.64
        else:
            total += 0.54
    return total


def estimate_lines(text: str, box_w_in: float, font_pt: float, bold: bool = False) -> int:
    usable_pt = max(36.0, box_w_in * 72.0 - 12.0)
    scale = 1.06 if bold else 1.0
    chars_per_line = max(4.0, usable_pt / (font_pt * scale))
    lines = 0
    for para in text.splitlines() or [""]:
        u = visual_units(para)
        lines += max(1, math.ceil(u / chars_per_line))
    return lines


def fit_title_font_pt(title: str, box_w_in: float, max_pt: float = 24.0, min_pt: float = 17.0) -> float:
    """Choose title font size to avoid single-character orphan wraps (e.g. 1-3 chars stranded on line 2)."""
    usable_pt = max(72.0, box_w_in * 72.0 - 10.0)
    u = visual_units(title.strip())
    # First try to fit cleanly on 1 line
    for pt in range(int(max_pt), int(min_pt) - 1, -1):
        cap = usable_pt / (pt * 1.08)
        if u <= cap:
            return float(pt)
    # Otherwise pick a 2-line size where line 2 has >= 5 visual units (no orphan stub)
    for pt in range(int(max_pt) - 1, int(min_pt) - 1, -1):
        cap = usable_pt / (pt * 1.08)
        if u <= cap * 1.92 and (u - cap) >= 5.0:
            return float(pt)
    return float(min_pt)


def _set_run_font(run, font_pt: float, color_hex: str, font_name: str, bold: bool = False, italic: bool = False) -> None:
    run.font.size = Pt(font_pt)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = _rgb(color_hex)
    run.font.name = font_name
    rPr = run._r.get_or_add_rPr()
    for tag in ("a:latin", "a:ea", "a:cs"):
        el = rPr.find(qn(tag))
        if el is None:
            el = etree.SubElement(rPr, qn(tag))
        el.set("typeface", font_name)


def _add_formatted_paragraph(
    tf,
    text: str,
    font_pt: float,
    color_hex: str,
    font_name: str,
    first_para: bool = False,
    bold_default: bool = False,
    italic: bool = False,
    space_after_pt: float = 5.0,
    line_spacing: float = 1.18,
    align=PP_ALIGN.LEFT,
    bullet_prefix: str = "",
) -> None:
    p = tf.paragraphs[0] if first_para else tf.add_paragraph()
    p.alignment = align
    p.space_after = Pt(space_after_pt)
    p.line_spacing = line_spacing
    # Suppress inherited PowerPoint bullet XML if we draw clean prefix (must precede a:defRPr per ECMA-376 order)
    pPr = p._p.get_or_add_pPr()
    if pPr.find(qn("a:buNone")) is None:
        etree.SubElement(pPr, qn("a:buNone"))
    # Set default/endPara font size explicitly so empty cells/paragraphs never inflate to OOXML default 18pt
    p.font.size = Pt(font_pt)
    p.font.name = font_name

    full = f"{bullet_prefix}{text}" if bullet_prefix else text
    if not full:
        end_rpr = p._p.find(qn("a:endParaRPr"))
        if end_rpr is None:
            end_rpr = etree.SubElement(p._p, qn("a:endParaRPr"))
        end_rpr.set("sz", str(int(round(font_pt * 100))))
        return
    segments = re.split(r"(\*\*[^*]+\*\*)", full)
    for seg in segments:
        if not seg:
            continue
        is_b = bold_default
        content = seg
        if seg.startswith("**") and seg.endswith("**") and len(seg) > 4:
            is_b = True
            content = seg[2:-2]
        r = p.add_run()
        r.text = content
        _set_run_font(r, font_pt, color_hex, font_name, bold=is_b, italic=italic)


def _image_needs_light_card(img_path: Path) -> bool:
    """Return True if an image has a bright/white perimeter that benefits from a white card on dark slides."""
    try:
        from PIL import Image

        with Image.open(img_path) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            pts = [
                rgb.getpixel((2, 2)),
                rgb.getpixel((w - 3, 2)),
                rgb.getpixel((2, h - 3)),
                rgb.getpixel((w - 3, h - 3)),
                rgb.getpixel((w // 2, 2)),
                rgb.getpixel((w // 2, h - 3)),
            ]
            avg = sum(0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in pts) / len(pts)
            return avg > 185.0
    except Exception:
        return True


def _image_aspect(img_path: Path) -> tuple[int, int, float]:
    try:
        from PIL import Image

        with Image.open(img_path) as im:
            w, h = im.size
            return w, h, (w / h if h else 1.5)
    except Exception:
        return 800, 600, 1.33


# ---------------------------------------------------------------------------
# Template Loading & Theme Extraction
# ---------------------------------------------------------------------------


def _load_clean_template(template_path: Path | None) -> tuple[Presentation, dict[str, Any]]:
    """Load template (.pptx/.potx), preserve masters/layouts/themes, and clear sample slides cleanly."""
    from sources import _extract_theme_and_bg

    if template_path is not None and template_path.is_file():
        raw = potx_to_pptx_bytes(template_path)
        theme_raw = _extract_theme_and_bg(raw)
        prs = Presentation(io.BytesIO(raw))
        # Remove existing sample slides cleanly so only the template's master/layouts remain
        sldIdLst = prs.slides._sldIdLst
        for sldId in list(sldIdLst):
            rId = sldId.get(qn("r:id"))
            sldIdLst.remove(sldId)
            if rId:
                try:
                    prs.part.drop_rel(rId)
                except Exception:
                    pass
        template_mode = "provided_template"
    else:
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        theme_raw = {"bg_hex": "#F8FAFC", "is_dark": False, "theme_colors": {"accent1": "#1D4ED8", "accent2": "#0F766E"}}
        template_mode = "builtin_widescreen"

    is_dark = bool(theme_raw["is_dark"])
    bg_hex = theme_raw["bg_hex"]
    tcols = theme_raw.get("theme_colors") or {}
    accent1 = tcols.get("accent1") or ("#38BDF8" if is_dark else "#1D4ED8")
    accent2 = tcols.get("accent2") or ("#34D399" if is_dark else "#0F766E")

    # Guarantee high-contrast text & accent colors against actual slide background
    if is_dark:
        text_primary = "#F8FAFC"
        text_body = "#E2E8F0"
        text_muted = "#94A3B8"
        if contrast_ratio(accent1, bg_hex) < 3.5:
            accent1 = "#38BDF8"
        banner_bg = _blend(bg_hex, "#FFFFFF", 0.08)
        card_bg = _blend(bg_hex, "#FFFFFF", 0.06)
        border_hex = _blend(bg_hex, "#FFFFFF", 0.18)
        tbl_hdr_bg = "#1E3A5F" if contrast_ratio("#FFFFFF", "#1E3A5F") >= 7.0 else "#0F172A"
        tbl_hdr_fg = "#FFFFFF"
        tbl_row_even = _blend(bg_hex, "#FFFFFF", 0.05)
        tbl_row_odd = _blend(bg_hex, "#FFFFFF", 0.11)
        tbl_fg = "#F1F5F9"
    else:
        text_primary = "#0F172A"
        text_body = "#1E293B"
        text_muted = "#475569"
        if contrast_ratio(accent1, bg_hex) < 3.5:
            accent1 = "#1D4ED8"
        banner_bg = _blend(bg_hex, accent1, 0.09)
        card_bg = "#FFFFFF"
        border_hex = "#CBD5E1"
        tbl_hdr_bg = accent1 if contrast_ratio("#FFFFFF", accent1) >= 4.5 else "#1E3A8A"
        tbl_hdr_fg = "#FFFFFF"
        tbl_row_even = "#FFFFFF"
        tbl_row_odd = "#F1F5F9"
        tbl_fg = "#0F172A"

    # Detect master/layout top header chrome & bottom footer height dynamically so content never collides
    has_master_footer = False
    top_chrome_in = 0.0
    bottom_chrome_in = 0.0
    h_in_cur = prs.slide_height.inches
    try:
        for sh in prs.slide_master.shapes:
            sh_top = sh.top / 914400.0
            sh_h = sh.height / 914400.0
            sh_bot = sh_top + sh_h
            # Narrow top header bar/logo (< 16% of slide height)
            if sh_top < h_in_cur * 0.14 and sh_bot <= h_in_cur * 0.18 and sh_h < h_in_cur * 0.16:
                top_chrome_in = max(top_chrome_in, sh_bot)
            # Bottom footer bar/text (> 84% of slide height)
            if sh_top > h_in_cur * 0.84:
                has_master_footer = True
                bottom_chrome_in = max(bottom_chrome_in, h_in_cur - sh_top)
    except Exception:
        pass

    return prs, {
        "template_mode": template_mode,
        "is_dark": is_dark,
        "bg_hex": bg_hex,
        "text_primary": text_primary,
        "text_body": text_body,
        "text_muted": text_muted,
        "accent1": accent1,
        "accent2": accent2,
        "banner_bg": banner_bg,
        "card_bg": card_bg,
        "border_hex": border_hex,
        "tbl_hdr_bg": tbl_hdr_bg,
        "tbl_hdr_fg": tbl_hdr_fg,
        "tbl_row_even": tbl_row_even,
        "tbl_row_odd": tbl_row_odd,
        "tbl_fg": tbl_fg,
        "w_in": prs.slide_width.inches,
        "h_in": h_in_cur,
        "has_master_footer": has_master_footer,
        "top_chrome_in": round(top_chrome_in, 3),
        "bottom_chrome_in": round(bottom_chrome_in, 3),
    }


def _layout_has_clean_title_ph(lay, w_in: float, h_in: float, is_cover: bool = False) -> bool:
    for ph in lay.placeholders:
        pht = str(ph.placeholder_format.type).upper()
        if ("TITLE" in pht) and ("SUBTITLE" not in pht):
            pw = (ph.width or 0) / 914400.0
            ptop = (ph.top or 0) / 914400.0
            if pw >= w_in * 0.50 and (ptop <= h_in * 0.45 if is_cover else ptop <= h_in * 0.22):
                return True
    return False


def _pick_layout(prs: Presentation, role: str):
    """Select the cleanest non-vertical template layout, preserving layout chrome and real TITLE placeholder when clean."""
    candidates = list(prs.slide_layouts)
    safe = [
        lay for lay in candidates
        if not any(k in (lay.name or "").lower() for k in ("vertical", "verttx", "竖排"))
    ] or candidates
    w_in, h_in = prs.slide_width.inches, prs.slide_height.inches

    if role == "cover":
        for lay in safe:
            nm = (lay.name or "").lower()
            if ("title slide" in nm or nm in ("title", "封面", "标题幻灯片")) and _layout_has_clean_title_ph(lay, w_in, h_in, is_cover=True):
                return lay
    else:
        # Prefer Title Only (keeps real TITLE placeholder + layout chrome with zero stray body boxes)
        for lay in safe:
            nm = (lay.name or "").lower()
            if ("title only" in nm or "仅标题" in nm) and _layout_has_clean_title_ph(lay, w_in, h_in):
                return lay
        for lay in safe:
            nm = (lay.name or "").lower()
            if ("title and content" in nm or "标题和内容" in nm) and _layout_has_clean_title_ph(lay, w_in, h_in):
                return lay

    for lay in safe:
        nm = (lay.name or "").lower()
        if "blank" in nm or "空白" in nm:
            return lay
    for lay in safe:
        if len(lay.placeholders) == 0:
            return lay
    return min(safe, key=lambda l: len(l.placeholders))


def _clear_empty_placeholders(slide, keep_title: bool = False) -> None:
    """Remove unused empty placeholder shapes from a newly added slide while keeping master & footer placeholders."""
    for ph in list(slide.placeholders):
        if ph.has_text_frame and not ph.text_frame.text.strip():
            ph_type = str(ph.placeholder_format.type).upper()
            if any(k in ph_type for k in ("SLIDE_NUMBER", "FOOTER", "DATE")):
                continue
            if keep_title and ("TITLE" in ph_type) and ("SUBTITLE" not in ph_type):
                continue
            sp = ph._element
            sp.getparent().remove(sp)


# ---------------------------------------------------------------------------
# Visual Rendering Primitives
# ---------------------------------------------------------------------------


def _reset_text_frame(tf, anchor=MSO_ANCHOR.TOP, margin_lr_in: float = 0.04, margin_tb_in: float = 0.02) -> None:
    """Clear inherited template placeholder anchor/autofit so text renders predictably from the box top."""
    tf.clear()
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = Inches(margin_lr_in)
    tf.margin_right = Inches(margin_lr_in)
    tf.margin_top = Inches(margin_tb_in)
    tf.margin_bottom = Inches(margin_tb_in)
    bodyPr = tf._txBody.find(qn("a:bodyPr"))
    if bodyPr is not None:
        for tag in ("a:normAutofit", "a:spAutoFit"):
            el = bodyPr.find(qn(tag))
            if el is not None:
                bodyPr.remove(el)
        if bodyPr.find(qn("a:noAutofit")) is None:
            etree.SubElement(bodyPr, qn("a:noAutofit"))


def _attach_ooxml_error_bars(ser_elem, errors: list[float], color_hex: str) -> None:
    """Insert ECMA-376 compliant <c:errBars> BEFORE <c:cat>/<c:val> inside <c:ser> (PowerPoint & LibreOffice valid)."""
    if not errors:
        return
    C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
    A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
    eb = etree.Element(f"{{{C_NS}}}errBars")
    etree.SubElement(eb, f"{{{C_NS}}}errBarType", val="both")
    etree.SubElement(eb, f"{{{C_NS}}}errValType", val="cust")
    etree.SubElement(eb, f"{{{C_NS}}}noEndCap", val="0")
    for tag in ("plus", "minus"):
        node = etree.SubElement(eb, f"{{{C_NS}}}{tag}")
        nl = etree.SubElement(node, f"{{{C_NS}}}numLit")
        etree.SubElement(nl, f"{{{C_NS}}}ptCount", val=str(len(errors)))
        for idx, ev in enumerate(errors):
            pt = etree.SubElement(nl, f"{{{C_NS}}}pt", idx=str(idx))
            v = etree.SubElement(pt, f"{{{C_NS}}}v")
            v.text = str(abs(float(ev)))
    spPr = etree.SubElement(eb, f"{{{C_NS}}}spPr")
    ln = etree.SubElement(spPr, f"{{{A_NS}}}ln", w="12700")
    sf = etree.SubElement(ln, f"{{{A_NS}}}solidFill")
    etree.SubElement(sf, f"{{{A_NS}}}srgbClr", val=color_hex.lstrip("#"))
    # Strict OOXML XSD sequence: errBars must precede cat/val/xVal/yVal/smooth/shape/extLst
    after_tags = {f"{{{C_NS}}}{t}" for t in ("cat", "val", "xVal", "yVal", "smooth", "shape", "extLst")}
    insert_idx = len(ser_elem)
    for i, child in enumerate(ser_elem):
        if child.tag in after_tags:
            insert_idx = i
            break
    ser_elem.insert(insert_idx, eb)


def _place_native_chart(
    slide,
    chart_spec: dict[str, Any],
    box: tuple[float, float, float, float],
    theme: dict[str, Any],
    caption: str,
    font_name: str,
) -> dict[str, Any]:
    """Place a true vector, PowerPoint-editable OOXML <c:chart> with theme styling & zero matplotlib dependency."""
    bx, by, bw, bh = box
    cap_h = 0.42 if caption else 0.0
    avail_h = max(1.4, bh - cap_h - 0.06)

    ctype = str(chart_spec.get("chart_type") or chart_spec.get("kind") or "bar").lower().strip()
    cats = [str(c) for c in (chart_spec.get("categories") or chart_spec.get("labels") or [])]
    series = list(chart_spec.get("series") or [])
    if not series and chart_spec.get("values"):
        series = [{"name": chart_spec.get("ylabel") or "Value", "values": chart_spec["values"], "errors": chart_spec.get("errors")}]

    is_dark = bool(theme["is_dark"])
    palette = (
        ["#38BDF8", "#34D399", "#FBBF24", "#FB7185", "#A78BFA"]
        if is_dark
        else ["#1D4ED8", "#0D9488", "#D97706", "#DC2626", "#7C3AED"]
    )
    fg_hex = theme["text_primary"]
    tick_hex = theme["text_body"] if is_dark else theme["text_muted"]
    grid_hex = "#334155" if is_dark else "#CBD5E1"

    if ctype == "scatter":
        cd = XyChartData()
        for idx, s in enumerate(series):
            s_obj = cd.add_series(str(s.get("name") or f"Series {idx+1}"))
            xv = s.get("x") or list(range(len(s.get("values", []))))
            yv = s.get("y") or s.get("values") or []
            for x_i, y_i in zip(xv, yv):
                s_obj.add_data_point(float(x_i), float(y_i))
        xl_type = XL_CHART_TYPE.XY_SCATTER
    else:
        cd = CategoryChartData()
        if not cats and series:
            cats = [str(i + 1) for i in range(len(series[0].get("values") or []))]
        cd.categories = cats
        for idx, s in enumerate(series):
            vals = [
                (None if (v is None or str(v).strip().lower() in ("", "none", "null", "nan", "n/a", "-", "—")) else float(v))
                for v in (s.get("values") or [])
            ]
            cd.add_series(str(s.get("name") or f"Series {idx+1}"), vals)
        if ctype in ("hbar", "bar_horizontal", "horizontal_bar"):
            xl_type = XL_CHART_TYPE.BAR_CLUSTERED
        elif ctype in ("line", "line_markers"):
            xl_type = XL_CHART_TYPE.LINE_MARKERS
        else:
            xl_type = XL_CHART_TYPE.COLUMN_CLUSTERED

    chart_shape = slide.shapes.add_chart(xl_type, Inches(bx), Inches(by), Inches(bw), Inches(avail_h), cd)
    chart = chart_shape.chart
    chart.font.name = font_name

    # Chart title
    ctitle = str(chart_spec.get("title") or "").strip()
    if ctitle:
        chart.has_title = True
        tf = chart.chart_title.text_frame
        tf.text = ctitle
        for p in tf.paragraphs:
            p.font.size = Pt(11.5)
            p.font.bold = True
            p.font.name = font_name
            p.font.color.rgb = _rgb(fg_hex)
    else:
        chart.has_title = False

    # Legend (show cleanly on top when multi-series)
    if len(series) > 1:
        chart.has_legend = True
        chart.legend.position = XL_LEGEND_POSITION.TOP
        chart.legend.include_in_layout = False
        chart.legend.font.size = Pt(9.5)
        chart.legend.font.name = font_name
        chart.legend.font.color.rgb = _rgb(tick_hex)
    else:
        chart.has_legend = False

    # Series colors, line thickness, concise data labels (only when no error bars collide), and ECMA-376 error bars
    show_bar_labels = (xl_type in (XL_CHART_TYPE.COLUMN_CLUSTERED, XL_CHART_TYPE.BAR_CLUSTERED)) and len(cats) <= 6 and len(series) <= 2
    for idx, ser in enumerate(chart.series):
        col = palette[idx % len(palette)]
        if xl_type in (XL_CHART_TYPE.LINE_MARKERS, XL_CHART_TYPE.XY_SCATTER):
            ser.format.line.color.rgb = _rgb(col)
            ser.format.line.width = Pt(2.25)
        else:
            ser.format.fill.solid()
            ser.format.fill.fore_color.rgb = _rgb(col)
            ser.format.line.fill.background()
        errs = series[idx].get("errors") if idx < len(series) else None
        if show_bar_labels and not errs:
            try:
                ser.has_data_labels = True
                ser.data_labels.show_value = True
                ser.data_labels.number_format = "0.#"
                ser.data_labels.font.size = Pt(8.5)
                ser.data_labels.font.name = font_name
                ser.data_labels.font.color.rgb = _rgb(fg_hex)
            except Exception:
                pass
        if errs and xl_type != XL_CHART_TYPE.XY_SCATTER:
            try:
                _attach_ooxml_error_bars(ser._element, [float(e) for e in errs], fg_hex)
            except Exception:
                pass

    # Style axes cleanly for light/dark readability (on hbar, value_axis is horizontal X and category_axis is vertical Y)
    ax_pairs = (
        (("value_axis", "xlabel"), ("category_axis", "ylabel"))
        if xl_type == XL_CHART_TYPE.BAR_CLUSTERED
        else (("value_axis", "ylabel"), ("category_axis", "xlabel"))
    )
    for ax_attr, lbl_key in ax_pairs:
        try:
            ax = getattr(chart, ax_attr, None)
            if ax is None:
                continue
            ax.tick_labels.font.size = Pt(9.5)
            ax.tick_labels.font.name = font_name
            ax.tick_labels.font.color.rgb = _rgb(tick_hex)
            if ax_attr == "value_axis":
                ax.has_major_gridlines = True
                ax.major_gridlines.format.line.color.rgb = _rgb(grid_hex)
                ax.major_gridlines.format.line.width = Pt(0.5)
            lbl = str(chart_spec.get(lbl_key) or "").strip()
            if lbl:
                ax.has_title = True
                atf = ax.axis_title.text_frame
                atf.text = lbl
                for p in atf.paragraphs:
                    p.font.size = Pt(9.5)
                    p.font.bold = True
                    p.font.name = font_name
                    p.font.color.rgb = _rgb(tick_hex)
            else:
                ax.has_title = False
        except Exception:
            pass

    if caption:
        cap_y = by + avail_h + 0.04
        cap_box = slide.shapes.add_textbox(Inches(bx), Inches(cap_y), Inches(bw), Inches(cap_h))
        tf = cap_box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = Inches(0.04)
        tf.margin_top = tf.margin_bottom = Inches(0.02)
        _add_formatted_paragraph(
            tf,
            caption,
            9.0 if visual_units(caption) > 42 else 9.5,
            theme["text_muted"],
            font_name,
            first_para=True,
            space_after_pt=0,
            line_spacing=1.12,
            align=PP_ALIGN.CENTER,
        )

    return {
        "type": "native_chart",
        "chart_type": ctype,
        "series_count": len(series),
        "categories_count": len(cats),
        "editable_ooxml_chart": True,
    }


def _rasterize_pdf_figure(pdf_path: Path, out_png: Path, dpi: int = 300) -> Path:
    """Rasterize a single-page vector .pdf figure asset into a trimmed 300-DPI PNG for safe PPTX embedding."""
    fitz = _open_pymupdf()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(str(pdf_path))
    try:
        doc[0].get_pixmap(dpi=dpi, alpha=False).save(str(out_png))
    finally:
        doc.close()
    _trim_white_border(out_png, pad_px=8)
    return out_png


def _render_chart_png(chart_spec: dict[str, Any], out_png: Path, theme: dict[str, Any], font_name: str) -> tuple[bool, str]:
    """Render a 300-DPI matplotlib chart if matplotlib is installed; return (ok, note)."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return False, "matplotlib unavailable; fell back to native editable table"

    try:
        plt.rcParams["font.sans-serif"] = [font_name, "DejaVu Sans"]
        plt.rcParams["axes.unicode_minus"] = False

        bg = "#FFFFFF" if not theme["is_dark"] else "#131C2E"
        fg = "#0F172A" if not theme["is_dark"] else "#F1F5F9"
        grid_c = "#CBD5E1" if not theme["is_dark"] else "#334155"
        palette = ["#2563EB", "#0D9488", "#D97706", "#DC2626", "#7C3AED"]

        fig, ax = plt.subplots(figsize=(6.4, 4.0), dpi=300)
        fig.patch.set_facecolor(bg)
        ax.set_facecolor(bg)

        ctype = str(chart_spec.get("chart_type") or chart_spec.get("type") or "bar").lower()
        cats = [str(c) for c in (chart_spec.get("categories") or chart_spec.get("labels") or [])]
        series = chart_spec.get("series") or []
        if not series and chart_spec.get("values"):
            series = [{"name": chart_spec.get("ylabel", "Value"), "values": chart_spec["values"], "errors": chart_spec.get("errors")}]

        xs = list(range(len(cats))) if cats else list(range(len(series[0].get("values", [])))) if series else []
        if ctype in ("bar", "grouped_bar") and series:
            n_s = len(series)
            width = min(0.72 / max(1, n_s), 0.36)
            for idx, s in enumerate(series):
                vals = [float(v) for v in s.get("values", [])]
                errs = s.get("errors")
                offset = (idx - (n_s - 1) / 2.0) * width
                pos = [x + offset for x in range(len(vals))]
                ax.bar(
                    pos,
                    vals,
                    width=width * 0.92,
                    yerr=errs,
                    capsize=3 if errs else 0,
                    label=s.get("name") or f"Series {idx+1}",
                    color=palette[idx % len(palette)],
                    edgecolor="none",
                )
            if cats:
                ax.set_xticks(range(len(cats)))
                ax.set_xticklabels(cats, color=fg, fontsize=9, rotation=15 if len(cats) > 5 else 0)
        elif ctype == "scatter" and series:
            for idx, s in enumerate(series):
                xv = s.get("x") or list(range(len(s.get("values", []))))
                yv = s.get("y") or s.get("values", [])
                ax.scatter(xv, yv, label=s.get("name") or f"Series {idx+1}", color=palette[idx % len(palette)], s=36)
        else:  # line
            for idx, s in enumerate(series):
                vals = [float(v) for v in s.get("values", [])]
                xv = s.get("x") or list(range(len(vals)))
                errs = s.get("errors")
                if errs:
                    ax.errorbar(xv, vals, yerr=errs, marker="o", capsize=3, label=s.get("name") or f"Series {idx+1}", color=palette[idx % len(palette)], lw=2)
                else:
                    ax.plot(xv, vals, marker="o", label=s.get("name") or f"Series {idx+1}", color=palette[idx % len(palette)], lw=2)
            if cats:
                ax.set_xticks(range(len(cats)))
                ax.set_xticklabels(cats, color=fg, fontsize=9)

        if chart_spec.get("title"):
            ax.set_title(str(chart_spec["title"]), color=fg, fontsize=11, fontweight="bold", pad=8)
        if chart_spec.get("xlabel"):
            ax.set_xlabel(str(chart_spec["xlabel"]), color=fg, fontsize=9.5)
        if chart_spec.get("ylabel"):
            ax.set_ylabel(str(chart_spec["ylabel"]), color=fg, fontsize=9.5)
        ax.tick_params(colors=fg, labelsize=9)
        ax.grid(axis="y", linestyle="--", alpha=0.45, color=grid_c)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        for sp in ("bottom", "left"):
            ax.spines[sp].set_color(grid_c)
        if len(series) > 1:
            leg = ax.legend(frameon=False, fontsize=8.5)
            for t in leg.get_texts():
                t.set_color(fg)
        fig.tight_layout()
        out_png.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(str(out_png), dpi=300, facecolor=bg)
        plt.close(fig)
        return True, "rendered_300dpi_chart"
    except Exception as exc:
        return False, f"chart render error: {exc}"


def _no_shadow(shape) -> None:
    try:
        shape.shadow.inherit = False
    except Exception:
        pass


def _place_picture(
    slide,
    img_path: Path,
    box: tuple[float, float, float, float],
    theme: dict[str, Any],
    caption: str,
    font_name: str,
    dark_card_override: bool | None = None,
) -> dict[str, Any]:
    """Place an image preserving exact aspect ratio, optional dark-theme white card, and crisp caption."""
    bx, by, bw, bh = box
    cap_h = 0.42 if caption else 0.0
    avail_h = max(0.8, bh - cap_h - 0.04)

    use_card = (
        dark_card_override
        if dark_card_override is not None
        else (theme["is_dark"] and _image_needs_light_card(img_path))
    )
    pad = 0.08 if use_card else 0.0
    iw, ih, asp = _image_aspect(img_path)

    max_w = max(0.5, bw - 2 * pad)
    max_h = max(0.5, avail_h - 2 * pad)
    if max_w / max_h > asp:
        pic_h = max_h
        pic_w = pic_h * asp
    else:
        pic_w = max_w
        pic_h = pic_w / asp

    pic_x = bx + (bw - pic_w) / 2.0
    pic_y = by + (avail_h - pic_h) / 2.0

    if use_card:
        card = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(pic_x - pad),
            Inches(pic_y - pad),
            Inches(pic_w + 2 * pad),
            Inches(pic_h + 2 * pad),
        )
        card.adjustments[0] = 0.03
        card.fill.solid()
        card.fill.fore_color.rgb = _rgb("#FFFFFF")
        card.line.color.rgb = _rgb(theme["border_hex"])
        card.line.width = Pt(0.75)
        _no_shadow(card)

    slide.shapes.add_picture(str(img_path), Inches(pic_x), Inches(pic_y), width=Inches(pic_w), height=Inches(pic_h))

    if caption:
        cap_y = min(by + avail_h + 0.03, pic_y + pic_h + pad + 0.04)
        cap_box = slide.shapes.add_textbox(Inches(bx), Inches(cap_y), Inches(bw), Inches(cap_h))
        tf = cap_box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = Inches(0.04)
        tf.margin_top = tf.margin_bottom = Inches(0.02)
        cap_pt = 9.0 if visual_units(caption) > 42 else 9.5
        _add_formatted_paragraph(
            tf,
            caption,
            cap_pt,
            theme["text_muted"],
            font_name,
            first_para=True,
            space_after_pt=0,
            line_spacing=1.12,
            align=PP_ALIGN.CENTER,
        )

    return {"type": "image", "path": str(img_path), "rendered_in": [round(pic_w, 2), round(pic_h, 2)], "dark_card": use_card}


def _place_native_table(
    slide,
    headers: list[str],
    rows: list[list[Any]],
    box: tuple[float, float, float, float],
    theme: dict[str, Any],
    caption: str,
    font_name: str,
) -> dict[str, Any]:
    """Place a WCAG-compliant native editable OOXML table with CJK proportional column widths and safe height."""
    bx, by, bw, bh = box
    cap_h = 0.42 if caption else 0.0
    avail_h = max(1.0, bh - cap_h - 0.06)

    all_rows = ([headers] if headers else []) + [[str(c) for c in r] for r in rows]
    if not all_rows:
        return {"type": "table", "rows": 0, "cols": 0}
    n_cols = max(len(r) for r in all_rows)
    norm_rows = [r + [""] * (n_cols - len(r)) for r in all_rows]
    n_rows = len(norm_rows)

    # Proportional column widths from max CJK visual width
    col_weights = []
    for c in range(n_cols):
        w_max = max(visual_units(str(norm_rows[r][c])) for r in range(n_rows))
        col_weights.append(max(3.2, min(26.0, w_max)))
    w_sum = sum(col_weights)
    col_widths_in = [bw * (w / w_sum) for w in col_weights]

    # Pick readable font size that fits rows inside avail_h (conservative CJK+Latin + LibreOffice min-row-height model)
    tight_rows = n_rows >= 9
    v_margin_in = 0.015 if tight_rows else 0.03
    v_pad_pt = 7.5 if tight_rows else 10.5
    min_row_floor = 0.24 if tight_rows else 0.27
    font_pt = 10.5
    for cand in (11.0, 10.0, 9.5, 9.0, 8.5, 8.0, 7.5):
        est_h = 0.0
        for r_idx, r in enumerate(norm_rows):
            is_hdr = r_idx == 0 and bool(headers)
            max_lines = max(
                estimate_lines(str(r[c]), max(0.40, (col_widths_in[c] - 0.16) * 0.88), cand, bold=is_hdr)
                for c in range(n_cols)
            )
            if is_hdr:
                row_h = max(0.30 if tight_rows else 0.32, (max_lines * cand * 1.40 + v_pad_pt + 2.0) / 72.0)
            else:
                row_h = max(min_row_floor, (max_lines * cand * 1.38 + v_pad_pt) / 72.0)
            est_h += row_h
        if est_h <= avail_h:
            font_pt = cand
            break
        font_pt = cand

    # Compute exact row heights (never under-shoot LibreOffice's natural minimum rendered row height)
    row_heights: list[float] = []
    for r_idx, r in enumerate(norm_rows):
        is_hdr = r_idx == 0 and bool(headers)
        max_lines = max(
            estimate_lines(str(r[c]), max(0.40, (col_widths_in[c] - 0.16) * 0.88), font_pt, bold=is_hdr)
            for c in range(n_cols)
        )
        if is_hdr:
            row_heights.append(max(0.30 if tight_rows else 0.32, (max_lines * font_pt * 1.40 + v_pad_pt + 2.0) / 72.0))
        else:
            row_heights.append(max(min_row_floor, (max_lines * font_pt * 1.38 + v_pad_pt) / 72.0))
    tot_h = sum(row_heights)
    if tot_h > avail_h:
        scale = avail_h / tot_h
        row_heights = [max(min_row_floor, h * scale) for h in row_heights]
        tot_h = sum(row_heights)

    tbl_shape = slide.shapes.add_table(n_rows, n_cols, Inches(bx), Inches(by), Inches(bw), Inches(tot_h))
    tbl = tbl_shape.table
    for c_idx, cw in enumerate(col_widths_in):
        tbl.columns[c_idx].width = Inches(cw)
    for r_idx, rh in enumerate(row_heights):
        tbl.rows[r_idx].height = Inches(rh)

    for r_idx, r in enumerate(norm_rows):
        is_hdr = r_idx == 0 and bool(headers)
        bg = theme["tbl_hdr_bg"] if is_hdr else (theme["tbl_row_even"] if r_idx % 2 == 1 else theme["tbl_row_odd"])
        fg = theme["tbl_hdr_fg"] if is_hdr else theme["tbl_fg"]
        for c_idx, val in enumerate(r):
            cell = tbl.cell(r_idx, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(bg)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.06)
            cell.margin_right = Inches(0.06)
            cell.margin_top = Inches(v_margin_in)
            cell.margin_bottom = Inches(v_margin_in)
            tf = cell.text_frame
            tf.word_wrap = True
            align = PP_ALIGN.LEFT if c_idx == 0 else PP_ALIGN.CENTER
            _add_formatted_paragraph(
                tf,
                str(val),
                font_pt,
                fg,
                font_name,
                first_para=True,
                bold_default=is_hdr,
                space_after_pt=0,
                line_spacing=1.12,
                align=align,
            )

    if caption:
        cap_y = by + tot_h + 0.06
        cap_box = slide.shapes.add_textbox(Inches(bx), Inches(cap_y), Inches(bw), Inches(cap_h))
        tf = cap_box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = Inches(0.04)
        tf.margin_top = tf.margin_bottom = Inches(0.02)
        _add_formatted_paragraph(
            tf,
            caption,
            9.0 if visual_units(caption) > 42 else 9.5,
            theme["text_muted"],
            font_name,
            first_para=True,
            space_after_pt=0,
            line_spacing=1.12,
            align=PP_ALIGN.CENTER,
        )

    return {
        "type": "table",
        "rows": n_rows,
        "cols": n_cols,
        "font_pt": font_pt,
        "header_contrast": round(contrast_ratio(theme["tbl_hdr_fg"], theme["tbl_hdr_bg"]), 2),
        "body_contrast": round(contrast_ratio(theme["tbl_fg"], theme["tbl_row_even"]), 2),
    }


def _place_bullets(
    slide,
    bullets: list[str],
    box: tuple[float, float, float, float],
    theme: dict[str, Any],
    font_name: str,
    max_pt: float = 15.5,
    min_pt: float = 11.5,
) -> float:
    """Place concise bullets auto-fitted cleanly inside box height without bottom overflow."""
    bx, by, bw, bh = box
    if not bullets:
        return max_pt

    chosen_pt = min_pt
    for pt in [max_pt, max_pt - 1.0, max_pt - 2.0, max_pt - 3.0, min_pt]:
        if pt < min_pt:
            pt = min_pt
        total_h_pt = 0.0
        for b in bullets:
            n_ln = estimate_lines("• " + b, bw - 0.14, pt)
            total_h_pt += n_ln * pt * 1.26 + 8.0
        if total_h_pt <= bh * 72.0 - 8.0:
            chosen_pt = pt
            break

    tb = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(bw), Inches(bh))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.06)
    tf.margin_right = Inches(0.06)
    tf.margin_top = Inches(0.04)
    tf.margin_bottom = Inches(0.04)
    gap = 7.0 if len(bullets) <= 4 else 5.0
    for idx, b in enumerate(bullets):
        clean_b = re.sub(r"^\s*(?:[•▸\-]|\*(?!\*))\s+", "", str(b).strip())
        _add_formatted_paragraph(
            tf,
            clean_b,
            chosen_pt,
            theme["text_body"],
            font_name,
            first_para=(idx == 0),
            space_after_pt=gap,
            line_spacing=1.2,
            bullet_prefix="▸ ",
        )
    return chosen_pt


def _place_cards_grid(
    slide,
    cards: list[dict[str, Any]],
    box: tuple[float, float, float, float],
    theme: dict[str, Any],
    font_name: str,
) -> None:
    """Render 2–3 structured academic cards for text-only slides (methods, ablation, limitations)."""
    bx, by, bw, bh = box
    n = max(1, min(3, len(cards)))
    gap = 0.22
    cw = (bw - gap * (n - 1)) / n
    for idx, card in enumerate(cards[:n]):
        cx = bx + idx * (cw + gap)
        rect = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(cx), Inches(by), Inches(cw), Inches(bh))
        rect.adjustments[0] = 0.04
        rect.fill.solid()
        rect.fill.fore_color.rgb = _rgb(theme["card_bg"])
        rect.line.color.rgb = _rgb(theme["border_hex"])
        rect.line.width = Pt(1.0)
        _no_shadow(rect)

        # Top accent bar inset cleanly inside card corners
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(cx + 0.12), Inches(by + 0.04), Inches(cw - 0.24), Inches(0.06))
        bar.fill.solid()
        bar.fill.fore_color.rgb = _rgb(theme["accent1"] if idx % 2 == 0 else theme["accent2"])
        bar.line.fill.background()
        _no_shadow(bar)

        hdr = str(card.get("title") or card.get("heading") or f"Point {idx+1}")
        hdr_w = cw - 0.28
        hdr_pt = fit_title_font_pt(hdr, hdr_w, max_pt=14.0 if bw >= 10.0 else 12.5, min_pt=10.5)
        hdr_lines = estimate_lines(hdr, hdr_w, hdr_pt, bold=True)
        hdr_h = max(0.36, hdr_lines * (hdr_pt * 1.26 / 72.0) + 0.08)
        tb = slide.shapes.add_textbox(Inches(cx + 0.14), Inches(by + 0.16), Inches(hdr_w), Inches(hdr_h))
        tf = tb.text_frame
        tf.word_wrap = True
        tf.margin_top = tf.margin_bottom = Inches(0.02)
        _add_formatted_paragraph(tf, hdr, hdr_pt, theme["text_primary"], font_name, first_para=True, bold_default=True, space_after_pt=2, line_spacing=1.15)

        body_top = by + 0.16 + hdr_h + 0.06
        items = card.get("bullets") or card.get("body") or ([card["text"]] if card.get("text") else [])
        _place_bullets(
            slide,
            [str(x) for x in items],
            (cx + 0.12, body_top, cw - 0.24, max(0.8, (by + bh) - body_top - 0.10)),
            theme,
            font_name,
            max_pt=13.0 if bw >= 10.0 else 11.5,
            min_pt=9.5,
        )


# ---------------------------------------------------------------------------
# Visual Normalization & Main Build Pipeline
# ---------------------------------------------------------------------------


def _normalize_visual(v: dict[str, Any], base_dirs: list[Path]) -> dict[str, Any]:
    """Accept forgiving visual spec aliases (image/cite_original, table/native_table, chart/redraw_from_data)."""
    raw_type = str(v.get("type") or v.get("policy") or "").lower()
    if raw_type in ("cite_original", "picture", "fig", "figure", "image") or v.get("path") or v.get("file") or v.get("image"):
        vtype = "image"
    elif raw_type in ("native_table", "table") or v.get("table") is not None or v.get("rows") is not None:
        vtype = "table"
    elif raw_type in ("redraw_from_data", "chart") or v.get("chart") is not None or v.get("series") is not None:
        vtype = "chart"
    else:
        vtype = raw_type or "unknown"

    out = dict(v)
    out["_vtype"] = vtype
    if vtype == "image":
        raw_p = str(v.get("path") or v.get("file") or v.get("image") or "").strip()
        resolved = Path(raw_p)
        if raw_p and not resolved.is_file():
            for bd in base_dirs:
                cand = bd / raw_p
                if cand.is_file():
                    resolved = cand
                    break
        out["_resolved_path"] = resolved if raw_p else None
    elif vtype == "table":
        tbl = v.get("table")
        if isinstance(tbl, list) and tbl and isinstance(tbl[0], list):
            out["_headers"] = [str(x) for x in tbl[0]]
            out["_rows"] = tbl[1:]
        elif isinstance(tbl, dict):
            out["_headers"] = [str(x) for x in (tbl.get("headers") or [])]
            out["_rows"] = tbl.get("rows") or []
        else:
            out["_headers"] = [str(x) for x in (v.get("headers") or [])]
            out["_rows"] = v.get("rows") or []
    elif vtype == "chart":
        out["_chart"] = v.get("chart") if isinstance(v.get("chart"), dict) else v
    return out


def build_deck(
    spec_path: Path,
    rev_dir: Path,
    input_dir: Path | None = None,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Build an editable, template-bound PPTX deck + evidence_map + speaker_notes from deck_spec.json."""
    rev_dir.mkdir(parents=True, exist_ok=True)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    env_info = detect_environment(work_dir or rev_dir)

    base_dirs = [p for p in (spec_path.parent, work_dir, input_dir) if p is not None]
    tpl_raw = str(spec.get("template") or spec.get("template_path") or "").strip()
    tpl_path: Path | None = None
    if tpl_raw:
        cand = Path(tpl_raw)
        if cand.is_file():
            tpl_path = cand
        else:
            for bd in base_dirs:
                if (bd / tpl_raw).is_file():
                    tpl_path = bd / tpl_raw
                    break

    prs, theme = _load_clean_template(tpl_path)
    lang = str(spec.get("language") or "zh").lower()
    font_name = env_info["preferred_cjk_font"] if lang.startswith("zh") else env_info["preferred_latin_font"]
    W, H = theme["w_in"], theme["h_in"]
    margin_x = 0.58 if W >= 11.0 else 0.45
    content_w = W - 2 * margin_x
    top_safe = max(0.36, theme.get("top_chrome_in", 0.0) + 0.14)
    bottom_safe = max(0.52 if theme["has_master_footer"] else 0.42, theme.get("bottom_chrome_in", 0.0) + 0.10)

    slides_spec = spec.get("slides") or []
    evidence_slides: list[dict[str, Any]] = []
    notes_md_lines = [f"# Speaker Notes — {spec.get('title') or 'Academic Presentation'}\n"]
    advisories: list[dict[str, Any]] = []
    build_errors: list[dict[str, Any]] = []
    total_seconds = 0

    for idx, sl in enumerate(slides_spec, 1):
        role = str(sl.get("role") or ("cover" if idx == 1 else "content")).lower()
        layout = _pick_layout(prs, role)
        slide = prs.slides.add_slide(layout)
        has_real_title_ph = slide.shapes.title is not None and _layout_has_clean_title_ph(layout, W, H, is_cover=(role == "cover"))
        _clear_empty_placeholders(slide, keep_title=has_real_title_ph)

        title = str(sl.get("title") or f"Slide {idx}").strip()
        subtitle = str(sl.get("subtitle") or "").strip()
        claim = str(sl.get("claim") or "").strip()
        raw_bullets = sl.get("bullets") if sl.get("bullets") is not None else (sl.get("body") or [])
        bullets = [str(b).strip() for b in raw_bullets if str(b).strip()]
        cards = sl.get("cards") or []
        raw_visuals = sl.get("visuals") or []
        visuals = [_normalize_visual(v, base_dirs) for v in raw_visuals if isinstance(v, dict)]
        notes = str(sl.get("notes") or "").strip()
        seconds = int(sl.get("seconds") or (40 if role == "cover" else 60))
        total_seconds += seconds
        raw_src = sl.get("sources") or []
        sources = [raw_src] if isinstance(raw_src, str) else [str(s) for s in raw_src if str(s).strip()]

        rendered_visuals: list[dict[str, Any]] = []

        if role == "cover":
            # Clean executive cover: force TOP anchor & zero autofit on template TITLE placeholder so rule & subtitle never collide
            title_y = max(H * 0.14, top_safe + 0.38)
            title_w = content_w * 0.94
            title_pt = fit_title_font_pt(title, title_w, max_pt=32.0 if W >= 11 else 26.0, min_pt=20.0)
            t_lines = estimate_lines(title, title_w - 0.08, title_pt, bold=True)
            title_h = max(0.58, t_lines * (title_pt * 1.30 / 72.0) + 0.12)
            if has_real_title_ph and slide.shapes.title is not None:
                tb = slide.shapes.title
                tb.left, tb.top, tb.width, tb.height = Inches(margin_x), Inches(title_y), Inches(title_w), Inches(title_h)
            else:
                tb = slide.shapes.add_textbox(Inches(margin_x), Inches(title_y), Inches(title_w), Inches(title_h))
            tf = tb.text_frame
            _reset_text_frame(tf, anchor=MSO_ANCHOR.TOP, margin_lr_in=0.02, margin_tb_in=0.02)
            _add_formatted_paragraph(tf, title, title_pt, theme["text_primary"], font_name, first_para=True, bold_default=True, space_after_pt=0, line_spacing=1.15)

            rule_y = title_y + title_h + 0.16
            rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(margin_x), Inches(rule_y), Inches(2.2), Inches(0.06))
            rule.fill.solid()
            rule.fill.fore_color.rgb = _rgb(theme["accent1"])
            rule.line.fill.background()
            _no_shadow(rule)

            cur_y = rule_y + 0.24
            if subtitle or claim:
                sub_text = subtitle or claim
                sub_w = content_w * 0.92
                sub_pt = 16.0 if W >= 11 else 14.0
                sub_lines = estimate_lines(sub_text, sub_w - 0.08, sub_pt)
                sub_h = max(0.42, sub_lines * (sub_pt * 1.32 / 72.0) + 0.10)
                stb = slide.shapes.add_textbox(Inches(margin_x), Inches(cur_y), Inches(sub_w), Inches(sub_h))
                stf = stb.text_frame
                _reset_text_frame(stf, anchor=MSO_ANCHOR.TOP, margin_lr_in=0.02, margin_tb_in=0.02)
                _add_formatted_paragraph(stf, sub_text, sub_pt, theme["text_body"], font_name, first_para=True, space_after_pt=0, line_spacing=1.22)
                cur_y += sub_h + 0.16

            meta_line = str(sl.get("meta") or sl.get("authors") or "").strip()
            if meta_line:
                meta_w = content_w * 0.92
                meta_pt = 12.0 if W >= 11 else 11.0
                meta_lines = estimate_lines(meta_line, meta_w - 0.08, meta_pt)
                meta_h = max(0.32, meta_lines * (meta_pt * 1.32 / 72.0) + 0.08)
                mtb = slide.shapes.add_textbox(Inches(margin_x), Inches(cur_y), Inches(meta_w), Inches(meta_h))
                mtf = mtb.text_frame
                _reset_text_frame(mtf, anchor=MSO_ANCHOR.TOP, margin_lr_in=0.02, margin_tb_in=0.02)
                _add_formatted_paragraph(mtf, meta_line, meta_pt, theme["text_muted"], font_name, first_para=True, space_after_pt=0, line_spacing=1.18)
                cur_y += meta_h + 0.24

            # Render at most 3 ultra-clean highlight cards on cover if Agent supplied cover bullets
            if bullets and cur_y < H - bottom_safe - 1.15:
                show_b = bullets[:3]
                card_h = min(1.45, H - bottom_safe - cur_y - 0.15)
                gap = 0.20
                cw = (content_w - gap * (len(show_b) - 1)) / len(show_b)
                for ci, btxt in enumerate(show_b):
                    cx = margin_x + ci * (cw + gap)
                    cshape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(cx), Inches(cur_y), Inches(cw), Inches(card_h))
                    cshape.adjustments[0] = 0.06
                    cshape.fill.solid()
                    cshape.fill.fore_color.rgb = _rgb(theme["banner_bg"])
                    cshape.line.color.rgb = _rgb(theme["border_hex"])
                    cshape.line.width = Pt(0.75)
                    _no_shadow(cshape)
                    ctb = slide.shapes.add_textbox(Inches(cx + 0.12), Inches(cur_y + 0.10), Inches(cw - 0.24), Inches(card_h - 0.18))
                    ctf = ctb.text_frame
                    _reset_text_frame(ctf, anchor=MSO_ANCHOR.TOP, margin_lr_in=0.02, margin_tb_in=0.02)
                    c_pt = 11.5 if W >= 11 else 10.5
                    if estimate_lines(btxt, cw - 0.30, c_pt) * (c_pt * 1.24 / 72.0) > (card_h - 0.24):
                        c_pt = max(9.5, c_pt - 1.0)
                    _add_formatted_paragraph(ctf, btxt, c_pt, theme["text_body"], font_name, first_para=True, space_after_pt=0, line_spacing=1.18)
        else:
            # Standard academic content / conclusion slide: populate real TITLE placeholder with strict TOP anchor
            title_pt = fit_title_font_pt(title, content_w, max_pt=23.5 if W >= 11 else 20.5, min_pt=16.5)
            t_lines = estimate_lines(title, content_w - 0.08, title_pt, bold=True)
            title_h = max(0.52, min(1.05, t_lines * (title_pt * 1.28 / 72.0) + 0.10))
            if has_real_title_ph and slide.shapes.title is not None:
                ttb = slide.shapes.title
                ttb.left, ttb.top, ttb.width, ttb.height = Inches(margin_x), Inches(top_safe), Inches(content_w), Inches(title_h)
            else:
                ttb = slide.shapes.add_textbox(Inches(margin_x), Inches(top_safe), Inches(content_w), Inches(title_h))
            ttf = ttb.text_frame
            _reset_text_frame(ttf, anchor=MSO_ANCHOR.TOP, margin_lr_in=0.02, margin_tb_in=0.02)
            _add_formatted_paragraph(ttf, title, title_pt, theme["text_primary"], font_name, first_para=True, bold_default=True, space_after_pt=0, line_spacing=1.12)

            cur_y = top_safe + title_h + 0.08
            if claim:
                claim_pt = 12.5 if W >= 11 else 11.0
                c_lines = estimate_lines(claim, content_w - 0.32, claim_pt, bold=True)
                banner_h = max(0.46, min(0.86, c_lines * (claim_pt * 1.24 / 72.0) + 0.18))
                bg_bar = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(margin_x), Inches(cur_y), Inches(content_w), Inches(banner_h))
                bg_bar.adjustments[0] = 0.08
                bg_bar.fill.solid()
                bg_bar.fill.fore_color.rgb = _rgb(theme["banner_bg"])
                bg_bar.line.fill.background()
                _no_shadow(bg_bar)

                rail = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(margin_x), Inches(cur_y), Inches(0.08), Inches(banner_h))
                rail.fill.solid()
                rail.fill.fore_color.rgb = _rgb(theme["accent1"])
                rail.line.fill.background()
                _no_shadow(rail)

                ctb = slide.shapes.add_textbox(Inches(margin_x + 0.18), Inches(cur_y + 0.06), Inches(content_w - 0.28), Inches(banner_h - 0.10))
                ctf = ctb.text_frame
                ctf.word_wrap = True
                ctf.vertical_anchor = MSO_ANCHOR.MIDDLE
                _add_formatted_paragraph(ctf, claim, claim_pt, theme["text_primary"], font_name, first_para=True, bold_default=True, space_after_pt=0, line_spacing=1.15)
                cur_y += banner_h + 0.18

            body_h = max(1.8, H - bottom_safe - cur_y)

            # Prepare visuals (validate images & render charts upfront)
            ready_vis: list[dict[str, Any]] = []
            for v_i, v in enumerate(visuals):
                vt = v["_vtype"]
                cap = str(v.get("caption") or "").strip()
                if v.get("source") and str(v["source"]) not in cap:
                    cap = f"{cap} | {v['source']}" if cap else str(v["source"])
                if vt == "image":
                    rp = v.get("_resolved_path")
                    if rp is None or not Path(rp).is_file():
                        build_errors.append({"slide": idx, "code": "missing_image", "detail": f"Image not found: {v.get('path') or v.get('file')}"})
                        continue
                    rp_p = Path(rp)
                    if rp_p.suffix.lower() == ".pdf":
                        try:
                            rp_p = _rasterize_pdf_figure(rp_p, rev_dir / f"pdf_fig_s{idx}_{v_i+1}.png", dpi=300)
                        except Exception as exc:
                            build_errors.append({"slide": idx, "code": "pdf_figure_rasterize_failed", "detail": str(exc)})
                            continue
                    w_px, h_px, asp = _image_aspect(rp_p)
                    ready_vis.append({"kind": "image", "path": rp_p, "aspect": asp, "caption": cap, "dark_card": v.get("dark_card")})
                elif vt == "table":
                    ready_vis.append({"kind": "table", "headers": v["_headers"], "rows": v["_rows"], "caption": cap})
                elif vt == "chart":
                    cs = v["_chart"]
                    if str(cs.get("renderer") or "").lower() == "matplotlib":
                        c_png = rev_dir / f"chart_s{idx}_{v_i+1}.png"
                        ok, note = _render_chart_png(cs, c_png, theme, font_name)
                        if ok:
                            w_px, h_px, asp = _image_aspect(c_png)
                            ready_vis.append({"kind": "image", "path": c_png, "aspect": asp, "caption": cap, "dark_card": False})
                            continue
                    # Default: native vector, PowerPoint-editable OOXML chart (<c:chart>) — zero matplotlib dependency!
                    ready_vis.append({"kind": "chart", "spec": cs, "caption": cap})

            def _draw_vis(rv: dict[str, Any], vbox: tuple[float, float, float, float]) -> None:
                if rv["kind"] == "image":
                    rendered_visuals.append(_place_picture(slide, rv["path"], vbox, theme, rv["caption"], font_name, rv.get("dark_card")))
                elif rv["kind"] == "table":
                    rendered_visuals.append(_place_native_table(slide, rv["headers"], rv["rows"], vbox, theme, rv["caption"], font_name))
                elif rv["kind"] == "chart":
                    try:
                        # Advisory if multi-series category chart mixes scales differing by >10x on a single y-axis
                        cs_chk = rv["spec"]
                        sers_chk = cs_chk.get("series") or []
                        if len(sers_chk) >= 2 and str(cs_chk.get("chart_type") or "bar").lower() != "scatter":
                            maxes = [max((abs(float(x)) for x in (s.get("values") or []) if x is not None and str(x).strip().lower() not in ("", "none", "null", "nan", "n/a", "-", "—")), default=0.0) for s in sers_chk]
                            pos_m = [m for m in maxes if m > 0]
                            if len(pos_m) >= 2 and (max(pos_m) / min(pos_m)) > 10.0:
                                advisories.append({"slide": idx, "code": "mixed_chart_scale_notice", "detail": f"Chart series differ by >10x ({min(pos_m):.2g} vs {max(pos_m):.2g}) on one y-axis; prefer one unit/scale per chart or a native table."})
                        rendered_visuals.append(_place_native_chart(slide, rv["spec"], vbox, theme, rv["caption"], font_name))
                    except Exception as exc:
                        advisories.append({"slide": idx, "code": "chart_fallback_to_native_table", "detail": f"native chart error: {exc}"})
                        cs = rv["spec"]
                        cats = [str(c) for c in (cs.get("categories") or cs.get("labels") or [])]
                        ser = cs.get("series") or []
                        hdrs = [str(cs.get("xlabel") or "Category")] + [str(s.get("name") or f"S{k+1}") for k, s in enumerate(ser)]
                        trows = [
                            [cat] + [("—" if (ri >= len(s.get("values", [])) or s.get("values", [])[ri] is None) else str(s.get("values", [])[ri])) for s in ser]
                            for ri, cat in enumerate(cats)
                        ]
                        rendered_visuals.append(_place_native_table(slide, hdrs, trows, vbox, theme, rv["caption"], font_name))

            if not ready_vis:
                if cards:
                    _place_cards_grid(slide, cards, (margin_x, cur_y, content_w, body_h), theme, font_name)
                else:
                    _place_bullets(slide, bullets, (margin_x, cur_y, content_w, body_h), theme, font_name, max_pt=16.0 if W >= 11 else 14.0, min_pt=11.5)
            elif len(ready_vis) == 1:
                rv = ready_vis[0]
                is_wide = (rv["kind"] == "image" and rv.get("aspect", 1.5) >= 2.25) or (rv["kind"] == "table" and len(rv.get("headers", [])) >= 6)
                if not bullets:
                    _draw_vis(rv, (margin_x, cur_y, content_w, body_h))
                elif is_wide:
                    n_trows = len(rv.get("rows", [])) + (1 if rv.get("headers") else 0) if rv["kind"] == "table" else 0
                    max_top_frac = 0.24 if n_trows >= 9 else (0.28 if n_trows >= 6 else 0.36)
                    b_max_pt = 11.5 if n_trows >= 9 else (12.5 if max_top_frac < 0.32 else 13.5)
                    est_b_h = sum(
                        (estimate_lines("▸ " + str(b), content_w - 0.14, b_max_pt) * b_max_pt * 1.24 + 6.5) / 72.0
                        for b in bullets
                    ) + 0.08
                    top_h = min(body_h * max_top_frac, max(0.60, est_b_h))
                    _place_bullets(slide, bullets, (margin_x, cur_y, content_w, top_h), theme, font_name, max_pt=b_max_pt, min_pt=9.0)
                    _draw_vis(rv, (margin_x, cur_y + top_h + 0.08, content_w, body_h - top_h - 0.08))
                else:
                    gap = 0.28
                    left_w = content_w * 0.44
                    right_w = content_w - left_w - gap
                    _place_bullets(slide, bullets, (margin_x, cur_y, left_w, body_h), theme, font_name, max_pt=14.5 if W >= 11 else 12.5, min_pt=10.5)
                    _draw_vis(rv, (margin_x + left_w + gap, cur_y, right_w, body_h))
            else:
                # 2 visuals: NEVER crush a figure into a tiny postage stamp — place concise bullets on top + side-by-side visuals below
                advisories.append({"slide": idx, "code": "two_visuals_layout", "detail": "Placed two visuals side-by-side below bullets to keep both legible."})
                top_h = min(body_h * 0.34, max(1.0, len(bullets) * 0.34)) if bullets else 0.0
                if bullets:
                    _place_bullets(slide, bullets, (margin_x, cur_y, content_w, top_h), theme, font_name, max_pt=12.5, min_pt=10.0)
                vy = cur_y + (top_h + 0.12 if bullets else 0.0)
                vh = body_h - (top_h + 0.12 if bullets else 0.0)
                gap = 0.24
                vw = (content_w - gap) / 2.0
                _draw_vis(ready_vis[0], (margin_x, vy, vw, vh))
                _draw_vis(ready_vis[1], (margin_x + vw + gap, vy, vw, vh))

        # Add subtle page number only if template master lacks bottom footer/page-num
        if not theme["has_master_footer"]:
            ft = str(spec.get("footer") or "").strip()
            ft_text = f"{ft}  |  {idx} / {len(slides_spec)}" if ft else f"{idx} / {len(slides_spec)}"
            ftb = slide.shapes.add_textbox(Inches(margin_x), Inches(H - 0.36), Inches(content_w), Inches(0.26))
            ftf = ftb.text_frame
            _add_formatted_paragraph(ftf, ft_text, 9.0, theme["text_muted"], font_name, first_para=True, space_after_pt=0, align=PP_ALIGN.RIGHT)

        # Speaker notes
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
        notes_md_lines.append(f"## Slide {idx}: {title} ({seconds}s)\n")
        notes_md_lines.append((notes or "(No speaker notes provided)") + "\n")

        evidence_slides.append(
            {
                "slide_number": idx,
                "role": role,
                "title": title,
                "claim": claim or subtitle or title,
                "seconds": seconds,
                "sources": sources,
                "visuals": rendered_visuals,
                "from_slide": sl.get("from_slide"),
                "changes": str(sl.get("changes") or ""),
            }
        )

    deck_out = rev_dir / "deck.pptx"
    prs.save(str(deck_out))

    # Write structured evidence_map + markdown + speaker_notes
    ev_map = {
        "title": spec.get("title") or "",
        "slide_count": len(evidence_slides),
        "total_seconds": total_seconds,
        "template_mode": theme["template_mode"],
        "template_path": str(tpl_path) if tpl_path else None,
        "deck_sha256": sha256_file(deck_out),
        "slides": evidence_slides,
    }
    (rev_dir / "evidence_map.json").write_text(json.dumps(ev_map, ensure_ascii=False, indent=2), encoding="utf-8")

    ev_md = ["# Slide-by-Slide Evidence Map\n", "| Slide | Role | Title | Key Claim | Sources | Time |", "|---:|---|---|---|---|---:|"]
    for es in evidence_slides:
        src_s = "; ".join(es["sources"]) if es["sources"] else "—"
        ev_md.append(f"| {es['slide_number']} | {es['role']} | {es['title']} | {es['claim'][:90]} | {src_s} | {es['seconds']}s |")
    (rev_dir / "evidence_map.md").write_text("\n".join(ev_md) + "\n", encoding="utf-8")
    (rev_dir / "speaker_notes.md").write_text("\n".join(notes_md_lines), encoding="utf-8")
    (rev_dir / "deck_spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    report = {
        "status": "error" if build_errors else "ok",
        "deck_path": str(deck_out),
        "deck_sha256": ev_map["deck_sha256"],
        "slide_count": len(evidence_slides),
        "total_seconds": total_seconds,
        "template_mode": theme["template_mode"],
        "is_dark": theme["is_dark"],
        "font_used": font_name,
        "errors": build_errors,
        "advisories": advisories,
    }
    (rev_dir / "build_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
