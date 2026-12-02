"""Regression checks for the standalone audit and the Harbor entry points."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class PolishingTest(unittest.TestCase):
    def test_proof_ledger_checks_physical_unit_and_direction(self):
        pages=self.write("pages.json",json.dumps(["section one","Note: The score is 0.45."]))
        draft=self.write("draft.json",json.dumps(["Note: The score is 0.46."]))
        row=dict(page=1,source_excerpt="0.46",revised_excerpt="0.45",reason="将底本中的 0.46 改为 0.45")
        data=dict(revised=["Note: The score is 0.45."],edits=[row])
        args=("polish_audit.py","proof-ledger","--pages",pages,"--draft",draft,"--answer")
        code,result=self.run_script(*args,self.write("answer.json",json.dumps(data)))
        self.assertEqual(code,2)
        self.assertEqual(result["rows"][0]["matching_units"],[2])
        self.assertEqual(result["rows"][0]["findings"],["claimed_location","reversed_numeric_attribution"])
        row.update(page=2,reason="将编辑稿中的 0.46 改为底本中的 0.45")
        self.assertEqual(self.run_script(*args,self.write("answer.json",json.dumps(data)))[0],0)

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def run_script(self, script, *args):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / script), *map(str, args)],
            capture_output=True, encoding="utf-8", check=False,
        )
        self.assertIn(result.returncode, (0, 2), result.stderr or result.stdout)
        return result.returncode, json.loads(result.stdout)

    def audit(self, source, revised, suffix=".txt"):
        original = self.write("source" + suffix, source)
        modified = self.write("revised" + suffix, revised)
        return self.run_script("polish_audit.py", "compare", "--source", original, "--revised", modified)

    def verify(self, source, revised, edits, *flags):
        run = self.root / f"run-{len(list(self.root.glob('run-*')))}"
        run.mkdir()
        case = run / "case.json"
        case.write_text(json.dumps({"case_id": "test", "text": source}), encoding="utf-8")
        work, out = run / "work", run / "out"
        code, _ = self.run_script("run_case.py", "init", "--case", case, "--work", work)
        self.assertEqual(code, 0)
        (work / "revised.md").write_text(revised, encoding="utf-8")
        (work / "ledger.json").write_text(json.dumps({"edits": edits}, ensure_ascii=False), encoding="utf-8")
        code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out, *flags)
        return code, json.loads((out / "result.json").read_text(encoding="utf-8"))

    def test_values_follow_their_groups(self):
        cases = [
            ("Group A reached 12 mg. Group B reached 18 mg.",
             "Group A reached 18 mg. Group B reached 12 mg."),
            ("A组和B组分别达到12毫克和18毫克。",
             "A组和B组分别达到18毫克和12毫克。"),
        ]
        for source, revised in cases:
            with self.subTest(source=source):
                code, report = self.audit(source, revised)
                self.assertEqual(code, 2)
                self.assertEqual(report["numbers"]["dropped"], [])
                findings = [f for f in report["blocking"] if f["check"] == "numbers"]
                self.assertEqual(len(findings), 2)
                span = findings[0]["source_spans"][0]
                self.assertEqual(source[span["start"]:span["end"]], span["text"])

    def test_verbatim_proof_preserves_labels_without_changing_normal_polishing(self):
        source = self.write("reference.txt", "Warning: Keep the ﬁeld dry.\nNote: Seal the vial.")
        revised = self.write("restored.txt", "Keep the field dry.\nNote: Seal the vial.")
        args = ("polish_audit.py", "compare", "--source", source, "--revised", revised)
        self.assertEqual(self.run_script(*args)[0], 0)
        status, report = self.run_script(*args, "--verbatim-proof")
        self.assertEqual(status, 2)
        finding = next(f for f in report["blocking"] if f["check"] == "verbatim_proof")
        self.assertTrue(finding["source_context"].startswith("Warning:"))
        revised.write_text("Warning: Keep the field dry. Note: Seal the vial.", encoding="utf-8")
        self.assertEqual(self.run_script(*args, "--verbatim-proof")[0], 0)

    def test_leading_decimal_probability_preserves_value(self):
        for source, equivalent, wrong in (
            ("Drift was detected (p = .037).", "Drift was detected (p = 0.037).", "Drift was detected (p = .37)."),
            ("The offset was −.52 mV.", "The offset was −0.52 mV.", "The offset was .52 mV."),
            ("The estimate was .43e-2.", "The estimate was 0.43e-2.", "The estimate was .43e-3."),
        ):
            self.assertEqual(self.audit(source, equivalent)[0], 0)
            code, report = self.audit(source, wrong)
            self.assertEqual(code, 2)
            self.assertIn("numbers", {item["check"] for item in report["blocking"]})

    def test_protected_claims(self):
        for before, after, fmt, check in (
            ("摩擦系数随温度上升。", "摩擦系数随温度下降。", ".txt", "claim_cues"),
            ("Thickness was associated with resistance.", "Thickness caused resistance.", ".txt", "claim_cues"),
            ("见图 2a。", "见表 2a。", ".txt", "cross_refs"),
            ("We fit $y=ax+b$.", "We fit $y=ax-b$.", ".md", "formulas"),
            ("样品的稳定性仍有待检验。The coating may fail.", "样品的稳定性仍有待检验。The coating will fail.", ".md", "hedge_words"),
        ):
            with self.subTest(before=before):
                code, report = self.audit(before, after, fmt)
                self.assertEqual(code, 2)
                self.assertIn(check, {f["check"] for f in report["blocking"]})

    def test_equivalent_cross_ref_and_direction(self):
        code, _ = self.audit("Figure 2a shows that stress increased.", "Fig. 2(a) shows that stress rose.")
        self.assertEqual(code, 0)

    def test_citation_locator_and_grouped_figure_panels(self):
        for before, after, suffix, category in (
            (r"The finding was reported \cite[p.~12]{smith}.",
             r"The finding was reported \cite[p.~18]{smith}.", ".tex", "citations"),
            ("The control and treatment are shown in Figure 2(a, b).",
             "The control and treatment are shown in Figure 2(a, c).", ".md", "cross_refs"),
        ):
            with self.subTest(before=before):
                code, report = self.audit(before, after, suffix)
                self.assertEqual(code, 2)
                self.assertIn(category, {row["check"] for row in report["blocking"]})

    def test_citation_punctuation_without_change_of_sources(self):
        for before, after, suffix in (
            ("The effect has been reported [ 2， 3 ].", "The effect has been reported [2,3].", ".txt"),
            (r"The effect was reported \cite[p.~12]{smith}.", r"The effect was reported \cite[ p. 12 ]{smith}.", ".tex"),
            ("Results are shown in Figure 2(a, b).", "Results are shown in Fig. 2a,b.", ".md"),
        ):
            with self.subTest(before=before):
                code, _ = self.audit(before, after, suffix)
                self.assertEqual(code, 0)

    def test_quantities_keep_compound_units_and_superscript_exponents(self):
        for before, after in (
            ("The concentration was 8 μmol/L.", "The concentration was 8 μmol/mL."),
            ("The measured value was 1.2 × 10⁻³ Pa.", "The measured value was 1.2 × 10⁻² Pa."),
        ):
            with self.subTest(before=before):
                code, report = self.audit(before, after)
                self.assertEqual(code, 2)
                self.assertTrue(report["numbers"]["dropped"])
        code, _ = self.audit("The result was 1.2 × 10⁻³ Pa.", "The result was 1.2 × 10^-3 Pa.")
        self.assertEqual(code, 0)

    def test_correlation_sign_is_protected(self):
        for before, after in (
            ("膜厚与电阻呈正相关。", "膜厚与电阻呈负相关。"),
            ("Thickness was positively correlated with resistance.", "Thickness was negatively correlated with resistance."),
        ):
            with self.subTest(before=before):
                code, report = self.audit(before, after)
                self.assertEqual(code, 2)
                self.assertIn("claim_cues", {row["check"] for row in report["blocking"]})
        code, _ = self.audit("Thickness showed a positive correlation with resistance.",
                             "Thickness showed a positive association with resistance.")
        self.assertEqual(code, 0)

    def test_written_counts_and_sheet_resistance_denominator(self):
        for before, after in (
            ("We repeated the measurement in five runs.", "We repeated the measurement in six runs."),
            ("Mean sheet resistance was 12.4 Ω/□.", "Mean sheet resistance was 12.4 Ω."),
        ):
            with self.subTest(before=before):
                code, report = self.audit(before, after)
                self.assertEqual(code, 2)
                self.assertIn("numbers", {row["check"] for row in report["blocking"]})
        code, _ = self.audit("The median was taken over twenty-one runs.", "The median was taken over 21 runs.")
        self.assertEqual(code, 0)

    def test_fronted_figure_keeps_claim_scope(self):
        before = "Group A results are shown in Figure 6. Group B results are shown in Figure 7."
        after = "Figure 6 shows the Group A results. Figure 7 shows the Group B results."
        code, _ = self.audit(before, after)
        self.assertEqual(code, 0)
        swapped = after.replace("Figure 6 shows the Group A", "Figure 7 shows the Group A").replace(
            "Figure 7 shows the Group B", "Figure 6 shows the Group B")
        code, report = self.audit(before, swapped)
        self.assertEqual(code, 2)
        self.assertIn("cross_refs", {row["check"] for row in report["blocking"]})

    def test_parallel_metrics_keep_model_value_pairs(self):
        before = "The GELU obtains a median error rate of 7.89%, the ReLU obtains 8.16%, and the ELU obtains 8.41%."
        after = "The median error rates are 8.16% for ReLU, 7.89% for GELU, and 8.41% for ELU."
        code, _ = self.audit(before, after)
        self.assertEqual(code, 0)
        swapped = "The median error rates are 7.89% for ReLU, 8.16% for GELU, and 8.41% for ELU."
        code, report = self.audit(before, swapped)
        self.assertEqual(code, 2)
        self.assertIn("numbers", {row["check"] for row in report["blocking"]})

    def test_appear_as_location_is_distinguished_from_hedge(self):
        code, _ = self.audit("Results are shown in Figure 6.", "Results appear in Figure 6.")
        self.assertEqual(code, 0)
        code, report = self.audit("Results support a trend.", "Results appear to support a trend.")
        self.assertEqual(code, 2)
        self.assertIn("hedge_words", {row["check"] for row in report["blocking"]})

    def test_exact_length_limit_and_boundary(self):
        text = "平均 方块电阻为 12.4 Ω/□。"
        actual = len("".join(text.split()))
        case = self.write("case.json", json.dumps({"case_id": "limit", "text": text,
                                                   "length_limit": f"{actual - 1} characters excluding whitespace"}))
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        for flags, expected in (([], 2), (["--length-limit", f"{actual} characters excluding whitespace"], 0)):
            code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out, *flags)
            self.assertEqual(code, expected)
            result = json.loads((out / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(result["delivery_checks"]["length"]["actual"], actual)
            self.assertEqual(result["status"], "partial" if expected else "complete")

    def test_aligned_bilingual_values_and_significance(self):
        primary = "对照组平均方块电阻为 12.4 Ω/□，差异未达到统计学显著性（p = 0.08）[3]。"
        translation = "Mean sheet resistance in the control group was 12.4 Ω/□. The difference was not statistically significant (p = 0.08) [3]."
        case = self.write("case.json", json.dumps({"case_id": "bilingual", "text": primary,
                                                   "output_contract": {"required": ["bilingual"]}}))
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        out.mkdir()
        fields = self.write("fields.json", json.dumps({"bilingual": "bilingual.md"}))
        for claim, expected in (
            (translation, None),
            (translation.replace("12.4", "15.4"), "numbers"),
            (translation.replace("was not statistically", "was statistically"), "significance"),
        ):
            with self.subTest(expected=expected):
                self.write("out/bilingual.md", f"## S1\n\n{primary}\n\n{claim}\n")
                code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out,
                                          "--result-fields", fields)
                self.assertEqual(code, 2 if expected else 0)
                checks = json.loads((out / "result.json").read_text(encoding="utf-8"))["delivery_checks"]["bilingual"]
                self.assertEqual({row["check"] for row in checks["errors"]}, {expected} if expected else set())

    def test_blank_lines_and_indentation_do_not_require_ledger_entries(self):
        primary = "样品经过热处理。薄膜已冷却。"
        code, result = self.verify(primary, "  样品经过热处理。\n\n  薄膜已冷却。", [])
        self.assertEqual((code, result["status"]), (0, "complete"))
        code, result = self.verify(primary, "  样品经过热处理。\n\n  薄膜已干燥。", [])
        self.assertEqual((code, result["status"]), (2, "partial"))
        self.assertTrue(result["version_and_boundaries"]["ledger_errors"])

    def test_reason_word_count_is_checked_against_excerpt(self):
        before = "After five runs, this curve stabilized."
        after = "After five runs, the curve stabilized."
        actual = len(before.split())
        row = {"edit_id": "E01", "edit_type": "syntax", "source_excerpt": before, "revised_excerpt": after,
               "reason": "原句 44 词，统一曲线前的限定词。"}
        code, result = self.verify(before, after, [row])
        self.assertEqual((code, result["status"]), (2, "partial"))
        self.assertTrue(any(f"has {actual} words, not 44" in error
                            for error in result["version_and_boundaries"]["ledger_errors"]))
        row["reason"] = f"原句 {actual} 词，统一曲线前的限定词。"
        row["reason_word_counts"] = {"source_excerpt": actual, "revised_excerpt": len(after.split())}
        code, result = self.verify(before, after, [row])
        self.assertEqual((code, result["status"]), (0, "complete"))

    def test_chinese_sentence_hint_counts_han_characters(self):
        short = "两组的方块电阻分别为 12.4 Ω/□ 和 11.8 Ω/□，统计结果（p = 0.08, 95% CI 0.018–0.829）见图 2a。"
        long = "实验记录需要准确描述样品条件和分析过程" * 4 + "。"
        self.assertGreater(len(short), 60)
        path = self.write("source.md", short + "\n\n" + long)
        _, report = self.run_script("polish_audit.py", "extract", "--text", path, "--lang", "zh")
        hints = [row for row in report["style_hints"] if row["type"] == "long_sentence"]
        self.assertEqual(len(hints), 1)
        self.assertTrue(hints[0]["match"].startswith("实验记录"))
        self.assertIn("汉字", hints[0]["hint"])

    def test_tex_typography_uses_real_spacing(self):
        before = r"We fitted \eqref{eq:model} at \(8\,\mu\mathrm{mol}/\mathrm{L}\), as reported in \cite[p.~12]{study}."
        code, report = self.audit(before, before, ".tex")
        self.assertEqual(code, 0)
        self.assertFalse([row for row in report["style_hints_revised"] if row["type"] == "punct"])
        code, report = self.audit(before, before[:-1] + " .", ".tex")
        self.assertEqual(code, 0)
        self.assertTrue(any(row["hint"] == "标点前多余空格" for row in report["style_hints_revised"]))

    def test_short_english_term_candidates_retain_relu(self):
        source = self.write("source.md", "After five runs per setting, GELU, ReLU, and ELU performed comparably.")
        _, report = self.run_script("polish_audit.py", "extract", "--text", source, "--lang", "en")
        candidates = {row["term"] for row in report["candidate_terms"]}
        self.assertTrue({"GELU", "ReLU", "ELU"} <= candidates)
        self.assertFalse(any(term.startswith("After") for term in candidates))

    def test_translation_choices_are_exported_and_grounded_in_the_pair(self):
        primary = "处理组接受了低温处理。"
        english = "The treated group received low-temperature treatment."
        case = self.write("case.json", json.dumps({"case_id": "translation-choices", "text": primary}))
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        out.mkdir()
        self.write("out/bilingual.md", f"## S1\n\n{primary}\n\n{english}\n")
        fields = self.write("fields.json", json.dumps({"bilingual": "bilingual.md"}))
        entry = {"pair_id": "S1", "source_excerpt": "处理组", "translated_excerpt": "treated group",
                 "reason": "保留分组的实验含义。"}
        for phrase, expected in (("treated group", 0), ("untreated group", 2)):
            self.write("work/ledger.json", json.dumps({"edits": [], "translation_choices": [
                {**entry, "translated_excerpt": phrase},
            ]}, ensure_ascii=False))
            code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out,
                                      "--result-fields", fields)
            self.assertEqual(code, expected)
            result = json.loads((out / "result.json").read_text(encoding="utf-8"))
            check = result["delivery_checks"]["bilingual"]
            self.assertEqual(check["translation_choices_checked"], 0 if expected else 1)
            self.assertIn(phrase, (out / "edit_ledger.md").read_text(encoding="utf-8"))

    def test_markdown_currency_is_not_math(self):
        _, report = self.audit("The cost per unit was $5 and $8 in groups A and B.",
                               "In groups A and B, the cost per unit was $5 and $8.", ".md")
        self.assertEqual(report["formulas"]["source_count"], 0)
        self.assertEqual(report["formulas"]["revised_count"], 0)
        self.assertFalse(any(f["check"] == "formulas" for f in report["blocking"]))

    def test_sample_size_inequality_flip(self):
        code, report = self.audit("Eligible groups had n ≥ 20 samples.", "Eligible groups had n ≤ 20 samples.")
        self.assertEqual(code, 2)
        self.assertEqual(report["numbers"]["dropped"], ["n≥20samples"])

    def test_confidence_interval_retains_upper_endpoint(self):
        code, report = self.audit("The estimate was 1.20 with 95% CI 0.95–1.42.",
                                  "The estimate was 1.20 with 95% CI 0.95–1.24.")
        self.assertEqual(code, 2)
        self.assertEqual(report["numbers"]["dropped"], ["CI0.95–1.42"])

    def test_latex_equation_environment(self):
        before = r"The fitted model follows \begin{equation}y = ax + b\end{equation}."
        after = before.replace("+ b", "- b")
        code, report = self.audit(before, after, ".tex")
        self.assertEqual(code, 2)
        self.assertEqual(report["blocking"][0]["check"], "formulas")

    def test_inline_source_format_and_tex_output(self):
        source = r"We used \(\alpha+\beta\)."
        case = self.write("case.json", json.dumps({"case_id": "inline-tex", "text": source, "source_format": "tex"}))
        work, out = self.root / "work", self.root / "out"
        _, brief = self.run_script("run_case.py", "init", "--case", case, "--work", work)
        self.assertEqual(len(brief["protected_occurrences"]["formulas"]), 1)
        code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out)
        self.assertEqual(code, 0)
        self.assertEqual((out / "revised.tex").read_text(encoding="utf-8").strip(), source)

    def test_retry_preserves_draft_and_ledger(self):
        case = self.write("case.json", json.dumps({"case_id": "retry", "text": "Samples was measured."}))
        work = self.root / "work"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        draft = self.write("work/revised.md", "Samples were measured.")
        ledger = self.write("work/ledger.json", '{"edits":[{"edit_id":"E01"}]}')
        ledger_before = ledger.read_bytes()
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        self.assertEqual(draft.read_text(encoding="utf-8"), "Samples were measured.")
        self.assertEqual(ledger.read_bytes(), ledger_before)

    def test_bad_ledger_leaves_partial_draft(self):
        case = self.write("case.json", json.dumps({"case_id": "bad-ledger", "text": "Samples were measured."}))
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        self.write("work/ledger.json", '{"edits": [null,')
        code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out)
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((code, result["status"]), (2, "partial"))
        self.assertTrue(result["version_and_boundaries"]["ledger_errors"])
        self.assertTrue(Path(result["outputs"]["revised_text"]).is_file())

    def test_bad_glossary_leaves_partial_audit(self):
        case = self.write("case.json", json.dumps({"case_id": "bad-glossary", "text": "Samples were measured."}))
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        self.write("work/glossary.json", '{"terms":[{"preferred":"a string is not a mapping"}]}')
        code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out)
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((code, result["status"]), (2, "partial"))
        self.assertTrue(result["version_and_boundaries"]["glossary_errors"])
        self.assertTrue(Path(result["outputs"]["audit_report"]).is_file())
        self.assertIsNone(result["outputs"]["glossary"])

    def test_declared_contract_and_materials(self):
        case = self.write("case.json", json.dumps({
            "case_id": "contract", "materials": [{"role": "manuscript", "path": "original.md"}, "guide.md"],
            "output_contract": {"required": ["case_id", "status", "notes_for_author"],
                                "artifacts": ["retained_facts.md", "result.json"]},
        }))
        self.write("original.md", "The measured rate was 3 Hz.")
        self.write("guide.md", "Use concise sentences.")
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out)
        self.assertEqual(code, 2)
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["output_contract_check"]["errors"]), 2)
        fields = self.write("fields.json", json.dumps({"notes_for_author": ["Reviewed the measurement units."]}))
        self.write("out/retained_facts.md", "Rate 3 Hz, original.md line 1.")
        code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out,
                                  "--result-fields", fields)
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((code, result["status"]), (0, "complete"))
        self.assertEqual(result["notes_for_author"], ["Reviewed the measurement units."])
        self.assertEqual(result["output_contract_check"]["errors"], [])

    def test_contract_checks_required_nested_fields_and_declared_types(self):
        contract = {"required": ["author_notes"], "properties": {"author_notes": {
            "type": "object", "required": ["open_issues"], "properties": {"open_issues": {
                "type": "array", "items": {"type": "string"},
            }},
        }}}
        case = self.write("case.json", json.dumps({"case_id": "schema", "text": "The device cooled.",
                                                  "output_contract": contract}))
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        for value, expected in (({}, 2), ({"open_issues": [42]}, 2), ({"open_issues": ["Verify the caption."]}, 0)):
            with self.subTest(value=value):
                fields = self.write("fields.json", json.dumps({"author_notes": value}))
                code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work,
                                          "--out", out, "--result-fields", fields)
                self.assertEqual(code, expected)
                result = json.loads((out / "result.json").read_text(encoding="utf-8"))
                self.assertEqual(result["status"], "partial" if expected else "complete")

    def test_unlogged_sentence(self):
        row = {"edit_id": "E01", "edit_type": "grammar", "source_excerpt": "Samples was heated.",
               "revised_excerpt": "Samples were heated.", "reason": "Subject agreement."}
        code, result = self.verify("Samples was heated. Layers was cooled.", "Samples were heated. Layers were cooled.", [row])
        self.assertEqual((code, result["status"]), (2, "partial"))
        self.assertTrue(result["version_and_boundaries"]["ledger_errors"])

    def test_explicit_missing_manuscript(self):
        case = self.write("case.json", json.dumps({"case_id": "missing", "source": "absent.txt"}))
        self.write("journal-guide.md", "Avoid vague intensifiers.")
        out = self.root / "out"
        res = subprocess.run([sys.executable, str(SCRIPTS / "run_case.py"), "init", "--case", str(case),
                              "--work", str(self.root / "work"), "--out", str(out)], capture_output=True, encoding="utf-8")
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn("Traceback", res.stderr)
        self.assertFalse((self.root / "work/revised.md").exists())
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((result["case_id"], result["status"]), ("missing", "partial"))
        self.assertEqual(result["outputs"], {})

    def test_work_directory_keeps_case_and_source_identity(self):
        case = self.write("case.json", json.dumps({"case_id": "first", "text": "The coating cured."}))
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        other = self.write("other.json", json.dumps({"case_id": "second", "text": "The film cracked."}))
        for current_case, reason in ((other, "different case"), (case, "baseline source changed")):
            with self.subTest(reason=reason):
                if current_case == case:
                    state = json.loads((work / "state.json").read_text(encoding="utf-8"))
                    Path(state["source_path"]).write_text("The sample cooled.", encoding="utf-8")
                res = subprocess.run([sys.executable, str(SCRIPTS / "run_case.py"), "verify",
                                      "--case", str(current_case), "--work", str(work), "--out", str(out)],
                                     capture_output=True, encoding="utf-8")
                self.assertEqual(res.returncode, 1)
                self.assertIn(reason, json.loads(res.stdout)["reason"])
                self.assertFalse((out / "result.json").exists())

    def test_provided_glossary_rejects_drift_without_flagging_preferred_term(self):
        glossary = {"terms": [{"preferred": {"zh": "钙钛矿太阳能电池"}, "variants": ["太阳能电池"]}]}
        self.write("terms.json", json.dumps(glossary, ensure_ascii=False))
        source = "钙钛矿太阳能电池使用了薄膜。太阳能电池使用了玻璃。"
        case = self.write("case.json", json.dumps({"case_id": "terms", "text": source, "glossary": "terms.json"}))
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        code, _ = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out)
        report = json.loads((out / "audit_report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 2)
        self.assertEqual(report["glossary_violations_revised"][0]["positions"], [source.rindex("太阳能电池")])
        revised = "钙钛矿太阳能电池使用了薄膜。钙钛矿太阳能电池使用了玻璃。"
        self.write("work/revised.md", revised)
        row = {"edit_id": "E01", "edit_type": "terminology", "source_excerpt": "太阳能电池使用了玻璃。",
               "revised_excerpt": "钙钛矿太阳能电池使用了玻璃。",
               "reason": "同一器件按术语表统一名称。"}
        self.write("work/ledger.json", json.dumps({"edits": [row]}, ensure_ascii=False))
        code, result = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out)
        self.assertEqual((code, result["status"]), (0, "complete"))

    def test_citation_cannot_move_to_a_different_claim(self):
        for citation, suffix in (("[12]", ".txt"), ("[@study]", ".md"), (r"\cite{study}", ".tex")):
            with self.subTest(citation=citation):
                before = f"The film cracked {citation}. The coating survived."
                after = f"The film cracked. The coating survived {citation}."
                code, report = self.audit(before, after, suffix)
                self.assertEqual(code, 2)
                self.assertTrue(any(f["check"] in ("citations", "bracket_numbers") for f in report["blocking"]))

    def test_repeated_citation_cannot_disappear_from_one_claim(self):
        code, report = self.audit(
            "The film cracked [12]. The coating survived [12].",
            "The film cracked [12]. The coating survived.",
        )
        self.assertEqual(code, 2)
        self.assertEqual(report["bracket_numbers"]["dropped"], ["[12]"])

    def test_split_and_merge_preserve_contract(self):
        one = "Group A reached 12 mg [12], whereas Group B reached 18 mg [13]."
        two = "Group A reached 12 mg [12]. Group B reached 18 mg [13]."
        for before, after in ((one, two), (two, one)):
            with self.subTest(before=before):
                row = {"edit_id": "E01", "edit_type": "structure", "source_excerpt": before,
                       "revised_excerpt": after, "reason": "Recast the sentences, preserving both findings."}
                code, result = self.verify(before, after, [row])
                self.assertEqual(code, 0)
                self.assertEqual(result["status"], "complete")
                self.assertEqual(result["main_result"]["edits_recorded"], 1)

    def test_hedge_authorization_is_local(self):
        source = "甲可能下降。乙可能上升。"
        revised = "甲下降。乙上升。"
        row = {"edit_id": "E01", "edit_type": "hedge_adjust", "source_excerpt": "甲可能下降。",
               "revised_excerpt": "甲下降。", "reason": "任务只授权去掉甲的“可能”。"}
        code, result = self.verify(source, revised, [row], "--allow-hedge-adjust")
        boundaries = result["version_and_boundaries"]
        self.assertEqual(code, 2)
        self.assertEqual([f["edit_id"] for f in boundaries["explained_changes"]], ["E01"])
        self.assertEqual(len(boundaries["unexplained_changes"]), 1)
        self.assertEqual(boundaries["unexplained_changes"][0]["source_spans"][0]["start"], source.rindex("可能"))
        code, result = self.verify(source, "甲下降。乙可能上升。", [row])
        self.assertEqual((code, result["status"]), (2, "partial"))
        code, result = self.verify(source, "甲下降。乙可能上升。", [row], "--allow-hedge-adjust")
        self.assertEqual((code, result["status"]), (0, "complete"))

    def test_added_negation_requires_review(self):
        code, report = self.audit("甲处理后下降。", "甲处理后未下降。")
        self.assertEqual(code, 2)
        self.assertEqual(report["blocking"][0]["revised_spans"][0]["strength"], "negation")

    def test_unit_case_and_statistical_operators_are_preserved(self):
        code, report = self.audit("At 12 mM, the yield increased (p < 0.05).",
                                  "At 12 mm, the yield increased (p > 0.05).")
        self.assertEqual(code, 2)
        self.assertEqual(report["numbers"]["dropped"], ["12mM", "p<0.05"])
        self.assertEqual(report["numbers"]["added"], ["12mm", "p>0.05"])

    def test_ledger_rejects_unrelated_excerpts(self):
        source = "The samples was heated. The coating were tested."
        revised = "The samples were heated. The coating was tested."
        row = {"edit_id": "E01", "edit_type": "grammar", "source_excerpt": "The samples was heated.",
               "revised_excerpt": "The coating was tested.", "reason": "Fix agreement."}
        code, result = self.verify(source, revised, [row])
        self.assertEqual((code, result["status"]), (2, "partial"))
        self.assertTrue(result["version_and_boundaries"]["ledger_errors"])

    def test_a_reason_cannot_waive_a_number_change(self):
        source = "The film reached 12 mg."
        revised = "The film reached 18 mg."
        row = {"edit_id": "E01", "edit_type": "other", "source_excerpt": source,
               "revised_excerpt": revised, "reason": "Changed 12mg to 18mg."}
        code, result = self.verify(source, revised, [row], "--allow-hedge-adjust")
        self.assertEqual((code, result["status"]), (2, "partial"))
        self.assertEqual(result["version_and_boundaries"]["explained_changes"], [])

    def test_suggestions_are_complete_with_original_as_contract_copy(self):
        source = "The samples was heated."
        row = {"edit_id": "E01", "edit_type": "grammar", "source_excerpt": source,
               "reason": "Use 'were' with the plural subject 'samples'."}
        code, result = self.verify(source, "An unrelated working draft.", [row], "--suggestions-only")
        self.assertEqual((code, result["status"]), (0, "complete"))
        self.assertEqual(result["version_and_boundaries"]["delivery_mode"], "suggestions")
        self.assertEqual(Path(result["outputs"]["revised_text"]).read_text(encoding="utf-8"), source)


    def test_pdf_scientific_notation_preserves_values_and_units(self):
        forms = [r'P = 2.27 \(\times\) 10\(^{-13}\)',
                 r'\(P = 2.27 \times 10^{-13}\)', 'P = 2.27 × 10^{−13}', 'P = 2.27 × 10⁻¹³']
        for form in forms:
            code, _ = self.audit('Result: ' + forms[0] + '.', 'Result: ' + form + '.', '.md')
            self.assertEqual(code, 0)
        code, _ = self.audit('Result: ' + forms[0] + '.', 'Result: P = 2.27 × 10^{−12}.', '.md')
        self.assertEqual(code, 2)
        code, _ = self.audit('Value: 1.2 × 10⁻³ Pa.', 'Value: 1.2 × 10^-3 Hz.')
        self.assertEqual(code, 2)

    def test_scientific_values_stay_with_comparators(self):
        source = 'Vina yielded P = 2.27 × 10^{−13}. RF yielded P = 4.45 × 10^{−25}.'
        revised = 'Vina yielded P = 4.45 × 10^{−25}. RF yielded P = 2.27 × 10^{−13}.'
        code, report = self.audit(source, revised, '.md')
        self.assertEqual(code, 2)
        self.assertTrue(report['blocking'])

    def test_contextual_cues_keep_real_claim_changes(self):
        pairs = [('The cut-off is in 2021.', 'The cut-off falls in 2021.'),
                 ('Baselines belong to two categories.', 'Baselines fall into two categories.'),
                 ('See the findings in Extended Data Fig. 4a.', 'See the results in Extended Data Fig. 4a.'),
                 ('RoseTTAFold All-Atom was tested. RoseTTAFold All-Atom succeeded.',
                  'RoseTTAFold All-Atom was tested. It succeeded.')]
        for before, after in pairs:
            self.assertEqual(self.audit(before, after)[0], 0)
        for before, after in [('The rate rises.', 'The rate falls.'),
                              ('The mutation is associated with death.', 'The mutation results in death.'),
                              ('All samples survived.', 'Samples survived.'),
                              ('AF3 outperformed true blind methods.', 'AF3 outperformed blind methods.')]:
            self.assertEqual(self.audit(before, after)[0], 2)

    def test_bilingual_conditional_directions_accept_order_and_reject_reversal(self):
        sys.path.insert(0, str(SCRIPTS))
        from delivery_checks import check_bilingual
        primary = 'Their importance is expected to increase as the error rates decrease.'
        path = self.write('aligned.md', '## S1\n\n' + primary + '\n\n其重要性预计将随误差率降低而增加。')
        self.assertEqual(check_bilingual(primary, path)['status'], 'pass')
        path.write_text('## S1\n\n' + primary + '\n\n其重要性预计将随误差率增加而降低。', encoding='utf-8')
        result = check_bilingual(primary, path)
        self.assertEqual(result['status'], 'review')
        self.assertIn('conditional_direction', [item['check'] for item in result['errors']])

    def test_bilingual_cause_vocabulary_and_stale_translation(self):
        sys.path.insert(0, str(SCRIPTS))
        from delivery_checks import check_bilingual, sync_bilingual
        import hashlib
        primary = 'Errors due to gates.'
        pair_path = self.write('pairs.json', json.dumps({'pairs': [{'id': 'S1', 'translation': '由量子门引起的误差。'}]}))
        out = self.root / 'aligned.md'
        self.assertEqual(sync_bilingual(primary, pair_path, out), ['S1'])
        self.assertEqual(check_bilingual(primary, out)['status'], 'review')
        data = json.loads(pair_path.read_text(encoding='utf-8'))
        data['pairs'][0]['reviewed_primary_sha256'] = hashlib.sha256(primary.encode()).hexdigest()
        pair_path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(sync_bilingual(primary, pair_path, out), [])
        self.assertEqual(check_bilingual(primary, out)['status'], 'pass')
        self.assertEqual(sync_bilingual('Errors due to measurements.', pair_path, out), ['S1'])

    def test_declared_claim_conditions_and_evidence(self):
        sys.path.insert(0, str(SCRIPTS))
        from evidence_checks import check_claims, check_evidence
        old, new = 'AF3 outperformed true blind methods.', 'AF3 outperformed blind methods.'
        claims = [{'source_excerpt': old, 'revised_excerpt': new, 'required_terms': ['true blind']}]
        self.assertEqual(check_claims(old, new, claims)['status'], 'review')
        self.write('evidence.txt', 'The four outcomes are inconclusive from XRD alone.')
        records = [{'path': 'evidence.txt', 'location': 'Correction p. 1', 'quote': 'inconclusive from XRD alone',
                    'target': 'manual re-examination', 'reason': 'Four outcomes remain uncertain.',
                    'status': 'already_applied', 'revised_excerpt': 'inconclusive'}]
        self.assertEqual(check_evidence(records, self.root, 'Four outcomes are inconclusive.')['status'], 'pass')
        records[0]['status'] = 'supports'
        self.assertEqual(check_evidence(records, self.root, 'Four outcomes are inconclusive.')['status'], 'pass')
        self.assertEqual(check_evidence(records, self.root, 'Four outcomes remain uncertain.')['status'], 'review')
        records[0]['status'] = 'source_supported_addition'
        self.assertEqual(check_evidence(records, self.root, 'Four outcomes are inconclusive.')['status'], 'review')
        records[0]['quote'] = 'confirmed successful'
        self.assertEqual(check_evidence(records, self.root, 'Four outcomes are inconclusive.', True)['status'], 'review')


    def test_conditional_clause_moves_without_swapping_roles(self):
        source = "We expect their importance to increase as the error rates decrease."
        equivalent = "We expect that, as the error rates decrease, their importance will increase."
        reversed_roles = "We expect that, as their importance decreases, the error rates will increase."
        self.assertEqual(self.audit(source, equivalent)[0], 0)
        self.assertEqual(self.audit(source, reversed_roles)[0], 2)

    def test_fixed_context_can_move_but_numeric_changes_stay_blocking(self):
        source = "We trained the model using the cut-off of 30 September 2019."
        equivalent = "Using the cut-off of 30 September 2019, we trained the model."
        self.assertEqual(self.audit(source, equivalent)[0], 0)
        self.assertEqual(self.audit(source, equivalent.replace("2019", "2021"))[0], 2)

    def test_condition_move_with_unchanged_figure_pointer(self):
        source = "The cell operated at 200 mA in 0.1 M electrolyte (Fig. 3e)."
        equivalent = "In 0.1 M electrolyte, the cell operated at 200 mA (Fig. 3e)."
        self.assertEqual(self.audit(source, equivalent)[0], 0)
        for altered in (equivalent.replace("0.1 M", "0.2 M"),
                        equivalent.replace("the cell", "the reference cell"),
                        equivalent.replace("Fig. 3e", "Fig. 3f")):
            with self.subTest(revised=altered):
                self.assertEqual(self.audit(source, altered)[0], 2)

    def test_verify_requires_evidence_for_added_numbers_and_blocks_replacements(self):
        original = "The archive extends to 3.75 days."
        evidence = "Evaluations end at 3.5 days."
        case = self.write("case.json", json.dumps({"case_id": "edition", "text": original,
                                                   "allow_fact_additions": True}))
        self.write("evidence.txt", evidence)
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        for revised, excerpt, evidence_path, expected in (
            (original + " " + evidence, evidence, "evidence.txt", 0),
            (original + " Evaluations end at 3.25 days.", "Evaluations end at 3.25 days.", "evidence.txt", 2),
            ("The archive extends to 3.5 days.", "The archive extends to 3.5 days.", "evidence.txt", 2),
            (original + " " + evidence, evidence, "work/revised.md", 2),
        ):
            with self.subTest(revised=revised, evidence_path=evidence_path):
                self.write("work/revised.md", revised)
                ledger = {"edits": [{"edit_id": "E1", "edit_type": "structure", "source_excerpt": original,
                                    "revised_excerpt": revised, "reason": "Explain the distinction between the bounds."}],
                          "evidence_records": [{"status": "source_supported_addition", "path": evidence_path,
                                                "quote": evidence, "location": "Methods", "target": "Evaluation bound",
                                                "reason": "The Methods report the evaluation bound.",
                                                "revised_excerpt": excerpt}]}
                self.write("work/ledger.json", json.dumps(ledger))
                code, result = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out)
                self.assertEqual(code, expected)
                self.assertFalse(result["ledger_errors"])
                if expected == 0:
                    details = json.loads((out / "result.json").read_text(encoding="utf-8"))["version_and_boundaries"]
                    self.assertEqual(details["explained_changes"][0]["evidence_record_indices"], [0])

    def test_verify_pairs_moved_condition_with_unchanged_role_and_quantity(self):
        source = "We evaluated the test cell at 200 mA, maintaining a voltage of −3.5 V in 0.1 M electrolyte."
        revised = "In 0.1 M electrolyte, we evaluated the test cell at 200 mA. The voltage remained at −3.5 V."
        case = self.write("case.json", json.dumps({"case_id": "movement", "text": source}))
        self.write("evidence.txt", source)
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        for candidate, expected in (
            (revised, 0), (revised.replace("0.1 M", "0.2 M"), 2),
            (revised.replace("test cell", "reference cell"), 2),
            ("The reference cell used 0.1 M electrolyte. We evaluated the test cell at 200 mA. "
             "The voltage remained at −3.5 V.", 2),
            ("The reference cell used 0.1 M electrolyte, whereas we evaluated the test cell at 200 mA. "
             "The voltage remained at −3.5 V.", 2),
        ):
            with self.subTest(revised=candidate):
                self.write("work/revised.md", candidate)
                record = {"status": "supports", "path": "evidence.txt", "quote": source, "location": "Methods",
                          "target": "Electrolyte assigned to the test cell", "reason": "The condition is unchanged.",
                          "relocated_condition": "0.1 M electrolyte", "condition_anchors": ["test cell", "200 mA"],
                          "source_excerpt": source, "revised_excerpt": candidate}
                edit = {"edit_id": "E1", "edit_type": "long_sentence_split", "source_excerpt": source,
                        "revised_excerpt": candidate, "reason": "Separate the test setup from its outcome."}
                self.write("work/ledger.json", json.dumps({"edits": [edit], "evidence_records": [record]}))
                code, result = self.run_script("run_case.py", "verify", "--case", case, "--work", work, "--out", out)
                self.assertEqual(code, expected)
                self.assertFalse(result["ledger_errors"])
                if expected == 0:
                    details = json.loads((out / "result.json").read_text(encoding="utf-8"))["version_and_boundaries"]
                    self.assertEqual([x["resolution"] for x in details["explained_changes"]],
                                     ["condition_relocation", "condition_relocation"])

    def test_pdf_mode_distinguishes_inline_reference_and_statistic(self):
        before = self.write("source.md", "The method is outlined elsewhere17,37. The test gave P = 2.27 × 10−13.")
        after = self.write("revision.md", "The method is outlined elsewhere ^{17,37}. The test gave P = 2.27 × 10⁻¹³.")
        options = ("compare", "--source", before, "--revised", after, "--pdf-extracted")
        self.assertEqual(self.run_script("polish_audit.py", *options)[0], 0)
        after.write_text("The method is outlined elsewhere ^{17,38}. The test gave P = 2.27 × 10⁻¹³.",
                         encoding="utf-8")
        code, report = self.run_script("polish_audit.py", *options)
        self.assertEqual(code, 2)
        self.assertTrue(any(finding["check"] == "citations" for finding in report["blocking"]))

    def test_bilingual_quantities_can_move_with_their_objects(self):
        sys.path.insert(0, str(SCRIPTS))
        from delivery_checks import check_bilingual
        primary = "We estimate 1/Λ for the 72-qubit processor."
        aligned = self.write("bilingual.md", f"## S1\n\n{primary}\n\n我们估计72比特处理器的1/Λ。")
        self.assertEqual(check_bilingual(primary, aligned)["status"], "pass")
        aligned.write_text(f"## S1\n\n{primary}\n\n我们估计1比特处理器的72/Λ。", encoding="utf-8")
        result = check_bilingual(primary, aligned)
        self.assertIn("quantity_binding", [error["check"] for error in result["errors"]])

    def test_original_task_requires_real_bilingual_and_correction_artifacts(self):
        case = self.write("case.json", json.dumps({"case_id": "delivery", "text": "The rate rose.",
                                                 "correction_items": ["E1", "E2"]}))
        self.write("task.md", "5. 交付：英文稿（\x60revised.md\x60）、\x60bilingual.md\x60、\x60correction_check.md\x60。\n")
        work, out = self.root / "work", self.root / "out"
        self.run_script("run_case.py", "init", "--case", case, "--work", work)
        flags = ("verify", "--case", case, "--work", work, "--out", out)
        code, summary = self.run_script("run_case.py", *flags)
        self.assertEqual(code, 2)
        self.assertEqual(summary["contract_errors"], 2)
        self.write("out/bilingual.md", "## S1\n\nThe rate rose.\n\n速率上升。")
        correction = self.write("out/correction_check.md",
                                "| ID | 原措辞 | 采用措辞 | 更正依据 | 页码 |\n"
                                "|---|---|---|---|---|\n| E1 | A | B | Notice | p. 1 |\n")
        code, summary = self.run_script("run_case.py", *flags)
        self.assertEqual(code, 2)
        self.assertTrue(summary["delivery_review"])
        correction.write_text(correction.read_text(encoding="utf-8") + "| E2 | C | D | Notice | p. 2 |\n", encoding="utf-8")
        self.assertEqual(self.run_script("run_case.py", *flags)[0], 0)


if __name__ == "__main__":
    unittest.main()
