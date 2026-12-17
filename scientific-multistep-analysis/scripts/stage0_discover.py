#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stage0_discover.py — Stage 0: Lock Harbor input contract, inventory all input
data assets (CSV/TSV/JSON/SQLite/data dictionaries/task docs), inspect runtime
environment capabilities, and initialize an honest early-draft result.json.

Python 3.9+ stdlib only. No network calls. Never prints or writes credentials.
"""
from __future__ import annotations

import argparse
import os
import platform
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    default_value_for_spec,
    detect_python_capabilities,
    list_sqlite_objects,
    list_xlsx_sheets,
    parse_output_contract,
    read_json,
    read_text_with_fallback,
    sha256_file,
    utc_now_iso,
    write_json,
)

DATA_EXTENSIONS = {
    ".csv", ".tsv", ".tab", ".json", ".jsonl", ".ndjson",
    ".db", ".sqlite", ".sqlite3", ".xlsx", ".xls", ".parquet",
}
DOC_EXTENSIONS = {".md", ".txt", ".rst", ".yaml", ".yml", ".sql"}


_WORKORDER_NAME_TOKENS = (
    "material", "workorder", "work_order", "work-order",
    "brief", "spec", "request", "prompt", "instruction", "contract",
)
_WORKORDER_JSON_KEYS = {
    "questions", "tasks", "requirements", "workorder", "constraints",
    "deliverables", "instructions", "formal_inputs", "objectives",
    "prompts", "output_contract", "analysis_spec", "analysis_tasks",
    "target_column", "group_column", "mode",
}


def _looks_like_workorder_json(p: Path) -> bool:
    try:
        obj = read_json(p)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    low_keys = {str(k).lower() for k in obj.keys()}
    return bool(low_keys & _WORKORDER_JSON_KEYS)


def classify_input_file(p: Path, rel_path: str = "") -> str:
    low_name = p.name.lower()
    low_rel = rel_path.lower().replace("\\", "/")
    ext = p.suffix.lower()
    if low_name == "case.json":
        return "case_contract"
    if low_name in ("task.md", "prompt.md", "instructions.md", "output-contract.md", "workorder.md"):
        return "task_spec"
    if ext == ".json" and (low_name == "material.json" or any(tok in low_name for tok in ("workorder", "work_order", "work-order"))):
        return "workorder_or_material"
    if any(tok in low_name for tok in ("dict", "schema", "meta", "readme", "attrib", "license", "provenance")):
        return "dictionary_or_metadata"
    if ext == ".json" and (low_rel.startswith("artifacts/") or any(tok in low_name for tok in _WORKORDER_NAME_TOKENS)) and _looks_like_workorder_json(p):
        return "workorder_or_material"
    if ext in (".db", ".sqlite", ".sqlite3"):
        return "sqlite_database"
    if ext in (".csv", ".tsv", ".tab", ".jsonl", ".ndjson"):
        return "tabular_data"
    if ext == ".json":
        return "json_data_or_config"
    if ext == ".sql":
        return "sql_script"
    if ext in (".xlsx", ".xls", ".parquet"):
        return "binary_tabular_data"
    if ext in DOC_EXTENSIONS:
        return "documentation"
    return "other_asset"


def discover_environment(
    case_path: Optional[Path],
    input_dir: Path,
    resources_yaml: Optional[Path],
) -> Dict[str, Any]:
    manifest: Dict[str, Any] = {
        "stage": "stage0_discover",
        "generated_at": utc_now_iso(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "capabilities": detect_python_capabilities(),
        "case_id": None,
        "case_path": str(case_path) if case_path and case_path.exists() else None,
        "input_dir": str(input_dir),
        "task_md_paths": [],
        "workorder_files": [],
        "workorder_summary": [],
        "resources_yaml_path": None,
        "resources_summary": [],
        "output_contract": {
            "required_fields": {},
            "required_artifacts": [],
            "additional_properties_allowed": True,
        },
        "input_inventory": [],
        "sqlite_databases": {},
        "warnings": [],
        "exceptions": [],
    }

    # 1. Load case.json if present
    case_data: Dict[str, Any] = {}
    if case_path and case_path.exists():
        try:
            loaded = read_json(case_path)
            if isinstance(loaded, dict):
                case_data = loaded
            else:
                manifest["warnings"].append({
                    "code": "CASE_JSON_NOT_OBJECT",
                    "file": str(case_path),
                    "message": "case.json top-level is not a JSON object.",
                })
        except Exception as exc:
            manifest["exceptions"].append({
                "code": "CASE_JSON_READ_ERROR",
                "file": str(case_path),
                "message": str(exc),
            })
    else:
        manifest["warnings"].append({
            "code": "CASE_JSON_MISSING",
            "message": f"case.json not found at {case_path}; proceeding in standalone mode.",
        })

    case_id = (
        case_data.get("case_id")
        or case_data.get("id")
        or (case_path.parent.name if case_path else input_dir.name)
    )
    manifest["case_id"] = str(case_id)
    if isinstance(case_data.get("title"), str):
        manifest["case_title"] = case_data["title"]
    if isinstance(case_data.get("description"), str):
        manifest["case_description_preview"] = case_data["description"][:400]

    req_fields, req_artifacts, add_allowed = parse_output_contract(case_data)
    oc_raw = case_data.get("output_contract")
    status_enum = (
        list(oc_raw["status_enum"])
        if isinstance(oc_raw, dict) and isinstance(oc_raw.get("status_enum"), list)
        else None
    )
    manifest["output_contract"] = {
        "required_fields": req_fields,
        "required_artifacts": req_artifacts,
        "additional_properties_allowed": add_allowed,
        **({"status_enum": status_enum} if status_enum else {}),
    }

    # 2. Locate task.md candidates
    task_candidates = [
        input_dir / "task.md",
        Path("/input/task.md"),
        Path("task.md"),
    ]
    seen_paths = set()
    for tc in task_candidates:
        try:
            if tc.exists() and tc.is_file():
                rp = str(tc.resolve())
                if rp not in seen_paths:
                    seen_paths.add(rp)
                    manifest["task_md_paths"].append(str(tc))
        except OSError:
            continue

    # 3. Inspect environment/resources.yaml (metadata only; never dump secrets)
    res_candidates = []
    if resources_yaml:
        res_candidates.append(resources_yaml)
    res_candidates.extend([
        Path("/environment/resources.yaml"),
        Path("environment/resources.yaml"),
        input_dir / "resources.yaml",
    ])
    for rc in res_candidates:
        try:
            if rc.exists() and rc.is_file():
                manifest["resources_yaml_path"] = str(rc)
                text, _, warns = read_text_with_fallback(rc)
                manifest["warnings"].extend(warns)
                # Extract non-secret structural summary lines
                summary_lines = []
                for ln in text.splitlines():
                    low = ln.lower()
                    if any(k in low for k in ("key", "token", "secret", "password", "bearer")):
                        summary_lines.append("[REDACTED_CREDENTIAL_REFERENCE_LINE]")
                    elif ln.strip() and not ln.strip().startswith("#"):
                        summary_lines.append(ln[:160])
                manifest["resources_summary"] = summary_lines[:60]
                break
        except OSError:
            continue

    # 4. Inventory all files inside input_dir
    if not input_dir.exists():
        manifest["exceptions"].append({
            "code": "INPUT_DIR_NOT_FOUND",
            "path": str(input_dir),
            "message": f"Input directory does not exist: {input_dir}",
        })
        return manifest

    for root, dirs, files in os.walk(input_dir):
        dirs.sort()
        files.sort()
        for fname in files:
            fp = Path(root) / fname
            rel = str(fp.relative_to(input_dir)).replace("\\", "/")
            role = classify_input_file(fp, rel)
            entry: Dict[str, Any] = {
                "relative_path": rel,
                "path": str(fp),
                "size_bytes": None,
                "sha256": None,
                "role": role,
                "extension": fp.suffix.lower(),
            }
            try:
                entry["size_bytes"] = fp.stat().st_size
                entry["sha256"] = sha256_file(fp)
            except OSError as exc:
                entry["error"] = str(exc)
                manifest["exceptions"].append({
                    "code": "INPUT_FILE_READ_ERROR",
                    "file": str(fp),
                    "message": str(exc),
                })

            # Register nested task specs (e.g., artifacts/output-contract.md, instructions.md)
            if role == "task_spec":
                try:
                    rp = str(fp.resolve())
                    if rp not in seen_paths:
                        seen_paths.add(rp)
                        manifest["task_md_paths"].append(str(fp))
                except OSError:
                    pass
            elif role == "workorder_or_material":
                manifest["workorder_files"].append(str(fp))
                try:
                    wobj = read_json(fp)
                    if isinstance(wobj, dict):
                        safe_keys = [
                            str(k) for k in wobj.keys()
                            if not any(s in str(k).lower() for s in ("secret", "token", "password", "api_key"))
                        ]
                        manifest["workorder_summary"].append({
                            "relative_path": rel,
                            "path": str(fp),
                            "keys": safe_keys[:40],
                            "mode": wobj.get("mode"),
                            "question_count": len(wobj.get("questions", [])) if isinstance(wobj.get("questions"), list) else None,
                        })
                        # If case.json lacked an output_contract, inherit one declared in a workorder
                        if not manifest["output_contract"]["required_fields"] and wobj.get("output_contract"):
                            w_req, w_arts, w_add = parse_output_contract(wobj)
                            manifest["output_contract"]["required_fields"] = w_req
                            if w_arts:
                                manifest["output_contract"]["required_artifacts"] = w_arts
                            manifest["output_contract"]["additional_properties_allowed"] = w_add
                except Exception as exc:
                    manifest["warnings"].append({
                        "code": "WORKORDER_JSON_PARSE_WARNING",
                        "file": str(fp),
                        "message": str(exc),
                    })

            # Detect SQLite by magic bytes even if extension is non-standard
            if role != "sqlite_database":
                try:
                    with open(fp, "rb") as f:
                        if f.read(16) == b"SQLite format 3\x00":
                            entry["role"] = "sqlite_database"
                            role = "sqlite_database"
                except OSError:
                    pass

            if role == "sqlite_database":
                db_info = list_sqlite_objects(fp)
                manifest["sqlite_databases"][rel] = db_info
                entry["sqlite_tables"] = list(db_info.get("tables", {}).keys())
                entry["sqlite_views"] = list(db_info.get("views", {}).keys())
                if db_info.get("exceptions"):
                    manifest["exceptions"].extend(db_info["exceptions"])
            elif fp.suffix.lower() == ".xlsx":
                x_info = list_xlsx_sheets(fp)
                entry["xlsx_sheets"] = x_info.get("sheets", [])
                if x_info.get("exceptions"):
                    manifest["exceptions"].extend(x_info["exceptions"])

            manifest["input_inventory"].append(entry)

    return manifest


def build_initial_result_draft(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Create an honest early draft of /app/output/result.json respecting output_contract."""
    oc = manifest.get("output_contract", {})
    req_fields: Dict[str, Dict[str, Any]] = oc.get("required_fields", {})
    add_allowed: bool = bool(oc.get("additional_properties_allowed", True))

    result: Dict[str, Any] = {}
    for fname, fspec in req_fields.items():
        result[fname] = default_value_for_spec(fspec)

    # Always bind case_id
    if "case_id" in result or add_allowed:
        result["case_id"] = manifest.get("case_id")

    # Standard provenance & honest partial status fields
    standard_defaults = {
        "status": "partial",
        "summary": "Stage 0 discovery completed; analysis stages 1-5 pending execution.",
        "sources": [
            {
                "path": item["relative_path"],
                "role": item["role"],
                "sha256": item["sha256"],
                "size_bytes": item["size_bytes"],
            }
            for item in manifest.get("input_inventory", [])
            if item.get("role") not in ("case_contract",)
        ],
        "uncertainty": [
            "Initial draft emitted at Stage 0 before data profiling, cleaning, and statistical verification."
        ],
        "change_records": [
            {
                "stage": "stage0_discover",
                "timestamp": manifest.get("generated_at"),
                "action": "initialized_manifest_and_result_draft",
                "details": f"Inventoried {len(manifest.get('input_inventory', []))} input file(s).",
            }
        ],
        "exceptions": manifest.get("exceptions", []),
        "warnings": manifest.get("warnings", []),
    }
    for k, v in standard_defaults.items():
        if k in result or add_allowed:
            result[k] = v

    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 0: Discover Harbor case contract, data sources, SQLite schemas, and runtime environment."
    )
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--input-dir", default=None, help="Input directory (defaults to case.json parent)")
    parser.add_argument("--resources-yaml", default=None, help="Optional path to environment/resources.yaml")
    parser.add_argument("--out-manifest", required=True, help="Output path for stage0_manifest.json")
    parser.add_argument("--init-result", default=None, help="Optional path to write early honest result.json draft")
    args = parser.parse_args(argv)

    case_path = Path(args.case) if args.case else None
    if args.input_dir:
        input_dir = Path(args.input_dir)
    elif case_path and case_path.parent.exists():
        input_dir = case_path.parent
    else:
        input_dir = Path("/input")

    res_yaml = Path(args.resources_yaml) if args.resources_yaml else None
    manifest = discover_environment(case_path, input_dir, res_yaml)
    write_json(args.out_manifest, manifest)

    if args.init_result:
        draft = build_initial_result_draft(manifest)
        write_json(args.init_result, draft)

    print(
        f"[stage0_discover] case_id={manifest['case_id']} "
        f"inputs={len(manifest['input_inventory'])} "
        f"sqlite_dbs={len(manifest['sqlite_databases'])} "
        f"contract_fields={len(manifest['output_contract']['required_fields'])} "
        f"contract_artifacts={len(manifest['output_contract']['required_artifacts'])} "
        f"warnings={len(manifest['warnings'])} "
        f"exceptions={len(manifest['exceptions'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
