#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
spec_parser.py — Schema-tolerant parser and normalizer for scientific artwork
export requirement JSON files.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union


def _dir_is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".mpl_write_probe_{os.getpid()}"
        probe.write_text("ok", encoding="ascii")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def ensure_writable_mplconfigdir() -> str:
    """Ensure MPLCONFIGDIR points to a writable directory BEFORE importing matplotlib.

    Prevents `[WinError 5]` / read-only cache-dir warnings in restricted Windows
    and Linux sandbox containers.
    """
    existing = os.environ.get("MPLCONFIGDIR", "").strip()
    if existing and _dir_is_writable(Path(existing)):
        return existing

    # Probe matplotlib's default config and cache directories if MPLCONFIGDIR is unset
    if not existing:
        default_dirs: List[Path] = []
        if os.name == "nt":
            local_app = os.environ.get("LOCALAPPDATA", "").strip()
            if local_app:
                default_dirs.append(Path(local_app) / "matplotlib")
            default_dirs.append(Path.home() / ".matplotlib")
        else:
            xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
            xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
            default_dirs.append((Path(xdg_cfg) / "matplotlib") if xdg_cfg else (Path.home() / ".config" / "matplotlib"))
            default_dirs.append((Path(xdg_cache) / "matplotlib") if xdg_cache else (Path.home() / ".cache" / "matplotlib"))
        if default_dirs and all(_dir_is_writable(d) for d in default_dirs):
            return str(default_dirs[0])

    shared_tmp = Path(tempfile.gettempdir()) / "sci_artwork_mplconfig"
    if _dir_is_writable(shared_tmp):
        os.environ["MPLCONFIGDIR"] = str(shared_tmp)
        return str(shared_tmp)

    fallback_tmp = tempfile.mkdtemp(prefix="sci_artwork_mpl_")
    os.environ["MPLCONFIGDIR"] = fallback_tmp
    return fallback_tmp

MM_PER_INCH = 25.4
PT_PER_INCH = 72.0
MM_PER_PT = MM_PER_INCH / PT_PER_INCH  # 0.352777...

_WRAPPER_KEYS = (
    "requirements",
    "requirement",
    "spec",
    "export_spec",
    "export",
    "target",
    "output",
    "figure",
    "constraints",
    "checks",
    "settings",
    "artwork",
)

_FORMAT_MAP = {
    "tif": "TIFF",
    "tiff": "TIFF",
    "pdf": "PDF",
    "eps": "EPS",
    "ps": "EPS",
}

_COLOR_MODE_MAP = {
    "rgb": "RGB",
    "srgb": "RGB",
    "rgb8": "RGB",
    "rgb24": "RGB",
    "adobe rgb": "RGB",
    "adobergb": "RGB",
    "rgba": "RGBA",
    "rgb+a": "RGBA",
    "cmyk": "CMYK",
    "gray": "GRAYSCALE",
    "grey": "GRAYSCALE",
    "gray8": "GRAYSCALE",
    "grayscale": "GRAYSCALE",
    "greyscale": "GRAYSCALE",
    "l": "GRAYSCALE",
    "mono": "GRAYSCALE",
    "monochrome": "GRAYSCALE",
    "b&w": "GRAYSCALE",
    "bw": "GRAYSCALE",
    "black_and_white": "GRAYSCALE",
    "黑白": "GRAYSCALE",
    "灰度": "GRAYSCALE",
}

_COMPRESSION_MAP = {
    "lzw": "lzw",
    "tiff_lzw": "lzw",
    "deflate": "deflate",
    "zip": "deflate",
    "flate": "deflate",
    "adobe_deflate": "deflate",
    "tiff_deflate": "deflate",
    "tiff_adobe_deflate": "deflate",
    "packbits": "packbits",
    "tiff_packbits": "packbits",
    "none": "none",
    "raw": "none",
    "uncompressed": "none",
    "lossless": "lossless",
    "jpeg": "jpeg",
    "jpg": "jpeg",
}


def to_mm(value: float, unit: str) -> float:
    u = unit.strip().lower()
    if u in ("mm", "millimeter", "millimeters", "millimetre", "millimetres"):
        return float(value)
    if u in ("cm", "centimeter", "centimeters", "centimetre", "centimetres"):
        return float(value) * 10.0
    if u in ("in", "inch", "inches"):
        return float(value) * MM_PER_INCH
    if u in ("pt", "pts", "point", "points"):
        return float(value) * MM_PER_PT
    raise ValueError(f"Unsupported length unit: {unit!r}")


def mm_to_inches(mm: float) -> float:
    return float(mm) / MM_PER_INCH


def mm_to_pt(mm: float) -> float:
    return float(mm) / MM_PER_PT


def _as_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if math.isnan(val) or math.isinf(val):
            return None
        return float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        # Strip leading comparison qualifiers like ">= 300 dpi", "<= 10 MB", "≥0.5 pt"
        for prefix in ("<=", ">=", "==", "≤", "≥", "~", "≈", "<", ">", "="):
            if s.startswith(prefix):
                s = s[len(prefix):].strip()
                break
        # Strip trailing common units (longest suffixes first to avoid partial matches)
        for suffix in (
            "millimeters", "millimetres", "centimeters", "centimetres",
            "inches", "inch", "points", "bytes", "byte",
            "pts", "dpi", "ppi", "mm", "cm", "in", "pt", "gb", "mb", "kb", "b", "%",
        ):
            if s.lower().endswith(suffix):
                s = s[: -len(suffix)].strip()
                break
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _as_bool(val: Any) -> Optional[bool]:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "yes", "1", "on", "allow", "allowed", "preserve", "keep", "required", "require", "enabled"):
            return True
        if low in ("false", "no", "0", "off", "disallow", "disallowed", "forbid", "forbidden", "none", "flatten", "flattened", "opaque", "disabled"):
            return False
    return None


def _collect_views(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Collect root dict plus common nested wrapper dicts in priority order."""
    views: List[Dict[str, Any]] = [raw]
    queue = [raw]
    seen = {id(raw)}
    while queue:
        cur = queue.pop(0)
        for k in _WRAPPER_KEYS:
            sub = cur.get(k)
            if isinstance(sub, dict) and id(sub) not in seen:
                seen.add(id(sub))
                views.append(sub)
                queue.append(sub)
    return views


def _lookup(views: List[Dict[str, Any]], *keys: str) -> Any:
    for v in views:
        for k in keys:
            if k in v and v[k] is not None:
                return v[k]
    return None


def _parse_length_field(val: Any, default_unit: str = "mm") -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return to_mm(float(val), default_unit)
    if isinstance(val, str):
        s = val.strip().lower()
        for unit in ("mm", "cm", "inches", "inch", "in", "pts", "pt"):
            if s.endswith(unit):
                num = _as_float(s[: -len(unit)])
                if num is not None:
                    return to_mm(num, unit)
        num = _as_float(s)
        if num is not None:
            return to_mm(num, default_unit)
        return None
    if isinstance(val, dict):
        num = _as_float(val.get("value", val.get("val", val.get("amount"))))
        unit = str(val.get("unit", default_unit))
        if num is not None:
            return to_mm(num, unit)
    return None


def _parse_size_bytes(val: Any, default_unit: str = "mb") -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, dict):
        if "max_bytes" in val and _as_float(val["max_bytes"]) is not None:
            return int(_as_float(val["max_bytes"]))
        if "max_kb" in val and _as_float(val["max_kb"]) is not None:
            return int(_as_float(val["max_kb"]) * 1024)
        if "max_mb" in val and _as_float(val["max_mb"]) is not None:
            return int(_as_float(val["max_mb"]) * 1024 * 1024)
        for vkey in ("max", "limit", "value", "max_size", "max_file_size"):
            if vkey in val and val[vkey] is not None:
                return _parse_size_bytes(val[vkey], str(val.get("unit", default_unit)))
        return None
    if isinstance(val, str):
        s = val.strip().lower()
        for prefix in ("<=", ">=", "==", "≤", "≥", "~", "≈", "<", ">", "="):
            if s.startswith(prefix):
                s = s[len(prefix):].strip()
                break
        for unit, mult in (("gb", 1024**3), ("mb", 1024**2), ("kb", 1024), ("bytes", 1), ("byte", 1), ("b", 1)):
            if s.endswith(unit):
                num = _as_float(s[: -len(unit)])
                if num is not None:
                    return int(num * mult)
        num = _as_float(s)
        if num is None:
            return None
        val = num
    num = _as_float(val)
    if num is None:
        return None
    u = default_unit.lower()
    if u in ("gb",):
        return int(num * 1024**3)
    if u in ("mb",):
        return int(num * 1024**2)
    if u in ("kb",):
        return int(num * 1024)
    return int(num)


def _sanitize_file_name(raw_name: str) -> str:
    """Keep clean relative output filename without leading slashes or parent traversal."""
    cleaned = raw_name.strip().replace("\\", "/")
    while cleaned.startswith("/"):
        cleaned = cleaned[1:]
    parts = [p for p in cleaned.split("/") if p not in ("", ".", "..")]
    if not parts:
        raise ValueError(f"Invalid output file_name: {raw_name!r}")
    return "/".join(parts)


def _parse_dimension_pair_string(val: str, default_unit: str = "mm") -> Optional[Tuple[float, float]]:
    """Parse dimension pair strings like '89x65 mm', '89 × 65 mm', '3.5 x 2.5 in'."""
    import re as _re
    s = val.strip().lower()
    m = _re.match(
        r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(mm|cm|inches|inch|in|pts|pt)?\s*[x×*]\s*"
        r"([0-9]+(?:\.[0-9]+)?)\s*(mm|cm|inches|inch|in|pts|pt)?\s*$",
        s,
    )
    if not m:
        return None
    w_val, w_u, h_val, h_u = m.group(1), m.group(2), m.group(3), m.group(4)
    unit_h = h_u or w_u or default_unit
    unit_w = w_u or h_u or default_unit
    return to_mm(float(w_val), unit_w), to_mm(float(h_val), unit_h)


@dataclass
class ExportSpec:
    # Core identity
    file_name: str
    format: str  # "TIFF", "PDF", "EPS"
    journal: Optional[str] = None
    raw_config: Dict[str, Any] = field(default_factory=dict)

    # Physical dimensions (mm)
    width_mm: Optional[float] = None
    height_mm: Optional[float] = None
    min_width_mm: Optional[float] = None
    max_width_mm: Optional[float] = None
    min_height_mm: Optional[float] = None
    max_height_mm: Optional[float] = None
    size_tolerance_mm: float = 0.5
    size_tolerance_pct: Optional[float] = None
    size_specified: bool = False

    # Resolution (DPI)
    target_dpi: Optional[float] = None
    min_dpi: Optional[float] = None
    max_dpi: Optional[float] = None
    dpi_tolerance: float = 1.0
    embedded_image_min_dpi: Optional[float] = None
    dpi_specified: bool = False

    # Color mode
    color_mode: Optional[str] = None  # "RGB", "RGBA", "CMYK", "GRAYSCALE"
    color_mode_specified: bool = False
    icc_profile: Optional[str] = None
    background_color: str = "#FFFFFF"

    # Compression
    compression: Optional[str] = None  # "lzw", "deflate", "packbits", "none", "lossless"
    compression_allowed: Optional[List[str]] = None
    compression_specified: bool = False

    # Fonts & text
    font_families: List[str] = field(default_factory=list)
    font_family_specified: bool = False
    embed_fonts: Optional[bool] = None
    font_embed_specified: bool = False
    editable_text: Optional[bool] = None  # True -> pdf/ps.fonttype=42, disallow Type3
    outline_fonts: bool = False
    allow_type3_fonts: Optional[bool] = None
    min_font_size_pt: Optional[float] = None
    max_font_size_pt: Optional[float] = None

    # Transparency
    allow_transparency: Optional[bool] = None
    flatten_transparency: Optional[bool] = None
    transparency_specified: bool = False

    # Line widths (pt)
    min_line_width_pt: Optional[float] = None
    max_line_width_pt: Optional[float] = None

    # Vector preservation
    preserve_vector: Optional[bool] = None
    vector_specified: bool = False
    disallow_full_page_raster: bool = True

    # File size
    max_file_size_bytes: Optional[int] = None
    max_file_size_mb: Optional[float] = None
    min_file_size_bytes: int = 100

    # Visual integrity
    check_clipping: bool = True
    check_missing_glyphs: bool = True
    check_text_overlap: bool = True
    margin_mm: float = 1.5

    # Metadata
    case_id: Optional[str] = None
    parse_notes: List[str] = field(default_factory=list)

    @property
    def effective_render_dpi(self) -> float:
        if self.target_dpi is not None:
            return float(self.target_dpi)
        if self.min_dpi is not None:
            return float(self.min_dpi)
        return 300.0

    @property
    def effective_color_mode(self) -> str:
        if self.color_mode:
            return self.color_mode
        if self.format == "TIFF" and self.allow_transparency is True:
            return "RGBA"
        return "RGB"

    @property
    def should_flatten_transparency(self) -> bool:
        if self.flatten_transparency is True:
            return True
        if self.allow_transparency is False:
            return True
        if self.format == "EPS":
            return True
        if self.format == "TIFF" and self.effective_color_mode != "RGBA" and self.allow_transparency is not True:
            return True
        return False

    @property
    def effective_tiff_compression(self) -> str:
        if self.compression in ("lzw", "deflate", "packbits", "none", "jpeg"):
            return self.compression
        if self.compression == "lossless":
            return "lzw"
        if self.compression_allowed:
            for pref in ("lzw", "deflate", "packbits", "none"):
                if pref in self.compression_allowed:
                    return pref
            return self.compression_allowed[0]
        return "lzw"

    @property
    def effective_preserve_vector(self) -> bool:
        if self.preserve_vector is not None:
            return self.preserve_vector
        return self.format in ("PDF", "EPS")

    @property
    def effective_embed_fonts(self) -> bool:
        if self.embed_fonts is not None:
            return self.embed_fonts
        return self.format in ("PDF", "EPS")


def parse_spec_file(path: Union[str, Path]) -> ExportSpec:
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError(f"Requirements JSON must be an object, got {type(raw).__name__}")
    return parse_spec_dict(raw, default_stem=p.stem)


def parse_spec_dict(raw: Dict[str, Any], default_stem: str = "figure") -> ExportSpec:
    views = _collect_views(raw)
    notes: List[str] = []

    # 1. Format & file_name
    raw_file_name = _lookup(views, "file_name", "filename", "output_file", "output_filename", "target_file", "artwork_file")
    raw_fmt = _lookup(views, "format", "file_format", "output_format", "target_format")

    fmt: Optional[str] = None
    if isinstance(raw_fmt, str) and raw_fmt.strip():
        fmt = _FORMAT_MAP.get(raw_fmt.strip().lower().lstrip("."))
        if not fmt:
            raise ValueError(f"Unsupported format in requirements JSON: {raw_fmt!r}")

    file_name: Optional[str] = _sanitize_file_name(raw_file_name) if isinstance(raw_file_name, str) and raw_file_name.strip() else None
    if file_name and not fmt:
        ext = Path(file_name).suffix.lower().lstrip(".")
        fmt = _FORMAT_MAP.get(ext)
    if not fmt:
        fmt = "PDF"
        notes.append("No format or recognized extension specified; defaulted to PDF.")
    if not file_name:
        ext_map = {"TIFF": ".tif", "PDF": ".pdf", "EPS": ".eps"}
        file_name = f"{default_stem}{ext_map[fmt]}"
        notes.append(f"No file_name specified; defaulted to {file_name}.")

    spec = ExportSpec(file_name=file_name, format=fmt, raw_config=raw, parse_notes=notes)
    raw_journal = _lookup(views, "journal", "publication")
    if isinstance(raw_journal, str) and raw_journal.strip():
        spec.journal = raw_journal.strip()
    cid = _lookup(views, "case_id", "id", "task_id")
    if isinstance(cid, str) and cid.strip():
        spec.case_id = cid.strip()

    # 2. Physical dimensions
    dim_obj = _lookup(views, "physical_size", "physical_dimensions", "dimensions", "size", "page_size")
    dim_views = [dim_obj] + views if isinstance(dim_obj, dict) else views
    dim_unit_val = (dim_obj.get("unit") if isinstance(dim_obj, dict) else None) or _lookup(views, "size_unit", "dimension_unit")
    default_unit = str(dim_unit_val or "mm")

    if isinstance(dim_obj, str):
        pair = _parse_dimension_pair_string(dim_obj, default_unit)
        if pair is not None:
            spec.width_mm, spec.height_mm = pair

    # Pair arrays or nested {width, height} dicts e.g. size_mm: [89, 65] or {"width": 89, "height": 65}
    for arr_key, arr_unit in (
        ("size_mm", "mm"),
        ("dimensions_mm", "mm"),
        ("physical_size_mm", "mm"),
        ("page_size_mm", "mm"),
        ("size_cm", "cm"),
        ("size_in", "in"),
        ("figsize_in", "in"),
        ("figsize", "in"),
        ("size_pt", "pt"),
    ):
        arr = _lookup(dim_views, arr_key)
        if isinstance(arr, (list, tuple)) and len(arr) == 2:
            w = _parse_length_field(arr[0], arr_unit)
            h = _parse_length_field(arr[1], arr_unit)
            if w is not None and spec.width_mm is None:
                spec.width_mm = w
            if h is not None and spec.height_mm is None:
                spec.height_mm = h
        elif isinstance(arr, dict):
            w = _parse_length_field(arr.get("width", arr.get("w")), arr_unit)
            h = _parse_length_field(arr.get("height", arr.get("h")), arr_unit)
            if w is not None and spec.width_mm is None:
                spec.width_mm = w
            if h is not None and spec.height_mm is None:
                spec.height_mm = h
        elif isinstance(arr, str):
            pair = _parse_dimension_pair_string(arr, arr_unit)
            if pair is not None:
                if spec.width_mm is None:
                    spec.width_mm = pair[0]
                if spec.height_mm is None:
                    spec.height_mm = pair[1]

    # Explicit unit scalar keys
    for key, unit, attr in (
        ("width_mm", "mm", "width_mm"),
        ("height_mm", "mm", "height_mm"),
        ("width_cm", "cm", "width_mm"),
        ("height_cm", "cm", "height_mm"),
        ("width_in", "in", "width_mm"),
        ("height_in", "in", "height_mm"),
        ("width_inch", "in", "width_mm"),
        ("height_inch", "in", "height_mm"),
        ("width_inches", "in", "width_mm"),
        ("height_inches", "in", "height_mm"),
        ("width_pt", "pt", "width_mm"),
        ("height_pt", "pt", "height_mm"),
        ("min_width_mm", "mm", "min_width_mm"),
        ("max_width_mm", "mm", "max_width_mm"),
        ("min_height_mm", "mm", "min_height_mm"),
        ("max_height_mm", "mm", "max_height_mm"),
        ("min_width_in", "in", "min_width_mm"),
        ("max_width_in", "in", "max_width_mm"),
        ("min_height_in", "in", "min_height_mm"),
        ("max_height_in", "in", "max_height_mm"),
        ("min_width_cm", "cm", "min_width_mm"),
        ("max_width_cm", "cm", "max_width_mm"),
        ("min_height_cm", "cm", "min_height_mm"),
        ("max_height_cm", "cm", "max_height_mm"),
    ):
        val = _lookup(dim_views, key)
        if val is not None and getattr(spec, attr) is None:
            parsed = _parse_length_field(val, unit)
            if parsed is not None:
                setattr(spec, attr, parsed)

    # Generic width / height using default_unit
    if spec.width_mm is None:
        raw_w = _lookup(dim_views, "width", "target_width")
        if raw_w is not None:
            spec.width_mm = _parse_length_field(raw_w, default_unit)
    if spec.height_mm is None:
        raw_h = _lookup(dim_views, "height", "target_height")
        if raw_h is not None:
            spec.height_mm = _parse_length_field(raw_h, default_unit)

    # Range arrays
    for rkey, lo_attr, hi_attr, runit in (
        ("width_range_mm", "min_width_mm", "max_width_mm", "mm"),
        ("height_range_mm", "min_height_mm", "max_height_mm", "mm"),
        ("width_range_in", "min_width_mm", "max_width_mm", "in"),
        ("height_range_in", "min_height_mm", "max_height_mm", "in"),
    ):
        rng = _lookup(dim_views, rkey)
        if isinstance(rng, (list, tuple)) and len(rng) == 2:
            lo = _parse_length_field(rng[0], runit)
            hi = _parse_length_field(rng[1], runit)
            if lo is not None and getattr(spec, lo_attr) is None:
                setattr(spec, lo_attr, lo)
            if hi is not None and getattr(spec, hi_attr) is None:
                setattr(spec, hi_attr, hi)

    tol_mm = _lookup(dim_views, "size_tolerance_mm", "dimension_tolerance_mm", "physical_size_tolerance_mm", "tolerance_mm")
    if tol_mm is not None and _as_float(tol_mm) is not None:
        spec.size_tolerance_mm = float(_as_float(tol_mm))
    else:
        tol_in = _lookup(dim_views, "size_tolerance_in", "tolerance_in")
        if tol_in is not None and _as_float(tol_in) is not None:
            spec.size_tolerance_mm = float(_as_float(tol_in)) * MM_PER_INCH
        elif isinstance(dim_obj, dict) and "tolerance" in dim_obj:
            t_parsed = _parse_length_field(dim_obj["tolerance"], default_unit)
            if t_parsed is not None:
                spec.size_tolerance_mm = t_parsed

    tol_pct = _lookup(dim_views, "size_tolerance_pct", "dimension_tolerance_pct", "tolerance_pct")
    if tol_pct is not None and _as_float(tol_pct) is not None:
        spec.size_tolerance_pct = float(_as_float(tol_pct))

    spec.size_specified = any(
        x is not None
        for x in (spec.width_mm, spec.height_mm, spec.min_width_mm, spec.max_width_mm, spec.min_height_mm, spec.max_height_mm)
    )

    # 3. Resolution / DPI
    res_obj = _lookup(views, "resolution", "dpi_requirement")
    res_views = [res_obj] + views if isinstance(res_obj, dict) else views
    if isinstance(res_obj, (int, float, str)):
        v = _as_float(res_obj)
        if v is not None:
            if isinstance(res_obj, str) and res_obj.strip().startswith((">=", "≥", ">")):
                spec.min_dpi = v
            else:
                spec.target_dpi = v
    elif isinstance(res_obj, dict):
        # Support generic keys strictly inside res_obj (e.g. {"min": 300, "max": 600, "target": 300})
        t_val = _lookup([res_obj], "target", "value", "exact")
        if t_val is not None and _as_float(t_val) is not None:
            spec.target_dpi = float(_as_float(t_val))
        lo_val = _lookup([res_obj], "min", "minimum")
        if lo_val is not None and _as_float(lo_val) is not None:
            spec.min_dpi = float(_as_float(lo_val))
        hi_val = _lookup([res_obj], "max", "maximum")
        if hi_val is not None and _as_float(hi_val) is not None:
            spec.max_dpi = float(_as_float(hi_val))
        emb_val = _lookup([res_obj], "embedded_min", "embedded_min_dpi")
        if emb_val is not None and _as_float(emb_val) is not None:
            spec.embedded_image_min_dpi = float(_as_float(emb_val))

    for key in ("dpi", "target_dpi", "resolution_dpi", "raster_dpi", "export_dpi"):
        val = _lookup(res_views, key)
        if val is not None and spec.target_dpi is None:
            if isinstance(val, dict):
                spec.target_dpi = _as_float(val.get("target", val.get("value", val.get("exact"))))
                if spec.min_dpi is None:
                    spec.min_dpi = _as_float(val.get("min", val.get("min_dpi")))
                if spec.max_dpi is None:
                    spec.max_dpi = _as_float(val.get("max", val.get("max_dpi")))
            elif isinstance(val, str) and val.strip().startswith((">=", "≥", ">")):
                v = _as_float(val)
                if v is not None and spec.min_dpi is None:
                    spec.min_dpi = v
            else:
                spec.target_dpi = _as_float(val)

    min_dpi = _lookup(res_views, "min_dpi", "minimum_dpi", "min_resolution_dpi")
    if min_dpi is not None and _as_float(min_dpi) is not None and spec.min_dpi is None:
        spec.min_dpi = float(_as_float(min_dpi))
    max_dpi = _lookup(res_views, "max_dpi", "maximum_dpi", "max_resolution_dpi")
    if max_dpi is not None and _as_float(max_dpi) is not None and spec.max_dpi is None:
        spec.max_dpi = float(_as_float(max_dpi))
    dpi_tol = _lookup(res_views, "dpi_tolerance", "resolution_tolerance")
    if dpi_tol is not None and _as_float(dpi_tol) is not None:
        spec.dpi_tolerance = float(_as_float(dpi_tol))
    emb_dpi = _lookup(res_views, "embedded_image_min_dpi", "bitmap_min_dpi", "raster_min_dpi")
    if emb_dpi is not None and _as_float(emb_dpi) is not None and spec.embedded_image_min_dpi is None:
        spec.embedded_image_min_dpi = float(_as_float(emb_dpi))

    if spec.target_dpi is None and spec.min_dpi is not None:
        spec.target_dpi = spec.min_dpi
    spec.dpi_specified = any(x is not None for x in (spec.target_dpi, spec.min_dpi, spec.max_dpi, spec.embedded_image_min_dpi))

    # 4. Color mode & background (generic key 'mode' only searched inside color_obj!)
    color_obj = _lookup(views, "color", "color_spec", "color_management")
    color_views = [color_obj] + views if isinstance(color_obj, dict) else views
    raw_cm = _lookup(color_views, "color_mode", "color_space", "colorspace")
    if raw_cm is None and isinstance(color_obj, dict):
        raw_cm = _lookup([color_obj], "mode", "space", "model")
    if raw_cm is None and isinstance(color_obj, str):
        raw_cm = color_obj
    if isinstance(raw_cm, str) and raw_cm.strip():
        low = raw_cm.strip().lower()
        if low == "srgb":
            spec.icc_profile = "sRGB"
        elif low in ("adobe rgb", "adobergb"):
            spec.icc_profile = "AdobeRGB"
        mapped = _COLOR_MODE_MAP.get(low)
        if mapped:
            spec.color_mode = mapped
            spec.color_mode_specified = True
        else:
            notes.append(f"Unrecognized color_mode {raw_cm!r}; preserving raw value.")
            spec.color_mode = raw_cm.strip().upper()
            spec.color_mode_specified = True

    icc = _lookup(color_views, "icc_profile", "color_profile")
    if isinstance(icc, str) and icc.strip():
        spec.icc_profile = icc.strip()
    bg = _lookup(color_views, "background_color", "background", "bg_color", "facecolor")
    if isinstance(bg, str) and bg.strip():
        spec.background_color = bg.strip()

    # 5. Compression (supports scalar, list, bool, or nested dict e.g. {"method": "lzw"})
    raw_comp = _lookup(views, "compression", "tiff_compression", "compress")
    if isinstance(raw_comp, dict):
        allowed_sub = raw_comp.get("allowed") or raw_comp.get("options")
        if isinstance(allowed_sub, list):
            raw_comp = allowed_sub
        else:
            raw_comp = _lookup([raw_comp], "method", "type", "codec", "scheme", "value", "compression", "mode")
    if isinstance(raw_comp, list):
        allowed = []
        for item in raw_comp:
            if isinstance(item, str):
                m = _COMPRESSION_MAP.get(item.strip().lower())
                if m:
                    allowed.append(m)
        if allowed:
            spec.compression_allowed = allowed
            spec.compression = allowed[0]
            spec.compression_specified = True
    elif isinstance(raw_comp, bool):
        spec.compression = "lzw" if raw_comp else "none"
        spec.compression_specified = True
    elif isinstance(raw_comp, str) and raw_comp.strip():
        mapped = _COMPRESSION_MAP.get(raw_comp.strip().lower())
        if mapped:
            spec.compression = mapped
            spec.compression_specified = True
        else:
            spec.compression = raw_comp.strip().lower()
            spec.compression_specified = True

    # 6. Fonts (supports official S06 string values: "embed" | "outline", or font family name, or dict)
    font_obj = _lookup(views, "fonts", "font", "typography", "text")
    font_views = [font_obj] + views if isinstance(font_obj, dict) else views
    _FONT_EMBED_KEYWORDS = {"embed", "embedded", "truetype", "type42", "ttf", "embedded_truetype"}
    _FONT_OUTLINE_KEYWORDS = {"outline", "outlines", "curve", "curves", "path", "paths", "vectorize", "convert_to_outlines"}

    raw_ff = _lookup(font_views, "font_family", "preferred_fonts", "allowed_fonts", "typeface")
    if raw_ff is None and isinstance(font_obj, dict):
        raw_ff = _lookup([font_obj], "family", "families")
    if isinstance(font_obj, str) and font_obj.strip():
        f_low = font_obj.strip().lower()
        if f_low in _FONT_EMBED_KEYWORDS:
            spec.embed_fonts = True
            spec.editable_text = True
            spec.allow_type3_fonts = False
            spec.outline_fonts = False
            spec.font_embed_specified = True
        elif f_low in _FONT_OUTLINE_KEYWORDS:
            spec.outline_fonts = True
            spec.embed_fonts = False
            spec.editable_text = False
            spec.font_embed_specified = True
        elif raw_ff is None:
            raw_ff = font_obj
    if isinstance(raw_ff, str) and raw_ff.strip():
        if raw_ff.strip().lower() not in (_FONT_EMBED_KEYWORDS | _FONT_OUTLINE_KEYWORDS):
            spec.font_families = [x.strip() for x in raw_ff.split(",") if x.strip()]
            spec.font_family_specified = True
    elif isinstance(raw_ff, list):
        spec.font_families = [str(x).strip() for x in raw_ff if str(x).strip()]
        if spec.font_families:
            spec.font_family_specified = True

    raw_embed = _lookup(font_views, "embed_fonts", "font_embed", "fonts_embedded")
    if raw_embed is None and isinstance(font_obj, dict):
        raw_embed = _lookup([font_obj], "embed", "embedded")
    if raw_embed is not None:
        b = _as_bool(raw_embed)
        if b is not None:
            spec.embed_fonts = b
            spec.font_embed_specified = True

    raw_editable = _lookup(font_views, "editable_text", "editable_fonts", "keep_text_editable", "preserve_text", "preserve_fonts")
    if raw_editable is None and isinstance(font_obj, dict):
        raw_editable = _lookup([font_obj], "editable")
    if raw_editable is not None:
        b = _as_bool(raw_editable)
        if b is not None:
            spec.editable_text = b

    raw_outline = _lookup(font_views, "outline_fonts", "text_as_path", "convert_text_to_outlines", "fonts_as_paths")
    if raw_outline is None and isinstance(font_obj, dict):
        raw_outline = _lookup([font_obj], "outline", "outlines")
    if raw_outline is not None:
        b = _as_bool(raw_outline)
        if b is not None:
            spec.outline_fonts = b

    raw_ft = _lookup(font_views, "font_type", "pdf_fonttype", "ps_fonttype")
    if raw_ft is None and isinstance(font_obj, dict):
        raw_ft = _lookup([font_obj], "type")
    if raw_ft is not None:
        s = str(raw_ft).strip().lower()
        if s in ("42", "truetype", "ttf", "type42", "embedded_truetype"):
            spec.editable_text = True
            spec.allow_type3_fonts = False
            spec.embed_fonts = True
            spec.font_embed_specified = True
        elif s in ("outline", "outlines", "path", "paths", "curves"):
            spec.outline_fonts = True
        elif s in ("3", "type3"):
            spec.allow_type3_fonts = True

    raw_t3 = _lookup(font_views, "allow_type3_fonts", "allow_type3")
    if raw_t3 is not None:
        spec.allow_type3_fonts = _as_bool(raw_t3)

    min_fs = _lookup(font_views, "min_font_size_pt", "min_font_pt", "min_font_size")
    if min_fs is None and isinstance(font_obj, dict):
        min_fs = _lookup([font_obj], "min_size_pt", "min_pt", "min_size", "min")
    if min_fs is not None and _as_float(min_fs) is not None:
        spec.min_font_size_pt = float(_as_float(min_fs))
    max_fs = _lookup(font_views, "max_font_size_pt", "max_font_pt", "max_font_size")
    if max_fs is None and isinstance(font_obj, dict):
        max_fs = _lookup([font_obj], "max_size_pt", "max_pt", "max_size", "max")
    if max_fs is not None and _as_float(max_fs) is not None:
        spec.max_font_size_pt = float(_as_float(max_fs))

    # 7. Transparency (generic keys 'allow', 'flatten' scoped inside trans_obj)
    trans_obj = _lookup(views, "transparency", "alpha")
    trans_views = [trans_obj] + views if isinstance(trans_obj, dict) else views
    if isinstance(trans_obj, bool):
        spec.allow_transparency = trans_obj
        spec.flatten_transparency = not trans_obj
        spec.transparency_specified = True
    elif isinstance(trans_obj, str) and trans_obj.strip():
        low = trans_obj.strip().lower()
        if low in ("flatten", "flattened", "none", "disallow", "disallowed", "no", "false", "opaque", "remove", "forbid"):
            spec.allow_transparency = False
            spec.flatten_transparency = True
            spec.transparency_specified = True
        elif low in ("preserve", "allow", "allowed", "yes", "true", "keep", "native"):
            spec.allow_transparency = True
            spec.flatten_transparency = False
            spec.transparency_specified = True

    raw_allow_t = _lookup(trans_views, "transparency_allowed", "allow_transparency", "preserve_transparency", "allow_alpha")
    if raw_allow_t is None and isinstance(trans_obj, dict):
        raw_allow_t = _lookup([trans_obj], "allow", "allowed", "preserve")
    if raw_allow_t is not None:
        b = _as_bool(raw_allow_t)
        if b is not None:
            spec.allow_transparency = b
            if spec.flatten_transparency is None:
                spec.flatten_transparency = not b
            spec.transparency_specified = True
    raw_flat_t = _lookup(trans_views, "flatten_transparency", "remove_transparency", "no_transparency")
    if raw_flat_t is None and isinstance(trans_obj, dict):
        raw_flat_t = _lookup([trans_obj], "flatten", "remove")
    if raw_flat_t is not None:
        b = _as_bool(raw_flat_t)
        if b is not None:
            spec.flatten_transparency = b
            if spec.allow_transparency is None:
                spec.allow_transparency = not b
            spec.transparency_specified = True

    # 8. Line widths (generic keys 'min', 'max', 'min_pt', 'max_pt' scoped inside lw_obj)
    def _parse_pt_scalar(val: Any) -> Optional[float]:
        if val is None or isinstance(val, (bool, dict, list)):
            return None
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, str):
            s = val.strip().lower()
            for prefix in ("<=", ">=", "==", "≤", "≥", "~", "≈", "<", ">", "="):
                if s.startswith(prefix):
                    s = s[len(prefix):].strip()
                    break
            for unit in ("mm", "cm", "inches", "inch", "in"):
                if s.endswith(unit):
                    num = _as_float(s[: -len(unit)])
                    if num is not None:
                        return to_mm(num, unit) / MM_PER_PT
            return _as_float(s)
        return None

    lw_obj = _lookup(views, "line_width", "linewidth", "stroke_width", "lines")
    lw_views = [lw_obj] + views if isinstance(lw_obj, dict) else views
    min_lw = _lookup(lw_views, "min_line_width_pt", "min_linewidth_pt", "min_stroke_width_pt", "min_line_width")
    if min_lw is None and isinstance(lw_obj, dict):
        min_lw = _lookup([lw_obj], "min_pt", "min", "minimum")
    if min_lw is not None:
        parsed_min = _parse_pt_scalar(min_lw)
        if parsed_min is not None:
            spec.min_line_width_pt = parsed_min
    elif lw_obj is not None and not isinstance(lw_obj, (dict, list, bool)):
        parsed_scalar = _parse_pt_scalar(lw_obj)
        if parsed_scalar is not None:
            spec.min_line_width_pt = parsed_scalar
            spec.parse_notes.append(f"Interpreted scalar line_width ({lw_obj!r}) as min_line_width_pt={parsed_scalar}.")
    max_lw = _lookup(lw_views, "max_line_width_pt", "max_linewidth_pt", "max_stroke_width_pt", "max_line_width")
    if max_lw is None and isinstance(lw_obj, dict):
        max_lw = _lookup([lw_obj], "max_pt", "max", "maximum")
    if max_lw is not None:
        parsed_max = _parse_pt_scalar(max_lw)
        if parsed_max is not None:
            spec.max_line_width_pt = parsed_max

    # 9. Vector preservation
    vec_val = _lookup(views, "preserve_vector", "vector", "keep_vector", "require_vector", "vector_graphics")
    if vec_val is not None:
        b = _as_bool(vec_val)
        if b is not None:
            spec.preserve_vector = b
            spec.vector_specified = True
    raw_no_raster = _lookup(views, "disallow_full_page_raster", "no_full_page_raster")
    if raw_no_raster is not None:
        b = _as_bool(raw_no_raster)
        if b is not None:
            spec.disallow_full_page_raster = b

    # 10. File size limits (including scalar 'max_file_size': '5 MB')
    fs_obj = _lookup(views, "file_size", "size_limit", "max_size", "max_file_size", "file_size_limit", "file_size_max")
    if isinstance(fs_obj, dict):
        spec.max_file_size_bytes = _parse_size_bytes(fs_obj)
    elif fs_obj is not None:
        spec.max_file_size_bytes = _parse_size_bytes(fs_obj, "mb")

    for key, unit in (
        ("max_file_size_bytes", "b"),
        ("max_size_bytes", "b"),
        ("max_file_size_kb", "kb"),
        ("max_size_kb", "kb"),
        ("max_file_size_mb", "mb"),
        ("max_size_mb", "mb"),
        ("file_size_max_mb", "mb"),
        ("file_size_limit_mb", "mb"),
    ):
        val = _lookup(views, key)
        if val is not None and spec.max_file_size_bytes is None:
            spec.max_file_size_bytes = _parse_size_bytes(val, unit)

    if spec.max_file_size_bytes is not None:
        spec.max_file_size_mb = round(spec.max_file_size_bytes / (1024 * 1024), 6)

    # 11. Visual integrity
    margin_val = _lookup(views, "margin_mm", "min_margin_mm", "safe_margin_mm")
    if margin_val is not None and _as_float(margin_val) is not None:
        spec.margin_mm = max(0.0, float(_as_float(margin_val)))

    return spec
