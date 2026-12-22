"""Unit tests for 10-class cleaning, Decimal affine-width units, ID exclusion, exclusion ledger, and PK conflicts."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from io_contract import classify_cell, convert_decimal
from run_analysis import run_pipeline


class TestCleanAndLineage(unittest.TestCase):
    def test_10_class_separation_and_zero_guard(self) -> None:
        self.assertEqual(classify_cell("0", sentinels=[-999])["status"], "true_zero")
        self.assertEqual(classify_cell("<0.05", sentinels=[-999])["status"], "below_lod")
        self.assertEqual(classify_cell("ND", sentinels=[-999])["status"], "not_detected")
        self.assertEqual(classify_cell("-999", sentinels=[-999])["status"], "sentinel_numeric")
        self.assertEqual(classify_cell("#DIV/0!", sentinels=[-999])["status"], "excel_error")
        self.assertEqual(classify_cell("NA", sentinels=[-999])["status"], "missing_explicit")

    def test_exact_decimal_and_affine_interval_width(self) -> None:
        c_lin = convert_decimal(Decimal("250"), "ug/L", "mg/L")
        self.assertTrue(c_lin["ok"] and c_lin["converted_str"] == "0.25" and c_lin["round_trip_ok"])
        c_pt = convert_decimal(Decimal("298.15"), "K", "degC", is_interval_width=False)
        self.assertEqual(c_pt["converted_str"], "25")
        c_w_k = convert_decimal(Decimal("2.0"), "K", "degC", is_interval_width=True)
        self.assertEqual(c_w_k["converted_str"], "2")
        c_w_f = convert_decimal(Decimal("9"), "degF", "degC", is_interval_width=True)
        self.assertEqual(c_w_f["converted_str"], "5")
        c_mpa = convert_decimal(Decimal("1"), "MPa", "mPa")
        self.assertEqual(c_mpa["converted_str"], "1000000000")

    def test_id_exclusion_ledger_denominators_and_pk_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            in_d = Path(td) / "in"
            in_d.mkdir()
            (in_d / "data.csv").write_text(
                "mix_id,arm,conc\n"
                "1,A,0\n2,A,10\n3,A,<0.05\n4,B,-999\n5,B,20\n5,B,20\n6,B,30\n6,B,99\n",
                encoding="utf-8",
            )
            (in_d / "case.json").write_text('{"case_id": "clean_lineage_test"}', encoding="utf-8")
            patch = Path(td) / "patch.json"
            patch.write_text(json.dumps({
                "clean": {
                    "sentinels": [-999],
                    "duplicate_policy": {"action": "collapse", "primary_key": ["mix_id"], "isolate_conflicts": True},
                }
            }), encoding="utf-8")
            res = run_pipeline(in_d, Path(td) / "w", Path(td) / "o", case_path=in_d / "case.json", patch_path=patch)
            self.assertTrue(res["passed"])
            # 8 raw -> 1 exact dup (mix_id=5) + 2 conflicting rows (mix_id=6) removed -> 5 cleaned
            self.assertEqual(res["cleaned_rows"], 5)
            sta = json.loads((Path(td) / "o" / "stats_results.json").read_text(encoding="utf-8"))
            self.assertNotIn("mix_id", sta["descriptives"])
            denom = json.loads((Path(td) / "o" / "denominator_provenance.json").read_text(encoding="utf-8"))
            self.assertEqual(denom["conc"]["n_valid"], 3)
            self.assertEqual(denom["conc"]["n_true_zero"], 1)
            self.assertEqual(denom["conc"]["n_censored"], 1)
            self.assertEqual(denom["conc"]["n_sentinel"], 1)
            excl = json.loads((Path(td) / "o" / "exclusion_ledger.json").read_text(encoding="utf-8"))
            self.assertEqual(excl["total_rows_removed"], 3)

    def test_dict_sentinels_censor_unit_conversion_ratio_precision_and_distinct_censors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            # 1. Column-level sentinel from field_dictionary.json
            in1 = t / "in1"
            in1.mkdir()
            (in1 / "obs.csv").write_text("arm,reading\nA,5\nA,6\nB,7\nB,-999\n", encoding="utf-8")
            (in1 / "case.json").write_text('{"case_id": "dict_sent"}', encoding="utf-8")
            (in1 / "field_dictionary.json").write_text(json.dumps({"fields": [{"name": "reading", "type": "float", "sentinels": [-999]}]}), encoding="utf-8")
            r1 = run_pipeline(in1, t / "w1", t / "o1", case_path=in1 / "case.json")
            self.assertTrue(r1["passed"])
            st1 = json.loads((t / "o1" / "stats_results.json").read_text(encoding="utf-8"))
            self.assertEqual(st1["descriptives"]["reading"]["n_valid"], 3)
            self.assertAlmostEqual(st1["descriptives"]["reading"]["mean"], 6.0, places=9)

            # 2. Censored bound converted to target unit (ug/L -> mg/L: <1000 -> bound=1.0)
            in2 = t / "in2"
            in2.mkdir()
            (in2 / "obs.csv").write_text("arm,reading\nA,5000\nA,6000\nB,7000\nB,8000\nB,<1000\n", encoding="utf-8")
            (in2 / "case.json").write_text('{"case_id": "censor_units"}', encoding="utf-8")
            p2 = t / "p2.json"
            p2.write_text(json.dumps({"clean": {"columns": {"reading": {"type": "number", "source_unit": "ug/L", "target_unit": "mg/L"}}}}), encoding="utf-8")
            r2 = run_pipeline(in2, t / "w2", t / "o2", case_path=in2 / "case.json", patch_path=p2)
            self.assertTrue(r2["passed"])
            cln2 = json.loads((t / "o2" / "cleaning_audit.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(cln2["censor_records"][0]["bound"], 1.0, places=9)
            self.assertEqual(cln2["censor_records"][0]["unit"], "mg/L")

            # 3. Derived ratio full precision passes 1e-9 verifier without drift
            in3 = t / "in3"
            in3.mkdir()
            (in3 / "obs.csv").write_text("arm,signal,weight\nA,1,3\nA,2,5\nA,3,7\nB,4,3\nB,5,6\nB,6,9\n", encoding="utf-8")
            (in3 / "case.json").write_text('{"case_id": "ratio_prec"}', encoding="utf-8")
            p3 = t / "p3.json"
            p3.write_text(json.dumps({"clean": {"derived_columns": [{"name": "quotient", "op": "ratio", "left": "signal", "right": "weight"}]}}), encoding="utf-8")
            r3 = run_pipeline(in3, t / "w3", t / "o3", case_path=in3 / "case.json", patch_path=p3)
            self.assertTrue(r3["passed"])

            # 4. Distinct censored/missing cells (<0.01, <0.2, NA) are NOT falsely collapsed as duplicates
            in4 = t / "in4"
            in4.mkdir()
            (in4 / "obs.csv").write_text("arm,reading\nA,<0.01\nA,<0.2\nA,NA\nA,1.4\nB,2.8\nB,3.3\n", encoding="utf-8")
            (in4 / "case.json").write_text('{"case_id": "distinct_blanks"}', encoding="utf-8")
            p4 = t / "p4.json"
            p4.write_text(json.dumps({"clean": {"duplicate_policy": {"action": "collapse"}, "columns": {"reading": {"type": "number"}}}}), encoding="utf-8")
            r4 = run_pipeline(in4, t / "w4", t / "o4", case_path=in4 / "case.json", patch_path=p4)
            self.assertTrue(r4["passed"])
            self.assertEqual(r4["cleaned_rows"], 6)


if __name__ == "__main__":
    unittest.main()
