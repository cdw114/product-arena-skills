"""Regression tests for printed reference-list layouts."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pdf_index as P
from pdf_index import _headed_bibliography, _reference_rows
import run_case as C
import scratch


class PdfTitleTests(unittest.TestCase):
    def test_reprint_cover_and_page_text_survive_pdf_stream_limit(self):
        try:
            import pymupdf
            from pypdf import PageObject
            from pypdf.errors import LimitReachedError
        except ImportError:
            self.skipTest("Requires PyMuPDF and a pypdf release with stream limits")
        directory = scratch.make_scratch("intrograph_reprint_")
        self.addCleanup(scratch.cleanup, directory)
        path = str(Path(directory) / "article.pdf")
        with pymupdf.open() as doc:
            cover = doc.new_page()
            cover.insert_text((60, 70), "This is an electronic reprint of the original article.")
            page = doc.new_page()
            page.insert_text((60, 65), "Optical Diameter Measurements", fontsize=21)
            for i in range(6):
                page.insert_text((60, 112 + i * 16), "An example measurement with two references.", fontsize=10)
            doc.save(path)
        with patch.object(PageObject, "extract_text", side_effect=LimitReachedError("fixture token limit")):
            index = P.index_pdf(path)
        self.assertEqual(index["title"], "Optical Diameter Measurements")
        page_text = next(row for row in index["sections"] if row["number"] == "pdf-p002-reading")
        self.assertIn("example measurement", page_text["text"])
        self.assertEqual(page_text["page"], 2)
        self.assertTrue(any("stream limit" in warning for warning in index["extraction"]["warnings"]))

    def test_wrapped_title_uses_page_layout_and_index_preserves_page_references(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("PyMuPDF is required for the generated PDF fixture")
        directory = scratch.make_scratch("intrograph_pdf_title_")
        self.addCleanup(scratch.cleanup, directory)
        path = str(Path(directory) / "article.pdf")
        with pymupdf.open() as doc:
            page = doc.new_page()
            # A figure label occurs first in the content stream, below the visual title.
            page.insert_text((80, 480), "Reorder the tiles", fontsize=9)
            page.insert_text((80, 90), "A General Method for Reconstructing", fontsize=18)
            page.insert_text((80, 113), "Coastal Sediment Paths", fontsize=18)
            page.insert_text((80, 155), "A. Researcher and B. Author", fontsize=12)
            page.insert_text((80, 210), "Abstract", fontsize=11)
            page.insert_text((80, 233), "We compare sediment pathways under two conditions.", fontsize=10)
            page = doc.new_page()
            page.insert_text((80, 100), "References", fontsize=12)
            page.insert_text((80, 120), "1. Weyn, J. A. An earlier study. Journal 8, 1-9 (2020).")
            doc.set_metadata({"title": "Reorder the tiles"})
            doc.save(path)
        title = "A General Method for Reconstructing Coastal Sediment Paths"
        with pymupdf.open(path) as doc:
            material = {"path": path, "ext": ".pdf", "text": "\n".join(p.get_text() for p in doc)}
        with patch("pdf_index.index_pdf", side_effect=ImportError("simulated missing pypdf")):
            self.assertEqual(title, C._parse_document(material)["title"])
        try:
            import pypdf
        except ImportError:
            return
        result = P.index_pdf(path)
        self.assertEqual(title, result["title"])
        self.assertEqual(2, result["extraction"]["page_count"])
        self.assertEqual((1, 2), (result["reflist"][0]["reflist_number"], result["reflist"][0]["page"]))


class PrintedBibliographyTests(unittest.TestCase):
    def test_science_style_preserves_notes_titles_and_original_numbers(self):
        text = (
            'REFERENCES AND NOTES\n'
            '8.\nJ. A. Weyn, D. R. Durran, R. Caruana, J. Adv. Model. Earth Syst. 12, 17–29 (2020).\n'
            '16. K. Bi et al., arXiv:2211.02556 [physics.ao-ph] (2022).\n'
            '19. T. Pfaff, P. Battaglia, “Learning mesh-based simulation with graph networks,”\n'
            'International Conference on Learning Representations (ICLR 2021), 3 to 7 May 2021.\n'
            '23. Because precipitation requires a different protocol, this paragraph is an author note.\n'
            '24. T. Haiden et al., “Evaluation of ECMWF forecasts,” ECMWF Technical Memorandum\n'
            'No. 831 (European Centre for Medium-Range Weather Forecasts, 2018); https://doi.org/10.21957/\n'
            'ldw15ckqi.\n'
            'ACKNOWLEDGMENTS\n'
            '25. S. Name, An unrelated item (2024).\n'
        )
        entries, notes = _headed_bibliography(text, {"page": 6})
        self.assertEqual([8, 16, 19, 24], [entry["index"] for entry in entries])
        self.assertEqual([23], notes)
        self.assertEqual(["J. A. Weyn", "D. R. Durran", "R. Caruana"], entries[0]["authors"])
        self.assertEqual("J. Adv. Model. Earth Syst.", entries[0]["venue"])
        self.assertEqual("", entries[0]["title"])
        self.assertEqual("2211.02556", entries[1]["arxiv"])
        self.assertEqual(2021, entries[2]["year"])
        self.assertEqual("Learning mesh-based simulation with graph networks", entries[2]["title"])
        self.assertEqual("10.21957/ldw15ckqi", entries[3]["doi"])

    def test_supplement_numbering_keeps_entries_separate(self):
        text = (
            'References\n'
            '7\nDinh, C.-T. et al. CO2 conversion under controlled conditions.\n'
            'Science 360, 783-787 (2018).\n'
            '8\nWang, Y. et al. Catalyst synthesis under CO2 electroreduction. Nat. Catal.\n'
            '3, 98-106 (2020).\n'
            '9\nCao, Y. et al. Surface hydroxide promotes CO2 electrolysis. Nat. Commun. 14, 2387 (2023).\n'
            '83\n'
        )
        entries, notes = _headed_bibliography(text, {"page": 83})
        self.assertEqual([7, 8, 9], [entry["index"] for entry in entries])
        self.assertFalse(notes)
        self.assertEqual(["Dinh, C.-T."], entries[0]["authors"])
        self.assertTrue(entries[0]["authors_truncated"])
        self.assertEqual("CO2 conversion under controlled conditions", entries[0]["title"])
        self.assertEqual("Catalyst synthesis under CO2 electroreduction", entries[1]["title"])
        self.assertEqual("Nat. Catal.", entries[1]["venue"])
        self.assertNotIn("83", entries[2]["raw"])

    def test_legacy_proceedings_and_author_separator(self):
        text = (
            '4. Carette, A. et al. in Proc. Conference on Geometry 279–289 (Publisher, 2020).\n'
            '16. Han, J. M., Rute, J., Wu, Y., Ayers, E. W., & Polu, S. Proof artifact co-training for theorem\n'
            'proving with language models. Preprint at https://doi.org/10.48550/arXiv.2102.06203 (2022).\n'
            '29. Wei, J. et al. Emergent abilities of large language models. Transact. Mach. Learn. Res.\n'
            'https://doi.org/10.48550/arXiv.2206.07682 (2022).\n'
            'Fig. 3 | Evidence caption.\n'
        )
        entries, body = _reference_rows(text, {"page": 7, "column": 1})
        self.assertEqual([4, 16, 29], [row["index"] for row in entries])
        self.assertEqual("", entries[0]["title"])
        self.assertEqual(["title"], entries[0]["metadata_absent_in_source"])
        self.assertEqual("Proc. Conference on Geometry", entries[0]["venue"])
        self.assertEqual("279–289", entries[0]["pages"])
        self.assertEqual("Polu, S.", entries[1]["authors"][-1])
        self.assertEqual("2102.06203", entries[1]["arxiv"])
        self.assertEqual("Proof artifact co-training for theorem proving with language models", entries[1]["title"])
        self.assertEqual("Emergent abilities of large language models", entries[2]["title"])
        self.assertEqual("Transact. Mach. Learn. Res.", entries[2]["venue"])
        self.assertEqual("Fig. 3 | Evidence caption.", body.strip())

    def test_science_style_keeps_multiword_surnames_and_article_ids(self):
        text = (
            'REFERENCES AND NOTES\n'
            '31. W. Chapman, A. Subramanian, L. Delle Monache, S. Xie, F. Ralph, Geophys. Res. Lett. 46, 10627–10635 (2019).\n'
            '34. T. Corringham et al., Sci. Adv. 5, eaax4631 (2019).\n'
            '40. D. Fan et al., Sci. Robot. 4, eaay5063 (2019).\n'
        )
        entries, _notes = _headed_bibliography(text, {"page": 6})
        self.assertEqual("L. Delle Monache", entries[0]["authors"][2])
        self.assertEqual("Geophys. Res. Lett.", entries[0]["venue"])
        self.assertEqual([(31, "10627–10635"), (34, "eaax4631"), (40, "eaay5063")],
                         [(row["index"], row["pages"]) for row in entries])
        self.assertTrue(all(not row["title"] for row in entries))

    def test_journal_titles_preserve_compounds_and_reflow_discretionary_hyphens(self):
        text = (
            'References\n'
            '9. Xu, Y. et al. Self-cleaning experiments using unsteady Elec-\n'
            'trochemical forcing on fluorine-\nmodified copper. ACS Energy Lett. 6, 809–815 (2021).\n'
            '28. Long, C. et al. Regulating reconstruction of oxide-derived Cu. Sci. Adv. 9, eadi6119 (2023).\n'
        )
        entries, _notes = _headed_bibliography(text, {"page": 11})
        self.assertEqual("Self-cleaning experiments using unsteady Electrochemical forcing on fluorine-modified copper",
                         entries[0]["title"])
        self.assertEqual("Regulating reconstruction of oxide-derived Cu", entries[1]["title"])
        self.assertEqual(("Sci. Adv.", "9", "eadi6119"),
                         (entries[1]["venue"], entries[1]["volume"], entries[1]["pages"]))


if __name__ == "__main__":
    unittest.main()
