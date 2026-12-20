#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stage2_clean.py — Stage 2: Declarative, auditable data cleaning with strict
rule precedence, immutable raw snapshot records, row-level lineage tracking,
divide-by-zero & zero-dispersion guards, and read-only SQLite query execution.

Rule precedence:
  1. Column alignment (renaming) & explicit unit conversions
  2. Missing-token standardization & strict type coercion
  3. Missing-value policy (keep_flag / drop_row / impute_median / impute_mean / impute_mode / impute_constant)
  4. Duplicate policy (keep_flag / drop_exact_keep_first / drop_by_keys_keep_first)
  5. Domain range & statistical outlier diagnostics/policy (flag / drop_row / clip / winsorize)
  6. Safe derived columns (ratio/difference/sum with divide-by-zero capture)

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    DEFAULT_MISSING_TOKENS,
    extract_unit_from_header,
    is_missing_value,
    load_tabular_file,
    open_sqlite_readonly,
    read_json,
    sha256_file,
    try_parse_float,
    utc_now_iso,
    write_csv_rows,
    write_json,
)
from stage1_profile import numeric_summary, percentile_linear

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX|BEGIN|COMMIT|ROLLBACK)\b",
    re.IGNORECASE,
)


def _strip_sql_comments_and_strings(sql: str) -> str:
    s = re.sub(r"--[^\n]*", " ", sql)
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.DOTALL)
    s = re.sub(r"'(?:''|[^'])*'", "''", s)
    return s


def is_readonly_sql(sql: str) -> Tuple[bool, str]:
    cleaned = _strip_sql_comments_and_strings(sql).strip()
    if not cleaned:
        return False, "Empty SQL statement."
    # Allow only SELECT, WITH ... SELECT, EXPLAIN QUERY PLAN SELECT, or read-only PRAGMA
    first_tok = cleaned.split(None, 1)[0].upper().rstrip("(")
    if first_tok not in ("SELECT", "WITH", "EXPLAIN", "PRAGMA"):
        return False, f"SQL must be read-only (SELECT/WITH/PRAGMA); got leading token '{first_tok}'."
    if first_tok == "PRAGMA" and "=" in cleaned:
        return False, "Mutating PRAGMA assignment is forbidden in read-only query mode."
    m = _FORBIDDEN_SQL_RE.search(cleaned)
    if m:
        return False, f"Forbidden SQL keyword detected in read-only mode: '{m.group(1)}'."
    # Disallow stacked multi-statements
    body = cleaned.rstrip(";").strip()
    if ";" in body:
        return False, "Multiple stacked SQL statements in a single query entry are disallowed."
    return True, "ok"


def execute_readonly_sql_queries(
    db_path: Path,
    queries: Sequence[Dict[str, Any]],
    out_dir: Path,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Execute declarative read-only SQLite queries and save outputs + provenance."""
    logs: List[Dict[str, Any]] = []
    exceptions: List[Dict[str, Any]] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    if not db_path.exists():
        exc = {
            "code": "SQLITE_DB_NOT_FOUND",
            "file": str(db_path),
            "message": f"SQLite database not found: {db_path}",
        }
        exceptions.append(exc)
        return logs, exceptions

    try:
        conn = open_sqlite_readonly(db_path)
    except sqlite3.Error as exc:
        exceptions.append({
            "code": "SQLITE_CONNECT_ERROR",
            "file": str(db_path),
            "message": str(exc),
        })
        return logs, exceptions

    try:
        for idx, q in enumerate(queries):
            qid = str(q.get("id") or f"query_{idx + 1}")
            sql = str(q.get("sql") or "").strip()
            desc = str(q.get("description") or "")
            ok_ro, reason = is_readonly_sql(sql)
            t0 = time.perf_counter()
            if not ok_ro:
                entry = {
                    "id": qid,
                    "description": desc,
                    "sql": sql,
                    "status": "rejected_unsafe_sql",
                    "error": reason,
                    "row_count": 0,
                    "output_csv": None,
                }
                logs.append(entry)
                exceptions.append({
                    "code": "SQL_READONLY_VIOLATION",
                    "query_id": qid,
                    "message": reason,
                })
                continue

            try:
                cur = conn.execute(sql)
                cols = [d[0] for d in cur.description or []]
                fetched = cur.fetchall()
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                rows = [dict(zip(cols, rec)) for rec in fetched]
                out_csv = out_dir / f"sql_{qid}.csv"
                write_csv_rows(out_csv, cols, rows)
                logs.append({
                    "id": qid,
                    "description": desc,
                    "sql": sql,
                    "status": "ok",
                    "columns": cols,
                    "row_count": len(rows),
                    "elapsed_ms": elapsed_ms,
                    "output_csv": str(out_csv),
                    "output_sha256": sha256_file(out_csv),
                    "preview_rows": rows[:5],
                })
            except sqlite3.Error as exc:
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                logs.append({
                    "id": qid,
                    "description": desc,
                    "sql": sql,
                    "status": "error",
                    "error": str(exc),
                    "elapsed_ms": elapsed_ms,
                    "row_count": 0,
                    "output_csv": None,
                })
                exceptions.append({
                    "code": "SQL_QUERY_ERROR",
                    "query_id": qid,
                    "sql": sql,
                    "message": str(exc),
                })
    finally:
        conn.close()

    return logs, exceptions


def _numeric_column_values(rows: Sequence[Dict[str, Any]], col: str, mtoks: set) -> List[float]:
    vals: List[float] = []
    for r in rows:
        fv, ok = try_parse_float(r.get(col), mtoks)
        if ok and fv is not None:
            vals.append(fv)
    return vals


def run_cleaning_pipeline(
    loaded: Dict[str, Any],
    rules: Dict[str, Any],
) -> Dict[str, Any]:
    warnings: List[Dict[str, Any]] = list(loaded.get("warnings", []))
    exceptions: List[Dict[str, Any]] = list(loaded.get("exceptions", []))
    step_log: List[Dict[str, Any]] = []

    raw_cols = list(loaded["columns"])
    raw_rows = loaded["rows"]

    mtoks = set(DEFAULT_MISSING_TOKENS)
    for tok in rules.get("missing_tokens", []):
        mtoks.add(str(tok).strip().lower())

    # Attach immutable raw row index and audit columns
    work_rows: List[Dict[str, Any]] = []
    for idx, r in enumerate(raw_rows):
        rec = dict(r)
        rec["_raw_row_idx"] = idx
        rec["_is_exact_duplicate"] = False
        rec["_outlier_flags"] = []
        rec["_cleaning_notes"] = []
        work_rows.append(rec)

    cols = list(raw_cols)
    pre_numeric_stats: Dict[str, Any] = {}
    for c in cols:
        vs = _numeric_column_values(work_rows, c, mtoks)
        if vs:
            pre_numeric_stats[c] = numeric_summary(vs)

    # Track effective physical units per column (header units -> renamed -> converted)
    column_units: Dict[str, Dict[str, Any]] = {}
    for c in raw_cols:
        u = extract_unit_from_header(c)
        if u:
            column_units[c] = {"unit": u, "from_unit": u, "converted": False}

    # ------------------------------------------------------------------
    # Step 2.1 — Column alignment (renaming) & explicit unit conversions
    # ------------------------------------------------------------------
    col_map: Dict[str, str] = rules.get("column_mapping") or {}
    if col_map:
        renamed: List[Dict[str, str]] = []
        missing_src: List[str] = []
        for src, dst in col_map.items():
            if src not in cols:
                missing_src.append(src)
                exceptions.append({
                    "code": "MISSING_COLUMN",
                    "step": "2.1_column_mapping",
                    "column": src,
                    "message": f"Column mapping source '{src}' -> '{dst}' does not exist in input.",
                })
                continue
            if src == dst:
                continue
            cols = [dst if c == src else c for c in cols]
            for r in work_rows:
                r[dst] = r.pop(src, None)
            if src in column_units:
                column_units[dst] = column_units.pop(src)
            renamed.append({"from": src, "to": dst})
        step_log.append({
            "step": "2.1_column_mapping",
            "rows_before": len(work_rows),
            "rows_after": len(work_rows),
            "renamed_columns": renamed,
            "missing_source_columns": missing_src,
        })

    unit_convs_raw = rules.get("unit_conversions") or []
    unit_convs: List[Dict[str, Any]] = []
    if isinstance(unit_convs_raw, dict):
        for col_k, spec_v in unit_convs_raw.items():
            if isinstance(spec_v, dict):
                item = dict(spec_v)
                item.setdefault("column", str(col_k))
                unit_convs.append(item)
    elif isinstance(unit_convs_raw, list):
        unit_convs = [u for u in unit_convs_raw if isinstance(u, dict)]
    if unit_convs:
        conv_details = []
        for uc in unit_convs:
            col = uc.get("column")
            factor = float(uc.get("factor", 1.0))
            offset = float(uc.get("offset", 0.0))
            if col not in cols:
                exceptions.append({
                    "code": "MISSING_COLUMN",
                    "step": "2.1_unit_conversion",
                    "column": col,
                    "message": f"Unit conversion column '{col}' not found.",
                })
                continue
            converted = 0
            failed = 0
            for r in work_rows:
                fv, ok = try_parse_float(r.get(col), mtoks)
                if ok and fv is not None:
                    r[col] = round(fv * factor + offset, 10)
                    converted += 1
                elif not is_missing_value(r.get(col), mtoks):
                    failed += 1
            to_unit = uc.get("to_unit")
            from_unit = uc.get("from_unit")
            if to_unit:
                column_units[col] = {
                    "unit": str(to_unit),
                    "from_unit": str(from_unit) if from_unit else column_units.get(col, {}).get("unit"),
                    "factor": factor,
                    "offset": offset,
                    "converted": True,
                }
            conv_details.append({
                "column": col,
                "from_unit": from_unit,
                "to_unit": to_unit,
                "factor": factor,
                "offset": offset,
                "cells_converted": converted,
                "cells_failed": failed,
            })
        step_log.append({
            "step": "2.1_unit_conversions",
            "rows_before": len(work_rows),
            "rows_after": len(work_rows),
            "conversions": conv_details,
        })

    # ------------------------------------------------------------------
    # Step 2.2 — Missing-token standardization & strict type coercion
    # ------------------------------------------------------------------
    num_cols = list(rules.get("numeric_columns") or [])
    int_cols = list(rules.get("integer_columns") or [])
    cat_cols = list(rules.get("categorical_columns") or [])
    on_coercion_error = str(rules.get("on_coercion_error", "null")).lower()

    # Standardize missing tokens across all columns
    std_missing_cells = 0
    for r in work_rows:
        for c in cols:
            if is_missing_value(r.get(c), mtoks):
                if r.get(c) is not None:
                    std_missing_cells += 1
                r[c] = None

    coercion_failures: List[Dict[str, Any]] = []
    coerced_cells = 0
    rows_to_drop_coercion = set()

    for col in num_cols + int_cols:
        if col not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "step": "2.2_type_coercion",
                "column": col,
                "message": f"Type coercion target column '{col}' not found.",
            })
            continue
        is_int = col in int_cols
        for idx, r in enumerate(work_rows):
            v = r.get(col)
            if v is None:
                continue
            fv, ok = try_parse_float(v, mtoks)
            if ok and fv is not None:
                r[col] = int(round(fv)) if is_int else fv
                coerced_cells += 1
            else:
                coercion_failures.append({
                    "raw_row_idx": r["_raw_row_idx"],
                    "column": col,
                    "raw_value": str(v),
                    "action": on_coercion_error,
                })
                if on_coercion_error == "null":
                    r[col] = None
                    r["_cleaning_notes"].append(f"coercion_null:{col}={v}")
                elif on_coercion_error == "drop_row":
                    rows_to_drop_coercion.add(idx)
                else:
                    r["_cleaning_notes"].append(f"coercion_flagged:{col}={v}")

    for col in cat_cols:
        if col in cols:
            for r in work_rows:
                if r.get(col) is not None:
                    r[col] = str(r[col]).strip()

    rows_before = len(work_rows)
    if rows_to_drop_coercion:
        work_rows = [r for i, r in enumerate(work_rows) if i not in rows_to_drop_coercion]

    if coercion_failures:
        warnings.append({
            "code": "TYPE_COERCION_ERROR",
            "count": len(coercion_failures),
            "action": on_coercion_error,
            "samples": coercion_failures[:10],
            "message": f"{len(coercion_failures)} cell(s) failed numeric coercion (policy='{on_coercion_error}').",
        })

    step_log.append({
        "step": "2.2_type_coercion",
        "rows_before": rows_before,
        "rows_after": len(work_rows),
        "rows_dropped": rows_before - len(work_rows),
        "missing_tokens_standardized": std_missing_cells,
        "cells_coerced": coerced_cells,
        "coercion_failure_count": len(coercion_failures),
    })

    # ------------------------------------------------------------------
    # Step 2.3 — Missing-value handling
    # ------------------------------------------------------------------
    missing_cfg = rules.get("missing_policy") or {}
    default_missing_action = str(
        missing_cfg.get("default", "keep_flag") if isinstance(missing_cfg, dict) else missing_cfg
    ).lower()
    per_col_missing: Dict[str, Any] = (
        missing_cfg.get("per_column", {}) if isinstance(missing_cfg, dict) else {}
    )
    drop_subset = missing_cfg.get("drop_subset") if isinstance(missing_cfg, dict) else None

    rows_before = len(work_rows)
    imputation_log: List[Dict[str, Any]] = []

    # Per-column imputations first
    for col in cols:
        spec = per_col_missing.get(col, default_missing_action)
        action = spec.get("action", "keep_flag") if isinstance(spec, dict) else str(spec).lower()
        missing_idxs = [i for i, r in enumerate(work_rows) if r.get(col) is None]
        if not missing_idxs:
            continue
        if action in ("impute_median", "impute_mean"):
            vals = _numeric_column_values(work_rows, col, mtoks)
            if not vals:
                warnings.append({
                    "code": "IMPUTATION_SKIPPED_ALL_MISSING",
                    "column": col,
                    "action": action,
                    "message": f"Cannot apply '{action}' to '{col}' because 0 valid numeric values exist.",
                })
                continue
            fill_val = (
                percentile_linear(sorted(vals), 0.50)
                if action == "impute_median"
                else sum(vals) / len(vals)
            )
            fill_val = round(float(fill_val), 8)
            for i in missing_idxs:
                work_rows[i][col] = fill_val
                work_rows[i]["_cleaning_notes"].append(f"{action}:{col}={fill_val}")
            imputation_log.append({
                "column": col,
                "action": action,
                "fill_value": fill_val,
                "cells_imputed": len(missing_idxs),
            })
        elif action == "impute_mode":
            non_null = [str(r[col]) for r in work_rows if r.get(col) is not None]
            if non_null:
                mode_val = Counter(non_null).most_common(1)[0][0]
                for i in missing_idxs:
                    work_rows[i][col] = mode_val
                    work_rows[i]["_cleaning_notes"].append(f"impute_mode:{col}={mode_val}")
                imputation_log.append({
                    "column": col,
                    "action": "impute_mode",
                    "fill_value": mode_val,
                    "cells_imputed": len(missing_idxs),
                })
        elif action == "impute_constant" and isinstance(spec, dict) and "value" in spec:
            fill_val = spec["value"]
            for i in missing_idxs:
                work_rows[i][col] = fill_val
                work_rows[i]["_cleaning_notes"].append(f"impute_constant:{col}={fill_val}")
            imputation_log.append({
                "column": col,
                "action": "impute_constant",
                "fill_value": fill_val,
                "cells_imputed": len(missing_idxs),
            })

    # Drop-row missing policy if requested
    cols_requiring_nonnull: List[str] = []
    if isinstance(drop_subset, list) and drop_subset:
        for c in drop_subset:
            if c not in cols:
                exceptions.append({
                    "code": "MISSING_COLUMN",
                    "step": "2.3_missing_drop_subset",
                    "column": c,
                    "message": f"missing_policy.drop_subset column '{c}' not found.",
                })
            else:
                cols_requiring_nonnull.append(c)
    else:
        for col in cols:
            spec = per_col_missing.get(col, default_missing_action)
            action = spec.get("action", "keep_flag") if isinstance(spec, dict) else str(spec).lower()
            if action == "drop_row":
                cols_requiring_nonnull.append(col)

    dropped_missing_raw_idxs: List[int] = []
    if cols_requiring_nonnull:
        kept = []
        for r in work_rows:
            if any(r.get(c) is None for c in cols_requiring_nonnull):
                dropped_missing_raw_idxs.append(r["_raw_row_idx"])
            else:
                kept.append(r)
        work_rows = kept

    step_log.append({
        "step": "2.3_missing_values",
        "policy": default_missing_action,
        "rows_before": rows_before,
        "rows_after": len(work_rows),
        "rows_dropped": len(dropped_missing_raw_idxs),
        "dropped_raw_row_indices_sample": dropped_missing_raw_idxs[:20],
        "imputations": imputation_log,
    })

    # ------------------------------------------------------------------
    # Step 2.4 — Duplicate handling
    # ------------------------------------------------------------------
    dup_cfg = rules.get("duplicate_policy") or {}
    dup_action = str(
        dup_cfg.get("action", "keep_flag") if isinstance(dup_cfg, dict) else dup_cfg
    ).lower()
    dup_keys = dup_cfg.get("keys") if isinstance(dup_cfg, dict) else None

    rows_before = len(work_rows)
    seen_sigs = set()
    dup_flagged_raw_idxs: List[int] = []
    dup_dropped_raw_idxs: List[int] = []
    check_cols = cols
    if dup_action == "drop_by_keys_keep_first" and isinstance(dup_keys, list) and dup_keys:
        missing_dk = [k for k in dup_keys if k not in cols]
        if missing_dk:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "step": "2.4_duplicates",
                "missing_columns": missing_dk,
                "message": f"duplicate_policy.keys column(s) not found: {missing_dk}",
            })
        else:
            check_cols = dup_keys

    kept_after_dup: List[Dict[str, Any]] = []
    for r in work_rows:
        sig = tuple("" if r.get(c) is None else str(r.get(c)).strip() for c in check_cols)
        if sig in seen_sigs:
            r["_is_exact_duplicate"] = True
            r["_cleaning_notes"].append(f"duplicate:{dup_action}")
            dup_flagged_raw_idxs.append(r["_raw_row_idx"])
            if dup_action in ("drop_exact_keep_first", "drop_by_keys_keep_first"):
                dup_dropped_raw_idxs.append(r["_raw_row_idx"])
                continue
        else:
            seen_sigs.add(sig)
        kept_after_dup.append(r)

    work_rows = kept_after_dup
    step_log.append({
        "step": "2.4_duplicates",
        "policy": dup_action,
        "key_columns": check_cols if check_cols != cols else "ALL_COLUMNS",
        "rows_before": rows_before,
        "rows_after": len(work_rows),
        "duplicate_rows_detected": len(dup_flagged_raw_idxs),
        "rows_dropped": len(dup_dropped_raw_idxs),
        "dropped_raw_row_indices_sample": dup_dropped_raw_idxs[:20],
    })

    # ------------------------------------------------------------------
    # Step 2.5 — Domain range & statistical outlier diagnostics/handling
    # ------------------------------------------------------------------
    rows_before = len(work_rows)
    valid_ranges: Dict[str, Any] = rules.get("valid_ranges") or rules.get("range_rules") or {}
    range_action = str(rules.get("range_action", "flag")).lower()
    range_violations: List[Dict[str, Any]] = []
    drop_range_set = set()

    for col, bounds in valid_ranges.items():
        if col not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "step": "2.5_valid_ranges",
                "column": col,
                "message": f"valid_ranges column '{col}' not found.",
            })
            continue
        bmin = bounds[0] if isinstance(bounds, list) and len(bounds) >= 1 else bounds.get("min") if isinstance(bounds, dict) else None
        bmax = bounds[1] if isinstance(bounds, list) and len(bounds) >= 2 else bounds.get("max") if isinstance(bounds, dict) else None
        for idx, r in enumerate(work_rows):
            fv, ok = try_parse_float(r.get(col), mtoks)
            if not ok or fv is None:
                continue
            viol = (bmin is not None and fv < float(bmin)) or (bmax is not None and fv > float(bmax))
            if viol:
                range_violations.append({
                    "raw_row_idx": r["_raw_row_idx"],
                    "column": col,
                    "value": fv,
                    "bounds": [bmin, bmax],
                    "action": range_action,
                })
                r["_outlier_flags"].append(f"range:{col}={fv}")
                if range_action == "drop_row":
                    drop_range_set.add(idx)
                elif range_action == "clip":
                    if bmin is not None and fv < float(bmin):
                        r[col] = float(bmin)
                    if bmax is not None and fv > float(bmax):
                        r[col] = float(bmax)
                    r["_cleaning_notes"].append(f"clipped:{col}:{fv}->{r[col]}")

    if drop_range_set:
        work_rows = [r for i, r in enumerate(work_rows) if i not in drop_range_set]

    out_cfg = rules.get("outlier_policy") or {}
    out_method = str(out_cfg.get("method", "iqr")).lower()
    out_threshold = float(out_cfg.get("threshold", 1.5 if out_method == "iqr" else 3.5 if out_method == "mad" else 3.0))
    out_action = str(out_cfg.get("action", "flag")).lower()
    out_cols = list(out_cfg.get("columns") or [])
    if not out_cols:
        # Auto-detect purely numeric columns for non-destructive flagging
        for c in cols:
            vs = _numeric_column_values(work_rows, c, mtoks)
            non_null = sum(1 for r in work_rows if r.get(c) is not None)
            if non_null >= 5 and len(vs) == non_null:
                out_cols.append(c)

    outlier_summary: List[Dict[str, Any]] = []
    drop_outlier_set = set()

    for col in out_cols:
        if col not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "step": "2.5_outliers",
                "column": col,
                "message": f"outlier_policy column '{col}' not found.",
            })
            continue
        vs = _numeric_column_values(work_rows, col, mtoks)
        if len(vs) < 4:
            outlier_summary.append({
                "column": col,
                "method": out_method,
                "status": "skipped_small_n",
                "n": len(vs),
                "flagged_count": 0,
            })
            continue
        sv = sorted(vs)
        lo_bound: Optional[float] = None
        hi_bound: Optional[float] = None
        if out_method == "iqr":
            q25 = percentile_linear(sv, 0.25)
            q75 = percentile_linear(sv, 0.75)
            iqr = (q75 - q25) if (q25 is not None and q75 is not None) else 0.0
            if iqr == 0.0:
                warnings.append({
                    "code": "ZERO_DISPERSION_SKIPPED",
                    "column": col,
                    "method": "iqr",
                    "message": f"IQR is 0 for column '{col}'; skipped IQR outlier rule to avoid degenerate bounds.",
                })
                outlier_summary.append({"column": col, "method": "iqr", "status": "zero_dispersion", "flagged_count": 0})
                continue
            lo_bound = q25 - out_threshold * iqr
            hi_bound = q75 + out_threshold * iqr
        elif out_method == "mad":
            med = percentile_linear(sv, 0.50)
            mad = percentile_linear(sorted(abs(x - med) for x in sv), 0.50) if med is not None else 0.0
            if not mad or mad == 0.0:
                warnings.append({
                    "code": "ZERO_DISPERSION_SKIPPED",
                    "column": col,
                    "method": "mad",
                    "message": f"MAD is 0 for column '{col}'; skipped MAD outlier rule to avoid division by zero.",
                })
                outlier_summary.append({"column": col, "method": "mad", "status": "zero_dispersion", "flagged_count": 0})
                continue
            half = out_threshold * mad / 0.6745
            lo_bound = med - half
            hi_bound = med + half
        elif out_method == "zscore":
            mean = sum(sv) / len(sv)
            sd = math.sqrt(sum((x - mean) ** 2 for x in sv) / (len(sv) - 1))
            if sd == 0.0:
                warnings.append({
                    "code": "ZERO_DISPERSION_SKIPPED",
                    "column": col,
                    "method": "zscore",
                    "message": f"SD is 0 for column '{col}'; skipped Z-score outlier rule to avoid division by zero.",
                })
                outlier_summary.append({"column": col, "method": "zscore", "status": "zero_dispersion", "flagged_count": 0})
                continue
            lo_bound = mean - out_threshold * sd
            hi_bound = mean + out_threshold * sd

        flagged_rows = []
        for idx, r in enumerate(work_rows):
            fv, ok = try_parse_float(r.get(col), mtoks)
            if not ok or fv is None or lo_bound is None or hi_bound is None:
                continue
            if fv < lo_bound or fv > hi_bound:
                flagged_rows.append({"raw_row_idx": r["_raw_row_idx"], "value": fv})
                r["_outlier_flags"].append(f"{out_method}:{col}={fv}")
                if out_action == "drop_row":
                    drop_outlier_set.add(idx)
                elif out_action == "winsorize":
                    new_v = lo_bound if fv < lo_bound else hi_bound
                    r[col] = round(new_v, 8)
                    r["_cleaning_notes"].append(f"winsorize:{col}:{fv}->{r[col]}")

        outlier_summary.append({
            "column": col,
            "method": out_method,
            "threshold": out_threshold,
            "action": out_action,
            "lower_bound": round(lo_bound, 6) if lo_bound is not None else None,
            "upper_bound": round(hi_bound, 6) if hi_bound is not None else None,
            "flagged_count": len(flagged_rows),
            "sample_flagged": flagged_rows[:10],
        })

    if drop_outlier_set:
        work_rows = [r for i, r in enumerate(work_rows) if i not in drop_outlier_set]

    step_log.append({
        "step": "2.5_range_and_outliers",
        "rows_before": rows_before,
        "rows_after": len(work_rows),
        "rows_dropped": rows_before - len(work_rows),
        "range_violation_count": len(range_violations),
        "outlier_policy": {"method": out_method, "threshold": out_threshold, "action": out_action},
        "column_outlier_summary": outlier_summary,
    })

    # ------------------------------------------------------------------
    # Step 2.6 — Safe derived columns (with divide-by-zero protection)
    # ------------------------------------------------------------------
    derived_raw = rules.get("derived_columns") or []
    derived_specs: List[Dict[str, Any]] = []
    if isinstance(derived_raw, dict):
        for col_k, spec_v in derived_raw.items():
            if isinstance(spec_v, dict):
                item = dict(spec_v)
                item.setdefault("name", str(col_k))
                derived_specs.append(item)
    elif isinstance(derived_raw, list):
        derived_specs = [d for d in derived_raw if isinstance(d, dict)]
    if derived_specs:
        derived_log = []
        for ds in derived_specs:
            name = str(ds.get("name") or "").strip()
            op = str(ds.get("op") or "").lower()
            left_c = ds.get("left")
            right_c = ds.get("right")
            if not name or left_c not in cols or right_c not in cols:
                exceptions.append({
                    "code": "DERIVED_COLUMN_CONFIG_ERROR",
                    "spec": ds,
                    "message": f"Invalid derived column spec or missing source column: {ds}",
                })
                continue
            if name not in cols:
                cols.append(name)
            computed = 0
            div_zeros = 0
            null_inputs = 0
            for r in work_rows:
                lv, lok = try_parse_float(r.get(left_c), mtoks)
                rv, rok = try_parse_float(r.get(right_c), mtoks)
                if not lok or not rok or lv is None or rv is None:
                    r[name] = None
                    null_inputs += 1
                    continue
                if op == "ratio":
                    if rv == 0.0:
                        r[name] = None
                        r["_cleaning_notes"].append(f"div_zero:{name}={left_c}/{right_c}")
                        div_zeros += 1
                    else:
                        r[name] = round(lv / rv, 8)
                        computed += 1
                elif op == "diff":
                    r[name] = round(lv - rv, 8)
                    computed += 1
                elif op == "sum":
                    r[name] = round(lv + rv, 8)
                    computed += 1
                elif op == "product":
                    r[name] = round(lv * rv, 8)
                    computed += 1
                else:
                    exceptions.append({
                        "code": "UNSUPPORTED_DERIVED_OP",
                        "op": op,
                        "message": f"Unsupported derived column op '{op}' (use ratio/diff/sum/product).",
                    })
                    break
            if div_zeros > 0:
                warnings.append({
                    "code": "DIVIDE_BY_ZERO",
                    "derived_column": name,
                    "affected_rows": div_zeros,
                    "message": f"Division by zero occurred in {div_zeros} row(s) while computing '{name}'; set to NULL and logged.",
                })
            derived_log.append({
                "name": name,
                "op": op,
                "left": left_c,
                "right": right_c,
                "computed": computed,
                "divide_by_zero_count": div_zeros,
                "null_input_count": null_inputs,
            })
        step_log.append({
            "step": "2.6_derived_columns",
            "rows_before": len(work_rows),
            "rows_after": len(work_rows),
            "derived": derived_log,
        })

    # Post-cleaning numeric summary for distribution-shift verification
    post_numeric_stats: Dict[str, Any] = {}
    for c in cols:
        vs = _numeric_column_values(work_rows, c, mtoks)
        if vs:
            post_numeric_stats[c] = numeric_summary(vs)

    # Flatten audit helper lists for CSV export
    audited_rows = []
    clean_rows = []
    for r in work_rows:
        ar = dict(r)
        ar["_outlier_flags"] = ";".join(r["_outlier_flags"])
        ar["_cleaning_notes"] = ";".join(r["_cleaning_notes"])
        audited_rows.append(ar)
        clean_rows.append({c: r.get(c) for c in cols})

    return {
        "columns": cols,
        "clean_rows": clean_rows,
        "audited_rows": audited_rows,
        "audit": {
            "stage": "stage2_clean",
            "generated_at": utc_now_iso(),
            "source_path": loaded["source_path"],
            "source_type": loaded["source_type"],
            "table_name": loaded["table_name"],
            "raw_sha256": loaded["sha256"],
            "raw_row_count": len(raw_rows),
            "clean_row_count": len(clean_rows),
            "total_rows_dropped": len(raw_rows) - len(clean_rows),
            "retention_pct": round((len(clean_rows) / len(raw_rows)) * 100.0, 4) if raw_rows else 0.0,
            "rules_applied": rules,
            "column_units": column_units,
            "step_log": step_log,
            "pre_cleaning_numeric_summary": pre_numeric_stats,
            "post_cleaning_numeric_summary": post_numeric_stats,
            "warnings": warnings,
            "exceptions": exceptions,
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 2: Rule-driven auditable cleaning + read-only SQLite query executor."
    )
    parser.add_argument("--input", default=None, help="Input dataset path (CSV/TSV/JSON/SQLite or db.sqlite::table)")
    parser.add_argument("--rules", default=None, help="Optional JSON rules file")
    parser.add_argument("--out-clean", default=None, help="Output CSV path for cleaned dataset")
    parser.add_argument("--out-audited", default=None, help="Optional output CSV path with row-level lineage columns")
    parser.add_argument("--out-audit", required=True, help="Output JSON path for stage2_cleaning_audit.json")
    parser.add_argument("--sqlite-db", default=None, help="Optional SQLite DB path for read-only SQL queries")
    parser.add_argument("--sql-spec", default=None, help="Optional JSON file listing [{id, description, sql}] read-only queries")
    parser.add_argument("--sql-out-dir", default=None, help="Directory to export SQL query result CSVs")
    args = parser.parse_args(argv)

    rules: Dict[str, Any] = {}
    if args.rules:
        rp = Path(args.rules)
        if rp.exists():
            rules = read_json(rp)
        else:
            print(f"[stage2_clean] WARNING: rules file not found: {rp}", file=sys.stderr)

    audit_payload: Dict[str, Any] = {
        "stage": "stage2_clean",
        "generated_at": utc_now_iso(),
        "warnings": [],
        "exceptions": [],
    }

    if args.input:
        spec = args.input
        if "::" in spec:
            path_part, tbl = spec.split("::", 1)
            loaded = load_tabular_file(path_part, sheet_or_table=tbl)
        else:
            loaded = load_tabular_file(spec)
        res = run_cleaning_pipeline(loaded, rules)
        audit_payload = res["audit"]
        if args.out_clean:
            write_csv_rows(args.out_clean, res["columns"], res["clean_rows"])
            audit_payload["clean_csv_path"] = str(args.out_clean)
            audit_payload["clean_csv_sha256"] = sha256_file(args.out_clean)
        if args.out_audited:
            audit_cols = ["_raw_row_idx"] + res["columns"] + ["_is_exact_duplicate", "_outlier_flags", "_cleaning_notes"]
            write_csv_rows(args.out_audited, audit_cols, res["audited_rows"])
            audit_payload["audited_csv_path"] = str(args.out_audited)

    # Execute read-only SQLite queries if specified
    sql_queries = []
    if args.sql_spec and Path(args.sql_spec).exists():
        loaded_sql = read_json(args.sql_spec)
        sql_queries = loaded_sql if isinstance(loaded_sql, list) else loaded_sql.get("queries", [])
    elif isinstance(rules.get("sql_queries"), list):
        sql_queries = rules["sql_queries"]

    if args.sqlite_db and sql_queries:
        sql_out = Path(args.sql_out_dir) if args.sql_out_dir else Path(args.out_audit).parent / "sql_results"
        logs, sql_excs = execute_readonly_sql_queries(Path(args.sqlite_db), sql_queries, sql_out)
        audit_payload["sqlite_db_path"] = str(args.sqlite_db)
        audit_payload["sql_query_audit"] = logs
        audit_payload.setdefault("exceptions", []).extend(sql_excs)

    write_json(args.out_audit, audit_payload)
    print(
        f"[stage2_clean] raw_rows={audit_payload.get('raw_row_count', 0)} "
        f"clean_rows={audit_payload.get('clean_row_count', 0)} "
        f"dropped={audit_payload.get('total_rows_dropped', 0)} "
        f"sql_queries={len(audit_payload.get('sql_query_audit', []))} "
        f"warnings={len(audit_payload.get('warnings', []))} "
        f"exceptions={len(audit_payload.get('exceptions', []))}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
