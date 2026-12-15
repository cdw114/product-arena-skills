"""Stage 4: Build and verify /app/output/result.json conforming to case.json output_contract.

Never fabricates missing data or scores. Populates exact provenance, SHA-256 checksums,
honest status, uncertainties, manual-review items, and reconciliation verification results.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from __init__ import SKILL_NAME, SKILL_VERSION
from case_discovery import extract_contract_summary
from encoding_io import read_yaml_or_json, sha256_file, write_json_utf8
from verify_reconciliation import verify_output_dir


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def package_result(
    out_dir: Path,
    *,
    case_json_path: Optional[Path] = None,
    out_result_path: Optional[Path] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
    partial_reasons: Optional[List[str]] = None,
) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    out_result_path = Path(out_result_path) if out_result_path else (out_dir / "result.json")

    run_manifest = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))
    qreport = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
    dup_groups = json.loads((out_dir / "duplicate_groups.json").read_text(encoding="utf-8"))
    unit_map = json.loads((out_dir / "unit_mapping.json").read_text(encoding="utf-8"))

    # Run independent zero-drift verification before finalizing result.json.
    ver = verify_output_dir(out_dir, case_json_path=case_json_path)
    write_json_utf8(out_dir / "reconciliation_verification.json", ver)

    case_data: Dict[str, Any] = {}
    if case_json_path and case_json_path.exists():
        loaded_case = read_yaml_or_json(case_json_path)
        if isinstance(loaded_case, dict):
            case_data = loaded_case
    contract = extract_contract_summary(case_data)
    case_id = contract["case_id"] if case_data else run_manifest.get("case_id", "standalone_case")

    cleaned_filename = run_manifest["cleaned_filename"]
    artifact_candidates = [
        (cleaned_filename, "cleaned_table"),
        ("cleaned_audit_rows.csv", "row_provenance_audit"),
        ("quality_report.json", "quality_report_json"),
        ("quality_report.md", "quality_report_markdown"),
        ("cleaning_rules.json", "externalized_rules"),
        ("change_log.jsonl", "cell_change_log_jsonl"),
        ("change_log.csv", "cell_change_log_csv"),
        ("unit_mapping.json", "unit_conversion_mapping"),
        ("duplicate_groups.json", "duplicate_and_conflict_groups"),
        ("quarantine.csv", "quarantined_rows"),
        ("conflicts.csv", "pk_conflict_rows"),
        ("cell_audit_summary.json", "cell_semantic_audit"),
        ("run_manifest.json", "reproducibility_manifest"),
        ("reconciliation_verification.json", "reconciliation_verification"),
    ]

    artifacts: List[Dict[str, Any]] = []
    for fname, role in artifact_candidates:
        fp = out_dir / fname
        if fp.exists():
            artifacts.append(
                {
                    "path": fname,
                    "role": role,
                    "size_bytes": fp.stat().st_size,
                    "sha256": sha256_file(fp),
                }
            )

    # Honest uncertainties & limitations.
    uncertainties: List[str] = []
    limitations: List[str] = list(partial_reasons or [])

    if qreport["downstream_readiness"]["data_granularity"] == "published_aggregate_table":
        uncertainties.append(
            "Input tables are published aggregate table transcriptions; no population statistics were inferred and "
            "no missing/invalid source values were imputed."
        )
    mr_by_issue = qreport["manual_review_summary"]["by_issue"]
    for issue, cnt in sorted(mr_by_issue.items()):
        uncertainties.append(f"{cnt} record(s) flagged with `{issue}` requiring source-level verification or adjudication.")

    empty_inputs = [inp for inp in run_manifest["inputs"] if inp.get("empty_status") in ("empty_file", "empty_no_header")]
    if empty_inputs:
        limitations.append(f"{len(empty_inputs)} input table(s) were empty or had no parseable header.")

    if not ver["all_pass"]:
        status = "failed"
        limitations.append("Independent reconciliation verification failed: " + "; ".join(ver["errors"]))
    elif limitations:
        status = "partial"
    else:
        status = "completed"

    rr = qreport["row_reconciliation"]
    summary_text = (
        f"Cleaned {rr['raw_data_rows']} raw data row(s) -> {rr['cleaned_rows']} kept row(s) in `{cleaned_filename}` "
        f"(exact_dup_removed={rr['exact_duplicate_removed']}, near_dup_removed={rr['near_duplicate_removed']}, "
        f"quarantined={rr['quarantined_rows']}, conflict_isolated={rr['conflict_isolated_rows']}); "
        f"unit conversions={unit_map['successful_conversions']} ok / {unit_map['failed_or_unconverted']} unconverted; "
        f"audit events={qreport['change_log_summary']['total_events']}; "
        f"reconciliation_all_pass={ver['all_pass']}."
    )

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "generated_at_utc": _utc_now(),
        "summary": summary_text,
        "cleaned_table": cleaned_filename,
        "row_reconciliation": rr,
        "quality_report": "quality_report.json",
        "quality_report_markdown": "quality_report.md",
        "cleaning_rules": "cleaning_rules.json",
        "change_log": "change_log.jsonl",
        "unit_mapping": "unit_mapping.json",
        "duplicate_groups": "duplicate_groups.json",
        "quarantine": "quarantine.csv",
        "conflicts": "conflicts.csv",
        "change_records": {
            "total_events": qreport["change_log_summary"]["total_events"],
            "by_stage": qreport["change_log_summary"]["by_stage"],
            "by_action": qreport["change_log_summary"]["by_action"],
            "log_file": "change_log.jsonl",
        },
        "quality_summary": {
            "field_count": len(qreport["field_inventory"]),
            "unit_conversions_ok": unit_map["successful_conversions"],
            "unit_conversions_failed": unit_map["failed_or_unconverted"],
            "all_unit_round_trips_ok": unit_map["all_conversions_round_trip_ok"],
            "deduplication": dup_groups["counts"],
            "manual_review_count": qreport["manual_review_summary"]["total_items"],
            "manual_review_by_issue": mr_by_issue,
        },
        "downstream_readiness": qreport["downstream_readiness"],
        "reconciliation_verification": {
            "all_pass": ver["all_pass"],
            "checks_passed": ver["checks_passed"],
            "checks_total": ver["checks_total"],
            "report_file": "reconciliation_verification.json",
        },
        "sources": run_manifest["inputs"],
        "uncertainty": uncertainties,
        "limitations": limitations,
        "manual_review_items": qreport["manual_review_summary"]["items"],
        "reproducibility": qreport["reproducibility"],
        "artifacts": artifacts,
    }

    # Map common output_contract alias fields cleanly if case.json expects alternate key names.
    alias_value_map: Dict[str, Any] = {
        "cleaned_data": cleaned_filename,
        "cleaned_csv": cleaned_filename,
        "cleaned_file": cleaned_filename,
        "cleaned_path": cleaned_filename,
        "output_table": cleaned_filename,
        "report": "quality_report.md",
        "quality_report_path": "quality_report.json",
        "data_quality_report": "quality_report.md",
        "rules": "cleaning_rules.json",
        "rules_file": "cleaning_rules.json",
        "audit_log": "change_log.jsonl",
        "changelog": "change_log.jsonl",
        "exceptions": qreport["manual_review_summary"]["items"],
        "anomalies": qreport["manual_review_summary"]["items"],
        "manual_review": qreport["manual_review_summary"]["items"],
        "verification": result["reconciliation_verification"],
        "reconciliation": rr,
        "uncertainties": uncertainties,
        "provenance": run_manifest["inputs"],
        "provenance_sha256": {inp["path"]: inp["sha256"] for inp in run_manifest["inputs"]},
        "summary_metrics": result["quality_summary"],
    }
    for req_field in contract["required_result_fields"]:
        if req_field not in result and req_field in alias_value_map:
            result[req_field] = alias_value_map[req_field]

    # Merge any explicit case-specific extra fields provided by the executing Agent.
    if extra_fields:
        for k, v in extra_fields.items():
            result[k] = v

    # Audit output_contract coverage honestly (exclude out_result_path itself since it is written next).
    missing_fields = [f for f in contract["required_result_fields"] if f not in result or result[f] is None]
    missing_files = [
        fn
        for fn in contract["required_output_files"]
        if fn != out_result_path.name and (not (out_dir / fn).exists() or (out_dir / fn).stat().st_size == 0)
    ]
    result["output_contract_check"] = {
        "case_json_present": bool(case_data),
        "required_fields_count": len(contract["required_result_fields"]),
        "missing_fields": missing_fields,
        "required_files_count": len(contract["required_output_files"]),
        "missing_files": missing_files,
        "contract_satisfied": len(missing_fields) == 0 and len(missing_files) == 0,
    }
    if not result["output_contract_check"]["contract_satisfied"] and result["status"] == "completed":
        result["status"] = "partial"
        result["limitations"].append(
            f"Unfulfilled output_contract items: missing_fields={missing_fields}, missing_files={missing_files}"
        )

    write_json_utf8(out_result_path, result)

    # Final post-write verification including result.json itself.
    final_ver = verify_output_dir(out_dir, case_json_path=case_json_path, result_json_path=out_result_path)
    write_json_utf8(out_dir / "reconciliation_verification.json", final_ver)
    return {
        "result_path": str(out_result_path),
        "status": result["status"],
        "case_id": case_id,
        "output_contract_check": result["output_contract_check"],
        "final_verification": final_ver,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 4: Package and verify /app/output/result.json.")
    parser.add_argument("--out-dir", required=True, help="Output directory containing cleaned artifacts.")
    parser.add_argument("--case-json", default=None, help="Optional path to /input/case.json.")
    parser.add_argument("--out-result", default=None, help="Path for result.json (default <out-dir>/result.json).")
    parser.add_argument("--extra-fields", default=None, help="Optional JSON file with custom contract fields to merge.")
    parser.add_argument("--partial-reason", action="append", default=None, help="Honest limitation string forcing partial status.")
    args = parser.parse_args(argv)

    extra = None
    if args.extra_fields:
        extra = read_yaml_or_json(Path(args.extra_fields))
        if not isinstance(extra, dict):
            raise ValueError("--extra-fields must point to a JSON object.")

    out = package_result(
        Path(args.out_dir),
        case_json_path=Path(args.case_json) if args.case_json else None,
        out_result_path=Path(args.out_result) if args.out_result else None,
        extra_fields=extra,
        partial_reasons=args.partial_reason,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    ok = out["final_verification"]["all_pass"] and out["output_contract_check"]["contract_satisfied"]
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
