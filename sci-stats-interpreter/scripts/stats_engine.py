"""Assumption-first, design-aware scientific statistical analysis engine.

Supports:
  - Descriptive statistics with units, distribution diagnostics, and CIs
  - Normality (Shapiro-Wilk + skew/kurtosis large-N rule) & variance homogeneity
    (Brown-Forsythe Levene + variance ratio)
  - 2 independent groups (Welch t, Student t, Mann-Whitney U + Hedges' g,
    Glass's Delta, Cliff's delta, rank-biserial r, Hodges-Lehmann shift + CIs)
  - 2 paired groups (Paired t, Wilcoxon signed-rank + d_z, g_av, r_rb, HL + CIs)
  - k >= 3 groups (One-way ANOVA, Welch ANOVA, Kruskal-Wallis + eta^2, omega^2,
    epsilon^2 + Tukey HSD, Games-Howell, Dunn with Holm & BH-FDR post-hoc)
  - Correlation (Pearson + Fisher-z CI, Spearman + bootstrap CI, Kendall tau-b,
    multi-pair Holm/BH-FDR matrix)
  - Simple & Multiple OLS regression (classic + HC3 robust SE, standardized beta,
    Breusch-Pagan heteroscedasticity test, VIF, Cook's distance)
  - Categorical contingency (Pearson chi^2, 2x2 Fisher exact, Cramer's V,
    Odds Ratio, Risk Difference, Wilson proportion CIs)
  - Automatic sensitivity matrix (method, outliers, duplicates) and CI-p audit
"""

from __future__ import annotations

import math
import random
import re
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .math_core import (
    adjust_pvalues,
    bootstrap_ci,
    chi2_sf,
    excess_kurtosis_g2,
    f_sf,
    fisher_exact_2x2,
    hodges_lehmann_order_stat_ci,
    is_finite,
    mad_raw,
    mann_whitney_exact_two_sided_p,
    mat_invert,
    mat_mul,
    mat_transpose,
    mean,
    median,
    noncentral_t_ci_for_smd,
    norm_ppf,
    norm_sf,
    quantile,
    rankdata,
    shapiro_wilk,
    skewness_g1,
    sp_stats,
    stdev,
    studentized_range_ppf,
    studentized_range_sf,
    t_ppf,
    t_sf_two_sided,
    variance,
    wilcoxon_exact_two_sided_p,
    wilson_ci,
)


def _clean_float(x: Any) -> Optional[float]:
    if x is None:
        return None
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def _round_opt(x: Optional[float], digits: int = 6) -> Optional[float]:
    if x is None or not is_finite(x):
        return None
    return round(float(x), digits)


def _round_scale(x: Optional[float], digits: int = 6) -> Optional[float]:
    """Round scale-dependent quantities while preserving significant digits on rescaled small magnitudes."""
    if x is None or not is_finite(x):
        return None
    fx = float(x)
    if fx == 0.0:
        return 0.0
    if abs(fx) >= 10.0 ** (-max(2, digits - 2)):
        return round(fx, digits)
    return float(f"{fx:.{digits}g}")


def _is_degenerate_var(var_val: float, scale_sq: float) -> bool:
    """Scale-invariant check for zero or machine-epsilon-noise variance."""
    return (not is_finite(var_val)) or var_val <= 0.0 or (scale_sq > 0.0 and var_val <= 1e-26 * scale_sq)


_REQUESTED_METHOD_ALIASES: Dict[str, str] = {
    "student": "student_t",
    "student_t": "student_t",
    "students_t": "student_t",
    "student_t_test": "student_t",
    "pooled_t": "student_t",
    "equal_var_t": "student_t",
    "welch": "welch_t",
    "welch_t": "welch_t",
    "welchs_t": "welch_t",
    "welch_t_test": "welch_t",
    "ttest": "welch_t",
    "t_test": "welch_t",
    "mann_whitney": "mann_whitney_u",
    "mann_whitney_u": "mann_whitney_u",
    "mannwhitney": "mann_whitney_u",
    "mannwhitneyu": "mann_whitney_u",
    "mwu": "mann_whitney_u",
    "wilcoxon_rank_sum": "mann_whitney_u",
    "ranksum": "mann_whitney_u",
    "anova": "one_way_anova",
    "one_way_anova": "one_way_anova",
    "oneway_anova": "one_way_anova",
    "classic_anova": "one_way_anova",
    "f_test": "one_way_anova",
    "welch_anova": "welch_anova",
    "welchs_anova": "welch_anova",
    "kruskal": "kruskal_wallis",
    "kruskal_wallis": "kruskal_wallis",
    "kruskalwallis": "kruskal_wallis",
    "kw": "kruskal_wallis",
    "paired_t": "paired_t",
    "paired_t_test": "paired_t",
    "paired_ttest": "paired_t",
    "wilcoxon": "wilcoxon_signed_rank",
    "wilcoxon_signed_rank": "wilcoxon_signed_rank",
    "signed_rank": "wilcoxon_signed_rank",
    "pearson": "pearson",
    "pearson_r": "pearson",
    "spearman": "spearman",
    "spearman_rho": "spearman",
    "kendall": "kendall",
    "kendall_tau": "kendall",
    "kendall_tau_b": "kendall",
    "chi2": "pearson_chi2",
    "chi_square": "pearson_chi2",
    "chisquare": "pearson_chi2",
    "chi_squared": "pearson_chi2",
    "pearson_chi2": "pearson_chi2",
    "fisher": "fisher_exact",
    "fisher_exact": "fisher_exact",
}


def normalize_requested_method(method: Optional[str]) -> Optional[str]:
    """Normalize a user- or manifest-requested statistical test alias."""
    if not method:
        return None
    norm = "".join(ch if ch.isalnum() else "_" for ch in str(method).strip().lower()).strip("_")
    while "__" in norm:
        norm = norm.replace("__", "_")
    if norm in ("", "auto", "automatic", "default"):
        return None
    return _REQUESTED_METHOD_ALIASES.get(norm, norm)


def format_group_key(v: Any) -> str:
    """Canonical group label avoiding float '.0' suffixes on integer-coded groups (0/1, 1/2/3)."""
    if isinstance(v, bool) or isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isfinite(v) and abs(v - round(v)) <= 1e-9:
            return str(int(round(v)))
        return str(v)
    s = str(v).strip()
    if re.match(r"^[+-]?(?:[1-9]\d*|0)(?:\.0+)?$", s):
        try:
            fv = float(s)
            if math.isfinite(fv) and abs(fv - round(fv)) <= 1e-9:
                return str(int(round(fv)))
        except Exception:
            pass
    return s


def _round_p(p: Optional[float]) -> Optional[float]:
    """Round p-values without collapsing small p < 1e-4 to 0.0 or losing precision."""
    if p is None or not is_finite(p):
        return None
    pf = float(p)
    if pf <= 0.0:
        return 0.0
    if pf >= 1e-4:
        return round(pf, 8)
    return float(f"{pf:.6e}")


def _format_p(p: Optional[float]) -> str:
    if p is None or not is_finite(p):
        return "NA"
    if p < 1e-4:
        return f"{p:.2e} (<0.0001)"
    return f"{p:.4f}"


def _effect_label_d(abs_d: float) -> str:
    if abs_d < 0.2:
        return "negligible (<0.2, Cohen convention)"
    if abs_d < 0.5:
        return "small (0.2-0.5, Cohen convention)"
    if abs_d < 0.8:
        return "medium (0.5-0.8, Cohen convention)"
    return "large (>=0.8, Cohen convention)"


def _effect_label_cliffs(abs_delta: float) -> str:
    if abs_delta < 0.147:
        return "negligible (<0.147, Romano convention)"
    if abs_delta < 0.33:
        return "small (0.147-0.33, Romano convention)"
    if abs_delta < 0.474:
        return "medium (0.33-0.474, Romano convention)"
    return "large (>=0.474, Romano convention)"


def _effect_label_r(abs_r: float) -> str:
    if abs_r < 0.1:
        return "negligible (<0.1)"
    if abs_r < 0.3:
        return "small (0.1-0.3)"
    if abs_r < 0.5:
        return "moderate (0.3-0.5)"
    return "strong (>=0.5)"


def _effect_label_eta2(val: float) -> str:
    if val < 0.01:
        return "negligible (<0.01)"
    if val < 0.06:
        return "small (0.01-0.06)"
    if val < 0.14:
        return "medium (0.06-0.14)"
    return "large (>=0.14)"


def _practical_normality(n: int, sw_p: float, skew: float, kurt: float, alpha: float = 0.05) -> Tuple[bool, str]:
    """Combine Shapiro-Wilk with sample-size-aware skew/kurtosis rules."""
    if n < 3:
        return False, "n < 3: insufficient sample size to evaluate normality."
    skew_ok = is_finite(skew) and abs(skew) < 2.0
    kurt_ok = (not is_finite(kurt)) or abs(kurt) < 7.0
    if n > 200:
        if is_finite(sw_p) and sw_p < alpha and skew_ok and kurt_ok:
            return (
                True,
                f"Shapiro-Wilk p={_format_p(sw_p)} is hypersensitive at large n={n}; "
                f"|skew|={abs(skew):.2f}<2 and |excess_kurtosis|={abs(kurt):.2f}<7 indicate "
                "practical normality (CLT applies for mean inference; non-parametric sensitivity still checked).",
            )
        if not (skew_ok and kurt_ok):
            return (
                False,
                f"Substantial departure from normality (skew={skew:.2f}, excess_kurtosis={kurt:.2f}).",
            )
        return True, f"Consistent with normality (Shapiro-Wilk p={_format_p(sw_p)}, skew={skew:.2f})."
    if is_finite(sw_p) and sw_p >= alpha:
        return True, f"No evidence against normality (Shapiro-Wilk p={_format_p(sw_p)} >= {alpha})."
    return (
        False,
        f"Departure from normality detected (Shapiro-Wilk p={_format_p(sw_p)} < {alpha}, skew={skew:.2f}).",
    )


# ---------------------------------------------------------------------------
# 1. Descriptive statistics
# ---------------------------------------------------------------------------


def describe_vector(
    raw_values: Sequence[Any],
    name: str = "value",
    unit: Optional[str] = None,
    alpha: float = 0.05,
    seed: int = 42,
    n_boot: int = 1000,
) -> Dict[str, Any]:
    """Compute comprehensive descriptive statistics with CIs and shape diagnosis."""
    n_total = len(raw_values)
    vals = [v for v in (_clean_float(x) for x in raw_values) if v is not None]
    n_valid = len(vals)
    n_missing = n_total - n_valid
    miss_pct = (100.0 * n_missing / n_total) if n_total > 0 else 0.0

    out: Dict[str, Any] = {
        "variable": name,
        "unit": unit or "unspecified (requires human confirmation)",
        "n_total": n_total,
        "n_valid": n_valid,
        "n_missing": n_missing,
        "missing_pct": round(miss_pct, 4),
    }
    if n_valid == 0:
        out["status"] = "all_missing"
        out["recommended_summary_format"] = "uncomputable"
        return out

    svals = sorted(vals)
    m = mean(vals)
    sd = stdev(vals, ddof=1) if n_valid >= 2 else float("nan")
    se = (sd / math.sqrt(n_valid)) if (n_valid >= 2 and is_finite(sd)) else float("nan")
    if n_valid >= 2 and is_finite(se) and se > 0.0:
        tcrit = t_ppf(1.0 - alpha / 2.0, n_valid - 1)
        mean_ci = [m - tcrit * se, m + tcrit * se]
    elif n_valid >= 2 and is_finite(sd) and sd == 0.0:
        mean_ci = [m, m]
    else:
        mean_ci = [None, None]

    q1 = quantile(svals, 0.25)
    med = quantile(svals, 0.5)
    q3 = quantile(svals, 0.75)
    iqr = q3 - q1
    mad = mad_raw(vals)
    if n_valid >= 3 and svals[0] != svals[-1]:
        med_lo, med_hi, _ = bootstrap_ci(lambda a: median(a), [vals], n_boot=n_boot, alpha=alpha, seed=seed)
        med_ci = [_round_opt(med_lo), _round_opt(med_hi)]
    else:
        med_ci = [_round_opt(med), _round_opt(med)]

    skew = skewness_g1(vals) if n_valid >= 3 else float("nan")
    kurt = excess_kurtosis_g2(vals) if n_valid >= 4 else float("nan")
    sw_w, sw_p = shapiro_wilk(vals) if 3 <= n_valid <= 5000 else (float("nan"), float("nan"))
    norm_ok, norm_note = _practical_normality(n_valid, sw_p, skew, kurt, alpha=alpha)
    zero_var = bool(n_valid >= 2 and is_finite(sd) and sd == 0.0)
    dag_k2, dag_p = (float("nan"), float("nan"))
    if sp_stats is not None and n_valid >= 20 and not zero_var:
        try:
            d_res = sp_stats.normaltest(vals)
            dag_k2, dag_p = float(d_res.statistic), float(d_res.pvalue)
        except Exception:
            pass
    cv = (sd / abs(m)) if (is_finite(sd) and abs(m) > 1e-12) else None

    rec_fmt = "mean_sd" if (norm_ok and not zero_var) else "median_iqr"
    out.update(
        {
            "status": "ok" if not zero_var else "zero_variance",
            "zero_variance": zero_var,
            "mean": _round_opt(m),
            "sd_ddof1": _round_opt(sd),
            "se": _round_opt(se),
            "mean_ci": [_round_opt(mean_ci[0]), _round_opt(mean_ci[1])],
            "ci_level": round(1.0 - alpha, 4),
            "ci_interpretation_note": (
                f"The {int(round((1-alpha)*100))}% CI estimates uncertainty around the population mean, "
                "NOT the range covering individual observations (use SD or IQR/quantiles for individual spread)."
            ),
            "estimator_definitions": {
                "sd_denominator": "n - 1 (unbiased sample SD)",
                "quantile_method": "Hyndman-Fan Type 7 linear interpolation",
                "mean_ci_method": "Student-t interval (df = n - 1)",
            },
            "median": _round_opt(med),
            "median_ci_bootstrap": med_ci,
            "q1": _round_opt(q1),
            "q3": _round_opt(q3),
            "iqr": _round_opt(iqr),
            "mad": _round_opt(mad),
            "min": _round_opt(svals[0]),
            "max": _round_opt(svals[-1]),
            "range": _round_opt(svals[-1] - svals[0]),
            "quantiles": {
                "p5": _round_opt(quantile(svals, 0.05)),
                "p10": _round_opt(quantile(svals, 0.10)),
                "p25": _round_opt(q1),
                "p50": _round_opt(med),
                "p75": _round_opt(q3),
                "p90": _round_opt(quantile(svals, 0.90)),
                "p95": _round_opt(quantile(svals, 0.95)),
            },
            "skewness_g1": _round_opt(skew),
            "excess_kurtosis_g2": _round_opt(kurt),
            "cv": _round_opt(cv),
            "normality": {
                "test": "Shapiro-Wilk" if 3 <= n_valid <= 5000 else "not_applicable",
                "W": _round_opt(sw_w),
                "p_value": _round_p(sw_p),
                "dagostino_k2": _round_opt(dag_k2),
                "dagostino_p_value": _round_p(dag_p),
                "practically_normal": norm_ok,
                "note": norm_note,
            },
            "recommended_summary_format": rec_fmt,
            "recommended_summary_text": (
                f"Mean = {m:.4g} (SD = {sd:.4g}, 95% CI [{mean_ci[0]:.4g}, {mean_ci[1]:.4g}]) {out['unit']}"
                if (rec_fmt == "mean_sd" and is_finite(sd) and mean_ci[0] is not None)
                else f"Median = {med:.4g} (IQR = {iqr:.4g} [{q1:.4g}, {q3:.4g}]) {out['unit']}"
            ),
        }
    )
    return out


# ---------------------------------------------------------------------------
# 2. Assumption checks (Brown-Forsythe Levene + per-group normality)
# ---------------------------------------------------------------------------


def levene_brown_forsythe(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    """Brown-Forsythe median-centered Levene test for homogeneity of variance."""
    valid_groups = [list(g) for g in groups if len(g) >= 2]
    k = len(valid_groups)
    n_tot = sum(len(g) for g in valid_groups)
    if k < 2 or n_tot <= k:
        return {"test": "Levene (Brown-Forsythe, center=median)", "status": "insufficient_data", "F": None, "df1": None, "df2": None, "p_value": None}
    if sp_stats is not None:
        stat, p = sp_stats.levene(*valid_groups, center="median")
        if math.isfinite(float(stat)) and math.isfinite(float(p)):
            return {
                "test": "Levene (Brown-Forsythe, center=median)",
                "status": "ok",
                "F": _round_opt(float(stat)),
                "df1": k - 1,
                "df2": n_tot - k,
                "p_value": _round_opt(float(p), 8),
            }
    z_groups = []
    for g in valid_groups:
        med = median(g)
        z_groups.append([abs(x - med) for x in g])
    z_all = [z for zg in z_groups for z in zg]
    grand = mean(z_all)
    ss_b = math.fsum(len(zg) * (mean(zg) - grand) ** 2 for zg in z_groups)
    ss_w = math.fsum(math.fsum((z - mean(zg)) ** 2 for z in zg) for zg in z_groups)
    df1 = k - 1
    df2 = n_tot - k
    z_scale_sq = max((z * z for z in z_all), default=0.0)
    if _is_degenerate_var(ss_w, max(1, len(z_all)) * z_scale_sq):
        same_disp = _is_degenerate_var(ss_b, max(1, len(z_all)) * z_scale_sq)
        return {
            "test": "Levene (Brown-Forsythe, center=median)",
            "status": "degenerate_zero_within_dispersion",
            "F": 0.0 if same_disp else None,
            "df1": df1,
            "df2": df2,
            "p_value": 1.0 if same_disp else 0.0,
        }
    f_val = (ss_b / df1) / (ss_w / df2)
    p_val = f_sf(f_val, df1, df2)
    return {
        "test": "Levene (Brown-Forsythe, center=median)",
        "status": "ok",
        "F": _round_opt(f_val),
        "df1": df1,
        "df2": df2,
        "p_value": _round_p(p_val),
    }


def check_group_assumptions(
    grouped: Dict[str, List[float]],
    alpha: float = 0.05,
) -> Dict[str, Any]:
    """Run full pre-test assumption checks across 2 or more independent groups."""
    names = list(grouped.keys())
    ns = {g: len(v) for g, v in grouped.items()}
    vars_map = {g: (variance(v, ddof=1) if len(v) >= 2 else float("nan")) for g, v in grouped.items()}
    zero_var_groups = [
        g
        for g, var in vars_map.items()
        if len(grouped[g]) >= 2 and _is_degenerate_var(var, max((x * x for x in grouped[g]), default=0.0))
    ]
    insufficient_groups = [g for g, n in ns.items() if n < 3]

    normality_by_group: Dict[str, Dict[str, Any]] = {}
    all_normal = True
    for g in names:
        vals = grouped[g]
        n = len(vals)
        skew = skewness_g1(vals) if n >= 3 else float("nan")
        kurt = excess_kurtosis_g2(vals) if n >= 4 else float("nan")
        sw_w, sw_p = shapiro_wilk(vals) if 3 <= n <= 5000 else (float("nan"), float("nan"))
        ok, note = _practical_normality(n, sw_p, skew, kurt, alpha=alpha)
        if not ok:
            all_normal = False
        normality_by_group[g] = {
            "n": n,
            "W": _round_opt(sw_w),
            "p_value": _round_p(sw_p),
            "skewness_g1": _round_opt(skew),
            "excess_kurtosis_g2": _round_opt(kurt),
            "practically_normal": ok,
            "note": note,
        }

    lev = levene_brown_forsythe([grouped[g] for g in names])
    flig: Dict[str, Any] = {"test": "Fligner-Killeen (non-parametric dispersion)", "status": "unavailable", "chi2": None, "df": None, "p_value": None}
    valid_flig = [grouped[g] for g in names if len(grouped[g]) >= 2]
    if sp_stats is not None and len(valid_flig) >= 2 and not zero_var_groups:
        try:
            fk_stat, fk_p = sp_stats.fligner(*valid_flig)
            if math.isfinite(float(fk_stat)) and math.isfinite(float(fk_p)):
                flig = {
                    "test": "Fligner-Killeen (non-parametric dispersion)",
                    "status": "ok",
                    "chi2": _round_opt(float(fk_stat)),
                    "df": len(valid_flig) - 1,
                    "p_value": _round_p(float(fk_p)),
                }
        except Exception:
            pass
    pos_vars = [v for v in vars_map.values() if is_finite(v) and v > 0.0]
    var_ratio = (max(pos_vars) / min(pos_vars)) if len(pos_vars) >= 2 else None
    levene_p = lev.get("p_value")
    homoscedastic = bool(
        (levene_p is None or levene_p >= alpha)
        and (var_ratio is None or var_ratio <= 4.0)
        and not zero_var_groups
    )

    min_n = min(ns.values()) if ns else 0
    max_n = max(ns.values()) if ns else 0
    balanced = (max_n / max(1, min_n)) <= 1.5 if min_n > 0 else False

    return {
        "n_groups": len(names),
        "group_sizes": ns,
        "min_group_n": min_n,
        "balanced_design": balanced,
        "insufficient_n_groups": insufficient_groups,
        "zero_variance_groups": zero_var_groups,
        "normality_by_group": normality_by_group,
        "all_groups_practically_normal": all_normal,
        "homogeneity_of_variance": lev,
        "fligner_killeen_variance": flig,
        "variance_ratio_max_to_min": _round_opt(var_ratio, 4),
        "homoscedastic": homoscedastic,
    }


# ---------------------------------------------------------------------------
# 3. Effect-size & non-parametric building blocks
# ---------------------------------------------------------------------------


def _hedges_g_independent(x1: Sequence[float], x2: Sequence[float], welch: bool = True) -> Tuple[float, float, float]:
    """Return (hedges_g, cohens_d, se_g) for x1 - x2."""
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2:
        return float("nan"), float("nan"), float("nan")
    v1 = variance(x1, ddof=1)
    v2 = variance(x2, ddof=1)
    diff = mean(x1) - mean(x2)
    if welch:
        denom = math.sqrt(0.5 * (v1 + v2))
        df = n1 + n2 - 2
    else:
        sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / (n1 + n2 - 2)
        denom = math.sqrt(sp2)
        df = n1 + n2 - 2
    pair_scale = math.sqrt(max((x * x for x in (*x1, *x2)), default=0.0))
    if denom <= 0.0 or (pair_scale > 0.0 and denom <= 1e-13 * pair_scale):
        return (0.0 if abs(diff) <= max(0.0, 1e-13 * pair_scale) else float("nan")), float("nan"), float("nan")
    d = diff / denom
    # Exact/accurate Hedges correction factor J(df)
    j = 1.0 - 3.0 / (4.0 * df - 1.0)
    g = j * d
    se_g = math.sqrt((n1 + n2) / (n1 * n2) + (g * g) / (2.0 * (n1 + n2)))
    return g, d, se_g


def _cliffs_delta(x1: Sequence[float], x2: Sequence[float]) -> float:
    """Exact Cliff's delta in [-1, 1] (positive when x1 > x2)."""
    n1, n2 = len(x1), len(x2)
    if n1 == 0 or n2 == 0:
        return float("nan")
    # O((n1+n2) log(n1+n2)) via sorted search
    s2 = sorted(x2)
    import bisect

    gt = 0
    lt = 0
    for a in x1:
        lo = bisect.bisect_left(s2, a)
        hi = bisect.bisect_right(s2, a)
        gt += lo
        lt += n2 - hi
    return (gt - lt) / (n1 * n2)


def _hodges_lehmann_two_sample(x1: Sequence[float], x2: Sequence[float], seed: int = 42) -> float:
    """Median of pairwise differences x1_i - x2_j."""
    n1, n2 = len(x1), len(x2)
    if n1 == 0 or n2 == 0:
        return float("nan")
    if n1 * n2 <= 25000:
        diffs = [a - b for a in x1 for b in x2]
    else:
        rng = random.Random(seed)
        diffs = [x1[rng.randrange(n1)] - x2[rng.randrange(n2)] for _ in range(25000)]
    return median(diffs)


def _mann_whitney_u_core(x1: Sequence[float], x2: Sequence[float]) -> Dict[str, Any]:
    """Two-sided Mann-Whitney U with tie correction and rank-biserial r."""
    n1, n2 = len(x1), len(x2)
    if n1 == 0 or n2 == 0:
        return {"test": "Mann-Whitney U test", "status": "insufficient_data"}
    combined = list(x1) + list(x2)
    ranks, ties = rankdata(combined)
    r1 = math.fsum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    r_rb = (2.0 * u1) / (n1 * n2) - 1.0

    n = n1 + n2
    tie_corr = math.fsum(t ** 3 - t for t in ties)
    denom_var = n1 * n2 * ((n + 1.0) - tie_corr / (n * (n - 1.0))) / 12.0 if n > 1 else 0.0
    if denom_var <= 1e-18:
        return {
            "test": "Mann-Whitney U test",
            "status": "degenerate_all_tied",
            "U1": _round_opt(u1),
            "U_min": _round_opt(min(u1, u2)),
            "z": 0.0,
            "p_value": 1.0,
            "rank_biserial_r": 0.0,
            "ties_present": True,
            "method": "asymptotic_tie_corrected",
        }

    if sp_stats is not None:
        try:
            res = sp_stats.mannwhitneyu(x1, x2, alternative="two-sided")
            if math.isfinite(float(res.statistic)) and math.isfinite(float(res.pvalue)):
                return {
                    "test": "Mann-Whitney U test",
                    "status": "ok",
                    "U1": _round_opt(float(res.statistic)),
                    "U_min": _round_opt(min(u1, u2)),
                    "p_value": _round_p(float(res.pvalue)),
                    "rank_biserial_r": _round_opt(r_rb),
                    "ties_present": bool(ties),
                    "method": "scipy.stats.mannwhitneyu",
                }
        except Exception:
            pass

    if not ties and n1 <= 8 and n2 <= 8:
        p_ex = mann_whitney_exact_two_sided_p(n1, n2, int(round(min(u1, u2))))
        return {
            "test": "Mann-Whitney U test",
            "status": "ok",
            "U1": _round_opt(u1),
            "U_min": _round_opt(min(u1, u2)),
            "p_value": _round_p(p_ex),
            "rank_biserial_r": _round_opt(r_rb),
            "ties_present": False,
            "method": "exact_dp",
        }

    mu_u = 0.5 * n1 * n2
    sd_u = math.sqrt(denom_var)
    diff_u = abs(u1 - mu_u)
    z = max(0.0, diff_u - 0.5) / sd_u
    p = 2.0 * norm_sf(z)
    return {
        "test": "Mann-Whitney U test",
        "status": "ok",
        "U1": _round_opt(u1),
        "U_min": _round_opt(min(u1, u2)),
        "z": _round_opt((u1 - mu_u) / sd_u),
        "p_value": _round_p(min(1.0, max(0.0, p))),
        "rank_biserial_r": _round_opt(r_rb),
        "ties_present": bool(ties),
        "method": "asymptotic_tie_corrected_continuity",
    }


def _ci_p_consistency(ci_low: Optional[float], ci_high: Optional[float], p_val: Optional[float], null_val: float = 0.0, alpha: float = 0.05) -> Dict[str, Any]:
    """Verify consistency between (1-alpha) CI excluding null_val and p < alpha."""
    if ci_low is None or ci_high is None or p_val is None or not all(is_finite(v) for v in (ci_low, ci_high, p_val)):
        return {"checked": False, "consistent": None, "note": "Missing CI or p-value."}
    ci_excludes_null = (ci_low > null_val) or (ci_high < null_val)
    p_sig = p_val < alpha
    consistent = ci_excludes_null == p_sig
    note = (
        f"Consistent: {int(round((1-alpha)*100))}% CI [{ci_low:.4g}, {ci_high:.4g}] "
        f"{'excludes' if ci_excludes_null else 'includes'} null={null_val} and p={_format_p(p_val)} "
        f"{'<' if p_sig else '>='} {alpha}."
        if consistent
        else (
            f"Borderline divergence: {int(round((1-alpha)*100))}% CI [{ci_low:.4g}, {ci_high:.4g}] "
            f"{'excludes' if ci_excludes_null else 'includes'} null={null_val} while p={_format_p(p_val)} "
            f"(can happen with bootstrap vs rank/exact tests near alpha={alpha}; interpret cautiously)."
        )
    )
    return {"checked": True, "ci_excludes_null": ci_excludes_null, "p_below_alpha": p_sig, "consistent": consistent, "note": note}


# ---------------------------------------------------------------------------
# 4. Two independent groups comparison
# ---------------------------------------------------------------------------


def compare_two_groups(
    group1_name: str,
    x1_raw: Sequence[Any],
    group2_name: str,
    x2_raw: Sequence[Any],
    outcome_name: str = "outcome",
    unit: Optional[str] = None,
    alpha: float = 0.05,
    seed: int = 42,
    n_boot: int = 1500,
    requested_method: Optional[str] = None,
) -> Dict[str, Any]:
    """Full two-group independent comparison with assumption routing, effect sizes & CIs."""
    x1 = [v for v in (_clean_float(x) for x in x1_raw) if v is not None]
    x2 = [v for v in (_clean_float(x) for x in x2_raw) if v is not None]
    n1, n2 = len(x1), len(x2)
    unit_str = unit or "unspecified (requires human confirmation)"

    desc = {
        group1_name: describe_vector(x1_raw, name=f"{outcome_name} [{group1_name}]", unit=unit_str, alpha=alpha, seed=seed, n_boot=min(n_boot, 1000)),
        group2_name: describe_vector(x2_raw, name=f"{outcome_name} [{group2_name}]", unit=unit_str, alpha=alpha, seed=seed + 1, n_boot=min(n_boot, 1000)),
    }

    if n1 < 2 or n2 < 2:
        return {
            "design": "two_independent_groups",
            "status": "blocked_insufficient_n",
            "groups": [group1_name, group2_name],
            "outcome": outcome_name,
            "unit": unit_str,
            "descriptives": desc,
            "error": f"Insufficient valid observations (n1={n1}, n2={n2}); at least 2 valid observations per group required.",
        }

    assumptions = check_group_assumptions({group1_name: x1, group2_name: x2}, alpha=alpha)
    m1, m2 = mean(x1), mean(x2)
    v1, v2 = variance(x1, ddof=1), variance(x2, ddof=1)
    diff = m1 - m2
    direction = f"{group1_name} - {group2_name}"

    # Parametric: Welch's t & Student's t
    if v1 == 0.0 and v2 == 0.0:
        welch_res = {
            "test": "Welch's t-test",
            "status": "degenerate_zero_variance_both_groups",
            "t": 0.0 if abs(diff) <= 1e-18 else None,
            "df": float(n1 + n2 - 2),
            "p_value": 1.0 if abs(diff) <= 1e-18 else None,
            "mean_diff": _round_opt(diff),
            "mean_diff_ci": [_round_opt(diff), _round_opt(diff)],
            "note": "Both groups have zero within-group variance; parametric t-test SE is 0.",
        }
        student_res = dict(welch_res, test="Student's t-test (equal variances)")
    else:
        se_w = math.sqrt(v1 / n1 + v2 / n2)
        num_df = (v1 / n1 + v2 / n2) ** 2
        den_df = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
        df_w = num_df / den_df if den_df > 0 else float(n1 + n2 - 2)
        t_w = diff / se_w
        p_w = t_sf_two_sided(t_w, df_w)
        tc_w = t_ppf(1.0 - alpha / 2.0, df_w)
        welch_res = {
            "test": "Welch's t-test",
            "status": "ok",
            "t": _round_opt(t_w),
            "df": _round_opt(df_w, 4),
            "p_value": _round_p(p_w),
            "mean_diff": _round_opt(diff),
            "se_diff": _round_opt(se_w),
            "mean_diff_ci": [_round_opt(diff - tc_w * se_w), _round_opt(diff + tc_w * se_w)],
            "ci_p_consistency": _ci_p_consistency(diff - tc_w * se_w, diff + tc_w * se_w, p_w, 0.0, alpha),
        }

        df_s = n1 + n2 - 2
        sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / df_s
        se_s = math.sqrt(sp2 * (1.0 / n1 + 1.0 / n2))
        t_s = diff / se_s
        p_s = t_sf_two_sided(t_s, df_s)
        tc_s = t_ppf(1.0 - alpha / 2.0, df_s)
        student_res = {
            "test": "Student's t-test (equal variances)",
            "status": "ok",
            "t": _round_opt(t_s),
            "df": float(df_s),
            "p_value": _round_p(p_s),
            "mean_diff": _round_opt(diff),
            "se_diff": _round_opt(se_s),
            "mean_diff_ci": [_round_opt(diff - tc_s * se_s), _round_opt(diff + tc_s * se_s)],
            "ci_p_consistency": _ci_p_consistency(diff - tc_s * se_s, diff + tc_s * se_s, p_s, 0.0, alpha),
        }

    # Non-parametric: Mann-Whitney U + Hodges-Lehmann shift + Cliff's delta
    mwu = _mann_whitney_u_core(x1, x2)
    hl_shift = _hodges_lehmann_two_sample(x1, x2, seed=seed)
    hl_lo, hl_hi, hl_n = bootstrap_ci(
        lambda a, b: _hodges_lehmann_two_sample(a, b, seed=seed),
        [x1, x2],
        n_boot=min(n_boot, 800),
        alpha=alpha,
        seed=seed + 10,
    )
    mwu["hodges_lehmann_shift"] = _round_opt(hl_shift)
    mwu["hodges_lehmann_ci_bootstrap"] = [_round_opt(hl_lo), _round_opt(hl_hi)]
    hl_ord_lo, hl_ord_hi = hodges_lehmann_order_stat_ci(x1, x2, alpha=alpha)
    mwu["hodges_lehmann_ci_order_stat"] = [_round_opt(hl_ord_lo), _round_opt(hl_ord_hi)]
    mwu["bootstrap_replicates"] = hl_n
    mwu["ci_p_consistency"] = _ci_p_consistency(
        hl_ord_lo if hl_ord_lo is not None else hl_lo,
        hl_ord_hi if hl_ord_hi is not None else hl_hi,
        mwu.get("p_value"),
        0.0,
        alpha,
    )

    # Effect sizes (including exact noncentral-t CI inversion for Hedges' g)
    g_w, d_w, se_gw = _hedges_g_independent(x1, x2, welch=True)
    g_p, d_p, se_gp = _hedges_g_independent(x1, x2, welch=False)
    df_pool = float(n1 + n2 - 2)
    j_pool = 1.0 - 3.0 / (4.0 * df_pool - 1.0) if df_pool > 1.0 else 1.0
    gp_nct_lo, gp_nct_hi = (None, None)
    gw_nct_lo, gw_nct_hi = (None, None)
    if student_res.get("status") == "ok":
        gp_nct_lo, gp_nct_hi = noncentral_t_ci_for_smd(
            t_s,
            df_pool,
            math.sqrt(1.0 / n1 + 1.0 / n2),
            j_factor=j_pool,
            alpha=alpha,
        )
    if welch_res.get("status") == "ok":
        scale_w = math.sqrt(2.0 * (v1 / n1 + v2 / n2) / max(1e-18, v1 + v2))
        gw_nct_lo, gw_nct_hi = noncentral_t_ci_for_smd(
            t_w,
            df_w,
            scale_w,
            j_factor=j_pool,
            alpha=alpha,
        )
    zcrit = norm_ppf(1.0 - alpha / 2.0)
    g_ci_analytic = (
        [_round_opt(g_w - zcrit * se_gw), _round_opt(g_w + zcrit * se_gw)]
        if is_finite(g_w) and is_finite(se_gw)
        else [None, None]
    )
    g_lo_b, g_hi_b, _ = bootstrap_ci(
        lambda a, b: _hedges_g_independent(a, b, welch=True)[0],
        [x1, x2],
        n_boot=n_boot,
        alpha=alpha,
        seed=seed + 20,
    )
    cliffs = _cliffs_delta(x1, x2)
    cd_lo, cd_hi, _ = bootstrap_ci(
        lambda a, b: _cliffs_delta(a, b),
        [x1, x2],
        n_boot=n_boot,
        alpha=alpha,
        seed=seed + 30,
    )
    glass_delta = (diff / math.sqrt(v2)) if v2 > 1e-18 else None

    # Decision tree routing (with transparent override if plan explicitly specifies a test)
    decision_trace: List[str] = []
    if assumptions["zero_variance_groups"]:
        decision_trace.append(
            f"Zero variance detected in group(s) {assumptions['zero_variance_groups']}; "
            "parametric variance-based inference unreliable -> routing to Mann-Whitney U."
        )
        auto_key = "mann_whitney_u"
    elif not assumptions["all_groups_practically_normal"]:
        decision_trace.append(
            "Normality assumption not met in at least one group -> routing to non-parametric Mann-Whitney U "
            "(with Welch's t-test retained for sensitivity comparison)."
        )
        auto_key = "mann_whitney_u"
    elif not assumptions["homoscedastic"] or not assumptions["balanced_design"]:
        decision_trace.append(
            "Groups are practically normal, with heteroscedasticity or unequal group sizes -> "
            "routing to Welch's t-test (robust to unequal variances; Mann-Whitney U retained for sensitivity)."
        )
        auto_key = "welch_t"
    else:
        decision_trace.append(
            "Groups are practically normal, homoscedastic, and balanced -> routing to Welch's t-test "
            "(modern robust default; Student's t-test and Mann-Whitney U reported alongside for verification)."
        )
        auto_key = "welch_t"

    tests_map = {
        "welch_t": welch_res,
        "student_t": student_res,
        "mann_whitney_u": mwu,
    }
    req_norm = normalize_requested_method(requested_method)
    if req_norm in tests_map and tests_map[req_norm].get("status") == "ok":
        primary_key = req_norm
        selection_mode = "explicit_requested"
        if req_norm != auto_key:
            decision_trace.append(
                f"Explicitly requested method '{req_norm}' applied as primary per pre-specified plan "
                f"(assumption-routed reference '{auto_key}' retained alongside for sensitivity)."
            )
    else:
        primary_key = auto_key
        selection_mode = "assumption_routed"
        if req_norm:
            decision_trace.append(
                f"Requested method '{req_norm}' is not applicable/valid for 2-group comparison -> fell back to assumption-routed '{auto_key}'."
            )

    primary = tests_map[primary_key]
    alternative_key = "mann_whitney_u" if primary_key != "mann_whitney_u" else "welch_t"

    effect_sizes = {
        "direction": direction,
        "unit": unit_str,
        "mean_difference": {
            "estimate": _round_opt(diff),
            "ci95": (student_res if primary_key == "student_t" else welch_res).get("mean_diff_ci"),
            "ci95_welch": welch_res.get("mean_diff_ci"),
            "ci95_student_pooled": student_res.get("mean_diff_ci"),
            "unit": unit_str,
        },
        "hedges_g_welch": {
            "estimate": _round_opt(g_w),
            "cohens_d_uncorrected": _round_opt(d_w),
            "ci95_noncentral_t": [_round_opt(gw_nct_lo), _round_opt(gw_nct_hi)],
            "ci95_analytic_hedges_olkin": g_ci_analytic,
            "ci95_bootstrap": [_round_opt(g_lo_b), _round_opt(g_hi_b)],
            "magnitude": _effect_label_d(abs(g_w)) if is_finite(g_w) else "uncomputable",
            "ci_method": "Satterthwaite-approximate noncentral-t inversion (SciPy CDF root or stdlib Johnson-Welch approximation) + stratified bootstrap",
        },
        "hedges_g_pooled": {
            "estimate": _round_opt(g_p),
            "ci95_noncentral_t": [_round_opt(gp_nct_lo), _round_opt(gp_nct_hi)],
            "ci95_analytic_hedges_olkin": (
                [_round_opt(g_p - zcrit * se_gp), _round_opt(g_p + zcrit * se_gp)]
                if is_finite(g_p) and is_finite(se_gp)
                else [None, None]
            ),
            "magnitude": _effect_label_d(abs(g_p)) if is_finite(g_p) else "uncomputable",
            "ci_method": "Pooled noncentral-t numerical inversion with J(df) small-sample factor (stdlib fallback uses Johnson-Welch approximation)",
        },
        "glass_delta_ref_group2": _round_opt(glass_delta),
        "cliffs_delta": {
            "estimate": _round_opt(cliffs),
            "ci95_bootstrap": [_round_opt(cd_lo), _round_opt(cd_hi)],
            "magnitude": _effect_label_cliffs(abs(cliffs)) if is_finite(cliffs) else "uncomputable",
        },
        "rank_biserial_r": mwu.get("rank_biserial_r"),
        "hodges_lehmann_shift": {
            "estimate": mwu.get("hodges_lehmann_shift"),
            "ci95_order_statistic": [_round_opt(hl_ord_lo), _round_opt(hl_ord_hi)],
            "ci95_bootstrap": mwu.get("hodges_lehmann_ci_bootstrap"),
            "unit": unit_str,
            "order_stat_method": (
                "exact_untied_mann_whitney_u"
                if (n1 + n2 <= 28 and len({float(v) for v in (*x1, *x2)}) == (n1 + n2))
                else "asymptotic_normal_rank_approximation"
            ),
        },
    }

    return {
        "design": "two_independent_groups",
        "status": "ok" if primary.get("status") == "ok" else "partial_degenerate",
        "selection_mode": selection_mode,
        "groups": [group1_name, group2_name],
        "outcome": outcome_name,
        "unit": unit_str,
        "alpha": alpha,
        "seed": seed,
        "descriptives": desc,
        "assumptions": assumptions,
        "decision_trace": decision_trace,
        "primary_test_key": primary_key,
        "primary_test": primary,
        "sensitivity_counterpart_key": alternative_key,
        "all_tests": tests_map,
        "effect_sizes": effect_sizes,
    }


# ---------------------------------------------------------------------------
# 5. Two paired groups comparison
# ---------------------------------------------------------------------------


def _wilcoxon_signed_rank(diffs: Sequence[float]) -> Dict[str, Any]:
    """Two-sided Wilcoxon signed-rank test on paired differences (zero-diff excluded)."""
    nonzero = [d for d in diffs if d != 0.0]
    n_zeros = len(diffs) - len(nonzero)
    n = len(nonzero)
    if n < 2:
        return {
            "test": "Wilcoxon signed-rank test",
            "status": "insufficient_nonzero_differences",
            "n_nonzero": n,
            "n_zeros_excluded": n_zeros,
            "W_plus": None,
            "p_value": None,
        }
    abs_d = [abs(d) for d in nonzero]
    ranks, ties = rankdata(abs_d)
    w_plus = math.fsum(r for r, d in zip(ranks, nonzero) if d > 0)
    w_minus = math.fsum(r for r, d in zip(ranks, nonzero) if d < 0)
    total_r = n * (n + 1) / 2.0
    r_rb = (w_plus - w_minus) / total_r

    if sp_stats is not None:
        try:
            res = sp_stats.wilcoxon(nonzero, alternative="two-sided")
            return {
                "test": "Wilcoxon signed-rank test",
                "status": "ok",
                "n_nonzero": n,
                "n_zeros_excluded": n_zeros,
                "W_plus": _round_opt(w_plus),
                "W_min": _round_opt(float(res.statistic)),
                "p_value": _round_p(float(res.pvalue)),
                "matched_rank_biserial_r": _round_opt(r_rb),
                "ties_present": bool(ties),
                "method": "scipy.stats.wilcoxon",
            }
        except Exception:
            pass

    w_min = min(w_plus, w_minus)
    if n <= 25:
        p_ex = wilcoxon_exact_two_sided_p(ranks, w_min)
        return {
            "test": "Wilcoxon signed-rank test",
            "status": "ok",
            "n_nonzero": n,
            "n_zeros_excluded": n_zeros,
            "W_plus": _round_opt(w_plus),
            "W_min": _round_opt(w_min),
            "p_value": _round_p(p_ex),
            "matched_rank_biserial_r": _round_opt(r_rb),
            "ties_present": bool(ties),
            "method": "exact_dp_signed_rank",
        }

    mu = n * (n + 1) / 4.0
    tie_corr = math.fsum(t ** 3 - t for t in ties)
    var_w = (n * (n + 1) * (2 * n + 1) - 0.5 * tie_corr) / 24.0
    if var_w <= 1e-18:
        return {
            "test": "Wilcoxon signed-rank test",
            "status": "degenerate",
            "n_nonzero": n,
            "n_zeros_excluded": n_zeros,
            "W_plus": _round_opt(w_plus),
            "W_min": _round_opt(w_min),
            "p_value": 1.0,
            "matched_rank_biserial_r": _round_opt(r_rb),
        }
    z_signed = (w_plus - mu) / math.sqrt(var_w)
    p = 2.0 * norm_sf(abs(z_signed))
    return {
        "test": "Wilcoxon signed-rank test",
        "status": "ok",
        "n_nonzero": n,
        "n_zeros_excluded": n_zeros,
        "W_plus": _round_opt(w_plus),
        "W_min": _round_opt(w_min),
        "z": _round_opt(z_signed),
        "p_value": _round_p(min(1.0, max(0.0, p))),
        "matched_rank_biserial_r": _round_opt(r_rb),
        "ties_present": bool(ties),
        "method": "asymptotic_tie_corrected",
    }


def _pseudomedian(diffs: Sequence[float], seed: int = 42) -> float:
    """Hodges-Lehmann one-sample pseudomedian: median of Walsh averages (d_i + d_j)/2."""
    n = len(diffs)
    if n == 0:
        return float("nan")
    if n <= 300:
        walsh = [0.5 * (diffs[i] + diffs[j]) for i in range(n) for j in range(i, n)]
    else:
        rng = random.Random(seed)
        walsh = [0.5 * (diffs[rng.randrange(n)] + diffs[rng.randrange(n)]) for _ in range(25000)]
    return median(walsh)


def compare_paired(
    cond1_name: str,
    x1_raw: Sequence[Any],
    cond2_name: str,
    x2_raw: Sequence[Any],
    unit: Optional[str] = None,
    alpha: float = 0.05,
    seed: int = 42,
    n_boot: int = 1500,
    requested_method: Optional[str] = None,
) -> Dict[str, Any]:
    """Paired two-condition comparison checking normality of paired differences."""
    n_rows = min(len(x1_raw), len(x2_raw))
    x1_c: List[float] = []
    x2_c: List[float] = []
    incomplete_indices: List[int] = []
    for i in range(n_rows):
        a = _clean_float(x1_raw[i])
        b = _clean_float(x2_raw[i])
        if a is not None and b is not None:
            x1_c.append(a)
            x2_c.append(b)
        else:
            incomplete_indices.append(i)

    unit_str = unit or "unspecified (requires human confirmation)"
    n_pairs = len(x1_c)
    diffs = [a - b for a, b in zip(x1_c, x2_c)]
    direction = f"{cond1_name} - {cond2_name}"

    desc = {
        cond1_name: describe_vector(x1_c, name=cond1_name, unit=unit_str, alpha=alpha, seed=seed, n_boot=min(n_boot, 800)),
        cond2_name: describe_vector(x2_c, name=cond2_name, unit=unit_str, alpha=alpha, seed=seed + 1, n_boot=min(n_boot, 800)),
        "paired_difference": describe_vector(diffs, name=direction, unit=unit_str, alpha=alpha, seed=seed + 2, n_boot=min(n_boot, 800)),
    }

    if n_pairs < 3:
        return {
            "design": "paired_two_conditions",
            "status": "blocked_insufficient_pairs",
            "conditions": [cond1_name, cond2_name],
            "n_total_rows": n_rows,
            "n_complete_pairs": n_pairs,
            "n_incomplete_pairs_dropped": len(incomplete_indices),
            "incomplete_pair_indices_sample": incomplete_indices[:50],
            "unit": unit_str,
            "descriptives": desc,
            "error": f"Insufficient complete pairs (n={n_pairs}); at least 3 complete pairs required.",
        }

    md = mean(diffs)
    sd_d = stdev(diffs, ddof=1)
    sw_w, sw_p = shapiro_wilk(diffs) if 3 <= n_pairs <= 5000 else (float("nan"), float("nan"))
    skew_d = skewness_g1(diffs)
    kurt_d = excess_kurtosis_g2(diffs) if n_pairs >= 4 else float("nan")
    diff_norm, diff_norm_note = _practical_normality(n_pairs, sw_p, skew_d, kurt_d, alpha=alpha)

    if sd_d <= 1e-18:
        paired_t = {
            "test": "Paired t-test",
            "status": "degenerate_zero_difference_variance",
            "t": 0.0 if abs(md) <= 1e-18 else None,
            "df": n_pairs - 1,
            "p_value": 1.0 if abs(md) <= 1e-18 else None,
            "mean_diff": _round_opt(md),
            "mean_diff_ci": [_round_opt(md), _round_opt(md)],
        }
        dz = 0.0 if abs(md) <= 1e-18 else float("nan")
    else:
        se_d = sd_d / math.sqrt(n_pairs)
        t_val = md / se_d
        p_t = t_sf_two_sided(t_val, n_pairs - 1)
        tc = t_ppf(1.0 - alpha / 2.0, n_pairs - 1)
        paired_t = {
            "test": "Paired t-test",
            "status": "ok",
            "t": _round_opt(t_val),
            "df": n_pairs - 1,
            "p_value": _round_p(p_t),
            "mean_diff": _round_opt(md),
            "se_diff": _round_opt(se_d),
            "mean_diff_ci": [_round_opt(md - tc * se_d), _round_opt(md + tc * se_d)],
            "ci_p_consistency": _ci_p_consistency(md - tc * se_d, md + tc * se_d, p_t, 0.0, alpha),
        }
        dz = md / sd_d

    wilcox = _wilcoxon_signed_rank(diffs)
    pmed = _pseudomedian(diffs, seed=seed)
    pm_lo, pm_hi, _ = bootstrap_ci(
        lambda d: _pseudomedian(d, seed=seed),
        [diffs],
        n_boot=min(n_boot, 800),
        alpha=alpha,
        seed=seed + 15,
    )
    wilcox["hodges_lehmann_pseudomedian"] = _round_opt(pmed)
    wilcox["pseudomedian_ci_bootstrap"] = [_round_opt(pm_lo), _round_opt(pm_hi)]
    wilcox["ci_p_consistency"] = _ci_p_consistency(pm_lo, pm_hi, wilcox.get("p_value"), 0.0, alpha)

    s1, s2 = stdev(x1_c, ddof=1), stdev(x2_c, ddof=1)
    sd_av = 0.5 * (s1 + s2)
    j = 1.0 - 3.0 / (4.0 * (n_pairs - 1) - 1.0)
    g_av = (j * md / sd_av) if (is_finite(sd_av) and sd_av > 1e-18) else float("nan")
    dz_lo, dz_hi, _ = bootstrap_ci(
        lambda a, b: (mean([u - v for u, v in zip(a, b)]) / max(1e-18, stdev([u - v for u, v in zip(a, b)], ddof=1))),
        [x1_c, x2_c],
        n_boot=n_boot,
        alpha=alpha,
        seed=seed + 25,
        paired=True,
    )

    dz_nct_lo, dz_nct_hi = (None, None)
    if paired_t.get("status") == "ok" and paired_t.get("t") is not None:
        dz_nct_lo, dz_nct_hi = noncentral_t_ci_for_smd(
            float(paired_t["t"]),
            float(n_pairs - 1),
            1.0 / math.sqrt(n_pairs),
            j_factor=1.0,
            alpha=alpha,
        )

    decision_trace: List[str] = []
    if sd_d <= 1e-18 or not diff_norm:
        auto_key = "wilcoxon_signed_rank"
        decision_trace.append(
            f"Paired differences failed practical normality ({diff_norm_note}) -> routing to Wilcoxon signed-rank test "
            "(paired t-test retained for sensitivity)."
        )
    else:
        auto_key = "paired_t"
        decision_trace.append(
            f"Paired differences satisfy practical normality ({diff_norm_note}) -> routing to Paired t-test "
            "(Wilcoxon signed-rank retained for sensitivity)."
        )

    tests_map = {"paired_t": paired_t, "wilcoxon_signed_rank": wilcox}
    req_norm = normalize_requested_method(requested_method)
    if req_norm in tests_map and tests_map[req_norm].get("status") == "ok":
        primary_key = req_norm
        selection_mode = "explicit_requested"
        if req_norm != auto_key:
            decision_trace.append(
                f"Explicitly requested method '{req_norm}' applied as primary per pre-specified plan "
                f"(assumption-routed reference '{auto_key}' retained alongside)."
            )
    else:
        primary_key = auto_key
        selection_mode = "assumption_routed"
        if req_norm:
            decision_trace.append(
                f"Requested method '{req_norm}' is not applicable/valid for 2-group comparison -> fell back to assumption-routed '{auto_key}'."
            )

    return {
        "design": "paired_two_conditions",
        "status": "ok" if tests_map[primary_key].get("status") == "ok" else "partial_degenerate",
        "selection_mode": selection_mode,
        "conditions": [cond1_name, cond2_name],
        "n_total_rows": n_rows,
        "n_complete_pairs": n_pairs,
        "n_incomplete_pairs_dropped": len(incomplete_indices),
        "incomplete_pair_indices_sample": incomplete_indices[:50],
        "unit": unit_str,
        "alpha": alpha,
        "seed": seed,
        "descriptives": desc,
        "assumptions": {
            "difference_normality": {
                "test": "Shapiro-Wilk on paired differences (d_i = x1_i - x2_i)",
                "W": _round_opt(sw_w),
                "p_value": _round_p(sw_p),
                "skewness_g1": _round_opt(skew_d),
                "excess_kurtosis_g2": _round_opt(kurt_d),
                "practically_normal": diff_norm,
                "note": diff_norm_note,
            }
        },
        "decision_trace": decision_trace,
        "primary_test_key": primary_key,
        "primary_test": tests_map[primary_key],
        "sensitivity_counterpart_key": "wilcoxon_signed_rank" if primary_key == "paired_t" else "paired_t",
        "all_tests": tests_map,
        "effect_sizes": {
            "direction": direction,
            "unit": unit_str,
            "mean_paired_difference": {"estimate": _round_opt(md), "ci95": paired_t.get("mean_diff_ci"), "unit": unit_str},
            "cohens_dz": {
                "estimate": _round_opt(dz),
                "ci95_noncentral_t": [_round_opt(dz_nct_lo), _round_opt(dz_nct_hi)],
                "ci95_bootstrap": [_round_opt(dz_lo), _round_opt(dz_hi)],
                "magnitude": _effect_label_d(abs(dz)) if is_finite(dz) else "uncomputable",
            },
            "hedges_gav": _round_opt(g_av),
            "matched_rank_biserial_r": wilcox.get("matched_rank_biserial_r"),
            "hodges_lehmann_pseudomedian": {
                "estimate": wilcox.get("hodges_lehmann_pseudomedian"),
                "ci95_bootstrap": wilcox.get("pseudomedian_ci_bootstrap"),
                "unit": unit_str,
            },
        },
    }


# ---------------------------------------------------------------------------
# 6. Multi-group comparison (k >= 3): ANOVA, Welch ANOVA, Kruskal-Wallis + Post-hoc
# ---------------------------------------------------------------------------


def _one_way_anova_raw(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    """Unrounded classic one-way ANOVA quantities for downstream inference and bootstrap."""
    k = len(groups)
    ns = [len(g) for g in groups]
    n_tot = sum(ns)
    if k < 2 or n_tot <= k:
        return {"test": "One-way ANOVA (classic)", "status": "insufficient_data"}
    all_v = [x for g in groups for x in g]
    scale_sq = max((x * x for x in all_v), default=0.0)
    grand = mean(all_v)
    ss_b = math.fsum(len(g) * (mean(g) - grand) ** 2 for g in groups)
    ss_w = math.fsum(math.fsum((x - mean(g)) ** 2 for x in g) for g in groups)
    ss_t = ss_b + ss_w
    df1 = k - 1
    df2 = n_tot - k
    ms_b = ss_b / df1
    ms_w = ss_w / df2
    if _is_degenerate_var(ms_w, scale_sq):
        same_mean = _is_degenerate_var(ms_b, scale_sq)
        return {
            "test": "One-way ANOVA (classic)",
            "status": "degenerate_zero_within_variance",
            "F": 0.0 if same_mean else None,
            "df1": df1,
            "df2": df2,
            "p_value": 1.0 if same_mean else None,
            "ss_between": ss_b,
            "ss_within": ss_w,
            "ss_total": ss_t,
            "ms_between": ms_b,
            "ms_within": ms_w,
        }
    f_val = ms_b / ms_w
    p_val = f_sf(f_val, df1, df2)
    eta2 = ss_b / ss_t if ss_t > 0 else 0.0
    omega2 = max(0.0, (ss_b - df1 * ms_w) / (ss_t + ms_w)) if (ss_t + ms_w) > 0 else 0.0
    return {
        "test": "One-way ANOVA (classic)",
        "status": "ok",
        "F": f_val,
        "df1": df1,
        "df2": df2,
        "p_value": p_val,
        "ss_between": ss_b,
        "ss_within": ss_w,
        "ss_total": ss_t,
        "ms_between": ms_b,
        "ms_within": ms_w,
        "eta_squared": eta2,
        "omega_squared": omega2,
    }


def _one_way_anova_core(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    raw = _one_way_anova_raw(groups)
    st = raw.get("status")
    if st == "insufficient_data":
        return raw
    if st == "degenerate_zero_within_variance":
        return {
            "test": raw["test"],
            "status": st,
            "F": raw["F"],
            "df1": raw["df1"],
            "df2": raw["df2"],
            "p_value": raw["p_value"],
            "ss_between": _round_scale(raw["ss_between"]),
            "ss_within": _round_scale(raw["ss_within"]),
            "ss_total": _round_scale(raw["ss_total"]),
        }
    return {
        "test": raw["test"],
        "status": "ok",
        "F": _round_opt(raw["F"]),
        "df1": raw["df1"],
        "df2": raw["df2"],
        "p_value": _round_p(raw["p_value"]),
        "ss_between": _round_scale(raw["ss_between"]),
        "ss_within": _round_scale(raw["ss_within"]),
        "ss_total": _round_scale(raw["ss_total"]),
        "ms_between": _round_scale(raw["ms_between"]),
        "ms_within": _round_scale(raw["ms_within"]),
        "eta_squared": _round_opt(raw["eta_squared"]),
        "omega_squared": _round_opt(raw["omega_squared"]),
    }


def _welch_anova_core(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    """Welch's (1951) heteroscedastic one-way ANOVA."""
    k = len(groups)
    ns = [len(g) for g in groups]
    if k < 2 or any(n < 2 for n in ns):
        return {"test": "Welch's one-way ANOVA", "status": "insufficient_data"}
    means = [mean(g) for g in groups]
    vars_ = [variance(g, ddof=1) for g in groups]
    if any(_is_degenerate_var(v, max((x * x for x in g), default=0.0)) for v, g in zip(vars_, groups)):
        return {
            "test": "Welch's one-way ANOVA",
            "status": "degenerate_zero_variance_group",
            "F": None,
            "df1": k - 1,
            "df2": None,
            "p_value": None,
            "note": "At least one group has zero variance; Welch weights w_i = n_i / s_i^2 are undefined.",
        }
    w = [n / v for n, v in zip(ns, vars_)]
    w_sum = math.fsum(w)
    x_bar_w = math.fsum(wi * mi for wi, mi in zip(w, means)) / w_sum
    num = math.fsum(wi * (mi - x_bar_w) ** 2 for wi, mi in zip(w, means)) / (k - 1)
    lam = math.fsum(((1.0 - wi / w_sum) ** 2) / (n - 1) for wi, n in zip(w, ns))
    den = 1.0 + (2.0 * (k - 2) / (k * k - 1)) * lam
    f_w = num / den
    df1 = k - 1
    df2 = (k * k - 1) / (3.0 * lam) if lam > 1e-18 else float(sum(ns) - k)
    p_w = f_sf(f_w, df1, df2)
    return {
        "test": "Welch's one-way ANOVA",
        "status": "ok",
        "F": _round_opt(f_w),
        "df1": df1,
        "df2": _round_opt(df2, 4),
        "p_value": _round_p(p_w),
    }


def _kruskal_wallis_core(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    """Tie-corrected Kruskal-Wallis H test + epsilon^2 & eta^2_H."""
    k = len(groups)
    ns = [len(g) for g in groups]
    n_tot = sum(ns)
    if k < 2 or any(n < 1 for n in ns) or n_tot <= k:
        return {"test": "Kruskal-Wallis H test", "status": "insufficient_data"}
    all_v = [x for g in groups for x in g]
    ranks, ties = rankdata(all_v)
    idx = 0
    r_sums = []
    for n in ns:
        r_sums.append(math.fsum(ranks[idx : idx + n]))
        idx += n
    h_raw = (12.0 / (n_tot * (n_tot + 1.0))) * math.fsum((rs ** 2) / n for rs, n in zip(r_sums, ns)) - 3.0 * (n_tot + 1.0)
    tie_denom = 1.0 - math.fsum(t ** 3 - t for t in ties) / (n_tot ** 3 - n_tot) if n_tot > 1 else 0.0
    if tie_denom <= 1e-18:
        return {
            "test": "Kruskal-Wallis H test",
            "status": "degenerate_all_tied",
            "H": 0.0,
            "df": k - 1,
            "p_value": 1.0,
            "epsilon_squared": 0.0,
            "eta_squared_H": 0.0,
        }
    h_val = max(0.0, h_raw / tie_denom)
    df = k - 1
    p_val = chi2_sf(h_val, df)
    eps2 = h_val / (n_tot - 1.0)
    eta2_h = max(0.0, (h_val - k + 1.0) / (n_tot - k))
    return {
        "test": "Kruskal-Wallis H test",
        "status": "ok",
        "H": _round_opt(h_val),
        "df": df,
        "p_value": _round_p(p_val),
        "epsilon_squared": _round_opt(eps2),
        "eta_squared_H": _round_opt(eta2_h),
        "ties_present": bool(ties),
    }


def _posthoc_tukey(names: Sequence[str], groups: Sequence[Sequence[float]], ms_w: float, df_w: int, alpha: float = 0.05) -> List[Dict[str, Any]]:
    k = len(names)
    q_crit = studentized_range_ppf(1.0 - alpha, k, df_w)
    all_scale_sq = max((x * x for g in groups for x in g), default=0.0)
    ms_degenerate = _is_degenerate_var(ms_w, all_scale_sq)
    pairs: List[Dict[str, Any]] = []
    for i in range(k):
        for j in range(i + 1, k):
            g1, g2 = groups[i], groups[j]
            diff = mean(g1) - mean(g2)
            pair_scale = math.sqrt(max((x * x for x in (*g1, *g2)), default=0.0))
            se_tukey = math.sqrt(max(0.0, 0.5 * ms_w * (1.0 / len(g1) + 1.0 / len(g2))))
            if ms_degenerate or se_tukey <= 0.0 or (pair_scale > 0.0 and se_tukey <= 1e-13 * pair_scale):
                same_mean = abs(diff) <= max(0.0, 1e-13 * pair_scale)
                pairs.append(
                    {
                        "pair": f"{names[i]} - {names[j]}",
                        "mean_diff": _round_scale(diff),
                        "se": 0.0,
                        "q_statistic": 0.0 if same_mean else None,
                        "df": df_w,
                        "p_adjusted": 1.0 if same_mean else None,
                        "significant": False,
                        "method": "Tukey-Kramer HSD",
                        "status": "degenerate_zero_within_variance",
                        "note": "Pooled within-group standard error is zero; parametric Tukey HSD is undefined for non-zero mean differences.",
                    }
                )
                continue
            q_stat = abs(diff) / se_tukey
            p_adj = studentized_range_sf(q_stat, k, df_w)
            p_bonf_t = min(1.0, 0.5 * k * (k - 1) * t_sf_two_sided(q_stat / math.sqrt(2.0), df_w)) if q_stat > 0 else 1.0
            if is_finite(p_adj) and p_adj > p_bonf_t:
                p_adj = p_bonf_t
            is_underflow = bool(q_stat > 8.0 and p_adj == 0.0)
            half = q_crit * se_tukey
            hg, _, _ = _hedges_g_independent(g1, g2, welch=False)
            entry_t: Dict[str, Any] = {
                "pair": f"{names[i]} - {names[j]}",
                "mean_diff": _round_scale(diff),
                "se": _round_scale(se_tukey),
                "q_statistic": _round_opt(q_stat),
                "df": df_w,
                "p_adjusted": _round_p(p_adj),
                "ci95_simultaneous": [_round_scale(diff - half), _round_scale(diff + half)],
                "hedges_g": _round_opt(hg),
                "significant": bool(is_finite(p_adj) and p_adj < alpha),
                "method": "Tukey-Kramer HSD",
            }
            if is_underflow:
                entry_t["p_float64_underflow"] = True
                entry_t["p_display"] = "< 1e-300 (IEEE-754 float64 underflow)"
                entry_t["p_bonferroni_t_upper_bound"] = _round_p(p_bonf_t)
            pairs.append(entry_t)
    return pairs


def _posthoc_games_howell(names: Sequence[str], groups: Sequence[Sequence[float]], alpha: float = 0.05) -> List[Dict[str, Any]]:
    k = len(names)
    pairs: List[Dict[str, Any]] = []
    for i in range(k):
        for j in range(i + 1, k):
            g1, g2 = groups[i], groups[j]
            n1, n2 = len(g1), len(g2)
            v1, v2 = variance(g1, ddof=1), variance(g2, ddof=1)
            diff = mean(g1) - mean(g2)
            pair_scale = math.sqrt(max((x * x for x in (*g1, *g2)), default=0.0))
            se_pair = math.sqrt(max(0.0, v1 / n1 + v2 / n2))
            if se_pair <= 0.0 or (pair_scale > 0.0 and se_pair <= 1e-13 * pair_scale):
                pairs.append(
                    {
                        "pair": f"{names[i]} - {names[j]}",
                        "mean_diff": _round_scale(diff),
                        "p_adjusted": 1.0 if abs(diff) <= max(0.0, 1e-13 * pair_scale) else None,
                        "significant": False,
                        "method": "Games-Howell",
                        "note": "Zero variance in both groups.",
                    }
                )
                continue
            df_ij = ((v1 / n1 + v2 / n2) ** 2) / (((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1))
            q_stat = abs(diff) / (se_pair / math.sqrt(2.0))
            p_adj = studentized_range_sf(q_stat, k, df_ij)
            p_bonf_t = min(1.0, 0.5 * k * (k - 1) * t_sf_two_sided(q_stat / math.sqrt(2.0), df_ij)) if q_stat > 0 else 1.0
            if is_finite(p_adj) and p_adj > p_bonf_t:
                p_adj = p_bonf_t
            is_underflow = bool(q_stat > 8.0 and p_adj == 0.0)
            q_crit = studentized_range_ppf(1.0 - alpha, k, df_ij)
            half = (q_crit / math.sqrt(2.0)) * se_pair
            hg, _, _ = _hedges_g_independent(g1, g2, welch=True)
            entry_gh: Dict[str, Any] = {
                "pair": f"{names[i]} - {names[j]}",
                "mean_diff": _round_opt(diff),
                "se": _round_opt(se_pair),
                "q_statistic": _round_opt(q_stat),
                "df": _round_opt(df_ij, 4),
                "p_adjusted": _round_p(p_adj),
                "ci95_simultaneous": [_round_opt(diff - half), _round_opt(diff + half)],
                "hedges_g_welch": _round_opt(hg),
                "significant": bool(is_finite(p_adj) and p_adj < alpha),
                "method": "Games-Howell",
            }
            if is_underflow:
                entry_gh["p_float64_underflow"] = True
                entry_gh["p_display"] = "< 1e-300 (IEEE-754 float64 underflow)"
                entry_gh["p_bonferroni_t_upper_bound"] = _round_p(p_bonf_t)
            pairs.append(entry_gh)
    return pairs


def _posthoc_dunn(names: Sequence[str], groups: Sequence[Sequence[float]], alpha: float = 0.05) -> List[Dict[str, Any]]:
    """Dunn's pairwise rank test with tie correction + Holm and BH-FDR adjusted p-values."""
    k = len(names)
    ns = [len(g) for g in groups]
    n_tot = sum(ns)
    all_v = [x for g in groups for x in g]
    ranks, ties = rankdata(all_v)
    tie_term = math.fsum(t ** 3 - t for t in ties) / (12.0 * (n_tot - 1.0)) if n_tot > 1 else 0.0
    base_var = n_tot * (n_tot + 1.0) / 12.0 - tie_term

    idx = 0
    mean_ranks = []
    for n in ns:
        mean_ranks.append(mean(ranks[idx : idx + n]))
        idx += n

    raw_pairs: List[Dict[str, Any]] = []
    p_raw_list: List[float] = []
    for i in range(k):
        for j in range(i + 1, k):
            r_diff = mean_ranks[i] - mean_ranks[j]
            se = math.sqrt(max(0.0, base_var * (1.0 / ns[i] + 1.0 / ns[j])))
            z = (r_diff / se) if se > 1e-18 else 0.0
            p_raw = 2.0 * norm_sf(abs(z))
            p_raw_list.append(p_raw)
            cd = _cliffs_delta(groups[i], groups[j])
            hl = _hodges_lehmann_two_sample(groups[i], groups[j])
            raw_pairs.append(
                {
                    "pair": f"{names[i]} - {names[j]}",
                    "mean_rank_diff": _round_opt(r_diff, 4),
                    "z_statistic": _round_opt(z, 4),
                    "p_unadjusted": _round_p(p_raw),
                    "cliffs_delta": _round_opt(cd),
                    "hodges_lehmann_shift": _round_opt(hl),
                    "method": "Dunn's test (tie-adjusted)",
                }
            )
    p_holm = adjust_pvalues(p_raw_list, method="holm")
    p_bh = adjust_pvalues(p_raw_list, method="bh")
    for entry, ph, pbh in zip(raw_pairs, p_holm, p_bh):
        entry["p_adjusted_holm"] = _round_p(ph)
        entry["p_adjusted_bh_fdr"] = _round_p(pbh)
        entry["p_adjusted"] = entry["p_adjusted_holm"]
        entry["significant_holm"] = bool(is_finite(ph) and ph < alpha)
        entry["significant_bh_fdr"] = bool(is_finite(pbh) and pbh < alpha)
        entry["significant"] = entry["significant_holm"]
    return raw_pairs


def compare_k_groups(
    grouped_raw: Dict[str, Sequence[Any]],
    outcome_name: str = "outcome",
    unit: Optional[str] = None,
    alpha: float = 0.05,
    seed: int = 42,
    n_boot: int = 1200,
    requested_method: Optional[str] = None,
) -> Dict[str, Any]:
    """Compare k >= 3 independent groups with full assumption routing, effect sizes & post-hoc."""
    unit_str = unit or "unspecified (requires human confirmation)"
    names = list(grouped_raw.keys())
    grouped: Dict[str, List[float]] = {
        g: [v for v in (_clean_float(x) for x in grouped_raw[g]) if v is not None]
        for g in names
    }
    desc = {
        g: describe_vector(grouped_raw[g], name=f"{outcome_name} [{g}]", unit=unit_str, alpha=alpha, seed=seed + idx, n_boot=min(n_boot, 800))
        for idx, g in enumerate(names)
    }

    if len(names) < 2:
        return {
            "design": "k_independent_groups",
            "status": "blocked_insufficient_groups",
            "groups": names,
            "outcome": outcome_name,
            "unit": unit_str,
            "descriptives": desc,
            "error": f"At least 2 groups required; found {len(names)}.",
        }
    if len(names) == 2:
        return compare_two_groups(
            names[0],
            grouped_raw[names[0]],
            names[1],
            grouped_raw[names[1]],
            outcome_name=outcome_name,
            unit=unit_str,
            alpha=alpha,
            seed=seed,
            n_boot=n_boot,
            requested_method=requested_method,
        )

    small_groups = [g for g in names if len(grouped[g]) < 2]
    if small_groups:
        return {
            "design": "k_independent_groups",
            "status": "blocked_insufficient_n",
            "groups": names,
            "outcome": outcome_name,
            "unit": unit_str,
            "descriptives": desc,
            "error": f"Group(s) {small_groups} have fewer than 2 valid numeric observations.",
        }

    assumptions = check_group_assumptions(grouped, alpha=alpha)
    group_lists = [grouped[g] for g in names]
    anova_raw = _one_way_anova_raw(group_lists)
    anova_res = _one_way_anova_core(group_lists)
    welch_res = _welch_anova_core(group_lists)
    kw_res = _kruskal_wallis_core(group_lists)

    def _finite_or_nan(val: Any) -> float:
        return float(val) if (val is not None and is_finite(val)) else float("nan")

    # Bootstrap CIs for omega^2 and epsilon^2 (preserving legitimate 0.0 draws)
    om_lo, om_hi, _ = bootstrap_ci(
        lambda *gs: _finite_or_nan(_one_way_anova_raw(gs).get("omega_squared")),
        group_lists,
        n_boot=min(n_boot, 800),
        alpha=alpha,
        seed=seed + 40,
    )
    ep_lo, ep_hi, _ = bootstrap_ci(
        lambda *gs: _finite_or_nan(_kruskal_wallis_core(gs).get("epsilon_squared")),
        group_lists,
        n_boot=min(n_boot, 800),
        alpha=alpha,
        seed=seed + 50,
    )

    decision_trace: List[str] = []
    if assumptions["zero_variance_groups"]:
        primary_key = "kruskal_wallis"
        decision_trace.append(
            f"Zero variance in group(s) {assumptions['zero_variance_groups']} -> routing to Kruskal-Wallis + Dunn's post-hoc (Holm/BH-FDR)."
        )
    elif not assumptions["all_groups_practically_normal"]:
        primary_key = "kruskal_wallis"
        decision_trace.append(
            "At least one group violates practical normality -> routing to Kruskal-Wallis H test + Dunn's post-hoc (Holm & BH-FDR); "
            "Welch's ANOVA retained for sensitivity comparison."
        )
    elif not assumptions["homoscedastic"]:
        primary_key = "welch_anova"
        decision_trace.append(
            "Groups satisfy practical normality but violate homogeneity of variance "
            f"(Levene p={_format_p(assumptions['homogeneity_of_variance'].get('p_value'))}, var_ratio={assumptions['variance_ratio_max_to_min']}) -> "
            "routing to Welch's one-way ANOVA + Games-Howell post-hoc (Kruskal-Wallis retained for sensitivity)."
        )
    else:
        primary_key = "one_way_anova"
        decision_trace.append(
            "Groups satisfy practical normality and homogeneity of variance -> routing to Classic One-Way ANOVA + Tukey HSD post-hoc "
            "(Welch's ANOVA and Kruskal-Wallis retained for sensitivity)."
        )

    tests_map = {
        "one_way_anova": anova_res,
        "welch_anova": welch_res,
        "kruskal_wallis": kw_res,
    }
    auto_key = primary_key
    req_norm = normalize_requested_method(requested_method)
    if req_norm in tests_map and tests_map[req_norm].get("status") == "ok":
        primary_key = req_norm
        selection_mode = "explicit_requested"
        if req_norm != auto_key:
            decision_trace.append(
                f"Explicitly requested method '{req_norm}' applied as primary per pre-specified plan "
                f"(assumption-routed reference '{auto_key}' retained alongside)."
            )
    else:
        selection_mode = "assumption_routed"
        if req_norm:
            decision_trace.append(
                f"Requested method '{req_norm}' is not applicable/valid for k={len(names)} group comparison -> fell back to assumption-routed '{primary_key}'."
            )
    primary = tests_map[primary_key]
    p_omni = primary.get("p_value")

    posthoc_method = ""
    posthoc_pairs: List[Dict[str, Any]] = []
    posthoc_note = ""
    if primary_key == "one_way_anova" and anova_res.get("status") == "ok":
        posthoc_method = "Tukey-Kramer HSD"
        posthoc_pairs = _posthoc_tukey(names, group_lists, float(anova_raw["ms_within"]), int(anova_raw["df2"]), alpha=alpha)
    elif primary_key == "welch_anova" and welch_res.get("status") == "ok":
        posthoc_method = "Games-Howell"
        posthoc_pairs = _posthoc_games_howell(names, group_lists, alpha=alpha)
    else:
        posthoc_method = "Dunn's test (Holm & BH-FDR)"
        posthoc_pairs = _posthoc_dunn(names, group_lists, alpha=alpha)

    if p_omni is not None and is_finite(p_omni) and p_omni >= alpha:
        posthoc_note = (
            f"Omnibus test was not statistically significant (p={_format_p(p_omni)} >= {alpha}); "
            "pairwise estimates are shown for transparency only and should NOT be interpreted as confirmatory."
        )
    else:
        posthoc_note = f"Omnibus test significant (p={_format_p(p_omni)} < {alpha}); pairwise multiplicity controlled via {posthoc_method}."

    alt_key = "kruskal_wallis" if primary_key != "kruskal_wallis" else "welch_anova"
    eta2 = anova_res.get("eta_squared")
    omega2 = anova_res.get("omega_squared")
    eps2 = kw_res.get("epsilon_squared")

    return {
        "design": "k_independent_groups",
        "status": "ok" if primary.get("status") == "ok" else "partial_degenerate",
        "selection_mode": selection_mode,
        "groups": names,
        "outcome": outcome_name,
        "unit": unit_str,
        "alpha": alpha,
        "seed": seed,
        "descriptives": desc,
        "assumptions": assumptions,
        "decision_trace": decision_trace,
        "primary_test_key": primary_key,
        "primary_test": primary,
        "sensitivity_counterpart_key": alt_key,
        "all_tests": tests_map,
        "effect_sizes": {
            "eta_squared": {
                "estimate": eta2,
                "magnitude": _effect_label_eta2(float(eta2)) if is_finite(eta2) else "uncomputable",
            },
            "omega_squared": {
                "estimate": omega2,
                "ci95_bootstrap": [_round_opt(om_lo), _round_opt(om_hi)],
                "magnitude": _effect_label_eta2(float(omega2)) if is_finite(omega2) else "uncomputable",
                "note": "Less biased estimate of population variance explained than eta^2.",
            },
            "epsilon_squared_kruskal": {
                "estimate": eps2,
                "ci95_bootstrap": [_round_opt(ep_lo), _round_opt(ep_hi)],
                "magnitude": _effect_label_eta2(float(eps2)) if is_finite(eps2) else "uncomputable",
            },
            "eta_squared_H_kruskal": kw_res.get("eta_squared_H"),
        },
        "post_hoc": {
            "method": posthoc_method,
            "n_comparisons": len(posthoc_pairs),
            "note": posthoc_note,
            "pairs": posthoc_pairs,
        },
    }


# ---------------------------------------------------------------------------
# 7. Correlation analysis (Pearson, Spearman, Kendall + CI + multiplicity)
# ---------------------------------------------------------------------------


def _pearson_core(x: Sequence[float], y: Sequence[float], alpha: float = 0.05) -> Dict[str, Any]:
    n = len(x)
    if n < 3:
        return {"test": "Pearson correlation", "status": "insufficient_n", "n": n}
    mx, my = mean(x), mean(y)
    sxx = math.fsum((a - mx) ** 2 for a in x)
    syy = math.fsum((b - my) ** 2 for b in y)
    if sxx <= 1e-18 or syy <= 1e-18:
        return {"test": "Pearson correlation", "status": "degenerate_zero_variance", "n": n, "r": None, "p_value": None}
    sxy = math.fsum((a - mx) * (b - my) for a, b in zip(x, y))
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    df = n - 2
    if abs(r) >= 1.0 - 1e-15:
        t_val, p_val = float("inf"), 0.0
        ci = [r, r]
    else:
        t_val = r * math.sqrt(df / (1.0 - r * r))
        p_val = t_sf_two_sided(t_val, df)
        if n > 3:
            z = 0.5 * math.log((1.0 + r) / (1.0 - r))
            se_z = 1.0 / math.sqrt(n - 3.0)
            zc = norm_ppf(1.0 - alpha / 2.0)
            ci = [math.tanh(z - zc * se_z), math.tanh(z + zc * se_z)]
        else:
            ci = [None, None]
    return {
        "test": "Pearson correlation",
        "status": "ok",
        "n": n,
        "r": _round_opt(r),
        "statistic": _round_opt(r),
        "r_squared": _round_opt(r * r),
        "t": _round_opt(t_val) if math.isfinite(t_val) else None,
        "df": df,
        "p_value": _round_p(p_val),
        "ci95_fisher_z": [_round_opt(ci[0]), _round_opt(ci[1])],
        "magnitude": _effect_label_r(abs(r)),
        "ci_p_consistency": _ci_p_consistency(ci[0], ci[1], p_val, 0.0, alpha),
    }


def _spearman_core(x: Sequence[float], y: Sequence[float], alpha: float = 0.05, seed: int = 42, n_boot: int = 1000) -> Dict[str, Any]:
    n = len(x)
    if n < 3:
        return {"test": "Spearman rank correlation", "status": "insufficient_n", "n": n}
    rx, _ = rankdata(x)
    ry, _ = rankdata(y)
    pr = _pearson_core(rx, ry, alpha=alpha)
    if pr.get("status") != "ok":
        return {"test": "Spearman rank correlation", "status": pr.get("status"), "n": n, "rho": None, "statistic": None, "p_value": None}
    rho = float(pr["r"])
    p_val = float(pr["p_value"])
    if sp_stats is not None:
        try:
            res = sp_stats.spearmanr(x, y)
            if math.isfinite(float(res.statistic)) and math.isfinite(float(res.pvalue)):
                rho = float(res.statistic)
                p_val = float(res.pvalue)
        except Exception:
            pass
    def _spearman_draw(a: Sequence[float], b: Sequence[float]) -> float:
        r_val = _pearson_core(rankdata(a)[0], rankdata(b)[0]).get("r")
        return float(r_val) if (r_val is not None and is_finite(r_val)) else float("nan")

    lo, hi, _ = bootstrap_ci(
        _spearman_draw,
        [x, y],
        n_boot=min(n_boot, 800),
        alpha=alpha,
        seed=seed + 60,
        paired=True,
    )
    return {
        "test": "Spearman rank correlation",
        "status": "ok",
        "n": n,
        "rho": _round_opt(rho),
        "statistic": _round_opt(rho),
        "df": n - 2,
        "p_value": _round_p(p_val),
        "ci95_bootstrap": [_round_opt(lo), _round_opt(hi)],
        "magnitude": _effect_label_r(abs(rho)),
        "ci_p_consistency": _ci_p_consistency(lo, hi, p_val, 0.0, alpha),
    }


def _kendall_tau_b(x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    n = len(x)
    if n < 3:
        return {"test": "Kendall tau-b", "status": "insufficient_n", "n": n}
    if sp_stats is not None:
        try:
            res = sp_stats.kendalltau(x, y, variant="b")
            if math.isfinite(float(res.statistic)) and math.isfinite(float(res.pvalue)):
                return {
                    "test": "Kendall tau-b",
                    "status": "ok",
                    "n": n,
                    "tau_b": _round_opt(float(res.statistic)),
                    "statistic": _round_opt(float(res.statistic)),
                    "p_value": _round_p(float(res.pvalue)),
                }
        except Exception:
            pass
    if n > 1500:
        return {"test": "Kendall tau-b", "status": "skipped_large_n_without_scipy", "n": n}
    conc = disc = tx = ty = 0
    for i in range(n):
        for j in range(i + 1, n):
            dx = x[i] - x[j]
            dy = y[i] - y[j]
            if dx == 0 and dy == 0:
                continue
            elif dx == 0:
                tx += 1
            elif dy == 0:
                ty += 1
            elif dx * dy > 0:
                conc += 1
            else:
                disc += 1
    denom = math.sqrt((conc + disc + tx) * (conc + disc + ty))
    if denom <= 0:
        return {"test": "Kendall tau-b", "status": "degenerate_zero_variance", "n": n}
    tau = (conc - disc) / denom
    # Normal approx variance (classic Kendall)
    v0 = n * (n - 1) * (2 * n + 5) / 18.0
    z = (conc - disc) / math.sqrt(max(1e-18, v0))
    p = 2.0 * norm_sf(abs(z))
    return {"test": "Kendall tau-b", "status": "ok", "n": n, "tau_b": _round_opt(tau), "statistic": _round_opt(tau), "p_value": _round_p(p)}


def correlation_analysis(
    x_name: str,
    x_raw: Sequence[Any],
    y_name: str,
    y_raw: Sequence[Any],
    x_unit: Optional[str] = None,
    y_unit: Optional[str] = None,
    alpha: float = 0.05,
    seed: int = 42,
    n_boot: int = 1000,
    requested_method: Optional[str] = None,
) -> Dict[str, Any]:
    """Bivariate correlation with normality/outlier routing, Pearson + Spearman + Kendall."""
    n_rows = min(len(x_raw), len(y_raw))
    xc, yc = [], []
    for i in range(n_rows):
        a, b = _clean_float(x_raw[i]), _clean_float(y_raw[i])
        if a is not None and b is not None:
            xc.append(a)
            yc.append(b)
    n_valid = len(xc)
    dx = describe_vector(xc, name=x_name, unit=x_unit, alpha=alpha, seed=seed, n_boot=min(n_boot, 600))
    dy = describe_vector(yc, name=y_name, unit=y_unit, alpha=alpha, seed=seed + 1, n_boot=min(n_boot, 600))

    if n_valid < 3:
        return {
            "design": "bivariate_correlation",
            "status": "blocked_insufficient_n",
            "variables": [x_name, y_name],
            "n_total_rows": n_rows,
            "n_complete_pairs": n_valid,
            "descriptives": {x_name: dx, y_name: dy},
            "error": f"At least 3 complete pairs required; found {n_valid}.",
        }

    pearson = _pearson_core(xc, yc, alpha=alpha)
    spearman = _spearman_core(xc, yc, alpha=alpha, seed=seed, n_boot=n_boot)
    kendall = _kendall_tau_b(xc, yc)

    both_normal = bool(dx.get("normality", {}).get("practically_normal") and dy.get("normality", {}).get("practically_normal"))
    decision_trace: List[str] = []
    if pearson.get("status") != "ok":
        primary_key = "spearman"
        decision_trace.append("Pearson undefined (e.g. zero variance) -> checking Spearman.")
    elif both_normal:
        primary_key = "pearson"
        decision_trace.append(
            "Both variables satisfy practical normality -> routing to Pearson r (with Fisher-z 95% CI); "
            "Spearman rho and Kendall tau-b retained for monotonic/outlier sensitivity."
        )
    else:
        primary_key = "spearman"
        decision_trace.append(
            "At least one variable is skewed/non-normal -> routing to Spearman rank correlation rho "
            "(with bootstrap 95% CI); Pearson r retained for linear sensitivity."
        )

    tests_map = {"pearson": pearson, "spearman": spearman, "kendall": kendall}
    auto_key = primary_key
    req_norm = normalize_requested_method(requested_method)
    if req_norm in tests_map and tests_map[req_norm].get("status") == "ok":
        primary_key = req_norm
        selection_mode = "explicit_requested"
        if req_norm != auto_key:
            decision_trace.append(
                f"Explicitly requested method '{req_norm}' applied as primary per pre-specified plan "
                f"(assumption-routed reference '{auto_key}' retained alongside)."
            )
    else:
        selection_mode = "assumption_routed"
    return {
        "design": "bivariate_correlation",
        "status": "ok" if tests_map[primary_key].get("status") == "ok" else "partial_degenerate",
        "selection_mode": selection_mode,
        "variables": [x_name, y_name],
        "units": {x_name: x_unit or "unspecified", y_name: y_unit or "unspecified"},
        "n_total_rows": n_rows,
        "n_complete_pairs": n_valid,
        "n_incomplete_pairs_dropped": n_rows - n_valid,
        "alpha": alpha,
        "seed": seed,
        "descriptives": {x_name: dx, y_name: dy},
        "decision_trace": decision_trace,
        "primary_test_key": primary_key,
        "primary_test": tests_map[primary_key],
        "sensitivity_counterpart_key": "spearman" if primary_key == "pearson" else "pearson",
        "all_tests": tests_map,
    }


# ---------------------------------------------------------------------------
# 8. Simple & Multiple OLS Regression (HC3 robust SE, VIF, Breusch-Pagan, Cook D)
# ---------------------------------------------------------------------------


def describe_categorical(
    raw_values: Sequence[Any],
    name: str = "category",
    alpha: float = 0.05,
) -> Dict[str, Any]:
    """Frequency table with proportions and Wilson 95% CIs for a categorical variable."""
    n_total = len(raw_values)
    valid = [str(v).strip() for v in raw_values if v is not None and str(v).strip() != ""]
    n_valid = len(valid)
    n_missing = n_total - n_valid
    counts = Counter(valid)
    levels = []
    for lvl, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        lo, hi = wilson_ci(cnt, n_valid, alpha=alpha) if n_valid > 0 else (float("nan"), float("nan"))
        levels.append(
            {
                "level": lvl,
                "count": cnt,
                "proportion": _round_opt(cnt / n_valid) if n_valid > 0 else None,
                "pct": _round_opt(100.0 * cnt / n_valid, 4) if n_valid > 0 else None,
                "ci95_wilson": [_round_opt(lo), _round_opt(hi)],
            }
        )
    return {
        "variable": name,
        "n_total": n_total,
        "n_valid": n_valid,
        "n_missing": n_missing,
        "missing_pct": round(100.0 * n_missing / n_total, 4) if n_total > 0 else 0.0,
        "n_unique": len(counts),
        "levels": levels,
    }


def correlation_matrix(
    rows: Sequence[Dict[str, Any]],
    numeric_cols: Sequence[str],
    alpha: float = 0.05,
    max_cols: int = 15,
) -> Dict[str, Any]:
    """Compute pairwise Pearson & Spearman correlation matrices with Holm & BH-FDR adjustments."""
    cols = list(numeric_cols)[:max_cols]
    k = len(cols)
    if k < 2:
        return {"status": "insufficient_numeric_columns", "columns": cols, "pairs": []}

    pearson_mat: List[List[Optional[float]]] = [[1.0 if i == j else None for j in range(k)] for i in range(k)]
    spearman_mat: List[List[Optional[float]]] = [[1.0 if i == j else None for j in range(k)] for i in range(k)]
    pairs: List[Dict[str, Any]] = []
    p_pearson_raw: List[float] = []
    p_spearman_raw: List[float] = []

    for i in range(k):
        for j in range(i + 1, k):
            c1, c2 = cols[i], cols[j]
            xc: List[float] = []
            yc: List[float] = []
            for r in rows:
                a, b = _clean_float(r.get(c1)), _clean_float(r.get(c2))
                if a is not None and b is not None:
                    xc.append(a)
                    yc.append(b)
            n_pair = len(xc)
            pr = _pearson_core(xc, yc, alpha=alpha) if n_pair >= 3 else {"status": "insufficient_n"}
            if n_pair >= 3:
                rx, _ = rankdata(xc)
                ry, _ = rankdata(yc)
                sr_pr = _pearson_core(rx, ry, alpha=alpha)
                sp_rho = sr_pr.get("r")
                sp_p = sr_pr.get("p_value")
                if sp_stats is not None and sr_pr.get("status") == "ok":
                    try:
                        sres = sp_stats.spearmanr(xc, yc)
                        if math.isfinite(float(sres.statistic)) and math.isfinite(float(sres.pvalue)):
                            sp_rho = _round_opt(float(sres.statistic))
                            sp_p = _round_p(float(sres.pvalue))
                    except Exception:
                        pass
            else:
                sp_rho, sp_p = None, None

            r_val = pr.get("r")
            p_val = pr.get("p_value")
            pearson_mat[i][j] = pearson_mat[j][i] = r_val
            spearman_mat[i][j] = spearman_mat[j][i] = sp_rho
            p_pearson_raw.append(float(p_val) if p_val is not None and is_finite(p_val) else float("nan"))
            p_spearman_raw.append(float(sp_p) if sp_p is not None and is_finite(sp_p) else float("nan"))
            pairs.append(
                {
                    "var1": c1,
                    "var2": c2,
                    "n_complete": n_pair,
                    "pearson_r": r_val,
                    "pearson_ci95": pr.get("ci95_fisher_z"),
                    "pearson_p_raw": p_val,
                    "spearman_rho": sp_rho,
                    "spearman_p_raw": sp_p,
                }
            )

    p_p_holm = adjust_pvalues(p_pearson_raw, "holm")
    p_p_bh = adjust_pvalues(p_pearson_raw, "bh")
    p_s_holm = adjust_pvalues(p_spearman_raw, "holm")
    p_s_bh = adjust_pvalues(p_spearman_raw, "bh")

    for entry, pph, ppbh, psh, psbh in zip(pairs, p_p_holm, p_p_bh, p_s_holm, p_s_bh):
        entry["pearson_p_holm"] = _round_p(pph)
        entry["pearson_p_bh_fdr"] = _round_p(ppbh)
        entry["spearman_p_holm"] = _round_p(psh)
        entry["spearman_p_bh_fdr"] = _round_p(psbh)
        entry["pearson_significant_holm"] = bool(is_finite(pph) and pph < alpha)
        entry["spearman_significant_holm"] = bool(is_finite(psh) and psh < alpha)

    top_pairs = sorted(
        [p for p in pairs if p.get("spearman_rho") is not None],
        key=lambda item: abs(float(item["spearman_rho"])),
        reverse=True,
    )[:10]

    return {
        "status": "ok",
        "columns": cols,
        "n_columns": k,
        "n_pairs": len(pairs),
        "alpha": alpha,
        "multiplicity_methods": ["holm", "bh_fdr"],
        "pearson_matrix": pearson_mat,
        "spearman_matrix": spearman_mat,
        "top_pairs_by_abs_spearman": top_pairs,
        "pairs": pairs,
    }


def ols_regression(
    rows: Sequence[Dict[str, Any]],
    outcome: str,
    predictors: Sequence[str],
    units: Optional[Dict[str, str]] = None,
    alpha: float = 0.05,
) -> Dict[str, Any]:
    """OLS linear regression with classic + HC3 robust SEs, standardized beta, VIF, BP & Cook D."""
    units = units or {}
    y_vec: List[float] = []
    X_raw: List[List[float]] = []
    kept_indices: List[int] = []
    dropped_indices: List[int] = []

    for idx, r in enumerate(rows):
        yv = _clean_float(r.get(outcome))
        xv = [_clean_float(r.get(p)) for p in predictors]
        if yv is not None and all(v is not None for v in xv):
            y_vec.append(yv)
            X_raw.append([float(v) for v in xv])  # type: ignore[arg-type]
            kept_indices.append(r.get("_raw_row_index", idx))
        else:
            dropped_indices.append(r.get("_raw_row_index", idx))

    n = len(y_vec)
    p = len(predictors)
    if n <= p + 2:
        return {
            "design": "ols_regression",
            "status": "blocked_insufficient_n",
            "outcome": outcome,
            "predictors": list(predictors),
            "n_total_rows": len(rows),
            "n_complete": n,
            "n_dropped_missing": len(dropped_indices),
            "error": f"Insufficient complete observations (n={n}) for {p} predictor(s) + intercept.",
        }

    # Check constant predictors
    const_preds = [
        predictors[j]
        for j in range(p)
        if stdev([X_raw[i][j] for i in range(n)], ddof=1) <= 1e-18
    ]
    if const_preds:
        return {
            "design": "ols_regression",
            "status": "blocked_constant_predictor",
            "outcome": outcome,
            "predictors": list(predictors),
            "constant_predictors": const_preds,
            "error": f"Predictor(s) {const_preds} have zero variance; design matrix is singular.",
        }

    X = [[1.0] + row for row in X_raw]
    Xt = mat_transpose(X)
    XtX = mat_mul(Xt, X)
    XtX_inv = mat_invert(XtX)
    if XtX_inv is None:
        return {
            "design": "ols_regression",
            "status": "blocked_collinear_singular_matrix",
            "outcome": outcome,
            "predictors": list(predictors),
            "error": "Design matrix X'X is singular (exact multicollinearity among predictors).",
        }

    Xty = mat_mul(Xt, [[v] for v in y_vec])
    beta = [row[0] for row in mat_mul(XtX_inv, Xty)]
    y_hat = [math.fsum(X[i][j] * beta[j] for j in range(p + 1)) for i in range(n)]
    resid = [y_vec[i] - y_hat[i] for i in range(n)]

    y_mean = mean(y_vec)
    ss_tot = math.fsum((v - y_mean) ** 2 for v in y_vec)
    ss_res = math.fsum(e * e for e in resid)
    ss_reg = max(0.0, ss_tot - ss_res)
    df_model = p
    df_resid = n - p - 1
    r2 = (1.0 - ss_res / ss_tot) if ss_tot > 1e-18 else 0.0
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1.0) / df_resid
    mse = ss_res / df_resid
    rmse = math.sqrt(max(0.0, mse))
    f_stat = ((ss_reg / df_model) / mse) if mse > 1e-18 else float("inf")
    f_p = f_sf(f_stat, df_model, df_resid) if math.isfinite(f_stat) else 0.0

    # Hat diagonal h_ii and HC3 meat: X' diag(e_i^2 / (1-h_ii)^2) X
    h_diag: List[float] = []
    cook_d: List[Tuple[int, float]] = []
    hc3_meat = [[0.0] * (p + 1) for _ in range(p + 1)]
    for i in range(n):
        xi = X[i]
        # h_ii = x_i' (X'X)^-1 x_i
        tmp = [math.fsum(XtX_inv[a][b] * xi[b] for b in range(p + 1)) for a in range(p + 1)]
        hi = math.fsum(xi[a] * tmp[a] for a in range(p + 1))
        hi_clamped = min(hi, 0.999999)
        h_diag.append(hi)
        w_i = (resid[i] / (1.0 - hi_clamped)) ** 2
        for a in range(p + 1):
            for b in range(p + 1):
                hc3_meat[a][b] += w_i * xi[a] * xi[b]
        if mse > 1e-18 and hi_clamped < 0.999999:
            di = ((resid[i] ** 2) / ((p + 1) * mse)) * (hi_clamped / ((1.0 - hi_clamped) ** 2))
            cook_d.append((kept_indices[i], di))

    cov_hc3 = mat_mul(mat_mul(XtX_inv, hc3_meat), XtX_inv)
    tcrit = t_ppf(1.0 - alpha / 2.0, df_resid)

    # Residual diagnostics: normality + Breusch-Pagan heteroscedasticity
    res_sw_w, res_sw_p = shapiro_wilk(resid) if 3 <= n <= 5000 else (float("nan"), float("nan"))
    res_skew = skewness_g1(resid)
    res_kurt = excess_kurtosis_g2(resid) if n >= 4 else float("nan")
    res_norm_ok, res_norm_note = _practical_normality(n, res_sw_p, res_skew, res_kurt, alpha=alpha)

    # Breusch-Pagan test: regress e_i^2 on X, LM = n * R^2_aux ~ chi2(p)
    e2 = [e * e for e in resid]
    e2_mean = mean(e2)
    ss_e2_tot = math.fsum((v - e2_mean) ** 2 for v in e2)
    if ss_e2_tot > 1e-18:
        b_bp = [row[0] for row in mat_mul(XtX_inv, mat_mul(Xt, [[v] for v in e2]))]
        e2_hat = [math.fsum(X[i][j] * b_bp[j] for j in range(p + 1)) for i in range(n)]
        ss_e2_res = math.fsum((e2[i] - e2_hat[i]) ** 2 for i in range(n))
        r2_bp = max(0.0, 1.0 - ss_e2_res / ss_e2_tot)
        bp_lm = n * r2_bp
        bp_p = chi2_sf(bp_lm, p)
    else:
        bp_lm, bp_p = 0.0, 1.0
    heteroscedastic = bool(is_finite(bp_p) and bp_p < alpha)

    # VIF for each predictor when p >= 2
    vifs: Dict[str, Optional[float]] = {}
    if p == 1:
        vifs[predictors[0]] = 1.0
    else:
        for j, pname in enumerate(predictors):
            yj = [X_raw[i][j] for i in range(n)]
            Xj = [[1.0] + [X_raw[i][k] for k in range(p) if k != j] for i in range(n)]
            Xjt = mat_transpose(Xj)
            inv_j = mat_invert(mat_mul(Xjt, Xj))
            if inv_j is None:
                vifs[pname] = float("inf")
                continue
            bj = [row[0] for row in mat_mul(inv_j, mat_mul(Xjt, [[v] for v in yj]))]
            yj_hat = [math.fsum(Xj[i][m] * bj[m] for m in range(p)) for i in range(n)]
            ym_j = mean(yj)
            sst_j = math.fsum((v - ym_j) ** 2 for v in yj)
            ssr_j = math.fsum((yj[i] - yj_hat[i]) ** 2 for i in range(n))
            r2_j = max(0.0, 1.0 - ssr_j / sst_j) if sst_j > 1e-18 else 0.0
            vifs[pname] = (1.0 / (1.0 - r2_j)) if r2_j < 0.999999 else float("inf")

    sd_y = stdev(y_vec, ddof=1)
    y_unit = units.get(outcome, "unspecified")
    coef_table: List[Dict[str, Any]] = []
    term_names = ["(Intercept)"] + list(predictors)
    for j, tname in enumerate(term_names):
        b = beta[j]
        se_ols = math.sqrt(max(0.0, mse * XtX_inv[j][j]))
        se_hc3 = math.sqrt(max(0.0, cov_hc3[j][j]))
        t_ols = b / se_ols if se_ols > 1e-18 else float("nan")
        p_ols = t_sf_two_sided(t_ols, df_resid) if is_finite(t_ols) else float("nan")
        t_hc3 = b / se_hc3 if se_hc3 > 1e-18 else float("nan")
        p_hc3 = t_sf_two_sided(t_hc3, df_resid) if is_finite(t_hc3) else float("nan")
        se_rec = se_hc3 if heteroscedastic else se_ols
        p_rec = p_hc3 if heteroscedastic else p_ols
        ci_rec = [b - tcrit * se_rec, b + tcrit * se_rec]

        std_beta = None
        unit_desc = y_unit
        vif_val = None
        if j > 0:
            sd_x = stdev([X_raw[i][j - 1] for i in range(n)], ddof=1)
            std_beta = (b * sd_x / sd_y) if (sd_y > 1e-18 and is_finite(sd_x)) else None
            x_unit = units.get(tname, "unspecified")
            unit_desc = f"{y_unit} per 1 {x_unit}"
            vif_val = vifs.get(tname)

        coef_table.append(
            {
                "term": tname,
                "estimate_B": _round_opt(b),
                "unit": unit_desc,
                "standardized_beta": _round_opt(std_beta),
                "se_ols": _round_opt(se_ols),
                "t_ols": _round_opt(t_ols),
                "p_ols": _round_p(p_ols),
                "se_hc3_robust": _round_opt(se_hc3),
                "t_hc3_robust": _round_opt(t_hc3),
                "p_hc3_robust": _round_p(p_hc3),
                "recommended_se_type": "HC3_robust" if heteroscedastic else "OLS_classical",
                "recommended_p": _round_p(p_rec),
                "recommended_ci95": [_round_opt(ci_rec[0]), _round_opt(ci_rec[1])],
                "vif": _round_opt(vif_val, 4) if (vif_val is not None and is_finite(vif_val)) else None,
                "ci_p_consistency": _ci_p_consistency(ci_rec[0], ci_rec[1], p_rec, 0.0, alpha),
            }
        )

    cook_thresh = 4.0 / n
    influential = sorted([(idx, d) for idx, d in cook_d if d > cook_thresh], key=lambda kv: -kv[1])
    high_vif = {k: round(v, 3) for k, v in vifs.items() if v is not None and v > 5.0}

    return {
        "design": "ols_regression",
        "status": "ok",
        "outcome": outcome,
        "predictors": list(predictors),
        "n_total_rows": len(rows),
        "n_complete": n,
        "n_dropped_missing": len(dropped_indices),
        "alpha": alpha,
        "model_fit": {
            "r_squared": _round_opt(r2),
            "adjusted_r_squared": _round_opt(adj_r2),
            "f_statistic": _round_opt(f_stat) if math.isfinite(f_stat) else None,
            "df_model": df_model,
            "df_resid": df_resid,
            "p_value": _round_p(f_p),
            "residual_se_rmse": _round_opt(rmse),
            "ss_model": _round_opt(ss_reg),
            "ss_residual": _round_opt(ss_res),
            "ss_total": _round_opt(ss_tot),
        },
        "diagnostics": {
            "residual_normality": {
                "W": _round_opt(res_sw_w),
                "p_value": _round_p(res_sw_p),
                "skewness_g1": _round_opt(res_skew),
                "excess_kurtosis_g2": _round_opt(res_kurt),
                "practically_normal": res_norm_ok,
                "note": res_norm_note,
            },
            "heteroscedasticity_breusch_pagan": {
                "LM_chi2": _round_opt(bp_lm),
                "df": p,
                "p_value": _round_p(bp_p),
                "heteroscedasticity_detected": heteroscedastic,
                "action": "Recommended HC3 heteroscedasticity-robust SEs and CIs." if heteroscedastic else "Classical OLS SEs adequate; HC3 also reported.",
            },
            "multicollinearity_vif": {k: (_round_opt(v, 4) if (v is not None and is_finite(v)) else "inf") for k, v in vifs.items()},
            "high_vif_warnings_gt5": high_vif,
            "influential_points_cooks_d": {
                "threshold_4_over_n": _round_opt(cook_thresh, 6),
                "count_exceeding_threshold": len(influential),
                "top_records": [{"row_index": idx, "cooks_d": _round_opt(d, 6)} for idx, d in influential[:15]],
            },
        },
        "coefficients": coef_table,
        "decision_trace": [
            f"Fitted OLS on n={n} complete cases (dropped {len(dropped_indices)} incomplete rows).",
            f"Breusch-Pagan p={_format_p(bp_p)} -> primary coefficient inference uses {'HC3 robust SE' if heteroscedastic else 'classical OLS SE'}.",
            f"Multicollinearity check: {'VIF > 5 flagged for ' + str(high_vif) if high_vif else 'all VIF <= 5'}.",
        ],
    }


# ---------------------------------------------------------------------------
# 9. Categorical contingency table analysis (Chi2, Fisher exact, Cramer V, OR)
# ---------------------------------------------------------------------------


def contingency_analysis(
    rows: Sequence[Dict[str, Any]],
    row_var: str,
    col_var: str,
    alpha: float = 0.05,
    seed: int = 42,
    n_boot: int = 1000,
    yates_correction: bool = False,
    requested_method: Optional[str] = None,
) -> Dict[str, Any]:
    """R x C contingency table analysis with expected-count guard, Fisher 2x2, Cramer's V, OR."""
    pairs = []
    n_missing = 0
    for r in rows:
        a, b = r.get(row_var), r.get(col_var)
        if a is None or b is None or str(a).strip() == "" or str(b).strip() == "":
            n_missing += 1
            continue
        pairs.append((str(a).strip(), str(b).strip()))

    n = len(pairs)
    row_levels = sorted({a for a, _ in pairs})
    col_levels = sorted({b for _, b in pairs})
    r_cnt, c_cnt = len(row_levels), len(col_levels)
    if n < 2 or r_cnt < 2 or c_cnt < 2:
        return {
            "design": "categorical_contingency",
            "status": "blocked_insufficient_levels",
            "variables": [row_var, col_var],
            "n_complete": n,
            "n_missing": n_missing,
            "row_levels": row_levels,
            "col_levels": col_levels,
            "error": f"Need at least 2 levels in both variables; got {r_cnt} x {c_cnt}.",
        }

    counts = [[0] * c_cnt for _ in range(r_cnt)]
    r_idx = {v: i for i, v in enumerate(row_levels)}
    c_idx = {v: j for j, v in enumerate(col_levels)}
    for a, b in pairs:
        counts[r_idx[a]][c_idx[b]] += 1

    row_totals = [sum(row) for row in counts]
    col_totals = [sum(counts[i][j] for i in range(r_cnt)) for j in range(c_cnt)]
    expected = [[row_totals[i] * col_totals[j] / n for j in range(c_cnt)] for i in range(r_cnt)]

    n_cells = r_cnt * c_cnt
    low_exp_lt5 = sum(1 for i in range(r_cnt) for j in range(c_cnt) if expected[i][j] < 5.0)
    low_exp_lt1 = sum(1 for i in range(r_cnt) for j in range(c_cnt) if expected[i][j] < 1.0)
    chi2_valid = (low_exp_lt1 == 0) and (low_exp_lt5 / n_cells <= 0.20)

    chi2_pearson = math.fsum(
        ((counts[i][j] - expected[i][j]) ** 2) / expected[i][j]
        for i in range(r_cnt)
        for j in range(c_cnt)
        if expected[i][j] > 0
    )
    df = (r_cnt - 1) * (c_cnt - 1)
    p_chi2_pearson = chi2_sf(chi2_pearson, df)

    chi2_yates = None
    p_chi2_yates = None
    if r_cnt == 2 and c_cnt == 2:
        chi2_yates = math.fsum(
            (max(0.0, abs(counts[i][j] - expected[i][j]) - 0.5) ** 2) / expected[i][j]
            for i in range(2)
            for j in range(2)
            if expected[i][j] > 0
        )
        p_chi2_yates = chi2_sf(chi2_yates, 1)

    use_yates = bool(yates_correction and r_cnt == 2 and c_cnt == 2 and chi2_yates is not None)
    chi2_stat = chi2_yates if use_yates else chi2_pearson
    p_chi2 = p_chi2_yates if use_yates else p_chi2_pearson

    # Cramer's V and Bergsma bias-corrected Cramer's V
    min_dim = min(r_cnt - 1, c_cnt - 1)
    cramers_v = math.sqrt(chi2_stat / (n * min_dim)) if (n * min_dim) > 0 else 0.0
    phi2_corr = max(0.0, chi2_stat / n - ((r_cnt - 1) * (c_cnt - 1)) / max(1, n - 1))
    r_corr = r_cnt - ((r_cnt - 1) ** 2) / max(1, n - 1)
    c_corr = c_cnt - ((c_cnt - 1) ** 2) / max(1, n - 1)
    denom_corr = min(r_corr - 1.0, c_corr - 1.0)
    cramers_v_corr = math.sqrt(phi2_corr / denom_corr) if denom_corr > 1e-12 else 0.0

    # Bootstrap CI for Cramer's V
    rng = random.Random(seed)
    boot_vs: List[float] = []
    for _ in range(min(n_boot, 800)):
        b_counts = [[0] * c_cnt for _ in range(r_cnt)]
        for _k in range(n):
            a, b = pairs[rng.randrange(n)]
            b_counts[r_idx[a]][c_idx[b]] += 1
        brt = [sum(row) for row in b_counts]
        bct = [sum(b_counts[i][j] for i in range(r_cnt)) for j in range(c_cnt)]
        bchi = 0.0
        for i in range(r_cnt):
            for j in range(c_cnt):
                be = brt[i] * bct[j] / n
                if be > 0:
                    bchi += ((b_counts[i][j] - be) ** 2) / be
        boot_vs.append(math.sqrt(bchi / (n * min_dim)))
    boot_vs.sort()
    cv_ci = [_round_opt(quantile(boot_vs, alpha / 2.0)), _round_opt(quantile(boot_vs, 1.0 - alpha / 2.0))]

    fisher_res = None
    two_by_two_effects = None
    if r_cnt == 2 and c_cnt == 2:
        a, b = counts[0][0], counts[0][1]
        c, d = counts[1][0], counts[1][1]
        or_val, p_fish = fisher_exact_2x2(counts)
        fisher_res = {
            "test": "Fisher's exact test (2x2 two-sided)",
            "status": "ok",
            "odds_ratio": _round_opt(or_val) if is_finite(or_val) else "inf",
            "p_value": _round_p(p_fish),
        }
        # Woolf CI (with Haldane-Anscombe 0.5 continuity correction if any cell == 0)
        aa, bb, cc, dd = float(a), float(b), float(c), float(d)
        haldane = min(a, b, c, d) == 0
        if haldane:
            aa, bb, cc, dd = aa + 0.5, bb + 0.5, cc + 0.5, dd + 0.5
        or_ci_est = (aa * dd) / (bb * cc)
        se_ln_or = math.sqrt(1.0 / aa + 1.0 / bb + 1.0 / cc + 1.0 / dd)
        zc = norm_ppf(1.0 - alpha / 2.0)
        or_ci = [math.exp(math.log(or_ci_est) - zc * se_ln_or), math.exp(math.log(or_ci_est) + zc * se_ln_or)]
        p1 = a / max(1, a + b)
        p2 = c / max(1, c + d)
        rd = p1 - p2
        se_rd = math.sqrt(p1 * (1.0 - p1) / max(1, a + b) + p2 * (1.0 - p2) / max(1, c + d))
        two_by_two_effects = {
            "odds_ratio": {
                "estimate": _round_opt(or_val) if is_finite(or_val) else "inf",
                "ci95_woolf": [_round_opt(or_ci[0]), _round_opt(or_ci[1])],
                "haldane_0_5_applied": haldane,
            },
            "risk_difference_col0": {
                "direction": f"P({col_levels[0]}|{row_levels[0]}) - P({col_levels[0]}|{row_levels[1]})",
                "estimate": _round_opt(rd),
                "ci95": [_round_opt(rd - zc * se_rd), _round_opt(rd + zc * se_rd)],
            },
        }

    # Row-wise proportions with Wilson 95% CIs
    row_proportions: Dict[str, Dict[str, Any]] = {}
    for i, rlab in enumerate(row_levels):
        row_proportions[rlab] = {}
        for j, clab in enumerate(col_levels):
            lo, hi = wilson_ci(counts[i][j], row_totals[i], alpha=alpha)
            row_proportions[rlab][clab] = {
                "count": counts[i][j],
                "row_total": row_totals[i],
                "proportion": _round_opt(counts[i][j] / row_totals[i]),
                "ci95_wilson": [_round_opt(lo), _round_opt(hi)],
            }

    has_observed_zero_cell = r_cnt == 2 and c_cnt == 2 and any(
        counts[i][j] == 0 for i in range(2) for j in range(2)
    )
    decision_trace: List[str] = []
    if r_cnt == 2 and c_cnt == 2 and (not chi2_valid or n < 40):
        primary_key = "fisher_exact"
        decision_trace.append(
            f"2x2 table with sparse expected counts ({low_exp_lt5}/{n_cells} cells < 5) or small n={n} -> "
            "routing to Fisher's exact test."
        )
    else:
        primary_key = "pearson_chi2"
        if not chi2_valid:
            decision_trace.append(
                f"Warning: {low_exp_lt5}/{n_cells} cells have expected count < 5 (min < 1 count: {low_exp_lt1}); "
                "asymptotic chi-square p-value may be inaccurate — consider exact/Monte-Carlo test or category pooling."
            )
        else:
            decision_trace.append("Expected cell counts satisfy chi-square assumptions -> routing to Pearson chi-square test.")
        if has_observed_zero_cell and fisher_res is not None:
            decision_trace.append(
                f"2x2 table contains an observed zero cell despite min_expected >= 5; Fisher's exact test "
                f"(two-sided p={_format_p(fisher_res.get('p_value'))}) is attached alongside Pearson chi-square for exact verification."
            )

    chi2_res = {
        "test": "Pearson chi-square test of independence (Yates-corrected)" if use_yates else "Pearson chi-square test of independence",
        "status": "ok" if chi2_valid else "caution_sparse_expected_counts",
        "chi2": _round_opt(chi2_stat),
        "df": df,
        "p_value": _round_p(p_chi2),
        "yates_correction": use_yates,
    }
    if r_cnt == 2 and c_cnt == 2:
        chi2_res["chi2_uncorrected"] = _round_opt(chi2_pearson)
        chi2_res["p_value_uncorrected"] = _round_p(p_chi2_pearson)
        chi2_res["chi2_yates"] = _round_opt(chi2_yates)
        chi2_res["p_value_yates"] = _round_p(p_chi2_yates)
        if has_observed_zero_cell and fisher_res is not None:
            chi2_res["observed_zero_cell_present"] = True
            chi2_res["fisher_exact_supplement"] = dict(fisher_res)
    tests_map: Dict[str, Any] = {"pearson_chi2": chi2_res}
    if fisher_res is not None:
        tests_map["fisher_exact"] = fisher_res
    auto_key = primary_key
    req_norm = normalize_requested_method(requested_method)
    if req_norm in tests_map:
        primary_key = req_norm
        selection_mode = "explicit_requested"
        if req_norm != auto_key:
            decision_trace.append(
                f"Explicitly requested method '{req_norm}' applied as primary per pre-specified plan."
            )
    else:
        selection_mode = "assumption_routed"

    return {
        "design": "categorical_contingency",
        "status": "ok" if (primary_key == "fisher_exact" or chi2_valid) else "partial_assumption_warning",
        "selection_mode": selection_mode,
        "variables": [row_var, col_var],
        "n_complete": n,
        "n_missing": n_missing,
        "row_levels": row_levels,
        "col_levels": col_levels,
        "observed_counts": counts,
        "expected_counts": [[_round_opt(v, 4) for v in row] for row in expected],
        "row_proportions_wilson_ci": row_proportions,
        "assumptions": {
            "cells_expected_lt_5": low_exp_lt5,
            "cells_expected_lt_1": low_exp_lt1,
            "observed_zero_cell_in_2x2": has_observed_zero_cell,
            "total_cells": n_cells,
            "chi2_assumption_met": chi2_valid,
        },
        "decision_trace": decision_trace,
        "primary_test_key": primary_key,
        "primary_test": tests_map[primary_key],
        "all_tests": tests_map,
        "effect_sizes": {
            "cramers_v": {
                "estimate": _round_opt(cramers_v),
                "bias_corrected_bergsma": _round_opt(cramers_v_corr),
                "ci95_bootstrap": cv_ci,
            },
            "two_by_two": two_by_two_effects,
        },
    }


# ---------------------------------------------------------------------------
# 10. Sensitivity matrix & calibrated scientific interpretation
# ---------------------------------------------------------------------------


def build_sensitivity_matrix(
    primary_result: Dict[str, Any],
    cleaned_rows: Sequence[Dict[str, Any]],
    deduplicated_rows: Sequence[Dict[str, Any]],
    outlier_indices: Sequence[int],
    analysis_spec: Dict[str, Any],
    alpha: float = 0.05,
    seed: int = 42,
) -> Dict[str, Any]:
    """Compare primary result against alternative method, outlier-excluded, and deduplicated runs."""
    design = primary_result.get("design")
    p_main = primary_result.get("primary_test", {}).get("p_value")
    if p_main is None and design == "ols_regression":
        p_main = primary_result.get("model_fit", {}).get("p_value")
    sig_main = bool(p_main is not None and is_finite(p_main) and float(p_main) < alpha)

    scenarios: List[Dict[str, Any]] = [
        {
            "scenario": "primary",
            "method": primary_result.get("primary_test", {}).get("test")
            or primary_result.get("primary_test_key")
            or ("OLS Regression" if design == "ols_regression" else design),
            "n_used": sum(primary_result.get("assumptions", {}).get("group_sizes", {}).values())
            if design in ("two_independent_groups", "k_independent_groups")
            else primary_result.get("n_complete_pairs") or primary_result.get("n_complete"),
            "p_value": p_main,
            "r_squared": primary_result.get("model_fit", {}).get("r_squared") if design == "ols_regression" else None,
            "significant_at_alpha": sig_main,
        }
    ]

    # 1. Alternative parametric <-> non-parametric counterpart on same data
    alt_key = primary_result.get("sensitivity_counterpart_key")
    if alt_key and alt_key in primary_result.get("all_tests", {}):
        alt_test = primary_result["all_tests"][alt_key]
        p_alt = alt_test.get("p_value")
        scenarios.append(
            {
                "scenario": "alternative_method_same_data",
                "method": alt_test.get("test") or alt_key,
                "p_value": p_alt,
                "significant_at_alpha": bool(p_alt is not None and is_finite(p_alt) and float(p_alt) < alpha),
                "agrees_with_primary": (
                    bool(p_alt is not None and is_finite(p_alt) and (float(p_alt) < alpha) == sig_main)
                    if p_alt is not None
                    else None
                ),
            }
        )

    def _rerun(subset_rows: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        outcome = analysis_spec.get("outcome")
        group_col = analysis_spec.get("group")
        req_m = analysis_spec.get("method") or analysis_spec.get("requested_method")
        if design in ("two_independent_groups", "k_independent_groups") and outcome and group_col:
            grp_map: Dict[str, List[Any]] = defaultdict(list)
            for r in subset_rows:
                gv = r.get(group_col)
                if gv is not None and str(gv).strip() != "":
                    grp_map[format_group_key(gv)].append(r.get(outcome))
            g_order = [format_group_key(g) for g in (analysis_spec.get("group_order") or []) if format_group_key(g) in grp_map]
            for k in sorted(grp_map.keys()):
                if k not in g_order:
                    g_order.append(k)
            ordered = {k: grp_map[k] for k in g_order}
            return compare_k_groups(
                ordered,
                outcome_name=outcome,
                unit=analysis_spec.get("unit"),
                alpha=alpha,
                seed=seed,
                n_boot=300,
                requested_method=req_m,
            )
        if design == "bivariate_correlation":
            xv, yv = analysis_spec.get("x"), analysis_spec.get("y")
            if xv and yv:
                return correlation_analysis(xv, [r.get(xv) for r in subset_rows], yv, [r.get(yv) for r in subset_rows], alpha=alpha, seed=seed, n_boot=300, requested_method=req_m)
        if design == "paired_two_conditions":
            c1, c2 = analysis_spec.get("col1"), analysis_spec.get("col2")
            if c1 and c2:
                return compare_paired(c1, [r.get(c1) for r in subset_rows], c2, [r.get(c2) for r in subset_rows], alpha=alpha, seed=seed, n_boot=300, requested_method=req_m)
        if design == "ols_regression":
            out_col = analysis_spec.get("outcome")
            preds = analysis_spec.get("predictors") or []
            if out_col and preds:
                return ols_regression(subset_rows, out_col, preds, alpha=alpha)
        return None

    def _extract_p_and_method(res_obj: Dict[str, Any]) -> Tuple[Optional[float], str, Optional[float]]:
        if res_obj.get("design") == "ols_regression":
            return (
                res_obj.get("model_fit", {}).get("p_value"),
                "OLS Regression",
                res_obj.get("model_fit", {}).get("r_squared"),
            )
        pt = res_obj.get("primary_test") or {}
        return pt.get("p_value"), str(pt.get("test") or res_obj.get("primary_test_key") or "unknown"), None

    # 2. Outlier-excluded sensitivity
    out_set = set(outlier_indices)
    if out_set:
        no_out_rows = [r for r in cleaned_rows if r.get("_raw_row_index") not in out_set]
        res_no_out = _rerun(no_out_rows)
        if res_no_out and res_no_out.get("status") == "ok":
            p_no, m_no, r2_no = _extract_p_and_method(res_no_out)
            scenarios.append(
                {
                    "scenario": "outliers_excluded",
                    "n_outliers_removed": len(out_set),
                    "method": m_no,
                    "p_value": p_no,
                    "r_squared": r2_no,
                    "significant_at_alpha": bool(p_no is not None and is_finite(p_no) and float(p_no) < alpha),
                    "agrees_with_primary": (
                        bool(p_no is not None and is_finite(p_no) and (float(p_no) < alpha) == sig_main)
                        if p_no is not None
                        else None
                    ),
                }
            )

    # 3. Exact-duplicate-excluded sensitivity (if cleaned_rows retained exact duplicates)
    if len(deduplicated_rows) < len(cleaned_rows):
        res_dedup = _rerun(deduplicated_rows)
        if res_dedup and res_dedup.get("status") == "ok":
            p_dd, m_dd, r2_dd = _extract_p_and_method(res_dedup)
            scenarios.append(
                {
                    "scenario": "exact_duplicates_removed",
                    "n_duplicates_removed": len(cleaned_rows) - len(deduplicated_rows),
                    "method": m_dd,
                    "p_value": p_dd,
                    "r_squared": r2_dd,
                    "significant_at_alpha": bool(p_dd is not None and is_finite(p_dd) and float(p_dd) < alpha),
                    "agrees_with_primary": (
                        bool(p_dd is not None and is_finite(p_dd) and (float(p_dd) < alpha) == sig_main)
                        if p_dd is not None
                        else None
                    ),
                }
            )

    disagreements = [s["scenario"] for s in scenarios[1:] if s.get("agrees_with_primary") is False]
    if p_main is None or not is_finite(p_main):
        verdict = "inconclusive_blocked"
    elif not disagreements:
        verdict = "robust"
    elif disagreements == ["outliers_excluded"]:
        verdict = "sensitive_to_outliers"
    elif disagreements == ["alternative_method_same_data"]:
        verdict = "sensitive_to_method"
    elif disagreements == ["exact_duplicates_removed"]:
        verdict = "sensitive_to_duplicates"
    else:
        verdict = "mixed_sensitivity"

    evaluated_scenarios = [s["scenario"] for s in scenarios[1:] if s.get("agrees_with_primary") is not None]
    untriggered_scenarios = [
        nm
        for nm, absent in (
            ("outliers_excluded", not out_set),
            ("exact_duplicates_removed", len(deduplicated_rows) >= len(cleaned_rows)),
        )
        if absent
    ]
    if verdict == "robust":
        if evaluated_scenarios:
            rob_note = (
                f"Evaluated sensitivity checks ({', '.join(evaluated_scenarios)}) agree in significance decision at alpha={alpha}"
                + (f" (not triggered on this dataset: {', '.join(untriggered_scenarios)})." if untriggered_scenarios else ".")
            )
        else:
            rob_note = f"No alternative/outlier/duplicate perturbations were triggered at alpha={alpha}."
    else:
        rob_note = (
            f"Sensitivity divergence detected ({verdict}: {disagreements} among evaluated {evaluated_scenarios}); "
            "treat primary conclusion with caution and inspect subgroup/outlier mechanisms."
        )

    return {
        "alpha": alpha,
        "scenarios": scenarios,
        "evaluated_scenarios": evaluated_scenarios,
        "untriggered_scenarios": untriggered_scenarios,
        "disagreeing_scenarios": disagreements,
        "robustness_verdict": verdict,
        "note": rob_note,
    }


def build_rejected_methods(result: Dict[str, Any]) -> List[Dict[str, str]]:
    """Explicitly document common mistaken tests rejected for this design and why."""
    design = result.get("design", "unknown")
    status = str(result.get("status", ""))
    pk = str(result.get("primary_test_key") or "")
    rejected: List[Dict[str, str]] = []

    if status.startswith("blocked"):
        rejected.append(
            {
                "rejected_method": "Forced parametric or non-parametric p-value computation",
                "reason": f"Preconditions failed ({status}); computing or fabricating p-values on invalid/insufficient data is scientifically invalid.",
            }
        )
        return rejected

    if design == "k_independent_groups":
        n_grp = len(result.get("groups") or [])
        rejected.append(
            {
                "rejected_method": f"Multiple uncorrected pairwise two-sample t-tests across {n_grp} groups",
                "reason": "Applying unadjusted two-sample t-tests to k>=3 groups severely inflates familywise Type I error and ignores multi-group variance structure.",
            }
        )
        if pk == "kruskal_wallis":
            rejected.append(
                {
                    "rejected_method": "Classic one-way ANOVA / Welch's ANOVA (as primary)",
                    "reason": "Group distributions failed practical normality or contained zero-variance groups; rank-based Kruskal-Wallis with Dunn Holm/BH-FDR post-hoc is required.",
                }
            )
        elif pk == "welch_anova":
            rejected.append(
                {
                    "rejected_method": "Classic equal-variance one-way ANOVA + Tukey HSD",
                    "reason": "Brown-Forsythe Levene test detected heteroscedasticity (p < alpha); equal-variance ANOVA yields distorted Type I error under unequal variances/sizes, so Welch ANOVA + Games-Howell is used.",
                }
            )
        else:
            rejected.append(
                {
                    "rejected_method": "Uncorrected Fisher's LSD pairwise comparisons",
                    "reason": "Multiplicity must be controlled via Tukey-Kramer HSD rather than uncorrected pairwise t-tests.",
                }
            )
    elif design == "two_independent_groups":
        rejected.append(
            {
                "rejected_method": "Paired t-test / Wilcoxon signed-rank test",
                "reason": "Observations come from independent groups without subject-level pairing.",
            }
        )
        if pk == "mann_whitney_u":
            rejected.append(
                {
                    "rejected_method": "Student's pooled t-test / Welch's t-test (as primary)",
                    "reason": "Group normality assumption was violated or zero-variance group detected; Mann-Whitney U with Cliff's delta and Hodges-Lehmann shift is more appropriate.",
                }
            )
        else:
            rejected.append(
                {
                    "rejected_method": "Student's equal-variance pooled t-test (as unconditional default)",
                    "reason": "Welch's t-test preserves Type I error without relying on fragile equal-variance assumptions (Student's t is still reported alongside for transparency).",
                }
            )
    elif design == "paired_two_conditions":
        rejected.append(
            {
                "rejected_method": "Independent two-sample t-test / Mann-Whitney U",
                "reason": "Treating paired repeated measurements as independent discards within-subject covariance and produces biased standard errors.",
            }
        )
        if pk == "wilcoxon_signed_rank":
            rejected.append(
                {
                    "rejected_method": "Paired t-test (as primary)",
                    "reason": "Paired differences d_i = x1 - x2 violated practical normality or exhibited zero variance; exact/tie-corrected Wilcoxon signed-rank is required.",
                }
            )
        else:
            rejected.append(
                {
                    "rejected_method": "Marginal-only normality check ignoring paired differences",
                    "reason": "Paired parametric validity depends on normality of within-pair differences d_i, not merely marginal distributions.",
                }
            )
    elif design == "bivariate_correlation":
        if pk == "spearman":
            rejected.append(
                {
                    "rejected_method": "Pearson linear r (as primary)",
                    "reason": "Skewness, non-normality, or outliers make Pearson r sensitive to extreme leverage; rank-based Spearman rho (with Kendall tau-b) is preferred.",
                }
            )
        rejected.append(
            {
                "rejected_method": "Arbitrary median-split dichotomization into bar/t-test groups",
                "reason": "Dichotomizing continuous predictors discards information, distorts effect size, and inflates false positives; observational correlation also cannot support causal claims.",
            }
        )
    elif design == "ols_regression":
        bp = (result.get("diagnostics") or {}).get("heteroscedasticity_breusch_pagan") or {}
        if bp.get("heteroscedasticity_detected"):
            rejected.append(
                {
                    "rejected_method": "Classical homoscedastic OLS standard errors alone",
                    "reason": "Breusch-Pagan test detected heteroscedasticity (p < alpha), rendering classical OLS SE/CIs unreliable; HC3 heteroscedasticity-consistent SEs are enforced.",
                }
            )
        else:
            rejected.append(
                {
                    "rejected_method": "Unchecked OLS without heteroscedasticity (Breusch-Pagan), collinearity (VIF), or Cook's D diagnostics",
                    "reason": "Reporting raw regression coefficients without residual, VIF, and influence diagnostics risks misleading inference.",
                }
            )
        rejected.append(
            {
                "rejected_method": "Separate bivariate screenings ignoring confounding and multicollinearity",
                "reason": "Joint multivariable OLS with VIF auditing is required to isolate adjusted partial effects.",
            }
        )
    elif design == "categorical_contingency":
        pt = result.get("primary_test") or {}
        if pk == "fisher_exact" or pt.get("observed_zero_cell_present"):
            rejected.append(
                {
                    "rejected_method": "Uncorrected asymptotic Pearson chi-square test alone",
                    "reason": "Sparse expected cell counts (E_min < 5 or n < 40) or an observed zero cell degrades the asymptotic chi-square approximation; exact Fisher p-value is required.",
                }
            )
        rejected.append(
            {
                "rejected_method": "Parametric continuous t-test / ANOVA on nominal contingency counts",
                "reason": "Nominal categorical frequencies require contingency/exact tests with Cramér's V and Wilson proportion CIs.",
            }
        )
    return rejected


def interpret_analysis(
    result: Dict[str, Any],
    sensitivity: Optional[Dict[str, Any]] = None,
    human_confirmations: Optional[Sequence[Dict[str, Any]]] = None,
    analysis_mode: str = "exploratory",
) -> Dict[str, Any]:
    """Translate statistical outputs into calibrated, non-overstated scientific interpretation."""
    design = result.get("design", "unknown")
    alpha = result.get("alpha", 0.05)
    status = result.get("status", "unknown")
    rejected_methods = build_rejected_methods(result)
    if status.startswith("blocked"):
        return {
            "headline": f"Analysis blocked ({status}): {result.get('error', 'insufficient/invalid data')}.",
            "statistical_vs_practical": "No inferential conclusion can be claimed from the current data.",
            "ci_interpretation_guard": "No valid CI computed.",
            "robustness_statement": "Not applicable (primary analysis blocked).",
            "rejected_methods": rejected_methods,
            "limitations_and_scope": [
                "Inferential analysis halted honestly because required statistical preconditions were not met."
            ],
            "human_confirmation_required": list(human_confirmations or []),
        }

    primary = result.get("primary_test") or result.get("model_fit") or {}
    p_val = primary.get("p_value")
    test_name = primary.get("test") or result.get("primary_test_key") or ("OLS omnibus F-test" if design == "ols_regression" else None)
    sig = bool(p_val is not None and is_finite(p_val) and float(p_val) < alpha)
    unit = result.get("unit") or ""

    if design == "two_independent_groups":
        g1, g2 = result["groups"]
        es = result["effect_sizes"]
        md = es["mean_difference"]["estimate"]
        md_ci = es["mean_difference"]["ci95"]
        g_key = "hedges_g_pooled" if result.get("primary_test_key") == "student_t" else "hedges_g_welch"
        g_obj = es.get(g_key) or es["hedges_g_welch"]
        hg = g_obj["estimate"]
        hg_mag = g_obj.get("magnitude") or es["hedges_g_welch"]["magnitude"]
        hg_ci = g_obj.get("ci95_noncentral_t") or g_obj.get("ci95_bootstrap")
        cd = es["cliffs_delta"]["estimate"]
        hl = es["hodges_lehmann_shift"]["estimate"]
        hl_ci = es["hodges_lehmann_shift"]["ci95_bootstrap"]
        if result["primary_test_key"] == "mann_whitney_u":
            est_phrase = (
                f"Hodges-Lehmann location shift ({g1} - {g2}) = {hl} {unit} "
                f"(95% bootstrap CI {hl_ci}), Cliff's delta = {cd} ({es['cliffs_delta']['magnitude']})"
            )
        else:
            est_phrase = (
                f"mean difference ({g1} - {g2}) = {md} {unit} (95% CI {md_ci}), "
                f"Hedges' g = {hg} ({hg_mag}, 95% CI {hg_ci})"
            )
        headline = (
            f"Using {test_name}, there is {'statistically discernible evidence of a difference' if sig else 'insufficient statistical evidence to reject equal distributions'} "
            f"in {result['outcome']} between {g1} and {g2} (p = {_format_p(p_val)}, alpha = {alpha}; {est_phrase})."
        )
    elif design == "k_independent_groups":
        es = result["effect_sizes"]
        if result["primary_test_key"] == "kruskal_wallis":
            es_str = f"epsilon^2 = {es['epsilon_squared_kruskal']['estimate']} (95% CI {es['epsilon_squared_kruskal']['ci95_bootstrap']}, {es['epsilon_squared_kruskal']['magnitude']})"
        else:
            es_str = f"omega^2 = {es['omega_squared']['estimate']} (95% CI {es['omega_squared']['ci95_bootstrap']}, {es['omega_squared']['magnitude']})"
        sig_pairs = [p["pair"] for p in result.get("post_hoc", {}).get("pairs", []) if p.get("significant")]
        headline = (
            f"Using {test_name}, omnibus comparison of {result['outcome']} across {len(result['groups'])} groups "
            f"{'detected a statistically significant overall difference' if sig else 'did not detect a statistically significant overall difference'} "
            f"(p = {_format_p(p_val)}, {es_str}). "
            f"Post-hoc ({result['post_hoc']['method']}): {len(sig_pairs)}/{result['post_hoc']['n_comparisons']} pairs significant"
            + (f" ({', '.join(sig_pairs[:6])}{'...' if len(sig_pairs) > 6 else ''})." if sig_pairs else ".")
        )
    elif design == "paired_two_conditions":
        c1, c2 = result["conditions"]
        es = result["effect_sizes"]
        if result.get("primary_test_key") == "wilcoxon_signed_rank":
            hlp = es["hodges_lehmann_pseudomedian"]
            pair_phrase = (
                f"Hodges-Lehmann pseudomedian = {hlp['estimate']} {unit} (95% bootstrap CI {hlp['ci95_bootstrap']}), "
                f"matched rank-biserial r = {es['matched_rank_biserial_r']}; "
                f"for reference, mean diff = {es['mean_paired_difference']['estimate']} {unit} (95% CI {es['mean_paired_difference']['ci95']})"
            )
        else:
            pair_phrase = (
                f"mean diff = {es['mean_paired_difference']['estimate']} {unit} (95% CI {es['mean_paired_difference']['ci95']}), "
                f"Cohen's dz = {es['cohens_dz']['estimate']} (95% CI {es['cohens_dz']['ci95_bootstrap']})"
            )
        headline = (
            f"Using {test_name} on n={result['n_complete_pairs']} complete pairs ({result['n_incomplete_pairs_dropped']} incomplete dropped), "
            f"paired comparison ({c1} - {c2}) {'showed statistically discernible change' if sig else 'did not show statistically discernible change'} "
            f"(p = {_format_p(p_val)}; {pair_phrase})."
        )
    elif design == "bivariate_correlation":
        v1, v2 = result["variables"]
        if "r" in primary:
            est = primary.get("r")
        elif "rho" in primary:
            est = primary.get("rho")
        elif "tau_b" in primary:
            est = primary.get("tau_b")
        else:
            est = primary.get("statistic")
        ci = primary.get("ci95_fisher_z") or primary.get("ci95_bootstrap")
        ci_phrase = f"95% CI {ci}" if ci else "95% CI not computed for Kendall tau-b"
        mag_phrase = primary.get("magnitude") or (_effect_label_r(abs(float(est))) if (est is not None and is_finite(est)) else "uncomputable")
        headline = (
            f"Using {test_name} on n={result['n_complete_pairs']} complete pairs, association between {v1} and {v2} is "
            f"{est} ({ci_phrase}, {mag_phrase}, p = {_format_p(p_val)}). "
            "Correlation indicates association, not causation."
        )
    elif design == "ols_regression":
        mf = result["model_fit"]
        bp_info = result["diagnostics"]["heteroscedasticity_breusch_pagan"]
        headline = (
            f"Multiple/Simple OLS predicting {result['outcome']} from {len(result['predictors'])} predictor(s) (n={result['n_complete']}) "
            f"explained R^2 = {mf['r_squared']} (adjusted R^2 = {mf['adjusted_r_squared']}, classical omnibus F({mf['df_model']}, {mf['df_resid']}) = {mf['f_statistic']}, "
            f"p = {_format_p(mf['p_value'])}). Coefficient SE/p inference check: {bp_info['action']}"
        )
    elif design == "categorical_contingency":
        v1, v2 = result["variables"]
        cv = result["effect_sizes"]["cramers_v"]
        headline = (
            f"Using {test_name} on n={result['n_complete']} complete observations, association between {v1} and {v2} "
            f"yielded p = {_format_p(p_val)} with Cramer's V = {cv['estimate']} (bias-corrected {cv['bias_corrected_bergsma']}, 95% CI {cv['ci95_bootstrap']})."
        )
    else:
        headline = f"Completed {design} analysis (p = {_format_p(p_val)})."

    stat_vs_prac = (
        "Statistical significance (p < alpha) reflects incompatibility with the null hypothesis under stated assumptions, "
        "NOT proof of causal efficacy or domain importance; judge practical relevance using the reported effect size and 95% CI bounds in original units."
        if sig
        else (
            "A non-significant p-value (p >= alpha) does NOT prove 'no effect' or equivalence; "
            "inspect the width and endpoints of the 95% CI to see whether scientifically meaningful differences remain compatible with the data."
        )
    )

    limitations = [
        "Observational/secondary tabular data establish statistical association or group differences, not causal mechanisms, unless randomized experimental design is documented.",
        "Confidence intervals quantify estimation uncertainty of population parameters, not the dispersion of individual measurements.",
        "Missing-data mechanism (MCAR/MAR/MNAR) cannot be identified from observed data alone; available-case n is reported transparently without zero-imputation.",
        (
            "Analysis mode is confirmatory (pre-specified plan/question): primary method was fixed by design or pre-test diagnostic rules, never chosen post-hoc for a smaller p-value."
            if analysis_mode == "confirmatory"
            else "Analysis mode is exploratory screening: interpret p-values alongside familywise Holm / BH-FDR adjustments and avoid post-hoc method shopping."
        ),
    ]
    if result.get("primary_test_key") in ("mann_whitney_u", "kruskal_wallis"):
        limitations.append(
            "Two-sided Mann-Whitney U and Kruskal-Wallis H detect distribution or rank-sum differences; significance does not automatically prove first-order stochastic dominance, and reflects a pure location/median shift only when group distributions share similar shape and spread."
        )
    elif result.get("primary_test_key") == "wilcoxon_signed_rank":
        limitations.append(
            "Wilcoxon signed-rank targets the symmetry center (Hodges-Lehmann pseudomedian) of paired differences rather than the raw population median when paired differences are asymmetric."
        )
    if "unspecified" in str(unit).lower():
        limitations.append("Measurement unit is unspecified in provided files and must be confirmed against laboratory/source documentation.")

    return {
        "analysis_mode": analysis_mode,
        "headline": headline,
        "statistical_vs_practical": stat_vs_prac,
        "ci_interpretation_guard": (
            "The 95% confidence interval reflects precision of the estimated parameter under repeated sampling, "
            "NOT the interval containing 95% of individual observations."
        ),
        "robustness_statement": (sensitivity or {}).get("note", "Sensitivity analysis not run."),
        "robustness_verdict": (sensitivity or {}).get("robustness_verdict", "not_evaluated"),
        "rejected_methods": rejected_methods,
        "limitations_and_scope": limitations,
        "human_confirmation_required": list(human_confirmations or []),
    }
