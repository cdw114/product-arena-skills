"""Chart selection decision engine and dual-backend scientific figure renderer.

Uses ``matplotlib`` (Agg headless backend) to render publication-quality PNG
(300 DPI) + SVG + PDF when available; falls back seamlessly to a pure-Python
vector SVG + raster PNG renderer (via stdlib ``zlib``/``struct``) when
``matplotlib`` is unavailable.
"""

from __future__ import annotations

import html
import math
import random
import struct
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .math_core import is_finite, mean, median, quantile, stdev, t_ppf
from .sqlite_audit import sha256_file

# Colorblind-safe Okabe-Ito palette
OKABE_ITO = [
    "#0072B2",  # blue
    "#E69F00",  # orange
    "#009E73",  # bluish green
    "#D55E00",  # vermillion
    "#CC79A7",  # reddish purple
    "#56B4E9",  # sky blue
    "#F0E442",  # yellow
    "#333333",  # dark gray
]


# ---------------------------------------------------------------------------
# Chart Selection Decision Matrix
# ---------------------------------------------------------------------------


def recommend_chart(
    design: str,
    n_total: int = 0,
    n_groups: int = 0,
    skewed: bool = False,
    has_outliers: bool = False,
) -> Dict[str, Any]:
    """Return justified chart recommendation and explicitly rejected alternatives."""
    if design in ("two_independent_groups", "k_independent_groups"):
        if n_total >= 300:
            chart = "boxplot_with_subsample_jitter_and_mean_ci"
            why = (
                f"For {n_groups} independent groups with large N={n_total}, boxplot + mean/95% CI overlay + "
                "semi-transparent jittered observations reveals median, IQR, skewness, and outliers without overplotting."
            )
        else:
            chart = "boxplot_plus_raw_jitter_and_mean_ci"
            why = (
                f"For {n_groups} independent groups (N={n_total}), displaying individual observations over a boxplot "
                "with mean +/- 95% CI exposes raw distribution shape, sample size imbalance, and outliers."
            )
        rejected = [
            "Dynamite bar chart (bar + SE error bar): hides skewness, multimodality, and outliers and visually distorts zero baseline.",
            "Pie chart: unsuitable for continuous measurement distributions.",
        ]
    elif design == "paired_two_conditions":
        chart = "paired_slopegraph_with_mean_ci"
        why = (
            "Paired observations share within-subject structure; a slopegraph connecting each subject's "
            "pre/post measurements preserves individual trajectories alongside group summaries."
        )
        rejected = [
            "Unpaired side-by-side bar chart: destroys subject-level pairing information and exaggerates apparent error bars.",
        ]
    elif design == "bivariate_correlation":
        chart = "scatter_with_ols_trend_and_95ci"
        why = (
            "Bivariate continuous relationship requires a scatter plot to check linearity, clusters, leverage points, "
            "and heteroscedasticity alongside the fitted trend."
        )
        rejected = [
            "Binned bar chart of dichotomized predictor: discards continuous information and introduces arbitrary threshold artifacts.",
        ]
    elif design == "ols_regression":
        chart = "observed_vs_predicted_and_residuals"
        why = (
            "Multiple/simple OLS requires inspecting Observed-vs-Predicted fit and Residuals-vs-Fitted "
            "to visually audit linearity, heteroscedasticity, and influential outliers."
        )
        rejected = [
            "Single R^2 summary bar: conceals non-linearity, variance fanning, and high-leverage points.",
        ]
    elif design == "categorical_contingency":
        chart = "grouped_proportion_bar_with_wilson_95ci"
        why = (
            "Categorical association is clearest as within-row proportions with 95% Wilson score CI error bars "
            "and exact count annotations (n/N)."
        )
        rejected = [
            "3D pie chart: distorts visual area perception and omits sampling uncertainty (Wilson CI).",
        ]
    else:
        chart = "distribution_summary_boxplot"
        why = "General distribution view showing quartiles, median, mean, and individual observations."
        rejected = ["Dynamite bar chart without distribution markers."]

    if skewed or has_outliers:
        why += " Raw point display is especially critical here due to detected skewness and/or flagged outliers."

    return {
        "design": design,
        "recommended_chart": chart,
        "rationale": why,
        "rejected_alternatives": rejected,
        "required_annotations": [
            "Physical measurement units on value axis (or explicit 'unspecified unit' label)",
            "Exact valid sample size (n) per group/series",
            "Primary test name, p-value, and effect size / 95% CI note in subtitle",
            "Colorblind-safe Okabe-Ito palette",
        ],
    }


# ---------------------------------------------------------------------------
# Minimal Pure-Python PNG Rasterizer (Zero-dependency fallback preview)
# ---------------------------------------------------------------------------

# Compact 5x7 uppercase/digits/punctuation bitmap font for crisp PNG labels
_FONT_5X7: Dict[str, List[str]] = {
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["01110", "10000", "11110", "10001", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "=": ["00000", "00000", "11111", "00000", "11111", "00000", "00000"],
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    ",": ["00000", "00000", "00000", "00000", "00100", "00100", "01000"],
    "(": ["00010", "00100", "01000", "01000", "01000", "00100", "00010"],
    ")": ["01000", "00100", "00010", "00010", "00010", "00100", "01000"],
    "[": ["01110", "01000", "01000", "01000", "01000", "01000", "01110"],
    "]": ["01110", "00010", "00010", "00010", "00010", "00010", "01110"],
    "/": ["00001", "00010", "00100", "00100", "01000", "10000", "00000"],
    "%": ["11001", "11010", "00100", "00100", "01011", "10011", "00000"],
    "<": ["00010", "00100", "01000", "10000", "01000", "00100", "00010"],
    ">": ["01000", "00100", "00010", "00001", "00010", "00100", "01000"],
    "_": ["00000", "00000", "00000", "00000", "00000", "00000", "11111"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
}


def _hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


class _SimpleCanvas:
    """Tiny pure-Python RGB raster canvas that writes valid PNG files."""

    def __init__(self, width: int, height: int, bg: Tuple[int, int, int] = (255, 255, 255)) -> None:
        self.w = width
        self.h = height
        self.buf = bytearray(bg * (width * height))

    def set_px(self, x: int, y: int, rgb: Tuple[int, int, int], alpha: float = 1.0) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            idx = (y * self.w + x) * 3
            if alpha >= 0.999:
                self.buf[idx] = rgb[0]
                self.buf[idx + 1] = rgb[1]
                self.buf[idx + 2] = rgb[2]
            else:
                inv = 1.0 - alpha
                self.buf[idx] = int(rgb[0] * alpha + self.buf[idx] * inv)
                self.buf[idx + 1] = int(rgb[1] * alpha + self.buf[idx + 1] * inv)
                self.buf[idx + 2] = int(rgb[2] * alpha + self.buf[idx + 2] * inv)

    def line(self, x0: int, y0: int, x1: int, y1: int, rgb: Tuple[int, int, int], width: int = 1, alpha: float = 1.0) -> None:
        dx = abs(x1 - x0)
        dy = abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx - dy
        x, y = x0, y0
        r = max(0, width // 2)
        while True:
            for ox in range(-r, r + 1):
                for oy in range(-r, r + 1):
                    self.set_px(x + ox, y + oy, rgb, alpha)
            if x == x1 and y == y1:
                break
            e2 = 2 * err
            if e2 > -dy:
                err -= dy
                x += sx
            if e2 < dx:
                err += dx
                y += sy

    def rect(self, x0: int, y0: int, x1: int, y1: int, fill: Optional[Tuple[int, int, int]] = None, stroke: Optional[Tuple[int, int, int]] = None, fill_alpha: float = 1.0) -> None:
        xa, xb = min(x0, x1), max(x0, x1)
        ya, yb = min(y0, y1), max(y0, y1)
        if fill is not None:
            for y in range(max(0, ya), min(self.h, yb + 1)):
                for x in range(max(0, xa), min(self.w, xb + 1)):
                    self.set_px(x, y, fill, fill_alpha)
        if stroke is not None:
            self.line(xa, ya, xb, ya, stroke)
            self.line(xa, yb, xb, yb, stroke)
            self.line(xa, ya, xa, yb, stroke)
            self.line(xb, ya, xb, yb, stroke)

    def circle(self, cx: int, cy: int, rad: int, rgb: Tuple[int, int, int], alpha: float = 0.85) -> None:
        r2 = rad * rad
        for oy in range(-rad, rad + 1):
            for ox in range(-rad, rad + 1):
                if ox * ox + oy * oy <= r2:
                    self.set_px(cx + ox, cy + oy, rgb, alpha)

    def text(self, x: int, y: int, s: str, rgb: Tuple[int, int, int] = (30, 30, 30), scale: int = 1) -> None:
        cx = x
        for ch in s.upper():
            glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
            for gy, row in enumerate(glyph):
                for gx, bit in enumerate(row):
                    if bit == "1":
                        for sy in range(scale):
                            for sx in range(scale):
                                self.set_px(cx + gx * scale + sx, y + gy * scale + sy, rgb)
            cx += 6 * scale

    def save_png(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = bytearray()
        stride = self.w * 3
        for y in range(self.h):
            raw.append(0)
            start = y * stride
            raw.extend(self.buf[start : start + stride])

        def _chunk(ctype: bytes, data: bytes) -> bytes:
            return (
                struct.pack("!I", len(data))
                + ctype
                + data
                + struct.pack("!I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
            )

        ihdr = struct.pack("!IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0)
        idat = zlib.compress(bytes(raw), level=6)
        png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
        path.write_bytes(png_bytes)


def _nice_ticks(vmin: float, vmax: float, count: int = 5) -> List[float]:
    if not (is_finite(vmin) and is_finite(vmax)):
        return [0.0, 1.0]
    if abs(vmax - vmin) <= 1e-12:
        return [vmin - 1.0, vmin, vmin + 1.0]
    span = vmax - vmin
    raw_step = span / max(1, count - 1)
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.5:
        step = 1.0 * mag
    elif norm <= 3.0:
        step = 2.0 * mag
    elif norm <= 7.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag
    lo = math.floor(vmin / step) * step
    hi = math.ceil(vmax / step) * step
    ticks = []
    cur = lo
    while cur <= hi + 1e-9 * step and len(ticks) < 12:
        ticks.append(round(cur, 8))
        cur += step
    return ticks


# ---------------------------------------------------------------------------
# Pure-Python SVG + PNG fallback renderers
# ---------------------------------------------------------------------------


def _render_group_fallback(
    grouped: Dict[str, List[float]],
    title: str,
    subtitle: str,
    ylabel: str,
    out_stem: Path,
    seed: int = 42,
) -> List[Dict[str, Any]]:
    w, h = 920, 560
    ml, mr, mt, mb = 90, 40, 80, 90
    pw, ph = w - ml - mr, h - mt - mb
    names = list(grouped.keys())
    all_v = [v for vals in grouped.values() for v in vals if is_finite(v)]
    if not all_v:
        return []
    ymin, ymax = min(all_v), max(all_v)
    pad = max(1e-6, 0.08 * (ymax - ymin if ymax > ymin else abs(ymax) + 1.0))
    ticks = _nice_ticks(ymin - pad, ymax + pad, 6)
    ylo, yhi = ticks[0], ticks[-1]

    def y_px(v: float) -> float:
        return mt + ph - (v - ylo) / max(1e-12, yhi - ylo) * ph

    svg: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="30" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="16" font-weight="bold" fill="#1a1a1a">{html.escape(title)}</text>',
        f'<text x="{w/2:.1f}" y="52" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#444444">{html.escape(subtitle[:120])}</text>',
    ]
    can = _SimpleCanvas(w, h)
    can.text(20, 14, title[:95], (20, 20, 20), scale=1)
    can.text(20, 32, subtitle[:105], (70, 70, 70), scale=1)

    # Grid & Y ticks
    for tv in ticks:
        yp = y_px(tv)
        svg.append(f'<line x1="{ml}" y1="{yp:.1f}" x2="{ml+pw}" y2="{yp:.1f}" stroke="#e6e6e6" stroke-width="1"/>')
        svg.append(f'<text x="{ml-10}" y="{yp+4:.1f}" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#333333">{tv:.4g}</text>')
        can.line(ml, int(yp), ml + pw, int(yp), (230, 230, 230))
        can.text(10, int(yp) - 3, f"{tv:.4g}", (50, 50, 50), scale=1)

    # Axes
    svg.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#222222" stroke-width="1.5"/>')
    svg.append(f'<line x1="{ml}" y1="{mt+ph}" x2="{ml+pw}" y2="{mt+ph}" stroke="#222222" stroke-width="1.5"/>')
    svg.append(f'<text x="24" y="{mt+ph/2:.1f}" transform="rotate(-90 24 {mt+ph/2:.1f})" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="12" fill="#222222">{html.escape(ylabel)}</text>')
    can.line(ml, mt, ml, mt + ph, (34, 34, 34), width=2)
    can.line(ml, mt + ph, ml + pw, mt + ph, (34, 34, 34), width=2)

    rng = random.Random(seed)
    k = len(names)
    step = pw / max(1, k)
    box_w = min(68.0, step * 0.42)

    for idx, gname in enumerate(names):
        vals = sorted(grouped[gname])
        if not vals:
            continue
        cx = ml + (idx + 0.5) * step
        col_hex = OKABE_ITO[idx % len(OKABE_ITO)]
        col_rgb = _hex_to_rgb(col_hex)
        q1, med, q3 = quantile(vals, 0.25), quantile(vals, 0.5), quantile(vals, 0.75)
        iqr = q3 - q1
        w_lo = min([v for v in vals if v >= q1 - 1.5 * iqr] or [vals[0]])
        w_hi = max([v for v in vals if v <= q3 + 1.5 * iqr] or [vals[-1]])
        m = mean(vals)
        sd = stdev(vals, ddof=1) if len(vals) >= 2 else 0.0
        ci_half = (t_ppf(0.975, len(vals) - 1) * sd / math.sqrt(len(vals))) if (len(vals) >= 2 and sd > 0) else 0.0

        # Whiskers & box
        svg.append(f'<line x1="{cx:.1f}" y1="{y_px(w_lo):.1f}" x2="{cx:.1f}" y2="{y_px(w_hi):.1f}" stroke="{col_hex}" stroke-width="1.6"/>')
        svg.append(f'<rect x="{cx-box_w/2:.1f}" y="{y_px(q3):.1f}" width="{box_w:.1f}" height="{max(1.0, y_px(q1)-y_px(q3)):.1f}" fill="{col_hex}" fill-opacity="0.22" stroke="{col_hex}" stroke-width="1.8"/>')
        svg.append(f'<line x1="{cx-box_w/2:.1f}" y1="{y_px(med):.1f}" x2="{cx+box_w/2:.1f}" y2="{y_px(med):.1f}" stroke="#111111" stroke-width="2.4"/>')
        can.line(int(cx), int(y_px(w_lo)), int(cx), int(y_px(w_hi)), col_rgb, width=2)
        can.rect(int(cx - box_w / 2), int(y_px(q3)), int(cx + box_w / 2), int(y_px(q1)), fill=col_rgb, stroke=col_rgb, fill_alpha=0.22)
        can.line(int(cx - box_w / 2), int(y_px(med)), int(cx + box_w / 2), int(y_px(med)), (15, 15, 15), width=2)

        # Jittered raw points (cap 200 per group visually)
        pts = vals if len(vals) <= 200 else [vals[int(i * len(vals) / 200)] for i in range(200)]
        for v in pts:
            jx = cx + rng.uniform(-box_w * 0.34, box_w * 0.34)
            jy = y_px(v)
            svg.append(f'<circle cx="{jx:.1f}" cy="{jy:.1f}" r="2.7" fill="{col_hex}" fill-opacity="0.65"/>')
            can.circle(int(jx), int(jy), 2, col_rgb, alpha=0.65)

        # Mean + 95% CI diamond overlay
        ym = y_px(m)
        svg.append(f'<line x1="{cx+box_w*0.62:.1f}" y1="{y_px(m-ci_half):.1f}" x2="{cx+box_w*0.62:.1f}" y2="{y_px(m+ci_half):.1f}" stroke="#111111" stroke-width="2"/>')
        svg.append(f'<polygon points="{cx+box_w*0.62:.1f},{ym-4.5:.1f} {cx+box_w*0.62+4.5:.1f},{ym:.1f} {cx+box_w*0.62:.1f},{ym+4.5:.1f} {cx+box_w*0.62-4.5:.1f},{ym:.1f}" fill="#D55E00" stroke="#111111" stroke-width="1"/>')
        can.line(int(cx + box_w * 0.62), int(y_px(m - ci_half)), int(cx + box_w * 0.62), int(y_px(m + ci_half)), (20, 20, 20), width=2)
        can.circle(int(cx + box_w * 0.62), int(ym), 4, (213, 94, 0), alpha=1.0)

        label = f"{gname} (n={len(vals)})"
        svg.append(f'<text x="{cx:.1f}" y="{mt+ph+24}" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#222222">{html.escape(label[:26])}</text>')
        can.text(max(10, int(cx - len(label[:22]) * 3)), mt + ph + 16, label[:22], (30, 30, 30), scale=1)

    svg.append('</svg>')
    svg_path = out_stem.with_suffix(".svg")
    png_path = out_stem.with_suffix(".png")
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text("\n".join(svg), encoding="utf-8")
    can.save_png(png_path)
    return [
        {"path": str(svg_path), "format": "svg", "backend": "stdlib_svg", "sha256": sha256_file(svg_path)},
        {"path": str(png_path), "format": "png", "backend": "stdlib_png", "sha256": sha256_file(png_path)},
    ]


def _render_scatter_fallback(
    xs: Sequence[float],
    ys: Sequence[float],
    title: str,
    subtitle: str,
    xlabel: str,
    ylabel: str,
    out_stem: Path,
) -> List[Dict[str, Any]]:
    w, h = 920, 560
    ml, mr, mt, mb = 90, 40, 80, 80
    pw, ph = w - ml - mr, h - mt - mb
    if len(xs) < 2:
        return []
    xt = _nice_ticks(min(xs), max(xs), 6)
    yt = _nice_ticks(min(ys), max(ys), 6)
    xlo, xhi = xt[0], xt[-1]
    ylo, yhi = yt[0], yt[-1]

    def x_px(v: float) -> float:
        return ml + (v - xlo) / max(1e-12, xhi - xlo) * pw

    def y_px(v: float) -> float:
        return mt + ph - (v - ylo) / max(1e-12, yhi - ylo) * ph

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="30" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="16" font-weight="bold" fill="#1a1a1a">{html.escape(title)}</text>',
        f'<text x="{w/2:.1f}" y="52" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#444444">{html.escape(subtitle[:120])}</text>',
    ]
    can = _SimpleCanvas(w, h)
    can.text(20, 14, title[:95], (20, 20, 20), scale=1)
    can.text(20, 32, subtitle[:105], (70, 70, 70), scale=1)

    for tv in yt:
        yp = y_px(tv)
        svg.append(f'<line x1="{ml}" y1="{yp:.1f}" x2="{ml+pw}" y2="{yp:.1f}" stroke="#ececec" stroke-width="1"/>')
        svg.append(f'<text x="{ml-10}" y="{yp+4:.1f}" text-anchor="end" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#333333">{tv:.4g}</text>')
        can.line(ml, int(yp), ml + pw, int(yp), (235, 235, 235))
        can.text(10, int(yp) - 3, f"{tv:.4g}", (50, 50, 50))
    for tv in xt:
        xp = x_px(tv)
        svg.append(f'<line x1="{xp:.1f}" y1="{mt}" x2="{xp:.1f}" y2="{mt+ph}" stroke="#ececec" stroke-width="1"/>')
        svg.append(f'<text x="{xp:.1f}" y="{mt+ph+20}" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#333333">{tv:.4g}</text>')
        can.line(int(xp), mt, int(xp), mt + ph, (235, 235, 235))
        can.text(int(xp) - 10, mt + ph + 14, f"{tv:.4g}", (50, 50, 50))

    svg.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#222222" stroke-width="1.5"/>')
    svg.append(f'<line x1="{ml}" y1="{mt+ph}" x2="{ml+pw}" y2="{mt+ph}" stroke="#222222" stroke-width="1.5"/>')
    svg.append(f'<text x="{ml+pw/2:.1f}" y="{h-18}" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="12" fill="#222222">{html.escape(xlabel)}</text>')
    svg.append(f'<text x="24" y="{mt+ph/2:.1f}" transform="rotate(-90 24 {mt+ph/2:.1f})" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="12" fill="#222222">{html.escape(ylabel)}</text>')
    can.line(ml, mt, ml, mt + ph, (34, 34, 34), width=2)
    can.line(ml, mt + ph, ml + pw, mt + ph, (34, 34, 34), width=2)

    pts_rgb = _hex_to_rgb(OKABE_ITO[0])
    for x, y in zip(xs, ys):
        xp, yp = x_px(x), y_px(y)
        svg.append(f'<circle cx="{xp:.1f}" cy="{yp:.1f}" r="3.0" fill="{OKABE_ITO[0]}" fill-opacity="0.58"/>')
        can.circle(int(xp), int(yp), 2, pts_rgb, alpha=0.6)

    # OLS trend line
    mx, my = mean(xs), mean(ys)
    sxx = math.fsum((x - mx) ** 2 for x in xs)
    if sxx > 1e-18:
        slope = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
        intercept = my - slope * mx
        y0 = intercept + slope * xlo
        y1 = intercept + slope * xhi
        svg.append(f'<line x1="{x_px(xlo):.1f}" y1="{y_px(y0):.1f}" x2="{x_px(xhi):.1f}" y2="{y_px(y1):.1f}" stroke="#D55E00" stroke-width="2.4"/>')
        can.line(int(x_px(xlo)), int(y_px(y0)), int(x_px(xhi)), int(y_px(y1)), (213, 94, 0), width=2)

    svg.append('</svg>')
    svg_path = out_stem.with_suffix(".svg")
    png_path = out_stem.with_suffix(".png")
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text("\n".join(svg), encoding="utf-8")
    can.save_png(png_path)
    return [
        {"path": str(svg_path), "format": "svg", "backend": "stdlib_svg", "sha256": sha256_file(svg_path)},
        {"path": str(png_path), "format": "png", "backend": "stdlib_png", "sha256": sha256_file(png_path)},
    ]


# ---------------------------------------------------------------------------
# Public rendering API (prefers matplotlib, falls back to stdlib SVG+PNG)
# ---------------------------------------------------------------------------


def render_analysis_chart(
    design: str,
    payload: Dict[str, Any],
    title: str,
    subtitle: str,
    xlabel: str,
    ylabel: str,
    out_stem: str | Path,
    seed: int = 42,
) -> Dict[str, Any]:
    """Render publication chart in PNG + SVG (+ PDF with matplotlib) with selection rationale."""
    stem = Path(out_stem)
    stem.parent.mkdir(parents=True, exist_ok=True)
    n_total = int(payload.get("n_total", 0))
    n_groups = int(payload.get("n_groups", 0))
    rationale = recommend_chart(
        design=design,
        n_total=n_total,
        n_groups=n_groups,
        skewed=bool(payload.get("skewed", False)),
        has_outliers=bool(payload.get("has_outliers", False)),
    )

    mpl_ok = False
    try:
        import matplotlib  # type: ignore

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore

        mpl_ok = True
    except Exception:
        mpl_ok = False

    files: List[Dict[str, Any]] = []
    if mpl_ok:
        plt.rcParams.update(
            {
                "font.size": 10,
                "axes.spines.top": False,
                "axes.spines.right": False,
                "pdf.fonttype": 42,
                "svg.fonttype": "none",
            }
        )
        rng = random.Random(seed)
        fig, ax = plt.subplots(figsize=(8.2, 5.2), dpi=300)
        if design in ("two_independent_groups", "k_independent_groups"):
            grouped: Dict[str, List[float]] = payload["grouped"]
            names = list(grouped.keys())
            data = [grouped[g] for g in names]
            bp = ax.boxplot(
                data,
                positions=list(range(1, len(names) + 1)),
                widths=0.45,
                patch_artist=True,
                showfliers=False,
                medianprops={"color": "#111111", "linewidth": 2.0},
            )
            for idx, (patch, vals) in enumerate(zip(bp["boxes"], data)):
                col = OKABE_ITO[idx % len(OKABE_ITO)]
                patch.set_facecolor(col)
                patch.set_alpha(0.25)
                patch.set_edgecolor(col)
                patch.set_linewidth(1.5)
                pts = vals if len(vals) <= 300 else rng.sample(vals, 300)
                jx = [idx + 1 + rng.uniform(-0.16, 0.16) for _ in pts]
                ax.scatter(jx, pts, s=16, color=col, alpha=0.62, edgecolors="none", zorder=3)
                if len(vals) >= 2:
                    m = mean(vals)
                    sd = stdev(vals, ddof=1)
                    ci_h = t_ppf(0.975, len(vals) - 1) * sd / math.sqrt(len(vals)) if sd > 0 else 0.0
                    ax.errorbar(
                        idx + 1.28,
                        m,
                        yerr=ci_h,
                        fmt="D",
                        color="#111111",
                        markerfacecolor="#D55E00",
                        markersize=5.5,
                        capsize=3.5,
                        linewidth=1.5,
                        zorder=5,
                        label="Mean ± 95% CI" if idx == 0 else None,
                    )
            ax.set_xticks(list(range(1, len(names) + 1)))
            ax.set_xticklabels([f"{g}\n(n={len(grouped[g])})" for g in names])
            ax.set_xlabel(xlabel)
            ax.set_ylabel(ylabel)
            ax.legend(frameon=False, loc="best")
        elif design == "paired_two_conditions":
            c1, c2 = payload["conditions"]
            x1, x2 = payload["x1"], payload["x2"]
            for a, b in zip(x1, x2):
                ax.plot([1, 2], [a, b], color="#888888", alpha=0.45, linewidth=0.9)
            ax.scatter([1] * len(x1), x1, color=OKABE_ITO[0], s=24, zorder=4)
            ax.scatter([2] * len(x2), x2, color=OKABE_ITO[1], s=24, zorder=4)
            ax.plot([1, 2], [mean(x1), mean(x2)], color="#D55E00", linewidth=2.5, marker="D", markersize=6, label="Group Mean", zorder=5)
            ax.set_xticks([1, 2])
            ax.set_xticklabels([f"{c1}\n(n={len(x1)})", f"{c2}\n(n={len(x2)})"])
            ax.set_ylabel(ylabel)
            ax.legend(frameon=False)
        elif design in ("bivariate_correlation", "ols_regression"):
            xs, ys = payload["xs"], payload["ys"]
            ax.scatter(xs, ys, s=20, color=OKABE_ITO[0], alpha=0.6, edgecolors="none")
            mx, my = mean(xs), mean(ys)
            sxx = math.fsum((x - mx) ** 2 for x in xs)
            if sxx > 1e-18:
                slope = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
                intercept = my - slope * mx
                x_grid = [min(xs) + i * (max(xs) - min(xs)) / 60.0 for i in range(61)]
                y_fit = [intercept + slope * xv for xv in x_grid]
                ax.plot(x_grid, y_fit, color="#D55E00", linewidth=2.2, label="OLS linear trend")
                ax.legend(frameon=False)
            ax.set_xlabel(xlabel)
            ax.set_ylabel(ylabel)
        elif design == "categorical_contingency":
            row_props = payload["row_proportions"]
            r_levels = list(row_props.keys())
            c_levels = payload["col_levels"]
            c0 = c_levels[0]
            props = [row_props[r][c0]["proportion"] for r in r_levels]
            lows = [max(0.0, props[i] - row_props[r][c0]["ci95_wilson"][0]) for i, r in enumerate(r_levels)]
            highs = [max(0.0, row_props[r][c0]["ci95_wilson"][1] - props[i]) for i, r in enumerate(r_levels)]
            xs_idx = list(range(len(r_levels)))
            bars = ax.bar(xs_idx, props, yerr=[lows, highs], capsize=4, color=[OKABE_ITO[i % len(OKABE_ITO)] for i in xs_idx], alpha=0.82)
            for i, (b, r) in enumerate(zip(bars, r_levels)):
                rec = row_props[r][c0]
                ax.text(b.get_x() + b.get_width() / 2, min(1.03, props[i] + highs[i] + 0.03), f"{rec['count']}/{rec['row_total']}", ha="center", va="bottom", fontsize=9)
            ax.set_ylim(0, 1.12)
            ax.set_xticks(xs_idx)
            ax.set_xticklabels(r_levels)
            ax.set_xlabel(xlabel)
            ax.set_ylabel(f"Proportion of {c0} (with 95% Wilson CI)")
        ax.set_title(f"{title}\n{subtitle}", fontsize=11, pad=12)
        ax.grid(axis="y", linestyle="--", alpha=0.35)
        fig.tight_layout()
        for ext in ("png", "svg", "pdf"):
            out_p = stem.with_suffix(f".{ext}")
            fig.savefig(out_p, dpi=300)
            files.append({"path": str(out_p), "format": ext, "backend": "matplotlib", "sha256": sha256_file(out_p)})
        plt.close(fig)
    else:
        if design in ("two_independent_groups", "k_independent_groups"):
            files = _render_group_fallback(payload["grouped"], title, subtitle, ylabel, stem, seed=seed)
        elif design == "paired_two_conditions":
            c1, c2 = payload["conditions"]
            files = _render_group_fallback({c1: payload["x1"], c2: payload["x2"]}, title, subtitle, ylabel, stem, seed=seed)
        elif design in ("bivariate_correlation", "ols_regression"):
            files = _render_scatter_fallback(payload["xs"], payload["ys"], title, subtitle, xlabel, ylabel, stem)
        elif design == "categorical_contingency":
            row_props = payload["row_proportions"]
            c0 = payload["col_levels"][0]
            pseudo = {r: [row_props[r][c0]["proportion"]] * max(2, row_props[r][c0]["row_total"]) for r in row_props}
            files = _render_group_fallback(pseudo, title, subtitle, f"Proportion ({c0})", stem, seed=seed)

    return {
        "chart_selection": rationale,
        "rendered_files": files,
        "backend_used": "matplotlib" if mpl_ok else "stdlib_svg_png_fallback",
    }
