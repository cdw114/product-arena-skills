#!/usr/bin/env python3
"""Unified CLI entrypoint for the sci-stats-interpreter Skill (v3.1.2).

Subcommands:
  auto-suite  End-to-end discovery, manifest plan/derive compilation, cleaning ledger,
              assumption-driven statistical suite, 300-DPI charts, report & evidence bundle.
  finalize    Atomically overlay Agent-mapped contract_values.json onto analysis_evidence.json
              and validate full Harbor output_contract compliance.
  verify      Independently audit /app/output for contract schema types, artifacts & zero-drift.
  inspect     Inspect /input directory, case.json output_contract, and CSV/JSON/SQLite schemas.
  query       Execute an audited read-only SQLite SELECT/WITH query.
  run         Execute explicit single-table or plan-driven analysis.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SCRIPT_DIR = Path(__file__).resolve().parent
_SKILL_ROOT = _SCRIPT_DIR.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from scripts import SKILL_NAME, __version__
from scripts.auto_suite import (
    _normalize_derive_list,
    apply_derived_columns,
    compile_manifest_plan,
    extract_embedded_sql_queries,
    extract_inline_tables,
    load_merged_dictionaries,
    normalize_manifest_plan_item,
    parse_task_guidance,
    plan_comprehensive_suite,
    render_correlation_heatmap_if_available,
    select_primary_source,
)
from scripts.chart_engine import render_analysis_chart
from scripts.contract_io import (
    _sanitize_json,
    assemble_result_json,
    determine_run_status,
    extract_contract_fields,
    finalize_contract_output,
    generate_reproduce_script,
    inspect_case_directory,
    render_markdown_report,
    verify_output_bundle,
)
from scripts.data_audit import (
    clean_and_audit_dataset,
    load_data_dictionary,
    load_tabular_source,
    resolve_paired_unit_scale,
    write_cleaned_csv,
    write_raw_snapshot_csv,
    write_row_quality_csv,
)
from scripts.math_core import adjust_pvalues, backend_info, is_finite
from scripts.sqlite_audit import execute_audited_query, sha256_file
from scripts.stats_engine import (
    build_sensitivity_matrix,
    compare_k_groups,
    compare_paired,
    compare_two_groups,
    contingency_analysis,
    correlation_analysis,
    describe_categorical,
    describe_vector,
    format_group_key,
    interpret_analysis,
    ols_regression,
)


def _write_json(path: Path, obj: Any) -> Dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    clean_obj = _sanitize_json(obj)
    text = json.dumps(clean_obj, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")
    return {"path": str(path), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


def _write_run_log(
    out_dir: Path,
    *,
    case_id: Optional[str],
    analysis_mode: str,
    plan_source: str,
    source_meta: Dict[str, Any],
    cleaning: Dict[str, Any],
    n_analyses: int,
    n_charts: int,
    contract_audit: Dict[str, Any],
    status: str,
    alpha: float,
    seed: int,
    n_boot: int,
) -> Dict[str, Any]:
    dup = cleaning.get("duplicate_audit") or {}
    lines = [
        f"{SKILL_NAME} {__version__} | mode={analysis_mode} ({plan_source})",
        f"Case ID: {case_id or 'unspecified_case_id'}",
        f"Primary Source: {source_meta.get('source_path')} | format={source_meta.get('format')} | sha256={source_meta.get('sha256')}",
        f"Settings: alpha={alpha} seed={seed} bootstrap={n_boot} dedup_policy={dup.get('policy')}",
        f"Rows: raw={dup.get('raw_row_count')} primary_cleaned={dup.get('cleaned_row_count')} exact_dedup={dup.get('deduplicated_row_count')}",
        f"Executed: inferential_analyses={n_analyses} charts={n_charts}",
        (
            f"Output Contract: required={len(contract_audit.get('required_keys', []))} "
            f"satisfied={len(contract_audit.get('satisfied_keys', []))} "
            f"pending={len(contract_audit.get('pending_contract_keys', []))} "
            f"fill_status={contract_audit.get('contract_fill_status')}"
        ),
        f"Completed: status={status}",
    ]
    log_path = out_dir / "run.log"
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"path": str(log_path), "sha256": sha256_file(log_path), "size_bytes": log_path.stat().st_size}


def _primary_effect_digest(res: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    design = res.get("design")
    pk = res.get("primary_test_key")
    if design == "ols_regression":
        mf = res.get("model_fit") or {}
        return {"metric": "R2", "est": mf.get("r_squared"), "adj": mf.get("adjusted_r_squared")}
    if design == "bivariate_correlation":
        pt = res.get("primary_test") or {}
        for stat_k, label in (("r", "pearson_r"), ("rho", "spearman_rho"), ("tau_b", "kendall_tau_b")):
            if pt.get(stat_k) is not None:
                return {
                    "metric": label,
                    "est": pt.get(stat_k),
                    "ci95": pt.get("ci95") or pt.get("ci95_fisher_z") or pt.get("ci95_bootstrap"),
                }
    es = res.get("effect_sizes")
    if not isinstance(es, dict):
        return None
    primary_map: Dict[str, Tuple[str, str]] = {
        "kruskal_wallis": ("epsilon_squared_kruskal", "epsilon2"),
        "one_way_anova": ("omega_squared", "omega2"),
        "welch_anova": ("omega_squared", "omega2"),
        "student_t": ("hedges_g_pooled", "hedges_g_pooled"),
        "welch_t": ("hedges_g_welch", "hedges_g_welch"),
        "mann_whitney_u": ("hodges_lehmann_shift", "hl_shift"),
        "paired_t": ("cohens_dz", "cohens_dz"),
        "wilcoxon_signed_rank": ("hodges_lehmann_pseudomedian", "hl_pseudomedian"),
        "pearson_chi2": ("cramers_v", "cramers_v"),
        "fisher_exact": ("cramers_v", "cramers_v"),
    }
    ordered_candidates: List[Tuple[str, str]] = []
    if isinstance(pk, str) and pk in primary_map:
        ordered_candidates.append(primary_map[pk])
    for cand in (
        ("epsilon_squared_kruskal", "epsilon2"),
        ("omega_squared", "omega2"),
        ("hedges_g_welch", "hedges_g_welch"),
        ("hedges_g_pooled", "hedges_g_pooled"),
        ("hodges_lehmann_shift", "hl_shift"),
        ("cohens_dz", "cohens_dz"),
        ("hodges_lehmann_pseudomedian", "hl_pseudomedian"),
        ("cramers_v", "cramers_v"),
    ):
        if cand not in ordered_candidates:
            ordered_candidates.append(cand)
    for key_cand, label in ordered_candidates:
        obj = es.get(key_cand)
        if isinstance(obj, dict) and obj.get("estimate") is not None:
            ci = (
                obj.get("ci95_noncentral_t")
                or obj.get("ci95_order_statistic")
                or obj.get("ci95_bootstrap")
                or obj.get("ci95")
            )
            return {"metric": label, "est": obj.get("estimate"), "ci95": ci}
    return None


def _write_evidence_digest(
    work_dir: Path,
    *,
    case_id: Optional[str],
    status: str,
    analysis_mode: str,
    sql_object: Optional[str],
    cleaning: Dict[str, Any],
    global_descriptives: Dict[str, Any],
    analyses: Sequence[Dict[str, Any]],
    multi_p_summary: Optional[Dict[str, Any]],
    multi_source_audit: Optional[Dict[str, Any]],
    secondary_summaries: Optional[Sequence[Dict[str, Any]]],
    sqlite_audits: Sequence[Dict[str, Any]],
    contract_audit: Dict[str, Any],
) -> str:
    """Write a guaranteed <8 KB /app/work/evidence_digest.json so Agents read all numbers in 1 call."""
    fam_by_name: Dict[str, Dict[str, Any]] = {}
    if isinstance(multi_p_summary, dict):
        for item in multi_p_summary.get("adjustments") or []:
            if isinstance(item, dict) and item.get("analysis"):
                fam_by_name[str(item["analysis"])] = item
    analyses_compact = []
    for a in analyses:
        nm = str(a.get("name") or "")
        r = a.get("result") or {}
        pt = r.get("primary_test") or r.get("model_fit") or {}
        f_row = fam_by_name.get(nm) or {}
        ph = r.get("post_hoc") or {}
        analyses_compact.append(
            {
                "name": nm,
                "design": r.get("design"),
                "status": r.get("status"),
                "method": pt.get("test") or ("OLS Regression" if r.get("design") == "ols_regression" else r.get("primary_test_key")),
                "stat": next((pt.get(k) for k in ("F", "H", "t", "U1", "W_plus", "chi2", "r", "rho", "tau_b", "f_statistic") if pt.get(k) is not None), None),
                "df": pt.get("df") if pt.get("df") is not None else ([pt.get("df1"), pt.get("df2")] if pt.get("df1") is not None else ([pt.get("df_model"), pt.get("df_resid")] if pt.get("df_model") is not None else None)),
                "p_value": pt.get("p_value"),
                "p_holm": f_row.get("p_holm"),
                "p_bh": f_row.get("p_bh_fdr"),
                "effect": _primary_effect_digest(r),
                "post_hoc": f"{sum(1 for p in (ph.get('pairs') or []) if p.get('significant'))}/{len(ph.get('pairs') or [])}" if ph.get("pairs") is not None else None,
                "robust": (a.get("sensitivity") or {}).get("robustness_verdict"),
            }
        )
    desc_compact = {
        col: [d.get("unit"), d.get("n_valid"), d.get("mean"), d.get("sd_ddof1"), d.get("median"), d.get("iqr")]
        for col, d in (global_descriptives or {}).items()
    }
    dup = cleaning.get("duplicate_audit") or {}
    miss_nonzero = {
        col: ms.get("n_missing")
        for col, ms in (cleaning.get("missing_summary") or {}).items()
        if isinstance(ms, dict) and int(ms.get("n_missing", 0) or 0) > 0
    }
    raw_uc = cleaning.get("unit_conversions") or cleaning.get("unit_conversion_summary") or {}
    uc_compact = {
        col: {"dimension": u.get("dimension"), "target_unit": u.get("target_unit"), "unit_factors": u.get("unit_factors")}
        for col, u in raw_uc.items()
        if isinstance(u, dict)
    }
    sent_compact = {
        col: [s.get("value") for s in items if isinstance(s, dict)]
        for col, items in (cleaning.get("suspected_sentinels") or {}).items()
        if items
    }
    sq_anom_compact: List[str] = []
    for sq in sqlite_audits:
        for a in (sq.get("type_affinity_anomalies") or []):
            if isinstance(a, dict):
                sc_map = a.get("storage_classes") or a.get("typeof_counts") or {}
                sc_str = ",".join(f"{k}={v}" for k, v in sc_map.items()) if isinstance(sc_map, dict) else str(sc_map)
                sq_anom_compact.append(f"{a.get('table')}.{a.get('column')}({sc_str})")
    valid_p_items = [x for x in analyses_compact if isinstance(x.get("p_value"), (int, float))]
    grp_p_items = [x for x in valid_p_items if x.get("design") in ("two_independent_groups", "k_independent_groups")]
    extremes: Dict[str, Any] = {
        "n_analyses": len(analyses_compact),
        "n_holm_significant_0_05": sum(1 for x in analyses_compact if isinstance(x.get("p_holm"), (int, float)) and x["p_holm"] < 0.05),
    }
    if valid_p_items:
        min_all = min(valid_p_items, key=lambda x: float(x["p_value"]))
        extremes["min_p_overall"] = {"analysis": min_all["name"], "p_value": min_all["p_value"], "p_holm": min_all.get("p_holm")}
    if grp_p_items:
        min_grp = min(grp_p_items, key=lambda x: float(x["p_value"]))
        extremes["min_p_group_comparisons"] = {"analysis": min_grp["name"], "p_value": min_grp["p_value"], "p_holm": min_grp.get("p_holm")}

    cross_compact = [
        {
            "sqlite_object": c.get("sqlite_object"),
            "tabular_source": Path(str(c.get("tabular_source") or "")).name,
            "row_count_match": c.get("row_count_match"),
            "content_match": c.get("content_match"),
        }
        for c in ((multi_source_audit or {}).get("cross_source_checks") or [])
    ]
    digest = {
        "case_id": case_id,
        "status": status,
        "analysis_mode": analysis_mode,
        "sql_object": sql_object,
        "cleaning_digest": {
            "raw_rows": dup.get("raw_row_count"),
            "cleaned_rows": dup.get("cleaned_row_count"),
            "deduplicated_rows": dup.get("deduplicated_row_count"),
            "exact_duplicate_row_count": dup.get("exact_duplicate_row_count"),
            "unparseable_total": cleaning.get("unparseable_total"),
            "missing_counts": miss_nonzero,
            "suspected_sentinels": sent_compact,
            "unit_conversions": uc_compact,
            "sqlite_type_affinity_anomalies": sq_anom_compact,
        },
        "multi_source_checks": cross_compact,
        "secondary_datasets": [s.get("label") for s in (secondary_summaries or []) if isinstance(s, dict)],
        "familywise_extremes": extremes,
        "descriptives_cols_u_n_mean_sd_med_iqr": desc_compact,
        "analyses_digest": analyses_compact,
        "contract_status": {
            "required_keys": contract_audit.get("required_keys"),
            "satisfied_keys": contract_audit.get("satisfied_keys"),
            "pending_contract_keys": contract_audit.get("pending_contract_keys"),
        },
    }
    dp = work_dir / "evidence_digest.json"
    clean_dg = _sanitize_json(digest)
    pretty_txt = json.dumps(clean_dg, ensure_ascii=False, indent=1, allow_nan=False) + "\n"
    if len(pretty_txt.encode("utf-8")) >= 7600:
        pretty_txt = json.dumps(clean_dg, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    if len(pretty_txt.encode("utf-8")) >= 7800:
        # Tier-3 wide-table compaction: retain 100% of analyses_digest core metrics + CIs and cleaning/SQLite audits,
        # while slimming verbose per-item nulls/method labels and indexing full descriptives to stats_summary.json.
        clean_dg.pop("descriptives_cols_u_n_mean_sd_med_iqr", None)
        clean_dg["detail_index"] = {
            "descriptives_and_tests": "stats_summary.json",
            "cleaning_and_units": "cleaning_audit.json",
            "canonical_evidence": "analysis_evidence.json",
        }
        slim_analyses = []
        for item, raw_a in zip(clean_dg.get("analyses_digest") or [], analyses):
            r_raw = (raw_a or {}).get("result") or {}
            short_m = r_raw.get("primary_test_key") or ("ols" if r_raw.get("design") == "ols_regression" else item.get("method"))
            s_entry = {k: v for k, v in item.items() if v is not None and k != "design"}
            s_entry["method"] = short_m
            if s_entry.get("status") == "ok":
                s_entry.pop("status", None)
            slim_analyses.append(s_entry)
        clean_dg["analyses_digest"] = slim_analyses
        pretty_txt = json.dumps(clean_dg, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    if len(pretty_txt.encode("utf-8")) >= 8000:
        for s_entry in clean_dg.get("analyses_digest") or []:
            if isinstance(s_entry, dict):
                s_entry.pop("robust", None)
        pretty_txt = json.dumps(clean_dg, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    dp.parent.mkdir(parents=True, exist_ok=True)
    dp.write_text(pretty_txt, encoding="utf-8")
    return str(dp)
def _parse_float_list(raw: Optional[str]) -> List[float]:
    if not raw:
        return []
    out: List[float] = []
    for tok in raw.split(","):
        tok = tok.strip()
        if tok and is_finite(tok):
            out.append(float(tok))
    return out


def _load_plan_patch(path_str: Optional[str]) -> Dict[str, Any]:
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.is_file():
        raise FileNotFoundError(f"Plan patch file not found: {path_str}")
    obj = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError(f"Plan patch must be a JSON object: {path_str}")
    return obj


def _compute_familywise_multiplicity(analyses: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if len(analyses) < 2:
        return None
    raw_ps: List[float] = []
    names_p: List[str] = []
    designs_p: List[str] = []
    for a in analyses:
        pt = a["result"].get("primary_test") or a["result"].get("model_fit") or {}
        pv = pt.get("p_value")
        if pv is not None and is_finite(pv):
            raw_ps.append(float(pv))
            names_p.append(str(a["name"]))
            designs_p.append(str(a["result"].get("design") or ""))
    if len(raw_ps) < 2:
        return None
    p_holm = adjust_pvalues(raw_ps, "holm")
    p_bh = adjust_pvalues(raw_ps, "bh")
    summary: Dict[str, Any] = {
        "family_scope": "all_executed_inferential_analyses",
        "n_tests_in_family": len(raw_ps),
        "adjustments": [
            {"analysis": nm, "p_raw": pr, "p_holm": ph, "p_bh_fdr": pb}
            for nm, pr, ph, pb in zip(names_p, raw_ps, p_holm, p_bh)
        ],
    }
    grp_idx = [i for i, d in enumerate(designs_p) if d in ("two_independent_groups", "k_independent_groups")]
    if 2 <= len(grp_idx) < len(raw_ps):
        g_ps = [raw_ps[i] for i in grp_idx]
        g_holm = adjust_pvalues(g_ps, "holm")
        g_bh = adjust_pvalues(g_ps, "bh")
        summary["group_comparisons_subfamily"] = {
            "family_scope": "group_comparisons_only",
            "n_tests_in_family": len(g_ps),
            "adjustments": [
                {"analysis": names_p[idx_i], "p_raw": pr, "p_holm": ph, "p_bh_fdr": pb}
                for idx_i, pr, ph, pb in zip(grp_idx, g_ps, g_holm, g_bh)
            ],
        }
    return summary


def _apply_plan_patch_to_specs(
    base_specs: Sequence[Dict[str, Any]],
    patch: Dict[str, Any],
    columns: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    if not patch:
        return list(base_specs)

    def _norm_patch_sp(sp: Dict[str, Any], idx: int) -> Dict[str, Any]:
        if columns:
            compiled = normalize_manifest_plan_item(sp, idx, columns)
            if compiled is not None:
                compiled["required"] = True
                compiled["spec_source"] = "plan_patch"
                return compiled
            item_nm = str(sp.get("name") or sp.get("id") or f"patch_analysis_{idx}")
            return {
                "name": item_nm,
                "design": "blocked_unresolved_plan_item",
                "error": f"Patch analysis item #{idx} references missing or unresolved column(s): {sp}",
                "required": True,
                "spec_source": "plan_patch",
            }
        out_sp = dict(sp)
        out_sp["required"] = True
        out_sp["spec_source"] = "plan_patch"
        return out_sp

    if patch.get("replace_analyses") is True:
        raw_rep = patch.get("analyses")
        if not isinstance(raw_rep, list) or not any(isinstance(s, dict) for s in raw_rep):
            raise ValueError("plan_patch sets replace_analyses=true without a non-empty 'analyses' list.")
        return [_norm_patch_sp(s, i + 1) for i, s in enumerate(raw_rep) if isinstance(s, dict)]

    drop_set = {str(n) for n in (patch.get("drop_analyses") or [])}
    merged: List[Dict[str, Any]] = [dict(s) for s in base_specs if str(s.get("name", "")) not in drop_set]
    name_to_idx = {str(s.get("name", "")): i for i, s in enumerate(merged) if s.get("name")}

    add_list: List[Dict[str, Any]] = []
    for key in ("add_analyses", "analyses"):
        if isinstance(patch.get(key), list):
            add_list.extend(s for s in patch[key] if isinstance(s, dict))

    for i, sp_raw in enumerate(add_list, start=1):
        sp = _norm_patch_sp(sp_raw, len(merged) + i)
        nm = str(sp.get("name", ""))
        if nm and nm in name_to_idx:
            merged[name_to_idx[nm]] = dict(sp)
        else:
            if nm:
                name_to_idx[nm] = len(merged)
            merged.append(dict(sp))
    return merged


def _auto_plan_analyses(
    cleaning: Dict[str, Any],
    args: argparse.Namespace,
) -> List[Dict[str, Any]]:
    profiles = cleaning["profiles"]
    num_cols = [c for c, p in profiles.items() if p["inferred_type"] == "numeric"]
    cat_cols = [
        c
        for c, p in profiles.items()
        if p["inferred_type"] == "categorical" and 2 <= p["n_unique_non_missing"] <= 12
    ]

    design = (args.design or "auto").lower()
    specs: List[Dict[str, Any]] = []

    if design == "group":
        outcome = args.outcome or (num_cols[0] if num_cols else None)
        group = args.group or (cat_cols[0] if cat_cols else None)
        if outcome and group:
            specs.append({"name": f"group_comparison_{outcome}_by_{group}", "design": "group", "outcome": outcome, "group": group})
        return specs
    if design == "paired":
        c1 = args.col1 or (num_cols[0] if len(num_cols) >= 2 else None)
        c2 = args.col2 or (num_cols[1] if len(num_cols) >= 2 else None)
        if c1 and c2:
            specs.append({"name": f"paired_{c1}_vs_{c2}", "design": "paired", "col1": c1, "col2": c2})
        return specs
    if design == "corr":
        x = args.x or (num_cols[0] if len(num_cols) >= 2 else None)
        y = args.y or (num_cols[-1] if len(num_cols) >= 2 else None)
        if x and y:
            specs.append({"name": f"correlation_{x}_vs_{y}", "design": "corr", "x": x, "y": y})
        return specs
    if design == "ols":
        outcome = args.outcome or (num_cols[-1] if len(num_cols) >= 2 else None)
        preds = [p.strip() for p in args.predictors.split(",") if p.strip()] if args.predictors else [c for c in num_cols if c != outcome]
        if outcome and preds:
            specs.append({"name": f"ols_{outcome}", "design": "ols", "outcome": outcome, "predictors": preds})
        return specs
    if design == "contingency":
        rv = args.row_var or (cat_cols[0] if len(cat_cols) >= 2 else None)
        cv = args.col_var or (cat_cols[1] if len(cat_cols) >= 2 else None)
        if rv and cv:
            specs.append({"name": f"contingency_{rv}_x_{cv}", "design": "contingency", "row_var": rv, "col_var": cv})
        return specs

    if args.outcome and args.group:
        specs.append({"name": f"group_comparison_{args.outcome}_by_{args.group}", "design": "group", "outcome": args.outcome, "group": args.group})
    elif args.col1 and args.col2:
        specs.append({"name": f"paired_{args.col1}_vs_{args.col2}", "design": "paired", "col1": args.col1, "col2": args.col2})
    elif args.outcome and args.predictors:
        preds = [p.strip() for p in args.predictors.split(",") if p.strip()]
        specs.append({"name": f"ols_{args.outcome}", "design": "ols", "outcome": args.outcome, "predictors": preds})
    elif args.x and args.y:
        specs.append({"name": f"correlation_{args.x}_vs_{args.y}", "design": "corr", "x": args.x, "y": args.y})
    elif args.row_var and args.col_var:
        specs.append({"name": f"contingency_{args.row_var}_x_{args.col_var}", "design": "contingency", "row_var": args.row_var, "col_var": args.col_var})
    elif cat_cols and num_cols:
        grp = args.group or cat_cols[0]
        for out_c in num_cols[:25]:
            specs.append({"name": f"group_comparison_{out_c}_by_{grp}", "design": "group", "outcome": out_c, "group": grp})
    elif len(num_cols) >= 2:
        target = args.outcome or num_cols[-1]
        preds = [c for c in num_cols if c != target]
        specs.append({"name": f"ols_{target}", "design": "ols", "outcome": target, "predictors": preds[:16]})
        specs.append({"name": f"correlation_{preds[0]}_vs_{target}", "design": "corr", "x": preds[0], "y": target})
    elif len(cat_cols) >= 2:
        specs.append({"name": f"contingency_{cat_cols[0]}_x_{cat_cols[1]}", "design": "contingency", "row_var": cat_cols[0], "col_var": cat_cols[1]})
    return specs


def _safe_filename(name: str, max_len: int = 80) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(name).strip())
    cleaned = cleaned.replace("..", "_")
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    return (cleaned or "analysis")[:max_len]


def _execute_one_analysis(
    spec: Dict[str, Any],
    cleaning: Dict[str, Any],
    alpha: float,
    seed: int,
    n_boot: int,
    out_dir: Path,
    make_plots: bool,
    idx: int,
    analysis_mode: str = "exploratory",
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    rows = cleaning["cleaned_rows"]
    dedup_rows = cleaning["deduplicated_rows"]
    profiles = cleaning["profiles"]
    units = {c: str(p.get("unit") or "unspecified") for c, p in profiles.items()}
    design = str(spec.get("design", "group")).lower()
    name = str(spec.get("name") or f"analysis_{idx}")
    req_method = spec.get("requested_method") or spec.get("method")
    safe_fig_stem = out_dir / "figures" / f"fig{idx}_{_safe_filename(name)}"
    hc = cleaning.get("human_confirmations", [])

    chart_info: Optional[Dict[str, Any]] = None
    outlier_indices: List[int] = []
    sens_spec = dict(spec)

    if design in ("group", "two_groups", "k_groups", "two_independent_groups", "k_independent_groups"):
        outcome = spec["outcome"]
        group_col = spec["group"]
        unit_str = units.get(outcome)
        sens_spec["unit"] = unit_str
        grp_map: Dict[str, List[Any]] = defaultdict(list)
        for r in rows:
            gv = r.get(group_col)
            if gv is not None and str(gv).strip() != "":
                grp_map[format_group_key(gv)].append(r.get(outcome))
        raw_order = spec.get("group_order") or (profiles.get(group_col) or {}).get("bin_labels") or []
        explicit_order = [format_group_key(g) for g in raw_order if format_group_key(g) in grp_map]
        for k in sorted(grp_map.keys()):
            if k not in explicit_order:
                explicit_order.append(k)
        ordered = {k: grp_map[k] for k in explicit_order}
        if len(ordered) == 2:
            g1, g2 = list(ordered.keys())
            res = compare_two_groups(
                g1,
                ordered[g1],
                g2,
                ordered[g2],
                outcome_name=outcome,
                unit=unit_str,
                alpha=alpha,
                seed=seed,
                n_boot=n_boot,
                requested_method=req_method,
            )
        else:
            res = compare_k_groups(
                ordered,
                outcome_name=outcome,
                unit=unit_str,
                alpha=alpha,
                seed=seed,
                n_boot=n_boot,
                requested_method=req_method,
            )
        outlier_indices = cleaning.get("outlier_audit", {}).get(outcome, {}).get("union_outlier_indices", [])
        sens = build_sensitivity_matrix(res, rows, dedup_rows, outlier_indices, sens_spec, alpha=alpha, seed=seed)
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc, analysis_mode=analysis_mode)
        if make_plots and res.get("status") in ("ok", "partial_degenerate"):
            clean_grp = {
                k: [float(x) for x in v if x is not None and is_finite(x)]
                for k, v in ordered.items()
            }
            pt = res.get("primary_test") or {}
            sub = f"{pt.get('test', '')}: p={pt.get('p_value')} | Robustness: {sens.get('robustness_verdict')}"
            chart_info = render_analysis_chart(
                design=res["design"],
                payload={
                    "grouped": clean_grp,
                    "n_total": sum(len(v) for v in clean_grp.values()),
                    "n_groups": len(clean_grp),
                    "skewed": not res.get("assumptions", {}).get("all_groups_practically_normal", True),
                    "has_outliers": bool(outlier_indices),
                },
                title=f"{outcome} by {group_col}",
                subtitle=sub,
                xlabel=group_col,
                ylabel=f"{outcome} ({unit_str})",
                out_stem=safe_fig_stem,
                seed=seed,
            )

    elif design in ("paired", "paired_two_conditions"):
        c1, c2 = spec["col1"], spec["col2"]
        u_state, c2_factor, unit_str = resolve_paired_unit_scale(units.get(c1), units.get(c2))
        if u_state == "incompatible" or c2_factor is None:
            res = {
                "design": "paired_two_conditions",
                "conditions": [c1, c2],
                "unit": unit_str,
                "status": "blocked_incompatible_units",
                "error": f"Cannot subtract paired columns ({c1} - {c2}) with incompatible or unconfirmed units ({units.get(c1)} vs {units.get(c2)}).",
            }
            sens = {"alpha": alpha, "scenarios": [], "robustness_verdict": "inconclusive_blocked", "note": res["error"]}
            interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc, analysis_mode=analysis_mode)
        else:
            def _scale_c2_rows(src_rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
                if abs(c2_factor - 1.0) <= 1e-15:
                    return list(src_rows)
                scaled: List[Dict[str, Any]] = []
                for r in src_rows:
                    rc = dict(r)
                    v2 = rc.get(c2)
                    if v2 is not None and is_finite(v2):
                        rc[c2] = float(v2) * c2_factor
                    scaled.append(rc)
                return scaled

            p_rows = _scale_c2_rows(rows)
            p_dedup_rows = _scale_c2_rows(dedup_rows)
            sens_spec["unit"] = unit_str
            res = compare_paired(
                c1,
                [r.get(c1) for r in p_rows],
                c2,
                [r.get(c2) for r in p_rows],
                unit=unit_str,
                alpha=alpha,
                seed=seed,
                n_boot=n_boot,
                requested_method=req_method,
            )
            outlier_indices = sorted(
                set(cleaning.get("outlier_audit", {}).get(c1, {}).get("union_outlier_indices", []))
                | set(cleaning.get("outlier_audit", {}).get(c2, {}).get("union_outlier_indices", []))
            )
            sens = build_sensitivity_matrix(res, p_rows, p_dedup_rows, outlier_indices, sens_spec, alpha=alpha, seed=seed)
            interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc, analysis_mode=analysis_mode)
            if make_plots and res.get("status") in ("ok", "partial_degenerate"):
                x1p, x2p = [], []
                for r in p_rows:
                    a, b = r.get(c1), r.get(c2)
                    if a is not None and b is not None and is_finite(a) and is_finite(b):
                        x1p.append(float(a))
                        x2p.append(float(b))
                pt = res.get("primary_test") or {}
                chart_info = render_analysis_chart(
                    design="paired_two_conditions",
                    payload={"conditions": [c1, c2], "x1": x1p, "x2": x2p, "n_total": len(x1p), "n_groups": 2, "has_outliers": bool(outlier_indices)},
                    title=f"Paired comparison: {c1} vs {c2}",
                    subtitle=f"{pt.get('test', '')}: p={pt.get('p_value')} (n={len(x1p)} pairs)",
                    xlabel="Condition",
                    ylabel=f"Value ({unit_str})",
                    out_stem=safe_fig_stem,
                    seed=seed,
                )

    elif design in ("corr", "correlation", "bivariate_correlation"):
        xv, yv = spec["x"], spec["y"]
        res = correlation_analysis(
            xv,
            [r.get(xv) for r in rows],
            yv,
            [r.get(yv) for r in rows],
            x_unit=units.get(xv),
            y_unit=units.get(yv),
            alpha=alpha,
            seed=seed,
            n_boot=n_boot,
            requested_method=req_method,
        )
        outlier_indices = sorted(
            set(cleaning.get("outlier_audit", {}).get(xv, {}).get("union_outlier_indices", []))
            | set(cleaning.get("outlier_audit", {}).get(yv, {}).get("union_outlier_indices", []))
        )
        sens = build_sensitivity_matrix(res, rows, dedup_rows, outlier_indices, sens_spec, alpha=alpha, seed=seed)
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc, analysis_mode=analysis_mode)
        if make_plots and res.get("status") == "ok":
            xs, ys = [], []
            for r in rows:
                a, b = r.get(xv), r.get(yv)
                if a is not None and b is not None and is_finite(a) and is_finite(b):
                    xs.append(float(a))
                    ys.append(float(b))
            pt = res.get("primary_test") or {}
            coef = pt.get("r") if "r" in pt else (pt.get("rho") if "rho" in pt else pt.get("tau_b"))
            chart_info = render_analysis_chart(
                design="bivariate_correlation",
                payload={"xs": xs, "ys": ys, "n_total": len(xs), "has_outliers": bool(outlier_indices)},
                title=f"Correlation: {xv} vs {yv}",
                subtitle=f"{pt.get('test', '')}: est={coef}, p={pt.get('p_value')} (n={len(xs)})",
                xlabel=f"{xv} ({units.get(xv)})",
                ylabel=f"{yv} ({units.get(yv)})",
                out_stem=safe_fig_stem,
                seed=seed,
            )

    elif design in ("ols", "regression", "ols_regression"):
        outcome = spec["outcome"]
        preds = list(spec["predictors"])
        res = ols_regression(rows, outcome, preds, units=units, alpha=alpha)
        outlier_indices = cleaning.get("outlier_audit", {}).get(outcome, {}).get("union_outlier_indices", [])
        sens = build_sensitivity_matrix(res, rows, dedup_rows, outlier_indices, sens_spec, alpha=alpha, seed=seed)
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc, analysis_mode=analysis_mode)
        if make_plots and res.get("status") == "ok":
            coefs = {c["term"]: c["estimate_B"] for c in res["coefficients"]}
            y_obs, y_pred = [], []
            for r in rows:
                yv = r.get(outcome)
                xv = [r.get(p) for p in preds]
                if yv is not None and is_finite(yv) and all(v is not None and is_finite(v) for v in xv):
                    pred_v = float(coefs["(Intercept)"]) + sum(float(coefs[p]) * float(v) for p, v in zip(preds, xv))
                    y_obs.append(float(yv))
                    y_pred.append(pred_v)
            mf = res["model_fit"]
            chart_info = render_analysis_chart(
                design="ols_regression",
                payload={"xs": y_pred, "ys": y_obs, "n_total": len(y_obs), "has_outliers": bool(outlier_indices)},
                title=f"OLS Fit: Observed vs Predicted {outcome}",
                subtitle=f"R^2={mf['r_squared']}, adj R^2={mf['adjusted_r_squared']}, F={mf['f_statistic']}, p={mf['p_value']}",
                xlabel=f"Predicted {outcome} ({units.get(outcome)})",
                ylabel=f"Observed {outcome} ({units.get(outcome)})",
                out_stem=safe_fig_stem,
                seed=seed,
            )

    elif design in ("contingency", "chi2", "fisher", "categorical_contingency"):
        rv, cv = spec["row_var"], spec["col_var"]
        res = contingency_analysis(rows, rv, cv, alpha=alpha, seed=seed, n_boot=n_boot, requested_method=req_method)
        sens = {"alpha": alpha, "scenarios": [], "robustness_verdict": "single_categorical_table", "note": "Primary contingency test selected by expected cell counts."}
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc, analysis_mode=analysis_mode)
        if make_plots and res.get("status") in ("ok", "partial_assumption_warning"):
            pt = res.get("primary_test") or {}
            chart_info = render_analysis_chart(
                design="categorical_contingency",
                payload={"row_proportions": res["row_proportions_wilson_ci"], "col_levels": res["col_levels"], "n_total": res["n_complete"], "n_groups": len(res["row_levels"])},
                title=f"Contingency Proportions: {rv} vs {cv}",
                subtitle=f"{pt.get('test', '')}: p={pt.get('p_value')}, Cramer's V={res['effect_sizes']['cramers_v']['estimate']}",
                xlabel=rv,
                ylabel=f"Proportion ({res['col_levels'][0]})",
                out_stem=safe_fig_stem,
                seed=seed,
            )

    elif design.startswith("blocked"):
        res = {
            "design": design,
            "status": design,
            "error": spec.get("error") or f"Blocked analysis: {design}",
            "missing_columns": spec.get("missing_columns", []),
        }
        sens = {"alpha": alpha, "scenarios": [], "robustness_verdict": "inconclusive_blocked", "note": res["error"]}
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc, analysis_mode=analysis_mode)

    else:
        res = {"design": design, "status": "blocked_unknown_design", "error": f"Unsupported design: {design}"}
        sens = {"robustness_verdict": "inconclusive_blocked", "note": res["error"]}
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc, analysis_mode=analysis_mode)

    return {"name": name, "spec": spec, "result": res, "sensitivity": sens, "interpretation": interp}, chart_info


def _is_only_pending_contract(verify_res: Dict[str, Any], contract_audit: Dict[str, Any]) -> bool:
    """True when the engine bundle is 100% sound and only awaits Agent finalize for custom contract keys."""
    if verify_res.get("all_pass"):
        return False
    pending = contract_audit.get("pending_contract_keys") or []
    if not pending:
        return False
    errs = verify_res.get("errors") or []
    return len(errs) == 1 and errs[0].startswith("Pending/missing case.json output_contract fields")


def cmd_inspect(args: argparse.Namespace) -> int:
    manifest = inspect_case_directory(args.input_dir, case_json_path=args.case_json)
    if args.out:
        _write_json(Path(args.out), manifest)
    print(json.dumps(_sanitize_json(manifest), ensure_ascii=False, indent=2))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    _, audit = execute_audited_query(args.db, args.sql, out_csv=args.out_csv)
    if args.audit_json:
        _write_json(Path(args.audit_json), audit)
    print(json.dumps(_sanitize_json(audit), ensure_ascii=False, indent=2))
    return 0 if audit["status"] in ("ok", "empty") else 2


def cmd_verify(args: argparse.Namespace) -> int:
    report = verify_output_bundle(args.out, case_json_path=args.case_json)
    print(json.dumps(_sanitize_json(report), ensure_ascii=False, indent=2))
    return 0 if report["all_pass"] else 2


def cmd_finalize(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    values_src = Path(args.values)
    if not values_src.exists():
        print(json.dumps({"status": "failed", "error": f"Values file not found: {values_src}"}, ensure_ascii=False, indent=2))
        return 2
    case_json_path = args.case_json
    repro_meta_path = out_dir / "environment_snapshot.json"
    env_snap: Dict[str, Any] = {}
    if repro_meta_path.exists():
        try:
            env_snap = json.loads(repro_meta_path.read_text(encoding="utf-8"))
            if not case_json_path and env_snap.get("case_json_path") and Path(env_snap["case_json_path"]).exists():
                case_json_path = str(env_snap["case_json_path"])
        except Exception:
            pass
    if not case_json_path and (out_dir / "_work" / "intake_manifest.json").exists():
        try:
            im = json.loads((out_dir / "_work" / "intake_manifest.json").read_text(encoding="utf-8"))
            if im.get("case_json_path") and Path(im["case_json_path"]).exists():
                case_json_path = str(im["case_json_path"])
        except Exception:
            pass
    if not case_json_path and Path("/input/case.json").exists():
        case_json_path = "/input/case.json"

    try:
        fin_res = finalize_contract_output(out_dir, values_src, case_json_path=case_json_path)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        return 2

    print(json.dumps(_sanitize_json(fin_res), ensure_ascii=False, indent=2))
    return 0 if fin_res["verification"]["all_pass"] else 2


def cmd_run(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    work_dir = Path(args.work) if args.work else (out_dir / "_work")
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    case_id = args.case_id
    case_obj: Optional[Dict[str, Any]] = None
    output_contract: Dict[str, Any] = {"required_keys": [], "field_specs": {}, "expected_files": []}
    if args.case_json and Path(args.case_json).exists():
        case_obj = json.loads(Path(args.case_json).read_text(encoding="utf-8-sig"))
        case_id = case_id or case_obj.get("case_id") or case_obj.get("id")
        output_contract = extract_contract_fields(case_obj)

    plan_obj: Dict[str, Any] = {}
    try:
        if args.plan:
            p_plan = Path(args.plan)
            if not p_plan.is_file():
                raise FileNotFoundError(f"Plan file not found: {args.plan}")
            plan_obj = json.loads(p_plan.read_text(encoding="utf-8-sig"))
        plan_patch = _load_plan_patch(getattr(args, "plan_patch", None))
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        return 2

    cols, raw_rows, src_meta = load_tabular_source(
        args.data,
        sql_table=args.sql_table or plan_patch.get("sql_table") or plan_obj.get("sql_table"),
        sql_query=args.sql_query or plan_patch.get("sql_query") or plan_patch.get("filter_sql") or plan_obj.get("sql_query"),
    )

    sqlite_audits: List[Dict[str, Any]] = []
    if src_meta.get("sqlite_audit"):
        sqlite_audits.append(src_meta["sqlite_audit"])
    if src_meta.get("query_audit"):
        sqlite_audits.append(src_meta["query_audit"])

    for q in plan_obj.get("extra_sql_queries", []):
        if isinstance(q, dict) and q.get("db") and q.get("sql"):
            _, qa = execute_audited_query(q["db"], q["sql"], out_csv=q.get("out_csv"))
            sqlite_audits.append(qa)

    pre_plan = compile_manifest_plan(case_obj, None, plan_obj, cols)

    data_dict = load_data_dictionary(args.dict or plan_obj.get("data_dictionary"))
    if isinstance(plan_patch.get("data_dictionary_overrides"), dict):
        for col_k, spec_v in plan_patch["data_dictionary_overrides"].items():
            if isinstance(spec_v, dict):
                data_dict[str(col_k)] = {**data_dict.get(str(col_k), {}), **spec_v}
    patch_sentinels = [float(x) for x in (plan_patch.get("missing_sentinels") or []) if is_finite(x)]
    sentinels = list(
        dict.fromkeys(
            _parse_float_list(args.missing_sentinels)
            + list(plan_obj.get("missing_sentinels", []))
            + pre_plan["missing_sentinels"]
            + patch_sentinels
        )
    )
    eff_dedup = (
        plan_patch.get("dedup_policy")
        if args.dedup_policy == "auto" and plan_patch.get("dedup_policy")
        else (pre_plan["dedup_policy"] if args.dedup_policy == "auto" and pre_plan["dedup_policy"] else args.dedup_policy)
    ) or plan_obj.get("dedup_policy", "auto")

    cleaning = clean_and_audit_dataset(
        columns=cols,
        raw_rows=raw_rows,
        source_meta=src_meta,
        data_dict=data_dict,
        id_column=args.id_col or plan_patch.get("id_column") or plan_obj.get("id_column"),
        group_column=args.group or plan_patch.get("group_column") or plan_obj.get("group_column"),
        missing_sentinels=sentinels,
        dedup_policy=eff_dedup,
        normalize_mixed_units=not args.no_unit_norm,
        normalize_category_case=args.normalize_category_case or bool(plan_patch.get("normalize_category_case", False)) or bool(plan_obj.get("normalize_category_case", False)),
        drop_domain_impossible=args.drop_domain_impossible or bool(plan_patch.get("drop_domain_impossible", False)) or bool(plan_obj.get("drop_domain_impossible", False)),
    )

    if src_meta.get("fallback_after_embedded_query_failure"):
        cleaning.setdefault("human_confirmations", []).append(
            {
                "category": "sql_subgroup_query_failed",
                "column": None,
                "issue": f"Embedded SQL query failed ({src_meta['fallback_after_embedded_query_failure'].get('error')}); fell back to full table '{sql_table}' for baseline quality audit.",
                "action": "Do NOT treat full-table statistics as the intended SQL subgroup answer until the SQL query is fixed.",
            }
        )

    patch_derives = _normalize_derive_list(plan_patch.get("derive") or plan_patch.get("derived_columns"))
    derived_audit = apply_derived_columns(cleaning, pre_plan["derive_specs"] + patch_derives)
    cols = cleaning["columns"]

    compiled_plan = compile_manifest_plan(case_obj, None, plan_obj, cols)
    has_explicit_flag_design = (args.design and args.design.lower() != "auto") or any(
        getattr(args, k, None) for k in ("outcome", "group", "col1", "col2", "x", "y", "predictors", "row_var", "col_var")
    )
    analysis_mode = "confirmatory" if (compiled_plan["has_explicit_plan"] or has_explicit_flag_design or bool(plan_patch)) else "exploratory"

    global_descriptives = {
        c: describe_vector(
            [r.get(c) for r in cleaning["cleaned_rows"]],
            name=c,
            unit=cleaning["profiles"][c].get("unit"),
            alpha=args.alpha,
            seed=args.seed + i,
            n_boot=min(args.n_boot, 800),
        )
        for i, c in enumerate(cols)
        if cleaning["profiles"][c]["inferred_type"] == "numeric"
    }

    base_specs = (
        list(compiled_plan["compiled_analyses"])
        if compiled_plan["has_explicit_plan"]
        else _auto_plan_analyses(cleaning, args)
    )
    try:
        specs = _apply_plan_patch_to_specs(base_specs, plan_patch, columns=cols)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        return 2
    analyses: List[Dict[str, Any]] = []
    charts: List[Dict[str, Any]] = []
    for idx, spec in enumerate(specs, start=1):
        a_out, c_out = _execute_one_analysis(
            spec=spec,
            cleaning=cleaning,
            alpha=args.alpha,
            seed=args.seed + idx * 100,
            n_boot=args.n_boot,
            out_dir=out_dir,
            make_plots=not args.no_plots and idx <= 6,
            idx=idx,
            analysis_mode=analysis_mode,
        )
        analyses.append(a_out)
        if c_out:
            charts.append(c_out)

    multi_p_summary = _compute_familywise_multiplicity(analyses)

    env_snapshot = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "skill": {"name": SKILL_NAME, "version": __version__},
        "mode": "run",
        "analysis_mode": analysis_mode,
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "math_backends": backend_info(),
        "alpha": args.alpha,
        "seed": args.seed,
        "n_boot": args.n_boot,
        "cwd": str(Path.cwd().resolve()),
        "work_dir": str(work_dir.resolve()),
        "case_json_path": str(Path(args.case_json).resolve()) if (args.case_json and Path(args.case_json).exists()) else None,
        "cli_argv": sys.argv[1:],
    }

    artifacts: List[Dict[str, Any]] = []
    if cols:
        raw_cols = list(raw_rows[0].keys()) if (raw_rows and isinstance(raw_rows[0], dict)) else cols
        raw_snap = write_raw_snapshot_csv(raw_cols, raw_rows, out_dir / "evidence" / "raw_snapshot.csv")
        artifacts.append({"kind": "raw_snapshot", **raw_snap})
        rq_meta = write_row_quality_csv(cleaning, out_dir / "audit" / "row_quality_audit.csv")
        artifacts.append({"kind": "row_quality_audit", **rq_meta})
        c_meta = write_cleaned_csv(cols, cleaning["cleaned_rows"], out_dir / "cleaned_data.csv")
        artifacts.append({"kind": "cleaned_table", **c_meta})
    if cols and len(cleaning["deduplicated_rows"]) < len(cleaning["cleaned_rows"]):
        d_meta = write_cleaned_csv(cols, cleaning["deduplicated_rows"], out_dir / "cleaned_data_deduplicated.csv")
        artifacts.append({"kind": "deduplicated_table", **d_meta})

    clean_audit_export = {
        k: v
        for k, v in cleaning.items()
        if k not in ("cleaned_rows", "deduplicated_rows", "raw_parsed_rows", "dropped_rows", "unparseable_all_records", "domain_impossible_all_records")
    }
    artifacts.append({"kind": "cleaning_audit", **_write_json(out_dir / "cleaning_audit.json", clean_audit_export)})
    artifacts.append({"kind": "cleaning_rules", **_write_json(out_dir / "cleaning_rules.json", cleaning["cleaning_rules"])})
    artifacts.append(
        {
            "kind": "stats_summary",
            **_write_json(
                out_dir / "stats_summary.json",
                {
                    "analysis_mode": analysis_mode,
                    "global_descriptives": global_descriptives,
                    "derived_columns": derived_audit,
                    "analyses": analyses,
                    "familywise_multiplicity_across_analyses": multi_p_summary,
                },
            ),
        }
    )
    artifacts.append({"kind": "environment_snapshot", **_write_json(out_dir / "environment_snapshot.json", env_snapshot)})
    if sqlite_audits:
        artifacts.append({"kind": "sqlite_audit", **_write_json(out_dir / "sqlite_audit.json", sqlite_audits)})

    for c in charts:
        for rf in c.get("rendered_files", []):
            artifacts.append({"kind": f"figure_{rf['format']}", **rf})

    rep_script = generate_reproduce_script(
        {
            "skill_script": str(Path(__file__).resolve()),
            "cwd": str(Path.cwd().resolve()),
            "output_dir": str(out_dir.resolve()),
            "case_json_path": str(Path(args.case_json).resolve()) if (args.case_json and Path(args.case_json).exists()) else None,
            "cli_argv": sys.argv[1:],
        },
        out_dir / "reproduce_analysis.py",
    )
    artifacts.append({"kind": "reproduce_script", **rep_script})

    extra_fields: Optional[Dict[str, Any]] = None
    if isinstance(plan_patch.get("extra_fields"), dict):
        extra_fields = dict(plan_patch["extra_fields"])
    if args.extra_fields_json and Path(args.extra_fields_json).exists():
        loaded_extra = json.loads(Path(args.extra_fields_json).read_text(encoding="utf-8-sig"))
        extra_fields = {**(extra_fields or {}), **loaded_extra}

    prelim_status = determine_run_status(
        cleaning=cleaning,
        analyses=analyses,
        sqlite_audits=sqlite_audits,
        auto_suite_mode=False,
        status_enum=output_contract.get("status_enum"),
    )
    report_md = render_markdown_report(
        case_id=case_id,
        cleaning=cleaning,
        analyses=analyses,
        charts=charts,
        sqlite_audits=sqlite_audits,
        env_snapshot=env_snapshot,
        status=prelim_status,
        global_descriptives=global_descriptives,
        analysis_mode=analysis_mode,
        familywise_multiplicity=multi_p_summary,
        derived_columns_audit=derived_audit,
    )
    rep_path = out_dir / "report.md"
    rep_path.write_text(report_md, encoding="utf-8")
    artifacts.append(
        {"kind": "report_markdown", "path": str(rep_path), "sha256": sha256_file(rep_path), "size_bytes": rep_path.stat().st_size}
    )

    canonical_evidence = assemble_result_json(
        case_id=case_id,
        output_contract=output_contract,
        cleaning=cleaning,
        analyses=analyses,
        charts=charts,
        sqlite_audits=sqlite_audits,
        artifacts=artifacts,
        env_snapshot=env_snapshot,
        extra_fields=extra_fields,
        global_descriptives=global_descriptives,
        analysis_mode=analysis_mode,
        familywise_multiplicity=multi_p_summary,
        derived_columns_audit=derived_audit,
        prune_strict=False,
    )
    _write_json(out_dir / "analysis_evidence.json", canonical_evidence)

    contract_audit: Dict[str, Any] = {}
    result_obj = assemble_result_json(
        case_id=case_id,
        output_contract=output_contract,
        cleaning=cleaning,
        analyses=analyses,
        charts=charts,
        sqlite_audits=sqlite_audits,
        artifacts=artifacts,
        env_snapshot=env_snapshot,
        extra_fields=extra_fields,
        global_descriptives=global_descriptives,
        audit_out=contract_audit,
        analysis_mode=analysis_mode,
        familywise_multiplicity=multi_p_summary,
        derived_columns_audit=derived_audit,
        prune_strict=True,
    )
    _write_json(out_dir / "result.json", result_obj)
    _write_run_log(
        out_dir,
        case_id=case_id,
        analysis_mode=analysis_mode,
        plan_source=compiled_plan["plan_source"],
        source_meta=src_meta,
        cleaning=cleaning,
        n_analyses=len(analyses),
        n_charts=len(charts),
        contract_audit=contract_audit,
        status=str(result_obj.get("status", prelim_status)),
        alpha=args.alpha,
        seed=args.seed,
        n_boot=args.n_boot,
    )

    verify_res = verify_output_bundle(out_dir, case_json_path=args.case_json)
    _write_json(work_dir / "verification_report.json", verify_res)
    pending_keys = contract_audit.get("pending_contract_keys", [])

    summary_out: Dict[str, Any] = {
        "status": result_obj.get("status", prelim_status),
        "case_id": result_obj.get("case_id", case_id),
        "analysis_mode": analysis_mode,
        "output_dir": str(out_dir),
        "n_analyses": len(analyses),
        "n_charts": len(charts),
        "contract_fill_status": contract_audit.get("contract_fill_status"),
        "pending_contract_keys": pending_keys,
        "verification_all_pass": verify_res["all_pass"],
        "verification_errors": verify_res["errors"],
        "verification_warnings": verify_res["warnings"],
        "output_contract_audit": contract_audit,
    }
    raw_run_status = determine_run_status(
        cleaning=cleaning,
        analyses=analyses,
        sqlite_audits=sqlite_audits,
        auto_suite_mode=False,
        status_enum=None,
    )
    if pending_keys:
        summary_out["next_action"] = (
            f"Map pending_contract_keys {pending_keys} in /app/work/contract_values.json using real computed values "
            f"from {out_dir / 'analysis_evidence.json'}, then run: finalize --out {out_dir} --values /app/work/contract_values.json"
            + (f" --case-json {args.case_json}" if args.case_json else "")
        )
    elif raw_run_status == "failed":
        summary_out["next_action"] = "Inspect uncertainty.execution_failures and blocked analyses in stats_summary.json, then revise plan or inputs."
    final_run_st = str(result_obj.get("status", prelim_status))
    print(json.dumps(summary_out, ensure_ascii=False, indent=2))
    if raw_run_status == "failed" or final_run_st in ("failed", "error", "blocked", "fail"):
        return 1
    if verify_res["all_pass"] or _is_only_pending_contract(verify_res, contract_audit):
        return 0
    return 1


def cmd_auto_suite(args: argparse.Namespace) -> int:
    """End-to-end discovery, manifest plan compilation, cleaning, full statistical battery & verification."""
    input_dir = Path(args.input_dir)
    out_dir = Path(args.out)
    work_dir = Path(args.work) if args.work else (out_dir / "_work")
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    case_json_path = args.case_json or (str(input_dir / "case.json") if (input_dir / "case.json").exists() else None)
    manifest = inspect_case_directory(input_dir, case_json_path=case_json_path)
    if case_json_path is None and manifest.get("case_json_path"):
        case_json_path = manifest["case_json_path"]
    _write_json(work_dir / "intake_manifest.json", manifest)

    case_obj = manifest.get("case_raw_object") if isinstance(manifest.get("case_raw_object"), dict) else None
    material_obj = manifest.get("material_metadata") if isinstance(manifest.get("material_metadata"), dict) else None
    case_id = args.case_id or manifest.get("case_id")
    output_contract = manifest.get("output_contract") or {
        "required_keys": [],
        "optional_keys": [],
        "field_specs": {},
        "expected_files": [],
        "additional_properties": True,
        "allowed_top_level_keys": [],
        "status_enum": [],
    }

    task_chunks: List[str] = []
    tmd_path = Path(args.task_md) if args.task_md else (Path(manifest["task_md_path"]) if manifest.get("task_md_path") else None)
    if tmd_path and tmd_path.exists():
        try:
            task_chunks.append(tmd_path.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    if manifest.get("case_metadata"):
        task_chunks.append(json.dumps(manifest["case_metadata"], ensure_ascii=False))
    if material_obj:
        task_chunks.append(json.dumps(material_obj, ensure_ascii=False))
    for wo in manifest.get("artifact_workorders", []):
        if wo.get("kind") == "material_json":
            continue
        if wo.get("content") is not None:
            task_chunks.append(json.dumps(wo["content"], ensure_ascii=False))
        elif wo.get("text_preview"):
            task_chunks.append(str(wo["text_preview"]))
    task_text = "\n".join(task_chunks)

    try:
        plan_patch = _load_plan_patch(getattr(args, "plan_patch", None))
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        return 2
    embedded_queries = extract_embedded_sql_queries(case_obj, material_obj, manifest)
    inline_tables = extract_inline_tables(case_obj, "case.json") + extract_inline_tables(material_obj, "material.json")

    explicit_sql_q = args.sql_query or plan_patch.get("sql_query") or plan_patch.get("filter_sql")
    if not explicit_sql_q and len(embedded_queries) == 1 and manifest.get("sqlite_databases"):
        explicit_sql_q = embedded_queries[0]["sql"]

    data_path, sql_table, sql_query, multi_source_audit = select_primary_source(
        manifest,
        explicit_data=args.data or plan_patch.get("data"),
        explicit_sql_table=args.sql_table or plan_patch.get("sql_table"),
        explicit_sql_query=explicit_sql_q,
    )
    if multi_source_audit.get("selection_error"):
        print(json.dumps({"status": "failed", "error": multi_source_audit["selection_error"]}, ensure_ascii=False, indent=2))
        return 2

    cols: List[str] = []
    raw_rows: List[Dict[str, Any]] = []
    src_meta: Dict[str, Any] = {}
    used_inline_first = False
    used_custom_sql = bool(sql_query)

    if data_path:
        cols, raw_rows, src_meta = load_tabular_source(
            data_path,
            sql_table=sql_table,
            sql_query=sql_query,
        )
        # If an embedded SQL query failed against SQLite, fall back cleanly to the main table for quality audit while retaining the failed query audit!
        if src_meta.get("status") != "ok" and sql_query and not (args.sql_query or plan_patch.get("sql_query") or plan_patch.get("filter_sql")):
            failed_qa = src_meta.get("query_audit")
            cols, raw_rows, src_meta = load_tabular_source(data_path, sql_table=sql_table, sql_query=None)
            used_custom_sql = False
            if failed_qa:
                src_meta["fallback_after_embedded_query_failure"] = failed_qa
    elif inline_tables:
        it0 = inline_tables[0]
        used_inline_first = True
        cols = list(it0["columns"])
        raw_rows = list(it0["rows"])
        raw_bytes = json.dumps(raw_rows, ensure_ascii=False, sort_keys=True).encode("utf-8")
        src_meta = {
            "source_path": it0["label"],
            "format": "inline_json",
            "status": "ok",
            "raw_row_count": len(raw_rows),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        }
        multi_source_audit["selected_source"] = it0["label"]

    if not cols and not raw_rows and not data_path:
        fail_res = {
            "case_id": case_id or "unspecified_case_id",
            "skill": {"name": SKILL_NAME, "version": __version__},
            "status": "failed",
            "summary": f"No supported tabular, inline JSON, or SQLite data source found under {input_dir}.",
            "sources": [],
            "analysis_results": [],
            "uncertainty": {"warnings": [f"No CSV/TSV/JSON/SQLite/inline data source found in {input_dir}."]},
            "change_records": [],
            "seven_scenario_coverage": {
                k: {"checked": True, "note": "No data source available."}
                for k in (
                    "missing_values",
                    "outliers",
                    "duplicate_records",
                    "statistical_assumptions",
                    "chart_selection",
                    "code_execution",
                    "database_fields",
                )
            },
            "artifacts": [],
        }
        _write_json(out_dir / "result.json", fail_res)
        print(json.dumps({"status": "failed", "error": fail_res["summary"]}, ensure_ascii=False, indent=2))
        return 1

    sqlite_audits: List[Dict[str, Any]] = []
    if src_meta.get("sqlite_audit"):
        sqlite_audits.append(src_meta["sqlite_audit"])
    if src_meta.get("query_audit"):
        sqlite_audits.append(src_meta["query_audit"])
    if src_meta.get("fallback_after_embedded_query_failure"):
        sqlite_audits.append(src_meta["fallback_after_embedded_query_failure"])
    for sq_entry in manifest.get("sqlite_databases", []):
        if str(sq_entry.get("path")) != str(data_path) and sq_entry.get("sqlite_audit"):
            sqlite_audits.append(sq_entry["sqlite_audit"])

    # Execute any additional embedded read-only SQL queries and record audit results
    if len(embedded_queries) > 1 and manifest.get("sqlite_databases"):
        primary_db = str(manifest["sqlite_databases"][0]["path"])
        for eq in embedded_queries:
            if eq["sql"] == sql_query:
                continue
            _, qa = execute_audited_query(primary_db, eq["sql"])
            qa["label"] = eq["label"]
            sqlite_audits.append(qa)

    # Profile any distinct secondary datasets / inline tables so no input table is silently dropped
    secondary_summaries: List[Dict[str, Any]] = []
    artifacts: List[Dict[str, Any]] = []
    extra_inlines = inline_tables[1:] if used_inline_first else inline_tables
    for it_idx, it in enumerate(extra_inlines, start=1):
        sec_csv = out_dir / f"cleaned_secondary_inline_{it_idx}.csv"
        s_meta = write_cleaned_csv(it["columns"], it["rows"], sec_csv)
        artifacts.append({"kind": "secondary_cleaned_table", **s_meta})
        secondary_summaries.append(
            {"label": it["label"], "kind": "inline_json", "row_count": len(it["rows"]), "columns": it["columns"], "exported_csv": str(sec_csv)}
        )
    for sec_idx, sec in enumerate(multi_source_audit.get("secondary_sources", []), start=1):
        scols, srows, smeta = load_tabular_source(sec["path"], sql_table=sec.get("sql_table"))
        if smeta.get("status") == "ok" and scols:
            sec_label = f"{sec.get('rel_path') or Path(sec['path']).name}" + (f":{sec['sql_table']}" if sec.get("sql_table") else "")
            sec_csv = out_dir / f"cleaned_secondary_{sec_idx}_{_safe_filename(sec_label, 40)}.csv"
            s_clean = clean_and_audit_dataset(scols, srows, smeta)
            s_meta = write_cleaned_csv(scols, s_clean["cleaned_rows"], sec_csv)
            artifacts.append({"kind": "secondary_cleaned_table", **s_meta})
            secondary_summaries.append(
                {
                    "label": sec_label,
                    "kind": sec["kind"],
                    "row_count": len(s_clean["cleaned_rows"]),
                    "columns": scols,
                    "exported_csv": str(sec_csv),
                }
            )

    pre_plan = compile_manifest_plan(case_obj, material_obj, None, cols)
    data_dict = load_merged_dictionaries(manifest, explicit_dict=args.dict)
    if isinstance(plan_patch.get("data_dictionary_overrides"), dict):
        for col_k, spec_v in plan_patch["data_dictionary_overrides"].items():
            if isinstance(spec_v, dict):
                data_dict[str(col_k)] = {**data_dict.get(str(col_k), {}), **spec_v}
    patch_sentinels = [float(x) for x in (plan_patch.get("missing_sentinels") or []) if is_finite(x)]
    sentinels = list(dict.fromkeys(_parse_float_list(args.missing_sentinels) + pre_plan["missing_sentinels"] + patch_sentinels))
    eff_dedup = (
        plan_patch.get("dedup_policy")
        if args.dedup_policy == "auto" and plan_patch.get("dedup_policy")
        else (pre_plan["dedup_policy"] if args.dedup_policy == "auto" and pre_plan["dedup_policy"] else args.dedup_policy)
    )

    cleaning = clean_and_audit_dataset(
        columns=cols,
        raw_rows=raw_rows,
        source_meta=src_meta,
        data_dict=data_dict,
        id_column=args.id_col or plan_patch.get("id_column"),
        missing_sentinels=sentinels,
        dedup_policy=eff_dedup,
        normalize_mixed_units=not args.no_unit_norm,
        normalize_category_case=args.normalize_category_case or bool(plan_patch.get("normalize_category_case", False)),
        drop_domain_impossible=args.drop_domain_impossible or bool(plan_patch.get("drop_domain_impossible", False)),
    )

    if src_meta.get("fallback_after_embedded_query_failure"):
        cleaning.setdefault("human_confirmations", []).append(
            {
                "category": "sql_subgroup_query_failed",
                "column": None,
                "issue": f"Embedded SQL query failed ({src_meta['fallback_after_embedded_query_failure'].get('error')}); fell back to full table '{sql_table}' for baseline quality audit.",
                "action": "Do NOT treat full-table statistics as the intended SQL subgroup answer until the SQL query is fixed.",
            }
        )

    patch_derives = _normalize_derive_list(plan_patch.get("derive") or plan_patch.get("derived_columns"))
    derived_audit = apply_derived_columns(cleaning, pre_plan["derive_specs"] + patch_derives)
    cols = cleaning["columns"]

    task_guidance = parse_task_guidance(task_text, cols)
    compiled_plan = compile_manifest_plan(case_obj, material_obj, None, cols)

    suite_plan = plan_comprehensive_suite(
        cleaning=cleaning,
        guidance=task_guidance,
        max_group_outcomes=args.max_group_outcomes,
        compiled_plan=compiled_plan,
    )
    if plan_patch:
        try:
            suite_plan["analyses"] = _apply_plan_patch_to_specs(suite_plan.get("analyses") or [], plan_patch, columns=cols)
        except Exception as exc:
            print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
            return 2
        suite_plan["plan_patch_applied"] = True
        if plan_patch.get("replace_analyses") is True:
            suite_plan["analysis_mode"] = "confirmatory"
    analysis_mode = str(suite_plan.get("analysis_mode") or "exploratory")
    _write_json(work_dir / "auto_suite_plan.json", {k: v for k, v in suite_plan.items() if k != "correlation_matrix"})

    global_descriptives = {
        c: describe_vector(
            [r.get(c) for r in cleaning["cleaned_rows"]],
            name=c,
            unit=cleaning["profiles"][c].get("unit"),
            alpha=args.alpha,
            seed=args.seed + i,
            n_boot=min(args.n_boot, 800),
        )
        for i, c in enumerate(cols)
        if cleaning["profiles"][c]["inferred_type"] == "numeric"
    }
    categorical_summaries = {
        c: describe_categorical([r.get(c) for r in cleaning["cleaned_rows"]], name=c, alpha=args.alpha)
        for c in cols
        if cleaning["profiles"][c]["inferred_type"] == "categorical" and cleaning["profiles"][c]["n_unique_non_missing"] <= 30
    }

    corr_mat_res = suite_plan.get("correlation_matrix")
    specs = list(suite_plan.get("analyses") or [])
    charts: List[Dict[str, Any]] = []
    max_plots = 0 if args.no_plots else max(1, int(args.max_plots))

    if max_plots > 0 and corr_mat_res and corr_mat_res.get("status") == "ok":
        hm_chart = render_correlation_heatmap_if_available(corr_mat_res, out_dir, seed=args.seed)
        if hm_chart:
            charts.append(hm_chart)

    plot_budget_left = max(0, max_plots - len(charts))
    priority_designs = {"ols", "contingency", "paired", "corr"}
    plot_indices = set()
    for idx_i, sp in enumerate(specs):
        if len(plot_indices) >= plot_budget_left:
            break
        if sp.get("design") in priority_designs:
            plot_indices.add(idx_i)
    for idx_i, sp in enumerate(specs):
        if len(plot_indices) >= plot_budget_left:
            break
        if idx_i not in plot_indices:
            plot_indices.add(idx_i)

    analyses: List[Dict[str, Any]] = []
    for idx, spec in enumerate(specs, start=1):
        a_out, c_out = _execute_one_analysis(
            spec=spec,
            cleaning=cleaning,
            alpha=args.alpha,
            seed=args.seed + idx * 100,
            n_boot=args.n_boot,
            out_dir=out_dir,
            make_plots=(idx - 1) in plot_indices,
            idx=idx,
            analysis_mode=analysis_mode,
        )
        analyses.append(a_out)
        if c_out:
            charts.append(c_out)

    multi_p_summary = _compute_familywise_multiplicity(analyses)

    env_snapshot = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "skill": {"name": SKILL_NAME, "version": __version__},
        "mode": "auto-suite",
        "analysis_mode": analysis_mode,
        "plan_source": suite_plan.get("plan_source"),
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "math_backends": backend_info(),
        "alpha": args.alpha,
        "seed": args.seed,
        "n_boot": args.n_boot,
        "cwd": str(Path.cwd().resolve()),
        "work_dir": str(work_dir.resolve()),
        "case_json_path": str(Path(case_json_path).resolve()) if (case_json_path and Path(case_json_path).exists()) else None,
        "cli_argv": sys.argv[1:],
    }

    if cols:
        raw_cols = list(raw_rows[0].keys()) if (raw_rows and isinstance(raw_rows[0], dict)) else cols
        raw_snap = write_raw_snapshot_csv(raw_cols, raw_rows, out_dir / "evidence" / "raw_snapshot.csv")
        artifacts.append({"kind": "raw_snapshot", **raw_snap})
        rq_meta = write_row_quality_csv(cleaning, out_dir / "audit" / "row_quality_audit.csv")
        artifacts.append({"kind": "row_quality_audit", **rq_meta})
        c_meta = write_cleaned_csv(cols, cleaning["cleaned_rows"], out_dir / "cleaned_data.csv")
        artifacts.append({"kind": "cleaned_table", **c_meta})
    if cols and len(cleaning["deduplicated_rows"]) < len(cleaning["cleaned_rows"]):
        d_meta = write_cleaned_csv(cols, cleaning["deduplicated_rows"], out_dir / "cleaned_data_deduplicated.csv")
        artifacts.append({"kind": "deduplicated_table", **d_meta})

    clean_audit_export = {
        k: v
        for k, v in cleaning.items()
        if k not in ("cleaned_rows", "deduplicated_rows", "raw_parsed_rows", "dropped_rows", "unparseable_all_records", "domain_impossible_all_records")
    }
    artifacts.append({"kind": "cleaning_audit", **_write_json(out_dir / "cleaning_audit.json", clean_audit_export)})
    artifacts.append({"kind": "cleaning_rules", **_write_json(out_dir / "cleaning_rules.json", cleaning["cleaning_rules"])})
    artifacts.append(
        {
            "kind": "stats_summary",
            **_write_json(
                out_dir / "stats_summary.json",
                {
                    "analysis_mode": analysis_mode,
                    "plan_source": suite_plan.get("plan_source"),
                    "global_descriptives": global_descriptives,
                    "categorical_summaries": categorical_summaries,
                    "derived_columns": derived_audit,
                    "secondary_datasets": secondary_summaries,
                    "correlation_matrix": corr_mat_res,
                    "analyses": analyses,
                    "familywise_multiplicity_across_analyses": multi_p_summary,
                },
            ),
        }
    )
    if corr_mat_res and corr_mat_res.get("status") == "ok":
        artifacts.append({"kind": "correlation_matrix", **_write_json(out_dir / "correlation_matrix.json", corr_mat_res)})
    artifacts.append({"kind": "environment_snapshot", **_write_json(out_dir / "environment_snapshot.json", env_snapshot)})
    if sqlite_audits:
        artifacts.append({"kind": "sqlite_audit", **_write_json(out_dir / "sqlite_audit.json", sqlite_audits)})

    for c in charts:
        for rf in c.get("rendered_files", []):
            artifacts.append({"kind": f"figure_{rf['format']}", **rf})

    rep_script = generate_reproduce_script(
        {
            "skill_script": str(Path(__file__).resolve()),
            "cwd": str(Path.cwd().resolve()),
            "output_dir": str(out_dir.resolve()),
            "case_json_path": str(Path(case_json_path).resolve()) if (case_json_path and Path(case_json_path).exists()) else None,
            "cli_argv": sys.argv[1:],
        },
        out_dir / "reproduce_analysis.py",
    )
    artifacts.append({"kind": "reproduce_script", **rep_script})

    extra_fields: Optional[Dict[str, Any]] = None
    if isinstance(plan_patch.get("extra_fields"), dict):
        extra_fields = dict(plan_patch["extra_fields"])
    if args.extra_fields_json and Path(args.extra_fields_json).exists():
        loaded_extra = json.loads(Path(args.extra_fields_json).read_text(encoding="utf-8-sig"))
        extra_fields = {**(extra_fields or {}), **loaded_extra}

    is_exploratory_suite = analysis_mode == "exploratory"
    raw_run_status = determine_run_status(
        cleaning=cleaning,
        analyses=analyses,
        sqlite_audits=sqlite_audits,
        auto_suite_mode=is_exploratory_suite,
        status_enum=None,
    )
    prelim_status = determine_run_status(
        cleaning=cleaning,
        analyses=analyses,
        sqlite_audits=sqlite_audits,
        auto_suite_mode=is_exploratory_suite,
        status_enum=output_contract.get("status_enum"),
    )
    report_md = render_markdown_report(
        case_id=case_id,
        cleaning=cleaning,
        analyses=analyses,
        charts=charts,
        sqlite_audits=sqlite_audits,
        env_snapshot=env_snapshot,
        status=prelim_status,
        global_descriptives=global_descriptives,
        categorical_summaries=categorical_summaries,
        correlation_matrix_res=corr_mat_res,
        multi_source_audit=multi_source_audit,
        task_guidance=task_guidance,
        analysis_mode=analysis_mode,
        familywise_multiplicity=multi_p_summary,
        derived_columns_audit=derived_audit,
        secondary_dataset_summaries=secondary_summaries,
    )
    rep_path = out_dir / "report.md"
    rep_path.write_text(report_md, encoding="utf-8")
    artifacts.append(
        {"kind": "report_markdown", "path": str(rep_path), "sha256": sha256_file(rep_path), "size_bytes": rep_path.stat().st_size}
    )

    canonical_evidence = assemble_result_json(
        case_id=case_id,
        output_contract=output_contract,
        cleaning=cleaning,
        analyses=analyses,
        charts=charts,
        sqlite_audits=sqlite_audits,
        artifacts=artifacts,
        env_snapshot=env_snapshot,
        extra_fields=extra_fields,
        global_descriptives=global_descriptives,
        categorical_summaries=categorical_summaries,
        correlation_matrix_res=corr_mat_res,
        multi_source_audit=multi_source_audit,
        task_guidance=task_guidance,
        auto_suite_mode=is_exploratory_suite,
        analysis_mode=analysis_mode,
        familywise_multiplicity=multi_p_summary,
        derived_columns_audit=derived_audit,
        secondary_dataset_summaries=secondary_summaries,
        prune_strict=False,
    )
    _write_json(out_dir / "analysis_evidence.json", canonical_evidence)

    contract_audit: Dict[str, Any] = {}
    result_obj = assemble_result_json(
        case_id=case_id,
        output_contract=output_contract,
        cleaning=cleaning,
        analyses=analyses,
        charts=charts,
        sqlite_audits=sqlite_audits,
        artifacts=artifacts,
        env_snapshot=env_snapshot,
        extra_fields=extra_fields,
        global_descriptives=global_descriptives,
        categorical_summaries=categorical_summaries,
        correlation_matrix_res=corr_mat_res,
        multi_source_audit=multi_source_audit,
        task_guidance=task_guidance,
        auto_suite_mode=is_exploratory_suite,
        audit_out=contract_audit,
        analysis_mode=analysis_mode,
        familywise_multiplicity=multi_p_summary,
        derived_columns_audit=derived_audit,
        secondary_dataset_summaries=secondary_summaries,
        prune_strict=True,
    )
    _write_json(out_dir / "result.json", result_obj)
    _write_run_log(
        out_dir,
        case_id=case_id,
        analysis_mode=analysis_mode,
        plan_source=str(suite_plan.get("plan_source") or "auto_exploratory"),
        source_meta=src_meta,
        cleaning=cleaning,
        n_analyses=len(analyses),
        n_charts=len(charts),
        contract_audit=contract_audit,
        status=str(result_obj.get("status", prelim_status)),
        alpha=args.alpha,
        seed=args.seed,
        n_boot=args.n_boot,
    )

    verify_res = verify_output_bundle(out_dir, case_json_path=case_json_path)
    _write_json(work_dir / "verification_report.json", verify_res)
    digest_path = _write_evidence_digest(
        work_dir,
        case_id=case_id,
        status=str(result_obj.get("status", prelim_status)),
        analysis_mode=analysis_mode,
        sql_object="<custom_sql>" if used_custom_sql else sql_table,
        cleaning=cleaning,
        global_descriptives=global_descriptives,
        analyses=analyses,
        multi_p_summary=multi_p_summary,
        multi_source_audit=multi_source_audit,
        secondary_summaries=secondary_summaries,
        sqlite_audits=sqlite_audits,
        contract_audit=contract_audit,
    )
    pending_keys = contract_audit.get("pending_contract_keys", [])

    summary_out: Dict[str, Any] = {
        "status": result_obj.get("status", prelim_status),
        "case_id": result_obj.get("case_id", case_id),
        "analysis_mode": analysis_mode,
        "plan_source": suite_plan.get("plan_source"),
        "primary_source": data_path or src_meta.get("source_path"),
        "sql_object": "<custom_sql>" if used_custom_sql else sql_table,
        "output_dir": str(out_dir),
        "evidence_digest_path": digest_path,
        "promoted_integer_group_columns": suite_plan.get("promoted_integer_group_columns", []),
        "derived_columns_count": len(derived_audit),
        "secondary_datasets_count": len(secondary_summaries),
        "n_analyses": len(analyses),
        "n_correlation_pairs": (corr_mat_res or {}).get("n_pairs", 0),
        "n_charts": len(charts),
        "contract_fill_status": contract_audit.get("contract_fill_status"),
        "auto_mapped_keys": contract_audit.get("auto_mapped_keys", []),
        "pending_contract_keys": pending_keys,
        "verification_all_pass": verify_res["all_pass"],
        "verification_errors": verify_res["errors"],
        "verification_warnings": verify_res["warnings"],
        "output_contract_audit": contract_audit,
    }
    if pending_keys:
        summary_out["next_action"] = (
            f"Map pending_contract_keys {pending_keys} in /app/work/contract_values.json using real computed values "
            f"from {out_dir / 'analysis_evidence.json'}, then run: finalize --out {out_dir} --values /app/work/contract_values.json"
            + (f" --case-json {case_json_path}" if case_json_path else "")
        )
    elif raw_run_status in ("failed", "partial"):
        summary_out["next_action"] = (
            "Inspect uncertainty.execution_failures, human_confirmations, and blocked analyses in stats_summary.json; "
            "fix missing columns/SQL query or supply a corrected --plan-patch."
        )
    final_status_str = str(result_obj.get("status", prelim_status))
    print(json.dumps(summary_out, ensure_ascii=False, indent=2))
    if raw_run_status == "failed" or final_status_str in ("failed", "error", "blocked", "fail"):
        return 1
    if verify_res["all_pass"] or _is_only_pending_contract(verify_res, contract_audit):
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run_stat_audit.py", description="Scientific Statistical Analysis & Result Interpretation CLI")
    p.add_argument("--version", action="version", version=f"{SKILL_NAME} {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    p_auto = sub.add_parser("auto-suite", help="End-to-end discovery, manifest plan/derive compilation, cleaning, statistical suite, charts & verification")
    p_auto.add_argument("--input-dir", required=True, help="Case input directory (e.g. /input)")
    p_auto.add_argument("--out", required=True, help="Final output directory (e.g. /app/output)")
    p_auto.add_argument("--work", default=None, help="Working directory (e.g. /app/work)")
    p_auto.add_argument("--case-json", default=None, help="Optional explicit case.json path")
    p_auto.add_argument("--case-id", default=None, help="Optional case_id override")
    p_auto.add_argument("--task-md", default=None, help="Optional explicit task.md path for keyword guidance")
    p_auto.add_argument("--data", default=None, help="Optional explicit data file override")
    p_auto.add_argument("--sql-table", default=None, help="Optional SQLite table/view override")
    p_auto.add_argument("--sql-query", default=None, help="Optional read-only SQL query override")
    p_auto.add_argument("--dict", default=None, help="Optional explicit data dictionary override")
    p_auto.add_argument("--id-col", default=None)
    p_auto.add_argument("--missing-sentinels", default=None)
    p_auto.add_argument("--dedup-policy", default="auto", choices=["auto", "drop_exact", "keep_all"])
    p_auto.add_argument("--no-unit-norm", action="store_true")
    p_auto.add_argument("--normalize-category-case", action="store_true")
    p_auto.add_argument("--drop-domain-impossible", action="store_true")
    p_auto.add_argument("--plan-patch", default=None, help="Small (<1KB) incremental JSON patch to add/drop analyses, derive columns, or override SQL/sentinels/units")
    p_auto.add_argument("--extra-fields-json", default=None, help="JSON file of extra case-specific output_contract fields")
    p_auto.add_argument("--max-group-outcomes", type=int, default=25)
    p_auto.add_argument("--max-plots", type=int, default=6)
    p_auto.add_argument("--alpha", type=float, default=0.05)
    p_auto.add_argument("--seed", type=int, default=42)
    p_auto.add_argument("--n-boot", type=int, default=1000)
    p_auto.add_argument("--no-plots", action="store_true")
    p_auto.set_defaults(func=cmd_auto_suite)

    p_fin = sub.add_parser("finalize", help="Atomically overlay contract_values.json onto analysis_evidence.json -> result.json and validate")
    p_fin.add_argument("--out", required=True, help="Output directory containing analysis_evidence.json (e.g. /app/output)")
    p_fin.add_argument("--values", required=True, help="Path to contract_values.json mapping custom output_contract keys")
    p_fin.add_argument("--case-json", default=None, help="Path to /input/case.json")
    p_fin.set_defaults(func=cmd_finalize)

    p_ins = sub.add_parser("inspect", help="Inspect case input directory, output_contract, and SQLite/CSV schemas")
    p_ins.add_argument("--input-dir", required=True)
    p_ins.add_argument("--case-json", default=None)
    p_ins.add_argument("--out", default=None)
    p_ins.set_defaults(func=cmd_inspect)

    p_q = sub.add_parser("query", help="Execute audited read-only SQLite query")
    p_q.add_argument("--db", required=True)
    p_q.add_argument("--sql", required=True)
    p_q.add_argument("--out-csv", default=None)
    p_q.add_argument("--audit-json", default=None)
    p_q.set_defaults(func=cmd_query)

    p_v = sub.add_parser("verify", help="Verify output bundle against contract, JSON schema types, and zero-drift checks")
    p_v.add_argument("--out", required=True)
    p_v.add_argument("--case-json", default=None)
    p_v.set_defaults(func=cmd_verify)

    p_r = sub.add_parser("run", help="Run full cleaning, assumption-first stats, charts, report, and result.json")
    p_r.add_argument("--data", required=True, help="Input CSV, TSV, JSON, or SQLite database path")
    p_r.add_argument("--out", required=True, help="Output directory (e.g. /app/output)")
    p_r.add_argument("--work", default=None, help="Working directory (e.g. /app/work)")
    p_r.add_argument("--case-json", default=None, help="Path to /input/case.json")
    p_r.add_argument("--case-id", default=None, help="Override case_id")
    p_r.add_argument("--dict", default=None, help="Path to data dictionary JSON/CSV")
    p_r.add_argument("--sql-table", default=None, help="SQLite table name to read")
    p_r.add_argument("--sql-query", default=None, help="Read-only SQL query to extract analysis table")
    p_r.add_argument("--plan", default=None, help="Declarative JSON analysis plan")
    p_r.add_argument("--plan-patch", default=None, help="Small (<1KB) incremental JSON patch merged onto plan/auto specs")
    p_r.add_argument("--design", default="auto", choices=["auto", "group", "paired", "corr", "ols", "contingency"])
    p_r.add_argument("--outcome", default=None)
    p_r.add_argument("--group", default=None)
    p_r.add_argument("--col1", default=None)
    p_r.add_argument("--col2", default=None)
    p_r.add_argument("--x", default=None)
    p_r.add_argument("--y", default=None)
    p_r.add_argument("--predictors", default=None, help="Comma-separated predictor columns for OLS")
    p_r.add_argument("--row-var", default=None)
    p_r.add_argument("--col-var", default=None)
    p_r.add_argument("--id-col", default=None)
    p_r.add_argument("--missing-sentinels", default=None, help="Comma-separated numeric missing sentinels, e.g. -999,9999")
    p_r.add_argument("--dedup-policy", default="auto", choices=["auto", "drop_exact", "keep_all"])
    p_r.add_argument("--no-unit-norm", action="store_true")
    p_r.add_argument("--normalize-category-case", action="store_true")
    p_r.add_argument("--drop-domain-impossible", action="store_true")
    p_r.add_argument("--extra-fields-json", default=None, help="JSON file of extra case-specific output_contract fields")
    p_r.add_argument("--alpha", type=float, default=0.05)
    p_r.add_argument("--seed", type=int, default=42)
    p_r.add_argument("--n-boot", type=int, default=1500)
    p_r.add_argument("--no-plots", action="store_true")
    p_r.set_defaults(func=cmd_run)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
