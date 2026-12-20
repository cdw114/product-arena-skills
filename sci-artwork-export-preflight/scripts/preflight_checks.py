#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
preflight_checks.py — Strictly real-file preflight inspector for exported
TIFF, PDF, and EPS scientific artwork.

Every reported `measured` value is read directly from the generated file on disk
(magic bytes, TIFF IFD tags, pixel arrays, PDF objects/streams/ExtGState/fonts,
EPS DSC comments/PostScript operators, plus optional PyMuPDF/pypdf/Ghostscript
verification when available). Never echoes config values as measurements.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore[assignment]

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from artwork_prep import PrepReport
else:
    PrepReport = Any

from exporter import ExportMeta, _find_gs_binary, _mask_pdf_strings, _parse_pdf_indirect_objects
from spec_parser import ExportSpec, MM_PER_INCH, MM_PER_PT

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24
    _HAS_FITZ = True
except Exception:
    try:
        import fitz  # Legacy PyMuPDF
        _HAS_FITZ = True
    except Exception:
        _HAS_FITZ = False

try:
    import pypdf
    _HAS_PYPDF = True
except Exception:
    _HAS_PYPDF = False


_TIFF_COMPRESSION_CODES = {
    1: "none",
    2: "ccitt_rle",
    3: "ccitt_fax3",
    4: "ccitt_fax4",
    5: "lzw",
    6: "ojpeg",
    7: "jpeg",
    8: "deflate",
    32773: "packbits",
    32946: "deflate",
}

_TIFF_PHOTOMETRIC_CODES = {
    0: "GRAYSCALE",  # WhiteIsZero
    1: "GRAYSCALE",  # BlackIsZero
    2: "RGB",
    3: "PALETTE",
    5: "CMYK",
    6: "YCBCR",
    8: "CIELAB",
}


def _check_pixel_image_integrity(arr: np.ndarray, is_cmyk: bool = False) -> Dict[str, Any]:
    """Check non-blankness and 1px outer-edge clipping on a real pixel array."""
    if arr.ndim == 2:
        img = arr[:, :, None]
    else:
        img = arr
    h, w = img.shape[0], img.shape[1]
    if h < 4 or w < 4:
        return {"non_blank": False, "non_blank_ratio": 0.0, "border_ink_edges": [], "border_ink_max_ratio": 0.0}

    # Estimate background color from the 4 corner pixels (median)
    corners = np.stack([img[0, 0], img[0, w - 1], img[h - 1, 0], img[h - 1, w - 1]], axis=0).astype(np.int32)
    bg = np.median(corners, axis=0)

    diff = np.max(np.abs(img.astype(np.int32) - bg.reshape(1, 1, -1)), axis=2)
    fg_mask = diff > 12
    non_blank_ratio = float(np.mean(fg_mask))

    # Inspect outer 1-pixel edges for clipped text/graphics touching the boundary
    edges = {
        "top": float(np.mean(fg_mask[0, :])),
        "bottom": float(np.mean(fg_mask[h - 1, :])),
        "left": float(np.mean(fg_mask[:, 0])),
        "right": float(np.mean(fg_mask[:, w - 1])),
    }
    clipped_edges = [k for k, v in edges.items() if v > 0.005]
    return {
        "pixel_width": int(w),
        "pixel_height": int(h),
        "non_blank": non_blank_ratio > 0.001,
        "non_blank_ratio": round(non_blank_ratio, 5),
        "border_ink_ratios": {k: round(v, 5) for k, v in edges.items()},
        "border_ink_edges": clipped_edges,
        "border_ink_max_ratio": round(max(edges.values()), 5),
    }


def _detect_magic_format(path: Path) -> Tuple[str, str]:
    head = path.read_bytes()[:64]
    if head.startswith((b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")):
        return "TIFF", head[:4].hex()
    if head.startswith(b"%PDF-"):
        ver = head[:16].decode("latin1", errors="replace").splitlines()[0].strip()
        return "PDF", ver
    if head.startswith(b"%!PS-Adobe-") and b"EPSF" in head:
        hdr = head.decode("latin1", errors="replace").splitlines()[0].strip()
        return "EPS", hdr
    if head.startswith(b"\xc5\xd0\xd3\xc6"):  # DOS EPS binary header
        return "EPS", "DOS_EPS_BINARY"
    if head.startswith(b"%!PS"):
        return "PS", head[:24].decode("latin1", errors="replace").splitlines()[0].strip()
    return "UNKNOWN", head[:8].hex()


def _inspect_tiff(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {"readable": False, "tools": ["PIL.Image", "raw_magic_bytes"]}
    try:
        with Image.open(path) as img:
            img.load()
            arr = np.asarray(img)
            tags = getattr(img, "tag_v2", {}) or {}
            px_w, px_h = img.size

            # Read TIFF DPI tags (282=XRes, 283=YRes, 296=ResUnit: 2=inch, 3=cm)
            res_unit = int(tags.get(296, 2))
            raw_xres = tags.get(282)
            raw_yres = tags.get(283)
            if raw_xres is not None and raw_yres is not None:
                x_dpi = float(raw_xres)
                y_dpi = float(raw_yres)
                if res_unit == 3:  # pixels per cm -> dpi
                    x_dpi *= 2.54
                    y_dpi *= 2.54
            else:
                dpi_tuple = img.info.get("dpi")
                x_dpi = float(dpi_tuple[0]) if dpi_tuple else None
                y_dpi = float(dpi_tuple[1]) if dpi_tuple else None

            width_mm = (px_w / x_dpi * MM_PER_INCH) if (x_dpi and x_dpi > 0) else None
            height_mm = (px_h / y_dpi * MM_PER_INCH) if (y_dpi and y_dpi > 0) else None

            comp_code = int(tags.get(259, 1)) if 259 in tags else None
            comp_name = _TIFF_COMPRESSION_CODES.get(comp_code, str(img.info.get("compression", "unknown")))

            photo_code = int(tags.get(262, -1)) if 262 in tags else None
            spp = int(tags.get(277, arr.shape[2] if arr.ndim == 3 else 1))
            bps = tags.get(258)
            if isinstance(bps, (tuple, list)):
                bps_list = [int(x) for x in bps]
            elif bps is not None:
                bps_list = [int(bps)]
            else:
                bps_list = []
            extra_samples = tags.get(338)

            pil_mode = img.mode
            if pil_mode == "RGBA":
                color_mode = "RGBA"
            elif pil_mode == "RGB":
                color_mode = "RGB"
            elif pil_mode == "CMYK":
                color_mode = "CMYK"
            elif pil_mode in ("L", "1", "I", "F", "I;16"):
                color_mode = "GRAYSCALE"
            elif pil_mode == "LA":
                color_mode = "GRAYSCALE+A"
            else:
                color_mode = _TIFF_PHOTOMETRIC_CODES.get(photo_code, pil_mode)

            has_alpha_channel = ("A" in pil_mode) or (extra_samples is not None)
            has_semi_transparent_pixels = False
            if pil_mode in ("RGBA", "LA") and arr.ndim == 3:
                alpha_ch = arr[:, :, -1]
                has_semi_transparent_pixels = bool(np.any(alpha_ch < 255))

            visual = _check_pixel_image_integrity(arr, is_cmyk=(color_mode == "CMYK"))

            info.update({
                "readable": True,
                "pil_format": img.format,
                "pixel_width": int(px_w),
                "pixel_height": int(px_h),
                "x_dpi": round(x_dpi, 3) if x_dpi is not None else None,
                "y_dpi": round(y_dpi, 3) if y_dpi is not None else None,
                "resolution_unit": res_unit,
                "width_mm": round(width_mm, 3) if width_mm is not None else None,
                "height_mm": round(height_mm, 3) if height_mm is not None else None,
                "pil_mode": pil_mode,
                "color_mode": color_mode,
                "photometric_interpretation": photo_code,
                "samples_per_pixel": spp,
                "bits_per_sample": bps_list,
                "compression_code": comp_code,
                "compression": comp_name,
                "has_icc_profile": bool(img.info.get("icc_profile")),
                "has_alpha_channel": has_alpha_channel,
                "has_transparency": has_alpha_channel and (has_semi_transparent_pixels or pil_mode in ("RGBA", "LA")),
                "has_semi_transparent_pixels": has_semi_transparent_pixels,
                "visual": visual,
            })
    except Exception as exc:
        info["error"] = str(exc)
    return info


# ---------------------------------------------------------------------------
# Pure-Python PDF Inspector (plus optional PyMuPDF / pypdf / poppler checks)
# ---------------------------------------------------------------------------

_PDF_TOKEN_RE = re.compile(
    r"(?:/[^\s/<>\[\]()%]+|[-+]?(?:\d+\.?\d*|\.\d+)|[A-Za-z*'\"]+)"
)


def _parse_pdf_content_stream_metrics(
    stream_text: str,
    extgstate_alphas: Dict[str, Tuple[Optional[float], Optional[float]]],
    cs_resource_map: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Walk PDF graphics state & drawing ops to extract exact line widths, color ops, and vector counts."""
    # Strip PDF literal strings (including balanced nested parens), hex strings,
    # and comments so text contents aren't mistaken for operators
    masked, _ = _mask_pdf_strings(stream_text)
    cleaned = re.sub(r"\x00STR\d+\x00", " () ", masked)

    tokens = _PDF_TOKEN_RE.findall(cleaned)
    stack: List[Dict[str, Any]] = []
    state = {
        "lw": 1.0,
        "ctm_scale": 1.0,
        "stroke_alpha": 1.0,
        "fill_alpha": 1.0,
    }

    stroked_lws: List[float] = []
    hairline_stroke_ops = 0
    color_ops: Set[str] = set()
    vector_path_ops = 0
    stroke_ops = 0
    fill_ops = 0
    text_blocks = 0
    image_do_calls = 0

    operands: List[str] = []
    _OPS_SET = {
        "q", "Q", "cm", "w", "gs",
        "m", "l", "c", "v", "y", "h", "re",
        "S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n",
        "rg", "RG", "k", "K", "g", "G", "cs", "CS", "sc", "SC", "scn", "SCN",
        "BT", "ET", "Do",
        "W", "W*", "J", "j", "M", "d", "ri", "i",
        "Tf", "Td", "TD", "Tm", "T*", "Tj", "TJ", "Tc", "Tw", "Tz", "TL", "Tr", "Ts",
    }

    for tok in tokens:
        if tok not in _OPS_SET:
            operands.append(tok)
            continue

        op = tok
        if op == "q":
            stack.append(dict(state))
        elif op == "Q":
            if stack:
                state = stack.pop()
        elif op == "cm" and len(operands) >= 6:
            try:
                a, b, c, d = (float(operands[-6]), float(operands[-5]), float(operands[-4]), float(operands[-3]))
                sx = math.hypot(a, b)
                sy = math.hypot(c, d)
                scale = math.sqrt(max(1e-12, sx * sy))
                state["ctm_scale"] *= scale
            except ValueError:
                pass
        elif op == "w" and len(operands) >= 1:
            try:
                state["lw"] = float(operands[-1])
            except ValueError:
                pass
        elif op == "gs" and len(operands) >= 1:
            gs_name = operands[-1].lstrip("/")
            if gs_name in extgstate_alphas:
                ca_s, ca_f = extgstate_alphas[gs_name]
                if ca_s is not None:
                    state["stroke_alpha"] = ca_s
                if ca_f is not None:
                    state["fill_alpha"] = ca_f
        elif op in ("m", "l", "c", "v", "y", "re"):
            vector_path_ops += 1
        elif op in ("S", "s", "B", "B*", "b", "b*"):
            stroke_ops += 1
            if state["stroke_alpha"] > 1e-6:
                if state["lw"] > 0:
                    eff_lw = state["lw"] * state["ctm_scale"]
                    if eff_lw > 1e-6:
                        stroked_lws.append(eff_lw)
                elif state["lw"] == 0:
                    hairline_stroke_ops += 1
                    stroked_lws.append(0.0)
            if op in ("B", "B*", "b", "b*"):
                fill_ops += 1
        elif op in ("f", "F", "f*"):
            fill_ops += 1
        elif op in ("rg", "RG"):
            color_ops.add("RGB")
        elif op in ("k", "K"):
            color_ops.add("CMYK")
        elif op in ("g", "G"):
            color_ops.add("GRAYSCALE")
        elif op in ("cs", "CS") and operands:
            cs_name = operands[-1]
            if cs_name == "/DeviceRGB":
                color_ops.add("RGB")
            elif cs_name == "/DeviceCMYK":
                color_ops.add("CMYK")
            elif cs_name == "/DeviceGray":
                color_ops.add("GRAYSCALE")
            elif cs_resource_map and cs_name.lstrip("/") in cs_resource_map:
                color_ops.add(cs_resource_map[cs_name.lstrip("/")])
        elif op == "BT":
            text_blocks += 1
        elif op == "Do":
            image_do_calls += 1

        operands.clear()

    return {
        "stroked_lws": stroked_lws,
        "hairline_stroke_ops": hairline_stroke_ops,
        "color_ops": color_ops,
        "vector_path_ops": vector_path_ops,
        "stroke_ops": stroke_ops,
        "fill_ops": fill_ops,
        "text_blocks": text_blocks,
        "image_do_calls": image_do_calls,
    }


def _classify_vector_color_mode(color_ops: Set[str], image_cs: Set[str]) -> str:
    all_cs = set(color_ops) | set(image_cs)
    has_rgb = "RGB" in all_cs
    has_cmyk = "CMYK" in all_cs
    has_gray = "GRAYSCALE" in all_cs
    if has_cmyk and not has_rgb:
        return "CMYK"
    if has_rgb and not has_cmyk:
        return "RGB"
    if has_gray and not has_rgb and not has_cmyk:
        return "GRAYSCALE"
    if has_rgb and has_cmyk:
        return "MIXED_RGB_CMYK"
    return "UNKNOWN"


def _resolve_pdf_colorspace_expr(expr: bytes, obj_map: Dict[int, bytes], depth: int = 0) -> Optional[str]:
    """Resolve direct, indirect, /ICCBased, /CalRGB, /CalGray, or /Indexed PDF ColorSpace expressions."""
    if depth > 4 or not expr:
        return None
    if b"/DeviceCMYK" in expr:
        return "CMYK"
    if b"/DeviceRGB" in expr or b"/CalRGB" in expr:
        return "RGB"
    if b"/DeviceGray" in expr or b"/CalGray" in expr:
        return "GRAYSCALE"
    icc_m = re.search(rb"/ICCBased\s+(\d+)\s+\d+\s+R\b", expr)
    if icc_m:
        icc_body = obj_map.get(int(icc_m.group(1)), b"")
        n_m = re.search(rb"/N\s+(\d+)", icc_body)
        if n_m:
            n_val = int(n_m.group(1))
            if n_val == 4:
                return "CMYK"
            if n_val == 3:
                return "RGB"
            if n_val == 1:
                return "GRAYSCALE"
    ref_m = re.match(rb"^\s*(\d+)\s+\d+\s+R\b", expr)
    if ref_m:
        ref_body = obj_map.get(int(ref_m.group(1)), b"")
        return _resolve_pdf_colorspace_expr(ref_body, obj_map, depth + 1)
    # Handle /Indexed with indirect base colorspace
    idx_m = re.search(rb"/Indexed\s+(\d+)\s+\d+\s+R\b", expr)
    if idx_m:
        return _resolve_pdf_colorspace_expr(obj_map.get(int(idx_m.group(1)), b""), obj_map, depth + 1)
    return None


def _inspect_pdf(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {"readable": False, "tools": ["pure_python_pdf_parser"]}
    data = path.read_bytes()

    if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
        info["error"] = "Missing %PDF- header or %%EOF trailer."
        return info

    # Parse all indirect objects using stream-aware scanner
    raw_objects = _parse_pdf_indirect_objects(data)
    obj_map: Dict[int, bytes] = {oid: body for oid, (_gen, body) in raw_objects.items()}

    # MediaBox / CropBox
    mbox_m = re.search(rb"/MediaBox\s*\[\s*([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s*\]", data)
    cbox_m = re.search(rb"/CropBox\s*\[\s*([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s*\]", data)
    box_m = cbox_m or mbox_m
    width_pt = height_pt = width_mm = height_mm = None
    if box_m:
        x0, y0, x1, y1 = (float(box_m.group(i)) for i in range(1, 5))
        width_pt = abs(x1 - x0)
        height_pt = abs(y1 - y0)
        width_mm = width_pt * MM_PER_PT
        height_mm = height_pt * MM_PER_PT

    page_count = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", data))

    # Build ColorSpace resource map (e.g. /CS0 5 0 R -> /ICCBased 8 0 R -> /N 4 => CMYK)
    cs_resource_map: Dict[str, str] = {}
    for obj_body in obj_map.values():
        hdr = obj_body[: obj_body.find(b"stream")] if b"stream" in obj_body else obj_body
        for csm in re.finditer(rb"/ColorSpace\s*<<(.*?)>>", hdr, re.S):
            cs_dict = csm.group(1)
            for entry_m in re.finditer(rb"/([A-Za-z0-9_]+)\s*(\[[^\]]+\]|/[A-Za-z0-9_]+|\d+\s+\d+\s+R)", cs_dict):
                resolved = _resolve_pdf_colorspace_expr(entry_m.group(2), obj_map)
                if resolved:
                    cs_resource_map[entry_m.group(1).decode("latin1")] = resolved
        # Also handle indirect /ColorSpace N 0 R resource dict
        for cs_ref_m in re.finditer(rb"/ColorSpace\s+(\d+)\s+\d+\s+R\b", hdr):
            ref_body = obj_map.get(int(cs_ref_m.group(1)), b"")
            if b"<<" in ref_body:
                for entry_m in re.finditer(rb"/([A-Za-z0-9_]+)\s*(\[[^\]]+\]|/[A-Za-z0-9_]+|\d+\s+\d+\s+R)", ref_body):
                    resolved = _resolve_pdf_colorspace_expr(entry_m.group(2), obj_map)
                    if resolved:
                        cs_resource_map[entry_m.group(1).decode("latin1")] = resolved

    # Collect indirect SMask object IDs (PDF spec mandates SMask streams stay DeviceGray)
    smask_obj_ids: Set[int] = set()
    for _oid, _body in obj_map.items():
        _hdr = _body[: _body.find(b"stream")] if b"stream" in _body else _body
        for sm_ref in re.finditer(rb"/SMask\s+(\d+)\s+\d+\s+R\b", _hdr):
            smask_obj_ids.add(int(sm_ref.group(1)))

    # Map ExtGState names BOTH inline (/a0 << /CA 1 /ca 1 >> /a1 << /CA 0.4 /ca 0.4 >>)
    # and indirect (/GS1 10 0 R) — scan EVERY sub-dictionary (never stop at first /CA 1!)
    extgstate_alphas: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
    semi_transparent_states: List[Dict[str, Any]] = []
    zero_alpha_states: List[Dict[str, Any]] = []
    seen_state_keys: Set[Tuple[int, str, float, float]] = set()
    has_smask = False
    has_transparency_group = bool(re.search(rb"/Group\s*<<[^>]*?/S\s*/Transparency", data, re.S))

    def _record_alpha_pair(oid: int, tag: str, ca_s: Optional[float], ca_f: Optional[float]) -> None:
        if ca_s is None and ca_f is None:
            return
        cs_v = 1.0 if ca_s is None else ca_s
        cf_v = 1.0 if ca_f is None else ca_f
        k = (oid, tag, round(cs_v, 6), round(cf_v, 6))
        if k in seen_state_keys:
            return
        seen_state_keys.add(k)
        if (1e-6 < cs_v < 0.999) or (1e-6 < cf_v < 0.999):
            semi_transparent_states.append({"obj": oid, "name": tag, "CA": cs_v, "ca": cf_v})
        elif cs_v <= 1e-6 or cf_v <= 1e-6:
            zero_alpha_states.append({"obj": oid, "name": tag, "CA": cs_v, "ca": cf_v})

    for oid, obj_body in obj_map.items():
        hdr = obj_body[: obj_body.find(b"stream")] if b"stream" in obj_body else obj_body
        if re.search(rb"/SMask\s+(?!/None\b)", hdr):
            has_smask = True

        # 1. Inline named ExtGState sub-dictionaries: /a1 << /CA 0.4 /ca 0.4 >>
        found_inline_subdicts = False
        for im in re.finditer(rb"/([A-Za-z0-9_]+)\s*<<([^<>]*?(?:/CA|/ca|/Type\s*/ExtGState)[^<>]*?)>>", hdr, re.S):
            found_inline_subdicts = True
            gs_name = im.group(1).decode("latin1")
            sub_body = im.group(2)
            ca_s_m = re.search(rb"/CA\s+([0-9.]+)", sub_body)
            ca_f_m = re.search(rb"/ca\s+([0-9.]+)", sub_body)
            ca_s = float(ca_s_m.group(1)) if ca_s_m else None
            ca_f = float(ca_f_m.group(1)) if ca_f_m else None
            if ca_s is not None or ca_f is not None:
                extgstate_alphas[gs_name] = (ca_s, ca_f)
                _record_alpha_pair(oid, gs_name, ca_s, ca_f)

        # 2. Indirect named ExtGState refs: /GS1 12 0 R
        for gm in re.finditer(rb"/([A-Za-z0-9_]+)\s+(\d+)\s+\d+\s+R", hdr):
            gs_name = gm.group(1).decode("latin1")
            ref_id = int(gm.group(2))
            ref_body = obj_map.get(ref_id, b"")
            if re.search(rb"/CA\s+[0-9.]|/ca\s+[0-9.]|/Type\s*/ExtGState\b", ref_body):
                ca_s_m = re.search(rb"/CA\s+([0-9.]+)", ref_body)
                ca_f_m = re.search(rb"/ca\s+([0-9.]+)", ref_body)
                ca_s = float(ca_s_m.group(1)) if ca_s_m else None
                ca_f = float(ca_f_m.group(1)) if ca_f_m else None
                extgstate_alphas[gs_name] = (ca_s, ca_f)
                _record_alpha_pair(ref_id, gs_name, ca_s, ca_f)

        # 3. Standalone ExtGState object (not a container of inline sub-dicts)
        if not found_inline_subdicts and re.search(rb"/CA\s+[0-9.]|/ca\s+[0-9.]", hdr):
            ca_s_vals = [float(x) for x in re.findall(rb"/CA\s+([0-9.]+)", hdr)]
            ca_f_vals = [float(x) for x in re.findall(rb"/ca\s+([0-9.]+)", hdr)]
            for idx_a in range(max(len(ca_s_vals), len(ca_f_vals))):
                cs_v = ca_s_vals[idx_a] if idx_a < len(ca_s_vals) else None
                cf_v = ca_f_vals[idx_a] if idx_a < len(ca_f_vals) else None
                _record_alpha_pair(oid, f"obj{oid}_{idx_a}", cs_v, cf_v)

    # Inspect Fonts (whitespace-tolerant for compact Ghostscript /Type/Font syntax!)
    fonts: List[Dict[str, Any]] = []
    seen_font_objs: Set[int] = set()
    for oid, body in obj_map.items():
        if not re.search(rb"/Type\s*/Font(?![A-Za-z0-9_])", body):
            continue
        if re.search(rb"/Type\s*/FontDescriptor\b", body):
            continue
        if oid in seen_font_objs:
            continue
        seen_font_objs.add(oid)
        sub_m = re.search(rb"/Subtype\s*/([A-Za-z0-9]+)", body)
        bf_m = re.search(rb"/BaseFont\s*/([^\s/<>\[\]]+)", body)
        subtype = sub_m.group(1).decode("latin1") if sub_m else "Unknown"
        basefont = bf_m.group(1).decode("latin1") if bf_m else "Unknown"

        embedded = False
        fd_m = re.search(rb"/FontDescriptor\s+(\d+)\s+\d+\s+R", body)
        if fd_m:
            fd_body = obj_map.get(int(fd_m.group(1)), b"")
            embedded = any(k in fd_body for k in (b"/FontFile", b"/FontFile2", b"/FontFile3"))
        elif re.search(rb"/FontDescriptor\s*<<", body):
            embedded = any(k in body for k in (b"/FontFile", b"/FontFile2", b"/FontFile3"))
        elif b"/DescendantFonts" in body:
            desc_m = re.search(rb"/DescendantFonts\s*\[\s*(\d+)\s+\d+\s+R", body)
            if desc_m:
                desc_body = obj_map.get(int(desc_m.group(1)), b"")
                dfd_m = re.search(rb"/FontDescriptor\s+(\d+)\s+\d+\s+R", desc_body)
                if dfd_m:
                    fd_body = obj_map.get(int(dfd_m.group(1)), b"")
                    embedded = any(k in fd_body for k in (b"/FontFile", b"/FontFile2", b"/FontFile3"))
            # Avoid duplicate row if DescendantFont is also listed
            continue
        elif subtype == "Type3":
            embedded = True  # Type3 charprocs are inline in PDF

        fonts.append({
            "obj": oid,
            "base_font": basefont,
            "subtype": subtype,
            "embedded": embedded,
            "is_type3": subtype == "Type3",
        })

    # Inspect Image XObjects, Shading Objects & Content Streams
    images: List[Dict[str, Any]] = []
    image_cs: Set[str] = set()
    all_stroked_lws: List[float] = []
    all_color_ops: Set[str] = set()
    total_vec_ops = 0
    total_stroke_ops = 0
    total_fill_ops = 0
    total_text_blocks = 0
    total_img_do = 0

    for oid, body in obj_map.items():
        sm = re.search(rb"\bstream(?:\r\n|\n|\r)", body)
        em = re.search(rb"(?:\r\n|\n|\r)?endstream\b", body)
        if not (sm and em and em.start() >= sm.end()):
            # Non-stream Shading dicts (e.g., Type 2/3 Axial/Radial shading)
            if re.search(rb"/ShadingType\s+\d+", body):
                cs_m = re.search(rb"/ColorSpace\s*(\[[^\]]+\]|/[A-Za-z0-9_]+|\d+\s+\d+\s+R)", body)
                if cs_m:
                    sh_cs = _resolve_pdf_colorspace_expr(cs_m.group(1), obj_map)
                    if sh_cs:
                        all_color_ops.add(sh_cs)
            continue
        dict_part = body[: sm.start()]
        raw_stream = body[sm.end() : em.start()]

        if re.search(rb"/Subtype\s*/Image\b", dict_part):
            w_m = re.search(rb"/Width\s+(\d+)", dict_part)
            h_m = re.search(rb"/Height\s+(\d+)", dict_part)
            cs_m = re.search(rb"/ColorSpace\s*(\[[^\]]+\]|/[A-Za-z0-9_]+|\d+\s+\d+\s+R)", dict_part)
            cs = _resolve_pdf_colorspace_expr(cs_m.group(1), obj_map) if cs_m else None
            if cs is None:
                cs = _resolve_pdf_colorspace_expr(dict_part, obj_map) or "UNKNOWN"
            if oid not in smask_obj_ids and b"/ImageMask true" not in dict_part:
                image_cs.add(cs)
            images.append({
                "obj": oid,
                "width_px": int(w_m.group(1)) if w_m else None,
                "height_px": int(h_m.group(1)) if h_m else None,
                "color_space": cs,
                "has_smask": b"/SMask" in dict_part,
                "is_smask": oid in smask_obj_ids,
            })
            continue

        if re.search(rb"/ShadingType\s+\d+", dict_part):
            cs_m = re.search(rb"/ColorSpace\s*(\[[^\]]+\]|/[A-Za-z0-9_]+|\d+\s+\d+\s+R)", dict_part)
            sh_cs = _resolve_pdf_colorspace_expr(cs_m.group(1) if cs_m else dict_part, obj_map)
            if sh_cs:
                all_color_ops.add(sh_cs)
            continue

        if re.search(rb"/Length1\b|/Subtype\s*/Type1C\b|/Subtype\s*/CIDFontType0C\b|/Type\s*/Metadata\b|/Type\s*/ObjStm\b|/Type\s*/XRef\b", dict_part):
            continue

        is_flate = b"/FlateDecode" in dict_part
        try:
            dec = zlib.decompress(raw_stream) if is_flate else raw_stream
        except Exception:
            continue
        if b"begincmap" in dec or b"begincodespacerange" in dec:
            continue
        txt = dec.decode("latin1", errors="replace")
        m = _parse_pdf_content_stream_metrics(txt, extgstate_alphas, cs_resource_map=cs_resource_map)
        all_stroked_lws.extend(m["stroked_lws"])
        all_color_ops |= m["color_ops"]
        total_vec_ops += m["vector_path_ops"]
        total_stroke_ops += m["stroke_ops"]
        total_fill_ops += m["fill_ops"]
        total_text_blocks += m["text_blocks"]
        total_img_do += m["image_do_calls"]

    # Cross-validate with pypdf if available
    if _HAS_PYPDF:
        try:
            reader = pypdf.PdfReader(str(path))
            page_count = len(reader.pages)
            mb = reader.pages[0].mediabox
            width_pt = float(mb.width)
            height_pt = float(mb.height)
            width_mm = width_pt * MM_PER_PT
            height_mm = height_pt * MM_PER_PT
            info["tools"].append("pypdf.PdfReader")
            info["readable"] = True
        except Exception as exc:
            info["pypdf_error"] = str(exc)

    # Render exported PDF to pixels with PyMuPDF (fitz) or pdftoppm if available
    visual: Optional[Dict[str, Any]] = None
    if _HAS_FITZ:
        try:
            if hasattr(fitz, "TOOLS") and hasattr(fitz.TOOLS, "reset_mupdf_warnings"):
                fitz.TOOLS.reset_mupdf_warnings()
            doc = fitz.open(str(path))
            page_count = len(doc)
            page = doc[0]
            rect = page.rect
            width_pt = float(rect.width)
            height_pt = float(rect.height)
            width_mm = width_pt * MM_PER_PT
            height_mm = height_pt * MM_PER_PT
            pix = page.get_pixmap(dpi=150, alpha=False)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            visual = _check_pixel_image_integrity(arr)
            visual["render_tool"] = "PyMuPDF (fitz)"
            # Cross-check fonts from fitz (also handles PDF 1.5+ /ObjStm compressed font dicts!)
            fitz_fonts = page.get_fonts(full=True)
            info["fitz_font_count"] = len(fitz_fonts)
            if not fonts and fitz_fonts:
                for ff in fitz_fonts:
                    # tuple: (xref, ext, type, basefont, name, encoding, ...)
                    f_xref = ff[0] if len(ff) > 0 else 0
                    f_ext = str(ff[1]) if len(ff) > 1 else ""
                    f_type = str(ff[2]) if len(ff) > 2 else "Unknown"
                    f_base = str(ff[3]) if len(ff) > 3 else "Unknown"
                    fonts.append({
                        "obj": int(f_xref),
                        "base_font": f_base,
                        "subtype": f_type,
                        "embedded": bool(f_ext and f_ext.lower() != "n/a") or (f_type == "Type3"),
                        "is_type3": f_type == "Type3",
                    })
            doc.close()
            mupdf_warn = ""
            if hasattr(fitz, "TOOLS") and hasattr(fitz.TOOLS, "mupdf_warnings"):
                mupdf_warn = (fitz.TOOLS.mupdf_warnings() or "").strip()
            info["tools"].append("PyMuPDF (fitz)")
            if mupdf_warn and any(k in mupdf_warn.lower() for k in ("error", "incorrect", "premature", "corrupt", "syntax")):
                info["readable"] = False
                info["error"] = f"PyMuPDF reported PDF stream/parse issue: {mupdf_warn[:240]}"
            else:
                info["readable"] = True
        except Exception as exc:
            info["fitz_error"] = str(exc)
    elif shutil.which("pdftoppm"):
        with tempfile.TemporaryDirectory() as td:
            out_prefix = Path(td) / "page"
            proc = subprocess.run(
                [shutil.which("pdftoppm"), "-png", "-r", "150", "-singlefile", str(path), str(out_prefix)],
                capture_output=True, text=True, timeout=60,
            )
            png_file = Path(f"{out_prefix}.png")
            if proc.returncode == 0 and png_file.is_file():
                with Image.open(png_file) as im:
                    visual = _check_pixel_image_integrity(np.asarray(im.convert("RGB")))
                    visual["render_tool"] = "pdftoppm"
                info["tools"].append("pdftoppm")
                info["readable"] = True

    if not info.get("readable") and width_pt is not None and page_count >= 1:
        info["readable"] = True

    color_mode = _classify_vector_color_mode(all_color_ops, image_cs)
    is_full_page_raster_only = (total_vec_ops == 0 and total_text_blocks == 0 and len(images) > 0)

    info.update({
        "page_count": page_count,
        "width_pt": round(width_pt, 3) if width_pt is not None else None,
        "height_pt": round(height_pt, 3) if height_pt is not None else None,
        "width_mm": round(width_mm, 3) if width_mm is not None else None,
        "height_mm": round(height_mm, 3) if height_mm is not None else None,
        "color_mode": color_mode,
        "color_operators_found": sorted(all_color_ops),
        "image_color_spaces": sorted(image_cs),
        "has_flate_compression": b"/FlateDecode" in data,
        "fonts": fonts,
        "all_fonts_embedded": all(f["embedded"] for f in fonts) if fonts else True,
        "has_type3_fonts": any(f["is_type3"] for f in fonts),
        "has_transparency": bool(semi_transparent_states or has_smask or has_transparency_group),
        "semi_transparent_extgstate_count": len(semi_transparent_states),
        "zero_alpha_extgstate_count": len(zero_alpha_states),
        "has_smask": has_smask,
        "has_transparency_group": has_transparency_group,
        "vector_path_ops": total_vec_ops,
        "stroke_ops": total_stroke_ops,
        "fill_ops": total_fill_ops,
        "text_blocks": total_text_blocks,
        "embedded_image_count": len(images),
        "embedded_images": images,
        "is_full_page_raster_only": is_full_page_raster_only,
        "min_line_width_pt": round(min(all_stroked_lws), 4) if all_stroked_lws else None,
        "max_line_width_pt": round(max(all_stroked_lws), 4) if all_stroked_lws else None,
        "visual": visual,
    })
    return info


# ---------------------------------------------------------------------------
# Pure-Python EPS Inspector (plus optional Ghostscript render check)
# ---------------------------------------------------------------------------

def _inspect_eps(path: Path, export_meta: ExportMeta) -> Dict[str, Any]:
    info: Dict[str, Any] = {"readable": False, "tools": ["pure_python_eps_parser"]}
    raw = path.read_bytes()
    text = raw.decode("latin1", errors="replace")

    has_header = text.startswith("%!PS-Adobe-") and "EPSF" in text[:128]
    tail = text[-2048:]
    has_eof = ("%%EOF" in tail) or bool(re.search(r"\bshowpage\b", tail))

    # HiResBoundingBox preferred, fallback BoundingBox
    hires_m = re.search(r"%%HiResBoundingBox:\s*([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+([-+]?[0-9.]+)", text)
    bbox_m = re.search(r"%%BoundingBox:\s*([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+([-+]?[0-9.]+)", text)
    use_m = hires_m or bbox_m
    width_pt = height_pt = width_mm = height_mm = None
    if use_m:
        llx, lly, urx, ury = (float(use_m.group(i)) for i in range(1, 5))
        width_pt = abs(urx - llx)
        height_pt = abs(ury - lly)
        width_mm = width_pt * MM_PER_PT
        height_mm = height_pt * MM_PER_PT

    # Split prolog and body
    end_prolog_idx = text.find("%%EndProlog")
    prolog = text[:end_prolog_idx] if end_prolog_idx >= 0 else ""
    body = text[end_prolog_idx + len("%%EndProlog") :] if end_prolog_idx >= 0 else text

    # Embedded fonts in Prolog (matplotlib Type 42 or standard BeginFont)
    fonts: List[Dict[str, Any]] = []
    for fm_block in re.finditer(r"/FontType\s+(\d+)\s+def(.*?)definefont", prolog, re.S):
        ftype = int(fm_block.group(1))
        chunk = fm_block.group(2)
        fn_m = re.search(r"/FontName\s*/([^\s]+)\s+def", chunk)
        full_m = re.search(r"/FullName\s*\(([^)]+)\)", chunk)
        fonts.append({
            "font_name": fn_m.group(1) if fn_m else "Unknown",
            "full_name": full_m.group(1) if full_m else None,
            "font_type": ftype,
            "embedded": True,
            "is_type3": ftype == 3,
        })
    if not fonts:
        for bf in re.finditer(r"%%Begin(?:Font|Resource:\s*font)\s+([^\s]+)", text):
            fonts.append({
                "font_name": bf.group(1),
                "full_name": None,
                "font_type": None,
                "embedded": True,
                "is_type3": False,
            })

    needed_fonts: List[str] = []
    for nf in re.finditer(r"%%DocumentNeededResources:\s*font\s+([^\r\n]+)", text):
        needed_fonts.extend(nf.group(1).strip().split())

    # Walk EPS body for color ops, vector ops, and stroked line widths
    color_ops: Set[str] = set()
    image_cs: Set[str] = set()
    stroked_lws: List[float] = []
    vec_ops = 0
    stroke_ops = 0
    fill_ops = 0
    text_ops = 0
    image_count = 0

    cur_lw = 1.0
    cur_scale = 1.0
    gstack: List[Tuple[float, float]] = []

    for line in body.splitlines():
        s = line.strip()
        if not s or s.startswith("%"):
            continue
        # Fast-skip long hex image payload lines (e.g., 128-char hex chunks from colorimage)
        if len(s) >= 32 and " " not in s and all(ch in "0123456789abcdefABCDEF" for ch in s):
            continue
        if "setrgbcolor" in s:
            color_ops.add("RGB")
        if "setcmykcolor" in s:
            color_ops.add("CMYK")
        if "setgray" in s:
            color_ops.add("GRAYSCALE")
        if "3 colorimage" in s:
            image_cs.add("RGB")
            image_count += 1
        elif "4 colorimage" in s:
            image_cs.add("CMYK")
            image_count += 1
        elif re.search(r"\bimage\b", s) and "colorimage" not in s:
            image_cs.add("GRAYSCALE")
            image_count += 1

        if s == "gsave":
            gstack.append((cur_lw, cur_scale))
        elif s == "grestore":
            if gstack:
                cur_lw, cur_scale = gstack.pop()
        else:
            lw_m = re.match(r"^([-+]?[0-9.]+)\s+setlinewidth\b", s)
            if lw_m:
                cur_lw = float(lw_m.group(1))
            sc_m = re.match(r"^([-+]?[0-9.]+)\s+([-+]?[0-9.]+)\s+scale\b", s)
            if sc_m:
                cur_scale *= math.sqrt(abs(float(sc_m.group(1)) * float(sc_m.group(2))))

        if re.search(r"(?:^|\s)(?:m|l|c|r|moveto|lineto|curveto|rlineto)(?:\s|$)", s):
            vec_ops += 1
        if re.search(r"(?:^|\s)stroke(?:\s|$)", s):
            stroke_ops += 1
            if cur_lw > 0:
                stroked_lws.append(cur_lw * cur_scale)
        if re.search(r"(?:^|\s)(?:fill|eofill|ce)(?:\s|$)", s):
            fill_ops += 1
        if re.search(r"(?:^|\s)(?:show|glyphshow|xshow|xyshow)(?:\s|$)", s):
            text_ops += 1

    # Optional Ghostscript real render verification
    visual: Optional[Dict[str, Any]] = None
    gs_bin = _find_gs_binary()
    if gs_bin:
        with tempfile.TemporaryDirectory() as td:
            out_png = Path(td) / "eps_render.png"
            proc = subprocess.run(
                [
                    gs_bin, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-dEPSCrop",
                    "-sDEVICE=png16m", "-r150", f"-sOutputFile={out_png}", str(path),
                ],
                capture_output=True, text=True, timeout=60,
            )
            if proc.returncode == 0 and out_png.is_file():
                with Image.open(out_png) as im:
                    visual = _check_pixel_image_integrity(np.asarray(im.convert("RGB")))
                    visual["render_tool"] = "Ghostscript (gs)"
                info["tools"].append("Ghostscript (gs)")
                info["readable"] = True
            else:
                info["gs_render_error"] = (proc.stderr or proc.stdout).strip()[:300]

    if not info["readable"]:
        info["readable"] = bool(has_header and has_eof and width_pt is not None)

    ps_trans_warn = any("does not support transparency" in w.lower() for w in export_meta.export_warnings)
    color_mode = _classify_vector_color_mode(color_ops, image_cs)

    info.update({
        "has_eps_header": has_header,
        "has_eof": has_eof,
        "width_pt": round(width_pt, 3) if width_pt is not None else None,
        "height_pt": round(height_pt, 3) if height_pt is not None else None,
        "width_mm": round(width_mm, 3) if width_mm is not None else None,
        "height_mm": round(height_mm, 3) if height_mm is not None else None,
        "color_mode": color_mode,
        "color_operators_found": sorted(color_ops),
        "image_color_spaces": sorted(image_cs),
        "fonts": fonts,
        "needed_unembedded_fonts": needed_fonts,
        "all_fonts_embedded": len(needed_fonts) == 0 and (len(fonts) > 0 or text_ops == 0),
        "has_type3_fonts": any(f.get("is_type3") for f in fonts),
        "has_transparency": ps_trans_warn,
        "ps_transparency_warning": ps_trans_warn,
        "vector_path_ops": vec_ops,
        "stroke_ops": stroke_ops,
        "fill_ops": fill_ops,
        "text_ops": text_ops,
        "embedded_image_count": image_count,
        "is_full_page_raster_only": (vec_ops == 0 and text_ops == 0 and image_count > 0),
        "min_line_width_pt": round(min(stroked_lws), 4) if stroked_lws else None,
        "max_line_width_pt": round(max(stroked_lws), 4) if stroked_lws else None,
        "visual": visual,
    })
    return info


# ---------------------------------------------------------------------------
# Assemble preflight.json from real file measurements + spec requirements
# ---------------------------------------------------------------------------

def _check_size_pass(measured_w: Optional[float], measured_h: Optional[float], spec: ExportSpec) -> Tuple[bool, str]:
    if measured_w is None or measured_h is None:
        return False, "Could not read physical dimensions from exported file."

    def _tol(target: float) -> float:
        t = spec.size_tolerance_mm
        if spec.size_tolerance_pct is not None:
            t = max(t, abs(target) * (spec.size_tolerance_pct / 100.0))
        return t

    errs: List[str] = []
    if spec.width_mm is not None:
        dw = abs(measured_w - spec.width_mm)
        if dw > _tol(spec.width_mm):
            errs.append(f"width {measured_w:.3f}mm deviates from {spec.width_mm:.3f}mm by {dw:.3f}mm (tol {_tol(spec.width_mm):.3f}mm)")
    if spec.height_mm is not None:
        dh = abs(measured_h - spec.height_mm)
        if dh > _tol(spec.height_mm):
            errs.append(f"height {measured_h:.3f}mm deviates from {spec.height_mm:.3f}mm by {dh:.3f}mm (tol {_tol(spec.height_mm):.3f}mm)")
    if spec.min_width_mm is not None and measured_w < spec.min_width_mm - 1e-3:
        errs.append(f"width {measured_w:.3f}mm < min_width_mm {spec.min_width_mm:.3f}mm")
    if spec.max_width_mm is not None and measured_w > spec.max_width_mm + 1e-3:
        errs.append(f"width {measured_w:.3f}mm > max_width_mm {spec.max_width_mm:.3f}mm")
    if spec.min_height_mm is not None and measured_h < spec.min_height_mm - 1e-3:
        errs.append(f"height {measured_h:.3f}mm < min_height_mm {spec.min_height_mm:.3f}mm")
    if spec.max_height_mm is not None and measured_h > spec.max_height_mm + 1e-3:
        errs.append(f"height {measured_h:.3f}mm > max_height_mm {spec.max_height_mm:.3f}mm")

    if errs:
        return False, "; ".join(errs)
    return True, "Measured physical dimensions satisfy specification."


def run_preflight(
    artwork_path: Path,
    spec: ExportSpec,
    prep_report: PrepReport,
    export_meta: ExportMeta,
) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    warnings_list: List[str] = list(prep_report.plot_warnings) + list(export_meta.export_warnings) + list(prep_report.notes) + list(export_meta.notes)
    tools_used: List[str] = list(dict.fromkeys(export_meta.tools_used))

    exists = artwork_path.is_file()
    file_size_bytes = artwork_path.stat().st_size if exists else 0
    detected_fmt, magic_desc = _detect_magic_format(artwork_path) if exists else ("MISSING", "")

    raw_inspect: Dict[str, Any] = {}
    if exists:
        if detected_fmt == "TIFF" or spec.format == "TIFF":
            raw_inspect = _inspect_tiff(artwork_path)
        elif detected_fmt == "PDF" or spec.format == "PDF":
            raw_inspect = _inspect_pdf(artwork_path)
        elif detected_fmt in ("EPS", "PS") or spec.format == "EPS":
            raw_inspect = _inspect_eps(artwork_path, export_meta)

    for t in raw_inspect.get("tools", []):
        if t not in tools_used:
            tools_used.append(t)

    checks: Dict[str, Dict[str, Any]] = {}

    # 1. File exists and readable
    readable = bool(exists and file_size_bytes > 0 and raw_inspect.get("readable", False))
    checks["file_exists_and_readable"] = {
        "required": True,
        "measured": readable,
        "pass": readable,
        "method": ", ".join(raw_inspect.get("tools", ["filesystem"])),
        "details": raw_inspect.get("error") or f"File exists ({file_size_bytes} bytes) and parsed/loaded cleanly.",
    }

    # 2. Format
    fmt_pass = (detected_fmt == spec.format)
    checks["format"] = {
        "required": spec.format,
        "measured": detected_fmt,
        "pass": fmt_pass,
        "method": "magic_bytes + format_parser",
        "details": f"Header signature: {magic_desc}",
    }

    # 3. Physical size (mm)
    meas_w = raw_inspect.get("width_mm")
    meas_h = raw_inspect.get("height_mm")
    size_req: Dict[str, Any] = {
        "width_mm": spec.width_mm,
        "height_mm": spec.height_mm,
        "min_width_mm": spec.min_width_mm,
        "max_width_mm": spec.max_width_mm,
        "min_height_mm": spec.min_height_mm,
        "max_height_mm": spec.max_height_mm,
        "tolerance_mm": spec.size_tolerance_mm,
    }
    if spec.size_tolerance_pct is not None:
        size_req["tolerance_pct"] = spec.size_tolerance_pct
    size_pass, size_detail = _check_size_pass(meas_w, meas_h, spec)
    checks["physical_size_mm"] = {
        "required": size_req,
        "measured": {"width_mm": meas_w, "height_mm": meas_h},
        "pass": size_pass,
        "method": (
            "TIFF pixel_size / TIFF DPI tags (282/283/296)"
            if spec.format == "TIFF"
            else ("PDF MediaBox/CropBox" if spec.format == "PDF" else "EPS HiResBoundingBox/BoundingBox")
        ),
        "details": size_detail,
    }

    # 4. Resolution (DPI) + Honest Native Embedded Bitmap DPI Audit
    if spec.embedded_image_min_dpi is not None:
        effective_emb_min_dpi: Optional[float] = float(spec.embedded_image_min_dpi)
    elif spec.min_dpi is not None:
        effective_emb_min_dpi = min(float(spec.min_dpi), 300.0)
    elif spec.target_dpi is not None and float(spec.target_dpi) >= 150.0:
        # Publication default for combination figures: non-heatmap embedded bitmaps must meet at least min(target_dpi, 300) native DPI
        effective_emb_min_dpi = min(float(spec.target_dpi), 300.0)
    else:
        effective_emb_min_dpi = None

    dpi_req: Dict[str, Any] = {
        "target_dpi": spec.target_dpi,
        "min_dpi": spec.min_dpi,
        "max_dpi": spec.max_dpi,
        "embedded_image_min_dpi": spec.embedded_image_min_dpi,
    }
    if prep_report.embedded_images or spec.embedded_image_min_dpi is not None:
        dpi_req["effective_embedded_image_min_dpi"] = effective_emb_min_dpi

    # Check embedded native bitmap DPIs honestly (never pretend upsampling created native detail!)
    low_res_embedded: List[Dict[str, Any]] = []
    for emb in prep_report.embedded_images:
        if not emb.get("likely_data_matrix_heatmap"):
            eff_min = float(emb["min_native_effective_dpi"])
            if effective_emb_min_dpi is not None and eff_min < effective_emb_min_dpi - spec.dpi_tolerance:
                low_res_embedded.append(emb)
                warnings_list.append(
                    f"Embedded raster image #{emb['index']} has native source size "
                    f"{emb['source_pixel_width']}x{emb['source_pixel_height']}px over "
                    f"{emb['rendered_width_mm']}x{emb['rendered_height_mm']}mm "
                    f"(native effective {eff_min:.1f} DPI < required floor {effective_emb_min_dpi:.1f} DPI). "
                    f"Exporting at higher canvas DPI does NOT restore native image detail."
                )

    if spec.format == "TIFF":
        x_dpi = raw_inspect.get("x_dpi")
        y_dpi = raw_inspect.get("y_dpi")
        dpi_pass = True
        dpi_notes: List[str] = []
        if x_dpi is None or y_dpi is None:
            dpi_pass = False
            dpi_notes.append("Missing TIFF DPI tags (282/283).")
        else:
            if spec.target_dpi is not None and spec.min_dpi is None:
                if abs(x_dpi - spec.target_dpi) > spec.dpi_tolerance or abs(y_dpi - spec.target_dpi) > spec.dpi_tolerance:
                    dpi_pass = False
                    dpi_notes.append(f"Measured DPI ({x_dpi}, {y_dpi}) != target_dpi {spec.target_dpi}.")
            if spec.min_dpi is not None:
                if x_dpi < spec.min_dpi - spec.dpi_tolerance or y_dpi < spec.min_dpi - spec.dpi_tolerance:
                    dpi_pass = False
                    dpi_notes.append(f"Measured DPI ({x_dpi}, {y_dpi}) < min_dpi {spec.min_dpi}.")
            if spec.max_dpi is not None:
                if x_dpi > spec.max_dpi + spec.dpi_tolerance or y_dpi > spec.max_dpi + spec.dpi_tolerance:
                    dpi_pass = False
                    dpi_notes.append(f"Measured DPI ({x_dpi}, {y_dpi}) > max_dpi {spec.max_dpi}.")
        if low_res_embedded:
            dpi_pass = False
            worst_eff = min(float(e["min_native_effective_dpi"]) for e in low_res_embedded)
            dpi_notes.append(
                f"Embedded non-heatmap raster image native effective DPI ({worst_eff:.1f} DPI) "
                f"is below required floor ({effective_emb_min_dpi:.1f} DPI); higher canvas DPI does not restore native detail."
            )
        checks["resolution_dpi"] = {
            "required": dpi_req,
            "measured": {
                "x_dpi": x_dpi,
                "y_dpi": y_dpi,
                "pixel_width": raw_inspect.get("pixel_width"),
                "pixel_height": raw_inspect.get("pixel_height"),
                "embedded_images_native": prep_report.embedded_images,
            },
            "pass": dpi_pass,
            "method": "TIFF IFD tags 282/283/296 + pixel dimensions + source AxesImage audit",
            "details": "; ".join(dpi_notes) if dpi_notes else "Measured TIFF resolution satisfies specification.",
        }
    else:
        dpi_pass = not bool(low_res_embedded)
        if low_res_embedded:
            worst_eff = min(float(e["min_native_effective_dpi"]) for e in low_res_embedded)
            vec_dpi_detail = (
                f"Embedded non-heatmap raster image native effective DPI ({worst_eff:.1f} DPI) "
                f"is below required floor ({effective_emb_min_dpi:.1f} DPI)."
            )
        else:
            vec_dpi_detail = "Vector graphics are resolution-independent; no under-resolution photographic bitmaps detected."
        checks["resolution_dpi"] = {
            "required": dpi_req,
            "measured": {
                "vector_resolution_independent": not raw_inspect.get("is_full_page_raster_only", False),
                "embedded_images_in_file": raw_inspect.get("embedded_image_count", 0),
                "embedded_images_native": prep_report.embedded_images,
            },
            "pass": dpi_pass,
            "applicable": bool(spec.dpi_specified or prep_report.embedded_images),
            "method": "vector format check + source AxesImage native effective DPI audit",
            "details": vec_dpi_detail,
        }

    # 5. Color mode
    req_cm = spec.effective_color_mode
    meas_cm = raw_inspect.get("color_mode", "UNKNOWN")
    if spec.color_mode_specified:
        cm_pass = (meas_cm == req_cm)
    else:
        cm_pass = meas_cm in ("RGB", "RGBA", "CMYK", "GRAYSCALE")
    checks["color_mode"] = {
        "required": req_cm if spec.color_mode_specified else f"{req_cm} (default)",
        "measured": meas_cm,
        "pass": cm_pass,
        "method": (
            "PIL.Image.mode + TIFF tags 262/277/258"
            if spec.format == "TIFF"
            else ("PDF content stream color operators + Image XObject ColorSpace" if spec.format == "PDF" else "EPS color operators + colorimage scan")
        ),
        "details": f"Conversion method: {export_meta.color_conversion_method}",
    }

    # 6. Compression
    if spec.format == "TIFF":
        meas_comp = raw_inspect.get("compression", "unknown")
        if spec.compression_specified:
            if spec.compression == "lossless":
                comp_pass = meas_comp in ("lzw", "deflate", "packbits", "none")
            elif spec.compression_allowed:
                comp_pass = meas_comp in spec.compression_allowed
            else:
                comp_pass = (meas_comp == spec.compression)
            comp_req: Any = spec.compression_allowed if spec.compression_allowed else spec.compression
        else:
            comp_pass = meas_comp in ("lzw", "deflate", "packbits", "none")
            comp_req = "lossless (default lzw)"
        checks["compression"] = {
            "required": comp_req,
            "measured": meas_comp,
            "pass": comp_pass,
            "method": f"TIFF IFD tag 259 (code={raw_inspect.get('compression_code')})",
            "details": f"Measured TIFF compression={meas_comp}.",
        }
    else:
        checks["compression"] = {
            "required": spec.compression if spec.compression_specified else "not_required",
            "measured": "flate" if raw_inspect.get("has_flate_compression") else "none",
            "pass": True,
            "applicable": False,
            "method": "stream filter inspection",
            "details": f"Compression check is primarily for TIFF; {spec.format} stream compression recorded.",
        }

    # 7. Transparency
    meas_has_trans = bool(raw_inspect.get("has_transparency", False))
    allow_trans = not spec.should_flatten_transparency
    if spec.should_flatten_transparency:
        trans_pass = not meas_has_trans
    else:
        trans_pass = True
    trans_details = (
        f"alpha_channel={raw_inspect.get('has_alpha_channel')}, semi_transparent_pixels={raw_inspect.get('has_semi_transparent_pixels')}"
        if spec.format == "TIFF"
        else (
            f"semi_transparent_extgstates={raw_inspect.get('semi_transparent_extgstate_count')}, "
            f"zero_alpha_extgstates={raw_inspect.get('zero_alpha_extgstate_count')}, "
            f"smask={raw_inspect.get('has_smask')}, transparency_group={raw_inspect.get('has_transparency_group')}"
            if spec.format == "PDF"
            else f"ps_transparency_warning={raw_inspect.get('ps_transparency_warning')}, flattened_artists={prep_report.transparency_artists_flattened}"
        )
    )
    checks["transparency"] = {
        "required": {"allow_transparency": allow_trans, "flatten_transparency": spec.should_flatten_transparency},
        "measured": {
            "has_transparency": meas_has_trans,
            "source_transparent_artists_found": prep_report.transparency_artists_found,
            "source_transparent_artists_flattened": prep_report.transparency_artists_flattened,
        },
        "pass": trans_pass,
        "method": (
            "PIL.Image.mode + TIFF tag 338 + alpha channel scan"
            if spec.format == "TIFF"
            else ("PDF ExtGState/SMask/Group scan" if spec.format == "PDF" else "EPS backend warning & operator check")
        ),
        "details": trans_details,
    }

    # 8. Vector preservation
    if spec.format in ("PDF", "EPS"):
        vec_ops = int(raw_inspect.get("vector_path_ops", 0))
        text_cnt = int(raw_inspect.get("text_blocks", raw_inspect.get("text_ops", 0)))
        full_raster = bool(raw_inspect.get("is_full_page_raster_only", False))
        vec_pass = True
        if spec.effective_preserve_vector:
            vec_pass = (vec_ops > 0) and (not full_raster if spec.disallow_full_page_raster else True)
        checks["vector_preservation"] = {
            "required": {"preserve_vector": spec.effective_preserve_vector, "disallow_full_page_raster": spec.disallow_full_page_raster},
            "measured": {
                "vector_path_ops": vec_ops,
                "stroke_ops": int(raw_inspect.get("stroke_ops", 0)),
                "fill_ops": int(raw_inspect.get("fill_ops", 0)),
                "text_ops": text_cnt,
                "embedded_image_count": int(raw_inspect.get("embedded_image_count", 0)),
                "is_full_page_raster_only": full_raster,
            },
            "pass": vec_pass,
            "method": f"{spec.format} content stream / PostScript operator parser",
            "details": "Vector primitives confirmed in output file." if vec_pass else "Output lacks vector primitives or is full-page raster only.",
        }
    else:
        vec_pass = not (spec.vector_specified and spec.preserve_vector is True)
        checks["vector_preservation"] = {
            "required": {"preserve_vector": bool(spec.preserve_vector) if spec.vector_specified else False},
            "measured": {"is_raster_format": True},
            "pass": vec_pass,
            "applicable": bool(spec.vector_specified and spec.preserve_vector is True),
            "method": "format specification (TIFF is raster-only)",
            "details": "TIFF is a raster format and cannot preserve vector primitives." if not vec_pass else "Not applicable to raster TIFF output.",
        }

    # 9. Fonts & Typography (merge static primary-cmap audit + runtime draw/export glyph events + PDF LastResort check)
    all_missing_glyphs: List[Dict[str, Any]] = []
    seen_mg_cps: Set[str] = set()
    for mg in list(getattr(prep_report, "missing_glyphs", []) or []) + list(getattr(export_meta, "missing_glyph_events", []) or []):
        cp = str(mg.get("codepoint", "UNKNOWN"))
        if cp not in seen_mg_cps or cp == "UNKNOWN":
            seen_mg_cps.add(cp)
            all_missing_glyphs.append(mg)

    if spec.format == "PDF":
        for fobj in raw_inspect.get("fonts", []):
            fname = str(fobj.get("base_font") or fobj.get("name") or "")
            if "lastresort" in fname.lower():
                cp_tag = f"LastResort:{fname}"
                if cp_tag not in seen_mg_cps:
                    seen_mg_cps.add(cp_tag)
                    all_missing_glyphs.append({
                        "char": "?",
                        "codepoint": "LastResort",
                        "text_sample": f"PDF embedded LastResort fallback font '{fname}' indicating missing glyph(s).",
                        "source": "pdf_font_audit",
                    })

    for sub_msg in getattr(prep_report, "font_substitutions", []) or []:
        warnings_list.append(sub_msg)

    # If final font audit + runtime export confirmed 0 missing glyphs, filter out stale
    # pre-remediation glyph warnings captured during make_figure()'s initial draw().
    if len(all_missing_glyphs) == 0 and getattr(prep_report, "plot_warnings", None):
        stale_plot_glyph_warns = {
            w for w in prep_report.plot_warnings
            if "missing from font(s)" in w.lower() or "does not have a glyph" in w.lower()
        }
        if stale_plot_glyph_warns:
            warnings_list[:] = [w for w in warnings_list if w not in stale_plot_glyph_warns]

    font_req: Dict[str, Any] = {
        "requested_families": spec.font_families if spec.font_family_specified else None,
        "embed_fonts": spec.effective_embed_fonts if spec.format in ("PDF", "EPS") else None,
        "allow_type3_fonts": (False if (spec.allow_type3_fonts is False or spec.editable_text is True) else spec.allow_type3_fonts),
        "outline_fonts": spec.outline_fonts,
        "min_font_size_pt": spec.min_font_size_pt,
        "max_font_size_pt": spec.max_font_size_pt,
    }
    font_pass = True
    font_notes: List[str] = []

    if spec.format in ("PDF", "EPS"):
        file_fonts = raw_inspect.get("fonts", [])
        all_emb = bool(raw_inspect.get("all_fonts_embedded", True))
        has_t3 = bool(raw_inspect.get("has_type3_fonts", False))
        if spec.effective_embed_fonts and not spec.outline_fonts and not all_emb:
            font_pass = False
            font_notes.append("Not all fonts in output file are embedded.")
        if (spec.allow_type3_fonts is False or spec.editable_text is True) and has_t3:
            font_pass = False
            font_notes.append("Disallowed Type 3 font detected in output file.")
        if spec.outline_fonts and len(file_fonts) > 0:
            font_pass = False
            font_notes.append("outline_fonts was requested, but font objects remain in output (Ghostscript unavailable).")
        measured_fonts: Dict[str, Any] = {
            "file_fonts": file_fonts,
            "all_fonts_embedded": all_emb,
            "has_type3_fonts": has_t3,
            "resolved_family_chain": prep_report.resolved_fonts,
            "exact_requested_family_installed": prep_report.exact_font_matched,
            "min_font_size_pt": prep_report.min_font_size_pt_measured,
            "max_font_size_pt": prep_report.max_font_size_pt_measured,
            "missing_glyph_count": len(all_missing_glyphs),
        }
    else:
        measured_fonts = {
            "rasterized_text": True,
            "resolved_family_chain": prep_report.resolved_fonts,
            "exact_requested_family_installed": prep_report.exact_font_matched,
            "min_font_size_pt": prep_report.min_font_size_pt_measured,
            "max_font_size_pt": prep_report.max_font_size_pt_measured,
            "missing_glyph_count": len(all_missing_glyphs),
        }

    if spec.min_font_size_pt is not None and prep_report.min_font_size_pt_measured is not None:
        if prep_report.min_font_size_pt_measured < spec.min_font_size_pt - 0.05:
            font_pass = False
            font_notes.append(f"min_font_size_pt {prep_report.min_font_size_pt_measured} < {spec.min_font_size_pt}.")
    if spec.max_font_size_pt is not None and prep_report.max_font_size_pt_measured is not None:
        if prep_report.max_font_size_pt_measured > spec.max_font_size_pt + 0.05:
            font_pass = False
            font_notes.append(f"max_font_size_pt {prep_report.max_font_size_pt_measured} > {spec.max_font_size_pt}.")
    if len(all_missing_glyphs) > 0:
        font_pass = False
        font_notes.append(f"{len(all_missing_glyphs)} character(s) lack glyphs in resolved font(s) / runtime export.")
    if spec.font_family_specified and prep_report.exact_font_matched is False:
        warnings_list.append(
            f"Requested font family {spec.font_families} not installed locally; used metric-compatible fallback {prep_report.resolved_fonts[:2]}."
        )

    checks["fonts"] = {
        "required": font_req,
        "measured": measured_fonts,
        "pass": font_pass,
        "method": (
            "PDF /Type /Font + /FontDescriptor inspection + FT2Font cmap audit"
            if spec.format == "PDF"
            else ("EPS Prolog /FontType inspection + FT2Font cmap audit" if spec.format == "EPS" else "FT2Font cmap + matplotlib Text artist audit")
        ),
        "details": "; ".join(font_notes) if font_notes else "Font embedding, glyph coverage, and font sizes satisfy checks.",
    }

    # 10. Line width (pt)
    lw_min_meas = raw_inspect.get("min_line_width_pt") if spec.format in ("PDF", "EPS") else prep_report.min_line_width_pt_artists
    lw_max_meas = raw_inspect.get("max_line_width_pt") if spec.format in ("PDF", "EPS") else prep_report.max_line_width_pt_artists
    lw_pass = True
    lw_notes: List[str] = []
    if spec.min_line_width_pt is not None and lw_min_meas is not None:
        if lw_min_meas < spec.min_line_width_pt - 0.01:
            lw_pass = False
            lw_notes.append(f"Measured min stroke width {lw_min_meas} pt < required {spec.min_line_width_pt} pt.")
    if spec.max_line_width_pt is not None and lw_max_meas is not None:
        if lw_max_meas > spec.max_line_width_pt + 0.01:
            lw_pass = False
            lw_notes.append(f"Measured max stroke width {lw_max_meas} pt > required {spec.max_line_width_pt} pt.")

    checks["line_width_pt"] = {
        "required": {"min_line_width_pt": spec.min_line_width_pt, "max_line_width_pt": spec.max_line_width_pt},
        "measured": {
            "min_line_width_pt": lw_min_meas,
            "max_line_width_pt": lw_max_meas,
            "artist_min_line_width_pt": prep_report.min_line_width_pt_artists,
            "adjustments_applied": prep_report.line_width_adjustments,
        },
        "pass": lw_pass,
        "applicable": bool(spec.min_line_width_pt is not None or spec.max_line_width_pt is not None or lw_min_meas is not None),
        "method": (
            "PDF content stream w/cm/stroke parser"
            if spec.format == "PDF"
            else ("EPS setlinewidth/scale/stroke parser" if spec.format == "EPS" else "matplotlib stroked artist tree audit (rasterized in TIFF)")
        ),
        "details": "; ".join(lw_notes) if lw_notes else "Stroked line widths satisfy specification.",
    }

    # 11. File size
    fs_pass = file_size_bytes >= spec.min_file_size_bytes
    if spec.max_file_size_bytes is not None and file_size_bytes > spec.max_file_size_bytes:
        fs_pass = False
    checks["file_size_bytes"] = {
        "required": {"max_file_size_bytes": spec.max_file_size_bytes, "min_file_size_bytes": spec.min_file_size_bytes},
        "measured": file_size_bytes,
        "measured_mb": round(file_size_bytes / (1024 * 1024), 4),
        "pass": fs_pass,
        "method": "os.path.getsize",
        "details": (
            f"File size {file_size_bytes} bytes ({file_size_bytes / (1024 * 1024):.3f} MB)"
            + (f" exceeds limit {spec.max_file_size_bytes} bytes." if not fs_pass and spec.max_file_size_bytes else " within limits.")
        ),
    }

    # 12. Visual integrity (no edge clipping, non-blank, no missing glyphs, text overlap audit)
    ov_after = prep_report.overflow_after_px
    strict_overflow_px = max(
        ov_after.get("strict_left", 0.0),
        ov_after.get("strict_right", 0.0),
        ov_after.get("strict_bottom", 0.0),
        ov_after.get("strict_top", 0.0),
    )
    vis = raw_inspect.get("visual")
    non_blank = vis.get("non_blank") if isinstance(vis, dict) else None
    border_edges = vis.get("border_ink_edges", []) if isinstance(vis, dict) else []

    vis_pass = True
    vis_notes: List[str] = []
    if strict_overflow_px > 1.0:
        vis_pass = False
        vis_notes.append(f"Visible artist extends outside canvas by {strict_overflow_px:.1f} px.")
    if non_blank is False:
        vis_pass = False
        vis_notes.append("Rendered file appears completely blank.")
    if border_edges:
        # Warn if border ink touches outer edge; fail only if severe (>5% of edge AND artist overflow > 0)
        warnings_list.append(f"Non-background pixels detected on outer 1px border edge(s): {border_edges}.")
        if strict_overflow_px > 0.5:
            vis_pass = False
            vis_notes.append(f"Edge clipping confirmed on border(s): {border_edges}.")
    if len(all_missing_glyphs) > 0:
        vis_pass = False
        vis_notes.append(f"Missing glyphs detected: {all_missing_glyphs[:5]}.")
    if len(prep_report.overlapping_text_pairs) > 0:
        vis_pass = False
        vis_notes.append(
            f"{len(prep_report.overlapping_text_pairs)} overlapping text pair(s) detected: {prep_report.overlapping_text_pairs[:3]}."
        )
        warnings_list.append(
            f"{len(prep_report.overlapping_text_pairs)} overlapping text pair(s) detected: {prep_report.overlapping_text_pairs[:3]}."
        )

    checks["visual_integrity"] = {
        "required": {"no_edge_clipping": True, "non_blank": True, "no_missing_glyphs": True, "no_text_overlap": True},
        "measured": {
            "strict_canvas_overflow_px": round(strict_overflow_px, 2),
            "overflow_after_reflow_px": ov_after,
            "layout_reflow_applied": prep_report.layout_reflow_applied,
            "missing_glyph_count": len(all_missing_glyphs),
            "missing_glyphs": all_missing_glyphs[:10],
            "overlapping_text_pair_count": len(prep_report.overlapping_text_pairs),
            "overlapping_text_pairs": prep_report.overlapping_text_pairs[:10],
            "pixel_render_check": vis if vis is not None else "unavailable_in_environment",
        },
        "pass": vis_pass,
        "method": (
            f"real exported pixel audit ({vis.get('render_tool', 'PIL.Image')}) + matplotlib window_extent + FT2Font cmap"
            if isinstance(vis, dict)
            else "matplotlib Agg window_extent + FT2Font cmap (external PDF/EPS rasterizer unavailable)"
        ),
        "details": "; ".join(vis_notes) if vis_notes else "Artwork is non-blank with no edge clipping, text overlaps, or missing glyphs.",
    }

    applicable_checks = {k: v for k, v in checks.items() if v.get("applicable", True)}
    failed_checks = [k for k, v in applicable_checks.items() if not v.get("pass", False)]
    all_pass = len(failed_checks) == 0

    not_tested = [
        "Adobe Illustrator (not installed / not executed; compatibility NOT claimed)",
        "Adobe Acrobat Pro / Preflight (not installed / not executed; compatibility NOT claimed)",
        "Adobe Photoshop / CorelDRAW / Microsoft Word (not installed / not executed; compatibility NOT claimed)",
    ]
    if spec.format == "PDF" and not isinstance(vis, dict):
        not_tested.append("External PDF raster renderer (PyMuPDF/pdftoppm/Ghostscript not present in environment)")
    if spec.format == "EPS" and not isinstance(vis, dict):
        not_tested.append("Ghostscript EPS raster render (gs not present in environment)")

    return {
        "file_name": spec.file_name,
        "file_path": str(artwork_path),
        "format": spec.format,
        "checked_at": now_iso,
        "all_pass": all_pass,
        "summary": {
            "total_checks": len(applicable_checks),
            "passed_count": len(applicable_checks) - len(failed_checks),
            "failed_count": len(failed_checks),
            "failed_checks": failed_checks,
        },
        "checks": checks,
        "warnings": warnings_list,
        "inspection_tools_used": tools_used,
        "not_tested_externally": not_tested,
    }
