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
from inspect_case import parse_output_contract, parse_output_contract_policy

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
    """Validate result.json against case_id, output_contract types, additionalProperties, and real file existence."""
    errors: List[str] = []
    policy = parse_output_contract_policy(case)
    specs = policy["specs"]
    strict_ap = bool(policy.get("strict_additional_properties"))
    allowed_keys = policy.get("allowed_keys")
    allowed_set = set(allowed_keys) if isinstance(allowed_keys, list) else None

    expected_cid = case.get("case_id") or case.get("id")
    check_case_id = (not strict_ap) or (allowed_set is None) or ("case_id" in allowed_set)
    if check_case_id and expected_cid and result.get("case_id") != expected_cid:
        errors.append(f"case_id mismatch: expected '{expected_cid}', got '{result.get('case_id')}'")

    if strict_ap and allowed_set is not None:
        extra_keys = sorted(k for k in result.keys() if k not in allowed_set)
        if extra_keys:
            errors.append(f"disallowed extra top-level keys under additionalProperties=false: {extra_keys}")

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

    # Verify paths referenced inside standard Wenyon alias containers when present
    ed = result.get("editable_source")
    if isinstance(ed, dict):
        for sp in ed.get("svg_files", []) or []:
            if sp and not _artifact_exists(str(sp), out_dir):
                errors.append(f"editable_source.svg_files: file '{sp}' missing or empty")
        for ck in ("style_config_path", "asset_mapping_path"):
            cv = ed.get(ck)
            if cv and not _artifact_exists(str(cv), out_dir):
                errors.append(f"editable_source.{ck}: file '{cv}' missing or empty")

    ex = result.get("export_artifact")
    if isinstance(ex, dict):
        for pp in ex.get("png_files", []) or []:
            if pp and not _artifact_exists(str(pp), out_dir):
                errors.append(f"export_artifact.png_files: file '{pp}' missing or empty")
        for sp in ex.get("svg_files", []) or []:
            if sp and not _artifact_exists(str(sp), out_dir):
                errors.append(f"export_artifact.svg_files: file '{sp}' missing or empty")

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

    missing_materials: List[str] = []
    cannot_determine: List[str] = []
    execution_failures: List[str] = []

    def _add_unique(bucket: List[str], msg: str) -> None:
        m = str(msg).strip()
        if m and m not in bucket:
            bucket.append(m)

    # 1. Explicit tri-partite disclosures if upstream artifacts already provided them
    for src_obj in (asset_mapping, render_manifest, audit_report):
        if not isinstance(src_obj, dict):
            continue
        for m in src_obj.get("missing_materials", []) or []:
            _add_unique(missing_materials, m)
        for m in src_obj.get("missing_files", []) or []:
            _add_unique(missing_materials, m)
        for u in src_obj.get("cannot_determine", []) or []:
            _add_unique(cannot_determine, u)
        for ef in src_obj.get("execution_failures", []) or []:
            _add_unique(execution_failures, ef)

    # 2. Execution failures from PNG rasterization, image-gen ledger, and audit errors
    png_pixel_unverified = False
    for f in render_manifest.get("figures", []):
        if f.get("png_status") == "failed":
            _add_unique(
                execution_failures,
                f"{f['figure_id']}: PNG preview rasterization failed ({f.get('png_errors')}).",
            )
        elif f.get("png_status") == "rendered":
            pinfo = f.get("png_info") or {}
            if isinstance(pinfo, dict) and pinfo.get("non_blank") is None:
                png_pixel_unverified = True

    if png_pixel_unverified:
        _add_unique(
            cannot_determine,
            "png_pixel_analysis: Pillow unavailable; PNG file existence and dimensions verified, "
            "but pixel-level blankness and background uniformity cannot be determined automatically.",
        )

    for entry in (image_ledger or []):
        if isinstance(entry, dict) and str(entry.get("status", "")).lower() in ("failed", "error"):
            _add_unique(
                execution_failures,
                f"image_gen[{entry.get('target', entry.get('id', 'call'))}]: {entry.get('error', 'generation failed')}",
            )

    for err in audit_report.get("errors", []) or []:
        err_s = str(err)
        low = err_s.lower()
        if any(k in low for k in ("missing", "not found", "does not exist", "broken <use>", "未提供", "缺失")):
            _add_unique(missing_materials, err_s)
        _add_unique(execution_failures, err_s)

    for w in audit_report.get("warnings", []) or []:
        w_s = str(w)
        low = w_s.lower()
        if any(k in low for k in ("missing", "not found", "未提供", "缺失")):
            _add_unique(missing_materials, f"audit_warning: {w_s}")
        elif any(k in low for k in ("fail", "error", "crash")):
            _add_unique(execution_failures, f"audit_warning: {w_s}")
        else:
            _add_unique(cannot_determine, f"audit_warning: {w_s}")

    limitations: List[str] = []
    for item in missing_materials + cannot_determine + execution_failures:
        _add_unique(limitations, item)

    limitation_details: Dict[str, List[str]] = {
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
    }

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
        "limitation_details": limitation_details,
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
    }

    # Project common Harbor / Wenyon output_contract aliases cleanly without overriding explicit values
    contract_policy = parse_output_contract_policy(case)
    contract_specs = contract_policy["specs"]
    change_records: List[Dict[str, Any]] = []
    for f in render_manifest.get("figures", []):
        change_records.append(
            {
                "figure_id": f.get("figure_id"),
                "role": f.get("role", "unified"),
                "layout": f.get("layout"),
                "svg_path": f.get("svg_path"),
                "png_path": f.get("png_path"),
                "terms_replaced": f.get("terms_replaced", 0),
                "assets_injected": len(f.get("assets_used", []) or []),
                "preserved_element_count": len(f.get("preserved_elements", []) or []),
                "style_config_path": style_rel,
                "asset_mapping_path": mapping_rel,
            }
        )

    exceptions_list: List[Any] = list(audit_report.get("errors") or [])
    editable_source_val: Dict[str, Any] = {
        "svg_files": svg_files,
        "style_config_path": style_rel,
        "asset_mapping_path": mapping_rel,
    }
    export_artifact_val: Dict[str, Any] = {
        "png_files": png_files,
        "svg_files": svg_files,
        "figures": figures_clean,
    }
    primary_result_val: Dict[str, Any] = {
        "figures": figures_clean,
        "svg_files": svg_files,
        "png_files": png_files,
        "style_config_path": style_rel,
        "asset_mapping_path": mapping_rel,
        "audit_passed": audit_report.get("passed"),
    }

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
        "editable_source": editable_source_val,
        "export_artifact": export_artifact_val,
        "content_map": figures_clean,
        "compliance_checks": result["consistency_audit"],
        "exceptions": exceptions_list,
        "primary_result": primary_result_val,
        "change_records": change_records,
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

    def _coerce_alias(field_name: str, raw_val: Any, spec: Dict[str, Any]) -> Any:
        raw_t = spec.get("type")
        types = [raw_t.lower()] if isinstance(raw_t, str) else (
            [str(x).lower() for x in raw_t if isinstance(x, str)] if isinstance(raw_t, list) else []
        )
        if not types or any(_matches_type(raw_val, t) for t in types):
            return raw_val
        t = next((x for x in types if x != "null"), types[0])
        if t in ("string", "file", "path", "filepath", "artifact"):
            if field_name == "editable_source":
                return svg_files[0] if svg_files else style_rel
            if field_name == "export_artifact":
                return png_files[0] if png_files else (svg_files[0] if svg_files else style_rel)
            if field_name == "primary_result":
                return svg_files[0] if svg_files else style_rel
            if "asset" in field_name.lower() or "mapping" in field_name.lower():
                return mapping_rel
            return style_rel
        if t == "array":
            if field_name == "editable_source":
                return svg_files + [style_rel, mapping_rel]
            if field_name == "export_artifact":
                items_t = str((spec.get("items") or {}).get("type") or "").lower() if isinstance(spec.get("items"), dict) else ""
                if items_t == "object":
                    return figures_clean
                return png_files if png_files else svg_files
            if field_name == "compliance_checks":
                return list(audit_report.get("figures", []) or [])
            if field_name == "primary_result":
                return figures_clean
        if t == "object":
            if field_name == "content_map":
                return {item["figure_id"]: item for item in figures_clean}
            if field_name == "exceptions":
                return {"errors": exceptions_list, "warnings": list(audit_report.get("warnings") or [])}
            if field_name == "change_records":
                return {
                    "figures": change_records,
                    "style_config_path": style_rel,
                    "asset_mapping_path": mapping_rel,
                }
        return raw_val

    for field, spec in contract_specs.items():
        if field in result:
            continue
        if field in alias_map:
            result[field] = _coerce_alias(field, alias_map[field], spec)

    if patch:
        result.update(patch)

    if contract_policy.get("strict_additional_properties") and isinstance(contract_policy.get("allowed_keys"), list):
        allowed_set = set(contract_policy["allowed_keys"])
        result = {k: v for k, v in result.items() if k in allowed_set}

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
    if args.case and isinstance(case, dict) and "output_contract" not in case:
        mat_cand = Path(args.case).parent / "material.json"
        if mat_cand.exists():
            try:
                mat_data = read_json(mat_cand)
                if isinstance(mat_data, dict):
                    if "output_contract" in mat_data:
                        case = {**case, "output_contract": mat_data["output_contract"]}
                    if not case.get("case_id") and mat_data.get("case_id"):
                        case = {**case, "case_id": mat_data["case_id"]}
            except Exception:
                pass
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
    status_display = result.get("status", "completed" if audit.get("passed") else "needs_review")
    print(f"[finalize_result] wrote {res_path} valid={len(errs) == 0} status={status_display} errors={len(errs)}")
    for e in errs:
        print(f"  ERROR: {e}")
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())
