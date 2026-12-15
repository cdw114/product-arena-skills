#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
exporter.py — Deterministic scientific artwork exporter for TIFF, PDF, and EPS
with exact physical sizing, lossless TIFF compression, TrueType font embedding,
and genuine RGB / CMYK / Grayscale output (including pure-Python PDF/EPS
color-space conversion when Ghostscript is absent).
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
import warnings
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from spec_parser import ExportSpec, ensure_writable_mplconfigdir

ensure_writable_mplconfigdir()

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore[assignment]

try:
    import matplotlib.colors as mcolors
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
except ImportError:
    mcolors = None  # type: ignore[assignment]
    FigureCanvasAgg = None  # type: ignore[assignment]
    Figure = Any  # type: ignore[misc,assignment]

try:
    from PIL import ImageCms
    _HAS_IMAGECMS = True
except Exception:
    _HAS_IMAGECMS = False


@dataclass
class ExportMeta:
    output_path: str
    format: str
    color_conversion_method: str
    export_warnings: List[str] = field(default_factory=list)
    missing_glyph_events: List[Dict[str, Any]] = field(default_factory=list)
    tools_used: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


def rgb_float_to_cmyk(r: float, g: float, b: float) -> Tuple[float, float, float, float]:
    """GCR RGB [0,1] -> CMYK [0,1] so pure black (0,0,0) -> (0,0,0,1) pure K."""
    r = max(0.0, min(1.0, float(r)))
    g = max(0.0, min(1.0, float(g)))
    b = max(0.0, min(1.0, float(b)))
    k = 1.0 - max(r, g, b)
    if k >= 1.0 - 1e-9:
        return (0.0, 0.0, 0.0, 1.0)
    denom = 1.0 - k
    c = max(0.0, min(1.0, (1.0 - r - k) / denom))
    m = max(0.0, min(1.0, (1.0 - g - k) / denom))
    y = max(0.0, min(1.0, (1.0 - b - k) / denom))
    return (c, m, y, k)


def rgb_float_to_gray(r: float, g: float, b: float) -> float:
    return max(0.0, min(1.0, 0.299 * float(r) + 0.587 * float(g) + 0.114 * float(b)))


def rgb_uint8_array_to_cmyk(rgb: np.ndarray) -> np.ndarray:
    """Vectorized GCR RGB uint8 (..., 3) -> CMYK uint8 (..., 4)."""
    rf = rgb[..., 0].astype(np.float32) / 255.0
    gf = rgb[..., 1].astype(np.float32) / 255.0
    bf = rgb[..., 2].astype(np.float32) / 255.0
    maxc = np.maximum(np.maximum(rf, gf), bf)
    k = 1.0 - maxc
    denom = np.where(maxc > 1e-6, maxc, 1.0)
    c = np.where(maxc > 1e-6, (1.0 - rf - k) / denom, 0.0)
    m = np.where(maxc > 1e-6, (1.0 - gf - k) / denom, 0.0)
    y = np.where(maxc > 1e-6, (1.0 - bf - k) / denom, 0.0)
    out = np.stack([c, m, y, k], axis=-1)
    return np.clip(np.rint(out * 255.0), 0, 255).astype(np.uint8)


def rgb_uint8_array_to_gray(rgb: np.ndarray) -> np.ndarray:
    gray = 0.299 * rgb[..., 0].astype(np.float32) + 0.587 * rgb[..., 1].astype(np.float32) + 0.114 * rgb[..., 2].astype(np.float32)
    return np.clip(np.rint(gray), 0, 255).astype(np.uint8)


def _find_system_cmyk_icc() -> Optional[str]:
    candidates = [
        "/usr/share/color/icc/colord/FOGRA39L_coated.icc",
        "/usr/share/color/icc/ISOcoated_v2_300_eci.icc",
        "/usr/share/color/icc/ghostscript/default_cmyk.icc",
        "/usr/share/ghostscript/iccprofiles/default_cmyk.icc",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def _pil_compression_name(comp: str) -> str:
    return {
        "lzw": "tiff_lzw",
        "deflate": "tiff_adobe_deflate",
        "packbits": "packbits",
        "none": "raw",
        "jpeg": "tiff_jpeg",
    }.get(comp, "tiff_lzw")


def _export_tiff(fig: Figure, spec: ExportSpec, out_path: Path) -> ExportMeta:
    from artwork_prep import capture_matplotlib_glyph_issues

    dpi = float(spec.effective_render_dpi)
    fig.set_dpi(dpi)
    canvas = FigureCanvasAgg(fig)
    with capture_matplotlib_glyph_issues() as cap:
        canvas.draw()
    buf = np.asarray(canvas.buffer_rgba(), dtype=np.uint8)

    mode = spec.effective_color_mode
    meta = ExportMeta(
        output_path=str(out_path),
        format="TIFF",
        color_conversion_method="direct_agg_rgba",
        export_warnings=list(cap["warnings"]),
        missing_glyph_events=list(cap["missing_glyphs"]),
        tools_used=["matplotlib.FigureCanvasAgg", "PIL.Image"],
    )

    bg_rgb = tuple(int(round(c * 255)) for c in mcolors.to_rgb(spec.background_color))

    if mode == "RGBA" and not spec.should_flatten_transparency:
        pil_img = Image.fromarray(buf, mode="RGBA")
        meta.color_conversion_method = "direct_agg_rgba"
    else:
        # Alpha-composite onto opaque background
        alpha = buf[:, :, 3:4].astype(np.float32) / 255.0
        bg = np.array(bg_rgb, dtype=np.float32).reshape(1, 1, 3)
        rgb = np.clip(np.rint(alpha * buf[:, :, :3].astype(np.float32) + (1.0 - alpha) * bg), 0, 255).astype(np.uint8)

        if mode == "RGB":
            pil_img = Image.fromarray(rgb, mode="RGB")
            meta.color_conversion_method = "alpha_composite_to_rgb"
        elif mode == "GRAYSCALE":
            gray = rgb_uint8_array_to_gray(rgb)
            pil_img = Image.fromarray(gray, mode="L")
            meta.color_conversion_method = "bt601_luminance_grayscale"
        elif mode == "CMYK":
            cmyk_icc = _find_system_cmyk_icc() if _HAS_IMAGECMS else None
            if cmyk_icc and _HAS_IMAGECMS:
                try:
                    rgb_img = Image.fromarray(rgb, mode="RGB")
                    srgb_prof = ImageCms.createProfile("sRGB")
                    pil_img = ImageCms.profileToProfile(rgb_img, srgb_prof, cmyk_icc, outputMode="CMYK")
                    meta.color_conversion_method = f"icc_profile_to_cmyk ({Path(cmyk_icc).name})"
                    meta.tools_used.append("PIL.ImageCms")
                except Exception as exc:
                    cmyk_arr = rgb_uint8_array_to_cmyk(rgb)
                    pil_img = Image.fromarray(cmyk_arr, mode="CMYK")
                    meta.color_conversion_method = "gcr_mathematical_rgb_to_cmyk"
                    meta.notes.append(f"ICC CMYK conversion failed ({exc}); used GCR conversion.")
            else:
                cmyk_arr = rgb_uint8_array_to_cmyk(rgb)
                pil_img = Image.fromarray(cmyk_arr, mode="CMYK")
                meta.color_conversion_method = "gcr_mathematical_rgb_to_cmyk"
                meta.notes.append("No system CMYK ICC profile found; converted via GCR RGB->CMYK (pure black -> 100% K).")
        else:
            pil_img = Image.fromarray(rgb, mode="RGB")
            meta.color_conversion_method = f"fallback_rgb_for_unrecognized_{mode}"

    save_kwargs: Dict[str, Any] = {
        "format": "TIFF",
        "dpi": (dpi, dpi),
        "compression": _pil_compression_name(spec.effective_tiff_compression),
    }

    if mode == "RGB" and spec.icc_profile and spec.icc_profile.lower() == "srgb" and _HAS_IMAGECMS:
        try:
            srgb_bytes = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            save_kwargs["icc_profile"] = srgb_bytes
            meta.tools_used.append("PIL.ImageCms(sRGB)")
        except Exception:
            pass

    pil_img.save(str(out_path), **save_kwargs)

    # If file exceeds max_file_size_bytes and lossless compression choice is flexible, try deflate
    if (
        spec.max_file_size_bytes is not None
        and out_path.stat().st_size > spec.max_file_size_bytes
        and (not spec.compression_specified or spec.compression == "lossless" or (spec.compression_allowed and "deflate" in spec.compression_allowed))
        and save_kwargs["compression"] != "tiff_adobe_deflate"
    ):
        alt_kwargs = dict(save_kwargs)
        alt_kwargs["compression"] = "tiff_adobe_deflate"
        buf_io = io.BytesIO()
        pil_img.save(buf_io, **alt_kwargs)
        if len(buf_io.getvalue()) < out_path.stat().st_size:
            out_path.write_bytes(buf_io.getvalue())
            meta.notes.append("Switched lossless TIFF compression to Adobe Deflate to reduce file size within limit.")

    return meta


# ---------------------------------------------------------------------------
# Pure-Python PDF literal string & stream helpers for CMYK / Grayscale PDF
# ---------------------------------------------------------------------------

def _decode_pdf_literal_string(raw: bytes) -> bytes:
    """Decode bytes inside a PDF (...) literal string (excluding outer parens)."""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if b == 0x5C and i + 1 < n:  # backslash
            nxt = raw[i + 1]
            if nxt == ord("n"):
                out.append(0x0A); i += 2
            elif nxt == ord("r"):
                out.append(0x0D); i += 2
            elif nxt == ord("t"):
                out.append(0x09); i += 2
            elif nxt == ord("b"):
                out.append(0x08); i += 2
            elif nxt == ord("f"):
                out.append(0x0C); i += 2
            elif nxt in (ord("("), ord(")"), ord("\\")):
                out.append(nxt); i += 2
            elif nxt == 0x0D:
                i += 3 if (i + 2 < n and raw[i + 2] == 0x0A) else 2
            elif nxt == 0x0A:
                i += 2
            elif 0x30 <= nxt <= 0x37:  # octal 1-3 digits
                j = i + 1
                digits = bytearray()
                while j < n and len(digits) < 3 and 0x30 <= raw[j] <= 0x37:
                    digits.append(raw[j])
                    j += 1
                out.append(int(digits.decode("ascii"), 8) & 0xFF)
                i = j
            else:
                out.append(nxt); i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


def _find_balanced_pdf_literal(data: bytes, open_paren_idx: int) -> int:
    """Return index of matching ')' for PDF literal string starting at open_paren_idx."""
    depth = 0
    i = open_paren_idx
    n = len(data)
    while i < n:
        b = data[i]
        if b == 0x5C:  # backslash escape
            i += 2
            continue
        if b == 0x28:  # '('
            depth += 1
        elif b == 0x29:  # ')'
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


_PDF_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
_RE_PDF_RG = re.compile(rf"(?<![\w.])({_PDF_NUM})\s+({_PDF_NUM})\s+({_PDF_NUM})\s+(rg|RG)(?![\w])")
_RE_PDF_G = re.compile(rf"(?<![\w.])({_PDF_NUM})\s+(g|G)(?![\w])")


def _replace_pdf_stream_length(dict_bytes: bytes, new_len: int) -> bytes:
    """Update either indirect (/Length N 0 R) or direct (/Length N) stream length."""
    new_tok = f"/Length {new_len}".encode("ascii")
    out, count = re.subn(rb"/Length\s+\d+\s+\d+\s+R", new_tok, dict_bytes)
    if count == 0:
        out, count = re.subn(rb"/Length\s+\d+", new_tok, dict_bytes)
    if count == 0:
        out = re.sub(rb">>\s*$", new_tok + b" >>", dict_bytes)
    return out


def _mask_pdf_strings(text: str) -> Tuple[str, List[str]]:
    """Lexically mask PDF literal strings (with balanced nested parens and escapes),
    hex strings <...> (not dictionary delimiters << / >>), and % comments."""
    placeholders: List[str] = []
    out: List[str] = []
    i = 0
    n = len(text)
    raw_bytes = text.encode("latin1")

    while i < n:
        ch = text[i]
        if ch == "(":
            end_idx = _find_balanced_pdf_literal(raw_bytes, i)
            if end_idx >= i:
                idx = len(placeholders)
                placeholders.append(text[i : end_idx + 1])
                out.append(f"\x00STR{idx}\x00")
                i = end_idx + 1
                continue
        elif ch == "<":
            if i + 1 < n and text[i + 1] == "<":
                out.append("<<")
                i += 2
                continue
            end_idx = text.find(">", i + 1)
            if end_idx > i:
                inner = text[i + 1 : end_idx]
                if all(c in "0123456789abcdefABCDEF \t\r\n" for c in inner):
                    idx = len(placeholders)
                    placeholders.append(text[i : end_idx + 1])
                    out.append(f"\x00STR{idx}\x00")
                    i = end_idx + 1
                    continue
        elif ch == "%":
            end_idx = text.find("\n", i)
            if end_idx < 0:
                end_idx = n
            idx = len(placeholders)
            placeholders.append(text[i:end_idx])
            out.append(f"\x00STR{idx}\x00")
            i = end_idx
            continue
        out.append(ch)
        i += 1

    return "".join(out), placeholders


def _rewrite_pdf_content_stream(stream_bytes: bytes, target_mode: str) -> bytes:
    """Rewrite PDF content stream color operators to DeviceCMYK or DeviceGray,
    preserving literal strings (including balanced nested parentheses), hex strings
    <...>, and % comments untouched."""
    text = stream_bytes.decode("latin1")
    masked, placeholders = _mask_pdf_strings(text)

    if target_mode == "CMYK":
        masked = re.sub(r"/DeviceRGB\s+CS\b", "/DeviceCMYK CS", masked)
        masked = re.sub(r"/DeviceRGB\s+cs\b", "/DeviceCMYK cs", masked)
        masked = re.sub(r"/DeviceGray\s+CS\b", "/DeviceCMYK CS", masked)
        masked = re.sub(r"/DeviceGray\s+cs\b", "/DeviceCMYK cs", masked)

        def _repl_rg(m: re.Match) -> str:
            c, mm, y, k = rgb_float_to_cmyk(float(m.group(1)), float(m.group(2)), float(m.group(3)))
            op = "k" if m.group(4) == "rg" else "K"
            return f"{c:.6g} {mm:.6g} {y:.6g} {k:.6g} {op}"

        def _repl_g(m: re.Match) -> str:
            v = max(0.0, min(1.0, float(m.group(1))))
            k = 1.0 - v
            op = "k" if m.group(2) == "g" else "K"
            return f"0 0 0 {k:.6g} {op}"

        masked = _RE_PDF_RG.sub(_repl_rg, masked)
        masked = _RE_PDF_G.sub(_repl_g, masked)

    elif target_mode == "GRAYSCALE":
        masked = re.sub(r"/DeviceRGB\s+CS\b", "/DeviceGray CS", masked)
        masked = re.sub(r"/DeviceRGB\s+cs\b", "/DeviceGray cs", masked)

        def _repl_rg_gray(m: re.Match) -> str:
            y = rgb_float_to_gray(float(m.group(1)), float(m.group(2)), float(m.group(3)))
            op = "g" if m.group(4) == "rg" else "G"
            return f"{y:.6g} {op}"

        masked = _RE_PDF_RG.sub(_repl_rg_gray, masked)

    if placeholders:
        masked = re.sub(r"\x00STR(\d+)\x00", lambda m: placeholders[int(m.group(1))], masked)

    return masked.encode("latin1")


def _rewrite_pdf_indexed_palette(dict_bytes: bytes, target_mode: str) -> bytes:
    """Convert [ /Indexed /DeviceRGB N (rgb_palette) ] or <hex> inside an Image dict."""
    m = re.search(rb"\[\s*/Indexed\s*/DeviceRGB\s+(\d+)\s*", dict_bytes)
    if not m:
        return dict_bytes
    start_after = m.end()
    if start_after >= len(dict_bytes):
        return dict_bytes

    if dict_bytes[start_after] == 0x28:  # '(' literal string
        end_idx = _find_balanced_pdf_literal(dict_bytes, start_after)
        if end_idx < 0:
            return dict_bytes
        pal_raw = _decode_pdf_literal_string(dict_bytes[start_after + 1 : end_idx])
        rest_start = end_idx + 1
    elif dict_bytes[start_after] == 0x3C:  # '<' hex string
        end_idx = dict_bytes.find(b">", start_after + 1)
        if end_idx < 0:
            return dict_bytes
        hex_str = re.sub(rb"\s+", b"", dict_bytes[start_after + 1 : end_idx])
        if len(hex_str) % 2 == 1:
            hex_str += b"0"
        pal_raw = bytes.fromhex(hex_str.decode("ascii"))
        rest_start = end_idx + 1
    else:
        return dict_bytes

    if len(pal_raw) < 3 or len(pal_raw) % 3 != 0:
        return dict_bytes

    rgb_arr = np.frombuffer(pal_raw, dtype=np.uint8).reshape(-1, 3)
    if target_mode == "CMYK":
        new_pal = rgb_uint8_array_to_cmyk(rgb_arr).tobytes()
        new_cs = b"/DeviceCMYK"
    elif target_mode == "GRAYSCALE":
        new_pal = rgb_uint8_array_to_gray(rgb_arr).tobytes()
        new_cs = b"/DeviceGray"
    else:
        return dict_bytes

    hex_pal = b"<" + new_pal.hex().encode("ascii") + b">"
    replacement = b"[ /Indexed " + new_cs + b" " + m.group(1) + b" " + hex_pal
    return dict_bytes[: m.start()] + replacement + dict_bytes[rest_start:]


def _convert_pdf_colorspace_pure_python(pdf_path: Path, target_mode: str) -> None:
    """
    Pure-Python PDF rewriter converting DeviceRGB/DeviceGray content streams and
    Image XObjects to DeviceCMYK or DeviceGray, preserving all vectors, fonts,
    and rebuilding a valid xref table.
    """
    data = pdf_path.read_bytes()
    header_m = re.match(rb"%PDF-\d+\.\d+[^\n]*\n(?:%[^\n]*\n)?", data)
    header = header_m.group(0) if header_m else b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"

    # Extract Root and Info refs from trailer
    root_m = re.search(rb"/Root\s+(\d+\s+\d+\s+R)", data)
    info_m = re.search(rb"/Info\s+(\d+\s+\d+\s+R)", data)
    if not root_m:
        raise RuntimeError("Cannot locate PDF /Root trailer reference for pure-Python conversion.")

    # Parse all indirect objects (N 0 obj ... endobj)
    obj_pattern = re.compile(rb"(\d+)\s+(\d+)\s+obj\b(.*?)\bendobj\b", re.S)
    objects: Dict[int, Tuple[int, bytes]] = {}
    for m in obj_pattern.finditer(data):
        obj_num = int(m.group(1))
        gen_num = int(m.group(2))
        body = m.group(3)
        objects[obj_num] = (gen_num, body)

    if not objects:
        raise RuntimeError("No PDF indirect objects parsed for pure-Python conversion.")

    for obj_num, (gen_num, body) in list(objects.items()):
        sm = re.search(rb"\bstream\r?\n", body)
        em = re.search(rb"\r?\nendstream\b", body)
        if sm and em and em.start() >= sm.end():
            dict_part = body[: sm.start()]
            raw_stream = body[sm.end() : em.start()]
            tail_part = body[em.end() :]

            is_flate = b"/FlateDecode" in dict_part
            is_image = b"/Subtype /Image" in dict_part or b"/Subtype/Image" in dict_part
            is_font_or_meta = any(
                k in dict_part
                for k in (b"/Length1", b"/Subtype /Type1C", b"/Subtype /CIDFontType0C", b"/Type /Metadata", b"/Type /ObjStm", b"/Type /XRef")
            )

            if is_font_or_meta:
                continue

            if is_image:
                # Handle Indexed RGB image palette or direct DeviceRGB/DeviceGray image stream
                if re.search(rb"/Indexed\s*/DeviceRGB\b", dict_part):
                    new_dict = _rewrite_pdf_indexed_palette(dict_part, target_mode)
                    objects[obj_num] = (gen_num, new_dict + body[sm.start() :])
                    continue

                if re.search(rb"/ColorSpace\s*/DeviceRGB\b", dict_part) and (not b"/Filter" in dict_part or is_flate):
                    try:
                        dec = zlib.decompress(raw_stream) if is_flate else raw_stream
                        if len(dec) % 3 == 0:
                            rgb_arr = np.frombuffer(dec, dtype=np.uint8).reshape(-1, 3)
                            if target_mode == "CMYK":
                                conv = rgb_uint8_array_to_cmyk(rgb_arr).tobytes()
                                new_cs = b"/ColorSpace /DeviceCMYK"
                            else:
                                conv = rgb_uint8_array_to_gray(rgb_arr).tobytes()
                                new_cs = b"/ColorSpace /DeviceGray"
                            new_raw = zlib.compress(conv) if is_flate else conv
                            new_dict = re.sub(rb"/ColorSpace\s*/DeviceRGB\b", new_cs, dict_part)
                            new_dict = _replace_pdf_stream_length(new_dict, len(new_raw))
                            objects[obj_num] = (gen_num, new_dict + b"stream\n" + new_raw + b"\nendstream" + tail_part)
                    except Exception:
                        pass
                elif target_mode == "CMYK" and re.search(rb"/ColorSpace\s*/DeviceGray\b", dict_part) and (not b"/Filter" in dict_part or is_flate):
                    # Convert DeviceGray image to pure-K CMYK image (skip SMask images!)
                    if b"/ImageMask true" not in dict_part:
                        try:
                            dec = zlib.decompress(raw_stream) if is_flate else raw_stream
                            gray_arr = np.frombuffer(dec, dtype=np.uint8)
                            cmyk_arr = np.zeros((gray_arr.size, 4), dtype=np.uint8)
                            cmyk_arr[:, 3] = 255 - gray_arr
                            conv = cmyk_arr.tobytes()
                            new_raw = zlib.compress(conv) if is_flate else conv
                            new_dict = re.sub(rb"/ColorSpace\s*/DeviceGray\b", b"/ColorSpace /DeviceCMYK", dict_part)
                            new_dict = _replace_pdf_stream_length(new_dict, len(new_raw))
                            objects[obj_num] = (gen_num, new_dict + b"stream\n" + new_raw + b"\nendstream" + tail_part)
                        except Exception:
                            pass
                continue

            # Regular content stream (or Form XObject stream)
            if not b"/Filter" in dict_part or is_flate:
                try:
                    dec = zlib.decompress(raw_stream) if is_flate else raw_stream
                except Exception:
                    continue
                # Skip ToUnicode CMap streams
                if b"begincmap" in dec or b"begincodespacerange" in dec:
                    continue
                if any(tok in dec for tok in (b"rg", b"RG", b"DeviceRGB", b" g\n", b" G\n", b" g ", b" G ")):
                    new_dec = _rewrite_pdf_content_stream(dec, target_mode)
                    if new_dec != dec:
                        new_raw = zlib.compress(new_dec) if is_flate else new_dec
                        new_dict = _replace_pdf_stream_length(dict_part, len(new_raw))
                        objects[obj_num] = (gen_num, new_dict + b"stream\n" + new_raw + b"\nendstream" + tail_part)
        else:
            # Non-stream object: check if /ColorSpace /DeviceRGB appears in Shading or Group dicts
            if target_mode == "CMYK" and b"/DeviceRGB" in body and b"/Indexed" not in body:
                new_body = body.replace(b"/DeviceRGB", b"/DeviceCMYK")
                objects[obj_num] = (gen_num, new_body)
            elif target_mode == "GRAYSCALE" and b"/DeviceRGB" in body and b"/Indexed" not in body:
                new_body = body.replace(b"/DeviceRGB", b"/DeviceGray")
                objects[obj_num] = (gen_num, new_body)

    # Rebuild PDF bytes with fresh exact xref table
    max_id = max(objects.keys())
    out = bytearray(header)
    offsets: Dict[int, int] = {}
    for oid in range(1, max_id + 1):
        if oid in objects:
            gen_num, body = objects[oid]
            offsets[oid] = len(out)
            out.extend(f"{oid} {gen_num} obj".encode("ascii"))
            out.extend(body)
            out.extend(b"endobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {max_id + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for oid in range(1, max_id + 1):
        if oid in offsets:
            out.extend(f"{offsets[oid]:010d} 00000 n \n".encode("ascii"))
        else:
            out.extend(b"0000000000 65535 f \n")

    trailer_parts = [f"/Size {max_id + 1}".encode("ascii"), b"/Root " + root_m.group(1)]
    if info_m:
        trailer_parts.append(b"/Info " + info_m.group(1))
    out.extend(b"trailer\n<< " + b" ".join(trailer_parts) + b" >>\n")
    out.extend(f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    pdf_path.write_bytes(bytes(out))


def _export_pdf(fig: Figure, spec: ExportSpec, out_path: Path) -> ExportMeta:
    from artwork_prep import capture_matplotlib_glyph_issues

    meta = ExportMeta(
        output_path=str(out_path),
        format="PDF",
        color_conversion_method="matplotlib_pdf_devicergb",
        tools_used=["matplotlib.backends.backend_pdf"],
    )

    with capture_matplotlib_glyph_issues() as cap:
        fig.savefig(
            str(out_path),
            format="pdf",
            dpi=spec.effective_render_dpi,
            transparent=not spec.should_flatten_transparency,
            facecolor=fig.get_facecolor(),
            edgecolor="none",
        )
    meta.export_warnings.extend(cap["warnings"])
    meta.missing_glyph_events.extend(cap["missing_glyphs"])

    gs_bin = shutil.which("gs")
    mode = spec.effective_color_mode

    # Optional Ghostscript font outlining if explicitly requested
    if spec.outline_fonts:
        if gs_bin:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tmp_pdf = Path(tf.name)
            try:
                cmd = [
                    gs_bin, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
                    "-sDEVICE=pdfwrite", "-dNoOutputFonts",
                    f"-sOutputFile={tmp_pdf}", str(out_path),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                if proc.returncode == 0 and tmp_pdf.stat().st_size > 0:
                    shutil.move(str(tmp_pdf), str(out_path))
                    meta.tools_used.append("gs(NoOutputFonts)")
                else:
                    meta.notes.append(f"Ghostscript font outlining failed: {proc.stderr.strip()[:200]}")
            finally:
                if tmp_pdf.exists():
                    tmp_pdf.unlink(missing_ok=True)
        else:
            meta.notes.append("outline_fonts requested, but Ghostscript (gs) is not installed; kept embedded TrueType fonts.")

    if mode in ("CMYK", "GRAYSCALE"):
        converted = False
        if gs_bin:
            strategy = "CMYK" if mode == "CMYK" else "Gray"
            model = "/DeviceCMYK" if mode == "CMYK" else "/DeviceGray"
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tmp_pdf = Path(tf.name)
            try:
                cmd = [
                    gs_bin, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
                    "-sDEVICE=pdfwrite",
                    f"-sColorConversionStrategy={strategy}",
                    f"-dProcessColorModel={model}",
                    "-dEmbedAllFonts=true",
                    "-dSubsetFonts=true",
                    f"-sOutputFile={tmp_pdf}", str(out_path),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                if proc.returncode == 0 and tmp_pdf.stat().st_size > 0:
                    shutil.move(str(tmp_pdf), str(out_path))
                    meta.color_conversion_method = f"ghostscript_pdfwrite_{strategy.lower()}"
                    meta.tools_used.append(f"gs(pdfwrite:{strategy})")
                    converted = True
            except Exception as exc:
                meta.notes.append(f"Ghostscript color conversion failed ({exc}); falling back to pure-Python PDF rewriter.")
            finally:
                if tmp_pdf.exists():
                    tmp_pdf.unlink(missing_ok=True)

        if not converted:
            _convert_pdf_colorspace_pure_python(out_path, mode)
            meta.color_conversion_method = f"pure_python_pdf_stream_to_{mode.lower()}"
            meta.tools_used.append("pure_python_pdf_colorspace_rewriter")

    return meta


# ---------------------------------------------------------------------------
# Pure-Python EPS color space converter
# ---------------------------------------------------------------------------

_RE_EPS_RGB = re.compile(rf"(?<![\w.])({_PDF_NUM})[ \t]+({_PDF_NUM})[ \t]+({_PDF_NUM})[ \t]+setrgbcolor\b")
_RE_EPS_GRAY = re.compile(rf"(?<![\w.])({_PDF_NUM})[ \t]+setgray\b")
_RE_EPS_IMG_DIMS = re.compile(r"^\s*(\d+)\s+(\d+)\s+8\s+\[")


def _convert_eps_colorspace_pure_python(eps_path: Path, target_mode: str) -> None:
    text = eps_path.read_text(encoding="latin1")
    marker = "%%EndProlog"
    idx = text.find(marker)
    if idx >= 0:
        prolog = text[: idx + len(marker)]
        body = text[idx + len(marker) :]
    else:
        prolog = ""
        body = text

    def _rgb_to_cmyk_ps(m: re.Match) -> str:
        c, mm, y, k = rgb_float_to_cmyk(float(m.group(1)), float(m.group(2)), float(m.group(3)))
        return f"{c:.6g} {mm:.6g} {y:.6g} {k:.6g} setcmykcolor"

    def _gray_to_cmyk_ps(m: re.Match) -> str:
        v = max(0.0, min(1.0, float(m.group(1))))
        return f"0 0 0 {1.0 - v:.6g} setcmykcolor"

    def _rgb_to_gray_ps(m: re.Match) -> str:
        y = rgb_float_to_gray(float(m.group(1)), float(m.group(2)), float(m.group(3)))
        return f"{y:.6g} setgray"

    # Linear-time line-by-line transform that cleanly converts colorimage hex blocks
    # and never runs regexes over multi-megabyte hex pixel payloads.
    lines = body.splitlines(keepends=True)
    out_lines: List[str] = []
    i = 0
    n = len(lines)
    pending_img_dims: Optional[Tuple[int, int]] = None
    last_datastring_out_idx: Optional[int] = None

    while i < n:
        ln = lines[i]
        stripped = ln.strip()

        if stripped.startswith("/DataString "):
            last_datastring_out_idx = len(out_lines)
            out_lines.append(ln)
            i += 1
            continue

        dm = _RE_EPS_IMG_DIMS.match(stripped)
        if dm:
            pending_img_dims = (int(dm.group(1)), int(dm.group(2)))
            out_lines.append(ln)
            i += 1
            continue

        if "false 3 colorimage" in stripped and pending_img_dims is not None:
            w, h = pending_img_dims
            pending_img_dims = None
            expected_hex = w * h * 3 * 2
            # Update DataString buffer size & operator line
            if last_datastring_out_idx is not None:
                if target_mode == "CMYK":
                    out_lines[last_datastring_out_idx] = re.sub(
                        r"/DataString\s+\d+\s+string\s+def",
                        f"/DataString {w * 4} string def",
                        out_lines[last_datastring_out_idx],
                    )
                elif target_mode == "GRAYSCALE":
                    out_lines[last_datastring_out_idx] = re.sub(
                        r"/DataString\s+\d+\s+string\s+def",
                        f"/DataString {w} string def",
                        out_lines[last_datastring_out_idx],
                    )
            if target_mode == "CMYK":
                out_lines.append(ln.replace("false 3 colorimage", "false 4 colorimage"))
            elif target_mode == "GRAYSCALE":
                out_lines.append(ln.replace("false 3 colorimage", "image"))
            else:
                out_lines.append(ln)

            # Consume exact hex payload lines following colorimage
            i += 1
            hex_parts: List[str] = []
            collected = 0
            start_i = i
            while i < n and collected < expected_hex:
                h_clean = lines[i].strip()
                if h_clean and all(ch in "0123456789abcdefABCDEF" for ch in h_clean):
                    hex_parts.append(h_clean)
                    collected += len(h_clean)
                    i += 1
                else:
                    break
            full_hex = "".join(hex_parts)
            if len(full_hex) == expected_hex:
                rgb_bytes = bytes.fromhex(full_hex)
                rgb_arr = np.frombuffer(rgb_bytes, dtype=np.uint8).reshape(-1, 3)
                if target_mode == "CMYK":
                    conv_hex = rgb_uint8_array_to_cmyk(rgb_arr).tobytes().hex()
                else:
                    conv_hex = rgb_uint8_array_to_gray(rgb_arr).tobytes().hex()
                for pos in range(0, len(conv_hex), 128):
                    out_lines.append(conv_hex[pos : pos + 128] + "\n")
            else:
                # Fallback: preserve original lines untouched if count didn't match
                out_lines.extend(lines[start_i:i])
            continue

        # Convert regular PostScript vector color lines
        if target_mode == "CMYK":
            if "setrgbcolor" in ln:
                ln = _RE_EPS_RGB.sub(_rgb_to_cmyk_ps, ln)
            if "setgray" in ln:
                ln = _RE_EPS_GRAY.sub(_gray_to_cmyk_ps, ln)
        elif target_mode == "GRAYSCALE":
            if "setrgbcolor" in ln:
                ln = _RE_EPS_RGB.sub(_rgb_to_gray_ps, ln)

        out_lines.append(ln)
        i += 1

    eps_path.write_text(prolog + "".join(out_lines), encoding="latin1")


def _export_eps(fig: Figure, spec: ExportSpec, out_path: Path) -> ExportMeta:
    from artwork_prep import capture_matplotlib_glyph_issues

    meta = ExportMeta(
        output_path=str(out_path),
        format="EPS",
        color_conversion_method="matplotlib_ps_rgb",
        tools_used=["matplotlib.backends.backend_ps"],
    )

    with capture_matplotlib_glyph_issues() as cap:
        fig.savefig(
            str(out_path),
            format="eps",
            dpi=spec.effective_render_dpi,
            facecolor=fig.get_facecolor(),
            edgecolor="none",
        )
    meta.export_warnings.extend(cap["warnings"])
    meta.missing_glyph_events.extend(cap["missing_glyphs"])

    mode = spec.effective_color_mode
    if mode in ("CMYK", "GRAYSCALE"):
        _convert_eps_colorspace_pure_python(out_path, mode)
        meta.color_conversion_method = f"pure_python_eps_to_{mode.lower()}"
        meta.tools_used.append("pure_python_eps_colorspace_rewriter")

    return meta


def export_figure(fig: Figure, spec: ExportSpec, out_dir: Path) -> ExportMeta:
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / spec.file_name
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if spec.format == "TIFF":
        return _export_tiff(fig, spec, out_path)
    if spec.format == "PDF":
        return _export_pdf(fig, spec, out_path)
    if spec.format == "EPS":
        return _export_eps(fig, spec, out_path)
    raise ValueError(f"Unsupported export format: {spec.format}")
