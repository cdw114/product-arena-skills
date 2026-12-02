import json
from contextlib import nullcontext
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).resolve().parents[1] / "scripts" / "run_case.py"
ABSTRACT = "At low speed the belt lasted 40 hours."
GENERAL_CLAIM = "At every speed the belt lasted 40 hours."
EVIDENCE = {"kind": "abstract", "source": "library.json#belt", "locator": "Abstract", "excerpt": ABSTRACT}
BELT_STUDY = {"key": "belt", "type": "article", "title": "Belt wear at low speed",
              "authors": ["Lane, Mei"], "year": 2023, "journal": "Test Reports", "abstract": ABSTRACT}
OTHER_STUDY = {"key": "coating", "type": "article", "title": "Silicone coating for test belts",
               "authors": ["Kim, Jian"], "year": 2019, "journal": "Coating Research"}


class ClaimScopeTests(unittest.TestCase):
    def run_case(self, manuscript, decisions, judgments, *, library_entries=None, formats="gbt7714", root=None):
        with (tempfile.TemporaryDirectory() if root is None else nullcontext(root)) as folder:
            root = Path(folder)
            draft = root / "draft.md"
            draft.write_text(manuscript + "\n", encoding="utf-8")
            library = root / "library.json"
            library.write_text(json.dumps(library_entries or [BELT_STUDY]), encoding="utf-8")
            insertions = root / "insertions.json"
            insertions.write_text(json.dumps(decisions), encoding="utf-8")
            matches = root / "matches.json"
            matches.write_text(json.dumps(judgments), encoding="utf-8")
            out = root / "out"
            subprocess.run([
                sys.executable, "-B", "-X", "utf8", str(RUNNER), "--task",
                "dedup+insert+consistency+convert:" + formats, "--require-insertion-support",
                "--manuscript", str(draft), "--library", str(library),
                "--insertions", str(insertions), "--claim-matches", str(matches),
                "--work", str(root / "work"), "--out", str(out),
            ], check=True, capture_output=True)
            result = json.loads((out / "result.json").read_text(encoding="utf-8"))
            passed = result["insertion_support_check"]["passed"]
            revised = out / "manuscript_revised.md"
            self.assertEqual(revised.exists(), passed)
            table = out / "references_gbt7714.txt"
            if formats.startswith("gbt7714"):
                self.assertEqual(table.exists(), passed and bool(result["renumber"]["numbering"]))
            if "library_export" in result["artifacts"]:
                exported = out / result["artifacts"]["library_export"]
                self.assertTrue(exported.is_file())
                self.assertGreater(exported.stat().st_size, 0)
            if not passed:
                self.assertEqual(result["status"], "partial")
            return result, revised.read_text(encoding="utf-8") if passed else None

    def review(self, manuscript, target, focus, *, anchor="sentence-end",
               verdict="supports", basis, scope_gap=None):
        decision = {"sentence": target, "anchor": anchor, "ref_keys": ["belt"]}
        judgment = {"cid": "C001", "ref_id": "R001", "claim_focus": focus, "verdict": verdict,
                    "basis": basis, "evidence": EVIDENCE}
        if scope_gap is not None:
            judgment["scope_gap"] = scope_gap
        result, revised = self.run_case(manuscript, [decision], [judgment])
        [pair] = result["claim_citation"]["pairs"]
        return pair, result["insertion_support_check"]["passed"], revised

    def test_shared_value_cannot_stand_in_for_sentence_scope(self):
        for target in (GENERAL_CLAIM, "40 hours."):
            with self.subTest(target=target):
                pair, passed, _ = self.review(GENERAL_CLAIM, target, "40 hours",
                                              basis="The abstract reports 40 hours.")
                self.assertEqual(pair["verdict"], "insufficient")
                self.assertFalse(passed)

    def test_declared_gap_blocks_full_length_focus(self):
        gap = "Operation at higher speeds was not studied."
        pair, passed, _ = self.review(GENERAL_CLAIM, GENERAL_CLAIM, GENERAL_CLAIM,
                                      basis="The low-speed duration agrees.", scope_gap=gap)
        self.assertEqual(pair["verdict"], "insufficient")
        self.assertIn(gap, (pair.get("scope_gap") or "") + pair["basis"])
        self.assertFalse(passed)

    def test_supported_clause_can_be_cited_in_place(self):
        clause = ABSTRACT.rstrip(".")
        rest = ", and we plan to repeat the test at high speed."
        pair, passed, revision = self.review(clause + rest, clause, clause, anchor="after-claim",
                                             basis="The abstract describes the low-speed run.")
        self.assertEqual(pair["verdict"], "supports")
        self.assertTrue(passed)
        self.assertIn(clause + "[1]" + rest, revision)

    def test_opposite_result_for_same_conditions_remains_mismatch(self):
        claim = "At low speed the belt lasted 10 hours."
        pair, passed, _ = self.review(claim, claim, claim, verdict="mismatch",
                                      basis="For low speed the abstract reports 40 hours.")
        self.assertEqual(pair["verdict"], "mismatch")
        self.assertFalse(passed)

    def test_recheck_withdraws_only_obsolete_generated_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            decision = {"sentence": ABSTRACT, "ref_keys": ["belt"]}
            judgment = {"cid": "C001", "ref_id": "R001", "claim_focus": ABSTRACT,
                        "verdict": "supports", "basis": "Reported low-speed duration.", "evidence": EVIDENCE}
            previous, _ = self.run_case(ABSTRACT, [decision], [judgment], root=root)
            out = root / "out"
            note = out / "author.md"
            note.write_text("Author's note", encoding="utf-8")
            before = {previous["artifacts"][key]: (out / previous["artifacts"][key]).read_bytes()
                      for key in ("manuscript_revised", "reference_list")}
            changed = {**judgment, "scope_gap": "Author requested verification of the test condition."}
            result, _ = self.run_case(ABSTRACT, [decision], [changed], root=root)
            saved = Path(result["work_artifacts"]["previous_output"])
            for name, contents in before.items():
                self.assertFalse((out / name).exists())
                self.assertEqual((saved / name).read_bytes(), contents)
            self.assertEqual(note.read_text(encoding="utf-8"), "Author's note")

    def test_deliver_supported_insertion_alongside_deferred_claim(self):
        gap = "The abstract gives no result for other speeds."
        decisions = [
            {"sentence": ABSTRACT, "ref_keys": ["belt"]},
            {"sentence": GENERAL_CLAIM, "ref_keys": ["belt"], "scope_gap": gap, "evidence": EVIDENCE},
        ]
        judgments = [{"cid": "C001", "ref_id": "R001", "claim_focus": ABSTRACT,
                      "verdict": "supports", "basis": "Reported low-speed duration.", "evidence": EVIDENCE}]
        result, revised = self.run_case(ABSTRACT + "\n\n" + GENERAL_CLAIM, decisions, judgments)
        self.assertTrue(result["insertion_support_check"]["passed"])
        self.assertEqual(result["status"], "partial")
        self.assertTrue(revised.startswith(ABSTRACT.rstrip(".") + "[1].\n\n" + GENERAL_CLAIM + "\n"))
        [pair] = result["claim_citation"]["pairs"]
        self.assertEqual(pair["verdict"], "supports")
        [deferred] = result["deferred_insertions"]
        self.assertEqual(deferred["sentence"], GENERAL_CLAIM)
        self.assertEqual(deferred["scope_gap"], gap)

    def test_deferred_source_kept_in_library_but_has_no_manuscript_number(self):
        claim = "A silicone coating doubles service life."
        decisions = [{"sentence": ABSTRACT, "ref_keys": ["belt"]},
                     {"sentence": claim, "ref_keys": ["coating"], "scope_gap": "Only a title is available."}]
        judgments = [{"cid": "C001", "ref_id": "R001", "claim_focus": ABSTRACT,
                      "verdict": "supports", "basis": "The duration matches.", "evidence": EVIDENCE}]
        result, revised = self.run_case(ABSTRACT + "\n\n" + claim, decisions, judgments,
                                        library_entries=[BELT_STUDY, OTHER_STUDY], formats="gbt7714+convert:json")
        self.assertNotIn(OTHER_STUDY["title"], revised)
        self.assertEqual(result["renumber"]["numbering"], {"R001": 1})
        self.assertEqual(result["renumber"]["uncited"], ["R002"])
        self.assertEqual(result["stats"]["library_out"], 2)
        synchronized, exported = result["conversions"]
        self.assertEqual([item["ref_id"] for item in synchronized["items"]], ["R001"])
        self.assertEqual([item["ref_id"] for item in exported["items"]], ["R001", "R002"])

    def test_all_deferred_returns_original_without_empty_references(self):
        decisions = [{"sentence": GENERAL_CLAIM, "ref_keys": ["belt"], "scope_gap": "Only tested at low speed."}]
        for style in ("gbt7714", "apa7"):
            with self.subTest(style=style):
                result, revised = self.run_case(GENERAL_CLAIM, decisions, [], formats=style + "+convert:bibtex")
                self.assertEqual(result["status"], "partial")
                self.assertEqual(revised, GENERAL_CLAIM + "\n")
                self.assertNotIn("reference_list", result["artifacts"])
                self.assertEqual(result["artifacts"]["library_export"], "references_bibtex.bib")
                self.assertEqual(result["renumber"]["numbering"], {})
                self.assertEqual(result["renumber"]["uncited"], ["R001"])
                self.assertNotIn("no_citations_detected", [i["kind"] for i in result["consistency"]["issues"]])
                self.assertEqual(result["conversions"][0]["status"], "no_cited_works")
