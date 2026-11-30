import unittest
from papertrans import segment, scope, verify
from papertrans.protect import protect_text, marks_to_json
from papertrans.assemble import backfill


class BlindRegressions(unittest.TestCase):
    def test_three_original_pdfs(self):
        import json
        import tempfile
        from pathlib import Path
        from papertrans.cli import phase_prepare
        root = Path(__file__).resolve().parents[4] / "阅读skill_高难度论文"
        if not root.is_dir():
            self.skipTest("local three-paper fixtures unavailable")
        with tempfile.TemporaryDirectory() as directory:
            for prefix, selectors in [("01", {"pages": ["3-4"]}), ("02", {"sections": ["5"]}),
                                      ("03", {"tables": ["2"]})]:
                out = Path(directory) / prefix
                plan = phase_prepare(next(root.glob(prefix + "*.pdf")), out, selectors=selectors)
                self.assertFalse(plan["scope"]["unresolved"])
                data = json.loads((out / "segments.json").read_text(encoding="utf-8"))["segments"]
                if prefix == "01":
                    self.assertTrue(all(set(s["pages"]) <= {3, 4} for s in data))
                elif prefix == "02":
                    self.assertEqual(3, sum(s["role"] == "heading" for s in data))
                else:
                    table = next(s for s in data if s["role"] == "table")
                    self.assertIn("123 (19%)", table["text"])
                    self.assertIn("11/658", table["text"])
                    self.assertIn("Primary outcome", table["text"])
                    self.assertIn("Secondary and subsidiary outcomes", table["text"])
                    self.assertGreaterEqual(len(table["flags"]["table_rows"]), 11)
                    self.assertTrue(any("haemofiltration" in s["text"] for s in data))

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
