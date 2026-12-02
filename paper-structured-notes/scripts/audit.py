#!/usr/bin/env python3
"""audit.py — post-run audit of an output directory written by build_notes.py.

This is what `run.sh check` / `run.py check` runs. It reads result.json and
validation.json, independently validates the Harbor/case output contract and
schema constraints, and reports blocking vs non-blocking issues.

Usage:
    python scripts/audit.py OUT_DIR [--case CASE.json]
Exit code 0 = no blocking problems, 1 = blocking problems found.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from contract_utils import (  # noqa: E402
    _get_nested,
    contract_field_specs,
    filled_value,
    read_json,
    validate_schema_value,
)

REQUIRED_CARD = {
    "research_question", "data", "method", "main_findings",
    "conclusion", "limitations", "scope_conditions", "open_questions",
}


def _card_sets(raw_card: Any) -> tuple[set[str], list[str]]:
    filled: set[str] = set()
    nr: list[str] = []
    if isinstance(raw_card, list):
        for c in raw_card:
            if not isinstance(c, dict):
                continue
            fname = c.get("field")
            if fname and c.get("status") == "filled":
                filled.add(fname)
            if fname and c.get("source") == "not_reported":
                nr.append(fname)
    elif isinstance(raw_card, dict):
        for fname, c in raw_card.items():
            if not isinstance(c, dict):
                if filled_value(c):
                    filled.add(fname)
                continue
            src = c.get("source")
            if c.get("status") == "filled" or filled_value(c.get("value")) or src == "not_reported" or (
                src in ("uncertain", "conflicting") and filled_value(c.get("note"))
            ):
                filled.add(fname)
            if src == "not_reported":
                nr.append(fname)
    return filled, nr


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out_dir", nargs="?", default=None)
    ap.add_argument("--case", default=None)
    a = ap.parse_args(argv)
    if not a.out_dir:
        print(__doc__.strip())
        return 2
    out = a.out_dir
    problems: list[str] = []
    warnings: list[str] = []

    rp = os.path.join(out, "result.json")
    if not os.path.exists(rp):
        print(f"FAIL missing {rp}")
        return 1
    r = read_json(rp)

    for key in ("case_id", "run_status", "result", "evidence", "uncertainty", "change_log"):
        if key not in r:
            problems.append(f"result.json missing top-level key '{key}'")
    st = (r.get("run_status") or {}).get("status")
    if st not in ("success", "partial", "cannot_determine", "refused"):
        problems.append(f"run_status.status is {st!r}, not one of the four allowed values")
    if st and st != "success" and not (r.get("run_status") or {}).get("reason"):
        problems.append(f"status {st!r} without a reason")
    if "status" in r and r["status"] != st:
        problems.append(f"top-level status {r['status']!r} disagrees with run_status.status {st!r}")

    for fn in ("notes.md", "validation.json"):
        path = os.path.join(out, fn)
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            problems.append(f"companion file missing or empty: {fn}")

    val_data: dict = {}
    vp = os.path.join(out, "validation.json")
    if os.path.isfile(vp) and os.path.getsize(vp) > 0:
        try:
            val_data = read_json(vp)
        except Exception as e:
            problems.append(f"validation.json is invalid JSON: {e}")

    if st == "refused":
        if problems:
            for p in problems:
                print(f"FAIL {p}")
            return 1
        print(f"OK refused with reason: {(r.get('run_status') or {}).get('reason')}")
        print("(refusal is a valid deliverable; no notes expected)")
        return 0

    res = r.get("result") or {}
    ev = r.get("evidence") or {}
    ver = ev.get("verification") or {}
    cov = ev.get("coverage") or {}
    u = r.get("uncertainty") or {}

    if val_data:
        if val_data.get("status") != st:
            problems.append(f"validation.json status {val_data.get('status')!r} disagrees with result.json status {st!r}")
        if val_data.get("anchors_failed") != ver.get("anchors_failed"):
            problems.append("validation.json anchors_failed disagrees with result.json")

    failed = ver.get("anchors_failed", 0)
    checked = ver.get("anchors_checked", 0)
    if checked == 0 and st != "cannot_determine":
        problems.append("no anchors were checked — notes are unverifiable")
    if failed:
        problems.append(f"{failed} anchor/quote verification failures")
        for f_item in (ver.get("failures") or [])[:5]:
            problems.append(f"  - {f_item.get('where')} {f_item.get('anchor')}: {', '.join(f_item.get('issues') or [])}")
    coarse = ver.get("anchors_coarse", 0)
    if checked and coarse / max(checked, 1) > 0.5:
        warnings.append(f"{coarse}/{checked} anchors are page/section-level only (coarse)")

    reported_problems = (r.get("run_status") or {}).get("problems") or []
    if st == "success" and reported_problems:
        problems.append("status 'success' contradicts the reported validation problems")
    for key in ("questions_missing", "answers_incomplete", "output_fields_missing", "output_schema_errors"):
        if cov.get(key):
            problems.append(f"{key}: {cov[key]}")
    if u.get("unverified_items"):
        problems.append("one or more claims lack a matched block quote")

    if st == "success":
        if u.get("duplicate_kp_ids") or u.get("duplicate_kp_terms"):
            problems.append("duplicate knowledge-point IDs or terms under status='success'")
        for f_item in res.get("findings") or []:
            if isinstance(f_item, dict) and f_item.get("review") != "supported":
                problems.append("top-level finding does not have review='supported'")
        for sec in res.get("sections") or []:
            for f_item in (sec.get("findings") or []):
                if isinstance(f_item, dict) and f_item.get("review") != "supported":
                    problems.append(f"section {sec.get('sid')} finding does not have review='supported'")
        fid_issues = val_data.get("fidelity_issues") or u.get("fidelity_issues") or []
        if fid_issues:
            problems.append(f"numeric fidelity issues: {fid_issues}")

    from prepare import questions_from
    from collections import Counter
    # Recompute required answers from external task data.
    # Never trust a previously emitted coverage count.
    external_case = read_json(a.case) if a.case and os.path.isfile(a.case) else ((r.get("input") or {}).get("case_json") or {})
    required = {q["qid"] for q in questions_from(external_case, None)}
    required.update(cov.get("required_question_ids") or [])
    answer_counts = Counter(item.get("qid") for item in res.get("answers", []) if isinstance(item, dict))
    if answer_counts and not required:
        problems.append("answers have no authoritative required question list")
    for qid in sorted(required):
        if answer_counts[qid] != 1:
            problems.append(f"required answer {qid} occurs {answer_counts[qid]} times")
    for item in res.get("answers", []):
        if item.get("qid") in required and not filled_value(item.get("answer")) and not (item.get("status") in ("not_reported", "cannot_determine", "uncertain", "conflicting") and filled_value(item.get("reason"))):
            problems.append(f"required answer {item.get('qid')} is incomplete")

    # Recompute source checks when the retained skeleton is available.
    from build_notes import check_numeric_grounding, validate_anchor, has_quote, quote_text
    from quality import asset_index, expected_sections, review_checks, section_alignment_issue, table_quantity_issues
    import hashlib
    skeleton_path = (r.get("input") or {}).get("skeleton_path")
    skeleton = {}
    source_blocks = {}
    if skeleton_path and os.path.isfile(skeleton_path):
        raw = open(skeleton_path, "rb").read()
        if hashlib.sha256(raw).hexdigest() != (r.get("input") or {}).get("skeleton_sha256"):
            problems.append("retained skeleton changed after validation")
        skeleton = json.loads(raw.decode("utf-8-sig"))
        source_blocks = {b["bid"]: b for b in skeleton.get("blocks", [])}
        sections = {sec["sid"]: sec for sec in skeleton.get("sections", [])}
        assets = asset_index(skeleton)
        if st == "success":
            body_ids = {sec["sid"] for sec in expected_sections(skeleton)}
            alignment_issue = section_alignment_issue(skeleton, body_ids)
            if alignment_issue:
                problems.append(alignment_issue)
            note_ids = {sec.get("sid") for sec in res.get("sections") or []}
            if body_ids - note_ids:
                problems.append(f"body sections missing from notes: {sorted(body_ids - note_ids)}")
            if cov.get("body_sections_total") != len(body_ids) or cov.get("body_sections_covered") != len(body_ids & note_ids):
                problems.append("reported body coverage disagrees with the retained skeleton and notes")

        def recheck(value):
            if isinstance(value, dict):
                if "anchor" in value and "quote" in value and value.get("quote_matched"):
                    verified = validate_anchor(value["anchor"], value["quote"], source_blocks, skeleton.get("pages", 0), sections, assets)
                    if not verified.get("quote_matched"):
                        problems.append(f"source evidence no longer matches: {value['anchor']}")
                for child in value.values():
                    recheck(child)
            elif isinstance(value, list):
                for child in value:
                    recheck(child)
        recheck(res)
        problems.extend(review_checks(res, source_blocks, has_quote, quote_text))
    else:
        warnings.append("retained skeleton unavailable; source quotes could not be independently replayed")
    checked_claims = list(res.get("findings") or [])
    for sec in res.get("sections") or []:
        checked_claims.extend(sec.get("findings") or [])
    for ans in res.get("answers") or []:
        if ans.get("quantities") or ans.get("value") is not None:
            checked_claims.append({**ans, "review":"supported", "statement":ans.get("answer")})
    for finding in checked_claims:
        quantities = finding.get("quantities") or [finding]
        for quantity in quantities:
            quantity_evidence = quantity.get("evidence") or []
            errors, _ = check_numeric_grounding({**quantity, "review":"supported"}, quantity_evidence, source_blocks)
            if quantity.get("value") is not None:
                errors.extend(table_quantity_issues(quantity, skeleton, quantity_evidence, quote_text, check_numeric_grounding))
            problems.extend(errors)

    # Independent output_contract validation
    case = read_json(a.case) if (a.case and os.path.exists(a.case)) else ((r.get("input") or {}).get("case_json") or {})
    if isinstance(case, dict) and case:
        req_paths, specs = contract_field_specs(case)
        reasons = u.get("case_output_reasons") or {}
        for path in req_paths:
            exists, val = _get_nested(r, path.split("."))
            has_reason = exists and val is None and isinstance(reasons.get(path), str) and bool(reasons[path].strip())
            if not exists or (not filled_value(val) and not has_reason):
                problems.append(f"contract field missing or empty: {path}")
            elif path in specs and not has_reason:
                for err in validate_schema_value(val, specs[path], path, out_dir=out, required=True):
                    problems.append(f"contract schema error: {err}")

    total = cov.get("body_sections_total", 0)
    covered = cov.get("body_sections_covered", 0)
    if total and covered < total:
        message = f"{total - covered} of {total} body sections have no note: {cov.get('sections_missing')}"
        (problems if st == "success" else warnings).append(message)
    if cov.get("unknown_section_ids"):
        problems.append(f"section ids not in the skeleton: {cov.get('unknown_section_ids')}")

    card, nr = _card_sets(res.get("paper_card"))
    missing_card = REQUIRED_CARD - card
    if missing_card:
        problems.append(f"paper card fields absent entirely (not even not_reported): {sorted(missing_card)}")
    if nr:
        warnings.append(f"marked not_reported: {nr}")

    if not (res.get("sections") or []):
        problems.append("no section notes")
    if not (res.get("knowledge_points") or []):
        warnings.append("no knowledge points")
    for s in res.get("sections") or []:
        if not (s.get("purpose") or s.get("conclusion")):
            warnings.append(f"section {s.get('sid')} has neither purpose nor conclusion")
            break

    blob = json.dumps(res, ensure_ascii=False).lower()
    for bad in ("todo", "tbd", "lorem ipsum", "xxx", "placeholder text"):
        if bad in blob:
            warnings.append(f"suspicious placeholder text found: {bad!r}")

    if not (u.get("not_reported_fields") or u.get("uncertain_fields") or u.get("agent_declared")):
        warnings.append("uncertainty block is empty — confirm nothing was genuinely uncertain")
    if cov.get("questions_unresolved"):
        warnings.append(f"questions recorded with unresolved source evidence: {cov['questions_unresolved']}")

    for w in warnings:
        print(f"WARN {w}")
    for p in problems:
        print(f"FAIL {p}")
    print(f"\nstatus={st} anchors={ver.get('anchors_ok')}/{checked} ok, {failed} failed; "
          f"sections={covered}/{total}; card={len(card)}/8")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
