"""Regression tests for task compliance, evidence scope and writing-review gates."""

import copy
import json
from pathlib import Path
import shutil
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import audit_rules as A
import evidence as E
import introlib as L
import pdf_index as P
import quality as Q
import run_case as C
import scratch
import compare as B


class BaseCase(unittest.TestCase):
    """Shared scaffolding.

    Uses `scratch.make_scratch` rather than `tempfile.TemporaryDirectory`: under a
    Windows restricted-token sandbox the 0700 directory `mkdtemp` creates is not
    writable by the sandbox token, which made every test fail for reasons that had
    nothing to do with the behaviour under test.
    """

    def setUp(self):
        self._scratch = scratch.make_scratch("intrograph_test_")
        self.root = Path(self._scratch)
        self.input = self.root / "input"
        shutil.copytree(ROOT / "examples/input", self.input)
        self.work, self.out = self.root / "work", self.root / "out"

    def tearDown(self):
        scratch.cleanup(self._scratch)

    def plan(self):
        self.case = C.load_case(str(self.input))
        self.ctx = C.stage_plan(self.case, str(self.input), str(self.work), str(self.out))
        for path in (ROOT / "examples/ledgers").glob("*.json"):
            shutil.copy2(path, self.work / "ledgers" / path.name)
        shutil.copy2(ROOT / "examples/fixtures/draft_good.md", self.work / "draft.md")
        self.ctx = C._rebuild_ctx(self.case, str(self.input), str(self.work))
        C._load_draft(self.ctx)
        A.resolve_draft(self.ctx)
        return self.ctx


class DeliveryTests(BaseCase):
    def test_related_work_paragraph_count_respects_scoped_instructions(self):
        draft = "## Related Work\n\nSeveral studies compared these methods."
        cases = [
            ("Introduction 与 Related Work，各一段。", draft, []),
            ("Write Related Work in exactly one paragraph.", draft, []),
            ("Introduction 一段，Related Work 自定。", draft, ["related_work_too_thin"]),
            ("相关工作一段以上。", draft, ["related_work_too_thin"]),
            ("不要把相关工作写成一段。", draft, ["related_work_too_thin"]),
            ("Do not write Related Work in one paragraph.", draft, ["related_work_too_thin"]),
            ("Write the related work.", draft, ["related_work_too_thin"]),
            ("相关工作写成一段。", draft + "\n\nLater studies measured variability.", ["related_work_paragraph_count"]),
            ("相关工作写成一段。", "## Background\n\nContext.", ["part_missing"]),
        ]
        for task, text, expected in cases:
            with self.subTest(task=task, text=text):
                ctx = {"draft": L.parse_draft(text, "en"), "required_parts": ["related_work"],
                       "requirements": Q.requirements({}, task)}
                self.assertEqual([f["code"] for f in A.r14_structure(ctx).result()["findings"]], expected)

    def test_citation_style_audits_export_without_masking_unconverted_markers(self):
        ctx = self.plan()
        ctx["intent"]["mode"] = "create"
        ctx["target_citation_style"] = "numeric"
        for key, preserve, expected in (("kipf2017gcn", False, False),
                                        ("missing-reference", False, True), ("kipf2017gcn", True, True)):
            with self.subTest(key=key, preserve=preserve):
                ctx["requirements"]["preserve_numbering"] = preserve
                (self.work / "draft.md").write_text("## Related Work\n\nPrior results [@%s]." % key, encoding="utf-8")
                working = C.stage_audit(self.case, ctx, str(self.work), str(self.out))
                def mismatched(report):
                    return any(f["code"] == "citation_style_mismatch" for rule in report["checks"]
                               if rule["id"] == "R17" for f in rule["findings"])
                self.assertTrue(mismatched(working))
                C.stage_finalize(self.case, ctx, str(self.work), str(self.out), working)
                final = json.loads((self.out / "audit_report.json").read_text(encoding="utf-8"))
                self.assertEqual(mismatched(final), expected)
                clean = (self.out / "introduction_related_work.md").read_text(encoding="utf-8")
                self.assertIn("[@%s]" % key if expected else "[1]", clean)

    def test_declared_jats_keeps_unpaginated_ids_and_separate_reference_numbers(self):
        xml = """<article><front><article-meta><title-group><article-title>Optics report</article-title>
        </title-group></article-meta></front><body><sec id="s1"><title>Results</title><p>Observed drift.</p>
        <fig id="f1"><label>Figure 1</label><caption>Two scans.</caption></fig></sec></body><back><ref-list>
        <ref id="bib3"><label>3</label><element-citation><article-title>Prior scans</article-title>
        <year>2019</year></element-citation></ref><ref id="bib9"><label>9</label><element-citation>
        <article-title>Prior lenses</article-title><year>2021</year></element-citation></ref>
        </ref-list></back></article>"""
        idx = C._parse_document({"ext": ".xml", "path": "optics.xml", "text": xml})
        self.assertEqual(idx["path"], "optics.xml")
        self.assertEqual(idx["title"], "Optics report")
        self.assertEqual([s["number"] for s in idx["sections"]], ["jats:s1", "jats:f1"])
        self.assertFalse(any("page" in s for s in idx["sections"]))
        self.assertEqual([(r["reflist_number"], r["title"], r["year"]) for r in idx["reflist"]],
                         [(3, "Prior scans", 2019), (9, "Prior lenses", 2021)])

    def test_task_heading_case_id_survives_fresh_finalize(self):
        (self.input / "case.json").unlink()
        (self.input / "task.md").write_text(
            "# R42-COAST｜Research introduction\n\nWrite an English research introduction.\n"
            "\n```yaml\ncase_id: SAMPLE-1\n```\n\n> Case ID: EXAMPLE-2\n",
            encoding="utf-8",
        )
        ctx = self.plan()
        intake = json.loads((self.work / "intake.json").read_text(encoding="utf-8"))
        planned = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        state = json.loads((self.work / "state.json").read_text(encoding="utf-8"))
        self.assertEqual("R42-COAST", intake["case_id"])
        self.assertEqual("R42-COAST", planned["case_id"])
        self.assertEqual("R42-COAST", state["case_id"])
        self.assertEqual(L.parse_manuscript(L.read_text(str(self.input / "manuscript.md")))["title"],
                         ctx["manuscript"]["title"])
        case = C.load_case(str(self.input))
        fresh = C._rebuild_ctx(case, str(self.input), str(self.work))
        audit = C.stage_audit(case, fresh, str(self.work), str(self.out))
        result = C.stage_finalize(case, fresh, str(self.work), str(self.out), audit)
        self.assertEqual("R42-COAST", result["case_id"])

    def test_case_id_uses_explicit_json_then_label_then_directory(self):
        task_path = self.input / "task.md"
        task_path.unlink()
        task_path = self.input / "task.txt"
        task_path.write_text("Case ID: coastal-sands\nWrite the introduction.", encoding="utf-8")
        case_path = self.input / "case.json"
        case_path.write_text('{"case_id": "explicit-case"}', encoding="utf-8")
        self.assertEqual("explicit-case", C.load_case(str(self.input))["case_id"])
        case_path.unlink()
        self.assertEqual("coastal-sands", C.load_case(str(self.input))["case_id"])
        task_path.write_text("Write the case_id field in the result.", encoding="utf-8")
        self.assertEqual(self.input.name, C.load_case(str(self.input))["case_id"])

    def test_fresh_finalize_rebuilds_citations_and_replaces_manual_appendix(self):
        self.plan()
        draft_path = self.work / "draft.md"
        text = draft_path.read_text(encoding="utf-8")
        draft_path.write_text(text + "\n## References\n\n[999] Unused manual entry.\n", encoding="utf-8")
        audit = C.stage_audit(self.case, self.ctx, str(self.work), str(self.out))
        fresh = C._rebuild_ctx(self.case, str(self.input), str(self.work))
        result = C.stage_finalize(self.case, fresh, str(self.work), str(self.out), audit)
        self.assertGreater(len(result["references_used"]), 0)
        self.assertTrue(all(item["ref_ids"] for item in result["citation_map"]))
        primary = (self.out / result["artifacts"]["primary_delivery"]).read_text(encoding="utf-8")
        self.assertEqual(primary.count("## References"), 1)
        self.assertNotIn("Unused manual entry", primary)

    def test_stale_review_cannot_export_any_former_claims(self):
        ctx = self.plan()
        C.write_json(str(self.work / "review.json"), {
            "draft_sha256": "first-draft",
            "paragraphs": [{"facts": [{"claim": "Prior wording", "source": {"excerpt": "Old evidence"}}]}],
        })
        mapping = Q.delivery_sources(ctx, "Prior wording was retained in this revision.")
        self.assertEqual(mapping["claims"], [])
        self.assertEqual(mapping["review_state"], "stale")

    def test_correction_source_keeps_its_own_caption_and_page(self):
        ctx = self.plan()
        correction = str(self.input / "correction.pdf")
        excerpt = "The horizontal axis denotes repetitions."
        ctx["manuscript"]["other_documents"] = [{
            "path": correction, "material_role": "correction", "text": excerpt,
            "sections": [{"number": "pdf-p001-c1-b001", "level": 3, "title": "Fig. 3",
                          "page": 1, "column": 1, "caption": "Fig. 3", "text": excerpt}],
        }]
        ctx["draft"] = L.parse_draft("## Background\n\n" + excerpt, "en")
        review = Q.review_template(ctx)
        source = {"source_file": correction, "locator_type": "figure", "locator": "Fig. 3a",
                  "excerpt": excerpt, "applies_to": "Figure 3a x-axis", "page": 1}
        review["paragraphs"][0].update(verdict="supported",
                                      facts=[{"claim": excerpt, "source": source}])
        C.write_json(str(self.work / "review.json"), review)
        record = Q.delivery_sources(ctx, excerpt)["claims"][0]
        self.assertEqual(record["source"]["source_file"], correction)
        self.assertEqual(record["page"], 1)
        self.assertFalse(Q.source_excerpt(ctx, dict(source, page=2)))
        self.assertFalse(Q.source_excerpt(ctx, dict(source, applies_to="")))

    def test_prose_count_excludes_metadata_references_and_formula_tokens(self):
        text = ("# Introduction and Related Work\n\n*Revision v1 — delivery metadata.*\n\n"
                "## Background\n\nWe use $O(n^2 \\cdot d)$ attention [1].\n\n"
                "## References\n\n[1] A long reference entry.\n")
        counts, _ = Q.validate_length(L.parse_draft(text, "en"), [])
        self.assertEqual(counts["words"], 4)

    def test_evidence_note_is_an_appendix_only_as_a_separate_label(self):
        body = "## Introduction\n\nOur evidence notes reveal drift.\n"
        for heading in ("### Evidence note", "**证据定位**"):
            counts, _ = Q.validate_length(L.parse_draft(body + "\n" + heading + "\nTable two.", "en"), [])
            self.assertEqual(counts["words"], 5)

    def test_chinese_bibliography_heading_preserves_prose_mentions(self):
        paragraph = "我们从文献表提取了题录。文献表中的年份只用于对照。"
        body = "## 引言\n\n" + paragraph
        for heading in ("### 文献表", "**文献表**"):
            draft = L.parse_draft(body + "\n\n" + heading + "\n\n[1] 杜等. 参考池校准.", "zh")
            self.assertEqual([row["text"] for row in draft["paragraphs"]], [paragraph])
            self.assertEqual(Q.validate_length(draft, [])[0]["characters"], len(paragraph))

    def test_nearest_method_cannot_be_supplied_only_as_ablation(self):
        ctx = self.plan()
        ctx["effective_task"] = "Compare the nearest pretraining approaches."
        review = Q.review_template(ctx)
        review["direct_comparisons"] = [{"role": "ablation", "work": "internal control"}]
        C.write_json(str(self.work / "review.json"), review)
        result = Q.semantic_review(ctx)
        self.assertTrue(any("最接近" in issue for issue in result["issues"]))

    def test_nearest_method_exception_needs_substantive_reason(self):
        ctx = self.plan()
        ctx["effective_task"] = "Compare the closest prior method."
        review = Q.review_template(ctx)
        source = {"locator_type": "section", "locator": "3",
                  "excerpt": "The selection budget is the only new hyperparameter."}
        for reason, expected_issue in ((" ", True), ("The section specifies no closest baseline.", False)):
            review["direct_comparisons"] = [{"not_specified_reason": reason, "source": source}]
            C.write_json(str(self.work / "review.json"), review)
            self.assertEqual(any("最接近" in issue for issue in Q.semantic_review(ctx)["issues"]), expected_issue)

    def test_direct_comparison_must_appear_in_related_work_body(self):
        ctx = self.plan()
        review = Q.review_template(ctx)
        review["direct_comparisons"] = [{"work": "GPT", "role": "prior_work",
                                         "draft_excerpt": "GPT is the closest prior method.",
                                         "source": {}}]
        C.write_json(str(self.work / "review.json"), review)
        self.assertTrue(any("相关工作正文" in issue for issue in Q.semantic_review(ctx)["issues"]))

    def test_word_count_treats_decimal_measurements_as_single_words(self):
        for text, words in (("The deviation was 0.34.", 4), ("0.34 and 0.30", 3),
                            ("We measured 3. Four remained.", 5)):
            counts, _ = Q.validate_length(L.parse_draft("## Introduction\n\n" + text, "en"), [])
            self.assertEqual(counts["words"], words)
            self.assertEqual(counts["characters"], len(text.replace(" ", "")))

    def test_word_ranges_in_chinese_editor_instructions(self):
        req = Q.requirements({}, "成稿 85–95 个英文词；仪器工作范围 16–32 Hz。")
        self.assertEqual(req["length"], [
            {"min": 85, "max": 95, "unit": "words", "source": "task.md"}])

    def test_both_task_files_and_local_scope(self):
        (self.input / "task.md").write_text("Only revise the Research Gap. Preserve citation numbering. 80-120 words.", encoding="utf-8")
        case = json.loads((self.input / "case.json").read_text(encoding="utf-8"))
        case["task"] = "Revise the introduction."
        case.pop("length_limit")
        (self.input / "case.json").write_text(json.dumps(case), encoding="utf-8")
        ctx = self.plan()
        self.assertEqual(ctx["required_parts"], ["gap"])
        self.assertIn("Preserve", ctx["effective_task"])
        self.assertTrue(ctx["requirements"]["preserve_numbering"])

    def test_short_output_is_an_error(self):
        ctx = self.plan()
        ctx["draft"] = L.parse_draft("<!-- part:background -->\nA short paragraph.\n<!-- /part:background -->", "en")
        codes = {row["code"] for row in A.r14_structure(ctx).findings}
        self.assertIn("length_out_of_range", codes)

    def test_length_keeps_prose_after_grouped_citations(self):
        draft = L.parse_draft(
            "<!-- part:background -->\n"
            "Prior work (Peters et al., 2018a; Radford et al., 2018) "
            "used distinct objectives in the same setting [3].\n"
            "<!-- /part:background -->",
            "en",
        )
        counts, failures = Q.validate_length(draft, [{"unit": "words", "min": 9, "max": 9}])
        self.assertEqual(counts["words"], 9)
        self.assertEqual(failures, [])

    def test_reviewed_metric_needs_current_source_and_matching_value(self):
        ctx = self.plan()
        claim = "The method improves accuracy by 11.3% [1]."
        ctx["draft"] = L.parse_draft("## Related Work\n\n" + claim, "en")
        A.resolve_draft(ctx)
        review = Q.review_template(ctx)
        source = {"locator_type": "result", "locator": "abstract",
                  "excerpt": "GCP improves accuracy by 11.3% over the strongest self-supervised baseline"}
        review["paragraphs"][0].update(verdict="supported", facts=[{
            "claim": "improves accuracy by 11.3%", "source": source,
        }])
        C.write_json(str(self.work / "review.json"), review)
        self.assertFalse(A.r13_number_provenance(ctx).findings)
        source["excerpt"] = "improves accuracy by 13.1%"
        C.write_json(str(self.work / "review.json"), review)
        self.assertIn("metric_source_needs_review", [f["code"] for f in A.r13_number_provenance(ctx).findings])

    def test_related_work_scope_skips_contribution_requirement(self):
        ctx = self.plan()
        ctx["required_parts"] = ["related_work"]
        ctx["ledgers"]["contributions"]["contributions"] = []
        self.assertFalse(A.r12_contribution_evidence(ctx).findings)
        self.assertFalse(A.r18_abstract_metrics(ctx).findings)

    def test_section_range_is_not_a_measurement_after_clause_split(self):
        text = "The system is described in Sections 1.1 and 1.2, and took 1.2 hours to train."
        self.assertEqual([item[0] for item in E.measurements(text)], ["1.2|h"])

    def test_null_required_field_is_partial(self):
        self.plan()
        self.case["output_contract"]["required"].append("revision_diff")
        C.write_json(str(self.work / "contract_values.json"), {"revision_diff": None})
        report = C.stage_audit(self.case, self.ctx, str(self.work), str(self.out))
        result = C.stage_finalize(self.case, self.ctx, str(self.work), str(self.out), report)
        self.assertEqual(result["status"]["state"], "partial")
        self.assertIn("revision_diff", result["inputs"]["contract_filling"]["unfilled"])

    def test_secondary_paper_does_not_supply_own_results(self):
        case = json.loads((self.input / "case.json").read_text(encoding="utf-8"))
        case["manuscript"] = "manuscript.md"
        case["materials"].append({"path": "secondary.md", "kind": "reference_paper"})
        (self.input / "case.json").write_text(json.dumps(case), encoding="utf-8")
        (self.input / "secondary.md").write_text("# Secondary paper\n\n## 4 Experiments\n\nTable 9 reports accuracy 99.9%.", encoding="utf-8")
        ctx = self.plan()
        self.assertNotIn("99.9|%", ctx["manuscript"]["numbers"])
        ctx["ledgers"]["contributions"]["contributions"] = [{
            "contribution_id": "C1", "text": "Result", "evidence": [{
                "locator_type": "table", "locator": "Table 9", "source_file": str(self.input / "secondary.md")}]}]
        self.assertIn("evidence_source_wrong_document", {row["code"] for row in A.r12_contribution_evidence(ctx).findings})

    def test_frozen_review_rejected_after_edit(self):
        ctx = self.plan()
        review = Q.review_template(ctx)
        C.write_json(str(self.work / "review.json"), review)
        ctx["draft"]["text"] += "\nEdited."
        self.assertIn("正文已修改", Q.semantic_review(ctx)["issues"][0])

    def test_comparison_words_do_not_complete_review(self):
        ctx = self.plan()
        review = Q.review_template(ctx)
        for row in review["paragraphs"]:
            row.update(verdict="supported", rationale="Compared the evidence",
                       sources=[{"locator_type": "section", "locator": "3",
                                 "excerpt": "The selection budget is the only new hyperparameter."}])
        C.write_json(str(self.work / "review.json"), review)
        self.assertTrue(any("共同维度" in issue for issue in Q.semantic_review(ctx)["issues"]))

    def test_candidates_independent_of_must_cite(self):
        ctx = self.plan()
        ctx["ledgers"]["refs"]["entries"] = []
        ids = {item["ref_id"] for item in Q.coverage_candidates(ctx)}
        self.assertIn("R0001", ids)
        self.assertIn("R0002", ids)

    def test_new_draft_renumbers_but_revision_preserves(self):
        ctx = self.plan()
        Q.renumber(ctx)
        self.assertEqual(L.parse_citations(ctx["render_text"])[0]["nums"], [1])
        self.assertEqual(ctx["renumbering"]["2"], 1)
        ctx.pop("render_text")
        ctx["intent"]["mode"] = "revise"
        Q.renumber(ctx)
        self.assertNotIn("render_text", ctx)

    def gap_record(self, ctx, coverage):
        return {"gap_id": "PG1", "scope": "reviewed molecular studies",
                "needed_conditions": ["same_label_budget", "compute_comparison"],
                "tested_conditions": ["same_label_budget", "compute_comparison"],
                "missing_evidence": "performance and compute evaluated together",
                "actual_test": "low-label experiments with compute measurements",
                "coverage": coverage, "rationale": "The source reports both quantities.",
                "sources": [{"locator_type": "result", "locator": "abstract",
                             "excerpt": "reduces pretraining cost by 62.4%"}]}

    def test_gap_covered(self):
        ctx = self.plan()
        row = self.gap_record(ctx, "covered")
        C.write_json(str(self.work / "review.json"), {"draft_sha256": L.sha256_text(ctx["draft"]["text"]), "gap_assessments": [row]})
        self.assertTrue(Q.gap_assessments(ctx)[0]["valid"])

    def test_covered_gap_needs_whole_nonempty_condition_labels(self):
        ctx = self.plan()
        review = Q.review_template(ctx)
        gap = self.gap_record(ctx, "covered")
        review["gap_assessments"] = [gap]
        for needed, tested in (("North to South", "South to North"), ([" "], [" "])):
            gap.update(needed_conditions=needed, tested_conditions=tested)
            C.write_json(str(self.work / "review.json"), review)
            self.assertFalse(Q.gap_assessments(ctx)[0]["valid"])

    def test_gap_unresolved_abstract_does_not_cover(self):
        ctx = self.plan()
        row = self.gap_record(ctx, "unresolved")
        C.write_json(str(self.work / "review.json"), {"draft_sha256": L.sha256_text(ctx["draft"]["text"]), "gap_assessments": [row]})
        self.assertFalse(Q.gap_assessments(ctx)[0]["valid"])

    def test_partial_gap_requires_narrowed_prose(self):
        ctx = self.plan()
        row = self.gap_record(ctx, "partial")
        row.update(remaining_limits="cross-domain tests absent", revised_claim="The evidence is restricted to same-domain ablation.")
        C.write_json(str(self.work / "review.json"), {"draft_sha256": L.sha256_text(ctx["draft"]["text"]), "gap_assessments": [row]})
        self.assertIn("gap_revision_not_in_draft", {item["code"] for item in A.r11_gap_filled(ctx).findings})

    def test_mismatched_gap_evidence_stays_partial(self):
        ctx = self.plan()
        row = self.gap_record(ctx, "covered")
        row["sources"][0]["excerpt"] = "Cross-domain performance improves by 62.4%."
        C.write_json(str(self.work / "review.json"), {"draft_sha256": L.sha256_text(ctx["draft"]["text"]), "gap_assessments": [row]})
        self.assertFalse(Q.gap_assessments(ctx)[0]["valid"])

    def test_same_domain_cannot_mark_cross_domain_covered(self):
        ctx = self.plan()
        row = self.gap_record(ctx, "covered")
        row["needed_conditions"] = ["cross_domain"]
        row["tested_conditions"] = ["same_domain_ablation"]
        C.write_json(str(self.work / "review.json"), {"draft_sha256": L.sha256_text(ctx["draft"]["text"]), "gap_assessments": [row]})
        self.assertFalse(Q.gap_assessments(ctx)[0]["valid"])


class ContractCompletenessTests(BaseCase):
    """Leak 1: a required field that exists but carries nothing is not delivered."""

    def _finalize(self):
        report = C.stage_audit(self.case, self.ctx, str(self.work), str(self.out))
        return C.stage_finalize(self.case, self.ctx, str(self.work), str(self.out), report)

    def test_whitespace_only_field_is_unfilled(self):
        self.plan()
        self.case["output_contract"]["required"].append("revision_diff")
        C.write_json(str(self.work / "contract_values.json"), {"revision_diff": "   \n\t "})
        result = self._finalize()
        self.assertIn("revision_diff", result["inputs"]["contract_filling"]["unfilled"])
        self.assertEqual(result["status"]["state"], "partial")

    def test_empty_list_field_is_unfilled(self):
        self.plan()
        self.case["output_contract"]["required"].append("revision_diff")
        C.write_json(str(self.work / "contract_values.json"), {"revision_diff": []})
        self.assertIn("revision_diff", self._finalize()["inputs"]["contract_filling"]["unfilled"])

    def test_undeclared_contract_value_is_not_injected(self):
        self.plan()
        C.write_json(str(self.work / "contract_values.json"), {"invented_extra": "some text"})
        result = self._finalize()
        self.assertNotIn("invented_extra", result)
        self.assertNotIn("invented_extra", result["inputs"]["contract_filling"]["declared"])

    def test_nested_contract_blank_subfield_is_unfilled(self):
        self.plan()
        self.case["output_contract"] = {
            "required": ["evidence"],
            "properties": {"evidence": {"required": ["locator", "excerpt"]}},
        }
        result = self._finalize()
        filling = result["inputs"]["contract_filling"]
        self.assertIn("evidence", filling["unfilled"])
        self.assertEqual(sorted(filling["nested_unfilled"]["evidence"]), ["excerpt", "locator"])

    def test_contract_provenance_records_where_each_field_came_from(self):
        self.plan()
        result = self._finalize()
        provenance = result["inputs"]["contract_filling"]["provenance"]
        for name in result["inputs"]["contract_filling"]["declared"]:
            self.assertIn(provenance[name], ("result", "alias", "contract_values.json", "empty"))

    def test_table_only_delivery_has_no_prose(self):
        """A complete ledger set with an empty body must not look finished."""
        self.plan()
        (self.work / "draft.md").write_text(
            "<!-- part:background -->\n<!-- /part:background -->\n"
            "<!-- part:related_work -->\n<!-- /part:related_work -->\n"
            "<!-- part:gap -->\n<!-- /part:gap -->\n"
            "<!-- part:contributions -->\n<!-- /part:contributions -->\n", encoding="utf-8")
        self.ctx = C._rebuild_ctx(self.case, str(self.input), str(self.work))
        C._load_draft(self.ctx)
        A.resolve_draft(self.ctx)
        result = self._finalize()
        self.assertNotEqual(result["status"]["state"], "success")
        self.assertTrue(any("正文尚无可交付的文字" in item for item in result["status"]["limits"]))

    def test_prose_gap_detected_for_stub_sections(self):
        """The prose gate is what stops 'ledgers done, sections empty' being success."""
        ctx = self.plan()
        res = {"result": {"parts": {name: {"present": True, "text": "Only a stub."}
                                    for name in L.PART_ORDER}},
               "introduction_related_work": "Only a stub."}
        gaps = C._prose_gaps(ctx, res)
        self.assertEqual(len(gaps), len(L.PART_ORDER))
        self.assertTrue(all("不足一段成文文字" in gap for gap in gaps))

    def test_prose_gap_detected_for_missing_part(self):
        ctx = self.plan()
        res = {"result": {"parts": {"background": {"present": True, "text": "x" * 400}}},
               "introduction_related_work": "x" * 400}
        gaps = C._prose_gaps(ctx, res)
        self.assertTrue(any("related_work" in gap for gap in gaps))

    def test_prose_does_not_require_200_characters_in_each_part(self):
        ctx = self.plan()
        paragraph = "采用不同材料分别调控润湿性和电子输运，可以检验这两项约束能否同时满足。"
        ctx["required_parts"] = ["gap"]
        res = {"result": {"parts": {"gap": {"present": True, "text": "## 研究空白\n\n" + paragraph}}},
               "introduction_related_work": paragraph}
        self.assertEqual(C._prose_gaps(ctx, res), [])


class CitationDeliveryTests(BaseCase):
    def finalize(self):
        report = C.stage_audit(self.case, self.ctx, str(self.work), str(self.out))
        return C.stage_finalize(self.case, self.ctx, str(self.work), str(self.out), report)

    def test_renumbered_primary_delivery_includes_all_references(self):
        self.plan()
        result = self.finalize()
        target = self.out / result["artifacts"]["primary_delivery"]
        self.assertEqual(target.name, "introduction_with_references.md")
        combined = target.read_text(encoding="utf-8")
        bibliography = (self.out / "refs_cited.txt").read_text(encoding="utf-8").strip()
        self.assertTrue(combined.startswith(result["introduction_related_work"].rstrip()))
        self.assertTrue(combined.endswith(bibliography + "\n"))
        self.assertEqual(result["result"]["citation_delivery"]["original_to_output_numbers"],
                         result["result"]["original_to_output_numbers"])

    def test_revision_keeps_section_as_primary_delivery(self):
        self.plan()
        self.ctx["intent"]["mode"] = "revise"
        result = self.finalize()
        self.assertEqual(result["artifacts"]["primary_delivery"], "introduction_related_work.md")
        self.assertEqual(result["result"]["original_to_output_numbers"], {})

    def test_gbt_ranges_keep_bibliography_and_prose_count_in_sync(self):
        ctx = self.plan()
        ctx["render_style"] = "gbt7714"
        for entry in ctx["library"]["entries"]:
            entry["venue"] = "Nat. Commun."
        draft_path = self.work / "draft.md"
        draft = draft_path.read_text(encoding="utf-8")
        draft_path.write_text(draft.replace("<!-- /part:background -->", "\nPrior work [1, 2, 3].\n\n<!-- /part:background -->"), encoding="utf-8")
        result = self.finalize()
        markers = L.parse_citations(result["introduction_related_work"])
        self.assertTrue(any("-" in m["raw"] for m in markers))
        citations = {n for m in markers for n in m["nums"]}
        self.assertEqual(citations, {r["number"] for r in result["references_used"]})
        bibliography = (self.out / "refs_cited.txt").read_text(encoding="utf-8")
        self.assertIn("Nat. Commun.,", bibliography)
        audit = json.loads((self.out / "audit_report.json").read_text(encoding="utf-8"))
        self.assertEqual(audit["prose_counts"], result["result"]["prose_counts"])

    def test_blind_review_gets_citation_identity_without_version(self):
        self.plan()
        result = self.finalize()
        shutil.copytree(self.out, self.root / "output")
        blind = self.root / "blind"
        blind.mkdir()
        B.export_reference_context(self.root, blind)
        context = json.loads((blind / "reference_context.json").read_text(encoding="utf-8"))
        self.assertEqual(context["references_used"], result["references_used"])
        self.assertEqual(context["original_to_output_numbers"], result["result"]["original_to_output_numbers"])
        self.assertNotIn("skill", context)
        self.assertNotIn("condition", context)
        self.assertEqual((blind / "refs_cited.txt").read_bytes(), (self.out / "refs_cited.txt").read_bytes())


class FactMeaningTests(BaseCase):
    """Leak 2: a locator that resolves does not prove the sentence is true."""

    METHOD_EXCERPT = "The selection budget is the only new hyperparameter."

    def _row(self, claim, dimension="architecture"):
        return {"verdict": "supported", "rationale": "checked",
                "sources": [{"locator_type": "section", "locator": "3",
                             "excerpt": self.METHOD_EXCERPT}],
                "facts": [{"claim": claim, "dimension": dimension,
                           "source": {"locator_type": "section", "locator": "3",
                                      "excerpt": self.METHOD_EXCERPT}}]}

    def test_encoder_decoder_attention_claim_is_flagged(self):
        """The known bug: the source has a decoder only, the draft adds encoder-decoder."""
        ctx = self.plan()
        claim = "The encoder uses encoder-decoder attention over atom pairs."
        ok, issues = Q.fact_check(ctx, self._row(claim),
                                  {"index": 0, "part": "background", "text": claim})
        self.assertFalse(ok)
        self.assertTrue(any("找不到" in issue for issue in issues), issues)

    def test_true_claim_passes(self):
        ctx = self.plan()
        claim = "The selection budget is the only new hyperparameter."
        ok, issues = Q.fact_check(ctx, self._row(claim, "method_step"),
                                  {"index": 0, "part": "background", "text": claim})
        self.assertTrue(ok, issues)

    def test_strength_flags_survive_explained_paraphrase(self):
        ctx = self.plan()
        excerpt = "Powders often require milling. The campaigns optimise yield."
        ctx["manuscript"]["sections"].append({"number": "test", "level": 3, "title": "test", "text": excerpt})
        source = {"locator_type": "section", "locator": "test", "excerpt": excerpt}
        claim = "The powders must be milled."
        paragraph = {"text": claim + " These platforms do not select which compound to make.", "index": 0}
        row = {"facts": [{"claim": claim, "source": source, "dimension": "method_step",
                          "paraphrase_rationale": "Milling is named in the passage."}]}
        ok, issues = Q.fact_check(ctx, row, paragraph)
        self.assertFalse(ok)
        self.assertTrue(any("断言强度" in issue for issue in issues))
        self.assertTrue(any("未逐句复核" in issue for issue in issues))

    def test_percent_uncertainty_equivalents_use_one_measurement(self):
        expected = list(E.measurements("0.143% ± 0.003%"))
        self.assertEqual(len(expected), 1)
        self.assertEqual(expected, list(E.measurements("0.143% ± 0.003 per cent")))
        self.assertEqual(expected, list(E.measurements(r"$(1.43 \pm 0.03)\times10^{-3}$")))
        self.assertNotEqual(expected, list(E.measurements("0.143% ± 0.03%")))

    def test_pdf_reference_rows_support_particles_and_wrapped_initials(self):
        text = ("8. Židek, A\n. Technical note (2022).\n"
                "28. van Dijk, M. & Bonvin, A. Pushing the limits (2010).\n"
                "44. del Alamo, D. Sampling conformations (2022).\n"
                "Fig. 1 |\nA caption split\nacross print lines.")
        entries, body = P._reference_rows(text, {"page": 5, "column": 2})
        self.assertEqual([(e["index"], e["authors"][0]) for e in entries],
                         [(8, "Židek, A."), (28, "van Dijk, M."), (44, "del Alamo, D.")])
        self.assertNotIn("van Dijk", body)
        self.assertEqual(list(P._blocks(body)), [("Fig. 1", "Fig. 1 |\nA caption split\nacross print lines.")])

    def test_facts_must_name_a_dimension_for_detected_claims(self):
        ctx = self.plan()
        paragraph = next(p for p in ctx["draft"]["paragraphs"] if p["part"] == "related_work")
        row = {"verdict": "supported", "rationale": "checked",
               "sources": [{"locator_type": "section", "locator": "3",
                            "excerpt": self.METHOD_EXCERPT}]}
        ok, issues = Q.fact_check(ctx, row, paragraph)
        self.assertFalse(ok)
        self.assertTrue(any("facts" in issue for issue in issues), issues)

    def test_claim_absent_from_paragraph_is_flagged(self):
        ctx = self.plan()
        claim = "The encoder uses encoder-decoder attention over atom pairs."
        ok, issues = Q.fact_check(ctx, self._row(claim),
                                  {"index": 0, "part": "background",
                                   "text": "The encoder is trained on a coverage-selected coreset."})
        self.assertFalse(ok)
        self.assertTrue(any("并非正文中的表述" in issue for issue in issues), issues)

    def test_paragraph_without_fact_claims_needs_no_facts(self):
        ctx = self.plan()
        ok, issues = Q.fact_check(ctx, {}, {"index": 0, "part": "background",
                                            "text": "This question matters for practice."})
        self.assertTrue(ok, issues)


class ComparisonSubstanceTests(BaseCase):
    """Leak 3: transition words must not stand in for a shared-dimension comparison."""

    def _related_ctx(self, sentences):
        body = "\n\n".join(sentences)
        draft = L.parse_draft(
            "<!-- part:related_work -->\n" + body + "\n<!-- /part:related_work -->", "en")
        return {"draft": draft, "ledgers": {"groups": {"groups": []}}}

    def test_connective_only_paragraph_still_warns(self):
        ctx = self._related_ctx([
            "Spectral propagation smooths the graph signal [1].",
            "However, message passing aggregates neighbours directly [2].",
            "SchNet uses continuous filters for each interaction [3].",
        ])
        codes = {row["code"] for row in A.r08_serial_summary(ctx).findings}
        self.assertTrue(codes & {"comparison_word_without_comparison", "no_shared_dimension",
                                 "related_work_not_comparative"}, codes)

    def test_shared_dimension_comparison_passes(self):
        ctx = self._related_ctx([
            "Spectral propagation [1] and message passing [2] both restrict one update to a neighbourhood, "
            "but they differ in whether the restriction comes from the basis or from the radius.",
            "SchNet instead encodes continuous distances, which changes the cost of one update [3].",
        ])
        codes = {row["code"] for row in A.r08_serial_summary(ctx).findings}
        self.assertFalse(codes & {"comparison_word_without_comparison", "no_shared_dimension"}, codes)

    def test_anaphoric_pairing_counts_as_comparison(self):
        ctx = self._related_ctx([
            "Coverage in a representation space guides image sample selection [1].",
            "Expected informativeness guides molecular pretraining selection [2].",
            "The first targets image tasks; the second targets molecular pretraining on a shared budget.",
        ])
        codes = {row["code"] for row in A.r08_serial_summary(ctx).findings}
        self.assertFalse(codes & {"comparison_word_without_comparison", "no_shared_dimension"}, codes)

    def test_review_comparison_block_cannot_be_satisfied_by_a_connective(self):
        ctx = self.plan()
        review = Q.review_template(ctx)
        for row in review["paragraphs"]:
            row.update(verdict="supported", rationale="compared",
                       sources=[{"locator_type": "section", "locator": "3",
                                 "excerpt": "The selection budget is the only new hyperparameter."}],
                       facts=[])
            if row["part"] == "related_work":
                row["comparison"] = {"question": "q", "dimension": "d", "works": ["R0001", "R0002"],
                                     "difference": "however", "condition": "c"}
        C.write_json(str(self.work / "review.json"), review)
        ctx["draft"] = L.parse_draft(
            "<!-- part:related_work -->\n"
            "Spectral propagation smooths the graph signal [1].\n\n"
            "However, message passing aggregates neighbours directly instead [2].\n\n"
            "SchNet uses continuous filters for each interaction [3].\n"
            "<!-- /part:related_work -->", "en")
        review["draft_sha256"] = L.sha256_text(ctx["draft"]["text"])
        C.write_json(str(self.work / "review.json"), review)
        issues = Q.semantic_review(ctx)["issues"]
        self.assertTrue(any("共同维度" in issue or "比较" in issue for issue in issues), issues)

    def test_context_paragraph_can_precede_sourced_comparison(self):
        ctx = self.plan()
        opening = "<!-- part:related_work -->\n"
        closing = "\n<!-- /part:related_work -->"
        context = "Kipf and Welling [1] study semi-supervised learning on graphs."
        comparison = ("The tasks differ in their data and objectives: Kipf and Welling [1] study semi-supervised "
                      "graph learning, whereas Gilmer et al. [2] study supervised learning on molecules.")
        ctx["draft"] = L.parse_draft(opening + context + "\n\n" + comparison + closing, "en")
        A.resolve_draft(ctx)
        review = Q.review_template(ctx)
        review["coverage_decisions"] = [
            {"ref_id": row["ref_id"], "decision": "omit", "reason": "Outside this comparison of graph and molecule tasks."}
            for row in review["coverage_decisions"]
        ]
        first_source = {"ref_id": "R0001", "excerpt": "semi-supervised learning on graph-structured data"}
        review["paragraphs"][0].update(verdict="supported", rationale="Introduces the graph learning task.",
                                        sources=[first_source], comparison={"context_reason": "Defines the first task."})
        review["paragraphs"][1].update(
            verdict="supported", rationale="Compares the learning setting on each task.",
            sources=[first_source, {"ref_id": "R0002", "excerpt": "Supervised learning on molecules"}],
            comparison={"question": "What problems do the approaches address?", "dimension": "data",
                        "works": ["R0001", "R0002"], "difference": "Semi-supervised graph learning versus supervised molecular learning.",
                        "condition": "Each paper's task."})
        C.write_json(str(self.work / "review.json"), review)
        findings = Q.semantic_review(ctx)
        self.assertTrue(findings["complete"], findings)

        ctx["draft"] = L.parse_draft(opening + context + closing, "en")
        A.resolve_draft(ctx)
        review["draft_sha256"] = L.sha256_text(ctx["draft"]["text"])
        review["paragraphs"].pop()
        C.write_json(str(self.work / "review.json"), review)
        findings = Q.semantic_review(ctx)
        self.assertFalse(findings["complete"])
        self.assertTrue(any("全节还缺少" in issue for issue in findings["issues"]), findings)


if __name__ == "__main__":
    unittest.main()
