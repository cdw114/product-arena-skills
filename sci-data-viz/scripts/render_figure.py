#!/usr/bin/env python3
"""Publication-grade multi-panel Matplotlib figure renderer, concise factual caption builder, spec patcher, and unified reproduction script emitter."""

from __future__ import annotations

import argparse
import copy
import datetime as _dt
import json
import math
import re
import sys
import warnings as _warnings
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from data_io import (  # noqa: E402
    apply_cleaning_rules,
    dumps_strict_json,
    extract_unit_from_name,
    filter_panel_rows,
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
    audit_palette,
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
)

ensure_writable_mplconfigdir()
import matplotlib  # type: ignore

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # type: ignore
import numpy as np  # type: ignore


# ---------------- Concise Factual Caption Builder ----------------

def _fmt_p(p: Any) -> str:
    if p is None:
        return "n/a"
    try:
        pf = float(p)
    except (TypeError, ValueError):
        return "n/a"
    return "< 0.0001" if pf < 1e-4 else (f"= {pf:.4f}" if pf < 1e-3 else f"= {pf:.3f}")


def _fmt_num(val: Any, decimals: int = 3) -> str:
    if val is None:
        return "n/a"
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return str(val)
    if abs(fv) >= 1000 or (0 < abs(fv) < 0.001):
        return f"{fv:.3g}"
    return f"{fv:.{decimals}f}".rstrip("0").rstrip(".") if decimals > 2 else f"{fv:.{decimals}f}"


def build_caption(manifest: Dict[str, Any], language: str | None = None) -> str:
    lang = language or manifest.get("language", "en")
    fig_id = manifest.get("figure_id", "Figure")
    title = manifest.get("title", fig_id)
    ds = manifest.get("data_source", {})
    src_name = Path(ds.get("path", "source")).name
    sha_short = str(ds.get("sha256", ""))[:12]
    ctx = manifest.get("caption_context") or {}
    custom_cap = str(manifest.get("caption") or ctx.get("caption") or "").strip()
    lead = custom_cap or str(ctx.get("research_question") or "").strip()
    has_panel_prose = bool(custom_cap) and (len(custom_cap) >= 120 or "(A)" in custom_cap or "（A）" in custom_cap)

    panel_notes: List[str] = []
    eb_defs: List[str] = []
    for p in manifest.get("panels", []):
        pid, ctype = p.get("panel_id", ""), p.get("chart_type", "")
        st = p.get("plotted_stats") or {}
        xl, yl = p.get("x_label_rendered") or p.get("x") or "", p.get("y_label_rendered") or p.get("y") or ""
        if p.get("error_bar_definition") and p["error_bar_definition"] not in eb_defs:
            eb_defs.append(str(p["error_bar_definition"]))
        if ctype == "group_comparison":
            omni = st.get("omnibus") or {}
            desc = st.get("descriptives") or {}
            g_n = ", ".join(f"{k}: n={v.get('n')}" for k, v in list(desc.items())[:8])
            panel_notes.append(f"**({pid})** {yl} by {xl} ({g_n}; {omni.get('primary_test', 'test')} statistic={_fmt_num(omni.get('statistic'), 2)}, p {_fmt_p(omni.get('p_value'))}).")
        elif ctype == "scatter_regression":
            pg = st.get("per_group_stats") if st.get("fit_mode") == "by_group" else None
            if isinstance(pg, dict) and pg:
                g_s = "; ".join(f"{g} (n={gs.get('n')}, r={_fmt_num(gs.get('pearson_r'), 3)}, slope={_fmt_num((gs.get('ols') or {}).get('slope'), 3)})" for g, gs in pg.items())
                panel_notes.append(f"**({pid})** {yl} vs {xl} stratified by {p.get('hue')} (n = {st.get('n')}; per-group OLS: {g_s}; pooled r = {_fmt_num(st.get('pearson_r'), 3)}).")
            elif st.get("fit_mode") == "none":
                panel_notes.append(f"**({pid})** {yl} vs {xl} scatter (n = {st.get('n')}, Pearson r = {_fmt_num(st.get('pearson_r'), 3)}, Spearman rho = {_fmt_num(st.get('spearman_rho'), 3)}).")
            else:
                ols = st.get("log10_x_ols") if (p.get("x_scale") == "log" and isinstance(st.get("log10_x_ols"), dict)) else (st.get("ols") or {})
                panel_notes.append(f"**({pid})** {yl} vs {xl} (n = {st.get('n')}, r = {_fmt_num(st.get('pearson_r'), 3)}, p {_fmt_p(st.get('pearson_p'))}, slope = {_fmt_num(ols.get('slope'), 3)}, R^2 = {_fmt_num(ols.get('r_squared'), 3)}).")
        elif ctype == "distribution":
            panel_notes.append(f"**({pid})** {xl} distribution ({p.get('variant', 'hist_kde_rug')}, n = {st.get('n')}, median = {_fmt_num(st.get('median'), 2)}, IQR = {_fmt_num(st.get('iqr'), 2)}).")
        elif ctype == "correlation_heatmap":
            panel_notes.append(f"**({pid})** {p.get('method', 'spearman').capitalize()} correlation matrix ({len(st.get('columns') or [])} variables, n = {st.get('n_complete_rows')}, {p.get('cmap', 'RdBu_r')}).")
        elif ctype == "pca_biplot":
            evr = st.get("explained_variance_ratio") or [0.0, 0.0]
            panel_notes.append(f"**({pid})** Standardized PCA biplot (n = {st.get('n_samples')}, PC1 = {100.0 * evr[0]:.1f}%, PC2 = {100.0 * (evr[1] if len(evr) > 1 else 0.0):.1f}%).")
        elif ctype == "profile_standardized":
            panel_notes.append(f"**({pid})** Standardized z-score profile across {len(p.get('features') or [])} features.")
        elif ctype == "time_series":
            mk = st.get("mann_kendall") or {}
            mk_s = f", Mann-Kendall tau = {mk.get('tau')} (p {_fmt_p(mk.get('p_value'))})" if mk.get("tau") is not None else ""
            panel_notes.append(f"**({pid})** {yl} vs {xl} trajectory (n = {st.get('n')}{mk_s}).")
        else:
            panel_notes.append(f"**({pid})** {ctype} of {xl} (n = {st.get('n') or st.get('n_categories')}).")

    exp = manifest.get("export_spec") or {}
    src_tag = f"`{src_name}`" + (f" (`{ds['table']}`)" if ds.get("table") else (" (SQL query)" if ds.get("sql") else ""))
    hdr = f"### {'图注' if lang == 'zh' else 'Figure Caption'} | {title} (`{fig_id}`)"
    lines = [hdr, ""]
    if lead and lead != title:
        lines.extend([lead, ""])
    if not has_panel_prose:
        lines.extend([" ".join(panel_notes), ""])
    meta = f"Source: {src_tag} (SHA-256 `{sha_short}`), N_raw = {ds.get('n_raw')}, N_clean = {ds.get('n_clean')}."
    if eb_defs:
        meta += f" Encodings: {'; '.join(eb_defs)}."
    meta += f" Export: {exp.get('width_mm')} x {exp.get('height_mm')} mm, {exp.get('dpi')} DPI."
    lines.append(meta)
    return "\n".join(lines).strip() + "\n"


# ---------------- Layout, Geometry & Encoding Helpers ----------------

def _short_label(name: str, max_len: int = 20) -> str:
    s = str(name).strip()
    base, _ = extract_unit_from_name(s)
    cand = base or s
    return cand if len(cand) <= max_len else cand[: max_len - 1].rstrip(" _-") + "…"


def _pick_emptiest_corners(
    xs: Any,
    ys: Any,
    *,
    x_is_log: bool = False,
    y_is_log: bool = False,
    line_xs: Optional[Any] = None,
    line_ys: Optional[Any] = None,
) -> List[Tuple[str, float, float, str, str, float]]:
    corners = [
        ("upper left", 0.03, 0.97, "left", "top", 0),
        ("lower right", 0.97, 0.04, "right", "bottom", 1),
        ("upper right", 0.97, 0.97, "right", "top", 2),
        ("lower left", 0.03, 0.04, "left", "bottom", 3),
    ]
    if len(xs) == 0:
        return [(c[0], c[1], c[2], c[3], c[4], 0.0) for c in corners]
    x_arr, y_arr = np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
    mask = np.isfinite(x_arr) & np.isfinite(y_arr)
    if x_is_log:
        mask &= x_arr > 0
    if y_is_log:
        mask &= y_arr > 0
    x_arr, y_arr = x_arr[mask], y_arr[mask]
    if len(x_arr) == 0:
        return [(c[0], c[1], c[2], c[3], c[4], 0.0) for c in corners]

    tx = np.log10(x_arr) if x_is_log else x_arr
    ty = np.log10(y_arr) if y_is_log else y_arr
    x_lo, x_hi = float(np.min(tx)), float(np.max(tx))
    y_lo, y_hi = float(np.min(ty)), float(np.max(ty))
    x_span, y_span = max(1e-9, x_hi - x_lo), max(1e-9, y_hi - y_lo)
    u, v = (tx - x_lo) / x_span, (ty - y_lo) / y_span

    lu, lv = np.array([], dtype=float), np.array([], dtype=float)
    if line_xs is not None and line_ys is not None and len(line_xs) > 0:
        lx, ly = np.asarray(line_xs, dtype=float), np.asarray(line_ys, dtype=float)
        lm = np.isfinite(lx) & np.isfinite(ly)
        if x_is_log:
            lm &= lx > 0
        if y_is_log:
            lm &= ly > 0
        if np.any(lm):
            lu = ((np.log10(lx[lm]) if x_is_log else lx[lm]) - x_lo) / x_span
            lv = ((np.log10(ly[lm]) if y_is_log else ly[lm]) - y_lo) / y_span

    def _in_box(uu: Any, vv: Any, loc: str) -> Any:
        if loc == "upper left":
            return (uu < 0.48) & (vv > 0.55)
        if loc == "upper right":
            return (uu > 0.52) & (vv > 0.55)
        if loc == "lower left":
            return (uu < 0.48) & (vv < 0.45)
        return (uu > 0.52) & (vv < 0.45)

    n_pts, n_line = max(1, len(u)), max(1, len(lu))
    scored = []
    for loc, ax_x, ax_y, ha, va, prio in corners:
        pt_r = float(np.sum(_in_box(u, v, loc))) / n_pts
        ln_r = (float(np.sum(_in_box(lu, lv, loc))) / n_line) if len(lu) else 0.0
        scored.append((pt_r + 0.65 * ln_r, prio, loc, ax_x, ax_y, ha, va))
    scored.sort(key=lambda t: (round(t[0], 4), t[1]))
    return [(t[2], t[3], t[4], t[5], t[6], t[0]) for t in scored]


def _check_hue_cardinality(groups_unique: Sequence[str], *, pid: str, ctype: str, hcol: Optional[str], max_groups: int = 7) -> None:
    if hcol and len(groups_unique) > max_groups:
        raise ValueError(
            f"Panel '{pid}' ({ctype}): hue column '{hcol}' has {len(groups_unique)} categories (> {max_groups} CVD-safe colors). "
            f"Never collapse experimental groups into 'Other'; filter to <= {max_groups} groups, split panels, or use ranked_dot / bar_zero / group_comparison."
        )


def _get_palette_items(palettes: Dict[str, Any], pal_key: str, n: int) -> Tuple[List[str], List[str], List[Any]]:
    cat = palettes["categorical"]
    base_colors = cat.get(pal_key, cat["okabe_ito"])["colors"]
    if n > len(base_colors):
        for fk in ("okabe_ito", "tol_muted"):
            cand = cat.get(fk, {}).get("colors", [])
            if len(cand) >= n:
                base_colors = cand
                break
    colors = [base_colors[i % len(base_colors)] for i in range(max(1, n))]
    raw_m = palettes["redundant_channels"]["markers"]
    raw_ls = palettes["redundant_channels"]["linestyles"]
    markers = [raw_m[i % len(raw_m)] for i in range(max(1, n))]
    clean_ls = []
    for i in range(max(1, n)):
        ls = raw_ls[i % len(raw_ls)]
        if isinstance(ls, list) and len(ls) == 2 and isinstance(ls[1], list):
            clean_ls.append((ls[0], tuple(ls[1])))
        elif isinstance(ls, list):
            clean_ls.append(tuple(ls))
        else:
            clean_ls.append(ls)
    return colors, markers, clean_ls


def _resolve_axis_label(panel: Dict[str, Any], axis: str, fallback_col: Optional[str]) -> Tuple[str, Optional[str]]:
    raw_label, raw_unit = panel.get(f"{axis}_label"), panel.get(f"{axis}_unit")
    if not raw_label and fallback_col:
        base, u = extract_unit_from_name(fallback_col)
        raw_label = base
        if raw_unit is None:
            raw_unit = u
    elif raw_label and raw_unit is None and fallback_col:
        _, raw_unit = extract_unit_from_name(fallback_col)
    return format_axis_label(raw_label or (fallback_col or ""), raw_unit), raw_unit


# ---------------- Deterministic Panel Statistical & Array Preparation ----------------

def _prepare_panel_data(
    panel: Dict[str, Any],
    rows: List[Dict[str, Any]],
    palettes: Dict[str, Any],
    *,
    language: str = "en",
) -> Dict[str, Any]:
    ctype = panel["chart_type"]
    pal_key = panel.get("palette", "okabe_ito")
    pid = panel.get("panel_id", "A")
    pfilter = panel.get("filter") if isinstance(panel.get("filter"), dict) else None
    if pfilter:
        rows = filter_panel_rows(rows, pfilter)
    out: Dict[str, Any] = {
        "panel_id": pid, "chart_type": ctype, "panel_title": panel.get("title"),
        "panel_filter": pfilter, "hline": panel.get("hline"), "vline": panel.get("vline"),
        "x": panel.get("x"), "y": panel.get("y"), "hue": panel.get("hue"),
        "palette_key": pal_key, "active_colors": [], "active_markers": [], "active_linestyles": [],
        "plotted_stats": {}, "error_bar_definition": None, "zero_baseline_enforced": False, "warnings": [],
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
        order = panel.get("order") or sorted(grouped.keys())
        ordered_groups = {g: grouped[g] for g in order if g in grouped and len(grouped[g]) > 0}
        stat_test = str(panel.get("stat_test", "auto"))
        stats = compare_groups(ordered_groups, requested_test=stat_test)
        gnames = stats["group_names"]
        if len(gnames) > 7:
            plot_colors, plot_markers = ["#0072B2"] * len(gnames), ["o"] * len(gnames)
            active_colors, active_markers, active_linestyles = ["#0072B2"], ["o"], ["-"]
        else:
            plot_colors, plot_markers, linestyles = _get_palette_items(palettes, pal_key, len(gnames))
            active_colors, active_markers, active_linestyles = plot_colors, plot_markers, [str(ls) for ls in linestyles]

        y_scale = panel.get("y_scale", "linear")
        nonpos_y = sum(1 for vals in ordered_groups.values() for v in vals if v <= 0) if y_scale == "log" else 0
        if nonpos_y > 0:
            out["log_scale_excluded_nonpositive"] = {"x_le_0": 0, "y_le_0": nonpos_y, "total_rows_excluded_on_log_axis": nonpos_y}
            out["warnings"].append(f"Panel {pid}: y_scale='log' omits {nonpos_y} non-positive observation(s) (y <= 0).")

        eb_req = panel.get("error_bar_type", "auto")
        eb_mode = ("mean_ci95" if "mean_ci95" in stats["assumptions"]["error_bar_recommendation"] else "median_iqr") if eb_req == "auto" else eb_req
        eb_def = (
            "Box = IQR (Q25-Q75) with median line; diamond & error bar = mean +/- 95% t-CI; points = all observations"
            if eb_mode == "mean_ci95"
            else "Box = IQR (Q25-Q75) with median line; whiskers = 1.5x IQR; points = all observations"
        )
        out.update({
            "x_label_rendered": xlab, "x_unit": xunit, "y_label_rendered": ylab, "y_unit": yunit, "y_scale": y_scale,
            "stat_test": stat_test, "error_bar_mode": eb_mode, "error_bar_definition": eb_def,
            "show_significance": bool(panel.get("show_significance", True)),
            "active_colors": active_colors, "active_markers": active_markers, "active_linestyles": active_linestyles,
            "_plot_colors": plot_colors, "_plot_markers": plot_markers, "plotted_stats": stats, "_ordered_groups": ordered_groups,
        })

    elif ctype == "scatter_regression":
        xcol, ycol, hcol = panel["x"], panel["y"], panel.get("hue")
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
        _check_hue_cardinality(groups_unique, pid=pid, ctype=ctype, hcol=hcol)
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))

        fit_mode_req = "none" if panel.get("show_regression") is False else str(panel.get("fit_mode", "auto")).lower()
        per_group_stats: Dict[str, Dict[str, Any]] = {}
        if len(groups_unique) >= 2 and fit_mode_req not in ("pooled", "none"):
            for g in groups_unique:
                gx = [xs[i] for i in range(len(xs)) if hs[i] == g]
                gy = [ys[i] for i in range(len(ys)) if hs[i] == g]
                if len(gx) >= 3 and max(gx) > min(gx) and max(gy) > min(gy):
                    gs = correlation_and_ols(gx, gy)
                    pr_g = gs.get("pearson_r")
                    if pr_g is not None and not math.isnan(float(pr_g)) and isinstance(gs.get("ols"), dict):
                        per_group_stats[g] = gs

        eff_fit = "none" if fit_mode_req == "none" else ("by_group" if len(per_group_stats) >= 2 else "pooled")
        stats["fit_mode"] = eff_fit
        if eff_fit == "by_group":
            stats["per_group_stats"] = per_group_stats

        x_scale, y_scale = panel.get("x_scale", "linear"), panel.get("y_scale", "linear")
        nonpos_x = sum(1 for v in xs if v <= 0) if x_scale == "log" else 0
        nonpos_y = sum(1 for v in ys if v <= 0) if y_scale == "log" else 0
        nonpos_rows = sum(1 for a, b in zip(xs, ys) if ((x_scale == "log" and a <= 0) or (y_scale == "log" and b <= 0)))
        if nonpos_rows > 0:
            out["log_scale_excluded_nonpositive"] = {"x_le_0": nonpos_x, "y_le_0": nonpos_y, "total_rows_excluded_on_log_axis": nonpos_rows}
            out["warnings"].append(f"Panel {pid}: log scale omits {nonpos_rows} non-positive observation(s) (x<=0: {nonpos_x}, y<=0: {nonpos_y}).")

        eb_def_s = None if eff_fit == "none" else (
            "Colored lines & shaded bands = per-group OLS fits with 95% mean CI"
            if eff_fit == "by_group"
            else "Shaded band = 95% CI of OLS mean regression line"
        )
        out.update({
            "x_label_rendered": xlab, "x_unit": xunit, "y_label_rendered": ylab, "y_unit": yunit,
            "x_scale": x_scale, "y_scale": y_scale, "fit_mode": eff_fit,
            "variant": panel.get("variant", "hexbin_or_alpha_binned" if (len(xs) > 500 and len(groups_unique) == 1) else "scatter_ols_ci"),
            "error_bar_definition": eb_def_s, "active_colors": colors, "active_markers": markers,
            "active_linestyles": [str(ls) for ls in linestyles], "_group_linestyles": linestyles,
            "plotted_stats": stats, "_xs": xs, "_ys": ys, "_hs": hs, "_groups": groups_unique,
        })

    elif ctype == "distribution":
        xcol, hcol, variant = panel["x"], panel.get("hue"), panel.get("variant", "hist_kde_rug")
        xlab, xunit = _resolve_axis_label(panel, "x", xcol)
        vals: List[float] = []
        by_grp: Dict[str, List[float]] = {}
        for r in rows:
            fx, okx = try_parse_float(r.get(xcol))
            if okx and fx is not None:
                vals.append(fx)
                if hcol and not is_missing_token(r.get(hcol)):
                    by_grp.setdefault(str(r.get(hcol)).strip(), []).append(fx)
        stats = describe_numeric(vals)
        groups_unique = sorted(by_grp.keys()) if (hcol and by_grp) else ["All"]
        _check_hue_cardinality(groups_unique, pid=pid, ctype=ctype, hcol=hcol)
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        out.update({
            "variant": variant, "x_label_rendered": xlab, "x_unit": xunit,
            "y_label_rendered": "Cumulative Probability" if variant == "ecdf" else "Density / Count", "y_unit": None,
            "zero_baseline_enforced": True,
            "error_bar_definition": "Vertical lines = median & mean; shaded band = IQR (Q25-Q75)" if variant != "ecdf" else "Exact empirical CDF",
            "active_colors": colors, "active_markers": markers, "active_linestyles": [str(ls) for ls in linestyles],
            "plotted_stats": stats, "_vals": vals, "_by_grp": by_grp, "_groups": groups_unique,
        })

    elif ctype == "correlation_heatmap":
        feats = [c for c in (panel.get("features") or []) if rows and c in rows[0]]
        method, cmap = panel.get("method", "spearman"), panel.get("cmap", "RdBu_r")
        aligned = []
        for r in rows:
            parsed = [try_parse_float(r.get(c)) for c in feats]
            if all(ok and f is not None for f, ok in parsed):
                aligned.append([float(f) for f, _ in parsed])
        by_col = {feats[j]: [row[j] for row in aligned] for j in range(len(feats))} if aligned else {c: [] for c in feats}
        cmat = correlation_matrix(by_col, method=method)
        short_names = [_short_label(c, 18) for c in feats]
        cbar_lbl = (f"{'Spearman 相关系数 (ρ)' if method == 'spearman' else 'Pearson 相关系数 (r)'}" if language == "zh" else f"{method.capitalize()} correlation ({'ρ' if method == 'spearman' else 'r'})")
        out.update({
            "features": feats, "short_labels": short_names, "method": method, "cmap": cmap, "vmin": -1.0, "vmax": 1.0,
            "x_label_rendered": f"Variables ({method} correlation)", "y_label_rendered": "Variables",
            "colorbar_label": cbar_lbl, "plotted_stats": {"n_complete_rows": len(aligned), **cmat},
        })

    elif ctype == "pca_biplot":
        feats = [c for c in (panel.get("features") or []) if rows and c in rows[0]]
        hcol = panel.get("hue")
        aligned_mat, aligned_groups = [], []
        for r in rows:
            parsed = [try_parse_float(r.get(c)) for c in feats]
            if all(ok and f is not None for f, ok in parsed):
                aligned_mat.append([float(f) for f, _ in parsed])
                aligned_groups.append(str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "All")
        pca = compute_pca(aligned_mat, feats, n_components=2)
        groups_unique = sorted(set(aligned_groups)) if hcol else ["All"]
        _check_hue_cardinality(groups_unique, pid=pid, ctype=ctype, hcol=hcol)
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        evr = pca.get("explained_variance_ratio") or [0.0, 0.0]
        scores = pca.get("scores") or []
        out.update({
            "features": feats, "top_loadings": int(panel.get("top_loadings", min(6, len(feats)))),
            "x_label_rendered": f"PC1 ({100.0 * evr[0]:.1f}% var.)",
            "y_label_rendered": f"PC2 ({100.0 * evr[1]:.1f}% var.)" if len(evr) > 1 else "PC2",
            "active_colors": colors, "active_markers": markers, "active_linestyles": [str(ls) for ls in linestyles],
            "plotted_stats": {k: v for k, v in pca.items() if k != "scores"},
            "_scores": scores, "_loadings": pca.get("loadings") or [],
            "_used_features": pca.get("features") or feats, "_aligned_groups": aligned_groups, "_groups": groups_unique,
        })

    elif ctype == "profile_standardized":
        feats = [c for c in (panel.get("features") or []) if rows and c in rows[0]]
        hcol = panel.get("hue")
        col_stats = {f: describe_numeric([v for r in rows if (res := try_parse_float(r.get(f)))[1] and (v := res[0]) is not None]) for f in feats}
        groups_raw: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            groups_raw.setdefault(str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "All", []).append(r)
        groups_unique = sorted(groups_raw.keys())
        _check_hue_cardinality(groups_unique, pid=pid, ctype=ctype, hcol=hcol)
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        profiles = {}
        for g in groups_unique:
            meds, q25s, q75s = [], [], []
            for f in feats:
                m, s = col_stats[f].get("mean", 0.0), col_stats[f].get("sd", 1.0) or 1.0
                d = describe_numeric([(v - m) / s for r in groups_raw[g] if (res := try_parse_float(r.get(f)))[1] and (v := res[0]) is not None])
                meds.append(d.get("median", 0.0))
                q25s.append(d.get("q25", 0.0))
                q75s.append(d.get("q75", 0.0))
            profiles[g] = {"n": len(groups_raw[g]), "z_median": meds, "z_q25": q25s, "z_q75": q75s}
        out.update({
            "features": feats, "short_labels": [_short_label(f, 15) for f in feats],
            "x_label_rendered": "标准化特征" if language == "zh" else "Standardized Features",
            "y_label_rendered": "标准化值 (z-score, SD)" if language == "zh" else "Standardized Value (z-score, SD)",
            "error_bar_definition": "Solid line & marker = group median z-score; shaded ribbon = IQR (Q25-Q75)",
            "active_colors": colors, "active_markers": markers, "active_linestyles": [str(ls) for ls in linestyles],
            "plotted_stats": {"features": feats, "group_profiles": profiles}, "_groups": groups_unique, "_profiles": profiles,
        })

    elif ctype == "time_series":
        xcol, ycol, hcol = panel["x"], panel["y"], panel.get("hue")
        xlab, xunit = _resolve_axis_label(panel, "x", xcol)
        ylab, yunit = _resolve_axis_label(panel, "y", ycol)
        records, is_dt = [], False
        for r in rows:
            fy, oky = try_parse_float(r.get(ycol))
            if not oky or fy is None:
                continue
            dt = try_parse_datetime(r.get(xcol))
            if dt is not None:
                is_dt, x_num, x_raw = True, dt.timestamp(), dt.isoformat()
            else:
                fx, okx = try_parse_float(r.get(xcol))
                if not okx or fx is None:
                    continue
                x_num, x_raw = fx, fx
            records.append({"x_num": x_num, "x_raw": x_raw, "dt": dt, "y": fy, "group": str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "Series"})
        records.sort(key=lambda d: d["x_num"])
        groups_unique = sorted(set(d["group"] for d in records)) or ["Series"]
        _check_hue_cardinality(groups_unique, pid=pid, ctype=ctype, hcol=hcol)
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, len(groups_unique))
        mk_all = mann_kendall_trend([d["y"] for d in records]) if len(groups_unique) == 1 else {}
        mk_by_grp = {g: mann_kendall_trend([d["y"] for d in records if d["group"] == g]) for g in groups_unique}
        out.update({
            "x_label_rendered": xlab, "x_unit": xunit, "y_label_rendered": ylab, "y_unit": yunit,
            "y_scale": panel.get("y_scale", "linear"), "is_datetime": is_dt, "gap_break": bool(panel.get("gap_break", True)),
            "active_colors": colors, "active_markers": markers, "active_linestyles": [str(ls) for ls in linestyles],
            "plotted_stats": {"n": len(records), "mann_kendall": mk_all or None, "mann_kendall_by_group": mk_by_grp, "summary": describe_numeric([d["y"] for d in records])},
            "_records": records, "_groups": groups_unique,
        })

    elif ctype in ("ranked_dot", "bar_zero", "lollipop"):
        xcol, ycol, top_k = panel["x"], panel.get("y"), int(panel.get("top_k", 15))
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
        items = items[:top_k]
        colors, markers, linestyles = _get_palette_items(palettes, pal_key, 1)
        out.update({
            "x_label_rendered": ylab, "x_unit": yunit, "y_label_rendered": xlab, "y_unit": xunit,
            "zero_baseline_enforced": True, "active_colors": colors, "active_markers": markers,
            "active_linestyles": [str(ls) for ls in linestyles],
            "plotted_stats": {"n_categories": len(items), "items": [{"category": k, "value": round(v, 6), "n": n} for k, v, n in items]},
            "_items": items,
        })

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
        out.update({
            "x_label_rendered": xlab, "x_unit": xunit, "y_label_rendered": ylab, "y_unit": yunit,
            "active_colors": colors, "active_markers": markers, "active_linestyles": [str(ls) for ls in linestyles],
            "plotted_stats": {"n": len(xs), **(stats.get("ols") or {}), "pearson_r": stats.get("pearson_r")},
            "_xs": xs, "_ys": ys,
        })
    else:
        raise ValueError(f"Unsupported chart_type: {ctype}")
    return out


# ---------------- Publication Matplotlib Panel Renderer ----------------

def _weighted_text_len(text: str) -> float:
    return sum(1.8 if ord(ch) > 127 else 1.0 for ch in str(text))


def _wrap_title_for_width(title: str, width_mm: float, fontsize_pt: float, min_font_pt: float = 6.0) -> Tuple[str, float]:
    s = str(title).strip()
    if not s or "\n" in s:
        return s, fontsize_pt
    fs = max(min_font_pt, float(fontsize_pt) - 0.6) if width_mm <= 68.0 else float(fontsize_pt)
    usable_pt = (width_mm / 25.4) * 72.0 * 0.88
    max_w = max(14.0, usable_pt / max(1.0, 0.58 * fs))
    if _weighted_text_len(s) <= max_w:
        return s, fs

    raw_tokens, buf, in_math = [], "", False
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
        if cur and _weighted_text_len(cand) > max_w:
            lines.append(cur)
            cur = tok
        else:
            cur = cand
    if cur:
        lines.append(cur)
    if len(lines) >= 3 and width_mm <= 68.0:
        fs = max(min_font_pt, fs - 0.4)
    return "\n".join(lines), fs


def _detect_rendered_cjk(spec: Dict[str, Any], prepared: Sequence[Dict[str, Any]]) -> bool:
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


def _place_external_legend(ax: Any, handles_count: int, fontsize: float, **extra_kwargs: Any) -> None:
    if handles_count <= 0:
        return
    fs_eff = float(extra_kwargs.pop("fontsize", max(5.8, fontsize - 0.3)))
    kw = {
        "frameon": True, "facecolor": "#FFFFFF", "framealpha": 0.92, "edgecolor": "#DDDDDD",
        "fontsize": fs_eff, "loc": "upper left", "bbox_to_anchor": (1.02, 1.0),
        "borderaxespad": 0.0, "handlelength": 1.6, "labelspacing": 0.35,
    }
    kw.update(extra_kwargs)
    ax.legend(**kw)


def _t_crit_95(n_obs: int) -> float:
    if n_obs <= 2:
        return 1.96
    from scipy import stats as _sp_t  # type: ignore

    return float(_sp_t.t.ppf(0.975, df=n_obs - 2))


def _plot_ols_band(
    ax: Any,
    x_obs: Any,
    y_obs: Any,
    ols_dict: Dict[str, Any],
    *,
    fit_in_log10_x: bool,
    x_is_log: bool,
    y_is_log: bool,
    color: str,
    linestyle: Any = "-",
    linewidth: float = 1.5,
    band_alpha: float = 0.16,
    label: Optional[str] = None,
    n_grid: int = 100,
) -> Optional[Tuple[Any, Any]]:
    if fit_in_log10_x:
        pm = x_obs > 0
        px, py = x_obs[pm], y_obs[pm]
        if len(px) < 3 or float(np.max(px)) <= float(np.min(px)):
            return None
        x_grid = np.geomspace(float(np.min(px)), float(np.max(px)), n_grid)
        tx_obs, tx_grid = np.log10(px), np.log10(x_grid)
    else:
        px, py = x_obs, y_obs
        if len(px) < 3 or float(np.max(px)) <= float(np.min(px)):
            return None
        pos_x = px[px > 0]
        x_grid = np.geomspace(float(np.min(pos_x)), float(np.max(pos_x)), n_grid) if (x_is_log and len(pos_x) >= 2) else np.linspace(float(np.min(px)), float(np.max(px)), n_grid)
        tx_obs, tx_grid = px, x_grid

    y_hat = ols_dict["slope"] * tx_grid + ols_dict["intercept"]
    if len(tx_obs) >= 4:
        y_pred = ols_dict["slope"] * tx_obs + ols_dict["intercept"]
        s_err = math.sqrt(float(np.sum((py - y_pred) ** 2)) / max(1, len(tx_obs) - 2))
        mx = float(np.mean(tx_obs))
        sxx = float(np.sum((tx_obs - mx) ** 2))
        if sxx > 0:
            se_line = s_err * np.sqrt(1.0 / len(tx_obs) + ((tx_grid - mx) ** 2) / sxx)
            tc = _t_crit_95(len(tx_obs))
            lo_b, hi_b = y_hat - tc * se_line, y_hat + tc * se_line
            if y_is_log:
                ym = (y_hat > 0) & (hi_b > 0)
                if np.any(ym):
                    ax.fill_between(x_grid[ym], np.maximum(lo_b[ym], 1e-6), hi_b[ym], color=color, alpha=band_alpha, zorder=2.5)
            else:
                ax.fill_between(x_grid, lo_b, hi_b, color=color, alpha=band_alpha, zorder=2.5)
    ax.plot(x_grid, y_hat, color=color, linestyle=linestyle, linewidth=linewidth, label=label, zorder=4)
    return x_grid, y_hat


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
    ctype = payload["chart_type"]
    rng = np.random.default_rng(42)
    body_pt, min_pt = jspec["body_font_pt"], jspec["min_font_pt"]
    ann_pt = max(min_pt, body_pt - 0.5)
    _txt = lambda s: normalize_mpl_text(s, primary_charmap)
    despine(ax)

    if ctype == "group_comparison":
        groups = payload["_ordered_groups"]
        gnames = list(groups.keys())
        colors = payload.get("_plot_colors") or payload["active_colors"]
        markers = payload.get("_plot_markers") or payload["active_markers"]
        stats, eb_mode = payload["plotted_stats"], payload["error_bar_mode"]
        positions = np.arange(len(gnames), dtype=float)
        bp = ax.boxplot(
            [groups[g] for g in gnames], positions=positions, widths=0.46, patch_artist=True, showfliers=False,
            medianprops={"color": "#1A1A1A", "linewidth": 1.4}, whiskerprops={"color": "#444444", "linewidth": 0.9},
            capprops={"color": "#444444", "linewidth": 0.9}, boxprops={"linewidth": 0.9}, zorder=2,
        )
        for patch, col in zip(bp["boxes"], colors):
            patch.set_facecolor(col)
            patch.set_alpha(0.24)
            patch.set_edgecolor(col)

        for i, g in enumerate(gnames):
            vals = np.asarray(groups[g], dtype=float)
            ax.scatter(
                positions[i] + rng.uniform(-0.15, 0.15, size=len(vals)), vals,
                color=colors[i], marker=markers[i], s=10 if len(vals) > 80 else 18,
                alpha=0.45 if len(vals) > 80 else 0.72, edgecolors="#FFFFFF", linewidths=0.35, zorder=3,
            )
            if eb_mode == "mean_ci95":
                d = stats["descriptives"][g]
                ax.errorbar(
                    positions[i] + 0.27, d["mean"], yerr=d["ci95_half"], fmt="D", color="#1A1A1A",
                    markerfacecolor=colors[i], markersize=4.0, elinewidth=1.1, capsize=2.5, zorder=4,
                    label="Mean ± 95% CI" if i == 0 else None,
                )

        if payload.get("y_scale") == "log":
            ax.set_yscale("log")
        ax.set_xticks(positions)
        short_g = [_short_label(g, 16) for g in gnames]
        panel_w_mm = fig_width_mm / max(1, ncols_layout)
        rotate_x = (len(gnames) >= 5) or (max((_weighted_text_len(sg) for sg in short_g), default=6.0) * len(gnames) > panel_w_mm * 0.46)
        if rotate_x:
            ax.set_xticklabels([_txt(f"{sg} (n={stats['descriptives'][g]['n']})") for sg, g in zip(short_g, gnames)], rotation=30, ha="right", rotation_mode="anchor")
        else:
            ax.set_xticklabels([_txt(f"{sg}\n(n={stats['descriptives'][g]['n']})") for sg, g in zip(short_g, gnames)])
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.yaxis.grid(True, linestyle="--", alpha=0.5)
        ax.set_axisbelow(True)

        if payload.get("show_significance") and not stats["assumptions"]["small_sample_warning"]:
            sig_pairs = [pw for pw in stats.get("pairwise", []) if pw.get("stars") not in ("ns", "n/a", None)]
            if sig_pairs:
                y_lo, y_hi = ax.get_ylim()
                span = max(1e-6, y_hi - y_lo)
                step, cur_y = 0.125 * span, y_hi + 0.03 * span
                shown = sorted(
                    sig_pairs[:3],
                    key=lambda pw: (abs(gnames.index(pw["group_b"]) - gnames.index(pw["group_a"])), min(gnames.index(pw["group_a"]), gnames.index(pw["group_b"]))),
                )
                for pw in shown:
                    i1, i2 = gnames.index(pw["group_a"]), gnames.index(pw["group_b"])
                    lbl = f"{pw['stars']} ({format_p_value(pw.get('p_adjusted_holm'))})" if len(shown) <= 2 else pw["stars"]
                    add_significance_bracket(ax, min(i1, i2), max(i1, i2), cur_y, 0.022 * span, lbl, fontsize=ann_pt)
                    cur_y += step
                ax.set_ylim(y_lo, cur_y + 0.07 * span)

        omni = stats.get("omnibus") or {}
        t_lbls = {"one_way_anova": "ANOVA", "welch_anova": "Welch ANOVA", "kruskal_wallis": "Kruskal-Wallis", "welch_t": "Welch t", "student_t": "Student t", "mann_whitney_u": "Mann-Whitney U"}
        e_syms = {"eta_squared": "η²", "epsilon_squared": "ε²", "cohens_d": "d", "cliffs_delta": "δ"}
        header_parts = []
        if omni.get("p_value") is not None:
            raw_t = str(omni.get("primary_test", ""))
            eff_n, eff_v = omni.get("effect_size_name"), omni.get("effect_size")
            eff_txt = f", {e_syms.get(str(eff_n), str(eff_n))}={float(eff_v):.2f}" if (eff_n and eff_v is not None) else ""
            if raw_t == "welch_anova" and omni.get("statistic") is not None and omni.get("df1") is not None and omni.get("df2") is not None:
                header_parts.append(f"Welch F({int(omni['df1'])},{float(omni['df2']):.1f})={float(omni['statistic']):.2f}, {format_p_value(omni['p_value'])}{eff_txt}")
            else:
                header_parts.append(f"{t_lbls.get(raw_t, raw_t.replace('_', ' ').title())}: {format_p_value(omni['p_value'])}{eff_txt}")
        if stats["assumptions"]["small_sample_warning"]:
            header_parts.append("n<5/组: 原始点" if language == "zh" else "n<5/grp: raw points")
        elif eb_mode == "mean_ci95":
            header_parts.append("菱形: 均值 ± 95% CI" if language == "zh" else "Diamond: Mean ± 95% CI")
        else:
            header_parts.append("箱线: 中位数与 IQR" if language == "zh" else "Box: Median & IQR")
        if header_parts:
            joined = " | ".join(header_parts)
            htxt = "\n".join(header_parts) if (len(header_parts) > 1 and (panel_w_mm < 115.0 or len(joined) > 40)) else joined
            htxt_w, htxt_fs = _wrap_title_for_width(_txt(htxt), width_mm=max(34.0, panel_w_mm * 0.72), fontsize_pt=max(min_pt, ann_pt - 0.3), min_font_pt=min_pt)
            ax.set_title(htxt_w, loc="center" if ncols_layout >= 3 else "right", fontsize=htxt_fs, pad=5, color="#333333")

    elif ctype == "scatter_regression":
        from matplotlib.lines import Line2D  # type: ignore

        xs, ys = np.asarray(payload["_xs"], dtype=float), np.asarray(payload["_ys"], dtype=float)
        hs, groups = payload["_hs"], payload["_groups"]
        colors, markers = payload["active_colors"], payload["active_markers"]
        linestyles = payload.get("_group_linestyles") or ["-"] * len(groups)
        stats, variant = payload["plotted_stats"], payload["variant"]
        per_group_stats = stats.get("per_group_stats") or {}
        x_is_log, y_is_log = payload.get("x_scale") == "log", payload.get("y_scale") == "log"
        use_by_group = (stats.get("fit_mode") == "by_group") and len(per_group_stats) >= 2
        custom_handles: List[Any] = []

        if len(groups) == 1 and variant == "hexbin_or_alpha_binned" and len(xs) > 500:
            pm = (xs > 0 if x_is_log else np.ones(len(xs), dtype=bool)) & (ys > 0 if y_is_log else np.ones(len(ys), dtype=bool))
            if np.any(pm):
                hb = ax.hexbin(xs[pm], ys[pm], gridsize=24, xscale="log" if x_is_log else "linear", yscale="log" if y_is_log else "linear", cmap="cividis", mincnt=1, linewidths=0.15, alpha=0.88, zorder=1)
                cb = ax.figure.colorbar(hb, ax=ax, pad=0.02, shrink=0.82)
                cb.set_label(_txt("观测频数" if language == "zh" else "Observation count"), fontsize=ann_pt)
                cb.ax.tick_params(labelsize=ann_pt)
        else:
            for gi, g in enumerate(groups):
                mask = [h == g for h in hs]
                gx, gy = xs[mask], ys[mask]
                ax.scatter(
                    gx, gy, color=colors[gi], marker=markers[gi], s=12 if len(gx) > 300 else 22,
                    alpha=0.42 if len(gx) > 300 else 0.78, edgecolors="#FFFFFF", linewidths=0.35,
                    label=None if use_by_group else (_txt(f"{_short_label(g, 18)} (n={len(gx)})") if len(groups) > 1 else None), zorder=2,
                )

        fit_x_parts, fit_y_parts, used_log_x_fit = [], [], False
        no_reg_fit = stats.get("fit_mode") == "none"
        if use_by_group:
            for gi, g in enumerate(groups):
                mask = [h == g for h in hs]
                gx, gy = xs[mask], ys[mask]
                gs = per_group_stats.get(g)
                res_xy = None
                if gs and len(gx) >= 3:
                    if x_is_log and gs.get("log10_x_ols"):
                        res_xy = _plot_ols_band(ax, gx, gy, gs["log10_x_ols"], fit_in_log10_x=True, x_is_log=x_is_log, y_is_log=y_is_log, color=colors[gi], linestyle=linestyles[gi], linewidth=jspec["data_line_pt"] + 0.15, band_alpha=0.12, n_grid=80)
                        if res_xy is not None:
                            used_log_x_fit = True
                    if res_xy is None and gs.get("ols"):
                        res_xy = _plot_ols_band(ax, gx, gy, gs["ols"], fit_in_log10_x=False, x_is_log=x_is_log, y_is_log=y_is_log, color=colors[gi], linestyle=linestyles[gi], linewidth=jspec["data_line_pt"] + 0.15, band_alpha=0.12, n_grid=80)
                    if res_xy is not None:
                        fit_x_parts.append(res_xy[0])
                        fit_y_parts.append(res_xy[1])
                has_fit = res_xy is not None
                lbl_m = f"{_short_label(g, 16)} (n={len(gx)})"
                if has_fit and gs and len(per_group_stats) <= 4:
                    gb = float(gs["ols"]["slope"])
                    lbl_m = f"{lbl_m}\nr={float(gs['pearson_r']):.2f}, m={gb:+.2f}" if (0.05 <= abs(gb) < 100.0) else f"{lbl_m}\nr={float(gs['pearson_r']):.2f}, m={gb:+.2g}"
                custom_handles.append(Line2D([0], [0], color=colors[gi], linestyle=linestyles[gi] if has_fit else "None", linewidth=(jspec["data_line_pt"] + 0.15) if has_fit else 0.0, marker=markers[gi], markerfacecolor=colors[gi], markeredgecolor="#FFFFFF", markeredgewidth=0.4, markersize=4.8, label=_txt(lbl_m)))
        elif not no_reg_fit:
            res_xy = None
            if x_is_log and stats.get("log10_x_ols"):
                res_xy = _plot_ols_band(ax, xs, ys, stats["log10_x_ols"], fit_in_log10_x=True, x_is_log=x_is_log, y_is_log=y_is_log, color="#D55E00", linewidth=jspec["data_line_pt"] + 0.2, band_alpha=0.18, label=_txt("log10(x) OLS ± 95% CI"), n_grid=120)
                if res_xy is not None:
                    used_log_x_fit = True
            if res_xy is None and stats.get("ols"):
                res_xy = _plot_ols_band(ax, xs, ys, stats["ols"], fit_in_log10_x=False, x_is_log=x_is_log, y_is_log=y_is_log, color="#D55E00", linewidth=jspec["data_line_pt"] + 0.2, band_alpha=0.18, label=_txt("OLS fit ± 95% CI"), n_grid=120)
            if res_xy is not None:
                fit_x_parts.append(res_xy[0])
                fit_y_parts.append(res_xy[1])

        if x_is_log:
            ax.set_xscale("log")
        if y_is_log:
            ax.set_yscale("log")
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.grid(True, linestyle="--", alpha=0.45)
        ax.set_axisbelow(True)

        ranked_corners = _pick_emptiest_corners(xs, ys, x_is_log=x_is_log, y_is_log=y_is_log, line_xs=np.concatenate(fit_x_parts) if fit_x_parts else None, line_ys=np.concatenate(fit_y_parts) if fit_y_parts else None)
        if "pearson_r" in stats:
            log_excl = (payload.get("log_scale_excluded_nonpositive") or {}).get("total_rows_excluded_on_log_axis", 0)
            n_line = f"n = {stats['n']}" + (f" ({log_excl} <=0 omitted)" if log_excl > 0 else "")
            if use_by_group:
                pooled_r = float(stats["pearson_r"])
                sep = "\n" if ncols_layout >= 3 else " | "
                h_txt = f"分组 OLS ({n_line}){sep}合并 r={pooled_r:.2f}" if language == "zh" else f"By-group OLS ({n_line}){sep}Pooled r={pooled_r:.2f}"
                ax.set_title(_txt(h_txt), loc="center" if ncols_layout >= 3 else "right", fontsize=max(min_pt, ann_pt - (0.5 if ncols_layout >= 3 else 0.3)), pad=5, color="#333333")
            else:
                if ncols_layout >= 3:
                    badge = (
                        f"{n_line}\nr = {stats['pearson_r']:.3f}, ρ = {stats['spearman_rho']:.3f}"
                        if no_reg_fit
                        else (
                            f"{n_line}\nρ = {stats['spearman_rho']:.3f} ({format_p_value(stats['spearman_p'])})\nlog10 R² = {stats['log10_x_ols']['r_squared']:.3f}"
                            if (used_log_x_fit and stats.get("log10_x_ols"))
                            else f"{n_line}\nr = {stats['pearson_r']:.3f} ({format_p_value(stats['pearson_p'])})\nρ = {stats['spearman_rho']:.3f}, R² = {stats['ols']['r_squared']:.3f}"
                        )
                    )
                else:
                    badge = (
                        f"{n_line}\nPearson r = {stats['pearson_r']:.3f}\nSpearman ρ = {stats['spearman_rho']:.3f}"
                        if no_reg_fit
                        else (
                            f"{n_line}\nSpearman ρ = {stats['spearman_rho']:.3f} ({format_p_value(stats['spearman_p'])})\nOLS log10(x) R² = {stats['log10_x_ols']['r_squared']:.3f}\nLinear r = {stats['pearson_r']:.3f}"
                            if (used_log_x_fit and stats.get("log10_x_ols"))
                            else f"{n_line}\nPearson r = {stats['pearson_r']:.3f} ({format_p_value(stats['pearson_p'])})\nSpearman ρ = {stats['spearman_rho']:.3f}\nR² = {stats['ols']['r_squared']:.3f}"
                        )
                    )
                _, bx, by, bha, bva, _ = ranked_corners[0]
                b_fs = max(min_pt - 0.3, ann_pt - (0.6 if ncols_layout >= 3 else 0.3))
                ax.text(bx, by, _txt(badge), transform=ax.transAxes, va=bva, ha=bha, fontsize=b_fs, bbox={"boxstyle": "round,pad=0.22", "facecolor": "#FFFFFF", "edgecolor": "#CCCCCC", "alpha": 0.92}, zorder=6)

        if len(groups) > 1:
            lkw: Dict[str, Any] = {"labelspacing": 0.45 if use_by_group else 0.35}
            if custom_handles:
                lkw["handles"] = custom_handles
            leg_loc, _, _, _, _, leg_occ = ranked_corners[0 if use_by_group else 1]
            if len(groups) >= 4 or ncols_layout >= 3 or leg_occ > 0.015:
                _place_external_legend(ax, len(groups), max(min_pt, ann_pt - 0.3), **lkw)
            else:
                ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.92, edgecolor="#DDDDDD", fontsize=max(min_pt, ann_pt - 0.3), loc=leg_loc, handlelength=1.6, **lkw)

    elif ctype == "distribution":
        variant, vals = payload["variant"], np.asarray(payload["_vals"], dtype=float)
        by_grp, groups, colors, stats = payload["_by_grp"], payload["_groups"], payload["active_colors"], payload["plotted_stats"]
        _, _, linestyles = _get_palette_items(palettes, payload["palette_key"], len(groups))
        if variant == "ecdf":
            if len(groups) > 1:
                for gi, g in enumerate(groups):
                    gv = np.sort(np.asarray(by_grp[g], dtype=float))
                    ax.step(gv, np.arange(1, len(gv) + 1) / len(gv), where="post", color=colors[gi], linestyle=linestyles[gi], linewidth=jspec["data_line_pt"], label=_txt(f"{_short_label(g, 16)} (n={len(gv)})"))
                _place_external_legend(ax, len(groups), ann_pt)
            else:
                sv = np.sort(vals)
                ax.step(sv, np.arange(1, len(sv) + 1) / len(sv), where="post", color=colors[0], linewidth=jspec["data_line_pt"])
            ax.set_ylim(0.0, 1.04)
            ax.set_ylabel(_txt("累积概率" if language == "zh" else "Cumulative probability"))
        else:
            ax.hist(vals, bins="auto", density=True, color=colors[0], alpha=0.38, edgecolor=colors[0], linewidth=0.7, zorder=2)
            from scipy.stats import gaussian_kde  # type: ignore

            if len(vals) >= 4 and np.std(vals) > 0:
                xg = np.linspace(float(np.min(vals)), float(np.max(vals)), 180)
                ax.plot(xg, gaussian_kde(vals)(xg), color=colors[0], linewidth=jspec["data_line_pt"] + 0.2, zorder=3)
            ax.axvspan(stats["q25"], stats["q75"], color="#E69F00", alpha=0.14, zorder=1, label=_txt("IQR (Q25–Q75)"))
            ax.axvline(stats["median"], color="#1A1A1A", linestyle="-", linewidth=1.2, zorder=4, label=_txt(f"{'中位数' if language == 'zh' else 'Median'} = {stats['median']:.2f}"))
            ax.axvline(stats["mean"], color="#D55E00", linestyle="--", linewidth=1.1, zorder=4, label=_txt(f"{'均值' if language == 'zh' else 'Mean'} = {stats['mean']:.2f}"))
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
            plot_mat = np.ma.masked_where(np.triu(np.ones((m, m), dtype=bool), k=1), mat)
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
                    if (use_lower_tri and j > i) or math.isnan(mat[i, j]):
                        continue
                    val = mat[i, j]
                    if m <= 9:
                        txt = f"{val:.2f}"
                    elif i == j:
                        txt = "1.0"
                    else:
                        rt = f"{val:.1f}"
                        txt = "0" if rt in ("-0.0", "0.0") else (rt[1:] if rt.startswith("0.") else ("-" + rt[2:] if rt.startswith("-0.") else rt))
                    if i != j and not math.isnan(pmat[i, j]) and pmat[i, j] < 0.01 and m <= 8:
                        txt += "*"
                    ax.text(j, i, txt, ha="center", va="center", color="#FFFFFF" if abs(val) > 0.55 else "#1A1A1A", fontsize=cell_fs)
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
        scores, loadings = np.asarray(payload["_scores"], dtype=float), np.asarray(payload["_loadings"], dtype=float)
        used_feats, groups, aligned_groups = payload["_used_features"], payload["_groups"], payload["_aligned_groups"]
        colors, markers = payload["active_colors"], payload["active_markers"]
        for gi, g in enumerate(groups):
            pts = scores[[ag == g for ag in aligned_groups]]
            ax.scatter(pts[:, 0], pts[:, 1], color=colors[gi], marker=markers[gi], s=22 if len(scores) <= 300 else 12, alpha=0.78, edgecolors="#FFFFFF", linewidths=0.35, label=_txt(f"{_short_label(g, 18)} (n={len(pts)})") if len(groups) > 1 else None, zorder=2)
        if len(loadings) >= 2 and len(scores) > 0:
            max_r = float(np.percentile(np.hypot(scores[:, 0], scores[:, 1]), 90)) or 1.0
            mags = [math.hypot(loadings[0, j], loadings[1, j]) for j in range(len(used_feats))]
            top_idx = sorted(range(len(used_feats)), key=lambda j: mags[j], reverse=True)[: min(payload["top_loadings"], 5 if len(used_feats) > 8 else 6)]
            scale = 0.60 * max_r / (max((mags[j] for j in top_idx), default=1.0) or 1.0)
            x_span, y_span = max(1e-6, float(np.max(scores[:, 0]) - np.min(scores[:, 0]))), max(1e-6, float(np.max(scores[:, 1]) - np.min(scores[:, 1])))
            l_coords, l_texts = [], []
            for j in top_idx:
                vx, vy = float(loadings[0, j]) * scale, float(loadings[1, j]) * scale
                ax.annotate("", xy=(vx, vy), xytext=(0, 0), arrowprops={"arrowstyle": "->", "color": "#222222", "lw": 0.9, "alpha": 0.8}, zorder=4)
                l_coords.append([vx * 1.24, vy * 1.24])
                l_texts.append(_txt(_short_label(used_feats[j], 18)))
            min_dx, min_dy = 0.42 * x_span, 0.16 * y_span
            for _ in range(22):
                moved = False
                for a_i in range(len(l_coords)):
                    for b_i in range(a_i + 1, len(l_coords)):
                        dx, dy = l_coords[a_i][0] - l_coords[b_i][0], l_coords[a_i][1] - l_coords[b_i][1]
                        if abs(dx) < min_dx and abs(dy) < min_dy:
                            sy = 0.55 * (min_dy - abs(dy))
                            l_coords[a_i][1] += sy if dy >= 0 else -sy
                            l_coords[b_i][1] -= sy if dy >= 0 else -sy
                            if abs(dx) < 0.25 * min_dx:
                                sx = 0.06 * x_span
                                l_coords[a_i][0] += sx if dx >= 0 else -sx
                                l_coords[b_i][0] -= sx if dx >= 0 else -sx
                            moved = True
                if not moved:
                    break
            for (lx, ly), ltxt in zip(l_coords, l_texts):
                ax.text(lx, ly, ltxt, fontsize=max(min_pt, ann_pt - 0.3), ha="center", va="center", color="#1A1A1A", bbox={"boxstyle": "round,pad=0.14", "facecolor": "#FFFFFF", "edgecolor": "#E0E0E0", "alpha": 0.88}, zorder=5)
            cxl, cxh = ax.get_xlim()
            cyl, cyh = ax.get_ylim()
            ax.set_xlim(min(cxl, min(c[0] for c in l_coords) - 0.16 * x_span), max(cxh, max(c[0] for c in l_coords) + 0.16 * x_span))
            ax.set_ylim(min(cyl, min(c[1] for c in l_coords) - 0.12 * y_span), max(cyh, max(c[1] for c in l_coords) + 0.12 * y_span))
        ax.axhline(0, color="#BBBBBB", linestyle=":", linewidth=0.7, zorder=1)
        ax.axvline(0, color="#BBBBBB", linestyle=":", linewidth=0.7, zorder=1)
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        if len(groups) > 1:
            _place_external_legend(ax, len(groups), ann_pt)

    elif ctype == "profile_standardized":
        feats = [_txt(f) for f in payload["short_labels"]]
        groups, profiles, colors, markers = payload["_groups"], payload["_profiles"], payload["active_colors"], payload["active_markers"]
        _, _, linestyles = _get_palette_items(palettes, payload["palette_key"], len(groups))
        x_idx = np.arange(len(feats))
        ax.axhline(0.0, color="#666666", linestyle="--", linewidth=0.8, zorder=1)
        for gi, g in enumerate(groups):
            pr = profiles[g]
            ax.fill_between(x_idx, np.asarray(pr["z_q25"], dtype=float), np.asarray(pr["z_q75"], dtype=float), color=colors[gi], alpha=0.14, zorder=2)
            ax.plot(x_idx, np.asarray(pr["z_median"], dtype=float), color=colors[gi], linestyle=linestyles[gi], marker=markers[gi], markersize=4.0, linewidth=jspec["data_line_pt"], label=_txt(f"{_short_label(g, 18)} (n={pr['n']})"), zorder=3)
        ax.set_xticks(x_idx)
        ax.set_xticklabels(feats, rotation=38, ha="right", fontsize=max(min_pt, body_pt - 0.8))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.grid(True, axis="y", linestyle="--", alpha=0.45)
        if len(groups) > 1:
            _place_external_legend(ax, len(groups), ann_pt)
        else:
            ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="#DDDDDD", loc="best")

    elif ctype == "time_series":
        records, groups, colors, markers = payload["_records"], payload["_groups"], payload["active_colors"], payload["active_markers"]
        _, _, linestyles = _get_palette_items(palettes, payload["palette_key"], len(groups))
        is_dt, gap_break = payload["is_datetime"], payload["gap_break"]
        detected_gaps: List[Tuple[Any, Any]] = []
        if gap_break and len(records) >= 3:
            seen_x: Set[float] = set()
            uniq_pts = sorted([(r["x_num"], r["dt"] if is_dt else r["x_num"]) for r in records if not (r["x_num"] in seen_x or seen_x.add(r["x_num"]))], key=lambda t: t[0])
            all_diffs = [uniq_pts[i + 1][0] - uniq_pts[i][0] for i in range(len(uniq_pts) - 1) if uniq_pts[i + 1][0] > uniq_pts[i][0]]
            all_med = sorted(all_diffs)[len(all_diffs) // 2] if all_diffs else 0.0
            if all_med > 0:
                for i in range(len(uniq_pts) - 1):
                    if (uniq_pts[i + 1][0] - uniq_pts[i][0]) > 1.8 * all_med and (uniq_pts[i][1], uniq_pts[i + 1][1]) not in detected_gaps:
                        detected_gaps.append((uniq_pts[i][1], uniq_pts[i + 1][1]))
        for gi, g in enumerate(groups):
            sub = sorted([r for r in records if r["group"] == g], key=lambda d: d["x_num"])
            if not sub:
                continue
            diffs = [sub[i + 1]["x_num"] - sub[i]["x_num"] for i in range(len(sub) - 1) if sub[i + 1]["x_num"] > sub[i]["x_num"]]
            med_d = sorted(diffs)[len(diffs) // 2] if diffs else 0.0
            xs_p, ys_p = [], []
            for i, d in enumerate(sub):
                if gap_break and i > 0 and med_d > 0 and (d["x_num"] - sub[i - 1]["x_num"]) > 1.8 * med_d:
                    xs_p.append(d["dt"] if is_dt else float("nan"))
                    ys_p.append(float("nan"))
                xs_p.append(d["dt"] if is_dt else d["x_num"])
                ys_p.append(d["y"])
            ax.plot(xs_p, ys_p, color=colors[gi], linestyle=linestyles[gi], marker=markers[gi], markersize=3.8, linewidth=jspec["data_line_pt"], label=_txt(f"{_short_label(g, 18)} (n={len(sub)})") if len(groups) > 1 else None)

        for idx_g, (g0, g1) in enumerate(detected_gaps[:4]):
            ax.axvspan(g0, g1, color="#E5E7EB", alpha=0.50, zorder=0, label=_txt("采样间隙" if language == "zh" else "Sampling gap") if idx_g == 0 else None)
        if is_dt:
            ax.figure.autofmt_xdate(rotation=30)
        if payload.get("y_scale") == "log":
            ax.set_yscale("log")
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.grid(True, linestyle="--", alpha=0.45)
        if len(groups) >= 4:
            _place_external_legend(ax, len(groups), ann_pt)
        elif len(groups) > 1:
            ts_loc, _, _, _, _, ts_occ = _pick_emptiest_corners([r["x_num"] for r in records], [r["y"] for r in records], y_is_log=(payload.get("y_scale") == "log"))[0]
            if ts_occ > 0.02:
                _place_external_legend(ax, len(groups), ann_pt)
            else:
                ax.legend(frameon=True, facecolor="#FFFFFF", framealpha=0.90, edgecolor="#DDDDDD", fontsize=max(min_pt, ann_pt - 0.3), loc=ts_loc)

    elif ctype in ("ranked_dot", "bar_zero", "lollipop"):
        items = payload["_items"]
        cats = [_txt(_short_label(k, 22)) for k, _, _ in items][::-1]
        vals = [v for _, v, _ in items][::-1]
        y_pos, col = np.arange(len(cats)), payload["active_colors"][0]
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
        xs, ys, col = np.asarray(payload["_xs"], dtype=float), np.asarray(payload["_ys"], dtype=float), payload["active_colors"][0]
        ax.scatter(xs, ys, color=col, s=16, alpha=0.65, edgecolors="#FFFFFF", linewidths=0.3)
        lo, hi = min(float(np.min(xs)), float(np.min(ys))), max(float(np.max(xs)), float(np.max(ys)))
        ax.plot([lo, hi], [lo, hi], linestyle="--", color="#555555", linewidth=1.0, label="y = x")
        ax.set_xlabel(_txt(payload["x_label_rendered"]))
        ax.set_ylabel(_txt(payload["y_label_rendered"]))
        ax.grid(True, linestyle="--", alpha=0.45)
        ax.legend(frameon=False, loc="upper left")

    for axis_kind, ref_spec in (("h", payload.get("hline")), ("v", payload.get("vline"))):
        if ref_spec is None:
            continue
        refs = ref_spec if isinstance(ref_spec, list) else [ref_spec]
        for ritem in refs:
            rval = ritem.get("value", ritem.get("y" if axis_kind == "h" else "x")) if isinstance(ritem, dict) else ritem
            rlbl = ritem.get("label") if isinstance(ritem, dict) else None
            fv_r, ok_r = try_parse_float(rval)
            if ok_r and fv_r is not None:
                if axis_kind == "h":
                    ax.axhline(fv_r, color="#555555", linestyle=":", linewidth=1.0, zorder=2.2)
                    if rlbl:
                        ax.text(0.98, fv_r, _txt(str(rlbl)), transform=ax.get_yaxis_transform(), va="bottom", ha="right", fontsize=max(min_pt, ann_pt - 0.4), color="#444444")
                else:
                    ax.axvline(fv_r, color="#555555", linestyle=":", linewidth=1.0, zorder=2.2)
                    if rlbl:
                        ax.text(fv_r, 0.98, _txt(str(rlbl)), transform=ax.get_xaxis_transform(), va="top", ha="left", fontsize=max(min_pt, ann_pt - 0.4), color="#444444")

    ptitle = payload.get("panel_title")
    if ptitle and not ax.get_title(loc="right") and not ax.get_title(loc="center"):
        pt_lim = 24 if ncols_layout >= 3 else 36
        pt_w, pt_fs = _wrap_title_for_width(_txt(_short_label(str(ptitle), pt_lim)), width_mm=max(32.0, (fig_width_mm / max(1, ncols_layout)) * 0.68), fontsize_pt=max(min_pt, body_pt - (0.3 if ncols_layout >= 3 else 0.0)), min_font_pt=min_pt)
        ax.set_title(pt_w, loc="center" if ncols_layout >= 3 else "left", fontsize=pt_fs, fontweight="bold", pad=5, color="#1A1A1A")

    add_panel_label(ax, payload["panel_id"], jspec)
    return {"xlim": [round(float(v), 6) for v in ax.get_xlim()], "ylim": [round(float(v), 6) for v in ax.get_ylim()], "xscale": ax.get_xscale(), "yscale": ax.get_yscale()}


# ---------------- Spec Patching, Unified Repro Script & Orchestration ----------------

def _deep_merge_dict(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        out[k] = _deep_merge_dict(out[k], v) if (isinstance(v, dict) and isinstance(out.get(k), dict)) else v
    return out


def apply_spec_patch(spec: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(spec)
    if not isinstance(patch, dict) or not patch:
        return merged

    remaining: Dict[str, Any] = {}
    dot_panel_patches: List[Tuple[int, str, Any]] = []
    for k, v in patch.items():
        m = re.fullmatch(r"panels\[(\d+)\]\.(.+)", str(k))
        if m:
            dot_panel_patches.append((int(m.group(1)), m.group(2), v))
        elif str(k).startswith("data_source."):
            merged.setdefault("data_source", {})[str(k).split(".", 1)[1]] = v
        else:
            remaining[k] = v

    new_preset = remaining.pop("journal_preset", None) or remaining.pop("journal", None)
    if new_preset:
        merged["journal_preset"] = str(new_preset)
        jspec = load_journal_spec(str(new_preset))
        for k_dim, j_k in (("width_mm", "width_mm"), ("height_mm", "default_height_mm"), ("dpi", "dpi")):
            if k_dim not in remaining:
                merged[k_dim] = jspec[j_k]

    for ds_key in ("cleaning_rules", "sql", "table", "sheet"):
        if ds_key in remaining:
            val = remaining.pop(ds_key)
            ds_obj = merged.setdefault("data_source", {})
            ds_obj[ds_key] = _deep_merge_dict(ds_obj[ds_key], val) if (isinstance(val, dict) and isinstance(ds_obj.get(ds_key), dict)) else val

    def _merge_panel(base_p: Dict[str, Any], delta_p: Dict[str, Any]) -> Dict[str, Any]:
        out_p = _deep_merge_dict(base_p, delta_p)
        for axis in ("x", "y"):
            if axis in delta_p and delta_p[axis] != base_p.get(axis):
                if f"{axis}_label" not in delta_p:
                    out_p.pop(f"{axis}_label", None)
                if f"{axis}_unit" not in delta_p:
                    out_p.pop(f"{axis}_unit", None)
        return out_p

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
                idx_m = int(key) if (str(key).isdigit() and 0 <= int(key) < len(panels)) else next((pi for pi, p in enumerate(panels) if str(p.get("panel_id", "")).upper() == str(key).upper()), None)
                if idx_m is not None:
                    panels[idx_m] = _merge_panel(panels[idx_m], pdelta)
                else:
                    new_p = dict(pdelta)
                    new_p.setdefault("panel_id", str(key))
                    panels.append(new_p)
        elif isinstance(panels_patch, list):
            for item in panels_patch:
                if not isinstance(item, dict):
                    continue
                pdelta = dict(item)
                idx_hint, pid_hint = pdelta.pop("index", None), pdelta.get("panel_id")
                idx_m = idx_hint if (isinstance(idx_hint, int) and 0 <= idx_hint < len(panels)) else (next((pi for pi, p in enumerate(panels) if str(p.get("panel_id", "")).upper() == str(pid_hint).upper()), None) if pid_hint is not None else None)
                if idx_m is not None:
                    panels[idx_m] = _merge_panel(panels[idx_m], pdelta)
                else:
                    panels.append(pdelta)

    for idx, field_name, val in dot_panel_patches:
        if 0 <= idx < len(panels):
            panels[idx] = _merge_panel(panels[idx], {field_name: val})
    merged["panels"] = panels
    if panels and isinstance(merged.get("layout"), dict):
        merged["layout"]["panel_labels"] = [p.get("panel_id", "") for p in panels]

    for k, v in remaining.items():
        merged[k] = _deep_merge_dict(merged[k], v) if (isinstance(v, dict) and isinstance(merged.get(k), dict)) else v
    return merged


def emit_multi_repro_script(script_path: Path, specs: Sequence[Dict[str, Any]], skill_scripts_dir: Path) -> None:
    specs_to_embed = []
    for sp in specs:
        sc = copy.deepcopy(sp)
        raw_p = sc.get("data_source", {}).get("path")
        if raw_p and Path(raw_p).exists():
            sc["data_source"]["path"] = str(Path(raw_p).resolve())
        specs_to_embed.append(sc)
    embedded_literal = repr(dumps_strict_json(specs_to_embed))
    code = f'''#!/usr/bin/env python3
"""Standalone reproducible plotting & isolated verification script (seed=42)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

EMBEDDED_SPECS_JSON = {embedded_literal}


def _locate_renderer() -> Path:
    here = Path(__file__).resolve().parent
    env_skill = os.environ.get("SKILL_DIR")
    candidates = ([Path(env_skill) / "scripts"] if env_skill else []) + [
        Path("/skills/weekly-skill/scripts"),
        Path({repr(str(skill_scripts_dir.resolve()))}),
        here,
        here.parent / "scripts",
    ]
    for cand in candidates:
        if (cand / "render_figure.py").exists():
            return cand
    raise FileNotFoundError("Could not locate render_figure.py. Set SKILL_DIR to the sci-data-viz root directory.")


def _resolve_data_path(raw_path: str, input_dir: str | None = None) -> str:
    here = Path(__file__).resolve().parent
    bname = Path(raw_path).name
    candidates = []
    if input_dir:
        in_p = Path(input_dir)
        candidates.append(in_p / bname)
        if in_p.exists():
            for found in in_p.rglob(bname):
                candidates.append(found)
                break
    candidates.extend([Path(raw_path), here / bname, here.parent / "input" / bname, Path("/input") / bname])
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

    p_orig, p_rec = orig.get("panels") or [], recomp.get("panels") or []
    if len(p_orig) != len(p_rec):
        mismatches.append(f"panel_count: orig={{len(p_orig)}} vs recomp={{len(p_rec)}}")
    for idx, (po, pr) in enumerate(zip(p_orig, p_rec)):
        _chk(f"panel_{{po.get('panel_id', idx)}}.plotted_stats", po.get("plotted_stats"), pr.get("plotted_stats"))
    return len(mismatches), max_err, mismatches[:10]


def main() -> None:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Reproduce or verify planned scientific figures from source data.")
    parser.add_argument("--data", default=None, help="Optional override path to source data file")
    parser.add_argument("--input-dir", default=None, help="Optional input directory to locate source data file(s)")
    parser.add_argument("--out-dir", default=str(here), help="Output directory for reproduced artifacts")
    parser.add_argument("--verify", action="store_true", help="Recompute in an isolated temp directory and verify against existing manifest(s)")
    args = parser.parse_args()

    scripts_dir = _locate_renderer()
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from data_io import dumps_strict_json
    from render_figure import render_from_spec

    specs = json.loads(EMBEDDED_SPECS_JSON)
    for sp in specs:
        sp["data_source"]["path"] = str(Path(args.data).resolve()) if args.data else _resolve_data_path(sp["data_source"]["path"], input_dir=args.input_dir)

    if args.verify:
        tot_mis, max_err, all_details, fig_ids = 0, 0.0, [], []
        with tempfile.TemporaryDirectory(prefix="sci_viz_verify_") as td:
            for sp in specs:
                fid = sp.get("figure_id", "fig1")
                fig_ids.append(fid)
                recomp = render_from_spec(sp, Path(td), emit_repro=False)
                orig_p = here / f"{{fid}}_manifest.json"
                if orig_p.exists():
                    nm, me, det = _compare_manifests(json.loads(orig_p.read_text(encoding="utf-8")), recomp)
                    tot_mis += nm
                    max_err = max(max_err, me)
                    all_details.extend(f"{{fid}}: {{d}}" for d in det)
        print(dumps_strict_json({{
            "passed": tot_mis == 0, "figure_id": fig_ids[0] if len(fig_ids) == 1 else fig_ids,
            "figures_verified": fig_ids, "mismatches": tot_mis,
            "max_relative_error": max_err, "mismatch_samples": all_details[:10],
            "recomputed_in_tempdir": True,
        }}))
        sys.exit(0 if tot_mis == 0 else 1)

    exported = {{}}
    out_p = Path(args.out_dir).resolve()
    for sp in specs:
        res = render_from_spec(sp, out_p, emit_repro=False)
        exported[res["figure_id"]] = res["exported_files"]
    print(dumps_strict_json(exported if len(specs) > 1 else next(iter(exported.values()))))


if __name__ == "__main__":
    main()
'''
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(code, encoding="utf-8")


def render_from_spec(spec: Dict[str, Any], out_dir: Path, *, emit_repro: bool = True) -> Dict[str, Any]:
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
    raw = load_tabular(ds_cfg["path"], fmt=ds_cfg.get("format"), table=ds_cfg.get("table") or ds_cfg.get("sheet"), sql=ds_cfg.get("sql"))
    cleaned = apply_cleaning_rules(raw["columns"], raw["rows"], ds_cfg.get("cleaning_rules") or {})

    prepared = [_prepare_panel_data(p, cleaned["rows"], palettes, language=lang) for p in (spec.get("panels") or [])]
    layout = spec.get("layout") or {}
    nrows = int(layout.get("nrows", 1 if len(prepared) <= 3 else 2))
    ncols = int(layout.get("ncols", max(1, math.ceil(len(prepared) / max(1, nrows)))))

    repro_path = out_dir / "reproduce_figure.py"
    png_path, pdf_path, svg_path = out_dir / f"{fig_id}.png", out_dir / f"{fig_id}.pdf", out_dir / f"{fig_id}.svg"
    exported_files: Dict[str, Optional[str]] = {
        "png": str(png_path), "pdf": str(pdf_path), "svg": str(svg_path),
        "manifest": str(out_dir / f"{fig_id}_manifest.json"),
        "caption": str(out_dir / f"{fig_id}_caption.md"),
        "repro_script": str(repro_path),
    }

    style_meta = configure_matplotlib(preset=preset, language=lang, contains_cjk=_detect_rendered_cjk(spec, prepared))
    primary_charmap = style_meta.get("_primary_charmap") or None
    fig = plt.figure(figsize=(mm_to_inches(width_mm), mm_to_inches(height_mm)), dpi=dpi, constrained_layout=True)
    axes = fig.subplots(nrows, ncols, squeeze=False)
    flat_axes = [axes[r][c] for r in range(nrows) for c in range(ncols)]

    for idx, payload in enumerate(prepared):
        payload["rendered_axes"] = _draw_panel_mpl(
            flat_axes[idx], payload, jspec, palettes,
            language=lang, primary_charmap=primary_charmap, fig_width_mm=width_mm, ncols_layout=ncols,
        )
    for extra_idx in range(len(prepared), len(flat_axes)):
        flat_axes[extra_idx].set_visible(False)

    if spec.get("title"):
        wrapped_title, title_fs = _wrap_title_for_width(normalize_mpl_text(spec["title"], primary_charmap), width_mm=width_mm, fontsize_pt=jspec["title_pt"] + 0.5, min_font_pt=jspec["min_font_pt"])
        fig.suptitle(wrapped_title, fontsize=title_fs, fontweight="bold")

    with _warnings.catch_warnings(record=True) as caught_warns:
        _warnings.simplefilter("always")
        layout_audit = audit_figure_layout(fig)
        fig.savefig(png_path, dpi=dpi, facecolor="#FFFFFF")
        fig.savefig(pdf_path, facecolor="#FFFFFF")
        fig.savefig(svg_path, facecolor="#FFFFFF")

    font_audit = audit_figure_glyphs(fig, style_meta["font_stack"], mpl_warnings=[str(w.message) for w in caught_warns])
    plt.close(fig)

    warnings: List[str] = []
    if font_audit.get("status") == "fail":
        warnings.append(f"Font glyph audit FAILED (missing_glyphs={font_audit.get('missing_glyph_count', 0)}, lastresort={font_audit.get('lastresort_font_detected')}).")
    for p in prepared:
        for pw in p.get("warnings", []):
            if pw not in warnings:
                warnings.append(pw)

    panel_color_audits = {
        p["panel_id"]: audit_palette(p["active_colors"], markers=p.get("active_markers"), linestyles=p.get("active_linestyles"))
        for p in prepared if p.get("active_colors")
    }
    clean_panels = [{k: v for k, v in p.items() if not k.startswith("_")} for p in prepared]

    manifest: Dict[str, Any] = {
        "schema_version": "3.2.0",
        "figure_id": fig_id,
        "title": spec.get("title", fig_id),
        "caption": spec.get("caption"),
        "language": lang,
        "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "render_backend": "matplotlib",
        "deterministic_seed": 42,
        "export_spec": {
            "journal_preset": preset, "width_mm": width_mm, "height_mm": height_mm, "dpi": dpi,
            "font_stack": style_meta.get("font_stack", []), "font_embedding": jspec["font_embedding"],
        },
        "data_source": {
            "path": raw["path"], "sha256": raw["sha256"], "format": raw["format"], "encoding": raw["encoding"],
            "table": raw.get("table"), "sql": raw.get("sql"), "n_raw": cleaned["n_raw"], "n_clean": cleaned["n_clean"],
            "cleaning_rules": cleaned["rules_applied"], "change_log": cleaned["change_log"],
        },
        "caption_context": spec.get("caption_context") or {},
        "panels": clean_panels,
        "color_audits": panel_color_audits,
        "font_audit": font_audit,
        "layout_audit": layout_audit,
        "exported_files": exported_files,
        "warnings": warnings,
    }
    Path(exported_files["manifest"]).write_text(dumps_strict_json(manifest), encoding="utf-8")
    Path(exported_files["caption"]).write_text(build_caption(manifest, language=lang), encoding="utf-8")
    if emit_repro:
        emit_multi_repro_script(repro_path, [spec], SCRIPT_DIR)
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
        spec = apply_spec_patch(spec, json.loads(pp.read_text(encoding="utf-8")) if pp.exists() else json.loads(args.spec_patch))
    manifest = render_from_spec(spec, Path(args.out_dir))
    print(dumps_strict_json({
        "status": "ok", "figure_id": manifest["figure_id"], "exported_files": manifest["exported_files"],
        "font_audit_status": manifest["font_audit"].get("status"), "layout_audit_status": manifest["layout_audit"].get("status"), "warnings": manifest["warnings"],
    }))


if __name__ == "__main__":
    main()
