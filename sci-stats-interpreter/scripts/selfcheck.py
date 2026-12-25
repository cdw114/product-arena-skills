#!/usr/bin/env python3
"""Self-contained smoke verification suite for sci-stats-interpreter."""
from __future__ import annotations
import json, math, os, shutil, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.contract_io import validate_json_schema, verify_output_bundle
from scripts.data_audit import clean_and_audit_dataset, load_tabular_source
from scripts.math_core import backend_info, hodges_lehmann_paired_ci, hodges_lehmann_two_sample_ci, newcombe_wilson_rd_ci, noncentral_t_ci_for_smd, studentized_range_sf
from scripts.stats_engine import compare_repeated_k, contingency_analysis, ols_regression, one_sample_test


def _ok(c: bool, m: str) -> None:
    if not c:
        raise AssertionError(m)


def check_core_and_stats() -> None:
    _ok(0 < studentized_range_sf(4.5, 3, 40) < 0.02 and 0 < studentized_range_sf(25.0, 4, 120) < 1e-12, "Q")
    rd, lo, hi = newcombe_wilson_rd_ci(14, 20, 20, 20)
    _ok(abs(rd + 0.3) < 1e-9 and -0.55 < lo < -0.45 and -0.10 < hi < -0.02, "NW")
    sc = math.sqrt(2.0 / 24.0)
    ld, hd, _ = noncentral_t_ci_for_smd(1.2 / sc, 46.0, sc)
    _ok(ld is not None and hd is not None and 0.5 < ld < 1.2 < hd < 2.0, "nct")
    x, y = [float(10 + i) for i in range(8)], [float(5 + i) for i in range(8)]
    h2, l2, u2, _ = hodges_lehmann_two_sample_ci(x, y)
    hp, lp, up, _ = hodges_lehmann_paired_ci([a - b for a, b in zip(x, y)])
    _ok(abs(h2 - 5) < 1e-9 and l2 < 5 < u2 and abs(hp - 5) < 1e-9 and lp is not None and up is not None, "HL")
    rows = [{"x": (i + 1) * 1e-9, "arm": "trt" if i >= 20 else "ctrl", "y": 2.0 + 3.0 * (i + 1) + (5.0 if i >= 20 else 0.0) + ((i % 5) - 2) * 0.1} for i in range(40)]
    r = ols_regression(rows, "y", ["x", "arm"])
    cm = {c["term"]: c["estimate_B"] for c in r["coefficients"]}
    _ok(r["status"] == "ok" and abs(cm["x"] - 3e9) / 3e9 < 0.02 and abs(cm["arm[T.trt]"] - 5) < 0.2, "OLS")
    _ok(ols_regression(rows + [{"x": 5e-9, "arm": "solo", "y": 100.0}], "y", ["x", "arm"])["status"] == "blocked_unit_leverage", "lev")
    _ok(one_sample_test([10.1, 10.3, 9.9, 10.2, 10.0, 10.4], mu0=8.0, n_boot=100)["status"] == "ok", "1samp")
    _ok(compare_repeated_k({f"S{i}": {"A": 1 + i * 0.1, "B": 4 + i * 0.1, "C": 8 + i * 0.1} for i in range(6)}, ["A", "B", "C"])["status"] == "ok", "friedman")
    cz = contingency_analysis([{"g": "A", "ok": "yes"}] * 14 + [{"g": "A", "ok": "no"}] * 6 + [{"g": "B", "ok": "yes"}] * 20 + [{"g": "C", "ok": "yes"}] * 16 + [{"g": "C", "ok": "no"}] * 4, "g", "ok")
    _ok(any(s.get("has_zero_cell") for s in (cz["effect_sizes"].get("pairwise_2x2_zero_cell_supplements") or [])), "0cell")


def check_io_and_e2e() -> None:
    with tempfile.TemporaryDirectory(prefix="sci_sc_") as td:
        tp = Path(td)
        (tp / "gb.csv").write_bytes("# 导出\nsample_id;conc;note\nP1;1.5 mg/L;ok\nP1;1.5 mg/L;ok\nP2;500 ug/L;ok\nP2;600 ug/L;c\nP3;<0.5 mg/L;lod\n".encode("gb18030"))
        c2, r2, m2 = load_tabular_source(tp / "gb.csv")
        cl = clean_and_audit_dataset(c2, r2, m2, id_column="sample_id")
        da = cl["duplicate_audit"]
        _ok(m2["encoding"] == "gb18030" and da["id_identical_duplicate_count"] == 1 and da["id_conflicting_duplicate_count"] == 1 and cl["censored_total"] == 1, "GB/PK")
        inp, out, wrk = tp / "in", tp / "out", tp / "wk"
        inp.mkdir()
        wrk.mkdir()
        lns = ["run_id\tarm\tbad_col\tgood_col"] + [f"R{i+1:02d}\t{'A' if i < 20 else 'B'}\t{('%.2f' % (10 + i * 0.1)) if i < 12 else ''}\t{(50 if i < 20 else 62) + (i % 5) * 0.6:.3f}" for i in range(40)]
        (inp / "data.tsv").write_bytes(("\n".join(lns) + "\n").encode("utf-16-le"))
        ts, tn, ti = {"type": "string"}, {"type": "number"}, {"type": "integer"}
        ob = lambda rq, pr: {"type": "object", "additionalProperties": False, "required": rq, "properties": pr}
        co = {"case_id": "sc_e2e", "output_contract": {**ob(["case_id", "status", "primary_metrics", "quality_gate", "brief_file", "artifacts"], {"case_id": ts, "status": {"type": "string", "enum": ["completed", "partial", "failed"]}, "primary_metrics": ob(["outcome", "n_valid", "p_value", "effect_size_g", "mean_diff"], {"outcome": ts, "n_valid": ti, "p_value": tn, "effect_size_g": tn, "mean_diff": tn}), "quality_gate": ob(["high_missing_blocked", "blocked_columns", "source_encoding"], {"high_missing_blocked": {"type": "boolean"}, "blocked_columns": {"type": "array", "items": ts, "minItems": 1}, "source_encoding": ts}), "brief_file": ts, "artifacts": {"type": "array", "items": ob(["path", "sha256"], {"path": ts, "sha256": ts})}}), "expected_files": ["result.json", "report.md", "brief.md", "reproduce_analysis.py"]}}
        (inp / "case.json").write_text(json.dumps(co), encoding="utf-8")
        pp = wrk / "p.json"
        pp.write_text(json.dumps({"extra_files": {"brief.md": "# Brief\n{{M:source_encoding}} {{M:blocked_high_missing_columns}} {{M:analysis::group_good_col_by_arm::p_value}}\n"}}), encoding="utf-8")
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "MPLCONFIGDIR": str(tp / "mpl")}
        p1 = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / "run_stat_audit.py"), "auto-suite", "--input-dir", str(inp), "--out", str(out), "--work", str(wrk), "--plan-patch", str(pp), "--no-plots"], capture_output=True, text=True, env=env)
        _ok(p1.returncode == 0, p1.stdout + p1.stderr)
        res = json.loads((out / "result.json").read_text(encoding="utf-8"))
        _ok(res["status"] == "completed" and not validate_json_schema(res, co["output_contract"]), "schema")
        p2 = subprocess.run([sys.executable, "-B", str(out / "reproduce_analysis.py"), "--execute"], cwd=str(tp), capture_output=True, text=True, env=env)
        _ok(p2.returncode == 0 and json.loads(p2.stdout.strip().splitlines()[-1])["mismatches"] == 0, "replay")
        rmd = out / "report.md"
        orig = rmd.read_text(encoding="utf-8")
        rmd.write_text("# Tampered\n", encoding="utf-8")
        _ok(not verify_output_bundle(out, case_json_path=inp / "case.json")["all_pass"], "drift")
        rmd.write_text(orig, encoding="utf-8")


def main() -> int:
    check_core_and_stats()
    check_io_and_e2e()
    print(json.dumps({"selfcheck_passed": True, "python": sys.version.split()[0], "backend": backend_info()["mode"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
