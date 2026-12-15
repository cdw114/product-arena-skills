"""Stage 1: Compile and validate externalized, declarative cleaning_rules.json.

Ingests dictionary files, per-metric unit/QC rules, workorders, and Stage-0 case_manifest.json.
Enforces scientific guardrails by default:
- data_granularity: "published_aggregate_table"
- allow_imputation: false (forbids silent imputation of missing/invalid source values)
- allow_population_inference: false (forbids treating aggregate summaries as raw population draws)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from __init__ import SKILL_NAME, SKILL_VERSION
from encoding_io import list_xlsx_sheets, load_table, read_yaml_or_json, write_json_utf8

VALID_DTYPES = {
    "string",
    "id",
    "integer",
    "float",
    "decimal",
    "number",
    "boolean",
    "date",
    "datetime",
    "category",
    "unit",
}
VALID_QC_ACTIONS = {"flag_only", "null_and_flag", "quarantine", "cap_winsorize"}
VALID_INVALID_ACTIONS = {"null_and_flag", "flag_only", "quarantine"}
VALID_CONFLICT_POLICIES = {"keep_all_flagged", "flag_and_isolate", "workorder_priority"}
VALID_OUTPUT_SCHEMA_MODES = {"strict_canonical_with_sidecar_audit", "clean_plus_flags"}

DEFAULT_GLOBAL_SENTINELS = {
    "not_detected": ["ND", "N.D.", "n.d.", "not detected", "Not Detected", "未检出", "未检测"],
    "below_lod_tokens": ["<LOD", "<LOQ", "<DL", "BLQ", "BDL", "<LLQ", "below LOD", "below LOQ", "低于检出限"],
    "missing_explicit": [
        "NA",
        "N/A",
        "n/a",
        "NaN",
        "nan",
        "NULL",
        "null",
        "None",
        "NR",
        "N.R.",
        "not reported",
        "Not Reported",
        "missing",
        "Missing",
        "-",
        "--",
        "—",
        "–",
        "?",
        "缺失",
        "未报告",
        "无",
    ],
    "excel_errors": ["#N/A", "#VALUE!", "#REF!", "#DIV/0!", "#NAME?", "#NUM!", "#NULL!"],
    "numeric_sentinels": [],
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_list(val: Any) -> List[Any]:
    if val is None:
        return []
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        for sep in ("|", ";", ","):
            if sep in s:
                return [x.strip() for x in s.split(sep) if x.strip()]
        return [s]
    return [val]


def _maybe_float(val: Any) -> Optional[float]:
    if val is None or str(val).strip() == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _maybe_int(val: Any) -> Optional[int]:
    if val is None or str(val).strip() == "":
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _maybe_bool(val: Any) -> Optional[bool]:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if not s:
        return None
    if s in ("true", "t", "yes", "y", "1"):
        return True
    if s in ("false", "f", "no", "n", "0"):
        return False
    return None


def _ci_get(d: Dict[str, Any], *keys: str) -> Any:
    """Case-insensitive dictionary lookup returning the first non-None value."""
    low = {str(k).strip().lower(): v for k, v in d.items()}
    for k in keys:
        if k.lower() in low and low[k.lower()] is not None:
            v = low[k.lower()]
            if isinstance(v, str) and v.strip() == "":
                continue
            return v
    return None


COMPOSITE_PATTERN_ALIASES: Dict[str, str] = {
    "pm": "pm",
    "plus_minus": "pm",
    "mean_pm_sd": "pm",
    "mean_plus_minus_sd": "pm",
    "±": "pm",
    "+/-": "pm",
    "paren": "paren",
    "parentheses": "paren",
    "mean_paren_sd": "paren",
    "median_iqr": "paren",
    "()": "paren",
    "auto": "auto",
}

CROSS_CHECK_TYPE_ALIASES: Dict[str, str] = {
    "order": "order",
    "monotonic": "order",
    "range_order": "order",
    "ci_bounds": "order",
    "subset_count": "subset_count",
    "subset": "subset_count",
    "sum_check": "sum_check",
    "sum": "sum_check",
}


def normalize_composite_split(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize composite_splits aliases (e.g. target_columns, mean_plus_minus_sd) to canonical keys."""
    if not isinstance(raw, dict):
        return raw
    out = dict(raw)
    if not out.get("source_column"):
        for k in ("column", "source", "input_column"):
            if out.get(k):
                out["source_column"] = str(out[k])
                break
    tcols = out.get("target_columns") or out.get("targets")
    if isinstance(tcols, list) and len(tcols) == 2:
        if not out.get("primary_target"):
            out["primary_target"] = str(tcols[0])
        if not out.get("secondary_target"):
            out["secondary_target"] = str(tcols[1])
    if out.get("pattern") is not None:
        p_low = str(out["pattern"]).strip().lower()
        if p_low in COMPOSITE_PATTERN_ALIASES:
            out["pattern"] = COMPOSITE_PATTERN_ALIASES[p_low]
    return out


def normalize_cross_check(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize cross_checks type aliases while preserving original keys for validation."""
    if not isinstance(raw, dict):
        return raw
    out = dict(raw)
    if out.get("type") is not None:
        t_low = str(out["type"]).strip().lower()
        if t_low in CROSS_CHECK_TYPE_ALIASES:
            out["type"] = CROSS_CHECK_TYPE_ALIASES[t_low]
    return out


def _normalize_dtype(raw: Any) -> str:
    if not raw:
        return "string"
    s = str(raw).strip().lower()
    mapping = {
        "str": "string",
        "text": "string",
        "varchar": "string",
        "identifier": "id",
        "key": "id",
        "pk": "id",
        "int": "integer",
        "int64": "integer",
        "int32": "integer",
        "count": "integer",
        "num": "decimal",
        "numeric": "decimal",
        "double": "float",
        "real": "float",
        "bool": "boolean",
        "enum": "category",
        "categorical": "category",
        "timestamp": "datetime",
    }
    res = mapping.get(s, s)
    return res if res in VALID_DTYPES else "string"


def _extract_row_pk_and_sentinels(item: Dict[str, Any], cname: str, meta: Dict[str, Any]) -> None:
    is_pk = _maybe_bool(_ci_get(item, "is_pk", "primary_key", "pk", "is_primary_key"))
    role_val = str(_ci_get(item, "role", "field_role", "column_role") or "").strip().lower()
    if is_pk is True or role_val in ("pk", "primary_key", "key", "id_pk", "composite_key"):
        if cname not in meta["primary_key"]:
            meta["primary_key"].append(cname)
    if role_val in ("metric", "metric_column", "analyte"):
        meta["metric_column"] = meta["metric_column"] or cname
    elif role_val in ("value", "value_column", "measure"):
        meta["value_column"] = meta["value_column"] or cname
    elif role_val in ("unit", "unit_column"):
        meta["unit_column"] = meta["unit_column"] or cname
    for tok in _as_list(_ci_get(item, "numeric_sentinels", "missing_sentinels")):
        if str(tok) not in meta["numeric_sentinels"]:
            meta["numeric_sentinels"].append(str(tok))


def _ingest_dictionary_obj(obj: Any, columns: Dict[str, Dict[str, Any]], meta: Dict[str, Any]) -> int:
    parsed_count = 0
    if isinstance(obj, dict):
        for pk_key in ("primary_key", "primary_keys", "unique_key", "dedup_key", "key_columns"):
            if obj.get(pk_key):
                meta["primary_key"] = [str(x) for x in _as_list(obj[pk_key])]

        for s_key in ("numeric_sentinels", "missing_sentinels", "sentinels"):
            if obj.get(s_key):
                for tok in _as_list(obj[s_key]):
                    if str(tok) not in meta["numeric_sentinels"]:
                        meta["numeric_sentinels"].append(str(tok))

        for k in ("metric_column", "value_column", "unit_column", "layout", "data_granularity"):
            if obj.get(k):
                meta[k] = obj[k]

        raw_cols = (
            obj.get("columns")
            or obj.get("fields")
            or obj.get("dictionary")
            or obj.get("data_dictionary")
        )
        if isinstance(raw_cols, dict):
            for col_name, spec in raw_cols.items():
                if isinstance(spec, dict):
                    _merge_column_spec(columns, str(col_name), spec)
                    _extract_row_pk_and_sentinels(spec, str(col_name), meta)
                else:
                    _merge_column_spec(columns, str(col_name), {"description": str(spec)})
                parsed_count += 1
        elif isinstance(raw_cols, list):
            for item in raw_cols:
                if isinstance(item, dict):
                    cname = _ci_get(item, "canonical_name", "name", "column", "column_name", "field", "field_name", "col_name", "variable")
                    if cname:
                        _merge_column_spec(columns, str(cname).strip(), item)
                        _extract_row_pk_and_sentinels(item, str(cname).strip(), meta)
                        parsed_count += 1
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                cname = _ci_get(item, "canonical_name", "name", "column", "column_name", "field", "field_name", "col_name", "variable")
                if cname:
                    _merge_column_spec(columns, str(cname).strip(), item)
                    _extract_row_pk_and_sentinels(item, str(cname).strip(), meta)
                    parsed_count += 1
    return parsed_count


def _merge_column_spec(columns: Dict[str, Dict[str, Any]], name: str, spec: Dict[str, Any]) -> None:
    cur = columns.setdefault(
        name,
        {
            "canonical_name": name,
            "aliases": [],
            "dtype": "string",
            "nullable": True,
            "allow_zero": True,
            "source_unit": None,
            "target_unit": None,
            "unit_column": None,
            "min_value": None,
            "max_value": None,
            "inclusive_min": True,
            "inclusive_max": True,
            "non_negative": False,
            "allowed_values": None,
            "sentinels": [],
            "date_format": None,
            "decimal_mark": ".",
            "strip_footnote_markers": False,
            "on_qc_fail": "flag_only",
            "on_invalid": "null_and_flag",
            "imputation_policy": "forbid",
            "description": "",
        },
    )

    for a in _as_list(_ci_get(spec, "aliases", "raw_names", "synonyms", "source_names", "raw_name")):
        if str(a) not in cur["aliases"] and str(a) != name:
            cur["aliases"].append(str(a))
    dt_raw = _ci_get(spec, "dtype", "type", "data_type")
    if dt_raw is not None:
        cur["dtype"] = _normalize_dtype(dt_raw)
    nullable_b = _maybe_bool(_ci_get(spec, "nullable"))
    if nullable_b is not None:
        cur["nullable"] = nullable_b
    req_b = _maybe_bool(_ci_get(spec, "required"))
    if req_b is True:
        cur["nullable"] = False
    az_b = _maybe_bool(_ci_get(spec, "allow_zero"))
    if az_b is not None:
        cur["allow_zero"] = az_b
    su = _ci_get(spec, "source_unit", "raw_unit")
    if su is not None:
        cur["source_unit"] = str(su)
    tu = _ci_get(spec, "target_unit", "canonical_unit", "unit")
    if tu is not None:
        cur["target_unit"] = str(tu)
    uc = _ci_get(spec, "unit_column")
    if uc is not None:
        cur["unit_column"] = str(uc)
    mn = _maybe_float(_ci_get(spec, "min_value", "min"))
    mx = _maybe_float(_ci_get(spec, "max_value", "max"))
    if mn is not None:
        cur["min_value"] = mn
    if mx is not None:
        cur["max_value"] = mx
    nn_b = _maybe_bool(_ci_get(spec, "non_negative"))
    if nn_b is True:
        cur["non_negative"] = True
        if cur["min_value"] is None:
            cur["min_value"] = 0.0
    av = _ci_get(spec, "allowed_values", "enum", "categories")
    if av is not None:
        cur["allowed_values"] = [str(x) for x in _as_list(av)]
    for s in _as_list(_ci_get(spec, "sentinels", "missing_codes", "missing_sentinels")):
        if str(s) not in cur["sentinels"]:
            cur["sentinels"].append(str(s))
    df = _ci_get(spec, "date_format")
    if df is not None:
        cur["date_format"] = str(df)
    dm = _ci_get(spec, "decimal_mark")
    if dm is not None:
        cur["decimal_mark"] = str(dm)
    sfm = _maybe_bool(_ci_get(spec, "strip_footnote_markers"))
    if sfm is not None:
        cur["strip_footnote_markers"] = sfm
    oqf = _ci_get(spec, "on_qc_fail")
    if oqf in VALID_QC_ACTIONS:
        cur["on_qc_fail"] = str(oqf)
    oinv = _ci_get(spec, "on_invalid")
    if oinv in VALID_INVALID_ACTIONS:
        cur["on_invalid"] = str(oinv)
    mw = _maybe_float(_ci_get(spec, "molecular_weight_g_mol", "mw"))
    if mw is not None:
        cur["molecular_weight_g_mol"] = mw
    md = _maybe_int(_ci_get(spec, "max_decimals"))
    if md is not None:
        cur["max_decimals"] = md
    desc = _ci_get(spec, "description", "meaning", "semantic")
    if desc is not None:
        cur["description"] = str(desc)


def _ingest_qc_rules_obj(obj: Any, metrics: Dict[str, Dict[str, Any]], columns: Dict[str, Dict[str, Any]], meta: Dict[str, Any]) -> int:
    parsed_count = 0
    if isinstance(obj, dict):
        for k in ("metric_column", "value_column", "unit_column"):
            if obj.get(k):
                meta[k] = str(obj[k])
        if isinstance(obj.get("custom_unit_factors"), list):
            meta["custom_unit_factors"].extend(obj["custom_unit_factors"])
        if isinstance(obj.get("cross_checks"), list):
            meta["cross_checks"].extend(normalize_cross_check(x) for x in obj["cross_checks"])

        raw_metrics = (
            obj.get("metrics")
            or obj.get("metric_rules")
            or obj.get("per_metric_rules")
            or obj.get("qc_rules")
            or obj.get("unit_rules")
        )
        if isinstance(raw_metrics, dict):
            for m_name, spec in raw_metrics.items():
                if isinstance(spec, dict):
                    _merge_metric_spec(metrics, str(m_name), spec)
                    parsed_count += 1
        elif isinstance(raw_metrics, list):
            for item in raw_metrics:
                if isinstance(item, dict):
                    mname = _ci_get(item, "metric", "metric_name", "canonical_metric", "name", "analyte", "parameter", "indicator")
                    if mname:
                        _merge_metric_spec(metrics, str(mname).strip(), item)
                        parsed_count += 1

        # Also support column-keyed QC rules inside a rules file.
        if isinstance(obj.get("columns"), dict):
            for cname, spec in obj["columns"].items():
                if isinstance(spec, dict):
                    _merge_column_spec(columns, str(cname), spec)
                    parsed_count += 1

    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                mname = _ci_get(item, "metric", "metric_name", "canonical_metric", "name", "analyte", "parameter", "indicator")
                if mname:
                    _merge_metric_spec(metrics, str(mname).strip(), item)
                    parsed_count += 1
    return parsed_count


def _merge_metric_spec(metrics: Dict[str, Dict[str, Any]], name: str, spec: Dict[str, Any]) -> None:
    cur = metrics.setdefault(
        name,
        {
            "canonical_metric": name,
            "aliases": [],
            "target_unit": None,
            "allowed_units": None,
            "molecular_weight_g_mol": None,
            "min_value": None,
            "max_value": None,
            "inclusive_min": True,
            "inclusive_max": True,
            "non_negative": False,
            "allow_zero": True,
            "sentinels": [],
            "max_decimals": None,
            "on_qc_fail": "flag_only",
            "on_unit_error": "flag_only",
            "description": "",
        },
    )
    for a in _as_list(_ci_get(spec, "aliases", "synonyms")):
        if str(a) not in cur["aliases"] and str(a) != name:
            cur["aliases"].append(str(a))
    tu = _ci_get(spec, "target_unit", "canonical_unit", "unit")
    if tu is not None:
        cur["target_unit"] = str(tu)
    au = _ci_get(spec, "allowed_units")
    if au is not None:
        cur["allowed_units"] = [str(x) for x in _as_list(au)]
    mw = _maybe_float(_ci_get(spec, "molecular_weight_g_mol", "mw"))
    if mw is not None:
        cur["molecular_weight_g_mol"] = mw
    mn = _maybe_float(_ci_get(spec, "min_value", "min"))
    mx = _maybe_float(_ci_get(spec, "max_value", "max"))
    if mn is not None:
        cur["min_value"] = mn
    if mx is not None:
        cur["max_value"] = mx
    nn_b = _maybe_bool(_ci_get(spec, "non_negative"))
    if nn_b is True:
        cur["non_negative"] = True
        if cur["min_value"] is None:
            cur["min_value"] = 0.0
    az_b = _maybe_bool(_ci_get(spec, "allow_zero"))
    if az_b is not None:
        cur["allow_zero"] = az_b
    for s in _as_list(_ci_get(spec, "sentinels", "missing_codes", "missing_sentinels")):
        if str(s) not in cur["sentinels"]:
            cur["sentinels"].append(str(s))
    md = _maybe_int(_ci_get(spec, "max_decimals"))
    if md is not None:
        cur["max_decimals"] = md
    oqf = _ci_get(spec, "on_qc_fail")
    if oqf in VALID_QC_ACTIONS:
        cur["on_qc_fail"] = str(oqf)
    oue = _ci_get(spec, "on_unit_error")
    if oue in VALID_INVALID_ACTIONS:
        cur["on_unit_error"] = str(oue)
    desc = _ci_get(spec, "description", "meaning")
    if desc is not None:
        cur["description"] = str(desc)


def _ingest_workorder_obj(obj: Any, meta: Dict[str, Any], columns: Dict[str, Dict[str, Any]], metrics: Dict[str, Dict[str, Any]]) -> None:
    if not isinstance(obj, dict):
        return
    for pk_key in ("primary_key", "primary_keys", "dedup_key", "unique_key"):
        if obj.get(pk_key):
            meta["primary_key"] = [str(x) for x in _as_list(obj[pk_key])]
    for key in (
        "output_filename",
        "output_schema_mode",
        "on_conflict",
        "on_qc_fail_default",
        "on_invalid_default",
        "unique_pk_required",
        "strip_footnote_markers",
        "repair_mojibake",
        "skip_preamble",
        "detect_footers",
        "data_granularity",
        "metric_column",
        "value_column",
        "unit_column",
        "date_format",
        "decimal_mark",
    ):
        if obj.get(key) is not None:
            meta[key] = obj[key]
    if isinstance(obj.get("deduplication"), dict):
        meta["deduplication"].update(obj["deduplication"])
    if isinstance(obj.get("composite_splits"), list):
        meta["composite_splits"].extend(normalize_composite_split(x) for x in obj["composite_splits"])
    if isinstance(obj.get("cross_checks"), list):
        meta["cross_checks"].extend(normalize_cross_check(x) for x in obj["cross_checks"])
    if isinstance(obj.get("custom_unit_factors"), list):
        meta["custom_unit_factors"].extend(obj["custom_unit_factors"])
    if obj.get("numeric_sentinels") or obj.get("sentinels"):
        for tok in _as_list(obj.get("numeric_sentinels") or obj.get("sentinels")):
            if str(tok) not in meta["numeric_sentinels"]:
                meta["numeric_sentinels"].append(str(tok))
    if isinstance(obj.get("target_units"), dict):
        for k, u in obj["target_units"].items():
            if k in metrics:
                metrics[k]["target_unit"] = str(u)
            elif k in columns:
                columns[k]["target_unit"] = str(u)
            else:
                meta["target_units_override"][str(k)] = str(u)
    if isinstance(obj.get("columns"), (dict, list)):
        _ingest_dictionary_obj({"columns": obj["columns"]}, columns, meta)
    if isinstance(obj.get("metrics"), (dict, list)):
        _ingest_qc_rules_obj({"metrics": obj["metrics"]}, metrics, columns, meta)


def _ingest_csv_table_as_records(path: Path) -> List[Dict[str, str]]:
    tbl = load_table(path, detect_footers=False)
    return [r["cells"] for r in tbl["rows"]]


def compile_rules(
    manifest_path: Optional[Path] = None,
    input_tables: Optional[List[Path]] = None,
    dictionary_paths: Optional[List[Path]] = None,
    qc_rule_paths: Optional[List[Path]] = None,
    workorder_paths: Optional[List[Path]] = None,
) -> Dict[str, Any]:
    """Compile an explicit cleaning_rules.json from manifest and/or explicit rule files."""
    manifest: Dict[str, Any] = {}
    if manifest_path and manifest_path.exists():
        manifest = read_yaml_or_json(manifest_path)

    role_index = manifest.get("role_index", {})
    table_paths = [Path(p) for p in (input_tables or role_index.get("data_table", []) + role_index.get("database", []))]
    dict_paths = [Path(p) for p in (dictionary_paths or role_index.get("dictionary", []))]
    rule_paths = [Path(p) for p in (qc_rule_paths or role_index.get("qc_rules", []))]
    wo_paths = [Path(p) for p in (workorder_paths or role_index.get("workorder", []))]

    columns: Dict[str, Dict[str, Any]] = {}
    metrics: Dict[str, Dict[str, Any]] = {}
    meta: Dict[str, Any] = {
        "primary_key": [],
        "numeric_sentinels": [],
        "metric_column": None,
        "value_column": None,
        "unit_column": None,
        "layout": None,
        "data_granularity": "published_aggregate_table",
        "output_filename": "cleaned_data.csv",
        "output_schema_mode": "strict_canonical_with_sidecar_audit",
        "on_conflict": "keep_all_flagged",
        "on_qc_fail_default": "flag_only",
        "on_invalid_default": "null_and_flag",
        "unique_pk_required": False,
        "strip_footnote_markers": False,
        "repair_mojibake": True,
        "skip_preamble": True,
        "detect_footers": True,
        "date_format": None,
        "decimal_mark": ".",
        "deduplication": {
            "drop_exact_duplicates": True,
            "merge_consistent_near_duplicates": True,
            "pk_normalization": {
                "trim": True,
                "nfkc": True,
                "collapse_spaces": True,
                "case_fold": False,
            },
            "near_duplicate_numeric_rel_tol": 1e-9,
            "survivorship": [
                "completeness_desc",
                "no_storage_fault",
                "canonical_unit_match",
                "first_seen",
            ],
        },
        "custom_unit_factors": [],
        "cross_checks": [],
        "composite_splits": [],
        "target_units_override": {},
    }

    provenance_files: List[str] = []
    compiler_warnings: List[str] = []

    pref_out = manifest.get("contract", {}).get("preferred_output_filename")
    if pref_out:
        meta["output_filename"] = str(pref_out)

    for dp in dict_paths:
        if not dp.exists():
            continue
        provenance_files.append(str(dp))
        n_parsed = 0
        if dp.suffix.lower() in (".csv", ".tsv"):
            recs = _ingest_csv_table_as_records(dp)
            n_parsed = _ingest_dictionary_obj(recs, columns, meta)
        elif dp.suffix.lower() in (".json", ".yaml", ".yml"):
            n_parsed = _ingest_dictionary_obj(read_yaml_or_json(dp), columns, meta)
        else:
            compiler_warnings.append(f"Unsupported dictionary format '{dp.suffix}' for {dp}; review manually and edit cleaning_rules.json.")
            continue
        if n_parsed == 0:
            compiler_warnings.append(f"Dictionary file {dp} yielded 0 parsed column specs; check header names (expected canonical_name/column_name/field_name/name).")

    for rp in rule_paths:
        if not rp.exists():
            continue
        provenance_files.append(str(rp))
        n_parsed = 0
        if rp.suffix.lower() in (".csv", ".tsv"):
            recs = _ingest_csv_table_as_records(rp)
            n_parsed = _ingest_qc_rules_obj(recs, metrics, columns, meta)
        elif rp.suffix.lower() in (".json", ".yaml", ".yml"):
            n_parsed = _ingest_qc_rules_obj(read_yaml_or_json(rp), metrics, columns, meta)
        else:
            compiler_warnings.append(f"Non-tabular QC rules file '{rp.name}' ({rp.suffix}) requires manual review into cleaning_rules.json.")
            continue
        if n_parsed == 0:
            compiler_warnings.append(f"QC rules file {rp} yielded 0 parsed metric/column rules; review manually.")

    for wp in wo_paths:
        if not wp.exists():
            continue
        provenance_files.append(str(wp))
        if wp.suffix.lower() in (".json", ".yaml", ".yml"):
            _ingest_workorder_obj(read_yaml_or_json(wp), meta, columns, metrics)
        else:
            compiler_warnings.append(f"Non-JSON/YAML workorder file '{wp.name}' requires manual review into cleaning_rules.json.")

    # Also inspect raw headers from profiled tables (including ALL non-empty XLSX sheets) conservatively.
    input_specs: List[Dict[str, Any]] = []
    profiles_by_path: Dict[str, List[Dict[str, Any]]] = {}
    for p_item in manifest.get("table_profiles", []):
        if isinstance(p_item, dict) and p_item.get("source_path"):
            profiles_by_path.setdefault(str(p_item["source_path"]), []).append(p_item)

    # Expand multi-sheet XLSX files into explicit (path, sheet_name, profile) work items so Sheet 2+ are never dropped.
    expanded_tables: List[Tuple[Path, Optional[str], Optional[Dict[str, Any]]]] = []
    for tp in table_paths:
        profs = [p for p in profiles_by_path.get(str(tp), []) if "load_error" not in p]
        if tp.suffix.lower() in (".xlsx", ".xlsm"):
            if not profs and tp.exists():
                try:
                    for sname in list_xlsx_sheets(tp):
                        tbl = load_table(tp, sheet=sname)
                        profs.append(
                            {
                                "source_path": str(tp),
                                "sheet_name": tbl["encoding_info"].get("sheet_used") or sname,
                                "headers": tbl["headers"],
                                "empty_status": tbl["empty_status"],
                                "layout_hint": "long_per_metric" if metrics else "wide",
                            }
                        )
                except Exception as exc:
                    compiler_warnings.append(f"Failed to enumerate sheets in {tp}: {exc}")
            if profs:
                non_empty_profs = [p for p in profs if p.get("empty_status") == "non_empty"]
                empty_profs = [p for p in profs if p.get("empty_status") != "non_empty"]
                if non_empty_profs:
                    if empty_profs:
                        skipped_names = [str(p.get("sheet_name") or "?") for p in empty_profs]
                        compiler_warnings.append(f"Skipped empty/header-only sheet(s) in {tp.name}: {skipped_names}")
                    for pr in non_empty_profs:
                        expanded_tables.append((tp, pr.get("sheet_name") or pr.get("encoding_info", {}).get("sheet_used"), pr))
                else:
                    first_pr = profs[0]
                    expanded_tables.append((tp, first_pr.get("sheet_name") or first_pr.get("encoding_info", {}).get("sheet_used"), first_pr))
            else:
                expanded_tables.append((tp, None, None))
        else:
            expanded_tables.append((tp, None, profs[0] if profs else None))

    used_table_ids: Dict[str, int] = {}
    for idx, (tp, sheet_name, prof) in enumerate(expanded_tables):
        if prof is None and tp.exists():
            try:
                tbl = load_table(tp, sheet=sheet_name)
                headers = tbl["headers"]
                layout_hint = "long_per_metric" if metrics else "wide"
            except Exception:
                headers = []
                layout_hint = "wide"
        else:
            headers = prof.get("headers", []) if prof else []
            layout_hint = prof.get("layout_hint", "wide") if prof else "wide"

        # Build lookup across both canonical dictionary columns and raw headers.
        low_map: Dict[str, str] = {h.strip().lower(): h for h in headers}
        for cname in columns.keys():
            low_map[cname.strip().lower()] = cname

        has_canon_metric = any(c in low_map for c in ("metric", "metric_name", "analyte", "parameter", "variable", "indicator"))
        has_canon_value = bool(meta["value_column"]) or any(c in low_map for c in ("value", "reported_value", "raw_value", "result"))
        if meta["layout"] is None:
            meta["layout"] = "long_per_metric" if (metrics or (has_canon_metric and has_canon_value)) else layout_hint

        # Auto-map metric/value/unit column names if long layout and not explicitly specified.
        if meta["layout"] == "long_per_metric":
            if not meta["metric_column"]:
                for cand in ("metric", "metric_name", "analyte", "parameter", "variable", "indicator", "measure"):
                    if cand in low_map:
                        meta["metric_column"] = low_map[cand]
                        break
            if not meta["value_column"]:
                for cand in ("value", "reported_value", "raw_value", "result", "estimate", "mean"):
                    if cand in low_map:
                        meta["value_column"] = low_map[cand]
                        break
            if not meta["unit_column"]:
                for cand in ("unit", "units", "raw_unit", "reported_unit"):
                    if cand in low_map:
                        meta["unit_column"] = low_map[cand]
                        break

        # Build reverse alias lookup so we don't duplicate canonical columns.
        alias_lookup: Dict[str, str] = {}
        for cname, cspec in columns.items():
            alias_lookup[cname.strip().lower()] = cname
            for a in cspec.get("aliases", []):
                alias_lookup[str(a).strip().lower()] = cname

        for h in headers:
            hl = h.strip().lower()
            if hl not in alias_lookup:
                _merge_column_spec(columns, h, {"dtype": "string"})
                alias_lookup[hl] = h

        if len(expanded_tables) == 1:
            base_tid = "primary"
        elif sheet_name:
            safe_sh = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in str(sheet_name)).strip("_") or f"sheet_{idx + 1}"
            base_tid = safe_sh
        else:
            base_tid = f"table_{idx + 1}"
        cnt = used_table_ids.get(base_tid, 0) + 1
        used_table_ids[base_tid] = cnt
        table_id = base_tid if cnt == 1 else f"{base_tid}_{cnt}"

        input_specs.append(
            {
                "table_id": table_id,
                "path": str(tp),
                "sheet": sheet_name,
                "sqlite_table": None,
                "delimiter": None,
                "encoding": None,
            }
        )

    # Apply target_units_override if matching columns/metrics appeared after table inspection.
    for k, u in meta["target_units_override"].items():
        if k in metrics:
            metrics[k]["target_unit"] = u
        elif k in columns:
            columns[k]["target_unit"] = u

    # Apply global defaults to columns that still have defaults.
    for cspec in columns.values():
        if meta["strip_footnote_markers"] and not cspec.get("strip_footnote_markers"):
            cspec["strip_footnote_markers"] = True
        if meta["date_format"] and not cspec.get("date_format") and cspec["dtype"] in ("date", "datetime"):
            cspec["date_format"] = meta["date_format"]
        if meta["decimal_mark"] != "." and cspec.get("decimal_mark", ".") == ".":
            cspec["decimal_mark"] = meta["decimal_mark"]

    sentinels_cfg = json.loads(json.dumps(DEFAULT_GLOBAL_SENTINELS))
    sentinels_cfg["numeric_sentinels"] = list(meta["numeric_sentinels"])

    dedup_cfg = dict(meta["deduplication"])
    dedup_cfg["primary_key"] = list(meta["primary_key"])
    dedup_cfg["unique_pk_required"] = bool(meta["unique_pk_required"])
    dedup_cfg["on_conflict"] = (
        "flag_and_isolate"
        if (meta["unique_pk_required"] and meta["on_conflict"] == "keep_all_flagged")
        else meta["on_conflict"]
    )

    rules: Dict[str, Any] = {
        "schema_version": "sdc-cleaning-rules/v1",
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "compiled_at_utc": _utc_now(),
        "case_id": manifest.get("contract", {}).get("case_id", "standalone_case"),
        "source_rule_files": provenance_files,
        "compiler_warnings": compiler_warnings,
        "guardrails": {
            "data_granularity": meta["data_granularity"],
            "allow_imputation": False,
            "workorder_authorized_imputation": False,
            "imputation_justification": None,
            "allow_population_inference": False if meta["data_granularity"] == "published_aggregate_table" else True,
            "advisory_statistical_outliers": True,
            "advisory_min_group_n": 6,
            "preserve_raw_provenance": True,
        },
        "inputs": input_specs,
        "io_options": {
            "repair_mojibake": bool(meta["repair_mojibake"]),
            "skip_preamble": bool(meta["skip_preamble"]),
            "detect_footers": bool(meta["detect_footers"]),
            "quarantine_ragged_overflow": False,
            "output_filename": str(meta["output_filename"]),
            "output_schema_mode": str(meta["output_schema_mode"]),
        },
        "layout": meta["layout"] or "wide",
        "long_schema": {
            "metric_column": meta["metric_column"],
            "value_column": meta["value_column"],
            "unit_column": meta["unit_column"],
        },
        "sentinels": sentinels_cfg,
        "columns": columns,
        "metrics": metrics,
        "custom_unit_factors": meta["custom_unit_factors"],
        "composite_splits": meta["composite_splits"],
        "cross_checks": meta["cross_checks"],
        "deduplication": dedup_cfg,
    }
    return rules


def validate_rules(rules: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a cleaning_rules.json object; return blocking errors and advisory warnings."""
    errors: List[str] = []
    warnings: List[str] = []

    if not isinstance(rules, dict):
        return {"valid": False, "errors": ["Rules document must be a JSON object."], "warnings": []}

    inputs = rules.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        errors.append("`inputs` must be a non-empty list of table specifications.")
    else:
        for item in inputs:
            p = Path(str(item.get("path", "")))
            if not p.exists():
                errors.append(f"Input table path does not exist: {p}")

    guard = rules.get("guardrails", {})
    if guard.get("allow_imputation") is True:
        if not guard.get("workorder_authorized_imputation") or not guard.get("imputation_justification"):
            errors.append(
                "GUARDRAIL VIOLATION: `allow_imputation: true` is forbidden unless `workorder_authorized_imputation: true` "
                "and explicit `imputation_justification` citing the workorder are provided."
            )
    if guard.get("data_granularity") == "published_aggregate_table" and guard.get("allow_population_inference") is True:
        errors.append(
            "GUARDRAIL VIOLATION: `allow_population_inference: true` is incompatible with `published_aggregate_table`."
        )

    io_opt = rules.get("io_options", {})
    if io_opt.get("output_schema_mode") not in VALID_OUTPUT_SCHEMA_MODES:
        errors.append(f"Invalid `io_options.output_schema_mode`: {io_opt.get('output_schema_mode')}")

    columns = rules.get("columns", {})
    if not isinstance(columns, dict):
        errors.append("`columns` must be a dict mapping canonical column names to specs.")
    else:
        for cname, cspec in columns.items():
            dt = cspec.get("dtype", "string")
            if dt not in VALID_DTYPES:
                errors.append(f"Column '{cname}' has unsupported dtype '{dt}'.")
            mn, mx = cspec.get("min_value"), cspec.get("max_value")
            if mn is not None and mx is not None and float(mn) > float(mx):
                errors.append(f"Column '{cname}' has min_value ({mn}) > max_value ({mx}).")
            if cspec.get("on_qc_fail", "flag_only") not in VALID_QC_ACTIONS:
                errors.append(f"Column '{cname}' has invalid on_qc_fail: {cspec.get('on_qc_fail')}")
            if cspec.get("on_invalid", "null_and_flag") not in VALID_INVALID_ACTIONS:
                errors.append(f"Column '{cname}' has invalid on_invalid: {cspec.get('on_invalid')}")
            if cspec.get("imputation_policy", "forbid") != "forbid" and not guard.get("allow_imputation"):
                errors.append(f"Column '{cname}' requests imputation while global allow_imputation is false.")

    metrics = rules.get("metrics", {})
    long_schema = rules.get("long_schema", {})
    if metrics:
        if not long_schema.get("metric_column") or not long_schema.get("value_column"):
            errors.append("Per-metric rules are present, so `long_schema.metric_column` and `long_schema.value_column` must be set.")
        for mname, mspec in metrics.items():
            mn, mx = mspec.get("min_value"), mspec.get("max_value")
            if mn is not None and mx is not None and float(mn) > float(mx):
                errors.append(f"Metric '{mname}' has min_value ({mn}) > max_value ({mx}).")
            if mspec.get("on_qc_fail", "flag_only") not in VALID_QC_ACTIONS:
                errors.append(f"Metric '{mname}' has invalid on_qc_fail: {mspec.get('on_qc_fail')}")

    dedup = rules.get("deduplication", {})
    if dedup.get("on_conflict", "keep_all_flagged") not in VALID_CONFLICT_POLICIES:
        errors.append(f"Invalid deduplication.on_conflict: {dedup.get('on_conflict')}")
    pk = dedup.get("primary_key", [])
    if not pk:
        warnings.append("No `deduplication.primary_key` defined; only exact duplicate detection will run.")
    elif isinstance(columns, dict) and columns:
        for kcol in pk:
            if kcol not in columns:
                warnings.append(f"Primary key column '{kcol}' is not listed in `columns` (ensure header mapping matches).")

    # Strictly validate composite_splits so misnamed keys are never silently skipped at runtime.
    known_split_keys = {"source_column", "column", "source", "input_column", "primary_target", "secondary_target", "target_columns", "targets", "pattern", "id", "description"}
    for idx, raw_sp in enumerate(rules.get("composite_splits") or [], start=1):
        if not isinstance(raw_sp, dict):
            errors.append(f"composite_splits[{idx}] must be a JSON object.")
            continue
        sp = normalize_composite_split(raw_sp)
        unknown_k = set(raw_sp.keys()) - known_split_keys
        if unknown_k:
            warnings.append(f"composite_splits[{idx}] contains unrecognized key(s): {sorted(unknown_k)}")
        if not sp.get("source_column"):
            errors.append(f"composite_splits[{idx}] missing required `source_column`.")
        if not sp.get("primary_target") or not sp.get("secondary_target"):
            errors.append(f"composite_splits[{idx}] must specify `primary_target` & `secondary_target` (or 2-element `target_columns`).")
        pat_raw = str(raw_sp.get("pattern", "pm")).strip().lower()
        if pat_raw not in COMPOSITE_PATTERN_ALIASES:
            errors.append(
                f"composite_splits[{idx}] has unsupported pattern '{raw_sp.get('pattern')}'; "
                f"supported: {sorted(set(COMPOSITE_PATTERN_ALIASES.values()))} (or aliases {sorted(COMPOSITE_PATTERN_ALIASES.keys())})."
            )

    # Strictly validate cross_checks so invalid schemas are never silently skipped at runtime.
    known_chk_keys = {"id", "type", "left", "right", "op", "columns", "part", "whole", "target", "tolerance", "description"}
    for idx, raw_chk in enumerate(rules.get("cross_checks") or [], start=1):
        if not isinstance(raw_chk, dict):
            errors.append(f"cross_checks[{idx}] must be a JSON object.")
            continue
        chk = normalize_cross_check(raw_chk)
        unknown_k = set(raw_chk.keys()) - known_chk_keys
        if unknown_k:
            warnings.append(f"cross_checks[{idx}] contains unrecognized key(s): {sorted(unknown_k)}")
        ctype = chk.get("type")
        if ctype not in ("order", "subset_count", "sum_check"):
            errors.append(
                f"cross_checks[{idx}] has unsupported type '{raw_chk.get('type')}'; "
                "supported: 'order', 'subset_count', 'sum_check'."
            )
            continue
        if ctype == "order":
            has_pair = bool(chk.get("left") and chk.get("right"))
            has_chain = isinstance(chk.get("columns"), list) and len(chk["columns"]) >= 2
            if not (has_pair or has_chain):
                errors.append(f"cross_checks[{idx}] (type='order') requires (`left` & `right`) or `columns` with >= 2 column names.")
            if chk.get("op", "<=") not in ("<=", "<"):
                errors.append(f"cross_checks[{idx}] (type='order') has unsupported op '{chk.get('op')}' (use '<=' or '<').")
        elif ctype == "subset_count":
            if not chk.get("part") or not chk.get("whole"):
                errors.append(f"cross_checks[{idx}] (type='subset_count') requires `part` and `whole`.")
        elif ctype == "sum_check":
            if not isinstance(chk.get("columns"), list) or len(chk["columns"]) < 1:
                errors.append(f"cross_checks[{idx}] (type='sum_check') requires non-empty `columns` list.")

    for cw in rules.get("compiler_warnings") or []:
        warnings.append(str(cw))

    return {"valid": len(errors) == 0, "errors": errors, "warnings": warnings}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 1: Compile or validate declarative cleaning_rules.json.")
    parser.add_argument("--manifest", default=None, help="Path to Stage 0 case_manifest.json.")
    parser.add_argument("--input-table", action="append", default=None, help="Explicit input data table path (repeatable).")
    parser.add_argument("--dictionary", action="append", default=None, help="Explicit data dictionary path (repeatable).")
    parser.add_argument("--qc-rules", action="append", default=None, help="Explicit per-metric unit/QC rules path (repeatable).")
    parser.add_argument("--workorder", action="append", default=None, help="Explicit cleaning workorder path (repeatable).")
    parser.add_argument("--out", default=None, help="Output path for compiled cleaning_rules.json.")
    parser.add_argument("--validate", default=None, help="Validate an existing cleaning_rules.json and exit 0/2.")
    args = parser.parse_args(argv)

    if args.validate:
        rules = read_yaml_or_json(Path(args.validate))
        report = validate_rules(rules)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["valid"] else 2

    if not args.out:
        parser.error("--out is required unless --validate is used.")

    rules = compile_rules(
        manifest_path=Path(args.manifest) if args.manifest else None,
        input_tables=[Path(x) for x in args.input_table] if args.input_table else None,
        dictionary_paths=[Path(x) for x in args.dictionary] if args.dictionary else None,
        qc_rule_paths=[Path(x) for x in args.qc_rules] if args.qc_rules else None,
        workorder_paths=[Path(x) for x in args.workorder] if args.workorder else None,
    )
    out_path = Path(args.out)
    write_json_utf8(out_path, rules)
    val = validate_rules(rules)
    print(
        json.dumps(
            {
                "status": "ok" if val["valid"] else "invalid",
                "rules_path": str(out_path),
                "columns_count": len(rules["columns"]),
                "metrics_count": len(rules["metrics"]),
                "primary_key": rules["deduplication"]["primary_key"],
                "validation": val,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if val["valid"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
