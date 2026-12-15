#!/usr/bin/env python3
"""Publication-grade Matplotlib styling, journal sizing, CJK glyph auditing, and bbox overlap detection."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REF_DIR = Path(__file__).resolve().parent.parent / "references"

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
) -> Dict[str, Any]:
    """Apply journal typography, vector font embedding, and CJK-safe font stack."""
    import matplotlib as mpl  # type: ignore
    from matplotlib import font_manager  # type: ignore

    spec = load_journal_spec(preset)
    available = {f.name for f in font_manager.fontManager.ttflist}

    chosen_cjk = [f for f in CJK_FONT_PRIORITY if f in available]
    chosen_latin = [f for f in LATIN_FONT_PRIORITY if f in available]
    if not chosen_cjk:
        chosen_cjk = sorted(
            n for n in available if any(tok in n.lower() for tok in ("cjk", "han", "hei", "yahei", "wqy", "noto sans sc"))
        )[:3]

    if language == "zh" and chosen_cjk:
        font_stack = chosen_cjk[:2] + chosen_latin[:2] + ["DejaVu Sans"]
    else:
        font_stack = chosen_latin[:2] + chosen_cjk[:1] + ["DejaVu Sans"]
    font_stack = list(dict.fromkeys(font_stack))

    mpl.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": font_stack,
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

    return {
        "preset": preset,
        "spec": spec,
        "font_stack": font_stack,
        "cjk_font_available": bool(chosen_cjk),
        "primary_cjk_font": chosen_cjk[0] if chosen_cjk else None,
    }


def despine(ax: Any, top: bool = True, right: bool = True) -> None:
    if top and "top" in ax.spines:
        ax.spines["top"].set_visible(False)
    if right and "right" in ax.spines:
        ax.spines["right"].set_visible(False)


def add_panel_label(ax: Any, label: str, spec: Dict[str, Any]) -> None:
    ax.text(
        -0.14,
        1.08,
        str(label),
        transform=ax.transAxes,
        fontsize=spec["panel_label_pt"],
        fontweight="bold",
        va="top",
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


def audit_figure_glyphs(fig: Any, font_stack: Sequence[str]) -> Dict[str, Any]:
    """Verify every non-whitespace character in rendered Matplotlib Text artists exists in resolved font cmaps."""
    from matplotlib import font_manager  # type: ignore
    from matplotlib.ft2font import FT2Font  # type: ignore
    from matplotlib.text import Text  # type: ignore

    # Collect union of supported codepoints across the active sans-serif fallback stack
    charmap_union = set()
    resolved_files: List[str] = []
    for fname in font_stack:
        try:
            prop = font_manager.FontProperties(family=fname)
            fpath = font_manager.findfont(prop, fallback_to_default=False)
            if fpath and Path(fpath).exists():
                resolved_files.append(str(fpath))
                ft = FT2Font(fpath)
                charmap_union.update(ft.get_charmap().keys())
        except Exception:
            continue

    # Always include default DejaVu Sans fallback
    try:
        def_path = font_manager.findfont(font_manager.FontProperties(family="DejaVu Sans"))
        if def_path and Path(def_path).exists():
            charmap_union.update(FT2Font(def_path).get_charmap().keys())
    except Exception:
        pass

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
        # Skip raw mathtext expressions parsed separately by Matplotlib TeX engine
        clean_txt = txt
        if clean_txt.count("$") >= 2:
            continue
        for ch in clean_txt:
            if ch.isspace() or ord(ch) < 32:
                continue
            cp = ord(ch)
            if cp not in charmap_union and cp not in seen_missing:
                seen_missing.add(cp)
                missing.append({"char": ch, "codepoint": f"U+{cp:04X}", "sample_text": txt[:60]})

    return {
        "resolved_font_files": resolved_files[:4],
        "missing_glyphs": missing,
        "missing_glyph_count": len(missing),
        "min_rendered_font_pt": None if math.isinf(min_fontsize_pt) else round(min_fontsize_pt, 2),
        "status": "fail" if missing else "pass",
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
