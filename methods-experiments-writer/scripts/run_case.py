#!/usr/bin/env python3
"""Prepare a case checkpoint, or audit and deliver the agent's written draft."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback

import audit_draft as A
import emit_outputs as E
import mew_lib as L
import scan_case as S


def delivery_files(result, external, out):
    """Get declared final artifacts without interpreting them as working drafts."""
    if external:
        return result["deliverables"]
    paths = {os.path.join(out, path) for path in result.get("artifacts", {}).values()}
    paths.update(entry["path"] for entry in result.get("target_artifacts", {}).values())
    paths.update(entry["path"] for entry in result.get("field_manifest", {}).values() if entry.get("path"))
    return [{"file": path} for path in sorted(paths)]


def review_delivery(result, contract, args, external):
    from attribution import audit_attributions

    issues = []
    manifest_path = os.path.join(args.out, "result.json")
    files = delivery_files(result, external, args.out)
    if external and (not files or (contract.get("case_id") and result.get("case_id") != contract["case_id"])):
        issues.append({"stage": "validate", "kind": "invalid_manifest", "file": "result.json",
                       "message": "include the requested case_id and declare the primary deliverables"})
    paths = {manifest_path: "result.json"}
    for entry in files:
        file = entry.get("file") if isinstance(entry, dict) else None
        if not isinstance(file, str) or not file.strip():
            issues.append({"stage": "validate", "kind": "invalid_manifest", "file": "result.json",
                           "message": "every deliverable must name its file"})
            continue
        path = os.path.join(args.out, file)
        if external:
            try:
                root = os.path.realpath(args.out)
                in_output = os.path.normcase(os.path.commonpath([root, os.path.realpath(path)])) == os.path.normcase(root)
            except ValueError:
                in_output = False
            if not in_output or not os.path.isfile(path):
                issues.append({"stage": "validate", "kind": "missing_artifact", "file": file,
                               "message": "a declared deliverable must exist in the output directory"})
                continue
            size = os.path.getsize(path)
            if size == 0 and entry.get("bytes") != 0:
                issues.append({"stage": "validate", "kind": "empty_artifact", "file": file,
                               "message": "a primary deliverable is empty; declare bytes=0 if intentional"})
            if ("sha256" in entry and entry["sha256"] != L.sha256_file(path)
                    or "bytes" in entry and entry["bytes"] != size):
                issues.append({"stage": "validate", "kind": "changed_artifact", "file": file,
                               "message": "deliverable differs from the recorded hash or size"})
        paths[os.path.abspath(path)] = os.path.relpath(path, args.out).replace(os.sep, "/")
    companion_paths = {os.path.abspath(path) for path in args.companion}
    for path in companion_paths:
        paths.setdefault(path, os.path.basename(path))
    documents = []
    for path, name in paths.items():
        if path not in companion_paths and (
                name in {"audit.md", "audit.json", "evidence.json", "manifest.json"}
                or not name.lower().endswith((".md", ".txt", ".rst", ".tex", ".csv", ".tsv", ".json"))):
            continue
        text = L.read_text(path)
        if text is not None:
            documents.append((name, text))
        elif os.path.isfile(path) or path in companion_paths:
            issues.append({"stage": "validate", "kind": "unreadable_deliverable", "file": name,
                           "message": "could not read the declared text deliverable"})
    inventory = L.load_json(os.path.join(args.work, "inventory.json")) or {}
    rows = (L.load_json(os.path.join(args.work, "evidence.json")) or {}).get("rows", [])
    materials = inventory.get("files") or S.discover(args.input, args.work)
    issues.extend({"stage": "audit", **item} for item in audit_attributions(documents, rows, args.input, materials, args.work))
    return issues


def record_stage(out, stage, completed, issues=None):
    path = os.path.join(out, "result.json")
    result = L.load_json(path) or {
        "case_id": None, "outputs": {}, "sources": [], "uncertainty": [],
        "change_log": {"steps": []}, "fact_source_map": [],
    }
    result["generated_at"] = E.utcnow()
    result["status"] = "partial"
    result["status_detail"] = "%s %s" % (stage, "failed" if issues else "in progress")
    if "status" in result.get("outputs", {}):
        result["outputs"]["status"] = "partial"
    result["execution"] = {
        "stage": stage, "state": "failed" if issues else "running",
        "completed_stages": list(completed), "issues": issues or [],
    }
    E.save_result(out, result)
    return result


def check_exact_field_list(args):
    """Return a non-mutating structural receipt for a caller-authored flat result."""
    _, task = S.pick_task_text(args.input)
    contract, case = S.read_case(S.pick_case_file(args.input), task)
    fields = case.get("output_contract") or case.get("outputContract") or case.get("contract")
    if not isinstance(fields, list) or not fields or not all(isinstance(f, str) and f.strip() for f in fields):
        return None
    expected = {f.strip() for f in fields}
    result = L.load_json(os.path.join(args.out, "result.json"))
    issues = []
    if isinstance(result, dict):
        producer = result.get("skill")
        if (isinstance(producer, dict) and producer.get("name") == "methods-experiments-writer"
                and {"field_manifest", "output_contract_source", "version_and_boundaries"} <= result.keys()
                and result.keys() != expected):
            return None
        issues.extend({"kind": "missing_contract_field", "field": field} for field in sorted(expected - result.keys()))
        issues.extend({"kind": "unexpected_field", "field": field} for field in sorted(result.keys() - expected))
        expected_id = contract.get("case_id")
        if "case_id" in expected and expected_id and result.get("case_id") != expected_id:
            issues.append({"kind": "case_mismatch", "field": "case_id"})
    else:
        issues.append({"kind": "invalid_result", "message": "expected one JSON object"})
    print(json.dumps({"check": "exact_field_list", "issues": issues}))
    return 1 if issues else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", required=True, choices=("prepare", "finalize", "validate"))
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--extra-text")
    ap.add_argument("--docx", choices=("auto", "none"), default="auto")
    ap.add_argument("--only-contract", action="store_true")
    ap.add_argument("--companion", action="append", default=[],
                    help="review this separately authored table, appendix, or summary")
    args = ap.parse_args(argv)
    args.input, args.work, args.out = map(os.path.abspath, (args.input, args.work, args.out))
    completed = []
    external = False
    stage = "initialize"
    try:
        if args.stage == "validate" and args.only_contract:
            check = check_exact_field_list(args)
            if check is not None:
                return check
        L.ensure_dir(args.out)
        L.ensure_dir(args.work)
        if args.stage == "prepare" or not os.path.isfile(os.path.join(args.out, "result.json")):
            E.initialize_checkpoint(args.input, args.work, args.out)
        completed.append("initialize")
        if not os.path.isdir(args.input):
            raise FileNotFoundError("input directory not found: " + args.input)
        emit_args = ["--input", args.input, "--work", args.work, "--out", args.out, "--docx", args.docx]
        if args.only_contract:
            emit_args.append("--only-contract")
        if args.stage == "prepare":
            stage = "scan"
            record_stage(args.out, stage, completed)
            scan_args = ["--input", args.input, "--work", args.work]
            if args.extra_text:
                scan_args += ["--extra-text", args.extra_text]
            if S.main(scan_args) != 0:
                raise RuntimeError("scan_case.py failed; see preceding scan output")
            completed.append("scan")
            stage = "emit"
            E.main(emit_args + ["--checkpoint"])
            return 0
        stage = "audit"
        if args.stage == "finalize":
            record_stage(args.out, stage, completed)
            ledger = os.path.join(args.work, "evidence.json")
            if not isinstance(L.load_json(ledger), dict):
                raise ValueError("missing or invalid evidence ledger: " + ledger)
            completed.append("scan")
            _, task = S.pick_task_text(args.input)
            current, _ = S.read_case(S.pick_case_file(args.input), task)
            saved = L.load_json(os.path.join(args.work, "contract.json")) or {}
            if any(saved.get(key) != current.get(key) for key in ("case_id", "output_contract")):
                raise ValueError("work/contract.json differs from the current input; prepare this case again")
            if not saved.get("discipline") and current.get("discipline"):
                saved["discipline"] = current["discipline"]
                L.write_json(os.path.join(args.work, "contract.json"), saved)
            draft, _ = E.read_draft(args.work, L.load_json(os.path.join(args.work, "output_plan.json")) or {})
            if not draft:
                raise FileNotFoundError("no draft found in " + args.work)
            audit_args = ["--draft", draft, "--work", args.work, "--input", args.input, "--strict"]
            for path in args.companion:
                audit_args.extend(["--companion", path])
            audit_rc = A.main(audit_args)
            if audit_rc not in (0, 1):
                raise RuntimeError("audit_draft.py could not read the draft")
            completed.append("audit")
            stage = "emit"
            record_stage(args.out, stage, completed)
            E.main(emit_args)
            completed.append("emit")
        stage = "validate"
        result = L.load_json(os.path.join(args.out, "result.json"))
        if not isinstance(result, dict):
            raise ValueError("missing or invalid result.json")
        if args.stage == "validate":
            completed = result.get("execution", {}).get("completed_stages", completed)
        _, task = S.pick_task_text(args.input)
        contract, _ = S.read_case(S.pick_case_file(args.input), task)
        external = (args.stage == "validate" and contract.get("output_contract_source") == "default"
                    and "outputs" not in result and isinstance(result.get("deliverables"), list))
        issues = [] if external else E.validate_delivery(result, contract, args.out)
        issues.extend(review_delivery(result, contract, args, external))
        if external:
            status = "partial" if issues else result.get("status", "success")
            print(json.dumps({"case_id": result.get("case_id"), "status": status, "issues": issues}, ensure_ascii=False))
            return 0 if status == "success" else 1
        if args.stage == "validate" and result.get("version_and_boundaries", {}).get("audit_verdict") in (
            "ready", "needs_revision", "blocked",
        ):
            # Validate the audit that produced the delivery, even if work/audit.json
            # has since been regenerated. Older deliveries may have a copied report.
            audit = (result["version_and_boundaries"].get("audit_inputs")
                     or L.load_json(os.path.join(args.out, "audit.json")) or {})
            plan = L.load_json(os.path.join(args.work, "output_plan.json")) or {}
            draft, _ = E.read_draft(args.work, plan)
            if E.audit_inputs_changed(audit, draft, args.work, args.input):
                issues.append({"stage": "audit", "kind": "stale_audit",
                               "message": "draft, companion, evidence or cited source differs from its audited version"})
            from pdf_sources import audit_pdf
            rows = (L.load_json(os.path.join(args.work, "evidence.json")) or {}).get("rows", [])
            cited = set(audit.get("document_eids") or [r["eid"] for r in rows if r.get("cited_in_draft")])
            from claim_scope import required_evidence
            cited = required_evidence(rows, cited)
            issues.extend({"stage": "audit", "kind": "invalid_pdf_source", **issue}
                          for issue in audit_pdf(rows, cited, args.input, args.work))
        if issues:
            previous = result.get("execution", {}).get("issues", [])
            issues = previous + [issue for issue in issues if issue not in previous]
            stage = "audit" if any(issue["stage"] == "audit" for issue in issues) else stage
            record_stage(args.out, stage, completed, issues)
            return 1
        return 0 if result["status"] == "success" else 1
    except Exception as error:
        issue = {
            "stage": stage, "kind": type(error).__name__, "message": str(error),
            "file": getattr(error, "filename", None),
            "traceback": traceback.format_exc(limit=8),
        }
        if not external:
            try:
                record_stage(args.out, stage, completed, [issue])
            except OSError as write_error:
                print("could not write result.json: " + str(write_error), file=sys.stderr)
        print(json.dumps({"status": "partial", "stage": stage, "error": str(error)}, ensure_ascii=False),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
