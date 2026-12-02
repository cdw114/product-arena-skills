import json
import os
import tempfile
import unittest
from pathlib import Path

from papertrans import cli, review, scope, segment, verify
from papertrans.protect import protect_text, marks_to_json
from papertrans.assemble import backfill


class BlindRegressions(unittest.TestCase):
    def test_three_original_pdfs(self):
        root = Path(os.environ.get("PAPERTRANS_FIXTURE_ROOT", Path(__file__).resolve().parents[4])) / "阅读skill_高难度论文"
        if not root.is_dir():
            self.skipTest("local three-paper fixtures unavailable")
        with tempfile.TemporaryDirectory() as directory:
            for prefix, selectors in [("01", {"pages": ["3-4"]}),
                                      ("02", {"sections": ["5"], "figures": ["4"]}),
                                      ("03", {"sections": ["Summary"], "tables": ["2"]})]:
                out = Path(directory) / prefix
                plan = cli.phase_prepare(next(root.glob(prefix + "*.pdf")), out, selectors=selectors)
                self.assertFalse(plan["scope"]["unresolved"])
                data = json.loads((out / "segments.json").read_text(encoding="utf-8"))["segments"]
                if prefix == "01":
                    self.assertTrue(all(set(s["pages"]) <= {3, 4} for s in data))
                    self.assertTrue(any(item["needs_page_review"] for item in plan["source_issues"]))
                    ending = next(s for s in data if s["flags"].get("source_boundary", {}).get("source_fragment") == "In")
                    self.assertEqual(5, ending["flags"]["source_boundary"]["continues_on_page"])
                    self.assertTrue(ending["text"].endswith("remain fixed."))
                elif prefix == "02":
                    self.assertEqual(3, sum(s["role"] == "heading" for s in data))
                    notes = [s["text"] for s in data if s["role"] == "footnote"]
                    self.assertEqual(1, len(notes))
                    self.assertTrue(notes[0].startswith("115 Similar blind procedures"))
                    captions = [s for s in data if s["role"] == "caption"]
                    self.assertEqual(1, len(captions))
                    self.assertTrue(captions[0]["text"].startswith("Figure 4."))
                    self.assertEqual(11, captions[0]["page"])
                else:
                    table = next(s for s in data if s["role"] == "table")
                    self.assertIn("123 (19%)", table["text"])
                    self.assertIn("11/658", table["text"])
                    self.assertIn("Primary outcome", table["text"])
                    self.assertIn("Secondary and subsidiary outcomes", table["text"])
                    self.assertEqual([4] * 11, [len(row) for row in verify._table_rows(table["text"])])
                    self.assertEqual("", verify._table_rows(table["text"])[0][0])
                    self.assertTrue(any("haemofiltration" in s["text"] for s in data))
                    self.assertEqual(["Background", "Methods", "Findings", "Interpretation", "Funding"],
                                     [s["text"].split()[0] for s in data if s["page"] == 2 and s["role"] == "body"])

    def test_unlabelled_abstract(self):
        root = Path(os.environ.get("PAPERTRANS_FIXTURE_ROOT", Path(__file__).resolve().parents[4]))
        path = root / "写作skill_高难度论文" / "02_A-Lab.pdf"
        if not path.is_file():
            self.skipTest("local A-Lab fixture unavailable")
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            plan = cli.phase_prepare(path, out, selectors={"sections": ["Abstract"]})
            rows = json.loads((out / "segments.json").read_text(encoding="utf-8"))["segments"]
        self.assertFalse(plan["scope"]["unresolved"])
        self.assertEqual(1, len(rows))
        self.assertEqual("abstract", rows[0]["role"])
        self.assertTrue(rows[0]["text"].startswith("To close the gap"))
        self.assertIn("motivates further integration", rows[0]["text"])

    def test_independent_pdf_expectations_detect_missing_caption(self):
        caption = {"id": "S14", "role": "caption", "page": 11, "text": "Figure 4. A caption", "flags": {}}
        decoy = {"id": "S161", "role": "body", "page": 12, "text": "Note. Different content", "flags": {}}
        data = {"segments": [caption, decoy]}
        scope.select(data, {"segments": ["S161"]})
        scope.check_expectations(data, [{"role": "caption", "page": 11, "prefix": "Figure 4."}])
        self.assertEqual("pdf_anchor_count_mismatch", data["scope"]["unresolved"][0]["reason"])

    def test_table_time_scope_requires_anchored_review(self):
        source = "\tA\tB\nInvasive mechanical ventilation or death within 28 days\t131\t80"
        old = "\tA\tB\n有创机械通气或28天内死亡\t131\t80"
        fixed = "\tA\tB\n28天内接受有创机械通气或死亡\t131\t80"
        item = {"id": "S1", "text": source, "role": "table", "page": 7}
        result = verify.verify([item], {"S1": old}, {}, {})
        self.assertIn("time_window_scope_ambiguous", [i["type"] for i in result["segments"][0]["issues"]])
        fixed_check = verify.verify([item], {"S1": fixed}, {}, {})
        candidate = fixed_check["review_queue"][0]
        ok = {"verdict": "ok", "revision": candidate["revision"]}
        self.assertEqual("missing_review_fields", review.diagnose(candidate, ok))
        ok.update(source_sentence=source.splitlines()[1].split("\t")[0],
                  target_sentence=fixed.splitlines()[1].split("\t")[0],
                  reason="时间窗适用于两项并列结局。")
        self.assertEqual("ok", review.evaluate(candidate, ok)[0])
        self.assertFalse(fixed_check["segments"][0]["issues"])
        lost_header_slot = verify.verify([item], {"S1": fixed.lstrip("\t")}, {}, {})
        self.assertIn("table_structure_mismatch", [i["type"] for i in lost_header_slot["segments"][0]["issues"]])

    def test_footnote_number_and_term_backfill(self):
        note = "2The representation includes objects in the spinor representations."
        good = verify.check_segment("S1", note, "²该表示含有旋量表示中的对象。", [], {}, role="footnote")
        self.assertFalse(good["issues"])
        bad = verify.check_segment("S1", note, "该表示含有旋量表示中的对象。", [], {}, role="footnote")
        self.assertIn("footnote_number_mismatch", [i["type"] for i in bad["issues"]])
        glossary = {"T1": {"source": "regularizer", "target": "正则化项", "status": "approved"}}
        marks = protect_text("regularizer terms and weights", [("regularizer", "T1")])
        target = marks.marks[0].surface + "项和权重"
        result, log, _ = backfill(target, marks_to_json(marks.marks), glossary)
        self.assertEqual("正则化项和权重", result)
        self.assertEqual("项", log[0]["trimmed_suffix"])
        protected = protect_text("D3 Branes or 𝒩 = 4 U(N) Super-Yang-Mills")
        self.assertIn("𝒩 = 4", [m.original for m in protected.marks])

    def test_equation_in_prose_must_preserve_operator(self):
        source = "ds^2 = x^2 + y^2. (2.3)\nThis metric is symmetric."
        item = {"id": "S1", "text": source, "role": "body", "page": 4}
        wrong = "ds^2 = x^2 - y^2. (2.3)\n该度规具有对称性。"
        result = verify.verify([item], {"S1": wrong}, {}, {})
        self.assertIn("numbered_equation_modified", [i["type"] for i in result["segments"][0]["issues"]])

    def test_run_keeps_first_verification_and_revision_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            plan = {"run": {"started_at": "2026-11-30T00:00:00+00:00"}}
            (out / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            draft = out / "draft.json"
            draft.write_text(json.dumps({"S1": "初译"}), encoding="utf-8")
            cli.phase_merge_translations(out, [str(draft)], origin="model")
            cli._record_run_event(out, "verify", verdicts={"fail": 1}, coverage={"missing": []})
            draft.write_text(json.dumps({"S1": "校正版"}), encoding="utf-8")
            cli.phase_merge_translations(out, [str(draft)], origin="manual")
            cli.phase_record_change(out, "pdf_review", ["S1"], "核对原 PDF", elapsed_s=12.5)
            cli._record_run_event(out, "verify", verdicts={"fail": 0}, coverage={"missing": []})
            run = cli._run_summary(out, plan)
            self.assertEqual(1, run["first_verification"]["verdicts"]["fail"])
            self.assertEqual(1, run["translation_merges"]["model"]["segments_added"])
            self.assertEqual(1, run["translation_merges"]["manual"]["segments_revised"])
            self.assertEqual(12.5, run["recorded_review_elapsed_s"])

    def test_protected_spans(self):
        for text in ("imaging algorithms", "a ∼40 μas"):
            self.assertFalse(any(m.original in ("algorithms", "a ∼40") for m in protect_text(text).marks))
        self.assertIn("p=0·0012", [m.original for m in protect_text("p=0·0012").marks])
        self.assertEqual(2, len([m for m in protect_text("Algorithm 1 and Appendix A").marks if m.kind == "REF"]))

    def test_localized_quantity(self):
        source = "Recruitment began May 25, 2021 and lasted 28 days."
        marks = protect_text(source)
        target = "招募于 2021 年 5 月 25 日开始，持续 28 天。"
        check = verify.check_segment("S1", source, target, [], {})
        self.assertNotIn("numbers_added", [i["type"] for i in check["issues"]])
        self.assertNotIn("hedging_possibly_dropped", [i["type"] for i in check["issues"]])
        wrong = verify.check_segment("S1", "28 days", "28 小时", [], {})
        self.assertIn("quantity_unit_mismatch", [i["type"] for i in wrong["issues"]])
        value = protect_text("28 days")
        final, _, _ = backfill(value.masked, marks_to_json(value.marks), {})
        self.assertEqual("28天", final)

    def test_cell_swaps(self):
        source = "Outcome\tA\tB\nMortality\t123 (19%)\t75 (12%)"
        target = "结局\tA\tB\n死亡率\t75 (12%)\t123 (19%)"
        item = {"id": "S1", "text": source, "role": "table", "page": 1, "flags": {}}
        result = verify.verify([item], {"S1": target}, {}, {})
        self.assertIn("table_cell_mismatch", [i["type"] for i in result["segments"][0]["issues"]])

    def test_page_clipping(self):
        first = {"page": 2, "bbox": [1, 600, 100, 700], "block": "A"}
        last = {"page": 3, "bbox": [1, 50, 100, 90], "block": "B"}
        item = {"id": "S1", "text": "outside inside", "role": "body", "page": 2, "pages": [2, 3],
                "locators": [first, last], "source_blocks": ["A", "B"], "flags": {"source_parts": [
                    {"page": 2, "text": "outside", "locators": [first]},
                    {"page": 3, "text": "inside", "locators": [last]}]}}
        data = {"segments": [item], "excluded_blocks": []}
        scope.select(data, {"pages": ["3"]})
        selected = data["segments"][0]
        self.assertEqual("inside", selected["text"])
        self.assertEqual([3], selected["pages"])
        self.assertEqual([last], selected["locators"])

    def test_corrected_geometry_and_role(self):
        item = {"id": "S1", "text": "x", "role": "heading", "page": 1, "pages": [1],
                "bbox": [1, 2, 3, 4], "locators": [{"page": 1, "bbox": [1, 2, 3, 4]}], "flags": {}}
        data = {"segments": [item]}
        segment.correct_source(data, {"S1": {"before": "x", "after": "x = 2", "reason": "PDF checked",
            "role": "equation", "locators": [{"page": 1, "bbox": [1, 2, 3, 8]}]}})
        self.assertEqual("equation", item["role"])
        self.assertTrue(item["flags"]["verbatim"])
        self.assertEqual([1, 2, 3, 8], item["bbox"])


if __name__ == "__main__":
    unittest.main()
