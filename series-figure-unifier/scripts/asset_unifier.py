#!/usr/bin/env python3
"""
asset_unifier.py — Reusable style_config.json & asset_mapping.json builder,
SVG symbol normalizer, and immutable inheritance manager for incremental add/replace.

Subcommands:
- extract-style   : Derive locked style_config.json from a reference SVG/PNG and/or overrides.
- register-assets : Register SVG/PNG assets, map stage/object IDs to assets, and emit
                    asset_mapping.json + normalized SVG <defs> snippet.
- inherit-config  : Load existing locked style_config.json + asset_mapping.json for incremental
                    figure addition/replacement while verifying zero drift on locked rules.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import (
    IMAGE_EXTS,
    SVG_EXTS,
    SVG_NS,
    blend_with_white,
    color_distance,
    contrast_ratio,
    discover_system_fonts,
    encode_file_data_uri,
    inspect_image_file,
    inspect_svg_file,
    is_neutral_color,
    is_vibrant_brand_color,
    normalize_color,
    read_json,
    sha256_file,
    write_json,
)

# Colorblind-safe, publication-grade default palette (Okabe-Ito / Nature-inspired balanced scientific tones)
DEFAULT_STYLE_CONFIG: Dict[str, Any] = {
    "schema_version": "series-style-config/v1",
    "series_id": "scientific-series",
    "locked": True,
    "source_reference": None,
    "canvas": {
        "default_width": 1200,
        "default_height": 520,
        "vertical_width": 840,
        "vertical_height": 1060,
        "margin": 44,
        "header_height": 68,
        "footer_height": 48,
        "background": "#FFFFFF",
        "dpi": 300,
    },
    "palette": {
        "primary": "#2B5B84",
        "secondary": "#2A9D8F",
        "accent": "#D96B27",
        "highlight": "#6C5CE7",
        "background": "#FFFFFF",
        "panel_fill": "#F8FAFC",
        "panel_stroke": "#CBD5E1",
        "node_fill": "#F1F5F9",
        "node_stroke": "#2B5B84",
        "badge_fill": "#2B5B84",
        "badge_text": "#FFFFFF",
        "text_primary": "#1E293B",
        "text_secondary": "#475569",
        "arrow_color": "#334155",
        "category_colors": [
            "#2B5B84",
            "#2A9D8F",
            "#D96B27",
            "#6C5CE7",
            "#B85042",
            "#4A7C59",
        ],
        "allowed_hex_set": [],
    },
    "typography": {
        "font_family": "Arial, Helvetica, Noto Sans CJK SC, DejaVu Sans, sans-serif",
        "title_size": 20,
        "subtitle_size": 13,
        "panel_title_size": 15,
        "node_title_size": 14,
        "node_body_size": 12,
        "edge_label_size": 11,
        "badge_size": 11,
        "legend_size": 12,
        "title_weight": "700",
        "node_title_weight": "700",
        "body_weight": "400",
        "line_height": 1.32,
    },
    "geometry": {
        "node_corner_radius": 10,
        "panel_corner_radius": 12,
        "node_stroke_width": 2.0,
        "panel_stroke_width": 1.4,
        "arrow_stroke_width": 2.0,
        "arrow_head_size": 9,
        "icon_box_size": 52,
        "icon_stroke_width": 1.8,
        "connector_style": "straight",
        "shadow_enabled": False,
    },
    "rendering_rules": {
        "icon_style": "flat_vector",
        "preserve_asset_aspect_ratio": True,
        "recolor_svg_assets": "role_mapped",
        "svg_asset_exempt_colors": ["#FFFFFF", "#000000"],
        "prompt_style_anchor": "",
    },
}


def compute_allowed_hex_set(style: Dict[str, Any]) -> List[str]:
    """Compute the complete set of legal palette hex colors."""
    pal = style.get("palette", {})
    strict = bool(pal.get("strict_palette", False))
    allowed = set()
    for key in (
        "primary", "secondary", "accent", "highlight", "background",
        "panel_fill", "panel_stroke", "node_fill", "node_stroke",
        "badge_fill", "badge_text", "text_primary", "text_secondary", "arrow_color",
    ):
        c = normalize_color(pal.get(key))
        if c:
            allowed.add(c)
            if not strict and key in ("primary", "secondary", "accent", "highlight"):
                allowed.add(blend_with_white(c, 0.88))
                allowed.add(blend_with_white(c, 0.84))
                allowed.add(blend_with_white(c, 0.78))
    for c in pal.get("category_colors", []) or []:
        nc = normalize_color(c)
        if nc:
            allowed.add(nc)
            if not strict:
                allowed.add(blend_with_white(nc, 0.88))
                allowed.add(blend_with_white(nc, 0.84))
                allowed.add(blend_with_white(nc, 0.78))
    for c in pal.get("extra_allowed_colors", []) or []:
        nc = normalize_color(c)
        if nc:
            allowed.add(nc)
    if not strict:
        for c in style.get("rendering_rules", {}).get("svg_asset_exempt_colors", []) or []:
            nc = normalize_color(c)
            if nc:
                allowed.add(nc)
    allowed.add("#FFFFFF")
    return sorted(allowed)


def normalize_external_style_json(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    Bridge flat or semi-nested case style.json files into canonical series-style-config/v1 structure.
    Ensures zero silent dropped keys (font_family, font_sizes, stroke_width, corner_radius,
    palette.text, palette.arrow, etc.) and locks strict_palette when explicit palette is given.
    """
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    if raw.get("series_id"):
        out["series_id"] = str(raw["series_id"])
    if isinstance(raw.get("canvas"), dict):
        out["canvas"] = copy.deepcopy(raw["canvas"])
    if isinstance(raw.get("rendering_rules"), dict):
        out["rendering_rules"] = copy.deepcopy(raw["rendering_rules"])

    # Typography bridge
    typo: Dict[str, Any] = copy.deepcopy(raw["typography"]) if isinstance(raw.get("typography"), dict) else {}
    top_font = raw.get("font_family") or raw.get("font")
    if isinstance(top_font, str) and top_font.strip():
        typo["font_family"] = top_font.strip()
        typo["explicit_font_locked"] = True
    elif isinstance(typo.get("font_family"), str) and typo["font_family"].strip():
        typo["explicit_font_locked"] = True

    fsizes = raw.get("font_sizes") or raw.get("font_size")
    if isinstance(fsizes, dict):
        t_sz = fsizes.get("title") or fsizes.get("heading")
        l_sz = fsizes.get("label") or fsizes.get("node_title") or fsizes.get("subtitle") or fsizes.get("body")
        s_sz = (
            fsizes.get("sublabel")
            or fsizes.get("node_body")
            or fsizes.get("body")
            or fsizes.get("caption")
            or fsizes.get("small")
        )
        if s_sz is None and isinstance(l_sz, (int, float)):
            s_sz = l_sz
        if l_sz is None and isinstance(t_sz, (int, float)):
            l_sz = t_sz
        if t_sz is None and isinstance(l_sz, (int, float)):
            t_sz = l_sz
        if isinstance(t_sz, (int, float)):
            typo.setdefault("title_size", float(t_sz))
            typo.setdefault("panel_title_size", float(l_sz) if isinstance(l_sz, (int, float)) else float(t_sz))
        if isinstance(l_sz, (int, float)):
            typo.setdefault("node_title_size", float(l_sz))
            typo.setdefault("subtitle_size", float(s_sz) if isinstance(s_sz, (int, float)) else float(l_sz))
            typo.setdefault("legend_size", float(s_sz) if isinstance(s_sz, (int, float)) else float(l_sz))
        if isinstance(s_sz, (int, float)):
            typo.setdefault("node_body_size", float(s_sz))
            typo.setdefault("edge_label_size", float(s_sz))
            typo.setdefault("badge_size", float(s_sz))
        explicit_vals = sorted({round(float(v), 2) for v in fsizes.values() if isinstance(v, (int, float))})
        if explicit_vals:
            typo["explicit_font_sizes"] = explicit_vals
            typo["strict_font_sizes"] = True
    elif isinstance(fsizes, (int, float)):
        fval = float(fsizes)
        for fk in ("title_size", "subtitle_size", "panel_title_size", "node_title_size", "node_body_size", "edge_label_size", "badge_size", "legend_size"):
            typo.setdefault(fk, fval)
        typo["explicit_font_sizes"] = [round(fval, 2)]
        typo["strict_font_sizes"] = True
    if typo:
        out["typography"] = typo

    # Geometry bridge
    geom: Dict[str, Any] = copy.deepcopy(raw["geometry"]) if isinstance(raw.get("geometry"), dict) else {}
    sw = raw.get("stroke_width") or raw.get("line_width")
    if isinstance(sw, (int, float)):
        sw_f = float(sw)
        geom.setdefault("node_stroke_width", sw_f)
        geom.setdefault("panel_stroke_width", sw_f)
        geom.setdefault("arrow_stroke_width", sw_f)
        geom.setdefault("icon_stroke_width", sw_f)
    cr = raw.get("corner_radius")
    if cr is None:
        cr = raw.get("border_radius")
    if cr is None:
        cr = raw.get("rx")
    if isinstance(cr, (int, float)):
        cr_f = float(cr)
        geom.setdefault("node_corner_radius", cr_f)
        geom.setdefault("panel_corner_radius", cr_f)
    if geom:
        out["geometry"] = geom

    # Palette bridge
    raw_pal = raw.get("palette") or raw.get("colors")
    pal: Dict[str, Any] = {}
    if isinstance(raw_pal, list):
        norm_list = [normalize_color(c) for c in raw_pal if normalize_color(c)]
        if norm_list:
            pal["primary"] = norm_list[0]
            pal["secondary"] = norm_list[1] if len(norm_list) > 1 else norm_list[0]
            pal["accent"] = norm_list[2] if len(norm_list) > 2 else pal["secondary"]
            pal["highlight"] = norm_list[3] if len(norm_list) > 3 else pal["accent"]
            pal["category_colors"] = norm_list
            pal["strict_palette"] = True
    elif isinstance(raw_pal, dict):
        is_already_v1 = raw.get("schema_version") == "series-style-config/v1"
        for k, v in raw_pal.items():
            if k in ("text", "arrow", "stroke", "fill", "border"):
                continue
            pal[k] = normalize_color(v) if isinstance(v, str) and normalize_color(v) else v
        primary = normalize_color(raw_pal.get("primary"))
        secondary = normalize_color(raw_pal.get("secondary")) or primary
        accent = normalize_color(raw_pal.get("accent")) or secondary or primary
        bg = normalize_color(raw_pal.get("background")) or "#FFFFFF"
        node_fill = normalize_color(raw_pal.get("node_fill") or raw_pal.get("fill") or raw_pal.get("surface") or raw_pal.get("neutral_light"))
        node_stroke = normalize_color(raw_pal.get("node_stroke") or raw_pal.get("stroke")) or primary
        text_col = normalize_color(raw_pal.get("text_primary") or raw_pal.get("text"))
        text_sec = normalize_color(raw_pal.get("text_secondary") or raw_pal.get("neutral_dark") or raw_pal.get("text"))
        arrow_col = normalize_color(raw_pal.get("arrow_color") or raw_pal.get("arrow") or raw_pal.get("neutral_dark")) or node_stroke
        panel_stroke = normalize_color(raw_pal.get("panel_stroke") or raw_pal.get("border")) or arrow_col or primary
        panel_fill = normalize_color(raw_pal.get("panel_fill") or raw_pal.get("neutral_light")) or bg
        highlight = normalize_color(raw_pal.get("highlight")) or accent or primary
        extra_allowed = [
            normalize_color(v)
            for v in raw_pal.values()
            if isinstance(v, str) and normalize_color(v)
        ]
        if extra_allowed and not is_already_v1:
            pal["extra_allowed_colors"] = sorted(set(extra_allowed))

        if primary:
            pal["primary"] = primary
        if secondary:
            pal["secondary"] = secondary
        if accent:
            pal["accent"] = accent
        if highlight:
            pal["highlight"] = highlight
        pal["background"] = bg
        if node_fill:
            pal["node_fill"] = node_fill
        if node_stroke:
            pal["node_stroke"] = node_stroke
            pal.setdefault("badge_fill", primary or node_stroke)
        if text_col:
            pal["text_primary"] = text_col
        if text_sec:
            pal["text_secondary"] = text_sec
        if arrow_col:
            pal["arrow_color"] = arrow_col
        if panel_stroke:
            pal["panel_stroke"] = panel_stroke
        if panel_fill:
            pal["panel_fill"] = panel_fill

        if not is_already_v1:
            cats = [c for c in (primary, secondary, accent) if c]
            if raw_pal.get("highlight") and normalize_color(raw_pal.get("highlight")):
                cats.append(normalize_color(raw_pal["highlight"]))
            if cats and not raw_pal.get("category_colors"):
                pal["category_colors"] = list(dict.fromkeys(cats))
            pal["strict_palette"] = True
    if pal:
        out["palette"] = pal
        if pal.get("background"):
            out.setdefault("canvas", {})["background"] = pal["background"]
    return out


def build_prompt_style_anchor(style: Dict[str, Any]) -> str:
    pal = style["palette"]
    typo = style["typography"]
    geom = style["geometry"]
    rules = style["rendering_rules"]
    return (
        f"Scientific publication vector-style schematic on flat {pal['background']} background. "
        f"Locked palette: primary {pal['primary']}, secondary {pal['secondary']}, accent {pal['accent']}, "
        f"node fill {pal['node_fill']}, node stroke {pal['node_stroke']} ({geom['node_stroke_width']}px), "
        f"arrows {pal['arrow_color']} ({geom['arrow_stroke_width']}px), text {pal['text_primary']}. "
        f"Typography: {typo['font_family']} (title {typo['title_size']}px, node title {typo['node_title_size']}px, body {typo['node_body_size']}px). "
        f"Geometry: rounded rectangles r={geom['node_corner_radius']}px, {rules['icon_style']} icons, flat crisp edges, zero clutter."
    )


def extract_style_config(
    ref_path: Optional[Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
    series_id: str = "scientific-series",
) -> Dict[str, Any]:
    """Derive a locked, reusable style_config.json from a reference SVG/PNG plus optional overrides."""
    cfg = copy.deepcopy(DEFAULT_STYLE_CONFIG)
    cfg["series_id"] = series_id
    fonts = discover_system_fonts()
    cfg["typography"]["font_family"] = fonts["recommended_font_family"]

    if ref_path and ref_path.exists():
        cfg["source_reference"] = str(ref_path)
        ext = ref_path.suffix.lower()
        extracted_colors: List[str] = []

        if ext in (".json", ".yaml", ".yml"):
            from common import read_yaml_or_json

            ref_style_raw = read_yaml_or_json(ref_path)
            if isinstance(ref_style_raw, dict):
                bridged = normalize_external_style_json(ref_style_raw)
                if bridged.get("series_id") and series_id == "scientific-series":
                    cfg["series_id"] = bridged["series_id"]
                def _merge_ref(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
                    for k, v in src.items():
                        if isinstance(v, dict) and isinstance(dst.get(k), dict):
                            _merge_ref(dst[k], v)
                        else:
                            dst[k] = v
                _merge_ref(cfg, bridged)
        elif ext in SVG_EXTS:
            info = inspect_svg_file(ref_path)
            if info.get("valid_xml"):
                if info.get("width") and info.get("height"):
                    w, h = int(round(info["width"])), int(round(info["height"]))
                    if w >= 200 and h >= 150:
                        cfg["canvas"]["default_width"] = w
                        cfg["canvas"]["default_height"] = h
                extracted_colors = info.get("colors", [])
                if info.get("font_families"):
                    # Keep reference primary font at front, keep CJK-safe fallback tail
                    ref_font = info["font_families"][0]
                    tail = cfg["typography"]["font_family"]
                    if ref_font.lower() not in tail.lower():
                        cfg["typography"]["font_family"] = f"{ref_font}, {tail}"
                if info.get("stroke_widths"):
                    sws = [s for s in info["stroke_widths"] if 0.8 <= s <= 4.5]
                    if sws:
                        median_sw = sws[len(sws) // 2]
                        cfg["geometry"]["node_stroke_width"] = round(median_sw, 2)
                        cfg["geometry"]["arrow_stroke_width"] = round(median_sw, 2)
        elif ext in IMAGE_EXTS:
            info = inspect_image_file(ref_path)
            if info.get("background_hex"):
                cfg["palette"]["background"] = info["background_hex"]
            extracted_colors = info.get("dominant_colors", [])

        # Pick distinct vibrant chromatic colors from reference for primary, secondary, accent, highlight
        chromatic: List[str] = []
        for c in extracted_colors:
            nc = normalize_color(c)
            if not nc or not is_vibrant_brand_color(nc):
                continue
            if all(color_distance(nc, prev) >= 55 for prev in chromatic):
                chromatic.append(nc)
        if not chromatic:
            for c in extracted_colors:
                nc = normalize_color(c)
                if not nc or is_neutral_color(nc):
                    continue
                if all(color_distance(nc, prev) >= 55 for prev in chromatic):
                    chromatic.append(nc)
        if chromatic:
            cfg["palette"]["primary"] = chromatic[0]
            cfg["palette"]["node_stroke"] = chromatic[0]
            cfg["palette"]["badge_fill"] = chromatic[0]
            cfg["palette"]["node_fill"] = blend_with_white(chromatic[0], 0.90)
            if len(chromatic) >= 2:
                cfg["palette"]["secondary"] = chromatic[1]
            if len(chromatic) >= 3:
                cfg["palette"]["accent"] = chromatic[2]
            if len(chromatic) >= 4:
                cfg["palette"]["highlight"] = chromatic[3]
            cats = list(dict.fromkeys(chromatic + cfg["palette"]["category_colors"]))[:6]
            cfg["palette"]["category_colors"] = cats

    # Apply explicit overrides cleanly (normalize flat style.json keys first, then nested merge)
    if overrides:
        norm_ov = normalize_external_style_json(overrides) if any(
            k in overrides for k in ("font_family", "font_sizes", "stroke_width", "corner_radius", "colors")
        ) or (isinstance(overrides.get("palette"), dict) and any(k in overrides["palette"] for k in ("text", "arrow", "stroke", "fill"))) else overrides
        if norm_ov.get("series_id") and series_id == "scientific-series":
            cfg["series_id"] = norm_ov["series_id"]
        def merge(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
            for k, v in src.items():
                if isinstance(v, dict) and isinstance(dst.get(k), dict):
                    merge(dst[k], v)
                else:
                    dst[k] = v
        merge(cfg, norm_ov)

    # Guarantee readable text contrast against node_fill and badge_fill (respect strict_palette)
    strict = bool(cfg["palette"].get("strict_palette", False))
    if not strict and contrast_ratio(cfg["palette"]["text_primary"], cfg["palette"]["node_fill"]) < 4.5:
        cfg["palette"]["text_primary"] = "#111827"
    if contrast_ratio(cfg["palette"]["badge_text"], cfg["palette"]["badge_fill"]) < 4.5:
        dark_choice = cfg["palette"]["text_primary"] if strict else "#111827"
        cfg["palette"]["badge_text"] = "#FFFFFF" if contrast_ratio("#FFFFFF", cfg["palette"]["badge_fill"]) >= 4.5 else dark_choice

    cfg["palette"]["allowed_hex_set"] = compute_allowed_hex_set(cfg)
    cfg["rendering_rules"]["prompt_style_anchor"] = build_prompt_style_anchor(cfg)
    return cfg


def _sanitize_symbol_id(raw: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw.strip()).strip("-")
    return f"asset-{clean or 'item'}"


def normalize_svg_asset_to_symbol(
    svg_path: Path,
    symbol_id: str,
    style_config: Dict[str, Any],
    recolor_mode: str = "role_mapped",
    accent_color: Optional[str] = None,
) -> Tuple[str, str, Dict[str, str]]:
    """
    Convert a standalone SVG asset file into a collision-safe <symbol id="..."> string.
    Returns (symbol_xml, viewBox_str, color_map_applied).
    """
    ET.register_namespace("", SVG_NS)
    tree = ET.parse(svg_path)
    root = tree.getroot()

    vb = root.attrib.get("viewBox")
    if not vb:
        w = re.sub(r"[^\d.]", "", root.attrib.get("width", "100")) or "100"
        h = re.sub(r"[^\d.]", "", root.attrib.get("height", "100")) or "100"
        vb = f"0 0 {w} {h}"

    # Prefix internal IDs so multiple symbols never collide in a shared <defs>
    prefix = symbol_id.replace("-", "_") + "_"
    id_map: Dict[str, str] = {}
    for elem in root.iter():
        if "id" in elem.attrib:
            old_id = elem.attrib["id"]
            new_id = f"{prefix}{old_id}"
            id_map[old_id] = new_id
            elem.attrib["id"] = new_id

    if id_map:
        for elem in root.iter():
            for attr, val in list(elem.attrib.items()):
                new_val = val
                for old_id, new_id in id_map.items():
                    new_val = new_val.replace(f"url(#{old_id})", f"url(#{new_id})")
                    if attr.endswith("href") and new_val == f"#{old_id}":
                        new_val = f"#{new_id}"
                elem.attrib[attr] = new_val

    # Optional unified palette remapping + uniform stroke width
    pal = style_config.get("palette", {})
    geom = style_config.get("geometry", {})
    strict = bool(pal.get("strict_palette", False))
    primary = accent_color or pal.get("primary", "#2B5B84")
    secondary = pal.get("secondary", primary)
    accent = pal.get("accent", secondary)
    ink = pal.get("text_primary", "#1E293B")
    node_fill = pal.get("node_fill", blend_with_white(primary, 0.88))
    tint = node_fill if strict else blend_with_white(primary, 0.84)
    exempt = {normalize_color(c) for c in (["#FFFFFF"] if strict else style_config.get("rendering_rules", {}).get("svg_asset_exempt_colors", ["#FFFFFF"]))}
    icon_sw = geom.get("icon_stroke_width") or geom.get("node_stroke_width")

    color_map: Dict[str, str] = {}
    if recolor_mode == "role_mapped":
        # Collect unique non-exempt chromatic colors sorted by frequency to map deterministically
        info = inspect_svg_file(svg_path)
        src_chromatic = [c for c in info.get("colors", []) if c not in exempt and not is_neutral_color(c)]
        target_slots = [primary, secondary, accent, tint]
        for idx, sc in enumerate(src_chromatic):
            color_map[sc] = target_slots[min(idx, len(target_slots) - 1)]

        def remap_color(raw: Optional[str], is_stroke: bool) -> Optional[str]:
            nc = normalize_color(raw)
            if not nc:
                return raw
            if nc in exempt:
                return nc
            if nc in color_map:
                return color_map[nc]
            if is_neutral_color(nc):
                r, _, _ = int(nc[1:3], 16), int(nc[3:5], 16), int(nc[5:7], 16)
                mapped = ink if r < 110 else (pal.get("panel_stroke", primary) if is_stroke else node_fill)
                color_map[nc] = mapped
                return mapped
            return primary

        for elem in root.iter():
            tag = elem.tag.split("}", 1)[-1]
            if "fill" in elem.attrib:
                new_f = remap_color(elem.attrib["fill"], is_stroke=False)
                if new_f is not None:
                    elem.attrib["fill"] = new_f
            if "stroke" in elem.attrib:
                new_s = remap_color(elem.attrib["stroke"], is_stroke=True)
                if new_s is not None:
                    elem.attrib["stroke"] = new_s
            if "stop-color" in elem.attrib:
                new_sc = remap_color(elem.attrib["stop-color"], is_stroke=False)
                if new_sc is not None:
                    elem.attrib["stop-color"] = new_sc
            if icon_sw is not None and "stroke-width" in elem.attrib and tag in ("rect", "path", "line", "polyline", "polygon", "circle", "ellipse"):
                elem.attrib["stroke-width"] = str(icon_sw)
            if "style" in elem.attrib:
                parts = []
                for item in elem.attrib["style"].split(";"):
                    if ":" not in item:
                        continue
                    k, v = item.split(":", 1)
                    kl = k.strip().lower()
                    if kl == "fill":
                        v = remap_color(v.strip(), is_stroke=False) or v
                    elif kl == "stroke":
                        v = remap_color(v.strip(), is_stroke=True) or v
                    elif kl == "stop-color":
                        v = remap_color(v.strip(), is_stroke=False) or v
                    elif kl == "stroke-width" and icon_sw is not None:
                        v = str(icon_sw)
                    parts.append(f"{k.strip()}:{v}")
                elem.attrib["style"] = ";".join(parts)

    sym = ET.Element(f"{{{SVG_NS}}}symbol", {"id": symbol_id, "viewBox": vb})
    for child in list(root):
        sym.append(child)
    xml_str = ET.tostring(sym, encoding="unicode")
    # Strip redundant ns0 prefixes if any
    xml_str = xml_str.replace("ns0:", "").replace(":ns0", "")
    return xml_str, vb, color_map


def wrap_raster_asset_to_symbol(raster_path: Path, symbol_id: str) -> Tuple[str, str, int, int]:
    """Embed a raster asset (.png/.jpg/.webp) inside a self-contained SVG <symbol>."""
    info = inspect_image_file(raster_path)
    w = int(info.get("width") or 128)
    h = int(info.get("height") or 128)
    data_uri = encode_file_data_uri(raster_path)
    vb = f"0 0 {w} {h}"
    sym_xml = (
        f'<symbol id="{symbol_id}" viewBox="{vb}">'
        f'<image x="0" y="0" width="{w}" height="{h}" preserveAspectRatio="xMidYMid meet" href="{data_uri}"/>'
        f"</symbol>"
    )
    return sym_xml, vb, w, h


def normalize_asset_spec_input(raw_spec: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any], Dict[str, Dict[str, int]]]:
    """
    Accept canonical list-based asset_spec.json OR dict-based case assets_map.json:
    - {'assets': [{'asset_id': ..., 'source_path': ...}], 'stage_to_asset': {...}}
    - {'assets': {'sample_tube': {'file': 'sample_tube.svg', 'label': '...'}}, 'stage_to_asset': {...}, 'required_counts': {...}}
    - {'sample_tube': 'sample_tube.svg', ...} (flat shorthand)
    """
    assets_list: List[Dict[str, Any]] = []
    stage_to_asset: Dict[str, Any] = copy.deepcopy(raw_spec.get("stage_to_asset") or {})
    required_counts: Dict[str, Dict[str, int]] = {}
    if isinstance(raw_spec.get("required_counts"), dict):
        for fid, cmap in raw_spec["required_counts"].items():
            if isinstance(cmap, dict):
                required_counts[str(fid)] = {str(k): int(v) for k, v in cmap.items()}

    raw_assets = raw_spec.get("assets")
    if isinstance(raw_assets, list):
        for item in raw_assets:
            if isinstance(item, dict):
                assets_list.append(dict(item))
    elif isinstance(raw_assets, dict):
        for aid, val in raw_assets.items():
            if isinstance(val, str):
                assets_list.append({"asset_id": str(aid), "source_path": val})
            elif isinstance(val, dict):
                entry = dict(val)
                entry.setdefault("asset_id", str(aid))
                if not entry.get("source_path") and entry.get("file"):
                    entry["source_path"] = entry["file"]
                # Harvest per-asset stage / stages / required_counts if provided inside asset entry
                per_stages = entry.get("stages") if isinstance(entry.get("stages"), list) else (
                    [entry["stage"]] if isinstance(entry.get("stage"), str) else (
                        [entry["stage_id"]] if isinstance(entry.get("stage_id"), str) else []
                    )
                )
                for st in per_stages:
                    if st and st not in stage_to_asset:
                        stage_to_asset[str(st)] = {"asset_id": str(aid), "default_count": 1}
                per_rc = entry.get("required_counts")
                if isinstance(per_rc, dict):
                    for fid_k, cnt_v in per_rc.items():
                        try:
                            required_counts.setdefault(str(fid_k), {})[str(aid)] = int(cnt_v)
                        except (TypeError, ValueError):
                            pass
                assets_list.append(entry)
    elif raw_assets is None:
        # Flat map shorthand: {"sample_tube": "sample_tube.svg"}
        for k, v in raw_spec.items():
            if k in ("stage_to_asset", "required_counts", "schema_version", "series_id", "locked", "figure_asset_usage"):
                continue
            if isinstance(v, str) and Path(v).suffix.lower() in (SVG_EXTS | IMAGE_EXTS):
                assets_list.append({"asset_id": str(k), "source_path": v})

    return assets_list, stage_to_asset, required_counts


def build_asset_mapping(
    asset_specs: Any,
    stage_to_asset: Dict[str, Any],
    style_config: Dict[str, Any],
    base_dir: Optional[Path] = None,
    extra_search_dirs: Optional[List[Path]] = None,
    required_counts: Optional[Dict[str, Dict[str, int]]] = None,
) -> Dict[str, Any]:
    """Create canonical reusable asset_mapping.json with validated metadata and symbol IDs."""
    if isinstance(asset_specs, dict):
        # Support passing dict of assets directly
        norm_specs: List[Dict[str, Any]] = []
        for aid, val in asset_specs.items():
            if isinstance(val, str):
                norm_specs.append({"asset_id": str(aid), "source_path": val})
            elif isinstance(val, dict):
                e = dict(val)
                e.setdefault("asset_id", str(aid))
                norm_specs.append(e)
        asset_specs = norm_specs

    assets_out: Dict[str, Any] = {}
    recolor_default = style_config.get("rendering_rules", {}).get("recolor_svg_assets", "role_mapped")
    search_roots = [d for d in [base_dir, *(extra_search_dirs or [])] if d and Path(d).exists()]

    for spec in asset_specs:
        aid = str(spec["asset_id"])
        raw_path = spec.get("source_path") or spec.get("file") or spec.get("path")
        resolved: Optional[Path] = None
        if raw_path:
            p = Path(raw_path)
            if p.exists():
                resolved = p.resolve()
            else:
                for root in search_roots:
                    for cand in (root / raw_path, root / Path(raw_path).name):
                        if cand.exists():
                            resolved = cand.resolve()
                            break
                    if resolved:
                        break
            if resolved is None and not spec.get("inline_svg_symbol"):
                raise FileNotFoundError(
                    f"Declared asset '{aid}' file not found: '{raw_path}' "
                    f"(searched: {[str(r) for r in search_roots]}). Refusing silent placeholder fallback."
                )

        sym_id = spec.get("symbol_id") or _sanitize_symbol_id(aid)
        entry: Dict[str, Any] = {
            "asset_id": aid,
            "symbol_id": sym_id,
            "semantic_role": spec.get("semantic_role") or spec.get("role") or aid,
            "description": spec.get("description") or spec.get("label") or aid,
            "source_path": str(resolved) if resolved else raw_path,
            "kind": spec.get("kind") or "builtin_vector",
            "recolor_mode": spec.get("recolor_mode", recolor_default),
            "accent_color": spec.get("accent_color"),
            "viewBox": spec.get("viewBox") or "0 0 64 64",
            "natural_width": None,
            "natural_height": None,
            "sha256": None,
            "color_map": {},
            "inline_svg_symbol": spec.get("inline_svg_symbol"),
        }
        if resolved and resolved.exists():
            entry["sha256"] = sha256_file(resolved)
            ext = resolved.suffix.lower()
            if ext in SVG_EXTS:
                entry["kind"] = "svg"
                info = inspect_svg_file(resolved)
                entry["natural_width"] = info.get("width")
                entry["natural_height"] = info.get("height")
                _, vb, cmap = normalize_svg_asset_to_symbol(
                    resolved,
                    sym_id,
                    style_config,
                    recolor_mode=entry["recolor_mode"],
                    accent_color=entry["accent_color"],
                )
                entry["viewBox"] = vb
                entry["color_map"] = cmap
            elif ext in IMAGE_EXTS:
                entry["kind"] = "raster"
                info = inspect_image_file(resolved)
                entry["natural_width"] = info.get("width")
                entry["natural_height"] = info.get("height")
                if info.get("width") and info.get("height"):
                    entry["viewBox"] = f"0 0 {info['width']} {info['height']}"
        assets_out[aid] = entry

    out = {
        "schema_version": "series-asset-mapping/v1",
        "series_id": style_config.get("series_id", "scientific-series"),
        "locked": True,
        "assets": assets_out,
        "stage_to_asset": stage_to_asset,
        "figure_asset_usage": {},
    }
    if required_counts:
        out["required_counts"] = required_counts
    return out


def inherit_and_extend_configs(
    existing_style_path: Path,
    existing_mapping_path: Optional[Path] = None,
    new_assets: Optional[List[Dict[str, Any]]] = None,
    new_stage_mappings: Optional[Dict[str, Any]] = None,
    base_dir: Optional[Path] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any], List[str]]:
    """
    Immutably inherit confirmed style_config (or raw style.json) & optional asset_mapping (or raw assets_map.json).
    """
    raw_style = read_json(existing_style_path)
    notes: List[str] = []
    if raw_style.get("schema_version") == "series-style-config/v1" and raw_style.get("palette") and raw_style.get("typography"):
        style = raw_style
    else:
        style = extract_style_config(ref_path=existing_style_path, series_id=str(raw_style.get("series_id") or "scientific-series"))
        notes.append(f"normalized external style.json from {existing_style_path.name}")

    if not style["palette"].get("allowed_hex_set"):
        style["palette"]["allowed_hex_set"] = compute_allowed_hex_set(style)

    if existing_mapping_path and existing_mapping_path.exists():
        raw_map = read_json(existing_mapping_path)
        if raw_map.get("schema_version") == "series-asset-mapping/v1":
            mapping = raw_map
        else:
            alist, s2a, rcounts = normalize_asset_spec_input(raw_map)
            mapping = build_asset_mapping(
                alist, s2a, style,
                base_dir=base_dir or existing_mapping_path.resolve().parent,
                extra_search_dirs=[existing_mapping_path.resolve().parent],
                required_counts=rcounts,
            )
            notes.append(f"normalized external assets_map.json from {existing_mapping_path.name}")
    else:
        mapping = build_asset_mapping([], {}, style)
        notes.append("initialized empty asset_mapping (no existing mapping file provided)")

    if new_assets:
        tmp = build_asset_mapping(new_assets, {}, style, base_dir=base_dir)
        for aid, entry in tmp["assets"].items():
            if aid in mapping.get("assets", {}):
                notes.append(f"retained existing locked asset '{aid}'")
            else:
                mapping.setdefault("assets", {})[aid] = entry
                notes.append(f"added new asset '{aid}' under locked series style")

    if new_stage_mappings:
        existing_s2a = mapping.setdefault("stage_to_asset", {})
        for stage_key, val in new_stage_mappings.items():
            if stage_key in existing_s2a:
                old_id = existing_s2a[stage_key].get("asset_id") if isinstance(existing_s2a[stage_key], dict) else existing_s2a[stage_key]
                new_id = val.get("asset_id") if isinstance(val, dict) else val
                if old_id != new_id:
                    raise ValueError(
                        f"Locked stage_to_asset conflict for '{stage_key}': existing='{old_id}' vs new='{new_id}'. "
                        "Keep existing mapping unchanged unless case explicitly authorizes replacement."
                    )
                notes.append(f"verified locked stage mapping '{stage_key}' -> '{old_id}'")
            else:
                existing_s2a[stage_key] = val
                notes.append(f"extended stage mapping '{stage_key}'")

    return style, mapping, notes


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build or inherit reusable style_config.json and asset_mapping.json.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ex = sub.add_parser("extract-style", help="Extract reusable style_config.json from reference figure, style.json, or overrides.")
    p_ex.add_argument("--ref", default=None, help="Optional reference SVG, PNG, or style.json path")
    p_ex.add_argument("--style-json", default=None, help="Optional external style.json path (alias of --ref for JSON)")
    p_ex.add_argument("--overrides", default=None, help="Optional JSON file with explicit style overrides")
    p_ex.add_argument("--series-id", default="scientific-series")
    p_ex.add_argument("--out", required=True, help="Output style_config.json path")

    p_reg = sub.add_parser("register-assets", help="Build reusable asset_mapping.json from asset_spec.json or assets_map.json.")
    p_reg.add_argument("--style", required=True, help="Path to style_config.json")
    p_reg.add_argument("--spec", required=True, help="JSON file (asset_spec.json or case assets_map.json)")
    p_reg.add_argument("--base-dir", default=None, help="Base directory for relative asset paths")
    p_reg.add_argument("--out", required=True, help="Output asset_mapping.json path")

    p_inh = sub.add_parser("inherit-config", help="Immutably inherit confirmed configs for incremental add/replace.")
    p_inh.add_argument("--style", required=True, help="Existing locked style_config.json or style.json")
    p_inh.add_argument("--mapping", default=None, help="Optional existing locked asset_mapping.json or assets_map.json")
    p_inh.add_argument("--base-dir", default=None, help="Optional base directory for relative asset paths")
    p_inh.add_argument("--extend", default=None, help="Optional JSON with {'new_assets': [...], 'new_stage_mappings': {...}}")
    p_inh.add_argument("--out-style", required=True, help="Destination style_config.json")
    p_inh.add_argument("--out-mapping", required=True, help="Destination asset_mapping.json")

    args = ap.parse_args(argv)

    if args.cmd == "extract-style":
        overrides = read_json(args.overrides) if args.overrides else None
        ref_raw = args.style_json or args.ref
        ref = Path(ref_raw) if ref_raw else None
        cfg = extract_style_config(ref_path=ref, overrides=overrides, series_id=args.series_id)
        write_json(args.out, cfg)
        print(f"[asset_unifier] wrote style_config -> {args.out} (primary={cfg['palette']['primary']}, font={cfg['typography']['font_family']}, strict={cfg['palette'].get('strict_palette', False)})")
        return 0

    if args.cmd == "register-assets":
        style = read_json(args.style)
        spec_path = Path(args.spec).resolve()
        spec = read_json(spec_path)
        alist, s2a, rcounts = normalize_asset_spec_input(spec)
        base_dir = Path(args.base_dir) if args.base_dir else spec_path.parent
        mapping = build_asset_mapping(
            asset_specs=alist,
            stage_to_asset=s2a,
            style_config=style,
            base_dir=base_dir,
            extra_search_dirs=[spec_path.parent],
            required_counts=rcounts,
        )
        write_json(args.out, mapping)
        print(f"[asset_unifier] wrote asset_mapping -> {args.out} ({len(mapping['assets'])} assets, {len(mapping['stage_to_asset'])} stage mappings, required_counts={bool(rcounts)})")
        return 0

    if args.cmd == "inherit-config":
        ext = read_json(args.extend) if args.extend else {}
        style, mapping, notes = inherit_and_extend_configs(
            Path(args.style),
            Path(args.mapping) if args.mapping else None,
            new_assets=ext.get("new_assets"),
            new_stage_mappings=ext.get("new_stage_mappings"),
            base_dir=Path(args.base_dir) if args.base_dir else None,
        )
        write_json(args.out_style, style)
        write_json(args.out_mapping, mapping)
        print(f"[asset_unifier] inherited locked configs -> {args.out_style}, {args.out_mapping} ({len(notes)} notes)")
        for n in notes:
            print(f"  - {n}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
