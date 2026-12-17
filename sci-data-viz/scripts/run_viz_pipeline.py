#!/usr/bin/env python3
"""One-command end-to-end verifiable scientific data visualization pipeline.

Orchestrates all 6 sci-data-viz stages deterministically from /input -> /app/work -> /app/output:
  1. inspect_case: reads actual CSV/TSV/JSON/Excel/SQLite files, SHA-256, output_contract, fonts
  2. task-aware recommend_viz: drafts multi-panel publication figure_spec.json with anti-pattern rejections
  3. analyze_and_query: read-only SQLite + auditable cleaning + assumption-checked stats + early partial checkpoint
  4. render_figure: >=300 DPI PNG + TrueType PDF + editable SVG + manifest + bilingual caption + reproduce_figure.py
  5. verify_figure: independent raw-data fidelity (0.0 error), blank-canvas/DPI/PDF/CVD/glyph/layout audit
     (+ 1 automatic layout reflow pass if clipping/overlap is detected!)
  6. build_result: atomically emits contract-compliant /app/output/result.json (status='ok' unless true hard failure)
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from analyze_and_query import run_analysis  # noqa: E402
from build_result import build_result  # noqa: E402
from inspect_case import inspect_directory  # noqa: E402
from pub_style import load_journal_spec  # noqa: E402
from recommend_viz import _pick_primary_dataset, recommend_for_profile  # noqa: E402
from render_figure import apply_spec_patch, render_from_spec  # noqa: E402
from verify_figure import verify_manifest  # noqa: E402


def _infer_task_hints(
    profile: Dict[str, Any],
    ds_profile: Dict[str, Any],
) -> Dict[str, Any]:
    """Keyword & structured-workorder extraction of journal, table, and variables from task.md/case.json/material.json/artifacts."""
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

    # 0. Structured workorder / material.json direct hints (if explicitly specified by benchmark metadata)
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

    # 2. Match explicitly mentioned table / sheet name if multiple exist
    mentioned_table = _first_str_hint(("table", "table_name", "sheet", "sheet_name"))
    candidate_tables: List[str] = []
    for db in profile.get("sqlite_databases", []):
        for t in db.get("tables", []):
            candidate_tables.append(t["table"])
    for wb in profile.get("excel_workbooks", []):
        for sh in wb.get("sheets", []):
            candidate_tables.append(sh["sheet"])
    if not mentioned_table:
        for tname in sorted(candidate_tables, key=len, reverse=True):
            if tname and len(tname) >= 3 and tname.lower() in low:
                mentioned_table = tname
                break

    # 3. Match mentioned numeric/categorical column names (ordered by mention appearance)
    num_cols = list(ds_profile.get("numeric_columns", []))
    cat_cols = list(ds_profile.get("categorical_columns", []))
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

    # Target & grouping heuristics (structured workorder hint first, then keyword match)
    target_y = _resolve_col_hint(("target", "target_column", "target_y", "y_col", "response_column"))
    if not target_y:
        for c in num_cols:
            cl = c.lower()
            if any(kw in cl for kw in ("strength", "target", "response", "yield", "efficiency", "score", "rate", "flux", "去除率", "效率", "强度")):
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
    }


def _cross_check_auxiliary_sqlite(
    profile: Dict[str, Any],
    primary_ds: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """If /input contains a SQLite DB alongside a CSV snapshot, run read-only verification SQL & row count cross-check."""
    sql_checks: List[Dict[str, Any]] = []
    notes: List[str] = []
    primary_path = str(Path(primary_ds["path"]).resolve())
    primary_rows = primary_ds["profile"]["n_rows"]

    for db in profile.get("sqlite_databases", []):
        db_path = Path(db["path"])
        if str(db_path.resolve()) == primary_path:
            continue
        try:
            uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True)
            try:
                cur = conn.cursor()
                for t in db.get("tables", []):
                    tname = t["table"]
                    q = f'SELECT COUNT(*) AS n_rows FROM "{tname}"'
                    cur.execute(q)
                    cnt = int(cur.fetchone()[0])
                    sql_checks.append(
                        {
                            "database": db["relative_path"],
                            "table": tname,
                            "sql": q,
                            "status": "ok",
                            "rows_returned": 1,
                            "verified_row_count": cnt,
                            "matches_primary_row_count": (cnt == primary_rows),
                        }
                    )
                    if cnt != primary_rows and cnt > 0:
                        notes.append(
                            f"Cross-source check: primary source has {primary_rows} rows while SQLite '{db['relative_path']}::{tname}' has {cnt} rows."
                        )
            finally:
                conn.close()
        except Exception as exc:
            sql_checks.append({"database": db["relative_path"], "status": "error", "error": str(exc)})
            notes.append(f"Auxiliary SQLite cross-check failed for {db['relative_path']}: {exc}")
    return sql_checks, notes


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
    auto_retry_layout: bool = True,
) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Step 1: Inspect actual input directory
    profile = inspect_directory(input_dir)
    profile_path = work_dir / "case_profile.json"
    profile_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

    # Select primary dataset (honoring --table or task-mentioned table/sheet)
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
    if cleaning_rules:
        viz_plan["figure_spec_draft"]["data_source"]["cleaning_rules"] = cleaning_rules
    if sql:
        viz_plan["figure_spec_draft"]["data_source"]["sql"] = sql

    spec = viz_plan["figure_spec_draft"]
    if spec_patch:
        spec = apply_spec_patch(spec, spec_patch)
        viz_plan["figure_spec_draft"] = spec
        viz_plan["spec_patch_applied"] = spec_patch

    viz_plan_path = work_dir / "viz_plan.json"
    viz_plan_path.write_text(json.dumps(viz_plan, ensure_ascii=False, indent=2), encoding="utf-8")
    spec_path = work_dir / "figure_spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    # Sync effective data_source / cleaning_rules / sql after spec_patch so Step 3 analysis matches Step 4 rendering!
    eff_ds_cfg = spec.get("data_source") or {}
    eff_rules = eff_ds_cfg.get("cleaning_rules") or cleaning_rules or {}
    eff_sql = eff_ds_cfg.get("sql") if eff_ds_cfg.get("sql") is not None else sql
    eff_table = eff_ds_cfg.get("table") or eff_ds_cfg.get("sheet") or ds.get("table")

    # Determine primary group/x/y/time columns for statistical bundle from drafted/patched panels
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

    # Optional read-only cross-check of auxiliary SQLite DBs in /input
    aux_sql, aux_notes = _cross_check_auxiliary_sqlite(profile, ds)
    if aux_sql:
        analysis_bundle.setdefault("sql_log", []).extend(aux_sql)

    analysis_path = work_dir / "analysis_bundle.json"
    analysis_path.write_text(json.dumps(analysis_bundle, ensure_ascii=False, indent=2), encoding="utf-8")

    # Save concise summary_stats.json in /app/output for easy verification
    summary_stats = {
        "case_id": profile["case_id"],
        "source": analysis_bundle["source"],
        "n_raw": analysis_bundle["cleaning"]["n_raw"],
        "n_clean": analysis_bundle["cleaning"]["n_clean"],
        "descriptives": analysis_bundle["descriptives"],
        "sensitivity": analysis_bundle["sensitivity"],
        "group_comparisons": analysis_bundle["group_comparisons"],
        "bivariate_regression": analysis_bundle["bivariate_regression"],
        "pca_summary": analysis_bundle["pca_summary"],
        "trend_tests": analysis_bundle["trend_tests"],
    }
    (out_dir / "summary_stats.json").write_text(json.dumps(summary_stats, ensure_ascii=False, indent=2), encoding="utf-8")

    # Early honest partial checkpoint
    partial_res = build_result(
        case_profile=profile,
        viz_plan=viz_plan,
        analysis_bundle=analysis_bundle,
        mode="partial",
        extra_fields=extra_fields,
        notes=aux_notes,
    )
    (out_dir / "result.json").write_text(json.dumps(partial_res, ensure_ascii=False, indent=2), encoding="utf-8")

    # Abort rendering cleanly if SQL query failed (never fabricate rows!)
    if analysis_bundle.get("status") == "query_failed":
        final_failed = build_result(
            case_profile=profile,
            viz_plan=viz_plan,
            analysis_bundle=analysis_bundle,
            mode="final",
            extra_fields=extra_fields,
            notes=aux_notes,
        )
        (out_dir / "result.json").write_text(json.dumps(final_failed, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "status": final_failed["status"],
            "case_id": final_failed["case_id"],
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
                spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
                manifest = render_from_spec(spec, out_dir)
                manifest_path = Path(manifest["exported_files"]["manifest"])
                verification = verify_manifest(manifest_path, work_dir=work_dir)

    ver_path = out_dir / "verification_report.json"
    ver_path.write_text(json.dumps(verification, ensure_ascii=False, indent=2), encoding="utf-8")

    # Emit convenient top-level reproduce_figure.py alias alongside plot_<fig_id>.py
    repro_src = manifest["exported_files"].get("repro_script")
    if repro_src and Path(repro_src).exists():
        shutil.copyfile(repro_src, out_dir / "reproduce_figure.py")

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
    )
    contract_audit = getattr(build_result, "last_audit", None) or final_res.get("_contract_audit") or {}
    if contract_audit.get("strict_additional_properties_false"):
        (work_dir / "result_contract_audit.json").write_text(
            json.dumps(contract_audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    res_path = out_dir / "result.json"
    tmp_p = res_path.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(final_res, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_p.replace(res_path)

    summary_payload: Dict[str, Any] = {
        "case_id": final_res.get("case_id"),
        "status": final_res.get("status"),
        "inferred_goal": viz_plan["inferred_goal"],
        "journal_preset": spec["journal_preset"],
        "n_panels": len(manifest["panels"]),
        "render_backend": manifest["render_backend"],
        "verification_status": verification["overall_status"],
        "verification_summary": verification["summary"],
        "exported_files": manifest["exported_files"],
        "reproduce_figure": str(out_dir / "reproduce_figure.py"),
        "result_path": str(res_path),
        "contract_audit": contract_audit,
        "auto_synthesized_custom_keys": contract_audit.get("auto_synthesized_custom_keys", []),
        "defects": verification["defects"],
    }
    if contract_audit.get("auto_synthesized_custom_keys"):
        summary_payload["review_reminder"] = (
            f"Auto-synthesized custom output_contract keys {contract_audit['auto_synthesized_custom_keys']} from verified computations. "
            "Check /input/task.md & material.json/artifacts and refine via --extra-fields-json if a specific custom schema is expected."
        )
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
    parser.add_argument("--no-auto-retry", action="store_true", help="Disable 1-shot automatic height reflow retry on layout warnings")
    args = parser.parse_args()

    rules: Optional[Dict[str, Any]] = None
    if args.rules_json:
        rp = Path(args.rules_json)
        rules = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else json.loads(args.rules_json)

    patch_obj: Optional[Dict[str, Any]] = None
    if args.spec_patch:
        sp = Path(args.spec_patch)
        patch_obj = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else json.loads(args.spec_patch)

    extra: Optional[Dict[str, Any]] = None
    if args.extra_fields_json:
        ep = Path(args.extra_fields_json)
        extra = json.loads(ep.read_text(encoding="utf-8")) if ep.exists() else json.loads(args.extra_fields_json)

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
        cleaning_rules=rules,
        spec_patch=patch_obj,
        extra_fields=extra,
        auto_retry_layout=not args.no_auto_retry,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
