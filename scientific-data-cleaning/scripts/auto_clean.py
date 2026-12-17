"""One-command zero-handwritten-rule end-to-end scientific data cleaning orchestrator (`auto-clean`).

Chains:
  Stage 0  discover_case (multi-source CSV/TSV/JSON/XLSX multi-sheet/SQLite multi-table + typeof() audit)
  Stage 1  compile_rules(..., smart_infer=True) + optional --rules-override + strict validation
  Stage 2  clean_engine.execute_cleaning (deterministic audited cleaning, zero silent imputation)
  Stage 2.5 cleaning_diagnostics.build_before_after_summary + quality_report.build_quality_report
  Stage 2.6 cleaning_diagnostics.render_diagnostics_plots (pure-stdlib SVG + optional matplotlib PNG)
           + cleaning_diagnostics.generate_reproduce_script (standalone reproduce_cleaning.py)
  Stage 3-4 result_packager.package_result + 8-gate independent disk reconciliation verification
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import case_discovery  # noqa: E402
import clean_engine  # noqa: E402
import cleaning_diagnostics  # noqa: E402
import quality_report  # noqa: E402
import result_packager  # noqa: E402
import rule_compiler  # noqa: E402
from encoding_io import read_yaml_or_json, write_json_utf8  # noqa: E402


def _deep_merge_dict(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dict(out[k], v)
        else:
            out[k] = v
    return out


def _apply_rules_override(base_rules: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-merge a compact (10-25 line) rules_override.json onto compiled cleaning_rules.json
    without ever wiping untouched columns, metrics, sentinels, or workorder checks.
    """
    merged = json.loads(json.dumps(base_rules))
    replace_lists = bool(override.get("replace_lists", False))

    for k, v in override.items():
        if k == "replace_lists":
            continue
        if k == "columns" and isinstance(v, dict):
            cols = merged.setdefault("columns", {})
            # Build case-insensitive & alias lookup to avoid duplicate phantom columns.
            alias_to_canon: Dict[str, str] = {}
            for cname, cspec in cols.items():
                alias_to_canon[cname.strip().lower()] = cname
                for a in cspec.get("aliases", []):
                    alias_to_canon[str(a).strip().lower()] = cname
            for raw_col, col_patch in v.items():
                if not isinstance(col_patch, dict):
                    continue
                target_col = alias_to_canon.get(str(raw_col).strip().lower(), str(raw_col))
                if target_col not in cols:
                    rule_compiler._merge_column_spec(cols, target_col, col_patch)
                else:
                    cols[target_col] = _deep_merge_dict(cols[target_col], col_patch)
                # Normalize declared sentinels to strings and clear them from suspected_sentinels.
                if "sentinels" in col_patch and isinstance(cols[target_col].get("sentinels"), list):
                    norm_s = [str(x) for x in cols[target_col]["sentinels"]]
                    cols[target_col]["sentinels"] = list(dict.fromkeys(norm_s))
                    declared_floats = set()
                    for s_tok in norm_s:
                        try:
                            declared_floats.add(float(s_tok))
                        except ValueError:
                            pass
                    if cols[target_col].get("suspected_sentinels"):
                        cols[target_col]["suspected_sentinels"] = [
                            sv
                            for sv in cols[target_col]["suspected_sentinels"]
                            if str(sv) not in norm_s and (not isinstance(sv, (int, float)) or float(sv) not in declared_floats)
                        ]
        elif k == "metrics" and isinstance(v, dict):
            mets = merged.setdefault("metrics", {})
            for mname, mpatch in v.items():
                if not isinstance(mpatch, dict):
                    continue
                if mname not in mets:
                    rule_compiler._merge_metric_spec(mets, str(mname), mpatch)
                else:
                    mets[mname] = _deep_merge_dict(mets[mname], mpatch)
        elif k == "deduplication" and isinstance(v, dict):
            dedup = merged.setdefault("deduplication", {})
            patch_d = dict(v)
            mode_raw = patch_d.pop("mode", None)
            if mode_raw is not None:
                mlow = str(mode_raw).strip().lower()
                if mlow in ("drop_exact", "drop", "deduplicate", "dedup", "drop_duplicates"):
                    patch_d.setdefault("drop_exact_duplicates", True)
                    patch_d.setdefault("keyless_duplicate_policy", "drop")
                elif mlow in ("preserve_keyless", "flag_and_preserve", "flag_and_preserve_with_sensitivity", "preserve"):
                    patch_d.setdefault("drop_exact_duplicates", False)
                    patch_d.setdefault("keyless_duplicate_policy", "flag_and_preserve_with_sensitivity")
                elif mlow in ("keep_all", "none", "off"):
                    patch_d.setdefault("drop_exact_duplicates", False)
                    patch_d.setdefault("merge_consistent_near_duplicates", False)
                    patch_d.setdefault("keyless_duplicate_policy", "keep_all")
            merged["deduplication"] = _deep_merge_dict(dedup, patch_d)
        elif k == "sentinels" and isinstance(v, dict):
            sent = merged.setdefault("sentinels", {})
            for sk, sv in v.items():
                if isinstance(sv, list) and isinstance(sent.get(sk), list) and not replace_lists:
                    combined = [str(x) for x in sent[sk]] + [str(x) for x in sv]
                    sent[sk] = list(dict.fromkeys(combined))
                elif isinstance(sv, list):
                    sent[sk] = [str(x) for x in sv]
                else:
                    sent[sk] = sv
        elif k == "composite_splits":
            items = [v] if isinstance(v, dict) else (list(v) if isinstance(v, list) else [])
            norm_items = [rule_compiler.normalize_composite_split(x) for x in items if isinstance(x, dict)]
            if replace_lists:
                merged["composite_splits"] = norm_items
            else:
                existing = list(merged.get("composite_splits") or [])
                for it in norm_items:
                    if it not in existing:
                        existing.append(it)
                merged["composite_splits"] = existing
        elif k == "cross_checks":
            items = [v] if isinstance(v, dict) else (list(v) if isinstance(v, list) else [])
            norm_items = [rule_compiler.normalize_cross_check(x) for x in items if isinstance(x, dict)]
            if replace_lists:
                merged["cross_checks"] = norm_items
            else:
                existing = list(merged.get("cross_checks") or [])
                for it in norm_items:
                    if it not in existing:
                        existing.append(it)
                merged["cross_checks"] = existing
        elif k == "custom_unit_factors":
            items = [v] if isinstance(v, dict) else (list(v) if isinstance(v, list) else [])
            if replace_lists:
                merged["custom_unit_factors"] = items
            else:
                existing = list(merged.get("custom_unit_factors") or [])
                for it in items:
                    if it not in existing:
                        existing.append(it)
                merged["custom_unit_factors"] = existing
        elif isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge_dict(merged[k], v)
        else:
            merged[k] = v

    return merged


def run_auto_clean(
    input_dir: Path,
    out_dir: Path,
    work_dir: Optional[Path] = None,
    *,
    case_json_path: Optional[Path] = None,
    task_md_path: Optional[Path] = None,
    rules_override_path: Optional[Path] = None,
    extra_fields_path: Optional[Path] = None,
    primary_table: Optional[str] = None,
    drop_keyless_duplicates: Optional[bool] = None,
    emit_plots: bool = True,
    partial_reasons: Optional[List[str]] = None,
) -> Tuple[int, Dict[str, Any]]:
    input_dir = Path(input_dir).resolve()
    out_dir = Path(out_dir).resolve()
    work_dir = Path(work_dir).resolve() if work_dir else (out_dir.parent / "work")
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    # Stage 0: Discover inputs, storage/SQLite typeof() faults, and output_contract.
    manifest = case_discovery.discover_case(
        input_dir=input_dir,
        case_json_path=Path(case_json_path) if case_json_path else None,
        task_md_path=Path(task_md_path) if task_md_path else None,
    )
    manifest_path = work_dir / "case_manifest.json"
    write_json_utf8(manifest_path, manifest)
    case_discovery.write_initial_partial_result(manifest, out_dir / "result.json")

    resolved_case_json: Optional[Path] = None
    if case_json_path and Path(case_json_path).exists():
        resolved_case_json = Path(case_json_path)
    elif manifest.get("case_json_path") and Path(str(manifest["case_json_path"])).exists():
        resolved_case_json = Path(str(manifest["case_json_path"]))

    # Stage 1: Smart rule compilation + optional user override + strict validation.
    rules = rule_compiler.compile_rules(
        manifest_path=manifest_path,
        smart_infer=True,
        primary_table=primary_table,
        drop_keyless_duplicates=drop_keyless_duplicates,
    )
    if rules_override_path and Path(rules_override_path).exists():
        override_obj = read_yaml_or_json(Path(rules_override_path))
        if not isinstance(override_obj, dict):
            return 2, {"ok": False, "error": f"--rules-override must be a JSON/YAML object: {rules_override_path}"}
        rules = _apply_rules_override(rules, override_obj)

    rules_path = work_dir / "cleaning_rules.json"
    write_json_utf8(rules_path, rules)
    val = rule_compiler.validate_rules(rules)
    if not val["valid"]:
        return 2, {
            "ok": False,
            "stage": "compile_rules_validation",
            "errors": val["errors"],
            "warnings": val["warnings"],
            "rules_path": str(rules_path),
        }

    # Stage 2: Execute deterministic cleaning pipeline.
    clean_manifest = clean_engine.execute_cleaning(rules, out_dir=out_dir, work_dir=work_dir)

    # Stage 2.5: Zero-drift before/after summary + quality report (JSON + Markdown).
    before_after = cleaning_diagnostics.build_before_after_summary(out_dir)
    qrep = quality_report.build_quality_report(out_dir)

    # Stage 2.6: Cleaning quality diagnostic chart(s) + standalone reproduce_cleaning.py.
    extra_warnings: List[str] = []
    plot_info: Dict[str, Any] = {"svg": None, "png": None, "png_status": "skipped"}
    if emit_plots:
        plot_info = cleaning_diagnostics.render_diagnostics_plots(
            out_dir,
            before_after,
            work_dir=work_dir,
            emit_png=True,
        )
        if plot_info["png"] is None and plot_info["png_status"] not in ("ok", "disabled"):
            extra_warnings.append(
                f"Diagnostics PNG skipped ({plot_info['png_status']}); pure-stdlib vector chart saved to `{plot_info['svg']}`."
            )

    repro_path = cleaning_diagnostics.generate_reproduce_script(
        out_dir,
        scripts_dir=_SCRIPTS_DIR,
        case_json_path=resolved_case_json,
    )

    # Stage 3 & 4: Contract-compliant result.json + independent 8-gate reconciliation verification.
    extra_fields = None
    if extra_fields_path and Path(extra_fields_path).exists():
        loaded_extra = read_yaml_or_json(Path(extra_fields_path))
        if isinstance(loaded_extra, dict):
            extra_fields = loaded_extra

    pkg = result_packager.package_result(
        out_dir,
        case_json_path=resolved_case_json,
        extra_fields=extra_fields,
        partial_reasons=partial_reasons,
        extra_warnings=extra_warnings,
        work_dir=work_dir,
    )

    ok = bool(pkg["final_verification"]["all_pass"] and pkg["output_contract_check"]["contract_satisfied"])
    summary: Dict[str, Any] = {
        "ok": ok,
        "status": pkg["status"],
        "case_id": pkg["case_id"],
        "cleaned_table": clean_manifest["cleaned_filename"],
        "row_reconciliation": qrep["row_reconciliation"],
        "keyless_duplicate_policy": qrep.get("keyless_duplicate_policy"),
        "skipped_sheets_count": len(clean_manifest.get("skipped_sheets", [])),
        "skipped_tables_count": len(clean_manifest.get("skipped_tables", [])),
        "inferred_rules_count": len(clean_manifest.get("inferred_rules_audit", [])),
        "manual_review_items": qrep["manual_review_summary"]["total_items"],
        "before_after_summary": str(out_dir / "before_after_summary.json"),
        "diagnostics_plots": plot_info,
        "reproduce_script": str(repro_path),
        "reconciliation_all_pass": pkg["final_verification"]["all_pass"],
        "checks_passed": pkg["final_verification"]["checks_passed"],
        "checks_total": pkg["final_verification"]["checks_total"],
        "output_contract_satisfied": pkg["output_contract_check"]["contract_satisfied"],
        "synthesized_custom_fields": pkg.get("synthesized_custom_fields", []),
        "contract_review_hint": pkg.get("contract_review_hint"),
        "warnings": pkg.get("warnings", []),
        "result_path": pkg["result_path"],
        "rules_path": str(rules_path),
    }
    return (0 if ok else 2), summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="One-command zero-handwritten-rule end-to-end scientific data cleaning (`auto-clean`)."
    )
    parser.add_argument("--input-dir", default="/input", help="Input directory containing raw tables/dictionary/case.json.")
    parser.add_argument("--out", "--out-dir", dest="out_dir", required=True, help="Output directory (e.g. /app/output).")
    parser.add_argument("--work", "--work-dir", dest="work_dir", default=None, help="Work directory (e.g. /app/work).")
    parser.add_argument("--case-json", default=None, help="Optional explicit path to case.json.")
    parser.add_argument("--task-md", default=None, help="Optional explicit path to task.md.")
    parser.add_argument("--rules-override", default=None, help="Optional JSON/YAML rule override merged over compiled rules.")
    parser.add_argument("--extra-fields", default=None, help="Optional JSON file with custom result.json contract fields.")
    parser.add_argument("--primary-table", default=None, help="Optional explicit SQLite table or XLSX sheet name.")
    dup_grp = parser.add_mutually_exclusive_group()
    dup_grp.add_argument("--drop-keyless-duplicates", action="store_true", help="Force dropping exact duplicate rows even without an ID column.")
    dup_grp.add_argument("--preserve-keyless-duplicates", action="store_true", help="Force preserving keyless exact duplicate rows with sensitivity comparison.")
    parser.add_argument("--no-plots", action="store_true", help="Skip generating cleaning diagnostic SVG/PNG charts.")
    parser.add_argument("--partial-reason", action="append", default=None, help="Optional honest limitation forcing partial status.")
    args = parser.parse_args(argv)

    drop_keyless: Optional[bool] = None
    if args.drop_keyless_duplicates:
        drop_keyless = True
    elif args.preserve_keyless_duplicates:
        drop_keyless = False

    rc, summary = run_auto_clean(
        input_dir=Path(args.input_dir),
        out_dir=Path(args.out_dir),
        work_dir=Path(args.work_dir) if args.work_dir else None,
        case_json_path=Path(args.case_json) if args.case_json else None,
        task_md_path=Path(args.task_md) if args.task_md else None,
        rules_override_path=Path(args.rules_override) if args.rules_override else None,
        extra_fields_path=Path(args.extra_fields) if args.extra_fields else None,
        primary_table=args.primary_table,
        drop_keyless_duplicates=drop_keyless,
        emit_plots=not args.no_plots,
        partial_reasons=args.partial_reason,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
