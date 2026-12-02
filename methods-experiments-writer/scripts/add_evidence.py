#!/usr/bin/env python3
"""add_evidence.py - append source-verified facts to <work>/evidence.json.

Lets an agent record facts missed by scan_case.py without hand-editing JSON
and without bypassing provenance: every appended fact must match an actual
file inside --input and appear near the cited line number.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mew_lib as L  # noqa: E402

VALID_KINDS = {
    "config_value", "code_default", "code_fact", "log_value",
    "dataset_fact", "paper_statement", "table_fact", "raw_line",
}


def _safe_extract_path(work_dir, rel):
    from scan_case import _safe_extract_path as shared_path
    return shared_path(work_dir, rel)


def _resolve_source_lines(input_dir, work_dir, rel_file):
    if not isinstance(rel_file, str) or not rel_file.strip():
        return None, None, "missing file path"
    clean = rel_file.strip().replace("\\", "/")
    if os.path.isabs(clean) or clean.startswith("/"):
        return None, None, "file path must be relative to --input: %s" % rel_file
    input_abs = os.path.abspath(input_dir)
    target_abs = os.path.abspath(os.path.join(input_abs, clean))
    if not (target_abs == input_abs or target_abs.startswith(input_abs + os.sep)):
        return None, None, "path escapes --input directory: %s" % rel_file
    rel = os.path.relpath(target_abs, input_abs).replace(os.sep, "/")
    if not os.path.isfile(target_abs):
        return None, None, "source file not found: %s" % rel
    txt = L.read_text(target_abs)
    if txt is None:
        ext_path = _safe_extract_path(work_dir, rel)
        if os.path.isfile(ext_path):
            txt = L.read_text(ext_path)
    if txt is None:
        return None, None, "source file is not readable text (and no extracted text exists): %s" % rel
    return rel, txt.splitlines(), None


def _value_in_window(lines, lineno, value):
    if not isinstance(lineno, int) or lineno < 1 or lineno > len(lines):
        return False, "line %r out of range (1..%d)" % (lineno, len(lines))
    lo = max(0, lineno - 2)
    hi = min(len(lines), lineno + 1)
    window = "\n".join(lines[lo:hi])
    val_str = str(value).strip()
    if not val_str:
        return False, "empty value"
    if val_str.lower() in window.lower():
        return True, None
    target_num = L.norm_number(val_str)
    if target_num is not None:
        for m in L.NUM_RE.finditer(window):
            cand = L.norm_number(m.group(0))
            if cand is not None and L.same_number(cand, target_num):
                return True, None
    return False, "value %r not found near line %d" % (val_str, lineno)


def _load_ledger(evidence_path):
    ledger = L.Ledger()
    data = L.load_json(evidence_path) if os.path.isfile(evidence_path) else None
    if isinstance(data, dict) and isinstance(data.get("rows"), list):
        for r in data["rows"]:
            ledger.rows.append(r)
            key = (
                r.get("kind"), r.get("name"), L.fmt_value(r.get("value")),
                r.get("source_file"), r.get("source_locator"),
            )
            ledger._seen[key] = r.get("eid")
    return ledger, data if isinstance(data, dict) else None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Append source-verified facts to work/evidence.json.")
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--file", default=None, help="source file path relative to --input")
    ap.add_argument("--line", type=int, default=None, help="1-based line number")
    ap.add_argument("--page", type=int)
    ap.add_argument("--quote", help="verbatim quote, required for PDF evidence")
    ap.add_argument("--context", help="JSON object describing subject, population, statistic, version and source_role")
    ap.add_argument("--name", default=None, help="parameter or fact name")
    ap.add_argument("--value", default=None, help="exact observed value")
    ap.add_argument("--unit", default="", help="unit string (e.g. '°C', 'mol/L', '1')")
    ap.add_argument("--kind", default="paper_statement", choices=sorted(VALID_KINDS))
    ap.add_argument("--applies-to", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--batch", default=None, help="JSON file of facts (or '-' for stdin)")
    args = ap.parse_args(argv)
    try:
        context = json.loads(args.context) if args.context else {}
        if not isinstance(context, dict):
            raise ValueError("context must be a JSON object")
    except ValueError as exc:
        ap.error(str(exc))

    facts = []
    if args.batch:
        if args.batch == "-":
            raw = sys.stdin.read()
        else:
            raw = L.read_text(args.batch)
            if raw is None:
                print(json.dumps({"status": "failed", "error": "cannot read batch file: %s" % args.batch}), file=sys.stderr)
                return 1
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            print(json.dumps({"status": "failed", "error": "invalid batch JSON: %s" % exc}), file=sys.stderr)
            return 1
        if isinstance(parsed, dict) and isinstance(parsed.get("facts"), list):
            parsed = parsed["facts"]
        if not isinstance(parsed, list):
            print(json.dumps({"status": "failed", "error": "batch JSON must be a list of fact objects"}), file=sys.stderr)
            return 1
        facts.extend(parsed)
    elif args.file and (args.line is not None or args.page is not None) and args.name and args.value is not None:
        facts.append({
            "file": args.file, "line": args.line, "name": args.name, "value": args.value,
            "unit": args.unit, "kind": args.kind, "applies_to": args.applies_to, "note": args.note,
            "page": args.page, "quote": args.quote, "context": context,
        })
    else:
        print(json.dumps({"status": "failed", "error": "provide --batch or --file/--line/--name/--value"}), file=sys.stderr)
        return 1

    L.ensure_dir(args.work)
    evidence_path = os.path.join(args.work, "evidence.json")
    ledger, orig = _load_ledger(evidence_path)

    verified = []
    for idx, item in enumerate(facts):
        if not isinstance(item, dict):
            print(json.dumps({"status": "failed", "error": "item %d is not an object" % idx}), file=sys.stderr)
            return 1
        if "value" not in item or not isinstance(item.get("context", {}), dict):
            print(json.dumps({"status": "failed", "error": "item %d requires value and an object context" % idx}), file=sys.stderr)
            return 1
        if item["value"] is not None and not isinstance(item["value"], (str, int, float, bool)):
            print(json.dumps({"status": "failed", "error": "item %d value must be a scalar" % idx}), file=sys.stderr)
            return 1
        if item.get("quote") is not None and not isinstance(item["quote"], str):
            print(json.dumps({"status": "failed", "error": "item %d quote must be text" % idx}), file=sys.stderr)
            return 1
        from claim_scope import validate_context
        try:
            validate_context(item.get("context", {}))
        except ValueError as error:
            print(json.dumps({"status": "failed", "error": str(error)}), file=sys.stderr)
            return 1
        kind = item.get("kind") or "paper_statement"
        if kind not in VALID_KINDS:
            print(json.dumps({"status": "failed", "error": "invalid kind %r on item %d" % (kind, idx)}), file=sys.stderr)
            return 1
        name = str(item.get("name") or "").strip()
        if not name:
            print(json.dumps({"status": "failed", "error": "missing name on item %d" % idx}), file=sys.stderr)
            return 1
        lineno = item.get("line")
        if str(item.get("file", "")).lower().endswith(".pdf"):
            from pdf_sources import page_fact, source_path
            try:
                rel = os.path.relpath(source_path(args.input, item["file"]), os.path.realpath(args.input)).replace(os.sep, "/")
                anchor = page_fact(args.input, args.work, rel, item.get("page"),
                                   item.get("quote") or "", item.get("value"))
                verified.append((item, rel, anchor["line_start"], kind, name, anchor))
            except (OSError, ValueError) as error:
                print(json.dumps({"status": "failed", "error": str(error)}), file=sys.stderr)
                return 1
            continue
        if not isinstance(lineno, int):
            print(json.dumps({"status": "failed", "error": "line must be an integer on item %d" % idx}), file=sys.stderr)
            return 1
        rel, lines, err = _resolve_source_lines(args.input, args.work, item.get("file"))
        if err:
            print(json.dumps({"status": "failed", "error": err}), file=sys.stderr)
            return 1
        ok, verr = _value_in_window(lines, lineno, item.get("value"))
        if not ok:
            print(json.dumps({"status": "failed", "error": "%s:%d: %s" % (rel, lineno, verr)}), file=sys.stderr)
            return 1
        verified.append((item, rel, lineno, kind, name, None))

    added = []
    for item, rel, lineno, kind, name, anchor in verified:
        unit = item.get("unit") or L.canonical_param(name)[1] or ""
        eid = ledger.add(
            kind=kind,
            name=name,
            value=item["value"],
            unit=unit,
            applies_to=item.get("applies_to") or os.path.basename(rel),
            source_file=rel,
            source_locator=("%s#page=%d:L%d" % (rel, anchor["page"], lineno)
                            if anchor else "%s:%d" % (rel, lineno)),
            method="agent_verified",
            confidence="high",
            note=item.get("note") or "",
        )
        row = ledger.get(eid)
        if anchor:
            row.update(anchor)
            if "unit" in item:
                row["unit"] = item["unit"]
            if item.get("applies_to"):
                row["applies_to"] = item["applies_to"]
        if item.get("context"):
            row["context"] = item["context"]
        added.append({"eid": eid, "name": name, "value": item["value"], "locator": row["source_locator"]})

    out_obj = orig if orig is not None else ledger.to_dict()
    out_obj["rows"] = ledger.rows
    L.write_json(evidence_path, out_obj)
    print(json.dumps({"status": "ok", "added": added, "total_rows": len(ledger.rows)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
