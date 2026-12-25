"""Zero-manual-plan, task-guided end-to-end statistical suite orchestrator (`auto-suite`)."""

from __future__ import annotations

import ast
from collections import defaultdict
import math
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .chart_engine import render_analysis_chart
from .data_audit import load_data_dictionary, load_tabular_source
from .math_core import is_finite, stdev
from .stats_engine import correlation_matrix, within_group_correlation_audit

_GROUP_HINTS = ("group", "class", "category", "type", "label", "arm", "treatment", "condition", "cohort", "cluster", "subtype", "code", "分组", "类别", "组别", "处理", "编号")
_TARGET_HINTS = ("outcome", "target", "response", "endpoint", "结局", "目标", "终点")
_PAIRED_PATTERNS = [
    (re.compile(r"^(?:pre|before|baseline|t0|initial)[_\-\s]*(.+)$", re.IGNORECASE), re.compile(r"^(?:post|after|followup|follow_up|t1|final)[_\-\s]*(.+)$", re.IGNORECASE)),
    (re.compile(r"^(.+)[_\-\s]*(?:pre|before|baseline|t0)$", re.IGNORECASE), re.compile(r"^(.+)[_\-\s]*(?:post|after|followup|follow_up|t1)$", re.IGNORECASE)),
]
_INTENT_RULES = {
    "descriptive": ("descrip", "summary", "distribution", "mean", "median", "iqr", "描述统计", "分布", "均值", "中位数"),
    "group_comparison": ("group", "compar", "anova", "welch", "kruskal", "t-test", "t test", "mann-whitney", "post-hoc", "tukey", "dunn", "组间", "方差分析", "差异", "多重比较"),
    "paired": ("paired", "before", "after", "pre-post", "baseline", "follow-up", "wilcoxon", "配对", "前后"),
    "correlation": ("correlat", "pearson", "spearman", "kendall", "association", "relationship", "相关", "关联"),
    "regression_ols": ("regress", "ols", "predict", "linear model", "vif", "heteroscedast", "hc3", "r-squared", "r^2", "回归", "预测", "共线性", "异方差"),
    "contingency": ("chi-square", "chi2", "fisher", "contingenc", "cross-tab", "odds ratio", "cramer", "列联", "卡方", "优势比"),
}
_BIN_OPS: Dict[str, Callable[[float, float], Optional[float]]] = {
    "ratio": lambda a, b: (a / b) if abs(b) > 1e-18 else None,
    "diff": lambda a, b: a - b,
    "sum": lambda a, b: a + b,
    "product": lambda a, b: a * b,
}


def _norm_token(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(s).lower())


def _is_low_cardinality_integer_class(col: str, rows: Sequence[Dict[str, Any]]) -> bool:
    vals = []
    for r in rows:
        v = r.get(col)
        if v is None or str(v).strip() == "":
            continue
        try:
            fv = float(str(v).strip())
            if not math.isfinite(fv) or abs(fv - round(fv)) > 1e-9:
                return False
            vals.append(int(round(fv)))
        except Exception:
            return False
    low = col.lower()
    return 2 <= len(set(vals)) <= 8 and len(vals) >= 6 and (any(h in low for h in _GROUP_HINTS) or low in ("target", "y", "class_id", "group_id"))


def promote_categorical_column(cleaning: Dict[str, Any], col: str, source_reason: str = "integer class code") -> bool:
    prof = (cleaning.get("profiles") or {}).get(col)
    if not prof or prof.get("declared_role") == "id":
        return False
    rows = cleaning["cleaned_rows"]
    prof.update({"inferred_type": "categorical", "auto_promoted_from_integer_class": True, "unit": "N/A (non-quantitative)", "unit_source": f"not_applicable ({source_reason})"})
    for target_rows in (rows, cleaning.get("deduplicated_rows") or []):
        for rr in target_rows:
            v = rr.get(col)
            if v is not None and is_finite(v) and abs(float(v) - round(float(v))) <= 1e-9:
                rr[col] = str(int(round(float(v))))
            elif v is not None and str(v).strip() != "":
                rr[col] = str(v).strip()
    prof["n_unique_non_missing"] = len({r[col] for r in rows if r.get(col) is not None and str(r[col]).strip() != ""})
    if isinstance(cleaning.get("outlier_audit"), dict):
        cleaning["outlier_audit"].pop(col, None)
    if isinstance(cleaning.get("human_confirmations"), list):
        cleaning["human_confirmations"] = [hc for hc in cleaning["human_confirmations"] if not (hc.get("category") == "database_fields_units" and hc.get("column") == col)]
    return True


def parse_task_guidance(task_text: str, columns: Sequence[str]) -> Dict[str, Any]:
    text = task_text or ""
    low, norm_text = text.lower(), _norm_token(text)
    mentioned = []
    for col in columns:
        cl = col.lower()
        cs = re.sub(r"[_\-]+", " ", cl).strip()
        cb = re.sub(r"\s*[\(\[（【][^)\]）】]+[\)\]）】]\s*$", "", cs).strip()
        cn = _norm_token(col)
        if (len(cl) >= 3 and cl in low) or (len(cs) >= 4 and cs in low) or (len(cb) >= 4 and cb in low) or (len(cn) >= 5 and cn in norm_text):
            mentioned.append(col)
    return {
        "has_task_text": bool(text.strip()),
        "language": "zh" if len(re.findall(r"[\u4e00-\u9fff]", text)) >= 8 else "en",
        "mentioned_columns": mentioned,
        "detected_intents": [nm for nm, kws in _INTENT_RULES.items() if any(kw in low for kw in kws)],
    }


def _norm_cell_cmp(v: Any) -> Any:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in ("na", "nan", "null", "none"):
        return None
    try:
        fv = float(s.replace(",", ""))
        if math.isfinite(fv):
            return round(fv, 8)
    except Exception:
        pass
    return s


def compare_source_rows(left_cols: Sequence[str], left_rows: Sequence[Dict[str, Any]], right_cols: Sequence[str], right_rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    col_pairs: List[Tuple[str, str]] = [(c, c) for c in left_cols if c in set(right_cols)]
    mode = "exact"
    if not col_pairs and left_cols and right_cols:
        r_norm: Dict[str, List[str]] = defaultdict(list)
        for rc in right_cols:
            r_norm[_norm_token(rc)].append(rc)
        npairs = [(lc, r_norm[_norm_token(lc)][0]) for lc in left_cols if len(r_norm.get(_norm_token(lc)) or []) == 1]
        if npairs:
            col_pairs, mode = npairs, "normalized_header_names"

    n_l, n_r = len(left_rows), len(right_rows)
    diff_rows: List[int] = []
    samples: List[Dict[str, Any]] = []
    for i in range(min(n_l, n_r)):
        rl, rr = left_rows[i], right_rows[i]
        rdiffs = []
        for cl, cr in col_pairs:
            vl, vr = _norm_cell_cmp(rl.get(cl)), _norm_cell_cmp(rr.get(cr))
            is_num = isinstance(vl, float) and isinstance(vr, float)
            if not ((abs(vl - vr) <= 1e-6 * max(1.0, abs(vl), abs(vr))) if is_num else (vl == vr)):
                ed: Dict[str, Any] = {"column": cl, "sqlite_val": rl.get(cl), "tabular_val": rr.get(cr)}
                if is_num:
                    ad = abs(vr - vl)
                    ed["abs_diff"] = round(ad, 6)
                    if abs(vl) > 1e-12:
                        ed["rel_diff_pct"] = round(100.0 * ad / abs(vl), 2)
                rdiffs.append(ed)
        if rdiffs:
            diff_rows.append(i + 1)
            if len(samples) < 12:
                samples.append({"row_1based": i + 1, "row_0based": i, "diffs": rdiffs[:6]})
    return {
        "row_count_match": n_l == n_r,
        "content_match": bool(n_l == n_r and col_pairs and not diff_rows),
        "header_match_mode": mode,
        "common_columns_count": len(col_pairs),
        "cells_compared": min(n_l, n_r) * len(col_pairs),
        "differing_row_count": len(diff_rows),
        "differing_row_indices_1based": diff_rows[:50],
        "sample_diffs": samples,
    }


_AST_BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: (a / b) if abs(b) > 1e-18 else None, ast.Pow: lambda a, b: float(a ** b) if math.isfinite(a ** b) else None}


def _safe_eval_formula(expr: str, row_vals: Dict[str, Optional[float]]) -> Optional[float]:
    def _ev(node: ast.AST) -> Optional[float]:
        if isinstance(node, ast.Expression):
            return _ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.Name):
            v = row_vals.get(node.id)
            return float(v) if (v is not None and is_finite(v)) else None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = _ev(node.operand)
            return None if v is None else (v if isinstance(node.op, ast.UAdd) else -v)
        if isinstance(node, ast.BinOp) and type(node.op) in _AST_BIN:
            lv, rv = _ev(node.left), _ev(node.right)
            return None if (lv is None or rv is None) else _AST_BIN[type(node.op)](lv, rv)
        raise ValueError(f"Disallowed syntax: {expr}")

    res = _ev(ast.parse(expr, mode="eval"))
    return float(res) if (res is not None and math.isfinite(res)) else None


def apply_derived_columns(cleaning: Dict[str, Any], derive_specs: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    applied: List[Dict[str, Any]] = []
    for spec in (derive_specs or []):
        if not isinstance(spec, dict) or not spec.get("name"):
            continue
        name = str(spec["name"]).strip()
        op = str(spec.get("op", "formula")).lower().strip()
        unit = spec.get("unit") or "derived"
        left = spec.get("left") or spec.get("numerator") or spec.get("col")
        right = spec.get("right") or spec.get("denominator")
        formula = spec.get("formula") or spec.get("expr")

        def _compute(target_rows: List[Dict[str, Any]]) -> Tuple[int, int]:
            n_ok = n_na = 0
            mu_z, sd_z = 0.0, 1.0
            if op == "zscore" and left:
                vs = [float(r[left]) for r in target_rows if r.get(left) is not None and is_finite(r[left])]
                if len(vs) >= 2:
                    mu_z, sd_z = sum(vs) / len(vs), stdev(vs, ddof=1)
            for r in target_rows:
                val: Optional[float] = None
                try:
                    a, b = (r.get(left) if left else None), (r.get(right) if right else None)
                    a_ok, b_ok = (a is not None and is_finite(a)), (b is not None and is_finite(b))
                    if op in _BIN_OPS and a_ok and b_ok:
                        val = _BIN_OPS[op](float(a), float(b))
                    elif op in ("log", "ln", "log10") and a_ok and float(a) > 0.0:
                        val = math.log10(float(a)) if op == "log10" else math.log(float(a))
                    elif op == "zscore" and a_ok and sd_z > 1e-18:
                        val = (float(a) - mu_z) / sd_z
                    elif formula:
                        val = _safe_eval_formula(str(formula), {k: (float(v) if v is not None and is_finite(v) else None) for k, v in r.items()})
                except Exception:
                    val = None
                r[name] = val
                if val is not None and math.isfinite(val):
                    n_ok += 1
                else:
                    n_na += 1
            return n_ok, n_na

        n_ok, n_na = _compute(cleaning["cleaned_rows"])
        if cleaning.get("deduplicated_rows") is not None and cleaning["deduplicated_rows"] is not cleaning["cleaned_rows"]:
            _compute(cleaning["deduplicated_rows"])
        if name not in cleaning["columns"]:
            cleaning["columns"].append(name)
        miss_pct = round(100.0 * n_na / max(1, n_ok + n_na), 4)
        cleaning["profiles"][name] = {"inferred_type": "numeric", "declared_type": "derived", "declared_role": "derived", "unit": unit, "unit_source": f"derived ({op})", "description": f"Derived ({op})", "valid_min": None, "valid_max": None, "n_rows": n_ok + n_na, "n_non_missing": n_ok, "n_missing_tokens": n_na, "n_censored_tokens": 0, "n_numeric_parsed": n_ok, "n_inline_unit_cells": 0, "inline_units_found": {}, "n_date_cells": 0, "n_text_cells": 0, "n_unique_non_missing": len({r[name] for r in cleaning["cleaned_rows"] if r.get(name) is not None})}
        cleaning["missing_summary"][name] = {"n_total": n_ok + n_na, "n_valid": n_ok, "n_missing": n_na, "missing_pct": miss_pct, "severity": "severe_gt_50pct" if miss_pct > 50.0 else ("low_le_5pct" if n_na > 0 else "none"), "inferential_blocked_high_missing": bool(miss_pct > 50.0), "missing_row_indices_sample": []}
        if miss_pct > 50.0 and name not in cleaning.get("blocked_high_missing_columns", []):
            cleaning.setdefault("blocked_high_missing_columns", []).append(name)
        applied.append({"name": name, "op": op, "unit": unit, "n_valid": n_ok, "n_missing": n_na})
    return applied


def extract_embedded_analysis_plan(manifest: Dict[str, Any]) -> Dict[str, Any]:
    plan: Dict[str, Any] = next((dict(src["analysis_plan"]) for src in (manifest.get("case_metadata"), manifest.get("material_metadata")) if isinstance(src, dict) and isinstance(src.get("analysis_plan"), dict)), {})
    sentinels, add_a = list(plan.get("missing_sentinels") or []), list(plan.get("add_analyses") or [])
    for wo in (manifest.get("artifact_workorders") or []):
        c = wo.get("content")
        if not isinstance(c, dict):
            continue
        if not plan and isinstance(c.get("analysis_plan"), dict):
            plan.update(c["analysis_plan"])
            sentinels, add_a = list(plan.get("missing_sentinels") or sentinels), list(plan.get("add_analyses") or add_a)
        sentinels.extend(float(x) for x in ([c.get("missing_sentinel")] + (c.get("missing_sentinels") if isinstance(c.get("missing_sentinels"), list) else [])) if isinstance(x, (int, float)) and not isinstance(x, bool) and is_finite(x) and float(x) not in sentinels)
        add_a.extend(dict(a) for a in (c.get("add_analyses") if isinstance(c.get("add_analyses"), list) else []) if isinstance(a, dict) and a.get("design"))
        if not plan.get("sql_query") and isinstance(c.get("sql_query"), str) and c["sql_query"].strip():
            plan["sql_query"] = c["sql_query"].strip()
        if not plan.get("derive") and isinstance(c.get("derive"), list):
            plan["derive"] = list(c["derive"])
    if sentinels:
        plan["missing_sentinels"] = sentinels
    if add_a:
        plan["add_analyses"] = add_a
    return plan


def select_primary_source(manifest: Dict[str, Any], explicit_data: Optional[str] = None, explicit_sql_table: Optional[str] = None, explicit_sql_query: Optional[str] = None) -> Tuple[Optional[str], Optional[str], Optional[str], Dict[str, Any]]:
    multi: Dict[str, Any] = {
        "sqlite_files_found": [s["rel_path"] for s in manifest.get("sqlite_databases", [])],
        "tabular_files_found": [t["rel_path"] for t in manifest.get("tabular_files", [])],
        "dictionary_files_found": [d["rel_path"] for d in manifest.get("dictionary_candidates", [])],
        "material_json_found": Path(manifest["material_json_path"]).name if manifest.get("material_json_path") else None,
        "artifact_workorders_found": [w.get("rel_path") for w in manifest.get("artifact_workorders", [])],
        "selected_source": None, "selected_sql_object": None, "cross_source_checks": [],
    }
    if explicit_data:
        multi["selected_source"] = Path(explicit_data).name
        multi["selected_sql_object"] = explicit_sql_table or ("<custom_sql>" if explicit_sql_query else None)
        return explicit_data, explicit_sql_table, explicit_sql_query, multi

    chosen_db = chosen_obj = None
    chosen_rows = -1
    for sq in manifest.get("sqlite_databases", []):
        sa = sq.get("sqlite_audit") or {}
        if sa.get("status") != "ok":
            continue
        meta_names = set((sa.get("metadata_tables_preview") or {}).keys())
        cands = [v for v in sa.get("views", []) if v.get("row_count", 0) > 0 and v.get("status") != "broken"] or [t for t in sa.get("tables", []) if t.get("row_count", 0) > 0 and t["name"] not in meta_names] or sa.get("tables", [])
        if cands:
            best = max(cands, key=lambda x: x.get("row_count", 0))
            if best.get("row_count", 0) > chosen_rows:
                chosen_db, chosen_obj, chosen_rows = sq["path"], best["name"], int(best.get("row_count", 0))

    tabs = manifest.get("tabular_files", [])
    best_tab = max(tabs, key=lambda t: t.get("size_bytes", 0)) if tabs else None
    if chosen_db is not None:
        sql_obj = explicit_sql_table or chosen_obj
        multi["selected_source"], multi["selected_sql_object"] = Path(chosen_db).name, ("<custom_sql>" if explicit_sql_query else sql_obj)
        if best_tab is not None and not explicit_sql_query:
            dc, dr, dm = load_tabular_source(chosen_db, sql_table=sql_obj)
            tc, tr, tm = load_tabular_source(best_tab["path"])
            if dm.get("status") == "ok" and tm.get("status") == "ok":
                multi["cross_source_checks"].append({"sqlite_source": Path(chosen_db).name, "sqlite_object": sql_obj, "sqlite_rows": len(dr), "tabular_source": Path(best_tab["path"]).name, "tabular_rows": len(tr), "tabular_columns_count": len(tc), **compare_source_rows(dc, dr, tc, tr)})
        return chosen_db, (None if explicit_sql_query else sql_obj), explicit_sql_query, multi
    if best_tab is not None:
        multi["selected_source"] = Path(best_tab["path"]).name
        return best_tab["path"], None, None, multi
    return None, None, None, multi


def load_merged_dictionaries(manifest: Dict[str, Any], explicit_dict: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}
    for p_str in [c["path"] for c in manifest.get("dictionary_candidates", []) if Path(c["path"]).suffix.lower() in (".json", ".csv", ".tsv")] + ([explicit_dict] if explicit_dict else []):
        try:
            for k, v in load_data_dictionary(p_str).items():
                merged[k] = {**merged.get(k, {}), **v}
        except Exception:
            pass
    return merged


def _detect_paired_columns(numeric_cols: Sequence[str]) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    for pat_pre, pat_post in _PAIRED_PATTERNS:
        pre_m = {_norm_token(m.group(1)): c for c in numeric_cols for m in [pat_pre.match(c)] if m}
        post_m = {_norm_token(m.group(1)): c for c in numeric_cols for m in [pat_post.match(c)] if m}
        for stem, c_pre in pre_m.items():
            if stem in post_m and post_m[stem] != c_pre and (post_m[stem], c_pre) not in found:
                found.append((post_m[stem], c_pre))
    return found


def plan_comprehensive_suite(cleaning: Dict[str, Any], guidance: Dict[str, Any], max_group_outcomes: int = 25, max_ols_predictors: int = 12, embedded_plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    profiles, rows = cleaning["profiles"], cleaning["cleaned_rows"]
    ms_map = cleaning.get("missing_summary") or {}
    blocked = set(cleaning.get("blocked_high_missing_columns") or [])
    mentioned = list(guidance.get("mentioned_columns") or [])
    intents = set(guidance.get("detected_intents") or [])
    emb = embedded_plan or {}
    explicit_cats = {str(c).strip() for c in (emb.get("categorical_columns") or []) if str(c).strip()}

    promoted: List[str] = []
    for col, prof in profiles.items():
        if col in explicit_cats and prof["inferred_type"] != "categorical":
            if promote_categorical_column(cleaning, col, source_reason="declared categorical_columns"):
                promoted.append(col)
        elif prof["inferred_type"] == "numeric" and prof.get("declared_role") != "id" and _is_low_cardinality_integer_class(col, rows):
            if promote_categorical_column(cleaning, col, source_reason="integer class code"):
                promoted.append(col)

    num_cols, nonconst_cols, eligible_cols = [], [], []
    for col, prof in profiles.items():
        if prof["inferred_type"] == "numeric" and prof.get("declared_role") != "id":
            num_cols.append(col)
            vals = [float(r[col]) for r in rows if r.get(col) is not None and is_finite(r[col])]
            if len(vals) >= 3 and stdev(vals, ddof=1) > 1e-18:
                nonconst_cols.append(col)
                if col not in blocked and not (ms_map.get(col) or {}).get("inferential_blocked_high_missing"):
                    eligible_cols.append(col)

    cat_cols = [c for c, p in profiles.items() if p["inferred_type"] == "categorical" and 2 <= p["n_unique_non_missing"] <= 12]
    cat_ranked = sorted(cat_cols, key=lambda c: (profiles[c].get("declared_role") in ("group", "grouping", "arm", "treatment"), c in mentioned, any(h in c.lower() for h in _GROUP_HINTS), 2 <= profiles[c]["n_unique_non_missing"] <= 6), reverse=True)
    emb_analyses = emb.get("analyses") if (isinstance(emb.get("analyses"), list) and emb.get("analyses")) else None
    mode = "confirmatory" if (emb.get("mode") == "confirmatory" or emb_analyses) else "exploratory"
    corr_mat = correlation_matrix(rows, eligible_cols, alpha=0.05, max_cols=20) if len(eligible_cols) >= 2 else None
    primary_group = (cat_cols[0] if cat_cols else None) if emb_analyses else (cat_ranked[0] if cat_ranked else None)
    if corr_mat and corr_mat.get("status") == "ok" and primary_group:
        corr_mat["within_group_stratified"] = within_group_correlation_audit(rows, eligible_cols, primary_group, alpha=0.05)

    specs: List[Dict[str, Any]] = []
    ols_target: Optional[str] = None
    if emb_analyses:
        for raw_sp in emb_analyses:
            if not isinstance(raw_sp, dict):
                continue
            sp = dict(raw_sp)
            if sp.get("design") == "ols" and sp.get("adjust_for"):
                adj = [sp["adjust_for"]] if isinstance(sp["adjust_for"], str) else list(sp["adjust_for"])
                base_p = list(sp.get("predictors") or [])
                all_p = base_p + [c for c in adj if c not in base_p]
                bn = sp.get("name", f"ols_{sp.get('outcome')}")
                base_clean = {k: v for k, v in sp.items() if k != "adjust_for"}
                specs.extend([{**base_clean, "name": f"{bn}_unadjusted", "predictors": base_p, "_complete_on_cols": all_p}, {**base_clean, "name": f"{bn}_adjusted", "predictors": all_p}])
            else:
                specs.append(sp)
    else:
        num_ranked = sorted(eligible_cols, key=lambda c: (c in mentioned, any(h in c.lower() for h in _TARGET_HINTS) or c.lower() == "y", bool(eligible_cols and c == eligible_cols[-1])), reverse=True)
        if primary_group and eligible_cols:
            for out_c in list(dict.fromkeys([c for c in mentioned if c in eligible_cols] + eligible_cols))[:max_group_outcomes]:
                sp_g: Dict[str, Any] = {"name": f"group_{out_c}_by_{primary_group}", "design": "group", "outcome": out_c, "group": primary_group}
                if emb.get("group_order"):
                    sp_g["group_order"] = list(emb["group_order"])
                specs.append(sp_g)
        paired_found = _detect_paired_columns(eligible_cols)[:4]
        for c_post, c_pre in paired_found:
            specs.append({"name": f"paired_{c_post}_vs_{c_pre}", "design": "paired", "col1": c_post, "col2": c_pre})
        if len(eligible_cols) >= 2 and (("regression_ols" in intents) or (primary_group is None and not paired_found)):
            pre_set = {c_pre for _, c_pre in paired_found}
            ols_target = ([c for c in num_ranked if c not in pre_set] or num_ranked)[0]
            preds = [c for c in eligible_cols if c != ols_target][:max_ols_predictors]
            if preds:
                specs.append({"name": f"ols_{ols_target}", "design": "ols", "outcome": ols_target, "predictors": preds})
        if corr_mat and corr_mat.get("status") == "ok" and corr_mat.get("top_pairs_by_abs_spearman"):
            cp = next((pr for pr in corr_mat["top_pairs_by_abs_spearman"] if ols_target and ols_target in (pr["var1"], pr["var2"])), None) or corr_mat["top_pairs_by_abs_spearman"][0]
            xc = cp["var1"] if cp["var2"] == ols_target else cp["var2"]
            yc = ols_target if ols_target in (cp["var1"], cp["var2"]) else cp["var1"]
            if xc == yc:
                xc, yc = cp["var1"], cp["var2"]
            specs.append({"name": f"corr_{xc}_vs_{yc}", "design": "corr", "x": xc, "y": yc})
        if len(cat_ranked) >= 2:
            specs.append({"name": f"contingency_{cat_ranked[0]}_x_{cat_ranked[1]}", "design": "contingency", "row_var": cat_ranked[0], "col_var": cat_ranked[1]})
        seen_n = {str(s.get("name")) for s in specs}
        for sp in (emb.get("add_analyses") or []):
            if isinstance(sp, dict) and sp.get("design") and str(sp.get("name") or "") not in seen_n:
                specs.append(dict(sp))
                if sp.get("name"):
                    seen_n.add(str(sp["name"]))

    return {
        "analysis_mode": mode, "promoted_integer_group_columns": promoted, "primary_group": primary_group,
        "ols_target": ols_target, "numeric_columns": num_cols, "nonconstant_numeric_columns": nonconst_cols,
        "eligible_numeric_columns": eligible_cols, "blocked_high_missing_columns": sorted(blocked),
        "categorical_columns": cat_cols if emb_analyses else cat_ranked, "analyses": specs, "correlation_matrix": corr_mat,
    }


def render_correlation_heatmap_if_available(corr_mat_res: Optional[Dict[str, Any]], out_dir: Path, seed: int = 42, is_zh: bool = False) -> Optional[Dict[str, Any]]:
    if not corr_mat_res or corr_mat_res.get("status") != "ok":
        return None
    cols, mat = corr_mat_res.get("columns", []), corr_mat_res.get("spearman_matrix")
    if len(cols) < 2 or not mat:
        return None
    return render_analysis_chart(
        design="correlation_heatmap",
        payload={"columns": cols, "matrix": mat, "metric_label": "Spearman rho", "n_total": len(cols), "n_groups": len(cols)},
        title="成对相关矩阵（Spearman 秩相关 ρ）" if is_zh else "Pairwise Correlation Matrix (Spearman rho)",
        subtitle=f"{len(cols)} 个数值变量 | {corr_mat_res.get('n_pairs', 0)} 对（Holm 与 BH-FDR 校正见表）" if is_zh else f"{len(cols)} numeric features | {corr_mat_res.get('n_pairs', 0)} pairs (Holm & BH-FDR adjusted in table)",
        xlabel="变量" if is_zh else "Features", ylabel="变量" if is_zh else "Features",
        out_stem=out_dir / "figures" / "fig0_correlation_heatmap", seed=seed, lang="zh" if is_zh else "en",
    )
