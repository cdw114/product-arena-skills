#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stage3_stats.py — Stage 3: Assumption-gated scientific statistical engine and
canonical metrics_ledger.json emitter.

Supports:
  - Descriptive statistics (overall & by group) with 95% CI, skewness, kurtosis
  - Normality (Shapiro-Wilk via scipy or Jarque-Bera + skew/kurtosis fallback)
  - Homogeneity of variance (Brown-Forsythe median-centered Levene test)
  - 2-group comparison: Student t, Welch t, Mann-Whitney U + Cohen's d / Hedges' g / rank-biserial r
  - >=3-group comparison: One-way ANOVA, Welch ANOVA, Kruskal-Wallis H + eta^2 / omega^2 / epsilon^2
  - Pairwise post-hoc comparisons with Holm-Bonferroni AND Benjamini-Hochberg FDR
  - Correlation analysis: Pearson r (with 95% CI) + Spearman rho + multi-test adjustment
  - Multiple OLS linear regression: betas, SE, t, p, 95% CI, R^2, adj-R^2, F, RMSE, MAE, VIF, Cook's D
  - Categorical contingency test: Chi-square + Cramer's V + exact 2x2 Fisher's exact test
  - Raw-vs-Cleaned sensitivity check to verify whether cleaning altered scientific conclusions

Zero external dependencies required (high-precision stdlib math); automatically
uses scipy.stats for Shapiro-Wilk/exact distributions when available.
"""
from __future__ import annotations

import argparse
import itertools
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    DEFAULT_MISSING_TOKENS,
    is_missing_value,
    load_tabular_file,
    normalize_col_name,
    parse_task_md_hints,
    read_json,
    try_parse_float,
    utc_now_iso,
    write_json,
)
from stage1_profile import percentile_linear

try:
    from scipy import stats as _scipy_stats  # type: ignore
    _HAS_SCIPY = True
except Exception:
    _scipy_stats = None
    _HAS_SCIPY = False


# ======================================================================
# High-precision pure-Python special functions & probability distributions
# ======================================================================

def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for regularized incomplete beta (Lentz's method)."""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def gammaincc(a: float, x: float) -> float:
    """Upper regularized incomplete gamma Q(a, x) = 1 - P(a, x)."""
    if x <= 0.0:
        return 1.0
    if a <= 0.0:
        return 0.0
    eps = 3.0e-12
    fpmin = 1.0e-300
    gln = math.lgamma(a)
    if x < a + 1.0:
        # Series representation for P(a, x)
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(300):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * eps:
                break
        p = total * math.exp(-x + a * math.log(x) - gln)
        return max(0.0, min(1.0, 1.0 - p))
    else:
        # Continued fraction for Q(a, x)
        b = x + 1.0 - a
        c = 1.0 / fpmin
        d = 1.0 / b
        h = d
        for i in range(1, 300):
            an = -i * (i - a)
            b += 2.0
            d = an * d + b
            if abs(d) < fpmin:
                d = fpmin
            c = b + an / c
            if abs(c) < fpmin:
                c = fpmin
            d = 1.0 / d
            delta = d * c
            h *= delta
            if abs(delta - 1.0) < eps:
                break
        q = math.exp(-x + a * math.log(x) - gln) * h
        return max(0.0, min(1.0, q))


def norm_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def norm_sf_two_tailed(z: float) -> float:
    return max(0.0, min(1.0, math.erfc(abs(z) / math.sqrt(2.0))))


def t_sf_two_tailed(t_stat: float, df: float) -> float:
    if df <= 0.0 or math.isnan(t_stat):
        return 1.0
    if math.isinf(t_stat):
        return 0.0
    if _HAS_SCIPY:
        return float(2.0 * _scipy_stats.t.sf(abs(t_stat), df))
    x = df / (df + t_stat * t_stat)
    return max(0.0, min(1.0, betainc(df / 2.0, 0.5, x)))


def t_crit_two_tailed(df: float, alpha: float = 0.05) -> float:
    if df <= 0.0:
        return float("nan")
    if _HAS_SCIPY:
        return float(_scipy_stats.t.ppf(1.0 - alpha / 2.0, df))
    lo, hi = 0.0, 1000.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if t_sf_two_tailed(mid, df) > alpha:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def f_sf(f_stat: float, df1: float, df2: float) -> float:
    if f_stat <= 0.0 or df1 <= 0.0 or df2 <= 0.0 or math.isnan(f_stat):
        return 1.0
    if math.isinf(f_stat):
        return 0.0
    if _HAS_SCIPY:
        return float(_scipy_stats.f.sf(f_stat, df1, df2))
    x = df2 / (df2 + df1 * f_stat)
    return max(0.0, min(1.0, betainc(df2 / 2.0, df1 / 2.0, x)))


def chi2_sf(chi2_stat: float, df: float) -> float:
    if chi2_stat <= 0.0 or df <= 0.0 or math.isnan(chi2_stat):
        return 1.0
    if _HAS_SCIPY:
        return float(_scipy_stats.chi2.sf(chi2_stat, df))
    return gammaincc(df / 2.0, chi2_stat / 2.0)


def average_ranks(vals: Sequence[float]) -> Tuple[List[float], List[int]]:
    """Compute 1-based average ranks and tie group sizes."""
    n = len(vals)
    indexed = sorted(enumerate(vals), key=lambda kv: kv[1])
    ranks = [0.0] * n
    tie_sizes: List[int] = []
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        count = j - i + 1
        if count > 1:
            tie_sizes.append(count)
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks, tie_sizes


# ======================================================================
# Descriptive, Normality, Homogeneity, and Core Statistical Tests
# ======================================================================

def descriptive_stats(vals: Sequence[float]) -> Dict[str, Any]:
    n = len(vals)
    if n == 0:
        return {"n": 0}
    sv = sorted(vals)
    mean = sum(sv) / n
    if n > 1:
        m2 = sum((x - mean) ** 2 for x in sv)
        var = m2 / (n - 1)
        sd = math.sqrt(var)
        sem = sd / math.sqrt(n)
        tc = t_crit_two_tailed(n - 1, 0.05)
        ci_low = mean - tc * sem
        ci_high = mean + tc * sem
    else:
        var = 0.0
        sd = 0.0
        sem = 0.0
        ci_low = mean
        ci_high = mean

    q25 = percentile_linear(sv, 0.25)
    med = percentile_linear(sv, 0.50)
    q75 = percentile_linear(sv, 0.75)
    iqr = (q75 - q25) if (q25 is not None and q75 is not None) else 0.0

    # Sample skewness & excess kurtosis
    skew = None
    kurt = None
    if n >= 3 and sd > 0.0:
        pop_sd = math.sqrt(sum((x - mean) ** 2 for x in sv) / n)
        if pop_sd > 0.0:
            skew = sum(((x - mean) / pop_sd) ** 3 for x in sv) / n
            kurt = sum(((x - mean) / pop_sd) ** 4 for x in sv) / n - 3.0

    return {
        "n": n,
        "mean": round(mean, 6),
        "sd": round(sd, 6),
        "sem": round(sem, 6),
        "ci95_low": round(ci_low, 6),
        "ci95_high": round(ci_high, 6),
        "median": round(med, 6) if med is not None else None,
        "q25": round(q25, 6) if q25 is not None else None,
        "q75": round(q75, 6) if q75 is not None else None,
        "iqr": round(iqr, 6),
        "min": round(sv[0], 6),
        "max": round(sv[-1], 6),
        "skewness": round(skew, 6) if skew is not None else None,
        "excess_kurtosis": round(kurt, 6) if kurt is not None else None,
        "zero_variance": (sd == 0.0),
    }


def check_normality(vals: Sequence[float], alpha: float = 0.05) -> Dict[str, Any]:
    n = len(vals)
    if n < 3:
        return {
            "method": "insufficient_n",
            "n": n,
            "passed": False,
            "p_value": None,
            "note": "n < 3; normality cannot be reliably assessed.",
        }
    mean = sum(vals) / n
    var_pop = sum((x - mean) ** 2 for x in vals) / n
    if var_pop == 0.0:
        return {
            "method": "zero_variance",
            "n": n,
            "passed": False,
            "p_value": None,
            "note": "Constant values (zero variance); parametric normality fails.",
        }
    sd_pop = math.sqrt(var_pop)
    skew = sum(((x - mean) / sd_pop) ** 3 for x in vals) / n
    ex_kurt = sum(((x - mean) / sd_pop) ** 4 for x in vals) / n - 3.0

    if _HAS_SCIPY and n <= 5000:
        stat, p = _scipy_stats.shapiro(vals)
        return {
            "method": "shapiro_wilk",
            "n": n,
            "statistic": round(float(stat), 6),
            "p_value": float(p),
            "skewness": round(skew, 4),
            "excess_kurtosis": round(ex_kurt, 4),
            "passed": bool(p >= alpha),
        }

    # Pure-stdlib Jarque-Bera + shape guard for small n
    jb = (n / 6.0) * (skew * skew + 0.25 * ex_kurt * ex_kurt)
    p_jb = chi2_sf(jb, 2.0)
    shape_ok = (abs(skew) <= 2.0 and abs(ex_kurt) <= 4.0)
    passed = (p_jb >= alpha) and shape_ok
    note = "Small-n Jarque-Bera approximation combined with |skew|<=2 & |ex_kurt|<=4 gate." if n < 20 else "Jarque-Bera chi-square(2) test."
    return {
        "method": "jarque_bera",
        "n": n,
        "statistic": round(jb, 6),
        "p_value": p_jb,
        "skewness": round(skew, 4),
        "excess_kurtosis": round(ex_kurt, 4),
        "passed": passed,
        "note": note,
    }


def brown_forsythe_test(groups: Sequence[Sequence[float]], alpha: float = 0.05) -> Dict[str, Any]:
    """Median-centered Levene (Brown-Forsythe) test for equality of variances."""
    valid = [list(g) for g in groups if len(g) >= 2]
    k = len(valid)
    n_total = sum(len(g) for g in valid)
    if k < 2 or n_total <= k:
        return {"method": "brown_forsythe", "status": "insufficient_data", "passed": False, "p_value": None}

    if _HAS_SCIPY:
        stat, p = _scipy_stats.levene(*valid, center="median")
        if math.isnan(float(stat)):
            return {"method": "brown_forsythe", "status": "zero_dispersion", "passed": True, "statistic": 0.0, "p_value": 1.0}
        return {
            "method": "brown_forsythe",
            "status": "ok",
            "statistic": round(float(stat), 6),
            "df1": k - 1,
            "df2": n_total - k,
            "p_value": float(p),
            "passed": bool(p >= alpha),
        }

    z_groups = []
    for g in valid:
        med = percentile_linear(sorted(g), 0.50)
        z_groups.append([abs(x - med) for x in g])
    z_all = [z for zg in z_groups for z in zg]
    z_grand = sum(z_all) / n_total
    ss_between = sum(len(zg) * ((sum(zg) / len(zg)) - z_grand) ** 2 for zg in z_groups)
    ss_within = sum(sum((z - (sum(zg) / len(zg))) ** 2 for z in zg) for zg in z_groups)
    if ss_within == 0.0:
        return {
            "method": "brown_forsythe",
            "status": "zero_within_dispersion",
            "statistic": 0.0 if ss_between == 0.0 else float("inf"),
            "p_value": 1.0 if ss_between == 0.0 else 0.0,
            "passed": (ss_between == 0.0),
        }
    f_val = (ss_between / (k - 1)) / (ss_within / (n_total - k))
    p_val = f_sf(f_val, k - 1, n_total - k)
    return {
        "method": "brown_forsythe",
        "status": "ok",
        "statistic": round(f_val, 6),
        "df1": k - 1,
        "df2": n_total - k,
        "p_value": p_val,
        "passed": bool(p_val >= alpha),
    }


def two_sample_tests(g1: Sequence[float], g2: Sequence[float], alpha: float = 0.05) -> Dict[str, Any]:
    n1, n2 = len(g1), len(g2)
    if n1 < 2 or n2 < 2:
        return {"status": "insufficient_sample_size", "n1": n1, "n2": n2}

    m1, m2 = sum(g1) / n1, sum(g2) / n2
    v1 = sum((x - m1) ** 2 for x in g1) / (n1 - 1)
    v2 = sum((x - m2) ** 2 for x in g2) / (n2 - 1)
    diff = m1 - m2

    # Student's t-test (equal variances)
    df_s = n1 + n2 - 2
    sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / df_s if df_s > 0 else 0.0
    se_s = math.sqrt(sp2 * (1.0 / n1 + 1.0 / n2)) if sp2 > 0 else 0.0
    if se_s > 0.0:
        t_s = diff / se_s
        p_s = t_sf_two_tailed(t_s, df_s)
        tc_s = t_crit_two_tailed(df_s, alpha)
        ci_s = [round(diff - tc_s * se_s, 6), round(diff + tc_s * se_s, 6)]
        cohens_d = diff / math.sqrt(sp2)
        j_corr = 1.0 - 3.0 / (4.0 * df_s - 1.0) if (4 * df_s - 1) > 0 else 1.0
        hedges_g = cohens_d * j_corr
    else:
        t_s = 0.0 if diff == 0.0 else (float("inf") if diff > 0 else float("-inf"))
        p_s = 1.0 if diff == 0.0 else 0.0
        ci_s = [round(diff, 6), round(diff, 6)]
        cohens_d = 0.0
        hedges_g = 0.0

    # Welch's t-test (unequal variances)
    se_w2 = v1 / n1 + v2 / n2
    se_w = math.sqrt(se_w2) if se_w2 > 0 else 0.0
    if se_w > 0.0:
        t_w = diff / se_w
        denom_df = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
        df_w = (se_w2 ** 2) / denom_df if denom_df > 0 else float(df_s)
        p_w = t_sf_two_tailed(t_w, df_w)
        tc_w = t_crit_two_tailed(df_w, alpha)
        ci_w = [round(diff - tc_w * se_w, 6), round(diff + tc_w * se_w, 6)]
    else:
        t_w = t_s
        df_w = float(df_s)
        p_w = p_s
        ci_w = ci_s

    # Mann-Whitney U test (tie-corrected normal approximation or scipy)
    combined = list(g1) + list(g2)
    ranks, ties = average_ranks(combined)
    r1 = sum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    # Rank-biserial correlation: r_rb = 1 - 2*U2/(n1*n2) = (2*u1)/(n1*n2) - 1
    rank_biserial = (2.0 * u1) / (n1 * n2) - 1.0
    if _HAS_SCIPY:
        mw_res = _scipy_stats.mannwhitneyu(g1, g2, alternative="two-sided")
        p_mw = float(mw_res.pvalue)
        u_stat = float(mw_res.statistic)
    else:
        n_tot = n1 + n2
        tie_term = sum(t ** 3 - t for t in ties)
        var_u = (n1 * n2 / 12.0) * ((n_tot + 1.0) - tie_term / (n_tot * (n_tot - 1.0))) if n_tot > 1 else 0.0
        mean_u = n1 * n2 / 2.0
        if var_u <= 0.0:
            p_mw = 1.0
        else:
            # Continuity correction
            z_mw = (abs(u1 - mean_u) - 0.5) / math.sqrt(var_u)
            p_mw = norm_sf_two_tailed(max(0.0, z_mw))
        u_stat = u1

    # Hedges' g 95% CI (Hedges & Olkin asymptotic SE)
    se_g = math.sqrt((n1 + n2) / (n1 * n2) + (hedges_g * hedges_g) / (2.0 * (n1 + n2))) if (n1 > 0 and n2 > 0) else 0.0
    hedges_g_ci95 = [round(hedges_g - 1.959964 * se_g, 6), round(hedges_g + 1.959964 * se_g, 6)]

    return {
        "status": "ok",
        "mean_diff": round(diff, 6),
        "student_t": {
            "statistic": round(t_s, 6) if math.isfinite(t_s) else None,
            "df": df_s,
            "p_value": p_s,
            "ci95_diff": ci_s,
        },
        "welch_t": {
            "statistic": round(t_w, 6) if math.isfinite(t_w) else None,
            "df": round(df_w, 4),
            "p_value": p_w,
            "ci95_diff": ci_w,
        },
        "mann_whitney_u": {
            "statistic_u1": round(u_stat, 4),
            "p_value": p_mw,
            "rank_biserial_r": round(rank_biserial, 6),
        },
        "effect_sizes": {
            "cohens_d": round(cohens_d, 6),
            "hedges_g": round(hedges_g, 6),
            "hedges_g_ci95": hedges_g_ci95,
            "rank_biserial_r": round(rank_biserial, 6),
        },
    }


def multi_group_tests(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    valid = [list(g) for g in groups if len(g) >= 2]
    k = len(valid)
    n_tot = sum(len(g) for g in valid)
    if k < 2 or n_tot <= k:
        return {"status": "insufficient_sample_size"}

    all_vals = [x for g in valid for x in g]
    grand_mean = sum(all_vals) / n_tot
    means = [sum(g) / len(g) for g in valid]
    ns = [len(g) for g in valid]
    vars_g = [sum((x - m) ** 2 for x in g) / (n - 1) for g, m, n in zip(valid, means, ns)]

    # 1. Classic One-Way ANOVA
    ss_between = sum(n * (m - grand_mean) ** 2 for n, m in zip(ns, means))
    ss_within = sum((n - 1) * v for n, v in zip(ns, vars_g))
    ss_total = ss_between + ss_within
    df1 = k - 1
    df2 = n_tot - k
    ms_between = ss_between / df1
    ms_within = ss_within / df2 if df2 > 0 else 0.0
    if ms_within > 0.0:
        f_anova = ms_between / ms_within
        p_anova = f_sf(f_anova, df1, df2)
    else:
        f_anova = 0.0 if ss_between == 0.0 else float("inf")
        p_anova = 1.0 if ss_between == 0.0 else 0.0

    eta_sq = ss_between / ss_total if ss_total > 0 else 0.0
    omega_sq = max(0.0, (ss_between - df1 * ms_within) / (ss_total + ms_within)) if (ss_total + ms_within) > 0 else 0.0

    # 2. Welch's Heteroscedastic ANOVA
    if all(v > 0.0 for v in vars_g):
        ws = [n / v for n, v in zip(ns, vars_g)]
        w_sum = sum(ws)
        x_bar_w = sum(w * m for w, m in zip(ws, means)) / w_sum
        num = sum(w * (m - x_bar_w) ** 2 for w, m in zip(ws, means)) / (k - 1)
        lam = sum(((1.0 - w / w_sum) ** 2) / (n - 1) for w, n in zip(ws, ns))
        denom = 1.0 + (2.0 * (k - 2) / (k * k - 1.0)) * lam
        f_welch = num / denom
        df2_welch = (k * k - 1.0) / (3.0 * lam) if lam > 0 else float(df2)
        p_welch = f_sf(f_welch, k - 1, df2_welch)
        welch_out = {
            "status": "ok",
            "statistic": round(f_welch, 6),
            "df1": k - 1,
            "df2": round(df2_welch, 4),
            "p_value": p_welch,
        }
    else:
        welch_out = {
            "status": "zero_variance_group",
            "statistic": None,
            "df1": k - 1,
            "df2": None,
            "p_value": None,
            "note": "At least one group has zero variance; Welch ANOVA weights n_i/s_i^2 undefined.",
        }

    # 3. Kruskal-Wallis H test (tie-corrected)
    ranks, ties = average_ranks(all_vals)
    pos = 0
    r_sums = []
    for n in ns:
        r_sums.append(sum(ranks[pos:pos + n]))
        pos += n
    h_raw = (12.0 / (n_tot * (n_tot + 1.0))) * sum((rs * rs) / n for rs, n in zip(r_sums, ns)) - 3.0 * (n_tot + 1.0)
    tie_denom = 1.0 - (sum(t ** 3 - t for t in ties) / (n_tot ** 3 - n_tot)) if n_tot > 1 else 1.0
    if tie_denom <= 0.0:
        h_stat = 0.0
        p_kw = 1.0
    else:
        h_stat = h_raw / tie_denom
        p_kw = chi2_sf(h_stat, k - 1)
    epsilon_sq = max(0.0, (h_stat - k + 1.0) / (n_tot - k)) if n_tot > k else 0.0

    return {
        "status": "ok",
        "one_way_anova": {
            "statistic": round(f_anova, 6) if math.isfinite(f_anova) else None,
            "df1": df1,
            "df2": df2,
            "p_value": p_anova,
            "eta_squared": round(eta_sq, 6),
            "omega_squared": round(omega_sq, 6),
        },
        "welch_anova": welch_out,
        "kruskal_wallis": {
            "statistic_h": round(h_stat, 6),
            "df": k - 1,
            "p_value": p_kw,
            "epsilon_squared": round(epsilon_sq, 6),
        },
    }


def adjust_pvalues(pvals: Sequence[float]) -> Tuple[List[float], List[float]]:
    """Return (holm_bonferroni_adjusted, benjamini_hochberg_fdr_adjusted)."""
    m = len(pvals)
    if m == 0:
        return [], []

    # Holm-Bonferroni
    indexed = sorted(enumerate(pvals), key=lambda kv: kv[1])
    holm = [1.0] * m
    running_max = 0.0
    for rank_idx, (orig_i, p) in enumerate(indexed):
        adj = min(1.0, p * (m - rank_idx))
        running_max = max(running_max, adj)
        holm[orig_i] = running_max

    # Benjamini-Hochberg FDR
    bh = [1.0] * m
    running_min = 1.0
    for rev_idx in range(m - 1, -1, -1):
        orig_i, p = indexed[rev_idx]
        adj = min(1.0, p * m / (rev_idx + 1))
        running_min = min(running_min, adj)
        bh[orig_i] = running_min

    return holm, bh


def analyze_group_comparison(
    rows: Sequence[Dict[str, Any]],
    group_col: str,
    value_col: str,
    alpha: float = 0.05,
) -> Dict[str, Any]:
    grouped: Dict[str, List[float]] = defaultdict(list)
    missing_rows = 0
    for r in rows:
        g = r.get(group_col)
        v = r.get(value_col)
        if is_missing_value(g) or is_missing_value(v):
            missing_rows += 1
            continue
        fv, ok = try_parse_float(v)
        if ok and fv is not None:
            grouped[str(g).strip()].append(fv)
        else:
            missing_rows += 1

    group_names = sorted(grouped.keys())
    group_desc = {g: descriptive_stats(grouped[g]) for g in group_names}
    valid_names = [g for g in group_names if len(grouped[g]) >= 2]

    out: Dict[str, Any] = {
        "group_col": group_col,
        "value_col": value_col,
        "alpha": alpha,
        "excluded_missing_rows": missing_rows,
        "group_count": len(group_names),
        "valid_group_count": len(valid_names),
        "group_descriptives": group_desc,
        "assumptions": {},
        "selected_primary_test": None,
        "selection_rationale": "",
        "primary_p_value": None,
        "significant_at_alpha": None,
    }

    if len(valid_names) < 2:
        out["status"] = "insufficient_groups"
        out["selection_rationale"] = "Fewer than 2 groups with n >= 2 valid numeric observations."
        return out

    norm_checks = {g: check_normality(grouped[g], alpha) for g in valid_names}
    all_normal = all(norm_checks[g]["passed"] for g in valid_names)
    min_group_n = min(len(grouped[g]) for g in valid_names)
    bf = brown_forsythe_test([grouped[g] for g in valid_names], alpha)
    equal_var = bool(bf.get("passed", False))
    any_zero_var = any(group_desc[g].get("zero_variance", False) for g in valid_names)

    out["assumptions"] = {
        "min_group_n": min_group_n,
        "any_zero_variance_group": any_zero_var,
        "normality_by_group": norm_checks,
        "all_groups_normal": all_normal,
        "variance_homogeneity": bf,
        "equal_variance_assumed": equal_var,
    }

    if len(valid_names) == 2:
        g1, g2 = valid_names[0], valid_names[1]
        tests = two_sample_tests(grouped[g1], grouped[g2], alpha)
        out["tests"] = tests
        if not all_normal or min_group_n < 6 or any_zero_var:
            out["selected_primary_test"] = "mann_whitney_u"
            out["primary_statistic"] = tests["mann_whitney_u"]["statistic_u1"]
            out["primary_p_value"] = tests["mann_whitney_u"]["p_value"]
            out["primary_effect_size"] = {"name": "rank_biserial_r", "value": tests["mann_whitney_u"]["rank_biserial_r"]}
            out["selection_rationale"] = (
                "Selected Mann-Whitney U because normality failed, min_group_n < 6, or a group had zero variance."
            )
        elif not equal_var:
            out["selected_primary_test"] = "welch_t"
            out["primary_statistic"] = tests["welch_t"]["statistic"]
            out["primary_p_value"] = tests["welch_t"]["p_value"]
            out["primary_effect_size"] = {"name": "hedges_g", "value": tests["effect_sizes"]["hedges_g"]}
            out["selection_rationale"] = (
                "Selected Welch's t-test because groups passed normality but Brown-Forsythe indicated unequal variances."
            )
        else:
            out["selected_primary_test"] = "student_t"
            out["primary_statistic"] = tests["student_t"]["statistic"]
            out["primary_p_value"] = tests["student_t"]["p_value"]
            out["primary_effect_size"] = {"name": "hedges_g", "value": tests["effect_sizes"]["hedges_g"]}
            out["selection_rationale"] = (
                "Selected Student's t-test because both groups passed normality and variance homogeneity checks."
            )
        out["significant_at_alpha"] = bool(out["primary_p_value"] < alpha)
        out["status"] = "ok"
        return out

    # >= 3 groups
    omni = multi_group_tests([grouped[g] for g in valid_names])
    out["omnibus_tests"] = omni
    if not all_normal or min_group_n < 6 or any_zero_var:
        out["selected_primary_test"] = "kruskal_wallis"
        out["primary_statistic"] = omni["kruskal_wallis"]["statistic_h"]
        out["primary_p_value"] = omni["kruskal_wallis"]["p_value"]
        out["primary_effect_size"] = {"name": "epsilon_squared", "value": omni["kruskal_wallis"]["epsilon_squared"]}
        out["selection_rationale"] = (
            "Selected Kruskal-Wallis H test because at least one group violated normality, min_group_n < 6, or had zero variance."
        )
        posthoc_family = "dunn"
    elif not equal_var and omni["welch_anova"].get("status") == "ok":
        out["selected_primary_test"] = "welch_anova"
        out["primary_statistic"] = omni["welch_anova"]["statistic"]
        out["primary_p_value"] = omni["welch_anova"]["p_value"]
        out["primary_effect_size"] = {"name": "omega_squared", "value": omni["one_way_anova"]["omega_squared"]}
        out["selection_rationale"] = (
            "Selected Welch's ANOVA because groups passed normality but Brown-Forsythe rejected variance homogeneity."
        )
        posthoc_family = "games_howell_welch"
    else:
        out["selected_primary_test"] = "one_way_anova"
        out["primary_statistic"] = omni["one_way_anova"]["statistic"]
        out["primary_p_value"] = omni["one_way_anova"]["p_value"]
        out["primary_effect_size"] = {"name": "omega_squared", "value": omni["one_way_anova"]["omega_squared"]}
        out["selection_rationale"] = (
            "Selected classic One-Way ANOVA because all groups passed normality and Brown-Forsythe variance homogeneity."
        )
        posthoc_family = "tukey_student"

    out["significant_at_alpha"] = bool(out["primary_p_value"] < alpha)

    # Precompute pooled average ranks for Dunn's post-hoc when Kruskal-Wallis was selected
    dunn_mean_ranks: Dict[str, float] = {}
    dunn_var_factor = 0.0
    if posthoc_family == "dunn":
        all_v = [x for g in valid_names for x in grouped[g]]
        n_tot_d = len(all_v)
        ranks_all, ties_all = average_ranks(all_v)
        pos_d = 0
        for g in valid_names:
            ng = len(grouped[g])
            dunn_mean_ranks[g] = sum(ranks_all[pos_d:pos_d + ng]) / ng
            pos_d += ng
        tie_corr = sum(t ** 3 - t for t in ties_all) / (12.0 * (n_tot_d - 1.0)) if n_tot_d > 1 else 0.0
        dunn_var_factor = (n_tot_d * (n_tot_d + 1.0)) / 12.0 - tie_corr

    # Pairwise post-hoc comparisons with Holm-Bonferroni & BH-FDR
    pairs = list(itertools.combinations(valid_names, 2))
    pair_results = []
    raw_ps = []
    for g1, g2 in pairs:
        pt = two_sample_tests(grouped[g1], grouped[g2], alpha)
        if posthoc_family == "dunn":
            n1, n2 = len(grouped[g1]), len(grouped[g2])
            se_dunn = math.sqrt(max(0.0, dunn_var_factor * (1.0 / n1 + 1.0 / n2)))
            z_dunn = (dunn_mean_ranks[g1] - dunn_mean_ranks[g2]) / se_dunn if se_dunn > 0 else 0.0
            raw_p = norm_sf_two_tailed(z_dunn)
            stat_v = round(z_dunn, 6)
            eff_name = "rank_biserial_r"
            eff_val = pt["mann_whitney_u"]["rank_biserial_r"]
            ci95_diff = pt["welch_t"]["ci95_diff"]
            eff_ci95 = None
        elif posthoc_family == "tukey_student":
            raw_p = pt["student_t"]["p_value"]
            stat_v = pt["student_t"]["statistic"]
            eff_name = "hedges_g"
            eff_val = pt["effect_sizes"]["hedges_g"]
            ci95_diff = pt["student_t"]["ci95_diff"]
            eff_ci95 = pt["effect_sizes"].get("hedges_g_ci95")
        else:
            raw_p = pt["welch_t"]["p_value"]
            stat_v = pt["welch_t"]["statistic"]
            eff_name = "hedges_g"
            eff_val = pt["effect_sizes"]["hedges_g"]
            ci95_diff = pt["welch_t"]["ci95_diff"]
            eff_ci95 = pt["effect_sizes"].get("hedges_g_ci95")
        raw_ps.append(raw_p)
        item_pw: Dict[str, Any] = {
            "group_a": g1,
            "group_b": g2,
            "method": posthoc_family,
            "mean_diff": pt["mean_diff"],
            "ci95_diff": ci95_diff,
            "statistic": stat_v,
            "p_raw": raw_p,
            "effect_size_name": eff_name,
            "effect_size": eff_val,
        }
        if eff_ci95 is not None:
            item_pw["effect_size_ci95"] = eff_ci95
        pair_results.append(item_pw)

    holm_ps, bh_ps = adjust_pvalues(raw_ps)
    for item, hp, bp in zip(pair_results, holm_ps, bh_ps):
        item["p_adj_holm"] = hp
        item["p_adj_bh_fdr"] = bp
        item["significant_holm"] = bool(hp < alpha)
        item["significant_bh_fdr"] = bool(bp < alpha)

    out["posthoc_pairwise"] = pair_results
    out["status"] = "ok"
    return out


def analyze_correlation(
    rows: Sequence[Dict[str, Any]],
    col_x: str,
    col_y: str,
    alpha: float = 0.05,
) -> Dict[str, Any]:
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
        return {"col_x": col_x, "col_y": col_y, "n": n, "status": "insufficient_sample_size"}

    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0.0 or syy == 0.0:
        return {
            "col_x": col_x,
            "col_y": col_y,
            "n": n,
            "status": "zero_variance",
            "note": "At least one variable is constant; correlation undefined.",
        }

    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    r_p = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    if abs(r_p) >= 1.0 - 1e-15:
        p_p = 0.0
        ci_p = [round(r_p, 6), round(r_p, 6)]
    else:
        t_p = r_p * math.sqrt((n - 2) / (1.0 - r_p * r_p))
        p_p = t_sf_two_tailed(t_p, n - 2)
        if n > 3:
            z = math.atanh(r_p)
            se_z = 1.0 / math.sqrt(n - 3)
            ci_p = [round(math.tanh(z - 1.959964 * se_z), 6), round(math.tanh(z + 1.959964 * se_z), 6)]
        else:
            ci_p = [None, None]

    # Spearman rank correlation
    rx, _ = average_ranks(xs)
    ry, _ = average_ranks(ys)
    mrx, mry = sum(rx) / n, sum(ry) / n
    srxx = sum((a - mrx) ** 2 for a in rx)
    sryy = sum((b - mry) ** 2 for b in ry)
    if srxx == 0.0 or sryy == 0.0:
        r_s = 0.0
        p_s = 1.0
    else:
        r_s = max(-1.0, min(1.0, sum((a - mrx) * (b - mry) for a, b in zip(rx, ry)) / math.sqrt(srxx * sryy)))
        if abs(r_s) >= 1.0 - 1e-15:
            p_s = 0.0
        else:
            t_s = r_s * math.sqrt((n - 2) / (1.0 - r_s * r_s))
            p_s = t_sf_two_tailed(t_s, n - 2)

    nx_norm = check_normality(xs, alpha)
    ny_norm = check_normality(ys, alpha)
    primary = "pearson" if (nx_norm["passed"] and ny_norm["passed"]) else "spearman"
    return {
        "col_x": col_x,
        "col_y": col_y,
        "n": n,
        "status": "ok",
        "pearson_r": round(r_p, 6),
        "pearson_p": p_p,
        "pearson_ci95": ci_p,
        "spearman_rho": round(r_s, 6),
        "spearman_p": p_s,
        "selected_primary_method": primary,
        "selection_rationale": (
            "Pearson selected (both variables passed normality); Spearman also reported."
            if primary == "pearson"
            else "Spearman selected (at least one variable failed normality; monotonic/robust); Pearson also reported."
        ),
    }


def _invert_matrix(mat: List[List[float]]) -> Optional[List[List[float]]]:
    """Gauss-Jordan matrix inversion with partial pivoting; returns None if singular."""
    n = len(mat)
    aug = [list(map(float, row)) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(mat)]
    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(aug[r][col]))
        pivot_val = aug[pivot_row][col]
        if abs(pivot_val) < 1e-12:
            return None
        if pivot_row != col:
            aug[col], aug[pivot_row] = aug[pivot_row], aug[col]
        inv_p = 1.0 / aug[col][col]
        aug[col] = [v * inv_p for v in aug[col]]
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * n)]
    return [row[n:] for row in aug]


def analyze_ols_regression(
    rows: Sequence[Dict[str, Any]],
    target_col: str,
    feature_cols: Sequence[str],
    alpha: float = 0.05,
) -> Dict[str, Any]:
    """Multiple OLS linear regression with diagnostics (R^2, adj-R^2, F, RMSE, MAE, VIF, Cook's D).

    Automatically detects and excludes zero-variance (constant) predictors before
    building X^T X to avoid degenerate singular design matrices, recording every
    excluded column transparently in `excluded_constant_features`.
    """
    requested_features = list(feature_cols)
    excluded_constant_features: List[str] = []

    # Step 1: Screen out predictors that are constant (or have < 2 valid values)
    # on rows where target_col is valid.
    valid_target_rows: List[Tuple[float, Dict[str, Any]]] = []
    for r in rows:
        yv, yok = try_parse_float(r.get(target_col))
        if yok and yv is not None:
            valid_target_rows.append((yv, r))

    active_features: List[str] = []
    for fc in requested_features:
        fvals: List[float] = []
        for _, r in valid_target_rows:
            fv, fok = try_parse_float(r.get(fc))
            if fok and fv is not None:
                fvals.append(fv)
        if len(fvals) < 2 or min(fvals) == max(fvals):
            excluded_constant_features.append(fc)
        else:
            active_features.append(fc)

    if not active_features:
        return {
            "target": target_col,
            "requested_features": requested_features,
            "features": [],
            "excluded_constant_features": excluded_constant_features,
            "n": len(valid_target_rows),
            "status": "all_features_zero_variance",
            "note": (
                "All candidate predictors have zero variance (constant) or fewer than 2 valid values; "
                "OLS regression cannot be fitted."
            ),
        }

    # Step 2: Build complete-case design matrix on active_features; iteratively drop
    # any feature that becomes constant after listwise deletion.
    while True:
        x_rows: List[List[float]] = []
        y_vals: List[float] = []
        for yv, r in valid_target_rows:
            feats = []
            ok_all = True
            for fc in active_features:
                fv, fok = try_parse_float(r.get(fc))
                if not fok or fv is None:
                    ok_all = False
                    break
                feats.append(fv)
            if ok_all:
                x_rows.append([1.0] + feats)
                y_vals.append(yv)

        if not x_rows:
            break
        newly_const = []
        for j, fc in enumerate(active_features):
            col_vals = [row[j + 1] for row in x_rows]
            if min(col_vals) == max(col_vals):
                newly_const.append(fc)
        if newly_const:
            for fc in newly_const:
                excluded_constant_features.append(fc)
                active_features.remove(fc)
            if not active_features:
                return {
                    "target": target_col,
                    "requested_features": requested_features,
                    "features": [],
                    "excluded_constant_features": excluded_constant_features,
                    "n": len(y_vals),
                    "status": "all_features_zero_variance",
                    "note": "All predictors became constant after listwise deletion; OLS cannot be fitted.",
                }
            continue
        break

    n = len(y_vals)
    p = len(active_features) + 1  # including intercept
    if n <= p + 1:
        return {
            "target": target_col,
            "requested_features": requested_features,
            "features": list(active_features),
            "excluded_constant_features": excluded_constant_features,
            "n": n,
            "status": "insufficient_sample_size",
            "note": f"Need n > p + 1 ({p + 1}) complete observations; got {n}.",
        }

    # Build X^T X and X^T y
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p
    for row, y in zip(x_rows, y_vals):
        for i in range(p):
            xty[i] += row[i] * y
            ri = row[i]
            for j in range(p):
                xtx[i][j] += ri * row[j]

    xtx_inv = _invert_matrix(xtx)
    if xtx_inv is None:
        return {
            "target": target_col,
            "requested_features": requested_features,
            "features": list(active_features),
            "excluded_constant_features": excluded_constant_features,
            "n": n,
            "status": "singular_design_matrix",
            "note": "Design matrix X^T X is singular (exact linear dependence among remaining predictors).",
        }

    betas = [sum(xtx_inv[i][j] * xty[j] for j in range(p)) for i in range(p)]
    y_hat = [sum(row[j] * betas[j] for j in range(p)) for row in x_rows]
    resids = [y - yh for y, yh in zip(y_vals, y_hat)]

    y_mean = sum(y_vals) / n
    ss_tot = sum((y - y_mean) ** 2 for y in y_vals)
    ss_res = sum(e * e for e in resids)
    ss_reg = max(0.0, ss_tot - ss_res)
    df_reg = p - 1
    df_res = n - p
    mse = ss_res / df_res if df_res > 0 else 0.0
    rmse = math.sqrt(ss_res / n)
    mae = sum(abs(e) for e in resids) / n
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1) / df_res if df_res > 0 else r2

    f_stat = (ss_reg / df_reg) / mse if (df_reg > 0 and mse > 0) else 0.0
    f_p = f_sf(f_stat, df_reg, df_res) if mse > 0 else (0.0 if ss_reg > 0 else 1.0)
    tc = t_crit_two_tailed(df_res, alpha)

    # Leverage h_ii, HC3 heteroscedasticity-robust sandwich covariance, and Cook's distance
    h_vals: List[float] = []
    meat_hc3 = [[0.0] * p for _ in range(p)]
    high_influence = 0
    max_cooks_d = 0.0
    cooks_thresh = 4.0 / n
    for row, e in zip(x_rows, resids):
        h_ii = sum(row[a] * sum(xtx_inv[a][b] * row[b] for b in range(p)) for a in range(p))
        h_vals.append(h_ii)
        denom = (1.0 - h_ii) ** 2
        if denom > 1e-12:
            w_hc3 = (e * e) / denom
            for a in range(p):
                wa = w_hc3 * row[a]
                for b in range(p):
                    meat_hc3[a][b] += wa * row[b]
            if mse > 0:
                d_i = (e * e / (p * mse)) * (h_ii / denom)
                if d_i > max_cooks_d:
                    max_cooks_d = d_i
                if d_i > cooks_thresh:
                    high_influence += 1

    # Sandwich V_HC3 = (X^T X)^-1 @ meat_hc3 @ (X^T X)^-1
    tmp_hc3 = [[sum(xtx_inv[i][k] * meat_hc3[k][j] for k in range(p)) for j in range(p)] for i in range(p)]
    v_hc3 = [[sum(tmp_hc3[i][k] * xtx_inv[k][j] for k in range(p)) for j in range(p)] for i in range(p)]

    # Predictor & response SDs for standardized regression coefficients (beta_std)
    y_sd = math.sqrt(ss_tot / (n - 1)) if (n > 1 and ss_tot > 0) else 0.0
    x_sds = [0.0]
    for j in range(1, p):
        xj = [row[j] for row in x_rows]
        mxj = sum(xj) / n
        vxj = sum((v - mxj) ** 2 for v in xj) / (n - 1) if n > 1 else 0.0
        x_sds.append(math.sqrt(max(0.0, vxj)))

    names = ["(intercept)"] + list(active_features)
    coef_table = []
    for i, nm in enumerate(names):
        var_b = mse * xtx_inv[i][i]
        se_b = math.sqrt(max(0.0, var_b))
        t_b = betas[i] / se_b if se_b > 0 else 0.0
        p_b = t_sf_two_tailed(t_b, df_res) if se_b > 0 else 1.0
        se_hc3 = math.sqrt(max(0.0, v_hc3[i][i]))
        t_hc3 = betas[i] / se_hc3 if se_hc3 > 0 else 0.0
        p_hc3 = t_sf_two_tailed(t_hc3, df_res) if se_hc3 > 0 else 1.0
        std_beta = round(betas[i] * (x_sds[i] / y_sd), 6) if (i > 0 and y_sd > 0) else None
        coef_table.append({
            "term": nm,
            "estimate": round(betas[i], 8),
            "standardized_beta": std_beta,
            "std_error": round(se_b, 8),
            "t_stat": round(t_b, 6),
            "p_value": p_b,
            "ci95_low": round(betas[i] - tc * se_b, 8),
            "ci95_high": round(betas[i] + tc * se_b, 8),
            "se_hc3": round(se_hc3, 8),
            "t_hc3": round(t_hc3, 6),
            "p_hc3": p_hc3,
            "ci95_hc3_low": round(betas[i] - tc * se_hc3, 8),
            "ci95_hc3_high": round(betas[i] + tc * se_hc3, 8),
        })

    # VIF for multi-predictor models (via correlation matrix inversion)
    vifs: Dict[str, Optional[float]] = {}
    k_feat = len(active_features)
    if k_feat >= 2:
        f_cols_data = [[row[j + 1] for row in x_rows] for j in range(k_feat)]
        corr_m = [[1.0] * k_feat for _ in range(k_feat)]
        for a in range(k_feat):
            ma = sum(f_cols_data[a]) / n
            va = sum((v - ma) ** 2 for v in f_cols_data[a])
            for b in range(a + 1, k_feat):
                mb = sum(f_cols_data[b]) / n
                vb = sum((v - mb) ** 2 for v in f_cols_data[b])
                r_ab = sum((u - ma) * (v - mb) for u, v in zip(f_cols_data[a], f_cols_data[b])) / math.sqrt(va * vb) if (va > 0 and vb > 0) else 0.0
                corr_m[a][b] = r_ab
                corr_m[b][a] = r_ab
        inv_c = _invert_matrix(corr_m)
        if inv_c is not None:
            for idx, fc in enumerate(active_features):
                vifs[fc] = round(inv_c[idx][idx], 4)
        else:
            for fc in active_features:
                vifs[fc] = None

    return {
        "status": "ok",
        "target": target_col,
        "requested_features": requested_features,
        "features": list(active_features),
        "excluded_constant_features": excluded_constant_features,
        "n": n,
        "r_squared": round(r2, 6),
        "adj_r_squared": round(adj_r2, 6),
        "rmse": round(rmse, 6),
        "mae": round(mae, 6),
        "f_statistic": round(f_stat, 6),
        "f_df1": df_reg,
        "f_df2": df_res,
        "f_p_value": f_p,
        "coefficients": coef_table,
        "diagnostics": {
            "residual_normality": check_normality(resids, alpha),
            "cooks_d_threshold_4_over_n": round(cooks_thresh, 6),
            "high_influence_count": high_influence,
            "max_cooks_d": round(max_cooks_d, 6),
            "vif": vifs,
            "multicollinearity_warning": any(v is not None and v > 10.0 for v in vifs.values()),
        },
    }


def _log_comb(n: int, k: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def fisher_exact_2x2(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher's exact test p-value for a 2x2 table [[a, b], [c, d]]."""
    if _HAS_SCIPY:
        _, p = _scipy_stats.fisher_exact([[a, b], [c, d]], alternative="two-sided")
        return float(p)
    r1 = a + b
    r2 = c + d
    c1 = a + c
    n = r1 + r2
    if n == 0:
        return 1.0
    denom = _log_comb(n, c1)
    p_obs = math.exp(_log_comb(r1, a) + _log_comb(r2, c) - denom)
    lo = max(0, c1 - r2)
    hi = min(r1, c1)
    p_sum = 0.0
    for x in range(lo, hi + 1):
        y = c1 - x
        px = math.exp(_log_comb(r1, x) + _log_comb(r2, y) - denom)
        if px <= p_obs * (1.0 + 1e-9):
            p_sum += px
    return min(1.0, p_sum)


def analyze_categorical_contingency(
    rows: Sequence[Dict[str, Any]],
    col_a: str,
    col_b: str,
    alpha: float = 0.05,
) -> Dict[str, Any]:
    counts: Dict[Tuple[str, str], int] = Counter()
    cats_a, cats_b = set(), set()
    for r in rows:
        va, vb = r.get(col_a), r.get(col_b)
        if is_missing_value(va) or is_missing_value(vb):
            continue
        sa, sb = str(va).strip(), str(vb).strip()
        counts[(sa, sb)] += 1
        cats_a.add(sa)
        cats_b.add(sb)

    la, lb = sorted(cats_a), sorted(cats_b)
    if len(la) < 2 or len(lb) < 2:
        return {"col_a": col_a, "col_b": col_b, "status": "insufficient_categories"}

    table = [[counts.get((a, b), 0) for b in lb] for a in la]
    row_sums = [sum(row) for row in table]
    col_sums = [sum(table[i][j] for i in range(len(la))) for j in range(len(lb))]
    total = sum(row_sums)
    if total == 0:
        return {"col_a": col_a, "col_b": col_b, "status": "empty_table"}

    chi2 = 0.0
    min_exp = float("inf")
    cells_lt_5 = 0
    for i in range(len(la)):
        for j in range(len(lb)):
            exp = row_sums[i] * col_sums[j] / total
            if exp < min_exp:
                min_exp = exp
            if exp < 5.0:
                cells_lt_5 += 1
            if exp > 0:
                chi2 += ((table[i][j] - exp) ** 2) / exp

    df = (len(la) - 1) * (len(lb) - 1)
    p_chi2 = chi2_sf(chi2, df)
    k_min = min(len(la) - 1, len(lb) - 1)
    cramers_v = math.sqrt(chi2 / (total * k_min)) if (total * k_min) > 0 else 0.0

    res: Dict[str, Any] = {
        "status": "ok",
        "col_a": col_a,
        "col_b": col_b,
        "n": total,
        "rows": la,
        "cols": lb,
        "table": table,
        "chi2_statistic": round(chi2, 6),
        "df": df,
        "chi2_p_value": p_chi2,
        "cramers_v": round(cramers_v, 6),
        "min_expected_count": round(min_exp, 4),
        "sparse_cells_lt_5": cells_lt_5,
        "selected_primary_test": "chi_square",
        "primary_p_value": p_chi2,
    }
    if len(la) == 2 and len(lb) == 2:
        p_f = fisher_exact_2x2(table[0][0], table[0][1], table[1][0], table[1][1])
        res["fisher_exact_p_value"] = p_f
        if min_exp < 5.0:
            res["selected_primary_test"] = "fisher_exact"
            res["primary_p_value"] = p_f
            res["selection_rationale"] = "Selected Fisher's exact test because min expected cell count < 5."
    elif min_exp < 5.0:
        res["selection_rationale"] = "Chi-square computed with sparsity warning (min expected count < 5)."
    else:
        res["selection_rationale"] = "Chi-square test assumptions satisfied (all expected cell counts >= 5)."
    res["significant_at_alpha"] = bool(res["primary_p_value"] < alpha)
    return res


# ======================================================================
# Auto-plan discovery & Canonical Metrics Ledger construction
# ======================================================================

def _is_monotonic_row_id(col_name: str, vals: Sequence[float]) -> bool:
    """Detect synthetic 1..N / 0..N-1 sequential row IDs so they are not modeled as scientific predictors."""
    low = normalize_col_name(col_name)
    if len(vals) < 5:
        return False
    id_like = low in ("id", "row_id", "record_id", "sample_id", "index", "idx", "seq") or low.endswith("_id")
    if not id_like:
        return False
    diffs = {round(vals[i + 1] - vals[i], 6) for i in range(len(vals) - 1)}
    return diffs == {1.0}


def infer_default_plan(
    columns: Sequence[str],
    rows: Sequence[Dict[str, Any]],
    task_hints: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Infer a comprehensive multi-dimensional scientific analysis plan (guided by task.md hints when available)."""
    numeric_cols: List[str] = []
    categorical_cols: List[str] = []
    n_rows = len(rows)

    hint_norms = {
        normalize_col_name(t)
        for t in ((task_hints or {}).get("mentioned_tokens") or [])
        if normalize_col_name(t)
    }

    for c in columns:
        if c.startswith("_"):
            continue
        non_null = [r.get(c) for r in rows if not is_missing_value(r.get(c))]
        if not non_null:
            continue
        parsed_nums: List[float] = []
        for v in non_null:
            fv, ok = try_parse_float(v)
            if ok and fv is not None:
                parsed_nums.append(fv)
        distinct = len(set(str(v).strip() for v in non_null))
        low = c.lower()
        if len(parsed_nums) == len(non_null):
            if distinct <= 1:
                continue
            if _is_monotonic_row_id(c, parsed_nums):
                continue
            if distinct <= 6 and any(
                k in low for k in (
                    "class", "group", "species", "cultivar", "label",
                    "category", "treatment", "cohort", "type", "arm", "cluster",
                )
            ):
                categorical_cols.append(c)
            else:
                numeric_cols.append(c)
        elif 2 <= distinct <= 12 and (n_rows == 0 or distinct < max(12, int(0.6 * n_rows))):
            categorical_cols.append(c)

    # Prioritize semantic columns explicitly referenced in task.md while de-prioritizing opaque key/code columns
    def _is_key_or_code_col(col: str) -> bool:
        cl = normalize_col_name(col)
        return cl in ("id", "code", "key", "uuid") or cl.endswith(("_id", "_code", "_key", "_uuid"))

    def _cat_priority(col: str) -> Tuple[int, int]:
        nc = normalize_col_name(col)
        in_hint = 0 if (nc and nc in hint_norms) else 1
        is_key = 1 if _is_key_or_code_col(col) else 0
        return (is_key, in_hint)

    def _num_priority(col: str) -> Tuple[int, int]:
        nc = normalize_col_name(col)
        in_hint = 0 if (nc and nc in hint_norms) else 1
        return (in_hint, 0)

    cat_ordered = sorted(categorical_cols, key=_cat_priority)
    num_ordered = sorted(numeric_cols, key=_num_priority)

    group_comparisons = []
    if cat_ordered and num_ordered:
        gcol = cat_ordered[0]
        for ncol in num_ordered[:8]:
            group_comparisons.append({"group_col": gcol, "value_col": ncol})
        # Also compare the primary outcome across up to 2 additional semantic grouping columns
        primary_num = num_ordered[0]
        extra_added = 0
        for alt_g in cat_ordered[1:]:
            if extra_added >= 2:
                break
            if _is_key_or_code_col(alt_g):
                continue
            group_comparisons.append({"group_col": alt_g, "value_col": primary_num})
            extra_added += 1

    correlations = []
    for a, b in itertools.combinations(num_ordered[:8], 2):
        correlations.append({"col_x": a, "col_y": b})

    # Always fit multiple OLS on primary continuous response when >= 2 non-constant numeric columns exist
    regressions = []
    if len(numeric_cols) >= 2:
        response_kw = ("strength", "yield", "response", "target", "outcome", "score", "efficiency", "fe_co", "mae", "error", "rate", "activity")
        target_cand = None
        for c in num_ordered:
            if any(k in c.lower() for k in response_kw):
                target_cand = c
                break
        if target_cand is None:
            # Standard scientific tabular convention: last continuous numeric column
            target_cand = numeric_cols[-1]
        feats = [c for c in numeric_cols if c != target_cand][:10]
        if feats:
            regressions.append({
                "target": target_cand,
                "features": feats,
            })

    # Automatically test categorical association when >= 2 low-cardinality categorical columns exist
    categorical_tests = []
    if len(cat_ordered) >= 2:
        categorical_tests.append({"col_a": cat_ordered[0], "col_b": cat_ordered[1]})

    return {
        "alpha": 0.05,
        "group_comparisons": group_comparisons,
        "correlations": correlations,
        "regressions": regressions,
        "categorical_tests": categorical_tests,
    }


def _fmt_num(val: Any, digits: int = 4) -> str:
    if val is None:
        return "N/A"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if val != 0.0 and abs(val) < 1e-4:
            return f"{val:.3e}"
        return f"{val:.{digits}f}"
    return str(val)


def build_metrics_ledger(
    stats_report: Dict[str, Any],
    cleaning_audit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Emit flat canonical metrics_ledger.json (single source of truth for charts & reports)."""
    metrics: Dict[str, Dict[str, Any]] = {}

    def put(mid: str, value: Any, stage: str, source: str, n: Optional[int] = None, digits: int = 4) -> None:
        metrics[mid] = {
            "id": mid,
            "value": value,
            "formatted": _fmt_num(value, digits),
            "stage": stage,
            "source": source,
            "n": n,
        }

    src = str(stats_report.get("source_path") or "")
    put("dataset.analyzed_rows", stats_report.get("row_count"), "stage3_stats", src, stats_report.get("row_count"), 0)
    put("dataset.column_count", stats_report.get("column_count"), "stage3_stats", src, None, 0)

    if isinstance(cleaning_audit, dict):
        put("clean.raw_rows", cleaning_audit.get("raw_row_count"), "stage2_clean", src, cleaning_audit.get("raw_row_count"), 0)
        put("clean.clean_rows", cleaning_audit.get("clean_row_count"), "stage2_clean", src, cleaning_audit.get("clean_row_count"), 0)
        put("clean.dropped_rows", cleaning_audit.get("total_rows_dropped"), "stage2_clean", src, None, 0)
        put("clean.retention_pct", cleaning_audit.get("retention_pct"), "stage2_clean", src, None, 2)

    for col, desc in stats_report.get("overall_descriptives", {}).items():
        ck = normalize_col_name(col)
        n_c = desc.get("n")
        for field in ("n", "mean", "sd", "median", "iqr", "min", "max"):
            if field in desc:
                put(f"desc.{ck}.{field}", desc[field], "stage3_stats", col, n_c, 0 if field == "n" else 4)

    for gc in stats_report.get("group_comparisons", []):
        if gc.get("status") != "ok":
            continue
        gk = normalize_col_name(gc["group_col"])
        vk = normalize_col_name(gc["value_col"])
        prefix = f"group.{vk}_by_{gk}"
        put(f"{prefix}.primary_test", gc["selected_primary_test"], "stage3_stats", f"{gc['value_col']}~{gc['group_col']}")
        put(f"{prefix}.primary_stat", gc.get("primary_statistic"), "stage3_stats", f"{gc['value_col']}~{gc['group_col']}", None, 4)
        put(f"{prefix}.primary_p", gc.get("primary_p_value"), "stage3_stats", f"{gc['value_col']}~{gc['group_col']}", None, 4)
        eff = gc.get("primary_effect_size") or {}
        if eff:
            put(f"{prefix}.effect_name", eff.get("name"), "stage3_stats", f"{gc['value_col']}~{gc['group_col']}")
            put(f"{prefix}.effect_value", eff.get("value"), "stage3_stats", f"{gc['value_col']}~{gc['group_col']}", None, 4)
        for gname, gdesc in gc.get("group_descriptives", {}).items():
            gn = normalize_col_name(gname)
            put(f"{prefix}.g_{gn}.n", gdesc.get("n"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 0)
            put(f"{prefix}.g_{gn}.mean", gdesc.get("mean"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 4)
            put(f"{prefix}.g_{gn}.sd", gdesc.get("sd"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 4)
            put(f"{prefix}.g_{gn}.median", gdesc.get("median"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 4)

    for corr in stats_report.get("correlations", []):
        if corr.get("status") != "ok":
            continue
        xk = normalize_col_name(corr["col_x"])
        yk = normalize_col_name(corr["col_y"])
        prefix = f"corr.{xk}_vs_{yk}"
        put(f"{prefix}.n", corr["n"], "stage3_stats", f"{corr['col_x']} vs {corr['col_y']}", corr["n"], 0)
        put(f"{prefix}.pearson_r", corr["pearson_r"], "stage3_stats", f"{corr['col_x']} vs {corr['col_y']}", corr["n"], 4)
        put(f"{prefix}.pearson_p", corr["pearson_p"], "stage3_stats", f"{corr['col_x']} vs {corr['col_y']}", corr["n"], 4)
        put(f"{prefix}.spearman_rho", corr["spearman_rho"], "stage3_stats", f"{corr['col_x']} vs {corr['col_y']}", corr["n"], 4)
        put(f"{prefix}.spearman_p", corr["spearman_p"], "stage3_stats", f"{corr['col_x']} vs {corr['col_y']}", corr["n"], 4)

    for reg in stats_report.get("regressions", []):
        if reg.get("status") != "ok":
            continue
        tk = normalize_col_name(reg["target"])
        prefix = f"ols.{tk}"
        put(f"{prefix}.n", reg["n"], "stage3_stats", reg["target"], reg["n"], 0)
        put(f"{prefix}.r_squared", reg["r_squared"], "stage3_stats", reg["target"], reg["n"], 4)
        put(f"{prefix}.adj_r_squared", reg["adj_r_squared"], "stage3_stats", reg["target"], reg["n"], 4)
        put(f"{prefix}.rmse", reg["rmse"], "stage3_stats", reg["target"], reg["n"], 4)
        put(f"{prefix}.mae", reg["mae"], "stage3_stats", reg["target"], reg["n"], 4)
        put(f"{prefix}.f_stat", reg["f_statistic"], "stage3_stats", reg["target"], reg["n"], 4)
        put(f"{prefix}.f_p", reg["f_p_value"], "stage3_stats", reg["target"], reg["n"], 4)

    for sens in stats_report.get("sensitivity_checks", []):
        sk = normalize_col_name(sens.get("key", "check"))
        put(f"sensitivity.{sk}.conclusion_stable", sens.get("conclusion_stable"), "stage3_stats", "raw_vs_clean")

    if stats_report.get("overall_robustness_verdict"):
        put(
            "sensitivity.overall_robustness_verdict",
            stats_report["overall_robustness_verdict"],
            "stage3_stats",
            "3way_sensitivity_matrix",
        )

    return {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "math_backend": stats_report.get("math_backend"),
        "metric_count": len(metrics),
        "metrics": metrics,
    }


def _build_reverse_col_map(cleaning_audit: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Build {clean_col: raw_col} reverse mapping from Stage 2 cleaning audit."""
    rev: Dict[str, str] = {}
    if not isinstance(cleaning_audit, dict):
        return rev
    rules = cleaning_audit.get("rules_applied")
    if isinstance(rules, dict) and isinstance(rules.get("column_mapping"), dict):
        for raw_c, clean_c in rules["column_mapping"].items():
            if raw_c and clean_c:
                rev[str(clean_c)] = str(raw_c)
    for st in cleaning_audit.get("step_log", []):
        if isinstance(st, dict) and isinstance(st.get("renamed_columns"), list):
            for item in st["renamed_columns"]:
                if isinstance(item, dict) and item.get("from") and item.get("to"):
                    rev[str(item["to"])] = str(item["from"])
    return rev


def run_stats_suite(
    loaded: Dict[str, Any],
    plan: Dict[str, Any],
    raw_loaded: Optional[Dict[str, Any]] = None,
    cleaning_audit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cols = loaded["columns"]
    rows = loaded["rows"]
    alpha = float(plan.get("alpha", 0.05))
    warnings: List[Dict[str, Any]] = list(loaded.get("warnings", []))
    exceptions: List[Dict[str, Any]] = list(loaded.get("exceptions", []))

    # Overall descriptive stats for all numeric columns
    overall_desc: Dict[str, Any] = {}
    for c in cols:
        if c.startswith("_"):
            continue
        vals = []
        for r in rows:
            fv, ok = try_parse_float(r.get(c))
            if ok and fv is not None:
                vals.append(fv)
        if vals:
            overall_desc[c] = descriptive_stats(vals)

    # Group comparisons
    gc_results: List[Dict[str, Any]] = []
    for spec in plan.get("group_comparisons", []):
        gc_col = spec.get("group_col")
        vc_col = spec.get("value_col")
        if gc_col not in cols or vc_col not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "analysis": "group_comparison",
                "spec": spec,
                "message": f"Group comparison column missing: group_col='{gc_col}', value_col='{vc_col}'.",
            })
            continue
        gc_results.append(analyze_group_comparison(rows, gc_col, vc_col, alpha))

    # Correlations + multi-testing adjustment across correlation pairs
    corr_results: List[Dict[str, Any]] = []
    for spec in plan.get("correlations", []):
        cx, cy = spec.get("col_x"), spec.get("col_y")
        if cx not in cols or cy not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "analysis": "correlation",
                "spec": spec,
                "message": f"Correlation column missing: col_x='{cx}', col_y='{cy}'.",
            })
            continue
        corr_results.append(analyze_correlation(rows, cx, cy, alpha))

    ok_corrs = [c for c in corr_results if c.get("status") == "ok"]
    if len(ok_corrs) > 1:
        p_raws = [c["pearson_p"] if c["selected_primary_method"] == "pearson" else c["spearman_p"] for c in ok_corrs]
        h_ps, b_ps = adjust_pvalues(p_raws)
        for c, hp, bp in zip(ok_corrs, h_ps, b_ps):
            c["primary_p_adj_holm"] = hp
            c["primary_p_adj_bh_fdr"] = bp

    # Regressions
    reg_results: List[Dict[str, Any]] = []
    for spec in plan.get("regressions", []):
        tgt = spec.get("target")
        feats = spec.get("features") or []
        missing_rc = [c for c in [tgt] + list(feats) if c not in cols]
        if missing_rc:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "analysis": "ols_regression",
                "missing_columns": missing_rc,
                "message": f"OLS regression column(s) missing: {missing_rc}",
            })
            continue
        ols_res = analyze_ols_regression(rows, tgt, feats, alpha)
        if ols_res.get("excluded_constant_features"):
            warnings.append({
                "code": "ZERO_VARIANCE_COLUMN",
                "analysis": "ols_regression",
                "target": tgt,
                "excluded_features": ols_res["excluded_constant_features"],
                "message": (
                    f"Automatically excluded zero-variance/constant predictor(s) "
                    f"{ols_res['excluded_constant_features']} from OLS model for '{tgt}' "
                    "to prevent a singular X^T X design matrix."
                ),
            })
        reg_results.append(ols_res)

    # Categorical tests
    cat_results: List[Dict[str, Any]] = []
    for spec in plan.get("categorical_tests", []):
        ca, cb = spec.get("col_a"), spec.get("col_b")
        if ca not in cols or cb not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "analysis": "categorical_test",
                "spec": spec,
                "message": f"Categorical test column missing: col_a='{ca}', col_b='{cb}'.",
            })
            continue
        cat_results.append(analyze_categorical_contingency(rows, ca, cb, alpha))

    # Optional Raw-vs-Cleaned Sensitivity Check (supports Stage 2 column_mapping reverse lookup)
    sensitivity: List[Dict[str, Any]] = []
    if raw_loaded and raw_loaded.get("rows"):
        raw_cols = raw_loaded["columns"]
        raw_col_set = set(raw_cols)
        raw_rows = raw_loaded["rows"]
        clean_to_raw = _build_reverse_col_map(cleaning_audit)
        # Normalized-name lookup (only unambiguous matches)
        norm_buckets: Dict[str, List[str]] = defaultdict(list)
        for rc in raw_cols:
            norm_buckets[normalize_col_name(rc)].append(rc)

        def _resolve_raw_col(clean_c: str) -> Optional[str]:
            if clean_c in raw_col_set:
                return clean_c
            mapped = clean_to_raw.get(clean_c)
            if mapped and mapped in raw_col_set:
                return mapped
            cands = norm_buckets.get(normalize_col_name(clean_c), [])
            if len(cands) == 1:
                return cands[0]
            return None

        for gc in gc_results:
            if gc.get("status") != "ok":
                continue
            gcol, vcol = gc["group_col"], gc["value_col"]
            rgcol = _resolve_raw_col(gcol)
            rvcol = _resolve_raw_col(vcol)
            if rgcol is None or rvcol is None:
                unmapped = [c for c, r in ((gcol, rgcol), (vcol, rvcol)) if r is None]
                warnings.append({
                    "code": "SENSITIVITY_COLUMN_UNMAPPED",
                    "analysis": "group_comparison",
                    "clean_columns": [gcol, vcol],
                    "unmapped_columns": unmapped,
                    "message": (
                        f"Skipped raw-vs-cleaned sensitivity check for '{vcol}' by '{gcol}': "
                        f"column(s) {unmapped} could not be mapped to raw input columns "
                        "(pass --cleaning-audit if columns were renamed in Stage 2)."
                    ),
                })
                continue
            raw_gc = analyze_group_comparison(raw_rows, rgcol, rvcol, alpha)
            if raw_gc.get("status") == "ok":
                stable = (raw_gc["significant_at_alpha"] == gc["significant_at_alpha"])
                sensitivity.append({
                    "type": "group_comparison",
                    "key": f"{vcol}_by_{gcol}",
                    "clean_columns": [gcol, vcol],
                    "raw_columns": [rgcol, rvcol],
                    "raw_test": raw_gc["selected_primary_test"],
                    "clean_test": gc["selected_primary_test"],
                    "raw_p": raw_gc["primary_p_value"],
                    "clean_p": gc["primary_p_value"],
                    "raw_significant": raw_gc["significant_at_alpha"],
                    "clean_significant": gc["significant_at_alpha"],
                    "conclusion_stable": stable,
                })
            else:
                warnings.append({
                    "code": "SENSITIVITY_RAW_INSUFFICIENT",
                    "analysis": "group_comparison",
                    "clean_columns": [gcol, vcol],
                    "raw_columns": [rgcol, rvcol],
                    "raw_status": raw_gc.get("status"),
                    "message": (
                        f"Raw-vs-cleaned sensitivity check for '{vcol}' by '{gcol}' could not run on raw data "
                        f"(raw status='{raw_gc.get('status')}')."
                    ),
                })

        for corr in ok_corrs[:5]:
            cx, cy = corr["col_x"], corr["col_y"]
            rcx = _resolve_raw_col(cx)
            rcy = _resolve_raw_col(cy)
            if rcx is None or rcy is None:
                unmapped = [c for c, r in ((cx, rcx), (cy, rcy)) if r is None]
                warnings.append({
                    "code": "SENSITIVITY_COLUMN_UNMAPPED",
                    "analysis": "correlation",
                    "clean_columns": [cx, cy],
                    "unmapped_columns": unmapped,
                    "message": (
                        f"Skipped raw-vs-cleaned sensitivity check for correlation '{cx}' vs '{cy}': "
                        f"column(s) {unmapped} could not be mapped to raw input columns."
                    ),
                })
                continue
            raw_c = analyze_correlation(raw_rows, rcx, rcy, alpha)
            if raw_c.get("status") == "ok":
                clean_sig = (corr["spearman_p"] < alpha)
                raw_sig = (raw_c["spearman_p"] < alpha)
                same_sign = (corr["spearman_rho"] * raw_c["spearman_rho"] >= 0)
                sensitivity.append({
                    "type": "correlation",
                    "key": f"{cx}_vs_{cy}",
                    "clean_columns": [cx, cy],
                    "raw_columns": [rcx, rcy],
                    "raw_spearman_rho": raw_c["spearman_rho"],
                    "clean_spearman_rho": corr["spearman_rho"],
                    "raw_spearman_p": raw_c["spearman_p"],
                    "clean_spearman_p": corr["spearman_p"],
                    "conclusion_stable": bool(clean_sig == raw_sig and same_sign),
                })
            else:
                warnings.append({
                    "code": "SENSITIVITY_RAW_INSUFFICIENT",
                    "analysis": "correlation",
                    "clean_columns": [cx, cy],
                    "raw_columns": [rcx, rcy],
                    "raw_status": raw_c.get("status"),
                    "message": (
                        f"Raw-vs-cleaned sensitivity check for correlation '{cx}' vs '{cy}' could not run on raw data "
                        f"(raw status='{raw_c.get('status')}')."
                    ),
                })

    # 3-Way Sensitivity Robustness Matrix (Cleaned vs Raw vs IQR-Outlier-Filtered vs Deduplicated)
    def _filter_iqr_outliers(in_rows: Sequence[Dict[str, Any]], check_cols: Sequence[str]) -> Tuple[List[Dict[str, Any]], int]:
        bounds: Dict[str, Tuple[float, float]] = {}
        for col in check_cols:
            vs = sorted(
                fv for r in in_rows
                for fv, ok in (try_parse_float(r.get(col)),)
                if ok and fv is not None
            )
            if len(vs) < 6:
                continue
            q25 = percentile_linear(vs, 0.25)
            q75 = percentile_linear(vs, 0.75)
            iqr = (q75 - q25) if (q25 is not None and q75 is not None) else 0.0
            if iqr > 0:
                bounds[col] = (q25 - 1.5 * iqr, q75 + 1.5 * iqr)
        if not bounds:
            return list(in_rows), 0
        kept = []
        removed = 0
        for r in in_rows:
            is_out = False
            for col, (lo, hi) in bounds.items():
                fv, ok = try_parse_float(r.get(col))
                if ok and fv is not None and (fv < lo or fv > hi):
                    is_out = True
                    break
            if is_out:
                removed += 1
            else:
                kept.append(r)
        return kept, removed

    def _dedup_exact_rows(in_rows: Sequence[Dict[str, Any]], data_cols: Sequence[str]) -> Tuple[List[Dict[str, Any]], int]:
        seen_s = set()
        kept = []
        removed = 0
        for r in in_rows:
            sig = tuple("" if is_missing_value(r.get(c)) else str(r.get(c)).strip() for c in data_cols)
            if sig in seen_s:
                removed += 1
                continue
            seen_s.add(sig)
            kept.append(r)
        return kept, removed

    data_cols_only = [c for c in cols if not c.startswith("_")]
    dedup_rows, n_dedup_removed = _dedup_exact_rows(rows, data_cols_only)
    dedup_basis = "exact_full_row"
    if n_dedup_removed == 0 and len(data_cols_only) >= 5:
        # Exclude monotonic surrogate row-ID columns to catch measurement replicates (e.g. Concrete DB with PK)
        non_id_cols: List[str] = []
        for c in data_cols_only:
            vals_c = [fv for r in rows for fv, ok in (try_parse_float(r.get(c)),) if ok and fv is not None]
            if len(vals_c) == len(rows) and _is_monotonic_row_id(c, vals_c):
                continue
            non_id_cols.append(c)
        if len(non_id_cols) < len(data_cols_only) and len(non_id_cols) >= 4:
            cand_rows, cand_rm = _dedup_exact_rows(rows, non_id_cols)
            if cand_rm > 0:
                dedup_rows, n_dedup_removed = cand_rows, cand_rm
                dedup_basis = "non_id_measurement_replicates"
    raw_sens_by_key = {s["key"]: s for s in sensitivity}
    sensitivity_matrix: List[Dict[str, Any]] = []

    for gc in gc_results[:5]:
        if gc.get("status") != "ok":
            continue
        gcol, vcol = gc["group_col"], gc["value_col"]
        key = f"{vcol}_by_{gcol}"
        primary_sig = bool(gc["significant_at_alpha"])
        entry: Dict[str, Any] = {
            "type": "group_comparison",
            "key": key,
            "primary_test": gc["selected_primary_test"],
            "primary_p": gc["primary_p_value"],
            "primary_significant": primary_sig,
        }
        unstable_axes: List[str] = []

        if key in raw_sens_by_key:
            rs = raw_sens_by_key[key]
            entry["vs_raw"] = {
                "raw_p": rs["raw_p"],
                "raw_significant": rs["raw_significant"],
                "stable": rs["conclusion_stable"],
            }
            if not rs["conclusion_stable"]:
                unstable_axes.append("cleaning")

        no_out_rows, n_out_rm = _filter_iqr_outliers(rows, [vcol])
        if n_out_rm > 0 and len(no_out_rows) >= 6:
            gc_no = analyze_group_comparison(no_out_rows, gcol, vcol, alpha)
            if gc_no.get("status") == "ok":
                st_out = (bool(gc_no["significant_at_alpha"]) == primary_sig)
                entry["vs_no_outliers"] = {
                    "rows_removed": n_out_rm,
                    "test": gc_no["selected_primary_test"],
                    "p_value": gc_no["primary_p_value"],
                    "significant": gc_no["significant_at_alpha"],
                    "stable": st_out,
                }
                if not st_out:
                    unstable_axes.append("outliers")
        else:
            entry["vs_no_outliers"] = {"rows_removed": 0, "stable": True, "note": "No IQR outliers present."}

        if n_dedup_removed > 0 and len(dedup_rows) >= 6:
            gc_dd = analyze_group_comparison(dedup_rows, gcol, vcol, alpha)
            if gc_dd.get("status") == "ok":
                st_dd = (bool(gc_dd["significant_at_alpha"]) == primary_sig)
                entry["vs_deduplicated"] = {
                    "rows_removed": n_dedup_removed,
                    "dedup_basis": dedup_basis,
                    "test": gc_dd["selected_primary_test"],
                    "p_value": gc_dd["primary_p_value"],
                    "significant": gc_dd["significant_at_alpha"],
                    "stable": st_dd,
                }
                if not st_dd:
                    unstable_axes.append("duplicates")
        else:
            entry["vs_deduplicated"] = {"rows_removed": 0, "stable": True, "note": "No exact duplicates present."}

        entry["robustness_verdict"] = (
            "robust" if not unstable_axes else (f"sensitive_to_{unstable_axes[0]}" if len(unstable_axes) == 1 else "mixed_sensitivity")
        )
        sensitivity_matrix.append(entry)

    for reg in reg_results[:2]:
        if reg.get("status") != "ok":
            continue
        tgt = reg["target"]
        feats = reg["features"]
        key = f"ols_{tgt}"
        primary_sig = bool(reg["f_p_value"] < alpha)
        entry = {
            "type": "ols_regression",
            "key": key,
            "primary_r2": reg["r_squared"],
            "primary_f_p": reg["f_p_value"],
            "primary_significant": primary_sig,
        }
        unstable_axes = []
        no_out_rows, n_out_rm = _filter_iqr_outliers(rows, [tgt] + list(feats))
        if n_out_rm > 0 and len(no_out_rows) > len(feats) + 2:
            reg_no = analyze_ols_regression(no_out_rows, tgt, feats, alpha)
            if reg_no.get("status") == "ok":
                r2_delta = round(reg_no["r_squared"] - reg["r_squared"], 6)
                st_out = (bool(reg_no["f_p_value"] < alpha) == primary_sig) and (abs(r2_delta) <= 0.15)
                entry["vs_no_outliers"] = {
                    "rows_removed": n_out_rm,
                    "r_squared": reg_no["r_squared"],
                    "r2_delta": r2_delta,
                    "f_p_value": reg_no["f_p_value"],
                    "stable": st_out,
                }
                if not st_out:
                    unstable_axes.append("outliers")
        else:
            entry["vs_no_outliers"] = {"rows_removed": 0, "stable": True, "note": "No IQR outliers present."}

        if n_dedup_removed > 0 and len(dedup_rows) > len(feats) + 2:
            reg_dd = analyze_ols_regression(dedup_rows, tgt, feats, alpha)
            if reg_dd.get("status") == "ok":
                r2_delta = round(reg_dd["r_squared"] - reg["r_squared"], 6)
                st_dd = (bool(reg_dd["f_p_value"] < alpha) == primary_sig) and (abs(r2_delta) <= 0.10)
                entry["vs_deduplicated"] = {
                    "rows_removed": n_dedup_removed,
                    "dedup_basis": dedup_basis,
                    "r_squared": reg_dd["r_squared"],
                    "r2_delta": r2_delta,
                    "f_p_value": reg_dd["f_p_value"],
                    "stable": st_dd,
                }
                if not st_dd:
                    unstable_axes.append("duplicates")
        else:
            entry["vs_deduplicated"] = {"rows_removed": 0, "stable": True, "note": "No exact duplicates present."}

        entry["robustness_verdict"] = (
            "robust" if not unstable_axes else (f"sensitive_to_{unstable_axes[0]}" if len(unstable_axes) == 1 else "mixed_sensitivity")
        )
        sensitivity_matrix.append(entry)

    verdicts = [e["robustness_verdict"] for e in sensitivity_matrix]
    if not verdicts:
        overall_robustness = "not_applicable"
    elif all(v == "robust" for v in verdicts):
        overall_robustness = "robust"
    else:
        non_rob = sorted(set(v for v in verdicts if v != "robust"))
        overall_robustness = non_rob[0] if len(non_rob) == 1 else "mixed_sensitivity"

    return {
        "stage": "stage3_stats",
        "generated_at": utc_now_iso(),
        "math_backend": "scipy" if _HAS_SCIPY else "stdlib_exact",
        "source_path": loaded["source_path"],
        "source_sha256": loaded["sha256"],
        "row_count": len(rows),
        "column_count": len(cols),
        "alpha": alpha,
        "plan_used": plan,
        "overall_descriptives": overall_desc,
        "group_comparisons": gc_results,
        "correlations": corr_results,
        "regressions": reg_results,
        "categorical_tests": cat_results,
        "sensitivity_checks": sensitivity,
        "sensitivity_matrix": sensitivity_matrix,
        "overall_robustness_verdict": overall_robustness,
        "warnings": warnings,
        "exceptions": exceptions,
    }


def merge_analysis_plans(
    base_plan: Dict[str, Any],
    patch_plan: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Incrementally merge a compact user patch_plan (<1 KB) onto an inferred default plan,
    placing user-requested analyses first while preserving non-duplicate defaults.
    """
    merged: Dict[str, Any] = {
        "alpha": float(patch_plan.get("alpha", base_plan.get("alpha", 0.05))),
        "group_comparisons": [],
        "correlations": [],
        "regressions": [],
        "categorical_tests": [],
    }

    seen_gc = set()
    for src in (patch_plan.get("group_comparisons") or [], base_plan.get("group_comparisons") or []):
        for item in src:
            if not isinstance(item, dict):
                continue
            key = (str(item.get("group_col") or ""), str(item.get("value_col") or ""))
            if key[0] and key[1] and key not in seen_gc:
                seen_gc.add(key)
                merged["group_comparisons"].append(dict(item))

    seen_corr = set()
    for src in (patch_plan.get("correlations") or [], base_plan.get("correlations") or []):
        for item in src:
            if not isinstance(item, dict):
                continue
            cx, cy = str(item.get("col_x") or ""), str(item.get("col_y") or "")
            key = tuple(sorted((cx, cy)))
            if cx and cy and key not in seen_corr:
                seen_corr.add(key)
                merged["correlations"].append(dict(item))

    seen_reg = set()
    for src in (patch_plan.get("regressions") or [], base_plan.get("regressions") or []):
        for item in src:
            if not isinstance(item, dict):
                continue
            tgt = str(item.get("target") or "")
            feats = tuple(sorted(str(f) for f in (item.get("features") or [])))
            key = (tgt, feats)
            if tgt and feats and key not in seen_reg:
                seen_reg.add(key)
                merged["regressions"].append(dict(item))

    seen_cat = set()
    for src in (patch_plan.get("categorical_tests") or [], base_plan.get("categorical_tests") or []):
        for item in src:
            if not isinstance(item, dict):
                continue
            ca, cb = str(item.get("col_a") or ""), str(item.get("col_b") or "")
            key = tuple(sorted((ca, cb)))
            if ca and cb and key not in seen_cat:
                seen_cat.add(key)
                merged["categorical_tests"].append(dict(item))

    return merged


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 3: Assumption-gated statistical testing and canonical metrics_ledger.json generation."
    )
    parser.add_argument("--input", required=True, help="Cleaned dataset path (CSV/TSV/JSON/SQLite or db::table)")
    parser.add_argument("--raw-input", default=None, help="Optional raw dataset path for raw-vs-cleaned sensitivity checks")
    parser.add_argument("--plan", default=None, help="Optional analysis_plan.json (set merge_with_defaults:true for incremental merge)")
    parser.add_argument("--plan-patch", default=None, help="Optional compact incremental plan patch JSON merged onto auto-inferred defaults")
    parser.add_argument("--manifest", default=None, help="Optional Stage 0 stage0_manifest.json for task.md keyword guidance")
    parser.add_argument("--cleaning-audit", default=None, help="Optional stage2_cleaning_audit.json to include cleaning metrics in ledger")
    parser.add_argument("--out-stats", required=True, help="Output JSON path for stage3_stats.json")
    parser.add_argument("--out-ledger", required=True, help="Output JSON path for metrics_ledger.json")
    args = parser.parse_args(argv)

    def _load(spec: str) -> Dict[str, Any]:
        if "::" in spec:
            p, t = spec.split("::", 1)
            return load_tabular_file(p, sheet_or_table=t)
        return load_tabular_file(spec)

    loaded = _load(args.input)
    raw_loaded = _load(args.raw_input) if args.raw_input else None

    task_hints = None
    if args.manifest and Path(args.manifest).exists():
        m_obj = read_json(args.manifest)
        t_paths = list(m_obj.get("task_md_paths") or []) + list(m_obj.get("workorder_files") or [])
        if t_paths:
            task_hints = parse_task_md_hints(t_paths)

    if args.plan and Path(args.plan).exists():
        user_plan = read_json(args.plan)
        if isinstance(user_plan, dict) and user_plan.get("merge_with_defaults"):
            default_plan = infer_default_plan(loaded["columns"], loaded["rows"], task_hints=task_hints)
            plan = merge_analysis_plans(default_plan, user_plan)
        else:
            plan = user_plan
    else:
        plan = infer_default_plan(loaded["columns"], loaded["rows"], task_hints=task_hints)

    if args.plan_patch and Path(args.plan_patch).exists():
        patch_obj = read_json(args.plan_patch)
        if isinstance(patch_obj, dict):
            plan = merge_analysis_plans(plan, patch_obj)

    cleaning_audit = read_json(args.cleaning_audit) if (args.cleaning_audit and Path(args.cleaning_audit).exists()) else None
    report = run_stats_suite(loaded, plan, raw_loaded=raw_loaded, cleaning_audit=cleaning_audit)
    if task_hints:
        report["task_hints"] = task_hints
    ledger = build_metrics_ledger(report, cleaning_audit=cleaning_audit)

    write_json(args.out_stats, report)
    write_json(args.out_ledger, ledger)

    print(
        f"[stage3_stats] backend={report['math_backend']} rows={report['row_count']} "
        f"group_tests={len(report['group_comparisons'])} corrs={len(report['correlations'])} "
        f"ols={len(report['regressions'])} sensitivity={len(report['sensitivity_checks'])} "
        f"robustness={report['overall_robustness_verdict']} "
        f"ledger_metrics={ledger['metric_count']} exceptions={len(report['exceptions'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
