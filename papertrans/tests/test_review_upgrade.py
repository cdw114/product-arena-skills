"""Regression checks for scope, reading order and relation verification."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from papertrans import assemble, cli, contract, glossary, parse, protect, review, scope, segment, verify
from papertrans.protect import marks_to_json, protect_text


def _block(page, number, role, text, bbox):
    return {"page": page, "id": f"P{page:02d}B{number:02d}", "role": role, "text": text, "bbox": bbox}


def _page(n, blocks, two_column=False):
    return {"page": n, "width": 612, "height": 792, "blocks": blocks, "two_column": two_column}


class ReadingOrderTests(unittest.TestCase):
    def test_formula_across_page_and_footnote(self):
        p1 = _page(1, [_block(1, 1, "body", "We define Φ(x) = P(X ≤", [99, 665, 500, 715]),
                       _block(1, 2, "footnote", "Author footnote.", [99, 738, 500, 748])])
        p2 = _page(2, [_block(2, 1, "body", "x), as shown below.", [99, 70, 500, 95])])
        s, note = segment.segment_document({"pages": [p1, p2]})["segments"]
        self.assertIn("P(X ≤ x)", s["text"])
        self.assertEqual([1, 2], [p["page"] for p in s["locators"]])
        self.assertEqual("footnote", note["role"])
        self.assertNotIn("source_formula_incomplete", s["flags"])
        protected = protect_text("m ∼ Bernoulli(Φ(x)), where Φ(x) = P(X ≤ x) and X ∼N(0, 1).")
        self.assertTrue({"m ∼ Bernoulli(Φ(x))", "P(X ≤ x)", "X ∼N(0, 1)"}
                        <= {m.original for m in protected.marks})

    def test_broken_source_and_verbatim(self):
        page = _page(1, [_block(1, 1, "body", "The probability is P(X ≤", [99, 60, 500, 74]),
                         _block(1, 2, "body", "−1 0 1 2", [99, 80, 500, 95]),
                         _block(1, 3, "heading", "2 Results", [99, 99, 500, 110])])
        s = segment.segment_document({"pages": [page]})
        a, b, c = s["segments"]
        result = verify.verify(s["segments"], {a["id"]: a["text"], c["id"]: "2 结果"}, {}, {})
        self.assertEqual("source_formula_incomplete", result["segments"][0]["issues"][0]["type"])
        self.assertEqual("fail", result["segments"][0]["verdict"])
        self.assertEqual("−1 0 1 2", result["segments"][1]["target"])
        self.assertEqual("pass", result["segments"][1]["verdict"])
        segment.correct_source(s, {a["id"]: {"before": a["text"], "after": "The probability is P(X ≤ x).",
                                              "reason": "Verified at page 1"}})
        self.assertNotIn("source_formula_incomplete", a["flags"])
        self.assertEqual("source_correction", s["change_records"][0]["step"])

    def test_cross_column_continuation(self):
        page = _page(1, [_block(1, 1, "body", "We measured the specimen in a", [50, 680, 286, 710]),
                         _block(1, 2, "body", "vacuum chamber.", [326, 67, 560, 85])], two_column=True)
        self.assertEqual(1, segment.segment_document({"pages": [page]})["n_segments"])


class ReviewTests(unittest.TestCase):
    def test_swapped_values_and_review_revision(self):
        text = "A and B decreased by 3% and 8%, respectively."
        source = {"id": "S001", "text": text, "role": "body", "page": 1, "locators": []}
        protected = protect_text(text)
        marks = {"S001": marks_to_json(protected.marks)}
        first, second = [m.surface for m in protected.marks]
        # Keep the placeholders in their original order, and swap only the names.
        bad = {"S001": f"B 和 A 的误差分别下降 {first} 和 {second}。"}
        wrong = verify.verify([source], bad, marks, {})
        self.assertEqual(["numeric_pair_mismatch"], [i["type"] for i in wrong["segments"][0]["issues"]])
        good = {"S001": f"A 和 B 的误差分别下降 {first} 和 {second}。"}
        queued = verify.verify([source], good, marks, {})
        revision = queued["review_queue"][0]["revision"]
        reviewed = verify.verify([source], good, marks, {}, reviews={"S001": {"revision": revision, "verdict": "ok"}})
        self.assertEqual("pass", reviewed["segments"][0]["verdict"])
        stale = verify.verify([source], bad, marks, {}, reviews={"S001": {"revision": revision, "verdict": "ok"}})
        self.assertEqual("pending", stale["review_states"]["S001"])

    def test_qualified_comparison_review(self):
        s = {"id": "S001", "page": 1, "role": "body", "text": "Treatment did not significantly improve accuracy."}
        tr = {"S001": "处理使准确率显著下降。"}
        pending = verify.verify([s], tr, {}, {})
        candidate = pending["review_queue"][0]
        response = {"revision": candidate["revision"], "verdict": "error", "source_sentence": s["text"],
                    "target_sentence": tr["S001"], "reason": "否定提高变成下降", "suggestion": "处理未显著提高准确率。"}
        checked = verify.verify([s], tr, {}, {}, reviews={"S001": response})
        self.assertEqual("fail", checked["segments"][0]["verdict"])
        self.assertIn("semantic_error", checked["summary"]["issue_counts"])


class ScopeTests(unittest.TestCase):
    def test_section_and_segment_union(self):
        blocks = [_block(1, i, role, text, None) for i, (role, text) in enumerate(
            [("heading", "2 Background"), ("body", "Earlier work."), ("heading", "3 Methods"),
             ("heading", "3.1 Study design"), ("body", "We measured the specimen."), ("heading", "4 Results")], 1)]
        s = segment.segment_document({"pages": [_page(1, blocks)]})
        scope.select(s, {"sections": ["3"], "tables": ["2"], "segments": ["S001..S002"]})
        self.assertEqual(["S001", "S002", "S003", "S004", "S005"], [x["id"] for x in s["segments"]])
        self.assertEqual("table_body_not_located", s["scope"]["unresolved"][0]["reason"])

    def test_attention_section_and_table(self):
        pdf = Path(__file__).with_name("attention.pdf")
        if not pdf.exists():
            self.skipTest("local PDF fixture is unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            case = work / "case.json"
            case.write_text(json.dumps({"case_id": "scope-regression",
                                        "translation_scope": {"sections": ["3"], "tables": ["2"]}}), encoding="utf-8")
            plan = cli.phase_prepare(pdf, work, case=case)
            self.assertEqual([], plan["scope"]["unresolved"])
            table = plan["scope"]["selections"][1]
            self.assertEqual({"caption": 1, "table": 1}, table["role_counts"])
            masked = json.loads((work / "batches" / "masked.json").read_text(encoding="utf-8"))
            (work / "translations.json").write_text(json.dumps(masked), encoding="utf-8")
            result = cli.phase_assemble(work, "zh")
            self.assertEqual("scope-regression", result["case_id"])
            rows = json.loads((work / "bilingual.json").read_text(encoding="utf-8"))
            table_row = next(row for row in rows if row["id"] == table["ids"][-1])
            self.assertIn("Training Cost", table_row["source"])
            self.assertIn("Transformer (big)", table_row["source"])
            self.assertGreaterEqual(len(table_row["table_rows"]), 12)
            self.assertTrue((work / "review.md").is_file())


class ParseFixesTests(unittest.TestCase):
    def test_join_spans_superscripts(self):
        # Full-size digit with flags=1 (mean 0) and after binary operator (x · 1) must NOT become ^{...}
        spans_mean = [
            {"text": "has mean ", "size": 9.0, "flags": 0, "bbox": [10, 10, 50, 20], "origin": [10, 18]},
            {"text": "0", "size": 9.0, "flags": 1, "bbox": [52, 10, 58, 20], "origin": [52, 18]},
        ]
        self.assertEqual("has mean 0", parse._join_spans(spans_mean))

        spans_mul = [
            {"text": "x ·", "size": 10.0, "flags": 0, "bbox": [10, 10, 25, 20], "origin": [10, 18]},
            {"text": "1", "size": 6.5, "flags": 1, "bbox": [26, 8, 30, 16], "origin": [26, 14]},
        ]
        self.assertNotIn("^{", parse._join_spans(spans_mul))

        # Negative multi-span exponent (d^{-0.5} and 10^{-3}) + footnote superscript (gradients^{4})
        spans_neg = [
            {"text": "d−", "size": 10.0, "flags": 0, "bbox": [10, 10, 22, 20], "origin": [10, 18]},
            {"text": "0", "size": 7.0, "flags": 1, "bbox": [22, 7, 26, 15], "origin": [22, 13]},
            {"text": ".", "size": 7.0, "flags": 1, "bbox": [26, 7, 28, 15], "origin": [26, 13]},
            {"text": "5", "size": 7.0, "flags": 1, "bbox": [28, 7, 32, 15], "origin": [28, 13]},
        ]
        self.assertEqual("d^{−0.5}", parse._join_spans(spans_neg))

        spans_cite = [
            {"text": "gradients", "size": 10.0, "flags": 0, "bbox": [10, 10, 50, 20], "origin": [10, 18]},
            {"text": "4", "size": 7.0, "flags": 1, "bbox": [50, 7, 54, 15], "origin": [50, 13]},
        ]
        self.assertEqual("gradients^{4}", parse._join_spans(spans_cite))

    def test_classify_roles_and_midpage_digit(self):
        ctx = {"body_size": 10.0}
        mid_digit = {"page": 2, "bbox": [350.0, 394.0, 355.0, 404.0], "height": 792.0,
                     "lines": ["2"], "nchars": 1, "size": 10.0, "bold": 0.0}
        self.assertNotEqual("pagefooter", parse.classify(mid_digit, ctx))

        short_bold_head = {"page": 3, "bbox": [108.0, 681.5, 200.0, 701.9], "height": 792.0,
                           "lines": ["3.2 Attention"], "nchars": 13, "size": 10.0, "bold": 1.0}
        self.assertEqual("heading", parse.classify(short_bold_head, ctx))

        bottom_body = {"page": 2, "bbox": [108.0, 689.4, 504.0, 732.3], "height": 792.0,
                       "lines": ["Let us verify that this nonlinearity competes well."], "nchars": 50,
                       "size": 9.96, "bold": 0.0}
        self.assertEqual("body", parse.classify(bottom_body, ctx))

        true_footnote = {"page": 4, "bbox": [107.8, 700.3, 504.0, 728.4], "height": 792.0,
                         "lines": ["4To illustrate why the dot products get large."], "nchars": 44,
                         "size": 8.79, "bold": 0.0}
        self.assertEqual("footnote", parse.classify(true_footnote, ctx))

    def test_inline_formula_and_short_last_merge(self):
        b1 = {"page": 2, "bbox": [357.8, 378.3, 413.6, 397.4], "first_x0": 357.8, "last_x1": 413.6,
              "width": 612.0, "height": 792.0, "lines": ["h 1 + erf(x/ √"], "size": 10.0, "bold": 0.0,
              "italic": 0.0, "mono": 0.0, "nchars": 14}
        b2 = {"page": 2, "bbox": [413.6, 383.3, 431.6, 397.2], "first_x0": 413.6, "last_x1": 431.6,
              "width": 612.0, "height": 792.0, "lines": ["2) i ."], "size": 10.0, "bold": 0.0,
              "italic": 0.0, "mono": 0.0, "nchars": 6}
        p1 = {"page": 2, "bbox": [108.0, 440.0, 504.0, 470.0], "first_x0": 108.0, "last_x1": 240.0,
              "width": 612.0, "height": 792.0, "lines": ["First paragraph ends short."], "size": 10.0,
              "bold": 0.0, "italic": 0.0, "mono": 0.0, "nchars": 27}
        p2 = {"page": 2, "bbox": [108.0, 476.0, 504.0, 506.0], "first_x0": 108.0, "last_x1": 504.0,
              "width": 612.0, "height": 792.0, "lines": ["Second paragraph starts on next line with full width."],
              "size": 10.0, "bold": 0.0, "italic": 0.0, "mono": 0.0, "nchars": 53}
        merged = parse._merge_fragments([b1, b2, p1, p2], 612.0, 10.0)
        self.assertEqual(3, len(merged))
        self.assertEqual(["h 1 + erf(x/ √2) i ."], merged[0]["lines"])


class SegmentAndScopeFixesTests(unittest.TestCase):
    def test_angle_tags_and_cross_page_float_continuation(self):
        self.assertEqual("", segment.source_fragment("<EOS>"))
        self.assertEqual("", segment.source_fragment("<pad>"))
        p3 = _page(3, [_block(3, 1, "body", "An attention function maps a query and a set of key-value pairs to", [108, 680, 504, 725])])
        p4 = _page(4, [
            _block(4, 1, "caption", "Figure 2: Attention diagram.", [108, 274, 504, 295]),
            _block(4, 2, "body", "an output vector.", [108, 317, 504, 338]),
        ])
        res = segment.segment_document({"pages": [p3, p4]})
        self.assertEqual(2, res["n_segments"])
        self.assertIn("pairs to an output vector.", res["segments"][0]["text"])
        self.assertEqual([3, 4], res["segments"][0]["pages"])

    def test_scope_appendix_abstract_and_pages(self):
        blocks = [
            _block(1, 1, "abstract", "This is the abstract text.", None),
            _block(1, 2, "heading", "1. Introduction", None),
            _block(1, 3, "body", "Intro body.", None),
            _block(2, 1, "heading", "A Appendix Title", None),
            _block(2, 2, "body", "Appendix body.", None),
            _block(2, 3, "pagefooter", "2", None),
        ]
        s = segment.segment_document({"pages": [_page(1, blocks[:3]), _page(2, blocks[3:])]})
        s1 = json.loads(json.dumps(s))
        scope.select(s1, {"sections": ["Abstract", "Appendix A"]})
        self.assertEqual({"abstract", "heading", "body"}, set(s1["role_counts"]))
        self.assertEqual([], s1["scope"]["unresolved"])

        s2 = json.loads(json.dumps(s))
        scope.select(s2, {"pages": ["2"]})
        self.assertEqual({2}, {x["page"] for x in s2["segments"]})
        self.assertEqual(2, len(s2["segments"]))
        self.assertEqual(1, len(s2["excluded_blocks"]))


class ProtectGlossaryVerifyFixesTests(unittest.TestCase):
    def test_protect_units_sci_and_term_morphology(self):
        src = "We used 5 mg/mL at 1.0 · 10^{20} FLOPs, 10^{-3} M, mean^{0}, and Appendix A."
        pr = protect_text(src)
        originals = {m.original: m.kind for m in pr.marks}
        self.assertEqual("NUM", originals.get("5 mg/mL"))
        self.assertEqual("NUM", originals.get("1.0 · 10^{20} FLOPs"))
        self.assertEqual("NUM", originals.get("10^{-3} M"))
        self.assertEqual("REF", originals.get("Appendix A"))
        self.assertNotIn("^{0}", originals)

        for ok_word, bad_word, term in [
            ("analyses", "analysi", "analysis"),
            ("losses", "los", "loss"),
            ("matrices", "matrixs", "matrix"),
        ]:
            pat = re.compile(r"(?<![A-Za-z])(?:" + protect.term_pattern(term) + r")(?![A-Za-z])", re.I)
            self.assertTrue(pat.search(ok_word))
            self.assertFalse(pat.search(bad_word))

    def test_glossary_nested_collapse_and_case_merge(self):
        segs = [
            {"id": "S1", "page": 1, "role": "title", "text": "Gaussian Error Linear Units (GELUs)"},
            {"id": "S2", "page": 1, "role": "body", "text": "We define the Gaussian Error Linear Unit (GELU) and compare GELU ELU ReLU."},
            {"id": "S3", "page": 2, "role": "body", "text": "Gaussian Error Linear Unit outperforms ReLU and ELU."},
        ]
        cands = glossary.extract_candidates(segs, top_k=20)
        srcs = [c["source"] for c in cands]
        self.assertIn("Gaussian Error Linear Unit", srcs)
        self.assertNotIn("Error Linear", srcs)
        self.assertNotIn("GELU ELU ReLU", srcs)
        self.assertIn("GELU", srcs)

        merged = glossary.merge_case_glossary(glossary.build_glossary(cands), {
            "glossary": [{"source": "dropout", "target": "随机失活（dropout）"}]
        })
        self.assertTrue(any(v["source"] == "dropout" and v["status"] == "approved" for v in merged.values()))

    def test_chinese_xref_verify_negation_and_assemble_table(self):
        gl = {"T001": {"source": "dropout", "target": "随机失活（dropout）", "status": "approved"}}
        src = "In Figure 1 and Section 3.1, dropout did not degrade newstest2014 (see Appendix A)."
        pr = protect_text(src, glossary.active_terms(gl))
        marks = {"S1": marks_to_json(pr.marks)}
        phs = {m.original.lower(): m.surface for m in pr.marks}
        good_raw = f"在 {phs['figure 1']} 和 {phs['section 3.1']} 中，{phs['dropout']} 没有降低测试集2014 的表现（见 {phs['appendix a']}）。"
        seg_body = {"id": "S1", "page": 1, "pages": [1], "bbox": [0, 0, 100, 20], "role": "body", "text": src, "locators": []}
        res_good = verify.verify([seg_body], {"S1": good_raw}, marks, gl, lang="zh")
        self.assertEqual([], res_good["segments"][0]["issues"])
        rev = res_good["review_queue"][0]["revision"]
        res_ok = verify.verify([seg_body], {"S1": good_raw}, marks, gl, lang="zh",
                               reviews={"S1": {"revision": rev, "verdict": "ok"}})
        self.assertEqual("pass", res_ok["segments"][0]["verdict"])

        # Lexical "非线性" must not hide dropped negation, and dropped "may" triggers hedging warning
        seg_neg = {"id": "S2", "page": 1, "pages": [1], "bbox": [0, 0, 100, 20], "role": "body",
                   "text": "The nonlinearity may not converge.", "locators": []}
        res_neg = verify.verify([seg_neg], {"S2": "该非线性函数收敛。"}, {}, gl, lang="zh")
        issue_types = {i["type"] for i in res_neg["segments"][0]["issues"]}
        self.assertIn("negation_possibly_dropped", issue_types)
        self.assertIn("hedging_possibly_dropped", issue_types)

        # Assemble renders Markdown pipe table and validates contract + publishes
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            pub = Path(tmp) / "out"
            tbl_seg = {"id": "S3", "page": 1, "pages": [1], "bbox": [0, 0, 100, 40], "role": "table",
                       "text": "Model\tScore\nGELU\t95.1", "locators": [], "flags": {"table_rows": [1, 2]}}
            seg_obj = {"n_segments": 1, "segments": [tbl_seg], "excluded_blocks": [], "verbatim_blocks": []}
            tr = {"S3": "模型\t分数\nGELU\t95.1"}
            ver = verify.verify([tbl_seg], tr, {"S3": []}, gl, lang="zh")
            case = {"case_id": "c1", "output_contract": {"required": ["case_id", "status", "bilingual_md"]}}
            res = assemble.assemble(seg_obj, tr, ver, {"S3": []}, gl, {"source": "x.pdf", "n_pages": 1, "backend": "pymupdf"},
                                    work, case, lang="zh", publish_dir=pub)
            self.assertEqual("bilingual.md", res["bilingual_md"])
            self.assertNotIn("contract_errors", res["uncertainty"])
            self.assertIn("| 模型 | 分数 |", (pub / "bilingual.md").read_text(encoding="utf-8"))


class ReviewAndContractCliTests(unittest.TestCase):
    def test_multi_entity_respectively_and_cli_helpers(self):
        src = "BERT, RoBERTa, and T5 achieved 85.2, 88.4, and 89.1, respectively."
        bad = "BERT、RoBERTa 和 T5 分别取得 88.4、85.2 和 89.1。"
        issues = review.swapped_pairs(src, bad)
        self.assertEqual(1, len(issues))
        self.assertEqual("numeric_pair_mismatch", issues[0]["type"])

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            inp = Path(tmp) / "input"
            inp.mkdir()
            (inp / "paper.pdf").write_bytes(b"%PDF-1.4\n")
            case_file = inp / "case.json"
            case_file.write_text(json.dumps({"case_id": "auto-1", "target_lang": "zh"}), encoding="utf-8")
            resolved = contract.resolve_case_inputs(case_file)
            self.assertEqual((inp / "paper.pdf").resolve(), resolved["pdf"])
            self.assertEqual("zh", resolved["lang"])

            (work / "batches").mkdir(parents=True)
            (work / "batches" / "B01.status.json").write_text(
                json.dumps({"batch_id": "B01", "segment_ids": ["S001"], "status": "pending"}), encoding="utf-8"
            )
            b1 = work / "b1.json"
            b1.write_text(json.dumps({"S001": "译文"}), encoding="utf-8")
            m = cli.phase_merge_translations(work, [str(b1)])
            self.assertEqual(["B01"], m["batches_done"])
            rc = cli.phase_record_change(work, "retranslate", ["S001"], "fixed", "old", "new")
            self.assertEqual(1, rc["total_records"])


class Round2FixesTests(unittest.TestCase):
    def test_ligatures_display_eq_and_figure_text_exclusion(self):
        self.assertEqual("fine-tuning definition", parse._clean("\ufb01ne-tuning de\ufb01nition"))
        ctx = {"body_size": 10.0}
        eq_blk = {"page": 7, "bbox": [140.0, 680.0, 470.0, 695.0], "height": 792.0,
                  "lines": ["lrate = d^{−0.5} model · min(step_num^{−0.5}, step_num · warmup_steps^{−1.5}) (3)"],
                  "nchars": 78, "size": 10.0, "bold": 0.0}
        self.assertEqual("equation", parse.classify(eq_blk, ctx))

        # Figure ticks marked as figure_text must be excluded from translation segments
        p = _page(2, [
            _block(2, 1, "figure_text", "3 GELU ReLU ELU", [285, 148, 328, 175]),
            _block(2, 2, "figure_text", "4 3 2 1 0 1 2 3", [302, 268, 485, 278]),
            _block(2, 3, "caption", "Figure 1: Curves.", [274, 293, 504, 314]),
        ])
        s = segment.segment_document({"pages": [p]})
        self.assertEqual(1, s["n_segments"])
        self.assertEqual("caption", s["segments"][0]["role"])
        self.assertEqual(2, len(s["excluded_blocks"]))

    def test_protect_monomial_fraction_and_backfill_dedup(self):
        pr = protect_text("Φ(x) × Ix + (1 − Φ(x)) × 0x = xΦ(x) = x · 1/2 h 1 + erf(x/ √2) i . 0.044715x^{3}")
        originals = {m.original: m.kind for m in pr.marks}
        self.assertNotIn("x = x", originals)
        self.assertNotIn("2 h", originals)
        self.assertNotIn("^{3}", originals)
        self.assertEqual("MATH", originals.get("x^{3}"))

        gl = {
            "T001": {"source": "Gaussian Error Linear Unit", "target": "高斯误差线性单元（GELU）", "status": "approved"},
            "T002": {"source": "GELU", "target": "", "status": "keep"},
        }
        pr2 = protect_text("we define the Gaussian Error Linear Unit (GELU) as", glossary.active_terms(gl))
        phs = {m.original: m.surface for m in pr2.marks}
        raw = f"我们将 {phs['Gaussian Error Linear Unit']} ({phs['GELU']}) 定义为"
        out, _, _ = assemble.backfill(raw, marks_to_json(pr2.marks), gl, lang="zh")
        self.assertEqual("我们将 高斯误差线性单元（GELU） 定义为", out)

    def test_word_numbers_and_appendix_heading_xref(self):
        src = "multiplying the input by zero or one"
        seg_body = {"id": "S1", "page": 1, "pages": [1], "bbox": [0, 0, 100, 20], "role": "body", "text": src, "locators": []}
        res = verify.verify([seg_body], {"S1": "将输入乘以 0 或 1"}, {}, {}, lang="zh")
        self.assertEqual([], res["segments"][0]["issues"])

        hd = {"id": "S2", "page": 9, "pages": [9], "bbox": [0, 0, 100, 20], "role": "heading",
              "text": "A NEURAL NETWORK ARCHITECTURE FOR CIFAR-10 EXPERIMENTS", "locators": []}
        res_h = verify.verify([hd], {"S2": "附录 A CIFAR-10 实验的神经网络架构"}, {}, {}, lang="zh")
        self.assertEqual([], res_h["segments"][0]["issues"])
        self.assertEqual("pass", res_h["segments"][0]["verdict"])

    def test_math_equation_full_digits_and_subscripts(self):
        pr = protect_text("We use H = 768, A = 12, d_k = 64, N = 6, 0x = x, and 0.044715x^{3}.")
        originals = {m.original for m in pr.marks}
        self.assertTrue({"H = 768", "A = 12", "d_k = 64", "N = 6", "0.044715", "x^{3}"} <= originals)
        self.assertNotIn("68", pr.masked)
        self.assertIn("0x = x", pr.masked)

    def test_term_reorder_allowed_but_numeric_swap_warns(self):
        gl = {
            "T1": {"id": "T1", "source": "cumulative distribution function", "target": "累积分布函数", "status": "approved"},
            "T2": {"id": "T2", "source": "standard normal distribution", "target": "标准正态分布", "status": "approved"},
        }
        src_t = "The cumulative distribution function of the standard normal distribution."
        pr_t = protect_text(src_t, glossary.active_terms(gl))
        tgt_t = "标准正态分布的累积分布函数。"
        # Replace canonical forms in synthetic raw output using the assigned TERM placeholders
        ph_by_orig = {m.original.lower(): m.surface for m in pr_t.marks}
        raw_t = f"这里给出了 {ph_by_orig['standard normal distribution']} 所对应的 {ph_by_orig['cumulative distribution function']} 定义。"
        res_t = verify.check_segment("S1", src_t, raw_t, marks_to_json(pr_t.marks), gl, lang="zh")
        self.assertFalse(any(i["type"] == "placeholder_order_changed" for i in res_t["issues"]))
        self.assertEqual("pass", res_t["verdict"])

        src_n = "Score 41.8 after training for 3.5 days."
        pr_n = protect_text(src_n)
        nums = [m.surface for m in pr_n.marks if m.kind == "NUM"]
        raw_n = f"训练 {nums[1]} 天后取得 {nums[0]} 分。"
        res_n = verify.check_segment("S2", src_n, raw_n, marks_to_json(pr_n.marks), {}, lang="zh")
        self.assertEqual("warn", res_n["verdict"])
        self.assertTrue(any(i["type"] == "placeholder_order_changed" for i in res_n["issues"]))

    def test_full_width_and_tall_figure_labels_marked(self):
        pages = [{
            "page": 3, "width": 600.0, "height": 792.0, "two_column": True,
            "blocks": [
                {"id": "P03B01", "page": 3, "role": "body", "size": 6.5, "n_chars": 11, "bbox": [90, 75, 220, 82], "text": "NSP Mask LM"},
                {"id": "P03B02", "page": 3, "role": "caption", "size": 10.0, "n_chars": 24, "bbox": [72, 260, 525, 290], "text": "Figure 1: Overview."},
                {"id": "P03B03", "page": 3, "role": "body", "size": 6.9, "n_chars": 5, "bbox": [348, 73, 372, 80], "text": "SQuAD"},
                {"id": "P03B04", "page": 3, "role": "body", "size": 11.0, "n_chars": 95, "bbox": [72, 340, 285, 390],
                 "text": "Normal body paragraph below the figure caption should never be marked as figure text at all."},
            ],
        }, {
            "page": 14, "width": 612.0, "height": 792.0, "two_column": False,
            "blocks": [
                {"id": "P14B01", "page": 14, "role": "body", "size": 9.3, "n_chars": 11, "bbox": [248, 170, 260, 215], "text": "application"},
                {"id": "P14B02", "page": 14, "role": "body", "size": 9.3, "n_chars": 1, "bbox": [457, 212, 469, 215], "text": "."},
                {"id": "P14B03", "page": 14, "role": "caption", "size": 10.0, "n_chars": 32, "bbox": [108, 614, 505, 646], "text": "Figure 4: Attention heads."},
            ],
        }]
        parse._mark_figure_regions(pages, 11.0)
        roles3 = {b["id"]: b["role"] for b in pages[0]["blocks"]}
        self.assertEqual({"P03B01": "figure_text", "P03B02": "caption", "P03B03": "figure_text", "P03B04": "body"}, roles3)
        roles14 = {b["id"]: b["role"] for b in pages[1]["blocks"]}
        self.assertEqual({"P14B01": "figure_text", "P14B02": "figure_text", "P14B03": "caption"}, roles14)


class DeepSeekBlindFixesTests(unittest.TestCase):
    def test_wrapfigure_side_prose_does_not_block_plot_legend(self):
        pages = [{
            "page": 2, "width": 612.0, "height": 792.0, "two_column": False,
            "blocks": [
                {"id": "P02B01", "page": 2, "role": "body", "size": 10.0, "n_chars": 120, "bbox": [108, 84, 504, 127],
                 "text": "Full width prose paragraph above the wrapfigure ending with a period and many words here."},
                {"id": "P02B02", "page": 2, "role": "body", "size": 10.0, "n_chars": 110, "bbox": [108, 128, 264, 280],
                 "text": "Left wrapped body paragraph beside the plot ending with a period and sufficient words."},
                {"id": "P02B03", "page": 2, "role": "body", "size": 5.5, "n_chars": 15, "bbox": [285, 148, 328, 175],
                 "text": "3 GELU ReLU ELU"},
                {"id": "P02B10", "page": 2, "role": "caption", "size": 10.0, "n_chars": 56, "bbox": [274, 293, 504, 314],
                 "text": "Figure 1: The GELU, ReLU, and ELU."},
            ],
        }]
        parse._mark_figure_regions(pages, 10.0)
        roles = {b["id"]: b["role"] for b in pages[0]["blocks"]}
        self.assertEqual("figure_text", roles["P02B03"])
        self.assertEqual("body", roles["P02B01"])
        self.assertEqual("body", roles["P02B02"])

    def test_unsure_note_is_info_pass_and_excluded_from_xref_num_checks(self):
        seg = {"id": "S1", "page": 2, "pages": [2], "bbox": [0, 0, 100, 20], "role": "body",
               "text": "GELU ReLU ELU", "locators": []}
        res = verify.verify([seg], {"S1": "GELU ReLU ELU[待确认: 该段是图 1 第 2 页刻度，非正文]"}, {}, {}, lang="zh")
        self.assertEqual("pass", res["segments"][0]["verdict"])
        self.assertEqual(1, res["summary"]["verdicts"]["pass"])
        self.assertEqual(0, res["summary"]["verdicts"]["warn"])
        self.assertEqual({"translator_unsure": 1}, res["summary"]["issue_counts"])

    def test_glossary_abbr_shared_target_and_cross_term_consistency(self):
        gl_ok = {
            "T1": {"source": "cumulative distribution function", "target": "累积分布函数（CDF）", "abbr": "CDF", "status": "approved"},
            "T2": {"source": "CDF", "target": "累积分布函数（CDF）", "abbr": "", "status": "approved"},
        }
        self.assertEqual([], glossary.validate_glossary(gl_ok))
        tcons = assemble.term_consistency(["我们采用不同的 累积分布函数（CDF）。"], gl_ok)
        self.assertEqual(0, tcons["terms"]["T2"]["n_source_leak"])
        self.assertTrue(tcons["terms"]["T2"]["consistent"])

        gl_bad = {**gl_ok, "T3": {"source": "normal distribution", "target": "累积分布函数（CDF）", "abbr": "", "status": "approved"}}
        errs = glossary.validate_glossary(gl_bad)
        self.assertEqual(1, len(errs))
        self.assertIn("one-to-one violated", errs[0])

    def test_exclude_segments_and_change_record_dedup(self):
        s_all = {
            "segments": [
                {"id": "S001", "page": 1, "pages": [1], "bbox": [0, 0, 100, 20], "role": "heading", "text": "1 Intro", "source_blocks": ["P01B01"], "flags": {}},
                {"id": "S002", "page": 1, "pages": [1], "bbox": [0, 25, 100, 45], "role": "body", "text": "Body text.", "source_blocks": ["P01B02"], "flags": {}},
                {"id": "S003", "page": 1, "pages": [1], "bbox": [0, 50, 100, 70], "role": "body", "text": "Artifact", "source_blocks": ["P01B03"], "flags": {}},
            ],
            "excluded_blocks": [],
        }
        s_only_ex = json.loads(json.dumps(s_all))
        scope.select(s_only_ex, {"exclude_segments": ["S003"]})
        self.assertEqual(["S001", "S002"], [s["id"] for s in s_only_ex["segments"]])
        self.assertEqual("excluded_by_user", s_only_ex["excluded_blocks"][0]["role"])

        s_with_sec = json.loads(json.dumps(s_all))
        scope.select(s_with_sec, {"sections": ["1"], "exclude_segments": ["S003"]})
        self.assertEqual(["S001", "S002"], [s["id"] for s in s_with_sec["segments"]])

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "change_records.json").write_text(json.dumps([
                {"step": "source-correction", "segments": ["S002"], "reason": "manual repeat"},
                {"step": "retranslate", "segments": ["S002"], "reason": "style polish"},
            ]), encoding="utf-8")
            seg = {
                "segments": [{"id": "S002", "page": 1, "pages": [1], "bbox": [0, 25, 100, 45], "role": "body",
                              "text": "Body text.", "source_blocks": ["P01B02"], "locators": [], "flags": {}}],
                "excluded_blocks": [],
                "verbatim_blocks": [],
                "change_records": [{"step": "source_correction", "segments": ["S002"], "reason": "auto", "before": "x", "after": "Body text."}],
            }
            ver = verify.verify(seg["segments"], {"S002": "正文文本。"}, {}, {}, lang="zh")
            res = assemble.assemble(seg, {"S002": "正文文本。"}, ver, {}, {}, {"source": "a.pdf", "n_pages": 1, "backend": "pymupdf"}, out_dir, {"case_id": "c1"}, lang="zh")
            steps = [r["step"] for r in res["change_records"]]
            self.assertEqual(["source_correction", "retranslate"], steps)


class NatureChemFixesTests(unittest.TestCase):
    def test_nature_captions_banners_dropcap_and_long_top_body(self):
        self.assertTrue(parse.CAPTION_RE.match("Fig. 1 An illustration of a cobalt phthalocyanine."))
        self.assertTrue(parse.TABLE_LABEL_RE.match("Table 1 Activity and Faradaic efficiency measurements."))
        self.assertFalse(parse.CAPTION_RE.match("Fig. 1 shows the resulting voltammogram."))

        ctx = {"body_size": 9.5}
        self.assertEqual("pageheader", parse.classify({"page": 2, "bbox": [43, 15, 99, 30], "height": 782.0, "lines": ["ARTICLE"], "nchars": 7, "size": 13.9, "bold": 0.0}, ctx))
        self.assertEqual("boilerplate", parse.classify({"page": 1, "bbox": [6, 300, 11, 334], "height": 782.0, "lines": ["1234567890():,;"], "nchars": 15, "size": 5.0, "bold": 0.0}, ctx))
        self.assertEqual("pagefooter", parse.classify({"page": 2, "bbox": [43, 751, 495, 758], "height": 782.0, "lines": ["2 NATURE COMMUNICATIONS | (2019) 10:1683 | https://doi.org/10.1038/s41467-019-09626-8"], "nchars": 86, "size": 6.7, "bold": 0.0}, ctx))
        long_top_body = {"page": 4, "bbox": [43, 50, 291, 294], "height": 782.0, "lines": ["adsorbed CoPc in bicarbonate solutions Proceedings " + "x " * 120], "nchars": 300, "size": 9.4, "bold": 0.0}
        self.assertEqual("body", parse.classify(long_top_body, ctx))
        tiny_bold_label = {"page": 3, "bbox": [157, 109, 177, 117], "height": 782.0, "lines": ["CoPc(py)-P2VP"], "nchars": 13, "size": 7.8, "bold": 1.0}
        self.assertNotEqual("heading", parse.classify(tiny_bold_label, ctx))

        dropped = parse._merge_drop_caps([
            {"page": 2, "bbox": [43, 45, 67, 86], "lines": ["T"], "nchars": 1, "size": 40.9},
            {"page": 2, "bbox": [43, 50, 291, 739], "lines": ["he selective electrochemical conversion of CO2 to products."], "nchars": 57, "size": 9.4},
        ], 9.5)
        self.assertEqual(1, len(dropped))
        self.assertTrue(dropped[0]["lines"][0].startswith("The selective"))

        split_res = parse._split_leading_subheading([
            {"page": 2, "bbox": [303, 698, 551, 739], "lines": ["Results", "Surface immobilized catalysts."], "nchars": 36, "size": 9.5, "bold": 0.0},
        ])
        self.assertEqual(["Results", "Surface immobilized catalysts."], [b["lines"][0] for b in split_res])

    def test_chemistry_compound_exponent_units_and_sup_cite_guard(self):
        pr = protect_text("Rate 2.0 ± 0.1 mA∙cm^{−2}, TOF 4.3 ± 0.3 s^{−1}, slope 115 mV dec^{−1}, area 1.5 cm^{2}, catalysts^{1–4}.")
        originals = {m.original: m.kind for m in pr.marks}
        self.assertEqual("NUM", originals.get("2.0 ± 0.1 mA∙cm^{−2}"))
        self.assertEqual("NUM", originals.get("4.3 ± 0.3 s^{−1}"))
        self.assertEqual("NUM", originals.get("115 mV dec^{−1}"))
        self.assertEqual("NUM", originals.get("1.5 cm^{2}"))
        self.assertEqual("CITE", originals.get("^{1–4}"))
        self.assertNotIn("^{2}", originals)


class ChemBlindRound2FixesTests(unittest.TestCase):
    def test_version_and_superscript_references_stay_separate(self):
        src = "Compared with Example v.2.3^{7,8} and Example version 5.12^{10,11}."
        protected = protect_text(src)
        self.assertEqual(["^{7,8}", "^{10,11}"], [m.original for m in protected.marks if m.kind == "CITE"])
        translated = protected.masked.replace("Compared with", "对照").replace("and", "以及")
        marks = marks_to_json(protected.marks)
        result = verify.check_segment("S1",src,translated,marks,{},lang="zh")
        self.assertIn("v.2.3^{7,8}",result["target"])
        missing = translated.replace(protected.marks[0].surface,"7,8")
        rejected = verify.check_segment("S1",src,missing,marks,{},lang="zh")
        self.assertEqual("fail",rejected["verdict"])

    def test_numeric_bases_are_not_misclassified_as_version_references(self):
        src = "For x = 2.3^{7,8}, 10^{3}, v.2.3^{2}, 5 cm^{2}, and matrix A^{i,j}."
        self.assertFalse(any(m.kind=="CITE" for m in protect_text(src).marks))

    def test_chinese_unit_boundary_and_xref_supplementary_info_and_fig_panel_cite(self):
        src = "The Q band near 669 nm and 0.05 mM pyridine."
        pr = protect_text(src)
        nums = [m.surface for m in pr.marks if m.kind == "NUM"]
        raw = f"位于{nums[0]}附近与{nums[1]}溶解吡啶。"
        res = verify.check_segment("S1", src, raw, marks_to_json(pr.marks), {}, lang="zh")
        self.assertEqual("pass", res["verdict"])
        self.assertEqual([], res["issues"])

        pr2 = protect_text("See Supplementary Information and Fig. 3a^{12,15} and Supplementary Table 4.")
        by_kind = {(m.kind, m.original) for m in pr2.marks}
        self.assertIn(("REF", "Supplementary Table 4"), by_kind)
        self.assertIn(("CITE", "^{12,15}"), by_kind)
        self.assertNotIn(("REF", "Supplementary I"), by_kind)
        self.assertIn("Supplementary Information", pr2.masked)

    def test_smart_dehyphenation_and_table_footnote_superscripts(self):
        self.assertEqual("CoPc-P4VP", parse._merge_lines(["CoPc-", "P4VP"]))
        self.assertEqual("rate-determining", parse._merge_lines(["rate-", "determining"]))
        self.assertEqual("weak-inverse", parse._merge_lines(["weak-", "inverse"]))
        self.assertEqual("defect-rich", parse._merge_lines(["defect-", "rich"]))
        self.assertEqual("oxide- and hydroxyl-defect", parse._merge_lines(["oxide-", "and hydroxyl-defect"]))
        self.assertEqual("electrochemical", parse._merge_lines(["electro-", "chemical"]))

        lead = parse._join_spans([
            {"text": "a", "size": 4.8, "flags": 4, "origin": (47.7, 265.7), "bbox": (47.7, 261.0, 49.5, 266.0)},
            {"text": "Polymer-catalyst", "size": 6.0, "flags": 4, "origin": (49.9, 267.5), "bbox": (49.9, 262.0, 110.0, 268.0)},
        ])
        self.assertEqual("a Polymer-catalyst", lead)

        cell = parse._join_spans([
            {"text": "(D)", "size": 8.0, "flags": 4, "origin": (123.0, 131.1), "bbox": (123.0, 123.0, 134.0, 132.0)},
            {"text": "c", "size": 6.4, "flags": 5, "origin": (134.6, 128.6), "bbox": (134.6, 122.0, 137.0, 129.0)},
            {"text": "−0.88 ± 0.12", "size": 8.0, "flags": 4, "origin": (137.5, 131.1), "bbox": (137.5, 123.0, 185.0, 132.0)},
        ])
        self.assertEqual("(D)c −0.88 ± 0.12", cell)

        ph5 = parse._join_spans([
            {"text": "at pH 5", "size": 6.0, "flags": 4, "origin": (114.6, 695.2), "bbox": (114.6, 689.5, 343.0, 696.2)},
            {"text": "20", "size": 4.8, "flags": 4, "origin": (343.9, 695.2), "bbox": (343.9, 689.0, 349.0, 693.8)},
        ])
        self.assertEqual("at pH 5^{20}", ph5)

        co2 = parse._join_spans([
            {"text": "CO", "size": 9.5, "flags": 4, "origin": (43.6, 60.8), "bbox": (43.6, 52.0, 58.0, 61.5)},
            {"text": "2", "size": 6.7, "flags": 4, "origin": (58.0, 63.0), "bbox": (58.0, 57.0, 62.0, 64.0)},
        ])
        self.assertEqual("CO2", co2)

    def test_cross_page_continuation_dangling_word_uppercase_and_mixed_twocol(self):
        p7 = _page(7, [_block(7, 1, "body", "extended graphitic structures with discrete", [303.6, 440.0, 551.7, 502.3])], two_column=True)
        p8 = _page(8, [_block(8, 1, "body", "MN4 porphyrin-like active sites.", [43.6, 48.9, 291.8, 100.0])], two_column=True)
        res1 = segment.segment_document({"pages": [p7, p8]})
        self.assertEqual(1, res1["n_segments"])
        self.assertIn("with discrete MN4", res1["segments"][0]["text"])

        p5 = _page(5, [_block(5, 1, "body", "exchangeable sites that contribute to the", [303.6, 604.7, 551.7, 739.7])], two_column=True)
        p6 = _page(6, [_block(6, 1, "body", "catalytic rate within a system.", [43.6, 434.6, 291.7, 517.0])], two_column=False)
        res2 = segment.segment_document({"pages": [p5, p6]})
        self.assertEqual(1, res2["n_segments"])
        self.assertIn("contribute to the catalytic rate", res2["segments"][0]["text"])


if __name__ == "__main__":
    unittest.main()
