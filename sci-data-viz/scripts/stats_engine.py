#!/usr/bin/env python3
"""Orthogonal statistical primitives: descriptives, group tests (ANOVA / Welch / Kruskal + Holm), OLS / log10-x OLS, correlation matrix, PCA, and Mann-Kendall."""

from __future__ import annotations

import math
import sqlite3
import sys
import warnings as _warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from data_io import apply_cleaning_rules, is_missing_token, load_tabular, profile_table, sha256_file, try_parse_float, write_csv  # noqa: E402

import numpy as np  # type: ignore
from scipy import stats as sp_stats  # type: ignore


def _quantile_sorted(vals: Sequence[float], q: float) -> float:
    n = len(vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return vals[0]
    pos = q * (n - 1)
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return vals[lo] if lo == hi else vals[lo] + (pos - lo) * (vals[hi] - vals[lo])


def _rank_average(vals: Sequence[float]) -> List[float]:
    n = len(vals)
    order = sorted(range(n), key=lambda i: vals[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_r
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
    return "*" if p < 0.05 else "ns"


def holm_bonferroni(p_values: Sequence[float]) -> List[float]:
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda x: (math.isnan(x[1]), x[1]))
    adj = [1.0] * m
    run_max = 0.0
    for rank, (orig_idx, p) in enumerate(indexed):
        if math.isnan(p):
            adj[orig_idx] = float("nan")
        else:
            run_max = max(run_max, min(1.0, p * (m - rank)))
            adj[orig_idx] = run_max
    return adj


def describe_numeric(vals: Sequence[float]) -> Dict[str, Any]:
    clean = [float(v) for v in vals if v is not None and not math.isnan(float(v)) and not math.isinf(float(v))]
    n = len(clean)
    if n == 0:
        return {"n": 0}
    s = sorted(clean)
    mean_v = sum(s) / n
    sd_v = math.sqrt(max(0.0, sum((x - mean_v) ** 2 for x in s) / (n - 1))) if n > 1 else 0.0
    sem_v = sd_v / math.sqrt(n) if n > 0 else 0.0
    ci_half = float(sp_stats.t.ppf(0.975, n - 1)) * sem_v if n > 1 else 0.0
    q25, med, q75 = _quantile_sorted(s, 0.25), _quantile_sorted(s, 0.50), _quantile_sorted(s, 0.75)
    return {
        "n": n, "mean": round(mean_v, 6), "sd": round(sd_v, 6), "sem": round(sem_v, 6),
        "ci95_low": round(mean_v - ci_half, 6), "ci95_high": round(mean_v + ci_half, 6), "ci95_half": round(ci_half, 6),
        "min": round(s[0], 6), "q25": round(q25, 6), "median": round(med, 6), "q75": round(q75, 6),
        "iqr": round(q75 - q25, 6), "max": round(s[-1], 6),
    }


def check_normality(vals: Sequence[float]) -> Dict[str, Any]:
    clean = [float(v) for v in vals if v is not None and not math.isnan(float(v))]
    n = len(clean)
    if n < 3:
        return {"n": n, "test": "insufficient_n", "statistic": None, "p_value": None, "normal_at_005": False}
    if max(clean) == min(clean):
        return {"n": n, "test": "constant_values", "statistic": 0.0, "p_value": 1.0, "normal_at_005": True}
    stat, p = sp_stats.shapiro(clean) if n <= 5000 else sp_stats.normaltest(clean)
    tname = "shapiro_wilk" if n <= 5000 else "dagostino_k2"
    return {"n": n, "test": tname, "statistic": round(float(stat), 6), "p_value": float(p), "normal_at_005": bool(p >= 0.05)}


def _welch_oneway_anova(arrays: Sequence[Sequence[float]], eta_sq: float) -> Dict[str, Any]:
    k = len(arrays)
    ns = [len(a) for a in arrays]
    if k < 2 or any(n < 2 for n in ns):
        return {"test": "welch_anova", "statistic": None, "p_value": None, "eta_squared": round(eta_sq, 4)}
    means = [sum(a) / n for a, n in zip(arrays, ns)]
    variances = [sum((x - m) ** 2 for x in a) / (n - 1) for a, m, n in zip(arrays, means, ns)]
    if any(v <= 0.0 for v in variances):
        return {"test": "welch_anova", "statistic": None, "p_value": None, "eta_squared": round(eta_sq, 4)}
    weights = [n / v for n, v in zip(ns, variances)]
    w_sum = sum(weights)
    y_bar_w = sum(w * m for w, m in zip(weights, means)) / w_sum
    num = sum(w * ((m - y_bar_w) ** 2) for w, m in zip(weights, means)) / (k - 1)
    lam = (3.0 / (k * k - 1.0)) * sum(((1.0 - w / w_sum) ** 2) / (n - 1) for w, n in zip(weights, ns))
    den = 1.0 + (2.0 * (k - 2.0) / 3.0) * lam
    f_stat = num / den if den > 0 else 0.0
    df1, df2 = k - 1, (1.0 / lam) if lam > 0 else float(sum(ns) - k)
    return {"test": "welch_anova", "statistic": round(float(f_stat), 6), "df1": df1, "df2": round(float(df2), 3), "p_value": float(sp_stats.f.sf(f_stat, df1, df2)), "eta_squared": round(eta_sq, 4)}


def _welch_t_test(x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    nx, ny = len(x), len(y)
    if nx < 2 or ny < 2:
        return {"test": "welch_t", "statistic": None, "p_value": None}
    mx, my = sum(x) / nx, sum(y) / ny
    vx, vy = sum((v - mx) ** 2 for v in x) / (nx - 1), sum((v - my) ** 2 for v in y) / (ny - 1)
    if vx == 0 and vy == 0:
        return {"test": "welch_t", "statistic": 0.0, "p_value": 1.0 if mx == my else 0.0, "df": nx + ny - 2, "effect_size_name": "cohens_d", "effect_size": 0.0}
    den = ((vx / nx) ** 2) / (nx - 1) + ((vy / ny) ** 2) / (ny - 1)
    df = ((vx / nx + vy / ny) ** 2) / den if den > 0 else nx + ny - 2
    res = sp_stats.ttest_ind(x, y, equal_var=False)
    sp = math.sqrt(((nx - 1) * vx + (ny - 1) * vy) / max(1, nx + ny - 2))
    return {"test": "welch_t", "statistic": round(float(res.statistic), 6), "df": round(df, 3), "p_value": float(res.pvalue), "effect_size_name": "cohens_d", "effect_size": round((mx - my) / sp if sp > 0 else 0.0, 4)}


def _mann_whitney_u(x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    nx, ny = len(x), len(y)
    if nx < 1 or ny < 1:
        return {"test": "mann_whitney_u", "statistic": None, "p_value": None}
    cd = (sum(1 for a in x for b in y if a > b) - sum(1 for a in x for b in y if a < b)) / (nx * ny)
    res = sp_stats.mannwhitneyu(x, y, alternative="two-sided")
    return {"test": "mann_whitney_u", "statistic": round(float(res.statistic), 4), "p_value": float(res.pvalue), "effect_size_name": "cliffs_delta", "effect_size": round(cd, 4)}


def compare_groups(groups: Dict[str, Sequence[float]], requested_test: str = "auto") -> Dict[str, Any]:
    clean_groups = {str(k): [float(v) for v in vals if v is not None and not math.isnan(float(v))] for k, vals in groups.items()}
    clean_groups = {k: v for k, v in clean_groups.items() if v}
    names = list(clean_groups.keys())
    k = len(names)
    desc = {n: describe_numeric(v) for n, v in clean_groups.items()}
    normality = {n: check_normality(v) for n, v in clean_groups.items()}
    min_n = min((len(v) for v in clean_groups.values()), default=0)
    small_n = min_n < 5

    levene_res: Dict[str, Any] = {"test": "brown_forsythe_levene", "p_value": None, "equal_var_at_005": None}
    if k >= 2 and all(len(v) >= 2 for v in clean_groups.values()):
        with _warnings.catch_warnings():
            _warnings.simplefilter("ignore", RuntimeWarning)
            st, pv = sp_stats.levene(*[clean_groups[n] for n in names], center="median")
        sf, pf = float(st), float(pv)
        levene_res = (
            {"test": "brown_forsythe_levene", "statistic": None, "p_value": None, "equal_var_at_005": True}
            if (math.isnan(sf) or math.isinf(sf) or math.isnan(pf))
            else {"test": "brown_forsythe_levene", "statistic": round(sf, 6), "p_value": pf, "equal_var_at_005": bool(pf >= 0.05)}
        )

    all_normal = all(r.get("normal_at_005") is True for r in normality.values())
    equal_var = levene_res.get("equal_var_at_005") is True
    req = str(requested_test or "auto").lower().strip()
    if req in ("welch", "welch_anova", "welch_t"):
        rec_fam, eb_rec = "parametric_welch", "mean_ci95_plus_points"
    elif req in ("anova", "one_way_anova", "parametric"):
        rec_fam, eb_rec = "parametric", "mean_ci95_plus_points"
    elif req in ("kruskal", "kruskal_wallis", "mann_whitney", "mann_whitney_u", "non_parametric"):
        rec_fam, eb_rec = "non_parametric", "median_iqr_plus_points"
    elif small_n:
        rec_fam, eb_rec = "non_parametric_cautious", "median_iqr_plus_points"
    elif all_normal:
        rec_fam, eb_rec = ("parametric_welch" if not equal_var else "parametric"), "mean_ci95_plus_points"
    else:
        rec_fam, eb_rec = "non_parametric", "median_iqr_plus_points"

    omnibus: Dict[str, Any] = {}
    pairwise: List[Dict[str, Any]] = []
    if k == 2:
        wt, mw = _welch_t_test(clean_groups[names[0]], clean_groups[names[1]]), _mann_whitney_u(clean_groups[names[0]], clean_groups[names[1]])
        prim = wt if rec_fam.startswith("parametric") else mw
        omnibus = {"primary_test": prim["test"], "statistic": prim.get("statistic"), "df": prim.get("df"), "p_value": prim.get("p_value"), "stars": p_to_stars(prim.get("p_value")), "effect_size_name": prim.get("effect_size_name"), "effect_size": prim.get("effect_size"), "welch_t": wt, "mann_whitney_u": mw}
        pairwise.append({"group_a": names[0], "group_b": names[1], "test": prim["test"], "p_value": prim.get("p_value"), "p_adjusted_holm": prim.get("p_value"), "stars": p_to_stars(prim.get("p_value")), "effect_size_name": prim.get("effect_size_name"), "effect_size": prim.get("effect_size")})
    elif k >= 3:
        arrays = [clean_groups[n] for n in names]
        N_tot = sum(len(a) for a in arrays)
        gmean = sum(sum(a) for a in arrays) / N_tot
        ss_b = sum(len(a) * ((sum(a) / len(a)) - gmean) ** 2 for a in arrays)
        ss_t = sum((x - gmean) ** 2 for a in arrays for x in a)
        eta_sq = ss_b / ss_t if ss_t > 0 else 0.0
        ranks = _rank_average([x for a in arrays for x in a])
        pos, h_sum = 0, 0.0
        for a in arrays:
            h_sum += (sum(ranks[pos : pos + len(a)]) ** 2) / len(a)
            pos += len(a)
        H_raw = (12.0 / (N_tot * (N_tot + 1))) * h_sum - 3.0 * (N_tot + 1) if N_tot > 1 else 0.0
        eps_sq = max(0.0, (H_raw - k + 1) / (N_tot - k)) if N_tot > k else 0.0

        fs, fp = sp_stats.f_oneway(*arrays)
        anova_res: Dict[str, Any] = {"test": "one_way_anova", "df1": k - 1, "df2": N_tot - k, "statistic": round(float(fs), 6), "p_value": float(fp), "eta_squared": round(eta_sq, 4)}
        welch_res = _welch_oneway_anova(arrays, eta_sq)
        try:
            ks, kp = sp_stats.kruskal(*arrays)
            kw_res: Dict[str, Any] = {"test": "kruskal_wallis", "statistic": round(float(ks), 6), "p_value": float(kp), "epsilon_squared": round(eps_sq, 4)}
        except ValueError:
            kw_res = {"test": "kruskal_wallis", "statistic": 0.0, "p_value": 1.0, "epsilon_squared": round(eps_sq, 4)}

        if rec_fam == "parametric_welch" and welch_res.get("p_value") is not None:
            p_omni = welch_res
        elif rec_fam.startswith("parametric") and anova_res.get("p_value") is not None:
            p_omni = anova_res
        elif rec_fam.startswith("parametric") and welch_res.get("p_value") is not None:
            p_omni = welch_res
        else:
            p_omni = kw_res
        es_name = "eta_squared" if p_omni["test"] in ("one_way_anova", "welch_anova") else "epsilon_squared"
        omnibus = {"primary_test": p_omni["test"], "statistic": p_omni.get("statistic"), "df1": p_omni.get("df1"), "df2": p_omni.get("df2"), "p_value": p_omni.get("p_value"), "stars": p_to_stars(p_omni.get("p_value")), "effect_size_name": es_name, "effect_size": p_omni.get(es_name), "one_way_anova": anova_res, "welch_anova": welch_res, "kruskal_wallis": kw_res}

        raw_pairs, raw_ps = [], []
        for i in range(k):
            for j in range(i + 1, k):
                rp = _welch_t_test(clean_groups[names[i]], clean_groups[names[j]]) if rec_fam.startswith("parametric") else _mann_whitney_u(clean_groups[names[i]], clean_groups[names[j]])
                raw_pairs.append((names[i], names[j], rp))
                raw_ps.append(rp["p_value"] if rp.get("p_value") is not None else float("nan"))
        for (ga, gb, rp), padj in zip(raw_pairs, holm_bonferroni(raw_ps)):
            pa = None if math.isnan(padj) else float(padj)
            pairwise.append({"group_a": ga, "group_b": gb, "test": rp["test"], "correction": "holm_bonferroni", "p_value": rp.get("p_value"), "p_adjusted_holm": pa, "stars": p_to_stars(pa), "effect_size_name": rp.get("effect_size_name"), "effect_size": rp.get("effect_size")})

    return {"n_groups": k, "group_names": names, "descriptives": desc, "assumptions": {"normality": normality, "variance_homogeneity": levene_res, "all_normal_005": all_normal, "small_sample_warning": small_n, "recommended_family": rec_fam, "error_bar_recommendation": eb_rec}, "omnibus": omnibus, "pairwise": pairwise}


def correlation_and_ols(x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    pairs = [(float(a), float(b)) for a, b in zip(x, y) if a is not None and b is not None and not math.isnan(float(a)) and not math.isnan(float(b))]
    n = len(pairs)
    if n < 3:
        return {"n": n, "note": "Insufficient paired observations (n < 3)."}
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    mx, my = sum(xs) / n, sum(ys) / n
    sxx, syy = sum((a - mx) ** 2 for a in xs), sum((b - my) ** 2 for b in ys)
    sxy = sum((a - mx) * (b - my) for a, b in pairs)
    if sxx <= 0 or syy <= 0:
        return {"n": n, "note": "Zero variance in x or y; correlation undefined."}

    slope = sxy / sxx
    intercept = my - slope * mx
    resids = [b - (slope * a + intercept) for a, b in pairs]
    sse = sum(e * e for e in resids)
    rmse, mae = math.sqrt(sse / n), sum(abs(e) for e in resids) / n
    r2 = max(0.0, 1.0 - sse / syy)
    se_slope = math.sqrt((sse / max(1, n - 2)) / sxx) if n > 2 else 0.0
    pr, pp = sp_stats.pearsonr(xs, ys)
    sr, sp_p = sp_stats.spearmanr(xs, ys)
    r, pearson_p, rho, spearman_p = float(pr), float(pp), float(sr), float(sp_p)

    if n > 3 and abs(r) < 0.999999:
        z = 0.5 * math.log((1.0 + r) / (1.0 - r))
        se_z = 1.0 / math.sqrt(n - 3)
        r_ci = [round(math.tanh(z - 1.96 * se_z), 4), round(math.tanh(z + 1.96 * se_z), 4)]
    else:
        r_ci = [round(r, 4), round(r, 4)]

    out: Dict[str, Any] = {
        "n": n, "pearson_r": round(r, 6), "pearson_r_ci95": r_ci, "pearson_p": pearson_p,
        "spearman_rho": round(rho, 6), "spearman_p": spearman_p,
        "ols": {"slope": round(slope, 6), "slope_se": round(se_slope, 6), "intercept": round(intercept, 6), "r_squared": round(r2, 6), "rmse": round(rmse, 6), "mae": round(mae, 6)},
    }
    pos_pairs = [(math.log10(a), b) for a, b in pairs if a > 0]
    if len(pos_pairs) >= 3:
        nl = len(pos_pairs)
        lxs, lys = [p[0] for p in pos_pairs], [p[1] for p in pos_pairs]
        mlx, mly = sum(lxs) / nl, sum(lys) / nl
        lsxx, lsyy = sum((a - mlx) ** 2 for a in lxs), sum((b - mly) ** 2 for b in lys)
        if lsxx > 0 and lsyy > 0:
            lsxy = sum((a - mlx) * (b - mly) for a, b in pos_pairs)
            lslp = lsxy / lsxx
            lint = mly - lslp * mlx
            lsse = sum((b - (lslp * a + lint)) ** 2 for a, b in pos_pairs)
            lr = max(-1.0, min(1.0, lsxy / math.sqrt(lsxx * lsyy)))
            out["log10_x_ols"] = {"n_positive_x": nl, "slope": round(lslp, 6), "intercept": round(lint, 6), "pearson_r_log10x": round(lr, 6), "r_squared": round(max(0.0, 1.0 - lsse / lsyy), 6), "rmse": round(math.sqrt(lsse / nl), 6)}
    return out


def correlation_matrix(cols_data: Dict[str, Sequence[float]], method: str = "pearson") -> Dict[str, Any]:
    names = list(cols_data.keys())
    m = len(names)
    mat = [[1.0 if i == j else float("nan") for j in range(m)] for i in range(m)]
    pmat = [[0.0 if i == j else float("nan") for j in range(m)] for i in range(m)]
    for i in range(m):
        for j in range(i + 1, m):
            res = correlation_and_ols(cols_data[names[i]], cols_data[names[j]])
            if res.get("n", 0) < 3 or "pearson_r" not in res:
                continue
            val = res["spearman_rho"] if method == "spearman" else res["pearson_r"]
            pv = res["spearman_p"] if method == "spearman" else res["pearson_p"]
            mat[i][j] = mat[j][i] = round(val, 4)
            pmat[i][j] = pmat[j][i] = float(pv)
    return {"method": method, "columns": names, "matrix": mat, "p_matrix": pmat}


def compute_pca(rows_numeric: Sequence[Sequence[float]], feature_names: Sequence[str], n_components: int = 2) -> Dict[str, Any]:
    n, p = len(rows_numeric), len(feature_names)
    if n < 3 or p < 2:
        return {"error": "PCA requires at least 3 rows and 2 features."}
    means = [sum(rows_numeric[i][j] for i in range(n)) / n for j in range(p)]
    sds = [math.sqrt(sum((rows_numeric[i][j] - means[j]) ** 2 for i in range(n)) / max(1, n - 1)) for j in range(p)]
    valid_idx = [j for j in range(p) if sds[j] > 1e-12]
    if len(valid_idx) < 2:
        return {"error": "Fewer than 2 non-constant features for PCA."}
    used_names = [feature_names[j] for j in valid_idx]
    Zm = np.asarray([[(rows_numeric[i][j] - means[j]) / sds[j] for j in valid_idx] for i in range(n)], dtype=float)
    m = len(valid_idx)
    k = min(n_components, m, n - 1)
    U, S, Vt = np.linalg.svd(Zm, full_matrices=False)
    eigvals = (S ** 2) / max(1, n - 1)
    tot_var = float(np.sum(eigvals)) or 1.0
    evr = [float(ev / tot_var) for ev in eigvals[:k]]
    scores = (U[:, :k] * S[:k]).tolist()
    loadings = Vt[:k, :].tolist()
    for c in range(k):
        if loadings[c][max(range(m), key=lambda j: abs(loadings[c][j]))] < 0:
            loadings[c] = [-v for v in loadings[c]]
            for i in range(n):
                scores[i][c] = -scores[i][c]
    return {
        "n_samples": n, "features": used_names, "standardized": True,
        "explained_variance_ratio": [round(r, 6) for r in evr],
        "cumulative_variance_ratio": round(sum(evr), 6),
        "scores": [[round(v, 6) for v in row] for row in scores],
        "loadings": [[round(v, 6) for v in comp] for comp in loadings],
    }


def mann_kendall_trend(y_ordered: Sequence[float]) -> Dict[str, Any]:
    clean = [float(v) for v in y_ordered if v is not None and not math.isnan(float(v))]
    n = len(clean)
    if n < 4:
        return {"n": n, "note": "n < 4; insufficient points for Mann-Kendall trend test."}
    s = 0
    for i in range(n - 1):
        for j in range(i + 1, n):
            s += 1 if clean[j] > clean[i] else (-1 if clean[j] < clean[i] else 0)
    var_s = n * (n - 1) * (2 * n + 5) / 18.0
    z = (s - 1) / math.sqrt(var_s) if s > 0 else ((s + 1) / math.sqrt(var_s) if s < 0 else 0.0)
    tau = s / (0.5 * n * (n - 1))
    return {"test": "mann_kendall", "n": n, "s_statistic": s, "tau": round(tau, 4), "z": round(z, 4), "p_value": math.erfc(abs(z) / math.sqrt(2.0)), "direction": "increasing" if tau > 0 else ("decreasing" if tau < 0 else "flat")}


def run_targeted_analysis(
    data_path: str | Path,
    *,
    fmt: Optional[str] = None,
    table: Optional[str] = None,
    sql: Optional[str] = None,
    cleaning_rules: Optional[Dict[str, Any]] = None,
    target_cols: Optional[Sequence[str]] = None,
    group_pairs: Optional[Sequence[Tuple[str, str, str]]] = None,
    scatter_pairs: Optional[Sequence[Tuple[str, str]]] = None,
    cleaned_csv_out: Optional[Path] = None,
) -> Dict[str, Any]:
    sql_log: List[Dict[str, Any]] = []
    p_data = Path(data_path)
    try:
        raw = load_tabular(data_path, fmt=fmt, table=table, sql=sql)
        if raw.get("sql"):
            sql_log.append({"sql": raw["sql"], "status": "empty" if raw["n_rows"] == 0 else "ok", "rows_returned": raw["n_rows"], "columns": raw["columns"]})
    except (sqlite3.Error, ValueError) as exc:
        if sql or p_data.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            em = str(exc)
            sql_log.append({"sql": sql or f'SELECT * FROM "{table}"', "status": "error", "error": em, "rows_returned": 0})
            return {
                "status": "query_failed", "error": em,
                "source": {"path": str(p_data), "sha256": sha256_file(p_data) if p_data.exists() else None, "format": "sqlite", "table": table, "sql": sql},
                "sql_log": sql_log, "cleaning": {"n_raw": 0, "n_clean": 0, "rules_applied": cleaning_rules or {}, "change_log": [], "cleaned_csv_path": None},
                "descriptives": {}, "group_comparisons": {}, "regressions": [],
            }
        raise

    raw_prof = profile_table(raw["columns"], raw["rows"])
    cleaned = apply_cleaning_rules(raw["columns"], raw["rows"], cleaning_rules or {})
    clean_prof = profile_table(cleaned["columns"], cleaned["rows"])
    if cleaned_csv_out is not None:
        write_csv(cleaned_csv_out, cleaned["columns"], cleaned["rows"])

    high_miss = set(clean_prof.get("high_missing_columns") or [])
    cols_to_desc = [c for c in (target_cols or clean_prof["numeric_columns"]) if c in cleaned["columns"]]
    descriptives: Dict[str, Any] = {}
    for col in cols_to_desc:
        vals = [f for r in cleaned["rows"] if (res := try_parse_float(r.get(col)))[1] and (f := res[0]) is not None]
        if vals:
            d_obj = describe_numeric(vals)
            if col in high_miss:
                d_obj["inferential_blocked"] = True
            descriptives[col] = d_obj

    group_comparisons: Dict[str, Any] = {}
    for gcol, mcol, req_test in (group_pairs or []):
        if gcol in cleaned["columns"] and mcol in cleaned["columns"] and mcol not in high_miss:
            grp: Dict[str, List[float]] = {}
            for r in cleaned["rows"]:
                gv = r.get(gcol)
                f, ok = try_parse_float(r.get(mcol))
                if not is_missing_token(gv) and ok and f is not None:
                    grp.setdefault(str(gv).strip(), []).append(f)
            if len(grp) >= 2:
                group_comparisons[f"{mcol}__by__{gcol}"] = compare_groups(grp, requested_test=req_test)

    regressions: List[Dict[str, Any]] = []
    for sx, sy in (scatter_pairs or []):
        if sx in cleaned["columns"] and sy in cleaned["columns"] and sx not in high_miss and sy not in high_miss:
            xs, ys = [], []
            for r in cleaned["rows"]:
                fx, okx = try_parse_float(r.get(sx))
                fy, oky = try_parse_float(r.get(sy))
                if okx and oky and fx is not None and fy is not None:
                    xs.append(fx)
                    ys.append(fy)
            if len(xs) >= 3:
                regressions.append({"x": sx, "y": sy, **correlation_and_ols(xs, ys)})

    cens_sum = {c["name"]: {"n_censored": c["n_censored"], "samples": c.get("censored_samples", [])} for c in clean_prof.get("columns", []) if int(c.get("n_censored", 0)) > 0}
    return {
        "status": "empty" if raw["n_rows"] == 0 else "ok",
        "source": {"path": raw["path"], "sha256": raw["sha256"], "format": raw["format"], "encoding": raw["encoding"], "table": raw.get("table"), "sql": raw.get("sql"), "stripped_preamble_lines": raw.get("stripped_preamble_lines", []), "stripped_footer_lines": raw.get("stripped_footer_lines", []), "load_warnings": raw["warnings"]},
        "sql_log": sql_log, "exact_duplicate_rows": raw_prof["exact_duplicate_rows"],
        "cleaning": {"n_raw": cleaned["n_raw"], "n_clean": cleaned["n_clean"], "rules_applied": cleaned["rules_applied"], "unit_conversions": cleaned.get("unit_conversions", []), "change_log": cleaned["change_log"], "cleaned_csv_path": str(cleaned_csv_out) if cleaned_csv_out else None},
        "high_missing_columns": sorted(high_miss), "censored_summary": cens_sum,
        "descriptives": descriptives, "group_comparisons": group_comparisons, "regressions": regressions,
    }
