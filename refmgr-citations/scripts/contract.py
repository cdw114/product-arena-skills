#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
contract.py — Harbor case.json output_contract parser, mapper, and validator.

Supports list contracts (["status", "dedup", ...]), dict descriptors
({"field": "string" | {"type": ...}}), and JSON Schema contracts
({"properties": ..., "required": ..., "artifacts": [...]}).
"""
from __future__ import annotations

import json
import os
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


def parse_output_contract(case: dict) -> Tuple[Dict[str, dict], List[str]]:
    """Return (field_specs, required_artifact_paths) declared by case.json."""
    contract = case.get("output_contract") if isinstance(case, dict) else None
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


def _read_artifact_text(out_dir: str, rel_path: Optional[str]) -> Optional[str]:
    if not rel_path:
        return None
    p = os.path.join(out_dir, rel_path)
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8-sig", errors="replace") as f:
        return f.read()


def _read_artifact_json(out_dir: str, rel_path: Optional[str]):
    txt = _read_artifact_text(out_dir, rel_path)
    if txt is None:
        return None
    try:
        return json.loads(txt)
    except Exception:
        return None


def _artifact_exists(rel_path: str, out_dir: str) -> bool:
    try:
        root = Path(out_dir).resolve()
        target = (root / rel_path).resolve()
        return target != root and os.path.commonpath([str(root), str(target)]) == str(root) and target.is_file()
    except (OSError, ValueError, RuntimeError):
        return False


def resolve_contract_fields(
    case: dict,
    result: dict,
    out_dir: str,
    artifacts: Dict[str, str],
    plan_overrides: Optional[dict] = None,
) -> dict:
    """Populate declared output_contract fields on `result` without inventing missing facts."""
    specs, req_artifacts = parse_output_contract(case)
    overrides = {}
    if isinstance(plan_overrides, dict):
        overrides = plan_overrides.get("fields") if isinstance(plan_overrides.get("fields"), dict) else plan_overrides

    if not specs and not req_artifacts:
        return {"declared": [], "filled": [], "missing": [], "artifact_errors": []}

    man_rel = artifacts.get("manuscript_revised")
    ref_rel = artifacts.get("reference_list")
    lib_export_rel = artifacts.get("library_export")
    cmap_rel = artifacts.get("citation_map")
    canon_rel = artifacts.get("library_canonical")

    def _find_export_rel(fname: str) -> Optional[str]:
        for rel in artifacts.values():
            if isinstance(rel, str) and os.path.basename(rel).lower() == fname.lower():
                return rel
        return fname if _artifact_exists(fname, out_dir) else None

    def _export_value(key_name: str, fname: str):
        rel = _find_export_rel(fname)
        if not rel:
            return None
        return rel if _is_file_spec(specs.get(key_name, {})) else _read_artifact_text(out_dir, rel)

    semantic_map = {
        "case_id": lambda: result.get("case_id"),
        "status": lambda: result.get("status"),
        "status_reason": lambda: result.get("status_reason"),
        "generated_at": lambda: result.get("generated_at"),
        "actions": lambda: result.get("actions"),
        "revised_manuscript": lambda: man_rel if _is_file_spec(specs.get("revised_manuscript", {})) else _read_artifact_text(out_dir, man_rel),
        "manuscript_revised": lambda: man_rel if _is_file_spec(specs.get("manuscript_revised", {})) else _read_artifact_text(out_dir, man_rel),
        "revised_text": lambda: _read_artifact_text(out_dir, man_rel),
        "revised": lambda: _read_artifact_text(out_dir, man_rel),
        "reference_list": lambda: ref_rel if _is_file_spec(specs.get("reference_list", {})) else _read_artifact_text(out_dir, ref_rel),
        "bibliography": lambda: ref_rel if _is_file_spec(specs.get("bibliography", {})) else _read_artifact_text(out_dir, ref_rel),
        "formatted_references": lambda: _read_artifact_text(out_dir, ref_rel),
        "references": lambda: _read_artifact_text(out_dir, ref_rel),
        "references_gbt7714": lambda: _export_value("references_gbt7714", "references_gbt7714.txt"),
        "gbt7714_references": lambda: _export_value("gbt7714_references", "references_gbt7714.txt"),
        "gbt_references": lambda: _export_value("gbt_references", "references_gbt7714.txt"),
        "references_apa7": lambda: _export_value("references_apa7", "references_apa7.txt"),
        "references_apa": lambda: _export_value("references_apa", "references_apa7.txt"),
        "apa7_references": lambda: _export_value("apa7_references", "references_apa7.txt"),
        "apa_references": lambda: _export_value("apa_references", "references_apa7.txt"),
        "references_bibtex": lambda: _export_value("references_bibtex", "references_bibtex.bib"),
        "references_ris": lambda: _export_value("references_ris", "references_ris.ris"),
        "references_json": lambda: _export_value("references_json", "references_json.json"),
        "library_export": lambda: lib_export_rel if _is_file_spec(specs.get("library_export", {})) else _read_artifact_text(out_dir, lib_export_rel),
        "library_canonical": lambda: canon_rel if _is_file_spec(specs.get("library_canonical", {})) else _read_artifact_json(out_dir, canon_rel),
        "dedup": lambda: result.get("dedup"),
        "deduplication": lambda: result.get("dedup"),
        "dedup_report": lambda: result.get("dedup"),
        "renumber": lambda: result.get("renumber"),
        "numbering": lambda: result.get("renumber"),
        "conversion": lambda: result.get("conversion"),
        "conversions": lambda: result.get("conversions"),
        "verification": lambda: result.get("verification"),
        "verification_report": lambda: result.get("verification"),
        "verify_report": lambda: result.get("verification"),
        "metadata_report": lambda: result.get("verification"),
        "doi_report": lambda: result.get("verification"),
        "doi_verification": lambda: result.get("verification"),
        "metadata_verification": lambda: result.get("verification"),
        "claim_citation": lambda: result.get("claim_citation"),
        "claim_audit": lambda: result.get("claim_citation"),
        "citation_audit": lambda: result.get("claim_citation"),
        "claim_report": lambda: result.get("claim_citation"),
        "citation_map": lambda: cmap_rel if _is_file_spec(specs.get("citation_map", {})) else _read_artifact_json(out_dir, cmap_rel),
        "consistency": lambda: result.get("consistency"),
        "consistency_report": lambda: result.get("consistency"),
        "changes": lambda: result.get("change_log"),
        "change_log": lambda: result.get("change_log"),
        "uncertainty": lambda: result.get("human_review"),
        "uncertainties": lambda: result.get("human_review"),
        "human_review": lambda: result.get("human_review"),
        "open_questions": lambda: result.get("human_review"),
        "sources": lambda: result.get("sources") or result.get("inputs"),
        "inputs": lambda: result.get("inputs"),
        "artifacts": lambda: result.get("artifacts"),
        "outputs": lambda: result.get("artifacts"),
        "summary": lambda: {
            "status": result.get("status"),
            "status_reason": result.get("status_reason"),
            "actions": result.get("actions"),
            "stats": result.get("stats"),
        },
        "version_and_boundaries": lambda: {
            "actions": result.get("actions"),
            "status_reason": result.get("status_reason"),
            "uncertainties_count": len(result.get("human_review") or []),
            "environment": result.get("environment"),
        },
    }

    def _matches_type(val: Any, spec: dict) -> bool:
        expected = (spec.get("type") or "").lower().strip()
        if not expected or expected in _FILE_TYPES:
            return True
        if expected == "object":
            return isinstance(val, dict)
        if expected == "array":
            return isinstance(val, list)
        if expected == "string":
            return isinstance(val, str)
        if expected == "integer":
            return isinstance(val, int) and not isinstance(val, bool)
        if expected == "number":
            return isinstance(val, (int, float)) and not isinstance(val, bool)
        if expected == "boolean":
            return isinstance(val, bool)
        return True

    filled: List[str] = []
    missing: List[str] = []
    type_warnings: List[str] = []

    for key, spec in specs.items():
        val = None
        has_val = False
        if key in overrides:
            ov = overrides[key]
            if isinstance(ov, dict) and isinstance(ov.get("deliverable"), str) and ov["deliverable"] in artifacts:
                rel = artifacts[ov["deliverable"]]
                val = rel if _is_file_spec(spec) else _read_artifact_text(out_dir, rel)
            elif isinstance(ov, dict) and isinstance(ov.get("file") or ov.get("path"), str):
                rel = str(ov.get("file") or ov.get("path")).replace("\\", "/")
                if _artifact_exists(rel, out_dir):
                    artifacts.setdefault(key, rel)
                    val = rel if _is_file_spec(spec) else _read_artifact_text(out_dir, rel)
            elif isinstance(ov, dict) and "text" in ov:
                val = ov["text"]
            else:
                val = ov
            has_val = val is not None
        elif key in result and result[key] is not None:
            val = result[key]
            has_val = True
        elif key in semantic_map:
            val = semantic_map[key]()
            has_val = val is not None

        if has_val:
            result[key] = val
            filled.append(key)
            if not _matches_type(val, spec):
                type_warnings.append(f"{key}: expected {spec.get('type')}, got {type(val).__name__}")
        else:
            result[key] = None
            missing.append(key)

    artifact_errors = [p for p in req_artifacts if not _artifact_exists(p, out_dir)]
    out_check = {
        "declared": list(specs.keys()),
        "filled": filled,
        "missing": missing,
        "artifact_errors": artifact_errors,
    }
    if type_warnings:
        out_check["type_warnings"] = type_warnings
    return out_check
