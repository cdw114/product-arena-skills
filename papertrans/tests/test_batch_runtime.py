import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from papertrans import assemble, cli, protect


class BatchRuntimeTests(unittest.TestCase):
    def test_trailing_brace_recovery_preserves_input_and_rejects_other_suffixes(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            response = out / "model.txt"
            valid = '{"translations":{"S001":"测量值"}}'
            original = (valid + "}\n").encode("utf-8")
            response.write_bytes(original)
            merged = cli.phase_merge_translations(out, [str(response)], "model")
            self.assertEqual(len(merged["format_recoveries"]), 1)
            self.assertEqual(response.read_bytes(), original)
            before = (out / "translations.json").read_bytes()
            for suffix in ("{}", "}}", "extra"):
                response.write_text(valid + suffix, encoding="utf-8")
                with self.assertRaises(ValueError):
                    cli.phase_merge_translations(out, [str(response)], "model")
                self.assertEqual(before, (out / "translations.json").read_bytes())

    def test_merge_reports_missing_tokens_and_rejects_unknown_segments_atomically(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            (out / "batches").mkdir()
            checked = protect.protect_text("Evaluated in 2018.")
            marks = protect.marks_to_json(checked.marks)
            (out / "batches" / "marks.json").write_text(json.dumps({"S001": marks}), encoding="utf-8")
            response = out / "response.json"
            response.write_text(json.dumps({"S001": "完成评估。"}), encoding="utf-8")
            merged = cli.phase_merge_translations(out, [str(response)], "model")
            self.assertEqual("2018", merged["placeholder_issues"]["S001"]["missing"][0]["original"])
            prior = (out / "translations.json").read_bytes()
            response.write_text(json.dumps({"S001": checked.masked, "S099": "unknown"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unknown translation segment S099"):
                cli.phase_merge_translations(out, [str(response)], "model")
            self.assertEqual(prior, (out / "translations.json").read_bytes())

    def test_scope_changes_keep_first_prepare_time(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"mock PDF for testing prepare timing")
            document = {"backend": "pypdf", "n_pages": 1, "warnings": [], "pages": []}
            with patch.object(cli.P, "parse_pdf", return_value=document):
                first = cli.phase_prepare(pdf, root / "out", selectors={"pages": ["1"]})
                revised = cli.phase_prepare(pdf, root / "out", selectors={"pages": ["2"]})
            self.assertEqual(first["run"]["started_at"], revised["run"]["started_at"])
            self.assertEqual({"pages": ["2"]}, revised["run"]["input"]["selectors"])

    def test_source_and_translated_tables_render_with_notes_outside_rows(self):
        for table in ("Time\tVoltage\n0–2 h\t2.91\n\nMean ± standard deviation.",
                      "| Time | Voltage |\n| 0–2 h | 2.91 |\n\nMean ± standard deviation."):
            rendered = assemble._render_table_markdown(table)
            self.assertEqual("| Time | Voltage |\n| --- | --- |\n| 0–2 h | 2.91 |\n\nMean ± standard deviation.", rendered)
            self.assertEqual(rendered, assemble._render_table_markdown(rendered))


if __name__ == "__main__":
    unittest.main()
