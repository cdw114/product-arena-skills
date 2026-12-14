#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
artwork_prep.py — Safe plotting-script loader, font/glyph auditor, stroke-width
enforcer, transparency flattener, embedded-bitmap resolution auditor, and
fixed-canvas layout reflow solver.
"""
from __future__ import annotations

import importlib.util
import math
import os
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
import matplotlib

matplotlib.use("Agg", force=True)
import matplotlib.colors as mcolors
import matplotlib.font_manager as fm
import matplotlib.ft2font as ft2font
import matplotlib.pyplot as plt
from matplotlib.collections import Collection
from matplotlib.figure import Figure
from matplotlib.image import AxesImage, FigureImage
from matplotlib.lines import Line2D
from matplotlib.patches import FancyArrowPatch, Patch
from matplotlib.spines import Spine
from matplotlib.text import Annotation, Text

from spec_parser import ExportSpec, MM_PER_INCH, mm_to_inches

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
    "SimHei",
    "Microsoft YaHei",
    "PingFang SC",
    "AR PL UMing CN",
]


@dataclass
class PrepReport:
    original_size_in: Tuple[float, float]
    target_size_in: Tuple[float, float]
    target_size_mm: Tuple[float, float]
    resolved_fonts: List[str] = field(default_factory=list)
    requested_fonts: List[str] = field(default_factory=list)
    exact_font_matched: Optional[bool] = None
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


def configure_pre_rcparams(spec: ExportSpec) -> None:
    """Apply safe technical matplotlib rcParams before calling make_figure()."""
    plt.rcdefaults()
    matplotlib.rcParams["backend"] = "Agg"
    # TrueType (Type 42) fonts by default for editable vector text in PDF/EPS
    fonttype = 42
    if spec.allow_type3_fonts is True and spec.editable_text is False:
        fonttype = 3
    matplotlib.rcParams["pdf.fonttype"] = fonttype
    matplotlib.rcParams["ps.fonttype"] = fonttype
    matplotlib.rcParams["svg.fonttype"] = "path" if spec.outline_fonts else "none"
    matplotlib.rcParams["pdf.compression"] = 6
    matplotlib.rcParams["savefig.transparent"] = bool(spec.allow_transparency is True and not spec.should_flatten_transparency)
    matplotlib.rcParams["axes.unicode_minus"] = True

    if spec.font_family_specified and spec.font_families:
        chain, _ = _resolve_font_chain(spec.font_families, include_cjk=False)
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


def _flatten_rgba_array(arr: np.ndarray, bg_rgb: Tuple[float, float, float], artist_alpha: Optional[float]) -> Tuple[np.ndarray, int]:
    if arr is None or len(arr) == 0:
        return arr, 0
    out = np.array(arr, dtype=float, copy=True)
    if out.ndim == 1:
        out = out.reshape(1, -1)
    changed = 0
    for i in range(out.shape[0]):
        eff_a = float(out[i, 3])
        if artist_alpha is not None:
            eff_a *= float(artist_alpha)
        if 1e-6 < eff_a < 0.999:
            changed += 1
            out[i, 0] = eff_a * out[i, 0] + (1.0 - eff_a) * bg_rgb[0]
            out[i, 1] = eff_a * out[i, 1] + (1.0 - eff_a) * bg_rgb[1]
            out[i, 2] = eff_a * out[i, 2] + (1.0 - eff_a) * bg_rgb[2]
            out[i, 3] = 1.0
        elif eff_a >= 0.999:
            out[i, 3] = 1.0
    return out, changed


def _apply_fonts_and_glyph_audit(fig: Figure, spec: ExportSpec, report: PrepReport) -> None:
    # Initial draw so tick labels are generated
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
        # Also clamp tick label sizes via tick_params so newly drawn ticks obey
        for ax in fig.axes:
            for axis_name, axis in (("x", ax.xaxis), ("y", ax.yaxis)):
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

    # Re-draw and measure final font sizes & glyph coverage across all visible texts
    fig.canvas.draw()
    sizes: List[float] = []
    missing_glyphs: List[Dict[str, Any]] = []
    seen_missing: Set[Tuple[str, str]] = set()

    # Collect out-of-range unrendered tick labels so matplotlib's off-axis tick
    # objects (e.g., tick at -5 on [0, 23] imshow) are NOT treated as visible text.
    out_of_range_tick_labels: Set[int] = set()
    for ax in fig.axes:
        if not ax.get_visible():
            continue
        xlo, xhi = sorted(ax.get_xlim())
        ylo, yhi = sorted(ax.get_ylim())
        eps_x = max(1e-9, abs(xhi - xlo) * 1e-6)
        eps_y = max(1e-9, abs(yhi - ylo) * 1e-6)
        for tick in list(ax.xaxis.get_major_ticks()) + list(ax.xaxis.get_minor_ticks()):
            loc = float(tick.get_loc())
            if (not tick.get_visible()) or loc < xlo - eps_x or loc > xhi + eps_x:
                out_of_range_tick_labels.add(id(tick.label1))
                out_of_range_tick_labels.add(id(tick.label2))
        for tick in list(ax.yaxis.get_major_ticks()) + list(ax.yaxis.get_minor_ticks()):
            loc = float(tick.get_loc())
            if (not tick.get_visible()) or loc < ylo - eps_y or loc > yhi + eps_y:
                out_of_range_tick_labels.add(id(tick.label1))
                out_of_range_tick_labels.add(id(tick.label2))

    for t in fig.findobj(Text):
        if not t.get_visible() or id(t) in out_of_range_tick_labels:
            continue
        txt = t.get_text()
        if not txt or not txt.strip():
            continue
        sizes.append(float(t.get_fontsize()))

        # Skip mathtext $...$ internal TeX commands when checking raw character cmaps
        if txt.count("$") >= 2:
            continue

        fp = t.get_fontproperties()
        fams = fp.get_family()
        if isinstance(fams, str):
            fams = [fams]
        # Build list of font paths in fallback chain
        cand_paths: List[str] = []
        try:
            cand_paths.append(fm.findfont(fp, fallback_to_default=True))
        except Exception:
            pass
        for fam in list(fams) + list(chain):
            try:
                p = fm.findfont(fm.FontProperties(family=fam, weight=fp.get_weight(), style=fp.get_style()), fallback_to_default=False)
                if p and p not in cand_paths:
                    cand_paths.append(p)
            except Exception:
                continue

        for ch in txt:
            if ch in ("\n", "\r", "\t", " "):
                continue
            if not any(_font_has_char(p, ch, cmap_cache) for p in cand_paths):
                # Try upgrading font to DejaVu Sans or CJK font automatically if available
                repaired = False
                for extra_fam in (["DejaVu Sans"] + _CJK_PREFERRED):
                    try:
                        ep = fm.findfont(fm.FontProperties(family=extra_fam), fallback_to_default=False)
                        if ep and _font_has_char(ep, ch, cmap_cache):
                            cur_fams = list(fams) if isinstance(fams, list) else [str(fams)]
                            if extra_fam not in cur_fams:
                                cur_fams.append(extra_fam)
                                t.set_fontfamily(cur_fams)
                                cand_paths.append(ep)
                            repaired = True
                            break
                    except Exception:
                        continue
                if not repaired:
                    key = (ch, txt[:40])
                    if key not in seen_missing:
                        seen_missing.add(key)
                        missing_glyphs.append({
                            "char": ch,
                            "codepoint": f"U+{ord(ch):04X}",
                            "text_sample": txt[:60],
                        })

    report.missing_glyphs = missing_glyphs
    if sizes:
        report.min_font_size_pt_measured = round(min(sizes), 3)
        report.max_font_size_pt_measured = round(max(sizes), 3)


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

    # 1. Spines
    for ax in fig.axes:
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
        for axis in (ax.xaxis, ax.yaxis):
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
    for patch in fig.findobj(Patch):
        if isinstance(patch, Spine) or not patch.get_visible():
            continue
        if patch is fig.patch or any(patch is ax.patch for ax in fig.axes):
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

    # 6. FancyArrowPatch / Annotation arrows
    for arr in fig.findobj(FancyArrowPatch):
        if not arr.get_visible():
            continue
        lw = float(arr.get_linewidth())
        if lw > 0:
            new_lw, chg = _clamp(lw)
            if chg:
                arr.set_linewidth(new_lw)
                report.line_width_adjustments += 1
            measured_lws.append(new_lw)

    if measured_lws:
        report.min_line_width_pt_artists = round(min(measured_lws), 4)
        report.max_line_width_pt_artists = round(max(measured_lws), 4)


def _flatten_transparency_and_background(fig: Figure, spec: ExportSpec, report: PrepReport) -> None:
    bg_rgb = mcolors.to_rgb(spec.background_color)
    should_flatten = spec.should_flatten_transparency

    # Always make figure/axes facecolors opaque when flattening
    if should_flatten:
        fig_fc = mcolors.to_rgba(fig.patch.get_facecolor())
        flat_fig_fc = _blend_rgba_over_rgb(fig_fc, bg_rgb) if fig_fc[3] > 1e-6 else (*bg_rgb, 1.0)
        fig.patch.set_facecolor(flat_fig_fc[:3])
        # Match edgecolor to facecolor with lw=0 so PDF backend emits /CA 1 instead of /CA 0
        fig.patch.set_edgecolor(flat_fig_fc[:3])
        fig.patch.set_linewidth(0.0)
        fig.patch.set_alpha(1.0)

        for ax in fig.axes:
            ax_fc = mcolors.to_rgba(ax.patch.get_facecolor())
            if ax_fc[3] <= 1e-6:
                flat_ax_fc = flat_fig_fc[:3]
            else:
                flat_ax_fc = _blend_rgba_over_rgb(ax_fc, flat_fig_fc[:3])[:3]
            ax.patch.set_facecolor(flat_ax_fc)
            ax.patch.set_edgecolor(flat_ax_fc)
            ax.patch.set_linewidth(0.0)
            ax.patch.set_alpha(1.0)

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
        col = mcolors.to_rgba(line.get_color())
        eff_a = col[3] * (float(a) if a is not None else 1.0)
        if 1e-6 < eff_a < 0.999:
            report.transparency_artists_found += 1
            if should_flatten:
                lbg = _local_bg(line)
                blended = _blend_rgba_over_rgb((col[0], col[1], col[2], eff_a), lbg)
                line.set_alpha(1.0)
                line.set_color(blended[:3])
                # Also flatten marker face/edge colors if set
                mfc = line.get_markerfacecolor()
                if mfc is not None and str(mfc).lower() != "none":
                    mfca = mcolors.to_rgba(mfc)
                    if mfca[3] > 1e-6:
                        line.set_markerfacecolor(_blend_rgba_over_rgb((mfca[0], mfca[1], mfca[2], mfca[3] * (float(a) if a is not None else 1.0)), lbg)[:3])
                mec = line.get_markeredgecolor()
                if mec is not None and str(mec).lower() != "none":
                    meca = mcolors.to_rgba(mec)
                    if meca[3] > 1e-6:
                        line.set_markeredgecolor(_blend_rgba_over_rgb((meca[0], meca[1], meca[2], meca[3] * (float(a) if a is not None else 1.0)), lbg)[:3])
                report.transparency_artists_flattened += 1

    for patch in fig.findobj(Patch):
        if isinstance(patch, Spine) or not patch.get_visible():
            continue
        if patch is fig.patch or any(patch is ax.patch for ax in fig.axes):
            continue
        a = patch.get_alpha()
        fc = mcolors.to_rgba(patch.get_facecolor())
        ec = mcolors.to_rgba(patch.get_edgecolor())
        eff_fa = fc[3] * (float(a) if a is not None else 1.0)
        eff_ea = ec[3] * (float(a) if a is not None else 1.0)
        has_trans = (1e-6 < eff_fa < 0.999) or (1e-6 < eff_ea < 0.999) or (a is not None and float(a) < 0.999)
        if has_trans:
            report.transparency_artists_found += 1
        if should_flatten:
            lbg = _local_bg(patch)
            patch.set_alpha(1.0)
            if eff_fa > 1e-6:
                new_fc = _blend_rgba_over_rgb((fc[0], fc[1], fc[2], eff_fa), lbg)[:3]
                patch.set_facecolor(new_fc)
            if eff_ea > 1e-6 and float(patch.get_linewidth()) > 0:
                new_ec = _blend_rgba_over_rgb((ec[0], ec[1], ec[2], eff_ea), lbg)[:3]
                patch.set_edgecolor(new_ec)
            elif eff_fa > 1e-6 and float(patch.get_linewidth()) == 0:
                # Avoid /CA 0 in PDF ExtGState for fill-only patches
                patch.set_edgecolor(patch.get_facecolor())
            if has_trans:
                report.transparency_artists_flattened += 1

    for coll in fig.findobj(Collection):
        if not coll.get_visible():
            continue
        a = coll.get_alpha()
        fcs = coll.get_facecolors()
        ecs = coll.get_edgecolors()
        has_trans = False
        if a is not None and float(a) < 0.999:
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
        if should_flatten:
            lbg = _local_bg(coll)
            if fcs is not None and len(fcs) > 0:
                new_fcs, _ = _flatten_rgba_array(np.asarray(fcs), lbg, float(a) if a is not None else None)
                coll.set_facecolors(new_fcs)
            if ecs is not None and len(ecs) > 0:
                new_ecs, _ = _flatten_rgba_array(np.asarray(ecs), lbg, float(a) if a is not None else None)
                coll.set_edgecolors(new_ecs)
            elif fcs is not None and len(fcs) > 0 and np.all(np.asarray(coll.get_linewidths()) == 0):
                coll.set_edgecolors(coll.get_facecolors())
            coll.set_alpha(1.0)
            if has_trans:
                report.transparency_artists_flattened += 1
                # Keep flattened translucent fills below data Line2D curves when at default zorder
                if coll.get_zorder() >= 2.0 and type(coll).__name__ == "PolyCollection":
                    coll.set_zorder(1.5)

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
            if should_flatten:
                lbg = _local_bg(im)
                rgba_img = im.to_rgba(im.get_array(), bytes=False, norm=True)
                eff_a = rgba_img[:, :, 3:4] * (float(a) if a is not None else 1.0)
                bg_arr = np.array(lbg, dtype=float).reshape(1, 1, 3)
                comp_rgb = np.clip(eff_a * rgba_img[:, :, :3] + (1.0 - eff_a) * bg_arr, 0.0, 1.0)
                im.set_data(comp_rgb)
                im.set_alpha(1.0)
                report.transparency_artists_flattened += 1

    # Flatten legend frames explicitly (matplotlib defaults framealpha=0.8!)
    for leg in list(fig.legends) + [ax.get_legend() for ax in fig.axes if ax.get_legend() is not None]:
        frame = leg.get_frame()
        if frame is not None and frame.get_visible():
            fa = frame.get_alpha()
            fc = mcolors.to_rgba(frame.get_facecolor())
            ec = mcolors.to_rgba(frame.get_edgecolor())
            if (fa is not None and float(fa) < 0.999) or (1e-6 < fc[3] < 0.999) or (1e-6 < ec[3] < 0.999):
                report.transparency_artists_found += 1
                if should_flatten:
                    lbg = _local_bg(leg)
                    eff_fa = fc[3] * (float(fa) if fa is not None else 1.0)
                    eff_ea = ec[3] * (float(fa) if fa is not None else 1.0)
                    frame.set_alpha(1.0)
                    frame.set_facecolor(_blend_rgba_over_rgb((fc[0], fc[1], fc[2], eff_fa), lbg)[:3])
                    if eff_ea > 1e-6:
                        frame.set_edgecolor(_blend_rgba_over_rgb((ec[0], ec[1], ec[2], eff_ea), lbg)[:3])
                    else:
                        frame.set_edgecolor(frame.get_facecolor())
                    report.transparency_artists_flattened += 1

    # Flatten text alpha & bbox alpha
    # Collect out-of-range unrendered tick labels so matplotlib's off-axis tick
    # objects (e.g., tick at -5 on [0, 23] imshow) are NOT treated as visible text.
    out_of_range_tick_labels: Set[int] = set()
    for ax in fig.axes:
        if not ax.get_visible():
            continue
        xlo, xhi = sorted(ax.get_xlim())
        ylo, yhi = sorted(ax.get_ylim())
        eps_x = max(1e-9, abs(xhi - xlo) * 1e-6)
        eps_y = max(1e-9, abs(yhi - ylo) * 1e-6)
        for tick in list(ax.xaxis.get_major_ticks()) + list(ax.xaxis.get_minor_ticks()):
            loc = float(tick.get_loc())
            if (not tick.get_visible()) or loc < xlo - eps_x or loc > xhi + eps_x:
                out_of_range_tick_labels.add(id(tick.label1))
                out_of_range_tick_labels.add(id(tick.label2))
        for tick in list(ax.yaxis.get_major_ticks()) + list(ax.yaxis.get_minor_ticks()):
            loc = float(tick.get_loc())
            if (not tick.get_visible()) or loc < ylo - eps_y or loc > yhi + eps_y:
                out_of_range_tick_labels.add(id(tick.label1))
                out_of_range_tick_labels.add(id(tick.label2))

    for t in fig.findobj(Text):
        if not t.get_visible() or id(t) in out_of_range_tick_labels:
            continue
        a = t.get_alpha()
        if a is not None and float(a) < 0.999:
            report.transparency_artists_found += 1
            if should_flatten:
                lbg = _local_bg(t)
                tc = mcolors.to_rgba(t.get_color())
                t.set_color(_blend_rgba_over_rgb((tc[0], tc[1], tc[2], tc[3] * float(a)), lbg)[:3])
                t.set_alpha(1.0)
                report.transparency_artists_flattened += 1
        bbox_patch = t.get_bbox_patch()
        if bbox_patch is not None and bbox_patch.get_visible():
            ba = bbox_patch.get_alpha()
            bfc = mcolors.to_rgba(bbox_patch.get_facecolor())
            if (ba is not None and float(ba) < 0.999) or (1e-6 < bfc[3] < 0.999):
                report.transparency_artists_found += 1
                if should_flatten:
                    lbg = _local_bg(t)
                    eff_ba = bfc[3] * (float(ba) if ba is not None else 1.0)
                    bbox_patch.set_alpha(1.0)
                    bbox_patch.set_facecolor(_blend_rgba_over_rgb((bfc[0], bfc[1], bfc[2], eff_ba), lbg)[:3])
                    report.transparency_artists_flattened += 1

    # Check if multiple translucent fills overlapped
    for i in range(len(translucent_poly_bboxes)):
        for j in range(i + 1, len(translucent_poly_bboxes)):
            if translucent_poly_bboxes[i].overlaps(translucent_poly_bboxes[j]):
                report.overlapping_translucent_fills = True
                break


def _audit_embedded_images(fig: Figure, report: PrepReport) -> None:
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
        src_h, src_w = int(np_arr.shape[0]), int(np_arr.shape[1])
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
        # Heuristic: 2D scalar matrices (e.g., correlation heatmaps with shape <= 64x64) vs embedded photos/micrographs
        is_small_matrix = (np_arr.ndim == 2 and max(src_w, src_h) <= 64)
        report.embedded_images.append({
            "index": idx,
            "source_pixel_width": src_w,
            "source_pixel_height": src_h,
            "rendered_width_mm": round(ren_w_in * MM_PER_INCH, 2),
            "rendered_height_mm": round(ren_h_in * MM_PER_INCH, 2),
            "native_effective_dpi_x": round(eff_dpi_x, 2),
            "native_effective_dpi_y": round(eff_dpi_y, 2),
            "min_native_effective_dpi": round(min(eff_dpi_x, eff_dpi_y), 2),
            "channels": 1 if np_arr.ndim == 2 else int(np_arr.shape[2]),
            "likely_data_matrix_heatmap": is_small_matrix,
        })


def _measure_content_bbox_px(fig: Figure) -> Tuple[float, float, float, float, List[Tuple[str, Any]]]:
    """Compute exact tight display-pixel bounding box of all visible artwork elements."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    w_px = float(fig.bbox.width)
    h_px = float(fig.bbox.height)

    min_x, min_y = w_px, h_px
    max_x, max_y = 0.0, 0.0
    text_boxes: List[Tuple[str, Any]] = []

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

    for leg in fig.legends:
        if leg.get_visible():
            try:
                _include_bbox(leg.get_window_extent(renderer))
            except Exception:
                pass

    # Collect out-of-range unrendered tick labels so matplotlib's off-axis tick
    # objects (e.g., tick at -5 on [0, 23] imshow) are NOT treated as visible text.
    out_of_range_tick_labels: Set[int] = set()
    for ax in fig.axes:
        if not ax.get_visible():
            continue
        xlo, xhi = sorted(ax.get_xlim())
        ylo, yhi = sorted(ax.get_ylim())
        eps_x = max(1e-9, abs(xhi - xlo) * 1e-6)
        eps_y = max(1e-9, abs(yhi - ylo) * 1e-6)
        for tick in list(ax.xaxis.get_major_ticks()) + list(ax.xaxis.get_minor_ticks()):
            loc = float(tick.get_loc())
            if (not tick.get_visible()) or loc < xlo - eps_x or loc > xhi + eps_x:
                out_of_range_tick_labels.add(id(tick.label1))
                out_of_range_tick_labels.add(id(tick.label2))
        for tick in list(ax.yaxis.get_major_ticks()) + list(ax.yaxis.get_minor_ticks()):
            loc = float(tick.get_loc())
            if (not tick.get_visible()) or loc < ylo - eps_y or loc > yhi + eps_y:
                out_of_range_tick_labels.add(id(tick.label1))
                out_of_range_tick_labels.add(id(tick.label2))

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
        # If text is clipped inside an axes, skip out-of-axes clipping check for it
        if t.get_clip_on() and t.axes is not None:
            ax_bb = t.axes.get_window_extent(renderer)
            if not bb.overlaps(ax_bb):
                continue
        _include_bbox(bb)
        text_boxes.append((txt.strip().replace("\n", " ")[:40], bb))

    if min_x > max_x or min_y > max_y:
        return 0.0, 0.0, w_px, h_px, text_boxes
    return min_x, min_y, max_x, max_y, text_boxes


def _compute_overflow(fig: Figure, margin_mm: float) -> Tuple[Dict[str, float], List[Dict[str, Any]]]:
    w_px = float(fig.bbox.width)
    h_px = float(fig.bbox.height)
    pad_px = min(margin_mm / MM_PER_INCH * float(fig.dpi), 0.04 * min(w_px, h_px))
    min_x, min_y, max_x, max_y, text_boxes = _measure_content_bbox_px(fig)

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
    # Check meaningful text-to-text overlaps (IoU / min-area overlap > 25%)
    for i in range(len(text_boxes)):
        t1, b1 = text_boxes[i]
        a1 = b1.width * b1.height
        if a1 <= 0:
            continue
        for j in range(i + 1, len(text_boxes)):
            t2, b2 = text_boxes[j]
            if not b1.overlaps(b2):
                continue
            ix0 = max(b1.x0, b2.x0)
            iy0 = max(b1.y0, b2.y0)
            ix1 = min(b1.x1, b2.x1)
            iy1 = min(b1.y1, b2.y1)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            inter = (ix1 - ix0) * (iy1 - iy0)
            a2 = b2.width * b2.height
            ratio = inter / min(a1, a2) if min(a1, a2) > 0 else 0.0
            if ratio > 0.25:
                overlaps.append({
                    "text_a": t1,
                    "text_b": t2,
                    "overlap_ratio": float(round(float(ratio), 3)),
                })
    return ov, overlaps


def _reflow_fixed_canvas(fig: Figure, spec: ExportSpec, report: PrepReport, allow_reflow: bool = True) -> None:
    """Keep exact target physical size while iteratively refitting all artists inside margins."""
    ov0, overlaps0 = _compute_overflow(fig, spec.margin_mm)
    report.overflow_before_px = ov0
    total_ov0 = ov0["left"] + ov0["right"] + ov0["bottom"] + ov0["top"]

    if not allow_reflow or (total_ov0 <= 0.5 and len(overlaps0) == 0):
        report.overflow_after_px = ov0
        report.overlapping_text_pairs = overlaps0
        return

    # Save original axes positions so we can roll back if tight_layout worsens things
    orig_positions = [ax.get_position().frozen() for ax in fig.axes]

    # Stage 1: try tight_layout if not constrained_layout and not already clean
    if not fig.get_constrained_layout() and len(fig.axes) >= 1:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                fig.tight_layout(pad=0.6)
            ov1, overlaps1 = _compute_overflow(fig, spec.margin_mm)
            total_ov1 = ov1["left"] + ov1["right"] + ov1["bottom"] + ov1["top"]
            if total_ov1 < total_ov0 or len(overlaps1) < len(overlaps0):
                report.layout_reflow_applied = True
            else:
                for ax, pos in zip(fig.axes, orig_positions):
                    ax.set_position(pos)
        except Exception:
            for ax, pos in zip(fig.axes, orig_positions):
                ax.set_position(pos)

    # Disable layout engine before explicit affine positioning so matplotlib respects set_position()
    ov_cur, overlaps_cur = _compute_overflow(fig, spec.margin_mm)
    if (ov_cur["left"] + ov_cur["right"] + ov_cur["bottom"] + ov_cur["top"]) > 0.5 and fig.axes:
        try:
            fig.set_layout_engine(None)
        except Exception:
            pass

        w_px = float(fig.bbox.width)
        h_px = float(fig.bbox.height)
        pad_x_frac = min(spec.margin_mm / MM_PER_INCH * float(fig.dpi), 0.04 * min(w_px, h_px)) / w_px
        pad_y_frac = min(spec.margin_mm / MM_PER_INCH * float(fig.dpi), 0.04 * min(w_px, h_px)) / h_px

        for it in range(1, 9):
            ov_cur, overlaps_cur = _compute_overflow(fig, spec.margin_mm)
            rem = ov_cur["left"] + ov_cur["right"] + ov_cur["bottom"] + ov_cur["top"]
            if rem <= 0.5:
                break

            report.layout_reflow_applied = True
            report.layout_reflow_iterations = it

            # Clamp figure-level texts (suptitle, supxlabel, supylabel, fig.text) inside safe band
            renderer = fig.canvas.get_renderer()
            for ft in fig.texts:
                if not ft.get_visible() or not ft.get_text().strip():
                    continue
                try:
                    bb = ft.get_window_extent(renderer)
                    x, y = ft.get_position()
                    if bb.y1 > h_px - pad_y_frac * h_px:
                        dy = (bb.y1 - (h_px - pad_y_frac * h_px)) / h_px
                        ft.set_y(max(0.5, y - dy))
                    if bb.y0 < pad_y_frac * h_px:
                        dy = (pad_y_frac * h_px - bb.y0) / h_px
                        ft.set_y(min(0.5, y + dy))
                    if bb.x0 < pad_x_frac * w_px:
                        dx = (pad_x_frac * w_px - bb.x0) / w_px
                        ft.set_x(min(0.5, x + dx))
                    if bb.x1 > w_px - pad_x_frac * w_px:
                        dx = (bb.x1 - (w_px - pad_x_frac * w_px)) / w_px
                        ft.set_x(max(0.5, x - dx))
                except Exception:
                    pass

            # Re-measure after figure-text adjustment
            ov_cur, overlaps_cur = _compute_overflow(fig, spec.margin_mm)
            if (ov_cur["left"] + ov_cur["right"] + ov_cur["bottom"] + ov_cur["top"]) <= 0.5:
                break

            # Compute union bounding box of all axes in figure coordinates
            ax_boxes = [ax.get_position().frozen() for ax in fig.axes]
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

            for ax, b in zip(fig.axes, ax_boxes):
                nx0 = new_x0 + (b.x0 - ax_x0) * sx
                ny0 = new_y0 + (b.y0 - ax_y0) * sy
                nw = max(0.02, b.width * sx)
                nh = max(0.02, b.height * sy)
                ax.set_position([nx0, ny0, nw, nh])

    ov_final, overlaps_final = _compute_overflow(fig, spec.margin_mm)
    report.overflow_after_px = ov_final
    report.overlapping_text_pairs = overlaps_final


def prepare_figure(fig: Figure, spec: ExportSpec, allow_reflow: bool = True) -> PrepReport:
    """Run all non-destructive technical preparations on fig in-place."""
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

    _apply_fonts_and_glyph_audit(fig, spec, report)
    _enforce_line_widths(fig, spec, report)
    _flatten_transparency_and_background(fig, spec, report)
    _reflow_fixed_canvas(fig, spec, report, allow_reflow=allow_reflow)
    _audit_embedded_images(fig, report)
    return report
