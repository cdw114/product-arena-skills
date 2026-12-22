"""Unit tests for 5-stage checkpoint cascade, flexible output_contract shapes, extra deliverables, and empty inputs."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from io_contract import write_json
from run_analysis import run_pipeline, sp_stats
from verify_replay import compare_replay


class TestCheckpointsAndContracts(unittest.TestCase):
    def test_5_stage_checkpoint_cascade(self) -> None:
        demo = ROOT / "examples" / "minimal_demo"
        case_p = demo / "sample_case.json"
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            r0 = run_pipeline(demo, tmp / "w0", tmp / "o0", case_path=case_p)
            self.assertEqual(r0["phases"], "RRRRR")

            r1 = run_pipeline(demo, tmp / "w1", tmp / "o1", case_path=case_p, reuse_from=tmp / "w0")
            self.assertEqual(r1["phases"], "HHHHH")
            ok_eq, diffs = compare_replay(tmp / "o0", tmp / "o1")
            self.assertTrue(ok_eq, diffs)

            p_rep = tmp / "p_rep.json"
            write_json(p_rep, {"report": {"note": "Only report changed"}})
            r2 = run_pipeline(demo, tmp / "w2", tmp / "o2", case_path=case_p, patch_path=p_rep, reuse_from=tmp / "w0")
            self.assertEqual(r2["phases"], "HHHHR")

            p_vis = tmp / "p_vis.json"
            write_json(p_vis, {"visual": {"disable_matplotlib": True}})
            r3 = run_pipeline(demo, tmp / "w3", tmp / "o3", case_path=case_p, patch_path=p_vis, reuse_from=tmp / "w0")
            self.assertEqual(r3["phases"], "HHHRR")

            p_ana = tmp / "p_ana.json"
            write_json(p_ana, {"analysis": {"target_columns": ["biomarker_conc"]}})
            r4 = run_pipeline(demo, tmp / "w4", tmp / "o4", case_path=case_p, patch_path=p_ana, reuse_from=tmp / "w0")
            self.assertEqual(r4["phases"], "HHRRR")

            p_cln = tmp / "p_cln.json"
            write_json(p_cln, {"clean": {"duplicate_policy": {"action": "drop_exact"}}})
            r5 = run_pipeline(demo, tmp / "w5", tmp / "o5", case_path=case_p, patch_path=p_cln, reuse_from=tmp / "w0")
            self.assertEqual(r5["phases"], "HRRRR")

    def test_closed_nested_contract_extra_file_and_binding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            in_d, out_d = tmp / "in", tmp / "out"
            in_d.mkdir()
            out_d.mkdir()
            (in_d / "t.csv").write_text("id,grp,val\n1,A,10\n2,A,12\n3,B,20\n4,B,22\n", encoding="utf-8")
            (out_d / "custom_notes.md").write_text("# Custom deliverable\n", encoding="utf-8")
            write_json(in_d / "case.json", {
                "case_id": "closed_contract_case",
                "output_contract": {
                    "type": "object",
                    "additionalProperties": False,
                    "expected_files": ["cleaned_data.csv", "analysis_report.md", "custom_notes.md", "result.json"],
                    "required": ["case_id", "status", "rows_cleaned", "custom_doc"],
                    "properties": {
                        "case_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["completed", "partial", "failed"]},
                        "rows_cleaned": {"type": "integer"},
                        "custom_doc": {"type": "string"},
                    },
                },
            })
            bind_p = tmp / "bind.json"
            write_json(bind_p, {
                "template": {
                    "case_id": {"$ref": "/case_id"},
                    "status": {"$ref": "/status"},
                    "rows_cleaned": {"$ref": "/cleaning_summary/cleaned_rows"},
                    "custom_doc": "custom_notes.md",
                }
            })
            res = run_pipeline(in_d, tmp / "w", out_d, case_path=in_d / "case.json", binding_path=bind_p)
            self.assertTrue(res["passed"])
            rj = json.loads((out_d / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(set(rj.keys()), {"case_id", "status", "rows_cleaned", "custom_doc"})
            self.assertEqual(rj["rows_cleaned"], 4)

    def test_mid_pipeline_failure_recovery_and_reuse(self) -> None:
        demo = ROOT / "examples" / "minimal_demo"
        case_p = demo / "sample_case.json"
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bad_p = tmp / "bad.json"
            write_json(bad_p, {"clean": {"duplicate_policy": {"action": "drop_exact", "primary_key": ["missing_pk"]}}})
            w_fail, o_fail = tmp / "wf", tmp / "of"
            with self.assertRaises(ValueError):
                run_pipeline(demo, w_fail, o_fail, case_path=case_p, patch_path=bad_p)
            st = json.loads((w_fail / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st["status"], "failed")
            self.assertEqual(st["failed_phase"], "clean")
            self.assertFalse((o_fail / "result.json").exists())
            self.assertTrue(any(s["phase"] == "ingest" and s["complete"] for s in st["steps"]))

            r_rec = run_pipeline(demo, tmp / "wr", tmp / "or", case_path=case_p, reuse_from=w_fail)
            self.assertEqual(r_rec["phases"], "HRRRR")
            self.assertTrue(r_rec["passed"])
            run_pipeline(demo, tmp / "wc", tmp / "oc", case_path=case_p)
            ok_eq, diffs = compare_replay(tmp / "or", tmp / "oc")
            self.assertTrue(ok_eq, diffs)

    def test_unbound_required_and_closed_required_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # 1. Unbound required schema fields must NEVER fabricate fake numbers/booleans
            in1 = tmp / "in1"
            in1.mkdir()
            (in1 / "obs.csv").write_text("arm,signal,weight\nA,1,3\nA,2,5\nA,3,7\nB,4,3\nB,5,6\nB,6,9\n", encoding="utf-8")
            write_json(in1 / "case.json", {
                "case_id": "unbound_case",
                "output_contract": {
                    "required": ["effect_p", "is_significant", "calculated"],
                    "properties": {
                        "effect_p": {"type": "number", "maximum": 1},
                        "is_significant": {"type": "boolean"},
                        "calculated": {"type": "object", "required": ["effect"], "properties": {"effect": {"type": "number"}}},
                    },
                    "expected_files": ["xtra.md"],
                },
            })
            r1 = run_pipeline(in1, tmp / "w1", tmp / "o1", case_path=in1 / "case.json")
            self.assertEqual(r1["status"], "partial")
            self.assertFalse(r1["delivery_ready"])
            self.assertEqual(set(r1["unresolved_fields"]), {"/effect_p", "/is_significant", "/calculated"})
            rj1 = json.loads((tmp / "o1" / "result.json").read_text(encoding="utf-8"))
            self.assertNotIn("effect_p", rj1)
            self.assertNotIn("is_significant", rj1)

            # 2. additionalProperties=false with required_keys (no properties) strictly closes root keys
            in2 = tmp / "in2"
            in2.mkdir()
            (in2 / "obs.csv").write_text("arm,val\nA,1\nA,2\nB,5\nB,6\n", encoding="utf-8")
            write_json(in2 / "case.json", {
                "case_id": "closed_req_only",
                "output_contract": {"additionalProperties": False, "required_keys": ["case_id", "status", "answers"]},
            })
            r2 = run_pipeline(in2, tmp / "w2", tmp / "o2", case_path=in2 / "case.json")
            self.assertTrue(r2["passed"])
            if sp_stats is not None:
                self.assertTrue(r2["delivery_ready"])
            else:
                self.assertFalse(r2["delivery_ready"])
            rj2 = json.loads((tmp / "o2" / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(set(rj2.keys()), {"case_id", "status", "answers"})

            # 3. Protected computed fields cannot be overridden via extra_fields; stale extra_files cleaned on removal; nested paths work
            ef_bad = tmp / "ef_bad.json"
            write_json(ef_bad, {"statistics": {"regressions": [{"r2": -456.77}]}, "primary_result": {"primary_ols": {"r2": -1.0}}})
            in3 = tmp / "in3"
            in3.mkdir()
            (in3 / "obs.csv").write_text("arm,x,y\nA,1,2\nA,2,3\nA,3,5\nB,4,7\nB,5,8\nB,6,10\n", encoding="utf-8")
            write_json(in3 / "case.json", {"case_id": "prot_case", "output_contract": {"required_keys": ["case_id", "status", "statistics"], "expected_files": ["result.json", "notes/brief.md"]}})
            p3 = tmp / "p3.json"
            write_json(p3, {"report": {"extra_files": {"notes/brief.md": "n={{M:clean::cleaned_rows}}", "figures/legend.md": "Legend"}}})
            r3 = run_pipeline(in3, tmp / "w3", tmp / "o3", case_path=in3 / "case.json", patch_path=p3, extra_fields_path=ef_bad)
            self.assertFalse(r3["delivery_ready"])
            self.assertTrue((tmp / "o3" / "notes" / "brief.md").is_file())
            self.assertTrue((tmp / "o3" / "figures" / "legend.md").is_file())
            self.assertNotEqual(json.loads((tmp / "o3" / "result.json").read_text(encoding="utf-8"))["statistics"].get("regressions"), [{"r2": -456.77}])
            p3_rm = tmp / "p3_rm.json"
            write_json(p3_rm, {"report": {"extra_files": None}})
            r3_rm = run_pipeline(in3, tmp / "w3b", tmp / "o3", case_path=in3 / "case.json", reuse_from=tmp / "w3", spec_path=tmp / "w3" / "effective_spec.json", patch_path=p3_rm)
            self.assertFalse(r3_rm["delivery_ready"])
            self.assertFalse((tmp / "o3" / "notes" / "brief.md").exists())

    def test_empty_table_honest_partial(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            in_d = Path(td) / "in"
            in_d.mkdir()
            (in_d / "empty.csv").write_text("id,grp,val\n", encoding="utf-8")
            write_json(in_d / "case.json", {"case_id": "empty_partial_case"})
            res = run_pipeline(in_d, Path(td) / "w", Path(td) / "o", case_path=in_d / "case.json")
            self.assertTrue(res["passed"])
            self.assertEqual(res["status"], "partial")

    def test_reserved_extra_file_warns_and_preserves_replay(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            in_d = tmp / "in"
            in_d.mkdir()
            (in_d / "obs.csv").write_text("arm,val\nA,1\nA,2\nB,5\nB,6\n", encoding="utf-8")
            write_json(in_d / "case.json", {"case_id": "reserved_ef_test"})
            p = tmp / "p.json"
            write_json(p, {"report": {"extra_files": {"reproduce_analysis.py": "# fake override"}}})
            res = run_pipeline(in_d, tmp / "w", tmp / "o", case_path=in_d / "case.json", patch_path=p)
            self.assertTrue(res["passed"])
            rep_txt = (tmp / "o" / "reproduce_analysis.py").read_text(encoding="utf-8")
            self.assertNotIn("fake override", rep_txt)
            rj = json.loads((tmp / "o" / "result.json").read_text(encoding="utf-8"))
            self.assertTrue(any("reproduce_analysis.py" in w for w in rj["warnings"]))


if __name__ == "__main__":
    unittest.main()
