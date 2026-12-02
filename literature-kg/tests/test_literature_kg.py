import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def put_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8", newline="\n")


def get_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class LiteratureKGTest(unittest.TestCase):
    def test_partial_batch_keeps_supported_query_and_quarantines_dependencies(self):
        quote = "The instrument measured the signal and recorded the result."
        put_json(self.inputs/"paper.json", {"source_id":"s","paragraph_id":"p","text":quote})
        self.inspect()
        ev = {"source":"s","paragraph":"p","quote":quote}
        nodes = [dict(ev,id="N:i",type="method",name="instrument"), dict(ev,id="N:s",type="metric",name="signal"),
                 dict(ev,id="N:x",type="metric",name="unknown",quote="a nonexistent passage")]
        edges = [dict(ev,id="E:good",type="measures",src="N:i",dst="N:s"),
                 dict(ev,id="E:dependent",type="measures",src="N:i",dst="N:x"),
                 dict(ev,id="E:wrong",type="measures",src="N:i",dst="N:s",quote="a different measurement")]
        put_json(self.work/"batch.json", {"nodes":nodes,"edges":edges})
        queries = [{"id":qid,"query":"by_source","source":"s","claims":[{"kind":"quote",
                    "citations":[{"item":item,"source_id":"s","paragraph_id":"p"}]}],"limitations":[]}
                   for qid,item in [("Q1","E:good"),("Q2","E:dependent"),("Q3","E:wrong"),("Q4","E:good")]]
        put_json(self.work/"queries_spec.json", queries)
        inspection = self.root/"inspect"
        self.run_script("recover_partial","--work",self.work,"--out-dir",inspection)
        self.assertFalse((inspection/"graph.json").exists())
        receipt = get_json(inspection/"recovery.json")
        review = {"fingerprints":receipt["fingerprints"],
                  "items":{i["id"]:"checked against the original passage" for i in nodes+edges},
                  "queries":{"Q1":"independently supported","Q2":"reviewed","Q3":"reviewed"}}
        form = self.root/"review.json"
        put_json(form,review)
        out = self.root/"delivery"
        self.run_script("recover_partial","--work",self.work,"--out-dir",out,"--review",form)
        result = get_json(out/"result.json")
        self.assertEqual(result["status"],"partial")
        self.assertEqual([e["id"] for e in result["edges"]],["E:good"])
        self.assertEqual([q["status"] for q in result["queries"]],["ok","error","error","error"])
        self.assertIn("E:dependent", result["queries"][1]["message"])
        self.assertEqual(set(get_json(out/"recovery.json")["rejected_items"]),{"N:x","E:dependent","E:wrong"})
        other_query = self.root/"changed.json"
        put_json(other_query,[{**queries[0],"question":"An unrelated question under the same ID"}])
        self.run_script("query_kg","--graph",out/"graph.json","--batch",other_query,
                        "--out-dir",self.root/"changed",succeeds=False)
        self.assertEqual(get_json(self.root/"changed/Q1.json")["status"],"error")
        put_json(self.work/"queries_spec.json",queries[:1])
        invalid = self.root/"stale-review"
        self.run_script("recover_partial","--work",self.work,"--out-dir",invalid,"--review",form,succeeds=False)
        self.assertFalse(invalid.exists())

    def test_single_edge_rejects_unquoted_value_and_invalid_comparator_before_write(self):
        quote = "Method A scored 12 points and outperformed ConclusionNet in this trial."
        put_json(self.inputs / "paper.json", {"source_id": "s", "paragraph_id": "p", "text": quote})
        self.inspect()
        base = {"source": "s", "paragraph": "p", "quote": quote}
        nodes = [dict(base, id=identifier, type=kind, name=name) for identifier, kind, name in
                 [("N:a","method","Method A"), ("N:b","model","ConclusionNet"), ("N:c","conclusion","Finding"),
                  ("N:d","metric","score")]]
        batch = self.work / "batch.json"
        put_json(batch, {"nodes": nodes, "edges": []})
        self.graph_op("batch", "--spec", batch)
        evidence = ["--source","s","--paragraph","p","--quote",quote]
        before = self.draft.read_bytes()
        self.graph_op("add-edge","--type","reports_value","--src","N:a","--dst","N:d",
                      "--metric","score","--unit","points","--value","999",*evidence,succeeds=False)
        self.graph_op("add-edge","--type","outperforms","--src","N:a","--dst","N:c",*evidence,succeeds=False)
        self.assertEqual(before, self.draft.read_bytes())
        self.graph_op("add-edge","--type","reports_value","--src","N:a","--dst","N:d",
                      "--metric","score","--unit","points","--value","12",*evidence)
        self.graph_op("add-edge","--type","outperforms","--src","N:a","--dst","N:b",*evidence)
        self.assertEqual(len(get_json(self.draft)["edges"]), 2)

    def test_partial_query_replay_preserves_success_and_rejects_invented_measurement(self):
        quote="Method A scored 12 points in this trial."
        put_json(self.inputs/"paper.json",{"source_id":"s","paragraph_id":"p","text":quote})
        self.inspect()
        base={"source":"s","paragraph":"p","quote":quote}
        nodes=[dict(base,id="N:a",type="method",name="Method A"),dict(base,id="N:b",type="metric",name="score")]
        batch=self.work/"batch.json"
        put_json(batch,{"nodes":nodes,"edges":[dict(base,id="E:test",src="N:a",dst="N:b",
                 type="reports_value",metric="score",unit="points",value=999)]})
        self.graph_op("batch","--spec",batch,succeeds=False)
        self.assertFalse(self.draft.exists())
        put_json(batch,{"nodes":nodes,"edges":[]})
        self.graph_op("batch","--spec",batch)
        self.run_script("export_graph","--graph",self.draft,"--format","json","--out-dir",self.root)
        queries=self.work/"queries_spec.json"
        put_json(queries,[
            {"id":"Q1","query":"by_source","source":"s","claims":[{"kind":"quote",
             "citations":[{"item":"N:a","source_id":"s","paragraph_id":"p"}]}],"limitations":[]},
            {"id":"Q2","query":"invalid_operation"}])
        result=self.assemble("success","--query-batch",queries,"--evidence-audit")
        self.assertEqual(result["status"],"partial")
        self.assertEqual([q["status"] for q in result["queries"]],["ok","error"])
        self.assertEqual(get_json(self.root/"queries/Q1.json")["answer"],quote)
        self.assertIn("Q2",result["status_reason"])
        self.validate("--evidence-audit")

    def test_wrong_location_rejects_original_and_proposes_literal_passage(self):
        sys.path.insert(0, str(SCRIPTS))
        from graph_op import build_evidence
        q = "The longest measurement interval showed a stable signal at 12.5 volts."
        paras = {("S","a"): {"text": "Earlier work."}, ("S","b"): {"text": q, "page": 6}}
        item, errors = build_evidence("S","a",q,paras,snap_verbatim=True)
        self.assertIsNone(item)
        proposal = json.loads(errors[0].split("REVIEW_LOCATION ",1)[1])
        self.assertEqual(proposal["candidate_location"], {"paragraph_id":"b","page":6})
        self.assertEqual(proposal["quote"],q)
        del paras["S","b"]["page"]
        item, errors = build_evidence("S","a",q,paras)
        self.assertNotIn("page",json.loads(errors[0].split("REVIEW_LOCATION ",1)[1])["candidate_location"])

    def test_wrong_location_rejects_duplicate_and_foreign_passages(self):
        sys.path.insert(0, str(SCRIPTS))
        from graph_op import unique_other_passage
        q = "The longest measurement interval showed a stable signal at 12.5 volts."
        for extra in [{("S","b"): {"text": q+" "+q}}, {("T","b"): {"text": q}},
                      {("S","b"): {"text": q}, ("S","c"): {"text": q}},
                      {("S","b"): {"text": q}, ("T","c"): {"text": q}}]:
            self.assertIsNone(unique_other_passage("S","a",q,extra))

    def test_wrong_location_rejects_numeric_edits_short_and_partial_matches(self):
        sys.path.insert(0, str(SCRIPTS))
        from graph_op import unique_other_passage
        q = "The longest measurement interval showed a stable signal at 12.5 volts."
        paras = {("S","b"): {"text": q}}
        for bad in [q.replace("12.5","12.6"),"a stable signal",q[:48],q[1:]]:
            self.assertIsNone(unique_other_passage("S","a",bad,paras))

    def test_flattened_wrap_suggests_whole_source_quote_without_accepting_it(self):
        sys.path.insert(0, str(SCRIPTS))
        from graph_op import build_evidence
        text = "The approxi- mation yielded 0.12 s."
        quote = "The approximation yielded 0.12 s."
        paragraphs = {("paper", "p2"): {"text": text}}
        item, errors = build_evidence("paper", "p2", quote, paragraphs, snap_verbatim=True)
        self.assertIsNone(item)
        proposal = json.loads(errors[0].split("REVIEW_QUOTE ", 1)[1])
        self.assertEqual(proposal["source_quote"], text)
        self.assertEqual(proposal["paragraph_id"], "p2")
        item, errors = build_evidence("paper", "p2", proposal["source_quote"], paragraphs, snap_verbatim=True)
        self.assertFalse(errors)
        self.assertEqual(item["quote"], text)

    def test_flattened_wrap_proposals_reject_changed_numbers_and_duplicates(self):
        sys.path.insert(0, str(SCRIPTS))
        from kg_common import suggest_flattened_wrap
        text = "The approxi- mation yielded 0.12 s."
        quote = "The approximation yielded 0.12 s."
        self.assertIsNone(suggest_flattened_wrap(quote.replace("0.12", "0.21"), text))
        self.assertIsNone(suggest_flattened_wrap(quote.replace("0.12", "−0.12"), text))
        self.assertIsNone(suggest_flattened_wrap(quote, text + " " + text))

    def test_flattened_wrap_does_not_borrow_other_paragraphs(self):
        sys.path.insert(0, str(SCRIPTS))
        from graph_op import build_evidence
        text = "The approxi- mation yielded 0.12 s."
        paragraphs = {("paper", "p1"): {"text": "A different passage."}, ("paper", "p2"): {"text": text}}
        item, errors = build_evidence("paper", "p1", text.replace("- ", ""), paragraphs, snap_verbatim=True)
        self.assertIsNone(item)
        self.assertNotIn("REVIEW_QUOTE ", errors[0])

    def test_pdf_ingestion_preserves_short_rows_and_rejects_empty_page(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        sys.path.insert(0, str(SCRIPTS))
        from inspect_inputs import extract_from_pdf
        raw = "Table 1\nT\n(H) −0.87\n(D) −0.88\n\f"
        pdf = self.inputs / "paper.pdf"
        with patch("inspect_inputs.shutil.which", return_value="pdftotext"), patch(
                "inspect_inputs.subprocess.run", return_value=SimpleNamespace(stdout=raw, stderr="", returncode=0)):
            rows, report = extract_from_pdf(pdf, "S1", self.work)
        self.assertIn("(D) −0.88", "\n".join(row["text"] for row in rows))
        self.assertIn("\nT\n", "\n".join(row["text"] for row in rows))
        self.assertEqual(get_json(Path(report))["pages"][0]["missing_numeric_lines"], [])
        with patch("inspect_inputs.shutil.which", return_value="pdftotext"), patch(
                "inspect_inputs.subprocess.run", return_value=SimpleNamespace(stdout=raw + "\f", stderr="", returncode=0)):
            with self.assertRaisesRegex(ValueError, "empty pages"):
                extract_from_pdf(pdf, "S1", self.work)
        with patch("inspect_inputs.shutil.which", return_value="pdftotext"), patch(
                "inspect_inputs.subprocess.run", return_value=SimpleNamespace(stdout=raw, stderr="", returncode=0)) as cli:
            _, report = extract_from_pdf(pdf, "S1", self.work, "pdftotext-layout")
            self.assertIn("-layout", cli.call_args.args[0])
            self.assertEqual(get_json(Path(report))["engine"], "pdftotext -layout")

    def test_pdf_numeric_rows_and_complete_numeric_expressions(self):
        sys.path.insert(0, str(SCRIPTS))
        from kg_common import value_grounded_in_quotes
        from inspect_inputs import check_pdf_coverage
        self.assertTrue(value_grounded_in_quotes("−0.88±0.12", ["(D)c−0.88±0.12"]))
        self.assertTrue(value_grounded_in_quotes("80-90", ["CO ~80 −90%"], "%"))
        self.assertFalse(value_grounded_in_quotes("80-90", ["80% at A; 90% at B"], "%"))
        self.assertFalse(value_grounded_in_quotes("3.1±0.5", ["3.1 at A; 0.5 at B"]))
        self.assertFalse(value_grounded_in_quotes("80-90", ["80%", "90%"], "%"))
        raw = "Table 1\n(H) −0.87 ± 0.12\n(D) −0.88 ± 0.12\n"
        self.assertEqual(check_pdf_coverage(raw, [{"text": raw}]), [])
        missing = check_pdf_coverage(raw, [{"text": "Table 1\n(H) −0.87 ± 0.12"}])
        self.assertEqual(missing, ["(D) −0.88 ± 0.12"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inputs = self.root / "input"
        self.inputs.mkdir()
        self.work = self.root / "work"
        self.para = self.work / "paragraphs"
        self.draft = self.work / "graph.draft.json"
        self.aligned = self.work / "graph.aligned.json"
        self.result = self.root / "result.json"

    def run_script(self, script, *args, succeeds=True):
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / f"{script}.py"), *map(str, args)],
                                capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode == 0, succeeds, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def inspect(self, *args):
        self.run_script("inspect_inputs", "--input", self.inputs, "--work", self.work, *args)
        return get_json(self.work / "sources.json")

    def graph_op(self, operation, *args, succeeds=True):
        return self.run_script("graph_op", operation, "--graph", self.draft, "--para-dir", self.para,
                               *args, succeeds=succeeds)

    def assemble(self, status="success", *args):
        self.run_script("assemble_result", "--work", self.work, "--out", self.result, "--status", status, *args)
        return get_json(self.result)

    def validate(self, *args, succeeds=True):
        return self.run_script("validate_result", "--result", self.result, "--paragraphs", self.para,
                               *args, succeeds=succeeds)

    def align(self, pairs, *args, succeeds=True):
        alignment = self.work / "alignment.json"
        put_json(alignment, {"pairs": pairs})
        return self.run_script("apply_alignment", "--graph", self.draft, "--alignment", alignment,
                               "--out", self.aligned, *args, succeeds=succeeds)

    # ---- Existing 4 regression tests (preserved) ----

    def test_markdown_jats_json_and_repeat_inventory(self):
        (self.inputs / "primary.md").write_text("# Results\n\nThe method improved stability.\n", encoding="utf-8")
        xml = self.inputs / "secondary-publisher.xml"
        xml.write_text(
            '<article xmlns="urn:jats"><front><article-meta><article-id pub-id-type="doi">10.1/Paper</article-id>'
            '</article-meta></front><body><sec><title>Results</title><p id="p1">XML text.</p></sec>'
            '<sec><title>Results</title><p>Second section.</p></sec></body></article>', encoding="utf-8")
        sources = {s["source_id"]: s for s in self.inspect()}
        self.assertEqual({sid: s["paragraph_count"] for sid, s in sources.items()}, {"10.1/paper": 2, "primary.md": 1})
        self.assertIn("XML text.", self.run_script("find_paragraphs", "--para-dir", self.para, "--id", "p1"))
        index = self.inputs / "material.json"
        put_json(index, {"paragraphs": [{"source_id": "https://doi.org/10.1/PAPER",
                                        "paragraph_id": "p1", "text": "Authoritative JSON text."}]})
        sources = {s["source_id"]: s for s in self.inspect()}
        self.assertEqual(sources["10.1/paper"]["paragraph_count"], 1)
        self.assertEqual(len(sources), 2)
        self.assertEqual(len(sources["10.1/paper"]["files"]), 2)
        listed = self.run_script("find_paragraphs", "--para-dir", self.para)
        self.assertIn("Authoritative JSON text.", listed)
        self.assertNotIn("XML text.", listed)
        self.assertNotIn("Second section.", listed)
        (self.inputs / "primary.md").unlink()
        self.inspect()
        self.assertNotIn("primary.md", self.run_script("find_paragraphs", "--para-dir", self.para))

    def test_contract_blocks_empty_or_unfilled_success_and_can_be_completed(self):
        case = self.inputs / "case.json"
        schema = {"properties": {"answer_summary": {"type": "string"}, "optional_field": {"type": "string"}},
                  "required": ["answer_summary"]}
        put_json(case, {"case_id": "reading15-fixture", "output_contract": schema})
        self.inspect()
        assembled = self.assemble()
        self.assertEqual(assembled["status"], "partial")
        self.assertIsNone(assembled["answer_summary"])
        self.validate("--case", case)
        assembled["status"] = "success"
        put_json(self.result, assembled)
        self.assertIn("answer_summary is null", self.validate("--case", case, succeeds=False))
        extra = self.work / "contract_values.json"
        put_json(extra, {"answer_summary": 123})
        self.assertEqual(self.assemble()["status"], "partial")
        put_json(extra, {"answer_summary": "The corpus has been inventoried."})
        self.assertEqual(self.assemble()["status"], "success")
        self.assertIn("evidence-backed graph", self.validate("--case", case, succeeds=False))

    def test_merged_evidence_and_paper_local_values_survive_through_queries(self):
        quote_a = "We used Atlas v1 on Set X: 90% on split A, 90% under the shared protocol, and 85% on the held-out set."
        quote_b = "We used the Atlas v1 checkpoint on Set X: 88% on split B, 88% under the shared protocol, and 85% on the held-out set."
        for source, text in [("A", quote_a), ("B", quote_b)]:
            put_json(self.inputs / f"{source}.json", {"source_id": source, "paragraph_id": "p1", "text": text})
        self.inspect()
        self.graph_op("init")

        def node(kind, name, source, quote):
            self.graph_op("add-node", "--type", kind, "--name", name, "--source", source,
                          "--paragraph", "p1", "--quote", quote)
            return get_json(self.draft)["nodes"][-1]["id"]

        model_a = node("model", "Atlas v1", "A", quote_a)
        model_b = node("model", "Atlas v1 checkpoint", "B", quote_b)
        cohort_a = node("dataset", "validation split", "A", quote_a)
        cohort_b = node("dataset", "validation split", "B", quote_b)
        dataset = node("dataset", "Set X", "A", quote_a)
        metric = node("metric", "accuracy", "A", quote_a)
        self.assertNotEqual(cohort_a, cohort_b)
        for model, source, quote, score in [(model_a, "A", quote_a, "90"), (model_b, "B", quote_b, "88")]:
            for kind, target, args in [
                ("uses", dataset, ()),
                ("reports_value", metric, ("--metric", "accuracy", "--value", score, "--unit", "%",
                                           "--conditions", f"split {source}")),
                ("reports_value", metric, ("--metric", "accuracy", "--value", score, "--unit", "%",
                                           "--conditions", "shared protocol")),
                ("reports_value", metric, ("--metric", "accuracy", "--value", "85", "--unit", "%",
                                           "--conditions", "held-out set")),
            ]:
                self.graph_op("add-edge", "--type", kind, "--src", model, "--dst", target, "--source", source,
                              "--paragraph", "p1", "--quote", quote, *args)
        self.graph_op("check")
        pairs = [{"a": model_a, "b": model_b, "decision": "merge", "merge_basis": ["same_definition"]},
                 {"a": cohort_a, "b": cohort_b, "decision": "keep_separate",
                  "reason": "Different splits", "conflict_kind": "different_sample"}]
        draft = get_json(self.draft)
        put_json(self.draft, {**draft, "edges": [edge for edge in draft["edges"]
                                                if edge["conditions"] != "shared protocol"]})
        self.align(pairs)
        put_json(self.draft, draft)
        self.assertIn("disagree", self.align(pairs, "--allow-conflict", succeeds=False))
        pairs[0]["conflict"] = "Accuracy differs under the shared protocol."
        self.align(pairs, "--allow-conflict")
        graph = get_json(self.aligned)
        self.assertEqual(len(graph["edges"]), 7)
        merged = next(item for item in graph["nodes"] if item["id"] == model_a)
        self.assertEqual(merged["merged_from"], [model_b])
        self.assertEqual(merged["first_seen"], "A")
        uses = next(item for item in graph["edges"] if item["type"] == "uses")
        self.assertEqual({e["source_id"] for e in uses["evidence"]}, {"A", "B"})
        self.assertFalse(any(edge["type"] == "related_to" for edge in graph["edges"]))
        query_dir = self.work / "queries"
        source_query = query_dir / "source.json"
        self.run_script("query_kg", "--graph", self.aligned, "--query", "by_source", "--source", "B",
                        "--out", source_query, "--id", "QB")
        by_source = get_json(source_query)
        self.assertIn(uses["id"], by_source["result"]["edges"])
        self.assertEqual({e["source_id"] for e in by_source["evidence"]}, {"B"})

        question = "Which accuracies did the papers report?"
        put_json(self.work / "scope.json", {"questions": [{"id": "Q1", "question": question}]})
        self.assemble()
        self.assertIn("planned question missing", self.validate(succeeds=False))
        reports_args = ["--graph", self.aligned, "--query", "reports", "--node", model_a, "--id", "Q1",
                        "--question", question, "--answer", "A reports 90% and B reports 88%.",
                        "--out", query_dir / "Q1.json"]
        for edge in graph["edges"]:
            if edge["type"] == "reports_value":
                reports_args.extend(["--support", edge["id"]])
        self.run_script("query_kg", *reports_args)
        assembled = self.assemble()
        self.validate()
        report = next(q for q in assembled["queries"] if q["id"] == "Q1")
        self.assertEqual({(v["source_id"], v["value"], v["unit"], v["conditions"])
                          for v in report["result"]["per_source_values"]},
                         {("A", "85", "%", "held-out set"), ("B", "85", "%", "held-out set"),
                          ("A", "90", "%", "split A"), ("B", "88", "%", "split B"),
                          ("A", "90", "%", "shared protocol"), ("B", "88", "%", "shared protocol")})
        report["result"]["per_source_values"][0]["value"] = "99"
        put_json(self.result, assembled)
        self.assertIn("per-source query details differ", self.validate(succeeds=False))
        report["evidence"][0]["quote"] = "invented quote"
        put_json(self.result, assembled)
        self.assertIn("was not copied", self.validate(succeeds=False))
        self.run_script("query_kg", *reports_args, "--unresolvable", "Variance is not reported by either paper")
        self.assertEqual(get_json(query_dir / "Q1.json")["status"], "partial")
        self.assemble("partial")
        self.validate()
        self.assemble("success")
        self.assertIn("unresolved gaps", self.validate(succeeds=False))

        export = self.root / "graph.graphml"
        self.run_script("export_graph", "--graph", self.aligned, "--format", "graphml", "--out", export)
        blob = ET.parse(export).find(".//{*}edge[@id='" + uses["id"] + "']/{*}data[@key='e_evidence']")
        self.assertEqual(json.loads(blob.text), uses["evidence"])

    def test_verbatim_evidence_and_competition_quota(self):
        text = "The result was measured."
        put_json(self.inputs / "primary-material.json", {"source_id": "A", "paragraph_id": "p1", "text": text})
        self.inspect("--profile", "competition")
        self.graph_op("init")
        invalid = self.graph_op("add-node", "--type", "method", "--name", "method", "--source", "A",
                                "--paragraph", "p1", "--quote", "The result was  measured.", succeeds=False)
        self.assertIn("quote not found", invalid)
        self.graph_op("add-node", "--type", "method", "--name", "method", "--source", "A",
                      "--paragraph", "p1", "--quote", text)
        self.assemble()
        self.assertIn("minimum 3", self.validate(succeeds=False))
        self.assemble("partial")
        self.validate()

    # ---- New tests covering all 7 diagnosed improvements ----

    def test_required_only_contract_and_harbor_aliases(self):
        case = self.inputs / "case.json"
        put_json(case, {
            "case_id": "harbor-req-only",
            "output_contract": {"type": "object", "required": ["case_id", "status", "result", "evidence", "uncertainty", "changes"]},
        })
        put_json(self.inputs / "paper.json", {"source_id": "S1", "paragraph_id": "p1", "text": "Model M achieved 91.5% F1."})
        self.inspect()
        self.graph_op("init")
        self.graph_op("add-node", "--type", "model", "--name", "Model M", "--source", "S1",
                      "--paragraph", "p1", "--quote", "Model M achieved 91.5% F1.", "--id", "N:m")
        assembled = self.assemble()
        self.assertEqual(assembled["status"], "success")
        self.assertNotIn("required", assembled)
        self.assertNotIn("type", assembled)
        for key in ("result", "evidence", "uncertainty", "changes"):
            self.assertIn(key, assembled)
        self.assertEqual(assembled["_meta"]["contract_keys_added_null"], [])
        self.validate("--case", case)

    def test_nested_json_jats_tables_md_txt_questions_and_full_find(self):
        case = self.inputs / "case.json"
        put_json(case, {
            "case_id": "rich-inputs",
            "doi": "10.1000/root",
            "title": "Root Study",
            "questions": ["What score did Table 1 report?"],
        })
        long_tail = "TAIL_MARKER_98765"
        put_json(self.inputs / "primary-material.json", {
            "source_id": "10.1000/root",
            "abstract": "Abstract summary of the root study.",
            "sections": [
                {
                    "title": "Methods",
                    "paragraphs": [
                        {"paragraph_id": "p1", "text": ("X" * 800) + " " + long_tail, "page": 3},
                        "Plain string paragraph in Methods.",
                    ],
                }
            ],
        })
        (self.inputs / "secondary.xml").write_text(
            '<article><front><article-meta><article-id pub-id-type="doi">10.2000/sec</article-id></article-meta></front>'
            '<body><sec><title>Eval</title>'
            '<p id="sp1">Equation <alternatives><tex-math>x^2</tex-math><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mi>x</mml:mi></mml:math></alternatives> holds.</p>'
            '<table-wrap id="t1"><label>Table 1</label><caption><p>Scores.</p></caption>'
            '<table><tr><th>Model</th><th>Acc</th></tr><tr><td>NetA</td><td>94.2%</td></tr></table>'
            '<table-wrap-foot><p>Mean over 3 runs.</p></table-wrap-foot></table-wrap>'
            '<fig id="f1"><label>Figure 1</label><caption><p>Loss curve converges.</p></caption></fig>'
            '</sec></body></article>',
            encoding="utf-8",
        )
        (self.inputs / "notes.md").write_text("# Setup\n\n| Key | Val |\n|---|---|\n| lr | 1e-4 |\n", encoding="utf-8")
        (self.inputs / "extra.txt").write_text("First text block.\n\nSecond text block.\n", encoding="utf-8")

        sources = {s["source_id"]: s for s in self.inspect()}
        self.assertEqual(sources["10.1000/root"]["title"], "Root Study")
        self.assertTrue((self.work / "scope.json").exists())
        self.assertEqual(get_json(self.work / "scope.json")["questions"][0]["id"], "Q1")

        full_out = self.run_script("find_paragraphs", "--para-dir", self.para, "--id", "p1")
        self.assertIn(long_tail, full_out)
        self.assertIn("page=3", full_out)
        self.assertIn("Methods", full_out)

        overview = self.run_script("find_paragraphs", "--para-dir", self.para, "--overview")
        self.assertIn("10.1000/root", overview)

        sec_paras = self.run_script("find_paragraphs", "--para-dir", self.para, "--source", "10.2000/sec", "--full")
        self.assertIn("94.2%", sec_paras)
        self.assertIn("Loss curve converges.", sec_paras)
        self.assertIn("Equation x^2 holds.", sec_paras)
        self.assertNotIn("x^2x", sec_paras)

        md_paras = self.run_script("find_paragraphs", "--para-dir", self.para, "--source", "notes.md", "--full")
        self.assertIn("| Key | Val |\n|---|---|\n| lr | 1e-4 |", md_paras)
        txt_paras = self.run_script("find_paragraphs", "--para-dir", self.para, "--source", "extra.txt", "--full")
        self.assertIn("Second text block.", txt_paras)

    def test_batch_graph_op_enums_pages_and_crud(self):
        put_json(self.inputs / "paper.json", {
            "source_id": "P1", "paragraph_id": "p1", "page": 7,
            "text": "GNN achieved 82.5% accuracy on Cora.",
        })
        self.inspect()
        self.graph_op("init")
        bad_enum = self.graph_op("add-node", "--type", "bogus", "--name", "X", "--source", "P1",
                                 "--paragraph", "p1", "--quote", "GNN", succeeds=False)
        self.assertIn("unknown node type", bad_enum)
        bad_cooc = self.graph_op("add-node", "--type", "method", "--name", "GNN", "--source", "P1",
                                 "--paragraph", "p1", "--quote", "GNN", "--strength", "cooccurrence_only", succeeds=False)
        self.assertIn("cooccurrence_only", bad_cooc)
        bad_quote = self.graph_op("add-node", "--type", "method", "--name", "GNN", "--source", "P1",
                                  "--paragraph", "p1", "--quote", "GNN  achieved 82.5%", succeeds=False)
        self.assertIn("closest verbatim", bad_quote)

        spec = self.work / "batch.json"
        put_json(spec, {
            "nodes": [
                {"ref": "gnn", "id": "N:gnn", "type": "method", "name": "GNN", "source": "P1", "paragraph": "p1", "quote": "GNN achieved 82.5% accuracy on Cora."},
                {"ref": "cora", "id": "N:cora", "type": "dataset", "name": "Cora", "source": "P1", "paragraph": "p1", "quote": "accuracy on Cora."},
                {"ref": "acc", "id": "N:acc", "type": "metric", "name": "accuracy", "source": "P1", "paragraph": "p1", "quote": "82.5% accuracy"},
            ],
            "edges": [
                {"id": "E:eval", "type": "evaluated_on", "src": "gnn", "dst": "cora", "source": "P1", "paragraph": "p1", "quote": "GNN achieved 82.5% accuracy on Cora."},
                {"id": "E:val", "type": "reports_value", "src": "gnn", "dst": "acc", "metric": "accuracy", "value": "82.5", "unit": "%", "source": "P1", "paragraph": "p1", "quote": "82.5% accuracy"},
            ],
        })
        self.graph_op("batch", "--spec", spec)
        g = get_json(self.draft)
        self.assertEqual(len(g["nodes"]), 3)
        self.assertEqual(len(g["edges"]), 2)
        self.assertEqual(g["nodes"][0]["sources"], ["P1"])
        self.assertEqual(g["nodes"][0]["evidence"][0]["page"], 7)
        self.assertEqual(g["nodes"][0]["evidence"][0]["page_source"], "input")

        self.graph_op("update-node", "--id", "N:gnn", "--definition", "Graph Neural Network", "--alias", "Graph Neural Network")
        self.graph_op("delete-edge", "--id", "E:eval")
        self.graph_op("delete-node", "--id", "N:cora")
        self.graph_op("check")

    def test_alignment_acronym_crosstype_selfloop_numeric_and_incremental(self):
        put_json(self.inputs / "A.json", {
            "source_id": "A", "paragraph_id": "p1",
            "text": "Graph Neural Network got 90.0% accuracy on Set1 and outperformed GNN-v2.",
        })
        put_json(self.inputs / "B.json", {
            "source_id": "B", "paragraph_id": "p1",
            "text": "GNN achieved 90% accuracy on Set1; 图神经网络效果显著。",
        })
        put_json(self.inputs / "C.json", {
            "source_id": "C", "paragraph_id": "p1",
            "text": "图神经网络在基准上表现优异。",
        })
        self.inspect()
        self.graph_op("init")
        spec = self.work / "batch.json"
        put_json(spec, {
            "nodes": [
                {"ref": "a_gnn", "id": "N:a-gnn", "type": "method", "name": "Graph Neural Network", "attribution": "cited", "source": "A", "paragraph": "p1", "quote": "Graph Neural Network got 90.0% accuracy"},
                {"ref": "b_gnn", "id": "N:b-gnn", "type": "method", "name": "GNN", "attribution": "author", "definition": "Author GNN definition", "source": "B", "paragraph": "p1", "quote": "GNN achieved 90% accuracy"},
                {"ref": "acc", "id": "N:acc", "type": "metric", "name": "accuracy", "source": "A", "paragraph": "p1", "quote": "90.0% accuracy"},
                {"ref": "b_set", "id": "N:b-set", "type": "dataset", "name": "Set1", "source": "B", "paragraph": "p1", "quote": "on Set1"},
                {"ref": "a_set", "id": "N:a-set", "type": "method", "name": "Set1", "source": "A", "paragraph": "p1", "quote": "on Set1"},
                {"ref": "b_zh", "id": "N:b-zh", "type": "method", "name": "图神经网络", "source": "B", "paragraph": "p1", "quote": "图神经网络效果显著"},
                {"ref": "c_zh", "id": "N:c-zh", "type": "method", "name": "图神经网络", "source": "C", "paragraph": "p1", "quote": "图神经网络在基准上表现优异"},
            ],
            "edges": [
                {"id": "E:link", "type": "compared_with", "src": "a_gnn", "dst": "b_gnn", "source": "A", "paragraph": "p1", "quote": "Graph Neural Network got 90.0% accuracy"},
                {"id": "E:va", "type": "reports_value", "src": "a_gnn", "dst": "acc", "metric": "Accuracy", "value": "90.0", "unit": "%", "source": "A", "paragraph": "p1", "quote": "90.0% accuracy"},
                {"id": "E:vb", "type": "reports_value", "src": "b_gnn", "dst": "acc", "metric": "accuracy", "value": "90", "unit": "%", "source": "B", "paragraph": "p1", "quote": "90% accuracy"},
            ],
        })
        self.graph_op("batch", "--spec", spec)
        base_graph = self.work / "base.json"
        put_json(base_graph, {"nodes": [], "edges": []})

        self.run_script("align_candidates", "--graph", self.draft, "--out", self.work / "cands.json")
        cands = get_json(self.work / "cands.json")["candidates"]
        pair_keys = [(c["a"], c["b"]) for c in cands]
        self.assertEqual(len(pair_keys), len(set(pair_keys)))
        sigs = {(c["a"], c["b"]): c["signal"] for c in cands}
        self.assertEqual(sigs[("N:a-gnn", "N:b-gnn")], "acronym_match")
        self.assertEqual(sigs[("N:b-set", "N:a-set")], "cross_type_exact")
        self.assertEqual(sigs[("N:b-zh", "N:c-zh")], "exact_alias")

        pairs = [
            {"a": "N:a-gnn", "b": "N:b-gnn", "decision": "merge", "merge_basis": ["same_definition"]},
            {"a": "N:b-zh", "b": "N:c-zh", "decision": "keep_separate", "reason": "Keep separate for test",
             "relation": "related_to", "relation_evidence": [{"source_id": "B", "paragraph_id": "p1", "quote": "图神经网络效果显著"}]},
        ]
        self.align(pairs, "--para-dir", self.para, "--base-graph", base_graph, "--incremental-out", self.work / "incremental.json")
        aligned = get_json(self.aligned)
        # Self-loop created by merging a_gnn and b_gnn should be dropped
        self.assertFalse(any(e["src"] == e["dst"] for e in aligned["edges"]))
        merged_gnn = next(n for n in aligned["nodes"] if n["id"] == "N:a-gnn")
        self.assertEqual(merged_gnn["attribution"], "author")
        self.assertEqual(merged_gnn["confidence"], "high")
        self.assertEqual(merged_gnn["definition"], "Author GNN definition")
        rel_edge = next(e for e in aligned["edges"] if e["type"] == "related_to")
        self.assertEqual(rel_edge["attribution"], "author")
        inc = get_json(self.work / "incremental.json")
        self.assertEqual(len(inc["merged_nodes"]), 1)

    def test_queries_search_undirected_honest_negatives_and_batch(self):
        put_json(self.inputs / "P1.json", {"source_id": "P1", "paragraph_id": "p1", "text": "Atlas uses SetX."})
        put_json(self.inputs / "P2.json", {"source_id": "P2", "paragraph_id": "p1", "text": "Beacon uses SetX."})
        self.inspect()
        put_json(self.work / "scope.json", {
            "questions": [
                {"id": "Q1", "question": "How are Atlas and Beacon connected?"},
                {"id": "Q2", "question": "Are there any conflicts?"},
                {"id": "Q3", "question": "What is the parameter count of Beacon?"},
            ]
        })
        self.graph_op("init")
        spec = self.work / "batch.json"
        put_json(spec, {
            "nodes": [
                {"ref": "atlas", "id": "N:atlas", "type": "model", "name": "Atlas", "source": "P1", "paragraph": "p1", "quote": "Atlas uses SetX."},
                {"ref": "beacon", "id": "N:beacon", "type": "model", "name": "Beacon", "source": "P2", "paragraph": "p1", "quote": "Beacon uses SetX."},
                {"ref": "setx", "id": "N:setx", "type": "dataset", "name": "SetX", "source": "P1", "paragraph": "p1", "quote": "SetX"},
            ],
            "edges": [
                {"id": "E:a-x", "type": "uses", "src": "atlas", "dst": "setx", "source": "P1", "paragraph": "p1", "quote": "Atlas uses SetX."},
                {"id": "E:b-x", "type": "uses", "src": "beacon", "dst": "setx", "source": "P2", "paragraph": "p1", "quote": "Beacon uses SetX."},
            ],
        })
        self.graph_op("batch", "--spec", spec)
        qspec = self.work / "queries_spec.json"
        put_json(qspec, [
            {"id": "Q1", "query": "path", "src": "N:atlas", "dst": "N:beacon", "undirected": True,
             "question": "How are Atlas and Beacon connected?",
             "answer": "Both Atlas and Beacon use SetX.", "support": ["E:a-x", "E:b-x"]},
            {"id": "Q2", "query": "conflicts",
             "question": "Are there any conflicts?",
             "answer": "No conflicts are present.", "verified_empty": True},
            {"id": "Q3", "query": "search", "pattern": "parameter",
             "question": "What is the parameter count of Beacon?",
             "answer": "Parameter count is not reported in the supplied corpus.",
             "not_reported": "Corpus omits parameter count."},
        ])
        self.run_script("query_kg", "--graph", self.draft, "--batch", qspec, "--out-dir", self.work / "queries")
        q1 = get_json(self.work / "queries" / "Q1.json")
        self.assertEqual(len(q1["result"]["path_steps"]), 2)
        assembled = self.assemble("success")
        self.assertTrue((self.result.parent / "kg_report.md").exists())
        self.validate("--json-out", self.work / "validation.json")
        val = get_json(self.work / "validation.json")
        self.assertTrue(val["valid"])
        self.assertEqual(assembled["status"], "success")

    def test_validator_rejects_ungrounded_value_and_export_sanitizes(self):
        put_json(self.inputs / "P1.json", {"source_id": "P1", "paragraph_id": "p1", "text": "ModelZ scored 75.0%."})
        self.inspect()
        self.graph_op("init")
        self.graph_op("add-node", "--type", "model", "--name", "ModelZ | v1\n[beta]", "--source", "P1",
                      "--paragraph", "p1", "--quote", "ModelZ", "--id", "N:mz")
        self.graph_op("add-node", "--type", "metric", "--name", "score", "--source", "P1",
                      "--paragraph", "p1", "--quote", "scored 75.0%", "--id", "N:sc")
        self.graph_op("add-edge", "--type", "reports_value", "--src", "N:mz", "--dst", "N:sc",
                      "--metric", "score", "--value", "75.0", "--unit", "%",
                      "--source", "P1", "--paragraph", "p1", "--quote", "scored 75.0%", "--id", "E:badval")
        # Imported legacy drafts may contain a value which current ingress refuses.
        draft = get_json(self.draft)
        draft["edges"][0]["value"] = "99.9"
        put_json(self.draft, draft)
        self.assemble("success")
        err_out = self.validate(succeeds=False)
        self.assertIn("not grounded", err_out)

        mmd = self.root / "graph.mmd"
        dot = self.root / "graph.dot"
        self.run_script("export_graph", "--graph", self.draft, "--format", "mermaid", "--out", mmd)
        self.run_script("export_graph", "--graph", self.draft, "--format", "dot", "--out", dot)
        self.assertNotIn("\n[beta]", mmd.read_text(encoding="utf-8"))
        self.assertNotIn("\n[beta]", dot.read_text(encoding="utf-8"))

    def test_value_grounding_rejects_substring_loopholes(self):
        sys.path.insert(0, str(SCRIPTS))
        from kg_common import value_grounded_in_quotes
        self.assertFalse(value_grounded_in_quotes("1", ["scored 91.5%"]))
        self.assertFalse(value_grounded_in_quotes("9", ["90% accuracy"]))
        self.assertFalse(value_grounded_in_quotes("0.5", ["p<0.05"]))
        self.assertTrue(value_grounded_in_quotes("91.5", ["scored 91.5%"]))
        self.assertTrue(value_grounded_in_quotes("0.915", ["scored 91.5%"], unit="%"))
        self.assertFalse(value_grounded_in_quotes("sig", ["not significant"]))
        self.assertTrue(value_grounded_in_quotes("not significant", ["Result was not significant."]))

    def test_dedup_synthetic_paragraphs_and_ignore_paper_title_section(self):
        paper = {
            "source_id": "10.1/a",
            "title": "Paper Title A",
            "abstract": "Shared abstract text.",
            "paragraphs": [
                {"paragraph_id": "pa-1", "section": "Intro", "text": "Intro text."},
                {"text": "No-id paragraph."},
            ],
        }
        put_json(self.inputs / "primary-material.json", paper)
        put_json(self.inputs / "material.json", {"papers": [paper]})
        sources = {s["source_id"]: s for s in self.inspect()}
        self.assertEqual(sources["10.1/a"]["paragraph_count"], 3)
        inv = get_json(self.work / "input_inventory.json")
        self.assertGreaterEqual(inv["deduplicated_paragraphs"], 2)
        rows = [
            json.loads(ln)
            for fp in (self.para).glob("*.jsonl")
            for ln in fp.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        pa1 = next(r for r in rows if r["paragraph_id"] == "pa-1")
        self.assertEqual(pa1["section_path"], "Intro")
        self.assertFalse(any("Paper Title A" in r.get("section_path", "") for r in rows))

    def test_no_pycache_created_without_dash_b(self):
        pycache = SCRIPTS / "__pycache__"
        if pycache.exists():
            import shutil
            shutil.rmtree(pycache)
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "validate_result.py"), "--help"],
            capture_output=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(pycache.exists())

    def test_batch_query_string_support_and_partial_error_isolation(self):
        put_json(self.inputs / "P1.json", {"source_id": "P1", "paragraph_id": "p1", "text": "Atlas v1 tested."})
        self.inspect()
        self.graph_op("init")
        self.graph_op("add-node", "--type", "model", "--name", "Atlas v1", "--source", "P1",
                      "--paragraph", "p1", "--quote", "Atlas v1 tested.", "--id", "N:atlas")
        qspec = self.work / "qbatch.json"
        put_json(qspec, [
            {"id": "Q1", "query": "type", "type": "model", "question": "Which model?",
             "answer": "Atlas v1.", "support": "N:atlas"},
            {"id": "Q2", "query": "neighbors", "question": "Missing node arg?"},
            {"id": "Q3", "query": "conflicts", "question": "Conflicts?",
             "answer": "No conflicts.", "verified_empty": True},
        ])
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "query_kg.py"), "--graph", str(self.draft),
             "--batch", str(qspec), "--out-dir", str(self.work / "queries")],
            capture_output=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(proc.returncode, 1)
        q1 = get_json(self.work / "queries" / "Q1.json")
        q2 = get_json(self.work / "queries" / "Q2.json")
        q3 = get_json(self.work / "queries" / "Q3.json")
        self.assertEqual(q1["support"], ["N:atlas"])
        self.assertEqual(q1["status"], "ok")
        self.assertEqual(q2["status"], "error")
        self.assertIn("requires --node", q2["message"])
        self.assertEqual(q3["status"], "ok")

    def test_custom_type_requires_explicit_change_log_marker(self):
        put_json(self.inputs / "P1.json", {"source_id": "P1", "paragraph_id": "p1", "text": "Reagent X was used."})
        self.inspect()
        self.graph_op("init")
        self.graph_op("add-node", "--type", "reagent", "--allow-custom-type", "--name", "Reagent X",
                      "--source", "P1", "--paragraph", "p1", "--quote", "Reagent X was used.", "--id", "N:rx")
        put_json(self.work / "change_log.json", [{"step": "s", "what_changed": "use reagent"}])
        assembled = self.assemble("partial")
        assembled["nodes"][0]["type"] = ""
        put_json(self.result, assembled)
        self.assertIn("invalid node type", self.validate(succeeds=False))
        assembled["nodes"][0]["type"] = "reagent"
        put_json(self.result, assembled)
        self.assertIn("invalid node type", self.validate(succeeds=False))
        assembled["change_log"] = [{"step": "custom", "what_changed": "added custom_type: reagent"}]
        put_json(self.result, assembled)
        self.validate()

    def test_benchmark_runner_produces_all_pass_skill_metrics(self):
        bench_out = self.root / "bench.json"
        self.run_script("run_benchmark", "--json-out", bench_out)
        data = get_json(bench_out)
        skill_agg = data["aggregate"]["skill"]
        base_agg = data["aggregate"]["baseline"]
        self.assertEqual(skill_agg["quote_hit_rate"], 1.0)
        self.assertEqual(skill_agg["value_grounding_rate"], 1.0)
        self.assertEqual(skill_agg["alignment_accuracy"], 1.0)
        self.assertEqual(skill_agg["total_self_loops"], 0)
        self.assertEqual(skill_agg["cases_passing_validator"], 3)
        self.assertLess(base_agg["cases_passing_validator"], skill_agg["cases_passing_validator"])

    def test_hyphenated_numbers_sci_notation_and_doi_definition_warnings(self):
        sys.path.insert(0, str(SCRIPTS))
        from kg_common import value_grounded_in_quotes
        self.assertTrue(value_grounded_in_quotes("10", ["We evaluate on CIFAR-10."]))
        self.assertTrue(value_grounded_in_quotes("-10", ["Temperature was -10 C."]))
        self.assertTrue(value_grounded_in_quotes("1e-9", ["Adam with ϵ = 10⁻⁹."]))
        self.assertTrue(value_grounded_in_quotes("2.3e19", ["FLOPs = 2.3 · 10¹⁹."]))

        put_json(self.inputs / "P1.json", {
            "source_id": "10.48550/arXiv.1810.04805",
            "paragraphs": [
                {"paragraph_id": "p1", "text": "We evaluate on CIFAR-10 using Adam with ϵ = 10⁻⁹ and cite gelu (2016)."}
            ],
        })
        sid = self.inspect()[0]["source_id"]
        self.graph_op("init")
        spec = self.work / "batch.json"
        put_json(spec, {
            "nodes": [
                {"id": "N:cifar", "type": "dataset", "name": "CIFAR-10", "definition": "Image dataset with 10 classes.",
                 "source": sid, "paragraph": "p1", "quote": "We evaluate on CIFAR-10"},
                {"id": "N:adam", "type": "method", "name": "Adam", "definition": "Optimizer with beta1 and eps=1e-9.",
                 "source": sid, "paragraph": "p1", "quote": "Adam with ϵ = 10⁻⁹"},
                {"id": "N:gelu", "type": "method", "name": "gelu", "attribution": "cited",
                 "definition": f"As reported by {sid}: activation cited in 2016.",
                 "source": sid, "paragraph": "p1", "quote": "cite gelu (2016)."},
            ],
            "edges": [],
        })
        self.graph_op("batch", "--spec", spec)
        self.assemble("partial")
        val_out = self.validate()
        self.assertIn("0 error(s), 0 warning(s)", val_out)

    def test_incremental_alignment_history_definition_upgrade_and_short_substr_noise(self):
        put_json(self.inputs / "A.json", {"source_id": "A", "paragraph_id": "p1", "text": "Transformer uses ReLU; cites gelu."})
        put_json(self.inputs / "B.json", {"source_id": "B", "paragraph_id": "p1", "text": "BERT uses gelu rather than ELU."})
        put_json(self.inputs / "C.json", {"source_id": "C", "paragraph_id": "p1", "text": "We propose Gaussian Error Linear Unit (GELU) xPhi(x)."})
        self.inspect()
        self.graph_op("init")
        put_json(self.work / "b1.json", {
            "nodes": [
                {"id": "N:tr", "type": "model", "name": "Transformer", "source": "A", "paragraph": "p1", "quote": "Transformer uses ReLU"},
                {"id": "N:relu", "type": "method", "name": "ReLU", "source": "A", "paragraph": "p1", "quote": "Transformer uses ReLU"},
                {"id": "N:bert", "type": "model", "name": "BERT", "aliases": ["Bidirectional Transformer"], "source": "B", "paragraph": "p1", "quote": "BERT uses gelu"},
                {"id": "N:gelu", "type": "method", "name": "gelu", "attribution": "cited",
                 "definition": "As reported by B: cited gelu.", "source": "B", "paragraph": "p1", "quote": "BERT uses gelu"},
                {"id": "N:elu", "type": "method", "name": "ELU", "source": "B", "paragraph": "p1", "quote": "rather than ELU."},
            ],
            "edges": [],
        })
        self.graph_op("batch", "--spec", self.work / "b1.json")
        self.run_script("align_candidates", "--graph", self.draft, "--out", self.work / "c1.json")
        c1 = get_json(self.work / "c1.json")["candidates"]
        # Short 3-letter ELU should NOT match ReLU or gelu via substring containment
        self.assertFalse(any({c["a"], c["b"]} in ({"N:relu", "N:elu"}, {"N:gelu", "N:elu"}) for c in c1))
        self.align([{"a": "N:tr", "b": "N:bert", "decision": "keep_separate", "reason": "Distinct architectures"}])

        # Stage 2 incremental: add C's GELU author node
        put_json(self.work / "b2.json", {
            "nodes": [
                {"id": "N:gelu-c", "type": "method", "name": "Gaussian Error Linear Unit", "aliases": ["GELU"],
                 "definition": "Activation function xPhi(x).", "source": "C", "paragraph": "p1",
                 "quote": "We propose Gaussian Error Linear Unit (GELU) xPhi(x)."}
            ],
            "edges": [],
        })
        self.graph_op("batch", "--graph", self.aligned, "--spec", self.work / "b2.json")
        self.run_script("align_candidates", "--graph", self.aligned, "--out", self.work / "c2.json")
        c2 = get_json(self.work / "c2.json")["candidates"]
        # Already-decided N:tr / N:bert must not be re-proposed
        self.assertFalse(any({c["a"], c["b"]} == {"N:tr", "N:bert"} for c in c2))
        self.assertTrue(any({c["a"], c["b"]} == {"N:gelu", "N:gelu-c"} for c in c2))

        put_json(self.work / "a2.json", {"pairs": [{"a": "N:gelu", "b": "N:gelu-c", "decision": "merge", "merge_basis": ["same_explicit_name"]}]})
        g2 = self.work / "g2.aligned.json"
        self.run_script("apply_alignment", "--graph", self.aligned, "--alignment", self.work / "a2.json",
                        "--base-graph", self.aligned, "--incremental-out", self.work / "inc.json", "--out", g2)
        g2_obj = get_json(g2)
        # History preserved: both N:tr/N:bert keep_separate AND N:gelu/N:gelu-c merge appear
        self.assertEqual(len(g2_obj["alignment_summary"]["pairs"]), 2)
        gelu_node = next(n for n in g2_obj["nodes"] if n["id"] == "N:gelu")
        self.assertEqual(gelu_node["attribution"], "author")
        self.assertEqual(gelu_node["definition"], "Activation function xPhi(x).")

    def test_report_support_priority_diagram_labels_multi_id_and_pdfparse_sections(self):
        put_json(self.inputs / "doc.json", {
            "schema": "pdfparse/v1",
            "source_id": "P1",
            "sections": [
                {"id": "b1", "number": None, "title": "Paper", "level": 0, "children": [
                    {"id": "b2", "number": "2", "title": "Results", "level": 1, "children": [], "block_ids": ["b3", "b4"]}
                ]}
            ],
            "blocks": [
                {"id": "b1", "page": 1, "text": "Paper"},
                {"id": "b2", "page": 2, "text": "2 Results"},
                {"id": "b3", "page": 2, "text": "ModelA achieved 90% accuracy."},
                {"id": "b4", "page": 2, "text": "ModelA achieved 85% recall."},
            ],
            "headers_footers": [{"id": "hf1", "page": 2, "text": "2"}],
        })
        self.inspect()
        rows = [json.loads(l) for f in self.para.glob("*.jsonl") for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertFalse(any(r["paragraph_id"] == "hf1" for r in rows))
        b3 = next(r for r in rows if r["paragraph_id"] == "b3")
        self.assertEqual(b3["section_path"], "Paper / 2 Results")

        multi_out = self.run_script("find_paragraphs", "--para-dir", self.para, "--id", "b3,b4")
        self.assertIn("90% accuracy", multi_out)
        self.assertIn("85% recall", multi_out)

        self.graph_op("init")
        spec = self.work / "b.json"
        nodes = [{"id": f"N:n{i}", "type": "other", "name": f"N{i}", "source": "P1", "paragraph": "b3", "quote": "ModelA"} for i in range(8)]
        nodes.append({"id": "N:m", "type": "metric", "name": "metric", "source": "P1", "paragraph": "b3", "quote": "accuracy"})
        edges = [
            {"id": "E:v1", "type": "reports_value", "src": "N:n0", "dst": "N:m", "metric": "acc", "value": "90", "unit": "%",
             "source": "P1", "paragraph": "b3", "quote": "ModelA achieved 90% accuracy."},
            {"id": "E:v2", "type": "reports_value", "src": "N:n0", "dst": "N:m", "metric": "rec", "value": "85", "unit": "%",
             "source": "P1", "paragraph": "b4", "quote": "ModelA achieved 85% recall."},
        ]
        put_json(spec, {"nodes": nodes, "edges": edges})
        self.graph_op("batch", "--spec", spec)
        put_json(self.work / "scope.json", {"questions": [{"id": "Q1", "question": "What scores?"}]})
        put_json(self.work / "unreported.json", [{"item": "Q9", "reason": "absent", "statement": "Not reported."}])
        self.run_script("query_kg", "--graph", self.draft, "--query", "search", "--pattern", "ModelA|metric",
                        "--id", "Q1", "--question", "What scores?", "--answer", "90% acc and 85% rec.",
                        "--support", "E:v1", "--support", "E:v2", "--out", self.work / "queries" / "Q1.json")
        self.assemble("success")
        report_txt = (self.result.parent / "kg_report.md").read_text(encoding="utf-8")
        self.assertIn("(E:v1):", report_txt)
        self.assertIn("(E:v2):", report_txt)
        self.assertIn("- **Unreported** (`Q9` / `absent`): Not reported.", report_txt)

        mmd = self.root / "g.mmd"
        dot = self.root / "g.dot"
        self.run_script("export_graph", "--graph", self.draft, "--format", "mermaid", "--out", mmd)
        self.run_script("export_graph", "--graph", self.draft, "--format", "dot", "--out", dot)
        self.assertIn("reports_value: acc=90%", mmd.read_text(encoding="utf-8"))
        self.assertIn("reports_value: rec=85%", dot.read_text(encoding="utf-8"))

    def test_v23_dump_anchors_snap_probe_export_and_alignment(self):
        put_json(self.inputs / "case.json", {
            "case_id": "v23-case",
            "questions": [{"id": "Q1", "question": "What does P1 report on SQuAD v1.1?"}],
        })
        put_json(self.inputs / "p1.json", {
            "source_id": "p1",
            "paragraphs": [
                {"paragraph_id": "p1", "section_path": "Intro", "text": "We evaluate \ufb01ne-tuned BERT on SQuAD v1.1 \u2014 achieving 90.0% F1."},
                {"paragraph_id": "p2", "section_path": "Method", "text": "We propose \ufb02exible GELU activation rather than ReLU."},
                {"paragraph_id": "p3", "section_path": "Result", "text": "ModelA outperforms BaselineB on the dev split."},
            ],
        })
        put_json(self.inputs / "p2.json", {
            "source_id": "p2",
            "paragraphs": [
                {"paragraph_id": "q1", "section_path": "Intro", "text": "We adopt GELU activation (Gaussian Error Linear Unit)."},
                {"paragraph_id": "q2", "section_path": "Method", "text": "BaselineB is evaluated separately."},
            ],
        })
        self.run_script("inspect_inputs", "--profile", "competition", "--input", self.inputs, "--work", self.work)
        scope = json.loads((self.work / "scope.json").read_text(encoding="utf-8"))
        self.assertEqual(scope.get("min_queries"), 3)

        # 1. find_paragraphs --dump --start --limit --out
        dump_file = self.work / "p1_dump.txt"
        dump_res = json.loads(self.run_script(
            "find_paragraphs", "--para-dir", self.para, "--source", "p1", "--dump", "--start", "1", "--limit", "2", "--out", dump_file
        ))
        self.assertEqual(dump_res["paragraphs"], 2)
        self.assertEqual(dump_res["total_matched"], 3)
        dump_txt = dump_file.read_text(encoding="utf-8")
        self.assertIn("[p1 / p2]", dump_txt)
        self.assertIn("[p1 / p3]", dump_txt)
        self.assertNotIn("[p1 / p1]", dump_txt)

        # 2. graph_op batch with quote_start/quote_end anchors and --snap-verbatim
        self.graph_op("init")
        spec = self.work / "batch_v23.json"
        put_json(spec, {
            "nodes": [
                {"id": "N:ds", "type": "dataset", "name": "SQuAD v1.1",
                 "definition": "Question answering benchmark SQuAD v1.1.",
                 "source": "p1", "paragraph": "p1", "quote_start": "fine-tuned BERT", "quote_end": "SQuAD v1.1"},
                {"id": "N:gelu1", "type": "method", "name": "gelu activation",
                 "definition": "As reported by p2: GELU activation.", "attribution": "cited", "confidence": "medium",
                 "source": "p2", "paragraph": "q1", "quote": "We adopt GELU activation (Gaussian Error Linear Unit)."},
                {"id": "N:gelu2", "type": "method", "name": "Gaussian Error Linear Unit",
                 "definition": "Flexible GELU activation.",
                 "source": "p1", "paragraph": "p2", "quote": "We propose flexible GELU activation rather than ReLU."},
                {"id": "N:ma", "type": "model", "name": "ModelA",
                 "source": "p1", "paragraph": "p3", "quote": "ModelA outperforms BaselineB"},
                {"id": "N:mb", "type": "model", "name": "BaselineB",
                 "source": "p2", "paragraph": "q2", "quote": "BaselineB is evaluated separately."},
            ],
            "edges": [
                {"id": "E:e1", "type": "evaluated_on", "src": "N:ma", "dst": "N:ds",
                 "source": "p1", "paragraph": "p1", "quote": "fine-tuned BERT on SQuAD v1.1 - achieving 90.0% F1."},
                {"id": "E:low_dir", "type": "related_to", "src": "N:ma", "dst": "N:gelu2",
                 "confidence": "low", "strength": "direct",
                 "source": "p1", "paragraph": "p2", "quote_start": "flexible GELU"},
            ],
        })
        # Without --snap-verbatim, ASCII 'fine-tuned' / '-' must still be rejected
        bad_batch = self.run_script("graph_op", "--graph", self.draft, "--para-dir", self.para, "batch", "--spec", spec, succeeds=False)
        self.assertIn("quote not found", bad_batch)

        # With --snap-verbatim, ligatures and em-dash snap cleanly to exact verbatim text
        batch_out = json.loads(self.graph_op("batch", "--spec", spec, "--snap-verbatim"))
        self.assertEqual(batch_out["snapped_quotes"], 2)

        # Paraphrased text must still fail even with --snap-verbatim
        bad_para = self.work / "bad_para.json"
        put_json(bad_para, {"nodes": [{"id": "N:bad", "type": "other", "name": "Bad", "source": "p1", "paragraph": "p3", "quote": "ModelA is way better than BaselineB"}]})
        paraphrase_err = self.run_script("graph_op", "--graph", self.draft, "--para-dir", self.para, "batch", "--spec", bad_para, "--snap-verbatim", succeeds=False)
        self.assertIn("quote not found", paraphrase_err)

        # 3. apply_alignment: canonical_name override + compared_with on keep_separate
        put_json(self.work / "align_v23.json", {
            "pairs": [
                {"a": "N:gelu1", "b": "N:gelu2", "decision": "merge",
                 "merge_basis": ["same_explicit_name", "same_definition"],
                 "canonical_name": "Gaussian Error Linear Unit (GELU)"},
                {"a": "N:ma", "b": "N:mb", "decision": "keep_separate",
                 "reason": "Distinct models compared on dev split.",
                 "relation": "compared_with",
                 "relation_evidence": [{"source_id": "p1", "paragraph_id": "p3", "quote": "ModelA outperforms BaselineB on the dev split."}]},
            ]
        })
        self.run_script(
            "apply_alignment", "--graph", self.draft, "--alignment", self.work / "align_v23.json",
            "--para-dir", self.para, "--base-graph", self.draft, "--incremental-out", self.work / "incremental.json",
            "--out", self.aligned,
        )
        aligned_g = json.loads(self.aligned.read_text(encoding="utf-8"))
        gelu_node = next(n for n in aligned_g["nodes"] if n["id"] == "N:gelu1")
        self.assertEqual(gelu_node["canonical_name"], "Gaussian Error Linear Unit (GELU)")
        self.assertIn("gelu activation", gelu_node["aliases"])
        self.assertEqual(gelu_node["merge_notes"][0]["renamed_from"], "gelu activation")
        self.assertTrue(any(e["type"] == "compared_with" for e in aligned_g["edges"]))

        # 4. query_kg --batch --probe + actionable --support error
        qspec = self.work / "qspec_v23.json"
        put_json(qspec, {"queries": [{"id": "Q1", "question": "What does P1 report on SQuAD v1.1?", "query": "search", "pattern": "SQuAD"}]})
        probe = json.loads(self.run_script("query_kg", "--graph", self.aligned, "--batch", qspec, "--probe"))
        self.assertTrue(probe["probe"])
        self.assertIn("N:ds", probe["queries"][0]["support_candidates"])

        bad_sup = self.run_script(
            "query_kg", "--graph", self.aligned, "--query", "search", "--pattern", "SQuAD",
            "--id", "Q1", "--question", "What does P1 report on SQuAD v1.1?", "--answer", "90.0% F1.",
            "--support", "E:nonexistent", "--out", self.work / "queries" / "Q1.json", succeeds=False,
        )
        self.assertIn("E:nonexistent", bad_sup)
        self.assertIn("valid returned IDs", bad_sup)

        put_json(qspec, {"queries": [{
            "id": "Q1", "question": "What does P1 report on SQuAD v1.1?",
            "query": "search", "pattern": "SQuAD", "answer": "SQuAD v1.1 is evaluated.", "support": ["N:ds"],
        }]})
        self.run_script("query_kg", "--graph", self.aligned, "--batch", qspec, "--out-dir", self.work / "queries")

        # 5. export_graph multi-format and --format all
        exp_dir = self.root / "exports"
        exp_res = json.loads(self.run_script(
            "export_graph", "--graph", self.aligned, "--format", "graphml,json,cypher,mermaid", "--out-dir", exp_dir
        ))
        self.assertEqual(len(exp_res["exports"]), 4)
        for ext in ("graphml", "json", "cypher", "mmd"):
            self.assertTrue((exp_dir / f"graph.{ext}").is_file())
        all_res = json.loads(self.run_script(
            "export_graph", "--graph", self.aligned, "--format", "all", "--out-dir", exp_dir, "--prefix", "allg"
        ))
        self.assertEqual(len(all_res["exports"]), 5)

        # 6. assemble_result direct low-confidence edge reason + validate_result SQuAD v1.1 warning suppression
        self.assemble("success")
        res_obj = json.loads(self.result.read_text(encoding="utf-8"))
        low_unc = next(u for u in res_obj["uncertainties"] if u["item"] == "E:low_dir")
        self.assertEqual(low_unc["reason"], "low_confidence_edge")
        report_txt = (self.result.parent / "kg_report.md").read_text(encoding="utf-8")
        self.assertIn("Preserved base node IDs:", report_txt)
        val = self.validate("--min-queries", "1")
        self.assertIn("0 error(s), 0 warning(s)", val)

    def test_v24_html_tables_chem_math_bohrium_jsonl_and_md_escaping(self):
        sys.path.insert(0, str(SCRIPTS))
        from kg_common import value_grounded_in_quotes

        # 1. Numeric grounding for LaTeX \sim/\%, ranges, ±, approx, minus, while keeping strict loopholes closed
        self.assertTrue(value_grounded_in_quotes("40-60", [r"$\varepsilon_{CO}\sim40\%$ to $\sim60\%$"]))
        self.assertTrue(value_grounded_in_quotes(">90", [r"CO with >90% Faradaic efficiency at −1.1 V"]))
        self.assertTrue(value_grounded_in_quotes("3.1 ± 0.5", ["KIE = 3.1 ± 0.5"]))
        self.assertTrue(value_grounded_in_quotes("-2.90", ["(H) −2.90 ± 0.02"]))
        self.assertFalse(value_grounded_in_quotes("1", ["scored 91.5%"]))

        # 2. Bohrium JSONL with resourceId, split duplicate resourceId, document_title, HTML table, and CO₂ Unicode
        jsonl_lines = [
            {"kind": "document_title", "page": 1, "resourceId": "pdf-title", "text": "Electrocatalytic CO₂ Reduction"},
            {"kind": "text", "page": 2, "resourceId": "pdf-split", "text": "Part one of the split block about poly-4-vinylpyridine."},
            {"kind": "text", "page": 2, "resourceId": "pdf-split", "text": "Part two of the split block with CO₂ intermediate."},
            {
                "kind": "table", "page": 5, "resourceId": "pdf-tbl1",
                "text": (
                    '<table><tr><td rowspan="2">Catalyst</td><td colspan="2">Params</td></tr>'
                    '<tr><td>phi</td><td>Z</td></tr>'
                    '<tr><td>CoPc-P4VP</td><td>0.29 ± 0.01</td><td>1.65 ± 0.03</td></tr></table>'
                ),
            },
        ]
        (self.inputs / "chem.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in jsonl_lines) + "\n", encoding="utf-8"
        )
        put_json(self.inputs / "case.json", {
            "case_id": "v24-chem",
            "questions": [{"id": "Q1", "question": "What are phi and Z for CoPc-P4VP?"}],
        })
        sources = self.inspect()
        self.assertEqual(sources[0]["paragraph_count"], 4)
        self.assertEqual(sources[0]["title"], "Electrocatalytic CO₂ Reduction")
        sid = sources[0]["source_id"]

        rows = [json.loads(ln) for fp in self.para.glob("*.jsonl") for ln in fp.read_text(encoding="utf-8").splitlines() if ln.strip()]
        pids = {r["paragraph_id"] for r in rows}
        self.assertIn("pdf-split", pids)
        self.assertIn("pdf-split#2", pids)
        tbl_row = next(r for r in rows if r["paragraph_id"] == "pdf-tbl1")
        self.assertEqual(tbl_row["section_path"], "Table")

        # 3. find_paragraphs --tables --json parses rowspan/colspan and produces exact verbatim_row
        tbl_out = self.work / "tables.json"
        tbl_summary = json.loads(self.run_script("find_paragraphs", "--para-dir", self.para, "--tables", "--json", "--out", tbl_out))
        self.assertEqual(tbl_summary["tables"], 1)
        self.assertEqual(tbl_summary["total_rows"], 1)
        tables_data = get_json(tbl_out)["tables"][0]
        self.assertEqual(tables_data["headers"], ["Catalyst", "Params / phi", "Params / Z"])
        vrow = tables_data["rows"][0]["verbatim_row"]
        self.assertEqual(tables_data["rows"][0]["values"]["Params / phi"], "0.29 ± 0.01")

        # 4. batch --upsert --overwrite-fields + uncertainty on reports_value + IUPAC locant definition
        self.graph_op("init")
        spec1 = self.work / "b1.json"
        put_json(spec1, {
            "nodes": [
                {"id": "N:cat", "type": "material", "name": "CoPc-P4VP",
                 "definition": "Initial short def.", "source": sid, "paragraph": "pdf-split",
                 "quote": "poly-4-vinylpyridine"},
                {"id": "N:phi", "type": "metric", "name": "phi",
                 "source": sid, "paragraph": "pdf-tbl1", "quote": vrow},
            ],
            "edges": [
                {"id": "E:phi", "type": "reports_value", "src": "N:cat", "dst": "N:phi",
                 "metric": "phi", "value": "0.29", "uncertainty": "0.01",
                 "conditions": "Table 1 | pH 5", "source": sid, "paragraph": "pdf-tbl1", "quote": vrow},
            ],
        })
        self.graph_op("batch", "--spec", spec1)
        spec2 = self.work / "b2.json"
        put_json(spec2, {
            "nodes": [
                {"id": "N:cat", "type": "material", "name": "CoPc-P4VP",
                 "definition": "Cobalt phthalocyanine encapsulated in poly-4-vinylpyridine.",
                 "source": sid, "paragraph": "pdf-split#2", "quote": "CO₂ intermediate"},
            ],
            "edges": [],
        })
        self.graph_op("batch", "--spec", spec2, "--upsert", "--overwrite-fields")
        g = get_json(self.draft)
        cat = next(n for n in g["nodes"] if n["id"] == "N:cat")
        self.assertEqual(cat["definition"], "Cobalt phthalocyanine encapsulated in poly-4-vinylpyridine.")

        # 5. Single-paper fast path (assemble directly from graph.draft.json) + pipe escaping + 0 IUPAC warnings
        qspec = self.work / "qspec.json"
        put_json(qspec, {"queries": [{
            "id": "Q1", "question": "What are phi and Z for CoPc-P4VP?",
            "query": "reports", "node": "N:cat", "answer": "phi is 0.29 ± 0.01.", "support": ["E:phi"],
        }]})
        self.run_script("query_kg", "--graph", self.draft, "--batch", qspec, "--out-dir", self.work / "queries")
        self.assemble("success")
        report_txt = (self.result.parent / "kg_report.md").read_text(encoding="utf-8")
        self.assertIn("0.29 ± 0.01", report_txt)
        self.assertIn("Table 1 \\| pH 5", report_txt)
        val = self.validate("--min-queries", "1")
        self.assertIn("0 error(s), 0 warning(s)", val)


if __name__ == "__main__":
    unittest.main()
