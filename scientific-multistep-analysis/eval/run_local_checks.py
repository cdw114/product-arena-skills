#!/usr/bin/env python3
"""Executable 6-condition local synthetic ablation, checkpoint-reuse & failure-recovery benchmark.

Produces honest, locally executed evidence on synthetic fixtures (NOT official hidden benchmark scores).
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from io_contract import compare_rows, load_table, read_json, write_json
from run_analysis import run_pipeline
from verify_replay import compare_replay


def _ablation_1_naive_vs_id_and_sentinel_guards(demo_dir: Path) -> Dict[str, Any]:
    """Condition 1: Naive csv.DictReader + float() vs 10-class separation + ID exclusion."""
    raw_lines = (demo_dir / "sample_data.csv").read_text(encoding="utf-8").splitlines()
    raw_hdr_broken = "biomarker_conc" not in list(csv.DictReader(raw_lines).fieldnames or [])
    body = list(csv.DictReader(raw_lines[1:-1]))
    naive_vals: List[float] = []
    for r in body:
        try:
            naive_vals.append(float(r["biomarker_conc"]))
        except ValueError:
            pass
    naive_id_mean = statistics.mean(float(r["sample_id"]) for r in body)
    return {
        "condition": "1_naive_script_baseline",
        "preamble_corrupts_header": raw_hdr_broken,
        "naive_biomarker_mean_with_sentinel_minus999": round(statistics.mean(naive_vals), 4),
        "naive_meaningless_sample_id_mean": round(naive_id_mean, 2),
        "independent_verification_gates": "not_executed_under_gate",
    }


def _ablation_2_sqlite_row_parity(work: Path) -> Dict[str, Any]:
    """Condition 2: Row-count-only check vs row-level compare_rows() CSV-vs-SQLite parity."""
    d = work / "parity_case"
    d.mkdir(parents=True, exist_ok=True)
    (d / "iris_like.csv").write_text(
        "Sepal_Length (cm),Petal_Width (cm),Species\n"
        "5.1,0.2,setosa\n4.9,0.2,setosa\n4.7,<0.001,setosa\n6.2,1.5,versicolor\n",
        encoding="utf-8",
    )
    con = sqlite3.connect(d / "mirror.sqlite")
    con.execute("CREATE TABLE iris_tbl (sepal_length REAL, petal_width REAL, species TEXT)")
    con.executemany("INSERT INTO iris_tbl VALUES (?,?,?)", [(5.1, 0.2, "setosa"), (4.9, 0.3, "setosa"), (4.7, 0.09, "setosa"), (6.2, 1.5, "versicolor")])
    con.commit()
    con.close()

    m_csv, r_csv = load_table(d / "iris_like.csv")
    m_sq, r_sq = load_table(d / "mirror.sqlite")
    cmp = compare_rows("iris_like.csv", r_csv, m_csv["headers"], "mirror.sqlite", r_sq, m_sq["headers"])
    return {
        "condition": "2_row_level_sqlite_parity",
        "row_count_match_would_miss_drift": cmp["row_count_match"],
        "exact_multiset_match": cmp["exact_multiset_match"],
        "differing_columns_detected": cmp["differing_columns"],
        "exact_differing_rows_located": [p["row_idx"] for p in cmp["positional_row_diffs"]],
    }


def _ablation_3_direction_flip_sensitivity(work: Path) -> Dict[str, Any]:
    """Condition 3: Outlier direction-flip row locator vs unflagged pooled mean comparison."""
    d = work / "flip_case"
    d.mkdir(parents=True, exist_ok=True)
    # Group B is lower than Group A on 7 of 8 rows, but 1 extreme outlier (row 16: 500.0) flips mean(B) > mean(A)!
    rows = [
        "sample_id,arm,outcome",
        "1,A,10.0", "2,A,10.2", "3,A,10.4", "4,A,10.1", "5,A,10.3", "6,A,10.5", "7,A,10.2", "8,A,10.3",
        "9,B,8.0", "10,B,8.2", "11,B,8.1", "12,B,8.3", "13,B,8.0", "14,B,8.2", "15,B,8.1", "16,B,500.0",
    ]
    (d / "flip.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    write_json(d / "case.json", {"case_id": "ablation_direction_flip"})
    with contextlib.redirect_stdout(io.StringIO()):
        run_pipeline(d, work / "flip_w", work / "flip_o", case_path=d / "case.json")
    sta = read_json(work / "flip_o" / "stats_results.json")
    s0 = sta["sensitivity"][0]
    return {
        "condition": "3_outlier_direction_flip_locator",
        "effect_delta_cleaned_with_outlier": round(s0["effect_delta_cleaned"], 4),
        "effect_delta_without_outlier": round(s0["effect_delta_no_outliers"], 4),
        "direction_flipped_detected": s0["direction_flipped_without_outliers"],
        "driving_outlier_raw_rows": s0["driving_outlier_raw_rows"],
        "verdict": s0["verdict"],
    }


def _ablation_4_edge_case_guardrails(work: Path) -> Dict[str, Any]:
    """Condition 4: Exact U=0 separation, empty IQR, and pandas unnamed/duplicate headers."""
    d = work / "edge_case"
    d.mkdir(parents=True, exist_ok=True)
    (d / "edge.csv").write_text(
        ",id,arm,score,flat_col,\n"
        "0,S1,Ctrl,1.0,5,\n1,S2,Ctrl,1.2,5,\n2,S3,Ctrl,1.1,5,\n3,S4,Ctrl,1.3,5,\n"
        "4,S5,Treat,9.0,5,\n5,S6,Treat,9.2,5,\n6,S7,Treat,9.1,5,\n7,S8,Treat,9.5,5,\n",
        encoding="utf-8",
    )
    write_json(d / "case.json", {"case_id": "ablation_edge_guards"})
    with contextlib.redirect_stdout(io.StringIO()):
        res = run_pipeline(d, work / "edge_w", work / "edge_o", case_path=d / "case.json")
    sta = read_json(work / "edge_o" / "stats_results.json")
    cln = read_json(work / "edge_o" / "cleaning_audit.json")
    gc = next(g for g in sta["group_comparisons"] if g["value_col"] == "score")
    return {
        "condition": "4_edge_guards_U0_emptyIQR_messyHdr",
        "passed": res["passed"],
        "id_and_unnamed_excluded_from_stats": "id" not in sta["descriptives"] and "unnamed_1" not in sta["descriptives"],
        "u0_rank_biserial_r": round(gc["effect_size"], 4),
        "flat_col_iqr_degenerate_safe": cln["outlier_summary"]["flat_col"]["iqr_degenerate"],
        "checks": res["checks"],
    }


def _ablation_5_checkpoint_reuse_cascade(demo_dir: Path, work: Path) -> Dict[str, Any]:
    """Condition 5: Full 5-stage content-addressed checkpoint reuse cascade (RRRRR -> HHHHH/HHHHR/HHRRR/HRRRR)."""
    case_p = demo_dir / "sample_case.json"
    runs: Dict[str, Dict[str, Any]] = {}

    def _exec(name: str, patch: Dict[str, Any] | None = None, reuse: Path | None = None) -> Dict[str, Any]:
        w, o = work / f"cp_{name}_w", work / f"cp_{name}_o"
        pp = None
        if patch is not None:
            pp = work / f"cp_{name}_patch.json"
            write_json(pp, patch)
        t0 = time.perf_counter()
        with contextlib.redirect_stdout(io.StringIO()):
            r = run_pipeline(demo_dir, w, o, case_path=case_p, patch_path=pp, reuse_from=reuse)
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        runs[name] = {"work": w, "out": o, "res": r, "ms": dt_ms}
        return r

    r_cold = _exec("cold")
    r_hhh = _exec("unchanged", reuse=runs["cold"]["work"])
    r_rep = _exec("report_edit", patch={"report": {"note": "Report-only edit"}}, reuse=runs["cold"]["work"])
    r_vis = _exec("visual_edit", patch={"visual": {"title_prefix": "Updated Chart"}}, reuse=runs["cold"]["work"])
    r_ana = _exec("analysis_edit", patch={"analysis": {"target_columns": ["biomarker_conc"]}}, reuse=runs["cold"]["work"])
    r_cln = _exec("clean_edit", patch={"clean": {"duplicate_policy": {"action": "drop_exact"}}}, reuse=runs["cold"]["work"])

    exact_hhh, diffs = compare_replay(runs["cold"]["out"], runs["unchanged"]["out"])
    sta_cold = read_json(runs["cold"]["out"] / "stats_results.json")
    return {
        "condition": "5_full_skill_checkpoint_cascade",
        "cold_biomarker_mean_clean": round(sta_cold["descriptives"]["biomarker_conc"]["mean"], 4),
        "sample_id_excluded_from_stats": "sample_id" not in sta_cold["descriptives"],
        "cold_checks": r_cold["checks"],
        "cascade": {
            "cold": {"phases": r_cold["phases"], "recomputed": r_cold["phases"].count("R"), "ms": runs["cold"]["ms"]},
            "unchanged": {"phases": r_hhh["phases"], "recomputed": r_hhh["phases"].count("R"), "ms": runs["unchanged"]["ms"], "byte_exact": exact_hhh, "diffs": diffs},
            "report_edit": {"phases": r_rep["phases"], "recomputed": r_rep["phases"].count("R"), "ms": runs["report_edit"]["ms"]},
            "visual_edit": {"phases": r_vis["phases"], "recomputed": r_vis["phases"].count("R"), "ms": runs["visual_edit"]["ms"]},
            "analysis_edit": {"phases": r_ana["phases"], "recomputed": r_ana["phases"].count("R"), "ms": runs["analysis_edit"]["ms"]},
            "clean_edit": {"phases": r_cln["phases"], "recomputed": r_cln["phases"].count("R"), "ms": runs["clean_edit"]["ms"]},
        },
    }


def _ablation_6_mid_pipeline_failure_recovery(demo_dir: Path, work: Path) -> Dict[str, Any]:
    """Condition 6: Mid-pipeline Stage-2 failure preserves Stage-1 checkpoint, leaves no stale result.json, and recovers via --reuse."""
    case_p = demo_dir / "sample_case.json"
    bad_p = work / "bad_pk_patch.json"
    write_json(bad_p, {"clean": {"duplicate_policy": {"action": "drop_exact", "primary_key": ["nonexistent_pk_col"]}}})
    w_fail, o_fail = work / "fail_w", work / "fail_o"
    failed_err = ""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            run_pipeline(demo_dir, w_fail, o_fail, case_path=case_p, patch_path=bad_p)
    except Exception as exc:
        failed_err = f"{type(exc).__name__}: {exc}"

    st_fail = read_json(w_fail / "state.json")
    has_stale_result = (o_fail / "result.json").exists()

    # Recover by fixing config and reusing completed Stage-1 ingest from the failed work directory
    w_rec, o_rec = work / "rec_w", work / "rec_o"
    w_cold, o_cold = work / "rec_cold_w", work / "rec_cold_o"
    with contextlib.redirect_stdout(io.StringIO()):
        r_rec = run_pipeline(demo_dir, w_rec, o_rec, case_path=case_p, reuse_from=w_fail)
        run_pipeline(demo_dir, w_cold, o_cold, case_path=case_p)
    exact_parity, diffs = compare_replay(o_rec, o_cold)
    return {
        "condition": "6_mid_pipeline_failure_recovery",
        "failed_stage_recorded": st_fail.get("failed_phase"),
        "failed_state_status": st_fail.get("status"),
        "ingest_preserved_on_failure": any(s["phase"] == "ingest" and s["complete"] for s in st_fail.get("steps", [])),
        "stale_result_json_blocked": not has_stale_result,
        "failure_message": failed_err[:120],
        "recovery_phases": r_rec["phases"],
        "recovery_passed": r_rec["passed"],
        "recovery_matches_cold_byte_exact": exact_parity,
        "recovery_diffs": diffs,
    }


def run_local_checks(work_dir: Path) -> Dict[str, Any]:
    demo_dir = ROOT / "examples" / "minimal_demo"
    a1 = _ablation_1_naive_vs_id_and_sentinel_guards(demo_dir)
    a2 = _ablation_2_sqlite_row_parity(work_dir)
    a3 = _ablation_3_direction_flip_sensitivity(work_dir)
    a4 = _ablation_4_edge_case_guardrails(work_dir)
    a5 = _ablation_5_checkpoint_reuse_cascade(demo_dir, work_dir)
    a6 = _ablation_6_mid_pipeline_failure_recovery(demo_dir, work_dir)
    all_ok = (
        a1["preamble_corrupts_header"] is True
        and a2["exact_multiset_match"] is False
        and a2["exact_differing_rows_located"] == [2, 3]
        and a3["direction_flipped_detected"] is True
        and a3["driving_outlier_raw_rows"] == [16]
        and a4["passed"] is True
        and a4["id_and_unnamed_excluded_from_stats"] is True
        and a5["cascade"]["unchanged"]["byte_exact"] is True
        and a5["cascade"]["report_edit"]["phases"] == "HHHHR"
        and a6["failed_stage_recorded"] == "clean"
        and a6["stale_result_json_blocked"] is True
        and a6["recovery_phases"] == "HRRRR"
        and a6["recovery_matches_cold_byte_exact"] is True
    )
    return {
        "ok": all_ok,
        "scope": "Executed local synthetic mechanism & checkpoint-recovery checks only (NOT official platform evaluation or Base-Agent gain proof).",
        "ablations": [a1, a2, a3, a4, a5, a6],
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run 6-condition local synthetic ablation for scientific-multistep-analysis.")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="msda_checks_") as td:
        res = run_local_checks(Path(td))
    if args.out is not None:
        write_json(args.out, res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
