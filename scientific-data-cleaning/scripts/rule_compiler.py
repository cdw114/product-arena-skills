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
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from __init__ import SKILL_NAME, SKILL_VERSION
from case_discovery import classify_sqlite_table_role, classify_xlsx_sheet_role
from encoding_io import list_sqlite_tables, list_xlsx_sheets, load_table, read_yaml_or_json, write_json_utf8
from units import TEMPERATURE_UNITS, canonicalize_unit, get_unit_dimension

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
            "suspected_sentinels": [],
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
    # Recurse into common nested containers (e.g. /input/material.json or /input/artifacts/cleaning-workorder.json).
    for nested_key in ("workorder", "work_order", "cleaning_workorder", "cleaning_rules", "cleaning_spec", "rules", "constraints"):
        nested = obj.get(nested_key)
        if isinstance(nested, dict):
            _ingest_workorder_obj(nested, meta, columns, metrics)
    for dict_key in ("dictionary", "data_dictionary"):
        if isinstance(obj.get(dict_key), (dict, list)):
            _ingest_dictionary_obj({"columns": obj[dict_key]} if isinstance(obj[dict_key], list) else obj[dict_key], columns, meta)
    for qc_key in ("qc_rules", "metric_rules", "per_metric_rules", "unit_rules"):
        if isinstance(obj.get(qc_key), (dict, list)):
            _ingest_qc_rules_obj({"metrics": obj[qc_key]} if isinstance(obj[qc_key], list) else obj[qc_key], metrics, columns, meta)

    for pk_key in ("primary_key", "primary_keys", "dedup_key", "unique_key"):
        if obj.get(pk_key):
            meta["primary_key"] = [str(x) for x in _as_list(obj[pk_key])]
    for out_fn_key in ("output_filename", "cleaned_filename", "cleaned_table_filename"):
        if obj.get(out_fn_key):
            meta["output_filename"] = str(obj[out_fn_key])
            break
    for key in (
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
        if "drop_exact_duplicates" in obj["deduplication"]:
            meta["_explicit_drop_exact_dups"] = True
        meta["deduplication"].update(obj["deduplication"])
    if obj.get("drop_exact_duplicates") is not None:
        meta["_explicit_drop_exact_dups"] = True
        meta["deduplication"]["drop_exact_duplicates"] = bool(obj["drop_exact_duplicates"])
    if obj.get("keyless_duplicate_policy") is not None:
        meta["deduplication"]["keyless_duplicate_policy"] = str(obj["keyless_duplicate_policy"])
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


_MD_RANGE_BRACKET_RE = re.compile(
    r"[\[\(]\s*([-+]?\d+(?:\.\d+)?)\s*[,;~–-]\s*([-+]?\d+(?:\.\d+)?)\s*[\]\)]"
)
_MD_RANGE_DASH_RE = re.compile(
    r"^\s*([-+]?\d+(?:\.\d+)?)\s*(?:\.\.|~|–|—|to|-)\s*([-+]?\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)
_MD_GE_RE = re.compile(r"(?:>=|≥|>)\s*([-+]?\d+(?:\.\d+)?)")
_MD_LE_RE = re.compile(r"(?:<=|≤|<)\s*([-+]?\d+(?:\.\d+)?)")


def _parse_range_text(val: str) -> Tuple[Optional[float], Optional[float]]:
    s = str(val or "").strip().strip("`")
    if not s:
        return None, None
    m = _MD_RANGE_BRACKET_RE.search(s)
    if m:
        return _maybe_float(m.group(1)), _maybe_float(m.group(2))
    m2 = _MD_RANGE_DASH_RE.match(s)
    if m2:
        return _maybe_float(m2.group(1)), _maybe_float(m2.group(2))
    mn, mx = None, None
    m_ge = _MD_GE_RE.search(s)
    if m_ge:
        mn = _maybe_float(m_ge.group(1))
    m_le = _MD_LE_RE.search(s)
    if m_le:
        mx = _maybe_float(m_le.group(1))
    return mn, mx


def _ingest_markdown_dictionary(md_text: str, columns: Dict[str, Dict[str, Any]], meta: Dict[str, Any]) -> int:
    """Extract column dictionary specs from GFM Markdown tables."""
    lines = md_text.splitlines()
    parsed = 0
    i = 0
    while i < len(lines) - 1:
        line = lines[i].strip()
        next_line = lines[i + 1].strip()
        if line.startswith("|") and "|" in line[1:] and re.match(r"^\|?[\s:\-|]+\|?$", next_line) and "---" in next_line:
            raw_hdrs = [c.strip().strip("`*").strip() for c in line.strip("|").split("|")]
            hdr_low = [h.lower() for h in raw_hdrs]
            col_key_aliases = {
                "column", "column_name", "canonical_name", "field", "field_name",
                "col_name", "variable", "name", "列名", "字段", "字段名", "变量",
            }
            meta_key_aliases = {
                "dtype", "type", "data_type", "unit", "target_unit", "canonical_unit",
                "min", "max", "min_value", "max_value", "range", "bounds", "aliases",
                "sentinels", "missing_codes", "pk", "primary_key", "is_pk", "role",
                "description", "meaning", "类型", "单位", "值域", "范围", "别名", "哨兵", "主键", "说明",
            }
            if (set(hdr_low) & col_key_aliases) and (set(hdr_low) & meta_key_aliases):
                hdr_map = {
                    "列名": "column_name",
                    "字段": "column_name",
                    "字段名": "column_name",
                    "变量": "column_name",
                    "类型": "dtype",
                    "单位": "target_unit",
                    "值域": "range",
                    "范围": "range",
                    "别名": "aliases",
                    "哨兵": "sentinels",
                    "主键": "is_pk",
                    "说明": "description",
                }
                norm_hdrs = [hdr_map.get(h, h) for h in hdr_low]
                j = i + 2
                records: List[Dict[str, Any]] = []
                while j < len(lines):
                    row_l = lines[j].strip()
                    if not row_l.startswith("|"):
                        break
                    cells = [c.strip().strip("`").strip() for c in row_l.strip("|").split("|")]
                    if len(cells) < len(norm_hdrs):
                        cells.extend([""] * (len(norm_hdrs) - len(cells)))
                    rec: Dict[str, Any] = {}
                    for hk, cv in zip(norm_hdrs, cells):
                        if cv and cv not in ("-", "—", "n/a", "N/A"):
                            rec[hk] = cv
                    if rec.get("range") or rec.get("bounds"):
                        mn, mx = _parse_range_text(str(rec.get("range") or rec.get("bounds")))
                        if mn is not None and "min_value" not in rec and "min" not in rec:
                            rec["min_value"] = mn
                        if mx is not None and "max_value" not in rec and "max" not in rec:
                            rec["max_value"] = mx
                    if rec:
                        records.append(rec)
                    j += 1
                parsed += _ingest_dictionary_obj(records, columns, meta)
                i = j
                continue
        i += 1
    return parsed


# --- Smart rule inference helpers (used by auto-clean and compile-rules --smart-infer) ---

_STRONG_ID_COL_RE = re.compile(
    r"(?:^|[_\-\s])(id|uid|uuid|pk|sample_id|study_id|station_id|record_id|row_id|patient_id|"
    r"subject_id|specimen_id|batch_id|run_id|trial_id|case_id|sample_no|record_no|serial_no|"
    r"编号|样品编号|样本编号|序号|流水号)$",
    re.IGNORECASE,
)
_CATEGORY_OR_ID_COL_RE = re.compile(
    r"(?:^|[_\-\s])(id|uid|uuid|code|zip|postal|species|class|variety|cultivar|label|target_class|"
    r"category|group|arm|cohort|batch|site|station|study|author|journal|region|country|sex|gender|"
    r"status|grade|stage|type|name|unit|units|metric|analyte|parameter|notes?|comment|"
    r"编号|物种|类别|品种|分组|批次|单位|指标|备注)$",
    re.IGNORECASE,
)
_NEGATIVE_ALLOWED_COL_RE = re.compile(
    r"(?:^|[_\-\s])(temp|temperature|celsius|fahrenheit|deg_?c|deg_?f|potential|overpotential|"
    r"voltage|volt|mv|current|current_density|delta|diff|difference|change|shift|log|log10|ln|"
    r"zscore|z_score|residual|bias|error|err|lat|latitude|lon|longitude|coord|elevation|altitude|"
    r"depth_signed|enthalpy|entropy|gibbs|energy_change|charge|spin|skew|corr|correlation|coef|"
    r"slope|beta|effect|score|index|profit|return|growth|rate_of_change|balance|net_|"
    r"温度|电势|电位|电压|电流|差值|变化|增量|残差|误差|坐标|纬度|经度|海拔|焓|熵|电荷|增长率)(?:$|[_\-\s\d\(])",
    re.IGNORECASE,
)
_PERCENT_COL_RE = re.compile(
    r"(?:\(\s*%\s*\)|\[\s*%\s*\]|(?:^|[_\-\s])(percent|percentage|pct|purity|recovery|yield|"
    r"humidity|efficiency|accuracy|mortality|prevalence|rate_pct|alcohol|百分比|占比|纯度|回收率|收率|准确率|湿度)(?:$|[_\-\s\d\(]))",
    re.IGNORECASE,
)
_NON_NEG_PHYSICAL_COL_RE = re.compile(
    r"(?:^|[_\-\s])(mass|weight|cement|slag|blast_furnace_slag|fly_ash|ash|water|superplasticizer|"
    r"coarse_aggregate|fine_aggregate|aggregate|dosage|dose|conc|concentration|strength|"
    r"compressive_strength|tensile_strength|modulus|density|viscosity|pressure|mpa|kpa|"
    r"length|width|height|area|volume|diameter|radius|thickness|sepal|petal|age|duration|"
    r"days?|count|sample_size|n_total|n_sub|malic|alcalinity|alkalinity|magnesium|"
    r"phenols?|flavanoids?|flavonoids?|proanthocyanins?|color_intensity|hue|proline|od280|"
    r"absorbance|flux|luminosity|intensity|wavelength|frequency|bandwidth|distance|"
    r"浓度|质量|重量|强度|抗压强度|密度|粘度|长度|宽度|高度|面积|体积|直径|半径|厚度|龄期|天数|数量|样本量)(?:$|[_\-\s\d\(])",
    re.IGNORECASE,
)
_PH_COL_RE = re.compile(r"(?:^|[_\-\s])ph(?:$|[_\-\s\(])", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?)?$")
_HEADER_UNIT_PAREN_RE = re.compile(r"[\(\[]([^\)\]]{1,32})[\)\]]\s*$")
_NUM_EXTRACT_RE = re.compile(r"^[<>≤≥]?\s*([-+]?\d+(?:[.,·]\d+)?(?:[eE][-+]?\d+)?)")
_CANDIDATE_SENTINEL_HIGH: Set[float] = {
    -99999.0, -9999.0, -9999.9, -999.0, -999.9, -8888.0, -888.0,
    9999.0, 99999.0, 8888.0, 88888.0,
}
_CANDIDATE_SENTINEL_CAUTIOUS: Set[float] = {-99.0, 999.0}


def _normalize_header_unit_token(raw_u: str) -> Optional[str]:
    s = str(raw_u or "").strip()
    if not s:
        return None
    low = s.lower()
    if re.search(r"kg\s*(?:in\s+a\s+|per\s+|/\s*)m\^?3", low):
        return "kg/m^3"
    if low in ("day", "days", "d", "天"):
        return "d"
    if low in ("hour", "hours", "hr", "hrs"):
        return "h"
    if low in ("minute", "minutes", "min", "mins"):
        return "min"
    if low in ("second", "seconds", "sec", "secs"):
        return "s"
    if low in ("percent", "pct", "%", "vol%", "abv"):
        return "%"
    if low in ("celsius", "degc", "deg c", "°c", "℃"):
        return "°C"
    canon = str(canonicalize_unit(s).get("canonical") or "")
    if canon and (get_unit_dimension(canon) is not None or canon in TEMPERATURE_UNITS):
        return canon
    return None


def _infer_unit_from_header(header: str) -> Optional[str]:
    m = _HEADER_UNIT_PAREN_RE.search(header.strip())
    if m:
        u = _normalize_header_unit_token(m.group(1))
        if u:
            return u
    low = header.strip().lower()
    suffix_map = [
        ("_mpa", "MPa"),
        ("_kpa", "kPa"),
        ("_gpa", "GPa"),
        ("_kg_m3", "kg/m^3"),
        ("_mg_l", "mg/L"),
        ("_ug_l", "μg/L"),
        ("_ng_ml", "ng/mL"),
        ("_g_l", "g/L"),
        ("_mmol_l", "mmol/L"),
        ("_umol_l", "μmol/L"),
        ("_cm", "cm"),
        ("_mm", "mm"),
        ("_um", "μm"),
        ("_nm", "nm"),
        ("_kg", "kg"),
        ("_mg", "mg"),
        ("_pct", "%"),
        ("_percent", "%"),
        ("_days", "d"),
        ("_day", "d"),
        ("_degc", "°C"),
        ("_celsius", "°C"),
    ]
    for suf, unit_val in suffix_map:
        if low.endswith(suf):
            return unit_val
    return None


def _try_parse_sample_float(val: str) -> Tuple[Optional[float], bool]:
    """Return (float_value_or_None, is_integer_like) for smart dtype/sentinel profiling."""
    s = str(val or "").strip()
    if not s:
        return None, False
    # Normalize unicode minus, middle-dot decimal, fullwidth digits.
    s = s.replace("\u2212", "-").replace("\u2013", "-")
    s = re.sub(r"(?<=\d)\u00b7(?=\d)", ".", s)
    # Remove thousands commas when unambiguous (e.g. 1,234.5)
    if re.match(r"^[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$", s):
        s = s.replace(",", "")
    try:
        fv = float(s)
        is_int = bool(re.match(r"^[-+]?\d+$", s))
        return fv, is_int
    except ValueError:
        pass
    # Also allow numeric with trailing known unit (e.g. '12.5 mg/L', '35 MPa') or leading '<'
    m = _NUM_EXTRACT_RE.match(s)
    if m:
        rest = s[m.end():].strip().rstrip("*†‡")
        if not rest or _normalize_header_unit_token(rest) is not None:
            num_tok = m.group(1).replace("·", ".")
            if "," in num_tok and "." not in num_tok:
                num_tok = num_tok.replace(",", ".")
            try:
                fv = float(num_tok)
                is_int = ("." not in num_tok and "e" not in num_tok.lower())
                return fv, is_int
            except ValueError:
                pass
    return None, False


def _detect_distribution_confirmed_sentinels(nums: List[float], already_declared: Set[float]) -> List[Dict[str, Any]]:
    """Detect undeclared numeric sentinels (e.g. -999, 9999) ONLY when strongly separated from core distribution."""
    if len(nums) < 6:
        return []
    distinct_present = set(nums)
    candidates = [
        c for c in sorted(_CANDIDATE_SENTINEL_HIGH | _CANDIDATE_SENTINEL_CAUTIOUS)
        if c in distinct_present and c not in already_declared
    ]
    if not candidates:
        return []

    found: List[Dict[str, Any]] = []
    n_total = len(nums)
    for cand in candidates:
        cand_cnt = sum(1 for x in nums if x == cand)
        if cand_cnt == 0 or (cand_cnt / n_total) >= 0.5:
            continue
        core = sorted(x for x in nums if x != cand)
        if len(core) < 5:
            continue
        c_min, c_max = core[0], core[-1]
        # Never flag a value inside the observed core range (e.g. Proline=999 in [278, 1680]).
        if c_min <= cand <= c_max:
            continue
        p01 = core[max(0, int(len(core) * 0.01))]
        p99 = core[min(len(core) - 1, int(len(core) * 0.99))]
        robust_span = max(p99 - p01, 1e-9)
        q1 = core[len(core) // 4]
        med = statistics.median(core)
        q3 = core[(3 * len(core)) // 4]
        iqr = max(q3 - q1, 0.0)
        mad = statistics.median(abs(x - med) for x in core)
        scale = max(iqr, mad, 1.0)
        gap = (c_min - cand) if cand < c_min else (cand - c_max)

        if cand in _CANDIDATE_SENTINEL_CAUTIOUS:
            min_gap = max(3.0 * robust_span, 10.0 * scale)
        else:
            min_gap = max(0.5 * robust_span, 5.0 * scale)

        if gap > min_gap:
            found.append(
                {
                    "value": int(cand) if cand == int(cand) else cand,
                    "count": cand_cnt,
                    "core_min": round(c_min, 6),
                    "core_max": round(c_max, 6),
                    "core_median": round(med, 6),
                    "gap_from_core": round(gap, 6),
                    "rationale": (
                        f"Undeclared sentinel candidate {cand:g} ({cand_cnt} row(s)) lies far outside core "
                        f"[{c_min:g}, {c_max:g}] (gap={gap:.3g} > threshold={min_gap:.3g}); preserved for review."
                    ),
                }
            )
    return found


def _apply_smart_inference(
    rules: Dict[str, Any],
    manifest: Dict[str, Any],
    *,
    explicit_dtype_cols: Set[str],
    explicit_drop_exact_dups: bool,
    drop_keyless_duplicates: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Conservative, transparent rule inference for auto-clean and --smart-infer."""
    audit: List[Dict[str, Any]] = []
    columns = rules.get("columns", {})
    long_schema = rules.get("long_schema", {})
    is_long_layout = rules.get("layout") == "long_per_metric"
    long_val_col = long_schema.get("value_column") if is_long_layout else None
    long_metric_col = long_schema.get("metric_column") if is_long_layout else None
    long_unit_col = long_schema.get("unit_column") if is_long_layout else None

    # Build alias -> canonical lookup.
    alias_to_canon: Dict[str, str] = {}
    for cname, cspec in columns.items():
        alias_to_canon[cname.strip().lower()] = cname
        for a in cspec.get("aliases", []):
            alias_to_canon[str(a).strip().lower()] = cname

    # Collect raw sample values & SQLite schema hints across inputs.
    col_samples: Dict[str, List[str]] = {c: [] for c in columns}
    sqlite_decl_types: Dict[str, str] = {}
    missing_tokens_low = {
        tok.strip().lower()
        for grp in ("not_detected", "below_lod_tokens", "missing_explicit", "excel_errors")
        for tok in rules.get("sentinels", {}).get(grp, [])
    }
    declared_global_nums: Set[float] = set()
    for tok in rules.get("sentinels", {}).get("numeric_sentinels", []):
        fv = _maybe_float(tok)
        if fv is not None:
            declared_global_nums.add(fv)

    for inp in rules.get("inputs", []):
        tp = Path(str(inp["path"]))
        if not tp.exists():
            continue
        try:
            tbl = load_table(
                tp,
                sheet=inp.get("sheet"),
                sqlite_table=inp.get("sqlite_table"),
                delimiter=inp.get("delimiter"),
                encoding=inp.get("encoding"),
            )
        except Exception:
            continue
        for scol in tbl.get("encoding_info", {}).get("sqlite_schema", []):
            cname = alias_to_canon.get(str(scol["name"]).strip().lower(), str(scol["name"]))
            if scol.get("type"):
                sqlite_decl_types[cname] = str(scol["type"]).upper()
        for r in tbl["rows"]:
            for h, v in r["cells"].items():
                cname = alias_to_canon.get(h.strip().lower(), h)
                if cname in col_samples:
                    col_samples[cname].append(str(v))

    # 1. Dtype, unit, physically safe range, and distribution-confirmed suspected sentinel inference.
    for cname, cspec in columns.items():
        raw_vals = col_samples.get(cname, [])
        non_empty = [v.strip() for v in raw_vals if v.strip() != ""]
        non_missing = [v for v in non_empty if v.lower() not in missing_tokens_low]

        # 1a. Dtype inference when not explicitly set by dictionary/workorder.
        if cname not in explicit_dtype_cols and cname not in (long_metric_col, long_unit_col):
            has_leading_zero_id = any(re.match(r"^0\d{2,}$", v) for v in non_missing)
            if _STRONG_ID_COL_RE.search(cname) or has_leading_zero_id:
                cspec["dtype"] = "id"
                audit.append({"column": cname, "field": "dtype", "value": "id", "source": "inferred_id_protection"})
            elif _CATEGORY_OR_ID_COL_RE.search(cname):
                pass
            elif non_missing:
                date_hits = sum(1 for v in non_missing if _ISO_DATE_RE.match(v))
                if date_hits / len(non_missing) >= 0.85:
                    cspec["dtype"] = "date"
                    audit.append({"column": cname, "field": "dtype", "value": "date", "source": "inferred_from_values"})
                else:
                    parsed_nums: List[float] = []
                    int_hits = 0
                    for v in non_missing:
                        fv, is_int = _try_parse_sample_float(v)
                        if fv is not None:
                            parsed_nums.append(fv)
                            if is_int:
                                int_hits += 1
                    decl_t = sqlite_decl_types.get(cname, "")
                    sql_num_hint = any(tok in decl_t for tok in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC"))
                    num_ratio = len(parsed_nums) / len(non_missing)
                    if num_ratio >= 0.80 or (sql_num_hint and num_ratio >= 0.60):
                        if int_hits == len(parsed_nums) and "REAL" not in decl_t and "FLOA" not in decl_t:
                            inferred_dt = "integer"
                        else:
                            inferred_dt = "decimal"
                        cspec["dtype"] = inferred_dt
                        audit.append(
                            {
                                "column": cname,
                                "field": "dtype",
                                "value": inferred_dt,
                                "source": "inferred_from_values_and_schema",
                                "numeric_ratio": round(num_ratio, 4),
                            }
                        )

        is_num_col = cspec.get("dtype") in ("integer", "float", "decimal", "number")
        if not is_num_col or cname == long_val_col:
            continue

        # 1b. Primary unit inference from column header when unset.
        if not cspec.get("target_unit") and not cspec.get("unit_column"):
            inferred_u = _infer_unit_from_header(cname)
            if inferred_u:
                cspec["target_unit"] = inferred_u
                audit.append(
                    {
                        "column": cname,
                        "field": "target_unit",
                        "value": inferred_u,
                        "source": "inferred_from_column_header",
                    }
                )

        # Collect plain numeric distribution (excluding unscaled embedded-unit strings like '42000 kPa'
        # or censored '<0.5') for distribution-confirmed sentinel verification.
        col_nums: List[float] = []
        for v in non_missing:
            vs = v.strip().replace("\u2212", "-").replace("\u2013", "-")
            vs = re.sub(r"(?<=\d)\u00b7(?=\d)", ".", vs)
            if re.match(r"^[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$", vs):
                vs = vs.replace(",", "")
            try:
                col_nums.append(float(vs))
            except ValueError:
                pass

        # 1c. Physically safe valid range inference (strictly advisory flag_only, NEVER negative-allowed cols!).
        if cspec.get("min_value") is None and cspec.get("max_value") is None:
            if not _NEGATIVE_ALLOWED_COL_RE.search(cname):
                if _PH_COL_RE.search(cname):
                    cspec["min_value"] = 0.0
                    cspec["max_value"] = 14.0
                    cspec["on_qc_fail"] = "flag_only"
                    audit.append(
                        {"column": cname, "field": "bounds", "value": [0.0, 14.0], "on_qc_fail": "flag_only", "source": "inferred_physical_pH"}
                    )
                elif _PERCENT_COL_RE.search(cname) and not re.search(r"(?:change|growth|delta|diff|return|error|bias)", cname, re.IGNORECASE):
                    cspec["min_value"] = 0.0
                    cspec["max_value"] = 100.0
                    cspec["on_qc_fail"] = "flag_only"
                    audit.append(
                        {"column": cname, "field": "bounds", "value": [0.0, 100.0], "on_qc_fail": "flag_only", "source": "inferred_percentage_range"}
                    )
                elif _NON_NEG_PHYSICAL_COL_RE.search(cname):
                    cspec["min_value"] = 0.0
                    cspec["non_negative"] = True
                    cspec["on_qc_fail"] = "flag_only"
                    audit.append(
                        {"column": cname, "field": "bounds", "value": [0.0, None], "on_qc_fail": "flag_only", "source": "inferred_non_negative_physical"}
                    )

        # 1d. Distribution-confirmed suspected sentinel detection (preserved for review, NEVER blindly deleted!).
        col_declared_nums = set(declared_global_nums)
        for tok in cspec.get("sentinels", []):
            fv = _maybe_float(tok)
            if fv is not None:
                col_declared_nums.add(fv)
        suspected = _detect_distribution_confirmed_sentinels(col_nums, col_declared_nums)
        if suspected:
            cspec["suspected_sentinels"] = [item["value"] for item in suspected]
            for item in suspected:
                audit.append(
                    {
                        "column": cname,
                        "field": "suspected_sentinels",
                        "value": item["value"],
                        "count": item["count"],
                        "core_range": [item["core_min"], item["core_max"]],
                        "action": "flag_for_review_preserve_value",
                        "source": "distribution_deviation_confirmed",
                    }
                )

    # 2. Keyless duplicate-row sensitivity retention policy (protects Iris 150 / Concrete 1030 replicate rows).
    dedup = rules.setdefault("deduplication", {})
    pk_cols = dedup.get("primary_key", [])
    has_id_col = any(
        (cspec.get("dtype") == "id") or (_STRONG_ID_COL_RE.search(cname) is not None)
        for cname, cspec in columns.items()
    )
    if drop_keyless_duplicates is True:
        dedup["drop_exact_duplicates"] = True
        dedup["keyless_duplicate_policy"] = "drop"
    elif drop_keyless_duplicates is False:
        dedup["drop_exact_duplicates"] = False
        dedup["keyless_duplicate_policy"] = "flag_and_preserve_with_sensitivity"
        audit.append(
            {
                "column": "*",
                "field": "deduplication.keyless_duplicate_policy",
                "value": "flag_and_preserve_with_sensitivity",
                "source": "explicit_preserve_keyless_duplicates",
            }
        )
    elif not pk_cols and not has_id_col and not explicit_drop_exact_dups:
        dedup["drop_exact_duplicates"] = False
        dedup["keyless_duplicate_policy"] = "flag_and_preserve_with_sensitivity"
        audit.append(
            {
                "column": "*",
                "field": "deduplication.keyless_duplicate_policy",
                "value": "flag_and_preserve_with_sensitivity",
                "source": "inferred_keyless_table_no_id_column",
                "rationale": (
                    "No primary_key or identifier column found; preserving exact duplicate rows with explicit audit flags "
                    "and before/after sensitivity comparison so genuine replicate/biological observations (e.g. Iris/Concrete) "
                    "are not silently destroyed."
                ),
            }
        )
    else:
        dedup.setdefault("keyless_duplicate_policy", "drop")

    return audit


def compile_rules(
    manifest_path: Optional[Path] = None,
    input_tables: Optional[List[Path]] = None,
    dictionary_paths: Optional[List[Path]] = None,
    qc_rule_paths: Optional[List[Path]] = None,
    workorder_paths: Optional[List[Path]] = None,
    *,
    smart_infer: bool = False,
    primary_table: Optional[str] = None,
    drop_keyless_duplicates: Optional[bool] = None,
) -> Dict[str, Any]:
    """Compile an explicit cleaning_rules.json from manifest and/or explicit rule files."""
    manifest: Dict[str, Any] = {}
    if manifest_path and manifest_path.exists():
        manifest = read_yaml_or_json(manifest_path)

    role_index = manifest.get("role_index", {})
    table_paths = [Path(p) for p in (input_tables or role_index.get("data_table", []) + role_index.get("database", []))]
    dict_paths = [Path(p) for p in (dictionary_paths or role_index.get("dictionary", []))]
    rule_paths = [Path(p) for p in (qc_rule_paths or role_index.get("qc_rules", []))]
    material_paths = [Path(p) for p in role_index.get("material", [])]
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
        "_explicit_drop_exact_dups": False,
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
        elif dp.suffix.lower() in (".md", ".markdown"):
            n_parsed = _ingest_markdown_dictionary(dp.read_text(encoding="utf-8", errors="replace"), columns, meta)
        else:
            compiler_warnings.append(f"Unsupported dictionary format '{dp.suffix}' for {dp}; review manually and edit cleaning_rules.json.")
            continue
        if n_parsed == 0:
            compiler_warnings.append(f"Dictionary file {dp} yielded 0 parsed column specs; check header names (expected canonical_name/column_name/field_name/name).")

    if smart_infer and not columns:
        # Opportunistically extract Markdown dictionary tables from task.md or markdown_doc files if present.
        md_candidates: List[Path] = []
        if manifest.get("task_md_path"):
            md_candidates.append(Path(str(manifest["task_md_path"])))
        for mp in role_index.get("markdown_doc", []):
            md_candidates.append(Path(str(mp)))
        for mp in md_candidates:
            if mp.exists():
                n_md = _ingest_markdown_dictionary(mp.read_text(encoding="utf-8", errors="replace"), columns, meta)
                if n_md > 0:
                    provenance_files.append(str(mp))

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

    for mp in material_paths:
        if not mp.exists():
            continue
        provenance_files.append(str(mp))
        if mp.suffix.lower() in (".json", ".yaml", ".yml"):
            _ingest_workorder_obj(read_yaml_or_json(mp), meta, columns, metrics)

    for wp in wo_paths:
        if not wp.exists():
            continue
        provenance_files.append(str(wp))
        if wp.suffix.lower() in (".json", ".yaml", ".yml"):
            _ingest_workorder_obj(read_yaml_or_json(wp), meta, columns, metrics)
        else:
            compiler_warnings.append(f"Non-JSON/YAML workorder file '{wp.name}' requires manual review into cleaning_rules.json.")

    # Also inspect raw headers from profiled tables (including ALL non-empty XLSX sheets & SQLite tables).
    input_specs: List[Dict[str, Any]] = []
    profiles_by_path: Dict[str, List[Dict[str, Any]]] = {}
    for p_item in manifest.get("table_profiles", []):
        if isinstance(p_item, dict) and p_item.get("source_path"):
            profiles_by_path.setdefault(str(p_item["source_path"]), []).append(p_item)

    # First pass over SQLite databases to auto-ingest any embedded dictionary_table / qc_rules_table before expanding data tables.
    skipped_tables: List[Dict[str, Any]] = []
    sqlite_data_items_by_path: Dict[str, List[Tuple[Path, Optional[str], Optional[str], Optional[Dict[str, Any]]]]] = {}
    for tp in table_paths:
        if tp.suffix.lower() not in (".sqlite", ".sqlite3", ".db"):
            continue
        profs = [p for p in profiles_by_path.get(str(tp), []) if "load_error" not in p]
        if not profs and tp.exists():
            try:
                t_names = list_sqlite_tables(tp)
                raw_objs = []
                for tname in t_names:
                    tbl = load_table(tp, sqlite_table=tname)
                    raw_objs.append((tname, tbl))
                non_empty_multi = sum(1 for _, t in raw_objs if t["empty_status"] == "non_empty" and len(t["headers"]) >= 2)
                for tname, tbl in raw_objs:
                    is_self_multi = tbl["empty_status"] == "non_empty" and len(tbl["headers"]) >= 2
                    has_other = (non_empty_multi - (1 if is_self_multi else 0)) >= 1
                    t_role, t_reason = classify_sqlite_table_role(
                        tname,
                        tbl["headers"],
                        tbl["raw_data_row_count"],
                        tbl["empty_status"],
                        total_tables=len(raw_objs),
                        has_other_data_table=has_other,
                    )
                    profs.append(
                        {
                            "source_path": str(tp),
                            "sqlite_table": tname,
                            "table_role": t_role,
                            "skip_reason": t_reason,
                            "headers": tbl["headers"],
                            "raw_data_row_count": tbl["raw_data_row_count"],
                            "empty_status": tbl["empty_status"],
                            "layout_hint": "long_per_metric" if metrics else "wide",
                        }
                    )
            except Exception as exc:
                compiler_warnings.append(f"Failed to enumerate SQLite tables in {tp}: {exc}")

        data_profs: List[Dict[str, Any]] = []
        for pr in profs:
            tname = str(pr.get("sqlite_table") or pr.get("encoding_info", {}).get("table_used") or "")
            t_role = str(pr.get("table_role") or "data_table")
            if t_role == "dictionary_table" and tp.exists():
                tbl_d = load_table(tp, sqlite_table=tname)
                n_p = _ingest_dictionary_obj([r["cells"] for r in tbl_d["rows"]], columns, meta)
                provenance_files.append(f"{tp}::{tname}")
                skipped_tables.append(
                    {
                        "path": str(tp),
                        "table": tname,
                        "table_role": "dictionary_table",
                        "column_count": len(pr.get("headers", [])),
                        "row_count": int(pr.get("raw_data_row_count", 0)),
                        "reason": f"Ingested as SQLite dictionary metadata table ({n_p} column spec(s)) and excluded from data merge.",
                    }
                )
                compiler_warnings.append(
                    f"Ingested SQLite metadata table '{tname}' in {tp.name} as data dictionary ({n_p} column spec(s))."
                )
            elif t_role == "qc_rules_table" and tp.exists():
                tbl_q = load_table(tp, sqlite_table=tname)
                n_q = _ingest_qc_rules_obj([r["cells"] for r in tbl_q["rows"]], metrics, columns, meta)
                provenance_files.append(f"{tp}::{tname}")
                skipped_tables.append(
                    {
                        "path": str(tp),
                        "table": tname,
                        "table_role": "qc_rules_table",
                        "column_count": len(pr.get("headers", [])),
                        "row_count": int(pr.get("raw_data_row_count", 0)),
                        "reason": f"Ingested as SQLite QC rules table ({n_q} rule(s)) and excluded from data merge.",
                    }
                )
                compiler_warnings.append(
                    f"Ingested SQLite metadata table '{tname}' in {tp.name} as QC rules ({n_q} rule(s))."
                )
            elif t_role in ("documentation_table", "empty_table"):
                skipped_tables.append(
                    {
                        "path": str(tp),
                        "table": tname,
                        "table_role": t_role,
                        "column_count": len(pr.get("headers", [])),
                        "row_count": int(pr.get("raw_data_row_count", 0)),
                        "reason": pr.get("skip_reason") or f"Excluded {t_role}.",
                    }
                )
                compiler_warnings.append(f"Skipped SQLite {t_role} '{tname}' in {tp.name}: {pr.get('skip_reason')}")
            else:
                data_profs.append(pr)

        if data_profs:
            if primary_table and any(str(p.get("sqlite_table")) == primary_table for p in data_profs):
                chosen_profs = [p for p in data_profs if str(p.get("sqlite_table")) == primary_table]
                for p_oth in data_profs:
                    if p_oth not in chosen_profs:
                        skipped_tables.append(
                            {
                                "path": str(tp),
                                "table": str(p_oth.get("sqlite_table")),
                                "table_role": "auxiliary_table",
                                "column_count": len(p_oth.get("headers", [])),
                                "row_count": int(p_oth.get("raw_data_row_count", 0)),
                                "reason": f"Excluded because --primary-table='{primary_table}' was selected.",
                            }
                        )
            elif len(data_profs) == 1:
                chosen_profs = data_profs
            else:
                # Select largest data table as anchor; include schema-compatible shards (Jaccard >= 0.5),
                # and disclose schema-disjoint auxiliary lookup tables without sparse vertical mixing.
                anchor = max(data_profs, key=lambda p: (int(p.get("raw_data_row_count", 0)), len(p.get("headers", []))))
                anchor_hdrs = {h.strip().lower() for h in anchor.get("headers", [])}
                chosen_profs = []
                for pr in data_profs:
                    ph = {h.strip().lower() for h in pr.get("headers", [])}
                    union_n = len(anchor_hdrs | ph)
                    jacc = (len(anchor_hdrs & ph) / union_n) if union_n else 0.0
                    if pr is anchor or jacc >= 0.5:
                        chosen_profs.append(pr)
                    else:
                        tname = str(pr.get("sqlite_table"))
                        skipped_tables.append(
                            {
                                "path": str(tp),
                                "table": tname,
                                "table_role": "auxiliary_disjoint_schema_table",
                                "column_count": len(pr.get("headers", [])),
                                "row_count": int(pr.get("raw_data_row_count", 0)),
                                "reason": (
                                    f"Schema-disjoint auxiliary SQLite table (header Jaccard={jacc:.2f} vs primary table "
                                    f"'{anchor.get('sqlite_table')}'); excluded from vertical union."
                                ),
                            }
                        )
                        compiler_warnings.append(
                            f"Excluded schema-disjoint SQLite auxiliary table '{tname}' in {tp.name} "
                            f"(kept primary '{anchor.get('sqlite_table')}'; pass --primary-table to override)."
                        )
            sqlite_data_items_by_path[str(tp)] = [
                (tp, None, str(pr.get("sqlite_table") or "") or None, pr) for pr in chosen_profs
            ]
        else:
            sqlite_data_items_by_path[str(tp)] = [(tp, None, None, None)]

    # Snapshot columns that already received an explicit dtype from dictionary/qc_rules/workorder/SQLite metadata.
    explicit_dtype_cols: Set[str] = set(columns.keys())

    # Expand multi-sheet XLSX & SQLite files into explicit (path, sheet_name, sqlite_table, profile) work items.
    dict_alias_lower: set = set()
    for cname, cspec in columns.items():
        dict_alias_lower.add(cname.strip().lower())
        for a in cspec.get("aliases", []):
            dict_alias_lower.add(str(a).strip().lower())

    skipped_sheets: List[Dict[str, Any]] = []
    expanded_tables: List[Tuple[Path, Optional[str], Optional[str], Optional[Dict[str, Any]]]] = []
    for tp in table_paths:
        if tp.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
            expanded_tables.extend(sqlite_data_items_by_path.get(str(tp), [(tp, None, None, None)]))
            continue
        profs = [p for p in profiles_by_path.get(str(tp), []) if "load_error" not in p]
        if tp.suffix.lower() in (".xlsx", ".xlsm"):
            if not profs and tp.exists():
                try:
                    for sname in list_xlsx_sheets(tp):
                        tbl = load_table(tp, sheet=sname)
                        cell_lens = [
                            len(str(v).strip())
                            for r in tbl["rows"][:40]
                            for v in r["cells"].values()
                            if str(v).strip()
                        ]
                        avg_len = (sum(cell_lens) / len(cell_lens)) if cell_lens else 0.0
                        profs.append(
                            {
                                "source_path": str(tp),
                                "sheet_name": tbl["encoding_info"].get("sheet_used") or sname,
                                "headers": tbl["headers"],
                                "raw_data_row_count": tbl["raw_data_row_count"],
                                "empty_status": tbl["empty_status"],
                                "sample_avg_cell_len": round(avg_len, 2),
                                "layout_hint": "long_per_metric" if metrics else "wide",
                            }
                        )
                except Exception as exc:
                    compiler_warnings.append(f"Failed to enumerate sheets in {tp}: {exc}")
            if profs:
                if primary_table and any(str(p.get("sheet_name")) == primary_table for p in profs):
                    for pr in profs:
                        sname = str(pr.get("sheet_name") or "")
                        if sname == primary_table:
                            expanded_tables.append((tp, sname, None, pr))
                        else:
                            skipped_sheets.append(
                                {
                                    "path": str(tp),
                                    "sheet": sname,
                                    "sheet_role": "non_selected_sheet",
                                    "column_count": len(pr.get("headers", [])),
                                    "row_count": int(pr.get("raw_data_row_count", 0)),
                                    "reason": f"Excluded because --primary-table='{primary_table}' was selected.",
                                }
                            )
                    continue
                multi_col_non_empty_cnt = sum(
                    1 for p in profs if p.get("empty_status") == "non_empty" and len(p.get("headers", [])) >= 2
                )
                kept_profs: List[Dict[str, Any]] = []
                for pr in profs:
                    sname = str(pr.get("sheet_name") or pr.get("encoding_info", {}).get("sheet_used") or "")
                    hdrs = pr.get("headers", [])
                    is_self_multi = pr.get("empty_status") == "non_empty" and len(hdrs) >= 2
                    has_other_multi = (multi_col_non_empty_cnt - (1 if is_self_multi else 0)) >= 1
                    s_role, s_reason = classify_xlsx_sheet_role(
                        sname,
                        hdrs,
                        int(pr.get("raw_data_row_count", 0)),
                        str(pr.get("empty_status", "non_empty")),
                        total_sheets=len(profs),
                        has_other_multi_col_data_sheet=has_other_multi,
                        dict_alias_lower=dict_alias_lower if dict_alias_lower else None,
                        sample_avg_cell_len=float(pr.get("sample_avg_cell_len", 0.0)),
                    )
                    if s_role == "data_sheet":
                        kept_profs.append(pr)
                    else:
                        skipped_sheets.append(
                            {
                                "path": str(tp),
                                "sheet": sname,
                                "sheet_role": s_role,
                                "column_count": len(hdrs),
                                "row_count": int(pr.get("raw_data_row_count", 0)),
                                "reason": s_reason,
                            }
                        )
                        compiler_warnings.append(
                            f"Skipped {s_role} '{sname}' in {tp.name} ({len(hdrs)} col(s), {pr.get('raw_data_row_count', 0)} row(s)): {s_reason}"
                        )
                if kept_profs:
                    for pr in kept_profs:
                        expanded_tables.append((tp, pr.get("sheet_name") or pr.get("encoding_info", {}).get("sheet_used"), None, pr))
                else:
                    first_pr = profs[0]
                    expanded_tables.append((tp, first_pr.get("sheet_name") or first_pr.get("encoding_info", {}).get("sheet_used"), None, first_pr))
            else:
                expanded_tables.append((tp, None, None, None))
        else:
            expanded_tables.append((tp, None, None, profs[0] if profs else None))

    used_table_ids: Dict[str, int] = {}
    for idx, (tp, sheet_name, sql_tbl_name, prof) in enumerate(expanded_tables):
        if prof is None and tp.exists():
            try:
                tbl = load_table(tp, sheet=sheet_name, sqlite_table=sql_tbl_name)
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
        elif sql_tbl_name:
            safe_st = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in str(sql_tbl_name)).strip("_") or f"sqlite_{idx + 1}"
            base_tid = safe_st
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
                "sqlite_table": sql_tbl_name,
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
        "skipped_sheets": skipped_sheets,
        "skipped_tables": skipped_tables,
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
        "inferred_rules_audit": [],
    }
    if smart_infer:
        rules["inferred_rules_audit"] = _apply_smart_inference(
            rules,
            manifest,
            explicit_dtype_cols=explicit_dtype_cols,
            explicit_drop_exact_dups=bool(meta.get("_explicit_drop_exact_dups")),
            drop_keyless_duplicates=drop_keyless_duplicates,
        )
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
    parser.add_argument("--smart-infer", action="store_true", help="Enable conservative smart inference (dtypes, units, safe bounds, suspected sentinels, keyless dedup policy).")
    parser.add_argument("--primary-table", default=None, help="Optional explicit SQLite table or XLSX sheet name.")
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
        smart_infer=bool(args.smart_infer),
        primary_table=args.primary_table,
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
