#!/usr/bin/env python3
"""
common.py — Pure-stdlib shared utilities for series-figure-unifier.

Provides:
- Tolerant JSON / lightweight YAML reading & UTF-8 JSON writing
- Pure-stdlib PNG/JPEG/GIF/WEBP header inspection + optional Pillow palette analysis
- Pure-stdlib SVG XML parsing (viewBox, colors, fonts, text, symbols, orientation, nodes)
- Color normalization, WCAG contrast ratio, and perceptual distance
- System font discovery (CJK + Latin safe stacks) and text-width/wrapping estimation
- File hashing, path resolution, and secret-safe environment inspection
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

CSS_NAMED_COLORS: Dict[str, str] = {
    "white": "#FFFFFF",
    "black": "#000000",
    "red": "#FF0000",
    "green": "#008000",
    "blue": "#0000FF",
    "yellow": "#FFFF00",
    "cyan": "#00FFFF",
    "magenta": "#FF00FF",
    "gray": "#808080",
    "grey": "#808080",
    "silver": "#C0C0C0",
    "maroon": "#800000",
    "olive": "#808000",
    "purple": "#800080",
    "teal": "#008080",
    "navy": "#000080",
    "orange": "#FFA500",
    "lightgray": "#D3D3D3",
    "lightgrey": "#D3D3D3",
    "darkgray": "#A9A9A9",
    "darkgrey": "#A9A9A9",
    "dimgray": "#696969",
    "dimgrey": "#696969",
    "steelblue": "#4682B4",
    "slategray": "#708090",
    "slategrey": "#708090",
    "whitesmoke": "#F5F5F5",
    "ghostwhite": "#F8F8FF",
    "aliceblue": "#F0F8FF",
    "ivory": "#FFFFF0",
    "beige": "#F5F5DC",
    "coral": "#FF7F50",
    "tomato": "#FF6347",
    "gold": "#FFD700",
    "indigo": "#4B0082",
    "crimson": "#DC143C",
    "forestgreen": "#228B22",
    "royalblue": "#4169E1",
    "dodgerblue": "#1E90FF",
    "midnightblue": "#191970",
    "darkblue": "#00008B",
    "darkred": "#8B0000",
    "darkgreen": "#006400",
    "darkcyan": "#008B8B",
    "darkorange": "#FF8C00",
    "darkviolet": "#9400D3",
    "darkmagenta": "#8B008B",
    "darkslategray": "#2F4F4F",
    "darkslategrey": "#2F4F4F",
    "cornflowerblue": "#6495ED",
    "deepskyblue": "#00BFFF",
    "skyblue": "#87CEEB",
    "lightblue": "#ADD8E6",
    "lightsteelblue": "#B0C4DE",
    "slateblue": "#6A5ACD",
    "firebrick": "#B22222",
    "indianred": "#CD5C5C",
    "salmon": "#FA8072",
    "seagreen": "#2E8B57",
    "mediumseagreen": "#3CB371",
    "limegreen": "#32CD32",
    "lime": "#00FF00",
    "aqua": "#00FFFF",
    "fuchsia": "#FF00FF",
    "turquoise": "#40E0D0",
    "cadetblue": "#5F9EA0",
    "goldenrod": "#DAA520",
    "khaki": "#F0E68C",
    "wheat": "#F5DEB3",
    "tan": "#D2B48C",
    "chocolate": "#D2691E",
    "sienna": "#A0522D",
    "brown": "#A52A2A",
    "pink": "#FFC0CB",
    "hotpink": "#FF69B4",
    "deeppink": "#FF1493",
    "plum": "#DDA0DD",
    "violet": "#EE82EE",
    "orchid": "#DA70D6",
    "lavender": "#E6E6FA",
    "rebeccapurple": "#663399",
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
SVG_EXTS = {".svg"}
DATA_EXTS = {".json", ".yaml", ".yml", ".toml", ".csv"}
DOC_EXTS = {".md", ".txt"}


def read_text(path: Path | str) -> str:
    return Path(path).read_text(encoding="utf-8-sig")


def write_text(path: Path | str, text: str) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


def read_json(path: Path | str) -> Any:
    return json.loads(read_text(path))


def write_json(path: Path | str, data: Any, indent: int = 2) -> Path:
    text = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    return write_text(path, text)


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_yaml_scalar(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return ""
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        if s.startswith('"'):
            try:
                return json.loads(s)
            except Exception:
                return s[1:-1]
        return s[1:-1].replace("''", "'")
    low = s.lower()
    if low in ("null", "~", "none"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if s.startswith("[") and s.endswith("]"):
        try:
            return json.loads(s)
        except Exception:
            inner = s[1:-1].strip()
            return [_parse_yaml_scalar(x) for x in inner.split(",") if x.strip()] if inner else []
    if s.startswith("{") and s.endswith("}"):
        try:
            return json.loads(s)
        except Exception:
            out: Dict[str, Any] = {}
            inner = s[1:-1].strip()
            for part in inner.split(","):
                if ":" in part:
                    k, v = part.split(":", 1)
                    out[k.strip().strip("'\"")] = _parse_yaml_scalar(v)
            return out
    if re.fullmatch(r"[+-]?\d+", s):
        try:
            return int(s)
        except ValueError:
            pass
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?", s):
        try:
            return float(s)
        except ValueError:
            pass
    return s


def _strip_yaml_comment(line: str) -> str:
    in_s = False
    in_d = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s and (i == 0 or line[i - 1] != "\\"):
            in_d = not in_d
        elif ch == "#" and not in_s and not in_d and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def parse_yaml_lite(text: str) -> Any:
    """Parse YAML using PyYAML when installed, or a clean stdlib indentation parser."""
    try:
        import yaml  # type: ignore

        parsed = yaml.safe_load(text)
        return parsed if parsed is not None else {}
    except Exception:
        pass

    # Fallback indentation-based YAML subset parser (handles dicts, lists, scalars, multiline > / |).
    raw_lines = text.splitlines()
    lines: List[Tuple[int, str]] = []
    for raw in raw_lines:
        cleaned = _strip_yaml_comment(raw).rstrip()
        if not cleaned.strip() or cleaned.strip() in ("---", "..."):
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.lstrip(" ")))

    if not lines:
        return {}

    def parse_block(idx: int, min_indent: int) -> Tuple[Any, int]:
        if idx >= len(lines):
            return {}, idx
        indent0, content0 = lines[idx]
        if content0.startswith("- ") or content0 == "-":
            arr: List[Any] = []
            while idx < len(lines):
                ind, txt = lines[idx]
                if ind < min_indent or ind != indent0 or not (txt.startswith("- ") or txt == "-"):
                    break
                rest = txt[2:].strip() if txt.startswith("- ") else ""
                idx += 1
                if not rest:
                    if idx < len(lines) and lines[idx][0] > ind:
                        val, idx = parse_block(idx, lines[idx][0])
                        arr.append(val)
                    else:
                        arr.append(None)
                elif ":" in rest and not rest.startswith(('"', "'", "{", "[")):
                    # Inline dict starting on list item line
                    k, v = rest.split(":", 1)
                    item: Dict[str, Any] = {}
                    key = k.strip().strip("'\"")
                    v_str = v.strip()
                    if v_str:
                        item[key] = _parse_yaml_scalar(v_str)
                    elif idx < len(lines) and lines[idx][0] > ind:
                        item[key], idx = parse_block(idx, lines[idx][0])
                    else:
                        item[key] = None
                    while idx < len(lines) and lines[idx][0] > ind:
                        sub_ind, sub_txt = lines[idx]
                        if ":" in sub_txt and not sub_txt.startswith("- "):
                            sk, sv = sub_txt.split(":", 1)
                            skey = sk.strip().strip("'\"")
                            sv_str = sv.strip()
                            idx += 1
                            if sv_str:
                                item[skey] = _parse_yaml_scalar(sv_str)
                            elif idx < len(lines) and lines[idx][0] > sub_ind:
                                item[skey], idx = parse_block(idx, lines[idx][0])
                            else:
                                item[skey] = None
                        else:
                            break
                    arr.append(item)
                else:
                    arr.append(_parse_yaml_scalar(rest))
            return arr, idx

        obj: Dict[str, Any] = {}
        while idx < len(lines):
            ind, txt = lines[idx]
            if ind < min_indent or ind != indent0:
                break
            if ":" not in txt:
                idx += 1
                continue
            k, v = txt.split(":", 1)
            key = k.strip().strip("'\"")
            v_str = v.strip()
            idx += 1
            if v_str in ("|", ">", "|-", ">-"):
                buf: List[str] = []
                if idx < len(lines) and lines[idx][0] > ind:
                    block_ind = lines[idx][0]
                    while idx < len(lines) and lines[idx][0] >= block_ind:
                        buf.append(lines[idx][1])
                        idx += 1
                joiner = "\n" if v_str.startswith("|") else " "
                obj[key] = joiner.join(buf)
            elif v_str:
                obj[key] = _parse_yaml_scalar(v_str)
            elif idx < len(lines) and lines[idx][0] > ind:
                obj[key], idx = parse_block(idx, lines[idx][0])
            else:
                obj[key] = None
        return obj, idx

    result, _ = parse_block(0, lines[0][0])
    return result


def read_yaml_or_json(path: Path | str) -> Any:
    p = Path(path)
    text = read_text(p)
    if p.suffix.lower() == ".json":
        return json.loads(text)
    try:
        return json.loads(text)
    except Exception:
        return parse_yaml_lite(text)


# ---------------------------------------------------------------------------
# Color normalization & perceptual metrics
# ---------------------------------------------------------------------------

def normalize_color(raw: Optional[str]) -> Optional[str]:
    """Normalize CSS hex / rgb() / named color to uppercase #RRGGBB, or None for non-colors."""
    if not raw:
        return None
    s = raw.strip().lower()
    if s in ("none", "transparent", "inherit", "currentcolor", ""):
        return None
    if s.startswith("url("):
        return None
    if s in CSS_NAMED_COLORS:
        return CSS_NAMED_COLORS[s]
    m_hex = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})", s)
    if m_hex:
        h = m_hex.group(1)
        if len(h) in (3, 4):
            r, g, b = h[0] * 2, h[1] * 2, h[2] * 2
            return f"#{r}{g}{b}".upper()
        return f"#{h[:6]}".upper()
    m_rgb = re.fullmatch(
        r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*[\d.]+)?\s*\)",
        s,
    )
    if m_rgb:
        r, g, b = (max(0, min(255, int(m_rgb.group(i)))) for i in (1, 2, 3))
        return f"#{r:02X}{g:02X}{b:02X}"
    return None


def hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    h = normalize_color(hex_color) or "#000000"
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def color_distance(c1: str, c2: str) -> float:
    """Weighted redmean perceptual RGB distance (0 = identical, ~765 = max)."""
    r1, g1, b1 = hex_to_rgb(c1)
    r2, g2, b2 = hex_to_rgb(c2)
    rmean = (r1 + r2) / 2.0
    dr, dg, db = r1 - r2, g1 - g2, b1 - b2
    return math.sqrt(((2 + rmean / 256.0) * dr * dr) + (4 * dg * dg) + ((2 + (255 - rmean) / 256.0) * db * db))


def relative_luminance(hex_color: str) -> float:
    r, g, b = (c / 255.0 for c in hex_to_rgb(hex_color))
    def lin(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast_ratio(c1: str, c2: str) -> float:
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def blend_with_white(hex_color: str, factor: float = 0.85) -> str:
    """Lighten a hex color toward white (factor=0 -> original, factor=1 -> white)."""
    r, g, b = hex_to_rgb(hex_color)
    nr = int(round(r + (255 - r) * factor))
    ng = int(round(g + (255 - g) * factor))
    nb = int(round(b + (255 - b) * factor))
    return rgb_to_hex(nr, ng, nb)


def is_neutral_color(hex_color: str) -> bool:
    r, g, b = hex_to_rgb(hex_color)
    mx, mn = max(r, g, b), min(r, g, b)
    chroma = mx - mn
    if chroma <= 22:
        return True
    # Treat dark slate/charcoal text colors and near-white pale fills as neutral for primary palette picking
    sat = chroma / max(mx, 1)
    if mx <= 75 and sat < 0.55:
        return True
    if mn >= 220 and sat < 0.15:
        return True
    return False


def is_vibrant_brand_color(hex_color: str) -> bool:
    """Return True if color is a suitable primary/secondary/accent chromatic token (not pale tint or ink)."""
    if is_neutral_color(hex_color):
        return False
    r, g, b = hex_to_rgb(hex_color)
    mx, mn = max(r, g, b), min(r, g, b)
    chroma = mx - mn
    lum = (r + g + b) / 3.0
    return chroma >= 38 and 42 <= lum <= 210


# ---------------------------------------------------------------------------
# Font discovery & text layout math
# ---------------------------------------------------------------------------

def discover_system_fonts() -> Dict[str, Any]:
    """Probe available system fonts so SVG and PNG previews render consistently."""
    installed: List[str] = []
    if shutil.which("fc-list"):
        try:
            proc = subprocess.run(
                ["fc-list", ":", "family"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                seen = set()
                for line in proc.stdout.splitlines():
                    for part in line.split(","):
                        name = part.strip()
                        if name and name not in seen:
                            seen.add(name)
                            installed.append(name)
        except Exception:
            pass

    lower_map = {f.lower(): f for f in installed}
    latin_pref = ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans", "Noto Sans", "Segoe UI"]
    cjk_pref = [
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "WenQuanYi Micro Hei",
        "WenQuanYi Zen Hei",
        "PingFang SC",
        "Microsoft YaHei",
        "SimHei",
        "Droid Sans Fallback",
    ]
    chosen_latin = [lower_map[n.lower()] for n in latin_pref if n.lower() in lower_map]
    chosen_cjk = [lower_map[n.lower()] for n in cjk_pref if n.lower() in lower_map]

    if chosen_latin or chosen_cjk:
        stack = chosen_latin[:2] + chosen_cjk[:2] + ["DejaVu Sans", "sans-serif"]
    else:
        stack = ["Arial", "Helvetica", "Noto Sans CJK SC", "Microsoft YaHei", "DejaVu Sans", "sans-serif"]
    dedup_stack = list(dict.fromkeys(stack))
    return {
        "installed_count": len(installed),
        "chosen_latin": chosen_latin[:3],
        "chosen_cjk": chosen_cjk[:3],
        "recommended_font_family": ", ".join(dedup_stack),
    }


def estimate_text_width(text: str, font_size: float, bold: bool = False, font_family: str = "") -> float:
    """Estimate rendered text width in SVG px accounting for CJK wide glyphs and DejaVu/sans metrics."""
    total = 0.0
    for ch in text:
        if ch.isspace():
            total += 0.32
        elif unicodedata.east_asian_width(ch) in ("W", "F"):
            total += 1.04
        elif ch in "ilIj1.,;:|!'`()[]{}":
            total += 0.36
        elif ch in "mwMW@#%&":
            total += 0.88
        elif ch.isupper() or ch.isdigit():
            total += 0.66
        else:
            total += 0.58
    mult = 1.05 if bold else 1.0
    ff_low = (font_family or "").lower()
    if any(k in ff_low for k in ("dejavu", "verdana", "courier", "mono")):
        mult *= 1.04
    return total * font_size * mult


def _split_long_token(tok: str, max_width: float, font_size: float, bold: bool = False, font_family: str = "") -> List[str]:
    """Break an oversized unspaced token (e.g. hyphenated/slashed/long word) cleanly without dropping chars."""
    if estimate_text_width(tok, font_size, bold=bold, font_family=font_family) <= max_width:
        return [tok]
    # Prefer breaking after internal delimiters like '+', '/', '-', '(', '（'
    parts = re.split(r"(?<=[+/\\\-–—(（:：,，])", tok)
    if len(parts) > 1:
        out: List[str] = []
        cur = ""
        for p in parts:
            if not p:
                continue
            cand = cur + p
            if estimate_text_width(cand, font_size, bold=bold, font_family=font_family) <= max_width or not cur:
                cur = cand
            else:
                out.append(cur)
                cur = p
        if cur:
            out.append(cur)
        # If any piece still overflows, fall back to character split on that piece
        final: List[str] = []
        for piece in out:
            if estimate_text_width(piece, font_size, bold=bold, font_family=font_family) <= max_width:
                final.append(piece)
            else:
                sub = ""
                for ch in piece:
                    if sub and estimate_text_width(sub + ch, font_size, bold=bold, font_family=font_family) > max_width:
                        final.append(sub)
                        sub = ch
                    else:
                        sub += ch
                if sub:
                    final.append(sub)
        return final
    # Character-level fallback
    out = []
    sub = ""
    for ch in tok:
        if sub and estimate_text_width(sub + ch, font_size, bold=bold, font_family=font_family) > max_width:
            out.append(sub)
            sub = ch
        else:
            sub += ch
    if sub:
        out.append(sub)
    return out


def wrap_text_lines(
    text: str,
    max_width: float,
    font_size: float,
    max_lines: int = 4,
    bold: bool = False,
    font_family: str = "",
) -> List[str]:
    """Wrap mixed Latin/CJK text to fit within max_width without losing scientific content."""
    if not text:
        return []
    paragraphs = [p.strip() for p in str(text).splitlines() if p.strip()]
    lines: List[str] = []
    for para in paragraphs:
        if estimate_text_width(para, font_size, bold=bold, font_family=font_family) <= max_width:
            lines.append(para)
            continue
        # Tokenize by spaces while preserving CJK break opportunities
        tokens: List[str] = []
        buf = ""
        for ch in para:
            if ch.isspace():
                if buf:
                    tokens.append(buf)
                    buf = ""
                tokens.append(" ")
            elif unicodedata.east_asian_width(ch) in ("W", "F"):
                if buf:
                    tokens.append(buf)
                    buf = ""
                tokens.append(ch)
            else:
                buf += ch
        if buf:
            tokens.append(buf)

        cur = ""
        for tok in tokens:
            if tok == " " and not cur:
                continue
            cand = cur + tok
            if estimate_text_width(cand.strip(), font_size, bold=bold, font_family=font_family) <= max_width:
                cur = cand
            elif not cur:
                # Single token itself exceeds max_width: split safely at delimiters/chars
                split_toks = _split_long_token(tok.strip(), max_width, font_size, bold=bold, font_family=font_family)
                if len(split_toks) > 1:
                    lines.extend(split_toks[:-1])
                    cur = split_toks[-1]
                else:
                    cur = tok
            else:
                lines.append(cur.strip())
                if tok == " ":
                    cur = ""
                elif estimate_text_width(tok.strip(), font_size, bold=bold, font_family=font_family) > max_width:
                    split_toks = _split_long_token(tok.strip(), max_width, font_size, bold=bold, font_family=font_family)
                    lines.extend(split_toks[:-1])
                    cur = split_toks[-1]
                else:
                    cur = tok
        if cur.strip():
            lines.append(cur.strip())

    # Never drop scientific content: return all wrapped lines
    if max_lines > 0 and len(lines) > max_lines:
        return lines
    return lines


# ---------------------------------------------------------------------------
# Raster image inspection (pure stdlib + optional Pillow)
# ---------------------------------------------------------------------------

def inspect_image_file(path: Path | str, max_palette: int = 8) -> Dict[str, Any]:
    """Inspect raster image dimensions, format, DPI, and optional dominant palette."""
    p = Path(path)
    info: Dict[str, Any] = {
        "path": str(p),
        "size_bytes": p.stat().st_size if p.exists() else 0,
        "format": p.suffix.lower().lstrip("."),
        "width": None,
        "height": None,
        "dpi": None,
        "has_alpha": None,
        "dominant_colors": [],
        "background_hex": None,
        "non_blank": None,
    }
    if not p.exists() or info["size_bytes"] == 0:
        return info

    raw = p.read_bytes()
    # Pure-stdlib PNG header inspection
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 29:
        info["format"] = "png"
        w, h, _bd, color_type = struct.unpack(">IIBB", raw[16:26])
        info["width"], info["height"] = w, h
        info["has_alpha"] = color_type in (4, 6)
        # Scan pHYs chunk for DPI
        idx = 8
        while idx + 12 <= len(raw):
            length = struct.unpack(">I", raw[idx : idx + 4])[0]
            ctype = raw[idx + 4 : idx + 8]
            if ctype == b"pHYs" and length == 9 and idx + 17 <= len(raw):
                xppm, yppm, unit = struct.unpack(">IIB", raw[idx + 8 : idx + 17])
                if unit == 1 and xppm > 0:
                    info["dpi"] = round(xppm / 39.3700787, 1)
                break
            if ctype == b"IEND":
                break
            idx += 12 + length
    elif raw[:3] == b"\xff\xd8\xff":
        info["format"] = "jpeg"
        idx = 2
        while idx + 9 < len(raw):
            if raw[idx] != 0xFF:
                idx += 1
                continue
            marker = raw[idx + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", raw[idx + 5 : idx + 9])
                info["width"], info["height"] = w, h
                break
            if idx + 4 > len(raw):
                break
            seg_len = struct.unpack(">H", raw[idx + 2 : idx + 4])[0]
            idx += 2 + max(seg_len, 2)
    elif raw[:6] in (b"GIF87a", b"GIF89a") and len(raw) >= 10:
        info["format"] = "gif"
        w, h = struct.unpack("<HH", raw[6:10])
        info["width"], info["height"] = w, h
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" and len(raw) >= 30:
        info["format"] = "webp"
        chunk = raw[12:16]
        if chunk == b"VP8X":
            w = 1 + int.from_bytes(raw[24:27], "little")
            h = 1 + int.from_bytes(raw[27:30], "little")
            info["width"], info["height"] = w, h

    # Optional Pillow dominant color & non-blank analysis
    try:
        from PIL import Image  # type: ignore

        with Image.open(p) as im:
            info["width"], info["height"] = im.size
            info["has_alpha"] = "A" in im.getbands()
            dpi_val = im.info.get("dpi")
            if isinstance(dpi_val, (tuple, list)) and dpi_val:
                info["dpi"] = round(float(dpi_val[0]), 1)
            small = im.convert("RGBA")
            small.thumbnail((160, 160))
            pixels = list(small.getdata())
            opaque = [(r, g, b) for (r, g, b, a) in pixels if a > 32]
            if opaque:
                # Corner pixels estimate background
                sw, sh = small.size
                corners = [
                    small.getpixel((0, 0)),
                    small.getpixel((sw - 1, 0)),
                    small.getpixel((0, sh - 1)),
                    small.getpixel((sw - 1, sh - 1)),
                ]
                opaque_corners = [(r, g, b) for (r, g, b, a) in corners if a > 32]
                if opaque_corners:
                    bg = Counter(opaque_corners).most_common(1)[0][0]
                    info["background_hex"] = rgb_to_hex(*bg)
                # Quantize to 16-step buckets for dominant palette
                q_counts: Counter = Counter()
                for r, g, b in opaque:
                    qr, qg, qb = (r // 16) * 16, (g // 16) * 16, (b // 16) * 16
                    q_counts[(qr, qg, qb)] += 1
                unique_buckets = len(q_counts)
                info["non_blank"] = unique_buckets > 1
                dom: List[str] = []
                for (qr, qg, qb), _cnt in q_counts.most_common(max_palette * 3):
                    hx = rgb_to_hex(min(255, qr + 8), min(255, qg + 8), min(255, qb + 8))
                    if hx not in dom:
                        dom.append(hx)
                    if len(dom) >= max_palette:
                        break
                info["dominant_colors"] = dom
            else:
                info["non_blank"] = False
    except Exception:
        pass

    return info


# ---------------------------------------------------------------------------
# Pure-stdlib SVG analysis
# ---------------------------------------------------------------------------

def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _parse_style_attr(style_str: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def _parse_float(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    m = re.match(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+))", str(val))
    return float(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# SVG 2D affine transform parsing & cumulative CTM calculation
# ---------------------------------------------------------------------------

AffineMatrix = Tuple[float, float, float, float, float, float]
IDENTITY_MATRIX: AffineMatrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(m1: AffineMatrix, m2: AffineMatrix) -> AffineMatrix:
    """Multiply two SVG 2D affine matrices (a, b, c, d, e, f): m1 @ m2."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def parse_svg_transform(transform_str: Optional[str]) -> AffineMatrix:
    """
    Parse an SVG transform attribute into a single 2D affine matrix (a, b, c, d, e, f).
    Supports chained translate(), scale(), matrix(), rotate(), skewX(), skewY().
    """
    if not transform_str or not transform_str.strip():
        return IDENTITY_MATRIX
    cur = IDENTITY_MATRIX
    for name, raw_args in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", transform_str):
        nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", raw_args)]
        fn = name.strip().lower()
        m: Optional[AffineMatrix] = None
        if fn == "translate" and len(nums) >= 1:
            tx = nums[0]
            ty = nums[1] if len(nums) >= 2 else 0.0
            m = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif fn == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) >= 2 else sx
            m = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif fn == "matrix" and len(nums) >= 6:
            m = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif fn == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            cs, sn = math.cos(rad), math.sin(rad)
            rot: AffineMatrix = (cs, sn, -sn, cs, 0.0, 0.0)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                m = mat_mul(mat_mul((1.0, 0.0, 0.0, 1.0, cx, cy), rot), (1.0, 0.0, 0.0, 1.0, -cx, -cy))
            else:
                m = rot
        elif fn == "skewx" and len(nums) >= 1:
            m = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif fn == "skewy" and len(nums) >= 1:
            m = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        if m is not None:
            cur = mat_mul(cur, m)
    return cur


def apply_matrix_point(x: float, y: float, m: AffineMatrix) -> Tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def transform_rect_bbox(x: float, y: float, w: float, h: float, m: AffineMatrix) -> Tuple[float, float, float, float]:
    """Return world-space axis-aligned (min_x, min_y, width, height) of a rect under matrix m."""
    corners = [
        apply_matrix_point(x, y, m),
        apply_matrix_point(x + w, y, m),
        apply_matrix_point(x, y + h, m),
        apply_matrix_point(x + w, y + h, m),
    ]
    xs = [pt[0] for pt in corners]
    ys = [pt[1] for pt in corners]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    return (min_x, min_y, max_x - min_x, max_y - min_y)


def compute_element_ctms(root: ET.Element) -> Dict[int, AffineMatrix]:
    """Compute cumulative 2D affine matrix from root to every element (keyed by id(elem))."""
    ctms: Dict[int, AffineMatrix] = {}

    def walk(el: ET.Element, parent_m: AffineMatrix) -> None:
        local_m = parse_svg_transform(el.attrib.get("transform"))
        cur_m = mat_mul(parent_m, local_m)
        ctms[id(el)] = cur_m
        for ch in el:
            walk(ch, cur_m)

    walk(root, IDENTITY_MATRIX)
    return ctms


def shape_local_bbox(elem: ET.Element) -> Optional[Tuple[float, float, float, float]]:
    """Return local-space (x, y, w, h) for <rect>, <ellipse>, <circle>, or <polygon>."""
    tag = _local_tag(elem.tag)
    if tag == "rect":
        x = _parse_float(elem.attrib.get("x")) or 0.0
        y = _parse_float(elem.attrib.get("y")) or 0.0
        w = _parse_float(elem.attrib.get("width")) or 0.0
        h = _parse_float(elem.attrib.get("height")) or 0.0
        return (x, y, w, h) if w > 0 and h > 0 else None
    if tag == "ellipse":
        cx = _parse_float(elem.attrib.get("cx")) or 0.0
        cy = _parse_float(elem.attrib.get("cy")) or 0.0
        rx = _parse_float(elem.attrib.get("rx")) or 0.0
        ry = _parse_float(elem.attrib.get("ry")) or 0.0
        return (cx - rx, cy - ry, 2.0 * rx, 2.0 * ry) if rx > 0 and ry > 0 else None
    if tag == "circle":
        cx = _parse_float(elem.attrib.get("cx")) or 0.0
        cy = _parse_float(elem.attrib.get("cy")) or 0.0
        r = _parse_float(elem.attrib.get("r")) or 0.0
        return (cx - r, cy - r, 2.0 * r, 2.0 * r) if r > 0 else None
    if tag == "polygon":
        nums = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", elem.attrib.get("points", ""))]
        if len(nums) >= 6:
            xs = nums[0::2]
            ys = nums[1::2]
            w = max(xs) - min(xs)
            h = max(ys) - min(ys)
            return (min(xs), min(ys), w, h) if w > 0 and h > 0 else None
    return None


def _is_cjk_char(ch: str) -> bool:
    return bool(ch) and unicodedata.east_asian_width(ch) in ("W", "F")


def _join_elem_text(elem: ET.Element) -> str:
    """Join <text> and <tspan> fragments cleanly, inserting a space between Latin lines and none between CJK wraps."""
    pieces = [p.strip() for p in elem.itertext() if p and p.strip()]
    if not pieces:
        return ""
    out = pieces[0]
    for nxt in pieces[1:]:
        if _is_cjk_char(out[-1]) and _is_cjk_char(nxt[0]):
            out += nxt
        else:
            out += " " + nxt
    return " ".join(out.split())


def _extract_text_visual_lines(text_elem: ET.Element) -> List[Tuple[str, Optional[float], Optional[float]]]:
    """
    Extract rendered lines from a <text> element.
    Returns list of (line_str, line_x_override, dy_from_prev).
    """
    tspans = [ch for ch in text_elem if _local_tag(ch.tag) == "tspan"]
    if not tspans:
        s = " ".join("".join(text_elem.itertext()).split())
        return [(s, None, 0.0)] if s else []
    lines: List[Tuple[str, Optional[float], Optional[float]]] = []
    if (text_elem.text or "").strip():
        lines.append((" ".join(text_elem.text.split()), None, 0.0))
    for idx, ts in enumerate(tspans):
        t_str = " ".join("".join(ts.itertext()).split())
        if not t_str:
            continue
        dy = _parse_float(ts.attrib.get("dy"))
        tx = _parse_float(ts.attrib.get("x"))
        ty = _parse_float(ts.attrib.get("y"))
        is_new_line = (idx == 0 and not lines) or (dy is not None and abs(dy) > 0.1) or (ty is not None) or (tx is not None and idx > 0)
        if is_new_line or not lines:
            lines.append((t_str, tx, dy if dy is not None else 0.0))
        else:
            prev_s, prev_x, prev_dy = lines[-1]
            lines[-1] = (f"{prev_s} {t_str}".strip(), prev_x, prev_dy)
    return lines


def inspect_svg_file(path: Path | str) -> Dict[str, Any]:
    """Extract structure, viewBox, colors (including gradient stop-color), fonts, texts, symbols, transformed nodes, and text overflows."""
    p = Path(path)
    info: Dict[str, Any] = {
        "path": str(p),
        "valid_xml": False,
        "error": None,
        "width": None,
        "height": None,
        "viewBox": None,
        "colors": [],
        "fill_colors": [],
        "stroke_colors": [],
        "stop_colors": [],
        "font_families": [],
        "font_sizes": [],
        "stroke_widths": [],
        "corner_radii": [],
        "css_blocks": 0,
        "texts": [],
        "symbols": [],
        "asset_instances": [],
        "nodes": [],
        "stage_groups": [],
        "text_overflows": [],
        "embedded_images": 0,
        "declared_orientation": None,
        "inferred_orientation": None,
    }
    if not p.exists():
        info["error"] = "file not found"
        return info

    try:
        tree = ET.parse(p)
        root = tree.getroot()
    except Exception as exc:
        info["error"] = str(exc)
        return info

    info["valid_xml"] = True
    vb = root.attrib.get("viewBox")
    if vb:
        parts = [float(x) for x in re.split(r"[\s,]+", vb.strip()) if x]
        if len(parts) == 4:
            info["viewBox"] = parts
            info["width"] = parts[2]
            info["height"] = parts[3]
    if info["width"] is None:
        info["width"] = _parse_float(root.attrib.get("width"))
    if info["height"] is None:
        info["height"] = _parse_float(root.attrib.get("height"))
    info["declared_orientation"] = root.attrib.get("data-orientation")

    ctms = compute_element_ctms(root)

    fills: Counter = Counter()
    strokes: Counter = Counter()
    stop_colors: Counter = Counter()
    fonts: Counter = Counter()
    fsizes: Counter = Counter()
    swidths: Counter = Counter()
    radii: Counter = Counter()
    texts: List[str] = []
    symbols: List[str] = []
    asset_instances: List[Dict[str, Any]] = []
    nodes: List[Dict[str, Any]] = []
    stage_groups: List[Dict[str, Any]] = []
    canvas_w = info["width"] or 0.0
    canvas_h = info["height"] or 0.0

    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag == "style" and (elem.text or "").strip():
            info["css_blocks"] += 1
            css_txt = elem.text or ""
            for decl in re.findall(r"([a-zA-Z-]+)\s*:\s*([^;{}]+)", css_txt):
                dk, dv = decl[0].strip().lower(), decl[1].strip()
                if dk == "fill":
                    c = normalize_color(dv)
                    if c:
                        fills[c] += 1
                elif dk == "stroke":
                    c = normalize_color(dv)
                    if c:
                        strokes[c] += 1
                elif dk == "stop-color":
                    c = normalize_color(dv)
                    if c:
                        stop_colors[c] += 1
                elif dk == "font-family":
                    fonts[dv.strip().strip("'\"")] += 1
                elif dk == "font-size":
                    fv = _parse_float(dv)
                    if fv is not None:
                        fsizes[round(fv, 2)] += 1
                elif dk == "stroke-width":
                    sv = _parse_float(dv)
                    if sv is not None:
                        swidths[round(sv, 2)] += 1
            continue

        style_map = _parse_style_attr(elem.attrib.get("style", ""))

        for raw_c, bucket in (
            (style_map.get("fill"), fills),
            (elem.attrib.get("fill"), fills),
            (style_map.get("stroke"), strokes),
            (elem.attrib.get("stroke"), strokes),
            (style_map.get("stop-color"), stop_colors),
            (elem.attrib.get("stop-color"), stop_colors),
        ):
            nc = normalize_color(raw_c)
            if nc:
                bucket[nc] += 1

        ff = style_map.get("font-family") or elem.attrib.get("font-family")
        if ff:
            fonts[ff.strip().strip("'\"")] += 1
        for fs_raw in (style_map.get("font-size"), elem.attrib.get("font-size")):
            fs = _parse_float(fs_raw)
            if fs is not None:
                fsizes[round(fs, 2)] += 1
        sw = _parse_float(style_map.get("stroke-width") or elem.attrib.get("stroke-width"))
        if sw is not None:
            swidths[round(sw, 2)] += 1
        if tag == "rect":
            rw = _parse_float(elem.attrib.get("width")) or 0.0
            rh = _parse_float(elem.attrib.get("height")) or 0.0
            is_bg = canvas_w > 0 and canvas_h > 0 and rw >= canvas_w * 0.95 and rh >= canvas_h * 0.95
            rx = _parse_float(elem.attrib.get("rx"))
            if rx is not None and not is_bg:
                radii[round(rx, 2)] += 1

        if tag == "symbol" and elem.attrib.get("id"):
            symbols.append(elem.attrib["id"])
        elif tag == "image":
            info["embedded_images"] += 1
        elif tag == "text":
            full_txt = _join_elem_text(elem)
            if full_txt:
                texts.append(full_txt)
        elif tag in ("use", "g") and elem.attrib.get("data-asset-id"):
            asset_instances.append(
                {
                    "asset_id": elem.attrib["data-asset-id"],
                    "node_id": elem.attrib.get("data-node-id"),
                    "stage_id": elem.attrib.get("data-stage-id") or elem.attrib.get("data-stage"),
                    "instance": elem.attrib.get("data-instance"),
                    "href": elem.attrib.get("href") or elem.attrib.get(f"{{{SVG_NS}}}href"),
                    "tag": tag,
                }
            )
        if tag == "g" and elem.attrib.get("data-node-id") and not elem.attrib.get("data-asset-id"):
            cx = _parse_float(elem.attrib.get("data-cx"))
            cy = _parse_float(elem.attrib.get("data-cy"))
            nodes.append(
                {
                    "node_id": elem.attrib["data-node-id"],
                    "stage_id": elem.attrib.get("data-stage-id") or elem.attrib.get("data-stage"),
                    "cx": cx,
                    "cy": cy,
                    "bbox": elem.attrib.get("data-bbox"),
                }
            )
        elif tag == "g" and (elem.attrib.get("data-stage") or elem.attrib.get("id")) and not elem.attrib.get("data-asset-id"):
            # Fallback structural group detection for native/restyled SVGs (with cumulative transforms!)
            rects = [ch for ch in elem if _local_tag(ch.tag) == "rect"]
            gtexts = [_join_elem_text(ch) for ch in elem if _local_tag(ch.tag) == "text"]
            gtexts = [t for t in gtexts if t]
            if rects and gtexts:
                r0 = rects[0]
                rx0 = _parse_float(r0.attrib.get("x")) or 0.0
                ry0 = _parse_float(r0.attrib.get("y")) or 0.0
                rw0 = _parse_float(r0.attrib.get("width")) or 0.0
                rh0 = _parse_float(r0.attrib.get("height")) or 0.0
                rmat = ctms.get(id(r0), ctms.get(id(elem), IDENTITY_MATRIX))
                gx, gy, gw, gh = transform_rect_bbox(rx0, ry0, rw0, rh0, rmat)
                stage_groups.append(
                    {
                        "node_id": elem.attrib.get("id") or f"group-{len(stage_groups)+1}",
                        "stage_id": elem.attrib.get("data-stage") or elem.attrib.get("data-stage-id"),
                        "cx": round(gx + gw / 2.0, 2),
                        "cy": round(gy + gh / 2.0, 2),
                        "bbox": f"{gx:.1f},{gy:.1f},{gw:.1f},{gh:.1f}",
                        "texts": gtexts,
                    }
                )

    if not nodes and stage_groups:
        nodes = [
            {k: g[k] for k in ("node_id", "stage_id", "cx", "cy", "bbox")}
            for g in stage_groups
        ]

    all_colors = Counter()
    all_colors.update(fills)
    all_colors.update(strokes)
    all_colors.update(stop_colors)

    info["colors"] = [c for c, _ in all_colors.most_common()]
    info["fill_colors"] = [c for c, _ in fills.most_common()]
    info["stroke_colors"] = [c for c, _ in strokes.most_common()]
    info["stop_colors"] = [c for c, _ in stop_colors.most_common()]
    info["font_families"] = [f for f, _ in fonts.most_common()]
    info["font_sizes"] = sorted(fsizes.keys())
    info["stroke_widths"] = sorted(swidths.keys())
    info["corner_radii"] = sorted(radii.keys())
    info["texts"] = texts
    info["symbols"] = symbols
    info["asset_instances"] = asset_instances
    info["nodes"] = nodes
    info["stage_groups"] = stage_groups

    # Check text-vs-host-container overflow using cumulative CTM (skips <defs>/<symbol>/<marker>/<clipPath>)
    parent_map: Dict[int, ET.Element] = {id(ch): par for par in root.iter() for ch in par}
    node_elem_boxes: Dict[int, Tuple[str, Tuple[float, float, float, float]]] = {}
    all_node_boxes: List[Tuple[str, Tuple[float, float, float, float]]] = []

    def _in_non_rendered_def(el: ET.Element) -> bool:
        cur = el
        while id(cur) in parent_map:
            cur = parent_map[id(cur)]
            if _local_tag(cur.tag) in ("defs", "symbol", "marker", "clipPath"):
                return True
        return False

    _LAYER_GROUP_IDS = {
        "figure-edges", "figure-header", "figure-legend",
        "figure-annotations", "figure-panels", "figure-nodes",
    }

    for elem in root.iter():
        if _local_tag(elem.tag) != "g" or _in_non_rendered_def(elem):
            continue
        if elem.attrib.get("data-asset-id"):
            continue
        gid = elem.attrib.get("id") or ""
        if gid in _LAYER_GROUP_IDS:
            continue
        nid = elem.attrib.get("data-node-id")
        if nid and elem.attrib.get("data-bbox"):
            bp = [float(v) for v in elem.attrib["data-bbox"].split(",") if v.strip()]
            if len(bp) == 4:
                b = (bp[0], bp[1], bp[2], bp[3])
                node_elem_boxes[id(elem)] = (nid, b)
                all_node_boxes.append((nid, b))
        elif elem.attrib.get("data-stage") or gid:
            # Skip layer containers that wrap child <g> nodes
            if any(_local_tag(ch.tag) == "g" and ch.attrib.get("data-node-id") for ch in elem):
                continue
            shapes = [ch for ch in elem if _local_tag(ch.tag) in ("rect", "ellipse", "polygon")]
            gtexts = [ch for ch in elem if _local_tag(ch.tag) == "text"]
            if shapes and gtexts:
                # Choose largest non-background shape with real node size (>=60x32, skips tiny edge-label halos)
                best_b = None
                best_area = 0.0
                for sh in shapes:
                    lb = shape_local_bbox(sh)
                    if not lb:
                        continue
                    wb = transform_rect_bbox(*lb, ctms.get(id(sh), IDENTITY_MATRIX))
                    is_bg = canvas_w > 0 and canvas_h > 0 and wb[2] >= canvas_w * 0.95 and wb[3] >= canvas_h * 0.95
                    if not is_bg and wb[2] >= 60.0 and wb[3] >= 32.0 and wb[2] * wb[3] > best_area:
                        best_area = wb[2] * wb[3]
                        best_b = wb
                if best_b:
                    gnid = gid or elem.attrib.get("data-stage") or f"group-{len(all_node_boxes)+1}"
                    node_elem_boxes[id(elem)] = (gnid, best_b)
                    all_node_boxes.append((gnid, best_b))

    text_overflows: List[Dict[str, Any]] = []
    for elem in root.iter():
        if _local_tag(elem.tag) != "text" or _in_non_rendered_def(elem):
            continue
        vis_lines = _extract_text_visual_lines(elem)
        if not vis_lines:
            continue
        smap = _parse_style_attr(elem.attrib.get("style", ""))
        fs = _parse_float(smap.get("font-size") or elem.attrib.get("font-size")) or 12.0
        ff = (smap.get("font-family") or elem.attrib.get("font-family") or "").strip().strip("'\"")
        fw = str(smap.get("font-weight") or elem.attrib.get("font-weight") or "")
        is_bold = fw in ("700", "bold", "600", "800")
        anchor = (smap.get("text-anchor") or elem.attrib.get("text-anchor") or "start").strip().lower()

        # Skip pill badge texts whose parent <g> contains a small badge rect right behind them
        tx_loc = _parse_float(elem.attrib.get("x")) or 0.0
        ty_loc = _parse_float(elem.attrib.get("y")) or 0.0
        tmat = ctms.get(id(elem), IDENTITY_MATRIX)
        wtx, wty = apply_matrix_point(tx_loc, ty_loc, tmat)
        sx = max(1e-6, math.hypot(tmat[0], tmat[1]))
        sy = max(1e-6, math.hypot(tmat[2], tmat[3]))

        # Locate enclosing node box: ancestor <g> first, then spatial containment
        host_nid: Optional[str] = None
        host_box: Optional[Tuple[float, float, float, float]] = None
        cur = elem
        while id(cur) in parent_map:
            cur = parent_map[id(cur)]
            if id(cur) in node_elem_boxes:
                host_nid, host_box = node_elem_boxes[id(cur)]
                break
        if host_box is None:
            for cand_nid, cand_box in all_node_boxes:
                bx, by, bw, bh = cand_box
                if bx <= wtx <= bx + bw and by <= wty <= by + bh:
                    host_nid, host_box = cand_nid, cand_box
                    break
        if host_box is None:
            continue

        bx, by, bw, bh = host_box
        line_widths = [estimate_text_width(ln, fs, bold=is_bold, font_family=ff) * sx for ln, _, _ in vis_lines]
        max_w = max(line_widths) if line_widths else 0.0
        # Compute vertical span from first line baseline to last line baseline
        cur_y = wty
        min_y_line = wty - fs * 0.85 * sy
        max_y_line = wty + fs * 0.25 * sy
        for idx_l, (_, _, dy_val) in enumerate(vis_lines):
            if idx_l > 0:
                cur_y += (dy_val if dy_val and abs(dy_val) > 0.1 else fs * 1.25) * sy
            min_y_line = min(min_y_line, cur_y - fs * 0.85 * sy)
            max_y_line = max(max_y_line, cur_y + fs * 0.25 * sy)

        # Horizontal bounds check (with 4px visual tolerance)
        tol = 4.0
        if anchor == "middle":
            left_x, right_x = wtx - max_w / 2.0, wtx + max_w / 2.0
        elif anchor == "end":
            left_x, right_x = wtx - max_w, wtx
        else:
            left_x, right_x = wtx, wtx + max_w

        horiz_overflow = max(0.0, bx - left_x, right_x - (bx + bw), max_w - bw)
        vert_overflow = max(0.0, by - min_y_line, max_y_line - (by + bh))
        if horiz_overflow > tol or vert_overflow > tol:
            text_overflows.append(
                {
                    "node_id": host_nid,
                    "text": " / ".join(ln for ln, _, _ in vis_lines)[:100],
                    "font_size": fs,
                    "lines": len(vis_lines),
                    "est_width": round(max_w, 1),
                    "box_width": round(bw, 1),
                    "horiz_overflow_px": round(horiz_overflow, 1),
                    "vert_overflow_px": round(vert_overflow, 1),
                }
            )
    info["text_overflows"] = text_overflows

    # Infer orientation from node centers if present, otherwise from aspect ratio
    pts = [(n["cx"], n["cy"]) for n in nodes if n["cx"] is not None and n["cy"] is not None]
    if len(pts) >= 2:
        xs = [pt[0] for pt in pts]
        ys = [pt[1] for pt in pts]
        x_span = max(xs) - min(xs)
        y_span = max(ys) - min(ys)
        if x_span > y_span * 1.25:
            info["inferred_orientation"] = "horizontal"
        elif y_span > x_span * 1.25:
            info["inferred_orientation"] = "vertical"
        else:
            info["inferred_orientation"] = "grid_or_cyclic"
    elif info["width"] and info["height"]:
        ratio = info["width"] / max(info["height"], 1.0)
        if ratio >= 1.2:
            info["inferred_orientation"] = "horizontal"
        elif ratio <= 0.85:
            info["inferred_orientation"] = "vertical"
        else:
            info["inferred_orientation"] = "square"

    return info


def encode_file_data_uri(path: Path | str) -> str:
    p = Path(path)
    ext = p.suffix.lower().lstrip(".")
    mime = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
        "gif": "image/gif",
        "svg": "image/svg+xml",
    }.get(ext, "application/octet-stream")
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def probe_svg_renderers() -> Dict[str, Any]:
    """Detect available SVG -> PNG rasterizers in the current environment."""
    available: List[str] = []
    details: Dict[str, Any] = {}

    for tool in ("rsvg-convert", "resvg", "inkscape", "magick", "convert", "chromium", "google-chrome", "chromium-browser", "msedge"):
        found = shutil.which(tool)
        if not found and os.name == "nt":
            win_cands = {
                "msedge": [
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                ],
                "google-chrome": [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                ],
            }.get(tool, [])
            for wc in win_cands:
                if Path(wc).exists():
                    found = wc
                    break
        if not found:
            continue
        # Guard against Windows System32/convert.exe (NTFS utility, not ImageMagick)
        if tool == "convert" and (os.name == "nt" or "system32" in found.lower()):
            continue
        if tool == "convert":
            try:
                ver = subprocess.run([found, "-version"], capture_output=True, text=True, timeout=3, check=False)
                if "imagemagick" not in (ver.stdout + ver.stderr).lower():
                    continue
            except Exception:
                continue
        available.append(tool)
        details[tool] = found

    for mod in ("cairosvg", "PIL", "cairo", "svgelements", "playwright", "resvg_py"):
        try:
            __import__(mod)
            available.append(f"python:{mod}")
            details[f"python:{mod}"] = True
        except Exception:
            details[f"python:{mod}"] = False

    preferred = None
    for cand in (
        "rsvg-convert",
        "python:cairosvg",
        "resvg",
        "python:resvg_py",
        "inkscape",
        "python:playwright",
        "chromium",
        "google-chrome",
        "chromium-browser",
        "msedge",
        "magick",
        "convert",
    ):
        if cand in available:
            preferred = cand
            break
    if preferred is None and "python:cairo" in available and "python:PIL" in available:
        preferred = "python:cairo+PIL"

    return {
        "preferred": preferred,
        "available": available,
        "details": details,
    }


def resolve_input_path(raw: str, search_roots: Sequence[Path]) -> Optional[Path]:
    """Resolve a relative or container-style path against candidate input roots."""
    if not raw or "://" in raw:
        return None
    p = Path(raw)
    if p.is_absolute() and p.exists():
        return p.resolve()
    clean = raw.lstrip("/")
    for root in search_roots:
        for cand in (root / raw, root / clean, root / Path(raw).name):
            if cand.exists():
                return cand.resolve()
    return None


# ---------------------------------------------------------------------------
# Terminology CSV/TSV loading and idempotent boundary-safe normalization
# ---------------------------------------------------------------------------

def _compile_term_pattern(term: str) -> re.Pattern:
    esc = re.escape(term)
    prefix = r"(?<![A-Za-z0-9_])" if term and re.match(r"[A-Za-z0-9_]", term[0]) else ""
    suffix = r"(?![A-Za-z0-9_])" if term and re.match(r"[A-Za-z0-9_]", term[-1]) else ""
    return re.compile(f"{prefix}{esc}{suffix}")


def load_terms_csv(path: Path | str) -> List[Dict[str, str]]:
    """Load alias -> canonical scientific terminology rules from CSV/TSV."""
    import csv as _csv

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Terminology file not found: {p}")
    raw = p.read_text(encoding="utf-8-sig")
    sample = raw[:2048]
    delim = "\t" if p.suffix.lower() == ".tsv" or ("\t" in sample and "," not in sample) else ","
    reader = _csv.DictReader(raw.splitlines(), delimiter=delim)
    rules: List[Dict[str, str]] = []
    if reader.fieldnames:
        fmap = {f.strip().lower(): f for f in reader.fieldnames if f}
        alias_col = next(
            (fmap[k] for k in ("alias", "from", "source", "variant", "non_canonical", "raw", "old", "wrong", "input", "term") if k in fmap),
            reader.fieldnames[0],
        )
        canon_col = next(
            (fmap[k] for k in ("canonical", "to", "target", "standard", "preferred", "normalized", "new", "correct", "replacement") if k in fmap),
            reader.fieldnames[1] if len(reader.fieldnames) > 1 else None,
        )
        notes_col = next((fmap[k] for k in ("notes", "note", "reason", "comment", "scope") if k in fmap), None)
        if canon_col:
            for row in reader:
                alias = (row.get(alias_col) or "").strip()
                canon = (row.get(canon_col) or "").strip()
                if alias and canon and alias != canon:
                    rules.append({
                        "alias": alias,
                        "canonical": canon,
                        "notes": (row.get(notes_col) or "").strip() if notes_col else "",
                    })
    # Sort by descending alias length so longer phrases replace before shorter tokens
    rules.sort(key=lambda r: len(r["alias"]), reverse=True)
    return rules


def _strip_trailing_paren(term: str) -> str:
    """Return canonical term with trailing parenthetical abbreviation (e.g. '（SSD）' or '(SSD)') removed."""
    return re.sub(r"\s*[（(][^（）()]{1,24}[）)]\s*$", "", term).strip()


def normalize_terms_text(text: str, term_rules: Sequence[Dict[str, str]]) -> Tuple[str, int]:
    """
    Idempotently replace non-canonical aliases with canonical terms.
    Protects already-canonical occurrences first and prevents compound suffix/prefix
    duplication (e.g. '状态空间' -> '状态空间对偶（SSD）' on '状态空间对偶架构'
    produces '状态空间对偶（SSD）架构' instead of '状态空间对偶（SSD）对偶架构').
    Returns (normalized_text, replacement_count).
    """
    if not text or not term_rules:
        return text, 0

    canonicals = sorted({r["canonical"] for r in term_rules if r.get("canonical")}, key=len, reverse=True)
    protected: List[str] = []

    def _mask_canon(m: re.Match) -> str:
        idx = len(protected)
        protected.append(m.group(0))
        return f"\x00CANON{idx}\x00"

    work = text
    for c in canonicals:
        work = _compile_term_pattern(c).sub(_mask_canon, work)

    total_repl = 0
    for rule in term_rules:
        alias = rule["alias"]
        canon = rule["canonical"]
        canon_core = _strip_trailing_paren(canon)
        pat = _compile_term_pattern(alias)

        # Compute candidate suffix (when canonical stem starts with alias) & prefix (when stem ends with alias)
        suffix_cands: List[str] = []
        for stem in (canon, canon_core):
            if stem and len(stem) > len(alias) and stem.startswith(alias):
                ext = stem[len(alias):]
                if ext.strip() and ext not in suffix_cands:
                    suffix_cands.append(ext)
        suffix_cands.sort(key=len, reverse=True)

        prefix_cands: List[str] = []
        for stem in (canon, canon_core):
            if stem and len(stem) > len(alias) and stem.endswith(alias):
                pre = stem[:-len(alias)]
                if pre.strip() and pre not in prefix_cands:
                    prefix_cands.append(pre)
        prefix_cands.sort(key=len, reverse=True)

        # Iterative left-to-right scan so absorbed overlapping suffixes/prefixes are cleanly consumed
        out_chunks: List[str] = []
        pos = 0
        while pos <= len(work):
            m = pat.search(work, pos)
            if not m:
                out_chunks.append(work[pos:])
                break
            start, end = m.start(), m.end()

            # Check prefix overlap right before match (e.g. '状态空间' before '对偶')
            pre_strip = 0
            if prefix_cands:
                cur_prefix_buf = "".join(out_chunks) + work[pos:start]
                for pre in prefix_cands:
                    if cur_prefix_buf.endswith(pre):
                        # Respect ASCII word boundary before prefix
                        char_before_idx = len(cur_prefix_buf) - len(pre) - 1
                        if pre[0].isascii() and pre[0].isalnum() and char_before_idx >= 0 and (
                            cur_prefix_buf[char_before_idx].isascii() and cur_prefix_buf[char_before_idx].isalnum()
                        ):
                            continue
                        pre_strip = len(pre)
                        break

            # Append text between pos and start (trimming absorbed prefix if any)
            seg = work[pos:start]
            if pre_strip > 0:
                if len(seg) >= pre_strip:
                    seg = seg[:-pre_strip]
                else:
                    rem = pre_strip - len(seg)
                    seg = ""
                    while rem > 0 and out_chunks:
                        last = out_chunks.pop()
                        if len(last) >= rem:
                            out_chunks.append(last[:-rem])
                            rem = 0
                        else:
                            rem -= len(last)
            out_chunks.append(seg)

            # Check suffix overlap right after match (e.g. '对偶' after '状态空间' in '状态空间对偶架构')
            new_end = end
            for ext in suffix_cands:
                if work.startswith(ext, end):
                    # If absorbed suffix ends with ASCII alphanumeric, ensure word boundary after it
                    end_idx = end + len(ext)
                    if ext[-1].isascii() and (ext[-1].isalnum() or ext[-1] == "_") and end_idx < len(work):
                        nxt = work[end_idx]
                        if nxt.isascii() and (nxt.isalnum() or nxt == "_"):
                            continue
                    new_end = end_idx
                    break

            # Mask inserted canonical so shorter subsequent rules never re-touch it
            mask_idx = len(protected)
            protected.append(canon)
            out_chunks.append(f"\x00CANON{mask_idx}\x00")
            total_repl += 1
            pos = new_end

        work = "".join(out_chunks)

    for idx, orig in enumerate(protected):
        work = work.replace(f"\x00CANON{idx}\x00", orig)

    return work, total_repl


def find_remaining_term_aliases(text: str, term_rules: Sequence[Dict[str, str]]) -> Dict[str, int]:
    """Return {alias: count} of standalone non-canonical aliases still present in text."""
    if not text or not term_rules:
        return {}
    canonicals = sorted({r["canonical"] for r in term_rules if r.get("canonical")}, key=len, reverse=True)
    work = text
    for idx, c in enumerate(canonicals):
        work = _compile_term_pattern(c).sub(f" __CANON_{idx}__ ", work)
    found: Dict[str, int] = {}
    for rule in term_rules:
        alias = rule["alias"]
        cnt = len(_compile_term_pattern(alias).findall(work))
        if cnt > 0:
            found[alias] = cnt
    return found


def apply_plan_patch(plan: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """
    Apply a compact (<1.5 KB) partial patch onto a multi-figure series_plan.json without
    rewriting the full plan (prevents 16,384-token truncation during compose / incremental edits).

    Supported patch forms:
    - Top-level single-figure shorthand:
        {"figure_id": "fig1", "title": "...", "node_updates": {"n2": {"label": "..."}}}
    - Dict of figure patches:
        {"figure_updates": {"fig1": {"subtitle": "...", "node_updates": {"n1": {"label": "..."}}}}}
    - List of figure patches / replacements / additions:
        {"figures": [{"figure_id": "fig2", "replace": true, ...}]}
    - Explicit add / remove / replace shorthands:
        {"add_figures": [...], "remove_figures": ["fig_old"], "replace_figure": {...}}
    """
    merged = copy.deepcopy(plan) if isinstance(plan, dict) else {}
    if not isinstance(patch, dict) or not patch:
        return merged

    if "series_id" in patch and patch["series_id"]:
        merged["series_id"] = patch["series_id"]

    figs: List[Dict[str, Any]] = list(merged.get("figures") or [])
    by_id: Dict[str, int] = {
        str(f.get("figure_id")): idx
        for idx, f in enumerate(figs)
        if isinstance(f, dict) and f.get("figure_id")
    }

    def _merge_nodes(existing_nodes: List[Dict[str, Any]], node_patch_list: Optional[List[Dict[str, Any]]], node_updates: Optional[Dict[str, Any]], replace_nodes: bool) -> List[Dict[str, Any]]:
        if replace_nodes and isinstance(node_patch_list, list):
            return copy.deepcopy(node_patch_list)
        nodes = copy.deepcopy(existing_nodes)
        id_map = {str(n.get("id")): i for i, n in enumerate(nodes) if isinstance(n, dict) and n.get("id") is not None}
        stage_map = {str(n.get("stage_id")): i for i, n in enumerate(nodes) if isinstance(n, dict) and n.get("stage_id")}

        if isinstance(node_patch_list, list):
            for np_item in node_patch_list:
                if not isinstance(np_item, dict):
                    continue
                nid = str(np_item.get("id")) if np_item.get("id") is not None else None
                if nid and nid in id_map:
                    nodes[id_map[nid]] = {**nodes[id_map[nid]], **copy.deepcopy(np_item)}
                else:
                    nodes.append(copy.deepcopy(np_item))
                    if nid:
                        id_map[nid] = len(nodes) - 1

        if isinstance(node_updates, dict):
            for key, upd in node_updates.items():
                if not isinstance(upd, dict):
                    continue
                kstr = str(key)
                target_idx: Optional[int] = None
                if kstr in id_map:
                    target_idx = id_map[kstr]
                elif kstr in stage_map:
                    target_idx = stage_map[kstr]
                elif kstr.isdigit() and 0 <= int(kstr) < len(nodes):
                    target_idx = int(kstr)
                if target_idx is not None:
                    nodes[target_idx] = {**nodes[target_idx], **copy.deepcopy(upd)}
        return nodes

    def _apply_one_figure(fpatch: Dict[str, Any], force_replace: bool = False) -> None:
        if not isinstance(fpatch, dict):
            return
        fid = str(fpatch.get("figure_id") or "").strip()
        if not fid:
            return
        is_replace = force_replace or bool(fpatch.get("replace"))
        clean_patch = {
            k: copy.deepcopy(v)
            for k, v in fpatch.items()
            if k not in ("replace", "replace_nodes", "node_updates", "add_preserved_elements")
        }
        if fid not in by_id or is_replace:
            new_fig = clean_patch
            new_fig["figure_id"] = fid
            if isinstance(fpatch.get("add_preserved_elements"), list):
                cur_p = list(new_fig.get("preserved_elements") or [])
                for p_item in fpatch["add_preserved_elements"]:
                    if p_item not in cur_p:
                        cur_p.append(p_item)
                new_fig["preserved_elements"] = cur_p
            if fid in by_id:
                figs[by_id[fid]] = new_fig
            else:
                by_id[fid] = len(figs)
                figs.append(new_fig)
            return

        idx = by_id[fid]
        cur = copy.deepcopy(figs[idx])
        old_nodes = list(cur.get("nodes") or [])
        old_len = len(old_nodes)
        old_exp = cur.get("expected_node_count")

        node_patch_list = clean_patch.pop("nodes", None) if "nodes" in clean_patch else None
        node_updates = fpatch.get("node_updates")
        replace_nodes = bool(fpatch.get("replace_nodes"))

        cur.update(clean_patch)
        if node_patch_list is not None or isinstance(node_updates, dict):
            new_nodes = _merge_nodes(old_nodes, node_patch_list, node_updates, replace_nodes)
            cur["nodes"] = new_nodes
            if "expected_node_count" not in clean_patch and (old_exp is None or old_exp == old_len):
                cur["expected_node_count"] = len(new_nodes)

        if isinstance(fpatch.get("add_preserved_elements"), list):
            cur_p = list(cur.get("preserved_elements") or [])
            for p_item in fpatch["add_preserved_elements"]:
                if p_item not in cur_p:
                    cur_p.append(p_item)
            cur["preserved_elements"] = cur_p

        figs[idx] = cur

    # 1. Removals first
    remove_ids = patch.get("remove_figures")
    if isinstance(remove_ids, list) and remove_ids:
        rem_set = {str(x) for x in remove_ids}
        figs = [f for f in figs if str(f.get("figure_id")) not in rem_set]
        by_id = {str(f.get("figure_id")): i for i, f in enumerate(figs) if isinstance(f, dict) and f.get("figure_id")}

    # 2. Top-level single-figure shorthand
    if patch.get("figure_id"):
        _apply_one_figure(patch)

    # 3. replace_figure / figure shorthand
    for skey, force_rep in (("replace_figure", True), ("figure", False)):
        sval = patch.get(skey)
        if isinstance(sval, dict):
            _apply_one_figure(sval, force_replace=force_rep)

    # 4. figure_updates dict: {figure_id: {...}}
    fupdates = patch.get("figure_updates")
    if isinstance(fupdates, dict):
        for fid, fupd in fupdates.items():
            if isinstance(fupd, dict):
                _apply_one_figure({"figure_id": fid, **fupd})

    # 5. figures list
    if isinstance(patch.get("figures"), list):
        for fitem in patch["figures"]:
            if isinstance(fitem, dict):
                _apply_one_figure(fitem)

    # 6. add_figures list
    if isinstance(patch.get("add_figures"), list):
        for fitem in patch["add_figures"]:
            if isinstance(fitem, dict):
                _apply_one_figure(fitem, force_replace=True)

    merged["figures"] = figs
    return merged
