import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import engines as E  # noqa: E402
import refmgr as R  # noqa: E402
import run_case as RC  # noqa: E402


class PdfReferenceBlocksTests(unittest.TestCase):
    def test_split_reference_blocks_keep_body_and_match_global_export(self):
        publisher = (
            "Publisher’s note The publisher remains neutral.\n"
            "Open Access This article is licensed under CC BY 4.0.\n"
            "© The Author(s) 2024, corrected publication 2024"
        )
        methods = "--- Page 2 ---\nArticle\nMethods\nMethods use D^[4], F^[6] and E^[5]."
        notes = "Acknowledgements The authors thank the test contributors."
        original = R.parse_manuscript(
            "Results use B^[2], C^[3] and A^[1].\n"
            "1. Adams, A. First paper. Journal 1, 1–2 (2015).\n"
            "2. Baker, B. Second paper. Journal 2, 3–4 (2016).\n"
            "3. Campbell, C. Third paper. Journal 3, 5–6 (2017).\n"
            f"{publisher}\n\n{methods}\n"
            "4. Davis, D. Fourth paper. Journal 4, 7–8 (2018).\n"
            "5. Edwards, E. Fifth paper. Journal 5, 9–10 (2019).\n"
            "6. Foster, F. Sixth paper. Journal 6, 11–12 (2020).\n"
            "--- Page 3 ---\n"
            f"{notes}\n",
            "paper.pdf",
        )
        self.assertEqual([item["n"] for item in original.ref_list_items], list(range(1, 7)))
        self.assertEqual(len(original.ref_ranges), 2)
        self.assertNotIn("Publisher’s note", original.ref_list_items[2]["text"])
        self.assertNotIn("Acknowledgements", original.ref_list_items[-1]["text"])
        self.assertIn("--- Page 3 ---\n" + notes, original.body_text)

        library = R.Library([
            R.parse_free_ref_line(item["text"], reflist_n=item["n"])
            for item in original.ref_list_items
        ])
        for index, entry in enumerate(library.entries, 1):
            entry.ref_id = f"R{index:03d}"
        R.resolve_citations(original, library)
        result = E.renumber(original, library, label_fmt="gbt")
        revised = result["new_text"]
        self.assertLess(revised.index("[3] ADAMS"), revised.index(publisher))
        self.assertLess(revised.index("Methods use D"), revised.index("References (continued)"))
        self.assertLess(revised.index("[6] EDWARDS"), revised.index("--- Page 3 ---\n" + notes))
        self.assertTrue(E.fidelity_check(original, revised)["passed"])
        self.assertTrue(E.check_numbered_output(original, result))
        revised_items = R.parse_manuscript(revised, "manuscript_revised.md").ref_list_items
        self.assertEqual([f"[{item['n']}] {item['text']}" for item in revised_items],
                         result["ref_list"].splitlines())

    def test_insertion_matches_body_without_matching_a_continued_reference(self):
        manuscript = R.parse_manuscript(
            "Claim in text.\n\nReferences\n\n[1] First paper.\n\n"
            "Methods\n\nClaim repeated.\n\nReferences (continued)\n\n[2] Claim repeated.\n",
            "paper.pdf",
        )
        revised, applied, skipped = RC.apply_insertions(
            manuscript,
            [{"sentence": "Claim repeated.", "ref_keys": ["work"]}],
        )
        self.assertEqual(len(applied), 1)
        self.assertFalse(skipped)
        self.assertIn("Methods\n\nClaim repeated\\cite{work}.", revised)
        self.assertTrue(revised.endswith("[2] Claim repeated.\n"))


if __name__ == "__main__":
    unittest.main()
