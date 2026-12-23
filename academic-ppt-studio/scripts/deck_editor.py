#!/usr/bin/env python3
"""Surgical in-place OOXML PPTX editor with slide-level diff & blast-radius verification.

Untouched slides, slideMasters, slideLayouts, themes, and unrelated media/charts
are copied byte-for-byte verbatim from the source deck so localized edits never
corrupt masters or neighboring slides.
"""

from __future__ import annotations

import copy
import difflib
import json
import posixpath
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from editor_helpers import (
    _add_picture_shape,
    _add_table_shape,
    _add_text_shape,
    _chart_spec_to_table,
    _choose_layout,
    _render_data_chart_png,
    _resolve_path,
    _split_bold_segments,
)
from ooxml_core import (
    CT_NOTES,
    CT_PRESENTATION,
    CT_SLIDE,
    IMAGE_CONTENT_TYPES,
    NS,
    REL_TYPE_IMAGE,
    REL_TYPE_LAYOUT,
    REL_TYPE_NOTES,
    REL_TYPE_NOTES_MASTER,
    REL_TYPE_SLIDE,
    ensure_content_type_default,
    ensure_notes_master_in_parts,
    ensure_sld_id_lst,
    estimate_paragraphs_height_pt,
    extract_font_sizes_pt,
    extract_text_paragraphs,
    extract_xfrm_pt,
    fit_aspect_box,
    fit_font_size_for_paragraphs,
    hex_luminance,
    inspect_pptx,
    minimal_notes_slide_xml,
    next_part_number,
    next_rel_id,
    prepare_raster_image_bytes,
    prune_stale_slide_refs,
    pt_to_emu,
    qn,
    read_image_dimensions,
    register_xml_namespaces_from_bytes,
    relative_rel_target,
    rels_path_for,
    remove_content_type_override,
    resolve_rel_target,
    resolve_table_palette,
    serialize_xml,
    set_content_type_override,
    sha256_bytes,
    sha256_file,
)


def _find_target_shape(
    sp_tree: ET.Element,
    ph_types: Sequence[str] = (),
    shape_id: Optional[str] = None,
    shape_name: Optional[str] = None,
    ph_idx: Optional[str] = None,
) -> Optional[ET.Element]:
    shapes = sp_tree.findall(qn("p", "sp"))
    if shape_id is not None:
        for sp in shapes:
            cnv = sp.find(f"{qn('p', 'nvSpPr')}/{qn('p', 'cNvPr')}")
            if cnv is not None and cnv.attrib.get("id") == str(shape_id):
                return sp
    if shape_name:
        for sp in shapes:
            cnv = sp.find(f"{qn('p', 'nvSpPr')}/{qn('p', 'cNvPr')}")
            if cnv is not None and cnv.attrib.get("name", "").lower() == shape_name.lower():
                return sp
    if ph_idx is not None:
        for sp in shapes:
            ph = sp.find(f"{qn('p', 'nvSpPr')}/{qn('p', 'nvPr')}/{qn('p', 'ph')}")
            if ph is not None and ph.attrib.get("idx") == str(ph_idx):
                return sp
    if ph_types:
        for sp in shapes:
            ph = sp.find(f"{qn('p', 'nvSpPr')}/{qn('p', 'nvPr')}/{qn('p', 'ph')}")
            if ph is not None and ph.attrib.get("type", "body") in ph_types:
                return sp
    # Heuristic fallback: pick largest-font top-region title shape (skipping small kicker pills) or first non-title body shape
    if "title" in ph_types or "ctrTitle" in ph_types:
        best = None
        best_key = (0.0, 1e9)
        for sp in shapes:
            tx = sp.find(qn("p", "txBody"))
            if tx is None:
                continue
            cnv = sp.find(f"{qn('p', 'nvSpPr')}/{qn('p', 'cNvPr')}")
            sname_l = (cnv.attrib.get("name", "") if cnv is not None else "").strip().lower()
            if sname_l in ("pilltext", "pillbg", "footer", "slidenum", "takeaway", "takeawaytext") or sname_l.startswith("caption"):
                continue
            box = extract_xfrm_pt(sp)
            y = box[1] if box else 0.0
            if y > 220.0:
                continue
            f_sizes = extract_font_sizes_pt(tx)
            max_fs = max(f_sizes) if f_sizes else 18.0
            cand_key = (-max_fs, y)
            if best is None or cand_key < best_key:
                best_key = cand_key
                best = sp
        if best is not None:
            return best
    if "body" in ph_types or "obj" in ph_types:
        for sp in shapes:
            ph = sp.find(f"{qn('p', 'nvSpPr')}/{qn('p', 'nvPr')}/{qn('p', 'ph')}")
            if ph is not None and ph.attrib.get("type") in ("title", "ctrTitle", "sldNum", "ftr", "dt"):
                continue
            if sp.find(qn("p", "txBody")) is not None:
                return sp
    return None


def _replace_txbody_paragraphs_preserving_style(
    sp: ET.Element,
    new_paragraphs: Sequence[str],
    layout_box_fallback: Optional[List[float]] = None,
    font_pt_override: Optional[float] = None,
    min_pt: float = 13.0,
    fit_font: bool = True,
    bullets: Optional[bool] = None,
) -> Dict[str, Any]:
    """Replace paragraphs inside a shape's p:txBody while inheriting original pPr & rPr styling."""
    tx = sp.find(qn("p", "txBody"))
    if tx is None:
        tx = ET.SubElement(sp, qn("p", "txBody"))
        ET.SubElement(tx, qn("a", "bodyPr"))
        ET.SubElement(tx, qn("a", "lstStyle"))

    old_paras = tx.findall(qn("a", "p"))
    sample_ppr: Optional[ET.Element] = None
    sample_rpr: Optional[ET.Element] = None
    sample_rpr_nonbold: Optional[ET.Element] = None
    for op in old_paras:
        if sample_ppr is None and op.find(qn("a", "pPr")) is not None:
            sample_ppr = copy.deepcopy(op.find(qn("a", "pPr")))
        for r in op.findall(qn("a", "r")):
            cand = r.find(qn("a", "rPr"))
            if cand is not None:
                if sample_rpr is None:
                    sample_rpr = copy.deepcopy(cand)
                if sample_rpr_nonbold is None and cand.attrib.get("b") != "1":
                    sample_rpr_nonbold = copy.deepcopy(cand)
    base_sample_rpr = sample_rpr_nonbold if sample_rpr_nonbold is not None else sample_rpr

    # Determine starting font size from existing rPr or override
    orig_sizes = extract_font_sizes_pt(tx)
    base_pt = float(font_pt_override or (orig_sizes[0] if orig_sizes else 18.0))
    box = extract_xfrm_pt(sp) or layout_box_fallback
    chosen_pt = base_pt
    overflow = False
    if fit_font and box and box[2] > 0 and box[3] > 0:
        chosen_pt, overflow, _ = fit_font_size_for_paragraphs(
            new_paragraphs, box[2], box[3], base_pt, min_pt
        )

    # Remove old paragraphs
    for op in old_paras:
        tx.remove(op)

    lines = list(new_paragraphs) if new_paragraphs else [""]
    for ln in lines:
        p = ET.SubElement(tx, qn("a", "p"))
        if sample_ppr is not None:
            ppr = copy.deepcopy(sample_ppr)
            if bullets is True:
                for bn in list(ppr.findall(qn("a", "buNone"))):
                    ppr.remove(bn)
                if ppr.find(qn("a", "buChar")) is None and ppr.find(qn("a", "buAutoNum")) is None:
                    ET.SubElement(ppr, qn("a", "buChar"), {"char": "•"})
            elif bullets is False:
                for bc in list(ppr.findall(qn("a", "buChar"))):
                    ppr.remove(bc)
                if ppr.find(qn("a", "buNone")) is None:
                    ET.SubElement(ppr, qn("a", "buNone"))
            p.append(ppr)
        elif bullets:
            ppr = ET.SubElement(p, qn("a", "pPr"), {"marL": "228600", "indent": "-171450"})
            ET.SubElement(ppr, qn("a", "buChar"), {"char": "•"})

        has_inline_bold = "**" in ln
        for seg_text, seg_bold in _split_bold_segments(ln):
            r = ET.SubElement(p, qn("a", "r"))
            if base_sample_rpr is not None:
                rpr = copy.deepcopy(base_sample_rpr)
            else:
                rpr = ET.Element(qn("a", "rPr"), {"lang": "zh-CN", "dirty": "0"})
            if font_pt_override is not None or chosen_pt != base_pt or "sz" in rpr.attrib:
                rpr.attrib["sz"] = str(int(round(chosen_pt * 100)))
            if seg_bold:
                rpr.attrib["b"] = "1"
            elif has_inline_bold:
                rpr.attrib.pop("b", None)
            r.append(rpr)
            t = ET.SubElement(r, qn("a", "t"))
            t.text = seg_text

        end_attrib = {"lang": sample_rpr.attrib.get("lang", "zh-CN") if sample_rpr is not None else "zh-CN", "dirty": "0"}
        if chosen_pt:
            end_attrib["sz"] = str(int(round(chosen_pt * 100)))
        ET.SubElement(p, qn("a", "endParaRPr"), end_attrib)

    return {"chosen_font_pt": chosen_pt, "overflow": overflow, "box_pt": box}


def _replace_text_in_slide_xml(
    sroot: ET.Element,
    find_str: str,
    replace_str: str,
    use_regex: bool = False,
) -> int:
    """Replace text across <a:t> elements (and cross-run paragraphs if needed) inside a slide."""
    count = 0
    for p in sroot.findall(f".//{qn('a', 'p')}"):
        runs = p.findall(qn("a", "r"))
        if not runs:
            continue
        # Fast path: per-run replacement preserves exact run formatting
        run_hit = False
        for r in runs:
            t = r.find(qn("a", "t"))
            if t is None or not t.text:
                continue
            if use_regex:
                new_t, n = re.subn(find_str, replace_str, t.text)
            else:
                n = t.text.count(find_str)
                new_t = t.text.replace(find_str, replace_str) if n else t.text
            if n:
                t.text = new_t
                count += n
                run_hit = True
        if run_hit:
            continue
        # Cross-run fallback when PPT splits a phrase across runs
        joined = "".join((r.find(qn("a", "t")).text or "") for r in runs if r.find(qn("a", "t")) is not None)
        if not joined:
            continue
        if use_regex:
            new_j, n = re.subn(find_str, replace_str, joined)
        else:
            n = joined.count(find_str)
            new_j = joined.replace(find_str, replace_str) if n else joined
        if n:
            first_t = runs[0].find(qn("a", "t"))
            if first_t is not None:
                first_t.text = new_j
            for extra_r in runs[1:]:
                et = extra_r.find(qn("a", "t"))
                if et is not None:
                    et.text = ""
            count += n
    return count


def _max_shape_id(sp_tree: ET.Element) -> int:
    mx = 1
    for cnv in sp_tree.findall(f".//{qn('p', 'cNvPr')}"):
        cid = cnv.attrib.get("id", "")
        if cid.isdigit():
            mx = max(mx, int(cid))
    return mx


def _patch_table_in_slide(
    sp_tree: ET.Element,
    op: Dict[str, Any],
) -> Tuple[bool, str]:
    tbls = sp_tree.findall(f".//{qn('a', 'tbl')}")
    if not tbls:
        return (False, "no table found on target slide")
    t_idx = int(op.get("table_index", 0))
    if t_idx < 0 or t_idx >= len(tbls):
        return (False, f"table_index {t_idx} out of range ({len(tbls)} tables)")
    tbl = tbls[t_idx]
    trs = tbl.findall(qn("a", "tr"))

    if "cells" in op:
        changed = 0
        for cell_patch in op["cells"]:
            r_i = int(cell_patch["row"])
            c_i = int(cell_patch["col"])
            val = str(cell_patch["value"])
            if r_i < 0 or r_i >= len(trs):
                continue
            tcs = trs[r_i].findall(qn("a", "tc"))
            if c_i < 0 or c_i >= len(tcs):
                continue
            _set_table_cell_text(tcs[c_i], val)
            changed += 1
        return (changed > 0, f"patched {changed} table cell(s)")

    if "rows" in op:
        new_rows = [[str(c) for c in row] for row in op["rows"]]
        changed = 0
        for r_i, row_vals in enumerate(new_rows):
            if r_i >= len(trs):
                break
            tcs = trs[r_i].findall(qn("a", "tc"))
            for c_i, val in enumerate(row_vals):
                if c_i >= len(tcs):
                    break
                _set_table_cell_text(tcs[c_i], val)
                changed += 1
        return (changed > 0, f"updated {changed} cell(s) in existing table")
    return (False, "table patch requires 'cells' or 'rows'")


def _set_table_cell_text(tc: ET.Element, text: str) -> None:
    tx = tc.find(qn("a", "txBody"))
    if tx is None:
        tx = ET.SubElement(tc, qn("a", "txBody"))
        ET.SubElement(tx, qn("a", "bodyPr"))
        ET.SubElement(tx, qn("a", "lstStyle"))
    old_ps = tx.findall(qn("a", "p"))
    sample_ppr = None
    sample_rpr = None
    for op in old_ps:
        if sample_ppr is None and op.find(qn("a", "pPr")) is not None:
            sample_ppr = copy.deepcopy(op.find(qn("a", "pPr")))
        for r in op.findall(qn("a", "r")):
            if r.find(qn("a", "rPr")) is not None:
                sample_rpr = copy.deepcopy(r.find(qn("a", "rPr")))
                break
        if sample_rpr is not None:
            break
    for op in old_ps:
        tx.remove(op)
    p = ET.SubElement(tx, qn("a", "p"))
    if sample_ppr is not None:
        p.append(sample_ppr)
    r = ET.SubElement(p, qn("a", "r"))
    r.append(sample_rpr if sample_rpr is not None else ET.Element(qn("a", "rPr"), {"lang": "zh-CN", "dirty": "0"}))
    t = ET.SubElement(r, qn("a", "t"))
    t.text = text


def _build_single_slide_xml_for_insert(
    layout: Dict[str, Any],
    canvas_pt: List[float],
    slide_spec: Dict[str, Any],
    slide_path: str,
    parts: Dict[str, bytes],
    ct_root: ET.Element,
    theme_colors: Dict[str, str],
    spec_dir: Path,
    out_dir: Path,
) -> Tuple[bytes, bytes, str]:
    """Create XML + .rels bytes for a newly inserted slide inheriting an existing deck layout."""
    cw, ch = canvas_pt
    margin_x = round(cw * 0.045, 2)
    top_y = round(ch * 0.045, 2)
    content_bottom = round(ch * 0.90, 2)
    phs = layout.get("placeholders", [])
    title_ph = next((p for p in phs if p["type"] in ("ctrTitle", "title")), None)
    body_phs = [p for p in phs if p["type"] in ("body", "obj")]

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
    ET.SubElement(
        sld_rels,
        qn("rel", "Relationship"),
        {"Id": "rId1", "Type": REL_TYPE_LAYOUT, "Target": relative_rel_target(slide_path, layout["path"])},
    )

    slide_bg_hex = layout.get("bg_hex") or theme_colors.get("lt1", "FFFFFF")
    is_dark = hex_luminance(slide_bg_hex) < 0.35
    fg = "F8FAFC" if is_dark else theme_colors.get("dk1", "1B2A4A")
    cap_fg = "CBD5E1" if is_dark else theme_colors.get("dk2", "475569")
    accent = theme_colors.get("accent1", "1D4ED8")
    tbl_pal = resolve_table_palette(slide_bg_hex, theme_colors, accent, body_color_override=fg)
    lang = slide_spec.get("lang", "zh-CN")
    sid = 2

    title_box = title_ph["box_pt"] if (title_ph and title_ph.get("box_pt")) else [margin_x, top_y, cw - 2 * margin_x, 54.0]
    title_text = str(slide_spec.get("title") or "").strip()
    t_pt, _, _ = fit_font_size_for_paragraphs([title_text], title_box[2], title_box[3], 26.0, 20.0, 1.18, 0.0, 0.0)
    _add_text_shape(
        sp_tree, sid, "Title", title_box, [title_text], t_pt, bold=True, color_hex=fg, lang=lang,
        ph_type=title_ph["type"] if title_ph else None, ph_idx=title_ph["idx"] if title_ph else None,
    )
    sid += 1

    body_top = round(title_box[1] + title_box[3] + 12.0, 2)
    body_items = [str(b).strip() for b in (slide_spec.get("body") or []) if str(b).strip()]
    visuals = slide_spec.get("visuals") or []
    avail_w = round(cw - 2 * margin_x, 2)
    avail_h = max(80.0, round(content_bottom - body_top, 2))

    if body_items:
        bw = round((avail_w - 16.0) * 0.44, 2) if visuals else avail_w
        body_box = [margin_x, body_top, bw, avail_h]
        b_pt, _, _ = fit_font_size_for_paragraphs(body_items, bw, avail_h, 18.0, 14.0)
        bph = body_phs[0] if body_phs else None
        _add_text_shape(
            sp_tree, sid, "Body", body_box, body_items, b_pt, color_hex=fg, lang=lang, bullets=True,
            ph_type=bph["type"] if bph else None, ph_idx=bph["idx"] if bph else None,
        )
        sid += 1

    if visuals:
        vx = round(margin_x + (avail_w - 16.0) * 0.44 + 16.0, 2) if body_items else margin_x
        vw = round(cw - margin_x - vx, 2)
        vis = visuals[0]
        caption = str(vis.get("caption") or "").strip()
        if caption:
            est_cap_h = estimate_paragraphs_height_pt([caption], vw, 12.0, line_spacing=1.22, space_after_pt=2.0, bullet_indent_pt=0.0) + 4.0
            cap_h = round(max(26.0, min(max(30.0, avail_h * 0.36), est_cap_h)), 2)
        else:
            cap_h = 0.0
        cap_gap = 6.0 if caption else 0.0
        mbox = [vx, body_top, vw, max(40.0, avail_h - cap_h - cap_gap)]
        if vis.get("table"):
            _add_table_shape(
                sp_tree, sid, "Table 1", mbox, [[str(c) for c in r] for r in vis["table"]],
                14.0, tbl_pal["header_fill"], tbl_pal["header_text"], tbl_pal["body_text"],
                tbl_pal["even_fill"], tbl_pal["border_hex"], None, None, lang, odd_fill=tbl_pal["odd_fill"],
            )
            sid += 1
        elif vis.get("file"):
            ip = _resolve_path(spec_dir, vis["file"])
            if ip.exists():
                ib, ext, _, conv_err = prepare_raster_image_bytes(ip, out_dir / "raster_cache", dpi=300)
                if ib is not None and not conv_err:
                    dims = read_image_dimensions(ib)
                    fitted = fit_aspect_box(mbox, dims)
                    mnum = next_part_number(parts.keys(), r"^ppt/media/image(\d+)\.")
                    mp = f"ppt/media/image{mnum}.{ext}"
                    parts[mp] = ib
                    ensure_content_type_default(ct_root, ext, IMAGE_CONTENT_TYPES.get(ext, "application/octet-stream"))
                    rid = next_rel_id(sld_rels)
                    ET.SubElement(
                        sld_rels, qn("rel", "Relationship"),
                        {"Id": rid, "Type": REL_TYPE_IMAGE, "Target": relative_rel_target(slide_path, mp)},
                    )
                    _add_picture_shape(sp_tree, sid, "Figure 1", rid, fitted, descr=caption)
                    sid += 1
        if caption:
            c_pt, _, _ = fit_font_size_for_paragraphs([caption], vw, cap_h, 12.0, 10.0, line_spacing=1.20, space_after_pt=0.0, bullet_indent_pt=0.0)
            _add_text_shape(
                sp_tree, sid, "Caption 1", [vx, round(mbox[1] + mbox[3] + cap_gap, 2), vw, cap_h],
                [caption], c_pt, color_hex=cap_fg, lang=lang, align="ctr",
            )
            sid += 1

    clr = ET.SubElement(sld_root, qn("p", "clrMapOvr"))
    ET.SubElement(clr, qn("a", "masterClrMapping"))
    return (serialize_xml(sld_root), serialize_xml(sld_rels, default_ns=NS["rel"]), str(slide_spec.get("notes") or ""))


def edit_deck(
    source_pptx: str | Path,
    patch_path: str | Path,
    out_dir: str | Path,
    prev_evidence_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Apply surgical edits from patch.json onto source_pptx and emit blast-radius diff report."""
    source_pptx = Path(source_pptx).resolve()
    patch_path = Path(patch_path).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    patch_dir = patch_path.parent
    patch = json.loads(patch_path.read_text(encoding="utf-8"))

    before_info = inspect_pptx(source_pptx)
    parts: Dict[str, bytes] = {}
    with zipfile.ZipFile(source_pptx, "r") as zf:
        for name in zf.namelist():
            parts[name] = zf.read(name)

    register_xml_namespaces_from_bytes(parts["ppt/presentation.xml"])
    pres_root = ET.fromstring(parts["ppt/presentation.xml"])
    pres_rels_root = ET.fromstring(parts["ppt/_rels/presentation.xml.rels"])
    ct_root = ET.fromstring(parts["[Content_Types].xml"])
    set_content_type_override(ct_root, "ppt/presentation.xml", CT_PRESENTATION)

    # Current slide list mapped 1-based -> (slide_id, pres_rid, slide_path)
    sld_id_lst = ensure_sld_id_lst(pres_root)
    pres_rel_by_id = {
        rel.attrib["Id"]: resolve_rel_target("ppt/presentation.xml", rel.attrib["Target"])
        for rel in pres_rels_root.findall(qn("rel", "Relationship"))
        if rel.attrib.get("Type") == REL_TYPE_SLIDE
    }
    slide_order: List[Dict[str, str]] = []
    for sld_el in sld_id_lst.findall(qn("p", "sldId")):
        rid = sld_el.attrib.get(qn("r", "id"), "")
        sid = sld_el.attrib.get("id", "")
        spath = pres_rel_by_id.get(rid, "")
        if spath:
            slide_order.append({"slide_id": sid, "rid": rid, "path": spath})

    layout_by_path = {l["path"]: l for l in before_info["layouts"]}
    slide_info_by_path = {s["path"]: s for s in before_info["slides"]}
    theme_colors = before_info["themes"][0]["colors"] if before_info["themes"] else {}

    ops: List[Dict[str, Any]] = patch.get("operations") or []
    intended_paths: set[str] = set()
    intended_notes_paths: set[str] = set()
    op_logs: List[Dict[str, Any]] = []
    structural_changed = False

    # Cache parsed XML roots ONLY for slides explicitly touched by an operation!
    dirty_slide_roots: Dict[str, ET.Element] = {}
    dirty_slide_rels: Dict[str, ET.Element] = {}
    dirty_notes_bytes: Dict[str, bytes] = {}
    slide_visual_additions: Dict[str, List[Dict[str, Any]]] = {}
    slide_visual_replacements: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {}
    slide_source_additions: Dict[str, List[str]] = {}
    added_slide_meta: Dict[str, Dict[str, Any]] = {}
    pres_dirty = False
    ct_dirty = False

    def _get_slide_root(spath: str) -> ET.Element:
        if spath not in dirty_slide_roots:
            register_xml_namespaces_from_bytes(parts[spath])
            dirty_slide_roots[spath] = ET.fromstring(parts[spath])
        return dirty_slide_roots[spath]

    def _get_slide_rels(spath: str) -> ET.Element:
        if spath not in dirty_slide_rels:
            rp = rels_path_for(spath)
            if rp in parts:
                dirty_slide_rels[spath] = ET.fromstring(parts[rp])
            else:
                dirty_slide_rels[spath] = ET.Element(qn("rel", "Relationships"))
        return dirty_slide_rels[spath]

    def _resolve_target_indices(op: Dict[str, Any]) -> List[int]:
        if "slides" in op and isinstance(op["slides"], list):
            return [int(i) for i in op["slides"]]
        if "slide" in op and op["slide"] is not None:
            return [int(op["slide"])]
        return []

    for op_idx, op in enumerate(ops, start=1):
        action = str(op.get("op") or op.get("action") or "").strip().lower()
        reason = str(op.get("reason") or "").strip()
        log_entry: Dict[str, Any] = {
            "op_index": op_idx,
            "op": action,
            "reason": reason,
            "status": "ok",
            "details": [],
        }

        if action in ("update_title", "replace_body", "update_bullets", "update_shape"):
            targets = _resolve_target_indices(op)
            for t_idx in targets:
                if t_idx < 1 or t_idx > len(slide_order):
                    log_entry["status"] = "error"
                    log_entry["details"].append(f"slide {t_idx} out of range (1..{len(slide_order)})")
                    continue
                spath = slide_order[t_idx - 1]["path"]
                intended_paths.add(spath)
                sroot = _get_slide_root(spath)
                sp_tree = sroot.find(f".//{qn('p', 'cSld')}/{qn('p', 'spTree')}")
                if sp_tree is None:
                    continue
                if action == "update_title":
                    ph_types = ("title", "ctrTitle")
                    new_lines = [str(op.get("text") or op.get("title") or "")]
                    bullets = False
                elif action in ("replace_body", "update_bullets"):
                    ph_types = ("body", "obj", "subTitle")
                    raw_lines = op.get("paragraphs") or op.get("bullets") or op.get("body") or []
                    if isinstance(raw_lines, str):
                        raw_lines = [raw_lines]
                    new_lines = [str(x) for x in raw_lines]
                    bullets = op.get("bullet_style")
                else:
                    ph_types = ()
                    raw_lines = op.get("paragraphs") if "paragraphs" in op else [str(op.get("text", ""))]
                    if isinstance(raw_lines, str):
                        raw_lines = [raw_lines]
                    new_lines = [str(x) for x in raw_lines]
                    bullets = op.get("bullet_style")

                sp = _find_target_shape(
                    sp_tree,
                    ph_types=ph_types,
                    shape_id=op.get("shape_id"),
                    shape_name=op.get("shape_name"),
                    ph_idx=op.get("ph_idx"),
                )
                if sp is None:
                    log_entry["status"] = "warning"
                    log_entry["details"].append(f"slide {t_idx}: target shape not found")
                    continue
                # Find layout fallback box if placeholder inherits transform
                sinfo = slide_info_by_path.get(spath, {})
                lmeta = layout_by_path.get(sinfo.get("layout_path", ""), {})
                ph_el = sp.find(f"{qn('p', 'nvSpPr')}/{qn('p', 'nvPr')}/{qn('p', 'ph')}")
                fallback_box = None
                if ph_el is not None:
                    p_idx = ph_el.attrib.get("idx")
                    p_type = ph_el.attrib.get("type", "body")
                    for lph in lmeta.get("placeholders", []):
                        if (p_idx is not None and str(lph.get("idx")) == str(p_idx)) or lph.get("type") == p_type:
                            fallback_box = lph.get("box_pt")
                            break

                fit_info = _replace_txbody_paragraphs_preserving_style(
                    sp,
                    new_lines,
                    layout_box_fallback=fallback_box,
                    font_pt_override=op.get("font_pt"),
                    min_pt=float(op.get("min_pt", 13.0)),
                    fit_font=bool(op.get("fit_font", True)),
                    bullets=bullets,
                )
                log_entry["details"].append(
                    f"slide {t_idx} ({spath}): updated {len(new_lines)} paragraph(s), font={fit_info['chosen_font_pt']}pt, overflow={fit_info['overflow']}"
                )

        elif action == "replace_text":
            targets = _resolve_target_indices(op) or list(range(1, len(slide_order) + 1))
            find_s = str(op.get("find") or "")
            repl_s = str(op.get("replace") or "")
            use_rx = bool(op.get("regex", False))
            if not find_s:
                log_entry["status"] = "error"
                log_entry["details"].append("replace_text missing 'find'")
            else:
                for t_idx in targets:
                    if t_idx < 1 or t_idx > len(slide_order):
                        continue
                    spath = slide_order[t_idx - 1]["path"]
                    # Check first without marking dirty unless text actually matches!
                    raw_xml = parts[spath]
                    tmp_root = dirty_slide_roots[spath] if spath in dirty_slide_roots else ET.fromstring(raw_xml)
                    hits = _replace_text_in_slide_xml(tmp_root, find_s, repl_s, use_regex=use_rx)
                    if hits > 0:
                        register_xml_namespaces_from_bytes(raw_xml)
                        dirty_slide_roots[spath] = tmp_root
                        intended_paths.add(spath)
                        log_entry["details"].append(f"slide {t_idx} ({spath}): replaced {hits} match(es)")

        elif action in ("patch_table_cells", "replace_table"):
            targets = _resolve_target_indices(op)
            for t_idx in targets:
                if t_idx < 1 or t_idx > len(slide_order):
                    continue
                spath = slide_order[t_idx - 1]["path"]
                intended_paths.add(spath)
                sroot = _get_slide_root(spath)
                sp_tree = sroot.find(f".//{qn('p', 'cSld')}/{qn('p', 'spTree')}")
                if sp_tree is None:
                    continue
                ok, msg = _patch_table_in_slide(sp_tree, op)
                if not ok:
                    log_entry["status"] = "warning"
                log_entry["details"].append(f"slide {t_idx}: {msg}")

        elif action == "replace_image":
            targets = _resolve_target_indices(op)
            img_file = _resolve_path(patch_dir, str(op.get("file") or ""))
            if not img_file.exists():
                log_entry["status"] = "error"
                log_entry["details"].append(f"replacement image not found: {img_file}")
            else:
                img_bytes, ext, conv_note, conv_err = prepare_raster_image_bytes(
                    img_file, out_dir / "raster_cache", dpi=300
                )
                if conv_note:
                    log_entry["details"].append(conv_note)
                if img_bytes is None or conv_err:
                    log_entry["status"] = "error"
                    log_entry["details"].append(conv_err or f"unsupported image format: {img_file}")
                    op_logs.append(log_entry)
                    continue
                dims = read_image_dimensions(img_bytes)
                for t_idx in targets:
                    if t_idx < 1 or t_idx > len(slide_order):
                        continue
                    spath = slide_order[t_idx - 1]["path"]
                    intended_paths.add(spath)
                    sroot = _get_slide_root(spath)
                    srels = _get_slide_rels(spath)
                    sp_tree = sroot.find(f".//{qn('p', 'cSld')}/{qn('p', 'spTree')}")
                    if sp_tree is None:
                        continue
                    pics = sp_tree.findall(qn("p", "pic"))
                    pic_idx = int(op.get("image_index", 0))
                    target_pic = None
                    if op.get("shape_id"):
                        for pc in pics:
                            cnv = pc.find(f"{qn('p', 'nvPicPr')}/{qn('p', 'cNvPr')}")
                            if cnv is not None and cnv.attrib.get("id") == str(op["shape_id"]):
                                target_pic = pc
                                break
                    if target_pic is None and 0 <= pic_idx < len(pics):
                        target_pic = pics[pic_idx]
                    if target_pic is None:
                        log_entry["status"] = "warning"
                        log_entry["details"].append(f"slide {t_idx}: target picture not found")
                        continue
                    # Allocate fresh media part so other slides sharing old media are untouched
                    mnum = next_part_number(parts.keys(), r"^ppt/media/image(\d+)\.")
                    mp = f"ppt/media/image{mnum}.{ext}"
                    parts[mp] = img_bytes
                    ensure_content_type_default(ct_root, ext, IMAGE_CONTENT_TYPES.get(ext, "application/octet-stream"))
                    ct_dirty = True
                    rid = next_rel_id(srels)
                    ET.SubElement(
                        srels, qn("rel", "Relationship"),
                        {"Id": rid, "Type": REL_TYPE_IMAGE, "Target": relative_rel_target(spath, mp)},
                    )
                    blip = target_pic.find(f".//{qn('a', 'blip')}")
                    if blip is not None:
                        blip.attrib[qn("r", "embed")] = rid
                    # Preserve aspect ratio inside existing picture box
                    old_box = extract_xfrm_pt(target_pic)
                    if old_box and dims and bool(op.get("preserve_aspect", True)):
                        fitted = fit_aspect_box(old_box, dims)
                        xfrm = target_pic.find(f"{qn('p', 'spPr')}/{qn('a', 'xfrm')}")
                        if xfrm is not None:
                            off = xfrm.find(qn("a", "off"))
                            ext_el = xfrm.find(qn("a", "ext"))
                            if off is not None and ext_el is not None:
                                off.attrib["x"] = str(pt_to_emu(fitted[0]))
                                off.attrib["y"] = str(pt_to_emu(fitted[1]))
                                ext_el.attrib["cx"] = str(pt_to_emu(fitted[2]))
                                ext_el.attrib["cy"] = str(pt_to_emu(fitted[3]))
                    if op.get("caption"):
                        cap_text = str(op["caption"])
                        cnv = target_pic.find(f"{qn('p', 'nvPicPr')}/{qn('p', 'cNvPr')}")
                        if cnv is not None:
                            cnv.attrib["descr"] = cap_text
                        if bool(op.get("update_caption", True)):
                            cap_sp = _find_target_shape(sp_tree, shape_name=f"Caption {pic_idx + 1}")
                            if cap_sp is not None:
                                _replace_txbody_paragraphs_preserving_style(
                                    cap_sp, [cap_text], fit_font=True, min_pt=10.0, bullets=False
                                )
                    v_source = str(op.get("source") or "").strip()
                    vis_upd: Dict[str, Any] = {
                        "kind": "image",
                        "policy": str(op.get("policy") or "cite_original"),
                        "origin": str(img_file),
                        "media_part": mp,
                        "pixels": list(dims) if dims else None,
                        "sha256": sha256_bytes(img_bytes),
                    }
                    if op.get("caption"):
                        vis_upd["caption"] = str(op["caption"])
                    if v_source:
                        vis_upd["source"] = v_source
                        slide_source_additions.setdefault(spath, []).append(v_source)
                    slide_visual_replacements.setdefault(spath, []).append((pic_idx, vis_upd))
                    log_entry["details"].append(f"slide {t_idx}: swapped image -> {mp} ({dims})")

        elif action in ("insert_visual", "insert_image", "insert_table", "insert_chart"):
            if action == "insert_table" and not op.get("table") and op.get("rows"):
                op = dict(op, table=op["rows"])
            elif action == "insert_image" and not op.get("file") and op.get("image_path"):
                op = dict(op, file=op["image_path"])
            targets = _resolve_target_indices(op)
            for t_idx in targets:
                if t_idx < 1 or t_idx > len(slide_order):
                    continue
                spath = slide_order[t_idx - 1]["path"]
                intended_paths.add(spath)
                sroot = _get_slide_root(spath)
                srels = _get_slide_rels(spath)
                sp_tree = sroot.find(f".//{qn('p', 'cSld')}/{qn('p', 'spTree')}")
                if sp_tree is None:
                    continue
                box = op.get("box") or [before_info["canvas_pt"][0] * 0.50, 110.0, before_info["canvas_pt"][0] * 0.45, before_info["canvas_pt"][1] * 0.68]
                caption = str(op.get("caption") or "").strip()
                v_source = str(op.get("source") or "").strip()
                cap_pt_pref = float(op.get("caption_pt", 12.0))
                if caption:
                    if "caption_h" in op and op["caption_h"] is not None:
                        cap_h = float(op["caption_h"])
                    else:
                        est_cap_h = estimate_paragraphs_height_pt([caption], box[2], cap_pt_pref, line_spacing=1.22, space_after_pt=2.0, bullet_indent_pt=0.0) + 4.0
                        cap_h = round(max(24.0, min(max(30.0, box[3] * 0.36), est_cap_h)), 2)
                else:
                    cap_h = 0.0
                cap_gap = 6.0 if caption else 0.0
                mbox = [box[0], box[1], box[2], max(40.0, box[3] - cap_h - cap_gap)]
                slide_bg_hex = slide_info_by_path.get(spath, {}).get("bg_hex") or theme_colors.get("lt1", "FFFFFF")
                tbl_pal = resolve_table_palette(slide_bg_hex, theme_colors, theme_colors.get("accent1", "1D4ED8"))
                cap_color_hex = "CBD5E1" if hex_luminance(slide_bg_hex) < 0.35 else theme_colors.get("dk2", "475569")
                sid = _max_shape_id(sp_tree) + 1
                inserted_vis: Optional[Dict[str, Any]] = None
                if op.get("table"):
                    trows = [[str(c) for c in r] for r in op["table"]]
                    _add_table_shape(
                        sp_tree, sid, f"Inserted Table {sid}", mbox,
                        trows,
                        float(op.get("table_pt", 14.0)),
                        tbl_pal["header_fill"], tbl_pal["header_text"],
                        tbl_pal["body_text"], tbl_pal["even_fill"],
                        tbl_pal["border_hex"], None, None, op.get("lang", "zh-CN"),
                        odd_fill=tbl_pal["odd_fill"],
                    )
                    sid += 1
                    inserted_vis = {
                        "kind": "native_table",
                        "policy": str(op.get("policy") or "native_table"),
                        "rows": len(trows),
                        "cols": len(trows[0]) if trows else 0,
                        "caption": caption,
                        "source": v_source,
                        "box_pt": mbox,
                    }
                    log_entry["details"].append(f"slide {t_idx}: inserted native table at {mbox}")
                elif op.get("chart"):
                    c_png = out_dir / "charts" / f"patch{op_idx}_slide{t_idx}.png"
                    ok_c, msg_c = _render_data_chart_png(
                        op["chart"], c_png, [theme_colors.get("accent1", "1D4ED8"), theme_colors.get("accent2", "0F766E")]
                    )
                    if ok_c:
                        ib = c_png.read_bytes()
                        dims = read_image_dimensions(ib)
                        fitted = fit_aspect_box(mbox, dims)
                        mnum = next_part_number(parts.keys(), r"^ppt/media/image(\d+)\.")
                        mp = f"ppt/media/image{mnum}.png"
                        parts[mp] = ib
                        ensure_content_type_default(ct_root, "png", IMAGE_CONTENT_TYPES["png"])
                        ct_dirty = True
                        rid = next_rel_id(srels)
                        ET.SubElement(
                            srels, qn("rel", "Relationship"),
                            {"Id": rid, "Type": REL_TYPE_IMAGE, "Target": relative_rel_target(spath, mp)},
                        )
                        _add_picture_shape(sp_tree, sid, f"Inserted Chart {sid}", rid, fitted, descr=caption)
                        sid += 1
                        inserted_vis = {
                            "kind": "redraw_from_data",
                            "policy": str(op.get("policy") or "redraw_from_data"),
                            "media_part": mp,
                            "pixels": list(dims) if dims else None,
                            "sha256": sha256_bytes(ib),
                            "caption": caption,
                            "source": v_source,
                            "box_pt": fitted,
                        }
                        log_entry["details"].append(f"slide {t_idx}: inserted data chart -> {mp}")
                    else:
                        fallback_rows = _chart_spec_to_table(op["chart"])
                        _add_table_shape(
                            sp_tree, sid, f"Inserted Data Table Fallback {sid}", mbox,
                            fallback_rows,
                            float(op.get("table_pt", 14.0)),
                            tbl_pal["header_fill"], tbl_pal["header_text"],
                            tbl_pal["body_text"], tbl_pal["even_fill"],
                            tbl_pal["border_hex"], None, None, op.get("lang", "zh-CN"),
                            odd_fill=tbl_pal["odd_fill"],
                        )
                        sid += 1
                        inserted_vis = {
                            "kind": "native_table_fallback",
                            "policy": str(op.get("policy") or "redraw_from_data"),
                            "reason": msg_c,
                            "caption": caption,
                            "source": v_source,
                            "box_pt": mbox,
                        }
                        log_entry["status"] = "warning"
                        log_entry["details"].append(f"slide {t_idx}: chart render fell back to native table ({msg_c})")
                elif op.get("file"):
                    ip = _resolve_path(patch_dir, str(op["file"]))
                    if ip.exists():
                        ib, ext, conv_note, conv_err = prepare_raster_image_bytes(ip, out_dir / "raster_cache", dpi=300)
                        if conv_note:
                            log_entry["details"].append(f"slide {t_idx}: {conv_note}")
                        if ib is not None and not conv_err:
                            dims = read_image_dimensions(ib)
                            fitted = fit_aspect_box(mbox, dims)
                            mnum = next_part_number(parts.keys(), r"^ppt/media/image(\d+)\.")
                            mp = f"ppt/media/image{mnum}.{ext}"
                            parts[mp] = ib
                            ensure_content_type_default(ct_root, ext, IMAGE_CONTENT_TYPES.get(ext, "application/octet-stream"))
                            ct_dirty = True
                            rid = next_rel_id(srels)
                            ET.SubElement(
                                srels, qn("rel", "Relationship"),
                                {"Id": rid, "Type": REL_TYPE_IMAGE, "Target": relative_rel_target(spath, mp)},
                            )
                            _add_picture_shape(sp_tree, sid, f"Inserted Figure {sid}", rid, fitted, descr=caption)
                            sid += 1
                            inserted_vis = {
                                "kind": "image",
                                "policy": str(op.get("policy") or "cite_original"),
                                "origin": str(ip),
                                "media_part": mp,
                                "pixels": list(dims) if dims else None,
                                "sha256": sha256_bytes(ib),
                                "caption": caption,
                                "source": v_source,
                                "box_pt": fitted,
                            }
                            log_entry["details"].append(f"slide {t_idx}: inserted image -> {mp} ({dims})")
                        else:
                            log_entry["status"] = "error"
                            log_entry["details"].append(f"slide {t_idx}: {conv_err}")
                    else:
                        log_entry["status"] = "error"
                        log_entry["details"].append(f"slide {t_idx}: image file missing: {ip}")
                if inserted_vis is not None:
                    slide_visual_additions.setdefault(spath, []).append(inserted_vis)
                if v_source:
                    slide_source_additions.setdefault(spath, []).append(v_source)
                if caption:
                    c_pt, _, _ = fit_font_size_for_paragraphs([caption], box[2], cap_h, cap_pt_pref, 10.0, line_spacing=1.20, space_after_pt=0.0, bullet_indent_pt=0.0)
                    _add_text_shape(
                        sp_tree, sid, f"Inserted Caption {sid}",
                        [box[0], round(mbox[1] + mbox[3] + cap_gap, 2), box[2], cap_h],
                        [caption], c_pt,
                        color_hex=cap_color_hex, lang=op.get("lang", "zh-CN"), align="ctr",
                    )

        elif action == "update_notes":
            targets = _resolve_target_indices(op)
            mode = str(op.get("mode", "replace")).lower()
            new_text = str(op.get("notes") or op.get("text") or "")
            lang = str(op.get("lang", "zh-CN"))
            for t_idx in targets:
                if t_idx < 1 or t_idx > len(slide_order):
                    continue
                spath = slide_order[t_idx - 1]["path"]
                sinfo = slide_info_by_path.get(spath, {})
                npath = sinfo.get("notes_path", "")
                if mode == "append" and sinfo.get("notes"):
                    final_notes = sinfo["notes"] + "\n" + new_text
                else:
                    final_notes = new_text
                if npath and npath in parts:
                    dirty_notes_bytes[npath] = minimal_notes_slide_xml(final_notes, lang=lang)
                    intended_notes_paths.add(npath)
                    log_entry["details"].append(f"slide {t_idx}: updated existing notes {npath} (slide XML untouched)")
                else:
                    # Allocate new notesSlide and attach rels cleanly
                    nm_path = ensure_notes_master_in_parts(parts, pres_root, pres_rels_root, ct_root)
                    pres_dirty = True
                    ct_dirty = True
                    nnum = next_part_number(parts.keys(), r"^ppt/notesSlides/notesSlide(\d+)\.xml$")
                    npath = f"ppt/notesSlides/notesSlide{nnum}.xml"
                    dirty_notes_bytes[npath] = minimal_notes_slide_xml(final_notes, lang=lang)
                    intended_notes_paths.add(npath)
                    nrels = ET.Element(qn("rel", "Relationships"))
                    ET.SubElement(
                        nrels, qn("rel", "Relationship"),
                        {"Id": "rId1", "Type": REL_TYPE_NOTES_MASTER, "Target": relative_rel_target(npath, nm_path)},
                    )
                    ET.SubElement(
                        nrels, qn("rel", "Relationship"),
                        {"Id": "rId2", "Type": REL_TYPE_SLIDE, "Target": relative_rel_target(npath, spath)},
                    )
                    parts[rels_path_for(npath)] = serialize_xml(nrels, default_ns=NS["rel"])
                    set_content_type_override(ct_root, npath, CT_NOTES)
                    srels = _get_slide_rels(spath)
                    nrid = next_rel_id(srels)
                    ET.SubElement(
                        srels, qn("rel", "Relationship"),
                        {"Id": nrid, "Type": REL_TYPE_NOTES, "Target": relative_rel_target(spath, npath)},
                    )
                    log_entry["details"].append(f"slide {t_idx}: attached new notes {npath}")

        elif action in ("add_slide", "insert_slide"):
            spec_s = op.get("slide_spec") or op.get("spec") or {
                k: v for k, v in op.items() if k not in ("op", "action", "insert_at", "reason")
            }
            pos = int(op.get("insert_at", len(slide_order) + 1))
            pos = max(1, min(len(slide_order) + 1, pos))
            layout = _choose_layout(before_info["layouts"], spec_s, pos)
            snum = next_part_number(parts.keys(), r"^ppt/slides/slide(\d+)\.xml$")
            new_spath = f"ppt/slides/slide{snum}.xml"
            s_bytes, s_rels_bytes, n_txt = _build_single_slide_xml_for_insert(
                layout, before_info["canvas_pt"], spec_s, new_spath, parts, ct_root, theme_colors, patch_dir, out_dir
            )
            parts[new_spath] = s_bytes
            parts[rels_path_for(new_spath)] = s_rels_bytes
            set_content_type_override(ct_root, new_spath, CT_SLIDE)
            ct_dirty = True
            intended_paths.add(new_spath)

            if n_txt:
                nm_path = ensure_notes_master_in_parts(parts, pres_root, pres_rels_root, ct_root)
                nnum = next_part_number(parts.keys(), r"^ppt/notesSlides/notesSlide(\d+)\.xml$")
                npath = f"ppt/notesSlides/notesSlide{nnum}.xml"
                parts[npath] = minimal_notes_slide_xml(n_txt, lang=spec_s.get("lang", "zh-CN"))
                nrels = ET.Element(qn("rel", "Relationships"))
                ET.SubElement(nrels, qn("rel", "Relationship"), {"Id": "rId1", "Type": REL_TYPE_NOTES_MASTER, "Target": relative_rel_target(npath, nm_path)})
                ET.SubElement(nrels, qn("rel", "Relationship"), {"Id": "rId2", "Type": REL_TYPE_SLIDE, "Target": relative_rel_target(npath, new_spath)})
                parts[rels_path_for(npath)] = serialize_xml(nrels, default_ns=NS["rel"])
                set_content_type_override(ct_root, npath, CT_NOTES)
                srels_root = ET.fromstring(parts[rels_path_for(new_spath)])
                ET.SubElement(srels_root, qn("rel", "Relationship"), {"Id": next_rel_id(srels_root), "Type": REL_TYPE_NOTES, "Target": relative_rel_target(new_spath, npath)})
                parts[rels_path_for(new_spath)] = serialize_xml(srels_root, default_ns=NS["rel"])
                intended_notes_paths.add(npath)

            new_rid = next_rel_id(pres_rels_root)
            ET.SubElement(
                pres_rels_root, qn("rel", "Relationship"),
                {"Id": new_rid, "Type": REL_TYPE_SLIDE, "Target": relative_rel_target("ppt/presentation.xml", new_spath)},
            )
            max_sid = max((int(s["slide_id"]) for s in slide_order if s["slide_id"].isdigit()), default=256)
            slide_order.insert(pos - 1, {"slide_id": str(max_sid + 1), "rid": new_rid, "path": new_spath})
            added_slide_meta[new_spath] = {
                "role": spec_s.get("role", "content"),
                "claim": spec_s.get("claim", spec_s.get("title", "")),
                "seconds": spec_s.get("seconds", 0.0),
                "sources": list(spec_s.get("sources") or []),
                "visuals": [
                    {
                        "kind": "native_table" if v.get("table") else "image",
                        "policy": v.get("policy") or ("native_table" if v.get("table") else "cite_original"),
                        "caption": str(v.get("caption") or ""),
                        "source": str(v.get("source") or ""),
                    }
                    for v in (spec_s.get("visuals") or [])
                ],
                "uncertainty": str(spec_s.get("uncertainty") or ""),
            }
            pres_dirty = True
            structural_changed = True
            log_entry["details"].append(f"inserted {new_spath} at position {pos} using layout '{layout['name']}'")

        elif action in ("delete_slides", "delete_slide"):
            del_indices = sorted(set(_resolve_target_indices(op)), reverse=True)
            for d_idx in del_indices:
                if d_idx < 1 or d_idx > len(slide_order):
                    continue
                removed = slide_order.pop(d_idx - 1)
                rpath = removed["path"]
                parts.pop(rpath, None)
                parts.pop(rels_path_for(rpath), None)
                remove_content_type_override(ct_root, rpath)
                for rel in list(pres_rels_root.findall(qn("rel", "Relationship"))):
                    if rel.attrib.get("Id") == removed["rid"]:
                        pres_rels_root.remove(rel)
                npath = slide_info_by_path.get(rpath, {}).get("notes_path")
                if npath:
                    parts.pop(npath, None)
                    parts.pop(rels_path_for(npath), None)
                    remove_content_type_override(ct_root, npath)
                pres_dirty = True
                ct_dirty = True
                structural_changed = True
                log_entry["details"].append(f"deleted slide {d_idx} ({rpath})")

        elif action == "reorder_slides":
            new_order = [int(i) for i in (op.get("order") or [])]
            if sorted(new_order) != list(range(1, len(slide_order) + 1)):
                log_entry["status"] = "error"
                log_entry["details"].append(f"invalid reorder permutation {new_order} for {len(slide_order)} slides")
            else:
                slide_order = [slide_order[i - 1] for i in new_order]
                pres_dirty = True
                structural_changed = True
                log_entry["details"].append(f"reordered slides -> {new_order}")

        else:
            log_entry["status"] = "error"
            log_entry["details"].append(f"unknown operation: {action}")

        op_logs.append(log_entry)

    # Flush ONLY modified parts back into parts dict (untouched parts stay verbatim bytes!)
    for spath, sroot in dirty_slide_roots.items():
        if spath in parts:
            parts[spath] = serialize_xml(sroot)
    for spath, srels in dirty_slide_rels.items():
        if spath in parts:
            parts[rels_path_for(spath)] = serialize_xml(srels, default_ns=NS["rel"])
    for npath, nbytes in dirty_notes_bytes.items():
        parts[npath] = nbytes

    if pres_dirty:
        sld_id_lst = ensure_sld_id_lst(pres_root)
        for ch in list(sld_id_lst):
            sld_id_lst.remove(ch)
        valid_ids = set()
        for entry in slide_order:
            valid_ids.add(entry["slide_id"])
            ET.SubElement(sld_id_lst, qn("p", "sldId"), {"id": entry["slide_id"], qn("r", "id"): entry["rid"]})
        prune_stale_slide_refs(pres_root, valid_ids)
        parts["ppt/presentation.xml"] = serialize_xml(pres_root)
        parts["ppt/_rels/presentation.xml.rels"] = serialize_xml(pres_rels_root, default_ns=NS["rel"])
    if ct_dirty:
        parts["[Content_Types].xml"] = serialize_xml(ct_root, default_ns=NS["ct"])

    deck_out = out_dir / "deck.pptx"
    with zipfile.ZipFile(deck_out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            zf.writestr(name, data)

    after_info = inspect_pptx(deck_out)

    # Blast-radius verification (SHA-256 comparison of every master, layout, theme, slide, notes)
    mlt_preserved = (
        before_info["part_hashes"]["masters"] == after_info["part_hashes"]["masters"]
        and before_info["part_hashes"]["layouts"] == after_info["part_hashes"]["layouts"]
        and before_info["part_hashes"]["themes"] == after_info["part_hashes"]["themes"]
    )

    before_slides_by_path = {s["path"]: s for s in before_info["slides"]}
    after_slides_by_path = {s["path"]: s for s in after_info["slides"]}
    actually_modified_paths: List[str] = []
    unexpected_modified_paths: List[str] = []
    slide_diffs: List[Dict[str, Any]] = []

    for spath, s_after in after_slides_by_path.items():
        s_before = before_slides_by_path.get(spath)
        if s_before is None:
            actually_modified_paths.append(spath)
            slide_diffs.append({"slide_path": spath, "index_after": s_after["index"], "change": "added", "title_after": s_after["title"]})
            continue
        xml_changed = s_before["sha256"] != s_after["sha256"]
        notes_changed = s_before["notes_sha256"] != s_after["notes_sha256"]
        if xml_changed:
            actually_modified_paths.append(spath)
            if spath not in intended_paths:
                unexpected_modified_paths.append(spath)
        if xml_changed or notes_changed:
            def _extract_diff_lines(sl: Dict[str, Any]) -> List[str]:
                out_l: List[str] = []
                if sl.get("title"):
                    out_l.append(f"[Title] {sl['title']}")
                out_l.extend(sl.get("body_paragraphs") or [])
                for t_i, tbl in enumerate(sl.get("tables") or [], start=1):
                    for r_i, row in enumerate(tbl.get("data") or []):
                        out_l.append(f"[Table {t_i} Row {r_i}] " + " | ".join(str(c) for c in row))
                return out_l

            b_lines = _extract_diff_lines(s_before)
            a_lines = _extract_diff_lines(s_after)
            text_diff = list(difflib.unified_diff(b_lines, a_lines, fromfile="before", tofile="after", lineterm=""))
            notes_diff = list(
                difflib.unified_diff(
                    s_before["notes"].splitlines(), s_after["notes"].splitlines(),
                    fromfile="notes_before", tofile="notes_after", lineterm="",
                )
            )
            slide_diffs.append(
                {
                    "slide_path": spath,
                    "index_before": s_before["index"],
                    "index_after": s_after["index"],
                    "xml_changed": xml_changed,
                    "notes_changed": notes_changed,
                    "sha256_before": s_before["sha256"],
                    "sha256_after": s_after["sha256"],
                    "text_diff": text_diff,
                    "notes_diff": notes_diff,
                }
            )

    # Terminology / symbol lock verification (check visible slide text separately from notes, plus per-slide count drops)
    locked_terms = patch.get("locked_terms") or []
    locked_symbols = patch.get("locked_symbols") or []
    term_violations: List[Dict[str, Any]] = []

    def _slide_visible_text(s: Dict[str, Any]) -> str:
        tbl_txt = " ".join(" ".join(" ".join(r) for r in t.get("data", [])) for t in s.get("tables", []))
        return "\n".join([s.get("title", "")] + list(s.get("body_paragraphs", [])) + [tbl_txt])

    before_visible = "\n".join(_slide_visible_text(s) for s in before_info["slides"])
    after_visible = "\n".join(_slide_visible_text(s) for s in after_info["slides"])
    for token in list(locked_terms) + list(locked_symbols):
        if not token:
            continue
        if (token in before_visible) and (token not in after_visible):
            term_violations.append(
                {
                    "token": token,
                    "scope": "deck_visible_text",
                    "detail": f"Locked term/symbol '{token}' present in slide text before edit is missing from slide text after edit.",
                }
            )
        else:
            # Also catch replace_text explicitly overwriting a locked token on any slide
            for op in ops:
                if str(op.get("op") or op.get("action") or "").lower() == "replace_text":
                    f_str = str(op.get("find") or "")
                    r_str = str(op.get("replace") or "")
                    if f_str and f_str != r_str and (
                        (token in f_str and token not in r_str)
                        or (f_str in token and token not in r_str)
                    ):
                        term_violations.append(
                            {
                                "token": token,
                                "scope": "replace_text",
                                "detail": f"replace_text ('{f_str}' -> '{r_str}') mutated locked term/symbol '{token}'.",
                            }
                        )
                        break

    diff_report = {
        "mode": "edit",
        "source_pptx": str(source_pptx),
        "source_sha256": before_info["sha256"],
        "output_pptx": str(deck_out),
        "output_sha256": after_info["sha256"],
        "patch_file": str(patch_path),
        "patch_sha256": sha256_file(patch_path),
        "summary": patch.get("summary", ""),
        "slide_count_before": len(before_info["slides"]),
        "slide_count_after": len(after_info["slides"]),
        "structural_changed": structural_changed,
        "masters_layouts_themes_preserved": mlt_preserved,
        "untouched_slides_preserved": len(unexpected_modified_paths) == 0,
        "intended_slide_paths": sorted(intended_paths),
        "actually_modified_slide_paths": sorted(actually_modified_paths),
        "unexpected_modified_slide_paths": unexpected_modified_paths,
        "intended_notes_paths": sorted(intended_notes_paths),
        "terminology_violations": term_violations,
        "operations": op_logs,
        "slide_diffs": slide_diffs,
    }
    (out_dir / "diff_from_prev.json").write_text(json.dumps(diff_report, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copy2(patch_path, out_dir / "edit_patch.json")

    # Emit updated speaker_notes.md
    speaker_lines = [f"# Speaker Notes (Post-Edit Revision)", f"- Source: {source_pptx.name}", f"- Slides: {len(after_info['slides'])}", ""]
    for s in after_info["slides"]:
        speaker_lines.append(f"## Slide {s['index']}: {s['title']}")
        speaker_lines.append(s["notes"] or "(no speaker notes)")
        speaker_lines.append("")
    (out_dir / "speaker_notes.md").write_text("\n".join(speaker_lines), encoding="utf-8")

    # Update / merge evidence_map.json
    prev_ev: Dict[str, Any] = {}
    if prev_evidence_path and Path(prev_evidence_path).exists():
        prev_ev = json.loads(Path(prev_evidence_path).read_text(encoding="utf-8"))
    elif (source_pptx.parent / "evidence_map.json").exists():
        prev_ev = json.loads((source_pptx.parent / "evidence_map.json").read_text(encoding="utf-8"))

    prev_slides_by_path = {s.get("slide_path"): s for s in prev_ev.get("slides", []) if s.get("slide_path")}
    patch_meta_by_slide = {int(k): v for k, v in (patch.get("slide_evidence_updates") or {}).items()}

    merged_slides: List[Dict[str, Any]] = []
    for s in after_info["slides"]:
        spath = s["path"]
        old_rec = copy.deepcopy(prev_slides_by_path.get(spath, added_slide_meta.get(spath, {})))
        upd = patch_meta_by_slide.get(s["index"], {})

        # Merge visuals from previous evidence + replace_image + insert_visual unless explicitly replaced by slide_evidence_updates
        if "visuals" in upd:
            merged_visuals = upd["visuals"]
        else:
            merged_visuals = copy.deepcopy(old_rec.get("visuals", []))
            for pic_idx, v_upd in slide_visual_replacements.get(spath, []):
                if 0 <= pic_idx < len(merged_visuals):
                    base_v = dict(merged_visuals[pic_idx])
                    base_v.update({k: v for k, v in v_upd.items() if v not in (None, "")})
                    merged_visuals[pic_idx] = base_v
                else:
                    merged_visuals.append(v_upd)
            merged_visuals.extend(slide_visual_additions.get(spath, []))

        merged_sources = list(upd["sources"]) if "sources" in upd else list(old_rec.get("sources", []))
        for extra_src in slide_source_additions.get(spath, []):
            if extra_src and extra_src not in merged_sources:
                merged_sources.append(extra_src)

        rec = {
            "index": s["index"],
            "slide_path": spath,
            "slide_sha256": s["sha256"],
            "role": upd.get("role", old_rec.get("role", "content")),
            "layout_path": s["layout_path"],
            "layout_name": s["layout_name"],
            "title": s["title"],
            "claim": upd.get("claim", old_rec.get("claim", s["title"])),
            "body": s["body_paragraphs"],
            "seconds": upd.get("seconds", old_rec.get("seconds", 0.0)),
            "from_slides": upd.get("from", old_rec.get("from_slides", [before_slides_by_path[spath]["index"]] if spath in before_slides_by_path else [])),
            "sources": merged_sources,
            "visuals": merged_visuals,
            "uncertainty": upd.get("uncertainty", old_rec.get("uncertainty", "")),
            "changes": upd.get("changes", patch.get("summary", old_rec.get("changes", ""))),
            "modified_in_this_rev": spath in actually_modified_paths or (s["notes_path"] in intended_notes_paths),
            "flags": old_rec.get("flags", []) if spath not in actually_modified_paths else [],
        }
        merged_slides.append(rec)

    evidence = {
        "case_id": patch.get("case_id") or prev_ev.get("case_id", ""),
        "mode": "edit",
        "deck_path": str(deck_out),
        "deck_sha256": after_info["sha256"],
        "parent_deck_path": str(source_pptx),
        "parent_deck_sha256": before_info["sha256"],
        "canvas_pt": after_info["canvas_pt"],
        "aspect_ratio": after_info["aspect_ratio"],
        "audience": patch.get("audience") or prev_ev.get("audience", ""),
        "language": patch.get("language") or prev_ev.get("language", ""),
        "slide_count": len(after_info["slides"]),
        "fonts_referenced": after_info["fonts_referenced"],
        "blast_radius": {
            "masters_layouts_themes_preserved": mlt_preserved,
            "untouched_slides_preserved": len(unexpected_modified_paths) == 0,
            "modified_slides": [s["index"] for s in after_info["slides"] if s["path"] in actually_modified_paths],
            "terminology_violations": term_violations,
        },
        "global_flags": (
            [{"severity": "error", "code": "terminology_violation", "detail": v["detail"]} for v in term_violations]
            + ([{"severity": "error", "code": "master_mutated", "detail": "Master/layout/theme hash changed during edit."}] if not mlt_preserved else [])
            + ([{"severity": "error", "code": "unexpected_slide_mutated", "detail": f"Untouched slides mutated: {unexpected_modified_paths}"}] if unexpected_modified_paths else [])
        ),
        "slides": merged_slides,
    }
    (out_dir / "evidence_map.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    replay = {
        "mode": "edit",
        "source_pptx": str(source_pptx),
        "source_sha256": before_info["sha256"],
        "patch_file": str(patch_path),
        "patch_sha256": sha256_file(patch_path),
        "deck_sha256": after_info["sha256"],
    }
    (out_dir / "replay_manifest.json").write_text(json.dumps(replay, ensure_ascii=False, indent=2), encoding="utf-8")
    return diff_report
