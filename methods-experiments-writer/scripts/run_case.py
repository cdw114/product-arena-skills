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


def record_stage(out, stage, completed, issues=None):
    path = os.path.join(out, "result.json")
    result = L.load_json(path) or {
        "case_id": None, "outputs": {}, "sources": [], "uncertainty": [],
        "change_log": {"steps": []}, "fact_source_map": [],
    }
    result["generated_at"] = E.utcnow()
    result["status"] = "partial"
    result["status_detail"] = "%s %s" % (stage, "failed" if issues else "in progress")
    if "status" in result["outputs"]:
        result["outputs"]["status"] = "partial"
    result["execution"] = {
        "stage": stage, "state": "failed" if issues else "running",
        "completed_stages": list(completed), "issues": issues or [],
    }
    E.save_result(out, result)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", required=True, choices=("prepare", "finalize", "validate"))
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--extra-text")
    ap.add_argument("--docx", choices=("auto", "none"), default="auto")
    ap.add_argument("--only-contract", action="store_true")
    args = ap.parse_args(argv)
    args.input, args.work, args.out = map(os.path.abspath, (args.input, args.work, args.out))
    completed = []
    stage = "initialize"
    try:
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
            audit_rc = A.main(["--draft", draft, "--work", args.work, "--input", args.input, "--strict"])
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
        issues = E.validate_delivery(result, contract, args.out)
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
                               "message": "draft, evidence or cited PDF changed after the delivered audit"})
            from pdf_sources import audit_pdf
            rows = (L.load_json(os.path.join(args.work, "evidence.json")) or {}).get("rows", [])
            cited = {r["eid"] for r in rows if r.get("cited_in_draft")}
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
        try:
            record_stage(args.out, stage, completed, [issue])
        except OSError as write_error:
            print("could not write result.json: " + str(write_error), file=sys.stderr)
        print(json.dumps({"status": "partial", "stage": stage, "error": str(error)}, ensure_ascii=False),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
