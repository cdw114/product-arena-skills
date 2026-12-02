import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.environ.get("NANOPUB_TEST_SCRIPTS", str(Path(__file__).resolve().parents[1] / "scripts")))
import np_validate as validator


class IndependentFactTests(unittest.TestCase):
    def atomic(self, text, kind="limitation"):
        start = len("=== page 1 ===\n")
        assertion = {"id": "A1", "text": text, "subject": "survey", "claim_type": kind,
                     "evidence": {"quote": text, "relation": "direct", "quote_verbatim": True,
                                  "locator": {"page": 1, "char_offset": [start, start + len(text)]}}}
        checks, _ = validator.validate({"assertions": [assertion]}, "=== page 1 ===\n" + text)
        return next(c for c in checks if c["id"] == "Q2_atomic")

    def test_independently_verifiable_omissions(self):
        for text in (
            "The site collected no identifiers, and the archive retained no contact dates.",
            "Allocation was not documented. The audit never linked votes to districts.",
            "The study did not measure latency or record packet counts.",
            "站点未记录时延，档案也未保存校验和。",
        ):
            with self.subTest(text=text):
                result = self.atomic(text)
                self.assertFalse(result["passed"], result)
                self.assertIn("A1", result["detail"])

    def test_single_rule_or_single_estimate(self):
        for text, kind in (
            ("A ballot qualified only if it had no extra marks and no missing signature.", "definition"),
            ("通过须同时满足校验有效并且未超过截止时间。", "definition"),
            ("The difference in pass rates between Mode K and Mode L was zero.", "result"),
            ("No response rate was reported.", "limitation"),
            ("Under combined heat and pressure, 6/10 specimens fractured.", "observation"),
        ):
            with self.subTest(text=text):
                self.assertTrue(self.atomic(text, kind)["passed"])

    def test_distributed_counts_include_equal_values(self):
        for text in ("9/15 passed in each of the two groups.", "两组的通过率均为 9/15。"):
            with self.subTest(text=text):
                result = self.atomic(text, "result")
                self.assertFalse(result["passed"], result)
                self.assertIn("each setting", result["detail"])


if __name__ == "__main__":
    unittest.main()
