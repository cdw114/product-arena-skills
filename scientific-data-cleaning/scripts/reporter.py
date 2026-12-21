"""Disk-reread zero-drift quality report generator with per-metric/unit stats and honest tripartite disclosure."""

from __future__ import annotations

import csv
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from io_probe import SKILL_NAME, SKILL_VERSION, digest_file, read_json, write_json


def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v).replace("|", "\\|").replace("\n", " ")


def recompute_disk_stats(
    cleaned_csv: Path,
    cleaned_rows_json: Path,
    output_cols: List[str],
    compiled_schema: List[Dict[str, Any]],
    *,
    long_val_col: Optional[str] = None,
    long_metric_col: Optional[str] = None,
) -> Tuple[int, Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """Independently re-read cleaned CSV + row metadata from disk; NEVER pool IDs, failed units, or mixed metrics."""
    with cleaned_csv.open("r", encoding="utf-8", newline="") as fh:
        csv_rows = list(csv.DictReader(fh))
    jrows = read_json(cleaned_rows_json)
    n = len(csv_rows)
    schema_by_col = {c["column"]: c for c in compiled_schema}

    col_stats: Dict[str, Dict[str, Any]] = {}
    for col in output_cols:
        dt = schema_by_col.get(col, {}).get("type", "string")
        vals = [str(r.get(col, "")) for r in csv_rows]
        non_empty = [v for v in vals if v != ""]
        entry: Dict[str, Any] = {
            "type": dt,
            "non_null_count": len(non_empty),
            "null_count": n - len(non_empty),
            "null_rate": round((n - len(non_empty)) / n, 6) if n else 0.0,
        }
        if dt == "id":
            entry["distinct_count"] = len(set(non_empty))
            entry["leading_zero_count"] = sum(1 for v in non_empty if len(v) >= 2 and v.startswith("0") and v.isdigit())
            col_stats[col] = entry
            continue
        if long_val_col and col == long_val_col:
            entry["pooled_statistics_withheld"] = "Long-table value column spans multiple metrics/units; see metric_unit_stats."
            col_stats[col] = entry
            continue
        if dt in ("number", "integer"):
            valid_nums: List[float] = []
            units_seen_all: Set[Optional[str]] = set()
            for cr, jr in zip(csv_rows, jrows):
                st = (jr.get("_cell_status") or {}).get(col)
                if st in ("valid_numeric", "true_zero"):
                    v = str(cr.get(col, ""))
                    if v != "":
                        fv = float(v)
                        if math.isfinite(fv):
                            valid_nums.append(fv)
                            units_seen_all.add((jr.get("_effective_unit") or {}).get(col))
            entry["valid_point_count"] = len(valid_nums)
            entry["effective_units"] = sorted(u for u in units_seen_all if u is not None)
            if valid_nums and len(units_seen_all) == 1:
                entry["mean"] = statistics.mean(valid_nums)
                entry["median"] = statistics.median(valid_nums)
                entry["sd"] = statistics.stdev(valid_nums) if len(valid_nums) > 1 else None
                entry["min"] = min(valid_nums)
                entry["max"] = max(valid_nums)
            elif len(units_seen_all) > 1:
                labels = sorted(u if u is not None else "(missing_unit)" for u in units_seen_all)
                entry["pooled_statistics_withheld"] = f"Multiple or incomplete units present: {labels}"
        col_stats[col] = entry

    metric_unit_stats: Dict[str, Any] = {}
    if long_val_col and long_metric_col:
        grouped: Dict[str, List[Tuple[Dict[str, str], Dict[str, Any]]]] = defaultdict(list)
        for cr, jr in zip(csv_rows, jrows):
            m = jr.get("_metric") or str(cr.get(long_metric_col, "")) or "UNKNOWN"
            grouped[m].append((cr, jr))
        for m, pairs in sorted(grouped.items()):
            valid_pts: List[float] = []
            units_valid_all: Set[Optional[str]] = set()
            st_counts = dict(Counter((jr.get("_cell_status") or {}).get(long_val_col, "unknown") for _, jr in pairs))
            for cr, jr in pairs:
                if (jr.get("_cell_status") or {}).get(long_val_col) in ("valid_numeric", "true_zero"):
                    v = str(cr.get(long_val_col, ""))
                    if v != "":
                        valid_pts.append(float(v))
                        units_valid_all.add((jr.get("_effective_unit") or {}).get(long_val_col))
            me: Dict[str, Any] = {
                "kept_rows": len(pairs),
                "valid_point_count": len(valid_pts),
                "units": sorted(u for u in units_valid_all if u is not None),
                "status_counts": st_counts,
            }
            if valid_pts and len(units_valid_all) == 1:
                me["mean"] = statistics.mean(valid_pts)
                me["median"] = statistics.median(valid_pts)
                me["sd"] = statistics.stdev(valid_pts) if len(valid_pts) > 1 else None
                me["min"] = min(valid_pts)
                me["max"] = max(valid_pts)
            elif len(units_valid_all) > 1:
                labels = sorted(u if u is not None else "(missing_unit)" for u in units_valid_all)
                me["pooled_statistics_withheld"] = f"Heterogeneous or missing units in metric '{m}': {labels}"
            metric_unit_stats[m] = me
    return n, col_stats, metric_unit_stats


def compose_report(
    plan: Dict[str, Any],
    catalog: Dict[str, Any],
    qsum: Dict[str, Any],
    unit_map: Dict[str, Any],
    dup_groups: Dict[str, Any],
    cleaned_csv_path: Path,
    cleaned_rows_json_path: Path,
) -> Tuple[Dict[str, Any], str]:
    """Deterministically build structured quality_report.json and byte-reproducible quality_report.md."""
    out_cols = list(qsum["output_columns"])
    compiled_schema = list(qsum.get("compiled_output_schema") or [])
    long_schema = plan.get("long_schema") or {}
    long_val_col = long_schema.get("value_column")
    long_metric_col = long_schema.get("metric_column")

    disk_n, disk_stats, metric_unit_stats = recompute_disk_stats(
        cleaned_csv_path,
        cleaned_rows_json_path,
        out_cols,
        compiled_schema,
        long_val_col=long_val_col,
        long_metric_col=long_metric_col,
    )
    rr = qsum["row_reconciliation"]
    mr_items = qsum.get("manual_review_items") or []
    mr_by_issue = dict(Counter(item.get("issue", "other") for item in mr_items))
    after_sum = qsum.get("after_stats") or {}

    missing_materials: List[Dict[str, Any]] = []
    cannot_determine: List[Dict[str, Any]] = []
    execution_failures: List[Dict[str, Any]] = []

    # Empty or header-only stacked inputs must be disclosed in missing_materials (I08/I16)
    empty_inputs = [tag for tag in plan["stack"] if catalog.get(tag, {}).get("empty_status") in ("empty_file", "header_only")]
    for tag in empty_inputs:
        missing_materials.append({"issue": "empty_input_source", "source": tag, "detail": f"Source '{tag}' has empty_status={catalog[tag]['empty_status']} (0 data rows)."})

    derived_cols = set((qsum.get("derived_columns") or {}).keys())
    for col in out_cols:
        if col in derived_cols:
            continue
        ast = after_sum.get(col) or {}
        if ast.get("all_null_source_column"):
            missing_materials.append({"issue": "all_null_source_column", "column": col, "detail": f"Source column '{col}' is 100% blank across all {rr['raw_data_rows']} stacked raw rows."})
        elif ast.get("no_quantifiable_point_values"):
            cannot_determine.append({"issue": "no_quantifiable_point_values", "column": col, "detail": f"Source column '{col}' provided non-blank tokens (e.g. ND/<LOD/sentinels) yielding 0 quantifiable point values."})

    for issue, cnt in sorted(mr_by_issue.items()):
        if issue in ("missing_primary_key", "ragged_overflow", "ragged_short", "control_or_replacement_char", "xlsx_uncached_formula"):
            missing_materials.append({"issue": issue, "count": cnt})
        elif issue == "requires_molecular_weight":
            missing_materials.append({"issue": "missing_molecular_weight", "count": cnt, "detail": "Molar <-> mass conversion requires explicit molecular_weight_g_mol not supplied in input materials."})
            cannot_determine.append({"issue": issue, "count": cnt})
        else:
            cannot_determine.append({"issue": issue, "count": cnt})
    for extra_mm in ((plan.get("report_options") or {}).get("missing_materials") or []):
        missing_materials.append(extra_mm if isinstance(extra_mm, dict) else {"issue": "declared_missing_material", "detail": str(extra_mm)})
    for label, osens in (qsum.get("outlier_sensitivity") or {}).items():
        cannot_determine.append({"issue": "advisory_iqr_outlier", "target": label, "count": osens["flagged_count"], "detail": "Retained in main cleaned table; sensitivity mean provided."})

    no_kept_from_nonempty = rr["raw_data_rows"] > 0 and disk_n == 0
    if no_kept_from_nonempty:
        cannot_determine.append(
            {
                "issue": "no_analysis_ready_rows_remaining",
                "raw_data_rows": rr["raw_data_rows"],
                "quarantined_rows": rr["quarantined_rows"],
                "conflict_isolated_rows": rr["conflict_isolated_rows"],
                "detail": f"0 cleaned rows remain out of {rr['raw_data_rows']} raw rows (quarantined={rr['quarantined_rows']}, conflict_isolated={rr['conflict_isolated_rows']}).",
            }
        )

    # Honest status: empty input OR 0 remaining cleaned rows (all quarantined / all conflict-isolated) -> partial unless allow_empty_output=true (I02/I08/I16/X47)
    rec_status = "completed"
    if execution_failures:
        rec_status = "failed"
    elif (empty_inputs or no_kept_from_nonempty) and not bool(plan.get("allow_empty_output", False)):
        rec_status = "partial"

    gran = qsum["guardrails"]["data_granularity"]
    schema_by_col = {c["column"]: c for c in compiled_schema}
    downstream = {
        "data_granularity": gran,
        "statistical_assumption_guardrails": (
            "Published aggregate table: do NOT infer raw subject-level population distributions or impute missing/censored/invalid source cells."
            if gran == "published_aggregate_table"
            else "Check subgroup n, normality, variance homogeneity, independence, and outlier/duplicate sensitivity before parametric inference."
        ),
        "chart_selection_guardrails": "Plot post-conversion units with explicit n, preserve censored/missing disclosures without zero-substitution, and avoid misleading truncated axes.",
        "database_schema_readiness": [
            {
                "column": c,
                "type": schema_by_col.get(c, {}).get("type", "string"),
                "unit": schema_by_col.get(c, {}).get("unit"),
                "non_null": disk_stats[c]["non_null_count"],
                "null_rate": disk_stats[c]["null_rate"],
            }
            for c in out_cols
        ],
    }

    rep_note = str((plan.get("report_options") or {}).get("note") or "").strip()
    report_doc = {
        "schema_version": "sdc-quality-report/v2.2",
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "case_id": plan["case_id"],
        "recommended_status": rec_status,
        "basis": plan["basis"],
        "report_note": rep_note or None,
        "guardrails": qsum["guardrails"],
        "derived_columns": qsum.get("derived_columns", {}),
        "cleaned_table": {
            "filename": qsum["cleaned_filename"],
            "row_count": disk_n,
            "column_count": len(out_cols),
            "columns": out_cols,
            "sha256": digest_file(cleaned_csv_path),
        },
        "row_reconciliation": rr,
        "raw_before_stats": qsum.get("raw_before_stats", {}),
        "column_stats": disk_stats,
        "metric_unit_stats": metric_unit_stats,
        "cell_status_counts_all_stacked": qsum.get("cell_status_counts_all_stacked", {}),
        "cell_status_counts_kept": qsum.get("cell_status_counts_kept", {}),
        "unit_conversions": {
            "total_count": unit_map.get("conversions_count", 0),
            "point_value_count": unit_map.get("point_value_conversions_count", 0),
            "censor_bound_count": unit_map.get("censor_bound_conversions_count", 0),
            "all_round_trip_ok": unit_map.get("all_round_trip_ok", True),
        },
        "deduplication": {
            "mode": dup_groups.get("mode"),
            "primary_key": dup_groups.get("primary_key", []),
            "on_conflict": dup_groups.get("on_conflict"),
            "groups_count": len(dup_groups.get("groups", [])),
            "keyless_extra_rows": dup_groups.get("keyless_extra_rows", 0),
        },
        "mirrors": qsum.get("mirrors", []),
        "outlier_sensitivity": qsum.get("outlier_sensitivity", {}),
        "keyless_dedup_sensitivity": qsum.get("keyless_dedup_sensitivity"),
        "manual_review_summary": {"total_items": len(mr_items), "by_issue": mr_by_issue, "items": mr_items},
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
        "downstream_readiness": downstream,
    }

    lines: List[str] = [
        f"# Data Quality & Cleaning Reconciliation Report (`{plan['case_id']}`)",
        "",
        f"- **Authority / Basis**: {plan['basis']}",
        f"- **Recommended Status**: `{rec_status}` | **Data Granularity**: `{gran}` | **Allow Imputation**: `{qsum['guardrails']['allow_imputation']}`",
        f"- **Cleaned Table**: `{qsum['cleaned_filename']}` (`{disk_n}` rows × `{len(out_cols)}` columns, SHA-256 `{report_doc['cleaned_table']['sha256'][:16]}...`)",
    ]
    if rep_note:
        lines.append(f"- **Revision Note**: {rep_note}")
    lines.extend(["", "## 1. Input Provenance & Storage/Encoding Audit", ""])
    for tag, meta in catalog.items():
        enc = meta.get("encoding_audit") or {}
        enc_desc = (
            f"encoding=`{enc.get('encoding')}`, bom=`{enc.get('bom')}`, post_decode_nul={enc.get('post_decode_nul_chars', 0)}, repl={enc.get('post_decode_replacement_chars', 0)}, ambiguous={enc.get('encoding_ambiguous', False)}"
            if enc
            else f"format=`{meta.get('format')}`"
        )
        lines.append(
            f"- **`{tag}`** (`{meta['file']}`): {meta['row_count']} data rows (`{meta.get('empty_status')}`), {enc_desc}, preamble={len(meta.get('preamble_lines', []))}, footers={len(meta.get('footer_lines', []))}, ragged={len(meta.get('ragged_rows', []))}, SHA-256 `{meta['sha256']}`"
        )
        if meta.get("tables"):
            for tn, ti in meta["tables"].items():
                if ti.get("mixed_typeof_columns"):
                    lines.append(f"  - SQLite `{tn}` mixed `typeof()` columns: `{ti['mixed_typeof_columns']}`")

    lines.extend(
        [
            "",
            "## 2. Row Partition Conservation",
            "",
            "| Stage / Disposition | Rows |",
            "|---|---:|",
            f"| Raw stacked data rows | {rr['raw_data_rows']} |",
            f"| Kept in cleaned table | {rr['cleaned_rows']} |",
            f"| Exact / unit-equivalent duplicates removed | {rr['exact_duplicate_removed']} |",
            f"| Primary-key conflicts isolated (`conflicts.csv`) | {rr['conflict_isolated_rows']} |",
            f"| Quarantined (`quarantine.csv`) | {rr['quarantined_rows']} |",
            f"| Partition sum (`exact_match={rr['partition_exact_match']}`) | {rr['partition_sum']} |",
            "",
            "## 3. Field-Level Quality Summary (Disk-Recomputed; Unweighted Table Check)",
            "",
            "| Column | Type | Non-Null | Null | Null Rate | Valid Pts | Mean | Median | SD | Min | Max |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for c in out_cols:
        st = disk_stats[c]
        lines.append(
            f"| {_fmt(c)} | {_fmt(st.get('type'))} | {st['non_null_count']} | {st['null_count']} | {st['null_rate']:.2%} | {_fmt(st.get('valid_point_count'))} | {_fmt(st.get('mean'))} | {_fmt(st.get('median'))} | {_fmt(st.get('sd'))} | {_fmt(st.get('min'))} | {_fmt(st.get('max'))} |"
        )

    if metric_unit_stats:
        lines.extend(
            [
                "",
                "### Per-Metric / Comparable-Unit Breakdown (Long Table; No Cross-Metric Pooling)",
                "",
                "| Metric | Kept Rows | Valid Pts | Units | Mean | Median | SD | Min | Max | Status Breakdown |",
                "|---|---:|---:|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        for m, ms in metric_unit_stats.items():
            lines.append(
                f"| {_fmt(m)} | {ms['kept_rows']} | {ms['valid_point_count']} | {_fmt(', '.join(ms['units']) or '—')} | {_fmt(ms.get('mean'))} | {_fmt(ms.get('median'))} | {_fmt(ms.get('sd'))} | {_fmt(ms.get('min'))} | {_fmt(ms.get('max'))} | {_fmt(ms['status_counts'])} |"
            )

    lines.extend(
        [
            "",
            "## 4. Units, Mirrors, Deduplication & Sensitivity",
            "",
            f"- **Unit Conversions**: {unit_map.get('conversions_count', 0)} total ({unit_map.get('point_value_conversions_count', 0)} point-value + {unit_map.get('censor_bound_conversions_count', 0)} censor-bound), `all_round_trip_ok={unit_map.get('all_round_trip_ok', True)}` (see `unit_mapping.json`).",
            f"- **Deduplication**: mode=`{dup_groups.get('mode')}`, primary_key=`{dup_groups.get('primary_key', [])}`, on_conflict=`{dup_groups.get('on_conflict')}`, groups={len(dup_groups.get('groups', []))}.",
        ]
    )
    for m in qsum.get("mirrors") or []:
        lines.append(f"- **Mirror Check (`{m['left']}` vs `{m['right']}`)**: `equal={m['equal']}` (left_only={m['left_only_count']}, right_only={m['right_only_count']}).")
    if qsum.get("keyless_dedup_sensitivity"):
        ks = qsum["keyless_dedup_sensitivity"]
        lines.append(f"- **Keyless Replicate Sensitivity**: preserved `{ks['preserved_rows']}` rows vs `{ks['deduplicated_rows']}` unique rows (`{ks['extra_duplicate_rows']}` exact replicate rows retained).")
    for label, osens in (qsum.get("outlier_sensitivity") or {}).items():
        lines.append(f"- **Advisory IQR Outliers (`{label}`)**: {osens['flagged_count']} row(s) flagged (`{osens['flagged_row_ids']}`), retained in main table; mean_all={osens['mean_all']} vs mean_without_flagged={osens['mean_without_flagged']}.")

    lines.extend(
        [
            "",
            "## 5. Limitations & Manual Review (Tripartite Disclosure)",
            "",
            f"- **Missing Materials**: {len(missing_materials)} item(s) — {missing_materials or 'None'}",
            f"- **Cannot Determine / Requires Review**: {len(cannot_determine)} item(s) — {cannot_determine or 'None'}",
            f"- **Execution Failures**: {len(execution_failures)} item(s) — {execution_failures or 'None'}",
            "",
            "## 6. Downstream Statistical & Visualization Readiness",
            "",
            f"- **Statistical Assumptions**: {downstream['statistical_assumption_guardrails']}",
            f"- **Chart Selection**: {downstream['chart_selection_guardrails']}",
        ]
    )
    return report_doc, "\n".join(lines) + "\n"


def run_report(run_dir: Path, plan: Dict[str, Any], out_dir: Path) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    catalog = read_json(run_dir / "ingest" / "catalog.json")
    qsum = read_json(run_dir / "clean" / "quality_summary.json")
    unit_map = read_json(run_dir / "clean" / "unit_mapping.json")
    dup_groups = read_json(run_dir / "clean" / "duplicate_groups.json")
    cleaned_csv = run_dir / "clean" / qsum["cleaned_filename"]
    cleaned_json = run_dir / "clean" / "cleaned_rows.json"

    rep_doc, md_text = compose_report(plan, catalog, qsum, unit_map, dup_groups, cleaned_csv, cleaned_json)
    write_json(out_dir / "quality_report.json", rep_doc)
    (out_dir / "quality_report.md").write_bytes(md_text.encode("utf-8"))
    return rep_doc
