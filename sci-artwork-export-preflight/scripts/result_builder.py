#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
result_builder.py — Build platform-compliant result.json and resolve any
output_contract declared by case.json or requirements JSON.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_METADATA_KEYS = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "required_keys", "required_fields", "fields",
    "description", "title", "additionalProperties",
    "artifacts", "expected_artifacts", "expected_files", "output_files", "files",
}
_FILE_TYPES = {"file", "path", "file-path", "filepath", "artifact"}


def _norm_spec(val: Any) -> dict:
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        low = val.lower().strip()
        if low in _FILE_TYPES or low in ("object", "array", "string", "integer", "number", "boolean", "null"):
            return {"type": low}
        return {"description": val}
    return {}


def parse_output_contract(case: Optional[dict]) -> Tuple[Dict[str, dict], List[str]]:
    if not isinstance(case, dict):
        return {}, []
    contract = case.get("output_contract")
    specs: Dict[str, dict] = {}
    req_artifacts: List[str] = []

    if isinstance(contract, list):
        entries = contract
    elif isinstance(contract, dict):
        for name, schema in contract.items():
            if name not in _METADATA_KEYS:
                specs[name] = _norm_spec(schema)
        props = contract.get("properties")
        if isinstance(props, dict):
            req = contract.get("required")
            for name, schema in props.items():
                if not isinstance(req, list) or name in req:
                    specs[name] = _norm_spec(schema)
        fields = contract.get("fields")
        if isinstance(fields, dict):
            for name, schema in fields.items():
                specs[name] = _norm_spec(schema)
        entries = list(fields) if isinstance(fields, list) else []
        for rkey in ("required", "required_keys", "required_fields"):
            req = contract.get(rkey)
            if isinstance(req, list):
                entries += [r for r in req if isinstance(r, str)]
        for akey in ("artifacts", "expected_artifacts", "expected_files", "output_files", "files"):
            arts = contract.get(akey)
            if isinstance(arts, list):
                for item in arts:
                    if isinstance(item, str):
                        if item not in req_artifacts:
                            req_artifacts.append(item)
                    elif isinstance(item, dict) and item.get("required", True):
                        p = item.get("path") or item.get("filename") or item.get("name")
                        if isinstance(p, str) and p not in req_artifacts:
                            req_artifacts.append(p)
    else:
        entries = []

    for entry in entries:
        if isinstance(entry, str):
            specs.setdefault(entry, {})
        elif isinstance(entry, dict):
            name = entry.get("name")
            if isinstance(name, str) and entry.get("required", True):
                specs[name] = {**specs.get(name, {}), **entry}
    return specs, req_artifacts


def _is_file_spec(spec: dict) -> bool:
    return any(isinstance(spec.get(k), str) and spec[k].lower() in _FILE_TYPES for k in ("type", "format"))


def _normalize_contract_artifact_rel(raw_rel: str) -> str:
    """Normalize Harbor/relative artifact paths like '/app/output/foo.tif', 'output/foo.tif', './foo.tif' -> 'foo.tif'."""
    s = str(raw_rel).strip().replace("\\", "/")
    for prefix in ("/app/output/", "app/output/", "/output/", "output/", "./"):
        if s.startswith(prefix):
            s = s[len(prefix):]
    while s.startswith("/"):
        s = s[1:]
    return s


def _select_schema_status(base_status: str, status_spec: Optional[dict]) -> str:
    """Align status string ('success'|'partial'|'failed') to an explicit JSON Schema enum if declared."""
    if not isinstance(status_spec, dict):
        return base_status
    enum_vals = status_spec.get("enum")
    if not isinstance(enum_vals, list) or not enum_vals:
        return base_status
    if base_status in enum_vals:
        return base_status
    alias_groups = {
        "success": ("completed", "complete", "ok", "passed", "pass", "done", "succeeded"),
        "partial": ("partial", "incomplete", "warning", "warnings", "needs_review"),
        "failed": ("failed", "error", "fail"),
    }
    for cand in alias_groups.get(base_status, ()):
        if cand in enum_vals:
            return cand
    return base_status


def _build_artifacts_for_schema(
    spec_file_name: str,
    out_dir: Path,
    artifacts_spec: Optional[dict],
) -> Any:
    """Return dict by default, or array (of strings or objects) when output_contract declares type='array'."""
    default_dict = {
        "artwork": spec_file_name,
        "preflight": "preflight.json",
        "result": "result.json",
    }
    if not isinstance(artifacts_spec, dict):
        return default_dict
    if str(artifacts_spec.get("type", "")).lower() != "array":
        return default_dict
    items = artifacts_spec.get("items")
    if isinstance(items, dict) and str(items.get("type", "")).lower() == "object":
        out_list = []
        for role, fname in (("artwork", spec_file_name), ("preflight", "preflight.json"), ("result", "result.json")):
            fp = out_dir / fname
            entry: Dict[str, Any] = {"role": role, "path": fname}
            if fp.is_file():
                entry["size_bytes"] = fp.stat().st_size
            out_list.append(entry)
        return out_list
    return [spec_file_name, "preflight.json", "result.json"]


def _build_change_records(
    preflight: Dict[str, Any],
    prep_report: Optional[Any] = None,
    export_meta: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Build honest, auditable change records of every non-destructive adjustment applied."""
    records: List[Dict[str, Any]] = []
    if prep_report is not None:
        orig_in = getattr(prep_report, "original_size_in", None)
        tgt_in = getattr(prep_report, "target_size_in", None)
        tgt_mm = getattr(prep_report, "target_size_mm", None)
        if orig_in and tgt_in and (abs(orig_in[0] - tgt_in[0]) > 1e-3 or abs(orig_in[1] - tgt_in[1]) > 1e-3):
            records.append({
                "category": "physical_canvas_size",
                "action": "resized_fixed_canvas",
                "details": f"Resized canvas from {orig_in[0]:.3f}x{orig_in[1]:.3f} in to {tgt_mm[0]:.2f}x{tgt_mm[1]:.2f} mm without bbox_inches='tight'.",
            })
        for sub in getattr(prep_report, "font_substitutions", []) or []:
            records.append({"category": "font_fallback", "action": "promoted_fallback_font", "details": sub})
        fs_adj = int(getattr(prep_report, "font_size_adjustments", 0) or 0)
        if fs_adj > 0:
            records.append({
                "category": "font_size",
                "action": "clamped_font_sizes",
                "count": fs_adj,
                "details": f"Clamped {fs_adj} text artist(s) to requested font size bounds.",
            })
        lw_adj = int(getattr(prep_report, "line_width_adjustments", 0) or 0)
        if lw_adj > 0:
            records.append({
                "category": "line_width",
                "action": "clamped_stroke_widths",
                "count": lw_adj,
                "details": f"Enforced stroke width bounds across {lw_adj} stroked artist(s).",
            })
        tr_flat = int(getattr(prep_report, "transparency_artists_flattened", 0) or 0)
        if tr_flat > 0:
            records.append({
                "category": "transparency",
                "action": "flattened_alpha",
                "count": tr_flat,
                "details": f"Flattened {tr_flat} translucent artist(s) against local opaque background.",
            })
        if getattr(prep_report, "layout_reflow_applied", False):
            records.append({
                "category": "layout_reflow",
                "action": "fixed_canvas_reflow",
                "iterations": int(getattr(prep_report, "layout_reflow_iterations", 0) or 0),
                "details": "Applied fixed-canvas anti-clipping/anti-overlap layout adjustment.",
            })
        for note in getattr(prep_report, "notes", []) or []:
            records.append({"category": "prep_note", "action": "adjustment", "details": str(note)})
    if export_meta is not None:
        cm_method = getattr(export_meta, "color_conversion_method", None)
        if cm_method:
            records.append({
                "category": "export_and_color",
                "action": str(cm_method),
                "tools": list(getattr(export_meta, "tools_used", []) or []),
                "details": f"Exported {getattr(export_meta, 'format', '')} using {cm_method}.",
            })
        for note in getattr(export_meta, "notes", []) or []:
            records.append({"category": "export_note", "action": "note", "details": str(note)})
    if not records:
        records.append({
            "category": "export",
            "action": "preflight_completed",
            "details": f"Export/preflight executed with all_pass={bool(preflight.get('all_pass', False))}.",
        })
    return records


def _build_sources(
    req_path: Optional[Path],
    plot_script_path: Optional[Path],
    spec_file_name: str,
) -> List[Dict[str, Any]]:
    srcs: List[Dict[str, Any]] = []
    if req_path:
        srcs.append({"role": "requirements_spec", "file": req_path.name})
    if plot_script_path:
        srcs.append({"role": "plot_script", "file": plot_script_path.name, "entry_point": "make_figure()"})
    srcs.append({"role": "measured_artwork", "file": spec_file_name})
    srcs.append({"role": "preflight_report", "file": "preflight.json"})
    return srcs


def _build_uncertainty(preflight: Dict[str, Any]) -> List[str]:
    items: List[str] = []
    for w in preflight.get("warnings", []) or []:
        s = str(w).strip()
        if s and s not in items:
            items.append(s)
    for nt in preflight.get("not_tested_externally", []) or []:
        s = str(nt).strip()
        if s and s not in items:
            items.append(s)
    return items


def discover_case_json(req_path: Path, explicit_case_path: Optional[Path] = None) -> Optional[dict]:
    if explicit_case_path and explicit_case_path.is_file():
        try:
            data = json.loads(explicit_case_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass

    req_raw: Optional[dict] = None
    try:
        raw = json.loads(req_path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            req_raw = raw
            if "output_contract" in raw:
                return raw
    except Exception:
        pass

    # Check sibling or parent case.json, $INPUT_DIR/case.json, and /input/case.json
    candidates: List[Path] = [
        req_path.parent / "case.json",
        req_path.parent.parent / "case.json",
    ]
    env_in = os.environ.get("INPUT_DIR", "").strip()
    if env_in:
        candidates.append(Path(env_in) / "case.json")
    candidates.append(Path("/input/case.json"))
    for cand in candidates:
        if cand and cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except Exception:
                continue

    if req_raw is not None and ("case_id" in req_raw or "id" in req_raw):
        return req_raw
    return None


def _extract_target_dpi(
    checks: Dict[str, Any],
    req_path: Optional[Path],
    spec_overview: Optional[Dict[str, Any]],
) -> Optional[float]:
    if isinstance(spec_overview, dict):
        for k in ("target_dpi", "min_dpi", "dpi"):
            v = spec_overview.get(k)
            if isinstance(v, (int, float)):
                return float(v)
    dpi_req = checks.get("resolution_dpi", {}).get("required")
    if isinstance(dpi_req, dict):
        for k in ("target_dpi", "min_dpi", "dpi"):
            v = dpi_req.get(k)
            if isinstance(v, (int, float)):
                return float(v)
    elif isinstance(dpi_req, (int, float)):
        return float(dpi_req)
    if req_path and req_path.is_file():
        try:
            from spec_parser import parse_spec_file
            sp = parse_spec_file(req_path)
            if sp.target_dpi is not None:
                return float(sp.target_dpi)
            if sp.min_dpi is not None:
                return float(sp.min_dpi)
        except Exception:
            pass
    return None


def build_result_json(
    spec_file_name: str,
    spec_format: str,
    out_dir: Path,
    preflight: Dict[str, Any],
    case_data: Optional[Dict[str, Any]] = None,
    req_path: Optional[Path] = None,
    plot_script_path: Optional[Path] = None,
    skill_name: str = "sci-artwork-export-preflight",
    spec_overview: Optional[Dict[str, Any]] = None,
    failure_reason: Optional[str] = None,
    missing_dependencies: Optional[List[str]] = None,
    prep_report: Optional[Any] = None,
    export_meta: Optional[Any] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    all_pass = bool(preflight.get("all_pass", False))
    artwork_exists = (out_dir / spec_file_name).is_file()
    failed_checks = preflight.get("summary", {}).get("failed_checks", [])

    # Pre-parse contract so status enum and artifacts type honor declared JSON Schema
    field_specs, req_artifacts = parse_output_contract(case_data)
    status_schema = field_specs.get("status")
    artifacts_schema = field_specs.get("artifacts")

    if artwork_exists and all_pass:
        base_status = "success"
        status_reason = "Artwork exported and passed all real-file preflight checks."
    elif artwork_exists:
        base_status = "partial"
        status_reason = (
            "Artwork exported, but one or more real-file preflight checks failed: "
            + ", ".join(failed_checks)
        )
    else:
        base_status = "failed"
        status_reason = failure_reason or "Target artwork file was not produced."

    status = _select_schema_status(base_status, status_schema)

    case_id = None
    if isinstance(case_data, dict):
        case_id = case_data.get("case_id") or case_data.get("id")
    if not case_id and req_path:
        case_id = req_path.stem
    if not case_id:
        case_id = Path(spec_file_name).stem

    checks = preflight.get("checks", {})
    diag = preflight.get("diagnostics") or {}
    # Support both official S06 flat numeric checks (width_mm, height_mm, dpi, file_size_mb) and legacy dict checks
    w_meas = checks.get("width_mm", {}).get("measured")
    h_meas = checks.get("height_mm", {}).get("measured")
    if w_meas is None and isinstance(checks.get("physical_size_mm", {}).get("measured"), dict):
        w_meas = checks["physical_size_mm"]["measured"].get("width_mm")
        h_meas = checks["physical_size_mm"]["measured"].get("height_mm")

    dpi_val_raw = checks.get("dpi", {}).get("measured")
    if isinstance(dpi_val_raw, (int, float)):
        measured_dpi_val: Optional[float] = float(dpi_val_raw)
    else:
        dpi_measured = checks.get("resolution_dpi", {}).get("measured") or {}
        measured_dpi_val = (
            dpi_measured.get("x_dpi")
            if isinstance(dpi_measured, dict) and dpi_measured.get("x_dpi") is not None
            else (dpi_measured.get("y_dpi") if isinstance(dpi_measured, dict) else None)
        )

    color_measured = checks.get("color_mode", {}).get("measured")
    comp_measured = checks.get("compression", {}).get("measured")
    size_mb_meas = checks.get("file_size_mb", {}).get("measured")
    size_measured = diag.get("file_size_bytes")
    if size_measured is None:
        size_measured = checks.get("file_size_bytes", {}).get("measured")
    if size_measured is None and isinstance(size_mb_meas, (int, float)):
        size_measured = int(round(float(size_mb_meas) * 1024 * 1024))

    target_dpi_val = _extract_target_dpi(checks, req_path, spec_overview)
    physical_size_val = (
        {"width_mm": w_meas, "height_mm": h_meas}
        if (w_meas is not None or h_meas is not None)
        else None
    )

    artifacts = _build_artifacts_for_schema(spec_file_name, out_dir, artifacts_schema)
    change_records = _build_change_records(preflight, prep_report=prep_report, export_meta=export_meta)
    sources = _build_sources(req_path, plot_script_path, spec_file_name)
    uncertainty = _build_uncertainty(preflight)

    measured_overview = {
        "format": checks.get("format", {}).get("measured"),
        "width_mm": w_meas,
        "height_mm": h_meas,
        "dpi": measured_dpi_val,
        "color_mode": color_measured,
        "compression": comp_measured,
        "file_size_bytes": size_measured,
        "file_size_mb": size_mb_meas if isinstance(size_mb_meas, (int, float)) else (round(size_measured / (1024 * 1024), 4) if isinstance(size_measured, (int, float)) else None),
    }

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "status_reason": status_reason,
        "generated_at": now_iso,
        "skill": skill_name,
        "file_name": spec_file_name,
        "artwork_file": spec_file_name,
        "output_file": spec_file_name,
        "format": spec_format,
        "preflight_file": "preflight.json",
        "all_pass": all_pass,
        "artifacts": artifacts,
        "sources": sources,
        "uncertainty": uncertainty,
        "change_records": change_records,
        "summary": preflight.get("summary", {}),
        "checks": checks,
        "warnings": preflight.get("warnings", []),
        "not_tested_externally": preflight.get("not_tested_externally", []),
        "inputs": {
            "requirements_file": req_path.name if req_path else None,
            "plot_script": plot_script_path.name if plot_script_path else None,
        },
        "measured_overview": measured_overview,
    }
    if missing_dependencies:
        result["missing_dependencies"] = list(missing_dependencies)
    if isinstance(extra_fields, dict):
        for ek, ev in extra_fields.items():
            if ek not in ("all_pass", "checks", "summary"):
                result[ek] = ev

    # Resolve dynamic output_contract fields if declared by case.json
    if field_specs or req_artifacts:
        export_summary_obj = {
            "file_name": spec_file_name,
            "format": checks.get("format", {}).get("measured") or spec_format,
            "all_pass": all_pass,
            "measured_overview": measured_overview,
            "summary": preflight.get("summary", {}),
            "warnings_count": len(preflight.get("warnings", [])),
        }
        semantic_map = {
            "case_id": lambda: result["case_id"],
            "status": lambda: result["status"],
            "status_reason": lambda: result["status_reason"],
            "generated_at": lambda: result["generated_at"],
            "file_name": lambda: spec_file_name,
            "output_file": lambda: spec_file_name,
            "artwork_file": lambda: spec_file_name,
            "artwork_path": lambda: spec_file_name,
            "exported_file": lambda: spec_file_name,
            "exported_artwork": lambda: spec_file_name,
            "output_artwork": lambda: spec_file_name,
            "figure_file": lambda: spec_file_name,
            "output_files": lambda: [spec_file_name, "preflight.json", "result.json"],
            "files": lambda: [spec_file_name, "preflight.json", "result.json"],
            "deliverables": lambda: [spec_file_name, "preflight.json", "result.json"],
            "preflight_file": lambda: "preflight.json",
            "preflight_path": lambda: "preflight.json",
            "preflight_report": lambda: "preflight.json" if _is_file_spec(field_specs.get("preflight_report", {})) else preflight,
            "preflight": lambda: "preflight.json" if _is_file_spec(field_specs.get("preflight", {})) else preflight,
            "preflight_summary": lambda: preflight.get("summary", {}),
            "checks_summary": lambda: preflight.get("summary", {}),
            "all_pass": lambda: all_pass,
            "passed": lambda: all_pass,
            "validation_passed": lambda: all_pass,
            "preflight_passed": lambda: all_pass,
            "checks_passed": lambda: all_pass,
            "failed_checks": lambda: failed_checks,
            "checks": lambda: checks,
            "metrics": lambda: checks,
            "format": lambda: checks.get("format", {}).get("measured") or spec_format,
            "width_mm": lambda: measured_overview["width_mm"],
            "height_mm": lambda: measured_overview["height_mm"],
            "physical_size_mm": lambda: physical_size_val,
            "dimensions_mm": lambda: physical_size_val,
            "dimensions": lambda: physical_size_val,
            "size_mm": lambda: physical_size_val,
            "dpi": lambda: measured_dpi_val,
            "measured_dpi": lambda: measured_dpi_val,
            "dpi_measured": lambda: measured_dpi_val,
            "actual_dpi": lambda: measured_dpi_val,
            "resolution_dpi": lambda: measured_dpi_val,
            "target_dpi": lambda: target_dpi_val,
            "required_dpi": lambda: target_dpi_val,
            "color_mode": lambda: color_measured,
            "color_space": lambda: color_measured,
            "compression": lambda: comp_measured,
            "file_size_bytes": lambda: size_measured,
            "file_size_mb": lambda: round(size_measured / (1024 * 1024), 4) if isinstance(size_measured, (int, float)) else None,
            "has_transparency": lambda: (
                (checks.get("transparency", {}).get("measured") != "none")
                if isinstance(checks.get("transparency", {}).get("measured"), str)
                else (checks.get("transparency", {}).get("measured") or {}).get("has_transparency")
                if isinstance(checks.get("transparency", {}).get("measured"), dict)
                else None
            ),
            "vector_preserved": lambda: not bool(diag.get("is_full_page_raster_only", False)) if spec_format in ("PDF", "EPS") else False,
            "visual_integrity_passed": lambda: checks.get("visual_integrity", {}).get("pass", True),
            "warnings": lambda: preflight.get("warnings", []),
            "notes": lambda: preflight.get("warnings", []),
            "issues": lambda: failed_checks,
            "errors": lambda: [checks[k].get("details", k) for k in failed_checks if k in checks],
            "not_tested_externally": lambda: preflight.get("not_tested_externally", []),
            "artifacts": lambda: artifacts,
            "sources": lambda: sources,
            "evidence": lambda: sources,
            "uncertainty": lambda: uncertainty,
            "change_records": lambda: change_records,
            "changes": lambda: change_records,
            "change_log": lambda: change_records,
            "export_summary": lambda: export_summary_obj,
            "result": lambda: {
                "file_name": spec_file_name,
                "preflight_file": "preflight.json",
                "all_pass": all_pass,
                "measured_overview": measured_overview,
                "summary": preflight.get("summary", {}),
            },
        }
        filled: List[str] = []
        missing: List[str] = []
        for fname in field_specs:
            if fname in result and result[fname] is not None:
                filled.append(fname)
                continue
            fn = semantic_map.get(fname)
            val = fn() if fn else None
            if val is not None:
                result[fname] = val
                filled.append(fname)
            else:
                missing.append(fname)

        art_errors: List[str] = []
        out_root = out_dir.resolve()
        for rel in req_artifacts:
            norm_rel = _normalize_contract_artifact_rel(rel)
            # result.json is written immediately after build_result_json returns
            if norm_rel == "result.json":
                continue
            p = (out_root / norm_rel).resolve()
            try:
                if os.path.commonpath([str(out_root), str(p)]) != str(out_root) or not p.is_file():
                    art_errors.append(rel)
            except Exception:
                art_errors.append(rel)

        # Link contract gaps / missing artifacts directly to result status
        if missing or art_errors:
            gap_parts: List[str] = []
            if missing:
                gap_parts.append(f"missing contract field(s): {', '.join(sorted(missing))}")
            if art_errors:
                gap_parts.append(f"missing required artifact(s): {', '.join(art_errors)}")
            gap_msg = "; ".join(gap_parts)
            if base_status == "success":
                result["status"] = _select_schema_status("partial", status_schema)
                result["status_reason"] = f"Artwork exported and preflight passed, but output_contract is incomplete ({gap_msg})."
            else:
                result["status_reason"] = f"{result['status_reason']} Also output_contract incomplete ({gap_msg})."

        result["output_contract_check"] = {
            "declared": sorted(field_specs.keys()),
            "filled": sorted(filled),
            "missing": sorted(missing),
            "required_artifacts": req_artifacts,
            "artifact_errors": art_errors,
            "contract_satisfied": (len(missing) == 0 and len(art_errors) == 0),
        }

    return result
