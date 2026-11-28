import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import np_build
import np_validate
from np_fidelity import claim_differences


class ReplayFixes(unittest.TestCase):
    def test_formula_coefficient(self):
        quote = "We can approximate with 0.5x(1 + tanh(x + 0.044715x3))."
        assertion = {"text": quote, "subject": "we", "predicate": "approximate", "object": "tanh",
                     "claim_type": "definition", "hedge": "can", "confidence": "medium",
                     "evidence": {"quote": quote}}
        self.assertFalse(claim_differences(assertion, quote))
        assertion["text"] = quote.replace("0.044715", "0.144715")
        self.assertTrue(claim_differences(assertion, quote))

    def test_answer_values_and_question_ids(self):
        claim = {"id": "A1", "text": "The median error was 7.89%.", "qualifiers": {}}
        result = {"answer": [{"question_id": "Q1", "response": "错误率 7.89%。", "claim_ids": ["A1"]}],
                  "nanopub": {"assertions": [claim]}}
        case = {"questions": ["Q1"]}
        self.assertTrue(np_validate.contract_check(result, case)["passed"])
        result["answer"][0]["response"] = "错误率 9.99%。"
        self.assertFalse(np_validate.contract_check(result, case)["passed"])
        result["answer"][0]["response"] = "错误率 7.89%。"
        result["answer"] *= 2
        self.assertFalse(np_validate.contract_check(result, case)["passed"])
        result["answer"] = result["answer"][:1]
        self.assertFalse(np_validate.contract_check(result, {"questions": ["Q1", "Q2"]})["passed"])

    def test_vertical_table_with_repeated_label(self):
        header = "Table 1: Architecture.\nLayer Type\n# channels\nx, y dimension"
        for channel, size in (("96", "16"), ("192", "8")):
            quote = f"2 × 2 max pool, stride 2\n{channel}\n{size}"
            source = header + "\n" + quote
            assertion = {"id": "A1", "claim_type": "method", "subject": "max pool",
                         "predicate": "has", "object": channel, "confidence": "high",
                         "text": f"The max-pooling layer has {channel} channels.",
                         "qualifiers": {"metric": "# channels", "magnitude": channel},
                         "evidence": {"quote": quote, "relation": "direct", "quote_verbatim": True,
                                      "locator": {"char_offset": [len(header) + 1, len(source)],
                                                  "table": {"row": "2 × 2 max pool, stride 2", "column": "# channels"}}},
                         "supporting_evidence": [{"quote": header, "locator": {"char_offset": [0, len(header)]}}]}
            self.assertFalse(claim_differences(assertion, source))
            assertion["text"] = "The max-pooling layer has 999 channels."
            self.assertTrue(claim_differences(assertion, source))

    def test_supporting_caption_can_supply_population(self):
        quote = "The GELU obtains 7.89%."
        caption = "Figure 6: CIFAR-10 Results."
        source = quote + "\n" + caption
        claim = {"claim_type": "result", "text": "On CIFAR-10 the GELU obtains 7.89%.",
                 "subject": "GELU", "predicate": "obtains", "object": "7.89%", "confidence": "high",
                 "qualifiers": {"population": "CIFAR-10", "magnitude": "7.89", "unit": "%"},
                 "evidence": {"quote": quote},
                 "supporting_evidence": [{"quote": caption}]}
        self.assertFalse(claim_differences(claim, source))
        claim["text"] = claim["text"].replace("7.89", "9.99")
        self.assertTrue(claim_differences(claim, source))

    def test_rdf_export_blocks_invalid_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            quote = "The GELU obtains 7.89%."
            (root / "text.txt").write_text(quote, encoding="utf-8")
            claim = {"id": "A1", "text": "The GELU obtains 9.99%.", "claim_type": "result",
                     "subject": "GELU", "predicate": "obtains", "object": "9.99%", "confidence": "high",
                     "evidence": {"quote": quote, "relation": "direct", "quote_verbatim": True,
                                  "locator": {"char_offset": [0, len(quote)]}}}
            (root / "claims.json").write_text(json.dumps([claim]), encoding="utf-8")
            args = argparse.Namespace(assertions=root / "claims.json", text=root / "text.txt",
                                      out=root / "out.trig", doc=None, base=None, orcid=None)
            with self.assertRaisesRegex(ValueError, "Q13"):
                np_build.cmd_trig(args)
            self.assertFalse(args.out.exists())
