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
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from caption_builder import build_caption  # noqa: E402
from color_audit import audit_palette  # noqa: E402
from data_io import (  # noqa: E402
    apply_cleaning_rules,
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
    despine,
    format_axis_label,
    format_p_value,
    load_journal_spec,
    load_palettes,
    mm_to_inches,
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
from stdlib_svg import render_svg_figure  # noqa: E402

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
    if len(s) <= max_len:
        return s
    base, _ = extract_unit_from_name(s)
    if len(base) <= max_len:
        return base
    return base[: max_len - 1].rstrip() + "…"


def _get_palette_items(palettes: Dict[str, Any], pal_key: str, n: int) -> Tuple[List[str], List[str], List[Any]]:
    cat = palettes["categorical"]
    entry = cat.get(pal_key, cat["okabe_ito"])
    base_colors = entry["colors"]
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
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(gnames))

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
                "y_scale": panel.get("y_scale", "linear"),
                "error_bar_mode": eb_mode,
                "error_bar_definition": eb_def,
                "show_significance": bool(panel.get("show_significance", True)),
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
                "plotted_stats": stats,
                "_ordered_groups": ordered_groups,
                "svg_groups": [
                    {
                        "name": g,
                        "values": ordered_groups[g],
                        "stats": stats["descriptives"][g],
                        "color": colors[i],
                        "marker": markers[i],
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
        groups_unique = sorted(set(hs)) if hcol else ["All"]
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        gmap = {g: i for i, g in enumerate(groups_unique)}

        callout = ""
        if "pearson_r" in stats:
            callout = f"r = {stats['pearson_r']:.3f}, rho = {stats['spearman_rho']:.3f}, R² = {stats['ols']['r_squared']:.3f}, n = {stats['n']}"

        out.update(
            {
                "x_label_rendered": xlab,
                "x_unit": xunit,
                "y_label_rendered": ylab,
                "y_unit": yunit,
                "x_scale": panel.get("x_scale", "linear"),
                "y_scale": panel.get("y_scale", "linear"),
                "variant": panel.get("variant", "hexbin_or_alpha_binned" if len(xs) > 500 else "scatter_ols_ci"),
                "error_bar_definition": "Shaded band = 95% confidence interval of the OLS mean regression line",
                "active_colors": colors,
                "active_markers": markers,
                "active_linestyles": [str(ls) for ls in linestyles],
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
        short_names = [_short_label(c, 16) for c in feats]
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
                "colorbar_label": f"{method.capitalize()} correlation ({'rho' if method == 'spearman' else 'r'})",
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
        groups_unique = sorted(set(aligned_groups)) if hcol else ["All"]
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
                "short_labels": [_short_label(f, 14) for f in feats],
                "x_label_rendered": "Standardized Features",
                "y_label_rendered": "Standardized Value (z-score, SD)",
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


def _draw_panel_mpl(ax: Any, payload: Dict[str, Any], jspec: Dict[str, Any], palettes: Dict[str, Any]) -> Dict[str, Any]:
    """Render one prepared panel payload onto a Matplotlib Axes and return axis metadata."""
    ctype = payload["chart_type"]
    rng = np.random.default_rng(42)
    body_pt = jspec["body_font_pt"]
    min_pt = jspec["min_font_pt"]
    ann_pt = max(min_pt, body_pt - 0.5)

    despine(ax)

    if ctype == "group_comparison":
        groups = payload["_ordered_groups"]
        gnames = list(groups.keys())
        colors = payload["active_colors"]
        markers = payload["active_markers"]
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
        tick_labels = [f"{_short_label(g, 14)}\n(n={stats['descriptives'][g]['n']})" for g in gnames]
        ax.set_xticklabels(tick_labels)
        ax.set_xlabel(payload["x_label_rendered"])
        ax.set_ylabel(payload["y_label_rendered"])
        ax.yaxis.grid(True, linestyle="--", alpha=0.5)
        ax.set_axisbelow(True)

        # Significance brackets (Holm-adjusted, top 3 pairs to stay uncluttered)
        if payload.get("show_significance") and not stats["assumptions"]["small_sample_warning"]:
            sig_pairs = [
                pw for pw in stats.get("pairwise", [])
                if pw.get("stars") not in ("ns", "n/a", None)
            ]
            if sig_pairs:
                y_lo, y_hi = ax.get_ylim()
                span = max(1e-6, y_hi - y_lo)
                step = 0.09 * span
                cur_y = y_hi + 0.02 * span
                shown = sig_pairs[:3]
                for pw in shown:
                    i1 = gnames.index(pw["group_a"])
                    i2 = gnames.index(pw["group_b"])
                    lbl = f"{pw['stars']} ({format_p_value(pw.get('p_adjusted_holm'))})" if len(shown) <= 2 else pw["stars"]
                    add_significance_bracket(ax, min(i1, i2), max(i1, i2), cur_y, 0.025 * span, lbl, fontsize=ann_pt)
                    cur_y += step
                ax.set_ylim(y_lo, cur_y + 0.06 * span)

        # Omnibus test badge (incorporating Mean +/- 95% CI cue to prevent legend collisions with data points)
        omni = stats.get("omnibus") or {}
        badge_lines = []
        if omni.get("p_value") is not None:
            test_short = omni.get("primary_test", "").replace("_", " ")
            badge_lines.append(f"{test_short}: {format_p_value(omni['p_value'])}")
        if eb_mode == "mean_ci95":
            badge_lines.append("Diamond + bar: Mean ± 95% CI")
        if badge_lines:
            ax.text(
                0.02,
                0.98,
                "\n".join(badge_lines),
                transform=ax.transAxes,
                va="top",
                ha="left",
                fontsize=ann_pt,
                bbox={"boxstyle": "round,pad=0.22", "facecolor": "#FFFFFF", "edgecolor": "#CCCCCC", "alpha": 0.90},
            )

    elif ctype == "scatter_regression":
        xs = np.asarray(payload["_xs"], dtype=float)
        ys = np.asarray(payload["_ys"], dtype=float)
        hs = payload["_hs"]
        groups = payload["_groups"]
        colors = payload["active_colors"]
        markers = payload["active_markers"]
        stats = payload["plotted_stats"]
        variant = payload["variant"]

        if len(groups) == 1 and variant == "hexbin_or_alpha_binned" and len(xs) > 500:
            hb = ax.hexbin(xs, ys, gridsize=26, cmap="cividis", mincnt=1, linewidths=0.15, alpha=0.88, zorder=1)
            cb = ax.figure.colorbar(hb, ax=ax, pad=0.02, shrink=0.82)
            cb.set_label("Observation count", fontsize=ann_pt)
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
                    label=f"{_short_label(g, 14)} (n={len(gx)})" if len(groups) > 1 else None,
                    zorder=2,
                )

        # OLS trend + exact 95% confidence band for the mean fit
        ols = stats.get("ols")
        if ols and len(xs) >= 3:
            x_grid = np.linspace(float(np.min(xs)), float(np.max(xs)), 120)
            y_hat = ols["slope"] * x_grid + ols["intercept"]
            y_pred_obs = ols["slope"] * xs + ols["intercept"]
            s_err = math.sqrt(float(np.sum((ys - y_pred_obs) ** 2)) / max(1, len(xs) - 2))
            mx = float(np.mean(xs))
            sxx = float(np.sum((xs - mx) ** 2))
            if sxx > 0:
                se_line = s_err * np.sqrt(1.0 / len(xs) + ((x_grid - mx) ** 2) / sxx)
                t_val = 1.96
                ax.fill_between(x_grid, y_hat - t_val * se_line, y_hat + t_val * se_line, color="#D55E00", alpha=0.18, zorder=3)
            ax.plot(x_grid, y_hat, color="#D55E00", linewidth=jspec["data_line_pt"] + 0.2, label="OLS fit ± 95% CI", zorder=4)

        if payload.get("x_scale") == "log":
            ax.set_xscale("log")
        if payload.get("y_scale") == "log":
            ax.set_yscale("log")
        ax.set_xlabel(payload["x_label_rendered"])
        ax.set_ylabel(payload["y_label_rendered"])
        ax.grid(True, linestyle="--", alpha=0.45)
        ax.set_axisbelow(True)

        if "pearson_r" in stats:
            badge = (
                f"n = {stats['n']}\n"
                f"Pearson r = {stats['pearson_r']:.3f} ({format_p_value(stats['pearson_p'])})\n"
                f"Spearman ρ = {stats['spearman_rho']:.3f}\n"
                f"R² = {stats['ols']['r_squared']:.3f}"
            )
            ax.text(
                0.03,
                0.97,
                badge,
                transform=ax.transAxes,
                va="top",
                ha="left",
                fontsize=ann_pt,
                bbox={"boxstyle": "round,pad=0.25", "facecolor": "#FFFFFF", "edgecolor": "#CCCCCC", "alpha": 0.90},
            )
        if len(groups) > 1:
            ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="#DDDDDD", loc="lower right")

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
                    ax.step(gv, yc, where="post", color=colors[gi], linestyle=linestyles[gi], linewidth=jspec["data_line_pt"], label=f"{_short_label(g, 14)} (n={len(gv)})")
                ax.legend(frameon=False, loc="lower right")
            else:
                sv = np.sort(vals)
                yc = np.arange(1, len(sv) + 1) / len(sv)
                ax.step(sv, yc, where="post", color=colors[0], linewidth=jspec["data_line_pt"])
            ax.set_ylim(0.0, 1.04)
            ax.set_ylabel("Cumulative probability")
        else:
            ax.hist(vals, bins="auto", density=True, color=colors[0], alpha=0.38, edgecolor=colors[0], linewidth=0.7, zorder=2)
            # Gaussian KDE if scipy available
            try:
                from scipy.stats import gaussian_kde  # type: ignore

                if len(vals) >= 4 and np.std(vals) > 0:
                    kde = gaussian_kde(vals)
                    xg = np.linspace(float(np.min(vals)), float(np.max(vals)), 180)
                    ax.plot(xg, kde(xg), color=colors[0], linewidth=jspec["data_line_pt"] + 0.2, zorder=3)
            except Exception:
                pass
            ax.axvspan(stats["q25"], stats["q75"], color="#E69F00", alpha=0.14, zorder=1, label="IQR (Q25–Q75)")
            ax.axvline(stats["median"], color="#1A1A1A", linestyle="-", linewidth=1.2, zorder=4, label=f"Median = {stats['median']:.2f}")
            ax.axvline(stats["mean"], color="#D55E00", linestyle="--", linewidth=1.1, zorder=4, label=f"Mean = {stats['mean']:.2f}")
            if len(vals) <= 300:
                ax.plot(vals, np.zeros_like(vals), "|", color="#333333", alpha=0.45, markersize=5, zorder=5)
            ax.set_ylim(bottom=0.0)
            ax.set_ylabel("Probability density")
            ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="#DDDDDD", loc="upper right")

        ax.set_xlabel(payload["x_label_rendered"])
        ax.grid(True, axis="y", linestyle="--", alpha=0.45)
        ax.set_axisbelow(True)

    elif ctype == "correlation_heatmap":
        mat = np.asarray(payload["plotted_stats"]["matrix"], dtype=float)
        pmat = np.asarray(payload["plotted_stats"]["p_matrix"], dtype=float)
        labels = payload["short_labels"]
        m = len(labels)
        im = ax.imshow(mat, cmap=payload["cmap"], vmin=-1.0, vmax=1.0, aspect="equal", interpolation="nearest")
        ax.set_xticks(np.arange(m))
        ax.set_yticks(np.arange(m))
        tick_fs = max(min_pt, min(body_pt - 0.5, 62.0 / max(4, m)))
        ax.set_xticklabels(labels, rotation=40, ha="right", fontsize=tick_fs)
        ax.set_yticklabels(labels, fontsize=tick_fs)

        cell_fs = max(min_pt, min(body_pt - 0.6, 68.0 / max(4, m)))
        if m <= 14:
            for i in range(m):
                for j in range(m):
                    val = mat[i, j]
                    if math.isnan(val):
                        continue
                    tc = "#FFFFFF" if abs(val) > 0.55 else "#1A1A1A"
                    txt = f"{val:.2f}" if m <= 9 else f"{val:.1f}"
                    if i != j and not math.isnan(pmat[i, j]) and pmat[i, j] < 0.01 and m <= 8:
                        txt += "*"
                    ax.text(j, i, txt, ha="center", va="center", color=tc, fontsize=cell_fs)
        cb = ax.figure.colorbar(im, ax=ax, fraction=0.046, pad=0.03)
        cb.set_label(payload["colorbar_label"], fontsize=ann_pt)
        cb.ax.tick_params(labelsize=ann_pt)
        # Keep full box border around heatmap
        for sp in ax.spines.values():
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
                label=f"{_short_label(g, 14)} (n={len(pts)})" if len(groups) > 1 else None,
                zorder=2,
            )

        # Loading vectors scaled to 64% of score radius with deterministic label collision repulsion
        if len(loadings) >= 2 and len(scores) > 0:
            max_r = float(np.percentile(np.hypot(scores[:, 0], scores[:, 1]), 90)) or 1.0
            mags = [math.hypot(loadings[0, j], loadings[1, j]) for j in range(len(used_feats))]
            top_k = min(payload["top_loadings"], 5 if len(used_feats) > 8 else 6)
            top_idx = sorted(range(len(used_feats)), key=lambda j: mags[j], reverse=True)[:top_k]
            max_l = max((mags[j] for j in top_idx), default=1.0) or 1.0
            scale = 0.64 * max_r / max_l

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
                label_coords.append([vx * 1.12, vy * 1.12])
                label_texts.append(_short_label(used_feats[j], 13))

            # Deterministic vertical repulsion so nearby loading vectors never overlap text
            min_dy = 0.12 * y_span
            min_dx = 0.34 * x_span
            for _pass in range(12):
                moved = False
                for a_i in range(len(label_coords)):
                    for b_i in range(a_i + 1, len(label_coords)):
                        dx = abs(label_coords[a_i][0] - label_coords[b_i][0])
                        dy = label_coords[a_i][1] - label_coords[b_i][1]
                        if dx < min_dx and abs(dy) < min_dy:
                            shift = 0.55 * (min_dy - abs(dy))
                            if dy >= 0:
                                label_coords[a_i][1] += shift
                                label_coords[b_i][1] -= shift
                            else:
                                label_coords[a_i][1] -= shift
                                label_coords[b_i][1] += shift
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
                    bbox={"boxstyle": "round,pad=0.14", "facecolor": "#FFFFFF", "edgecolor": "#E0E0E0", "alpha": 0.86},
                    zorder=5,
                )
            # Ensure plot bounds cleanly encompass all repelled loading labels with padding
            cur_xl, cur_xh = ax.get_xlim()
            cur_yl, cur_yh = ax.get_ylim()
            all_lx = [c[0] for c in label_coords]
            all_ly = [c[1] for c in label_coords]
            ax.set_xlim(min(cur_xl, min(all_lx) - 0.14 * x_span), max(cur_xh, max(all_lx) + 0.14 * x_span))
            ax.set_ylim(min(cur_yl, min(all_ly) - 0.10 * y_span), max(cur_yh, max(all_ly) + 0.10 * y_span))

        ax.axhline(0, color="#BBBBBB", linestyle=":", linewidth=0.7, zorder=1)
        ax.axvline(0, color="#BBBBBB", linestyle=":", linewidth=0.7, zorder=1)
        ax.set_xlabel(payload["x_label_rendered"])
        ax.set_ylabel(payload["y_label_rendered"])
        if len(groups) > 1:
            ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="#DDDDDD", loc="best")

    elif ctype == "profile_standardized":
        feats = payload["short_labels"]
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
                label=f"{_short_label(g, 14)} (n={pr['n']})",
                zorder=3,
            )
        ax.set_xticks(x_idx)
        ax.set_xticklabels(feats, rotation=38, ha="right", fontsize=max(min_pt, body_pt - 0.8))
        ax.set_ylabel(payload["y_label_rendered"])
        ax.grid(True, axis="y", linestyle="--", alpha=0.45)
        ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="#DDDDDD", loc="best")

    elif ctype == "time_series":
        records = payload["_records"]
        groups = payload["_groups"]
        colors = payload["active_colors"]
        markers = payload["active_markers"]
        _, _, linestyles = _get_palette_items(palettes, payload["palette_key"], len(groups))
        is_dt = payload["is_datetime"]
        gap_break = payload["gap_break"]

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
                label=f"{_short_label(g, 14)} (n={len(sub)})" if len(groups) > 1 else None,
            )

        if is_dt:
            ax.figure.autofmt_xdate(rotation=30)
        if payload.get("y_scale") == "log":
            ax.set_yscale("log")
        ax.set_xlabel(payload["x_label_rendered"])
        ax.set_ylabel(payload["y_label_rendered"])
        ax.grid(True, linestyle="--", alpha=0.45)
        if len(groups) > 1:
            ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="#DDDDDD", loc="best")

    elif ctype in ("ranked_dot", "bar_zero", "lollipop"):
        items = payload["_items"]
        cats = [_short_label(k, 22) for k, _, _ in items][::-1]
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
        ax.set_xlabel(payload["x_label_rendered"])
        ax.set_ylabel(payload["y_label_rendered"])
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
        ax.set_xlabel(payload["x_label_rendered"])
        ax.set_ylabel(payload["y_label_rendered"])
        ax.grid(True, linestyle="--", alpha=0.45)
        ax.legend(frameon=False, loc="upper left")

    add_panel_label(ax, payload["panel_id"], jspec)
    return {
        "xlim": [round(float(v), 6) for v in ax.get_xlim()],
        "ylim": [round(float(v), 6) for v in ax.get_ylim()],
        "xscale": ax.get_xscale(),
        "yscale": ax.get_yscale(),
    }


def _emit_repro_script(script_path: Path, spec: Dict[str, Any], skill_scripts_dir: Path) -> None:
    """Write a clean, standalone, deterministic reproduction script for this figure."""
    embedded_json_literal = repr(json.dumps(spec, ensure_ascii=False, indent=2))
    code = f'''#!/usr/bin/env python3
"""Standalone reproducible plotting script for figure '{spec.get("figure_id", "figure")}'.

Generated deterministically by sci-data-viz (seed=42).
Usage:
    python3 {script_path.name} --data <PATH_TO_DATA> --out-dir <OUTPUT_DIR>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

EMBEDDED_SPEC_JSON = {embedded_json_literal}


def _locate_renderer() -> Path:
    candidates = [
        Path({repr(str(skill_scripts_dir))}),
        Path("/skills/weekly-skill/scripts"),
        Path(__file__).resolve().parent,
    ]
    for cand in candidates:
        if (cand / "render_figure.py").exists():
            return cand
    raise FileNotFoundError(
        "Could not locate render_figure.py. Set PYTHONPATH to the sci-data-viz scripts/ directory."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Reproduce figure '{spec.get("figure_id", "figure")}' from source data.")
    parser.add_argument("--data", default=None, help="Optional override path to source CSV/TSV/JSON/SQLite file")
    parser.add_argument("--out-dir", default=".", help="Output directory for reproduced PNG/PDF/SVG/manifest")
    args = parser.parse_args()

    scripts_dir = _locate_renderer()
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from render_figure import render_from_spec

    spec = json.loads(EMBEDDED_SPEC_JSON)
    if args.data:
        spec["data_source"]["path"] = args.data
    result = render_from_spec(spec, Path(args.out_dir))
    print(json.dumps(result["exported_files"], ensure_ascii=False, indent=2))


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
        table=ds_cfg.get("table"),
        sql=ds_cfg.get("sql"),
    )
    cleaned = apply_cleaning_rules(raw["columns"], raw["rows"], ds_cfg.get("cleaning_rules") or {})

    panel_specs = spec.get("panels") or []
    prepared = [_prepare_panel_data(p, cleaned["rows"], palettes) for p in panel_specs]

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
        style_meta = configure_matplotlib(preset=preset, language=lang)
        fig = plt.figure(
            figsize=(mm_to_inches(width_mm), mm_to_inches(height_mm)),
            dpi=dpi,
            constrained_layout=True,
        )
        axes = fig.subplots(nrows, ncols, squeeze=False)
        flat_axes = [axes[r][c] for r in range(nrows) for c in range(ncols)]

        for idx, payload in enumerate(prepared):
            ax = flat_axes[idx]
            axis_meta = _draw_panel_mpl(ax, payload, jspec, palettes)
            payload["rendered_axes"] = axis_meta
        for extra_idx in range(len(prepared), len(flat_axes)):
            flat_axes[extra_idx].set_visible(False)

        if spec.get("title"):
            fig.suptitle(spec["title"], fontsize=jspec["title_pt"] + 0.5, fontweight="bold")

        layout_audit = audit_figure_layout(fig)
        font_audit = audit_figure_glyphs(fig, style_meta["font_stack"])
        if font_audit.get("missing_glyph_count", 0) > 0:
            warnings.append(
                f"Detected {font_audit['missing_glyph_count']} missing font glyph(s) in rendered text; check CJK font availability."
            )

        png_path = out_dir / f"{fig_id}.png"
        pdf_path = out_dir / f"{fig_id}.pdf"
        svg_path = out_dir / f"{fig_id}.svg"
        fig.savefig(png_path, dpi=dpi, facecolor="#FFFFFF")
        fig.savefig(pdf_path, facecolor="#FFFFFF")
        fig.savefig(svg_path, facecolor="#FFFFFF")
        plt.close(fig)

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
        font_audit = {"status": "warn", "note": "Stdlib SVG fallback; glyph check skipped."}
        layout_audit = {"status": "warn", "note": "Stdlib SVG fallback; renderer bbox audit skipped."}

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
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    caption_text = build_caption(manifest, language=lang)
    Path(exported_files["caption"]).write_text(caption_text, encoding="utf-8")

    _emit_repro_script(Path(exported_files["repro_script"]), spec, SCRIPT_DIR)

    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Render publication-grade scientific figures from figure_spec.json.")
    parser.add_argument("--spec", required=True, help="Path to figure_spec.json")
    parser.add_argument("--out-dir", default="/app/output", help="Output directory for figures, manifest, caption, and script")
    args = parser.parse_args()

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    manifest = render_from_spec(spec, Path(args.out_dir))
    print(
        json.dumps(
            {
                "status": "ok",
                "figure_id": manifest["figure_id"],
                "render_backend": manifest["render_backend"],
                "exported_files": manifest["exported_files"],
                "font_audit_status": manifest["font_audit"].get("status"),
                "layout_audit_status": manifest["layout_audit"].get("status"),
                "warnings": manifest["warnings"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
