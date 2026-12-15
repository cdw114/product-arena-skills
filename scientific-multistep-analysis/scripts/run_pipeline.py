#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_pipeline.py — One-command end-to-end orchestrator for Stages 0-5 of
scientific-multistep-analysis.

Zero-config fast path:
  python3 -B "$SKILL_DIR/scripts/run_pipeline.py" \
    --case /input/case.json \
    --work /app/work \
    --out /app/output

Automatically discovers inputs (CSV/TSV/JSON/JSONL/XLSX/SQLite + field dictionaries),
profiles all tables & cross-source parity, cleans with safe non-destructive defaults
(or custom --rules), runs assumption-gated statistics & sensitivity checks (or custom
--plan), renders same-source scientific plots, back-fills analysis_report.md (and
report.md when expected), bundles audit/reproducibility evidence to --out, and emits
a contract-verified result.json.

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

from common_io import load_tabular_file, read_json, write_json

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


def _select_primary_source(profile: Dict[str, Any], explicit_primary: Optional[str]) -> Optional[str]:
    if explicit_primary:
        return explicit_primary
    tables = profile.get("tables", [])
    if not tables:
        return None
    # Prefer non-empty table with largest row_count; tie-break preferring delimited/xlsx snapshot over sqlite
    type_priority = {"csv": 4, "tsv": 4, "xlsx": 3, "json": 2, "jsonl": 2, "sqlite": 1}

    def _score(t: Dict[str, Any]):
        rc = int(t.get("row_count") or 0)
        cc = int(t.get("column_count") or 0)
        tp = type_priority.get(str(t.get("source_type", "")), 0)
        return (1 if rc > 0 else 0, rc, cc, tp)

    best = max(tables, key=_score)
    sp = str(best.get("source_path") or "")
    tname = best.get("table_name")
    if best.get("source_type") in ("sqlite", "xlsx") and tname:
        return f"{sp}::{tname}"
    return sp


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
    parser.add_argument("--rules", default=None, help="Optional declarative Stage 2 rules.json")
    parser.add_argument("--plan", default=None, help="Optional declarative Stage 3 analysis_plan.json")
    parser.add_argument("--sqlite-db", default=None, help="Optional SQLite DB path for --sql-spec queries")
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
    # Stage 1 — Multi-source profiling, dictionary alignment & parity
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

    primary_spec = _select_primary_source(profile, args.primary_input)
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
    # Stage 2 — Rule-driven cleaning & optional read-only SQLite queries
    # ------------------------------------------------------------------
    if args.rules and Path(args.rules).exists():
        rules_path = Path(args.rules)
    else:
        rules_path = work / "default_rules.json"
        write_json(rules_path, DEFAULT_SAFE_RULES)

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
    sqlite_db = args.sqlite_db or (discovered["sqlite_dbs"][0] if discovered["sqlite_dbs"] else None)
    if sqlite_db and args.sql_spec and Path(args.sql_spec).exists():
        cmd2.extend([
            "--sqlite-db", str(sqlite_db),
            "--sql-spec", str(args.sql_spec),
            "--sql-out-dir", str(work / "sql_results"),
        ])
    _run_stage("stage2_clean.py", cmd2)

    # ------------------------------------------------------------------
    # Stage 3 — Assumption-gated statistical suite & metrics ledger
    # ------------------------------------------------------------------
    stats_path = work / "stage3_stats.json"
    ledger_path = work / "metrics_ledger.json"
    cmd3 = [
        "--input", str(cleaned_csv),
        "--raw-input", primary_spec,
        "--cleaning-audit", str(cleaning_audit_path),
        "--out-stats", str(stats_path),
        "--out-ledger", str(ledger_path),
    ]
    if args.plan and Path(args.plan).exists():
        cmd3.extend(["--plan", str(args.plan)])
    _run_stage("stage3_stats.py", cmd3)

    # ------------------------------------------------------------------
    # Stage 4 — Same-source scientific plotting (unit-aware)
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
        "audit_passed": audit5.get("audit_passed"),
        "exit_code": audit5.get("exit_code"),
        "out_dir": str(out),
        "result_json": str(out / "result.json"),
    }, ensure_ascii=False, indent=2))
    return proc5.returncode


if __name__ == "__main__":
    raise SystemExit(main())
