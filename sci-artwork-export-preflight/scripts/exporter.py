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


def _find_gs_binary() -> Optional[str]:
    for cand in ("gs", "gswin64c", "gswin32c"):
        found = shutil.which(cand)
        if found:
            return found
    return None


def _parse_pdf_indirect_objects(data: bytes) -> Dict[int, Tuple[int, bytes]]:
    """Stream-aware indirect object parser (avoids splitting binary FontFile2/Image streams
    that accidentally contain 'endobj' or 'endstream' bytes)."""
    objects: Dict[int, Tuple[int, bytes]] = {}
    hdr_re = re.compile(rb"(?:^|[\r\n])(\d+)\s+(\d+)\s+obj\b")
    pos = 0
    n = len(data)
    while pos < n:
        m = hdr_re.search(data, pos)
        if not m:
            break
        oid = int(m.group(1))
        gen = int(m.group(2))
        body_start = m.end()
        # Look for either 'stream' or 'endobj' next
        sm = re.search(rb"\bstream(?:\r\n|\n|\r)", data[body_start : min(n, body_start + 8192)])
        em_obj = re.search(rb"\bendobj\b", data[body_start : min(n, body_start + 8192)])
        if sm and (em_obj is None or sm.start() < em_obj.start()):
            dict_slice = data[body_start : body_start + sm.start()]
            stream_data_start = body_start + sm.end()
            # Try direct integer /Length first (not indirect 'N 0 R')
            len_m = re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R\b)", dict_slice)
            body_end = -1
            if len_m:
                slen = int(len_m.group(1))
                after_stream = stream_data_start + slen
                end_m = re.search(rb"\s*endstream\s*endobj\b", data[after_stream : min(n, after_stream + 64)])
                if end_m:
                    body_end = after_stream + end_m.end() - len(b"endobj")
                    pos = after_stream + end_m.end()
            if body_end < 0:
                end_m = re.search(rb"(?:\r\n|\n|\r)?endstream\s*endobj\b", data[stream_data_start:])
                if not end_m:
                    break
                body_end = stream_data_start + end_m.end() - len(b"endobj")
                pos = stream_data_start + end_m.end()
            objects[oid] = (gen, data[body_start:body_end])
        else:
            end_m = re.search(rb"\bendobj\b", data[body_start:])
            if not end_m:
                break
            body_end = body_start + end_m.start()
            objects[oid] = (gen, data[body_start:body_end])
            pos = body_start + end_m.end()
    return objects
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


def _rewrite_cs_scn_sequences(masked: str, target_mode: str) -> str:
    """Safely rewrite /DeviceRGB|/DeviceGray cs/CS together with matching sc/scn/SC/SCN operands."""
    num_pat = rf"^{_PDF_NUM}$"
    num_re = re.compile(num_pat)
    tok_re = re.compile(r"\x00STR\d+\x00|/[^\s/<>\[\]()%]+|[^\s/<>\[\]()%]+|<<|>>|\[|\]")
    parts: List[str] = []
    pos = 0
    stroke_cs: Optional[str] = None
    fill_cs: Optional[str] = None
    # Track pending operands as (start_idx, end_idx, token_str)
    operands: List[Tuple[int, int, str]] = []
    replacements: List[Tuple[int, int, str]] = []

    for m in tok_re.finditer(masked):
        tok = m.group(0)
        s_idx, e_idx = m.start(), m.end()
        if tok in ("CS", "cs"):
            if operands:
                cs_s, cs_e, cs_tok = operands[-1]
                new_cs = None
                if target_mode == "CMYK" and cs_tok in ("/DeviceRGB", "/DeviceGray"):
                    new_cs = "/DeviceCMYK"
                elif target_mode == "GRAYSCALE" and cs_tok == "/DeviceRGB":
                    new_cs = "/DeviceGray"
                elif target_mode == "RGB" and cs_tok == "/DeviceGray":
                    new_cs = "/DeviceRGB"
                if tok == "CS":
                    stroke_cs = cs_tok if new_cs else None
                else:
                    fill_cs = cs_tok if new_cs else None
                if new_cs:
                    replacements.append((cs_s, cs_e, new_cs))
            operands.clear()
        elif tok in ("SC", "SCN", "sc", "scn"):
            active = stroke_cs if tok in ("SC", "SCN") else fill_cs
            if active == "/DeviceRGB" and len(operands) >= 3:
                o3 = operands[-3:]
                if all(num_re.match(x[2]) for x in o3):
                    r, g, b = float(o3[0][2]), float(o3[1][2]), float(o3[2][2])
                    if target_mode == "CMYK":
                        c, mm, y, k = rgb_float_to_cmyk(r, g, b)
                        replacements.append((o3[0][0], o3[2][1], f"{c:.6g} {mm:.6g} {y:.6g} {k:.6g}"))
                    elif target_mode == "GRAYSCALE":
                        y = rgb_float_to_gray(r, g, b)
                        replacements.append((o3[0][0], o3[2][1], f"{y:.6g}"))
            elif active == "/DeviceGray" and len(operands) >= 1:
                o1 = operands[-1]
                if num_re.match(o1[2]):
                    v = max(0.0, min(1.0, float(o1[2])))
                    if target_mode == "CMYK":
                        replacements.append((o1[0], o1[1], f"0 0 0 {1.0 - v:.6g}"))
                    elif target_mode == "RGB":
                        replacements.append((o1[0], o1[1], f"{v:.6g} {v:.6g} {v:.6g}"))
            operands.clear()
        elif tok in ("rg", "RG", "k", "K", "g", "G"):
            if tok in ("RG", "K", "G"):
                stroke_cs = None
            else:
                fill_cs = None
            operands.clear()
        elif tok in ("q", "Q", "S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n", "BT", "ET", "Do", "cm", "w", "gs", "m", "l", "c", "re", "h", "W", "W*", "Tj", "TJ", "Tf", "Tm", "Td"):
            operands.clear()
        else:
            operands.append((s_idx, e_idx, tok))

    if not replacements:
        return masked
    replacements.sort(key=lambda r: r[0])
    for rs, re_i, rep in replacements:
        if rs < pos:
            continue
        parts.append(masked[pos:rs])
        parts.append(rep)
        pos = re_i
    parts.append(masked[pos:])
    return "".join(parts)


def _rewrite_pdf_content_stream(stream_bytes: bytes, target_mode: str) -> bytes:
    """Rewrite PDF content stream color operators to DeviceCMYK, DeviceGray, or DeviceRGB,
    preserving literal strings (balanced nested parentheses), hex strings <...>, and % comments."""
    text = stream_bytes.decode("latin1")
    masked, placeholders = _mask_pdf_strings(text)

    if any(tok in masked for tok in ("/DeviceRGB", "/DeviceGray")):
        masked = _rewrite_cs_scn_sequences(masked, target_mode)

    if target_mode == "CMYK":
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
        def _repl_rg_gray(m: re.Match) -> str:
            y = rgb_float_to_gray(float(m.group(1)), float(m.group(2)), float(m.group(3)))
            op = "g" if m.group(4) == "rg" else "G"
            return f"{y:.6g} {op}"

        masked = _RE_PDF_RG.sub(_repl_rg_gray, masked)

    elif target_mode == "RGB":
        def _repl_g_rgb(m: re.Match) -> str:
            v = max(0.0, min(1.0, float(m.group(1))))
            op = "rg" if m.group(2) == "g" else "RG"
            return f"{v:.6g} {v:.6g} {v:.6g} {op}"

        masked = _RE_PDF_G.sub(_repl_g_rgb, masked)

    if placeholders:
        masked = re.sub(r"\x00STR(\d+)\x00", lambda m: placeholders[int(m.group(1))], masked)

    return masked.encode("latin1")


def _convert_pdf_shading4_stream(
    dict_part: bytes,
    raw_stream: bytes,
    is_flate: bool,
    target_mode: str,
) -> Optional[Tuple[bytes, bytes]]:
    """Convert matplotlib /ShadingType 4 (Gouraud RGB triangle mesh) stream to CMYK or Grayscale."""
    if target_mode not in ("CMYK", "GRAYSCALE"):
        return None
    if not re.search(rb"/ShadingType\s+4\b", dict_part):
        return None
    if not re.search(rb"/ColorSpace\s*/DeviceRGB\b", dict_part):
        return None
    if not _is_single_flate_or_unfiltered(dict_part):
        return None
    bpf = _re_pdf_int(dict_part, rb"/BitsPerFlag\s+(\d+)", 0)
    bpc_coord = _re_pdf_int(dict_part, rb"/BitsPerCoordinate\s+(\d+)", 0)
    bpc_col = _re_pdf_int(dict_part, rb"/BitsPerComponent\s+(\d+)", 0)
    if bpf != 8 or bpc_coord != 32 or bpc_col != 8:
        return None
    dec = zlib.decompress(raw_stream) if is_flate else raw_stream
    # Each vertex: 1B flag + 4B x + 4B y + 3B RGB = 12 bytes
    if len(dec) == 0 or len(dec) % 12 != 0:
        return None
    arr = np.frombuffer(dec, dtype=np.uint8).reshape(-1, 12)
    head9 = arr[:, :9]
    rgb = arr[:, 9:12]
    if target_mode == "CMYK":
        conv_col = rgb_uint8_array_to_cmyk(rgb)
        new_cs = b"/ColorSpace /DeviceCMYK"
        extra_decode = b"0 1 0 1 0 1 0 1"
    else:
        conv_col = rgb_uint8_array_to_gray(rgb)[:, None]
        new_cs = b"/ColorSpace /DeviceGray"
        extra_decode = b"0 1"
    merged = np.concatenate([head9, conv_col], axis=1).tobytes()
    new_raw = zlib.compress(merged) if is_flate else merged
    new_dict = re.sub(rb"/ColorSpace\s*/DeviceRGB\b", new_cs, dict_part)
    # Update /Decode [ xmin xmax ymin ymax 0 1 0 1 0 1 ] -> keep first 4 coord bounds + new color bounds
    dec_m = re.search(rb"(/Decode\s*\[\s*)(-?[0-9.eE+-]+\s+-?[0-9.eE+-]+\s+-?[0-9.eE+-]+\s+-?[0-9.eE+-]+)\s+([^\]]+)(\])", new_dict)
    if dec_m:
        new_dict = (
            new_dict[: dec_m.start()]
            + dec_m.group(1) + dec_m.group(2) + b" " + extra_decode + b" " + dec_m.group(4)
            + new_dict[dec_m.end() :]
        )
    new_dict = _replace_pdf_stream_length(new_dict, len(new_raw))
    return new_dict, new_raw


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


def _re_pdf_int(data: bytes, pattern: bytes, default: int = 0) -> int:
    m = re.search(pattern, data)
    return int(m.group(1)) if m else default


def _parse_pdf_image_decode_parms(
    dict_bytes: bytes,
    objects: Dict[int, Tuple[int, bytes]],
    default_colors: int,
) -> Dict[str, Any]:
    """Parse /Width, /Height, /BitsPerComponent and /DecodeParms (/Predictor, /Colors,
    /BitsPerComponent, /Columns) from a PDF Image XObject dictionary."""
    width = _re_pdf_int(dict_bytes, rb"/Width\s+(\d+)", 0)
    height = _re_pdf_int(dict_bytes, rb"/Height\s+(\d+)", 0)
    outer_bpc = _re_pdf_int(dict_bytes, rb"/BitsPerComponent\s+(\d+)", 8)

    dp_bytes: Optional[bytes] = None
    m_direct = re.search(rb"/DecodeParms\s*<<(.*?)>>", dict_bytes, re.S)
    if m_direct:
        dp_bytes = m_direct.group(1)
    else:
        m_arr = re.search(rb"/DecodeParms\s*\[\s*<<(.*?)>>\s*\]", dict_bytes, re.S)
        if m_arr:
            dp_bytes = m_arr.group(1)
        else:
            m_ref = re.search(rb"/DecodeParms\s*(?:\[\s*)?(\d+)\s+\d+\s+R(?:\s*\])?", dict_bytes)
            if m_ref:
                ref_id = int(m_ref.group(1))
                if ref_id in objects:
                    dp_bytes = objects[ref_id][1]

    if dp_bytes is not None:
        predictor = _re_pdf_int(dp_bytes, rb"/Predictor\s+(\d+)", 1)
        colors = _re_pdf_int(dp_bytes, rb"/Colors\s+(\d+)", default_colors)
        bpc = _re_pdf_int(dp_bytes, rb"/BitsPerComponent\s+(\d+)", outer_bpc)
        columns = _re_pdf_int(dp_bytes, rb"/Columns\s+(\d+)", width if width > 0 else 1)
    else:
        predictor = 1
        colors = default_colors
        bpc = outer_bpc
        columns = width if width > 0 else 1

    return {
        "width": width,
        "height": height,
        "predictor": predictor,
        "colors": colors,
        "bpc": bpc,
        "columns": columns,
        "has_decode_parms": dp_bytes is not None,
    }


def _remove_pdf_decode_parms(dict_bytes: bytes) -> bytes:
    """Remove /DecodeParms entry when rewriting an Image XObject as unpredicted FlateDecode."""
    out = re.sub(rb"/DecodeParms\s*<<.*?>>\s*", b"", dict_bytes, flags=re.S)
    out = re.sub(rb"/DecodeParms\s*\[\s*<<.*?>>\s*\]\s*", b"", out, flags=re.S)
    out = re.sub(rb"/DecodeParms\s*(?:\[\s*)?\d+\s+\d+\s+R(?:\s*\])?\s*", b"", out)
    return out


def _unpredict_pdf_image_stream(
    raw_dec: bytes,
    predictor: int,
    colors: int,
    bpc: int,
    columns: int,
) -> bytes:
    """Reverse PDF FlateDecode/LZWDecode predictor filtering (ISO 32000-1 Section 7.4.4.4).

    Supports:
      - Predictor 1: No prediction (pass-through)
      - Predictor 2: TIFF Predictor 2 (horizontal differencing)
      - Predictor 10..15: PNG scanline predictors (Filter 0=None, 1=Sub, 2=Up, 3=Average, 4=Paeth)
    Works both with numpy acceleration and in pure stdlib Python.
    """
    if predictor <= 1:
        return raw_dec

    if columns <= 0 or colors <= 0 or bpc <= 0:
        raise ValueError(f"Invalid PDF predictor parameters: columns={columns}, colors={colors}, bpc={bpc}")

    bpp = max(1, (colors * bpc + 7) // 8)
    row_bytes = (columns * colors * bpc + 7) // 8
    if row_bytes <= 0:
        raise ValueError("Computed row_bytes <= 0")

    if predictor == 2:
        # TIFF Predictor 2 (horizontal differencing per component)
        if len(raw_dec) % row_bytes != 0:
            raise ValueError(f"TIFF Predictor 2 stream length {len(raw_dec)} is not a multiple of row_bytes {row_bytes}")
        n_rows = len(raw_dec) // row_bytes
        if bpc == 8:
            if np is not None:
                arr = np.frombuffer(raw_dec, dtype=np.uint8).reshape(n_rows, columns, colors)
                out_arr = (np.cumsum(arr.astype(np.uint16), axis=1) & 0xFF).astype(np.uint8)
                return out_arr.tobytes()
            out = bytearray(raw_dec)
            for r in range(n_rows):
                base = r * row_bytes
                for i in range(colors, row_bytes):
                    out[base + i] = (out[base + i] + out[base + i - colors]) & 0xFF
            return bytes(out)
        if bpc == 16:
            if np is not None:
                arr = np.frombuffer(raw_dec, dtype=">u2").reshape(n_rows, columns, colors)
                out_arr = (np.cumsum(arr.astype(np.uint32), axis=1) & 0xFFFF).astype(">u2")
                return out_arr.tobytes()
            out = bytearray(len(raw_dec))
            for r in range(n_rows):
                base = r * row_bytes
                prev_vals = [0] * colors
                for c in range(columns):
                    for ch in range(colors):
                        pos = base + (c * colors + ch) * 2
                        diff = (raw_dec[pos] << 8) | raw_dec[pos + 1]
                        val = (diff + prev_vals[ch]) & 0xFFFF
                        prev_vals[ch] = val
                        out[pos] = (val >> 8) & 0xFF
                        out[pos + 1] = val & 0xFF
            return bytes(out)
        raise ValueError(f"Unsupported BitsPerComponent={bpc} for TIFF Predictor 2")

    if 10 <= predictor <= 15:
        # PNG predictors: every row begins with a 1-byte filter type (0..4)
        stride = row_bytes + 1
        if len(raw_dec) % stride != 0:
            raise ValueError(
                f"PNG Predictor {predictor} stream length {len(raw_dec)} is not a multiple of stride {stride}"
            )
        n_rows = len(raw_dec) // stride
        out = bytearray(n_rows * row_bytes)
        mv = memoryview(raw_dec)
        prev = bytearray(row_bytes)

        for r in range(n_rows):
            off = r * stride
            filt = raw_dec[off]
            src = mv[off + 1 : off + 1 + row_bytes]

            if filt == 0:
                cur = bytearray(src)
            elif filt == 1:
                if np is not None and row_bytes % bpp == 0:
                    arr = np.frombuffer(src, dtype=np.uint8).reshape(-1, bpp)
                    cur = bytearray((np.cumsum(arr.astype(np.uint16), axis=0) & 0xFF).astype(np.uint8).tobytes())
                else:
                    cur = bytearray(src)
                    for i in range(bpp, row_bytes):
                        cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
            elif filt == 2:
                if np is not None:
                    a = np.frombuffer(src, dtype=np.uint8).astype(np.uint16)
                    b = np.frombuffer(prev, dtype=np.uint8).astype(np.uint16)
                    cur = bytearray(((a + b) & 0xFF).astype(np.uint8).tobytes())
                else:
                    cur = bytearray((src[i] + prev[i]) & 0xFF for i in range(row_bytes))
            elif filt == 3:
                cur = bytearray(row_bytes)
                for i in range(row_bytes):
                    left = cur[i - bpp] if i >= bpp else 0
                    cur[i] = (src[i] + ((left + prev[i]) >> 1)) & 0xFF
            elif filt == 4:
                cur = bytearray(row_bytes)
                for i in range(row_bytes):
                    a = cur[i - bpp] if i >= bpp else 0
                    b = prev[i]
                    c = prev[i - bpp] if i >= bpp else 0
                    p = a + b - c
                    pa = p - a if p >= a else a - p
                    pb = p - b if p >= b else b - p
                    pc = p - c if p >= c else c - p
                    if pa <= pb and pa <= pc:
                        pr = a
                    elif pb <= pc:
                        pr = b
                    else:
                        pr = c
                    cur[i] = (src[i] + pr) & 0xFF
            else:
                raise ValueError(f"Unsupported PNG filter byte {filt} at scanline {r}")

            dst_off = r * row_bytes
            out[dst_off : dst_off + row_bytes] = cur
            prev = cur

        return bytes(out)

    raise ValueError(f"Unsupported PDF predictor value: {predictor}")


def _is_single_flate_or_unfiltered(dict_part: bytes) -> bool:
    if b"/Filter" not in dict_part:
        return True
    if any(
        bad in dict_part
        for bad in (b"/DCTDecode", b"/JPXDecode", b"/CCITTFaxDecode", b"/JBIG2Decode", b"/LZWDecode", b"/RunLengthDecode", b"/ASCII85Decode", b"/ASCIIHexDecode")
    ):
        return False
    return b"/FlateDecode" in dict_part


def _convert_pdf_colorspace_pure_python(pdf_path: Path, target_mode: str) -> None:
    """
    Pure-Python PDF rewriter converting DeviceRGB/DeviceGray content streams and
    Image XObjects (including /DecodeParms /Predictor 1, 2, and 10..15 PNG predictors)
    to DeviceCMYK or DeviceGray, preserving all vectors, fonts, and rebuilding a valid xref table.
    """
    data = pdf_path.read_bytes()
    header_m = re.match(rb"%PDF-\d+\.\d+[^\n]*\n(?:%[^\n]*\n)?", data)
    header = header_m.group(0) if header_m else b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"

    # Extract Root and Info refs from trailer
    root_m = re.search(rb"/Root\s+(\d+\s+\d+\s+R)", data)
    info_m = re.search(rb"/Info\s+(\d+\s+\d+\s+R)", data)
    if not root_m:
        raise RuntimeError("Cannot locate PDF /Root trailer reference for pure-Python conversion.")

    # Parse all indirect objects using stream-aware scanner
    objects = _parse_pdf_indirect_objects(data)

    if not objects:
        raise RuntimeError("No PDF indirect objects parsed for pure-Python conversion.")

    # Collect indirect object IDs referenced as /SMask (PDF spec requires SMask streams to stay /DeviceGray)
    smask_obj_ids = set()
    for _oid, (_gen, _body) in objects.items():
        for sm_ref in re.finditer(rb"/SMask\s+(\d+)\s+\d+\s+R\b", _body):
            smask_obj_ids.add(int(sm_ref.group(1)))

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

                if re.search(rb"/ColorSpace\s*/DeviceRGB\b", dict_part) and _is_single_flate_or_unfiltered(dict_part):
                    try:
                        dec = zlib.decompress(raw_stream) if is_flate else raw_stream
                        dp = _parse_pdf_image_decode_parms(dict_part, objects, default_colors=3)
                        if dp["bpc"] == 8:
                            pixels = _unpredict_pdf_image_stream(
                                dec,
                                predictor=dp["predictor"],
                                colors=dp["colors"],
                                bpc=dp["bpc"],
                                columns=dp["columns"],
                            )
                            expected_len = dp["width"] * dp["height"] * 3 if (dp["width"] > 0 and dp["height"] > 0) else 0
                            if len(pixels) % 3 == 0 and (expected_len == 0 or len(pixels) == expected_len):
                                rgb_arr = np.frombuffer(pixels, dtype=np.uint8).reshape(-1, 3)
                                if target_mode == "CMYK":
                                    conv = rgb_uint8_array_to_cmyk(rgb_arr).tobytes()
                                    new_cs = b"/ColorSpace /DeviceCMYK"
                                else:
                                    conv = rgb_uint8_array_to_gray(rgb_arr).tobytes()
                                    new_cs = b"/ColorSpace /DeviceGray"
                                new_raw = zlib.compress(conv) if is_flate else conv
                                new_dict = re.sub(rb"/ColorSpace\s*/DeviceRGB\b", new_cs, dict_part)
                                if dp["has_decode_parms"]:
                                    new_dict = _remove_pdf_decode_parms(new_dict)
                                new_dict = _replace_pdf_stream_length(new_dict, len(new_raw))
                                objects[obj_num] = (gen_num, new_dict + b"stream\n" + new_raw + b"\nendstream" + tail_part)
                    except Exception:
                        pass
                elif (
                    target_mode == "CMYK"
                    and obj_num not in smask_obj_ids
                    and re.search(rb"/ColorSpace\s*/DeviceGray\b", dict_part)
                    and _is_single_flate_or_unfiltered(dict_part)
                ):
                    # Convert DeviceGray image to pure-K CMYK image (skip ImageMask & SMask streams!)
                    if b"/ImageMask true" not in dict_part:
                        try:
                            dec = zlib.decompress(raw_stream) if is_flate else raw_stream
                            dp = _parse_pdf_image_decode_parms(dict_part, objects, default_colors=1)
                            if dp["bpc"] == 8:
                                pixels = _unpredict_pdf_image_stream(
                                    dec,
                                    predictor=dp["predictor"],
                                    colors=dp["colors"],
                                    bpc=dp["bpc"],
                                    columns=dp["columns"],
                                )
                                expected_len = dp["width"] * dp["height"] if (dp["width"] > 0 and dp["height"] > 0) else 0
                                if expected_len == 0 or len(pixels) == expected_len:
                                    gray_arr = np.frombuffer(pixels, dtype=np.uint8)
                                    cmyk_arr = np.zeros((gray_arr.size, 4), dtype=np.uint8)
                                    cmyk_arr[:, 3] = 255 - gray_arr
                                    conv = cmyk_arr.tobytes()
                                    new_raw = zlib.compress(conv) if is_flate else conv
                                    new_dict = re.sub(rb"/ColorSpace\s*/DeviceGray\b", b"/ColorSpace /DeviceCMYK", dict_part)
                                    if dp["has_decode_parms"]:
                                        new_dict = _remove_pdf_decode_parms(new_dict)
                                    new_dict = _replace_pdf_stream_length(new_dict, len(new_raw))
                                    objects[obj_num] = (gen_num, new_dict + b"stream\n" + new_raw + b"\nendstream" + tail_part)
                        except Exception:
                            pass
                continue

            # Convert Gouraud /ShadingType 4 streams from DeviceRGB to CMYK/Grayscale
            if re.search(rb"/ShadingType\s+4\b", dict_part):
                try:
                    sh_res = _convert_pdf_shading4_stream(dict_part, raw_stream, is_flate, target_mode)
                    if sh_res is not None:
                        sh_dict, sh_raw = sh_res
                        objects[obj_num] = (gen_num, sh_dict + b"stream\n" + sh_raw + b"\nendstream" + tail_part)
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
                new_dict_part = dict_part
                if target_mode == "CMYK" and b"/DeviceRGB" in new_dict_part and b"/Indexed" not in new_dict_part:
                    new_dict_part = new_dict_part.replace(b"/DeviceRGB", b"/DeviceCMYK")
                elif target_mode == "GRAYSCALE" and b"/DeviceRGB" in new_dict_part and b"/Indexed" not in new_dict_part:
                    new_dict_part = new_dict_part.replace(b"/DeviceRGB", b"/DeviceGray")
                needs_stream_rewrite = any(
                    tok in dec for tok in (b"rg", b"RG", b"DeviceRGB", b"DeviceGray", b" g\n", b" G\n", b" g ", b" G ", b" g\r", b" G\r")
                )
                new_dec = _rewrite_pdf_content_stream(dec, target_mode) if needs_stream_rewrite else dec
                if new_dec != dec or new_dict_part != dict_part:
                    new_raw = zlib.compress(new_dec) if is_flate else new_dec
                    new_dict_part = _replace_pdf_stream_length(new_dict_part, len(new_raw))
                    objects[obj_num] = (gen_num, new_dict_part + b"stream\n" + new_raw + b"\nendstream" + tail_part)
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
    from artwork_prep import capture_matplotlib_glyph_issues, enforce_export_rcparams

    enforce_export_rcparams(spec)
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

    gs_bin = _find_gs_binary()
    mode = spec.effective_color_mode

    # Optional Ghostscript font outlining if explicitly requested
    if spec.outline_fonts:
        if gs_bin:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tmp_pdf = Path(tf.name)
            try:
                cmd = [
                    gs_bin, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
                    "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.4", "-dNoOutputFonts",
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
                    "-dCompatibilityLevel=1.4",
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
    elif mode == "RGB" and spec.color_mode_specified:
        # Ensure monochrome plots explicitly requested as RGB emit DeviceRGB operators rather than DeviceGray-only
        raw_pdf = out_path.read_bytes()
        if b"/DeviceRGB" not in raw_pdf:
            try:
                _convert_pdf_colorspace_pure_python(out_path, "RGB")
                meta.color_conversion_method = "pure_python_pdf_gray_to_rgb"
            except Exception:
                pass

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

    def _gray_to_rgb_ps(m: re.Match) -> str:
        v = max(0.0, min(1.0, float(m.group(1))))
        return f"{v:.6g} {v:.6g} {v:.6g} setrgbcolor"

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
        elif target_mode == "RGB":
            if "setgray" in ln:
                ln = _RE_EPS_GRAY.sub(_gray_to_rgb_ps, ln)

        out_lines.append(ln)
        i += 1

    eps_path.write_text(prolog + "".join(out_lines), encoding="latin1")


def _export_eps(fig: Figure, spec: ExportSpec, out_path: Path) -> ExportMeta:
    from artwork_prep import capture_matplotlib_glyph_issues, enforce_export_rcparams

    enforce_export_rcparams(spec)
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

    if spec.outline_fonts:
        gs_bin = _find_gs_binary()
        if gs_bin:
            with tempfile.NamedTemporaryFile(suffix=".eps", delete=False) as tf:
                tmp_eps = Path(tf.name)
            try:
                cmd = [
                    gs_bin, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
                    "-sDEVICE=eps2write", "-dNoOutputFonts",
                    f"-sOutputFile={tmp_eps}", str(out_path),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                if proc.returncode == 0 and tmp_eps.stat().st_size > 0:
                    shutil.move(str(tmp_eps), str(out_path))
                    meta.tools_used.append("gs(eps2write:NoOutputFonts)")
                else:
                    meta.notes.append(f"Ghostscript EPS font outlining failed: {proc.stderr.strip()[:200]}")
            finally:
                if tmp_eps.exists():
                    tmp_eps.unlink(missing_ok=True)
        else:
            meta.notes.append("outline_fonts requested for EPS, but Ghostscript (gs) is not installed; kept embedded fonts.")

    mode = spec.effective_color_mode
    if mode in ("CMYK", "GRAYSCALE"):
        _convert_eps_colorspace_pure_python(out_path, mode)
        meta.color_conversion_method = f"pure_python_eps_to_{mode.lower()}"
        meta.tools_used.append("pure_python_eps_colorspace_rewriter")
    elif mode == "RGB" and spec.color_mode_specified:
        # Ensure monochrome plots explicitly requested as RGB emit setrgbcolor rather than setgray-only
        raw_eps = out_path.read_text(encoding="latin1", errors="replace")
        body_eps = raw_eps.split("%%EndProlog", 1)[-1]
        if "setrgbcolor" not in body_eps and "3 colorimage" not in body_eps and "setgray" in body_eps:
            _convert_eps_colorspace_pure_python(out_path, "RGB")
            meta.color_conversion_method = "pure_python_eps_gray_to_rgb"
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
