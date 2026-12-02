"""Public pipeline coverage for individually scoped counts and RDF relation evidence."""
import argparse
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, os.environ.get("NANOPUB_TEST_SCRIPTS", str(Path(__file__).resolve().parents[1] / "scripts")))
import np_build as build


SOURCE = """=== page 3 ===
Each of the same 12 coupons was tested once under each mode.
The timer started when the valve opened. The reading had to stay stable for 3 samples.
A stable reading at exactly 18 s was counted.
=== page 5 ===
Table 1. Coupons stable by 18 s
Mode  Samples  Stable
Alpha  12  8
Beta  12  7

Coupon QA-6 showed no stability at the observation cutoff of 60 s.
The last observation of QA-6 limits extrapolation of the Alpha tally beyond the tested coupons.
=== page 8 ===
The start trials were separate. The probe was unplugged and no readings were stored.
Table 2. Start trials with a green indicator by 4 s
Mode  Start trials  Indicator
Alpha  10  7
Beta  10  9
"""


def span(quote, page):
    return {"quote": quote, "locator": {"page": page}}


def count_claim(aid, mode, count, total, page, caption, column, deadline):
    row = f"{mode}  {total}  {count}"
    table = caption.partition(".")[0]
    evidence = span(row, page)
    evidence["locator"]["table"] = {"id": table, "row": mode, "column": column}
    return {"id": aid, "claim_type": "result", "subject": mode, "predicate": "met",
            "object": str(count), "confidence": "high",
            "text": f"{mode} met the {column.lower()} criterion in {count} of {total} by {deadline}.",
            "evidence": evidence, "supporting_evidence": [span(caption, page)]}


def drafts():
    optical = "Table 1. Coupons stable by 18 s"
    electrical = "Table 2. Start trials with a green indicator by 4 s"
    claims = [count_claim("A1", "Alpha", 8, 12, 5, optical, "Stable", "18 s"),
              count_claim("A2", "Beta", 7, 12, 5, optical, "Stable", "18 s"),
              {"id": "A3", "claim_type": "observation", "subject": "QA-6", "predicate": "showed no",
               "object": "stability", "confidence": "high",
               "text": "Coupon QA-6 showed no stability at the observation cutoff of 60 s.",
               "evidence": span("Coupon QA-6 showed no stability at the observation cutoff of 60 s.", 5)},
              count_claim("A4", "Alpha", 7, 10, 8, electrical, "Indicator", "4 s"),
              count_claim("A5", "Beta", 9, 10, 8, electrical, "Indicator", "4 s"),
              {"id": "A6", "claim_type": "limitation", "subject": "Later readings", "predicate": "are",
               "object": "unreported", "confidence": "low", "text": "Later readings are unreported.",
               "evidence": {"relation": "not_reported"}}]
    claims[0]["supporting_evidence"] += [
        span("Each of the same 12 coupons was tested once under each mode.", 3),
        span("The timer started when the valve opened. The reading had to stay stable for 3 samples.", 3),
        span("A stable reading at exactly 18 s was counted.", 3)]
    claims[3]["supporting_evidence"] += [span("The start trials were separate.", 8),
                                        span("The probe was unplugged and no readings were stored.", 8)]
    relation_quote = "The last observation of QA-6 limits extrapolation of the Alpha tally beyond the tested coupons."
    relation = {"id": "R1", "subject": "A3", "predicate": "qualifies", "object": "A1",
                "confidence": "high", "evidence": span(relation_quote, 5)}
    return claims, [relation, dict(relation, id="R2", object="A6")]


QUESTIONS = {"case_id": "scoped-example", "questions": [{"id": "Q1"}, {"id": "Q2"}]}
FIELDS = {"answer": [
    {"question_id": "Q1", "response": "Each of the same 12 coupons ran once per mode. The timer started at "
     "valve opening and required stability for 3 samples. Readings at exactly 18 s qualified [A1]. "
     "Alpha stabilized 8/12 by 18 s [A1]. Beta stabilized 7/12 by 18 s [A2].",
     "notes": "The Alpha tally missed 4/12 by 18 s [A1]. QA-6 remained unstable at the 60 s cutoff [A3]."},
    {"question_id": "Q2", "response": "At separate starts the probe was unplugged and no readings were stored. "
     "Alpha had the indicator in 7/10 by 4 s [A4]. Beta had it in 9/10 by 4 s [A5]."}]}


class ScopedCountsAndRelations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.text = self.root / "source.txt"
        self.text.write_text(SOURCE, encoding="utf-8")
        self.claims, self.relations = drafts()
        self.fields = copy.deepcopy(FIELDS)

    def put(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def finalise(self):
        args = argparse.Namespace(assertions=self.put("draft.json", self.claims), text=str(self.text),
                                  case=self.put("case.json", QUESTIONS), fields=self.put("fields.json", self.fields),
                                  relations=self.put("relations.json", self.relations), out=str(self.root),
                                  status="success", doc=None, text_meta=None, unresolved=None, log=None)
        with redirect_stdout(io.StringIO()):
            status = build.cmd_finalise(args)
        result = json.loads((self.root / "result.json").read_text(encoding="utf-8"))
        checks = {check["id"]: check for check in result["nanopub"]["quality"]["checks"]}
        return status, checks, result

    def test_formal_answer_and_rdf_relation_evidence(self):
        status, checks, result = self.finalise()
        self.assertEqual(status, 0, checks)
        report = (self.root / "report.md").read_text(encoding="utf-8")
        for phrase in ("same 12 coupons ran once per mode", "at exactly 18 s qualified",
                       "probe was unplugged and no readings were stored"):
            self.assertIn(phrase, report)
        edge = result["nanopub"]["relations"][0]
        quote = edge["evidence"]["quote"]
        loc = edge["evidence"]["locator"]
        start, end = loc["char_offset"]
        self.assertEqual(SOURCE[start:end], quote)
        self.assertIn("R1 · A3 **qualifies** A1", report)
        self.assertIn(f"p. 5 / chars [{start}, {end}) · {quote}", report)

        try:
            from rdflib import Dataset, Literal, Namespace, URIRef
            from rdflib.namespace import DCTERMS, RDF
        except ImportError:
            self.skipTest("RDFLib required for independent TriG parsing")
        trig = self.root / "out.trig"
        args = argparse.Namespace(assertions=self.root / "result.json", text=self.text, case=self.root / "case.json",
                                  base="urn:example:", out=trig, orcid=None, doc=None)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(build.cmd_trig(args), 0)
        dataset = Dataset()
        dataset.parse(trig, format="trig")
        default = dataset.default_graph if hasattr(dataset, "default_graph") else dataset.default_context
        field = Namespace("urn:example:field/")
        subject = URIRef("urn:example:assertion-A3")
        predicate = URIRef("urn:example:relation/qualifies")
        obj = URIRef("urn:example:assertion-A1")
        resource = default.value(predicate=DCTERMS.identifier, object=Literal("R1"))
        self.assertIn((subject, predicate, obj), default)
        self.assertIn((resource, RDF.type, RDF.Statement), default)
        for key, value in ((RDF.subject, subject), (RDF.predicate, predicate), (RDF.object, obj),
                           (DCTERMS.description, Literal(quote)), (field.page, Literal(5)),
                           (field.charStart, Literal(start)), (field.charEnd, Literal(end))):
            self.assertIn((resource, key, value), default)
        self.assertEqual(json.loads(str(default.value(resource, field.locator))), loc)
        self.assertIsNone(default.value(predicate=DCTERMS.identifier, object=Literal("R2")))
        graph = dataset.graph(URIRef("urn:example:provenance-A1"))
        self.assertIn((obj, field.page, Literal(5)), graph)

    def test_two_setting_counts_cannot_share_an_id(self):
        for count in ("8 of 12", "8 of the 12", "8 of its 12", "8 of their 12"):
            with self.subTest(count=count):
                self.claims[0]["text"] = f"Alpha met the stable criterion in {count} by 18 s, compared with 7 under Beta."
                status, checks, _ = self.finalise()
                self.assertEqual(status, 1)
                self.assertFalse(checks["Q2_atomic"]["passed"])

    def test_equivalent_deadline_and_repeated_count(self):
        self.claims[0]["text"] = "Alpha met the stable criterion in 8 of its 12 (8/12) by 0.3 minutes."
        self.fields["answer"][0]["notes"] = "Alpha had missed 4/12 by 18.0 seconds [A1]."
        status, checks, _ = self.finalise()
        self.assertEqual(status, 0, checks)

    def test_selected_count_denominator_and_deadline(self):
        for replacement, detail in (("8 of 7 by 18 s", "count or denominator"),
                                    ("7 of 12 by 18 s", "count or denominator"),
                                    ("8 of 12", "source deadline"),
                                    ("8 of 12 before 18 s", "source deadline")):
            with self.subTest(replacement=replacement):
                self.claims[0]["text"] = f"Alpha met the stable criterion in {replacement}."
                status, checks, _ = self.finalise()
                self.assertEqual(status, 1)
                self.assertIn(detail, checks["Q13_qualifiers_kept"]["detail"])

    def test_answer_notes_cannot_move_group_complement_to_individual_window(self):
        self.fields["answer"][0]["notes"] = "About 1/3 missed within 60 s [A1, A3]."
        status, checks, _ = self.finalise()
        self.assertEqual(status, 1)
        self.assertIn("1/3", checks["Q18_output_contract"]["detail"])

    def test_markdown_brief_with_unbracketed_references(self):
        status, _, result = self.finalise()
        self.assertEqual(status, 0)
        claims = result["nanopub"]["assertions"]
        row = "| Alpha | 约 1/3 在 60 s 内未稳定 | A1、A3 |"
        invalid = build.np_validate.brief_scope_check(row, claims, SOURCE)
        self.assertFalse(invalid["passed"])
        self.assertIn("line 1", invalid["detail"])
        valid = build.np_validate.brief_scope_check(row.replace("60 s", "18 s"), claims, SOURCE)
        self.assertTrue(valid["passed"])


if __name__ == "__main__":
    unittest.main()
