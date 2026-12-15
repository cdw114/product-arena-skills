#!/usr/bin/env python3
"""Standalone bilingual (ZH/EN) scientific figure caption builder.

Generates a self-contained publication-grade caption directly from a rendered
figure_manifest.json so that readers can interpret every panel, sample size,
unit, error-bar definition, statistical test, cleaning rule, and source file
without consulting external text.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List


def _fmt_p(p: Any) -> str:
    if p is None:
        return "n/a"
    try:
        pf = float(p)
    except (TypeError, ValueError):
        return "n/a"
    if pf < 1e-4:
        return "< 0.0001"
    if pf < 1e-3:
        return f"= {pf:.4f}"
    return f"= {pf:.3f}"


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
    n_raw = ds.get("n_raw")
    n_clean = ds.get("n_clean")
    src_name = Path(ds.get("path", "unknown")).name
    sha_short = str(ds.get("sha256", ""))[:12]
    table = ds.get("table")
    sql = ds.get("sql")
    cleaning_rules = ds.get("cleaning_rules") or {}
    ctx = manifest.get("caption_context") or {}
    panels = manifest.get("panels", [])

    panel_sentences: List[str] = []
    has_sig = False
    error_bar_defs: List[str] = []

    for p in panels:
        pid = p.get("panel_id", "")
        ctype = p.get("chart_type", "")
        stats = p.get("plotted_stats") or {}
        xlab = p.get("x_label_rendered") or p.get("x") or ""
        ylab = p.get("y_label_rendered") or p.get("y") or ""
        eb = p.get("error_bar_definition")
        if eb and eb not in error_bar_defs:
            error_bar_defs.append(str(eb))

        if ctype == "group_comparison":
            desc = stats.get("descriptives") or {}
            n_str = ", ".join(f"{k} (n={v.get('n')})" for k, v in desc.items())
            omni = stats.get("omnibus") or {}
            omni_test = omni.get("primary_test", "group test")
            omni_p = _fmt_p(omni.get("p_value"))
            if p.get("show_significance"):
                has_sig = True
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** 按「{xlab}」分组比较「{ylab}」，同时展示原始个体散点、箱线图（中位数与四分位距 IQR）及汇总误差棒（{eb or '见图例'}）；各组样本量：{n_str}。总体检验采用 {omni_test}（p {omni_p}），组间两两比较经 Holm-Bonferroni 多重校正。"
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Comparison of {ylab} across {xlab} showing individual observations, IQR boxplots, and summary intervals ({eb or 'as labeled'}); group sample sizes: {n_str}. Omnibus test: {omni_test} (p {omni_p}); pairwise comparisons adjusted via Holm-Bonferroni."
                )

        elif ctype == "scatter_regression":
            n_pts = stats.get("n")
            pr = f"{float(stats['pearson_r']):.3f}" if stats.get("pearson_r") is not None else "n/a"
            pp = _fmt_p(stats.get("pearson_p"))
            sr = f"{float(stats['spearman_rho']):.3f}" if stats.get("spearman_rho") is not None else "n/a"
            sp = _fmt_p(stats.get("spearman_p"))
            r2_val = (stats.get("ols") or {}).get("r_squared")
            r2 = f"{float(r2_val):.3f}" if r2_val is not None else "n/a"
            log_excl = (p.get("log_scale_excluded_nonpositive") or {}).get("total_rows_excluded_on_log_axis", 0)
            log_note_zh = f"；注：对数坐标轴无法显示 {log_excl} 条非正值（≤0）观测，统计量仍基于全部 n = {n_pts} 计算" if log_excl > 0 else ""
            log_note_en = f"; note: {log_excl} non-positive observation(s) (<= 0) are omitted on the log axis while statistics use all n = {n_pts}" if log_excl > 0 else ""
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** 「{xlab}」与「{ylab}」的关系散点/密度图（n = {n_pts}），叠加最小二乘（OLS）线性回归线及 95% 均值置信带（Pearson r = {pr}, p {pp}; Spearman ρ = {sr}, p {sp}; R² = {r2}{log_note_zh}）。"
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Relationship between {xlab} and {ylab} (n = {n_pts}) with ordinary least-squares (OLS) fit and 95% mean confidence band (Pearson r = {pr}, p {pp}; Spearman rho = {sr}, p {sp}; R^2 = {r2}{log_note_en})."
                )

        elif ctype == "distribution":
            variant = p.get("variant", "hist_kde_rug")
            n_pts = stats.get("n")
            med = _fmt_num(stats.get("median"), 2)
            iqr = _fmt_num(stats.get("iqr"), 2)
            mean_v = _fmt_num(stats.get("mean"), 2)
            sd_v = _fmt_num(stats.get("sd"), 2)
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** 「{xlab}」分布图（模式：{variant}，n = {n_pts}），标示中位数（{med}，IQR = {iqr}）与均值（{mean_v} ± {sd_v} SD）。"
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Distribution of {xlab} ({variant}, n = {n_pts}), indicating median ({med}, IQR = {iqr}) and mean ({mean_v} +/- {sd_v} SD)."
                )

        elif ctype == "correlation_heatmap":
            method = p.get("method", "pearson")
            n_vars = len(stats.get("columns") or [])
            cmap = p.get("cmap", "RdBu_r")
            vmin, vmax = p.get("vmin", -1.0), p.get("vmax", 1.0)
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** {n_vars} 个数值变量的 {method} 相关系数矩阵热图，采用零中心发散色标（{cmap}，范围 [{vmin}, {vmax}]）并在单元格内标注相关系数值与显著性。"
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Annotated {method} correlation matrix across {n_vars} numerical variables using zero-centered diverging colormap ({cmap}, range [{vmin}, {vmax}])."
                )

        elif ctype == "pca_biplot":
            evr = stats.get("explained_variance_ratio") or [0.0, 0.0]
            pc1 = 100.0 * evr[0] if len(evr) > 0 else 0.0
            pc2 = 100.0 * evr[1] if len(evr) > 1 else 0.0
            n_samp = stats.get("n_samples")
            n_feat = len(stats.get("features") or [])
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** 基于 {n_feat} 个标准化（z-score）特征的主成分分析（PCA）双标图（n = {n_samp}），PC1 与 PC2 分别解释 {pc1:.1f}% 与 {pc2:.1f}% 的方差（累计 {pc1 + pc2:.1f}%），同时叠加主要载荷向量及颜色+形状双重分组编码。"
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Standardized (z-score) PCA biplot across {n_feat} features (n = {n_samp}), with PC1 ({pc1:.1f}%) and PC2 ({pc2:.1f}%) explaining {pc1 + pc2:.1f}% cumulative variance, paired with top loading vectors and redundant color+marker group encoding."
                )

        elif ctype == "profile_standardized":
            n_feat = len(p.get("features") or [])
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** 跨 {n_feat} 个特征的组别标准化（z-score）剖面图，统一不同量纲变量至均值 0、标准差 1 尺度，展示各组中位数与四分位距（IQR）阴影带及颜色+线型+标记三重冗余编码。"
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Multi-feature standardized (z-score) group profile across {n_feat} features (mean=0, SD=1 scale) showing per-group median trajectories with IQR ribbons and redundant color, linestyle, and marker encodings."
                )

        elif ctype == "time_series":
            n_pts = stats.get("n")
            mk = stats.get("mann_kendall") or {}
            mk_str = f"Mann-Kendall tau = {mk.get('tau')}, p {_fmt_p(mk.get('p_value'))}" if mk.get("tau") is not None else ""
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** 「{ylab}」随「{xlab}」变化的时间/有序趋势图（n = {n_pts}），在缺失时间间隙处主动断线而不静默插值"
                    + (f"（{mk_str}）。" if mk_str else "。")
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Ordered/time-series trajectory of {ylab} vs {xlab} (n = {n_pts}) with explicit line breaks across sampling gaps"
                    + (f" ({mk_str})." if mk_str else ".")
                )

        elif ctype in ("ranked_dot", "bar_zero", "lollipop"):
            n_cats = stats.get("n_categories")
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** 「{xlab}」排序比较图（展示 {n_cats} 项，严格保留零基线）及精确数值标注。"
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Ranked categorical comparison of {xlab} ({n_cats} categories shown, strict zero baseline preserved) with direct value annotations."
                )

        elif ctype == "residual_diagnostic":
            r2 = _fmt_num(stats.get("r_squared"), 3)
            rmse = _fmt_num(stats.get("rmse"), 3)
            if lang == "zh":
                panel_sentences.append(
                    f"**({pid})** 模型拟合诊断图（R² = {r2}, RMSE = {rmse}），虚线标示参考基准。"
                )
            else:
                panel_sentences.append(
                    f"**({pid})** Model fit diagnostic panel (R^2 = {r2}, RMSE = {rmse}) with dashed reference line."
                )

    # Assemble provenance & methods paragraph
    clean_note = ctx.get("cleaning_summary") or (
        "保留全部原始观测记录，未静默删除重复或异常值。" if not cleaning_rules.get("drop_exact_duplicates") and not cleaning_rules.get("drop_missing_cols")
        else f"已按显式规则清洗：{json.dumps(cleaning_rules, ensure_ascii=False)}。"
    )
    src_desc = f"`{src_name}`" + (f"（表 `{table}`）" if (table and lang == "zh") else (f" (table `{table}`)" if table else ""))
    if sql:
        src_desc += f"，SQL: `{sql}`" if lang == "zh" else f", SQL: `{sql}`"

    sig_note_zh = "显著性标记（基于校正后 p 值）：* p < 0.05，** p < 0.01，*** p < 0.001，**** p < 0.0001，ns 无统计学显著差异。" if has_sig else ""
    sig_note_en = "Significance notation (adjusted p): * p < 0.05, ** p < 0.01, *** p < 0.001, **** p < 0.0001, ns not significant." if has_sig else ""

    export = manifest.get("export_spec") or {}
    dims_str = f"{export.get('width_mm')} × {export.get('height_mm')} mm, {export.get('dpi')} DPI"

    if lang == "zh":
        lines = [
            f"### 图注 | {title} (`{fig_id}`)",
            "",
            " ".join(panel_sentences),
            "",
            f"**数据来源与口径**：原始数据来自 {src_desc}（SHA-256 前缀 `{sha_short}`），原始记录数 N_raw = {n_raw}，清洗后用于统计与绘图的记录数 N_clean = {n_clean}。{clean_note}",
        ]
        if error_bar_defs:
            lines.append(f"**误差棒/区间定义**：{'; '.join(error_bar_defs)}。")
        if sig_note_zh:
            lines.append(f"**统计检验说明**：{sig_note_zh}")
        lines.append(
            f"**视觉无障碍与导出规格**：采用色觉障碍（CVD）友好配色并辅以形状/线型/数值冗余编码以保障灰度打印可读；物理尺寸 {dims_str}，同步交付矢量格式（PDF/SVG）与可复跑代码。"
        )
    else:
        lines = [
            f"### Figure Caption | {title} (`{fig_id}`)",
            "",
            " ".join(panel_sentences),
            "",
            f"**Data Source & Cleaning**: Derived from {src_desc} (SHA-256 prefix `{sha_short}`); N_raw = {n_raw}, N_clean = {n_clean}. {clean_note}",
        ]
        if error_bar_defs:
            lines.append(f"**Error Bars & Intervals**: {'; '.join(error_bar_defs)}.")
        if sig_note_en:
            lines.append(f"**Statistical Testing**: {sig_note_en}")
        lines.append(
            f"**Accessibility & Export**: Rendered with CVD-safe palettes and redundant shape/linestyle/direct-value encodings for grayscale print legibility ({dims_str}, accompanied by vector PDF/SVG and standalone reproduction code)."
        )

    return "\n".join(lines).strip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Build standalone scientific caption from figure_manifest.json.")
    parser.add_argument("--manifest", required=True, help="Path to *_manifest.json")
    parser.add_argument("--language", default=None, help="Override language: zh or en")
    parser.add_argument("--out", default=None, help="Output markdown path (prints to stdout if omitted)")
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    caption = build_caption(manifest, language=args.language)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(caption, encoding="utf-8")
        print(json.dumps({"status": "ok", "caption_path": str(out_p)}, ensure_ascii=False))
    else:
        print(caption)


if __name__ == "__main__":
    main()
