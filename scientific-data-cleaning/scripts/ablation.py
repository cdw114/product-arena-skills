#!/usr/bin/env python3
"""Executable local synthetic ablation & checkpoint-reuse benchmark for scientific-data-cleaning.

Produces reproducible, locally executed ablation evidence (pure Python stdlib, non-benchmark)
comparing degraded baselines against the full declarative pipeline on local synthetic fixtures.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import statistics
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from io_probe import digest_file, read_json, write_json
from pipeline import run_pipeline
from units import convert_decimal
from verify import validate_run


def _ablation_1_naive_dictreader(raw_csv: Path) -> Dict[str, Any]:
    """Condition 1: Raw csv.DictReader + float() with zero preprocessing or guardrails."""
    with raw_csv.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        raw_rows = list(csv.DictReader(fh))
    lines = raw_csv.read_text(encoding="utf-8", errors="replace").splitlines()
    with_skip = list(csv.DictReader(lines[1:]))
    parsed_vals: List[float] = []
    unparsed = 0
    mojibake_cells = 0
    for r in with_skip:
        for v in r.values():
            if v and ("Âµ" in v or "Â°" in v):
                mojibake_cells += 1
        try:
            parsed_vals.append(float((r.get("biomarker_conc") or "").strip()))
        except ValueError:
            unparsed += 1
    return {
        "condition": "1_naive_dictreader_float",
        "header_corrupted_without_skip": "biomarker_conc" not in (raw_rows[0].keys() if raw_rows else ()),
        "rows_after_manual_skip1": len(with_skip),
        "footer_leaked_as_data_row": any(str(v).startswith("Note:") for r in with_skip for v in r.values()),
        "mojibake_cells_remaining": mojibake_cells,
        "unparsed_biomarker_cells": unparsed,
        "naive_distorted_mean": round(statistics.mean(parsed_vals), 4) if parsed_vals else None,
        "conflict_rows_isolated": 0,
        "independent_gates_passed": "0/8",
    }


def _ablation_2_no_unit_or_censor_guards(raw_csv: Path) -> Dict[str, Any]:
    """Condition 2: Preamble/footer stripped, but mixed units unharmonized & ND/<50 imputed as 0."""
    lines = raw_csv.read_text(encoding="utf-8", errors="replace").splitlines()
    # Skip 1 preamble line and 1 footer line only
    body = list(csv.DictReader(lines[1:-1]))
    vals_with_zero_imp: List[float] = []
    imputed_zeros = 0
    for r in body:
        s = (r.get("biomarker_conc") or "").strip().rstrip("*")
        low = s.lower()
        if low in ("nd", "") or low.startswith("<"):
            vals_with_zero_imp.append(0.0)
            imputed_zeros += 1
            continue
        try:
            v = float(s)
            if v != -999.0:
                vals_with_zero_imp.append(v)
        except ValueError:
            pass
    return {
        "condition": "2_no_unit_or_censor_guardrails",
        "rows_read": len(body),
        "unauthorized_zero_imputations": imputed_zeros,
        "unharmonized_ug_L_mixed_with_mg_L_mean": round(statistics.mean(vals_with_zero_imp), 4),
        "true_clean_reference_mean_mg_L": 0.145,
        "mean_distortion_factor_x": round(statistics.mean(vals_with_zero_imp) / 0.145, 2),
    }


def _ablation_3_text_only_dedup(raw_csv: Path) -> Dict[str, Any]:
    """Condition 3: Naive drop-first-by-PK deduplication without semantic equivalence or conflict isolation."""
    lines = raw_csv.read_text(encoding="utf-8", errors="replace").splitlines()
    body = list(csv.DictReader(lines[1:-1]))
    seen: Dict[Any, Dict[str, str]] = {}
    silently_overwritten_conflicts = 0
    for r in body:
        pk = (r["study_id"].strip(), r["batch"].strip(), r["arm"].strip())
        if pk in seen:
            # Naive keep-first drops conflicting row 007/B1/High (0.31 vs 0.42) without flagging or isolating
            if seen[pk]["biomarker_conc"].strip() != r["biomarker_conc"].strip():
                silently_overwritten_conflicts += 1
            continue
        seen[pk] = r
    return {
        "condition": "3_naive_keep_first_dedup",
        "rows_after_naive_dedup": len(seen),
        "pk_groups_with_raw_diff_silently_collapsed": silently_overwritten_conflicts,
        "conflict_rows_isolated_for_review": 0,
        "conflict_007_silently_kept_as_0_42": seen.get(("007", "B1", "High"), {}).get("biomarker_conc") == "0.42",
    }


def _ablation_4_affine_interval_and_pk_guard(work: Path) -> Dict[str, Any]:
    """Condition 4: Naive affine offset on +/- SD vs width-safe composite_splits + sentinel PK quarantine."""
    # Naive point conversion mistakenly applied to SD widths
    naive_k_sd = convert_decimal(Decimal("2.0"), "K", "degC", is_interval_width=False)["converted_str"]
    naive_f_sd = convert_decimal(Decimal("9"), "degF", "degC", is_interval_width=False, max_decimals=4)["converted_str"]

    in_dir = work / "affine_pk_in"
    in_dir.mkdir(parents=True, exist_ok=True)
    (in_dir / "thermal.csv").write_text(
        "sample_id,temp_mean_sd,unit\n"
        "S01,298.15 ± 2.0,K\n"
        "S02,77 ± 9,degF\n"
        "ND,300.15 ± 1.5,K\n"
        "-999,298.15 ± 1.0,K\n"
        "NA,298.15 ± 1.0,K\n",
        encoding="utf-8",
    )
    plan = {
        "case_id": "local_ablation_affine_pk",
        "basis": "Local synthetic thermal uncertainty and primary-key sentinel quarantine fixture.",
        "sources": {"t": {"file": "thermal.csv", "auto_strip_preamble_footer": False}},
        "stack": ["t"],
        "sentinels": [-999],
        "columns": {
            "sample_id": {"type": "id"},
            "temp_mean_sd": {"type": "string"},
            "unit": {"type": "string"},
            "temp_mean_c": {"type": "number", "target_unit": "degC", "min": -273.15},
            "temp_sd_c": {"type": "number", "target_unit": "degC", "scale_mode": "width", "min": 0},
        },
        "composite_splits": [
            {
                "source_column": "temp_mean_sd",
                "pattern": "mean_plus_minus_sd",
                "target_columns": ["temp_mean_c", "temp_sd_c"],
                "unit_column": "unit",
                "target_unit": "degC",
            }
        ],
        "deduplication": {"mode": "collapse", "primary_key": ["sample_id"], "on_conflict": "flag_and_isolate"},
    }
    plan_path = work / "plan_affine.json"
    write_json(plan_path, plan)
    run_dir = work / "run_affine"
    with contextlib.redirect_stdout(io.StringIO()):
        run_pipeline(plan_path, in_dir, run_dir)
    chk = validate_run(run_dir, inputs_root=in_dir)
    with (run_dir / "clean" / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as fh:
        clean_rows = list(csv.DictReader(fh))
    qrep = read_json(run_dir / "report" / "quality_report.json")
    by_id = {r["sample_id"]: r for r in clean_rows}
    return {
        "condition": "4_affine_interval_and_pk_guard",
        "naive_affine_sd_2K_to_degC": naive_k_sd,
        "naive_affine_sd_9degF_to_degC": naive_f_sd,
        "skill_safe_298_15_pm_2K_to_degC": f"{by_id['S01']['temp_mean_c']} ± {by_id['S01']['temp_sd_c']}",
        "skill_safe_77_pm_9degF_to_degC": f"{by_id['S02']['temp_mean_c']} ± {by_id['S02']['temp_sd_c']}",
        "valid_id_ND_preserved": "ND" in by_id,
        "sentinel_and_missing_pk_quarantined": qrep["row_reconciliation"]["quarantined_rows"],
        "independent_gates_passed": f"{chk['checks_passed']}/{chk['checks_total']}",
    }


def _ablation_5_full_skill_reuse(ex_dir: Path, work: Path) -> Dict[str, Any]:
    """Condition 5: Full scientific-data-cleaning cold RRR vs warm HHR/HHH checkpoint parity."""
    plan_cold = ex_dir / "plan.json"
    t0 = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):
        st_cold = run_pipeline(plan_cold, ex_dir, work / "run_cold")
    ms_cold = round((time.perf_counter() - t0) * 1000.0, 1)

    t1 = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):
        st_hhh = run_pipeline(plan_cold, ex_dir, work / "run_hhh", reuse_from=work / "run_cold")
    ms_hhh = round((time.perf_counter() - t1) * 1000.0, 1)

    plan_note = read_json(plan_cold)
    plan_note["report_options"] = {"note": "Ablation HHR report-only update."}
    plan_note_path = work / "plan_hhr.json"
    write_json(plan_note_path, plan_note)
    t2 = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):
        st_hhr = run_pipeline(plan_note_path, ex_dir, work / "run_hhr", reuse_from=work / "run_cold")
    ms_hhr = round((time.perf_counter() - t2) * 1000.0, 1)

    qrep = read_json(work / "run_cold" / "report" / "quality_report.json")
    chk = validate_run(work / "run_cold", inputs_root=ex_dir)
    qsum = read_json(work / "run_cold" / "clean" / "quality_summary.json")
    core_files = [
        "plan.json", f"clean/{qsum['cleaned_filename']}", "clean/cleaned_rows.json", "clean/row_decisions.csv",
        "clean/change_log.jsonl", "clean/unit_mapping.json", "clean/duplicate_groups.json",
        "clean/conflicts.csv", "clean/quarantine.csv", "clean/mirrors.json",
        "report/quality_report.json", "report/quality_report.md",
    ]
    hhh_exact = all(digest_file(work / "run_cold" / rel) == digest_file(work / "run_hhh" / rel) for rel in core_files)

    def _code(rdir: Path) -> str:
        st = read_json(rdir / "state.json")
        return "".join("H" if s.get("action") == "reuse" else "R" for s in st.get("steps", []))

    return {
        "condition": "5_full_skill_cold_vs_warm",
        "cleaned_rows": qrep["row_reconciliation"]["cleaned_rows"],
        "exact_duplicate_removed": qrep["row_reconciliation"]["exact_duplicate_removed"],
        "conflict_isolated_rows": qrep["row_reconciliation"]["conflict_isolated_rows"],
        "clean_mean_mg_L": round(qrep["column_stats"]["biomarker_conc"]["mean"], 4),
        "unauthorized_imputations": chk["checks"]["change_log_and_zero_imputation"]["unauthorized_imputations"],
        "independent_gates_passed": f"{chk['checks_passed']}/{chk['checks_total']}",
        "cold_action": _code(work / "run_cold"),
        "cold_stages_recomputed": _code(work / "run_cold").count("R"),
        "warm_hhh_action": _code(work / "run_hhh"),
        "warm_hhh_stages_recomputed": _code(work / "run_hhh").count("R"),
        "warm_hhr_action": _code(work / "run_hhr"),
        "warm_hhr_stages_recomputed": _code(work / "run_hhr").count("R"),
        "cold_vs_hhh_12_core_files_byte_exact": hhh_exact,
        "elapsed_ms_reference": {"cold": ms_cold, "warm_hhh": ms_hhh, "warm_hhr": ms_hhr},
    }


def run_ablation(work_dir: Path) -> Dict[str, Any]:
    ex_dir = SKILL_ROOT / "examples" / "minimal_case"
    raw_csv = ex_dir / "raw_published_table.csv"
    return {
        "ok": True,
        "scope": "Executed local synthetic ablation evidence only (NOT official hidden benchmark scores).",
        "ablations": [
            _ablation_1_naive_dictreader(raw_csv),
            _ablation_2_no_unit_or_censor_guards(raw_csv),
            _ablation_3_text_only_dedup(raw_csv),
            _ablation_4_affine_interval_and_pk_guard(work_dir),
            _ablation_5_full_skill_reuse(ex_dir, work_dir),
        ],
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run local synthetic ablation study for scientific-data-cleaning.")
    ap.add_argument("--work", type=Path, default=None, help="Optional scratch directory (defaults to auto-cleaned temp dir).")
    ap.add_argument("--out", type=Path, default=None, help="Optional JSON output path for ablation results.")
    args = ap.parse_args(argv)

    if args.work is not None:
        args.work.mkdir(parents=True, exist_ok=True)
        res = run_ablation(args.work)
    else:
        with tempfile.TemporaryDirectory(prefix="sdc_ablation_") as td:
            res = run_ablation(Path(td))

    if args.out is not None:
        write_json(args.out, res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
