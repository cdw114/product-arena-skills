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
    "required", "fields", "description", "title", "additionalProperties", "artifacts",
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
        req = contract.get("required")
        if isinstance(req, list):
            entries += [r for r in req if isinstance(r, str)]
        arts = contract.get("artifacts")
        if isinstance(arts, list):
            for item in arts:
                if isinstance(item, str):
                    req_artifacts.append(item)
                elif isinstance(item, dict) and item.get("required", True) and isinstance(item.get("path"), str):
                    req_artifacts.append(item["path"])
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


def discover_case_json(req_path: Path, explicit_case_path: Optional[Path] = None) -> Optional[dict]:
    candidates: List[Path] = []
    if explicit_case_path:
        candidates.append(explicit_case_path)
    # Check requirements JSON itself first (if it carries output_contract)
    try:
        raw = json.loads(req_path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict) and ("output_contract" in raw or "case_id" in raw):
            return raw
    except Exception:
        pass
    # Check sibling or parent case.json and /input/case.json
    candidates.extend([
        req_path.parent / "case.json",
        req_path.parent.parent / "case.json",
        Path("/input/case.json"),
    ])
    for cand in candidates:
        if cand and cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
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
) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    all_pass = bool(preflight.get("all_pass", False))
    artwork_exists = (out_dir / spec_file_name).is_file()
    failed_checks = preflight.get("summary", {}).get("failed_checks", [])

    if artwork_exists and all_pass:
        status = "success"
        status_reason = "Artwork exported and passed all real-file preflight checks."
    elif artwork_exists:
        status = "partial"
        status_reason = (
            "Artwork exported, but one or more real-file preflight checks failed: "
            + ", ".join(failed_checks)
        )
    else:
        status = "failed"
        status_reason = "Target artwork file was not produced."

    case_id = None
    if isinstance(case_data, dict):
        case_id = case_data.get("case_id") or case_data.get("id")
    if not case_id and req_path:
        case_id = req_path.stem
    if not case_id:
        case_id = Path(spec_file_name).stem

    checks = preflight.get("checks", {})
    phys_measured = checks.get("physical_size_mm", {}).get("measured") or {}
    dpi_measured = checks.get("resolution_dpi", {}).get("measured") or {}
    color_measured = checks.get("color_mode", {}).get("measured")
    comp_measured = checks.get("compression", {}).get("measured")
    size_measured = checks.get("file_size_bytes", {}).get("measured")

    artifacts = {
        "artwork": spec_file_name,
        "preflight": "preflight.json",
        "result": "result.json",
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
        "summary": preflight.get("summary", {}),
        "checks": checks,
        "warnings": preflight.get("warnings", []),
        "not_tested_externally": preflight.get("not_tested_externally", []),
        "inputs": {
            "requirements_file": str(req_path) if req_path else None,
            "plot_script": str(plot_script_path) if plot_script_path else None,
        },
        "measured_overview": {
            "format": checks.get("format", {}).get("measured"),
            "width_mm": phys_measured.get("width_mm") if isinstance(phys_measured, dict) else None,
            "height_mm": phys_measured.get("height_mm") if isinstance(phys_measured, dict) else None,
            "dpi": dpi_measured.get("x_dpi") if isinstance(dpi_measured, dict) else None,
            "color_mode": color_measured,
            "compression": comp_measured,
            "file_size_bytes": size_measured,
        },
    }

    # Resolve dynamic output_contract fields if declared by case.json
    field_specs, req_artifacts = parse_output_contract(case_data)
    if field_specs or req_artifacts:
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
            "figure_file": lambda: spec_file_name,
            "preflight_file": lambda: "preflight.json",
            "preflight_path": lambda: "preflight.json",
            "preflight_report": lambda: "preflight.json" if _is_file_spec(field_specs.get("preflight_report", {})) else preflight,
            "preflight": lambda: "preflight.json" if _is_file_spec(field_specs.get("preflight", {})) else preflight,
            "all_pass": lambda: all_pass,
            "passed": lambda: all_pass,
            "checks": lambda: checks,
            "format": lambda: checks.get("format", {}).get("measured") or spec_format,
            "width_mm": lambda: result["measured_overview"]["width_mm"],
            "height_mm": lambda: result["measured_overview"]["height_mm"],
            "dpi": lambda: result["measured_overview"]["dpi"],
            "color_mode": lambda: color_measured,
            "compression": lambda: comp_measured,
            "file_size_bytes": lambda: size_measured,
            "warnings": lambda: preflight.get("warnings", []),
            "artifacts": lambda: artifacts,
            "result": lambda: {
                "file_name": spec_file_name,
                "preflight_file": "preflight.json",
                "all_pass": all_pass,
                "measured_overview": result["measured_overview"],
                "summary": result["summary"],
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
        for rel in req_artifacts:
            p = (out_dir / rel).resolve()
            try:
                if os.path.commonpath([str(out_dir.resolve()), str(p)]) != str(out_dir.resolve()) or not p.is_file():
                    art_errors.append(rel)
            except Exception:
                art_errors.append(rel)

        result["output_contract_check"] = {
            "declared": sorted(field_specs.keys()),
            "filled": sorted(filled),
            "missing": sorted(missing),
            "required_artifacts": req_artifacts,
            "artifact_errors": art_errors,
        }

    return result
