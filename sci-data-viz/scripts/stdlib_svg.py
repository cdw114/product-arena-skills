#!/usr/bin/env python3
"""Pure-Python stdlib SVG renderer fallback (zero external dependencies).

Used automatically when Matplotlib is unavailable in stripped-down Python environments.
Produces crisp, editable, standards-compliant SVG with CVD-safe colors, redundant
marker shapes, explicit axis labels/units, zero-baseline enforcement, and exact values.
"""

from __future__ import annotations

import html
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple


def _esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _nice_ticks(vmin: float, vmax: float, count: int = 5) -> List[float]:
    if math.isnan(vmin) or math.isnan(vmax):
        return [0.0, 1.0]
    if vmax <= vmin:
        return [vmin, vmin + 1.0]
    raw_step = (vmax - vmin) / max(1, count - 1)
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
    start = math.floor(vmin / step) * step
    ticks = []
    cur = start
    while cur <= vmax + step * 0.5 and len(ticks) < 12:
        if cur >= vmin - 1e-9:
            ticks.append(round(cur, 6))
        cur += step
    return ticks or [vmin, vmax]


def _draw_marker(cx: float, cy: float, shape: str, color: str, r: float = 3.2, opacity: float = 0.78) -> str:
    if shape == "s":
        return f'<rect x="{cx - r:.1f}" y="{cy - r:.1f}" width="{2*r:.1f}" height="{2*r:.1f}" fill="{color}" fill-opacity="{opacity}" stroke="#FFFFFF" stroke-width="0.5"/>'
    if shape == "^":
        pts = f"{cx:.1f},{cy - r*1.2:.1f} {cx - r*1.1:.1f},{cy + r:.1f} {cx + r*1.1:.1f},{cy + r:.1f}"
        return f'<polygon points="{pts}" fill="{color}" fill-opacity="{opacity}" stroke="#FFFFFF" stroke-width="0.5"/>'
    if shape == "D":
        pts = f"{cx:.1f},{cy - r*1.2:.1f} {cx + r*1.2:.1f},{cy:.1f} {cx:.1f},{cy + r*1.2:.1f} {cx - r*1.2:.1f},{cy:.1f}"
        return f'<polygon points="{pts}" fill="{color}" fill-opacity="{opacity}" stroke="#FFFFFF" stroke-width="0.5"/>'
    return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{color}" fill-opacity="{opacity}" stroke="#FFFFFF" stroke-width="0.5"/>'


def _heatmap_color(val: float) -> str:
    # RdBu_r diverging approximation centered at 0 in [-1, 1]
    v = max(-1.0, min(1.0, float(val)))
    if v >= 0:
        r = int(round(247 - v * (247 - 178)))
        g = int(round(247 - v * (247 - 24)))
        b = int(round(247 - v * (247 - 43)))
    else:
        a = -v
        r = int(round(247 - a * (247 - 33)))
        g = int(round(247 - a * (247 - 102)))
        b = int(round(247 - a * (247 - 172)))
    return f"#{r:02X}{g:02X}{b:02X}"


def render_svg_figure(
    svg_path: Path,
    width_mm: float,
    height_mm: float,
    title: str,
    nrows: int,
    ncols: int,
    panel_payloads: Sequence[Dict[str, Any]],
) -> None:
    """Render multi-panel vector SVG directly from prepared panel payloads."""
    # Scale mm to SVG user units (approx 4 px/mm -> ~100 dpi logical user space, physical width in mm)
    px_per_mm = 4.2
    W = round(width_mm * px_per_mm, 1)
    H = round(height_mm * px_per_mm, 1)
    top_title_h = 28.0 if title else 8.0
    cell_w = W / max(1, ncols)
    cell_h = (H - top_title_h) / max(1, nrows)

    parts: List[str] = [
        f'<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_mm}mm" height="{height_mm}mm" viewBox="0 0 {W} {H}">',
        f'<rect x="0" y="0" width="{W}" height="{H}" fill="#FFFFFF"/>',
        '<style>text { font-family: "DejaVu Sans", Arial, Helvetica, "Noto Sans CJK SC", sans-serif; fill: #1A1A1A; }</style>',
    ]
    if title:
        parts.append(
            f'<text x="{W/2:.1f}" y="19" text-anchor="middle" font-size="12" font-weight="bold">{_esc(title)}</text>'
        )

    for idx, payload in enumerate(panel_payloads):
        r_idx = idx // max(1, ncols)
        c_idx = idx % max(1, ncols)
        ox = c_idx * cell_w
        oy = top_title_h + r_idx * cell_h

        pad_l, pad_r, pad_t, pad_b = 54.0, 22.0, 28.0, 44.0
        px0 = ox + pad_l
        py0 = oy + pad_t
        pw = max(60.0, cell_w - pad_l - pad_r)
        ph = max(60.0, cell_h - pad_t - pad_b)

        pid = payload.get("panel_id", "")
        ctype = payload.get("chart_type", "")
        xlab = payload.get("x_label_rendered", "")
        ylab = payload.get("y_label_rendered", "")

        parts.append(
            f'<text x="{ox + 10:.1f}" y="{oy + 18:.1f}" font-size="13" font-weight="bold">{_esc(pid)}</text>'
        )

        # Panel content by chart type
        if ctype == "group_comparison":
            groups = payload.get("svg_groups") or []
            all_y = [v for g in groups for v in g["values"]]
            if all_y:
                ymin, ymax = min(all_y), max(all_y)
                span = max(1e-6, ymax - ymin)
                ymin -= 0.08 * span
                ymax += 0.16 * span
                # Axes
                parts.append(f'<line x1="{px0:.1f}" y1="{py0:.1f}" x2="{px0:.1f}" y2="{py0+ph:.1f}" stroke="#333333" stroke-width="1"/>')
                parts.append(f'<line x1="{px0:.1f}" y1="{py0+ph:.1f}" x2="{px0+pw:.1f}" y2="{py0+ph:.1f}" stroke="#333333" stroke-width="1"/>')
                for t in _nice_ticks(ymin, ymax, 5):
                    ty = py0 + ph - ((t - ymin) / (ymax - ymin)) * ph
                    if py0 <= ty <= py0 + ph:
                        parts.append(f'<line x1="{px0-3:.1f}" y1="{ty:.1f}" x2="{px0:.1f}" y2="{ty:.1f}" stroke="#333333" stroke-width="0.9"/>')
                        parts.append(f'<line x1="{px0:.1f}" y1="{ty:.1f}" x2="{px0+pw:.1f}" y2="{ty:.1f}" stroke="#E6E6E6" stroke-width="0.6"/>')
                        parts.append(f'<text x="{px0-6:.1f}" y="{ty+3:.1f}" text-anchor="end" font-size="8.5">{t:g}</text>')

                k = len(groups)
                for gi, g in enumerate(groups):
                    gx = px0 + (gi + 0.5) * (pw / max(1, k))
                    col = g["color"]
                    shp = g["marker"]
                    st = g["stats"]
                    # Box (Q25-Q75)
                    yq25 = py0 + ph - ((st["q25"] - ymin) / (ymax - ymin)) * ph
                    yq75 = py0 + ph - ((st["q75"] - ymin) / (ymax - ymin)) * ph
                    ymed = py0 + ph - ((st["median"] - ymin) / (ymax - ymin)) * ph
                    bw = min(34.0, (pw / max(1, k)) * 0.42)
                    parts.append(
                        f'<rect x="{gx-bw/2:.1f}" y="{yq75:.1f}" width="{bw:.1f}" height="{max(1.0, yq25-yq75):.1f}" fill="{col}" fill-opacity="0.22" stroke="{col}" stroke-width="1.2"/>'
                    )
                    parts.append(f'<line x1="{gx-bw/2:.1f}" y1="{ymed:.1f}" x2="{gx+bw/2:.1f}" y2="{ymed:.1f}" stroke="#1A1A1A" stroke-width="1.6"/>')
                    # Deterministic jitter points (cap at 120 drawn in SVG fallback for crispness)
                    vals = g["values"][:120]
                    for vi, v in enumerate(vals):
                        jit = (((vi * 37) % 19) / 18.0 - 0.5) * bw * 0.72
                        vy = py0 + ph - ((v - ymin) / (ymax - ymin)) * ph
                        parts.append(_draw_marker(gx + jit, vy, shp, col, r=2.3, opacity=0.72))
                    parts.append(
                        f'<text x="{gx:.1f}" y="{py0+ph+13:.1f}" text-anchor="middle" font-size="8.5">{_esc(g["name"])}</text>'
                    )
                    parts.append(
                        f'<text x="{gx:.1f}" y="{py0+ph+23:.1f}" text-anchor="middle" font-size="7.5" fill="#555555">(n={st["n"]})</text>'
                    )

        elif ctype in ("scatter_regression", "pca_biplot", "time_series"):
            pts = payload.get("svg_points") or []
            if pts:
                xs = [p["x"] for p in pts]
                ys = [p["y"] for p in pts]
                xmin, xmax = min(xs), max(xs)
                ymin, ymax = min(ys), max(ys)
                xspan = max(1e-6, xmax - xmin)
                yspan = max(1e-6, ymax - ymin)
                xmin -= 0.06 * xspan
                xmax += 0.06 * xspan
                ymin -= 0.08 * yspan
                ymax += 0.12 * yspan
                parts.append(f'<line x1="{px0:.1f}" y1="{py0:.1f}" x2="{px0:.1f}" y2="{py0+ph:.1f}" stroke="#333333" stroke-width="1"/>')
                parts.append(f'<line x1="{px0:.1f}" y1="{py0+ph:.1f}" x2="{px0+pw:.1f}" y2="{py0+ph:.1f}" stroke="#333333" stroke-width="1"/>')
                for t in _nice_ticks(xmin, xmax, 5):
                    tx = px0 + ((t - xmin) / (xmax - xmin)) * pw
                    if px0 <= tx <= px0 + pw:
                        parts.append(f'<line x1="{tx:.1f}" y1="{py0+ph:.1f}" x2="{tx:.1f}" y2="{py0+ph+3:.1f}" stroke="#333333" stroke-width="0.9"/>')
                        parts.append(f'<text x="{tx:.1f}" y="{py0+ph+13:.1f}" text-anchor="middle" font-size="8">{t:g}</text>')
                for t in _nice_ticks(ymin, ymax, 5):
                    ty = py0 + ph - ((t - ymin) / (ymax - ymin)) * ph
                    if py0 <= ty <= py0 + ph:
                        parts.append(f'<line x1="{px0-3:.1f}" y1="{ty:.1f}" x2="{px0:.1f}" y2="{ty:.1f}" stroke="#333333" stroke-width="0.9"/>')
                        parts.append(f'<line x1="{px0:.1f}" y1="{ty:.1f}" x2="{px0+pw:.1f}" y2="{ty:.1f}" stroke="#E6E6E6" stroke-width="0.6"/>')
                        parts.append(f'<text x="{px0-6:.1f}" y="{ty+3:.1f}" text-anchor="end" font-size="8">{t:g}</text>')
                # Connect lines for time_series (respecting gap breaks)
                if ctype == "time_series":
                    by_series: Dict[str, List[Dict[str, Any]]] = {}
                    for p in pts:
                        by_series.setdefault(p.get("group", "series"), []).append(p)
                    for sname, spts in by_series.items():
                        spts_sorted = sorted(spts, key=lambda d: d["x"])
                        # Detect gap breaks
                        diffs = [spts_sorted[i + 1]["x"] - spts_sorted[i]["x"] for i in range(len(spts_sorted) - 1) if spts_sorted[i + 1]["x"] > spts_sorted[i]["x"]]
                        med_d = sorted(diffs)[len(diffs) // 2] if diffs else 0.0
                        seg: List[str] = []
                        col = spts_sorted[0]["color"]
                        for i, p in enumerate(spts_sorted):
                            cx = px0 + ((p["x"] - xmin) / (xmax - xmin)) * pw
                            cy = py0 + ph - ((p["y"] - ymin) / (ymax - ymin)) * ph
                            if i > 0 and med_d > 0 and (p["x"] - spts_sorted[i - 1]["x"]) > 1.8 * med_d:
                                if len(seg) >= 2:
                                    parts.append(f'<polyline fill="none" stroke="{col}" stroke-width="1.5" points="{" ".join(seg)}"/>')
                                seg = []
                            seg.append(f"{cx:.1f},{cy:.1f}")
                        if len(seg) >= 2:
                            parts.append(f'<polyline fill="none" stroke="{col}" stroke-width="1.5" points="{" ".join(seg)}"/>')
                # Draw points
                for p in pts[:600]:
                    cx = px0 + ((p["x"] - xmin) / (xmax - xmin)) * pw
                    cy = py0 + ph - ((p["y"] - ymin) / (ymax - ymin)) * ph
                    parts.append(_draw_marker(cx, cy, p.get("marker", "o"), p.get("color", "#0072B2"), r=2.6, opacity=0.72))
                # Regression line(s) if present (prefer per-group OLS fits when available)
                grp_ols = payload.get("svg_group_ols")
                ols = payload.get("svg_ols")
                if grp_ols:
                    for item in grp_ols:
                        gols = item["ols"]
                        x0_d, x1_d = item["xmin"], item["xmax"]
                        y0_d = gols["slope"] * x0_d + gols["intercept"]
                        y1_d = gols["slope"] * x1_d + gols["intercept"]
                        lx0 = px0 + ((x0_d - xmin) / (xmax - xmin)) * pw
                        ly0 = py0 + ph - ((y0_d - ymin) / (ymax - ymin)) * ph
                        lx1 = px0 + ((x1_d - xmin) / (xmax - xmin)) * pw
                        ly1 = py0 + ph - ((y1_d - ymin) / (ymax - ymin)) * ph
                        parts.append(f'<line x1="{lx0:.1f}" y1="{ly0:.1f}" x2="{lx1:.1f}" y2="{ly1:.1f}" stroke="{item["color"]}" stroke-width="1.6"/>')
                elif ols:
                    x0_d, x1_d = min(xs), max(xs)
                    y0_d = ols["slope"] * x0_d + ols["intercept"]
                    y1_d = ols["slope"] * x1_d + ols["intercept"]
                    lx0 = px0 + ((x0_d - xmin) / (xmax - xmin)) * pw
                    ly0 = py0 + ph - ((y0_d - ymin) / (ymax - ymin)) * ph
                    lx1 = px0 + ((x1_d - xmin) / (xmax - xmin)) * pw
                    ly1 = py0 + ph - ((y1_d - ymin) / (ymax - ymin)) * ph
                    parts.append(f'<line x1="{lx0:.1f}" y1="{ly0:.1f}" x2="{lx1:.1f}" y2="{ly1:.1f}" stroke="#1A1A1A" stroke-width="1.6"/>')
                callout = payload.get("svg_callout")
                if callout:
                    parts.append(f'<text x="{px0+6:.1f}" y="{py0+12:.1f}" font-size="8">{_esc(callout)}</text>')

        elif ctype == "correlation_heatmap":
            cols = payload.get("svg_matrix_cols") or []
            mat = payload.get("svg_matrix") or []
            m = len(cols)
            if m > 0:
                side = min(pw, ph)
                cell = side / m
                hx0 = px0 + (pw - side) * 0.5
                hy0 = py0 + (ph - side) * 0.5
                for i in range(m):
                    for j in range(m):
                        val = mat[i][j]
                        if val is None or math.isnan(val):
                            continue
                        fill = _heatmap_color(val)
                        tc = "#FFFFFF" if abs(val) > 0.55 else "#1A1A1A"
                        parts.append(f'<rect x="{hx0 + j*cell:.1f}" y="{hy0 + i*cell:.1f}" width="{cell:.1f}" height="{cell:.1f}" fill="{fill}" stroke="#FFFFFF" stroke-width="0.5"/>')
                        if m <= 10:
                            parts.append(f'<text x="{hx0 + (j+0.5)*cell:.1f}" y="{hy0 + (i+0.5)*cell + 3:.1f}" text-anchor="middle" font-size="{max(6.5, min(8.5, cell*0.32)):.1f}" fill="{tc}">{val:.2f}</text>')
                    lbl = cols[i][:10]
                    parts.append(f'<text x="{hx0 - 4:.1f}" y="{hy0 + (i+0.5)*cell + 3:.1f}" text-anchor="end" font-size="7.2">{_esc(lbl)}</text>')
                    tx_c = hx0 + (i + 0.5) * cell
                    ty_c = hy0 + side + 8.0
                    parts.append(
                        f'<text x="{tx_c:.1f}" y="{ty_c:.1f}" text-anchor="end" font-size="6.8" transform="rotate(-40 {tx_c:.1f} {ty_c:.1f})">{_esc(lbl)}</text>'
                    )

        else:
            # Generic horizontal ranked dot / distribution bars (strict zero baseline)
            bars = payload.get("svg_bars") or []
            if bars:
                max_v = max((b["value"] for b in bars), default=1.0)
                min_v = min(0.0, min((b["value"] for b in bars), default=0.0))
                span = max(1e-6, max_v - min_v)
                parts.append(f'<line x1="{px0:.1f}" y1="{py0:.1f}" x2="{px0:.1f}" y2="{py0+ph:.1f}" stroke="#333333" stroke-width="1"/>')
                parts.append(f'<line x1="{px0:.1f}" y1="{py0+ph:.1f}" x2="{px0+pw:.1f}" y2="{py0+ph:.1f}" stroke="#333333" stroke-width="1"/>')
                k = len(bars)
                bw = pw / max(1, k)
                for bi, b in enumerate(bars):
                    bh = ((b["value"] - min_v) / span) * ph * 0.88
                    bx = px0 + bi * bw + bw * 0.12
                    by = py0 + ph - bh
                    parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{max(2.0, bw*0.76):.1f}" height="{max(1.0, bh):.1f}" fill="{b.get("color","#0072B2")}" fill-opacity="0.78"/>')

        # Axis labels
        if xlab:
            parts.append(f'<text x="{px0 + pw/2:.1f}" y="{oy + cell_h - 6:.1f}" text-anchor="middle" font-size="9">{_esc(xlab)}</text>')
        if ylab:
            parts.append(
                f'<text x="{ox + 14:.1f}" y="{py0 + ph/2:.1f}" text-anchor="middle" font-size="9" transform="rotate(-90 {ox+14:.1f} {py0+ph/2:.1f})">{_esc(ylab)}</text>'
            )

    parts.append("</svg>")
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def _estimate_text_width(text: str, font_size: float) -> float:
    w = 0.0
    for ch in text:
        if ord(ch) > 127:
            w += font_size * 0.96
        elif ch in "ilI1.,|:;!' ":
            w += font_size * 0.34
        elif ch in "MWmw@#%&":
            w += font_size * 0.78
        else:
            w += font_size * 0.56
    return max(font_size * 0.5, w)


def audit_svg_text_layout(svg_path: Path) -> Dict[str, Any]:
    """Static pure-Python XML audit of SVG <text> canvas bounds and pairwise overlaps."""
    try:
        root = ET.parse(svg_path).getroot()
    except Exception as exc:
        return {"status": "warn", "text_elements_checked": 0, "clipped_texts": [], "overlapping_pairs": [], "error": str(exc)}

    vb = root.attrib.get("viewBox", "")
    parts = [float(p) for p in re.split(r"[\s,]+", vb.strip()) if p] if vb.strip() else []
    if len(parts) == 4:
        vx0, vy0, vw, vh = parts
    else:
        vx0, vy0, vw, vh = 0.0, 0.0, 800.0, 600.0

    boxes: List[Tuple[str, Tuple[float, float, float, float]]] = []
    clipped: List[Dict[str, Any]] = []

    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag != "text":
            continue
        txt = "".join(elem.itertext()).strip()
        if not txt:
            continue
        try:
            x = float(elem.attrib.get("x", "0"))
            y = float(elem.attrib.get("y", "0"))
            fs = float(re.sub(r"[^0-9.]", "", elem.attrib.get("font-size", "9")) or "9")
        except ValueError:
            continue
        anchor = elem.attrib.get("text-anchor", "start").strip().lower()
        transform = elem.attrib.get("transform", "")
        tw = _estimate_text_width(txt, fs)
        th = fs * 1.12

        rot_match = re.search(r"rotate\(\s*([+-]?\d+(?:\.\d+)?)", transform)
        rot_deg = float(rot_match.group(1)) if rot_match else 0.0
        if abs(rot_deg) >= 80.0:
            # Vertical axis label centered at (x, y)
            x0, x1 = x - th * 0.65, x + th * 0.45
            y0, y1 = y - tw * 0.5, y + tw * 0.5
        elif abs(rot_deg) >= 15.0:
            # Oblique rotated tick label anchored at (x, y)
            rad = math.radians(abs(rot_deg))
            dx_proj = tw * math.cos(rad)
            dy_proj = tw * math.sin(rad)
            if anchor == "end":
                x0, x1 = x - dx_proj, x + fs * 0.3
                y0, y1 = y - fs * 0.5, y + dy_proj
            else:
                x0, x1 = x - fs * 0.3, x + dx_proj
                y0, y1 = y - fs * 0.5, y + dy_proj
        else:
            if anchor == "middle":
                x0, x1 = x - tw * 0.5, x + tw * 0.5
            elif anchor == "end":
                x0, x1 = x - tw, x
            else:
                x0, x1 = x, x + tw
            y0, y1 = y - fs * 0.88, y + fs * 0.24

        if x0 < vx0 - 4.0 or x1 > vx0 + vw + 4.0 or y0 < vy0 - 4.0 or y1 > vy0 + vh + 4.0:
            clipped.append(
                {
                    "text": txt[:50],
                    "bbox": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)],
                    "canvas": [round(vx0, 1), round(vy0, 1), round(vx0 + vw, 1), round(vy0 + vh, 1)],
                }
            )
        boxes.append((txt[:40], (x0, y0, x1, y1), rot_deg, x, y, fs))

    overlaps: List[Dict[str, Any]] = []
    for i in range(len(boxes)):
        t1, (ax0, ay0, ax1, ay1), r1, x1_a, y1_a, fs1 = boxes[i]
        area1 = max(1e-6, (ax1 - ax0) * (ay1 - ay0))
        for j in range(i + 1, len(boxes)):
            t2, (bx0, by0, bx1, by1), r2, x2_a, y2_a, fs2 = boxes[j]
            # Parallel oblique ticks along the same horizontal baseline are separated perpendicularly
            if 15.0 <= abs(r1) < 80.0 and abs(r1 - r2) < 1.0 and abs(y1_a - y2_a) < 2.0:
                perp = abs(x1_a - x2_a) * math.sin(math.radians(abs(r1)))
                if perp >= max(fs1, fs2) * 0.9:
                    continue
            ix0, iy0 = max(ax0, bx0), max(ay0, by0)
            ix1, iy1 = min(ax1, bx1), min(ay1, by1)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            inter = (ix1 - ix0) * (iy1 - iy0)
            min_area = min(area1, max(1e-6, (bx1 - bx0) * (by1 - by0)))
            ratio = inter / min_area
            if ratio >= 0.22:
                overlaps.append({"text_a": t1, "text_b": t2, "overlap_ratio": round(ratio, 3)})

    status = "warn" if (clipped or overlaps) else "pass"
    return {
        "status": status,
        "audit_mode": "static_svg_xml_bbox",
        "text_elements_checked": len(boxes),
        "clipped_texts": clipped[:20],
        "overlapping_pairs": overlaps[:20],
    }
