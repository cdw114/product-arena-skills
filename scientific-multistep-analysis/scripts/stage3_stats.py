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
import warnings as _py_warnings
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    DEFAULT_MISSING_TOKENS,
    disambiguate_key_map,
    format_p_value,
    is_missing_value,
    load_tabular_file,
    normalize_col_name,
    parse_task_md_hints,
    portable_source_label,
    read_json,
    try_parse_float,
    utc_now_iso,
    write_json,
)
from stage1_profile import percentile_linear

try:
    import numpy as _np  # type: ignore
    _HAS_NUMPY = True
except Exception:
    _np = None
    _HAS_NUMPY = False

try:
    from scipy import stats as _scipy_stats  # type: ignore
    from scipy.integrate import quad as _scipy_quad  # type: ignore
    _HAS_SCIPY = True
except Exception:
    _scipy_stats = None
    _scipy_quad = None
    _HAS_SCIPY = False


def _has_studentized_range() -> bool:
    return bool(_HAS_SCIPY and _scipy_stats is not None and hasattr(_scipy_stats, "studentized_range"))


def _studentized_range_sf_accurate(
    q: float,
    k: int,
    df: float,
) -> Tuple[Optional[float], str, Optional[float], str]:
    """
    Evaluate Studentized range survival function P(Q_{k,df} >= q) without 1-CDF precision collapse.
    Returns (p_value, tail_status, p_upper_bound, tail_method) where tail_status is one of:
      - 'exact': mathematically exact value
      - 'upper_bound': verified conservative union bound over k*(k-1)/2 pairs when 2D quadrature hits floor
      - 'underflow_bound': true probability is strictly below IEEE-754 float64 range (< 1e-300)
      - 'indeterminate': invalid df/q or numerical failure
    """
    if not _has_studentized_range():
        return None, "indeterminate", None, "studentized_range_unavailable"
    if k < 2 or not math.isfinite(df) or df <= 0.0 or math.isnan(q):
        return None, "indeterminate", None, "invalid_parameters"
    if q <= 0.0:
        return 1.0, "exact", None, "q_nonpositive"
    if math.isinf(q):
        return 0.0, "underflow_bound", 1e-300, "infinite_q"

    if k == 2:
        p2 = float(2.0 * _scipy_stats.t.sf(q / math.sqrt(2.0), df))
        if not math.isfinite(p2):
            return None, "indeterminate", None, "k2_t_sf_nan"
        if p2 > 0.0:
            return min(1.0, p2), "exact", None, "exact_k2_student_t"
        return 0.0, "underflow_bound", 1e-300, "exact_k2_underflow_lt_1e-300"

    try:
        sf_raw = float(_scipy_stats.studentized_range.sf(q, k, df))
    except Exception:
        sf_raw = float("nan")

    if math.isfinite(sf_raw) and sf_raw > 1e-10:
        return min(1.0, sf_raw), "exact", None, "scipy_studentized_range_sf"

    # Extreme tail for k == 3: exact 1D polar angle integral after analytic chi2(df) scale marginalization
    if k == 3 and _scipy_quad is not None:
        m0 = -0.5 * df * math.log1p((q * q) / (2.0 * df))
        if m0 < -705.0:
            return 0.0, "underflow_bound", 1e-300, "exact_k3_polar_integral_underflow_lt_1e-300"
        try:
            def _scaled_tail(theta: float) -> float:
                c = math.cos(theta)
                log_term = -0.5 * df * math.log1p((q * q) / (2.0 * df * c * c))
                return math.exp(log_term - m0)

            scaled_int, _ = _scipy_quad(_scaled_tail, 0.0, math.pi / 6.0, epsabs=1e-13, epsrel=1e-11)
            p3 = (6.0 / math.pi) * math.exp(m0) * float(scaled_int)
            if math.isfinite(p3) and p3 > 0.0:
                return min(1.0, p3), "exact", None, "exact_k3_polar_angle_integral"
            if p3 == 0.0:
                return 0.0, "underflow_bound", 1e-300, "exact_k3_polar_integral_underflow_lt_1e-300"
        except Exception:
            pass

    # General k >= 4 (or k == 3 fallback if quad failed): bracket via exact pairwise Student-t survival
    try:
        p_pair = float(2.0 * _scipy_stats.t.sf(q / math.sqrt(2.0), df))
    except Exception:
        p_pair = float("nan")
    if not math.isfinite(p_pair):
        return None, "indeterminate", None, "tail_evaluation_failed"
    n_pairs = 0.5 * k * (k - 1)
    ub = min(1.0, n_pairs * p_pair)
    if p_pair == 0.0 or ub == 0.0:
        return 0.0, "underflow_bound", 1e-300, "studentized_range_union_underflow_lt_1e-300"
    if math.isfinite(sf_raw) and sf_raw > 1e-12 and (p_pair * 0.99 <= sf_raw <= ub * 1.01):
        return min(1.0, sf_raw), "exact", None, "scipy_studentized_range_sf_verified"
    return ub, "upper_bound", ub, "studentized_range_union_upper_bound"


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
        "mean": float(mean),
        "sd": float(sd),
        "sem": float(sem),
        "ci95_low": float(ci_low),
        "ci95_high": float(ci_high),
        "median": float(med) if med is not None else None,
        "q25": float(q25) if q25 is not None else None,
        "q75": float(q75) if q75 is not None else None,
        "iqr": float(iqr),
        "min": float(sv[0]),
        "max": float(sv[-1]),
        "skewness": float(skew) if skew is not None else None,
        "excess_kurtosis": float(kurt) if kurt is not None else None,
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
        with _py_warnings.catch_warnings():
            _py_warnings.simplefilter("ignore", RuntimeWarning)
            stat, p = _scipy_stats.levene(*valid, center="median")
        stat_f = float(stat)
        p_f = float(p)
        if math.isnan(stat_f):
            return {"method": "brown_forsythe", "status": "zero_dispersion", "passed": True, "statistic": 0.0, "p_value": 1.0}
        if math.isinf(stat_f):
            return {"method": "brown_forsythe", "status": "zero_within_dispersion", "passed": False, "statistic": None, "p_value": 0.0}
        return {
            "method": "brown_forsythe",
            "status": "ok",
            "statistic": round(stat_f, 6),
            "df1": k - 1,
            "df2": n_total - k,
            "p_value": p_f,
            "passed": bool(p_f >= alpha),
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
    hedges_g_ci95 = [float(hedges_g - 1.959964 * se_g), float(hedges_g + 1.959964 * se_g)]

    return {
        "status": "ok",
        "mean_diff": float(diff),
        "student_t": {
            "statistic": float(t_s) if math.isfinite(t_s) else None,
            "df": df_s,
            "p_value": p_s,
            "ci95_diff": ci_s,
        },
        "welch_t": {
            "statistic": float(t_w) if math.isfinite(t_w) else None,
            "df": float(df_w),
            "p_value": p_w,
            "ci95_diff": ci_w,
        },
        "mann_whitney_u": {
            "statistic_u1": float(u_stat),
            "p_value": p_mw,
            "rank_biserial_r": float(rank_biserial),
        },
        "effect_sizes": {
            "cohens_d": float(cohens_d),
            "hedges_g": float(hedges_g),
            "hedges_g_ci95": hedges_g_ci95,
            "rank_biserial_r": float(rank_biserial),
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
            "statistic": float(f_welch),
            "df1": k - 1,
            "df2": float(df2_welch),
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
        "group_key_map": disambiguate_key_map(group_names),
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
    use_q_dist = _has_studentized_range()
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
        posthoc_family = "games_howell" if use_q_dist else "pairwise_welch_t_holm"
    else:
        out["selected_primary_test"] = "one_way_anova"
        out["primary_statistic"] = omni["one_way_anova"]["statistic"]
        out["primary_p_value"] = omni["one_way_anova"]["p_value"]
        out["primary_effect_size"] = {"name": "omega_squared", "value": omni["one_way_anova"]["omega_squared"]}
        out["selection_rationale"] = (
            "Selected classic One-Way ANOVA because all groups passed normality and Brown-Forsythe variance homogeneity."
        )
        posthoc_family = "tukey_hsd" if use_q_dist else "pairwise_student_t_holm"

    out["significant_at_alpha"] = bool(out["primary_p_value"] < alpha)

    # Precompute pooled statistics for Dunn or Tukey HSD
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

    k_g = len(valid_names)
    n_tot_g = sum(len(grouped[g]) for g in valid_names)
    df_within = n_tot_g - k_g
    ss_within_pool = sum(
        sum((x - (sum(grouped[g]) / len(grouped[g]))) ** 2 for x in grouped[g])
        for g in valid_names
    )
    ms_within_pool = ss_within_pool / df_within if df_within > 0 else 0.0

    # Pairwise post-hoc comparisons (true Tukey HSD / Games-Howell via studentized range when scipy available;
    # honest Holm/BH-FDR pairwise fallback when pure stdlib)
    pairs = list(itertools.combinations(valid_names, 2))
    pair_results = []
    raw_ps = []
    for g1, g2 in pairs:
        v_g1, v_g2 = grouped[g1], grouped[g2]
        n1, n2 = len(v_g1), len(v_g2)
        m1, m2 = sum(v_g1) / n1, sum(v_g2) / n2
        diff = m1 - m2
        pt = two_sample_tests(v_g1, v_g2, alpha)
        extra_p: Dict[str, Any] = {}
        if posthoc_family == "dunn":
            se_dunn = math.sqrt(max(0.0, dunn_var_factor * (1.0 / n1 + 1.0 / n2)))
            z_dunn = (dunn_mean_ranks[g1] - dunn_mean_ranks[g2]) / se_dunn if se_dunn > 0 else 0.0
            raw_p = norm_sf_two_tailed(z_dunn)
            stat_v = round(z_dunn, 6)
            eff_name = "rank_biserial_r"
            eff_val = pt["mann_whitney_u"]["rank_biserial_r"]
            ci95_diff = pt["welch_t"]["ci95_diff"]
            eff_ci95 = None
        elif posthoc_family == "tukey_hsd":
            se_tk = math.sqrt(ms_within_pool * 0.5 * (1.0 / n1 + 1.0 / n2)) if ms_within_pool > 0.0 else 0.0
            se_pool_t = math.sqrt(ms_within_pool * (1.0 / n1 + 1.0 / n2)) if ms_within_pool > 0.0 else 0.0
            if se_tk > 0.0 and df_within > 0:
                q_stat = abs(diff) / se_tk
                p_tukey, tk_status, tk_ub, tk_method = _studentized_range_sf_accurate(q_stat, k_g, float(df_within))
                q_crit = float(_scipy_stats.studentized_range.isf(alpha, k_g, df_within))
                ci95_diff = [float(diff - q_crit * se_tk), float(diff + q_crit * se_tk)]
                stat_v = float(q_stat)
                raw_p = t_sf_two_tailed(diff / se_pool_t, df_within)
            else:
                q_stat = 0.0 if diff == 0.0 else float("inf")
                p_tukey = 1.0 if diff == 0.0 else 0.0
                tk_status = "exact" if diff == 0.0 else "underflow_bound"
                tk_ub = None if diff == 0.0 else 1e-300
                tk_method = "degenerate_zero_se"
                ci95_diff = [float(diff), float(diff)]
                stat_v = 0.0 if diff == 0.0 else None
                raw_p = p_tukey
            extra_p["p_tukey"] = p_tukey
            extra_p["p_adj"] = p_tukey
            extra_p["p_tail_status"] = tk_status
            extra_p["p_tail_method"] = tk_method
            if tk_ub is not None:
                extra_p["p_upper_bound"] = tk_ub
            eff_name = "hedges_g"
            eff_val = pt["effect_sizes"]["hedges_g"]
            eff_ci95 = pt["effect_sizes"].get("hedges_g_ci95")
        elif posthoc_family == "games_howell":
            var1 = sum((x - m1) ** 2 for x in v_g1) / (n1 - 1)
            var2 = sum((x - m2) ** 2 for x in v_g2) / (n2 - 1)
            se_w2 = var1 / n1 + var2 / n2
            se_w = math.sqrt(se_w2) if se_w2 > 0.0 else 0.0
            df_w = float(pt["welch_t"]["df"])
            if se_w > 0.0 and df_w > 0.0:
                t_w = abs(diff) / se_w
                q_gh = math.sqrt(2.0) * t_w
                p_gh, gh_status, gh_ub, gh_method = _studentized_range_sf_accurate(q_gh, k_g, df_w)
                q_crit = float(_scipy_stats.studentized_range.isf(alpha, k_g, df_w))
                se_gh = se_w / math.sqrt(2.0)
                ci95_diff = [float(diff - q_crit * se_gh), float(diff + q_crit * se_gh)]
                stat_v = float(q_gh)
                raw_p = pt["welch_t"]["p_value"]
            else:
                p_gh = 1.0 if diff == 0.0 else 0.0
                gh_status = "exact" if diff == 0.0 else "underflow_bound"
                gh_ub = None if diff == 0.0 else 1e-300
                gh_method = "degenerate_zero_se"
                ci95_diff = [float(diff), float(diff)]
                stat_v = 0.0 if diff == 0.0 else None
                raw_p = p_gh
            extra_p["p_games_howell"] = p_gh
            extra_p["p_adj"] = p_gh
            extra_p["p_tail_status"] = gh_status
            extra_p["p_tail_method"] = gh_method
            if gh_ub is not None:
                extra_p["p_upper_bound"] = gh_ub
            eff_name = "hedges_g"
            eff_val = pt["effect_sizes"]["hedges_g"]
            eff_ci95 = pt["effect_sizes"].get("hedges_g_ci95")
        elif posthoc_family == "pairwise_student_t_holm":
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
            **extra_p,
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
        if "p_adj" not in item:
            item["p_adj"] = hp
            item["p_tail_status"] = "underflow_bound" if hp == 0.0 else "exact"
        p_adj_cur = item.get("p_adj")
        item["significant_posthoc"] = bool(p_adj_cur < alpha) if isinstance(p_adj_cur, (int, float)) else None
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
    """Gauss-Jordan matrix inversion with partial pivoting and relative tolerance; returns None if singular."""
    n = len(mat)
    if n == 0:
        return []
    max_entry = max((abs(float(v)) for row in mat for v in row), default=0.0)
    if max_entry == 0.0:
        return None
    tol = max_entry * 1e-12
    aug = [list(map(float, row)) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(mat)]
    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(aug[r][col]))
        pivot_val = aug[pivot_row][col]
        if abs(pivot_val) < tol:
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


def _solve_standardized_ols_qr_stdlib(
    z_rows: List[List[float]],
    y_vals: List[float],
    m_mat: List[List[float]],
) -> Optional[Tuple[List[float], List[float], List[float], List[float], List[List[float]]]]:
    """
    Pure-stdlib column-standardized OLS via 2-pass Modified Gram-Schmidt QR on Z (n x p).
    Returns (betas, y_hat, h_vals, xtx_inv_diag, A_X) where A_X (p x n) = (X^T X)^-1 X^T,
    or None if design matrix is rank-deficient.
    """
    n = len(z_rows)
    p = len(z_rows[0])
    # Transpose to columns for fast MGS2
    q_cols: List[List[float]] = [[z_rows[i][j] for i in range(n)] for j in range(p)]
    r_mat: List[List[float]] = [[0.0] * p for _ in range(p)]

    for j in range(p):
        v = list(q_cols[j])
        orig_norm = math.sqrt(sum(x * x for x in v))
        if orig_norm == 0.0:
            return None
        # Two-pass Modified Gram-Schmidt for full near-machine-precision orthogonality
        for _ in range(2):
            for k in range(j):
                qk = q_cols[k]
                dot = sum(qk[i] * v[i] for i in range(n))
                r_mat[k][j] += dot
                if dot != 0.0:
                    for i in range(n):
                        v[i] -= dot * qk[i]
        r_jj = math.sqrt(sum(x * x for x in v))
        if r_jj <= orig_norm * 1e-10:
            return None
        r_mat[j][j] = r_jj
        inv_r = 1.0 / r_jj
        q_cols[j] = [x * inv_r for x in v]

    # q_ty = Q^T y
    q_ty = [sum(q_cols[j][i] * y_vals[i] for i in range(n)) for j in range(p)]

    # Back-substitute R * gamma = q_ty
    gamma = [0.0] * p
    for j in range(p - 1, -1, -1):
        s = q_ty[j] - sum(r_mat[j][k] * gamma[k] for k in range(j + 1, p))
        gamma[j] = s / r_mat[j][j]

    # Back-substitute R * R_inv = I_p (R_inv is upper triangular)
    r_inv = [[0.0] * p for _ in range(p)]
    for col in range(p):
        r_inv[col][col] = 1.0 / r_mat[col][col]
        for row in range(col - 1, -1, -1):
            s = -sum(r_mat[row][k] * r_inv[k][col] for k in range(row + 1, col + 1))
            r_inv[row][col] = s / r_mat[row][row]

    # Back-transform to original coordinates: betas = M @ gamma, MR = M @ R_inv
    betas = [sum(m_mat[i][k] * gamma[k] for k in range(p)) for i in range(p)]
    mr = [[sum(m_mat[i][k] * r_inv[k][j] for k in range(p)) for j in range(p)] for i in range(p)]
    xtx_inv_diag = [sum(mr[i][k] * mr[i][k] for k in range(p)) for i in range(p)]
    y_hat = [sum(q_cols[j][i] * q_ty[j] for j in range(p)) for i in range(n)]
    h_vals = [sum(q_cols[j][i] * q_cols[j][i] for j in range(p)) for i in range(n)]
    # A_X (p x n) = MR @ Q^T
    a_x = [[sum(mr[j][k] * q_cols[k][i] for k in range(p)) for i in range(n)] for j in range(p)]
    return betas, y_hat, h_vals, xtx_inv_diag, a_x


def analyze_ols_regression(
    rows: Sequence[Dict[str, Any]],
    target_col: str,
    feature_cols: Sequence[str],
    alpha: float = 0.05,
    model_id: Optional[str] = None,
    label: Optional[str] = None,
) -> Dict[str, Any]:
    """Multiple OLS linear regression with diagnostics (R^2, adj-R^2, AIC, BIC, F, RMSE, MAE, VIF, Cook's D).

    Automatically detects and excludes zero-variance (constant) predictors before
    building X^T X to avoid degenerate singular design matrices, recording every
    excluded column transparently in `excluded_constant_features`.
    """
    requested_features = list(feature_cols)
    excluded_constant_features: List[str] = []
    meta_id = {"model_id": model_id, **({"label": label} if label else {})}

    # Step 1: Screen out predictors that are constant (or have < 2 valid values)
    # on rows where target_col is valid.
    valid_target_rows: List[Tuple[int, float, Dict[str, Any]]] = []
    for row_idx, r in enumerate(rows):
        yv, yok = try_parse_float(r.get(target_col))
        if yok and yv is not None:
            valid_target_rows.append((row_idx, yv, r))

    active_features: List[str] = []
    for fc in requested_features:
        fvals: List[float] = []
        for _, _, r in valid_target_rows:
            fv, fok = try_parse_float(r.get(fc))
            if fok and fv is not None:
                fvals.append(fv)
        if len(fvals) < 2 or min(fvals) == max(fvals):
            excluded_constant_features.append(fc)
        else:
            active_features.append(fc)

    if not active_features:
        return {
            **meta_id,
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
    used_row_indices: List[int] = []
    while True:
        x_rows: List[List[float]] = []
        y_vals: List[float] = []
        used_row_indices = []
        for row_idx, yv, r in valid_target_rows:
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
                used_row_indices.append(row_idx)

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
                    **meta_id,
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
            **meta_id,
            "target": target_col,
            "requested_features": requested_features,
            "features": list(active_features),
            "excluded_constant_features": excluded_constant_features,
            "n": n,
            "status": "insufficient_sample_size",
            "note": f"Need n > p + 1 ({p + 1}) complete observations; got {n}.",
        }

    # Internally center & z-scale predictors for numerical stability on small-scale (<=1e-8)
    # and uncentered polynomial predictors (e.g. year + year^2 + year^3).
    mus = [0.0]
    scales = [1.0]
    for j in range(1, p):
        col_j = [row[j] for row in x_rows]
        mu_j = sum(col_j) / n
        ss_j = sum((v - mu_j) ** 2 for v in col_j)
        s_j = math.sqrt(ss_j / n)
        if s_j <= 0.0:
            return {
                **meta_id,
                "target": target_col,
                "requested_features": requested_features,
                "features": list(active_features),
                "excluded_constant_features": excluded_constant_features,
                "n": n,
                "status": "singular_design_matrix",
                "note": "Zero predictor scale encountered after complete-case filtering.",
            }
        mus.append(mu_j)
        scales.append(s_j)

    z_rows = [[1.0] + [(row[j] - mus[j]) / scales[j] for j in range(1, p)] for row in x_rows]
    # Back-transformation matrix M (p x p) such that X @ M = Z, beta = M @ gamma, (X^T X)^-1 = M (Z^T Z)^-1 M^T
    m_mat = [[0.0] * p for _ in range(p)]
    m_mat[0][0] = 1.0
    for j in range(1, p):
        m_mat[0][j] = -mus[j] / scales[j]
        m_mat[j][j] = 1.0 / scales[j]

    solved_ok = False
    betas: List[float] = []
    y_hat: List[float] = []
    h_vals: List[float] = []
    xtx_inv_diag: List[float] = []
    a_x_rows: List[List[float]] = []

    if _HAS_NUMPY and _np is not None:
        z_arr = _np.asarray(z_rows, dtype=float)
        y_arr = _np.asarray(y_vals, dtype=float)
        m_arr = _np.asarray(m_mat, dtype=float)
        u_mat, s_vec, vt_mat = _np.linalg.svd(z_arr, full_matrices=False)
        rel_tol = max(n, p) * 2.220446049250313e-16 * float(s_vec[0]) * 100.0 if len(s_vec) > 0 else 0.0
        if len(s_vec) == p and float(s_vec[0]) > 0.0 and float(s_vec[-1]) > rel_tol:
            uty = u_mat.T @ y_arr
            gamma_arr = vt_mat.T @ (uty / s_vec)
            beta_arr = m_arr @ gamma_arr
            yhat_arr = u_mat @ uty
            h_arr = _np.sum(u_mat * u_mat, axis=1)
            # A_X = M @ Vt.T @ diag(1/S) @ U.T  (p x n)
            m_v_inv_s = (m_arr @ vt_mat.T) / s_vec[None, :]
            xtx_inv_diag = [float(v) for v in _np.sum(m_v_inv_s * m_v_inv_s, axis=1)]
            a_x_arr = m_v_inv_s @ u_mat.T
            betas = [float(v) for v in beta_arr]
            y_hat = [float(v) for v in yhat_arr]
            h_vals = [float(v) for v in h_arr]
            a_x_rows = [[float(v) for v in row] for row in a_x_arr]
            solved_ok = True
    else:
        qr_res = _solve_standardized_ols_qr_stdlib(z_rows, y_vals, m_mat)
        if qr_res is not None:
            betas, y_hat, h_vals, xtx_inv_diag, a_x_rows = qr_res
            solved_ok = True

    if not solved_ok:
        return {
            **meta_id,
            "target": target_col,
            "requested_features": requested_features,
            "features": list(active_features),
            "excluded_constant_features": excluded_constant_features,
            "n": n,
            "status": "singular_design_matrix",
            "note": "Design matrix X^T X is singular (exact linear dependence among remaining predictors).",
        }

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

    # HC3 heteroscedasticity-robust sandwich variances & Cook's distance directly from A_X and h_ii
    w_hc3_list: List[Optional[float]] = []
    unit_leverage_rows: List[int] = []
    high_influence = 0
    max_cooks_d: Optional[float] = 0.0
    cooks_thresh = 4.0 / n
    for obs_idx, (h_ii, e) in enumerate(zip(h_vals, resids)):
        denom = (1.0 - h_ii) ** 2
        if denom > 1e-12:
            w_hc3_list.append((e * e) / denom)
            if mse > 0:
                d_i = (e * e / (p * mse)) * (h_ii / denom)
                if max_cooks_d is not None and d_i > max_cooks_d:
                    max_cooks_d = d_i
                if d_i > cooks_thresh:
                    high_influence += 1
        else:
            unit_leverage_rows.append(used_row_indices[obs_idx])
            w_hc3_list.append(None)

    has_unit_leverage = len(unit_leverage_rows) > 0
    if has_unit_leverage:
        max_cooks_d = None

    v_hc3_diag: List[Optional[float]] = []
    for j in range(p):
        if any(w_hc3_list[i] is None and abs(a_x_rows[j][i]) > 1e-12 for i in range(n)):
            v_hc3_diag.append(None)
        else:
            v_hc3_diag.append(
                sum(
                    (w_hc3_list[i] or 0.0) * a_x_rows[j][i] * a_x_rows[j][i]
                    for i in range(n)
                    if w_hc3_list[i] is not None
                )
            )

    # Predictor & response SDs for standardized regression coefficients (beta_std)
    y_sd = math.sqrt(ss_tot / (n - 1)) if (n > 1 and ss_tot > 0) else 0.0
    x_sds = [0.0] + [scales[j] * math.sqrt(n / (n - 1)) if n > 1 else 0.0 for j in range(1, p)]

    names = ["(intercept)"] + list(active_features)
    coef_table = []
    for i, nm in enumerate(names):
        var_b = mse * xtx_inv_diag[i]
        se_b = math.sqrt(max(0.0, var_b))
        t_b = betas[i] / se_b if se_b > 0 else 0.0
        p_b = t_sf_two_tailed(t_b, df_res) if se_b > 0 else 1.0
        vh = v_hc3_diag[i]
        if vh is None:
            se_hc3: Optional[float] = None
            t_hc3: Optional[float] = None
            p_hc3: Optional[float] = None
            ci_hc3_lo: Optional[float] = None
            ci_hc3_hi: Optional[float] = None
        else:
            se_hc3 = float(math.sqrt(max(0.0, vh)))
            t_hc3 = float(betas[i] / se_hc3) if se_hc3 > 0 else 0.0
            p_hc3 = t_sf_two_tailed(t_hc3, df_res) if se_hc3 > 0 else 1.0
            ci_hc3_lo = float(betas[i] - tc * se_hc3)
            ci_hc3_hi = float(betas[i] + tc * se_hc3)
        std_beta = float(betas[i] * (x_sds[i] / y_sd)) if (i > 0 and y_sd > 0) else None
        cf_row: Dict[str, Any] = {
            "term": nm,
            "estimate": float(betas[i]),
            "standardized_beta": std_beta,
            "std_error": float(se_b),
            "t_stat": float(t_b),
            "p_value": p_b,
            "ci95_low": float(betas[i] - tc * se_b),
            "ci95_high": float(betas[i] + tc * se_b),
            "se_hc3": se_hc3,
            "t_hc3": t_hc3,
            "p_hc3": p_hc3,
            "ci95_hc3_low": ci_hc3_lo,
            "ci95_hc3_high": ci_hc3_hi,
        }
        if vh is None:
            cf_row["hc3_status"] = "undefined_unit_leverage"
        coef_table.append(cf_row)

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

    # Gaussian log-likelihood, AIC, and BIC (k_params = p regression coefficients + residual variance)
    k_params = p + 1
    if ss_res > 0.0 and n > 0:
        sigma2_ml = ss_res / n
        log_lik = -0.5 * n * (math.log(2.0 * math.pi) + 1.0 + math.log(sigma2_ml))
        aic_val: Optional[float] = float(2.0 * k_params - 2.0 * log_lik)
        bic_val: Optional[float] = float(k_params * math.log(n) - 2.0 * log_lik)
        log_lik_r: Optional[float] = float(log_lik)
    else:
        aic_val = None
        bic_val = None
        log_lik_r = None

    row_alignment: Dict[str, Any] = {}
    if n <= 10000:
        row_alignment = {
            "row_indices": used_row_indices,
            "fitted_values": [float(v) for v in y_hat],
            "residuals": [float(e) for e in resids],
        }

    return {
        **meta_id,
        "status": "ok",
        "target": target_col,
        "requested_features": requested_features,
        "features": list(active_features),
        "excluded_constant_features": excluded_constant_features,
        "n": n,
        "r_squared": float(r2),
        "adj_r_squared": float(adj_r2),
        "rmse": float(rmse),
        "mae": float(mae),
        "aic": aic_val,
        "bic": bic_val,
        "log_likelihood": log_lik_r,
        "f_statistic": float(f_stat),
        "f_df1": df_reg,
        "f_df2": df_res,
        "f_p_value": f_p,
        "coefficients": coef_table,
        **row_alignment,
        "diagnostics": {
            "residual_normality": check_normality(resids, alpha),
            "cooks_d_threshold_4_over_n": float(cooks_thresh),
            "high_influence_count": high_influence,
            "max_cooks_d": float(max_cooks_d) if max_cooks_d is not None else None,
            "cooks_d_status": "undefined_unit_leverage" if has_unit_leverage else "ok",
            "hc3_status": "undefined_unit_leverage" if has_unit_leverage else "ok",
            **(
                {
                    "unit_leverage_row_indices": unit_leverage_rows[:50],
                    "hc3_note": (
                        f"HC3 robust SE and Cook's distance are undefined (not estimable) due to "
                        f"{len(unit_leverage_rows)} unit-leverage observation(s) with h_ii = 1; ordinary OLS estimates retained."
                    ),
                }
                if has_unit_leverage
                else {}
            ),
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

    # Identify primary continuous response column first so default group tests focus on outcomes, not covariate spam
    response_kw = ("strength", "yield", "response", "target", "outcome", "score", "efficiency", "fe_co", "mae", "error", "rate", "activity")
    primary_target = None
    for c in num_ordered:
        if any(k in c.lower() for k in response_kw):
            primary_target = c
            break
    if primary_target is None and numeric_cols:
        primary_target = num_ordered[0] if (num_ordered and normalize_col_name(num_ordered[0]) in hint_norms) else numeric_cols[-1]

    group_comparisons = []
    if cat_ordered and num_ordered:
        gcol = cat_ordered[0]
        # Put primary_target first, then up to 3 additional task-relevant numeric columns (cap at 4 to avoid covariate spam)
        gc_num_cands: List[str] = []
        if primary_target and primary_target in num_ordered:
            gc_num_cands.append(primary_target)
        for ncol in num_ordered:
            if ncol not in gc_num_cands and len(gc_num_cands) < 4:
                gc_num_cands.append(ncol)
        for ncol in gc_num_cands:
            group_comparisons.append({"group_col": gcol, "value_col": ncol})
        # Also compare the primary outcome across 1 additional semantic grouping column
        primary_num = gc_num_cands[0]
        extra_added = 0
        for alt_g in cat_ordered[1:]:
            if extra_added >= 1:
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
    if len(numeric_cols) >= 2 and primary_target is not None:
        feats = [c for c in numeric_cols if c != primary_target][:10]
        if feats:
            regressions.append({
                "model_id": "default_ols",
                "target": primary_target,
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


def _fmt_num(
    val: Any,
    digits: int = 4,
    is_p: bool = False,
    tail_status: Optional[str] = None,
    upper_bound: Optional[float] = None,
) -> str:
    if is_p:
        return format_p_value(val, digits=digits, tail_status=tail_status, upper_bound=upper_bound, include_prefix=False)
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


def _stats_col_key_map(stats_report: Dict[str, Any]) -> Dict[str, str]:
    existing = stats_report.get("col_key_map")
    if isinstance(existing, dict) and existing:
        return {str(k): str(v) for k, v in existing.items()}
    all_cols: List[str] = list((stats_report.get("overall_descriptives") or {}).keys())
    for gc in stats_report.get("group_comparisons", []):
        for k in ("group_col", "value_col"):
            if gc.get(k):
                all_cols.append(str(gc[k]))
    for c in stats_report.get("correlations", []):
        for k in ("col_x", "col_y"):
            if c.get(k):
                all_cols.append(str(c[k]))
    for r in stats_report.get("regressions", []):
        if r.get("target"):
            all_cols.append(str(r["target"]))
        for f in (r.get("features") or []):
            all_cols.append(str(f))
    return disambiguate_key_map(all_cols)


def build_metrics_ledger(
    stats_report: Dict[str, Any],
    cleaning_audit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Emit flat canonical metrics_ledger.json (single source of truth for charts & reports)."""
    metrics: Dict[str, Dict[str, Any]] = {}
    col_kmap = _stats_col_key_map(stats_report)

    def _ck(col: str) -> str:
        return col_kmap.get(col, normalize_col_name(col) or "col")

    def put(
        mid: str,
        value: Any,
        stage: str,
        source: str,
        n: Optional[int] = None,
        digits: int = 4,
        is_p: bool = False,
        tail_status: Optional[str] = None,
        upper_bound: Optional[float] = None,
    ) -> None:
        entry_m: Dict[str, Any] = {
            "id": mid,
            "value": value,
            "formatted": _fmt_num(value, digits, is_p=is_p, tail_status=tail_status, upper_bound=upper_bound),
            "stage": stage,
            "source": source,
            "n": n,
        }
        if tail_status and tail_status != "exact":
            entry_m["tail_status"] = tail_status
            if upper_bound is not None:
                entry_m["upper_bound"] = upper_bound
        metrics[mid] = entry_m

    src = portable_source_label(stats_report.get("source_path")) if stats_report.get("source_path") else ""
    put("dataset.analyzed_rows", stats_report.get("row_count"), "stage3_stats", src, stats_report.get("row_count"), 0)
    put("dataset.column_count", stats_report.get("column_count"), "stage3_stats", src, None, 0)

    if isinstance(cleaning_audit, dict):
        put("clean.raw_rows", cleaning_audit.get("raw_row_count"), "stage2_clean", src, cleaning_audit.get("raw_row_count"), 0)
        put("clean.clean_rows", cleaning_audit.get("clean_row_count"), "stage2_clean", src, cleaning_audit.get("clean_row_count"), 0)
        put("clean.dropped_rows", cleaning_audit.get("total_rows_dropped"), "stage2_clean", src, None, 0)
        put("clean.retention_pct", cleaning_audit.get("retention_pct"), "stage2_clean", src, None, 2)

    for col, desc in stats_report.get("overall_descriptives", {}).items():
        ck = _ck(col)
        n_c = desc.get("n")
        for field in ("n", "mean", "sd", "median", "iqr", "min", "max"):
            if field in desc:
                put(f"desc.{ck}.{field}", desc[field], "stage3_stats", col, n_c, 0 if field == "n" else 4)

    for gc in stats_report.get("group_comparisons", []):
        if gc.get("status") != "ok":
            continue
        gk = _ck(gc["group_col"])
        vk = _ck(gc["value_col"])
        prefix = f"group.{vk}_by_{gk}"
        src_gc = f"{gc['value_col']}~{gc['group_col']}"
        put(f"{prefix}.primary_test", gc["selected_primary_test"], "stage3_stats", src_gc)
        put(f"{prefix}.primary_stat", gc.get("primary_statistic"), "stage3_stats", src_gc, None, 4)
        put(f"{prefix}.primary_p", gc.get("primary_p_value"), "stage3_stats", src_gc, None, 4, is_p=True)
        eff = gc.get("primary_effect_size") or {}
        if eff:
            put(f"{prefix}.effect_name", eff.get("name"), "stage3_stats", src_gc)
            put(f"{prefix}.effect_value", eff.get("value"), "stage3_stats", src_gc, None, 4)
        assump = gc.get("assumptions") or {}
        bf = assump.get("variance_homogeneity") or {}
        if bf.get("statistic") is not None:
            put(f"{prefix}.bf_stat", bf.get("statistic"), "stage3_stats", src_gc, None, 4)
        if bf.get("p_value") is not None:
            put(f"{prefix}.bf_p", bf.get("p_value"), "stage3_stats", src_gc, None, 4, is_p=True)
        # Companion Welch statistic & p-value (useful for large-n parametric comparison)
        welch_obj = None
        if isinstance(gc.get("omnibus_tests"), dict):
            w_cand = gc["omnibus_tests"].get("welch_anova")
            if isinstance(w_cand, dict) and w_cand.get("status") == "ok":
                welch_obj = w_cand
        elif isinstance(gc.get("tests"), dict) and isinstance(gc["tests"].get("welch_t"), dict):
            welch_obj = gc["tests"]["welch_t"]
        if welch_obj and welch_obj.get("statistic") is not None:
            put(f"{prefix}.welch_stat", welch_obj.get("statistic"), "stage3_stats", src_gc, None, 4)
            put(f"{prefix}.welch_p", welch_obj.get("p_value"), "stage3_stats", src_gc, None, 4, is_p=True)
        g_descs = gc.get("group_descriptives") or {}
        g_kmap = gc.get("group_key_map") or disambiguate_key_map(sorted(g_descs.keys()))
        norm_by_g = assump.get("normality_by_group") or {}
        for gname, gdesc in g_descs.items():
            gn = g_kmap.get(gname, normalize_col_name(gname) or "grp")
            put(f"{prefix}.g_{gn}.n", gdesc.get("n"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 0)
            put(f"{prefix}.g_{gn}.mean", gdesc.get("mean"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 4)
            put(f"{prefix}.g_{gn}.sd", gdesc.get("sd"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 4)
            put(f"{prefix}.g_{gn}.median", gdesc.get("median"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 4)
            put(f"{prefix}.g_{gn}.iqr", gdesc.get("iqr"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 4)
            nk = norm_by_g.get(gname)
            if isinstance(nk, dict) and nk.get("p_value") is not None:
                put(f"{prefix}.g_{gn}.norm_p", nk.get("p_value"), "stage3_stats", f"{gc['group_col']}={gname}", gdesc.get("n"), 4, is_p=True)
        for pw in (gc.get("posthoc_pairwise") or [])[:15]:
            ga_k = g_kmap.get(pw["group_a"], normalize_col_name(pw["group_a"]) or "a")
            gb_k = g_kmap.get(pw["group_b"], normalize_col_name(pw["group_b"]) or "b")
            ph_pref = f"{prefix}.ph_{ga_k}_vs_{gb_k}"
            p_adj_v = pw.get("p_adj", pw.get("p_adj_holm"))
            put(
                f"{ph_pref}.p_adj",
                p_adj_v,
                "stage3_stats",
                f"{pw['group_a']} vs {pw['group_b']}",
                None,
                4,
                is_p=True,
                tail_status=pw.get("p_tail_status"),
                upper_bound=pw.get("p_upper_bound"),
            )
            if pw.get("p_adj_holm") is not None:
                put(f"{ph_pref}.p_holm", pw.get("p_adj_holm"), "stage3_stats", f"{pw['group_a']} vs {pw['group_b']}", None, 4, is_p=True)
            if pw.get("p_adj_bh_fdr") is not None:
                put(f"{ph_pref}.p_bh_fdr", pw.get("p_adj_bh_fdr"), "stage3_stats", f"{pw['group_a']} vs {pw['group_b']}", None, 4, is_p=True)

    for corr in stats_report.get("correlations", []):
        if corr.get("status") != "ok":
            continue
        xk = _ck(corr["col_x"])
        yk = _ck(corr["col_y"])
        prefix = f"corr.{xk}_vs_{yk}"
        src_c = f"{corr['col_x']} vs {corr['col_y']}"
        put(f"{prefix}.n", corr["n"], "stage3_stats", src_c, corr["n"], 0)
        put(f"{prefix}.pearson_r", corr["pearson_r"], "stage3_stats", src_c, corr["n"], 4)
        put(f"{prefix}.pearson_p", corr["pearson_p"], "stage3_stats", src_c, corr["n"], 4, is_p=True)
        put(f"{prefix}.spearman_rho", corr["spearman_rho"], "stage3_stats", src_c, corr["n"], 4)
        put(f"{prefix}.spearman_p", corr["spearman_p"], "stage3_stats", src_c, corr["n"], 4, is_p=True)

    seen_ols_targets = set()
    for r_idx, reg in enumerate(stats_report.get("regressions", [])):
        if reg.get("status") != "ok":
            continue
        tk = _ck(reg["target"])
        mid = normalize_col_name(str(reg.get("model_id") or f"m{r_idx + 1}"))
        # Always emit unique named-model ledger keys ols.{target}.{model_id}.*
        prefixes = [f"ols.{tk}.{mid}"]
        # Also emit backward-compatible ols.{target}.* for the primary (first) model on each target
        if tk not in seen_ols_targets:
            seen_ols_targets.add(tk)
            prefixes.insert(0, f"ols.{tk}")
        diag = reg.get("diagnostics") or {}
        vifs = diag.get("vif") or {}
        for prefix in prefixes:
            put(f"{prefix}.n", reg["n"], "stage3_stats", reg["target"], reg["n"], 0)
            put(f"{prefix}.r_squared", reg["r_squared"], "stage3_stats", reg["target"], reg["n"], 4)
            put(f"{prefix}.adj_r_squared", reg["adj_r_squared"], "stage3_stats", reg["target"], reg["n"], 4)
            put(f"{prefix}.rmse", reg["rmse"], "stage3_stats", reg["target"], reg["n"], 4)
            put(f"{prefix}.mae", reg["mae"], "stage3_stats", reg["target"], reg["n"], 4)
            if reg.get("aic") is not None:
                put(f"{prefix}.aic", reg["aic"], "stage3_stats", reg["target"], reg["n"], 2)
            if reg.get("bic") is not None:
                put(f"{prefix}.bic", reg["bic"], "stage3_stats", reg["target"], reg["n"], 2)
            put(f"{prefix}.f_stat", reg["f_statistic"], "stage3_stats", reg["target"], reg["n"], 4)
            put(f"{prefix}.f_p", reg["f_p_value"], "stage3_stats", reg["target"], reg["n"], 4, is_p=True)
            if diag.get("max_cooks_d") is not None:
                put(f"{prefix}.max_cooks_d", diag.get("max_cooks_d"), "stage3_stats", reg["target"], reg["n"], 4)
            if diag.get("high_influence_count") is not None:
                put(f"{prefix}.high_influence_count", diag.get("high_influence_count"), "stage3_stats", reg["target"], reg["n"], 0)
        # Per-term coefficient details on named model prefix (keeps ledger compact & avoids bloat on primary alias)
        named_pref = f"ols.{tk}.{mid}"
        for cf in (reg.get("coefficients") or []):
            term_raw = str(cf.get("term") or "")
            term_k = "intercept" if term_raw == "(intercept)" else _ck(term_raw)
            put(f"{named_pref}.coef.{term_k}.est", cf.get("estimate"), "stage3_stats", f"{reg['target']}~{term_raw}", reg["n"], 4)
            if cf.get("se_hc3") is not None:
                put(f"{named_pref}.coef.{term_k}.se_hc3", cf.get("se_hc3"), "stage3_stats", f"{reg['target']}~{term_raw}", reg["n"], 4)
            if cf.get("p_hc3") is not None:
                put(f"{named_pref}.coef.{term_k}.p_hc3", cf.get("p_hc3"), "stage3_stats", f"{reg['target']}~{term_raw}", reg["n"], 4, is_p=True)
            if term_raw in vifs and vifs[term_raw] is not None:
                put(f"{named_pref}.coef.{term_k}.vif", vifs[term_raw], "stage3_stats", f"{reg['target']}~{term_raw}", reg["n"], 2)

    for sens in stats_report.get("sensitivity_checks", []):
        sk = normalize_col_name(sens.get("key", "check"))
        put(f"sensitivity.{sk}.conclusion_stable", sens.get("conclusion_stable"), "stage3_stats", "raw_vs_clean")

    for sm in stats_report.get("sensitivity_matrix", []):
        smk = normalize_col_name(sm.get("key", "check"))
        v_raw_sm = sm.get("vs_raw")
        if isinstance(v_raw_sm, dict) and isinstance(v_raw_sm.get("stable"), bool):
            put(f"sensitivity.{smk}.raw_stable", v_raw_sm["stable"], "stage3_stats", "3way_sensitivity_matrix")
        v_out = sm.get("vs_no_outliers")
        if isinstance(v_out, dict) and "stable" in v_out:
            put(f"sensitivity.{smk}.no_out_stable", v_out["stable"], "stage3_stats", "3way_sensitivity_matrix")
        v_dd = sm.get("vs_deduplicated")
        if isinstance(v_dd, dict) and "stable" in v_dd:
            put(f"sensitivity.{smk}.dedup_stable", v_dd["stable"], "stage3_stats", "3way_sensitivity_matrix")

    lod_sens = stats_report.get("lod_sensitivity")
    if isinstance(lod_sens, dict):
        if lod_sens.get("n_substituted") is not None:
            put("sensitivity.lod_half.n_substituted", lod_sens.get("n_substituted"), "stage3_stats", "lod_sensitivity", None, 0)
        if lod_sens.get("status"):
            put("sensitivity.lod_half.status", lod_sens.get("status"), "stage3_stats", "lod_sensitivity")
        if lod_sens.get("evaluated"):
            put("sensitivity.lod_half.conclusion_stable", lod_sens.get("conclusion_stable"), "stage3_stats", "lod_sensitivity")
            if lod_sens.get("aic_rank_stable") is not None:
                put("sensitivity.lod_half.aic_rank_stable", lod_sens.get("aic_rank_stable"), "stage3_stats", "lod_sensitivity")
            if isinstance(lod_sens.get("ols_check"), dict):
                put("sensitivity.lod_half.ols_r_squared", lod_sens["ols_check"].get("lod_half_r_squared"), "stage3_stats", "lod_sensitivity", None, 4)
                put("sensitivity.lod_half.ols_r2_delta", lod_sens["ols_check"].get("r2_delta"), "stage3_stats", "lod_sensitivity", None, 6)
                if lod_sens["ols_check"].get("alternative_r_squared") is not None:
                    put("sensitivity.lod_alt.ols_r_squared", lod_sens["ols_check"].get("alternative_r_squared"), "stage3_stats", "lod_sensitivity", None, 4)
            for oc in (lod_sens.get("ols_checks") or []):
                if not isinstance(oc, dict):
                    continue
                omid = normalize_col_name(str(oc.get("model_id") or "m1"))
                lpref = f"sensitivity.lod.{omid}"
                put(f"{lpref}.null_n", oc.get("null_n"), "stage3_stats", "lod_sensitivity", None, 0)
                put(f"{lpref}.lod_half_n", oc.get("lod_half_n"), "stage3_stats", "lod_sensitivity", None, 0)
                put(f"{lpref}.null_r_squared", oc.get("null_r_squared"), "stage3_stats", "lod_sensitivity", None, 4)
                put(f"{lpref}.lod_half_r_squared", oc.get("lod_half_r_squared"), "stage3_stats", "lod_sensitivity", None, 4)
                put(f"{lpref}.r2_delta", oc.get("r2_delta"), "stage3_stats", "lod_sensitivity", None, 6)
                if oc.get("null_key_p_hc3") is not None:
                    put(f"{lpref}.null_key_p_hc3", oc.get("null_key_p_hc3"), "stage3_stats", "lod_sensitivity", None, 4, is_p=True)
                if oc.get("lod_half_key_p_hc3") is not None:
                    put(f"{lpref}.lod_half_key_p_hc3", oc.get("lod_half_key_p_hc3"), "stage3_stats", "lod_sensitivity", None, 4, is_p=True)
                if oc.get("null_delta_aic") is not None:
                    put(f"{lpref}.null_delta_aic", oc.get("null_delta_aic"), "stage3_stats", "lod_sensitivity", None, 4)
                if oc.get("lod_half_delta_aic") is not None:
                    put(f"{lpref}.lod_half_delta_aic", oc.get("lod_half_delta_aic"), "stage3_stats", "lod_sensitivity", None, 4)
                put(f"{lpref}.stable", oc.get("stable"), "stage3_stats", "lod_sensitivity")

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

    # Overall descriptive stats for all numeric columns (excluding monotonic surrogate row-ID columns!)
    overall_desc: Dict[str, Any] = {}
    excluded_id_cols: List[str] = []
    for c in cols:
        if c.startswith("_"):
            continue
        vals = []
        for r in rows:
            fv, ok = try_parse_float(r.get(c))
            if ok and fv is not None:
                vals.append(fv)
        if vals:
            if len(vals) == len(rows) and _is_monotonic_row_id(c, vals):
                excluded_id_cols.append(c)
                continue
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

    # Regressions (supports multiple named OLS models on the same target with unique model_id)
    reg_results: List[Dict[str, Any]] = []
    used_mids_by_tgt: Dict[str, set] = defaultdict(set)
    for r_idx, spec in enumerate(plan.get("regressions", [])):
        tgt = spec.get("target")
        feats = spec.get("features") or []
        raw_mid = spec.get("model_id") or spec.get("name") or spec.get("id") or f"m{r_idx + 1}"
        mid = normalize_col_name(str(raw_mid)) or f"m{r_idx + 1}"
        base_mid = mid
        suf = 2
        while mid in used_mids_by_tgt[str(tgt)]:
            mid = f"{base_mid}_{suf}"
            suf += 1
        used_mids_by_tgt[str(tgt)].add(mid)
        lbl = spec.get("label")
        missing_rc = [c for c in [tgt] + list(feats) if c not in cols]
        if missing_rc:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "analysis": "ols_regression",
                "model_id": mid,
                "missing_columns": missing_rc,
                "message": f"OLS regression '{mid}' column(s) missing: {missing_rc}",
            })
            continue
        ols_res = analyze_ols_regression(rows, tgt, feats, alpha, model_id=mid, label=lbl)
        if ols_res.get("excluded_constant_features"):
            warnings.append({
                "code": "ZERO_VARIANCE_COLUMN",
                "analysis": "ols_regression",
                "model_id": mid,
                "target": tgt,
                "excluded_features": ols_res["excluded_constant_features"],
                "message": (
                    f"Automatically excluded zero-variance/constant predictor(s) "
                    f"{ols_res['excluded_constant_features']} from OLS model '{mid}' for '{tgt}' "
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

    # Collect Stage 2 derived column specs & names (for sensitivity hint & <LOD recomputation)
    derived_specs_s2: List[Dict[str, Any]] = []
    derived_col_names = set()
    if isinstance(cleaning_audit, dict):
        dr_raw = (cleaning_audit.get("rules_applied") or {}).get("derived_columns")
        if isinstance(dr_raw, dict):
            for dk, dv in dr_raw.items():
                if isinstance(dv, dict):
                    item_d = dict(dv)
                    item_d.setdefault("name", str(dk))
                    derived_specs_s2.append(item_d)
                    derived_col_names.add(str(item_d["name"]))
        elif isinstance(dr_raw, list):
            for dv in dr_raw:
                if isinstance(dv, dict) and dv.get("name"):
                    derived_specs_s2.append(dict(dv))
                    derived_col_names.add(str(dv["name"]))
        for st_s2 in cleaning_audit.get("step_log", []):
            if isinstance(st_s2, dict) and isinstance(st_s2.get("derived"), list):
                for d_item in st_s2["derived"]:
                    if isinstance(d_item, dict) and d_item.get("name"):
                        derived_col_names.add(str(d_item["name"]))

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
                all_derived = all(u in derived_col_names for u in unmapped)
                msg_hint = (
                    f"column(s) {unmapped} are Stage 2 derived variables not present in the raw table."
                    if all_derived
                    else f"column(s) {unmapped} could not be mapped to raw input columns (pass --cleaning-audit if columns were renamed in Stage 2)."
                )
                warnings.append({
                    "code": "SENSITIVITY_COLUMN_UNMAPPED",
                    "analysis": "group_comparison",
                    "clean_columns": [gcol, vcol],
                    "unmapped_columns": unmapped,
                    "message": f"Skipped raw-vs-cleaned sensitivity check for '{vcol}' by '{gcol}': {msg_hint}",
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
                all_derived = all(u in derived_col_names for u in unmapped)
                msg_hint = (
                    f"column(s) {unmapped} are Stage 2 derived variables not present in the raw table."
                    if all_derived
                    else f"column(s) {unmapped} could not be mapped to raw input columns."
                )
                warnings.append({
                    "code": "SENSITIVITY_COLUMN_UNMAPPED",
                    "analysis": "correlation",
                    "clean_columns": [cx, cy],
                    "unmapped_columns": unmapped,
                    "message": f"Skipped raw-vs-cleaned sensitivity check for correlation '{cx}' vs '{cy}': {msg_hint}",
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

        reg_tgt_counts_raw = Counter(r.get("target") for r in reg_results if r.get("status") == "ok")
        raw_ols_unmapped_by_key: Dict[str, Dict[str, Any]] = {}
        for reg in reg_results:
            if reg.get("status") != "ok":
                continue
            tgt_r = reg["target"]
            feats_r = list(reg.get("features") or [])
            mid_r = reg.get("model_id") or "m1"
            key_r = f"ols_{tgt_r}_{mid_r}" if reg_tgt_counts_raw[tgt_r] > 1 else f"ols_{tgt_r}"
            rtgt = _resolve_raw_col(tgt_r)
            rfeats = [_resolve_raw_col(fc) for fc in feats_r]
            if rtgt is None or any(rf is None for rf in rfeats):
                unmapped = [c for c, r in [(tgt_r, rtgt)] + list(zip(feats_r, rfeats)) if r is None]
                all_derived = all(u in derived_col_names for u in unmapped)
                reason_code = "derived_variables_absent_in_raw" if all_derived else "unmapped_raw_columns"
                msg_hint = (
                    f"column(s) {unmapped} are Stage 2 derived variables not present in the raw table."
                    if all_derived
                    else f"column(s) {unmapped} could not be mapped to raw input columns."
                )
                raw_ols_unmapped_by_key[key_r] = {
                    "evaluated": False,
                    "status": "not_evaluated",
                    "reason": reason_code,
                    "unmapped_columns": unmapped,
                    "note": msg_hint,
                }
                warnings.append({
                    "code": "SENSITIVITY_COLUMN_UNMAPPED",
                    "analysis": "ols_regression",
                    "model_id": mid_r,
                    "clean_columns": [tgt_r] + feats_r,
                    "unmapped_columns": unmapped,
                    "message": f"Skipped raw-vs-cleaned sensitivity check for OLS model '{mid_r}' ('{tgt_r}'): {msg_hint}",
                })
                continue
            raw_feat_list = [rf for rf in rfeats if rf is not None]
            raw_reg = analyze_ols_regression(raw_rows, rtgt, raw_feat_list, alpha, model_id=mid_r)
            if raw_reg.get("status") == "ok":
                r2_d_raw = float(reg["r_squared"] - raw_reg["r_squared"])
                st_raw_ols = (bool(raw_reg["f_p_value"] < alpha) == bool(reg["f_p_value"] < alpha)) and (abs(r2_d_raw) <= 0.15)
                sensitivity.append({
                    "type": "ols_regression",
                    "key": key_r,
                    "model_id": mid_r,
                    "clean_columns": [tgt_r] + feats_r,
                    "raw_columns": [rtgt] + raw_feat_list,
                    "raw_n": raw_reg["n"],
                    "clean_n": reg["n"],
                    "raw_r_squared": raw_reg["r_squared"],
                    "clean_r_squared": reg["r_squared"],
                    "r2_delta": r2_d_raw,
                    "raw_f_p": raw_reg["f_p_value"],
                    "clean_f_p": reg["f_p_value"],
                    "conclusion_stable": bool(st_raw_ols),
                })
            else:
                raw_ols_unmapped_by_key[key_r] = {
                    "evaluated": False,
                    "status": "not_evaluated",
                    "reason": f"raw_fit_{raw_reg.get('status')}",
                    "note": raw_reg.get("note") or f"Raw OLS status={raw_reg.get('status')}",
                }
                warnings.append({
                    "code": "SENSITIVITY_RAW_INSUFFICIENT",
                    "analysis": "ols_regression",
                    "model_id": mid_r,
                    "clean_columns": [tgt_r] + feats_r,
                    "raw_columns": [rtgt] + raw_feat_list,
                    "raw_status": raw_reg.get("status"),
                    "message": (
                        f"Raw-vs-cleaned sensitivity check for OLS model '{mid_r}' ('{tgt_r}') could not run on raw data "
                        f"(raw status='{raw_reg.get('status')}')."
                    ),
                })
    else:
        raw_ols_unmapped_by_key = {}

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

    reg_tgt_counts = Counter(r.get("target") for r in reg_results if r.get("status") == "ok")
    for reg in reg_results:
        if reg.get("status") != "ok":
            continue
        tgt = reg["target"]
        feats = reg["features"]
        mid = reg.get("model_id") or "m1"
        key = f"ols_{tgt}_{mid}" if reg_tgt_counts[tgt] > 1 else f"ols_{tgt}"
        primary_sig = bool(reg["f_p_value"] < alpha)
        entry = {
            "type": "ols_regression",
            "key": key,
            "model_id": mid,
            "primary_r2": reg["r_squared"],
            "primary_f_p": reg["f_p_value"],
            "primary_significant": primary_sig,
        }
        unstable_axes = []
        if key in raw_sens_by_key:
            rs_ols = raw_sens_by_key[key]
            entry["vs_raw"] = {
                "evaluated": True,
                "raw_n": rs_ols.get("raw_n"),
                "raw_r_squared": rs_ols.get("raw_r_squared"),
                "r2_delta": rs_ols.get("r2_delta"),
                "raw_f_p": rs_ols.get("raw_f_p"),
                "stable": rs_ols["conclusion_stable"],
            }
            if not rs_ols["conclusion_stable"]:
                unstable_axes.append("cleaning")
        elif key in raw_ols_unmapped_by_key:
            entry["vs_raw_status"] = raw_ols_unmapped_by_key[key]

        no_out_rows, n_out_rm = _filter_iqr_outliers(rows, [tgt] + list(feats))
        if n_out_rm > 0 and len(no_out_rows) > len(feats) + 2:
            reg_no = analyze_ols_regression(no_out_rows, tgt, feats, alpha)
            if reg_no.get("status") == "ok":
                r2_delta = float(reg_no["r_squared"] - reg["r_squared"])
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
                r2_delta = float(reg_dd["r_squared"] - reg["r_squared"])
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

    # Automatic Left-Censored (<LOD) Sensitivity Check: NULL (listwise) vs LOD/2 substitution
    def _recompute_derived_on_rows(target_rows: List[Dict[str, Any]], d_specs: Sequence[Dict[str, Any]]) -> None:
        unary_ops = {"log", "ln", "log10", "log1p", "sqrt", "abs", "power", "pow"}
        binary_ops = {"ratio", "div", "diff", "difference", "sum", "add", "product", "mul"}
        for ds in d_specs:
            dname = str(ds.get("name") or "").strip()
            dop = str(ds.get("op") or "").strip().lower()
            if not dname:
                continue
            if dop in unary_ops:
                src_c = ds.get("col") or ds.get("column") or ds.get("source") or ds.get("left")
                if not src_c:
                    continue
                exp_v = 2.0
                if dop in ("power", "pow"):
                    raw_e = ds.get("exponent")
                    if raw_e is None:
                        raw_e = ds.get("exp")
                    if raw_e is not None:
                        try:
                            exp_v = float(raw_e)
                        except (TypeError, ValueError):
                            continue
                for r in target_rows:
                    lv, lok = try_parse_float(r.get(src_c))
                    if not lok or lv is None:
                        r[dname] = None
                        continue
                    try:
                        if dop in ("log", "ln"):
                            r[dname] = math.log(lv) if lv > 0.0 else None
                        elif dop == "log10":
                            r[dname] = math.log10(lv) if lv > 0.0 else None
                        elif dop == "log1p":
                            r[dname] = math.log1p(lv) if lv > -1.0 else None
                        elif dop == "sqrt":
                            r[dname] = math.sqrt(lv) if lv >= 0.0 else None
                        elif dop == "abs":
                            r[dname] = abs(lv)
                        elif dop in ("power", "pow"):
                            if (lv == 0.0 and exp_v < 0.0) or (lv < 0.0 and exp_v != int(exp_v)):
                                r[dname] = None
                            else:
                                pv = math.pow(lv, exp_v)
                                r[dname] = pv if math.isfinite(pv) else None
                    except (ValueError, OverflowError):
                        r[dname] = None
            elif dop in binary_ops:
                lc = ds.get("left") or ds.get("numerator")
                rc = ds.get("right") or ds.get("denominator")
                if not lc or not rc:
                    continue
                for r in target_rows:
                    lv, lok = try_parse_float(r.get(lc))
                    rv, rok = try_parse_float(r.get(rc))
                    if not lok or not rok or lv is None or rv is None:
                        r[dname] = None
                        continue
                    if dop in ("ratio", "div"):
                        r[dname] = (lv / rv) if rv != 0.0 else None
                    elif dop in ("diff", "difference"):
                        r[dname] = lv - rv
                    elif dop in ("sum", "add"):
                        r[dname] = lv + rv
                    elif dop in ("product", "mul"):
                        r[dname] = lv * rv

    def _compute_lod_half_for_record(crec: Dict[str, Any]) -> float:
        if crec.get("lod_half_value") is not None:
            return float(crec["lod_half_value"])
        col_nm = str(crec.get("column") or "")
        col_u = ((cleaning_audit or {}).get("column_units") or {}).get(col_nm)
        if crec.get("raw_lod") is not None and isinstance(col_u, dict) and col_u.get("converted"):
            fac = float(col_u.get("factor", 1.0))
            off = float(col_u.get("offset", 0.0))
            return (float(crec["raw_lod"]) / 2.0) * fac + off
        return float(crec["lod"]) / 2.0

    lod_sensitivity: Optional[Dict[str, Any]] = None
    censored_recs_all = ((cleaning_audit or {}).get("anomaly_records") or {}).get("censored_values") or []
    censored_recs = [c for c in censored_recs_all if isinstance(c, dict) and c.get("lod") is not None]
    if censored_recs:
        id_col = (cleaning_audit or {}).get("row_id_column")
        raw_rc = (cleaning_audit or {}).get("raw_row_count")
        surviving_raw_idxs = (cleaning_audit or {}).get("surviving_raw_row_indices")
        primary_pol = str(censored_recs[0].get("policy") or "null").lower()
        need_dual_build = primary_pol not in ("null", "lod_half")
        rows_null = [dict(r) for r in rows] if (primary_pol == "lod_half" or need_dual_build) else rows
        rows_half = [dict(r) for r in rows] if (primary_pol == "null" or need_dual_build) else rows
        n_sub = 0
        key_to_idx: Dict[str, int] = {}
        if id_col and id_col in cols:
            for idx_r, rr in enumerate(rows):
                kv = rr.get(id_col)
                if kv is not None:
                    key_to_idx[str(kv).strip()] = idx_r
        raw_to_clean_idx: Dict[int, int] = {}
        if isinstance(surviving_raw_idxs, list) and len(surviving_raw_idxs) == len(rows):
            for c_i, r_i in enumerate(surviving_raw_idxs):
                if isinstance(r_i, int):
                    raw_to_clean_idx[r_i] = c_i
        elif "_raw_row_idx" in cols:
            for c_i, rr in enumerate(rows):
                rv_i = rr.get("_raw_row_idx")
                try:
                    raw_to_clean_idx[int(rv_i)] = c_i
                except (TypeError, ValueError):
                    pass

        censored_cols_touched = set()
        for crec in censored_recs:
            col_c = crec.get("column")
            lod_v = crec.get("lod")
            if not col_c or col_c not in cols or lod_v is None:
                continue
            target_idx = None
            if id_col and crec.get("row_key_col") == id_col and crec.get("row_key") is not None:
                target_idx = key_to_idx.get(str(crec["row_key"]).strip())
            elif isinstance(crec.get("raw_row_idx"), int) and crec["raw_row_idx"] in raw_to_clean_idx:
                target_idx = raw_to_clean_idx[crec["raw_row_idx"]]
            elif raw_rc == len(rows) and isinstance(crec.get("raw_row_idx"), int):
                ri = crec["raw_row_idx"]
                if 0 <= ri < len(rows):
                    target_idx = ri
            if target_idx is not None:
                if rows_null is not rows:
                    rows_null[target_idx][col_c] = None
                if rows_half is not rows:
                    rows_half[target_idx][col_c] = _compute_lod_half_for_record(crec)
                censored_cols_touched.add(col_c)
                n_sub += 1

        if n_sub > 0:
            # Re-run Step 2.6 derived column expressions on substituted copies and track full transitive descendants
            affected_cols = set(censored_cols_touched)
            if derived_specs_s2:
                if rows_null is not rows:
                    _recompute_derived_on_rows(rows_null, derived_specs_s2)
                if rows_half is not rows:
                    _recompute_derived_on_rows(rows_half, derived_specs_s2)
                changed = True
                while changed:
                    changed = False
                    for ds in derived_specs_s2:
                        dname = str(ds.get("name") or "").strip()
                        srcs = [
                            ds.get(k) for k in ("col", "column", "source", "left", "numerator", "right", "denominator")
                            if ds.get(k)
                        ]
                        if dname and dname not in affected_cols and any(s in affected_cols for s in srcs):
                            affected_cols.add(dname)
                            changed = True

            alt_policy = "null" if primary_pol == "lod_half" else ("lod_half" if primary_pol == "null" else "null_vs_lod_half")
            is_prim_half = (primary_pol == "lod_half")
            lod_entry: Dict[str, Any] = {
                "evaluated": False,
                "status": "not_evaluated",
                "primary_policy": primary_pol,
                "alternative_policy": alt_policy,
                "n_substituted": n_sub,
                "affected_columns": sorted(affected_cols),
                "affected_cells": [
                    {
                        "row_key_col": c.get("row_key_col"),
                        "row_key": c.get("row_key"),
                        "column": c.get("column"),
                        "raw_value": c.get("raw_value"),
                        "lod_half": _compute_lod_half_for_record(c),
                    }
                    for c in censored_recs[:15]
                ],
            }
            stable_flags: List[bool] = []

            # 1. Evaluate ALL affected group comparisons (no unrelated fallback; never mislabel lod_value as null)
            group_checks: List[Dict[str, Any]] = []
            ok_gcs = [g for g in gc_results if g.get("status") == "ok"]
            for g0 in ok_gcs:
                if g0["value_col"] not in affected_cols and g0["group_col"] not in affected_cols:
                    continue
                g_null = g0 if primary_pol == "null" else analyze_group_comparison(rows_null, g0["group_col"], g0["value_col"], alpha)
                g_half = g0 if primary_pol == "lod_half" else analyze_group_comparison(rows_half, g0["group_col"], g0["value_col"], alpha)
                if g_null.get("status") == "ok" and g_half.get("status") == "ok":
                    prim_sig_same = bool(g_half["significant_at_alpha"]) == bool(g_null["significant_at_alpha"])
                    ph_map_n = {
                        (pw["group_a"], pw["group_b"]): pw.get("significant_posthoc")
                        for pw in (g_null.get("posthoc_pairwise") or [])
                    }
                    ph_map_h = {
                        (pw["group_a"], pw["group_b"]): pw.get("significant_posthoc")
                        for pw in (g_half.get("posthoc_pairwise") or [])
                    }
                    ph_flips = [
                        f"{ga}_vs_{gb}"
                        for (ga, gb), sn in ph_map_n.items()
                        if (ga, gb) in ph_map_h and sn is not None and ph_map_h[(ga, gb)] is not None and sn != ph_map_h[(ga, gb)]
                    ]
                    st_g = prim_sig_same and (len(ph_flips) == 0)
                    stable_flags.append(st_g)
                    alt_p_g = g_null["primary_p_value"] if is_prim_half else g_half["primary_p_value"]
                    group_checks.append({
                        "key": f"{g0['value_col']}_by_{g0['group_col']}",
                        "primary_p": g0["primary_p_value"],
                        "alternative_p": alt_p_g,
                        "null_p": g_null["primary_p_value"],
                        "lod_half_p": g_half["primary_p_value"],
                        "primary_sig_changed": not prim_sig_same,
                        "posthoc_sig_flips": ph_flips,
                        "stable": st_g,
                    })
            lod_entry["group_checks"] = group_checks
            if group_checks:
                lod_entry["group_check"] = group_checks[0]

            # 2. Evaluate ALL affected correlation pairs (no unrelated fallback; never mislabel lod_value as null)
            corr_checks: List[Dict[str, Any]] = []
            for c0 in ok_corrs:
                if c0["col_x"] not in affected_cols and c0["col_y"] not in affected_cols:
                    continue
                c_null = c0 if primary_pol == "null" else analyze_correlation(rows_null, c0["col_x"], c0["col_y"], alpha)
                c_half = c0 if primary_pol == "lod_half" else analyze_correlation(rows_half, c0["col_x"], c0["col_y"], alpha)
                if c_null.get("status") == "ok" and c_half.get("status") == "ok":
                    m_prim = c0.get("selected_primary_method") or "spearman"
                    pn_c = c_null["pearson_p"] if m_prim == "pearson" else c_null["spearman_p"]
                    rn_c = c_null["pearson_r"] if m_prim == "pearson" else c_null["spearman_rho"]
                    ph_c = c_half["pearson_p"] if m_prim == "pearson" else c_half["spearman_p"]
                    rh_c = c_half["pearson_r"] if m_prim == "pearson" else c_half["spearman_rho"]
                    sig_same_c = (bool(pn_c < alpha) == bool(ph_c < alpha))
                    sign_flip_c = (rn_c * rh_c < 0.0) and (pn_c < alpha or ph_c < alpha)
                    st_c = sig_same_c and (not sign_flip_c)
                    stable_flags.append(st_c)
                    corr_checks.append({
                        "key": f"{c0['col_x']}_vs_{c0['col_y']}",
                        "method": m_prim,
                        "null_n": c_null["n"],
                        "lod_half_n": c_half["n"],
                        "null_r": rn_c,
                        "lod_half_r": rh_c,
                        "null_p": pn_c,
                        "lod_half_p": ph_c,
                        "sig_changed": not sig_same_c,
                        "sign_changed": bool(rn_c * rh_c < 0.0),
                        "stable": st_c,
                    })
            lod_entry["correlation_checks"] = corr_checks

            # 3. Evaluate ALL affected OLS regression models (independent NULL & LOD/2 copies when primary_pol is lod_value)
            ols_checks: List[Dict[str, Any]] = []
            ols_row_sigs: Dict[int, Tuple[Tuple[int, ...], Tuple[int, ...]]] = {}
            ok_regs_s = [r for r in reg_results if r.get("status") == "ok"]
            for r0 in ok_regs_s:
                r0_feats = list(r0.get("features") or [])
                if r0["target"] not in affected_cols and not any(f in affected_cols for f in r0_feats):
                    continue
                r_null = r0 if primary_pol == "null" else analyze_ols_regression(rows_null, r0["target"], r0_feats, alpha, model_id=r0.get("model_id"))
                r_half = r0 if primary_pol == "lod_half" else analyze_ols_regression(rows_half, r0["target"], r0_feats, alpha, model_id=r0.get("model_id"))
                if r_null.get("status") != "ok" or r_half.get("status") != "ok":
                    continue
                r_alt = r_null if is_prim_half else r_half
                d_r2 = float(r_half["r_squared"] - r_null["r_squared"]) if need_dual_build else float(r_alt["r_squared"] - r0["r_squared"])
                f_sig_changed = bool(r_null["f_p_value"] < alpha) != bool(r_half["f_p_value"] < alpha)

                cf_null_map = {
                    str(c["term"]): c
                    for c in (r_null.get("coefficients") or [])
                    if c.get("term") and c.get("term") != "(intercept)"
                }
                cf_half_map = {
                    str(c["term"]): c
                    for c in (r_half.get("coefficients") or [])
                    if c.get("term") and c.get("term") != "(intercept)"
                }
                common_terms = sorted(t for t in cf_null_map.keys() if t in cf_half_map)
                hc3_sig_flips: List[str] = []
                sig_sign_flips: List[str] = []
                all_sign_changes: List[str] = []

                def _eff_p(cf_d: Dict[str, Any]) -> float:
                    pv = cf_d.get("p_hc3")
                    if pv is None:
                        pv = cf_d.get("p_value")
                    return float(pv) if pv is not None else 1.0

                for t_nm in common_terms:
                    cn = cf_null_map[t_nm]
                    ch = cf_half_map[t_nm]
                    pn = _eff_p(cn)
                    ph = _eff_p(ch)
                    en = float(cn.get("estimate", 0.0))
                    eh = float(ch.get("estimate", 0.0))
                    if (pn < alpha) != (ph < alpha):
                        hc3_sig_flips.append(t_nm)
                    if en * eh < 0.0:
                        all_sign_changes.append(t_nm)
                        if pn < alpha or ph < alpha:
                            sig_sign_flips.append(t_nm)

                # Order-independent focal predictor selection for compact per-model reporting
                aff_terms = [t for t in common_terms if t in affected_cols] or common_terms
                key_term: Optional[str] = None
                if aff_terms:
                    key_term = min(
                        aff_terms,
                        key=lambda t: (
                            0 if t in hc3_sig_flips else 1,
                            0 if t in sig_sign_flips else 1,
                            0 if (t in derived_col_names and t in affected_cols) else 1,
                            -abs(_eff_p(cf_half_map[t]) - _eff_p(cf_null_map[t])),
                            t,
                        ),
                    )

                st_r = (
                    (not f_sig_changed)
                    and (len(hc3_sig_flips) == 0)
                    and (len(sig_sign_flips) == 0)
                    and (abs(d_r2) <= 0.05)
                )
                ols_item: Dict[str, Any] = {
                    "model_id": r0.get("model_id"),
                    "target": r0["target"],
                    "features": r0_feats,
                    "primary_n": r0["n"],
                    "alternative_n": r_alt["n"],
                    "null_n": r_null["n"],
                    "lod_half_n": r_half["n"],
                    "primary_r_squared": r0["r_squared"],
                    "alternative_r_squared": r_alt["r_squared"],
                    "null_r_squared": r_null["r_squared"],
                    "lod_half_r_squared": r_half["r_squared"],
                    "r2_delta": d_r2,
                    "primary_rmse": r0["rmse"],
                    "alternative_rmse": r_alt["rmse"],
                    "null_rmse": r_null["rmse"],
                    "lod_half_rmse": r_half["rmse"],
                    "null_f_p": r_null["f_p_value"],
                    "lod_half_f_p": r_half["f_p_value"],
                    "f_sig_changed": f_sig_changed,
                    "hc3_sig_flips": hc3_sig_flips,
                    "significant_sign_flips": sig_sign_flips,
                    "all_sign_changes": all_sign_changes,
                    "key_term": key_term,
                    "null_key_estimate": cf_null_map[key_term]["estimate"] if key_term else None,
                    "lod_half_key_estimate": cf_half_map[key_term]["estimate"] if key_term else None,
                    "null_key_p_hc3": cf_null_map[key_term].get("p_hc3") if key_term else None,
                    "lod_half_key_p_hc3": cf_half_map[key_term].get("p_hc3") if key_term else None,
                    "null_aic": r_null.get("aic"),
                    "lod_half_aic": r_half.get("aic"),
                    "aic_best_flip": False,
                    "stable": st_r,
                }
                rn_idx = r_null.get("row_indices")
                rh_idx = r_half.get("row_indices")
                if (
                    isinstance(rn_idx, list) and len(rn_idx) == int(r_null["n"]) and len(rn_idx) > 0
                    and isinstance(rh_idx, list) and len(rh_idx) == int(r_half["n"]) and len(rh_idx) > 0
                ):
                    ols_row_sigs[id(ols_item)] = (tuple(sorted(rn_idx)), tuple(sorted(rh_idx)))
                ols_checks.append(ols_item)

            # 4. Within-policy exact-same-sample AIC ranking & ΔAIC check (keyed by target + actual row_indices)
            aic_groups: Dict[Tuple[str, Tuple[int, ...], Tuple[int, ...]], List[Dict[str, Any]]] = defaultdict(list)
            for oc in ols_checks:
                row_sig = ols_row_sigs.get(id(oc))
                if row_sig is not None and oc.get("null_aic") is not None and oc.get("lod_half_aic") is not None:
                    aic_groups[(str(oc["target"]), row_sig[0], row_sig[1])].append(oc)

            aic_comparisons: List[Dict[str, Any]] = []
            any_aic_rank_flip = False
            for (tgt_g, rn_sig, rh_sig), grp_models in sorted(aic_groups.items()):
                if len(grp_models) < 2:
                    continue
                n_null_g = len(rn_sig)
                n_half_g = len(rh_sig)
                # Order-independent parsimonious raw-feature reference model for ΔAIC
                ref_m = min(
                    grp_models,
                    key=lambda m: (
                        sum(1 for f in (m.get("features") or []) if f in derived_col_names),
                        len(m.get("features") or []),
                        0 if "base" in str(m.get("model_id") or "").lower() else 1,
                        str(m.get("model_id") or ""),
                    ),
                )
                ref_mid = str(ref_m.get("model_id"))
                ref_null_aic = float(ref_m["null_aic"])
                ref_half_aic = float(ref_m["lod_half_aic"])

                null_ranked = sorted(grp_models, key=lambda m: (float(m["null_aic"]), str(m.get("model_id") or "")))
                half_ranked = sorted(grp_models, key=lambda m: (float(m["lod_half_aic"]), str(m.get("model_id") or "")))
                null_order = [str(m.get("model_id")) for m in null_ranked]
                half_order = [str(m.get("model_id")) for m in half_ranked]
                best_changed = (null_order[0] != half_order[0])
                order_changed = (null_order != half_order)
                if best_changed or order_changed:
                    any_aic_rank_flip = True

                for m in grp_models:
                    m["aic_reference_model_id"] = ref_mid
                    m["null_delta_aic"] = float(m["null_aic"]) - ref_null_aic
                    m["lod_half_delta_aic"] = float(m["lod_half_aic"]) - ref_half_aic
                    if best_changed and str(m.get("model_id")) in (null_order[0], half_order[0]):
                        m["aic_best_flip"] = True
                        m["stable"] = False

                aic_comparisons.append({
                    "target": tgt_g,
                    "null_n": n_null_g,
                    "lod_half_n": n_half_g,
                    "reference_model_id": ref_mid,
                    "null_best_model_id": null_order[0],
                    "lod_half_best_model_id": half_order[0],
                    "null_aic_ranking": null_order,
                    "lod_half_aic_ranking": half_order,
                    "best_model_changed": best_changed,
                    "ranking_changed": order_changed,
                })

            for oc in ols_checks:
                stable_flags.append(bool(oc["stable"]))

            lod_entry["ols_checks"] = ols_checks
            if ols_checks:
                lod_entry["ols_check"] = ols_checks[0]
            lod_entry["aic_model_comparisons"] = aic_comparisons
            lod_entry["aic_rank_stable"] = (not any_aic_rank_flip) if aic_comparisons else None

            total_lod_checks = len(group_checks) + len(corr_checks) + len(ols_checks)
            if total_lod_checks == 0:
                lod_entry["evaluated"] = False
                lod_entry["status"] = "not_evaluated"
                lod_entry["conclusion_stable"] = None
                lod_entry["verdict"] = "not_evaluated"
                lod_entry["note"] = (
                    "No planned group comparisons, correlations, or OLS regressions involve the left-censored "
                    "column(s) or their derived descendants."
                )
            else:
                lod_entry["evaluated"] = True
                lod_entry["status"] = "evaluated"
                all_lod_stable = all(stable_flags) and (not any_aic_rank_flip)
                lod_entry["conclusion_stable"] = bool(all_lod_stable)
                lod_entry["verdict"] = "robust" if all_lod_stable else "sensitive_to_lod"
            lod_sensitivity = lod_entry

    verdicts = [e["robustness_verdict"] for e in sensitivity_matrix]
    if isinstance(lod_sensitivity, dict) and lod_sensitivity.get("evaluated"):
        verdicts.append("robust" if lod_sensitivity.get("conclusion_stable") else "sensitive_to_lod")
    if not verdicts:
        overall_robustness = "not_evaluated" if (isinstance(lod_sensitivity, dict) and not lod_sensitivity.get("evaluated")) else "not_applicable"
    elif all(v == "robust" for v in verdicts):
        overall_robustness = "robust"
    else:
        non_rob = sorted(set(v for v in verdicts if v != "robust"))
        overall_robustness = non_rob[0] if len(non_rob) == 1 else "mixed_sensitivity"

    src_path_s3 = str(loaded["source_path"])
    try:
        sp3 = Path(src_path_s3)
        if sp3.exists():
            src_path_s3 = str(sp3.resolve())
    except OSError:
        pass

    col_key_map = disambiguate_key_map([c for c in cols if not c.startswith("_")])

    return {
        "stage": "stage3_stats",
        "generated_at": utc_now_iso(),
        "math_backend": "scipy" if _HAS_SCIPY else "stdlib_exact",
        "source_path": src_path_s3,
        "source_sha256": loaded["sha256"],
        "row_count": len(rows),
        "column_count": len(cols),
        "alpha": alpha,
        "col_key_map": col_key_map,
        "excluded_id_columns": excluded_id_cols,
        "plan_used": plan,
        "overall_descriptives": overall_desc,
        "group_comparisons": gc_results,
        "correlations": corr_results,
        "regressions": reg_results,
        "categorical_tests": cat_results,
        "sensitivity_checks": sensitivity,
        "sensitivity_matrix": sensitivity_matrix,
        "lod_sensitivity": lod_sensitivity,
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
    placing user-requested analyses first without drowning them in irrelevant covariate defaults.
    Supports replace_defaults / replace_group_comparisons / replace_regressions / replace_correlations.
    """
    rep_all = bool(patch_plan.get("replace_defaults", False))
    merged: Dict[str, Any] = {
        "alpha": float(patch_plan.get("alpha", base_plan.get("alpha", 0.05))),
        "group_comparisons": [],
        "correlations": [],
        "regressions": [],
        "categorical_tests": [],
    }

    user_gcs = [x for x in (patch_plan.get("group_comparisons") or []) if isinstance(x, dict)]
    base_gcs = [] if (rep_all or patch_plan.get("replace_group_comparisons")) else [
        x for x in (base_plan.get("group_comparisons") or []) if isinstance(x, dict)
    ]
    seen_gc = set()
    for item in user_gcs:
        key = (str(item.get("group_col") or ""), str(item.get("value_col") or ""))
        if key[0] and key[1] and key not in seen_gc:
            seen_gc.add(key)
            merged["group_comparisons"].append(dict(item))
    # Only append up to 2 non-duplicate default group comparisons if user already specified explicit ones
    extra_gc_cap = 2 if user_gcs else 4
    added_base_gc = 0
    for item in base_gcs:
        if added_base_gc >= extra_gc_cap:
            break
        key = (str(item.get("group_col") or ""), str(item.get("value_col") or ""))
        if key[0] and key[1] and key not in seen_gc:
            seen_gc.add(key)
            merged["group_comparisons"].append(dict(item))
            added_base_gc += 1

    user_corrs = [x for x in (patch_plan.get("correlations") or []) if isinstance(x, dict)]
    base_corrs = [] if (rep_all or patch_plan.get("replace_correlations")) else [
        x for x in (base_plan.get("correlations") or []) if isinstance(x, dict)
    ]
    seen_corr = set()
    for src in (user_corrs, base_corrs):
        for item in src:
            cx, cy = str(item.get("col_x") or ""), str(item.get("col_y") or "")
            key = tuple(sorted((cx, cy)))
            if cx and cy and key not in seen_corr:
                seen_corr.add(key)
                merged["correlations"].append(dict(item))

    user_regs = [x for x in (patch_plan.get("regressions") or []) if isinstance(x, dict)]
    base_regs = [] if (rep_all or patch_plan.get("replace_regressions")) else [
        x for x in (base_plan.get("regressions") or []) if isinstance(x, dict)
    ]
    seen_reg = set()
    user_reg_targets = set()
    for item in user_regs:
        tgt = str(item.get("target") or "")
        feats = tuple(sorted(str(f) for f in (item.get("features") or [])))
        key = (tgt, feats)
        if tgt and feats and key not in seen_reg:
            seen_reg.add(key)
            user_reg_targets.add(tgt)
            merged["regressions"].append(dict(item))
    for item in base_regs:
        tgt = str(item.get("target") or "")
        if tgt in user_reg_targets:
            # User explicitly specified OLS model(s) for this target; don't inject redundant default OLS
            continue
        feats = tuple(sorted(str(f) for f in (item.get("features") or [])))
        key = (tgt, feats)
        if tgt and feats and key not in seen_reg:
            seen_reg.add(key)
            merged["regressions"].append(dict(item))

    seen_cat = set()
    user_cats = [x for x in (patch_plan.get("categorical_tests") or []) if isinstance(x, dict)]
    base_cats = [] if (rep_all or patch_plan.get("replace_categorical_tests")) else [
        x for x in (base_plan.get("categorical_tests") or []) if isinstance(x, dict)
    ]
    for src in (user_cats, base_cats):
        for item in src:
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
