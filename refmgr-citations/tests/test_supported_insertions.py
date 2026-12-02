import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).resolve().parents[1] / "scripts" / "run_case.py"


class TestSupportedInsertions(unittest.TestCase):
    def test_inserted_claim_is_checked_and_apa_lists_only_cited_works(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manuscript = root / "draft.md"
            manuscript.write_text("Existing claim \\cite{study}.\n\nNew claim.\n", encoding="utf-8")
            library = root / "references.json"
            library.write_text(json.dumps([
                {"key": "study", "type": "article", "title": "Climate study", "authors": ["Lam, Remi"],
                 "year": 2023, "journal": "Science"},
                {"key": "uncited", "type": "article", "title": "Another report", "authors": ["Lam, Remi"],
                 "year": 2023, "journal": "Science"},
            ]), encoding="utf-8")
            insertions = root / "insertions.json"
            insertions.write_text(json.dumps([{"sentence": "New claim.", "ref_keys": ["study"]}]),
                                  encoding="utf-8")
            matches = root / "matches.json"

            def execute(tag, action, *params):
                output = root / tag
                subprocess.run([sys.executable, "-B", "-X", "utf8", str(RUNNER),
                                "--manuscript", str(manuscript), "--library", str(library),
                                "--work", str(root / "work"), "--out", str(output), "--task", action, *params],
                               check=True, capture_output=True)
                result = json.loads((output / "result.json").read_text(encoding="utf-8"))
                return result, output

            arguments = ("--insertions", str(insertions), "--require-insertion-support", "--claim-matches", str(matches))
            action = "insert+convert:apa7+consistency"
            existing = {"cid": "C001", "ref_id": "R001", "claim_focus": "Existing claim", "verdict": "supports",
                        "basis": "Evidence for the existing claim.", "evidence_source_role": "cited_work",
                        "evidence": {"kind": "full_text", "source": "original article", "locator": "page 1",
                                     "excerpt": "Existing claim"}}
            inserted = {**existing, "cid": "C002", "claim_focus": "New claim", "verdict": "mismatch"}
            matches.write_text(json.dumps([existing, inserted]), encoding="utf-8")
            blocked, output = execute("blocked", action, *arguments)
            self.assertEqual(blocked["insertion_support_check"]["checked"][0]["cid"], "C002")
            self.assertFalse(blocked["insertion_support_check"]["passed"])
            self.assertNotIn("manuscript_revised", blocked["artifacts"])
            self.assertFalse((output / "references_apa7.txt").exists())

            inserted["verdict"] = "supports"
            matches.write_text(json.dumps([existing, inserted]), encoding="utf-8")
            final, output = execute("final", action, *arguments)
            self.assertTrue(final["insertion_support_check"]["passed"])
            self.assertEqual(final["renumber"]["uncited"], ["R002"])
            revised = (output / "manuscript_revised.md").read_text(encoding="utf-8")
            self.assertEqual(revised.count("(Lam, 2023)"), 2)
            apa = (output / "references_apa7.txt").read_text(encoding="utf-8")
            self.assertEqual(apa.splitlines(), ["Lam, R. (2023). Climate study. *Science*."])
            self.assertTrue(revised.endswith(apa + "\n"))

            converted, _ = execute("library", "convert:apa7")
            self.assertEqual(len(converted["conversion"]["items"]), 2)
