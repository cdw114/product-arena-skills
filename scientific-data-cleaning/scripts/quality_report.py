"""Stage 2.5: Zero-drift Data Quality Report generator (JSON + Markdown).

Re-reads every cleaned artifact directly from disk so every count, rate, and summary
is guaranteed to match the saved cleaned table and audit logs.
"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from __init__ import SKILL_NAME, SKILL_VERSION
from encoding_io import sha256_file, write_json_utf8


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_csv_rows(path: Path) -> Tuple[List[str], List[Dict[str, str]]]:
    if not path.exists():
        return [], []
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        headers = list(reader.fieldnames or [])
        rows = [dict(r) for r in reader]
    return headers, rows


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                out.append(json.loads(s))
    return out


def _sql_type_hint(dtype: str) -> str:
    return {
        "id": "TEXT",
        "string": "TEXT",
        "category": "TEXT",
        "unit": "TEXT",
        "integer": "INTEGER",
        "float": "REAL",
        "decimal": "NUMERIC",
        "number": "NUMERIC",
        "boolean": "BOOLEAN",
        "date": "DATE",
        "datetime": "TIMESTAMP",
    }.get(dtype, "TEXT")


def build_quality_report(out_dir: Path) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    run_manifest = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))
    rules = json.loads((out_dir / "cleaning_rules.json").read_text(encoding="utf-8"))
    unit_mapping = json.loads((out_dir / "unit_mapping.json").read_text(encoding="utf-8"))
    dup_groups = json.loads((out_dir / "duplicate_groups.json").read_text(encoding="utf-8"))
    cell_audit = json.loads((out_dir / "cell_audit_summary.json").read_text(encoding="utf-8"))

    cleaned_filename = run_manifest["cleaned_filename"]
    cleaned_path = out_dir / cleaned_filename
    cleaned_headers, cleaned_rows = _read_csv_rows(cleaned_path)
    _, audit_rows = _read_csv_rows(out_dir / "cleaned_audit_rows.csv")
    _, quarantine_rows = _read_csv_rows(out_dir / "quarantine.csv")
    _, conflict_rows = _read_csv_rows(out_dir / "conflicts.csv")
    change_log = _read_jsonl(out_dir / "change_log.jsonl")

    # Independent row-partition count directly from disk files.
    disp_counts: Dict[str, int] = {
        "kept": 0,
        "exact_duplicate_removed": 0,
        "near_duplicate_removed": 0,
        "quarantined": 0,
        "conflict_isolated": 0,
    }
    for ar in audit_rows:
        d = ar.get("disposition", "unknown")
        disp_counts[d] = disp_counts.get(d, 0) + 1

    raw_data_rows = len(audit_rows)
    cleaned_row_count = len(cleaned_rows)
    quarantined_count = len(quarantine_rows)
    conflict_rows_file_count = len(conflict_rows)

    row_reconciliation = {
        "raw_data_rows": raw_data_rows,
        "cleaned_rows": cleaned_row_count,
        "exact_duplicate_removed": disp_counts["exact_duplicate_removed"],
        "near_duplicate_removed": disp_counts["near_duplicate_removed"],
        "quarantined_rows": quarantined_count,
        "conflict_isolated_rows": disp_counts["conflict_isolated"],
        "conflict_rows_exported_total": conflict_rows_file_count,
        "preamble_lines_separated": run_manifest["row_accounting"]["preamble_lines_separated"],
        "footer_lines_separated": run_manifest["row_accounting"]["footer_lines_separated"],
        "partition_sum": (
            cleaned_row_count
            + disp_counts["exact_duplicate_removed"]
            + disp_counts["near_duplicate_removed"]
            + quarantined_count
            + disp_counts["conflict_isolated"]
        ),
        "partition_exact_match": (
            raw_data_rows
            == cleaned_row_count
            + disp_counts["exact_duplicate_removed"]
            + disp_counts["near_duplicate_removed"]
            + quarantined_count
            + disp_counts["conflict_isolated"]
        ),
    }

    # Field-level inventory recomputed directly from cleaned_data.csv on disk.
    canonical_cols = run_manifest["canonical_columns"]
    columns_cfg = rules.get("columns", {})
    col_sem = cell_audit.get("column_semantic_summary", {})
    pk_set = set(rules.get("deduplication", {}).get("primary_key", []))

    field_inventory: List[Dict[str, Any]] = []
    db_schema_readiness: List[Dict[str, Any]] = []

    for col in canonical_cols:
        cspec = columns_cfg.get(col, {})
        dtype = cspec.get("dtype", "string")
        vals = [r.get(col, "") for r in cleaned_rows]
        non_empty = sum(1 for v in vals if v != "")
        empty = cleaned_row_count - non_empty
        miss_rate = round((empty / cleaned_row_count) * 100.0, 4) if cleaned_row_count > 0 else 0.0

        # Direct true-zero count on disk for numeric columns.
        disk_true_zero = 0
        disk_nums: List[Decimal] = []
        if dtype in ("integer", "float", "decimal", "number") or (
            rules.get("long_schema", {}).get("value_column") == col and rules.get("metrics")
        ):
            for v in vals:
                if v != "":
                    try:
                        dv = Decimal(v)
                        disk_nums.append(dv)
                        if dv == 0:
                            disk_true_zero += 1
                    except InvalidOperation:
                        pass

        sem = col_sem.get(col, {})
        kept_st = sem.get("kept_status_counts", {})
        unit_conv_col = sum(1 for u in unit_mapping.get("entries", []) if u.get("column") == col and u.get("converted_value") is not None)
        unit_err_col = sum(1 for u in unit_mapping.get("entries", []) if u.get("column") == col and u.get("converted_value") is None)

        field_inventory.append(
            {
                "column": col,
                "dtype": dtype,
                "target_unit": cspec.get("target_unit"),
                "is_primary_key": col in pk_set,
                "cleaned_total_rows": cleaned_row_count,
                "non_empty_count": non_empty,
                "empty_null_count": empty,
                "missing_rate_pct": miss_rate,
                "all_null_column": (cleaned_row_count > 0 and non_empty == 0),
                "true_zero_count": disk_true_zero,
                "semantic_breakdown": {
                    "valid": kept_st.get("valid", 0),
                    "missing_blank": kept_st.get("missing_blank", 0),
                    "missing_explicit": kept_st.get("missing_explicit", 0),
                    "missing_sentinel": kept_st.get("missing_sentinel", 0),
                    "not_detected": kept_st.get("not_detected", 0),
                    "below_lod": kept_st.get("below_lod", 0),
                    "above_ulq": kept_st.get("above_ulq", 0),
                    "invalid_excel_error": kept_st.get("invalid_excel_error", 0),
                    "invalid_parse": kept_st.get("invalid_parse", 0),
                    "qc_nullified": kept_st.get("qc_nullified", 0),
                },
                "qc_violation_count": sem.get("kept_qc_violation_count", 0),
                "advisory_extreme_count": sem.get("kept_advisory_extreme_count", 0),
                "unit_conversions_applied": unit_conv_col,
                "unit_conversion_errors": unit_err_col,
                "descriptive_min": str(min(disk_nums)) if disk_nums else None,
                "descriptive_max": str(max(disk_nums)) if disk_nums else None,
            }
        )

        db_schema_readiness.append(
            {
                "column": col,
                "sql_type_hint": _sql_type_hint(dtype),
                "nullable_observed": empty > 0,
                "in_primary_key": col in pk_set,
                "distinct_non_empty_count": len({v for v in vals if v != ""}),
            }
        )

    # Change log breakdown by stage & action.
    stage_counts: Dict[str, int] = {}
    action_counts: Dict[str, int] = {}
    for ev in change_log:
        st = ev.get("stage", "unknown")
        ac = ev.get("action", "unknown")
        stage_counts[st] = stage_counts.get(st, 0) + 1
        action_counts[ac] = action_counts.get(ac, 0) + 1

    # Downstream statistical, visualization, and database guardrails.
    guard = rules.get("guardrails", {})
    total_nd = sum(f["semantic_breakdown"]["not_detected"] for f in field_inventory)
    total_blod = sum(f["semantic_breakdown"]["below_lod"] for f in field_inventory)
    total_aulq = sum(f["semantic_breakdown"]["above_ulq"] for f in field_inventory)
    total_qc_viol = sum(f["qc_violation_count"] for f in field_inventory)
    total_unit_err = unit_mapping.get("failed_or_unconverted", 0)
    pk_conflict_cnt = dup_groups.get("counts", {}).get("pk_conflict_groups", 0)

    stat_guardrails: List[str] = []
    chart_guardrails: List[str] = []

    if guard.get("data_granularity") == "published_aggregate_table":
        stat_guardrails.append(
            "Granularity constraint: Input consists of published aggregate table transcriptions, NOT raw subject-level observations. "
            "Do not perform unweighted population inference (e.g., pooled t-tests/ANOVA treating aggregate rows as i.i.d. samples); "
            "any downstream synthesis requires study-level weighting/meta-analytic methods."
        )
        chart_guardrails.append(
            "Aggregate-row plotting guardrail: Prefer Cleveland dot plots, forest plots, or grouped summary bar/point-range charts "
            "annotated with study/cohort identifiers rather than raw-sample histograms or KDE density plots."
        )
    if not guard.get("allow_imputation", False):
        stat_guardrails.append(
            "Zero-imputation invariant enforced: Missing, sentinel, censored, and invalid source values were preserved as null with "
            "semantic status codes and were NOT imputed."
        )
    if total_nd + total_blod + total_aulq > 0:
        stat_guardrails.append(
            f"Censored / non-detect values present (not_detected={total_nd}, below_lod={total_blod}, above_ulq={total_aulq}): "
            "Do not substitute 0 for non-detects or <LOD values; consult `cleaned_audit_rows.csv` (`censor_notes`) and apply "
            "censoring-aware methods (e.g., Kaplan-Meier/Tobit/ROS) if downstream modeling is later performed."
        )
        chart_guardrails.append(
            "Censoring visualization guardrail: Mark <LOD / ND observations with distinct hollow/arrow symbols or explicit annotations "
            "rather than plotting them at y=0."
        )
    if total_unit_err > 0:
        chart_guardrails.append(
            f"Unconverted unit warning ({total_unit_err} record(s) with unknown_unit/dimension_mismatch/requires_molecular_weight): "
            "Do not plot unconverted rows on a shared numeric axis until units are resolved."
        )
    if pk_conflict_cnt > 0:
        stat_guardrails.append(
            f"Primary-key conflicts detected ({pk_conflict_cnt} group(s)): Resolve `conflicts.csv` against source publications before "
            "deduplicated aggregation."
        )
    if total_qc_viol > 0:
        stat_guardrails.append(
            f"Physical/domain QC flags remaining on kept rows ({total_qc_viol}): Review flagged rows in `cleaned_audit_rows.csv` before analysis."
        )

    manual_review = cell_audit.get("manual_review_queue", [])
    before_after_path = out_dir / "before_after_summary.json"
    before_after_doc: Optional[Dict[str, Any]] = None
    if before_after_path.exists():
        try:
            before_after_doc = json.loads(before_after_path.read_text(encoding="utf-8"))
        except Exception:
            before_after_doc = None

    report: Dict[str, Any] = {
        "schema_version": "sdc-quality-report/v1",
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "generated_at_utc": _utc_now(),
        "case_id": run_manifest["case_id"],
        "cleaned_table": {
            "filename": cleaned_filename,
            "sha256": sha256_file(cleaned_path) if cleaned_path.exists() else None,
            "headers": cleaned_headers,
            "row_count": cleaned_row_count,
        },
        "row_reconciliation": row_reconciliation,
        "storage_and_encoding": run_manifest["storage_diagnostics"],
        "skipped_sheets": run_manifest.get("skipped_sheets", []),
        "skipped_tables": run_manifest.get("skipped_tables", []),
        "inferred_rules_audit": run_manifest.get("inferred_rules_audit", []),
        "compiler_warnings": run_manifest.get("compiler_warnings", []),
        "header_mappings": run_manifest["header_mappings"],
        "field_inventory": field_inventory,
        "per_metric_summary": cell_audit.get("per_metric_summary", {}),
        "unit_conversion_summary": {
            "total_events": unit_mapping.get("total_events", 0),
            "successful_conversions": unit_mapping.get("successful_conversions", 0),
            "failed_or_unconverted": total_unit_err,
            "all_conversions_round_trip_ok": unit_mapping.get("all_conversions_round_trip_ok", True),
            "sample_entries": unit_mapping.get("entries", [])[:30],
        },
        "deduplication_summary": dup_groups.get("counts", {}),
        "keyless_duplicate_policy": dup_groups.get("keyless_duplicate_policy", "drop"),
        "before_after_summary_file": "before_after_summary.json" if before_after_doc else None,
        "before_after_highlights": (
            {
                "row_counts": before_after_doc.get("row_counts"),
                "keyless_duplicate_sensitivity": before_after_doc.get("keyless_duplicate_sensitivity"),
                "suspected_sentinel_sensitivity": before_after_doc.get("suspected_sentinel_sensitivity"),
            }
            if before_after_doc
            else None
        ),
        "change_log_summary": {
            "total_events": len(change_log),
            "by_stage": stage_counts,
            "by_action": action_counts,
        },
        "suspected_sentinels_count": len(cell_audit.get("suspected_sentinels", [])),
        "advisory_outliers_count": len(cell_audit.get("advisory_outliers", [])),
        "manual_review_summary": {
            "total_items": len(manual_review),
            "by_issue": _count_by_key(manual_review, "issue"),
            "items": manual_review,
        },
        "limitation_taxonomy": build_tripartite_limitations(run_manifest, field_inventory, manual_review),
        "downstream_readiness": {
            "data_granularity": guard.get("data_granularity", "published_aggregate_table"),
            "imputation_performed": bool(guard.get("allow_imputation", False)),
            "population_inference_performed": False,
            "statistical_assumption_guardrails": stat_guardrails,
            "chart_selection_guardrails": chart_guardrails,
            "database_schema_readiness": db_schema_readiness,
        },
        "reproducibility": {
            "inputs": run_manifest["inputs"],
            "python_version": run_manifest["python_version"],
            "deterministic": True,
            "random_seed": None,
            "rules_file": "cleaning_rules.json",
            "rerun_command": f"python3 scripts/run_cleaning.py run --rules cleaning_rules.json --out-dir <out_dir>",
        },
    }

    write_json_utf8(out_dir / "quality_report.json", report)
    md_text = render_markdown_report(report)
    (out_dir / "quality_report.md").write_bytes(md_text.encode("utf-8"))
    return report


def build_tripartite_limitations(
    run_manifest: Dict[str, Any],
    field_inventory: List[Dict[str, Any]],
    manual_review: List[Dict[str, Any]],
    *,
    ver_errors: Optional[List[str]] = None,
    missing_contract_fields: Optional[List[str]] = None,
    missing_contract_files: Optional[List[str]] = None,
    partial_reasons: Optional[List[str]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Classify all gaps/uncertainties/errors strictly into three separate categories:
    - `missing_materials`: missing inputs, empty/headerless files, all-null columns, missing MW/units/PKs/contract files.
    - `cannot_determine`: ambiguous formats, PK conflicts, unconfirmed suspected sentinels, keyless duplicate ambiguity,
      advisory statistical extremes, unknown units, or unparseable cells requiring source adjudication.
    - `execution_failures`: actual pipeline/verification/IO/tool execution failures (empty `[]` on clean runs).
    """
    missing_materials: List[Dict[str, Any]] = []
    cannot_determine: List[Dict[str, Any]] = []
    execution_failures: List[Dict[str, Any]] = []

    empty_inputs = [
        inp for inp in run_manifest.get("inputs", []) if inp.get("empty_status") in ("empty_file", "empty_no_header")
    ]
    if empty_inputs:
        missing_materials.append(
            {
                "issue": "empty_or_headerless_input",
                "count": len(empty_inputs),
                "paths": [inp.get("path") for inp in empty_inputs],
                "detail": f"{len(empty_inputs)} input table(s) were empty or had no parseable header.",
            }
        )

    all_null_cols = [f["column"] for f in field_inventory if f.get("all_null_column")]
    if all_null_cols:
        missing_materials.append(
            {
                "issue": "all_null_columns",
                "count": len(all_null_cols),
                "columns": all_null_cols,
                "detail": f"{len(all_null_cols)} column(s) contain 100% missing/null values after cleaning ({', '.join(all_null_cols[:8])}).",
            }
        )

    mr_counts = _count_by_key(manual_review, "issue")
    missing_issue_descriptions = {
        "requires_molecular_weight": "Molecular weight (`molecular_weight_g_mol`) missing from dictionary/rules; molar <-> mass conversion withheld without guessing.",
        "missing_source_unit": "Source unit missing/blank on unit-tracked column; numeric value left unconverted.",
        "missing_primary_key": "Row lacks one or more required primary-key component values.",
    }
    cannot_determine_descriptions = {
        "pk_conflict": "Substantive conflicting values under identical primary key; cannot silently pick a winner without source-publication adjudication (`conflicts.csv`).",
        "ambiguous_date_format": "Ambiguous numeric date (e.g. MM/DD vs DD/MM) without declared `date_format`; original string preserved.",
        "ambiguous_unit_medium": "Bare `ppm`/`ppb` with mass-concentration target requires explicit medium density assumption (`custom_unit_factors`).",
        "unknown_unit": "Unrecognized unit token; left unconverted pending explicit mapping.",
        "dimension_mismatch": "Incompatible physical dimensions between source unit and target unit; conversion withheld.",
        "suspected_sentinel_unconfirmed": "Distribution-confirmed sentinel candidate not declared in dictionary; value preserved for manual confirmation without blind deletion.",
        "keyless_exact_duplicate_preserved": "Exact duplicate rows in keyless dataset without identifier column; cannot confirm whether distinct replicates or duplicated ingestion (preserved with sensitivity table).",
        "advisory_statistical_extreme": "Advisory IQR/MAD statistical extreme; verify against source publication before any exclusion.",
        "invalid_parse": "Unparseable source cell; preserved raw in `change_log.jsonl` for source review.",
        "invalid_excel_error": "Spreadsheet formula error token (e.g. `#DIV/0!`, `#VALUE!`) in source table; nulled without imputation.",
        "invalid_category": "Category value outside dictionary `allowed_values`; flagged for review.",
        "ragged_overflow": "Row contained extra cells beyond header width; overflow preserved in audit queue.",
        "qc_bound_violation": "Value violated physical/domain QC bound; handled per rule without fabricating replacement.",
        "cross_column_order_violation": "Row violated cross-column ordering constraint; verify against source publication.",
        "subset_count_violation": "Subset count exceeded total count; verify against source publication.",
        "cross_column_sum_violation": "Row component sum deviated from target total; verify against source publication.",
    }

    for iss, cnt in sorted(mr_counts.items()):
        if iss in missing_issue_descriptions:
            missing_materials.append({"issue": iss, "count": cnt, "detail": missing_issue_descriptions[iss]})
        elif iss in cannot_determine_descriptions:
            cannot_determine.append({"issue": iss, "count": cnt, "detail": cannot_determine_descriptions[iss]})
        else:
            cannot_determine.append(
                {"issue": iss, "count": cnt, "detail": f"{cnt} record(s) flagged `{iss}` requiring source-level adjudication."}
            )

    if missing_contract_files:
        missing_materials.append(
            {
                "issue": "missing_contract_files",
                "count": len(missing_contract_files),
                "files": list(missing_contract_files),
                "detail": f"Required output_contract file(s) missing or empty: {missing_contract_files}.",
            }
        )
    if missing_contract_fields:
        missing_materials.append(
            {
                "issue": "missing_contract_fields",
                "count": len(missing_contract_fields),
                "fields": list(missing_contract_fields),
                "detail": f"Required output_contract field(s) missing or null: {missing_contract_fields}.",
            }
        )

    for err in ver_errors or []:
        execution_failures.append({"issue": "reconciliation_verification_error", "detail": str(err)})
    for pr in partial_reasons or []:
        execution_failures.append({"issue": "explicit_execution_limitation", "detail": str(pr)})

    return {
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
    }


def _count_by_key(items: List[Dict[str, Any]], key: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for it in items:
        k = str(it.get(key, "unknown"))
        out[k] = out.get(k, 0) + 1
    return out


def render_markdown_report(rep: Dict[str, Any]) -> str:
    rr = rep["row_reconciliation"]
    lines: List[str] = [
        f"# Scientific Data Quality Report — `{rep['case_id']}`",
        "",
        f"- Generated (UTC): `{rep['generated_at_utc']}`",
        f"- Cleaned Table: `{rep['cleaned_table']['filename']}` (`{rep['cleaned_table']['row_count']}` rows, SHA-256: `{rep['cleaned_table']['sha256']}`)",
        f"- Data Granularity: `{rep['downstream_readiness']['data_granularity']}` (imputation performed: `{rep['downstream_readiness']['imputation_performed']}`; population inference performed: `False`)",
        "",
        "## 1. Row Reconciliation Summary",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| Raw Data Rows | {rr['raw_data_rows']} |",
        f"| Cleaned Rows (Kept) | {rr['cleaned_rows']} |",
        f"| Exact Duplicates Removed | {rr['exact_duplicate_removed']} |",
        f"| Consistent Near-Duplicates Removed | {rr['near_duplicate_removed']} |",
        f"| Quarantined Rows | {rr['quarantined_rows']} |",
        f"| Conflict-Isolated Rows | {rr['conflict_isolated_rows']} |",
        f"| Partition Sum (Must Equal Raw Data Rows) | {rr['partition_sum']} (exact_match={rr['partition_exact_match']}) |",
        f"| Preamble Lines Separated (Non-Data) | {rr['preamble_lines_separated']} |",
        f"| Footer Lines Separated (Non-Data) | {rr['footer_lines_separated']} |",
        "",
        "## 2. Storage & Encoding Faults",
        "",
    ]

    for sd in rep["storage_and_encoding"]:
        enc = sd["encoding_info"].get("detected_encoding")
        bom = sd["encoding_info"].get("bom")
        sheet_used = sd["encoding_info"].get("sheet_used")
        table_used = sd["encoding_info"].get("table_used")
        loc_note = f", sheet=`{sheet_used}`" if sheet_used else (f", sqlite_table=`{table_used}`" if table_used else "")
        delim = repr(sd["delimiter_info"].get("delimiter"))
        lines.append(
            f"- Table `{sd['table_id']}` (`{sd['source_path']}`{loc_note}): encoding=`{enc}`, bom=`{bom}`, delimiter=`{delim}`, "
            f"line_endings=`{sd['line_endings']}`, mojibake_repairs=`{sd['mojibake_repair_count']}`, "
            f"ragged_rows=`{len(sd['ragged_rows'])}`, preamble=`{len(sd['preamble_lines'])}`, footers=`{len(sd['footer_lines'])}`"
        )
        typeof_audit = sd["encoding_info"].get("sqlite_typeof_audit")
        if isinstance(typeof_audit, dict) and typeof_audit.get("mixed_columns"):
            lines.append(
                f"  - SQLite `typeof()` mixed storage classes detected on columns `{', '.join(typeof_audit['mixed_columns'])}` "
                f"(text-in-numeric cells=`{typeof_audit.get('total_text_in_numeric_cells', 0)}`, blob cells=`{typeof_audit.get('total_blob_cells', 0)}`)."
            )

    if rep.get("skipped_sheets"):
        lines.append("")
        lines.append("### Skipped Non-Data Worksheets (Explicitly Excluded from Tabular Merge)")
        for sk in rep["skipped_sheets"]:
            lines.append(
                f"- Sheet `{sk.get('sheet')}` (`{sk.get('path')}`): role=`{sk.get('sheet_role')}`, "
                f"cols=`{sk.get('column_count')}`, rows=`{sk.get('row_count')}` — {sk.get('reason')}"
            )

    if rep.get("skipped_tables"):
        lines.append("")
        lines.append("### SQLite Metadata / Auxiliary Tables (Excluded from Data Union)")
        for st in rep["skipped_tables"]:
            lines.append(
                f"- Table `{st.get('table')}` (`{st.get('path')}`): role=`{st.get('table_role')}`, "
                f"cols=`{st.get('column_count')}`, rows=`{st.get('row_count')}` — {st.get('reason')}"
            )

    lines.extend(
        [
            "",
            "## 3. Field-Level Quality Inventory (Computed Directly from Cleaned Table on Disk)",
            "",
            "| Column | Type | Non-Empty | Empty/Null | Missing % | True Zero | ND | <LOD | >ULQ | Sentinel | Invalid/QC-Null | QC Flags | Unit Conv |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for f in rep["field_inventory"]:
        sb = f["semantic_breakdown"]
        inv_total = sb["invalid_excel_error"] + sb["invalid_parse"] + sb["qc_nullified"]
        lines.append(
            f"| `{f['column']}` | {f['dtype']} | {f['non_empty_count']} | {f['empty_null_count']} | "
            f"{f['missing_rate_pct']:.2f}% | {f['true_zero_count']} | {sb['not_detected']} | {sb['below_lod']} | "
            f"{sb['above_ulq']} | {sb['missing_sentinel']} | {inv_total} | {f['qc_violation_count']} | {f['unit_conversions_applied']} |"
        )

    if rep["per_metric_summary"]:
        lines.extend(
            [
                "",
                "## 4. Per-Metric Summary (Long Layout)",
                "",
                "| Metric | Target Unit | Units Observed | Kept | Valid | True Zero | ND | <LOD | Missing/Invalid | QC Violations | Descriptive Range |",
                "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for mname, ms in sorted(rep["per_metric_summary"].items()):
            rng = f"[{ms['descriptive_min']}, {ms['descriptive_max']}]" if ms["descriptive_min"] is not None else "n/a"
            lines.append(
                f"| `{mname}` | `{ms.get('target_unit') or '-'}` | `{', '.join(ms['units_observed']) or '-'}` | "
                f"{ms['kept_rows']} | {ms['valid_numeric']} | {ms['true_zero']} | {ms['not_detected']} | "
                f"{ms['below_lod']} | {ms['missing_or_invalid']} | {ms['qc_violations']} | {rng} |"
            )

    uc = rep["unit_conversion_summary"]
    dd = rep["deduplication_summary"]
    lines.extend(
        [
            "",
            "## 5. Unit Conversions & Deduplication",
            "",
            f"- Unit conversions: `{uc['successful_conversions']}` succeeded (all round-trip verified: `{uc['all_conversions_round_trip_ok']}`), `{uc['failed_or_unconverted']}` failed/unconverted.",
            f"- Exact duplicates: `{dd.get('exact_duplicate_groups', 0)}` group(s), `{dd.get('exact_duplicate_rows_removed', 0)}` row(s) removed.",
            f"- Keyless exact duplicates preserved (flagged for sensitivity): `{dd.get('keyless_exact_duplicate_groups', 0)}` group(s), `{dd.get('keyless_exact_duplicate_extra_rows', 0)}` extra row(s) (policy=`{rep.get('keyless_duplicate_policy', 'drop')}`).",
            f"- Consistent near-duplicates: `{dd.get('consistent_near_duplicate_groups', 0)}` group(s), `{dd.get('near_duplicate_rows_removed', 0)}` row(s) merged/removed.",
            f"- Primary-key conflicts: `{dd.get('pk_conflict_groups', 0)}` group(s), `{dd.get('conflict_isolated_rows', 0)}` row(s) isolated to `conflicts.csv`.",
            f"- Total audit log events: `{rep['change_log_summary']['total_events']}`.",
        ]
    )

    bah = rep.get("before_after_highlights") or {}
    k_sens = bah.get("keyless_duplicate_sensitivity") or {}
    if k_sens.get("has_exact_duplicates") and k_sens.get("per_numeric_column"):
        lines.extend(
            [
                "",
                "### Duplicate-Row Sensitivity Comparison (With All Rows vs Deduplicated)",
                "",
                f"- Policy applied: `{k_sens.get('policy_applied')}` (`with_all_rows_n={k_sens.get('with_all_rows_n')}` vs `deduplicated_n={k_sens.get('deduplicated_n')}`, `duplicate_extra_rows={k_sens.get('duplicate_extra_rows')}`).",
                "",
                "| Column | Mean (All Rows) | Mean (Deduplicated) | Rel Diff (%) | Median (All) | Median (Dedup) |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for row_s in k_sens["per_numeric_column"][:15]:
            lines.append(
                f"| `{row_s['column']}` | {row_s['mean_with_duplicates']} | {row_s['mean_deduplicated']} | "
                f"{row_s['rel_diff_mean_pct']:.4f}% | {row_s['median_with_duplicates']} | {row_s['median_deduplicated']} |"
            )

    s_sens = bah.get("suspected_sentinel_sensitivity") or []
    if s_sens:
        lines.extend(
            [
                "",
                "### Suspected Undeclared Sentinel Sensitivity (Preserved for Review vs Excluded)",
                "",
                "| Column | Suspected Value(s) | Flagged Rows | Mean (Preserved) | Mean (If Excluded) | Median (Preserved) | Median (If Excluded) |",
                "|---|---|---:|---:|---:|---:|---:|",
            ]
        )
        for ss_item in s_sens:
            w_st = ss_item["with_suspected_preserved"]
            wo_st = ss_item["if_suspected_excluded"]
            lines.append(
                f"| `{ss_item['column']}` | `{ss_item['suspected_sentinel_values']}` | {ss_item['flagged_rows']} | "
                f"{w_st['mean']} | {wo_st['mean']} | {w_st['median']} | {wo_st['median']} |"
            )

    lines.extend(
        [
            "",
            "## 6. Manual Review & Tripartite Limitation Disclosure",
            "",
            f"- Total manual review items: `{rep['manual_review_summary']['total_items']}`",
        ]
    )
    for issue, cnt in sorted(rep["manual_review_summary"]["by_issue"].items()):
        lines.append(f"  - `{issue}`: {cnt}")

    tri = rep.get("limitation_taxonomy") or {
        "missing_materials": [],
        "cannot_determine": [],
        "execution_failures": [],
    }
    lines.append("")
    lines.append("### 6.1 Missing Materials (`missing_materials`)")
    if tri["missing_materials"]:
        for item in tri["missing_materials"]:
            lines.append(f"- `{item.get('issue')}` (count={item.get('count', 1)}): {item.get('detail')}")
    else:
        lines.append("- None (0 items).")

    lines.append("")
    lines.append("### 6.2 Cannot Determine / Source Adjudication Required (`cannot_determine`)")
    if tri["cannot_determine"]:
        for item in tri["cannot_determine"]:
            lines.append(f"- `{item.get('issue')}` (count={item.get('count', 1)}): {item.get('detail')}")
    else:
        lines.append("- None (0 items).")

    lines.append("")
    lines.append("### 6.3 Execution Failures (`execution_failures`)")
    if tri["execution_failures"]:
        for item in tri["execution_failures"]:
            lines.append(f"- `{item.get('issue')}`: {item.get('detail')}")
    else:
        lines.append("- None (0 execution failures).")

    lines.extend(
        [
            "",
            "## 7. Downstream Readiness & Methodological Guardrails",
            "",
            "### Statistical Assumptions",
        ]
    )
    for g in rep["downstream_readiness"]["statistical_assumption_guardrails"]:
        lines.append(f"- {g}")

    lines.append("")
    lines.append("### Visualization & Chart Selection")
    for g in rep["downstream_readiness"]["chart_selection_guardrails"]:
        lines.append(f"- {g}")

    lines.extend(
        [
            "",
            "### Database Schema Readiness",
            "",
            "| Column | SQL Type Hint | Nullable Observed | Primary Key | Distinct Non-Empty |",
            "|---|---|---|---:|---:|",
        ]
    )
    for col_db in rep["downstream_readiness"]["database_schema_readiness"]:
        lines.append(
            f"| `{col_db['column']}` | `{col_db['sql_type_hint']}` | `{col_db['nullable_observed']}` | "
            f"`{col_db['in_primary_key']}` | {col_db['distinct_non_empty_count']} |"
        )

    lines.extend(
        [
            "",
            "## 8. Reproducibility",
            "",
            f"- Python version: `{rep['reproducibility']['python_version']}`",
            f"- Deterministic pipeline: `{rep['reproducibility']['deterministic']}`",
            f"- Rules configuration: `{rep['reproducibility']['rules_file']}`",
            f"- Re-run command: `{rep['reproducibility']['rerun_command']}`",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 2.5: Generate zero-drift quality report from disk artifacts.")
    parser.add_argument("--out-dir", required=True, help="Output directory produced by Stage 2.")
    args = parser.parse_args(argv)

    rep = build_quality_report(Path(args.out_dir))
    print(
        json.dumps(
            {
                "status": "ok",
                "cleaned_rows": rep["cleaned_table"]["row_count"],
                "partition_exact_match": rep["row_reconciliation"]["partition_exact_match"],
                "manual_review_items": rep["manual_review_summary"]["total_items"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
