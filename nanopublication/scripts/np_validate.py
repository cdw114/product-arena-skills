#!/usr/bin/env python3
"""np_validate.py - quality checks for a nanopub assertion file.

Usage:
    python3 np_validate.py assertions.json --text /app/work/text.txt [--json]
    python3 np_validate.py /app/output/result.json --text /app/work/text.txt   (reads .nanopub.assertions)

Exit code 0 = all checks pass, 1 = at least one check failed, 2 = input unreadable.
"""
import argparse
import json
import re
import sys
from fractions import Fraction
from pathlib import Path

from np_text import evidence_text, normalized_quote, date_mentions
from np_paired import paired_derived_spans, paired_scope_issues, prepare_paired_context
from np_fidelity import (DECIMAL, claim_differences, claim_support, compact, count_deadlines, deadline_mentions, deadlines,
                         event_counts, hedge_kinds, independent_counts, measurements_in, numeric_tokens,
                         table_context)

CLAIM_TYPES = {"observation", "definition", "method", "result", "interpretation", "limitation",
               "hypothesis", "question", "other"}
RELATION_TYPES = {"supports", "contradicts", "refines", "qualifies", "depends_on", "same_as",
                 "derived_from", "extends", "part_of", "compared_to"}
EVIDENCE_RELATIONS = {"direct", "inferred", "not_reported"}
CONFIDENCE = {"high", "medium", "low"}
UNRESOLVED_REASONS = {"not_reported", "ambiguous", "out_of_scope", "conflicting_evidence",
                      "source_unavailable", "quote_not_found", "unsupported_inference", "not_extracted",
                      "not_verified", "text_quality", "supplement_unavailable"}
NARRATIVE_ROLES = {"background", "gap", "objective", "method", "result", "conclusion",
                   "limitation", "future_work", "other"}
MARK_RE = re.compile(r"^=== page (\d+) ===$", re.M)
# Two finite-verb coordination patterns used by Q2 (heuristic).
COORD_RE = re.compile(
    r"\b(\w+ed|\w+s|was|were|is|are|has|have|had|increased|decreased|reduced|showed|show|"
    r"induced|caused|inhibited|promoted)\b[^.;]{0,80}?\b(and|but|while|whereas|which)\b"
    r"[^.;]{0,80}?\b(was|were|is|are|has|have|had|increased|decreased|reduced|showed|show|"
    r"induced|caused|inhibited|promoted)\b", re.I)
RANK_ASIDE = re.compile(
    r"\b(?:is|are|was|were|remains?|appears?|seems?)\b[^,.;]+,\s*with\s+"
    r"(?:(?:the\s+)?(?:best|worst|highest|lowest|strongest|weakest)\s+[^,.;]+?\s+(?:for|among|in|by)\s+\S"
    r"|[^,.;]+?\s+rank(?:ed|ing)\s+(?:first|last|highest|lowest)\b)"
    r"|[，；](?:而|其中)?[^，；。]{1,30}(?:表现|排名)(?:最[好佳优差高低]|第一|居首)", re.I)
SCHEMA = Path(__file__).resolve().parent.parent / "schemas" / "nanopub.schema.json"

# Independently negated clauses may have no second auxiliary verb ("the
# study specified neither ...") or no conjunction at all. Only inspect
# assertion text: its supporting excerpts can legitimately span many facts.
NEGATIVE_FACT = re.compile(
    r"\b(?:not(?!\s+only\b)|never|neither|cannot|no(?=\s+[a-z]))\b"
    r"|\b(?:absent|unavailable|unrecorded|unreported|unmeasured|unlinked|omitted|lacked)\b"
    r"|未(?:曾|能|有|予)?[\u3400-\u9fff]|没有|缺少|缺失|无法", re.I)
FACT_BREAK = re.compile(r"(?:[.;。；，,]\s*|\s+\b(?:and|but|while|whereas)\b\s+|(?:而且|并且|也(?=未|没有)))", re.I)
RECORD_ACTION = (r"(?:record|measur|defin|report|collect|monitor|archiv|link|"
                 r"track|specif|follow|publish|document|assess|store)\w*")
DISTINCT_ACTIONS = re.compile(rf"\b({RECORD_ACTION})\s+[^.;,]{{2,85}}?\s+(?:and|nor|or)\s+"
                              rf"(?:did\s+not\s+)?({RECORD_ACTION})\s+\w", re.I)


def independent_absences(text):
    for sentence in re.split(r"(?<=[.!?。！？])\s*", text):
        # Two requirements may jointly define a single exclusion or endpoint.
        if re.search(r"\b(?:requires?|defined as|joint criteri(?:on|a) of|unless|if|when)\b|仅当|只有|定义为|须同时|需同时", sentence, re.I):
            continue
        parts = [part for part in FACT_BREAK.split(sentence) if part.strip()]
        if sum(bool(NEGATIVE_FACT.search(part)) for part in parts) >= 2:
            return True
        if NEGATIVE_FACT.search(sentence) and DISTINCT_ACTIONS.search(sentence):
            return True
    sentences = [p for p in re.split(r"[。！？]|(?<=[.!?])\s+(?=[A-Z])", text) if p.strip()]
    return sum(bool(NEGATIVE_FACT.search(p)) for p in sentences) >= 2


def load(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    if isinstance(data, list):
        return {"assertions": data, "relations": [], "unresolved": []}
    if "nanopub" in data:
        np_ = data["nanopub"]
        return {"assertions": np_.get("assertions", []), "relations": np_.get("relations", []),
                "unresolved": np_.get("unresolved", []), "quality": np_.get("quality"),
                "ocr_pages": [p for source in data.get("sources", []) for p in source.get("ocr_pages", [])],
                "text_hashes": [s["text_sha256"] for s in data.get("sources", []) if s.get("text_sha256")]}
    return {"assertions": data.get("assertions", []), "relations": data.get("relations", []),
            "unresolved": data.get("unresolved", []), "quality": data.get("quality")}


def page_offsets(text):
    """Return [(page_no, char_start)], including a sentinel for the end."""
    offs = [(int(m.group(1)), m.start()) for m in MARK_RE.finditer(text)]
    offs.append((None, len(text)))
    return offs


def page_para_sent(text, pos, offsets=None):
    page, start_of_page = 1, 0
    if offsets is None:
        offsets = page_offsets(text)
    for p, start in offsets:
        if p is None or start > pos:
            break
        page, start_of_page = p, start
    segment = MARK_RE.sub("", text[start_of_page:pos], count=1).lstrip("\n")
    paragraphs = re.split(r"\n\s*\n", segment)
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\"'])|(?<=[。！？])\s*(?=\S)",
                         paragraphs[-1] + text[pos:pos + 1])
    return page, len(paragraphs), len(sentences)


def bound_quote(text, evidence, offsets=None):
    if normalized_quote(evidence) is None:
        return False
    if "fragments" in evidence:
        fragments = evidence["fragments"]
        if (not isinstance(fragments, list) or len(fragments) < 2
                or not str(evidence.get("continuation_note") or "").strip()
                or any(not isinstance(f, dict) or "fragments" in f or not bound_quote(text, f, offsets) for f in fragments)):
            return False
        if evidence.get("quote") != fragments[0]["quote"] or evidence.get("locator") != fragments[0]["locator"]:
            return False
        return all(a["locator"]["char_offset"][1] <= b["locator"]["char_offset"][0]
                   for a, b in zip(fragments, fragments[1:]))
    locator = evidence.get("locator") or {}
    span = locator.get("char_offset")
    if not (isinstance(span, list) and len(span) == 2 and all(type(n) is int for n in span)):
        return False
    start, end = span
    if not 0 <= start < end <= len(text) or text[start:end] != evidence.get("quote") or MARK_RE.search(text, start, end):
        return False
    actual = page_para_sent(text, start, offsets)
    return all(locator.get(key) in (None, value)
               for key, value in zip(("page", "paragraph", "sentence"), actual))


def unsupported_inferences(assertions, text):
    """Resolve the dependency graph from verified direct evidence."""
    pending = {a.get("id"): a for a in assertions if (a.get("evidence") or {}).get("relation") == "inferred"}
    if not pending:
        return set()
    grounded = {a.get("id") for a in assertions
                if (a.get("evidence") or {}).get("relation") == "direct"
                and a["evidence"].get("quote_verbatim") is True
                and bound_quote(text, a["evidence"])
                and not claim_differences(a, text)}
    while pending:
        ready = []
        for aid, assertion in pending.items():
            chain = assertion.get("inference_chain") or []
            if chain and all(isinstance(step, dict) and isinstance(step.get("from"), list)
                             and step["from"] and all(isinstance(ref, str) and ref in grounded for ref in step["from"])
                             and isinstance(step.get("rationale"), str) and step["rationale"].strip()
                             for step in chain) and bound_quote(text, assertion["evidence"]):
                ready.append(aid)
        if not ready:
            break
        for aid in ready:
            grounded.add(aid)
            del pending[aid]
    return set(pending)


def evidence_pages(record):
    locators = [(record.get("evidence") or {}).get("locator") or {},
                record.get("controlling_quote_locator") or {}]
    locators.extend((item.get("locator") or {}) for item in record.get("supporting_evidence") or [])
    ev = record.get("evidence") or {}
    locators.extend(f.get("locator") or {} for f in ev.get("fragments") or [])
    binding = record.get("result_binding") or {}
    locators.extend((v.get("evidence") or {}).get("locator") or {}
                    for v in binding.get("arms", []) + ([binding["effect"]] if binding.get("effect") else []))
    return {loc["page"] for loc in locators if loc.get("page") is not None}


def word_count(s):
    return len(re.findall(r"\w+", s))


def check(name, passed, detail):
    return {"id": name, "passed": bool(passed), "detail": detail}


def pending_evidence(item):
    reason = item.get("reason")
    if item.get("review_required") or reason in {"quote_not_found", "unsupported_inference", "source_unavailable", "not_extracted"}:
        return True
    if reason in {"not_verified", "text_quality"}:
        return item.get("review_required") is not False or not str(item.get("detail") or "").strip()
    return reason == "supplement_unavailable" and not str(item.get("detail") or "").strip()


def validate(data, text):
    A = data.get("assertions", [])
    R = data.get("relations", [])
    U = data.get("unresolved", [])
    offsets = page_offsets(text)
    ids = [a.get("id") for a in A]
    idset = set(ids)
    results = []

    # Q1 unique ids
    all_ids = ids + [r.get("id") for r in R]
    dup = sorted({i for i in all_ids if all_ids.count(i) > 1}, key=str)
    results.append(check("Q1_unique_ids", not dup and all(all_ids), f"{len(ids)} claims, {len(R)} relations" + (f", duplicates: {dup}" if dup else "")))
    results.append(check("Q19_extraction_outcome", bool(A or U),
                         "documented reading outcome" if A or U else "no claims or explanation for the empty extraction"))

    # Q2 atomic text
    bad = []
    for a in A:
        t = str(a.get("text") or "")
        atomic_text = re.sub(r";\s*p\s*[=<>]\s*[0-9.·]+", "", t, flags=re.I)
        if independent_counts(a, text):
            reason = "cite each setting's count with its own ID and cell"
        elif independent_absences(atomic_text):
            reason = "give independently verifiable omissions separate IDs, or keep only the needed fact"
        elif (COORD_RE.search(re.sub(r"\b(between\s+[^,.;]{1,60}?)\s+and\s+", r"\1 / ", atomic_text, flags=re.I))
              or RANK_ASIDE.search(atomic_text) or "; " in atomic_text):
            reason = "separate propositions that can differ in truth"
        else:
            continue
        bad.append(f"{a.get('id')}: {reason}")
    results.append(check("Q2_atomic", not bad, f"{len(bad)} possible compound claims" +
                         (": " + " | ".join(bad[:10]) if bad else "")))

    claim_map = {a.get("id"): a for a in A if a.get("id")}
    paired = prepare_paired_context(claim_map, text)
    paired_issues = []
    passages = [(a.get("id"), a.get("id"), a.get("text")) for a in A]
    passages.extend((f"unresolved[{index}]", u.get("evidence_id"), u.get("detail")) for index, u in enumerate(U))
    for label, ref, passage in passages:
        if isinstance(passage, str):
            cited = f"{passage} [{ref}]" if ref else passage
            paired_issues.extend(f"{label}: {issue}" for issue in
                                 paired_scope_issues(cited, claim_map, text, context=paired))
    results.append(check("Q23_paired_margins", not paired_issues,
                         " | ".join(dict.fromkeys(paired_issues)) or "no conflicting paired-margin claims found"))

    # Q3 quote found + Q4 offset matches + Q5 minimal + Q6 no ellipsis
    nf, off_bad, long_q, ell, blob_words = [], [], [], [], []
    for a in A:
        ev = a.get("evidence") or {}
        q = evidence_text(ev)
        rel = ev.get("relation")
        if rel == "not_reported":
            continue
        if not q:
            nf.append(a.get("id"))
            continue
        if "..." in q or "[...]" in q or "…" in q:
            ell.append(a.get("id"))
        wc = word_count(q)
        blob_words.append(wc)
        if wc > 60 and q.count(".") > 1:
            long_q.append(a.get("id"))
        if any(f.get("quote") not in text for f in ev.get("fragments", [ev])):
            nf.append(a.get("id"))
        elif not bound_quote(text, ev, offsets) or ev.get("quote_verbatim") is not True:
            off_bad.append(a.get("id"))
        extras = list(a.get("supporting_evidence") or [])
        binding = a.get("result_binding") or {}
        extras.extend(v.get("evidence") or {} for v in binding.get("arms", []))
        if binding.get("effect"):
            extras.append(binding["effect"].get("evidence") or {})
        if a.get("controlling_quote"):
            locator = a.get("controlling_quote_locator") or {"char_offset": a.get("controlling_quote_offset")}
            extras.append({"quote": a["controlling_quote"], "locator": locator})
        if any(not bound_quote(text, extra, offsets) for extra in extras):
            off_bad.append(f"{a.get('id')} supplemental evidence")
    results.append(check("Q3_quote_found", not nf, f"{len(nf)} quotes not in source" + (f": {nf[:10]}" if nf else "")))
    # relation quotes must also exist in the source (Q3b)
    nf_r = []
    for r in R:
        ev = r.get("evidence") or {}
        q = evidence_text(ev)
        if any(mark in q for mark in ("...", "[...]", "…")):
            ell.append(r.get("id"))
        if word_count(q) > 60 and q.count(".") > 1:
            long_q.append(r.get("id"))
        if q and any(f.get("quote") not in text for f in ev.get("fragments", [ev])):
            nf_r.append(r.get("id"))
        elif q and not bound_quote(text, ev, offsets):
            off_bad.append(r.get("id"))
    results.append(check("Q3b_relation_quote_found", not nf_r, f"{len(nf_r)} relation quotes not in source" + (f": {nf_r}" if nf_r else "")))
    results.append(check("Q4_offset_matches", not off_bad, f"{len(off_bad)} offsets wrong/missing" + (f": {off_bad[:10]}" if off_bad else "")))
    results.append(check("Q5_minimal", not long_q, f"{len(long_q)} quotes > 60 words" + (f": {long_q[:10]}" if long_q else "")))
    results.append(check("Q6_no_ellipsis", not ell, f"{len(ell)} quotes contain ellipsis" + (f": {ell[:10]}" if ell else "")))

    # Q7 relation targets
    bad_r = [r.get("id") for r in R if r.get("subject") not in idset or r.get("object") not in idset]
    results.append(check("Q7_relation_target", not bad_r, f"{len(R)} relations" + (f", bad: {bad_r}" if bad_r else "")))

    # Q8 direct claims: subject/object words appear in quote
    bad8 = []
    for a in A:
        ev = a.get("evidence") or {}
        if ev.get("relation") != "direct":
            continue
        support = claim_support(a)
        q = (table_context(ev.get("quote") or "", ev, text, support)
             or compact(normalized_quote(ev) or evidence_text(ev))).lower()
        q += " " + compact(a.get("controlling_quote") or "").lower()
        q += " " + " ".join(compact(evidence_text(e)).lower() for e in support)
        visual = a.get("formula_evidence") or {}
        spo = [a.get("subject", ""), a.get("object", "")]
        missing = [w for w, context in zip(spo, (q, q + " " + str(visual.get("transcription") or "")))
                   if w and not _words_in(w, context)]
        if missing:
            bad8.append(a.get("id"))
    results.append(check("Q8_direct_has_spo", not bad8, f"{len(bad8)} direct claims lack S/O words in quote" + (f": {bad8[:10]}" if bad8 else "")))

    # Q9 inferred chain
    bad9 = sorted(unsupported_inferences(A, text), key=str)
    results.append(check("Q9_inferred_chain", not bad9, f"{len(bad9)} inferences lack a chain to verified direct evidence" + (f": {bad9[:10]}" if bad9 else "")))

    # Q10 not_reported listed
    nr = {a.get("id") for a in A if (a.get("evidence") or {}).get("relation") == "not_reported"}
    listed = {u.get("assertion_id") or u.get("item") for u in U}
    miss = sorted(nr - listed)
    results.append(check("Q10_not_reported_listed", not miss, f"{len(nr)} not_reported, {len(miss)} unlisted" + (f": {miss[:10]}" if miss else "")))

    # Q11 no blob
    avg = (sum(blob_words) / len(blob_words)) if blob_words else 0
    results.append(check("Q11_no_blob", avg < 45, f"avg quote {avg:.1f} words over {len(blob_words)} quotes"))

    # Q12 confidence rule
    bad12 = []
    for a in A:
        ev = a.get("evidence") or {}
        rel, ver, hedge, conf = ev.get("relation"), ev.get("quote_verbatim"), a.get("hedge"), a.get("confidence")
        if conf not in CONFIDENCE:
            bad12.append(a.get("id"))
        elif conf == "high" and not (rel == "direct" and ver and not hedge):
            bad12.append(a.get("id"))
        elif conf == "medium" and rel == "not_reported":
            bad12.append(a.get("id"))
        elif conf == "low" and rel == "direct" and ver and not hedge and a.get("inference_chain") is None:
            # low is allowed for conflicts; only flag when nothing explains it
            if not a.get("confidence_reason"):
                bad12.append(a.get("id"))
    results.append(check("Q12_confidence_rule", not bad12, f"{len(bad12)} confidence inconsistent" + (f": {bad12[:10]}" if bad12 else "")))

    differences = [f"{a.get('id')}: {'; '.join(issues)}" for a in A
                   if (a.get("evidence") or {}).get("relation") == "direct"
                   if (issues := claim_differences(a, text))]
    results.append(check("Q13_qualifiers_kept", not differences,
                         " | ".join(differences) or "no numeric, qualifier, negation or hedge mismatches detected"))

    # enum checks (not numbered in SKILL, but enforced by the schema)
    enum_bad = []
    for a in A:
        if a.get("claim_type") not in CLAIM_TYPES:
            enum_bad.append(f"{a.get('id')}:claim_type")
        if (a.get("evidence") or {}).get("relation") not in EVIDENCE_RELATIONS:
            enum_bad.append(f"{a.get('id')}:relation")
        if a.get("narrative_role") and a.get("narrative_role") not in NARRATIVE_ROLES:
            enum_bad.append(f"{a.get('id')}:narrative_role")
    for r in R:
        if r.get("predicate") not in RELATION_TYPES:
            enum_bad.append(f"{r.get('id')}:predicate")
    for u in U:
        if u.get("reason") not in UNRESOLVED_REASONS:
            enum_bad.append(f"unresolved:{u.get('reason')}")
    results.append(check("Q14_enums", not enum_bad, f"{len(enum_bad)} bad enum values" + (f": {enum_bad[:10]}" if enum_bad else "")))

    # relation evidence present
    bad_r_ev = [r.get("id") for r in R if not ((r.get("evidence") or {}).get("quote"))]
    results.append(check("Q15_relation_evidence", not bad_r_ev, f"{len(bad_r_ev)} relations without evidence" + (f": {bad_r_ev[:10]}" if bad_r_ev else "")))

    pending = [u for u in U if pending_evidence(u)]
    results.append(check("Q17_pending_evidence", not pending,
                         " | ".join(str(u.get("detail") or u["item"]) for u in pending)
                         or "no pending evidence issues"))

    ocr_pages = set(data.get("ocr_pages", []))
    if ocr_pages:
        overconfident = [record.get("id") for record in A + R
                         if record.get("confidence") == "high" and evidence_pages(record) & ocr_pages]
        results.append(check("Q20_ocr_confidence", not overconfident,
                             f"OCR evidence requires medium or low confidence: {overconfident}"
                             if overconfident else "confidence capped for OCR evidence"))

    if data.get("text_hashes"):
        import hashlib
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        results.append(check("Q21_source_snapshot", all(value == digest for value in data["text_hashes"]),
                             "extracted text snapshot hash verified"))

    stats = {
        "n_assertions": len(A),
        "n_relations": len(R),
        "n_direct": sum(1 for a in A if (a.get("evidence") or {}).get("relation") == "direct"),
        "n_inferred": sum(1 for a in A if (a.get("evidence") or {}).get("relation") == "inferred"),
        "n_not_reported": sum(1 for a in A if (a.get("evidence") or {}).get("relation") == "not_reported"),
        "n_unique_quotes": len({(a.get("evidence") or {}).get("quote") for a in A}),
        "avg_quote_words": round(avg, 1),
        "unresolved_summary": _count_by(U, "reason"),
    }
    return results, stats


def resolve_schema(spec, root):
    seen = set()
    while isinstance(spec, dict) and "$ref" in spec:
        reference = spec["$ref"]
        try:
            if reference in seen or not reference.startswith("#/"):
                raise ValueError
            seen.add(reference)
            spec = root
            for key in reference[2:].split("/"):
                spec = spec[key.replace("~1", "/").replace("~0", "~")]
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ValueError(f"unsupported or unresolved schema reference {reference!r}") from None
    return spec


def schema_errors(data, schema, root=None):
    """Minimal draft-07 validator (type/enum/const/pattern/required/items/minItems/$ref).
    No dependency on jsonschema; enough for schemas/nanopub.schema.json."""
    errors = []
    root = schema if root is None else root

    def check(node, sch, path):
        try:
            sch = resolve_schema(sch, root)
        except ValueError as exc:
            errors.append(f"{path}: {exc}")
            return
        if sch is False:
            errors.append(f"{path}: value prohibited by schema")
        if not isinstance(sch, dict):
            return
        t = sch.get("type")
        if t:
            types = t if isinstance(t, list) else [t]
            def ok(ty):
                if ty == "null": return node is None
                if ty == "string": return isinstance(node, str)
                if ty == "integer": return isinstance(node, int) and not isinstance(node, bool)
                if ty == "number": return isinstance(node, (int, float)) and not isinstance(node, bool)
                if ty == "boolean": return isinstance(node, bool)
                if ty == "array": return isinstance(node, list)
                if ty == "object": return isinstance(node, dict)
                return False
            if not any(ok(ty) for ty in types):
                errors.append(f"{path}: expected {t}, got {type(node).__name__}")
                return
        if "enum" in sch and node not in sch["enum"]:
            errors.append(f"{path}: {node!r} not in enum, expected one of {sch['enum']}")
        if "const" in sch and node != sch["const"]:
            errors.append(f"{path}: {node!r} != {sch['const']!r}")
        if "pattern" in sch and isinstance(node, str) and not re.search(sch["pattern"], node):
            errors.append(f"{path}: {node!r} fails {sch['pattern']}")
        if isinstance(node, str) and len(node) < sch.get("minLength", 0):
            errors.append(f"{path}: shorter than {sch['minLength']}")
        if isinstance(node, list):
            if "minItems" in sch and len(node) < sch["minItems"]:
                errors.append(f"{path}: fewer than {sch['minItems']} items")
            if len(node) > sch.get("maxItems", len(node)):
                errors.append(f"{path}: more than {sch['maxItems']} items")
            if "items" in sch:
                for i, x in enumerate(node):
                    check(x, sch["items"], f"{path}[{i}]")
        if isinstance(node, dict):
            for r in sch.get("required", []):
                if r not in node:
                    errors.append(f"{path}: missing required {r!r}")
            for k, v in node.items():
                if k in sch.get("properties", {}):
                    check(v, sch["properties"][k], f"{path}.{k}")

    check(data, schema, "$")
    return errors


def contract_fields(case):
    """Read required fields from a list, field map or object schema."""
    contract = case.get("output_contract") or case.get("outputContract") or []
    if isinstance(contract, list):
        fields, required = contract, []
    else:
        meta = {"type", "title", "description", "required", "properties", "artifacts", "$schema",
                "$defs", "definitions", "$id", "additionalProperties"}
        properties = contract.get("properties") or {}
        fields = contract.get("fields", {key: value for key, value in contract.items() if key not in meta})
        required = contract.get("required", list(properties))
    specs = {}
    if isinstance(contract, dict):
        specs.update((name, properties.get(name, {})) for name in required)
    if isinstance(fields, dict):
        specs.update((name, spec) for name, spec in fields.items()
                     if not isinstance(spec, dict) or spec.get("required") is not False)
    else:
        for entry in fields:
            if isinstance(entry, str):
                specs.setdefault(entry, {})
            elif isinstance(entry, dict) and entry.get("name") and entry.get("required") is not False:
                specs[entry["name"]] = entry
    return specs


def answer_references(value):
    if isinstance(value, str):
        groups = re.findall(r"\[\s*(A\d+(?:\s*[,，;；]\s*A\d+)*)\s*\]", value)
        for group in groups:
            yield from re.findall(r"A\d+", group)
    elif isinstance(value, list):
        for item in value:
            yield from answer_references(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {"claim_ids", "assertion_ids"} and isinstance(item, list):
                yield from (v for v in item if isinstance(v, str))
            else:
                yield from answer_references(item)


CITATION = re.compile(r"\[\s*A\d+(?:\s*[,，;；]\s*A\d+)*\s*\]")
CLAIM_REFERENCE = re.compile(r"(?<![A-Za-z0-9_])A\d+(?![A-Za-z0-9_])")
ANSWER_SENTENCE = re.compile(r"[。！？；;]|(?<=[.!?])\s+(?=[A-Z])")
LOWER = r"(?:\b(?:over|more than|greater than|at least|above|exceed(?:s|ed|ing)?)\s+|[>≥]\s*=?\s*|(?:超过|超出|大于|至少|不低于)\s*)"
APPROX = r"(?:\b(?:about|around|roughly|approximately|nearly|circa)\s+|[≈~]\s*|(?:大约|约为|约|接近)\s*)"
LOWER_VALUE = re.compile(rf"{LOWER}(?P<number>{DECIMAL})(?![\d.])", re.I)
LOWER_SUFFIX = re.compile(rf"(?P<number>{DECIMAL})\s*(?:[a-zA-Zµμ%]+\s*)?以上")
APPROX_VALUE = re.compile(rf"{APPROX}(?P<number>{DECIMAL})(?![\d.])", re.I)
FOLD_WORDS = {"double": "2", "twice": "2", "two": "2", "triple": "3", "thrice": "3", "three": "3",
              "一": "1", "两": "2", "二": "2", "三": "3", "四": "4", "五": "5", "六": "6",
              "七": "7", "八": "8", "九": "9", "十": "10"}
FOLD = re.compile(
    rf"(?P<lower>{LOWER})?(?P<approx>{APPROX})?(?:\b(?:a\s+)?factor\s+of\s+(?P<factor>{DECIMAL})|"
    rf"(?P<value>{DECIMAL}|\btwo|\bthree|[一两二三四五六七八九十])\s*"
    r"(?:[-–]?\s*fold\b|times\s+(?:as|the|that|higher|lower|greater|less|larger|smaller)\b|[×倍]|x\b)"
    r"|\b(?P<word>twice|thrice|double|triple)\b(?(approx)|\s+(?:as|the|that|higher|lower|greater|less|larger|smaller)\b))",
    re.I)
CERTAIN_NO_EFFECT = re.compile(
    r"(?:不受|不会(?:受到|受|影响)|不影响|没有(?:任何)?影响|无影响|"
    r"\b(?:unaffected|(?:does|did|will) not affect|was not affected)\b)", re.I)
LOW_LIKELIHOOD = re.compile(r"不太可能|不大可能|可能性(?:较|很)?(?:低|小)|不易受|难以受到|unlikely", re.I)
LABEL_REFERENCE = re.compile(
    r"(?P<scope>(?:\b(?:Supplementary|Extended\s+Data)\s+|补充|扩展数据)?)"
    r"(?P<kind>\b(?:fig(?:ure)?\.?|table)|(?<![子热意])图|(?<![列时仪])表)\s*"
    r"(?P<id>S?\d+)(?!\d|\.\d)", re.I)


def reference_key(match):
    scope = re.sub(r"\s+", " ", match["scope"].strip().lower())
    number = match["id"].upper()
    if number.startswith("S") or scope in {"supplementary", "补充"}:
        scope, number = "supplementary", number.removeprefix("S")
    elif scope == "扩展数据":
        scope = "extended data"
    kind = "figure" if match["kind"].lower().startswith("fig") or match["kind"] == "图" else "table"
    return scope, kind, number


def located_references(evidence, source_text):
    """Use a stated locator label only if it appears on the anchored physical page."""
    if not source_text or not bound_quote(source_text, evidence):
        return set()
    found = set()
    for span in evidence.get("fragments", [evidence]):
        loc = span.get("locator") or {}
        figure = loc.get("figure")
        table = (loc.get("table") or {}).get("id")
        labels = [figure, table]
        if isinstance(figure, str) and re.fullmatch(r"S?\d+[A-Za-z]?", figure):
            labels[0] = "Figure " + figure
        declared = {reference_key(m) for value in labels if isinstance(value, str)
                    for m in LABEL_REFERENCE.finditer(value)}
        if declared:
            start = loc["char_offset"][0]
            offsets = page_offsets(source_text)
            before = max((p for _, p in offsets if p <= start), default=0)
            after = min((p for _, p in offsets if p > start), default=len(source_text))
            page_refs = {reference_key(m) for m in LABEL_REFERENCE.finditer(source_text[before:after])}
            found.update(declared & page_refs)
    return found


def point_ratios(text):
    for match in FOLD.finditer(text):
        if not match["lower"] and not text[match.end():].lstrip().startswith("以上"):
            value = (match["value"] or match["word"] or match["factor"]).lower()
            yield FOLD_WORDS.get(value, value)


def lower_values(text):
    return {m["number"] for pattern in (LOWER_VALUE, LOWER_SUFFIX) for m in pattern.finditer(text)}


def bound_precision_issues(response, cited_sources):
    """Flag overt point estimates in the presence of one-sided evidence."""
    source = " ".join(quote for _, excerpts in cited_sources for quote in excerpts)
    bounds = lower_values(source)
    if not bounds:
        return []
    issues = []
    # Only a bound carried by a cited result can limit its ratio. A bound on a
    # sampling condition in the quote does not constrain the result's value.
    result_bounds = {value for obj, excerpts in cited_sources
                     for value in lower_values(str(obj)) & lower_values(" ".join(excerpts))}
    if (result_bounds & lower_values(response)) and set(point_ratios(response)) - set(point_ratios(source)):
        issues.append("answer states a point ratio absent from cited evidence with a lower bound")
    explicit_values = numeric_tokens(LOWER_SUFFIX.sub(" ", LOWER_VALUE.sub(" ", source)))
    approx_values = {m["number"] for m in APPROX_VALUE.finditer(response)}
    if (approx_values & bounds) - explicit_values:
        issues.append("answer turns a cited lower bound into an approximate value")
    return issues


def answer_count_windows(passage, refs, assertions, source_text):
    """Check an explicit fraction and deadline stated together in a clause."""
    windows = {}
    for ref in sorted(refs & assertions.keys()):
        pairs, window = count_deadlines(assertions[ref], source_text, allow_contextual_target=True)
        for count, total in pairs:
            if 0 <= count <= total and total:
                for ratio in {Fraction(count, total), Fraction(total - count, total)}:
                    windows.setdefault(ratio, set()).add(window)
    for clause in re.split(r"[,，;；。！？\n]|(?<=[.!?])\s+|\b(?:but|whereas|while)\b|而(?=\S)", CITATION.sub("", passage)):
        declared = deadlines(clause)
        if len(declared) != 1:
            continue
        for count, total in event_counts(clause):
            expected = windows.get(Fraction(count, total), set()) if total else set()
            if len(expected) == 1 and declared != expected:
                yield f"answer ties {count}/{total} to a deadline different from the cited group count"


def brief_scope_check(brief, assertions, source_text):
    claims = {claim["id"]: claim for claim in assertions}
    paired = prepare_paired_context(claims, source_text)
    issues = []
    for number, line in enumerate(brief.splitlines(), 1):
        refs = set(CLAIM_REFERENCE.findall(line))
        problems = list(answer_count_windows(line, refs, claims, source_text))
        problems.extend(paired_scope_issues(line, claims, source_text, context=paired))
        issues.extend(f"line {number}: {issue}" for issue in problems)
    return check("Q22_brief_scope", not issues, " | ".join(issues) or "no count, deadline or paired-margin conflicts found")


def answer_fidelity(response, refs, assertions, source_text=None, notes=None, paired=()):
    """Compare recognised dates, quantities and explicit certainty shifts with cited evidence."""
    evidence, located, source_by_claim = [], set(), {}
    for ref in sorted(refs & assertions.keys()):
        claim = assertions[ref]
        ev = claim.get("evidence") or {}
        support = claim_support(claim)
        located.update(located_references(ev, source_text))
        quote = normalized_quote(ev) or evidence_text(ev)
        cell = table_context(quote, ev, source_text, support) if source_text is not None else None
        source_by_claim[ref] = [quote if cell is None else cell, claim.get("controlling_quote") or "",
                                *((normalized_quote(e) or evidence_text(e)) for e in support),
                                (claim.get("formula_evidence") or {}).get("transcription", "")]
        evidence.extend([claim.get("text", ""), json.dumps(claim.get("qualifiers"), ensure_ascii=False),
                         *source_by_claim[ref]])
    source = " ".join(evidence)
    # Exempt only the calculated occurrence. The same numeral elsewhere in
    # the answer must still have evidence, including when it has another unit.
    spans = paired_derived_spans(response, assertions, source_text, context=paired)
    checked_response = response
    for start, end, _ in sorted(spans, reverse=True):
        checked_response = checked_response[:start] + " " * (end - start) + checked_response[end:]
    answer = CITATION.sub("", checked_response)
    known_refs = located | {reference_key(m) for m in LABEL_REFERENCE.finditer(source)}
    unknown_refs = {reference_key(m) for m in LABEL_REFERENCE.finditer(answer)} - known_refs
    answer_dates, answer_body = date_mentions(LABEL_REFERENCE.sub(" ", answer))
    source_dates, source_body = date_mentions(LABEL_REFERENCE.sub(" ", source))
    source_months = {(year, month, 0) for year, month, _ in source_dates}
    missing_dates = answer_dates - source_dates - source_months
    issues = []
    if unknown_refs:
        issues.append(f"answer references figures or tables absent from cited evidence: {sorted(unknown_refs)}")
    if missing_dates:
        issues.append(f"answer has dates absent from cited claims: {sorted(missing_dates)}")
    source_numbers = numeric_tokens(source_body)
    source_numbers.update(str(year) for year, _, _ in source_dates)
    source_windows = deadlines(source_body)
    for label, window in deadline_mentions(answer_body):
        if window in source_windows:
            source_numbers.update(numeric_tokens(label))
    unsupported = numeric_tokens(answer_body) - source_numbers
    if unsupported:
        issues.append(f"answer has numbers absent from cited claims: {sorted(unsupported)}")
    # Restrict the bilingual unit check to explicit unit words shared by both forms.
    units = {"μas", "mm", "mpc", "ghz", "day", "mg", "mg/kg", "%"}
    source_pairs = measurements_in(source_body)
    checked = {pair for pair in measurements_in(answer_body) if pair[1] in units}
    mismatched_units = {pair for pair in checked - source_pairs
                        if any(value == pair[0] and unit != pair[1] for value, unit in source_pairs)}
    if mismatched_units:
        issues.append(f"answer unit differs from cited claims: {sorted(mismatched_units)}")

    for sentence in ANSWER_SENTENCE.split(response):
        local = set(answer_references(sentence)) or (refs if not CITATION.search(response) else set())
        for ref in sorted(local & assertions.keys()):
            claim = assertions[ref]
            raw = normalized_quote(claim.get("evidence") or {}) or ""
            hedge = hedge_kinds(claim.get("text") or "") | hedge_kinds(raw)
            if ("unlikely" in hedge and CERTAIN_NO_EFFECT.search(sentence)
                    and not LOW_LIKELIHOOD.search(sentence)):
                issues.append(f"answer overstates certainty of {ref}: preserve unlikely")
    for passage in (response, notes):
        if isinstance(passage, str):
            for sentence in ANSWER_SENTENCE.split(passage):
                local = set(answer_references(sentence)) or refs
                localized = [(assertions[ref].get("object"), source_by_claim[ref])
                             for ref in sorted(local & source_by_claim.keys())]
                issues.extend(bound_precision_issues(CITATION.sub("", sentence), localized))
                if source_text is not None:
                    issues.extend(answer_count_windows(sentence, local, assertions, source_text))
    return list(dict.fromkeys(issues))


def question_source_issue(case):
    if case.get("question_text_source") == "reconstructed":
        return "the supplied questions must be restored before certifying this case"
    return None


def contract_check(result, case, source_text=None):
    types = {"string", "array", "object", "number", "integer", "boolean", "null"}
    issues = []
    if issue := question_source_issue(case):
        issues.append(issue)
    root = case.get("output_contract") or case.get("outputContract") or {}
    for name, spec in contract_fields(case).items():
        value = result.get(name)
        if isinstance(spec, str):
            spec = {"type": spec} if spec in types else {}
        spec = dict(spec or {}) if isinstance(spec, dict) else {}
        if isinstance(spec.get("required"), bool):
            del spec["required"]
        try:
            resolved = resolve_schema(spec, root)
        except ValueError as exc:
            issues.append(f"{name}: {exc}")
            continue
        declared_type = resolved.get("type") if isinstance(resolved, dict) else None
        allows_null = declared_type == "null" or isinstance(declared_type, list) and "null" in declared_type
        if name not in result or value is None and not allows_null or isinstance(value, str) and not value.strip():
            issues.append(f"{name}: missing or empty")
        elif spec:
            for error in schema_errors(value, spec, root=root):
                issues.append(name + error[1:])
    ids = {a.get("id") for a in result.get("nanopub", {}).get("assertions", [])}
    for field in ("answer", "answers", "result"):
        unknown = sorted(set(answer_references(result.get(field))) - ids)
        if unknown:
            issues.append(f"{field} cites unavailable claims: {', '.join(unknown)}")
    assertions = {a["id"]: a for a in result.get("nanopub", {}).get("assertions", [])}
    paired = prepare_paired_context(assertions, source_text) if source_text else ()
    answers = result.get("answer", result.get("answers"))
    entries = answers if isinstance(answers, list) else [answers]
    for entry in entries:
        if isinstance(entry, dict):
            response = entry.get("response", entry.get("answer", ""))
            refs = set(answer_references(entry))
        elif isinstance(entry, str):
            response, refs = entry, set(answer_references(entry))
        else:
            continue
        notes = entry.get("notes") if isinstance(entry, dict) else None
        for passage in (response, notes):
            if isinstance(passage, str):
                issues.extend(paired_scope_issues(passage, assertions, source_text, context=paired))
        if refs:
            issues.extend(answer_fidelity(response, refs, assertions, source_text, notes=notes, paired=paired))
    questions = case.get("questions", [])
    expected = [q if isinstance(q, str) else q.get("id", q.get("question_id"))
                for q in questions if isinstance(q, (str, dict))]
    if expected and isinstance(answers, list):
        actual = [e.get("question_id") for e in answers if isinstance(e, dict)]
        if len(actual) != len(set(actual)) or set(actual) != set(expected):
            issues.append(f"question coverage mismatch: expected {expected}, got {actual}")
    return check("Q18_output_contract", not issues, " | ".join(issues) or "required fields filled")


def schema_check(result, path=SCHEMA):
    try:
        with open(path, encoding="utf-8-sig") as f:
            errors = schema_errors(result, json.load(f))
        return check("Q16_json_schema", not errors, f"{len(errors)} schema errors" +
                     (f": {errors[:3]}" if errors else ""))
    except (OSError, ValueError, KeyError) as exc:
        return check("Q16_json_schema", False, f"schema check failed to run: {exc}")


def _count_by(items, key):
    out = {}
    for it in items:
        k = it.get(key)
        out[k] = out.get(k, 0) + 1
    return out


COMPOUND_TERMS = re.compile(
    r"\b(?:[a-z]{2,6}(?:[-–]\d+[a-z]*)?\s*\+\s*)+[a-z]{2,6}(?:[-–]\d+[a-z]*)?\b")
HYPHENATED_ID = re.compile(r"\b[a-z]+\d*(?:\s*[-–]\s*\d+[a-z]*)+\b")


def _words_in(phrase, text):
    """Match compound identifiers intact and stem other content words."""
    phrase, text = (compact(s).lower() for s in (phrase, text))
    for pattern in (COMPOUND_TERMS, HYPHENATED_ID):
        needed, present = ({re.sub(r"\s+", "", match.replace("–", "-"))
                            for match in pattern.findall(s)} for s in (phrase, text))
        if needed - present:
            return False
    grammar = {"the", "and", "for", "with", "from", "was", "were", "are", "has", "had"}
    residual = HYPHENATED_ID.sub(" ", COMPOUND_TERMS.sub(" ", phrase))
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9-]+", residual)
             if len(w) > 2 and w.lower() not in grammar]
    if not words:
        return True
    tl = re.sub(r"(?<=[a-z])-(?=[a-z])", "", compact(text).lower())
    for w in words:
        wl = w.lower().replace("-", "")
        stem = wl[: max(4, len(wl) - 3)]
        if wl not in tl and stem not in tl:
            return False
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path")
    ap.add_argument("--text", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="write check results json here")
    ap.add_argument("--schema", help="JSON schema file; when given, validates result.json against it (Q16)")
    ap.add_argument("--case", help="case descriptor for validating output_contract (Q18)")
    ap.add_argument("--brief", action="append", default=[], help="additional Markdown brief (a report.md beside result.json is checked automatically)")
    a = ap.parse_args()
    try:
        data = load(a.path)
        with open(a.text, "r", encoding="utf-8") as f:
            text = f.read()
        brief_paths = [Path(path).resolve() for path in a.brief]
        report = Path(a.path).resolve().with_name("report.md")
        if Path(a.path).name == "result.json" and report.is_file():
            brief_paths.append(report)
        briefs = [(path, path.read_text(encoding="utf-8-sig")) for path in dict.fromkeys(brief_paths)]
    except Exception as e:
        print(f"cannot read input: {e}", file=sys.stderr)
        return 2
    results, stats = validate(data, text)
    if a.schema or a.case:
        with open(a.path, "r", encoding="utf-8-sig") as f:
            full = json.load(f)
        results.append(schema_check(full, a.schema or SCHEMA))
        if a.case:
            with open(a.case, encoding="utf-8-sig") as f:
                results.append(contract_check(full, json.load(f), text))
    for path, brief in briefs:
        brief_check = brief_scope_check(brief, data["assertions"], text)
        brief_check["detail"] = f"{Path(path).name}: {brief_check['detail']}"
        results.append(brief_check)
    if a.json:
        print(json.dumps({"checks": results, "stats": stats}, indent=2))
    else:
        print(f"{'check':24s} {'result':6s} detail")
        for r in results:
            print(f"{r['id']:24s} {'PASS' if r['passed'] else 'FAIL':6s} {r['detail']}")
        print(f"\nclaims={stats['n_assertions']} relations={stats['n_relations']} "
              f"direct={stats['n_direct']} inferred={stats['n_inferred']} not_reported={stats['n_not_reported']} "
              f"unique_quotes={stats['n_unique_quotes']} avg_quote_words={stats['avg_quote_words']}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({"checks": results, "stats": stats}, f, ensure_ascii=False, indent=2)
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
