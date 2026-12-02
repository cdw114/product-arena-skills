import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))
import engines as E  # noqa: E402
import refmgr as R  # noqa: E402
import run_case as RC  # noqa: E402

SCRIPT = SCRIPTS / "run_case.py"
EXAMPLE = SKILL / "examples"
LIBRARY = EXAMPLE / "input" / "library.bib"
MANUSCRIPT = EXAMPLE / "input" / "manuscript.md"


class CitationWorkflowTests(unittest.TestCase):
    def test_ris_folded_fields_and_alternative_export_tags(self):
        record = R.parse_ris("TY  - JOUR\nA1  - van der\n      Maaten, Laurens\n"
                             "AU  - Hinton, Geoffrey\nT1  - Visualizing Data\n"
                             "      using t-SNE\nY1  - 2008/11/01\nKW  - visual\n"
                             "      embedding\nKW  - mapping\nER  -\n")[0]
        self.assertEqual(record.authors, ["van der Maaten, Laurens", "Hinton, Geoffrey"])
        self.assertEqual(record.title, "Visualizing Data using t-SNE")
        self.assertEqual(record.year, "2008")
        self.assertEqual(record.keywords, ["visual embedding", "mapping"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "out"

    def fixture(self, name, content):
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        return path

    def artifact(self, name):
        return (self.out / name).read_text(encoding="utf-8")

    def run_case(self, *args):
        run = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT), "--out", str(self.out),
             "--work", str(self.root / "work"), *map(str, args)],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(self.artifact("result.json"))

    def assert_same_bibliography(self, result):
        artifacts = result["artifacts"]
        manuscript = self.artifact(artifacts["manuscript_revised"])
        export = self.artifact(artifacts["reference_list"])
        self.assertEqual(re.findall(r"(?m)^\[\d+\] .+$", manuscript), export.splitlines())

    # ------------------------------------------------------------------
    # Existing 15 baseline regression tests
    # ------------------------------------------------------------------
    def test_combined_example(self):
        result = self.run_case("--input", EXAMPLE / "input", "--claim-matches", EXAMPLE / "model" / "claim_matches.json")
        self.assert_same_bibliography(result)
        citations = json.loads(self.artifact(result["artifacts"]["citation_map"]))
        entries = {e["source_key"]: e for e in json.loads(self.artifact("library_canonical.json"))}
        formal = entries["vaswani2017"]["ref_id"]
        preprint = entries["vaswani2017arxiv"]["ref_id"]
        link, = result["dedup"]["version_links"]
        self.assertEqual((formal, preprint), (link["published_ref_id"], link["preprint_ref_id"]))
        self.assertEqual(citations[1]["original_ref_ids"], [formal])
        self.assertEqual(citations[3]["original_ref_ids"], [preprint])
        self.assertEqual(citations[3]["resolved"], [preprint])
        merge, = result["dedup"]["merge_log"]
        self.assertEqual(merge["basis"][0]["signals"]["arxiv_exact"], 1)
        self.assertEqual(entries["brown2020"]["arxiv_id"], "2005.14165")
        self.assertNotIn("brown2020arxiv", entries)
        pairs = result["claim_citation"]["pairs"]
        self.assertEqual(next(p for p in pairs if p["cid"] == "C002")["verdict"], "supports")
        figure = next(p for p in pairs if p["cid"] == "C006")
        self.assertEqual(figure["verdict"], "insufficient")
        self.assertTrue(any(item.get("cid") == "C006" and "核对原图" in item.get("why", "")
                            for item in result["human_review"]))
        self.assertEqual(result["status"], "partial")

    def test_changes_in_first_appearance_update_both_exports(self):
        original = MANUSCRIPT.read_text(encoding="utf-8")
        before, references = original.split("\n## 参考文献", 1)
        moved = "此外，一些研究[7] 探讨了效率问题。"
        text = moved + "\n\n" + before.replace(moved, "") + "\n## 参考文献" + references
        manuscript = self.fixture("moved.md", text)
        result = self.run_case("--manuscript", manuscript, "--library", LIBRARY, "--task",
                               "renumber+dedup+convert:gbt7714")
        self.assert_same_bibliography(result)
        self.assertIn("Nonexistent Paper", self.artifact("references_gbt7714.txt").splitlines()[0])
        self.assertTrue(self.artifact("manuscript_revised.md").startswith("此外，一些研究[1]"))

    def test_only_verify_doi_accepts_library_without_manuscript(self):
        result = self.run_case("--library", LIBRARY, "--task", "仅核验 DOI，不用重排或去重")
        self.assertEqual(result["status"], "success")
        self.assertEqual({p.name for p in self.out.iterdir()}, {"result.json"})
        self.assertNotIn("renumber", result)
        self.assertNotIn("claim_citation", result)
        self.assertTrue(all(p["field"] == "doi" for entry in result["verification"]["entries"]
                            for p in entry["problems"]))

    def test_only_renumber_preserves_appendix_and_skips_claim_review(self):
        sample = MANUSCRIPT.read_text(encoding="utf-8")
        bibliography = sample.split("## 参考文献", 1)[1].split("[7]", 1)[0]
        manuscript = self.fixture("appendix.md", "# 引言\n\n原理见[3]。\n\n## 参考文献" + bibliography
                                  + "\n## 附录\n\n图 1（引自[1]）\n")
        result = self.run_case("--manuscript", manuscript, "--library", LIBRARY, "--task", "仅重排编号",
                               "--claim-matches", self.root / "absent.json")
        self.assertEqual(result["status"], "success")
        self.assert_same_bibliography(result)
        self.assertIn("## 附录\n\n图 1（引自[2]）", self.artifact("manuscript_revised.md"))
        self.assertNotIn("claim_citation", result)
        self.assertNotIn("dedup", result)
        self.assertNotIn("verification", result)
        self.assertNotIn("library_canonical", result["artifacts"])

    def test_only_check_detects_out_of_order_numbers_without_rewriting(self):
        result = self.run_case("--manuscript", MANUSCRIPT, "--library", LIBRARY, "--task", "仅检查编号一致性")
        self.assertEqual(result["actions"], ["check"])
        self.assertEqual(result["status"], "partial")
        self.assertNotIn("renumber", result)
        self.assertNotIn("claim_citation", result)
        self.assertEqual(set(result["artifacts"]), {"citation_map"})
        order_issue = next(i for i in result["consistency"]["issues"] if i["kind"] == "numbering_not_first_appearance")
        self.assertEqual(order_issue["detail"], [3, 1, 2, 4, 5, 6, 7])

    def test_only_convert_leaves_manuscript_out_of_deliverables(self):
        result = self.run_case("--manuscript", MANUSCRIPT, "--library", LIBRARY, "--task", "convert:ris")
        self.assertEqual(result["status"], "success")
        self.assertEqual(set(result["artifacts"]), {"reference_list"})
        self.assertIn("TY  - ", self.artifact("references_ris.ris"))

    def test_insert_assigns_a_number_and_writes_the_matching_bibliography(self):
        self.fixture("manuscript.txt", "Transformer 架构摒弃了循环结构。")
        insertions = [{"sentence": "Transformer 架构摒弃了循环结构。", "ref_keys": ["vaswani2017"],
                       "anchor": "sentence-end", "form": "numeric"}]
        result = self.run_case("--input", self.root, "--library", LIBRARY, "--task", "insert",
                               "--insertions", self.fixture("insertions.json", json.dumps(insertions)))
        self.assertEqual(result["status"], "success")
        self.assert_same_bibliography(result)
        self.assertIn("Transformer 架构摒弃了循环结构[1]。", self.artifact("manuscript_revised.txt"))
        self.assertIn("Advances in Neural Information Processing Systems",
                      self.artifact("references_gbt7714.txt").splitlines()[0])
        self.assertNotIn("claim_citation", result)

    def test_ambiguous_insertion_is_skipped_unless_a_paragraph_disambiguates(self):
        sentence = "该架构使用注意力机制。"
        manuscript = self.fixture("repeat.txt", f"{sentence}\n\n{sentence}\n")
        judgment = {"sentence": sentence, "ref_keys": ["vaswani2017"]}
        result = self.run_case("--manuscript", manuscript, "--library", LIBRARY, "--task", "insert",
                               "--insertions", self.fixture("insertions.json", json.dumps([judgment])))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["insertions"], [])
        self.assertEqual(result["skipped_insertions"][0]["reason"], "ambiguous_match")
        result = self.run_case("--manuscript", manuscript, "--library", LIBRARY, "--task", "insert",
                               "--insertions", self.fixture("insertions.json", json.dumps([{**judgment, "paragraph": 2}])))
        self.assertEqual(result["status"], "success")
        self.assertTrue(self.artifact("manuscript_revised.txt").startswith(f"{sentence}\n\n该架构使用注意力机制[1]。"))

    def test_original_reference_text_survives_when_there_is_no_separate_library(self):
        long_reference = "A. Writer. " + "A title that must stay intact. " * 8 + "Test Proceedings. 2020."
        ms = f"# 正文\n\n原理见[1]。\n\n## 参考文献\n\n[1] {long_reference}\n"
        result = self.run_case("--manuscript", self.fixture("long.md", ms), "--task", "renumber")
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.artifact("references_gbt7714.txt"), f"[1] {long_reference}")

    def test_unresolved_marker_cannot_collide_with_a_new_number(self):
        text = "# 正文\n\n未知[1]。已知[2]。\n\n## 参考文献\n\n[2] Deep learning, 2015.\n"
        manuscript = self.fixture("unresolved.md", text)
        result = self.run_case("--manuscript", manuscript, "--library", LIBRARY, "--task",
                               "renumber+convert:gbt7714")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["renumber"]["unresolved"][0]["keys"], ["n:1"])
        self.assertNotIn("manuscript_revised", result["artifacts"])
        self.assertNotIn("reference_list", result["artifacts"])

    def test_figure_cannot_be_supported_by_an_abstract_passage(self):
        judgments = [{"cid": "C006", "ref_id": "R001", "verdict": "supports",
                      "claim_focus": "图 1 示意图（引自[1]）", "basis": "架构介绍",
                      "evidence": {"kind": "abstract", "source": "Vaswani 2017",
                                   "locator": "Abstract", "excerpt": "dispensing with recurrence"}}]
        result = self.run_case("--input", EXAMPLE / "input", "--task", "consistency", "--claim-matches",
                               self.fixture("figure.json", json.dumps(judgments)))
        figure = next(p for p in result["claim_citation"]["pairs"] if p["cid"] == "C006")
        self.assertEqual(figure["verdict"], "insufficient")
        self.assertIn("原图", figure["basis"])

    def test_abstract_excerpts_must_exist_in_supplied_record(self):
        judgment = {"cid": "C002", "ref_id": "R001", "verdict": "supports",
                    "claim_focus": "Transformer 架构摒弃了循环结构", "basis": "摘要支持",
                    "evidence": {"kind": "abstract", "source": "Vaswani 2017",
                                 "locator": "Abstract", "excerpt": "a sentence not in the abstract"}}
        result = self.run_case("--input", EXAMPLE / "input", "--task", "consistency", "--claim-matches",
                               self.fixture("abstract.json", json.dumps([judgment])))
        claim = next(p for p in result["claim_citation"]["pairs"] if p["cid"] == "C002")
        self.assertEqual(claim["verdict"], "insufficient")
        self.assertIn("找不到", claim["basis"])

    def test_dedup_does_not_cross_distinct_dois_via_an_incomplete_record(self):
        bib = """
@article{left, title={A synthetic example of version resolution}, author={Example, Ada}, year={2020},
  journal={Synthetic Fixture}, doi={10.54321/left}}
@misc{bridge, title={A synthetic example of version resolution}, author={Example, Ada}, year={2020}}
@article{right, title={A synthetic example of version resolution}, author={Example, Ada}, year={2020},
  journal={Synthetic Fixture}, doi={10.54321/right}}
"""
        result = self.run_case("--library", self.fixture("bridge.bib", bib), "--task", "dedup")
        records = json.loads(self.artifact("library_canonical.json"))
        self.assertEqual({e["doi"] for e in records}, {"10.54321/left", "10.54321/right"})
        self.assertEqual(result["dedup"]["stats"]["merged"], 1)
        self.assertEqual(result["status"], "partial")

    def test_dedup_resolves_tied_exports_before_marking_reference_unmatched(self):
        bib = """
@article{from_one, title={A synthetic test of tied exports}, author={Example, Ada}, year={2020},
  journal={Synthetic Fixture}}
@article{from_two, title={A synthetic test of tied exports}, author={Example, Ada}, year={2020},
  journal={Synthetic Fixture}}
"""
        text = """# 正文

第一处引用[1]，第二处也引用该研究 (Example, 2020)。

## 参考文献

[1] A. Example. A synthetic test of tied exports[J]. Synthetic Fixture, 2020.
"""
        result = self.run_case("--manuscript", self.fixture("tied.md", text),
                               "--library", self.fixture("duplicates.bib", bib), "--task", "dedup+renumber+convert:gbt7714")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["dedup"]["stats"]["merged"], 1)
        citations = json.loads(self.artifact("citation_map.json"))
        self.assertEqual([c["resolved"] for c in citations], [["R001"], ["R001"]])
        self.assertEqual(len(self.artifact("references_gbt7714.txt").splitlines()), 1)

    def test_publication_reference_does_not_fall_back_to_a_preprint(self):
        preprint = """
@misc{vaswani2017arxiv, title={Attention Is All You Need}, author={Vaswani, Ashish},
  year={2017}, eprint={1706.03762}, archiveprefix={arXiv}}
"""
        manuscript = "# 正文\n\n架构见[1]。\n\n## 参考文献\n\n[1] Attention Is All You Need[C]. NeurIPS, 2017.\n"
        result = self.run_case("--manuscript", self.fixture("paper.md", manuscript), "--library",
                               self.fixture("preprint.bib", preprint), "--task", "renumber")
        self.assertEqual(result["status"], "partial")
        citations = json.loads(self.artifact("citation_map.json"))
        self.assertTrue(citations[0]["original_ref_ids"][0].startswith("U"))
        self.assertIn("NeurIPS", self.artifact("references_gbt7714.txt").splitlines()[0])

    # ------------------------------------------------------------------
    # New regression tests for the 8 diagnosed problem areas
    # ------------------------------------------------------------------
    def test_english_and_mixed_adjacent_word_citations_and_insert(self):
        text = (
            "# Introduction\n\n"
            "Attention models[2] outperform RNNs[1]. Mixed 使用BERT[2] also works.\n\n"
            "We apply deep learning here.\n\n"
            "## References\n\n"
            "[1] Deep learning, 2015.\n"
            "[2] BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding, 2019.\n"
        )
        ins = [{"sentence": "We apply deep learning here.", "ref_keys": ["lecun2015"], "anchor": "sentence-end"}]
        result = self.run_case("--manuscript", self.fixture("en.md", text), "--library", LIBRARY,
                               "--task", "insert+renumber+convert:gbt7714",
                               "--insertions", self.fixture("ins.json", json.dumps(ins)))
        self.assertEqual(result["status"], "success")
        self.assert_same_bibliography(result)
        revised = self.artifact("manuscript_revised.md")
        self.assertIn("Attention models[1] outperform RNNs[2].", revised)
        self.assertIn("使用BERT[1]", revised)
        self.assertIn("We apply deep learning here[2].", revised)

    def test_gbt7714_formatting_rules(self):
        entries = [
            R.Entry(ref_id="R1", type="journal-article", title="Deep learning",
                    authors=["LeCun, Yann", "Bengio, Yoshua", "Hinton, Geoffrey"],
                    year="2015", journal="Nature", volume="521", issue="7553", pages="436-444",
                    doi="https://doi.org/10.1038/nature14539"),
            R.Entry(ref_id="R2", type="conference-paper", title="BERT",
                    authors=["Devlin, Jacob", "Chang, Ming-Wei", "Lee, Kenton", "Toutanova, Kristina"],
                    year="2019", journal="NAACL-HLT", pages="4171-4186"),
            R.Entry(ref_id="R3", type="preprint", title="GPT-3",
                    authors=["Brown, Tom B.", "others"], year="2020", arxiv_id="2005.14165"),
            R.Entry(ref_id="R4", type="webpage", title="Docs",
                    authors=["Smith, John"], year="2024", url="https://example.com"),
            R.Entry(ref_id="R5", type="thesis-phd", title="Dissertation",
                    authors=["张英"], year="2021", journal="清华大学", language="zh"),
        ]
        conv = E.convert(R.Library(entries), "gbt7714", lang_order="none")
        lines = conv["full_text"].splitlines()
        self.assertEqual(lines[0], "[1] LECUN Y, BENGIO Y, HINTON G. Deep learning[J]. Nature, 2015, 521(7553): 436-444. DOI: 10.1038/nature14539.")
        self.assertEqual(lines[1], "[2] DEVLIN J, CHANG M W, LEE K, et al. BERT[C]//NAACL-HLT. 2019: 4171-4186.")
        self.assertEqual(lines[2], "[3] BROWN T B, et al. GPT-3[Z]. arXiv:2005.14165, 2020.")
        self.assertEqual(lines[3], "[4] SMITH J. Docs[EB/OL]. (2024). https://example.com.")
        self.assertEqual(lines[4], "[5] 张英. Dissertation[D]. 清华大学, 2021.")

    def test_apa7_sorting_disambiguation_preprint_and_zh_inline(self):
        bib = """
@article{smith2020b, title={Zebra study}, author={Smith, Alice}, year={2020}, journal={J. Test}, volume={12}, number={3}, pages={10--20}}
@article{smith2020a, title={Alpha study}, author={Smith, Alice}, year={2020}, journal={J. Test}, volume={12}, number={1}, pages={1--9}}
@misc{vaswani2017arxiv, title={Attention Is All You Need}, author={Vaswani, Ashish and Shazeer, Noam}, year={2017}, eprint={1706.03762}, archiveprefix={arXiv}}
@article{zhang2020, title={中文文本分类}, author={张英 and 李明}, year={2020}, journal={计算机学报}, volume={43}, number={5}, pages={1--10}, language={zh}}
"""
        text = (
            "# 引言\n\n"
            "多引测试[4,3]，同作者同年[2]与[1]。\n\n"
            "## 参考文献\n\n"
            "[1] Alpha study, 2020.\n"
            "[2] Zebra study, 2020.\n"
            "[3] Attention Is All You Need, 2017.\n"
            "[4] 中文文本分类, 2020.\n"
        )
        result = self.run_case("--manuscript", self.fixture("apa.md", text),
                               "--library", self.fixture("apa.bib", bib),
                               "--task", "renumber+convert:apa7")
        self.assertEqual(result["status"], "success")
        revised = self.artifact("manuscript_revised.md")
        self.assertIn("(Vaswani & Shazeer, 2017; 张英 & 李明, 2020)", revised)
        self.assertIn("(Smith, 2020b)", revised)
        self.assertIn("(Smith, 2020a)", revised)
        apa_lines = self.artifact("references_apa7.txt").splitlines()
        self.assertTrue(apa_lines[0].startswith("Smith, A. (2020a). Alpha study."))
        self.assertTrue(apa_lines[1].startswith("Smith, A. (2020b). Zebra study."))
        self.assertIn("*12*(1), 1–9.", apa_lines[0])
        self.assertIn("[Preprint]. arXiv.", apa_lines[2])
        self.assertNotIn("PsyArXiv", apa_lines[2])
        self.assertNotIn("张英 & 张", revised)

    def test_chinese_cnki_ay_and_docx_without_mojibake(self):
        cnki = (
            "Title: 基于注意力的分类\n"
            "Author: 张英; 李明\n"
            "刊名: 计算机学报\n"
            "摘要: 本文验证了中文标签解析。\n"
            "出版年: 2020\n"
            "文献类型: 期刊论文\n"
            "备注: 测试备注\n"
        )
        ents, fmt = R.parse_library(cnki, "txt")
        self.assertEqual(fmt, "cnki/tagged-text")
        self.assertEqual(ents[0].journal, "计算机学报")
        self.assertEqual(ents[0].abstract, "本文验证了中文标签解析。")
        self.assertEqual(ents[0].type, "journal-article")
        self.assertEqual(ents[0].note, "测试备注")

        ms = R.parse_manuscript("如张英等（2020）和(张英与李明, 2020)所示。\n")
        lib = R.Library([R.Entry(ref_id="R001", type="journal-article", title="基于注意力的分类",
                                 authors=["张英", "李明"], year="2020", journal="计算机学报", language="zh")])
        R.resolve_citations(ms, lib)
        self.assertEqual([c.resolved for c in ms.citations], [["R001"], ["R001"]])

        # Build minimal docx with Chinese style name "标题 1"
        docx_path = self.root / "zh.docx"
        with zipfile.ZipFile(docx_path, "w") as z:
            z.writestr("word/styles.xml", (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:style w:type="paragraph" w:styleId="S1"><w:name w:val="标题 1"/></w:style>'
                '</w:styles>'
            ))
            z.writestr("word/document.xml", (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body>'
                '<w:p><w:pPr><w:pStyle w:val="S1"/></w:pPr><w:r><w:t>引言</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>方法有效</w:t></w:r><w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:t>1</w:t></w:r><w:r><w:t>。</w:t></w:r></w:p>'
                '</w:body></w:document>'
            ))
        extracted = R.docx_to_text(str(docx_path))
        self.assertIn("# 引言", extracted)
        self.assertIn("^[1]", extracted)

    def test_bibtex_quoted_commas_inner_braces_and_doi_norm(self):
        bib = '''
@article{k1,
  title = "Deep Learning, Part 1",
  author = {LeCun, Yann},
  journal = {Nature},
  year = {2015},
  volume = {521},
  pages = {436--444},
  doi = {https://doi.org/10.1038/nature14539}
}
@inproceedings{k2,
  title = {{BERT}: Pre-training of {Deep} Transformers},
  author = {Devlin, Jacob},
  booktitle = {NAACL},
  year = {2019}
}
'''
        ents = R.parse_bibtex(bib)
        self.assertEqual(ents[0].title, "Deep Learning, Part 1")
        self.assertEqual(ents[0].doi, "10.1038/nature14539")
        self.assertEqual(ents[1].title, "BERT: Pre-training of Deep Transformers")
        lib = R.Library(ents)
        for i, e in enumerate(lib.entries, 1):
            e.ref_id = f"R{i:03d}"
        rep = E.verify_entries(lib)
        self.assertEqual(rep["summary"]["errors"], 0)

    def test_narrative_ay_unnumbered_reflist_and_subsection_references(self):
        text = (
            "# 引言\n\n"
            "Vaswani et al. (2017) 提出了 Transformer，而 LeCun (2015a) 总结了深度学习。\n\n"
            "## 参考文献\n\n"
            "### 英文文献\n\n"
            "LeCun, Y. (2015a). Deep learning. *Nature*, *521*(7553), 436-444.\n\n"
            "Vaswani, A., & Shazeer, N. (2017). Attention is all you need. In *NeurIPS*.\n\n"
            "## 附录\n\n"
            "补充说明。\n"
        )
        ms = R.parse_manuscript(text)
        self.assertEqual(len(ms.citations), 2)
        self.assertEqual(ms.citations[0].style, "author-year-narrative")
        self.assertEqual(len(ms.ref_list_items), 2)
        self.assertTrue(all(it.get("unnumbered") for it in ms.ref_list_items))
        self.assertNotIn("补充说明", ms.text[ms.ref_section_range[0]:ms.ref_section_range[1]])

        lib = R.Library([
            R.Entry(ref_id="R001", type="journal-article", title="Zebra", authors=["LeCun, Yann"], year="2015"),
            R.Entry(ref_id="R002", type="journal-article", title="Alpha", authors=["LeCun, Yann"], year="2015"),
            R.Entry(ref_id="R003", type="conference-paper", title="Attention", authors=["Vaswani, Ashish"], year="2017"),
        ])
        R.resolve_citations(ms, lib)
        self.assertEqual(ms.citations[0].resolved, ["R003"])
        self.assertEqual(ms.citations[1].resolved, ["R002"])  # Alpha sorts before Zebra -> 2015a

    def test_abbrev_sentence_split_adjacent_merge_and_anchor_checks(self):
        text = (
            "# Intro\n\n"
            "As shown by Vaswani et al. [1][2], attention works.\n\n"
            "First sentence has no cite. Second sentence hangs at end.[1]\n\n"
            "See Fig. 1 [2] for details.\n\n"
            "图 1 示意图（引自[1]）\n\n"
            "## References\n\n"
            "[1] Deep learning, 2015.\n"
            "[2] Attention is All you Need, 2017.\n"
        )
        ms = R.parse_manuscript(text)
        self.assertIn("As shown by Vaswani et al. [1]", ms.citations[0].claim)
        self.assertEqual(ms.citations[2].anchor_status, "after-punctuation")
        self.assertIn("See Fig. 1 [2] for details.", ms.citations[3].claim)

        lib = R.Library.from_list([
            {"ref_id": "R001", "type": "journal-article", "title": "Deep learning", "authors": ["LeCun, Yann"], "year": "2015", "journal": "Nature"},
            {"ref_id": "R002", "type": "conference-paper", "title": "Attention is All you Need", "authors": ["Vaswani, Ashish"], "year": "2017", "journal": "NeurIPS"},
        ])
        R.resolve_citations(ms, lib)
        rn = E.renumber(ms, lib, "numeric", "gbt")
        self.assertIn("Vaswani et al. [1,2],", rn["new_text"])
        self.assertTrue(E.check_numbered_output(ms, rn))
        cons = E.consistency_check(ms, lib, rn)
        kinds = {i["kind"] for i in cons["issues"]}
        self.assertIn("citation_after_punctuation", kinds)
        self.assertIn("citation_at_paragraph_end", kinds)
        self.assertNotIn("citation_in_caption_only", kinds)

    def test_dedup_arxiv_versions_corr_and_surname_equiv(self):
        a1 = R.Entry(ref_id="R001", type="preprint", title="Attention Is All You Need",
                     authors=["Vaswani, Ashish", "others"], year="2017", arxiv_id="1706.03762")
        a2 = R.Entry(ref_id="R002", type="journal-article", title="Attention Is All You Need",
                     authors=["Vaswani, Ashish", "Shazeer, Noam"], year="2017", journal="CoRR", volume="abs/1706.03762")
        # Parse via parse_bibtex to verify CoRR -> preprint
        bib = """
@article{v1, title={Attention Is All You Need}, author={Vaswani, Ashish and others}, year={2017}, journal={CoRR}, volume={abs/1706.03762}}
@misc{v7, title={Attention Is All You Need}, author={Vaswani, Ashish and Shazeer, Noam}, year={2017}, eprint={1706.03762v7}, archiveprefix={arXiv}}
"""
        ents = R.parse_bibtex(bib)
        self.assertEqual(ents[0].type, "preprint")
        for i, e in enumerate(ents, 1):
            e.ref_id = f"R{i:03d}"
        dd = E.dedupe(R.Library(ents))
        self.assertEqual(dd["stats"]["merged"], 1)
        merged = dd["library"].entries[0]
        self.assertEqual(merged.arxiv_id, "1706.03762v7")
        self.assertEqual(merged.authors, ["Vaswani, Ashish", "Shazeer, Noam"])

        self.assertFalse(R.surname_equiv("li", "lin"))
        self.assertFalse(R.surname_equiv("he", "hendrycks"))
        self.assertTrue(R.surname_equiv("wang", "王"))
        self.assertTrue(R.surname_equiv("wang", "汪"))

    def test_verify_fabrication_risk_and_claim_focus_relaxation(self):
        lib = R.Library([
            R.Entry(ref_id="R001", type="journal-article", title="Valid Paper", authors=["A"], year="2020", journal="J", pages="500-400", doi="https://doi.org/10.1000/xyz1"),
            R.Entry(ref_id="R002", type="preprint", title="Preprint", authors=["B"], year="2020", arxiv_id="2005.14165"),
            R.Entry(ref_id="R003", type="other", title="Unknown Author. Nonexistent Paper[J]. Journal of Nothing, 2099.", verification={"status": "no_library_match"}),
            R.Entry(ref_id="R004", type="journal-article", title="Future Paper", authors=["C"], year="2099", journal="Future J"),
        ])
        rep = E.verify_entries(lib)
        by_id = {r["ref_id"]: r for r in rep["entries"]}
        self.assertEqual(by_id["R001"]["fabrication_risk"], "low")
        self.assertIn("invalid_page_range", {p["issue"] for p in by_id["R001"]["problems"]})
        self.assertEqual(by_id["R002"]["fabrication_risk"], "low")
        self.assertEqual(by_id["R003"]["fabrication_risk"], "high")
        self.assertEqual(by_id["R004"]["fabrication_risk"], "high")
        self.assertIn("future_year", {p["issue"] for p in by_id["R004"]["problems"]})

        # assess_claim should allow claim_focus without inline [5]
        pair = {"cid": "C004", "ref_id": "R001", "claim": "近年来，大规模预训练模型[5] 引起了广泛关注。",
                "anchor": "mid-sentence", "evidence_needed": "claim_support"}
        entry = R.Entry(ref_id="R001", title="T", abstract="Large pre-trained models attracted wide attention recently.")
        res = E.assess_claim(pair, {
            "verdict": "supports",
            "claim_focus": "大规模预训练模型 引起了广泛关注",
            "basis": "摘要明确支持。",
            "evidence": {"kind": "abstract", "source": "lib#k", "locator": "Abstract", "excerpt": "large pre-trained models attracted wide attention"},
        }, entry)
        self.assertEqual(res["verdict"], "supports")

    def test_actions_style_multi_export_tex_and_harbor_contract(self):
        self.assertEqual(RC.detect_actions("重排编号，不要核验 DOI"), ["renumber"])
        ms = R.parse_manuscript("")
        self.assertEqual(RC.detect_style("把 APA 转为 GB/T 7714", ms), ("numeric", "gbt"))

        tex = self.fixture("paper.tex", "\\section{Intro}\nDeep learning\\cite{lecun2015} works.\n")
        case = {
            "case_id": "harbor-tex-01",
            "manuscript": str(tex),
            "library": str(LIBRARY),
            "task": "重排并同时导出 GB/T 7714 和 BibTeX",
            "output_contract": {
                "type": "object",
                "required": ["case_id", "status", "revised_manuscript", "reference_list", "library_export", "custom_missing"],
                "artifacts": [{"path": "references_bibtex.bib", "required": True}],
            },
        }
        case_path = self.fixture("case.json", json.dumps(case, ensure_ascii=False))
        plan_path = self.fixture("plan.json", json.dumps({"fields": {"custom_missing": {"text": "provided-by-plan"}}}))
        result = self.run_case("--input", self.root, "--output-plan", plan_path)
        self.assertEqual(result["case_id"], "harbor-tex-01")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["output_contract_check"]["missing"], [])
        self.assertEqual(result["output_contract_check"]["artifact_errors"], [])
        self.assertEqual(result["custom_missing"], "provided-by-plan")
        self.assertIn("references_bibtex.bib", result["artifacts"]["library_export"])
        self.assertIn("Deep learning[1] works.", result["revised_manuscript"])
        self.assertEqual(len(result["conversions"]), 2)
        self.assertTrue(case_path.exists())

    # ------------------------------------------------------------------
    # Round-2 adversarial edge-case regressions (#1 - #12)
    # ------------------------------------------------------------------
    def test_narrative_stopwords_and_math_spans_do_not_trigger_unresolved(self):
        text = (
            "# 引言\n\n"
            "ImageNet (2009) 包含大量图像[1]。该方法（2020）表现良好[1]。\n\n"
            "We sample $x \\in [1, 2]$ uniformly before testing[1].\n\n"
            "## 参考文献\n\n"
            "[1] Deep learning, 2015.\n"
        )
        result = self.run_case("--manuscript", self.fixture("math_narr.md", text), "--library", LIBRARY,
                               "--task", "renumber+convert:gbt7714")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["renumber"]["unresolved"], [])
        self.assertEqual(result["stats"]["citations"], 3)
        revised = self.artifact("manuscript_revised.md")
        self.assertIn("$x \\in [1, 2]$", revised)
        self.assertIn("ImageNet (2009)", revised)

    def test_bold_ref_heading_does_not_swallow_appendix_and_table_prose_not_caption(self):
        text = (
            "# 正文\n\n"
            "Prior work exists. LeCun (2015) reviewed it.\n\n"
            "Table 2 summarizes the results [1].\n\n"
            "**参考文献**\n\n"
            "[1] Deep learning, 2015.\n\n"
            "## 附录\n\n"
            "附录内容很重要。\n"
        )
        ms = R.parse_manuscript(text)
        self.assertEqual(ms.citations[0].anchor_status, "mid-sentence")
        self.assertEqual(ms.citations[1].anchor_status, "sentence-end")
        result = self.run_case("--manuscript", self.fixture("bold_ref.md", text), "--library", LIBRARY,
                               "--task", "renumber")
        self.assertEqual(result["status"], "success")
        revised = self.artifact("manuscript_revised.md")
        self.assertIn("## 附录\n\n附录内容很重要。", revised)

    def test_multi_format_renumber_gbt7714_and_apa7_stay_distinct(self):
        text = "# 正文\n\n突破[1]。\n\n## 参考文献\n\n[1] Deep learning[J]. Nature, 2015.\n"
        result = self.run_case("--manuscript", self.fixture("multi.md", text), "--library", LIBRARY,
                               "--task", "renumber+convert:gbt7714+convert:apa7")
        self.assertEqual(result["status"], "success")
        self.assertEqual([c["style"] for c in result["conversions"]], ["gbt7714", "apa7"])
        gbt = self.artifact("references_gbt7714.txt")
        apa = self.artifact("references_apa7.txt")
        self.assertTrue(gbt.startswith("[1] LECUN Y"))
        self.assertIn("Brown, T. B., et al. (2020a).", apa)
        self.assertIn("LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning.", apa)
        self.assertFalse(apa.startswith("[1]"))

    def test_latex_thebibliography_stays_inside_document(self):
        tex = (
            "\\documentclass{article}\n\\begin{document}\n"
            "Deep learning\\cite{lecun2015} and attention\\cite{vaswani2017}.\n"
            "\\begin{thebibliography}{9}\n"
            "\\bibitem{vaswani2017} Vaswani A. Attention. NeurIPS, 2017.\n"
            "\\bibitem{lecun2015} LeCun Y. Deep learning. Nature, 2015.\n"
            "\\end{thebibliography}\n"
            "\\end{document}\n"
        )
        result = self.run_case("--manuscript", self.fixture("paper.tex", tex), "--library", LIBRARY,
                               "--task", "renumber")
        self.assertEqual(result["status"], "success")
        rev = self.artifact("manuscript_revised.tex")
        self.assertIn("\\begin{thebibliography}{9}", rev)
        self.assertLess(rev.index("\\end{thebibliography}"), rev.index("\\end{document}"))
        self.assertLess(rev.index("\\bibitem{lecun2015}"), rev.index("\\bibitem{vaswani2017}"))
        self.assertIn("\\bibitem{lecun2015} LeCun Y. Deep learning. Nature, 2015.", rev)

    def test_apa_no_library_and_unnumbered_out_of_library_detection(self):
        apa_ms = (
            "# Intro\n\nDeep nets work (LeCun, 2015).\n\n"
            "## References\n\n"
            "LeCun, Y. (2015). Deep learning. Nature, 521, 436-444.\n"
        )
        res1 = self.run_case("--manuscript", self.fixture("apa_nolib.md", apa_ms), "--task", "renumber")
        self.assertEqual(res1["status"], "success")
        self.assertEqual(res1["renumber"]["unresolved"], [])

        apa_fabricated = (
            "# Intro\n\nReal work (LeCun, 2015) and fake work (Ghost, 2099).\n\n"
            "## References\n\n"
            "LeCun, Y. (2015). Deep learning. Nature, 521, 436-444.\n"
            "Ghost, X. (2099). Nonexistent Paper. Journal of Nothing.\n"
        )
        res2 = self.run_case("--manuscript", self.fixture("apa_fab.md", apa_fabricated),
                             "--library", LIBRARY, "--task", "renumber+verify")
        self.assertEqual(res2["status"], "partial")
        self.assertTrue(any(e["status"] == "not_in_library" for e in res2["verification"]["entries"]))

    def test_mixed_adjacent_merge_zh_apa_spacing_isbn_issn_and_cid_fallback(self):
        # Mixed [1]\cite{vaswani2017} merges into [1,2], and Chinese -> APA doesn't insert stray space
        text = "# 正文\n\n突破[1]\\cite{vaswani2017}。\n\n## 参考文献\n\n[1] Deep learning[J]. Nature, 2015.\n"
        ms = R.parse_manuscript(text)
        lib_entries, _ = R.parse_library_file(str(LIBRARY))
        for i, e in enumerate(lib_entries, 1):
            e.ref_id = f"R{i:03d}"
        lib = R.Library(lib_entries)
        R.resolve_citations(ms, lib)
        rn_num = E.renumber(ms, lib, "numeric", "gbt")
        self.assertIn("突破[1,2]。", rn_num["new_text"])
        self.assertTrue(E.check_numbered_output(ms, rn_num))

        ms_zh = R.parse_manuscript("深度学习取得突破[1]。\n\n## 参考文献\n\n[1] Deep learning[J]. Nature, 2015.\n")
        R.resolve_citations(ms_zh, lib)
        rn_apa = E.renumber(ms_zh, lib, "author-year", "apa7")
        self.assertIn("深度学习取得突破(LeCun et al., 2015)。", rn_apa["new_text"])

        # ISBN/ISSN checksum checks
        bad_lib = R.Library([
            R.Entry(ref_id="B1", type="book", title="Book Bad ISBN", authors=["A"], year="2020",
                    publisher="P", isbn="978-0-306-40615-8", issn="1234-5678"),
            R.Entry(ref_id="B2", type="book", title="Book Good ISBN", authors=["A"], year="2020",
                    publisher="P", isbn="978-0-306-40615-7", issn="0378-5955"),
        ])
        ver = E.verify_entries(bad_lib)["entries"]
        self.assertEqual({p["issue"] for p in ver[0]["problems"]}, {"invalid_isbn", "invalid_issn"})
        self.assertEqual(ver[0]["fabrication_risk"], "high")
        self.assertEqual(ver[1]["problems"], [])

        # insert+consistency claim_matches fallback when cid shifts
        c_ms = self.fixture("shift.md", "# 正文\n\n甲架构摒弃了循环结构。深度学习取得突破[1]。\n\n## 参考文献\n\n[1] Deep learning, 2015.\n")
        ins = [{"sentence": "甲架构摒弃了循环结构。", "ref_keys": ["vaswani2017"], "anchor": "sentence-end"}]
        # Caller had old cid C001 for Deep learning, which shifts to C002 after insertion
        matches = [{"cid": "C001", "ref_id": "R003", "claim_focus": "深度学习取得突破",
                    "verdict": "insufficient", "basis": "缺摘要"}]
        res = self.run_case("--manuscript", c_ms, "--library", LIBRARY, "--task", "insert+renumber+consistency",
                            "--insertions", self.fixture("ins_s.json", json.dumps(ins)),
                            "--claim-matches", self.fixture("cm_s.json", json.dumps(matches)))
        c2 = next(p for p in res["claim_citation"]["pairs"] if p["cid"] == "C002")
        self.assertEqual(c2["verdict"], "insufficient")
        self.assertEqual(c2["basis"], "缺摘要")
        self.assertNotIn("unmatched_judgments", res["claim_citation"])

        # Python 3.8 compatibility: contract.py must not use Path.is_relative_to
        self.assertNotIn("is_relative_to", (SCRIPTS / "contract.py").read_text(encoding="utf-8"))

    def test_cnki_txt_discovery_and_insert_translation_triggers(self):
        # #1 CNKI .txt discovery via find_inputs + #2 "补入缺失引用" & auto-enabled --insertions/--translations
        case_dir = Path(self.fixture("dummy.txt", "")).parent / "cnki_case"
        case_dir.mkdir(exist_ok=True)
        (case_dir / "lib_cnki.txt").write_text(
            "Title: 深度学习综述\nAuthor: 张三; 李四\nSource: 计算机学报\nPublished: 2020\nDOI: 10.11897/SP.J.1016.2020.00001\nAbstract: 详细摘要。\n",
            encoding="utf-8",
        )
        (case_dir / "manuscript.md").write_text("# 正文\n\n该方法显著提升了模型精度。\n\n## 参考文献\n", encoding="utf-8")
        (case_dir / "task.txt").write_text("请补入缺失引用并去重。", encoding="utf-8")
        found = RC.find_inputs(str(case_dir))
        self.assertTrue(any(p.endswith("lib_cnki.txt") for p in found["libraries"]))
        self.assertIn("insert", RC.detect_actions("请补入缺失引用"))
        ins = [{"sentence": "该方法显著提升了模型精度。", "ref_keys": ["深度学习综述"], "anchor": "sentence-end"}]
        ins_path = self.fixture("cnki_ins.json", json.dumps(ins))
        out_dir = case_dir / "out"
        work_dir = case_dir / "work"
        import subprocess, sys
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "run_case.py"), "--input", str(case_dir),
             "--out", str(out_dir), "--work", str(work_dir), "--insertions", ins_path],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(len(res["insertions"]), 1)
        self.assertIn("[1]", (out_dir / "manuscript_revised.md").read_text(encoding="utf-8"))

    def test_ay_key_free_ref_parsing_and_composite_surnames(self):
        # #3 'Ando and Zhang' -> 'ando', #4 page ranges / Andrew L. Maas / >=4 authors / 2018a/b, #5 composite & no 1-char collision
        self.assertEqual(R._ay_key("Ando and Zhang"), "ando")
        e_ando = R.parse_free_ref_line(
            "Rie Kubota Ando and Tong Zhang. 2005. A framework for learning predictive structures. JMLR, 6:1817-1853."
        )
        self.assertEqual(e_ando.year, "2005")
        self.assertIn("ando", e_ando.author_keys())
        e_akbik = R.parse_free_ref_line(
            "Alan Akbik, Duncan Blythe, and Roland Vollgraf. 2018. Contextual string embeddings. In COLING, pages 1638-1649."
        )
        self.assertEqual(e_akbik.year, "2018")
        e_maas = R.parse_free_ref_line(
            "Andrew L. Maas, Awni Y. Hannun, and Andrew Y. Ng. 2011. Learning word vectors for sentiment analysis. In ACL."
        )
        self.assertEqual(e_maas.year, "2011")
        self.assertEqual(e_maas.author_keys(), ["maas", "hannun", "ng"])
        e_vas = R.parse_free_ref_line(
            "Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N Gomez, Lukasz Kaiser, and Illia Polosukhin. 2017. Attention is all you need."
        )
        self.assertIn("vaswani", e_vas.author_keys())
        e_tks = R.parse_free_ref_line(
            "Erik F Tjong Kim Sang and Fien De Meulder. 2003. Introduction to the CoNLL-2003 shared task."
        )
        self.assertIn("tjong", e_tks.author_keys())
        e_pa = R.parse_free_ref_line("Matthew E. Peters and Luke Zettlemoyer. 2018a. Deep contextualized word representations.")
        e_pb = R.parse_free_ref_line("Matthew E. Peters and Luke Zettlemoyer. 2018b. Dissecting contextual word embeddings.")
        e_bach = R.parse_free_ref_line("Philip Bachman, Ouais Alsharif, and Doina Precup. 2014. Learning with pseudo-ensembles.")
        self.assertEqual(e_bach.authors[-1], "Doina Precup")
        e_mc = R.parse_free_ref_line("Warren S. McCulloch and Walter Pitts. 1943. A logical calculus.")
        # Test matching & non-collision (single-char key would never hijack Bachman 2014)
        e_saxe = R.Entry(ref_id="R9", authors=["Andrew M. Saxe"], year="2014", title="Exact solutions")
        e_p1 = R.Entry(ref_id="R10", authors=["Mark Gardner", "Matthew E. Peters"], year="2018", title="Other")
        for idx, e in enumerate([e_ando, e_akbik, e_maas, e_vas, e_tks, e_pa, e_pb, e_bach, e_mc, e_saxe, e_p1], 1):
            e.ref_id = f"R{idx:02d}"
        lib = R.Library([e_ando, e_akbik, e_maas, e_vas, e_tks, e_pa, e_pb, e_bach, e_mc, e_saxe, e_p1])
        self.assertEqual(R._match_author_year("ando", "2005", lib), "R01")
        self.assertEqual(R._match_author_year("vaswani", "2017", lib), "R04")
        self.assertEqual(R._match_author_year("tjong", "2003", lib), "R05")
        self.assertEqual(R._match_author_year("peters", "2018a", lib), "R06")
        self.assertEqual(R._match_author_year("peters", "2018b", lib), "R07")
        self.assertEqual(R._match_author_year("bachman", "2014", lib), "R08")

    def test_dual_narrative_after_punct_claim_arxiv_ver_apa_mix_and_zh_tiebreak(self):
        # #6 Luong et al. (2015) [23] not duplicated, #7 after-punctuation grabs preceding sentence,
        # #9 mixed_marker_styles allows author-year + author-year-narrative & anchored ref headings
        text = (
            "# 引言\n\n"
            "Luong et al. (2015) [1] 提出了注意力机制。模型计算量降低了 80%。[2] 本文继续测试该性质。\n\n"
            "## 参考文献（2 篇）\n\n"
            "[1] Luong M T. Effective approaches[C]. EMNLP, 2015.\n"
            "[2] LeCun Y. Deep learning[J]. Nature, 2015.\n"
        )
        ms = R.parse_manuscript(text)
        self.assertEqual([c.raw for c in ms.citations], ["[1]", "[2]"])
        self.assertEqual(ms.citations[1].anchor_status, "after-punctuation")
        self.assertIn("模型计算量降低了 80%。", ms.citations[1].claim)
        self.assertNotIn("本文继续测试", ms.citations[1].claim)
        self.assertEqual(len(ms.ref_list_items), 2)

        apa_ms = R.parse_manuscript(
            "LeCun (2015) proposed CNNs, building on earlier work (Vaswani et al., 2017).\n\n"
            "## References {#refs}\n\n"
            "LeCun, Y. (2015). Deep learning.\n"
            "Vaswani, A. (2017). Attention.\n"
        )
        self.assertEqual(len(apa_ms.ref_list_items), 2)
        apa_lib = R.Library([
            R.Entry(ref_id="R1", authors=["LeCun, Y."], year="2015", title="Deep learning"),
            R.Entry(ref_id="R2", authors=["Vaswani, A."], year="2017", title="Attention"),
        ])
        R.resolve_citations(apa_ms, apa_lib)
        rn = E.renumber(apa_ms, apa_lib, "author-year", "apa7")
        cons = E.consistency_check(apa_ms, apa_lib, rn)
        self.assertFalse(any(i["kind"] == "mixed_marker_styles" for i in cons["issues"]))

        # #8 best_arxiv_id picks highest version v7 over unversioned URL
        bib = (
            "@article{vaswani2017corr,\n"
            "  author = {Ashish Vaswani},\n"
            "  title = {Attention Is All You Need},\n"
            "  journal = {CoRR},\n"
            "  volume = {abs/1706.03762v7},\n"
            "  url = {http://arxiv.org/abs/1706.03762},\n"
            "  year = {2017}\n"
            "}\n"
        )
        ents = R.parse_bibtex(bib)
        self.assertEqual(ents[0].arxiv_id, "1706.03762v7")

        # #10 cross-language dedup keeps abstract-bearing Chinese original over abstractless English translation
        zh = R.Entry(ref_id="R001", type="journal-article", title="基于注意力机制的翻译模型",
                     authors=["张三", "李四"], year="2020", journal="计算机学报",
                     volume="43", pages="1-10", abstract="完整中文摘要", language="zh")
        en = R.Entry(ref_id="R002", type="journal-article", title="Attention based translation model",
                     authors=["Zhang, S.", "Li, S."], year="2020", journal="Chinese Journal of Computers",
                     volume="43", pages="1-10", abstract="", language="en")
        dd = E.dedupe(R.Library([en, zh]), [["基于注意力机制的翻译模型", "Attention based translation model"]])
        self.assertEqual(len(dd["library"].entries), 1)
        self.assertEqual(dd["library"].entries[0].title, "基于注意力机制的翻译模型")

    def test_pdf_smallcaps_multiline_refs_wrapped_ay_and_structured_convert(self):
        # I-02 R EFERENCES, I-03 multi-line unnumbered refs + hyphen repair, I-04 ALL-CAPS appendix boundary,
        # I-06 wrapped Author-Year citations, I-07 soft-wrapped claim extraction, I-23 structured convert vs pure renumber
        pdf_txt = (
            "1 INTRODUCTION\n"
            "Regularizers like dropout (Sri-\nvastava et al., 2014) and adaptive dropout (Ba &\nFrey, 2013)\n"
            "improve deep networks (Hendrycks & Gimpel, 2016) across tasks.\n\n"
            "R EFERENCES\n"
            "Jimmy Ba and Brendan Frey. Adaptive dropout for training deep neural networks. In Neural Infor-\n"
            "mation Processing Systems, 2013.\n"
            "Dan Hendrycks and Kevin Gimpel.\n"
            "Adjusting for dropout variance in batch normalization and\n"
            "weight initialization. In arXiv, 2016.\n"
            "7\n\n"
            "Nitish Srivastava, Geoffrey E. Hinton, Alex Krizhevsky, Ilya Sutskever, and Ruslan Salakhutdinov.\n"
            "Dropout: A simple way to prevent neural networks from overfitting.\n"
            "In Journal of Machine\n"
            "Learning Research, 2014.\n"
            "8\n\n"
            "A\n"
            "NEURAL NETWORK ARCHITECTURE FOR CIFAR-10 EXPERIMENTS\n"
            "Table 1: Neural network architecture.\n"
        )
        ms = R.parse_manuscript(pdf_txt, "paper.txt")
        self.assertEqual(len(ms.ref_list_items), 3)
        self.assertIn("Neural Information Processing Systems", ms.ref_list_items[0]["text"])
        self.assertEqual(len(ms.citations), 3)
        self.assertIn("improve deep networks", ms.citations[0].claim)
        self.assertIn("across tasks.", ms.citations[0].claim)

        res = self.run_case("--manuscript", self.fixture("pdf_like.txt", pdf_txt),
                            "--task", "convert:gbt7714+convert:apa7+check")
        self.assertEqual(res["stats"]["unresolved"], 0)
        gbt = self.artifact("references_gbt7714.txt")
        apa = self.artifact("references_apa7.txt")
        self.assertIn("BA J, FREY B.", gbt)
        self.assertIn("[C]//Neural Information Processing Systems", gbt)
        self.assertIn("HENDRYCKS D, GIMPEL K.", gbt)
        self.assertIn("[Z]. arXiv, 2016.", gbt)
        self.assertIn("Srivastava, N., Hinton, G. E., Krizhevsky, A., Sutskever, I., & Salakhutdinov, R. (2014).", apa)
        self.assertIn("Dropout: A simple way to prevent neural networks from overfitting.", apa)

    def test_latex_narrow_preserves_bibitem_width_locator_and_negation(self):
        # I-08 \cite[Sec.~3]{key} locator preserved, I-14 pure renumber preserves \bibitem & honors 不要做格式转换,
        # I-15 width {9} preserved, D-7 不得/禁止 negation
        self.assertEqual(RC.detect_actions("重排编号，不得编造虚假证据，不要做格式转换"), ["renumber"])
        tex = (
            "\\documentclass{article}\n\\begin{document}\n"
            "Follows \\cite[Sec.~3]{vaswani2017} and \\cite{lecun2015}.\n"
            "\\begin{thebibliography}{9}\n"
            "\\bibitem{lecun2015} Y. LeCun. Deep learning. Nature, 2015.\n"
            "\\bibitem{vaswani2017} A. Vaswani. Attention. NeurIPS, 2017.\n"
            "\\end{thebibliography}\n"
            "\\end{document}\n"
        )
        res = self.run_case(
            "--manuscript", self.fixture("narrow.tex", tex),
            "--library", LIBRARY,
            "--task", "仅重排编号，不要做格式转换，不得做论断核查",
        )
        self.assertEqual(res["status"], "success")
        rev = self.artifact("manuscript_revised.tex")
        self.assertIn("Follows [1, Sec. 3] and [2].", rev)
        self.assertIn("\\begin{thebibliography}{9}", rev)
        self.assertIn("\\bibitem{vaswani2017} A. Vaswani. Attention. NeurIPS, 2017.", rev)
        self.assertNotIn("references_gbt7714.txt", res["artifacts"].values())
        self.assertNotIn("\\end{thebibliography}\n\n\n\\end{document}", rev)

    def test_apa_zh_period_sentence_case_cnki_pinyin_risk_links_and_contract_aliases(self):
        # I-10 adjacent anchor, I-11 APA zh period, I-12 APA sentence case, I-13 CNKI Wang Xiao,
        # I-16 line-level diff, I-17 inserted \cite no mixed_marker_styles, I-18 venue low risk,
        # I-19 late arXiv version link, I-20/21 contract aliases + file override, I-22 snapshots not escaping output
        ms_adj = R.parse_manuscript("方法有效[1][2]。\n\n## 参考文献\n\n[1] A.\n[2] B.\n")
        self.assertEqual([c.anchor_status for c in ms_adj.citations], ["sentence-end", "sentence-end"])

        cnki_txt = "Title: Quantum Attention\nAuthor: Wang Xiao; Zhao Lei\nSource: Nature\nPublished: 2021\nPages: 10-20\n"
        c_ents, _ = R.parse_library(cnki_txt, "txt")
        self.assertIn("WANG X, ZHAO L.", c_ents[0].to_gbt7714())
        self.assertTrue(c_ents[0].to_apa().startswith("Wang, X., & Zhao, L. (2021)."))

        zh_e = R.Entry(ref_id="Z1", type="journal-article", title="中文分类", authors=["张英", "李明"],
                       year="2020", journal="计算机学报", volume="43", pages="1-10", language="zh")
        self.assertTrue(zh_e.to_apa().startswith("张英, & 李明. (2020)."))

        en_e = R.Entry(ref_id="E1", type="conference-paper",
                       title="BERT: Pre-training of Deep Bidirectional Transformers for CIFAR-10 and ReLU",
                       authors=["Devlin, Jacob"], year="2019", journal="NAACL", pages="1-10")
        self.assertIn("BERT: Pre-training of deep bidirectional transformers for CIFAR-10 and ReLU.", en_e.to_apa())

        # I-18 well-formed venue without DOI -> low risk
        ver = E.verify_entries(R.Library([zh_e, en_e]))["entries"]
        self.assertEqual([v["fabrication_risk"] for v in ver], ["low", "low"])

        # I-19 late 2023 arXiv v7 links with 2017 NeurIPS
        p_late = R.Entry(ref_id="R001", type="preprint", title="Attention Is All You Need",
                         authors=["Vaswani, Ashish"], year="2023", arxiv_id="1706.03762v7")
        p_pub = R.Entry(ref_id="R002", type="conference-paper", title="Attention Is All You Need",
                        authors=["Vaswani, Ashish"], year="2017", journal="NeurIPS", pages="5998-6008")
        dd = E.dedupe(R.Library([p_late, p_pub]))
        self.assertEqual(len(dd["version_links"]), 1)

        # I-16 line-level diff_summary
        ds = R.diff_summary("a\nb\nc", "a\nB\nc")
        self.assertIn("before_lines", ds["edits"][0])

        # I-17 inserted \cite no false-positive mixed_marker_styles + I-20/21 contract aliases + I-22 snapshots
        case_dir = self.root / "alias_case"
        case_dir.mkdir(exist_ok=True)
        (case_dir / "manuscript.md").write_text("# 引言\n\n该方法摒弃了循环。突破见[1]。\n\n## 参考文献\n\n[1] Deep learning, 2015.\n", encoding="utf-8")
        (case_dir / "lib.bib").write_text(LIBRARY.read_text(encoding="utf-8"), encoding="utf-8")
        case_obj = {
            "case_id": "alias-check",
            "task": "补入缺失引用，重排并导出 GB/T 7714 和 APA 7，核验元数据",
            "output_contract": {
                "type": "object",
                "required": ["status", "revised_manuscript", "references_gbt7714", "references_apa7", "verification_report", "custom_md"],
                "properties": {
                    "status": {"type": "string"},
                    "revised_manuscript": {"type": "file"},
                    "references_gbt7714": {"type": "file"},
                    "references_apa7": {"type": "file"},
                    "verification_report": {"type": "object"},
                    "custom_md": {"type": "file"},
                },
            },
        }
        (case_dir / "case.json").write_text(json.dumps(case_obj, ensure_ascii=False), encoding="utf-8")
        ins = [{"sentence": "该方法摒弃了循环。", "ref_keys": ["vaswani2017"], "anchor": "sentence-end"}]
        ins_p = self.fixture("alias_ins.json", json.dumps(ins))
        out_dir = self.root / "alias_out"
        work_dir = self.root / "alias_work"
        out_dir.mkdir(exist_ok=True)
        (out_dir / "custom_report.md").write_text("# Report\n", encoding="utf-8")
        plan_p = self.fixture("alias_plan.json", json.dumps({"fields": {"custom_md": {"file": "custom_report.md"}}}))
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "run_case.py"), "--input", str(case_dir),
             "--out", str(out_dir), "--work", str(work_dir),
             "--insertions", ins_p, "--output-plan", plan_p],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["output_contract_check"]["missing"], [])
        self.assertEqual(res["references_gbt7714"], "references_gbt7714.txt")
        self.assertEqual(res["references_apa7"], "references_apa7.txt")
        self.assertEqual(res["custom_md"], "custom_report.md")
        self.assertFalse(any(i["kind"] == "mixed_marker_styles" for i in res["consistency"]["issues"]))
        self.assertFalse(any(str(v).startswith("..") for v in res["artifacts"].values()))

    def test_round2_natcomm_pdf_and_docx_apa_chemrxiv_fixes(self):
        # B-01 zero citations with populated reference list -> status=partial + no_citations_detected
        zero_cite = "# Intro\n\nPlain text without markers.\n\n## References\n\n[1] Deep learning[J]. Nature, 2015.\n"
        r0 = self.run_case("--manuscript", self.fixture("zero_cite.md", zero_cite), "--task", "check")
        self.assertEqual(r0["status"], "partial")
        self.assertTrue(any(i["kind"] == "no_citations_detected" for i in r0["consistency"]["issues"]))

        # B-02 standalone '1.\n...' reference numbers + missing number warning + P-03 cross-page footer strip +
        # P-01/P-02/R-01/R-02 Nature end-year parsing -> journal-article [J] + V-01 venue missing on 'other'
        nat_txt = (
            "Abstract\nWe study CO2 reduction^[1,2].\n\n"
            "Methods\nElectrodes were tested^[3].\n\n"
            "References\n"
            "1.\n"
            "Benson, E. E., Kubiak, C. P., Sathrum, A. J. & Smieja, J. M. Electrocatalytic and\n"
            "homogeneous approaches to conversion of CO2 to liquid fuels. Chem. Soc.\n"
            "Rev. 38, 89–99 (2009).\n"
            "2.\n"
            "Hirst, J., Ackrell, B. A. C. & Armstrong, F. A. Global observation of hydrogen/\n"
            "deuterium isotope effects in an\n"
            "NATURE COMMUNICATIONS | https://doi.org/10.1038/s41467-019-09626-8\n"
            "ARTICLE\n"
            "NATURE COMMUNICATIONS | (2019) 10:1683 | https://doi.org/10.1038/s41467-019-09626-8 | www.nature.com/naturecommunications\n"
            "9\n"
            "--- Page 10 ---\n"
            "enzyme: direct measurement. J. Am. Chem. Soc.\n"
            "119, 7434–7441 (1997).\n"
            "3. Hori, Y. in Modern Aspects of Electrochemistry Vol. 42 (Springer, New York, 2008) 89–189.\n"
        )
        ms_nat = R.parse_manuscript(nat_txt, "nat.txt")
        self.assertEqual([h["title"] for h in ms_nat.sections[:2]], ["Abstract", "Methods"])
        self.assertEqual(len(ms_nat.ref_list_items), 3)
        self.assertNotIn("s41467-019-09626-8", ms_nat.ref_list_items[1]["text"])
        self.assertIn("hydrogen/ deuterium", ms_nat.ref_list_items[1]["text"])

        r_nat = self.run_case("--manuscript", self.fixture("nat.txt", nat_txt),
                              "--task", "convert:gbt7714+convert:apa7+check")
        self.assertEqual(r_nat["status"], "success")
        gbt_nat = self.artifact("references_gbt7714.txt")
        apa_nat = self.artifact("references_apa7.txt")
        self.assertIn("BENSON E E, KUBIAK C P, SATHRUM A J, et al.", gbt_nat)
        self.assertIn("[J]. Chem. Soc. Rev, 2009, 38: 89-99.", gbt_nat)
        self.assertNotIn("s41467-019-09626-8", gbt_nat)
        self.assertIn("Benson, E. E., Kubiak, C. P., Sathrum, A. J., & Smieja, J. M. (2009).", apa_nat)
        self.assertIn("*Chem. Soc. Rev*, *38*, 89–99.", apa_nat)

        # Missing number warning + fallback 'venue' missing on unparsed 'other' entry
        ms_gap = R.parse_manuscript("Text^[2].\n\nReferences\n2. Plain unstructured note.\n")
        self.assertTrue(any("missing reference list numbers" in w for w in ms_gap.warnings))
        e_other = R.parse_free_ref_line("Plain unstructured note.", reflist_n=1)
        self.assertIn("venue", e_other.is_incomplete())

        # B-03 PyMuPDF superscript dict restoration: cites ^[1-4] restored, chemical/unit/p1-affil skipped
        class _FakePage:
            def get_text(self, mode):
                return {
                    "height": 800.0,
                    "blocks": [{"type": 0, "lines": [
                        {"bbox": [50, 100, 300, 115], "spans": [
                            {"text": "Author Name", "flags": 0, "size": 10.0},
                            {"text": "1", "flags": 1, "size": 7.0},
                        ]},
                        {"bbox": [50, 420, 400, 435], "spans": [
                            {"text": "Reduction of CO", "flags": 0, "size": 10.0},
                            {"text": "2", "flags": 0, "size": 7.0},
                            {"text": " to fuels", "flags": 0, "size": 10.0},
                            {"text": "1–4", "flags": 1, "size": 7.0},
                            {"text": " at 10", "flags": 0, "size": 10.0},
                            {"text": "−9", "flags": 1, "size": 7.0},
                            {"text": " mA cm", "flags": 0, "size": 10.0},
                            {"text": "−2", "flags": 1, "size": 7.0},
                            {"text": " with Mg", "flags": 0, "size": 10.0},
                            {"text": "2+", "flags": 1, "size": 7.0},
                            {"text": ".", "flags": 0, "size": 10.0},
                        ]},
                    ]}],
                }

        ext_txt = R._pymupdf_extract_page(_FakePage(), 0)
        self.assertIn("Author Name1", ext_txt)
        self.assertIn("fuels^[1-4] at 10^{-9} mA cm^{-2} with Mg^{2+}.".replace("-9", "−9").replace("-2", "−2"), ext_txt)

        # P-05 ChemRxiv v1/v2 dedup + R-09 BibTeX round-trip (Işci, Josep M., preprint)
        bib_chem = (
            "@misc{f19, author={Fernández, Sergio and Luis, Josep M. and I{\\c s}ci, {\\\"U}mit}, "
            "title={Unified CO2 Mechanism}, journal={ChemRxiv}, year={2019}, doi={10.26434/chemrxiv.8311700}}\n"
            "@misc{f22, author={Fernández, Sergio and Luis, Josep M. and I{\\c s}ci, {\\\"U}mit}, "
            "title={Unified CO2 Mechanism}, journal={ChemRxiv}, year={2022}, doi={10.26434/chemrxiv.8311700.v2}}\n"
        )
        ents_c, _ = R.parse_library(bib_chem, "bib")
        for idx, e in enumerate(ents_c, 1):
            e.ref_id = f"R{idx:03d}"
        dd_c = E.dedupe(R.Library(ents_c))
        self.assertEqual(dd_c["stats"]["merged"], 1)
        self.assertEqual(dd_c["library"].entries[0].year, "2022")
        bib_out = dd_c["library"].entries[0].to_bibtex()
        self.assertIn("Luis, Josep M.", bib_out)
        self.assertIn("Işci", bib_out)
        self.assertEqual(R.parse_bibtex(bib_out)[0].type, "preprint")

        # P-06 diacritic _ay_key + P-07 caption prefix + R-03/R-05/R-08/R-07/R-06/C-03/V-04
        self.assertEqual(R._ay_key("Fernández et al."), "fernandez")
        docx_p = self.root / "tbl.docx"
        with zipfile.ZipFile(docx_p, "w") as z:
            z.writestr("word/document.xml", (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                '<w:p><w:r><w:t>研究背景（Fernandez et al., 2022）。方法说明。</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>图1 结果（数据改编自 Gao et al., 2018）。</w:t></w:r></w:p>'
                '<w:tbl>'
                '<w:tr><w:tc><w:p><w:r><w:t>Catalyst</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>FE</w:t></w:r></w:p></w:tc></w:tr>'
                '<w:tr><w:tc><w:p><w:r><w:t>CoPc</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>87%</w:t></w:r></w:p></w:tc></w:tr>'
                '</w:tbl>'
                '<w:p><w:r><w:t># References</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>Zheng, G. (1989). Old work.</w:t></w:r></w:p>'
                '</w:body></w:document>'
            ))
        md_from_docx = R.docx_to_text(str(docx_p))
        self.assertIn("| Catalyst | FE |\n| --- | --- |\n| CoPc | 87% |", md_from_docx)

        bib_multi = bib_chem + (
            "@article{zheng1989, author={{郑国栋}}, title={OTTLE研究}, journal={化学学报}, year={1989}, volume={47}, pages={575--582}}\n"
            "@article{gao2018, author={{高敦峰}}, title={Pd催化剂}, journal={电化学}, year={2018}, volume={24}, pages={757--765}}\n"
        )
        ins_list = [
            {"sentence": "方法说明。", "ref_keys": ["zheng1989"], "anchor": "sentence-end", "form": "parenthetical"},
            {"sentence": "研究背景（Fernandez et al., 2022）。", "ref_keys": ["gao2018"], "anchor": "sentence-end", "form": "footnote"},
        ]
        case_d = self.root / "r2_docx_case"
        case_d.mkdir(exist_ok=True)
        (case_d / "manuscript.docx").write_bytes(docx_p.read_bytes())
        (case_d / "lib.bib").write_text(bib_multi, encoding="utf-8")
        (case_d / "case.json").write_text(json.dumps({
            "case_id": "r2-docx",
            "task": "去重并按APA 7重排，导出APA 7",
        }, ensure_ascii=False), encoding="utf-8")
        ins_f = self.fixture("r2_ins.json", json.dumps(ins_list, ensure_ascii=False))
        out_d = self.root / "r2_out"
        work_d = self.root / "r2_work"
        subprocess.run(
            [sys.executable, str(SCRIPTS / "run_case.py"), "--input", str(case_d),
             "--out", str(out_d), "--work", str(work_d), "--insertions", ins_f],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        r_d = json.loads((out_d / "result.json").read_text(encoding="utf-8"))
        self.assertIn("insert", r_d["actions"])
        rev_d = (out_d / "manuscript_revised.md").read_text(encoding="utf-8")
        self.assertIn("[^fn1]", rev_d)
        self.assertNotIn("[^fn2]", rev_d)
        self.assertIn("（Fernández et al., 2022）", rev_d)
        self.assertIn("（数据改编自 高敦峰, 2018）", rev_d)
        apa_d = (out_d / "references_apa7.txt").read_text(encoding="utf-8").splitlines()
        self.assertLess(next(i for i, l in enumerate(apa_d) if "高敦峰" in l),
                        next(i for i, l in enumerate(apa_d) if "郑国栋" in l))
        self.assertIn("575–582", "\n".join(apa_d))
        self.assertIn("\n\n".join(apa_d), rev_d)

        # V-04 verify:doi missing DOI -> info (not warn)
        v_doi = E.verify_entries(R.Library([R.Entry(ref_id="X1", title="No DOI Paper", authors=["A"], year="2020")]), doi_only=True)
        self.assertEqual(v_doi["entries"][0]["problems"][0]["severity"], "info")


class PdfFidelityRegressions(unittest.TestCase):
    def test_headingless_references_resume_after_methods(self):
        import refmgr as R
        text = "Claim[1].\nOnline content\n1. One study. Journal (2020).\n2. Two study. Journal (2021).\n3. Three study. Journal (2022).\nMethods\nAdditional claim[4].\n4. Four study. Journal (2023).\nAcknowledgements\nThanks."
        ms = R.parse_manuscript(text)
        self.assertEqual([item["n"] for item in ms.ref_list_items], [1, 2, 3, 4])
        self.assertEqual(len(ms.citations), 2)

    def test_protected_author_number_and_numeric_ref(self):
        import refmgr as R
        text = "<!-- refmgr-protected -->Author^[2]<!-- /refmgr-protected -->\nResult (ref. 17).\n"
        ms = R.parse_manuscript(text)
        self.assertEqual([c.keys for c in ms.citations], [["n:17"]])

    def test_fidelity_rejects_non_citation_number_edit(self):
        import refmgr as R
        import engines as E
        original = R.parse_manuscript("Result is 36 per cent.")
        self.assertFalse(E.fidelity_check(original, "Result is 40 per cent.")["passed"])

if __name__ == "__main__":
    unittest.main()
