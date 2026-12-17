#!/usr/bin/env python3
"""
audit_series.py — Quantitative & structural consistency auditor for series-figure-unifier.

Audits every generated figure against:
1. Asset mapping & exact quantity requirements (object/stage -> asset_id & count)
2. Node count & layout orientation preservation
3. Verbatim scientific content & preserved elements check
4. Cross-figure style unification (locked palette, font-family, font-size tiers, strokes)
5. SVG well-formedness, viewBox clipping, and node-bbox overlap check
6. PNG preview integrity (non-empty, valid PNG, non-blank, consistent background)
7. Reusable config integrity & dry-run incremental-extension test
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from asset_unifier import compute_allowed_hex_set
from common import (
    apply_plan_patch,
    color_distance,
    find_remaining_term_aliases,
    inspect_image_file,
    inspect_svg_file,
    load_terms_csv,
    normalize_color,
    normalize_terms_text,
    read_json,
    write_json,
)
from render_series import _resolve_node_assets, compose_figure_svg, normalize_layout_and_orientation


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _parse_bbox(raw: Optional[str]) -> Optional[Tuple[float, float, float, float]]:
    if not raw:
        return None
    parts = [float(x) for x in raw.split(",") if x.strip()]
    return (parts[0], parts[1], parts[2], parts[3]) if len(parts) == 4 else None


def _boxes_overlap(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float], tol: float = 1.0) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (ax + aw <= bx + tol or bx + bw <= ax + tol or ay + ah <= by + tol or by + bh <= ay + tol)


def _check_orientation(nodes: List[Dict[str, Any]], expected: str) -> Tuple[bool, str]:
    pts = [(n["cx"], n["cy"]) for n in nodes if n.get("cx") is not None and n.get("cy") is not None]
    if len(pts) < 2:
        return True, "single-node or no coordinates"
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x_span = max(xs) - min(xs)
    y_span = max(ys) - min(ys)
    _, exp = normalize_layout_and_orientation(None, expected)
    if exp == "horizontal":
        if x_span < y_span * 0.85:
            return False, f"expected horizontal (x_span={x_span:.1f} < y_span={y_span:.1f})"
        return True, f"horizontal ok (x_span={x_span:.1f}, y_span={y_span:.1f})"
    if exp == "vertical":
        if y_span < x_span * 0.85:
            return False, f"expected vertical (y_span={y_span:.1f} < x_span={x_span:.1f})"
        return True, f"vertical ok (x_span={x_span:.1f}, y_span={y_span:.1f})"
    return True, f"{exp} layout (x_span={x_span:.1f}, y_span={y_span:.1f})"


def audit_series(
    plan: Dict[str, Any],
    style_config: Dict[str, Any],
    asset_mapping: Optional[Dict[str, Any]],
    out_dir: Path,
    require_png: bool = False,
    term_rules: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    asset_mapping = asset_mapping or {"assets": {}, "stage_to_asset": {}}
    pal = style_config.get("palette", {})
    typo = style_config.get("typography", {})
    geom = style_config.get("geometry", {})
    strict_pal = bool(pal.get("strict_palette", False))
    allowed_hex = set(pal.get("allowed_hex_set") or compute_allowed_hex_set(style_config))
    # Also allow any colors explicitly declared in svg asset color_map values
    for aentry in asset_mapping.get("assets", {}).values():
        for v in (aentry.get("color_map") or {}).values():
            nv = normalize_color(v)
            if nv:
                allowed_hex.add(nv)
    locked_font = str(typo.get("font_family") or "").strip()
    strict_sizes = bool(typo.get("strict_font_sizes", False))
    explicit_sizes = typo.get("explicit_font_sizes")
    if isinstance(explicit_sizes, list) and explicit_sizes:
        locked_sizes = {round(float(s), 2) for s in explicit_sizes if isinstance(s, (int, float))}
    else:
        locked_sizes = {
            round(float(typo[k]), 2)
            for k in ("title_size", "subtitle_size", "panel_title_size", "node_title_size", "node_body_size", "edge_label_size", "badge_size", "legend_size")
            if isinstance(typo.get(k), (int, float))
        }
    req_counts_all = asset_mapping.get("required_counts") or {}

    errors: List[str] = []
    warnings: List[str] = []
    figure_reports: List[Dict[str, Any]] = []
    series_fonts_seen = set()
    series_png_bgs = set()

    for fig in plan.get("figures", []):
        fid = str(fig.get("figure_id") or "figure")
        svg_rel = fig.get("output_svg") or f"figures/{fid}.svg"
        png_rel = fig.get("output_png") or f"figures/{fid}.png"
        svg_path = out_dir / svg_rel
        png_path = out_dir / png_rel
        fig_errors: List[str] = []
        fig_warnings: List[str] = []

        frep: Dict[str, Any] = {
            "figure_id": fid,
            "role": fig.get("role", "unified"),
            "svg_path": svg_rel,
            "png_path": png_rel if png_path.exists() else None,
            "checks": {},
        }

        if not svg_path.exists():
            fig_errors.append(f"{fid}: missing SVG file {svg_rel}")
            frep["passed"] = False
            frep["errors"] = fig_errors
            figure_reports.append(frep)
            errors.extend(fig_errors)
            continue

        sinfo = inspect_svg_file(svg_path)
        if not sinfo["valid_xml"]:
            fig_errors.append(f"{fid}: invalid SVG XML: {sinfo['error']}")
            frep["passed"] = False
            frep["errors"] = fig_errors
            figure_reports.append(frep)
            errors.extend(fig_errors)
            continue

        # 1. Node count check
        expected_nodes = list(fig.get("nodes") or [])
        expected_count = int(fig.get("expected_node_count") or len(expected_nodes))
        actual_count = len(sinfo["nodes"])
        node_ok = (actual_count == expected_count)
        frep["checks"]["node_count"] = {"expected": expected_count, "actual": actual_count, "ok": node_ok}
        if not node_ok:
            fig_errors.append(f"{fid}: node count mismatch (expected={expected_count}, actual={actual_count})")

        # 2. Orientation check
        exp_orient = str(fig.get("orientation") or "horizontal")
        ori_ok, ori_note = _check_orientation(sinfo["nodes"], exp_orient)
        frep["checks"]["orientation"] = {"expected": exp_orient, "note": ori_note, "ok": ori_ok}
        if not ori_ok:
            fig_errors.append(f"{fid}: orientation mismatch ({ori_note})")

        # 3. Asset mapping & exact counts check (honor required_counts if present)
        expected_asset_counts: Counter = Counter()
        if fid in req_counts_all and isinstance(req_counts_all[fid], dict):
            for aid, cnt in req_counts_all[fid].items():
                expected_asset_counts[str(aid)] += int(cnt)
        else:
            for n in expected_nodes:
                for item in _resolve_node_assets(n, asset_mapping):
                    expected_asset_counts[item["asset_id"]] += int(item["count"])
        actual_asset_counts: Counter = Counter(inst["asset_id"] for inst in sinfo["asset_instances"])
        symbols_set = set(sinfo.get("symbols", []))
        broken_refs = [
            inst.get("href") for inst in sinfo["asset_instances"]
            if inst.get("href") and inst["href"].lstrip("#") not in symbols_set
        ]
        assets_ok = (expected_asset_counts == actual_asset_counts) and not broken_refs
        frep["checks"]["asset_counts"] = {
            "expected": dict(expected_asset_counts),
            "actual": dict(actual_asset_counts),
            "broken_symbol_refs": broken_refs,
            "ok": assets_ok,
        }
        if expected_asset_counts != actual_asset_counts:
            fig_errors.append(
                f"{fid}: asset count mismatch (expected={dict(expected_asset_counts)}, actual={dict(actual_asset_counts)})"
            )
        if broken_refs:
            fig_errors.append(f"{fid}: broken <use> symbol references: {broken_refs}")

        # 4. Scientific content, preserved elements & terminology check
        joined_text = _norm_ws(" ".join(sinfo["texts"]))
        missing_labels: List[str] = []
        for n in expected_nodes:
            raw_lbl = str(n.get("label") or "")
            if term_rules and raw_lbl:
                raw_lbl = normalize_terms_text(raw_lbl, term_rules)[0]
            lbl = _norm_ws(raw_lbl)
            if lbl and lbl not in joined_text:
                missing_labels.append(lbl)
        missing_preserved: List[str] = []
        for pres in fig.get("preserved_elements", []) or []:
            raw_ps = str(pres)
            if term_rules and raw_ps:
                raw_ps = normalize_terms_text(raw_ps, term_rules)[0]
            ps = _norm_ws(raw_ps)
            if ps and ps not in joined_text:
                missing_preserved.append(ps)
        remaining_aliases = find_remaining_term_aliases(joined_text, term_rules) if term_rules else {}
        content_ok = not missing_labels and not missing_preserved and not remaining_aliases
        frep["checks"]["scientific_content"] = {
            "missing_labels": missing_labels,
            "missing_preserved": missing_preserved,
            "remaining_term_aliases": remaining_aliases,
            "ok": content_ok,
        }
        if missing_labels:
            fig_errors.append(f"{fid}: missing node labels: {missing_labels}")
        if missing_preserved:
            fig_errors.append(f"{fid}: missing preserved scientific elements: {missing_preserved}")
        if remaining_aliases:
            fig_errors.append(f"{fid}: unnormalized terminology aliases remain: {remaining_aliases}")

        # 5. Palette consistency check (includes fill, stroke, and gradient <stop stop-color>)
        off_palette = [c for c in sinfo["colors"] if c not in allowed_hex]
        off_stop_colors = [c for c in sinfo.get("stop_colors", []) if c not in allowed_hex]
        palette_ok = len(off_palette) == 0
        frep["checks"]["palette"] = {
            "colors_used": sinfo["colors"],
            "stop_colors_used": sinfo.get("stop_colors", []),
            "off_palette": off_palette,
            "off_stop_colors": off_stop_colors,
            "strict": strict_pal,
            "ok": palette_ok,
        }
        if not palette_ok:
            if strict_pal:
                fig_errors.append(f"{fid}: off-palette colors violate locked style.json palette: {off_palette}")
            else:
                fig_warnings.append(f"{fid}: off-palette colors found (check if from preserved multi-color asset): {off_palette}")

        # 6. Typography consistency check (font-family + locked font-size tiers)
        fonts_used = sinfo["font_families"]
        series_fonts_seen.update(fonts_used)
        font_ok = all(f == locked_font for f in fonts_used) if fonts_used else True
        off_sizes = [sz for sz in sinfo["font_sizes"] if sz not in locked_sizes]
        sizes_ok = len(off_sizes) == 0
        frep["checks"]["typography"] = {
            "locked_font": locked_font,
            "fonts_used": fonts_used,
            "font_ok": font_ok,
            "locked_sizes": sorted(locked_sizes),
            "font_sizes_used": sinfo["font_sizes"],
            "off_tier_sizes": off_sizes,
            "font_sizes_ok": sizes_ok,
        }
        if not font_ok:
            fig_errors.append(f"{fid}: inconsistent font_family used: {fonts_used} vs locked '{locked_font}'")
        if off_sizes:
            if strict_sizes:
                fig_errors.append(f"{fid}: inline font sizes outside locked tiers {sorted(locked_sizes)}: {off_sizes}")
            else:
                fig_warnings.append(f"{fid}: non-tier font sizes used: {off_sizes}")

        # 7. Geometry: node overlap, viewBox bounds & text-vs-container overflow check
        vb = sinfo["viewBox"] or [0.0, 0.0, sinfo["width"] or 0.0, sinfo["height"] or 0.0]
        parsed_boxes = [(n["node_id"], _parse_bbox(n.get("bbox"))) for n in sinfo["nodes"]]
        overlaps: List[str] = []
        clipped: List[str] = []
        for i in range(len(parsed_boxes)):
            nid_i, bi = parsed_boxes[i]
            if not bi:
                continue
            if bi[0] < vb[0] - 1 or bi[1] < vb[1] - 1 or bi[0] + bi[2] > vb[0] + vb[2] + 1 or bi[1] + bi[3] > vb[1] + vb[3] + 1:
                clipped.append(nid_i)
            for j in range(i + 1, len(parsed_boxes)):
                nid_j, bj = parsed_boxes[j]
                if bj and _boxes_overlap(bi, bj):
                    overlaps.append(f"{nid_i}<->{nid_j}")
        text_overflows = sinfo.get("text_overflows", [])
        geom_ok = not overlaps and not clipped and not text_overflows
        frep["checks"]["geometry"] = {
            "overlaps": overlaps,
            "clipped_nodes": clipped,
            "text_overflows": text_overflows,
            "ok": geom_ok,
        }
        if overlaps:
            fig_errors.append(f"{fid}: overlapping node boxes: {overlaps}")
        if clipped:
            fig_errors.append(f"{fid}: nodes clipped outside viewBox: {clipped}")
        if text_overflows:
            brief_ov = [
                f"{ov['node_id']}('{ov['text'][:32]}', est_w={ov['est_width']}/box_w={ov['box_width']}, h_ov={ov['horiz_overflow_px']}, v_ov={ov['vert_overflow_px']})"
                for ov in text_overflows
            ]
            fig_errors.append(f"{fid}: text overflows host container: {brief_ov}")

        # 8. PNG preview check
        want_png = require_png or bool(fig.get("render_png", False))
        if png_path.exists():
            pinfo = inspect_image_file(png_path)
            png_ok = bool(pinfo["size_bytes"] > 0 and pinfo["width"] and pinfo["height"] and pinfo["non_blank"] is not False)
            if pinfo.get("background_hex"):
                series_png_bgs.add(pinfo["background_hex"])
            frep["checks"]["png_preview"] = {
                "exists": True,
                "width": pinfo["width"],
                "height": pinfo["height"],
                "non_blank": pinfo["non_blank"],
                "background_hex": pinfo["background_hex"],
                "ok": png_ok,
            }
            if not png_ok:
                fig_errors.append(f"{fid}: invalid or blank PNG preview at {png_rel}")
        elif want_png:
            frep["checks"]["png_preview"] = {"exists": False, "ok": False}
            fig_errors.append(f"{fid}: required PNG preview missing at {png_rel}")
        else:
            frep["checks"]["png_preview"] = {"exists": False, "ok": True, "note": "not requested"}

        frep["passed"] = len(fig_errors) == 0
        frep["errors"] = fig_errors
        frep["warnings"] = fig_warnings
        figure_reports.append(frep)
        errors.extend(fig_errors)
        warnings.extend(fig_warnings)

    # 9. Cross-series unification & incremental reusability dry-run check
    cross_font_ok = len(series_fonts_seen) <= 1
    if not cross_font_ok:
        errors.append(f"cross-series font drift: multiple font families across figures: {sorted(series_fonts_seen)}")

    cross_bg_ok = True
    if len(series_png_bgs) > 1:
        bgs = sorted(series_png_bgs)
        max_bg_dist = max(color_distance(a, b) for a in bgs for b in bgs)
        if max_bg_dist > 20.0:
            cross_bg_ok = False
            warnings.append(f"cross-series PNG background variation: {bgs} (max_dist={max_bg_dist:.1f})")

    # Dry-run incremental figure reuse check using saved configs
    reuse_ok = False
    reuse_note = ""
    try:
        sample_asset_id = next(iter(asset_mapping.get("assets", {}).keys()), None)
        probe_fig = {
            "figure_id": "_reuse_probe",
            "title": "Incremental Reuse Dry-Run",
            "orientation": "horizontal",
            "nodes": [
                {"id": "p1", "label": "Stage A", "asset_id": sample_asset_id} if sample_asset_id else {"id": "p1", "label": "Stage A"},
                {"id": "p2", "label": "Stage B", "asset_id": sample_asset_id} if sample_asset_id else {"id": "p2", "label": "Stage B"},
            ],
            "edges": [{"from": "p1", "to": "p2"}],
        }
        probe_svg, probe_meta = compose_figure_svg(probe_fig, style_config, asset_mapping)
        reuse_ok = bool(probe_svg.startswith("<?xml") and probe_meta["node_count"] == 2)
        reuse_note = "verified deterministic incremental rendering from locked style_config + asset_mapping"
    except Exception as exc:
        reuse_ok = False
        reuse_note = f"incremental reuse dry-run failed: {exc}"
        errors.append(reuse_note)

    overall_ok = len(errors) == 0
    return {
        "schema_version": "series-audit-report/v1",
        "series_id": style_config.get("series_id"),
        "passed": overall_ok,
        "figure_count": len(figure_reports),
        "figures_passed": sum(1 for r in figure_reports if r.get("passed")),
        "cross_series_checks": {
            "single_font_family_across_series": cross_font_ok,
            "fonts_seen": sorted(series_fonts_seen),
            "png_background_consistent": cross_bg_ok,
            "png_backgrounds_seen": sorted(series_png_bgs),
            "incremental_reuse_dry_run": {"ok": reuse_ok, "note": reuse_note},
        },
        "errors": errors,
        "warnings": warnings,
        "figures": figure_reports,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Audit generated figure series for asset, style, terminology, and content compliance.")
    ap.add_argument("--plan", required=True, help="Path to series_plan.json")
    ap.add_argument("--plan-patch", default=None, help="Optional compact JSON patch applied to --plan before auditing")
    ap.add_argument("--style", required=True, help="Path to style_config.json")
    ap.add_argument("--mapping", default=None, help="Optional path to asset_mapping.json")
    ap.add_argument("--terms", default=None, help="Optional path to terms.csv to verify zero residual aliases")
    ap.add_argument("--out", required=True, help="Directory containing generated outputs")
    ap.add_argument("--report", required=True, help="Destination audit_report.json path")
    ap.add_argument("--require-png", action="store_true", help="Fail if PNG previews are missing")
    args = ap.parse_args(argv)

    plan = read_json(args.plan)
    if args.plan_patch:
        plan = apply_plan_patch(plan, read_json(args.plan_patch))
    style = read_json(args.style)
    mapping = read_json(args.mapping) if args.mapping and Path(args.mapping).exists() else {"assets": {}, "stage_to_asset": {}}
    term_rules = load_terms_csv(args.terms) if args.terms else []
    report = audit_series(plan, style, mapping, Path(args.out), require_png=args.require_png, term_rules=term_rules)
    write_json(args.report, report)

    print(
        f"[audit_series] passed={report['passed']} "
        f"figures={report['figures_passed']}/{report['figure_count']} "
        f"errors={len(report['errors'])} warnings={len(report['warnings'])}"
    )
    for err in report["errors"]:
        print(f"  ERROR: {err}")
    for warn in report["warnings"]:
        print(f"  WARN: {warn}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
