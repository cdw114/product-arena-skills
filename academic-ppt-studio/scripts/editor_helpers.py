"""OOXML shape, table, image, and 300-DPI matplotlib chart helpers for academic-ppt-studio."""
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

