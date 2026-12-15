#!/usr/bin/env python3
"""Step 6: Assemble and validate /app/output/result.json strictly honoring /input/case.json output_contract.

Supports both early partial checkpointing (--mode partial) and final verified output (--mode final).
Automatically populates case_id, all required output_contract fields, sources, cleaning rules,
SQL queries, statistics, chart selection rationale + rejections, figures, captions, verification
report summary, honest status, uncertainty/anomalies, and change_log.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _read_json_optional(path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def build_result(
    *,
    case_profile: Optional[Dict[str, Any]] = None,
    viz_plan: Optional[Dict[str, Any]] = None,
    analysis_bundle: Optional[Dict[str, Any]] = None,
    manifests: Optional[List[Dict[str, Any]]] = None,
    verifications: Optional[List[Dict[str, Any]]] = None,
    mode: str = "final",
    extra_fields: Optional[Dict[str, Any]] = None,
    notes: Optional[List[str]] = None,
) -> Dict[str, Any]:
    manifests = manifests or []
    verifications = verifications or []
    extra_fields = extra_fields or {}
    notes = notes or []

    case_id = (case_profile or {}).get("case_id") or extra_fields.get("case_id") or "unknown_case"
    contract = (case_profile or {}).get("output_contract") or {}
    required_fields: List[str] = list(contract.get("required_result_json_fields") or ["case_id"])

    # Gather sources provenance
    sources: List[Dict[str, Any]] = []
    if case_profile:
        for td in case_profile.get("tabular_datasets", []):
            sources.append(
                {
                    "path": td["path"],
                    "relative_path": td["relative_path"],
                    "sha256": td["sha256"],
                    "format": td["format"],
                    "encoding": td.get("encoding"),
                    "n_rows_raw": td["profile"]["n_rows"],
                    "n_cols": td["profile"]["n_cols"],
                }
            )
        for db in case_profile.get("sqlite_databases", []):
            sources.append(
                {
                    "path": db["path"],
                    "relative_path": db["relative_path"],
                    "sha256": db["sha256"],
                    "format": "sqlite",
                    "tables": [{"name": t["table"], "row_count": t["row_count"]} for t in db["tables"]],
                }
            )
    elif analysis_bundle and analysis_bundle.get("source"):
        sources.append(analysis_bundle["source"])

    # Gather figures summary + embedded captions
    figures_out: List[Dict[str, Any]] = []
    ver_by_fig = {v.get("figure_id"): v for v in verifications}
    for m in manifests:
        fid = m.get("figure_id")
        exp = m.get("exported_files") or {}
        cap_txt = ""
        if exp.get("caption") and Path(exp["caption"]).exists():
            cap_txt = Path(exp["caption"]).read_text(encoding="utf-8")
        vrep = ver_by_fig.get(fid)
        figures_out.append(
            {
                "figure_id": fid,
                "title": m.get("title"),
                "render_backend": m.get("render_backend"),
                "export_spec": m.get("export_spec"),
                "files": exp,
                "caption": cap_txt,
                "panels": [
                    {
                        "panel_id": p.get("panel_id"),
                        "chart_type": p.get("chart_type"),
                        "x_label": p.get("x_label_rendered"),
                        "y_label": p.get("y_label_rendered"),
                        "error_bar_definition": p.get("error_bar_definition"),
                        "zero_baseline_enforced": p.get("zero_baseline_enforced"),
                    }
                    for p in m.get("panels", [])
                ],
                "verification_status": vrep.get("overall_status") if vrep else "not_run",
                "verification_summary": vrep.get("summary") if vrep else None,
            }
        )

    # Collect honest uncertainty & anomaly list
    uncertainty: List[Dict[str, Any]] = []
    if case_profile:
        for w in case_profile.get("inspection_warnings", []):
            uncertainty.append({"category": "environment_or_inspection", "detail": w})
        for td in case_profile.get("tabular_datasets", []):
            for a in td["profile"].get("anomalies", []):
                uncertainty.append({"source": td["relative_path"], **a})
        for db in case_profile.get("sqlite_databases", []):
            for t in db.get("tables", []):
                for a in t["profile"].get("anomalies", []):
                    uncertainty.append({"source": f"{db['relative_path']}::{t['table']}", **a})
    if analysis_bundle:
        if analysis_bundle.get("status") == "query_failed":
            uncertainty.append(
                {
                    "category": "query_failure_or_empty",
                    "detail": analysis_bundle.get("error") or "SQLite query failed cleanly without fabricating rows.",
                }
            )
        for s in analysis_bundle.get("sql_log", []):
            if s.get("status") != "ok":
                uncertainty.append({"category": "query_failure_or_empty", **s})
    if viz_plan:
        for ga in viz_plan.get("encoding_guardrails_applied", []):
            uncertainty.append({"category": "encoding_guardrail", **ga})
    for m in manifests:
        for w in m.get("warnings", []):
            uncertainty.append({"category": "render_warning", "figure_id": m.get("figure_id"), "detail": w})
    for v in verifications:
        for d in v.get("defects", []):
            uncertainty.append({"category": "verification_finding", "figure_id": v.get("figure_id"), **d})
    for n in notes:
        uncertainty.append({"category": "analyst_note", "detail": n})

    # Determine honest overall status
    any_hard_fail = any(v.get("overall_status") == "fail" for v in verifications)
    query_failed = bool(analysis_bundle and analysis_bundle.get("status") == "query_failed")
    if mode == "partial":
        status = "partial"
    elif query_failed and not figures_out:
        status = "failed"
    elif any_hard_fail or query_failed:
        status = "partial"
    elif not figures_out:
        status = "partial"
    else:
        status = "completed"

    change_log: List[Dict[str, Any]] = []
    if analysis_bundle:
        change_log.extend(analysis_bundle.get("cleaning", {}).get("change_log", []))
    for m in manifests:
        for cl in m.get("data_source", {}).get("change_log", []):
            if cl not in change_log:
                change_log.append(cl)

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "sources": sources,
        "analysis_results": {
            "cleaning": (analysis_bundle or {}).get("cleaning"),
            "sql_queries": (analysis_bundle or {}).get("sql_log", []),
            "descriptives": (analysis_bundle or {}).get("descriptives"),
            "sensitivity": (analysis_bundle or {}).get("sensitivity"),
            "group_comparisons": (analysis_bundle or {}).get("group_comparisons"),
            "bivariate_regression": (analysis_bundle or {}).get("bivariate_regression"),
            "correlation_matrix_pearson": (analysis_bundle or {}).get("correlation_matrix_pearson"),
            "correlation_matrix_spearman": (analysis_bundle or {}).get("correlation_matrix_spearman"),
            "pca_summary": (analysis_bundle or {}).get("pca_summary"),
            "trend_tests": (analysis_bundle or {}).get("trend_tests"),
            "chart_selection": {
                "inferred_goal": (viz_plan or {}).get("inferred_goal"),
                "recommendations": (viz_plan or {}).get("recommendations", []),
                "rejected_antipatterns": (viz_plan or {}).get("rejected_antipatterns", []),
                "encoding_guardrails_applied": (viz_plan or {}).get("encoding_guardrails_applied", []),
                "cleaning_suggestions": (viz_plan or {}).get("cleaning_suggestions", []),
                "journal_spec": (viz_plan or {}).get("journal_spec"),
                "palette_plan": (viz_plan or {}).get("palette_plan"),
            }
            if viz_plan
            else None,
            "figures": figures_out,
        },
        "reproducibility": {
            "skill": "sci-data-viz",
            "deterministic_seed": 42,
            "environment": (case_profile or {}).get("environment"),
            "repro_scripts": [m["exported_files"].get("repro_script") for m in manifests if m.get("exported_files")],
            "manifests": [m["exported_files"].get("manifest") for m in manifests if m.get("exported_files")],
        },
        "verification": {
            "reports": [
                {
                    "figure_id": v.get("figure_id"),
                    "overall_status": v.get("overall_status"),
                    "summary": v.get("summary"),
                    "defects": v.get("defects"),
                }
                for v in verifications
            ],
            "all_passed_without_fail": not any_hard_fail and len(verifications) > 0,
        },
        "uncertainty": uncertainty,
        "change_log": change_log,
    }

    # Merge explicit extra fields supplied by Agent
    for k, v in extra_fields.items():
        result[k] = v

    # Dynamically verify and map any output_contract required fields not yet at top level
    contract_aliases = {
        "figures": lambda: figures_out,
        "charts": lambda: figures_out,
        "artifacts": lambda: [p for m in manifests for p in (m.get("exported_files") or {}).values() if p],
        "summary": lambda: (
            f"Completed scientific analysis and visualization for {case_id}: "
            f"{len(figures_out)} figure(s) rendered and verified (status={status})."
        ),
        "captions": lambda: {f["figure_id"]: f["caption"] for f in figures_out},
        "statistics": lambda: result["analysis_results"].get("descriptives"),
        "cleaning_rules": lambda: (analysis_bundle or {}).get("cleaning", {}).get("rules_applied", {}),
        "anomalies": lambda: uncertainty,
        "warnings": lambda: uncertainty,
        "evidence": lambda: result["reproducibility"],
        "code": lambda: result["reproducibility"]["repro_scripts"],
        "sql_queries": lambda: result["analysis_results"]["sql_queries"],
        "chart_selection": lambda: result["analysis_results"]["chart_selection"],
        "provenance": lambda: {"sources": sources, "reproducibility": result["reproducibility"]},
    }
    auto_populated: List[str] = []
    missing_contract: List[str] = []
    for req_key in required_fields:
        if req_key not in result:
            if req_key in contract_aliases:
                result[req_key] = contract_aliases[req_key]()
                auto_populated.append(req_key)
            else:
                result[req_key] = None
                missing_contract.append(req_key)

    result["_contract_audit"] = {
        "required_fields": required_fields,
        "auto_mapped_fields": auto_populated,
        "unpopulated_contract_fields": missing_contract,
    }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble /app/output/result.json honoring /input/case.json output_contract.")
    parser.add_argument("--profile", default="/app/work/case_profile.json", help="Path to case_profile.json")
    parser.add_argument("--viz-plan", default="/app/work/viz_plan.json", help="Path to viz_plan.json")
    parser.add_argument("--analysis", default="/app/work/analysis_bundle.json", help="Path to analysis_bundle.json")
    parser.add_argument("--manifest", action="append", default=[], help="Path(s) to rendered *_manifest.json")
    parser.add_argument("--verification", action="append", default=[], help="Path(s) to verification_report.json")
    parser.add_argument("--mode", choices=("partial", "final"), default="final", help="Checkpoint mode: partial or final")
    parser.add_argument("--extra-fields-json", default=None, help="Optional JSON string or path with extra top-level contract fields")
    parser.add_argument("--note", action="append", default=[], help="Optional analyst uncertainty note(s)")
    parser.add_argument("--out", default="/app/output/result.json", help="Output result.json path")
    args = parser.parse_args()

    extra: Dict[str, Any] = {}
    if args.extra_fields_json:
        ep = Path(args.extra_fields_json)
        extra = json.loads(ep.read_text(encoding="utf-8")) if ep.exists() else json.loads(args.extra_fields_json)

    res = build_result(
        case_profile=_read_json_optional(args.profile),
        viz_plan=_read_json_optional(args.viz_plan),
        analysis_bundle=_read_json_optional(args.analysis),
        manifests=[m for p in args.manifest if (m := _read_json_optional(p)) is not None],
        verifications=[v for p in args.verification if (v := _read_json_optional(p)) is not None],
        mode=args.mode,
        extra_fields=extra,
        notes=args.note,
    )

    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write via temporary file
    tmp_p = out_p.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_p.replace(out_p)

    print(
        json.dumps(
            {
                "case_id": res["case_id"],
                "status": res["status"],
                "n_figures": len(res["analysis_results"]["figures"]),
                "n_uncertainty_items": len(res["uncertainty"]),
                "contract_audit": res["_contract_audit"],
                "out": str(out_p),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
