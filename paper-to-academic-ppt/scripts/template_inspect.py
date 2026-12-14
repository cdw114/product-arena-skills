#!/usr/bin/env python3
"""template_inspect.py — Non-destructive .pptx master/layout/theme/font & starting-deck analyzer."""
from __future__ import annotations

import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from contract_utils import sha256_file

EMU_PER_INCH = 914400.0
_NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
}


def emu_to_in(val: int | None) -> float:
    return round(float(val or 0) / EMU_PER_INCH, 3)


def discover_installed_fonts() -> dict[str, Any]:
    """Query installed system fonts via fc-list when available."""
    fc = shutil.which("fc-list")
    if not fc:
        return {"tool": None, "available": False, "families": [], "cjk_families": []}
    try:
        proc = subprocess.run([fc, ":", "family"], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            return {"tool": fc, "available": False, "families": [], "cjk_families": [], "error": proc.stderr[:300]}
        fams: set[str] = set()
        for line in proc.stdout.splitlines():
            for part in line.split(","):
                p = part.strip()
                if p:
                    fams.add(p)
        sorted_fams = sorted(fams)
        cjk = [
            f for f in sorted_fams
            if re.search(r"(noto.*cjk|source\s*han|思源|wqy|wenquanyi|simsun|simhei|yahei|pingfang|songti|heiti|droid\s*sans\s*fallback|ar\s*pl|ipaex|ume|cjk)", f, re.I)
        ]
        return {
            "tool": fc,
            "available": True,
            "families": sorted_fams,
            "families_count": len(sorted_fams),
            "cjk_families": cjk[:30],
        }
    except Exception as exc:
        return {"tool": fc, "available": False, "families": [], "cjk_families": [], "error": str(exc)}


def _extract_theme_info(prs: Any) -> dict[str, Any]:
    """Read theme colors and major/minor fonts directly from slide master theme XML."""
    colors: dict[str, str] = {}
    fonts: dict[str, str | None] = {
        "major_latin": None,
        "major_ea": None,
        "minor_latin": None,
        "minor_ea": None,
    }
    try:
        master = prs.slide_masters[0]
        theme_part = None
        for rel in master.part.rels.values():
            if "theme" in str(rel.reltype).lower():
                theme_part = rel.target_part
                break
        if theme_part is not None:
            root = ET.fromstring(theme_part.blob)
            clr_scheme = root.find(".//a:clrScheme", _NS)
            if clr_scheme is not None:
                for tag in ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6", "hlink"):
                    el = clr_scheme.find(f"a:{tag}", _NS)
                    if el is not None:
                        srgb = el.find("a:srgbClr", _NS)
                        sysc = el.find("a:sysClr", _NS)
                        if srgb is not None and srgb.attrib.get("val"):
                            colors[tag] = "#" + srgb.attrib["val"].upper()
                        elif sysc is not None and sysc.attrib.get("lastClr"):
                            colors[tag] = "#" + sysc.attrib["lastClr"].upper()
            font_scheme = root.find(".//a:fontScheme", _NS)
            if font_scheme is not None:
                maj = font_scheme.find("a:majorFont", _NS)
                mnr = font_scheme.find("a:minorFont", _NS)
                if maj is not None:
                    lat = maj.find("a:latin", _NS)
                    ea = maj.find("a:ea", _NS)
                    fonts["major_latin"] = lat.attrib.get("typeface") if lat is not None else None
                    fonts["major_ea"] = (ea.attrib.get("typeface") or None) if ea is not None else None
                if mnr is not None:
                    lat = mnr.find("a:latin", _NS)
                    ea = mnr.find("a:ea", _NS)
                    fonts["minor_latin"] = lat.attrib.get("typeface") if lat is not None else None
                    fonts["minor_ea"] = (ea.attrib.get("typeface") or None) if ea is not None else None
    except Exception:
        pass
    return {"colors": colors, "fonts": fonts}


def _classify_layout_role(layout_name: str, placeholders: list[dict[str, Any]]) -> str:
    nl = layout_name.lower()
    types = [p["type_name"] for p in placeholders]
    body_like = [t for t in types if t in ("BODY", "OBJECT", "CHART", "TABLE", "PICTURE")]
    has_title = any(t in ("TITLE", "CENTER_TITLE") for t in types)
    has_subtitle = "SUBTITLE" in types
    has_picture = "PICTURE" in types

    if "CENTER_TITLE" in types or (has_title and has_subtitle and not body_like) or ("title slide" in nl or "封面" in nl or "主标题" in nl):
        return "title_slide"
    if "section" in nl or "节标题" in nl or "过渡" in nl or (has_title and len(body_like) == 0 and has_subtitle):
        return "section_header"
    if has_picture and len(body_like) >= 2:
        return "picture_with_caption"
    if "comparison" in nl or "比较" in nl:
        return "comparison"
    if len(body_like) >= 2 or "two" in nl or "两栏" in nl or "双栏" in nl:
        return "two_content"
    if has_title and len(body_like) == 1:
        return "content_single"
    if has_title and len(body_like) == 0:
        return "title_only"
    if len(placeholders) == 0 or "blank" in nl or "空白" in nl:
        return "blank"
    return "content_single" if has_title else "other"


def _compute_safe_canvas(
    slide_w: float,
    slide_h: float,
    placeholders: list[dict[str, Any]],
    fixed_boxes: list[dict[str, float]],
) -> dict[str, float]:
    """Calculate a collision-free safe content region avoiding title, footer, and master branding."""
    left = round(slide_w * 0.055, 3)
    right = round(slide_w * 0.945, 3)
    top = round(slide_h * 0.17, 3)
    bottom = round(slide_h * 0.91, 3)

    for ph in placeholders:
        t = ph["type_name"]
        b = ph["box_in"]
        if t in ("TITLE", "CENTER_TITLE"):
            if b["top"] < slide_h * 0.35:
                top = max(top, round(b["top"] + b["height"] + 0.14, 3))
        elif t in ("FOOTER", "SLIDE_NUMBER", "DATE"):
            if b["top"] > slide_h * 0.72:
                bottom = min(bottom, round(b["top"] - 0.10, 3))

    for fb in fixed_boxes:
        # Respect top header bars or bottom footer strips on master
        if fb["height"] < slide_h * 0.18 and fb["top"] < slide_h * 0.18:
            if fb["width"] > slide_w * 0.35:
                top = max(top, round(fb["top"] + fb["height"] + 0.12, 3))
        if fb["height"] < slide_h * 0.14 and (fb["top"] + fb["height"]) > slide_h * 0.85:
            if fb["width"] > slide_w * 0.35:
                bottom = min(bottom, round(fb["top"] - 0.10, 3))

    if bottom - top < slide_h * 0.45:
        top = round(slide_h * 0.18, 3)
        bottom = round(slide_h * 0.90, 3)

    return {
        "left": round(left, 3),
        "top": round(top, 3),
        "width": round(right - left, 3),
        "height": round(bottom - top, 3),
    }


def _collect_shape_fonts(shapes: Any, found: set[str]) -> None:
    for sh in shapes:
        if getattr(sh, "has_text_frame", False):
            try:
                for p in sh.text_frame.paragraphs:
                    if p.font and p.font.name:
                        found.add(p.font.name)
                    for r in p.runs:
                        if r.font and r.font.name:
                            found.add(r.font.name)
            except Exception:
                pass


def inspect_pptx(pptx_path: Path, installed_fonts: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deeply inspect a .pptx template or starting deck without modifying it."""
    if not pptx_path.is_file():
        return {"available": False, "error": f"file_not_found: {pptx_path}"}
    try:
        from pptx import Presentation  # type: ignore
    except ImportError as exc:
        return {"available": False, "error": f"python_pptx_missing: {exc}"}

    try:
        prs = Presentation(str(pptx_path))
    except Exception as exc:
        return {"available": False, "error": f"pptx_open_failed: {exc}"}

    sw = emu_to_in(prs.slide_width)
    sh = emu_to_in(prs.slide_height)
    ratio = round(sw / max(0.01, sh), 3)
    aspect_label = "16:9" if abs(ratio - 16 / 9) < 0.08 else ("4:3" if abs(ratio - 4 / 3) < 0.08 else f"{ratio}:1")

    theme = _extract_theme_info(prs)
    referenced_fonts: set[str] = set()
    for fv in theme["fonts"].values():
        if fv and not fv.startswith("+"):
            referenced_fonts.add(fv)

    # Master non-placeholder fixed shapes (logos, bars, footers)
    master_fixed: list[dict[str, float]] = []
    try:
        master = prs.slide_masters[0]
        _collect_shape_fonts(master.shapes, referenced_fonts)
        for shp in master.shapes:
            if not shp.is_placeholder:
                master_fixed.append({
                    "name": shp.name,
                    "left": emu_to_in(shp.left),
                    "top": emu_to_in(shp.top),
                    "width": emu_to_in(shp.width),
                    "height": emu_to_in(shp.height),
                })
    except Exception:
        pass

    layouts_info: list[dict[str, Any]] = []
    role_map: dict[str, list[int]] = {}
    for idx, layout in enumerate(prs.slide_layouts):
        _collect_shape_fonts(layout.shapes, referenced_fonts)
        phs: list[dict[str, Any]] = []
        for ph in layout.placeholders:
            pf = ph.placeholder_format
            tname = str(pf.type).split("(")[0].split(".")[-1].strip()
            phs.append({
                "idx": int(pf.idx),
                "type_name": tname,
                "name": ph.name,
                "box_in": {
                    "left": emu_to_in(ph.left),
                    "top": emu_to_in(ph.top),
                    "width": emu_to_in(ph.width),
                    "height": emu_to_in(ph.height),
                },
            })
        role = _classify_layout_role(layout.name, phs)
        role_map.setdefault(role, []).append(idx)
        safe_canvas = _compute_safe_canvas(sw, sh, phs, master_fixed)
        layouts_info.append({
            "layout_index": idx,
            "name": layout.name,
            "inferred_role": role,
            "placeholders": phs,
            "safe_canvas_in": safe_canvas,
        })

    # Inspect existing slides (critical for edit/adapt tasks & sample-slide templates)
    existing_slides: list[dict[str, Any]] = []
    for s_idx, slide in enumerate(prs.slides, start=1):
        _collect_shape_fonts(slide.shapes, referenced_fonts)
        title_txt = ""
        if slide.shapes.title is not None:
            try:
                title_txt = slide.shapes.title.text.strip()
            except Exception:
                pass
        texts: list[str] = []
        img_count = 0
        tbl_count = 0
        for shp in slide.shapes:
            if getattr(shp, "has_table", False):
                tbl_count += 1
            if getattr(shp, "shape_type", None) == 13:  # PICTURE
                img_count += 1
            if getattr(shp, "has_text_frame", False):
                t = shp.text_frame.text.strip()
                if t and t != title_txt:
                    texts.append(t)
        notes_txt = ""
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes_txt = slide.notes_slide.notes_text_frame.text.strip()
        except Exception:
            pass
        existing_slides.append({
            "slide_number": s_idx,
            "layout_name": slide.slide_layout.name,
            "title": title_txt[:200],
            "body_preview": " | ".join(texts)[:350],
            "image_count": img_count,
            "table_count": tbl_count,
            "has_notes": bool(notes_txt),
            "notes_preview": notes_txt[:200],
        })

    # Font availability cross-check
    font_env = installed_fonts if installed_fonts is not None else discover_installed_fonts()
    inst_lower = {f.lower(): f for f in font_env.get("families", [])}
    missing_fonts: list[str] = []
    available_fonts: list[str] = []
    if font_env.get("available"):
        for rf in sorted(referenced_fonts):
            if rf.lower() in inst_lower:
                available_fonts.append(rf)
            else:
                missing_fonts.append(rf)

    # Pick recommended safe fallback font(s) from installed fonts
    preferred_latin = ["Liberation Sans", "DejaVu Sans", "Carlito", "Noto Sans", "Arial", "Calibri"]
    preferred_cjk = ["Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "Droid Sans Fallback"]
    fallback_latin = next((f for f in preferred_latin if f.lower() in inst_lower), None)
    fallback_cjk = next((f for f in preferred_cjk if f.lower() in inst_lower), None)
    if not fallback_cjk and font_env.get("cjk_families"):
        fallback_cjk = font_env["cjk_families"][0]

    return {
        "available": True,
        "path": str(pptx_path.resolve()),
        "sha256": sha256_file(pptx_path),
        "slide_width_in": sw,
        "slide_height_in": sh,
        "aspect_ratio": aspect_label,
        "theme": theme,
        "master_fixed_shapes_count": len(master_fixed),
        "master_fixed_shapes": master_fixed[:20],
        "layouts_count": len(layouts_info),
        "layouts": layouts_info,
        "role_to_layout_indices": role_map,
        "existing_slides_count": len(existing_slides),
        "existing_slides": existing_slides,
        "fonts_audit": {
            "referenced_fonts": sorted(referenced_fonts),
            "available_fonts": available_fonts,
            "missing_fonts": missing_fonts,
            "font_discovery_available": bool(font_env.get("available")),
            "recommended_fallback_latin": fallback_latin,
            "recommended_fallback_cjk": fallback_cjk,
        },
    }


def choose_layout_for_role(template_info: dict[str, Any], desired_role: str) -> tuple[int, dict[str, Any], bool]:
    """Select the best matching layout index for a desired slide role; returns (idx, layout_dict, is_fallback)."""
    layouts = template_info.get("layouts", [])
    if not layouts:
        return 0, {}, True
    role_map = template_info.get("role_to_layout_indices", {})

    fallback_order: dict[str, list[str]] = {
        "title_slide": ["title_slide", "section_header", "title_only", "content_single", "blank"],
        "section_header": ["section_header", "title_slide", "title_only", "content_single"],
        "content_single": ["content_single", "two_content", "title_only", "blank"],
        "two_content": ["two_content", "comparison", "content_single", "title_only", "blank"],
        "text_plus_figure": ["two_content", "picture_with_caption", "comparison", "content_single", "title_only", "blank"],
        "multi_figure": ["two_content", "comparison", "title_only", "content_single", "blank"],
        "table_focus": ["content_single", "title_only", "two_content", "blank"],
        "comparison": ["comparison", "two_content", "content_single", "title_only", "blank"],
        "title_only": ["title_only", "content_single", "blank"],
        "blank": ["blank", "title_only", "content_single"],
    }
    chain = fallback_order.get(desired_role, [desired_role, "content_single", "title_only", "blank"])
    for pos, role in enumerate(chain):
        indices = role_map.get(role)
        if indices:
            li = indices[0]
            return li, layouts[li], (pos > 0 and role != desired_role)
    return 0, layouts[0], True
