#!/usr/bin/env python3
"""Unified CLI entrypoint for the sci-stats-interpreter Skill."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

for _ek, _ev in (("OPENBLAS_NUM_THREADS", "1"), ("OMP_NUM_THREADS", "1"), ("MKL_NUM_THREADS", "1"), ("NUMEXPR_NUM_THREADS", "1"), ("MPLBACKEND", "Agg")):
    os.environ.setdefault(_ek, _ev)

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from scripts import SKILL_NAME, __version__
from scripts.auto_suite import (
    apply_derived_columns, extract_embedded_analysis_plan, load_merged_dictionaries,
    parse_task_guidance, plan_comprehensive_suite, promote_categorical_column,
    render_correlation_heatmap_if_available, select_primary_source,
)
from scripts.chart_engine import render_analysis_chart
from scripts.contract_io import (
    _ZH_TEST, _rel_path, _sanitize_json, assemble_result_json, build_metrics_ledger, deep_merge_dict,
    determine_run_status, expand_metric_tokens, extract_contract_fields, generate_reproduce_script,
    inspect_case_directory, render_markdown_report, verify_output_bundle,
)
from scripts.data_audit import (
    clean_and_audit_dataset, detect_outliers_dual, load_data_dictionary,
    load_tabular_source, write_cleaned_csv, write_raw_snapshot_csv, write_row_quality_audit_csv,
)
from scripts.math_core import adjust_pvalues, backend_info, is_finite, mean, median, stdev, t_ppf
from scripts.sqlite_audit import execute_audited_query, sha256_file
from scripts.stats_engine import (
    build_nested_ols_comparisons, build_sensitivity_matrix, compare_k_groups, compare_paired,
    compare_repeated_k, compare_two_groups, contingency_analysis, correlation_analysis,
    describe_categorical, describe_vector, interpret_analysis, ols_regression, one_sample_test,
)

_RESERVED = {"result.json", "report.md", "reproduce_analysis.py", "stats_summary.json", "cleaning_audit.json", "cleaning_rules.json", "metrics_ledger.json", "environment_snapshot.json", "cleaned_data.csv", "cleaned_data_deduplicated.csv"}


def _write_json(path: Path, obj: Any, out_dir: Optional[Path] = None) -> Dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_sanitize_json(obj), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return {"path": _rel_path(path, out_dir) if out_dir is not None else str(path), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


def _load_json_dict(p_str: Optional[str]) -> Dict[str, Any]:
    if not p_str or not Path(p_str).exists():
        return {}
    o = json.loads(Path(p_str).read_text(encoding="utf-8-sig"))
    return o if isinstance(o, dict) else {}


def _patch_specs(base_specs: Sequence[Dict[str, Any]], patch: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not patch:
        return list(base_specs)
    if patch.get("replace_analyses") is True and isinstance(patch.get("analyses"), list):
        return [dict(s) for s in patch["analyses"] if isinstance(s, dict)]
    drop_s = {str(n) for n in (patch.get("drop_analyses") or [])}
    merged = [dict(s) for s in base_specs if str(s.get("name", "")) not in drop_s]
    by_n = {str(s.get("name", "")): i for i, s in enumerate(merged) if s.get("name")}
    for k in ("add_analyses", "analyses"):
        for sp in (patch.get(k) if isinstance(patch.get(k), list) else []):
            if isinstance(sp, dict):
                nm = str(sp.get("name", ""))
                if nm and nm in by_n:
                    merged[by_n[nm]] = dict(sp)
                else:
                    if nm:
                        by_n[nm] = len(merged)
                    merged.append(dict(sp))
    return merged


def _dict_and_sentinels(data_dict: Dict[str, Dict[str, Any]], cli_s: Optional[str], base_p: Dict[str, Any], patch: Dict[str, Any]) -> List[float]:
    for ck, uv in (patch.get("units") if isinstance(patch.get("units"), dict) else {}).items():
        if isinstance(uv, str) and uv.strip():
            data_dict[str(ck)] = {**data_dict.get(str(ck), {}), "unit": uv.strip(), "source": "plan_patch"}
    for ck, sv in (patch.get("data_dictionary_overrides") if isinstance(patch.get("data_dictionary_overrides"), dict) else {}).items():
        if isinstance(sv, dict):
            data_dict[str(ck)] = {**data_dict.get(str(ck), {}), **sv}
    cs = [float(t.strip()) for t in (cli_s or "").split(",") if t.strip() and is_finite(t.strip())]
    return list(dict.fromkeys(cs + [float(x) for x in (base_p.get("missing_sentinels") or []) if is_finite(x)] + [float(x) for x in (patch.get("missing_sentinels") or []) if is_finite(x)]))


def _write_extra_files(out_dir: Path, spec: Any, ledger: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    arts, rels, warns = [], [], []
    if not isinstance(spec, dict):
        return arts, rels, warns
    root = out_dir.resolve()
    for raw_r, raw_c in spec.items():
        rs = str(raw_r).replace("\\", "/").lstrip("/")
        if not rs or ".." in Path(rs).parts or rs.lower() in _RESERVED:
            warns.append(f"Skipped disallowed/reserved extra_files target: '{raw_r}'.")
            continue
        dest = (root / rs).resolve()
        try:
            rp = dest.relative_to(root).as_posix()
        except Exception:
            warns.append(f"Skipped path-traversal target: '{raw_r}'.")
            continue
        rendered, mtoks = expand_metric_tokens(raw_c if isinstance(raw_c, str) else json.dumps(raw_c, ensure_ascii=False, indent=2), ledger)
        if mtoks:
            warns.append(f"Extra file '{rp}' unresolved tokens: {mtoks}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rendered if rendered.endswith("\n") else rendered + "\n", encoding="utf-8", newline="\n")
        arts.append({"kind": "extra_deliverable", "path": rp, "sha256": sha256_file(dest), "size_bytes": dest.stat().st_size})
        rels.append(rp)
    return arts, rels, warns


def _auto_plan_run(cleaning: Dict[str, Any], args: argparse.Namespace) -> List[Dict[str, Any]]:
    profs, blk = cleaning["profiles"], set(cleaning.get("blocked_high_missing_columns") or [])
    nc = [c for c, p in profs.items() if p["inferred_type"] == "numeric" and p.get("declared_role") != "id" and c not in blk]
    cc = [c for c, p in profs.items() if p["inferred_type"] == "categorical" and 2 <= p["n_unique_non_missing"] <= 12]
    d, pa = (args.design or "auto").lower(), [p.strip() for p in (args.predictors or "").split(",") if p.strip()]
    if d == "group" or (d == "auto" and args.outcome and args.group):
        oc, gc = args.outcome or (nc[0] if nc else None), args.group or (cc[0] if cc else None)
        return [{"name": f"group_comparison_{oc}_by_{gc}", "design": "group", "outcome": oc, "group": gc}] if (oc and gc) else []
    if d == "paired" or (d == "auto" and args.col1 and args.col2):
        c1, c2 = args.col1 or (nc[0] if len(nc) >= 2 else None), args.col2 or (nc[1] if len(nc) >= 2 else None)
        return [{"name": f"paired_{c1}_vs_{c2}", "design": "paired", "col1": c1, "col2": c2}] if (c1 and c2) else []
    if d == "ols" or (d == "auto" and args.outcome and pa):
        oc = args.outcome or (nc[-1] if len(nc) >= 2 else None)
        pr = pa or [c for c in nc if c != oc]
        return [{"name": f"ols_{oc}", "design": "ols", "outcome": oc, "predictors": pr}] if (oc and pr) else []
    if d == "corr" or (d == "auto" and args.x and args.y):
        x, y = args.x or (nc[0] if len(nc) >= 2 else None), args.y or (nc[-1] if len(nc) >= 2 else None)
        return [{"name": f"correlation_{x}_vs_{y}", "design": "corr", "x": x, "y": y}] if (x and y) else []
    if d == "contingency" or (d == "auto" and args.row_var and args.col_var):
        rv, cv = args.row_var or (cc[0] if len(cc) >= 2 else None), args.col_var or (cc[1] if len(cc) >= 2 else None)
        return [{"name": f"contingency_{rv}_x_{cv}", "design": "contingency", "row_var": rv, "col_var": cv}] if (rv and cv) else []
    if cc and nc:
        g = args.group or cc[0]
        return [{"name": f"group_comparison_{oc}_by_{g}", "design": "group", "outcome": oc, "group": g} for oc in nc[:6]]
    if len(nc) >= 2:
        t = args.outcome or nc[-1]
        pr = [c for c in nc if c != t]
        return [{"name": f"ols_{t}", "design": "ols", "outcome": t, "predictors": pr[:10]}, {"name": f"correlation_{pr[0]}_vs_{t}", "design": "corr", "x": pr[0], "y": t}]
    return [{"name": f"contingency_{cc[0]}_x_{cc[1]}", "design": "contingency", "row_var": cc[0], "col_var": cc[1]}] if len(cc) >= 2 else []


def _g_order(keys: Sequence[str], req: Optional[Sequence[Any]] = None) -> List[str]:
    u = list(keys)
    r = [str(g).strip() for g in (req or []) if str(g).strip() in set(u)]
    rem = [k for k in u if k not in set(r)]
    return r + (sorted(rem, key=lambda k: int(str(k).strip())) if (rem and all(re.fullmatch(r"[+-]?\d+", str(k).strip()) for k in rem)) else sorted(rem))


def _ax_lbl(col: str, unit: Optional[str]) -> str:
    u = str(unit or "").strip()
    if not u or u.lower().startswith(("unspecified", "n/a")):
        return col
    cl, ul = col.lower(), u.lower()
    return col if ((f"({ul}" in cl) or (ul == "kg/m^3" and "kg" in cl and "m^3" in cl) or (ul == "days" and "(day" in cl)) else f"{col} ({u})"


def _fcp(v: Any) -> str:
    return "p=NA" if (v is None or not is_finite(v)) else ("p<1e-300" if float(v) <= 1e-300 else f"p={v}")


def _apply_where(rows: Sequence[Dict[str, Any]], where: Any) -> List[Dict[str, Any]]:
    if not isinstance(where, dict) or not where:
        return list(rows)
    wmap = {str(k): ({str(v).strip() for v in vals} if isinstance(vals, (list, tuple, set)) else {str(vals).strip()}) for k, vals in where.items()}
    return [r for r in rows if all((r.get(wk) is not None and str(r.get(wk)).strip() in wvs) for wk, wvs in wmap.items())]


def _execute_one(spec: Dict[str, Any], cleaning: Dict[str, Any], alpha: float, seed: int, n_boot: int, out_dir: Path, make_plots: bool, idx: int, is_zh: bool = False) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    rows, dedup_rows, profs = _apply_where(cleaning["cleaned_rows"], spec.get("where")), _apply_where(cleaning["deduplicated_rows"], spec.get("where")), cleaning["profiles"]
    units = {c: str(p.get("unit") or "unspecified") for c, p in profs.items()}
    design, name, fm_spec = str(spec.get("design", "group")).lower(), str(spec.get("name") or f"analysis_{idx}"), spec.get("method")
    snm = (re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", name.strip())).strip("._-") or "analysis")[:56].rstrip("._-") or "analysis"
    fstem, hc = out_dir / "figures" / f"fig{idx}_{snm}", cleaning.get("human_confirmations", [])
    s_rows, s_dedup, s_spec, o_idxs, c_args = rows, dedup_rows, dict(spec), [], None
    L = lambda zh, en: zh if is_zh else en
    tn_lbl = lambda raw: (_ZH_TEST.get(str(raw or ""), str(raw or "")) if is_zh else str(raw or ""))

    def _oa(c: str) -> List[int]:
        return cleaning.get("outlier_audit", {}).get(c, {}).get("union_outlier_indices", [])

    def _blk_pkg(b: Dict[str, Any]) -> Tuple[Dict[str, Any], None]:
        sb = {"robustness_verdict": "inconclusive_blocked", "note": b["error"]}
        return {"name": name, "spec": spec, "result": b, "sensitivity": sb, "interpretation": interpret_analysis(b, sensitivity=sb, human_confirmations=hc)}, None

    def _chk_m(cols_c: Sequence[str]) -> Optional[Dict[str, Any]]:
        if spec.get("allow_high_missing") is True:
            return None
        bset, msm = set(cleaning.get("blocked_high_missing_columns") or []), cleaning.get("missing_summary") or {}
        for c in cols_c:
            ms = msm.get(c) or {}
            if c in bset or ms.get("inferential_blocked_high_missing"):
                return {"design": design, "status": "blocked_high_missingness", "blocked_column": c, "missing_pct": ms.get("missing_pct", ">50"), "error": f"Column '{c}' missing >50%; blocked."}
        return None

    if design in ("group", "two_groups", "k_groups", "two_independent_groups", "k_independent_groups"):
        oc, gc = spec["outcome"], spec["group"]
        blk = _chk_m([oc])
        if blk:
            return _blk_pkg(blk)
        us = units.get(oc)
        s_spec["unit"] = us
        gm: Dict[str, List[Any]] = defaultdict(list)
        for r in rows:
            if r.get(gc) is not None and str(r.get(gc)).strip() != "":
                gm[str(r.get(gc)).strip()].append(r.get(oc))
        okeys = _g_order(list(gm.keys()), spec.get("group_order"))
        ord_d = {k: gm[k] for k in okeys}
        res = compare_two_groups(okeys[0], ord_d[okeys[0]], okeys[1], ord_d[okeys[1]], outcome_name=oc, unit=us, alpha=alpha, seed=seed, n_boot=n_boot, forced_method=fm_spec) if len(okeys) == 2 else compare_k_groups(ord_d, outcome_name=oc, unit=us, alpha=alpha, seed=seed, n_boot=n_boot, forced_method=fm_spec)
        res["group_variable"], res["group_order"] = gc, okeys
        o_idxs = _oa(oc)
        if make_plots and res.get("status") in ("ok", "partial_degenerate"):
            cg = {k: [float(x) for x in v if x is not None and is_finite(x)] for k, v in ord_d.items()}
            pt = res.get("primary_test") or {}
            c_args = (res["design"], {"grouped": cg, "n_total": sum(len(v) for v in cg.values()), "n_groups": len(cg), "skewed": not res.get("assumptions", {}).get("all_groups_practically_normal", True), "has_outliers": bool(o_idxs)}, L(f"{oc} 分组对比（按 {gc}）", f"{oc} by {gc}"), f"{tn_lbl(pt.get('test'))}: {_fcp(pt.get('p_value'))}", gc, _ax_lbl(oc, us))

    elif design in ("paired", "paired_two_conditions", "friedman", "repeated_k_conditions"):
        pair_col = spec.get("pair_col") or spec.get("pair")
        if pair_col and spec.get("group") and spec.get("outcome"):
            gc, oc = spec["group"], spec["outcome"]
            blk = _chk_m([oc])
            if blk:
                return _blk_pkg(blk)
            lvls = _g_order(list({str(r.get(gc)).strip() for r in rows if r.get(gc) is not None and str(r.get(gc)).strip() != ""}), spec.get("group_order"))
            if len(lvls) < 2 or (design in ("friedman", "repeated_k_conditions") and len(lvls) < 3):
                return _blk_pkg({"design": "repeated_k_conditions" if design in ("friedman", "repeated_k_conditions") else "paired_two_conditions", "status": "blocked_insufficient_levels", "error": f"Need >=2 (Friedman >=3) levels in '{gc}'; got {lvls}."})
            lset = set(lvls)
            seen_pg: Dict[Tuple[str, str], List[int]] = defaultdict(list)
            for ri, r in enumerate(rows):
                pv, gv = r.get(pair_col), r.get(gc)
                if pv is not None and str(pv).strip() != "" and gv is not None and str(gv).strip() in lset:
                    seen_pg[(str(pv).strip(), str(gv).strip())].append(int(r.get("_raw_row_index", ri)) + 1)
            confs = sorted(rno for rnos in seen_pg.values() if len(rnos) > 1 for rno in rnos)
            if confs:
                return _blk_pkg({"design": "paired_two_conditions", "status": "blocked_paired_duplicate_subject", "conflict_records": confs[:50], "error": f"Duplicate ({pair_col}, {gc}) at rows {confs[:15]}."})
            by_p: Dict[str, Dict[str, Any]] = defaultdict(dict)
            for r in rows:
                pv, gv = r.get(pair_col), r.get(gc)
                if pv is not None and str(pv).strip() != "" and gv is not None and str(gv).strip() in lset:
                    by_p[str(pv).strip()][str(gv).strip()] = r.get(oc)
            us = units.get(oc)
            if len(lvls) >= 3:
                res = compare_repeated_k(by_p, lvls, outcome_name=oc, unit=us, alpha=alpha, seed=seed)
                res.update({"paired_format": "long", "pair_column": pair_col, "group_variable": gc})
                if make_plots and res.get("status") == "ok":
                    cg = {lv: [float(m[lv]) for m in by_p.values() if all(m.get(c) is not None and is_finite(m.get(c)) for c in lvls)] for lv in lvls}
                    pt = res.get("primary_test") or {}
                    c_args = ("repeated_k_conditions", {"grouped": cg, "n_total": sum(len(v) for v in cg.values()), "n_groups": len(lvls), "skewed": True, "has_outliers": False}, L(f"{oc} 重复测量对比（按 {gc}）", f"Repeated Measures: {oc} across {gc}"), f"{tn_lbl(pt.get('test'))}: {_fcp(pt.get('p_value'))} (n={res['n_complete_subjects']})", gc, _ax_lbl(oc, us))
                plot_rows, c1, c2 = [], "", ""
            else:
                c1, c2 = lvls[0], lvls[1]
                p_rows = [{"_raw_row_index": i, c1: m.get(c1), c2: m.get(c2)} for i, (_, m) in enumerate(sorted(by_p.items()))]
                unmatched_n = sum(1 for m in by_p.values() if c1 not in m or c2 not in m)
                res = compare_paired(c1, [r.get(c1) for r in p_rows], c2, [r.get(c2) for r in p_rows], unit=us, alpha=alpha, seed=seed, n_boot=n_boot, forced_method=fm_spec)
                res.update({"paired_format": "long", "pair_column": pair_col, "group_variable": gc, "outcome": oc, "n_unmatched_subjects": unmatched_n})
                s_rows, s_dedup, s_spec = p_rows, p_rows, {**spec, "col1": c1, "col2": c2}
                dp = [(ri, float(r[c1]) - float(r[c2])) for ri, r in enumerate(p_rows) if r.get(c1) is not None and r.get(c2) is not None and is_finite(r.get(c1)) and is_finite(r.get(c2))]
                o_idxs = sorted((detect_outliers_dual(dp) if len(dp) >= 4 else {}).get("union_outlier_indices", []))
                plot_rows = p_rows
        else:
            c1, c2 = spec["col1"], spec["col2"]
            blk = _chk_m([c1, c2])
            if blk:
                return _blk_pkg(blk)
            u1, u2 = units.get(c1, "unspecified"), units.get(c2, "unspecified")
            if u1 != u2 and not u1.startswith("unspecified") and not u2.startswith("unspecified") and not spec.get("verified_same_scale"):
                return _blk_pkg({"design": "paired_two_conditions", "status": "blocked_unit_mismatch", "error": f"Unit mismatch: '{c1}' ({u1}) vs '{c2}' ({u2})."})
            us = u1 if u1 == u2 else f"{u1} / {u2}"
            res = compare_paired(c1, [r.get(c1) for r in rows], c2, [r.get(c2) for r in rows], unit=us, alpha=alpha, seed=seed, n_boot=n_boot, forced_method=fm_spec)
            pgc = spec.get("group")
            if isinstance(pgc, str) and pgc in profs:
                ad: Dict[str, List[float]] = defaultdict(list)
                for r in rows:
                    gv, a, b = r.get(pgc), r.get(c1), r.get(c2)
                    if gv is not None and str(gv).strip() != "" and a is not None and b is not None and is_finite(a) and is_finite(b):
                        ad[str(gv).strip()].append(float(a) - float(b))
                if len(ad) >= 2:
                    res["by_group_paired_summary"] = {"group_column": pgc, "groups": {g: {"n_pairs": len(ad[g]), "mean_diff": round(mean(ad[g]), 4), "sd_diff": round(stdev(ad[g], ddof=1), 4) if len(ad[g]) >= 2 else 0.0, "median_diff": round(median(sorted(ad[g])), 4)} for g in _g_order(list(ad.keys()), spec.get("group_order"))}}
            dp = [(ri, float(r[c1]) - float(r[c2])) for ri, r in enumerate(rows) if r.get(c1) is not None and r.get(c2) is not None and is_finite(r.get(c1)) and is_finite(r.get(c2))]
            o_idxs = sorted((detect_outliers_dual(dp) if len(dp) >= 4 else {}).get("union_outlier_indices", [])) or sorted(set(_oa(c1)) | set(_oa(c2)))
            plot_rows = rows
        if make_plots and plot_rows and res.get("design") == "paired_two_conditions" and res.get("status") in ("ok", "partial_degenerate"):
            pts = [(float(r[c1]), float(r[c2])) for r in plot_rows if r.get(c1) is not None and r.get(c2) is not None and is_finite(r.get(c1)) and is_finite(r.get(c2))]
            x1p, x2p, pt = [p[0] for p in pts], [p[1] for p in pts], res.get("primary_test") or {}
            pp = bool(re.search(r"(?:^|_)(?:pre|before|baseline|t0|initial)(?:$|_)", c2, re.I) and re.search(r"(?:^|_)(?:post|after|followup|follow_up|t1|final)(?:$|_)", c1, re.I))
            conds, px1, px2, ttl = ([c2, c1], x2p, x1p, L(f"配对轨迹：{c2} → {c1}", f"Paired trajectory: {c2} -> {c1}")) if pp else ([c1, c2], x1p, x2p, L(f"配对对比：{c1} vs {c2}", f"Paired comparison: {c1} vs {c2}"))
            c_args = ("paired_two_conditions", {"conditions": conds, "x1": px1, "x2": px2, "n_total": len(x1p), "n_groups": 2, "skewed": res.get("primary_test_key") == "wilcoxon_signed_rank", "has_outliers": bool(o_idxs)}, ttl, L(f"{tn_lbl(pt.get('test'))}: {_fcp(pt.get('p_value'))}（n={len(x1p)} 对）", f"{pt.get('test', '')}: {_fcp(pt.get('p_value'))} (n={len(x1p)} pairs)"), L("条件", "Condition"), _ax_lbl(L("观测值", "Value"), us))

    elif design in ("one_sample", "one_sample_test", "one_sample_proportion", "binomial"):
        oc = spec["outcome"]
        if spec.get("p0") is None:
            blk = _chk_m([oc])
            if blk:
                return _blk_pkg(blk)
        us = units.get(oc)
        s_spec["unit"] = us
        res = one_sample_test([r.get(oc) for r in rows], outcome_name=oc, mu0=spec.get("mu0"), p0=spec.get("p0"), success_level=spec.get("success_level"), unit=us, alpha=alpha, seed=seed, n_boot=n_boot, forced_method=fm_spec)
        o_idxs = _oa(oc) if spec.get("p0") is None else []

    elif design in ("corr", "correlation", "bivariate_correlation"):
        csp = spec.get("columns") or spec.get("variables") or [None, None]
        xv, yv = spec.get("x") or spec.get("var1") or spec.get("col1") or csp[0], spec.get("y") or spec.get("var2") or spec.get("col2") or (csp[1] if len(csp) > 1 else None)
        blk = _chk_m([xv, yv])
        if blk:
            return _blk_pkg(blk)
        res = correlation_analysis(xv, [r.get(xv) for r in rows], yv, [r.get(yv) for r in rows], x_unit=units.get(xv), y_unit=units.get(yv), alpha=alpha, seed=seed, n_boot=n_boot, forced_method=fm_spec)
        o_idxs = sorted(set(_oa(xv)) | set(_oa(yv)))
        if make_plots and res.get("status") == "ok":
            rg = spec.get("group")
            cgc = rg if (isinstance(rg, str) and rg in profs and 2 <= int(profs[rg].get("n_unique_non_missing", 0)) <= 6) else None
            pts = [(float(r[xv]), float(r[yv]), (str(r.get(cgc)).strip() if (cgc and r.get(cgc) is not None and str(r.get(cgc)).strip() != "") else "Unassigned")) for r in rows if r.get(xv) is not None and r.get(yv) is not None and is_finite(r.get(xv)) and is_finite(r.get(yv))]
            xs, ys, gs = [p[0] for p in pts], [p[1] for p in pts], [p[2] for p in pts]
            pt = res.get("primary_test") or {}
            cpay: Dict[str, Any] = {"xs": xs, "ys": ys, "n_total": len(xs), "has_outliers": bool(o_idxs), **({"groups": gs, "group_order": _g_order(list(set(gs)), spec.get("group_order"))} if (cgc and 2 <= len(set(gs)) <= 6) else {})}
            est_v = pt.get("r") if "r" in pt else pt.get("rho")
            c_args = ("bivariate_correlation", cpay, L(f"相关分析：{xv} vs {yv}", f"Correlation: {xv} vs {yv}"), f"{tn_lbl(pt.get('test'))}: est={est_v}, {_fcp(pt.get('p_value'))} (n={len(xs)})", _ax_lbl(xv, units.get(xv)), _ax_lbl(yv, units.get(yv)))

    elif design in ("ols", "regression", "ols_regression"):
        oc, preds = spec["outcome"], list(spec["predictors"])
        base_p = list(dict.fromkeys(pt.strip() for pr in preds for pt in str(pr).replace("*", ":").split(":") if pt.strip()))
        blk = _chk_m([oc] + base_p)
        if blk:
            return _blk_pkg(blk)
        ccols = list(spec.get("_complete_on_cols") or [])
        if ccols:
            rc = [oc] + list(dict.fromkeys(base_p + ccols))
            s_rows = [r for r in rows if all(r.get(c) is not None and str(r.get(c)).strip() != "" for c in rc)]
            s_dedup = [r for r in dedup_rows if all(r.get(c) is not None and str(r.get(c)).strip() != "" for c in rc)]
        cat_p = list(dict.fromkeys(list(spec.get("categorical_predictors") or []) + [pc for pc in base_p if (profs.get(pc) or {}).get("inferred_type") == "categorical"]))
        res = ols_regression(s_rows, oc, preds, units=units, alpha=alpha, categorical_predictors=cat_p or None, reference_levels=spec.get("reference_levels") if isinstance(spec.get("reference_levels"), dict) else None)
        o_idxs = _oa(oc)
        if make_plots and res.get("status") == "ok":
            cf, ce = {c["term"]: float(c["estimate_B"]) for c in res["coefficients"]}, res.get("categorical_encodings") or {}
            def _tval(r: Dict[str, Any], tm: str) -> float:
                pv_t = 1.0
                for pt_s in tm.split(":"):
                    if "[T." in pt_s and pt_s.endswith("]"):
                        cn_t, lv_t = pt_s.split("[T.", 1)
                        pv_t *= 1.0 if str(r.get(cn_t, "")).strip() == lv_t[:-1] else 0.0
                    else:
                        pv_t *= float(r[pt_s])
                return pv_t
            yo, yp = [], []
            for r in s_rows:
                if r.get(oc) is not None and is_finite(r.get(oc)) and all((r.get(pc) is not None and (str(r.get(pc)).strip() != "" if pc in ce else is_finite(r.get(pc)))) for pc in base_p):
                    yo.append(float(r[oc]))
                    yp.append(cf.get("(Intercept)", 0.0) + sum(b_v * _tval(r, t_k) for t_k, b_v in cf.items() if t_k != "(Intercept)"))
            mf = res["model_fit"]
            if len(yo) >= 3:
                c_args = ("ols_regression", {"xs": yp, "ys": yo, "n_total": len(yo), "has_outliers": bool(o_idxs)}, L(f"OLS 拟合：观测值 vs 拟合值（{oc}）", f"OLS Fit: Observed vs Predicted {oc}"), f"R^2={mf['r_squared']}, adj R^2={mf['adjusted_r_squared']}, F={mf['f_statistic']}, {_fcp(mf['p_value'])}", _ax_lbl(L(f"拟合值 {oc}", f"Predicted {oc}"), units.get(oc)), _ax_lbl(L(f"观测值 {oc}", f"Observed {oc}"), units.get(oc)))

    elif design in ("contingency", "chi2", "fisher", "categorical_contingency"):
        rv, cv = spec["row_var"], spec["col_var"]
        res = contingency_analysis(rows, rv, cv, alpha=alpha, seed=seed, n_boot=n_boot)
        if make_plots and res.get("status") in ("ok", "partial_assumption_warning"):
            pt = res.get("primary_test") or {}
            c_args = ("categorical_contingency", {"row_proportions": res["row_proportions_wilson_ci"], "col_levels": res["col_levels"], "n_total": res["n_complete"], "n_groups": len(res["row_levels"])}, L(f"列联表构成比：{rv} vs {cv}", f"Contingency Proportions: {rv} vs {cv}"), f"{tn_lbl(pt.get('test'))}: p={pt.get('p_value')}, Cramer's V={res['effect_sizes']['cramers_v']['estimate']}", rv, L(f"比例 ({res['col_levels'][0]})", f"Proportion ({res['col_levels'][0]})"))
    else:
        return _blk_pkg({"design": design, "status": "blocked_unknown_design", "error": f"Unsupported design: {design}"})

    sens = {"alpha": alpha, "scenarios": [], "robustness_verdict": "single_categorical_table" if res.get("design") == "categorical_contingency" else "not_evaluated", "note": "Single exact/rank-block test."} if res.get("design") in ("categorical_contingency", "one_sample_proportion", "repeated_k_conditions") else build_sensitivity_matrix(res, s_rows, s_dedup, o_idxs, s_spec, alpha=alpha, seed=seed)
    c_info = render_analysis_chart(design=c_args[0], payload=c_args[1], title=c_args[2], subtitle=c_args[3], xlabel=c_args[4], ylabel=c_args[5], out_stem=fstem, seed=seed, lang="zh" if is_zh else "en") if c_args else None
    return {"name": name, "spec": spec, "result": res, "sensitivity": sens, "interpretation": interpret_analysis(res, sensitivity=sens, human_confirmations=hc)}, c_info


def _familywise(analyses: Sequence[Dict[str, Any]], alpha: float = 0.05) -> Optional[Dict[str, Any]]:
    pts = [(a, float(pv)) for a in analyses for pv in [(a["result"].get("primary_test") or a["result"].get("model_fit") or {}).get("p_value")] if pv is not None and is_finite(pv)]
    if len(pts) < 2:
        return None
    m, rps = len(pts), [p[1] for p in pts]
    rp = lambda v: 1e-300 if v < 1e-300 else (float(f"{v:.6e}") if v < 1e-4 else round(v, 8))
    adjs = []
    for (a, pr), ph, pb in zip(pts, adjust_pvalues(rps, "holm"), adjust_pvalues(rps, "bh")):
        pt = (a.get("result") or {}).get("primary_test") or {}
        se_v = pt.get("se_diff") if pt.get("se_diff") is not None else pt.get("se")
        bci = None
        if pt.get("mean_diff") is not None and se_v is not None and pt.get("df") is not None and is_finite(se_v) and is_finite(pt["df"]) and float(pt["df"]) > 0:
            hw = t_ppf(1.0 - alpha / (2.0 * m), float(pt["df"])) * float(se_v)
            bci = [round(float(pt["mean_diff"]) - hw, 6), round(float(pt["mean_diff"]) + hw, 6)]
        adjs.append({"analysis": a["name"], "p_raw": rp(min(1.0, max(0.0, pr))), "p_holm": rp(ph), "p_bh_fdr": rp(pb), **({"bonferroni_ci95_simultaneous": bci} if bci else {})})
    return {"n_tests_in_family": m, "adjustments": adjs}


def _rel_in(in_dir: Optional[Path], target: Optional[str]) -> str:
    try:
        return Path(target).resolve().relative_to(in_dir.resolve()).as_posix() if (in_dir and target) else ""
    except Exception:
        return ""


def _finalize_bundle(
    *, subcommand: str, args: argparse.Namespace, out_dir: Path, work_dir: Path, input_dir: Optional[Path],
    case_json_path: Optional[str], case_id: Optional[str], output_contract: Dict[str, Any], data_path: str,
    sql_table: Optional[str], sql_query: Optional[str], raw_cols_orig: Sequence[str], raw_rows: Sequence[Dict[str, Any]],
    cleaning: Dict[str, Any], derived_applied: Sequence[Dict[str, Any]], analyses: Sequence[Dict[str, Any]],
    charts: Sequence[Dict[str, Any]], sqlite_audits: Sequence[Dict[str, Any]], global_descriptives: Dict[str, Any],
    categorical_summaries: Optional[Dict[str, Any]], corr_mat_res: Optional[Dict[str, Any]],
    multi_source_audit: Optional[Dict[str, Any]], task_guidance: Optional[Dict[str, Any]], analysis_mode: str,
    promoted_int_cols: Sequence[str], plan_obj: Optional[Dict[str, Any]], plan_patch: Dict[str, Any],
    extra_fields: Optional[Dict[str, Any]], auto_suite_mode: bool,
) -> int:
    cols, multi_p, nested_ols = cleaning["columns"], _familywise(analyses, alpha=args.alpha), build_nested_ols_comparisons(analyses, alpha=args.alpha)
    env_snap = {"generated_at_utc": datetime.now(timezone.utc).isoformat(), "skill": {"name": SKILL_NAME, "version": __version__}, "mode": subcommand, "analysis_mode": analysis_mode, "python_version": sys.version.split()[0], "platform": platform.platform(), "math_backends": backend_info(), "alpha": args.alpha, "seed": args.seed, "n_boot": args.n_boot}

    artifacts: List[Dict[str, Any]] = []
    add_art = lambda k, m: artifacts.append({"kind": k, "path": _rel_path(m["path"], out_dir), "sha256": m["sha256"], "size_bytes": m["size_bytes"]})
    if raw_cols_orig and raw_rows and len(raw_rows) <= 50000:
        add_art("raw_snapshot", write_raw_snapshot_csv(raw_cols_orig, raw_rows, out_dir / "evidence" / "raw_snapshot.csv"))
    if cols and cleaning["cleaned_rows"]:
        add_art("cleaned_table", write_cleaned_csv(cols, cleaning["cleaned_rows"], out_dir / "cleaned_data.csv"))
    if cols and len(cleaning["deduplicated_rows"]) < len(cleaning["cleaned_rows"]):
        add_art("deduplicated_table", write_cleaned_csv(cols, cleaning["deduplicated_rows"], out_dir / "cleaned_data_deduplicated.csv"))
    add_art("row_quality_audit", write_row_quality_audit_csv(cleaning, out_dir / "audit" / "row_quality_audit.csv"))
    add_art("cleaning_audit", _write_json(out_dir / "cleaning_audit.json", {k: v for k, v in cleaning.items() if k not in ("cleaned_rows", "deduplicated_rows", "raw_parsed_rows", "dropped_rows")}, out_dir))
    add_art("cleaning_rules", _write_json(out_dir / "cleaning_rules.json", cleaning["cleaning_rules"], out_dir))

    stats_pay: Dict[str, Any] = {"analysis_mode": analysis_mode, "derived_columns": list(derived_applied), "global_descriptives": global_descriptives, "analyses": analyses, "familywise_multiplicity_across_analyses": multi_p, **{k: v for k, v in (("categorical_summaries", categorical_summaries), ("correlation_matrix", corr_mat_res), ("nested_ols_comparisons", nested_ols or None)) if v is not None}}
    add_art("stats_summary", _write_json(out_dir / "stats_summary.json", stats_pay, out_dir))
    if corr_mat_res and corr_mat_res.get("status") == "ok":
        add_art("correlation_matrix", _write_json(out_dir / "correlation_matrix.json", corr_mat_res, out_dir))
    add_art("environment_snapshot", _write_json(out_dir / "environment_snapshot.json", env_snap, out_dir))
    if sqlite_audits:
        add_art("sqlite_audit", _write_json(out_dir / "sqlite_audit.json", sqlite_audits, out_dir))
    for c in charts:
        for rf in c.get("rendered_files", []):
            rp = Path(rf["path"])
            artifacts.append({"kind": f"figure_{rf['format']}", "path": _rel_path(rf["path"], out_dir), "sha256": rf["sha256"], "size_bytes": rf.get("size_bytes") if rf.get("size_bytes") is not None else (rp.stat().st_size if rp.exists() else 0)})

    prelim_st = determine_run_status(cleaning=cleaning, analyses=analyses, sqlite_audits=sqlite_audits, auto_suite_mode=auto_suite_mode, status_enum=output_contract.get("status_enum"))
    ledger = build_metrics_ledger(case_id=case_id, status=prelim_st, cleaning=cleaning, analyses=analyses, multi_source_audit=multi_source_audit, corr_mat_res=corr_mat_res)
    add_art("metrics_ledger", _write_json(out_dir / "metrics_ledger.json", ledger, out_dir))

    r_note: Optional[str] = None
    if isinstance(plan_patch.get("report_note"), str) and plan_patch["report_note"].strip():
        r_note, mn = expand_metric_tokens(plan_patch["report_note"], ledger)
        if mn:
            cleaning.setdefault("warnings", []).append(f"report_note unresolved tokens: {mn}")

    m_ef: Dict[str, Any] = dict(plan_patch["extra_files"]) if isinstance(plan_patch.get("extra_files"), dict) else {}
    non_res = {str(ef).lstrip("/\\") for ef in (output_contract.get("expected_files") or []) if str(ef).lstrip("/\\") not in _RESERVED and not any(ch in str(ef) for ch in ("*", "?", "["))}
    if isinstance(extra_fields, dict):
        extra_fields = dict(extra_fields)
        if isinstance(extra_fields.get("extra_files"), dict):
            m_ef.update(extra_fields.pop("extra_files"))
        for kef in list(extra_fields):
            if kef in non_res and isinstance(extra_fields[kef], (str, dict, list)):
                m_ef[kef] = extra_fields.pop(kef)
        extra_fields = extra_fields or None
    for kpf, vpf in plan_patch.items():
        if kpf in non_res and isinstance(vpf, (str, dict, list)):
            m_ef.setdefault(kpf, vpf)
    if m_ef:
        plan_patch = {**plan_patch, "extra_files": m_ef}

    ex_arts, ex_rels, ex_warns = _write_extra_files(out_dir, m_ef or None, ledger)
    cleaning.setdefault("warnings", []).extend(ex_warns)
    artifacts.extend(ex_arts)

    repro_p: Dict[str, Any] = {
        "subcommand": subcommand, "skill_script": str(Path(__file__).resolve()),
        "input_dir": str(input_dir.resolve()) if input_dir is not None else "",
        "data_rel": _rel_in(input_dir, data_path) if (subcommand == "run" or getattr(args, "data", None)) else "",
        "data_abs": str(Path(data_path).resolve()) if (subcommand == "run" and data_path) else "",
        "case_json_rel": _rel_in(input_dir, case_json_path), "case_json_abs": str(Path(case_json_path).resolve()) if case_json_path else "",
        "dict_rel": _rel_in(input_dir, getattr(args, "dict", None)), "dict_abs": str(Path(args.dict).resolve()) if getattr(args, "dict", None) else "",
        "design": getattr(args, "design", None) if subcommand == "run" else None,
        "plan_inline": plan_obj if (subcommand == "run" and plan_obj) else None,
        "plan_patch_inline": plan_patch or None, "extra_fields_inline": extra_fields or None, "extra_file_paths": ex_rels,
        **{k: getattr(args, k, None) for k in ("case_id", "encoding", "sheet", "sql_table", "sql_query", "missing_sentinels", "id_col", "dedup_policy", "alpha", "seed", "n_boot", "max_plots", "max_group_outcomes", "outcome", "group", "col1", "col2", "x", "y", "predictors", "row_var", "col_var")},
        **{k: bool(getattr(args, k, False)) for k in ("no_unit_norm", "normalize_category_case", "drop_domain_impossible", "no_plots")},
    }
    artifacts.append({"kind": "reproduce_script", **generate_reproduce_script(repro_p, out_dir / "reproduce_analysis.py")})

    rep_p, rep_i, c_audit = out_dir / "report.md", len(artifacts), {}
    artifacts.append({"kind": "report_markdown", "path": "report.md", "sha256": "", "size_bytes": 0})

    def _render_assemble(st_cur: str) -> Dict[str, Any]:
        rmd = render_markdown_report(case_id=case_id, cleaning=cleaning, analyses=analyses, charts=charts, sqlite_audits=sqlite_audits, env_snapshot=env_snap, status=st_cur, global_descriptives=global_descriptives, categorical_summaries=categorical_summaries, correlation_matrix_res=corr_mat_res, multi_source_audit=multi_source_audit, task_guidance=task_guidance, analysis_mode=analysis_mode, familywise_summary=multi_p, report_note=r_note, out_dir=out_dir, nested_ols=nested_ols)
        rep_p.write_text(rmd, encoding="utf-8", newline="\n")
        artifacts[rep_i] = {"kind": "report_markdown", "path": "report.md", "sha256": sha256_file(rep_p), "size_bytes": rep_p.stat().st_size}
        c_audit.clear()
        return assemble_result_json(case_id=case_id, output_contract=output_contract, cleaning=cleaning, analyses=analyses, charts=charts, sqlite_audits=sqlite_audits, artifacts=artifacts, env_snapshot=env_snap, extra_fields=extra_fields, global_descriptives=global_descriptives, categorical_summaries=categorical_summaries, correlation_matrix_res=corr_mat_res, multi_source_audit=multi_source_audit, task_guidance=task_guidance, auto_suite_mode=auto_suite_mode, audit_out=c_audit, out_dir=out_dir, contract_bindings=plan_patch.get("contract_bindings") if isinstance(plan_patch.get("contract_bindings"), dict) else None, stats_payload=stats_pay, metrics_ledger=ledger)

    res_obj = _render_assemble(prelim_st)
    if "status" in res_obj and res_obj["status"] != prelim_st:
        res_obj = _render_assemble(str(res_obj["status"]))

    res_m = _write_json(out_dir / "result.json", res_obj, out_dir)
    ver_r = verify_output_bundle(out_dir, case_json_path=case_json_path)
    _write_json(work_dir / "verification_report.json", ver_r)

    dup, sm = cleaning.get("duplicate_audit") or {}, cleaning.get("source_meta") or {}
    chk0 = (multi_source_audit.get("cross_source_checks") or [None])[0] if multi_source_audit else None
    unres, pend_f, s_errs, v_errs = c_audit.get("unresolved_fields") or [], c_audit.get("pending_expected_files") or [], c_audit.get("schema_errors") or [], ver_r.get("errors") or []
    ready = bool(c_audit.get("delivery_ready") and ver_r.get("all_pass"))
    sus_s = {c: [it.get("value") for it in its if isinstance(it, dict) and it.get("value") is not None] for c, its in (cleaning.get("suspected_sentinels") or {}).items() if its}
    if ready and (sus_s or not r_note):
        nxt = f"Read {out_dir}/report.md, apply ONE $WORK_DIR/plan_patch.json (report_note" + (f", sentinels={sus_s}" if sus_s else "") + f"), re-run auto-suite, then replay `cd /tmp && python3 -B {out_dir}/reproduce_analysis.py --execute`."
    elif ready:
        nxt = f"READY_FOR_REPLAY: `cd /tmp && python3 -B {out_dir}/reproduce_analysis.py --execute`."
    else:
        nxt = f"REFINE via --plan-patch (pending={pend_f}, unresolved={unres or s_errs}, verify={v_errs[:2]})."

    digest = {
        "status": str(res_obj.get("status", prelim_st)), "case_id": str(res_obj.get("case_id", case_id)), "analysis_mode": analysis_mode,
        "delivery_ready": ready, "verification_all_pass": bool(ver_r.get("all_pass")), "primary_source": _rel_path(data_path) if data_path else None,
        "sql_object": sql_table or ("<custom_sql>" if sql_query else None), "encoding": sm.get("encoding") or ("sqlite" if sm.get("format") == "sqlite" else "utf-8"),
        "rows": {"raw": dup.get("raw_row_count"), "cleaned": dup.get("cleaned_row_count"), "dedup": dup.get("deduplicated_row_count")},
        "counts": {"analyses": len(analyses), "charts": len(charts), "corr_pairs": (corr_mat_res or {}).get("n_pairs", 0), "result_bytes": int(res_m["size_bytes"])},
        "blocked_high_missing": list(cleaning.get("blocked_high_missing_columns") or []), "suspected_sentinels": sus_s,
        "promoted_integer_group_columns": list(promoted_int_cols), "derived_columns": [d["name"] for d in derived_applied],
        "mirror_parity": {"content_match": chk0.get("content_match"), "differing_row_count": chk0.get("differing_row_count"), "differing_row_indices_1based": (chk0.get("differing_row_indices_1based") or [])[:10]} if chk0 else None,
        "key_metrics_preview": [{"name": a.get("name"), "status": (a.get("result") or {}).get("status"), "test": ((a.get("result") or {}).get("primary_test") or {}).get("test") or (a.get("result") or {}).get("design"), "p": ((a.get("result") or {}).get("primary_test") or (a.get("result") or {}).get("model_fit") or {}).get("p_value"), "verdict": (a.get("sensitivity") or {}).get("robustness_verdict"), "headline": str((a.get("interpretation") or {}).get("headline") or "")[:140]} for a in analyses[:8]],
        "unresolved_fields": unres, "pending_expected_files": pend_f, "schema_errors": s_errs, "verification_errors": v_errs, "next_action": nxt,
    }
    print(json.dumps(_sanitize_json(digest), ensure_ascii=False, indent=2))
    return 0 if ver_r["all_pass"] else 1


def _extra_fields_merged(patch: Dict[str, Any], ef_path: Optional[str]) -> Optional[Dict[str, Any]]:
    ef, loaded = (dict(patch["extra_fields"]) if isinstance(patch.get("extra_fields"), dict) else None), _load_json_dict(ef_path)
    return deep_merge_dict(ef or {}, loaded) if loaded else ef


def cmd_inspect(args: argparse.Namespace) -> int:
    m = inspect_case_directory(args.input_dir, case_json_path=args.case_json)
    if args.out:
        _write_json(Path(args.out).resolve(), m)
    print(json.dumps(_sanitize_json(m), ensure_ascii=False, indent=2))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    _, aud = execute_audited_query(args.db, args.sql, out_csv=args.out_csv)
    if args.audit_json:
        _write_json(Path(args.audit_json).resolve(), aud)
    print(json.dumps(_sanitize_json(aud), ensure_ascii=False, indent=2))
    return 0 if aud["status"] in ("ok", "empty") else 2


def cmd_verify(args: argparse.Namespace) -> int:
    rep = verify_output_bundle(args.out, case_json_path=args.case_json)
    print(json.dumps(_sanitize_json(rep), ensure_ascii=False, indent=2))
    return 0 if rep["all_pass"] else 2


def _clean_args(args: argparse.Namespace, base_p: Dict[str, Any], patch: Dict[str, Any], cols: Sequence[str], r_rows: Sequence[Dict[str, Any]], sm: Dict[str, Any], dd: Dict[str, Any], sents: Sequence[float]) -> Dict[str, Any]:
    return clean_and_audit_dataset(
        columns=cols, raw_rows=r_rows, source_meta=sm, data_dict=dd,
        id_column=args.id_col or patch.get("id_column") or base_p.get("id_column"),
        group_column=getattr(args, "group", None) or patch.get("group_column") or base_p.get("group_column"),
        missing_sentinels=sents,
        dedup_policy=(patch.get("dedup_policy") if args.dedup_policy == "auto" and patch.get("dedup_policy") else args.dedup_policy) or base_p.get("dedup_policy", "auto"),
        normalize_mixed_units=not args.no_unit_norm,
        normalize_category_case=args.normalize_category_case or bool(patch.get("normalize_category_case")) or bool(base_p.get("normalize_category_case")),
        drop_domain_impossible=args.drop_domain_impossible or bool(patch.get("drop_domain_impossible")) or bool(base_p.get("drop_domain_impossible")),
    )


def cmd_run(args: argparse.Namespace) -> int:
    out_d, work_d = Path(args.out).resolve(), (Path(args.work).resolve() if args.work else (Path(args.out).resolve() / "_work"))
    out_d.mkdir(parents=True, exist_ok=True)
    work_d.mkdir(parents=True, exist_ok=True)

    cobj, plan_o, patch = _load_json_dict(args.case_json), _load_json_dict(args.plan), _load_json_dict(args.plan_patch)
    cid = args.case_id or cobj.get("case_id") or cobj.get("id")
    oc = extract_contract_fields(cobj) if cobj else {"required_keys": [], "field_specs": {}, "expected_files": []}
    sq_t = args.sql_table or patch.get("sql_table") or plan_o.get("sql_table")
    sq_q = args.sql_query or patch.get("sql_query") or patch.get("filter_sql") or plan_o.get("sql_query")

    cols, r_rows, sm = load_tabular_source(args.data, sql_table=sq_t, sql_query=sq_q, encoding=args.encoding or patch.get("encoding"), sheet_name=args.sheet or patch.get("sheet") or plan_o.get("sheet"))
    rc_orig = list(cols)
    sq_auds = [sm[k] for k in ("sqlite_audit", "query_audit") if sm.get(k)] + [execute_audited_query(q["db"], q["sql"], out_csv=q.get("out_csv"))[1] for q in plan_o.get("extra_sql_queries", []) if isinstance(q, dict) and q.get("db") and q.get("sql")]
    dd = load_data_dictionary(args.dict or plan_o.get("data_dictionary"))
    sents = _dict_and_sentinels(dd, args.missing_sentinels, plan_o, patch)
    cl = _clean_args(args, plan_o, patch, cols, r_rows, sm, dd, sents)
    deriv = apply_derived_columns(cl, list(plan_o.get("derive") or []) + list(patch.get("derive") or []))
    for cc in list(plan_o.get("categorical_columns") or []) + list(patch.get("categorical_columns") or []):
        promote_categorical_column(cl, str(cc).strip(), source_reason="declared categorical_columns")

    gd = {c: describe_vector([r.get(c) for r in cl["cleaned_rows"]], name=c, unit=cl["profiles"][c].get("unit"), alpha=args.alpha, seed=args.seed + i, n_boot=min(args.n_boot, 800)) for i, c in enumerate(cl["columns"]) if cl["profiles"][c]["inferred_type"] == "numeric"}
    analyses, charts = [], []
    for idx, sp in enumerate(_patch_specs(list(plan_o.get("analyses", [])) if plan_o.get("analyses") else _auto_plan_run(cl, args), patch), start=1):
        ao, co = _execute_one(sp, cl, args.alpha, args.seed + idx * 100, args.n_boot, out_d, not args.no_plots, idx)
        analyses.append(ao)
        if co:
            charts.append(co)

    return _finalize_bundle(subcommand="run", args=args, out_dir=out_d, work_dir=work_d, input_dir=Path(args.data).resolve().parent if args.data else None, case_json_path=args.case_json, case_id=cid, output_contract=oc, data_path=args.data, sql_table=sq_t, sql_query=sq_q, raw_cols_orig=rc_orig, raw_rows=r_rows, cleaning=cl, derived_applied=deriv, analyses=analyses, charts=charts, sqlite_audits=sq_auds, global_descriptives=gd, categorical_summaries=None, corr_mat_res=None, multi_source_audit=None, task_guidance=None, analysis_mode="confirmatory" if plan_o.get("analyses") else "exploratory", promoted_int_cols=[], plan_obj=plan_o, plan_patch=patch, extra_fields=_extra_fields_merged(patch, args.extra_fields_json), auto_suite_mode=False)


def cmd_auto_suite(args: argparse.Namespace) -> int:
    in_d, out_d = Path(args.input_dir).resolve(), Path(args.out).resolve()
    work_d = Path(args.work).resolve() if args.work else (out_d / "_work")
    out_d.mkdir(parents=True, exist_ok=True)
    work_d.mkdir(parents=True, exist_ok=True)

    cjp = args.case_json or (str(in_d / "case.json") if (in_d / "case.json").exists() else None)
    man = inspect_case_directory(in_d, case_json_path=cjp)
    cjp, cid = cjp or man.get("case_json_path"), args.case_id or man.get("case_id")
    _write_json(work_d / "intake_manifest.json", man)
    oc = man.get("output_contract") or {"required_keys": [], "optional_keys": [], "field_specs": {}, "expected_files": [], "additional_properties": True, "allowed_top_level_keys": [], "status_enum": []}
    emb, patch = extract_embedded_analysis_plan(man), _load_json_dict(args.plan_patch)

    tchunks: List[str] = []
    tmd = Path(args.task_md) if args.task_md else (Path(man["task_md_path"]) if man.get("task_md_path") else None)
    if tmd and tmd.exists():
        try:
            tchunks.append(tmd.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    tchunks.extend(json.dumps(man[mk], ensure_ascii=False) for mk in ("case_metadata", "material_metadata") if man.get(mk))
    tchunks.extend((json.dumps(wo["content"], ensure_ascii=False) if wo.get("content") is not None else str(wo.get("text_preview") or "")) for wo in man.get("artifact_workorders", []) if wo.get("kind") != "material_json")

    dp, sq_t, sq_q, msa = select_primary_source(man, explicit_data=args.data or patch.get("data") or emb.get("data"), explicit_sql_table=args.sql_table or patch.get("sql_table") or emb.get("sql_table"), explicit_sql_query=args.sql_query or patch.get("sql_query") or patch.get("filter_sql") or emb.get("sql_query"))
    if not dp:
        fr = {"case_id": cid or "unspecified_case_id", "skill": {"name": SKILL_NAME, "version": __version__}, "status": "failed", "summary": f"No data source in {in_d}.", "sources": [], "analysis_results": [], "uncertainty": {"warnings": [f"No data source in {in_d}."]}, "change_records": [], "seven_scenario_coverage": {k: {"checked": True} for k in ("missing_values", "outliers", "duplicate_records", "statistical_assumptions", "chart_selection", "code_execution", "database_fields")}, "artifacts": []}
        _write_json(out_d / "result.json", fr)
        print(json.dumps({"status": "failed", "delivery_ready": False, "error": fr["summary"]}, ensure_ascii=False))
        return 1

    cols, r_rows, sm = load_tabular_source(dp, sql_table=sq_t, sql_query=sq_q, encoding=args.encoding or patch.get("encoding"), sheet_name=args.sheet or patch.get("sheet") or emb.get("sheet"))
    rc_orig = list(cols)
    sq_auds = [sm[k] for k in ("sqlite_audit", "query_audit") if sm.get(k)] + [sq["sqlite_audit"] for sq in man.get("sqlite_databases", []) if str(sq.get("path")) != str(dp) and sq.get("sqlite_audit")]
    dd = load_merged_dictionaries(man, explicit_dict=args.dict)
    sents, tguid = _dict_and_sentinels(dd, args.missing_sentinels, emb, patch), parse_task_guidance("\n".join(tchunks), cols)
    cl = _clean_args(args, emb, patch, cols, r_rows, sm, dd, sents)
    deriv = apply_derived_columns(cl, list(emb.get("derive") or []) + list(patch.get("derive") or []))

    if isinstance(patch.get("categorical_columns"), list):
        emb = {**emb, "categorical_columns": list(dict.fromkeys(list(emb.get("categorical_columns") or []) + list(patch["categorical_columns"])))}
    if isinstance(patch.get("group_order"), list) and patch["group_order"]:
        emb = {**emb, "group_order": list(patch["group_order"])}

    splan = plan_comprehensive_suite(cleaning=cl, guidance=tguid, max_group_outcomes=args.max_group_outcomes, embedded_plan=emb)
    if patch:
        ps = _patch_specs(splan.get("analyses") or [], patch)
        if isinstance(patch.get("group_order"), list) and patch["group_order"]:
            for spi in ps:
                if str(spi.get("design", "")).lower() in ("group", "two_groups", "k_groups", "two_independent_groups", "k_independent_groups") and not spi.get("group_order"):
                    spi["group_order"] = list(patch["group_order"])
        splan["analyses"], splan["plan_patch_applied"] = ps, True
    _write_json(work_d / "auto_suite_plan.json", {k: v for k, v in splan.items() if k != "correlation_matrix"})

    gd = {c: describe_vector([r.get(c) for r in cl["cleaned_rows"]], name=c, unit=cl["profiles"][c].get("unit"), alpha=args.alpha, seed=args.seed + i, n_boot=min(args.n_boot, 600)) for i, c in enumerate(cl["columns"]) if cl["profiles"][c]["inferred_type"] == "numeric" and cl["profiles"][c].get("declared_role") != "id"}
    csums = {c: describe_categorical([r.get(c) for r in cl["cleaned_rows"]], name=c, alpha=args.alpha) for c in cl["columns"] if cl["profiles"][c]["inferred_type"] == "categorical" and cl["profiles"][c]["n_unique_non_missing"] <= 30}

    is_zh_t = bool((tguid or {}).get("language") == "zh")
    cmat, specs, charts = splan.get("correlation_matrix"), list(splan.get("analyses") or []), []
    max_p = 0 if args.no_plots else max(1, int(args.max_plots))
    if max_p > 0 and cmat and cmat.get("status") == "ok":
        hm = render_correlation_heatmap_if_available(cmat, out_d, seed=args.seed, is_zh=is_zh_t)
        if hm:
            charts.append(hm)
    pleft, pidxs = max(0, max_p - len(charts)), set()
    for pfn in (lambda sp: sp.get("design") in {"ols", "contingency", "paired", "friedman", "corr"}, lambda _sp: True):
        for ii, sp in enumerate(specs):
            if len(pidxs) < pleft and ii not in pidxs and pfn(sp):
                pidxs.add(ii)

    analyses = []
    for idx, sp in enumerate(specs, start=1):
        ao, co = _execute_one(sp, cl, args.alpha, args.seed + idx * 100, args.n_boot, out_d, (idx - 1) in pidxs, idx, is_zh=is_zh_t)
        analyses.append(ao)
        if co:
            charts.append(co)

    return _finalize_bundle(subcommand="auto-suite", args=args, out_dir=out_d, work_dir=work_d, input_dir=in_d, case_json_path=cjp, case_id=cid, output_contract=oc, data_path=dp, sql_table=sq_t, sql_query=sq_q, raw_cols_orig=rc_orig, raw_rows=r_rows, cleaning=cl, derived_applied=deriv, analyses=analyses, charts=charts, sqlite_audits=sq_auds, global_descriptives=gd, categorical_summaries=csums, corr_mat_res=cmat, multi_source_audit=msa, task_guidance=tguid, analysis_mode=splan.get("analysis_mode", "exploratory"), promoted_int_cols=splan.get("promoted_integer_group_columns", []), plan_obj=None, plan_patch=patch, extra_fields=_extra_fields_merged(patch, args.extra_fields_json), auto_suite_mode=True)


def _shared_flags(sp: argparse.ArgumentParser, default_n_boot: int) -> None:
    sp.add_argument("--out", required=True)
    for fl in ("--work", "--case-json", "--case-id", "--dict", "--sql-table", "--sql-query", "--sheet", "--encoding", "--id-col", "--missing-sentinels", "--plan-patch", "--extra-fields-json"):
        sp.add_argument(fl, default=None)
    sp.add_argument("--dedup-policy", default="auto", choices=["auto", "drop_exact", "keep_all"])
    for bfl in ("--no-unit-norm", "--normalize-category-case", "--drop-domain-impossible", "--no-plots"):
        sp.add_argument(bfl, action="store_true")
    sp.add_argument("--alpha", type=float, default=0.05)
    sp.add_argument("--seed", type=int, default=42)
    sp.add_argument("--n-boot", type=int, default=default_n_boot)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run_stat_audit.py", description="Scientific Statistical Analysis & Result Interpretation CLI")
    sub = p.add_subparsers(dest="command", required=True)
    pa = sub.add_parser("auto-suite")
    pa.add_argument("--input-dir", required=True)
    pa.add_argument("--task-md", default=None)
    pa.add_argument("--data", default=None)
    pa.add_argument("--max-group-outcomes", type=int, default=25)
    pa.add_argument("--max-plots", type=int, default=6)
    _shared_flags(pa, default_n_boot=600)
    pa.set_defaults(func=cmd_auto_suite)

    pi = sub.add_parser("inspect")
    pi.add_argument("--input-dir", required=True)
    pi.add_argument("--case-json", default=None)
    pi.add_argument("--out", default=None)
    pi.set_defaults(func=cmd_inspect)

    pq = sub.add_parser("query")
    pq.add_argument("--db", required=True)
    pq.add_argument("--sql", required=True)
    pq.add_argument("--out-csv", default=None)
    pq.add_argument("--audit-json", default=None)
    pq.set_defaults(func=cmd_query)

    pv = sub.add_parser("verify")
    pv.add_argument("--out", required=True)
    pv.add_argument("--case-json", default=None)
    pv.set_defaults(func=cmd_verify)

    pr = sub.add_parser("run")
    pr.add_argument("--data", required=True)
    pr.add_argument("--plan", default=None)
    pr.add_argument("--design", default="auto", choices=["auto", "group", "paired", "corr", "ols", "contingency"])
    for fl in ("--outcome", "--group", "--col1", "--col2", "--x", "--y", "--predictors", "--row-var", "--col-var"):
        pr.add_argument(fl, default=None)
    _shared_flags(pr, default_n_boot=1500)
    pr.set_defaults(func=cmd_run)
    return p


def main() -> int:
    args = build_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
