import os
import unittest
from pathlib import Path

from papertrans.formula import recover_display_fractions

try:
    import pymupdf as fitz
except ImportError:
    fitz = None


def extract(page):
    data = recover_display_fractions(page, page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT))
    equations = [block for block in data["blocks"] if block.get("papertrans_equation")]
    return data, equations


def equation_text(block):
    return block["lines"][0]["spans"][0]["text"]


@unittest.skipUnless(fitz, "PyMuPDF is required to test page geometry")
class DisplayFractions(unittest.TestCase):
    def test_stacked_fraction_preserves_ordinary_colon_and_neighbors(self):
        with fitz.open() as pdf:
            page = pdf.new_page()
            page.insert_text((64, 76), "The first display follows.", fontsize=10)
            page.insert_text((64, 105), "q =", fontsize=10)
            page.insert_text((92, 98), "1:2", fontsize=10)
            page.insert_text((97, 114), "y", fontsize=10)
            page.draw_line((85, 103), (115, 103), width=0.4)
            page.insert_text((64, 128), "The next paragraph follows.", fontsize=10)
            page.draw_line((85, 135), (115, 135), width=0.4)
            data, equations = extract(page)
            self.assertEqual(1, len(equations))
            self.assertEqual(r"q = \frac{1:2}{y}", equation_text(equations[0]))
            self.assertFalse(equations[0]["papertrans_formula_uncertain"])
            strings = [span["text"] for block in data["blocks"] for line in block.get("lines", [])
                       for span in line["spans"]]
            self.assertIn("The next paragraph follows.", strings)
            self.assertIn("The first display follows.", strings)
            self.assertNotIn("1:2", strings)
            self.assertEqual(64, equations[0]["bbox"][0])
            self.assertEqual(115, equations[0]["bbox"][2])
            self.assertEqual(data, recover_display_fractions(page, data))

    def test_does_not_drop_terms_outside_supported_single_fraction(self):
        with fitz.open() as pdf:
            page = pdf.new_page()
            page.insert_text((64, 105), "q =", fontsize=10)
            page.insert_text((92, 98), "x", fontsize=10)
            page.insert_text((97, 114), "y", fontsize=10)
            page.insert_text((117, 105), "+ z", fontsize=10)
            page.draw_line((85, 103), (115, 103), width=0.4)
            original = page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)
            data, equations = extract(page)
            self.assertFalse(equations)
            self.assertEqual(original, data)

    def test_second_batch_formulas_match_visible_source(self):
        root = Path(os.environ.get("PAPERTRANS_FIXTURE_ROOT", Path(__file__).resolve().parents[4]))
        source = root / "阅读写作skill_高难度论文_第二批" / "03_CO2电还原_正文.pdf"
        if not source.is_file():
            self.skipTest("second-batch source PDF unavailable")
        with fitz.open(source) as pdf:
            _, first = extract(pdf[8])
            _, second = extract(pdf[9])
        self.assertEqual(1, len(first))
        self.assertEqual(1, len(second))
        self.assertEqual(r"FE = \frac{nFv_{i}Gp_{0}}{RTj_{total}}", equation_text(first[0]))
        self.assertFalse(first[0]["papertrans_formula_uncertain"])
        self.assertEqual(r"EE_{full−cell} = \frac{(1.23 + (−E_{A}^{o}) * FE_{A}}{−E_{full−cell}}",
                         equation_text(second[0]))
        self.assertEqual("unbalanced_formula_delimiters", second[0]["papertrans_formula_issue"])
        self.assertTrue(second[0]["papertrans_formula_uncertain"])
        self.assertLess(second[0]["bbox"][1], 129)
        self.assertGreater(second[0]["bbox"][3], 155)


if __name__ == "__main__":
    unittest.main()
