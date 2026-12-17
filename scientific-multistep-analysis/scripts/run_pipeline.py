#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_pipeline.py — Fully automated one-command orchestrator for Stages 0-5 of
scientific-multistep-analysis.

Zero-config fast path:
  python3 -B "$SKILL_DIR/scripts/run_pipeline.py" \
    --case /input/case.json \
    --work /app/work \
    --out /app/output

Capabilities:
  - Discovers CSV/TSV/JSON/JSONL/XLSX/SQLite + field dictionaries + task.md hints
  - Profiles every table/sheet, audits SQLite typeof() storage classes, and checks
    dictionary-alias-aligned cross-source parity (e.g., CSV snapshot vs SQLite)
  - Automatically discovers & executes safe read-only SQLite multi-table JOINs
    (declared FKs or shared unique lookup keys, with zero silent fan-out)
  - Infers smart zero-config cleaning rules from field dictionary types and
    Stage 1 mixed_numeric_text / isolated sentinel diagnostics (or uses custom --rules)
  - Runs assumption-gated statistics (Welch/Student t, Mann-Whitney, ANOVA/Welch/
    Kruskal-Wallis + Tukey/Games-Howell/Dunn Holm & BH-FDR, Pearson/Spearman,
    OLS + HC3 robust SE + standardized betas + VIF + Cook's D, Chi2/Fisher,
    and 3-way sensitivity robustness matrix)
  - Renders same-source scientific plots (300 DPI PNG + SVG; pure-stdlib SVG fallback)
  - Back-fills analysis_report.md (and report.md when required), bundles full
    reproducibility evidence to --out, and validates Harbor output_contract.

Python 3.9+ stdlib only (accelerates automatically with scipy/matplotlib). No network calls.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    DEFAULT_MISSING_TOKENS,
    discover_sqlite_auto_joins,
    load_tabular_file,
    normalize_col_name,
    read_json,
    write_json,
)

DEFAULT_SAFE_RULES: Dict[str, Any] = {
    "on_coercion_error": "null",
    "missing_policy": {"default": "keep_flag"},
    "duplicate_policy": {"action": "keep_flag"},
    "outlier_policy": {"method": "iqr", "threshold": 1.5, "action": "flag"},
}


def _run_stage(script_name: str, args: List[str], allow_codes=(0,)) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-B", str(SCRIPT_DIR / script_name)] + [str(a) for a in args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.returncode not in allow_codes:
        if proc.stderr.strip():
            print(proc.stderr.strip(), file=sys.stderr)
        raise RuntimeError(f"{script_name} failed (exit={proc.returncode}): {' '.join(cmd)}")
    return proc


def _is_tabular_json(path: Path) -> bool:
    try:
        loaded = load_tabular_file(path)
        return len(loaded.get("columns", [])) >= 1 and len(loaded.get("rows", [])) >= 1
    except Exception:
        return False


def _is_dictionary_json(path: Path) -> bool:
    try:
        obj = read_json(path)
    except Exception:
        return False
    if isinstance(obj, dict):
        if isinstance(obj.get("fields"), list) and obj["fields"] and isinstance(obj["fields"][0], dict):
            return any("name" in f or "field" in f for f in obj["fields"])
        if isinstance(obj.get("columns"), (list, dict)):
            return True
    return False


def _discover_inputs_from_manifest(
    manifest: Dict[str, Any],
    explicit_dict: Optional[str],
) -> Dict[str, Any]:
    data_inputs: List[str] = []
    sqlite_dbs: List[str] = []
    detected_dict: Optional[str] = explicit_dict

    for item in manifest.get("input_inventory", []):
        role = item.get("role")
        p_str = item.get("path")
        if not p_str:
            continue
        p = Path(p_str)
        ext = p.suffix.lower()
        if role == "dictionary_or_metadata" and ext == ".json" and detected_dict is None:
            if _is_dictionary_json(p):
                detected_dict = p_str
                continue
        if role in ("tabular_data", "sqlite_database"):
            data_inputs.append(p_str)
            if role == "sqlite_database":
                sqlite_dbs.append(p_str)
        elif role == "binary_tabular_data" and ext == ".xlsx":
            data_inputs.append(p_str)
        elif role == "json_data_or_config":
            if detected_dict is None and _is_dictionary_json(p):
                detected_dict = p_str
            elif _is_tabular_json(p):
                data_inputs.append(p_str)

    return {
        "data_inputs": data_inputs,
        "sqlite_dbs": sqlite_dbs,
        "dictionary": detected_dict,
    }


def _select_primary_table(profile: Dict[str, Any], explicit_primary: Optional[str]) -> Optional[Dict[str, Any]]:
    tables = profile.get("tables", [])
    if not tables:
        return None
    if explicit_primary:
        for t in tables:
            sp = str(t.get("source_path") or "")
            tname = t.get("table_name")
            spec = f"{sp}::{tname}" if (t.get("source_type") in ("sqlite", "xlsx") and tname) else sp
            if spec == explicit_primary or sp == explicit_primary or t.get("label") == explicit_primary:
                return t
        return None
    type_priority = {"csv": 4, "tsv": 4, "xlsx": 3, "json": 2, "jsonl": 2, "sqlite": 1}

    def _score(t: Dict[str, Any]):
        rc = int(t.get("row_count") or 0)
        cc = int(t.get("column_count") or 0)
        tp = type_priority.get(str(t.get("source_type", "")), 0)
        return (1 if rc > 0 else 0, rc, cc, tp)

    return max(tables, key=_score)


def _table_to_spec(t: Dict[str, Any]) -> str:
    sp = str(t.get("source_path") or "")
    tname = t.get("table_name")
    if t.get("source_type") in ("sqlite", "xlsx") and tname:
        return f"{sp}::{tname}"
    return sp


def _infer_smart_default_rules(
    primary_prof: Optional[Dict[str, Any]],
    dict_path: Optional[str],
) -> Dict[str, Any]:
    """
    Build intelligent, non-destructive default cleaning rules when --rules is omitted:
      - Automatically coerces dictionary-declared float/numeric/integer columns and
        Stage 1 mixed_numeric_text columns (e.g. containing '<0.001' or '87.9*') with
        on_coercion_error='null' (logged transparently in Stage 2 audit).
      - Detects isolated extreme numeric sentinels (-999/-9999/9999) declared in
        dictionary or lying >10*IQR outside bulk distribution without touching real negatives.
      - Keeps duplicates & outliers flagged (non-destructive) so Stage 3 can run its
        3-way sensitivity robustness matrix without silent data loss.
    """
    rules: Dict[str, Any] = {
        "on_coercion_error": "null",
        "missing_policy": {"default": "keep_flag"},
        "duplicate_policy": {"action": "keep_flag"},
        "outlier_policy": {"method": "iqr", "threshold": 1.5, "action": "flag"},
    }
    if not isinstance(primary_prof, dict):
        return rules

    numeric_cols: List[str] = []
    missing_tokens: List[str] = []

    # 1. Columns reconciled as numeric/float/integer in field dictionary
    recon = primary_prof.get("dictionary_reconciliation") or {}
    for fm in recon.get("field_mappings", []):
        src_col = fm.get("source_column")
        exp_t = str(fm.get("expected_type") or "").lower().strip()
        if src_col and exp_t in ("float", "number", "numeric", "double", "real", "int", "integer"):
            if src_col not in numeric_cols:
                numeric_cols.append(src_col)

    # 2. Check dictionary for explicitly declared sentinels/missing tokens
    if dict_path and Path(dict_path).exists():
        try:
            d_obj = read_json(dict_path)
            if isinstance(d_obj, dict):
                for tok in d_obj.get("missing_tokens", []) or d_obj.get("sentinels", []):
                    ts = str(tok).strip()
                    if ts and ts.lower() not in DEFAULT_MISSING_TOKENS and ts not in missing_tokens:
                        missing_tokens.append(ts)
                for f in d_obj.get("fields", []) if isinstance(d_obj.get("fields"), list) else []:
                    if isinstance(f, dict):
                        for tok in f.get("sentinels", []) or f.get("missing_tokens", []):
                            ts = str(tok).strip()
                            if ts and ts.lower() not in DEFAULT_MISSING_TOKENS and ts not in missing_tokens:
                                missing_tokens.append(ts)
        except Exception:
            pass

    # 3. Any column profiled as mixed_numeric_text + extreme isolated sentinel guard (-999/-9999/9999)
    sentinel_candidates = {-999.0: "-999", -9999.0: "-9999", 9999.0: "9999"}
    for cp in primary_prof.get("column_profiles", []):
        col = cp.get("column")
        itype = cp.get("inferred_type")
        if col and itype == "mixed_numeric_text" and col not in numeric_cols:
            numeric_cols.append(col)
        ns = cp.get("numeric_summary")
        if isinstance(ns, dict) and ns.get("n", 0) >= 8:
            iqr = float(ns.get("iqr") or 0.0)
            q25 = ns.get("q25")
            q75 = ns.get("q75")
            cmin = ns.get("min")
            cmax = ns.get("max")
            if iqr > 0 and q25 is not None and q75 is not None:
                for sval, stok in sentinel_candidates.items():
                    if (cmin == sval and sval < q25 - 10.0 * iqr) or (cmax == sval and sval > q75 + 10.0 * iqr):
                        if stok not in missing_tokens:
                            missing_tokens.append(stok)

    if numeric_cols:
        rules["numeric_columns"] = numeric_cols
    if missing_tokens:
        rules["missing_tokens"] = missing_tokens
    return rules


def _deep_merge_rules(base_rules: Dict[str, Any], patch_rules: Dict[str, Any]) -> Dict[str, Any]:
    """
    Deep-merge a compact incremental rules patch (<1 KB) onto smart inferred default rules:
      - Dict sections (column_mapping, unit_conversions, missing_policy, duplicate_policy,
        outlier_policy, range_rules, value_replacements) merge key-by-key so overriding 1 column
        preserves all other inferred defaults.
      - List sections (numeric_columns, missing_tokens, derived_columns, filters) append unique
        entries unless patch_rules sets "replace_lists": true.
      - Scalar keys (on_coercion_error, etc.) override cleanly.
    """
    merged = json.loads(json.dumps(base_rules, ensure_ascii=False))
    replace_lists = bool(patch_rules.get("replace_lists", False))
    control_keys = {"merge_with_defaults", "replace_lists"}

    for k, v in patch_rules.items():
        if k in control_keys:
            continue
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            sub = dict(merged[k])
            for sk, sv in v.items():
                if isinstance(sv, dict) and isinstance(sub.get(sk), dict):
                    nested = dict(sub[sk])
                    nested.update(sv)
                    sub[sk] = nested
                else:
                    sub[sk] = sv
            merged[k] = sub
        elif isinstance(v, list) and isinstance(merged.get(k), list) and not replace_lists:
            out_list = list(merged[k])
            for item in v:
                if item not in out_list:
                    out_list.append(item)
            merged[k] = out_list
        else:
            merged[k] = v
    return merged


def _build_effective_rules(
    primary_tbl: Optional[Dict[str, Any]],
    dict_path: Optional[str],
    rules_arg: Optional[str],
    rules_patch_arg: Optional[str],
) -> Dict[str, Any]:
    inferred = _infer_smart_default_rules(primary_tbl, dict_path)
    if rules_arg and Path(rules_arg).exists():
        user_rules = read_json(rules_arg)
        if isinstance(user_rules, dict):
            if user_rules.get("merge_with_defaults"):
                effective = _deep_merge_rules(inferred, user_rules)
            else:
                effective = {k: v for k, v in user_rules.items() if k not in ("merge_with_defaults", "replace_lists")}
        else:
            effective = inferred
    else:
        effective = inferred

    if rules_patch_arg and Path(rules_patch_arg).exists():
        patch_obj = read_json(rules_patch_arg)
        if isinstance(patch_obj, dict):
            effective = _deep_merge_rules(effective, patch_obj)
    return effective


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="One-command end-to-end runner for Stages 0-5 of scientific-multistep-analysis."
    )
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json (optional in standalone mode)")
    parser.add_argument("--input-dir", default=None, help="Input directory (defaults to case.json parent)")
    parser.add_argument("--work", default="/app/work", help="Working directory for stage checkpoints")
    parser.add_argument("--out", default="/app/output", help="Final output directory")
    parser.add_argument("--primary-input", default=None, help="Override primary source (path or db::table or file.xlsx::Sheet)")
    parser.add_argument("--dictionary", default=None, help="Optional JSON data dictionary path (auto-detected if omitted)")
    parser.add_argument("--rules", default=None, help="Optional declarative Stage 2 rules.json (set merge_with_defaults:true to merge)")
    parser.add_argument("--rules-patch", default=None, help="Optional compact (<1 KB) incremental rules patch merged onto smart defaults")
    parser.add_argument("--plan", default=None, help="Optional declarative Stage 3 analysis_plan.json (set merge_with_defaults:true to merge)")
    parser.add_argument("--plan-patch", default=None, help="Optional compact (<1 KB) incremental plan patch merged onto default stats plan")
    parser.add_argument("--sqlite-db", default=None, help="Optional SQLite DB path for --sql-spec or auto-JOIN queries")
    parser.add_argument("--sql-spec", default=None, help="Optional read-only sql_queries.json")
    parser.add_argument("--template", default=None, help="Optional Markdown report template with {{M:...}} tokens")
    parser.add_argument("--extra-fields", default=None, help="Optional JSON with extra case-specific output_contract fields")
    parser.add_argument("--key-cols", default=None, help="Optional comma-separated primary key columns for Stage 1 audit")
    parser.add_argument("--max-figures", type=int, default=4, help="Maximum auto-generated figures in Stage 4")
    args = parser.parse_args(argv)

    work = Path(args.work)
    out = Path(args.out)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Stage 0 — Contract discovery & early honest result.json draft
    # ------------------------------------------------------------------
    manifest_path = work / "stage0_manifest.json"
    cmd0 = [
        "--case", str(args.case),
        "--out-manifest", str(manifest_path),
        "--init-result", str(out / "result.json"),
    ]
    if args.input_dir:
        cmd0.extend(["--input-dir", str(args.input_dir)])
    _run_stage("stage0_discover.py", cmd0)
    manifest = read_json(manifest_path)

    discovered = _discover_inputs_from_manifest(manifest, args.dictionary)
    data_inputs: List[str] = list(discovered["data_inputs"])
    if args.primary_input:
        base_in = args.primary_input.split("::", 1)[0]
        if base_in not in data_inputs and args.primary_input not in data_inputs:
            data_inputs.insert(0, args.primary_input)

    if not data_inputs:
        print(
            json.dumps({
                "status": "partial",
                "reason": "No tabular or SQLite input files discovered in input directory.",
                "manifest": str(manifest_path),
                "result_json": str(out / "result.json"),
            }, ensure_ascii=False, indent=2)
        )
        return 0

    # ------------------------------------------------------------------
    # Stage 1 — Multi-source profiling, SQLite typeof() audit & parity
    # ------------------------------------------------------------------
    profile_path = work / "stage1_profile.json"
    profile_md = work / "stage1_profile.md"
    cmd1: List[str] = []
    for di in data_inputs:
        cmd1.extend(["--input", di])
    if discovered["dictionary"]:
        cmd1.extend(["--dictionary", str(discovered["dictionary"])])
    if args.key_cols:
        cmd1.extend(["--key-cols", str(args.key_cols)])
    cmd1.extend(["--out-json", str(profile_path), "--out-md", str(profile_md)])
    _run_stage("stage1_profile.py", cmd1)
    profile = read_json(profile_path)

    primary_tbl = _select_primary_table(profile, args.primary_input)
    primary_spec = args.primary_input or (_table_to_spec(primary_tbl) if primary_tbl else None)
    if not primary_spec:
        print(
            json.dumps({
                "status": "partial",
                "reason": "Stage 1 found no readable primary table.",
                "profile": str(profile_path),
                "result_json": str(out / "result.json"),
            }, ensure_ascii=False, indent=2)
        )
        return 0

    # ------------------------------------------------------------------
    # Stage 1.5 — Automatic multi-table SQLite read-only JOIN discovery
    # ------------------------------------------------------------------
    sqlite_db = args.sqlite_db or (discovered["sqlite_dbs"][0] if discovered["sqlite_dbs"] else None)
    auto_joins: List[Dict[str, Any]] = []
    merged_sql_queries: List[Dict[str, Any]] = []
    if args.sql_spec and Path(args.sql_spec).exists():
        loaded_sql = read_json(args.sql_spec)
        merged_sql_queries.extend(loaded_sql if isinstance(loaded_sql, list) else loaded_sql.get("queries", []))
    if sqlite_db and Path(sqlite_db).exists():
        auto_joins = discover_sqlite_auto_joins(sqlite_db)
        existing_ids = {str(q.get("id")) for q in merged_sql_queries if isinstance(q, dict)}
        for aj in auto_joins:
            if aj["id"] not in existing_ids:
                merged_sql_queries.append({
                    "id": aj["id"],
                    "description": aj["description"],
                    "sql": aj["sql"],
                })

    sql_spec_to_run: Optional[Path] = None
    if sqlite_db and merged_sql_queries:
        sql_spec_to_run = work / "effective_sql_queries.json"
        write_json(sql_spec_to_run, merged_sql_queries)

    # ------------------------------------------------------------------
    # Stage 2 — Rule-driven cleaning & audited read-only SQLite queries
    # ------------------------------------------------------------------
    effective_rules = _build_effective_rules(primary_tbl, discovered["dictionary"], args.rules, args.rules_patch)
    rules_path = work / "effective_rules.json"
    write_json(rules_path, effective_rules)

    cleaned_csv = work / "cleaned_data.csv"
    audited_csv = work / "cleaned_data_audited.csv"
    cleaning_audit_path = work / "stage2_cleaning_audit.json"
    cmd2 = [
        "--input", primary_spec,
        "--rules", str(rules_path),
        "--out-clean", str(cleaned_csv),
        "--out-audited", str(audited_csv),
        "--out-audit", str(cleaning_audit_path),
    ]
    if sqlite_db and sql_spec_to_run:
        cmd2.extend([
            "--sqlite-db", str(sqlite_db),
            "--sql-spec", str(sql_spec_to_run),
            "--sql-out-dir", str(work / "sql_results"),
        ])
    _run_stage("stage2_clean.py", cmd2)

    # If primary source came from a multi-table SQLite DB (no explicit override & no larger CSV)
    # and a clean non-fanout auto-JOIN enriched it with extra dimension columns, clean the joined CSV!
    used_auto_join = None
    if (
        not args.primary_input
        and primary_tbl
        and primary_tbl.get("source_type") == "sqlite"
        and auto_joins
    ):
        clean_joins = [
            aj for aj in auto_joins
            if aj["left_table"] == primary_tbl.get("table_name")
            and not aj.get("fanout_detected")
            and aj.get("inner_join_rows", 0) > 0
            and aj.get("added_columns")
        ]
        if clean_joins:
            best_join = max(clean_joins, key=lambda j: (j["inner_join_rows"], len(j["added_columns"])))
            joined_csv = work / "sql_results" / f"sql_{best_join['id']}.csv"
            if joined_csv.exists() and joined_csv.stat().st_size > 0:
                used_auto_join = best_join
                # Re-infer smart default rules on joined table (preserving any --rules-patch / merge_with_defaults)
                if not args.rules or (Path(args.rules).exists() and bool((read_json(args.rules) or {}).get("merge_with_defaults"))):
                    j_prof_path = work / "joined_profile.json"
                    j_cmd1 = ["--input", str(joined_csv), "--out-json", str(j_prof_path)]
                    if discovered["dictionary"]:
                        j_cmd1.extend(["--dictionary", str(discovered["dictionary"])])
                    _run_stage("stage1_profile.py", j_cmd1)
                    j_prof = read_json(j_prof_path)
                    j_tbl = (j_prof.get("tables") or [None])[0]
                    write_json(rules_path, _build_effective_rules(j_tbl, discovered["dictionary"], args.rules, args.rules_patch))
                primary_spec = str(joined_csv)
                cmd2_j = [
                    "--input", primary_spec,
                    "--rules", str(rules_path),
                    "--out-clean", str(cleaned_csv),
                    "--out-audited", str(audited_csv),
                    "--out-audit", str(cleaning_audit_path),
                ]
                if sqlite_db and sql_spec_to_run:
                    cmd2_j.extend([
                        "--sqlite-db", str(sqlite_db),
                        "--sql-spec", str(sql_spec_to_run),
                        "--sql-out-dir", str(work / "sql_results"),
                    ])
                _run_stage("stage2_clean.py", cmd2_j)

    # Record auto-join provenance inside stage2_cleaning_audit.json if any JOINs were discovered
    if auto_joins and cleaning_audit_path.exists():
        c2_obj = read_json(cleaning_audit_path)
        c2_obj["sqlite_auto_joins"] = auto_joins
        if used_auto_join:
            c2_obj["primary_source_promoted_from_auto_join"] = used_auto_join["id"]
        write_json(cleaning_audit_path, c2_obj)

    # ------------------------------------------------------------------
    # Stage 3 — Assumption-gated statistical suite, HC3 OLS & 3-way sensitivity
    # ------------------------------------------------------------------
    stats_path = work / "stage3_stats.json"
    ledger_path = work / "metrics_ledger.json"
    cmd3 = [
        "--input", str(cleaned_csv),
        "--raw-input", primary_spec,
        "--manifest", str(manifest_path),
        "--cleaning-audit", str(cleaning_audit_path),
        "--out-stats", str(stats_path),
        "--out-ledger", str(ledger_path),
    ]
    if args.plan and Path(args.plan).exists():
        cmd3.extend(["--plan", str(args.plan)])
    if args.plan_patch and Path(args.plan_patch).exists():
        cmd3.extend(["--plan-patch", str(args.plan_patch)])
    _run_stage("stage3_stats.py", cmd3)

    # ------------------------------------------------------------------
    # Stage 4 — Same-source scientific plotting (unit-aware + OLS diag)
    # ------------------------------------------------------------------
    fig_manifest_path = work / "figure_manifest.json"
    _run_stage("stage4_visualize.py", [
        "--input", str(cleaned_csv),
        "--stats", str(stats_path),
        "--cleaning-audit", str(cleaning_audit_path),
        "--out-dir", str(out / "figures"),
        "--out-manifest", str(fig_manifest_path),
        "--max-figures", str(args.max_figures),
    ])

    # ------------------------------------------------------------------
    # Stage 5 — Deterministic back-fill, evidence bundling & contract gate
    # ------------------------------------------------------------------
    cmd5 = [
        "--manifest", str(manifest_path),
        "--profile", str(profile_path),
        "--cleaning", str(cleaning_audit_path),
        "--stats", str(stats_path),
        "--ledger", str(ledger_path),
        "--figures", str(fig_manifest_path),
        "--out-dir", str(out),
    ]
    if args.template and Path(args.template).exists():
        cmd5.extend(["--template", str(args.template)])
    if args.extra_fields and Path(args.extra_fields).exists():
        cmd5.extend(["--extra-fields", str(args.extra_fields)])
    proc5 = _run_stage("stage5_report_audit.py", cmd5, allow_codes=(0, 2))

    audit5 = read_json(out / "stage5_audit_report.json")
    result_final = read_json(out / "result.json")
    print(json.dumps({
        "pipeline": "scientific-multistep-analysis",
        "case_id": result_final.get("case_id"),
        "status": result_final.get("status"),
        "primary_input": primary_spec,
        "dictionary": discovered["dictionary"],
        "auto_joins_discovered": len(auto_joins),
        "auto_join_promoted": used_auto_join["id"] if used_auto_join else None,
        "audit_passed": audit5.get("audit_passed"),
        "exit_code": audit5.get("exit_code"),
        "out_dir": str(out),
        "result_json": str(out / "result.json"),
    }, ensure_ascii=False, indent=2))
    return proc5.returncode


if __name__ == "__main__":
    raise SystemExit(main())
