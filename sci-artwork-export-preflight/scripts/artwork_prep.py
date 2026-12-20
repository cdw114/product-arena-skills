#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
artwork_prep.py — Safe plotting-script loader, font/glyph auditor, stroke-width
enforcer, transparency flattener, embedded-bitmap resolution auditor, and
fixed-canvas layout reflow solver.
"""
from __future__ import annotations

import contextlib
import importlib.util
import logging
import math
import os
import re
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from spec_parser import ExportSpec, MM_PER_INCH, ensure_writable_mplconfigdir, mm_to_inches

ensure_writable_mplconfigdir()

import numpy as np
import matplotlib

matplotlib.use("Agg", force=True)
import matplotlib.colors as mcolors
import matplotlib.font_manager as fm
import matplotlib.ft2font as ft2font
import matplotlib.pyplot as plt
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import Collection
from matplotlib.colors import ListedColormap
from matplotlib.figure import Figure
from matplotlib.image import AxesImage, FigureImage
from matplotlib.lines import Line2D
from matplotlib.patches import FancyArrowPatch, Patch
from matplotlib.spines import Spine
from matplotlib.text import Annotation, Text
from matplotlib.ticker import MaxNLocator

# Metric-compatible Linux / cross-platform font fallback groups
_METRIC_FALLBACKS: Dict[str, List[str]] = {
    "arial": ["Arial", "Liberation Sans", "Nimbus Sans", "Helvetica", "FreeSans", "DejaVu Sans"],
    "helvetica": ["Helvetica", "Nimbus Sans", "Liberation Sans", "Arial", "FreeSans", "DejaVu Sans"],
    "times new roman": ["Times New Roman", "Liberation Serif", "Nimbus Roman", "Times", "FreeSerif", "DejaVu Serif"],
    "times": ["Times", "Times New Roman", "Liberation Serif", "Nimbus Roman", "DejaVu Serif"],
    "courier new": ["Courier New", "Liberation Mono", "Nimbus Mono PS", "DejaVu Sans Mono"],
    "calibri": ["Calibri", "Carlito", "Liberation Sans", "DejaVu Sans"],
    "cambria": ["Cambria", "Caladea", "Liberation Serif", "DejaVu Serif"],
    "sans-serif": ["DejaVu Sans", "Liberation Sans", "Arial", "Helvetica"],
    "serif": ["DejaVu Serif", "Liberation Serif", "Times New Roman"],
    "monospace": ["DejaVu Sans Mono", "Liberation Mono", "Courier New"],
}

_CJK_PREFERRED = [
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Droid Sans Fallback",
    "Microsoft YaHei",
    "SimHei",
    "DengXian",
    "PingFang SC",
    "SimSun",
    "AR PL UMing CN",
]


_RE_MPL_MATHTEXT_MISSING = re.compile(
    r"Font\s+'([^']+)'\s+does not have a glyph for\s+'([^']*)'\s+\[U\+([0-9A-Fa-f]+)\]"
)
_RE_MPL_GLYPH_WARN = re.compile(
    r"Glyph\s+(\d+)\s+\(([^)]*)\)\s+missing from (?:current )?font\(s\)\s*(.*)"
)


def _parse_glyph_issue_message(msg: str, source: str) -> Optional[Dict[str, Any]]:
    m = _RE_MPL_MATHTEXT_MISSING.search(msg)
    if m:
        cp = int(m.group(3), 16)
        ch = chr(cp) if 0 <= cp <= 0x10FFFF else m.group(2)
        return {
            "char": ch,
            "codepoint": f"U+{cp:04X}",
            "text_sample": msg[:120],
            "source": source,
        }
    m = _RE_MPL_GLYPH_WARN.search(msg)
    if m:
        cp = int(m.group(1))
        ch = chr(cp) if 0 <= cp <= 0x10FFFF else "?"
        return {
            "char": ch,
            "codepoint": f"U+{cp:04X}",
            "text_sample": msg[:120],
            "source": source,
        }
    low = msg.lower()
    if "does not have a glyph" in low or "missing from font" in low or "missing from current font" in low:
        return {
            "char": "?",
            "codepoint": "UNKNOWN",
            "text_sample": msg[:120],
            "source": source,
        }
    return None


@contextlib.contextmanager
def capture_matplotlib_glyph_issues() -> Iterator[Dict[str, List[Any]]]:
    """Capture both matplotlib logger records (e.g., mathtext missing-glyph logs)
    and Python warnings during canvas draw / savefig so tofu glyphs never slip by."""
    result: Dict[str, List[Any]] = {"missing_glyphs": [], "warnings": []}
    seen_keys: Set[Tuple[str, str]] = set()

    class _GlyphLogHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            try:
                msg = record.getMessage()
            except Exception:
                msg = str(record.msg)
            item = _parse_glyph_issue_message(msg, "matplotlib_logger")
            if item is not None:
                key = (item["codepoint"], item["source"])
                if key not in seen_keys:
                    seen_keys.add(key)
                    result["missing_glyphs"].append(item)

    mpl_logger = logging.getLogger("matplotlib")
    handler = _GlyphLogHandler(level=logging.WARNING)
    mpl_logger.addHandler(handler)
    try:
        with warnings.catch_warnings(record=True) as wlist:
            warnings.simplefilter("always")
            yield result
        for w in wlist:
            w_str = f"{w.category.__name__}: {w.message}"
            result["warnings"].append(w_str)
            item = _parse_glyph_issue_message(str(w.message), "matplotlib_warning")
            if item is not None:
                key = (item["codepoint"], item["source"])
                if key not in seen_keys:
                    seen_keys.add(key)
                    result["missing_glyphs"].append(item)
    finally:
        mpl_logger.removeHandler(handler)


@dataclass
class PrepReport:
    original_size_in: Tuple[float, float]
    target_size_in: Tuple[float, float]
    target_size_mm: Tuple[float, float]
    resolved_fonts: List[str] = field(default_factory=list)
    requested_fonts: List[str] = field(default_factory=list)
    exact_font_matched: Optional[bool] = None
    font_substitutions: List[str] = field(default_factory=list)
    missing_glyphs: List[Dict[str, Any]] = field(default_factory=list)
    font_size_adjustments: int = 0
    min_font_size_pt_measured: Optional[float] = None
    max_font_size_pt_measured: Optional[float] = None
    line_width_adjustments: int = 0
    min_line_width_pt_artists: Optional[float] = None
    max_line_width_pt_artists: Optional[float] = None
    transparency_artists_found: int = 0
    transparency_artists_flattened: int = 0
    overlapping_translucent_fills: bool = False
    embedded_images: List[Dict[str, Any]] = field(default_factory=list)
    layout_reflow_applied: bool = False
    layout_reflow_iterations: int = 0
    overflow_before_px: Dict[str, float] = field(default_factory=dict)
    overflow_after_px: Dict[str, float] = field(default_factory=dict)
    overlapping_text_pairs: List[Dict[str, Any]] = field(default_factory=list)
    plot_warnings: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


def _installed_font_names() -> Dict[str, str]:
    """Return mapping of lowercased font name -> canonical registered family name."""
    mapping: Dict[str, str] = {}
    for fe in fm.fontManager.ttflist:
        if fe.name and fe.name.lower() not in mapping:
            mapping[fe.name.lower()] = fe.name
    return mapping


def _has_cjk(text: str) -> bool:
    for ch in text:
        cp = ord(ch)
        if (
            0x4E00 <= cp <= 0x9FFF
            or 0x3400 <= cp <= 0x4DBF
            or 0x3000 <= cp <= 0x303F
            or 0xFF00 <= cp <= 0xFFEF
        ):
            return True
    return False


def _font_has_char(font_path: str, ch: str, cache: Dict[str, Set[int]]) -> bool:
    if font_path not in cache:
        try:
            f = ft2font.FT2Font(font_path)
            cache[font_path] = set(f.get_charmap().keys())
        except Exception:
            cache[font_path] = set()
    return ord(ch) in cache[font_path]


def _resolve_font_chain(requested: List[str], include_cjk: bool = False) -> Tuple[List[str], bool]:
    installed = _installed_font_names()
    chain: List[str] = []
    exact_match = False

    for req in requested:
        low = req.strip().lower()
        if low in installed:
            exact_match = True
            if installed[low] not in chain:
                chain.append(installed[low])
        elif low in ("sans-serif", "serif", "monospace"):
            exact_match = True
        for fb in _METRIC_FALLBACKS.get(low, []):
            fl = fb.lower()
            if fl in installed and installed[fl] not in chain:
                chain.append(installed[fl])

    if not chain:
        for fb in ("DejaVu Sans", "Liberation Sans", "Arial", "Helvetica"):
            if fb.lower() in installed and installed[fb.lower()] not in chain:
                chain.append(installed[fb.lower()])

    if include_cjk:
        for cjk in _CJK_PREFERRED:
            if cjk.lower() in installed and installed[cjk.lower()] not in chain:
                chain.append(installed[cjk.lower()])
                break

    if "DejaVu Sans" in installed.values() and "DejaVu Sans" not in chain:
        chain.append("DejaVu Sans")
    return chain, exact_match


def enforce_export_rcparams(spec: ExportSpec) -> None:
    """Re-assert technical export rcParams (safe to call after make_figure() even if
    user code mutated plt.rcParams at import time or invoked plt.rcdefaults())."""
    matplotlib.rcParams["backend"] = "Agg"
    fonttype = 42
    if spec.allow_type3_fonts is True and spec.editable_text is False:
        fonttype = 3
    matplotlib.rcParams["pdf.fonttype"] = fonttype
    matplotlib.rcParams["ps.fonttype"] = fonttype
    matplotlib.rcParams["pdf.use14corefonts"] = False
    matplotlib.rcParams["ps.useafm"] = False
    matplotlib.rcParams["text.usetex"] = False
    matplotlib.rcParams["svg.fonttype"] = "path" if spec.outline_fonts else "none"
    matplotlib.rcParams["pdf.compression"] = 6
    matplotlib.rcParams["savefig.dpi"] = "figure"
    matplotlib.rcParams["savefig.bbox"] = "standard"
    matplotlib.rcParams["savefig.pad_inches"] = 0.0
    matplotlib.rcParams["savefig.transparent"] = bool(spec.allow_transparency is True and not spec.should_flatten_transparency)
    if spec.should_flatten_transparency:
        matplotlib.rcParams["savefig.facecolor"] = spec.background_color
        matplotlib.rcParams["savefig.edgecolor"] = spec.background_color
    if spec.min_line_width_pt is not None and spec.format in ("PDF", "EPS"):
        min_lw = float(spec.min_line_width_pt)
        for rc_key in (
            "lines.linewidth",
            "axes.linewidth",
            "grid.linewidth",
            "patch.linewidth",
            "xtick.major.width",
            "xtick.minor.width",
            "ytick.major.width",
            "ytick.minor.width",
        ):
            try:
                cur_v = float(matplotlib.rcParams.get(rc_key, min_lw))
                if cur_v < min_lw:
                    matplotlib.rcParams[rc_key] = min_lw
            except Exception:
                pass


def configure_pre_rcparams(spec: ExportSpec) -> None:
    """Apply safe technical matplotlib rcParams before calling make_figure()."""
    plt.rcdefaults()
    enforce_export_rcparams(spec)
    matplotlib.rcParams["axes.unicode_minus"] = True

    if spec.font_family_specified and spec.font_families:
        chain, _ = _resolve_font_chain(spec.font_families, include_cjk=True)
        first_low = spec.font_families[0].lower()
        if any(k in first_low for k in ("serif", "times", "cambria", "georgia", "garamond")) and "sans" not in first_low:
            matplotlib.rcParams["font.family"] = "serif"
            matplotlib.rcParams["font.serif"] = chain
            matplotlib.rcParams["mathtext.fontset"] = "stix"
        elif any(k in first_low for k in ("mono", "courier", "consolas")):
            matplotlib.rcParams["font.family"] = "monospace"
            matplotlib.rcParams["font.monospace"] = chain
            matplotlib.rcParams["mathtext.fontset"] = "dejavusans"
        else:
            matplotlib.rcParams["font.family"] = "sans-serif"
            matplotlib.rcParams["font.sans-serif"] = chain
            matplotlib.rcParams["mathtext.fontset"] = "dejavusans"
    else:
        # Append an installed CJK fallback at the tail of sans-serif so make_figure()'s
        # initial Agg tight_layout() avoids spurious pre-remediation missing-glyph warnings
        # while keeping DejaVu Sans as the primary Latin/math font.
        default_chain, _ = _resolve_font_chain(["DejaVu Sans"], include_cjk=True)
        if default_chain:
            matplotlib.rcParams["font.sans-serif"] = default_chain


def load_figure_from_script(plot_script: Path, spec: ExportSpec) -> Tuple[Figure, List[str]]:
    """Import plot_script and invoke make_figure() safely."""
    configure_pre_rcparams(spec)
    plt.close("all")

    script_path = plot_script.resolve()
    script_dir = str(script_path.parent)
    added_sys_path = False
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
        added_sys_path = True

    caught_warnings: List[str] = []
    old_cwd = os.getcwd()
    try:
        os.chdir(script_dir)
        mod_name = f"_s06_plot_module_{abs(hash(str(script_path)))}"
        mod_spec = importlib.util.spec_from_file_location(mod_name, str(script_path))
        if mod_spec is None or mod_spec.loader is None:
            raise RuntimeError(f"Cannot load plotting script: {script_path}")
        module = importlib.util.module_from_spec(mod_spec)
        with warnings.catch_warnings(record=True) as wlist:
            warnings.simplefilter("always")
            mod_spec.loader.exec_module(module)
            if not hasattr(module, "make_figure") or not callable(module.make_figure):
                raise AttributeError(f"Plotting script {script_path.name} does not define callable make_figure()")
            ret = module.make_figure()
        for w in wlist:
            caught_warnings.append(f"{w.category.__name__}: {w.message}")
    finally:
        os.chdir(old_cwd)
        if added_sys_path and script_dir in sys.path:
            sys.path.remove(script_dir)

    fig: Optional[Figure] = None
    if isinstance(ret, Figure):
        fig = ret
    elif isinstance(ret, (tuple, list)) and ret and isinstance(ret[0], Figure):
        fig = ret[0]
    elif ret is None and plt.get_fignums():
        fig = plt.gcf()

    if fig is None:
        raise TypeError(f"make_figure() must return a matplotlib.figure.Figure, got {type(ret).__name__}")
    # Ensure a real Agg canvas is attached (OO matplotlib.figure.Figure() uses FigureCanvasBase which lacks get_renderer)
    if not isinstance(getattr(fig, "canvas", None), FigureCanvasAgg):
        FigureCanvasAgg(fig)
    # Re-assert technical export rcParams in case make_figure() called plt.rcdefaults() or plt.style.use()
    enforce_export_rcparams(spec)
    return fig, caught_warnings


def _compute_target_size_mm(fig: Figure, spec: ExportSpec) -> Tuple[float, float]:
    orig_w_in, orig_h_in = fig.get_size_inches()
    orig_w_mm = float(orig_w_in) * MM_PER_INCH
    orig_h_mm = float(orig_h_in) * MM_PER_INCH
    aspect = orig_h_mm / orig_w_mm if orig_w_mm > 0 else 0.75

    w_mm = spec.width_mm
    h_mm = spec.height_mm

    if w_mm is not None and h_mm is None:
        h_mm = w_mm * aspect
    elif h_mm is not None and w_mm is None:
        w_mm = h_mm / aspect if aspect > 0 else h_mm * 1.33
    elif w_mm is None and h_mm is None:
        w_mm, h_mm = orig_w_mm, orig_h_mm

    # Clamp to min/max bounds while preserving aspect ratio when only bounds were provided
    if spec.width_mm is None and spec.height_mm is None:
        if spec.max_width_mm is not None and w_mm > spec.max_width_mm:
            scale = spec.max_width_mm / w_mm
            w_mm *= scale
            h_mm *= scale
        if spec.max_height_mm is not None and h_mm > spec.max_height_mm:
            scale = spec.max_height_mm / h_mm
            w_mm *= scale
            h_mm *= scale
        if spec.min_width_mm is not None and w_mm < spec.min_width_mm:
            scale = spec.min_width_mm / w_mm
            w_mm *= scale
            h_mm *= scale
        if spec.min_height_mm is not None and h_mm < spec.min_height_mm:
            scale = spec.min_height_mm / h_mm
            w_mm *= scale
            h_mm *= scale
    else:
        if spec.max_width_mm is not None and w_mm > spec.max_width_mm:
            w_mm = spec.max_width_mm
        if spec.min_width_mm is not None and w_mm < spec.min_width_mm:
            w_mm = spec.min_width_mm
        if spec.max_height_mm is not None and h_mm > spec.max_height_mm:
            h_mm = spec.max_height_mm
        if spec.min_height_mm is not None and h_mm < spec.min_height_mm:
            h_mm = spec.min_height_mm

    return float(w_mm), float(h_mm)


def _blend_rgba_over_rgb(rgba: Sequence[float], bg_rgb: Tuple[float, float, float]) -> Tuple[float, float, float, float]:
    r, g, b, a = float(rgba[0]), float(rgba[1]), float(rgba[2]), float(rgba[3])
    if a >= 0.999:
        return (r, g, b, 1.0)
    if a <= 1e-6:
        return (bg_rgb[0], bg_rgb[1], bg_rgb[2], 0.0)
    return (
        max(0.0, min(1.0, a * r + (1.0 - a) * bg_rgb[0])),
        max(0.0, min(1.0, a * g + (1.0 - a) * bg_rgb[1])),
        max(0.0, min(1.0, a * b + (1.0 - a) * bg_rgb[2])),
        1.0,
    )


def _effective_baked_alpha(channel_alpha: float, artist_alpha: Optional[float]) -> float:
    """Resolve true effective alpha for Matplotlib Patch/Collection colors where
    set_alpha() already bakes alpha into RGBA channel 3 (avoids double-multiplying alpha^2)."""
    ca = float(channel_alpha)
    if ca <= 1e-6:
        return 0.0
    if ca < 0.999:
        return ca
    if artist_alpha is not None and float(artist_alpha) < 0.999:
        return max(0.0, float(artist_alpha))
    return 1.0


def _flatten_rgba_array(arr: np.ndarray, bg_rgb: Tuple[float, float, float], artist_alpha: Optional[float]) -> Tuple[np.ndarray, int]:
    if arr is None or len(arr) == 0:
        return arr, 0
    out = np.array(arr, dtype=float, copy=True)
    if out.ndim == 1:
        out = out.reshape(1, -1)
    changed = 0
    for i in range(out.shape[0]):
        eff_a = _effective_baked_alpha(float(out[i, 3]), artist_alpha)
        if 1e-6 < eff_a < 0.999:
            changed += 1
            out[i, 0] = eff_a * out[i, 0] + (1.0 - eff_a) * bg_rgb[0]
            out[i, 1] = eff_a * out[i, 1] + (1.0 - eff_a) * bg_rgb[1]
            out[i, 2] = eff_a * out[i, 2] + (1.0 - eff_a) * bg_rgb[2]
            out[i, 3] = 1.0
        elif eff_a >= 0.999:
            out[i, 3] = 1.0
    return out, changed


def _split_mathtext_segments(text: str, parse_math: bool = True) -> Tuple[str, List[str]]:
    """Split a matplotlib text string into (plain_non_math_text, math_segments).

    Unescaped `$...$` pairs are handled by matplotlib's mathtext engine, whereas
    characters outside `$...$` are rendered using the Text artist's single primary
    font (`Font 'default'`). Escaped `\\$` is treated as a literal dollar sign.
    """
    if not parse_math or "$" not in text:
        return text, []

    dollar_positions: List[int] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "$":
            bs = 0
            k = i - 1
            while k >= 0 and text[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 0:
                dollar_positions.append(i)
        i += 1

    if len(dollar_positions) < 2:
        return text, []

    plain_parts: List[str] = []
    math_parts: List[str] = []
    pos = 0
    pair_count = len(dollar_positions) // 2
    for p_idx in range(pair_count):
        start_d = dollar_positions[2 * p_idx]
        end_d = dollar_positions[2 * p_idx + 1]
        if start_d > pos:
            plain_parts.append(text[pos:start_d])
        math_parts.append(text[start_d + 1 : end_d])
        pos = end_d + 1
    if pos < n:
        plain_parts.append(text[pos:])

    return "".join(plain_parts), math_parts


def _all_axes(fig: Figure) -> List[Any]:
    """Return all axes including nested child_axes (e.g., ax.inset_axes())."""
    result: List[Any] = []
    seen: Set[int] = set()
    queue = list(getattr(fig, "axes", []) or [])
    while queue:
        ax = queue.pop(0)
        if id(ax) in seen:
            continue
        seen.add(id(ax))
        result.append(ax)
        for ch in getattr(ax, "child_axes", []) or []:
            if id(ch) not in seen:
                queue.append(ch)
    return result


def _collect_out_of_range_tick_labels(fig: Figure) -> Set[int]:
    """Collect out-of-range unrendered tick labels (including 3D zaxis and inset child_axes)."""
    out_of_range: Set[int] = set()
    for ax in _all_axes(fig):
        if not ax.get_visible():
            continue
        is_polar = getattr(ax, "name", "") == "polar"
        axis_specs: List[Tuple[Any, Any, bool]] = [
            (getattr(ax, "xaxis", None), getattr(ax, "get_xlim", None), is_polar),
            (getattr(ax, "yaxis", None), getattr(ax, "get_ylim", None), False),
        ]
        if hasattr(ax, "zaxis") and hasattr(ax, "get_zlim"):
            axis_specs.append((ax.zaxis, ax.get_zlim, False))
        for axis_obj, lim_fn, skip_bounds in axis_specs:
            if axis_obj is None or lim_fn is None:
                continue
            try:
                lo, hi = sorted(float(v) for v in lim_fn())
                eps = max(1e-9, abs(hi - lo) * 1e-6)
                ticks = list(axis_obj.get_major_ticks()) + list(axis_obj.get_minor_ticks())
            except Exception:
                continue
            for tick in ticks:
                try:
                    loc = float(tick.get_loc())
                except Exception:
                    continue
                off = (not tick.get_visible()) or ((not skip_bounds) and (loc < lo - eps or loc > hi + eps))
                if off:
                    out_of_range.add(id(tick.label1))
                    out_of_range.add(id(tick.label2))
    return out_of_range


def _all_figure_texts(fig: Figure) -> List[Text]:
    out = list(getattr(fig, "texts", []) or [])
    for sf in getattr(fig, "subfigs", []) or []:
        out.extend(_all_figure_texts(sf))
    return out


def _all_figure_legends(fig: Figure) -> List[Any]:
    out = list(getattr(fig, "legends", []) or [])
    for sf in getattr(fig, "subfigs", []) or []:
        out.extend(_all_figure_legends(sf))
    return out


def _measure_visible_font_sizes(fig: Figure) -> Tuple[Optional[float], Optional[float]]:
    out_of_range = _collect_out_of_range_tick_labels(fig)
    sizes: List[float] = []
    for t in fig.findobj(Text):
        if not t.get_visible() or id(t) in out_of_range:
            continue
        txt = t.get_text()
        if not txt or not txt.strip():
            continue
        sizes.append(float(t.get_fontsize()))
    if not sizes:
        return None, None
    return round(min(sizes), 3), round(max(sizes), 3)


def _apply_fonts_and_glyph_audit(fig: Figure, spec: ExportSpec, report: PrepReport) -> None:
    # Initial draw so tick labels are generated
    with capture_matplotlib_glyph_issues():
        fig.canvas.draw()
    all_texts: List[Text] = [t for t in fig.findobj(Text) if t.get_visible() and t.get_text()]

    # Detect whether any CJK characters appear anywhere in the figure
    needs_cjk = any(_has_cjk(t.get_text()) for t in all_texts)
    chain, exact_matched = _resolve_font_chain(
        spec.font_families if spec.font_family_specified else ["DejaVu Sans"],
        include_cjk=needs_cjk,
    )
    report.requested_fonts = list(spec.font_families)
    report.resolved_fonts = list(chain)
    report.exact_font_matched = exact_matched if spec.font_family_specified else None

    if spec.font_family_specified and chain:
        matplotlib.rcParams["font.sans-serif"] = chain
        for t in all_texts:
            t.set_fontfamily(chain)
    elif needs_cjk and chain:
        cur_sans = list(matplotlib.rcParams.get("font.sans-serif", []))
        for c in reversed(chain):
            if c not in cur_sans:
                cur_sans.insert(0, c)
        matplotlib.rcParams["font.sans-serif"] = cur_sans
        for t in all_texts:
            if _has_cjk(t.get_text()):
                t.set_fontfamily(cur_sans)

    # Check Unicode minus coverage; fall back to ASCII hyphen-minus only if font lacks U+2212
    cmap_cache: Dict[str, Set[int]] = {}
    primary_font_path = fm.findfont(fm.FontProperties(family=chain if chain else None))
    if not _font_has_char(primary_font_path, "\u2212", cmap_cache):
        matplotlib.rcParams["axes.unicode_minus"] = False

    # Enforce font size bounds if specified
    min_fs = spec.min_font_size_pt
    max_fs = spec.max_font_size_pt
    if min_fs is not None or max_fs is not None:
        for ax in _all_axes(fig):
            ax_list = [ax.xaxis, ax.yaxis]
            if hasattr(ax, "zaxis"):
                ax_list.append(ax.zaxis)
            for axis in ax_list:
                for tick in list(axis.get_major_ticks()) + list(axis.get_minor_ticks()):
                    for lbl in (tick.label1, tick.label2):
                        if lbl.get_visible() and lbl.get_text():
                            sz = float(lbl.get_fontsize())
                            new_sz = sz
                            if min_fs is not None and new_sz < min_fs:
                                new_sz = min_fs
                            if max_fs is not None and new_sz > max_fs:
                                new_sz = max_fs
                            if abs(new_sz - sz) > 1e-6:
                                lbl.set_fontsize(new_sz)
                                report.font_size_adjustments += 1
        for t in fig.findobj(Text):
            if t.get_visible() and t.get_text():
                sz = float(t.get_fontsize())
                new_sz = sz
                if min_fs is not None and new_sz < min_fs:
                    new_sz = min_fs
                if max_fs is not None and new_sz > max_fs:
                    new_sz = max_fs
                if abs(new_sz - sz) > 1e-6:
                    t.set_fontsize(new_sz)
                    report.font_size_adjustments += 1

    # Audit EVERY visible text (including plain non-math segments of MathTeX strings!)
    # against the ACTUAL primary font that matplotlib's mathtext / PDF / EPS backends use.
    with capture_matplotlib_glyph_issues():
        fig.canvas.draw()
    out_of_range_tick_labels = _collect_out_of_range_tick_labels(fig)
    installed_map = _installed_font_names()
    missing_glyphs: List[Dict[str, Any]] = []
    seen_missing: Set[Tuple[str, str]] = set()
    sub_tracker: Dict[str, Dict[str, Any]] = {}

    for t in fig.findobj(Text):
        if not t.get_visible() or id(t) in out_of_range_tick_labels:
            continue
        txt = t.get_text()
        if not txt or not txt.strip():
            continue

        parse_math = bool(getattr(t, "get_parse_math", lambda: True)())
        plain_text, _math_parts = _split_mathtext_segments(txt, parse_math=parse_math)
        non_ws_plain = [ch for ch in plain_text if not ch.isspace()]
        if not non_ws_plain:
            continue

        fp = t.get_fontproperties()
        try:
            primary_path = fm.findfont(fp, fallback_to_default=True)
        except Exception:
            primary_path = primary_font_path

        uncovered = [ch for ch in non_ws_plain if not _font_has_char(primary_path, ch, cmap_cache)]
        if uncovered:
            # Matplotlib's mathtext ('default' font), backend_pdf (fonttype=42), and
            # backend_ps resolve only the PRIMARY font of a Text artist (not tail fallbacks).
            # Promote an installed covering font to index 0 on THIS Text artist while
            # leaving pure-Latin texts in the requested primary font.
            has_cjk_uncovered = any(_has_cjk(ch) for ch in uncovered)
            cand_families = (
                list(_CJK_PREFERRED) + ["DejaVu Sans", "Liberation Sans", "DejaVu Serif"]
                if has_cjk_uncovered
                else ["DejaVu Sans", "Liberation Sans", "DejaVu Serif"] + list(_CJK_PREFERRED)
            )

            uniq_plain = list(dict.fromkeys(non_ws_plain))
            base_cov = sum(1 for ch in uniq_plain if _font_has_char(primary_path, ch, cmap_cache))
            best_fam: Optional[str] = None
            best_cov = base_cov
            best_needs_plain_style = False

            for cand_fam in cand_families:
                canonical = installed_map.get(cand_fam.lower())
                if not canonical:
                    continue
                ep = None
                needs_plain_style = False
                try:
                    ep = fm.findfont(
                        fm.FontProperties(family=canonical, weight=fp.get_weight(), style=fp.get_style()),
                        fallback_to_default=False,
                    )
                except Exception:
                    try:
                        ep = fm.findfont(fm.FontProperties(family=canonical), fallback_to_default=False)
                        needs_plain_style = True
                    except Exception:
                        ep = None
                if not ep:
                    continue
                cov = sum(1 for ch in uniq_plain if _font_has_char(ep, ch, cmap_cache))
                if cov == len(uniq_plain):
                    best_fam = canonical
                    best_cov = cov
                    best_needs_plain_style = needs_plain_style
                    break
                if cov > best_cov:
                    best_fam = canonical
                    best_cov = cov
                    best_needs_plain_style = needs_plain_style

            if best_fam is not None:
                cur_fams = fp.get_family()
                if isinstance(cur_fams, str):
                    cur_fams = [cur_fams]
                else:
                    cur_fams = list(cur_fams)
                new_fams = [best_fam] + [f for f in cur_fams if f != best_fam]
                t.set_fontfamily(new_fams)
                if best_needs_plain_style:
                    t.set_fontstyle("normal")
                    t.set_fontweight("normal")
                try:
                    new_primary = fm.findfont(t.get_fontproperties(), fallback_to_default=True)
                except Exception:
                    new_primary = primary_path
                # If weight/style prevented switching to best_fam, normalize style/weight on this artist
                if sum(1 for ch in uniq_plain if _font_has_char(new_primary, ch, cmap_cache)) < best_cov:
                    t.set_fontstyle("normal")
                    t.set_fontweight("normal")
                    try:
                        new_primary = fm.findfont(t.get_fontproperties(), fallback_to_default=True)
                    except Exception:
                        pass
                primary_path = new_primary

                if best_fam not in report.resolved_fonts:
                    report.resolved_fonts.append(best_fam)
                entry = sub_tracker.setdefault(best_fam, {"count": 0, "chars": []})
                entry["count"] += 1
                for ch in uncovered:
                    if ch not in entry["chars"] and len(entry["chars"]) < 8:
                        entry["chars"].append(ch)

        # Final strict check against the resolved primary font: record ANY remaining missing glyph
        for ch in non_ws_plain:
            if not _font_has_char(primary_path, ch, cmap_cache):
                key = (f"U+{ord(ch):04X}", txt[:40])
                if key not in seen_missing:
                    seen_missing.add(key)
                    missing_glyphs.append({
                        "char": ch,
                        "codepoint": f"U+{ord(ch):04X}",
                        "text_sample": txt[:60],
                        "source": "ft2font_primary_cmap",
                    })

    # Record transparent font substitution disclosures for preflight warnings
    for sub_fam, info in sub_tracker.items():
        sample_str = "".join(info["chars"])
        req_desc = str(spec.font_families) if spec.font_family_specified else "default font"
        report.font_substitutions.append(
            f"Primary font {req_desc} lacks glyph(s) for characters '{sample_str}'; "
            f"promoted installed fallback font '{sub_fam}' on {info['count']} text artist(s) "
            f"so plain and mixed MathTeX text renders without missing-glyph tofu boxes."
        )

    # Final draw under full matplotlib logger + warning capture to catch any remaining
    # missing glyphs (including CJK or exotic symbols inside $...$ math segments!)
    with capture_matplotlib_glyph_issues() as cap:
        fig.canvas.draw()
    seen_cps = {m.get("codepoint") for m in missing_glyphs}
    for ev in cap["missing_glyphs"]:
        cp = ev.get("codepoint", "UNKNOWN")
        if cp not in seen_cps:
            seen_cps.add(cp)
            missing_glyphs.append(ev)

    report.missing_glyphs = missing_glyphs
    min_m, max_m = _measure_visible_font_sizes(fig)
    report.min_font_size_pt_measured = min_m
    report.max_font_size_pt_measured = max_m


def _enforce_line_widths(fig: Figure, spec: ExportSpec, report: PrepReport) -> None:
    min_lw = spec.min_line_width_pt
    max_lw = spec.max_line_width_pt
    measured_lws: List[float] = []

    def _clamp(lw: float) -> Tuple[float, bool]:
        new_lw = lw
        if min_lw is not None and new_lw < min_lw:
            new_lw = min_lw
        if max_lw is not None and new_lw > max_lw:
            new_lw = max_lw
        return new_lw, abs(new_lw - lw) > 1e-6

    # 1. Spines (including inset child_axes)
    for ax in _all_axes(fig):
        for spine in ax.spines.values():
            if not spine.get_visible():
                continue
            lw = float(spine.get_linewidth())
            if lw > 0:
                new_lw, chg = _clamp(lw)
                if chg:
                    spine.set_linewidth(new_lw)
                    report.line_width_adjustments += 1
                measured_lws.append(new_lw)

        # 2. Axis ticks (note: ticks render via markeredgewidth!)
        tick_axes = [ax.xaxis, ax.yaxis]
        if hasattr(ax, "zaxis"):
            tick_axes.append(ax.zaxis)
        for axis in tick_axes:
            # Also clamp tick_params defaults so ticks regenerated during reflow stay compliant
            if min_lw is not None:
                for kw_attr in ("_major_tick_kw", "_minor_tick_kw"):
                    kw = getattr(axis, kw_attr, None)
                    if isinstance(kw, dict) and "width" in kw:
                        try:
                            if float(kw["width"]) < min_lw:
                                kw["width"] = min_lw
                        except Exception:
                            pass
            for tick in list(axis.get_major_ticks()) + list(axis.get_minor_ticks()):
                for tline in (tick.tick1line, tick.tick2line):
                    if not tline.get_visible():
                        continue
                    if tline.get_marker() in (None, "", "None", "none"):
                        continue
                    mew = float(tline.get_markeredgewidth())
                    if mew > 0:
                        new_mew, chg = _clamp(mew)
                        if chg:
                            tline.set_markeredgewidth(new_mew)
                            report.line_width_adjustments += 1
                        measured_lws.append(new_mew)
                if tick.gridline.get_visible():
                    glw = float(tick.gridline.get_linewidth())
                    if glw > 0:
                        new_glw, chg = _clamp(glw)
                        if chg:
                            tick.gridline.set_linewidth(new_glw)
                            report.line_width_adjustments += 1
                        measured_lws.append(new_glw)

    # 3. Line2D artists (curves, errorbars, legend lines, axhline/axvline)
    for line in fig.findobj(Line2D):
        if not line.get_visible():
            continue
        ls = line.get_linestyle()
        if ls not in (None, "", "None", "none"):
            lw = float(line.get_linewidth())
            if lw > 0:
                new_lw, chg = _clamp(lw)
                if chg:
                    line.set_linewidth(new_lw)
                    report.line_width_adjustments += 1
                measured_lws.append(new_lw)
        if line.get_marker() not in (None, "", "None", "none"):
            mew = float(line.get_markeredgewidth())
            mec = line.get_markeredgecolor()
            if mew > 0 and str(mec).lower() != "none":
                new_mew, chg = _clamp(mew)
                if chg:
                    line.set_markeredgewidth(new_mew)
                    report.line_width_adjustments += 1
                measured_lws.append(new_mew)

    # 4. Patches (bars, boxes, legend frames, polygons, arrows)
    all_ax_patches = {id(ax.patch) for ax in _all_axes(fig)}
    for patch in fig.findobj(Patch):
        if isinstance(patch, Spine) or not patch.get_visible():
            continue
        if patch is fig.patch or id(patch) in all_ax_patches:
            continue
        ec = patch.get_edgecolor()
        ec_alpha = ec[3] if isinstance(ec, (tuple, list, np.ndarray)) and len(ec) == 4 else 1.0
        lw = float(patch.get_linewidth())
        if lw > 0 and ec_alpha > 1e-6:
            new_lw, chg = _clamp(lw)
            if chg:
                patch.set_linewidth(new_lw)
                report.line_width_adjustments += 1
            measured_lws.append(new_lw)

    # 5. Collections (LineCollection, PolyCollection, PathCollection, QuadMesh)
    for coll in fig.findobj(Collection):
        if not coll.get_visible():
            continue
        lws = coll.get_linewidths()
        ecs = coll.get_edgecolors()
        if lws is None or len(lws) == 0:
            continue
        has_visible_edge = False
        if ecs is not None and len(ecs) > 0:
            ecs_arr = np.asarray(ecs)
            if ecs_arr.ndim == 2 and ecs_arr.shape[1] >= 4:
                has_visible_edge = bool(np.any(ecs_arr[:, 3] > 1e-6))
            elif ecs_arr.size > 0:
                has_visible_edge = True
        if not has_visible_edge:
            orig_ec = getattr(coll, "_original_edgecolor", None)
            if isinstance(orig_ec, str) and orig_ec.lower() == "face":
                has_visible_edge = True
            elif type(coll).__name__ in ("LineCollection", "QuadContourSet", "ContourSet", "EventCollection"):
                has_visible_edge = True
        if not has_visible_edge:
            continue
        new_lws = []
        changed = False
        for lw in lws:
            lw_f = float(lw)
            if lw_f > 0:
                nlw, chg = _clamp(lw_f)
                if chg:
                    changed = True
                new_lws.append(nlw)
                measured_lws.append(nlw)
            else:
                new_lws.append(lw_f)
        if changed:
            coll.set_linewidths(new_lws)
            report.line_width_adjustments += 1

    # 6. FancyArrowPatch / Annotation arrow_patch + Text bbox_patch + Legend frame/handles + 3D axis grid
    arrow_patches: List[Any] = list(fig.findobj(FancyArrowPatch))
    seen_arrows = {id(a) for a in arrow_patches}
    for ann in fig.findobj(Annotation):
        ap = getattr(ann, "arrow_patch", None)
        if ap is not None and id(ap) not in seen_arrows:
            seen_arrows.add(id(ap))
            arrow_patches.append(ap)
    for arr in arrow_patches:
        if not arr.get_visible():
            continue
        lw = float(arr.get_linewidth())
        if lw > 0:
            new_lw, chg = _clamp(lw)
            if chg:
                arr.set_linewidth(new_lw)
                report.line_width_adjustments += 1
            measured_lws.append(new_lw)

    for t in fig.findobj(Text):
        if not t.get_visible():
            continue
        bp = t.get_bbox_patch()
        if bp is not None and bp.get_visible():
            ec = bp.get_edgecolor()
            ec_alpha = ec[3] if isinstance(ec, (tuple, list, np.ndarray)) and len(ec) == 4 else 1.0
            lw = float(bp.get_linewidth())
            if lw > 0 and ec_alpha > 1e-6:
                new_lw, chg = _clamp(lw)
                if chg:
                    bp.set_linewidth(new_lw)
                    report.line_width_adjustments += 1
                measured_lws.append(new_lw)

    for leg in _all_figure_legends(fig) + [ax.get_legend() for ax in _all_axes(fig) if ax.get_legend() is not None]:
        frame = leg.get_frame()
        if frame is not None and frame.get_visible():
            ec = frame.get_edgecolor()
            ec_alpha = ec[3] if isinstance(ec, (tuple, list, np.ndarray)) and len(ec) == 4 else 1.0
            lw = float(frame.get_linewidth())
            if lw > 0 and ec_alpha > 1e-6:
                new_lw, chg = _clamp(lw)
                if chg:
                    frame.set_linewidth(new_lw)
                    report.line_width_adjustments += 1
                measured_lws.append(new_lw)
        for h in (getattr(leg, "legend_handles", None) or getattr(leg, "legendHandles", None) or []):
            try:
                if isinstance(h, Line2D) and h.get_visible():
                    if h.get_linestyle() not in (None, "", "None", "none") and float(h.get_linewidth()) > 0:
                        nlw, chg = _clamp(float(h.get_linewidth()))
                        if chg:
                            h.set_linewidth(nlw)
                            report.line_width_adjustments += 1
                        measured_lws.append(nlw)
                elif isinstance(h, Patch) and h.get_visible():
                    hec = h.get_edgecolor()
                    ha = hec[3] if isinstance(hec, (tuple, list, np.ndarray)) and len(hec) == 4 else 1.0
                    if float(h.get_linewidth()) > 0 and ha > 1e-6:
                        nlw, chg = _clamp(float(h.get_linewidth()))
                        if chg:
                            h.set_linewidth(nlw)
                            report.line_width_adjustments += 1
                        measured_lws.append(nlw)
            except Exception:
                pass

    for ax in _all_axes(fig):
        if hasattr(ax, "zaxis") and min_lw is not None:
            for axis3d in (ax.xaxis, ax.yaxis, ax.zaxis):
                try:
                    ginfo = getattr(axis3d, "_axinfo", {}).get("grid", {})
                    if isinstance(ginfo, dict) and "linewidth" in ginfo and float(ginfo["linewidth"]) < min_lw:
                        ginfo["linewidth"] = min_lw
                        report.line_width_adjustments += 1
                except Exception:
                    pass

    if measured_lws:
        report.min_line_width_pt_artists = round(min(measured_lws), 4)
        report.max_line_width_pt_artists = round(max(measured_lws), 4)


def _flatten_transparency_and_background(fig: Figure, spec: ExportSpec, report: PrepReport) -> None:
    bg_rgb = mcolors.to_rgb(spec.background_color)
    should_flatten = spec.should_flatten_transparency
    # For TIFF (raster), Agg natively alpha-composites all artists over the opaque white
    # figure/axes background (matching c_out = alpha*c + (1-alpha)*bg over white AND preserving
    # true multi-layer blending where translucent bands overlap each other or gridlines),
    # and the exported TIFF is written without any alpha channel (RGB/CMYK/L).
    # For PDF/EPS (vector), we MUST pre-flatten every translucent artist to opaque colors.
    flatten_vector_artists = bool(should_flatten and spec.format in ("PDF", "EPS"))

    all_axes = _all_axes(fig)
    all_ax_patches = {id(ax.patch) for ax in all_axes}

    # Always make figure/axes facecolors opaque when flattening
    if should_flatten:
        fig_fc = mcolors.to_rgba(fig.patch.get_facecolor())
        flat_fig_fc = _blend_rgba_over_rgb(fig_fc, bg_rgb) if fig_fc[3] > 1e-6 else (*bg_rgb, 1.0)
        fig.patch.set_facecolor(flat_fig_fc[:3])
        # Match edgecolor to facecolor with lw=0 so PDF backend emits /CA 1 instead of /CA 0
        fig.patch.set_edgecolor(flat_fig_fc[:3])
        fig.patch.set_linewidth(0.0)
        fig.patch.set_alpha(1.0)

        for ax in all_axes:
            ax_fc = mcolors.to_rgba(ax.patch.get_facecolor())
            if ax_fc[3] <= 1e-6:
                flat_ax_fc = flat_fig_fc[:3]
            else:
                flat_ax_fc = _blend_rgba_over_rgb(ax_fc, flat_fig_fc[:3])[:3]
            ax.patch.set_facecolor(flat_ax_fc)
            ax.patch.set_edgecolor(flat_ax_fc)
            ax.patch.set_linewidth(0.0)
            ax.patch.set_alpha(1.0)

            # Flatten Axes3D semi-transparent panes (default alpha=0.5 in matplotlib!)
            if flatten_vector_artists and hasattr(ax, "zaxis"):
                for axis3d in (ax.xaxis, ax.yaxis, ax.zaxis):
                    pane = getattr(axis3d, "pane", None)
                    if pane is not None:
                        try:
                            pfc = mcolors.to_rgba(pane.get_facecolor())
                            pa = pane.get_alpha()
                            eff_pa = _effective_baked_alpha(pfc[3], float(pa) if pa is not None else None)
                            if (1e-6 < eff_pa < 0.999) or (pa is not None and float(pa) < 0.999):
                                report.transparency_artists_found += 1
                                blended_p = _blend_rgba_over_rgb((pfc[0], pfc[1], pfc[2], eff_pa), flat_ax_fc)[:3]
                                axis3d.set_pane_color((*blended_p, 1.0))
                                pane.set_alpha(1.0)
                                report.transparency_artists_flattened += 1
                        except Exception:
                            pass

    def _local_bg(artist) -> Tuple[float, float, float]:
        ax = getattr(artist, "axes", None)
        if ax is not None:
            try:
                fc = mcolors.to_rgba(ax.patch.get_facecolor())
                if fc[3] > 0.5:
                    return (float(fc[0]), float(fc[1]), float(fc[2]))
            except Exception:
                pass
        return bg_rgb

    translucent_poly_bboxes = []

    # Scan and optionally flatten all artists
    for line in fig.findobj(Line2D):
        if not line.get_visible():
            continue
        a = line.get_alpha()
        a_f = float(a) if a is not None else 1.0
        col = mcolors.to_rgba(line.get_color())
        eff_a = a_f if (a is not None and col[3] > 1e-6) else col[3]

        mfc = line.get_markerfacecolor()
        mfca = None
        eff_mfc_a = 1.0
        if mfc is not None and str(mfc).lower() != "none":
            try:
                mfca = mcolors.to_rgba(mfc)
                eff_mfc_a = a_f if (a is not None and mfca[3] > 1e-6) else mfca[3]
            except Exception:
                mfca = None

        mec = line.get_markeredgecolor()
        meca = None
        eff_mec_a = 1.0
        if mec is not None and str(mec).lower() != "none":
            try:
                meca = mcolors.to_rgba(mec)
                eff_mec_a = a_f if (a is not None and meca[3] > 1e-6) else meca[3]
            except Exception:
                meca = None

        has_trans = (
            (1e-6 < eff_a < 0.999)
            or (a is not None and a_f < 0.999)
            or (mfca is not None and 1e-6 < eff_mfc_a < 0.999)
            or (meca is not None and 1e-6 < eff_mec_a < 0.999)
        )
        if has_trans:
            report.transparency_artists_found += 1
            if flatten_vector_artists:
                lbg = _local_bg(line)
                line.set_alpha(1.0)
                if eff_a > 1e-6:
                    blended = _blend_rgba_over_rgb((col[0], col[1], col[2], eff_a), lbg)
                    line.set_color(blended[:3])
                if mfca is not None and eff_mfc_a > 1e-6:
                    line.set_markerfacecolor(_blend_rgba_over_rgb((mfca[0], mfca[1], mfca[2], eff_mfc_a), lbg)[:3])
                if meca is not None and eff_mec_a > 1e-6:
                    line.set_markeredgecolor(_blend_rgba_over_rgb((meca[0], meca[1], meca[2], eff_mec_a), lbg)[:3])
                report.transparency_artists_flattened += 1
            elif should_flatten:
                report.transparency_artists_flattened += 1

    # Flatten semi-transparent spines explicitly
    for ax in all_axes:
        for spine in ax.spines.values():
            if not spine.get_visible():
                continue
            sa = spine.get_alpha()
            sa_f = float(sa) if sa is not None else 1.0
            sec = mcolors.to_rgba(spine.get_edgecolor())
            eff_sa = _effective_baked_alpha(sec[3], float(sa) if sa is not None else None)
            if (1e-6 < eff_sa < 0.999) or (sa is not None and sa_f < 0.999):
                report.transparency_artists_found += 1
                if flatten_vector_artists:
                    lbg = _local_bg(spine)
                    spine.set_alpha(1.0)
                    if eff_sa > 1e-6:
                        spine.set_edgecolor(_blend_rgba_over_rgb((sec[0], sec[1], sec[2], eff_sa), lbg)[:3])
                    report.transparency_artists_flattened += 1
                elif should_flatten:
                    report.transparency_artists_flattened += 1

    for patch in fig.findobj(Patch):
        if isinstance(patch, Spine) or not patch.get_visible():
            continue
        if patch is fig.patch or id(patch) in all_ax_patches:
            continue
        a = patch.get_alpha()
        fc = mcolors.to_rgba(patch.get_facecolor())
        ec = mcolors.to_rgba(patch.get_edgecolor())
        eff_fa = _effective_baked_alpha(fc[3], float(a) if a is not None else None)
        eff_ea = _effective_baked_alpha(ec[3], float(a) if a is not None else None)
        has_trans = (1e-6 < eff_fa < 0.999) or (1e-6 < eff_ea < 0.999) or (a is not None and float(a) < 0.999)
        if has_trans:
            report.transparency_artists_found += 1
        if flatten_vector_artists:
            lbg = _local_bg(patch)
            patch.set_alpha(1.0)
            if eff_fa <= 1e-6 and (eff_ea <= 1e-6 or float(patch.get_linewidth()) <= 0.0):
                patch.set_visible(False)
            else:
                if eff_fa > 1e-6:
                    new_fc = _blend_rgba_over_rgb((fc[0], fc[1], fc[2], eff_fa), lbg)[:3]
                    patch.set_facecolor(new_fc)
                if eff_ea > 1e-6 and float(patch.get_linewidth()) > 0:
                    new_ec = _blend_rgba_over_rgb((ec[0], ec[1], ec[2], eff_ea), lbg)[:3]
                    patch.set_edgecolor(new_ec)
                elif eff_fa > 1e-6 and (float(patch.get_linewidth()) == 0 or eff_ea <= 1e-6):
                    # Avoid /CA 0 in PDF ExtGState for fill-only or edgecolor='none' patches
                    patch.set_linewidth(0.0)
                    patch.set_edgecolor(patch.get_facecolor())
            if has_trans:
                report.transparency_artists_flattened += 1
        elif should_flatten and has_trans:
            report.transparency_artists_flattened += 1

    for coll in fig.findobj(Collection):
        if not coll.get_visible():
            continue
        a = coll.get_alpha()
        a_f = float(a) if a is not None else 1.0
        fcs = coll.get_facecolors()
        ecs = coll.get_edgecolors()
        has_array = coll.get_array() is not None
        cmap_obj = getattr(coll, "cmap", None)
        has_trans = False
        if a is not None and a_f < 0.999:
            has_trans = True
        if fcs is not None and len(fcs) > 0:
            fa = np.asarray(fcs)
            if fa.ndim == 2 and fa.shape[1] >= 4 and np.any((fa[:, 3] > 1e-6) & (fa[:, 3] < 0.999)):
                has_trans = True
        if ecs is not None and len(ecs) > 0:
            ea = np.asarray(ecs)
            if ea.ndim == 2 and ea.shape[1] >= 4 and np.any((ea[:, 3] > 1e-6) & (ea[:, 3] < 0.999)):
                has_trans = True
        if has_trans:
            report.transparency_artists_found += 1
            try:
                bb = coll.get_datalim(coll.axes.transData) if coll.axes else None
                if bb is not None and bb.width > 0 and bb.height > 0:
                    translucent_poly_bboxes.append(bb)
            except Exception:
                pass
        if flatten_vector_artists:
            lbg = _local_bg(coll)
            if has_trans and has_array and cmap_obj is not None:
                # Bake alpha-blended colormap so pcolormesh/scatter(c=z)/contourf keep
                # exact visual blended color after set_alpha(1.0) and colorbars stay synced!
                try:
                    samples = cmap_obj(np.linspace(0.0, 1.0, 256))
                    eff_ca = samples[:, 3:4] * a_f
                    bg_vec = np.array(lbg, dtype=float).reshape(1, 3)
                    blended_rgb = np.clip(eff_ca * samples[:, :3] + (1.0 - eff_ca) * bg_vec, 0.0, 1.0)
                    blended_rgba = np.concatenate([blended_rgb, np.ones((256, 1), dtype=float)], axis=1)
                    new_cmap = ListedColormap(blended_rgba, name=f"{getattr(cmap_obj, 'name', 'cmap')}_flat")
                    # Clear colorbar.alpha BEFORE set_cmap so update_normal() doesn't re-apply alpha to cbar.solids!
                    cb = getattr(coll, "colorbar", None)
                    if cb is not None:
                        cb.alpha = 1.0
                        if getattr(cb, "solids", None) is not None:
                            cb.solids.set_alpha(1.0)
                    coll.set_cmap(new_cmap)
                    if cb is not None and getattr(cb, "solids", None) is not None:
                        cb.solids.set_alpha(1.0)
                except Exception:
                    pass
                # Also flatten any cached facecolors (e.g., QuadContourSet / contourf)
                fcs_post = coll.get_facecolors()
                if fcs_post is not None and len(fcs_post) > 0:
                    fa_post = np.asarray(fcs_post, dtype=float)
                    if fa_post.ndim == 2 and fa_post.shape[1] >= 4 and np.any((fa_post[:, 3] > 1e-6) & (fa_post[:, 3] < 0.999)):
                        nf_post, _ = _flatten_rgba_array(fa_post, lbg, a_f if a is not None else None)
                        coll.set_facecolors(nf_post)
            elif fcs is not None and len(fcs) > 0:
                new_fcs, _ = _flatten_rgba_array(np.asarray(fcs), lbg, a_f if a is not None else None)
                coll.set_facecolors(new_fcs)

            # Handle edgecolors: eliminate zero-alpha edgecolors (/CA 0 in PDF) on fill-only collections
            ecs_cur = coll.get_edgecolors()
            lws_c = np.asarray(coll.get_linewidths(), dtype=float) if coll.get_linewidths() is not None else np.array([])
            ecs_invisible = True
            if ecs_cur is not None and len(ecs_cur) > 0:
                ea_cur = np.asarray(ecs_cur, dtype=float)
                if ea_cur.ndim == 2 and ea_cur.shape[1] >= 4:
                    ecs_invisible = bool(np.all(ea_cur[:, 3] <= 1e-6))
                elif ea_cur.size > 0:
                    ecs_invisible = False
            no_stroke = (lws_c.size > 0 and bool(np.all(lws_c <= 1e-6))) or ecs_invisible

            if not no_stroke and ecs_cur is not None and len(ecs_cur) > 0:
                new_ecs, _ = _flatten_rgba_array(np.asarray(ecs_cur), lbg, a_f if a is not None else None)
                coll.set_edgecolors(new_ecs)
            elif no_stroke and type(coll).__name__ not in ("LineCollection", "EventCollection"):
                # Fill-only collection: force lw=0 and opaque edgecolor so PDF emits /CA 1 instead of /CA 0
                coll.set_linewidths([0.0])
                fcs_now = coll.get_facecolors()
                if fcs_now is not None and len(fcs_now) > 0 and not has_array:
                    coll.set_edgecolors(fcs_now)
                else:
                    coll.set_edgecolors([(*lbg, 1.0)])

            coll.set_alpha(1.0)
            if has_trans:
                report.transparency_artists_flattened += 1
                # Keep flattened translucent fills below data Line2D curves when at default zorder
                if coll.get_zorder() >= 2.0 and type(coll).__name__ == "PolyCollection":
                    coll.set_zorder(1.5)
        elif should_flatten and has_trans:
            report.transparency_artists_flattened += 1

    # Second sweep on colorbar solids in case any colorbar callback re-applied alpha
    if flatten_vector_artists:
        for coll in fig.findobj(Collection):
            if coll.get_visible():
                ca = coll.get_alpha()
                if ca is not None and float(ca) < 0.999:
                    coll.set_alpha(1.0)
                    fcs2 = coll.get_facecolors()
                    if fcs2 is not None and len(fcs2) > 0:
                        arr2 = np.asarray(fcs2, dtype=float)
                        if arr2.ndim == 2 and arr2.shape[1] >= 4 and np.any((arr2[:, 3] > 1e-6) & (arr2[:, 3] < 0.999)):
                            nf2, _ = _flatten_rgba_array(arr2, _local_bg(coll), None)
                            coll.set_facecolors(nf2)

    for im in list(fig.findobj(AxesImage)) + list(fig.findobj(FigureImage)):
        if not im.get_visible():
            continue
        a = im.get_alpha()
        has_trans = (a is not None and float(a) < 0.999)
        arr = im.get_array()
        if arr is not None:
            np_arr = np.asarray(arr)
            if np_arr.ndim == 3 and np_arr.shape[2] == 4:
                alpha_ch = np_arr[:, :, 3].astype(float)
                if np_arr.dtype == np.uint8:
                    alpha_ch = alpha_ch / 255.0
                if np.any(alpha_ch < 0.999):
                    has_trans = True
        if has_trans:
            report.transparency_artists_found += 1
            if flatten_vector_artists:
                lbg = _local_bg(im)
                rgba_img = im.to_rgba(im.get_array(), bytes=False, norm=True)
                eff_a = rgba_img[:, :, 3:4] * (float(a) if a is not None else 1.0)
                bg_arr = np.array(lbg, dtype=float).reshape(1, 1, 3)
                comp_rgb = np.clip(eff_a * rgba_img[:, :, :3] + (1.0 - eff_a) * bg_arr, 0.0, 1.0)
                im.set_data(comp_rgb)
                im.set_alpha(1.0)
                report.transparency_artists_flattened += 1
            elif should_flatten:
                report.transparency_artists_flattened += 1

    # Flatten legend frames explicitly (matplotlib defaults framealpha=0.8!)
    for leg in _all_figure_legends(fig) + [ax.get_legend() for ax in all_axes if ax.get_legend() is not None]:
        frame = leg.get_frame()
        if frame is not None and frame.get_visible():
            fa = frame.get_alpha()
            fc = mcolors.to_rgba(frame.get_facecolor())
            ec = mcolors.to_rgba(frame.get_edgecolor())
            if (fa is not None and float(fa) < 0.999) or (1e-6 < fc[3] < 0.999) or (1e-6 < ec[3] < 0.999):
                report.transparency_artists_found += 1
                if flatten_vector_artists:
                    lbg = _local_bg(leg)
                    eff_fa = _effective_baked_alpha(fc[3], float(fa) if fa is not None else None)
                    eff_ea = _effective_baked_alpha(ec[3], float(fa) if fa is not None else None)
                    frame.set_alpha(1.0)
                    if eff_fa <= 1e-6 and eff_ea <= 1e-6:
                        frame.set_visible(False)
                    else:
                        frame.set_facecolor(_blend_rgba_over_rgb((fc[0], fc[1], fc[2], eff_fa), lbg)[:3])
                        if eff_ea > 1e-6:
                            frame.set_edgecolor(_blend_rgba_over_rgb((ec[0], ec[1], ec[2], eff_ea), lbg)[:3])
                        else:
                            frame.set_linewidth(0.0)
                            frame.set_edgecolor(frame.get_facecolor())
                    report.transparency_artists_flattened += 1
                elif should_flatten:
                    report.transparency_artists_flattened += 1
        # Also flatten translucent legend handle artists (e.g. fill_between with label & alpha)
        if flatten_vector_artists:
            handles = getattr(leg, "legend_handles", None) or getattr(leg, "legendHandles", None) or []
            lbg = _local_bg(leg)
            for h in handles:
                try:
                    ha = h.get_alpha()
                    if ha is not None and float(ha) < 0.999:
                        if isinstance(h, Patch):
                            hfc = mcolors.to_rgba(h.get_facecolor())
                            h_eff_fa = _effective_baked_alpha(hfc[3], float(ha))
                            h.set_facecolor(_blend_rgba_over_rgb((hfc[0], hfc[1], hfc[2], h_eff_fa), lbg)[:3])
                            hec = mcolors.to_rgba(h.get_edgecolor())
                            h_eff_ea = _effective_baked_alpha(hec[3], float(ha))
                            if h_eff_ea > 1e-6 and float(h.get_linewidth()) > 0:
                                h.set_edgecolor(_blend_rgba_over_rgb((hec[0], hec[1], hec[2], h_eff_ea), lbg)[:3])
                            else:
                                h.set_linewidth(0.0)
                                h.set_edgecolor(h.get_facecolor())
                            h.set_alpha(1.0)
                        elif isinstance(h, Line2D):
                            hc = mcolors.to_rgba(h.get_color())
                            h_eff_a = float(ha) if hc[3] > 1e-6 else 0.0
                            h.set_color(_blend_rgba_over_rgb((hc[0], hc[1], hc[2], h_eff_a), lbg)[:3])
                            h.set_alpha(1.0)
                except Exception:
                    pass

    # Flatten text alpha & RGBA text color & bbox alpha
    out_of_range_tick_labels = _collect_out_of_range_tick_labels(fig)

    for t in fig.findobj(Text):
        if not t.get_visible() or id(t) in out_of_range_tick_labels:
            continue
        a = t.get_alpha()
        a_f = float(a) if a is not None else 1.0
        tc = mcolors.to_rgba(t.get_color())
        eff_ta = a_f if (a is not None and tc[3] > 1e-6) else tc[3]
        if (1e-6 < eff_ta < 0.999) or (a is not None and a_f < 0.999):
            report.transparency_artists_found += 1
            if flatten_vector_artists:
                lbg = _local_bg(t)
                t.set_color(_blend_rgba_over_rgb((tc[0], tc[1], tc[2], eff_ta), lbg)[:3])
                t.set_alpha(1.0)
                report.transparency_artists_flattened += 1
            elif should_flatten:
                report.transparency_artists_flattened += 1
        bbox_patch = t.get_bbox_patch()
        if bbox_patch is not None and bbox_patch.get_visible():
            ba = bbox_patch.get_alpha()
            ba_f = float(ba) if ba is not None else 1.0
            bfc = mcolors.to_rgba(bbox_patch.get_facecolor())
            bec = mcolors.to_rgba(bbox_patch.get_edgecolor())
            eff_ba = _effective_baked_alpha(bfc[3], float(ba) if ba is not None else None)
            eff_bea = _effective_baked_alpha(bec[3], float(ba) if ba is not None else None)
            if (ba is not None and ba_f < 0.999) or (1e-6 < eff_ba < 0.999) or (1e-6 < eff_bea < 0.999):
                report.transparency_artists_found += 1
                if flatten_vector_artists:
                    lbg = _local_bg(t)
                    bbox_patch.set_alpha(1.0)
                    if eff_ba <= 1e-6 and eff_bea <= 1e-6:
                        bbox_patch.set_visible(False)
                    else:
                        if eff_ba > 1e-6:
                            bbox_patch.set_facecolor(_blend_rgba_over_rgb((bfc[0], bfc[1], bfc[2], eff_ba), lbg)[:3])
                        if eff_bea > 1e-6 and float(bbox_patch.get_linewidth()) > 0:
                            bbox_patch.set_edgecolor(_blend_rgba_over_rgb((bec[0], bec[1], bec[2], eff_bea), lbg)[:3])
                        elif eff_ba > 1e-6:
                            bbox_patch.set_linewidth(0.0)
                            bbox_patch.set_edgecolor(bbox_patch.get_facecolor())
                    report.transparency_artists_flattened += 1
                elif should_flatten:
                    report.transparency_artists_flattened += 1

    # Flatten Annotation.arrow_patch alpha explicitly (not returned by Annotation.get_children())
    for ann in fig.findobj(Annotation):
        ap = getattr(ann, "arrow_patch", None)
        if ap is None or not ap.get_visible():
            continue
        apa = ap.get_alpha()
        apa_f = float(apa) if apa is not None else 1.0
        afc = mcolors.to_rgba(ap.get_facecolor())
        aec = mcolors.to_rgba(ap.get_edgecolor())
        eff_afa = _effective_baked_alpha(afc[3], float(apa) if apa is not None else None)
        eff_aea = _effective_baked_alpha(aec[3], float(apa) if apa is not None else None)
        if (apa is not None and apa_f < 0.999) or (1e-6 < eff_afa < 0.999) or (1e-6 < eff_aea < 0.999):
            report.transparency_artists_found += 1
            if flatten_vector_artists:
                lbg = _local_bg(ann)
                ap.set_alpha(1.0)
                if eff_afa > 1e-6:
                    ap.set_facecolor(_blend_rgba_over_rgb((afc[0], afc[1], afc[2], eff_afa), lbg)[:3])
                if eff_aea > 1e-6:
                    ap.set_edgecolor(_blend_rgba_over_rgb((aec[0], aec[1], aec[2], eff_aea), lbg)[:3])
                report.transparency_artists_flattened += 1
            elif should_flatten:
                report.transparency_artists_flattened += 1

    # Check if multiple translucent fills overlapped
    for i in range(len(translucent_poly_bboxes)):
        for j in range(i + 1, len(translucent_poly_bboxes)):
            if translucent_poly_bboxes[i].overlaps(translucent_poly_bboxes[j]):
                report.overlapping_translucent_fills = True
                break


def _snapshot_embedded_image_sources(fig: Figure) -> Dict[int, Dict[str, Any]]:
    """Capture original image array dimensionality BEFORE alpha flattening converts 2D heatmaps to 3D RGB."""
    snap: Dict[int, Dict[str, Any]] = {}
    for im in list(fig.findobj(AxesImage)) + list(fig.findobj(FigureImage)):
        if not im.get_visible():
            continue
        arr = im.get_array()
        if arr is None:
            continue
        np_arr = np.asarray(arr)
        if np_arr.ndim < 2:
            continue
        src_h, src_w = int(np_arr.shape[0]), int(np_arr.shape[1])
        snap[id(im)] = {
            "source_pixel_width": src_w,
            "source_pixel_height": src_h,
            "channels": 1 if np_arr.ndim == 2 else int(np_arr.shape[2]),
            "likely_data_matrix_heatmap": bool(np_arr.ndim == 2),
        }
    return snap


def _audit_embedded_images(
    fig: Figure,
    report: PrepReport,
    source_snapshot: Optional[Dict[int, Dict[str, Any]]] = None,
) -> None:
    """Measure true native effective DPI of embedded AxesImage/FigureImage artists."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    dpi = float(fig.dpi)

    images = list(fig.findobj(AxesImage)) + list(fig.findobj(FigureImage))
    for idx, im in enumerate(images):
        if not im.get_visible():
            continue
        arr = im.get_array()
        if arr is None:
            continue
        np_arr = np.asarray(arr)
        if np_arr.ndim < 2:
            continue
        orig = (source_snapshot or {}).get(id(im))
        src_h = int(orig["source_pixel_height"]) if orig else int(np_arr.shape[0])
        src_w = int(orig["source_pixel_width"]) if orig else int(np_arr.shape[1])
        try:
            bb = im.get_window_extent(renderer)
            ren_w_in = float(bb.width) / dpi
            ren_h_in = float(bb.height) / dpi
        except Exception:
            continue
        if ren_w_in <= 0 or ren_h_in <= 0:
            continue
        eff_dpi_x = src_w / ren_w_in
        eff_dpi_y = src_h / ren_h_in
        # Preserve original 2D matrix classification even if alpha flattening baked it into 3D RGB
        is_small_matrix = (
            bool(orig["likely_data_matrix_heatmap"])
            if orig is not None
            else (np_arr.ndim == 2)
        )
        channels = int(orig["channels"]) if orig is not None else (1 if np_arr.ndim == 2 else int(np_arr.shape[2]))
        report.embedded_images.append({
            "index": idx,
            "source_pixel_width": src_w,
            "source_pixel_height": src_h,
            "rendered_width_mm": round(ren_w_in * MM_PER_INCH, 2),
            "rendered_height_mm": round(ren_h_in * MM_PER_INCH, 2),
            "native_effective_dpi_x": round(eff_dpi_x, 2),
            "native_effective_dpi_y": round(eff_dpi_y, 2),
            "min_native_effective_dpi": round(min(eff_dpi_x, eff_dpi_y), 2),
            "channels": channels,
            "likely_data_matrix_heatmap": is_small_matrix,
        })


def _measure_content_bbox_px_detailed(fig: Figure) -> Tuple[float, float, float, float, List[Tuple[str, Any, Text]]]:
    """Compute exact tight display-pixel bounding box of all visible artwork elements,
    retaining Text artist references for targeted collision resolution."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    w_px = float(fig.bbox.width)
    h_px = float(fig.bbox.height)

    min_x, min_y = w_px, h_px
    max_x, max_y = 0.0, 0.0
    text_boxes: List[Tuple[str, Any, Text]] = []

    def _include_bbox(bb):
        nonlocal min_x, min_y, max_x, max_y
        if bb is None:
            return
        if not (math.isfinite(bb.x0) and math.isfinite(bb.y0) and math.isfinite(bb.x1) and math.isfinite(bb.y1)):
            return
        if bb.width <= 0 and bb.height <= 0:
            return
        min_x = min(min_x, float(bb.x0))
        min_y = min(min_y, float(bb.y0))
        max_x = max(max_x, float(bb.x1))
        max_y = max(max_y, float(bb.y1))

    for ax in fig.axes:
        if not ax.get_visible():
            continue
        _include_bbox(ax.get_window_extent(renderer))
        try:
            _include_bbox(ax.get_tightbbox(renderer, call_axes_locator=True))
        except Exception:
            pass
        leg = ax.get_legend()
        if leg is not None and leg.get_visible():
            try:
                _include_bbox(leg.get_window_extent(renderer))
            except Exception:
                pass

    for leg in _all_figure_legends(fig):
        if leg.get_visible():
            try:
                _include_bbox(leg.get_window_extent(renderer))
            except Exception:
                pass

    out_of_range_tick_labels = _collect_out_of_range_tick_labels(fig)

    for t in fig.findobj(Text):
        if not t.get_visible() or id(t) in out_of_range_tick_labels:
            continue
        txt = t.get_text()
        if not txt or not txt.strip():
            continue
        try:
            bb = t.get_window_extent(renderer)
        except Exception:
            continue
        if bb.width <= 0 or bb.height <= 0:
            continue
        # Only skip text that is actually clipped by a non-None clip_box (e.g. axes-clipped
        # ax.text(..., clip_on=True) placed outside axes). Subplot titles and axis labels
        # have clip_on=True with clip_box=None, so they are ALWAYS included.
        clip_box = t.get_clip_box()
        if t.get_clip_on() and clip_box is not None:
            if not bb.overlaps(clip_box):
                continue
        _include_bbox(bb)
        text_boxes.append((txt.strip().replace("\n", " ")[:40], bb, t))

    if min_x > max_x or min_y > max_y:
        return 0.0, 0.0, w_px, h_px, text_boxes
    return min_x, min_y, max_x, max_y, text_boxes


def _measure_content_bbox_px(fig: Figure) -> Tuple[float, float, float, float, List[Tuple[str, Any]]]:
    min_x, min_y, max_x, max_y, detailed = _measure_content_bbox_px_detailed(fig)
    return min_x, min_y, max_x, max_y, [(lbl, bb) for lbl, bb, _ in detailed]


def _text_obb_axes_and_extents(art: Text, bb: Any, px_per_pt: float) -> Tuple[float, float, Tuple[float, float], Tuple[float, float], float, float]:
    """Return (cx, cy, u_vec, v_vec, half_len, half_thick) for a Text artist's oriented box."""
    cx = 0.5 * (float(bb.x0) + float(bb.x1))
    cy = 0.5 * (float(bb.y0) + float(bb.y1))
    w = float(bb.width)
    h = float(bb.height)
    deg = float(art.get_rotation()) % 180.0
    if deg < 5.0 or deg > 175.0:
        return cx, cy, (1.0, 0.0), (0.0, 1.0), 0.5 * w, 0.5 * h
    if abs(deg - 90.0) < 5.0:
        return cx, cy, (0.0, 1.0), (-1.0, 0.0), 0.5 * h, 0.5 * w

    rad = math.radians(deg)
    ux, uy = math.cos(rad), math.sin(rad)
    vx, vy = -uy, ux
    n_lines = max(1, art.get_text().count("\n") + 1)
    thick = max(2.0, float(art.get_fontsize()) * px_per_pt * 1.15 * n_lines)
    c_abs, s_abs = abs(ux), abs(uy)
    est_l_w = (w - thick * s_abs) / max(c_abs, 1e-3)
    est_l_h = (h - thick * c_abs) / max(s_abs, 1e-3)
    length = max(thick, min(math.hypot(w, h), max(est_l_w, est_l_h, 0.5 * (est_l_w + est_l_h))))
    return cx, cy, (ux, uy), (vx, vy), 0.5 * length, 0.5 * thick


def _obb_min_penetration_pt(art1: Text, b1: Any, art2: Text, b2: Any, px_per_pt: float) -> float:
    """2D Separating Axis Theorem minimum penetration (in pt) between two text OBBs."""
    c1x, c1y, u1, v1, hl1, ht1 = _text_obb_axes_and_extents(art1, b1, px_per_pt)
    c2x, c2y, u2, v2, hl2, ht2 = _text_obb_axes_and_extents(art2, b2, px_per_pt)
    dx, dy = c2x - c1x, c2y - c1y
    min_pen = float("inf")
    for ax, ay in (u1, v1, u2, v2):
        dist = abs(dx * ax + dy * ay)
        r1 = hl1 * abs(u1[0] * ax + u1[1] * ay) + ht1 * abs(v1[0] * ax + v1[1] * ay)
        r2 = hl2 * abs(u2[0] * ax + u2[1] * ay) + ht2 * abs(v2[0] * ax + v2[1] * ay)
        pen = (r1 + r2) - dist
        if pen <= 0.0:
            return 0.0
        if pen < min_pen:
            min_pen = pen
    return min_pen / px_per_pt


def _compute_overflow_detailed(
    fig: Figure, margin_mm: float
) -> Tuple[Dict[str, float], List[Dict[str, Any]], List[Tuple[Text, Text]]]:
    w_px = float(fig.bbox.width)
    h_px = float(fig.bbox.height)
    px_per_pt = max(1e-6, float(fig.dpi) / 72.0)
    pad_px = min(margin_mm / MM_PER_INCH * float(fig.dpi), 0.04 * min(w_px, h_px))
    min_x, min_y, max_x, max_y, text_boxes = _measure_content_bbox_px_detailed(fig)

    ov = {
        "left": round(max(0.0, pad_px - min_x), 2),
        "right": round(max(0.0, max_x - (w_px - pad_px)), 2),
        "bottom": round(max(0.0, pad_px - min_y), 2),
        "top": round(max(0.0, max_y - (h_px - pad_px)), 2),
        "strict_left": round(max(0.0, 0.0 - min_x), 2),
        "strict_right": round(max(0.0, max_x - w_px), 2),
        "strict_bottom": round(max(0.0, 0.0 - min_y), 2),
        "strict_top": round(max(0.0, max_y - h_px), 2),
    }

    overlaps: List[Dict[str, Any]] = []
    artist_pairs: List[Tuple[Text, Text]] = []
    # Check meaningful text-to-text overlaps using DPI-independent pt thresholds + 2% area ratio
    # (using 2D OBB SAT for obliquely rotated text labels so parallel angled tick labels never false-alarm).
    for i in range(len(text_boxes)):
        t1, b1, art1 = text_boxes[i]
        a1 = b1.width * b1.height
        if a1 <= 0:
            continue
        rot1 = float(art1.get_rotation()) % 90.0
        oblique1 = 5.0 <= rot1 <= 85.0
        for j in range(i + 1, len(text_boxes)):
            t2, b2, art2 = text_boxes[j]
            if not b1.overlaps(b2):
                continue
            ix0 = max(b1.x0, b2.x0)
            iy0 = max(b1.y0, b2.y0)
            ix1 = min(b1.x1, b2.x1)
            iy1 = min(b1.y1, b2.y1)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            iw = ix1 - ix0
            ih = iy1 - iy0
            iw_pt = iw / px_per_pt
            ih_pt = ih / px_per_pt
            inter = iw * ih
            a2 = b2.width * b2.height
            ratio = inter / min(a1, a2) if min(a1, a2) > 0 else 0.0
            min_h = min(b1.height, b2.height)
            min_w = min(b1.width, b2.width)
            rot2 = float(art2.get_rotation()) % 90.0
            oblique2 = 5.0 <= rot2 <= 85.0
            if oblique1 or oblique2:
                pen_pt = _obb_min_penetration_pt(art1, b1, art2, b2, px_per_pt)
                is_overlap = pen_pt > 0.75
            else:
                is_overlap = (
                    iw_pt > 0.25
                    and ih_pt > 0.25
                    and (
                        ratio > 0.02
                        or (min_h > 0 and ih > 0.30 * min_h)
                        or (min_w > 0 and iw > 0.30 * min_w)
                    )
                )
            if is_overlap:
                overlaps.append({
                    "text_a": t1,
                    "text_b": t2,
                    "overlap_ratio": float(round(float(ratio), 3)),
                    "overlap_w_pt": float(round(float(iw_pt), 2)),
                    "overlap_h_pt": float(round(float(ih_pt), 2)),
                })
                artist_pairs.append((art1, art2))
    return ov, overlaps, artist_pairs


def _compute_overflow(fig: Figure, margin_mm: float) -> Tuple[Dict[str, float], List[Dict[str, Any]]]:
    ov, overlaps, _ = _compute_overflow_detailed(fig, margin_mm)
    return ov, overlaps


def _wrap_text_outside_math(s: str, max_lines: int = 3) -> Optional[str]:
    """Insert a balanced newline into the longest line outside $...$ spans (up to max_lines)."""
    lines = s.split("\n")
    if len(lines) >= max_lines:
        return None
    target_idx = max(range(len(lines)), key=lambda i: len(lines[i]))
    seg = lines[target_idx]
    if len(seg.strip()) < 10:
        return None
    in_math = False
    space_cands: List[int] = []
    hyphen_cands: List[int] = []
    for idx, ch in enumerate(seg):
        if ch == "$":
            bs = 0
            k = idx - 1
            while k >= 0 and seg[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 0:
                in_math = not in_math
        elif not in_math and 3 <= idx <= len(seg) - 4:
            if ch == " ":
                space_cands.append(idx)
            elif ch == "-":
                hyphen_cands.append(idx)
    mid = len(seg) / 2.0
    if space_cands:
        best_idx = min(space_cands, key=lambda idx: abs(idx - mid))
        new_seg = seg[:best_idx] + "\n" + seg[best_idx + 1 :]
    elif hyphen_cands:
        best_idx = min(hyphen_cands, key=lambda idx: abs(idx - mid))
        new_seg = seg[: best_idx + 1] + "\n" + seg[best_idx + 1 :]
    else:
        return None
    lines[target_idx] = new_seg
    return "\n".join(lines)


def _crowded_sibling_titles(fig: Figure, title_artists: List[Text], min_gap_pt: float = 6.0) -> List[Text]:
    """Return subplot title artists that overlap or sit closer than `min_gap_pt` horizontally
    to another same-row subplot title (e.g. 'Density(b)' with ~0 pt clearance)."""
    if len(title_artists) < 2:
        return []
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    px_per_pt = max(1e-6, float(fig.dpi) / 72.0)
    boxes: List[Tuple[Text, Any]] = []
    for t in title_artists:
        if not t.get_visible() or not t.get_text().strip():
            continue
        try:
            bb = t.get_window_extent(rend)
            if bb.width > 0 and bb.height > 0:
                boxes.append((t, bb))
        except Exception:
            continue
    crowded: Dict[int, Text] = {}
    for i in range(len(boxes)):
        t1, b1 = boxes[i]
        for j in range(i + 1, len(boxes)):
            t2, b2 = boxes[j]
            ih = min(b1.y1, b2.y1) - max(b1.y0, b2.y0)
            min_h = min(b1.height, b2.height)
            if min_h <= 0 or ih <= 0.30 * min_h:
                continue
            gap_px = max(b1.x0 - b2.x1, b2.x0 - b1.x1)
            gap_pt = gap_px / px_per_pt
            if gap_pt < min_gap_pt:
                crowded[id(t1)] = t1
                crowded[id(t2)] = t2
    return list(crowded.values())


def _resolve_text_overlaps(fig: Figure, spec: ExportSpec, report: PrepReport) -> bool:
    """Resolve remaining text-to-text collisions and crowded sibling subplot titles on a
    fixed-size canvas while honoring spec.min_font_size_pt (never dropping below it or 6.0 pt)."""
    changed = False
    floor_pt = float(spec.min_font_size_pt) if spec.min_font_size_pt is not None else 5.5
    floor_pt = max(5.5, floor_pt)

    title_artists: List[Text] = []
    title_ids: Set[int] = set()
    for ax in fig.axes:
        for cand in (ax.title, getattr(ax, "_left_title", None), getattr(ax, "_right_title", None)):
            if cand is not None and cand.get_visible() and cand.get_text().strip():
                if id(cand) not in title_ids:
                    title_ids.add(id(cand))
                    title_artists.append(cand)

    ov_cur, overlaps_cur, pairs_cur = _compute_overflow_detailed(fig, spec.margin_mm)
    crowded_titles = _crowded_sibling_titles(fig, title_artists, min_gap_pt=6.0)
    if not overlaps_cur and not crowded_titles:
        return False

    # Step 1: If any subplot title collides OR sits closer than 6 pt to a sibling title,
    # uniformly scale sibling titles down in 0.5 pt increments (clamped to floor_pt).
    colliding_ids = {id(a) for pair in pairs_cur for a in pair}
    if (colliding_ids & title_ids) or crowded_titles:
        orig_min_title = min(float(t.get_fontsize()) for t in title_artists)
        min_allowed = max(floor_pt, round(orig_min_title * 0.70, 2))
        title_scaled = False
        for _ in range(10):
            ov_cur, overlaps_cur, pairs_cur = _compute_overflow_detailed(fig, spec.margin_mm)
            colliding_ids = {id(a) for pair in pairs_cur for a in pair}
            crowded_titles = _crowded_sibling_titles(fig, title_artists, min_gap_pt=6.0)
            if not (colliding_ids & title_ids) and not crowded_titles:
                break
            can_shrink = any(float(t.get_fontsize()) > min_allowed + 0.05 for t in title_artists)
            if not can_shrink:
                break
            for t in title_artists:
                new_fs = max(min_allowed, float(t.get_fontsize()) - 0.5)
                if abs(new_fs - float(t.get_fontsize())) > 1e-6:
                    t.set_fontsize(new_fs)
                    changed = True
                    title_scaled = True
            report.layout_reflow_applied = True
        if title_scaled:
            final_t_fs = min(float(t.get_fontsize()) for t in title_artists)
            report.notes.append(
                f"Adjusted sibling subplot title font size to {final_t_fs:.1f} pt to eliminate title collision/crowding on fixed canvas."
            )

    # Step 2: If subplot titles STILL collide or remain crowded (< 6 pt gap) at floor_pt,
    # wrap the widest colliding/crowded title cleanly outside $...$ spans (up to 3 lines).
    for _ in range(len(title_artists) * 2 + 2):
        ov_cur, overlaps_cur, pairs_cur = _compute_overflow_detailed(fig, spec.margin_mm)
        crowded_ids = {id(t) for t in _crowded_sibling_titles(fig, title_artists, min_gap_pt=6.0)}
        colliding_titles = [
            t for t in title_artists
            if id(t) in ({id(a) for pair in pairs_cur for a in pair} | crowded_ids)
        ]
        if not colliding_titles:
            break
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        colliding_titles.sort(key=lambda t: float(t.get_window_extent(rend).width), reverse=True)
        wrapped_any = False
        for t in colliding_titles:
            wrapped = _wrap_text_outside_math(t.get_text())
            if wrapped is not None:
                t.set_text(wrapped)
                changed = True
                wrapped_any = True
                report.layout_reflow_applied = True
                report.notes.append(f"Wrapped colliding/crowded title {t.get_text()!r} onto two lines within fixed canvas.")
                break
        if not wrapped_any:
            break

    # Step 3: Handle non-title colliding texts (e.g., dense x-ticks, inset corner x/y ticks, ylabel vs title, or sibling axis labels)
    ov_cur, overlaps_cur, pairs_cur = _compute_overflow_detailed(fig, spec.margin_mm)
    if overlaps_cur:
        for _ in range(6):
            ov_cur, overlaps_cur, pairs_cur = _compute_overflow_detailed(fig, spec.margin_mm)
            if not overlaps_cur:
                break
            xtick_to_ax: Dict[int, Any] = {}
            ytick_to_ax: Dict[int, Any] = {}
            for ax in _all_axes(fig):
                for tick in list(ax.xaxis.get_major_ticks()) + list(ax.xaxis.get_minor_ticks()):
                    xtick_to_ax[id(tick.label1)] = ax
                    xtick_to_ax[id(tick.label2)] = ax
                for tick in list(ax.yaxis.get_major_ticks()) + list(ax.yaxis.get_minor_ticks()):
                    ytick_to_ax[id(tick.label1)] = ax
                    ytick_to_ax[id(tick.label2)] = ax

            step_changed = False
            # 3a. Colliding x-tick labels on same axis, OR corner x-tick vs y-tick on same axis (including inset_axes!)
            tick_axes_to_fix = set()
            corner_xy_axes_to_fix = set()
            for a1, a2 in pairs_cur:
                if id(a1) in xtick_to_ax and xtick_to_ax.get(id(a1)) is xtick_to_ax.get(id(a2)):
                    tick_axes_to_fix.add(xtick_to_ax[id(a1)])
                elif (id(a1) in xtick_to_ax and id(a2) in ytick_to_ax and xtick_to_ax[id(a1)] is ytick_to_ax[id(a2)]):
                    corner_xy_axes_to_fix.add(xtick_to_ax[id(a1)])
                elif (id(a2) in xtick_to_ax and id(a1) in ytick_to_ax and xtick_to_ax[id(a2)] is ytick_to_ax[id(a1)]):
                    corner_xy_axes_to_fix.add(xtick_to_ax[id(a2)])
            for ax in corner_xy_axes_to_fix:
                try:
                    cur_x_vis = [lbl for lbl in ax.get_xticklabels() if lbl.get_visible() and lbl.get_text().strip()]
                    if len(cur_x_vis) >= 3:
                        ax.xaxis.set_major_locator(MaxNLocator(nbins=max(2, len(cur_x_vis) - 1), prune="lower"))
                    else:
                        ax.yaxis.set_major_locator(MaxNLocator(nbins=3, prune="lower"))
                    step_changed = True
                    changed = True
                    report.layout_reflow_applied = True
                    report.notes.append("Pruned lower corner tick on compact/inset axis to eliminate x/y tick label overlap.")
                except Exception:
                    pass
            for ax in tick_axes_to_fix:
                lbls = [lbl for lbl in ax.get_xticklabels() if lbl.get_visible() and lbl.get_text().strip()]
                if lbls and all(abs(float(lbl.get_rotation())) < 5.0 for lbl in lbls):
                    for lbl in lbls:
                        lbl.set_rotation(30)
                        lbl.set_ha("right")
                    step_changed = True
                    changed = True
                    report.layout_reflow_applied = True
                elif lbls and any(float(lbl.get_fontsize()) - 0.5 >= floor_pt - 1e-6 for lbl in lbls):
                    for lbl in lbls:
                        lbl.set_fontsize(max(floor_pt, float(lbl.get_fontsize()) - 0.5))
                    step_changed = True
                    changed = True
                    report.layout_reflow_applied = True

            # 3b. Colliding texts on distinct sibling axes: slightly widen inter-axes gap (skip inset axes_locator children)
            if not step_changed and len(fig.axes) >= 2:
                cross_ax = any(
                    a1.axes is not None and a2.axes is not None and a1.axes is not a2.axes
                    for a1, a2 in pairs_cur
                )
                if cross_ax:
                    try:
                        fig.set_layout_engine(None)
                    except Exception:
                        pass
                    for ax in fig.axes:
                        if getattr(ax, "get_axes_locator", lambda: None)() is not None:
                            continue
                        b = ax.get_position().frozen()
                        if b.width > 0.12:
                            cx = b.x0 + 0.5 * b.width
                            nw = b.width * 0.94
                            ax.set_position([cx - 0.5 * nw, b.y0, nw, b.height])
                            step_changed = True
                            changed = True
                            report.layout_reflow_applied = True

            # 3c. Fallback: reduce colliding text font sizes down to floor_pt, or wrap long colliding axis labels
            if not step_changed:
                colliding_arts = list({id(a): a for pair in pairs_cur for a in pair}.values())
                for a in colliding_arts:
                    cur_fs = float(a.get_fontsize())
                    if cur_fs - 0.5 >= floor_pt - 1e-6:
                        a.set_fontsize(max(floor_pt, cur_fs - 0.5))
                        step_changed = True
                        changed = True
                        report.layout_reflow_applied = True
            if not step_changed:
                colliding_arts = list({id(a): a for pair in pairs_cur for a in pair}.values())
                colliding_arts.sort(key=lambda a: len(a.get_text()), reverse=True)
                for a in colliding_arts:
                    wrapped = _wrap_text_outside_math(a.get_text())
                    if wrapped is not None:
                        a.set_text(wrapped)
                        step_changed = True
                        changed = True
                        report.layout_reflow_applied = True
                        report.notes.append(f"Wrapped colliding label {wrapped!r} onto two lines within fixed canvas.")
                        break

            if not step_changed:
                break

    return changed


def _rebuild_legend_with_cols(parent: Any, leg: Any, new_ncols: int, new_fs: float, is_fig_legend: bool) -> Any:
    """Rebuild an axes or figure legend with fewer columns while preserving handles, labels,
    location, bbox_to_anchor, title, and frame styling."""
    handles = list(getattr(leg, "legend_handles", None) or getattr(leg, "legendHandles", None) or [])
    labels = [t.get_text() for t in leg.get_texts()]
    if not handles or len(handles) != len(labels):
        return leg
    loc = getattr(leg, "_loc", "best")
    frameon = bool(leg.get_frame_on())
    title_txt = leg.get_title().get_text() if leg.get_title() is not None else None
    title_fs = float(leg.get_title().get_fontsize()) if (leg.get_title() is not None and title_txt) else None
    old_frame = leg.get_frame()
    old_fc = old_frame.get_facecolor() if old_frame is not None else None
    old_ec = old_frame.get_edgecolor() if old_frame is not None else None
    old_lw = float(old_frame.get_linewidth()) if old_frame is not None else None
    old_alpha = old_frame.get_alpha() if old_frame is not None else None

    kwargs: Dict[str, Any] = {
        "loc": loc,
        "ncols": max(1, int(new_ncols)),
        "fontsize": new_fs,
        "frameon": frameon,
        "columnspacing": min(float(getattr(leg, "columnspacing", 2.0)), 0.9),
        "handletextpad": min(float(getattr(leg, "handletextpad", 0.8)), 0.45),
        "handlelength": min(float(getattr(leg, "handlelength", 2.0)), 1.4),
        "borderpad": min(float(getattr(leg, "borderpad", 0.4)), 0.3),
        "labelspacing": min(float(getattr(leg, "labelspacing", 0.5)), 0.35),
    }
    if title_txt:
        kwargs["title"] = title_txt
        if title_fs is not None:
            kwargs["title_fontsize"] = min(title_fs, new_fs + 0.5)
    bta = getattr(leg, "_bbox_to_anchor", None)
    if bta is not None:
        kwargs["bbox_to_anchor"] = bta
        bt = getattr(leg, "_bbox_transform", None)
        if bt is not None:
            kwargs["bbox_transform"] = bt

    if is_fig_legend:
        leg.remove()
        new_leg = parent.legend(handles, labels, **kwargs)
    else:
        new_leg = parent.legend(handles, labels, **kwargs)

    nf = new_leg.get_frame()
    if nf is not None and frameon:
        if old_fc is not None:
            nf.set_facecolor(old_fc)
        if old_ec is not None:
            nf.set_edgecolor(old_ec)
        if old_lw is not None:
            nf.set_linewidth(old_lw)
        if old_alpha is not None:
            nf.set_alpha(old_alpha)
    return new_leg


def _fit_oversized_legends(fig: Figure, spec: ExportSpec, report: PrepReport) -> bool:
    """Detect and compact multi-column or oversized legends that overflow their axes,
    collide with sibling subplots, or extend outside the fixed canvas width."""
    changed = False
    floor_pt = max(5.5, float(spec.min_font_size_pt)) if spec.min_font_size_pt is not None else 5.5
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    w_px = float(fig.bbox.width)

    # 1. Axes-level legends
    visible_axes = [ax for ax in _all_axes(fig) if ax.get_visible()]
    for ax in visible_axes:
        leg = ax.get_legend()
        if leg is None or not leg.get_visible():
            continue
        for _attempt in range(4):
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            try:
                leg_bb = leg.get_window_extent(renderer)
                ax_bb = ax.get_window_extent(renderer)
            except Exception:
                break
            is_internal = getattr(leg, "_bbox_to_anchor", None) is None
            hits_canvas = (leg_bb.x0 < 0.0) or (leg_bb.x1 > w_px)
            hits_other_ax = False
            for other in visible_axes:
                if other is ax:
                    continue
                try:
                    obb = other.get_window_extent(renderer)
                    if leg_bb.overlaps(obb):
                        hits_other_ax = True
                        break
                except Exception:
                    continue
            too_wide_for_ax = is_internal and (leg_bb.width > ax_bb.width * 0.94)
            if not (hits_canvas or hits_other_ax or too_wide_for_ax):
                break

            cur_ncols = int(getattr(leg, "_ncols", 1) or 1)
            txts = [t for t in leg.get_texts() if t.get_visible()]
            cur_fs = min((float(t.get_fontsize()) for t in txts), default=7.0)
            if cur_ncols > 1:
                next_ncols = max(1, cur_ncols - 1) if cur_ncols <= 3 else max(1, math.ceil(cur_ncols / 2))
                new_fs = max(floor_pt, min(cur_fs, 7.0))
                leg = _rebuild_legend_with_cols(ax, leg, next_ncols, new_fs, is_fig_legend=False)
                changed = True
                report.layout_reflow_applied = True
                report.notes.append(f"Reflowed oversized legend from {cur_ncols} to {next_ncols} column(s) to fit fixed canvas without overlapping sibling axes.")
            elif cur_fs > floor_pt + 0.15:
                new_fs = max(floor_pt, cur_fs - 0.8)
                leg = _rebuild_legend_with_cols(ax, leg, 1, new_fs, is_fig_legend=False)
                changed = True
                report.layout_reflow_applied = True
                report.notes.append(f"Compacted legend font size to {new_fs:.1f} pt to fit narrow axes.")
            else:
                break

    # 2. Figure-level legends wider than canvas width
    for leg in list(_all_figure_legends(fig)):
        if not leg.get_visible():
            continue
        for _attempt in range(4):
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            try:
                leg_bb = leg.get_window_extent(renderer)
            except Exception:
                break
            if leg_bb.width <= w_px * 0.94:
                break
            cur_ncols = int(getattr(leg, "_ncols", 1) or 1)
            txts = [t for t in leg.get_texts() if t.get_visible()]
            cur_fs = min((float(t.get_fontsize()) for t in txts), default=7.0)
            if cur_ncols > 1:
                next_ncols = max(1, math.ceil(cur_ncols / 2))
                new_fs = max(floor_pt, min(cur_fs, 7.5))
                leg = _rebuild_legend_with_cols(fig, leg, next_ncols, new_fs, is_fig_legend=True)
                changed = True
                report.layout_reflow_applied = True
                report.notes.append(f"Reflowed wide figure legend from {cur_ncols} to {next_ncols} column(s) to fit fixed canvas width.")
            elif cur_fs > floor_pt + 0.15:
                new_fs = max(floor_pt, cur_fs - 0.8)
                leg = _rebuild_legend_with_cols(fig, leg, 1, new_fs, is_fig_legend=True)
                changed = True
                report.layout_reflow_applied = True
            else:
                break

    return changed


def _pull_figure_legends_inside(fig: Figure, pad_x_frac: float, pad_y_frac: float, report: PrepReport) -> Dict[str, float]:
    """Pull any overflowing figure-level legends inside the safe canvas band and return
    extra margin fractions to reserve on each side so axes don't collide with the legend."""
    reserved = {"left": 0.0, "right": 0.0, "bottom": 0.0, "top": 0.0}
    fig_legends = [lg for lg in _all_figure_legends(fig) if lg.get_visible()]
    if not fig_legends:
        return reserved
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    w_px = float(fig.bbox.width)
    h_px = float(fig.bbox.height)
    px_pad_x = pad_x_frac * w_px
    px_pad_y = pad_y_frac * h_px

    for lg in fig_legends:
        moved = False
        for _ in range(3):
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            try:
                bb = lg.get_window_extent(renderer)
            except Exception:
                break
            ov_top = max(0.0, bb.y1 - (h_px - px_pad_y))
            ov_bot = max(0.0, px_pad_y - bb.y0)
            ov_left = max(0.0, px_pad_x - bb.x0)
            ov_right = max(0.0, bb.x1 - (w_px - px_pad_x))
            if ov_top <= 0.5 and ov_bot <= 0.5 and ov_left <= 0.5 and ov_right <= 0.5:
                break
            # Account for matplotlib borderaxespad by shifting directly by measured bb overflow
            new_x0 = (bb.x0 + ov_left - ov_right) / w_px
            new_y0 = (bb.y0 + ov_bot - ov_top) / h_px
            leg_w = bb.width / w_px
            leg_h = bb.height / h_px
            new_x0 = max(pad_x_frac, min(1.0 - pad_x_frac - leg_w, new_x0))
            new_y0 = max(pad_y_frac, min(1.0 - pad_y_frac - leg_h, new_y0))
            try:
                lg.borderaxespad = 0.0
                lg.set_loc("lower left")
                lg.set_bbox_to_anchor((new_x0, new_y0), transform=fig.transFigure)
                moved = True
                report.layout_reflow_applied = True
            except Exception:
                break
            if ov_top > 0.5:
                reserved["top"] = max(reserved["top"], min(0.32, (1.0 - new_y0) + 0.02))
            if ov_bot > 0.5:
                reserved["bottom"] = max(reserved["bottom"], min(0.32, (new_y0 + leg_h) + 0.02))
            if ov_left > 0.5:
                reserved["left"] = max(reserved["left"], min(0.35, (new_x0 + leg_w) + 0.02))
            if ov_right > 0.5:
                reserved["right"] = max(reserved["right"], min(0.35, (1.0 - new_x0) + 0.02))
        if moved:
            report.notes.append("Pulled overflowing figure-level legend inside safe canvas margin and reserved axes clearance.")
    return reserved


def _reflow_fixed_canvas(fig: Figure, spec: ExportSpec, report: PrepReport, allow_reflow: bool = True) -> None:
    """Keep exact target physical size while iteratively refitting all artists inside margins
    and eliminating text-to-text collisions."""
    ov0, overlaps0 = _compute_overflow(fig, spec.margin_mm)
    report.overflow_before_px = ov0
    total_ov0 = ov0["left"] + ov0["right"] + ov0["bottom"] + ov0["top"]

    def _has_crowded_titles() -> bool:
        t_arts = [
            cand
            for ax in fig.axes
            for cand in (ax.title, getattr(ax, "_left_title", None), getattr(ax, "_right_title", None))
            if cand is not None and cand.get_visible() and cand.get_text().strip()
        ]
        return bool(_crowded_sibling_titles(fig, t_arts, min_gap_pt=6.0))

    if not allow_reflow:
        report.overflow_after_px = ov0
        report.overlapping_text_pairs = overlaps0
        return

    # Always check for oversized / sibling-colliding legends even if outer canvas margins look clean
    if _fit_oversized_legends(fig, spec, report):
        ov0, overlaps0 = _compute_overflow(fig, spec.margin_mm)
        total_ov0 = ov0["left"] + ov0["right"] + ov0["bottom"] + ov0["top"]

    if total_ov0 <= 0.5 and len(overlaps0) == 0 and not _has_crowded_titles():
        report.overflow_after_px = ov0
        report.overlapping_text_pairs = overlaps0
        return

    w_px = float(fig.bbox.width)
    h_px = float(fig.bbox.height)
    pad_x_frac = min(spec.margin_mm / MM_PER_INCH * float(fig.dpi), 0.04 * min(w_px, h_px)) / w_px
    pad_y_frac = min(spec.margin_mm / MM_PER_INCH * float(fig.dpi), 0.04 * min(w_px, h_px)) / h_px

    # Step 0: Pull any overflowing figure-level legends cleanly inside safe margins first
    leg_reserved = _pull_figure_legends_inside(fig, pad_x_frac, pad_y_frac, report)

    movable_axes = [ax for ax in fig.axes if getattr(ax, "get_axes_locator", lambda: None)() is None]

    # Save original axes positions so we can roll back if tight_layout worsens things
    orig_positions = [ax.get_position().frozen() for ax in movable_axes]

    # Stage 1: try tight_layout if not constrained_layout and not already clean
    if not fig.get_constrained_layout() and len(movable_axes) >= 1:
        rect = [
            leg_reserved["left"],
            leg_reserved["bottom"],
            max(0.25, 1.0 - leg_reserved["right"]),
            max(0.25, 1.0 - leg_reserved["top"]),
        ]
        best_pos = orig_positions
        ov_base, overlaps_base = _compute_overflow(fig, spec.margin_mm)
        best_score = (len(overlaps_base), ov_base["left"] + ov_base["right"] + ov_base["bottom"] + ov_base["top"])
        pad_trials = [(0.6, 1.0, 0.8)]
        if len(movable_axes) >= 2 and (len(overlaps_base) > 0 or _has_crowded_titles()):
            pad_trials.append((0.6, 1.6, 1.2))
        for pad_v, w_pad_v, h_pad_v in pad_trials:
            try:
                for ax, pos in zip(movable_axes, orig_positions):
                    ax.set_position(pos)
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    fig.tight_layout(pad=pad_v, w_pad=w_pad_v, h_pad=h_pad_v, rect=rect)
                ov_try, overlaps_try = _compute_overflow(fig, spec.margin_mm)
                score_try = (len(overlaps_try), ov_try["left"] + ov_try["right"] + ov_try["bottom"] + ov_try["top"])
                if score_try < best_score:
                    best_score = score_try
                    best_pos = [ax.get_position().frozen() for ax in movable_axes]
                    report.layout_reflow_applied = True
            except Exception:
                continue
        for ax, pos in zip(movable_axes, best_pos):
            ax.set_position(pos)

    # Outer 3-cycle loop: resolve text overlaps / crowded titles + affine-inset any edge overflow
    for _cycle in range(3):
        ov_cur, overlaps_cur = _compute_overflow(fig, spec.margin_mm)
        if len(overlaps_cur) > 0 or _has_crowded_titles():
            _resolve_text_overlaps(fig, spec, report)

        ov_cur, overlaps_cur = _compute_overflow(fig, spec.margin_mm)
        if (ov_cur["left"] + ov_cur["right"] + ov_cur["bottom"] + ov_cur["top"]) > 0.5 and movable_axes:
            try:
                fig.set_layout_engine(None)
            except Exception:
                pass

            for it in range(1, 9):
                _pull_figure_legends_inside(fig, pad_x_frac, pad_y_frac, report)
                ov_cur, overlaps_cur = _compute_overflow(fig, spec.margin_mm)
                rem = ov_cur["left"] + ov_cur["right"] + ov_cur["bottom"] + ov_cur["top"]
                if rem <= 0.5:
                    break

                report.layout_reflow_applied = True
                report.layout_reflow_iterations += 1

                # Clamp figure-level texts (suptitle, supxlabel, supylabel, fig.text) inside safe band
                renderer = fig.canvas.get_renderer()
                for ft in _all_figure_texts(fig):
                    if not ft.get_visible() or not ft.get_text().strip():
                        continue
                    try:
                        bb = ft.get_window_extent(renderer)
                        x, y = ft.get_position()
                        if bb.y1 > h_px - pad_y_frac * h_px:
                            dy = (bb.y1 - (h_px - pad_y_frac * h_px)) / h_px
                            ft.set_y(max(pad_y_frac, y - dy))
                        if bb.y0 < pad_y_frac * h_px:
                            dy = (pad_y_frac * h_px - bb.y0) / h_px
                            ft.set_y(min(1.0 - pad_y_frac, y + dy))
                        if bb.x0 < pad_x_frac * w_px:
                            dx = (pad_x_frac * w_px - bb.x0) / w_px
                            ft.set_x(min(1.0 - pad_x_frac, x + dx))
                        if bb.x1 > w_px - pad_x_frac * w_px:
                            dx = (bb.x1 - (w_px - pad_x_frac * w_px)) / w_px
                            ft.set_x(max(pad_x_frac, x - dx))
                    except Exception:
                        pass

                # Re-measure after figure-text adjustment
                ov_cur, overlaps_cur = _compute_overflow(fig, spec.margin_mm)
                if (ov_cur["left"] + ov_cur["right"] + ov_cur["bottom"] + ov_cur["top"]) <= 0.5:
                    break

                # Compute union bounding box of movable axes in figure coordinates
                ax_boxes = [ax.get_position().frozen() for ax in movable_axes]
                ax_x0 = min(b.x0 for b in ax_boxes)
                ax_x1 = max(b.x1 for b in ax_boxes)
                ax_y0 = min(b.y0 for b in ax_boxes)
                ax_y1 = max(b.y1 for b in ax_boxes)
                ax_w = max(1e-4, ax_x1 - ax_x0)
                ax_h = max(1e-4, ax_y1 - ax_y0)

                dl = (ov_cur["left"] / w_px) * 1.05
                dr = (ov_cur["right"] / w_px) * 1.05
                db = (ov_cur["bottom"] / h_px) * 1.05
                dt = (ov_cur["top"] / h_px) * 1.05

                new_x0 = ax_x0 + dl
                new_x1 = ax_x1 - dr
                new_y0 = ax_y0 + db
                new_y1 = ax_y1 - dt

                # Safety floor: keep axes group at least 25% of canvas width/height
                if new_x1 - new_x0 < 0.25:
                    mid_x = 0.5 * (new_x0 + new_x1)
                    new_x0 = max(pad_x_frac, mid_x - 0.125)
                    new_x1 = min(1.0 - pad_x_frac, new_x0 + 0.25)
                if new_y1 - new_y0 < 0.25:
                    mid_y = 0.5 * (new_y0 + new_y1)
                    new_y0 = max(pad_y_frac, mid_y - 0.125)
                    new_y1 = min(1.0 - pad_y_frac, new_y0 + 0.25)

                sx = (new_x1 - new_x0) / ax_w
                sy = (new_y1 - new_y0) / ax_h

                for ax, b in zip(movable_axes, ax_boxes):
                    nx0 = new_x0 + (b.x0 - ax_x0) * sx
                    ny0 = new_y0 + (b.y0 - ax_y0) * sy
                    nw = max(0.02, b.width * sx)
                    nh = max(0.02, b.height * sy)
                    ax.set_position([nx0, ny0, nw, nh])

        ov_check, overlaps_check = _compute_overflow(fig, spec.margin_mm)
        if (ov_check["left"] + ov_check["right"] + ov_check["bottom"] + ov_check["top"]) <= 0.5 and len(overlaps_check) == 0 and not _has_crowded_titles():
            break

    ov_final, overlaps_final = _compute_overflow(fig, spec.margin_mm)
    report.overflow_after_px = ov_final
    report.overlapping_text_pairs = overlaps_final


def prepare_figure(fig: Figure, spec: ExportSpec, allow_reflow: bool = True) -> PrepReport:
    """Run all non-destructive technical preparations on fig in-place."""
    if not isinstance(getattr(fig, "canvas", None), FigureCanvasAgg):
        FigureCanvasAgg(fig)
    enforce_export_rcparams(spec)

    orig_w_in, orig_h_in = fig.get_size_inches()
    target_w_mm, target_h_mm = _compute_target_size_mm(fig, spec)
    target_w_in = mm_to_inches(target_w_mm)
    target_h_in = mm_to_inches(target_h_mm)

    # For TIFF, snap size to exact integer pixels at target DPI so pixel_dim / dpi == exact mm
    if spec.format == "TIFF":
        dpi = spec.effective_render_dpi
        px_w = max(1, int(round(target_w_in * dpi)))
        px_h = max(1, int(round(target_h_in * dpi)))
        target_w_in = px_w / dpi
        target_h_in = px_h / dpi
        target_w_mm = target_w_in * MM_PER_INCH
        target_h_mm = target_h_in * MM_PER_INCH

    fig.set_size_inches(target_w_in, target_h_in, forward=True)
    fig.set_dpi(spec.effective_render_dpi if spec.format == "TIFF" else max(150.0, min(300.0, spec.effective_render_dpi)))

    report = PrepReport(
        original_size_in=(round(float(orig_w_in), 4), round(float(orig_h_in), 4)),
        target_size_in=(round(target_w_in, 6), round(target_h_in, 6)),
        target_size_mm=(round(target_w_mm, 4), round(target_h_mm, 4)),
    )

    # Snapshot original embedded image metadata BEFORE alpha flattening converts 2D heatmaps to 3D RGB
    img_source_snapshot = _snapshot_embedded_image_sources(fig)

    # Proportionally scale fonts down gently when shrinking wide draft figures (e.g. 6-7.5 in)
    # to narrow journal single-column width (e.g. 80-90 mm), keeping >= floor_pt for crisp legibility
    if allow_reflow and orig_w_in > 0 and target_w_in < orig_w_in * 0.85:
        ratio_w = target_w_in / orig_w_in
        exp_p = 0.52 if ratio_w < 0.60 else 0.45
        scale_f = max(0.58, min(1.0, ratio_w ** exp_p))
        floor_fs = max(6.0, float(spec.min_font_size_pt)) if spec.min_font_size_pt is not None else 6.0
        fig.canvas.draw()
        scaled_cnt = 0
        for t in fig.findobj(Text):
            if t.get_visible() and t.get_text():
                old_sz = float(t.get_fontsize())
                new_sz = round(max(floor_fs, old_sz * scale_f), 2)
                if new_sz < old_sz - 0.15:
                    t.set_fontsize(new_sz)
                    scaled_cnt += 1
        if scaled_cnt > 0:
            report.notes.append(
                f"Proportionally scaled {scaled_cnt} text artist(s) by {scale_f:.2f}x (floor {floor_fs:.1f} pt) "
                f"for {orig_w_in * MM_PER_INCH:.1f}mm -> {target_w_mm:.1f}mm canvas reduction."
            )

    _apply_fonts_and_glyph_audit(fig, spec, report)
    _enforce_line_widths(fig, spec, report)
    _flatten_transparency_and_background(fig, spec, report)

    # Enable PDF/EPS embedded bitmap resampling so heatmaps/images meet required dpi
    if spec.format in ("PDF", "EPS") and (spec.target_dpi or spec.min_dpi):
        for im in list(fig.findobj(AxesImage)) + list(fig.findobj(FigureImage)):
            if not im.get_visible():
                continue
            try:
                if hasattr(im, "get_interpolation") and im.get_interpolation() == "none":
                    im.set_interpolation("nearest")
                if hasattr(im, "set_resample"):
                    im.set_resample(True)
            except Exception:
                pass

    _reflow_fixed_canvas(fig, spec, report, allow_reflow=allow_reflow)

    # Post-reflow pass: clamp any newly generated ticks/rebuilt legends' stroke widths, transparency & font sizes
    _enforce_line_widths(fig, spec, report)
    if spec.should_flatten_transparency and spec.format in ("PDF", "EPS"):
        _flatten_transparency_and_background(fig, spec, report)
    min_fs = spec.min_font_size_pt
    max_fs = spec.max_font_size_pt
    if min_fs is not None or max_fs is not None:
        for t in fig.findobj(Text):
            if t.get_visible() and t.get_text():
                sz = float(t.get_fontsize())
                new_sz = sz
                if min_fs is not None and new_sz < min_fs:
                    new_sz = min_fs
                if max_fs is not None and new_sz > max_fs:
                    new_sz = max_fs
                if abs(new_sz - sz) > 1e-6:
                    t.set_fontsize(new_sz)
                    report.font_size_adjustments += 1
    enforce_export_rcparams(spec)

    min_m, max_m = _measure_visible_font_sizes(fig)
    if min_m is not None:
        report.min_font_size_pt_measured = min_m
    if max_m is not None:
        report.max_font_size_pt_measured = max_m
    _audit_embedded_images(fig, report, source_snapshot=img_source_snapshot)
    return report
