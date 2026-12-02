#!/usr/bin/env python3
"""np_build.py - locate quotes, finalise the result bundle, export TriG.

Subcommands:
    locate    --text T --quote Q            print {page, paragraph, sentence, char_offset}
    finalise  --assertions A.yaml --text T --out DIR --case case.json [--relations R.json]
                                            fill locators, validate, write result.json,
                                            assertions.json, assertions.md, report.md
    trig      --assertions assertions.json --doc doc.json --out nanopubs.trig
                                             W3C-Nanopub-shaped TriG

assertions.yaml is a "relaxed YAML" file: a JSON list also parses.
"""
import argparse
import datetime
import hashlib
from urllib.parse import quote as uri_quote, urlsplit
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import np_validate  # noqa: E402
from np_text import search_view, evidence_text
from np_validate import page_para_sent  # noqa: E402

MARK_RE = re.compile(r"^=== page (\d+) ===$", re.M)
SCHEMA_VER = "nanopub-skill/1.0"
SKILL_VERSION = "12"


# ----------------------------------------------------------------- parsing
def load_yaml_or_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = f.read()
    try:
        return json.loads(raw)
    except Exception:
        pass
    try:
        import yaml  # type: ignore
        return yaml.safe_load(raw)
    except Exception:
        pass
    return _mini_yaml(raw)


def _mini_yaml(raw):
    """Tiny YAML subset parser: a list of mappings.
    Supports flat keys, inline {..}/[..}, and one level of nested block lists:
        - id: A1
          inference_chain:
            - from: [A6]
              to: this
    Also accepts a top-level JSON array (handled by the caller)."""
    items, cur, sub_list, sub_item, indent = [], None, None, None, None
    for raw_line in raw.splitlines():
        if not raw_line.strip() or raw_line.strip().startswith("#"):
            continue
        ind = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        if line.startswith("- ") and ind == 0:
            cur, sub_list, sub_item = {}, None, None
            items.append(cur)
            line = line[2:].strip()
            m = re.match(r"^([A-Za-z_]\w*)\s*:\s*(.*)$", line)
            if m:
                cur[m.group(1)] = _val(m.group(2))
            continue
        if sub_list is not None and line.startswith("- ") and ind > (indent or 0):
            sub_item = {}
            sub_list.append(sub_item)
            m = re.match(r"^([A-Za-z_]\w*)\s*:\s*(.*)$", line[2:].strip())
            if m:
                sub_item[m.group(1)] = _val(m.group(2))
            continue
        m = re.match(r"^([A-Za-z_]\w*)\s*:\s*(.*)$", line)
        if not m or cur is None:
            continue
        k, v = m.group(1), m.group(2).strip()
        if ind > (indent or 0) and sub_item is not None:
            sub_item[k] = _val(v)
            continue
        if v == "":
            sub_list, indent = [], ind
            cur[k] = sub_list
            sub_item = None
        else:
            sub_list, sub_item, indent = None, None, ind
            cur[k] = _val(v)
    return items


def normalise_assertion(x):
    """Accept flat shorthand (quote / relation / locator at top level) and fold it into evidence."""
    ev = x.get("evidence")
    if not isinstance(ev, dict):
        ev = {}
    for k in ("quote", "relation", "quote_verbatim", "locator", "normalization_note", "normalization_edits"):
        if k in x and x[k] not in (None, "", {}):
            ev.setdefault(k, x.pop(k))
        elif k in x:
            x.pop(k)
    x["evidence"] = ev
    ev.setdefault("relation", "direct")
    ev.setdefault("quote_verbatim", ev.get("quote") is not None)
    ev.setdefault("locator", {})
    if x.get("qualifiers") in ({}, []):
        x["qualifiers"] = None
    x.setdefault("qualifiers", None)
    for k in ("hedge", "claimed_by"):
        x.setdefault(k, None)
    # Optional fields: present only when they carry a value (schema: no null for these).
    for k in ("controlling_quote", "controlling_quote_scope", "confidence_reason",
              "narrative_role", "inference_chain"):
        if k in x and x[k] in (None, "", []):
            del x[k]
    if x.get("supporting_evidence"):
        x["supporting_evidence"] = [s for s in x["supporting_evidence"] if s]
    else:
        x.pop("supporting_evidence", None)
    return x


def _split_top(s, sep=","):
    """Split s on sep at bracket depth 0, respecting quotes. Returns list of parts."""
    parts, depth, cur, q = [], 0, [], None
    for ch in s:
        if q:
            cur.append(ch)
            if ch == q:
                q = None
            continue
        if ch in "\"'":
            q = ch
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur)); cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return [p for p in (p.strip() for p in parts) if p]


def _val(v):
    v = v.strip()
    if v == "":
        return None
    if v.startswith("{") and v.endswith("}"):
        out = {}
        for part in _split_top(v[1:-1]):
            m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", part, re.S)
            if m:
                out[m.group(1)] = _val(m.group(2))
        return out
    if v.startswith("[") and v.endswith("]"):
        return [_val(p) for p in _split_top(v[1:-1])]
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    if v.lower() in ("null", "~"):
        return None
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        return int(v)
    except Exception:
        pass
    try:
        return float(v)
    except Exception:
        pass
    return v


# ----------------------------------------------------------------- locating
def locate(text, quote, hints=None):
    """Return every candidate and the candidates consistent with all supplied hints."""
    if not isinstance(quote, str) or not quote.strip():
        return [], []
    hints = hints or {}
    offsets = np_validate.page_offsets(text)
    candidates, matches = [], []
    seen, matched = set(), set()
    for joined in (False, True):
        view, mapping = search_view(text, joined)
        needle = search_view(quote.strip(), joined)[0]
        if not needle:
            continue
        pattern = re.escape(needle)
        if re.match(r"[A-Za-z0-9_]", needle):
            pattern = r"(?<![A-Za-z0-9_])" + pattern
        if re.search(r"[A-Za-z0-9_]$", needle):
            pattern += r"(?![A-Za-z0-9_])"
        for match in re.finditer(rf"(?=({pattern}))", view):
            left, right = match.span(1)
            start, end = mapping[left][0], mapping[right - 1][1]
            span = (start, end)
            if span in matched or MARK_RE.search(text, start, end):
                continue
            page, paragraph, sentence = page_para_sent(text, start, offsets)
            candidate = {"page": page, "paragraph": paragraph, "sentence": sentence,
                         "char_offset": [start, end]}
            if span not in seen:
                candidates.append(candidate)
                seen.add(span)
            if any(hints.get(key) not in (None, value) for key, value in candidate.items()):
                continue
            prefix = search_view(str(hints.get("prefix") or ""), joined)[0].strip()
            suffix = search_view(str(hints.get("suffix") or ""), joined)[0].strip()
            if prefix and not view[:left].rstrip().endswith(prefix):
                continue
            if suffix and not view[right:].lstrip().startswith(suffix):
                continue
            matches.append(candidate)
            matched.add(span)
    return candidates, matches


# ----------------------------------------------------------------- finalise
def load_case(path):
    if not path:
        return {}
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def bind_evidence(evidence, text, label, item, unresolved):
    if "fragments" in evidence:
        fragments = evidence["fragments"]
        valid = (isinstance(fragments, list) and len(fragments) >= 2
                 and bool(str(evidence.get("continuation_note") or "").strip())
                 and all(isinstance(f, dict) and "fragments" not in f for f in fragments))
        if not valid:
            unresolved.append({"item": item, "reason": "ambiguous", "review_required": True,
                               "detail": f"{label}: fragments need two or more spans and a continuation note"})
            return False
        if not all(bind_evidence(f, text, label, item, unresolved) for f in fragments):
            return False
        if any(a["locator"]["char_offset"][1] > b["locator"]["char_offset"][0]
               for a, b in zip(fragments, fragments[1:])):
            unresolved.append({"item": item, "reason": "ambiguous", "review_required": True,
                               "detail": f"{label}: fragments overlap or are out of source order"})
            return False
        evidence.update(quote=fragments[0]["quote"], locator=fragments[0]["locator"])
        return True
    quote = evidence.get("quote")
    hints = evidence.get("locator") or {}
    candidates, matches = locate(text, quote, hints)
    if len(matches) != 1:
        if not candidates:
            reason, detail = "quote_not_found", "quote was not found in source"
        elif not matches:
            reason, detail = "ambiguous", "no occurrence matches the locator hints"
        else:
            reason, detail = "ambiguous", "more than one occurrence matches the locator hints"
        issue = {"item": item, "reason": reason, "review_required": True, "evidence_id": label,
                 "detail": f"{label}: {detail}", "quote": quote}
        if hints:
            issue["locator_hint"] = hints
        if candidates:
            issue["candidates"] = matches or candidates
        unresolved.append(issue)
        return False
    locator = matches[0]
    start, end = locator["char_offset"]
    evidence["quote"] = text[start:end]
    evidence["locator"] = {**hints, **locator}
    if evidence["quote"] != quote:
        evidence["normalization_note"] = "search normalized ligatures, soft hyphens, wrapping or whitespace; quote and offsets retain the original source slice"
    return True


def fill_assertion(assertion, text, unresolved):
    ev = assertion["evidence"]
    aid, item = assertion["id"], assertion.get("text") or assertion["id"]
    if ev["relation"] == "not_reported":
        ev.update(quote="", quote_verbatim=False, locator={"char_offset": None})
        unresolved.append({"assertion_id": aid, "item": item, "reason": "not_reported"})
        return True
    quote = ev.get("quote")
    if not bind_evidence(ev, text, aid, item, unresolved):
        return False
    ev["quote_verbatim"] = True
    if ev["quote"] != quote:
        ev.setdefault("normalization_note", "quote stored as the exact source slice after matching PDF wrapping")
    for index, arm in enumerate((assertion.get("result_binding") or {}).get("arms", []), 1):
        if not bind_evidence(arm.setdefault("evidence", {}), text, f"{aid} arm {index}", item, unresolved):
            return False
    effect = (assertion.get("result_binding") or {}).get("effect")
    if effect and not bind_evidence(effect.setdefault("evidence", {}), text, f"{aid} effect", item, unresolved):
        return False
    supporting = [e for index, e in enumerate(assertion.get("supporting_evidence") or [], 1)
                  if bind_evidence(e, text, f"{aid} supporting evidence {index}", item, unresolved)]
    if supporting:
        assertion["supporting_evidence"] = supporting
    else:
        assertion.pop("supporting_evidence", None)
    if assertion.get("controlling_quote"):
        locator = dict(assertion.get("controlling_quote_locator") or {})
        if assertion.get("controlling_quote_offset") is not None:
            locator.setdefault("char_offset", assertion["controlling_quote_offset"])
        locator.setdefault("page", ev["locator"]["page"])
        evidence = {"quote": assertion["controlling_quote"], "locator": locator}
        if not bind_evidence(evidence, text, f"{aid} controlling quote", item, unresolved):
            return False
        assertion["controlling_quote"] = evidence["quote"]
        assertion["controlling_quote_locator"] = evidence["locator"]
        assertion["controlling_quote_offset"] = evidence["locator"]["char_offset"]
    return True


def coverage(text, assertions):
    """Count non-empty paragraphs per physical page, including short results and tables."""
    paras = set()
    # Match content between page markers and blank lines, preserving original offsets.
    start = 0
    offsets = np_validate.page_offsets(text)
    for boundary in re.finditer(r"^=== page \d+ ===$|\n[ \t]*\n|\Z", text, re.M):
        content = re.search(r"\S", text[start:boundary.start()])
        if content:
            paras.add(page_para_sent(text, start + content.start(), offsets)[:2])
        start = boundary.end()
    quoted_paras = set()
    for a in assertions:
        ev = a.get("evidence") or {}
        for fragment in ev.get("fragments", [ev]):
            co = (fragment.get("locator") or {}).get("char_offset")
            if co:
                quoted_paras.add(page_para_sent(text, co[0], offsets)[:2])
    covered = len(quoted_paras & paras)
    return {"basis": "extracted_text_blocks",
            "paragraphs_total": len(paras), "paragraphs_with_assertion": covered,
            "ratio": round(covered / len(paras), 3) if paras else None}


def to_markdown(np_):
    lines = [f"# Assertions ({len(np_['assertions'])})", ""]
    for a in np_["assertions"]:
        ev = a.get("evidence") or {}
        loc = ev.get("locator") or {}
        lines.append(f"## {a.get('id')} [{a.get('claim_type')}; {ev.get('relation')}; {a.get('confidence')}]")
        lines.append(f"- text: {a.get('text')}")
        lines.append(f"- S-P-O: {a.get('subject')} | {a.get('predicate')} | {a.get('object')}")
        if a.get("qualifiers"):
            lines.append(f"- qualifiers: {json.dumps(a.get('qualifiers'), ensure_ascii=False)}")
        if a.get("hedge"):
            lines.append(f"- hedge: {a.get('hedge')}")
        if a.get("claimed_by"):
            lines.append(f"- claimed_by: {a.get('claimed_by')}")
        lines.append(f"- quote: \"{evidence_text(ev)}\"")
        lines.append(f"- locator: page {loc.get('page')}, paragraph {loc.get('paragraph')}, sentence {loc.get('sentence')}, chars {loc.get('char_offset')}")
        if ev.get("fragments"):
            lines.append("- evidence fragments: " + json.dumps(ev["fragments"], ensure_ascii=False))
            lines.append("- continuation review: " + str(ev.get("continuation_note")))
        if a.get("controlling_quote"):
            lines.append(f"- controlling quote: \"{a.get('controlling_quote')}\" ({a.get('controlling_quote_scope')})")
        if a.get("inference_chain"):
            lines.append(f"- inference: {json.dumps(a.get('inference_chain'), ensure_ascii=False)}")
        for se in a.get("supporting_evidence") or []:
            label = "context only" if se.get("context_only") else "supporting"
            lines.append(f"- {label}: \"{se.get('quote')}\"")
        lines.append("")
    if np_.get("relations"):
        lines += [f"# Relations ({len(np_['relations'])})", ""]
        for r in np_["relations"]:
            lines.append(f"- {r['id']} · {r['subject']} **{r['predicate']}** {r['object']} ({r['confidence']})")
            for span in r["evidence"].get("fragments", [r["evidence"]]):
                lines.append(f"  - {format_span(span['locator'])} · {evidence_text(span)}")
    if np_.get("unresolved"):
        lines += ["", f"# Unresolved ({len(np_['unresolved'])})", ""]
        for u in np_["unresolved"]:
            lines.append(f"- {u.get('item')} ({u.get('reason')})")
    return "\n".join(lines) + "\n"


def format_span(locator):
    page, offsets = locator.get("page"), locator.get("char_offset")
    parts = [f"p. {page}"] if page is not None else []
    if offsets:
        parts.append(f"chars [{offsets[0]}, {offsets[1]})")
    return " / ".join(parts)


def to_report(np_, case, checks, stats, text_meta, status, answers=None):
    lines = ["# Reading report", ""]
    lines.append(f"- case_id: {case.get('case_id')}")
    lines.append(f"- status: {status}")
    lines.append(f"- skill version: {SKILL_VERSION}")
    lines.append(f"- schema: {np_.get('schema_version')}")
    if text_meta:
        lines.append(f"- source: {text_meta.get('path')} (backend {text_meta.get('backend')}, pages {text_meta.get('pages')})")
    doc = np_.get("document") or {}
    document = [str(value) for value in (doc.get("title"), doc.get("year"), doc.get("doi")) if value]
    if document:
        lines.append("- document: " + " · ".join(document))
    if doc.get("authors"):
        lines.append("- source authors: " + ", ".join(str(author) for author in doc["authors"]))
    lines.append("")
    lines.append("## Coverage")
    lines.append(f"- extracted text blocks containing a claim: {np_['quality']['coverage']['paragraphs_with_assertion']} / {np_['quality']['coverage']['paragraphs_total']}")
    lines.append("- Text blocks may include table rows, figure labels and axis ticks.")
    if "question_coverage" in np_["quality"]:
        lines.append(f"- requested question coverage: {json.dumps(np_['quality']['question_coverage'])}")
    lines.append(f"- claims: {stats['n_assertions']} (direct {stats['n_direct']}, inferred {stats['n_inferred']}, not_reported {stats['n_not_reported']})")
    lines.append(f"- relations: {stats['n_relations']}")
    lines.append("")
    lines.append("## Quality checks")
    for c in checks:
        lines.append(f"- {'PASS' if c['passed'] else 'FAIL'} {c['id']}: {c['detail']}")
    lines.append("")
    if np_.get("unresolved"):
        lines.append("## Unresolved")
        for u in np_["unresolved"]:
            lines.append(f"- {u.get('item')} ({u.get('reason')})")
            if u.get("detail"):
                lines.append(f"  - {u['detail']}")
            if u.get("quote"):
                lines.append(f"  - Submitted quote: {u['quote']!r}")
            if u.get("locator_hint"):
                lines.append(f"  - Locator hint: {u['locator_hint']}")
            for candidate in u.get("candidates", []):
                lines.append(f"  - Candidate: page {candidate['page']}, paragraph {candidate['paragraph']},"
                             f" sentence {candidate['sentence']}, chars {candidate['char_offset']}")
        lines.append("")
    if answers:
        lines += ["## Answers" if not re.search(r"[\u4e00-\u9fff]", str(answers)) else "## 作答", ""]
        questions = dict(case["question_text"]) if isinstance(case.get("question_text"), dict) else {}
        for question in case.get("questions") or []:
            if isinstance(question, dict) and question.get("text"):
                questions[question.get("id", question.get("question_id"))] = question["text"]
        for entry in answers if isinstance(answers, list) else [answers]:
            if isinstance(entry, dict):
                response = entry.get("response", entry.get("answer", ""))
                if entry.get("question_id"):
                    qid = entry["question_id"]
                    lines += [f"### {qid} {questions.get(qid, '')}".rstrip(), ""]
                if response:
                    lines += [str(response), ""]
                if entry.get("notes"):
                    lines += [str(entry["notes"]), ""]
            elif isinstance(entry, str):
                lines += [entry, ""]
    lines += ["## Claim and evidence review", "",
              "Check which subject each value describes, what was measured and under which conditions.",
              "", "| Claim | Type and attribution | Text | Source location | Evidence | Recorded scope |", "|---|---|---|---|---|---|"]
    for assertion in np_["assertions"]:
        quote = evidence_text(assertion["evidence"])
        if assertion["evidence"].get("fragments"):
            quote += " [Fragments] " + json.dumps(assertion["evidence"]["fragments"], ensure_ascii=False)
        if quote:
            if assertion.get("controlling_quote"):
                quote += " [Scope] " + assertion["controlling_quote"]
            if assertion.get("formula_evidence"):
                visual = assertion["formula_evidence"]
                if isinstance(visual, dict):
                    quote += f" [Page-image transcription, p. {visual.get('page')}, PDF box {visual.get('bbox')}] {visual.get('transcription')}"
            statement, quote = (" ".join(value.split()).replace("|", "\\|")
                                for value in (str(assertion.get("text") or ""), quote))
            qualifiers = assertion.get("qualifiers") or {}
            scope = "; ".join(f"{key}: {qualifiers[key]}" for key in ("population", "condition", "timeframe", "comparator")
                              if key in qualifiers and qualifiers[key] is not None)
            scope = " ".join(scope.split()).replace("|", "\\|")
            locator = assertion["evidence"].get("locator") or {}
            location = [format_span(locator)]
            table = locator.get("table") or {}
            if table:
                location.extend(filter(None, (table.get("id"), table.get("row"), table.get("column"))))
            if locator.get("figure"):
                location.append(locator["figure"])
            position = " / ".join(" ".join(str(part).split()).replace("|", "\\|") for part in location)
            attribution = assertion.get("claimed_by") or ("inference" if assertion["evidence"].get("relation") == "inferred" else "source authors")
            credit = " ".join(str(attribution).split()).replace("|", "\\|")
            lines.append(f"| {assertion['id']} | {assertion.get('claim_type', '—')} · {credit} | {statement} | {position} | {quote} | {scope or '—'} |")
    lines.append("")
    if np_.get("relations"):
        lines += ["## Relations", ""]
        for edge in np_["relations"]:
            ev = edge["evidence"]
            lines.append(f"- {edge['id']} · {edge['subject']} **{edge['predicate']}** {edge['object']}")
            for span in ev.get("fragments", [ev]):
                quote = " ".join(span["quote"].split())
                lines.append(f"  - {format_span(span['locator'])} · {quote}")
        lines.append("")
    lines.append("## Limitations")
    lines.append("- Only the material provided for this case was read; no external sources were used.")
    lines.append("- Inferred claims use only source facts plus arithmetic/logic; see each inference_chain.")
    lines.append("- Reading scope and any OCR pages are listed in result.json sources.")
    return "\n".join(lines) + "\n"


def cmd_finalise(a):
    with open(a.text, encoding="utf-8") as f:
        text = f.read()
    raw = load_yaml_or_json(a.assertions) or []
    if isinstance(raw, dict):
        raw = raw.get("assertions", [])
    rels = (load_yaml_or_json(a.relations) or []) if a.relations else []
    doc = (load_yaml_or_json(a.doc) or {}) if a.doc else {}
    case = load_case(a.case)
    meta = load_case(a.text_meta)
    unresolved = (load_yaml_or_json(a.unresolved) or []) if a.unresolved else []
    for label, records in (("assertions", raw), ("relations", rels), ("unresolved", unresolved)):
        if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
            raise ValueError(f"{label} must contain a list of objects")
    extraction_failed = meta.get("status") == "failed"
    missing_pages = meta.get("pages_without_text", [])
    if extraction_failed or missing_pages:
        details = [meta.get("reason"), meta.get("note"),
                   f"no text on in-scope pages {missing_pages}" if missing_pages else None]
        unresolved.append({"item": "Source text could not be read in full", "reason": "source_unavailable",
                           "detail": " | ".join(filter(None, details))})
    assertions = []
    for i, x in enumerate(raw, 1):
        normalise_assertion(x)
        if not x.get("id"):
            x["id"] = f"A{i}"
        if fill_assertion(x, text, unresolved):
            assertions.append(x)
    invalid = np_validate.unsupported_inferences(assertions, text)
    for assertion in assertions:
        aid = assertion["id"]
        if aid in invalid:
            unresolved.append({"item": assertion["text"], "evidence_id": aid, "reason": "unsupported_inference",
                               "detail": f"{aid}: inference needs an acyclic chain to verified direct evidence"})
    assertions = [assertion for assertion in assertions if assertion["id"] not in invalid]
    ids = {assertion["id"] for assertion in assertions}
    relations = []
    for i, r in enumerate(rels, 1):
        if not r.get("id"):
            r["id"] = f"R{i}"
        item = f"{r.get('subject')} {r.get('predicate')} {r.get('object')}"
        if r.get("subject") not in ids or r.get("object") not in ids:
            unresolved.append({"item": item, "evidence_id": r["id"], "reason": "ambiguous",
                               "review_required": True, "detail": f"{r['id']}: relation refers to an unavailable claim"})
        elif bind_evidence(r.setdefault("evidence", {}), text, r["id"], item, unresolved):
            relations.append(r)
    np_ = {"schema_version": SCHEMA_VER,
           "document": {"title": doc.get("title"), "authors": doc.get("authors") or [], "year": doc.get("year"),
                        "doi": doc.get("doi"), "venue": doc.get("venue"), "version": doc.get("version"),
                        "identifier_type": "doi" if doc.get("doi") else None,
                        "identifier_value": doc.get("doi")},
           "assertions": assertions, "relations": relations, "unresolved": unresolved}
    checks, stats = np_validate.validate({**np_, "ocr_pages": meta.get("ocr_pages", []),
                                          "text_hashes": [meta["text_sha256"]] if meta.get("text_sha256") else []}, text)
    np_["quality"] = {**stats, "coverage": coverage(text, assertions), "checks": checks}
    cited_pages = {page for record in assertions + relations for page in np_validate.evidence_pages(record)}
    reviewed = meta.get("pages_read", [])
    if not isinstance(reviewed, list) or any(type(page) is not int or page < 1 for page in reviewed):
        raise ValueError("pages_read must list reviewed physical page numbers")
    page_keys = ("pages_requested", "pages_without_text", "pages_with_native_text", "ocr_pages", "page_diagnostics", "text_sha256", "offset_basis")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    sources = [{"path": meta.get("path") or a.text, "kind": meta.get("backend") or "text",
                "pages_read": sorted(set(reviewed) | cited_pages),
                "pages_reviewed": sorted(set(reviewed)), "pages_cited": sorted(cited_pages),
                "pages_with_text": meta.get("pages_with_text") or [], "sha256": meta.get("sha256"), "out": a.text,
                "text_sha256": digest, **{key: meta[key] for key in page_keys if key in meta}}]
    result = dict.fromkeys(np_validate.contract_fields(case))
    if a.fields:
        with open(a.fields, encoding="utf-8-sig") as f:
            fields = json.load(f)
        if not isinstance(fields, dict):
            raise ValueError("--fields must be a JSON object")
        result.update(fields)
    result["case_id"] = case.get("case_id")
    result["status"] = "failed" if extraction_failed else a.status
    result["sources"] = sources
    result["nanopub"] = np_
    np_["quality"]["skill_version"] = SKILL_VERSION
    checks.append(np_validate.schema_check(result))
    checks.append(np_validate.contract_check(result, case, text))
    if case.get("questions") and isinstance(result.get("answer"), list):
        expected = [q if isinstance(q, str) else q.get("id", q.get("question_id"))
                    for q in case["questions"] if isinstance(q, (str, dict))]
        actual = [entry.get("question_id") for entry in result["answer"] if isinstance(entry, dict)]
        np_["quality"]["question_coverage"] = {
            "expected": expected, "answered": actual,
            "missing": sorted(set(expected) - set(actual)),
            "duplicates": sorted({qid for qid in actual if actual.count(qid) > 1}, key=str),
        }
    checks.sort(key=lambda entry: (int(re.match(r"Q(\d+)", entry["id"])[1]), entry["id"]))
    passed = all(c["passed"] for c in checks)
    status = "partial" if result["status"] == "success" and not passed else result["status"]
    result["status"] = status
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    with open(os.path.join(a.out, "assertions.json"), "w", encoding="utf-8") as f:
        json.dump({"assertions": assertions, "relations": relations, "unresolved": unresolved}, f, ensure_ascii=False, indent=2)
    with open(os.path.join(a.out, "assertions.md"), "w", encoding="utf-8") as f:
        f.write(to_markdown(np_))
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(to_report(np_, case, checks, stats, meta, status, result.get("answer", result.get("answers"))))
    receipt = {"unresolved_summary": stats["unresolved_summary"], "unresolved_count": len(unresolved),
               "status": status, "checks": [(c["id"], c["passed"]) for c in checks],
               "issues": [c["detail"] for c in checks if not c["passed"]], "out": a.out}
    record_attempt(a, receipt, source={"input_sha256": meta.get("sha256"), "text_sha256": digest,
                                      "pages_requested": meta.get("pages_requested"), "pages_reviewed": reviewed,
                                      "pages_cited": sorted(cited_pages), "backend": meta.get("backend")})
    print(json.dumps(receipt, indent=2))
    return 0 if passed and status != "failed" else 1


def record_attempt(args, receipt, source=None):
    log = getattr(args, "log", None)
    if not log:
        return
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    record = {**receipt, "source": source or {}, "skill_version": SKILL_VERSION,
              "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    fd, temporary = tempfile.mkstemp(prefix=f".{log.name}.", dir=log.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
            json.dump(record, output, ensure_ascii=False, indent=2)
            output.write("\n")
        os.replace(temporary, log)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


# ----------------------------------------------------------------- trig
def rdf_literal(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return json.dumps(str(value), ensure_ascii=False)


def rdf_evidence(node, evidence, field):
    locator = evidence["locator"]
    yield f"  {node} dc:description {rdf_literal(evidence['quote'])} ."
    yield f"  {node} {field('locator')} {rdf_literal(locator)} ."
    for key in ("page", "paragraph", "sentence"):
        if type(locator.get(key)) is int:
            yield f"  {node} {field(key)} {locator[key]} ."
    if locator.get("char_offset"):
        start, end = locator["char_offset"]
        yield f"  {node} {field('charStart')} {start} ; {field('charEnd')} {end} ."
    for key in ("fragments", "continuation_note", "normalization_note", "normalization_edits"):
        if evidence.get(key):
            yield f"  {node} {field(key)} {rdf_literal(evidence[key])} ."


def parse_trig_if_available(serialized):
    try:
        from rdflib import Dataset
    except ModuleNotFoundError as exc:
        return {"status": "not_run", "reason": f"RDFLib unavailable (missing {exc.name})"}
    dataset = Dataset()
    try:
        dataset.parse(data=serialized, format="trig")
    except Exception as exc:
        raise ValueError(f"RDFLib rejected the TriG serialization: {exc}") from exc
    quad_count = sum(1 for _ in dataset.quads((None, None, None, None)))
    return {"status": "passed", "parser": "rdflib", "quads": quad_count}


def cmd_trig(a):
    data = load_yaml_or_json(a.assertions)
    graph = data.get("nanopub", data) if isinstance(data, dict) else {"assertions": data}
    assertions = graph.get("assertions", [])
    text_path = getattr(a, "text", None)
    if not text_path:
        raise ValueError("TriG export requires --text to revalidate the source evidence")
    with open(text_path, encoding="utf-8") as source:
        text = source.read()
    checks, _ = np_validate.validate({**graph, "ocr_pages": [
        page for item in data.get("sources", []) for page in item.get("ocr_pages", [])
    ]} if isinstance(data, dict) else graph, text)
    if isinstance(data, dict) and "nanopub" in data:
        checks.append(np_validate.schema_check(data))
        checks.append(np_validate.contract_check(data, load_case(getattr(a, "case", None)), text))
    failures = [entry["id"] for entry in checks if not entry["passed"]]
    if failures:
        raise ValueError(f"TriG export blocked by failed checks: {', '.join(failures)}")
    doc = load_case(a.doc) if a.doc else graph.get("document") or {}
    digest = hashlib.sha256(json.dumps([doc, graph], sort_keys=True).encode()).hexdigest()
    base = a.base or f"urn:nanopub:{digest}:"
    for iri in (base, a.orcid):
        if iri and (not urlsplit(iri).scheme or re.search(r'[\s<>"{}|^\x60\\]', iri)):
            raise ValueError("RDF identifiers require an absolute IRI without unsafe delimiters")
    def resource(kind, value):
        return "<" + base + kind + uri_quote(str(value), safe="") + ">"
    def field(key):
        return resource("field/", key)
    lines = ["@prefix np: <http://www.nanopub.org/nschema#> .",
             "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
             "@prefix dc: <http://purl.org/dc/terms/> .",
             "@prefix prov: <http://www.w3.org/ns/prov#> .",
             "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> ."]
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    published = {x["id"] for x in assertions if x["evidence"]["relation"] != "not_reported"}
    for x in assertions:
        aid = x["id"]
        if aid not in published:
            continue
        pub, head, ag, pg, info, statement = (resource(kind, aid) for kind in
            ("publication-", "head-", "assertion-", "provenance-", "pubinfo-", "statement-"))
        ev = x["evidence"]
        lines.extend([f"{head} {{ {pub} a np:Nanopublication ; np:hasAssertion {ag} ;",
                      f"  np:hasProvenance {pg} ; np:hasPublicationInfo {info} . }}",
                      f"{ag} {{ {statement} a rdf:Statement ;",
                      f"  rdf:subject {resource('entity/', x['subject'])} ;",
                      f"  rdf:predicate {resource('predicate/', x['predicate'])} ;",
                      f"  rdf:object {rdf_literal(x['object'])} ; dc:identifier {rdf_literal(aid)} ;",
                      f"  dc:description {rdf_literal(x['text'])} ."])
        for key in ("qualifiers", "hedge", "claimed_by", "confidence", "inference_chain"):
            if x.get(key):
                lines.append(f"  {statement} {resource('field/', key)} {rdf_literal(x[key])} .")
        lines.extend(["}", f"{pg} {{"])
        lines.extend(rdf_evidence(ag, ev, field))
        lines.append(f"  {ag} {field('evidenceRelation')} {rdf_literal(ev['relation'])} .")
        for key in ("result_binding", "supporting_evidence", "controlling_quote", "controlling_quote_locator"):
            if x.get(key):
                lines.append(f"  {ag} {resource('field/', key)} {rdf_literal(x[key])} .")
        if x.get("formula_evidence"):
            lines.append(f"  {ag} {resource('field/', 'formulaEvidence')} {rdf_literal(x['formula_evidence'])} .")
        if doc.get("doi"):
            doi = re.sub(r"^https://doi\.org/", "", str(doc["doi"]))
            lines.append(f"  {ag} prov:wasDerivedFrom <https://doi.org/{uri_quote(doi, safe='/')}> .")
        if doc.get("title"):
            lines.append(f"  {ag} dc:source {rdf_literal(doc['title'])} .")
        lines.extend(["}", f"{info} {{ {pub} dc:created {rdf_literal(now)}^^xsd:dateTime ."])
        if a.orcid:
            lines.append(f"  {pub} dc:creator <{a.orcid}> .")
        lines.append("}")
    for edge in graph.get("relations", []):
        if edge["subject"] not in published or edge["object"] not in published:
            continue
        subject = resource("assertion-", edge["subject"])
        predicate = resource("relation/", edge["predicate"])
        obj = resource("assertion-", edge["object"])
        lines.append(f"{subject} {predicate} {obj} .")
        statement = resource("relation-statement-", edge["id"])
        lines.extend([f"{statement} a rdf:Statement ; dc:identifier {rdf_literal(edge['id'])} ;",
                      f"  rdf:subject {subject} ; rdf:predicate {predicate} ; rdf:object {obj} ."])
        if edge.get("confidence"):
            lines.append(f"  {statement} {field('confidence')} {rdf_literal(edge['confidence'])} .")
        lines.extend(rdf_evidence(statement, edge["evidence"], field))
    serialized = "\n".join(lines) + "\n"
    rdf_parse = parse_trig_if_available(serialized)
    Path(a.out).write_text(serialized, encoding="utf-8")
    print(json.dumps({"status": "ok", "n": len(published), "out": str(a.out), "rdf_parse": rdf_parse}))
    return 0


def cmd_preflight(a):
    schema = json.loads(np_validate.SCHEMA.read_text(encoding="utf-8"))
    errors, ids = [], []
    if issue := np_validate.question_source_issue(load_case(getattr(a, "case", None))):
        errors.append(issue)
    for kind, path in (("assertion", a.assertions), ("relation", a.relations)):
        if not path:
            continue
        records = load_yaml_or_json(path)
        if isinstance(records, dict):
            records = records.get(kind + "s", [])
        if not isinstance(records, list):
            raise ValueError(f"{kind}s must be a list")
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                errors.append(f"{kind}[{index}]: expected object")
                continue
            if kind == "assertion":
                normalise_assertion(record)
            ev = record.setdefault("evidence", {})
            ev.setdefault("quote", "")
            ev.setdefault("locator", {}).setdefault("char_offset", None)
            binding = record.get("result_binding") or {}
            evidence_records = [ev] + list(record.get("supporting_evidence") or [])
            evidence_records.extend(v.get("evidence") or {} for v in binding.get("arms", []))
            if binding.get("effect"):
                evidence_records.append(binding["effect"].get("evidence") or {})
            for evidence in evidence_records:
                evidence.setdefault("locator", {}).setdefault("char_offset", None)
                for fragment in evidence.get("fragments") or []:
                    fragment.setdefault("locator", {}).setdefault("char_offset", None)
            spec = schema["definitions"][kind]
            for error in np_validate.schema_errors(record, spec, root=schema):
                errors.append(f"{kind}[{index}]" + error[1:])
            ids.append((kind, record))
    names = [r.get("id") for _, r in ids]
    if len(set(names)) != len(names):
        errors.append("duplicate IDs")
    claims = {r.get("id") for k, r in ids if k == "assertion"}
    for kind, record in ids:
        if kind == "relation" and any(record.get(k) not in claims for k in ("subject", "object")):
            errors.append(f"{record.get('id')}: unavailable claim reference")
    print(json.dumps({"status": "failed" if errors else "ok", "errors": errors,
                      "vocabulary": {k: schema["definitions"]["assertion"]["properties"][k]["enum"]
                                     for k in ("claim_type", "narrative_role")}}, ensure_ascii=False, indent=2))
    return 1 if errors else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preflight")
    p.add_argument("--assertions", required=True)
    p.add_argument("--relations")
    p.add_argument("--case")
    p = sub.add_parser("locate")
    p.add_argument("--text", required=True)
    locate_input = p.add_mutually_exclusive_group(required=True)
    locate_input.add_argument("--quote")
    locate_input.add_argument("--fragments", metavar="EVIDENCE_JSON",
                              help="JSON evidence object with ordered fragments and a continuation note")
    p.add_argument("--page", type=int)
    p.add_argument("--paragraph", type=int)
    p.add_argument("--sentence", type=int)
    p.add_argument("--prefix")
    p.add_argument("--suffix")
    p = sub.add_parser("finalise")
    p.add_argument("--assertions", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--case")
    p.add_argument("--doc")
    p.add_argument("--relations")
    p.add_argument("--unresolved")
    p.add_argument("--text-meta")
    p.add_argument("--log", help="write a complete JSON record of this build attempt")
    p.add_argument("--fields", help="JSON object with answers and other output_contract fields")
    p.add_argument("--status", choices=("partial", "success", "failed"), default="partial")
    p = sub.add_parser("trig")
    p.add_argument("--assertions", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--case")
    p.add_argument("--doc")
    p.add_argument("--out", required=True)
    p.add_argument("--base")
    p.add_argument("--orcid")
    a = ap.parse_args()
    if a.cmd == "preflight":
        try:
            return cmd_preflight(a)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if a.cmd == "locate":
        try:
            text = Path(a.text).read_text(encoding="utf-8")
            if a.fragments:
                evidence = load_case(a.fragments)
                if "fragments" not in evidence:
                    raise ValueError("fragment evidence must contain fragments")
                issues = []
                found = bind_evidence(evidence, text, "fragments", "locate source spans", issues)
                print(json.dumps({"found": found, "evidence": evidence if found else None, "issues": issues}))
                return 0 if found else 1
        except (OSError, ValueError) as exc:
            print(f"cannot locate evidence: {exc}", file=sys.stderr)
            return 2
        hints = {key: getattr(a, key) for key in ("page", "paragraph", "sentence", "prefix", "suffix")}
        candidates, matches = locate(text, a.quote, hints)
        if len(matches) != 1:
            print(json.dumps({"found": False, "occurrences": len(candidates),
                              "candidates": matches or candidates, "quote": a.quote}))
            return 1
        print(json.dumps({"found": True, "occurrences": len(candidates), **matches[0]}))
        return 0
    if a.cmd == "finalise":
        try:
            return cmd_finalise(a)
        except (OSError, ValueError) as exc:
            try:
                record_attempt(a, {"status": "failed", "issues": [str(exc)]})
            except OSError as log_error:
                print(f"cannot write attempt log: {log_error}", file=sys.stderr)
            print(f"cannot finalise: {exc}", file=sys.stderr)
            return 2
    if a.cmd == "trig":
        try:
            return cmd_trig(a)
        except (OSError, ValueError) as exc:
            print(f"cannot export TriG: {exc}", file=sys.stderr)
            return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
