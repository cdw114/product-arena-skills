import os
from pathlib import Path
import tempfile
import unittest

from papertrans.parse import parse_pdf
from papertrans.scope import select
from papertrans.segment import correct_source, segment_document


FIXTURES = Path(os.environ.get("PAPERTRANS_FIXTURE_ROOT", Path(__file__).resolve().parents[4])) / "阅读写作skill_高难度论文_第二批"


class SecondBatchLayoutTests(unittest.TestCase):
    def test_short_bold_title_on_sparse_pages(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("requires PyMuPDF font geometry")
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "short-title.pdf"
            with fitz.open() as paper:
                for title, sentence in (("Pore count", "The raw image contained 125 candidate pores."),
                                        ("Results", "After masking the border, 100 pores remained.")):
                    page = paper.new_page()
                    page.insert_text((55, 72), title, fontname="hebo", fontsize=16)
                    page.insert_text((55, 113), sentence, fontsize=10)
                paper.save(path)
            document = parse_pdf(path)
            self.assertEqual(document["title"], "Pore count")
            self.assertEqual(document["pages"][0]["blocks"][1]["role"], "body")

    def parse(self, name, max_pages):
        if not (FIXTURES / name).is_file():
            self.skipTest("local second-batch PDF fixture is unavailable")
        document = parse_pdf(FIXTURES / name, max_pages=max_pages)
        if document["backend"] != "pymupdf":
            self.skipTest("the PyMuPDF layout backend is unavailable")
        return document

    def selected(self, doc, selectors):
        segmented = segment_document(doc)
        select(segmented, selectors)
        self.assertFalse(segmented["scope"]["unresolved"])
        return segmented["segments"]

    def test_alpha_geometry_recovers_grouped_table_and_split_caption(self):
        doc = self.parse("01_AlphaGeometry_正文.pdf", 5)
        self.assertEqual(doc["title"], "Solving olympiad geometry without human demonstrations")
        selected = self.selected(doc, {"tables": ["1"], "figures": ["3"]})
        table = next(s for s in selected if s["role"] == "table")
        rows = [row.split("\t") for row in table["text"].splitlines()]
        self.assertEqual([3] * 13, [len(row) for row in rows])
        self.assertEqual(("DD + AR (ours)", "14"), (" ".join(rows[7][1].split()), rows[7][2]))
        self.assertEqual(("DD + AR + GPT-4 auxiliary constructions", "15"),
                         (" ".join(rows[8][1].split()), rows[8][2]))
        self.assertEqual([5], [s["page"] for s in selected if s["role"] == "footnote"])
        caption = next(s for s in selected if s["role"] == "caption" and s["page"] == 3)
        self.assertIn("learned by the language model as auxiliary constructions", caption["text"])
        self.assertGreater(len(caption["locators"]), 1)

    def test_graphcast_recovers_columns_paragraph_order_and_full_caption(self):
        doc = self.parse("02_GraphCast_正文.pdf", 4)
        self.assertEqual(doc["title"], "Learning skillful medium-range global weather forecasting")
        selected = self.selected(doc, {"tables": ["1"], "sections": ["Verification methods"], "figures": ["2"]})
        rows = next(s["text"] for s in selected if s["role"] == "table").splitlines()
        self.assertEqual([3] * 7, [len(row.split("\t")) for row in rows])
        self.assertIn("**50**", rows[1])
        self.assertIn("**1000** hPa", rows[-1])
        self.assertIn("Total precipitation (TP)", rows[-2])
        caption = " ".join(s["text"] for s in selected if s["role"] == "caption" and s["page"] == 3)
        self.assertIn("positive values (HRES has better skill).", caption)
        body = " ".join(s["text"] for s in selected if s["role"] == "body")
        self.assertIn("evaluating HRES forecasts", body)
        self.assertIn("The transition from 06z/18z to 00z/12z", body)
        self.assertTrue(body.endswith("supplementary materials section 5.2.2)."))

    def test_supplementary_tables_link_separate_notes_without_contents_matches(self):
        doc = self.parse("03_CO2电还原_补充材料.pdf", 77)
        selected = self.selected(doc, {"tables": ["S12", "S13"]})
        tables = [s["text"].splitlines() for s in selected if s["role"] == "table"]
        self.assertEqual([9, 6], [len(rows) for rows in tables])
        self.assertEqual([6] * 9, [len(row.split("\t")) for row in tables[0]])
        self.assertIn("2-4 h (with impurity gas)", tables[0][0].split("\t")[2])
        self.assertIn("6-8 h (with impurity gas)", tables[0][0].split("\t")[4])
        self.assertEqual("6\t30.1\t28.9\t29.9\t25.1\t30.4", tables[0][6])
        self.assertEqual("6-8 h\t2.94±0.1", tables[1][4])
        notes = [s for s in selected if s["role"] == "footnote"]
        self.assertEqual(["S12", "S13"], [s["flags"]["table_id"] for s in notes])
        self.assertIn("Electrolyte", notes[0]["text"])
        self.assertIn("standard deviation", notes[1]["text"])

    def test_unbalanced_source_formula_requires_documented_literal_confirmation(self):
        doc = self.parse("03_CO2电还原_正文.pdf", 10)
        self.assertIn("Thousand-hour salt precipitation-free CO2-to-ethylene", doc["title"])
        selected = self.selected(doc, {"sections": ["FE calculation", "Full-cell energy efficiency calculation"]})
        self.assertEqual(2, sum(s["role"] == "heading" for s in selected))
        equations = [s for s in selected if s["role"] == "equation"]
        self.assertEqual(2, len(equations))
        source = equations[-1]
        self.assertTrue(source["flags"]["source_review_required"])
        self.assertEqual("unbalanced_formula_delimiters", source["flags"]["source_formula_annotation"])
        correction = {"before": source["text"], "after": source["text"] + ")", "reason": "PDF inspection",
                      "literal_source_verified": True}
        with self.assertRaisesRegex(ValueError, "must preserve"):
            correct_source({"segments": selected}, {source["id"]: correction})
        correction["after"] = correction["before"]
        correct_source({"segments": selected}, {source["id"]: correction})
        self.assertTrue(source["flags"]["literal_source_verified"])
        self.assertNotIn("source_review_required", source["flags"])
        self.assertNotIn("source_formula_incomplete", source["flags"])


if __name__ == "__main__":
    unittest.main()
