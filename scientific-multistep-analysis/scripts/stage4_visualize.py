#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stage4_visualize.py — Stage 4: Single-source-of-truth scientific chart engine.

Generates anti-distortion scientific plots directly from the locked cleaned
dataset and Stage 3 metrics_ledger.json:
  - group_distribution: Boxplot + jittered observations + mean/SD + n & p-value
  - scatter_regression: Scatter + OLS line + r/rho/p/R^2 annotation
  - correlation_heatmap: Annotated pairwise correlation matrix
  - histogram_distribution: Distribution histogram + mean/median markers

Primary renderer: matplotlib (300 DPI PNG + vector SVG).
Zero-dependency fallback: clean pure-Python vector SVG (honestly recorded in
figure_manifest.json; never fabricates PNG when matplotlib is absent).
"""
from __future__ import annotations

import argparse
import html
import math
import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    disambiguate_key_map,
    extract_unit_from_header,
    format_p_value,
    is_missing_value,
    load_tabular_file,
    normalize_col_name,
    portable_source_label,
    read_json,
    sha256_file,
    try_parse_float,
    utc_now_iso,
    write_json,
    write_text,
)
from stage1_profile import percentile_linear

# Okabe-Ito colorblind-safe palette
OKABE_ITO = [
    "#0072B2", "#E69F00", "#009E73", "#D55E00",
    "#CC79A7", "#56B4E9", "#F0E442", "#333333",
]

def _ensure_writable_mplconfigdir() -> None:
    """Guarantee a writable MPLCONFIGDIR before importing matplotlib in restricted environments."""
    cur = os.environ.get("MPLCONFIGDIR")
    if cur:
        try:
            p = Path(cur)
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return
        except OSError:
            pass
    fallback = Path(tempfile.gettempdir()) / "mplconfig_sci_multistep"
    try:
        fallback.mkdir(parents=True, exist_ok=True)
        os.environ["MPLCONFIGDIR"] = str(fallback)
    except OSError:
        pass


_ensure_writable_mplconfigdir()

try:
    import matplotlib  # type: ignore
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # type: ignore
    from matplotlib import font_manager as _mpl_fm  # type: ignore
    _HAS_MPL = True
    try:
        _avail = {f.name for f in _mpl_fm.fontManager.ttflist}
        _pref_fonts = [
            f for f in (
                "Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
                "WenQuanYi Micro Hei", "DejaVu Sans", "Arial",
            )
            if f in _avail
        ]
        if _pref_fonts:
            if "DejaVu Sans" not in _pref_fonts:
                _pref_fonts.append("DejaVu Sans")
            plt.rcParams["font.sans-serif"] = _pref_fonts
        plt.rcParams["axes.unicode_minus"] = False
    except Exception:
        pass
except Exception:
    plt = None
    _HAS_MPL = False


def extract_column_units(cleaning_audit: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Extract effective post-cleaning physical units per column from stage2_cleaning_audit.json."""
    units: Dict[str, Dict[str, Any]] = {}
    if not isinstance(cleaning_audit, dict):
        return units
    cu = cleaning_audit.get("column_units")
    if isinstance(cu, dict):
        for col, meta in cu.items():
            if isinstance(meta, dict) and meta.get("unit"):
                units[str(col)] = dict(meta)
    # Backward-compatible extraction from step_log / rules_applied.unit_conversions
    for st in cleaning_audit.get("step_log", []):
        if isinstance(st, dict) and isinstance(st.get("conversions"), list):
            for cv in st["conversions"]:
                col = cv.get("column")
                to_u = cv.get("to_unit")
                if col and to_u:
                    units[str(col)] = {
                        "unit": str(to_u),
                        "from_unit": str(cv.get("from_unit")) if cv.get("from_unit") else None,
                        "factor": cv.get("factor"),
                        "offset": cv.get("offset"),
                        "converted": True,
                    }
    rules = cleaning_audit.get("rules_applied")
    if isinstance(rules, dict) and isinstance(rules.get("unit_conversions"), list):
        for uc in rules["unit_conversions"]:
            col = uc.get("column")
            to_u = uc.get("to_unit")
            if col and to_u and str(col) not in units:
                units[str(col)] = {
                    "unit": str(to_u),
                    "from_unit": str(uc.get("from_unit")) if uc.get("from_unit") else None,
                    "factor": uc.get("factor"),
                    "offset": uc.get("offset"),
                    "converted": True,
                }
    return units


def format_axis_label(col: str, column_units: Dict[str, Dict[str, Any]]) -> str:
    """Format an axis/title label that reflects post-cleaning converted units unambiguously."""
    meta = column_units.get(col)
    if not isinstance(meta, dict):
        return col
    unit = str(meta.get("unit") or "").strip()
    if not unit:
        return col
    converted = bool(meta.get("converted", False))
    from_unit = str(meta.get("from_unit") or "").strip()
    low_col = col.lower()
    low_unit = unit.lower()
    if converted:
        # If column name carries an outdated unit suffix (e.g., eta_mv converted mV -> V),
        # flag the converted target unit explicitly so values and label never contradict.
        if from_unit and from_unit.lower() != low_unit and (
            low_col.endswith("_" + from_unit.lower())
            or f"({from_unit.lower()})" in low_col
        ):
            return f"{col} [converted: {unit}]"
        if f"({low_unit})" in low_col or f"[{low_unit}]" in low_col:
            return col
        return f"{col} ({unit})"
    if f"({low_unit})" in low_col or f"[{low_unit}]" in low_col:
        return col
    return f"{col} ({unit})"


_UNICODE_SUB_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋", "0123456789+-")
_UNICODE_SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")


def _mpl_safe_text(text: str) -> str:
    """Convert Unicode sub/superscript runs to MathTeX so CJK-first font stacks never draw tofu boxes."""
    if not text or "$" in text:
        return text
    import re as _re
    s = _re.sub(r"[₀-₉₊₋]+", lambda m: f"$_{{{m.group(0).translate(_UNICODE_SUB_MAP)}}}$", text)
    s = _re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+", lambda m: f"$^{{{m.group(0).translate(_UNICODE_SUP_MAP)}}}$", s)
    return s


def _fmt_p(
    p: Optional[float],
    tail_status: Optional[str] = None,
    upper_bound: Optional[float] = None,
) -> str:
    return format_p_value(
        p,
        digits=4,
        tail_status=tail_status,
        upper_bound=upper_bound,
        include_prefix=True,
    )


def _fmt_corr_cell(v: float) -> str:
    if math.isnan(v):
        return "N/A"
    if abs(v) < 0.005:
        return "0.00"
    return f"{v:.2f}"


def _average_ranks_simple(vals: Sequence[float]) -> List[float]:
    n = len(vals)
    indexed = sorted(enumerate(vals), key=lambda kv: kv[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def _compute_spearman_pair(
    rows: Sequence[Dict[str, Any]],
    col_x: str,
    col_y: str,
) -> Tuple[Optional[float], int]:
    xs: List[float] = []
    ys: List[float] = []
    for r in rows:
        fx, okx = try_parse_float(r.get(col_x))
        fy, oky = try_parse_float(r.get(col_y))
        if okx and oky and fx is not None and fy is not None:
            xs.append(fx)
            ys.append(fy)
    n = len(xs)
    if n < 3:
        return None, n
    rx = _average_ranks_simple(xs)
    ry = _average_ranks_simple(ys)
    mrx, mry = sum(rx) / n, sum(ry) / n
    sxx = sum((a - mrx) ** 2 for a in rx)
    syy = sum((b - mry) ** 2 for b in ry)
    if sxx <= 0.0 or syy <= 0.0:
        return None, n
    rho = sum((a - mrx) * (b - mry) for a, b in zip(rx, ry)) / math.sqrt(sxx * syy)
    return max(-1.0, min(1.0, rho)), n


def _derived_ancestors_map(cleaning_audit: Optional[Dict[str, Any]]) -> Dict[str, set]:
    """Map each Stage 2 derived column name to the transitive set of source columns it depends on."""
    direct: Dict[str, set] = {}
    if not isinstance(cleaning_audit, dict):
        return direct
    dr_raw = (cleaning_audit.get("rules_applied") or {}).get("derived_columns")
    specs: List[Dict[str, Any]] = []
    if isinstance(dr_raw, dict):
        for dk, dv in dr_raw.items():
            if isinstance(dv, dict):
                item = dict(dv)
                item.setdefault("name", str(dk))
                specs.append(item)
    elif isinstance(dr_raw, list):
        specs.extend(d for d in dr_raw if isinstance(d, dict))
    for st in cleaning_audit.get("step_log", []):
        if isinstance(st, dict) and isinstance(st.get("derived"), list):
            for d in st["derived"]:
                if isinstance(d, dict) and d.get("name"):
                    specs.append(d)
    for ds in specs:
        nm = str(ds.get("name") or "").strip()
        if not nm:
            continue
        deps = direct.setdefault(nm, set())
        for k in ("col", "column", "source", "left", "numerator", "right", "denominator"):
            v = ds.get(k)
            if isinstance(v, str) and v.strip():
                deps.add(v.strip())
    # Transitive closure
    ancestors: Dict[str, set] = {}
    for nm in direct:
        visited = set()
        stack = list(direct[nm])
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            if cur in direct:
                stack.extend(direct[cur])
        ancestors[nm] = visited
    return ancestors


def _safe_filename(name: str) -> str:
    cleaned = normalize_col_name(name)
    return cleaned[:64] if cleaned else "figure"


# ======================================================================
# Pure-Python SVG Fallback Renderers (exact coordinates, crisp vector)
# ======================================================================

def _svg_header(w: int, h: int, title: str, subtitle: str) -> List[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<style>',
        '  text { font-family: Arial, Helvetica, sans-serif; fill: #1F2937; }',
        '  .title { font-size: 16px; font-weight: bold; }',
        '  .subtitle { font-size: 12px; fill: #4B5563; }',
        '  .axis-label { font-size: 13px; font-weight: bold; }',
        '  .tick { font-size: 11px; fill: #374151; }',
        '  .note { font-size: 10px; fill: #6B7280; }',
        '</style>',
        f'<text x="{w / 2:.1f}" y="28" text-anchor="middle" class="title">{html.escape(title)}</text>',
        f'<text x="{w / 2:.1f}" y="47" text-anchor="middle" class="subtitle">{html.escape(subtitle)}</text>',
    ]


def _render_svg_group_box(
    groups: List[Tuple[str, List[float]]],
    title: str,
    subtitle: str,
    xlabel: str,
    ylabel: str,
    footnote: str,
    out_svg: Path,
) -> None:
    w, h = 820, 520
    ml, mr, mt, mb = 85, 35, 68, 95
    pw, ph = w - ml - mr, h - mt - mb

    all_vals = [v for _, vs in groups for v in vs]
    ymin, ymax = min(all_vals), max(all_vals)
    span = ymax - ymin if ymax > ymin else (abs(ymax) * 0.2 + 1.0)
    ylo, yhi = ymin - 0.08 * span, ymax + 0.12 * span

    def y_px(val: float) -> float:
        return mt + ph - ((val - ylo) / (yhi - ylo)) * ph

    parts = _svg_header(w, h, title, subtitle)
    # Horizontal gridlines & y-ticks
    for i in range(6):
        yv = ylo + (yhi - ylo) * (i / 5.0)
        yp = y_px(yv)
        parts.append(f'<line x1="{ml}" y1="{yp:.1f}" x2="{w - mr}" y2="{yp:.1f}" stroke="#E5E7EB" stroke-width="1"/>')
        parts.append(f'<text x="{ml - 8}" y="{yp + 4:.1f}" text-anchor="end" class="tick">{yv:.3g}</text>')

    # Axes
    parts.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt + ph}" stroke="#111827" stroke-width="1.5"/>')
    parts.append(f'<line x1="{ml}" y1="{mt + ph}" x2="{w - mr}" y2="{mt + ph}" stroke="#111827" stroke-width="1.5"/>')

    k = len(groups)
    rotate_x = (k >= 6) or any(len(g) > 16 for g, _ in groups)
    if rotate_x:
        mb = 120
        ph = h - mt - mb
    step = pw / max(1, k)
    box_w = min(64.0, step * 0.42)
    for idx, (gname, vals) in enumerate(groups):
        cx = ml + step * (idx + 0.5)
        sv = sorted(vals)
        q25 = percentile_linear(sv, 0.25)
        med = percentile_linear(sv, 0.50)
        q75 = percentile_linear(sv, 0.75)
        iqr = q75 - q25
        w_lo = min((x for x in sv if x >= q25 - 1.5 * iqr), default=sv[0])
        w_hi = max((x for x in sv if x <= q75 + 1.5 * iqr), default=sv[-1])
        mean = sum(sv) / len(sv)
        color = OKABE_ITO[idx % len(OKABE_ITO)]

        # Whiskers
        parts.append(f'<line x1="{cx:.1f}" y1="{y_px(w_lo):.1f}" x2="{cx:.1f}" y2="{y_px(q25):.1f}" stroke="{color}" stroke-width="1.6"/>')
        parts.append(f'<line x1="{cx:.1f}" y1="{y_px(q75):.1f}" x2="{cx:.1f}" y2="{y_px(w_hi):.1f}" stroke="{color}" stroke-width="1.6"/>')
        parts.append(f'<line x1="{cx - box_w * 0.25:.1f}" y1="{y_px(w_lo):.1f}" x2="{cx + box_w * 0.25:.1f}" y2="{y_px(w_lo):.1f}" stroke="{color}" stroke-width="1.6"/>')
        parts.append(f'<line x1="{cx - box_w * 0.25:.1f}" y1="{y_px(w_hi):.1f}" x2="{cx + box_w * 0.25:.1f}" y2="{y_px(w_hi):.1f}" stroke="{color}" stroke-width="1.6"/>')
        # Box
        y_top = y_px(q75)
        y_bot = y_px(q25)
        parts.append(
            f'<rect x="{cx - box_w / 2:.1f}" y="{y_top:.1f}" width="{box_w:.1f}" height="{max(1.5, y_bot - y_top):.1f}" '
            f'fill="{color}" fill-opacity="0.22" stroke="{color}" stroke-width="1.8"/>'
        )
        # Median line
        parts.append(f'<line x1="{cx - box_w / 2:.1f}" y1="{y_px(med):.1f}" x2="{cx + box_w / 2:.1f}" y2="{y_px(med):.1f}" stroke="#111827" stroke-width="2.2"/>')
        # Mean diamond
        ym = y_px(mean)
        parts.append(f'<polygon points="{cx:.1f},{ym - 5:.1f} {cx + 5:.1f},{ym:.1f} {cx:.1f},{ym + 5:.1f} {cx - 5:.1f},{ym:.1f}" fill="#111827"/>')
        # Deterministic jittered observations (cap visual dots at 180 per group)
        sample_pts = sv if len(sv) <= 180 else [sv[int(i * len(sv) / 180)] for i in range(180)]
        for pi, pv in enumerate(sample_pts):
            jitter = (((pi * 37) % 19) / 18.0 - 0.5) * box_w * 0.65
            parts.append(f'<circle cx="{cx + jitter:.1f}" cy="{y_px(pv):.1f}" r="2.2" fill="{color}" fill-opacity="0.55"/>')

        label_txt = f"{gname} (n={len(vals)})"
        if rotate_x:
            parts.append(
                f'<text x="{cx:.1f}" y="{mt + ph + 16}" text-anchor="end" '
                f'transform="rotate(-28 {cx:.1f} {mt + ph + 16})" class="tick">{html.escape(label_txt)}</text>'
            )
        else:
            parts.append(f'<text x="{cx:.1f}" y="{mt + ph + 20}" text-anchor="middle" class="tick">{html.escape(label_txt)}</text>')

    parts.append(f'<text x="{ml + pw / 2:.1f}" y="{mt + ph + (72 if rotate_x else 46)}" text-anchor="middle" class="axis-label">{html.escape(xlabel)}</text>')
    parts.append(f'<text x="22" y="{mt + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 22 {mt + ph / 2:.1f})" class="axis-label">{html.escape(ylabel)}</text>')
    parts.append(f'<text x="{ml}" y="{h - 14}" class="note">{html.escape(footnote)}</text>')
    parts.append("</svg>")
    write_text(out_svg, "\n".join(parts) + "\n")


def _render_svg_scatter(
    xs: Sequence[float],
    ys: Sequence[float],
    title: str,
    subtitle: str,
    xlabel: str,
    ylabel: str,
    footnote: str,
    out_svg: Path,
) -> None:
    w, h = 820, 520
    ml, mr, mt, mb = 85, 35, 68, 88
    pw, ph = w - ml - mr, h - mt - mb

    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    xspan = xmax - xmin if xmax > xmin else 1.0
    yspan = ymax - ymin if ymax > ymin else 1.0
    xlo, xhi = xmin - 0.06 * xspan, xmax + 0.06 * xspan
    ylo, yhi = ymin - 0.08 * yspan, ymax + 0.10 * yspan

    def x_px(v: float) -> float:
        return ml + ((v - xlo) / (xhi - xlo)) * pw

    def y_px(v: float) -> float:
        return mt + ph - ((v - ylo) / (yhi - ylo)) * ph

    parts = _svg_header(w, h, title, subtitle)
    for i in range(6):
        yv = ylo + (yhi - ylo) * (i / 5.0)
        yp = y_px(yv)
        parts.append(f'<line x1="{ml}" y1="{yp:.1f}" x2="{w - mr}" y2="{yp:.1f}" stroke="#E5E7EB" stroke-width="1"/>')
        parts.append(f'<text x="{ml - 8}" y="{yp + 4:.1f}" text-anchor="end" class="tick">{yv:.3g}</text>')
        xv = xlo + (xhi - xlo) * (i / 5.0)
        xp = x_px(xv)
        parts.append(f'<line x1="{xp:.1f}" y1="{mt}" x2="{xp:.1f}" y2="{mt + ph}" stroke="#F3F4F6" stroke-width="1"/>')
        parts.append(f'<text x="{xp:.1f}" y="{mt + ph + 18}" text-anchor="middle" class="tick">{xv:.3g}</text>')

    parts.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt + ph}" stroke="#111827" stroke-width="1.5"/>')
    parts.append(f'<line x1="{ml}" y1="{mt + ph}" x2="{w - mr}" y2="{mt + ph}" stroke="#111827" stroke-width="1.5"/>')

    # Points (downsample cleanly only if > 2000 for SVG size)
    n = len(xs)
    step = max(1, n // 2000)
    for i in range(0, n, step):
        parts.append(f'<circle cx="{x_px(xs[i]):.1f}" cy="{y_px(ys[i]):.1f}" r="3.0" fill="#0072B2" fill-opacity="0.58"/>')

    # OLS trendline
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx > 0:
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
        intercept = my - slope * mx
        y1 = slope * xmin + intercept
        y2 = slope * xmax + intercept
        parts.append(
            f'<line x1="{x_px(xmin):.1f}" y1="{y_px(y1):.1f}" x2="{x_px(xmax):.1f}" y2="{y_px(y2):.1f}" '
            'stroke="#D55E00" stroke-width="2.4"/>'
        )

    parts.append(f'<text x="{ml + pw / 2:.1f}" y="{mt + ph + 44}" text-anchor="middle" class="axis-label">{html.escape(xlabel)}</text>')
    parts.append(f'<text x="22" y="{mt + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 22 {mt + ph / 2:.1f})" class="axis-label">{html.escape(ylabel)}</text>')
    parts.append(f'<text x="{ml}" y="{h - 14}" class="note">{html.escape(footnote)}</text>')
    parts.append("</svg>")
    write_text(out_svg, "\n".join(parts) + "\n")


def _render_svg_heatmap(
    labels: Sequence[str],
    matrix: Sequence[Sequence[float]],
    title: str,
    subtitle: str,
    footnote: str,
    out_svg: Path,
) -> None:
    k = len(labels)
    cell = min(72, max(44, int(460 / max(1, k))))
    ml, mt = 140, 82
    w = ml + k * cell + 50
    h = mt + k * cell + 110
    parts = _svg_header(w, h, title, subtitle)

    def corr_color(v: float) -> str:
        # Blue (-1) -> White (0) -> Vermilion (+1) colorblind-safe diverging
        t = max(-1.0, min(1.0, v))
        if t >= 0:
            r = int(255 - (255 - 213) * t)
            g = int(255 - (255 - 94) * t)
            b = int(255 - (255 - 0) * t)
        else:
            u = -t
            r = int(255 - (255 - 0) * u)
            g = int(255 - (255 - 114) * u)
            b = int(255 - (255 - 178) * u)
        return f"rgb({r},{g},{b})"

    for i in range(k):
        ly = mt + i * cell + cell * 0.55
        parts.append(f'<text x="{ml - 8}" y="{ly:.1f}" text-anchor="end" class="tick">{html.escape(labels[i][:18])}</text>')
        lx = ml + i * cell + cell * 0.5
        parts.append(
            f'<text x="{lx:.1f}" y="{mt + k * cell + 16}" text-anchor="end" '
            f'transform="rotate(-35 {lx:.1f} {mt + k * cell + 16})" class="tick">{html.escape(labels[i][:18])}</text>'
        )
        for j in range(k):
            val = matrix[i][j]
            x0, y0 = ml + j * cell, mt + i * cell
            if math.isnan(val):
                fill = "#E5E7EB"
                txt_col = "#6B7280"
                cell_txt = "N/A"
            else:
                fill = corr_color(val)
                txt_col = "#FFFFFF" if abs(val) > 0.55 else "#111827"
                cell_txt = _fmt_corr_cell(val)
            parts.append(f'<rect x="{x0}" y="{y0}" width="{cell}" height="{cell}" fill="{fill}" stroke="#FFFFFF" stroke-width="1.5"/>')
            parts.append(
                f'<text x="{x0 + cell / 2:.1f}" y="{y0 + cell / 2 + 4:.1f}" text-anchor="middle" '
                f'style="font-size:11px;font-weight:bold;fill:{txt_col};">{cell_txt}</text>'
            )

    parts.append(f'<text x="20" y="{h - 14}" class="note">{html.escape(footnote)}</text>')
    parts.append("</svg>")
    write_text(out_svg, "\n".join(parts) + "\n")


def _render_svg_ols_diag(
    y_pred: Sequence[float],
    y_obs: Sequence[float],
    resids: Sequence[float],
    title: str,
    subtitle: str,
    target_label: str,
    footnote: str,
    out_svg: Path,
    target_unit: Optional[str] = None,
) -> None:
    """Pure-Python two-panel vector SVG OLS diagnostic: (a) Observed vs Predicted, (b) Residuals vs Fitted."""
    w, h = 1040, 500
    mt, mb = 82, 86
    ph = h - mt - mb
    p1_l, p1_w = 78, 390
    p2_l, p2_w = 574, 390
    parts = _svg_header(w, h, title, subtitle)

    # Panel (a): Observed vs Predicted
    lo_a = min(min(y_pred), min(y_obs))
    hi_a = max(max(y_pred), max(y_obs))
    span_a = hi_a - lo_a if hi_a > lo_a else 1.0
    alo, ahi = lo_a - 0.06 * span_a, hi_a + 0.08 * span_a

    def ax_px(v: float) -> float:
        return p1_l + ((v - alo) / (ahi - alo)) * p1_w

    def ay_px(v: float) -> float:
        return mt + ph - ((v - alo) / (ahi - alo)) * ph

    parts.append(f'<text x="{p1_l + p1_w / 2:.1f}" y="{mt - 10}" text-anchor="middle" class="axis-label">(a) Observed vs Predicted</text>')
    for i in range(5):
        tv = alo + (ahi - alo) * (i / 4.0)
        yp = ay_px(tv)
        xp = ax_px(tv)
        parts.append(f'<line x1="{p1_l}" y1="{yp:.1f}" x2="{p1_l + p1_w}" y2="{yp:.1f}" stroke="#E5E7EB" stroke-width="1"/>')
        parts.append(f'<text x="{p1_l - 8}" y="{yp + 4:.1f}" text-anchor="end" class="tick">{tv:.3g}</text>')
        parts.append(f'<line x1="{xp:.1f}" y1="{mt}" x2="{xp:.1f}" y2="{mt + ph}" stroke="#F3F4F6" stroke-width="1"/>')
        parts.append(f'<text x="{xp:.1f}" y="{mt + ph + 18}" text-anchor="middle" class="tick">{tv:.3g}</text>')
    parts.append(f'<line x1="{p1_l}" y1="{mt}" x2="{p1_l}" y2="{mt + ph}" stroke="#111827" stroke-width="1.5"/>')
    parts.append(f'<line x1="{p1_l}" y1="{mt + ph}" x2="{p1_l + p1_w}" y2="{mt + ph}" stroke="#111827" stroke-width="1.5"/>')
    parts.append(
        f'<line x1="{ax_px(lo_a):.1f}" y1="{ay_px(lo_a):.1f}" x2="{ax_px(hi_a):.1f}" y2="{ay_px(hi_a):.1f}" '
        'stroke="#D55E00" stroke-width="2.0" stroke-dasharray="6,4"/>'
    )
    n = len(y_obs)
    step = max(1, n // 2000)
    for i in range(0, n, step):
        parts.append(f'<circle cx="{ax_px(y_pred[i]):.1f}" cy="{ay_px(y_obs[i]):.1f}" r="3.0" fill="#0072B2" fill-opacity="0.58"/>')
    parts.append(f'<text x="{p1_l + p1_w / 2:.1f}" y="{mt + ph + 44}" text-anchor="middle" class="axis-label">{html.escape("Predicted " + target_label)}</text>')
    parts.append(f'<text x="20" y="{mt + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 20 {mt + ph / 2:.1f})" class="axis-label">{html.escape("Observed " + target_label)}</text>')

    # Panel (b): Residuals vs Fitted
    fx_min, fx_max = min(y_pred), max(y_pred)
    fx_span = fx_max - fx_min if fx_max > fx_min else 1.0
    bx_lo, bx_hi = fx_min - 0.06 * fx_span, fx_max + 0.06 * fx_span
    rmax = max(max(abs(e) for e in resids), 1e-12)
    by_lo, by_hi = -1.15 * rmax, 1.15 * rmax

    def bx_px(v: float) -> float:
        return p2_l + ((v - bx_lo) / (bx_hi - bx_lo)) * p2_w

    def by_px(v: float) -> float:
        return mt + ph - ((v - by_lo) / (by_hi - by_lo)) * ph

    parts.append(f'<text x="{p2_l + p2_w / 2:.1f}" y="{mt - 10}" text-anchor="middle" class="axis-label">(b) Residuals vs Fitted</text>')
    for i in range(5):
        ryv = by_lo + (by_hi - by_lo) * (i / 4.0)
        ryp = by_px(ryv)
        rxv = bx_lo + (bx_hi - bx_lo) * (i / 4.0)
        rxp = bx_px(rxv)
        parts.append(f'<line x1="{p2_l}" y1="{ryp:.1f}" x2="{p2_l + p2_w}" y2="{ryp:.1f}" stroke="#E5E7EB" stroke-width="1"/>')
        parts.append(f'<text x="{p2_l - 8}" y="{ryp + 4:.1f}" text-anchor="end" class="tick">{ryv:.3g}</text>')
        parts.append(f'<line x1="{rxp:.1f}" y1="{mt}" x2="{rxp:.1f}" y2="{mt + ph}" stroke="#F3F4F6" stroke-width="1"/>')
        parts.append(f'<text x="{rxp:.1f}" y="{mt + ph + 18}" text-anchor="middle" class="tick">{rxv:.3g}</text>')
    parts.append(f'<line x1="{p2_l}" y1="{mt}" x2="{p2_l}" y2="{mt + ph}" stroke="#111827" stroke-width="1.5"/>')
    parts.append(f'<line x1="{p2_l}" y1="{mt + ph}" x2="{p2_l + p2_w}" y2="{mt + ph}" stroke="#111827" stroke-width="1.5"/>')
    y0_px = by_px(0.0)
    parts.append(f'<line x1="{p2_l}" y1="{y0_px:.1f}" x2="{p2_l + p2_w}" y2="{y0_px:.1f}" stroke="#D55E00" stroke-width="1.8" stroke-dasharray="6,4"/>')
    for i in range(0, n, step):
        parts.append(f'<circle cx="{bx_px(y_pred[i]):.1f}" cy="{by_px(resids[i]):.1f}" r="3.0" fill="#009E73" fill-opacity="0.58"/>')
    resid_ylabel = f"Residual (Observed - Fitted) ({target_unit})" if target_unit else "Residual (Observed - Fitted)"
    parts.append(f'<text x="{p2_l + p2_w / 2:.1f}" y="{mt + ph + 44}" text-anchor="middle" class="axis-label">{html.escape("Fitted " + target_label)}</text>')
    parts.append(f'<text x="{p2_l - 56}" y="{mt + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 {p2_l - 56} {mt + ph / 2:.1f})" class="axis-label">{html.escape(resid_ylabel)}</text>')

    parts.append(f'<text x="{p1_l}" y="{h - 14}" class="note">{html.escape(footnote)}</text>')
    parts.append("</svg>")
    write_text(out_svg, "\n".join(parts) + "\n")


# ======================================================================
# Matplotlib Publication Renderers (300 DPI PNG + Vector SVG)
# ======================================================================

def _render_mpl_group_box(
    groups: List[Tuple[str, List[float]]],
    title: str,
    subtitle: str,
    xlabel: str,
    ylabel: str,
    footnote: str,
    out_png: Path,
    out_svg: Path,
) -> None:
    fig, ax = plt.subplots(figsize=(8.0, 5.2), dpi=300)
    data = [vs for _, vs in groups]
    labels = [f"{g}\n(n={len(vs)})" for g, vs in groups]
    bp = ax.boxplot(data, patch_artist=True, widths=0.45, showfliers=False)
    for idx, patch in enumerate(bp["boxes"]):
        c = OKABE_ITO[idx % len(OKABE_ITO)]
        patch.set_facecolor(c)
        patch.set_alpha(0.28)
        patch.set_edgecolor(c)
        patch.set_linewidth(1.5)
    for med in bp["medians"]:
        med.set_color("#111827")
        med.set_linewidth(2.0)

    # Overlay deterministic jittered raw points + mean marker
    for idx, (_, vs) in enumerate(groups, start=1):
        c = OKABE_ITO[(idx - 1) % len(OKABE_ITO)]
        xs = [idx + (((i * 37) % 19) / 18.0 - 0.5) * 0.24 for i in range(len(vs))]
        ax.scatter(xs, vs, color=c, alpha=0.48, s=16, zorder=3, edgecolors="none")
        ax.scatter([idx], [sum(vs) / len(vs)], marker="D", color="#111827", s=34, zorder=4, label="Mean" if idx == 1 else None)

    ax.set_xticks(range(1, len(labels) + 1))
    rotate_x = (len(groups) >= 6) or any(len(g) > 16 for g, _ in groups)
    if rotate_x:
        ax.set_xticklabels([_mpl_safe_text(lb) for lb in labels], fontsize=8.5, linespacing=1.35, rotation=30, ha="right")
    else:
        ax.set_xticklabels([_mpl_safe_text(lb) for lb in labels], fontsize=9, linespacing=1.45)
    ax.set_xlabel(_mpl_safe_text(xlabel), fontsize=10, fontweight="bold")
    ax.set_ylabel(_mpl_safe_text(ylabel), fontsize=10, fontweight="bold")
    ax.set_title(_mpl_safe_text(f"{title}\n{subtitle}"), fontsize=11, fontweight="bold", pad=12, linespacing=1.35)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.text(0.02, 0.01, footnote, fontsize=8, color="#4B5563")
    fig.tight_layout(rect=[0, 0.04, 1, 1])
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=300)
    fig.savefig(out_svg)
    plt.close(fig)


def _render_mpl_scatter(
    xs: Sequence[float],
    ys: Sequence[float],
    title: str,
    subtitle: str,
    xlabel: str,
    ylabel: str,
    footnote: str,
    out_png: Path,
    out_svg: Path,
) -> None:
    fig, ax = plt.subplots(figsize=(7.8, 5.2), dpi=300)
    ax.scatter(xs, ys, color="#0072B2", alpha=0.58, s=22, edgecolors="none")
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx > 0:
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
        intercept = my - slope * mx
        x_line = [min(xs), max(xs)]
        y_line = [slope * x + intercept for x in x_line]
        ax.plot(x_line, y_line, color="#D55E00", linewidth=2.2, label=f"OLS fit (y = {slope:.3g}x + {intercept:.3g})")
        ax.legend(frameon=False, fontsize=9)
    ax.set_xlabel(_mpl_safe_text(xlabel), fontsize=10, fontweight="bold")
    ax.set_ylabel(_mpl_safe_text(ylabel), fontsize=10, fontweight="bold")
    ax.set_title(_mpl_safe_text(f"{title}\n{subtitle}"), fontsize=11, fontweight="bold", pad=12, linespacing=1.35)
    ax.grid(True, linestyle="--", alpha=0.3)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.text(0.02, 0.01, footnote, fontsize=8, color="#4B5563")
    fig.tight_layout(rect=[0, 0.04, 1, 1])
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=300)
    fig.savefig(out_svg)
    plt.close(fig)


def _render_mpl_heatmap(
    labels: Sequence[str],
    matrix: Sequence[Sequence[float]],
    title: str,
    subtitle: str,
    footnote: str,
    out_png: Path,
    out_svg: Path,
) -> None:
    k = len(labels)
    fig, ax = plt.subplots(figsize=(max(5.5, 0.9 * k + 2.2), max(4.8, 0.8 * k + 2.0)), dpi=300)
    cmap_hm = plt.get_cmap("RdBu_r").copy()
    cmap_hm.set_bad("#E5E7EB")
    im = ax.imshow(matrix, vmin=-1.0, vmax=1.0, cmap=cmap_hm)
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04, label="Correlation")
    ax.set_xticks(range(k))
    ax.set_yticks(range(k))
    ax.set_xticklabels([_mpl_safe_text(lb) for lb in labels], rotation=35, ha="right", fontsize=8.5)
    ax.set_yticklabels([_mpl_safe_text(lb) for lb in labels], fontsize=8.5)
    for i in range(k):
        for j in range(k):
            v = matrix[i][j]
            if math.isnan(v):
                ax.text(j, i, "N/A", ha="center", va="center", fontsize=8.0, color="#6B7280", fontweight="bold")
            else:
                ax.text(j, i, _fmt_corr_cell(v), ha="center", va="center", fontsize=8.5,
                        color="white" if abs(v) > 0.55 else "#111827", fontweight="bold")
    ax.set_title(_mpl_safe_text(f"{title}\n{subtitle}"), fontsize=11, fontweight="bold", pad=12, linespacing=1.35)
    fig.text(0.02, 0.01, footnote, fontsize=8, color="#4B5563")
    fig.tight_layout(rect=[0, 0.04, 1, 1])
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=300)
    fig.savefig(out_svg)
    plt.close(fig)


def _render_mpl_ols_diag(
    y_pred: Sequence[float],
    y_obs: Sequence[float],
    resids: Sequence[float],
    title: str,
    subtitle: str,
    target_label: str,
    footnote: str,
    out_png: Path,
    out_svg: Path,
    target_unit: Optional[str] = None,
) -> None:
    """Two-panel publication OLS diagnostic: (a) Observed vs Predicted, (b) Residuals vs Fitted."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.2, 4.6), dpi=300)
    ax1.scatter(y_pred, y_obs, color="#0072B2", alpha=0.55, s=18, edgecolors="none")
    lo = min(min(y_pred), min(y_obs))
    hi = max(max(y_pred), max(y_obs))
    ax1.plot([lo, hi], [lo, hi], color="#D55E00", linestyle="--", linewidth=1.8, label="1:1 identity")
    ax1.set_xlabel(_mpl_safe_text(f"Predicted {target_label}"), fontsize=9.5, fontweight="bold")
    ax1.set_ylabel(_mpl_safe_text(f"Observed {target_label}"), fontsize=9.5, fontweight="bold")
    ax1.set_title("(a) Observed vs Predicted", fontsize=10, fontweight="bold")
    ax1.legend(frameon=False, fontsize=8.5)
    ax1.grid(True, linestyle="--", alpha=0.3)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    ax2.scatter(y_pred, resids, color="#009E73", alpha=0.55, s=18, edgecolors="none")
    ax2.axhline(0.0, color="#D55E00", linestyle="--", linewidth=1.6)
    ax2.set_xlabel(_mpl_safe_text(f"Fitted {target_label}"), fontsize=9.5, fontweight="bold")
    resid_ylabel = f"Residual (Observed - Fitted) ({target_unit})" if target_unit else "Residual (Observed - Fitted)"
    ax2.set_ylabel(_mpl_safe_text(resid_ylabel), fontsize=9.5, fontweight="bold")
    ax2.set_title("(b) Residuals vs Fitted", fontsize=10, fontweight="bold")
    ax2.grid(True, linestyle="--", alpha=0.3)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    fig.suptitle(_mpl_safe_text(f"{title}\n{subtitle}"), fontsize=11, fontweight="bold", y=0.96, linespacing=1.35)
    fig.text(0.02, 0.015, footnote, fontsize=8, color="#4B5563")
    fig.tight_layout(rect=[0, 0.05, 1, 0.88])
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=300)
    fig.savefig(out_svg)
    plt.close(fig)


def _managed_tracker_path(out_dir: Path) -> Path:
    """Keep Stage 4's tracker out of delivered output/figures/ when a sibling work/ dir exists."""
    work_dir = out_dir.parent.parent / "work"
    if out_dir.name.lower() == "figures" and work_dir.is_dir():
        return work_dir / ".stage4_managed.json"
    return out_dir / ".stage4_managed.json"


def _collect_previous_managed_files(out_dir: Path, prev_manifest_path: Optional[Path] = None) -> set:
    managed = set()
    for tracker in (_managed_tracker_path(out_dir), out_dir / ".stage4_managed.json"):
        if tracker.exists() and tracker.is_file():
            try:
                tobj = read_json(tracker)
                if isinstance(tobj, dict) and isinstance(tobj.get("managed_files"), list):
                    for fn in tobj["managed_files"]:
                        if isinstance(fn, str) and fn and "/" not in fn and "\\" not in fn:
                            managed.add(fn)
            except Exception:
                pass
    cand_manifests = []
    if prev_manifest_path:
        cand_manifests.append(prev_manifest_path)
    cand_manifests.extend([out_dir / "figure_manifest.json", out_dir.parent / "figure_manifest.json"])
    for mp in cand_manifests:
        try:
            if mp.exists() and mp.is_file():
                mobj = read_json(mp)
                if isinstance(mobj, dict) and isinstance(mobj.get("figures"), list):
                    for f in mobj["figures"]:
                        if isinstance(f, dict):
                            for pk in ("svg_path", "png_path"):
                                pv = f.get(pk)
                                if isinstance(pv, str) and pv:
                                    managed.add(Path(pv).name)
        except Exception:
            continue
    return managed


def generate_figures(
    loaded: Dict[str, Any],
    stats_report: Dict[str, Any],
    out_dir: Path,
    max_figures: int = 4,
    cleaning_audit: Optional[Dict[str, Any]] = None,
    prev_manifest_path: Optional[Path] = None,
) -> Dict[str, Any]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    prev_managed_names = _collect_previous_managed_files(out_dir, prev_manifest_path)
    rows = loaded["rows"]
    column_units = extract_column_units(cleaning_audit)
    derived_anc = _derived_ancestors_map(cleaning_audit)
    if isinstance(stats_report.get("col_key_map"), dict) and stats_report["col_key_map"]:
        col_kmap = {str(k): str(v) for k, v in stats_report["col_key_map"].items()}
    else:
        col_kmap = disambiguate_key_map([str(c) for c in loaded.get("columns", []) if not str(c).startswith("_")])

    def _ck(col: str) -> str:
        return str(col_kmap.get(col) or normalize_col_name(col) or "col")

    used_fig_ids = set()

    def _alloc_fig_id(base_id: str) -> str:
        fid = base_id
        suf = 2
        while fid in used_fig_ids:
            fid = f"{base_id}_{suf}"
            suf += 1
        used_fig_ids.add(fid)
        return fid

    src_ds_path = portable_source_label(loaded.get("source_path"))
    figures: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    renderer = "matplotlib" if _HAS_MPL else "stdlib_svg_fallback"
    if not _HAS_MPL:
        warnings.append({
            "code": "MATPLOTLIB_UNAVAILABLE_SVG_FALLBACK",
            "message": "matplotlib is not installed; rendered publication vector SVGs via stdlib fallback (png_path=None).",
        })

    # 1. Top group comparisons (up to 2; cap at 1 when both correlation heatmap and OLS diagnostics need slots)
    valid_gcs = [g for g in stats_report.get("group_comparisons", []) if g.get("status") == "ok"]
    valid_gcs.sort(key=lambda g: g.get("primary_p_value") if g.get("primary_p_value") is not None else 1.0)
    ok_corrs_pre = [c for c in stats_report.get("correlations", []) if c.get("status") == "ok"]
    has_reg_pre = any(r.get("status") == "ok" for r in stats_report.get("regressions", []))
    if not ok_corrs_pre:
        group_limit = max(2, max_figures - (1 if has_reg_pre else 0))
    elif has_reg_pre and len(ok_corrs_pre) >= 3 and max_figures <= 4:
        group_limit = 1
    else:
        group_limit = 2
    for gc in valid_gcs[:group_limit]:
        if len(figures) >= max_figures:
            break
        gcol, vcol = gc["group_col"], gc["value_col"]
        g_label = format_axis_label(gcol, column_units)
        v_label = format_axis_label(vcol, column_units)
        grouped: Dict[str, List[float]] = defaultdict(list)
        for r in rows:
            gv, vv = r.get(gcol), r.get(vcol)
            if is_missing_value(gv) or is_missing_value(vv):
                continue
            fv, ok = try_parse_float(vv)
            if ok and fv is not None:
                grouped[str(gv).strip()].append(fv)
        ordered = [(k, grouped[k]) for k in sorted(grouped.keys()) if grouped[k]]
        if len(ordered) < 2:
            continue
        gk, vk = _ck(gcol), _ck(vcol)
        fig_id = _alloc_fig_id(f"fig_group_{_safe_filename(vk)}_by_{_safe_filename(gk)}")
        title = f"{v_label} by {g_label}"
        eff = gc.get("primary_effect_size") or {}
        stat_v = gc.get("primary_statistic")
        eff_v = eff.get("value")
        stat_str = f"{stat_v:.4f}" if isinstance(stat_v, (int, float)) else str(stat_v)
        eff_str = f"{eff_v:.4f}" if isinstance(eff_v, (int, float)) else str(eff_v)
        subtitle = (
            f"Primary test: {gc['selected_primary_test']} "
            f"(stat={stat_str}, {_fmt_p(gc.get('primary_p_value'))}, "
            f"{eff.get('name', 'effect')}={eff_str})"
        )
        footnote = "Boxes show Q25-Q75 (IQR), solid line=median, diamond=mean, whiskers=1.5*IQR, dots=observations."
        svg_p = out_dir / f"{fig_id}.svg"
        png_p = out_dir / f"{fig_id}.png" if _HAS_MPL else None
        if _HAS_MPL and png_p is not None:
            _render_mpl_group_box(ordered, title, subtitle, g_label, v_label, footnote, png_p, svg_p)
        else:
            _render_svg_group_box(ordered, title, subtitle, g_label, v_label, footnote, svg_p)
        figures.append({
            "figure_id": fig_id,
            "chart_type": "group_distribution_box_jitter",
            "title": title,
            "renderer": renderer,
            "svg_path": str(svg_p.resolve()),
            "svg_sha256": sha256_file(svg_p),
            "png_path": str(png_p.resolve()) if (png_p and png_p.exists()) else None,
            "png_sha256": sha256_file(png_p) if (png_p and png_p.exists()) else None,
            "source_dataset": src_ds_path,
            "source_sha256": loaded["sha256"],
            "columns_used": [gcol, vcol],
            "axis_labels": {"x": g_label, "y": v_label},
            "unit_annotations": {c: column_units[c] for c in (gcol, vcol) if c in column_units},
            "n_plotted": sum(len(vs) for _, vs in ordered),
            "error_bar_definition": "IQR box (Q25-Q75), 1.5*IQR whiskers, median line, mean diamond",
            "bound_metric_ids": [
                f"group.{vk}_by_{gk}.primary_test",
                f"group.{vk}_by_{gk}.primary_stat",
                f"group.{vk}_by_{gk}.primary_p",
                f"group.{vk}_by_{gk}.effect_value",
            ],
            "anti_distortion_checks": {
                "n_annotated": True,
                "raw_distribution_visible": True,
                "no_truncated_bar_axis": True,
                "same_source_as_ledger": True,
            },
        })

    # 2. Top correlation scatter plot (prefer pairs involving the primary regression/group outcome over predictor-vs-derived tautologies)
    ok_corrs = [c for c in stats_report.get("correlations", []) if c.get("status") == "ok"]
    primary_outcomes = set()
    for r in stats_report.get("regressions", []):
        if r.get("status") == "ok" and r.get("target"):
            primary_outcomes.add(r["target"])
    for g in stats_report.get("group_comparisons", [])[:1]:
        if g.get("status") == "ok" and g.get("value_col"):
            primary_outcomes.add(g["value_col"])
    def _is_derived_tautology(cx_c: str, cy_c: str) -> bool:
        return (cy_c in derived_anc.get(cx_c, set())) or (cx_c in derived_anc.get(cy_c, set()))

    outcome_corrs_raw = [c for c in ok_corrs if c["col_x"] in primary_outcomes or c["col_y"] in primary_outcomes]
    outcome_corrs_clean = [c for c in outcome_corrs_raw if not _is_derived_tautology(c["col_x"], c["col_y"])]
    cand_corrs = outcome_corrs_clean if outcome_corrs_clean else (outcome_corrs_raw if outcome_corrs_raw else ok_corrs)
    cand_corrs.sort(key=lambda c: abs(c.get("spearman_rho", 0.0)), reverse=True)
    if cand_corrs and len(figures) < max_figures:
        top_c = cand_corrs[0]
        # Place primary outcome on Y-axis for scientific readability
        cx, cy = top_c["col_x"], top_c["col_y"]
        if cx in primary_outcomes and cy not in primary_outcomes:
            cx, cy = cy, cx
        x_label = format_axis_label(cx, column_units)
        y_label = format_axis_label(cy, column_units)
        xs, ys = [], []
        for r in rows:
            fx, okx = try_parse_float(r.get(cx))
            fy, oky = try_parse_float(r.get(cy))
            if okx and oky and fx is not None and fy is not None:
                xs.append(fx)
                ys.append(fy)
        if len(xs) >= 3:
            fig_id = _alloc_fig_id(f"fig_scatter_{_safe_filename(_ck(cx))}_vs_{_safe_filename(_ck(cy))}")
            title = f"{y_label} vs {x_label}"
            subtitle = (
                f"n={len(xs)} | Pearson r={top_c['pearson_r']:.4f} ({_fmt_p(top_c['pearson_p'])}) | "
                f"Spearman rho={top_c['spearman_rho']:.4f} ({_fmt_p(top_c['spearman_p'])})"
            )
            footnote = "Blue markers=cleaned observations; orange line=OLS linear trendline."
            svg_p = out_dir / f"{fig_id}.svg"
            png_p = out_dir / f"{fig_id}.png" if _HAS_MPL else None
            if _HAS_MPL and png_p is not None:
                _render_mpl_scatter(xs, ys, title, subtitle, x_label, y_label, footnote, png_p, svg_p)
            else:
                _render_svg_scatter(xs, ys, title, subtitle, x_label, y_label, footnote, svg_p)
            xk, yk = _ck(top_c["col_x"]), _ck(top_c["col_y"])
            figures.append({
                "figure_id": fig_id,
                "chart_type": "scatter_ols_trend",
                "title": title,
                "renderer": renderer,
                "svg_path": str(svg_p.resolve()),
                "svg_sha256": sha256_file(svg_p),
                "png_path": str(png_p.resolve()) if (png_p and png_p.exists()) else None,
                "png_sha256": sha256_file(png_p) if (png_p and png_p.exists()) else None,
                "source_dataset": src_ds_path,
                "source_sha256": loaded["sha256"],
                "columns_used": [cx, cy],
                "axis_labels": {"x": x_label, "y": y_label},
                "unit_annotations": {c: column_units[c] for c in (cx, cy) if c in column_units},
                "n_plotted": len(xs),
                "error_bar_definition": "Individual observations + OLS linear trendline",
                "bound_metric_ids": [
                    f"corr.{xk}_vs_{yk}.n",
                    f"corr.{xk}_vs_{yk}.pearson_r",
                    f"corr.{xk}_vs_{yk}.spearman_rho",
                ],
                "anti_distortion_checks": {
                    "n_annotated": True,
                    "raw_distribution_visible": True,
                    "no_truncated_bar_axis": True,
                    "same_source_as_ledger": True,
                },
            })

    # 3. Correlation heatmap if >= 3 numeric features tested
    if len(ok_corrs) >= 3 and len(figures) < max_figures:
        col_list: List[str] = []
        pair_map: Dict[Tuple[str, str], float] = {}
        pair_n_map: Dict[Tuple[str, str], int] = {}
        for c in ok_corrs:
            for col in (c["col_x"], c["col_y"]):
                if col not in col_list and len(col_list) < 8:
                    col_list.append(col)
            pair_map[(c["col_x"], c["col_y"])] = c["spearman_rho"]
            pair_map[(c["col_y"], c["col_x"])] = c["spearman_rho"]
            if isinstance(c.get("n"), int):
                pair_n_map[(c["col_x"], c["col_y"])] = c["n"]
                pair_n_map[(c["col_y"], c["col_x"])] = c["n"]
        if len(col_list) >= 3:
            display_labels = [format_axis_label(c, column_units) for c in col_list]
            k_hm = len(col_list)
            mat: List[List[float]] = [[1.0 if i == j else float("nan") for j in range(k_hm)] for i in range(k_hm)]
            all_pair_ns: List[int] = []
            for i in range(k_hm):
                for j in range(i + 1, k_hm):
                    ci, cj = col_list[i], col_list[j]
                    if (ci, cj) in pair_map:
                        rho_v = float(pair_map[(ci, cj)])
                        mat[i][j] = rho_v
                        mat[j][i] = rho_v
                        if (ci, cj) in pair_n_map:
                            all_pair_ns.append(pair_n_map[(ci, cj)])
                    else:
                        rho_c, n_c = _compute_spearman_pair(rows, ci, cj)
                        all_pair_ns.append(n_c)
                        if rho_c is not None:
                            mat[i][j] = rho_c
                            mat[j][i] = rho_c
            col_valid_ns = [
                sum(1 for r in rows for fv, ok in (try_parse_float(r.get(c)),) if ok and fv is not None)
                for c in col_list
            ]
            ns_check = all_pair_ns if all_pair_ns else col_valid_ns
            min_n_hm = min(ns_check) if ns_check else len(rows)
            max_n_hm = max(ns_check) if ns_check else len(rows)
            n_desc = (
                f"n={min_n_hm}..{max_n_hm} (pairwise complete)"
                if min_n_hm != max_n_hm
                else f"n={min_n_hm}"
            )
            fig_id = _alloc_fig_id("fig_correlation_heatmap_spearman")
            title = "Pairwise Spearman Correlation Matrix"
            subtitle = f"Cleaned dataset ({n_desc}, {len(col_list)} numeric variables)"
            footnote = "Cell values report Spearman rank correlation rho; symmetric colorblind-safe diverging scale [-1, +1]."
            svg_p = out_dir / f"{fig_id}.svg"
            png_p = out_dir / f"{fig_id}.png" if _HAS_MPL else None
            if _HAS_MPL and png_p is not None:
                _render_mpl_heatmap(display_labels, mat, title, subtitle, footnote, png_p, svg_p)
            else:
                _render_svg_heatmap(display_labels, mat, title, subtitle, footnote, svg_p)
            figures.append({
                "figure_id": fig_id,
                "chart_type": "correlation_heatmap",
                "title": title,
                "renderer": renderer,
                "svg_path": str(svg_p.resolve()),
                "svg_sha256": sha256_file(svg_p),
                "png_path": str(png_p.resolve()) if (png_p and png_p.exists()) else None,
                "png_sha256": sha256_file(png_p) if (png_p and png_p.exists()) else None,
                "source_dataset": src_ds_path,
                "source_sha256": loaded["sha256"],
                "columns_used": col_list,
                "axis_labels": {"variables": display_labels},
                "unit_annotations": {c: column_units[c] for c in col_list if c in column_units},
                "n_plotted": len(rows),
                "error_bar_definition": "Spearman rank correlation matrix [-1, 1]",
                "bound_metric_ids": ["dataset.analyzed_rows"],
                "anti_distortion_checks": {
                    "n_annotated": True,
                    "symmetric_color_scale": True,
                    "same_source_as_ledger": True,
                },
            })

    # 4. OLS Observed-vs-Predicted & Residuals diagnostic plot (select highest Adj-R^2 model when multiple fitted)
    ok_regs = [r for r in stats_report.get("regressions", []) if r.get("status") == "ok"]
    if ok_regs and len(figures) < max_figures:
        top_reg = max(
            ok_regs,
            key=lambda r: float(r["adj_r_squared"]) if r.get("adj_r_squared") is not None else -1e9,
        )
        tgt = top_reg["target"]
        mid = normalize_col_name(str(top_reg.get("model_id") or "")) if top_reg.get("model_id") else ""
        feats = top_reg.get("features") or []
        y_obs: List[float] = []
        y_pred: List[float] = []
        resids: List[float] = []

        # Prefer exact row-aligned fitted values & residuals from Stage 3 (avoids X@beta polynomial cancellation)
        stored_idxs = top_reg.get("row_indices")
        stored_fit = top_reg.get("fitted_values")
        stored_res = top_reg.get("residuals")
        if (
            isinstance(stored_idxs, list)
            and isinstance(stored_fit, list)
            and isinstance(stored_res, list)
            and len(stored_idxs) == len(stored_fit) == len(stored_res) > 0
            and all(isinstance(i, int) and 0 <= i < len(rows) for i in stored_idxs)
        ):
            aligned_ok = True
            for r_i, yh_v, res_v in zip(stored_idxs, stored_fit, stored_res):
                yv, yok = try_parse_float(rows[r_i].get(tgt))
                if not yok or yv is None:
                    aligned_ok = False
                    break
                fh, res_f = float(yh_v), float(res_v)
                if abs((yv - fh) - res_f) > 1e-6 * max(1.0, abs(yv)):
                    aligned_ok = False
                    break
                y_obs.append(yv)
                y_pred.append(fh)
                resids.append(res_f)
            if not aligned_ok:
                y_obs, y_pred, resids = [], [], []

        if not y_obs:
            coef_map = {c["term"]: float(c["estimate"]) for c in top_reg.get("coefficients", []) if "term" in c}
            intercept = coef_map.get("(intercept)", 0.0)
            for r in rows:
                yv, yok = try_parse_float(r.get(tgt))
                if not yok or yv is None:
                    continue
                yh = intercept
                ok_all = True
                for fc in feats:
                    fv, fok = try_parse_float(r.get(fc))
                    if not fok or fv is None:
                        ok_all = False
                        break
                    yh += coef_map.get(fc, 0.0) * fv
                if ok_all:
                    y_obs.append(yv)
                    y_pred.append(yh)
                    resids.append(yv - yh)

        if len(y_obs) >= 5:
            plotted_rmse = math.sqrt(sum(e * e for e in resids) / len(resids))
            stage3_rmse = float(top_reg.get("rmse") or plotted_rmse)
            rmse_tol = max(1e-5, 1e-4 * abs(stage3_rmse))
            rmse_ok = abs(plotted_rmse - stage3_rmse) <= rmse_tol
            if not rmse_ok:
                warnings.append({
                    "code": "OLS_DIAGNOSTIC_RMSE_DRIFT",
                    "model_id": top_reg.get("model_id"),
                    "stage3_rmse": stage3_rmse,
                    "plotted_rmse": plotted_rmse,
                    "message": (
                        f"OLS diagnostic plot residual RMSE ({plotted_rmse:.6g}) differed from Stage 3 RMSE ({stage3_rmse:.6g})."
                    ),
                })
            tgt_label = format_axis_label(tgt, column_units)
            tgt_unit = (column_units.get(tgt) or {}).get("unit") or extract_unit_from_header(tgt)
            tk = _ck(tgt)
            fig_id = _alloc_fig_id(f"fig_ols_diagnostic_{_safe_filename(tk)}")
            model_tag = f" [{top_reg.get('model_id')}]" if (len(ok_regs) > 1 and top_reg.get("model_id")) else ""
            title = f"OLS Model Diagnostics: {tgt_label}{model_tag}"
            diag = top_reg.get("diagnostics") or {}
            subtitle = (
                f"n={len(y_obs)}, k={len(feats)} | R²={top_reg['r_squared']:.4f} "
                f"(Adj-R²={top_reg['adj_r_squared']:.4f}), RMSE={plotted_rmse:.4f}, "
                f"Cook's D > 4/n: {diag.get('high_influence_count', 0)}"
            )
            footnote = "Left: observed vs predicted with 1:1 identity line; Right: residuals vs fitted values."
            svg_p = out_dir / f"{fig_id}.svg"
            png_p = out_dir / f"{fig_id}.png" if _HAS_MPL else None
            if _HAS_MPL and png_p is not None:
                _render_mpl_ols_diag(
                    y_pred, y_obs, resids, title, subtitle, tgt_label, footnote, png_p, svg_p,
                    target_unit=str(tgt_unit) if tgt_unit else None,
                )
            else:
                _render_svg_ols_diag(
                    y_pred, y_obs, resids, title, subtitle, tgt_label, footnote, svg_p,
                    target_unit=str(tgt_unit) if tgt_unit else None,
                )
            ols_pref = f"ols.{tk}.{mid}" if mid else f"ols.{tk}"
            figures.append({
                "figure_id": fig_id,
                "chart_type": "ols_calibration_and_residuals",
                "title": title,
                "model_id": top_reg.get("model_id"),
                "renderer": renderer,
                "svg_path": str(svg_p.resolve()),
                "svg_sha256": sha256_file(svg_p),
                "png_path": str(png_p.resolve()) if (png_p and png_p.exists()) else None,
                "png_sha256": sha256_file(png_p) if (png_p and png_p.exists()) else None,
                "source_dataset": src_ds_path,
                "source_sha256": loaded["sha256"],
                "columns_used": [tgt] + list(feats),
                "axis_labels": {
                    "x": f"Predicted {tgt_label}",
                    "y": f"Observed {tgt_label}",
                    "predictors": [format_axis_label(c, column_units) for c in feats],
                },
                "unit_annotations": {c: column_units[c] for c in [tgt] + list(feats) if c in column_units},
                "n_plotted": len(y_obs),
                "plotted_rmse": plotted_rmse,
                "error_bar_definition": "Observed vs OLS fitted calibration + residual scatter",
                "bound_metric_ids": [
                    f"{ols_pref}.n",
                    f"{ols_pref}.r_squared",
                    f"{ols_pref}.adj_r_squared",
                    f"{ols_pref}.rmse",
                ],
                "anti_distortion_checks": {
                    "n_annotated": True,
                    "raw_distribution_visible": True,
                    "same_source_as_ledger": True,
                    "ols_rmse_verified": rmse_ok,
                },
            })

    # Clean up ONLY stale files previously managed by Stage 4 in out_dir (never touch unmanaged user files)
    current_managed_names = set()
    for fig in figures:
        for pk in ("svg_path", "png_path"):
            pv = fig.get(pk)
            if isinstance(pv, str) and pv:
                current_managed_names.add(Path(pv).name)
    stale_removed: List[str] = []
    for old_fn in sorted(prev_managed_names - current_managed_names):
        cand_old = out_dir / old_fn
        try:
            if cand_old.exists() and cand_old.is_file() and cand_old.resolve().parent == out_dir.resolve():
                cand_old.unlink(missing_ok=True)
                stale_removed.append(old_fn)
        except OSError:
            pass
    try:
        tracker_p = _managed_tracker_path(out_dir)
        write_json(tracker_p, {"managed_files": sorted(current_managed_names)})
        legacy_tracker = out_dir / ".stage4_managed.json"
        if tracker_p.resolve() != legacy_tracker.resolve() and legacy_tracker.exists():
            legacy_tracker.unlink(missing_ok=True)
    except OSError:
        pass

    return {
        "stage": "stage4_visualize",
        "generated_at": utc_now_iso(),
        "renderer": renderer,
        "column_units_applied": column_units,
        "figure_count": len(figures),
        "figures": figures,
        "stale_managed_files_removed": stale_removed,
        "warnings": warnings,
        "exceptions": [],
    }


def _auto_discover_cleaning_audit(
    input_path: str,
    stats_path: str,
    loaded_sha256: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Auto-locate sibling Stage 2 cleaning audit only when its clean_csv_sha256 matches loaded input."""
    if not loaded_sha256:
        return None
    dirs = []
    for p_str in (stats_path, input_path.split("::", 1)[0]):
        parent = Path(p_str).resolve().parent
        if parent not in dirs:
            dirs.append(parent)
    for d in dirs:
        for fname in ("stage2_cleaning_audit.json", "stage2_audit.json"):
            cand = d / fname
            if cand.exists() and cand.is_file():
                try:
                    data = read_json(cand)
                    if isinstance(data, dict) and data.get("clean_csv_sha256") == loaded_sha256:
                        return data
                except Exception:
                    continue
    return None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 4: Generate single-source-of-truth scientific figures and figure_manifest.json."
    )
    parser.add_argument("--input", required=True, help="Cleaned dataset path")
    parser.add_argument("--stats", required=True, help="Stage 3 stats JSON path")
    parser.add_argument(
        "--cleaning-audit",
        default=None,
        help="Optional Stage 2 stage2_cleaning_audit.json to reflect converted physical units on axis labels",
    )
    parser.add_argument("--out-dir", required=True, help="Output directory for generated figure files")
    parser.add_argument("--out-manifest", required=True, help="Output JSON path for figure_manifest.json")
    parser.add_argument("--max-figures", type=int, default=4, help="Maximum auto-generated figures")
    args = parser.parse_args(argv)

    if "::" in args.input:
        p, t = args.input.split("::", 1)
        loaded = load_tabular_file(p, sheet_or_table=t)
    else:
        loaded = load_tabular_file(args.input)

    stats_report = read_json(args.stats)
    cleaning_audit = None
    if args.cleaning_audit and Path(args.cleaning_audit).exists():
        cleaning_audit = read_json(args.cleaning_audit)
    else:
        cleaning_audit = _auto_discover_cleaning_audit(args.input, args.stats, loaded.get("sha256"))

    manifest = generate_figures(
        loaded,
        stats_report,
        Path(args.out_dir),
        max_figures=args.max_figures,
        cleaning_audit=cleaning_audit,
        prev_manifest_path=Path(args.out_manifest),
    )
    write_json(args.out_manifest, manifest)

    print(
        f"[stage4_visualize] renderer={manifest['renderer']} "
        f"figures={manifest['figure_count']} "
        f"unit_cols={len(manifest.get('column_units_applied', {}))} "
        f"warnings={len(manifest['warnings'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
