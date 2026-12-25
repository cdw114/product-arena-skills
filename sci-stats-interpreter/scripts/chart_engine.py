"""Chart selection decision matrix and Matplotlib scientific figure renderer."""

from __future__ import annotations

import math
import os
import random
import tempfile
import textwrap
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .math_core import is_finite, mean, quantile, stdev, t_ppf
from .sqlite_audit import sha256_file

OKABE_ITO = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#F0E442", "#333333"]

_CJK_FONTS = [
    "Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Sans CJK TC", "Noto Sans SC", "Noto Serif CJK SC",
    "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "Source Han Sans SC", "Source Han Sans CN",
    "Droid Sans Fallback", "AR PL UMing CN", "AR PL UKai CN",
]

_CHART_RULES: Dict[str, Tuple[str, str, str]] = {
    "paired_two_conditions": ("paired_slopegraph_with_mean_ci", "Slopegraph shows paired trajectories + summary.", "Unpaired bar chart"),
    "bivariate_correlation": ("scatter_with_ols_trend_and_95ci", "Scatter + trend shows linearity and leverage.", "Dichotomized bar"),
    "ols_regression": ("observed_vs_predicted_and_residuals", "Obs-vs-Pred & Residual panels audit fit.", "R^2 bar"),
    "correlation_heatmap": ("diverging_correlation_heatmap_with_annotations", "Diverging heatmap summarizes rank correlations.", "Raw table"),
    "categorical_contingency": ("grouped_proportion_bar_with_wilson_95ci", "Proportion bars with Wilson CIs and n/N.", "3D pie chart"),
}


def recommend_chart(design: str, n_total: int = 0, n_groups: int = 0, skewed: bool = False, has_outliers: bool = False) -> Dict[str, Any]:
    if design in ("two_independent_groups", "k_independent_groups"):
        chart = "boxplot_with_subsample_jitter_and_mean_ci" if n_total >= 300 else "boxplot_plus_raw_jitter_and_mean_ci"
        why, rej = f"Boxplot + mean/CI + jitter ({n_groups} groups, N={n_total}).", ["Dynamite bar", "Pie chart"]
    elif design in _CHART_RULES:
        chart, why, r0 = _CHART_RULES[design]
        rej = [r0]
    else:
        chart, why, rej = "distribution_summary_boxplot", "Distribution boxplot.", ["Dynamite bar"]
    return {"design": design, "recommended_chart": chart, "rationale": why + (" Raw points kept." if (skewed or has_outliers) else ""), "rejected_alternatives": rej}


def _ensure_mplconfigdir() -> None:
    cur = os.environ.get("MPLCONFIGDIR")
    if cur:
        try:
            p = Path(cur)
            p.mkdir(parents=True, exist_ok=True)
            pr = p / ".probe"
            pr.write_text("ok", encoding="utf-8")
            pr.unlink(missing_ok=True)
            return
        except Exception:
            pass
    fb = Path(tempfile.gettempdir()) / f"sci_stats_mpl_{os.getuid()}"
    fb.mkdir(parents=True, exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(fb)
    os.environ.setdefault("XDG_CACHE_HOME", str(fb))


def _configure_fonts(plt: Any, all_text: str) -> Dict[str, Any]:
    import matplotlib.font_manager as fm
    from matplotlib.ft2font import FT2Font

    by_name: Dict[str, List[str]] = {}
    for e in fm.fontManager.ttflist:
        by_name.setdefault(e.name, []).append(e.fname)
    detected = [c for c in _CJK_FONTS if c in by_name]
    cjk_needed = any((0x4E00 <= ord(c) <= 0x9FFF) or (0x3400 <= ord(c) <= 0x4DBF) or (0x3000 <= ord(c) <= 0x303F) or (0xFF00 <= ord(c) <= 0xFFEF) for c in all_text)
    if cjk_needed and not detected:
        cjk_toks = ("cjk", "noto", "wqy", "wenquanyi", "sourcehan", "droidsansfallback", "uming", "ukai")
        added = 0
        for root_s in ("/usr/share/fonts", "/usr/local/share/fonts"):
            rp = Path(root_s)
            if not rp.is_dir():
                continue
            for fp in sorted(rp.rglob("*")):
                if fp.suffix.lower() in (".ttc", ".otf", ".ttf") and any(t in fp.name.lower() for t in cjk_toks):
                    try:
                        fm.fontManager.addfont(str(fp))
                        added += 1
                    except Exception:
                        pass
                    if added >= 6:
                        break
            if added >= 6:
                break
        if added:
            by_name.clear()
            for e in fm.fontManager.ttflist:
                by_name.setdefault(e.name, []).append(e.fname)
            detected = [c for c in _CJK_FONTS if c in by_name]
            if not detected:
                detected = [nm for nm, fs in by_name.items() if any(t in nm.lower() for t in ("cjk", "noto", "wenquanyi", "han", "hei", "song"))][:3]
    stack = (detected[:3] + ["DejaVu Sans"]) if (cjk_needed and detected) else (["DejaVu Sans"] + detected[:2])
    plt.rcParams.update({"font.family": "sans-serif", "font.sans-serif": stack, "axes.unicode_minus": False, "font.size": 10, "axes.spines.top": False, "axes.spines.right": False, "pdf.fonttype": 42, "svg.fonttype": "none"})

    loaded = []
    for fn in stack:
        if by_name.get(fn):
            try:
                loaded.append(FT2Font(by_name[fn][0]))
            except Exception:
                pass
    missing = [ch for ch in sorted({c for c in all_text if not c.isspace()}) if loaded and not any(ft.get_char_index(ord(ch)) != 0 for ft in loaded)]
    warns = (["CJK characters present, no CJK font detected."] if (cjk_needed and not detected) else []) + ([f"{len(missing)} glyph(s) missing: {''.join(missing[:20])}"] if missing else [])
    return {"cjk_needed": cjk_needed, "detected_cjk_fonts": detected[:6], "selected_font_stack": stack, "missing_glyphs": missing[:30], "font_audit_status": "pass" if not missing else "warn_missing_glyphs", "warnings": warns}


def _wrap(text: str, width: int) -> str:
    return "\n".join(sub for ln in str(text or "").splitlines() for sub in ([ln] if len(ln) <= width else (textwrap.wrap(ln, width=width, break_long_words=False, break_on_hyphens=False) or [ln])))


def _bulk_ylim(vals: Sequence[float]) -> Optional[Tuple[float, float, List[float]]]:
    if len(vals) < 8:
        return None
    s = sorted(vals)
    q1, med, q3 = quantile(s, 0.25), quantile(s, 0.5), quantile(s, 0.75)
    iqr = q3 - q1
    if iqr <= 1e-12:
        return None
    lo_f, hi_f = med - 10.0 * iqr, med + 10.0 * iqr
    ext = [v for v in s if v < lo_f or v > hi_f]
    bulk = [v for v in s if lo_f <= v <= hi_f]
    if not ext or len(bulk) < 5:
        return None
    bmin, bmax = min(bulk), max(bulk)
    sp = max(1e-6, bmax - bmin)
    return bmin - 0.14 * sp, bmax + 0.18 * sp, ext


def render_analysis_chart(design: str, payload: Dict[str, Any], title: str, subtitle: str, xlabel: str, ylabel: str, out_stem: str | Path, seed: int = 42, lang: str = "en") -> Dict[str, Any]:
    stem, is_zh = Path(out_stem), (lang == "zh")
    L = lambda zh, en: zh if is_zh else en
    stem.parent.mkdir(parents=True, exist_ok=True)
    rationale = recommend_chart(design, int(payload.get("n_total", 0)), int(payload.get("n_groups", 0)), bool(payload.get("skewed")), bool(payload.get("has_outliers")))

    _ensure_mplconfigdir()
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    texts = [title, subtitle, xlabel, ylabel] + (["均值 组中位数 观测值 拟合值 残差 趋势 比例 相关系数"] if is_zh else [])
    for k in ("grouped", "row_proportions"):
        if isinstance(payload.get(k), dict):
            texts.extend(map(str, payload[k].keys()))
    for k in ("conditions", "col_levels", "columns"):
        if isinstance(payload.get(k), (list, tuple)):
            texts.extend(map(str, payload[k]))

    font_audit = _configure_fonts(plt, " ".join(texts))
    rng = random.Random(seed)
    axis_note: Optional[str] = None

    if design == "ols_regression":
        fig, (ax, ax_res) = plt.subplots(1, 2, figsize=(10.6, 4.8), dpi=300)
    elif design == "correlation_heatmap":
        side = max(6.2, min(11.0, 0.72 * max(3, len(payload.get("columns", []))) + 2.8))
        fig, ax = plt.subplots(figsize=(side, side * 0.88), dpi=300)
        ax_res = None
    else:
        fig, ax = plt.subplots(figsize=(8.6, 5.4), dpi=300)
        ax_res = None

    if design in ("two_independent_groups", "k_independent_groups", "repeated_k_conditions"):
        grouped = payload["grouped"]
        names = list(grouped.keys())
        data = [grouped[g] for g in names]
        bp = ax.boxplot(data, positions=list(range(1, len(names) + 1)), widths=0.45, patch_artist=True, showfliers=False, medianprops={"color": "#111111", "linewidth": 2.0})
        for idx, (patch, vals) in enumerate(zip(bp["boxes"], data)):
            col = OKABE_ITO[idx % len(OKABE_ITO)]
            patch.set(facecolor=col, alpha=0.25, edgecolor=col, linewidth=1.5)
            pts = vals if len(vals) <= 300 else rng.sample(vals, 300)
            ax.scatter([idx + 1 + rng.uniform(-0.16, 0.16) for _ in pts], pts, s=16, color=col, alpha=0.62, edgecolors="none", zorder=3)
            if len(vals) >= 2:
                m, sd = mean(vals), stdev(vals, ddof=1)
                ci_h = t_ppf(0.975, len(vals) - 1) * sd / math.sqrt(len(vals)) if sd > 0 else 0.0
                ax.errorbar(idx + 1.28, m, yerr=ci_h, fmt="D", color="#111111", markerfacecolor="#D55E00", markersize=5.5, capsize=3.5, linewidth=1.5, zorder=5, label=L("均值 ± 95% CI", "Mean ± 95% CI") if idx == 0 else None)
        t_lbls = [f"{g}\n(n={len(grouped[g])})" for g in names]
        ax.set_xticks(list(range(1, len(names) + 1)))
        max_l = max((len(str(g)) for g in names), default=0)
        ax.set_xticklabels(t_lbls, **({"rotation": 16, "ha": "right"} if (max_l > 16 or (len(names) >= 4 and max_l > 12)) else {}))
        ax.set_xlabel(_wrap(xlabel, 52))
        ax.set_ylabel(_wrap(ylabel, 38))
        ax.legend(frameon=False, loc="best")
        zi = _bulk_ylim([v for vals in data for v in vals if is_finite(v)])
        if zi is not None:
            ylo, yhi, ext_v = zi
            ax.set_ylim(ylo, yhi)
            ev_s = ", ".join(f"{v:.4g}" for v in ext_v[:3])
            axis_note = L(f"已缩放至主体区间；{len(ext_v)} 个极端值（{ev_s}）在审计中留痕。", f"Zoomed to bulk range; {len(ext_v)} extreme value(s) ({ev_s}) retained in audit.")
            ax.text(0.01, 0.02, axis_note, transform=ax.transAxes, fontsize=8.5, color="#7A3E00", bbox={"boxstyle": "round,pad=0.3", "facecolor": "#FFF4E0", "edgecolor": "#E69F00", "alpha": 0.92}, zorder=8)

    elif design == "paired_two_conditions":
        c1, c2 = payload["conditions"]
        x1, x2 = payload["x1"], payload["x2"]
        for a, b in zip(x1, x2):
            ax.plot([1, 2], [a, b], color="#888888", alpha=0.42, linewidth=0.9)
        ax.scatter([1] * len(x1), x1, color=OKABE_ITO[0], s=24, zorder=4)
        ax.scatter([2] * len(x2), x2, color=OKABE_ITO[1], s=24, zorder=4)
        ax.plot([1, 2], [mean(x1), mean(x2)], color="#D55E00", linewidth=2.4, marker="D", markersize=6, label=L("组均值", "Group Mean"), zorder=5)
        if payload.get("skewed") or payload.get("has_outliers"):
            ax.plot([1, 2], [quantile(sorted(x1), 0.5), quantile(sorted(x2), 0.5)], color="#009E73", linestyle="--", linewidth=2.2, marker="s", markersize=5.5, label=L("组中位数", "Group Median"), zorder=6)
        ax.set_xticks([1, 2])
        ax.set_xticklabels([f"{c1}\n(n={len(x1)})", f"{c2}\n(n={len(x2)})"])
        ax.set_ylabel(_wrap(ylabel, 38))
        ax.legend(frameon=False, loc="best")

    elif design == "bivariate_correlation":
        xs, ys, grps = payload["xs"], payload["ys"], payload.get("groups")
        if isinstance(grps, list) and len(grps) == len(xs) and 2 <= len(set(grps)) <= 6:
            for g_i, gn in enumerate([g for g in (payload.get("group_order") or list(dict.fromkeys(grps))) if g in set(grps)]):
                gc = OKABE_ITO[g_i % len(OKABE_ITO)]
                gxs, gys = [x for x, g in zip(xs, grps) if g == gn], [y for y, g in zip(ys, grps) if g == gn]
                ax.scatter(gxs, gys, s=22, color=gc, alpha=0.72, edgecolors="none", label=f"{gn} (n={len(gxs)})", zorder=3)
                if len(gxs) >= 5:
                    gmx, gmy = mean(gxs), mean(gys)
                    gsxx = math.fsum((x - gmx) ** 2 for x in gxs)
                    if gsxx > 1e-12 and max(gxs) > min(gxs):
                        gsl = math.fsum((x - gmx) * (y - gmy) for x, y in zip(gxs, gys)) / gsxx
                        ax.plot([min(gxs), max(gxs)], [gmy + gsl * (min(gxs) - gmx), gmy + gsl * (max(gxs) - gmx)], color=gc, linestyle="--", linewidth=1.35, alpha=0.78, zorder=4)
            lcol, llbl = "#222222", L("合并 OLS 趋势", "Pooled OLS trend")
        else:
            ax.scatter(xs, ys, s=20, color=OKABE_ITO[0], alpha=0.6, edgecolors="none")
            lcol, llbl = "#D55E00", L("OLS 线性趋势", "OLS linear trend")
        mx, my = mean(xs), mean(ys)
        sxx = math.fsum((x - mx) ** 2 for x in xs)
        if sxx > 1e-18:
            sl = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
            ax.plot([min(xs), max(xs)], [my + sl * (min(xs) - mx), my + sl * (max(xs) - mx)], color=lcol, linewidth=2.1, label=llbl, zorder=5)
        ax.legend(frameon=False, fontsize=8.5, loc="best")
        ax.set_xlabel(_wrap(xlabel, 52))
        ax.set_ylabel(_wrap(ylabel, 38))

    elif design == "ols_regression":
        xs, ys = payload["xs"], payload["ys"]
        ax.scatter(xs, ys, s=20, color=OKABE_ITO[0], alpha=0.58, edgecolors="none")
        lo_v, hi_v = min(min(xs), min(ys)), max(max(xs), max(ys))
        ax.plot([lo_v, hi_v], [lo_v, hi_v], color="#D55E00", linestyle="--", linewidth=2.0, label=L("理想拟合 (y = x)", "Ideal fit (y = x)"))
        ax.set(xlabel=_wrap(xlabel, 42), ylabel=_wrap(ylabel, 34), title=L("观测值 vs 拟合值", "Observed vs. Predicted"))
        ax.legend(frameon=False, loc="best")
        ax.grid(axis="both", linestyle="--", alpha=0.32)
        if ax_res is not None:
            ax_res.scatter(xs, [y - x for x, y in zip(xs, ys)], s=20, color=OKABE_ITO[2], alpha=0.58, edgecolors="none")
            ax_res.axhline(0.0, color="#D55E00", linestyle="--", linewidth=1.8)
            ax_res.set(xlabel=_wrap(xlabel, 42), ylabel=L("残差（观测 - 拟合）", "Residual (Observed - Predicted)"), title=L("残差 vs 拟合值", "Residuals vs. Fitted"))
            ax_res.grid(axis="both", linestyle="--", alpha=0.32)

    elif design == "correlation_heatmap":
        cols_hm, mat_hm = list(payload["columns"]), payload["matrix"]
        k_hm = len(cols_hm)
        im = ax.imshow([[0.0 if (v is None or not is_finite(v)) else float(v) for v in row] for row in mat_hm], cmap="RdBu_r", vmin=-1.0, vmax=1.0, aspect="auto")
        fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04, label=L("Spearman 秩相关 ρ", payload.get("metric_label", "Spearman rho")))
        ax.set_xticks(list(range(k_hm)))
        ax.set_yticks(list(range(k_hm)))
        ax.set_xticklabels(cols_hm, rotation=32, ha="right", fontsize=9 if k_hm <= 9 else 7.5)
        ax.set_yticklabels(cols_hm, fontsize=9 if k_hm <= 9 else 7.5)
        fs = 8.5 if k_hm <= 7 else (7.0 if k_hm <= 11 else 5.8)
        for i in range(k_hm):
            for j in range(k_hm):
                v = mat_hm[i][j]
                if v is not None and is_finite(v):
                    ax.text(j, i, f"{float(v):.2f}", ha="center", va="center", color="#ffffff" if abs(float(v)) > 0.58 else "#111111", fontsize=fs)
        ax.spines["top"].set_visible(True)
        ax.spines["right"].set_visible(True)

    elif design == "categorical_contingency":
        rp, c0 = payload["row_proportions"], payload["col_levels"][0]
        rl = list(rp.keys())
        props = [rp[r][c0]["proportion"] for r in rl]
        lows = [max(0.0, props[i] - rp[r][c0]["ci95_wilson"][0]) for i, r in enumerate(rl)]
        highs = [max(0.0, rp[r][c0]["ci95_wilson"][1] - props[i]) for i, r in enumerate(rl)]
        xi = list(range(len(rl)))
        bars = ax.bar(xi, props, yerr=[lows, highs], capsize=4, color=[OKABE_ITO[i % len(OKABE_ITO)] for i in xi], alpha=0.82)
        for i, (b, r) in enumerate(zip(bars, rl)):
            ax.text(b.get_x() + b.get_width() / 2, min(1.03, props[i] + highs[i] + 0.03), f"{rp[r][c0]['count']}/{rp[r][c0]['row_total']}", ha="center", va="bottom", fontsize=9)
        ax.set_ylim(0, 1.12)
        ax.set_xticks(xi)
        ax.set_xticklabels(rl, **({"rotation": 16, "ha": "right"} if max((len(str(r)) for r in rl), default=0) > 14 else {}))
        ax.set(xlabel=xlabel, ylabel=L(f"{c0} 比例（95% Wilson CI）", f"Proportion of {c0} (95% Wilson CI)"))

    hdr = f"{_wrap(title, 72)}\n{_wrap(subtitle, 84)}"
    if design == "ols_regression":
        fig.suptitle(hdr, fontsize=10.5, y=0.99)
    else:
        ax.set_title(hdr, fontsize=10.5, pad=12 if design == "correlation_heatmap" else 10)
        if design != "correlation_heatmap":
            ax.grid(axis="y", linestyle="--", alpha=0.35)

    files: List[Dict[str, Any]] = []
    with warnings.catch_warnings(record=True) as cw:
        warnings.simplefilter("always")
        fig.tight_layout(rect=[0, 0, 1, 0.88]) if design == "ols_regression" else fig.tight_layout()
        for ext in ("png", "svg", "pdf"):
            op = stem.with_suffix(f".{ext}")
            fig.savefig(op, dpi=300, bbox_inches="tight", pad_inches=0.12)
            files.append({"path": str(op), "format": ext, "backend": "matplotlib", "sha256": sha256_file(op)})
    plt.close(fig)
    gw = [str(w.message) for w in cw if "glyph" in str(w.message).lower() or "missing from font" in str(w.message).lower()]
    if gw:
        font_audit["font_audit_status"] = "warn_missing_glyphs"
        font_audit["warnings"].extend(gw[:10])
    return {"chart_selection": rationale, "rendered_files": files, "backend_used": "matplotlib", "font_audit": font_audit, "axis_zoom_note": axis_note}
