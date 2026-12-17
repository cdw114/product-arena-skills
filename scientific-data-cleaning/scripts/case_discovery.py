"""Stage 0: Case discovery, non-destructive input profiling, and contract locking.

Dynamically inspects /input/case.json, task.md, environment/resources.yaml, and all files under /input/.
Never assumes any fixed runtime file such as quality-gold.md; reads actual files on disk.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from __init__ import SKILL_NAME, SKILL_VERSION
from encoding_io import list_sqlite_tables, list_xlsx_sheets, load_table, read_yaml_or_json, sha256_file, write_json_utf8

_SUSPECT_SENTINEL_RE = re.compile(
    r"^(?:-9999|-999|-99|99999|9999|-888|8888|n/?a|nan|null|none|nr|nd|n\.d\.|bdl|blq|<lod|<loq|#[a-z/!?]+|-|--|—|\?|未检出|未检测|缺失|未报告)$",
    re.IGNORECASE,
)
_CENSORED_RE = re.compile(r"^[<>≤≥]=?\s*\d+(?:\.\d+)?")
_COMPOSITE_PM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?\s*(?:±|\+/-)\s*\d+(?:\.\d+)?")
_FOOTNOTE_NUM_RE = re.compile(r"^[-+]?\d+(?:,\d{3})*(?:\.\d+)?[*†‡§#a-e]$")
_EMBEDDED_UNIT_RE = re.compile(
    r"^[-+]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][-+]?\d+)?\s*(?:%|‰|mg/L|μg/mL|ug/mL|μg/L|ug/L|ng/mL|pg/mL|mg/dL|g/dL|g/L|mmol/L|μmol/L|umol/L|mol/L|mM|μM|uM|nM|°C|℃|K|°F|kPa|MPa|Pa|mmHg|mg/kg|μg/kg|mg|g|kg|μg|ug|ng|mL|μL|uL|L|cm|mm|μm|um|nm|s|min|h|d)$",
    re.IGNORECASE,
)


_DOC_SHEET_NAME_RE = re.compile(
    r"(?:^|[_\-\s])(readme|notes?|info|information|metadata|meta|index|cover|overview|contents?|toc|legend|dictionary|glossary|instructions?|guide|changelog|about|summary_notes?|说明|备注|目录|索引|封面|简介|数据字典|填写说明)(?:$|[_\-\s\d])",
    re.IGNORECASE,
)


def classify_xlsx_sheet_role(
    sheet_name: str,
    headers: List[str],
    raw_data_row_count: int,
    empty_status: str,
    *,
    total_sheets: int,
    has_other_multi_col_data_sheet: bool,
    dict_alias_lower: Optional[set] = None,
    sample_avg_cell_len: float = 0.0,
) -> Tuple[str, Optional[str]]:
    """Classify an XLSX worksheet as data_sheet, documentation_sheet, or empty_sheet.

    Boundary protection:
    - Never marks a sheet non-data if the workbook has only 1 sheet or has no other multi-column data sheet.
    - Only skips a sheet as documentation_sheet when other multi-column data sheet(s) exist AND the sheet
      matches non-data documentation/index criteria (1-column prose, or doc/readme name with non-tabular /
      zero-dictionary-overlap structure).
    """
    if total_sheets <= 1 or not has_other_multi_col_data_sheet:
        return "data_sheet", None
    if empty_status != "non_empty":
        return "empty_sheet", f"Empty or header-only worksheet ({empty_status})."

    name_hit = _DOC_SHEET_NAME_RE.search(str(sheet_name or "")) is not None
    n_cols = len(headers)
    is_single_col = n_cols <= 1
    zero_dict_overlap = bool(dict_alias_lower) and not any(h.strip().lower() in dict_alias_lower for h in headers)
    long_header_or_prose = any(len(h.strip()) > 45 for h in headers) or (raw_data_row_count <= 40 and sample_avg_cell_len > 35.0)
    is_kv_or_prose = n_cols <= 2 and long_header_or_prose

    if name_hit and (is_single_col or zero_dict_overlap or is_kv_or_prose):
        reasons = ["sheet name matches documentation/index keyword"]
        if is_single_col:
            reasons.append("single-column layout")
        if zero_dict_overlap:
            reasons.append("no column overlap with data dictionary")
        if is_kv_or_prose:
            reasons.append("prose/key-value non-tabular content")
        return "documentation_sheet", "Non-data documentation/index sheet (" + "; ".join(reasons) + ")."

    if is_single_col and (zero_dict_overlap or long_header_or_prose):
        return (
            "documentation_sheet",
            "Single-column non-tabular sheet excluded while multi-column data sheets are present.",
        )

    return "data_sheet", None


_SQLITE_DICT_NAME_RE = re.compile(
    r"(?:^|[_\-\s])(dict(?:ionary)?|data_dict|field_dict|col(?:umn)?_dict|var_dict|schema|metadata|meta_fields|field_def|column_def|variables?)(?:$|[_\-\s\d])",
    re.IGNORECASE,
)
_SQLITE_QC_NAME_RE = re.compile(
    r"(?:^|[_\-\s])(qc_rules?|unit_rules?|metric_rules?|validation_rules?|bounds|qc_spec)(?:$|[_\-\s\d])",
    re.IGNORECASE,
)


def classify_sqlite_table_role(
    table_name: str,
    headers: List[str],
    raw_data_row_count: int,
    empty_status: str,
    *,
    total_tables: int,
    has_other_data_table: bool,
) -> Tuple[str, Optional[str]]:
    """Classify a SQLite table as data_table, dictionary_table, qc_rules_table, documentation_table, or empty_table."""
    hdrs_low = {h.strip().lower() for h in headers}
    has_col_key = bool(hdrs_low & {"column", "column_name", "canonical_name", "field", "field_name", "col_name", "variable"})
    has_dict_meta = bool(hdrs_low & {"dtype", "data_type", "type", "aliases", "synonyms", "is_pk", "primary_key", "role", "unit", "target_unit", "min_value", "max_value", "sentinels", "description"})
    has_metric_key = bool(hdrs_low & {"metric", "metric_name", "canonical_metric", "analyte", "parameter"})
    has_rule_meta = bool(hdrs_low & {"target_unit", "min_value", "max_value", "on_qc_fail", "molecular_weight_g_mol"})
    has_value_col = bool(hdrs_low & {"value", "reported_value", "raw_value"})

    if total_tables > 1 and has_other_data_table:
        if has_col_key and has_dict_meta and raw_data_row_count <= 500:
            return "dictionary_table", "SQLite metadata/dictionary table detected from schema."
        if _SQLITE_DICT_NAME_RE.search(table_name) and has_col_key and raw_data_row_count <= 500:
            return "dictionary_table", "SQLite dictionary table detected by name and column key."
        if (has_metric_key and has_rule_meta and not has_value_col) or (
            _SQLITE_QC_NAME_RE.search(table_name) and has_metric_key and not has_value_col
        ):
            return "qc_rules_table", "SQLite QC/unit rules metadata table detected."
        if empty_status != "non_empty":
            return "empty_table", f"Empty SQLite table ({empty_status})."
        if _DOC_SHEET_NAME_RE.search(table_name) and len(headers) <= 2:
            return "documentation_table", "SQLite non-data notes/readme table excluded while data tables are present."

    return "data_table", None


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_available_tools() -> Dict[str, Any]:
    py_mods = {}
    for mod in ("pandas", "numpy", "scipy", "openpyxl", "yaml", "pypdf", "pdfplumber", "matplotlib", "chardet"):
        py_mods[mod] = importlib.util.find_spec(mod) is not None
    cli_bins = {}
    for cmd in ("pdftotext", "pdftoppm", "sqlite3", "soffice", "tesseract"):
        cli_bins[cmd] = shutil.which(cmd) is not None
    return {
        "python_version": sys.version.split()[0],
        "python_packages": py_mods,
        "cli_tools": cli_bins,
    }


def _classify_file(rel_path: str, path: Path) -> str:
    name_low = path.name.lower()
    rel_low = rel_path.lower()
    suffix = path.suffix.lower()

    if name_low == "case.json":
        return "case_metadata"
    if name_low == "task.md":
        return "task_prompt"
    if suffix == ".pdf":
        return "pdf_source"
    if suffix in (".sqlite", ".sqlite3", ".db"):
        return "database"

    # Keyword-based role classification for rules/dictionary/workorder (including /input/artifacts/*).
    if any(
        k in rel_low
        for k in (
            "workorder",
            "work_order",
            "work-order",
            "cleaning_order",
            "cleaning-order",
            "cleaning_plan",
            "cleaning-plan",
            "cleaning_spec",
            "cleaning-spec",
            "instructions",
        )
    ):
        return "workorder"
    if (
        any(
            k in rel_low
            for k in (
                "dictionary",
                "data_dict",
                "field_dict",
                "col_dict",
                "column_dict",
                "var_dict",
                "schema",
                "glossary",
                "field_def",
                "column_def",
            )
        )
        or re.search(r"(?:^|[_\-/])dict(?:ionary)?(?:[_\-.]|$)", rel_low)
    ):
        return "dictionary"
    if any(k in rel_low for k in ("qc_rule", "unit_rule", "metric_rule", "rules", "validation_rule", "bounds", "qc_spec")):
        return "qc_rules"

    if suffix in (".csv", ".tsv"):
        # Inspect header row to distinguish CSV/TSV dictionary or QC-rule tables from data tables.
        try:
            tbl = load_table(path, detect_footers=False)
            hdrs = {h.strip().lower() for h in tbl.get("headers", [])}
            has_col_key = bool(hdrs & {"column", "column_name", "canonical_name", "field", "field_name", "col_name"})
            has_dict_meta = bool(hdrs & {"dtype", "data_type", "type", "aliases", "synonyms", "is_pk", "primary_key", "role"})
            if has_col_key and has_dict_meta and len(tbl.get("rows", [])) <= 500:
                return "dictionary"
            has_metric_key = bool(hdrs & {"metric", "metric_name", "canonical_metric", "analyte", "parameter"})
            has_rule_meta = bool(hdrs & {"target_unit", "min_value", "max_value", "on_qc_fail", "molecular_weight_g_mol"})
            if has_metric_key and has_rule_meta and not (hdrs & {"value", "reported_value", "raw_value"}):
                return "qc_rules"
        except Exception:
            pass
        return "data_table"

    if suffix in (".xlsx", ".xlsm", ".jsonl", ".ndjson"):
        return "data_table"

    if suffix in (".json", ".yaml", ".yml"):
        try:
            obj = read_yaml_or_json(path)
            if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                # Could be a dictionary table, rules table, or data table.
                keys = {str(k).lower() for k in obj[0].keys()}
                if {"column", "dtype"} <= keys or {"field", "type"} <= keys or {"canonical_name", "aliases"} <= keys:
                    return "dictionary"
                if {"metric", "target_unit"} <= keys or {"metric", "min_value"} <= keys:
                    return "qc_rules"
                return "data_table"
            if isinstance(obj, dict):
                keys = {str(k).lower() for k in obj.keys()}
                if name_low == "material.json":
                    if any(isinstance(obj.get(k), list) and obj[k] and isinstance(obj[k][0], dict) for k in ("rows", "data", "records")) and not (
                        keys & {"workorder", "work_order", "cleaning_workorder", "cleaning_rules", "dictionary", "qc_rules", "metrics", "columns", "primary_key", "target_units"}
                    ):
                        return "data_table"
                    return "material"
                if keys & {
                    "workorder",
                    "work_order",
                    "cleaning_workorder",
                    "cleaning_steps",
                    "cleaning_rules",
                    "required_actions",
                    "tasks",
                    "composite_splits",
                    "cross_checks",
                    "target_units",
                    "unique_pk_required",
                    "output_filename",
                    "deduplication",
                }:
                    return "workorder"
                if keys & {"metrics", "metric_rules", "qc_rules", "unit_rules", "per_metric_rules"}:
                    return "qc_rules"
                if keys & {"columns", "fields", "dictionary", "data_dictionary", "primary_key"}:
                    return "dictionary"
                if any(isinstance(obj.get(k), list) for k in ("rows", "data", "records")):
                    return "data_table"
        except Exception:
            pass
        return "structured_doc"

    if suffix == ".txt":
        # Peek to check if delimited data table or prose document.
        try:
            sample = path.read_bytes()[:4096].decode("utf-8", errors="replace")
            lines = [ln for ln in sample.splitlines() if ln.strip()][:10]
            if len(lines) >= 2:
                for d in ("\t", ",", ";", "|"):
                    counts = [ln.count(d) for ln in lines[:5]]
                    if min(counts) >= 2 and len(set(counts[:4])) <= 2:
                        return "data_table"
        except Exception:
            pass
        return "text_doc"

    if suffix in (".md", ".rst"):
        return "markdown_doc"

    return "other"


def _profile_loaded_table(tbl: Dict[str, Any]) -> Dict[str, Any]:
    headers = tbl["headers"]
    rows = tbl["rows"]
    col_profiles: List[Dict[str, Any]] = []

    for col in headers:
        vals = [r["cells"].get(col, "") for r in rows]
        non_empty = [v for v in vals if v.strip() != ""]
        sentinel_hits: Dict[str, int] = {}
        censored_count = 0
        composite_pm_count = 0
        footnote_count = 0
        embedded_unit_count = 0
        leading_zero_id_count = 0
        true_zero_count = 0

        for v in non_empty:
            vs = v.strip()
            if vs in ("0", "0.0", "0.00", "0.000"):
                true_zero_count += 1
            if _SUSPECT_SENTINEL_RE.match(vs):
                sentinel_hits[vs] = sentinel_hits.get(vs, 0) + 1
            if _CENSORED_RE.match(vs):
                censored_count += 1
            if _COMPOSITE_PM_RE.search(vs):
                composite_pm_count += 1
            if _FOOTNOTE_NUM_RE.match(vs):
                footnote_count += 1
            if _EMBEDDED_UNIT_RE.match(vs):
                embedded_unit_count += 1
            if re.match(r"^0\d{2,}$", vs):
                leading_zero_id_count += 1

        distinct_samples = []
        seen = set()
        for v in non_empty:
            if v not in seen:
                seen.add(v)
                distinct_samples.append(v)
            if len(distinct_samples) >= 8:
                break

        col_profiles.append(
            {
                "name": col,
                "non_empty_count": len(non_empty),
                "blank_count": len(vals) - len(non_empty),
                "all_null": len(non_empty) == 0,
                "true_zero_count": true_zero_count,
                "suspect_sentinel_tokens": sentinel_hits,
                "censored_count": censored_count,
                "composite_pm_count": composite_pm_count,
                "footnote_marker_count": footnote_count,
                "embedded_unit_count": embedded_unit_count,
                "leading_zero_id_count": leading_zero_id_count,
                "sample_values": distinct_samples,
            }
        )

    # Heuristic layout hint: long/metric-keyed vs wide.
    low_headers = {h.strip().lower() for h in headers}
    has_metric_col = bool(low_headers & {"metric", "metric_name", "analyte", "parameter", "variable", "indicator", "measure", "endpoint"})
    has_value_col = bool(low_headers & {"value", "val", "result", "reported_value", "raw_value", "estimate", "mean"})
    has_unit_col = bool(low_headers & {"unit", "units", "raw_unit", "reported_unit"})
    layout_hint = "long_per_metric" if (has_metric_col and has_value_col) else "wide"

    return {
        "source_path": tbl["source_path"],
        "file_sha256": tbl["file_sha256"],
        "file_size_bytes": tbl["file_size_bytes"],
        "format": tbl["format"],
        "empty_status": tbl["empty_status"],
        "encoding_info": tbl["encoding_info"],
        "delimiter_info": tbl["delimiter_info"],
        "line_endings": tbl["line_endings"],
        "raw_headers": tbl["raw_headers"],
        "headers": headers,
        "header_issues": tbl["header_issues"],
        "raw_data_row_count": tbl["raw_data_row_count"],
        "preamble_line_count": len(tbl["preamble_lines"]),
        "footer_line_count": len(tbl["footer_lines"]),
        "ragged_row_count": len(tbl["ragged_rows"]),
        "mojibake_repair_count": len(tbl["mojibake_repairs"]),
        "storage_faults": tbl["storage_faults"],
        "layout_hint": layout_hint,
        "has_unit_column": has_unit_col,
        "column_profiles": col_profiles,
    }


def extract_contract_summary(case_data: Dict[str, Any]) -> Dict[str, Any]:
    """Extract case_id and normalized output_contract requirements from arbitrary case.json shapes."""
    case_id = str(
        case_data.get("case_id")
        or case_data.get("id")
        or case_data.get("caseId")
        or "unknown_case"
    )
    oc = case_data.get("output_contract")
    required_fields: List[str] = []
    optional_fields: List[str] = []
    required_files: List[str] = []
    preferred_output_filename: Optional[str] = None
    additional_properties_allowed = True
    allowed_status_values: List[str] = []

    if isinstance(oc, dict):
        has_explicit_field_container = False
        if oc.get("additionalProperties") is False or oc.get("additional_properties") is False or oc.get("strict") is True:
            additional_properties_allowed = False
        # Collect field names from common schema encodings.
        for key in ("required_fields", "fields", "required", "result_fields", "required_keys"):
            val = oc.get(key)
            if val is not None:
                has_explicit_field_container = True
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, str):
                        required_fields.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        required_fields.append(str(item["name"]))
            elif isinstance(val, dict):
                required_fields.extend(str(k) for k in val.keys())

        for opt_key in ("optional_fields", "optional_keys"):
            oval = oc.get(opt_key)
            if isinstance(oval, list):
                for item in oval:
                    if isinstance(item, str):
                        optional_fields.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        optional_fields.append(str(item["name"]))

        if isinstance(oc.get("properties"), dict):
            has_explicit_field_container = True
            optional_fields.extend(str(k) for k in oc["properties"].keys())
            st_prop = oc["properties"].get("status")
            if isinstance(st_prop, dict) and isinstance(st_prop.get("enum"), list):
                allowed_status_values.extend(str(x) for x in st_prop["enum"])

        for st_key in ("status_enum", "allowed_status"):
            if isinstance(oc.get(st_key), list):
                allowed_status_values.extend(str(x) for x in oc[st_key])

        for key in ("required_files", "expected_files", "expected_artifacts", "files", "artifacts", "deliverables", "output_files"):
            val = oc.get(key)
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, str):
                        required_files.append(item)
                    elif isinstance(item, dict):
                        fn = item.get("path") or item.get("filename") or item.get("name")
                        if fn:
                            required_files.append(str(fn))
            elif isinstance(val, dict):
                for k, v in val.items():
                    if isinstance(v, str):
                        required_files.append(v)
                    else:
                        required_files.append(str(k))

        for fn_key in ("output_filename", "cleaned_filename", "cleaned_table_filename"):
            if isinstance(oc.get(fn_key), str) and oc[fn_key].strip():
                preferred_output_filename = oc[fn_key].strip()
                if preferred_output_filename not in required_files:
                    required_files.append(preferred_output_filename)
                break

        if isinstance(oc.get("schema"), dict):
            has_explicit_field_container = True
            sch = oc["schema"]
            if sch.get("additionalProperties") is False or sch.get("additional_properties") is False:
                additional_properties_allowed = False
            if isinstance(sch.get("required"), list):
                required_fields.extend(str(x) for x in sch["required"])
            if isinstance(sch.get("properties"), dict):
                optional_fields.extend(str(k) for k in sch["properties"].keys())
                st_prop = sch["properties"].get("status")
                if isinstance(st_prop, dict) and isinstance(st_prop.get("enum"), list):
                    allowed_status_values.extend(str(x) for x in st_prop["enum"])

        # Only treat remaining top-level keys as a flat field-name map if NO explicit field container exists
        # AND the key is not a contract configuration/meta key.
        meta_keys = {
            "required_fields",
            "optional_fields",
            "optional_keys",
            "fields",
            "required",
            "result_fields",
            "required_keys",
            "properties",
            "required_files",
            "expected_files",
            "expected_artifacts",
            "files",
            "artifacts",
            "deliverables",
            "output_files",
            "output_filename",
            "cleaned_filename",
            "cleaned_table_filename",
            "output_file",
            "cleaned_file",
            "schema_mode",
            "output_schema_mode",
            "description",
            "notes",
            "note",
            "version",
            "format",
            "encoding",
            "delimiter",
            "result_json",
            "schema",
            "type",
            "title",
            "strict",
            "additionalProperties",
            "additional_properties",
            "status_enum",
            "allowed_status",
        }
        if not has_explicit_field_container:
            for k in oc.keys():
                if k not in meta_keys:
                    required_fields.append(str(k))

    elif isinstance(oc, list):
        for item in oc:
            if isinstance(item, str):
                required_fields.append(item)
            elif isinstance(item, dict) and item.get("name"):
                required_fields.append(str(item["name"]))

    # Deduplicate preserving order.
    dedup_fields = list(dict.fromkeys(required_fields))
    dedup_allowed = list(dict.fromkeys(required_fields + optional_fields))
    dedup_files = list(dict.fromkeys(required_files))
    dedup_status = list(dict.fromkeys(allowed_status_values))

    return {
        "case_id": case_id,
        "raw_output_contract": oc,
        "required_result_fields": dedup_fields,
        "allowed_result_fields": dedup_allowed,
        "additional_properties_allowed": additional_properties_allowed,
        "allowed_status_values": dedup_status,
        "required_output_files": dedup_files,
        "preferred_output_filename": preferred_output_filename,
    }


def discover_case(
    input_dir: Path,
    case_json_path: Optional[Path] = None,
    task_md_path: Optional[Path] = None,
    resources_yaml_path: Optional[Path] = None,
) -> Dict[str, Any]:
    input_dir = Path(input_dir).resolve()
    if case_json_path is None:
        cand = input_dir / "case.json"
        if cand.exists():
            case_json_path = cand
    if task_md_path is None:
        for cand in (input_dir / "task.md", Path("/app/task.md"), Path("task.md")):
            if cand.exists():
                task_md_path = cand
                break
    if resources_yaml_path is None:
        for cand in (
            Path("environment/resources.yaml"),
            Path("/app/environment/resources.yaml"),
            input_dir / "resources.yaml",
        ):
            if cand.exists():
                resources_yaml_path = cand
                break

    case_data: Dict[str, Any] = {}
    warnings: List[str] = []
    if case_json_path and case_json_path.exists():
        try:
            parsed = read_yaml_or_json(case_json_path)
            if isinstance(parsed, dict):
                case_data = parsed
        except Exception as exc:
            warnings.append(f"Failed to parse case.json ({case_json_path}): {exc}")
    else:
        warnings.append("case.json not found in input directory; using standalone discovery mode.")

    contract = extract_contract_summary(case_data)

    resources_info: Any = None
    if resources_yaml_path and resources_yaml_path.exists():
        try:
            resources_info = read_yaml_or_json(resources_yaml_path)
        except Exception as exc:
            warnings.append(f"Failed to parse resources.yaml ({resources_yaml_path}): {exc}")

    task_md_excerpt = ""
    if task_md_path and task_md_path.exists():
        try:
            task_md_excerpt = task_md_path.read_text(encoding="utf-8", errors="replace")[:4000]
        except Exception as exc:
            warnings.append(f"Failed to read task.md ({task_md_path}): {exc}")

    files_inventory: List[Dict[str, Any]] = []
    role_index: Dict[str, List[str]] = {}
    table_profiles: List[Dict[str, Any]] = []

    if input_dir.exists():
        all_paths = sorted(p for p in input_dir.rglob("*") if p.is_file())
        for p in all_paths:
            rel = p.relative_to(input_dir).as_posix()
            role = _classify_file(rel, p)
            sha = sha256_file(p)
            size = p.stat().st_size
            entry = {
                "relative_path": rel,
                "absolute_path": str(p),
                "role": role,
                "size_bytes": size,
                "sha256": sha,
            }
            files_inventory.append(entry)
            role_index.setdefault(role, []).append(str(p))

            if role in ("data_table", "database"):
                if p.suffix.lower() in (".xlsx", ".xlsm"):
                    try:
                        sheet_names = list_xlsx_sheets(p)
                        if not sheet_names:
                            sheet_names = [None]  # type: ignore[list-item]
                        sheets_summary: List[Dict[str, Any]] = []
                        raw_sheet_objs: List[Tuple[str, Dict[str, Any], Dict[str, Any], float]] = []
                        for sname in sheet_names:
                            tbl = load_table(p, sheet=sname)
                            prof = _profile_loaded_table(tbl)
                            used_sheet = tbl["encoding_info"].get("sheet_used") or sname
                            prof["sheet_name"] = used_sheet
                            cell_lens = [
                                len(str(v).strip())
                                for r in tbl["rows"][:40]
                                for v in r["cells"].values()
                                if str(v).strip()
                            ]
                            avg_len = (sum(cell_lens) / len(cell_lens)) if cell_lens else 0.0
                            raw_sheet_objs.append((str(used_sheet), tbl, prof, avg_len))

                        multi_col_non_empty_cnt = sum(
                            1
                            for _, tbl, _, _ in raw_sheet_objs
                            if tbl["empty_status"] == "non_empty" and len(tbl["headers"]) >= 2
                        )
                        for used_sheet, tbl, prof, avg_len in raw_sheet_objs:
                            is_self_multi = tbl["empty_status"] == "non_empty" and len(tbl["headers"]) >= 2
                            has_other_multi = (multi_col_non_empty_cnt - (1 if is_self_multi else 0)) >= 1
                            s_role, s_reason = classify_xlsx_sheet_role(
                                used_sheet,
                                tbl["headers"],
                                tbl["raw_data_row_count"],
                                tbl["empty_status"],
                                total_sheets=len(raw_sheet_objs),
                                has_other_multi_col_data_sheet=has_other_multi,
                                sample_avg_cell_len=avg_len,
                            )
                            prof["sheet_role"] = s_role
                            prof["skip_reason"] = s_reason
                            prof["sample_avg_cell_len"] = round(avg_len, 2)
                            table_profiles.append(prof)
                            sheets_summary.append(
                                {
                                    "sheet": used_sheet,
                                    "sheet_role": s_role,
                                    "skip_reason": s_reason,
                                    "column_count": len(tbl["headers"]),
                                    "raw_data_row_count": tbl["raw_data_row_count"],
                                    "headers": tbl["headers"],
                                    "empty_status": tbl["empty_status"],
                                }
                            )
                        entry["sheets_summary"] = sheets_summary
                    except Exception as exc:
                        warnings.append(f"Failed to profile workbook {p}: {exc}")
                        table_profiles.append(
                            {
                                "source_path": str(p),
                                "file_sha256": sha,
                                "file_size_bytes": size,
                                "load_error": str(exc),
                            }
                        )
                elif p.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
                    try:
                        db_tables = list_sqlite_tables(p)
                        if not db_tables:
                            tbl = load_table(p)
                            table_profiles.append(_profile_loaded_table(tbl))
                        else:
                            raw_tbl_objs: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = []
                            for tname in db_tables:
                                tbl = load_table(p, sqlite_table=tname)
                                prof = _profile_loaded_table(tbl)
                                prof["sqlite_table"] = tname
                                raw_tbl_objs.append((tname, tbl, prof))

                            non_empty_multi = sum(
                                1
                                for _, tbl, _ in raw_tbl_objs
                                if tbl["empty_status"] == "non_empty" and len(tbl["headers"]) >= 2
                            )
                            sqlite_tables_summary: List[Dict[str, Any]] = []
                            for tname, tbl, prof in raw_tbl_objs:
                                is_self_multi = tbl["empty_status"] == "non_empty" and len(tbl["headers"]) >= 2
                                has_other_data = (non_empty_multi - (1 if is_self_multi else 0)) >= 1
                                t_role, t_reason = classify_sqlite_table_role(
                                    tname,
                                    tbl["headers"],
                                    tbl["raw_data_row_count"],
                                    tbl["empty_status"],
                                    total_tables=len(raw_tbl_objs),
                                    has_other_data_table=has_other_data,
                                )
                                prof["table_role"] = t_role
                                prof["skip_reason"] = t_reason
                                table_profiles.append(prof)
                                typeof_info = tbl["encoding_info"].get("sqlite_typeof_audit", {})
                                sqlite_tables_summary.append(
                                    {
                                        "table": tname,
                                        "table_role": t_role,
                                        "skip_reason": t_reason,
                                        "column_count": len(tbl["headers"]),
                                        "raw_data_row_count": tbl["raw_data_row_count"],
                                        "headers": tbl["headers"],
                                        "empty_status": tbl["empty_status"],
                                        "mixed_storage_columns": typeof_info.get("mixed_columns", []),
                                        "total_text_in_numeric_cells": typeof_info.get("total_text_in_numeric_cells", 0),
                                    }
                                )
                            entry["sqlite_tables_summary"] = sqlite_tables_summary
                    except Exception as exc:
                        warnings.append(f"Failed to profile SQLite database {p}: {exc}")
                        table_profiles.append(
                            {
                                "source_path": str(p),
                                "file_sha256": sha,
                                "file_size_bytes": size,
                                "load_error": str(exc),
                            }
                        )
                else:
                    try:
                        tbl = load_table(p)
                        table_profiles.append(_profile_loaded_table(tbl))
                    except Exception as exc:
                        warnings.append(f"Failed to profile table {p}: {exc}")
                        table_profiles.append(
                            {
                                "source_path": str(p),
                                "file_sha256": sha,
                                "file_size_bytes": size,
                                "load_error": str(exc),
                            }
                        )
    else:
        warnings.append(f"Input directory does not exist: {input_dir}")

    material_json_path: Optional[Path] = None
    cand_mat = input_dir / "material.json"
    if cand_mat.exists():
        material_json_path = cand_mat

    return {
        "schema_version": "sdc-case-manifest/v1",
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "discovered_at_utc": _utc_now(),
        "input_dir": str(input_dir),
        "case_json_path": str(case_json_path) if case_json_path else None,
        "material_json_path": str(material_json_path) if material_json_path else None,
        "task_md_path": str(task_md_path) if task_md_path else None,
        "resources_yaml_path": str(resources_yaml_path) if resources_yaml_path else None,
        "contract": contract,
        "case_metadata": case_data,
        "task_md_preview": task_md_excerpt,
        "environment_tools": _check_available_tools(),
        "resources_yaml": resources_info,
        "files_inventory": files_inventory,
        "role_index": role_index,
        "table_profiles": table_profiles,
        "warnings": warnings,
    }


def write_initial_partial_result(manifest: Dict[str, Any], out_path: Path) -> None:
    """Save an early honest partial result.json so partial state is preserved from Stage 0."""
    contract = manifest["contract"]
    result: Dict[str, Any] = {
        "case_id": contract["case_id"],
        "status": "in_progress",
        "skill": manifest["skill"],
        "updated_at_utc": _utc_now(),
        "summary": "Stage 0 input discovery completed; rule compilation, cleaning, and reconciliation pending.",
        "sources": [
            {
                "path": f["relative_path"],
                "role": f["role"],
                "sha256": f["sha256"],
                "size_bytes": f["size_bytes"],
            }
            for f in manifest["files_inventory"]
        ],
        "uncertainty": [
            "Cleaning pipeline has not yet executed; results are not final."
        ],
        "artifacts": [],
    }
    for req_field in contract["required_result_fields"]:
        if req_field not in result:
            result[req_field] = None
    write_json_utf8(out_path, result)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 0: Discover case inputs, faults, and output contract.")
    parser.add_argument("--input-dir", default="/input", help="Input directory containing case files.")
    parser.add_argument("--case", default=None, help="Optional explicit path to case.json.")
    parser.add_argument("--task", default=None, help="Optional explicit path to task.md.")
    parser.add_argument("--resources", default=None, help="Optional explicit path to environment/resources.yaml.")
    parser.add_argument("--out-manifest", required=True, help="Path to write case_manifest.json.")
    parser.add_argument("--init-result", default=None, help="Optional path to initialize partial result.json.")
    args = parser.parse_args(argv)

    manifest = discover_case(
        input_dir=Path(args.input_dir),
        case_json_path=Path(args.case) if args.case else None,
        task_md_path=Path(args.task) if args.task else None,
        resources_yaml_path=Path(args.resources) if args.resources else None,
    )
    out_manifest = Path(args.out_manifest)
    write_json_utf8(out_manifest, manifest)

    if args.init_result:
        write_initial_partial_result(manifest, Path(args.init_result))

    print(
        json.dumps(
            {
                "status": "ok",
                "case_id": manifest["contract"]["case_id"],
                "files_found": len(manifest["files_inventory"]),
                "tables_profiled": len(manifest["table_profiles"]),
                "role_counts": {k: len(v) for k, v in manifest["role_index"].items()},
                "warnings": manifest["warnings"],
                "manifest_path": str(out_manifest),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
