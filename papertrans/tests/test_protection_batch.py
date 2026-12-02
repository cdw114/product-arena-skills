import unittest

from papertrans import assemble, protect, review as semantic_review, verify


class ProtectionBatchTests(unittest.TestCase):
    def test_roman_xrefs_do_not_match_prefixes_of_words(self):
        src = "Figure 4 shows the comparison, and the right figure is the baseline."
        protected = protect.protect_text(src)
        self.assertEqual(["Figure 4"], [mark.original for mark in protected.marks])
        result = verify.check_segment("S1", src, f"{protected.marks[0].surface}展示对比，右图是基线。",
                                      protect.marks_to_json(protected.marks), {})
        self.assertEqual({("fig", "4"): 1}, protect.extract_canonical_xrefs(src))
        self.assertNotIn("xref_mismatch", [issue["type"] for issue in result["issues"]])
        self.assertEqual({}, protect.extract_canonical_xrefs("图 is a label."))
        self.assertEqual({("table", "iv")}, set(protect.extract_canonical_xrefs("See Table IV.")))
        self.assertEqual({("table", "iv")}, set(protect.extract_canonical_xrefs("见表 IV。")))

    def test_compound_figure_panels_are_one_reference(self):
        src = "Figure 2, A to C, shows forecast accuracy."
        protected = protect.protect_text(src)
        self.assertEqual(["Figure 2, A to C"], [mark.original for mark in protected.marks])
        reference = protected.marks[0].surface
        result = verify.check_segment("S1", src, f"{reference} 显示预报准确度。",
                                      protect.marks_to_json(protected.marks), {})
        self.assertEqual("图 2A 至 C 显示预报准确度。", result["target"])
        self.assertEqual("pass", result["verdict"])

        expected = protect.extract_canonical_xrefs(src)
        self.assertEqual({("fig", "2a"), ("fig", "2b"), ("fig", "2c")}, set(expected))
        for variant in ("Fig. 2A–C", "Fig. 2 (A–C)", "图 2A 至 C", "Fig. 2, A, B, and C"):
            self.assertEqual(expected, protect.extract_canonical_xrefs(variant), variant)
        for wrong in ("图 2A 和 C", "图 2A 至 D", "图 2A 和图 3B"):
            self.assertNotEqual(expected, protect.extract_canonical_xrefs(wrong), wrong)
            bad = verify.check_segment("S1", src, f"{wrong} 显示预报准确度。", [], {})
            self.assertIn("xref_mismatch", [issue["type"] for issue in bad["issues"]])
        self.assertEqual(["Figure 2"], [
            mark.original for mark in protect.protect_text("In Figure 2, a model is illustrated.").marks
        ])
        self.assertEqual(["Fig. 2A"], [
            mark.original for mark in protect.protect_text("See Fig. 2A and a model description.").marks
        ])

    def test_protected_quantities_do_not_repeat_their_unit(self):
        src = "Error bars indicate 95% confidence intervals for 3.5 days."
        protected = protect.protect_text(src)
        markers = {mark.original: mark.surface for mark in protected.marks}
        marks = protect.marks_to_json(protected.marks)
        raw = f"误差棒为{markers['95%']}％置信区间，持续{markers['3.5 days']} 天。"
        target, logs, issues = assemble.backfill(raw, marks, {})
        self.assertEqual("误差棒为95%置信区间，持续3.5天。", target)
        self.assertEqual(["％", " 天"], [log["trimmed_suffix"] for log in logs])
        self.assertEqual([], issues)
        self.assertEqual("pass", verify.check_segment("S1", src, raw, marks, {})["verdict"])

        target, _, _ = assemble.backfill(f"{markers['3.5 days']}天气预报", marks, {})
        self.assertEqual("3.5天天气预报", target)
        target, _, _ = assemble.backfill(f"{markers['95%']}\t%", marks, {})
        self.assertEqual("95%\t%", target)
        bad = verify.check_segment("S1", src, "误差棒为95%%置信区间，持续3.5天 天。", [], {})
        self.assertIn("quantity_unit_duplicated", [issue["type"] for issue in bad["issues"]])

        src = "The improvement was 7 to 14% over 10-day forecasts."
        protected = protect.protect_text(src)
        markers = {mark.original: mark.surface for mark in protected.marks}
        raw = f"{markers['10-day']}预报改善了{markers['7 to 14%']}。"
        result = verify.check_segment("S1", src, raw, protect.marks_to_json(protected.marks), {})
        self.assertEqual("10天预报改善了7 至 14%。", result["target"])

    def test_reviewed_order_advisory_does_not_hide_value_swaps(self):
        source = "GraphCast was better on 90.3% of targets and significantly (P ≤0.05) better on 89.9%."
        protected = protect.protect_text(source)
        markers = {mark.original: mark.surface for mark in protected.marks}
        segment = {"id": "S1", "role": "body", "page": 1, "text": source}
        raw = f"GraphCast 在 {markers['90.3%']} 的目标上更好，在 {markers['89.9%']} 上显著（{markers['P ≤0.05']}）更好。"
        marks = {"S1": protect.marks_to_json(protected.marks)}
        first = verify.verify([segment], {"S1": raw}, marks, {})
        self.assertEqual("warn", first["segments"][0]["verdict"])
        review = {"S1": {"revision": first["review_queue"][0]["revision"], "verdict": "ok"}}
        confirmed = verify.verify([segment], {"S1": raw}, marks, {}, reviews=review)
        self.assertEqual("pass", confirmed["segments"][0]["verdict"])
        self.assertEqual("info", confirmed["segments"][0]["issues"][0]["severity"])
        modified = raw.replace("更好", "更差")
        stale = verify.verify([segment], {"S1": modified}, marks, {}, reviews=review)
        self.assertEqual("warn", stale["segments"][0]["verdict"])
        self.assertEqual("stale_revision", stale["review_warnings"][0]["reason"])

        source = "Models A and B reached 90.3% and 89.9%, respectively."
        protected = protect.protect_text(source)
        first, second = [mark.surface for mark in protected.marks]
        segment["text"] = source
        marks = {"S1": protect.marks_to_json(protected.marks)}
        bad = f"模型 A 和 B 分别达到 {second} 和 {first}。"
        first_check = verify.verify([segment], {"S1": bad}, marks, {})
        candidate = first_check["review_queue"][0]
        confirmed_wrong = verify.verify([segment], {"S1": bad}, marks, {}, reviews={
            "S1": {"revision": candidate["revision"], "verdict": "ok"},
        })
        self.assertEqual("fail", confirmed_wrong["segments"][0]["verdict"])
        self.assertIn("numeric_pair_mismatch", [issue["type"] for issue in confirmed_wrong["segments"][0]["issues"]])

    def test_significant_and_overall_rates_use_the_source_denominator(self):
        source = ("Model A outperformed B on 90.3% of the 1380 targets and significantly "
                  "(P ≤0.05, nominal sample size n ∈ {729, 730}) outperformed B on 89.9% of targets.")
        correct = "模型 A 在 90.3% 的目标上优于 B，并在 89.9% 的目标上显著（P ≤0.05，样本量为 729 或 730）优于 B。"
        self.assertEqual([], semantic_review.significance_percentages(source, correct, "zh"))
        reversed_rates = correct.replace("90.3%", "89.9%").replace("在 89.9% 的目标上显著", "在 90.3% 的目标上显著")
        self.assertEqual("numeric_pair_mismatch",
                         semantic_review.significance_percentages(source, reversed_rates, "zh")[0]["type"])
        ambiguous = correct.replace("并在 89.9%", "并在其中 89.9%")
        self.assertEqual("significance_denominator_ambiguous",
                         semantic_review.significance_percentages(source, ambiguous, "zh")[0]["type"])
        conditional_source = source.replace("89.9% of targets", "89.9% of those targets")
        self.assertEqual([], semantic_review.significance_percentages(conditional_source, ambiguous, "zh"))


if __name__ == "__main__":
    unittest.main()
