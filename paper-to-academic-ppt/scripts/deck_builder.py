#!/usr/bin/env python3
"""deck_builder.py — Template-preserving editable .pptx generator & starting-deck adapter."""
from __future__ import annotations

import math
import re
import struct
from pathlib import Path
from typing import Any

from contract_utils import FIGURE_LAYOUT_ROLES, resolve_figure_image_path
from template_inspect import EMU_PER_INCH, choose_layout_for_role, inspect_pptx


def _hex_to_rgb(hex_color: str | None, default: tuple[int, int, int]) -> tuple[int, int, int]:
    if not hex_color or not isinstance(hex_color, str):
        return default
    h = hex_color.strip().lstrip("#")
    if len(h) == 6 and re.fullmatch(r"[0-9A-Fa-f]{6}", h):
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return default


def _image_pixel_size(img_path: Path) -> tuple[int, int]:
    """Read image (width, height) via Pillow or lightweight PNG/JPEG header parser."""
    try:
        from PIL import Image  # type: ignore
        with Image.open(img_path) as im:
            return int(im.width), int(im.height)
    except Exception:
        pass
    try:
        data = img_path.read_bytes()
        if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
            w, h = struct.unpack(">II", data[16:24])
            return max(1, int(w)), max(1, int(h))
    except Exception:
        pass
    return 1200, 800


def _visual_char_units(text: str) -> float:
    units = 0.0
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef":
            units += 1.85
        elif ch in "WM@#%&":
            units += 1.25
        elif ch in "il1.,;:'|! ":
            units += 0.55
        else:
            units += 1.0
    return units


def estimate_lines(text: str, box_width_in: float, font_pt: float) -> int:
    """Estimate wrapped line count conservatively for mixed Latin/CJK academic text."""
    usable_pt = max(72.0, (box_width_in - 0.16) * 72.0)
    # Approximate average Latin glyph width ≈ 0.54 * font_pt
    units_per_line = max(8.0, usable_pt / (font_pt * 0.54))
    total = 0
    for para in text.splitlines() or [""]:
        u = _visual_char_units(para.strip())
        total += max(1, int(math.ceil(u / units_per_line)))
    return total


def estimate_bullets_height_in(bullets: list[dict[str, Any]], box_width_in: float, font_pt: float) -> float:
    line_h_in = (font_pt * 1.32) / 72.0
    para_gap_in = (font_pt * 0.45) / 72.0
    total_h = 0.12
    for b in bullets:
        lvl = int(b.get("level", 0))
        indent_in = 0.25 * lvl
        txt = str(b.get("text", "")).strip()
        if not txt:
            continue
        b_pt = max(12.0, font_pt - (1.5 if lvl > 0 else 0.0))
        lines = estimate_lines(txt, max(1.0, box_width_in - indent_in - 0.2), b_pt)
        total_h += lines * line_h_in + para_gap_in
    return round(total_h, 3)


def fit_font_size(
    bullets: list[dict[str, Any]],
    box_width_in: float,
    box_height_in: float,
    start_pt: float = 17.0,
    min_pt: float = 13.5,
) -> tuple[float, bool]:
    """Select largest readable font size fitting the box; returns (font_pt, overflow_risk)."""
    pt = start_pt
    while pt >= min_pt - 0.01:
        if estimate_bullets_height_in(bullets, box_width_in, pt) <= box_height_in * 0.96:
            return round(pt, 1), False
        pt -= 1.0
    return round(min_pt, 1), True


def _delete_slide(prs: Any, slide_idx: int) -> None:
    """Safely delete a slide and its relationship without corrupting OOXML package parts."""
    sldIdLst = prs.slides._sldIdLst
    sldIds = list(sldIdLst)
    if 0 <= slide_idx < len(sldIds):
        sldId = sldIds[slide_idx]
        rId = sldId.rId
        prs.part.drop_rel(rId)
        sldIdLst.remove(sldId)


def _remove_shape(shape: Any) -> None:
    el = shape._element
    parent = el.getparent()
    if parent is not None:
        parent.remove(el)


def _rel_luminance(rgb: tuple[int, int, int]) -> float:
    def ch(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2])


def _ph_type_name(ph: Any) -> str:
    return str(ph.placeholder_format.type).split("(")[0].split(".")[-1].strip()


def _resolve_placeholder_box_in(ph: Any, slide_layout: Any) -> dict[str, float]:
    """Read a placeholder's true box without falling prey to duplicate-idx lookup collisions."""
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    xfrm = ph._element.find(".//a:xfrm", ns)
    if xfrm is not None:
        off = xfrm.find("a:off", ns)
        ext = xfrm.find("a:ext", ns)
        if off is not None and ext is not None:
            cx, cy = int(ext.attrib.get("cx", 0)), int(ext.attrib.get("cy", 0))
            if cx > 0 and cy > 0:
                return {
                    "left": float(int(off.attrib.get("x", 0))) / EMU_PER_INCH,
                    "top": float(int(off.attrib.get("y", 0))) / EMU_PER_INCH,
                    "width": float(cx) / EMU_PER_INCH,
                    "height": float(cy) / EMU_PER_INCH,
                }

    # Inherit from matching layout placeholder by (idx, type_name, name) rather than idx alone
    idx = int(ph.placeholder_format.idx)
    tname = _ph_type_name(ph)
    pname = (ph.name or "").strip().lower()
    candidates = list(slide_layout.placeholders) if slide_layout is not None else []
    matched = None
    for lph in candidates:
        if int(lph.placeholder_format.idx) == idx and _ph_type_name(lph) == tname:
            if (lph.name or "").strip().lower() == pname:
                matched = lph
                break
            if matched is None:
                matched = lph
    if matched is None:
        for lph in candidates:
            if _ph_type_name(lph) == tname:
                matched = lph
                break
    target = matched if matched is not None else ph
    return {
        "left": float(target.left or 0) / EMU_PER_INCH,
        "top": float(target.top or 0) / EMU_PER_INCH,
        "width": float(target.width or 0) / EMU_PER_INCH,
        "height": float(target.height or 0) / EMU_PER_INCH,
    }


def _boxes_overlap_ratio(a: dict[str, float], b: dict[str, float]) -> float:
    ax0, ay0, ax1, ay1 = a["left"], a["top"], a["left"] + a["width"], a["top"] + a["height"]
    bx0, by0, bx1, by1 = b["left"], b["top"], b["left"] + b["width"], b["top"] + b["height"]
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    min_area = max(1e-6, min(a["width"] * a["height"], b["width"] * b["height"]))
    return inter / min_area


def _resize_placeholder_height(ph: Any, new_height_in: float, slide_layout: Any = None, box_override: dict[str, float] | None = None) -> None:
    """Safely adjust a placeholder's height while copying its true left/top/width into xfrm."""
    from pptx.util import Inches  # type: ignore

    box = box_override if box_override is not None else _resolve_placeholder_box_in(ph, slide_layout)
    ph.left = Inches(box["left"])
    ph.top = Inches(box["top"])
    ph.width = Inches(box["width"])
    ph.height = Inches(new_height_in)


def _format_speaker_notes(slide_spec: dict[str, Any]) -> str:
    """Compile structured non-repetitive presenter notes into clean readable text."""
    ns = slide_spec.get("notes_structured")
    if isinstance(ns, dict):
        parts: list[str] = []
        if ns.get("opening_transition"):
            parts.append(f"[Transition] {str(ns['opening_transition']).strip()}")
        if ns.get("key_emphasis"):
            ke = ns["key_emphasis"]
            if isinstance(ke, list):
                parts.append("[Key Emphasis]\n- " + "\n- ".join(str(x).strip() for x in ke if str(x).strip()))
            else:
                parts.append(f"[Key Emphasis] {str(ke).strip()}")
        if ns.get("conditions_and_caveats"):
            parts.append(f"[Conditions & Caveats] {str(ns['conditions_and_caveats']).strip()}")
        if ns.get("qa_backup"):
            parts.append(f"[Q&A Backup] {str(ns['qa_backup']).strip()}")
        tsec = ns.get("time_allocation_sec")
        if isinstance(tsec, (int, float)) and tsec > 0:
            parts.append(f"[Pacing] ~{int(round(tsec))} sec")
        ev_refs = []
        for ev in slide_spec.get("evidence", []):
            if isinstance(ev, dict):
                tag = " / ".join(x for x in (ev.get("ref_id"), ev.get("anchor")) if x)
                if tag:
                    ev_refs.append(tag)
        if ev_refs:
            parts.append(f"[Evidence Sources] {', '.join(ev_refs)}")
        if parts:
            return "\n\n".join(parts)
    return str(slide_spec.get("speaker_notes", "")).strip()


def _normalize_bullets(raw_bullets: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_bullets, list):
        return out
    for item in raw_bullets:
        if isinstance(item, str) and item.strip():
            out.append({"text": item.strip(), "level": 0, "bold_prefix": None})
        elif isinstance(item, dict) and str(item.get("text", "")).strip():
            out.append({
                "text": str(item["text"]).strip(),
                "level": max(0, min(2, int(item.get("level", 0)))),
                "bold_prefix": item.get("bold_prefix"),
            })
    return out


def _write_bullets_to_frame(
    tf: Any,
    bullets: list[dict[str, Any]],
    font_pt: float,
    font_name: str | None,
    text_rgb: tuple[int, int, int] | None,
    accent_rgb: tuple[int, int, int] | None,
    add_bullet_prefix: bool = False,
) -> None:
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.text import MSO_AUTO_SIZE  # type: ignore
    from pptx.util import Pt  # type: ignore

    tf.clear()
    tf.word_wrap = True
    try:
        tf.auto_size = MSO_AUTO_SIZE.NONE
    except Exception:
        pass

    for idx, b in enumerate(bullets):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        lvl = int(b.get("level", 0))
        p.level = lvl
        p.space_after = Pt(6 if lvl == 0 else 4)
        p.space_before = Pt(2 if idx > 0 and lvl == 0 else 0)
        b_pt = max(12.5, font_pt - (1.5 if lvl > 0 else 0.0))

        prefix = b.get("bold_prefix")
        txt = b["text"]
        lead = ("• " if (add_bullet_prefix and lvl == 0) else ("  ◦ " if add_bullet_prefix else ""))

        if prefix and isinstance(prefix, str) and prefix.strip():
            r0 = p.add_run()
            r0.text = f"{lead}{prefix.strip()}: "
            r0.font.bold = True
            r0.font.size = Pt(b_pt)
            if font_name:
                r0.font.name = font_name
            if accent_rgb:
                r0.font.color.rgb = RGBColor(*accent_rgb)
            r1 = p.add_run()
            r1.text = txt
            r1.font.size = Pt(b_pt)
            if font_name:
                r1.font.name = font_name
            if text_rgb:
                r1.font.color.rgb = RGBColor(*text_rgb)
        else:
            r = p.add_run()
            r.text = f"{lead}{txt}"
            r.font.size = Pt(b_pt)
            if font_name:
                r.font.name = font_name
            if text_rgb:
                r.font.color.rgb = RGBColor(*text_rgb)


def _place_fitted_image(
    slide: Any,
    img_path: Path,
    box: dict[str, float],
    caption: str,
    font_name: str | None,
    muted_rgb: tuple[int, int, int],
    border_rgb: tuple[int, int, int],
) -> dict[str, Any]:
    """Place an image preserving exact aspect ratio inside box, with clean caption strip below."""
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.shapes import MSO_SHAPE  # type: ignore
    from pptx.enum.text import PP_ALIGN  # type: ignore
    from pptx.util import Inches, Pt  # type: ignore

    cap_h = 0.44 if caption else 0.0
    avail_w = max(0.8, box["width"] - 0.08)
    avail_h = max(0.8, box["height"] - cap_h - 0.08)

    pw, ph = _image_pixel_size(img_path)
    img_ratio = pw / max(1, ph)
    box_ratio = avail_w / max(0.01, avail_h)

    if img_ratio >= box_ratio:
        disp_w = avail_w
        disp_h = avail_w / img_ratio
    else:
        disp_h = avail_h
        disp_w = avail_h * img_ratio

    left = box["left"] + (box["width"] - disp_w) / 2.0
    top = box["top"] + (avail_h - disp_h) / 2.0

    # Subtle framing rectangle behind image for clean visual polish
    bg = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE,
        Inches(left - 0.03), Inches(top - 0.03),
        Inches(disp_w + 0.06), Inches(disp_h + 0.06),
    )
    bg.shadow.inherit = False
    bg.fill.solid()
    bg.fill.fore_color.rgb = RGBColor(255, 255, 255)
    bg.line.color.rgb = RGBColor(*border_rgb)
    bg.line.width = Pt(0.75)

    slide.shapes.add_picture(str(img_path), Inches(left), Inches(top), width=Inches(disp_w), height=Inches(disp_h))

    if caption:
        cap_top = top + disp_h + 0.05
        cap_box = slide.shapes.add_textbox(Inches(box["left"]), Inches(cap_top), Inches(box["width"]), Inches(cap_h))
        tf = cap_box.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = caption[:180]
        r.font.size = Pt(10.5)
        r.font.italic = True
        if font_name:
            r.font.name = font_name
        r.font.color.rgb = RGBColor(*muted_rgb)

    return {
        "image_path": str(img_path),
        "natural_px": [pw, ph],
        "placed_in": [round(left, 3), round(top, 3), round(disp_w, 3), round(disp_h, 3)],
        "aspect_preserved": True,
    }


def _place_native_table(
    slide: Any,
    table_spec: dict[str, Any],
    box: dict[str, float],
    font_name: str | None,
    header_rgb: tuple[int, int, int],
    body_rgb: tuple[int, int, int],
    zebra_rgb: tuple[int, int, int],
    is_dark: bool = False,
) -> dict[str, Any]:
    """Render a crisp, editable native PowerPoint table inside box."""
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
    from pptx.util import Inches, Pt  # type: ignore

    headers = [str(h) for h in table_spec.get("headers", [])]
    rows = [[str(c) for c in r] for r in table_spec.get("rows", [])]
    if not headers and rows:
        headers = rows[0]
        rows = rows[1:]
    ncols = max(1, len(headers), *(len(r) for r in rows) if rows else [1])
    nrows = 1 + len(rows)

    warnings: list[str] = []
    if nrows > 8:
        warnings.append(f"Table has {nrows} rows (>8); consider distilling to key rows for readability.")
    if ncols > 6:
        warnings.append(f"Table has {ncols} columns (>6); consider distilling columns.")

    cap = str(table_spec.get("caption", "")).strip()
    cap_h = 0.36 if cap else 0.0
    tbl_h = min(box["height"] - cap_h - 0.06, max(1.2, nrows * 0.48))
    tbl_shape = slide.shapes.add_table(nrows, ncols, Inches(box["left"]), Inches(box["top"]), Inches(box["width"]), Inches(tbl_h))
    tbl = tbl_shape.table

    font_pt = 12.5 if (nrows <= 6 and ncols <= 5) else 11.0
    highlight_row = table_spec.get("highlight_row")

    for c in range(ncols):
        cell = tbl.cell(0, c)
        cell.fill.solid()
        cell.fill.fore_color.rgb = RGBColor(*header_rgb)
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf = cell.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER if c > 0 else PP_ALIGN.LEFT
        r = p.add_run()
        r.text = headers[c] if c < len(headers) else ""
        r.font.bold = True
        r.font.size = Pt(font_pt)
        r.font.color.rgb = RGBColor(255, 255, 255)
        if font_name:
            r.font.name = font_name

    odd_row_rgb = (22, 35, 56) if is_dark else (255, 255, 255)
    hl_row_rgb = (30, 64, 110) if is_dark else (235, 244, 255)
    cap_rgb = (203, 213, 225) if is_dark else (90, 102, 118)

    for r_idx, row in enumerate(rows, start=1):
        is_hl = (highlight_row is not None and (r_idx - 1 == highlight_row))
        for c in range(ncols):
            cell = tbl.cell(r_idx, c)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            if is_hl:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor(*hl_row_rgb)
            elif r_idx % 2 == 0:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor(*zebra_rgb)
            else:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor(*odd_row_rgb)
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if c > 0 else PP_ALIGN.LEFT
            run = p.add_run()
            run.text = row[c] if c < len(row) else ""
            run.font.size = Pt(font_pt)
            run.font.bold = bool(is_hl or c == 0)
            run.font.color.rgb = RGBColor(*body_rgb)
            if font_name:
                run.font.name = font_name

    if cap:
        tb = slide.shapes.add_textbox(Inches(box["left"]), Inches(box["top"] + tbl_h + 0.06), Inches(box["width"]), Inches(cap_h))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = cap[:200]
        r.font.size = Pt(10.5)
        r.font.italic = True
        r.font.color.rgb = RGBColor(*cap_rgb)
        if font_name:
            r.font.name = font_name

    return {"rows": nrows, "cols": ncols, "font_pt": font_pt, "warnings": warnings}


def _add_clean_fallback_chrome(
    slide: Any,
    slide_w: float,
    slide_h: float,
    slide_num: int,
    total_slides: int,
    footer_text: str,
    primary_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
    muted_rgb: tuple[int, int, int],
    font_name: str | None,
    is_title_slide: bool,
) -> None:
    """When NO organizer template is provided, add subtle restrained academic header/footer chrome."""
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.shapes import MSO_SHAPE  # type: ignore
    from pptx.enum.text import PP_ALIGN  # type: ignore
    from pptx.util import Inches, Pt  # type: ignore

    if is_title_slide:
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(slide_w), Inches(0.22))
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor(*primary_rgb)
        bar.line.fill.background()
        acc = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.8), Inches(4.55), Inches(2.2), Inches(0.06))
        acc.fill.solid()
        acc.fill.fore_color.rgb = RGBColor(*accent_rgb)
        acc.line.fill.background()
        return

    # Thin top accent bar
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(slide_w), Inches(0.08))
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor(*primary_rgb)
    bar.line.fill.background()

    # Thin divider under title region
    rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.65), Inches(1.18), Inches(slide_w - 1.3), Inches(0.02))
    rule.fill.solid()
    rule.fill.fore_color.rgb = RGBColor(218, 226, 236)
    rule.line.fill.background()

    # Subtle bottom footer + slide number
    ft = slide.shapes.add_textbox(Inches(0.65), Inches(slide_h - 0.42), Inches(slide_w - 2.2), Inches(0.30))
    p = ft.text_frame.paragraphs[0]
    r = p.add_run()
    r.text = footer_text[:110]
    r.font.size = Pt(9.5)
    r.font.color.rgb = RGBColor(*muted_rgb)
    if font_name:
        r.font.name = font_name

    pg = slide.shapes.add_textbox(Inches(slide_w - 1.4), Inches(slide_h - 0.42), Inches(0.75), Inches(0.30))
    p2 = pg.text_frame.paragraphs[0]
    p2.alignment = PP_ALIGN.RIGHT
    r2 = p2.add_run()
    r2.text = f"{slide_num} / {total_slides}"
    r2.font.size = Pt(9.5)
    r2.font.bold = True
    r2.font.color.rgb = RGBColor(*primary_rgb)
    if font_name:
        r2.font.name = font_name


def _set_title_safely(
    title_shape: Any,
    title_text: str,
    box_w: float,
    box_h: float,
    font_name: str | None,
    color_rgb: tuple[int, int, int] | None,
    is_cover: bool,
) -> dict[str, Any]:
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.text import MSO_AUTO_SIZE  # type: ignore
    from pptx.util import Pt  # type: ignore

    tf = title_shape.text_frame
    tf.clear()
    tf.word_wrap = True
    try:
        tf.auto_size = MSO_AUTO_SIZE.NONE
    except Exception:
        pass

    start_pt = 32.0 if is_cover else 24.0
    min_pt = 22.0 if is_cover else 18.0
    chosen_pt = start_pt
    max_lines = 3 if is_cover else 2
    while chosen_pt > min_pt:
        if estimate_lines(title_text, box_w, chosen_pt) <= max_lines:
            break
        chosen_pt -= 2.0

    est_lines = estimate_lines(title_text, box_w, chosen_pt)
    est_h = est_lines * (chosen_pt * 1.25 / 72.0) + 0.10
    overflow_risk = est_h > box_h * 1.08

    p = tf.paragraphs[0]
    r = p.add_run()
    r.text = title_text
    r.font.size = Pt(chosen_pt)
    r.font.bold = True
    if font_name:
        r.font.name = font_name
    if color_rgb:
        r.font.color.rgb = RGBColor(*color_rgb)

    return {"font_pt": chosen_pt, "estimated_lines": est_lines, "overflow_risk": overflow_risk}


def build_presentation(
    deck_plan: dict[str, Any],
    output_pptx: Path,
    template_pptx: Path | None = None,
    starting_deck_pptx: Path | None = None,
    installed_fonts: dict[str, Any] | None = None,
    use_fallback_font_if_missing: bool = False,
    work_dir: Path | None = None,
    visual_registry: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build or adapt an editable .pptx strictly honoring template masters, layouts, and aspect ratios."""
    slides_plan = deck_plan.get("slides", [])
    if not isinstance(slides_plan, list) or not slides_plan:
        raise ValueError("deck_plan.slides must be a non-empty list.")

    # Choose base .pptx: starting_deck takes priority in adapt mode, else template
    base_pptx = starting_deck_pptx if (starting_deck_pptx and starting_deck_pptx.is_file()) else template_pptx
    has_template = bool(base_pptx and base_pptx.is_file())
    adapt_mode = bool(
        starting_deck_pptx and starting_deck_pptx.is_file()
        and any(s.get("action") in ("keep_existing", "update_existing") for s in slides_plan)
    )

    try:
        from pptx import Presentation  # type: ignore
        from pptx.dml.color import RGBColor  # type: ignore
        from pptx.util import Inches, Pt  # type: ignore
    except ImportError as exc:
        return {
            "status": "pptx_lib_unavailable",
            "error": f"python_pptx_missing: {exc}",
            "output_pptx": None,
            "slides_built": 0,
            "template_used": str(base_pptx.resolve()) if (has_template and base_pptx) else None,
            "adapt_mode": adapt_mode,
            "slide_dimensions_in": None,
            "font_policy": "unavailable_without_python_pptx",
            "template_missing_fonts": [],
            "slides_build_log": [],
            "change_records": [
                {
                    "action": "pptx_build_skipped",
                    "detail": f"python-pptx unavailable ({exc}); skipped binary .pptx generation and retained honest companion deliverables.",
                }
            ],
            "warnings": [f"python-pptx is not installed ({exc}); editable .pptx was not generated."],
            "errors": [],
        }

    template_info: dict[str, Any] = {}
    if has_template and base_pptx is not None:
        template_info = inspect_pptx(base_pptx, installed_fonts=installed_fonts)
        prs = Presentation(str(base_pptx))
    else:
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        template_info = {
            "available": False,
            "slide_width_in": 13.333,
            "slide_height_in": 7.5,
            "aspect_ratio": "16:9",
            "theme": {"colors": {}, "fonts": {}},
            "layouts": [],
            "role_to_layout_indices": {},
            "fonts_audit": {"missing_fonts": [], "recommended_fallback_latin": None, "recommended_fallback_cjk": None},
        }

    slide_w = round(float(prs.slide_width) / EMU_PER_INCH, 3)
    slide_h = round(float(prs.slide_height) / EMU_PER_INCH, 3)

    theme_colors = template_info.get("theme", {}).get("colors", {})
    bg_rgb = _hex_to_rgb(theme_colors.get("lt1"), (255, 255, 255))
    is_dark_theme = has_template and (_rel_luminance(bg_rgb) < 0.25)

    if is_dark_theme:
        primary_rgb = _hex_to_rgb(theme_colors.get("dk2"), (226, 232, 240))
        accent_rgb = _hex_to_rgb(theme_colors.get("accent1") or theme_colors.get("accent2"), (56, 189, 248))
        body_rgb = _hex_to_rgb(theme_colors.get("dk1"), (248, 250, 252))
        if _rel_luminance(body_rgb) < 0.5:
            body_rgb = (248, 250, 252)
        table_header_rgb = (30, 58, 138)
        muted_rgb = (203, 213, 225)
        border_rgb = (71, 85, 105)
        zebra_rgb = (30, 46, 74)
    else:
        primary_rgb = _hex_to_rgb(theme_colors.get("dk2") or theme_colors.get("accent1"), (27, 54, 93))
        accent_rgb = _hex_to_rgb(theme_colors.get("accent1") or theme_colors.get("accent2"), (43, 108, 176))
        body_rgb = _hex_to_rgb(theme_colors.get("dk1"), (26, 32, 44))
        table_header_rgb = primary_rgb
        muted_rgb = (82, 96, 112)
        border_rgb = (212, 222, 232)
        zebra_rgb = (247, 250, 252)

    # Determine font policy: inherit template fonts by default; only override when no template or explicit fallback requested
    fonts_audit = template_info.get("fonts_audit", {})
    lang = str(deck_plan.get("language", "en")).lower()
    explicit_font: str | None = None
    font_policy = "inherit_template_fonts"
    if not has_template:
        explicit_font = (
            fonts_audit.get("recommended_fallback_cjk") if lang in ("zh", "bilingual")
            else fonts_audit.get("recommended_fallback_latin")
        ) or ("Noto Sans CJK SC" if lang in ("zh", "bilingual") else "DejaVu Sans")
        font_policy = f"standalone_safe_font:{explicit_font}"
    elif use_fallback_font_if_missing and fonts_audit.get("missing_fonts"):
        explicit_font = (
            fonts_audit.get("recommended_fallback_cjk") if lang in ("zh", "bilingual")
            else fonts_audit.get("recommended_fallback_latin")
        )
        if explicit_font:
            font_policy = f"missing_template_font_substituted:{explicit_font}"

    build_log: list[dict[str, Any]] = []
    warnings: list[str] = []
    build_errors: list[dict[str, Any]] = []
    change_records: list[dict[str, Any]] = []
    total_slides = len(slides_plan)
    footer_default = str(deck_plan.get("footer_text") or deck_plan.get("deck_title") or "")[:90]

    # Clear template sample slides when NOT adapting an existing deck
    if has_template and not adapt_mode and len(prs.slides) > 0:
        removed_cnt = len(prs.slides)
        for i in range(removed_cnt - 1, -1, -1):
            _delete_slide(prs, i)
        change_records.append({
            "action": "clear_template_sample_slides",
            "detail": f"Removed {removed_cnt} placeholder/sample slide(s) from template while preserving SlideMaster, SlideLayouts, theme colors, and footers.",
        })

    # In adapt_mode, keep/update mapped slides and drop unreferenced old slides cleanly
    if adapt_mode:
        keep_map: dict[int, dict[str, Any]] = {}
        for sp in slides_plan:
            if sp.get("action") in ("keep_existing", "update_existing") and isinstance(sp.get("source_slide_number"), int):
                keep_map[sp["source_slide_number"]] = sp
        orig_count = len(prs.slides)
        for s_num in range(orig_count, 0, -1):
            if s_num not in keep_map:
                _delete_slide(prs, s_num - 1)
                change_records.append({"action": "delete_existing_slide", "source_slide_number": s_num})
            else:
                spec = keep_map[s_num]
                if spec.get("action") == "update_existing":
                    slide = prs.slides[s_num - 1]
                    if slide.shapes.title is not None and spec.get("title"):
                        _set_title_safely(
                            slide.shapes.title, str(spec["title"]),
                            float(slide.shapes.title.width) / EMU_PER_INCH,
                            float(slide.shapes.title.height) / EMU_PER_INCH,
                            explicit_font, None if has_template else primary_rgb, False,
                        )
                    notes_str = _format_speaker_notes(spec)
                    if notes_str:
                        slide.notes_slide.notes_text_frame.text = notes_str
                    change_records.append({"action": "update_existing_slide", "source_slide_number": s_num, "title": spec.get("title")})
                else:
                    notes_str = _format_speaker_notes(spec)
                    if notes_str:
                        prs.slides[s_num - 1].notes_slide.notes_text_frame.text = notes_str
                    change_records.append({"action": "keep_existing_slide", "source_slide_number": s_num})

    # Build new slides
    for idx_in_plan, spec in enumerate(slides_plan, start=1):
        if adapt_mode and spec.get("action") in ("keep_existing", "update_existing"):
            build_log.append({
                "slide_number": idx_in_plan,
                "action": spec.get("action"),
                "source_slide_number": spec.get("source_slide_number"),
                "title": spec.get("title"),
                "overflow_risk": False,
                "placeholder_fallback": False,
            })
            continue

        desired_role = str(spec.get("layout_role") or ("title_slide" if idx_in_plan == 1 else "content_single"))
        if has_template and template_info.get("layouts"):
            layout_idx, layout_meta, layout_fallback = choose_layout_for_role(template_info, desired_role)
            slide_layout = prs.slide_layouts[layout_idx]
            safe_canvas = layout_meta.get("safe_canvas_in", {"left": 0.65, "top": 1.45, "width": slide_w - 1.3, "height": slide_h - 2.05})
        else:
            # Standard blank/title layout in blank python-pptx Presentation
            layout_idx = 6 if len(prs.slide_layouts) > 6 else 0
            layout_meta = {"name": prs.slide_layouts[layout_idx].name, "placeholders": []}
            layout_fallback = False
            slide_layout = prs.slide_layouts[layout_idx]
            safe_canvas = {"left": 0.65, "top": 1.38, "width": slide_w - 1.3, "height": slide_h - 1.98}

        slide = prs.slides.add_slide(slide_layout)
        is_cover = (desired_role == "title_slide")
        is_section = (desired_role == "section_header")

        if not has_template:
            _add_clean_fallback_chrome(
                slide, slide_w, slide_h, idx_in_plan, total_slides,
                footer_default, primary_rgb, accent_rgb, muted_rgb, explicit_font, is_cover,
            )

        # Classify placeholders actually instantiated on this slide
        title_ph = None
        subtitle_ph = None
        content_phs: list[Any] = []
        picture_phs: list[Any] = []
        footer_ph = None
        for ph in slide.placeholders:
            tname = _ph_type_name(ph)
            if tname in ("TITLE", "CENTER_TITLE"):
                title_ph = ph
            elif tname == "SUBTITLE":
                subtitle_ph = ph
            elif tname == "PICTURE":
                picture_phs.append(ph)
            elif tname in ("BODY", "OBJECT", "CHART", "TABLE"):
                content_phs.append(ph)
            elif tname == "FOOTER":
                footer_ph = ph
        content_phs.sort(key=lambda p: (_resolve_placeholder_box_in(p, slide_layout)["left"], _resolve_placeholder_box_in(p, slide_layout)["top"]))
        used_phs: set[Any] = set()

        title_text = str(spec.get("title") or f"Slide {idx_in_plan}").strip()
        title_info: dict[str, Any] = {"font_pt": 24.0, "estimated_lines": 1, "overflow_risk": False}
        title_box: dict[str, float] | None = None

        if title_ph is not None:
            title_box = _resolve_placeholder_box_in(title_ph, slide_layout)
            title_info = _set_title_safely(
                title_ph, title_text, title_box["width"], title_box["height"], explicit_font,
                None if has_template else primary_rgb, is_cover,
            )
            used_phs.add(title_ph._element)
        else:
            t_top = 1.55 if is_cover else 0.24
            t_h = 1.65 if is_cover else 0.88
            tb = slide.shapes.add_textbox(Inches(0.65), Inches(t_top), Inches(slide_w - 1.3), Inches(t_h))
            title_box = {"left": 0.65, "top": t_top, "width": slide_w - 1.3, "height": t_h}
            title_info = _set_title_safely(tb, title_text, slide_w - 1.3, t_h, explicit_font, primary_rgb, is_cover)

        # Exclude any malformed content placeholder whose resolved box overlaps the title placeholder
        layout_idx_counts: dict[int, int] = {}
        for lph in slide_layout.placeholders:
            li_k = int(lph.placeholder_format.idx)
            layout_idx_counts[li_k] = layout_idx_counts.get(li_k, 0) + 1
        safe_content_phs: list[Any] = []
        for cph in content_phs:
            cbox = _resolve_placeholder_box_in(cph, slide_layout)
            if title_box is not None and _boxes_overlap_ratio(cbox, title_box) > 0.15:
                continue
            # If this placeholder shares an idx with another placeholder in the layout, pin its true xfrm now
            if layout_idx_counts.get(int(cph.placeholder_format.idx), 0) > 1:
                _resize_placeholder_height(cph, cbox["height"], slide_layout=slide_layout, box_override=cbox)
            safe_content_phs.append(cph)
        content_phs = safe_content_phs

        if footer_ph is not None and footer_default and not is_cover:
            try:
                footer_ph.text = footer_default
                used_phs.add(footer_ph._element)
            except Exception:
                pass

        bullets = _normalize_bullets(spec.get("bullets"))
        right_bullets = _normalize_bullets(spec.get("right_bullets"))
        figures = [f for f in (spec.get("figures") or []) if isinstance(f, dict)]
        table_spec = spec.get("table") if isinstance(spec.get("table"), dict) else None
        key_takeaway = str(spec.get("key_takeaway") or "").strip()

        # Resolve all declared figures uniformly (supports image_path/asset_path/path/file_path/file/src + ref_id lookup)
        resolved_figs: list[tuple[dict[str, Any], Path, str]] = []
        for f_idx, fspec in enumerate(figures, start=1):
            rpath, rsrc, rerr = resolve_figure_image_path(fspec, work_dir=work_dir, visual_registry=visual_registry)
            if rpath is not None:
                resolved_figs.append((fspec, rpath, rsrc or "image_path"))
                if rsrc and rsrc != "image_path":
                    change_records.append({
                        "action": "figure_path_resolved_alias",
                        "slide_number": idx_in_plan,
                        "detail": f"Resolved figure #{f_idx} ({fspec.get('ref_id') or 'unnamed'}) via {rsrc} -> {rpath}",
                    })
            else:
                build_errors.append({
                    "slide_number": idx_in_plan,
                    "code": "missing_figure_image",
                    "detail": f"Slide {idx_in_plan} figure #{f_idx} ({fspec.get('ref_id') or 'unnamed'}): {rerr}",
                })

        if desired_role in FIGURE_LAYOUT_ROLES and not figures:
            build_errors.append({
                "slide_number": idx_in_plan,
                "code": "figure_role_without_figures",
                "detail": f"Slide {idx_in_plan} uses layout_role='{desired_role}' but declares no figures[] entries.",
            })
        elif desired_role in FIGURE_LAYOUT_ROLES and not resolved_figs:
            build_errors.append({
                "slide_number": idx_in_plan,
                "code": "figure_slide_no_image_embedded",
                "detail": f"Slide {idx_in_plan} uses layout_role='{desired_role}' but zero declared figures resolved to valid image files.",
            })

        slide_overflow = bool(title_info.get("overflow_risk"))
        placeholder_fallback = bool(layout_fallback)
        placed_images: list[dict[str, Any]] = []
        table_info: dict[str, Any] | None = None
        body_font_pt: float | None = None

        # Reserve bottom takeaway / evidence strip when key_takeaway is present on content slides
        canvas = dict(safe_canvas)
        takeaway_h = 0.48 if (key_takeaway and not is_cover and not is_section) else 0.0
        if takeaway_h > 0:
            canvas["height"] = round(max(2.0, canvas["height"] - takeaway_h - 0.10), 3)

        # ---- COVER / SECTION SLIDE ----
        if is_cover or is_section:
            subtitle_lines = [str(spec.get("subtitle", "")).strip()] if spec.get("subtitle") else []
            if spec.get("authors_or_meta"):
                subtitle_lines.append(str(spec["authors_or_meta"]).strip())
            if spec.get("venue_or_context"):
                subtitle_lines.append(str(spec["venue_or_context"]).strip())
            if not subtitle_lines and bullets:
                subtitle_lines = [b["text"] for b in bullets[:3]]
            sub_txt = "\n".join(x for x in subtitle_lines if x)
            if sub_txt:
                if subtitle_ph is not None:
                    tf = subtitle_ph.text_frame
                    tf.clear()
                    tf.word_wrap = True
                    p = tf.paragraphs[0]
                    r = p.add_run()
                    r.text = sub_txt
                    r.font.size = Pt(16)
                    if explicit_font:
                        r.font.name = explicit_font
                    used_phs.add(subtitle_ph._element)
                else:
                    sb = slide.shapes.add_textbox(Inches(0.8), Inches(3.45 if is_cover else 3.2), Inches(slide_w - 1.6), Inches(1.8))
                    tf = sb.text_frame
                    tf.word_wrap = True
                    p = tf.paragraphs[0]
                    r = p.add_run()
                    r.text = sub_txt
                    r.font.size = Pt(16)
                    r.font.color.rgb = RGBColor(*muted_rgb)
                    if explicit_font:
                        r.font.name = explicit_font

        # ---- MULTI-FIGURE SLIDE (2 or 3 figures side-by-side) ----
        elif (desired_role == "multi_figure" or len(resolved_figs) >= 2) and resolved_figs:
            top_bullets_h = 0.0
            if bullets:
                top_bullets_h = min(1.35, estimate_bullets_height_in(bullets[:3], canvas["width"], 14.5) + 0.08)
                tb = slide.shapes.add_textbox(Inches(canvas["left"]), Inches(canvas["top"]), Inches(canvas["width"]), Inches(top_bullets_h))
                bpt, bov = fit_font_size(bullets[:3], canvas["width"], top_bullets_h, start_pt=15.0, min_pt=13.0)
                body_font_pt = bpt
                slide_overflow = slide_overflow or bov
                _write_bullets_to_frame(tb.text_frame, bullets[:3], bpt, explicit_font, body_rgb, accent_rgb, add_bullet_prefix=True)
                placeholder_fallback = True

            fig_top = canvas["top"] + top_bullets_h + (0.10 if top_bullets_h > 0 else 0.0)
            fig_h = max(1.6, canvas["height"] - top_bullets_h - (0.10 if top_bullets_h > 0 else 0.0))
            n_figs = max(1, min(3, len(resolved_figs)))
            gutter = 0.22
            slot_w = (canvas["width"] - gutter * (n_figs - 1)) / n_figs
            for fi, (fspec, img_path, _rsrc) in enumerate(resolved_figs[:3]):
                slot = {"left": canvas["left"] + fi * (slot_w + gutter), "top": fig_top, "width": slot_w, "height": fig_h}
                cap = _build_figure_caption(fspec)
                try:
                    placed_images.append(_place_fitted_image(slide, img_path, slot, cap, explicit_font, muted_rgb, border_rgb))
                except Exception as exc:
                    build_errors.append({"slide_number": idx_in_plan, "code": "image_embed_failed", "detail": f"Failed to embed {img_path}: {exc}"})

        # ---- FIGURE-FOCUS HERO SLIDE (1 dominant figure + optional compact top bullets) ----
        elif desired_role == "figure_focus" and resolved_figs:
            fspec, img_path, _rsrc = resolved_figs[0]
            top_bullets_h = 0.0
            if bullets:
                top_bullets_h = min(1.25, estimate_bullets_height_in(bullets[:2], canvas["width"], 14.5) + 0.08)
                tb = slide.shapes.add_textbox(Inches(canvas["left"]), Inches(canvas["top"]), Inches(canvas["width"]), Inches(top_bullets_h))
                bpt, bov = fit_font_size(bullets[:2], canvas["width"], top_bullets_h, start_pt=15.0, min_pt=13.0)
                body_font_pt = bpt
                slide_overflow = slide_overflow or bov
                _write_bullets_to_frame(tb.text_frame, bullets[:2], bpt, explicit_font, body_rgb, accent_rgb, add_bullet_prefix=True)
                placeholder_fallback = has_template
            fig_top = canvas["top"] + top_bullets_h + (0.10 if top_bullets_h > 0 else 0.0)
            fig_h = max(1.8, canvas["height"] - top_bullets_h - (0.10 if top_bullets_h > 0 else 0.0))
            slot = {"left": canvas["left"], "top": fig_top, "width": canvas["width"], "height": fig_h}
            try:
                placed_images.append(_place_fitted_image(slide, img_path, slot, _build_figure_caption(fspec), explicit_font, muted_rgb, border_rgb))
            except Exception as exc:
                build_errors.append({"slide_number": idx_in_plan, "code": "image_embed_failed", "detail": f"Failed to embed {img_path}: {exc}"})

        # ---- TEXT + SINGLE FIGURE SLIDE ----
        elif resolved_figs:
            fspec, img_path, _rsrc = resolved_figs[0]
            # Prefer two-column placeholders if layout provides them
            if len(content_phs) >= 2:
                left_ph, right_ph = content_phs[0], content_phs[1]
                lbox = _resolve_placeholder_box_in(left_ph, slide_layout)
                lw, lh = lbox["width"], lbox["height"]
                if takeaway_h > 0:
                    lh = max(1.8, lh - takeaway_h - 0.12)
                    _resize_placeholder_height(left_ph, lh, slide_layout=slide_layout, box_override=lbox)
                bpt, bov = fit_font_size(bullets, lw, lh, start_pt=16.5, min_pt=13.5)
                body_font_pt = bpt
                slide_overflow = slide_overflow or bov
                _write_bullets_to_frame(left_ph.text_frame, bullets, bpt, explicit_font, None if has_template else body_rgb, accent_rgb, add_bullet_prefix=False)
                used_phs.add(left_ph._element)

                rraw = _resolve_placeholder_box_in(right_ph, slide_layout)
                rbox = {
                    "left": rraw["left"],
                    "top": rraw["top"],
                    "width": rraw["width"],
                    "height": max(1.8, rraw["height"] - (takeaway_h + 0.12 if takeaway_h > 0 else 0.0)),
                }
                _remove_shape(right_ph)
                used_phs.add(right_ph._element)
                try:
                    placed_images.append(_place_fitted_image(slide, img_path, rbox, _build_figure_caption(fspec), explicit_font, muted_rgb, border_rgb))
                except Exception as exc:
                    build_errors.append({"slide_number": idx_in_plan, "code": "image_embed_failed", "detail": f"Failed to embed {img_path}: {exc}"})
            elif len(content_phs) >= 1 and picture_phs:
                left_ph, pic_ph = content_phs[0], picture_phs[0]
                lbox = _resolve_placeholder_box_in(left_ph, slide_layout)
                lw, lh = lbox["width"], lbox["height"]
                bpt, bov = fit_font_size(bullets, lw, lh, start_pt=16.5, min_pt=13.5)
                body_font_pt = bpt
                slide_overflow = slide_overflow or bov
                _write_bullets_to_frame(left_ph.text_frame, bullets, bpt, explicit_font, None if has_template else body_rgb, accent_rgb, add_bullet_prefix=False)
                used_phs.add(left_ph._element)
                rbox = _resolve_placeholder_box_in(pic_ph, slide_layout)
                _remove_shape(pic_ph)
                used_phs.add(pic_ph._element)
                try:
                    placed_images.append(_place_fitted_image(slide, img_path, rbox, _build_figure_caption(fspec), explicit_font, muted_rgb, border_rgb))
                except Exception as exc:
                    build_errors.append({"slide_number": idx_in_plan, "code": "image_embed_failed", "detail": f"Failed to embed {img_path}: {exc}"})
            else:
                # Safe canvas 44% text left / 53% figure right
                placeholder_fallback = has_template
                gutter = 0.28
                lw = round(canvas["width"] * 0.44, 3)
                rw = round(canvas["width"] - lw - gutter, 3)
                tb = slide.shapes.add_textbox(Inches(canvas["left"]), Inches(canvas["top"]), Inches(lw), Inches(canvas["height"]))
                bpt, bov = fit_font_size(bullets, lw, canvas["height"], start_pt=16.0, min_pt=13.5)
                body_font_pt = bpt
                slide_overflow = slide_overflow or bov
                _write_bullets_to_frame(tb.text_frame, bullets, bpt, explicit_font, body_rgb, accent_rgb, add_bullet_prefix=True)
                rbox = {"left": canvas["left"] + lw + gutter, "top": canvas["top"], "width": rw, "height": canvas["height"]}
                try:
                    placed_images.append(_place_fitted_image(slide, img_path, rbox, _build_figure_caption(fspec), explicit_font, muted_rgb, border_rgb))
                except Exception as exc:
                    build_errors.append({"slide_number": idx_in_plan, "code": "image_embed_failed", "detail": f"Failed to embed {img_path}: {exc}"})

        # ---- TABLE SLIDE ----
        elif table_spec and (table_spec.get("headers") or table_spec.get("rows")):
            top_h = 0.0
            if bullets:
                top_h = min(1.45, estimate_bullets_height_in(bullets[:3], canvas["width"], 15.0) + 0.08)
                tb = slide.shapes.add_textbox(Inches(canvas["left"]), Inches(canvas["top"]), Inches(canvas["width"]), Inches(top_h))
                bpt, bov = fit_font_size(bullets[:3], canvas["width"], top_h, start_pt=15.5, min_pt=13.5)
                body_font_pt = bpt
                slide_overflow = slide_overflow or bov
                _write_bullets_to_frame(tb.text_frame, bullets[:3], bpt, explicit_font, body_rgb, accent_rgb, add_bullet_prefix=True)
            tbox = {
                "left": canvas["left"],
                "top": canvas["top"] + top_h + (0.12 if top_h > 0 else 0.0),
                "width": canvas["width"],
                "height": max(1.6, canvas["height"] - top_h - (0.12 if top_h > 0 else 0.0)),
            }
            table_info = _place_native_table(slide, table_spec, tbox, explicit_font, table_header_rgb, body_rgb, zebra_rgb, is_dark=is_dark_theme)
            warnings.extend(f"Slide {idx_in_plan}: {w}" for w in table_info.get("warnings", []))

        # ---- TWO-COLUMN TEXT / COMPARISON SLIDE ----
        elif right_bullets:
            if len(content_phs) >= 2:
                for ph_col, col_b in ((content_phs[0], bullets), (content_phs[1], right_bullets)):
                    cbox = _resolve_placeholder_box_in(ph_col, slide_layout)
                    cw, ch = cbox["width"], cbox["height"]
                    if takeaway_h > 0:
                        ch = max(1.8, ch - takeaway_h - 0.12)
                        _resize_placeholder_height(ph_col, ch, slide_layout=slide_layout, box_override=cbox)
                    bpt, bov = fit_font_size(col_b, cw, ch, start_pt=16.5, min_pt=13.5)
                    body_font_pt = min(body_font_pt or bpt, bpt)
                    slide_overflow = slide_overflow or bov
                    _write_bullets_to_frame(ph_col.text_frame, col_b, bpt, explicit_font, None if has_template else body_rgb, accent_rgb, add_bullet_prefix=False)
                    used_phs.add(ph_col._element)
            else:
                placeholder_fallback = has_template
                gutter = 0.32
                cw = round((canvas["width"] - gutter) / 2.0, 3)
                for ci, col_b in enumerate((bullets, right_bullets)):
                    tb = slide.shapes.add_textbox(Inches(canvas["left"] + ci * (cw + gutter)), Inches(canvas["top"]), Inches(cw), Inches(canvas["height"]))
                    bpt, bov = fit_font_size(col_b, cw, canvas["height"], start_pt=16.0, min_pt=13.5)
                    body_font_pt = min(body_font_pt or bpt, bpt)
                    slide_overflow = slide_overflow or bov
                    _write_bullets_to_frame(tb.text_frame, col_b, bpt, explicit_font, body_rgb, accent_rgb, add_bullet_prefix=True)

        # ---- SINGLE-COLUMN CONTENT SLIDE ----
        else:
            if content_phs:
                ph = content_phs[0]
                cbox = _resolve_placeholder_box_in(ph, slide_layout)
                cw, ch = cbox["width"], cbox["height"]
                if takeaway_h > 0:
                    ch = max(1.8, ch - takeaway_h - 0.12)
                    _resize_placeholder_height(ph, ch, slide_layout=slide_layout, box_override=cbox)
                bpt, bov = fit_font_size(bullets, cw, ch, start_pt=17.5, min_pt=14.0)
                body_font_pt = bpt
                slide_overflow = slide_overflow or bov
                _write_bullets_to_frame(ph.text_frame, bullets, bpt, explicit_font, None if has_template else body_rgb, accent_rgb, add_bullet_prefix=False)
                used_phs.add(ph._element)
            else:
                placeholder_fallback = has_template
                tb = slide.shapes.add_textbox(Inches(canvas["left"]), Inches(canvas["top"]), Inches(canvas["width"]), Inches(canvas["height"]))
                bpt, bov = fit_font_size(bullets, canvas["width"], canvas["height"], start_pt=17.5, min_pt=14.0)
                body_font_pt = bpt
                slide_overflow = slide_overflow or bov
                _write_bullets_to_frame(tb.text_frame, bullets, bpt, explicit_font, body_rgb, accent_rgb, add_bullet_prefix=True)

        # Remove any unused empty content/picture/subtitle placeholders so "Click to add text" never appears
        for ph in list(slide.placeholders):
            tname = _ph_type_name(ph)
            if tname in ("BODY", "OBJECT", "PICTURE", "CHART", "TABLE", "SUBTITLE") and ph._element not in used_phs:
                _remove_shape(ph)

        # Add clean bottom takeaway / source callout bar when key_takeaway is provided
        if takeaway_h > 0 and key_takeaway:
            from pptx.enum.shapes import MSO_SHAPE  # type: ignore
            bar_top = canvas["top"] + canvas["height"] + 0.08
            bar = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(canvas["left"]), Inches(bar_top), Inches(canvas["width"]), Inches(takeaway_h))
            bar.shadow.inherit = False
            bar.fill.solid()
            bar.fill.fore_color.rgb = RGBColor(30, 41, 59) if is_dark_theme else RGBColor(238, 244, 251)
            bar.line.color.rgb = RGBColor(*accent_rgb)
            bar.line.width = Pt(0.75)
            tf = bar.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            r = p.add_run()
            r.text = key_takeaway[:170]
            r.font.size = Pt(12.5)
            r.font.bold = True
            r.font.color.rgb = RGBColor(248, 250, 252) if is_dark_theme else RGBColor(*primary_rgb)
            if explicit_font:
                r.font.name = explicit_font

        # Write structured non-repetitive speaker notes
        notes_str = _format_speaker_notes(spec)
        if notes_str:
            slide.notes_slide.notes_text_frame.text = notes_str

        if placeholder_fallback:
            change_records.append({
                "action": "placeholder_fallback",
                "slide_number": idx_in_plan,
                "detail": f"Layout '{layout_meta.get('name', 'default')}' lacked native slot for role '{desired_role}'; placed within safe canvas avoiding title/footer/master shapes.",
            })
        if slide_overflow:
            warnings.append(f"Slide {idx_in_plan} ('{title_text[:45]}'): text approaches/exceeds placeholder capacity at {body_font_pt}pt; condense bullets.")

        build_log.append({
            "slide_number": idx_in_plan,
            "action": "create_new",
            "layout_index": layout_idx,
            "layout_name": layout_meta.get("name"),
            "desired_role": desired_role,
            "title": title_text,
            "title_font_pt": title_info.get("font_pt"),
            "body_font_pt": body_font_pt,
            "overflow_risk": slide_overflow,
            "placeholder_fallback": placeholder_fallback,
            "placed_images": placed_images,
            "table_info": table_info,
            "has_speaker_notes": bool(notes_str),
        })

    output_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_pptx))

    return {
        "status": "ok",
        "output_pptx": str(output_pptx.resolve()),
        "slides_built": len(prs.slides),
        "template_used": str(base_pptx.resolve()) if (has_template and base_pptx) else None,
        "adapt_mode": adapt_mode,
        "slide_dimensions_in": [slide_w, slide_h],
        "font_policy": font_policy,
        "template_missing_fonts": fonts_audit.get("missing_fonts", []),
        "slides_build_log": build_log,
        "change_records": change_records,
        "warnings": warnings,
        "errors": build_errors,
    }


def _build_figure_caption(fspec: dict[str, Any]) -> str:
    ref = str(fspec.get("ref_id") or "").strip()
    vtype = str(fspec.get("visual_type") or "").strip()
    cap = str(fspec.get("caption") or "").strip()
    page = fspec.get("page")
    tag_map = {
        "schematic_or_diagram": "[Schematic]",
        "experimental_or_quantitative_plot": "[Data]",
        "mixed_schematic_and_data": "[Schematic+Data]",
        "qualitative_example": "[Qualitative]",
        "table_quantitative": "[Table]",
    }
    vtag = tag_map.get(vtype, "")
    loc = f"p.{page}" if page else ""
    prefix = " ".join(x for x in (ref, f"({loc})" if loc else "", vtag) if x)
    if prefix and cap:
        return f"{prefix}: {cap}"
    return prefix or cap
