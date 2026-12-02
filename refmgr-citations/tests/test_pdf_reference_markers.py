import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import engines as E  # noqa: E402
import refmgr as R  # noqa: E402


class PdfReferenceMarkerTests(unittest.TestCase):
    def test_prose_reference_numbers_keep_their_syntax_when_renumbered(self):
        text = (
            "First use (ref.\u20093). See ref.\n"
            "1, then consult refs. 2–3. Compare Fig. 4, sample ref. 59, ref. 503-A, and ref. 5.2. "
            "Keep `ref. 78` and $ref. 79$ literal.\n\n"
            "## References\n\n"
            "[1] Archer, A. First study. Nature 1, 1–5 (2019).\n"
            "[2] Baker, B. Second study. Nature 2, 2–6 (2020).\n"
            "[3] Chang, C. Third study. Nature 3, 3–7 (2021).\n"
        )
        manuscript = R.parse_manuscript(text, "paper.md")
        self.assertEqual([c.keys for c in manuscript.citations], [["n:3"], ["n:1"], ["n:2", "n:3"]])
        entries = [
            R.parse_free_ref_line(item["text"], reflist_n=item["n"])
            for item in manuscript.ref_list_items
        ]
        for index, entry in enumerate(entries, 1):
            entry.ref_id = f"R{index:03d}"
        library = R.Library(entries)
        R.resolve_citations(manuscript, library)

        result = E.renumber(manuscript, library, style="numeric", label_fmt="gbt")

        self.assertIn("First use (ref.\u20091). See ref.\n2, then consult refs. 1,3.", result["new_text"])
        self.assertIn("sample ref. 59, ref. 503-A, and ref. 5.2", result["new_text"])
        self.assertTrue(E.fidelity_check(manuscript, result["new_text"])["passed"])
        self.assertTrue(E.check_numbered_output(manuscript, result))

    def test_raised_affiliations_are_protected_and_superscript_before_parenthesis_is_cited(self):
        def span(text, size, baseline):
            return {"text": text, "size": size, "origin": (30, baseline), "flags": 0}

        class Page:
            def get_text(self, mode):
                return {
                    "height": 800,
                    "blocks": [
                        {"type": 0, "lines": [
                            {"bbox": (30, 200, 100, 215), "spans": [span("Abstract", 12, 212)]},
                            {"bbox": (30, 420, 200, 432), "spans": [
                                span("Compare method", 10, 430), span("21", 6, 426),
                                span(" (previous state of the art).", 10, 430),
                            ]},
                            {"bbox": (30, 730, 200, 742), "spans": [
                                span("1", 4, 737), span("Research Lab, City. ", 6, 740),
                                span("2", 4, 737), span("University of Example.", 6, 740),
                            ]},
                        ]},
                    ],
                }

        extracted = R._pymupdf_extract_page(Page(), 0)
        manuscript = R.parse_manuscript(extracted, "paper.pdf")

        self.assertIn("<!-- refmgr-protected -->\n1Research Lab, City. 2University of Example.", extracted)
        self.assertEqual([(c.style, c.raw, c.keys) for c in manuscript.citations],
                         [("superscript", "^[21]", ["n:21"])])


if __name__ == "__main__":
    unittest.main()
