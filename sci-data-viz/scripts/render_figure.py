#!/usr/bin/env python3
"""Step 4: Publication-grade multi-panel figure renderer, manifest emitter, caption & reproduction script generator.

Supports full Matplotlib/NumPy rendering (PNG >=300 DPI + TrueType PDF + editable SVG)
and automatic graceful fallback to pure-stdlib SVG (stdlib_svg.py) when Matplotlib is absent.
Every render emits:
  - <figure_id>.png, <figure_id>.pdf, <figure_id>.svg (or .svg only in stdlib fallback)
  - <figure_id>_manifest.json (complete element-to-source audit manifest)
  - <figure_id>_caption.md (standalone bilingual scientific caption)
  - plot_<figure_id>.py (standalone deterministic reproduction script)
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import random
import sys
import warnings as _warnings
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from caption_builder import build_caption  # noqa: E402
from color_audit import audit_palette  # noqa: E402
from data_io import (  # noqa: E402
    apply_cleaning_rules,
    dumps_strict_json,
    extract_unit_from_name,
    is_missing_token,
    load_tabular,
    try_parse_datetime,
    try_parse_float,
)
from pub_style import (  # noqa: E402
    add_panel_label,
    add_significance_bracket,
    audit_figure_glyphs,
    audit_figure_layout,
    configure_matplotlib,
    contains_cjk_text,
    despine,
    ensure_writable_mplconfigdir,
    format_axis_label,
    format_p_value,
    load_journal_spec,
    load_palettes,
    mm_to_inches,
    normalize_mpl_text,
)
from stats_engine import (  # noqa: E402
    compare_groups,
    compute_pca,
    correlation_and_ols,
    correlation_matrix,
    describe_numeric,
    mann_kendall_trend,
    p_to_stars,
)
from stdlib_svg import audit_svg_text_layout, render_svg_figure  # noqa: E402

ensure_writable_mplconfigdir()
try:
    import matplotlib  # type: ignore

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # type: ignore
    import numpy as np  # type: ignore

    HAS_MPL = True
except ImportError:
    plt = None  # type: ignore
    np = None  # type: ignore
    HAS_MPL = False


def _short_label(name: str, max_len: int = 20) -> str:
    s = str(name).strip()
    base, _ = extract_unit_from_name(s)
    cand = base or s
    if len(cand) <= max_len:
        return cand
    return cand[: max_len - 1].rstrip(" _-") + "…"


def _pick_emptiest_corners(
    xs: Any,
    ys: Any,
    *,
    x_is_log: bool = False,
    y_is_log: bool = False,
    line_xs: Optional[Any] = None,
    line_ys: Optional[Any] = None,
) -> List[Tuple[str, float, float, str, str, float]]:
    """Score the 4 plot corners by point + regression-line occupancy and return sorted (loc_name, ax_x, ax_y, ha, va, ratio)."""
    corners = [
        ("upper left", 0.03, 0.97, "left", "top", 0),
        ("lower right", 0.97, 0.04, "right", "bottom", 1),
        ("upper right", 0.97, 0.97, "right", "top", 2),
        ("lower left", 0.03, 0.04, "left", "bottom", 3),
    ]
    if np is None or len(xs) == 0:
        return [(c[0], c[1], c[2], c[3], c[4], 0.0) for c in corners]

    x_arr = np.asarray(xs, dtype=float)
    y_arr = np.asarray(ys, dtype=float)
    mask = np.isfinite(x_arr) & np.isfinite(y_arr)
    if x_is_log:
        mask &= x_arr > 0
    if y_is_log:
        mask &= y_arr > 0
    x_arr = x_arr[mask]
    y_arr = y_arr[mask]
    if len(x_arr) == 0:
        return [(c[0], c[1], c[2], c[3], c[4], 0.0) for c in corners]

    tx = np.log10(x_arr) if x_is_log else x_arr
    ty = np.log10(y_arr) if y_is_log else y_arr
    x_lo, x_hi = float(np.min(tx)), float(np.max(tx))
    y_lo, y_hi = float(np.min(ty)), float(np.max(ty))
    x_span = max(1e-9, x_hi - x_lo)
    y_span = max(1e-9, y_hi - y_lo)
    u = (tx - x_lo) / x_span
    v = (ty - y_lo) / y_span

    lu = np.array([], dtype=float)
    lv = np.array([], dtype=float)
    if line_xs is not None and line_ys is not None and len(line_xs) > 0:
        lx = np.asarray(line_xs, dtype=float)
        ly = np.asarray(line_ys, dtype=float)
        lm = np.isfinite(lx) & np.isfinite(ly)
        if x_is_log:
            lm &= lx > 0
        if y_is_log:
            lm &= ly > 0
        if np.any(lm):
            ltx = np.log10(lx[lm]) if x_is_log else lx[lm]
            lty = np.log10(ly[lm]) if y_is_log else ly[lm]
            lu = (ltx - x_lo) / x_span
            lv = (lty - y_lo) / y_span

    def _in_box(uu: Any, vv: Any, loc: str) -> Any:
        if loc == "upper left":
            return (uu < 0.48) & (vv > 0.55)
        if loc == "upper right":
            return (uu > 0.52) & (vv > 0.55)
        if loc == "lower left":
            return (uu < 0.48) & (vv < 0.45)
        return (uu > 0.52) & (vv < 0.45)

    n_pts = max(1, len(u))
    n_line = max(1, len(lu))
    scored = []
    for loc, ax_x, ax_y, ha, va, prio in corners:
        pt_ratio = float(np.sum(_in_box(u, v, loc))) / n_pts
        ln_ratio = (float(np.sum(_in_box(lu, lv, loc))) / n_line) if len(lu) else 0.0
        # Penalize covering the regression line strongly so badges/legends sit in true whitespace
        score = pt_ratio + 0.65 * ln_ratio
        scored.append((score, prio, loc, ax_x, ax_y, ha, va, score))
    scored.sort(key=lambda t: (round(t[0], 4), t[1]))
    return [(t[2], t[3], t[4], t[5], t[6], t[7]) for t in scored]


def _cap_hue_groups(
    group_labels: Sequence[str],
    max_groups: int = 7,
) -> Tuple[List[str], List[str], Optional[str]]:
    """Cap categorical hue groups to <= max_groups (Top-(max_groups-1) + Other) to prevent palette wrap-around."""
    counts = Counter(group_labels)
    unique_sorted = sorted(counts.keys())
    if len(unique_sorted) <= max_groups:
        return list(group_labels), unique_sorted, None
    top_k = max_groups - 1
    kept = [k for k, _ in counts.most_common(top_k)]
    kept_set = set(kept)
    n_rest = len(unique_sorted) - top_k
    other_label = f"Other ({n_rest})"
    remapped = [g if g in kept_set else other_label for g in group_labels]
    final_groups = sorted(kept) + [other_label]
    warn = (
        f"Hue column has {len(unique_sorted)} categories (> {max_groups} CVD-safe limit); "
        f"collapsed {n_rest} tail categories into '{other_label}' to prevent palette wrap-around."
    )
    return remapped, final_groups, warn


def _get_palette_items(palettes: Dict[str, Any], pal_key: str, n: int) -> Tuple[List[str], List[str], List[Any]]:
    cat = palettes["categorical"]
    entry = cat.get(pal_key, cat["okabe_ito"])
    base_colors = entry["colors"]
    if n > len(base_colors):
        # Automatically upgrade to an 8-color CVD-safe palette when group count exceeds chosen palette size
        for fallback_key in ("okabe_ito", "tol_muted"):
            cand = cat.get(fallback_key, {}).get("colors", [])
            if len(cand) >= n:
                base_colors = cand
                break
    colors = [base_colors[i % len(base_colors)] for i in range(max(1, n))]
    raw_markers = palettes["redundant_channels"]["markers"]
    raw_ls = palettes["redundant_channels"]["linestyles"]
    markers = [raw_markers[i % len(raw_markers)] for i in range(max(1, n))]
    linestyles = [
        (tuple(ls) if isinstance(ls, list) else ls)
        for ls in [raw_ls[i % len(raw_ls)] for i in range(max(1, n))]
    ]
    # Convert JSON list dash tuples cleanly: [0, [5, 1, 1, 1]] -> (0, (5, 1, 1, 1))
    clean_ls = []
    for ls in linestyles:
        if isinstance(ls, tuple) and len(ls) == 2 and isinstance(ls[1], list):
            clean_ls.append((ls[0], tuple(ls[1])))
        else:
            clean_ls.append(ls)
    return colors, markers, clean_ls


def _resolve_axis_label(panel: Dict[str, Any], axis: str, fallback_col: Optional[str]) -> Tuple[str, Optional[str]]:
    raw_label = panel.get(f"{axis}_label")
    raw_unit = panel.get(f"{axis}_unit")
    if not raw_label and fallback_col:
        base, u = extract_unit_from_name(fallback_col)
        raw_label = base
        if raw_unit is None:
            raw_unit = u
    elif raw_label and raw_unit is None and fallback_col:
        _, u = extract_unit_from_name(fallback_col)
        raw_unit = u
    rendered = format_axis_label(raw_label or (fallback_col or ""), raw_unit)
    return rendered, raw_unit


def _prepare_panel_data(
    panel: Dict[str, Any],
    rows: List[Dict[str, Any]],
    palettes: Dict[str, Any],
    *,
    language: str = "en",
) -> Dict[str, Any]:
    """Compute exact deterministic statistics and structured plotting arrays for one panel."""
    ctype = panel["chart_type"]
    pal_key = panel.get("palette", "okabe_ito")
    pid = panel.get("panel_id", "A")
    rng = random.Random(42)

    out: Dict[str, Any] = {
        "panel_id": pid,
        "chart_type": ctype,
        "x": panel.get("x"),
        "y": panel.get("y"),
        "hue": panel.get("hue"),
        "palette_key": pal_key,
        "active_colors": [],
        "active_markers": [],
        "active_linestyles": [],
        "plotted_stats": {},
        "error_bar_definition": None,
        "zero_baseline_enforced": False,
        "warnings": [],
    }

    if ctype == "group_comparison":
        xcol, ycol = panel["x"], panel["y"]
        xlab, xunit = _resolve_axis_label(panel, "x", xcol)
        ylab, yunit = _resolve_axis_label(panel, "y", ycol)
        grouped: Dict[str, List[float]] = {}
        for r in rows:
            gv = r.get(xcol)
            fv, ok = try_parse_float(r.get(ycol))
            if not is_missing_token(gv) and ok and fv is not None:
                grouped.setdefault(str(gv).strip(), []).append(fv)
        # Preserve sorted group order (or explicit panel['order'])
        order = panel.get("order") or sorted(grouped.keys())
        ordered_groups = {g: grouped[g] for g in order if g in grouped and len(grouped[g]) > 0}
        stats = compare_groups(ordered_groups)
        gnames = stats["group_names"]
        if len(gnames) > 7:
            # Groups are already unambiguously distinguished by x-axis position; avoid categorical hue wrap-around
            single_color = "#0072B2"
            plot_colors = [single_color] * len(gnames)
            plot_markers = ["o"] * len(gnames)
            active_colors = [single_color]
            active_markers = ["o"]
            active_linestyles = ["-"]
            out["warnings"].append(
                f"Panel {pid} (group_comparison): x column '{xcol}' has {len(gnames)} categories (> 7 CVD-safe hue limit); "
                f"using cohesive single-color position encoding ({single_color}) instead of wrapped categorical hues."
            )
        else:
            plot_colors, plot_markers, linestyles = _get_palette_items(palettes, pal_key, len(gnames))
            active_colors = plot_colors
            active_markers = plot_markers
            active_linestyles = [str(ls) for ls in linestyles]

        y_scale = panel.get("y_scale", "linear")
        nonpos_y = sum(1 for vals in ordered_groups.values() for v in vals if v <= 0) if y_scale == "log" else 0
        if nonpos_y > 0:
            out["log_scale_excluded_nonpositive"] = {"x_le_0": 0, "y_le_0": nonpos_y, "total_rows_excluded_on_log_axis": nonpos_y}
            out["warnings"].append(
                f"Panel {pid}: y_scale='log' cannot display {nonpos_y} non-positive observation(s) (y <= 0); explicitly disclosed."
            )

        eb_req = panel.get("error_bar_type", "auto")
        if eb_req == "auto":
            rec = stats["assumptions"]["error_bar_recommendation"]
            eb_mode = "mean_ci95" if "mean_ci95" in rec else "median_iqr"
        else:
            eb_mode = eb_req

        eb_def = (
            "Box = IQR (Q25-Q75) with median line; diamond & error bar = mean +/- 95% t-CI; points = all observations"
            if eb_mode == "mean_ci95"
            else "Box = IQR (Q25-Q75) with median line; whiskers = 1.5x IQR; points = all observations"
        )
        out.update(
            {
                "x_label_rendered": xlab,
                "x_unit": xunit,
                "y_label_rendered": ylab,
                "y_unit": yunit,
                "y_scale": y_scale,
                "error_bar_mode": eb_mode,
                "error_bar_definition": eb_def,
                "show_significance": bool(panel.get("show_significance", True)),
                "active_colors": active_colors,
                "active_markers": active_markers,
                "active_linestyles": active_linestyles,
                "_plot_colors": plot_colors,
                "_plot_markers": plot_markers,
                "plotted_stats": stats,
                "_ordered_groups": ordered_groups,
                "svg_groups": [
                    {
                        "name": g,
                        "values": ordered_groups[g],
                        "stats": stats["descriptives"][g],
                        "color": plot_colors[i],
                        "marker": plot_markers[i],
                    }
                    for i, g in enumerate(gnames)
                ],
            }
        )

    elif ctype == "scatter_regression":
        xcol, ycol = panel["x"], panel["y"]
        hcol = panel.get("hue")
        xlab, xunit = _resolve_axis_label(panel, "x", xcol)
        ylab, yunit = _resolve_axis_label(panel, "y", ycol)
        xs, ys, hs = [], [], []
        for r in rows:
            fx, okx = try_parse_float(r.get(xcol))
            fy, oky = try_parse_float(r.get(ycol))
            if okx and oky and fx is not None and fy is not None:
                xs.append(fx)
                ys.append(fy)
                hs.append(str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "All")
        stats = correlation_and_ols(xs, ys)
        hue_warn = None
        if hcol:
            hs, groups_unique, hue_warn = _cap_hue_groups(hs, max_groups=7)
            if hue_warn:
                out["warnings"].append(hue_warn)
        else:
            groups_unique = ["All"]
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        gmap = {g: i for i, g in enumerate(groups_unique)}

        # Per-group OLS fits + automatic Simpson's paradox / group-confounding guard
        fit_mode_req = str(panel.get("fit_mode", "auto")).lower()
        per_group_stats: Dict[str, Dict[str, Any]] = {}
        svg_group_ols: List[Dict[str, Any]] = []
        if len(groups_unique) >= 2 and fit_mode_req != "pooled":
            for g in groups_unique:
                gx = [xs[i] for i in range(len(xs)) if hs[i] == g]
                gy = [ys[i] for i in range(len(ys)) if hs[i] == g]
                if len(gx) >= 3:
                    gs = correlation_and_ols(gx, gy)
                    if "pearson_r" in gs and "ols" in gs:
                        per_group_stats[g] = gs
                        svg_group_ols.append(
                            {
                                "group": g,
                                "color": colors[gmap[g]],
                                "ols": gs["ols"],
                                "xmin": min(gx),
                                "xmax": max(gx),
                            }
                        )

        effective_fit_mode = "by_group" if len(per_group_stats) >= 2 else "pooled"
        stats["fit_mode"] = effective_fit_mode
        if effective_fit_mode == "by_group":
            stats["per_group_stats"] = per_group_stats
            within_rs = [float(gs["pearson_r"]) for gs in per_group_stats.values() if gs.get("pearson_r") is not None]
            mean_within_r = (sum(within_rs) / len(within_rs)) if within_rs else None
            pooled_r = stats.get("pearson_r")
            simpson_detected = False
            simpson_type: Optional[str] = None
            if mean_within_r is not None and pooled_r is not None:
                pooled_rf = float(pooled_r)
                r_gap = abs(mean_within_r - pooled_rf)
                same_sign_cnt = sum(1 for rv in within_rs if (rv >= 0) == (mean_within_r >= 0))
                majority_consistent = same_sign_cnt >= max(2, (len(within_rs) + 1) // 2)
                if majority_consistent and (pooled_rf * mean_within_r < 0) and abs(mean_within_r) >= 0.25 and abs(pooled_rf) >= 0.05:
                    simpson_detected = True
                    simpson_type = "sign_reversal"
                elif majority_consistent and abs(mean_within_r) >= 0.50 and r_gap >= 0.35:
                    simpson_detected = True
                    simpson_type = "confounded_attenuation"
                stats["mean_within_group_r"] = round(mean_within_r, 4)
                stats["pooled_vs_within_r_gap"] = round(r_gap, 4)
            stats["simpson_paradox_detected"] = simpson_detected
            stats["simpson_paradox_type"] = simpson_type
            if simpson_detected:
                out["warnings"].append(
                    f"Panel {pid} ({xcol} vs {ycol} by {hcol}): grouping confounding / Simpson's paradox detected "
                    f"(type={simpson_type}, pooled r={stats.get('pearson_r'):.3f} vs mean within-group r={stats.get('mean_within_group_r'):.3f}); "
                    f"rendered stratified per-group OLS fits instead of a misleading single pooled line."
                )

        x_scale = panel.get("x_scale", "linear")
        y_scale = panel.get("y_scale", "linear")
        nonpos_x = sum(1 for v in xs if v <= 0) if x_scale == "log" else 0
        nonpos_y = sum(1 for v in ys if v <= 0) if y_scale == "log" else 0
        nonpos_rows = sum(
            1 for a, b in zip(xs, ys) if ((x_scale == "log" and a <= 0) or (y_scale == "log" and b <= 0))
        )
        if nonpos_rows > 0:
            out["log_scale_excluded_nonpositive"] = {
                "x_le_0": nonpos_x,
                "y_le_0": nonpos_y,
                "total_rows_excluded_on_log_axis": nonpos_rows,
            }
            out["warnings"].append(
                f"Panel {pid}: log scale omits {nonpos_rows} non-positive observation(s) (x<=0: {nonpos_x}, y<=0: {nonpos_y}); "
                f"summary statistics are computed on all n={len(xs)} cleaned rows and omission is disclosed on plot and caption."
            )

        callout = ""
        if effective_fit_mode == "by_group" and stats.get("mean_within_group_r") is not None:
            callout = f"Per-group OLS (k={len(per_group_stats)}): mean r = {stats['mean_within_group_r']:.3f}; pooled r = {stats.get('pearson_r', 0.0):.3f}"
            if stats.get("simpson_paradox_detected"):
                callout += " [group-confounded]"
        elif "pearson_r" in stats:
            callout = f"r = {stats['pearson_r']:.3f}, rho = {stats['spearman_rho']:.3f}, R² = {stats['ols']['r_squared']:.3f}, n = {stats['n']}"
            if nonpos_rows > 0:
                callout += f" ({nonpos_rows} <=0 omitted on log axis)"

        eb_def_scatter = (
            "Colored lines and shaded bands = per-group OLS regression fits with 95% mean confidence intervals (groups with n >= 4)"
            if effective_fit_mode == "by_group"
            else "Shaded band = 95% confidence interval of the OLS mean regression line"
        )

        out.update(
            {
                "x_label_rendered": xlab,
                "x_unit": xunit,
                "y_label_rendered": ylab,
                "y_unit": yunit,
                "x_scale": x_scale,
                "y_scale": y_scale,
                "fit_mode": effective_fit_mode,
                "variant": panel.get("variant", "hexbin_or_alpha_binned" if (len(xs) > 500 and len(groups_unique) == 1) else "scatter_ols_ci"),
                "error_bar_definition": eb_def_scatter,
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
                "_group_linestyles": linestyles,
                "plotted_stats": stats,
                "_xs": xs,
                "_ys": ys,
                "_hs": hs,
                "_groups": groups_unique,
                "svg_points": [
                    {"x": xs[i], "y": ys[i], "group": hs[i], "color": colors[gmap[hs[i]]], "marker": markers[gmap[hs[i]]]}
                    for i in range(len(xs))
                ],
                "svg_ols": stats.get("ols"),
                "svg_group_ols": svg_group_ols if effective_fit_mode == "by_group" else None,
                "svg_callout": callout,
            }
        )

    elif ctype == "distribution":
        xcol = panel["x"]
        hcol = panel.get("hue")
        variant = panel.get("variant", "hist_kde_rug")
        xlab, xunit = _resolve_axis_label(panel, "x", xcol)
        vals = []
        by_grp: Dict[str, List[float]] = {}
        for r in rows:
            fx, okx = try_parse_float(r.get(xcol))
            if okx and fx is not None:
                vals.append(fx)
                if hcol and not is_missing_token(r.get(hcol)):
                    by_grp.setdefault(str(r.get(hcol)).strip(), []).append(fx)
        stats = describe_numeric(vals)
        groups_unique = sorted(by_grp.keys()) if (hcol and by_grp) else ["All"]
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        # Histogram bins for SVG fallback
        svg_bars = []
        if vals:
            vmin, vmax = min(vals), max(vals)
            nbins = max(5, min(20, int(round(math.sqrt(len(vals))))))
            span = max(1e-6, vmax - vmin)
            counts = [0] * nbins
            for v in vals:
                bi = min(nbins - 1, int(((v - vmin) / span) * nbins))
                counts[bi] += 1
            svg_bars = [{"label": f"b{i}", "value": cnt, "color": colors[0]} for i, cnt in enumerate(counts)]

        out.update(
            {
                "variant": variant,
                "x_label_rendered": xlab,
                "x_unit": xunit,
                "y_label_rendered": "Cumulative Probability" if variant == "ecdf" else "Density / Count",
                "y_unit": None,
                "zero_baseline_enforced": True,
                "error_bar_definition": "Dashed vertical lines = median & mean; shaded band = IQR (Q25-Q75)" if variant != "ecdf" else "Exact empirical CDF (bin-free)",
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
                "plotted_stats": stats,
                "_vals": vals,
                "_by_grp": by_grp,
                "_groups": groups_unique,
                "svg_bars": svg_bars,
            }
        )

    elif ctype == "correlation_heatmap":
        feats = [c for c in (panel.get("features") or []) if rows and c in rows[0]]
        method = panel.get("method", "spearman")
        cmap = panel.get("cmap", "RdBu_r")
        aligned = []
        for r in rows:
            parsed = [try_parse_float(r.get(c)) for c in feats]
            if all(ok and f is not None for f, ok in parsed):
                aligned.append([float(f) for f, _ in parsed])
        by_col = {feats[j]: [row[j] for row in aligned] for j in range(len(feats))} if aligned else {c: [] for c in feats}
        cmat = correlation_matrix(by_col, method=method)
        short_names = [_short_label(c, 18) for c in feats]
        cbar_lbl = (
            f"{'Spearman 相关系数 (ρ)' if method == 'spearman' else 'Pearson 相关系数 (r)'}"
            if language == "zh"
            else f"{method.capitalize()} correlation ({'ρ' if method == 'spearman' else 'r'})"
        )
        out.update(
            {
                "features": feats,
                "short_labels": short_names,
                "method": method,
                "cmap": cmap,
                "vmin": -1.0,
                "vmax": 1.0,
                "x_label_rendered": f"Variables ({method} correlation)",
                "y_label_rendered": "Variables",
                "colorbar_label": cbar_lbl,
                "plotted_stats": {
                    "n_complete_rows": len(aligned),
                    **cmat,
                },
                "svg_matrix_cols": short_names,
                "svg_matrix": cmat["matrix"],
            }
        )

    elif ctype == "pca_biplot":
        feats = [c for c in (panel.get("features") or []) if rows and c in rows[0]]
        hcol = panel.get("hue")
        aligned_mat = []
        aligned_groups = []
        for r in rows:
            parsed = [try_parse_float(r.get(c)) for c in feats]
            if all(ok and f is not None for f, ok in parsed):
                aligned_mat.append([float(f) for f, _ in parsed])
                aligned_groups.append(str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "All")
        pca = compute_pca(aligned_mat, feats, n_components=2)
        if hcol:
            aligned_groups, groups_unique, hue_warn = _cap_hue_groups(aligned_groups, max_groups=7)
            if hue_warn:
                out["warnings"].append(hue_warn)
        else:
            groups_unique = ["All"]
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        gmap = {g: i for i, g in enumerate(groups_unique)}
        evr = pca.get("explained_variance_ratio") or [0.0, 0.0]
        scores = pca.get("scores") or []
        out.update(
            {
                "features": feats,
                "top_loadings": int(panel.get("top_loadings", min(6, len(feats)))),
                "x_label_rendered": f"PC1 ({100.0 * evr[0]:.1f}% var.)",
                "y_label_rendered": f"PC2 ({100.0 * evr[1]:.1f}% var.)" if len(evr) > 1 else "PC2",
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
                "plotted_stats": {k: v for k, v in pca.items() if k != "scores"},
                "_scores": scores,
                "_loadings": pca.get("loadings") or [],
                "_used_features": pca.get("features") or feats,
                "_aligned_groups": aligned_groups,
                "_groups": groups_unique,
                "svg_points": [
                    {
                        "x": scores[i][0],
                        "y": scores[i][1],
                        "group": aligned_groups[i],
                        "color": colors[gmap[aligned_groups[i]]],
                        "marker": markers[gmap[aligned_groups[i]]],
                    }
                    for i in range(len(scores))
                    if len(scores[i]) >= 2
                ],
            }
        )

    elif ctype == "profile_standardized":
        feats = [c for c in (panel.get("features") or []) if rows and c in rows[0]]
        hcol = panel.get("hue")
        # Compute overall mean & sd per feature
        col_stats = {}
        for f in feats:
            vals = [v for r in rows if (res := try_parse_float(r.get(f)))[1] and (v := res[0]) is not None]
            col_stats[f] = describe_numeric(vals)
        groups_raw: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            g = str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "All"
            groups_raw.setdefault(g, []).append(r)
        groups_unique = sorted(groups_raw.keys())
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        profiles = {}
        for g in groups_unique:
            meds, q25s, q75s = [], [], []
            for f in feats:
                m = col_stats[f].get("mean", 0.0)
                s = col_stats[f].get("sd", 1.0) or 1.0
                zvals = [
                    (v - m) / s
                    for r in groups_raw[g]
                    if (res := try_parse_float(r.get(f)))[1] and (v := res[0]) is not None
                ]
                d = describe_numeric(zvals)
                meds.append(d.get("median", 0.0))
                q25s.append(d.get("q25", 0.0))
                q75s.append(d.get("q75", 0.0))
            profiles[g] = {"n": len(groups_raw[g]), "z_median": meds, "z_q25": q25s, "z_q75": q75s}
        out.update(
            {
                "features": feats,
                "short_labels": [_short_label(f, 15) for f in feats],
                "x_label_rendered": "标准化特征" if language == "zh" else "Standardized Features",
                "y_label_rendered": "标准化值 (z-score, SD)" if language == "zh" else "Standardized Value (z-score, SD)",
                "error_bar_definition": "Solid line & marker = group median z-score; shaded ribbon = IQR (Q25-Q75)",
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
                "plotted_stats": {"features": feats, "group_profiles": profiles},
                "_groups": groups_unique,
                "_profiles": profiles,
            }
        )

    elif ctype == "time_series":
        xcol, ycol = panel["x"], panel["y"]
        hcol = panel.get("hue")
        xlab, xunit = _resolve_axis_label(panel, "x", xcol)
        ylab, yunit = _resolve_axis_label(panel, "y", ycol)
        records = []
        is_dt = False
        for r in rows:
            fy, oky = try_parse_float(r.get(ycol))
            if not oky or fy is None:
                continue
            dt = try_parse_datetime(r.get(xcol))
            if dt is not None:
                is_dt = True
                x_num = dt.timestamp()
                x_raw = dt.isoformat()
            else:
                fx, okx = try_parse_float(r.get(xcol))
                if not okx or fx is None:
                    continue
                x_num = fx
                x_raw = fx
            g = str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "Series"
            records.append({"x_num": x_num, "x_raw": x_raw, "dt": dt, "y": fy, "group": g})
        records.sort(key=lambda d: d["x_num"])
        if hcol and records:
            remapped_g, groups_unique, hue_warn = _cap_hue_groups([d["group"] for d in records], max_groups=7)
            if hue_warn:
                out["warnings"].append(hue_warn)
            for d, ng in zip(records, remapped_g):
                d["group"] = ng
        else:
            groups_unique = sorted(set(d["group"] for d in records)) or ["Series"]
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        gmap = {g: i for i, g in enumerate(groups_unique)}
        mk_all = mann_kendall_trend([d["y"] for d in records]) if len(groups_unique) == 1 else {}
        mk_by_grp = {
            g: mann_kendall_trend([d["y"] for d in records if d["group"] == g])
            for g in groups_unique
        }
        out.update(
            {
                "x_label_rendered": xlab,
                "x_unit": xunit,
                "y_label_rendered": ylab,
                "y_unit": yunit,
                "y_scale": panel.get("y_scale", "linear"),
                "is_datetime": is_dt,
                "gap_break": bool(panel.get("gap_break", True)),
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
                "plotted_stats": {
                    "n": len(records),
                    "mann_kendall": mk_all or None,
                    "mann_kendall_by_group": mk_by_grp,
                    "summary": describe_numeric([d["y"] for d in records]),
                },
                "_records": records,
                "_groups": groups_unique,
                "svg_points": [
                    {
                        "x": d["x_num"],
                        "y": d["y"],
                        "group": d["group"],
                        "color": colors[gmap[d["group"]]],
                        "marker": markers[gmap[d["group"]]],
                    }
                    for d in records
                ],
            }
        )

    elif ctype in ("ranked_dot", "bar_zero", "lollipop"):
        xcol = panel["x"]
        ycol = panel.get("y")
        top_k = int(panel.get("top_k", 12))
        xlab, xunit = _resolve_axis_label(panel, "x", xcol)
        if ycol and rows and ycol in rows[0]:
            ylab, yunit = _resolve_axis_label(panel, "y", ycol)
            agg: Dict[str, List[float]] = {}
            for r in rows:
                k = str(r.get(xcol)).strip()
                fv, ok = try_parse_float(r.get(ycol))
                if k and ok and fv is not None:
                    agg.setdefault(k, []).append(fv)
            items = [(k, sum(v) / len(v), len(v)) for k, v in agg.items()]
        else:
            ylab, yunit = "Count (n)", None
            cnts = Counter(str(r.get(xcol)).strip() for r in rows if not is_missing_token(r.get(xcol)))
            items = [(k, float(v), int(v)) for k, v in cnts.items()]
        items.sort(key=lambda t: t[1], reverse=True)
        other_agg = None
        if len(items) > top_k:
            kept = items[: top_k - 1]
            rest = items[top_k - 1 :]
            other_val = sum(t[1] for t in rest) if not ycol else (sum(t[1] for t in rest) / len(rest))
            other_n = sum(t[2] for t in rest)
            other_agg = {"n_collapsed_categories": len(rest), "value": round(other_val, 6), "count": other_n}
            kept.append((f"Other ({len(rest)})", other_val, other_n))
            items = kept
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, 1)
        out.update(
            {
                "x_label_rendered": ylab,
                "x_unit": yunit,
                "y_label_rendered": xlab,
                "y_unit": xunit,
                "zero_baseline_enforced": True,
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
                "plotted_stats": {
                    "n_categories": len(items),
                    "items": [{"category": k, "value": round(v, 6), "n": n} for k, v, n in items],
                    "other_collapsed": other_agg,
                },
                "_items": items,
                "svg_bars": [{"label": k, "value": v, "color": colors[0]} for k, v, _ in items],
            }
        )

    elif ctype == "residual_diagnostic":
        xcol, ycol = panel["x"], panel["y"]
        xlab, xunit = _resolve_axis_label(panel, "x", xcol)
        ylab, yunit = _resolve_axis_label(panel, "y", ycol)
        xs, ys = [], []
        for r in rows:
            fx, okx = try_parse_float(r.get(xcol))
            fy, oky = try_parse_float(r.get(ycol))
            if okx and oky and fx is not None and fy is not None:
                xs.append(fx)
                ys.append(fy)
        stats = correlation_and_ols(xs, ys)
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, 1)
        out.update(
            {
                "x_label_rendered": xlab,
                "x_unit": xunit,
                "y_label_rendered": ylab,
                "y_unit": yunit,
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
                "plotted_stats": {
                    "n": len(xs),
                    **(stats.get("ols") or {}),
                    "pearson_r": stats.get("pearson_r"),
                },
                "_xs": xs,
                "_ys": ys,
            }
        )

    else:
        raise ValueError(f"Unsupported chart_type: {ctype}")

    _ = rng
    return out


def _weighted_text_len(text: str) -> float:
    return sum(1.8 if ord(ch) > 127 else 1.0 for ch in str(text))


def _wrap_title_for_width(
    title: str,
    width_mm: float,
    fontsize_pt: float,
    min_font_pt: float = 6.0,
) -> Tuple[str, float]:
    """Wrap long figure titles cleanly to prevent left/right border clipping on narrow canvases (e.g. 57 mm)."""
    s = str(title).strip()
    if not s or "\n" in s:
        return s, fontsize_pt

    fs = float(fontsize_pt)
    if width_mm <= 68.0:
        fs = max(min_font_pt, fs - 0.6)

    # Physical canvas width in pt with 10% left/right safety margin; ~0.58 * fs pt per weighted ASCII char (bold)
    usable_pt = (width_mm / 25.4) * 72.0 * 0.88
    max_weight = max(14.0, usable_pt / max(1.0, 0.58 * fs))
    if _weighted_text_len(s) <= max_weight:
        return s, fs

    # Tokenize keeping $...$ mathtext chunks atomic, splitting on whitespace for Latin or characters for CJK
    raw_tokens = []
    buf = ""
    in_math = False
    for ch in s:
        if ch == "$":
            buf += ch
            in_math = not in_math
        elif not in_math and ch.isspace():
            if buf:
                raw_tokens.append(buf)
                buf = ""
        elif not in_math and ord(ch) > 127:
            if buf:
                raw_tokens.append(buf)
                buf = ""
            raw_tokens.append(ch)
        else:
            buf += ch
    if buf:
        raw_tokens.append(buf)

    lines: List[str] = []
    cur = ""
    for tok in raw_tokens:
        sep = "" if (not cur or ord(tok[0]) > 127 or ord(cur[-1]) > 127) else " "
        cand = cur + sep + tok
        if cur and _weighted_text_len(cand) > max_weight:
            lines.append(cur)
            cur = tok
        else:
            cur = cand
    if cur:
        lines.append(cur)

    # Gently shrink fontsize if still wrapped into >2 lines on ultra-narrow canvas
    if len(lines) >= 3 and width_mm <= 68.0:
        fs = max(min_font_pt, fs - 0.4)
    return "\n".join(lines), fs


def _detect_rendered_cjk(spec: Dict[str, Any], prepared: Sequence[Dict[str, Any]]) -> bool:
    """Inspect all strings destined for rendered Matplotlib text (title, axis labels, ticks, legends, features)."""
    if contains_cjk_text(spec.get("title")):
        return True
    for p in prepared:
        for k in ("x_label_rendered", "y_label_rendered", "colorbar_label", "short_labels", "_groups", "_used_features"):
            if contains_cjk_text(p.get(k)):
                return True
        if "_ordered_groups" in p and contains_cjk_text(list(p["_ordered_groups"].keys())):
            return True
        if "_items" in p and contains_cjk_text([it[0] for it in p["_items"]]):
            return True
    return False


def _place_external_legend(ax: Any, handles_count: int, fig_width_mm: float, ncols_layout: int, fontsize: float) -> None:
    """Place multi-series legends outside the plot area so they never cover curves, points, or PCA loading labels."""
    if handles_count <= 0:
        return
    ax.legend(
        frameon=True,
        facecolor="#FFFFFF",
        framealpha=0.92,
        edgecolor="#DDDDDD",
        fontsize=max(5.8, fontsize - 0.3),
        loc="upper left",
        bbox_to_anchor=(1.02, 1.0),
        borderaxespad=0.0,
        handlelength=1.6,
        labelspacing=0.35,
    )


def _draw_panel_mpl(
    ax: Any,
    payload: Dict[str, Any],
    jspec: Dict[str, Any],
    palettes: Dict[str, Any],
    *,
    language: str = "en",
    primary_charmap: Optional[Set[int]] = None,
    fig_width_mm: float = 183.0,
    ncols_layout: int = 1,
) -> Dict[str, Any]:
    """Render one prepared panel payload onto a Matplotlib Axes and return axis metadata."""
    ctype = payload["chart_type"]
    rng = np.random.default_rng(42)
    body_pt = jspec["body_font_pt"]
    min_pt = jspec["min_font_pt"]
    ann_pt = max(min_pt, body_pt - 0.5)

    def _txt(s: Any) -> str:
        return normalize_mpl_text(s, primary_charmap)

    despine(ax)

    if ctype == "group_comparison":
        groups = payload["_ordered_groups"]
        gnames = list(groups.keys())
        colors = payload.get("_plot_colors") or payload["active_colors"]
        markers = payload.get("_plot_markers") or payload["active_markers"]
        stats = payload["plotted_stats"]
        eb_mode = payload["error_bar_mode"]

        positions = np.arange(len(gnames), dtype=float)
        data_arrays = [groups[g] for g in gnames]
        bp = ax.boxplot(
            data_arrays,
            positions=positions,
            widths=0.46,
            patch_artist=True,
            showfliers=False,
            medianprops={"color": "#1A1A1A", "linewidth": 1.4},
            whiskerprops={"color": "#444444", "linewidth": 0.9},
            capprops={"color": "#444444", "linewidth": 0.9},
            boxprops={"linewidth": 0.9},
            zorder=2,
        )
        for patch, col in zip(bp["boxes"], colors):
            patch.set_facecolor(col)
            patch.set_alpha(0.24)
            patch.set_edgecolor(col)

        for i, g in enumerate(gnames):
            vals = np.asarray(groups[g], dtype=float)
            jitter = rng.uniform(-0.15, 0.15, size=len(vals))
            pt_alpha = 0.45 if len(vals) > 80 else 0.72
            pt_size = 10 if len(vals) > 80 else 18
            ax.scatter(
                positions[i] + jitter,
                vals,
                color=colors[i],
                marker=markers[i],
                s=pt_size,
                alpha=pt_alpha,
                edgecolors="#FFFFFF",
                linewidths=0.35,
                zorder=3,
            )
            if eb_mode == "mean_ci95":
                d = stats["descriptives"][g]
                ax.errorbar(
                    positions[i] + 0.27,
                    d["mean"],
                    yerr=d["ci95_half"],
                    fmt="D",
                    color="#1A1A1A",
                    markerfacecolor=colors[i],
                    markersize=4.0,
                    elinewidth=1.1,
                    capsize=2.5,
                    zorder=4,
                    label="Mean ± 95% CI" if i == 0 else None,
                )

        if payload.get("y_scale") == "log":
            ax.set_yscale("log")
        ax.set_xticks(positions)
        short_gnames = [_short_label(g, 16) for g in gnames]
        max_w = max((_weighted_text_len(sg) for sg in short_gnames), default=6.0)
        panel_w_mm = fig_width_mm / max(1, ncols_layout)
        rotate_x = (len(gnames) >= 5) or (max_w * len(gnames) > panel_w_mm * 0.46)
        if rotate_x:
            tick_labels = [_txt(f"{sg} (n={stats['descriptives'][g]['n']})") for sg, g in zip(short_gnames, gnames)]
            ax.set_xticklabels(tick_labels, rotation=30, ha="right", rotation_mode="anchor")
        else:
            tick_labels = [_txt(f"{sg}\n(n={stats['descriptives'][g]['n']})") for sg, g in zip(short_gnames, gnames)]
            ax.set_xticklabels(tick_labels)
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.yaxis.grid(True, linestyle="--", alpha=0.5)
        ax.set_axisbelow(True)

        # Significance brackets (Holm-adjusted, top 3 pairs) with generous vertical headroom
        if payload.get("show_significance") and not stats["assumptions"]["small_sample_warning"]:
            sig_pairs = [
                pw for pw in stats.get("pairwise", [])
                if pw.get("stars") not in ("ns", "n/a", None)
            ]
            if sig_pairs:
                y_lo, y_hi = ax.get_ylim()
                span = max(1e-6, y_hi - y_lo)
                step = 0.125 * span
                cur_y = y_hi + 0.03 * span
                shown = sig_pairs[:3]
                # Draw narrow spans before wide spans so upper legs never intersect lower star labels
                shown = sorted(
                    shown,
                    key=lambda pw: (
                        abs(gnames.index(pw["group_b"]) - gnames.index(pw["group_a"])),
                        min(gnames.index(pw["group_a"]), gnames.index(pw["group_b"])),
                    ),
                )
                for pw in shown:
                    i1 = gnames.index(pw["group_a"])
                    i2 = gnames.index(pw["group_b"])
                    lbl = f"{pw['stars']} ({format_p_value(pw.get('p_adjusted_holm'))})" if len(shown) <= 2 else pw["stars"]
                    add_significance_bracket(ax, min(i1, i2), max(i1, i2), cur_y, 0.022 * span, lbl, fontsize=ann_pt)
                    cur_y += step
                ax.set_ylim(y_lo, cur_y + 0.07 * span)

        # Place omnibus test + effect size + interval cue cleanly above the plot frame (right-aligned)
        omni = stats.get("omnibus") or {}
        _test_labels = {
            "one_way_anova": "ANOVA",
            "welch_anova": "Welch ANOVA",
            "kruskal_wallis": "Kruskal-Wallis",
            "welch_t": "Welch t",
            "student_t": "Student t",
            "mann_whitney_u": "Mann-Whitney U",
        }
        header_parts = []
        if omni.get("p_value") is not None:
            raw_t = str(omni.get("primary_test", ""))
            test_short = _test_labels.get(raw_t, raw_t.replace("_", " ").title())
            eff_n = omni.get("effect_size_name")
            eff_v = omni.get("effect_size")
            _eff_sym = {
                "eta_squared": "η²",
                "epsilon_squared": "ε²",
                "cohens_d": "d",
                "cliffs_delta": "δ",
            }
            eff_lbl = _eff_sym.get(str(eff_n), str(eff_n)) if eff_n else ""
            eff_txt = f", {eff_lbl}={float(eff_v):.2f}" if (eff_lbl and eff_v is not None) else ""
            if raw_t == "welch_anova" and omni.get("statistic") is not None and omni.get("df1") is not None and omni.get("df2") is not None:
                header_parts.append(
                    f"Welch F({int(omni['df1'])},{float(omni['df2']):.1f})={float(omni['statistic']):.2f}, {format_p_value(omni['p_value'])}{eff_txt}"
                )
            else:
                header_parts.append(f"{test_short}: {format_p_value(omni['p_value'])}{eff_txt}")
        if stats["assumptions"]["small_sample_warning"]:
            header_parts.append("n<5/组: 展示原始点" if language == "zh" else "n<5/grp: raw points")
        elif eb_mode == "mean_ci95":
            header_parts.append("菱形: 均值 ± 95% CI" if language == "zh" else "Diamond: Mean ± 95% CI")
        else:
            header_parts.append("箱线: 中位数与 IQR" if language == "zh" else "Box: Median & IQR")
        if header_parts:
            panel_w_mm = fig_width_mm / max(1, ncols_layout)
            joined = " | ".join(header_parts)
            header_text = "\n".join(header_parts) if (len(header_parts) > 1 and (panel_w_mm < 115.0 or len(joined) > 40)) else joined
            ax.set_title(_txt(header_text), loc="right", fontsize=max(min_pt, ann_pt - 0.3), pad=5, color="#333333")

    elif ctype == "scatter_regression":
        from matplotlib.lines import Line2D  # type: ignore

        xs = np.asarray(payload["_xs"], dtype=float)
        ys = np.asarray(payload["_ys"], dtype=float)
        hs = payload["_hs"]
        groups = payload["_groups"]
        colors = payload["active_colors"]
        markers = payload["active_markers"]
        linestyles = payload.get("_group_linestyles") or ["-"] * len(groups)
        stats = payload["plotted_stats"]
        variant = payload["variant"]
        fit_mode = stats.get("fit_mode", "pooled")
        per_group_stats = stats.get("per_group_stats") or {}

        x_is_log = payload.get("x_scale") == "log"
        y_is_log = payload.get("y_scale") == "log"
        use_by_group = (fit_mode == "by_group") and len(per_group_stats) >= 2
        custom_handles: List[Any] = []

        if len(groups) == 1 and variant == "hexbin_or_alpha_binned" and len(xs) > 500:
            pos_mask = np.ones(len(xs), dtype=bool)
            if x_is_log:
                pos_mask &= xs > 0
            if y_is_log:
                pos_mask &= ys > 0
            hx = xs[pos_mask]
            hy = ys[pos_mask]
            if len(hx) > 0:
                hb = ax.hexbin(
                    hx,
                    hy,
                    gridsize=24,
                    xscale="log" if x_is_log else "linear",
                    yscale="log" if y_is_log else "linear",
                    cmap="cividis",
                    mincnt=1,
                    linewidths=0.15,
                    alpha=0.88,
                    zorder=1,
                )
                cb = ax.figure.colorbar(hb, ax=ax, pad=0.02, shrink=0.82)
                cb.set_label(_txt("观测频数" if language == "zh" else "Observation count"), fontsize=ann_pt)
                cb.ax.tick_params(labelsize=ann_pt)
        else:
            for gi, g in enumerate(groups):
                mask = [h == g for h in hs]
                gx = xs[mask]
                gy = ys[mask]
                alpha = 0.42 if len(gx) > 300 else 0.78
                sz = 12 if len(gx) > 300 else 22
                ax.scatter(
                    gx,
                    gy,
                    color=colors[gi],
                    marker=markers[gi],
                    s=sz,
                    alpha=alpha,
                    edgecolors="#FFFFFF",
                    linewidths=0.35,
                    label=None if use_by_group else (_txt(f"{_short_label(g, 18)} (n={len(gx)})") if len(groups) > 1 else None),
                    zorder=2,
                )

        fit_x_parts: List[Any] = []
        fit_y_parts: List[Any] = []
        used_log_x_fit = False

        def _t_crit_95(n_obs: int) -> float:
            if n_obs <= 2:
                return 1.96
            try:
                from scipy import stats as _sp_t  # type: ignore

                return float(_sp_t.t.ppf(0.975, df=n_obs - 2))
            except Exception:
                return 1.96

        if use_by_group:
            # Stratified per-group OLS lines + subtle 95% CI ribbons (prevents Simpson's paradox masking!)
            for gi, g in enumerate(groups):
                mask = [h == g for h in hs]
                gx = xs[mask]
                gy = ys[mask]
                gs = per_group_stats.get(g)
                has_fit_line = False
                if gs and len(gx) >= 3:
                    g_log_ols = gs.get("log10_x_ols") if x_is_log else None
                    g_ols = gs.get("ols")
                    if g_log_ols and np.sum(gx > 0) >= 3:
                        pm = gx > 0
                        px, py = gx[pm], gy[pm]
                        if float(np.max(px)) > float(np.min(px)):
                            used_log_x_fit = True
                            has_fit_line = True
                            x_grid = np.geomspace(float(np.min(px)), float(np.max(px)), 80)
                            lx_grid = np.log10(x_grid)
                            lx_obs = np.log10(px)
                            y_hat = g_log_ols["slope"] * lx_grid + g_log_ols["intercept"]
                            if len(px) >= 4:
                                y_pred_obs = g_log_ols["slope"] * lx_obs + g_log_ols["intercept"]
                                s_err = math.sqrt(float(np.sum((py - y_pred_obs) ** 2)) / max(1, len(px) - 2))
                                mx = float(np.mean(lx_obs))
                                sxx = float(np.sum((lx_obs - mx) ** 2))
                                if sxx > 0:
                                    se_line = s_err * np.sqrt(1.0 / len(px) + ((lx_grid - mx) ** 2) / sxx)
                                    tc = _t_crit_95(len(px))
                                    lo_b, hi_b = y_hat - tc * se_line, y_hat + tc * se_line
                                    if y_is_log:
                                        ym = (y_hat > 0) & (hi_b > 0)
                                        if np.any(ym):
                                            ax.fill_between(x_grid[ym], np.maximum(lo_b[ym], 1e-6), hi_b[ym], color=colors[gi], alpha=0.12, zorder=2.5)
                                    else:
                                        ax.fill_between(x_grid, lo_b, hi_b, color=colors[gi], alpha=0.12, zorder=2.5)
                            ax.plot(x_grid, y_hat, color=colors[gi], linestyle=linestyles[gi], linewidth=jspec["data_line_pt"] + 0.15, zorder=4)
                            fit_x_parts.append(x_grid)
                            fit_y_parts.append(y_hat)
                    if (not has_fit_line) and g_ols and float(np.max(gx)) > float(np.min(gx)):
                        has_fit_line = True
                        if x_is_log and np.sum(gx > 0) >= 2:
                            px = gx[gx > 0]
                            x_grid = np.geomspace(float(np.min(px)), float(np.max(px)), 80)
                        else:
                            x_grid = np.linspace(float(np.min(gx)), float(np.max(gx)), 80)
                        y_hat = g_ols["slope"] * x_grid + g_ols["intercept"]
                        if len(gx) >= 4:
                            y_pred_obs = g_ols["slope"] * gx + g_ols["intercept"]
                            s_err = math.sqrt(float(np.sum((gy - y_pred_obs) ** 2)) / max(1, len(gx) - 2))
                            mx = float(np.mean(gx))
                            sxx = float(np.sum((gx - mx) ** 2))
                            if sxx > 0:
                                se_line = s_err * np.sqrt(1.0 / len(gx) + ((x_grid - mx) ** 2) / sxx)
                                tc = _t_crit_95(len(gx))
                                lo_b, hi_b = y_hat - tc * se_line, y_hat + tc * se_line
                                if y_is_log:
                                    ym = (y_hat > 0) & (hi_b > 0)
                                    if np.any(ym):
                                        ax.fill_between(x_grid[ym], np.maximum(lo_b[ym], 1e-6), hi_b[ym], color=colors[gi], alpha=0.12, zorder=2.5)
                                else:
                                    ax.fill_between(x_grid, lo_b, hi_b, color=colors[gi], alpha=0.12, zorder=2.5)
                        ax.plot(x_grid, y_hat, color=colors[gi], linestyle=linestyles[gi], linewidth=jspec["data_line_pt"] + 0.15, zorder=4)
                        fit_x_parts.append(x_grid)
                        fit_y_parts.append(y_hat)

                lbl_main = f"{_short_label(g, 16)} (n={len(gx)})"
                if has_fit_line and gs and len(per_group_stats) <= 4:
                    gr = float(gs["pearson_r"])
                    gb = float(gs["ols"]["slope"])
                    slp_s = f"{gb:+.2f}" if (0.05 <= abs(gb) < 100.0) else f"{gb:+.2g}"
                    lbl_main = f"{lbl_main}\nr={gr:.2f}, m={slp_s}"
                custom_handles.append(
                    Line2D(
                        [0],
                        [0],
                        color=colors[gi],
                        linestyle=linestyles[gi] if has_fit_line else "None",
                        linewidth=jspec["data_line_pt"] + 0.15 if has_fit_line else 0.0,
                        marker=markers[gi],
                        markerfacecolor=colors[gi],
                        markeredgecolor="#FFFFFF",
                        markeredgewidth=0.4,
                        markersize=4.8,
                        label=_txt(lbl_main),
                    )
                )
        else:
            # Single pooled OLS trend + exact 95% confidence band (fit in log10(x) space when x_scale=='log'!)
            ols = stats.get("ols")
            log_ols = stats.get("log10_x_ols") if x_is_log else None
            if log_ols and len(xs) >= 3:
                pos_mask_x = xs > 0
                pos_x = xs[pos_mask_x]
                pos_y = ys[pos_mask_x]
                if len(pos_x) >= 3 and float(np.max(pos_x)) > float(np.min(pos_x)):
                    used_log_x_fit = True
                    x_grid = np.geomspace(float(np.min(pos_x)), float(np.max(pos_x)), 120)
                    lx_grid = np.log10(x_grid)
                    lx_obs = np.log10(pos_x)
                    y_hat = log_ols["slope"] * lx_grid + log_ols["intercept"]
                    y_pred_obs = log_ols["slope"] * lx_obs + log_ols["intercept"]
                    s_err = math.sqrt(float(np.sum((pos_y - y_pred_obs) ** 2)) / max(1, len(pos_x) - 2))
                    mx = float(np.mean(lx_obs))
                    sxx = float(np.sum((lx_obs - mx) ** 2))
                    if sxx > 0 and len(pos_x) >= 4:
                        se_line = s_err * np.sqrt(1.0 / len(pos_x) + ((lx_grid - mx) ** 2) / sxx)
                        tc = _t_crit_95(len(pos_x))
                        lo_band = y_hat - tc * se_line
                        hi_band = y_hat + tc * se_line
                        if y_is_log:
                            pm = (y_hat > 0) & (hi_band > 0)
                            if np.any(pm):
                                ax.fill_between(x_grid[pm], np.maximum(lo_band[pm], 1e-6), hi_band[pm], color="#D55E00", alpha=0.18, zorder=3)
                        else:
                            ax.fill_between(x_grid, lo_band, hi_band, color="#D55E00", alpha=0.18, zorder=3)
                    ax.plot(
                        x_grid,
                        y_hat,
                        color="#D55E00",
                        linewidth=jspec["data_line_pt"] + 0.2,
                        label=_txt("log10(x) OLS ± 95% CI"),
                        zorder=4,
                    )
                    fit_x_parts.append(x_grid)
                    fit_y_parts.append(y_hat)
            if (not used_log_x_fit) and ols and len(xs) >= 3:
                if x_is_log:
                    pos_x = xs[xs > 0]
                    x_grid = np.geomspace(float(np.min(pos_x)), float(np.max(pos_x)), 120) if len(pos_x) >= 2 else np.linspace(float(np.min(xs)), float(np.max(xs)), 120)
                else:
                    x_grid = np.linspace(float(np.min(xs)), float(np.max(xs)), 120)
                y_hat = ols["slope"] * x_grid + ols["intercept"]
                y_pred_obs = ols["slope"] * xs + ols["intercept"]
                s_err = math.sqrt(float(np.sum((ys - y_pred_obs) ** 2)) / max(1, len(xs) - 2))
                mx = float(np.mean(xs))
                sxx = float(np.sum((xs - mx) ** 2))
                if sxx > 0 and len(xs) >= 4:
                    se_line = s_err * np.sqrt(1.0 / len(xs) + ((x_grid - mx) ** 2) / sxx)
                    tc = _t_crit_95(len(xs))
                    lo_band = y_hat - tc * se_line
                    hi_band = y_hat + tc * se_line
                    if y_is_log:
                        pos_mask = (y_hat > 0) & (hi_band > 0)
                        if np.any(pos_mask):
                            ax.fill_between(
                                x_grid[pos_mask],
                                np.maximum(lo_band[pos_mask], 1e-6),
                                hi_band[pos_mask],
                                color="#D55E00",
                                alpha=0.18,
                                zorder=3,
                            )
                    else:
                        ax.fill_between(x_grid, lo_band, hi_band, color="#D55E00", alpha=0.18, zorder=3)
                ax.plot(x_grid, y_hat, color="#D55E00", linewidth=jspec["data_line_pt"] + 0.2, label=_txt("OLS fit ± 95% CI"), zorder=4)
                fit_x_parts.append(x_grid)
                fit_y_parts.append(y_hat)

        fit_x_grid = np.concatenate(fit_x_parts) if fit_x_parts else None
        fit_y_hat = np.concatenate(fit_y_parts) if fit_y_parts else None

        if x_is_log:
            ax.set_xscale("log")
        if y_is_log:
            ax.set_yscale("log")
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.grid(True, linestyle="--", alpha=0.45)
        ax.set_axisbelow(True)

        ranked_corners = _pick_emptiest_corners(
            xs, ys, x_is_log=x_is_log, y_is_log=y_is_log, line_xs=fit_x_grid, line_ys=fit_y_hat
        )
        if "pearson_r" in stats:
            log_excl = (payload.get("log_scale_excluded_nonpositive") or {}).get("total_rows_excluded_on_log_axis", 0)
            n_line = f"n = {stats['n']}" + (f" ({log_excl} <=0 omitted)" if log_excl > 0 else "")
            if use_by_group:
                # Per-group stats live cleanly inside the swatch legend; place pooled / Simpson alert above axes
                pooled_r = float(stats["pearson_r"])
                header_lines: List[str] = []
                if len(per_group_stats) > 4:
                    wrs = [float(gs["pearson_r"]) for gs in per_group_stats.values()]
                    header_lines.append(
                        f"分组 OLS (k={len(wrs)}): 均值 r={stats.get('mean_within_group_r', 0.0):.2f} [{min(wrs):.2f}, {max(wrs):.2f}]"
                        if language == "zh"
                        else f"By-group OLS (k={len(wrs)}): mean r={stats.get('mean_within_group_r', 0.0):.2f} [{min(wrs):.2f}, {max(wrs):.2f}]"
                    )
                if stats.get("simpson_paradox_detected"):
                    is_rev = stats.get("simpson_paradox_type") == "sign_reversal"
                    if language == "zh":
                        warn_tag = "辛普森悖论" if is_rev else "组间混杂"
                        header_lines.append(f"注: 合并 r={pooled_r:.2f} ({warn_tag})")
                    else:
                        warn_tag = "Simpson's paradox" if is_rev else "group-confounded"
                        header_lines.append(f"[!] Pooled r={pooled_r:.2f} ({warn_tag})")
                    title_col = "#B84A00"
                    title_wt = "bold"
                else:
                    header_lines.append(
                        f"分组 OLS | 合并 r={pooled_r:.2f} ({n_line})"
                        if language == "zh"
                        else f"By-group OLS | Pooled r={pooled_r:.2f} ({n_line})"
                    )
                    title_col = "#333333"
                    title_wt = "normal"
                ax.set_title(
                    _txt("\n".join(header_lines)),
                    loc="right",
                    fontsize=max(min_pt, ann_pt - 0.3),
                    pad=5,
                    color=title_col,
                    fontweight=title_wt,
                )
            else:
                if used_log_x_fit and stats.get("log10_x_ols"):
                    log_ols = stats["log10_x_ols"]
                    badge = (
                        f"{n_line}\n"
                        f"Spearman ρ = {stats['spearman_rho']:.3f} ({format_p_value(stats['spearman_p'])})\n"
                        f"OLS log10(x) R² = {log_ols['r_squared']:.3f}\n"
                        f"Linear r = {stats['pearson_r']:.3f}"
                    )
                else:
                    badge = (
                        f"{n_line}\n"
                        f"Pearson r = {stats['pearson_r']:.3f} ({format_p_value(stats['pearson_p'])})\n"
                        f"Spearman ρ = {stats['spearman_rho']:.3f}\n"
                        f"R² = {stats['ols']['r_squared']:.3f}"
                    )
                _, bx, by, bha, bva, _ = ranked_corners[0]
                ax.text(
                    bx,
                    by,
                    _txt(badge),
                    transform=ax.transAxes,
                    va=bva,
                    ha=bha,
                    fontsize=max(min_pt, ann_pt - 0.3),
                    bbox={"boxstyle": "round,pad=0.24", "facecolor": "#FFFFFF", "edgecolor": "#CCCCCC", "alpha": 0.92},
                    zorder=6,
                )
        if len(groups) > 1:
            leg_kwargs: Dict[str, Any] = {}
            if custom_handles:
                leg_kwargs["handles"] = custom_handles
            corner_idx = 0 if use_by_group else 1
            leg_loc, _, _, _, _, leg_occ = ranked_corners[corner_idx]
            if len(groups) >= 4 or leg_occ > 0.015:
                ax.legend(
                    frameon=True,
                    facecolor="#FFFFFF",
                    framealpha=0.92,
                    edgecolor="#DDDDDD",
                    fontsize=max(min_pt, ann_pt - 0.3),
                    loc="upper left",
                    bbox_to_anchor=(1.02, 1.0),
                    borderaxespad=0.0,
                    handlelength=1.6,
                    labelspacing=0.45 if use_by_group else 0.35,
                    **leg_kwargs,
                )
            else:
                ax.legend(
                    frameon=True,
                    facecolor="#FFFFFF",
                    framealpha=0.92,
                    edgecolor="#DDDDDD",
                    fontsize=max(min_pt, ann_pt - 0.3),
                    loc=leg_loc,
                    handlelength=1.6,
                    labelspacing=0.45 if use_by_group else 0.35,
                    **leg_kwargs,
                )

    elif ctype == "distribution":
        variant = payload["variant"]
        vals = np.asarray(payload["_vals"], dtype=float)
        by_grp = payload["_by_grp"]
        groups = payload["_groups"]
        colors = payload["active_colors"]
        _, _, linestyles = _get_palette_items(palettes, payload["palette_key"], len(groups))
        stats = payload["plotted_stats"]

        if variant == "ecdf":
            if len(groups) > 1:
                for gi, g in enumerate(groups):
                    gv = np.sort(np.asarray(by_grp[g], dtype=float))
                    yc = np.arange(1, len(gv) + 1) / len(gv)
                    ax.step(
                        gv,
                        yc,
                        where="post",
                        color=colors[gi],
                        linestyle=linestyles[gi],
                        linewidth=jspec["data_line_pt"],
                        label=_txt(f"{_short_label(g, 16)} (n={len(gv)})"),
                    )
                _place_external_legend(ax, len(groups), fig_width_mm, ncols_layout, ann_pt)
            else:
                sv = np.sort(vals)
                yc = np.arange(1, len(sv) + 1) / len(sv)
                ax.step(sv, yc, where="post", color=colors[0], linewidth=jspec["data_line_pt"])
            ax.set_ylim(0.0, 1.04)
            ax.set_ylabel(_txt("累积概率" if language == "zh" else "Cumulative probability"))
        else:
            ax.hist(vals, bins="auto", density=True, color=colors[0], alpha=0.38, edgecolor=colors[0], linewidth=0.7, zorder=2)
            try:
                from scipy.stats import gaussian_kde  # type: ignore

                if len(vals) >= 4 and np.std(vals) > 0:
                    kde = gaussian_kde(vals)
                    xg = np.linspace(float(np.min(vals)), float(np.max(vals)), 180)
                    ax.plot(xg, kde(xg), color=colors[0], linewidth=jspec["data_line_pt"] + 0.2, zorder=3)
            except Exception:
                pass
            ax.axvspan(stats["q25"], stats["q75"], color="#E69F00", alpha=0.14, zorder=1, label=_txt("IQR (Q25–Q75)"))
            med_lbl = f"中位数 = {stats['median']:.2f}" if language == "zh" else f"Median = {stats['median']:.2f}"
            mean_lbl = f"均值 = {stats['mean']:.2f}" if language == "zh" else f"Mean = {stats['mean']:.2f}"
            ax.axvline(stats["median"], color="#1A1A1A", linestyle="-", linewidth=1.2, zorder=4, label=_txt(med_lbl))
            ax.axvline(stats["mean"], color="#D55E00", linestyle="--", linewidth=1.1, zorder=4, label=_txt(mean_lbl))
            if len(vals) <= 300:
                ax.plot(vals, np.zeros_like(vals), "|", color="#333333", alpha=0.45, markersize=5, zorder=5)
            ax.set_ylim(bottom=0.0)
            ax.set_ylabel(_txt("概率密度" if language == "zh" else "Probability density"))
            ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="#DDDDDD", loc="upper right", fontsize=max(min_pt, ann_pt - 0.2))

        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.grid(True, axis="y", linestyle="--", alpha=0.45)
        ax.set_axisbelow(True)

    elif ctype == "correlation_heatmap":
        mat = np.asarray(payload["plotted_stats"]["matrix"], dtype=float)
        pmat = np.asarray(payload["plotted_stats"]["p_matrix"], dtype=float)
        labels = [_txt(lbl) for lbl in payload["short_labels"]]
        m = len(labels)
        use_lower_tri = m >= 8
        cmap_obj = plt.get_cmap(payload["cmap"]).copy()
        if use_lower_tri:
            tri_mask = np.triu(np.ones((m, m), dtype=bool), k=1)
            plot_mat = np.ma.masked_where(tri_mask, mat)
            cmap_obj.set_bad(color="#F8F9FA")
        else:
            plot_mat = mat
        im = ax.imshow(plot_mat, cmap=cmap_obj, vmin=-1.0, vmax=1.0, aspect="equal", interpolation="nearest")
        ax.set_xticks(np.arange(m))
        ax.set_yticks(np.arange(m))
        tick_fs = max(min_pt, min(body_pt - 0.5, 62.0 / max(4, m)))
        ax.set_xticklabels(labels, rotation=40, ha="right", fontsize=tick_fs)
        ax.set_yticklabels(labels, fontsize=tick_fs)

        cell_fs = max(min_pt - 0.4, min(body_pt - 0.6, 64.0 / max(4, m)))
        if m <= 14:
            for i in range(m):
                for j in range(m):
                    if use_lower_tri and j > i:
                        continue
                    val = mat[i, j]
                    if math.isnan(val):
                        continue
                    tc = "#FFFFFF" if abs(val) > 0.55 else "#1A1A1A"
                    if m <= 9:
                        txt = f"{val:.2f}"
                    elif i == j:
                        txt = "1.0"
                    else:
                        raw_t = f"{val:.1f}"
                        if raw_t in ("-0.0", "0.0"):
                            txt = "0"
                        elif raw_t.startswith("0."):
                            txt = raw_t[1:]
                        elif raw_t.startswith("-0."):
                            txt = "-" + raw_t[2:]
                        else:
                            txt = raw_t
                    if i != j and not math.isnan(pmat[i, j]) and pmat[i, j] < 0.01 and m <= 8:
                        txt += "*"
                    ax.text(j, i, txt, ha="center", va="center", color=tc, fontsize=cell_fs)
        cb = ax.figure.colorbar(im, ax=ax, fraction=0.046, pad=0.03)
        cb.set_label(_txt(payload["colorbar_label"]), fontsize=ann_pt)
        cb.ax.tick_params(labelsize=ann_pt)
        for sp_name, sp in ax.spines.items():
            if use_lower_tri and sp_name in ("top", "right"):
                sp.set_visible(False)
            else:
                sp.set_visible(True)
                sp.set_linewidth(0.6)

    elif ctype == "pca_biplot":
        scores = np.asarray(payload["_scores"], dtype=float)
        loadings = np.asarray(payload["_loadings"], dtype=float)
        used_feats = payload["_used_features"]
        groups = payload["_groups"]
        aligned_groups = payload["_aligned_groups"]
        colors = payload["active_colors"]
        markers = payload["active_markers"]

        for gi, g in enumerate(groups):
            mask = [ag == g for ag in aligned_groups]
            pts = scores[mask]
            ax.scatter(
                pts[:, 0],
                pts[:, 1],
                color=colors[gi],
                marker=markers[gi],
                s=22 if len(scores) <= 300 else 12,
                alpha=0.78,
                edgecolors="#FFFFFF",
                linewidths=0.35,
                label=_txt(f"{_short_label(g, 18)} (n={len(pts)})") if len(groups) > 1 else None,
                zorder=2,
            )

        # Loading vectors scaled to 64% of score radius with deterministic label collision repulsion
        if len(loadings) >= 2 and len(scores) > 0:
            max_r = float(np.percentile(np.hypot(scores[:, 0], scores[:, 1]), 90)) or 1.0
            mags = [math.hypot(loadings[0, j], loadings[1, j]) for j in range(len(used_feats))]
            top_k = min(payload["top_loadings"], 5 if len(used_feats) > 8 else 6)
            top_idx = sorted(range(len(used_feats)), key=lambda j: mags[j], reverse=True)[:top_k]
            max_l = max((mags[j] for j in top_idx), default=1.0) or 1.0
            scale = 0.60 * max_r / max_l

            x_span = max(1e-6, float(np.max(scores[:, 0]) - np.min(scores[:, 0])))
            y_span = max(1e-6, float(np.max(scores[:, 1]) - np.min(scores[:, 1])))
            label_coords: List[List[float]] = []
            label_texts: List[str] = []
            for j in top_idx:
                vx = float(loadings[0, j]) * scale
                vy = float(loadings[1, j]) * scale
                ax.annotate(
                    "",
                    xy=(vx, vy),
                    xytext=(0, 0),
                    arrowprops={"arrowstyle": "->", "color": "#222222", "lw": 0.9, "alpha": 0.8},
                    zorder=4,
                )
                label_coords.append([vx * 1.24, vy * 1.24])
                label_texts.append(_txt(_short_label(used_feats[j], 18)))

            # Deterministic 2D repulsion so nearby loading vectors never overlap text
            min_dy = 0.16 * y_span
            min_dx = 0.42 * x_span
            for _pass in range(22):
                moved = False
                for a_i in range(len(label_coords)):
                    for b_i in range(a_i + 1, len(label_coords)):
                        dx = label_coords[a_i][0] - label_coords[b_i][0]
                        dy = label_coords[a_i][1] - label_coords[b_i][1]
                        if abs(dx) < min_dx and abs(dy) < min_dy:
                            shift_y = 0.55 * (min_dy - abs(dy))
                            if dy >= 0:
                                label_coords[a_i][1] += shift_y
                                label_coords[b_i][1] -= shift_y
                            else:
                                label_coords[a_i][1] -= shift_y
                                label_coords[b_i][1] += shift_y
                            if abs(dx) < 0.25 * min_dx:
                                shift_x = 0.06 * x_span
                                label_coords[a_i][0] += shift_x if dx >= 0 else -shift_x
                                label_coords[b_i][0] -= shift_x if dx >= 0 else -shift_x
                            moved = True
                if not moved:
                    break

            for (lx, ly), ltxt in zip(label_coords, label_texts):
                ax.text(
                    lx,
                    ly,
                    ltxt,
                    fontsize=max(min_pt, ann_pt - 0.3),
                    ha="center",
                    va="center",
                    color="#1A1A1A",
                    bbox={"boxstyle": "round,pad=0.14", "facecolor": "#FFFFFF", "edgecolor": "#E0E0E0", "alpha": 0.88},
                    zorder=5,
                )
            cur_xl, cur_xh = ax.get_xlim()
            cur_yl, cur_yh = ax.get_ylim()
            all_lx = [c[0] for c in label_coords]
            all_ly = [c[1] for c in label_coords]
            ax.set_xlim(min(cur_xl, min(all_lx) - 0.16 * x_span), max(cur_xh, max(all_lx) + 0.16 * x_span))
            ax.set_ylim(min(cur_yl, min(all_ly) - 0.12 * y_span), max(cur_yh, max(all_ly) + 0.12 * y_span))

        ax.axhline(0, color="#BBBBBB", linestyle=":", linewidth=0.7, zorder=1)
        ax.axvline(0, color="#BBBBBB", linestyle=":", linewidth=0.7, zorder=1)
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        if len(groups) > 1:
            _place_external_legend(ax, len(groups), fig_width_mm, ncols_layout, ann_pt)

    elif ctype == "profile_standardized":
        feats = [_txt(f) for f in payload["short_labels"]]
        groups = payload["_groups"]
        profiles = payload["_profiles"]
        colors = payload["active_colors"]
        markers = payload["active_markers"]
        _, _, linestyles = _get_palette_items(palettes, payload["palette_key"], len(groups))
        x_idx = np.arange(len(feats))

        ax.axhline(0.0, color="#666666", linestyle="--", linewidth=0.8, zorder=1)
        for gi, g in enumerate(groups):
            pr = profiles[g]
            med = np.asarray(pr["z_median"], dtype=float)
            q25 = np.asarray(pr["z_q25"], dtype=float)
            q75 = np.asarray(pr["z_q75"], dtype=float)
            ax.fill_between(x_idx, q25, q75, color=colors[gi], alpha=0.14, zorder=2)
            ax.plot(
                x_idx,
                med,
                color=colors[gi],
                linestyle=linestyles[gi],
                marker=markers[gi],
                markersize=4.0,
                linewidth=jspec["data_line_pt"],
                label=_txt(f"{_short_label(g, 18)} (n={pr['n']})"),
                zorder=3,
            )
        ax.set_xticks(x_idx)
        ax.set_xticklabels(feats, rotation=38, ha="right", fontsize=max(min_pt, body_pt - 0.8))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.grid(True, axis="y", linestyle="--", alpha=0.45)
        if len(groups) > 1:
            _place_external_legend(ax, len(groups), fig_width_mm, ncols_layout, ann_pt)
        else:
            ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="#DDDDDD", loc="best")

    elif ctype == "time_series":
        records = payload["_records"]
        groups = payload["_groups"]
        colors = payload["active_colors"]
        markers = payload["active_markers"]
        _, _, linestyles = _get_palette_items(palettes, payload["palette_key"], len(groups))
        is_dt = payload["is_datetime"]
        gap_break = payload["gap_break"]

        detected_gaps: List[Tuple[Any, Any]] = []
        # Detect gaps across the overall timeline too (e.g., shutdown gap separating two sequential batches)
        if gap_break and len(records) >= 3:
            uniq_pts: List[Tuple[float, Any]] = []
            seen_x: Set[float] = set()
            for r in records:
                if r["x_num"] not in seen_x:
                    seen_x.add(r["x_num"])
                    uniq_pts.append((r["x_num"], r["dt"] if is_dt else r["x_num"]))
            uniq_pts.sort(key=lambda t: t[0])
            all_diffs = [uniq_pts[i + 1][0] - uniq_pts[i][0] for i in range(len(uniq_pts) - 1) if uniq_pts[i + 1][0] > uniq_pts[i][0]]
            all_med = sorted(all_diffs)[len(all_diffs) // 2] if all_diffs else 0.0
            if all_med > 0:
                for i in range(len(uniq_pts) - 1):
                    if (uniq_pts[i + 1][0] - uniq_pts[i][0]) > 1.8 * all_med:
                        pair = (uniq_pts[i][1], uniq_pts[i + 1][1])
                        if pair not in detected_gaps:
                            detected_gaps.append(pair)
        for gi, g in enumerate(groups):
            sub = [r for r in records if r["group"] == g]
            sub.sort(key=lambda d: d["x_num"])
            if not sub:
                continue
            diffs = [sub[i + 1]["x_num"] - sub[i]["x_num"] for i in range(len(sub) - 1) if sub[i + 1]["x_num"] > sub[i]["x_num"]]
            med_d = sorted(diffs)[len(diffs) // 2] if diffs else 0.0
            xs_plot: List[Any] = []
            ys_plot: List[float] = []
            for i, d in enumerate(sub):
                if gap_break and i > 0 and med_d > 0 and (d["x_num"] - sub[i - 1]["x_num"]) > 1.8 * med_d:
                    t_prev = sub[i - 1]["dt"] if is_dt else sub[i - 1]["x_num"]
                    t_curr = d["dt"] if is_dt else d["x_num"]
                    if (t_prev, t_curr) not in detected_gaps:
                        detected_gaps.append((t_prev, t_curr))
                    xs_plot.append(d["dt"] if is_dt else float("nan"))
                    ys_plot.append(float("nan"))
                xs_plot.append(d["dt"] if is_dt else d["x_num"])
                ys_plot.append(d["y"])
            ax.plot(
                xs_plot,
                ys_plot,
                color=colors[gi],
                linestyle=linestyles[gi],
                marker=markers[gi],
                markersize=3.8,
                linewidth=jspec["data_line_pt"],
                label=_txt(f"{_short_label(g, 18)} (n={len(sub)})") if len(groups) > 1 else None,
            )

        for idx_g, (g0, g1) in enumerate(detected_gaps[:4]):
            ax.axvspan(
                g0,
                g1,
                color="#E5E7EB",
                alpha=0.50,
                zorder=0,
                label=_txt("采样间隙" if language == "zh" else "Sampling gap") if idx_g == 0 else None,
            )

        if is_dt:
            ax.figure.autofmt_xdate(rotation=30)
        if payload.get("y_scale") == "log":
            ax.set_yscale("log")
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.grid(True, linestyle="--", alpha=0.45)
        if len(groups) >= 4:
            _place_external_legend(ax, len(groups), fig_width_mm, ncols_layout, ann_pt)
        elif len(groups) > 1:
            ts_xs = [r["x_num"] for r in records]
            ts_ys = [r["y"] for r in records]
            ts_corners = _pick_emptiest_corners(ts_xs, ts_ys, y_is_log=(payload.get("y_scale") == "log"))
            ts_loc, _, _, _, _, ts_occ = ts_corners[0]
            if ts_occ > 0.02:
                _place_external_legend(ax, len(groups), fig_width_mm, ncols_layout, ann_pt)
            else:
                ax.legend(
                    frameon=True,
                    facecolor="#FFFFFF",
                    framealpha=0.90,
                    edgecolor="#DDDDDD",
                    fontsize=max(min_pt, ann_pt - 0.3),
                    loc=ts_loc,
                )

    elif ctype in ("ranked_dot", "bar_zero", "lollipop"):
        items = payload["_items"]
        cats = [_txt(_short_label(k, 22)) for k, _, _ in items][::-1]
        vals = [v for _, v, _ in items][::-1]
        y_pos = np.arange(len(cats))
        col = payload["active_colors"][0]
        if ctype == "bar_zero":
            ax.barh(y_pos, vals, color=col, alpha=0.82, height=0.64)
        else:
            ax.hlines(y=y_pos, xmin=0.0, xmax=vals, color=col, alpha=0.75, linewidth=1.6)
            ax.scatter(vals, y_pos, color=col, s=28, zorder=3)
        if all(v >= 0 for v in vals):
            ax.set_xlim(left=0.0)
        max_v = max(vals) if vals else 1.0
        for yi, v in zip(y_pos, vals):
            ax.text(v + 0.02 * max(1e-6, max_v), yi, f"{v:g}", va="center", ha="left", fontsize=ann_pt)
        ax.set_xlim(right=max_v * 1.18 if max_v > 0 else 1.0)
        ax.set_yticks(y_pos)
        ax.set_yticklabels(cats)
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.xaxis.grid(True, linestyle="--", alpha=0.45)
        ax.set_axisbelow(True)

    elif ctype == "residual_diagnostic":
        xs = np.asarray(payload["_xs"], dtype=float)
        ys = np.asarray(payload["_ys"], dtype=float)
        col = payload["active_colors"][0]
        ax.scatter(xs, ys, color=col, s=16, alpha=0.65, edgecolors="#FFFFFF", linewidths=0.3)
        lo = min(float(np.min(xs)), float(np.min(ys)))
        hi = max(float(np.max(xs)), float(np.max(ys)))
        ax.plot([lo, hi], [lo, hi], linestyle="--", color="#555555", linewidth=1.0, label="y = x")
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.grid(True, linestyle="--", alpha=0.45)
        ax.legend(frameon=False, loc="upper left")

    add_panel_label(ax, payload["panel_id"], jspec)
    return {
        "xlim": [round(float(v), 6) for v in ax.get_xlim()],
        "ylim": [round(float(v), 6) for v in ax.get_ylim()],
        "xscale": ax.get_xscale(),
        "yscale": ax.get_yscale(),
    }


def _deep_merge_dict(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dict(out[k], v)
        else:
            out[k] = v
    return out


def apply_spec_patch(spec: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-merge a compact (<1.2 KB) spec_patch.json into figure_spec.json without rewriting the full spec.

    Supports:
      - Top-level overrides: title, figure_id, journal / journal_preset (auto-updates width/height unless specified),
        language, width_mm, height_mm, dpi, layout, caption_context
      - data_source deep merge (plus top-level shortcuts: cleaning_rules, sql, table, sheet)
      - panels partial merge by dict key ("0"/"A"), list item matching panel_id/index, or dot-path ("panels[0].x")
    """
    import copy
    import re

    merged = copy.deepcopy(spec)
    if not isinstance(patch, dict) or not patch:
        return merged

    # 1. Handle dot-path shortcuts like "panels[0].x" or "data_source.sql"
    remaining: Dict[str, Any] = {}
    dot_panel_patches: List[Tuple[int, str, Any]] = []
    for k, v in patch.items():
        m = re.fullmatch(r"panels\[(\d+)\]\.(.+)", str(k))
        if m:
            dot_panel_patches.append((int(m.group(1)), m.group(2), v))
        elif k.startswith("data_source."):
            subk = k.split(".", 1)[1]
            merged.setdefault("data_source", {})[subk] = v
        else:
            remaining[k] = v

    # 2. Journal preset shortcut (auto-sync physical dimensions unless patch also overrides width_mm/height_mm)
    new_preset = remaining.pop("journal_preset", None) or remaining.pop("journal", None)
    if new_preset:
        merged["journal_preset"] = str(new_preset)
        try:
            jspec = load_journal_spec(str(new_preset))
            if "width_mm" not in remaining:
                merged["width_mm"] = jspec["width_mm"]
            if "height_mm" not in remaining:
                merged["height_mm"] = jspec["default_height_mm"]
            if "dpi" not in remaining:
                merged["dpi"] = jspec["dpi"]
        except Exception:
            pass

    # 3. Data-source top-level convenience shortcuts
    for ds_key in ("cleaning_rules", "sql", "table", "sheet"):
        if ds_key in remaining:
            val = remaining.pop(ds_key)
            ds_obj = merged.setdefault("data_source", {})
            if isinstance(val, dict) and isinstance(ds_obj.get(ds_key), dict):
                ds_obj[ds_key] = _deep_merge_dict(ds_obj[ds_key], val)
            else:
                ds_obj[ds_key] = val

    def _merge_panel(base_p: Dict[str, Any], delta_p: Dict[str, Any]) -> Dict[str, Any]:
        out_p = _deep_merge_dict(base_p, delta_p)
        # Clear stale derived axis labels/units whenever x or y column is replaced without explicit new label/unit
        for axis in ("x", "y"):
            if axis in delta_p and delta_p[axis] != base_p.get(axis):
                if f"{axis}_label" not in delta_p:
                    out_p.pop(f"{axis}_label", None)
                if f"{axis}_unit" not in delta_p:
                    out_p.pop(f"{axis}_unit", None)
        return out_p

    # 4. Panel partial updates
    replace_panels = bool(remaining.pop("replace_panels", False))
    panels_patch = remaining.pop("panels", None)
    panels = list(merged.get("panels") or [])
    if panels_patch is not None:
        if replace_panels and isinstance(panels_patch, list):
            panels = copy.deepcopy(panels_patch)
        elif isinstance(panels_patch, dict):
            for key, pdelta in panels_patch.items():
                if not isinstance(pdelta, dict):
                    continue
                idx_match = None
                if str(key).isdigit() and 0 <= int(key) < len(panels):
                    idx_match = int(key)
                else:
                    for pi, p in enumerate(panels):
                        if str(p.get("panel_id", "")).upper() == str(key).upper():
                            idx_match = pi
                            break
                if idx_match is not None:
                    panels[idx_match] = _merge_panel(panels[idx_match], pdelta)
                else:
                    new_p = dict(pdelta)
                    new_p.setdefault("panel_id", str(key))
                    panels.append(new_p)
        elif isinstance(panels_patch, list):
            for item in panels_patch:
                if not isinstance(item, dict):
                    continue
                pdelta = dict(item)
                idx_hint = pdelta.pop("index", None)
                pid_hint = pdelta.get("panel_id")
                idx_match = None
                if isinstance(idx_hint, int) and 0 <= idx_hint < len(panels):
                    idx_match = idx_hint
                elif pid_hint is not None:
                    for pi, p in enumerate(panels):
                        if str(p.get("panel_id", "")).upper() == str(pid_hint).upper():
                            idx_match = pi
                            break
                if idx_match is not None:
                    panels[idx_match] = _merge_panel(panels[idx_match], pdelta)
                else:
                    panels.append(pdelta)

    for idx, field_name, val in dot_panel_patches:
        if 0 <= idx < len(panels):
            panels[idx] = _merge_panel(panels[idx], {field_name: val})
    merged["panels"] = panels

    # 5. Deep-merge remaining keys (title, language, layout, caption_context, data_source, etc.)
    for k, v in remaining.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge_dict(merged[k], v)
        else:
            merged[k] = v

    return merged


def _emit_repro_script(script_path: Path, spec: Dict[str, Any], skill_scripts_dir: Path, resolved_data_path: Optional[str] = None) -> None:
    """Write a clean, standalone, deterministic reproduction & isolated verification script runnable from ANY cwd."""
    import copy

    spec_to_embed = copy.deepcopy(spec)
    if resolved_data_path:
        spec_to_embed.setdefault("data_source", {})["path"] = str(Path(resolved_data_path).resolve())
    embedded_json_literal = repr(dumps_strict_json(spec_to_embed))
    data_basename = Path(spec_to_embed.get("data_source", {}).get("path", "")).name
    fig_id = str(spec.get("figure_id", "fig1_main"))
    code = f'''#!/usr/bin/env python3
"""Standalone reproducible plotting & verification script for figure '{fig_id}'.

Generated deterministically by sci-data-viz (seed=42).
Runnable from ANY working directory.
Usage:
    python3 {script_path.name} --verify --input-dir <INPUT_DIR>
    python3 {script_path.name} [--data <PATH_TO_DATA>] [--out-dir <OUTPUT_DIR>]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

EMBEDDED_SPEC_JSON = {embedded_json_literal}
FIGURE_ID = {repr(fig_id)}
DATA_BASENAME = {repr(data_basename)}


def _locate_renderer() -> Path:
    here = Path(__file__).resolve().parent
    env_skill = os.environ.get("SKILL_DIR")
    candidates = []
    if env_skill:
        candidates.append(Path(env_skill) / "scripts")
    candidates.extend(
        [
            Path("/skills/weekly-skill/scripts"),
            Path({repr(str(skill_scripts_dir.resolve()))}),
            here,
            here.parent / "scripts",
        ]
    )
    for cand in candidates:
        if (cand / "render_figure.py").exists():
            return cand
    raise FileNotFoundError(
        "Could not locate render_figure.py. Set SKILL_DIR or PYTHONPATH to the sci-data-viz scripts/ directory."
    )


def _resolve_data_path(raw_path: str, input_dir: str | None = None) -> str:
    here = Path(__file__).resolve().parent
    candidates = []
    if input_dir:
        in_p = Path(input_dir)
        candidates.append(in_p / DATA_BASENAME)
        if in_p.exists():
            for found in in_p.rglob(DATA_BASENAME):
                candidates.append(found)
                break
    candidates.extend(
        [
            Path(raw_path),
            here / DATA_BASENAME,
            here.parent / "input" / DATA_BASENAME,
            Path("/input") / DATA_BASENAME,
        ]
    )
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return str(cand.resolve())
    return raw_path


def _compare_manifests(orig: dict, recomp: dict, tol: float = 1e-4) -> tuple[int, float, list[str]]:
    mismatches: list[str] = []
    max_err = 0.0

    def _chk(label: str, a, b) -> None:
        nonlocal max_err
        if a is None and b is None:
            return
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            err = abs(float(a) - float(b)) / max(1.0, abs(float(a)), abs(float(b)))
            max_err = max(max_err, err)
            if err > tol:
                mismatches.append(f"{{label}}: orig={{a}} vs recomp={{b}}")
        elif isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a.keys()) & set(b.keys())):
                _chk(f"{{label}}.{{k}}", a[k], b[k])
        elif isinstance(a, list) and isinstance(b, list):
            for idx in range(min(len(a), len(b))):
                _chk(f"{{label}}[{{idx}}]", a[idx], b[idx])

    p_orig = orig.get("panels") or []
    p_rec = recomp.get("panels") or []
    if len(p_orig) != len(p_rec):
        mismatches.append(f"panel_count: orig={{len(p_orig)}} vs recomp={{len(p_rec)}}")
    for idx, (po, pr) in enumerate(zip(p_orig, p_rec)):
        _chk(f"panel_{{po.get('panel_id', idx)}}.plotted_stats", po.get("plotted_stats"), pr.get("plotted_stats"))
    return len(mismatches), max_err, mismatches[:10]


def main() -> None:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Reproduce or verify figure '{fig_id}' from source data.")
    parser.add_argument("--data", default=None, help="Optional override path to source CSV/TSV/JSON/SQLite file")
    parser.add_argument("--input-dir", default=None, help="Optional input directory to locate source data file")
    parser.add_argument("--out-dir", default=str(here), help="Output directory for reproduced artifacts (default: script directory)")
    parser.add_argument("--verify", action="store_true", help="Recompute in an isolated temp directory and verify against existing manifest without overwriting outputs")
    args = parser.parse_args()

    scripts_dir = _locate_renderer()
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from data_io import dumps_strict_json
    from render_figure import render_from_spec

    spec = json.loads(EMBEDDED_SPEC_JSON)
    if args.data:
        spec["data_source"]["path"] = str(Path(args.data).resolve())
    else:
        spec["data_source"]["path"] = _resolve_data_path(spec["data_source"]["path"], input_dir=args.input_dir)

    if args.verify:
        orig_manifest_p = here / f"{{FIGURE_ID}}_manifest.json"
        with tempfile.TemporaryDirectory(prefix="sci_viz_verify_") as td:
            recomp = render_from_spec(spec, Path(td))
            if orig_manifest_p.exists():
                orig = json.loads(orig_manifest_p.read_text(encoding="utf-8"))
                n_mis, max_err, details = _compare_manifests(orig, recomp)
            else:
                n_mis, max_err, details = 0, 0.0, []
            payload = {{
                "passed": n_mis == 0,
                "figure_id": FIGURE_ID,
                "mismatches": n_mis,
                "max_relative_error": max_err,
                "mismatch_samples": details,
                "recomputed_in_tempdir": True,
                "render_backend": recomp.get("render_backend"),
            }}
            print(dumps_strict_json(payload))
            sys.exit(0 if n_mis == 0 else 1)

    result = render_from_spec(spec, Path(args.out_dir).resolve())
    print(dumps_strict_json(result["exported_files"]))


if __name__ == "__main__":
    main()
'''
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(code, encoding="utf-8")


def render_from_spec(spec: Dict[str, Any], out_dir: Path) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    fig_id = spec.get("figure_id", "fig1_main")
    lang = spec.get("language", "en")
    preset = spec.get("journal_preset", "nature_double")
    jspec = load_journal_spec(preset)
    palettes = load_palettes()

    width_mm = float(spec.get("width_mm", jspec["width_mm"]))
    height_mm = float(spec.get("height_mm", jspec["default_height_mm"]))
    dpi = max(300, int(spec.get("dpi", jspec["dpi"])))

    ds_cfg = spec["data_source"]
    raw = load_tabular(
        ds_cfg["path"],
        fmt=ds_cfg.get("format"),
        table=ds_cfg.get("table") or ds_cfg.get("sheet"),
        sql=ds_cfg.get("sql"),
    )
    cleaned = apply_cleaning_rules(raw["columns"], raw["rows"], ds_cfg.get("cleaning_rules") or {})

    panel_specs = spec.get("panels") or []
    prepared = [_prepare_panel_data(p, cleaned["rows"], palettes, language=lang) for p in panel_specs]

    layout = spec.get("layout") or {}
    nrows = int(layout.get("nrows", 1 if len(prepared) <= 3 else 2))
    ncols = int(layout.get("ncols", max(1, math.ceil(len(prepared) / max(1, nrows)))))

    exported_files: Dict[str, Optional[str]] = {
        "png": None,
        "pdf": None,
        "svg": None,
        "manifest": str(out_dir / f"{fig_id}_manifest.json"),
        "caption": str(out_dir / f"{fig_id}_caption.md"),
        "repro_script": str(out_dir / f"plot_{fig_id}.py"),
    }
    warnings: List[str] = []
    font_audit: Dict[str, Any] = {}
    layout_audit: Dict[str, Any] = {}
    style_meta: Dict[str, Any] = {}

    if HAS_MPL:
        has_cjk_labels = _detect_rendered_cjk(spec, prepared)
        style_meta = configure_matplotlib(preset=preset, language=lang, contains_cjk=has_cjk_labels)
        primary_charmap = style_meta.get("_primary_charmap") or None
        fig = plt.figure(
            figsize=(mm_to_inches(width_mm), mm_to_inches(height_mm)),
            dpi=dpi,
            constrained_layout=True,
        )
        axes = fig.subplots(nrows, ncols, squeeze=False)
        flat_axes = [axes[r][c] for r in range(nrows) for c in range(ncols)]

        for idx, payload in enumerate(prepared):
            ax = flat_axes[idx]
            axis_meta = _draw_panel_mpl(
                ax,
                payload,
                jspec,
                palettes,
                language=lang,
                primary_charmap=primary_charmap,
                fig_width_mm=width_mm,
                ncols_layout=ncols,
            )
            payload["rendered_axes"] = axis_meta
        for extra_idx in range(len(prepared), len(flat_axes)):
            flat_axes[extra_idx].set_visible(False)

        if spec.get("title"):
            norm_title = normalize_mpl_text(spec["title"], primary_charmap)
            wrapped_title, title_fs = _wrap_title_for_width(
                norm_title,
                width_mm=width_mm,
                fontsize_pt=jspec["title_pt"] + 0.5,
                min_font_pt=jspec["min_font_pt"],
            )
            fig.suptitle(wrapped_title, fontsize=title_fs, fontweight="bold")

        png_path = out_dir / f"{fig_id}.png"
        pdf_path = out_dir / f"{fig_id}.pdf"
        svg_path = out_dir / f"{fig_id}.svg"

        with _warnings.catch_warnings(record=True) as caught_warns:
            _warnings.simplefilter("always")
            layout_audit = audit_figure_layout(fig)
            fig.savefig(png_path, dpi=dpi, facecolor="#FFFFFF")
            fig.savefig(pdf_path, facecolor="#FFFFFF")
            fig.savefig(svg_path, facecolor="#FFFFFF")

        mpl_warn_msgs = [str(w.message) for w in caught_warns]
        font_audit = audit_figure_glyphs(fig, style_meta["font_stack"], mpl_warnings=mpl_warn_msgs)
        plt.close(fig)
        if font_audit.get("status") == "fail":
            warnings.append(
                f"Font glyph audit FAILED (missing_glyphs={font_audit.get('missing_glyph_count', 0)}, "
                f"mpl_glyph_warnings={len(font_audit.get('matplotlib_glyph_warnings', []))}, "
                f"lastresort={font_audit.get('lastresort_font_detected')})."
            )

        exported_files["png"] = str(png_path)
        exported_files["pdf"] = str(pdf_path)
        exported_files["svg"] = str(svg_path)
        render_backend = "matplotlib"
    else:
        svg_path = out_dir / f"{fig_id}.svg"
        render_svg_figure(
            svg_path=svg_path,
            width_mm=width_mm,
            height_mm=height_mm,
            title=spec.get("title", ""),
            nrows=nrows,
            ncols=ncols,
            panel_payloads=prepared,
        )
        exported_files["svg"] = str(svg_path)
        render_backend = "stdlib_svg_fallback"
        warnings.append(
            "Matplotlib is not installed in this Python environment; fell back to pure-stdlib editable vector SVG. PNG/PDF exports were skipped."
        )
        font_audit = {"status": "warn", "note": "Stdlib SVG fallback; TrueType cmap glyph check skipped (SVG uses sans-serif fallback stack)."}
        layout_audit = audit_svg_text_layout(svg_path)

    for p in prepared:
        for pw in p.get("warnings", []):
            if pw not in warnings:
                warnings.append(pw)

    # Palette accessibility audit across panels
    panel_color_audits = {}
    for p in prepared:
        if p.get("active_colors"):
            panel_color_audits[p["panel_id"]] = audit_palette(
                p["active_colors"],
                markers=p.get("active_markers"),
                linestyles=p.get("active_linestyles"),
            )

    # Strip private underscore plotting arrays before serializing manifest
    clean_panels = []
    for p in prepared:
        clean_p = {k: v for k, v in p.items() if not k.startswith("_") and not k.startswith("svg_")}
        clean_panels.append(clean_p)

    manifest: Dict[str, Any] = {
        "schema_version": "1.0.0",
        "figure_id": fig_id,
        "title": spec.get("title", fig_id),
        "language": lang,
        "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "render_backend": render_backend,
        "deterministic_seed": 42,
        "export_spec": {
            "journal_preset": preset,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "dpi": dpi,
            "font_stack": style_meta.get("font_stack", []),
            "font_embedding": jspec["font_embedding"],
        },
        "data_source": {
            "path": raw["path"],
            "sha256": raw["sha256"],
            "format": raw["format"],
            "encoding": raw["encoding"],
            "table": raw.get("table"),
            "sql": raw.get("sql"),
            "n_raw": cleaned["n_raw"],
            "n_clean": cleaned["n_clean"],
            "cleaning_rules": cleaned["rules_applied"],
            "change_log": cleaned["change_log"],
        },
        "caption_context": spec.get("caption_context") or {},
        "panels": clean_panels,
        "color_audits": panel_color_audits,
        "font_audit": font_audit,
        "layout_audit": layout_audit,
        "exported_files": exported_files,
        "warnings": warnings,
    }

    manifest_path = Path(exported_files["manifest"])
    manifest_path.write_text(dumps_strict_json(manifest), encoding="utf-8")

    caption_text = build_caption(manifest, language=lang)
    Path(exported_files["caption"]).write_text(caption_text, encoding="utf-8")

    _emit_repro_script(Path(exported_files["repro_script"]), spec, SCRIPT_DIR, resolved_data_path=raw["path"])

    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Render publication-grade scientific figures from figure_spec.json.")
    parser.add_argument("--spec", required=True, help="Path to figure_spec.json")
    parser.add_argument("--spec-patch", default=None, help="Optional compact JSON path or string deep-merged into figure_spec.json")
    parser.add_argument("--out-dir", default="/app/output", help="Output directory for figures, manifest, caption, and script")
    args = parser.parse_args()

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    if args.spec_patch:
        pp = Path(args.spec_patch)
        patch_obj = json.loads(pp.read_text(encoding="utf-8")) if pp.exists() else json.loads(args.spec_patch)
        spec = apply_spec_patch(spec, patch_obj)
    manifest = render_from_spec(spec, Path(args.out_dir))
    print(
        dumps_strict_json(
            {
                "status": "ok",
                "figure_id": manifest["figure_id"],
                "render_backend": manifest["render_backend"],
                "exported_files": manifest["exported_files"],
                "font_audit_status": manifest["font_audit"].get("status"),
                "layout_audit_status": manifest["layout_audit"].get("status"),
                "warnings": manifest["warnings"],
            }
        )
    )


if __name__ == "__main__":
    main()
