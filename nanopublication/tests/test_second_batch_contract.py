"""Regression coverage for source coordinates and answer-reference validation."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from np_build import locate
from np_validate import _words_in, answer_fidelity, contract_check, pending_evidence


class SecondBatchContractTests(unittest.TestCase):
    def test_wrapped_ligature_and_model_id_keep_the_verbatim_offsets(self):
        source = "=== page 2 ===\ncon-\nﬁrmed with X37-\n50"
        raw = source.split("\n", 1)[1]
        _, found = locate(source, "confirmed with X37-50")
        self.assertEqual(len(found), 1)
        start, end = found[0]["char_offset"]
        self.assertEqual(source[start:end], raw)
        self.assertFalse(locate(source, "confirmed with X3750")[1])
        self.assertFalse(locate(source, "\u00ad")[1])

    def test_model_and_composite_method_identifiers_match_intact(self):
        self.assertTrue(_words_in("DD + AR and GPT-4", "DD+AR with GPT-\n4"))
        self.assertFalse(_words_in("DD + AR", "AR and DD were compared"))
        self.assertFalse(_words_in("GPT-4", "GPT-40"))
        self.assertFalse(_words_in("DD + AR + GPT-4", "DD + AR + GPT-5"))

    def test_fragment_locator_accepts_only_ordered_verbatim_spans(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = Path(tmp) / "text.txt"
            evidence = Path(tmp) / "evidence.json"
            text.write_text("=== page 2 ===\nFull recovery of\n=== page 3 ===\nheader\nperformance was observed.", encoding="utf-8")
            parts = [{"quote": "Full recovery of", "locator": {"page": 2}},
                     {"quote": "performance was observed.", "locator": {"page": 3}}]
            cmd = [sys.executable, "-B", str(SCRIPTS / "np_build.py"), "locate", "--text", str(text),
                   "--fragments", str(evidence)]
            for ordered in (True, False):
                evidence.write_text(json.dumps({"fragments": parts if ordered else parts[::-1],
                                                "continuation_note": "Reviewed across the page break."}), encoding="utf-8")
                result = subprocess.run(cmd, capture_output=True, check=False)
                self.assertEqual(result.returncode, 0 if ordered else 1)
                self.assertEqual(json.loads(result.stdout)["found"], ordered)

    def test_figure_identifier_does_not_supply_a_measured_value(self):
        source = "=== page 3 ===\nFigure 2. Forecast verification.\nRMSE fell."
        text = "RMSE fell."
        start = source.index(text)
        ev = {"quote": text, "locator": {"figure": "Fig. 2", "page": 3,
                                        "char_offset": [start, start + len(text)]}}
        assertions = {"A1": {"text": text, "evidence": ev}}
        self.assertEqual(answer_fidelity("图 2B 显示 RMSE 下降 [A1]。", {"A1"}, assertions, source), [])
        self.assertIn("numbers absent", " ".join(answer_fidelity("每个子图 13 行 [A1]。", {"A1"}, assertions, source)))
        self.assertTrue(answer_fidelity("表 2 显示 RMSE 下降 [A1]。", {"A1"}, assertions, source))
        self.assertTrue(answer_fidelity("RMSE 为 2 [A1]。", {"A1"}, assertions, source))
        ev["locator"]["figure"] = "Fig. 7"
        self.assertTrue(answer_fidelity("Fig. 7 [A1]", {"A1"}, assertions, source))

    def test_question_reconstruction_and_unverified_required_evidence_remain_partial(self):
        self.assertFalse(contract_check({}, {"question_text_source": "reconstructed"})["passed"])
        self.assertFalse(pending_evidence({"reason": "supplement_unavailable", "detail": "Table S4 not supplied."}))
        self.assertTrue(pending_evidence({"reason": "not_verified", "detail": "Cell value not verified."}))
        self.assertTrue(pending_evidence({"reason": "quote_not_found", "review_required": False, "detail": "Offset lost."}))
        self.assertFalse(pending_evidence({"reason": "text_quality", "review_required": False, "detail": "Optional inset unreadable."}))
