"""Assumption-first, design-aware scientific statistical analysis engine."""

from __future__ import annotations

import bisect
import math
import random
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .math_core import (
    adjust_pvalues, bootstrap_ci, chi2_sf, excess_kurtosis_g2, f_sf, fisher_exact_2x2,
    hodges_lehmann_paired_ci, hodges_lehmann_two_sample_ci, is_finite, mad_raw, mat_invert,
    mean, median, newcombe_wilson_rd_ci, noncentral_t_ci_for_smd, norm_ppf, norm_sf,
    quantile, rankdata, shapiro_wilk, skewness_g1, sp_stats, stdev, studentized_range_ppf,
    studentized_range_sf, t_ppf, t_sf_two_sided, variance, wilson_ci,
)


def _clean_float(x: Any) -> Optional[float]:
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def _ci(a: Optional[float], b: Optional[float]) -> List[Optional[float]]:
    return [_ro(a), _ro(b)]


def _ro(x: Optional[float], digits: int = 6) -> Optional[float]:
    return round(float(x), digits) if (x is not None and is_finite(x)) else None


def _rp(p: Optional[float]) -> Optional[float]:
    if p is None or not is_finite(p):
        return None
    pf = min(1.0, max(0.0, float(p)))
    return 1e-300 if pf < 1e-300 else (round(pf, 8) if pf >= 1e-4 else float(f"{pf:.6e}"))


def _fp(p: Optional[float]) -> str:
    if p is None or not is_finite(p):
        return "NA"
    return "<1e-300 (<0.0001)" if p <= 1e-300 else (f"{p:.2e} (<0.0001)" if p < 1e-4 else f"{p:.4f}")


def _mag(val: Optional[float], cuts: Sequence[Tuple[float, str]], tail: str) -> str:
    if val is None or not is_finite(val):
        return "uncomputable"
    av = abs(float(val))
    return next((lbl for thr, lbl in cuts if av < thr), tail)


_MD = ((0.2, "negligible (<0.2)"), (0.5, "small (0.2-0.5)"), (0.8, "medium (0.5-0.8)"))
_MC = ((0.147, "negligible (<0.147)"), (0.33, "small (0.147-0.33)"), (0.474, "medium (0.33-0.474)"))
_MR = ((0.1, "negligible (<0.1)"), (0.3, "small (0.1-0.3)"), (0.5, "moderate (0.3-0.5)"))
_ME = ((0.01, "negligible (<0.01)"), (0.06, "small (0.01-0.06)"), (0.14, "medium (0.06-0.14)"))
_UNSP = "unspecified (requires human confirmation)"


def _practical_normality(n: int, sw_p: float, skew: float, kurt: float, alpha: float = 0.05) -> Tuple[bool, str]:
    if n < 3:
        return False, "n < 3: insufficient sample size."
    shape_ok = (is_finite(skew) and abs(skew) < 2.0) and ((not is_finite(kurt)) or abs(kurt) < 7.0)
    if n > 200:
        return (True, f"Large n={n}: practical normality holds.") if shape_ok else (False, f"Non-normal shape (skew={skew:.2f}).")
    return (True, f"SW p={_fp(sw_p)} >= {alpha}.") if (is_finite(sw_p) and sw_p >= alpha) else (False, f"SW p={_fp(sw_p)} < {alpha} (skew={skew:.2f}).")


def _ci_p_ok(lo: Optional[float], hi: Optional[float], pv: Optional[float], alpha: float = 0.05) -> Dict[str, Any]:
    if lo is None or hi is None or pv is None or not all(is_finite(v) for v in (lo, hi, pv)):
        return {"checked": False, "consistent": None, "note": "Missing CI or p."}
    excl, sig = (lo > 0.0) or (hi < 0.0), pv < alpha
    return {"checked": True, "ci_excludes_null": excl, "p_below_alpha": sig, "consistent": excl == sig, "note": f"CI [{lo:.4g}, {hi:.4g}] vs p={_fp(pv)}."}


def _t_test_dict(label: str, diff: float, se: float, df: float, alpha: float, degen_status: str) -> Dict[str, Any]:
    if se <= 1e-18:
        z = abs(diff) <= 1e-18
        return {"test": label, "status": degen_status, "t": 0.0 if z else None, "df": _ro(df, 4), "p_value": 1.0 if z else None, "mean_diff": _ro(diff), "mean_diff_ci": _ci(diff, diff)}
    tv, pv, hw = diff / se, t_sf_two_sided(diff / se, df), t_ppf(1.0 - alpha / 2.0, df) * se
    return {"test": label, "status": "ok", "t": _ro(tv), "df": _ro(df, 4), "p_value": _rp(pv), "mean_diff": _ro(diff), "se_diff": _ro(se), "mean_diff_ci": _ci(diff - hw, diff + hw), "ci_p_consistency": _ci_p_ok(diff - hw, diff + hw, pv, alpha)}


def describe_vector(raw_values: Sequence[Any], name: str = "value", unit: Optional[str] = None, alpha: float = 0.05, seed: int = 42, n_boot: int = 1000) -> Dict[str, Any]:
    nt, vals = len(raw_values), [v for v in (_clean_float(x) for x in raw_values) if v is not None]
    nv, nm, us = len(vals), nt - len(vals), unit or _UNSP
    base: Dict[str, Any] = {"variable": name, "unit": us, "n_total": nt, "n_valid": nv, "n_missing": nm, "missing_pct": round((100.0 * nm / nt) if nt else 0.0, 4)}
    if nv == 0:
        return {**base, "status": "all_missing", "recommended_summary_format": "uncomputable"}

    sv, m = sorted(vals), mean(vals)
    sd = stdev(vals, ddof=1) if nv >= 2 else float("nan")
    se = (sd / math.sqrt(nv)) if (nv >= 2 and is_finite(sd)) else float("nan")
    hw_m = t_ppf(1.0 - alpha / 2.0, nv - 1) * se if (nv >= 2 and is_finite(se) and se > 0.0) else None
    mci = _ci(m - hw_m, m + hw_m) if hw_m is not None else (_ci(m, m) if (nv >= 2 and is_finite(sd) and sd == 0.0) else [None, None])
    q1, med, q3 = quantile(sv, 0.25), quantile(sv, 0.5), quantile(sv, 0.75)
    med_ci = _ci(*bootstrap_ci(lambda a: median(a), [vals], n_boot=n_boot, alpha=alpha, seed=seed)[:2]) if (nv >= 3 and sv[0] != sv[-1]) else _ci(med, med)

    sk, ku = (skewness_g1(vals) if nv >= 3 else float("nan")), (excess_kurtosis_g2(vals) if nv >= 4 else float("nan"))
    sww, swp = shapiro_wilk(vals) if 3 <= nv <= 5000 else (float("nan"), float("nan"))
    nok, nnote = _practical_normality(nv, swp, sk, ku, alpha=alpha)
    zv = bool(nv >= 2 and is_finite(sd) and sd == 0.0)
    sym = nok and (not is_finite(sk) or abs(sk) < 1.0) and (not is_finite(ku) or abs(ku) < 3.0) and not (nv > 200 and is_finite(swp) and swp < alpha and q1 == sv[0] and is_finite(sk) and abs(sk) >= 0.75)

    return {
        **base, "status": "zero_variance" if zv else "ok", "zero_variance": zv, "mean": _ro(m), "sd_ddof1": _ro(sd), "se": _ro(se), "mean_ci": mci,
        "median": _ro(med), "median_ci_bootstrap": med_ci, "q1": _ro(q1), "q3": _ro(q3), "iqr": _ro(q3 - q1), "mad": _ro(mad_raw(vals)),
        "min": _ro(sv[0]), "max": _ro(sv[-1]), "range": _ro(sv[-1] - sv[0]), "skewness_g1": _ro(sk), "excess_kurtosis_g2": _ro(ku),
        "cv": _ro((sd / abs(m)) if (is_finite(sd) and abs(m) > 1e-12) else None),
        "normality": {"test": "Shapiro-Wilk" if 3 <= nv <= 5000 else "not_applicable", "W": _ro(sww), "p_value": _rp(swp), "practically_normal": nok, "note": nnote},
        "recommended_summary_format": "mean_sd" if (sym and not zv) else "median_iqr",
    }


def levene_brown_forsythe(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    vg = [list(g) for g in groups if len(g) >= 2]
    k, nt, lbl = len(vg), sum(len(g) for g in vg), "Levene (Brown-Forsythe, center=median)"
    if k < 2 or nt <= k:
        return {"test": lbl, "status": "insufficient_data", "F": None, "df1": None, "df2": None, "p_value": None}
    st, p = sp_stats.levene(*vg, center="median")
    if math.isfinite(float(st)) and math.isfinite(float(p)):
        return {"test": lbl, "status": "ok", "F": _ro(float(st)), "df1": k - 1, "df2": nt - k, "p_value": _rp(float(p))}
    meds = [median(g) for g in vg]
    za = [abs(x - med) for g, med in zip(vg, meds) for x in g]
    ssb = sum(len(g) * (mean([abs(x - med) for x in g]) - mean(za)) ** 2 for g, med in zip(vg, meds))
    return {"test": lbl, "status": "degenerate_zero_within_dispersion", "F": 0.0 if ssb <= 1e-18 else None, "df1": k - 1, "df2": nt - k, "p_value": 1.0 if ssb <= 1e-18 else 0.0}


def check_group_assumptions(grouped: Dict[str, List[float]], alpha: float = 0.05) -> Dict[str, Any]:
    names, ns = list(grouped.keys()), {g: len(v) for g, v in grouped.items()}
    vmap = {g: (variance(v, ddof=1) if len(v) >= 2 else float("nan")) for g, v in grouped.items()}
    zv_g = [g for g, v in vmap.items() if is_finite(v) and v <= 1e-18]
    nbg, all_n = {}, True
    for g, vals in grouped.items():
        n = len(vals)
        sk, ku = (skewness_g1(vals) if n >= 3 else float("nan")), (excess_kurtosis_g2(vals) if n >= 4 else float("nan"))
        sww, swp = shapiro_wilk(vals) if 3 <= n <= 5000 else (float("nan"), float("nan"))
        ok, note = _practical_normality(n, swp, sk, ku, alpha=alpha)
        all_n = all_n and ok
        nbg[g] = {"n": n, "W": _ro(sww), "p_value": _rp(swp), "skewness_g1": _ro(sk), "excess_kurtosis_g2": _ro(ku), "practically_normal": ok, "note": note}
    lev = levene_brown_forsythe([grouped[g] for g in names])
    pv = [v for v in vmap.values() if is_finite(v) and v > 0.0]
    vr, lp = ((max(pv) / min(pv)) if len(pv) >= 2 else None), lev.get("p_value")
    mn, mx = (min(ns.values()), max(ns.values())) if ns else (0, 0)
    return {
        "n_groups": len(names), "group_sizes": ns, "min_group_n": mn, "balanced_design": (mx / max(1, mn)) <= 1.5 if mn > 0 else False,
        "insufficient_n_groups": [g for g, n in ns.items() if n < 3], "zero_variance_groups": zv_g, "normality_by_group": nbg,
        "all_groups_practically_normal": all_n, "homogeneity_of_variance": lev, "variance_ratio_max_to_min": _ro(vr, 4),
        "homoscedastic": bool((lp is None or lp >= alpha) and (vr is None or vr <= 4.0) and not zv_g),
    }


def _hedges_g_ind(x1: Sequence[float], x2: Sequence[float], welch: bool = True) -> Tuple[float, float, float]:
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2:
        return float("nan"), float("nan"), float("nan")
    v1, v2, diff, df = variance(x1, ddof=1), variance(x2, ddof=1), mean(x1) - mean(x2), n1 + n2 - 2
    den = math.sqrt(0.5 * (v1 + v2)) if welch else math.sqrt(((n1 - 1) * v1 + (n2 - 1) * v2) / df)
    if den <= 1e-18:
        return (0.0 if abs(diff) <= 1e-18 else float("nan")), float("nan"), float("nan")
    d = diff / den
    g = (1.0 - 3.0 / (4.0 * df - 1.0)) * d
    return g, d, math.sqrt((n1 + n2) / (n1 * n2) + (g * g) / (2.0 * (n1 + n2)))


def _cliffs_delta(x1: Sequence[float], x2: Sequence[float]) -> float:
    n1, n2 = len(x1), len(x2)
    if n1 == 0 or n2 == 0:
        return float("nan")
    s2 = sorted(x2)
    return sum(bisect.bisect_left(s2, a) - (n2 - bisect.bisect_right(s2, a)) for a in x1) / (n1 * n2)


def _hl_fast(x1: Sequence[float], x2: Sequence[float], seed: int = 42) -> float:
    n1, n2 = len(x1), len(x2)
    if n1 == 0 or n2 == 0:
        return float("nan")
    if n1 * n2 <= 25000:
        return float(np.median(np.subtract.outer(np.asarray(x1, dtype=float), np.asarray(x2, dtype=float))))
    rng = random.Random(seed)
    return median([x1[rng.randrange(n1)] - x2[rng.randrange(n2)] for _ in range(25000)])


def _mwu_core(x1: Sequence[float], x2: Sequence[float]) -> Dict[str, Any]:
    n1, n2 = len(x1), len(x2)
    if n1 == 0 or n2 == 0:
        return {"status": "insufficient_data"}
    ranks, ties = rankdata(list(x1) + list(x2))
    u1 = sum(ranks[:n1]) - n1 * (n1 + 1) / 2.0
    res = sp_stats.mannwhitneyu(x1, x2, alternative="two-sided")
    pv = float(res.pvalue)
    if not math.isfinite(pv):
        return {"test": "Mann-Whitney U test", "status": "degenerate_all_tied", "U1": _ro(u1), "U_min": _ro(min(u1, n1 * n2 - u1)), "p_value": 1.0, "rank_biserial_r": 0.0, "ties_present": True}
    return {"test": "Mann-Whitney U test", "status": "ok", "U1": _ro(float(res.statistic)), "U_min": _ro(min(u1, n1 * n2 - u1)), "p_value": _rp(pv), "rank_biserial_r": _ro((2.0 * u1) / (n1 * n2) - 1.0), "ties_present": bool(ties)}


def _norm_forced(forced: Optional[str], aliases: Dict[str, str]) -> Optional[str]:
    if not forced:
        return None
    return aliases.get(str(forced).strip().lower().replace("-", "_").replace(" ", "_").strip("_"))


def compare_two_groups(group1_name: str, x1_raw: Sequence[Any], group2_name: str, x2_raw: Sequence[Any], outcome_name: str = "outcome", unit: Optional[str] = None, alpha: float = 0.05, seed: int = 42, n_boot: int = 1500, forced_method: Optional[str] = None) -> Dict[str, Any]:
    x1, x2 = [v for v in (_clean_float(x) for x in x1_raw) if v is not None], [v for v in (_clean_float(x) for x in x2_raw) if v is not None]
    n1, n2, us = len(x1), len(x2), unit or _UNSP
    desc = {group1_name: describe_vector(x1_raw, name=f"{outcome_name} [{group1_name}]", unit=us, alpha=alpha, seed=seed, n_boot=min(n_boot, 1000)), group2_name: describe_vector(x2_raw, name=f"{outcome_name} [{group2_name}]", unit=us, alpha=alpha, seed=seed + 1, n_boot=min(n_boot, 1000))}
    if n1 < 2 or n2 < 2:
        return {"design": "two_independent_groups", "status": "blocked_insufficient_n", "groups": [group1_name, group2_name], "outcome": outcome_name, "unit": us, "descriptives": desc, "error": f"Insufficient valid observations (n1={n1}, n2={n2})."}

    assump = check_group_assumptions({group1_name: x1, group2_name: x2}, alpha=alpha)
    v1, v2, diff = variance(x1, ddof=1), variance(x2, ddof=1), mean(x1) - mean(x2)
    den_df = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
    df_w, df_s = (((v1 / n1 + v2 / n2) ** 2) / den_df if den_df > 0 else float(n1 + n2 - 2)), float(n1 + n2 - 2)
    w_res = _t_test_dict("Welch's t-test", diff, math.sqrt(v1 / n1 + v2 / n2), df_w, alpha, "degenerate_zero_variance_both_groups")
    s_res = _t_test_dict("Student's t-test (equal variances)", diff, math.sqrt((((n1 - 1) * v1 + (n2 - 1) * v2) / df_s) * (1.0 / n1 + 1.0 / n2)), df_s, alpha, "degenerate_zero_variance_both_groups")

    mwu = _mwu_core(x1, x2)
    hls = _hl_fast(x1, x2, seed=seed)
    hlo, hhi, _ = bootstrap_ci(lambda a, b: _hl_fast(a, b, seed=seed), [x1, x2], n_boot=min(n_boot, 800), alpha=alpha, seed=seed + 10)
    mwu.update({"hodges_lehmann_shift": _ro(hls), "hodges_lehmann_ci_bootstrap": _ci(hlo, hhi), "ci_p_consistency": _ci_p_ok(hlo, hhi, mwu.get("p_value"), alpha)})

    gw, dw, segw = _hedges_g_ind(x1, x2, welch=True)
    gp, _, segp = _hedges_g_ind(x1, x2, welch=False)
    zc = norm_ppf(1.0 - alpha / 2.0)
    glb, ghb, _ = bootstrap_ci(lambda a, b: _hedges_g_ind(a, b, welch=True)[0], [x1, x2], n_boot=n_boot, alpha=alpha, seed=seed + 20)
    cd = _cliffs_delta(x1, x2)
    clo, chi, _ = bootstrap_ci(_cliffs_delta, [x1, x2], n_boot=n_boot, alpha=alpha, seed=seed + 30)

    fm = _norm_forced(forced_method, {"welch": "welch_t", "welch_t": "welch_t", "student": "student_t", "student_t": "student_t", "mann_whitney": "mann_whitney_u", "mann_whitney_u": "mann_whitney_u", "mannwhitney": "mann_whitney_u", "mwu": "mann_whitney_u"})
    pk, dt = (fm, [f"Forced '{fm}'."]) if fm else (("mann_whitney_u", ["Non-normal/zero-var -> Mann-Whitney U."]) if (assump["zero_variance_groups"] or not assump["all_groups_practically_normal"]) else ("welch_t", ["Normal -> Welch's t."]))
    tmap = {"welch_t": w_res, "student_t": s_res, "mann_whitney_u": mwu}
    tp = s_res.get("t")
    nlo, nhi, nm = noncentral_t_ci_for_smd(float(tp), df_s, math.sqrt(1.0 / n1 + 1.0 / n2), j_factor=(1.0 - 3.0 / (4.0 * df_s - 1.0)) if (n1 + n2) > 3 else 1.0, alpha=alpha) if (tp is not None and is_finite(tp)) else (None, None, "unavailable")
    h_os, hlo_os, hhi_os, hm_os = hodges_lehmann_two_sample_ci(x1, x2, alpha=alpha)

    return {
        "design": "two_independent_groups", "status": "ok" if tmap[pk].get("status") == "ok" else "partial_degenerate",
        "groups": [group1_name, group2_name], "outcome": outcome_name, "unit": us, "alpha": alpha, "seed": seed,
        "descriptives": desc, "assumptions": assump, "decision_trace": dt, "primary_test_key": pk, "primary_test": tmap[pk],
        "sensitivity_counterpart_key": "mann_whitney_u" if pk != "mann_whitney_u" else "welch_t", "all_tests": tmap,
        "effect_sizes": {
            "direction": f"{group1_name} - {group2_name}", "unit": us,
            "mean_difference": {"estimate": _ro(diff), "ci95": w_res.get("mean_diff_ci"), "unit": us},
            "hedges_g_welch": {"estimate": _ro(gw), "cohens_d_uncorrected": _ro(dw), "ci95_analytic_hedges_olkin": _ci(gw - zc * segw, gw + zc * segw) if (is_finite(gw) and is_finite(segw)) else [None, None], "ci95_bootstrap": _ci(glb, ghb), "magnitude": _mag(gw, _MD, "large (>=0.8)")},
            "hedges_g_pooled": {"estimate": _ro(gp), "ci95_noncentral_t": _ci(nlo, nhi), "ci95_method": nm, "ci95_analytic_hedges_olkin": _ci(gp - zc * segp, gp + zc * segp) if (is_finite(gp) and is_finite(segp)) else [None, None]},
            "glass_delta_ref_group2": _ro((diff / math.sqrt(v2)) if v2 > 1e-18 else None),
            "cliffs_delta": {"estimate": _ro(cd), "ci95_bootstrap": _ci(clo, chi), "magnitude": _mag(cd, _MC, "large (>=0.474)")},
            "rank_biserial_r": mwu.get("rank_biserial_r"),
            "hodges_lehmann_shift": {"estimate": _ro(h_os) if is_finite(h_os) else mwu.get("hodges_lehmann_shift"), "ci95_order_stat": _ci(hlo_os, hhi_os), "ci95_method": hm_os, "ci95_bootstrap": mwu.get("hodges_lehmann_ci_bootstrap"), "unit": us},
        },
    }


def _wilcoxon_sr(diffs: Sequence[float]) -> Dict[str, Any]:
    nz = [d for d in diffs if d != 0.0]
    n_z, n = len(diffs) - len(nz), len(nz)
    if n < 2:
        return {"test": "Wilcoxon signed-rank test", "status": "insufficient_nonzero_differences", "n_nonzero": n, "n_zeros_excluded": n_z, "W_plus": None, "p_value": None}
    ranks, ties = rankdata([abs(d) for d in nz])
    wp, wm = sum(r for r, d in zip(ranks, nz) if d > 0), sum(r for r, d in zip(ranks, nz) if d < 0)
    rrb = (wp - wm) / (n * (n + 1) / 2.0)
    res = sp_stats.wilcoxon(nz, alternative="two-sided")
    pv = float(res.pvalue)
    return {"test": "Wilcoxon signed-rank test", "status": "ok" if math.isfinite(pv) else "degenerate", "n_nonzero": n, "n_zeros_excluded": n_z, "W_plus": _ro(wp), "W_min": _ro(float(res.statistic) if math.isfinite(pv) else min(wp, wm)), "p_value": _rp(pv) if math.isfinite(pv) else 1.0, "matched_rank_biserial_r": _ro(rrb), "ties_present": bool(ties)}


def _pseudomed(diffs: Sequence[float], seed: int = 42) -> float:
    n = len(diffs)
    if n == 0:
        return float("nan")
    if n <= 300:
        arr, iu = np.asarray(diffs, dtype=float), np.triu_indices(n)
        return float(np.median(0.5 * (arr[iu[0]] + arr[iu[1]])))
    rng = random.Random(seed)
    return median([0.5 * (diffs[rng.randrange(n)] + diffs[rng.randrange(n)]) for _ in range(25000)])


def compare_paired(cond1_name: str, x1_raw: Sequence[Any], cond2_name: str, x2_raw: Sequence[Any], unit: Optional[str] = None, alpha: float = 0.05, seed: int = 42, n_boot: int = 1500, forced_method: Optional[str] = None) -> Dict[str, Any]:
    nr = min(len(x1_raw), len(x2_raw))
    x1c, x2c, inc = [], [], []
    for i in range(nr):
        a, b = _clean_float(x1_raw[i]), _clean_float(x2_raw[i])
        if a is not None and b is not None:
            x1c.append(a)
            x2c.append(b)
        else:
            inc.append(i)
    us, np_, diffs, direc = unit or _UNSP, len(x1c), [a - b for a, b in zip(x1c, x2c)], f"{cond1_name} - {cond2_name}"
    desc = {cond1_name: describe_vector(x1c, name=cond1_name, unit=us, alpha=alpha, seed=seed, n_boot=min(n_boot, 800)), cond2_name: describe_vector(x2c, name=cond2_name, unit=us, alpha=alpha, seed=seed + 1, n_boot=min(n_boot, 800)), "paired_difference": describe_vector(diffs, name=direc, unit=us, alpha=alpha, seed=seed + 2, n_boot=min(n_boot, 800))}
    if np_ < 3:
        return {"design": "paired_two_conditions", "status": "blocked_insufficient_pairs", "conditions": [cond1_name, cond2_name], "n_total_rows": nr, "n_complete_pairs": np_, "n_incomplete_pairs_dropped": len(inc), "incomplete_pair_indices_sample": inc[:50], "unit": us, "descriptives": desc, "error": f"Insufficient complete pairs (n={np_})."}

    md, sdd = mean(diffs), stdev(diffs, ddof=1)
    sww, swp = shapiro_wilk(diffs) if 3 <= np_ <= 5000 else (float("nan"), float("nan"))
    skd, kud = skewness_g1(diffs), (excess_kurtosis_g2(diffs) if np_ >= 4 else float("nan"))
    dn, dnote = _practical_normality(np_, swp, skd, kud, alpha=alpha)
    pt_res = _t_test_dict("Paired t-test", md, (sdd / math.sqrt(np_)) if sdd > 1e-18 else 0.0, float(np_ - 1), alpha, "degenerate_zero_difference_variance")
    dz = (md / sdd) if sdd > 1e-18 else (0.0 if abs(md) <= 1e-18 else float("nan"))

    w_res = _wilcoxon_sr(diffs)
    pm = _pseudomed(diffs, seed=seed)
    plo, phi, _ = bootstrap_ci(lambda d: _pseudomed(d, seed=seed), [diffs], n_boot=min(n_boot, 800), alpha=alpha, seed=seed + 15)
    w_res.update({"hodges_lehmann_pseudomedian": _ro(pm), "pseudomedian_ci_bootstrap": _ci(plo, phi), "ci_p_consistency": _ci_p_ok(plo, phi, w_res.get("p_value"), alpha)})

    sdav = 0.5 * (stdev(x1c, ddof=1) + stdev(x2c, ddof=1))
    gav = ((1.0 - 3.0 / (4.0 * (np_ - 1) - 1.0)) * md / sdav) if (is_finite(sdav) and sdav > 1e-18) else float("nan")
    dzlo, dzhi, _ = bootstrap_ci(lambda a, b: mean([u - v for u, v in zip(a, b)]) / max(1e-18, stdev([u - v for u, v in zip(a, b)], ddof=1)), [x1c, x2c], n_boot=n_boot, alpha=alpha, seed=seed + 25, paired=True)

    fm = _norm_forced(forced_method, {"paired": "paired_t", "paired_t": "paired_t", "t": "paired_t", "wilcoxon": "wilcoxon_signed_rank", "wilcoxon_signed_rank": "wilcoxon_signed_rank"})
    pk, dt = (fm, [f"Forced '{fm}'."]) if fm else (("wilcoxon_signed_rank", [f"Diffs non-normal ({dnote}) -> Wilcoxon."]) if (sdd <= 1e-18 or not dn) else ("paired_t", [f"Diffs normal ({dnote}) -> Paired t."]))
    hle, hlo, hhi, hlm = hodges_lehmann_paired_ci(diffs, alpha=alpha)
    tp = pt_res.get("t")
    nlo, nhi, nm = noncentral_t_ci_for_smd(float(tp), float(np_ - 1), 1.0 / math.sqrt(np_), j_factor=1.0, alpha=alpha) if (tp is not None and is_finite(tp) and np_ > 2) else (None, None, "unavailable")
    tmap = {"paired_t": pt_res, "wilcoxon_signed_rank": w_res}

    return {
        "design": "paired_two_conditions", "status": "ok" if tmap[pk].get("status") == "ok" else "partial_degenerate",
        "conditions": [cond1_name, cond2_name], "n_total_rows": nr, "n_complete_pairs": np_, "n_incomplete_pairs_dropped": len(inc),
        "incomplete_pair_indices_sample": inc[:50], "unit": us, "alpha": alpha, "seed": seed, "descriptives": desc,
        "assumptions": {"difference_normality": {"test": "Shapiro-Wilk on paired differences", "W": _ro(sww), "p_value": _rp(swp), "skewness_g1": _ro(skd), "excess_kurtosis_g2": _ro(kud), "practically_normal": dn, "note": dnote}},
        "decision_trace": dt, "primary_test_key": pk, "primary_test": tmap[pk],
        "sensitivity_counterpart_key": "wilcoxon_signed_rank" if pk == "paired_t" else "paired_t", "all_tests": tmap,
        "effect_sizes": {
            "direction": direc, "unit": us, "mean_paired_difference": {"estimate": _ro(md), "ci95": pt_res.get("mean_diff_ci"), "unit": us},
            "cohens_dz": {"estimate": _ro(dz), "ci95_noncentral_t": _ci(nlo, nhi), "ci95_method": nm, "ci95_bootstrap": _ci(dzlo, dzhi), "magnitude": _mag(dz, _MD, "large (>=0.8)")},
            "hedges_gav": _ro(gav), "matched_rank_biserial_r": w_res.get("matched_rank_biserial_r"),
            "hodges_lehmann_pseudomedian": {"estimate": _ro(hle) if is_finite(hle) else w_res.get("hodges_lehmann_pseudomedian"), "ci95_order_stat": _ci(hlo, hhi), "ci95_method": hlm, "ci95_bootstrap": w_res.get("pseudomedian_ci_bootstrap"), "unit": us},
        },
    }


def one_sample_test(raw_values: Sequence[Any], outcome_name: str = "outcome", mu0: Optional[float] = None, p0: Optional[float] = None, success_level: Optional[str] = None, unit: Optional[str] = None, alpha: float = 0.05, seed: int = 42, n_boot: int = 1200, forced_method: Optional[str] = None) -> Dict[str, Any]:
    if p0 is not None:
        vs = [str(v).strip() for v in raw_values if v is not None and str(v).strip() != ""]
        n = len(vs)
        if n < 2 or not (0.0 < float(p0) < 1.0):
            return {"design": "one_sample_proportion", "status": "blocked_insufficient_n", "outcome": outcome_name, "error": f"Need n>=2, 0<p0<1; got n={n}, p0={p0}."}
        sl = str(success_level).strip() if success_level is not None else sorted(set(vs))[0]
        k, p_obs = sum(1 for v in vs if v == sl), 0.0
        p_obs = k / float(n)
        lo, hi = wilson_ci(k, n, alpha=alpha)
        pt = {"test": "Exact binomial test (two-sided)", "status": "ok", "k": k, "n": n, "p0": float(p0), "observed_proportion": _ro(p_obs), "p_value": _rp(float(sp_stats.binomtest(k, n, p=float(p0), alternative="two-sided").pvalue))}
        return {"design": "one_sample_proportion", "status": "ok", "outcome": outcome_name, "success_level": sl, "p0": float(p0), "n_complete": n, "alpha": alpha, "seed": seed, "decision_trace": [f"Binomial P({sl})={p0} ({k}/{n})."], "primary_test_key": "exact_binomial", "primary_test": pt, "all_tests": {"exact_binomial": pt}, "effect_sizes": {"observed_proportion": {"estimate": _ro(p_obs), "ci95_wilson": _ci(lo, hi)}, "diff_from_p0": {"estimate": _ro(p_obs - float(p0)), "ci95": _ci(lo - float(p0), hi - float(p0))}}}
    mu, x, us = float(0.0 if mu0 is None else mu0), [v for v in (_clean_float(v) for v in raw_values) if v is not None], unit or _UNSP
    n, desc = len(x), describe_vector(raw_values, name=outcome_name, unit=us, alpha=alpha, seed=seed, n_boot=min(n_boot, 800))
    if n < 3:
        return {"design": "one_sample_test", "status": "blocked_insufficient_n", "outcome": outcome_name, "mu0": mu, "unit": us, "descriptives": desc, "error": f"Need n>=3 (n={n})."}
    diffs = [v - mu for v in x]
    md, sd = mean(diffs), stdev(x, ddof=1)
    tr = _t_test_dict("One-sample t-test", md, (sd / math.sqrt(n)) if sd > 1e-18 else 0.0, float(n - 1), alpha, "degenerate_zero_variance")
    wr = _wilcoxon_sr(diffs)
    hle, hlo, hhi, hlm = hodges_lehmann_paired_ci(diffs, alpha=alpha)
    wr.update({"hodges_lehmann_shift": _ro(hle), "ci95_order_stat": _ci(hlo, hhi)})
    fm = _norm_forced(forced_method, {"t": "one_sample_t", "one_sample_t": "one_sample_t", "wilcoxon": "wilcoxon_signed_rank", "wilcoxon_signed_rank": "wilcoxon_signed_rank"})
    pk, dt = (fm, [f"Forced '{fm}'."]) if fm else (("wilcoxon_signed_rank", ["Non-normal/zero-var -> Wilcoxon."]) if (sd <= 1e-18 or not (desc.get("normality") or {}).get("practically_normal")) else ("one_sample_t", ["Normal -> One-sample t."]))
    tm, d_est, tp = {"one_sample_t": tr, "wilcoxon_signed_rank": wr}, ((md / sd) if sd > 1e-18 else (0.0 if abs(md) <= 1e-18 else float("nan"))), tr.get("t")
    nlo, nhi, nm = noncentral_t_ci_for_smd(float(tp), float(n - 1), 1.0 / math.sqrt(n), j_factor=1.0, alpha=alpha) if (tp is not None and is_finite(tp)) else (None, None, "unavailable")
    return {"design": "one_sample_test", "status": "ok" if tm[pk].get("status") == "ok" else "partial_degenerate", "outcome": outcome_name, "mu0": mu, "n_complete": n, "unit": us, "alpha": alpha, "seed": seed, "descriptives": desc, "decision_trace": dt, "primary_test_key": pk, "primary_test": tm[pk], "sensitivity_counterpart_key": "wilcoxon_signed_rank" if pk == "one_sample_t" else "one_sample_t", "all_tests": tm, "effect_sizes": {"unit": us, "mean_difference": {"estimate": _ro(md), "ci95": tr.get("mean_diff_ci"), "unit": us}, "cohens_d": {"estimate": _ro(d_est), "ci95_noncentral_t": _ci(nlo, nhi), "ci95_method": nm}, "hodges_lehmann_shift": {"estimate": _ro(hle), "ci95_order_stat": _ci(hlo, hhi), "ci95_method": hlm, "unit": us}}}


def compare_repeated_k(subject_map: Dict[str, Dict[str, Any]], cond_order: Sequence[str], outcome_name: str = "outcome", unit: Optional[str] = None, alpha: float = 0.05, seed: int = 42) -> Dict[str, Any]:
    conds, us = list(cond_order), unit or _UNSP
    k = len(conds)
    blks = [[float(v) for v in vs if v is not None] for _, m in sorted(subject_map.items()) for vs in [[_clean_float(m.get(c)) for c in conds]] if all(v is not None for v in vs)]
    n, unm = len(blks), len(subject_map) - len(blks)
    cols = [[b[j] for b in blks] for j in range(k)]
    desc = {c: describe_vector(cols[j], name=f"{outcome_name} [{c}]", unit=us, alpha=alpha, seed=seed + j, n_boot=400) for j, c in enumerate(conds)}
    if k < 3 or n < 3:
        return {"design": "repeated_k_conditions", "status": "blocked_insufficient_pairs", "conditions": conds, "outcome": outcome_name, "n_complete_subjects": n, "n_unmatched_subjects": unm, "unit": us, "descriptives": desc, "error": f"Friedman needs k>=3, n>=3 (got k={k}, n={n})."}
    try:
        fr = sp_stats.friedmanchisquare(*cols)
        qv, pv = (float(fr.statistic), float(fr.pvalue)) if (math.isfinite(float(fr.statistic)) and math.isfinite(float(fr.pvalue))) else (0.0, 1.0)
    except ValueError:
        qv, pv = 0.0, 1.0
    kw = max(0.0, min(1.0, qv / float(n * (k - 1))))
    pt = {"test": "Friedman test", "status": "ok", "chi2": _ro(qv), "df": k - 1, "p_value": _rp(pv), "kendalls_w": _ro(kw)}
    pw, rps = [], []
    for i in range(k):
        for j in range(i + 1, k):
            ds = [a - b for a, b in zip(cols[i], cols[j])]
            wr = _wilcoxon_sr(ds)
            pv_ij = wr.get("p_value")
            rps.append(float(pv_ij) if (pv_ij is not None and is_finite(pv_ij)) else float("nan"))
            pw.append({"pair": f"{conds[i]} - {conds[j]}", "mean_diff": _ro(mean(ds)), "median_diff": _ro(median(ds)), "p_raw": pv_ij, "matched_rank_biserial_r": wr.get("matched_rank_biserial_r"), "method": "Pairwise Wilcoxon (Holm & BH-FDR)"})
    for it, ph, pb in zip(pw, adjust_pvalues(rps, "holm"), adjust_pvalues(rps, "bh")):
        it.update({"p_adjusted": _rp(ph), "p_adjusted_bh_fdr": _rp(pb), "significant": bool(is_finite(ph) and ph < alpha)})
    return {"design": "repeated_k_conditions", "status": "ok", "conditions": conds, "outcome": outcome_name, "n_complete_subjects": n, "n_unmatched_subjects": unm, "n_complete_pairs": n, "unit": us, "alpha": alpha, "seed": seed, "descriptives": desc, "decision_trace": [f"Repeated k={k}, n={n} -> Friedman + pairwise Wilcoxon."], "primary_test_key": "friedman", "primary_test": pt, "all_tests": {"friedman": pt}, "effect_sizes": {"kendalls_w": {"estimate": _ro(kw), "magnitude": _mag(kw, _MR, "large (>=0.5)")}}, "post_hoc": {"method": "Pairwise Wilcoxon (Holm & BH-FDR)", "n_comparisons": len(pw), "pairs": pw}}


def _anova_core(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    k, nt = len(groups), sum(len(g) for g in groups)
    if k < 2 or nt <= k:
        return {"test": "One-way ANOVA (classic)", "status": "insufficient_data"}
    grand, ms = mean([x for g in groups for x in g]), [mean(g) for g in groups]
    ssb, ssw = sum(len(g) * (m - grand) ** 2 for g, m in zip(groups, ms)), sum(sum((x - m) ** 2 for x in g) for g, m in zip(groups, ms))
    sst, df1, df2 = ssb + ssw, k - 1, nt - k
    msb, msw = ssb / df1, ssw / df2
    if msw <= 1e-18:
        return {"test": "One-way ANOVA (classic)", "status": "degenerate_zero_within_variance", "F": 0.0 if ssb <= 1e-18 else None, "df1": df1, "df2": df2, "p_value": 1.0 if ssb <= 1e-18 else None}
    fv = msb / msw
    return {"test": "One-way ANOVA (classic)", "status": "ok", "F": _ro(fv), "df1": df1, "df2": df2, "p_value": _rp(f_sf(fv, df1, df2)), "ms_within": _ro(msw), "eta_squared": _ro(ssb / sst if sst > 0 else 0.0), "omega_squared": _ro(max(0.0, (ssb - df1 * msw) / (sst + msw)) if (sst + msw) > 0 else 0.0)}


def _welch_anova(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    k, ns = len(groups), [len(g) for g in groups]
    if k < 2 or any(n < 2 for n in ns):
        return {"test": "Welch's one-way ANOVA", "status": "insufficient_data"}
    ms, vs = [mean(g) for g in groups], [variance(g, ddof=1) for g in groups]
    if any(v <= 1e-18 for v in vs):
        return {"test": "Welch's one-way ANOVA", "status": "degenerate_zero_variance_group", "F": None, "df1": k - 1, "df2": None, "p_value": None}
    w = [n / v for n, v in zip(ns, vs)]
    ws = sum(w)
    xw = sum(wi * mi for wi, mi in zip(w, ms)) / ws
    lam = sum(((1.0 - wi / ws) ** 2) / (n - 1) for wi, n in zip(w, ns))
    fw = (sum(wi * (mi - xw) ** 2 for wi, mi in zip(w, ms)) / (k - 1)) / (1.0 + (2.0 * (k - 2) / (k * k - 1)) * lam)
    df2 = (k * k - 1) / (3.0 * lam) if lam > 1e-18 else float(sum(ns) - k)
    return {"test": "Welch's one-way ANOVA", "status": "ok", "F": _ro(fw), "df1": k - 1, "df2": _ro(df2, 4), "p_value": _rp(f_sf(fw, k - 1, df2))}


def _kw_core(groups: Sequence[Sequence[float]], seed: int = 42, do_perm: bool = True) -> Dict[str, Any]:
    k, nt = len(groups), sum(len(g) for g in groups)
    if k < 2 or any(len(g) < 1 for g in groups) or nt <= k:
        return {"test": "Kruskal-Wallis H test", "status": "insufficient_data"}
    try:
        res = sp_stats.kruskal(*groups)
        hv, pv = float(res.statistic), float(res.pvalue)
    except ValueError:
        return {"test": "Kruskal-Wallis H test", "status": "degenerate_all_tied", "H": 0.0, "df": k - 1, "p_value": 1.0, "epsilon_squared": 0.0, "eta_squared_H": 0.0}
    extra: Dict[str, Any] = {}
    ns = np.array([len(g) for g in groups], dtype=int)
    if do_perm and int(ns.min()) < 10 and nt <= 200:
        ranks = sp_stats.rankdata(np.concatenate([np.asarray(g, dtype=float) for g in groups]))
        starts = np.r_[0, ns.cumsum()[:-1]]
        obs = float(np.sum((np.add.reduceat(ranks, starts) ** 2) / ns))
        rng, B = np.random.default_rng(seed + 71), 4999
        hits = sum(float(np.sum((np.add.reduceat(rng.permutation(ranks), starts) ** 2) / ns)) >= obs - 1e-10 for _ in range(B))
        extra = {"permutation_p": _rp((hits + 1) / (B + 1)), "n_permutations": B}
    return {"test": "Kruskal-Wallis H test", "status": "ok", "H": _ro(hv), "df": k - 1, "p_value": _rp(pv), "epsilon_squared": _ro(hv / (nt - 1.0)), "eta_squared_H": _ro(max(0.0, (hv - k + 1.0) / (nt - k))), **extra}


def _posthoc_q_range(names: Sequence[str], groups: Sequence[Sequence[float]], welch: bool, ms_w: float, df_w: int, alpha: float = 0.05) -> List[Dict[str, Any]]:
    k, pairs = len(names), []
    qc_fix = None if welch else studentized_range_ppf(1.0 - alpha, k, df_w)
    m_lbl = "Games-Howell" if welch else "Tukey-Kramer HSD"
    for i in range(k):
        for j in range(i + 1, k):
            g1, g2 = groups[i], groups[j]
            n1, n2, diff = len(g1), len(g2), mean(g1) - mean(g2)
            if welch:
                v1, v2 = variance(g1, ddof=1), variance(g2, ddof=1)
                se = math.sqrt(v1 / n1 + v2 / n2)
                if se <= 1e-18:
                    pairs.append({"pair": f"{names[i]} - {names[j]}", "mean_diff": _ro(diff), "p_adjusted": 1.0 if abs(diff) <= 1e-18 else None, "significant": False, "method": m_lbl})
                    continue
                df_ij = ((v1 / n1 + v2 / n2) ** 2) / (((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1))
                qs = abs(diff) / (se / math.sqrt(2.0))
                hw = (studentized_range_ppf(1.0 - alpha, k, df_ij) / math.sqrt(2.0)) * se
            else:
                df_ij = float(df_w)
                se = math.sqrt(0.5 * ms_w * (1.0 / n1 + 1.0 / n2))
                qs = abs(diff) / se if se > 1e-18 else 0.0
                hw = float(qc_fix or 0.0) * se
            pa = studentized_range_sf(qs, k, df_ij)
            hg_k = "hedges_g_welch" if welch else "hedges_g"
            pairs.append({"pair": f"{names[i]} - {names[j]}", "mean_diff": _ro(diff), "se": _ro(se), "q_statistic": _ro(qs), "df": _ro(df_ij, 4) if welch else df_w, "p_adjusted": _rp(pa), "ci95_simultaneous": _ci(diff - hw, diff + hw), hg_k: _ro(_hedges_g_ind(g1, g2, welch=welch)[0]), "significant": bool(is_finite(pa) and pa < alpha), "method": m_lbl})
    return pairs


def _posthoc_dunn(names: Sequence[str], groups: Sequence[Sequence[float]], alpha: float = 0.05) -> List[Dict[str, Any]]:
    k, ns = len(names), [len(g) for g in groups]
    nt = sum(ns)
    ranks, ties = rankdata([x for g in groups for x in g])
    bvar = nt * (nt + 1.0) / 12.0 - (sum(t ** 3 - t for t in ties) / (12.0 * (nt - 1.0)) if nt > 1 else 0.0)
    idx, mr = 0, []
    for n in ns:
        mr.append(mean(ranks[idx : idx + n]))
        idx += n
    pairs, praws = [], []
    for i in range(k):
        for j in range(i + 1, k):
            rd, se = mr[i] - mr[j], math.sqrt(max(0.0, bvar * (1.0 / ns[i] + 1.0 / ns[j])))
            z = (rd / se) if se > 1e-18 else 0.0
            pr = 2.0 * norm_sf(abs(z))
            praws.append(pr)
            pairs.append({"pair": f"{names[i]} - {names[j]}", "mean_rank_diff": _ro(rd, 4), "z_statistic": _ro(z, 4), "p_unadjusted": _rp(pr), "cliffs_delta": _ro(_cliffs_delta(groups[i], groups[j])), "hodges_lehmann_shift": _ro(_hl_fast(groups[i], groups[j])), "method": "Dunn's test (tie-adjusted)"})
    for e, ph, pbh in zip(pairs, adjust_pvalues(praws, "holm"), adjust_pvalues(praws, "bh")):
        e.update({"p_adjusted_holm": _rp(ph), "p_adjusted_bh_fdr": _rp(pbh), "p_adjusted": _rp(ph), "significant": bool(is_finite(ph) and ph < alpha)})
    return pairs


def compare_k_groups(grouped_raw: Dict[str, Sequence[Any]], outcome_name: str = "outcome", unit: Optional[str] = None, alpha: float = 0.05, seed: int = 42, n_boot: int = 1200, forced_method: Optional[str] = None) -> Dict[str, Any]:
    us, names = unit or _UNSP, list(grouped_raw.keys())
    if len(names) == 2:
        return compare_two_groups(names[0], grouped_raw[names[0]], names[1], grouped_raw[names[1]], outcome_name=outcome_name, unit=us, alpha=alpha, seed=seed, n_boot=n_boot, forced_method=forced_method)
    grouped = {g: [v for v in (_clean_float(x) for x in grouped_raw[g]) if v is not None] for g in names}
    desc = {g: describe_vector(grouped_raw[g], name=f"{outcome_name} [{g}]", unit=us, alpha=alpha, seed=seed + i, n_boot=min(n_boot, 800)) for i, g in enumerate(names)}
    if len(names) < 2 or any(len(grouped[g]) < 2 for g in names):
        st = "blocked_insufficient_groups" if len(names) < 2 else "blocked_insufficient_n"
        return {"design": "k_independent_groups", "status": st, "groups": names, "outcome": outcome_name, "unit": us, "descriptives": desc, "error": "Insufficient groups or <2 observations per group."}

    assump = check_group_assumptions(grouped, alpha=alpha)
    glists = [grouped[g] for g in names]
    ar, wr, kr = _anova_core(glists), _welch_anova(glists), _kw_core(glists, seed=seed)
    omlo, omhi, _ = bootstrap_ci(lambda *gs: float(_anova_core(gs).get("omega_squared") or float("nan")), glists, n_boot=min(n_boot, 800), alpha=alpha, seed=seed + 40)
    eplo, ephi, _ = bootstrap_ci(lambda *gs: float(_kw_core(gs, seed=seed, do_perm=False).get("epsilon_squared") or float("nan")), glists, n_boot=min(n_boot, 800), alpha=alpha, seed=seed + 50)

    fm = _norm_forced(forced_method, {"anova": "one_way_anova", "one_way_anova": "one_way_anova", "welch": "welch_anova", "welch_anova": "welch_anova", "kruskal": "kruskal_wallis", "kruskal_wallis": "kruskal_wallis"})
    if fm:
        pk, dt = fm, [f"Forced '{fm}'."]
    elif assump["zero_variance_groups"] or not assump["all_groups_practically_normal"]:
        pk, dt = "kruskal_wallis", ["Non-normal/zero-var -> Kruskal-Wallis + Dunn."]
    elif not assump["homoscedastic"]:
        pk, dt = "welch_anova", [f"Levene p={_fp(assump['homogeneity_of_variance'].get('p_value'))} -> Welch ANOVA + Games-Howell."]
    else:
        pk, dt = "one_way_anova", ["Normal & homoscedastic -> ANOVA + Tukey HSD."]

    tmap = {"one_way_anova": ar, "welch_anova": wr, "kruskal_wallis": kr}
    if pk == "one_way_anova" and ar.get("status") == "ok":
        phm, php = "Tukey-Kramer HSD", _posthoc_q_range(names, glists, False, float(ar["ms_within"]), int(ar["df2"]), alpha=alpha)
    elif pk == "welch_anova" and wr.get("status") == "ok":
        phm, php = "Games-Howell", _posthoc_q_range(names, glists, True, 0.0, 0, alpha=alpha)
    else:
        phm, php = "Dunn's test (Holm & BH-FDR)", _posthoc_dunn(names, glists, alpha=alpha)

    eta2, om2, ep2 = ar.get("eta_squared"), ar.get("omega_squared"), kr.get("epsilon_squared")
    return {
        "design": "k_independent_groups", "status": "ok" if tmap[pk].get("status") == "ok" else "partial_degenerate",
        "groups": names, "outcome": outcome_name, "unit": us, "alpha": alpha, "seed": seed, "descriptives": desc,
        "assumptions": assump, "decision_trace": dt, "primary_test_key": pk, "primary_test": tmap[pk],
        "sensitivity_counterpart_key": "kruskal_wallis" if pk != "kruskal_wallis" else "welch_anova", "all_tests": tmap,
        "effect_sizes": {
            "eta_squared": {"estimate": eta2, "magnitude": _mag(eta2, _ME, "large (>=0.14)")},
            "omega_squared": {"estimate": om2, "ci95_bootstrap": _ci(omlo, omhi), "magnitude": _mag(om2, _ME, "large (>=0.14)")},
            "epsilon_squared_kruskal": {"estimate": ep2, "ci95_bootstrap": _ci(eplo, ephi), "magnitude": _mag(ep2, _ME, "large (>=0.14)")},
            "eta_squared_H_kruskal": kr.get("eta_squared_H"),
        },
        "post_hoc": {"method": phm, "n_comparisons": len(php), "pairs": php},
    }


def _pearson_core(x: Sequence[float], y: Sequence[float], alpha: float = 0.05) -> Dict[str, Any]:
    n = len(x)
    if n < 3:
        return {"test": "Pearson correlation", "status": "insufficient_n", "n": n}
    ax, ay = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    dx, dy = ax - ax.mean(), ay - ay.mean()
    sxx, syy = float(np.dot(dx, dx)), float(np.dot(dy, dy))
    if sxx <= 1e-18 or syy <= 1e-18:
        return {"test": "Pearson correlation", "status": "degenerate_zero_variance", "n": n, "r": None, "p_value": None}
    r, df = max(-1.0, min(1.0, float(np.dot(dx, dy)) / math.sqrt(sxx * syy))), n - 2
    if abs(r) >= 1.0 - 1e-15:
        tv, pv, ci = float("inf"), 0.0, [r, r]
    else:
        tv = r * math.sqrt(df / (1.0 - r * r))
        pv = t_sf_two_sided(tv, df)
        z, hw = (0.5 * math.log((1.0 + r) / (1.0 - r)), norm_ppf(1.0 - alpha / 2.0) / math.sqrt(n - 3.0)) if n > 3 else (0.0, 0.0)
        ci = [math.tanh(z - hw), math.tanh(z + hw)] if n > 3 else [None, None]
    return {"test": "Pearson correlation", "status": "ok", "n": n, "r": _ro(r), "statistic": _ro(r), "r_squared": _ro(r * r), "t": _ro(tv) if math.isfinite(tv) else None, "df": df, "p_value": _rp(pv), "ci95_fisher_z": _ci(ci[0], ci[1]), "magnitude": _mag(r, _MR, "strong (>=0.5)"), "ci_p_consistency": _ci_p_ok(ci[0], ci[1], pv, alpha)}


def _spearman_core(x: Sequence[float], y: Sequence[float], alpha: float = 0.05, seed: int = 42, n_boot: int = 1000) -> Dict[str, Any]:
    n = len(x)
    if n < 3:
        return {"test": "Spearman rank correlation", "status": "insufficient_n", "n": n}
    pr = _pearson_core(rankdata(x)[0], rankdata(y)[0], alpha=alpha)
    if pr.get("status") != "ok":
        return {"test": "Spearman rank correlation", "status": pr.get("status"), "n": n, "rho": None, "p_value": None}
    res = sp_stats.spearmanr(x, y)
    rho = float(res.statistic) if math.isfinite(float(res.statistic)) else float(pr["r"])
    pv = float(res.pvalue) if math.isfinite(float(res.pvalue)) else float(pr["p_value"])
    lo, hi, _ = bootstrap_ci(lambda a, b: float(_pearson_core(rankdata(a)[0], rankdata(b)[0]).get("r") or float("nan")), [x, y], n_boot=min(n_boot, 800), alpha=alpha, seed=seed + 60, paired=True)
    extra: Dict[str, Any] = {}
    if 4 <= n < 30:
        ra, rb = sp_stats.rankdata(x), sp_stats.rankdata(y)
        ra, rb = ra - ra.mean(), rb - rb.mean()
        obs = abs(float(np.dot(ra, rb)))
        rng, B = np.random.default_rng(seed + 73), 4999
        hits = sum(abs(float(np.dot(ra, rng.permutation(rb)))) >= obs - 1e-12 for _ in range(B))
        extra = {"permutation_p": _rp((hits + 1) / (B + 1)), "n_permutations": B}
    return {"test": "Spearman rank correlation", "status": "ok", "n": n, "rho": _ro(rho), "statistic": _ro(rho), "df": n - 2, "p_value": _rp(pv), "ci95_bootstrap": _ci(lo, hi), "magnitude": _mag(rho, _MR, "strong (>=0.5)"), "ci_p_consistency": _ci_p_ok(lo, hi, pv, alpha), **extra}


def correlation_analysis(x_name: str, x_raw: Sequence[Any], y_name: str, y_raw: Sequence[Any], x_unit: Optional[str] = None, y_unit: Optional[str] = None, alpha: float = 0.05, seed: int = 42, n_boot: int = 1000, forced_method: Optional[str] = None) -> Dict[str, Any]:
    nr = min(len(x_raw), len(y_raw))
    pts = [(a, b) for i in range(nr) for a, b in [(_clean_float(x_raw[i]), _clean_float(y_raw[i]))] if a is not None and b is not None]
    xc, yc = [p[0] for p in pts], [p[1] for p in pts]
    nv = len(xc)
    dx, dy = describe_vector(xc, name=x_name, unit=x_unit, alpha=alpha, seed=seed, n_boot=min(n_boot, 600)), describe_vector(yc, name=y_name, unit=y_unit, alpha=alpha, seed=seed + 1, n_boot=min(n_boot, 600))
    if nv < 3:
        return {"design": "bivariate_correlation", "status": "blocked_insufficient_n", "variables": [x_name, y_name], "n_total_rows": nr, "n_complete_pairs": nv, "descriptives": {x_name: dx, y_name: dy}, "error": f"Need >=3 pairs (n={nv})."}

    pear, spear = _pearson_core(xc, yc, alpha=alpha), _spearman_core(xc, yc, alpha=alpha, seed=seed, n_boot=n_boot)
    kr = sp_stats.kendalltau(xc, yc, variant="b")
    kend = {"test": "Kendall tau-b", "status": "ok", "n": nv, "tau_b": _ro(float(kr.statistic)), "statistic": _ro(float(kr.statistic)), "p_value": _rp(float(kr.pvalue))} if math.isfinite(float(kr.statistic)) else {"test": "Kendall tau-b", "status": "degenerate_zero_variance", "n": nv}
    both_n = bool(dx.get("normality", {}).get("practically_normal") and dy.get("normality", {}).get("practically_normal"))
    fm = _norm_forced(forced_method, {"pearson": "pearson", "spearman": "spearman"})
    pk, dt = (fm, [f"Forced '{fm}'."]) if fm else (("pearson", ["Normal -> Pearson r."]) if (pear.get("status") == "ok" and both_n) else ("spearman", ["Non-normal/degen -> Spearman rho."]))
    tmap = {"pearson": pear, "spearman": spear, "kendall": kend}
    return {"design": "bivariate_correlation", "status": "ok" if tmap[pk].get("status") == "ok" else "partial_degenerate", "variables": [x_name, y_name], "units": {x_name: x_unit or "unspecified", y_name: y_unit or "unspecified"}, "n_total_rows": nr, "n_complete_pairs": nv, "n_incomplete_pairs_dropped": nr - nv, "alpha": alpha, "seed": seed, "descriptives": {x_name: dx, y_name: dy}, "decision_trace": dt, "primary_test_key": pk, "primary_test": tmap[pk], "sensitivity_counterpart_key": "spearman" if pk == "pearson" else "pearson", "all_tests": tmap}


def describe_categorical(raw_values: Sequence[Any], name: str = "category", alpha: float = 0.05) -> Dict[str, Any]:
    nt, valid = len(raw_values), [str(v).strip() for v in raw_values if v is not None and str(v).strip() != ""]
    nv, cnts = len(valid), Counter(valid)
    lvls = [{"level": lv, "count": c, "proportion": _ro(c / nv) if nv else None, "pct": _ro(100.0 * c / nv, 4) if nv else None, "ci95_wilson": _ci(lo, hi)} for lv, c in sorted(cnts.items(), key=lambda kv: (-kv[1], kv[0])) for lo, hi in [wilson_ci(c, nv, alpha=alpha) if nv else (float("nan"), float("nan"))]]
    return {"variable": name, "n_total": nt, "n_valid": nv, "n_missing": nt - nv, "missing_pct": round(100.0 * (nt - nv) / nt, 4) if nt else 0.0, "n_unique": len(cnts), "levels": lvls}


def correlation_matrix(rows: Sequence[Dict[str, Any]], numeric_cols: Sequence[str], alpha: float = 0.05, max_cols: int = 15) -> Dict[str, Any]:
    cols = list(numeric_cols)[:max_cols]
    k = len(cols)
    if k < 2:
        return {"status": "insufficient_numeric_columns", "columns": cols, "pairs": []}
    pmat: List[List[Optional[float]]] = [[1.0 if i == j else None for j in range(k)] for i in range(k)]
    smat: List[List[Optional[float]]] = [[1.0 if i == j else None for j in range(k)] for i in range(k)]
    pairs, ppr, psr = [], [], []
    for i in range(k):
        for j in range(i + 1, k):
            c1, c2 = cols[i], cols[j]
            pts = [(a, b) for r in rows for a, b in [(_clean_float(r.get(c1)), _clean_float(r.get(c2)))] if a is not None and b is not None]
            xc, yc = [p[0] for p in pts], [p[1] for p in pts]
            pr = _pearson_core(xc, yc, alpha=alpha) if len(xc) >= 3 else {"status": "insufficient_n"}
            srho = spv = None
            if len(xc) >= 3 and _pearson_core(rankdata(xc)[0], rankdata(yc)[0], alpha=alpha).get("status") == "ok":
                sr = sp_stats.spearmanr(xc, yc)
                if math.isfinite(float(sr.statistic)):
                    srho, spv = _ro(float(sr.statistic)), _rp(float(sr.pvalue))
            rv, pv = pr.get("r"), pr.get("p_value")
            pmat[i][j] = pmat[j][i], smat[i][j] = rv, srho
            smat[j][i] = srho
            ppr.append(float(pv) if (pv is not None and is_finite(pv)) else float("nan"))
            psr.append(float(spv) if (spv is not None and is_finite(spv)) else float("nan"))
            pairs.append({"var1": c1, "var2": c2, "n_complete": len(xc), "pearson_r": rv, "pearson_ci95": pr.get("ci95_fisher_z"), "pearson_p_raw": pv, "spearman_rho": srho, "spearman_p_raw": spv})

    for e, pph, ppbh, psh, psbh in zip(pairs, adjust_pvalues(ppr, "holm"), adjust_pvalues(ppr, "bh"), adjust_pvalues(psr, "holm"), adjust_pvalues(psr, "bh")):
        e.update({"pearson_p_holm": _rp(pph), "pearson_p_bh_fdr": _rp(ppbh), "spearman_p_holm": _rp(psh), "spearman_p_bh_fdr": _rp(psbh)})
    return {"status": "ok", "columns": cols, "n_columns": k, "n_pairs": len(pairs), "alpha": alpha, "pearson_matrix": pmat, "spearman_matrix": smat, "top_pairs_by_abs_spearman": sorted([p for p in pairs if p.get("spearman_rho") is not None], key=lambda it: abs(float(it["spearman_rho"])), reverse=True)[:10], "pairs": pairs}


def within_group_correlation_audit(rows: Sequence[Dict[str, Any]], numeric_cols: Sequence[str], group_col: str, alpha: float = 0.05, max_cols: int = 20) -> Dict[str, Any]:
    cols = list(numeric_cols)[:max_cols]
    if len(cols) < 2 or not group_col:
        return {"status": "not_applicable", "group_column": group_col, "pairs": [], "checked_pairs": 0}
    notable, checked = [], 0
    for i in range(len(cols)):
        for j in range(i + 1, len(cols)):
            c1, c2 = cols[i], cols[j]
            by_g: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
            xa, ya = [], []
            for r in rows:
                g, a, b = r.get(group_col), _clean_float(r.get(c1)), _clean_float(r.get(c2))
                if g is not None and str(g).strip() != "" and a is not None and b is not None:
                    by_g[str(g).strip()].append((a, b))
                    xa.append(a)
                    ya.append(b)
            vg = {g: pts for g, pts in by_g.items() if len(pts) >= 3}
            if len(vg) < 2 or len(xa) < 10:
                continue
            checked += 1
            pr_p = _pearson_core(xa, ya, alpha=alpha)
            rp = pr_p.get("r")
            if rp is None or not is_finite(rp):
                continue
            dxw, dyw, pgr = [], [], {}
            for g in sorted(vg):
                gx, gy = [p[0] for p in vg[g]], [p[1] for p in vg[g]]
                mx, my = mean(gx), mean(gy)
                dxw.extend(v - mx for v in gx)
                dyw.extend(v - my for v in gy)
                pgr[g] = _pearson_core(gx, gy, alpha=alpha).get("r")
            pr_w = _pearson_core(dxw, dyw, alpha=alpha)
            rw = pr_w.get("r")
            if rw is None or not is_finite(rw):
                continue
            rpf, rwf, pw = float(rp), float(rw), pr_w.get("p_value")
            sc = bool(rpf * rwf < 0.0 and abs(rpf) >= 0.10 and ((abs(rwf) >= 0.15 and pw is not None and is_finite(pw) and float(pw) < alpha) or abs(rwf) >= 0.25))
            if sc or (abs(rpf) >= 0.25 and abs(rwf - rpf) >= 0.25):
                notable.append({"var1": c1, "var2": c2, "n_complete": len(xa), "n_groups": len(vg), "pooled_r": _ro(rpf), "pooled_p": pr_p.get("p_value"), "within_group_r": _ro(rwf), "within_group_p": pw, "delta_r": _ro(rwf - rpf), "sign_changed": sc, "per_group_r": pgr})
    notable.sort(key=lambda it: (-abs(float(it["delta_r"] or 0.0)), 0 if it["sign_changed"] else 1))
    return {"status": "ok", "group_column": group_col, "checked_pairs": checked, "notable_count": len(notable), "opposite_sign_count": sum(1 for f in notable if f["sign_changed"]), "pairs": notable[:12]}


def ols_regression(
    rows: Sequence[Dict[str, Any]], outcome: str, predictors: Sequence[str], units: Optional[Dict[str, str]] = None,
    alpha: float = 0.05, categorical_predictors: Optional[Sequence[str]] = None, reference_levels: Optional[Dict[str, str]] = None,
    _allow_influence_refit: bool = True,
) -> Dict[str, Any]:
    units, exp_cat, ref_map = units or {}, set(categorical_predictors or []), dict(reference_levels or {})
    preds_norm: List[str] = []
    for raw_pr in predictors:
        s_pr = str(raw_pr).strip()
        if "*" in s_pr:
            pts = [p.strip() for p in s_pr.split("*") if p.strip()]
            preds_norm.extend(pts + ([":".join(pts)] if len(pts) >= 2 else []))
        elif s_pr:
            preds_norm.append(s_pr)
    preds_norm = list(dict.fromkeys(preds_norm))
    base_cols = list(dict.fromkeys(pt.strip() for pr in preds_norm for pt in pr.split(":") if pt.strip()))
    pmodes = {pr: ("categorical" if (pr in exp_cat or (nn and sum(1 for v in nn if _clean_float(v) is not None) < 0.8 * len(nn))) else "numeric") for pr in base_cols for nn in [[r.get(pr) for r in rows if r.get(pr) is not None and str(r.get(pr)).strip() != ""]]}

    comp: List[Tuple[int, float, Dict[str, Any]]] = []
    for idx, r in enumerate(rows):
        yv = _clean_float(r.get(outcome))
        if yv is None:
            continue
        vr: Dict[str, Any] = {}
        ok = True
        for pr in base_cols:
            rv = r.get(pr)
            if pmodes[pr] == "numeric":
                fv = _clean_float(rv)
                if fv is None:
                    ok = False
                    break
                vr[pr] = fv
            else:
                if rv is None or str(rv).strip() == "":
                    ok = False
                    break
                vr[pr] = str(rv).strip()
        if ok:
            comp.append((r.get("_raw_row_index", idx), yv, vr))

    n_drop = len(rows) - len(comp)
    cat_lvls, cat_enc, col_factors = {}, {}, {}
    for pr in base_cols:
        if pmodes[pr] == "numeric":
            col_factors[pr] = [(pr, lambda vr, k=pr: float(vr[k]))]
        else:
            lvls = sorted({vr[pr] for _, _, vr in comp})
            if len(lvls) < 2:
                return {"design": "ols_regression", "status": "blocked_constant_predictor", "outcome": outcome, "predictors": list(preds_norm), "constant_predictors": [pr], "error": f"Categorical predictor '{pr}' has <2 levels."}
            ref = ref_map[pr] if ref_map.get(pr) in lvls else lvls[0]
            nref = [lv for lv in lvls if lv != ref]
            cat_lvls[pr], cat_enc[pr] = nref, {"reference_level": ref, "dummy_levels": nref}
            col_factors[pr] = [(f"{pr}[T.{lv}]", lambda vr, k=pr, l=lv: 1.0 if vr[k] == l else 0.0) for lv in nref]

    term_specs: List[Tuple[str, Any]] = []
    seen_t = set()
    for pr in preds_norm:
        parts = [pt.strip() for pt in pr.split(":") if pt.strip()]
        combos: List[Tuple[str, Any]] = col_factors[parts[0]]
        for nxt in parts[1:]:
            combos = [(f"{n1}:{n2}", lambda vr, f1=fn1, f2=fn2: f1(vr) * f2(vr)) for n1, fn1 in combos for n2, fn2 in col_factors[nxt]]
        for tnm, fn in combos:
            if tnm not in seen_t:
                seen_t.add(tnm)
                term_specs.append((tnm, fn))
    exp_names = [tnm for tnm, _ in term_specs]

    n, p = len(comp), len(exp_names)
    if n <= p + 2:
        return {"design": "ols_regression", "status": "blocked_insufficient_n", "outcome": outcome, "predictors": list(preds_norm), "expanded_predictors": exp_names, "n_total_rows": len(rows), "n_complete": n, "n_dropped_missing": n_drop, "error": f"Insufficient complete observations (n={n}) for {p} terms."}

    kept_idx = [ri for ri, _, _ in comp]
    y_arr = np.asarray([yv for _, yv, _ in comp], dtype=float)
    X_arr = np.asarray([[fn(vr) for _, fn in term_specs] for _, _, vr in comp], dtype=float)
    c_means, c_sds = X_arr.mean(axis=0), X_arr.std(axis=0, ddof=1)
    const_p = [exp_names[j] for j in range(p) if not math.isfinite(float(c_sds[j])) or float(c_sds[j]) == 0.0]
    if const_p:
        return {"design": "ols_regression", "status": "blocked_constant_predictor", "outcome": outcome, "predictors": list(predictors), "constant_predictors": const_p, "error": f"Zero-variance predictor(s): {const_p}."}

    ym, sdy = float(y_arr.mean()), float(y_arr.std(ddof=1))
    ysc = sdy if (math.isfinite(sdy) and sdy > 0.0) else 1.0
    ystd = (y_arr - ym) / ysc
    Z = np.column_stack([np.ones(n, dtype=float), (X_arr - c_means) / c_sds])
    ZtZ_inv_l = mat_invert((Z.T @ Z).tolist())
    if ZtZ_inv_l is None:
        return {"design": "ols_regression", "status": "blocked_collinear_singular_matrix", "outcome": outcome, "predictors": list(predictors), "expanded_predictors": exp_names, "error": "Design matrix X'X is singular."}
    ZtZ_inv = np.asarray(ZtZ_inv_l, dtype=float)

    gamma = ZtZ_inv @ (Z.T @ ystd)
    res_s = ystd - Z @ gamma
    beta = np.zeros(p + 1, dtype=float)
    beta[1:] = gamma[1:] * (ysc / c_sds)
    beta[0] = ym + float(gamma[0]) * ysc - float(np.dot(beta[1:], c_means))

    sst_s, ssr_s = float(np.dot(ystd, ystd)), float(np.dot(res_s, res_s))
    df_m, df_r, ysc2 = p, n - p - 1, ysc * ysc
    r2 = (1.0 - ssr_s / sst_s) if sst_s > 0.0 else 0.0
    adj_r2, mse_s = 1.0 - (1.0 - r2) * (n - 1.0) / df_r, ssr_s / df_r
    f_st = ((max(0.0, sst_s - ssr_s) / df_m) / mse_s) if mse_s > 0.0 else float("inf")

    h_diag = np.einsum("ij,jk,ik->i", Z, ZtZ_inv, Z)
    ulev = [kept_idx[i] for i in range(n) if 1.0 - float(h_diag[i]) <= 1e-12]
    if ulev:
        return {"design": "ols_regression", "status": "blocked_unit_leverage", "outcome": outcome, "predictors": list(predictors), "expanded_predictors": exp_names, "unit_leverage_rows": ulev[:20], "error": f"Unit leverage (h_ii >= 1) at row(s) {ulev[:10]}."}

    omh = 1.0 - h_diag
    hc3_z = ZtZ_inv @ ((Z * ((res_s / omh) ** 2)[:, None]).T @ Z) @ ZtZ_inv
    wald_f = wald_p = float("nan")
    v_inv = mat_invert(hc3_z[1:, 1:].tolist())
    if v_inv is not None:
        ws = float(gamma[1:] @ np.asarray(v_inv, dtype=float) @ gamma[1:])
        if math.isfinite(ws) and ws >= 0.0:
            wald_f, wald_p = ws / float(p), f_sf(ws / float(p), df_m, df_r)

    T = np.zeros((p + 1, p + 1), dtype=float)
    T[0, 0], T[0, 1:], T[1:, 1:] = 1.0, -c_means / c_sds, np.diag(1.0 / c_sds)
    cov_ols, cov_hc3 = ysc2 * (T @ (mse_s * ZtZ_inv) @ T.T), ysc2 * (T @ hc3_z @ T.T)

    rlist = res_s.tolist()
    rsw_w, rsw_p = shapiro_wilk(rlist) if 3 <= n <= 5000 else (float("nan"), float("nan"))
    rsk, rku = skewness_g1(rlist), (excess_kurtosis_g2(rlist) if n >= 4 else float("nan"))
    rn_ok, rn_note = _practical_normality(n, rsw_p, rsk, rku, alpha=alpha)

    e2 = res_s ** 2
    sse2_t = float(np.sum((e2 - e2.mean()) ** 2))
    bp_lm = (n * max(0.0, 1.0 - float(np.sum((e2 - Z @ (ZtZ_inv @ (Z.T @ e2))) ** 2)) / sse2_t)) if sse2_t > 0.0 else 0.0
    bp_p = chi2_sf(bp_lm, p) if sse2_t > 0.0 else 1.0
    het = bool(is_finite(bp_p) and bp_p < alpha)

    vifs = {exp_names[0]: 1.0} if p == 1 else {nm: float(ZtZ_inv[j + 1, j + 1] * (n - 1)) for j, nm in enumerate(exp_names)}
    yu, tc = units.get(outcome, "unspecified"), t_ppf(1.0 - alpha / 2.0, df_r)
    coefs: List[Dict[str, Any]] = []
    for j, tnm in enumerate(["(Intercept)"] + exp_names):
        b = float(beta[j])
        so, sh = math.sqrt(max(0.0, float(cov_ols[j, j]))), math.sqrt(max(0.0, float(cov_hc3[j, j])))
        to, th = (b / so if so > 0 else float("nan")), (b / sh if sh > 0 else float("nan"))
        po, ph = (t_sf_two_sided(to, df_r) if is_finite(to) else float("nan")), (t_sf_two_sided(th, df_r) if is_finite(th) else float("nan"))
        sr, prv = (sh, ph) if het else (so, po)
        ci = [b - tc * sr, b + tc * sr]
        udesc = yu if j == 0 else (f"{yu} (interaction)" if ":" in tnm else (f"{yu} (vs ref={cat_enc[tnm.split('[T.', 1)[0]]['reference_level']})" if "[T." in tnm else f"{yu} per 1 {units.get(tnm, 'unspecified')}"))
        vv = vifs.get(tnm) if j > 0 else None
        coefs.append({
            "term": tnm, "estimate_B": _ro(b), "unit": udesc, "standardized_beta": _ro(float(gamma[j]) if (j > 0 and is_finite(sdy) and sdy > 0.0) else None),
            "se_ols": _ro(so), "t_ols": _ro(to), "p_ols": _rp(po), "se_hc3_robust": _ro(sh), "t_hc3_robust": _ro(th), "p_hc3_robust": _rp(ph),
            "recommended_se_type": "HC3_robust" if het else "OLS_classical", "recommended_p": _rp(prv), "recommended_ci95": _ci(ci[0], ci[1]),
            "vif": _ro(vv, 4) if (vv is not None and is_finite(vv)) else None, "ci_p_consistency": _ci_p_ok(ci[0], ci[1], prv, alpha),
        })

    c_thr = 4.0 / n
    c_arr = (((res_s ** 2) / ((p + 1) * mse_s)) * (h_diag / (omh ** 2))) if mse_s > 0.0 else np.zeros(n)
    ord_c = [int(i) for i in np.argsort(-c_arr)]
    infl_idx = [i for i in ord_c if float(c_arr[i]) > c_thr]
    mc_idx = kept_idx[ord_c[0]] if ord_c else None
    mc_val = float(c_arr[ord_c[0]]) if ord_c else None
    hvif = {k: round(v, 3) for k, v in vifs.items() if v is not None and v > 5.0}

    hi_refit: Optional[Dict[str, Any]] = None
    all_cooks_refit: Optional[Dict[str, Any]] = None
    infl_raw = [kept_idx[i] for i in infl_idx]
    if _allow_influence_refit and infl_idx and mc_idx is not None and mc_val is not None and mc_val > max(c_thr, 0.05) and n > p + 4:
        rf = ols_regression([r for ir, r in enumerate(rows) if r.get("_raw_row_index", ir) != mc_idx], outcome, predictors, units=units, alpha=alpha, categorical_predictors=categorical_predictors, reference_levels=reference_levels, _allow_influence_refit=False)
        if rf.get("status") == "ok":
            osig = {c["term"]: (c["recommended_p"] is not None and float(c["recommended_p"]) < alpha) for c in coefs if c["term"] != "(Intercept)"}
            oc_m = {c["term"]: c for c in coefs}
            flips = [{"term": rc["term"], "p_original": oc_m[rc["term"]]["recommended_p"], "p_without_top": rc["recommended_p"], "became_significant": ns} for rc in rf.get("coefficients", []) if rc["term"] in osig for ns in [bool(rc["recommended_p"] is not None and float(rc["recommended_p"]) < alpha)] if ns != osig[rc["term"]]]
            r2_nt = (rf.get("model_fit") or {}).get("r_squared")
            hi_refit = {"dropped_raw_row_0based": mc_idx, "dropped_raw_row_1based": mc_idx + 1, "dropped_cooks_d": _ro(mc_val, 6), "n_without_top": rf.get("n_complete"), "r_squared_without_top": r2_nt, "delta_r_squared": _ro(float(r2_nt) - r2, 6) if r2_nt is not None else None, "f_p_without_top": (rf.get("model_fit") or {}).get("p_value"), "terms_significance_changed": flips}
    if _allow_influence_refit and infl_raw and (n - len(infl_raw)) > p + 3:
        iset = set(infl_raw)
        rf_all = ols_regression([r for ir, r in enumerate(rows) if r.get("_raw_row_index", ir) not in iset], outcome, predictors, units=units, alpha=alpha, categorical_predictors=categorical_predictors, reference_levels=reference_levels, _allow_influence_refit=False)
        if rf_all.get("status") == "ok":
            r2_a = (rf_all.get("model_fit") or {}).get("r_squared")
            all_cooks_refit = {"n_dropped": len(infl_raw), "dropped_raw_rows_1based": [x + 1 for x in infl_raw[:20]], "n_remaining": rf_all.get("n_complete"), "r_squared_without_cooks": r2_a, "delta_r_squared": _ro(float(r2_a) - r2, 6) if r2_a is not None else None, "f_p_without_cooks": (rf_all.get("model_fit") or {}).get("p_value")}

    return {
        "design": "ols_regression", "status": "ok", "outcome": outcome, "predictors": list(predictors), "expanded_predictors": exp_names,
        "categorical_encodings": cat_enc, "n_total_rows": len(rows), "n_complete": n, "n_dropped_missing": n_drop, "alpha": alpha,
        "model_fit": {"r_squared": _ro(r2), "adjusted_r_squared": _ro(adj_r2), "f_statistic": _ro(f_st) if math.isfinite(f_st) else None, "df_model": df_m, "df_resid": df_r, "p_value": _rp(f_sf(f_st, df_m, df_r) if math.isfinite(f_st) else 0.0), "wald_hc3_f_statistic": _ro(wald_f) if is_finite(wald_f) else None, "wald_hc3_p_value": _rp(wald_p) if is_finite(wald_p) else None, "residual_se_rmse": _ro(math.sqrt(max(0.0, mse_s * ysc2)))},
        "diagnostics": {
            "residual_normality": {"W": _ro(rsw_w), "p_value": _rp(rsw_p), "skewness_g1": _ro(rsk), "excess_kurtosis_g2": _ro(rku), "practically_normal": rn_ok, "note": rn_note},
            "heteroscedasticity_breusch_pagan": {"LM_chi2": _ro(bp_lm), "df": p, "p_value": _rp(bp_p), "heteroscedasticity_detected": het},
            "multicollinearity_vif": {k: (_ro(v, 4) if (v is not None and is_finite(v)) else "inf") for k, v in vifs.items()},
            "high_vif_warnings_gt5": hvif,
            "influential_points_cooks_d": {
                "threshold_4_over_n": _ro(c_thr, 6), "count_exceeding_threshold": len(infl_idx), "count_exceeding_1": sum(1 for i in infl_idx if float(c_arr[i]) > 1.0),
                "max_cooks_d": _ro(mc_val, 6), "max_cooks_d_row_0based": mc_idx, "max_cooks_d_row_1based": (mc_idx + 1) if mc_idx is not None else None,
                "top_records": [{"row_index": kept_idx[i], "raw_row_number": kept_idx[i] + 1, "cooks_d": _ro(float(c_arr[i]), 6), "leverage_h_ii": _ro(float(h_diag[i]), 4)} for i in infl_idx[:10]],
                "high_influence_refit": hi_refit,
                "all_cooks_gt_4_n_refit": all_cooks_refit,
            },
        },
        "coefficients": coefs,
        "decision_trace": [f"OLS n={n} (dropped {n_drop}); BP p={_fp(bp_p)} -> {'HC3 robust SE' if het else 'classical OLS SE'}; VIF {'flagged ' + str(hvif) if hvif else '<=5'}."],
    }


def contingency_analysis(rows: Sequence[Dict[str, Any]], row_var: str, col_var: str, alpha: float = 0.05, seed: int = 42, n_boot: int = 1000, yates_correction: bool = False) -> Dict[str, Any]:
    pairs, n_miss = [], 0
    for r in rows:
        a, b = r.get(row_var), r.get(col_var)
        if a is None or b is None or str(a).strip() == "" or str(b).strip() == "":
            n_miss += 1
        else:
            pairs.append((str(a).strip(), str(b).strip()))

    n, rlvls, clvls = len(pairs), sorted({a for a, _ in pairs}), sorted({b for _, b in pairs})
    rc, cc = len(rlvls), len(clvls)
    if n < 2 or rc < 2 or cc < 2:
        return {"design": "categorical_contingency", "status": "blocked_insufficient_levels", "variables": [row_var, col_var], "n_complete": n, "n_missing": n_miss, "row_levels": rlvls, "col_levels": clvls, "error": f"Need >=2 levels in both variables; got {rc}x{cc}."}

    r_i, c_i = {v: i for i, v in enumerate(rlvls)}, {v: j for j, v in enumerate(clvls)}
    obs = np.zeros((rc, cc), dtype=int)
    for a, b in pairs:
        obs[r_i[a], c_i[b]] += 1
    rtot, ctot = obs.sum(axis=1), obs.sum(axis=0)
    exp = np.outer(rtot, ctot) / float(n)

    n_cells, lt5, lt1 = rc * cc, int(np.sum(exp < 5.0)), int(np.sum(exp < 1.0))
    c2_ok = (lt1 == 0) and (lt5 / n_cells <= 0.20)
    c2_p, df = float(np.sum(((obs - exp) ** 2) / np.maximum(exp, 1e-30))), (rc - 1) * (cc - 1)
    p_c2_p = chi2_sf(c2_p, df)
    c2_y = float(np.sum((np.maximum(0.0, np.abs(obs - exp) - 0.5) ** 2) / np.maximum(exp, 1e-30))) if (rc == 2 and cc == 2) else None
    p_c2_y = chi2_sf(c2_y, 1) if c2_y is not None else None
    use_y = bool(yates_correction and c2_y is not None)
    c2_st, p_c2 = (c2_y, p_c2_y) if use_y else (c2_p, p_c2_p)

    mdim = min(rc - 1, cc - 1)
    cv = math.sqrt(c2_st / (n * mdim)) if (n * mdim) > 0 else 0.0
    phi2_c = max(0.0, c2_st / n - df / max(1, n - 1))
    den_c = min(rc - ((rc - 1) ** 2) / max(1, n - 1) - 1.0, cc - ((cc - 1) ** 2) / max(1, n - 1) - 1.0)
    cv_corr = math.sqrt(phi2_c / den_c) if den_c > 1e-12 else 0.0

    bd = np.random.default_rng(seed).multinomial(n, obs.ravel() / float(n), size=min(n_boot, 800)).reshape(-1, rc, cc)
    be = (bd.sum(axis=2, keepdims=True) * bd.sum(axis=1, keepdims=True)) / float(n)
    bvs = sorted(np.sqrt(np.sum(np.where(be > 0, ((bd - be) ** 2) / np.maximum(be, 1e-30), 0.0), axis=(1, 2)) / (n * mdim)).tolist())
    cv_ci = _ci(quantile(bvs, alpha / 2.0), quantile(bvs, 1.0 - alpha / 2.0))

    counts = obs.tolist()
    fisher_res = tbt = None
    if rc == 2 and cc == 2:
        a, b, c, d = counts[0][0], counts[0][1], counts[1][0], counts[1][1]
        or_v, pf = fisher_exact_2x2(counts)
        fisher_res = {"test": "Fisher's exact test (2x2 two-sided)", "status": "ok", "odds_ratio": _ro(or_v) if is_finite(or_v) else "inf", "p_value": _rp(pf)}
        hal = min(a, b, c, d) == 0
        aa, bb, cc_, dd = (a + 0.5, b + 0.5, c + 0.5, d + 0.5) if hal else (float(a), float(b), float(c), float(d))
        lor, hw = math.log((aa * dd) / (bb * cc_)), norm_ppf(1.0 - alpha / 2.0) * math.sqrt(1.0 / aa + 1.0 / bb + 1.0 / cc_ + 1.0 / dd)
        rd, rlo, rhi = newcombe_wilson_rd_ci(a, a + b, c, c + d, alpha=alpha)
        rci = _ci(rlo, rhi)
        tbt = {"odds_ratio": {"estimate": _ro(or_v) if is_finite(or_v) else "inf", "ci95_woolf": _ci(math.exp(lor - hw), math.exp(lor + hw)), "haldane_0_5_applied": hal}, "risk_difference_col0": {"direction": f"P({clvls[0]}|{rlvls[0]}) - P({clvls[0]}|{rlvls[1]})", "estimate": _ro(rd), "ci95": rci, "ci95_newcombe_wilson": rci}}

    pw_supps: List[Dict[str, Any]] = []
    if cc == 2 and 3 <= rc <= 8 and np.any(obs == 0):
        ti = next((j for j, cl in enumerate(clvls) if cl.lower() in ("pass", "yes", "true", "1", "success", "positive")), 0)
        oi, rps = 1 - ti, []
        for i1 in range(rc):
            for i2 in range(i1 + 1, rc):
                a2, b2, c2, d2 = counts[i1][ti], counts[i1][oi], counts[i2][ti], counts[i2][oi]
                or2, pf2 = fisher_exact_2x2([[a2, b2], [c2, d2]])
                rd2, rlo2, rhi2 = newcombe_wilson_rd_ci(a2, a2 + b2, c2, c2 + d2, alpha=alpha)
                rps.append(pf2)
                pw_supps.append({"pair": f"{rlvls[i1]} vs {rlvls[i2]}", "target_outcome": clvls[ti], "table_2x2": [[a2, b2], [c2, d2]], "has_zero_cell": min(a2, b2, c2, d2) == 0, "fisher_exact_p": _rp(pf2), "odds_ratio": _ro(or2) if is_finite(or2) else "inf", "risk_difference": _ro(rd2), "rd_ci95_newcombe_wilson": _ci(rlo2, rhi2)})
        for it2, ph2 in zip(pw_supps, adjust_pvalues(rps, "holm")):
            it2["fisher_p_holm"] = _rp(ph2)

    rprops = {rl: {cl: {"count": counts[i][j], "row_total": int(rtot[i]), "proportion": _ro(counts[i][j] / float(rtot[i])), "ci95_wilson": _ci(*wilson_ci(counts[i][j], int(rtot[i]), alpha=alpha))} for j, cl in enumerate(clvls)} for i, rl in enumerate(rlvls)}
    z2x2 = rc == 2 and cc == 2 and bool(np.any(obs == 0))
    pk, dt = ("fisher_exact", [f"2x2 sparse ({lt5}/{n_cells} < 5) or n={n}<40 -> Fisher's exact test."]) if (rc == 2 and cc == 2 and (not c2_ok or n < 40)) else ("pearson_chi2", [f"Expected counts ({lt5}/{n_cells} < 5) -> Pearson chi-square test."])
    c2_res: Dict[str, Any] = {"test": "Pearson chi-square test of independence (Yates-corrected)" if use_y else "Pearson chi-square test of independence", "status": "ok" if c2_ok else "caution_sparse_expected_counts", "chi2": _ro(c2_st), "df": df, "p_value": _rp(p_c2), "yates_correction": use_y}
    if rc == 2 and cc == 2:
        c2_res.update({"chi2_uncorrected": _ro(c2_p), "p_value_uncorrected": _rp(p_c2_p), "chi2_yates": _ro(c2_y), "p_value_yates": _rp(p_c2_y), **({"observed_zero_cell_present": True, "fisher_exact_supplement": dict(fisher_res)} if (z2x2 and fisher_res) else {})})
    tmap: Dict[str, Any] = {"pearson_chi2": c2_res, **({"fisher_exact": fisher_res} if fisher_res else {})}

    return {
        "design": "categorical_contingency", "status": "ok" if (pk == "fisher_exact" or c2_ok) else "partial_assumption_warning",
        "variables": [row_var, col_var], "n_complete": n, "n_missing": n_miss, "row_levels": rlvls, "col_levels": clvls,
        "observed_counts": counts, "expected_counts": [[_ro(float(v), 4) for v in row] for row in exp], "row_proportions_wilson_ci": rprops,
        "assumptions": {"cells_expected_lt_5": lt5, "cells_expected_lt_1": lt1, "observed_zero_cell_in_2x2": z2x2, "total_cells": n_cells, "chi2_assumption_met": c2_ok},
        "decision_trace": dt, "primary_test_key": pk, "primary_test": tmap[pk], "all_tests": tmap,
        "effect_sizes": {"cramers_v": {"estimate": _ro(cv), "bias_corrected_bergsma": _ro(cv_corr), "ci95_bootstrap": cv_ci}, "two_by_two": tbt, "pairwise_2x2_zero_cell_supplements": pw_supps},
    }


def _design_eff(design: Optional[str], key: str, es: Dict[str, Any], to: Dict[str, Any]) -> Tuple[Any, Any, Any]:
    if design == "two_independent_groups":
        hl, md = es.get("hodges_lehmann_shift") or {}, es.get("mean_difference") or {}
        return (hl.get("estimate"), (es.get("cliffs_delta") or {}).get("estimate"), hl.get("ci95_order_stat") or hl.get("ci95_bootstrap")) if key == "mann_whitney_u" else (to.get("mean_diff", md.get("estimate")), (es.get("hedges_g_welch") or {}).get("estimate"), to.get("mean_diff_ci") or md.get("ci95"))
    if design == "paired_two_conditions":
        hlp, mp = es.get("hodges_lehmann_pseudomedian") or {}, es.get("mean_paired_difference") or {}
        return (hlp.get("estimate"), es.get("matched_rank_biserial_r"), hlp.get("ci95_order_stat") or hlp.get("ci95_bootstrap")) if key == "wilcoxon_signed_rank" else (to.get("mean_diff", mp.get("estimate")), (es.get("cohens_dz") or {}).get("estimate"), to.get("mean_diff_ci") or mp.get("ci95"))
    if design == "k_independent_groups":
        src = (es.get("epsilon_squared_kruskal") if key == "kruskal_wallis" else es.get("omega_squared")) or {}
        return src.get("estimate"), src.get("estimate"), src.get("ci95_bootstrap")
    if design == "bivariate_correlation":
        est = to.get("r") if to.get("r") is not None else to.get("rho")
        return est, est, to.get("ci95_fisher_z") or to.get("ci95_bootstrap")
    if design == "one_sample_test":
        return (to.get("hodges_lehmann_shift"), to.get("matched_rank_biserial_r"), to.get("ci95_order_stat")) if key == "wilcoxon_signed_rank" else (to.get("mean_diff"), (es.get("cohens_d") or {}).get("estimate"), to.get("mean_diff_ci"))
    return to.get("mean_diff"), None, to.get("mean_diff_ci") or to.get("ci95_bootstrap")


def build_sensitivity_matrix(primary_result: Dict[str, Any], cleaned_rows: Sequence[Dict[str, Any]], deduplicated_rows: Sequence[Dict[str, Any]], outlier_indices: Sequence[int], analysis_spec: Dict[str, Any], alpha: float = 0.05, seed: int = 42) -> Dict[str, Any]:
    design = primary_result.get("design")
    p_main = (primary_result.get("primary_test") or primary_result.get("model_fit") or {}).get("p_value")
    sig_m = bool(p_main is not None and is_finite(p_main) and float(p_main) < alpha)

    def _met(ro: Dict[str, Any]) -> Dict[str, Any]:
        des = ro.get("design")
        if des == "ols_regression":
            mf = ro.get("model_fit") or {}
            r2 = mf.get("r_squared")
            return {"n_used": ro.get("n_complete"), "method": "OLS Regression", "p_value": mf.get("p_value"), "r_squared": r2, "point_estimate": r2, "effect_size": _ro(r2 / max(1e-12, 1.0 - r2)) if (r2 is not None and is_finite(r2) and r2 < 1.0) else None, "ci95": None}
        pt, pk = ro.get("primary_test") or {}, str(ro.get("primary_test_key") or "")
        nu = sum((ro.get("assumptions") or {}).get("group_sizes", {}).values()) if des in ("two_independent_groups", "k_independent_groups") else (ro.get("n_complete_pairs") or ro.get("n_complete"))
        pe, ev, ci = _design_eff(des, pk, ro.get("effect_sizes") or {}, pt)
        return {"n_used": nu, "method": str(pt.get("test") or pk or des or "unknown"), "p_value": pt.get("p_value"), "point_estimate": pe, "effect_size": ev, "ci95": ci}

    pm = _met(primary_result)
    scens: List[Dict[str, Any]] = [{"scenario": "primary", **pm, "significant_at_alpha": sig_m}]
    p_pe, p_ci = pm.get("point_estimate"), pm.get("ci95")

    def _push(snm: str, md: Dict[str, Any], **ex: Any) -> None:
        pv, ape = md.get("p_value"), md.get("point_estimate")
        sig = bool(pv is not None and is_finite(pv) and float(pv) < alpha)
        dflip = bool(p_pe is not None and ape is not None and is_finite(p_pe) and is_finite(ape) and float(p_pe) * float(ape) < 0.0)
        out_ci = bool(ape is not None and is_finite(ape) and isinstance(p_ci, list) and len(p_ci) == 2 and is_finite(p_ci[0]) and is_finite(p_ci[1]) and (float(ape) < float(p_ci[0]) or float(ape) > float(p_ci[1])))
        scens.append({"scenario": snm, **ex, **md, "significant_at_alpha": sig, "agrees_with_primary": (sig == sig_m) if (pv is not None and is_finite(pv)) else None, "direction_flip": dflip, "outside_primary_ci": out_ci})

    ak = primary_result.get("sensitivity_counterpart_key")
    if ak and ak in primary_result.get("all_tests", {}):
        at = primary_result["all_tests"][ak]
        pe, ev, ci = _design_eff(design, str(ak), primary_result.get("effect_sizes") or {}, at)
        _push("alternative_method_same_data", {"n_used": pm.get("n_used"), "method": at.get("test") or ak, "p_value": at.get("p_value"), "point_estimate": pe, "effect_size": ev, "ci95": ci})

    fm_spec = analysis_spec.get("method")

    def _rerun(sub: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        oc, gc = analysis_spec.get("outcome"), analysis_spec.get("group")
        if design in ("two_independent_groups", "k_independent_groups") and oc and gc:
            gm: Dict[str, List[Any]] = defaultdict(list)
            for r in sub:
                if r.get(gc) is not None and str(r.get(gc)).strip() != "":
                    gm[str(r.get(gc))].append(r.get(oc))
            go = analysis_spec.get("group_order")
            ko = ([str(g) for g in go if str(g) in gm] + [k for k in sorted(gm) if k not in set(map(str, go))]) if go else sorted(gm)
            return compare_k_groups({k: gm[k] for k in ko}, outcome_name=oc, unit=analysis_spec.get("unit"), alpha=alpha, seed=seed, n_boot=300, forced_method=fm_spec)
        if design == "bivariate_correlation" and analysis_spec.get("x") and analysis_spec.get("y"):
            return correlation_analysis(analysis_spec["x"], [r.get(analysis_spec["x"]) for r in sub], analysis_spec["y"], [r.get(analysis_spec["y"]) for r in sub], alpha=alpha, seed=seed, n_boot=300, forced_method=fm_spec)
        if design == "paired_two_conditions" and analysis_spec.get("col1") and analysis_spec.get("col2"):
            return compare_paired(analysis_spec["col1"], [r.get(analysis_spec["col1"]) for r in sub], analysis_spec["col2"], [r.get(analysis_spec["col2"]) for r in sub], alpha=alpha, seed=seed, n_boot=300, forced_method=fm_spec)
        if design == "one_sample_test" and oc and analysis_spec.get("mu0") is not None:
            return one_sample_test([r.get(oc) for r in sub], outcome_name=oc, mu0=float(analysis_spec["mu0"]), unit=analysis_spec.get("unit"), alpha=alpha, seed=seed, n_boot=300, forced_method=fm_spec)
        return ols_regression(sub, oc, analysis_spec["predictors"], alpha=alpha) if (design == "ols_regression" and oc and analysis_spec.get("predictors")) else None

    oset = set(outlier_indices)
    if oset:
        rn = _rerun([r for r in cleaned_rows if r.get("_raw_row_index") not in oset])
        if rn and rn.get("status") == "ok":
            _push("outliers_excluded", _met(rn), n_outliers_removed=len(oset))
    if design == "ols_regression":
        acr = ((primary_result.get("diagnostics") or {}).get("influential_points_cooks_d") or {}).get("all_cooks_gt_4_n_refit")
        if isinstance(acr, dict) and acr.get("r_squared_without_cooks") is not None:
            r2c = float(acr["r_squared_without_cooks"])
            _push("cooks_d_gt_4n_removed", {"n_used": acr.get("n_remaining"), "method": "OLS Regression", "p_value": acr.get("f_p_without_cooks"), "r_squared": r2c, "point_estimate": r2c, "effect_size": _ro(r2c / max(1e-12, 1.0 - r2c)) if r2c < 1.0 else None, "ci95": None}, n_cooks_removed=acr.get("n_dropped"))
    if len(deduplicated_rows) < len(cleaned_rows):
        rd = _rerun(deduplicated_rows)
        if rd and rd.get("status") == "ok":
            _push("exact_duplicates_removed", _met(rd), n_duplicates_removed=len(cleaned_rows) - len(deduplicated_rows))

    dis = [s["scenario"] for s in scens[1:] if s.get("agrees_with_primary") is False]
    out_cis = [s["scenario"] for s in scens[1:] if s.get("outside_primary_ci") is True]
    vmap = {("outliers_excluded",): "sensitive_to_outliers", ("alternative_method_same_data",): "sensitive_to_method", ("exact_duplicates_removed",): "sensitive_to_duplicates", ("cooks_d_gt_4n_removed",): "sensitive_to_outliers"}
    verd = "inconclusive_blocked" if (p_main is None or not is_finite(p_main)) else ("robust" if not dis else vmap.get(tuple(dis), "mixed_sensitivity"))
    return {"alpha": alpha, "scenarios": scens, "disagreeing_scenarios": dis, "outside_primary_ci_scenarios": out_cis, "robustness_verdict": verd, "note": f"Consistent at alpha={alpha}." if verd == "robust" else f"Sensitivity divergence ({verd}: {dis})."}


_REJ_TABLE = {
    "k_independent_groups": (("Unadjusted pairwise t-tests", "Inflates Type I error."), {"kruskal_wallis": ("Parametric ANOVA", "Non-normal/zero-var."), "welch_anova": ("Classic ANOVA + Tukey", "Levene p<alpha."), "*": ("Uncorrected Fisher LSD", "Tukey HSD controls FWER.")}),
    "two_independent_groups": (("Paired test", "Groups independent."), {"mann_whitney_u": ("Parametric t-test", "Non-normal/zero-var."), "*": ("Pooled Student t", "Welch avoids equal-var.")}),
    "paired_two_conditions": (("Independent two-sample test", "Ignores pairing."), {"wilcoxon_signed_rank": ("Paired t-test", "Diffs non-normal."), "*": ("Marginal normality", "Need diff normality.")}),
}


def build_rejected_methods(result: Dict[str, Any]) -> List[Dict[str, str]]:
    des, st, pk = str(result.get("design", "unknown")), str(result.get("status", "")), str(result.get("primary_test_key") or "")
    mk = lambda pairs: [{"rejected_method": m, "reason": r} for m, r in pairs]
    if st.startswith("blocked"):
        return mk([("Forced p-value", f"Blocked ({st}).")])
    if des in _REJ_TABLE:
        b0, by_k = _REJ_TABLE[des]
        return mk([b0, by_k.get(pk, by_k["*"])])
    if des == "bivariate_correlation":
        return mk(([("Pearson r", "Non-normal -> Spearman.")] if pk == "spearman" else []) + [("Median split", "Discards info.")])
    if des == "ols_regression":
        het = bool(((result.get("diagnostics") or {}).get("heteroscedasticity_breusch_pagan") or {}).get("heteroscedasticity_detected"))
        return mk([("Classical SE alone", "BP p<alpha -> HC3.") if het else ("OLS without diagnostics", "Need VIF/Cook."), ("Univariable screen", "Need multivariable OLS.")])
    if des == "categorical_contingency":
        return mk(([("Chi-square alone", "Sparse/zero cell -> Fisher.")] if (pk == "fisher_exact" or (result.get("primary_test") or {}).get("observed_zero_cell_present")) else []) + [("Parametric on counts", "Need contingency test.")])
    return mk([("Unchecked parametric", "Audit required.")])


def interpret_analysis(result: Dict[str, Any], sensitivity: Optional[Dict[str, Any]] = None, human_confirmations: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
    des, alpha, st = result.get("design", "unknown"), result.get("alpha", 0.05), str(result.get("status", "unknown"))
    rej = build_rejected_methods(result)
    if st.startswith("blocked"):
        return {"headline": f"Blocked ({st}): {result.get('error', 'invalid data')}.", "robustness_statement": "Not applicable.", "robustness_verdict": (sensitivity or {}).get("robustness_verdict", "inconclusive_blocked"), "rejected_methods": rej, "limitations_and_scope": ["Preconditions failed."], "human_confirmation_required": list(human_confirmations or [])}

    pt, es, unit = result.get("primary_test") or {}, result.get("effect_sizes") or {}, result.get("unit") or ""
    pv, tnm = pt.get("p_value"), pt.get("test") or result.get("primary_test_key")
    sig = bool(pv is not None and is_finite(pv) and float(pv) < alpha)

    if des == "two_independent_groups":
        g1, g2 = result["groups"]
        est = f"HL={es['hodges_lehmann_shift']['estimate']} {unit}, delta={es['cliffs_delta']['estimate']}" if result["primary_test_key"] == "mann_whitney_u" else f"diff={es['mean_difference']['estimate']} {unit} (CI {es['mean_difference']['ci95']}), g={es['hedges_g_welch']['estimate']}"
        hl = f"{tnm} ({result['outcome']}: {g1} vs {g2}): p={_fp(pv)} ({'significant' if sig else 'non-significant'} at alpha={alpha}; {est})."
    elif des == "k_independent_groups":
        ess = f"eps^2={es['epsilon_squared_kruskal']['estimate']}" if result["primary_test_key"] == "kruskal_wallis" else f"omega^2={es['omega_squared']['estimate']}"
        ns = sum(1 for p in result.get("post_hoc", {}).get("pairs", []) if p.get("significant"))
        hl = f"{tnm} ({result['outcome']}, {len(result['groups'])} groups): p={_fp(pv)}, {ess}; post-hoc ({result['post_hoc']['method']}): {ns}/{result['post_hoc']['n_comparisons']} sig."
    elif des == "paired_two_conditions":
        c1, c2 = result["conditions"]
        est = f"HL={es['hodges_lehmann_pseudomedian']['estimate']} {unit}" if result.get("primary_test_key") == "wilcoxon_signed_rank" else f"diff={es['mean_paired_difference']['estimate']} {unit}, dz={es['cohens_dz']['estimate']}"
        hl = f"{tnm} ({c1} - {c2}, n={result['n_complete_pairs']} pairs): p={_fp(pv)} ({est})."
    elif des == "bivariate_correlation":
        v1, v2 = result["variables"]
        hl = f"{tnm} ({v1} vs {v2}, n={result['n_complete_pairs']}): est={pt.get('r') if 'r' in pt else pt.get('rho')} (p={_fp(pv)})."
    elif des == "ols_regression":
        mf = result["model_fit"]
        hl = f"OLS ({result['outcome']} ~ {len(result['predictors'])} preds, n={result['n_complete']}): R^2={mf['r_squared']} (adj {mf['adjusted_r_squared']}), F({mf['df_model']},{mf['df_resid']})={mf['f_statistic']}, p={_fp(mf['p_value'])}."
    elif des == "categorical_contingency":
        v1, v2 = result["variables"]
        hl = f"{tnm} ({v1} x {v2}, n={result['n_complete']}): p={_fp(pv)}, Cramer's V={es['cramers_v']['estimate']}."
    elif des == "one_sample_test":
        est = f"HL={es['hodges_lehmann_shift']['estimate']} {unit}" if result.get("primary_test_key") == "wilcoxon_signed_rank" else f"diff={es['mean_difference']['estimate']} {unit} (CI {es['mean_difference']['ci95']}), d={es['cohens_d']['estimate']}"
        hl = f"{tnm} ({result['outcome']} vs mu0={result['mu0']}, n={result['n_complete']}): p={_fp(pv)} ({est})."
    elif des == "one_sample_proportion":
        hl = f"{tnm} ({result['outcome']}=='{result['success_level']}' vs p0={result['p0']}, n={result['n_complete']}): obs={es['observed_proportion']['estimate']} (Wilson CI {es['observed_proportion']['ci95_wilson']}), p={_fp(pv)}."
    elif des == "repeated_k_conditions":
        ns = sum(1 for p in result.get("post_hoc", {}).get("pairs", []) if p.get("significant"))
        hl = f"{tnm} ({result['outcome']}, {len(result['conditions'])} conds, n={result['n_complete_subjects']} blocks): p={_fp(pv)}, W={es['kendalls_w']['estimate']}; post-hoc: {ns}/{result['post_hoc']['n_comparisons']} sig."
    else:
        hl = f"{des}: p={_fp(pv)}."

    lims = ["Associations do not prove causality.", "95% CIs bound parameter precision, not individual spread."]
    if result.get("primary_test_key") in ("mann_whitney_u", "kruskal_wallis"):
        lims.append("Rank tests compare distributions; do not interpret as median difference if group shapes differ.")
    return {"headline": hl, "robustness_statement": (sensitivity or {}).get("note", "N/A"), "robustness_verdict": (sensitivity or {}).get("robustness_verdict", "not_evaluated"), "rejected_methods": rej, "limitations_and_scope": lims, "human_confirmation_required": list(human_confirmations or [])}


def build_nested_ols_comparisons(analyses: Sequence[Dict[str, Any]], alpha: float = 0.05) -> List[Dict[str, Any]]:
    ols_ok = [a for a in analyses if isinstance(a, dict) and isinstance(a.get("result"), dict) and a["result"].get("design") == "ols_regression" and a["result"].get("status") == "ok"]
    comps, seen = [], set()
    for i, a_s in enumerate(ols_ok):
        rs = a_s["result"]
        out_s, ps_s = rs.get("outcome"), set(rs.get("predictors") or [])
        if not ps_s:
            continue
        for j, a_b in enumerate(ols_ok):
            rb = a_b["result"]
            ps_b, pk = set(rb.get("predictors") or []), (a_s.get("name"), a_b.get("name"))
            if i == j or rb.get("outcome") != out_s or not (ps_s < ps_b) or pk in seen:
                continue
            seen.add(pk)
            csm, cbm = {c["term"]: c for c in (rs.get("coefficients") or []) if c.get("term") != "(Intercept)"}, {c["term"]: c for c in (rb.get("coefficients") or []) if c.get("term") != "(Intercept)"}
            r2s, r2b = float((rs.get("model_fit") or {}).get("r_squared") or 0.0), float((rb.get("model_fit") or {}).get("r_squared") or 0.0)
            for term, cs in csm.items():
                cb = cbm.get(term)
                if cb and is_finite(cs.get("estimate_B")) and is_finite(cb.get("estimate_B")):
                    bsf, bbf = float(cs["estimate_B"]), float(cb["estimate_B"])
                    ps, pb = cs.get("recommended_p"), cb.get("recommended_p")
                    comps.append({
                        "outcome": out_s, "base_model": a_s.get("name"), "expanded_model": a_b.get("name"), "added_covariates": sorted(ps_b - ps_s), "term": term,
                        "n_base": rs.get("n_complete"), "n_expanded": rb.get("n_complete"), "beta_base": cs["estimate_B"], "p_base": ps, "p_hc3_base": cs.get("p_hc3_robust"),
                        "beta_expanded": cb["estimate_B"], "p_expanded": pb, "p_hc3_expanded": cb.get("p_hc3_robust"), "delta_beta": round(bbf - bsf, 6),
                        "delta_beta_pct": round((100.0 * (bbf - bsf) / abs(bsf)) if abs(bsf) > 1e-12 else 0.0, 2), "direction_changed": bool(bsf * bbf < 0.0),
                        "significance_changed": bool((ps is not None and is_finite(ps) and float(ps) < alpha) != (pb is not None and is_finite(pb) and float(pb) < alpha)),
                        "vif_expanded": cb.get("vif"), "r2_base": round(r2s, 6), "r2_expanded": round(r2b, 6), "delta_r_squared": round(r2b - r2s, 6),
                    })
    return comps
