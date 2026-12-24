#!/usr/bin/env python3
"""Step 1: Inspect actual input directory (/input), data files, SQLite schemas, output_contract, and runtime environment.

Never assumes file contents from labels. Reads actual files, computes SHA-256 checksums,
profiles every tabular file and SQLite table, detects units/missingness/duplicates/outliers,
and reports installed scientific-python packages and available CJK/Latin fonts.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from data_io import (  # noqa: E402
    detect_encoding,
    dumps_strict_json,
    inspect_sqlite_schema,
    inspect_xlsx_sheets,
    load_tabular,
    profile_table,
    sha256_file,
)


def _ensure_writable_mplconfigdir() -> None:
    cur = os.environ.get("MPLCONFIGDIR")
    if cur:
        try:
            Path(cur).mkdir(parents=True, exist_ok=True)
            probe = Path(cur) / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return
        except OSError:
            pass
    candidates = [Path.home() / ".matplotlib"]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "matplotlib")
    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError:
            fallback = Path(tempfile.gettempdir()) / "sci_data_viz_mplconfig"
            fallback.mkdir(parents=True, exist_ok=True)
            os.environ["MPLCONFIGDIR"] = str(fallback)
            os.environ["XDG_CACHE_HOME"] = str(fallback)
            return

DATA_EXTENSIONS = {".csv", ".tsv", ".json", ".jsonl", ".db", ".sqlite", ".sqlite3", ".xlsx", ".xls"}
CJK_FONT_CANDIDATES = (
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Hiragino Sans GB",
    "Droid Sans Fallback",
    "AR PL UMing CN",
)


def probe_environment() -> Dict[str, Any]:
    _ensure_writable_mplconfigdir()
    pkgs: Dict[str, Optional[str]] = {}
    for mod in ("numpy", "pandas", "scipy", "matplotlib", "seaborn", "PIL", "openpyxl", "sqlite3"):
        spec = importlib.util.find_spec(mod)
        if spec is None:
            pkgs[mod] = None
        else:
            try:
                m = __import__(mod)
                pkgs[mod] = getattr(m, "__version__", getattr(m, "sqlite_version", "installed"))
            except Exception as exc:
                pkgs[mod] = f"import_error: {exc}"

    cjk_fonts: List[str] = []
    latin_fonts: List[str] = []
    if pkgs.get("matplotlib"):
        try:
            from matplotlib import font_manager  # type: ignore

            available = {f.name for f in font_manager.fontManager.ttflist}
            cjk_fonts = [name for name in CJK_FONT_CANDIDATES if name in available]
            if not cjk_fonts:
                # Fallback substring search for CJK-like names
                cjk_fonts = sorted(
                    n for n in available if any(tok in n.lower() for tok in ("cjk", "han", "hei", "song", "yahei", "wqy", "noto sans sc"))
                )[:10]
            for name in ("Arial", "Helvetica", "Liberation Sans", "DejaVu Sans", "Calibri"):
                if name in available:
                    latin_fonts.append(name)
        except Exception:
            pass

    return {
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "packages": pkgs,
        "available_cjk_fonts": cjk_fonts,
        "available_latin_fonts": latin_fonts,
        "has_full_scientific_stack": bool(pkgs.get("numpy") and pkgs.get("matplotlib")),
    }


def extract_output_contract(case_obj: Dict[str, Any]) -> Dict[str, Any]:
    """Extract normalized output_contract metadata from arbitrary case.json structure."""
    raw = case_obj.get("output_contract")
    required_fields: List[str] = []
    allowed_fields: List[str] = []
    expected_files: List[str] = []
    additional_properties: bool = True

    if isinstance(raw, dict):
        if raw.get("additionalProperties") is False or raw.get("additional_properties") is False or raw.get("strict") is True:
            additional_properties = False
        for key in ("required_fields", "required_keys", "required", "fields", "json_fields"):
            val = raw.get(key)
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, str):
                        required_fields.append(item)
                    elif isinstance(item, dict) and "name" in item:
                        required_fields.append(str(item["name"]))
            elif isinstance(val, dict):
                required_fields.extend(str(k) for k in val.keys())
        # JSON Schema style properties/required
        if isinstance(raw.get("properties"), dict):
            for k in raw["properties"].keys():
                ks = str(k)
                if ks not in allowed_fields:
                    allowed_fields.append(ks)
                if not required_fields and ks not in required_fields:
                    pass
            if not required_fields:
                for k in raw["properties"].keys():
                    required_fields.append(str(k))
        for key in ("expected_files", "files", "artifacts", "deliverables"):
            val = raw.get(key)
            if isinstance(val, list):
                for item in val:
                    expected_files.append(item if isinstance(item, str) else json.dumps(item, ensure_ascii=False))
        # If raw itself maps field names directly to descriptions/types
        meta_keys = {
            "required_fields",
            "required_keys",
            "required",
            "fields",
            "json_fields",
            "properties",
            "schema",
            "additionalProperties",
            "additional_properties",
            "strict",
            "status_enum",
            "expected_files",
            "files",
            "artifacts",
            "deliverables",
            "type",
            "title",
            "description",
        }
        if not required_fields and not any(k in raw for k in ("required_fields", "required_keys", "fields", "properties", "schema")):
            required_fields = [str(k) for k in raw.keys() if k not in meta_keys]
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                required_fields.append(item)
            elif isinstance(item, dict) and "name" in item:
                required_fields.append(str(item["name"]))

    # Always preserve case_id
    if "case_id" not in required_fields:
        required_fields.insert(0, "case_id")

    req_dedup = list(dict.fromkeys(required_fields))
    for k in req_dedup:
        if k not in allowed_fields:
            allowed_fields.append(k)

    return {
        "raw_contract": raw,
        "required_result_json_fields": req_dedup,
        "allowed_result_json_fields": allowed_fields,
        "additional_properties": additional_properties,
        "expected_files": expected_files,
    }


def detect_language(text: str) -> str:
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return "zh" if cjk_count >= 12 else "en"


def _is_metadata_context_json(fpath: Path, input_dir: Path) -> bool:
    """Identify case/material/workorder/contract JSON metadata files so they are captured as context, not data rows."""
    name_low = fpath.name.lower()
    rel_parts = [p.lower() for p in fpath.relative_to(input_dir).parts] if str(fpath).startswith(str(input_dir)) else [name_low]
    if name_low in ("case.json", "material.json", "metadata.json", "contract.json", "output_contract.json", "output-contract.json"):
        return True
    if any(tok in name_low for tok in ("workorder", "work_order", "work-order", "contract", "manifest", "schema", "dictionary", "data_dict", "rules")):
        return True
    if "artifacts" in rel_parts and fpath.suffix.lower() == ".json":
        return True
    return False


def inspect_directory(input_dir: Path, extra_paths: Optional[List[Path]] = None) -> Dict[str, Any]:
    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")

    case_json_path = input_dir / "case.json"
    task_md_path = input_dir / "task.md"
    material_json_path = input_dir / "material.json"

    case_obj: Dict[str, Any] = {}
    if case_json_path.exists():
        enc = detect_encoding(case_json_path)
        case_obj = json.loads(case_json_path.read_text(encoding=enc))

    task_text = ""
    if task_md_path.exists():
        enc = detect_encoding(task_md_path)
        task_text = task_md_path.read_text(encoding=enc)

    material_obj: Optional[Dict[str, Any]] = None
    if material_json_path.exists():
        try:
            enc = detect_encoding(material_json_path)
            parsed_mat = json.loads(material_json_path.read_text(encoding=enc))
            if isinstance(parsed_mat, dict):
                material_obj = parsed_mat
        except Exception:
            material_obj = None

    # Check environment/resources.yaml if present
    resources_yaml_text: Optional[str] = None
    for cand in (input_dir / "environment" / "resources.yaml", Path("/environment/resources.yaml"), input_dir.parent / "environment" / "resources.yaml"):
        if cand.exists():
            resources_yaml_text = cand.read_text(encoding="utf-8", errors="replace")[:4000]
            break

    # Discover all files recursively under input_dir (including /input/material.json and /input/artifacts/*)
    all_files: List[Path] = sorted(p for p in input_dir.rglob("*") if p.is_file())
    if extra_paths:
        for ep in extra_paths:
            if ep.is_file() and ep not in all_files:
                all_files.append(ep)

    file_inventory: List[Dict[str, Any]] = []
    tabular_profiles: List[Dict[str, Any]] = []
    sqlite_databases: List[Dict[str, Any]] = []
    excel_workbooks: List[Dict[str, Any]] = []
    workorder_artifacts: List[Dict[str, Any]] = []
    inspection_warnings: List[str] = []

    for fpath in all_files:
        rel = str(fpath.relative_to(input_dir)) if str(fpath).startswith(str(input_dir)) else str(fpath)
        info = {
            "path": str(fpath),
            "relative_path": rel,
            "size_bytes": fpath.stat().st_size,
            "sha256": sha256_file(fpath),
            "suffix": fpath.suffix.lower(),
        }
        file_inventory.append(info)

        # Skip case.json itself from tabular data profiling
        if fpath.resolve() == case_json_path.resolve():
            continue

        ext = fpath.suffix.lower()
        # Capture material.json and recursive artifacts/* or *workorder*/*contract* JSON & Markdown metadata
        if ext == ".json" and _is_metadata_context_json(fpath, input_dir):
            try:
                enc = detect_encoding(fpath)
                parsed_meta = json.loads(fpath.read_text(encoding=enc))
                # If a JSON file inside artifacts/ is actually a tabular array of >=2 row dicts (and not a workorder/contract), fall through to tabular profiling!
                is_explicit_meta_name = any(
                    tok in fpath.name.lower()
                    for tok in ("case.json", "material.json", "workorder", "work_order", "work-order", "contract", "manifest", "schema", "dictionary", "data_dict", "rules", "metadata")
                )
                if isinstance(parsed_meta, list) and len(parsed_meta) >= 2 and isinstance(parsed_meta[0], dict) and not is_explicit_meta_name:
                    pass  # fall through to tabular profiling below
                else:
                    if fpath.name.lower() == "material.json" and isinstance(parsed_meta, dict) and material_obj is None:
                        material_obj = parsed_meta
                    workorder_artifacts.append(
                        {
                            "relative_path": rel,
                            "path": str(fpath),
                            "kind": "material_json" if fpath.name.lower() == "material.json" else "json_artifact",
                            "content": parsed_meta,
                        }
                    )
                    continue
            except Exception as exc:
                inspection_warnings.append(f"Failed to parse metadata JSON {rel}: {exc}")
                continue
        if ext in (".md", ".txt") and fpath.resolve() != task_md_path.resolve():
            rel_low = rel.lower()
            if "artifacts" in rel_low or any(tok in fpath.name.lower() for tok in ("contract", "workorder", "readme", "dict", "spec", "note", "task")):
                try:
                    enc = detect_encoding(fpath)
                    workorder_artifacts.append(
                        {
                            "relative_path": rel,
                            "path": str(fpath),
                            "kind": "markdown_artifact",
                            "excerpt": fpath.read_text(encoding=enc)[:4000],
                        }
                    )
                except Exception:
                    pass
            continue

        if ext in (".db", ".sqlite", ".sqlite3"):
            try:
                schema = inspect_sqlite_schema(fpath)
                table_profiles = []
                all_typeof_anoms = []
                for tbl in schema["tables"]:
                    loaded = load_tabular(fpath, fmt="sqlite", table=tbl["name"])
                    prof = profile_table(loaded["columns"], loaded["rows"])
                    t_anoms = tbl.get("typeof_anomalies") or []
                    all_typeof_anoms.extend(t_anoms)
                    for ta in t_anoms:
                        prof["anomalies"].append({"type": "sqlite_typeof_text_in_numeric", "severity": "warn", **ta})
                    table_profiles.append(
                        {
                            "table": tbl["name"],
                            "row_count": tbl["row_count"],
                            "declared_columns": tbl["columns"],
                            "foreign_keys": tbl["foreign_keys"],
                            "typeof_anomalies": t_anoms,
                            "profile": prof,
                        }
                    )
                broken_views = schema.get("broken_views") or []
                for bv in broken_views:
                    inspection_warnings.append(bv["detail"])
                for ta in all_typeof_anoms:
                    inspection_warnings.append(ta["detail"])
                sqlite_databases.append(
                    {
                        "path": str(fpath),
                        "relative_path": rel,
                        "sha256": schema["sha256"],
                        "tables": table_profiles,
                        "broken_views": broken_views,
                        "typeof_anomalies": all_typeof_anoms,
                    }
                )
            except Exception as exc:
                inspection_warnings.append(f"Failed to inspect SQLite database {fpath}: {exc}")
        elif ext in (".xlsx", ".xls"):
            try:
                wb_info = inspect_xlsx_sheets(fpath)
                sheet_profiles = []
                for sh in wb_info["sheets"]:
                    sname = sh["sheet"]
                    loaded = load_tabular(fpath, fmt=ext.lstrip("."), table=sname)
                    prof = profile_table(loaded["columns"], loaded["rows"])
                    sheet_profiles.append(
                        {
                            "sheet": sname,
                            "row_count": loaded["n_rows"],
                            "columns": loaded["columns"],
                            "warnings": loaded["warnings"],
                            "sample_rows": loaded["rows"][:3],
                            "profile": prof,
                        }
                    )
                    tabular_profiles.append(
                        {
                            "path": str(fpath),
                            "relative_path": f"{rel}::{sname}",
                            "sha256": loaded["sha256"],
                            "format": loaded["format"],
                            "encoding": loaded["encoding"],
                            "delimiter": None,
                            "table": sname,
                            "warnings": loaded["warnings"],
                            "sample_rows": loaded["rows"][:3],
                            "profile": prof,
                        }
                    )
                excel_workbooks.append(
                    {
                        "path": str(fpath),
                        "relative_path": rel,
                        "sha256": wb_info["sha256"],
                        "backend": wb_info["backend"],
                        "sheet_names": wb_info["sheet_names"],
                        "sheets": sheet_profiles,
                    }
                )
            except Exception as exc:
                inspection_warnings.append(f"Failed to inspect Excel workbook {fpath}: {exc}")
        elif ext in DATA_EXTENSIONS:
            try:
                loaded = load_tabular(fpath)
                # Guard against config/metadata JSON dicts accidentally profiled as 1-row data tables
                if ext == ".json" and loaded["n_rows"] <= 1:
                    try:
                        raw_j = json.loads(fpath.read_text(encoding=loaded["encoding"] or "utf-8"))
                        if isinstance(raw_j, dict):
                            workorder_artifacts.append(
                                {
                                    "relative_path": rel,
                                    "path": str(fpath),
                                    "kind": "json_metadata",
                                    "content": raw_j,
                                }
                            )
                            continue
                    except Exception:
                        pass
                prof = profile_table(loaded["columns"], loaded["rows"])
                tabular_profiles.append(
                    {
                        "path": str(fpath),
                        "relative_path": rel,
                        "sha256": loaded["sha256"],
                        "format": loaded["format"],
                        "encoding": loaded["encoding"],
                        "delimiter": loaded["delimiter"],
                        "warnings": loaded["warnings"],
                        "sample_rows": loaded["rows"][:3],
                        "profile": prof,
                    }
                )
            except Exception as exc:
                inspection_warnings.append(f"Failed to profile data file {fpath}: {exc}")

    # Merge fallback case_id / output_contract from material.json or workorder artifacts if absent from case.json
    merged_case = dict(case_obj)
    if not merged_case.get("output_contract"):
        if isinstance(material_obj, dict) and material_obj.get("output_contract"):
            merged_case["output_contract"] = material_obj["output_contract"]
        else:
            for art in workorder_artifacts:
                c = art.get("content")
                if isinstance(c, dict) and c.get("output_contract"):
                    merged_case["output_contract"] = c["output_contract"]
                    break

    case_id = str(
        merged_case.get("case_id")
        or merged_case.get("id")
        or (material_obj.get("case_id") if isinstance(material_obj, dict) else None)
        or input_dir.name
    )
    contract_info = extract_output_contract(merged_case)
    context_blob = (
        task_text
        + "\n"
        + json.dumps(case_obj, ensure_ascii=False)
        + "\n"
        + json.dumps(material_obj or {}, ensure_ascii=False)
        + "\n"
        + json.dumps(workorder_artifacts, ensure_ascii=False)[:4000]
    )
    lang = detect_language(context_blob)

    env_info = probe_environment()
    if lang == "zh" and not env_info["available_cjk_fonts"]:
        inspection_warnings.append(
            "Case text contains Chinese, but no CJK font was detected in Matplotlib fontManager. "
            "Check font installation or use ASCII/English axis labels with Chinese caption/notes to prevent tofu boxes."
        )

    return {
        "schema_version": "1.1.0",
        "case_id": case_id,
        "detected_language": lang,
        "input_dir": str(input_dir),
        "case_json": case_obj,
        "material_json": material_obj,
        "workorder_artifacts": workorder_artifacts,
        "task_md_excerpt": task_text[:6000],
        "output_contract": contract_info,
        "resources_yaml_excerpt": resources_yaml_text,
        "file_inventory": file_inventory,
        "tabular_datasets": tabular_profiles,
        "sqlite_databases": sqlite_databases,
        "excel_workbooks": excel_workbooks,
        "environment": env_info,
        "inspection_warnings": inspection_warnings,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect case directory, data files, SQLite schemas, and environment.")
    parser.add_argument("--input-dir", default="/input", help="Path to case input directory (default: /input)")
    parser.add_argument("--out", default="/app/work/case_profile.json", help="Output JSON profile path")
    parser.add_argument("--extra-file", action="append", default=[], help="Optional extra data file path(s)")
    args = parser.parse_args()

    profile = inspect_directory(Path(args.input_dir), [Path(p) for p in args.extra_file])
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(dumps_strict_json(profile), encoding="utf-8")

    # Compact console summary for fast Agent orientation
    summary = {
        "case_id": profile["case_id"],
        "language": profile["detected_language"],
        "output_contract_fields": profile["output_contract"]["required_result_json_fields"],
        "additional_properties": profile["output_contract"].get("additional_properties", True),
        "material_json_found": profile.get("material_json") is not None,
        "workorder_artifacts": [a["relative_path"] for a in profile.get("workorder_artifacts", [])],
        "n_tabular_files": len(profile["tabular_datasets"]),
        "n_sqlite_dbs": len(profile["sqlite_databases"]),
        "n_excel_workbooks": len(profile.get("excel_workbooks", [])),
        "tabular_summary": [
            {
                "file": d["relative_path"],
                "table": d.get("table"),
                "rows": d["profile"]["n_rows"],
                "cols": d["profile"]["n_cols"],
                "numeric_cols": d["profile"]["numeric_columns"],
                "categorical_cols": d["profile"]["categorical_columns"],
                "datetime_cols": d["profile"]["datetime_columns"],
                "exact_duplicates": d["profile"]["exact_duplicate_rows"],
                "anomaly_count": len(d["profile"]["anomalies"]),
            }
            for d in profile["tabular_datasets"]
        ],
        "excel_summary": [
            {
                "file": wb["relative_path"],
                "backend": wb["backend"],
                "sheets": [
                    {
                        "sheet": s["sheet"],
                        "rows": s["row_count"],
                        "cols": len(s["columns"]),
                        "numeric_cols": s["profile"]["numeric_columns"],
                        "categorical_cols": s["profile"]["categorical_columns"],
                    }
                    for s in wb["sheets"]
                ],
            }
            for wb in profile.get("excel_workbooks", [])
        ],
        "sqlite_summary": [
            {
                "file": db["relative_path"],
                "tables": [
                    {
                        "name": t["table"],
                        "rows": t["row_count"],
                        "numeric_cols": t["profile"]["numeric_columns"],
                        "categorical_cols": t["profile"]["categorical_columns"],
                        "exact_duplicates": t["profile"]["exact_duplicate_rows"],
                        "anomaly_count": len(t["profile"]["anomalies"]),
                    }
                    for t in db["tables"]
                ],
            }
            for db in profile["sqlite_databases"]
        ],
        "cjk_fonts": profile["environment"]["available_cjk_fonts"][:4],
        "packages": profile["environment"]["packages"],
        "warnings": profile["inspection_warnings"],
        "saved_profile": str(out_path),
    }
    print(dumps_strict_json(summary))


if __name__ == "__main__":
    main()
