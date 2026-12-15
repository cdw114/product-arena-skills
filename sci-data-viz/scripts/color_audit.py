#!/usr/bin/env python3
"""Color vision deficiency (CVD) & grayscale perceptual readability auditor.

Pure-Python implementation of:
  - sRGB <-> linear RGB <-> CIE XYZ (D65) <-> CIE L*a*b*
  - CIEDE2000 (Delta E 2000) perceptual color difference
  - Machado, Oliveira & Fernandes (2009) full dichromacy matrices (Deuteranopia, Protanopia, Tritanopia)
  - WCAG 2.1 relative luminance and contrast ratio against background
  - Optional 2x2 diagnostic CVD/grayscale contact sheet PNG rendering (when PIL/numpy available)
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Machado et al. (2009) TVCG severity=1.0 matrices in linear sRGB space
CVD_MATRICES: Dict[str, Tuple[Tuple[float, float, float], ...]] = {
    "deuteranopia": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
    "protanopia": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    "tritanopia": (
        (1.255528, -0.076749, -0.178779),
        (-0.078411, 0.930809, 0.147602),
        (0.004733, 0.691367, 0.303900),
    ),
}


def hex_to_srgb(hex_color: str) -> Tuple[float, float, float]:
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) < 6:
        raise ValueError(f"Invalid hex color: {hex_color}")
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def srgb_to_hex(rgb: Tuple[float, float, float]) -> str:
    r, g, b = (max(0, min(255, int(round(c * 255.0)))) for c in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def rgb_to_lab(srgb: Tuple[float, float, float]) -> Tuple[float, float, float]:
    r, g, b = (srgb_to_linear(c) for c in srgb)
    # sRGB to XYZ (D65)
    x = r * 0.4124564 + g * 0.3575761 + b * 0.1804375
    y = r * 0.2126729 + g * 0.7151522 + b * 0.0721750
    z = r * 0.0193339 + g * 0.1191920 + b * 0.9503041
    # Normalize by D65 reference white
    xn, yn, zn = 0.95047, 1.00000, 1.08883

    def f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > 0.008856 else (7.787 * t + 16.0 / 116.0)

    fx, fy, fz = f(x / xn), f(y / yn), f(z / zn)
    L = 116.0 * fy - 16.0
    a = 500.0 * (fx - fy)
    b_val = 200.0 * (fy - fz)
    return (L, a, b_val)


def ciede2000(lab1: Tuple[float, float, float], lab2: Tuple[float, float, float]) -> float:
    """Compute CIEDE2000 perceptual color difference Delta E 2000."""
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    avg_L = 0.5 * (L1 + L2)
    C1 = math.hypot(a1, b1)
    C2 = math.hypot(a2, b2)
    avg_C = 0.5 * (C1 + C2)
    G = 0.5 * (1.0 - math.sqrt((avg_C ** 7) / (avg_C ** 7 + 25.0 ** 7))) if avg_C > 0 else 0.0
    a1p = a1 * (1.0 + G)
    a2p = a2 * (1.0 + G)
    C1p = math.hypot(a1p, b1)
    C2p = math.hypot(a2p, b2)
    avg_Cp = 0.5 * (C1p + C2p)

    def _hp(ap: float, b: float) -> float:
        if ap == 0.0 and b == 0.0:
            return 0.0
        ang = math.degrees(math.atan2(b, ap))
        return ang + 360.0 if ang < 0 else ang

    h1p = _hp(a1p, b1)
    h2p = _hp(a2p, b2)

    dLp = L2 - L1
    dCp = C2p - C1p
    if C1p * C2p == 0.0:
        dhp = 0.0
        avg_hp = h1p + h2p
    else:
        diff = h2p - h1p
        if abs(diff) <= 180.0:
            dhp = diff
        elif diff > 180.0:
            dhp = diff - 360.0
        else:
            dhp = diff + 360.0
        if abs(h1p - h2p) <= 180.0:
            avg_hp = 0.5 * (h1p + h2p)
        elif (h1p + h2p) < 360.0:
            avg_hp = 0.5 * (h1p + h2p + 360.0)
        else:
            avg_hp = 0.5 * (h1p + h2p - 360.0)

    dHp = 2.0 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2.0))
    T = (
        1.0
        - 0.17 * math.cos(math.radians(avg_hp - 30.0))
        + 0.24 * math.cos(math.radians(2.0 * avg_hp))
        + 0.32 * math.cos(math.radians(3.0 * avg_hp + 6.0))
        - 0.20 * math.cos(math.radians(4.0 * avg_hp - 63.0))
    )
    SL = 1.0 + (0.015 * ((avg_L - 50.0) ** 2)) / math.sqrt(20.0 + ((avg_L - 50.0) ** 2))
    SC = 1.0 + 0.045 * avg_Cp
    SH = 1.0 + 0.015 * avg_Cp * T
    d_theta = 30.0 * math.exp(-(((avg_hp - 275.0) / 25.0) ** 2))
    RC = 2.0 * math.sqrt((avg_Cp ** 7) / (avg_Cp ** 7 + 25.0 ** 7)) if avg_Cp > 0 else 0.0
    RT = -math.sin(math.radians(2.0 * d_theta)) * RC

    return math.sqrt(
        (dLp / SL) ** 2
        + (dCp / SC) ** 2
        + (dHp / SH) ** 2
        + RT * (dCp / SC) * (dHp / SH)
    )


def simulate_cvd(srgb: Tuple[float, float, float], mode: str) -> Tuple[float, float, float]:
    mat = CVD_MATRICES[mode]
    lin = tuple(srgb_to_linear(c) for c in srgb)
    out_lin = (
        mat[0][0] * lin[0] + mat[0][1] * lin[1] + mat[0][2] * lin[2],
        mat[1][0] * lin[0] + mat[1][1] * lin[1] + mat[1][2] * lin[2],
        mat[2][0] * lin[0] + mat[2][1] * lin[1] + mat[2][2] * lin[2],
    )
    return tuple(linear_to_srgb(c) for c in out_lin)


def relative_luminance(srgb: Tuple[float, float, float]) -> float:
    r, g, b = (srgb_to_linear(c) for c in srgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def wcag_contrast(c1: Tuple[float, float, float], c2: Tuple[float, float, float]) -> float:
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def audit_palette(
    colors: Sequence[str],
    *,
    background: str = "#FFFFFF",
    markers: Optional[Sequence[str]] = None,
    linestyles: Optional[Sequence[str]] = None,
    min_de00_threshold: float = 10.0,
    min_gray_dL_threshold: float = 8.0,
    min_bg_contrast: float = 1.8,
) -> Dict[str, Any]:
    """Audit a set of active series colors for normal, CVD, and grayscale distinguishability."""
    clean_colors = [c for c in colors if isinstance(c, str) and c.startswith("#")]
    bg_rgb = hex_to_srgb(background)
    n = len(clean_colors)
    if n == 0:
        return {"status": "pass", "n_colors": 0, "notes": ["No categorical palette colors audited."]}

    rgbs = [hex_to_srgb(c) for c in clean_colors]
    labs = [rgb_to_lab(rgb) for rgb in rgbs]

    # Background contrast check
    bg_contrasts = [
        {"color": clean_colors[i], "contrast_vs_bg": round(wcag_contrast(rgbs[i], bg_rgb), 2)}
        for i in range(n)
    ]
    low_bg = [item for item in bg_contrasts if item["contrast_vs_bg"] < min_bg_contrast]

    if n == 1:
        return {
            "status": "warn" if low_bg else "pass",
            "n_colors": 1,
            "background": background,
            "bg_contrasts": bg_contrasts,
            "low_bg_contrast_colors": low_bg,
            "redundant_channels_present": bool(markers or linestyles),
            "warnings": ([f"Color {x['color']} has low contrast ({x['contrast_vs_bg']}) vs {background}." for x in low_bg]),
        }

    # Check whether redundant non-color channels uniquely separate series
    redundant_markers = bool(markers and len(set(str(m) for m in markers[:n])) >= n)
    redundant_styles = bool(linestyles and len(set(str(s) for s in linestyles[:n])) >= n)
    has_redundant = redundant_markers or redundant_styles

    def _min_pair_de(lab_list: List[Tuple[float, float, float]]) -> Tuple[float, Tuple[int, int]]:
        best = float("inf")
        pair = (0, 1)
        for i in range(len(lab_list)):
            for j in range(i + 1, len(lab_list)):
                d = ciede2000(lab_list[i], lab_list[j])
                if d < best:
                    best = d
                    pair = (i, j)
        return best, pair

    normal_min, normal_pair = _min_pair_de(labs)

    cvd_summary: Dict[str, Any] = {}
    warnings: List[str] = []
    for mode in ("deuteranopia", "protanopia", "tritanopia"):
        sim_labs = [rgb_to_lab(simulate_cvd(rgb, mode)) for rgb in rgbs]
        min_de, pair = _min_pair_de(sim_labs)
        passed = (min_de >= min_de00_threshold) or has_redundant
        cvd_summary[mode] = {
            "min_delta_e2000": round(min_de, 2),
            "closest_pair": [clean_colors[pair[0]], clean_colors[pair[1]]],
            "color_only_pass": min_de >= min_de00_threshold,
            "effective_pass_with_redundancy": passed,
        }
        if min_de < min_de00_threshold:
            if has_redundant:
                warnings.append(
                    f"{mode}: closest color pair ({clean_colors[pair[0]]}, {clean_colors[pair[1]]}) DeltaE00={min_de:.1f} < {min_de00_threshold}; compensated by redundant marker/linestyle."
                )
            else:
                warnings.append(
                    f"{mode}: closest color pair ({clean_colors[pair[0]]}, {clean_colors[pair[1]]}) DeltaE00={min_de:.1f} < {min_de00_threshold} without redundant shape/linestyle encoding."
                )

    # Grayscale L* separation
    min_dL = float("inf")
    gray_pair = (0, 1)
    for i in range(n):
        for j in range(i + 1, n):
            dL = abs(labs[i][0] - labs[j][0])
            if dL < min_dL:
                min_dL = dL
                gray_pair = (i, j)

    gray_color_pass = min_dL >= min_gray_dL_threshold
    if not gray_color_pass:
        if has_redundant:
            warnings.append(
                f"grayscale: closest pair ({clean_colors[gray_pair[0]]}, {clean_colors[gray_pair[1]]}) DeltaL*={min_dL:.1f} < {min_gray_dL_threshold}; compensated by redundant marker/linestyle."
            )
        else:
            warnings.append(
                f"grayscale: closest pair ({clean_colors[gray_pair[0]]}, {clean_colors[gray_pair[1]]}) DeltaL*={min_dL:.1f} < {min_gray_dL_threshold}; add distinct markers/linestyles or direct labels."
            )

    for item in low_bg:
        warnings.append(
            f"Low background contrast: {item['color']} vs {background} is {item['contrast_vs_bg']}:1 (< {min_bg_contrast}:1)."
        )

    hard_fail = (normal_min < min_de00_threshold) or (
        not has_redundant and any(not v["color_only_pass"] for v in cvd_summary.values())
    )
    status = "fail" if hard_fail else ("warn" if warnings else "pass")

    return {
        "status": status,
        "n_colors": n,
        "colors": clean_colors,
        "background": background,
        "normal_min_delta_e2000": round(normal_min, 2),
        "normal_closest_pair": [clean_colors[normal_pair[0]], clean_colors[normal_pair[1]]],
        "cvd": cvd_summary,
        "grayscale": {
            "min_delta_L_star": round(min_dL, 2),
            "closest_pair": [clean_colors[gray_pair[0]], clean_colors[gray_pair[1]]],
            "color_only_pass": gray_color_pass,
            "effective_pass_with_redundancy": gray_color_pass or has_redundant,
        },
        "bg_contrasts": bg_contrasts,
        "redundant_channels": {
            "distinct_markers": redundant_markers,
            "distinct_linestyles": redundant_styles,
            "any_redundant": has_redundant,
        },
        "warnings": warnings,
    }


def render_cvd_contact_sheet(png_path: str | Path, out_path: str | Path) -> Optional[str]:
    """Generate a 2x2 diagnostic contact sheet (Original, Grayscale, Deuteranopia, Protanopia).

    Returns output path if PIL & numpy are installed, else None.
    """
    try:
        import numpy as np  # type: ignore
        from PIL import Image, ImageDraw  # type: ignore
    except ImportError:
        return None

    img = Image.open(png_path).convert("RGB")
    # Downscale to fast diagnostic tile width (max 900 px per tile)
    w, h = img.size
    if w > 900:
        scale = 900.0 / w
        img = img.resize((int(w * scale), int(h * scale)))
        w, h = img.size

    arr = np.asarray(img, dtype=np.float32) / 255.0
    # sRGB -> linear
    lin = np.where(arr <= 0.04045, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)

    def _to_srgb_uint8(lin_img: Any) -> Any:
        c = np.clip(lin_img, 0.0, 1.0)
        s = np.where(c <= 0.0031308, 12.92 * c, 1.055 * (c ** (1.0 / 2.4)) - 0.055)
        return np.clip(np.round(s * 255.0), 0, 255).astype(np.uint8)

    # Grayscale luminance
    lum = 0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]
    gray_img = Image.fromarray(_to_srgb_uint8(np.stack([lum, lum, lum], axis=-1)))

    def _sim(mode: str) -> Any:
        m = np.asarray(CVD_MATRICES[mode], dtype=np.float32)
        sim_lin = np.tensordot(lin, m.T, axes=1)
        return Image.fromarray(_to_srgb_uint8(sim_lin))

    deut_img = _sim("deuteranopia")
    prot_img = _sim("protanopia")

    pad = 24
    sheet = Image.new("RGB", (w * 2 + pad * 3, h * 2 + pad * 3 + 40), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    tiles = [
        ("Original", img, pad, pad + 16),
        ("Grayscale (WCAG Luminance)", gray_img, w + pad * 2, pad + 16),
        ("Deuteranopia (Machado 2009)", deut_img, pad, h + pad * 2 + 32),
        ("Protanopia (Machado 2009)", prot_img, w + pad * 2, h + pad * 2 + 32),
    ]
    for label, tile, x0, y0 in tiles:
        draw.text((x0, y0 - 14), label, fill=(20, 20, 20))
        sheet.paste(tile, (x0, y0))

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return str(out)


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit color palette for CVD and grayscale readability.")
    parser.add_argument("--colors", nargs="+", required=True, help="Hex color list, e.g. #0072B2 #D55E00 #009E73")
    parser.add_argument("--background", default="#FFFFFF", help="Background hex color (default #FFFFFF)")
    parser.add_argument("--markers", nargs="*", default=None, help="Optional redundant marker shapes per series")
    parser.add_argument("--linestyles", nargs="*", default=None, help="Optional redundant linestyles per series")
    args = parser.parse_args()
    res = audit_palette(args.colors, background=args.background, markers=args.markers, linestyles=args.linestyles)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
