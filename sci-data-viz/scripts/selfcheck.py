#!/usr/bin/env python3
"""Comprehensive executable self-check suite for sci-data-viz v2.1.0.

Runs cleanly in BOTH full scientific environments (numpy/scipy/matplotlib/Pillow)
AND pure Python stdlib environments (`python -B -S scripts/selfcheck.py`).
Exits 0 iff all checks pass.
"""

from __future__ import annotations

import json
import math
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from build_result import build_result, validate_json_schema  # noqa: E402
from color_audit import audit_palette  # noqa: E402
from data_io import (  # noqa: E402
    apply_cleaning_rules,
    convert_unit_value,
    detect_encoding,
    dumps_strict_json,
    extract_unit_from_name,
    inspect_sqlite_schema,
    load_tabular,
    profile_table,
    reconcile_tabular_vs_sqlite,
)
from render_figure import HAS_MPL, render_from_spec  # noqa: E402
from run_viz_pipeline import run_pipeline  # noqa: E402
from stats_engine import compare_groups, correlation_and_ols  # noqa: E402
from verify_figure import verify_manifest  # noqa: E402


def _test_encodings_preamble_footer_censoring() -> None:
    with tempfile.TemporaryDirectory(prefix="sciviz_enc_") as td:
        root = Path(td)
        # 1. BOM-less UTF-16-LE
        u16_text = "run_id,group,value (mg/L)\nR1,A,10.5\nR2,B,12.5\n"
        p_u16 = root / "bomless_utf16le.csv"
        p_u16.write_bytes(u16_text.encode("utf-16-le"))
        assert detect_encoding(p_u16) == "utf-16-le", f"Expected utf-16-le, got {detect_encoding(p_u16)}"
        loaded_u16 = load_tabular(p_u16)
        assert loaded_u16["n_rows"] == 2 and loaded_u16["rows"][0]["value (mg/L)"] == "10.5"

        # 2. GB18030 with preamble, footer, sentinel -999, left-censored <0.05, integer batch code
        gb_lines = [
            "# 反应器监测导出表",
            "# 说明行2",
            "sample_id,采样日期,催化剂批号,CO₂通量 (mmol·m⁻²·h⁻¹)",
            "S1,2026-03-01,101,12.5",
            "S2,2026-03-02,101,-999",
            "S3,2026-03-03,101,<0.05",
            "S4,2026-03-20,102,15.5",
            "备注：中间停机无采样。",
        ]
        p_gb = root / "gb18030_cjk.csv"
        p_gb.write_bytes(("\n".join(gb_lines) + "\n").encode("gb18030"))
        assert detect_encoding(p_gb) == "gb18030"
        loaded_gb = load_tabular(p_gb)
        assert loaded_gb["n_rows"] == 4, f"Expected 4 rows after preamble/footer strip, got {loaded_gb['n_rows']}"
        assert len(loaded_gb["stripped_preamble_lines"]) == 2
        assert len(loaded_gb["stripped_footer_lines"]) == 1

        prof = profile_table(loaded_gb["columns"], loaded_gb["rows"])
        assert "sample_id" in prof["id_columns"]
        assert "催化剂批号" in prof["categorical_columns"]
        flux_col = "CO₂通量 (mmol·m⁻²·h⁻¹)"
        flux_meta = next(c for c in prof["columns"] if c["name"] == flux_col)
        assert flux_meta["n_censored"] == 1, f"Expected 1 censored entry, got {flux_meta}"
        cleaned = apply_cleaning_rules(
            loaded_gb["columns"],
            loaded_gb["rows"],
            {"replace_sentinels_with_null": {flux_col: [-999]}},
        )
        # Valid numeric values must be ONLY 12.5 and 15.5 (<0.05 is NEVER imputed to 0!)
        c_prof = profile_table(cleaned["columns"], cleaned["rows"])
        c_meta = next(c for c in c_prof["columns"] if c["name"] == flux_col)
        assert c_meta["n_numeric_valid"] == 2
        assert abs(c_meta["mean"] - 14.0) < 1e-6


def _test_unit_conversion_and_headers() -> None:
    base, unit = extract_unit_from_name("Cement (component 1)(kg in a m^3 mixture)")
    assert base == "Cement" and unit == "kg/m³", f"Got ({base!r}, {unit!r})"
    base2, unit2 = extract_unit_from_name("Concrete compressive strength(MPa, megapascals)")
    assert base2 == "Concrete compressive strength" and unit2 == "MPa", f"Got ({base2!r}, {unit2!r})"

    v1, e1 = convert_unit_value("2300", "µg/L", "mg/L")
    assert e1 is None and v1 is not None and abs(v1 - 2.3) < 1e-12
    v2, e2 = convert_unit_value("1", "MPa", "kPa")
    assert e2 is None and v2 is not None and abs(v2 - 1000.0) < 1e-12
    v3, e3 = convert_unit_value("1000", "mPa", "Pa")
    assert e3 is None and v3 is not None and abs(v3 - 1.0) < 1e-12  # case-sensitive mPa != MPa!
    _, e4 = convert_unit_value("10", "mg/L", "MPa")
    assert e4 is not None  # incompatible dimension rejected


def _test_sqlite_broken_view_typeof_reconcile() -> None:
    with tempfile.TemporaryDirectory(prefix="sciviz_sql_") as td:
        root = Path(td)
        db_p = root / "mirror.sqlite"
        conn = sqlite3.connect(str(db_p))
        conn.execute("CREATE TABLE t_obs (id TEXT, val REAL)")
        conn.executemany("INSERT INTO t_obs VALUES (?, ?)", [("R1", 10.0), ("R2", "bad_txt"), ("R3", 99.0)])
        conn.execute("CREATE TABLE _gone (x INT)")
        conn.execute("CREATE VIEW v_broken AS SELECT * FROM _gone")
        conn.execute("DROP TABLE _gone")
        conn.commit()
        conn.close()

        schema = inspect_sqlite_schema(db_p)
        assert len(schema["broken_views"]) == 1 and schema["broken_views"][0]["name"] == "v_broken"
        t_info = schema["tables"][0]
        assert len(t_info["typeof_anomalies"]) == 1 and t_info["typeof_anomalies"][0]["text_count"] == 1

        prim_rows = [{"id": "R1", "val": "10.0"}, {"id": "R2", "val": "20.0"}, {"id": "R3", "val": "30.0"}]
        rec = reconcile_tabular_vs_sqlite(["id", "val"], prim_rows, db_p, "t_obs")
        assert rec["equal"] is False
        assert rec["differing_row_indices_1based"] == [2, 3]

        # Read-only guard must refuse DROP/DELETE
        refused = False
        try:
            load_tabular(db_p, fmt="sqlite", sql="DROP TABLE t_obs")
        except ValueError:
            refused = True
        assert refused, "Read-only SQLite guard failed to block DROP TABLE"


def _test_strict_nested_schema_and_nan_guard() -> None:
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["case_id", "status", "nested", "items_list"],
        "properties": {
            "case_id": {"type": "string"},
            "status": {"type": "string", "enum": ["ok", "partial"]},
            "nested": {
                "type": "object",
                "additionalProperties": False,
                "required": ["n_valid"],
                "properties": {"n_valid": {"type": "integer"}},
            },
            "items_list": {"type": "array", "minItems": 1, "items": {"type": "string"}},
        },
    }
    bad = {"case_id": "c1", "status": "ok", "nested": {"n_valid": 5, "extra": 1}, "items_list": []}
    errs = validate_json_schema(bad, schema)
    assert any("additionalProperties" in e for e in errs)
    assert any("minItems" in e for e in errs)

    good = {"case_id": "c1", "status": "ok", "nested": {"n_valid": 5}, "items_list": ["qc.md"]}
    assert validate_json_schema(good, schema) == []

    # Strict JSON forbids NaN/Infinity
    s = dumps_strict_json({"a": float("nan"), "b": float("inf"), "c": 1.25})
    assert "NaN" not in s and "Infinity" not in s
    parsed = json.loads(s)
    assert parsed["a"] is None and parsed["b"] is None and parsed["c"] == 1.25


def _test_log10_x_ols_and_effect_size() -> None:
    xs = [1.0, 3.0, 10.0, 30.0, 100.0, 300.0]
    ys = [10.0 + 15.0 * math.log10(x) for x in xs]
    res = correlation_and_ols(xs, ys)
    assert "log10_x_ols" in res
    assert abs(res["log10_x_ols"]["r_squared"] - 1.0) < 1e-6
    assert abs(res["log10_x_ols"]["slope"] - 15.0) < 1e-6

    gc = compare_groups({"A": [1.0, 1.2, 1.1, 1.3, 1.2], "B": [5.0, 5.2, 5.1, 4.9, 5.3]})
    assert gc["omnibus"].get("effect_size") is not None


def _test_cvd_audit_and_end_to_end_pipeline() -> None:
    # Red-green without redundant markers must fail CVD audit
    rg = audit_palette(["#FF0000", "#00AA00"])
    assert rg["status"] == "fail"
    # Okabe-Ito with redundant markers must pass
    oi = audit_palette(["#0072B2", "#D55E00", "#009E73"], markers=["o", "s", "^"], linestyles=["-", "--", ":"])
    assert oi["status"] in ("pass", "warn")

    with tempfile.TemporaryDirectory(prefix="sciviz_e2e_") as td:
        root = Path(td)
        in_dir = root / "input"
        out_dir = root / "output"
        work_dir = root / "work"
        in_dir.mkdir()

        # Synthetic small-n mixed-unit + high-missing dataset with strict nested schema + extra deliverable
        csv_lines = [
            "specimen_id,group,conc,conc_unit,sparse_col",
            "S1,Ctrl,2.0,mg/L,0.1",
            "S2,Ctrl,2200,µg/L,",
            "S3,Ctrl,2.4,mg/L,",
            "S4,Treat,4000,ug/L,0.2",
            "S5,Treat,4.2,mg/L,",
            "S6,Treat,28.0,mg/L,",
        ]
        (in_dir / "demo.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
        (in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "selfcheck_case",
                    "output_contract": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["case_id", "status", "figure_delivery", "custom_metric", "extra_deliverables"],
                        "properties": {
                            "case_id": {"type": "string"},
                            "status": {"type": "string", "enum": ["ok", "partial", "failed"]},
                            "figure_delivery": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["primary_svg"],
                                "properties": {"primary_svg": {"type": "string"}},
                            },
                            "custom_metric": {"type": "number"},
                            "extra_deliverables": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                        },
                        "expected_files": ["result.json", "brief.md", "reproduce_figure.py"],
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (in_dir / "task.md").write_text("Compare conc across group after unifying units to mg/L.\n", encoding="utf-8")

        # Pass 1: without extra_fields/extra_files -> delivery_ready must be False with clear unresolved_fields & pending_expected_files
        s1 = run_pipeline(in_dir, out_dir, work_dir)
        assert s1["delivery_ready"] is False
        assert "sparse_col" in s1["data_audit"]["high_missing_blocked"]
        assert any(u["path"] == "$.custom_metric" for u in s1["contract_gate"]["unresolved_fields"])
        assert "brief.md" in s1["contract_gate"]["pending_expected_files"]

        # Pass 2: supply exact custom_metric + extra_files -> delivery_ready must be True with 0 schema errors
        s2 = run_pipeline(
            in_dir,
            out_dir,
            work_dir,
            extra_fields={"custom_metric": 4.2},
            extra_files={"brief.md": "# Brief\nUnits unified to mg/L.\n"},
        )
        assert s2["delivery_ready"] is True, f"Expected delivery_ready=True, got {s2}"
        assert s2["status"] == "ok"
        assert (out_dir / "brief.md").exists()
        res_obj = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        assert set(res_obj.keys()) == {"case_id", "status", "figure_delivery", "custom_metric", "extra_deliverables"}

        # Path traversal guard test
        blocked = False
        try:
            run_pipeline(in_dir, out_dir, work_dir, extra_files={"../escape.txt": "bad"})
        except ValueError:
            blocked = True
        assert blocked, "Path traversal in extra_files was not blocked!"

        # Cross-directory isolated reproduce_figure.py --verify test (must NOT overwrite output)
        proc = subprocess.run(
            [sys.executable, "-B", str(out_dir / "reproduce_figure.py"), "--verify", "--input-dir", str(in_dir)],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, f"reproduce_figure --verify failed: {proc.stderr}\n{proc.stdout}"
        v_out = json.loads(proc.stdout)
        assert v_out["passed"] is True and v_out["mismatches"] == 0 and v_out["recomputed_in_tempdir"] is True

        # Negative control: corrupt manifest number -> verify_figure must hard-fail!
        man_p = out_dir / "fig1_main_manifest.json"
        man = json.loads(man_p.read_text(encoding="utf-8"))
        for p in man["panels"]:
            if p["chart_type"] == "group_comparison":
                first_g = next(iter(p["plotted_stats"]["descriptives"].keys()))
                p["plotted_stats"]["descriptives"][first_g]["mean"] = 99999.0
        bad_man_p = work_dir / "tampered_manifest.json"
        bad_man_p.write_text(dumps_strict_json(man), encoding="utf-8")
        vrep = verify_manifest(bad_man_p, work_dir=work_dir)
        assert vrep["summary"]["hard_failed"] >= 1, "Tampered manifest must trigger hard_failed >= 1"


def _test_welch_anova_and_simpson_paradox_guard() -> None:
    # 1. Exact Welch's one-way ANOVA when k=3 normal groups have sharply unequal variances
    # Group A: narrow SD ~ 0.8; Group B: medium SD ~ 6.0; Group C: wide SD ~ 35.0
    g_a = [10.0, 10.6, 9.5, 10.2, 9.8, 10.9, 9.7, 10.3, 10.1, 9.9, 10.4, 9.6]
    g_b = [14.0, 22.0, 17.5, 25.0, 19.0, 15.5, 21.0, 23.5, 18.0, 20.5, 16.5, 24.0]
    g_c = [20.0, 55.0, 38.0, 72.0, 45.0, 30.0, 62.0, 50.0, 35.0, 68.0, 42.0, 58.0]
    res = compare_groups({"A": g_a, "B": g_b, "C": g_c})
    assert res["assumptions"]["recommended_family"] == "parametric_welch", f"Expected parametric_welch, got {res['assumptions']}"
    omni = res["omnibus"]
    assert omni["primary_test"] == "welch_anova", f"Expected welch_anova, got {omni}"
    assert omni["df1"] == 2 and omni["df2"] is not None and omni["df2"] < 33.0
    assert omni["statistic"] is not None and omni["statistic"] > 20.0
    assert omni["p_value"] is not None and omni["p_value"] < 1e-4

    # 2. Classic Simpson's paradox in grouped scatter_regression (within-group positive, pooled negative)
    with tempfile.TemporaryDirectory(prefix="sciviz_simpson_") as td:
        root = Path(td)
        csv_p = root / "simpson.csv"
        lines = ["group,x_val (mM),y_val (%)"]
        # 3 groups: within each group y = offset + 1.5*(x - x0), but group offsets decrease steeply with x0
        for gname, x0, y0 in [("CatA", 1.0, 90.0), ("CatB", 5.0, 55.0), ("CatC", 9.0, 20.0)]:
            for dx, noise in [(-1.0, -0.2), (-0.5, 0.3), (0.0, -0.1), (0.5, 0.2), (1.0, -0.2)]:
                x_v = x0 + dx
                y_v = y0 + 2.0 * dx + noise
                lines.append(f"{gname},{x_v:.3f},{y_v:.3f}")
        csv_p.write_text("\n".join(lines) + "\n", encoding="utf-8")

        spec = {
            "figure_id": "fig_simpson",
            "title": "Stratified Regression Guard Test",
            "language": "en",
            "journal_preset": "nature_double",
            "data_source": {"path": str(csv_p), "format": "csv", "cleaning_rules": {}},
            "panels": [
                {
                    "panel_id": "A",
                    "chart_type": "scatter_regression",
                    "x": "x_val (mM)",
                    "y": "y_val (%)",
                    "hue": "group",
                }
            ],
        }
        out_dir = root / "out"
        work_dir = root / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        man = render_from_spec(spec, out_dir)
        pstats = man["panels"][0]["plotted_stats"]
        assert pstats["fit_mode"] == "by_group"
        assert pstats["simpson_paradox_detected"] is True
        assert pstats["simpson_paradox_type"] == "sign_reversal"
        assert pstats["pearson_r"] < -0.8 and pstats["mean_within_group_r"] > 0.9
        assert set(pstats["per_group_stats"].keys()) == {"CatA", "CatB", "CatC"}

        cap_txt = (out_dir / "fig_simpson_caption.md").read_text(encoding="utf-8")
        assert "Simpson" in cap_txt and "CatA" in cap_txt and "CatC" in cap_txt

        vrep = verify_manifest(out_dir / "fig_simpson_manifest.json", work_dir=work_dir)
        assert vrep["summary"]["hard_failed"] == 0, f"Expected 0 hard failures, got {vrep}"

        # Negative control: tamper one per-group OLS slope -> verify_manifest must hard-fail!
        man_bad = json.loads((out_dir / "fig_simpson_manifest.json").read_text(encoding="utf-8"))
        man_bad["panels"][0]["plotted_stats"]["per_group_stats"]["CatA"]["ols"]["slope"] = -99.0
        bad_p = work_dir / "tampered_simpson_manifest.json"
        bad_p.write_text(dumps_strict_json(man_bad), encoding="utf-8")
        vrep_bad = verify_manifest(bad_p, work_dir=work_dir)
        assert vrep_bad["summary"]["hard_failed"] >= 1, "Tampered per-group OLS slope must trigger hard_failed >= 1"


def main() -> None:
    tests: List[Tuple[str, Callable[[], None]]] = [
        ("encodings_preamble_footer_censoring", _test_encodings_preamble_footer_censoring),
        ("unit_conversion_and_headers", _test_unit_conversion_and_headers),
        ("sqlite_broken_view_typeof_reconcile", _test_sqlite_broken_view_typeof_reconcile),
        ("strict_nested_schema_and_nan_guard", _test_strict_nested_schema_and_nan_guard),
        ("log10_x_ols_and_effect_size", _test_log10_x_ols_and_effect_size),
        ("cvd_audit_and_end_to_end_pipeline", _test_cvd_audit_and_end_to_end_pipeline),
        ("welch_anova_and_simpson_paradox_guard", _test_welch_anova_and_simpson_paradox_guard),
    ]
    results = []
    failed = 0
    for name, fn in tests:
        try:
            fn()
            results.append({"test": name, "status": "pass"})
        except Exception as exc:
            failed += 1
            results.append({"test": name, "status": "fail", "error": f"{type(exc).__name__}: {exc}"})

    payload = {
        "backend": "matplotlib" if HAS_MPL else "stdlib_svg_fallback",
        "total": len(tests),
        "passed": len(tests) - failed,
        "failed": failed,
        "tests": results,
    }
    print(dumps_strict_json(payload))
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
