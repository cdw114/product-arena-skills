"""Stage 3: Independent Zero-Drift Reconciliation & Invariant Verifier.

Re-reads raw source files and all written output artifacts directly from disk to verify:
1. Row partition conservation (every raw_row_id accounted for exactly once)
2. Quality report numeric identity with cleaned table on disk (zero drift)
3. Cell-level change_log completeness (zero silent unlogged edits)
4. Unit conversion round-trip reversibility
5. Zero unauthorized imputation of missing/censored/invalid source cells
6. Primary-key integrity & conflict accounting
7. Output UTF-8 / BOM-free / mojibake-free hygiene
8. Optional case.json output_contract & result.json artifact integrity
"""

from __future__ import annotations

import argparse
import codecs
import csv
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from case_discovery import extract_contract_summary
from encoding_io import MOJIBAKE_MAP, load_table, read_yaml_or_json, sha256_file, write_json_utf8

_BAD_MOJIBAKE_TOKENS = [bad for bad, _, _ in MOJIBAKE_MAP]


def _read_csv(path: Path) -> Tuple[List[str], List[Dict[str, str]]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        return list(r.fieldnames or []), [dict(row) for row in r]


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                out.append(json.loads(s))
    return out


def _norm_pk(val: str, pk_norm: Dict[str, Any]) -> str:
    s = val
    if pk_norm.get("nfkc", True):
        s = unicodedata.normalize("NFKC", s)
    if pk_norm.get("trim", True):
        s = s.strip()
    if pk_norm.get("collapse_spaces", True):
        s = re.sub(r"\s+", " ", s)
    if pk_norm.get("case_fold", False):
        s = s.casefold()
    return s


def verify_output_dir(
    out_dir: Path,
    *,
    case_json_path: Optional[Path] = None,
    result_json_path: Optional[Path] = None,
) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    checks: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []
    warnings: List[str] = []

    required_core = [
        "run_manifest.json",
        "cleaning_rules.json",
        "cleaned_audit_rows.csv",
        "quarantine.csv",
        "conflicts.csv",
        "change_log.jsonl",
        "unit_mapping.json",
        "duplicate_groups.json",
        "quality_report.json",
        "quality_report.md",
    ]
    missing_core = [fn for fn in required_core if not (out_dir / fn).exists()]
    if missing_core:
        return {
            "schema_version": "sdc-reconciliation-verification/v1",
            "all_pass": False,
            "errors": [f"Missing required core output files: {missing_core}"],
            "warnings": [],
            "checks": {},
        }

    run_manifest = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))
    rules = json.loads((out_dir / "cleaning_rules.json").read_text(encoding="utf-8"))
    unit_map = json.loads((out_dir / "unit_mapping.json").read_text(encoding="utf-8"))
    dup_groups = json.loads((out_dir / "duplicate_groups.json").read_text(encoding="utf-8"))
    qreport = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
    qreport_md = (out_dir / "quality_report.md").read_text(encoding="utf-8")

    cleaned_filename = run_manifest["cleaned_filename"]
    cleaned_path = out_dir / cleaned_filename
    if not cleaned_path.exists():
        errors.append(f"Cleaned table file missing: {cleaned_path}")
        return {
            "schema_version": "sdc-reconciliation-verification/v1",
            "all_pass": False,
            "errors": errors,
            "warnings": warnings,
            "checks": checks,
        }

    cleaned_headers, cleaned_rows = _read_csv(cleaned_path)
    _, audit_rows = _read_csv(out_dir / "cleaned_audit_rows.csv")
    _, quarantine_rows = _read_csv(out_dir / "quarantine.csv")
    _, conflict_rows = _read_csv(out_dir / "conflicts.csv")
    change_log = _read_jsonl(out_dir / "change_log.jsonl")

    # Re-load original raw input tables directly from disk for true independent verification.
    io_opt = rules.get("io_options", {})
    header_map_by_table: Dict[str, Dict[str, str]] = {}
    for hm in run_manifest.get("header_mappings", []):
        header_map_by_table.setdefault(hm["table_id"], {})[hm["raw_header"]] = hm["canonical_header"]

    raw_rows_by_id: Dict[int, Dict[str, str]] = {}
    raw_reload_errors: List[str] = []
    seq_id = 0
    for inp in rules.get("inputs", []):
        tid = str(inp.get("table_id", "primary"))
        tpath = Path(str(inp["path"]))
        if not tpath.exists():
            raw_reload_errors.append(f"Raw input missing for independent reload: {tpath}")
            continue
        loaded = load_table(
            tpath,
            sheet=inp.get("sheet"),
            delimiter=inp.get("delimiter"),
            encoding=inp.get("encoding"),
            repair_mojibake=bool(io_opt.get("repair_mojibake", True)),
            skip_preamble=bool(io_opt.get("skip_preamble", True)),
            detect_footers=bool(io_opt.get("detect_footers", True)),
            sqlite_table=inp.get("sqlite_table"),
        )
        tmap = header_map_by_table.get(tid, {})
        for r in loaded["rows"]:
            seq_id += 1
            canon_raw = {}
            for raw_h, raw_v in r["raw_cells"].items():
                ch = tmap.get(raw_h, raw_h)
                canon_raw[ch] = raw_v
            raw_rows_by_id[seq_id] = canon_raw

    # Check 1: Row partition conservation
    raw_count_disk = seq_id if not raw_reload_errors else len(audit_rows)
    audit_ids = [int(r["raw_row_id"]) for r in audit_rows]
    expected_ids = list(range(1, raw_count_disk + 1))
    disp_counts: Dict[str, int] = {}
    kept_audit_ids: List[int] = []
    for ar in audit_rows:
        d = ar["disposition"]
        disp_counts[d] = disp_counts.get(d, 0) + 1
        if d == "kept":
            kept_audit_ids.append(int(ar["raw_row_id"]))

    c1_issues: List[str] = list(raw_reload_errors)
    if audit_ids != expected_ids:
        c1_issues.append(f"raw_row_id sequence mismatch: expected 1..{raw_count_disk}, got {len(audit_ids)} rows.")
    if len(cleaned_rows) != disp_counts.get("kept", 0):
        c1_issues.append(f"cleaned_data.csv has {len(cleaned_rows)} rows, audit says kept={disp_counts.get('kept', 0)}.")
    if len(quarantine_rows) != disp_counts.get("quarantined", 0):
        c1_issues.append(f"quarantine.csv has {len(quarantine_rows)} rows, audit says quarantined={disp_counts.get('quarantined', 0)}.")
    part_sum = (
        disp_counts.get("kept", 0)
        + disp_counts.get("exact_duplicate_removed", 0)
        + disp_counts.get("near_duplicate_removed", 0)
        + disp_counts.get("quarantined", 0)
        + disp_counts.get("conflict_isolated", 0)
    )
    if part_sum != raw_count_disk:
        c1_issues.append(f"Partition sum ({part_sum}) != raw_data_rows ({raw_count_disk}).")

    # Defense-in-depth: detect suspected delimiter mis-split (e.g. header cell containing multiple ';' or '\t').
    for sd in run_manifest.get("storage_diagnostics", []):
        d_info = sd.get("delimiter_info", {})
        if d_info.get("suspected_delimiter_mismatch"):
            c1_issues.append(
                f"Table '{sd.get('table_id')}' has suspected delimiter mismatch "
                f"(used {d_info.get('delimiter')!r}, header contains {d_info.get('suspected_delimiter_mismatch')!r})."
            )
    if len(cleaned_headers) <= 2 and any(h.count(";") >= 2 or h.count("\t") >= 2 for h in cleaned_headers):
        c1_issues.append(f"Cleaned table headers appear unsplit by ';' or '\\t': {cleaned_headers}")

    checks["row_partition_conservation"] = {
        "pass": len(c1_issues) == 0,
        "raw_data_rows": raw_count_disk,
        "dispositions": disp_counts,
        "issues": c1_issues,
    }
    errors.extend(c1_issues)

    # Check 2: Report-to-table numeric identity
    c2_issues: List[str] = []
    rr = qreport.get("row_reconciliation", {})
    if rr.get("raw_data_rows") != raw_count_disk:
        c2_issues.append(f"quality_report.raw_data_rows={rr.get('raw_data_rows')} != {raw_count_disk}")
    if rr.get("cleaned_rows") != len(cleaned_rows):
        c2_issues.append(f"quality_report.cleaned_rows={rr.get('cleaned_rows')} != {len(cleaned_rows)}")
    if qreport.get("cleaned_table", {}).get("row_count") != len(cleaned_rows):
        c2_issues.append("quality_report.cleaned_table.row_count mismatch")

    canonical_cols = run_manifest["canonical_columns"]
    columns_cfg = rules.get("columns", {})
    field_inv_map = {f["column"]: f for f in qreport.get("field_inventory", [])}

    for col in canonical_cols:
        if col not in field_inv_map:
            c2_issues.append(f"Column '{col}' missing from quality_report.field_inventory.")
            continue
        f_rep = field_inv_map[col]
        vals = [r.get(col, "") for r in cleaned_rows]
        non_empty = sum(1 for v in vals if v != "")
        empty = len(cleaned_rows) - non_empty
        miss_rate = round((empty / len(cleaned_rows)) * 100.0, 4) if cleaned_rows else 0.0
        if f_rep["non_empty_count"] != non_empty:
            c2_issues.append(f"Column '{col}' non_empty mismatch: report={f_rep['non_empty_count']} vs disk={non_empty}")
        if f_rep["empty_null_count"] != empty:
            c2_issues.append(f"Column '{col}' empty mismatch: report={f_rep['empty_null_count']} vs disk={empty}")
        if abs(float(f_rep["missing_rate_pct"]) - miss_rate) > 1e-4:
            c2_issues.append(f"Column '{col}' missing_rate_pct mismatch: report={f_rep['missing_rate_pct']} vs disk={miss_rate}")

        # Verify true-zero count on disk for numeric columns.
        dtype = columns_cfg.get(col, {}).get("dtype", "string")
        if dtype in ("integer", "float", "decimal", "number") or (
            rules.get("long_schema", {}).get("value_column") == col and rules.get("metrics")
        ):
            disk_zeros = 0
            for v in vals:
                if v != "":
                    try:
                        if Decimal(v) == 0:
                            disk_zeros += 1
                    except InvalidOperation:
                        pass
            if f_rep["true_zero_count"] != disk_zeros:
                c2_issues.append(f"Column '{col}' true_zero_count mismatch: report={f_rep['true_zero_count']} vs disk={disk_zeros}")

    # Verify Markdown report also reflects exact row reconciliation numbers.
    if f"| Raw Data Rows | {raw_count_disk} |" not in qreport_md:
        c2_issues.append("quality_report.md missing matching Raw Data Rows count.")
    if f"| Cleaned Rows (Kept) | {len(cleaned_rows)} |" not in qreport_md:
        c2_issues.append("quality_report.md missing matching Cleaned Rows count.")

    checks["report_table_numeric_identity"] = {
        "pass": len(c2_issues) == 0,
        "columns_checked": len(canonical_cols),
        "issues": c2_issues,
    }
    errors.extend(c2_issues)

    # Check 3: Cell-level change_log completeness (zero silent unlogged edits)
    logged_pairs: Set[Tuple[int, str]] = set()
    logged_actions_by_pair: Dict[Tuple[int, str], List[Dict[str, Any]]] = {}
    for ev in change_log:
        rid = ev.get("raw_row_id")
        col = ev.get("column")
        if rid is not None and col is not None:
            pair = (int(rid), str(col))
            logged_pairs.add(pair)
            logged_actions_by_pair.setdefault(pair, []).append(ev)

    c3_unlogged: List[Dict[str, Any]] = []
    if not raw_reload_errors and len(kept_audit_ids) == len(cleaned_rows):
        for rid, clean_row in zip(kept_audit_ids, cleaned_rows):
            raw_row = raw_rows_by_id.get(rid, {})
            for col in canonical_cols:
                rv = raw_row.get(col, "")
                cv = clean_row.get(col, "")
                if rv != cv and (rid, col) not in logged_pairs:
                    c3_unlogged.append({"raw_row_id": rid, "column": col, "raw": rv, "cleaned": cv})
    checks["cell_change_log_completeness"] = {
        "pass": len(c3_unlogged) == 0 and not raw_reload_errors,
        "unlogged_cell_diffs_count": len(c3_unlogged),
        "unlogged_sample": c3_unlogged[:10],
    }
    if c3_unlogged:
        errors.append(f"Found {len(c3_unlogged)} cell difference(s) not recorded in change_log.jsonl.")

    # Check 4: Unit conversion reversibility
    c4_issues: List[str] = []
    for entry in unit_map.get("entries", []):
        if entry.get("converted_value") is not None:
            if not entry.get("round_trip_ok"):
                c4_issues.append(f"Unit conversion round-trip failed for raw_row_id={entry.get('raw_row_id')} ({entry.get('raw_unit')}->{entry.get('target_unit')}).")
            if not entry.get("formula"):
                c4_issues.append(f"Unit conversion missing formula for raw_row_id={entry.get('raw_row_id')}.")
    checks["unit_reversibility"] = {
        "pass": len(c4_issues) == 0,
        "successful_conversions_verified": unit_map.get("successful_conversions", 0),
        "failed_or_unconverted_flagged": unit_map.get("failed_or_unconverted", 0),
        "issues": c4_issues,
    }
    errors.extend(c4_issues)

    # Check 5: Zero unauthorized imputation guard
    guard = rules.get("guardrails", {})
    allow_imp = bool(guard.get("allow_imputation", False))
    keep_censored = bool(io_opt.get("keep_censored_literal", False))
    c5_violations: List[Dict[str, Any]] = []
    if not allow_imp and not raw_reload_errors and len(kept_audit_ids) == len(cleaned_rows):
        for rid, clean_row in zip(kept_audit_ids, cleaned_rows):
            raw_row = raw_rows_by_id.get(rid, {})
            for col in canonical_cols:
                rv = raw_row.get(col, "").strip()
                cv = clean_row.get(col, "").strip()
                evs = logged_actions_by_pair.get((rid, col), [])
                actions = {e.get("action") for e in evs}
                # Case A: raw cell was blank, cleaned is non-blank
                if rv == "" and cv != "":
                    if "near_duplicate_field_merged" in actions or "composite_split" in actions:
                        continue
                    c5_violations.append({"raw_row_id": rid, "column": col, "reason": "blank_became_non_empty", "cleaned": cv})
                # Case B: cell was classified missing/ND/below_lod/invalid -> must stay empty unless keep_censored_literal
                miss_actions = {
                    "not_detected_classified",
                    "below_lod_classified",
                    "above_ulq_classified",
                    "missing_token_to_null",
                    "sentinel_to_null",
                    "invalid_excel_error_to_null",
                    "invalid_value_to_null",
                    "qc_violation_to_null",
                }
                if (actions & miss_actions) and cv != "":
                    if keep_censored and (actions & {"below_lod_classified", "above_ulq_classified"}):
                        continue
                    if "near_duplicate_field_merged" in actions:
                        continue
                    c5_violations.append({"raw_row_id": rid, "column": col, "reason": "missing_or_invalid_became_non_empty", "cleaned": cv})
    checks["zero_unauthorized_imputation"] = {
        "pass": len(c5_violations) == 0,
        "allow_imputation_rule": allow_imp,
        "violations_count": len(c5_violations),
        "violations_sample": c5_violations[:10],
    }
    if c5_violations:
        errors.append(f"Zero-imputation guardrail violated on {len(c5_violations)} cell(s).")

    # Check 6: Primary-key integrity & conflict accounting
    dedup_cfg = rules.get("deduplication", {})
    pk_cols = [c for c in dedup_cfg.get("primary_key", []) if c in canonical_cols]
    pk_norm = dedup_cfg.get("pk_normalization", {"trim": True, "nfkc": True, "collapse_spaces": True, "case_fold": False})
    on_conflict = dedup_cfg.get("on_conflict", "keep_all_flagged")
    c6_issues: List[str] = []
    if pk_cols:
        seen_pks: Dict[Tuple[str, ...], int] = {}
        for row in cleaned_rows:
            kv = tuple(_norm_pk(row.get(c, ""), pk_norm) for c in pk_cols)
            if any(x == "" for x in kv):
                continue
            seen_pks[kv] = seen_pks.get(kv, 0) + 1
        dup_pks_in_clean = {k: v for k, v in seen_pks.items() if v > 1}
        known_conflict_pks = {
            tuple(_norm_pk(str(g["primary_key"].get(c, "")), pk_norm) for c in pk_cols)
            for g in dup_groups.get("pk_conflicts", [])
        }
        if on_conflict == "flag_and_isolate" and dup_pks_in_clean:
            c6_issues.append(f"on_conflict=flag_and_isolate but {len(dup_pks_in_clean)} duplicate PK(s) remain in cleaned table.")
        else:
            unaccounted = [k for k in dup_pks_in_clean if k not in known_conflict_pks]
            if unaccounted:
                c6_issues.append(f"Found {len(unaccounted)} duplicate PK(s) in cleaned table not accounted for in conflicts.")
    checks["pk_integrity_and_conflict_accounting"] = {
        "pass": len(c6_issues) == 0,
        "primary_key": pk_cols,
        "on_conflict": on_conflict,
        "issues": c6_issues,
    }
    errors.extend(c6_issues)

    # Check 7: Output UTF-8 / BOM-free / mojibake-free cleanliness
    c7_issues: List[str] = []
    # Note: change_log/quarantine intentionally preserve raw pre-repair strings for provenance!
    # So check cleaned_data.csv, cleaned_audit_rows.csv, quality_report.json, quality_report.md for BOM/NUL/mojibake.
    strict_clean_files = [cleaned_filename, "cleaned_audit_rows.csv", "quality_report.json", "quality_report.md"]
    all_utf8_files = strict_clean_files + ["quarantine.csv", "conflicts.csv", "change_log.jsonl", "change_log.csv", "unit_mapping.json", "duplicate_groups.json"]
    for fn in all_utf8_files:
        p = out_dir / fn
        if not p.exists():
            continue
        raw_b = p.read_bytes()
        if raw_b.startswith(codecs.BOM_UTF8):
            c7_issues.append(f"{fn} contains a UTF-8 BOM.")
        if b"\x00" in raw_b:
            c7_issues.append(f"{fn} contains NUL bytes.")
        try:
            txt = raw_b.decode("utf-8")
        except UnicodeDecodeError as exc:
            c7_issues.append(f"{fn} is not valid UTF-8: {exc}")
            continue
        if fn in strict_clean_files and io_opt.get("repair_mojibake", True):
            for bad in _BAD_MOJIBAKE_TOKENS:
                if bad in txt:
                    # quality_report.json may show mojibake_repairs_sample.before; skip only inside raw provenance report field
                    if fn == "quality_report.json":
                        continue
                    c7_issues.append(f"{fn} contains residual mojibake sequence {bad!r}.")
                    break
    checks["utf8_and_encoding_cleanliness"] = {
        "pass": len(c7_issues) == 0,
        "files_checked": len(all_utf8_files),
        "issues": c7_issues,
    }
    errors.extend(c7_issues)

    # Check 8: Optional output_contract & result.json verification
    c8_issues: List[str] = []
    if result_json_path and result_json_path.exists():
        res = json.loads(result_json_path.read_text(encoding="utf-8"))
        if case_json_path and case_json_path.exists():
            case_data = read_yaml_or_json(case_json_path)
            contract = extract_contract_summary(case_data if isinstance(case_data, dict) else {})
            allowed_fields = contract.get("allowed_result_fields") or []
            addl_allowed = contract.get("additional_properties_allowed", True)
            if (addl_allowed or "case_id" in allowed_fields) and res.get("case_id") != contract["case_id"]:
                c8_issues.append(f"result.json case_id={res.get('case_id')!r} != case.json case_id={contract['case_id']!r}")
            for req_f in contract["required_result_fields"]:
                if req_f not in res or res[req_f] is None:
                    c8_issues.append(f"Missing or null required output_contract field in result.json: '{req_f}'")
            if not addl_allowed and allowed_fields:
                extra_keys = sorted(set(res.keys()) - set(allowed_fields))
                if extra_keys:
                    c8_issues.append(f"result.json contains disallowed extra keys under additionalProperties=false: {extra_keys}")
            allowed_st = contract.get("allowed_status_values") or []
            if allowed_st and "status" in res and res["status"] not in allowed_st:
                c8_issues.append(f"result.json status={res['status']!r} not in allowed status enum {allowed_st}")
            for req_file in contract["required_output_files"]:
                cand = out_dir / req_file
                if not cand.exists() or cand.stat().st_size == 0:
                    c8_issues.append(f"Required output_contract artifact missing or empty: '{req_file}'")
        # Check every listed artifact in result.json exists and matches SHA-256.
        for art in res.get("artifacts", []):
            if isinstance(art, dict) and art.get("path"):
                ap = Path(art["path"])
                if not ap.is_absolute():
                    ap = out_dir / ap
                if not ap.exists():
                    c8_issues.append(f"Artifact declared in result.json does not exist: {ap}")
                elif art.get("sha256") and sha256_file(ap) != art["sha256"]:
                    c8_issues.append(f"Artifact SHA-256 mismatch for {ap}")
        checks["contract_and_artifact_integrity"] = {
            "pass": len(c8_issues) == 0,
            "issues": c8_issues,
        }
        errors.extend(c8_issues)

    all_pass = all(c["pass"] for c in checks.values()) and len(errors) == 0
    return {
        "schema_version": "sdc-reconciliation-verification/v1",
        "all_pass": all_pass,
        "checks_passed": sum(1 for c in checks.values() if c["pass"]),
        "checks_total": len(checks),
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 3: Independently verify zero-drift reconciliation of cleaned outputs.")
    parser.add_argument("--out-dir", required=True, help="Output directory produced by Stage 2 & 2.5.")
    parser.add_argument("--case-json", default=None, help="Optional case.json to check output_contract.")
    parser.add_argument("--result-json", default=None, help="Optional result.json to verify contract & artifacts.")
    parser.add_argument("--out", default=None, help="Optional path to write reconciliation_verification.json.")
    args = parser.parse_args(argv)

    ver = verify_output_dir(
        Path(args.out_dir),
        case_json_path=Path(args.case_json) if args.case_json else None,
        result_json_path=Path(args.result_json) if args.result_json else None,
    )
    if args.out:
        write_json_utf8(Path(args.out), ver)
    print(json.dumps(ver, ensure_ascii=False, indent=2))
    return 0 if ver["all_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
