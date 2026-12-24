#!/usr/bin/env python3
"""Publication-grade Matplotlib styling, journal sizing, CJK glyph auditing, and bbox overlap detection."""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

REF_DIR = Path(__file__).resolve().parent.parent / "references"

SUBSCRIPT_MAP = str.maketrans(
    "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ",
    "0123456789+-=()aehijklmnoprstuvx",
)
SUPERSCRIPT_MAP = str.maketrans(
    "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ",
    "0123456789+-=()ni",
)
_SUB_RUN_RE = re.compile(r"[₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ]+")
_SUP_RUN_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ]+")
_MATH_SEG_RE = re.compile(r"(\$[^$]+\$)")
_ASTRO_SUB_RE = re.compile(r"\b([MLR])([⊙☉⊕♁])")

# Rare astronomy/physics symbols frequently missing in Arial/CJK TrueType fonts -> crisp upright MathTeX
ALWAYS_MATHTEX_SYMBOLS = {
    "⊙": r"$\odot$",
    "☉": r"$\odot$",
    "⊕": r"$\oplus$",
    "♁": r"$\oplus$",
    "⊗": r"$\otimes$",
    "ℏ": r"$\hbar$",
    "ℓ": r"$\ell$",
    "∝": r"$\propto$",
    "∓": r"$\mp$",
    "∇": r"$\nabla$",
    "∂": r"$\partial$",
}

# Fallback MathTeX map used whenever the primary active TrueType font lacks a symbol glyph
PRIMARY_FALLBACK_SYMBOLS = {
    "·": r"$\cdot$",
    "⋅": r"$\cdot$",
    "±": r"$\pm$",
    "×": r"$\times$",
    "÷": r"$\div$",
    "≤": r"$\leq$",
    "≥": r"$\geq$",
    "≈": r"$\approx$",
    "≠": r"$\neq$",
    "∞": r"$\infty$",
    "°": r"$^\circ$",
    "′": r"$^\prime$",
    "″": r"$^{\prime\prime}$",
    "→": r"$\rightarrow$",
    "←": r"$\leftarrow$",
    "↔": r"$\leftrightarrow$",
    "Å": r"$\mathrm{\AA}$",
    "Å": r"$\mathrm{\AA}$",
    "α": r"$\alpha$",
    "β": r"$\beta$",
    "γ": r"$\gamma$",
    "δ": r"$\delta$",
    "ε": r"$\varepsilon$",
    "ζ": r"$\zeta$",
    "η": r"$\eta$",
    "θ": r"$\theta$",
    "κ": r"$\kappa$",
    "λ": r"$\lambda$",
    "μ": r"$\mu$",
    "µ": r"$\mu$",
    "ν": r"$\nu$",
    "ξ": r"$\xi$",
    "π": r"$\pi$",
    "ρ": r"$\rho$",
    "σ": r"$\sigma$",
    "τ": r"$\tau$",
    "φ": r"$\varphi$",
    "ϕ": r"$\phi$",
    "χ": r"$\chi$",
    "ψ": r"$\psi$",
    "ω": r"$\omega$",
    "Γ": r"$\Gamma$",
    "Δ": r"$\Delta$",
    "Θ": r"$\Theta$",
    "Λ": r"$\Lambda$",
    "Ξ": r"$\Xi$",
    "Π": r"$\Pi$",
    "Σ": r"$\Sigma$",
    "Φ": r"$\Phi$",
    "Ψ": r"$\Psi$",
    "Ω": r"$\Omega$",
}


def contains_cjk_text(obj: Any) -> bool:
    """Recursively detect whether any string value contains CJK / fullwidth East Asian characters."""
    if obj is None:
        return False
    if isinstance(obj, str):
        for ch in obj:
            cp = ord(ch)
            if (0x3400 <= cp <= 0x9FFF) or (0xF900 <= cp <= 0xFAFF) or (0x3000 <= cp <= 0x30FF) or (0xFF00 <= cp <= 0xFFEF):
                return True
        return False
    if isinstance(obj, dict):
        return any(contains_cjk_text(v) for v in obj.values())
    if isinstance(obj, (list, tuple, set)):
        return any(contains_cjk_text(v) for v in obj)
    return False


def ensure_writable_mplconfigdir() -> str:
    """Ensure MPLCONFIGDIR points to a writable directory to avoid sandbox [WinError 5] cache warnings."""
    cur = os.environ.get("MPLCONFIGDIR")
    if cur:
        try:
            Path(cur).mkdir(parents=True, exist_ok=True)
            probe = Path(cur) / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return cur
        except OSError:
            pass
    # Probe all default Matplotlib config/cache locations across Windows (%LOCALAPPDATA%/matplotlib) & POSIX (~/.matplotlib)
    candidates = [Path.home() / ".matplotlib"]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "matplotlib")
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME")
    if xdg_cfg:
        candidates.append(Path(xdg_cfg) / "matplotlib")
    all_ok = True
    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError:
            all_ok = False
            break
    if all_ok:
        return str(candidates[0])
    fallback = Path(tempfile.gettempdir()) / "sci_data_viz_mplconfig"
    fallback.mkdir(parents=True, exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(fallback)
    os.environ["XDG_CACHE_HOME"] = str(fallback)
    return str(fallback)


def normalize_mpl_text(text: Any, primary_charmap: Optional[Set[int]] = None) -> str:
    """Convert Unicode chemical/math sub/superscripts into crisp Matplotlib upright MathTeX.

    Prevents missing-glyph tofu boxes (e.g., CO₂, mA·cm⁻² in CJK fonts that lack U+2082/U+207B)
    while leaving existing $...$ mathtext expressions untouched.
    """
    s = str(text)
    if not s:
        return s

    def _transform_plain(seg: str) -> str:
        # 1. Astronomical solar/earth subscripted units (e.g. M⊙ -> M$_{\odot}$, R⊕ -> R$_{\oplus}$)
        seg = _ASTRO_SUB_RE.sub(
            lambda m: f"{m.group(1)}$_{{\\odot}}$" if m.group(2) in ("⊙", "☉") else f"{m.group(1)}$_{{\\oplus}}$",
            seg,
        )
        # 2. Always convert Unicode sub/superscript runs to MathTeX so PNG and Type42 PDF never fall back to LastResort
        seg = _SUB_RUN_RE.sub(lambda m: "$_{" + m.group(0).translate(SUBSCRIPT_MAP) + "}$", seg)
        seg = _SUP_RUN_RE.sub(lambda m: "$^{" + m.group(0).translate(SUPERSCRIPT_MAP) + "}$", seg)
        # 3. Convert rare astronomy/physics symbols + any Greek/math symbol absent from primary active font
        out_chars: List[str] = []
        for part in _MATH_SEG_RE.split(seg):
            if part.startswith("$") and part.endswith("$"):
                out_chars.append(part)
            else:
                for ch in part:
                    if ch in ALWAYS_MATHTEX_SYMBOLS:
                        out_chars.append(ALWAYS_MATHTEX_SYMBOLS[ch])
                    elif primary_charmap is not None and ch in PRIMARY_FALLBACK_SYMBOLS and ord(ch) not in primary_charmap:
                        if ch == "Å" and ord("Å") in primary_charmap:
                            out_chars.append("Å")
                        else:
                            out_chars.append(PRIMARY_FALLBACK_SYMBOLS[ch])
                    else:
                        out_chars.append(ch)
        return "".join(out_chars)

    pieces = _MATH_SEG_RE.split(s)
    out = []
    for piece in pieces:
        if piece.startswith("$") and piece.endswith("$"):
            out.append(piece)
        else:
            out.append(_transform_plain(piece))
    return "".join(out)

CJK_FONT_PRIORITY = (
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Hiragino Sans GB",
    "Droid Sans Fallback",
)

LATIN_FONT_PRIORITY = (
    "Arial",
    "Helvetica",
    "Liberation Sans",
    "DejaVu Sans",
)


def load_journal_spec(preset: str = "nature_double") -> Dict[str, Any]:
    specs = json.loads((REF_DIR / "journal_specs.json").read_text(encoding="utf-8"))["presets"]
    return dict(specs.get(preset, specs["nature_double"]))


def load_palettes() -> Dict[str, Any]:
    return json.loads((REF_DIR / "palettes.json").read_text(encoding="utf-8"))


def mm_to_inches(mm: float) -> float:
    return float(mm) / 25.4


def format_axis_label(name: str, unit: Optional[str] = None, language: str = "en") -> str:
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
    if p < 1e-3:
        return f"p = {p:.4f}"
    return f"p = {p:.3f}"


def configure_matplotlib(
    preset: str = "nature_double",
    language: str = "en",
    contains_cjk: bool = False,
) -> Dict[str, Any]:
    """Apply journal typography, vector font embedding, and text-driven CJK-safe font stack."""
    ensure_writable_mplconfigdir()
    import matplotlib as mpl  # type: ignore
    from matplotlib import font_manager  # type: ignore
    from matplotlib.ft2font import FT2Font  # type: ignore

    spec = load_journal_spec(preset)
    available = {f.name for f in font_manager.fontManager.ttflist if "lastresort" not in f.fname.lower()}

    chosen_cjk = [f for f in CJK_FONT_PRIORITY if f in available]
    chosen_latin = [f for f in LATIN_FONT_PRIORITY if f in available]
    if not chosen_cjk:
        chosen_cjk = sorted(
            n for n in available if any(tok in n.lower() for tok in ("cjk", "han", "hei", "yahei", "wqy", "noto sans sc"))
        )[:3]

    # Text-driven CJK promotion: even when language=='en', promote CJK font if rendered labels contain CJK glyphs
    if (language == "zh" or contains_cjk) and chosen_cjk:
        font_stack = chosen_cjk[:2] + chosen_latin[:2] + ["DejaVu Sans"]
    else:
        font_stack = chosen_latin[:2] + chosen_cjk[:1] + ["DejaVu Sans"]
    font_stack = list(dict.fromkeys(font_stack))

    mpl.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": font_stack,
            "mathtext.fontset": "dejavusans",
            "mathtext.default": "regular",
            "axes.unicode_minus": False,
            "font.size": spec["body_font_pt"],
            "axes.titlesize": spec["title_pt"],
            "axes.labelsize": spec["axis_label_pt"],
            "xtick.labelsize": max(spec["min_font_pt"], spec["body_font_pt"] - 0.5),
            "ytick.labelsize": max(spec["min_font_pt"], spec["body_font_pt"] - 0.5),
            "legend.fontsize": max(spec["min_font_pt"], spec["body_font_pt"] - 0.5),
            "legend.title_fontsize": spec["body_font_pt"],
            "axes.linewidth": spec["axis_spine_pt"],
            "lines.linewidth": spec["data_line_pt"],
            "xtick.major.width": spec["axis_spine_pt"],
            "ytick.major.width": spec["axis_spine_pt"],
            "xtick.major.size": 3.2,
            "ytick.major.size": 3.2,
            "axes.edgecolor": "#333333",
            "axes.labelcolor": "#1A1A1A",
            "text.color": "#1A1A1A",
            "xtick.color": "#1A1A1A",
            "ytick.color": "#1A1A1A",
            "figure.facecolor": "#FFFFFF",
            "axes.facecolor": "#FFFFFF",
            "savefig.facecolor": "#FFFFFF",
            "savefig.dpi": spec["dpi"],
            "pdf.fonttype": spec["font_embedding"]["pdf_fonttype"],
            "ps.fonttype": spec["font_embedding"]["ps_fonttype"],
            "svg.fonttype": spec["font_embedding"]["svg_fonttype"],
            "grid.color": "#D9D9D9",
            "grid.linewidth": 0.5,
            "grid.alpha": 0.6,
        }
    )

    primary_charmap: Set[int] = set()
    if font_stack:
        try:
            pf = font_manager.findfont(font_manager.FontProperties(family=font_stack[0]), fallback_to_default=False)
            if pf and Path(pf).exists() and "lastresort" not in pf.lower():
                primary_charmap = set(FT2Font(pf).get_charmap().keys())
        except Exception:
            pass

    return {
        "preset": preset,
        "spec": spec,
        "font_stack": font_stack,
        "cjk_font_available": bool(chosen_cjk),
        "primary_cjk_font": chosen_cjk[0] if chosen_cjk else None,
        "_primary_charmap": primary_charmap,
    }


def despine(ax: Any, top: bool = True, right: bool = True) -> None:
    if top and "top" in ax.spines:
        ax.spines["top"].set_visible(False)
    if right and "right" in ax.spines:
        ax.spines["right"].set_visible(False)


def add_panel_label(ax: Any, label: str, spec: Dict[str, Any]) -> None:
    ax.text(
        -0.14,
        1.04,
        str(label),
        transform=ax.transAxes,
        fontsize=spec["panel_label_pt"],
        fontweight="bold",
        va="bottom",
        ha="left",
        color="#1A1A1A",
    )


def add_significance_bracket(
    ax: Any,
    x1: float,
    x2: float,
    y: float,
    h: float,
    text: str,
    fontsize: float = 6.5,
) -> None:
    ax.plot([x1, x1, x2, x2], [y, y + h, y + h, y], lw=0.75, c="#333333", clip_on=False)
    ax.text(
        0.5 * (x1 + x2),
        y + h * 1.15,
        text,
        ha="center",
        va="bottom",
        fontsize=fontsize,
        color="#1A1A1A",
        clip_on=False,
    )


def audit_figure_glyphs(
    fig: Any,
    font_stack: Sequence[str],
    mpl_warnings: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Strictly verify every non-mathtext rendered character against primary/fallback TrueType fonts.

    Never false-passes tofu boxes: flags missing codepoints in font_stack, Unicode sub/superscripts
    or CJK characters missing from the primary font (which trigger LastResort fallback in PDF/PNG),
    and any Matplotlib 'Glyph ... missing' runtime warnings captured during draw/savefig.
    """
    from matplotlib import font_manager  # type: ignore
    from matplotlib.ft2font import FT2Font  # type: ignore
    from matplotlib.text import Text  # type: ignore

    resolved_fonts: List[Tuple[str, Any]] = []
    resolved_files: List[str] = []
    lastresort_detected = False

    for fname in font_stack:
        try:
            prop = font_manager.FontProperties(family=fname)
            fpath = font_manager.findfont(prop, fallback_to_default=False)
            if not fpath or not Path(fpath).exists():
                continue
            if "lastresort" in fpath.lower():
                lastresort_detected = True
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

    missing: List[Dict[str, Any]] = []
    seen_missing = set()
    min_fontsize_pt = float("inf")

    for artist in fig.findobj(Text):
        if not artist.get_visible():
            continue
        txt = artist.get_text()
        if not txt or not txt.strip():
            continue
        fs = float(artist.get_fontsize())
        if fs < min_fontsize_pt:
            min_fontsize_pt = fs
        # Strip only valid $...$ MathTeX spans (parsed by DejaVu Sans MathTeX); audit ALL surrounding text!
        plain_txt = _MATH_SEG_RE.sub("", txt)
        for ch in plain_txt:
            if ch.isspace() or ord(ch) < 32:
                continue
            cp = ord(ch)
            in_any = any(_has_glyph(ft, cp) for _, ft in resolved_fonts)
            in_primary = _has_glyph(primary_ft, cp) if primary_ft is not None else False
            # Sub/superscripts (U+2070..U+209F, U+00B2/B3/B9) or non-ASCII missing from primary font risk PDF LastResort tofu!
            risky_primary_miss = (not in_primary) and (
                (0x2070 <= cp <= 0x209F)
                or cp in (0x00B2, 0x00B3, 0x00B9)
                or (cp > 0x2E7F)
            )
            if (not in_any or risky_primary_miss) and cp not in seen_missing:
                seen_missing.add(cp)
                missing.append(
                    {
                        "char": ch,
                        "codepoint": f"U+{cp:04X}",
                        "in_primary_font": in_primary,
                        "in_fallback_stack": in_any,
                        "sample_text": txt[:60],
                    }
                )

    glyph_warns = [str(w) for w in (mpl_warnings or []) if "glyph" in str(w).lower() and "missing" in str(w).lower()]
    failed = bool(missing or glyph_warns or lastresort_detected)

    return {
        "resolved_font_files": resolved_files[:4],
        "missing_glyphs": missing,
        "missing_glyph_count": len(missing),
        "matplotlib_glyph_warnings": glyph_warns[:20],
        "lastresort_font_detected": lastresort_detected,
        "min_rendered_font_pt": None if math.isinf(min_fontsize_pt) else round(min_fontsize_pt, 2),
        "status": "fail" if failed else "pass",
    }


def audit_figure_layout(fig: Any) -> Dict[str, Any]:
    """Detect clipped text outside canvas and colliding text bounding boxes using actual renderer metrics."""
    from matplotlib.text import Text  # type: ignore

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fig_bbox = fig.get_window_extent(renderer=renderer)
    dpi = float(fig.dpi)

    # Identify Matplotlib's unrendered out-of-viewlim padding ticks & active rotated x-ticks by object id
    off_axis_tick_ids = set()
    active_xtick_info: Dict[int, Tuple[Any, float]] = {}  # id(label) -> (ax, loc)
    for ax in fig.get_axes():
        if not ax.get_visible():
            continue
        xlo, xhi = sorted(ax.get_xlim())
        ylo, yhi = sorted(ax.get_ylim())
        for tick in list(ax.xaxis.majorTicks) + list(ax.xaxis.minorTicks):
            loc = float(tick.get_loc())
            if not (xlo - 1e-6 <= loc <= xhi + 1e-6):
                off_axis_tick_ids.add(id(tick.label1))
                off_axis_tick_ids.add(id(tick.label2))
            else:
                active_xtick_info[id(tick.label1)] = (ax, loc)
                active_xtick_info[id(tick.label2)] = (ax, loc)
        for tick in list(ax.yaxis.majorTicks) + list(ax.yaxis.minorTicks):
            loc = float(tick.get_loc())
            if not (ylo - 1e-6 <= loc <= yhi + 1e-6):
                off_axis_tick_ids.add(id(tick.label1))
                off_axis_tick_ids.add(id(tick.label2))

    def _rotated_ticks_clear(a1: Any, a2: Any) -> bool:
        info1 = active_xtick_info.get(id(a1))
        info2 = active_xtick_info.get(id(a2))
        if not info1 or not info2 or info1[0] is not info2[0]:
            return False
        rot1 = abs(float(a1.get_rotation()) % 180.0)
        rot2 = abs(float(a2.get_rotation()) % 180.0)
        if rot1 < 15.0 or rot2 < 15.0 or abs(rot1 - rot2) > 5.0:
            return False
        ax = info1[0]
        p1 = ax.transData.transform((info1[1], 0.0))
        p2 = ax.transData.transform((info2[1], 0.0))
        dx = abs(float(p1[0]) - float(p2[0]))
        perp_spacing = dx * math.sin(math.radians(rot1))
        line_h_px = max(float(a1.get_fontsize()), float(a2.get_fontsize())) * (dpi / 72.0) * 0.85
        return perp_spacing >= line_h_px

    boxes: List[Tuple[str, Any, Any]] = []
    clipped: List[Dict[str, Any]] = []

    for artist in fig.findobj(Text):
        if not artist.get_visible():
            continue
        if id(artist) in off_axis_tick_ids:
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
        if (
            bb.x0 < fig_bbox.x0 - 3.0
            or bb.x1 > fig_bbox.x1 + 3.0
            or bb.y0 < fig_bbox.y0 - 3.0
            or bb.y1 > fig_bbox.y1 + 3.0
        ):
            clipped.append(
                {
                    "text": txt[:50],
                    "bbox": [round(bb.x0, 1), round(bb.y0, 1), round(bb.x1, 1), round(bb.y1, 1)],
                    "canvas": [round(fig_bbox.x0, 1), round(fig_bbox.y0, 1), round(fig_bbox.x1, 1), round(fig_bbox.y1, 1)],
                }
            )
        boxes.append((txt[:40], bb, artist))

    overlaps: List[Dict[str, Any]] = []
    for i in range(len(boxes)):
        t1, b1, a1 = boxes[i]
        area1 = b1.width * b1.height
        for j in range(i + 1, len(boxes)):
            t2, b2, a2 = boxes[j]
            if _rotated_ticks_clear(a1, a2):
                continue
            ix0 = max(b1.x0, b2.x0)
            iy0 = max(b1.y0, b2.y0)
            ix1 = min(b1.x1, b2.x1)
            iy1 = min(b1.y1, b2.y1)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            inter_area = (ix1 - ix0) * (iy1 - iy0)
            min_area = min(area1, b2.width * b2.height)
            ratio = inter_area / max(1e-6, min_area)
            if ratio >= 0.18:
                overlaps.append({"text_a": t1, "text_b": t2, "overlap_ratio": round(ratio, 3)})

    status = "warn" if (clipped or overlaps) else "pass"
    return {
        "status": status,
        "text_elements_checked": len(boxes),
        "clipped_texts": clipped[:20],
        "overlapping_pairs": overlaps[:20],
    }
