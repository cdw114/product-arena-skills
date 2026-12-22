"""Unit tests for single-source {{M:...}} backfill, relative paths, custom templates, and external replay."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from run_analysis import run_pipeline, sp_stats


class TestReportAndReplay(unittest.TestCase):
    def test_backfill_relative_paths_and_external_replay(self) -> None:
        demo = ROOT / "examples" / "minimal_demo"
        with tempfile.TemporaryDirectory() as td:
            w, o = Path(td) / "w", Path(td) / "o"
            res = run_pipeline(demo, w, o, case_path=demo / "sample_case.json")
            self.assertTrue(res["passed"])
            md = (o / "analysis_report.md").read_text(encoding="utf-8")
            self.assertNotIn("{{M:", md)
            # No absolute host path leaked into report or figure manifest
            self.assertNotIn(str(Path(td).resolve()), md)
            fig_txt = (o / "figure_manifest.json").read_text(encoding="utf-8")
            self.assertNotIn(str(Path(td).resolve()), fig_txt)
            # Every generated figure has sibling .data.json with matching n_plotted
            fman = json.loads(fig_txt)
            self.assertGreaterEqual(len(fman["figures"]), 1)
            for fg in fman["figures"]:
                self.assertIn("data_path", fg)
                fdat = json.loads((o / fg["data_path"]).read_text(encoding="utf-8"))
                self.assertEqual(len(fdat["points"]), fg["n_plotted"])

            # Portable external replay from temp working dir (including byte-exact data.json and SVG!)
            py_flags = ["-B", "-S"] if sys.flags.no_site else ["-B"]
            p = subprocess.run([sys.executable, *py_flags, str(o / "reproduce_analysis.py"), "--execute"], cwd=td, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            rep = json.loads(p.stdout)
            self.assertTrue(rep["passed"])
            self.assertEqual(rep["mismatches"], 0)

    def test_mutation_and_missing_result_caught_by_verifier(self) -> None:
        from verify_replay import compare_replay, verify_run

        demo = ROOT / "examples" / "minimal_demo"
        with tempfile.TemporaryDirectory() as td:
            w, o = Path(td) / "w", Path(td) / "o"
            res = run_pipeline(demo, w, o, case_path=demo / "sample_case.json")
            self.assertTrue(res["passed"])
            if sp_stats is not None:
                self.assertTrue(res["delivery_ready"])
            else:
                self.assertFalse(res["delivery_ready"])

            def _expect_fail(path: Path, mutator) -> None:
                orig = path.read_bytes()
                try:
                    obj = json.loads(orig.decode("utf-8"))
                    mutator(obj)
                    path.write_text(json.dumps(obj), encoding="utf-8")
                    with self.assertRaises(Exception):
                        verify_run(w, o, input_dir=demo, case_path=demo / "sample_case.json")
                finally:
                    path.write_bytes(orig)

            _expect_fail(o / "result.json", lambda x: x.update(summary="INVALID"))
            _expect_fail(o / "stats_results.json", lambda x: x["group_comparisons"][0].update(p_value=0.99))
            _expect_fail(o / "metrics_ledger.json", lambda x: x.update({"desc::biomarker_conc::mean": 9999}))
            _expect_fail(o / "denominator_provenance.json", lambda x: x.pop("biomarker_conc"))
            fman = json.loads((o / "figure_manifest.json").read_text(encoding="utf-8"))
            for fg in fman["figures"]:
                key = "value" if "group_col" in json.loads((o / fg["data_path"]).read_text(encoding="utf-8")) else ("x" if "x_col" in json.loads((o / fg["data_path"]).read_text(encoding="utf-8")) else "yhat")
                _expect_fail(o / fg["data_path"], lambda x, k=key: x["points"][0].update({k: 9999}))

            # Deleting result.json must fail replay parity
            (o / "result.json").unlink()
            ok_rep, diffs = compare_replay(o, o, case_path=demo / "sample_case.json")
            self.assertFalse(ok_rep)
            self.assertIn("result.json", diffs)

    def test_custom_report_template_backfill(self) -> None:
        demo = ROOT / "examples" / "minimal_demo"
        tpl = ROOT / "assets" / "report_template.md"
        with tempfile.TemporaryDirectory() as td:
            res = run_pipeline(demo, Path(td) / "w", Path(td) / "o", case_path=demo / "sample_case.json", template_path=tpl)
            self.assertTrue(res["passed"])
            md = (Path(td) / "o" / "analysis_report.md").read_text(encoding="utf-8")
            self.assertIn("Custom Scientific Analysis Summary", md)
            self.assertNotIn("{{M:", md)

            # Custom report.md via report.extra_files must not collide with expected_files=['report.md'],
            # and CLI stdout must remain compact valid JSON (< 40 lines) so tail pipes never drop top fields.
            case_copy = Path(td) / "case_rep.json"
            c_obj = json.loads((demo / "sample_case.json").read_text(encoding="utf-8"))
            c_obj["output_contract"].setdefault("expected_files", ["cleaned_data.csv", "analysis_report.md", "result.json"]).append("report.md")
            case_copy.write_text(json.dumps(c_obj), encoding="utf-8")
            patch_p = Path(td) / "patch_rep.json"
            patch_p.write_text(json.dumps({"report": {"extra_files": {"report.md": "# Custom Report\nClean={{M:clean::cleaned_rows}}\n"}}}), encoding="utf-8")
            py_flags = ["-B", "-S"] if sys.flags.no_site else ["-B"]
            p = subprocess.run(
                [sys.executable, *py_flags, str(ROOT / "scripts" / "run_analysis.py"), "run", "--input-dir", str(demo), "--case", str(case_copy), "--work", str(Path(td) / "w2"), "--out", str(Path(td) / "o2"), "--patch", str(patch_p)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertLess(len(p.stdout.strip().splitlines()), 40)
            cli_out = json.loads(p.stdout)
            self.assertTrue(cli_out["passed"])
            if sp_stats is not None:
                self.assertTrue(cli_out["delivery_ready"])
            else:
                self.assertFalse(cli_out["delivery_ready"])
            self.assertIn("Custom Report", (Path(td) / "o2" / "report.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
