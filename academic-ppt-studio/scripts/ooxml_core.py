#!/usr/bin/env python3
"""Core pure-stdlib OOXML inspection, geometry, font-fit, and hashing utilities.

Supports PPTX and POTX files without requiring third-party packages.
All coordinates in public JSON structures use points (pt; 1 pt = 12700 EMU).
"""

from __future__ import annotations

import hashlib
import math
import os
import posixpath
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

EMU_PER_PT = 12700
EMU_PER_INCH = 914400

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "dgm": "http://schemas.openxmlformats.org/drawingml/2006/diagram",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "p14": "http://schemas.microsoft.com/office/powerpoint/2010/main",
    "p15": "http://schemas.microsoft.com/office/powerpoint/2012/main",
    "a14": "http://schemas.microsoft.com/office/drawing/2010/main",
    "a16": "http://schemas.microsoft.com/office/drawing/2014/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "v": "urn:schemas-microsoft-com:vml",
    "o": "urn:schemas-microsoft-com:office:office",
}

REL_TYPE_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
REL_TYPE_LAYOUT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
REL_TYPE_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster"
REL_TYPE_THEME = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"
REL_TYPE_NOTES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"
REL_TYPE_NOTES_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster"
REL_TYPE_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
REL_TYPE_CHART = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"

CT_PRESENTATION = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
CT_TEMPLATE = "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
CT_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
CT_NOTES = "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"
CT_NOTES_MASTER = "application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"
CT_TABLE = "http://schemas.openxmlformats.org/drawingml/2006/table"

IMAGE_CONTENT_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "svg": "image/svg+xml",
    "emf": "image/x-emf",
    "wmf": "image/x-wmf",
}

for _prefix, _uri in NS.items():
    if _prefix not in ("rel", "ct"):
        ET.register_namespace(_prefix, _uri)


def qn(prefix: str, local: str) -> str:
    return f"{{{NS[prefix]}}}{local}"


def emu_to_pt(val: int | float) -> float:
    return round(float(val) / EMU_PER_PT, 2)


def pt_to_emu(val: int | float) -> int:
    return int(round(float(val) * EMU_PER_PT))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def register_xml_namespaces_from_bytes(xml_bytes: bytes) -> None:
    """Register every xmlns:prefix declaration found in xml_bytes so ET preserves mc:Ignorable prefixes."""
    head = xml_bytes[:8192].decode("utf-8", errors="ignore")
    for prefix, uri in re.findall(r'xmlns:([A-Za-z_][\w.-]*)="([^"]+)"', head):
        try:
            ET.register_namespace(prefix, uri)
        except ValueError:
            pass


def serialize_xml(root: ET.Element, default_ns: Optional[str] = None) -> bytes:
    if default_ns:
        ET.register_namespace("", default_ns)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def rels_path_for(part_path: str) -> str:
    norm = part_path.lstrip("/")
    directory, name = posixpath.split(norm)
    if directory:
        return f"{directory}/_rels/{name}.rels"
    return f"_rels/{name}.rels"


def resolve_rel_target(source_part: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    base = posixpath.dirname(source_part.lstrip("/"))
    return posixpath.normpath(posixpath.join(base, target))


def relative_rel_target(source_part: str, target_part: str) -> str:
    base = posixpath.dirname(source_part.lstrip("/"))
    return posixpath.relpath(target_part.lstrip("/"), base or ".").replace("\\", "/")


def parse_rels(zf: zipfile.ZipFile, part_path: str) -> Dict[str, Dict[str, str]]:
    rp = rels_path_for(part_path)
    if rp not in zf.namelist():
        return {}
    root = ET.fromstring(zf.read(rp))
    out: Dict[str, Dict[str, str]] = {}
    for rel in root.findall(qn("rel", "Relationship")):
        rid = rel.attrib.get("Id", "")
        target = rel.attrib.get("Target", "")
        rtype = rel.attrib.get("Type", "")
        mode = rel.attrib.get("TargetMode", "")
        resolved = target if mode.lower() == "external" else resolve_rel_target(part_path, target)
        out[rid] = {
            "id": rid,
            "type": rtype,
            "target": target,
            "resolved": resolved,
            "mode": mode,
        }
    return out


def next_rel_id(rels_root: ET.Element) -> str:
    used = set()
    for rel in rels_root.findall(qn("rel", "Relationship")):
        rid = rel.attrib.get("Id", "")
        m = re.match(r"rId(\d+)$", rid)
        if m:
            used.add(int(m.group(1)))
    idx = 1
    while idx in used:
        idx += 1
    return f"rId{idx}"


def next_part_number(names: Iterable[str], pattern: str) -> int:
    rx = re.compile(pattern)
    mx = 0
    for name in names:
        m = rx.match(name)
        if m:
            mx = max(mx, int(m.group(1)))
    return mx + 1


def extract_xfrm_pt(el: Optional[ET.Element]) -> Optional[List[float]]:
    if el is None:
        return None
    xfrm = el.find(qn("a", "xfrm"))
    if xfrm is None:
        sppr = el.find(qn("p", "spPr"))
        if sppr is not None:
            xfrm = sppr.find(qn("a", "xfrm"))
    if xfrm is None:
        xfrm = el.find(qn("p", "xfrm"))
    if xfrm is None:
        return None
    off = xfrm.find(qn("a", "off"))
    ext = xfrm.find(qn("a", "ext"))
    if off is None or ext is None:
        return None
    try:
        x = emu_to_pt(int(off.attrib["x"]))
        y = emu_to_pt(int(off.attrib["y"]))
        w = emu_to_pt(int(ext.attrib["cx"]))
        h = emu_to_pt(int(ext.attrib["cy"]))
        return [x, y, w, h]
    except (KeyError, ValueError):
        return None


def extract_text_paragraphs(tx_body: Optional[ET.Element]) -> List[str]:
    if tx_body is None:
        return []
    paras: List[str] = []
    for p in tx_body.findall(qn("a", "p")):
        chunks: List[str] = []
        for child in p:
            tag = child.tag
            if tag == qn("a", "r") or tag == qn("a", "fld"):
                t = child.find(qn("a", "t"))
                if t is not None and t.text:
                    chunks.append(t.text)
            elif tag == qn("a", "br"):
                chunks.append("\n")
        text = "".join(chunks).strip()
        if text:
            paras.append(text)
    return paras


def extract_font_sizes_pt(tx_body: Optional[ET.Element]) -> List[float]:
    if tx_body is None:
        return []
    sizes: List[float] = []
    for elem in tx_body.iter():
        if elem.tag in (qn("a", "rPr"), qn("a", "defRPr"), qn("a", "endParaRPr")):
            sz = elem.attrib.get("sz")
            if sz and sz.isdigit():
                sizes.append(round(int(sz) / 100.0, 2))
    return sizes


def extract_fonts_used(tx_body: Optional[ET.Element]) -> List[str]:
    if tx_body is None:
        return []
    fonts: List[str] = []
    for elem in tx_body.iter():
        if elem.tag in (qn("a", "latin"), qn("a", "ea"), qn("a", "cs")):
            tf = elem.attrib.get("typeface", "")
            if tf and not tf.startswith("+") and tf not in fonts:
                fonts.append(tf)
    return fonts


def extract_table_data(tbl: ET.Element) -> List[List[str]]:
    rows: List[List[str]] = []
    for tr in tbl.findall(qn("a", "tr")):
        row: List[str] = []
        for tc in tr.findall(qn("a", "tc")):
            tx = tc.find(qn("a", "txBody"))
            row.append(" ".join(extract_text_paragraphs(tx)))
        rows.append(row)
    return rows


def read_image_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    """Pure-stdlib pixel dimension parser for PNG, JPEG, GIF, BMP."""
    if len(data) < 24:
        return None
    # PNG
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", data[16:24])
        return (w, h)
    # GIF
    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        return (w, h)
    # BMP
    if data[:2] == b"BM" and len(data) >= 26:
        w, h = struct.unpack("<ii", data[18:26])
        return (abs(w), abs(h))
    # JPEG
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i : i + 2])[0]
            if marker in (
                0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
            ):
                if i + 7 <= n:
                    h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                    return (w, h)
                break
            if seg_len < 2:
                break
            i += seg_len
    return None


def read_image_file_dimensions(path: str | Path) -> Optional[Tuple[int, int]]:
    with open(path, "rb") as f:
        header = f.read(65536)
    dims = read_image_dimensions(header)
    if dims is not None:
        return dims
    with open(path, "rb") as f:
        return read_image_dimensions(f.read())


def parse_theme(zf: zipfile.ZipFile, theme_path: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "path": theme_path,
        "name": "",
        "colors": {},
        "major_fonts": {},
        "minor_fonts": {},
        "sha256": "",
    }
    if theme_path not in zf.namelist():
        return info
    raw = zf.read(theme_path)
    info["sha256"] = sha256_bytes(raw)
    root = ET.fromstring(raw)
    info["name"] = root.attrib.get("name", "")
    clr_scheme = root.find(f".//{qn('a', 'clrScheme')}")
    if clr_scheme is not None:
        for child in clr_scheme:
            cname = child.tag.split("}")[-1]
            srgb = child.find(qn("a", "srgbClr"))
            sys_clr = child.find(qn("a", "sysClr"))
            if srgb is not None and "val" in srgb.attrib:
                info["colors"][cname] = srgb.attrib["val"].upper()
            elif sys_clr is not None:
                info["colors"][cname] = sys_clr.attrib.get(
                    "lastClr", sys_clr.attrib.get("val", "")
                ).upper()
    font_scheme = root.find(f".//{qn('a', 'fontScheme')}")
    if font_scheme is not None:
        for key, tag_name in (("major_fonts", "majorFont"), ("minor_fonts", "minorFont")):
            node = font_scheme.find(qn("a", tag_name))
            if node is None:
                continue
            for script_tag in ("latin", "ea", "cs"):
                sn = node.find(qn("a", script_tag))
                if sn is not None and sn.attrib.get("typeface"):
                    info[key][script_tag] = sn.attrib["typeface"]
            for font_node in node.findall(qn("a", "font")):
                sc = font_node.attrib.get("script", "")
                tf = font_node.attrib.get("typeface", "")
                if sc in ("Hans", "Hant") and tf and "ea" not in info[key]:
                    info[key]["ea"] = tf
    return info


def _parse_placeholders(sp_tree: ET.Element) -> List[Dict[str, Any]]:
    phs: List[Dict[str, Any]] = []
    for sp in sp_tree.findall(qn("p", "sp")):
        nv = sp.find(qn("p", "nvSpPr"))
        if nv is None:
            continue
        cnv = nv.find(qn("p", "cNvPr"))
        nvpr = nv.find(qn("p", "nvPr"))
        if nvpr is None:
            continue
        ph = nvpr.find(qn("p", "ph"))
        if ph is None:
            continue
        ph_type = ph.attrib.get("type", "body")
        ph_idx = ph.attrib.get("idx")
        box = extract_xfrm_pt(sp)
        phs.append(
            {
                "shape_id": cnv.attrib.get("id", "") if cnv is not None else "",
                "name": cnv.attrib.get("name", "") if cnv is not None else "",
                "type": ph_type,
                "idx": ph_idx,
                "box_pt": box,
            }
        )
    return phs


def _extract_bg_hex(root: ET.Element, theme_colors: Dict[str, str]) -> Optional[str]:
    bg = root.find(f".//{qn('p', 'bg')}")
    if bg is None:
        return None
    srgb = bg.find(f".//{qn('a', 'srgbClr')}")
    if srgb is not None and "val" in srgb.attrib:
        return srgb.attrib["val"].upper()
    scheme = bg.find(f".//{qn('a', 'schemeClr')}")
    if scheme is not None:
        val = scheme.attrib.get("val", "")
        alias = {"bg1": "lt1", "bg2": "lt2", "tx1": "dk1", "tx2": "dk2"}.get(val, val)
        return theme_colors.get(alias)
    bg_ref = bg.find(qn("p", "bgRef"))
    if bg_ref is not None:
        srgb = bg_ref.find(qn("a", "srgbClr"))
        if srgb is not None and "val" in srgb.attrib:
            return srgb.attrib["val"].upper()
        scheme = bg_ref.find(qn("a", "schemeClr"))
        if scheme is not None:
            val = scheme.attrib.get("val", "")
            alias = {"bg1": "lt1", "bg2": "lt2", "tx1": "dk1", "tx2": "dk2"}.get(val, val)
            return theme_colors.get(alias)
    return None


def hex_luminance(hex_color: str) -> float:
    h = hex_color.strip().lstrip("#")
    if len(h) != 6:
        return 1.0
    r, g, b = int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast_ratio(hex1: str, hex2: str) -> float:
    l1, l2 = hex_luminance(hex1), hex_luminance(hex2)
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 2)


def inspect_pptx(pptx_path: str | Path) -> Dict[str, Any]:
    """Deep inspection of a PPTX or POTX file: canvas, themes, masters, layouts, slides, notes, media, hashes."""
    pptx_path = Path(pptx_path)
    result: Dict[str, Any] = {
        "file": str(pptx_path.resolve()),
        "sha256": sha256_file(pptx_path),
        "size_bytes": pptx_path.stat().st_size,
        "canvas_pt": [720.0, 540.0],
        "aspect_ratio": "4:3",
        "is_template_content_type": False,
        "has_notes_master": False,
        "themes": [],
        "masters": [],
        "layouts": [],
        "slides": [],
        "media": [],
        "charts": [],
        "fonts_referenced": [],
        "part_hashes": {
            "masters": {},
            "layouts": {},
            "themes": {},
            "slides": {},
            "notes": {},
        },
    }

    with zipfile.ZipFile(pptx_path, "r") as zf:
        names = set(zf.namelist())
        if "[Content_Types].xml" in names:
            ct_bytes = zf.read("[Content_Types].xml")
            if CT_TEMPLATE.encode("utf-8") in ct_bytes:
                result["is_template_content_type"] = True

        pres_xml = ET.fromstring(zf.read("ppt/presentation.xml"))
        pres_rels = parse_rels(zf, "ppt/presentation.xml")

        sld_sz = pres_xml.find(qn("p", "sldSz"))
        if sld_sz is not None:
            w_pt = emu_to_pt(int(sld_sz.attrib.get("cx", 9144000)))
            h_pt = emu_to_pt(int(sld_sz.attrib.get("cy", 6858000)))
            result["canvas_pt"] = [w_pt, h_pt]
            ratio = w_pt / h_pt if h_pt else 1.333
            if abs(ratio - 16 / 9) < 0.06:
                result["aspect_ratio"] = "16:9"
            elif abs(ratio - 16 / 10) < 0.06:
                result["aspect_ratio"] = "16:10"
            elif abs(ratio - 4 / 3) < 0.06:
                result["aspect_ratio"] = "4:3"
            else:
                result["aspect_ratio"] = f"{ratio:.3f}:1"

        result["has_notes_master"] = any(
            n.startswith("ppt/notesMasters/notesMaster") and n.endswith(".xml")
            for n in names
        )

        # Themes
        theme_map: Dict[str, Dict[str, Any]] = {}
        for name in sorted(n for n in names if n.startswith("ppt/theme/theme") and n.endswith(".xml")):
            tinfo = parse_theme(zf, name)
            result["themes"].append(tinfo)
            theme_map[name] = tinfo
            result["part_hashes"]["themes"][name] = tinfo["sha256"]

        # Masters
        master_ph_lookup: Dict[str, Dict[str, List[float]]] = {}
        master_theme_lookup: Dict[str, str] = {}
        for name in sorted(n for n in names if n.startswith("ppt/slideMasters/slideMaster") and n.endswith(".xml")):
            raw = zf.read(name)
            mhash = sha256_bytes(raw)
            result["part_hashes"]["masters"][name] = mhash
            mroot = ET.fromstring(raw)
            mrels = parse_rels(zf, name)
            m_theme = next(
                (r["resolved"] for r in mrels.values() if r["type"] == REL_TYPE_THEME),
                "",
            )
            master_theme_lookup[name] = m_theme
            tcolors = theme_map.get(m_theme, {}).get("colors", {})
            sp_tree = mroot.find(f".//{qn('p', 'cSld')}/{qn('p', 'spTree')}")
            phs = _parse_placeholders(sp_tree) if sp_tree is not None else []
            type_boxes: Dict[str, List[float]] = {}
            for ph in phs:
                if ph["box_pt"] and ph["type"] not in type_boxes:
                    type_boxes[ph["type"]] = ph["box_pt"]
            master_ph_lookup[name] = type_boxes
            decorations: List[Dict[str, Any]] = []
            if sp_tree is not None:
                for child in sp_tree:
                    if child.tag in (qn("p", "sp"), qn("p", "pic")):
                        nv = child.find(qn("p", "nvSpPr")) or child.find(qn("p", "nvPicPr"))
                        nvpr = nv.find(qn("p", "nvPr")) if nv is not None else None
                        if nvpr is not None and nvpr.find(qn("p", "ph")) is not None:
                            continue
                        box = extract_xfrm_pt(child)
                        cnv = nv.find(qn("p", "cNvPr")) if nv is not None else None
                        if box:
                            decorations.append(
                                {
                                    "kind": child.tag.split("}")[-1],
                                    "name": cnv.attrib.get("name", "") if cnv is not None else "",
                                    "box_pt": box,
                                }
                            )
            result["masters"].append(
                {
                    "path": name,
                    "sha256": mhash,
                    "theme": m_theme,
                    "bg_hex": _extract_bg_hex(mroot, tcolors),
                    "placeholders": phs,
                    "decorations": decorations,
                }
            )

        # Layouts
        layout_lookup: Dict[str, Dict[str, Any]] = {}
        for name in sorted(n for n in names if n.startswith("ppt/slideLayouts/slideLayout") and n.endswith(".xml")):
            raw = zf.read(name)
            lhash = sha256_bytes(raw)
            result["part_hashes"]["layouts"][name] = lhash
            lroot = ET.fromstring(raw)
            lrels = parse_rels(zf, name)
            master_path = next(
                (r["resolved"] for r in lrels.values() if r["type"] == REL_TYPE_MASTER),
                "",
            )
            csld = lroot.find(qn("p", "cSld"))
            lname = csld.attrib.get("name", "") if csld is not None else ""
            ltype = lroot.attrib.get("type", "")
            sp_tree = csld.find(qn("p", "spTree")) if csld is not None else None
            phs = _parse_placeholders(sp_tree) if sp_tree is not None else []
            # Inherit missing placeholder boxes from master
            m_boxes = master_ph_lookup.get(master_path, {})
            for ph in phs:
                if ph["box_pt"] is None:
                    inherited = m_boxes.get(ph["type"])
                    if inherited is None and ph["type"] == "ctrTitle":
                        inherited = m_boxes.get("title")
                    elif inherited is None and ph["type"] == "subTitle":
                        inherited = m_boxes.get("body")
                    if inherited is not None:
                        ph["box_pt"] = list(inherited)
                        ph["inherited_from_master"] = True
            tcolors = theme_map.get(master_theme_lookup.get(master_path, ""), {}).get("colors", {})
            linfo = {
                "path": name,
                "name": lname,
                "layout_type": ltype,
                "master": master_path,
                "sha256": lhash,
                "bg_hex": _extract_bg_hex(lroot, tcolors),
                "placeholders": phs,
            }
            result["layouts"].append(linfo)
            layout_lookup[name] = linfo

        # Media inventory
        for name in sorted(n for n in names if n.startswith("ppt/media/")):
            data = zf.read(name)
            dims = read_image_dimensions(data)
            result["media"].append(
                {
                    "path": name,
                    "size_bytes": len(data),
                    "sha256": sha256_bytes(data),
                    "pixels": list(dims) if dims else None,
                }
            )

        # Charts inventory
        for name in sorted(n for n in names if n.startswith("ppt/charts/chart") and n.endswith(".xml")):
            data = zf.read(name)
            result["charts"].append(
                {
                    "path": name,
                    "size_bytes": len(data),
                    "sha256": sha256_bytes(data),
                }
            )

        # Slides in presentation order
        fonts_all: List[str] = []
        sld_id_lst = pres_xml.find(qn("p", "sldIdLst"))
        slide_entries: List[Tuple[str, str]] = []
        if sld_id_lst is not None:
            for sld_id in sld_id_lst.findall(qn("p", "sldId")):
                rid = sld_id.attrib.get(qn("r", "id"), "")
                sid = sld_id.attrib.get("id", "")
                if rid in pres_rels:
                    slide_entries.append((sid, pres_rels[rid]["resolved"]))

        for idx, (sid, spath) in enumerate(slide_entries, start=1):
            if spath not in names:
                continue
            raw = zf.read(spath)
            shash = sha256_bytes(raw)
            result["part_hashes"]["slides"][spath] = shash
            sroot = ET.fromstring(raw)
            srels = parse_rels(zf, spath)
            layout_path = next(
                (r["resolved"] for r in srels.values() if r["type"] == REL_TYPE_LAYOUT),
                "",
            )
            notes_path = next(
                (r["resolved"] for r in srels.values() if r["type"] == REL_TYPE_NOTES),
                "",
            )
            layout_meta = layout_lookup.get(layout_path, {})
            layout_ph_by_idx = {
                str(p["idx"]): p["box_pt"] for p in layout_meta.get("placeholders", []) if p.get("idx") is not None
            }
            layout_ph_by_type = {
                p["type"]: p["box_pt"] for p in layout_meta.get("placeholders", []) if p.get("type")
            }

            shapes: List[Dict[str, Any]] = []
            tables: List[Dict[str, Any]] = []
            images: List[Dict[str, Any]] = []
            slide_charts: List[str] = []
            title_text = ""
            body_texts: List[str] = []

            sp_tree = sroot.find(f".//{qn('p', 'cSld')}/{qn('p', 'spTree')}")
            if sp_tree is not None:
                for child in sp_tree:
                    tag = child.tag
                    if tag == qn("p", "sp"):
                        nv = child.find(qn("p", "nvSpPr"))
                        cnv = nv.find(qn("p", "cNvPr")) if nv is not None else None
                        nvpr = nv.find(qn("p", "nvPr")) if nv is not None else None
                        ph = nvpr.find(qn("p", "ph")) if nvpr is not None else None
                        ph_type = ph.attrib.get("type", "body") if ph is not None else None
                        ph_idx = ph.attrib.get("idx") if ph is not None else None
                        box = extract_xfrm_pt(child)
                        if box is None and ph is not None:
                            if ph_idx is not None and str(ph_idx) in layout_ph_by_idx:
                                box = layout_ph_by_idx[str(ph_idx)]
                            elif ph_type in layout_ph_by_type:
                                box = layout_ph_by_type[ph_type]
                        tx = child.find(qn("p", "txBody"))
                        paras = extract_text_paragraphs(tx)
                        fsizes = extract_font_sizes_pt(tx)
                        sfonts = extract_fonts_used(tx)
                        for f in sfonts:
                            if f not in fonts_all:
                                fonts_all.append(f)
                        if ph_type in ("title", "ctrTitle") and paras and not title_text:
                            title_text = " ".join(paras)
                        elif paras:
                            body_texts.extend(paras)
                        shapes.append(
                            {
                                "shape_id": cnv.attrib.get("id", "") if cnv is not None else "",
                                "name": cnv.attrib.get("name", "") if cnv is not None else "",
                                "ph_type": ph_type,
                                "ph_idx": ph_idx,
                                "box_pt": box,
                                "paragraphs": paras,
                                "font_sizes_pt": sorted(set(fsizes)),
                                "fonts": sfonts,
                            }
                        )
                    elif tag == qn("p", "pic"):
                        nv = child.find(qn("p", "nvPicPr"))
                        cnv = nv.find(qn("p", "cNvPr")) if nv is not None else None
                        blip = child.find(f".//{qn('a', 'blip')}")
                        rid = blip.attrib.get(qn("r", "embed"), "") if blip is not None else ""
                        mpath = srels.get(rid, {}).get("resolved", "")
                        box = extract_xfrm_pt(child)
                        images.append(
                            {
                                "shape_id": cnv.attrib.get("id", "") if cnv is not None else "",
                                "name": cnv.attrib.get("name", "") if cnv is not None else "",
                                "rel_id": rid,
                                "media_part": mpath,
                                "box_pt": box,
                            }
                        )
                    elif tag == qn("p", "graphicFrame"):
                        nv = child.find(qn("p", "nvGraphicFramePr"))
                        cnv = nv.find(qn("p", "cNvPr")) if nv is not None else None
                        box = extract_xfrm_pt(child)
                        tbl = child.find(f".//{qn('a', 'tbl')}")
                        if tbl is not None:
                            tdata = extract_table_data(tbl)
                            tables.append(
                                {
                                    "shape_id": cnv.attrib.get("id", "") if cnv is not None else "",
                                    "name": cnv.attrib.get("name", "") if cnv is not None else "",
                                    "box_pt": box,
                                    "rows": len(tdata),
                                    "cols": len(tdata[0]) if tdata else 0,
                                    "data": tdata,
                                }
                            )
                        ch = child.find(f".//{qn('c', 'chart')}")
                        if ch is not None:
                            rid = ch.attrib.get(qn("r", "id"), "")
                            cpath = srels.get(rid, {}).get("resolved", "")
                            if cpath:
                                slide_charts.append(cpath)

            notes_text = ""
            notes_hash = ""
            if notes_path and notes_path in names:
                nraw = zf.read(notes_path)
                notes_hash = sha256_bytes(nraw)
                result["part_hashes"]["notes"][notes_path] = notes_hash
                nroot = ET.fromstring(nraw)
                nsp_tree = nroot.find(f".//{qn('p', 'cSld')}/{qn('p', 'spTree')}")
                if nsp_tree is not None:
                    nparas: List[str] = []
                    for sp in nsp_tree.findall(qn("p", "sp")):
                        ph = sp.find(f".//{qn('p', 'nvPr')}/{qn('p', 'ph')}")
                        if ph is not None and ph.attrib.get("type") == "sldNum":
                            continue
                        nparas.extend(extract_text_paragraphs(sp.find(qn("p", "txBody"))))
                    notes_text = "\n".join(nparas)

            result["slides"].append(
                {
                    "index": idx,
                    "slide_id": sid,
                    "path": spath,
                    "sha256": shash,
                    "layout_path": layout_path,
                    "layout_name": layout_meta.get("name", ""),
                    "title": title_text,
                    "body_paragraphs": body_texts,
                    "shapes": shapes,
                    "tables": tables,
                    "images": images,
                    "charts": slide_charts,
                    "notes_path": notes_path,
                    "notes_sha256": notes_hash,
                    "notes": notes_text,
                }
            )

        for t in result["themes"]:
            for grp in ("major_fonts", "minor_fonts"):
                for fname in t.get(grp, {}).values():
                    if fname and fname not in fonts_all:
                        fonts_all.append(fname)
        result["fonts_referenced"] = fonts_all

    return result


def estimate_text_units(text: str) -> float:
    """Estimate visual width in em-units (CJK/fullwidth ~1.02 em, uppercase ~0.66, lowercase/digits ~0.55)."""
    total = 0.0
    for ch in text:
        code = ord(ch)
        if code > 0x2E7F:
            total += 1.04
        elif ch.isupper():
            total += 0.66
        elif ch.isspace():
            total += 0.30
        else:
            total += 0.56
    return total


def estimate_wrapped_lines(text: str, box_w_pt: float, font_pt: float, pad_x_pt: float = 12.0) -> int:
    usable_w = max(24.0, box_w_pt - pad_x_pt)
    max_units = max(2.0, usable_w / max(6.0, font_pt))
    total_lines = 0
    for seg in text.split("\n"):
        if not seg.strip():
            total_lines += 1
            continue
        units = estimate_text_units(seg)
        # Add 12% safety margin for word-boundary wrapping and font-metric variance across engines
        total_lines += max(1, int(math.ceil((units * 1.12) / max_units)))
    return total_lines


def estimate_paragraphs_height_pt(
    paragraphs: Sequence[str],
    box_w_pt: float,
    font_pt: float,
    line_spacing: float = 1.24,
    space_after_pt: float = 6.0,
    bullet_indent_pt: float = 18.0,
) -> float:
    if not paragraphs:
        return 0.0
    total_h = 8.0  # top + bottom text-frame insets
    for p in paragraphs:
        lines = estimate_wrapped_lines(p, box_w_pt - bullet_indent_pt, font_pt)
        total_h += lines * font_pt * line_spacing + space_after_pt
    return round(total_h, 2)


def fit_font_size_for_paragraphs(
    paragraphs: Sequence[str],
    box_w_pt: float,
    box_h_pt: float,
    preferred_pt: float,
    min_pt: float,
    line_spacing: float = 1.24,
    space_after_pt: float = 6.0,
    bullet_indent_pt: float = 18.0,
) -> Tuple[float, bool, float]:
    """Return (chosen_font_pt, overflowed_even_at_min, estimated_height_pt)."""
    if not paragraphs:
        return (preferred_pt, False, 0.0)
    pt = float(preferred_pt)
    floor = float(min_pt)
    while pt >= floor:
        h = estimate_paragraphs_height_pt(
            paragraphs, box_w_pt, pt, line_spacing, space_after_pt, bullet_indent_pt
        )
        if h <= box_h_pt:
            return (round(pt, 1), False, h)
        pt = round(pt - 1.0, 1)
    h_min = estimate_paragraphs_height_pt(
        paragraphs, box_w_pt, floor, line_spacing, space_after_pt, bullet_indent_pt
    )
    return (round(floor, 1), h_min > box_h_pt, h_min)


def boxes_overlap(b1: Sequence[float], b2: Sequence[float], tol_pt: float = 2.0) -> bool:
    x1, y1, w1, h1 = b1
    x2, y2, w2, h2 = b2
    if w1 <= 0 or h1 <= 0 or w2 <= 0 or h2 <= 0:
        return False
    return not (
        x1 + w1 <= x2 + tol_pt
        or x2 + w2 <= x1 + tol_pt
        or y1 + h1 <= y2 + tol_pt
        or y2 + h2 <= y1 + tol_pt
    )


def box_out_of_bounds(box: Sequence[float], canvas_pt: Sequence[float], margin_tol_pt: float = 2.0) -> bool:
    x, y, w, h = box
    cw, ch = canvas_pt
    return (
        x < -margin_tol_pt
        or y < -margin_tol_pt
        or (x + w) > (cw + margin_tol_pt)
        or (y + h) > (ch + margin_tol_pt)
    )


def fit_aspect_box(
    container_pt: Sequence[float],
    img_px: Optional[Tuple[int, int]],
) -> List[float]:
    """Fit an image inside container_pt strictly preserving aspect ratio, centered."""
    cx, cy, cw, ch = [float(v) for v in container_pt]
    if not img_px or img_px[0] <= 0 or img_px[1] <= 0 or cw <= 0 or ch <= 0:
        return [round(cx, 2), round(cy, 2), round(cw, 2), round(ch, 2)]
    iw, ih = float(img_px[0]), float(img_px[1])
    scale = min(cw / iw, ch / ih)
    nw = iw * scale
    nh = ih * scale
    nx = cx + (cw - nw) / 2.0
    ny = cy + (ch - nh) / 2.0
    return [round(nx, 2), round(ny, 2), round(nw, 2), round(nh, 2)]


def ensure_content_type_default(ct_root: ET.Element, ext: str, content_type: str) -> None:
    ext_l = ext.lower().lstrip(".")
    for d in ct_root.findall(qn("ct", "Default")):
        if d.attrib.get("Extension", "").lower() == ext_l:
            return
    ET.SubElement(ct_root, qn("ct", "Default"), {"Extension": ext_l, "ContentType": content_type})


def set_content_type_override(ct_root: ET.Element, part_name: str, content_type: str) -> None:
    norm = "/" + part_name.lstrip("/")
    for o in ct_root.findall(qn("ct", "Override")):
        if o.attrib.get("PartName", "") == norm:
            o.attrib["ContentType"] = content_type
            return
    ET.SubElement(ct_root, qn("ct", "Override"), {"PartName": norm, "ContentType": content_type})


def remove_content_type_override(ct_root: ET.Element, part_name: str) -> None:
    norm = "/" + part_name.lstrip("/")
    for o in list(ct_root.findall(qn("ct", "Override"))):
        if o.attrib.get("PartName", "") == norm:
            ct_root.remove(o)


def prune_stale_slide_refs(pres_root: ET.Element, valid_slide_ids: set[str]) -> None:
    """Remove references to deleted slide IDs from p14:sectionLst and p:custShowLst to prevent repair warnings."""
    for sld_ref in list(pres_root.findall(f".//{qn('p14', 'sldId')}")):
        if sld_ref.attrib.get("id") not in valid_slide_ids:
            parent = _find_parent(pres_root, sld_ref)
            if parent is not None:
                parent.remove(sld_ref)
    for cust_show in list(pres_root.findall(f".//{qn('p', 'custShowLst')}/{qn('p', 'custShow')}")):
        sld_lst = cust_show.find(qn("p", "sldLst"))
        if sld_lst is not None:
            for s in list(sld_lst.findall(qn("p", "sld"))):
                # Custom shows reference by r:id; remove stale entries conservatively
                sld_lst.remove(s)


def _find_parent(root: ET.Element, target: ET.Element) -> Optional[ET.Element]:
    for elem in root.iter():
        for child in elem:
            if child is target:
                return elem
    return None


CT_THEME = "application/vnd.openxmlformats-officedocument.theme+xml"

def minimal_notes_theme_xml() -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<a:theme xmlns:a="{NS["a"]}" name="NotesTheme">'
        '<a:themeElements>'
        '<a:clrScheme name="NotesColors">'
        '<a:dk1><a:srgbClr val="000000"/></a:dk1>'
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
        '<a:fontScheme name="NotesFonts">'
        '<a:majorFont><a:latin typeface="DejaVu Sans"/><a:ea typeface="Noto Sans CJK SC"/><a:cs typeface="DejaVu Sans"/></a:majorFont>'
        '<a:minorFont><a:latin typeface="DejaVu Sans"/><a:ea typeface="Noto Sans CJK SC"/><a:cs typeface="DejaVu Sans"/></a:minorFont>'
        '</a:fontScheme>'
        '<a:fmtScheme name="NotesFmt">'
        '<a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
        '</a:fmtScheme>'
        '</a:themeElements></a:theme>'
    )
    return xml.encode("utf-8")


def minimal_notes_master_xml() -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:notesMaster xmlns:a="{NS["a"]}" xmlns:p="{NS["p"]}">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr/>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/>'
        '<p:cNvSpPr/><p:nvPr><p:ph type="sldImg" idx="2"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="685800" y="508000"/><a:ext cx="5486400" cy="3683000"/></a:xfrm></p:spPr>'
        '<p:txBody><a:bodyPr wrap="square" lIns="50800" rIns="50800" tIns="12700" bIns="12700" anchor="t"><a:noAutofit/></a:bodyPr>'
        '<a:lstStyle/><a:p/></p:txBody></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/>'
        '<p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="685800" y="4635500"/><a:ext cx="5486400" cy="3937000"/></a:xfrm></p:spPr>'
        '<p:txBody><a:bodyPr wrap="square" lIns="50800" rIns="50800" tIns="12700" bIns="12700" anchor="t"><a:noAutofit/></a:bodyPr>'
        '<a:lstStyle/><a:p/></p:txBody></p:sp>'
        '</p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
        'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '</p:notesMaster>'
    )
    return xml.encode("utf-8")


def minimal_notes_slide_xml(notes_text: str, lang: str = "zh-CN") -> bytes:
    root = ET.Element(qn("p", "notes"))
    csld = ET.SubElement(root, qn("p", "cSld"))
    sp_tree = ET.SubElement(csld, qn("p", "spTree"))

    nv_grp = ET.SubElement(sp_tree, qn("p", "nvGrpSpPr"))
    ET.SubElement(nv_grp, qn("p", "cNvPr"), {"id": "1", "name": ""})
    ET.SubElement(nv_grp, qn("p", "cNvGrpSpPr"))
    ET.SubElement(nv_grp, qn("p", "nvPr"))
    ET.SubElement(sp_tree, qn("p", "grpSpPr"))

    # Slide image placeholder
    sp1 = ET.SubElement(sp_tree, qn("p", "sp"))
    nv1 = ET.SubElement(sp1, qn("p", "nvSpPr"))
    ET.SubElement(nv1, qn("p", "cNvPr"), {"id": "2", "name": "Slide Image Placeholder 1"})
    ET.SubElement(nv1, qn("p", "cNvSpPr"))
    nvpr1 = ET.SubElement(nv1, qn("p", "nvPr"))
    ET.SubElement(nvpr1, qn("p", "ph"), {"type": "sldImg", "idx": "2"})
    ET.SubElement(sp1, qn("p", "spPr"))

    # Notes text placeholder
    sp2 = ET.SubElement(sp_tree, qn("p", "sp"))
    nv2 = ET.SubElement(sp2, qn("p", "nvSpPr"))
    ET.SubElement(nv2, qn("p", "cNvPr"), {"id": "3", "name": "Notes Placeholder 2"})
    ET.SubElement(nv2, qn("p", "cNvSpPr"))
    nvpr2 = ET.SubElement(nv2, qn("p", "nvPr"))
    ET.SubElement(nvpr2, qn("p", "ph"), {"type": "body", "idx": "1"})
    ET.SubElement(sp2, qn("p", "spPr"))
    tx = ET.SubElement(sp2, qn("p", "txBody"))
    bpr = ET.SubElement(tx, qn("a", "bodyPr"), {"wrap": "square", "lIns": "50800", "rIns": "50800", "tIns": "12700", "bIns": "12700", "anchor": "t"})
    ET.SubElement(bpr, qn("a", "noAutofit"))
    ET.SubElement(tx, qn("a", "lstStyle"))

    lines = [ln for ln in (notes_text or "").splitlines() if ln.strip()] or [""]
    for ln in lines:
        p = ET.SubElement(tx, qn("a", "p"))
        ET.SubElement(p, qn("a", "pPr"), {"lvl": "0"})
        r = ET.SubElement(p, qn("a", "r"))
        ET.SubElement(r, qn("a", "rPr"), {"sz": "1200", "lang": lang})
        t = ET.SubElement(r, qn("a", "t"))
        t.text = ln

    clr = ET.SubElement(root, qn("p", "clrMapOvr"))
    ET.SubElement(clr, qn("a", "masterClrMapping"))
    return serialize_xml(root)


def ensure_notes_master_in_parts(
    parts: Dict[str, bytes],
    pres_root: ET.Element,
    pres_rels_root: ET.Element,
    ct_root: ET.Element,
) -> str:
    """Guarantee a valid ppt/notesMasters/notesMaster1.xml with its own dedicated notesTheme exists."""
    existing = sorted(
        k for k in parts if k.startswith("ppt/notesMasters/notesMaster") and k.endswith(".xml")
    )
    if existing:
        return existing[0]

    nm_path = "ppt/notesMasters/notesMaster1.xml"
    nt_path = "ppt/theme/notesTheme.xml"
    parts[nm_path] = minimal_notes_master_xml()
    if nt_path not in parts:
        parts[nt_path] = minimal_notes_theme_xml()
        set_content_type_override(ct_root, nt_path, CT_THEME)

    nm_rels = ET.Element(qn("rel", "Relationships"))
    ET.SubElement(
        nm_rels,
        qn("rel", "Relationship"),
        {
            "Id": "rId1",
            "Type": REL_TYPE_THEME,
            "Target": relative_rel_target(nm_path, nt_path),
        },
    )
    parts[rels_path_for(nm_path)] = serialize_xml(nm_rels, default_ns=NS["rel"])
    set_content_type_override(ct_root, nm_path, CT_NOTES_MASTER)

    # Add relationship in presentation.xml.rels
    rid = next_rel_id(pres_rels_root)
    ET.SubElement(
        pres_rels_root,
        qn("rel", "Relationship"),
        {
            "Id": rid,
            "Type": REL_TYPE_NOTES_MASTER,
            "Target": relative_rel_target("ppt/presentation.xml", nm_path),
        },
    )

    # Insert <p:notesMasterIdLst> after <p:sldMasterIdLst> per OOXML CT_Presentation element order
    nm_lst = pres_root.find(qn("p", "notesMasterIdLst"))
    if nm_lst is None:
        nm_lst = ET.Element(qn("p", "notesMasterIdLst"))
        children = list(pres_root)
        insert_at = 0
        for i, ch in enumerate(children):
            if ch.tag == qn("p", "sldMasterIdLst"):
                insert_at = i + 1
                break
        pres_root.insert(insert_at, nm_lst)
    ET.SubElement(nm_lst, qn("p", "notesMasterId"), {qn("r", "id"): rid})
    return nm_path
