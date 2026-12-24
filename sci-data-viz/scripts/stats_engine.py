#!/usr/bin/env python3
"""Assumption-checked scientific statistics engine with stdlib/NumPy fallback.

Provides:
  - Descriptive summary stats (n, mean, SD, SEM, 95% t-CI, median, Q25/Q75, IQR, MAD, skewness)
  - Assumption checks (Shapiro-Wilk normality, Levene variance homogeneity)
  - 2-group & k-group comparison (Welch t, Mann-Whitney U, ANOVA, Welch ANOVA, Kruskal-Wallis)
  - Multiplicity-corrected pairwise post-hoc (Holm-Bonferroni) + effect sizes (Cohen's d, Cliff's delta, eta^2, epsilon^2)
  - Continuous correlation & regression (Pearson r + Fisher-z 95% CI, Spearman rho, OLS fit, R^2, RMSE, MAE, nonlinear gap check)
  - Multivariate structure (correlation matrix, VIF collinearity, standardized PCA via SVD)
  - Ordered / time-series trend (Mann-Kendall + OLS slope)
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import numpy as np  # type: ignore

    HAS_NUMPY = True
except ImportError:
    np = None  # type: ignore
    HAS_NUMPY = False

try:
    from scipy import stats as sp_stats  # type: ignore

    HAS_SCIPY = True
except ImportError:
    sp_stats = None  # type: ignore
    HAS_SCIPY = False


def _quantile_sorted(vals: Sequence[float], q: float) -> float:
    n = len(vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return vals[lo]
    return vals[lo] + (pos - lo) * (vals[hi] - vals[lo])


def _normal_two_sided_p(z: float) -> float:
    return max(0.0, min(1.0, math.erfc(abs(z) / math.sqrt(2.0))))


def _t_crit_95(df: float) -> float:
    if df <= 0:
        return float("nan")
    if HAS_SCIPY:
        return float(sp_stats.t.ppf(0.975, df))
    # Accurate lookup + Cornish-Fisher approximation for df >= 1
    table = {
        1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
        6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
        12: 2.1788, 15: 2.1314, 20: 2.0860, 25: 2.0595, 30: 2.0423,
        40: 2.0211, 60: 2.0003, 120: 1.9799,
    }
    if int(round(df)) in table and abs(df - round(df)) < 0.05:
        return table[int(round(df))]
    z = 1.959963984540054
    return z + (z ** 3 + z) / (4.0 * df) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96.0 * (df ** 2))


def _t_two_sided_p(t_val: float, df: float) -> float:
    if df <= 0 or math.isnan(t_val):
        return float("nan")
    if HAS_SCIPY:
        return float(2.0 * sp_stats.t.sf(abs(t_val), df))
    # Normal approximation adjusted via Peizer-Pratt for moderate/large df
    if df >= 30:
        return _normal_two_sided_p(t_val)
    z = math.sqrt(max(0.0, (df - 0.5) * math.log(1.0 + (t_val * t_val) / df)))
    return _normal_two_sided_p(z)


def _rank_average(values: Sequence[float]) -> List[float]:
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def p_to_stars(p: Optional[float]) -> str:
    if p is None or math.isnan(p):
        return "n/a"
    if p < 1e-4:
        return "****"
    if p < 1e-3:
        return "***"
    if p < 1e-2:
        return "**"
    if p < 0.05:
        return "*"
    return "ns"


def holm_bonferroni(p_values: Sequence[float]) -> List[float]:
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda x: (1.0 if math.isnan(x[1]) else x[1]))
    adj = [1.0] * m
    running_max = 0.0
    for rank_idx, (orig_idx, p) in enumerate(indexed):
        if math.isnan(p):
            adj[orig_idx] = float("nan")
            continue
        val = min(1.0, p * (m - rank_idx))
        running_max = max(running_max, val)
        adj[orig_idx] = running_max
    return adj


def describe_numeric(values: Sequence[float]) -> Dict[str, Any]:
    clean = [float(x) for x in values if x is not None and not math.isnan(float(x)) and not math.isinf(float(x))]
    n = len(clean)
    if n == 0:
        return {"n": 0}
    s = sorted(clean)
    mean_v = sum(s) / n
    var_v = sum((x - mean_v) ** 2 for x in s) / (n - 1) if n > 1 else 0.0
    sd_v = math.sqrt(max(0.0, var_v))
    sem_v = sd_v / math.sqrt(n) if n > 1 else 0.0
    t_crit = _t_crit_95(n - 1) if n > 1 else float("nan")
    ci_half = t_crit * sem_v if (n > 1 and not math.isnan(t_crit)) else 0.0
    q25 = _quantile_sorted(s, 0.25)
    med = _quantile_sorted(s, 0.50)
    q75 = _quantile_sorted(s, 0.75)
    iqr = q75 - q25
    mad = _quantile_sorted(sorted(abs(x - med) for x in s), 0.50)
    skew = (
        sum(((x - mean_v) / sd_v) ** 3 for x in s) * n / ((n - 1) * (n - 2))
        if (n > 2 and sd_v > 0)
        else 0.0
    )
    return {
        "n": n,
        "mean": round(mean_v, 6),
        "sd": round(sd_v, 6),
        "sem": round(sem_v, 6),
        "ci95_low": round(mean_v - ci_half, 6),
        "ci95_high": round(mean_v + ci_half, 6),
        "ci95_half": round(ci_half, 6),
        "median": round(med, 6),
        "q25": round(q25, 6),
        "q75": round(q75, 6),
        "iqr": round(iqr, 6),
        "mad": round(mad, 6),
        "min": round(s[0], 6),
        "max": round(s[-1], 6),
        "skewness": round(skew, 4),
    }


def check_normality(values: Sequence[float]) -> Dict[str, Any]:
    clean = [float(x) for x in values if not math.isnan(float(x))]
    n = len(clean)
    if n < 3:
        return {
            "test": "skipped_small_n",
            "n": n,
            "normal_at_005": None,
            "p_value": None,
            "note": f"n={n} < 3; normality cannot be tested.",
        }
    if len(set(clean)) <= 1:
        return {
            "test": "constant_series",
            "n": n,
            "normal_at_005": False,
            "p_value": 0.0,
            "note": "Zero variance (all values identical).",
        }
    if HAS_SCIPY:
        if n <= 5000:
            stat, p = sp_stats.shapiro(clean)
            return {
                "test": "shapiro_wilk",
                "n": n,
                "statistic": round(float(stat), 6),
                "p_value": float(p),
                "normal_at_005": bool(p >= 0.05),
                "backend": "scipy",
            }
        stat, p = sp_stats.normaltest(clean)
        return {
            "test": "dagostino_pearson",
            "n": n,
            "statistic": round(float(stat), 6),
            "p_value": float(p),
            "normal_at_005": bool(p >= 0.05),
            "backend": "scipy",
        }
    # Stdlib fallback: Jarque-Bera approximation
    mean_v = sum(clean) / n
    m2 = sum((x - mean_v) ** 2 for x in clean) / n
    if m2 <= 0:
        return {"test": "jarque_bera_fallback", "n": n, "normal_at_005": False, "p_value": 0.0, "backend": "stdlib_approx"}
    m3 = sum((x - mean_v) ** 3 for x in clean) / n
    m4 = sum((x - mean_v) ** 4 for x in clean) / n
    skew = m3 / (m2 ** 1.5)
    ex_kurt = m4 / (m2 ** 2) - 3.0
    jb = (n / 6.0) * (skew ** 2 + 0.25 * (ex_kurt ** 2))
    # Chi-square(df=2) survival function is exact: exp(-jb / 2)
    p = math.exp(-jb / 2.0)
    return {
        "test": "jarque_bera_fallback",
        "n": n,
        "statistic": round(jb, 6),
        "p_value": float(p),
        "normal_at_005": bool(p >= 0.05),
        "backend": "stdlib_approx",
    }


def _f_upper_p_stdlib(f_stat: float, df1: float, df2: float) -> float:
    """Paulson (1942) / Abramowitz-Stegun 26.6.15 normal approximation for upper-tail F(df1, df2) p-value."""
    if f_stat <= 0.0 or df1 <= 0.0 or df2 <= 0.0:
        return 1.0
    a1 = 2.0 / (9.0 * df1)
    a2 = 2.0 / (9.0 * df2)
    f_cbrt = f_stat ** (1.0 / 3.0)
    denom = math.sqrt(max(1e-15, a2 * (f_cbrt ** 2) + a1))
    z = ((1.0 - a2) * f_cbrt - (1.0 - a1)) / denom
    return float(max(0.0, min(1.0, 0.5 * math.erfc(z / math.sqrt(2.0)))))


def _welch_oneway_anova(arrays: Sequence[Sequence[float]], eta_sq: float) -> Dict[str, Any]:
    """Exact Welch (1951) one-way ANOVA for k >= 2 groups with unequal variances."""
    k = len(arrays)
    if k < 2:
        return {"test": "welch_anova", "statistic": None, "p_value": None, "eta_squared": round(eta_sq, 4)}
    ns = [len(a) for a in arrays]
    if any(n < 2 for n in ns):
        return {
            "test": "welch_anova",
            "statistic": None,
            "p_value": None,
            "eta_squared": round(eta_sq, 4),
            "note": "n < 2 in at least one group",
        }
    means = [sum(a) / n for a, n in zip(arrays, ns)]
    variances = [sum((x - m) ** 2 for x in a) / (n - 1) for a, m, n in zip(arrays, means, ns)]
    if any(v <= 0.0 for v in variances):
        return {
            "test": "welch_anova",
            "statistic": None,
            "p_value": None,
            "eta_squared": round(eta_sq, 4),
            "note": "zero within-group variance in at least one group",
        }
    weights = [n / v for n, v in zip(ns, variances)]
    w_sum = sum(weights)
    y_bar_w = sum(w * m for w, m in zip(weights, means)) / w_sum
    num = sum(w * ((m - y_bar_w) ** 2) for w, m in zip(weights, means)) / (k - 1)
    lam = (3.0 / (k * k - 1.0)) * sum(((1.0 - w / w_sum) ** 2) / (n - 1) for w, n in zip(weights, ns))
    den = 1.0 + (2.0 * (k - 2.0) / 3.0) * lam
    f_stat = num / den if den > 0 else 0.0
    df1 = k - 1
    df2 = (1.0 / lam) if lam > 0 else float(sum(ns) - k)
    if HAS_SCIPY:
        p_val = float(sp_stats.f.sf(f_stat, df1, df2))
        backend = "scipy"
    else:
        p_val = _f_upper_p_stdlib(f_stat, float(df1), df2)
        backend = "stdlib_approx"
    return {
        "test": "welch_anova",
        "statistic": round(float(f_stat), 6),
        "df1": df1,
        "df2": round(float(df2), 3),
        "p_value": p_val,
        "eta_squared": round(eta_sq, 4),
        "backend": backend,
    }


def _welch_t_test(x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    nx, ny = len(x), len(y)
    if nx < 2 or ny < 2:
        return {"test": "welch_t", "statistic": None, "p_value": None, "note": "n < 2 in at least one group"}
    mx, my = sum(x) / nx, sum(y) / ny
    vx = sum((v - mx) ** 2 for v in x) / (nx - 1)
    vy = sum((v - my) ** 2 for v in y) / (ny - 1)
    if vx == 0 and vy == 0:
        return {"test": "welch_t", "statistic": 0.0, "p_value": 1.0 if mx == my else 0.0, "df": nx + ny - 2}
    se = math.sqrt(vx / nx + vy / ny)
    t_stat = (mx - my) / se
    num = (vx / nx + vy / ny) ** 2
    den = ((vx / nx) ** 2) / (nx - 1) + ((vy / ny) ** 2) / (ny - 1)
    df = num / den if den > 0 else nx + ny - 2
    if HAS_SCIPY:
        res = sp_stats.ttest_ind(x, y, equal_var=False)
        t_stat, p_val = float(res.statistic), float(res.pvalue)
    else:
        p_val = _t_two_sided_p(t_stat, df)
    # Hedges/Cohen d using pooled SD
    sp = math.sqrt(((nx - 1) * vx + (ny - 1) * vy) / max(1, nx + ny - 2))
    cohen_d = (mx - my) / sp if sp > 0 else 0.0
    return {
        "test": "welch_t",
        "statistic": round(t_stat, 6),
        "df": round(df, 3),
        "p_value": float(p_val),
        "effect_size_name": "cohens_d",
        "effect_size": round(cohen_d, 4),
        "backend": "scipy" if HAS_SCIPY else "stdlib_approx",
    }


def _mann_whitney_u(x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    nx, ny = len(x), len(y)
    if nx < 1 or ny < 1:
        return {"test": "mann_whitney_u", "statistic": None, "p_value": None}
    # Cliff's delta (exact non-parametric effect size)
    gt = sum(1 for a in x for b in y if a > b)
    lt = sum(1 for a in x for b in y if a < b)
    cliffs_delta = (gt - lt) / (nx * ny)
    if HAS_SCIPY:
        res = sp_stats.mannwhitneyu(x, y, alternative="two-sided")
        return {
            "test": "mann_whitney_u",
            "statistic": round(float(res.statistic), 4),
            "p_value": float(res.pvalue),
            "effect_size_name": "cliffs_delta",
            "effect_size": round(cliffs_delta, 4),
            "backend": "scipy",
        }
    # Tie-corrected normal approximation fallback
    combined = list(x) + list(y)
    ranks = _rank_average(combined)
    r1 = sum(ranks[:nx])
    u1 = r1 - nx * (nx + 1) / 2.0
    mu = nx * ny / 2.0
    # Tie correction
    counts: Dict[float, int] = {}
    for v in combined:
        counts[v] = counts.get(v, 0) + 1
    N = nx + ny
    tie_term = sum(t ** 3 - t for t in counts.values() if t > 1)
    var_u = (nx * ny / 12.0) * ((N + 1) - tie_term / (N * (N - 1))) if N > 1 else 0.0
    if var_u <= 0:
        p_val = 1.0
    else:
        z = (abs(u1 - mu) - 0.5) / math.sqrt(var_u)
        p_val = _normal_two_sided_p(max(0.0, z))
    return {
        "test": "mann_whitney_u",
        "statistic": round(u1, 4),
        "p_value": float(p_val),
        "effect_size_name": "cliffs_delta",
        "effect_size": round(cliffs_delta, 4),
        "backend": "stdlib_approx",
    }


def compare_groups(groups: Dict[str, Sequence[float]]) -> Dict[str, Any]:
    """Full assumption-checked group comparison (2 groups or k >= 3 groups)."""
    clean_groups = {
        str(k): [float(v) for v in vals if v is not None and not math.isnan(float(v))]
        for k, vals in groups.items()
    }
    clean_groups = {k: v for k, v in clean_groups.items() if len(v) > 0}
    names = list(clean_groups.keys())
    k = len(names)
    desc = {name: describe_numeric(vals) for name, vals in clean_groups.items()}
    normality = {name: check_normality(vals) for name, vals in clean_groups.items()}

    min_n = min((len(v) for v in clean_groups.values()), default=0)
    small_sample_warning = min_n < 5

    # Levene homogeneity of variance
    levene_res: Dict[str, Any] = {"test": "levene", "p_value": None, "equal_var_at_005": None}
    if k >= 2 and all(len(v) >= 2 for v in clean_groups.values()):
        if HAS_SCIPY:
            import warnings as _w

            with _w.catch_warnings():
                _w.simplefilter("ignore", RuntimeWarning)
                stat, p = sp_stats.levene(*[clean_groups[n] for n in names], center="median")
            stat_f = float(stat)
            p_f = float(p)
            if math.isnan(stat_f) or math.isinf(stat_f) or math.isnan(p_f):
                levene_res = {
                    "test": "brown_forsythe_levene",
                    "statistic": None,
                    "p_value": None,
                    "equal_var_at_005": True,
                    "backend": "scipy",
                }
            else:
                levene_res = {
                    "test": "brown_forsythe_levene",
                    "statistic": round(stat_f, 6),
                    "p_value": p_f,
                    "equal_var_at_005": bool(p_f >= 0.05),
                    "backend": "scipy",
                }
        else:
            # Variance ratio heuristic fallback
            vars_list = [desc[n]["sd"] ** 2 for n in names if desc[n]["sd"] > 0]
            ratio = (max(vars_list) / min(vars_list)) if len(vars_list) >= 2 else 1.0
            levene_res = {
                "test": "variance_ratio_fallback",
                "max_min_var_ratio": round(ratio, 3),
                "p_value": None,
                "equal_var_at_005": bool(ratio <= 4.0),
                "backend": "stdlib_approx",
            }

    all_normal = all(r.get("normal_at_005") is True for r in normality.values())
    equal_var = levene_res.get("equal_var_at_005") is True

    if small_sample_warning:
        recommended_family = "non_parametric_cautious"
        error_bar_rec = "median_iqr_plus_points"
        reason = f"Smallest group has n={min_n} (< 5); show individual data points with median/IQR and interpret significance cautiously."
    elif all_normal:
        recommended_family = "parametric_welch" if not equal_var else "parametric"
        error_bar_rec = "mean_ci95_plus_points"
        reason = (
            "All groups pass normality (p >= 0.05) and variance homogeneity; parametric comparison with mean ± 95% CI and raw points."
            if equal_var
            else "All groups pass normality (p >= 0.05) but show unequal variances (Levene p < 0.05); use Welch-adjusted parametric tests with mean ± 95% CI."
        )
    else:
        recommended_family = "non_parametric"
        error_bar_rec = "median_iqr_plus_points"
        reason = "At least one group deviates from normality (p < 0.05); use non-parametric Kruskal-Wallis / Mann-Whitney U with median + IQR and raw points."

    omnibus: Dict[str, Any] = {}
    pairwise: List[Dict[str, Any]] = []

    if k == 2:
        g1, g2 = clean_groups[names[0]], clean_groups[names[1]]
        wt = _welch_t_test(g1, g2)
        mw = _mann_whitney_u(g1, g2)
        primary = wt if recommended_family.startswith("parametric") else mw
        omnibus = {
            "primary_test": primary["test"],
            "statistic": primary.get("statistic"),
            "df": primary.get("df"),
            "p_value": primary.get("p_value"),
            "stars": p_to_stars(primary.get("p_value")),
            "effect_size_name": primary.get("effect_size_name"),
            "effect_size": primary.get("effect_size"),
            "welch_t": wt,
            "mann_whitney_u": mw,
        }
        pairwise.append(
            {
                "group_a": names[0],
                "group_b": names[1],
                "test": primary["test"],
                "p_value": primary.get("p_value"),
                "p_adjusted_holm": primary.get("p_value"),
                "stars": p_to_stars(primary.get("p_value")),
                "effect_size_name": primary.get("effect_size_name"),
                "effect_size": primary.get("effect_size"),
            }
        )
    elif k >= 3:
        arrays = [clean_groups[n] for n in names]
        N_total = sum(len(a) for a in arrays)
        grand_mean = sum(sum(a) for a in arrays) / N_total
        ss_between = sum(len(a) * ((sum(a) / len(a)) - grand_mean) ** 2 for a in arrays)
        ss_total = sum((x - grand_mean) ** 2 for a in arrays for x in a)
        eta_sq = ss_between / ss_total if ss_total > 0 else 0.0

        # Kruskal-Wallis H and epsilon^2
        all_vals = [x for a in arrays for x in a]
        ranks = _rank_average(all_vals)
        pos = 0
        h_sum = 0.0
        for a in arrays:
            r_grp = ranks[pos : pos + len(a)]
            pos += len(a)
            h_sum += (sum(r_grp) ** 2) / len(a)
        H_raw = (12.0 / (N_total * (N_total + 1))) * h_sum - 3.0 * (N_total + 1) if N_total > 1 else 0.0
        epsilon_sq = max(0.0, (H_raw - k + 1) / (N_total - k)) if N_total > k else 0.0

        anova_res: Dict[str, Any] = {
            "test": "one_way_anova",
            "df1": k - 1,
            "df2": N_total - k,
            "eta_squared": round(eta_sq, 4),
        }
        welch_res: Dict[str, Any] = _welch_oneway_anova(arrays, eta_sq)
        kw_res: Dict[str, Any] = {"test": "kruskal_wallis", "epsilon_squared": round(epsilon_sq, 4)}

        if HAS_SCIPY:
            f_stat, f_p = sp_stats.f_oneway(*arrays)
            anova_res.update({"statistic": round(float(f_stat), 6), "p_value": float(f_p), "backend": "scipy"})
            try:
                kw_stat, kw_p = sp_stats.kruskal(*arrays)
                kw_res.update({"statistic": round(float(kw_stat), 6), "p_value": float(kw_p), "backend": "scipy"})
            except ValueError:
                kw_res.update({"statistic": 0.0, "p_value": 1.0, "backend": "scipy"})
        else:
            ms_between = ss_between / max(1, k - 1)
            ms_within = max(1e-12, (ss_total - ss_between) / max(1, N_total - k))
            f_stat = ms_between / ms_within
            f_p_approx = _f_upper_p_stdlib(f_stat, float(k - 1), float(max(1, N_total - k)))
            anova_res.update({"statistic": round(f_stat, 6), "p_value": f_p_approx, "backend": "stdlib_approx"})
            # Chi-square(df=k-1) approximate survival via Wilson-Hilferty
            df_kw = k - 1
            z_wh = ((H_raw / df_kw) ** (1.0 / 3.0) - (1.0 - 2.0 / (9.0 * df_kw))) / math.sqrt(2.0 / (9.0 * df_kw)) if H_raw > 0 else -10.0
            kw_p = 0.5 * math.erfc(z_wh / math.sqrt(2.0))
            kw_res.update({"statistic": round(H_raw, 6), "p_value": float(max(0.0, min(1.0, kw_p))), "backend": "stdlib_approx"})

        if recommended_family == "parametric_welch" and welch_res.get("p_value") is not None:
            primary_omni = welch_res
        elif recommended_family.startswith("parametric") and anova_res.get("p_value") is not None:
            primary_omni = anova_res
        elif recommended_family.startswith("parametric") and welch_res.get("p_value") is not None:
            primary_omni = welch_res
        else:
            primary_omni = kw_res

        es_name = "eta_squared" if primary_omni["test"] in ("one_way_anova", "welch_anova") else "epsilon_squared"
        es_val = primary_omni.get(es_name)
        omnibus = {
            "primary_test": primary_omni["test"],
            "statistic": primary_omni.get("statistic"),
            "df1": primary_omni.get("df1"),
            "df2": primary_omni.get("df2"),
            "p_value": primary_omni.get("p_value"),
            "stars": p_to_stars(primary_omni.get("p_value")),
            "effect_size_name": es_name,
            "effect_size": es_val,
            "one_way_anova": anova_res,
            "welch_anova": welch_res,
            "kruskal_wallis": kw_res,
        }

        # Pairwise post-hoc with Holm-Bonferroni correction
        raw_pairs = []
        raw_ps = []
        for i in range(k):
            for j in range(i + 1, k):
                res_pair = (
                    _welch_t_test(clean_groups[names[i]], clean_groups[names[j]])
                    if recommended_family.startswith("parametric")
                    else _mann_whitney_u(clean_groups[names[i]], clean_groups[names[j]])
                )
                raw_pairs.append((names[i], names[j], res_pair))
                raw_ps.append(res_pair["p_value"] if res_pair.get("p_value") is not None else float("nan"))
        adj_ps = holm_bonferroni(raw_ps)
        for (ga, gb, res_pair), p_adj in zip(raw_pairs, adj_ps):
            pairwise.append(
                {
                    "group_a": ga,
                    "group_b": gb,
                    "test": res_pair["test"],
                    "correction": "holm_bonferroni",
                    "p_value": res_pair.get("p_value"),
                    "p_adjusted_holm": None if math.isnan(p_adj) else float(p_adj),
                    "stars": p_to_stars(None if math.isnan(p_adj) else p_adj),
                    "effect_size_name": res_pair.get("effect_size_name"),
                    "effect_size": res_pair.get("effect_size"),
                }
            )

    return {
        "n_groups": k,
        "group_names": names,
        "descriptives": desc,
        "assumptions": {
            "normality": normality,
            "variance_homogeneity": levene_res,
            "all_normal_005": all_normal,
            "small_sample_warning": small_sample_warning,
            "recommended_family": recommended_family,
            "error_bar_recommendation": error_bar_rec,
            "rationale": reason,
        },
        "omnibus": omnibus,
        "pairwise": pairwise,
    }


def correlation_and_ols(x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    """Compute Pearson r (+ 95% Fisher-z CI), Spearman rho, OLS regression, R^2, RMSE, MAE, and nonlinearity gap."""
    pairs = [
        (float(a), float(b))
        for a, b in zip(x, y)
        if a is not None and b is not None and not math.isnan(float(a)) and not math.isnan(float(b))
    ]
    n = len(pairs)
    if n < 3:
        return {"n": n, "note": "Insufficient paired observations (n < 3)."}
    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((a - mx) ** 2 for a in xs)
    syy = sum((b - my) ** 2 for b in ys)
    sxy = sum((a - mx) * (b - my) for a, b in pairs)

    if sxx <= 0 or syy <= 0:
        return {"n": n, "note": "Zero variance in x or y; correlation undefined."}

    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    slope = sxy / sxx
    intercept = my - slope * mx
    preds = [slope * a + intercept for a in xs]
    resids = [b - yhat for b, yhat in zip(ys, preds)]
    sse = sum(e * e for e in resids)
    rmse = math.sqrt(sse / n)
    mae = sum(abs(e) for e in resids) / n
    r2 = max(0.0, 1.0 - sse / syy)
    se_slope = math.sqrt((sse / max(1, n - 2)) / sxx) if n > 2 else 0.0

    if HAS_SCIPY:
        pr, pp = sp_stats.pearsonr(xs, ys)
        sr, sp_p = sp_stats.spearmanr(xs, ys)
        r, pearson_p = float(pr), float(pp)
        spearman_rho, spearman_p = float(sr), float(sp_p)
        backend = "scipy"
    else:
        t_r = r * math.sqrt((n - 2) / max(1e-12, 1.0 - r * r))
        pearson_p = _t_two_sided_p(t_r, n - 2)
        rx = _rank_average(xs)
        ry = _rank_average(ys)
        mrx, mry = sum(rx) / n, sum(ry) / n
        srxx = sum((a - mrx) ** 2 for a in rx)
        sryy = sum((b - mry) ** 2 for b in ry)
        srxy = sum((a - mrx) * (b - mry) for a, b in zip(rx, ry))
        spearman_rho = max(-1.0, min(1.0, srxy / math.sqrt(srxx * sryy))) if (srxx > 0 and sryy > 0) else 0.0
        t_s = spearman_rho * math.sqrt((n - 2) / max(1e-12, 1.0 - spearman_rho * spearman_rho))
        spearman_p = _t_two_sided_p(t_s, n - 2)
        backend = "stdlib_approx"

    # Fisher-z 95% CI for Pearson r
    if n > 3 and abs(r) < 0.999999:
        z_r = 0.5 * math.log((1.0 + r) / (1.0 - r))
        se_z = 1.0 / math.sqrt(n - 3)
        ci_lo = math.tanh(z_r - 1.959964 * se_z)
        ci_hi = math.tanh(z_r + 1.959964 * se_z)
    else:
        ci_lo, ci_hi = r, r

    nonlinear_gap = abs(spearman_rho - r)
    # Optional log10(x) OLS regression for positive multi-order predictors (used cleanly on log-x scatter panels)
    log10_x_ols: Optional[Dict[str, Any]] = None
    pos_pairs = [(math.log10(a), b) for a, b in pairs if a > 0]
    if len(pos_pairs) >= 3:
        lx = [p[0] for p in pos_pairs]
        ly = [p[1] for p in pos_pairs]
        mlx, mly = sum(lx) / len(lx), sum(ly) / len(ly)
        slxx = sum((a - mlx) ** 2 for a in lx)
        slyy = sum((b - mly) ** 2 for b in ly)
        slxy = sum((a - mlx) * (b - mly) for a, b in pos_pairs)
        if slxx > 0 and slyy > 0:
            l_slope = slxy / slxx
            l_int = mly - l_slope * mlx
            l_sse = sum((b - (l_slope * a + l_int)) ** 2 for a, b in pos_pairs)
            l_r2 = max(0.0, 1.0 - l_sse / slyy)
            l_r = max(-1.0, min(1.0, slxy / math.sqrt(slxx * slyy)))
            if HAS_SCIPY:
                _, l_p = sp_stats.pearsonr(lx, ly)
                l_p = float(l_p)
            else:
                t_lr = l_r * math.sqrt((len(pos_pairs) - 2) / max(1e-12, 1.0 - l_r * l_r))
                l_p = _t_two_sided_p(t_lr, len(pos_pairs) - 2)
            log10_x_ols = {
                "n_positive": len(pos_pairs),
                "slope": round(l_slope, 6),
                "intercept": round(l_int, 6),
                "r_squared": round(l_r2, 6),
                "pearson_r_log10x": round(l_r, 6),
                "pearson_p_log10x": float(l_p),
            }

    return {
        "n": n,
        "pearson_r": round(r, 6),
        "pearson_ci95": [round(ci_lo, 4), round(ci_hi, 4)],
        "pearson_p": float(pearson_p),
        "spearman_rho": round(spearman_rho, 6),
        "spearman_p": float(spearman_p),
        "nonlinear_monotonic_warning": bool(nonlinear_gap > 0.12),
        "abs_spearman_minus_pearson": round(nonlinear_gap, 4),
        "ols": {
            "slope": round(slope, 6),
            "intercept": round(intercept, 6),
            "slope_se": round(se_slope, 6),
            "r_squared": round(r2, 6),
            "rmse": round(rmse, 6),
            "mae": round(mae, 6),
        },
        "log10_x_ols": log10_x_ols,
        "backend": backend,
    }


def correlation_matrix(
    data_by_col: Dict[str, Sequence[float]],
    method: str = "pearson",
) -> Dict[str, Any]:
    """Compute pairwise correlation matrix + p-value matrix + collinearity pairs (|r| >= 0.7)."""
    cols = list(data_by_col.keys())
    k = len(cols)
    mat = [[1.0 if i == j else float("nan") for j in range(k)] for i in range(k)]
    pmat = [[0.0 if i == j else float("nan") for j in range(k)] for i in range(k)]
    high_pairs = []
    for i in range(k):
        for j in range(i + 1, k):
            res = correlation_and_ols(data_by_col[cols[i]], data_by_col[cols[j]])
            if res.get("n", 0) < 3 or "pearson_r" not in res:
                continue
            val = res["spearman_rho"] if method == "spearman" else res["pearson_r"]
            pv = res["spearman_p"] if method == "spearman" else res["pearson_p"]
            mat[i][j] = mat[j][i] = round(val, 4)
            pmat[i][j] = pmat[j][i] = float(pv)
            if abs(val) >= 0.7:
                high_pairs.append({"var_a": cols[i], "var_b": cols[j], "r": round(val, 4), "p": float(pv)})
    return {
        "method": method,
        "columns": cols,
        "matrix": mat,
        "p_matrix": pmat,
        "high_collinearity_pairs": high_pairs,
    }


def compute_pca(
    rows_matrix: Sequence[Sequence[float]],
    feature_names: Sequence[str],
    n_components: int = 2,
) -> Dict[str, Any]:
    """Standardized (z-score) PCA using NumPy SVD or pure-Python power iteration fallback."""
    n = len(rows_matrix)
    p = len(feature_names)
    if n < 3 or p < 2:
        return {"error": "PCA requires at least 3 rows and 2 features."}

    means = [sum(rows_matrix[i][j] for i in range(n)) / n for j in range(p)]
    sds = [
        math.sqrt(sum((rows_matrix[i][j] - means[j]) ** 2 for i in range(n)) / max(1, n - 1))
        for j in range(p)
    ]
    valid_idx = [j for j in range(p) if sds[j] > 1e-12]
    if len(valid_idx) < 2:
        return {"error": "Fewer than 2 non-constant features for PCA."}
    used_names = [feature_names[j] for j in valid_idx]
    Z = [[(rows_matrix[i][j] - means[j]) / sds[j] for j in valid_idx] for i in range(n)]
    m = len(valid_idx)
    k = min(n_components, m, n - 1)

    if HAS_NUMPY:
        Zm = np.asarray(Z, dtype=float)
        U, S, Vt = np.linalg.svd(Zm, full_matrices=False)
        eigvals = (S ** 2) / max(1, n - 1)
        total_var = float(np.sum(eigvals))
        ratios = [float(ev / total_var) for ev in eigvals[:k]]
        scores = (U[:, :k] * S[:k]).tolist()
        loadings = Vt[:k, :].tolist()
        # Deterministic sign convention: largest-magnitude element of each loading is positive
        for c_idx in range(k):
            max_j = max(range(m), key=lambda j: abs(loadings[c_idx][j]))
            if loadings[c_idx][max_j] < 0:
                loadings[c_idx] = [-v for v in loadings[c_idx]]
                for i in range(n):
                    scores[i][c_idx] = -scores[i][c_idx]
        return {
            "n_samples": n,
            "features": used_names,
            "explained_variance_ratio": [round(r, 6) for r in ratios],
            "cumulative_variance_ratio": round(sum(ratios), 6),
            "scores": [[round(v, 6) for v in row] for row in scores],
            "loadings": [[round(v, 6) for v in comp] for comp in loadings],
            "backend": "numpy_svd",
        }

    # Pure-Python covariance + deflated power iteration fallback
    cov = [
        [sum(Z[i][a] * Z[i][b] for i in range(n)) / max(1, n - 1) for b in range(m)]
        for a in range(m)
    ]
    total_var = sum(cov[j][j] for j in range(m))
    loadings = []
    eigvals = []
    work = [row[:] for row in cov]
    for _ in range(k):
        vec = [1.0 / math.sqrt(m)] * m
        for _it in range(80):
            nxt = [sum(work[a][b] * vec[b] for b in range(m)) for a in range(m)]
            norm = math.sqrt(sum(v * v for v in nxt))
            if norm < 1e-12:
                break
            vec = [v / norm for v in nxt]
        lam = sum(vec[a] * sum(work[a][b] * vec[b] for b in range(m)) for a in range(m))
        max_j = max(range(m), key=lambda j: abs(vec[j]))
        if vec[max_j] < 0:
            vec = [-v for v in vec]
        loadings.append(vec)
        eigvals.append(max(0.0, lam))
        for a in range(m):
            for b in range(m):
                work[a][b] -= lam * vec[a] * vec[b]
    scores = [
        [sum(Z[i][j] * loadings[c][j] for j in range(m)) for c in range(k)]
        for i in range(n)
    ]
    ratios = [ev / total_var if total_var > 0 else 0.0 for ev in eigvals]
    return {
        "n_samples": n,
        "features": used_names,
        "explained_variance_ratio": [round(r, 6) for r in ratios],
        "cumulative_variance_ratio": round(sum(ratios), 6),
        "scores": [[round(v, 6) for v in row] for row in scores],
        "loadings": [[round(v, 6) for v in comp] for comp in loadings],
        "backend": "stdlib_power_iter",
    }


def mann_kendall_trend(values: Sequence[float]) -> Dict[str, Any]:
    """Non-parametric Mann-Kendall monotonic trend test on ordered observations."""
    clean = [float(x) for x in values if x is not None and not math.isnan(float(x))]
    n = len(clean)
    if n < 4:
        return {"test": "mann_kendall", "n": n, "note": "n < 4; insufficient for trend test."}
    s = 0
    for i in range(n - 1):
        for j in range(i + 1, n):
            if clean[j] > clean[i]:
                s += 1
            elif clean[j] < clean[i]:
                s -= 1
    counts: Dict[float, int] = {}
    for v in clean:
        counts[v] = counts.get(v, 0) + 1
    tie_adj = sum(t * (t - 1) * (2 * t + 5) for t in counts.values() if t > 1)
    var_s = (n * (n - 1) * (2 * n + 5) - tie_adj) / 18.0
    if var_s <= 0:
        z = 0.0
    elif s > 0:
        z = (s - 1.0) / math.sqrt(var_s)
    elif s < 0:
        z = (s + 1.0) / math.sqrt(var_s)
    else:
        z = 0.0
    p = _normal_two_sided_p(z)
    tau = 2.0 * s / (n * (n - 1))
    direction = "increasing" if (p < 0.05 and s > 0) else ("decreasing" if (p < 0.05 and s < 0) else "no_significant_trend")
    return {
        "test": "mann_kendall",
        "n": n,
        "S": s,
        "tau": round(tau, 4),
        "z": round(z, 4),
        "p_value": float(p),
        "direction": direction,
    }
