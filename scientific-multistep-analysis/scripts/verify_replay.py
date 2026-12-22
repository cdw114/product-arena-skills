#!/usr/bin/env python3
"""Independent pure-stdlib double-precision verifier & deterministic replay checker for scientific-multistep-analysis."""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from io_contract import PROTECTED_COMPUTED_KEYS, digest_file, format_significant, read_json, require, validate_contract_schema


def _has_unresolved_m(obj: Any) -> bool:
    if isinstance(obj, str):
        return "{{M:" in obj
    if isinstance(obj, list):
        return any(_has_unresolved_m(v) for v in obj)
    if isinstance(obj, dict):
        return any(_has_unresolved_m(v) for v in obj.values())
    return False


def _close(a: float, b: float, label: str, rel: float = 1e-9, abs_tol: float = 1e-10) -> None:
    require(math.isfinite(a) and math.isfinite(b) and math.isclose(a, b, rel_tol=rel, abs_tol=abs_tol), f"Drift on {label}: recomputed={a} vs reported={b}")


def _quantile_linear(sorted_vals: List[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (pos - lo) * (sorted_vals[hi] - sorted_vals[lo])


def _dir_hashes(d: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not d.is_dir():
        return out
    for p in sorted(d.rglob("*")):
        if "__pycache__" in p.parts:
            continue
        require(not p.is_symlink(), f"Forbidden symlink: {p}")
        if p.is_file():
            out[p.relative_to(d).as_posix()] = digest_file(p)
    return out


def _norm_expected_rel(ef: Any) -> str:
    rel = str(ef).strip().replace("\\", "/")
    for pref in ("/app/output/", "app/output/", "./output/", "output/", "./"):
        if rel.startswith(pref):
            rel = rel[len(pref) :]
    return rel


def _canonical_result(obj: Dict[str, Any]) -> Dict[str, Any]:
    """Strip run-specific phase actions while preserving every business/scientific field for replay comparison."""
    out = json.loads(json.dumps(obj))
    if isinstance(out.get("compliance_checks"), dict):
        out["compliance_checks"].pop("phases", None)
    return out


def _verify_model(reg, rows):
    """Check F from residual sums and HC3 independently for simple regressions."""
    points = reg["fitted_preview"]
    cohort = [rows[i] for i in points["raw_row_idx"]]
    y = [float(r[reg["target"]]) for r in cohort]
    n, p = len(y), len(reg["features"])
    require(n == reg["n"] and y == points["y"], "OLS cohort or outcome drift")
    rss = math.fsum(r*r for r in points["resid"])
    tss = statistics.variance(y) * (n-1)
    _close(1 - rss/tss, reg["r2"], "OLS R²")
    _close(max(0.0, tss/rss-1) * (n-p-1)/p, reg["f_stat"], "OLS F", rel=1e-7)
    if p != 1 or reg["categorical_reference_levels"]:
        return
    term = reg["terms"][1]
    x = [float(r[term["term"]]) for r in cohort]
    mu, ym = statistics.mean(x), statistics.mean(y)
    dx = [v-mu for v in x]
    ss = math.fsum(d*d for d in dx)
    slope = math.fsum(d*(v-ym) for d,v in zip(dx,y))/ss
    _close(slope, term["estimate"], "simple OLS slope")
    # Deleted slope differences give the HC3 variance without a matrix inverse.
    changes = [d * (v-ym-slope*d) / (ss*(1-1/n)-d*d) for d,v in zip(dx,y)]
    _close(math.hypot(*changes), term["se_hc3"], "simple OLS HC3 SE", rel=1e-6, abs_tol=1e-14)
    _close(term["p_classic"], reg["p_value"], "single-predictor F and t p-values", rel=1e-6)


def verify_run(
    work_dir: Path,
    out_dir: Path,
    *,
    input_dir: Optional[Path] = None,
    case_path: Optional[Path] = None,
    allow_pending_delivery: bool = False,
) -> Dict[str, Any]:
    """Independently verify checkpoint hashes, published parity, row lineage, double-precision stdlib arithmetic, figure data, backfill, and contract."""
    checks: Dict[str, Any] = {}

    # 1. Checkpoint & input SHA-256 chain + published-vs-work exact parity
    state = read_json(work_dir / "state.json")
    require(state.get("status") in ("completed", "partial"), f"Invalid pipeline state: {state.get('status')}")
    steps = state.get("steps") or []
    require([s["phase"] for s in steps] == ["ingest", "clean", "analyze", "visualize", "report"], "Incomplete 5-stage checkpoint chain.")
    for s in steps:
        require(s.get("complete") is True, f"Stage {s['phase']} incomplete.")
        require(_dir_hashes(work_dir / s["phase"]) == s["outputs"], f"Stage {s['phase']} checkpoint files altered.")
    if input_dir is not None:
        for rel, sha in (state.get("inputs") or {}).items():
            fp = (input_dir / rel).resolve()
            require(fp.is_file() and digest_file(fp) == sha, f"Input file drift on {rel}")
    for w_rel, o_rel in [
        ("ingest/ingest_catalog.json", "ingest_catalog.json"),
        ("clean/cleaned_data.csv", "cleaned_data.csv"),
        ("clean/cleaned_data_audited.csv", "cleaned_data_audited.csv"),
        ("clean/exclusion_ledger.json", "exclusion_ledger.json"),
        ("clean/denominator_provenance.json", "denominator_provenance.json"),
        ("clean/cleaning_audit.json", "cleaning_audit.json"),
        ("analyze/stats_results.json", "stats_results.json"),
        ("analyze/metrics_ledger.json", "metrics_ledger.json"),
        ("visualize/figure_manifest.json", "figure_manifest.json"),
        ("report/analysis_report.md", "analysis_report.md"),
    ]:
        wp, op = work_dir / w_rel, out_dir / o_rel
        require(wp.is_file() and op.is_file(), f"Missing published or stage artifact: {o_rel}")
        require(digest_file(wp) == digest_file(op), f"Published artifact {o_rel} diverged from verified stage output {w_rel}")
    checks["checkpoint_chain"] = {"passed": True, "phases": [s["action"] for s in steps]}

    # 2. Row conservation & exclusion ledger consistency
    cleaned_csv = out_dir / "cleaned_data.csv"
    with cleaned_csv.open("r", encoding="utf-8", newline="") as fh:
        clean_rows = list(csv.DictReader(fh))
    clean_audit = read_json(out_dir / "cleaning_audit.json")
    excl_ledger = read_json(out_dir / "exclusion_ledger.json")
    denom_prov = read_json(out_dir / "denominator_provenance.json")
    raw_n = int(clean_audit["raw_rows"])
    clean_n = int(clean_audit["cleaned_rows"])
    dropped_n = int(clean_audit["dropped_rows"])
    require(len(clean_rows) == clean_n, f"cleaned_data.csv row count {len(clean_rows)} != audit {clean_n}")
    require(raw_n - dropped_n == clean_n, f"Row conservation failed: {raw_n} - {dropped_n} != {clean_n}")
    row_excl_sum = sum(int(e.get("rows_removed", 0)) for e in excl_ledger.get("steps", []))
    require(row_excl_sum == dropped_n, f"Exclusion ledger rows_removed ({row_excl_sum}) != dropped_rows ({dropped_n})")
    checks["row_conservation_and_lineage"] = {"passed": True, "raw_rows": raw_n, "cleaned_rows": clean_n, "dropped_rows": dropped_n}

    # 3. Independent pure-stdlib double-precision arithmetic recomputation (no numpy/scipy!)
    stats_doc = read_json(out_dir / "stats_results.json")
    ledger = read_json(out_dir / "metrics_ledger.json")
    recomputed_cols = 0
    for col, rep in (stats_doc.get("descriptives") or {}).items():
        require(col in denom_prov, f"Missing column {col!r} in denominator_provenance.json")
        vals: List[float] = []
        for r in clean_rows:
            s = str(r.get(col, "")).strip()
            if not s:
                continue
            try:
                v = float(s)
                if math.isfinite(v):
                    vals.append(v)
            except ValueError:
                pass
        require(len(vals) == int(rep["n_valid"]), f"Descriptive n_valid drift for {col}: {len(vals)} vs {rep['n_valid']}")
        require(int(denom_prov[col]["n_valid"]) == len(vals), f"Denominator provenance drift for {col}")
        require(int(ledger.get(f"desc::{col}::n_valid", -1)) == len(vals), f"Ledger n_valid drift for {col}")
        if vals:
            vals.sort()
            mu = statistics.mean(vals)
            med = _quantile_linear(vals, 0.5)
            iqr = _quantile_linear(vals, 0.75) - _quantile_linear(vals, 0.25)
            _close(mu, float(rep["mean"]), f"{col}.mean")
            _close(mu, float(ledger[f"desc::{col}::mean"]), f"ledger.{col}.mean")
            _close(med, float(rep["median"]), f"{col}.median")
            _close(med, float(ledger[f"desc::{col}::median"]), f"ledger.{col}.median")
            _close(iqr, float(rep["iqr"]), f"{col}.iqr")
            _close(vals[0], float(rep["min"]), f"{col}.min")
            _close(vals[-1], float(rep["max"]), f"{col}.max")
            if len(vals) >= 2 and rep.get("sd") is not None:
                sd_v = statistics.stdev(vals)
                _close(sd_v, float(rep["sd"]), f"{col}.sd")
                _close(sd_v, float(ledger[f"desc::{col}::sd"]), f"ledger.{col}.sd")
        recomputed_cols += 1

    # Recompute group means independently & check ledger parity
    recomputed_groups = 0
    for gc in stats_doc.get("group_comparisons") or []:
        gcol, vcol = gc["group_col"], gc["value_col"]
        by_g: Dict[str, List[float]] = {}
        for r in clean_rows:
            gv = str(r.get(gcol, "")).strip()
            sv = str(r.get(vcol, "")).strip()
            if gv and sv:
                try:
                    fv = float(sv)
                    if math.isfinite(fv):
                        by_g.setdefault(gv, []).append(fv)
                except ValueError:
                    pass
        for gname, gstats in (gc.get("group_summaries") or {}).items():
            pts = by_g.get(gname, [])
            require(len(pts) == int(gstats["n"]), f"Group n drift for {vcol} by {gcol}[{gname}]")
            if pts:
                _close(statistics.mean(pts), float(gstats["mean"]), f"{vcol}[{gname}].mean")
        lk = f"group::{gcol}::{vcol}"
        if gc.get("p_value") is not None:
            _close(float(gc["p_value"]), float(ledger[f"{lk}::p_value"]), f"ledger.{lk}.p_value")
        recomputed_groups += 1
    with (out_dir / "cleaned_data_audited.csv").open("r", encoding="utf-8", newline="") as fh:
        audited_by_idx = {int(r["_raw_row_idx"]): r for r in csv.DictReader(fh) if str(r.get("_raw_row_idx", "")).strip()}
    for model in stats_doc["regressions"]:
        _verify_model(model, audited_by_idx)
    checks["stdlib_arithmetic_recomputation"] = {"passed": True, "columns_verified": recomputed_cols, "group_comparisons_verified": recomputed_groups, "ols_verified": len(stats_doc["regressions"])}

    # 4. Zero-drift report backfill & exact formatted token verification
    report_md = out_dir / "analysis_report.md"
    require(report_md.is_file() and report_md.stat().st_size > 0, "Missing or empty analysis_report.md")
    md_txt = report_md.read_text(encoding="utf-8")
    require("{{M:" not in md_txt, "Unresolved {{M:...}} backfill placeholder remained in analysis_report.md")
    bf_trace = read_json(work_dir / "report" / "backfill_trace.json")
    all_report_txt = md_txt
    for ef_name in bf_trace.get("extra_files") or []:
        ef_p = out_dir / ef_name
        require(ef_p.is_file() and digest_file(ef_p) == digest_file(work_dir / "report" / ef_name), f"Extra report artifact {ef_name} diverged.")
        ef_txt = ef_p.read_text(encoding="utf-8")
        require("{{M:" not in ef_txt, f"Unresolved placeholder in {ef_name}")
        all_report_txt += "\n" + ef_txt
    for tok_key, rendered_str in (bf_trace.get("rendered_tokens") or {}).items():
        require(tok_key in ledger, f"Backfilled token {tok_key!r} missing from metrics_ledger.json")
        lv = ledger[tok_key]
        expected_str = format_significant(lv, 4) if isinstance(lv, float) else ("N/A" if lv is None else str(lv))
        require(str(rendered_str) == expected_str, f"Backfill format drift on {tok_key}: rendered={rendered_str!r} vs ledger={expected_str!r}")
        require(expected_str in all_report_txt, f"Backfilled value {expected_str!r} for {tok_key!r} missing from report")
    checks["report_backfill_zero_drift"] = {"passed": True, "tokens_verified": len(bf_trace.get("rendered_tokens") or {})}

    # 5. Same-source figure existence, work-vs-out parity & point-by-point data.json verification
    fig_man = read_json(out_dir / "figure_manifest.json")
    for fig in fig_man.get("figures") or []:
        for key in ("svg_path", "png_path", "data_path"):
            rel = fig.get(key)
            if rel:
                fp = (out_dir / rel).resolve()
                wp = (work_dir / "visualize" / rel).resolve()
                require(fp.is_relative_to(out_dir.resolve()) and fp.is_file() and fp.stat().st_size > 0, f"Missing/empty figure artifact {rel}")
                require(wp.is_file() and digest_file(fp) == digest_file(wp), f"Published figure artifact {rel} diverged from visualize stage.")
        n_plot = int(fig.get("n_plotted", 0))
        require(n_plot <= clean_n, f"Figure {fig.get('id')} n_plotted exceeds cleaned rows.")
        if fig.get("data_path"):
            fdat = read_json(out_dir / fig["data_path"])
            pts = fdat.get("points") or []
            require(int(fdat.get("n_plotted", -1)) == n_plot and len(pts) == n_plot, f"Figure {fig.get('id')} data.json point count mismatch.")
            if fdat.get("group_col") and fdat.get("value_col"):
                gcol, vcol = fdat["group_col"], fdat["value_col"]
                for pt in pts:
                    ar = audited_by_idx.get(int(pt["raw_row_idx"]))
                    require(ar is not None and str(ar.get(gcol, "")).strip() == str(pt["group"]), f"Figure {fig.get('id')} group row mismatch at {pt.get('raw_row_idx')}")
                    _close(float(ar[vcol]), float(pt["value"]), f"fig.{fig.get('id')}.row{pt['raw_row_idx']}")
            elif fdat.get("x_col") and fdat.get("y_col"):
                xc, yc = fdat["x_col"], fdat["y_col"]
                for pt in pts:
                    ar = audited_by_idx.get(int(pt["raw_row_idx"]))
                    require(ar is not None, f"Figure {fig.get('id')} missing row {pt.get('raw_row_idx')}")
                    if fdat.get("group_col"):
                        require(ar[fdat["group_col"]].strip() == pt["group"], "Scatter grouping drift")
                    _close(float(ar[xc]), float(pt["x"]), f"fig.{fig.get('id')}.x.row{pt['raw_row_idx']}")
                    _close(float(ar[yc]), float(pt["y"]), f"fig.{fig.get('id')}.y.row{pt['raw_row_idx']}")
            elif fdat.get("type") == "ols_diagnostic" and stats_doc.get("regressions"):
                fp_reg = stats_doc["regressions"][0]["fitted_preview"]
                require(len(pts) == len(fp_reg["y"]), f"OLS figure point count drift.")
                for i_pt, pt in enumerate(pts):
                    _close(float(fp_reg["y"][i_pt]), float(pt["y"]), f"ols_fig.y[{i_pt}]")
                    _close(float(fp_reg["yhat"][i_pt]), float(pt["yhat"]), f"ols_fig.yhat[{i_pt}]")
                    _close(float(fp_reg["resid"][i_pt]), float(pt["resid"]), f"ols_fig.resid[{i_pt}]")
                    _close(float(pt["y"]) - float(pt["yhat"]), float(pt["resid"]), f"ols_fig.y_minus_yhat[{i_pt}]")
    checks["figure_integrity"] = {"passed": True, "figures_verified": len(fig_man.get("figures") or {})}

    # 6. Contract result.json & published consistency verification
    res_path = out_dir / "result.json"
    require(res_path.is_file(), "Missing result.json in output directory.")
    res_obj = read_json(res_path)
    require(bool(res_obj.get("case_id")), "result.json missing case_id.")
    require(not _has_unresolved_m(res_obj), "Unresolved {{M:...}} template placeholder found in result.json.")

    # Verify all published artifact SHA-256 entries against disk in out_dir
    for art in res_obj.get("artifacts") or []:
        if isinstance(art, dict) and art.get("path") and art.get("sha256"):
            ap_disk = (out_dir / art["path"]).resolve()
            require(ap_disk.is_relative_to(out_dir.resolve()) and ap_disk.is_file(), f"Artifact listed in result.json missing on disk: {art['path']}")
            require(digest_file(ap_disk) == art["sha256"], f"Artifact SHA-256 mismatch on disk for {art['path']}")

    # A custom binding may project a different contract shape.
    if "primary_result" in res_obj and not (out_dir / "code" / "binding.json").is_file():
        first_reg = next(iter(stats_doc["regressions"]), None)
        expected_primary = {
            "primary_group_comparison": next(iter(stats_doc["group_comparisons"]), None),
            "primary_ols": {k: v for k, v in first_reg.items() if k != "fitted_preview"} if first_reg else None,
            "top_correlations": stats_doc["correlations"][:5],
        }
        require(res_obj["primary_result"] == expected_primary, "primary_result diverged from stats_results.json")

    # Verify machine-computed statistics & sensitivity parity against stats_results.json
    if isinstance(res_obj.get("statistics"), dict):
        if "within_groups" in res_obj["statistics"]:
            require(res_obj["statistics"]["within_groups"] == stats_doc["within_groups"], "Adjustment results diverged")
        if "descriptives" in res_obj["statistics"]:
            require(res_obj["statistics"]["descriptives"] == stats_doc["descriptives"], "result.json statistics.descriptives diverged from stats_results.json")
        if "group_comparisons" in res_obj["statistics"]:
            require(res_obj["statistics"]["group_comparisons"] == stats_doc["group_comparisons"], "result.json statistics.group_comparisons diverged from stats_results.json")
        if "correlations" in res_obj["statistics"]:
            require(res_obj["statistics"]["correlations"] == stats_doc["correlations"], "result.json statistics.correlations diverged from stats_results.json")
        if "regressions" in res_obj["statistics"]:
            exp_regs = [{k: v for k, v in r.items() if k != "fitted_preview"} for r in (stats_doc.get("regressions") or [])]
            require(res_obj["statistics"]["regressions"] == exp_regs, "result.json statistics.regressions diverged from stats_results.json")
    if "sensitivity" in res_obj:
        require(res_obj["sensitivity"] == stats_doc.get("sensitivity"), "result.json sensitivity diverged from stats_results.json")

    answers = res_obj.get("answers")
    if isinstance(answers, dict) and isinstance(answers.get("ols_regression"), dict):
        for target, claims in answers["ols_regression"].items():
            if isinstance(claims, dict) and claims.get("sensitivity_refit") is True:
                require(any(r["target"] == target and r.get("high_influence_refit") for r in stats_doc["regressions"]),
                        f"No fitted sensitivity refit for {target}")
    extra_snap = out_dir / "code" / "extra_fields.json"
    ef_obj: Dict[str, Any] = read_json(extra_snap) if extra_snap.is_file() else {}
    protected_override_errs: List[str] = []
    for ek, ev in ef_obj.items():
        if ek in PROTECTED_COMPUTED_KEYS:
            if ek in res_obj and res_obj[ek] != ev:
                protected_override_errs.append(f"Protected machine-computed field {ek!r} cannot be overridden via extra_fields.")
            continue
        if ek in res_obj:
            require(res_obj[ek] == ev, f"result.json field {ek!r} diverged from code/extra_fields.json")
    if not allow_pending_delivery:
        require(not protected_override_errs, f"Rejected protected field overrides: {protected_override_errs}")

    default_sum = state.get("default_summary")
    if "answers" not in ef_obj and isinstance(res_obj.get("answers"), dict):
        if "row_retention" in res_obj["answers"]:
            expected_ret = f"{clean_n}/{raw_n} ({clean_audit['retention_pct']}%)"
            require(res_obj["answers"]["row_retention"] == expected_ret, "result.json answers.row_retention diverged")
        if "primary_finding" in res_obj["answers"]:
            if default_sum:
                require(res_obj["answers"]["primary_finding"] == default_sum, "result.json answers.primary_finding diverged from pipeline summary")
            else:
                require(str(res_obj["answers"]["primary_finding"]).startswith(f"Analyzed {clean_n}/{raw_n} rows "), "result.json answers.primary_finding diverged from pipeline summary")
    if "summary" not in ef_obj and isinstance(res_obj.get("summary"), str):
        if default_sum:
            require(res_obj["summary"] == default_sum, "result.json summary diverged from pipeline summary")
        else:
            require(res_obj["summary"].startswith(f"Analyzed {clean_n}/{raw_n} rows "), "result.json summary diverged from pipeline summary")

    missing_exp: List[str] = []
    schema_errs: List[str] = []
    if case_path is not None and case_path.is_file():
        case_obj = read_json(case_path)
        if case_obj.get("case_id"):
            require(res_obj["case_id"] == case_obj["case_id"], "result.json case_id mismatch vs case.json")
        contract = case_obj.get("output_contract")
        if isinstance(contract, list):
            contract = {"required": [str(x) for x in contract]}
        if isinstance(contract, dict):
            schema_errs = validate_contract_schema(res_obj, contract)
            for ef in contract.get("expected_files") or []:
                rel = _norm_expected_rel(ef)
                fp = (out_dir / rel).resolve()
                if not (fp.is_relative_to(out_dir.resolve()) and fp.is_file() and fp.stat().st_size > 0):
                    missing_exp.append(rel)
            if not allow_pending_delivery:
                require(not schema_errs, f"result.json contract schema violations: {schema_errs}")
                require(not missing_exp, f"Missing expected deliverable files: {missing_exp}")
            else:
                hard = [e for e in schema_errs if not e.endswith(": missing required key")]
                require(not hard, f"result.json hard schema violations: {hard}")
    is_ready = (state.get("status") == "completed") and (not schema_errs) and (not missing_exp) and (not protected_override_errs)
    checks["contract_compliance"] = {
        "passed": True,
        "status": res_obj.get("status"),
        "delivery_ready": is_ready,
    }

    return {
        "passed": True,
        "checks_passed": len(checks),
        "checks_total": len(checks),
        "delivery_ready": is_ready,
        "checks": checks,
    }


def compare_replay_detailed(
    out_a: Path,
    out_b: Path,
    *,
    case_path: Optional[Path] = None,
) -> Tuple[bool, List[str], List[str]]:
    """Compare core deterministic outputs, generated extra_files, figures (*.data.json & *.svg), report.md, and canonical result.json."""
    core_files = [
        "ingest_catalog.json",
        "cleaned_data.csv",
        "cleaned_data_audited.csv",
        "exclusion_ledger.json",
        "denominator_provenance.json",
        "stats_results.json",
        "metrics_ledger.json",
        "analysis_report.md",
        "figure_manifest.json",
    ]
    if (out_a / "report.md").is_file() or (out_b / "report.md").is_file():
        core_files.append("report.md")
    # Include all engine-generated extra_files (both required and optional) recorded in state.json!
    for st_dir in (out_a, out_b):
        st_p = st_dir / "state.json"
        if st_p.is_file():
            try:
                for ef_rel in read_json(st_p).get("published_extra_files") or []:
                    if ef_rel not in core_files:
                        core_files.append(ef_rel)
            except Exception:
                pass
    if (out_a / "figure_manifest.json").is_file():
        try:
            fm = read_json(out_a / "figure_manifest.json")
            for fig in fm.get("figures") or []:
                for k in ("data_path", "svg_path"):
                    if fig.get(k) and fig[k] not in core_files:
                        core_files.append(fig[k])
        except Exception:
            pass

    mismatches: List[str] = []
    for rel in core_files:
        pa, pb = out_a / rel, out_b / rel
        if not pa.is_file() or not pb.is_file() or digest_file(pa) != digest_file(pb):
            mismatches.append(rel)

    # Compare result.json canonical business fields AND verify out_b artifact manifest hashes & zero {{M: placeholders!
    ra, rb = out_a / "result.json", out_b / "result.json"
    if not ra.is_file() or not rb.is_file():
        mismatches.append("result.json")
    else:
        try:
            obj_a, obj_b = read_json(ra), read_json(rb)
            if _canonical_result(obj_a) != _canonical_result(obj_b) or _has_unresolved_m(obj_b):
                mismatches.append("result.json")
            for art in obj_b.get("artifacts") or []:
                if isinstance(art, dict) and art.get("path") and art.get("sha256"):
                    ap_b = (out_b / art["path"]).resolve()
                    if not (ap_b.is_relative_to(out_b.resolve()) and ap_b.is_file() and digest_file(ap_b) == art["sha256"]):
                        if art["path"] not in mismatches:
                            mismatches.append(art["path"])
        except Exception:
            mismatches.append("result.json")

    # Verify all expected_files from case.json exist in original deliverable dir out_b (including reproduce_analysis.py!)
    unreplayed_custom: List[str] = []
    if case_path is not None and case_path.is_file():
        contract = read_json(case_path).get("output_contract")
        if isinstance(contract, dict):
            for ef in contract.get("expected_files") or []:
                rel = _norm_expected_rel(ef)
                if rel in core_files or rel == "result.json":
                    continue
                pa, pb = out_a / rel, out_b / rel
                if not pb.is_file() or pb.stat().st_size == 0:
                    mismatches.append(rel)
                elif rel == "reproduce_analysis.py":
                    continue
                elif pa.is_file():
                    if digest_file(pa) != digest_file(pb):
                        mismatches.append(rel)
                else:
                    unreplayed_custom.append(rel)

    return (len(mismatches) == 0), mismatches, unreplayed_custom


def compare_replay(out_a: Path, out_b: Path, *, case_path: Optional[Path] = None) -> Tuple[bool, List[str]]:
    """Backward-compatible 2-tuple wrapper returning (exact_match, mismatch_files)."""
    ok, diffs, _ = compare_replay_detailed(out_a, out_b, case_path=case_path)
    return ok, diffs


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Independent pure-stdlib verifier for scientific-multistep-analysis.")
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--inputs", type=Path, default=None)
    ap.add_argument("--case", type=Path, default=None)
    ap.add_argument("--other-out", type=Path, default=None, help="Compare core deterministic outputs and result.json against primary output dir.")
    args = ap.parse_args(argv)

    try:
        res = verify_run(args.work, args.out, input_dir=args.inputs, case_path=args.case, allow_pending_delivery=(args.other_out is not None))
        if args.other_out is not None:
            ok_rep, diffs, unrep = compare_replay_detailed(args.out, args.other_out, case_path=args.case)
            # Also validate original deliverable dir result.json contract and reject protected extra_fields overrides strictly!
            orig_errs: List[str] = []
            if args.case is not None and args.case.is_file() and (args.other_out / "result.json").is_file():
                orig_errs.extend(validate_contract_schema(read_json(args.other_out / "result.json"), read_json(args.case).get("output_contract")))
            ef_orig = args.other_out / "code" / "extra_fields.json"
            if ef_orig.is_file() and (args.other_out / "result.json").is_file():
                ef_data = read_json(ef_orig)
                orig_res = read_json(args.other_out / "result.json")
                for pk in PROTECTED_COMPUTED_KEYS:
                    if pk in ef_data and pk in orig_res and ef_data[pk] != orig_res[pk]:
                        orig_errs.append(f"Protected machine-computed field {pk!r} override in extra_fields.json")
            if orig_errs:
                ok_rep = False
                res["original_contract_errors"] = orig_errs
            res["replay_exact_match"] = ok_rep and (len(unrep) == 0)
            res["mismatches"] = len(diffs)
            res["mismatch_files"] = diffs
            res["unreplayed_custom_files"] = unrep
            if not ok_rep:
                res["passed"] = False
                res["delivery_ready"] = False
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 1
            orig_status = read_json(args.other_out / "result.json").get("status") if (args.other_out / "result.json").is_file() else None
            res["delivery_ready"] = (len(unrep) == 0) and (orig_status == "completed")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"passed": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
