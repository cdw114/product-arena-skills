import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from evidence_review import edge_conflict, observation_errors
from kg_common import value_grounded_in_quotes


def field(value, raw, context=None, paragraph_id=None):
    return {"value": value, "raw": raw,
            **({"context": context} if context else {}),
            **({"paragraph_id": paragraph_id} if paragraph_id else {})}


class EvidenceAuditTest(unittest.TestCase):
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
