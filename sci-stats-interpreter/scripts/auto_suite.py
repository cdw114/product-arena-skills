"""Zero-manual-plan, task-guided end-to-end statistical suite orchestrator (`auto-suite`).

Given an input directory (e.g. ``/input``), automatically discovers case.json,
task.md, data dictionaries, CSV/TSV/JSON tables, and SQLite databases; audits
data quality and multi-source parity; plans and executes the full applicable
battery of descriptive, group-comparison, pairwise correlation matrix, multiple
OLS regression, paired, and categorical contingency analyses; renders a cohesive
set of publication-grade charts; and builds a contract-verified output bundle.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .chart_engine import render_analysis_chart
from .contract_io import inspect_case_directory
from .data_audit import (
    clean_and_audit_dataset,
    load_data_dictionary,
    load_tabular_source,
)
from .math_core import is_finite, stdev
from .sqlite_audit import execute_audited_query, inspect_sqlite
from .stats_engine import (
    correlation_matrix,
    describe_categorical,
    describe_vector,
)

_GROUP_NAME_HINTS = (
    "species",
    "cultivar",
    "class",
    "variety",
    "group",
    "arm",
    "treatment",
    "condition",
    "cohort",
    "category",
    "type",
    "label",
    "cluster",
    "catalyst",
    "formula",
    "region",
    "strain",
    "subtype",
    "分组",
    "类别",
    "物种",
    "品种",
    "处理",
    "组别",
)

_TARGET_NAME_HINTS = (
    "strength",
    "compressive",
    "outcome",
    "target",
    "response",
    "yield",
    "score",
    "efficiency",
    "concentration",
    "mortality",
    "survival",
    "price",
    "rate",
    "fe_co",
    "crp",
    "抗压强度",
    "强度",
    "浓度",
    "产率",
    "效率",
    "结局",
    "目标",
)

_PAIRED_PATTERNS = [
    (re.compile(r"^(?:pre|before|baseline|t0|initial)[_\-\s]*(.+)$", re.IGNORECASE),
     re.compile(r"^(?:post|after|followup|follow_up|t1|final)[_\-\s]*(.+)$", re.IGNORECASE)),
    (re.compile(r"^(.+)[_\-\s]*(?:pre|before|baseline|t0)$", re.IGNORECASE),
     re.compile(r"^(.+)[_\-\s]*(?:post|after|followup|follow_up|t1)$", re.IGNORECASE)),
]


def _norm_token(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(s).lower())


def _is_low_cardinality_integer_class(col: str, rows: Sequence[Dict[str, Any]]) -> bool:
    """Detect integer-coded categorical class/group columns (e.g. Wine class 1/2/3)."""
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
    uniq = sorted(set(vals))
    if not (2 <= len(uniq) <= 8) or len(vals) < 6:
        return False
    low = col.lower()
    if any(h in low for h in _GROUP_NAME_HINTS) or low in ("target", "y", "label", "class_id", "wine_class"):
        return True
    # Also detect exact consecutive class labels {0,1,2} or {1,2,3} when every class has >= 3 rows
    if uniq in ([0, 1], [1, 2], [0, 1, 2], [1, 2, 3], [0, 1, 2, 3], [1, 2, 3, 4]):
        counts = defaultdict(int)
        for v in vals:
            counts[v] += 1
        if all(c >= 3 for c in counts.values()) and not any(
            u in low for u in ("day", "age", "year", "count", "num", "n_", "step", "dose", "temp", "hour")
        ):
            return True
    return False


def parse_task_guidance(
    task_text: str,
    columns: Sequence[str],
) -> Dict[str, Any]:
    """Extract lightweight column & statistical-intent priorities from task.md / case.json."""
    text = task_text or ""
    low = text.lower()
    norm_text = _norm_token(text)

    mentioned: List[str] = []
    for col in columns:
        c_low = col.lower()
        c_space = re.sub(r"[_\-]+", " ", c_low).strip()
        c_norm = _norm_token(col)
        # Strip unit suffix/bracket for fuzzy match (e.g. compressive_strength_MPa -> compressive strength)
        c_base = re.sub(r"\s*[\(\[（【][^)\]）】]+[\)\]）】]\s*$", "", c_space).strip()
        if (
            (len(c_low) >= 3 and c_low in low)
            or (len(c_space) >= 4 and c_space in low)
            or (len(c_base) >= 4 and c_base in low)
            or (len(c_norm) >= 5 and c_norm in norm_text)
        ):
            mentioned.append(col)

    intent_rules = {
        "descriptive": ("descrip", "summary", "distribution", "mean", "median", "iqr", "描述统计", "分布", "均值", "中位数"),
        "group_comparison": ("group", "compar", "anova", "welch", "kruskal", "t-test", "t test", "mann-whitney", "post-hoc", "tukey", "dunn", "species", "cultivar", "组间", "方差分析", "差异", "多重比较"),
        "paired": ("paired", "before", "after", "pre-post", "baseline", "follow-up", "wilcoxon", "配对", "前后"),
        "correlation": ("correlat", "pearson", "spearman", "kendall", "association", "relationship", "相关", "关联"),
        "regression_ols": ("regress", "ols", "predict", "linear model", "vif", "heteroscedast", "hc3", "r-squared", "r^2", "回归", "预测", "共线性", "异方差"),
        "contingency": ("chi-square", "chi2", "fisher", "contingenc", "cross-tab", "odds ratio", "cramer", "列联", "卡方", "优势比"),
    }
    intents = [name for name, kws in intent_rules.items() if any(kw in low for kw in kws)]
    return {
        "has_task_text": bool(text.strip()),
        "mentioned_columns": mentioned,
        "detected_intents": intents,
    }


def select_primary_source(
    manifest: Dict[str, Any],
    explicit_data: Optional[str] = None,
    explicit_sql_table: Optional[str] = None,
    explicit_sql_query: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str], Dict[str, Any]]:
    """Select best primary tabular source and audit multi-source parity if multiple exist."""
    multi_audit: Dict[str, Any] = {
        "sqlite_files_found": [s["rel_path"] for s in manifest.get("sqlite_databases", [])],
        "tabular_files_found": [t["rel_path"] for t in manifest.get("tabular_files", [])],
        "dictionary_files_found": [d["rel_path"] for d in manifest.get("dictionary_candidates", [])],
        "material_json_found": manifest.get("material_json_path"),
        "artifact_workorders_found": [w.get("rel_path") for w in manifest.get("artifact_workorders", [])],
        "selected_source": None,
        "selected_sql_object": None,
        "cross_source_checks": [],
    }
    if explicit_data:
        multi_audit["selected_source"] = explicit_data
        multi_audit["selected_sql_object"] = explicit_sql_table or ("<custom_sql>" if explicit_sql_query else None)
        return explicit_data, explicit_sql_table, explicit_sql_query, multi_audit

    sqlites = manifest.get("sqlite_databases", [])
    tabs = manifest.get("tabular_files", [])

    chosen_db = None
    chosen_obj = None
    chosen_db_rows = -1
    for sq in sqlites:
        sa = sq.get("sqlite_audit") or {}
        if sa.get("status") != "ok":
            continue
        meta_names = set((sa.get("metadata_tables_preview") or {}).keys())
        # Prefer a non-empty joined view first, else largest non-metadata table
        valid_views = [v for v in sa.get("views", []) if v.get("row_count", 0) > 0]
        valid_tables = [t for t in sa.get("tables", []) if t.get("row_count", 0) > 0 and t["name"] not in meta_names]
        cand = None
        if valid_views:
            cand = max(valid_views, key=lambda x: x["row_count"])
        elif valid_tables:
            cand = max(valid_tables, key=lambda x: x["row_count"])
        elif sa.get("tables"):
            cand = max(sa["tables"], key=lambda x: x["row_count"])
        if cand and cand.get("row_count", 0) > chosen_db_rows:
            chosen_db = sq["path"]
            chosen_obj = cand["name"]
            chosen_db_rows = int(cand.get("row_count", 0))

    best_tab = max(tabs, key=lambda t: t.get("size_bytes", 0)) if tabs else None

    if chosen_db is not None:
        multi_audit["selected_source"] = chosen_db
        multi_audit["selected_sql_object"] = chosen_obj
        # Cross-check against tabular snapshot if also present in /input
        if best_tab is not None:
            t_cols, t_rows, t_meta = load_tabular_source(best_tab["path"])
            if t_meta.get("status") == "ok":
                multi_audit["cross_source_checks"].append(
                    {
                        "sqlite_source": chosen_db,
                        "sqlite_object": chosen_obj,
                        "sqlite_rows": chosen_db_rows,
                        "tabular_source": best_tab["path"],
                        "tabular_rows": len(t_rows),
                        "row_count_match": chosen_db_rows == len(t_rows),
                        "tabular_columns_count": len(t_cols),
                    }
                )
        return chosen_db, chosen_obj, None, multi_audit

    if best_tab is not None:
        multi_audit["selected_source"] = best_tab["path"]
        return best_tab["path"], None, None, multi_audit

    return None, None, None, multi_audit


def load_merged_dictionaries(manifest: Dict[str, Any], explicit_dict: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Merge explicit dictionary and all auto-discovered JSON/CSV/TSV dictionary candidates."""
    merged: Dict[str, Dict[str, Any]] = {}
    for cand in manifest.get("dictionary_candidates", []):
        p = Path(cand["path"])
        if p.suffix.lower() in (".json", ".csv", ".tsv"):
            try:
                loaded = load_data_dictionary(p)
                for k, v in loaded.items():
                    merged[k] = {**merged.get(k, {}), **v}
            except Exception:
                pass
    if explicit_dict:
        for k, v in load_data_dictionary(explicit_dict).items():
            merged[k] = {**merged.get(k, {}), **v}
    return merged


def _detect_paired_columns(numeric_cols: Sequence[str]) -> List[Tuple[str, str]]:
    """Find natural paired column pairs like (followup_crp, baseline_crp)."""
    found: List[Tuple[str, str]] = []
    for pat_pre, pat_post in _PAIRED_PATTERNS:
        pre_map: Dict[str, str] = {}
        post_map: Dict[str, str] = {}
        for col in numeric_cols:
            m1 = pat_pre.match(col)
            m2 = pat_post.match(col)
            if m1:
                pre_map[_norm_token(m1.group(1))] = col
            if m2:
                post_map[_norm_token(m2.group(1))] = col
        for stem, c_pre in pre_map.items():
            if stem in post_map and post_map[stem] != c_pre:
                pair = (post_map[stem], c_pre)
                if pair not in found:
                    found.append(pair)
    return found


def plan_comprehensive_suite(
    cleaning: Dict[str, Any],
    guidance: Dict[str, Any],
    max_group_outcomes: int = 6,
    max_ols_predictors: int = 8,
) -> Dict[str, Any]:
    """Design a complete, zero-manual-plan statistical battery adapted to the dataset schema."""
    profiles = cleaning["profiles"]
    rows = cleaning["cleaned_rows"]
    mentioned = list(guidance.get("mentioned_columns") or [])
    intents = set(guidance.get("detected_intents") or [])

    # Promote low-cardinality integer class columns (e.g. Wine class 1/2/3) to categorical
    promoted_group_cols: List[str] = []
    for col, prof in profiles.items():
        if prof["inferred_type"] == "numeric" and _is_low_cardinality_integer_class(col, rows):
            prof["inferred_type"] = "categorical"
            prof["auto_promoted_from_integer_class"] = True
            promoted_group_cols.append(col)

    num_cols: List[str] = []
    nonconst_num_cols: List[str] = []
    for col, prof in profiles.items():
        if prof["inferred_type"] == "numeric":
            num_cols.append(col)
            vals = [float(r[col]) for r in rows if r.get(col) is not None and is_finite(r[col])]
            if len(vals) >= 3 and stdev(vals, ddof=1) > 1e-12:
                nonconst_num_cols.append(col)

    cat_cols = [
        c
        for c, p in profiles.items()
        if p["inferred_type"] == "categorical" and 2 <= p["n_unique_non_missing"] <= 12
    ]

    # Prioritize grouping column
    def _group_score(c: str) -> Tuple[int, int, int]:
        in_task = 1 if c in mentioned else 0
        hint = 1 if any(h in c.lower() for h in _GROUP_NAME_HINTS) else 0
        # Prefer moderate cardinality (2..6)
        nu = profiles[c]["n_unique_non_missing"]
        card_ok = 1 if 2 <= nu <= 6 else 0
        return (in_task, hint, card_ok)

    cat_cols_ranked = sorted(cat_cols, key=_group_score, reverse=True)
    primary_group = cat_cols_ranked[0] if cat_cols_ranked else None

    # Prioritize numeric outcome columns
    def _target_score(c: str) -> Tuple[int, int, int]:
        in_task = 1 if c in mentioned else 0
        hint = 1 if any(h in c.lower() for h in _TARGET_NAME_HINTS) else 0
        # Classic tabular convention: target is often the last numeric column
        is_last = 1 if (nonconst_num_cols and c == nonconst_num_cols[-1]) else 0
        return (in_task, hint, is_last)

    num_ranked = sorted(nonconst_num_cols, key=_target_score, reverse=True)
    specs: List[Dict[str, Any]] = []

    # 1. Group comparisons across key numeric outcomes when a grouping factor exists
    if primary_group and nonconst_num_cols:
        # Preserve task-mentioned columns first, then natural table order up to max_group_outcomes
        ordered_outcomes: List[str] = []
        for c in mentioned:
            if c in nonconst_num_cols and c not in ordered_outcomes:
                ordered_outcomes.append(c)
        for c in nonconst_num_cols:
            if c not in ordered_outcomes:
                ordered_outcomes.append(c)
        for out_c in ordered_outcomes[:max_group_outcomes]:
            specs.append(
                {
                    "name": f"group_{out_c}_by_{primary_group}",
                    "design": "group",
                    "outcome": out_c,
                    "group": primary_group,
                }
            )

    # 2. Paired comparisons if natural pre/post or baseline/followup columns exist
    for c_post, c_pre in _detect_paired_columns(nonconst_num_cols)[:2]:
        specs.append(
            {
                "name": f"paired_{c_post}_vs_{c_pre}",
                "design": "paired",
                "col1": c_post,
                "col2": c_pre,
            }
        )

    # 3. Multiple OLS regression when regression-oriented (no group factor, task mentions OLS, or clear target)
    ols_target: Optional[str] = None
    if len(nonconst_num_cols) >= 2:
        has_target_hint = any(any(h in c.lower() for h in _TARGET_NAME_HINTS) for c in nonconst_num_cols)
        if primary_group is None or ("regression_ols" in intents) or has_target_hint:
            ols_target = num_ranked[0]
            preds = [c for c in nonconst_num_cols if c != ols_target][:max_ols_predictors]
            if preds:
                specs.append(
                    {
                        "name": f"ols_{ols_target}",
                        "design": "ols",
                        "outcome": ols_target,
                        "predictors": preds,
                    }
                )

    # 4. Top bivariate correlation with full bootstrap CI & sensitivity matrix
    corr_mat_res: Optional[Dict[str, Any]] = None
    if len(nonconst_num_cols) >= 2:
        corr_mat_res = correlation_matrix(rows, nonconst_num_cols, alpha=0.05, max_cols=15)
        if corr_mat_res.get("status") == "ok" and corr_mat_res.get("top_pairs_by_abs_spearman"):
            # Prefer strongest pair involving ols_target if present, else global strongest pair
            chosen_pair = None
            if ols_target:
                for pr in corr_mat_res["top_pairs_by_abs_spearman"]:
                    if ols_target in (pr["var1"], pr["var2"]):
                        chosen_pair = pr
                        break
            if chosen_pair is None:
                chosen_pair = corr_mat_res["top_pairs_by_abs_spearman"][0]
            x_c = chosen_pair["var1"] if chosen_pair["var2"] == ols_target else chosen_pair["var2"]
            y_c = ols_target if ols_target in (chosen_pair["var1"], chosen_pair["var2"]) else chosen_pair["var1"]
            if x_c == y_c:
                x_c, y_c = chosen_pair["var1"], chosen_pair["var2"]
            specs.append(
                {
                    "name": f"corr_{x_c}_vs_{y_c}",
                    "design": "corr",
                    "x": x_c,
                    "y": y_c,
                }
            )

    # 5. Categorical contingency when >= 2 categorical factors exist
    if len(cat_cols_ranked) >= 2:
        rv, cv = cat_cols_ranked[0], cat_cols_ranked[1]
        specs.append(
            {
                "name": f"contingency_{rv}_x_{cv}",
                "design": "contingency",
                "row_var": rv,
                "col_var": cv,
            }
        )

    return {
        "promoted_integer_group_columns": promoted_group_cols,
        "primary_group": primary_group,
        "ols_target": ols_target,
        "numeric_columns": num_cols,
        "nonconstant_numeric_columns": nonconst_num_cols,
        "categorical_columns": cat_cols_ranked,
        "analyses": specs,
        "correlation_matrix": corr_mat_res,
    }


def render_correlation_heatmap_if_available(
    corr_mat_res: Optional[Dict[str, Any]],
    out_dir: Path,
    seed: int = 42,
) -> Optional[Dict[str, Any]]:
    """Render pairwise Spearman correlation heatmap when >= 2 numeric columns exist."""
    if not corr_mat_res or corr_mat_res.get("status") != "ok":
        return None
    cols = corr_mat_res.get("columns", [])
    mat = corr_mat_res.get("spearman_matrix")
    if len(cols) < 2 or not mat:
        return None
    return render_analysis_chart(
        design="correlation_heatmap",
        payload={
            "columns": cols,
            "matrix": mat,
            "metric_label": "Spearman rho",
            "n_total": len(cols),
            "n_groups": len(cols),
        },
        title="Pairwise Correlation Matrix (Spearman rho)",
        subtitle=f"{len(cols)} numeric features | {corr_mat_res.get('n_pairs', 0)} pairs (Holm & BH-FDR adjusted in table)",
        xlabel="Features",
        ylabel="Features",
        out_stem=out_dir / "figures" / "fig0_correlation_heatmap",
        seed=seed,
    )
