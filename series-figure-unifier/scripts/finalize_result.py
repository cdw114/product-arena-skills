#!/usr/bin/env python3
"""
finalize_result.py — Sync reusable configs, project deliverables onto /input/case.json
output_contract, write /app/output/result.json, and run strict read-only validation.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import read_json, write_json
from inspect_case import parse_output_contract

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}
_FILE_TYPES = {"file", "path", "file-path", "filepath", "artifact"}


def _matches_type(val: Any, tname: str) -> bool:
    if tname in _FILE_TYPES:
        return isinstance(val, str)
    if tname in ("integer", "number") and isinstance(val, bool):
        return False
    return tname not in _TYPES or isinstance(val, _TYPES[tname])


def _artifact_exists(val: str, out_dir: Path) -> bool:
    if not val:
        return False
    p = Path(val)
    if p.is_absolute():
        return p.exists() and p.stat().st_size > 0
    cand = out_dir / val
    return cand.exists() and cand.stat().st_size > 0


def validate_result_against_contract(
    result: Dict[str, Any],
    case: Dict[str, Any],
    out_dir: Path,
) -> List[str]:
    """Validate result.json against case_id, output_contract types, and real file existence."""
    errors: List[str] = []
    expected_cid = case.get("case_id") or case.get("id")
    if expected_cid and result.get("case_id") != expected_cid:
        errors.append(f"case_id mismatch: expected '{expected_cid}', got '{result.get('case_id')}'")

    specs = parse_output_contract(case)

    def check_val(val: Any, spec: Dict[str, Any], field: str) -> None:
        t = spec.get("type")
        types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
        if types and not any(_matches_type(val, x) for x in types if isinstance(x, str)):
            errors.append(f"{field}: expected {' or '.join(map(str, types))}, got {type(val).__name__}")
            return
        if isinstance(spec.get("enum"), list) and val not in spec["enum"]:
            errors.append(f"{field}: value '{val}' outside enum {spec['enum']}")
        if "const" in spec and val != spec["const"]:
            errors.append(f"{field}: differs from required const '{spec['const']}'")
        is_file = any(str(spec.get(k, "")).lower() in _FILE_TYPES for k in ("type", "format"))
        if is_file and val is not None:
            if not isinstance(val, str) or not _artifact_exists(val, out_dir):
                errors.append(f"{field}: referenced file '{val}' does not exist or is empty under {out_dir}")
        if isinstance(val, dict):
            req = spec.get("required", [])
            if isinstance(req, list):
                for rk in req:
                    if rk not in val:
                        errors.append(f"{field}.{rk}: missing required key")
            props = spec.get("properties", {})
            if isinstance(props, dict):
                for pk, pspec in props.items():
                    if pk in val and isinstance(pspec, dict):
                        check_val(val[pk], pspec, f"{field}.{pk}")
        if isinstance(val, list):
            if isinstance(spec.get("minItems"), int) and len(val) < spec["minItems"]:
                errors.append(f"{field}: len={len(val)} < minItems={spec['minItems']}")
            items_spec = spec.get("items")
            if isinstance(items_spec, dict):
                for idx, item in enumerate(val):
                    check_val(item, items_spec, f"{field}[{idx}]")

    for name, spec in specs.items():
        required = spec.get("required", True)
        if name not in result:
            if required:
                errors.append(f"{name}: missing mandatory output_contract field")
            continue
        check_val(result[name], spec, name)

    # Also verify all listed figure paths exist on disk
    for fig in result.get("figures", []) or []:
        if not isinstance(fig, dict):
            continue
        for pkey in ("svg_path", "png_path", "path"):
            pval = fig.get(pkey)
            if pval and not _artifact_exists(str(pval), out_dir):
                errors.append(f"figures[{fig.get('figure_id')}].{pkey}: file '{pval}' missing or empty")

    for ckey in ("style_config_path", "asset_mapping_path"):
        cval = result.get(ckey)
        if cval and not _artifact_exists(str(cval), out_dir):
            errors.append(f"{ckey}: file '{cval}' missing or empty")

    return errors


def build_result_payload(
    case: Dict[str, Any],
    style_config: Dict[str, Any],
    asset_mapping: Dict[str, Any],
    render_manifest: Dict[str, Any],
    audit_report: Dict[str, Any],
    out_dir: Path,
    image_ledger: Optional[List[Dict[str, Any]]] = None,
    patch: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    case_id = str(case.get("case_id") or case.get("id") or "unknown-case")

    # Copy reusable configs into out_dir root if not already present
    style_rel = "config/style_config.json"
    mapping_rel = "config/asset_mapping.json"
    write_json(out_dir / style_rel, style_config)
    write_json(out_dir / mapping_rel, asset_mapping)

    figures_clean: List[Dict[str, Any]] = []
    svg_files: List[str] = []
    png_files: List[str] = []
    for f in render_manifest.get("figures", []):
        item = {
            "figure_id": f["figure_id"],
            "role": f.get("role", "unified"),
            "orientation": f.get("orientation"),
            "layout": f.get("layout"),
            "node_count": f.get("node_count"),
            "svg_path": f.get("svg_path"),
            "png_path": f.get("png_path"),
            "assets_used": f.get("assets_used", []),
            "preserved_elements": f.get("preserved_elements", []),
            "rasterizer": f.get("rasterizer"),
        }
        figures_clean.append(item)
        if f.get("svg_path"):
            svg_files.append(f["svg_path"])
        if f.get("png_path"):
            png_files.append(f["png_path"])

    limitations: List[str] = []
    for f in render_manifest.get("figures", []):
        if f.get("png_status") == "failed":
            limitations.append(f"{f['figure_id']}: PNG preview rasterization failed ({f.get('png_errors')}).")
    for w in audit_report.get("warnings", []):
        limitations.append(f"audit_warning: {w}")

    status = "completed" if audit_report.get("passed") else "needs_review"
    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "series_id": style_config.get("series_id"),
        "figures": figures_clean,
        "svg_files": svg_files,
        "png_files": png_files,
        "style_config_path": style_rel,
        "asset_mapping_path": mapping_rel,
        "style_config": {
            "palette": style_config.get("palette", {}),
            "typography": style_config.get("typography", {}),
            "geometry": style_config.get("geometry", {}),
        },
        "asset_mapping": {
            "assets": list((asset_mapping.get("assets") or {}).keys()),
            "stage_to_asset": asset_mapping.get("stage_to_asset", {}),
            "figure_asset_usage": asset_mapping.get("figure_asset_usage", {}),
        },
        "consistency_audit": {
            "passed": audit_report.get("passed"),
            "figure_count": audit_report.get("figure_count"),
            "figures_passed": audit_report.get("figures_passed"),
            "cross_series_checks": audit_report.get("cross_series_checks", {}),
            "errors": audit_report.get("errors", []),
            "warnings": audit_report.get("warnings", []),
        },
        "image_generation_runs": image_ledger or [],
        "limitations": limitations,
    }

    # Project common Harbor output_contract aliases cleanly without overriding explicit values
    contract_specs = parse_output_contract(case)
    alias_map: Dict[str, Any] = {
        "unified_figures": figures_clean,
        "output_figures": figures_clean,
        "generated_figures": figures_clean,
        "figure_manifest": figures_clean,
        "series_figures": figures_clean,
        "reusable_style_config": style_rel,
        "style_rules": result["style_config"],
        "asset_to_stage_mapping": asset_mapping.get("stage_to_asset", {}),
        "reusable_config": {"style_config_path": style_rel, "asset_mapping_path": mapping_rel},
        "deliverables": {
            "svg_files": svg_files,
            "png_files": png_files,
            "style_config_path": style_rel,
            "asset_mapping_path": mapping_rel,
        },
        "result": {
            "figures": figures_clean,
            "style_config_path": style_rel,
            "asset_mapping_path": mapping_rel,
            "audit_passed": audit_report.get("passed"),
        },
        "evidence": {
            "audit_passed": audit_report.get("passed"),
            "figure_checks": audit_report.get("figures", []),
            "image_generation_runs": image_ledger or [],
        },
        "uncertainty": limitations,
        "summary": (
            f"Unified {len(figures_clean)} series figures using locked style config ({style_rel}) "
            f"and asset mapping ({mapping_rel}); audit_passed={audit_report.get('passed')}."
        ),
    }

    for field, spec in contract_specs.items():
        if field in result:
            continue
        if field in alias_map:
            val = alias_map[field]
            # Respect file-type expectation if contract expects a single file path string
            t = str(spec.get("type") or "").lower()
            if t in ("string", "file", "path", "filepath", "artifact") and isinstance(val, dict):
                if "style" in field.lower():
                    val = style_rel
                elif "asset" in field.lower() or "mapping" in field.lower():
                    val = mapping_rel
                else:
                    val = style_rel
            result[field] = val

    if patch:
        result.update(patch)

    return result


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build and validate /app/output/result.json.")
    ap.add_argument("--case", default="/input/case.json", help="Path to case.json")
    ap.add_argument("--style", required=False, help="Path to style_config.json")
    ap.add_argument("--mapping", required=False, help="Path to asset_mapping.json")
    ap.add_argument("--manifest", required=False, help="Path to render_manifest.json")
    ap.add_argument("--audit", required=False, help="Path to audit_report.json")
    ap.add_argument("--ledger", default=None, help="Optional image_gen_ledger.json")
    ap.add_argument("--patch-result", default=None, help="Optional JSON file merged into result.json for custom contract fields")
    ap.add_argument("--out", default="/app/output", help="Output directory (default: /app/output)")
    ap.add_argument("--validate-only", action="store_true", help="Only validate existing <out>/result.json")
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    case = read_json(args.case) if args.case and Path(args.case).exists() else {}
    res_path = out_dir / "result.json"

    if args.validate_only:
        if not res_path.exists():
            print(f"[finalize_result] ERROR: {res_path} does not exist")
            return 1
        result = read_json(res_path)
        errs = validate_result_against_contract(result, case, out_dir)
        print(f"[finalize_result] validate_only valid={len(errs) == 0} errors={len(errs)}")
        for e in errs:
            print(f"  ERROR: {e}")
        return 0 if not errs else 1

    for req_arg, label in ((args.style, "--style"), (args.manifest, "--manifest"), (args.audit, "--audit")):
        if not req_arg or not Path(req_arg).exists():
            print(f"[finalize_result] ERROR: missing required input {label}: {req_arg}", file=sys.stderr)
            return 2

    style = read_json(args.style)
    if args.mapping and Path(args.mapping).exists():
        mapping = read_json(args.mapping)
    else:
        mapping = {
            "schema_version": "series-asset-mapping/v1",
            "series_id": style.get("series_id", "scientific-series"),
            "locked": True,
            "assets": {},
            "stage_to_asset": {},
            "figure_asset_usage": {},
        }
    manifest = read_json(args.manifest)
    audit = read_json(args.audit)
    ledger = read_json(args.ledger) if args.ledger and Path(args.ledger).exists() else None
    patch = read_json(args.patch_result) if args.patch_result and Path(args.patch_result).exists() else None

    result = build_result_payload(case, style, mapping, manifest, audit, out_dir, image_ledger=ledger, patch=patch)
    write_json(res_path, result)

    errs = validate_result_against_contract(result, case, out_dir)
    print(f"[finalize_result] wrote {res_path} valid={len(errs) == 0} status={result['status']} errors={len(errs)}")
    for e in errs:
        print(f"  ERROR: {e}")
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())
