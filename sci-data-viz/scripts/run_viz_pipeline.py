#!/usr/bin/env python3
"""One-command end-to-end verifiable scientific data visualization pipeline (v2.0.0).

Orchestrates all 6 sci-data-viz stages deterministically from /input -> /app/work -> /app/output:
  1. inspect_case: reads actual CSV/TSV/JSON/Excel/SQLite files (incl. BOM-less UTF-16 & GB18030),
     strips preamble/footer notes, detects mixed units/sentinels/censoring, audits SQLite broken views
     and typeof() storage anomalies, extracts output_contract and runtime fonts.
  2. recommend_viz: drafts multi-panel publication figure_spec.json with anti-pattern rejections,
     exact Decimal SI unit unification, >50% missing & constant-column exclusion, and CVD-safe encoding.
  3. analyze_and_query: auditable cleaning + cell-by-cell SQLite mirror reconciliation + assumption-checked
     stats + deduplication & IQR outlier sensitivity + early honest partial checkpoint.
  4. render_figure: >=300 DPI PNG + TrueType PDF + editable SVG + manifest + localized caption +
     portable reproduce_figure.py (--verify / --out-dir).
  5. verify_figure: independent raw-data fidelity (0.0 error), blank-canvas/DPI/PDF/CVD/glyph/layout audit
     (+ 1 automatic layout reflow pass if clipping/overlap is detected).
  6. build_result: atomically emits compact, strict-JSON, schema-validated /app/output/result.json
     and prints a concise review summary with delivery_ready + next_action.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from analyze_and_query import run_analysis  # noqa: E402
from build_result import build_result  # noqa: E402
from data_io import dumps_strict_json, load_tabular, reconcile_tabular_vs_sqlite  # noqa: E402
from inspect_case import inspect_directory  # noqa: E402
from pub_style import load_journal_spec  # noqa: E402
from recommend_viz import _pick_primary_dataset, recommend_for_profile  # noqa: E402
from render_figure import apply_spec_patch, render_from_spec  # noqa: E402
from verify_figure import verify_manifest  # noqa: E402

RESERVED_OUTPUT_FILES = {
    "result.json",
    "verification_report.json",
    "summary_stats.json",
    "reproduce_figure.py",
    "cleaned_data.csv",
}


def _infer_task_hints(
    profile: Dict[str, Any],
    ds_profile: Dict[str, Any],
) -> Dict[str, Any]:
    """Extract journal, table, variable, and sentinel hints from task.md/case.json/material.json/artifacts."""
    material_obj = profile.get("material_json") or {}
    workorders = profile.get("workorder_artifacts") or []
    task_text = (
        str(profile.get("task_md_excerpt") or "")
        + "\n"
        + json.dumps(profile.get("case_json") or {}, ensure_ascii=False)
        + "\n"
        + json.dumps(material_obj, ensure_ascii=False)
        + "\n"
        + json.dumps(workorders, ensure_ascii=False)[:6000]
    )
    low = task_text.lower()

    structured_blobs: List[Dict[str, Any]] = []
    if isinstance(profile.get("case_json"), dict):
        structured_blobs.append(profile["case_json"])
    if isinstance(material_obj, dict) and material_obj:
        structured_blobs.append(material_obj)
    for art in workorders:
        if isinstance(art.get("content"), dict):
            structured_blobs.append(art["content"])

    def _first_str_hint(keys: Tuple[str, ...]) -> Optional[str]:
        for blob in structured_blobs:
            for k in keys:
                val = blob.get(k)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        return None

    # 1. Journal preset hints
    journal = _first_str_hint(("journal", "journal_preset", "style_preset")) or "auto"
    if journal == "auto":
        preset_patterns = [
            ("nature_single", r"\bnature\b.{0,24}\bsingle"),
            ("nature_double", r"\bnature\b.{0,24}\b(double|full|two)"),
            ("science_single", r"\bscience\b.{0,24}\bsingle"),
            ("science_double", r"\bscience\b.{0,24}\b(double|full|two)"),
            ("cell_double", r"\bcell\b.{0,24}\b(double|full)"),
            ("ieee_single", r"\bieee\b.{0,24}\bsingle"),
            ("ieee_double", r"\bieee\b.{0,24}\b(double|full|two)"),
            ("acs_single", r"\bacs\b.{0,24}\bsingle"),
        ]
        for preset_name, pat in preset_patterns:
            if re.search(pat, low):
                journal = preset_name
                break

    # 2. Match explicitly mentioned table / sheet ONLY when structured metadata specifies it OR when no standalone CSV exists
    explicit_table = _first_str_hint(("table", "table_name", "sheet", "sheet_name"))
    mentioned_table = explicit_table
    has_standalone_csv = any(
        td.get("format") in ("csv", "tsv", "json", "jsonl") for td in profile.get("tabular_datasets", [])
    )
    if not mentioned_table and not has_standalone_csv:
        candidate_tables: List[str] = []
        for wb in profile.get("excel_workbooks", []):
            for sh in wb.get("sheets", []):
                candidate_tables.append(sh["sheet"])
        for db in profile.get("sqlite_databases", []):
            for t in db.get("tables", []):
                candidate_tables.append(t["table"])
        for tname in sorted(candidate_tables, key=len, reverse=True):
            if tname and len(tname) >= 3 and tname.lower() in low:
                mentioned_table = tname
                break

    # 3. Match mentioned numeric/categorical column names
    num_cols = list(ds_profile.get("numeric_columns", []))
    cat_cols = list(ds_profile.get("categorical_columns", []))
    high_missing = set(ds_profile.get("high_missing_columns", []))
    all_cols = num_cols + cat_cols
    all_cols_by_low = {c.lower(): c for c in all_cols}

    def _resolve_col_hint(keys: Tuple[str, ...]) -> Optional[str]:
        raw_v = _first_str_hint(keys)
        if not raw_v:
            return None
        if raw_v in all_cols:
            return raw_v
        if raw_v.lower() in all_cols_by_low:
            return all_cols_by_low[raw_v.lower()]
        for c in all_cols:
            if raw_v.lower() in c.lower():
                return c
        return None

    mentioned_num = []
    for c in num_cols:
        if c in high_missing:
            continue
        base = c.split("(")[0].split("[")[0].strip()
        for tok in (c.lower(), base.lower()):
            if len(tok) >= 3 and tok in low:
                pos = low.find(tok)
                mentioned_num.append((pos, c))
                break
    mentioned_num.sort()

    mentioned_cat = []
    for c in cat_cols:
        base = c.split("(")[0].split("[")[0].strip()
        for tok in (c.lower(), base.lower()):
            if len(tok) >= 3 and tok in low:
                pos = low.find(tok)
                mentioned_cat.append((pos, c))
                break
    mentioned_cat.sort()

    target_y = _resolve_col_hint(("target", "target_column", "target_y", "y_col", "response_column"))
    if not target_y:
        for c in num_cols:
            if c in high_missing:
                continue
            cl = c.lower()
            if any(kw in cl for kw in ("strength", "target", "response", "yield", "efficiency", "score", "rate", "flux", "通量", "去除率", "效率", "强度")):
                target_y = c
                break
    hinted_x = _resolve_col_hint(("x_col", "primary_x", "predictor_column"))
    hinted_hue = _resolve_col_hint(("hue", "hue_col", "group_by", "group_col", "grouping_column"))

    return {
        "journal": journal,
        "mentioned_table": mentioned_table,
        "mentioned_numeric_cols": [c for _, c in mentioned_num],
        "mentioned_categorical_cols": [c for _, c in mentioned_cat],
        "inferred_target_y": target_y,
        "inferred_x": hinted_x,
        "inferred_hue": hinted_hue,
        "task_text": task_text,
    }


def _detect_auto_sentinels(ds_profile: Dict[str, Any], task_text: str) -> Dict[str, List[Any]]:
    """Auto-enable sentinel replacement ONLY when confirmed in task text OR extreme negative sentinel in positive series."""
    sentinel_map: Dict[str, List[Any]] = {}
    col_by_name = {c["name"]: c for c in ds_profile.get("columns", [])}
    for anom in ds_profile.get("anomalies", []):
        if anom.get("type") != "potential_numeric_sentinel":
            continue
        col = anom.get("column")
        vals = anom.get("values") or []
        if not col or not vals:
            continue
        cm = col_by_name.get(col) or {}
        q25 = cm.get("q25")
        iqr = cm.get("iqr") or 1.0
        confirmed: List[Any] = []
        for v in vals:
            v_str = str(int(v)) if abs(float(v) - round(float(v))) < 1e-9 else str(v)
            in_task = v_str in task_text
            extreme_neg = (
                float(v) <= -999.0
                and q25 is not None
                and float(q25) >= 0.0
                and (float(q25) - float(v)) > 10.0 * max(1.0, float(iqr))
            )
            if in_task or extreme_neg:
                confirmed.append(v)
        if confirmed:
            sentinel_map[col] = confirmed
    return sentinel_map


def _cross_check_auxiliary_sqlite(
    profile: Dict[str, Any],
    primary_ds: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], List[str], Dict[str, Any]]:
    """Run read-only cell-by-cell reconciliation, broken-view audit, and typeof() audit on auxiliary SQLite DBs."""
    sql_checks: List[Dict[str, Any]] = []
    notes: List[str] = []
    audit_summary: Dict[str, Any] = {
        "databases_checked": [],
        "broken_views": [],
        "typeof_anomalies": [],
        "cell_reconciliations": [],
    }
    primary_path = str(Path(primary_ds["path"]).resolve())

    try:
        prim_loaded = load_tabular(
            primary_ds["path"],
            fmt=primary_ds.get("format"),
            table=primary_ds.get("table"),
        )
        prim_cols = prim_loaded["columns"]
        prim_rows = prim_loaded["rows"]
    except Exception:
        prim_cols, prim_rows = [], []

    for db in profile.get("sqlite_databases", []):
        db_path = Path(db["path"])
        audit_summary["databases_checked"].append(db["relative_path"])
        for bv in db.get("broken_views") or []:
            audit_summary["broken_views"].append({"database": db["relative_path"], **bv})
            notes.append(f"SQLite broken view isolated in '{db['relative_path']}': {bv.get('name')} ({bv.get('error')}).")
        for ta in db.get("typeof_anomalies") or []:
            audit_summary["typeof_anomalies"].append({"database": db["relative_path"], **ta})
            notes.append(f"SQLite typeof() anomaly in '{db['relative_path']}::{ta.get('table')}.{ta.get('column')}': {ta.get('text_count')} TEXT cell(s) {ta.get('samples')[:3]}.")

        if str(db_path.resolve()) == primary_path:
            continue

        for t in db.get("tables", []):
            tname = t["table"]
            try:
                rec = reconcile_tabular_vs_sqlite(prim_cols, prim_rows, db_path, tname)
                sql_checks.append(
                    {
                        "database": db["relative_path"],
                        "table": tname,
                        "sql": f'SELECT * FROM "{tname}"',
                        "status": "ok",
                        "rows_returned": rec["sqlite_rows"],
                        "row_count_match": rec["row_count_match"],
                        "comparable": rec["comparable"],
                        "equal": rec["equal"],
                        "differing_row_count": rec["differing_row_count"],
                        "differing_row_indices_1based": rec["differing_row_indices_1based"],
                    }
                )
                if rec["comparable"]:
                    audit_summary["cell_reconciliations"].append({"database": db["relative_path"], **rec})
                    if rec["differing_row_count"] > 0:
                        notes.append(
                            f"CSV-vs-SQLite cell-level mismatch in '{db['relative_path']}::{tname}': "
                            f"{rec['differing_row_count']} differing row(s) at 1-based indices {rec['differing_row_indices_1based'][:20]} "
                            f"(row counts primary={rec['primary_rows']} vs sqlite={rec['sqlite_rows']})."
                        )
            except Exception as exc:
                sql_checks.append({"database": db["relative_path"], "table": tname, "status": "error", "error": str(exc)})
                notes.append(f"Auxiliary SQLite reconciliation failed for {db['relative_path']}::{tname}: {exc}")

    return sql_checks, notes, audit_summary


def _write_extra_deliverables(out_dir: Path, extra_files: Optional[Dict[str, str]]) -> List[str]:
    """Safely write extra deliverable files requested by output_contract (blocks path traversal & reserved names)."""
    written: List[str] = []
    if not extra_files or not isinstance(extra_files, dict):
        return written
    out_resolved = out_dir.resolve()
    for rel_name, content in extra_files.items():
        clean_name = str(rel_name).strip().replace("\\", "/")
        if not clean_name or clean_name.startswith("/") or ".." in Path(clean_name).parts:
            raise ValueError(f"Refused unsafe extra deliverable path: {rel_name!r}")
        if Path(clean_name).name in RESERVED_OUTPUT_FILES:
            raise ValueError(f"Refused overwriting reserved pipeline file via extra_files: {clean_name!r}")
        target = (out_resolved / clean_name).resolve()
        if not str(target).startswith(str(out_resolved)):
            raise ValueError(f"Refused path escaping output directory: {rel_name!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")
        written.append(clean_name)
    return written


def _compact_stdout_metrics(analysis_bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Build concise key_metrics preview for stdout so the agent never needs to read large JSON blobs."""
    out: Dict[str, Any] = {}
    desc = analysis_bundle.get("descriptives") or {}
    if desc:
        out["descriptives_head"] = {
            col: {k: d.get(k) for k in ("n", "mean", "median", "sd", "iqr", "inferential_blocked") if k in d}
            for col, d in list(desc.items())[:6]
        }
    biv = analysis_bundle.get("bivariate_regression")
    if isinstance(biv, dict) and "pearson_r" in biv:
        out["bivariate"] = {
            "x": biv.get("x"),
            "y": biv.get("y"),
            "n": biv.get("n"),
            "pearson_r": biv.get("pearson_r"),
            "spearman_rho": biv.get("spearman_rho"),
            "ols_r2": (biv.get("ols") or {}).get("r_squared"),
            "log10_x_r2": (biv.get("log10_x_ols") or {}).get("r_squared"),
        }
    gcs = analysis_bundle.get("group_comparisons") or {}
    if gcs:
        first_col = next(iter(gcs.keys()))
        gc = gcs[first_col]
        omni = gc.get("omnibus") or {}
        out["primary_group_comparison"] = {
            "column": first_col,
            "test": omni.get("primary_test"),
            "statistic": omni.get("statistic"),
            "df1": omni.get("df1"),
            "df2": omni.get("df2"),
            "p_value": omni.get("p_value"),
            "effect_size": omni.get("effect_size"),
            "small_sample_warning": (gc.get("assumptions") or {}).get("small_sample_warning"),
            "group_means": {g: d.get("mean") for g, d in (gc.get("descriptives") or {}).items()},
            "group_medians": {g: d.get("median") for g, d in (gc.get("descriptives") or {}).items()},
        }
    if analysis_bundle.get("sensitivity"):
        out["sensitivity"] = analysis_bundle["sensitivity"]
    if analysis_bundle.get("pca_summary"):
        out["pca_explained_variance"] = analysis_bundle["pca_summary"].get("explained_variance_ratio")
    return out


def run_pipeline(
    input_dir: Path,
    out_dir: Path,
    work_dir: Path,
    *,
    table: Optional[str] = None,
    sql: Optional[str] = None,
    goal: str = "auto",
    x_col: Optional[str] = None,
    y_col: Optional[str] = None,
    hue_col: Optional[str] = None,
    journal: str = "auto",
    language: Optional[str] = None,
    figure_id: str = "fig1_main",
    cleaning_rules: Optional[Dict[str, Any]] = None,
    spec_patch: Optional[Dict[str, Any]] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
    extra_files: Optional[Dict[str, str]] = None,
    auto_retry_layout: bool = True,
) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Allow extra_files inside spec_patch as convenience shortcut
    merged_extra_files: Dict[str, str] = {}
    if isinstance(spec_patch, dict) and isinstance(spec_patch.get("extra_files"), dict):
        merged_extra_files.update(spec_patch["extra_files"])
        spec_patch = {k: v for k, v in spec_patch.items() if k != "extra_files"}
    if isinstance(extra_files, dict):
        merged_extra_files.update(extra_files)
    written_extra_files = _write_extra_deliverables(out_dir, merged_extra_files)

    # Step 1: Inspect actual input directory
    profile = inspect_directory(input_dir)
    profile_path = work_dir / "case_profile.json"
    profile_path.write_text(dumps_strict_json(profile), encoding="utf-8")

    # Select primary dataset (prefer standalone CSV/TSV unless --table or structured metadata overrides)
    prelim_hints = _infer_task_hints(profile, {"numeric_columns": [], "categorical_columns": []})
    chosen_table = table or prelim_hints.get("mentioned_table")
    ds = _pick_primary_dataset(profile, dataset_index=0, table_name=chosen_table)

    hints = _infer_task_hints(profile, ds["profile"])
    eff_lang = language or profile.get("detected_language", "en")
    eff_journal = journal if journal != "auto" else hints["journal"]
    eff_x = x_col or hints.get("inferred_x")
    eff_y = y_col or hints.get("inferred_target_y")
    eff_hue = hue_col or hints.get("inferred_hue")

    # Step 2: Recommend chart selection & multi-panel figure_spec
    viz_plan = recommend_for_profile(
        ds,
        goal=goal,
        x_col=eff_x,
        y_col=eff_y,
        hue_col=eff_hue,
        journal=eff_journal,
        language=eff_lang,
        figure_id=figure_id,
    )

    # Auto-enable confirmed sentinel replacement (e.g., -999 explicitly described in task.md or >10x IQR jump)
    auto_sentinels = _detect_auto_sentinels(ds["profile"], hints.get("task_text", ""))
    base_rules = dict(viz_plan["figure_spec_draft"]["data_source"].get("cleaning_rules") or {})
    if auto_sentinels and "replace_sentinels_with_null" not in base_rules:
        base_rules["replace_sentinels_with_null"] = auto_sentinels
    if cleaning_rules:
        base_rules.update(cleaning_rules)
    viz_plan["figure_spec_draft"]["data_source"]["cleaning_rules"] = base_rules
    if sql:
        viz_plan["figure_spec_draft"]["data_source"]["sql"] = sql

    spec = viz_plan["figure_spec_draft"]
    if spec_patch:
        spec = apply_spec_patch(spec, spec_patch)
        viz_plan["figure_spec_draft"] = spec
        viz_plan["spec_patch_applied"] = spec_patch

    viz_plan_path = work_dir / "viz_plan.json"
    viz_plan_path.write_text(dumps_strict_json(viz_plan), encoding="utf-8")
    spec_path = work_dir / "figure_spec.json"
    spec_path.write_text(dumps_strict_json(spec), encoding="utf-8")

    # Sync effective data_source / cleaning_rules / sql after spec_patch
    eff_ds_cfg = spec.get("data_source") or {}
    eff_rules = eff_ds_cfg.get("cleaning_rules") or base_rules
    eff_sql = eff_ds_cfg.get("sql") if eff_ds_cfg.get("sql") is not None else sql
    eff_table = eff_ds_cfg.get("table") or eff_ds_cfg.get("sheet") or ds.get("table")

    panels = spec.get("panels") or []
    ana_group = eff_hue
    ana_x = eff_x
    ana_y = eff_y
    ana_time = None
    for p in panels:
        ct = p.get("chart_type")
        if ct == "group_comparison" and not ana_group:
            ana_group = p.get("x")
        if ct in ("pca_biplot", "profile_standardized", "scatter_regression", "time_series") and not ana_group and p.get("hue"):
            ana_group = p.get("hue")
        if ct == "scatter_regression" and not (ana_x and ana_y):
            ana_x = ana_x or p.get("x")
            ana_y = ana_y or p.get("y")
        if ct == "time_series" and not ana_time:
            ana_time = p.get("x")

    # Step 3: Auditable cleaning, SQL execution & statistical bundle
    cleaned_csv_path = out_dir / "cleaned_data.csv"
    analysis_bundle = run_analysis(
        eff_ds_cfg.get("path") or ds["path"],
        fmt=eff_ds_cfg.get("format") or ds.get("format"),
        table=eff_table,
        sql=eff_sql,
        cleaning_rules=eff_rules,
        group_col=ana_group,
        x_col=ana_x,
        y_col=ana_y,
        time_col=ana_time,
        cleaned_csv_out=cleaned_csv_path,
    )

    # Full cell-by-cell reconciliation + broken-view / typeof() audit on auxiliary SQLite DBs
    aux_sql, aux_notes, sqlite_audit = _cross_check_auxiliary_sqlite(profile, ds)
    if aux_sql:
        analysis_bundle.setdefault("sql_log", []).extend(aux_sql)
    analysis_bundle["sqlite_audit"] = sqlite_audit

    analysis_path = work_dir / "analysis_bundle.json"
    analysis_path.write_text(dumps_strict_json(analysis_bundle), encoding="utf-8")

    # Save full summary_stats.json in /app/output for lossless numerical verification
    summary_stats = {
        "case_id": profile["case_id"],
        "source": analysis_bundle["source"],
        "n_raw": analysis_bundle["cleaning"]["n_raw"],
        "n_clean": analysis_bundle["cleaning"]["n_clean"],
        "unit_conversions": analysis_bundle["cleaning"].get("unit_conversions", []),
        "high_missing_columns": analysis_bundle.get("high_missing_columns", []),
        "censored_summary": analysis_bundle.get("censored_summary", {}),
        "sqlite_audit": sqlite_audit,
        "descriptives": analysis_bundle["descriptives"],
        "sensitivity": analysis_bundle["sensitivity"],
        "group_comparisons": analysis_bundle["group_comparisons"],
        "bivariate_regression": analysis_bundle["bivariate_regression"],
        "correlation_matrix_pearson": analysis_bundle.get("correlation_matrix_pearson"),
        "correlation_matrix_spearman": analysis_bundle.get("correlation_matrix_spearman"),
        "pca_summary": analysis_bundle["pca_summary"],
        "trend_tests": analysis_bundle["trend_tests"],
    }
    (out_dir / "summary_stats.json").write_text(dumps_strict_json(summary_stats), encoding="utf-8")

    # Early honest partial checkpoint
    partial_res = build_result(
        case_profile=profile,
        viz_plan=viz_plan,
        analysis_bundle=analysis_bundle,
        mode="partial",
        extra_fields=extra_fields,
        notes=aux_notes,
        out_dir=out_dir,
        extra_deliverables_written=written_extra_files,
    )
    (out_dir / "result.json").write_text(dumps_strict_json(partial_res), encoding="utf-8")

    # Abort rendering cleanly if SQL query failed (never fabricate rows)
    if analysis_bundle.get("status") == "query_failed":
        final_failed = build_result(
            case_profile=profile,
            viz_plan=viz_plan,
            analysis_bundle=analysis_bundle,
            mode="final",
            extra_fields=extra_fields,
            notes=aux_notes,
            out_dir=out_dir,
            extra_deliverables_written=written_extra_files,
        )
        (out_dir / "result.json").write_text(dumps_strict_json(final_failed), encoding="utf-8")
        return {
            "status": final_failed["status"],
            "case_id": final_failed["case_id"],
            "delivery_ready": False,
            "error": analysis_bundle.get("error"),
            "result_path": str(out_dir / "result.json"),
        }

    # Step 4 & 5: Render + Independent Verify (+ 1 automatic height reflow if clipping/overlap detected)
    manifest = render_from_spec(spec, out_dir)
    manifest_path = Path(manifest["exported_files"]["manifest"])
    verification = verify_manifest(manifest_path, work_dir=work_dir)

    if auto_retry_layout and manifest.get("render_backend") == "matplotlib":
        needs_reflow = any(
            d["check"] in ("layout_overlap_clipping", "png_export_spec") and d["severity"] == "warn"
            for d in verification.get("defects", [])
        )
        if needs_reflow:
            jspec = load_journal_spec(spec.get("journal_preset", "nature_double"))
            new_h = min(float(jspec["max_height_mm"]), round(float(spec.get("height_mm", jspec["default_height_mm"])) * 1.16, 1))
            if new_h > float(spec.get("height_mm", 0)):
                spec["height_mm"] = new_h
                spec_path.write_text(dumps_strict_json(spec), encoding="utf-8")
                manifest = render_from_spec(spec, out_dir)
                manifest_path = Path(manifest["exported_files"]["manifest"])
                verification = verify_manifest(manifest_path, work_dir=work_dir)

    ver_path = out_dir / "verification_report.json"
    ver_path.write_text(dumps_strict_json(verification), encoding="utf-8")

    # Emit top-level reproduce_figure.py alias alongside plot_<fig_id>.py
    repro_src = manifest["exported_files"].get("repro_script")
    if repro_src and Path(repro_src).exists():
        shutil.copyfile(repro_src, out_dir / "reproduce_figure.py")

    # Detect existing non-reserved extra deliverables already in out_dir (for follow-up runs)
    all_extra_deliv = list(written_extra_files)
    for ef in (profile.get("output_contract") or {}).get("expected_files") or []:
        ef_name = str(ef).strip()
        if ef_name and ef_name not in RESERVED_OUTPUT_FILES and (out_dir / ef_name).exists() and ef_name not in all_extra_deliv:
            all_extra_deliv.append(ef_name)

    # Step 6: Atomically write final contract-compliant result.json
    final_res = build_result(
        case_profile=profile,
        viz_plan=viz_plan,
        analysis_bundle=analysis_bundle,
        manifests=[manifest],
        verifications=[verification],
        mode="final",
        extra_fields=extra_fields,
        notes=aux_notes,
        out_dir=out_dir,
        extra_deliverables_written=all_extra_deliv,
    )
    contract_audit = getattr(build_result, "last_audit", None) or final_res.get("_contract_audit") or {}
    (work_dir / "result_contract_audit.json").write_text(dumps_strict_json(contract_audit), encoding="utf-8")

    res_path = out_dir / "result.json"
    tmp_p = res_path.with_suffix(".json.tmp")
    tmp_p.write_text(dumps_strict_json(final_res), encoding="utf-8")
    tmp_p.replace(res_path)

    delivery_ready = bool(contract_audit.get("delivery_ready"))
    unresolved = contract_audit.get("unresolved_fields") or []
    schema_errs = contract_audit.get("schema_errors") or []
    pending_files = contract_audit.get("pending_expected_files") or []

    if delivery_ready:
        next_action = f"Run `python3 {out_dir / 'reproduce_figure.py'} --verify --input-dir {input_dir}` and STOP once passed=true."
    else:
        parts = []
        if unresolved or schema_errs:
            parts.append("supply missing/strict contract fields via --extra-fields-json")
        if pending_files:
            parts.append(f"write required extra file(s) {pending_files} via --extra-files-json")
        next_action = "Re-run run_viz_pipeline.py ONCE to " + " and ".join(parts) + ", then run reproduce_figure.py --verify."

    # Compact high-signal review summary (<= ~40 lines) so agent never needs to dump large JSON files
    src_meta = analysis_bundle.get("source") or {}
    unitless_cols = [
        cm["name"]
        for cm in (ds.get("profile") or {}).get("columns", [])
        if cm.get("inferred_type") == "continuous" and not cm.get("detected_unit")
    ]
    compact_sqlite = {
        "broken_views": [bv.get("name") for bv in sqlite_audit.get("broken_views", [])],
        "typeof_anomalies": [
            {"table": ta.get("table"), "column": ta.get("column"), "text_count": ta.get("text_count"), "samples": ta.get("samples", [])[:3]}
            for ta in sqlite_audit.get("typeof_anomalies", [])
        ],
        "cell_diffs": [
            {
                "table": rc.get("table"),
                "equal": rc.get("equal"),
                "differing_rows_1based": rc.get("differing_row_indices_1based", [])[:15],
            }
            for rc in sqlite_audit.get("cell_reconciliations", [])
        ],
    }
    has_sqlite_findings = bool(compact_sqlite["broken_views"] or compact_sqlite["typeof_anomalies"] or compact_sqlite["cell_diffs"])

    key_metrics_out = _compact_stdout_metrics(analysis_bundle)
    simpson_alerts = [
        {
            "panel_id": p.get("panel_id"),
            "x": p.get("x"),
            "y": p.get("y"),
            "hue": p.get("hue"),
            "type": (p.get("plotted_stats") or {}).get("simpson_paradox_type"),
            "pooled_r": (p.get("plotted_stats") or {}).get("pearson_r"),
            "mean_within_group_r": (p.get("plotted_stats") or {}).get("mean_within_group_r"),
        }
        for p in manifest.get("panels", [])
        if (p.get("plotted_stats") or {}).get("simpson_paradox_detected")
    ]
    if simpson_alerts:
        key_metrics_out["simpson_paradox_alerts"] = simpson_alerts

    summary_payload: Dict[str, Any] = {
        "case_id": final_res.get("case_id"),
        "status": final_res.get("status"),
        "delivery_ready": delivery_ready,
        "inferred_goal": viz_plan["inferred_goal"],
        "journal_preset": spec["journal_preset"],
        "n_panels": len(manifest["panels"]),
        "panels_rendered": [
            {"id": p.get("panel_id"), "type": p.get("chart_type"), "x": p.get("x_label_rendered"), "y": p.get("y_label_rendered")}
            for p in manifest.get("panels", [])
        ],
        "render_backend": manifest["render_backend"],
        "data_audit": {
            "primary_file": Path(src_meta.get("path", "")).name,
            "encoding": src_meta.get("encoding"),
            "n_raw": analysis_bundle["cleaning"]["n_raw"],
            "n_clean": analysis_bundle["cleaning"]["n_clean"],
            "exact_duplicates": (analysis_bundle.get("raw_snapshot") or {}).get("exact_duplicate_rows", 0),
            "preamble_stripped": len(src_meta.get("stripped_preamble_lines") or []),
            "footer_stripped": len(src_meta.get("stripped_footer_lines") or []),
            "unitless_columns": unitless_cols,
            "unit_conversions": [
                {"col": u.get("value_column"), "target": u.get("target_unit"), "converted": u.get("cells_converted")}
                for u in (analysis_bundle["cleaning"].get("unit_conversions") or [])
            ],
            "censored": {k: v.get("n_censored") for k, v in (analysis_bundle.get("censored_summary") or {}).items()},
            "high_missing_blocked": analysis_bundle.get("high_missing_columns", []),
            "change_steps": [c.get("step") for c in (analysis_bundle["cleaning"].get("change_log") or [])],
        },
        "rejected_antipatterns": [r.get("chart_type") for r in (viz_plan.get("rejected_antipatterns") or [])],
        "key_metrics": key_metrics_out,
        "verification": {
            "status": verification["overall_status"],
            "passed": verification["summary"]["passed"],
            "warnings": verification["summary"]["warnings"],
            "hard_failed": verification["summary"]["hard_failed"],
            "max_rel_err": verification["summary"]["max_numerical_relative_error"],
            "defects": [d.get("check") + ": " + d.get("detail", "") for d in verification.get("defects", [])][:5],
        },
        "contract_gate": {
            "strict_additional_properties_false": contract_audit.get("strict_additional_properties_false"),
            "unresolved_fields": unresolved,
            "schema_errors": schema_errs,
            "pending_expected_files": pending_files,
        },
        "exported_files": {k: Path(v).name for k, v in (manifest.get("exported_files") or {}).items() if v},
        "reproduce_figure": str(out_dir / "reproduce_figure.py"),
        "result_json_bytes": res_path.stat().st_size,
        "next_action": next_action,
    }
    if has_sqlite_findings:
        summary_payload["sqlite_audit"] = compact_sqlite
    return summary_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="One-command end-to-end verifiable scientific visualization pipeline.")
    parser.add_argument("--input-dir", default="/input", help="Case input directory (default: /input)")
    parser.add_argument("--out", default="/app/output", help="Final deliverables directory (default: /app/output)")
    parser.add_argument("--work", default="/app/work", help="Intermediate working directory (default: /app/work)")
    parser.add_argument("--table", default=None, help="Optional SQLite table or Excel sheet name override")
    parser.add_argument("--sql", default=None, help="Optional read-only SELECT/WITH SQL query")
    parser.add_argument("--goal", default="auto", help="Optional goal override")
    parser.add_argument("--x", default=None, help="Optional x column override")
    parser.add_argument("--y", default=None, help="Optional y/target column override")
    parser.add_argument("--hue", default=None, help="Optional grouping/hue column override")
    parser.add_argument("--journal", default="auto", help="Optional journal preset override")
    parser.add_argument("--language", default=None, help="Optional language override: zh or en")
    parser.add_argument("--figure-id", default="fig1_main", help="Figure identifier (default: fig1_main)")
    parser.add_argument("--rules-json", default=None, help="Optional JSON string or path of explicit cleaning_rules")
    parser.add_argument("--spec-patch", default=None, help="Optional compact (<1.2 KB) JSON path or string deep-merged into figure_spec.json")
    parser.add_argument("--extra-fields-json", default=None, help="Optional JSON string or path of extra output_contract fields")
    parser.add_argument("--extra-files-json", default=None, help="Optional JSON string or path mapping extra relative deliverable filename -> content")
    parser.add_argument("--no-auto-retry", action="store_true", help="Disable 1-shot automatic height reflow retry on layout warnings")
    args = parser.parse_args()

    def _load_json_arg(raw_arg: Optional[str]) -> Optional[Dict[str, Any]]:
        if not raw_arg:
            return None
        p = Path(raw_arg)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else json.loads(raw_arg)

    out = run_pipeline(
        Path(args.input_dir),
        Path(args.out),
        Path(args.work),
        table=args.table,
        sql=args.sql,
        goal=args.goal,
        x_col=args.x,
        y_col=args.y,
        hue_col=args.hue,
        journal=args.journal,
        language=args.language,
        figure_id=args.figure_id,
        cleaning_rules=_load_json_arg(args.rules_json),
        spec_patch=_load_json_arg(args.spec_patch),
        extra_fields=_load_json_arg(args.extra_fields_json),
        extra_files=_load_json_arg(args.extra_files_json),
        auto_retry_layout=not args.no_auto_retry,
    )
    print(dumps_strict_json(out))


if __name__ == "__main__":
    main()
