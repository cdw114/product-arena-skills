"""Unit tests for dual-track statistics, Holm/BH-FDR, U=0, empty-IQR, HC3 OLS, and row-level direction-flip sensitivity."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from io_contract import format_significant
from run_analysis import run_pipeline


class TestStatsAndSensitivity(unittest.TestCase):
    def test_nonzero_rounding_guard(self) -> None:
        self.assertNotEqual(format_significant(1.2e-9, 4), "0.0000")
        self.assertEqual(format_significant(0.0, 4), "0")

    def test_u0_empty_iqr_singleton_exclusion_and_const_ols_drop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            in_d = Path(td) / "in"
            in_d.mkdir()
            (in_d / "stats.csv").write_text(
                "sample_id,group,x,const_col,y\n"
                "1,A,1,7,2.1\n2,A,2,7,4.0\n3,A,3,7,6.2\n4,A,4,7,8.1\n"
                "5,B,10,7,20.1\n6,B,11,7,22.0\n7,B,12,7,24.2\n8,B,13,7,26.1\n"
                "9,Singleton,5,7,10.0\n",
                encoding="utf-8",
            )
            (in_d / "case.json").write_text('{"case_id": "stats_edge_test"}', encoding="utf-8")
            res = run_pipeline(in_d, Path(td) / "w", Path(td) / "o", case_path=in_d / "case.json")
            self.assertTrue(res["passed"])
            sta = json.loads((Path(td) / "o" / "stats_results.json").read_text(encoding="utf-8"))
            gc = next(g for g in sta["group_comparisons"] if g["value_col"] == "y")
            self.assertIn("Singleton", gc["excluded_singleton_groups"])
            self.assertEqual(gc["groups"], ["A", "B"])
            if sta["backend"] == "scipy":
                self.assertTrue(abs(gc["effect_size"]) >= 0.99)
                reg = sta["regressions"][0]
                self.assertIn("const_col", reg["dropped_constant_features"])
                self.assertGreater(reg["r2"], 0.99)
            else:
                self.assertEqual(res["status"], "partial")
                self.assertEqual(gc["primary_test"], "descriptive_only_no_scipy")
            gc_const = next(g for g in sta["group_comparisons"] if g["value_col"] == "const_col")
            self.assertEqual(gc_const["primary_test"], "constant_no_variance")
            self.assertIsNone(gc_const["p_value"])

    def test_multi_outlier_single_row_driver_and_invalid_ols(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            in_d = Path(td) / "in"
            in_d.mkdir()
            rows = ["arm,reading"] + [f"A,{10 + i * 0.05:.2f}" for i in range(10)] + [f"B,{8 + i * 0.05:.2f}" for i in range(10)] + ["B,500", "B,17"]
            (in_d / "obs.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
            (in_d / "case.json").write_text('{"case_id": "multi_out_test"}', encoding="utf-8")
            patch = Path(td) / "p.json"
            patch.write_text(json.dumps({"analysis": {"regressions": [{"target": "absent_target", "features": ["reading"]}]}}), encoding="utf-8")
            res = run_pipeline(in_d, Path(td) / "w", Path(td) / "o", case_path=in_d / "case.json", patch_path=patch)
            self.assertEqual(res["status"], "partial")
            sta = json.loads((Path(td) / "o" / "stats_results.json").read_text(encoding="utf-8"))
            self.assertEqual(sta["regressions"], [])
            self.assertTrue(any("absent_target" in e for e in sta["analysis_failures"]))
            s0 = sta["sensitivity"][0]
            self.assertEqual(s0["flagged_outlier_raw_rows"], [21, 22])
            self.assertEqual(s0["driving_outlier_raw_rows"], [21])

            # Group key aliases (group/value), explicit correlations preservation, and partial confounding guard
            in2 = Path(td) / "in2"
            in2.mkdir()
            (in2 / "c.csv").write_text(
                "arm,site,outcome,x\nA,X,1.1,1\nA,X,1.2,2\nA,X,1.7,3\nB,Y,2.1,4\nB,Y,2.3,5\nB,Y,2.6,6\n,Y,25.0,7\n,Y,31.0,8\n",
                encoding="utf-8",
            )
            (in2 / "case.json").write_text('{"case_id": "alias_conf_test"}', encoding="utf-8")
            r_conf = run_pipeline(in2, Path(td) / "wc", Path(td) / "oc", case_path=in2 / "case.json")
            sta_c = json.loads((Path(td) / "oc" / "stats_results.json").read_text(encoding="utf-8"))
            self.assertTrue(any(g["group_col"] == "site" and g["n_total"] == 8 for g in sta_c["group_comparisons"]))
            p_alias = Path(td) / "pa.json"
            p_alias.write_text(json.dumps({"analysis": {"group_comparisons": [{"group": "site", "value": "outcome"}], "correlations": [["outcome", "x"]]}}), encoding="utf-8")
            r_al = run_pipeline(in2, Path(td) / "wa", Path(td) / "oa", case_path=in2 / "case.json", patch_path=p_alias)
            sta_a = json.loads((Path(td) / "oa" / "stats_results.json").read_text(encoding="utf-8"))
            self.assertEqual([(g["group_col"], g["value_col"]) for g in sta_a["group_comparisons"]], [("site", "outcome")])
            self.assertTrue(any({c["x"], c["y"]} == {"outcome", "x"} for c in sta_a["correlations"]))

            # High-influence refit must stay on exact primary complete-case cohort (not re-admitting dropped-constant NaNs)
            if sta["backend"] == "scipy":
                in3 = Path(td) / "in3"
                in3.mkdir()
                t_ref = "exposure,flat,outcome\n" + "".join(f"{x + 0.2},5,{y}\n" for x, y in enumerate([1.1, 2.4, 2.6, 4.2, 4.8, 6.1, 7.3, 8.2, 8.8, 99.9], 1)) + "11.2,,400\n12.2,,600\n"
                (in3 / "r.csv").write_text(t_ref, encoding="utf-8")
                (in3 / "case.json").write_text('{"case_id": "refit_cohort_test"}', encoding="utf-8")
                p_ref = Path(td) / "pr.json"
                p_ref.write_text(json.dumps({"analysis": {"regressions": [{"target": "outcome", "features": ["exposure", "flat"]}]}}), encoding="utf-8")
                run_pipeline(in3, Path(td) / "wr", Path(td) / "or", case_path=in3 / "case.json", patch_path=p_ref)
                sta_r = json.loads((Path(td) / "or" / "stats_results.json").read_text(encoding="utf-8"))
                self.assertEqual(sta_r["regressions"][0]["high_influence_refit"]["n"], 9)

                # Multiple-testing correction across all 15 screened correlation pairs BEFORE top-12 truncation
                import itertools
                import numpy as np
                in4 = Path(td) / "in4"
                in4.mkdir()
                names = list("abcdef")
                arr = np.random.default_rng(76).normal(size=(30, 6))
                lines4 = [",".join(names)] + [",".join(f"{v:.17g}" for v in row) for row in arr]
                (in4 / "corr.csv").write_text("\n".join(lines4) + "\n", encoding="utf-8")
                (in4 / "case.json").write_text('{"case_id": "corr_holm_15_test"}', encoding="utf-8")
                run_pipeline(in4, Path(td) / "w4a", Path(td) / "o4a", case_path=in4 / "case.json")
                p4 = Path(td) / "p4.json"
                p4.write_text(json.dumps({"analysis": {"correlations": [list(pr) for pr in itertools.combinations(names, 2)]}}), encoding="utf-8")
                run_pipeline(in4, Path(td) / "w4e", Path(td) / "o4e", case_path=in4 / "case.json", patch_path=p4)
                ca = json.loads((Path(td) / "o4a" / "stats_results.json").read_text(encoding="utf-8"))["correlations"]
                ce = json.loads((Path(td) / "o4e" / "stats_results.json").read_text(encoding="utf-8"))["correlations"]
                best_a = min(ca, key=lambda z: z["spearman_p"])
                best_e = next(z for z in ce if {z["x"], z["y"]} == {best_a["x"], best_a["y"]})
                self.assertAlmostEqual(best_a["spearman_p_holm"], best_e["spearman_p_holm"], places=12)
                self.assertAlmostEqual(best_a["spearman_p_fdr"], best_e["spearman_p_fdr"], places=12)
                self.assertGreater(best_a["spearman_p_holm"], 0.05)

    def test_direction_flip_and_lod_sensitivity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            in_d = Path(td) / "in"
            in_d.mkdir()
            lines = ["sample_id,arm,outcome"]
            for i in range(1, 9):
                lines.append(f"{i},A,{10.0 + i*0.05:.2f}")
            for i in range(9, 16):
                lines.append(f"{i},B,{8.0 + (i-8)*0.05:.2f}")
            lines.append("16,B,500.0")  # flips mean(B) > mean(A)!
            lines.append("17,A,<0.05")
            (in_d / "flip.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
            (in_d / "case.json").write_text('{"case_id": "flip_test"}', encoding="utf-8")
            res = run_pipeline(in_d, Path(td) / "w", Path(td) / "o", case_path=in_d / "case.json")
            self.assertTrue(res["passed"])
            sta = json.loads((Path(td) / "o" / "stats_results.json").read_text(encoding="utf-8"))
            s0 = sta["sensitivity"][0]
            self.assertTrue(s0["direction_flipped_without_outliers"])
            self.assertIn(16, s0["driving_outlier_raw_rows"])
            self.assertEqual(s0["lod_half_sensitivity_count"], 1)

    def test_empty_group_comparisons_target_exclusion_and_overall_sensitivity_means(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            # 1. Explicit group_comparisons=[] disables auto group tests; integer regression target excluded from auto-grouping
            in1 = t / "in1"
            in1.mkdir()
            (in1 / "bench.csv").write_text(
                "specimen_id,dose,readout\n"
                "S01,1,4\nS02,2,7\nS03,3,6\nS04,4,5\nS05,5,4\nS06,6,5\nS07,7,7\nS08,8,6\nS09,9,6\nS10,105,25\n",
                encoding="utf-8",
            )
            (in1 / "case.json").write_text('{"case_id": "empty_gc_test"}', encoding="utf-8")
            p1 = t / "p1.json"
            p1.write_text(json.dumps({
                "analysis": {
                    "group_comparisons": [],
                    "regressions": [{"target": "readout", "features": ["dose"]}],
                }
            }), encoding="utf-8")
            r1 = run_pipeline(in1, t / "w1", t / "o1", case_path=in1 / "case.json", patch_path=p1)
            self.assertTrue(r1["passed"])
            st1 = json.loads((t / "o1" / "stats_results.json").read_text(encoding="utf-8"))
            self.assertEqual(st1["group_comparisons"], [])
            self.assertNotIn("readout", st1["grouping_columns"])

            # 2. Exact full-row duplicate_excess_rows and overall_n/overall_mean in dedup & <LOD/2 sensitivity
            in2 = t / "in2"
            in2.mkdir()
            (in2 / "sens.csv").write_text(
                "species,petal_width\n"
                "a,1.0\na,1.0\na,2.0\na,<0.25\nb,3.0\nb,4.0\nb,5.0\n",
                encoding="utf-8",
            )
            (in2 / "case.json").write_text('{"case_id": "sens_overall_test"}', encoding="utf-8")
            r2 = run_pipeline(in2, t / "w2", t / "o2", case_path=in2 / "case.json")
            self.assertTrue(r2["passed"])
            cln2 = json.loads((t / "o2" / "cleaning_audit.json").read_text(encoding="utf-8"))
            st2 = json.loads((t / "o2" / "stats_results.json").read_text(encoding="utf-8"))
            self.assertEqual(cln2["duplicate_excess_rows"], 1)
            self.assertEqual(st2["descriptives"]["petal_width"]["n_valid"], 6)
            self.assertAlmostEqual(st2["descriptives"]["petal_width"]["mean"], 16.0 / 6.0, places=12)
            s2 = st2["sensitivity"][0]
            self.assertEqual(s2["dedup_detail"]["overall_n"], 5)
            self.assertAlmostEqual(s2["dedup_detail"]["overall_mean"], 15.0 / 5.0, places=12)
            self.assertEqual(s2["lod_half_detail"]["overall_n"], 7)
            self.assertAlmostEqual(s2["lod_half_detail"]["overall_mean"], 16.125 / 7.0, places=12)


if __name__ == "__main__":
    unittest.main()
