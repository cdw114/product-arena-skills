"""Dual-backend mathematical and statistical distribution primitives.

Prefers ``numpy`` / ``scipy`` / ``statsmodels`` when installed in the runtime
container, and falls back seamlessly to high-precision pure Python stdlib
implementations when third-party scientific packages are absent.
"""

from __future__ import annotations

import math
import random
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import numpy as np  # type: ignore
except Exception:
    np = None  # type: ignore

try:
    from scipy import stats as sp_stats  # type: ignore
except Exception:
    sp_stats = None  # type: ignore


def backend_info() -> Dict[str, object]:
    """Return runtime math backend versions."""
    info: Dict[str, object] = {
        "numpy": getattr(np, "__version__", None) if np is not None else None,
        "scipy": None,
        "pandas": None,
        "statsmodels": None,
        "matplotlib": None,
        "mode": "scipy" if (np is not None and sp_stats is not None) else "stdlib_fallback",
    }
    import importlib.metadata as _imeta

    for pkg in ("scipy", "pandas", "statsmodels", "matplotlib"):
        try:
            info[pkg] = _imeta.version(pkg)
        except Exception:
            try:
                if pkg == "matplotlib":
                    import os
                    import tempfile
                    from pathlib import Path

                    if not os.environ.get("MPLCONFIGDIR"):
                        d = Path(tempfile.gettempdir()) / "sci_stats_mplconfig"
                        d.mkdir(parents=True, exist_ok=True)
                        os.environ["MPLCONFIGDIR"] = str(d)
                mod = __import__(pkg)
                info[pkg] = getattr(mod, "__version__", "installed")
            except Exception:
                pass
    return info


# ---------------------------------------------------------------------------
# Basic numerical helpers
# ---------------------------------------------------------------------------


def is_finite(x: object) -> bool:
    try:
        return math.isfinite(float(x))  # type: ignore[arg-type]
    except Exception:
        return False


def mean(vals: Sequence[float]) -> float:
    n = len(vals)
    if n == 0:
        return float("nan")
    return math.fsum(vals) / n


def variance(vals: Sequence[float], ddof: int = 1) -> float:
    n = len(vals)
    if n <= ddof:
        return float("nan")
    m = mean(vals)
    ss = math.fsum((x - m) ** 2 for x in vals)
    return ss / (n - ddof)


def stdev(vals: Sequence[float], ddof: int = 1) -> float:
    v = variance(vals, ddof=ddof)
    if math.isnan(v):
        return float("nan")
    return math.sqrt(max(0.0, v))


def quantile(sorted_vals: Sequence[float], q: float) -> float:
    """Linear interpolation quantile (R type 7 / NumPy default)."""
    n = len(sorted_vals)
    if n == 0:
        return float("nan")
    if q <= 0.0:
        return float(sorted_vals[0])
    if q >= 1.0:
        return float(sorted_vals[-1])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def median(vals: Sequence[float]) -> float:
    if not vals:
        return float("nan")
    return quantile(sorted(vals), 0.5)


def mad_raw(vals: Sequence[float]) -> float:
    if not vals:
        return float("nan")
    med = median(vals)
    return median([abs(x - med) for x in vals])


def rankdata(vals: Sequence[float]) -> Tuple[List[float], List[int]]:
    """Average ranks (1-based) and list of tie group sizes > 1."""
    n = len(vals)
    if n == 0:
        return [], []
    indexed = sorted(enumerate(vals), key=lambda kv: kv[1])
    ranks = [0.0] * n
    tie_sizes: List[int] = []
    i = 0
    while i < n:
        j = i
        val = indexed[i][1]
        while j + 1 < n and indexed[j + 1][1] == val:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        count = j - i + 1
        if count > 1:
            tie_sizes.append(count)
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks, tie_sizes


def skewness_g1(vals: Sequence[float]) -> float:
    """Adjusted Fisher-Pearson sample skewness (G1, matches scipy skew(bias=False))."""
    n = len(vals)
    if n < 3:
        return float("nan")
    m = mean(vals)
    m2 = math.fsum((x - m) ** 2 for x in vals) / n
    if m2 <= 0.0:
        return 0.0
    m3 = math.fsum((x - m) ** 3 for x in vals) / n
    g1 = m3 / (m2 ** 1.5)
    return math.sqrt(n * (n - 1.0)) / (n - 2.0) * g1


def excess_kurtosis_g2(vals: Sequence[float]) -> float:
    """Unbiased excess kurtosis (G2, matches scipy kurtosis(fisher=True, bias=False))."""
    n = len(vals)
    if n < 4:
        return float("nan")
    m = mean(vals)
    m2 = math.fsum((x - m) ** 2 for x in vals) / n
    if m2 <= 0.0:
        return float("nan")
    m4 = math.fsum((x - m) ** 4 for x in vals) / n
    g2 = m4 / (m2 ** 2) - 3.0
    return ((n - 1.0) / ((n - 2.0) * (n - 3.0))) * ((n + 1.0) * g2 + 6.0)


# ---------------------------------------------------------------------------
# Special functions & exact CDF / PPF implementations
# ---------------------------------------------------------------------------


def norm_cdf(x: float) -> float:
    if sp_stats is not None:
        return float(sp_stats.norm.cdf(x))
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_sf(x: float) -> float:
    if sp_stats is not None:
        return float(sp_stats.norm.sf(x))
    return 0.5 * math.erfc(x / math.sqrt(2.0))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def norm_ppf(p: float) -> float:
    """Acklam's rational approximation for inverse standard normal CDF (<1.15e-9 error)."""
    if sp_stats is not None:
        return float(sp_stats.norm.ppf(p))
    if p <= 0.0:
        return float("-inf")
    if p >= 1.0:
        return float("inf")
    if p == 0.5:
        return 0.0
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        x = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    elif p <= phigh:
        q = p - 0.5
        r = q * q
        x = (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
            * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    else:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        x = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    # One Halley refinement step for near machine precision
    err = 0.5 * math.erfc(-x / math.sqrt(2.0)) - p
    u = err * math.sqrt(2.0 * math.pi) * math.exp(0.5 * x * x)
    x = x - u / (1.0 + 0.5 * x * u)
    return x


def _betacf(a: float, b: float, x: float) -> float:
    """Modified Lentz continued fraction for regularized incomplete beta."""
    maxit = 200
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
    for m in range(1, maxit + 1):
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


def betainc_reg(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_bt = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    bt = math.exp(ln_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def gammainc_upper(a: float, x: float) -> float:
    """Regularized upper incomplete gamma Q(a, x)."""
    if x <= 0.0:
        return 1.0
    if a <= 0.0:
        return 0.0
    eps = 1.0e-12
    fpmin = 1.0e-300
    gln = math.lgamma(a)
    if x < a + 1.0:
        # Series for lower gamma P(a, x), return 1 - P
        ap = a
        summ = 1.0 / a
        delta = summ
        for _ in range(300):
            ap += 1.0
            delta *= x / ap
            summ += delta
            if abs(delta) < abs(summ) * eps:
                break
        p = summ * math.exp(-x + a * math.log(x) - gln)
        return max(0.0, min(1.0, 1.0 - p))
    # Lentz continued fraction for Q(a, x)
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b if abs(b) > fpmin else 1.0 / fpmin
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


def t_cdf(t_val: float, df: float) -> float:
    if df <= 0.0:
        return float("nan")
    if sp_stats is not None:
        return float(sp_stats.t.cdf(t_val, df))
    x = df / (df + t_val * t_val)
    ib = betainc_reg(0.5 * df, 0.5, x)
    if t_val >= 0.0:
        return 1.0 - 0.5 * ib
    return 0.5 * ib


def t_sf_two_sided(t_val: float, df: float) -> float:
    if df <= 0.0 or not math.isfinite(t_val):
        return float("nan")
    if sp_stats is not None:
        return float(2.0 * sp_stats.t.sf(abs(t_val), df))
    x = df / (df + t_val * t_val)
    return max(0.0, min(1.0, betainc_reg(0.5 * df, 0.5, x)))


def t_ppf(p: float, df: float) -> float:
    if df <= 0.0:
        return float("nan")
    if sp_stats is not None:
        return float(sp_stats.t.ppf(p, df))
    if p <= 0.0:
        return float("-inf")
    if p >= 1.0:
        return float("inf")
    if abs(p - 0.5) < 1e-15:
        return 0.0
    sign = 1.0 if p > 0.5 else -1.0
    target = p if p > 0.5 else 1.0 - p
    # Bracket and bisect
    lo = 0.0
    hi = max(1.0, abs(norm_ppf(target)))
    while t_cdf(hi, df) < target:
        hi *= 2.0
        if hi > 1e12:
            break
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if t_cdf(mid, df) < target:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-11 * max(1.0, mid):
            break
    return sign * 0.5 * (lo + hi)


def f_sf(f_val: float, df1: float, df2: float) -> float:
    if df1 <= 0.0 or df2 <= 0.0 or not math.isfinite(f_val):
        return float("nan")
    if f_val <= 0.0:
        return 1.0
    if sp_stats is not None:
        return float(sp_stats.f.sf(f_val, df1, df2))
    x = df2 / (df2 + df1 * f_val)
    return max(0.0, min(1.0, betainc_reg(0.5 * df2, 0.5 * df1, x)))


def chi2_sf(x: float, df: float) -> float:
    if df <= 0.0 or not math.isfinite(x):
        return float("nan")
    if x <= 0.0:
        return 1.0
    if sp_stats is not None:
        return float(sp_stats.chi2.sf(x, df))
    return gammainc_upper(0.5 * df, 0.5 * x)


# ---------------------------------------------------------------------------
# Shapiro-Wilk normality test (Royston 1992/1995 AS R94 pure-Python fallback)
# ---------------------------------------------------------------------------


def _poly(cc: Sequence[float], x: float) -> float:
    res = cc[-1]
    for c in reversed(cc[:-1]):
        res = res * x + c
    return res


def shapiro_wilk(vals: Sequence[float]) -> Tuple[float, float]:
    """Return (W, p_value). Uses scipy.stats.shapiro if available, else Royston AS R94."""
    x = sorted(float(v) for v in vals if is_finite(v))
    n = len(x)
    if n < 3:
        return float("nan"), float("nan")
    rng = x[-1] - x[0]
    if rng <= 0.0:
        return 1.0, 1.0
    if sp_stats is not None:
        res = sp_stats.shapiro(x)
        return float(res.statistic), float(res.pvalue)

    # Pure-Python Royston AS R94 implementation (valid 3 <= n <= 5000)
    m = [norm_ppf((i + 1 - 0.375) / (n + 0.25)) for i in range(n)]
    m_ss = math.fsum(mi * mi for mi in m)
    u = 1.0 / math.sqrt(n)
    c1 = (0.0, 0.221157, -0.147981, -2.07119, 4.434685, -2.706056)
    c2 = (0.0, 0.042981, -0.293762, -1.752461, 5.682633, -3.582633)
    c3 = (0.5440, -0.39978, 0.025054, -0.0006714)
    c4 = (1.3822, -0.77857, 0.062767, -0.0020322)
    c5 = (-1.5861, -0.31082, -0.083751, 0.0038915)
    c6 = (-0.4803, -0.082676, 0.0030302)
    a = [0.0] * n
    if n == 3:
        a[0] = -0.70710678
        a[2] = 0.70710678
    else:
        a_n = m[-1] / math.sqrt(m_ss) + _poly(c1, u)
        a[-1] = a_n
        a[0] = -a_n
        if n <= 5:
            phi = (m_ss - 2.0 * m[-1] ** 2) / (1.0 - 2.0 * a[-1] ** 2)
            for i in range(1, n - 1):
                a[i] = m[i] / math.sqrt(phi)
        else:
            a_nm1 = m[-2] / math.sqrt(m_ss) + _poly(c2, u)
            a[-2] = a_nm1
            a[1] = -a_nm1
            phi = (m_ss - 2.0 * m[-1] ** 2 - 2.0 * m[-2] ** 2) / (
                1.0 - 2.0 * a[-1] ** 2 - 2.0 * a[-2] ** 2
            )
            for i in range(2, n - 2):
                a[i] = m[i] / math.sqrt(phi)

    xm = mean(x)
    s2 = math.fsum((xi - xm) ** 2 for xi in x)
    if s2 <= 0.0:
        return 1.0, 1.0
    num = math.fsum(ai * xi for ai, xi in zip(a, x))
    w = min(1.0, max(0.0, (num * num) / s2))

    if n == 3:
        # Exact n=3 distribution
        pi6 = 1.909859317102744  # 6 / pi
        stqr = 1.047197551196598  # pi / 3
        p = pi6 * (math.asin(min(1.0, math.sqrt(w))) - stqr)
        return w, max(0.0, min(1.0, p))

    y = math.log(max(1e-16, 1.0 - w))
    if n <= 11:
        gamma = 0.459 * n - 2.273
        if y >= gamma:
            return w, 1e-16
        y_trans = -math.log(gamma - y)
        mu = _poly(c3, n)
        sigma = math.exp(_poly(c4, n))
        z = (y_trans - mu) / sigma
    else:
        ln_n = math.log(n)
        mu = _poly(c5, ln_n)
        sigma = math.exp(_poly(c6, ln_n))
        z = (y - mu) / sigma
    p = norm_sf(z)
    return w, max(0.0, min(1.0, p))


# ---------------------------------------------------------------------------
# Studentized Range Q survival function (Tukey HSD / Games-Howell)
# ---------------------------------------------------------------------------


def _gl_nodes_weights_24() -> List[Tuple[float, float]]:
    """24-point Gauss-Legendre nodes and weights on [-1, 1] (symmetric)."""
    pos = [
        (0.064056892862605626085, 0.127938195346752156974),
        (0.191118867473616309159, 0.125837456346828296121),
        (0.315042679696163374387, 0.121670472927803391204),
        (0.433793507626045138487, 0.115505668053725601353),
        (0.545421471388839535658, 0.107444270115965634783),
        (0.648093651936975569252, 0.097618652104113888270),
        (0.740124191578554364244, 0.086190161531953275917),
        (0.820001985973902921954, 0.073346481411080305734),
        (0.886415527004401034213, 0.059298584915436780746),
        (0.938274552002732758524, 0.044277438817419806169),
        (0.974728555971309498198, 0.028531388628933663181),
        (0.995187219997021360180, 0.012341229799987199547),
    ]
    out: List[Tuple[float, float]] = []
    for x, w in pos:
        out.append((-x, w))
        out.append((x, w))
    return out


_GL24 = _gl_nodes_weights_24()


def _studentized_range_normal_cdf(q: float, k: int) -> float:
    """CDF of standardized range W = max(Z_i) - min(Z_i) for k i.i.d. N(0,1)."""
    if q <= 0.0:
        return 0.0
    # P(range <= q) = k * \int_{-\infty}^{\infty} phi(z) * (Phi(z+q) - Phi(z))^{k-1} dz
    # Integrate over [-8, 8] split into 4 intervals using 24-pt Gauss-Legendre
    edges = (-8.0, -3.5, 0.0, 3.5, 8.0)
    total = 0.0
    for a, b in zip(edges[:-1], edges[1:]):
        half = 0.5 * (b - a)
        mid = 0.5 * (a + b)
        sub = 0.0
        for node, wt in _GL24:
            z = mid + half * node
            diff = max(0.0, norm_cdf(z + q) - norm_cdf(z))
            sub += wt * norm_pdf(z) * (diff ** (k - 1))
        total += half * sub
    return max(0.0, min(1.0, k * total))


def _studentized_range_normal_sf(w: float, k: int) -> float:
    """Cancellation-free upper tail P(max Z_i - min Z_i >= w) for k i.i.d. N(0,1).

    Uses the disjoint-minimum identity:
    P(R_k > w) = k * \\int phi(z) * Phi(-z - w) * \\sum_{m=0}^{k-2} Phi(-z)^{k-2-m} [Phi(z+w) - Phi(z)]^m dz,
    whose integrand is strictly non-negative and localized around z = -w/2, avoiding 1 - CDF cancellation
    all the way down to IEEE-754 ~1e-308.
    """
    if w <= 0.0:
        return 1.0
    if k == 2:
        return math.erfc(w / 2.0)
    z0 = -0.5 * w
    edges = (z0 - 10.0, z0 - 3.5, z0, z0 + 3.5, z0 + 10.0)
    inv_sqrt2 = 1.0 / math.sqrt(2.0)
    inv_sqrt2pi = 1.0 / math.sqrt(2.0 * math.pi)
    total = 0.0
    for a, b in zip(edges[:-1], edges[1:]):
        half = 0.5 * (b - a)
        mid = 0.5 * (a + b)
        sub = 0.0
        for node, wt in _GL24:
            z = mid + half * node
            sf_zw = 0.5 * math.erfc((z + w) * inv_sqrt2)
            if sf_zw <= 0.0:
                continue
            phi_z = inv_sqrt2pi * math.exp(-0.5 * z * z)
            if phi_z <= 0.0:
                continue
            sf_z = 0.5 * math.erfc(z * inv_sqrt2)
            diff_cdf = max(0.0, sf_z - sf_zw)
            poly = 0.0
            for m in range(k - 1):
                poly += (sf_z ** (k - 2 - m)) * (diff_cdf ** m)
            sub += wt * phi_z * sf_zw * poly
        total += half * sub
    return max(0.0, min(1.0, k * total))


def _studentized_range_saddle_sf(q: float, k: int, df: float) -> float:
    """Cancellation-free saddle-point quadrature for P(Q_{k, df} >= q) down to ~1e-305."""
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
    s_lo = max(1e-7, s_mode - 10.5 * sd_s)
    s_hi = s_mode + 11.5 * sd_s
    if df < 8.0 and q < 10.0:
        s_lo = 1e-6
        s_hi = max(s_hi, 4.0)
    m1 = max(s_lo + 1e-7, s_mode - 2.5 * sd_s)
    m2 = min(s_hi - 1e-7, s_mode + 2.5 * sd_s)
    edges = sorted({s_lo, m1, s_mode, m2, s_hi})
    acc = 0.0
    for a, b in zip(edges[:-1], edges[1:]):
        if b <= a:
            continue
        half = 0.5 * (b - a)
        mid = 0.5 * (a + b)
        sub = 0.0
        for node, wt in _GL24:
            s = mid + half * node
            if s <= 0.0:
                continue
            r_sf = _studentized_range_normal_sf(q * s, k)
            if r_sf <= 0.0:
                continue
            log_val = log_norm + (df - 1.0) * math.log(s) - half_df * s * s + math.log(r_sf)
            if log_val > -740.0:
                sub += wt * math.exp(log_val)
        acc += half * sub
    return max(0.0, min(1.0, acc))


def studentized_range_sf(q: float, k: int, df: float) -> float:
    """Upper-tail p-value P(Q_{k, df} >= q) for Tukey HSD & Games-Howell.

    Switches automatically to cancellation-free saddle-point survival integration whenever
    SciPy is unavailable or SciPy's quadrature suffers float64 1-CDF cancellation / noise
    in deep tails (p <= 1e-11 or exceeding the strict Bonferroni-t union upper bound).
    """
    if q <= 0.0:
        return 1.0
    if k < 2 or df <= 0.0 or not math.isfinite(q):
        return float("nan")
    bonf_ub = min(1.0, 0.5 * k * (k - 1) * t_sf_two_sided(q / math.sqrt(2.0), df))
    if k == 2:
        return bonf_ub
    if sp_stats is not None and hasattr(sp_stats, "studentized_range"):
        try:
            val = float(sp_stats.studentized_range.sf(q, k, df))
            if math.isfinite(val) and val > 1e-11 and val <= bonf_ub:
                return max(0.0, min(1.0, val))
        except Exception:
            pass
    exact_tail = _studentized_range_saddle_sf(q, k, df)
    return max(0.0, min(bonf_ub, exact_tail))


def studentized_range_ppf(p: float, k: int, df: float) -> float:
    """Critical value q such that P(Q_{k, df} <= q) = p."""
    if sp_stats is not None and hasattr(sp_stats, "studentized_range"):
        try:
            val = float(sp_stats.studentized_range.ppf(p, k, df))
            if math.isfinite(val):
                return val
        except Exception:
            pass
    target_sf = 1.0 - p
    lo, hi = 0.0, 6.0
    while studentized_range_sf(hi, k, df) > target_sf and hi < 100.0:
        hi *= 1.8
    for _ in range(45):
        mid = 0.5 * (lo + hi)
        if studentized_range_sf(mid, k, df) > target_sf:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-6:
            break
    return 0.5 * (lo + hi)


# ---------------------------------------------------------------------------
# Exact 2x2 Fisher's exact test (two-sided)
# ---------------------------------------------------------------------------


def _hypergeom_pmf(a: int, r1: int, c1: int, n: int) -> float:
    b = r1 - a
    c = c1 - a
    d = n - r1 - c1 + a
    if min(a, b, c, d) < 0:
        return 0.0
    log_p = (
        math.lgamma(r1 + 1)
        + math.lgamma(n - r1 + 1)
        + math.lgamma(c1 + 1)
        + math.lgamma(n - c1 + 1)
        - math.lgamma(n + 1)
        - math.lgamma(a + 1)
        - math.lgamma(b + 1)
        - math.lgamma(c + 1)
        - math.lgamma(d + 1)
    )
    return math.exp(log_p)


def fisher_exact_2x2(table: Sequence[Sequence[int]]) -> Tuple[float, float]:
    """Return (odds_ratio, two_sided_p) for a 2x2 table [[a, b], [c, d]]."""
    a, b = int(table[0][0]), int(table[0][1])
    c, d = int(table[1][0]), int(table[1][1])
    if sp_stats is not None:
        res = sp_stats.fisher_exact([[a, b], [c, d]], alternative="two-sided")
        return float(res[0]), float(res[1])
    r1 = a + b
    c1 = a + c
    n = a + b + c + d
    if b * c == 0:
        odds_ratio = float("inf") if a * d > 0 else float("nan")
    else:
        odds_ratio = (a * d) / (b * c)
    if n == 0:
        return odds_ratio, float("nan")
    p_obs = _hypergeom_pmf(a, r1, c1, n)
    a_min = max(0, r1 + c1 - n)
    a_max = min(r1, c1)
    p_sum = 0.0
    for x in range(a_min, a_max + 1):
        px = _hypergeom_pmf(x, r1, c1, n)
        if px <= p_obs * (1.0 + 1e-12):
            p_sum += px
    return odds_ratio, max(0.0, min(1.0, p_sum))


# ---------------------------------------------------------------------------
# Linear algebra helpers for Multiple OLS, HC3 robust SE, VIF
# ---------------------------------------------------------------------------


def mat_mul(A: List[List[float]], B: List[List[float]]) -> List[List[float]]:
    m, k, n = len(A), len(B), len(B[0])
    out = [[0.0] * n for _ in range(m)]
    for i in range(m):
        row_a = A[i]
        row_out = out[i]
        for t in range(k):
            v = row_a[t]
            if v == 0.0:
                continue
            row_b = B[t]
            for j in range(n):
                row_out[j] += v * row_b[j]
    return out


def mat_transpose(A: List[List[float]]) -> List[List[float]]:
    if not A:
        return []
    return [[A[i][j] for i in range(len(A))] for j in range(len(A[0]))]


def mat_invert(M: List[List[float]]) -> Optional[List[List[float]]]:
    """Invert square matrix via Gauss-Jordan with partial pivoting."""
    n = len(M)
    aug = [M[i][:] + [1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot_row][col]) < 1e-12:
            return None
        if pivot_row != col:
            aug[col], aug[pivot_row] = aug[pivot_row], aug[col]
        piv = aug[col][col]
        aug[col] = [v / piv for v in aug[col]]
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                aug[r] = [aug[r][j] - factor * aug[col][j] for j in range(2 * n)]
    return [row[n:] for row in aug]


# ---------------------------------------------------------------------------
# Deterministic bootstrap CI helper
# ---------------------------------------------------------------------------


def bootstrap_ci(
    statistic_fn: Callable[..., float],
    samples: Sequence[Sequence[float]],
    n_boot: int = 2000,
    alpha: float = 0.05,
    seed: int = 42,
    paired: bool = False,
) -> Tuple[float, float, int]:
    """Deterministic percentile bootstrap CI. Returns (low, high, valid_replicates)."""
    rng = random.Random(seed)
    boot_vals: List[float] = []
    if paired:
        n = len(samples[0])
        if n < 2:
            return float("nan"), float("nan"), 0
        for _ in range(n_boot):
            idx = [rng.randrange(n) for _ in range(n)]
            resamp = [[s[i] for i in idx] for s in samples]
            v = statistic_fn(*resamp)
            if is_finite(v):
                boot_vals.append(float(v))
    else:
        if any(len(s) < 2 for s in samples):
            return float("nan"), float("nan"), 0
        for _ in range(n_boot):
            resamp = [rng.choices(s, k=len(s)) for s in samples]
            v = statistic_fn(*resamp)
            if is_finite(v):
                boot_vals.append(float(v))
    if len(boot_vals) < 20:
        return float("nan"), float("nan"), len(boot_vals)
    boot_vals.sort()
    return (
        quantile(boot_vals, alpha / 2.0),
        quantile(boot_vals, 1.0 - alpha / 2.0),
        len(boot_vals),
    )


def wilson_ci(successes: int, total: int, alpha: float = 0.05) -> Tuple[float, float]:
    """Wilson score confidence interval for a binomial proportion."""
    if total <= 0:
        return float("nan"), float("nan")
    z = norm_ppf(1.0 - alpha / 2.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def noncentral_t_ci_for_smd(
    t_obs: float,
    df: float,
    scale: float,
    j_factor: float = 1.0,
    alpha: float = 0.05,
) -> Tuple[Optional[float], Optional[float]]:
    """Invert the noncentral-t distribution for a standardized mean difference (Cohen's d or Hedges' g).

    ``scale`` maps noncentrality ``delta`` to ``d = delta * scale`` (e.g. ``sqrt(1/n1 + 1/n2)``
    for independent two-sample t or ``1/sqrt(n)`` for paired t), and ``j_factor`` applies
    Hedges' small-sample bias correction ``J(df)``.
    """
    if not (is_finite(t_obs) and is_finite(df) and df > 1.0 and is_finite(scale) and scale > 0.0):
        return None, None
    if abs(t_obs) > 250.0:
        return None, None
    if t_obs < 0.0:
        lo_p, hi_p = noncentral_t_ci_for_smd(-t_obs, df, scale, j_factor=j_factor, alpha=alpha)
        return (-hi_p, -lo_p) if (lo_p is not None and hi_p is not None) else (None, None)

    if sp_stats is not None:
        try:
            def _solve_ncp(target_cdf: float) -> Optional[float]:
                lo = t_obs - 12.0
                hi = t_obs + 12.0
                for _ in range(12):
                    if float(sp_stats.nct.cdf(t_obs, df, lo)) < target_cdf:
                        lo -= 20.0
                    else:
                        break
                for _ in range(12):
                    if float(sp_stats.nct.cdf(t_obs, df, hi)) > target_cdf:
                        hi += 20.0
                    else:
                        break
                f_lo = float(sp_stats.nct.cdf(t_obs, df, lo)) - target_cdf
                f_hi = float(sp_stats.nct.cdf(t_obs, df, hi)) - target_cdf
                if not (math.isfinite(f_lo) and math.isfinite(f_hi)) or f_lo * f_hi > 0.0:
                    return None
                for _ in range(64):
                    mid = 0.5 * (lo + hi)
                    f_mid = float(sp_stats.nct.cdf(t_obs, df, mid)) - target_cdf
                    if not math.isfinite(f_mid):
                        return None
                    if abs(f_mid) < 1e-10 or (hi - lo) < 1e-10:
                        return mid
                    if f_mid > 0.0:
                        lo = mid
                    else:
                        hi = mid
                return 0.5 * (lo + hi)

            d_lo = _solve_ncp(1.0 - alpha / 2.0)
            d_hi = _solve_ncp(alpha / 2.0)
            if d_lo is not None and d_hi is not None:
                return d_lo * scale * j_factor, d_hi * scale * j_factor
        except Exception:
            pass

    # Pure-stdlib fallback: Johnson-Welch normal approximation to noncentral-t
    z = norm_ppf(1.0 - alpha / 2.0)
    c_df = 1.0 - 1.0 / (4.0 * df)
    rad = math.sqrt(1.0 + (t_obs * t_obs) / (2.0 * df))
    ncp_lo = t_obs * c_df - z * rad
    ncp_hi = t_obs * c_df + z * rad
    return ncp_lo * scale * j_factor, ncp_hi * scale * j_factor


def hodges_lehmann_order_stat_ci(
    x1: Sequence[float],
    x2: Sequence[float],
    alpha: float = 0.05,
) -> Tuple[Optional[float], Optional[float]]:
    """Distribution-free Bauer (1972) order-statistic CI for two-sample Hodges-Lehmann shift.

    Uses the exact untied Mann-Whitney U permutation distribution when N = n1 + n2 <= 28
    and all combined observations are distinct; falls back to asymptotic normal rank
    approximation when ties exist or N > 28.
    """
    n1, n2 = len(x1), len(x2)
    m = n1 * n2
    if n1 < 2 or n2 < 2 or (n1 + n2) < 6 or m > 40000:
        return None, None
    total_n = n1 + n2
    if total_n <= 20 and math.comb(total_n, n1) < math.ceil(2.0 / max(1e-9, alpha)):
        return None, None
    diffs = sorted(float(a) - float(b) for a in x1 for b in x2)
    untied = len({float(v) for v in (*x1, *x2)}) == total_n
    rank_lo: Optional[int] = None
    if untied and total_n <= 28:
        u_lim = m // 2
        dp = [[0] * (u_lim + 1) for _ in range(n1 + 1)]
        dp[0][0] = 1
        for idx_m in range(total_n):
            k_hi = min(n1 - 1, idx_m)
            for k in range(k_hi, -1, -1):
                inc = idx_m - k
                if inc <= u_lim:
                    src = dp[k]
                    dst = dp[k + 1]
                    for u in range(u_lim - inc + 1):
                        val = src[u]
                        if val:
                            dst[u + inc] += val
        tot_comb = float(math.comb(total_n, n1))
        half_alpha = 0.5 * alpha + 1e-15
        cum = 0
        best_k = 0
        for k_cand in range(1, u_lim + 1):
            cum += dp[n1][k_cand - 1]
            if (cum / tot_comb) <= half_alpha:
                best_k = k_cand
            else:
                break
        if best_k < 1:
            return None, None
        rank_lo = best_k
    else:
        mu_u = 0.5 * m
        sd_u = math.sqrt(n1 * n2 * (total_n + 1.0) / 12.0)
        z = norm_ppf(1.0 - alpha / 2.0)
        rank_lo = int(round(mu_u - z * sd_u))
    if rank_lo is None or rank_lo < 1 or rank_lo > m:
        return None, None
    lo_idx = max(0, min(m - 1, rank_lo - 1))
    hi_idx = max(lo_idx, min(m - 1, m - rank_lo))
    return float(diffs[lo_idx]), float(diffs[hi_idx])


# ---------------------------------------------------------------------------
# Exact small-sample rank-test distributions (Wilcoxon & Mann-Whitney DP)
# ---------------------------------------------------------------------------


def wilcoxon_exact_two_sided_p(ranks: Sequence[float], w_min: float) -> float:
    """Exact two-sided Wilcoxon signed-rank p-value via integer DP on 2*ranks.

    Handles both untied and tied average ranks (which are exact half-integers,
    so 2*r_i are exact integers) and matches ``scipy.stats.wilcoxon(..., method='exact')``.
    Recommended for n <= 25.
    """
    n = len(ranks)
    if n == 0:
        return float("nan")
    doubled = [int(round(2.0 * r)) for r in ranks]
    total_sum = sum(doubled)
    target = int(round(2.0 * w_min))
    if 2 * target >= total_sum:
        return 1.0
    dp = [0] * (target + 1)
    dp[0] = 1
    for wi in doubled:
        if wi <= target:
            for s in range(target, wi - 1, -1):
                dp[s] += dp[s - wi]
    tail = sum(dp)
    return min(1.0, (2.0 * tail) / float(1 << n))


def mann_whitney_exact_two_sided_p(n1: int, n2: int, u_min: int) -> float:
    """Exact two-sided Mann-Whitney U p-value for untied samples via integer DP.

    Matches ``scipy.stats.mannwhitneyu(..., method='exact')`` to machine precision.
    """
    if n1 <= 0 or n2 <= 0:
        return float("nan")
    max_u = n1 * n2
    if 2 * u_min >= max_u:
        return 1.0
    u_lim = max(0, int(u_min))
    dp = [[0] * (u_lim + 1) for _ in range(n1 + 1)]
    dp[0][0] = 1
    for m in range(n1 + n2):
        k_hi = min(n1 - 1, m)
        for k in range(k_hi, -1, -1):
            inc = m - k
            if inc <= u_lim:
                src = dp[k]
                dst = dp[k + 1]
                for u in range(u_lim - inc + 1):
                    val = src[u]
                    if val:
                        dst[u + inc] += val
    tail = sum(dp[n1])
    total = math.comb(n1 + n2, n1)
    return min(1.0, (2.0 * tail) / float(total))


# ---------------------------------------------------------------------------
# Multiplicity adjustments
# ---------------------------------------------------------------------------


def adjust_pvalues(pvals: Sequence[float], method: str = "holm") -> List[float]:
    """Adjust p-values for multiple testing ('holm', 'bonferroni', or 'bh')."""
    m = len(pvals)
    if m == 0:
        return []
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
        running_max = 0.0
        for rank, i in enumerate(order):
            adj = min(1.0, float(pvals[i]) * (k - rank))
            running_max = max(running_max, adj)
            out[i] = running_max
        return out
    if method in ("bh", "fdr", "fdr_bh"):
        running_min = 1.0
        for rev_rank, i in enumerate(reversed(order)):
            rank_1 = k - rev_rank
            adj = min(1.0, float(pvals[i]) * k / rank_1)
            running_min = min(running_min, adj)
            out[i] = running_min
        return out
    raise ValueError(f"Unsupported p-value adjustment method: {method}")
