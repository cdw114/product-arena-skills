import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from evidence_review import edge_conflict, observation_errors, resolve_claims
from kg_common import snap_verbatim_quote, value_grounded_in_quotes
from query_kg import q_paths


def field(value, raw, context=None, paragraph_id=None):
    return {"value": value, "raw": raw,
            **({"context": context} if context else {}),
            **({"paragraph_id": paragraph_id} if paragraph_id else {})}


class EvidenceAuditTest(unittest.TestCase):
    def test_page_on_individual_citation_is_retained_and_checked(self):
        evidence = [
            {"attached_to":"N:one", "source_id":"paper", "paragraph_id":"p1", "quote":"First statement."},
            {"attached_to":"N:two", "source_id":"paper", "paragraph_id":"p2", "quote":"Second statement.",
             "page":4, "page_source":"input"}]
        citations = [{"item":"N:one", "paragraph_id":"p1"},
                     {"item":"N:two", "paragraph_id":"p2", "include_page":True}]
        claims = [{"kind":"quote", "citations":citations}]
        answer, support = resolve_claims(claims, {}, {}, evidence)
        self.assertEqual(answer, "First statement.\nSecond statement. [paper, p. 4]")
        self.assertEqual(support, ["N:one", "N:two"])
        citations[0]["include_page"] = True
        with self.assertRaisesRegex(ValueError, "input-supplied page"):
            resolve_claims(claims, {}, {}, evidence)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "work"
        self.inputs = self.root / "input"
        self.graph = self.work / "graph.draft.json"
        self.output = self.root / "output" / "result.json"

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def run_cli(self, script, *args, expected=0):
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / (script + ".py")), *map(str, args)],
                                capture_output=True, encoding="utf-8", errors="replace")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output

    def test_numeric_tokens_and_qualifiers(self):
        self.assertTrue(value_grounded_in_quotes("1.59", ["1·59"]))
        self.assertTrue(value_grounded_in_quotes("40 ± 3", ["40\uf0a0±\uf0a03 μas"]))
        self.assertTrue(value_grounded_in_quotes("<=20", ["⩽20 μas"]))
        self.assertFalse(value_grounded_in_quotes("≤20", ["20 μas"]))
        self.assertFalse(value_grounded_in_quotes("≥20", ["≤20 μas"]))
        self.assertTrue(value_grounded_in_quotes(r"\lesssim 20", ["≲20 μas"]))
        self.assertFalse(value_grounded_in_quotes("≤20", ["≲20 μas"]))
        text = "We estimated a ring width of 20 μas."
        edge = {"value": 20, "unit": "μas", "evidence": [{"source_id": "S", "page": 4, "paragraph_id": "p4", "quote": text}],
                "observation": {"value": field(20, "20"), "unit": field("μas", "μas"),
                                "operator": {**field("≤", "⩽", "⩽20", "p4"), "visual_id": "width"}}}
        self.assertTrue(observation_errors(edge))
        self.assertEqual(observation_errors(edge, {("S", 4, "width"): "⩽20 μas"}), [])
        self.assertTrue(observation_errors(edge, {("S", 5, "width"): "⩽20 μas"}))
        edge["observation"].pop("operator")
        edge["evidence"][0]["quote"] = "The width is ≤20 μas."
        self.assertIn("record its operator", "\n".join(observation_errors(edge)))

    def test_table_cell_rejects_value_from_adjacent_pipeline(self):
        row = "April 5 Fiducial χ²log CA"
        reviewed = f"{row} | eht-imaging 0% | 1.02\n{row} | SMILI 0% | 1.10"
        evidence = {"source_id": "S", "page": 20, "paragraph_id": "p20", "visual_id": "table5",
                    "quote": "1.02 0.87 0.30 1.10 1.01 0.39"}
        reading = {**field(1.10, "1.10", f"{row} | SMILI 0% | 1.10", "p20"),
                   "visual_id": "table5", "table_cell": {"row": row, "column": "SMILI 0%"}}
        edge = {"value": 1.10, "evidence": [evidence], "observation": {"value": reading}}
        review = {("S", 20, "table5"): reviewed}
        self.assertEqual(observation_errors(edge, review), [])
        reading.update(value=1.02, raw="1.02", context=f"{row} | SMILI 0% | 1.02")
        edge["value"] = 1.02
        self.assertIn("context is not part", "\n".join(observation_errors(edge, review)))
        reading["context"] = f"{row} | eht-imaging 0% | 1.02"
        self.assertIn("exact row | column | value", "\n".join(observation_errors(edge, review)))

    def test_mean_and_dispersion_must_share_reviewed_table_cell(self):
        context = "Time window B | Cell voltage (V) | 2.95±0.06"
        adjacent = "Time window C | Cell voltage (V) | 2.95±0.06"
        review = {("S", 77, "table"): f"{context}\n{adjacent}"}
        evidence = {"source_id": "S", "page": 77, "paragraph_id": "p77", "visual_id": "table",
                    "quote": "Time window B: 2.95 ± 0.06. Time window C: 2.95 ± 0.06."}
        cell = {"row": "Time window B", "column": "Cell voltage (V)", "cell_raw": "2.95±0.06"}
        obs = {key: {**field(value, raw, context, "p77"), "visual_id": "table", "table_cell": dict(cell)}
               for key, value, raw in (("value", 2.95, "2.95"), ("dispersion", 0.06, "0.06"))}
        edge = {"value": 2.95, "observation": obs, "evidence": [evidence]}
        self.assertEqual(observation_errors(edge, review), [])
        obs["dispersion"]["table_cell"]["row"] = "Time window C"
        obs["dispersion"]["context"] = adjacent
        self.assertIn("same reviewed table cell", "\n".join(observation_errors(edge, review)))
        obs["dispersion"]["table_cell"]["row"] = "Time window B"
        obs["dispersion"].update(context=context, raw="2.95", value=2.95)
        self.assertIn("original value or dispersion component", "\n".join(observation_errors(edge, review)))
        del obs["dispersion"]
        self.assertIn("same reviewed table cell", "\n".join(observation_errors(edge, review)))

    def test_pdf_wrap_keeps_original_quote_and_numeric_field_context(self):
        text = "The for-\nward efﬁciency was\n2.95 V."
        pid = "pdf:fixture-p01-b001"
        self.assertIsNone(snap_verbatim_quote("forward efficiency was 2.95 V.", text))
        self.assertEqual(snap_verbatim_quote("forward efficiency was 2.95 V.", text, pdf_wrap=True),
                         "for-\nward efﬁciency was\n2.95 V.")
        self.assertIsNone(snap_verbatim_quote("forward", "for-\nward and for-\nward", pdf_wrap=True))
        self.assertIsNone(snap_verbatim_quote("29", "2-\n9", pdf_wrap=True))
        self.write(self.inputs / "paper.json", {"source_id": "S", "paragraphs": [
            {"paragraph_id": pid, "text": text, "page": 1}]})
        self.run_cli("inspect_inputs", "--input", self.inputs, "--work", self.work)
        evidence = {"source_id": "S", "paragraph_id": pid, "quote": "forward efficiency was 2.95 V."}
        self.write(self.work / "batch.json", {
            "nodes": [{"id": node, "type": "metric", "name": node, "evidence": [evidence]} for node in ("N:a", "N:b")],
            "edges": [{
                "id": "E:a", "src": "N:a", "dst": "N:b", "type": "reports_value", "metric": "voltage",
                "value": 2.95, "evidence": [evidence],
                "observation": {
                    "outcome": field("forward efficiency", "forward efficiency", paragraph_id=pid),
                    "value": field(2.95, "2.95", "efficiency was 2.95 V", pid),
                },
            }],
        })
        self.run_cli("graph_op", "batch", "--graph", self.graph, "--para-dir", self.work / "paragraphs",
                     "--spec", self.work / "batch.json", "--snap-verbatim")
        edge = self.read(self.graph)["edges"][0]
        self.assertEqual(edge["observation"]["outcome"]["raw"], "for-\nward efﬁciency")
        self.assertEqual(edge["observation"]["value"]["context"], "efﬁciency was\n2.95 V")
        self.assertEqual(observation_errors(edge), [])

    def test_explicit_path_keeps_parallel_edge_and_adds_only_incident_observations(self):
        graph = {
            "nodes": [{"id": node} for node in "abcd"],
            "edges": [
                {"id": "alternate", "src": "a", "dst": "b", "type": "uses"},
                {"id": "chosen", "src": "a", "dst": "b", "type": "supports"},
                {"id": "next", "src": "b", "dst": "c", "type": "supports"},
                {"id": "measured", "src": "b", "dst": "d", "type": "reports_value", "observation": {"value": 1}},
            ],
        }
        route = {"src": "a", "dst": "c", "edge_ids": ["chosen", "next"], "observation_edges": ["measured"]}
        result, gaps = q_paths(graph, SimpleNamespace(routes=[route]))
        self.assertEqual(gaps, [])
        self.assertEqual([step["edge"] for step in result["paths"][0]["path_steps"]], ["chosen", "next"])
        self.assertEqual({edge["id"] for edge in result["edges"]}, {"chosen", "next", "measured"})
        with self.assertRaisesRegex(ValueError, "cannot continue the directed route"):
            q_paths(graph, SimpleNamespace(routes=[{**route, "edge_ids": ["next", "chosen"]}]))
        graph["edges"][-1]["src"] = "d"
        with self.assertRaisesRegex(ValueError, "attach to a node"):
            q_paths(graph, SimpleNamespace(routes=[route]))

    def test_comparator_denominator_cannot_come_from_other_arm(self):
        treatment = "123 (19%) of 659 patients in higher dose group"
        control = "75 (12%) of 613 patients in usual care group"
        quote = f"{treatment} versus {control}."
        obs = {
            "group": field("higher dose group", "higher dose group"),
            "comparator": field("usual care group", "usual care group"),
            "numerator": field(123, "123", treatment),
            "denominator": field(659, "659", treatment),
            "comparator_numerator": field(75, "75", control),
            "comparator_denominator": field(613, "613", control),
        }
        edge = {"value": 123, "evidence": [{"quote": quote}], "observation": obs}
        self.assertEqual(observation_errors(edge), [])
        obs["comparator_denominator"].update(value=659, raw="659", context=quote)
        self.assertIn("comparator numerator and denominator must be paired", "\n".join(observation_errors(edge)))
        del obs["comparator_denominator"]
        self.assertIn("same count fields for each", "\n".join(observation_errors(edge)))

    def test_followup_denominator_across_passages(self):
        group, basis = "usual care", "completed follow-up form"
        prior = "The completed follow-up form was available for 610 patients in usual care, out of 613 assigned."
        next_page = "In usual care with a completed follow-up form, 530 received the drug."
        edge = {"value": 530, "evidence": [{"quote": prior, "paragraph_id": "p6"},
                                          {"quote": next_page, "paragraph_id": "p7"}],
                "observation": {"numerator": field(530, "530", next_page, "p7"),
                                "denominator": field(610, "610", prior.split(",")[0], "p6"),
                                "group": field(group, group), "denominator_basis": field(basis, basis)}}
        self.assertEqual(observation_errors(edge), [])
        edge["observation"]["denominator"].update(value=613, raw="613", context=prior)
        self.assertIn("numerator and denominator need one expression", "\n".join(observation_errors(edge)))

    def test_gate_replays_claims_paths_conflicts_and_catches_mutations(self):
        excerpts = {
            "p1": "123 (19%) of 659 in the assigned arm died versus 75 of 613. Rate ratio 1·59 (95% CI 1·20–2·10).",
            "p2": "The authors derived the limit.",
            "p3": "The result requires the limit.",
            "p4": "The authors reported no significant difference for endpoint A.",
            "p5": "Table 2: endpoint A, risk ratio 1·30 (1·01–1·68).",
        }
        self.write(self.inputs / "paper.json", {"source_id": "S", "paragraphs": [
            {"paragraph_id": pid, "text": text, "page": i} for i, (pid, text) in enumerate(excerpts.items(), 1)]})
        self.run_cli("inspect_inputs", "--input", self.inputs, "--work", self.work)
        evidence = lambda pid: {"source_id": "S", "paragraph_id": pid, "quote": excerpts[pid]}
        number_context = excerpts["p1"]
        obs = {
            "numerator": field(123, "123", number_context, "p1"),
            "denominator": field(659, "659", number_context, "p1"),
            "estimate": field(1.59, "1·59", number_context, "p1"),
            "effect_type": field("Rate ratio", "Rate ratio", number_context, "p1"),
            "interval_type": field("95% CI", "95% CI", number_context, "p1"),
            "interval": field([1.20, 2.10], "1·20–2·10", number_context, "p1"),
        }
        conflict = {"comparison": "endpoint A", "evidence_a": evidence("p4"), "evidence_b": evidence("p5")}
        self.write(self.work / "batch.json", {
            "nodes": [{"id": f"N:{i}", "type": "conclusion", "name": f"item {i}", "evidence": [evidence(pid)]}
                      for i, pid in enumerate(("p1", "p2", "p3", "p4", "p5"))],
            "edges": [
                {"id": "E:outcome", "type": "reports_value", "src": "N:0", "dst": "N:1",
                 "metric": "mortality", "value": 123, "evidence": [evidence("p1")], "observation": obs},
                {"id": "E:approx", "type": "derives", "src": "N:0", "dst": "N:1",
                 "claim_kind": "approximation", "evidence": [evidence("p2")]},
                {"id": "E:condition", "type": "requires", "src": "N:1", "dst": "N:2", "evidence": [evidence("p3")]},
                {"id": "E:conflict", "type": "contradicts", "src": "N:3", "dst": "N:4",
                 "evidence": [evidence("p4"), evidence("p5")], "conflict": conflict},
            ],
        })
        self.run_cli("graph_op", "batch", "--graph", self.graph, "--para-dir", self.work / "paragraphs",
                     "--spec", self.work / "batch.json")
        cite = lambda item, pid: {"item": item, "paragraph_id": pid}
        queries = [
            {"id": "Q1", "question": "Outcome?", "query": "reports", "node": "N:0", "limitations": [],
             "claims": [{"kind": "observation", "edge": "E:outcome", "citations": [cite("E:outcome", "p1")]}]},
            {"id": "Q2", "question": "Ordered steps?", "query": "paths",
             "routes": [{"src": "N:0", "dst": "N:1", "edge_type": "derives"},
                        {"src": "N:1", "dst": "N:2", "edge_type": "requires"}],
             "claims": [{"kind": "path", "route": i, "citations": [cite(edge, pid)]}
                        for i, (edge, pid) in enumerate((("E:approx", "p2"), ("E:condition", "p3")))],
             "limitations": [{"reason": "out_of_scope", "statement": "No further derivation requested.", "blocking": False}]},
            {"id": "Q3", "question": "Source discrepancy?", "query": "conflicts", "limitations": [],
             "claims": [{"kind": "quote", "citations": [cite("E:conflict", "p4"), cite("E:conflict", "p5")]}]},
        ]
        self.write(self.work / "query.json", queries)
        self.write(self.work / "scope.json", {"questions": [
            {"id": q["id"], "question": q["question"],
             **({"required_observation_fields": ["numerator", "denominator", "estimate"]} if q["id"] == "Q1" else {}),
             **({"requires_path": True} if q["id"] == "Q2" else {})} for q in queries]})
        self.run_cli("query_kg", "--graph", self.graph, "--batch", self.work / "query.json", "--out-dir", self.work / "queries")
        self.run_cli("assemble_result", "--work", self.work, "--out", self.output, "--status", "success", "--evidence-audit")
        validate = ("--result", self.output, "--paragraphs", self.work / "paragraphs")
        self.run_cli("validate_result", *validate)
        result = self.read(self.output)
        self.assertEqual(len(result["merge_conflicts"]), 1)
        declared_case = self.inputs / "case.json"
        self.write(declared_case, {"questions": [
            {"id": "Q1", "question": "Outcome?", "min_visual_reviews": 1, "requires_compound_cells": True},
            {"id": "Q4", "question": "The missing required question?"},
        ]})
        failure = self.run_cli("validate_result", *validate, "--case", declared_case, expected=1)
        self.assertIn("requires 1 cited PDF reviews, found 0", failure)
        self.assertIn("cited values with dispersion require the same reviewed table cell", failure)
        self.assertIn("Q4: question from case specification is absent from scope", failure)
        self.assertIsNone(edge_conflict({**result["edges"][-1], "evidence": [evidence("p4")]}))
        mismatched = copy.deepcopy(result["edges"][-1])
        wrong_row = {"source_id": "S", "paragraph_id": "adjacent-row", "quote": "Endpoint B, risk ratio 1·52."}
        mismatched["evidence"][1] = mismatched["conflict"]["evidence_b"] = wrong_row
        self.assertIsNone(edge_conflict(mismatched))
        for mutate, message in [
            (lambda r: r["queries"][0].update(answer="The event rates were identical."), "rendered claims"),
            (lambda r: r["edges"][0]["observation"]["denominator"].update(value=613, raw="613"), "numerator and denominator"),
            (lambda r: r["edges"][0]["observation"]["estimate"].update(value=9.99), "estimate value does not match"),
            (lambda r: r["queries"][1]["result"]["paths"][0]["path_steps"][0].update(direction="reverse"),
             "ordered paths differ"),
            (lambda r: r["edges"][-1]["conflict"].update(evidence_b=evidence("p4")), "two distinct passages"),
        ]:
            changed = copy.deepcopy(result)
            mutate(changed)
            self.write(self.output, changed)
            self.assertIn(message, self.run_cli("validate_result", *validate, expected=1))
        corrupted_query = self.work / "queries/Q1.json"
        tampered = self.read(corrupted_query)
        tampered["answer"] = "The event rates were identical."
        self.write(corrupted_query, tampered)
        self.run_cli("assemble_result", "--work", self.work, "--out", self.output, "--status", "success", "--evidence-audit")
        self.assertEqual(self.read(self.output)["status"], "partial")


if __name__ == "__main__":
    unittest.main()
