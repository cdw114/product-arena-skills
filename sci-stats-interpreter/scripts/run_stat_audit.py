#!/usr/bin/env python3
"""Unified CLI entrypoint for the sci-stats-interpreter Skill.

Subcommands:
  auto-suite  Zero-manual-plan end-to-end discovery, cleaning, multi-analysis suite, charts & verified result.json.
  inspect     Inspect /input directory, case.json output_contract, CSV/JSON/SQLite schemas.
  query       Run an audited read-only SQLite query and export CSV + audit log.
  run         Execute explicit/planned data cleaning, assumption-first stats, charts, report & result.json.
  verify      Independently audit output directory for contract compliance & zero-drift integrity.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Ensure package import works whether invoked via `python scripts/run_stat_audit.py` or `-m`
_SCRIPT_DIR = Path(__file__).resolve().parent
_SKILL_ROOT = _SCRIPT_DIR.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from scripts import SKILL_NAME, __version__
from scripts.auto_suite import (
    load_merged_dictionaries,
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
    generate_reproduce_script,
    inspect_case_directory,
    render_markdown_report,
    verify_output_bundle,
)
from scripts.data_audit import (
    clean_and_audit_dataset,
    load_data_dictionary,
    load_tabular_source,
    write_cleaned_csv,
)
from scripts.math_core import adjust_pvalues, backend_info, is_finite
from scripts.sqlite_audit import execute_audited_query, inspect_sqlite, sha256_file
from scripts.stats_engine import (
    build_sensitivity_matrix,
    compare_k_groups,
    compare_paired,
    compare_two_groups,
    contingency_analysis,
    correlation_analysis,
    describe_categorical,
    describe_vector,
    interpret_analysis,
    ols_regression,
)


def _write_json(path: Path, obj: Any) -> Dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    clean_obj = _sanitize_json(obj)
    text = json.dumps(clean_obj, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")
    return {"path": str(path), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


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
    """Load an optional small (< 1 KB) incremental plan patch JSON."""
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.exists():
        return {}
    obj = json.loads(p.read_text(encoding="utf-8-sig"))
    return obj if isinstance(obj, dict) else {}


def _apply_plan_patch_to_specs(
    base_specs: Sequence[Dict[str, Any]],
    patch: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Incrementally merge a small plan patch onto auto/base analysis specs without rewriting everything."""
    if not patch:
        return list(base_specs)
    if patch.get("replace_analyses") is True and isinstance(patch.get("analyses"), list):
        return [dict(s) for s in patch["analyses"] if isinstance(s, dict)]

    drop_set = {str(n) for n in (patch.get("drop_analyses") or [])}
    merged: List[Dict[str, Any]] = [dict(s) for s in base_specs if str(s.get("name", "")) not in drop_set]
    name_to_idx = {str(s.get("name", "")): i for i, s in enumerate(merged) if s.get("name")}

    add_list: List[Dict[str, Any]] = []
    for key in ("add_analyses", "analyses"):
        if isinstance(patch.get(key), list):
            add_list.extend(s for s in patch[key] if isinstance(s, dict))

    for sp in add_list:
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
    """Build analysis specification list from explicit flags or automatic schema inference."""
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

    # Auto mode: choose natural designs from column structure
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
        # Analyze up to 3 numeric outcomes by the primary grouping factor
        for out_c in num_cols[:3]:
            specs.append({"name": f"group_comparison_{out_c}_by_{grp}", "design": "group", "outcome": out_c, "group": grp})
    elif len(num_cols) >= 2:
        target = args.outcome or num_cols[-1]
        preds = [c for c in num_cols if c != target]
        specs.append({"name": f"ols_{target}", "design": "ols", "outcome": target, "predictors": preds[:8]})
        specs.append({"name": f"correlation_{preds[0]}_vs_{target}", "design": "corr", "x": preds[0], "y": target})
    elif len(cat_cols) >= 2:
        specs.append({"name": f"contingency_{cat_cols[0]}_x_{cat_cols[1]}", "design": "contingency", "row_var": cat_cols[0], "col_var": cat_cols[1]})
    return specs


def _safe_filename(name: str, max_len: int = 80) -> str:
    """Sanitize analysis/column name into a flat, cross-platform filename stem."""
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(name).strip())
    cleaned = cleaned.replace("..", "_")
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    if not cleaned:
        cleaned = "analysis"
    return cleaned[:max_len]


def _execute_one_analysis(
    spec: Dict[str, Any],
    cleaning: Dict[str, Any],
    alpha: float,
    seed: int,
    n_boot: int,
    out_dir: Path,
    make_plots: bool,
    idx: int,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Run one analysis spec + sensitivity matrix + interpretation + optional chart."""
    rows = cleaning["cleaned_rows"]
    dedup_rows = cleaning["deduplicated_rows"]
    profiles = cleaning["profiles"]
    units = {c: str(p.get("unit") or "unspecified") for c, p in profiles.items()}
    design = str(spec.get("design", "group")).lower()
    name = str(spec.get("name") or f"analysis_{idx}")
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
                grp_map[str(gv)].append(r.get(outcome))
        ordered = {k: grp_map[k] for k in sorted(grp_map.keys())}
        if len(ordered) == 2:
            g1, g2 = list(ordered.keys())
            res = compare_two_groups(g1, ordered[g1], g2, ordered[g2], outcome_name=outcome, unit=unit_str, alpha=alpha, seed=seed, n_boot=n_boot)
        else:
            res = compare_k_groups(ordered, outcome_name=outcome, unit=unit_str, alpha=alpha, seed=seed, n_boot=n_boot)
        outlier_indices = cleaning.get("outlier_audit", {}).get(outcome, {}).get("union_outlier_indices", [])
        sens = build_sensitivity_matrix(res, rows, dedup_rows, outlier_indices, sens_spec, alpha=alpha, seed=seed)
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc)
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
        unit_str = units.get(c1) if units.get(c1) == units.get(c2) else f"{units.get(c1)} / {units.get(c2)}"
        res = compare_paired(c1, [r.get(c1) for r in rows], c2, [r.get(c2) for r in rows], unit=unit_str, alpha=alpha, seed=seed, n_boot=n_boot)
        outlier_indices = sorted(
            set(cleaning.get("outlier_audit", {}).get(c1, {}).get("union_outlier_indices", []))
            | set(cleaning.get("outlier_audit", {}).get(c2, {}).get("union_outlier_indices", []))
        )
        sens = build_sensitivity_matrix(res, rows, dedup_rows, outlier_indices, sens_spec, alpha=alpha, seed=seed)
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc)
        if make_plots and res.get("status") in ("ok", "partial_degenerate"):
            x1p, x2p = [], []
            for r in rows:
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
        res = correlation_analysis(xv, [r.get(xv) for r in rows], yv, [r.get(yv) for r in rows], x_unit=units.get(xv), y_unit=units.get(yv), alpha=alpha, seed=seed, n_boot=n_boot)
        outlier_indices = sorted(
            set(cleaning.get("outlier_audit", {}).get(xv, {}).get("union_outlier_indices", []))
            | set(cleaning.get("outlier_audit", {}).get(yv, {}).get("union_outlier_indices", []))
        )
        sens = build_sensitivity_matrix(res, rows, dedup_rows, outlier_indices, sens_spec, alpha=alpha, seed=seed)
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc)
        if make_plots and res.get("status") == "ok":
            xs, ys = [], []
            for r in rows:
                a, b = r.get(xv), r.get(yv)
                if a is not None and b is not None and is_finite(a) and is_finite(b):
                    xs.append(float(a))
                    ys.append(float(b))
            pt = res.get("primary_test") or {}
            coef = pt.get("r") if "r" in pt else pt.get("rho")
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
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc)
        if make_plots and res.get("status") == "ok":
            # Plot observed vs strongest/first predictor (or predicted)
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
        res = contingency_analysis(rows, rv, cv, alpha=alpha, seed=seed, n_boot=n_boot)
        sens = {"alpha": alpha, "scenarios": [], "robustness_verdict": "single_categorical_table", "note": "Primary contingency test selected by expected cell counts."}
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc)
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

    else:
        res = {"design": design, "status": "blocked_unknown_design", "error": f"Unsupported design: {design}"}
        sens = {"robustness_verdict": "inconclusive_blocked", "note": res["error"]}
        interp = interpret_analysis(res, sensitivity=sens, human_confirmations=hc)

    return {"name": name, "spec": spec, "result": res, "sensitivity": sens, "interpretation": interp}, chart_info


def cmd_inspect(args: argparse.Namespace) -> int:
    manifest = inspect_case_directory(args.input_dir, case_json_path=args.case_json)
    if args.out:
        _write_json(Path(args.out), manifest)
    print(json.dumps(_sanitize_json(manifest), ensure_ascii=False, indent=2))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    rows, audit = execute_audited_query(args.db, args.sql, out_csv=args.out_csv)
    if args.audit_json:
        _write_json(Path(args.audit_json), audit)
    print(json.dumps(_sanitize_json(audit), ensure_ascii=False, indent=2))
    return 0 if audit["status"] in ("ok", "empty") else 2


def cmd_verify(args: argparse.Namespace) -> int:
    report = verify_output_bundle(args.out, case_json_path=args.case_json)
    print(json.dumps(_sanitize_json(report), ensure_ascii=False, indent=2))
    return 0 if report["all_pass"] else 2


def cmd_run(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    work_dir = Path(args.work) if args.work else (out_dir / "_work")
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    # Load case.json contract if provided
    case_id = args.case_id
    output_contract: Dict[str, Any] = {"required_keys": [], "field_specs": {}, "expected_files": []}
    if args.case_json and Path(args.case_json).exists():
        cobj = json.loads(Path(args.case_json).read_text(encoding="utf-8-sig"))
        case_id = case_id or cobj.get("case_id") or cobj.get("id")
        output_contract = extract_contract_fields(cobj)

    plan_obj: Dict[str, Any] = {}
    if args.plan and Path(args.plan).exists():
        plan_obj = json.loads(Path(args.plan).read_text(encoding="utf-8-sig"))
    plan_patch = _load_plan_patch(getattr(args, "plan_patch", None))

    # Load data source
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

    # Also run any extra audit SQL queries defined in plan
    for q in plan_obj.get("extra_sql_queries", []):
        if isinstance(q, dict) and q.get("db") and q.get("sql"):
            _, qa = execute_audited_query(q["db"], q["sql"], out_csv=q.get("out_csv"))
            sqlite_audits.append(qa)

    data_dict = load_data_dictionary(args.dict or plan_obj.get("data_dictionary"))
    if isinstance(plan_patch.get("data_dictionary_overrides"), dict):
        for col_k, spec_v in plan_patch["data_dictionary_overrides"].items():
            if isinstance(spec_v, dict):
                data_dict[str(col_k)] = {**data_dict.get(str(col_k), {}), **spec_v}
    patch_sentinels = [float(x) for x in (plan_patch.get("missing_sentinels") or []) if is_finite(x)]
    sentinels = list(dict.fromkeys(_parse_float_list(args.missing_sentinels) + list(plan_obj.get("missing_sentinels", [])) + patch_sentinels))

    cleaning = clean_and_audit_dataset(
        columns=cols,
        raw_rows=raw_rows,
        source_meta=src_meta,
        data_dict=data_dict,
        id_column=args.id_col or plan_patch.get("id_column") or plan_obj.get("id_column"),
        group_column=args.group or plan_patch.get("group_column") or plan_obj.get("group_column"),
        missing_sentinels=sentinels,
        dedup_policy=(plan_patch.get("dedup_policy") if args.dedup_policy == "auto" and plan_patch.get("dedup_policy") else args.dedup_policy) or plan_obj.get("dedup_policy", "auto"),
        normalize_mixed_units=not args.no_unit_norm,
        normalize_category_case=args.normalize_category_case or bool(plan_patch.get("normalize_category_case", False)) or bool(plan_obj.get("normalize_category_case", False)),
        drop_domain_impossible=args.drop_domain_impossible or bool(plan_patch.get("drop_domain_impossible", False)) or bool(plan_obj.get("drop_domain_impossible", False)),
    )

    # Global numeric descriptives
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

    # Determine analyses to execute
    base_specs = list(plan_obj.get("analyses", [])) if plan_obj.get("analyses") else _auto_plan_analyses(cleaning, args)
    specs = _apply_plan_patch_to_specs(base_specs, plan_patch)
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
            make_plots=not args.no_plots,
            idx=idx,
        )
        analyses.append(a_out)
        if c_out:
            charts.append(c_out)

    # Multi-analysis multiplicity summary if multiple primary tests were run
    multi_p_summary = None
    if len(analyses) >= 2:
        raw_ps = []
        names_p = []
        for a in analyses:
            pt = a["result"].get("primary_test") or a["result"].get("model_fit") or {}
            pv = pt.get("p_value")
            if pv is not None and is_finite(pv):
                raw_ps.append(float(pv))
                names_p.append(a["name"])
        if len(raw_ps) >= 2:
            p_holm = adjust_pvalues(raw_ps, "holm")
            p_bh = adjust_pvalues(raw_ps, "bh")
            multi_p_summary = {
                "n_tests_in_family": len(raw_ps),
                "adjustments": [
                    {
                        "analysis": nm,
                        "p_raw": round(pr, 8),
                        "p_holm": round(ph, 8),
                        "p_bh_fdr": round(pb, 8),
                    }
                    for nm, pr, ph, pb in zip(names_p, raw_ps, p_holm, p_bh)
                ],
            }

    env_snapshot = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "skill": {"name": SKILL_NAME, "version": __version__},
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "math_backends": backend_info(),
        "alpha": args.alpha,
        "seed": args.seed,
        "n_boot": args.n_boot,
        "cli_argv": sys.argv[1:],
    }

    artifacts: List[Dict[str, Any]] = []
    if cols and cleaning["cleaned_rows"]:
        c_meta = write_cleaned_csv(cols, cleaning["cleaned_rows"], out_dir / "cleaned_data.csv")
        artifacts.append({"kind": "cleaned_table", **c_meta})
    if cols and len(cleaning["deduplicated_rows"]) < len(cleaning["cleaned_rows"]):
        d_meta = write_cleaned_csv(cols, cleaning["deduplicated_rows"], out_dir / "cleaned_data_deduplicated.csv")
        artifacts.append({"kind": "deduplicated_table", **d_meta})

    clean_audit_export = {k: v for k, v in cleaning.items() if k not in ("cleaned_rows", "deduplicated_rows", "raw_parsed_rows", "dropped_rows")}
    artifacts.append({"kind": "cleaning_audit", **_write_json(out_dir / "cleaning_audit.json", clean_audit_export)})
    artifacts.append({"kind": "cleaning_rules", **_write_json(out_dir / "cleaning_rules.json", cleaning["cleaning_rules"])})
    artifacts.append(
        {
            "kind": "stats_summary",
            **_write_json(
                out_dir / "stats_summary.json",
                {
                    "global_descriptives": global_descriptives,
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

    # Render report.md before final result assembly so export_artifact / content_map /
    # artifacts all include report.md with its true SHA-256 and strict pruning stays intact.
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
    )
    rep_path = out_dir / "report.md"
    rep_path.write_text(report_md, encoding="utf-8")
    rep_art_idx = len(artifacts)
    artifacts.append(
        {"kind": "report_markdown", "path": str(rep_path), "sha256": sha256_file(rep_path), "size_bytes": rep_path.stat().st_size}
    )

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
    )
    if result_obj.get("status") != prelim_status:
        report_md = render_markdown_report(
            case_id=case_id,
            cleaning=cleaning,
            analyses=analyses,
            charts=charts,
            sqlite_audits=sqlite_audits,
            env_snapshot=env_snapshot,
            status=result_obj.get("status", prelim_status),
        )
        rep_path.write_text(report_md, encoding="utf-8")
        artifacts[rep_art_idx] = {
            "kind": "report_markdown",
            "path": str(rep_path),
            "sha256": sha256_file(rep_path),
            "size_bytes": rep_path.stat().st_size,
        }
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
        )

    _write_json(out_dir / "result.json", result_obj)
    verify_res = verify_output_bundle(out_dir, case_json_path=args.case_json)
    _write_json(work_dir / "verification_report.json", verify_res)

    summary_out = {
        "status": result_obj.get("status", prelim_status),
        "case_id": result_obj.get("case_id", case_id),
        "output_dir": str(out_dir),
        "n_analyses": len(analyses),
        "n_charts": len(charts),
        "verification_all_pass": verify_res["all_pass"],
        "verification_errors": verify_res["errors"],
        "verification_warnings": verify_res["warnings"],
        "auto_synthesized_keys": contract_audit.get("auto_synthesized_keys", []),
        "output_contract_audit": contract_audit,
    }
    print(json.dumps(summary_out, ensure_ascii=False, indent=2))
    return 0 if verify_res["all_pass"] else 1


def cmd_auto_suite(args: argparse.Namespace) -> int:
    """Zero-manual-plan end-to-end discovery, cleaning, multi-analysis suite, charts & verification."""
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

    # Collect lightweight task guidance from task.md + case.json + material.json + artifacts/* workorders
    task_chunks: List[str] = []
    tmd_path = Path(args.task_md) if args.task_md else (Path(manifest["task_md_path"]) if manifest.get("task_md_path") else None)
    if tmd_path and tmd_path.exists():
        try:
            task_chunks.append(tmd_path.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    if manifest.get("case_metadata"):
        task_chunks.append(json.dumps(manifest["case_metadata"], ensure_ascii=False))
    if manifest.get("material_metadata"):
        task_chunks.append(json.dumps(manifest["material_metadata"], ensure_ascii=False))
    for wo in manifest.get("artifact_workorders", []):
        if wo.get("kind") == "material_json":
            continue
        if wo.get("content") is not None:
            task_chunks.append(json.dumps(wo["content"], ensure_ascii=False))
        elif wo.get("text_preview"):
            task_chunks.append(str(wo["text_preview"]))
    task_text = "\n".join(task_chunks)

    plan_patch = _load_plan_patch(getattr(args, "plan_patch", None))
    data_path, sql_table, sql_query, multi_source_audit = select_primary_source(
        manifest,
        explicit_data=args.data or plan_patch.get("data"),
        explicit_sql_table=args.sql_table or plan_patch.get("sql_table"),
        explicit_sql_query=args.sql_query or plan_patch.get("sql_query") or plan_patch.get("filter_sql"),
    )
    if not data_path:
        fail_res = {
            "case_id": case_id or "unspecified_case_id",
            "skill": {"name": SKILL_NAME, "version": __version__},
            "status": "failed",
            "summary": f"No supported tabular or SQLite data source found under {input_dir}.",
            "sources": [],
            "analysis_results": [],
            "uncertainty": {"warnings": [f"No CSV/TSV/JSON/SQLite data source found in {input_dir}."]},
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

    cols, raw_rows, src_meta = load_tabular_source(
        data_path,
        sql_table=sql_table,
        sql_query=sql_query,
    )
    sqlite_audits: List[Dict[str, Any]] = []
    if src_meta.get("sqlite_audit"):
        sqlite_audits.append(src_meta["sqlite_audit"])
    if src_meta.get("query_audit"):
        sqlite_audits.append(src_meta["query_audit"])
    # Also retain schema audits of any additional SQLite databases in /input
    for sq_entry in manifest.get("sqlite_databases", []):
        if str(sq_entry.get("path")) != str(data_path) and sq_entry.get("sqlite_audit"):
            sqlite_audits.append(sq_entry["sqlite_audit"])

    data_dict = load_merged_dictionaries(manifest, explicit_dict=args.dict)
    if isinstance(plan_patch.get("data_dictionary_overrides"), dict):
        for col_k, spec_v in plan_patch["data_dictionary_overrides"].items():
            if isinstance(spec_v, dict):
                data_dict[str(col_k)] = {**data_dict.get(str(col_k), {}), **spec_v}
    patch_sentinels = [float(x) for x in (plan_patch.get("missing_sentinels") or []) if is_finite(x)]
    sentinels = list(dict.fromkeys(_parse_float_list(args.missing_sentinels) + patch_sentinels))
    task_guidance = parse_task_guidance(task_text, cols)

    cleaning = clean_and_audit_dataset(
        columns=cols,
        raw_rows=raw_rows,
        source_meta=src_meta,
        data_dict=data_dict,
        id_column=args.id_col or plan_patch.get("id_column"),
        missing_sentinels=sentinels,
        dedup_policy=(plan_patch.get("dedup_policy") if args.dedup_policy == "auto" and plan_patch.get("dedup_policy") else args.dedup_policy),
        normalize_mixed_units=not args.no_unit_norm,
        normalize_category_case=args.normalize_category_case or bool(plan_patch.get("normalize_category_case", False)),
        drop_domain_impossible=args.drop_domain_impossible or bool(plan_patch.get("drop_domain_impossible", False)),
    )

    suite_plan = plan_comprehensive_suite(
        cleaning=cleaning,
        guidance=task_guidance,
        max_group_outcomes=args.max_group_outcomes,
    )
    if plan_patch:
        suite_plan["analyses"] = _apply_plan_patch_to_specs(suite_plan.get("analyses") or [], plan_patch)
        suite_plan["plan_patch_applied"] = True
    _write_json(work_dir / "auto_suite_plan.json", {k: v for k, v in suite_plan.items() if k != "correlation_matrix"})

    # Global descriptives for ALL numeric & categorical columns (after any integer-class promotion)
    global_descriptives = {
        c: describe_vector(
            [r.get(c) for r in cleaning["cleaned_rows"]],
            name=c,
            unit=cleaning["profiles"][c].get("unit"),
            alpha=args.alpha,
            seed=args.seed + i,
            n_boot=min(args.n_boot, 600),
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

    # Prioritize correlation heatmap first when >= 2 numeric features exist
    if max_plots > 0 and corr_mat_res and corr_mat_res.get("status") == "ok":
        hm_chart = render_correlation_heatmap_if_available(corr_mat_res, out_dir, seed=args.seed)
        if hm_chart:
            charts.append(hm_chart)

    # Smart plot allocation across analyses: prioritize OLS, contingency, paired, and top group/corr charts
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
        )
        analyses.append(a_out)
        if c_out:
            charts.append(c_out)

    # Familywise multiplicity across all executed primary tests
    multi_p_summary = None
    if len(analyses) >= 2:
        raw_ps, names_p = [], []
        for a in analyses:
            pt = a["result"].get("primary_test") or a["result"].get("model_fit") or {}
            pv = pt.get("p_value")
            if pv is not None and is_finite(pv):
                raw_ps.append(float(pv))
                names_p.append(a["name"])
        if len(raw_ps) >= 2:
            p_holm = adjust_pvalues(raw_ps, "holm")
            p_bh = adjust_pvalues(raw_ps, "bh")
            multi_p_summary = {
                "n_tests_in_family": len(raw_ps),
                "adjustments": [
                    {"analysis": nm, "p_raw": round(pr, 8), "p_holm": round(ph, 8), "p_bh_fdr": round(pb, 8)}
                    for nm, pr, ph, pb in zip(names_p, raw_ps, p_holm, p_bh)
                ],
            }

    env_snapshot = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "skill": {"name": SKILL_NAME, "version": __version__},
        "mode": "auto-suite",
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "math_backends": backend_info(),
        "alpha": args.alpha,
        "seed": args.seed,
        "n_boot": args.n_boot,
        "cli_argv": sys.argv[1:],
    }

    artifacts: List[Dict[str, Any]] = []
    if cols and cleaning["cleaned_rows"]:
        c_meta = write_cleaned_csv(cols, cleaning["cleaned_rows"], out_dir / "cleaned_data.csv")
        artifacts.append({"kind": "cleaned_table", **c_meta})
    if cols and len(cleaning["deduplicated_rows"]) < len(cleaning["cleaned_rows"]):
        d_meta = write_cleaned_csv(cols, cleaning["deduplicated_rows"], out_dir / "cleaned_data_deduplicated.csv")
        artifacts.append({"kind": "deduplicated_table", **d_meta})

    clean_audit_export = {k: v for k, v in cleaning.items() if k not in ("cleaned_rows", "deduplicated_rows", "raw_parsed_rows", "dropped_rows")}
    artifacts.append({"kind": "cleaning_audit", **_write_json(out_dir / "cleaning_audit.json", clean_audit_export)})
    artifacts.append({"kind": "cleaning_rules", **_write_json(out_dir / "cleaning_rules.json", cleaning["cleaning_rules"])})
    artifacts.append(
        {
            "kind": "stats_summary",
            **_write_json(
                out_dir / "stats_summary.json",
                {
                    "global_descriptives": global_descriptives,
                    "categorical_summaries": categorical_summaries,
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
        auto_suite_mode=True,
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
    )
    rep_path = out_dir / "report.md"
    rep_path.write_text(report_md, encoding="utf-8")
    rep_art_idx = len(artifacts)
    artifacts.append(
        {"kind": "report_markdown", "path": str(rep_path), "sha256": sha256_file(rep_path), "size_bytes": rep_path.stat().st_size}
    )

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
        auto_suite_mode=True,
        audit_out=contract_audit,
    )
    if result_obj.get("status") != prelim_status:
        report_md = render_markdown_report(
            case_id=case_id,
            cleaning=cleaning,
            analyses=analyses,
            charts=charts,
            sqlite_audits=sqlite_audits,
            env_snapshot=env_snapshot,
            status=result_obj.get("status", prelim_status),
            global_descriptives=global_descriptives,
            categorical_summaries=categorical_summaries,
            correlation_matrix_res=corr_mat_res,
            multi_source_audit=multi_source_audit,
            task_guidance=task_guidance,
        )
        rep_path.write_text(report_md, encoding="utf-8")
        artifacts[rep_art_idx] = {
            "kind": "report_markdown",
            "path": str(rep_path),
            "sha256": sha256_file(rep_path),
            "size_bytes": rep_path.stat().st_size,
        }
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
            auto_suite_mode=True,
            audit_out=contract_audit,
        )

    _write_json(out_dir / "result.json", result_obj)
    verify_res = verify_output_bundle(out_dir, case_json_path=case_json_path)
    _write_json(work_dir / "verification_report.json", verify_res)

    summary_out = {
        "status": result_obj.get("status", prelim_status),
        "case_id": result_obj.get("case_id", case_id),
        "primary_source": data_path,
        "sql_object": sql_table,
        "output_dir": str(out_dir),
        "promoted_integer_group_columns": suite_plan.get("promoted_integer_group_columns", []),
        "n_analyses": len(analyses),
        "n_correlation_pairs": (corr_mat_res or {}).get("n_pairs", 0),
        "n_charts": len(charts),
        "verification_all_pass": verify_res["all_pass"],
        "verification_errors": verify_res["errors"],
        "verification_warnings": verify_res["warnings"],
        "auto_synthesized_keys": contract_audit.get("auto_synthesized_keys", []),
        "output_contract_audit": contract_audit,
    }
    print(json.dumps(summary_out, ensure_ascii=False, indent=2))
    return 0 if verify_res["all_pass"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run_stat_audit.py", description="Scientific Statistical Analysis & Result Interpretation CLI")
    sub = p.add_subparsers(dest="command", required=True)

    p_auto = sub.add_parser("auto-suite", help="Zero-manual-plan end-to-end discovery, cleaning, multi-analysis suite, charts & verification")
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
    p_auto.add_argument("--plan-patch", default=None, help="Small (<1KB) incremental JSON patch to add/drop analyses, override SQL/sentinels/units/extra_fields")
    p_auto.add_argument("--extra-fields-json", default=None, help="JSON file of extra case-specific output_contract fields")
    p_auto.add_argument("--max-group-outcomes", type=int, default=6)
    p_auto.add_argument("--max-plots", type=int, default=5)
    p_auto.add_argument("--alpha", type=float, default=0.05)
    p_auto.add_argument("--seed", type=int, default=42)
    p_auto.add_argument("--n-boot", type=int, default=600)
    p_auto.add_argument("--no-plots", action="store_true")
    p_auto.set_defaults(func=cmd_auto_suite)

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

    p_v = sub.add_parser("verify", help="Verify output bundle against contract and zero-drift checks")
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
