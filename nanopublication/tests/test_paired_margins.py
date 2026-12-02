import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from np_paired import paired_derived_spans, paired_scope_issues, prepare_paired_context


def located(source, quote, page=1, **locator):
    left = source.index(quote)
    return {"quote": quote, "locator": {"page": page, "char_offset": [left, left + len(quote)], **locator}}


def table_case():
    header = "Specimen class\nSpecimens per setting\nCopper\nSilver"
    # The table stores common denominators and separate marginal counts by group.
    caption = "Table 1. Successful specimens at the scoring deadline"
    source = (
        "=== page 1 ===\nEach specimen was tested once under each setting. "
        "The linked records were not retained.\n=== page 2 ===\n"
        f"{caption}\n{header}\nStable\n24\n23\n24\nVariable\n16\n8\n8\n"
        "We also conducted independent trials on another batch.\n"
        "Table 2. Successful specimens at the scoring deadline\n"
        f"{header}\nUnrelated\n20\n12\n18\n"
    )
    claims = {}
    for aid, row, data, setting in [
        ("A1", "Stable", "24\n23\n24", "Copper"),
        ("A2", "Stable", "24\n23\n24", "Silver"),
        ("A3", "Variable", "16\n8\n8", "Copper"),
        ("A4", "Unrelated", "20\n12\n18", "Silver"),
    ]:
        key = "Table 2" if aid == "A4" else "Table 1"
        quote = f"{row}\n{data}"
        anchor = source.index(quote)
        header_at = source.rindex(header, 0, anchor)
        heading = {"quote": header, "locator": {"page": 2, "char_offset": [header_at, header_at + len(header)]}}
        ev = located(source, quote, 2, table={"id": key, "row": row, "column": setting, "headers": header.splitlines()})
        claims[aid] = {"claim_type": "result", "subject": setting, "evidence": ev, "supporting_evidence": [heading]}
    return claims, source


def prose_case(copper, silver, n_copper=24, n_silver=24, paired=True):
    design = ("The same specimens were tested under both settings." if paired
              else "Copper and Silver used independent samples.")
    quotes = [f"Under Copper, {copper}/{n_copper} specimens passed the checksum.",
              f"Under Silver, {silver}/{n_silver} specimens passed the checksum."]
    source = "\n\n".join([design, *quotes])
    claims = {
        f"A{i}": {"subject": setting, "predicate": "passed the checksum", "claim_type": "result",
                  "evidence": located(source, quote), "supporting_evidence": [located(source, design)]}
        for i, (setting, quote) in enumerate(zip(("Copper", "Silver"), quotes), 1)
    }
    return claims, source


class PairedMarginsTest(unittest.TestCase):
    def test_realistic_table_brief(self):
        claims, source = table_case()
        context = prepare_paired_context(claims, source)
        self.assertEqual(len(context), 2)
        report = (
            "表 1 合计优势来自 Stable [A1][A2]，Variable 的两设置表现持平 [A3]。"
            "台账只保留分组合计，逐个样本的成败对应表未归档 [A3]，"
            "因此无法判断 Silver 是否救回了 Copper 失败的样本，也无法计算配对差值。"
        )
        diagnostics = paired_scope_issues(report, claims, source, context=context)
        self.assertTrue(any("exactly 1" in issue for issue in diagnostics), diagnostics)
        self.assertTrue(any("net difference is identifiable" in issue for issue in diagnostics), diagnostics)

    def test_missing_overlap_and_independent_trials(self):
        claims, source = table_case()
        accepted = (
            "无法判断 Silver 是否在 Variable 救回了 Copper 失败的样本 [A1][A2][A3]。",
            "边际相等，无法知道哪些样本都通过 [A3]。",
            "Cannot estimate the variance of the paired difference [A1][A2].",
            "The paired difference for each individual specimen is unidentified [A1][A2].",
            "Cannot calculate the paired difference for the unrelated group [A4].",
            "The same specimens could have passed under both settings [A3].",
            "故也不能声称 Silver 稳定救回了 Copper 失败的样本 [A1][A2]。",
            "Cannot conclude Silver reliably rescued Copper failures [A1][A2].",
        )
        for text in accepted:
            with self.subTest(text=text):
                self.assertEqual([], paired_scope_issues(text, claims, source))
        for text in (
            "因此同一批样本都成功 [A3]。",
            "Equal margins prove the same specimens passed [A3].",
            "无法计算 Variable 的净差 [A3]。",
        ):
            with self.subTest(text=text):
                self.assertTrue(paired_scope_issues(text, claims, source))

    def test_crossover_bounds_and_direction_in_prose(self):
        denial = "It is impossible to tell whether any specimen failed under Copper but passed under Silver [A1, A2]."
        for copper, silver, expect in ((20, 24, True), (18, 20, True), (20, 18, False), (18, 18, False)):
            with self.subTest(copper=copper, silver=silver):
                self.assertEqual(expect, bool(paired_scope_issues(denial, *prose_case(copper, silver))))
        bounded = prose_case(18, 20)
        self.assertFalse(paired_scope_issues(
            "The exact number of specimens that failed under Copper but passed under Silver cannot be determined [A1, A2].",
            *bounded,
        ))
        self.assertTrue(paired_scope_issues(
            "The mean paired difference in pass indicators cannot be calculated from the margins [A1, A2].",
            *bounded,
        ))
        self.assertTrue(paired_scope_issues(
            "无法判断是否有样本在 Copper 下未通过、在 Silver 下通过 [A1, A2]。",
            *bounded,
        ))
        self.assertFalse(paired_scope_issues(denial, *prose_case(18, 20, n_silver=25)))
        self.assertFalse(paired_scope_issues(denial, *prose_case(18, 20, paired=False)))

    def test_affirmative_crossover_needs_identification_or_direct_evidence(self):
        claims, source = prose_case(18, 20)
        phrase = "Exactly 3 specimens failed under Copper but passed under Silver"
        for assertion in (phrase, phrase.replace("3", "1")):
            self.assertTrue(paired_scope_issues(assertion + " [A1, A2].", claims, source))
        direct = phrase + "."
        source += "\n" + direct
        claims["A3"] = {"claim_type": "observation", "evidence": located(source, direct)}
        self.assertFalse(paired_scope_issues(phrase + " [A1, A2, A3].", claims, source))

    def test_located_identical_success_sets_can_support_claim(self):
        claims, source = table_case()
        exact = "In Variable the same specimens passed under Copper and Silver."
        source += "\n" + exact
        claims["A5"] = {"claim_type": "observation", "evidence": located(source, exact, 2)}
        passage = "In Variable the same specimens passed under Copper and Silver [A3, A5]."
        self.assertFalse(paired_scope_issues(passage, claims, source))

    def test_bounds_allow_possibility_but_do_not_establish_population_effect(self):
        claims, source = prose_case(18, 20)
        for text in (
            "It is possible that exactly 3 specimens failed under Copper but passed under Silver [A1, A2].",
            "The population mean paired difference cannot be inferred from these counts [A1, A2].",
        ):
            self.assertFalse(paired_scope_issues(text, claims, source))
        self.assertTrue(paired_scope_issues("The same specimens passed in both settings [A1, A2].", claims, source))

    def test_arithmetic_only_at_licensed_occurrences(self):
        claims, source = table_case()
        passage = ("另有 4.17 个百分点未获证实。\n\n"
                   "在 Stable，Silver 比 Copper 高出 4.17 个百分点 [A1, A2]。"
                   "Stable 下 Silver 比 Copper 多 1 次 [A1, A2]。"
                   "Stable 下 Copper 比 Silver 多 1 次 [A1, A2]。")
        matches = paired_derived_spans(passage, claims, source)
        self.assertEqual({(passage.rindex("4.17"), passage.rindex("4.17") + 4, "percentage points"),
                          (passage.index("1 次"), passage.index("1 次") + 1, "")}, matches)

    def test_invalid_offsets_and_unknown_denominators_fail_closed(self):
        claims, source = table_case()
        text = "Stable 下无法计算 Copper 与 Silver 的配对差值 [A1, A2]。"
        for aid in ("A1", "A2"):
            claims[aid]["evidence"]["locator"]["char_offset"] = [0, 10]
        self.assertEqual([], paired_scope_issues(text, claims, source))
        claims, source = prose_case(18, 20)
        for setting, claim in zip(("Copper", "Silver"), claims.values()):
            old_quote = claim["evidence"]["quote"]
            source = source.replace(old_quote, old_quote.replace("/24", ""))
            claim["evidence"] = located(source, old_quote.replace("/24", ""))
        self.assertEqual((), prepare_paired_context(claims, source))


if __name__ == "__main__":
    unittest.main()
