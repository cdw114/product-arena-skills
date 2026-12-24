"""Independent 8-gate read-only disk verifier with independent row/unit/arithmetic checks and full replay parity."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import statistics
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from cleaner import normalize_dtype
from io_probe import (
    digest_file,
    encode_canonical,
    has_bad_control_or_replacement,
    has_residual_mojibake,
    loads_strict,
    read_json,
    repair_mojibake_text,
    require,
    safe_rel_path,
)
from reporter import compose_extra_files, compose_report
from units import canonicalize_unit, convert_decimal

PHASES = ["ingest", "clean", "report"]
MODULES = ["io_probe.py", "cleaner.py", "reporter.py"]
CODE_FILES = ["io_probe.py", "units.py", "cleaner.py", "reporter.py", "visual_qc.py", "verify.py", "pipeline.py", "bind.py"]
_RAW_MISSING_TOKENS = {
    "", "na", "n/a", "nr", "n/r", "null", "none", "nan", "-", "--", "—", "nd", "n.d.", "not detected",
    "non-detect", "nondetect", "undetected", "<lod", "<loq", "bdl", "blq", "below lod", "below loq",
    "#div/0!", "#n/a", "#value!", "#ref!", "#name?", "#num!", "#null!",
}


def fingerprint(obj: Any) -> str:
    return hashlib.sha256(encode_canonical(obj).encode("utf-8")).hexdigest()


def dir_hashes(root: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel_parts = p.relative_to(root).parts
        if "__pycache__" in rel_parts and p.suffix == ".pyc":
            continue
        require(not p.is_symlink(), f"Forbidden symlink in checkpoint: {p}")
        if p.is_file():
            out[p.relative_to(root).as_posix()] = digest_file(p)
    return out


def expected_headers_from_plan(plan: Dict[str, Any]) -> List[str]:
    """Deterministic sorted header hint list shared by ingest execution and ingest checkpoint signature."""
    exp: Set[str] = set()
    for cn, cs in (plan.get("columns") or {}).items():
        exp.add(str(cn))
        if isinstance(cs, dict):
            for a in cs.get("aliases") or []:
                exp.add(str(a))
    for k in (plan.get("deduplication") or {}).get("primary_key") or []:
        exp.add(str(k))
    ls = plan.get("long_schema") or {}
    for k in ("metric_column", "value_column", "unit_column"):
        if ls.get(k):
            exp.add(str(ls[k]))
    return sorted(exp)


def stage_configs(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    ingest_cfg = {"sources": plan["sources"], "expected_headers": expected_headers_from_plan(plan)}
    clean_cfg = {k: v for k, v in plan.items() if k != "report_options"}
    report_cfg = {
        "case_id": plan["case_id"],
        "basis": plan["basis"],
        "columns": plan.get("columns", {}),
        "report_options": plan.get("report_options", {}),
        "allow_empty_output": plan.get("allow_empty_output", False),
    }
    return [ingest_cfg, clean_cfg, report_cfg]


def stage_signature(idx: int, prev_sig: str, cfg: Dict[str, Any], state: Dict[str, Any]) -> str:
    extra_m = ("visual_qc.py",) if idx == 2 else ()
    code_sub = {k: state["code"][k] for k in ("pipeline.py", "io_probe.py", "units.py", MODULES[idx], *extra_m) if k in state["code"]}
    return fingerprint(
        {
            "prev": prev_sig,
            "cfg": cfg,
            "code": code_sub,
            "env": state["environment"],
            "case_id": state["case_id"],
            "inputs": state["inputs"] if idx == 0 else None,
            "rule_sources": state.get("rule_sources") if idx >= 1 else None,
        }
    )


def _close(a: float, b: float, label: str) -> None:
    require(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-10), f"Arithmetic recomputation mismatch for {label}: {a} vs {b}")


def validate_run(run_dir: Path, *, inputs_root: Optional[Path] = None, internal: bool = False) -> Dict[str, Any]:
    """Run all 8 independent disk verification gates; raises ValueError on any inconsistency or tampering."""
    state = read_json(run_dir / "state.json")
    plan = read_json(run_dir / "plan.json")
    checks: Dict[str, Any] = {}

    # Gate 1: Checkpoint hash chain, rule_sources hashes, & immutable code integrity
    require(state["plan_sha256"] == digest_file(run_dir / "plan.json") and state["case_id"] == plan["case_id"], "plan.json or case_id altered.")
    require(dir_hashes(run_dir / "code") == state["code"], "Snapshot code/ altered.")
    require([s["phase"] for s in state["steps"]] == PHASES, f"Incomplete phases: {[s['phase'] for s in state['steps']]}")
    sig = "start"
    for idx, (step, cfg) in enumerate(zip(state["steps"], stage_configs(plan))):
        require(step.get("complete") is True, f"Stage {step['phase']} not marked complete.")
        require(stage_signature(idx, sig, cfg, state) == step["signature"], f"Dependency signature mismatch at {step['phase']}.")
        require(dir_hashes(run_dir / step["phase"]) == step["outputs"], f"Output file hash mismatch at {step['phase']}.")
        sig = fingerprint([step["signature"], step["outputs"]])
    if not internal:
        require(state.get("phase") == "finished", "Run is not finalized.")
        for fn, h in (state.get("final") or {}).items():
            require(digest_file(run_dir / fn) == h, f"Finalized file altered: {fn}")
    checks["checkpoint_and_code_integrity"] = {"pass": True}

    # Gate 2: Raw input & rule_sources SHA-256 provenance + snapshot row counts
    catalog = read_json(run_dir / "ingest" / "catalog.json")
    for tag, spec in plan["sources"].items():
        require(state["inputs"][tag] == catalog[tag]["sha256"], f"Input SHA mismatch for {tag}")
        if inputs_root is not None:
            require(state["inputs"][tag] == digest_file(safe_rel_path(inputs_root, spec["file"])), f"Raw source modified on disk: {tag}")
        snap = read_json(run_dir / "ingest" / f"{tag}.rows.json")
        require(len(snap) == catalog[tag]["row_count"], f"Snapshot length mismatch for {tag}")
    if inputs_root is not None:
        for r_rel, r_sha in (state.get("rule_sources") or {}).items():
            require(r_sha == digest_file(safe_rel_path(inputs_root, r_rel)), f"Rule source file modified on disk: {r_rel}")
        for r_rel, c_sha in (plan.get("compiled_rule_hashes") or {}).items():
            require(c_sha == digest_file(safe_rel_path(inputs_root, str(r_rel))), f"Auto-compiled plan rule source hash mismatch on disk: {r_rel}")
    checks["input_provenance"] = {"pass": True, "sources_checked": len(plan["sources"]), "rule_sources_checked": len(state.get("rule_sources") or {}), "raw_disk_checked": inputs_root is not None}

    # Gate 3: Independent row partition conservation & cross-file reconciliation (catches F01 & D03!)
    qsum = read_json(run_dir / "clean" / "quality_summary.json")
    qrep = read_json(run_dir / "report" / "quality_report.json")
    out_cols = list(qsum["output_columns"])
    cleaned_csv = run_dir / "clean" / qsum["cleaned_filename"]
    cleaned_json = run_dir / "clean" / "cleaned_rows.json"
    with cleaned_csv.open("r", encoding="utf-8", newline="") as fh:
        csv_rows = list(csv.DictReader(fh))
    json_rows = read_json(cleaned_json)
    with (run_dir / "clean" / "row_decisions.csv").open("r", encoding="utf-8", newline="") as fh:
        dec_rows = list(csv.DictReader(fh))
    with (run_dir / "clean" / "conflicts.csv").open("r", encoding="utf-8", newline="") as fh:
        conf_rows = list(csv.DictReader(fh))
    with (run_dir / "clean" / "quarantine.csv").open("r", encoding="utf-8", newline="") as fh:
        quar_rows = list(csv.DictReader(fh))

    expected_raw = sum(catalog[t]["row_count"] for t in plan["stack"])
    seen_dec_ids: Set[str] = set()
    disp_cnt = {"kept": 0, "exact_duplicate_removed": 0, "duplicate_superseded": 0, "conflict_isolated": 0, "quarantined": 0}
    for dr in dec_rows:
        rid = dr["row_id"]
        require(rid not in seen_dec_ids, f"Duplicate row_id in row_decisions.csv: {rid}")
        seen_dec_ids.add(rid)
        d = dr["disposition"]
        require(d in disp_cnt, f"Unknown disposition: {d}")
        disp_cnt[d] += 1
    require(len(dec_rows) == expected_raw == sum(disp_cnt.values()), "Row partition sum mismatch vs stacked inputs.")
    require(len(csv_rows) == len(json_rows) == disp_cnt["kept"] == qrep["cleaned_table"]["row_count"], "Cleaned row count mismatch.")
    require(len(quar_rows) == disp_cnt["quarantined"], "quarantine.csv row count mismatch.")
    rr = qrep["row_reconciliation"]
    require(rr["raw_data_rows"] == expected_raw, f"row_reconciliation.raw_data_rows drift: {rr['raw_data_rows']} vs {expected_raw}")
    require(rr["cleaned_rows"] == disp_cnt["kept"], f"row_reconciliation.cleaned_rows drift: {rr['cleaned_rows']} vs {disp_cnt['kept']}")
    require(rr["exact_duplicate_removed"] == disp_cnt["exact_duplicate_removed"], "row_reconciliation.exact_duplicate_removed drift.")
    require(rr.get("superseded_duplicate_removed", 0) == disp_cnt["duplicate_superseded"], "row_reconciliation.superseded_duplicate_removed drift.")
    require(rr["conflict_isolated_rows"] == disp_cnt["conflict_isolated"], f"row_reconciliation.conflict_isolated_rows drift: {rr['conflict_isolated_rows']} vs {disp_cnt['conflict_isolated']}")
    require(rr["quarantined_rows"] == disp_cnt["quarantined"], f"row_reconciliation.quarantined_rows drift: {rr['quarantined_rows']} vs {disp_cnt['quarantined']}")
    require(len(conf_rows) == rr["conflicts_exported_total"] and len(conf_rows) >= disp_cnt["conflict_isolated"], f"conflicts.csv rows ({len(conf_rows)}) inconsistent with conflict counts.")
    for cr, jr in zip(csv_rows, json_rows):
        for c in out_cols:
            require(str(cr.get(c, "")) == str(jr.get(c, "")), f"CSV/JSON cell mismatch in column {c}")
    checks["row_partition_conservation"] = {"pass": True, "raw": expected_raw, **disp_cnt, "conflicts_exported": len(conf_rows)}

    # Gate 4: Independent stdlib arithmetic recomputation (wide numeric + per-metric long stats)
    for c in out_cols:
        vals = [str(r.get(c, "")) for r in csv_rows]
        non_empty = [v for v in vals if v != ""]
        rep_c = qrep["column_stats"][c]
        require(rep_c["non_null_count"] == len(non_empty), f"Non-null mismatch for {c}")
        require(rep_c["null_count"] == len(csv_rows) - len(non_empty), f"Null mismatch for {c}")
        if "mean" in rep_c and rep_c["mean"] is not None:
            valid_nums = [float(cr[c]) for cr, jr in zip(csv_rows, json_rows) if (jr.get("_cell_status") or {}).get(c) in ("valid_numeric", "true_zero") and cr.get(c, "") != ""]
            require(len(valid_nums) == rep_c.get("valid_point_count", len(valid_nums)), f"Valid point count mismatch for {c}")
            _close(statistics.mean(valid_nums), rep_c["mean"], f"{c}.mean")
            _close(statistics.median(valid_nums), rep_c["median"], f"{c}.median")
            _close(min(valid_nums), rep_c["min"], f"{c}.min")
            _close(max(valid_nums), rep_c["max"], f"{c}.max")
            if len(valid_nums) > 1 and rep_c.get("sd") is not None:
                _close(statistics.stdev(valid_nums), rep_c["sd"], f"{c}.sd")
    long_val = (plan.get("long_schema") or {}).get("value_column")
    long_met = (plan.get("long_schema") or {}).get("metric_column")
    for m, ms in (qrep.get("metric_unit_stats") or {}).items():
        m_pts = [
            float(cr[long_val])
            for cr, jr in zip(csv_rows, json_rows)
            if (jr.get("_metric") or cr.get(long_met or "")) == m and (jr.get("_cell_status") or {}).get(long_val) in ("valid_numeric", "true_zero")
        ]
        require(len(m_pts) == ms["valid_point_count"], f"Metric {m} valid count drift.")
        if m_pts and ms.get("mean") is not None:
            _close(statistics.mean(m_pts), ms["mean"], f"metric[{m}].mean")
            _close(statistics.median(m_pts), ms["median"], f"metric[{m}].median")
    checks["report_table_numeric_identity"] = {"pass": True, "columns_recomputed": len(out_cols), "metrics_recomputed": len(qrep.get("metric_unit_stats") or {})}

    # Gate 5: Cell-level change_log completeness & zero unauthorized imputation (without false positives on unedited IDs or unit metadata!)
    events_by_cell: Dict[Any, List[Dict[str, Any]]] = {}
    cl_text = (run_dir / "clean" / "change_log.jsonl").read_text(encoding="utf-8")
    for line in cl_text.splitlines():
        if line.strip():
            ev = loads_strict(line)
            events_by_cell.setdefault((ev["row_id"], ev["column"]), []).append(ev)

    raw_by_rid: Dict[str, Dict[str, str]] = {}
    alias_to_canon: Dict[str, str] = {}
    unit_cols_set: Set[str] = set()
    if (plan.get("long_schema") or {}).get("unit_column"):
        unit_cols_set.add(str(plan["long_schema"]["unit_column"]))
    for cn, cs in (plan.get("columns") or {}).items():
        alias_to_canon[cn.strip().lower()] = cn
        for a in (cs.get("aliases") or []):
            alias_to_canon[str(a).strip().lower()] = cn
        if cs.get("unit_column"):
            unit_cols_set.add(str(cs["unit_column"]))
    for sp in plan.get("composite_splits") or []:
        if sp.get("unit_column"):
            unit_cols_set.add(str(sp["unit_column"]))
    for tag in plan["stack"]:
        for idx, rec in enumerate(read_json(run_dir / "ingest" / f"{tag}.rows.json"), 1):
            mapped = {alias_to_canon.get(k.strip().lower(), k): str(v) for k, v in rec["cells"].items()}
            raw_by_rid[f"{tag}:{idx}"] = mapped

    allow_imp = bool((plan.get("guardrails") or {}).get("allow_imputation", False))
    unlogged_diffs = 0
    unauth_imp = 0
    broken_chains = 0
    for jr in json_rows:
        rid = jr["_row_id"]
        raw_r = raw_by_rid[rid]
        row_metric = jr.get("_metric")
        for c in out_cols:
            cv = str(jr.get(c, ""))
            evs = events_by_cell.get((rid, c), [])
            if c not in raw_r:
                if evs:
                    if evs[0].get("before_value") != "" or evs[-1].get("after_value") != cv:
                        broken_chains += 1
                    for i in range(1, len(evs)):
                        if evs[i]["before_value"] != evs[i - 1]["after_value"]:
                            broken_chains += 1
                elif cv != "":
                    unlogged_diffs += 1
                continue
            rv = raw_r[c]
            if rv != cv and not evs:
                unlogged_diffs += 1
            if evs:
                if evs[0].get("before_value") != rv or evs[-1].get("after_value") != cv:
                    broken_chains += 1
                for i in range(1, len(evs)):
                    if evs[i]["before_value"] != evs[i - 1]["after_value"]:
                        broken_chains += 1
            # Check unauthorized imputation only on measurement columns (never false-positives on IDs or unit metadata)
            if not allow_imp and rv != cv and cv != "" and c not in unit_cols_set:
                col_cfg = (plan.get("columns") or {}).get(c, {})
                dt = normalize_dtype(col_cfg.get("type") if col_cfg.get("type") is not None else col_cfg.get("dtype"))
                is_meas = dt in ("number", "integer", "date", "datetime") or c == long_val
                if not is_meas:
                    continue
                col_sents = {str(x).strip().lower() for x in (plan.get("sentinels") or [])} | {str(x).strip().lower() for x in (col_cfg.get("sentinels") or [])}
                if c == long_val and row_metric:
                    col_sents |= {str(x).strip().lower() for x in (((plan.get("metrics") or {}).get(row_metric) or {}).get("sentinels") or [])}
                rlow = repair_mojibake_text(rv)[0].strip().lower()
                is_raw_censor = rlow.startswith(("<", ">", "≤", "≥")) or bool(re.match(r"^(?:lod|loq|dl|ql)\b", rlow))
                c_st = (jr.get("_cell_status") or {}).get(c, "")
                is_clean_censor = c_st in ("below_lod", "above_ulq", "above_uloq") and cv.strip().startswith(("<", ">", "≤", "≥"))
                if rlow in _RAW_MISSING_TOKENS or rlow in col_sents or (is_raw_censor and not is_clean_censor):
                    unauth_imp += 1
    require(unlogged_diffs == 0, f"Found {unlogged_diffs} unlogged cell edit(s) not in change_log.jsonl.")
    require(broken_chains == 0, f"Found {broken_chains} discontinuous event chain(s) in change_log.jsonl.")
    require(unauth_imp == 0, f"Found {unauth_imp} unauthorized imputation(s) while allow_imputation=False.")
    checks["change_log_and_zero_imputation"] = {"pass": True, "unlogged_diffs": 0, "broken_chains": 0, "unauthorized_imputations": 0}

    # Gate 6: Independent unit conversion round-trip re-verification
    unit_map = read_json(run_dir / "clean" / "unit_mapping.json")
    convs = list(unit_map.get("conversions", []))
    custom_factors = plan.get("custom_unit_factors") or []
    split_mw_by_col: Dict[str, Any] = {}
    for sp in plan.get("composite_splits") or []:
        if sp.get("molecular_weight_g_mol") is not None:
            for tc in sp.get("target_columns") or []:
                split_mw_by_col[tc] = sp.get("molecular_weight_g_mol")
    for conv in convs:
        c_col = conv["column"]
        c_met = conv.get("metric")
        col_cfg = (plan.get("columns") or {}).get(c_col, {})
        met_cfg = ((plan.get("metrics") or {}).get(c_met) or {}) if c_met else {}
        mw = met_cfg.get("molecular_weight_g_mol") if met_cfg.get("molecular_weight_g_mol") is not None else col_cfg.get("molecular_weight_g_mol")
        if mw is None:
            mw = split_mw_by_col.get(c_col)
        md = met_cfg.get("max_decimals") if met_cfg.get("max_decimals") is not None else col_cfg.get("max_decimals")
        is_width = bool(conv.get("is_interval_width", False))
        recalc = convert_decimal(
            Decimal(str(conv["raw_value"])),
            conv["from_unit"],
            conv["to_unit"],
            molecular_weight_g_mol=mw,
            custom_factors=custom_factors,
            max_decimals=md,
            is_interval_width=is_width,
        )
        require(recalc["ok"] and recalc["converted_str"] == str(conv["converted_value"]), f"Independent unit recomputation mismatch: {conv}")
        require(recalc["round_trip_ok"] is True and not recalc.get("rounding_to_zero_loss", False), f"Unit conversion failed independent round-trip or rounded non-zero to zero: {conv}")
    checks["unit_reversibility"] = {"pass": True, "conversions_independently_recomputed": len(convs)}

    # Gate 7: PK integrity checked directly against plan.json rules
    dedup_plan = plan.get("deduplication") or {}
    pk_cols = list(dedup_plan.get("primary_key") or [])
    norm_pk = bool(dedup_plan.get("normalize_key", False))
    if pk_cols and dedup_plan.get("mode") == "collapse" and (dedup_plan.get("on_conflict") or "flag_and_isolate") == "flag_and_isolate":
        seen_pks = set()
        for r in csv_rows:
            raw_k = tuple(r.get(c, "") for c in pk_cols)
            require(all(v != "" for v in raw_k), f"Empty PK leaked into cleaned CSV: {raw_k}")
            chk_k = (
                tuple(re.sub(r"\s+", " ", unicodedata.normalize("NFKC", v).strip()).casefold() for v in raw_k)
                if norm_pk
                else raw_k
            )
            require(chk_k not in seen_pks, f"Duplicate PK leaked into cleaned CSV: {raw_k}")
            seen_pks.add(chk_k)
    checks["pk_integrity"] = {"pass": True, "primary_key": pk_cols, "normalize_key": norm_pk}

    # Gate 8: UTF-8 no-BOM, zero NUL/replacement/control chars in cleaned CSV, zero mojibake in cleaned CSV, and byte-exact report parity (I02, I11, I12)
    csv_raw_b = cleaned_csv.read_bytes()
    require(not csv_raw_b.startswith(b"\xef\xbb\xbf"), "Unexpected UTF-8 BOM in cleaned CSV.")
    csv_txt = csv_raw_b.decode("utf-8")
    csv_ctrl = has_bad_control_or_replacement(csv_txt)
    require(not (csv_ctrl["nul"] or csv_ctrl["replacement"] or csv_ctrl["control"]), f"Bad control/NUL/replacement chars in cleaned CSV: {csv_ctrl}")
    require(not has_residual_mojibake(csv_txt), f"Residual mojibake in cleaned CSV: {has_residual_mojibake(csv_txt)}")

    dup_groups = read_json(run_dir / "clean" / "duplicate_groups.json")
    exp_doc, exp_md = compose_report(plan, catalog, qsum, unit_map, dup_groups, cleaned_csv, cleaned_json)
    for schema_fn in ("field_catalog.csv", "schema.sql"):
        sf_p = run_dir / "report" / schema_fn
        require(sf_p.is_file() and sf_p.stat().st_size > 0 and not sf_p.read_bytes().startswith(b"\xef\xbb\xbf"), f"Missing or BOM-polluted report schema artifact: {schema_fn}")
    vis_list = qrep.get("visual_charts")
    if vis_list is not None:
        require(isinstance(vis_list, list), "visual_charts in quality_report.json must be a list.")
        for vc_rel in vis_list:
            vc_p = (run_dir / "report" / str(vc_rel)).resolve()
            require(vc_p.is_relative_to((run_dir / "report").resolve()) and vc_p.is_file() and vc_p.stat().st_size > 64, f"Missing or empty visual chart: {vc_rel}")
            raw_hdr = vc_p.read_bytes()[:256]
            if str(vc_rel).lower().endswith(".png"):
                require(raw_hdr.startswith(b"\x89PNG\r\n\x1a\n"), f"Corrupt PNG header in {vc_rel}")
            elif str(vc_rel).lower().endswith(".svg"):
                require(b"<svg" in raw_hdr, f"Corrupt SVG header in {vc_rel}")
        exp_doc["visual_charts"] = list(vis_list)
    exp_extra = compose_extra_files(plan, exp_doc, catalog, unit_map, dup_groups)
    extra_dir = run_dir / "report" / "extra_files"
    actual_extra_set: Set[str] = set()
    if extra_dir.is_dir():
        for ep in sorted(extra_dir.rglob("*")):
            if ep.is_file():
                actual_extra_set.add(ep.relative_to(extra_dir).as_posix())
    require(actual_extra_set == set(exp_extra.keys()), f"Unexpected or missing files in report/extra_files: actual={sorted(actual_extra_set)} expected={sorted(exp_extra.keys())}")
    if exp_extra:
        exp_extra_meta: List[Dict[str, Any]] = []
        for rel, data in sorted(exp_extra.items()):
            fp = (extra_dir / rel).resolve()
            require(fp.is_relative_to(extra_dir.resolve()) and fp.is_file(), f"Missing generated extra report file: {rel}")
            disk_b = fp.read_bytes()
            require(not disk_b.startswith(b"\xef\xbb\xbf") and disk_b == data, f"Extra report file byte mismatch: {rel}")
            exp_extra_meta.append({"path": rel, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        exp_doc["extra_files"] = exp_extra_meta
    md_bytes = (run_dir / "report" / "quality_report.md").read_bytes()
    require(not md_bytes.startswith(b"\xef\xbb\xbf") and md_bytes == exp_md.encode("utf-8"), "quality_report.md byte mismatch vs recomposed report.")
    rep_bytes = (run_dir / "report" / "quality_report.json").read_bytes()
    require(not rep_bytes.startswith(b"\xef\xbb\xbf") and encode_canonical(exp_doc) == encode_canonical(qrep), "quality_report.json drift.")
    checks["encoding_and_report_parity"] = {"pass": True, "extra_files_verified": len(exp_extra)}

    return {"all_pass": True, "checks_passed": len(checks), "checks_total": len(checks), "checks": checks}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Independent 8-gate disk verifier for scientific-data-cleaning.")
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--inputs", type=Path, default=None, help="Original input root to re-verify source & rule_sources SHA-256.")
    ap.add_argument("--other", type=Path, default=None, help="Second replay run directory to verify byte-exact core artifact parity.")
    args = ap.parse_args(argv)

    res = validate_run(args.run_dir, inputs_root=args.inputs)
    if args.other:
        validate_run(args.other, inputs_root=args.inputs)
        q1 = read_json(args.run_dir / "clean" / "quality_summary.json")
        core_files = [
            "plan.json", f"clean/{q1['cleaned_filename']}", "clean/cleaned_rows.json", "clean/row_decisions.csv",
            "clean/change_log.jsonl", "clean/unit_mapping.json", "clean/duplicate_groups.json",
            "clean/conflicts.csv", "clean/quarantine.csv", "clean/mirrors.json",
            "report/quality_report.json", "report/quality_report.md",
        ]
        for rel in core_files:
            require(digest_file(args.run_dir / rel) == digest_file(args.other / rel), f"Replay mismatch on {rel}")
        res["replay_exact_match"] = True
        res["replay_files_compared"] = core_files
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
