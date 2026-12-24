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
    dumps_strict_json,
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
    high_missing_cols = set(clean_profile.get("high_missing_columns") or [])
    id_cols = set(clean_profile.get("id_columns") or [])
    analysis_cols = [c for c in (target_cols or num_cols) if c in cleaned["columns"]]
    inferential_cols = [c for c in analysis_cols if c not in high_missing_cols and c not in id_cols]

    # 1. Descriptive stats per numeric column (on cleaned data; high-missing columns still get descriptives, never imputed)
    descriptives: Dict[str, Any] = {}
    for col in analysis_cols:
        desc_obj = describe_numeric(_extract_numeric_col(cleaned["rows"], col))
        if col in high_missing_cols:
            desc_obj["inferential_blocked"] = True
            desc_obj["block_reason"] = "Missing rate > 50%; excluded from inferential tests without imputation."
        descriptives[col] = desc_obj

    # 2. Sensitivity checks (raw vs deduplicated, and full vs IQR-trimmed for primary numeric columns)
    sensitivity: Dict[str, Any] = {}
    if raw_profile["exact_duplicate_rows"] > 0:
        dedup = apply_cleaning_rules(raw["columns"], raw["rows"], {"drop_exact_duplicates": True})
        dedup_comp = {}
        for col in inferential_cols[:8]:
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

    # 3. Group comparisons if group_col specified (exclude >50% missing columns from inferential tests)
    group_comparisons: Dict[str, Any] = {}
    gcol = group_col
    if gcol and gcol in cleaned["columns"]:
        for col in inferential_cols[:13]:
            grouped: Dict[str, List[float]] = {}
            for r in cleaned["rows"]:
                gval = r.get(gcol)
                f, ok = try_parse_float(r.get(col))
                if gval is not None and str(gval).strip() != "" and ok and f is not None:
                    grouped.setdefault(str(gval).strip(), []).append(f)
            if len(grouped) >= 2:
                group_comparisons[col] = compare_groups(grouped)

    # 2b. IQR outlier sensitivity (overall + per-group trimmed means & omnibus p-value when outliers exist)
    clean_col_map = {c["name"]: c for c in clean_profile.get("columns", [])}
    outlier_sens: Dict[str, Any] = {}
    for col in inferential_cols[:8]:
        cm = clean_col_map.get(col) or {}
        if int(cm.get("iqr_outlier_count", 0)) <= 0:
            continue
        trimmed = apply_cleaning_rules(cleaned["columns"], cleaned["rows"], {"exclude_iqr_outliers_cols": [col]})
        full_d = descriptives.get(col) or {}
        trim_d = describe_numeric(_extract_numeric_col(trimmed["rows"], col))
        if not full_d.get("n") or not trim_d.get("n"):
            continue
        entry: Dict[str, Any] = {
            "iqr_outlier_count": int(cm.get("iqr_outlier_count", 0)),
            "full_n": full_d["n"],
            "trimmed_n": trim_d["n"],
            "full_mean": full_d["mean"],
            "trimmed_mean": trim_d["mean"],
            "mean_diff": round(trim_d["mean"] - full_d["mean"], 6),
            "full_median": full_d["median"],
            "trimmed_median": trim_d["median"],
            "median_diff": round(trim_d["median"] - full_d["median"], 6),
        }
        if gcol and gcol in cleaned["columns"] and col in group_comparisons:
            g_trim: Dict[str, List[float]] = {}
            for r in trimmed["rows"]:
                gv = r.get(gcol)
                fv, ok = try_parse_float(r.get(col))
                if gv is not None and str(gv).strip() != "" and ok and fv is not None:
                    g_trim.setdefault(str(gv).strip(), []).append(fv)
            if len(g_trim) >= 2:
                trim_gc = compare_groups(g_trim)
                entry["group_means_full"] = {
                    k: v.get("mean") for k, v in (group_comparisons[col].get("descriptives") or {}).items()
                }
                entry["group_means_trimmed"] = {
                    k: v.get("mean") for k, v in (trim_gc.get("descriptives") or {}).items()
                }
                entry["omnibus_p_full"] = (group_comparisons[col].get("omnibus") or {}).get("p_value")
                entry["omnibus_p_trimmed"] = (trim_gc.get("omnibus") or {}).get("p_value")
        outlier_sens[col] = entry
    if outlier_sens:
        sensitivity["iqr_outlier_sensitivity"] = outlier_sens

    # 4. Pairwise correlation / OLS if x_col & y_col provided
    bivariate: Optional[Dict[str, Any]] = None
    if (
        x_col
        and y_col
        and x_col in cleaned["columns"]
        and y_col in cleaned["columns"]
        and x_col not in high_missing_cols
        and y_col not in high_missing_cols
    ):
        xs, ys = [], []
        for r in cleaned["rows"]:
            fx, okx = try_parse_float(r.get(x_col))
            fy, oky = try_parse_float(r.get(y_col))
            if okx and oky and fx is not None and fy is not None:
                xs.append(fx)
                ys.append(fy)
        bivariate = {"x": x_col, "y": y_col, **correlation_and_ols(xs, ys)}

    # 5. Correlation matrices & PCA if >= 2 numeric columns (excluding >50% missing and IDs)
    corr_pearson = None
    corr_spearman = None
    pca_res = None
    valid_num = [c for c in inferential_cols if c in num_cols][:15]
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
        for col in inferential_cols[:4]:
            vals = _extract_numeric_col(sorted_rows, col)
            if len(vals) >= 4:
                trend_results[col] = mann_kendall_trend(vals)

    censored_summary = {
        c["name"]: {"n_censored": c["n_censored"], "samples": c.get("censored_samples", [])}
        for c in clean_profile.get("columns", [])
        if int(c.get("n_censored", 0)) > 0
    }

    return {
        "schema_version": "2.0.0",
        "status": "empty" if raw["n_rows"] == 0 else "ok",
        "source": {
            "path": raw["path"],
            "sha256": raw["sha256"],
            "format": raw["format"],
            "encoding": raw["encoding"],
            "table": raw.get("table"),
            "sql": raw.get("sql"),
            "stripped_preamble_lines": raw.get("stripped_preamble_lines", []),
            "stripped_footer_lines": raw.get("stripped_footer_lines", []),
            "load_warnings": raw["warnings"],
        },
        "sql_log": sql_log,
        "raw_snapshot": {
            "n_rows": raw_profile["n_rows"],
            "n_cols": raw_profile["n_cols"],
            "exact_duplicate_rows": raw_profile["exact_duplicate_rows"],
            "adjacent_unit_pairs": raw_profile.get("adjacent_unit_pairs", []),
            "anomalies": raw_profile["anomalies"],
        },
        "cleaning": {
            "n_raw": cleaned["n_raw"],
            "n_clean": cleaned["n_clean"],
            "rules_applied": cleaned["rules_applied"],
            "unit_conversions": cleaned.get("unit_conversions", []),
            "change_log": cleaned["change_log"],
            "cleaned_csv_path": str(cleaned_csv_out) if cleaned_csv_out else None,
        },
        "clean_anomalies": clean_profile["anomalies"],
        "high_missing_columns": sorted(high_missing_cols),
        "id_columns": sorted(id_cols),
        "censored_summary": censored_summary,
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
    out_path.write_text(dumps_strict_json(bundle), encoding="utf-8")

    print(
        dumps_strict_json(
            {
                "status": bundle.get("status", "ok"),
                "error": bundle.get("error"),
                "n_raw": bundle["cleaning"]["n_raw"],
                "n_clean": bundle["cleaning"]["n_clean"],
                "n_anomalies_raw": len(bundle["raw_snapshot"]["anomalies"]),
                "high_missing_columns": bundle.get("high_missing_columns", []),
                "sql_log": bundle["sql_log"],
                "group_comparisons_cols": list(bundle["group_comparisons"].keys()),
                "has_bivariate": bundle["bivariate_regression"] is not None,
                "has_pca": bundle["pca_summary"] is not None,
                "out": str(out_path),
            }
        )
    )


if __name__ == "__main__":
    main()
