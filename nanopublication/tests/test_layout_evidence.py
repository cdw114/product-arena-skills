import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from np_fidelity import claim_differences


class LayoutEvidenceTests(unittest.TestCase):
    def test_damaged_formula_has_separate_page_evidence(self):
        quote = "GELU(x) = x · 1 + erf(x/ 2)"
        formula = "x·(1/2)[1 + erf(x/√2)]"
        assertion = {"claim_type": "definition", "subject": "GELU", "object": formula,
                     "text": f"The GELU equals {formula} in closed form.", "confidence": "high",
                     "evidence": {"quote": quote, "locator": {"page": 2}}}
        self.assertIn("formula symbols", " ".join(claim_differences(assertion, quote)))
        assertion["formula_evidence"] = {"page": 2, "bbox": [169, 374, 440, 405],
                                         "transcription": formula}
        self.assertFalse(claim_differences(assertion, quote))
        assertion["text"] = assertion["text"].replace("√2", "√3")
        self.assertIn("transcription differs", " ".join(claim_differences(assertion, quote)))

    def test_merged_table_header_keeps_column_binding(self):
        header = "Layer Type            # channels x, y dimension"
        first = "2 × 2 max pool, stride 2       96             16"
        second = "2 × 2 max pool, stride 2       192            8"
        source = f"{header}\n\n{first}\n{second}"
        start = source.index(second)
        table = {"row": "2 × 2 max pool, stride 2", "column": "# channels", "row_occurrence": 2,
                 "headers": ["Layer Type", "# channels", "x, y dimension"]}
        assertion = {"claim_type": "method", "subject": "max pool", "object": "192",
                     "text": "The second max pool has 192 channels.",
                     "evidence": {"quote": second, "locator": {"page": 9, "table": table,
                                                              "char_offset": [start, len(source)]}},
                     "supporting_evidence": [{"quote": header, "locator": {"page": 9,
                                                                           "char_offset": [0, len(header)]}}]}
        self.assertFalse(claim_differences(assertion, source))
        assertion["text"] = assertion["text"].replace("192", "8")
        self.assertIn("numbers absent", " ".join(claim_differences(assertion, source)))
        table["row_occurrence"] = 1
        self.assertIn("could not be uniquely verified", " ".join(claim_differences(assertion, source)))

    def test_claim_cannot_add_a_training_split(self):
        quote = "Uniform noise is added to each example."
        assertion = {"claim_type": "method", "subject": "Uniform noise",
                     "text": "Uniform noise is added to each training example.",
                     "evidence": {"quote": quote}}
        self.assertIn("dataset split absent", " ".join(claim_differences(assertion, quote)))
        assertion["text"] = quote
        self.assertFalse(claim_differences(assertion, quote))
