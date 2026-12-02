"""Replay quantitative scope and modal distinctions from the second blind batch."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from np_fidelity import claim_differences


def audit(quote, statement, subject, **kwargs):
    return claim_differences({"claim_type": "result", "text": statement, "subject": subject,
                              "confidence": "high", "evidence": {"quote": quote}, **kwargs}, quote)


class ClauseFidelityTests(unittest.TestCase):
    def test_reported_statistic_keeps_its_label(self):
        for quote, wrong in (("The median was 17 mm.", "The mean was 17 mm."),
                             ("The average value was 17 mm.", "The median was 17 mm."),
                             ("中位数为17毫米。", "平均值为17毫米。")):
            with self.subTest(quote=quote):
                self.assertFalse(audit(quote, quote, "sensor"))
                self.assertIn("mean or median", " ".join(audit(quote, wrong, "sensor")))
        both = "The mean was 17 mm. The median was 17 mm."
        self.assertFalse(audit(both, "The mean was 17 mm.", "sensor"))
        self.assertFalse(audit("The mean square error was 17.", "The mean square error was 17.", "error"))

    def test_shared_subject_keeps_its_coordinated_values(self):
        cases = [
            ("We study time-constrained settings with 4.5-h and 1.5-h limits for AlphaGeometry in Methods.",
             "AlphaGeometry was studied at limits of 4.5 h and 1.5 h.", "AlphaGeometry"),
            ("We use a beam size of k = 512, the maximum number of iterations is 16 and the branching "
             "factor for each node, that is, the decoding batch size, is 32.",
             "Proof search used a beam size of 512, up to 16 iterations and a decoding batch size of 32.",
             "beam size"),
            ("GraphCast significantly (P ≤0.05, nominal sample size n ∈{729, 730}) outperformed HRES on 89.9% of targets.",
             "GraphCast significantly outperformed HRES on 89.9% of targets (P ≤0.05, n ∈{729, 730}).",
             "GraphCast"),
        ]
        for quote, statement, subject in cases:
            with self.subTest(statement=statement):
                self.assertFalse(audit(quote, statement, subject))

    def test_paired_ph_keeps_voltage_and_rejects_swapping_electrodes(self):
        for quote, voltage, expected, swapped in (
            ("At −0.44 V, the surface pH values for Cu-PC and Cu Ref were 11.1 and 10.2, respectively.",
             "−0.44", "11.1", "10.2"),
            ("At −0.84 V, the surface pH increased to 11.6 for the Cu-PC and 10.7 for the Cu Ref.",
             "−0.84", "11.6", "10.7"),
        ):
            with self.subTest(voltage=voltage):
                statement = f"The Cu-PC surface pH was {expected} at {voltage} V."
                self.assertFalse(audit(quote, statement, "Cu-PC surface pH"))
                issues = audit(quote, statement.replace(expected, swapped), "Cu-PC surface pH")
                self.assertIn("values do not occur with the claimed subject", " ".join(issues))

    def test_ordered_three_way_results_cannot_be_used_as_unordered_values(self):
        quote = "Model A, Model B and Model C scored 10, 20 and 30 BLEU, respectively."
        self.assertFalse(audit(quote, "Model B scored 20 BLEU.", "Model B"))
        self.assertTrue(audit(quote, "Model B scored 30 BLEU.", "Model B"))
        self.assertFalse(audit(quote, "Model A, Model B and Model C scored 10, 20 and 30 BLEU, respectively.", "models"))
        self.assertTrue(audit(quote, "Model A, Model B and Model C scored 10, 30 and 20 BLEU, respectively.", "models"))

    def test_explicit_groups_do_not_borrow_values(self):
        quote = "Group A scored 28.4 BLEU and Group B scored 24.1 BLEU."
        self.assertFalse(audit(quote, quote, "Group A"))
        self.assertTrue(audit(quote, "Group A scored 24.1 BLEU and Group B scored 28.4 BLEU.", "groups"))
        self.assertTrue(audit(quote, "Group A scored 24.1 BLEU.", "Group A"))

    def test_selected_group_keeps_only_its_own_condition(self):
        quote = "Group A scored 28.4 BLEU after 2 days and Group B scored 24.1 BLEU after 3 days."
        self.assertFalse(audit(quote, "Group A scored 28.4 BLEU after 2 days.", "Group A"))
        issues = audit(quote, "Group A scored 28.4 BLEU after 3 days.", "Group A")
        self.assertIn("values do not occur with the claimed subject", " ".join(issues))

    def test_capability_is_not_automatically_epistemic(self):
        for quote, statement in [
            ("A generative model can learn to construct the terms.", "The model learns to construct the terms."),
            ("A problem can be decided by an existing implementation.", "A problem could be decided by an existing implementation."),
            ("The model can be rolled out by feeding back its own predictions.", "The model feeds back its own predictions."),
        ]:
            with self.subTest(quote=quote):
                self.assertFalse(audit(quote, statement, "model"))
        quote = "GPT-4 performance can also be contaminated by public solutions in its training data."
        issues = audit(quote, "GPT-4 performance was contaminated by public solutions.", "GPT-4 performance")
        self.assertIn("hedging differs", " ".join(issues))
        self.assertIn("hedged evidence requires medium or low confidence", " ".join(issues))


if __name__ == "__main__":
    unittest.main()
