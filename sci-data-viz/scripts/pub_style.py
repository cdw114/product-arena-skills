#!/usr/bin/env python3
"""Publication-grade Matplotlib theme, CJK/MathTeX normalizer, FT2Font glyph/layout audit, and CIEDE2000 CVD/grayscale audit."""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

REF_DIR = Path(__file__).resolve().parent.parent / "references"

SUBSCRIPT_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ", "0123456789+-=()aehijklmnoprstuvx")
SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ", "0123456789+-=()ni")
_SUB_RUN_RE = re.compile(r"[₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ]+")
_SUP_RUN_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ]+")
_MATH_SEG_RE = re.compile(r"(\$[^$]+\$)")

ALWAYS_MATHTEX_SYMBOLS = {
    "ℏ": r"$\hbar$", "ℓ": r"$\ell$", "∝": r"$\propto$", "∓": r"$\mp$", "∇": r"$\nabla$", "∂": r"$\partial$",
}
PRIMARY_FALLBACK_SYMBOLS = {
    "·": r"$\cdot$", "⋅": r"$\cdot$", "±": r"$\pm$", "×": r"$\times$", "÷": r"$\div$", "≤": r"$\leq$", "≥": r"$\geq$",
    "≈": r"$\approx$", "≠": r"$\neq$", "∞": r"$\infty$", "°": r"$^\circ$", "′": r"$^\prime$", "″": r"$^{\prime\prime}$",
    "→": r"$\rightarrow$", "←": r"$\leftarrow$", "↔": r"$\leftrightarrow$", "Å": r"$\mathrm{\AA}$", "Å": r"$\mathrm{\AA}$",
    "α": r"$\alpha$", "β": r"$\beta$", "γ": r"$\gamma$", "δ": r"$\delta$", "ε": r"$\varepsilon$", "ζ": r"$\zeta$",
    "η": r"$\eta$", "θ": r"$\theta$", "κ": r"$\kappa$", "λ": r"$\lambda$", "μ": r"$\mu$", "µ": r"$\mu$", "ν": r"$\nu$",
    "ξ": r"$\xi$", "π": r"$\pi$", "ρ": r"$\rho$", "σ": r"$\sigma$", "τ": r"$\tau$", "φ": r"$\varphi$", "ϕ": r"$\phi$",
    "χ": r"$\chi$", "ψ": r"$\psi$", "ω": r"$\omega$", "Γ": r"$\Gamma$", "Δ": r"$\Delta$", "Θ": r"$\Theta$", "Λ": r"$\Lambda$",
    "Ξ": r"$\Xi$", "Π": r"$\Pi$", "Σ": r"$\Sigma$", "Φ": r"$\Phi$", "Ψ": r"$\Psi$", "Ω": r"$\Omega$",
}
CJK_FONT_PRIORITY = (
    "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "Source Han Sans CN",
    "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Microsoft YaHei", "SimHei", "PingFang SC", "Hiragino Sans GB", "Droid Sans Fallback",
)
LATIN_FONT_PRIORITY = ("Arial", "Helvetica", "Liberation Sans", "DejaVu Sans")

# Machado et al. (2009) severity=1.0 dichromacy matrices in linear sRGB
CVD_MATRICES: Dict[str, Tuple[Tuple[float, float, float], ...]] = {
    "deuteranopia": ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881)),
    "protanopia": ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998)),
    "tritanopia": ((1.255528, -0.076749, -0.178779), (-0.078411, 0.930809, 0.147602), (0.004733, 0.691367, 0.303900)),
}


def load_viz_specs() -> Dict[str, Any]:
    return json.loads((REF_DIR / "viz_specs.json").read_text(encoding="utf-8"))


def load_journal_spec(preset: str = "nature_double") -> Dict[str, Any]:
    presets = load_viz_specs()["presets"]
    return dict(presets.get(preset, presets["nature_double"]))


def load_palettes() -> Dict[str, Any]:
    return load_viz_specs()["palettes"]


def mm_to_inches(mm: float) -> float:
    return float(mm) / 25.4


def format_axis_label(name: str, unit: Optional[str] = None) -> str:
    base = str(name).strip()
    if unit:
        u = str(unit).strip()
        if f"({u})" in base or f"[{u}]" in base or f"（{u}）" in base:
            return base
        return f"{base} ({u})"
    return base


def format_p_value(p: Optional[float]) -> str:
    if p is None or math.isnan(p):
        return "p = n/a"
    if p < 1e-4:
        return "p < 0.0001"
    return f"p = {p:.4f}" if p < 1e-3 else f"p = {p:.3f}"


def contains_cjk_text(obj: Any) -> bool:
    if obj is None:
        return False
    if isinstance(obj, str):
        return any((0x3400 <= ord(ch) <= 0x9FFF) or (0xF900 <= ord(ch) <= 0xFAFF) or (0x3000 <= ord(ch) <= 0x30FF) or (0xFF00 <= ord(ch) <= 0xFFEF) for ch in obj)
    if isinstance(obj, dict):
        return any(contains_cjk_text(v) for v in obj.values())
    if isinstance(obj, (list, tuple, set)):
        return any(contains_cjk_text(v) for v in obj)
    return False


def ensure_writable_mplconfigdir() -> str:
    cur = os.environ.get("MPLCONFIGDIR")
    if cur:
        try:
            Path(cur).mkdir(parents=True, exist_ok=True)
            pr = Path(cur) / ".write_probe"
            pr.write_text("ok", encoding="utf-8")
            pr.unlink(missing_ok=True)
            return cur
        except OSError:
            pass
    cands = [Path.home() / ".matplotlib"]
    for env_k in ("LOCALAPPDATA", "XDG_CONFIG_HOME"):
        if os.environ.get(env_k):
            cands.append(Path(os.environ[env_k]) / "matplotlib")
    all_ok = True
    for cand in cands:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            pr = cand / ".write_probe"
            pr.write_text("ok", encoding="utf-8")
            pr.unlink(missing_ok=True)
        except OSError:
            all_ok = False
            break
    if all_ok:
        return str(cands[0])
    fb = Path(tempfile.gettempdir()) / "sci_data_viz_mplconfig"
    fb.mkdir(parents=True, exist_ok=True)
    os.environ["MPLCONFIGDIR"] = os.environ["XDG_CACHE_HOME"] = str(fb)
    return str(fb)


def normalize_mpl_text(text: Any, primary_charmap: Optional[Set[int]] = None) -> str:
    s = str(text)
    if not s:
        return s

    def _transform_plain(seg: str) -> str:
        seg = _SUB_RUN_RE.sub(lambda m: "$_{" + m.group(0).translate(SUBSCRIPT_MAP) + "}$", seg)
        seg = _SUP_RUN_RE.sub(lambda m: "$^{" + m.group(0).translate(SUPERSCRIPT_MAP) + "}$", seg)
        out_chars: List[str] = []
        for part in _MATH_SEG_RE.split(seg):
            if part.startswith("$") and part.endswith("$"):
                out_chars.append(part)
            else:
                for ch in part:
                    if ch in ALWAYS_MATHTEX_SYMBOLS:
                        out_chars.append(ALWAYS_MATHTEX_SYMBOLS[ch])
                    elif primary_charmap is not None and ch in PRIMARY_FALLBACK_SYMBOLS and ord(ch) not in primary_charmap:
                        out_chars.append("Å" if (ch == "Å" and ord("Å") in primary_charmap) else PRIMARY_FALLBACK_SYMBOLS[ch])
                    else:
                        out_chars.append(ch)
        return "".join(out_chars)

    return "".join(p if (p.startswith("$") and p.endswith("$")) else _transform_plain(p) for p in _MATH_SEG_RE.split(s))


def configure_matplotlib(preset: str = "nature_double", language: str = "en", contains_cjk: bool = False) -> Dict[str, Any]:
    ensure_writable_mplconfigdir()
    import matplotlib as mpl  # type: ignore
    from matplotlib import font_manager  # type: ignore
    from matplotlib.ft2font import FT2Font  # type: ignore

    spec = load_journal_spec(preset)
    avail = {f.name for f in font_manager.fontManager.ttflist if "lastresort" not in f.fname.lower()}
    chosen_cjk = [f for f in CJK_FONT_PRIORITY if f in avail] or sorted(n for n in avail if any(t in n.lower() for t in ("cjk", "han", "hei", "yahei", "wqy", "noto sans sc")))[:3]
    chosen_latin = [f for f in LATIN_FONT_PRIORITY if f in avail]
    font_stack = list(dict.fromkeys((chosen_cjk[:2] + chosen_latin[:2] + ["DejaVu Sans"]) if ((language == "zh" or contains_cjk) and chosen_cjk) else (chosen_latin[:2] + chosen_cjk[:1] + ["DejaVu Sans"])))

    mpl.rcParams.update({
        "font.family": "sans-serif", "font.sans-serif": font_stack, "mathtext.fontset": "dejavusans", "mathtext.default": "regular",
        "axes.unicode_minus": False, "font.size": spec["body_font_pt"], "axes.titlesize": spec["title_pt"], "axes.labelsize": spec["axis_label_pt"],
        "xtick.labelsize": max(spec["min_font_pt"], spec["body_font_pt"] - 0.5), "ytick.labelsize": max(spec["min_font_pt"], spec["body_font_pt"] - 0.5),
        "legend.fontsize": max(spec["min_font_pt"], spec["body_font_pt"] - 0.5), "legend.title_fontsize": spec["body_font_pt"],
        "axes.linewidth": spec["axis_spine_pt"], "lines.linewidth": spec["data_line_pt"],
        "xtick.major.width": spec["axis_spine_pt"], "ytick.major.width": spec["axis_spine_pt"], "xtick.major.size": 3.2, "ytick.major.size": 3.2,
        "axes.edgecolor": "#333333", "axes.labelcolor": "#1A1A1A", "text.color": "#1A1A1A", "xtick.color": "#1A1A1A", "ytick.color": "#1A1A1A",
        "figure.facecolor": "#FFFFFF", "axes.facecolor": "#FFFFFF", "savefig.facecolor": "#FFFFFF", "savefig.dpi": spec["dpi"],
        "pdf.fonttype": spec["font_embedding"]["pdf_fonttype"], "ps.fonttype": spec["font_embedding"]["ps_fonttype"], "svg.fonttype": spec["font_embedding"]["svg_fonttype"],
        "grid.color": "#D9D9D9", "grid.linewidth": 0.5, "grid.alpha": 0.6,
    })
    primary_charmap: Set[int] = set()
    if font_stack:
        try:
            pf = font_manager.findfont(font_manager.FontProperties(family=font_stack[0]), fallback_to_default=False)
            if pf and Path(pf).exists() and "lastresort" not in pf.lower():
                primary_charmap = set(FT2Font(pf).get_charmap().keys())
        except Exception:
            pass
    return {"preset": preset, "spec": spec, "font_stack": font_stack, "cjk_font_available": bool(chosen_cjk), "primary_cjk_font": chosen_cjk[0] if chosen_cjk else None, "_primary_charmap": primary_charmap}


def despine(ax: Any, top: bool = True, right: bool = True) -> None:
    if top and "top" in ax.spines:
        ax.spines["top"].set_visible(False)
    if right and "right" in ax.spines:
        ax.spines["right"].set_visible(False)


def add_panel_label(ax: Any, label: str, spec: Dict[str, Any]) -> None:
    ax.text(-0.14, 1.04, str(label), transform=ax.transAxes, fontsize=spec["panel_label_pt"], fontweight="bold", va="bottom", ha="left", color="#1A1A1A")


def add_significance_bracket(ax: Any, x1: float, x2: float, y: float, h: float, text: str, fontsize: float = 6.5) -> None:
    ax.plot([x1, x1, x2, x2], [y, y + h, y + h, y], lw=0.75, c="#333333", clip_on=False)
    ax.text(0.5 * (x1 + x2), y + h * 1.15, text, ha="center", va="bottom", fontsize=fontsize, color="#1A1A1A", clip_on=False)


def audit_figure_glyphs(fig: Any, font_stack: Sequence[str], mpl_warnings: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    from matplotlib import font_manager  # type: ignore
    from matplotlib.ft2font import FT2Font  # type: ignore
    from matplotlib.text import Text  # type: ignore

    resolved_fonts, resolved_files, lastresort = [], [], False
    for fname in font_stack:
        try:
            fpath = font_manager.findfont(font_manager.FontProperties(family=fname), fallback_to_default=False)
            if not fpath or not Path(fpath).exists():
                continue
            if "lastresort" in fpath.lower():
                lastresort = True
                continue
            if fpath not in resolved_files:
                resolved_files.append(str(fpath))
                resolved_fonts.append((str(fpath), FT2Font(fpath)))
        except Exception:
            continue
    primary_ft = resolved_fonts[0][1] if resolved_fonts else None

    def _has_glyph(ft: Any, cp: int) -> bool:
        try:
            return int(ft.get_char_index(cp)) > 0
        except Exception:
            return cp in ft.get_charmap()

    missing, seen_cp, min_fs = [], set(), float("inf")
    for artist in fig.findobj(Text):
        if not artist.get_visible():
            continue
        txt = artist.get_text()
        if not txt or not txt.strip():
            continue
        min_fs = min(min_fs, float(artist.get_fontsize()))
        for ch in _MATH_SEG_RE.sub("", txt):
            if ch.isspace() or ord(ch) < 32:
                continue
            cp = ord(ch)
            in_any = any(_has_glyph(ft, cp) for _, ft in resolved_fonts)
            in_prim = _has_glyph(primary_ft, cp) if primary_ft is not None else False
            risky = (not in_prim) and ((0x2070 <= cp <= 0x209F) or cp in (0x00B2, 0x00B3, 0x00B9) or cp > 0x2E7F)
            if (not in_any or risky) and cp not in seen_cp:
                seen_cp.add(cp)
                missing.append({"char": ch, "codepoint": f"U+{cp:04X}", "in_primary_font": in_prim, "in_fallback_stack": in_any, "sample_text": txt[:60]})

    gwarns = [str(w) for w in (mpl_warnings or []) if "glyph" in str(w).lower() and "missing" in str(w).lower()]
    return {
        "resolved_font_files": resolved_files[:4], "missing_glyphs": missing, "missing_glyph_count": len(missing),
        "matplotlib_glyph_warnings": gwarns[:20], "lastresort_font_detected": lastresort,
        "min_rendered_font_pt": None if math.isinf(min_fs) else round(min_fs, 2),
        "status": "fail" if (missing or gwarns or lastresort) else "pass",
    }


def audit_figure_layout(fig: Any) -> Dict[str, Any]:
    from matplotlib.text import Text  # type: ignore

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fig_bbox = fig.get_window_extent(renderer=renderer)
    dpi = float(fig.dpi)
    off_ids, active_xtick = set(), {}
    for ax in fig.get_axes():
        if not ax.get_visible():
            continue
        xlo, xhi = sorted(ax.get_xlim())
        ylo, yhi = sorted(ax.get_ylim())
        for t in list(ax.xaxis.majorTicks) + list(ax.xaxis.minorTicks):
            loc = float(t.get_loc())
            if xlo - 1e-6 <= loc <= xhi + 1e-6:
                active_xtick[id(t.label1)] = active_xtick[id(t.label2)] = (ax, loc)
            else:
                off_ids.update((id(t.label1), id(t.label2)))
        for t in list(ax.yaxis.majorTicks) + list(ax.yaxis.minorTicks):
            loc = float(t.get_loc())
            if not (ylo - 1e-6 <= loc <= yhi + 1e-6):
                off_ids.update((id(t.label1), id(t.label2)))

    def _rot_clear(a1: Any, a2: Any) -> bool:
        i1, i2 = active_xtick.get(id(a1)), active_xtick.get(id(a2))
        if not i1 or not i2 or i1[0] is not i2[0]:
            return False
        r1, r2 = abs(float(a1.get_rotation()) % 180.0), abs(float(a2.get_rotation()) % 180.0)
        if r1 < 15.0 or r2 < 15.0 or abs(r1 - r2) > 5.0:
            return False
        dx = abs(float(i1[0].transData.transform((i1[1], 0.0))[0]) - float(i1[0].transData.transform((i2[1], 0.0))[0]))
        return dx * math.sin(math.radians(r1)) >= max(float(a1.get_fontsize()), float(a2.get_fontsize())) * (dpi / 72.0) * 0.85

    boxes, clipped, overlaps = [], [], []
    for artist in fig.findobj(Text):
        if not artist.get_visible() or id(artist) in off_ids:
            continue
        txt = artist.get_text().strip()
        if not txt:
            continue
        try:
            bb = artist.get_window_extent(renderer=renderer)
        except Exception:
            continue
        if bb.width <= 0 or bb.height <= 0:
            continue
        if bb.x0 < fig_bbox.x0 - 3.0 or bb.x1 > fig_bbox.x1 + 3.0 or bb.y0 < fig_bbox.y0 - 3.0 or bb.y1 > fig_bbox.y1 + 3.0:
            clipped.append({"text": txt[:50], "bbox": [round(bb.x0, 1), round(bb.y0, 1), round(bb.x1, 1), round(bb.y1, 1)]})
        boxes.append((txt[:40], bb, artist))

    for i in range(len(boxes)):
        t1, b1, a1 = boxes[i]
        ar1 = b1.width * b1.height
        for j in range(i + 1, len(boxes)):
            t2, b2, a2 = boxes[j]
            if _rot_clear(a1, a2):
                continue
            ix0, iy0, ix1, iy1 = max(b1.x0, b2.x0), max(b1.y0, b2.y0), min(b1.x1, b2.x1), min(b1.y1, b2.y1)
            if ix1 > ix0 and iy1 > iy0:
                rat = ((ix1 - ix0) * (iy1 - iy0)) / max(1e-6, min(ar1, b2.width * b2.height))
                if rat >= 0.18:
                    overlaps.append({"text_a": t1, "text_b": t2, "overlap_ratio": round(rat, 3)})

    return {"status": "warn" if (clipped or overlaps) else "pass", "text_elements_checked": len(boxes), "clipped_texts": clipped[:20], "overlapping_pairs": overlaps[:20]}


def hex_to_srgb(hex_color: str) -> Tuple[float, float, float]:
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) < 6:
        raise ValueError(f"Invalid hex color: {hex_color}")
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def rgb_to_lab(srgb: Tuple[float, float, float]) -> Tuple[float, float, float]:
    r, g, b = (srgb_to_linear(c) for c in srgb)
    x = (r * 0.4124564 + g * 0.3575761 + b * 0.1804375) / 0.95047
    y = r * 0.2126729 + g * 0.7151522 + b * 0.0721750
    z = (r * 0.0193339 + g * 0.1191920 + b * 0.9503041) / 1.08883
    f = lambda t: t ** (1.0 / 3.0) if t > 0.008856 else (7.787 * t + 16.0 / 116.0)
    fx, fy, fz = f(x), f(y), f(z)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def ciede2000(lab1: Tuple[float, float, float], lab2: Tuple[float, float, float]) -> float:
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    avg_L = 0.5 * (L1 + L2)
    avg_C = 0.5 * (math.hypot(a1, b1) + math.hypot(a2, b2))
    G = 0.5 * (1.0 - math.sqrt((avg_C ** 7) / (avg_C ** 7 + 25.0 ** 7))) if avg_C > 0 else 0.0
    a1p, a2p = a1 * (1.0 + G), a2 * (1.0 + G)
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    avg_Cp = 0.5 * (C1p + C2p)

    def hp(ap: float, b: float) -> float:
        if ap == 0.0 and b == 0.0:
            return 0.0
        ang = math.degrees(math.atan2(b, ap))
        return ang + 360.0 if ang < 0.0 else ang

    h1p, h2p = hp(a1p, b1), hp(a2p, b2)
    dLp, dCp = L2 - L1, C2p - C1p
    if C1p * C2p == 0.0:
        dhp, avg_hp = 0.0, h1p + h2p
    else:
        diff = h2p - h1p
        dhp = diff if abs(diff) <= 180.0 else (diff - 360.0 if diff > 180.0 else diff + 360.0)
        avg_hp = 0.5 * (h1p + h2p) if abs(h1p - h2p) <= 180.0 else (0.5 * (h1p + h2p + 360.0) if (h1p + h2p) < 360.0 else 0.5 * (h1p + h2p - 360.0))
    dHp = 2.0 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2.0))
    T = 1.0 - 0.17 * math.cos(math.radians(avg_hp - 30.0)) + 0.24 * math.cos(math.radians(2.0 * avg_hp)) + 0.32 * math.cos(math.radians(3.0 * avg_hp + 6.0)) - 0.20 * math.cos(math.radians(4.0 * avg_hp - 63.0))
    SL = 1.0 + (0.015 * ((avg_L - 50.0) ** 2)) / math.sqrt(20.0 + ((avg_L - 50.0) ** 2))
    SC, SH = 1.0 + 0.045 * avg_Cp, 1.0 + 0.015 * avg_Cp * T
    d_theta = 30.0 * math.exp(-(((avg_hp - 275.0) / 25.0) ** 2))
    RC = 2.0 * math.sqrt((avg_Cp ** 7) / (avg_Cp ** 7 + 25.0 ** 7)) if avg_Cp > 0 else 0.0
    RT = -math.sin(math.radians(2.0 * d_theta)) * RC
    return math.sqrt((dLp / SL) ** 2 + (dCp / SC) ** 2 + (dHp / SH) ** 2 + RT * (dCp / SC) * (dHp / SH))


def simulate_cvd(srgb: Tuple[float, float, float], mode: str) -> Tuple[float, float, float]:
    mat = CVD_MATRICES[mode]
    lin = tuple(srgb_to_linear(c) for c in srgb)
    return tuple(linear_to_srgb(mat[r][0] * lin[0] + mat[r][1] * lin[1] + mat[r][2] * lin[2]) for r in range(3))


def wcag_contrast(c1: Tuple[float, float, float], c2: Tuple[float, float, float]) -> float:
    lum = lambda rgb: 0.2126 * srgb_to_linear(rgb[0]) + 0.7152 * srgb_to_linear(rgb[1]) + 0.0722 * srgb_to_linear(rgb[2])
    l1, l2 = lum(c1), lum(c2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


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
    clean = [c for c in colors if isinstance(c, str) and c.startswith("#")]
    bg_rgb = hex_to_srgb(background)
    n = len(clean)
    if n == 0:
        return {"status": "pass", "n_colors": 0}
    rgbs = [hex_to_srgb(c) for c in clean]
    labs = [rgb_to_lab(rgb) for rgb in rgbs]
    bg_c = [{"color": clean[i], "contrast_vs_bg": round(wcag_contrast(rgbs[i], bg_rgb), 2)} for i in range(n)]
    low_bg = [x for x in bg_c if x["contrast_vs_bg"] < min_bg_contrast]
    if n == 1:
        return {"status": "warn" if low_bg else "pass", "n_colors": 1, "background": background, "bg_contrasts": bg_c}

    red_m = bool(markers and len(set(str(m) for m in markers[:n])) >= n)
    red_s = bool(linestyles and len(set(str(s) for s in linestyles[:n])) >= n)
    has_red = red_m or red_s

    def _min_de(ll: List[Tuple[float, float, float]]) -> Tuple[float, Tuple[int, int]]:
        best, pair = float("inf"), (0, 1)
        for i in range(len(ll)):
            for j in range(i + 1, len(ll)):
                d = ciede2000(ll[i], ll[j])
                if d < best:
                    best, pair = d, (i, j)
        return best, pair

    norm_min, norm_pair = _min_de(labs)
    cvd_sum, warns = {}, []
    for mode in ("deuteranopia", "protanopia", "tritanopia"):
        mde, pr = _min_de([rgb_to_lab(simulate_cvd(rgb, mode)) for rgb in rgbs])
        c_pass = mde >= min_de00_threshold
        cvd_sum[mode] = {"min_delta_e2000": round(mde, 2), "closest_pair": [clean[pr[0]], clean[pr[1]]], "color_only_pass": c_pass, "effective_pass_with_redundancy": c_pass or has_red}
        if not c_pass:
            warns.append(f"{mode}: DeltaE00={mde:.1f}")

    min_dL, g_pair = float("inf"), (0, 1)
    for i in range(n):
        for j in range(i + 1, n):
            dL = abs(labs[i][0] - labs[j][0])
            if dL < min_dL:
                min_dL, g_pair = dL, (i, j)
    g_pass = min_dL >= min_gray_dL_threshold
    if not g_pass:
        warns.append(f"grayscale: DeltaL*={min_dL:.1f}")
    for x in low_bg:
        warns.append(f"low_bg_contrast: {x['color']}")

    hard_fail = (norm_min < min_de00_threshold) or (not has_red and any(not v["color_only_pass"] for v in cvd_sum.values()))
    return {
        "status": "fail" if hard_fail else ("warn" if warns else "pass"), "n_colors": n, "colors": clean, "background": background,
        "normal_min_delta_e2000": round(norm_min, 2), "normal_closest_pair": [clean[norm_pair[0]], clean[norm_pair[1]]],
        "cvd": cvd_sum, "grayscale": {"min_delta_L_star": round(min_dL, 2), "closest_pair": [clean[g_pair[0]], clean[g_pair[1]]], "color_only_pass": g_pass, "effective_pass_with_redundancy": g_pass or has_red},
        "bg_contrasts": bg_c, "redundant_channels": {"distinct_markers": red_m, "distinct_linestyles": red_s, "any_redundant": has_red}, "warnings": warns,
    }
