"""Regression cases for table, clinical comparison and bilingual answer fidelity."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from np_build import fill_assertion, normalise_assertion
from np_fidelity import claim_differences, measurements_in
from np_validate import answer_fidelity, bound_quote, validate


HEADER = "Higher dose\nsteroids\n(n=659)\nUsual care\n(n=613)\nAbsolute difference\n(95% CI)"
ROW = "Pneumonia\n64 (10%)\n37 (6%)\n3·7% (0·7 to 6·6)"


def cell(column):
    return {"quote": ROW, "locator": {"page": 8, "table": {"row": "Pneumonia", "column": column}}}


class BlindReviewTests(unittest.TestCase):
    def bind(self, assertion, source):
        pending = []
        normalise_assertion(assertion)
        self.assertTrue(fill_assertion(assertion, source, pending), pending)
        return assertion

    def test_vertical_table_never_accepts_value_from_other_column(self):
        source = "=== page 8 ===\n" + HEADER + "\nNon-SARS-CoV-2 infection\n" + ROW
        assertion = self.bind({
            "id": "A1", "text": "Higher dose steroids had 64 (10%) pneumonia events.",
            "subject": "Pneumonia", "predicate": "occurred in", "object": "64 (10%)",
            "claim_type": "result", "confidence": "high",
            "evidence": cell("Higher dose steroids (n=659)"),
            "supporting_evidence": [{"quote": HEADER, "locator": {"page": 8}}],
        }, source)
        self.assertFalse(claim_differences(assertion, source))
        mistaken = {**assertion, "text": assertion["text"].replace("64 (10%)", "37 (6%)"), "object": "37 (6%)"}
        self.assertTrue(claim_differences(mistaken, source))
        assertion["text"] = "Usual care had 64 (10%) pneumonia events."
        self.assertIn("different trial group", " ".join(claim_differences(assertion, source)))
        del assertion["supporting_evidence"]
        self.assertIn("could not be uniquely verified", " ".join(claim_differences(assertion, source)))

    def test_trial_comparison_uses_table_columns_and_preserves_precision(self):
        prose = "Pneumonia was reported (64 [10%] vs 37 [6%])."
        source = "=== page 7 ===\n" + prose + "\n=== page 8 ===\n" + HEADER + "\n" + ROW
        assertion = self.bind({
            "id": "A1", "text": "Pneumonia: higher dose steroids: 64 (10%) versus usual care: 37 (6%), absolute difference 3.7% [95% CI 0.7–6.6].",
            "subject": "Pneumonia", "predicate": "occurred in", "object": "64 (10%)",
            "claim_type": "result", "confidence": "high",
            "evidence": {"quote": prose, "locator": {"page": 7}},
            "supporting_evidence": [{"quote": HEADER, "locator": {"page": 8}}],
            "result_binding": {
                "arms": [
                    {"label": "higher dose steroids", "events": "64", "percent": "10", "total": "659",
                     "evidence": cell("Higher dose steroids (n=659)")},
                    {"label": "usual care", "events": "37", "percent": "6", "total": "613",
                     "evidence": cell("Usual care (n=613)")},
                ],
                "effect": {"measure": "absolute difference", "estimate": "3.7", "level": "95",
                           "lower": "0.7", "upper": "6.6", "evidence": cell("Absolute difference (95% CI)")},
            },
        }, source)
        self.assertTrue(all(c["passed"] for c in validate({"assertions": [assertion]}, source)[0]))
        swapped = copy.deepcopy(assertion)
        swapped["text"] = assertion["text"].replace("64 (10%)", "TEMP").replace("37 (6%)", "64 (10%)").replace("TEMP", "37 (6%)")
        self.assertIn("trial arm not supported", " ".join(claim_differences(swapped, source)))
        assertion["result_binding"]["arms"][0]["total"] = "613"
        self.assertTrue(claim_differences(assertion, source))

    def test_dates_effect_units_and_certainty_in_chinese_answers(self):
        claims = {"A1": {"text": "Observed in 2017 April 5, 6, 10, and 11 at 1.3 mm.",
                         "evidence": {}},
                  "A2": {"text": "Death was unlikely to be affected.", "evidence": {}}}
        self.assertFalse(answer_fidelity("2017年4月5、6、10、11日以 1.3 毫米观测 [A1]。", {"A1"}, claims))
        self.assertIn("dates absent", " ".join(answer_fidelity("2017年5月4日 [A1]。", {"A1"}, claims)))
        self.assertIn("unit differs", " ".join(answer_fidelity("1.3 微角秒 [A1]。", {"A1"}, claims)))
        self.assertFalse(answer_fidelity("死亡终点不太可能受到影响 [A2]。", {"A2"}, claims))
        self.assertIn("overstates certainty", " ".join(answer_fidelity("死亡终点不受影响 [A2]。", {"A2"}, claims)))
        self.assertEqual(measurements_in("9.79M/D and 16.8 Mpc"), {("16.8", "mpc")})

    def test_reviewed_character_edit_retains_raw_source(self):
        raw = "diameter 41\uf0a0±\uf0a02 μas"
        evidence = {"quote": raw, "normalization_edits": [
            {"start": i, "end": i+1, "original": "\uf0a0", "replacement": " ", "reason": "Verified spacing"}
            for i, char in enumerate(raw) if char == "\uf0a0"]}
        statement = "The diameter is 41 ± 2 μas."
        a = self.bind({"id": "A1", "text": statement, "subject": "diameter", "predicate": "is", "object": "41 ± 2 μas",
                       "claim_type": "result", "confidence": "high", "evidence": evidence}, raw)
        self.assertEqual(a["evidence"]["quote"], raw)
        self.assertFalse(claim_differences(a, raw))
        evidence["normalization_edits"][0]["start"] = 0
        self.assertFalse(bound_quote(raw, evidence))

    def test_negation_and_hedge_variants(self):
        a = {"text": "No reconstruction reproduces that feature. This may be due to noise.",
             "evidence": {"quote": "None reproduces that feature. This is possible due to noise."},
             "confidence": "medium"}
        self.assertFalse(claim_differences(a, ""))
        a["text"] = "A reconstruction reproduces that feature. This is due to noise."
        errors = " ".join(claim_differences(a, ""))
        self.assertIn("negation differs", errors)
        self.assertIn("hedging differs", errors)

    def test_formula_inequality_uses_located_visual_transcription(self):
        quote = "The bound is r < 2."
        index = quote.index("<")
        assertion = {
            "claim_type": "definition", "text": "The bound is r ≤ 2.", "object": "r ≤ 2",
            "evidence": {"quote": quote, "locator": {"page": 3}},
            "formula_evidence": {"page": 3, "bbox": [10, 10, 40, 20], "transcription": "r ≤ 2",
                                 "source_edits": [{"start": index, "end": index+1,
                                                   "original": "<", "replacement": "≤"}]},
        }
        self.assertFalse(claim_differences(assertion, quote))
        assertion["formula_evidence"]["source_edits"][0]["original"] = ">"
        self.assertIn("raw quotation", " ".join(claim_differences(assertion, quote)))
