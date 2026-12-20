#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probe_data.py — Unified 1-call Intelligence Probe for scientific-multistep-analysis.

Runs Stage 0 contract/asset discovery + Stage 1 multi-source profiling + SQLite
schema/auto-JOIN/typeof() audit + dictionary valid_range violation check +
exact cell-level cross-source parity diff in ONE fast command, printing a concise
(<120 lines) actionable brief to stdout so the agent never wastes turns reading
script source code or writing ad-hoc inspection one-liners.

Zero mutations to /app/output/ unless --init-result is explicitly passed.
Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    discover_sqlite_auto_joins,
    parse_task_md_hints,
    read_json,
    split_contract_fields,
    write_json,
)
from run_pipeline import _discover_inputs_from_manifest, select_primary_source
from stage0_discover import build_initial_result_draft, discover_environment
from stage1_profile import (
    _canonicalize_source_columns,
    compare_two_sources,
    expand_inputs,
    list_sqlite_objects,
    load_tabular_file,
    profile_table,
    reconcile_dictionary,
    render_profile_markdown,
)
from common_io import utc_now_iso, write_text


def run_probe(
    case_path: Optional[Path],
    input_dir: Path,
    work_dir: Path,
    explicit_dict: Optional[str] = None,
    init_result: Optional[Path] = None,
) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    manifest = discover_environment(case_path, input_dir, None)
    manifest_path = work_dir / "stage0_manifest.json"
    write_json(manifest_path, manifest)

    if init_result is not None:
        write_json(init_result, build_initial_result_draft(manifest))

    discovered = _discover_inputs_from_manifest(manifest, explicit_dict)
    data_inputs: List[str] = list(discovered["data_inputs"])
    sqlite_dbs: List[str] = list(discovered["sqlite_dbs"])
    dict_path = discovered["dictionary"]

    dict_payload = None
    if dict_path and Path(dict_path).exists():
        try:
            dict_payload = read_json(dict_path)
        except Exception:
            dict_payload = None

    # Profile all discovered tabular + SQLite sources
    targets = expand_inputs(data_inputs) if data_inputs else []
    loaded_items = []
    tables_out: List[Dict[str, Any]] = []
    all_warns: List[Dict[str, Any]] = []
    all_excs: List[Dict[str, Any]] = []

    for label, path, tname in targets:
        loaded = load_tabular_file(path, sheet_or_table=tname)
        loaded_items.append((label, loaded))
        prof = profile_table(loaded)
        prof["label"] = label
        if loaded.get("source_type") == "sqlite" and tname:
            db_meta = list_sqlite_objects(path)
            t_meta = db_meta.get("tables", {}).get(tname) or db_meta.get("views", {}).get(tname)
            if isinstance(t_meta, dict):
                prof["sqlite_storage_types"] = t_meta.get("storage_types", {})
                anoms = t_meta.get("type_affinity_anomalies", [])
                if anoms:
                    prof["sqlite_type_affinity_anomalies"] = anoms
                    for an in anoms:
                        prof["warnings"].append({
                            "code": "SQLITE_TYPE_AFFINITY_ANOMALY",
                            "table": tname,
                            "column": an.get("column"),
                            "declared_type": an.get("declared_type"),
                            "storage_classes": an.get("storage_classes"),
                            "sample_rows": an.get("sample_rows", []),
                            "message": an.get("message"),
                        })
        if dict_payload is not None:
            prof["dictionary_reconciliation"] = reconcile_dictionary(prof, dict_payload, loaded["rows"])
        tables_out.append(prof)
        all_warns.extend(prof["warnings"])
        all_excs.extend(prof["exceptions"])

    # Also auto-join SQLite DBs and compare joined table against CSV snapshots!
    auto_joins_by_db: Dict[str, List[Dict[str, Any]]] = {}
    joined_loaded_items = []
    for db_p in sqlite_dbs:
        if db_p and Path(db_p).exists():
            ajs = discover_sqlite_auto_joins(db_p)
            auto_joins_by_db[db_p] = ajs
            clean_ajs = [
                aj for aj in ajs
                if not aj.get("fanout_detected") and aj.get("inner_join_rows", 0) > 0 and aj.get("added_columns")
            ]
            if clean_ajs:
                bj = max(
                    clean_ajs,
                    key=lambda j: (j["inner_join_rows"], len(j["added_columns"]), len(j.get("right_tables") or [1])),
                )
                j_loaded = load_tabular_file(db_p, sheet_or_table=f"__auto_join__:{bj['id']}")
                if j_loaded.get("rows"):
                    j_label = f"{Path(db_p).name}::__auto_join__:{bj['id']}"
                    joined_loaded_items.append((j_label, j_loaded))

    comparisons: List[Dict[str, Any]] = []
    all_cmp_items = list(loaded_items) + joined_loaded_items
    seen_cmp_pairs = set()
    for i in range(len(all_cmp_items)):
        for j in range(i + 1, len(all_cmp_items)):
            l_lab, l_data = all_cmp_items[i]
            r_lab, r_data = all_cmp_items[j]
            # Avoid comparing a SQLite DB's own single table against its own auto-join
            if l_data.get("source_path") == r_data.get("source_path"):
                continue
            pair_k = (l_lab, r_lab)
            if pair_k in seen_cmp_pairs:
                continue
            l_set = set(_canonicalize_source_columns(l_data["columns"], dict_payload).keys())
            r_set = set(_canonicalize_source_columns(r_data["columns"], dict_payload).keys())
            if len(l_set & r_set) >= 2:
                seen_cmp_pairs.add(pair_k)
                comparisons.append(
                    compare_two_sources(l_lab, l_data, r_lab, r_data, dict_payload=dict_payload)
                )

    profile = {
        "stage": "stage1_profile",
        "generated_at": utc_now_iso(),
        "tables": tables_out,
        "cross_source_comparisons": comparisons,
        "warnings": all_warns,
        "exceptions": all_excs,
    }
    write_json(work_dir / "stage1_profile.json", profile)
    write_text(work_dir / "stage1_profile.md", render_profile_markdown(profile))

    primary_spec, primary_tbl, used_auto_join, primary_rationale = select_primary_source(
        profile=profile,
        explicit_primary=None,
        sqlite_dbs=sqlite_dbs,
        auto_joins_by_db=auto_joins_by_db,
    )

    # Profile the joined primary view if promoted, for crisp column preview
    primary_cols_prof: List[Dict[str, Any]] = []
    primary_dict_units: Dict[str, str] = {}
    primary_non_id_reps: Dict[str, Any] = {}
    if used_auto_join is not None and primary_spec and "::__auto_join__:" in primary_spec:
        db_part, tbl_part = primary_spec.split("::", 1)
        jl = load_tabular_file(db_part, sheet_or_table=tbl_part)
        jp = profile_table(jl)
        if dict_payload is not None:
            jp["dictionary_reconciliation"] = reconcile_dictionary(jp, dict_payload, jl["rows"])
            for fm in jp["dictionary_reconciliation"].get("field_mappings", []):
                if fm.get("source_column") and fm.get("expected_unit"):
                    primary_dict_units[fm["source_column"]] = str(fm["expected_unit"])
        primary_cols_prof = jp.get("column_profiles", [])
        primary_non_id_reps = jp.get("non_id_replicates") or {}
    elif primary_tbl is not None:
        primary_cols_prof = primary_tbl.get("column_profiles", [])
        primary_non_id_reps = primary_tbl.get("non_id_replicates") or {}
        for fm in (primary_tbl.get("dictionary_reconciliation") or {}).get("field_mappings", []):
            if fm.get("source_column") and fm.get("expected_unit"):
                primary_dict_units[fm["source_column"]] = str(fm["expected_unit"])

    hint_paths = list(manifest.get("task_md_paths") or []) + list(manifest.get("workorder_files") or [])
    task_hints = parse_task_md_hints(hint_paths) if hint_paths else {"questions": [], "intent_flags": {}}

    return {
        "manifest": manifest,
        "profile": profile,
        "discovered": discovered,
        "auto_joins_by_db": auto_joins_by_db,
        "primary_spec": primary_spec,
        "primary_rationale": primary_rationale,
        "used_auto_join": used_auto_join,
        "primary_cols_prof": primary_cols_prof,
        "primary_dict_units": primary_dict_units,
        "primary_non_id_reps": primary_non_id_reps,
        "task_hints": task_hints,
    }


def format_probe_brief(res: Dict[str, Any], case_arg: str, work_arg: str) -> str:
    manifest = res["manifest"]
    profile = res["profile"]
    oc = manifest.get("output_contract", {})
    req_fields, allowed_fields = split_contract_fields(oc.get("required_fields", {}), oc.get("allowed_fields"))
    opt_fields = {k: sp for k, sp in allowed_fields.items() if k not in req_fields}
    req_arts = oc.get("required_artifacts", [])
    caps = manifest.get("capabilities", {})

    lines: List[str] = []
    lines.append("=" * 72)
    lines.append(f"PROBE BRIEF | case_id={manifest.get('case_id')} | python={manifest.get('python_version')} | scipy={caps.get('scipy') or 'stdlib'} | mpl={caps.get('matplotlib') or 'svg'}")
    lines.append("=" * 72)

    # 1. Contract
    lines.append(f"[CONTRACT] additionalProperties={oc.get('additional_properties_allowed', True)} | status_enum={oc.get('status_enum')}")
    if req_fields:
        f_strs = []
        for k, sp in req_fields.items():
            t = sp.get("type", "any")
            extra = []
            if "minItems" in sp:
                extra.append(f"minItems={sp['minItems']}")
            if "enum" in sp:
                extra.append(f"enum={sp['enum']}")
            f_strs.append(f"{k}:{t}" + (f"({','.join(extra)})" if extra else ""))
        lines.append("  required_fields (" + str(len(req_fields)) + "): " + ", ".join(f_strs))
    else:
        lines.append("  required_fields: (open contract)")
    if opt_fields:
        lines.append("  optional_allowed_fields (" + str(len(opt_fields)) + "): " + ", ".join(sorted(opt_fields.keys())))
    if req_arts:
        lines.append("  required_artifacts: " + ", ".join(req_arts))
    qs = (res.get("task_hints") or {}).get("questions") or []
    if qs:
        lines.append(f"[TASK QUESTIONS ({len(qs)})]")
        for q in qs[:10]:
            lines.append(f"  - {q}")

    # 2. Sources & Primary Recommendation
    lines.append("[SOURCES & PRIMARY RECOMMENDATION]")
    for t in profile.get("tables", []):
        ed = (t.get("exact_duplicates") or {}).get("extra_duplicate_rows", 0)
        nr = (t.get("non_id_replicates") or {}).get("extra_duplicate_rows", 0)
        recon = t.get("dictionary_reconciliation") or {}
        oor = sum(int(fm.get("out_of_range_count") or 0) for fm in recon.get("field_mappings", []) if isinstance(fm, dict))
        lines.append(
            f"  - {t['label']} [{t['source_type']}] {t['row_count']}x{t['column_count']} | "
            f"exact_dups={ed} | non_id_replicates={nr} | dict_out_of_range={oor}"
        )
    lines.append(f"  => RECOMMENDED PRIMARY: {res['primary_spec']}")
    lines.append(f"     Rationale: {res['primary_rationale']}")
    if res["discovered"].get("dictionary"):
        lines.append(f"     Dictionary: {res['discovered']['dictionary']}")
    nr_p = res.get("primary_non_id_reps") or {}
    if nr_p.get("extra_duplicate_rows", 0) > 0:
        ex_keys = [ex.get("row_keys") or ex.get("row_indices") for ex in (nr_p.get("examples") or [])[:4]]
        lines.append(
            f"     Non-ID Replicates in Primary: {nr_p['extra_duplicate_rows']} extra rows "
            f"across {nr_p['duplicate_group_count']} groups (excl {nr_p.get('id_columns_excluded')}); sample={ex_keys}"
        )

    # 3. SQLite Tables, Auto-JOINs & typeof() Anomalies
    has_sq_sec = False
    for t in profile.get("tables", []):
        if t.get("source_type") == "sqlite":
            if not has_sq_sec:
                lines.append("[SQLITE TABLES, AUTO-JOINS & typeof() ANOMALIES]")
                has_sq_sec = True
            t_cols = ", ".join(t.get("columns") or [])
            lines.append(f"  - TABLE {t['label']} ({t['row_count']} rows): columns=[{t_cols}]")
    for db_p, ajs in (res.get("auto_joins_by_db") or {}).items():
        if ajs:
            if not has_sq_sec:
                lines.append("[SQLITE TABLES, AUTO-JOINS & typeof() ANOMALIES]")
                has_sq_sec = True
            for aj in ajs[:5]:
                lines.append(
                    f"  - JOIN id={aj['id']}: {aj['left_table']}.{aj['left_key']} = {aj['right_table']}.{aj['right_key']} "
                    f"({aj['basis']} | left={aj['left_rows']} inner={aj['inner_join_rows']} fanout={aj['fanout_detected']} | +{aj['added_columns']})"
                )
    for t in profile.get("tables", []):
        for an in t.get("sqlite_type_affinity_anomalies", []):
            if not has_sq_sec:
                lines.append("[SQLITE TABLES, AUTO-JOINS & typeof() ANOMALIES]")
                has_sq_sec = True
            lines.append(f"  - ANOMALY {an['table']}.{an['column']} (decl {an.get('declared_type')}): {an.get('storage_classes')}")
            for sr in (an.get("sample_rows") or [])[:10]:
                lines.append(f"      * {sr['row_key_col']}={sr['row_key']}: typeof={sr['storage_type']} raw={sr['raw_value']!r}")

    # 4. Dictionary Valid-Range Violations & Cross-Source Cell Diffs
    oor_lines: List[str] = []
    for t in profile.get("tables", []):
        recon = t.get("dictionary_reconciliation") or {}
        for fm in recon.get("field_mappings", []):
            if fm.get("out_of_range_count", 0) > 0:
                for ex in (fm.get("out_of_range_examples") or [])[:10]:
                    oor_lines.append(
                        f"  - {t['label']} | {ex['row_key_col']}={ex['row_key']} | {ex['column']}={ex['value']} (valid={ex['valid_range']})"
                    )
    if oor_lines:
        lines.append("[DICTIONARY VALID_RANGE VIOLATIONS]")
        lines.extend(oor_lines[:20])

    comps = profile.get("cross_source_comparisons") or []
    if comps:
        lines.append("[CROSS-SOURCE PARITY & EXACT CELL DIFFS]")
        for c in comps:
            mp = c.get("multiset_parity", {})
            pc = c.get("positional_comparison", {})
            lines.append(
                f"  - {c['left_source']} ({c['left_rows']}r) vs {c['right_source']} ({c['right_rows']}r): "
                f"aligned_cols={len(c.get('aligned_columns', []))}, multiset_match={mp.get('exact_multiset_match')}, "
                f"diff_rows={pc.get('differing_row_count', 'N/A')} ({pc.get('alignment_mode', 'N/A')})"
            )
            for d in (pc.get("sample_differences") or [])[:10]:
                bits = [f"{dc['column']}: {dc['left_value']} vs {dc['right_value']}" for dc in d.get("differences", [])]
                lines.append(f"      * {d.get('row_key_col', 'row')}={d.get('row_key', d.get('row_index'))}: " + "; ".join(bits))

    # 5. Primary Columns Quick Schema
    if res.get("primary_cols_prof"):
        p_units = res.get("primary_dict_units") or {}
        lines.append("[PRIMARY TABLE COLUMNS]")
        for cp in res["primary_cols_prof"]:
            u_val = cp.get("detected_unit") or p_units.get(cp["column"])
            u = f" [{u_val}]" if u_val else ""
            if "numeric_summary" in cp:
                ns = cp["numeric_summary"]
                stat = f"min={ns.get('min')}, med={ns.get('median')}, max={ns.get('max')}, iqr_out={ns.get('iqr_1_5_outlier_count')}"
            elif "top_values" in cp:
                stat = ", ".join(f"{tv['value']}({tv['count']})" for tv in cp["top_values"][:5])
            else:
                stat = "empty"
            ex_nn = f" non_num={cp['non_numeric_examples']}" if cp.get("non_numeric_examples") else ""
            lines.append(f"  - {cp['column']}{u} ({cp['inferred_type']}, miss={cp['missing_count']}, dist={cp['distinct_count']}): {stat}{ex_nn}")

    lines.append("[NEXT STEP — BUDGET GUARD: DO NOT READ/GREP scripts/*.py]")
    lines.append(
        f"  Write compact JSON patch(es) in {work_arg}/ (rules_patch.json, plan_patch.json, optional sql_queries.json, "
        "optional extra_fields.json) per SKILL.md schema, then run:"
    )
    lines.append(
        f"  python3 -B \"{SCRIPT_DIR / 'run_pipeline.py'}\" --case \"{case_arg}\" --work \"{work_arg}\" --out /app/output "
        f"[--rules-patch {work_arg}/rules_patch.json] [--plan-patch {work_arg}/plan_patch.json] "
        f"[--sql-spec {work_arg}/sql_queries.json] [--extra-fields {work_arg}/extra_fields.json]"
    )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified 1-call Stage 0 + Stage 1 + SQLite + cross-source intelligence probe."
    )
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--input-dir", default=None, help="Input directory (defaults to case.json parent)")
    parser.add_argument("--work", default="/app/work", help="Working directory for stage0/stage1 checkpoints")
    parser.add_argument("--dictionary", default=None, help="Optional explicit field dictionary JSON")
    parser.add_argument("--init-result", default=None, help="Optional path to emit Stage 0 honest draft result.json")
    args = parser.parse_args(argv)

    case_path = Path(args.case) if args.case else None
    if args.input_dir:
        input_dir = Path(args.input_dir)
    elif case_path and case_path.parent.exists():
        input_dir = case_path.parent
    else:
        input_dir = Path("/input")

    res = run_probe(
        case_path=case_path,
        input_dir=input_dir,
        work_dir=Path(args.work),
        explicit_dict=args.dictionary,
        init_result=Path(args.init_result) if args.init_result else None,
    )
    print(format_probe_brief(res, args.case, args.work))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
