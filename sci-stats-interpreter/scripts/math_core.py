"""Scientific mathematical and statistical distribution primitives (NumPy/SciPy-backed)."""

from __future__ import annotations

import importlib.metadata as _imeta
import math
import random
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import optimize as sp_opt
from scipy import stats as sp_stats

_GL_X, _GL_W = np.polynomial.legendre.leggauss(24)


def backend_info() -> Dict[str, object]:
    info: Dict[str, object] = {"numpy": getattr(np, "__version__", None), "mode": "scipy"}
    for pkg in ("scipy", "pandas", "statsmodels", "matplotlib"):
        try:
            info[pkg] = _imeta.version(pkg)
        except Exception:
            info[pkg] = None
    return info


def is_finite(x: object) -> bool:
    try:
        return math.isfinite(float(x))  # type: ignore[arg-type]
    except Exception:
        return False


def mean(vals: Sequence[float]) -> float:
    return math.fsum(vals) / len(vals) if vals else float("nan")


def variance(vals: Sequence[float], ddof: int = 1) -> float:
    n = len(vals)
    if n <= ddof:
        return float("nan")
    m = mean(vals)
    return math.fsum((x - m) ** 2 for x in vals) / (n - ddof)


def stdev(vals: Sequence[float], ddof: int = 1) -> float:
    v = variance(vals, ddof=ddof)
    return float("nan") if math.isnan(v) else math.sqrt(max(0.0, v))


def quantile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return float("nan")
    if q <= 0.0:
        return float(sorted_vals[0])
    if q >= 1.0:
        return float(sorted_vals[-1])
    pos = q * (n - 1)
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def median(vals: Sequence[float]) -> float:
    return quantile(sorted(vals), 0.5) if vals else float("nan")


def mad_raw(vals: Sequence[float]) -> float:
    if not vals:
        return float("nan")
    med = median(vals)
    return median([abs(x - med) for x in vals])


def rankdata(vals: Sequence[float]) -> Tuple[List[float], List[int]]:
    if not vals:
        return [], []
    ranks = sp_stats.rankdata(vals, method="average").tolist()
    _, counts = np.unique(np.asarray(vals, dtype=float), return_counts=True)
    return [float(r) for r in ranks], [int(c) for c in counts if c > 1]


def skewness_g1(vals: Sequence[float]) -> float:
    if len(vals) < 3:
        return float("nan")
    return 0.0 if stdev(vals, ddof=0) <= 0.0 else float(sp_stats.skew(vals, bias=False))


def excess_kurtosis_g2(vals: Sequence[float]) -> float:
    if len(vals) < 4 or stdev(vals, ddof=0) <= 0.0:
        return float("nan")
    return float(sp_stats.kurtosis(vals, fisher=True, bias=False))


def norm_cdf(x: float) -> float:
    return float(sp_stats.norm.cdf(x))


def norm_sf(x: float) -> float:
    return float(sp_stats.norm.sf(x))


def norm_ppf(p: float) -> float:
    return float(sp_stats.norm.ppf(p))


def t_sf_two_sided(t_val: float, df: float) -> float:
    return float(2.0 * sp_stats.t.sf(abs(t_val), df)) if (df > 0.0 and math.isfinite(t_val)) else float("nan")


def t_ppf(p: float, df: float) -> float:
    return float(sp_stats.t.ppf(p, df)) if df > 0.0 else float("nan")


def f_sf(f_val: float, df1: float, df2: float) -> float:
    if df1 <= 0.0 or df2 <= 0.0 or not math.isfinite(f_val):
        return float("nan")
    return 1.0 if f_val <= 0.0 else float(sp_stats.f.sf(f_val, df1, df2))


def chi2_sf(x: float, df: float) -> float:
    if df <= 0.0 or not math.isfinite(x):
        return float("nan")
    return 1.0 if x <= 0.0 else float(sp_stats.chi2.sf(x, df))


def shapiro_wilk(vals: Sequence[float]) -> Tuple[float, float]:
    x = [float(v) for v in vals if is_finite(v)]
    if len(x) < 3:
        return float("nan"), float("nan")
    if max(x) - min(x) <= 0.0:
        return 1.0, 1.0
    res = sp_stats.shapiro(x)
    return float(res.statistic), float(res.pvalue)


def _studentized_range_normal_sf(w: float, k: int) -> float:
    if w <= 0.0:
        return 1.0
    if k == 2:
        return math.erfc(w / 2.0)
    z0 = -0.5 * w
    edges = (z0 - 10.0, z0 - 3.5, z0, z0 + 3.5, z0 + 10.0)
    total = 0.0
    for a, b in zip(edges[:-1], edges[1:]):
        half, mid = 0.5 * (b - a), 0.5 * (a + b)
        z = mid + half * _GL_X
        sf_zw = sp_stats.norm.sf(z + w)
        sf_z = sp_stats.norm.sf(z)
        phi_z = sp_stats.norm.pdf(z)
        diff = np.maximum(0.0, sf_z - sf_zw)
        poly = sum((sf_z ** (k - 2 - m)) * (diff ** m) for m in range(k - 1))
        total += half * float(np.dot(_GL_W, phi_z * sf_zw * poly))
    return max(0.0, min(1.0, k * total))


def _studentized_range_saddle_sf(q: float, k: int, df: float) -> float:
    if q <= 0.0:
        return 1.0
    if k == 2:
        return t_sf_two_sided(q / math.sqrt(2.0), df)
    if df > 2000.0:
        return _studentized_range_normal_sf(q, k)
    half_df = 0.5 * df
    log_norm = math.log(2.0) + half_df * math.log(half_df) - math.lgamma(half_df)
    s_mode = math.sqrt(max(1e-6, max(0.25, df - 1.0) / (df + 0.5 * q * q)))
    sd_s = 1.0 / math.sqrt(max(1.0, 2.0 * df + q * q))
    s_lo = 1e-6 if (df < 8.0 and q < 10.0) else max(1e-7, s_mode - 10.5 * sd_s)
    s_hi = max(s_mode + 11.5 * sd_s, 4.0) if (df < 8.0 and q < 10.0) else (s_mode + 11.5 * sd_s)
    edges = sorted({s_lo, max(s_lo + 1e-7, s_mode - 2.5 * sd_s), s_mode, min(s_hi - 1e-7, s_mode + 2.5 * sd_s), s_hi})
    acc = 0.0
    for a, b in zip(edges[:-1], edges[1:]):
        if b <= a:
            continue
        half, mid, sub = 0.5 * (b - a), 0.5 * (a + b), 0.0
        for node, wt in zip(_GL_X.tolist(), _GL_W.tolist()):
            s = mid + half * node
            if s > 0.0:
                r_sf = _studentized_range_normal_sf(q * s, k)
                if r_sf > 0.0:
                    lv = log_norm + (df - 1.0) * math.log(s) - half_df * s * s + math.log(r_sf)
                    if lv > -740.0:
                        sub += wt * math.exp(lv)
        acc += half * sub
    return max(0.0, min(1.0, acc))


def studentized_range_sf(q: float, k: int, df: float) -> float:
    if q <= 0.0:
        return 1.0
    if k < 2 or df <= 0.0 or not math.isfinite(q):
        return float("nan")
    bonf_ub = min(1.0, 0.5 * k * (k - 1) * t_sf_two_sided(q / math.sqrt(2.0), df))
    if k == 2:
        return bonf_ub
    try:
        val = float(sp_stats.studentized_range.sf(q, k, df))
        if math.isfinite(val) and 1e-11 < val <= bonf_ub:
            return max(0.0, min(1.0, val))
    except Exception:
        pass
    return max(0.0, min(bonf_ub, _studentized_range_saddle_sf(q, k, df)))


def studentized_range_ppf(p: float, k: int, df: float) -> float:
    val = float(sp_stats.studentized_range.ppf(p, k, df))
    if math.isfinite(val):
        return val
    target_sf = 1.0 - p
    lo, hi = 0.0, 6.0
    while studentized_range_sf(hi, k, df) > target_sf and hi < 100.0:
        hi *= 1.8
    return float(sp_opt.brentq(lambda x: studentized_range_sf(x, k, df) - target_sf, lo, hi, xtol=1e-7))


def fisher_exact_2x2(table: Sequence[Sequence[int]]) -> Tuple[float, float]:
    res = sp_stats.fisher_exact([[int(table[0][0]), int(table[0][1])], [int(table[1][0]), int(table[1][1])]], alternative="two-sided")
    return float(res[0]), float(res[1])


def mat_invert(M: List[List[float]]) -> Optional[List[List[float]]]:
    if not M:
        return []
    arr = np.asarray(M, dtype=float)
    if not np.all(np.isfinite(arr)) or float(np.max(np.abs(arr))) == 0.0:
        return None
    try:
        return None if np.linalg.cond(arr) > 1e13 else np.linalg.inv(arr).tolist()
    except Exception:
        return None


def bootstrap_ci(statistic_fn: Callable[..., float], samples: Sequence[Sequence[float]], n_boot: int = 2000, alpha: float = 0.05, seed: int = 42, paired: bool = False) -> Tuple[float, float, int]:
    rng, bvals = random.Random(seed), []
    if paired:
        n = len(samples[0])
        if n < 2:
            return float("nan"), float("nan"), 0
        for _ in range(n_boot):
            idx = [rng.randrange(n) for _ in range(n)]
            v = statistic_fn(*[[s[i] for i in idx] for s in samples])
            if is_finite(v):
                bvals.append(float(v))
    else:
        if any(len(s) < 2 for s in samples):
            return float("nan"), float("nan"), 0
        for _ in range(n_boot):
            v = statistic_fn(*[rng.choices(s, k=len(s)) for s in samples])
            if is_finite(v):
                bvals.append(float(v))
    if len(bvals) < 20:
        return float("nan"), float("nan"), len(bvals)
    bvals.sort()
    return quantile(bvals, alpha / 2.0), quantile(bvals, 1.0 - alpha / 2.0), len(bvals)


def wilson_ci(successes: int, total: int, alpha: float = 0.05) -> Tuple[float, float]:
    if total <= 0:
        return float("nan"), float("nan")
    z, p = norm_ppf(1.0 - alpha / 2.0), successes / total
    den = 1.0 + (z * z) / total
    c, h = (p + (z * z) / (2.0 * total)) / den, (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / den
    return max(0.0, c - h), min(1.0, c + h)


def newcombe_wilson_rd_ci(x1: int, n1: int, x2: int, n2: int, alpha: float = 0.05) -> Tuple[float, float, float]:
    if n1 <= 0 or n2 <= 0:
        return float("nan"), float("nan"), float("nan")
    p1, p2, (l1, u1), (l2, u2) = x1 / n1, x2 / n2, wilson_ci(x1, n1, alpha=alpha), wilson_ci(x2, n2, alpha=alpha)
    rd = p1 - p2
    return rd, max(-1.0, rd - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)), min(1.0, rd + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2))


def noncentral_t_ci_for_smd(t_obs: float, df: float, scale: float, j_factor: float = 1.0, alpha: float = 0.05) -> Tuple[Optional[float], Optional[float], str]:
    if not (is_finite(t_obs) and is_finite(df) and df > 1.0 and is_finite(scale) and scale > 0.0):
        return None, None, "unavailable"
    if abs(t_obs) <= 250.0:
        if t_obs < 0.0:
            lo_p, hi_p, meth = noncentral_t_ci_for_smd(-t_obs, df, scale, j_factor=j_factor, alpha=alpha)
            return (-hi_p, -lo_p, meth) if (lo_p is not None and hi_p is not None) else (None, None, meth)

        def _inv(target: float) -> float:
            fn = lambda nc: float(sp_stats.nct.cdf(t_obs, df, nc)) - target
            lo_nc, hi_nc = t_obs - 8.0 - 0.5 * abs(t_obs), t_obs + 8.0 + 0.5 * abs(t_obs)
            for _ in range(12):
                if fn(lo_nc) < 0.0:
                    lo_nc -= max(6.0, abs(lo_nc) * 0.5)
                elif fn(hi_nc) > 0.0:
                    hi_nc += max(6.0, abs(hi_nc) * 0.5)
                else:
                    break
            return float(sp_opt.brentq(fn, lo_nc, hi_nc, xtol=1e-7))

        try:
            return _inv(1.0 - alpha / 2.0) * scale * j_factor, _inv(alpha / 2.0) * scale * j_factor, "noncentral_t_exact"
        except Exception:
            pass
    d_est = t_obs * scale * j_factor
    se = math.sqrt((scale * j_factor) ** 2 + (d_est * d_est) / (2.0 * max(df, 2.0)))
    hw = norm_ppf(1.0 - alpha / 2.0) * se
    return d_est - hw, d_est + hw, "analytical_approx"


def hodges_lehmann_two_sample_ci(x: Sequence[float], y: Sequence[float], alpha: float = 0.05) -> Tuple[float, Optional[float], Optional[float], str]:
    n1, n2 = len(x), len(y)
    if n1 == 0 or n2 == 0:
        return float("nan"), None, None, "unavailable"
    if n1 * n2 <= 200000:
        diffs = np.sort(np.subtract.outer(np.asarray(x, dtype=float), np.asarray(y, dtype=float)).ravel())
        est, m, z = float(np.median(diffs)), int(diffs.size), norm_ppf(1.0 - alpha / 2.0)
        k = int(math.floor(0.5 * n1 * n2 - z * math.sqrt(n1 * n2 * (n1 + n2 + 1.0) / 12.0) - 0.5))
        return (est, float(diffs[0]), float(diffs[-1]), "order_stat_clamped") if k < 0 else (est, float(diffs[min(m - 1, max(0, k))]), float(diffs[min(m - 1, max(0, m - 1 - k))]), "mann_whitney_order_stat")
    return median(x) - median(y), None, None, "large_n_median_diff"


def hodges_lehmann_paired_ci(diffs: Sequence[float], alpha: float = 0.05) -> Tuple[float, Optional[float], Optional[float], str]:
    n = len(diffs)
    if n == 0:
        return float("nan"), None, None, "unavailable"
    if n <= 600:
        arr = np.asarray(diffs, dtype=float)
        iu = np.triu_indices(n)
        walsh = np.sort(0.5 * (arr[iu[0]] + arr[iu[1]]))
        est, m, z = float(np.median(walsh)), int(walsh.size), norm_ppf(1.0 - alpha / 2.0)
        k = int(math.floor(n * (n + 1.0) / 4.0 - z * math.sqrt(n * (n + 1.0) * (2.0 * n + 1.0) / 24.0) - 0.5))
        return (est, float(walsh[0]), float(walsh[-1]), "walsh_order_stat_clamped") if k < 0 else (est, float(walsh[min(m - 1, max(0, k))]), float(walsh[min(m - 1, max(0, m - 1 - k))]), "wilcoxon_walsh_order_stat")
    return median(diffs), None, None, "large_n_median_diff"


def adjust_pvalues(pvals: Sequence[float], method: str = "holm") -> List[float]:
    m = len(pvals)
    valid_idx = [i for i, p in enumerate(pvals) if is_finite(p)]
    k = len(valid_idx)
    out = [float("nan")] * m
    if k == 0:
        return out
    if method == "bonferroni":
        for i in valid_idx:
            out[i] = min(1.0, max(0.0, float(pvals[i]) * k))
        return out
    order = sorted(valid_idx, key=lambda i: float(pvals[i]))
    if method == "holm":
        rmax = 0.0
        for rank, i in enumerate(order):
            rmax = max(rmax, min(1.0, float(pvals[i]) * (k - rank)))
            out[i] = rmax
        return out
    if method in ("bh", "fdr", "fdr_bh"):
        rmin = 1.0
        for rev_rank, i in enumerate(reversed(order)):
            rmin = min(rmin, min(1.0, float(pvals[i]) * k / (k - rev_rank)))
            out[i] = rmin
        return out
    raise ValueError(f"Unsupported p-value adjustment method: {method}")
