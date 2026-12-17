"""Stage 2.6: Before/After Cleaning Summary, Pure-Stdlib SVG + Optional Matplotlib PNG
Diagnostics Charts, and Standalone Reproducibility Script Generator.

Pure Python 3.9+ standard library core. If matplotlib is available, also renders a
high-DPI PNG diagnostic chart with writable MPLCONFIGDIR and CJK-safe font fallback;
never crashes or degrades pipeline status when optional plotting libraries are absent.
"""

from __future__ import annotations

import csv
import html
import json
import math
import os
import statistics
import tempfile
import warnings
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from __init__ import SKILL_NAME, SKILL_VERSION
from encoding_io import load_table, sha256_file, write_json_utf8


def _read_csv_rows(path: Path) -> Tuple[List[str], List[Dict[str, str]]]:
    if not path.exists():
        return [], []
    with path.open("r", encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        return list(r.fieldnames or []), [dict(row) for row in r]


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


def _safe_float(val: str) -> Optional[float]:
    s = str(val or "").strip()
    if not s:
        return None
    s = s.replace("\u2212", "-").replace("\u2013", "-")
    try:
        fv = float(s)
        return fv if math.isfinite(fv) else None
    except ValueError:
        return None


def _numeric_stats(vals: List[float]) -> Dict[str, Optional[float]]:
    if not vals:
        return {"count": 0, "mean": None, "median": None, "std": None, "min": None, "max": None}
    n = len(vals)
    mean_v = sum(vals) / n
    med_v = statistics.median(vals)
    std_v = statistics.stdev(vals) if n >= 2 else 0.0
    return {
        "count": n,
        "mean": round(mean_v, 6),
        "median": round(med_v, 6),
        "std": round(std_v, 6),
        "min": round(min(vals), 6),
        "max": round(max(vals), 6),
    }


def _round_opt(val: Optional[float], ndigits: int = 6) -> Optional[float]:
    if val is None or not math.isfinite(val):
        return None
    return round(val, ndigits)


def build_before_after_summary(out_dir: Path) -> Dict[str, Any]:
    """Compute zero-drift before-vs-after cleaning statistics & sensitivity comparisons from disk."""
    out_dir = Path(out_dir)
    run_manifest = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))
    rules = json.loads((out_dir / "cleaning_rules.json").read_text(encoding="utf-8"))
    dup_groups = json.loads((out_dir / "duplicate_groups.json").read_text(encoding="utf-8"))
    unit_map = json.loads((out_dir / "unit_mapping.json").read_text(encoding="utf-8"))
    cell_audit = json.loads((out_dir / "cell_audit_summary.json").read_text(encoding="utf-8"))

    cleaned_filename = run_manifest["cleaned_filename"]
    cleaned_headers, cleaned_rows = _read_csv_rows(out_dir / cleaned_filename)
    _, audit_rows = _read_csv_rows(out_dir / "cleaned_audit_rows.csv")
    change_log = _read_jsonl(out_dir / "change_log.jsonl")

    canonical_cols = list(run_manifest["canonical_columns"])
    columns_cfg = rules.get("columns", {})
    io_opt = rules.get("io_options", {})

    # Re-load raw input rows with the same header mapping used during cleaning.
    header_map_by_table: Dict[str, Dict[str, str]] = {}
    for hm in run_manifest.get("header_mappings", []):
        header_map_by_table.setdefault(hm["table_id"], {})[hm["raw_header"]] = hm["canonical_header"]

    raw_rows_canon: List[Dict[str, str]] = []
    sqlite_mixed_cols: List[Dict[str, Any]] = []
    for inp in rules.get("inputs", []):
        tid = str(inp.get("table_id", "primary"))
        tpath = Path(str(inp["path"]))
        if not tpath.exists():
            continue
        loaded = load_table(
            tpath,
            sheet=inp.get("sheet"),
            delimiter=inp.get("delimiter"),
            encoding=inp.get("encoding"),
            repair_mojibake=bool(io_opt.get("repair_mojibake", True)),
            skip_preamble=bool(io_opt.get("skip_preamble", True)),
            detect_footers=bool(io_opt.get("detect_footers", True)),
            sqlite_table=inp.get("sqlite_table"),
        )
        typeof_audit = loaded.get("encoding_info", {}).get("sqlite_typeof_audit")
        if isinstance(typeof_audit, dict) and typeof_audit.get("mixed_columns"):
            sqlite_mixed_cols.append(
                {
                    "table_id": tid,
                    "sqlite_table": typeof_audit.get("table"),
                    "mixed_columns": typeof_audit.get("mixed_columns", []),
                    "total_text_in_numeric_cells": typeof_audit.get("total_text_in_numeric_cells", 0),
                }
            )
        tmap = header_map_by_table.get(tid, {})
        for r in loaded["rows"]:
            mapped = {}
            for rh, rv in r["raw_cells"].items():
                mapped[tmap.get(rh, rh)] = rv
            raw_rows_canon.append(mapped)

    raw_n = len(raw_rows_canon) if raw_rows_canon else len(audit_rows)
    clean_n = len(cleaned_rows)

    # Count modified cells per column from change_log.
    modified_pairs_by_col: Dict[str, Set[int]] = {}
    for ev in change_log:
        c = ev.get("column")
        rid = ev.get("raw_row_id")
        if c and rid is not None:
            modified_pairs_by_col.setdefault(str(c), set()).add(int(rid))

    # Count suspected sentinels per column.
    susp_by_col: Dict[str, List[float]] = {}
    for ev in cell_audit.get("suspected_sentinels", []):
        fv = _safe_float(str(ev.get("value", "")))
        if fv is not None:
            susp_by_col.setdefault(str(ev["column"]), []).append(fv)

    missing_tokens_low = {
        tok.strip().lower()
        for grp in ("not_detected", "below_lod_tokens", "missing_explicit", "excel_errors")
        for tok in rules.get("sentinels", {}).get(grp, [])
    }

    col_sem = cell_audit.get("column_semantic_summary", {})
    per_column_comparison: List[Dict[str, Any]] = []
    numeric_cols_list: List[str] = []

    for col in canonical_cols:
        cspec = columns_cfg.get(col, {})
        dtype = cspec.get("dtype", "string")
        is_num = dtype in ("integer", "float", "decimal", "number") or (
            rules.get("long_schema", {}).get("value_column") == col and bool(rules.get("metrics"))
        )
        if is_num:
            numeric_cols_list.append(col)

        raw_vals = [r.get(col, "") for r in raw_rows_canon]
        raw_non_empty = sum(1 for v in raw_vals if str(v).strip() != "")
        raw_empty = len(raw_vals) - raw_non_empty
        raw_miss_pct = round((raw_empty / len(raw_vals)) * 100.0, 4) if raw_vals else 0.0
        raw_tok_missing = sum(1 for v in raw_vals if str(v).strip().lower() in missing_tokens_low)
        raw_nums: List[float] = []
        raw_zeros = 0
        if is_num:
            for v in raw_vals:
                fv = _safe_float(v)
                if fv is not None:
                    raw_nums.append(fv)
                    if fv == 0.0:
                        raw_zeros += 1

        clean_vals = [r.get(col, "") for r in cleaned_rows]
        clean_non_empty = sum(1 for v in clean_vals if v != "")
        clean_empty = clean_n - clean_non_empty
        clean_miss_pct = round((clean_empty / clean_n) * 100.0, 4) if clean_n else 0.0
        clean_nums: List[float] = []
        clean_zeros = 0
        if is_num:
            for v in clean_vals:
                if v != "":
                    fv = _safe_float(v)
                    if fv is not None:
                        clean_nums.append(fv)
                        if fv == 0.0:
                            clean_zeros += 1

        before_stats = _numeric_stats(raw_nums)
        after_stats = _numeric_stats(clean_nums)
        kept_st = col_sem.get(col, {}).get("kept_status_counts", {})
        sem_info = col_sem.get(col, {})
        unit_conv_col = sum(
            1 for u in unit_map.get("entries", []) if u.get("column") == col and u.get("converted_value") is not None
        )

        mean_delta = None
        if before_stats["mean"] is not None and after_stats["mean"] is not None:
            mean_delta = _round_opt(after_stats["mean"] - before_stats["mean"])
        med_delta = None
        if before_stats["median"] is not None and after_stats["median"] is not None:
            med_delta = _round_opt(after_stats["median"] - before_stats["median"])

        per_column_comparison.append(
            {
                "column": col,
                "dtype": dtype,
                "target_unit": cspec.get("target_unit"),
                "before": {
                    "total_rows": len(raw_vals),
                    "non_empty_count": raw_non_empty,
                    "empty_count": raw_empty,
                    "missing_rate_pct": raw_miss_pct,
                    "missing_or_error_token_count": raw_tok_missing,
                    "true_zero_count": raw_zeros,
                    "numeric_stats": before_stats,
                },
                "after": {
                    "total_rows": clean_n,
                    "non_empty_count": clean_non_empty,
                    "empty_count": clean_empty,
                    "missing_rate_pct": clean_miss_pct,
                    "true_zero_count": clean_zeros,
                    "not_detected_count": kept_st.get("not_detected", 0),
                    "below_lod_count": kept_st.get("below_lod", 0),
                    "above_ulq_count": kept_st.get("above_ulq", 0),
                    "declared_sentinel_nulled_count": kept_st.get("missing_sentinel", 0),
                    "suspected_sentinel_flagged_count": len(susp_by_col.get(col, [])),
                    "qc_violation_count": sem_info.get("kept_qc_violation_count", 0),
                    "advisory_extreme_count": sem_info.get("kept_advisory_extreme_count", 0),
                    "unit_conversions_applied": unit_conv_col,
                    "numeric_stats": after_stats,
                },
                "delta": {
                    "missing_rate_delta_pct": round(clean_miss_pct - raw_miss_pct, 4),
                    "mean_delta": mean_delta,
                    "median_delta": med_delta,
                    "cells_modified_count": len(modified_pairs_by_col.get(col, set())),
                },
            }
        )

    # Sensitivity comparison for exact duplicate rows (keyless preserved OR exact duplicates removed).
    dup_counts = dup_groups.get("counts", {})
    keyless_policy = dup_groups.get("keyless_duplicate_policy", "drop")
    keyless_groups = dup_groups.get("keyless_exact_duplicates_preserved", [])
    exact_removed_groups = dup_groups.get("exact_duplicates", [])

    keyless_duplicate_sensitivity: Dict[str, Any] = {
        "policy_applied": keyless_policy,
        "has_exact_duplicates": bool(keyless_groups or exact_removed_groups),
        "duplicate_groups_count": len(keyless_groups) if keyless_groups else len(exact_removed_groups),
        "duplicate_extra_rows": (
            dup_counts.get("keyless_exact_duplicate_extra_rows", 0)
            if keyless_groups
            else dup_counts.get("exact_duplicate_rows_removed", 0)
        ),
        "with_all_rows_n": clean_n if keyless_groups else (clean_n + dup_counts.get("exact_duplicate_rows_removed", 0)),
        "deduplicated_n": (
            clean_n - dup_counts.get("keyless_exact_duplicate_extra_rows", 0)
            if keyless_groups
            else clean_n
        ),
        "per_numeric_column": [],
    }

    if keyless_groups and cleaned_rows:
        # Compare all kept rows vs unique canonical tuples.
        seen_sigs: Set[Tuple[str, ...]] = set()
        dedup_view: List[Dict[str, str]] = []
        for r in cleaned_rows:
            sig = tuple(r.get(c, "") for c in canonical_cols)
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                dedup_view.append(r)
        keyless_duplicate_sensitivity["deduplicated_n"] = len(dedup_view)
        for col in numeric_cols_list:
            v_all = [fv for r in cleaned_rows if (fv := _safe_float(r.get(col, ""))) is not None]
            v_ded = [fv for r in dedup_view if (fv := _safe_float(r.get(col, ""))) is not None]
            st_all = _numeric_stats(v_all)
            st_ded = _numeric_stats(v_ded)
            if st_all["mean"] is not None and st_ded["mean"] is not None:
                abs_d = abs(st_all["mean"] - st_ded["mean"])
                rel_d = (abs_d / abs(st_all["mean"]) * 100.0) if abs(st_all["mean"]) > 1e-12 else 0.0
                keyless_duplicate_sensitivity["per_numeric_column"].append(
                    {
                        "column": col,
                        "mean_with_duplicates": st_all["mean"],
                        "mean_deduplicated": st_ded["mean"],
                        "abs_diff_mean": round(abs_d, 6),
                        "rel_diff_mean_pct": round(rel_d, 4),
                        "median_with_duplicates": st_all["median"],
                        "median_deduplicated": st_ded["median"],
                        "std_with_duplicates": st_all["std"],
                        "std_deduplicated": st_ded["std"],
                    }
                )
    elif exact_removed_groups and cleaned_rows:
        # Reconstruct pre-dedup kept view using duplicate group multiplicities (exact copies of survivor).
        kept_ids = [int(ar["raw_row_id"]) for ar in audit_rows if ar.get("disposition") == "kept"]
        row_by_rid = dict(zip(kept_ids, cleaned_rows))
        expanded_rows = list(cleaned_rows)
        for grp in exact_removed_groups:
            surv = row_by_rid.get(int(grp.get("survivor_raw_row_id", -1)))
            if surv is not None:
                for _ in grp.get("dropped_raw_row_ids", []):
                    expanded_rows.append(surv)
        keyless_duplicate_sensitivity["with_all_rows_n"] = len(expanded_rows)
        keyless_duplicate_sensitivity["deduplicated_n"] = len(cleaned_rows)
        for col in numeric_cols_list:
            v_all = [fv for r in expanded_rows if (fv := _safe_float(r.get(col, ""))) is not None]
            v_ded = [fv for r in cleaned_rows if (fv := _safe_float(r.get(col, ""))) is not None]
            st_all = _numeric_stats(v_all)
            st_ded = _numeric_stats(v_ded)
            if st_all["mean"] is not None and st_ded["mean"] is not None:
                abs_d = abs(st_all["mean"] - st_ded["mean"])
                rel_d = (abs_d / abs(st_all["mean"]) * 100.0) if abs(st_all["mean"]) > 1e-12 else 0.0
                keyless_duplicate_sensitivity["per_numeric_column"].append(
                    {
                        "column": col,
                        "mean_with_duplicates": st_all["mean"],
                        "mean_deduplicated": st_ded["mean"],
                        "abs_diff_mean": round(abs_d, 6),
                        "rel_diff_mean_pct": round(rel_d, 4),
                        "median_with_duplicates": st_all["median"],
                        "median_deduplicated": st_ded["median"],
                        "std_with_duplicates": st_all["std"],
                        "std_deduplicated": st_ded["std"],
                    }
                )

    # Suspected sentinel sensitivity comparison (preserved vs excluded).
    suspected_sentinel_sensitivity: List[Dict[str, Any]] = []
    for col, susp_vals in sorted(susp_by_col.items()):
        susp_set = set(susp_vals)
        v_with = [fv for r in cleaned_rows if (fv := _safe_float(r.get(col, ""))) is not None]
        v_without = [fv for fv in v_with if fv not in susp_set]
        st_with = _numeric_stats(v_with)
        st_without = _numeric_stats(v_without)
        suspected_sentinel_sensitivity.append(
            {
                "column": col,
                "suspected_sentinel_values": sorted(susp_set),
                "flagged_rows": len(susp_vals),
                "with_suspected_preserved": st_with,
                "if_suspected_excluded": st_without,
            }
        )

    ra = run_manifest["row_accounting"]
    summary: Dict[str, Any] = {
        "schema_version": "sdc-before-after-summary/v1",
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "case_id": run_manifest["case_id"],
        "cleaned_filename": cleaned_filename,
        "row_counts": {
            "raw_data_rows": raw_n,
            "cleaned_rows": clean_n,
            "exact_duplicate_removed": ra.get("exact_duplicate_removed", 0),
            "near_duplicate_removed": ra.get("near_duplicate_removed", 0),
            "quarantined_rows": ra.get("quarantined", 0),
            "conflict_isolated_rows": ra.get("conflict_isolated", 0),
            "keyless_exact_duplicate_groups": dup_counts.get("keyless_exact_duplicate_groups", 0),
            "keyless_exact_duplicate_extra_rows": dup_counts.get("keyless_exact_duplicate_extra_rows", 0),
            "retention_rate_pct": round((clean_n / raw_n) * 100.0, 2) if raw_n > 0 else 0.0,
        },
        "storage_and_schema_summary": {
            "input_tables_count": len(run_manifest.get("inputs", [])),
            "skipped_sheets_count": len(run_manifest.get("skipped_sheets", [])),
            "skipped_tables_count": len(run_manifest.get("skipped_tables", [])),
            "mojibake_repairs_count": sum(d.get("mojibake_repair_count", 0) for d in run_manifest.get("storage_diagnostics", [])),
            "ragged_rows_count": sum(len(d.get("ragged_rows", [])) for d in run_manifest.get("storage_diagnostics", [])),
            "sqlite_mixed_storage_tables": sqlite_mixed_cols,
            "unit_conversions_ok": unit_map.get("successful_conversions", 0),
            "unit_conversions_failed": unit_map.get("failed_or_unconverted", 0),
            "change_log_events": len(change_log),
            "inferred_rules_count": len(run_manifest.get("inferred_rules_audit", [])),
        },
        "per_column_comparison": per_column_comparison,
        "keyless_duplicate_sensitivity": keyless_duplicate_sensitivity,
        "suspected_sentinel_sensitivity": suspected_sentinel_sensitivity,
    }
    write_json_utf8(out_dir / "before_after_summary.json", summary)
    return summary


def _truncate_label(s: str, max_len: int = 24) -> str:
    s = str(s or "")
    return s if len(s) <= max_len else (s[: max_len - 1] + "…")


def _select_plot_columns(per_col: List[Dict[str, Any]], max_cols: int = 10) -> List[Dict[str, Any]]:
    def _score(item: Dict[str, Any]) -> Tuple[float, float, int]:
        b_miss = float(item["before"]["missing_rate_pct"])
        a_miss = float(item["after"]["missing_rate_pct"])
        anom = (
            item["after"]["not_detected_count"]
            + item["after"]["below_lod_count"]
            + item["after"]["declared_sentinel_nulled_count"]
            + item["after"]["suspected_sentinel_flagged_count"]
            + item["after"]["qc_violation_count"]
            + item["after"]["advisory_extreme_count"]
            + item["after"]["unit_conversions_applied"]
            + item["delta"]["cells_modified_count"]
        )
        return (1.0 if (b_miss > 0 or a_miss > 0 or anom > 0) else 0.0, max(b_miss, a_miss) + anom * 0.5, item["delta"]["cells_modified_count"])

    ranked = sorted(per_col, key=_score, reverse=True)
    chosen = ranked[:max_cols]
    # Preserve original table order among chosen columns.
    chosen_names = {c["column"] for c in chosen}
    return [c for c in per_col if c["column"] in chosen_names]


def _render_diagnostics_svg(summary: Dict[str, Any], svg_path: Path) -> str:
    """Pure Python stdlib 2-panel SVG diagnostic dashboard (zero external dependencies)."""
    rc = summary["row_counts"]
    ss = summary["storage_and_schema_summary"]
    cols = _select_plot_columns(summary["per_column_comparison"], max_cols=10)

    w = 1080
    panel_b_rows = max(len(cols), 1)
    h = max(560, 290 + panel_b_rows * 34 + 90)

    display_id = str(summary["case_id"])
    if display_id in ("unknown_case", "standalone_case", ""):
        display_id = str(summary.get("cleaned_filename") or "cleaned_data.csv")
    esc = html.escape
    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<defs><style>'
        'text { font-family: "DejaVu Sans", "Noto Sans CJK SC", "Microsoft YaHei", Arial, sans-serif; fill: #1E293B; }'
        '.title { font-size: 18px; font-weight: 700; }'
        '.subtitle { font-size: 12px; fill: #475569; }'
        '.sec { font-size: 14px; font-weight: 700; fill: #0F172A; }'
        '.lbl { font-size: 11.5px; fill: #334155; }'
        '.val { font-size: 11px; font-weight: 600; fill: #0F172A; }'
        '.kpi-num { font-size: 20px; font-weight: 700; fill: #0F172A; }'
        '.kpi-lbl { font-size: 11px; fill: #64748B; }'
        '</style></defs>',
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="#FFFFFF"/>',
        f'<text x="28" y="34" class="title">Scientific Data Cleaning Diagnostics — {esc(display_id)}</text>',
        (
            f'<text x="28" y="54" class="subtitle">'
            f'Raw rows: {rc["raw_data_rows"]} | Cleaned kept: {rc["cleaned_rows"]} ({rc["retention_rate_pct"]:.1f}%) | '
            f'Unit conv: {ss["unit_conversions_ok"]} ok / {ss["unit_conversions_failed"]} err | '
            f'Audit events: {ss["change_log_events"]} | Skipped sheets/tables: {ss["skipped_sheets_count"] + ss["skipped_tables_count"]}'
            f'</text>'
        ),
    ]

    # Panel A: Row Disposition & Deduplication Breakdown
    parts.append('<rect x="24" y="70" width="1032" height="175" rx="8" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1"/>')
    parts.append('<text x="40" y="94" class="sec">A. Row Partition &amp; Deduplication Breakdown</text>')

    bars_a = [
        ("Raw Input Rows", rc["raw_data_rows"], "#334155"),
        ("Cleaned Kept Rows", rc["cleaned_rows"], "#1D6F42"),
        ("Exact Dups Removed", rc["exact_duplicate_removed"], "#2563EB"),
        ("Keyless Dups Preserved (Flagged)", rc["keyless_exact_duplicate_extra_rows"], "#0891B2"),
        ("Near-Dups Merged", rc["near_duplicate_removed"], "#7C3AED"),
        ("Quarantined / Conflicts Isolated", rc["quarantined_rows"] + rc["conflict_isolated_rows"], "#DC2626"),
    ]
    max_a = max([b[1] for b in bars_a] + [1])
    bar_x0 = 265
    bar_max_w = 680
    for idx, (label, val, color) in enumerate(bars_a):
        y = 108 + idx * 21
        bw = max(2, int((val / max_a) * bar_max_w)) if val > 0 else 0
        pct = (val / rc["raw_data_rows"] * 100.0) if rc["raw_data_rows"] > 0 else 0.0
        parts.append(f'<text x="255" y="{y + 12}" text-anchor="end" class="lbl">{esc(label)}</text>')
        parts.append(f'<rect x="{bar_x0}" y="{y}" width="{bar_max_w}" height="14" rx="3" fill="#E2E8F0"/>')
        if bw > 0:
            parts.append(f'<rect x="{bar_x0}" y="{y}" width="{bw}" height="14" rx="3" fill="{color}"/>')
        parts.append(f'<text x="{bar_x0 + bar_max_w + 10}" y="{y + 12}" class="val">{val} ({pct:.1f}%)</text>')

    # Panel B: Per-Column Missingness (Before vs After) & Audit Activity
    by0 = 264
    bh = h - by0 - 24
    parts.append(f'<rect x="24" y="{by0}" width="1032" height="{bh}" rx="8" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1"/>')
    parts.append(f'<text x="40" y="{by0 + 24}" class="sec">B. Per-Column Missing Rate (Before vs After) &amp; Anomaly Flags</text>')

    # Legend
    parts.append(f'<rect x="640" y="{by0 + 12}" width="12" height="10" rx="2" fill="#94A3B8"/>')
    parts.append(f'<text x="657" y="{by0 + 21}" class="lbl">Raw Empty %</text>')
    parts.append(f'<rect x="752" y="{by0 + 12}" width="12" height="10" rx="2" fill="#0F766E"/>')
    parts.append(f'<text x="769" y="{by0 + 21}" class="lbl">Cleaned Null %</text>')
    parts.append(f'<rect x="875" y="{by0 + 12}" width="12" height="10" rx="2" fill="#D97706"/>')
    parts.append(f'<text x="892" y="{by0 + 21}" class="lbl">Flagged / Mod Cells</text>')

    col_bar_x0 = 240
    col_bar_w = 500
    for idx, c in enumerate(cols):
        y = by0 + 44 + idx * 34
        b_pct = float(c["before"]["missing_rate_pct"])
        a_pct = float(c["after"]["missing_rate_pct"])
        bw = int((min(b_pct, 100.0) / 100.0) * col_bar_w)
        aw = int((min(a_pct, 100.0) / 100.0) * col_bar_w)
        flags_n = (
            c["after"]["not_detected_count"]
            + c["after"]["below_lod_count"]
            + c["after"]["declared_sentinel_nulled_count"]
            + c["after"]["suspected_sentinel_flagged_count"]
            + c["after"]["qc_violation_count"]
            + c["after"]["advisory_extreme_count"]
        )
        mod_n = c["delta"]["cells_modified_count"]
        lbl = _truncate_label(c["column"], 26)
        parts.append(f'<text x="230" y="{y + 15}" text-anchor="end" class="lbl">{esc(lbl)}</text>')
        parts.append(f'<rect x="{col_bar_x0}" y="{y}" width="{col_bar_w}" height="10" rx="2" fill="#E2E8F0"/>')
        if bw > 0:
            parts.append(f'<rect x="{col_bar_x0}" y="{y}" width="{max(2, bw)}" height="10" rx="2" fill="#94A3B8"/>')
        parts.append(f'<rect x="{col_bar_x0}" y="{y + 12}" width="{col_bar_w}" height="10" rx="2" fill="#E2E8F0"/>')
        if aw > 0:
            parts.append(f'<rect x="{col_bar_x0}" y="{y + 12}" width="{max(2, aw)}" height="10" rx="2" fill="#0F766E"/>')
        note = f'{b_pct:.1f}% -> {a_pct:.1f}% | flags={flags_n}, mod={mod_n}'
        parts.append(f'<text x="{col_bar_x0 + col_bar_w + 12}" y="{y + 16}" class="val">{esc(note)}</text>')

    parts.append("</svg>\n")
    svg_text = "\n".join(parts)
    svg_path.write_bytes(svg_text.encode("utf-8"))
    return svg_path.name


def _choose_matplotlib_fonts(fm: Any) -> List[str]:
    available = {f.name for f in fm.fontManager.ttflist}
    preferred = [
        "Microsoft YaHei",
        "Noto Sans CJK SC",
        "Noto Sans SC",
        "SimHei",
        "WenQuanYi Micro Hei",
        "PingFang SC",
        "DejaVu Sans",
        "Arial",
    ]
    chosen = [name for name in preferred if name in available]
    if "DejaVu Sans" not in chosen:
        chosen.append("DejaVu Sans")
    return chosen


def _render_diagnostics_png(summary: Dict[str, Any], png_path: Path, work_dir: Optional[Path] = None) -> Tuple[bool, str]:
    """Render high-DPI PNG diagnostic chart if matplotlib is installed; graceful fallback otherwise."""
    cfg_dir = (Path(work_dir) / ".mplconfig") if work_dir else (Path(tempfile.gettempdir()) / "sdc_mplconfig")
    try:
        cfg_dir.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("MPLCONFIGDIR", str(cfg_dir))
    except Exception:
        pass

    try:
        import matplotlib  # type: ignore

        matplotlib.use("Agg")
        import matplotlib.font_manager as fm  # type: ignore
        import matplotlib.pyplot as plt  # type: ignore
        from matplotlib.ticker import MaxNLocator  # type: ignore
    except Exception:
        return False, "matplotlib_unavailable"

    try:
        fonts = _choose_matplotlib_fonts(fm)
        rc = summary["row_counts"]
        ss = summary["storage_and_schema_summary"]
        cols = _select_plot_columns(summary["per_column_comparison"], max_cols=10)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            plt.rcParams["font.sans-serif"] = fonts
            plt.rcParams["axes.unicode_minus"] = False

            fig_h = max(6.2, 3.6 + 0.42 * max(len(cols), 3))
            fig, (ax1, ax2) = plt.subplots(
                2,
                1,
                figsize=(10.5, fig_h),
                dpi=200,
                gridspec_kw={"height_ratios": [1.0, max(1.35, 0.28 * max(len(cols), 4))]},
            )
            fig.patch.set_facecolor("#FFFFFF")

            # Panel A: Row Partition & Deduplication
            labels_a = [
                "Raw Input Rows",
                "Cleaned Kept Rows",
                "Exact Dups Removed",
                "Keyless Dups Preserved",
                "Near-Dups Merged",
                "Quarantined / Conflicts",
            ]
            vals_a = [
                rc["raw_data_rows"],
                rc["cleaned_rows"],
                rc["exact_duplicate_removed"],
                rc["keyless_exact_duplicate_extra_rows"],
                rc["near_duplicate_removed"],
                rc["quarantined_rows"] + rc["conflict_isolated_rows"],
            ]
            colors_a = ["#334155", "#1D6F42", "#2563EB", "#0891B2", "#7C3AED", "#DC2626"]
            y_pos = list(range(len(labels_a)))
            ax1.barh(y_pos, vals_a, color=colors_a, height=0.62, edgecolor="none")
            ax1.set_yticks(y_pos)
            ax1.set_yticklabels(labels_a, fontsize=9.5, color="#1E293B")
            ax1.invert_yaxis()
            max_va = max(vals_a + [1])
            ax1.set_xlim(0, max_va * 1.24)
            ax1.xaxis.set_major_locator(MaxNLocator(integer=True))
            ax1.grid(axis="x", linestyle="--", alpha=0.35, color="#94A3B8")
            ax1.set_axisbelow(True)
            ax1.spines["top"].set_visible(False)
            ax1.spines["right"].set_visible(False)
            ax1.set_title("A. Row Partition & Deduplication Breakdown", loc="left", fontsize=11, fontweight="bold", pad=8)
            for idx, v in enumerate(vals_a):
                pct = (v / rc["raw_data_rows"] * 100.0) if rc["raw_data_rows"] > 0 else 0.0
                ax1.text(v + max_va * 0.015, idx, f"{v} ({pct:.1f}%)", va="center", ha="left", fontsize=9, fontweight="bold", color="#0F172A")

            # Panel B: Per-Column Missingness Before vs After + Anomaly Annotations
            if cols:
                c_labels = [_truncate_label(c["column"], 26) for c in cols]
                b_vals = [float(c["before"]["missing_rate_pct"]) for c in cols]
                a_vals = [float(c["after"]["missing_rate_pct"]) for c in cols]
                y2 = list(range(len(cols)))
                bar_h = 0.34
                ax2.barh([y - bar_h / 2 for y in y2], b_vals, height=bar_h, color="#94A3B8", label="Raw Empty (%)")
                ax2.barh([y + bar_h / 2 for y in y2], a_vals, height=bar_h, color="#0F766E", label="Cleaned Null (%)")
                ax2.set_yticks(y2)
                ax2.set_yticklabels(c_labels, fontsize=9, color="#1E293B")
                ax2.invert_yaxis()
                max_pct = max(b_vals + a_vals + [10.0])
                ax2.set_xlim(0, min(145.0, max(max_pct * 1.55, 30.0)))
                ax2.set_xlabel("Missing / Null Rate (%)", fontsize=9.5, color="#334155")
                ax2.grid(axis="x", linestyle="--", alpha=0.35, color="#94A3B8")
                ax2.set_axisbelow(True)
                ax2.spines["top"].set_visible(False)
                ax2.spines["right"].set_visible(False)
                ax2.legend(loc="upper right", frameon=True, facecolor="#FFFFFF", edgecolor="#CBD5E1", fontsize=8.5)
                ax2.set_title("B. Per-Column Missingness (Before vs After) & Audit Activity", loc="left", fontsize=11, fontweight="bold", pad=8)

                x_span = ax2.get_xlim()[1]
                for idx, c in enumerate(cols):
                    flags_n = (
                        c["after"]["not_detected_count"]
                        + c["after"]["below_lod_count"]
                        + c["after"]["declared_sentinel_nulled_count"]
                        + c["after"]["suspected_sentinel_flagged_count"]
                        + c["after"]["qc_violation_count"]
                        + c["after"]["advisory_extreme_count"]
                    )
                    mod_n = c["delta"]["cells_modified_count"]
                    right_x = max(b_vals[idx], a_vals[idx]) + x_span * 0.015
                    ax2.text(
                        right_x,
                        idx,
                        f"{b_vals[idx]:.1f}% -> {a_vals[idx]:.1f}% | flags={flags_n}, mod={mod_n}",
                        va="center",
                        ha="left",
                        fontsize=8.3,
                        color="#0F172A",
                    )
            else:
                ax2.text(0.5, 0.5, "No columns available for profiling.", ha="center", va="center", fontsize=10)
                ax2.axis("off")

            display_id = str(summary["case_id"])
            if display_id in ("unknown_case", "standalone_case", ""):
                display_id = str(summary.get("cleaned_filename") or "cleaned_data.csv")
            suptitle = f"Scientific Data Cleaning Diagnostics — {display_id}"
            subtitle = (
                f"Retention: {rc['cleaned_rows']}/{rc['raw_data_rows']} ({rc['retention_rate_pct']:.1f}%)  |  "
                f"Unit Conv: {ss['unit_conversions_ok']} ok / {ss['unit_conversions_failed']} err  |  "
                f"Audit Events: {ss['change_log_events']}  |  "
                f"Skipped Sheets/Tables: {ss['skipped_sheets_count'] + ss['skipped_tables_count']}"
            )
            fig.suptitle(suptitle, fontsize=13, fontweight="bold", color="#0F172A", y=0.985)
            fig.text(0.5, 0.945, subtitle, ha="center", va="top", fontsize=9.2, color="#475569")
            fig.tight_layout(rect=[0.01, 0.01, 0.99, 0.92])
            fig.savefig(png_path, dpi=200, facecolor="#FFFFFF")
            plt.close(fig)
        return True, "ok"
    except Exception as exc:
        return False, f"matplotlib_render_skipped:{type(exc).__name__}"


def render_diagnostics_plots(
    out_dir: Path,
    summary: Dict[str, Any],
    *,
    work_dir: Optional[Path] = None,
    emit_png: bool = True,
) -> Dict[str, Any]:
    """Generate pure-stdlib SVG (always) and optional matplotlib PNG (graceful fallback)."""
    out_dir = Path(out_dir)
    svg_path = out_dir / "cleaning_diagnostics.svg"
    _render_diagnostics_svg(summary, svg_path)

    png_file: Optional[str] = None
    png_status = "disabled"
    if emit_png:
        png_path = out_dir / "cleaning_diagnostics.png"
        ok, status_msg = _render_diagnostics_png(summary, png_path, work_dir=work_dir)
        png_status = status_msg
        if ok and png_path.exists():
            png_file = png_path.name

    return {
        "svg": svg_path.name,
        "png": png_file,
        "png_status": png_status,
    }


def generate_reproduce_script(
    out_dir: Path,
    *,
    scripts_dir: Optional[Path] = None,
    case_json_path: Optional[Path] = None,
) -> Path:
    """Write a standalone reproducible script `reproduce_cleaning.py` into `out_dir`."""
    out_dir = Path(out_dir)
    resolved_scripts = str((scripts_dir or Path(__file__).resolve().parent).resolve())
    resolved_case = str(Path(case_json_path).resolve()) if (case_json_path and Path(case_json_path).exists()) else ""

    script_lines = [
        '"""Standalone deterministic reproduction script generated by scientific-data-cleaning."""',
        "",
        "from __future__ import annotations",
        "",
        "import argparse",
        "import json",
        "import sys",
        "import tempfile",
        "from pathlib import Path",
        "from typing import Optional",
        "",
        f"DEFAULT_SCRIPTS_DIR = {resolved_scripts!r}",
        f"DEFAULT_CASE_JSON = {resolved_case!r}",
        "",
        "",
        "def _locate_scripts_dir(override: Optional[str]) -> Path:",
        "    candidates = []",
        "    if override:",
        "        candidates.append(Path(override))",
        "    candidates.extend([",
        "        Path(DEFAULT_SCRIPTS_DIR),",
        "        Path('/skills/weekly-skill/scripts'),",
        "        Path(__file__).resolve().parent / 'scripts',",
        "    ])",
        "    for cand in candidates:",
        "        if (cand / 'clean_engine.py').exists():",
        "            return cand",
        "    raise FileNotFoundError(",
        "        'Could not locate scientific-data-cleaning scripts directory; pass --scripts-dir <path>.'",
        "    )",
        "",
        "",
        "def main() -> int:",
        "    parser = argparse.ArgumentParser(description='Reproduce deterministic scientific data cleaning and verify zero drift.')",
        "    parser.add_argument('--out-dir', default=None, help='Target output directory for reproduced artifacts (default: isolated temporary directory).')",
        "    parser.add_argument('--scripts-dir', default=None, help='Optional override path to scientific-data-cleaning/scripts.')",
        "    parser.add_argument('--case-json', default=DEFAULT_CASE_JSON or None, help='Optional case.json path for contract verification.')",
        "    args = parser.parse_args()",
        "",
        "    base_dir = Path(__file__).resolve().parent",
        "    rules_path = base_dir / 'cleaning_rules.json'",
        "    orig_manifest_path = base_dir / 'run_manifest.json'",
        "    if not rules_path.exists():",
        "        print(json.dumps({'ok': False, 'error': f'Missing {rules_path}'}), file=sys.stderr)",
        "        return 2",
        "",
        "    sdir = _locate_scripts_dir(args.scripts_dir)",
        "    if str(sdir) not in sys.path:",
        "        sys.path.insert(0, str(sdir))",
        "",
        "    import clean_engine  # noqa: E402",
        "    import cleaning_diagnostics  # noqa: E402",
        "    import quality_report  # noqa: E402",
        "    import result_packager  # noqa: E402",
        "    from encoding_io import sha256_file  # noqa: E402",
        "",
        "    rules = json.loads(rules_path.read_text(encoding='utf-8'))",
        "    # Resolve any relative input paths against base_dir so off-directory invocation always works.",
        "    for inp in rules.get('inputs', []):",
        "        ip = Path(str(inp.get('path', '')))",
        "        if not ip.is_absolute() and (base_dir / ip).exists():",
        "            inp['path'] = str((base_dir / ip).resolve())",
        "    target_out = Path(args.out_dir).resolve() if args.out_dir else Path(tempfile.mkdtemp(prefix='sdc_repro_'))",
        "    target_out.mkdir(parents=True, exist_ok=True)",
        "",
        "    new_manifest = clean_engine.execute_cleaning(rules, out_dir=target_out)",
        "    cleaning_diagnostics.build_before_after_summary(target_out)",
        "    quality_report.build_quality_report(target_out)",
        "    case_p = Path(args.case_json) if args.case_json and Path(args.case_json).exists() else None",
        "    cleaning_diagnostics.generate_reproduce_script(target_out, scripts_dir=sdir, case_json_path=case_p)",
        "    pkg = result_packager.package_result(target_out, case_json_path=case_p)",
        "    ver = pkg['final_verification']",
        "",
        "    cleaned_fn = new_manifest['cleaned_filename']",
        "    new_sha = sha256_file(target_out / cleaned_fn)",
        "    orig_sha = None",
        "    if orig_manifest_path.exists():",
        "        orig_manifest = json.loads(orig_manifest_path.read_text(encoding='utf-8'))",
        "        orig_sha = orig_manifest.get('outputs_sha256', {}).get(cleaned_fn)",
        "    sha_exact_match = (orig_sha is None) or (new_sha == orig_sha)",
        "",
        "    report = {",
        "        'ok': bool(ver['all_pass'] and sha_exact_match),",
        "        'invoked_cwd': str(Path.cwd()),",
        "        'script_dir': str(base_dir),",
        "        'reproduced_out_dir': str(target_out),",
        "        'cleaned_filename': cleaned_fn,",
        "        'original_sha256': orig_sha,",
        "        'reproduced_sha256': new_sha,",
        "        'sha256_exact_match': sha_exact_match,",
        "        'reconciliation_all_pass': ver['all_pass'],",
        "        'checks_passed': ver['checks_passed'],",
        "        'checks_total': ver['checks_total'],",
        "    }",
        "    print(json.dumps(report, ensure_ascii=False, indent=2))",
        "    return 0 if report['ok'] else 2",
        "",
        "",
        "if __name__ == '__main__':",
        "    raise SystemExit(main())",
        "",
    ]
    repro_path = out_dir / "reproduce_cleaning.py"
    repro_path.write_bytes("\n".join(script_lines).encode("utf-8"))
    return repro_path
