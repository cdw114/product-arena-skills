#!/usr/bin/env python3
"""
render_series.py — Unified editable SVG composer, in-place SVG restyler, and
multi-backend SVG-to-PNG preview rasterizer for series-figure-unifier.

Subcommands:
- compose     : Render all figures in series_plan.json using locked style_config.json
                and asset_mapping.json into editable SVGs (+ optional PNG previews).
- restyle-svg : Restyle an existing editable SVG in-place to match locked style_config.json
                and asset_mapping.json while preserving original geometry & text verbatim.
- rasterize   : Rasterize a single SVG to PNG using the highest-fidelity available backend.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from html import escape as xml_escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from asset_unifier import normalize_svg_asset_to_symbol, wrap_raster_asset_to_symbol
from common import (
    IDENTITY_MATRIX,
    IMAGE_EXTS,
    SVG_EXTS,
    SVG_NS,
    _join_elem_text,
    apply_matrix_point,
    apply_plan_patch,
    blend_with_white,
    color_distance,
    compute_element_ctms,
    contrast_ratio,
    estimate_text_width,
    inspect_image_file,
    inspect_svg_file,
    is_neutral_color,
    load_terms_csv,
    normalize_color,
    normalize_terms_text,
    parse_svg_transform,
    probe_svg_renderers,
    read_json,
    shape_local_bbox,
    transform_rect_bbox,
    wrap_text_lines,
    write_json,
    write_text,
)


# ---------------------------------------------------------------------------
# Built-in clean vector fallback icon symbols (when an asset has no external file)
# ---------------------------------------------------------------------------

def _builtin_symbol_xml(symbol_id: str, shape_hint: str, primary: str, secondary: str, accent: str) -> str:
    tint = blend_with_white(primary, 0.84)
    h = (shape_hint or "").lower()
    if any(k in h for k in ("flask", "reactor", "chem", "synth", "beaker", "tube")):
        body = (
            f'<path d="M24 8 H40 M27 8 V24 L14 48 A4 4 0 0 0 17.5 54 H46.5 A4 4 0 0 0 50 48 L37 24 V8" '
            f'fill="{tint}" stroke="{primary}" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"/>'
            f'<path d="M19 42 H45 L48 48 A2 2 0 0 1 46 51 H18 A2 2 0 0 1 16 48 Z" fill="{secondary}" stroke="none"/>'
            f'<circle cx="29" cy="36" r="2.2" fill="{accent}"/>'
            f'<circle cx="36" cy="32" r="1.8" fill="{primary}"/>'
        )
    elif any(k in h for k in ("cell", "bio", "micro", "organ", "sample", "tissue")):
        body = (
            f'<ellipse cx="32" cy="32" rx="22" ry="18" fill="{tint}" stroke="{primary}" stroke-width="2.6"/>'
            f'<circle cx="28" cy="31" r="8" fill="{secondary}" stroke="{primary}" stroke-width="2"/>'
            f'<circle cx="43" cy="26" r="3.5" fill="{accent}"/>'
            f'<circle cx="42" cy="38" r="2.6" fill="{primary}"/>'
        )
    elif any(k in h for k in ("nano", "particle", "catalyst", "crystal", "material", "atom", "mol")):
        body = (
            f'<polygon points="32,8 52,20 52,44 32,56 12,44 12,20" fill="{tint}" stroke="{primary}" stroke-width="2.6" stroke-linejoin="round"/>'
            f'<circle cx="32" cy="32" r="7" fill="{accent}" stroke="{primary}" stroke-width="2"/>'
            f'<circle cx="32" cy="14" r="3.2" fill="{secondary}"/>'
            f'<circle cx="47" cy="41" r="3.2" fill="{secondary}"/>'
            f'<circle cx="17" cy="41" r="3.2" fill="{secondary}"/>'
        )
    elif any(k in h for k in ("data", "model", "ai", "compute", "server", "network", "cpu", "graph")):
        body = (
            f'<rect x="10" y="12" width="44" height="40" rx="6" fill="{tint}" stroke="{primary}" stroke-width="2.6"/>'
            f'<line x1="18" y1="42" x2="26" y2="30" stroke="{secondary}" stroke-width="2.6" stroke-linecap="round"/>'
            f'<line x1="26" y1="30" x2="36" y2="35" stroke="{secondary}" stroke-width="2.6" stroke-linecap="round"/>'
            f'<line x1="36" y1="35" x2="46" y2="21" stroke="{accent}" stroke-width="2.6" stroke-linecap="round"/>'
            f'<circle cx="18" cy="42" r="2.8" fill="{primary}"/>'
            f'<circle cx="26" cy="30" r="2.8" fill="{primary}"/>'
            f'<circle cx="36" cy="35" r="2.8" fill="{primary}"/>'
            f'<circle cx="46" cy="21" r="3.2" fill="{accent}"/>'
        )
    elif any(k in h for k in ("sensor", "detect", "microscope", "spectrum", "measure", "charact", "test")):
        body = (
            f'<circle cx="28" cy="28" r="16" fill="{tint}" stroke="{primary}" stroke-width="2.6"/>'
            f'<line x1="40" y1="40" x2="54" y2="54" stroke="{primary}" stroke-width="4" stroke-linecap="round"/>'
            f'<path d="M18 30 Q23 18 28 28 T38 26" fill="none" stroke="{accent}" stroke-width="2.4" stroke-linecap="round"/>'
        )
    else:
        body = (
            f'<rect x="10" y="10" width="44" height="44" rx="10" fill="{tint}" stroke="{primary}" stroke-width="2.6"/>'
            f'<circle cx="32" cy="32" r="11" fill="{secondary}" stroke="{primary}" stroke-width="2"/>'
            f'<circle cx="32" cy="32" r="4" fill="{accent}"/>'
        )
    return f'<symbol id="{xml_escape(symbol_id)}" viewBox="0 0 64 64">{body}</symbol>'


def _build_asset_symbol_xml(
    asset_id: str,
    asset_entry: Dict[str, Any],
    style_config: Dict[str, Any],
    base_dir: Optional[Path] = None,
) -> Tuple[str, str]:
    """Return (symbol_id, symbol_xml_string) for any registered asset."""
    sym_id = asset_entry.get("symbol_id") or f"asset-{re.sub(r'[^a-zA-Z0-9_-]+', '-', asset_id)}"
    if asset_entry.get("inline_svg_symbol"):
        return sym_id, str(asset_entry["inline_svg_symbol"])

    raw_src = asset_entry.get("source_path") or asset_entry.get("file") or asset_entry.get("path")
    resolved: Optional[Path] = None
    if raw_src:
        p = Path(raw_src)
        if p.exists():
            resolved = p
        elif base_dir and (base_dir / raw_src).exists():
            resolved = base_dir / raw_src
        elif base_dir and (base_dir / Path(raw_src).name).exists():
            resolved = base_dir / Path(raw_src).name
        if resolved is None:
            raise FileNotFoundError(
                f"Asset '{asset_id}' source file not found: '{raw_src}' (base_dir={base_dir}). "
                "Refusing silent fallback to placeholder icon."
            )

    if resolved and resolved.exists():
        ext = resolved.suffix.lower()
        if ext in SVG_EXTS:
            xml_str, _, _ = normalize_svg_asset_to_symbol(
                resolved,
                sym_id,
                style_config,
                recolor_mode=asset_entry.get("recolor_mode", style_config.get("rendering_rules", {}).get("recolor_svg_assets", "role_mapped")),
                accent_color=asset_entry.get("accent_color"),
            )
            return sym_id, xml_str
        if ext in IMAGE_EXTS:
            xml_str, _, _, _ = wrap_raster_asset_to_symbol(resolved, sym_id)
            return sym_id, xml_str

    pal = style_config["palette"]
    hint = f"{asset_id} {asset_entry.get('semantic_role', '')} {asset_entry.get('description', '')}"
    return sym_id, _builtin_symbol_xml(
        sym_id,
        hint,
        asset_entry.get("accent_color") or pal["primary"],
        pal["secondary"],
        pal["accent"],
    )


def _resolve_node_assets(node: Dict[str, Any], asset_mapping: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Resolve list of {'asset_id': str, 'count': int} for a node."""
    resolved: List[Dict[str, Any]] = []
    if isinstance(node.get("assets"), list) and node["assets"]:
        for item in node["assets"]:
            if isinstance(item, str):
                resolved.append({"asset_id": item, "count": 1})
            elif isinstance(item, dict) and item.get("asset_id"):
                resolved.append({"asset_id": str(item["asset_id"]), "count": max(1, int(item.get("count", 1)))})
        return resolved

    if node.get("asset_id"):
        resolved.append({"asset_id": str(node["asset_id"]), "count": max(1, int(node.get("asset_count", 1)))})
        return resolved

    stage_key = node.get("stage_id") or node.get("stage") or node.get("object_type") or node.get("id")
    s2a = asset_mapping.get("stage_to_asset", {})
    if stage_key and stage_key in s2a:
        val = s2a[stage_key]
        if isinstance(val, str):
            resolved.append({"asset_id": val, "count": max(1, int(node.get("asset_count", 1)))})
        elif isinstance(val, dict) and val.get("asset_id"):
            resolved.append({"asset_id": str(val["asset_id"]), "count": max(1, int(node.get("asset_count", val.get("default_count", 1))))})
        elif isinstance(val, list):
            for it in val:
                if isinstance(it, str):
                    resolved.append({"asset_id": it, "count": 1})
                elif isinstance(it, dict) and it.get("asset_id"):
                    resolved.append({"asset_id": str(it["asset_id"]), "count": max(1, int(it.get("count", 1)))})
    return resolved


# ---------------------------------------------------------------------------
# SVG text & icon tray rendering helpers
# ---------------------------------------------------------------------------

def _render_multiline_text(
    x: float,
    y_top: float,
    lines: List[str],
    font_family: str,
    font_size: float,
    font_weight: str,
    fill: str,
    line_height: float,
    anchor: str = "middle",
    extra_attrs: str = "",
) -> Tuple[str, float]:
    """Render wrapped lines as a single editable <text> with <tspan> elements. Returns (svg_str, total_height)."""
    if not lines:
        return "", 0.0
    step = font_size * line_height
    y0 = y_top + font_size * 0.88
    tspans = []
    for idx, line in enumerate(lines):
        dy = "0" if idx == 0 else f"{step:.1f}"
        tspans.append(f'<tspan x="{x:.1f}" dy="{dy}">{xml_escape(line)}</tspan>')
    attr_tail = f" {extra_attrs}" if extra_attrs else ""
    svg = (
        f'<text x="{x:.1f}" y="{y0:.1f}" text-anchor="{anchor}" '
        f'font-family="{xml_escape(font_family)}" font-size="{font_size}" '
        f'font-weight="{xml_escape(str(font_weight))}" fill="{fill}"{attr_tail}>'
        + "".join(tspans)
        + "</text>"
    )
    total_h = font_size + max(0, len(lines) - 1) * step
    return svg, total_h


def _render_icon_tray(
    x: float,
    y: float,
    w: float,
    h: float,
    node_id: str,
    stage_id: Optional[str],
    resolved_assets: List[Dict[str, Any]],
    symbol_ids: Dict[str, str],
) -> Tuple[str, List[Dict[str, Any]]]:
    """Render exact requested count of every asset inside (x, y, w, h) without overlap."""
    instances: List[Tuple[str, int]] = []
    for item in resolved_assets:
        aid = item["asset_id"]
        cnt = item["count"]
        for k in range(1, cnt + 1):
            instances.append((aid, k))
    if not instances:
        return "", []

    n = len(instances)
    cols = min(n, 4) if n <= 4 else min(n, math.ceil(math.sqrt(n * (w / max(h, 1.0)))))
    cols = max(1, min(cols, n))
    rows = math.ceil(n / cols)
    gap = 6.0
    cell_w = (w - gap * (cols - 1)) / cols
    cell_h = (h - gap * (rows - 1)) / rows
    icon_sz = max(16.0, min(cell_w, cell_h))

    used_w = cols * icon_sz + (cols - 1) * gap
    used_h = rows * icon_sz + (rows - 1) * gap
    start_x = x + (w - used_w) / 2.0
    start_y = y + (h - used_h) / 2.0

    parts: List[str] = []
    usage_records: List[Dict[str, Any]] = []
    for idx, (aid, inst_num) in enumerate(instances):
        r = idx // cols
        c = idx % cols
        # Center last partial row
        row_items = min(cols, n - r * cols)
        row_offset = ((cols - row_items) * (icon_sz + gap)) / 2.0 if row_items < cols else 0.0
        ix = start_x + row_offset + c * (icon_sz + gap)
        iy = start_y + r * (icon_sz + gap)
        sym_id = symbol_ids[aid]
        stage_attr = f' data-stage-id="{xml_escape(str(stage_id))}"' if stage_id else ""
        parts.append(
            f'<use href="#{xml_escape(sym_id)}" x="{ix:.1f}" y="{iy:.1f}" '
            f'width="{icon_sz:.1f}" height="{icon_sz:.1f}" '
            f'data-asset-id="{xml_escape(aid)}" data-node-id="{xml_escape(node_id)}"'
            f'{stage_attr} data-instance="{inst_num}"/>'
        )
    for item in resolved_assets:
        usage_records.append(
            {
                "node_id": node_id,
                "stage_id": stage_id,
                "asset_id": item["asset_id"],
                "count": item["count"],
            }
        )
    return "\n    ".join(parts), usage_records


def _pick_node_colors(node: Dict[str, Any], idx: int, style: Dict[str, Any]) -> Tuple[str, str, str]:
    """Return (fill_hex, stroke_hex, badge_hex) strictly from locked palette tokens."""
    pal = style["palette"]
    strict = bool(pal.get("strict_palette", False))
    cats = pal.get("category_colors") or [pal["primary"]]
    role = str(node.get("color_role") or "").lower()
    if role in ("primary", "secondary", "accent", "highlight"):
        stroke = pal.get(role, pal["primary"])
        fill = pal.get("node_fill", pal["background"]) if strict else blend_with_white(stroke, 0.88)
        badge = stroke
    elif isinstance(node.get("category_index"), int):
        stroke = cats[node["category_index"] % len(cats)]
        fill = pal.get("node_fill", pal["background"]) if strict else blend_with_white(stroke, 0.88)
        badge = stroke
    elif node.get("highlight"):
        stroke = pal["accent"]
        fill = pal.get("node_fill", pal["background"]) if strict else blend_with_white(stroke, 0.88)
        badge = stroke
    else:
        stroke = pal.get("node_stroke", pal["primary"])
        fill = pal.get("node_fill", pal["background"] if strict else blend_with_white(stroke, 0.88))
        badge = pal.get("badge_fill", stroke)
    return fill, stroke, badge


# ---------------------------------------------------------------------------
# Edge routing helpers
# ---------------------------------------------------------------------------

def _render_edge(
    src_box: Tuple[float, float, float, float],
    dst_box: Tuple[float, float, float, float],
    edge: Dict[str, Any],
    orientation: str,
    style: Dict[str, Any],
    canvas_w: float,
    canvas_h: float,
    all_boxes: Optional[Dict[str, Tuple[float, float, float, float]]] = None,
) -> str:
    pal = style["palette"]
    typo = style["typography"]
    geom = style["geometry"]

    sx, sy, sw, sh = src_box
    dx, dy, dw, dh = dst_box
    scx, scy = sx + sw / 2.0, sy + sh / 2.0
    dcx, dcy = dx + dw / 2.0, dy + dh / 2.0

    is_dashed = bool(edge.get("dashed") or edge.get("style") == "dashed")
    is_accent = bool(edge.get("accent") or edge.get("feedback"))
    stroke = pal["accent"] if is_accent else pal["arrow_color"]
    marker_id = "series-arrow-accent" if is_accent else "series-arrow"
    dash_attr = ' stroke-dasharray="6,4"' if is_dashed else ""
    sw_px = geom["arrow_stroke_width"]
    label = edge.get("label") or ""

    # Detect backward/feedback edge
    is_feedback = bool(edge.get("feedback")) or (
        orientation == "horizontal" and dcx < scx - 10 and abs(dcy - scy) < max(sh, dh) * 0.8
    ) or (
        orientation == "vertical" and dcy < scy - 10 and abs(dcx - scx) < max(sw, dw) * 0.8
    )

    if is_feedback:
        boxes_vals = list(all_boxes.values()) if all_boxes else [src_box, dst_box]
        min_top = min(b[1] for b in boxes_vals)
        max_bot = max(b[1] + b[3] for b in boxes_vals)
        max_right = max(b[0] + b[2] for b in boxes_vals)
        if orientation == "vertical":
            x1, y1 = sx + sw, scy
            x2, y2 = dx + dw, dcy
            cx = min(max_right + 52.0, canvas_w - 20.0)
            path_d = f"M {x1:.1f} {y1:.1f} C {cx:.1f} {y1:.1f}, {cx:.1f} {y2:.1f}, {x2 + 4:.1f} {y2:.1f}"
            lx, ly = cx - 4, (y1 + y2) / 2.0
        else:
            mid_y = (min_top + max_bot) / 2.0
            # Route cleanly OVER the top if target is in upper half (avoids crossing lower branches!), else UNDER the bottom
            if dcy < mid_y - 10 and min_top > 120:
                x1, y1 = scx, sy
                x2, y2 = dcx, dy
                cy = max(min_top - 34.0, 122.0)
                path_d = f"M {x1:.1f} {y1:.1f} C {x1:.1f} {cy:.1f}, {x2:.1f} {cy:.1f}, {x2:.1f} {y2 - 4:.1f}"
                # Cubic Bezier midpoint at t=0.5 sits at y_mid = 0.25*(y1+y2)/2 + 0.75*cy
                ymid = 0.125 * (y1 + y2) + 0.75 * cy
                lx, ly = (x1 + x2) / 2.0, ymid - 2.0
            else:
                x1, y1 = scx, sy + sh
                x2, y2 = dcx, dy + dh
                cy = min(max_bot + 38.0, canvas_h - 68.0)
                path_d = f"M {x1:.1f} {y1:.1f} C {x1:.1f} {cy:.1f}, {x2:.1f} {cy:.1f}, {x2:.1f} {y2 + 4:.1f}"
                lx, ly = (x1 + x2) / 2.0, cy - 6
    elif orientation in ("cyclic", "circular"):
        # Compute clean border intersection points along the chord + outward quadratic curve
        vx, vy = dcx - scx, dcy - scy
        def rect_exit(cx0: float, cy0: float, rw: float, rh: float, ux: float, uy: float) -> Tuple[float, float]:
            tx = (rw / 2.0) / abs(ux) if abs(ux) > 1e-6 else 1e9
            ty = (rh / 2.0) / abs(uy) if abs(uy) > 1e-6 else 1e9
            t = min(tx, ty)
            return cx0 + ux * t, cy0 + uy * t
        dist = max(math.hypot(vx, vy), 1.0)
        ux, uy = vx / dist, vy / dist
        x1, y1 = rect_exit(scx, scy, sw, sh, ux, uy)
        x2, y2 = rect_exit(dcx, dcy, dw, dh, -ux, -uy)
        x2 -= ux * 4.0
        y2 -= uy * 4.0
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        ccx, ccy = canvas_w / 2.0, canvas_h / 2.0
        ox, oy = mx - ccx, my - ccy
        olen = max(math.hypot(ox, oy), 1.0)
        bx, by = mx + (ox / olen) * 34.0, my + (oy / olen) * 34.0
        path_d = f"M {x1:.1f} {y1:.1f} Q {bx:.1f} {by:.1f} {x2:.1f} {y2:.1f}"
        lx, ly = bx, by - 6
    else:
        # Pick exit/entry sides cleanly based on relative vector
        vx, vy = dcx - scx, dcy - scy
        if abs(vx) >= abs(vy):
            if vx >= 0:
                x1, y1 = sx + sw, scy
                x2, y2 = dx - 4, dcy
            else:
                x1, y1 = sx, scy
                x2, y2 = dx + dw + 4, dcy
            if abs(y1 - y2) <= 6:
                path_d = f"M {x1:.1f} {y1:.1f} L {x2:.1f} {y2:.1f}"
                lx, ly = (x1 + x2) / 2.0, y1 - 10
            else:
                mx = (x1 + x2) / 2.0
                path_d = f"M {x1:.1f} {y1:.1f} C {mx:.1f} {y1:.1f}, {mx:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"
                lx, ly = mx, (y1 + y2) / 2.0 - 8
        else:
            if vy >= 0:
                x1, y1 = scx, sy + sh
                x2, y2 = dcx, dy - 4
            else:
                x1, y1 = scx, sy
                x2, y2 = dcx, dy + dh + 4
            if abs(x1 - x2) <= 6:
                path_d = f"M {x1:.1f} {y1:.1f} L {x2:.1f} {y2:.1f}"
                lx, ly = x1 + 10, (y1 + y2) / 2.0
            else:
                my = (y1 + y2) / 2.0
                path_d = f"M {x1:.1f} {y1:.1f} C {x1:.1f} {my:.1f}, {x2:.1f} {my:.1f}, {x2:.1f} {y2:.1f}"
                lx, ly = (x1 + x2) / 2.0, my - 8

    parts = [
        f'<path d="{path_d}" fill="none" stroke="{stroke}" stroke-width="{sw_px}" '
        f'stroke-linecap="round"{dash_attr} marker-end="url(#{marker_id})"/>'
    ]
    if label:
        fs = typo["edge_label_size"]
        tw = estimate_text_width(label, fs) + 12
        th = fs + 6
        parts.append(
            f'<rect x="{lx - tw / 2:.1f}" y="{ly - th / 2 - 2:.1f}" width="{tw:.1f}" height="{th:.1f}" '
            f'rx="4" fill="{pal["background"]}" stroke="none"/>'
        )
        parts.append(
            f'<text x="{lx:.1f}" y="{ly + fs * 0.25:.1f}" text-anchor="middle" '
            f'font-family="{xml_escape(typo["font_family"])}" font-size="{fs}" '
            f'font-weight="{typo["body_weight"]}" fill="{pal["text_secondary"]}">{xml_escape(label)}</text>'
        )
    return "\n    ".join(parts)


# ---------------------------------------------------------------------------
# Layout & orientation alias normalization
# ---------------------------------------------------------------------------

_VERTICAL_ALIASES = {
    "vertical", "vertical_pipeline", "vertical-pipeline", "vertical_flow", "vertical-flow",
    "vertical_linear", "vertical-linear", "vertical_stack", "vertical-stack",
    "top_to_bottom", "top-to-bottom", "top_down", "top-down", "tb", "td", "column", "stacked",
}
_HORIZONTAL_ALIASES = {
    "horizontal", "horizontal_pipeline", "horizontal-pipeline", "horizontal_flow", "horizontal-flow",
    "horizontal_linear", "horizontal-linear", "left_to_right", "left-to-right", "lr", "row",
}
_GENERIC_LINEAR_ALIASES = {"pipeline", "flow", "linear", "sequence", "chain"}
_GRID_ALIASES = {"grid", "matrix", "multi_panel", "multi-panel", "panels", "comparison_grid", "table"}
_CYCLIC_ALIASES = {"cyclic", "circular", "cycle", "loop", "ring"}
_BRANCHING_ALIASES = {"branching", "layered", "dag", "tree", "fork_join", "fork-join", "parallel"}
_CUSTOM_ALIASES = {"custom_coords", "custom-coords", "custom", "absolute", "freeform"}


def normalize_layout_and_orientation(raw_layout: Optional[str], raw_orientation: Optional[str]) -> Tuple[str, str]:
    """Return canonical (layout_mode, orientation) guaranteeing rendered geometry matches data-orientation."""
    ori_raw = str(raw_orientation or "").strip().lower()
    lay_raw = str(raw_layout or "").strip().lower()

    if ori_raw in _VERTICAL_ALIASES:
        canon_ori = "vertical"
    elif ori_raw in _HORIZONTAL_ALIASES:
        canon_ori = "horizontal"
    elif ori_raw in _CYCLIC_ALIASES:
        canon_ori = "cyclic"
    elif ori_raw in _GRID_ALIASES:
        canon_ori = "grid"
    elif ori_raw:
        canon_ori = ori_raw
    else:
        canon_ori = ""

    if lay_raw in _VERTICAL_ALIASES:
        return "vertical", "vertical"
    if lay_raw in _HORIZONTAL_ALIASES:
        return "horizontal", "horizontal"
    if lay_raw in _GRID_ALIASES:
        return "grid", canon_ori or "grid"
    if lay_raw in _CYCLIC_ALIASES:
        return "cyclic", "cyclic"
    if lay_raw in _BRANCHING_ALIASES:
        return "branching", "vertical" if canon_ori == "vertical" else "horizontal"
    if lay_raw in _CUSTOM_ALIASES:
        return "custom_coords", canon_ori or "horizontal"
    if lay_raw in _GENERIC_LINEAR_ALIASES or not lay_raw:
        if canon_ori == "vertical":
            return "vertical", "vertical"
        if canon_ori == "cyclic":
            return "cyclic", "cyclic"
        if canon_ori == "grid":
            return "grid", "grid"
        return "horizontal", canon_ori or "horizontal"
    # Unknown layout name: honor explicit orientation so data-orientation and coordinates never disagree
    if canon_ori == "vertical":
        return "vertical", "vertical"
    return "horizontal", canon_ori or "horizontal"


# ---------------------------------------------------------------------------
# Main Structured Figure Composer
# ---------------------------------------------------------------------------

def compose_figure_svg(
    fig_spec: Dict[str, Any],
    style_config: Dict[str, Any],
    asset_mapping: Dict[str, Any],
    base_dir: Optional[Path] = None,
) -> Tuple[str, Dict[str, Any]]:
    """
    Compose a complete, editable, publication-grade SVG from fig_spec + locked configs.
    Returns (svg_text, figure_metadata).
    """
    fig_id = str(fig_spec.get("figure_id") or "figure")
    title = str(fig_spec.get("title") or "")
    subtitle = str(fig_spec.get("subtitle") or "")
    layout_mode, orientation = normalize_layout_and_orientation(
        fig_spec.get("layout"), fig_spec.get("orientation")
    )
    nodes: List[Dict[str, Any]] = list(fig_spec.get("nodes") or [])
    edges: List[Dict[str, Any]] = list(fig_spec.get("edges") or [])
    panels: List[Dict[str, Any]] = list(fig_spec.get("panels") or [])
    annotations: List[Dict[str, Any]] = list(fig_spec.get("annotations") or [])
    show_legend = bool(fig_spec.get("show_legend", True))

    # Default sequential edges if none explicitly supplied for linear/cyclic flows
    if not edges and len(nodes) >= 2 and layout_mode in ("horizontal", "vertical", "cyclic", "circular"):
        for i in range(len(nodes) - 1):
            edges.append({"from": nodes[i]["id"], "to": nodes[i + 1]["id"]})
        if layout_mode in ("cyclic", "circular"):
            edges.append({"from": nodes[-1]["id"], "to": nodes[0]["id"]})

    pal = style_config["palette"]
    typo = style_config["typography"]
    geom = style_config["geometry"]
    canvas_cfg = style_config["canvas"]

    margin = float(canvas_cfg.get("margin", 44))
    header_h = float(canvas_cfg.get("header_height", 68)) if (title or subtitle) else 20.0
    legend_h = float(canvas_cfg.get("footer_height", 48)) if show_legend else 16.0
    icon_box = float(geom.get("icon_box_size", 52))
    r_node = float(geom.get("node_corner_radius", 10))
    sw_node = float(geom.get("node_stroke_width", 2.0))
    lh = float(typo.get("line_height", 1.32))
    ff = typo["font_family"]

    # Resolve assets for every node and collect all needed <symbol> defs
    assets_reg = asset_mapping.get("assets", {})
    node_resolved_assets: Dict[str, List[Dict[str, Any]]] = {}
    needed_asset_ids: List[str] = []
    for n in nodes:
        nid = str(n["id"])
        ra = _resolve_node_assets(n, asset_mapping)
        node_resolved_assets[nid] = ra
        for item in ra:
            aid = item["asset_id"]
            if aid not in needed_asset_ids:
                needed_asset_ids.append(aid)

    symbol_ids: Dict[str, str] = {}
    symbol_defs: List[str] = []
    for aid in needed_asset_ids:
        entry = assets_reg.get(aid) or {"asset_id": aid, "semantic_role": aid, "description": aid}
        sym_id, sym_xml = _build_asset_symbol_xml(aid, entry, style_config, base_dir=base_dir)
        symbol_ids[aid] = sym_id
        symbol_defs.append(sym_xml)

    # Measure required card dimensions per node so text NEVER overflows!
    def measure_card(node: Dict[str, Any], target_w: float, horizontal_card: bool = False) -> Tuple[float, List[str], List[str]]:
        nid = str(node["id"])
        ra = node_resolved_assets[nid]
        total_icons = sum(x["count"] for x in ra)
        lbl = str(node.get("label") or nid)
        sub = str(node.get("sublabel") or node.get("subtitle") or node.get("description") or "")
        badge = str(node.get("badge") or "")

        if horizontal_card:
            icon_col_w = (min(130.0, max(icon_box + 16, total_icons * 38.0)) if total_icons > 0 else 0.0)
            text_w = max(120.0, target_w - icon_col_w - 36.0)
            t_lines = wrap_text_lines(lbl, text_w, typo["node_title_size"], max_lines=3, bold=True, font_family=ff)
            s_lines = wrap_text_lines(sub, text_w, typo["node_body_size"], max_lines=5, font_family=ff)
            text_h = (
                len(t_lines) * typo["node_title_size"] * lh
                + (8.0 if s_lines else 0.0)
                + len(s_lines) * typo["node_body_size"] * lh
                + (24.0 if badge else 0.0)
            )
            icon_h = (icon_box + 12) if total_icons <= 2 else (icon_box * 1.45)
            h = max(92.0, text_h + 28.0, icon_h + 24.0)
            return h, t_lines, s_lines
        else:
            text_w = max(110.0, target_w - 28.0)
            t_lines = wrap_text_lines(lbl, text_w, typo["node_title_size"], max_lines=3, bold=True, font_family=ff)
            s_lines = wrap_text_lines(sub, text_w, typo["node_body_size"], max_lines=5, font_family=ff)
            icon_h = (icon_box + 16.0) if total_icons > 0 else 0.0
            if total_icons >= 5:
                icon_h = icon_box * 1.65
            badge_h = 24.0 if badge else 6.0
            text_h = (
                len(t_lines) * typo["node_title_size"] * lh
                + (8.0 if s_lines else 0.0)
                + len(s_lines) * typo["node_body_size"] * lh
            )
            h = max(136.0, badge_h + icon_h + text_h + 34.0)
            return h, t_lines, s_lines

    node_boxes: Dict[str, Tuple[float, float, float, float]] = {}
    node_wrapped: Dict[str, Tuple[List[str], List[str], bool]] = {}
    n_count = max(1, len(nodes))
    has_feedback = any(
        e.get("feedback") for e in edges
    ) or any(
        (
            next((i for i, x in enumerate(nodes) if x["id"] == e.get("to")), 0)
            < next((i for i, x in enumerate(nodes) if x["id"] == e.get("from")), 0)
        )
        for e in edges
        if layout_mode in ("horizontal", "vertical")
    )

    if layout_mode == "custom_coords":
        canvas_w = float(fig_spec.get("width") or canvas_cfg.get("default_width", 1200))
        canvas_h = float(fig_spec.get("height") or canvas_cfg.get("default_height", 640))
        for n in nodes:
            nid = str(n["id"])
            nx = float(n.get("x", margin))
            ny = float(n.get("y", margin + header_h))
            nw = float(n.get("w", 210))
            nh = float(n.get("h", 160))
            h_calc, tl, sl = measure_card(n, nw, horizontal_card=False)
            nh = max(nh, h_calc)
            node_boxes[nid] = (nx, ny, nw, nh)
            node_wrapped[nid] = (tl, sl, False)

    elif layout_mode == "vertical":
        gap_y = 44.0
        card_w = float(fig_spec.get("node_width") or 560.0)
        side_feedback_pad = 72.0 if has_feedback else 0.0
        canvas_w = float(fig_spec.get("width") or max(canvas_cfg.get("vertical_width", 760), card_w + margin * 2 + side_feedback_pad))
        start_x = (canvas_w - side_feedback_pad - card_w) / 2.0
        cur_y = margin + header_h + 12.0
        for n in nodes:
            nid = str(n["id"])
            ch, tl, sl = measure_card(n, card_w, horizontal_card=True)
            node_boxes[nid] = (start_x, cur_y, card_w, ch)
            node_wrapped[nid] = (tl, sl, True)
            cur_y += ch + gap_y
        canvas_h = float(fig_spec.get("height") or (cur_y - gap_y + 24.0 + legend_h + margin))

    elif layout_mode in ("grid", "matrix"):
        cols = int(fig_spec.get("columns") or (2 if n_count <= 4 else 3))
        cols = max(1, min(cols, n_count))
        rows = math.ceil(n_count / cols)
        gap_x, gap_y = 40.0, 38.0
        card_w = float(fig_spec.get("node_width") or min(310.0, max(210.0, (1120.0 - gap_x * (cols - 1)) / cols)))
        row_heights: List[float] = []
        tmp_wrapped: List[Tuple[List[str], List[str]]] = []
        for n in nodes:
            ch, tl, sl = measure_card(n, card_w, horizontal_card=False)
            tmp_wrapped.append((tl, sl))
            r_idx = len(tmp_wrapped) - 1
            if r_idx % cols == 0:
                row_heights.append(ch)
            else:
                row_heights[-1] = max(row_heights[-1], ch)
        grid_w = cols * card_w + (cols - 1) * gap_x
        canvas_w = float(fig_spec.get("width") or max(canvas_cfg.get("default_width", 1120), grid_w + margin * 2))
        start_x = (canvas_w - grid_w) / 2.0
        cur_y = margin + header_h + 16.0
        for idx, n in enumerate(nodes):
            r = idx // cols
            c = idx % cols
            ry = cur_y + sum(row_heights[:r]) + r * gap_y
            rx = start_x + c * (card_w + gap_x)
            nid = str(n["id"])
            node_boxes[nid] = (rx, ry, card_w, row_heights[r])
            node_wrapped[nid] = (tmp_wrapped[idx][0], tmp_wrapped[idx][1], False)
        total_grid_h = sum(row_heights) + max(0, rows - 1) * gap_y
        canvas_h = float(fig_spec.get("height") or (cur_y + total_grid_h + 28.0 + legend_h + margin))

    elif layout_mode in ("cyclic", "circular"):
        card_w = float(fig_spec.get("node_width") or 220.0)
        max_ch = 154.0
        tmp_w: Dict[str, Tuple[List[str], List[str]]] = {}
        for n in nodes:
            ch, tl, sl = measure_card(n, card_w, horizontal_card=False)
            max_ch = max(max_ch, ch)
            tmp_w[str(n["id"])] = (tl, sl)
        rx_rad = max(295.0, 125.0 * n_count / math.pi + card_w * 0.55)
        ry_rad = max(215.0, 95.0 * n_count / math.pi + max_ch * 0.52)
        canvas_w = float(fig_spec.get("width") or max(960.0, rx_rad * 2 + card_w + margin * 2 + 40))
        canvas_h = float(fig_spec.get("height") or (ry_rad * 2 + max_ch + header_h + legend_h + margin * 2 + 30))
        cx0 = canvas_w / 2.0
        cy0 = margin + header_h + (canvas_h - header_h - legend_h - margin * 2) / 2.0
        for idx, n in enumerate(nodes):
            angle = -math.pi / 2.0 + 2.0 * math.pi * idx / n_count
            nx = cx0 + rx_rad * math.cos(angle) - card_w / 2.0
            ny = cy0 + ry_rad * math.sin(angle) - max_ch / 2.0
            nid = str(n["id"])
            node_boxes[nid] = (nx, ny, card_w, max_ch)
            node_wrapped[nid] = (tmp_w[nid][0], tmp_w[nid][1], False)

    elif layout_mode in ("branching", "layered"):
        # Group by explicit layer index (default sequential)
        layers: Dict[int, List[Dict[str, Any]]] = {}
        for idx, n in enumerate(nodes):
            lyr = int(n.get("layer", idx))
            layers.setdefault(lyr, []).append(n)
        sorted_layers = [layers[k] for k in sorted(layers.keys())]
        is_vert = orientation == "vertical"
        gap_main = 68.0
        gap_cross = 28.0
        if not is_vert:
            card_w = float(fig_spec.get("node_width") or 220.0)
            col_heights: List[float] = []
            measured: Dict[str, Tuple[float, List[str], List[str]]] = {}
            for col in sorted_layers:
                hs = []
                for n in col:
                    ch, tl, sl = measure_card(n, card_w, horizontal_card=False)
                    measured[str(n["id"])] = (ch, tl, sl)
                    hs.append(ch)
                col_heights.append(sum(hs) + max(0, len(hs) - 1) * gap_cross)
            total_w = len(sorted_layers) * card_w + max(0, len(sorted_layers) - 1) * gap_main
            max_col_h = max(col_heights) if col_heights else 220.0
            fb_top = 46.0 if has_feedback else 20.0
            fb_bot = 46.0 if has_feedback else 24.0
            canvas_w = float(fig_spec.get("width") or max(canvas_cfg.get("default_width", 1200), total_w + margin * 2))
            canvas_h = float(fig_spec.get("height") or (margin + header_h + fb_top + max_col_h + fb_bot + legend_h + margin))
            start_x = (canvas_w - total_w) / 2.0
            top_area = margin + header_h + fb_top
            for c_idx, col in enumerate(sorted_layers):
                cx = start_x + c_idx * (card_w + gap_main)
                cy = top_area + (max_col_h - col_heights[c_idx]) / 2.0
                for n in col:
                    nid = str(n["id"])
                    ch, tl, sl = measured[nid]
                    node_boxes[nid] = (cx, cy, card_w, ch)
                    node_wrapped[nid] = (tl, sl, False)
                    cy += ch + gap_cross
        else:
            card_w = float(fig_spec.get("node_width") or 240.0)
            row_widths: List[float] = []
            row_hs: List[float] = []
            measured = {}
            for row in sorted_layers:
                mh = 140.0
                for n in row:
                    ch, tl, sl = measure_card(n, card_w, horizontal_card=False)
                    measured[str(n["id"])] = (ch, tl, sl)
                    mh = max(mh, ch)
                row_hs.append(mh)
                row_widths.append(len(row) * card_w + max(0, len(row) - 1) * gap_cross)
            max_row_w = max(row_widths) if row_widths else 600.0
            total_h = sum(row_hs) + max(0, len(row_hs) - 1) * gap_main
            canvas_w = float(fig_spec.get("width") or max(canvas_cfg.get("vertical_width", 860), max_row_w + margin * 2))
            canvas_h = float(fig_spec.get("height") or (margin + header_h + 20.0 + total_h + 28.0 + legend_h + margin))
            cur_y = margin + header_h + 20.0
            for r_idx, row in enumerate(sorted_layers):
                rx = (canvas_w - row_widths[r_idx]) / 2.0
                for n in row:
                    nid = str(n["id"])
                    _, tl, sl = measured[nid]
                    node_boxes[nid] = (rx, cur_y, card_w, row_hs[r_idx])
                    node_wrapped[nid] = (tl, sl, False)
                    rx += card_w + gap_cross
                cur_y += row_hs[r_idx] + gap_main

    else:
        # Default: crisp horizontal left-to-right pipeline with edge-label-aware gap
        max_elbl_w = max(
            (estimate_text_width(str(e.get("label") or ""), typo["edge_label_size"]) for e in edges if e.get("label")),
            default=0.0,
        )
        gap_x = max(58.0, max_elbl_w + 30.0)
        min_card_w = 190.0
        max_card_w = 255.0
        default_w = float(fig_spec.get("width") or canvas_cfg.get("default_width", 1200))
        avail_w = default_w - margin * 2 - gap_x * max(0, n_count - 1)
        card_w = float(fig_spec.get("node_width") or max(min_card_w, min(max_card_w, avail_w / n_count)))
        total_flow_w = n_count * card_w + max(0, n_count - 1) * gap_x
        canvas_w = float(fig_spec.get("width") or max(default_w, total_flow_w + margin * 2))
        max_ch = 160.0
        tmp_wrap: Dict[str, Tuple[List[str], List[str]]] = {}
        for n in nodes:
            ch, tl, sl = measure_card(n, card_w, horizontal_card=False)
            max_ch = max(max_ch, ch)
            tmp_wrap[str(n["id"])] = (tl, sl)
        feedback_pad = 56.0 if has_feedback else 12.0
        canvas_h = float(fig_spec.get("height") or max(canvas_cfg.get("default_height", 440), margin + header_h + 24.0 + max_ch + feedback_pad + legend_h + margin))
        start_x = (canvas_w - total_flow_w) / 2.0
        card_y = margin + header_h + (canvas_h - header_h - legend_h - feedback_pad - margin * 2 - max_ch) / 2.0
        card_y = max(margin + header_h + 14.0, card_y)
        for idx, n in enumerate(nodes):
            nid = str(n["id"])
            nx = start_x + idx * (card_w + gap_x)
            node_boxes[nid] = (nx, card_y, card_w, max_ch)
            node_wrapped[nid] = (tmp_wrap[nid][0], tmp_wrap[nid][1], False)

    # -----------------------------------------------------------------------
    # Assemble SVG Document
    # -----------------------------------------------------------------------
    arrow_sz = float(geom.get("arrow_head_size", 9))
    svg_parts: List[str] = [
        f'<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="{SVG_NS}" width="{int(round(canvas_w))}" height="{int(round(canvas_h))}" '
        f'viewBox="0 0 {canvas_w:.1f} {canvas_h:.1f}" '
        f'data-figure-id="{xml_escape(fig_id)}" data-orientation="{xml_escape(orientation)}" '
        f'data-layout="{xml_escape(layout_mode)}" data-series-id="{xml_escape(str(style_config.get("series_id", "")))}" '
        f'data-node-count="{len(nodes)}">',
        "  <defs>",
        f'    <marker id="series-arrow" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="{arrow_sz}" markerHeight="{arrow_sz}" orient="auto-start-reverse">',
        f'      <path d="M 0 1.2 L 9.5 5 L 0 8.8 z" fill="{pal["arrow_color"]}"/>',
        "    </marker>",
        f'    <marker id="series-arrow-accent" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="{arrow_sz}" markerHeight="{arrow_sz}" orient="auto-start-reverse">',
        f'      <path d="M 0 1.2 L 9.5 5 L 0 8.8 z" fill="{pal["accent"]}"/>',
        "    </marker>",
    ]
    for sdef in symbol_defs:
        svg_parts.append("    " + sdef)
    svg_parts.append("  </defs>")

    # Background canvas
    svg_parts.append(
        f'  <rect id="canvas-bg" x="0" y="0" width="{canvas_w:.1f}" height="{canvas_h:.1f}" fill="{pal["background"]}"/>'
    )

    # Header (title + subtitle)
    if title or subtitle:
        svg_parts.append('  <g id="figure-header">')
        if title:
            svg_parts.append(
                f'    <text x="{margin:.1f}" y="{margin + typo["title_size"]:.1f}" text-anchor="start" '
                f'font-family="{xml_escape(ff)}" font-size="{typo["title_size"]}" '
                f'font-weight="{typo["title_weight"]}" fill="{pal["text_primary"]}">{xml_escape(title)}</text>'
            )
        if subtitle:
            svg_parts.append(
                f'    <text x="{margin:.1f}" y="{margin + typo["title_size"] + 22:.1f}" text-anchor="start" '
                f'font-family="{xml_escape(ff)}" font-size="{typo["subtitle_size"]}" '
                f'font-weight="{typo["body_weight"]}" fill="{pal["text_secondary"]}">{xml_escape(subtitle)}</text>'
            )
        # Subtle divider rule
        div_y = margin + header_h - 6.0
        svg_parts.append(
            f'    <line x1="{margin:.1f}" y1="{div_y:.1f}" x2="{canvas_w - margin:.1f}" y2="{div_y:.1f}" '
            f'stroke="{pal["panel_stroke"]}" stroke-width="{geom["panel_stroke_width"]}"/>'
        )
        svg_parts.append("  </g>")

    # Optional grouping panels (computed automatically around member node_ids)
    if panels:
        svg_parts.append('  <g id="figure-panels">')
        for p_idx, panel in enumerate(panels):
            member_ids = [str(m) for m in panel.get("node_ids", []) if str(m) in node_boxes]
            if member_ids:
                px1 = min(node_boxes[m][0] for m in member_ids) - 18.0
                py1 = min(node_boxes[m][1] for m in member_ids) - 34.0
                px2 = max(node_boxes[m][0] + node_boxes[m][2] for m in member_ids) + 18.0
                py2 = max(node_boxes[m][1] + node_boxes[m][3] for m in member_ids) + 18.0
            else:
                px1 = float(panel.get("x", margin))
                py1 = float(panel.get("y", margin + header_h))
                px2 = px1 + float(panel.get("w", 240))
                py2 = py1 + float(panel.get("h", 180))
            pw, ph = px2 - px1, py2 - py1
            plabel = str(panel.get("label") or panel.get("title") or f"Panel {p_idx + 1}")
            svg_parts.append(
                f'    <rect x="{px1:.1f}" y="{py1:.1f}" width="{pw:.1f}" height="{ph:.1f}" '
                f'rx="{geom["panel_corner_radius"]}" fill="{pal["panel_fill"]}" '
                f'stroke="{pal["panel_stroke"]}" stroke-width="{geom["panel_stroke_width"]}" stroke-dasharray="6,3"/>'
            )
            svg_parts.append(
                f'    <text x="{px1 + 12:.1f}" y="{py1 + 20:.1f}" text-anchor="start" '
                f'font-family="{xml_escape(ff)}" font-size="{typo["panel_title_size"]}" '
                f'font-weight="{typo["node_title_weight"]}" fill="{pal["primary"]}">{xml_escape(plabel)}</text>'
            )
        svg_parts.append("  </g>")

    # Center core label for cyclic diagrams
    if layout_mode in ("cyclic", "circular") and fig_spec.get("center_label"):
        ccx = canvas_w / 2.0
        ccy = margin + header_h + (canvas_h - header_h - legend_h - margin * 2) / 2.0
        clines = wrap_text_lines(str(fig_spec["center_label"]), 136.0, typo["panel_title_size"], max_lines=3)
        ctxt, ch_t = _render_multiline_text(
            ccx, ccy - (len(clines) * typo["panel_title_size"] * lh) / 2.0, clines,
            ff, typo["panel_title_size"], typo["node_title_weight"], pal["primary"], lh,
        )
        svg_parts.append('  <g id="cycle-center">')
        svg_parts.append(
            f'    <circle cx="{ccx:.1f}" cy="{ccy:.1f}" r="88" fill="{pal["panel_fill"]}" '
            f'stroke="{pal["panel_stroke"]}" stroke-width="{geom["panel_stroke_width"]}"/>'
        )
        svg_parts.append("    " + ctxt)
        svg_parts.append("  </g>")

    # Edges layer (drawn behind node cards)
    svg_parts.append('  <g id="figure-edges">')
    for e in edges:
        src = str(e.get("from") or "")
        dst = str(e.get("to") or "")
        if src in node_boxes and dst in node_boxes:
            svg_parts.append(
                "    "
                + _render_edge(node_boxes[src], node_boxes[dst], e, layout_mode, style_config, canvas_w, canvas_h, all_boxes=node_boxes)
            )
    svg_parts.append("  </g>")

    # Nodes layer
    all_usage: List[Dict[str, Any]] = []
    svg_parts.append('  <g id="figure-nodes">')
    for idx, n in enumerate(nodes):
        nid = str(n["id"])
        stage_id = n.get("stage_id") or n.get("stage")
        nx, ny, nw, nh = node_boxes[nid]
        t_lines, s_lines, is_hcard = node_wrapped[nid]
        n_fill, n_stroke, n_badge = _pick_node_colors(n, idx, style_config)
        badge_txt = str(n.get("badge") or "")
        ra = node_resolved_assets[nid]
        cx, cy = nx + nw / 2.0, ny + nh / 2.0
        stage_attr = f' data-stage-id="{xml_escape(str(stage_id))}"' if stage_id else ""
        bbox_str = f"{nx:.1f},{ny:.1f},{nw:.1f},{nh:.1f}"

        svg_parts.append(
            f'    <g id="node-{xml_escape(nid)}" data-node-id="{xml_escape(nid)}"{stage_attr} '
            f'data-cx="{cx:.1f}" data-cy="{cy:.1f}" data-bbox="{bbox_str}">'
        )
        # Card background
        svg_parts.append(
            f'      <rect x="{nx:.1f}" y="{ny:.1f}" width="{nw:.1f}" height="{nh:.1f}" '
            f'rx="{r_node}" fill="{n_fill}" stroke="{n_stroke}" stroke-width="{sw_node}"/>'
        )
        # Top accent stripe inside card (skip rx mismatch under strict style)
        if not pal.get("strict_palette", False):
            svg_parts.append(
                f'      <rect x="{nx + sw_node / 2:.1f}" y="{ny + sw_node / 2:.1f}" '
                f'width="{nw - sw_node:.1f}" height="5" rx="{min(2, r_node)}" fill="{n_stroke}"/>'
            )

        # Optional stage badge pill
        content_top = ny + 14.0
        if badge_txt:
            bw = max(36.0, estimate_text_width(badge_txt, typo["badge_size"]) + 16.0)
            bh = 20.0
            bx = nx + 12.0
            by = ny + 12.0
            badge_fg = pal["badge_text"] if contrast_ratio(pal["badge_text"], n_badge) >= 4.5 else "#FFFFFF"
            svg_parts.append(
                f'      <rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="10" fill="{n_badge}"/>'
            )
            svg_parts.append(
                f'      <text x="{bx + bw / 2:.1f}" y="{by + 14.0:.1f}" text-anchor="middle" '
                f'font-family="{xml_escape(ff)}" font-size="{typo["badge_size"]}" '
                f'font-weight="700" fill="{badge_fg}">{xml_escape(badge_txt)}</text>'
            )
            content_top = by + bh + 6.0

        if is_hcard:
            total_icons = sum(x["count"] for x in ra)
            icon_col_w = min(130.0, max(icon_box + 16, total_icons * 38.0)) if total_icons > 0 else 0.0
            if total_icons > 0:
                tray_xml, usage = _render_icon_tray(
                    nx + 14.0,
                    content_top,
                    icon_col_w - 8.0,
                    nh - (content_top - ny) - 12.0,
                    nid,
                    stage_id,
                    ra,
                    symbol_ids,
                )
                if tray_xml:
                    svg_parts.append("      " + tray_xml)
                all_usage.extend(usage)
            tx = nx + 18.0 + icon_col_w
            t_svg, th = _render_multiline_text(
                tx, content_top + 2.0, t_lines, ff, typo["node_title_size"], typo["node_title_weight"],
                pal["text_primary"], lh, anchor="start",
            )
            if t_svg:
                svg_parts.append("      " + t_svg)
            if s_lines:
                s_svg, _ = _render_multiline_text(
                    tx, content_top + th + 8.0, s_lines, ff, typo["node_body_size"], typo["body_weight"],
                    pal["text_secondary"], lh, anchor="start",
                )
                svg_parts.append("      " + s_svg)
        else:
            total_icons = sum(x["count"] for x in ra)
            cur_y = content_top
            if total_icons > 0:
                tray_h = (icon_box + 8.0) if total_icons <= 4 else (icon_box * 1.55)
                tray_xml, usage = _render_icon_tray(
                    nx + 12.0, cur_y, nw - 24.0, tray_h, nid, stage_id, ra, symbol_ids,
                )
                if tray_xml:
                    svg_parts.append("      " + tray_xml)
                all_usage.extend(usage)
                cur_y += tray_h + 8.0
            t_svg, th = _render_multiline_text(
                cx, cur_y, t_lines, ff, typo["node_title_size"], typo["node_title_weight"],
                pal["text_primary"], lh, anchor="middle",
            )
            if t_svg:
                svg_parts.append("      " + t_svg)
                cur_y += th + 7.0
            if s_lines:
                s_svg, _ = _render_multiline_text(
                    cx, cur_y, s_lines, ff, typo["node_body_size"], typo["body_weight"],
                    pal["text_secondary"], lh, anchor="middle",
                )
                svg_parts.append("      " + s_svg)

        svg_parts.append("    </g>")
    svg_parts.append("  </g>")

    # Optional explicit freeform annotations (preserved formulas, notes, callouts)
    if annotations:
        svg_parts.append('  <g id="figure-annotations">')
        for ann in annotations:
            ax = float(ann.get("x", margin))
            ay = float(ann.get("y", canvas_h - legend_h - 14.0))
            atext = str(ann.get("text") or "")
            anchor = str(ann.get("anchor") or "start")
            svg_parts.append(
                f'    <text x="{ax:.1f}" y="{ay:.1f}" text-anchor="{anchor}" '
                f'font-family="{xml_escape(ff)}" font-size="{typo["edge_label_size"]}" '
                f'font-weight="{typo["body_weight"]}" fill="{pal["text_secondary"]}">{xml_escape(atext)}</text>'
            )
        svg_parts.append("  </g>")

    # Unified Legend strip (uses data-legend-asset so it never pollutes node asset counts!)
    if show_legend and needed_asset_ids:
        ly = canvas_h - margin - 26.0
        svg_parts.append('  <g id="figure-legend">')
        svg_parts.append(
            f'    <line x1="{margin:.1f}" y1="{ly - 10:.1f}" x2="{canvas_w - margin:.1f}" y2="{ly - 10:.1f}" '
            f'stroke="{pal["panel_stroke"]}" stroke-width="1"/>'
        )
        lx = margin
        svg_parts.append(
            f'    <text x="{lx:.1f}" y="{ly + 14:.1f}" text-anchor="start" '
            f'font-family="{xml_escape(ff)}" font-size="{typo["legend_size"]}" '
            f'font-weight="700" fill="{pal["text_primary"]}">Assets:</text>'
        )
        lx += estimate_text_width("Assets:", typo["legend_size"]) + 16.0
        for aid in needed_asset_ids:
            entry = assets_reg.get(aid, {})
            lbl = str(entry.get("description") or entry.get("semantic_role") or aid)
            sym_id = symbol_ids[aid]
            svg_parts.append(
                f'    <use href="#{xml_escape(sym_id)}" x="{lx:.1f}" y="{ly:.1f}" width="20" height="20" '
                f'data-legend-asset="{xml_escape(aid)}"/>'
            )
            lx += 26.0
            svg_parts.append(
                f'    <text x="{lx:.1f}" y="{ly + 14:.1f}" text-anchor="start" '
                f'font-family="{xml_escape(ff)}" font-size="{typo["legend_size"]}" '
                f'font-weight="{typo["body_weight"]}" fill="{pal["text_secondary"]}">{xml_escape(lbl)}</text>'
            )
            lx += estimate_text_width(lbl, typo["legend_size"]) + 24.0
            if lx > canvas_w - margin - 100.0:
                break
        svg_parts.append("  </g>")

    svg_parts.append("</svg>\n")
    svg_text = "\n".join(svg_parts)

    meta = {
        "figure_id": fig_id,
        "role": fig_spec.get("role", "unified"),
        "orientation": orientation,
        "layout": layout_mode,
        "node_count": len(nodes),
        "width": int(round(canvas_w)),
        "height": int(round(canvas_h)),
        "assets_used": all_usage,
        "preserved_elements": fig_spec.get("preserved_elements", []),
    }
    return svg_text, meta


# ---------------------------------------------------------------------------
# In-Place SVG Style & Asset Restyler (preserves original SVG geometry & text)
# ---------------------------------------------------------------------------

def _parse_svg_css_rules(root: ET.Element) -> Dict[str, Dict[str, str]]:
    """Parse simple selector rules (.class, #id, tag) from <style> blocks inside an SVG."""
    rules: Dict[str, Dict[str, str]] = {}
    for elem in list(root.iter()):
        if elem.tag.split("}", 1)[-1] != "style":
            continue
        css_text = re.sub(r"/\*.*?\*/", "", elem.text or "", flags=re.S)
        for sel_group, body in re.findall(r"([^{}]+)\{([^{}]+)\}", css_text):
            decls: Dict[str, str] = {}
            for item in body.split(";"):
                if ":" not in item:
                    continue
                k, v = item.split(":", 1)
                decls[k.strip().lower()] = v.strip()
            if not decls:
                continue
            for sel in sel_group.split(","):
                s = sel.strip()
                if s:
                    rules.setdefault(s, {}).update(decls)
    return rules


def _apply_terms_to_elem(elem: ET.Element, term_rules: List[Dict[str, str]]) -> int:
    total = 0
    if elem.text:
        new_t, n = normalize_terms_text(elem.text, term_rules)
        if n:
            elem.text = new_t
            total += n
    if elem.tail:
        new_t, n = normalize_terms_text(elem.tail, term_rules)
        if n:
            elem.tail = new_t
            total += n
    return total


def _fit_container_texts_in_svg(
    root: ET.Element,
    size_tiers: List[float],
    strict_sizes: bool,
    canvas_w: float,
    canvas_h: float,
) -> int:
    """
    Auto-wrap & vertically center <text> elements inside host containers (<rect>/<ellipse>/<polygon>,
    resolved via same-<g> or spatial containment under cumulative CTM) whenever text overflows
    its container width or height (e.g. after terminology expansion).
    Respects locked font-size tiers (size_tiers) when stepping down so zero off_tier_sizes occur.
    Returns count of wrapped/adapted <text> elements.
    """
    ctms = compute_element_ctms(root)
    parent_map: Dict[int, ET.Element] = {id(ch): par for par in root.iter() for ch in par}

    def _in_def(el: ET.Element) -> bool:
        cur = el
        while id(cur) in parent_map:
            cur = parent_map[id(cur)]
            if cur.tag.split("}", 1)[-1] in ("defs", "symbol", "marker", "clipPath"):
                return True
        return False

    def _parse_num(raw: Optional[str], default: float = 0.0) -> float:
        if not raw:
            return default
        m = re.match(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+))", str(raw))
        return float(m.group(1)) if m else default

    # 1. Discover host container shapes (node groups first, then standalone non-bg shapes)
    # Each container entry: {key_id, group_elem, shape_elem, shape_tag, local_box, world_box, texts}
    containers: Dict[int, Dict[str, Any]] = {}
    group_to_container: Dict[int, int] = {}

    _LAYER_GROUP_IDS = {
        "figure-edges", "figure-header", "figure-legend",
        "figure-annotations", "figure-panels", "figure-nodes",
    }
    for elem in root.iter():
        if _in_def(elem):
            continue
        tag = elem.tag.split("}", 1)[-1]
        if tag == "g" and not elem.attrib.get("data-asset-id"):
            if (elem.attrib.get("id") or "") in _LAYER_GROUP_IDS:
                continue
            if any(ch.tag.split("}", 1)[-1] == "g" and ch.attrib.get("data-node-id") for ch in elem):
                continue
            shapes = [ch for ch in elem if ch.tag.split("}", 1)[-1] in ("rect", "ellipse", "polygon")]
            if not shapes:
                continue
            best_sh = None
            best_lb = None
            best_wb = None
            best_area = 0.0
            for sh in shapes:
                lb = shape_local_bbox(sh)
                if not lb:
                    continue
                wb = transform_rect_bbox(*lb, ctms.get(id(sh), IDENTITY_MATRIX))
                is_bg = canvas_w > 0 and canvas_h > 0 and wb[2] >= canvas_w * 0.95 and wb[3] >= canvas_h * 0.95
                if not is_bg and wb[2] >= 60.0 and wb[3] >= 32.0 and wb[2] * wb[3] > best_area:
                    best_area = wb[2] * wb[3]
                    best_sh, best_lb, best_wb = sh, lb, wb
            if best_sh is not None and best_lb is not None and best_wb is not None:
                cid = id(best_sh)
                containers[cid] = {
                    "group": elem,
                    "shape": best_sh,
                    "shape_tag": best_sh.tag.split("}", 1)[-1],
                    "local_box": best_lb,
                    "world_box": best_wb,
                    "texts": [],
                }
                group_to_container[id(elem)] = cid

    # Also register standalone non-background shapes not already in containers
    for elem in root.iter():
        if _in_def(elem) or id(elem) in containers:
            continue
        tag = elem.tag.split("}", 1)[-1]
        if tag in ("rect", "ellipse", "polygon"):
            lb = shape_local_bbox(elem)
            if not lb:
                continue
            wb = transform_rect_bbox(*lb, ctms.get(id(elem), IDENTITY_MATRIX))
            is_bg = canvas_w > 0 and canvas_h > 0 and wb[2] >= canvas_w * 0.95 and wb[3] >= canvas_h * 0.95
            if not is_bg and wb[2] >= 60.0 and wb[3] >= 32.0:
                containers[id(elem)] = {
                    "group": parent_map.get(id(elem)),
                    "shape": elem,
                    "shape_tag": tag,
                    "local_box": lb,
                    "world_box": wb,
                    "texts": [],
                }

    # 2. Assign every visible <text> to its host container (same <g> first, then spatial containment)
    for elem in root.iter():
        if _in_def(elem) or elem.tag.split("}", 1)[-1] != "text":
            continue
        full_txt = _join_elem_text(elem)
        if not full_txt:
            continue
        host_cid: Optional[int] = None
        cur = elem
        while id(cur) in parent_map:
            cur = parent_map[id(cur)]
            if id(cur) in group_to_container:
                host_cid = group_to_container[id(cur)]
                break
        if host_cid is None:
            tx = _parse_num(elem.attrib.get("x"), 0.0)
            ty = _parse_num(elem.attrib.get("y"), 0.0)
            wtx, wty = apply_matrix_point(tx, ty, ctms.get(id(elem), IDENTITY_MATRIX))
            best_area = float("inf")
            for cid, cinfo in containers.items():
                bx, by, bw, bh = cinfo["world_box"]
                if bx <= wtx <= bx + bw and by <= wty <= by + bh:
                    area = bw * bh
                    if area < best_area:
                        best_area = area
                        host_cid = cid
        if host_cid is not None:
            containers[host_cid]["texts"].append(elem)

    tiers_sorted = sorted({float(s) for s in size_tiers if s > 0}) or [12.0, 14.0, 20.0]
    adapted_count = 0

    for cid, cinfo in containers.items():
        texts: List[ET.Element] = cinfo["texts"]
        if not texts:
            continue
        sh_tag = cinfo["shape_tag"]
        bx, by, bw, bh = cinfo["world_box"]
        # Use inscribed safe interior for ellipses/polygons
        inset_factor = 0.82 if sh_tag == "ellipse" else (0.86 if sh_tag == "polygon" else 1.0)
        eff_bw = bw * inset_factor
        eff_bh = bh * inset_factor
        pad_x = max(10.0, min(14.0, eff_bw * 0.06))
        inner_w_world = max(40.0, eff_bw - 2.0 * pad_x)

        # Compute text metrics in world space to decide if reflow is needed
        items: List[Dict[str, Any]] = []
        needs_reflow = False
        for t in texts:
            txt_str = _join_elem_text(t)
            if not txt_str:
                continue
            fs = _parse_num(t.attrib.get("font-size"), tiers_sorted[0])
            ff = t.attrib.get("font-family", "")
            fw = str(t.attrib.get("font-weight", ""))
            is_bold = fw in ("700", "bold", "600", "800")
            tmat = ctms.get(id(t), IDENTITY_MATRIX)
            sx = max(1e-6, math.hypot(tmat[0], tmat[1]))
            sy = max(1e-6, math.hypot(tmat[2], tmat[3]))
            tx_loc = _parse_num(t.attrib.get("x"), 0.0)
            ty_loc = _parse_num(t.attrib.get("y"), 0.0)
            wtx, wty = apply_matrix_point(tx_loc, ty_loc, tmat)
            anchor = (t.attrib.get("text-anchor") or "start").strip().lower()

            # Check existing line widths (respecting existing <tspan> lines if already wrapped)
            tspans = [ch for ch in t if ch.tag.split("}", 1)[-1] == "tspan"]
            cur_lines = [
                " ".join("".join(ts.itertext()).split()) for ts in tspans if " ".join("".join(ts.itertext()).split())
            ] if tspans else [txt_str]
            cur_max_w = max(
                (estimate_text_width(ln, fs, bold=is_bold, font_family=ff) * sx for ln in cur_lines),
                default=0.0,
            )
            if anchor == "middle":
                lx, rx = wtx - cur_max_w / 2.0, wtx + cur_max_w / 2.0
            elif anchor == "end":
                lx, rx = wtx - cur_max_w, wtx
            else:
                lx, rx = wtx, wtx + cur_max_w

            # Trigger reflow if line exceeds inner_w_world or grazes container border
            if cur_max_w > inner_w_world or lx < bx + 3.0 or rx > bx + bw - 3.0:
                needs_reflow = True
            items.append(
                {
                    "elem": t,
                    "text": txt_str,
                    "orig_fs": fs,
                    "ff": ff,
                    "bold": is_bold,
                    "sx": sx,
                    "sy": sy,
                    "tmat": tmat,
                    "tx_loc": tx_loc,
                    "ty_loc": ty_loc,
                    "wtx": wtx,
                    "wty": wty,
                    "anchor": anchor,
                }
            )

        if not needs_reflow or not items:
            continue

        # Sort texts top-to-bottom by world y
        items.sort(key=lambda it: it["wty"])

        # Determine top clear boundary below any top-inside <use> icons in the same group
        grp = cinfo["group"]
        top_bound_world = by + (bh - eff_bh) / 2.0 + 6.0
        bot_bound_world = by + bh - (bh - eff_bh) / 2.0 - 6.0
        if grp is not None:
            for ch in grp:
                if ch.tag.split("}", 1)[-1] == "use":
                    ux = _parse_num(ch.attrib.get("x"), 0.0)
                    uy = _parse_num(ch.attrib.get("y"), 0.0)
                    uw = _parse_num(ch.attrib.get("width"), 0.0)
                    uh = _parse_num(ch.attrib.get("height"), 0.0)
                    uwb = transform_rect_bbox(ux, uy, uw, uh, ctms.get(id(ch), IDENTITY_MATRIX))
                    # Only reserve top zone if icon sits in top half of container
                    if uwb[1] + uwb[3] <= by + bh * 0.48:
                        top_bound_world = max(top_bound_world, uwb[1] + uwb[3] + 5.0)

        avail_h_world = max(24.0, bot_bound_world - top_bound_world)

        def _layout_attempt(fs_list: List[float], lh_mult: float, block_gap: float) -> Tuple[List[List[str]], float, bool]:
            wrapped_all: List[List[str]] = []
            total_h = 0.0
            all_width_ok = True
            for idx_it, it in enumerate(items):
                fs_use = fs_list[idx_it]
                local_max_w = inner_w_world / it["sx"]
                lines = wrap_text_lines(
                    it["text"], local_max_w, fs_use, max_lines=0, bold=it["bold"], font_family=it["ff"]
                )
                if not lines:
                    lines = [it["text"]]
                max_lw = max(estimate_text_width(ln, fs_use, bold=it["bold"], font_family=it["ff"]) * it["sx"] for ln in lines)
                if max_lw > bw - 4.0:
                    all_width_ok = False
                wrapped_all.append(lines)
                step_w = fs_use * lh_mult * it["sy"]
                blk_h = fs_use * it["sy"] + max(0, len(lines) - 1) * step_w
                total_h += blk_h
                if idx_it > 0:
                    total_h += block_gap
            return wrapped_all, total_h, all_width_ok

        # Build progressive candidate (fs_list, lh_mult, block_gap) keeping strictly within locked tiers first
        base_fs = [it["orig_fs"] for it in items]
        candidates: List[Tuple[List[float], float, float]] = [
            (base_fs, 1.24, 6.0),
            (base_fs, 1.15, 4.0),
        ]
        # Step down along locked tiers (never introduces off-tier font sizes!)
        for tier_cap in reversed(tiers_sorted):
            capped = [min(f, tier_cap) for f in base_fs]
            if capped != base_fs:
                candidates.append((capped, 1.22, 5.0))
                candidates.append((capped, 1.12, 3.5))
        # Final tightest fit at smallest locked tier
        min_tier = tiers_sorted[0]
        candidates.append(([min(f, min_tier) for f in base_fs], 1.06, 2.5))
        if not strict_sizes and min_tier > 9.0:
            for extra_sz in (10.0, 9.0):
                if extra_sz < min_tier:
                    candidates.append(([min(f, extra_sz) for f in base_fs], 1.12, 3.0))

        chosen_fs = base_fs
        chosen_lh = 1.22
        chosen_gap = 5.0
        chosen_lines: List[List[str]] = []
        chosen_total_h = 0.0
        for fs_cand, lh_cand, gap_cand in candidates:
            w_lines, tot_h, w_ok = _layout_attempt(fs_cand, lh_cand, gap_cand)
            chosen_fs, chosen_lh, chosen_gap, chosen_lines, chosen_total_h = fs_cand, lh_cand, gap_cand, w_lines, tot_h
            if w_ok and tot_h <= avail_h_world:
                break

        # Place the wrapped text stack vertically centered inside [top_bound_world, bot_bound_world]
        # Convert target world y back into each <text>'s local coordinate system cleanly
        start_y_world = top_bound_world + max(0.0, (avail_h_world - chosen_total_h) / 2.0)
        cur_top_w = start_y_world
        center_x_world = bx + bw / 2.0

        for idx_it, it in enumerate(items):
            t_elem: ET.Element = it["elem"]
            lines = chosen_lines[idx_it]
            fs_use = chosen_fs[idx_it]
            sy = it["sy"]
            sx = it["sx"]
            a, b, c, d, e, f = it["tmat"]

            # Update font-size cleanly (attribute + style if present)
            fs_str = f"{fs_use:g}"
            t_elem.attrib["font-size"] = fs_str
            if "style" in t_elem.attrib:
                st_parts = []
                for seg in t_elem.attrib["style"].split(";"):
                    if ":" not in seg:
                        continue
                    sk, sv = seg.split(":", 1)
                    if sk.strip().lower() == "font-size":
                        sv = fs_str
                    st_parts.append(f"{sk.strip()}:{sv.strip()}")
                t_elem.attrib["style"] = ";".join(st_parts)

            # Determine local x (keep centered at box center when middle-anchored or overflowing)
            anchor = it["anchor"]
            if anchor == "middle":
                target_wx = center_x_world
            elif anchor == "end":
                target_wx = bx + bw - pad_x
            else:
                # If start-anchored text would overflow right edge even after wrapping, switch to centered
                max_lw = max(estimate_text_width(ln, fs_use, bold=it["bold"], font_family=it["ff"]) * sx for ln in lines)
                if it["wtx"] + max_lw > bx + bw - 3.0:
                    anchor = "middle"
                    t_elem.attrib["text-anchor"] = "middle"
                    target_wx = center_x_world
                else:
                    target_wx = it["wtx"]

            baseline_w = cur_top_w + fs_use * 0.85 * sy
            # Invert 2D affine matrix (assuming non-singular) to get exact local (x, y)
            det = a * d - b * c
            if abs(det) > 1e-9:
                lx = (d * (target_wx - e) - c * (baseline_w - f)) / det
                ly = (-b * (target_wx - e) + a * (baseline_w - f)) / det
            else:
                lx, ly = it["tx_loc"], it["ty_loc"]

            t_elem.attrib["x"] = f"{lx:.1f}"
            t_elem.attrib["y"] = f"{ly:.1f}"

            # Clear old children & text, write clean single-line text or multi-line <tspan> stack
            for ch in list(t_elem):
                t_elem.remove(ch)
            if len(lines) == 1:
                t_elem.text = lines[0]
            else:
                t_elem.text = None
                step_loc = fs_use * chosen_lh
                for l_idx, ln_txt in enumerate(lines):
                    dy_str = "0" if l_idx == 0 else f"{step_loc:.1f}"
                    ts_el = ET.SubElement(
                        t_elem,
                        f"{{{SVG_NS}}}tspan",
                        {"x": f"{lx:.1f}", "dy": dy_str},
                    )
                    ts_el.text = ln_txt

            step_w = fs_use * chosen_lh * sy
            blk_h = fs_use * sy + max(0, len(lines) - 1) * step_w
            cur_top_w += blk_h + chosen_gap
            adapted_count += 1

    return adapted_count


def restyle_existing_svg(
    src_svg: Path,
    dst_svg: Path,
    style_config: Dict[str, Any],
    asset_mapping: Optional[Dict[str, Any]] = None,
    base_dir: Optional[Path] = None,
    term_rules: Optional[List[Dict[str, str]]] = None,
    figure_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Unify palette, <style> CSS, font-family, font-size tiers, stroke widths, corner radii,
    terminology aliases (terms.csv), and mapped SVG assets in an existing SVG while preserving
    original layout geometry and scientific content.
    """
    ET.register_namespace("", SVG_NS)
    asset_mapping = asset_mapping or {"assets": {}, "stage_to_asset": {}}
    fig_key = figure_id or src_svg.stem
    pre_info = inspect_svg_file(src_svg)

    tree = ET.parse(src_svg)
    root = tree.getroot()

    # Canvas size
    vb = root.attrib.get("viewBox")
    if vb:
        vb_parts = [float(x) for x in re.split(r"[\s,]+", vb.strip())[:4]]
        canvas_w, canvas_h = vb_parts[2], vb_parts[3]
    else:
        canvas_w = float(re.sub(r"[^\d.]", "", root.attrib.get("width", "1200")) or 1200)
        canvas_h = float(re.sub(r"[^\d.]", "", root.attrib.get("height", "600")) or 600)

    pal = style_config["palette"]
    typo = style_config["typography"]
    geom = style_config["geometry"]
    strict = bool(pal.get("strict_palette", False))
    allowed_colors = set(pal.get("allowed_hex_set") or [pal["primary"], pal["secondary"], pal["accent"], pal["node_fill"], pal["node_stroke"], pal["text_primary"], pal["background"], "#FFFFFF"])
    chromatic_targets = list(dict.fromkeys(
        c for c in ([pal["primary"], pal["secondary"], pal["accent"]] + ([] if strict else [pal.get("highlight")]))
        if c
    ))
    exempt = {normalize_color(c) for c in (["#FFFFFF"] if strict else style_config.get("rendering_rules", {}).get("svg_asset_exempt_colors", ["#FFFFFF"]))}

    explicit_sizes = typo.get("explicit_font_sizes")
    if isinstance(explicit_sizes, list) and explicit_sizes:
        size_tiers = sorted({float(s) for s in explicit_sizes if isinstance(s, (int, float))})
    else:
        size_tiers = sorted(
            {
                float(typo["edge_label_size"]),
                float(typo["node_body_size"]),
                float(typo["node_title_size"]),
                float(typo["panel_title_size"]),
                float(typo["title_size"]),
            }
        )

    def map_to_palette(raw: Optional[str], is_stroke: bool, tag: str = "", is_bg: bool = False) -> Optional[str]:
        if raw and raw.strip().lower() == "none":
            return "none"
        nc = normalize_color(raw)
        if not nc:
            return raw
        if is_bg:
            return pal["background"]
        if tag in ("text", "tspan"):
            return pal["text_primary"]
        if tag in ("line", "polyline") and is_stroke:
            return pal["arrow_color"]
        if nc in exempt or nc in allowed_colors:
            return nc
        if is_neutral_color(nc):
            r = int(nc[1:3], 16)
            if r > 238:
                return pal["background"]
            if r > 180:
                return pal["panel_stroke"] if is_stroke else pal["node_fill"]
            if r > 110:
                return pal["text_secondary"]
            return pal["text_primary"]
        r, g, b = int(nc[1:3], 16), int(nc[3:5], 16), int(nc[5:7], 16)
        lum = (r + g + b) / 3.0
        if not is_stroke and lum > 200:
            return pal["node_fill"] if strict else blend_with_white(min(chromatic_targets, key=lambda t: color_distance(nc, t)), 0.88)
        return min(chromatic_targets, key=lambda t: color_distance(nc, t))

    def snap_font_size(raw: Optional[str]) -> Optional[str]:
        if not raw:
            return raw
        m = re.match(r"^\s*([0-9.]+)", str(raw))
        if not m:
            return raw
        val = float(m.group(1))
        nearest = min(size_tiers, key=lambda t: abs(t - val))
        return f"{nearest:g}"

    # 1. Parse and inline <style> CSS rules, then strip <style> blocks so zero legacy CSS leaks
    css_rules = _parse_svg_css_rules(root)
    if css_rules:
        for parent in root.iter():
            for ch in list(parent):
                if ch.tag.split("}", 1)[-1] == "style":
                    parent.remove(ch)

    # 2. Ensure <defs> exists for injected asset symbols
    defs_elem = None
    for child in list(root):
        if child.tag.endswith("defs"):
            defs_elem = child
            break
    if defs_elem is None:
        defs_elem = ET.Element(f"{{{SVG_NS}}}defs")
        root.insert(0, defs_elem)

    # 3. Restyle all elements (inline CSS first, then remap palette, fonts, strokes, corner radii, terms)
    assets_reg = asset_mapping.get("assets", {})
    s2a = asset_mapping.get("stage_to_asset", {})
    req_counts_map = (asset_mapping.get("required_counts") or {}).get(fig_key, {})
    injected_symbols = set()
    terms_replaced = 0

    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1]
        if tag in ("defs", "symbol", "marker"):
            continue

        # Merge matching CSS rules from removed <style> blocks
        merged_css: Dict[str, str] = {}
        if tag in css_rules:
            merged_css.update(css_rules[tag])
        cls_attr = elem.attrib.pop("class", "")
        if cls_attr:
            for cls_name in cls_attr.split():
                if f".{cls_name}" in css_rules:
                    merged_css.update(css_rules[f".{cls_name}"])
                if f"{tag}.{cls_name}" in css_rules:
                    merged_css.update(css_rules[f"{tag}.{cls_name}"])
        el_id = elem.attrib.get("id")
        if el_id and f"#{el_id}" in css_rules:
            merged_css.update(css_rules[f"#{el_id}"])
        for ck, cv in merged_css.items():
            if ck not in elem.attrib and ck in ("fill", "stroke", "stop-color", "stroke-width", "font-family", "font-size", "font-weight"):
                elem.attrib[ck] = cv

        # Detect full-canvas background rect
        is_bg_rect = False
        if tag == "rect":
            rw = float(re.match(r"^\s*([0-9.]+)", elem.attrib.get("width", "0")).group(1)) if re.match(r"^\s*([0-9.]+)", elem.attrib.get("width", "0")) else 0.0
            rh = float(re.match(r"^\s*([0-9.]+)", elem.attrib.get("height", "0")).group(1)) if re.match(r"^\s*([0-9.]+)", elem.attrib.get("height", "0")) else 0.0
            is_bg_rect = canvas_w > 0 and canvas_h > 0 and rw >= canvas_w * 0.95 and rh >= canvas_h * 0.95
            if not is_bg_rect and geom.get("node_corner_radius") is not None:
                cr_str = f"{float(geom['node_corner_radius']):g}"
                elem.attrib["rx"] = cr_str
                if "ry" in elem.attrib:
                    elem.attrib["ry"] = cr_str

        if "fill" in elem.attrib:
            mapped = map_to_palette(elem.attrib["fill"], is_stroke=False, tag=tag, is_bg=is_bg_rect)
            if mapped:
                elem.attrib["fill"] = mapped
        if "stroke" in elem.attrib:
            mapped = map_to_palette(elem.attrib["stroke"], is_stroke=True, tag=tag, is_bg=is_bg_rect)
            if mapped:
                elem.attrib["stroke"] = mapped
        if "stop-color" in elem.attrib:
            mapped = map_to_palette(elem.attrib["stop-color"], is_stroke=False, tag=tag, is_bg=False)
            if mapped:
                elem.attrib["stop-color"] = mapped
        if "stroke-width" in elem.attrib and tag in ("rect", "path", "line", "polyline", "polygon", "circle", "ellipse"):
            sw_val = geom["arrow_stroke_width"] if tag in ("line", "polyline") else geom["node_stroke_width"]
            elem.attrib["stroke-width"] = f"{float(sw_val):g}"
        if tag in ("text", "tspan"):
            elem.attrib["font-family"] = typo["font_family"]
            if "font-size" in elem.attrib:
                elem.attrib["font-size"] = snap_font_size(elem.attrib["font-size"]) or elem.attrib["font-size"]
            elif tag == "text":
                elem.attrib["font-size"] = f"{float(typo['node_body_size']):g}"
            if "fill" not in elem.attrib:
                elem.attrib["fill"] = pal["text_primary"]
            if term_rules:
                terms_replaced += _apply_terms_to_elem(elem, term_rules)
        if "style" in elem.attrib:
            parts = []
            for p in elem.attrib["style"].split(";"):
                if ":" not in p:
                    continue
                k, v = p.split(":", 1)
                kl = k.strip().lower()
                vs = v.strip()
                if kl == "fill":
                    vs = map_to_palette(vs, is_stroke=False, tag=tag, is_bg=is_bg_rect) or vs
                elif kl == "stroke":
                    vs = map_to_palette(vs, is_stroke=True, tag=tag, is_bg=is_bg_rect) or vs
                elif kl == "stop-color":
                    vs = map_to_palette(vs, is_stroke=False, tag=tag, is_bg=False) or vs
                elif kl == "stroke-width":
                    vs = f"{float(geom['node_stroke_width']):g}"
                elif kl == "font-family":
                    vs = typo["font_family"]
                elif kl == "font-size":
                    vs = snap_font_size(vs) or vs
                parts.append(f"{k.strip()}:{vs}")
            elem.attrib["style"] = ";".join(parts)

        # Swap explicit data-replace-asset placeholders
        rep_aid = elem.attrib.get("data-replace-asset")
        if rep_aid and rep_aid in assets_reg:
            entry = assets_reg[rep_aid]
            sym_id, sym_xml = _build_asset_symbol_xml(rep_aid, entry, style_config, base_dir=base_dir)
            if sym_id not in injected_symbols:
                defs_elem.append(ET.fromstring(sym_xml))
                injected_symbols.add(sym_id)
            x = elem.attrib.get("data-x", "0")
            y = elem.attrib.get("data-y", "0")
            w = elem.attrib.get("data-w", str(geom["icon_box_size"]))
            h = elem.attrib.get("data-h", str(geom["icon_box_size"]))
            for ch in list(elem):
                elem.remove(ch)
            ET.SubElement(
                elem,
                f"{{{SVG_NS}}}use",
                {
                    "href": f"#{sym_id}",
                    "x": str(x),
                    "y": str(y),
                    "width": str(w),
                    "height": str(h),
                    "data-asset-id": rep_aid,
                },
            )

    # 4. Annotate node groups (using cumulative world transforms!) & inject mapped SVG assets
    ctms = compute_element_ctms(root)
    usage_records: List[Dict[str, Any]] = []
    node_groups: List[ET.Element] = []
    for elem in root.iter():
        if elem.tag.split("}", 1)[-1] == "g" and (elem.attrib.get("data-stage") or elem.attrib.get("data-stage-id") or elem.attrib.get("id")):
            rects = [ch for ch in elem if ch.tag.split("}", 1)[-1] == "rect"]
            texts = [ch for ch in elem if ch.tag.split("}", 1)[-1] == "text"]
            if rects and texts:
                node_groups.append(elem)

    # Count how many node groups match each asset_id so required_counts distributes accurately
    stage_matches_by_asset: Dict[str, List[ET.Element]] = {}
    world_centers: List[Tuple[float, float]] = []
    for idx, grp in enumerate(node_groups):
        r0 = next(ch for ch in grp if ch.tag.split("}", 1)[-1] == "rect")
        rx0 = float(r0.attrib.get("x", 0))
        ry0 = float(r0.attrib.get("y", 0))
        rw0 = float(r0.attrib.get("width", 0))
        rh0 = float(r0.attrib.get("height", 0))
        rmat = ctms.get(id(r0), ctms.get(id(grp), IDENTITY_MATRIX))
        gx0, gy0, gw0, gh0 = transform_rect_bbox(rx0, ry0, rw0, rh0, rmat)
        nid = grp.attrib.get("data-node-id") or grp.attrib.get("id") or f"node-{idx+1}"
        stage_id = grp.attrib.get("data-stage") or grp.attrib.get("data-stage-id")
        # Enforce cross-series visual unity on every workflow node card container
        if pal.get("node_fill"):
            r0.attrib["fill"] = pal["node_fill"]
        if pal.get("node_stroke"):
            r0.attrib["stroke"] = pal["node_stroke"]
        r0.attrib["stroke-width"] = f"{float(geom['node_stroke_width']):g}"
        if geom.get("node_corner_radius") is not None:
            r0.attrib["rx"] = f"{float(geom['node_corner_radius']):g}"
        grp.attrib["data-node-id"] = nid
        if stage_id:
            grp.attrib["data-stage-id"] = stage_id
        wcx = gx0 + gw0 / 2.0
        wcy = gy0 + gh0 / 2.0
        world_centers.append((wcx, wcy))
        grp.attrib["data-cx"] = f"{wcx:.1f}"
        grp.attrib["data-cy"] = f"{wcy:.1f}"
        grp.attrib["data-bbox"] = f"{gx0:.1f},{gy0:.1f},{gw0:.1f},{gh0:.1f}"

        if stage_id and stage_id in s2a:
            val = s2a[stage_id]
            aid = val.get("asset_id") if isinstance(val, dict) else (val if isinstance(val, str) else None)
            if aid and aid in assets_reg:
                stage_matches_by_asset.setdefault(aid, []).append(grp)

    for aid, grps in stage_matches_by_asset.items():
        total_req = int(req_counts_map.get(aid, len(grps)))
        entry = assets_reg[aid]
        sym_id, sym_xml = _build_asset_symbol_xml(aid, entry, style_config, base_dir=base_dir)
        if sym_id not in injected_symbols:
            defs_elem.append(ET.fromstring(sym_xml))
            injected_symbols.add(sym_id)

        # Distribute required_counts across matching stage groups (first group gets remainder)
        base_cnt = total_req // len(grps)
        rem = total_req % len(grps)
        for g_idx, grp in enumerate(grps):
            cnt = base_cnt + (1 if g_idx < rem else 0)
            if cnt <= 0:
                continue
            r0 = next(ch for ch in grp if ch.tag.split("}", 1)[-1] == "rect")
            rx0 = float(r0.attrib.get("x", 0))
            ry0 = float(r0.attrib.get("y", 0))
            rw0 = float(r0.attrib.get("width", 0))
            rh0 = float(r0.attrib.get("height", 0))
            nid = grp.attrib["data-node-id"]
            stage_id = grp.attrib.get("data-stage-id") or grp.attrib.get("data-stage") or ""

            # Place icons neatly along top-inside or left-inside margin without overlapping texts
            texts = [ch for ch in grp if ch.tag.split("}", 1)[-1] == "text"]
            min_ty = min((float(t.attrib.get("y", ry0 + rh0)) for t in texts), default=ry0 + rh0)
            top_avail = max(0.0, (min_ty - 14.0) - (ry0 + 6.0))
            icon_sz = min(32.0, max(20.0, top_avail if top_avail >= 20.0 else min(28.0, rh0 * 0.28)))
            gap = 4.0
            if top_avail >= 20.0:
                total_w = cnt * icon_sz + (cnt - 1) * gap
                start_x = rx0 + (rw0 - total_w) / 2.0
                iy = ry0 + 6.0
                for inst in range(cnt):
                    ET.SubElement(
                        grp,
                        f"{{{SVG_NS}}}use",
                        {
                            "href": f"#{sym_id}",
                            "x": f"{start_x + inst * (icon_sz + gap):.1f}",
                            "y": f"{iy:.1f}",
                            "width": f"{icon_sz:.1f}",
                            "height": f"{icon_sz:.1f}",
                            "data-asset-id": aid,
                            "data-node-id": nid,
                            "data-stage-id": stage_id,
                            "data-instance": str(inst + 1),
                        },
                    )
            else:
                # Shift texts slightly downward if top space is tight, or place along left margin
                shift_y = max(0.0, (ry0 + 6.0 + icon_sz + 14.0) - min_ty)
                max_ty = max((float(t.attrib.get("y", ry0)) for t in texts), default=ry0)
                if shift_y > 0 and max_ty + shift_y <= ry0 + rh0 - 8.0:
                    for t in texts:
                        t.attrib["y"] = f"{float(t.attrib.get('y', 0)) + shift_y:.1f}"
                    total_w = cnt * icon_sz + (cnt - 1) * gap
                    start_x = rx0 + (rw0 - total_w) / 2.0
                    iy = ry0 + 6.0
                    for inst in range(cnt):
                        ET.SubElement(
                            grp,
                            f"{{{SVG_NS}}}use",
                            {
                                "href": f"#{sym_id}",
                                "x": f"{start_x + inst * (icon_sz + gap):.1f}",
                                "y": f"{iy:.1f}",
                                "width": f"{icon_sz:.1f}",
                                "height": f"{icon_sz:.1f}",
                                "data-asset-id": aid,
                                "data-node-id": nid,
                                "data-stage-id": stage_id,
                                "data-instance": str(inst + 1),
                            },
                        )
                else:
                    # Place stacked neatly on the left side inside card
                    ix = rx0 + 8.0
                    total_h = cnt * icon_sz + (cnt - 1) * gap
                    start_y = ry0 + max(6.0, (rh0 - total_h) / 2.0)
                    for inst in range(cnt):
                        ET.SubElement(
                            grp,
                            f"{{{SVG_NS}}}use",
                            {
                                "href": f"#{sym_id}",
                                "x": f"{ix:.1f}",
                                "y": f"{start_y + inst * (icon_sz + gap):.1f}",
                                "width": f"{icon_sz:.1f}",
                                "height": f"{icon_sz:.1f}",
                                "data-asset-id": aid,
                                "data-node-id": nid,
                                "data-stage-id": stage_id,
                                "data-instance": str(inst + 1),
                            },
                        )
            usage_records.append({"node_id": nid, "stage_id": stage_id, "asset_id": aid, "count": cnt})

    # 5. Auto-wrap & center any container <text> elements that overflow after term expansion or font snapping
    strict_sizes = bool(typo.get("strict_font_sizes", False))
    wrapped_texts = _fit_container_texts_in_svg(root, size_tiers, strict_sizes, canvas_w, canvas_h)

    # Record orientation on root <svg> (preferring world-space transformed node centers)
    orient = pre_info.get("inferred_orientation") or pre_info.get("declared_orientation") or "horizontal"
    if len(world_centers) >= 2:
        xs = [pt[0] for pt in world_centers]
        ys = [pt[1] for pt in world_centers]
        x_span = max(xs) - min(xs)
        y_span = max(ys) - min(ys)
        if x_span > y_span * 1.25:
            orient = "horizontal"
        elif y_span > x_span * 1.25:
            orient = "vertical"
        else:
            orient = "grid_or_cyclic"
    root.attrib["data-orientation"] = orient
    root.attrib["data-series-id"] = str(style_config.get("series_id", "scientific-series"))

    dst_svg.parent.mkdir(parents=True, exist_ok=True)
    xml_out = ET.tostring(root, encoding="unicode")
    write_text(dst_svg, '<?xml version="1.0" encoding="UTF-8"?>\n' + xml_out + "\n")
    post_info = inspect_svg_file(dst_svg)
    post_info["terms_replaced"] = terms_replaced
    post_info["wrapped_texts"] = wrapped_texts
    post_info["assets_used"] = usage_records
    post_info["orientation"] = orient
    return post_info


# ---------------------------------------------------------------------------
# Multi-Backend SVG -> PNG Rasterizer
# ---------------------------------------------------------------------------

def _rasterize_with_pycairo_fallback(svg_path: Path, png_path: Path, scale: float = 2.0) -> Tuple[bool, str]:
    """
    Lightweight pure-Python SVG-subset rasterizer using pycairo (+ Pillow for embedded PNGs).
    Handles rects, lines, paths (M/L/H/V/C/Q/Z), polygons, circles, ellipses, texts/tspans,
    and <symbol>/<use> icons emitted by compose_figure_svg.
    """
    try:
        import cairo  # type: ignore
    except Exception as exc:
        return False, f"pycairo unavailable: {exc}"

    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
        vb = root.attrib.get("viewBox")
        if vb:
            _, _, vw, vh = [float(x) for x in re.split(r"[\s,]+", vb.strip())[:4]]
        else:
            vw = float(re.sub(r"[^\d.]", "", root.attrib.get("width", "1200")) or 1200)
            vh = float(re.sub(r"[^\d.]", "", root.attrib.get("height", "600")) or 600)

        pw, ph = max(1, int(round(vw * scale))), max(1, int(round(vh * scale)))
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, pw, ph)
        ctx = cairo.Context(surface)
        ctx.scale(scale, scale)

        # Collect symbols
        symbols: Dict[str, ET.Element] = {}
        for el in root.iter():
            if el.tag.endswith("symbol") and el.attrib.get("id"):
                symbols[el.attrib["id"]] = el

        def set_color(c_str: Optional[str]) -> bool:
            nc = normalize_color(c_str)
            if not nc:
                return False
            r, g, b = int(nc[1:3], 16) / 255.0, int(nc[3:5], 16) / 255.0, int(nc[5:7], 16) / 255.0
            ctx.set_source_rgb(r, g, b)
            return True

        def draw_rounded_rect(x: float, y: float, w: float, h: float, r: float) -> None:
            r = min(r, w / 2.0, h / 2.0)
            ctx.new_sub_path()
            ctx.arc(x + w - r, y + r, r, -math.pi / 2, 0)
            ctx.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
            ctx.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
            ctx.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
            ctx.close_path()

        def trace_path_d(d: str) -> Tuple[Optional[Tuple[float, float]], Optional[Tuple[float, float]]]:
            tokens = re.findall(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)", d)
            idx = 0
            cmd = ""
            cx = cy = 0.0
            prev_pt: Optional[Tuple[float, float]] = None
            last_pt: Optional[Tuple[float, float]] = None
            ctx.new_path()
            while idx < len(tokens):
                tok = tokens[idx]
                if tok.isalpha():
                    cmd = tok
                    idx += 1
                    if cmd in ("Z", "z"):
                        ctx.close_path()
                    continue
                if cmd == "M":
                    cx, cy = float(tokens[idx]), float(tokens[idx + 1])
                    idx += 2
                    ctx.move_to(cx, cy)
                    last_pt = (cx, cy)
                    cmd = "L"
                elif cmd == "L":
                    prev_pt = (cx, cy)
                    cx, cy = float(tokens[idx]), float(tokens[idx + 1])
                    idx += 2
                    ctx.line_to(cx, cy)
                    last_pt = (cx, cy)
                elif cmd == "H":
                    prev_pt = (cx, cy)
                    cx = float(tokens[idx])
                    idx += 1
                    ctx.line_to(cx, cy)
                    last_pt = (cx, cy)
                elif cmd == "V":
                    prev_pt = (cx, cy)
                    cy = float(tokens[idx])
                    idx += 1
                    ctx.line_to(cx, cy)
                    last_pt = (cx, cy)
                elif cmd == "C":
                    x1, y1 = float(tokens[idx]), float(tokens[idx + 1])
                    x2, y2 = float(tokens[idx + 2]), float(tokens[idx + 3])
                    x3, y3 = float(tokens[idx + 4]), float(tokens[idx + 5])
                    idx += 6
                    prev_pt = (x2, y2)
                    ctx.curve_to(x1, y1, x2, y2, x3, y3)
                    cx, cy = x3, y3
                    last_pt = (cx, cy)
                elif cmd == "Q":
                    qx, qy = float(tokens[idx]), float(tokens[idx + 1])
                    x2, y2 = float(tokens[idx + 2]), float(tokens[idx + 3])
                    idx += 4
                    c1x, c1y = cx + 2.0 / 3.0 * (qx - cx), cy + 2.0 / 3.0 * (qy - cy)
                    c2x, c2y = x2 + 2.0 / 3.0 * (qx - x2), y2 + 2.0 / 3.0 * (qy - y2)
                    prev_pt = (qx, qy)
                    ctx.curve_to(c1x, c1y, c2x, c2y, x2, y2)
                    cx, cy = x2, y2
                    last_pt = (cx, cy)
                elif cmd == "A":
                    # Simplified arc fallback: straight segment to arc endpoint
                    prev_pt = (cx, cy)
                    cx, cy = float(tokens[idx + 5]), float(tokens[idx + 6])
                    idx += 7
                    ctx.line_to(cx, cy)
                    last_pt = (cx, cy)
                else:
                    idx += 1
            return prev_pt, last_pt

        def render_elem(el: ET.Element) -> None:
            tag = el.tag.split("}", 1)[-1]
            if tag in ("defs", "marker", "symbol"):
                return
            fill = el.attrib.get("fill")
            stroke = el.attrib.get("stroke")
            sw = float(el.attrib.get("stroke-width", "1.5") or 1.5)
            dash = el.attrib.get("stroke-dasharray")

            if tag == "g":
                t_attr = el.attrib.get("transform")
                if t_attr:
                    a, b, c, d, e, f = parse_svg_transform(t_attr)
                    ctx.save()
                    ctx.transform(cairo.Matrix(a, b, c, d, e, f))
                    for ch in el:
                        render_elem(ch)
                    ctx.restore()
                else:
                    for ch in el:
                        render_elem(ch)
                return

            if tag == "rect":
                x = float(el.attrib.get("x", 0))
                y = float(el.attrib.get("y", 0))
                w = float(el.attrib.get("width", 0))
                h = float(el.attrib.get("height", 0))
                rx = float(el.attrib.get("rx", 0))
                ctx.new_path()
                draw_rounded_rect(x, y, w, h, rx)
                if set_color(fill):
                    ctx.fill_preserve()
                if set_color(stroke):
                    ctx.set_line_width(sw)
                    ctx.set_dash([float(v) for v in dash.split(",")] if dash else [])
                    ctx.stroke()
                else:
                    ctx.new_path()
                ctx.set_dash([])
            elif tag == "circle":
                cx = float(el.attrib.get("cx", 0))
                cy = float(el.attrib.get("cy", 0))
                r = float(el.attrib.get("r", 0))
                ctx.new_path()
                ctx.arc(cx, cy, r, 0, 2 * math.pi)
                if set_color(fill):
                    ctx.fill_preserve()
                if set_color(stroke):
                    ctx.set_line_width(sw)
                    ctx.stroke()
                else:
                    ctx.new_path()
            elif tag == "ellipse":
                cx = float(el.attrib.get("cx", 0))
                cy = float(el.attrib.get("cy", 0))
                rx = float(el.attrib.get("rx", 1))
                ry = float(el.attrib.get("ry", 1))
                ctx.new_path()
                ctx.save()
                ctx.translate(cx, cy)
                ctx.scale(rx, ry)
                ctx.arc(0, 0, 1.0, 0, 2 * math.pi)
                ctx.restore()
                if set_color(fill):
                    ctx.fill_preserve()
                if set_color(stroke):
                    ctx.set_line_width(sw)
                    ctx.stroke()
                else:
                    ctx.new_path()
            elif tag == "line":
                x1, y1 = float(el.attrib.get("x1", 0)), float(el.attrib.get("y1", 0))
                x2, y2 = float(el.attrib.get("x2", 0)), float(el.attrib.get("y2", 0))
                ctx.new_path()
                ctx.move_to(x1, y1)
                ctx.line_to(x2, y2)
                if set_color(stroke):
                    ctx.set_line_width(sw)
                    ctx.stroke()
                else:
                    ctx.new_path()
            elif tag == "polygon":
                pts = [float(v) for v in re.split(r"[\s,]+", el.attrib.get("points", "").strip()) if v]
                if len(pts) >= 4:
                    ctx.new_path()
                    ctx.move_to(pts[0], pts[1])
                    for i in range(2, len(pts) - 1, 2):
                        ctx.line_to(pts[i], pts[i + 1])
                    ctx.close_path()
                    if set_color(fill):
                        ctx.fill_preserve()
                    if set_color(stroke):
                        ctx.set_line_width(sw)
                        ctx.stroke()
                    else:
                        ctx.new_path()
            elif tag == "path":
                d = el.attrib.get("d", "")
                if d:
                    prev_pt, last_pt = trace_path_d(d)
                    if fill and fill != "none" and set_color(fill):
                        ctx.fill_preserve()
                    if set_color(stroke):
                        ctx.set_line_width(sw)
                        ctx.set_dash([float(v) for v in dash.split(",")] if dash else [])
                        ctx.stroke()
                    else:
                        ctx.new_path()
                    ctx.set_dash([])
                    # Draw arrowhead if marker-end is set
                    if el.attrib.get("marker-end") and prev_pt and last_pt:
                        ang = math.atan2(last_pt[1] - prev_pt[1], last_pt[0] - prev_pt[0])
                        alen = 9.0
                        if set_color(stroke or "#334155"):
                            ctx.move_to(last_pt[0], last_pt[1])
                            ctx.line_to(last_pt[0] - alen * math.cos(ang - 0.42), last_pt[1] - alen * math.sin(ang - 0.42))
                            ctx.line_to(last_pt[0] - alen * math.cos(ang + 0.42), last_pt[1] - alen * math.sin(ang + 0.42))
                            ctx.close_path()
                            ctx.fill()
            elif tag == "image":
                href = el.attrib.get("href") or el.attrib.get(f"{{{SVG_NS}}}href") or ""
                if href.startswith("data:image/"):
                    try:
                        from PIL import Image  # type: ignore

                        raw_b = base64.b64decode(href.split(",", 1)[1])
                        im = Image.open(io.BytesIO(raw_b)).convert("RGBA")
                        # Convert RGBA to premultiplied BGRA for Cairo ARGB32
                        arr = bytearray(im.width * im.height * 4)
                        px = im.tobytes()
                        for i in range(0, len(px), 4):
                            r, g, b, a = px[i], px[i + 1], px[i + 2], px[i + 3]
                            arr[i] = (b * a) // 255
                            arr[i + 1] = (g * a) // 255
                            arr[i + 2] = (r * a) // 255
                            arr[i + 3] = a
                        img_surf = cairo.ImageSurface.create_for_data(arr, cairo.FORMAT_ARGB32, im.width, im.height)
                        ix = float(el.attrib.get("x", 0))
                        iy = float(el.attrib.get("y", 0))
                        iw = float(el.attrib.get("width", im.width))
                        ih = float(el.attrib.get("height", im.height))
                        ctx.save()
                        ctx.translate(ix, iy)
                        ctx.scale(iw / max(im.width, 1), ih / max(im.height, 1))
                        ctx.set_source_surface(img_surf, 0, 0)
                        ctx.paint()
                        ctx.restore()
                    except Exception:
                        pass
            elif tag == "use":
                href = (el.attrib.get("href") or "").lstrip("#")
                sym = symbols.get(href)
                if sym is not None:
                    ux = float(el.attrib.get("x", 0))
                    uy = float(el.attrib.get("y", 0))
                    uw = float(el.attrib.get("width", 48))
                    uh = float(el.attrib.get("height", 48))
                    svb = sym.attrib.get("viewBox", "0 0 64 64")
                    sx0, sy0, sw0, sh0 = [float(v) for v in re.split(r"[\s,]+", svb.strip())[:4]]
                    sc = min(uw / max(sw0, 1.0), uh / max(sh0, 1.0))
                    ox = ux + (uw - sw0 * sc) / 2.0
                    oy = uy + (uh - sh0 * sc) / 2.0
                    ctx.save()
                    ctx.translate(ox, oy)
                    ctx.scale(sc, sc)
                    ctx.translate(-sx0, -sy0)
                    for ch in sym:
                        render_elem(ch)
                    ctx.restore()
            elif tag == "text":
                fs = float(el.attrib.get("font-size", 13))
                weight = cairo.FONT_WEIGHT_BOLD if str(el.attrib.get("font-weight", "")) in ("700", "bold", "600") else cairo.FONT_WEIGHT_NORMAL
                ctx.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, weight)
                ctx.set_font_size(fs)
                if not set_color(fill or "#1E293B"):
                    ctx.set_source_rgb(0.12, 0.16, 0.23)
                anchor = el.attrib.get("text-anchor", "start")
                tx = float(el.attrib.get("x", 0))
                ty = float(el.attrib.get("y", 0))
                tspans = [ch for ch in el if ch.tag.endswith("tspan")]
                if tspans:
                    cur_y = ty
                    for ts in tspans:
                        txt = ts.text or ""
                        dx_x = float(ts.attrib.get("x", tx))
                        dy = float(ts.attrib.get("dy", 0))
                        cur_y += dy
                        ext = ctx.text_extents(txt)
                        draw_x = dx_x - (ext.width / 2.0 if anchor == "middle" else (ext.width if anchor == "end" else 0.0))
                        ctx.move_to(draw_x, cur_y)
                        ctx.show_text(txt)
                else:
                    txt = "".join(el.itertext()).strip()
                    if txt:
                        ext = ctx.text_extents(txt)
                        draw_x = tx - (ext.width / 2.0 if anchor == "middle" else (ext.width if anchor == "end" else 0.0))
                        ctx.move_to(draw_x, ty)
                        ctx.show_text(txt)

        for child in root:
            render_elem(child)

        png_path.parent.mkdir(parents=True, exist_ok=True)
        surface.write_to_png(str(png_path))
        return png_path.exists() and png_path.stat().st_size > 0, "python:pycairo-fallback"
    except Exception as exc:
        return False, f"pycairo fallback error: {exc}"


def rasterize_svg_to_png(svg_path: Path, png_path: Path, dpi: int = 200) -> Dict[str, Any]:
    """Rasterize editable SVG to PNG preview using best available renderer."""
    png_path.parent.mkdir(parents=True, exist_ok=True)
    scale = max(1.0, dpi / 96.0)
    errors: List[str] = []

    # 1. rsvg-convert
    if shutil.which("rsvg-convert"):
        try:
            proc = subprocess.run(
                ["rsvg-convert", "-d", str(dpi), "-p", str(dpi), "-o", str(png_path), str(svg_path)],
                capture_output=True, text=True, timeout=60, check=False,
            )
            if proc.returncode == 0 and png_path.exists() and png_path.stat().st_size > 0:
                return {"ok": True, "backend": "rsvg-convert", "png_path": str(png_path), "image_info": inspect_image_file(png_path)}
            errors.append(f"rsvg-convert: {(proc.stderr or proc.stdout).strip()[:200]}")
        except Exception as exc:
            errors.append(f"rsvg-convert: {exc}")

    # 2. cairosvg
    try:
        import cairosvg  # type: ignore

        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), scale=scale)
        if png_path.exists() and png_path.stat().st_size > 0:
            return {"ok": True, "backend": "python:cairosvg", "png_path": str(png_path), "image_info": inspect_image_file(png_path)}
    except Exception as exc:
        errors.append(f"cairosvg: {exc}")

    # 3. resvg
    if shutil.which("resvg"):
        try:
            proc = subprocess.run(
                ["resvg", "--dpi", str(dpi), str(svg_path), str(png_path)],
                capture_output=True, text=True, timeout=60, check=False,
            )
            if proc.returncode == 0 and png_path.exists() and png_path.stat().st_size > 0:
                return {"ok": True, "backend": "resvg", "png_path": str(png_path), "image_info": inspect_image_file(png_path)}
            errors.append(f"resvg: {(proc.stderr or proc.stdout).strip()[:200]}")
        except Exception as exc:
            errors.append(f"resvg: {exc}")

    # 4. inkscape
    if shutil.which("inkscape"):
        try:
            proc = subprocess.run(
                ["inkscape", str(svg_path), "--export-type=png", f"--export-dpi={dpi}", f"--export-filename={png_path}"],
                capture_output=True, text=True, timeout=90, check=False,
            )
            if proc.returncode == 0 and png_path.exists() and png_path.stat().st_size > 0:
                return {"ok": True, "backend": "inkscape", "png_path": str(png_path), "image_info": inspect_image_file(png_path)}
            errors.append(f"inkscape: {(proc.stderr or proc.stdout).strip()[:200]}")
        except Exception as exc:
            errors.append(f"inkscape: {exc}")

    # 5. ImageMagick (guard against Windows System32/convert.exe)
    for mag in ("magick", "convert"):
        found_mag = shutil.which(mag)
        if not found_mag:
            continue
        if mag == "convert" and (sys.platform == "win32" or "system32" in found_mag.lower()):
            continue
        try:
            proc = subprocess.run(
                [found_mag, "-density", str(dpi), str(svg_path), str(png_path)],
                capture_output=True, text=True, timeout=60, check=False,
            )
            if proc.returncode == 0 and png_path.exists() and png_path.stat().st_size > 0:
                return {"ok": True, "backend": mag, "png_path": str(png_path), "image_info": inspect_image_file(png_path)}
        except Exception as exc:
            errors.append(f"{mag}: {exc}")

    # 6. pycairo fallback
    ok, msg = _rasterize_with_pycairo_fallback(svg_path, png_path, scale=scale)
    if ok:
        return {"ok": True, "backend": msg, "png_path": str(png_path), "image_info": inspect_image_file(png_path)}
    errors.append(msg)

    # 7. Headless Chromium / Edge browser screenshot fallback
    probed = probe_svg_renderers().get("details", {})
    for bname in ("chromium", "google-chrome", "chromium-browser", "msedge"):
        bpath = probed.get(bname)
        if not bpath:
            continue
        try:
            sinfo = inspect_svg_file(svg_path)
            vw = int(math.ceil(sinfo.get("width") or 1200))
            vh = int(math.ceil(sinfo.get("height") or 600))
            with tempfile.TemporaryDirectory(prefix="svg2png_") as td:
                tdp = Path(td)
                html_path = tdp / "render.html"
                svg_content = svg_path.read_text(encoding="utf-8")
                html_path.write_text(
                    f"<!doctype html><html><head><meta charset='utf-8'>"
                    f"<style>html,body{{margin:0;padding:0;width:{vw}px;height:{vh}px;overflow:hidden;background:#fff;}}"
                    f"svg{{display:block;width:{vw}px;height:{vh}px;}}</style></head>"
                    f"<body>{svg_content}</body></html>",
                    encoding="utf-8",
                )
                cmd = [
                    bpath,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-sandbox",
                    "--hide-scrollbars",
                    f"--force-device-scale-factor={min(2.0, round(scale, 2))}",
                    f"--window-size={vw},{vh}",
                    f"--screenshot={png_path.resolve()}",
                    html_path.resolve().as_uri(),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
                if proc.returncode == 0 and png_path.exists() and png_path.stat().st_size > 0:
                    return {"ok": True, "backend": f"headless:{bname}", "png_path": str(png_path), "image_info": inspect_image_file(png_path)}
                errors.append(f"{bname}: {(proc.stderr or proc.stdout).strip()[:200]}")
        except Exception as exc:
            errors.append(f"{bname}: {exc}")

    return {"ok": False, "backend": None, "png_path": str(png_path), "errors": errors}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _apply_terms_to_plan(plan: Dict[str, Any], term_rules: List[Dict[str, str]]) -> None:
    if not term_rules:
        return
    for fig in plan.get("figures", []):
        for k in ("title", "subtitle"):
            if isinstance(fig.get(k), str):
                fig[k], _ = normalize_terms_text(fig[k], term_rules)
        for n in fig.get("nodes", []):
            for k in ("label", "sublabel", "badge"):
                if isinstance(n.get(k), str):
                    n[k], _ = normalize_terms_text(n[k], term_rules)
        for e in fig.get("edges", []):
            if isinstance(e.get("label"), str):
                e["label"], _ = normalize_terms_text(e["label"], term_rules)
        if isinstance(fig.get("preserved_elements"), list):
            fig["preserved_elements"] = [
                normalize_terms_text(str(x), term_rules)[0] for x in fig["preserved_elements"]
            ]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Render unified scientific figure series SVGs and PNG previews.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_uni = sub.add_parser("unify-series", help="Unify a batch of existing input SVGs in-place, emit series_plan.json + render_manifest.json + PNG previews.")
    p_uni.add_argument("--inputs", nargs="+", required=True, help="Input figure SVG paths (e.g., series_a.svg series_b.svg)")
    p_uni.add_argument("--style", required=True, help="Path to style_config.json")
    p_uni.add_argument("--mapping", default=None, help="Optional path to asset_mapping.json")
    p_uni.add_argument("--terms", default=None, help="Optional path to terms.csv for terminology normalization")
    p_uni.add_argument("--out", required=True, help="Output directory (default SVGs placed at <out>/figures/<stem>.svg or <out>/<stem>.svg with --flat-out)")
    p_uni.add_argument("--work", required=True, help="Work directory to write series_plan.json and render_manifest.json")
    p_uni.add_argument("--base-dir", default=None, help="Base directory for relative asset paths")
    p_uni.add_argument("--flat-out", action="store_true", help="Write <stem>.svg / <stem>.png directly under --out root instead of --out/figures/")
    p_uni.add_argument("--png", action="store_true", help="Also rasterize PNG previews")
    p_uni.add_argument("--dpi", type=int, default=200)

    p_comp = sub.add_parser("compose", help="Compose all figures in series_plan.json.")
    p_comp.add_argument("--plan", required=True, help="Path to series_plan.json")
    p_comp.add_argument(
        "--plan-patch",
        default=None,
        help="Optional compact (<1.5 KB) JSON patch file to override/add a single figure or node text without rewriting the full plan",
    )
    p_comp.add_argument(
        "--save-merged-plan",
        default=None,
        help="Optional output path to persist the patched plan (defaults to <work>/series_plan_patched.json when --plan-patch is used)",
    )
    p_comp.add_argument("--style", required=True, help="Path to style_config.json")
    p_comp.add_argument("--mapping", default=None, help="Optional path to asset_mapping.json")
    p_comp.add_argument("--terms", default=None, help="Optional path to terms.csv")
    p_comp.add_argument("--out", required=True, help="Output directory for generated SVGs & PNGs")
    p_comp.add_argument("--work", default=None, help="Optional work directory to write render_manifest.json")
    p_comp.add_argument("--base-dir", default=None, help="Base directory for relative asset paths")
    p_comp.add_argument("--png", action="store_true", help="Also rasterize PNG previews")
    p_comp.add_argument("--dpi", type=int, default=200, help="PNG preview DPI (default: 200)")

    p_re = sub.add_parser("restyle-svg", help="Restyle an existing SVG in-place.")
    p_re.add_argument("--src", required=True)
    p_re.add_argument("--dst", required=True)
    p_re.add_argument("--style", required=True)
    p_re.add_argument("--mapping", default=None)
    p_re.add_argument("--terms", default=None)
    p_re.add_argument("--base-dir", default=None)
    p_re.add_argument("--figure-id", default=None)
    p_re.add_argument("--png", default=None, help="Optional output PNG preview path")
    p_re.add_argument("--dpi", type=int, default=200)

    p_ras = sub.add_parser("rasterize", help="Rasterize one SVG to PNG.")
    p_ras.add_argument("--svg", required=True)
    p_ras.add_argument("--png", required=True)
    p_ras.add_argument("--dpi", type=int, default=200)

    args = ap.parse_args(argv)

    if args.cmd == "unify-series":
        style = read_json(args.style)
        mapping = read_json(args.mapping) if args.mapping and Path(args.mapping).exists() else {
            "schema_version": "series-asset-mapping/v1",
            "series_id": style.get("series_id", "scientific-series"),
            "locked": True,
            "assets": {},
            "stage_to_asset": {},
            "figure_asset_usage": {},
        }
        term_rules = load_terms_csv(args.terms) if args.terms else []
        out_dir = Path(args.out)
        work_dir = Path(args.work)
        out_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        base_dir = Path(args.base_dir) if args.base_dir else Path(args.inputs[0]).resolve().parent

        figures_out: List[Dict[str, Any]] = []
        plan_figures: List[Dict[str, Any]] = []
        mapping.setdefault("figure_asset_usage", {})

        for raw_in in args.inputs:
            src_svg = Path(raw_in)
            fid = src_svg.stem
            svg_rel = f"{fid}.svg" if args.flat_out else f"figures/{fid}.svg"
            png_rel = f"{fid}.png" if args.flat_out else f"figures/{fid}.png"
            svg_path = out_dir / svg_rel
            png_path = out_dir / png_rel

            pre = inspect_svg_file(src_svg)
            post = restyle_existing_svg(
                src_svg,
                svg_path,
                style,
                mapping,
                base_dir=base_dir,
                term_rules=term_rules,
                figure_id=fid,
            )
            mapping["figure_asset_usage"][fid] = post.get("assets_used", [])

            # Build accurate ground-truth plan entry for audit_series.py
            preserved = [normalize_terms_text(t, term_rules)[0] if term_rules else t for t in pre.get("texts", [])]
            plan_nodes = []
            for g in pre.get("stage_groups", []):
                lbls = [normalize_terms_text(t, term_rules)[0] if term_rules else t for t in g.get("texts", [])]
                node_entry: Dict[str, Any] = {
                    "id": g["node_id"],
                    "stage_id": g.get("stage_id"),
                    "label": lbls[0] if lbls else g["node_id"],
                }
                if len(lbls) > 1:
                    node_entry["sublabel"] = " ".join(lbls[1:])
                # Record exact asset count injected on this node
                node_assets = [
                    {"asset_id": u["asset_id"], "count": u["count"]}
                    for u in post.get("assets_used", [])
                    if u.get("node_id") == g["node_id"]
                ]
                if node_assets:
                    node_entry["assets"] = node_assets
                plan_nodes.append(node_entry)

            plan_figures.append({
                "figure_id": fid,
                "role": "unified",
                "source_svg": str(src_svg),
                "orientation": post.get("orientation", "horizontal"),
                "layout": "in_place_svg",
                "expected_node_count": len(pre.get("nodes", [])),
                "nodes": plan_nodes,
                "preserved_elements": preserved,
                "output_svg": svg_rel,
                "output_png": png_rel,
                "render_png": bool(args.png),
            })

            rec: Dict[str, Any] = {
                "figure_id": fid,
                "role": "unified",
                "orientation": post.get("orientation", "horizontal"),
                "layout": "in_place_svg",
                "node_count": len(post.get("nodes", [])),
                "width": int(round(post.get("width") or 0)),
                "height": int(round(post.get("height") or 0)),
                "assets_used": post.get("assets_used", []),
                "preserved_elements": preserved,
                "terms_replaced": post.get("terms_replaced", 0),
                "svg_path": svg_rel,
                "svg_abs_path": str(svg_path.resolve()),
                "png_path": None,
                "png_status": "not_requested",
                "rasterizer": None,
            }
            if args.png:
                ras = rasterize_svg_to_png(svg_path, png_path, dpi=args.dpi)
                if ras["ok"]:
                    rec["png_path"] = png_rel
                    rec["png_abs_path"] = str(png_path.resolve())
                    rec["png_status"] = "rendered"
                    rec["rasterizer"] = ras["backend"]
                    rec["png_info"] = ras.get("image_info")
                else:
                    rec["png_status"] = "failed"
                    rec["png_errors"] = ras.get("errors", [])
            figures_out.append(rec)
            print(
                f"[render_series:unify] {fid}: svg={svg_rel} nodes={rec['node_count']} "
                f"orientation={rec['orientation']} terms_fixed={rec['terms_replaced']} "
                f"assets={len(rec['assets_used'])} png={rec['png_status']}({rec['rasterizer']})"
            )

        if args.mapping:
            write_json(args.mapping, mapping)
        else:
            write_json(work_dir / "asset_mapping.json", mapping)

        write_json(work_dir / "series_plan.json", {"series_id": style.get("series_id"), "figures": plan_figures})
        write_json(work_dir / "render_manifest.json", {
            "schema_version": "series-render-manifest/v1",
            "series_id": style.get("series_id"),
            "figures": figures_out,
            "renderers_probed": probe_svg_renderers(),
        })
        return 0

    if args.cmd == "compose":
        plan = read_json(args.plan)
        merged_plan_path: Optional[str] = None
        if args.plan_patch:
            patch_data = read_json(args.plan_patch)
            plan = apply_plan_patch(plan, patch_data)
            if args.save_merged_plan:
                mp = Path(args.save_merged_plan)
            elif args.work:
                mp = Path(args.work) / "series_plan_patched.json"
            else:
                mp = Path(args.out) / "series_plan_patched.json"
            write_json(mp, plan)
            merged_plan_path = str(mp)
            print(f"[render_series] applied --plan-patch {args.plan_patch} -> merged_plan={mp}")
        style = read_json(args.style)
        term_rules = load_terms_csv(args.terms) if args.terms else []
        if term_rules:
            _apply_terms_to_plan(plan, term_rules)
        mapping = read_json(args.mapping) if args.mapping and Path(args.mapping).exists() else {
            "schema_version": "series-asset-mapping/v1",
            "series_id": style.get("series_id", "scientific-series"),
            "locked": True,
            "assets": {},
            "stage_to_asset": {},
            "figure_asset_usage": {},
        }
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        base_dir = Path(args.base_dir) if args.base_dir else Path(args.plan).resolve().parent

        figures_out: List[Dict[str, Any]] = []
        mapping.setdefault("figure_asset_usage", {})

        for fig in plan.get("figures", []):
            fid = str(fig.get("figure_id") or f"fig_{len(figures_out) + 1}")
            svg_rel = fig.get("output_svg") or f"figures/{fid}.svg"
            png_rel = fig.get("output_png") or f"figures/{fid}.png"
            svg_path = out_dir / svg_rel
            png_path = out_dir / png_rel

            svg_text, meta = compose_figure_svg(fig, style, mapping, base_dir=base_dir)
            write_text(svg_path, svg_text)
            mapping["figure_asset_usage"][fid] = meta["assets_used"]

            rec: Dict[str, Any] = {
                **meta,
                "svg_path": svg_rel,
                "svg_abs_path": str(svg_path.resolve()),
                "png_path": None,
                "png_status": "not_requested",
                "rasterizer": None,
            }
            want_png = args.png or bool(fig.get("render_png", False))
            if want_png:
                ras = rasterize_svg_to_png(svg_path, png_path, dpi=args.dpi)
                if ras["ok"]:
                    rec["png_path"] = png_rel
                    rec["png_abs_path"] = str(png_path.resolve())
                    rec["png_status"] = "rendered"
                    rec["rasterizer"] = ras["backend"]
                    rec["png_info"] = ras.get("image_info")
                else:
                    rec["png_status"] = "failed"
                    rec["png_errors"] = ras.get("errors", [])
            figures_out.append(rec)
            print(
                f"[render_series] {fid}: svg={svg_rel} nodes={meta['node_count']} "
                f"orientation={meta['orientation']} png={rec['png_status']}({rec['rasterizer']})"
            )

        # Persist updated asset usage back into asset_mapping.json
        if args.mapping:
            write_json(args.mapping, mapping)
        elif args.work:
            write_json(Path(args.work) / "asset_mapping.json", mapping)

        manifest = {
            "schema_version": "series-render-manifest/v1",
            "series_id": style.get("series_id"),
            "figures": figures_out,
            "renderers_probed": probe_svg_renderers(),
        }
        if args.plan_patch:
            manifest["plan_patch_applied"] = str(args.plan_patch)
            manifest["merged_plan_path"] = merged_plan_path
        if args.work:
            write_json(Path(args.work) / "render_manifest.json", manifest)
        else:
            write_json(out_dir / "render_manifest.json", manifest)
        return 0

    if args.cmd == "restyle-svg":
        style = read_json(args.style)
        mapping = read_json(args.mapping) if args.mapping and Path(args.mapping).exists() else {"assets": {}, "stage_to_asset": {}}
        term_rules = load_terms_csv(args.terms) if args.terms else []
        base_dir = Path(args.base_dir) if args.base_dir else Path(args.src).resolve().parent
        info = restyle_existing_svg(
            Path(args.src), Path(args.dst), style, mapping,
            base_dir=base_dir, term_rules=term_rules, figure_id=args.figure_id,
        )
        out = {"svg": info}
        if args.png:
            out["png"] = rasterize_svg_to_png(Path(args.dst), Path(args.png), dpi=args.dpi)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "rasterize":
        res = rasterize_svg_to_png(Path(args.svg), Path(args.png), dpi=args.dpi)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
