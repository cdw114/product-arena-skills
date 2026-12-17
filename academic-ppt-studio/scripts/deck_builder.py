#!/usr/bin/env python3
"""Template-inheriting academic PPTX builder (pure stdlib OOXML, optional matplotlib).

Builds an editable PPTX strictly inheriting the target template's slideMaster,
slideLayouts, theme colors/fonts, canvas dimensions, and placeholder structure.
Emits deck.pptx, speaker_notes.md, evidence_map.json, and replay_manifest.json.
"""

from __future__ import annotations

import json
import math
import os
import posixpath
import re
import shutil
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ooxml_core import (
    CT_NOTES,
    CT_PRESENTATION,
    CT_SLIDE,
    CT_TABLE,
    IMAGE_CONTENT_TYPES,
    NS,
    REL_TYPE_IMAGE,
    REL_TYPE_LAYOUT,
    REL_TYPE_NOTES,
    REL_TYPE_NOTES_MASTER,
    REL_TYPE_SLIDE,
    box_out_of_bounds,
    boxes_overlap,
    contrast_ratio,
    ensure_content_type_default,
    ensure_notes_master_in_parts,
    ensure_sld_id_lst,
    ensure_writable_mplconfigdir,
    estimate_paragraphs_height_pt,
    fit_aspect_box,
    fit_font_size_for_paragraphs,
    hex_luminance,
    inspect_pptx,
    minimal_notes_slide_xml,
    next_part_number,
    next_rel_id,
    parse_rels,
    prepare_raster_image_bytes,
    prune_stale_slide_refs,
    pt_to_emu,
    qn,
    read_image_dimensions,
    register_xml_namespaces_from_bytes,
    relative_rel_target,
    remove_content_type_override,
    resolve_table_palette,
    serialize_xml,
    set_content_type_override,
    sha256_bytes,
    sha256_file,
)


def _norm_hex(color: Optional[str]) -> Optional[str]:
    if not color:
        return None
    h = color.strip().lstrip("#").upper()
    return h if re.fullmatch(r"[0-9A-F]{6}", h) else None


def _resolve_path(base_dir: Path, raw_path: str) -> Path:
    p = Path(raw_path)
    return p if p.is_absolute() else (base_dir / p).resolve()


def _create_synthetic_template(out_path: Path, canvas_pt: Sequence[float] = (960.0, 540.0)) -> Path:
    """Create a clean 16:9 academic PPTX template ONLY when no template is supplied by the task."""
    cw, ch = pt_to_emu(canvas_pt[0]), pt_to_emu(canvas_pt[1])
    out_path.parent.mkdir(parents=True, exist_ok=True)

    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{NS["ct"]}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout3.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{NS["rel"]}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
        '</Relationships>'
    )
    pres_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:presentation xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        '<p:sldIdLst/>'
        f'<p:sldSz cx="{cw}" cy="{ch}"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        '</p:presentation>'
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{NS["rel"]}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>'
        '</Relationships>'
    )
    theme_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<a:theme xmlns:a="{NS["a"]}" name="AcademicClean">'
        '<a:themeElements>'
        '<a:clrScheme name="AcademicNavy">'
        '<a:dk1><a:srgbClr val="1B2A4A"/></a:dk1>'
        '<a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        '<a:dk2><a:srgbClr val="334155"/></a:dk2>'
        '<a:lt2><a:srgbClr val="F1F5F9"/></a:lt2>'
        '<a:accent1><a:srgbClr val="1D4ED8"/></a:accent1>'
        '<a:accent2><a:srgbClr val="0F766E"/></a:accent2>'
        '<a:accent3><a:srgbClr val="B45309"/></a:accent3>'
        '<a:accent4><a:srgbClr val="6D28D9"/></a:accent4>'
        '<a:accent5><a:srgbClr val="BE123C"/></a:accent5>'
        '<a:accent6><a:srgbClr val="475569"/></a:accent6>'
        '<a:hlink><a:srgbClr val="1D4ED8"/></a:hlink>'
        '<a:folHlink><a:srgbClr val="6D28D9"/></a:folHlink>'
        '</a:clrScheme>'
        '<a:fontScheme name="AcademicFonts">'
        '<a:majorFont><a:latin typeface="DejaVu Sans"/><a:ea typeface="Noto Sans CJK SC"/><a:cs typeface="DejaVu Sans"/></a:majorFont>'
        '<a:minorFont><a:latin typeface="DejaVu Sans"/><a:ea typeface="Noto Sans CJK SC"/><a:cs typeface="DejaVu Sans"/></a:minorFont>'
        '</a:fontScheme>'
        '<a:fmtScheme name="AcademicFmt">'
        '<a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
        '</a:fmtScheme>'
        '</a:themeElements></a:theme>'
    )
    master_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldMaster xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}">'
        '<p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
        '<p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="Top Accent Bar"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cw}" cy="{pt_to_emu(5)}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:schemeClr val="accent1"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr></p:sp>'
        '</p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst>'
        '<p:sldLayoutId id="2147483649" r:id="rId1"/>'
        '<p:sldLayoutId id="2147483650" r:id="rId2"/>'
        '<p:sldLayoutId id="2147483651" r:id="rId3"/>'
        '</p:sldLayoutIdLst>'
        '<p:txStyles>'
        '<p:titleStyle><a:lvl1pPr algn="l"><a:defRPr sz="2800" b="1"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill></a:defRPr></a:lvl1pPr></p:titleStyle>'
        '<p:bodyStyle><a:lvl1pPr algn="l"><a:defRPr sz="1800"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill></a:defRPr></a:lvl1pPr></p:bodyStyle>'
        '<p:otherStyle><a:lvl1pPr algn="l"><a:defRPr sz="1200"><a:solidFill><a:schemeClr val="dk2"/></a:solidFill></a:defRPr></a:lvl1pPr></p:otherStyle>'
        '</p:txStyles></p:sldMaster>'
    )
    master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{NS["rel"]}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout2.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout3.xml"/>'
        '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        '</Relationships>'
    )
    layout_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{NS["rel"]}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        '</Relationships>'
    )

    def _layout_xml(name: str, ltype: str, phs_xml: str) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<p:sldLayout xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}" type="{ltype}">'
            f'<p:cSld name="{name}"><p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            f'{phs_xml}'
            '</p:spTree></p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
        )

    def _ph_sp(sid: int, name: str, ptype: str, idx: Optional[int], box_pt: Tuple[float, float, float, float]) -> str:
        x, y, w, h = [pt_to_emu(v) for v in box_pt]
        idx_attr = f' idx="{idx}"' if idx is not None else ""
        return (
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="{name}"/>'
            '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            f'<p:nvPr><p:ph type="{ptype}"{idx_attr}/></p:nvPr></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm></p:spPr>'
            '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="zh-CN"/></a:p></p:txBody></p:sp>'
        )

    l1 = _layout_xml(
        "Title Slide",
        "title",
        _ph_sp(2, "Title 1", "ctrTitle", None, (60, 140, 840, 120))
        + _ph_sp(3, "Subtitle 2", "subTitle", 1, (60, 275, 840, 140)),
    )
    l2 = _layout_xml(
        "Title and Content",
        "obj",
        _ph_sp(2, "Title 1", "title", None, (42, 24, 876, 56))
        + _ph_sp(3, "Content Placeholder 2", "body", 1, (42, 96, 876, 392)),
    )
    l3 = _layout_xml(
        "Two Content",
        "twoObj",
        _ph_sp(2, "Title 1", "title", None, (42, 24, 876, 56))
        + _ph_sp(3, "Content Placeholder 2", "body", 1, (42, 96, 420, 392))
        + _ph_sp(4, "Content Placeholder 3", "body", 2, (482, 96, 436, 392)),
    )

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct_xml)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", pres_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
        zf.writestr("ppt/theme/theme1.xml", theme_xml)
        zf.writestr("ppt/slideMasters/slideMaster1.xml", master_xml)
        zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", master_rels)
        zf.writestr("ppt/slideLayouts/slideLayout1.xml", l1)
        zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", layout_rels)
        zf.writestr("ppt/slideLayouts/slideLayout2.xml", l2)
        zf.writestr("ppt/slideLayouts/_rels/slideLayout2.xml.rels", layout_rels)
        zf.writestr("ppt/slideLayouts/slideLayout3.xml", l3)
        zf.writestr("ppt/slideLayouts/_rels/slideLayout3.xml.rels", layout_rels)
    return out_path


def _choose_layout(
    layouts: List[Dict[str, Any]],
    slide_spec: Dict[str, Any],
    slide_idx: int,
) -> Dict[str, Any]:
    req = (slide_spec.get("layout") or "").strip()
    if req:
        for l in layouts:
            if l["path"] == req or l["name"].lower() == req.lower():
                return l
    role = (slide_spec.get("role") or ("cover" if slide_idx == 1 else "content")).lower()
    if role in ("cover", "title"):
        for l in layouts:
            if l.get("layout_type") == "title" or any(p["type"] == "ctrTitle" for p in l["placeholders"]):
                return l
    if role in ("section", "divider"):
        for l in layouts:
            if l.get("layout_type") in ("secHead", "titleOnly"):
                return l
    has_visual = bool(slide_spec.get("visuals"))
    has_body = bool(slide_spec.get("body"))
    if has_visual and has_body:
        for l in layouts:
            if l.get("layout_type") in ("twoObj", "objTx", "txAndObj"):
                return l
    for l in layouts:
        if l.get("layout_type") in ("obj", "tx") or (
            any(p["type"] == "title" for p in l["placeholders"])
            and any(p["type"] in ("body", "obj") for p in l["placeholders"])
        ):
            return l
    return layouts[0]


def _make_rpr(
    parent: ET.Element,
    font_pt: float,
    bold: bool = False,
    italic: bool = False,
    color_hex: Optional[str] = None,
    latin: Optional[str] = None,
    ea: Optional[str] = None,
    lang: str = "zh-CN",
) -> ET.Element:
    attrib = {"lang": lang, "sz": str(int(round(font_pt * 100))), "dirty": "0"}
    if bold:
        attrib["b"] = "1"
    if italic:
        attrib["i"] = "1"
    rpr = ET.SubElement(parent, qn("a", "rPr"), attrib)
    if color_hex:
        sf = ET.SubElement(rpr, qn("a", "solidFill"))
        ET.SubElement(sf, qn("a", "srgbClr"), {"val": color_hex})
    if latin:
        ET.SubElement(rpr, qn("a", "latin"), {"typeface": latin})
    if ea:
        ET.SubElement(rpr, qn("a", "ea"), {"typeface": ea})
    return rpr


def _add_text_shape(
    sp_tree: ET.Element,
    shape_id: int,
    name: str,
    box_pt: Optional[Sequence[float]],
    paragraphs: Sequence[str],
    font_pt: float,
    bold: bool = False,
    italic: bool = False,
    color_hex: Optional[str] = None,
    latin: Optional[str] = None,
    ea: Optional[str] = None,
    lang: str = "zh-CN",
    align: str = "l",
    bullets: bool = False,
    ph_type: Optional[str] = None,
    ph_idx: Optional[str] = None,
    fill_hex: Optional[str] = None,
    border_hex: Optional[str] = None,
    line_spacing_pct: int = 122000,
    space_after_pt: float = 6.0,
) -> ET.Element:
    sp = ET.SubElement(sp_tree, qn("p", "sp"))
    nv = ET.SubElement(sp, qn("p", "nvSpPr"))
    ET.SubElement(nv, qn("p", "cNvPr"), {"id": str(shape_id), "name": name})
    cnvsp = ET.SubElement(nv, qn("p", "cNvSpPr"))
    if ph_type is not None:
        ET.SubElement(cnvsp, qn("a", "spLocks"), {"noGrp": "1"})
    else:
        cnvsp.attrib["txBox"] = "1"
    nvpr = ET.SubElement(nv, qn("p", "nvPr"))
    if ph_type is not None:
        ph_attrib = {"type": ph_type}
        if ph_idx is not None:
            ph_attrib["idx"] = str(ph_idx)
        ET.SubElement(nvpr, qn("p", "ph"), ph_attrib)

    sppr = ET.SubElement(sp, qn("p", "spPr"))
    if box_pt is not None:
        x, y, w, h = [pt_to_emu(v) for v in box_pt]
        xfrm = ET.SubElement(sppr, qn("a", "xfrm"))
        ET.SubElement(xfrm, qn("a", "off"), {"x": str(x), "y": str(y)})
        ET.SubElement(xfrm, qn("a", "ext"), {"cx": str(w), "cy": str(h)})
        if ph_type is None or fill_hex or border_hex:
            prst = ET.SubElement(sppr, qn("a", "prstGeom"), {"prst": "rect"})
            ET.SubElement(prst, qn("a", "avLst"))
    if fill_hex:
        sf = ET.SubElement(sppr, qn("a", "solidFill"))
        ET.SubElement(sf, qn("a", "srgbClr"), {"val": fill_hex})
    elif ph_type is None:
        ET.SubElement(sppr, qn("a", "noFill"))
    if border_hex:
        ln = ET.SubElement(sppr, qn("a", "ln"), {"w": "12700"})
        sf = ET.SubElement(ln, qn("a", "solidFill"))
        ET.SubElement(sf, qn("a", "srgbClr"), {"val": border_hex})

    tx = ET.SubElement(sp, qn("p", "txBody"))
    body_pr = ET.SubElement(
        tx,
        qn("a", "bodyPr"),
        {
            "wrap": "square",
            "lIns": "76200",
            "tIns": "38100",
            "rIns": "76200",
            "bIns": "38100",
            "anchor": "t",
        },
    )
    ET.SubElement(body_pr, qn("a", "normAutofit"))
    ET.SubElement(tx, qn("a", "lstStyle"))

    lines = list(paragraphs) if paragraphs else [""]
    for raw_line in lines:
        p = ET.SubElement(tx, qn("a", "p"))
        ppr_attrib = {"algn": align}
        if bullets and raw_line.strip():
            ppr_attrib["marL"] = "228600"
            ppr_attrib["indent"] = "-171450"
        ppr = ET.SubElement(p, qn("a", "pPr"), ppr_attrib)
        ln_spc = ET.SubElement(ppr, qn("a", "lnSpc"))
        ET.SubElement(ln_spc, qn("a", "spcPct"), {"val": str(line_spacing_pct)})
        if space_after_pt > 0:
            spc_aft = ET.SubElement(ppr, qn("a", "spcAft"))
            ET.SubElement(spc_aft, qn("a", "spcPts"), {"val": str(int(round(space_after_pt * 100)))})
        if bullets and raw_line.strip():
            ET.SubElement(ppr, qn("a", "buChar"), {"char": "•"})
        else:
            ET.SubElement(ppr, qn("a", "buNone"))

        # Support **bold lead-in** inside a bullet cleanly
        segments = _split_bold_segments(raw_line)
        for seg_text, seg_bold in segments:
            r = ET.SubElement(p, qn("a", "r"))
            _make_rpr(
                r,
                font_pt=font_pt,
                bold=(bold or seg_bold),
                italic=italic,
                color_hex=color_hex,
                latin=latin,
                ea=ea,
                lang=lang,
            )
            t = ET.SubElement(r, qn("a", "t"))
            t.text = seg_text
        ET.SubElement(p, qn("a", "endParaRPr"), {"lang": lang, "sz": str(int(round(font_pt * 100))), "dirty": "0"})
    return sp


def _split_bold_segments(text: str) -> List[Tuple[str, bool]]:
    if "**" not in text:
        return [(text, False)]
    parts = re.split(r"(\*\*[^*]+\*\*)", text)
    out: List[Tuple[str, bool]] = []
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append((part[2:-2], True))
        else:
            out.append((part, False))
    return out or [(text, False)]


def _add_table_shape(
    sp_tree: ET.Element,
    shape_id: int,
    name: str,
    box_pt: Sequence[float],
    rows: List[List[str]],
    font_pt: float,
    header_fill: str,
    header_text: str,
    body_text: str,
    zebra_fill: str,
    border_hex: str,
    latin: Optional[str],
    ea: Optional[str],
    lang: str,
    odd_fill: Optional[str] = "FFFFFF",
) -> ET.Element:
    gf = ET.SubElement(sp_tree, qn("p", "graphicFrame"))
    nv = ET.SubElement(gf, qn("p", "nvGraphicFramePr"))
    ET.SubElement(nv, qn("p", "cNvPr"), {"id": str(shape_id), "name": name})
    cnvgf = ET.SubElement(nv, qn("p", "cNvGraphicFramePr"))
    ET.SubElement(cnvgf, qn("a", "graphicFrameLocks"), {"noGrp": "1"})
    ET.SubElement(nv, qn("p", "nvPr"))

    x, y, w, h = [pt_to_emu(v) for v in box_pt]
    xfrm = ET.SubElement(gf, qn("p", "xfrm"))
    ET.SubElement(xfrm, qn("a", "off"), {"x": str(x), "y": str(y)})
    ET.SubElement(xfrm, qn("a", "ext"), {"cx": str(w), "cy": str(h)})

    graphic = ET.SubElement(gf, qn("a", "graphic"))
    gdata = ET.SubElement(graphic, qn("a", "graphicData"), {"uri": CT_TABLE})
    tbl = ET.SubElement(gdata, qn("a", "tbl"))
    ET.SubElement(tbl, qn("a", "tblPr"), {"firstRow": "1", "bandRow": "1"})

    ncols = max((len(r) for r in rows), default=1)
    nrows = max(1, len(rows))
    min_row_emu = pt_to_emu(font_pt * 1.95)
    max_row_emu = pt_to_emu(font_pt * 3.1)
    row_h_emu = max(min_row_emu, min(max_row_emu, int(h / nrows)))
    actual_h_emu = row_h_emu * nrows
    # Keep compact tables nicely proportioned inside their box
    if actual_h_emu < h:
        y_centered = y + int((h - actual_h_emu) * 0.25)
        xfrm.find(qn("a", "off")).attrib["y"] = str(y_centered)
        xfrm.find(qn("a", "ext")).attrib["cy"] = str(actual_h_emu)

    grid = ET.SubElement(tbl, qn("a", "tblGrid"))
    # Weight column widths gently by max text length so metric columns stay readable
    col_weights = []
    for c in range(ncols):
        max_len = max((len(str(r[c])) if c < len(r) else 1 for r in rows), default=4)
        col_weights.append(max(4.0, min(28.0, float(max_len))))
    wsum = sum(col_weights) or 1.0
    col_widths_emu = [int(round(w * (cw / wsum))) for cw in col_weights]
    col_widths_emu[-1] = w - sum(col_widths_emu[:-1])
    for cw in col_widths_emu:
        ET.SubElement(grid, qn("a", "gridCol"), {"w": str(max(254000, cw))})

    for r_idx, row in enumerate(rows):
        tr = ET.SubElement(tbl, qn("a", "tr"), {"h": str(row_h_emu)})
        is_hdr = r_idx == 0
        for c_idx in range(ncols):
            val = str(row[c_idx]) if c_idx < len(row) else ""
            tc = ET.SubElement(tr, qn("a", "tc"))
            tx = ET.SubElement(tc, qn("a", "txBody"))
            ET.SubElement(tx, qn("a", "bodyPr"), {"wrap": "square", "anchor": "ctr"})
            ET.SubElement(tx, qn("a", "lstStyle"))
            p = ET.SubElement(tx, qn("a", "p"))
            algn = "l" if c_idx == 0 else "ctr"
            ET.SubElement(p, qn("a", "pPr"), {"algn": algn})
            r = ET.SubElement(p, qn("a", "r"))
            _make_rpr(
                r,
                font_pt=font_pt,
                bold=is_hdr,
                color_hex=header_text if is_hdr else body_text,
                latin=latin,
                ea=ea,
                lang=lang,
            )
            t = ET.SubElement(r, qn("a", "t"))
            t.text = val
            ET.SubElement(p, qn("a", "endParaRPr"), {"lang": lang, "sz": str(int(round(font_pt * 100))), "dirty": "0"})

            tcpr = ET.SubElement(
                tc,
                qn("a", "tcPr"),
                {"marL": "63500", "marR": "63500", "marT": "38100", "marB": "38100", "anchor": "ctr"},
            )
            for edge in ("lnL", "lnR", "lnT", "lnB"):
                ln = ET.SubElement(tcpr, qn("a", edge), {"w": "6350", "cap": "flat", "cmpd": "sng", "algn": "ctr"})
                sf = ET.SubElement(ln, qn("a", "solidFill"))
                ET.SubElement(sf, qn("a", "srgbClr"), {"val": border_hex})
            if is_hdr:
                sf = ET.SubElement(tcpr, qn("a", "solidFill"))
                ET.SubElement(sf, qn("a", "srgbClr"), {"val": header_fill})
            elif r_idx % 2 == 0:
                sf = ET.SubElement(tcpr, qn("a", "solidFill"))
                ET.SubElement(sf, qn("a", "srgbClr"), {"val": zebra_fill})
            elif odd_fill:
                sf = ET.SubElement(tcpr, qn("a", "solidFill"))
                ET.SubElement(sf, qn("a", "srgbClr"), {"val": odd_fill})
    return gf


def _add_picture_shape(
    sp_tree: ET.Element,
    shape_id: int,
    name: str,
    rel_id: str,
    box_pt: Sequence[float],
    descr: str = "",
) -> ET.Element:
    pic = ET.SubElement(sp_tree, qn("p", "pic"))
    nv = ET.SubElement(pic, qn("p", "nvPicPr"))
    cnv_attrib = {"id": str(shape_id), "name": name}
    if descr:
        cnv_attrib["descr"] = descr
    ET.SubElement(nv, qn("p", "cNvPr"), cnv_attrib)
    cnvpic = ET.SubElement(nv, qn("p", "cNvPicPr"))
    ET.SubElement(cnvpic, qn("a", "picLocks"), {"noChangeAspect": "1"})
    ET.SubElement(nv, qn("p", "nvPr"))

    bf = ET.SubElement(pic, qn("p", "blipFill"))
    ET.SubElement(bf, qn("a", "blip"), {qn("r", "embed"): rel_id})
    stretch = ET.SubElement(bf, qn("a", "stretch"))
    ET.SubElement(stretch, qn("a", "fillRect"))

    sppr = ET.SubElement(pic, qn("p", "spPr"))
    x, y, w, h = [pt_to_emu(v) for v in box_pt]
    xfrm = ET.SubElement(sppr, qn("a", "xfrm"))
    ET.SubElement(xfrm, qn("a", "off"), {"x": str(x), "y": str(y)})
    ET.SubElement(xfrm, qn("a", "ext"), {"cx": str(w), "cy": str(h)})
    prst = ET.SubElement(sppr, qn("a", "prstGeom"), {"prst": "rect"})
    ET.SubElement(prst, qn("a", "avLst"))
    return pic


def _render_data_chart_png(
    chart_spec: Dict[str, Any],
    out_png: Path,
    accent_colors: List[str],
    dpi: int = 300,
) -> Tuple[bool, str]:
    """Render a verified data-bound chart via matplotlib when available. Never invents data."""
    ensure_writable_mplconfigdir()
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:
        return (False, f"matplotlib unavailable: {exc}")

    kind = (chart_spec.get("kind") or "bar").lower()
    categories = chart_spec.get("categories") or chart_spec.get("x") or []
    series = chart_spec.get("series") or []
    if not categories or not series:
        return (False, "chart spec missing categories/x or series")

    plt.rcParams["axes.unicode_minus"] = False
    for font_candidate in ("Noto Sans CJK SC", "SimHei", "Microsoft YaHei", "DejaVu Sans"):
        if font_candidate not in plt.rcParams.get("font.sans-serif", []):
            plt.rcParams["font.sans-serif"] = [font_candidate] + list(plt.rcParams.get("font.sans-serif", []))

    fig, ax = plt.subplots(figsize=(6.4, 4.0), dpi=dpi)
    palette = [f"#{c.lstrip('#')}" for c in accent_colors if _norm_hex(c)] or [
        "#1D4ED8", "#0F766E", "#B45309", "#6D28D9", "#BE123C"
    ]

    try:
        if kind in ("bar", "grouped_bar"):
            n_s = len(series)
            xs = list(range(len(categories)))
            width = 0.72 / max(1, n_s)
            for idx, s in enumerate(series):
                vals = [float(v) for v in s.get("values", [])]
                errs = s.get("errors")
                offsets = [x - 0.36 + width * (idx + 0.5) for x in xs]
                bars = ax.bar(
                    offsets,
                    vals,
                    width=width * 0.92,
                    yerr=errs,
                    capsize=3 if errs else 0,
                    label=s.get("name", f"Series {idx + 1}"),
                    color=palette[idx % len(palette)],
                    edgecolor="none",
                )
                if chart_spec.get("annotate_values", True) and len(vals) * n_s <= 12:
                    for b, v in zip(bars, vals):
                        ax.text(
                            b.get_x() + b.get_width() / 2.0,
                            b.get_height(),
                            f"{v:g}",
                            ha="center",
                            va="bottom",
                            fontsize=8.5,
                        )
            ax.set_xticks(xs)
            ax.set_xticklabels([str(c) for c in categories], fontsize=9.5)
        elif kind == "line":
            for idx, s in enumerate(series):
                vals = [float(v) for v in s.get("values", [])]
                errs = s.get("errors")
                if errs:
                    ax.errorbar(
                        categories,
                        vals,
                        yerr=errs,
                        marker="o",
                        linewidth=2.0,
                        capsize=3,
                        label=s.get("name", f"Series {idx + 1}"),
                        color=palette[idx % len(palette)],
                    )
                else:
                    ax.plot(
                        categories,
                        vals,
                        marker="o",
                        linewidth=2.0,
                        label=s.get("name", f"Series {idx + 1}"),
                        color=palette[idx % len(palette)],
                    )
        elif kind == "scatter":
            for idx, s in enumerate(series):
                xs = [float(v) for v in s.get("x", categories)]
                ys = [float(v) for v in s.get("values", s.get("y", []))]
                ax.scatter(
                    xs,
                    ys,
                    s=46,
                    label=s.get("name", f"Series {idx + 1}"),
                    color=palette[idx % len(palette)],
                )
        else:
            plt.close(fig)
            return (False, f"unsupported chart kind: {kind}")

        if chart_spec.get("title"):
            ax.set_title(str(chart_spec["title"]), fontsize=11.5, fontweight="bold", pad=10)
        if chart_spec.get("xlabel"):
            ax.set_xlabel(str(chart_spec["xlabel"]), fontsize=10)
        if chart_spec.get("ylabel"):
            ax.set_ylabel(str(chart_spec["ylabel"]), fontsize=10)
        if chart_spec.get("ylim"):
            ax.set_ylim(chart_spec["ylim"])
        ax.grid(axis="y", linestyle="--", alpha=0.35)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        if len(series) > 1 or chart_spec.get("show_legend", False):
            ax.legend(frameon=False, fontsize=9)
        fig.tight_layout()
        out_png.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_png, dpi=dpi, facecolor="white")
        plt.close(fig)
        return (True, "ok")
    except Exception as exc:
        plt.close(fig)
        return (False, f"chart render error: {exc}")


def _chart_spec_to_table(chart_spec: Dict[str, Any]) -> List[List[str]]:
    cats = [str(c) for c in (chart_spec.get("categories") or chart_spec.get("x") or [])]
    series = chart_spec.get("series") or []
    hdr = [str(chart_spec.get("xlabel") or "Category")] + [
        str(s.get("name") or f"Series {i+1}") for i, s in enumerate(series)
    ]
    rows = [hdr]
    for i, c in enumerate(cats):
        row = [c]
        for s in series:
            vals = s.get("values", s.get("y", []))
            errs = s.get("errors")
            v = str(vals[i]) if i < len(vals) else ""
            if errs and i < len(errs) and errs[i] is not None:
                v = f"{v} ± {errs[i]}"
            row.append(v)
        rows.append(row)
    return rows


def build_deck(spec_path: str | Path, out_dir: str | Path) -> Dict[str, Any]:
    """Build a complete editable PPTX revision from deck_spec.json."""
    spec_path = Path(spec_path).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    spec_dir = spec_path.parent
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    if isinstance(spec, dict) and spec.get("_auto_draft_unrefined"):
        print(
            "SYNTHESIS_REMINDER: Building an unrefined auto-draft ('_auto_draft_unrefined': true). "
            "Read /input/material.json, /input/artifacts/slide-workorder.json, task.md, and sources/ "
            "to rewrite titles/claims/bullets into concise academic assertions and remove '_auto_draft_unrefined'.",
            file=sys.stderr,
        )

    slides_spec: List[Dict[str, Any]] = spec.get("slides") or []
    if not slides_spec:
        raise ValueError("deck_spec.json must define a non-empty 'slides' list")

    template_raw = spec.get("template")
    template_mode = "provided_template"
    if template_raw:
        template_path = _resolve_path(spec_dir, template_raw)
        if not template_path.exists():
            raise FileNotFoundError(f"Template not found: {template_path}")
    else:
        template_mode = "synthetic_fallback"
        canvas_override = spec.get("canvas_pt", [960.0, 540.0])
        template_path = _create_synthetic_template(out_dir / "_synthetic_template.pptx", canvas_override)

    starting_path: Optional[Path] = None
    if spec.get("starting"):
        cand = _resolve_path(spec_dir, spec["starting"])
        if cand.exists():
            starting_path = cand

    tpl_info = inspect_pptx(template_path)
    canvas_w, canvas_h = tpl_info["canvas_pt"]
    theme_colors = tpl_info["themes"][0]["colors"] if tpl_info["themes"] else {}
    major_fonts = tpl_info["themes"][0]["major_fonts"] if tpl_info["themes"] else {}
    minor_fonts = tpl_info["themes"][0]["minor_fonts"] if tpl_info["themes"] else {}

    global_style = spec.get("style") or {}
    default_lang = global_style.get("lang") or spec.get("language") or "zh-CN"
    if default_lang.lower().startswith("en"):
        default_lang = "en-US"
    elif default_lang.lower().startswith("zh"):
        default_lang = "zh-CN"

    # Load all parts from template ZIP, excluding old slides and notesSlides
    parts: Dict[str, bytes] = {}
    with zipfile.ZipFile(template_path, "r") as zf:
        for name in zf.namelist():
            if re.match(r"^ppt/slides/(_rels/)?slide\d+\.xml(\.rels)?$", name):
                continue
            if re.match(r"^ppt/notesSlides/(_rels/)?notesSlide\d+\.xml(\.rels)?$", name):
                continue
            parts[name] = zf.read(name)

    register_xml_namespaces_from_bytes(parts["ppt/presentation.xml"])
    pres_root = ET.fromstring(parts["ppt/presentation.xml"])
    pres_rels_root = ET.fromstring(parts["ppt/_rels/presentation.xml.rels"])
    ct_root = ET.fromstring(parts["[Content_Types].xml"])

    # Convert .potx content type to .pptx presentation content type if needed
    set_content_type_override(ct_root, "ppt/presentation.xml", CT_PRESENTATION)

    # Remove old slide overrides and presentation rels to old slides
    for o in list(ct_root.findall(qn("ct", "Override"))):
        pn = o.attrib.get("PartName", "")
        if re.match(r"^/ppt/(slides/slide|notesSlides/notesSlide)\d+\.xml$", pn):
            ct_root.remove(o)
    for rel in list(pres_rels_root.findall(qn("rel", "Relationship"))):
        if rel.attrib.get("Type") == REL_TYPE_SLIDE:
            pres_rels_root.remove(rel)

    sld_id_lst = ensure_sld_id_lst(pres_root)
    for ch in list(sld_id_lst):
        sld_id_lst.remove(ch)

    notes_master_path = ensure_notes_master_in_parts(parts, pres_root, pres_rels_root, ct_root)
    # Re-confirm ECMA-376 child ordering after notesMasterIdLst insertion
    sld_id_lst = ensure_sld_id_lst(pres_root)

    # Pre-open starting deck if media reuse via {"part": "ppt/media/..."} is requested
    starting_zip = zipfile.ZipFile(starting_path, "r") if starting_path else None

    total_slides = len(slides_spec)
    evidence_slides: List[Dict[str, Any]] = []
    speaker_lines: List[str] = [
        f"# Speaker Notes ({spec.get('case_id', 'untitled')})",
        f"- Audience: {spec.get('audience', 'unspecified')}",
        f"- Target Slides: {spec.get('count', total_slides)} (built: {total_slides})",
        f"- Target Duration: {spec.get('seconds', 'unspecified')} s",
        "",
    ]
    global_flags: List[Dict[str, Any]] = []
    if template_mode == "synthetic_fallback":
        global_flags.append(
            {
                "severity": "warning",
                "code": "synthetic_template_fallback",
                "detail": "No template file provided in deck_spec; synthesized clean 16:9 academic template.",
            }
        )

    expected_count = spec.get("count")
    if expected_count is not None and int(expected_count) != total_slides:
        global_flags.append(
            {
                "severity": "error",
                "code": "slide_count_mismatch",
                "detail": f"Expected {expected_count} slides, built {total_slides}.",
            }
        )

    total_seconds = 0.0
    valid_slide_ids: set[str] = set()
    next_media_num = next_part_number(parts.keys(), r"^ppt/media/image(\d+)\.")

    try:
        for idx, sspec in enumerate(slides_spec, start=1):
            style = {**global_style, **(sspec.get("style") or {})}
            layout = _choose_layout(tpl_info["layouts"], sspec, idx)
            master_bg = next(
                (m.get("bg_hex") for m in tpl_info["masters"] if m["path"] == layout["master"]),
                None,
            )
            bg_hex = layout.get("bg_hex") or master_bg or theme_colors.get("lt1") or "FFFFFF"
            is_dark = hex_luminance(bg_hex) < 0.35

            accent1 = _norm_hex(style.get("accent_color")) or theme_colors.get("accent1") or "1D4ED8"
            accent2 = theme_colors.get("accent2") or "0F766E"
            default_fg = "F8FAFC" if is_dark else (theme_colors.get("dk1") or "1B2A4A")
            default_muted = "CBD5E1" if is_dark else (theme_colors.get("dk2") or "475569")

            title_color = _norm_hex(style.get("title_color") or style.get("color")) or default_fg
            body_color = _norm_hex(style.get("body_color") or style.get("color")) or default_fg
            caption_color = _norm_hex(style.get("caption_color")) or default_muted
            footer_color = _norm_hex(style.get("footer_color")) or default_muted
            latin_font = style.get("latin") or minor_fonts.get("latin")
            ea_font = style.get("ea") or minor_fonts.get("ea")
            title_latin = style.get("title_latin") or style.get("latin") or major_fonts.get("latin")
            title_ea = style.get("title_ea") or style.get("ea") or major_fonts.get("ea")
            lang = style.get("lang") or default_lang

            role = (sspec.get("role") or ("cover" if idx == 1 else "content")).lower()
            is_cover = role in ("cover", "title")

            # Font hierarchy defaults & floors
            pref_title_pt = float(style.get("title_pt", 34 if is_cover else 26))
            min_title_pt = float(style.get("min_title", 20))
            pref_body_pt = float(style.get("body_pt", 20 if is_cover else 18))
            min_body_pt = float(style.get("min_body", 14))
            pref_table_pt = float(style.get("table_pt", 14))
            min_table_pt = float(style.get("min_table", 11))
            caption_pt = float(style.get("caption_pt", 12))
            footer_pt = float(style.get("footer_pt", 11))

            slide_flags: List[Dict[str, Any]] = []
            # Check text contrast against detected background
            if contrast_ratio(title_color, bg_hex) < 3.0:
                slide_flags.append(
                    {
                        "severity": "warning",
                        "code": "low_title_contrast",
                        "detail": f"title #{title_color} vs bg #{bg_hex} contrast={contrast_ratio(title_color, bg_hex)}",
                    }
                )
            if contrast_ratio(body_color, bg_hex) < 4.5:
                slide_flags.append(
                    {
                        "severity": "warning",
                        "code": "low_body_contrast",
                        "detail": f"body #{body_color} vs bg #{bg_hex} contrast={contrast_ratio(body_color, bg_hex)}",
                    }
                )

            # Locate template placeholders on selected layout
            phs = layout.get("placeholders", [])
            title_ph = next((p for p in phs if p["type"] in ("ctrTitle", "title")), None)
            sub_ph = next((p for p in phs if p["type"] == "subTitle"), None)
            body_phs = [p for p in phs if p["type"] in ("body", "obj")]

            margin_x = round(canvas_w * 0.045, 2)
            top_y = round(canvas_h * 0.045, 2)
            bottom_ratio = float(style.get("bottom", 0.90))
            content_bottom = round(canvas_h * bottom_ratio, 2)

            boxes_override = sspec.get("boxes") or {}
            title_box = boxes_override.get("title") or (
                title_ph["box_pt"]
                if title_ph and title_ph.get("box_pt")
                else ([margin_x, canvas_h * 0.24, canvas_w - 2 * margin_x, canvas_h * 0.22] if is_cover else [margin_x, top_y, canvas_w - 2 * margin_x, 54.0])
            )

            # Build slide XML tree
            sld_root = ET.Element(qn("p", "sld"))
            csld = ET.SubElement(sld_root, qn("p", "cSld"))
            sp_tree = ET.SubElement(csld, qn("p", "spTree"))
            nv_grp = ET.SubElement(sp_tree, qn("p", "nvGrpSpPr"))
            ET.SubElement(nv_grp, qn("p", "cNvPr"), {"id": "1", "name": ""})
            ET.SubElement(nv_grp, qn("p", "cNvGrpSpPr"))
            ET.SubElement(nv_grp, qn("p", "nvPr"))
            grp_sppr = ET.SubElement(sp_tree, qn("p", "grpSpPr"))
            gxfrm = ET.SubElement(grp_sppr, qn("a", "xfrm"))
            ET.SubElement(gxfrm, qn("a", "off"), {"x": "0", "y": "0"})
            ET.SubElement(gxfrm, qn("a", "ext"), {"cx": "0", "cy": "0"})
            ET.SubElement(gxfrm, qn("a", "chOff"), {"x": "0", "y": "0"})
            ET.SubElement(gxfrm, qn("a", "chExt"), {"cx": "0", "cy": "0"})

            sld_rels = ET.Element(qn("rel", "Relationships"))
            slide_path = f"ppt/slides/slide{idx}.xml"
            ET.SubElement(
                sld_rels,
                qn("rel", "Relationship"),
                {
                    "Id": "rId1",
                    "Type": REL_TYPE_LAYOUT,
                    "Target": relative_rel_target(slide_path, layout["path"]),
                },
            )

            shape_id = 2
            placed_elements: List[Dict[str, Any]] = []

            # 1) Title
            title_text = str(sspec.get("title") or "").strip()
            chosen_title_pt, title_ovf, _ = fit_font_size_for_paragraphs(
                [title_text], title_box[2], title_box[3], pref_title_pt, min_title_pt, line_spacing=1.18, space_after_pt=0.0, bullet_indent_pt=0.0
            )
            if title_ovf:
                slide_flags.append(
                    {
                        "severity": "warning",
                        "code": "title_overflow",
                        "detail": f"Title may overflow box {title_box} even at {min_title_pt}pt.",
                    }
                )
            if title_ph is None:
                slide_flags.append(
                    {
                        "severity": "info",
                        "code": "title_placeholder_missing",
                        "detail": f"Layout '{layout['name']}' lacked title placeholder; emitted positioned textbox.",
                    }
                )
            _add_text_shape(
                sp_tree,
                shape_id=shape_id,
                name="Title",
                box_pt=title_box,
                paragraphs=[title_text],
                font_pt=chosen_title_pt,
                bold=True,
                color_hex=title_color,
                latin=title_latin,
                ea=title_ea,
                lang=lang,
                align="l",
                bullets=False,
                ph_type=title_ph["type"] if title_ph else None,
                ph_idx=title_ph["idx"] if title_ph else None,
                line_spacing_pct=116000,
                space_after_pt=0.0,
            )
            placed_elements.append({"kind": "title", "box_pt": title_box, "font_pt": chosen_title_pt})
            shape_id += 1

            # 2) Optional Claim / Subtitle banner (for content slides)
            claim_text = str(sspec.get("claim") or "").strip()
            body_top = round(title_box[1] + title_box[3] + 10.0, 2)
            if not is_cover and claim_text and claim_text != title_text:
                claim_h = 30.0
                claim_box = boxes_override.get("claim") or [margin_x, body_top, canvas_w - 2 * margin_x, claim_h]
                claim_pt, claim_ovf, _ = fit_font_size_for_paragraphs(
                    [claim_text], claim_box[2], claim_box[3], max(13.0, pref_body_pt - 3.0), 12.0, line_spacing=1.15, space_after_pt=0.0, bullet_indent_pt=0.0
                )
                if claim_ovf:
                    claim_box = [claim_box[0], claim_box[1], claim_box[2], 44.0]
                _add_text_shape(
                    sp_tree,
                    shape_id=shape_id,
                    name="Slide Claim",
                    box_pt=claim_box,
                    paragraphs=[claim_text],
                    font_pt=claim_pt,
                    bold=True,
                    color_hex=accent1 if not is_dark else "93C5FD",
                    latin=latin_font,
                    ea=ea_font,
                    lang=lang,
                    align="l",
                    bullets=False,
                    fill_hex=(theme_colors.get("lt2") or "F1F5F9") if not is_dark else None,
                    line_spacing_pct=115000,
                    space_after_pt=0.0,
                )
                placed_elements.append({"kind": "claim", "box_pt": claim_box, "font_pt": claim_pt})
                shape_id += 1
                body_top = round(claim_box[1] + claim_box[3] + 10.0, 2)

            # 3) Body & Visuals region allocation
            body_items = [str(b).strip() for b in (sspec.get("body") or []) if str(b).strip()]
            visuals = sspec.get("visuals") or []

            # Density guard against F1 (wall-of-text paragraphs)
            body_char_count = sum(len(b) for b in body_items)
            if not is_cover and (len(body_items) > 6 or body_char_count > 340):
                slide_flags.append(
                    {
                        "severity": "warning",
                        "code": "high_text_density",
                        "detail": f"Slide body has {len(body_items)} bullets and {body_char_count} chars; consider condensing and moving details to speaker notes.",
                    }
                )

            avail_h = max(80.0, round(content_bottom - body_top, 2))
            avail_w = round(canvas_w - 2 * margin_x, 2)
            gap_pt = 16.0
            text_frac = float(sspec.get("text_fraction", style.get("text_fraction", 0.43)))

            body_box: Optional[List[float]] = None
            visual_region: Optional[List[float]] = None

            if is_cover:
                sub_lines = list(body_items)
                if claim_text and claim_text not in sub_lines:
                    sub_lines.insert(0, claim_text)
                body_items = sub_lines
                body_box = boxes_override.get("body") or (
                    sub_ph["box_pt"]
                    if sub_ph and sub_ph.get("box_pt")
                    else [margin_x, body_top + 12.0, avail_w, max(100.0, content_bottom - body_top - 20.0)]
                )
            elif body_items and visuals:
                if len(body_phs) >= 2 and "body" not in boxes_override and "visual" not in boxes_override:
                    b0 = body_phs[0]["box_pt"]
                    b1 = body_phs[1]["box_pt"]
                    if b0 and b1:
                        body_box = [b0[0], max(b0[1], body_top), b0[2], min(b0[3], content_bottom - max(b0[1], body_top))]
                        visual_region = [b1[0], max(b1[1], body_top), b1[2], min(b1[3], content_bottom - max(b1[1], body_top))]
                if body_box is None or visual_region is None:
                    bw = round((avail_w - gap_pt) * text_frac, 2)
                    vw = round(avail_w - gap_pt - bw, 2)
                    body_box = boxes_override.get("body") or [margin_x, body_top, bw, avail_h]
                    visual_region = boxes_override.get("visual") or [round(margin_x + bw + gap_pt, 2), body_top, vw, avail_h]
            elif body_items:
                if body_phs and body_phs[0].get("box_pt") and "body" not in boxes_override:
                    b0 = body_phs[0]["box_pt"]
                    top_b = max(b0[1], body_top)
                    body_box = [b0[0], top_b, b0[2], max(80.0, min(b0[3], content_bottom - top_b))]
                else:
                    body_box = boxes_override.get("body") or [margin_x, body_top, avail_w, avail_h]
            elif visuals:
                visual_region = boxes_override.get("visual") or [margin_x, body_top, avail_w, avail_h]

            chosen_body_pt: Optional[float] = None
            if body_items and body_box is not None:
                chosen_body_pt, body_ovf, est_h = fit_font_size_for_paragraphs(
                    body_items,
                    body_box[2],
                    body_box[3],
                    pref_body_pt,
                    min_body_pt,
                    line_spacing=1.25,
                    space_after_pt=6.0,
                    bullet_indent_pt=0.0 if is_cover else 18.0,
                )
                if body_ovf:
                    slide_flags.append(
                        {
                            "severity": "error",
                            "code": "body_text_overflow",
                            "detail": f"Body estimated height {est_h}pt exceeds box height {body_box[3]}pt at min_body={min_body_pt}pt.",
                        }
                    )
                target_ph = sub_ph if is_cover else (body_phs[0] if body_phs else None)
                if target_ph is None:
                    slide_flags.append(
                        {
                            "severity": "info",
                            "code": "body_placeholder_missing",
                            "detail": f"Layout '{layout['name']}' lacked body placeholder; emitted positioned textbox.",
                        }
                    )
                _add_text_shape(
                    sp_tree,
                    shape_id=shape_id,
                    name="Subtitle" if is_cover else "Body",
                    box_pt=body_box,
                    paragraphs=body_items,
                    font_pt=chosen_body_pt,
                    bold=False,
                    color_hex=body_color,
                    latin=latin_font,
                    ea=ea_font,
                    lang=lang,
                    align="l",
                    bullets=not is_cover,
                    ph_type=target_ph["type"] if target_ph else None,
                    ph_idx=target_ph["idx"] if target_ph else None,
                    line_spacing_pct=124000,
                    space_after_pt=7.0,
                )
                placed_elements.append({"kind": "body", "box_pt": body_box, "font_pt": chosen_body_pt})
                shape_id += 1

            # 4) Visuals (cite_original image / redraw_from_data chart / native_table)
            visual_records: List[Dict[str, Any]] = []
            if visuals and visual_region is not None:
                cols = max(1, int(sspec.get("cols", min(2, len(visuals)) if len(visuals) > 1 else 1)))
                rows_grid = int(math.ceil(len(visuals) / cols))
                cell_gap = 12.0
                cell_w = round((visual_region[2] - cell_gap * (cols - 1)) / cols, 2)
                cell_h = round((visual_region[3] - cell_gap * (rows_grid - 1)) / rows_grid, 2)

                for v_idx, vis in enumerate(visuals):
                    r_g = v_idx // cols
                    c_g = v_idx % cols
                    vbox = vis.get("box") or [
                        round(visual_region[0] + c_g * (cell_w + cell_gap), 2),
                        round(visual_region[1] + r_g * (cell_h + cell_gap), 2),
                        cell_w,
                        cell_h,
                    ]
                    caption = str(vis.get("caption") or "").strip()
                    v_source = str(vis.get("source") or "").strip()
                    v_policy = str(vis.get("policy") or "").strip()
                    min_caption_pt = float(style.get("min_caption", 10.0))
                    if caption:
                        if "caption_h" in vis and vis["caption_h"] is not None:
                            cap_h = float(vis["caption_h"])
                        else:
                            est_cap_h = estimate_paragraphs_height_pt(
                                [caption], vbox[2], caption_pt, line_spacing=1.22, space_after_pt=2.0, bullet_indent_pt=0.0
                            ) + 4.0
                            max_cap_h = max(30.0, round(vbox[3] * 0.36, 2))
                            cap_h = round(max(26.0, min(max_cap_h, est_cap_h)), 2)
                    else:
                        cap_h = 0.0
                    cap_gap = 6.0 if caption else 0.0
                    media_box = [vbox[0], vbox[1], vbox[2], max(40.0, round(vbox[3] - cap_h - cap_gap, 2))]
                    cap_box = [vbox[0], round(media_box[1] + media_box[3] + cap_gap, 2), vbox[2], cap_h] if caption else None
                    tbl_pal = resolve_table_palette(bg_hex, theme_colors, accent1, body_color_override=body_color)

                    if not v_source:
                        slide_flags.append(
                            {
                                "severity": "warning",
                                "code": "visual_missing_source",
                                "detail": f"Visual #{v_idx + 1} has empty 'source' provenance.",
                            }
                        )

                    # Case A: Native editable table
                    if "table" in vis and vis["table"]:
                        table_rows = [[str(cell) for cell in row] for row in vis["table"]]
                        v_policy = v_policy or "native_table"
                        t_pt = pref_table_pt
                        if len(table_rows) > 6:
                            t_pt = max(min_table_pt, pref_table_pt - 2.0)
                        _add_table_shape(
                            sp_tree,
                            shape_id=shape_id,
                            name=f"Table {v_idx + 1}",
                            box_pt=media_box,
                            rows=table_rows,
                            font_pt=t_pt,
                            header_fill=tbl_pal["header_fill"],
                            header_text=tbl_pal["header_text"],
                            body_text=tbl_pal["body_text"],
                            zebra_fill=tbl_pal["even_fill"],
                            border_hex=tbl_pal["border_hex"],
                            latin=latin_font,
                            ea=ea_font,
                            lang=lang,
                            odd_fill=tbl_pal["odd_fill"],
                        )
                        placed_elements.append({"kind": "table", "box_pt": media_box, "font_pt": t_pt})
                        shape_id += 1
                        visual_records.append(
                            {
                                "kind": "native_table",
                                "policy": v_policy,
                                "rows": len(table_rows),
                                "cols": len(table_rows[0]) if table_rows else 0,
                                "caption": caption,
                                "source": v_source,
                                "box_pt": media_box,
                            }
                        )
                    # Case B: Data-bound chart redraw (strictly from verified numeric arrays)
                    elif "chart" in vis and vis["chart"]:
                        v_policy = v_policy or "redraw_from_data"
                        chart_png = out_dir / "charts" / f"slide{idx:02d}_chart{v_idx + 1}.png"
                        ok_chart, chart_msg = _render_data_chart_png(
                            vis["chart"], chart_png, [accent1, accent2, theme_colors.get("accent3", "B45309")]
                        )
                        if ok_chart:
                            img_bytes = chart_png.read_bytes()
                            dims = read_image_dimensions(img_bytes)
                            fitted = fit_aspect_box(media_box, dims)
                            m_part = f"ppt/media/image{next_media_num}.png"
                            next_media_num += 1
                            parts[m_part] = img_bytes
                            ensure_content_type_default(ct_root, "png", IMAGE_CONTENT_TYPES["png"])
                            rid = next_rel_id(sld_rels)
                            ET.SubElement(
                                sld_rels,
                                qn("rel", "Relationship"),
                                {"Id": rid, "Type": REL_TYPE_IMAGE, "Target": relative_rel_target(slide_path, m_part)},
                            )
                            _add_picture_shape(sp_tree, shape_id, f"Chart {v_idx + 1}", rid, fitted, descr=caption)
                            placed_elements.append({"kind": "chart_image", "box_pt": fitted})
                            shape_id += 1
                            visual_records.append(
                                {
                                    "kind": "redraw_from_data",
                                    "policy": v_policy,
                                    "media_part": m_part,
                                    "pixels": list(dims) if dims else None,
                                    "sha256": sha256_bytes(img_bytes),
                                    "caption": caption,
                                    "source": v_source,
                                    "box_pt": fitted,
                                }
                            )
                        else:
                            # Honest fallback: emit native editable table with exact data instead of fake placeholder
                            fallback_rows = _chart_spec_to_table(vis["chart"])
                            _add_table_shape(
                                sp_tree,
                                shape_id=shape_id,
                                name=f"Data Table Fallback {v_idx + 1}",
                                box_pt=media_box,
                                rows=fallback_rows,
                                font_pt=pref_table_pt,
                                header_fill=tbl_pal["header_fill"],
                                header_text=tbl_pal["header_text"],
                                body_text=tbl_pal["body_text"],
                                zebra_fill=tbl_pal["even_fill"],
                                border_hex=tbl_pal["border_hex"],
                                latin=latin_font,
                                ea=ea_font,
                                lang=lang,
                                odd_fill=tbl_pal["odd_fill"],
                            )
                            placed_elements.append({"kind": "table_fallback", "box_pt": media_box, "font_pt": pref_table_pt})
                            shape_id += 1
                            slide_flags.append(
                                {
                                    "severity": "warning",
                                    "code": "chart_fallback_to_table",
                                    "detail": f"Chart render fell back to native table ({chart_msg}).",
                                }
                            )
                            visual_records.append(
                                {
                                    "kind": "native_table_fallback",
                                    "policy": v_policy,
                                    "reason": chart_msg,
                                    "caption": caption,
                                    "source": v_source,
                                    "box_pt": media_box,
                                }
                            )
                    # Case C: Original image file or reused starting-deck media part
                    else:
                        v_policy = v_policy or "cite_original"
                        img_bytes = None
                        ext = "png"
                        origin_ref = ""
                        if vis.get("file"):
                            img_path = _resolve_path(spec_dir, vis["file"])
                            origin_ref = str(img_path)
                            if img_path.exists():
                                img_bytes, ext, conv_note, conv_err = prepare_raster_image_bytes(
                                    img_path, out_dir / "raster_cache", dpi=300
                                )
                                if conv_note:
                                    slide_flags.append(
                                        {"severity": "info", "code": "visual_rasterized", "detail": conv_note}
                                    )
                                if conv_err:
                                    slide_flags.append(
                                        {"severity": "error", "code": "unsupported_visual_format", "detail": conv_err}
                                    )
                            else:
                                slide_flags.append(
                                    {
                                        "severity": "error",
                                        "code": "missing_visual_file",
                                        "detail": f"Image file not found: {img_path}",
                                    }
                                )
                        elif vis.get("part") and starting_zip is not None:
                            part_ref = vis["part"].lstrip("/")
                            origin_ref = f"starting:{part_ref}"
                            if part_ref in starting_zip.namelist():
                                cand_bytes = starting_zip.read(part_ref)
                                ext = posixpath.splitext(part_ref)[1].lstrip(".").lower() or "png"
                                if read_image_dimensions(cand_bytes) is not None:
                                    img_bytes = cand_bytes
                                else:
                                    slide_flags.append(
                                        {
                                            "severity": "error",
                                            "code": "unsupported_visual_format",
                                            "detail": f"Starting media part '{part_ref}' is not a valid raster image.",
                                        }
                                    )
                            else:
                                slide_flags.append(
                                    {
                                        "severity": "error",
                                        "code": "missing_starting_media",
                                        "detail": f"Starting deck media part not found: {part_ref}",
                                    }
                                )
                        else:
                            slide_flags.append(
                                {
                                    "severity": "error",
                                    "code": "invalid_visual_spec",
                                    "detail": f"Visual #{v_idx + 1} must specify file, part, table, or chart.",
                                }
                            )

                        if img_bytes is not None:
                            dims = read_image_dimensions(img_bytes)
                            fitted = fit_aspect_box(media_box, dims)
                            if dims and (fitted[2] / 72.0) > 0:
                                eff_dpi = dims[0] / (fitted[2] / 72.0)
                                if eff_dpi < 90:
                                    slide_flags.append(
                                        {
                                            "severity": "warning",
                                            "code": "low_image_resolution",
                                            "detail": f"Image {origin_ref} effective DPI={eff_dpi:.1f} (<90).",
                                        }
                                    )
                            m_part = f"ppt/media/image{next_media_num}.{ext}"
                            next_media_num += 1
                            parts[m_part] = img_bytes
                            ensure_content_type_default(
                                ct_root, ext, IMAGE_CONTENT_TYPES.get(ext, "application/octet-stream")
                            )
                            rid = next_rel_id(sld_rels)
                            ET.SubElement(
                                sld_rels,
                                qn("rel", "Relationship"),
                                {"Id": rid, "Type": REL_TYPE_IMAGE, "Target": relative_rel_target(slide_path, m_part)},
                            )
                            _add_picture_shape(sp_tree, shape_id, f"Figure {v_idx + 1}", rid, fitted, descr=caption)
                            placed_elements.append({"kind": "image", "box_pt": fitted})
                            shape_id += 1
                            visual_records.append(
                                {
                                    "kind": "image",
                                    "policy": v_policy,
                                    "origin": origin_ref,
                                    "media_part": m_part,
                                    "pixels": list(dims) if dims else None,
                                    "sha256": sha256_bytes(img_bytes),
                                    "caption": caption,
                                    "source": v_source,
                                    "box_pt": fitted,
                                }
                            )

                    if caption and cap_box is not None:
                        chosen_cap_pt, cap_ovf, cap_est_h = fit_font_size_for_paragraphs(
                            [caption],
                            cap_box[2],
                            cap_box[3],
                            caption_pt,
                            min_caption_pt,
                            line_spacing=1.20,
                            space_after_pt=0.0,
                            bullet_indent_pt=0.0,
                        )
                        if cap_ovf:
                            slide_flags.append(
                                {
                                    "severity": "warning",
                                    "code": "caption_overflow",
                                    "detail": f"Caption #{v_idx + 1} estimated height {cap_est_h}pt exceeds box {cap_box[3]}pt even at {min_caption_pt}pt.",
                                }
                            )
                        _add_text_shape(
                            sp_tree,
                            shape_id=shape_id,
                            name=f"Caption {v_idx + 1}",
                            box_pt=cap_box,
                            paragraphs=[caption],
                            font_pt=chosen_cap_pt,
                            italic=False,
                            color_hex=caption_color,
                            latin=latin_font,
                            ea=ea_font,
                            lang=lang,
                            align="ctr",
                            bullets=False,
                            line_spacing_pct=116000,
                            space_after_pt=0.0,
                        )
                        placed_elements.append({"kind": "caption", "box_pt": cap_box, "font_pt": chosen_cap_pt})
                        shape_id += 1

            # 5) Optional Footer (respects template footer when style.footer == "")
            footer_tpl = style.get("footer")
            if footer_tpl is None:
                footer_tpl = "" if is_cover else "{page} / {total}"
            if footer_tpl:
                footer_text = (
                    str(footer_tpl)
                    .replace("{page}", str(idx))
                    .replace("{total}", str(total_slides))
                    .replace("{case_id}", str(spec.get("case_id", "")))
                )
                footer_box = boxes_override.get("footer") or [
                    margin_x,
                    round(canvas_h - 32.0, 2),
                    avail_w,
                    22.0,
                ]
                _add_text_shape(
                    sp_tree,
                    shape_id=shape_id,
                    name="Footer",
                    box_pt=footer_box,
                    paragraphs=[footer_text],
                    font_pt=footer_pt,
                    color_hex=footer_color,
                    latin=latin_font,
                    ea=ea_font,
                    lang=lang,
                    align="r",
                    bullets=False,
                    line_spacing_pct=105000,
                    space_after_pt=0.0,
                )
                placed_elements.append({"kind": "footer", "box_pt": footer_box, "font_pt": footer_pt})
                shape_id += 1

            # 6) Geometry self-check (out-of-bounds & inter-element overlap)
            for el in placed_elements:
                if box_out_of_bounds(el["box_pt"], [canvas_w, canvas_h]):
                    slide_flags.append(
                        {
                            "severity": "error",
                            "code": "element_out_of_bounds",
                            "detail": f"{el['kind']} box {el['box_pt']} exceeds canvas {[canvas_w, canvas_h]}.",
                        }
                    )
            for i_e in range(len(placed_elements)):
                for j_e in range(i_e + 1, len(placed_elements)):
                    a_el, b_el = placed_elements[i_e], placed_elements[j_e]
                    if boxes_overlap(a_el["box_pt"], b_el["box_pt"]):
                        slide_flags.append(
                            {
                                "severity": "error",
                                "code": "element_overlap",
                                "detail": f"{a_el['kind']} {a_el['box_pt']} overlaps {b_el['kind']} {b_el['box_pt']}.",
                            }
                        )

            clr = ET.SubElement(sld_root, qn("p", "clrMapOvr"))
            ET.SubElement(clr, qn("a", "masterClrMapping"))

            # 7) Speaker notes slide
            notes_text = str(sspec.get("notes") or "").strip()
            if not notes_text:
                slide_flags.append(
                    {
                        "severity": "warning",
                        "code": "empty_speaker_notes",
                        "detail": "Slide has no speaker notes.",
                    }
                )
            notes_path = f"ppt/notesSlides/notesSlide{idx}.xml"
            parts[notes_path] = minimal_notes_slide_xml(notes_text, lang=lang)
            n_rels = ET.Element(qn("rel", "Relationships"))
            ET.SubElement(
                n_rels,
                qn("rel", "Relationship"),
                {"Id": "rId1", "Type": REL_TYPE_NOTES_MASTER, "Target": relative_rel_target(notes_path, notes_master_path)},
            )
            ET.SubElement(
                n_rels,
                qn("rel", "Relationship"),
                {"Id": "rId2", "Type": REL_TYPE_SLIDE, "Target": relative_rel_target(notes_path, slide_path)},
            )
            parts[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = serialize_xml(n_rels, default_ns=NS["rel"])
            set_content_type_override(ct_root, notes_path, CT_NOTES)

            n_rid = next_rel_id(sld_rels)
            ET.SubElement(
                sld_rels,
                qn("rel", "Relationship"),
                {"Id": n_rid, "Type": REL_TYPE_NOTES, "Target": relative_rel_target(slide_path, notes_path)},
            )

            slide_bytes = serialize_xml(sld_root)
            parts[slide_path] = slide_bytes
            parts[f"ppt/slides/_rels/slide{idx}.xml.rels"] = serialize_xml(sld_rels, default_ns=NS["rel"])
            set_content_type_override(ct_root, slide_path, CT_SLIDE)

            pres_rid = next_rel_id(pres_rels_root)
            ET.SubElement(
                pres_rels_root,
                qn("rel", "Relationship"),
                {"Id": pres_rid, "Type": REL_TYPE_SLIDE, "Target": relative_rel_target("ppt/presentation.xml", slide_path)},
            )
            sid_val = str(256 + idx)
            valid_slide_ids.add(sid_val)
            ET.SubElement(sld_id_lst, qn("p", "sldId"), {"id": sid_val, qn("r", "id"): pres_rid})

            sec = float(sspec.get("seconds", 0.0) or 0.0)
            total_seconds += sec

            sources_list = sspec.get("sources") or []
            if not sources_list:
                slide_flags.append(
                    {
                        "severity": "warning",
                        "code": "missing_slide_sources",
                        "detail": "Slide has no source provenance entries.",
                    }
                )

            evidence_slides.append(
                {
                    "index": idx,
                    "slide_path": slide_path,
                    "slide_sha256": sha256_bytes(slide_bytes),
                    "role": role,
                    "layout_path": layout["path"],
                    "layout_name": layout["name"],
                    "title": title_text,
                    "claim": claim_text,
                    "body": body_items,
                    "seconds": sec,
                    "from_slides": sspec.get("from", []),
                    "sources": sources_list,
                    "visuals": visual_records,
                    "uncertainty": sspec.get("uncertainty", ""),
                    "changes": sspec.get("changes", ""),
                    "elements": placed_elements,
                    "flags": slide_flags,
                }
            )
            speaker_lines.append(f"## Slide {idx}: {title_text} ({role}, {sec:.0f}s)")
            if claim_text:
                speaker_lines.append(f"- **Claim**: {claim_text}")
            speaker_lines.append(notes_text or "(no speaker notes)")
            speaker_lines.append("")
    finally:
        if starting_zip is not None:
            starting_zip.close()

    prune_stale_slide_refs(pres_root, valid_slide_ids)
    parts["ppt/presentation.xml"] = serialize_xml(pres_root)
    parts["ppt/_rels/presentation.xml.rels"] = serialize_xml(pres_rels_root, default_ns=NS["rel"])
    parts["[Content_Types].xml"] = serialize_xml(ct_root, default_ns=NS["ct"])

    deck_out = out_dir / "deck.pptx"
    with zipfile.ZipFile(deck_out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            zf.writestr(name, data)

    deck_sha = sha256_file(deck_out)
    post_inspect = inspect_pptx(deck_out)

    # Check speaking time budget if specified
    target_sec = spec.get("seconds")
    if target_sec and total_seconds > 0:
        if abs(total_seconds - float(target_sec)) > max(15.0, float(target_sec) * 0.15):
            global_flags.append(
                {
                    "severity": "warning",
                    "code": "time_budget_deviation",
                    "detail": f"Sum of slide seconds ({total_seconds:.0f}s) deviates from target ({target_sec}s).",
                }
            )

    evidence = {
        "case_id": spec.get("case_id", ""),
        "mode": "build",
        "deck_path": str(deck_out),
        "deck_sha256": deck_sha,
        "template_mode": template_mode,
        "template_path": str(template_path),
        "template_sha256": tpl_info["sha256"],
        "starting_path": str(starting_path) if starting_path else None,
        "canvas_pt": post_inspect["canvas_pt"],
        "aspect_ratio": post_inspect["aspect_ratio"],
        "audience": spec.get("audience", ""),
        "language": default_lang,
        "slide_count": total_slides,
        "target_slide_count": expected_count,
        "total_seconds": total_seconds,
        "target_seconds": target_sec,
        "fonts_referenced": post_inspect["fonts_referenced"],
        "omissions": spec.get("omissions", []),
        "global_flags": global_flags,
        "slides": evidence_slides,
    }

    (out_dir / "evidence_map.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "speaker_notes.md").write_text("\n".join(speaker_lines), encoding="utf-8")
    shutil.copy2(spec_path, out_dir / "deck_spec.json")

    replay = {
        "mode": "build",
        "spec_file": str(spec_path),
        "spec_sha256": sha256_file(spec_path),
        "template_sha256": tpl_info["sha256"],
        "deck_sha256": deck_sha,
        "materials": [
            {
                "path": m,
                "exists": _resolve_path(spec_dir, m).exists(),
                "sha256": sha256_file(_resolve_path(spec_dir, m)) if _resolve_path(spec_dir, m).exists() else None,
            }
            for m in (spec.get("materials") or [])
        ],
    }
    (out_dir / "replay_manifest.json").write_text(json.dumps(replay, ensure_ascii=False, indent=2), encoding="utf-8")
    return evidence
