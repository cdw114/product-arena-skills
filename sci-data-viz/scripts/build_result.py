#!/usr/bin/env python3
"""Strict JSON Schema validator and factual result.json assembler (zero canned prose or speculative alias bloat)."""

from __future__ import annotations

import argparse
import copy
import datetime as _dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from data_io import atomic_write_text, dumps_strict_json  # noqa: E402


def _read_json_optional(path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path or not Path(path).exists():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _resolve_success_status(contract: Dict[str, Any]) -> str:
    raw = contract.get("raw_contract")
    enum_vals: List[str] = []
    if isinstance(raw, dict):
        if isinstance(raw.get("status_enum"), list):
            enum_vals = [str(x) for x in raw["status_enum"]]
        elif isinstance(raw.get("properties"), dict) and isinstance(raw["properties"].get("status"), dict):
            ev = raw["properties"]["status"].get("enum")
            if isinstance(ev, list):
                enum_vals = [str(x) for x in ev]
    if enum_vals:
        for cand in ("ok", "completed", "success"):
            if cand in enum_vals:
                return cand
        return enum_vals[0]
    return "ok"


def _is_type_match(val: Any, expected_type: Any) -> bool:
    if isinstance(expected_type, list):
        return any(_is_type_match(val, t) for t in expected_type)
    if expected_type == "null":
        return val is None
    if expected_type == "boolean":
        return isinstance(val, bool)
    if expected_type == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected_type == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected_type == "string":
        return isinstance(val, str)
    if expected_type == "array":
        return isinstance(val, list)
    if expected_type == "object":
        return isinstance(val, dict)
    return True


def validate_json_schema(instance: Any, schema: Any, path: str = "$") -> List[str]:
    errors: List[str] = []
    if not isinstance(schema, dict):
        return errors
    if not any(k in schema for k in ("type", "properties", "required", "additionalProperties", "enum", "items", "minItems", "maxItems")):
        return errors
    if "type" in schema and not _is_type_match(instance, schema["type"]):
        errors.append(f"{path}: expected type {schema['type']!r}, got {type(instance).__name__}")
        return errors
    if "enum" in schema and isinstance(schema["enum"], list) and instance not in schema["enum"]:
        errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if isinstance(instance, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for rk in (schema.get("required") or []):
            if rk not in instance or instance[rk] is None:
                ps = props.get(rk) if isinstance(props.get(rk), dict) else {}
                allows_null = ps.get("type") == "null" or (isinstance(ps.get("type"), list) and "null" in ps["type"])
                if rk not in instance or not allows_null:
                    errors.append(f"{path}.{rk}: missing required field")
        if schema.get("additionalProperties") is False and props:
            extra = sorted(k for k in instance.keys() if k not in set(props.keys()))
            if extra:
                errors.append(f"{path}: additionalProperties=false violated by keys {extra}")
        for k, sub_s in props.items():
            if k in instance:
                errors.extend(validate_json_schema(instance[k], sub_s, f"{path}.{k}"))

    elif isinstance(instance, list):
        if isinstance(schema.get("minItems"), int) and len(instance) < schema["minItems"]:
            errors.append(f"{path}: array length {len(instance)} < minItems {schema['minItems']}")
        if isinstance(schema.get("maxItems"), int) and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(instance)} > maxItems {schema['maxItems']}")
        if isinstance(schema.get("items"), dict):
            for idx, item in enumerate(instance):
                errors.extend(validate_json_schema(item, schema["items"], f"{path}[{idx}]"))
    return errors


def _prune_additional_properties(instance: Any, schema: Any) -> Tuple[Any, List[str]]:
    pruned: List[str] = []
    if not isinstance(schema, dict) or not isinstance(instance, dict):
        return instance, pruned
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    out = dict(instance)
    if (schema.get("additionalProperties") is False or schema.get("additional_properties") is False) and props:
        allowed = set(props.keys())
        for k in list(out.keys()):
            if k not in allowed:
                out.pop(k, None)
                pruned.append(k)
    for k, sub_s in props.items():
        if k in out and isinstance(out[k], dict) and isinstance(sub_s, dict):
            out[k], sub_p = _prune_additional_properties(out[k], sub_s)
            pruned.extend(f"{k}.{sp}" for sp in sub_p)
    return out, pruned


def _deep_merge_override(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        merged = dict(base)
        for k, v in override.items():
            merged[k] = _deep_merge_override(merged.get(k), v)
        return merged
    return copy.deepcopy(override)


def _auto_populate_strict_schema_node(
    schema: Dict[str, Any],
    existing: Any,
    *,
    path: str,
    known_scalar_map: Dict[str, Any],
    known_object_map: Dict[str, Any],
    unresolved: List[Dict[str, Any]],
) -> Any:
    if schema.get("type") == "object" or isinstance(schema.get("properties"), dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req = set(schema.get("required") or [])
        cur = dict(existing) if isinstance(existing, dict) else {}
        for k, sub_s in props.items():
            if not isinstance(sub_s, dict):
                continue
            sub_p = f"{path}.{k}"
            if k in cur and cur[k] is not None and not validate_json_schema(cur[k], sub_s, sub_p):
                continue
            if sub_s.get("type") == "object" or isinstance(sub_s.get("properties"), dict):
                seed = cur.get(k) if isinstance(cur.get(k), dict) else known_object_map.get(k)
                cur[k] = _auto_populate_strict_schema_node(sub_s, seed, path=sub_p, known_scalar_map=known_scalar_map, known_object_map=known_object_map, unresolved=unresolved)
            elif k in known_scalar_map and known_scalar_map[k] is not None:
                cand = known_scalar_map[k]
                if not validate_json_schema(cand, sub_s, sub_p):
                    cur[k] = cand
                elif k in req:
                    unresolved.append({"path": sub_p, "expected_type": sub_s.get("type"), "enum": sub_s.get("enum"), "reason": "Supply exact value via extra_fields in viz_plan.json."})
            elif k in req and (k not in cur or cur[k] is None):
                unresolved.append({"path": sub_p, "expected_type": sub_s.get("type"), "enum": sub_s.get("enum"), "minItems": sub_s.get("minItems"), "reason": "Required domain-specific contract field; supply via extra_fields in viz_plan.json."})
        if schema.get("additionalProperties") is False and props:
            cur = {k: v for k, v in cur.items() if k in props}
        return cur
    return existing


def _extract_contract_strictness(contract: Dict[str, Any]) -> Tuple[bool, List[str]]:
    raw = contract.get("raw_contract")
    strict = contract.get("additional_properties") is False or (isinstance(raw, dict) and (raw.get("additionalProperties") is False or raw.get("additional_properties") is False or raw.get("strict") is True))
    allowed: List[str] = list(contract.get("allowed_result_json_fields") or [])
    for k in contract.get("required_result_json_fields") or []:
        if k not in allowed:
            allowed.append(k)
    if isinstance(raw, dict) and isinstance(raw.get("properties"), dict):
        for k in raw["properties"].keys():
            if str(k) not in allowed:
                allowed.append(str(k))
    return strict, allowed


def build_result(
    *,
    case_profile: Optional[Dict[str, Any]] = None,
    viz_plan: Optional[Dict[str, Any]] = None,
    analysis_bundle: Optional[Dict[str, Any]] = None,
    manifests: Optional[List[Dict[str, Any]]] = None,
    verifications: Optional[List[Dict[str, Any]]] = None,
    mode: str = "final",
    extra_fields: Optional[Dict[str, Any]] = None,
    notes: Optional[List[str]] = None,
    out_dir: Optional[Path] = None,
    extra_deliverables_written: Optional[List[str]] = None,
) -> Dict[str, Any]:
    manifests, verifications = manifests or [], verifications or []
    extra_fields, notes = extra_fields or {}, notes or []
    extra_deliverables_written = list(extra_deliverables_written or [])

    case_id = (case_profile or {}).get("case_id") or extra_fields.get("case_id") or "unknown_case"
    contract = (case_profile or {}).get("output_contract") or {}
    raw_contract = contract.get("raw_contract")
    required_fields: List[str] = list(contract.get("required_result_json_fields") or ["case_id"])
    expected_files: List[str] = list(contract.get("expected_files") or [])

    sources: List[Dict[str, Any]] = []
    if case_profile:
        for td in case_profile.get("tabular_datasets", []):
            sources.append({"path": td["path"], "relative_path": td["relative_path"], "sha256": td["sha256"], "format": td["format"], "encoding": td.get("encoding"), "n_rows_raw": td["profile"]["n_rows"], "n_cols": td["profile"]["n_cols"]})
        for db in case_profile.get("sqlite_databases", []):
            sources.append({"path": db["path"], "relative_path": db["relative_path"], "sha256": db["sha256"], "format": "sqlite", "tables": [{"name": t["table"], "row_count": t["row_count"]} for t in db["tables"]], "broken_views": [bv.get("name") for bv in (db.get("broken_views") or [])]})
    elif analysis_bundle and analysis_bundle.get("source"):
        sources.append(analysis_bundle["source"])

    figures_out: List[Dict[str, Any]] = []
    ver_by_fig = {v.get("figure_id"): v for v in verifications}
    for m in manifests:
        fid, exp = m.get("figure_id"), m.get("exported_files") or {}
        cap_txt = Path(exp["caption"]).read_text(encoding="utf-8") if (exp.get("caption") and Path(exp["caption"]).exists()) else ""
        vrep = ver_by_fig.get(fid)
        figures_out.append({
            "figure_id": fid, "title": m.get("title"),
            "export_spec": {k: (m.get("export_spec") or {}).get(k) for k in ("journal_preset", "width_mm", "height_mm", "dpi")},
            "files": exp, "caption": cap_txt,
            "panels": [{"panel_id": p.get("panel_id"), "chart_type": p.get("chart_type"), "x_label": p.get("x_label_rendered"), "y_label": p.get("y_label_rendered"), "error_bar_definition": p.get("error_bar_definition")} for p in m.get("panels", [])],
            "verification_status": vrep.get("overall_status") if vrep else "not_run",
            "verification_summary": vrep.get("summary") if vrep else None,
        })

    execution_failures: List[Dict[str, Any]] = []
    if analysis_bundle and analysis_bundle.get("status") == "query_failed":
        execution_failures.append({"category": "sql_query_failed", "detail": analysis_bundle.get("error") or "Read-only SQLite query failed."})
    for v in verifications:
        for c in v.get("checks", []):
            if c.get("status") == "fail" and c.get("blocking", True):
                execution_failures.append({"category": "verification_blocking_failure", "figure_id": v.get("figure_id"), "check": c.get("check"), "detail": c.get("detail")})

    missing_materials: List[Dict[str, Any]] = []
    if case_profile and not case_profile.get("tabular_datasets") and not case_profile.get("sqlite_databases"):
        missing_materials.append({"category": "no_data_sources_found", "detail": "No tabular or SQLite data files found under input_dir."})

    cannot_determine: List[Dict[str, Any]] = []
    if analysis_bundle:
        for col in (analysis_bundle.get("high_missing_columns") or []):
            cannot_determine.append({"category": "high_missing_column", "column": col, "detail": f"Column '{col}' exceeds 50% missingness; excluded from inferential tests."})
        for col, cs in (analysis_bundle.get("censored_summary") or {}).items():
            cannot_determine.append({"category": "censored_values", "column": col, "n_censored": cs.get("n_censored")})

    uncertainty: List[Dict[str, Any]] = list(cannot_determine) + [{"category": "note", "detail": n} for n in notes]
    for m in manifests:
        for w in m.get("warnings", []):
            uncertainty.append({"category": "render_warning", "figure_id": m.get("figure_id"), "detail": w})

    hard_failures = sum(int((v.get("summary") or {}).get("hard_failed", 0)) for v in verifications)
    query_failed = bool(analysis_bundle and analysis_bundle.get("status") == "query_failed")
    success_token = _resolve_success_status(contract)
    status = "partial" if mode == "partial" else ("failed" if (query_failed and not figures_out) else ("partial" if (hard_failures > 0 or query_failed or not figures_out) else success_token))

    change_log: List[Dict[str, Any]] = list((analysis_bundle or {}).get("cleaning", {}).get("change_log", []))
    for m in manifests:
        for cl in m.get("data_source", {}).get("change_log", []):
            if cl not in change_log:
                change_log.append(cl)

    all_repro = list(dict.fromkeys(m["exported_files"].get("repro_script") for m in manifests if m.get("exported_files") and m["exported_files"].get("repro_script")))
    all_svgs = [m["exported_files"].get("svg") for m in manifests if m.get("exported_files") and m["exported_files"].get("svg")]
    all_pngs = [m["exported_files"].get("png") for m in manifests if m.get("exported_files") and m["exported_files"].get("png")]
    all_pdfs = [m["exported_files"].get("pdf") for m in manifests if m.get("exported_files") and m["exported_files"].get("pdf")]
    p_files = (manifests[0].get("exported_files") or {}) if manifests else {}
    p_dpi = (manifests[0].get("export_spec") or {}).get("dpi") if manifests else None
    cleaned_csv = (analysis_bundle or {}).get("cleaning", {}).get("cleaned_csv_path")
    summary_stats_file = str(out_dir / "summary_stats.json") if (out_dir and (out_dir / "summary_stats.json").exists()) else None

    compliance_checks = {
        "all_blocking_checks_passed": (hard_failures == 0) and len(verifications) > 0,
        "total_checks": sum(int((v.get("summary") or {}).get("total_checks", 0)) for v in verifications),
        "passed": sum(int((v.get("summary") or {}).get("passed", 0)) for v in verifications),
        "soft_warnings": sum(int((v.get("summary") or {}).get("warnings", 0)) for v in verifications),
        "hard_failures": hard_failures,
        "max_numerical_relative_error": max((float((v.get("summary") or {}).get("max_numerical_relative_error") or 0.0) for v in verifications), default=0.0),
    }
    export_artifact_obj = {
        "primary_png": all_pngs[0] if all_pngs else None, "primary_pdf": all_pdfs[0] if all_pdfs else None,
        "primary_svg": all_svgs[0] if all_svgs else None, "primary_manifest": p_files.get("manifest"),
        "primary_caption": p_files.get("caption"), "dpi": p_dpi,
        "all_files": [p for m in manifests for p in (m.get("exported_files") or {}).values() if p],
    }
    editable_source_obj = {
        "primary_repro_script": all_repro[0] if all_repro else None, "primary_editable_svg": all_svgs[0] if all_svgs else None,
        "cleaned_data_csv": cleaned_csv, "repro_scripts": all_repro, "editable_svgs": all_svgs,
    }
    figure_delivery_obj = {
        "primary_png": all_pngs[0] if all_pngs else None, "primary_pdf": all_pdfs[0] if all_pdfs else None,
        "primary_svg": all_svgs[0] if all_svgs else None, "caption_path": p_files.get("caption"), "dpi": p_dpi,
    }

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "sources": sources,
        "figures": figures_out,
        "analysis_results": {
            "cleaning": (analysis_bundle or {}).get("cleaning"),
            "sql_queries": (analysis_bundle or {}).get("sql_log", []),
            "summary_stats_file": summary_stats_file,
            "descriptives": (analysis_bundle or {}).get("descriptives", {}),
            "group_comparisons": (analysis_bundle or {}).get("group_comparisons", {}),
            "regressions": (analysis_bundle or {}).get("regressions", []),
            "research_questions": (viz_plan or {}).get("research_questions", []),
            "rejected_antipatterns": (viz_plan or {}).get("rejected_antipatterns", []),
        },
        "reproducibility": {"skill": "sci-data-viz", "version": "3.2.0", "deterministic_seed": 42, "repro_scripts": all_repro, "manifests": [m["exported_files"].get("manifest") for m in manifests if m.get("exported_files")]},
        "verification": {"reports": [{"figure_id": v.get("figure_id"), "overall_status": v.get("overall_status"), "summary": v.get("summary"), "defects": v.get("defects")} for v in verifications], "all_passed_without_fail": (hard_failures == 0) and len(verifications) > 0, "hard_failures": hard_failures},
        "uncertainty": uncertainty,
        "change_log": change_log,
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
    }

    structural_fields: Dict[str, Any] = {
        "compliance_checks": compliance_checks,
        "export_artifact": export_artifact_obj,
        "editable_source": editable_source_obj,
        "figure_delivery": figure_delivery_obj,
        "extra_deliverables": extra_deliverables_written if extra_deliverables_written else None,
    }

    for k, v in extra_fields.items():
        if k == "case_id" and case_id != "unknown_case":
            continue
        result[k] = _deep_merge_override(result.get(k), v)

    cl_clean = (analysis_bundle or {}).get("cleaning") or {}
    known_scalar_map: Dict[str, Any] = {
        "case_id": case_id, "status": status, "primary_png": all_pngs[0] if all_pngs else None,
        "primary_pdf": all_pdfs[0] if all_pdfs else None, "primary_svg": all_svgs[0] if all_svgs else None,
        "caption_path": p_files.get("caption"), "primary_caption": p_files.get("caption"),
        "repro_script": all_repro[0] if all_repro else None, "dpi": p_dpi,
        "n_raw": cl_clean.get("n_raw"), "n_clean": cl_clean.get("n_clean"),
        "extra_deliverables": extra_deliverables_written if extra_deliverables_written else None,
    }

    auto_populated: List[str] = []
    unresolved_fields: List[Dict[str, Any]] = []
    is_schema = isinstance(raw_contract, dict) and isinstance(raw_contract.get("properties"), dict)

    if is_schema:
        props = raw_contract["properties"]
        for req_k in required_fields:
            if req_k in result and result[req_k] is not None:
                continue
            if req_k in structural_fields and structural_fields[req_k] is not None:
                cand = structural_fields[req_k]
                if req_k not in props or not validate_json_schema(cand, props[req_k], f"$.{req_k}"):
                    result[req_k] = cand
                    auto_populated.append(req_k)
        result = _auto_populate_strict_schema_node(raw_contract, result, path="$", known_scalar_map=known_scalar_map, known_object_map=structural_fields, unresolved=unresolved_fields)
    else:
        for req_key in required_fields:
            if req_key in result and result[req_key] is not None:
                continue
            if req_key in structural_fields and structural_fields[req_key] is not None:
                result[req_key] = structural_fields[req_key]
                auto_populated.append(req_key)
            else:
                unresolved_fields.append({"path": f"$.{req_key}", "expected_type": None, "reason": "Custom required contract field; supply via extra_fields in viz_plan.json."})

    strict_prune, allowed_keys = _extract_contract_strictness(contract)
    pruned_keys: List[str] = []
    if is_schema:
        result, pruned_keys = _prune_additional_properties(result, raw_contract)
    elif strict_prune and allowed_keys:
        keep_set = set(allowed_keys)
        for k in list(result.keys()):
            if k not in keep_set:
                pruned_keys.append(k)
                result.pop(k, None)

    schema_errors: List[str] = validate_json_schema(result, raw_contract, "$") if is_schema else []
    pending_expected_files: List[str] = []
    if out_dir is not None and expected_files:
        for ef in expected_files:
            ef_name = str(ef).strip()
            if ef_name and ef_name != "result.json" and not (out_dir / ef_name).exists():
                pending_expected_files.append(ef_name)

    if (unresolved_fields or schema_errors) and result.get("status") == success_token:
        result["status"] = "partial"

    delivery_ready = (mode == "final" and len(figures_out) > 0 and hard_failures == 0 and not query_failed and not schema_errors and not unresolved_fields and not pending_expected_files)
    audit_payload = {
        "delivery_ready": delivery_ready, "required_fields": required_fields, "auto_mapped_fields": auto_populated,
        "unresolved_fields": unresolved_fields, "schema_errors": schema_errors, "pending_expected_files": pending_expected_files,
        "strict_additional_properties_false": strict_prune, "pruned_extra_keys": sorted(pruned_keys),
    }
    if not strict_prune:
        result["_contract_audit"] = audit_payload
    build_result.last_audit = audit_payload  # type: ignore[attr-defined]
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble /app/output/result.json honoring /input/case.json output_contract.")
    parser.add_argument("--profile", default="/app/work/case_profile.json")
    parser.add_argument("--viz-plan", default="/app/work/viz_plan.json")
    parser.add_argument("--analysis", default="/app/work/analysis_bundle.json")
    parser.add_argument("--manifest", action="append", default=[])
    parser.add_argument("--verification", action="append", default=[])
    parser.add_argument("--mode", choices=("partial", "final"), default="final")
    parser.add_argument("--extra-fields-json", default=None)
    parser.add_argument("--note", action="append", default=[])
    parser.add_argument("--out", default="/app/output/result.json")
    args = parser.parse_args()

    extra: Dict[str, Any] = {}
    if args.extra_fields_json:
        ep = Path(args.extra_fields_json)
        extra = json.loads(ep.read_text(encoding="utf-8")) if ep.exists() else json.loads(args.extra_fields_json)

    out_p = Path(args.out)
    res = build_result(
        case_profile=_read_json_optional(args.profile),
        viz_plan=_read_json_optional(args.viz_plan),
        analysis_bundle=_read_json_optional(args.analysis),
        manifests=[m for p in args.manifest if (m := _read_json_optional(p)) is not None],
        verifications=[v for p in args.verification if (v := _read_json_optional(p)) is not None],
        mode=args.mode, extra_fields=extra, notes=args.note, out_dir=out_p.parent,
    )
    atomic_write_text(out_p, dumps_strict_json(res))

    audit = getattr(build_result, "last_audit", None) or res.get("_contract_audit") or {}
    print(dumps_strict_json({
        "case_id": res.get("case_id"), "status": res.get("status"), "delivery_ready": audit.get("delivery_ready"),
        "unresolved_fields": audit.get("unresolved_fields", []), "schema_errors": audit.get("schema_errors", []),
        "pending_expected_files": audit.get("pending_expected_files", []), "out": str(out_p),
    }))


if __name__ == "__main__":
    main()
