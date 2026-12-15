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
from encoding_io import load_table, read_yaml_or_json, write_json_utf8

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
        if "," in val:
            return [x.strip() for x in val.split(",") if x.strip()]
        if ";" in val:
            return [x.strip() for x in val.split(";") if x.strip()]
        return [val.strip()] if val.strip() else []
    return [val]


def _maybe_float(val: Any) -> Optional[float]:
    if val is None or str(val).strip() == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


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


def _ingest_dictionary_obj(obj: Any, columns: Dict[str, Dict[str, Any]], meta: Dict[str, Any]) -> None:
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
                else:
                    _merge_column_spec(columns, str(col_name), {"description": str(spec)})
        elif isinstance(raw_cols, list):
            for item in raw_cols:
                if isinstance(item, dict):
                    cname = item.get("canonical_name") or item.get("name") or item.get("column") or item.get("field")
                    if cname:
                        _merge_column_spec(columns, str(cname), item)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                cname = item.get("canonical_name") or item.get("name") or item.get("column") or item.get("field")
                if cname:
                    _merge_column_spec(columns, str(cname), item)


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

    for a in _as_list(spec.get("aliases") or spec.get("raw_names") or spec.get("synonyms")):
        if str(a) not in cur["aliases"] and str(a) != name:
            cur["aliases"].append(str(a))
    if spec.get("dtype") or spec.get("type") or spec.get("data_type"):
        cur["dtype"] = _normalize_dtype(spec.get("dtype") or spec.get("type") or spec.get("data_type"))
    if spec.get("nullable") is not None:
        cur["nullable"] = bool(spec["nullable"])
    if spec.get("required") is True:
        cur["nullable"] = False
    if spec.get("allow_zero") is not None:
        cur["allow_zero"] = bool(spec["allow_zero"])
    if spec.get("source_unit") or spec.get("raw_unit"):
        cur["source_unit"] = str(spec.get("source_unit") or spec.get("raw_unit"))
    if spec.get("target_unit") or spec.get("canonical_unit") or spec.get("unit"):
        cur["target_unit"] = str(spec.get("target_unit") or spec.get("canonical_unit") or spec.get("unit"))
    if spec.get("unit_column"):
        cur["unit_column"] = str(spec["unit_column"])
    mn = _maybe_float(spec.get("min_value") if spec.get("min_value") is not None else spec.get("min"))
    mx = _maybe_float(spec.get("max_value") if spec.get("max_value") is not None else spec.get("max"))
    if mn is not None:
        cur["min_value"] = mn
    if mx is not None:
        cur["max_value"] = mx
    if spec.get("non_negative") is True:
        cur["non_negative"] = True
        if cur["min_value"] is None:
            cur["min_value"] = 0.0
    if spec.get("allowed_values") or spec.get("enum") or spec.get("categories"):
        cur["allowed_values"] = [str(x) for x in _as_list(spec.get("allowed_values") or spec.get("enum") or spec.get("categories"))]
    for s in _as_list(spec.get("sentinels") or spec.get("missing_codes")):
        if str(s) not in cur["sentinels"]:
            cur["sentinels"].append(str(s))
    if spec.get("date_format"):
        cur["date_format"] = str(spec["date_format"])
    if spec.get("decimal_mark"):
        cur["decimal_mark"] = str(spec["decimal_mark"])
    if spec.get("strip_footnote_markers") is not None:
        cur["strip_footnote_markers"] = bool(spec["strip_footnote_markers"])
    if spec.get("on_qc_fail") in VALID_QC_ACTIONS:
        cur["on_qc_fail"] = spec["on_qc_fail"]
    if spec.get("on_invalid") in VALID_INVALID_ACTIONS:
        cur["on_invalid"] = spec["on_invalid"]
    if spec.get("molecular_weight_g_mol") is not None:
        cur["molecular_weight_g_mol"] = _maybe_float(spec["molecular_weight_g_mol"])
    if spec.get("max_decimals") is not None:
        cur["max_decimals"] = int(spec["max_decimals"])
    if spec.get("description") or spec.get("meaning") or spec.get("semantic"):
        cur["description"] = str(spec.get("description") or spec.get("meaning") or spec.get("semantic"))


def _ingest_qc_rules_obj(obj: Any, metrics: Dict[str, Dict[str, Any]], columns: Dict[str, Dict[str, Any]], meta: Dict[str, Any]) -> None:
    if isinstance(obj, dict):
        for k in ("metric_column", "value_column", "unit_column"):
            if obj.get(k):
                meta[k] = str(obj[k])
        if isinstance(obj.get("custom_unit_factors"), list):
            meta["custom_unit_factors"].extend(obj["custom_unit_factors"])
        if isinstance(obj.get("cross_checks"), list):
            meta["cross_checks"].extend(obj["cross_checks"])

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
        elif isinstance(raw_metrics, list):
            for item in raw_metrics:
                if isinstance(item, dict):
                    mname = item.get("metric") or item.get("canonical_metric") or item.get("name") or item.get("analyte")
                    if mname:
                        _merge_metric_spec(metrics, str(mname), item)

        # Also support column-keyed QC rules inside a rules file.
        if isinstance(obj.get("columns"), dict):
            for cname, spec in obj["columns"].items():
                if isinstance(spec, dict):
                    _merge_column_spec(columns, str(cname), spec)

    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                mname = item.get("metric") or item.get("canonical_metric") or item.get("name") or item.get("analyte")
                if mname:
                    _merge_metric_spec(metrics, str(mname), item)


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
    for a in _as_list(spec.get("aliases") or spec.get("synonyms")):
        if str(a) not in cur["aliases"] and str(a) != name:
            cur["aliases"].append(str(a))
    if spec.get("target_unit") or spec.get("canonical_unit") or spec.get("unit"):
        cur["target_unit"] = str(spec.get("target_unit") or spec.get("canonical_unit") or spec.get("unit"))
    if spec.get("allowed_units"):
        cur["allowed_units"] = [str(x) for x in _as_list(spec["allowed_units"])]
    if spec.get("molecular_weight_g_mol") is not None or spec.get("mw") is not None:
        cur["molecular_weight_g_mol"] = _maybe_float(
            spec.get("molecular_weight_g_mol") if spec.get("molecular_weight_g_mol") is not None else spec.get("mw")
        )
    mn = _maybe_float(spec.get("min_value") if spec.get("min_value") is not None else spec.get("min"))
    mx = _maybe_float(spec.get("max_value") if spec.get("max_value") is not None else spec.get("max"))
    if mn is not None:
        cur["min_value"] = mn
    if mx is not None:
        cur["max_value"] = mx
    if spec.get("non_negative") is True:
        cur["non_negative"] = True
        if cur["min_value"] is None:
            cur["min_value"] = 0.0
    if spec.get("allow_zero") is not None:
        cur["allow_zero"] = bool(spec["allow_zero"])
    for s in _as_list(spec.get("sentinels") or spec.get("missing_codes")):
        if str(s) not in cur["sentinels"]:
            cur["sentinels"].append(str(s))
    if spec.get("max_decimals") is not None:
        cur["max_decimals"] = int(spec["max_decimals"])
    if spec.get("on_qc_fail") in VALID_QC_ACTIONS:
        cur["on_qc_fail"] = spec["on_qc_fail"]
    if spec.get("on_unit_error") in VALID_INVALID_ACTIONS:
        cur["on_unit_error"] = spec["on_unit_error"]
    if spec.get("description"):
        cur["description"] = str(spec["description"])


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
        meta["composite_splits"].extend(obj["composite_splits"])
    if isinstance(obj.get("cross_checks"), list):
        meta["cross_checks"].extend(obj["cross_checks"])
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

    for dp in dict_paths:
        if not dp.exists():
            continue
        provenance_files.append(str(dp))
        if dp.suffix.lower() in (".csv", ".tsv"):
            recs = _ingest_csv_table_as_records(dp)
            _ingest_dictionary_obj(recs, columns, meta)
        elif dp.suffix.lower() in (".json", ".yaml", ".yml"):
            _ingest_dictionary_obj(read_yaml_or_json(dp), columns, meta)

    for rp in rule_paths:
        if not rp.exists():
            continue
        provenance_files.append(str(rp))
        if rp.suffix.lower() in (".csv", ".tsv"):
            recs = _ingest_csv_table_as_records(rp)
            _ingest_qc_rules_obj(recs, metrics, columns, meta)
        elif rp.suffix.lower() in (".json", ".yaml", ".yml"):
            _ingest_qc_rules_obj(read_yaml_or_json(rp), metrics, columns, meta)

    for wp in wo_paths:
        if not wp.exists():
            continue
        provenance_files.append(str(wp))
        if wp.suffix.lower() in (".json", ".yaml", ".yml"):
            _ingest_workorder_obj(read_yaml_or_json(wp), meta, columns, metrics)

    # Also inspect raw headers from profiled tables to register any unmentioned columns conservatively.
    input_specs: List[Dict[str, Any]] = []
    profiles_by_path = {p.get("source_path"): p for p in manifest.get("table_profiles", []) if isinstance(p, dict)}

    for idx, tp in enumerate(table_paths):
        prof = profiles_by_path.get(str(tp))
        if prof is None and tp.exists():
            try:
                tbl = load_table(tp)
                headers = tbl["headers"]
                layout_hint = "long_per_metric" if metrics else "wide"
            except Exception:
                headers = []
                layout_hint = "wide"
        else:
            headers = prof.get("headers", []) if prof else []
            layout_hint = prof.get("layout_hint", "wide") if prof else "wide"

        if meta["layout"] is None:
            meta["layout"] = "long_per_metric" if metrics else layout_hint

        # Auto-map metric/value/unit column names if long layout and not explicitly specified.
        low_map = {h.strip().lower(): h for h in headers}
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

        table_id = f"table_{idx + 1}" if len(table_paths) > 1 else "primary"
        input_specs.append(
            {
                "table_id": table_id,
                "path": str(tp),
                "sheet": None,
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
