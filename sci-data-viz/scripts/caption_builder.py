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


_TEST_NAME_ZH = {
    "one_way_anova": "单因素方差分析 (One-way ANOVA)",
    "welch_anova": "Welch 方差分析",
    "kruskal_wallis": "Kruskal-Wallis 非参数检验",
    "welch_t": "Welch t 检验",
    "student_t": "Student t 检验",
    "mann_whitney_u": "Mann-Whitney U 非参数检验",
}

_TEST_NAME_EN = {
    "one_way_anova": "one-way ANOVA",
    "welch_anova": "Welch ANOVA",
    "kruskal_wallis": "Kruskal-Wallis test",
    "welch_t": "Welch t-test",
    "student_t": "Student t-test",
    "mann_whitney_u": "Mann-Whitney U test",
}


def _localize_eb_def(eb: str, lang: str) -> str:
    if lang != "zh":
        return eb
    low = eb.lower()
    if "diamond" in low and "95%" in low:
        return "箱线表示四分位距（IQR, Q25–Q75）与中位数；菱形与误差棒表示均值 ± 95% t 置信区间；散点为全部原始观测"
    if "whiskers = 1.5x iqr" in low:
        return "箱线表示四分位距（IQR, Q25–Q75）与中位数；须线为 1.5×IQR；散点为全部原始观测"
    if "per-group ols" in low:
        return "彩色直线与阴影带表示各组独立最小二乘（OLS）线性回归拟合及 95% 均值置信区间（n ≥ 4 的组）"
    if "95% confidence interval of the ols" in low:
        return "阴影带表示最小二乘回归均值曲线的 95% 置信区间"
    if "empirical cdf" in low:
        return "精确经验累积分布函数（无需分箱）"
    if "dashed vertical lines" in low:
        return "垂直虚/实线标示均值与中位数；阴影带为四分位距（IQR, Q25–Q75）"
    if "group median z-score" in low:
        return "实线与标记表示各组标准化中位数（z-score）；阴影带为四分位距（IQR, Q25–Q75）"
    return eb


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
    change_log = ds.get("change_log") or []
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
        eb_raw = p.get("error_bar_definition")
        eb = _localize_eb_def(str(eb_raw), lang) if eb_raw else None
        if eb and eb not in error_bar_defs:
            error_bar_defs.append(eb)

        if ctype == "group_comparison":
            desc = stats.get("descriptives") or {}
            assump = stats.get("assumptions") or {}
            eb_mode = p.get("error_bar_mode", "median_iqr")
            if len(desc) <= 6:
                if eb_mode == "mean_ci95":
                    grp_str = "; ".join(
                        f"{k} (n={v.get('n')}): {_fmt_num(v.get('mean'), 2)} ± {_fmt_num(v.get('sd'), 2)}"
                        if lang == "zh"
                        else f"{k} (n={v.get('n')}): {_fmt_num(v.get('mean'), 2)} +/- {_fmt_num(v.get('sd'), 2)} (mean +/- SD)"
                        for k, v in desc.items()
                    )
                else:
                    grp_str = "; ".join(
                        f"{k} (n={v.get('n')}): {_fmt_num(v.get('median'), 2)} [IQR {_fmt_num(v.get('q25'), 2)}–{_fmt_num(v.get('q75'), 2)}]"
                        for k, v in desc.items()
                    )
            else:
                grp_str = ", ".join(f"{k} (n={v.get('n')})" for k, v in desc.items())

            omni = stats.get("omnibus") or {}
            raw_test = str(omni.get("primary_test", "group_test"))
            omni_test = (_TEST_NAME_ZH if lang == "zh" else _TEST_NAME_EN).get(raw_test, raw_test.replace("_", " "))
            omni_p = _fmt_p(omni.get("p_value"))
            stat_v = omni.get("statistic")
            df1, df2 = omni.get("df1"), omni.get("df2")
            stat_detail = ""
            if raw_test in ("welch_anova", "one_way_anova") and stat_v is not None and df1 is not None and df2 is not None:
                df2_s = f"{float(df2):.1f}" if raw_test == "welch_anova" else f"{int(round(float(df2)))}"
                stat_detail = f"F({int(df1)}, {df2_s}) = {_fmt_num(stat_v, 2)}, "
            elif raw_test == "kruskal_wallis" and stat_v is not None:
                stat_detail = f"H = {_fmt_num(stat_v, 2)}, "
            elif raw_test == "welch_t" and stat_v is not None:
                stat_detail = f"t = {_fmt_num(stat_v, 2)}, "
            elif raw_test == "mann_whitney_u" and stat_v is not None:
                stat_detail = f"U = {_fmt_num(stat_v, 1)}, "

            eff_name = omni.get("effect_size_name")
            eff_val = omni.get("effect_size")
            _eff_disp_zh = {"eta_squared": "η²", "epsilon_squared": "ε²", "cohens_d": "Cohen's d", "cliffs_delta": "Cliff's δ"}
            _eff_disp_en = {"eta_squared": "eta^2", "epsilon_squared": "epsilon^2", "cohens_d": "Cohen's d", "cliffs_delta": "Cliff's delta"}
            eff_lbl = (_eff_disp_zh if lang == "zh" else _eff_disp_en).get(str(eff_name), str(eff_name)) if eff_name else ""
            eff_str = f", {eff_lbl} = {_fmt_num(eff_val, 3)}" if (eff_lbl and eff_val is not None) else ""

            # Assumption checks summary (normality + Brown-Forsythe Levene)
            all_norm = assump.get("all_normal_005")
            lev = assump.get("variance_homogeneity") or {}
            lev_p = lev.get("p_value")
            eq_var = lev.get("equal_var_at_005")
            assump_str = ""
            if lev_p is not None:
                if lang == "zh":
                    norm_s = "各组正态性检验均通过（p ≥ 0.05）" if all_norm else "至少一组偏离正态性（p < 0.05）"
                    var_s = f"Brown-Forsythe Levene 方差齐性检验 p {_fmt_p(lev_p)}（{'方差齐' if eq_var else '方差不齐'}）"
                    assump_str = f"假设检验前提：{norm_s}，{var_s}。"
                else:
                    norm_s = "normality passed across all groups (p >= 0.05)" if all_norm else "normality departed in >=1 group (p < 0.05)"
                    var_s = f"Brown-Forsythe Levene p {_fmt_p(lev_p)} ({'homogeneous' if eq_var else 'unequal'} variances)"
                    assump_str = f"Assumption checks: {norm_s}; {var_s}. "

            # Significant Holm-Bonferroni pairwise contrasts (top 3)
            small_n = bool(assump.get("small_sample_warning"))
            if p.get("show_significance") and not small_n:
                has_sig = True
            sig_pairs = [
                pw for pw in (stats.get("pairwise") or [])
                if pw.get("stars") not in ("ns", "n/a", None) and pw.get("p_adjusted_holm") is not None
            ]
            pw_str = ""
            if sig_pairs and not small_n:
                top_pw = ", ".join(
                    f"{pw['group_a']} vs {pw['group_b']} (p_adj {_fmt_p(pw['p_adjusted_holm'])})"
                    for pw in sig_pairs[:3]
                )
                pw_str = f"；Holm-Bonferroni 校正显著组对：{top_pw}" if lang == "zh" else f"; significant Holm-adjusted pairs: {top_pw}"

            if lang == "zh":
                caution = "；鉴于存在极小样本组（n < 5），统计显著性需谨慎解读，重点参考原始个体分布与中位数/IQR" if small_n else (pw_str or "，组间两两比较经 Holm-Bonferroni 多重校正（无显著差异）")
                stat_label = "均值 ± SD" if eb_mode == "mean_ci95" else "中位数 [IQR]"
                panel_sentences.append(
                    f"**({pid})** 按「{xlab}」分组比较「{ylab}」，同时展示全部原始个体散点、箱线图及汇总误差区间（{eb or '见图注'}）；各组汇总（{stat_label}）：{grp_str}。{assump_str}总体检验采用{omni_test}（{stat_detail}p {omni_p}{eff_str}）{caution}。"
                )
            else:
                caution = "; due to small group size (n < 5), inferential p-values are exploratory and emphasis is placed on individual observations and medians/IQR" if small_n else (pw_str or "; Holm-Bonferroni pairwise comparisons showed no significant differences")
                panel_sentences.append(
                    f"**({pid})** Comparison of {ylab} across {xlab} showing individual observations, IQR boxplots, and summary intervals ({eb or 'as labeled'}); group summaries: {grp_str}. {assump_str}Omnibus test: {omni_test} ({stat_detail}p {omni_p}{eff_str}){caution}."
                )

        elif ctype == "scatter_regression":
            n_pts = stats.get("n")
            pr = f"{float(stats['pearson_r']):.3f}" if stats.get("pearson_r") is not None else "n/a"
            pp = _fmt_p(stats.get("pearson_p"))
            sr = f"{float(stats['spearman_rho']):.3f}" if stats.get("spearman_rho") is not None else "n/a"
            sp = _fmt_p(stats.get("spearman_p"))
            use_logx = p.get("x_scale") == "log" and isinstance(stats.get("log10_x_ols"), dict)
            per_grp = stats.get("per_group_stats") if stats.get("fit_mode") == "by_group" else None
            log_excl = (p.get("log_scale_excluded_nonpositive") or {}).get("total_rows_excluded_on_log_axis", 0)
            log_note_zh = f"；注：对数坐标轴无法显示 {log_excl} 条非正值（≤0）观测，统计量仍基于全部 n = {n_pts} 计算" if log_excl > 0 else ""
            log_note_en = f"; note: {log_excl} non-positive observation(s) (<= 0) are omitted on the log axis while statistics use all n = {n_pts}" if log_excl > 0 else ""

            if isinstance(per_grp, dict) and len(per_grp) >= 2:
                grp_parts = []
                for gname, gs in per_grp.items():
                    gr = f"{float(gs['pearson_r']):.3f}"
                    gp = _fmt_p(gs.get("pearson_p"))
                    g_ols = gs.get("ols") or {}
                    g_slope = _fmt_num(g_ols.get("slope"), 3)
                    g_r2 = f"{float(g_ols['r_squared']):.3f}" if g_ols.get("r_squared") is not None else "n/a"
                    if lang == "zh":
                        grp_parts.append(f"{gname} (n={gs.get('n')}): r = {gr} (p {gp}), 斜率 = {g_slope}, R² = {g_r2}")
                    else:
                        grp_parts.append(f"{gname} (n={gs.get('n')}): r = {gr} (p {gp}), slope = {g_slope}, R^2 = {g_r2}")
                grp_summary = "；".join(grp_parts) if lang == "zh" else "; ".join(grp_parts)
                simp_note = ""
                if stats.get("simpson_paradox_detected"):
                    mwr = stats.get("mean_within_group_r")
                    mwr_s = f"{float(mwr):.3f}" if mwr is not None else "n/a"
                    if lang == "zh":
                        simp_note = f" 重要提示：总体合并相关性（r = {pr}, p {pp}）与组内回归趋势（组内均值 r = {mwr_s}）明显背离，存在组间偏移/辛普森悖论混杂效应，科学解读须以分组拟合为准。"
                    else:
                        simp_note = f" Caution: pooled correlation (r = {pr}, p {pp}) diverges markedly from within-group trends (mean within-group r = {mwr_s}) due to between-group offsets (Simpson's paradox / group confounding); interpretation must rely on stratified per-group fits."
                if lang == "zh":
                    panel_sentences.append(
                        f"**({pid})** 「{xlab}」与「{ylab}」按「{p.get('hue')}」分层的散点及独立最小二乘（OLS）回归图（总 n = {n_pts}，阴影为各组 95% 均值置信带）。各组拟合：{grp_summary}；总体合并相关性 r = {pr} (p {pp}){log_note_zh}。{simp_note}"
                    )
                else:
                    panel_sentences.append(
                        f"**({pid})** Stratified relationship between {xlab} and {ylab} grouped by {p.get('hue')} (total n = {n_pts}) with per-group OLS regression lines and 95% mean confidence bands. Per-group fits: {grp_summary}; pooled correlation r = {pr} (p {pp}){log_note_en}.{simp_note}"
                    )
            else:
                if use_logx:
                    r2_log = stats["log10_x_ols"].get("r_squared")
                    slp_log = _fmt_num(stats["log10_x_ols"].get("slope"), 3)
                    r2_txt_zh = f"log10(x) 拟合斜率 = {slp_log}, R² = {float(r2_log):.3f}"
                    r2_txt_en = f"log10(x) OLS slope = {slp_log}, R^2 = {float(r2_log):.3f}"
                    fit_desc_zh = "基于 log10(x) 坐标空间的最小二乘回归线及 95% 均值置信带"
                    fit_desc_en = "OLS regression fit in log10(x) space with 95% mean confidence band"
                else:
                    ols_d = stats.get("ols") or {}
                    r2_val = ols_d.get("r_squared")
                    slp_v = _fmt_num(ols_d.get("slope"), 3)
                    r2 = f"{float(r2_val):.3f}" if r2_val is not None else "n/a"
                    r2_txt_zh = f"斜率 = {slp_v}, R² = {r2}"
                    r2_txt_en = f"slope = {slp_v}, R^2 = {r2}"
                    fit_desc_zh = "最小二乘（OLS）线性回归线及 95% 均值置信带"
                    fit_desc_en = "ordinary least-squares (OLS) fit and 95% mean confidence band"
                if lang == "zh":
                    panel_sentences.append(
                        f"**({pid})** 「{xlab}」与「{ylab}」的关系散点/密度图（n = {n_pts}），叠加{fit_desc_zh}（Spearman ρ = {sr}, p {sp}; Pearson r = {pr}, p {pp}; {r2_txt_zh}{log_note_zh}）。"
                    )
                else:
                    panel_sentences.append(
                        f"**({pid})** Relationship between {xlab} and {ylab} (n = {n_pts}) with {fit_desc_en} (Spearman rho = {sr}, p {sp}; Pearson r = {pr}, p {pp}; {r2_txt_en}{log_note_en})."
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
    clean_steps_txt: List[str] = []
    for cl in change_log:
        st = cl.get("step")
        if st == "unify_units" and cl.get("cells_converted", 0) > 0:
            clean_steps_txt.append(
                f"将列「{cl.get('value_column')}」中 {cl['cells_converted']} 个混用单位单元格按高精度十进制换算统一至 {cl.get('target_unit')}"
                if lang == "zh"
                else f"converted {cl['cells_converted']} mixed-unit cell(s) in '{cl.get('value_column')}' to {cl.get('target_unit')}"
            )
        elif st == "replace_sentinels_with_null" and cl.get("cells_replaced_with_null", 0) > 0:
            clean_steps_txt.append(
                f"将列「{cl.get('column')}」中的哨兵代码 {cl.get('sentinels')}（{cl['cells_replaced_with_null']} 处）显式置为缺失值"
                if lang == "zh"
                else f"replaced {cl['cells_replaced_with_null']} sentinel value(s) {cl.get('sentinels')} in '{cl.get('column')}' with null"
            )
    extra_clean_note = (("；" if lang == "zh" else "; ").join(clean_steps_txt) + ("。" if lang == "zh" else ".")) if clean_steps_txt else ""
    clean_note = ctx.get("cleaning_summary") or (
        ("保留全部原始观测记录，未静默删除重复或异常值。" if lang == "zh" else "Raw observations preserved without silent deletion.")
        if not cleaning_rules.get("drop_exact_duplicates") and not cleaning_rules.get("drop_missing_cols")
        else (f"已按显式规则清洗：{json.dumps(cleaning_rules, ensure_ascii=False)}。" if lang == "zh" else f"Cleaned with explicit rules: {json.dumps(cleaning_rules, ensure_ascii=False)}.")
    )
    if extra_clean_note and extra_clean_note not in clean_note:
        clean_note = f"{clean_note} {extra_clean_note}".strip()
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
