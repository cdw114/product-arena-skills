import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import engines
import refmgr


class FreeReferenceTests(unittest.TestCase):
    def test_untitled_proceedings_entries_preserve_the_source_and_report_missing_title(self):
        samples = [
            (
                "Potapov, A. et al. in Proc. 13th International Conference on Artificial General Intelligence, "
                "AGI 2020 (eds Goertzel, B. & Panov, A.) 279–289 (Springer, 2020).",
                ["Potapov, A.", "others"],
                "279-289",
            ),
            (
                "Ye, Z., Chou, S. C. & Gao, X. S. in Proc. Automated Deduction in Geometry: "
                "7th International Workshop, ADG 2008 (eds Sturm, T. & Zengler, C.) 189–195 (Springer, 2011).",
                ["Ye, Z.", "Chou, S. C.", "Gao, X. S."],
                "189-195",
            ),
            (
                "de Moura, L. & Ullrich, S. in Proc. 28th International Conference on Automated Deduction, "
                "CADE 28 (eds Platzer, A. & Sutcliffe, G.) 625–635 (Springer, 2021).",
                ["de Moura, L.", "Ullrich, S."],
                "625-635",
            ),
        ]
        for raw, authors, pages in samples:
            with self.subTest(authors=authors):
                entry = refmgr.parse_free_ref_line(raw, reflist_n=1)
                entry.ref_id = "R001"
                self.assertEqual(entry.authors, authors)
                self.assertEqual(entry.title, "")
                self.assertEqual(entry.publisher, "Springer")
                self.assertEqual(entry.type, "conference-paper")
                self.assertTrue(entry.journal.startswith("Proc. "))
                self.assertEqual(entry.pages, pages)
                self.assertEqual(entry.to_apa(), raw)
                converted = engines.convert(refmgr.Library([entry]), "gbt7714")
                self.assertEqual(converted["full_text"], f"[1] {raw}")
                self.assertEqual(converted["field_report"][0]["missing"], ["title"])

    def test_title_and_container_are_distinct_when_both_are_supplied(self):
        entry = refmgr.parse_free_ref_line(
            "Nguyen, A. A proof certificate. in Handbook of Automation (Press, Paris, 2024) 10–21.",
            reflist_n=1,
        )
        self.assertEqual(entry.type, "book-chapter")
        self.assertEqual(entry.title, "A proof certificate")
        self.assertEqual(entry.journal, "Handbook of Automation")
        self.assertEqual(entry.to_gbt7714(), "NGUYEN A. A proof certificate[M]//Handbook of Automation. Paris: Press, 2024: 10-21.")

    def test_inverted_names_wrapped_doi_and_title_part(self):
        preprint = refmgr.parse_free_ref_line(
            "Lample, G. & Charton F. Deep learning for symbolic mathematics. Preprint at https://doi.\n"
            "org/10.48550/ arXiv.1912.01412 (2019)."
        )
        self.assertEqual(preprint.authors, ["Lample, G.", "Charton, F."])
        self.assertEqual(preprint.title, "Deep learning for symbolic mathematics")
        self.assertEqual(preprint.doi, "10.48550/arXiv.1912.01412")
        article = refmgr.parse_free_ref_line(
            "Chou, S. C., Gao, X. S. & Zhang, J. Z. Automated generation of readable proofs with geometric "
            "invariants: II. Theorem proving with full-angles. J. Autom. Reason. 17, 349–370 (1996)."
        )
        self.assertEqual(article.title, "Automated generation of readable proofs with geometric invariants: II. Theorem proving with full-angles")
        self.assertEqual(article.journal, "J. Autom. Reason")


if __name__ == "__main__":
    unittest.main()
