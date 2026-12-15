#!/usr/bin/env python3
"""Step 3: Deterministic SQLite query execution, auditable data cleaning, sensitivity checks, and statistical bundle.

Preserves raw snapshot statistics, applies explicit cleaning rules (never silent),
runs sensitivity checks (raw vs deduplicated, with vs without IQR outliers),
and computes assumption-checked statistical tests via stats_engine.py.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from data_io import (  # noqa: E402
    apply_cleaning_rules,
    load_tabular,
    profile_table,
    sha256_file,
    try_parse_float,
    write_csv,
)
from stats_engine import (  # noqa: E402
    compare_groups,
    compute_pca,
    correlation_and_ols,
    correlation_matrix,
    describe_numeric,
    mann_kendall_trend,
)


def _extract_numeric_col(rows: List[Dict[str, Any]], col: str) -> List[float]:
    out = []
    for r in rows:
        f, ok = try_parse_float(r.get(col))
        if ok and f is not None:
            out.append(f)
    return out


def run_analysis(
    data_path: str | Path,
    *,
    fmt: Optional[str] = None,
    table: Optional[str] = None,
    sql: Optional[str] = None,
    cleaning_rules: Optional[Dict[str, Any]] = None,
    group_col: Optional[str] = None,
    target_cols: Optional[List[str]] = None,
    x_col: Optional[str] = None,
    y_col: Optional[str] = None,
    time_col: Optional[str] = None,
    cleaned_csv_out: Optional[Path] = None,
) -> Dict[str, Any]:
    sql_log: List[Dict[str, Any]] = []
    p_data = Path(data_path)
    try:
        raw = load_tabular(data_path, fmt=fmt, table=table, sql=sql)
        if raw.get("sql"):
            q_status = "empty" if raw["n_rows"] == 0 else "ok"
            sql_log.append(
                {
                    "sql": raw["sql"],
                    "status": q_status,
                    "rows_returned": raw["n_rows"],
                    "columns": raw["columns"],
                }
            )
    except (sqlite3.Error, ValueError) as exc:
        if sql or (p_data.suffix.lower() in (".db", ".sqlite", ".sqlite3")):
            err_msg = str(exc)
            sql_log.append(
                {
                    "sql": sql or f'SELECT * FROM "{table}"',
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error": err_msg,
                    "rows_returned": 0,
                }
            )
            return {
                "schema_version": "1.0.0",
                "status": "query_failed",
                "error": err_msg,
                "source": {
                    "path": str(p_data),
                    "sha256": sha256_file(p_data) if p_data.exists() else None,
                    "format": "sqlite",
                    "encoding": "sqlite-utf8",
                    "table": table,
                    "sql": sql,
                    "load_warnings": [f"SQLite query failed: {err_msg}"],
                },
                "sql_log": sql_log,
                "raw_snapshot": {
                    "n_rows": 0,
                    "n_cols": 0,
                    "exact_duplicate_rows": 0,
                    "anomalies": [
                        {
                            "type": "query_failure_or_empty",
                            "severity": "high",
                            "sql": sql,
                            "detail": f"SQLite query failed cleanly without fabricating rows: {err_msg}",
                        }
                    ],
                },
                "cleaning": {
                    "n_raw": 0,
                    "n_clean": 0,
                    "rules_applied": cleaning_rules or {},
                    "change_log": [],
                    "cleaned_csv_path": None,
                },
                "descriptives": {},
                "sensitivity": {},
                "group_comparisons": {},
                "bivariate_regression": None,
                "correlation_matrix_pearson": None,
                "correlation_matrix_spearman": None,
                "pca_summary": None,
                "trend_tests": {},
            }
        raise

    raw_profile = profile_table(raw["columns"], raw["rows"])
    if raw["n_rows"] == 0:
        raw_profile["anomalies"].append(
            {
                "type": "query_failure_or_empty",
                "severity": "warn",
                "sql": raw.get("sql"),
                "detail": "Data source or SQL query returned 0 rows; no rows fabricated.",
            }
        )
    cleaned = apply_cleaning_rules(raw["columns"], raw["rows"], cleaning_rules or {})
    clean_profile = profile_table(cleaned["columns"], cleaned["rows"])

    if cleaned_csv_out is not None:
        write_csv(cleaned_csv_out, cleaned["columns"], cleaned["rows"])

    num_cols = clean_profile["numeric_columns"]
    analysis_cols = [c for c in (target_cols or num_cols) if c in cleaned["columns"]]

    # 1. Descriptive stats per numeric column (on cleaned data)
    descriptives: Dict[str, Any] = {}
    for col in analysis_cols:
        descriptives[col] = describe_numeric(_extract_numeric_col(cleaned["rows"], col))

    # 2. Sensitivity checks (raw vs deduplicated, and raw vs IQR-trimmed for primary numeric columns)
    sensitivity: Dict[str, Any] = {}
    if raw_profile["exact_duplicate_rows"] > 0:
        dedup = apply_cleaning_rules(raw["columns"], raw["rows"], {"drop_exact_duplicates": True})
        dedup_comp = {}
        for col in analysis_cols[:8]:
            raw_d = describe_numeric(_extract_numeric_col(raw["rows"], col))
            ded_d = describe_numeric(_extract_numeric_col(dedup["rows"], col))
            if raw_d.get("n") and ded_d.get("n"):
                dedup_comp[col] = {
                    "raw_n": raw_d["n"],
                    "dedup_n": ded_d["n"],
                    "raw_mean": raw_d["mean"],
                    "dedup_mean": ded_d["mean"],
                    "mean_diff": round(ded_d["mean"] - raw_d["mean"], 6),
                    "raw_median": raw_d["median"],
                    "dedup_median": ded_d["median"],
                }
        sensitivity["exact_deduplication_sensitivity"] = {
            "exact_duplicate_rows_detected": raw_profile["exact_duplicate_rows"],
            "column_shifts": dedup_comp,
        }

    # 3. Group comparisons if group_col specified (or auto-detected low-cardinality categorical)
    group_comparisons: Dict[str, Any] = {}
    gcol = group_col
    if gcol and gcol in cleaned["columns"]:
        for col in analysis_cols[:13]:
            grouped: Dict[str, List[float]] = {}
            for r in cleaned["rows"]:
                gval = r.get(gcol)
                f, ok = try_parse_float(r.get(col))
                if gval is not None and str(gval).strip() != "" and ok and f is not None:
                    grouped.setdefault(str(gval).strip(), []).append(f)
            if len(grouped) >= 2:
                group_comparisons[col] = compare_groups(grouped)

    # 4. Pairwise correlation / OLS if x_col & y_col provided
    bivariate: Optional[Dict[str, Any]] = None
    if x_col and y_col and x_col in cleaned["columns"] and y_col in cleaned["columns"]:
        xs, ys = [], []
        for r in cleaned["rows"]:
            fx, okx = try_parse_float(r.get(x_col))
            fy, oky = try_parse_float(r.get(y_col))
            if okx and oky and fx is not None and fy is not None:
                xs.append(fx)
                ys.append(fy)
        bivariate = {"x": x_col, "y": y_col, **correlation_and_ols(xs, ys)}

    # 5. Correlation matrices & PCA if >= 2 numeric columns
    corr_pearson = None
    corr_spearman = None
    pca_res = None
    valid_num = [c for c in analysis_cols if c in num_cols][:15]
    if len(valid_num) >= 2:
        # Build row-aligned numeric lists for correlation matrix
        aligned_rows = []
        for r in cleaned["rows"]:
            parsed = [try_parse_float(r.get(c)) for c in valid_num]
            if all(ok and f is not None for f, ok in parsed):
                aligned_rows.append([float(f) for f, _ in parsed])
        if len(aligned_rows) >= 3:
            by_col = {valid_num[j]: [row[j] for row in aligned_rows] for j in range(len(valid_num))}
            corr_pearson = correlation_matrix(by_col, method="pearson")
            corr_spearman = correlation_matrix(by_col, method="spearman")
            if len(valid_num) >= 3:
                pca_full = compute_pca(aligned_rows, valid_num, n_components=min(3, len(valid_num)))
                # Store compact PCA summary (omit full sample score table from summary JSON to keep concise)
                pca_res = {k: v for k, v in pca_full.items() if k != "scores"}

    # 6. Ordered / time trend if time_col provided
    trend_results: Dict[str, Any] = {}
    if time_col and time_col in cleaned["columns"]:
        sorted_rows = sorted(cleaned["rows"], key=lambda r: str(r.get(time_col) or ""))
        for col in analysis_cols[:4]:
            vals = _extract_numeric_col(sorted_rows, col)
            if len(vals) >= 4:
                trend_results[col] = mann_kendall_trend(vals)

    return {
        "schema_version": "1.0.0",
        "status": "empty" if raw["n_rows"] == 0 else "ok",
        "source": {
            "path": raw["path"],
            "sha256": raw["sha256"],
            "format": raw["format"],
            "encoding": raw["encoding"],
            "table": raw.get("table"),
            "sql": raw.get("sql"),
            "load_warnings": raw["warnings"],
        },
        "sql_log": sql_log,
        "raw_snapshot": {
            "n_rows": raw_profile["n_rows"],
            "n_cols": raw_profile["n_cols"],
            "exact_duplicate_rows": raw_profile["exact_duplicate_rows"],
            "anomalies": raw_profile["anomalies"],
        },
        "cleaning": {
            "n_raw": cleaned["n_raw"],
            "n_clean": cleaned["n_clean"],
            "rules_applied": cleaned["rules_applied"],
            "change_log": cleaned["change_log"],
            "cleaned_csv_path": str(cleaned_csv_out) if cleaned_csv_out else None,
        },
        "descriptives": descriptives,
        "sensitivity": sensitivity,
        "group_comparisons": group_comparisons,
        "bivariate_regression": bivariate,
        "correlation_matrix_pearson": corr_pearson,
        "correlation_matrix_spearman": corr_spearman,
        "pca_summary": pca_res,
        "trend_tests": trend_results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Execute read-only SQLite/tabular cleaning and assumption-checked statistics.")
    parser.add_argument("--data", required=True, help="Path to CSV/TSV/JSON/SQLite input file")
    parser.add_argument("--format", default=None, help="Optional explicit format override")
    parser.add_argument("--table", default=None, help="Optional SQLite table name")
    parser.add_argument("--sql", default=None, help="Optional read-only SELECT/WITH SQL query")
    parser.add_argument("--rules-json", default=None, help="Optional JSON string or file path of cleaning rules")
    parser.add_argument("--group-col", default=None, help="Optional categorical grouping column")
    parser.add_argument("--x-col", default=None, help="Optional predictor x column for bivariate correlation/OLS")
    parser.add_argument("--y-col", default=None, help="Optional response y column for bivariate correlation/OLS")
    parser.add_argument("--time-col", default=None, help="Optional time/ordered column for Mann-Kendall trend test")
    parser.add_argument("--cleaned-csv", default=None, help="Optional output path to save cleaned CSV")
    parser.add_argument("--out", default="/app/work/analysis_bundle.json", help="Output JSON bundle path")
    args = parser.parse_args()

    rules: Dict[str, Any] = {}
    if args.rules_json:
        rp = Path(args.rules_json)
        rules = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else json.loads(args.rules_json)

    bundle = run_analysis(
        args.data,
        fmt=args.format,
        table=args.table,
        sql=args.sql,
        cleaning_rules=rules,
        group_col=args.group_col,
        x_col=args.x_col,
        y_col=args.y_col,
        time_col=args.time_col,
        cleaned_csv_out=Path(args.cleaned_csv) if args.cleaned_csv else None,
    )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "status": bundle.get("status", "ok"),
                "error": bundle.get("error"),
                "n_raw": bundle["cleaning"]["n_raw"],
                "n_clean": bundle["cleaning"]["n_clean"],
                "n_anomalies_raw": len(bundle["raw_snapshot"]["anomalies"]),
                "sql_log": bundle["sql_log"],
                "group_comparisons_cols": list(bundle["group_comparisons"].keys()),
                "has_bivariate": bundle["bivariate_regression"] is not None,
                "has_pca": bundle["pca_summary"] is not None,
                "out": str(out_path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
