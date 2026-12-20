"""Task-guided and manifest-plan-compiled end-to-end statistical suite orchestrator.

Supports:
  - Native compilation of explicit analysis plans embedded in case.json / material.json / plan.json
    (confirmatory mode) alongside comprehensive assumption-driven screening (exploratory mode)
  - Declarative derived columns (interval/quantile binning, ratios, logs, differences, safe AST math)
  - Explicit group_order and requested statistical test overrides
  - Multi-source discovery across SQLite tables/views, CSV/TSV/JSON tables, inline manifest tables,
    and embedded read-only SQL queries, with cross-source parity auditing
"""

from __future__ import annotations

import ast
import math
import operator
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .chart_engine import render_analysis_chart
from .data_audit import (
    load_data_dictionary,
    load_tabular_source,
)
from .math_core import is_finite, mean, quantile, stdev
from .stats_engine import (
    correlation_matrix,
     normalize_requested_method,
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
    "tier",
    "bin",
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
    (
        re.compile(r"^(?:pre|before|baseline|t0|initial)[_\-\s]*(.+)$", re.IGNORECASE),
        re.compile(r"^(?:post|after|followup|follow_up|t1|final)[_\-\s]*(.+)$", re.IGNORECASE),
    ),
    (
        re.compile(r"^(.+)[_\-\s]*(?:pre|before|baseline|t0)$", re.IGNORECASE),
        re.compile(r"^(.+)[_\-\s]*(?:post|after|followup|follow_up|t1)$", re.IGNORECASE),
    ),
]

_MANIFEST_META_KEYS = {
    "output_contract",
    "analysis_plan",
    "analysisplan",
    "planned_analyses",
    "requested_analyses",
    "analyses",
    "analysis_tasks",
    "plan",
    "questions",
    "tasks",
    "derive",
    "derived_columns",
    "feature_engineering",
    "constraints",
    "checks",
    "compliance_checks",
    "deliverables",
    "expected_files",
    "artifacts",
    "files",
    "rules",
    "warnings",
    "errors",
    "exceptions",
    "queries",
    "sql_queries",
}

_PLAN_CONTAINER_KEYS = (
    "analysis_plan",
    "analysisPlan",
    "planned_analyses",
    "plannedAnalyses",
    "requested_analyses",
    "requestedAnalyses",
    "analysis_tasks",
    "analyses",
    "plan",
)

_GROUP_DESIGN_ALIASES = {
    "group",
    "groups",
    "two_group",
    "two_groups",
    "k_groups",
    "group_compare",
    "group_comparison",
    "compare_groups",
    "group_difference",
    "two_independent_groups",
    "k_independent_groups",
    "student_t",
    "welch_t",
    "mann_whitney",
    "mann_whitney_u",
    "one_way_anova",
    "anova",
    "welch_anova",
    "kruskal",
    "kruskal_wallis",
}

_PAIRED_DESIGN_ALIASES = {
    "paired",
    "paired_test",
    "paired_compare",
    "paired_comparison",
    "paired_two_conditions",
    "paired_t",
    "wilcoxon",
    "wilcoxon_signed_rank",
}

_CORR_DESIGN_ALIASES = {
    "corr",
    "correlate",
    "correlation",
    "bivariate_correlation",
    "association",
    "pearson",
    "spearman",
    "kendall",
}

_OLS_DESIGN_ALIASES = {
    "ols",
    "regression",
    "ols_regression",
    "linear_regression",
    "multiple_regression",
    "multiple_linear_regression",
    "lm",
}

_CONTINGENCY_DESIGN_ALIASES = {
    "contingency",
    "contingency_table",
    "categorical_contingency",
    "categorical_association",
    "chi2",
    "chi_square",
    "chisquare",
    "fisher",
    "fisher_exact",
}


def _norm_token(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(s).lower())


def _snake_key(s: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(s).strip())
    return re.sub(r"[^a-z0-9]+", "_", s1.lower()).strip("_")


def resolve_column_fuzzy(columns: Sequence[str], requested: Optional[str]) -> Optional[str]:
    """Resolve exact, case-folded, unit-stripped, or CamelCase/snake_case column names."""
    if not requested or not str(requested).strip():
        return None
    req = str(requested).strip()
    if req in columns:
        return req
    req_low = req.lower()
    for c in columns:
        if c.lower() == req_low:
            return c
    req_norm = _norm_token(req)
    if not req_norm:
        return None
    for c in columns:
        if _norm_token(c) == req_norm:
            return c
    # Unit-stripped base comparison (e.g. compressive_strength -> compressive_strength_MPa)
    for c in columns:
        c_base = re.sub(r"\s*[\(\[（【][^)\]）】]+[\)\]）】]\s*$", "", c).strip()
        c_base = re.sub(r"_(?:mpa|kpa|pa|cm|mm|m|mg|ug|g|kg|ml|l|ms|s|pct|percent)$", "", c_base, flags=re.IGNORECASE)
        if _norm_token(c_base) == req_norm:
            return c
    return None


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
    ascii_tokens = {t for t in re.split(r"[^a-z0-9]+", low) if t}
    cjk_hints = [h for h in _GROUP_NAME_HINTS if not h.isascii()]
    ascii_hints = {h for h in _GROUP_NAME_HINTS if h.isascii()}
    has_group_name_hint = bool(ascii_tokens & ascii_hints) or any(h in low for h in cjk_hints) or low in ("class_id", "wine_class", "group_id")
    is_contiguous_codes = uniq in ([0, 1], [1, 2], [0, 1, 2], [1, 2, 3], [0, 1, 2, 3], [1, 2, 3, 4], [1, 2, 3, 4, 5])
    if has_group_name_hint and (is_contiguous_codes or max(uniq) <= 12):
        return True
    if is_contiguous_codes:
        counts = defaultdict(int)
        for v in vals:
            counts[v] += 1
        metric_tokens = {"day", "days", "age", "year", "years", "count", "num", "step", "dose", "temp", "hour", "hours", "score", "y", "target", "value"}
        if all(c >= 3 for c in counts.values()) and not (ascii_tokens & metric_tokens):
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
        "group_comparison": (
            "group",
            "compar",
            "anova",
            "welch",
            "kruskal",
            "t-test",
            "t test",
            "mann-whitney",
            "post-hoc",
            "tukey",
            "dunn",
            "species",
            "cultivar",
            "组间",
            "方差分析",
            "差异",
            "多重比较",
        ),
        "paired": ("paired", "before", "after", "pre-post", "baseline", "follow-up", "wilcoxon", "配对", "前后"),
        "correlation": ("correlat", "pearson", "spearman", "kendall", "association", "relationship", "相关", "关联"),
        "regression_ols": (
            "regress",
            "ols",
            "predict",
            "linear model",
            "vif",
            "heteroscedast",
            "hc3",
            "r-squared",
            "r^2",
            "回归",
            "预测",
            "共线性",
            "异方差",
        ),
        "contingency": ("chi-square", "chi2", "fisher", "contingenc", "cross-tab", "odds ratio", "cramer", "列联", "卡方", "优势比"),
    }
    intents = [name for name, kws in intent_rules.items() if any(kw in low for kw in kws)]
    return {
        "has_task_text": bool(text.strip()),
        "mentioned_columns": mentioned,
        "detected_intents": intents,
    }


def extract_inline_tables(
    container_obj: Any,
    origin_label: str = "case.json",
) -> List[Dict[str, Any]]:
    """Extract inline tabular datasets embedded inside case.json / material.json."""
    found: List[Dict[str, Any]] = []
    if not isinstance(container_obj, dict):
        return found

    def _from_records(label: str, recs: Any) -> None:
        if isinstance(recs, list) and len(recs) >= 2 and all(isinstance(r, dict) and r for r in recs[:10]):
            cols: List[str] = []
            for r in recs[:25]:
                if isinstance(r, dict):
                    for k in r.keys():
                        if str(k) not in cols:
                            cols.append(str(k))
            # Avoid misclassifying list-of-questions/specs as data tables
            spec_like = {"id", "question", "type", "design", "method", "sql", "path", "description"}
            if len(cols) >= 2 and not (set(c.lower() for c in cols) <= spec_like):
                rows = [{c: r.get(c) for c in cols} for r in recs if isinstance(r, dict)]
                found.append({"label": label, "origin": origin_label, "columns": cols, "rows": rows})
        elif isinstance(recs, dict) and len(recs) >= 2 and all(isinstance(v, list) for v in recs.values()):
            lengths = {len(v) for v in recs.values()}
            if len(lengths) == 1 and next(iter(lengths)) >= 2:
                n = next(iter(lengths))
                cols = [str(k) for k in recs.keys()]
                rows = [{c: recs[c][i] for c in cols} for i in range(n)]
                found.append({"label": label, "origin": origin_label, "columns": cols, "rows": rows})

    for key in ("inline_table", "inline_data", "dataset", "table", "data", "rows", "records", "observations"):
        if key in container_obj:
            _from_records(f"{origin_label}:{key}", container_obj[key])
    for map_key in ("inline_tables", "datasets", "tables"):
        sub = container_obj.get(map_key)
        if isinstance(sub, dict):
            for sub_name, sub_val in sub.items():
                if isinstance(sub_val, dict) and ("rows" in sub_val or "data" in sub_val or "records" in sub_val):
                    _from_records(f"{origin_label}:{sub_name}", sub_val.get("rows") or sub_val.get("data") or sub_val.get("records"))
                else:
                    _from_records(f"{origin_label}:{sub_name}", sub_val)
        elif isinstance(sub, list):
            for idx, item in enumerate(sub, start=1):
                if isinstance(item, dict) and ("rows" in item or "data" in item):
                    nm = str(item.get("name") or item.get("id") or f"table_{idx}")
                    _from_records(f"{origin_label}:{nm}", item.get("rows") or item.get("data"))
    return found


def extract_embedded_sql_queries(
    case_obj: Optional[Dict[str, Any]],
    material_obj: Optional[Dict[str, Any]],
    manifest: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, str]]:
    """Extract read-only SELECT/WITH SQL queries declared in case.json, material.json, or .sql files."""
    queries: List[Dict[str, str]] = []
    seen_sql = set()

    def _add_sql(sql_val: Any, label: str) -> None:
        if not isinstance(sql_val, str):
            return
        s = sql_val.strip()
        if not s or s in seen_sql:
            return
        if re.match(r"^(?:SELECT|WITH)\b", s, flags=re.IGNORECASE):
            seen_sql.add(s)
            queries.append({"label": label, "sql": s})

    for origin_name, obj in (("case.json", case_obj), ("material.json", material_obj)):
        if not isinstance(obj, dict):
            continue
        for k in ("sql", "sql_query", "query"):
            _add_sql(obj.get(k), f"{origin_name}:{k}")
        for list_k in ("queries", "sql_queries"):
            qlist = obj.get(list_k)
            if isinstance(qlist, list):
                for idx, item in enumerate(qlist, start=1):
                    if isinstance(item, str):
                        _add_sql(item, f"{origin_name}:{list_k}[{idx}]")
                    elif isinstance(item, dict):
                        _add_sql(item.get("sql") or item.get("query"), str(item.get("id") or item.get("name") or f"{origin_name}:{list_k}[{idx}]"))
            elif isinstance(qlist, dict):
                for qk, qv in qlist.items():
                    _add_sql(qv if isinstance(qv, str) else (qv.get("sql") if isinstance(qv, dict) else None), f"{origin_name}:{qk}")

    if isinstance(manifest, dict):
        for f_entry in manifest.get("other_files", []):
            p_str = str(f_entry.get("path") or "")
            if p_str.lower().endswith(".sql"):
                try:
                    p = Path(p_str)
                    if p.exists() and p.stat().st_size <= 128 * 1024:
                        _add_sql(p.read_text(encoding="utf-8-sig"), f"file:{p.name}")
                except Exception:
                    pass
    return queries


def select_primary_source(
    manifest: Dict[str, Any],
    explicit_data: Optional[str] = None,
    explicit_sql_table: Optional[str] = None,
    explicit_sql_query: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str], Dict[str, Any]]:
    """Select best primary tabular source and audit multi-source parity + secondary tables."""
    multi_audit: Dict[str, Any] = {
        "sqlite_files_found": [s["rel_path"] for s in manifest.get("sqlite_databases", [])],
        "tabular_files_found": [t["rel_path"] for t in manifest.get("tabular_files", [])],
        "dictionary_files_found": [d["rel_path"] for d in manifest.get("dictionary_candidates", [])],
        "material_json_found": manifest.get("material_json_path"),
        "artifact_workorders_found": [w.get("rel_path") for w in manifest.get("artifact_workorders", [])],
        "selected_source": None,
        "selected_sql_object": None,
        "cross_source_checks": [],
        "secondary_sources": [],
    }
    if explicit_data:
        multi_audit["selected_source"] = explicit_data
        multi_audit["selected_sql_object"] = explicit_sql_table or ("<custom_sql>" if explicit_sql_query else None)
        return explicit_data, explicit_sql_table, explicit_sql_query, multi_audit

    def _cells_equivalent(a: Any, b: Any) -> bool:
        sa = "" if a is None else str(a).strip()
        sb = "" if b is None else str(b).strip()
        if sa == sb:
            return True
        if is_finite(sa) and is_finite(sb):
            fa, fb = float(sa), float(sb)
            return abs(fa - fb) <= 1e-9 * max(1.0, abs(fa), abs(fb))
        return False

    def _is_verified_mirror(db_path: str, db_obj: Optional[str], t_cols: Sequence[str], t_rows: Sequence[Dict[str, Any]]) -> bool:
        if not db_obj or len(t_rows) > 50000:
            return False
        d_cols, d_rows, d_meta = load_tabular_source(db_path, sql_table=db_obj)
        if d_meta.get("status") != "ok" or list(d_cols) != list(t_cols) or len(d_rows) != len(t_rows):
            return False
        for dr, tr in zip(d_rows, t_rows):
            for col_k in d_cols:
                if not _cells_equivalent(dr.get(col_k), tr.get(col_k)):
                    return False
        return True

    sqlites = manifest.get("sqlite_databases", [])
    tabs = manifest.get("tabular_files", [])

    chosen_db = None
    chosen_obj = None
    chosen_db_rows = -1
    all_sqlite_domain_tables: List[Dict[str, Any]] = []
    explicit_table_matches: List[Tuple[str, str, int]] = []
    ci_table_matches: List[Tuple[str, str, int]] = []
    for sq in sqlites:
        sa = sq.get("sqlite_audit") or {}
        if sa.get("status") != "ok":
            continue
        meta_names = set((sa.get("metadata_tables_preview") or {}).keys())
        all_objs = list(sa.get("views", [])) + list(sa.get("tables", []))
        if explicit_sql_table:
            for obj in all_objs:
                oname = str(obj.get("name") or "")
                rcnt = int(obj.get("row_count", 0))
                if oname == explicit_sql_table:
                    explicit_table_matches.append((sq["path"], oname, rcnt))
                elif oname.lower() == explicit_sql_table.lower():
                    ci_table_matches.append((sq["path"], oname, rcnt))
        valid_views = [v for v in sa.get("views", []) if v.get("row_count", 0) > 0]
        valid_tables = [t for t in sa.get("tables", []) if t.get("row_count", 0) > 0 and t["name"] not in meta_names]
        for vt in valid_tables:
            all_sqlite_domain_tables.append({"db_path": sq["path"], "rel_path": sq["rel_path"], "table": vt["name"], "row_count": int(vt.get("row_count", 0))})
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

    if explicit_sql_table:
        matches = explicit_table_matches or ci_table_matches
        if len(matches) > 1:
            multi_audit["selection_error"] = (
                f"Ambiguous --sql-table '{explicit_sql_table}' matched multiple SQLite databases; specify --data explicitly."
            )
            return None, explicit_sql_table, explicit_sql_query, multi_audit
        if len(matches) == 1:
            chosen_db, chosen_obj, chosen_db_rows = matches[0]
        elif sqlites:
            chosen_db = sqlites[0]["path"]
            chosen_obj = explicit_sql_table
            chosen_db_rows = -1
        else:
            multi_audit["selection_error"] = f"--sql-table '{explicit_sql_table}' specified, but no SQLite database found in input."
            return None, explicit_sql_table, explicit_sql_query, multi_audit

    best_tab = max(tabs, key=lambda t: t.get("size_bytes", 0)) if tabs else None

    if chosen_db is not None:
        multi_audit["selected_source"] = chosen_db
        multi_audit["selected_sql_object"] = "<custom_sql>" if explicit_sql_query else chosen_obj
        for tab in tabs:
            t_cols, t_rows, t_meta = load_tabular_source(tab["path"])
            if t_meta.get("status") == "ok":
                row_count_match = (not explicit_sql_query) and (chosen_db_rows == len(t_rows))
                content_match = row_count_match and _is_verified_mirror(chosen_db, chosen_obj, t_cols, t_rows)
                multi_audit["cross_source_checks"].append(
                    {
                        "sqlite_source": chosen_db,
                        "sqlite_object": "<custom_sql>" if explicit_sql_query else chosen_obj,
                        "sqlite_rows": chosen_db_rows if not explicit_sql_query else None,
                        "tabular_source": tab["path"],
                        "tabular_rows": len(t_rows),
                        "row_count_match": row_count_match,
                        "content_match": content_match,
                        "tabular_columns_count": len(t_cols),
                    }
                )
                if not content_match:
                    multi_audit["secondary_sources"].append(
                        {"kind": "tabular_file", "path": tab["path"], "rel_path": tab.get("rel_path"), "rows": len(t_rows), "columns": t_cols}
                    )
        for sdt in all_sqlite_domain_tables:
            if not (sdt["db_path"] == chosen_db and sdt["table"] == chosen_obj and not explicit_sql_query):
                multi_audit["secondary_sources"].append(
                    {"kind": "sqlite_table", "path": sdt["db_path"], "rel_path": sdt["rel_path"], "sql_table": sdt["table"], "rows": sdt["row_count"]}
                )
        return chosen_db, chosen_obj, explicit_sql_query, multi_audit

    if best_tab is not None:
        multi_audit["selected_source"] = best_tab["path"]
        for tab in tabs:
            if tab["path"] != best_tab["path"]:
                t_cols, t_rows, t_meta = load_tabular_source(tab["path"])
                if t_meta.get("status") == "ok":
                    multi_audit["secondary_sources"].append(
                        {"kind": "tabular_file", "path": tab["path"], "rel_path": tab.get("rel_path"), "rows": len(t_rows), "columns": t_cols}
                    )
        return best_tab["path"], None, None, multi_audit

    return None, None, None, multi_audit


def load_merged_dictionaries(manifest: Dict[str, Any], explicit_dict: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Merge explicit dictionary, embedded case.json/material.json units, and dictionary files."""
    merged: Dict[str, Dict[str, Any]] = {}

    for meta_key in ("case_raw_object", "case_metadata", "material_metadata"):
        mobj = manifest.get(meta_key)
        if isinstance(mobj, dict):
            units_map = mobj.get("units") or mobj.get("column_units")
            if isinstance(units_map, dict):
                for col_k, u_val in units_map.items():
                    if isinstance(u_val, str) and u_val.strip():
                        merged[str(col_k)] = {**merged.get(str(col_k), {}), "unit": u_val.strip()}
            dd_obj = mobj.get("data_dictionary") or mobj.get("columns_metadata") or mobj.get("schema")
            if isinstance(dd_obj, dict):
                for col_k, spec in dd_obj.items():
                    if isinstance(spec, dict):
                        entry: Dict[str, Any] = {}
                        if spec.get("unit"):
                            entry["unit"] = str(spec["unit"]).strip()
                        if spec.get("type"):
                            entry["declared_type"] = str(spec["type"]).strip().lower()
                        if isinstance(spec.get("valid_range"), list) and len(spec["valid_range"]) == 2:
                            entry["min"], entry["max"] = spec["valid_range"][0], spec["valid_range"][1]
                        if entry:
                            merged[str(col_k)] = {**merged.get(str(col_k), {}), **entry}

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


# ---------------------------------------------------------------------------
# Safe derived-column & binning engine
# ---------------------------------------------------------------------------

_SAFE_AST_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
_SAFE_AST_UNARYOPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_SAFE_AST_FUNCS = {
    "log": math.log,
    "ln": math.log,
    "log10": math.log10,
    "log1p": math.log1p,
    "sqrt": math.sqrt,
    "abs": abs,
    "exp": math.exp,
}


def _eval_safe_ast(node: ast.AST, env: Dict[str, Optional[float]]) -> Optional[float]:
    if isinstance(node, ast.Expression):
        return _eval_safe_ast(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        v = float(node.value)
        return v if math.isfinite(v) else None
    if isinstance(node, ast.Name):
        val = env.get(node.id)
        return float(val) if (val is not None and is_finite(val)) else None
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_AST_UNARYOPS:
        operand = _eval_safe_ast(node.operand, env)
        if operand is None:
            return None
        res = _SAFE_AST_UNARYOPS[type(node.op)](operand)
        return float(res) if is_finite(res) else None
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_AST_BINOPS:
        left = _eval_safe_ast(node.left, env)
        right = _eval_safe_ast(node.right, env)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Div) and abs(right) <= 1e-18:
            return None
        if isinstance(node.op, ast.Pow) and abs(right) > 12.0:
            return None
        try:
            res = _SAFE_AST_BINOPS[type(node.op)](left, right)
            return float(res) if (isinstance(res, (int, float)) and math.isfinite(float(res))) else None
        except Exception:
            return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_AST_FUNCS and len(node.args) == 1 and not node.keywords:
        arg = _eval_safe_ast(node.args[0], env)
        if arg is None:
            return None
        fn_name = node.func.id
        if fn_name in ("log", "ln", "log10") and arg <= 0.0:
            return None
        if fn_name == "log1p" and arg <= -1.0:
            return None
        if fn_name == "sqrt" and arg < 0.0:
            return None
        if fn_name == "exp" and arg > 60.0:
            return None
        try:
            res = _SAFE_AST_FUNCS[fn_name](arg)
            return float(res) if math.isfinite(float(res)) else None
        except Exception:
            return None
    raise ValueError(f"Unsupported AST construct in derived formula: {type(node).__name__}")


def _normalize_derive_list(raw_derive: Any) -> List[Dict[str, Any]]:
    if isinstance(raw_derive, list):
        return [dict(item) for item in raw_derive if isinstance(item, dict)]
    if isinstance(raw_derive, dict):
        out = []
        for k, v in raw_derive.items():
            if isinstance(v, dict):
                out.append({"name": str(k), **v})
            elif isinstance(v, str):
                out.append({"name": str(k), "expr": v})
        return out
    return []


def apply_derived_columns(
    cleaning: Dict[str, Any],
    derive_specs: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Compute declarative derived/binned columns in place on cleaned_rows & deduplicated_rows."""
    if not derive_specs:
        return []
    cols: List[str] = cleaning["columns"]
    profiles: Dict[str, Dict[str, Any]] = cleaning["profiles"]
    row_sets = [cleaning["cleaned_rows"], cleaning["deduplicated_rows"]]
    audit_log: List[Dict[str, Any]] = []

    for spec in derive_specs:
        name = str(spec.get("name") or spec.get("column") or spec.get("as") or "").strip()
        if not name:
            continue
        op = _snake_key(str(spec.get("op") or spec.get("type") or spec.get("kind") or ""))
        unit = str(spec.get("unit") or "derived (unspecified)")
        edges_raw = spec.get("edges") or spec.get("breaks") or (spec.get("bins") if isinstance(spec.get("bins"), list) else None)
        quantiles_raw = spec.get("quantiles")
        n_bins_int = quantiles_raw if isinstance(quantiles_raw, int) else (spec.get("bins") if isinstance(spec.get("bins"), int) else None)

        # 1. Interval or quantile binning -> categorical column
        if op in ("bin", "bins", "cut", "qcut", "discretize") or edges_raw is not None or quantiles_raw is not None or n_bins_int is not None:
            src_col = resolve_column_fuzzy(cols, spec.get("source") or spec.get("col") or spec.get("column_source") or spec.get("x") or spec.get("input"))
            if not src_col:
                audit_log.append({"name": name, "status": "skipped", "reason": "Source column for binning not found."})
                continue
            src_vals = sorted(
                float(r[src_col])
                for r in cleaning["cleaned_rows"]
                if r.get(src_col) is not None and is_finite(r.get(src_col))
            )
            if len(src_vals) < 2:
                audit_log.append({"name": name, "status": "skipped", "reason": f"Insufficient numeric values in '{src_col}' for binning."})
                continue
            if isinstance(edges_raw, list) and len(edges_raw) >= 2:
                try:
                    raw_floats = [float(e) for e in edges_raw]
                except Exception as exc:
                    audit_log.append({"name": name, "status": "failed", "reason": f"Invalid non-numeric bin edges: {exc}"})
                    continue
                if not all(math.isfinite(v) for v in raw_floats):
                    audit_log.append({"name": name, "status": "failed", "reason": "Non-finite bin edges."})
                    continue
                if any(raw_floats[i] >= raw_floats[i + 1] for i in range(len(raw_floats) - 1)):
                    audit_log.append({"name": name, "status": "failed", "reason": f"Bin edges must be strictly increasing: {raw_floats}"})
                    continue
                edges = raw_floats
            elif isinstance(quantiles_raw, list):
                try:
                    q_probs = [float(q) for q in quantiles_raw]
                except Exception as exc:
                    audit_log.append({"name": name, "status": "failed", "reason": f"Invalid quantiles list: {exc}"})
                    continue
                if len(q_probs) < 2 or not all(math.isfinite(q) and 0.0 <= q <= 1.0 for q in q_probs) or any(q_probs[i] > q_probs[i + 1] for i in range(len(q_probs) - 1)):
                    audit_log.append({"name": name, "status": "failed", "reason": f"Quantile probabilities must be non-decreasing in [0, 1]: {q_probs}"})
                    continue
                raw_q_edges = [quantile(src_vals, q) for q in q_probs]
                dedup_e = [raw_q_edges[0]]
                for e in raw_q_edges[1:]:
                    if e > dedup_e[-1] + 1e-12:
                        dedup_e.append(e)
                edges = dedup_e
            else:
                try:
                    q_cnt = max(2, int(n_bins_int or 3))
                except Exception as exc:
                    audit_log.append({"name": name, "status": "failed", "reason": f"Invalid quantiles parameter (expected integer count or probability list): {exc}"})
                    continue
                edges = [quantile(src_vals, i / q_cnt) for i in range(q_cnt + 1)]
                # Deduplicate identical quantile boundaries safely
                dedup_e = [edges[0]]
                for e in edges[1:]:
                    if e > dedup_e[-1] + 1e-12:
                        dedup_e.append(e)
                edges = dedup_e
            if len(edges) < 2:
                audit_log.append({"name": name, "status": "skipped", "reason": "Degenerate bin edges."})
                continue
            k_bins = len(edges) - 1
            right_closed = bool(spec.get("right", False))
            raw_labels = spec.get("labels")
            if isinstance(raw_labels, list) and len(raw_labels) == k_bins:
                labels = [str(lb) for lb in raw_labels]
            elif right_closed:
                labels = [f"{'[' if i == 0 else '('}{edges[i]:g}, {edges[i+1]:g}]" for i in range(k_bins)]
            else:
                labels = [f"[{edges[i]:g}, {edges[i+1]:g}{']' if i == k_bins - 1 else ')'}" for i in range(k_bins)]

            def _assign_bin(val: Any) -> Optional[str]:
                if val is None or not is_finite(val):
                    return None
                fv = float(val)
                if fv < edges[0] or fv > edges[-1]:
                    return None
                for bi in range(k_bins):
                    lo, hi = edges[bi], edges[bi + 1]
                    if right_closed:
                        ok = (lo <= fv <= hi) if bi == 0 else (lo < fv <= hi)
                    else:
                        ok = (lo <= fv <= hi) if bi == k_bins - 1 else (lo <= fv < hi)
                    if ok:
                        return labels[bi]
                return None

            for rset in row_sets:
                for r in rset:
                    r[name] = _assign_bin(r.get(src_col))
            valid_bins = [r[name] for r in cleaning["cleaned_rows"] if r.get(name) is not None]
            if name not in cols:
                cols.append(name)
            n_tot_b = len(cleaning["cleaned_rows"])
            n_miss_b = n_tot_b - len(valid_bins)
            profiles[name] = {
                "inferred_type": "categorical",
                "declared_type": "categorical",
                "unit": unit,
                "unit_source": "derived_binning",
                "n_total": n_tot_b,
                "n_missing": n_miss_b,
                "n_unique_non_missing": len(set(valid_bins)),
                "derived": True,
                "bin_edges": edges,
                "bin_labels": labels,
            }
            cleaning.setdefault("missing_summary", {})[name] = {
                "n_total": n_tot_b,
                "n_valid": len(valid_bins),
                "n_missing": n_miss_b,
                "missing_pct": round(100.0 * n_miss_b / n_tot_b, 4) if n_tot_b > 0 else 0.0,
                "severity": "none" if n_miss_b == 0 else "derived_partial_na",
                "missing_row_indices_sample": [],
            }
            audit_log.append({"name": name, "kind": "binning", "source": src_col, "edges": edges, "labels": labels, "n_valid": len(valid_bins), "n_missing": n_miss_b, "status": "ok"})
            continue

        # 2. Numeric binary / unary / safe AST expression
        expr_str = spec.get("expr") or spec.get("formula") or spec.get("expression")
        left_col = resolve_column_fuzzy(cols, spec.get("left") or spec.get("numerator") or spec.get("a") or spec.get("col1"))
        right_col = resolve_column_fuzzy(cols, spec.get("right") or spec.get("denominator") or spec.get("b") or spec.get("col2"))
        single_col = resolve_column_fuzzy(cols, spec.get("col") or spec.get("source") or spec.get("x") or spec.get("input"))

        if op == "zscore" and single_col:
            s_vals = [float(r[single_col]) for r in cleaning["cleaned_rows"] if r.get(single_col) is not None and is_finite(r.get(single_col))]
            mu_s = mean(s_vals) if s_vals else 0.0
            sd_s = stdev(s_vals, ddof=1) if len(s_vals) >= 2 else 0.0
            for rset in row_sets:
                for r in rset:
                    v = r.get(single_col)
                    r[name] = ((float(v) - mu_s) / sd_s) if (v is not None and is_finite(v) and sd_s > 1e-18) else None
        elif op == "center" and single_col:
            s_vals = [float(r[single_col]) for r in cleaning["cleaned_rows"] if r.get(single_col) is not None and is_finite(r.get(single_col))]
            mu_s = mean(s_vals) if s_vals else 0.0
            for rset in row_sets:
                for r in rset:
                    v = r.get(single_col)
                    r[name] = (float(v) - mu_s) if (v is not None and is_finite(v)) else None
        elif op in ("ratio", "divide", "div") and left_col and right_col:
            for rset in row_sets:
                for r in rset:
                    a, b = r.get(left_col), r.get(right_col)
                    r[name] = (float(a) / float(b)) if (a is not None and b is not None and is_finite(a) and is_finite(b) and abs(float(b)) > 1e-18) else None
        elif op in ("diff", "difference", "sub", "subtract") and left_col and right_col:
            for rset in row_sets:
                for r in rset:
                    a, b = r.get(left_col), r.get(right_col)
                    r[name] = (float(a) - float(b)) if (a is not None and b is not None and is_finite(a) and is_finite(b)) else None
        elif op in ("sum", "add") and left_col and right_col:
            for rset in row_sets:
                for r in rset:
                    a, b = r.get(left_col), r.get(right_col)
                    r[name] = (float(a) + float(b)) if (a is not None and b is not None and is_finite(a) and is_finite(b)) else None
        elif op in ("product", "mul", "multiply") and left_col and right_col:
            for rset in row_sets:
                for r in rset:
                    a, b = r.get(left_col), r.get(right_col)
                    r[name] = (float(a) * float(b)) if (a is not None and b is not None and is_finite(a) and is_finite(b)) else None
        elif op in ("log", "ln", "log10", "log1p", "sqrt", "abs") and single_col:
            fn = _SAFE_AST_FUNCS[op]
            for rset in row_sets:
                for r in rset:
                    v = r.get(single_col)
                    if v is None or not is_finite(v):
                        r[name] = None
                        continue
                    fv = float(v)
                    if (op in ("log", "ln", "log10") and fv <= 0.0) or (op == "log1p" and fv <= -1.0) or (op == "sqrt" and fv < 0.0):
                        r[name] = None
                    else:
                        r[name] = float(fn(fv))
        elif isinstance(expr_str, str) and expr_str.strip():
            try:
                parsed_ast = ast.parse(expr_str.strip(), mode="eval")
                ast_names = {n.id for n in ast.walk(parsed_ast) if isinstance(n, ast.Name) and n.id not in _SAFE_AST_FUNCS}
                name_to_col = {nm: resolve_column_fuzzy(cols, nm) for nm in ast_names}
                if any(v is None for v in name_to_col.values()):
                    missing_refs = [nm for nm, cv in name_to_col.items() if cv is None]
                    audit_log.append({"name": name, "status": "skipped", "reason": f"Unresolved column(s) in formula: {missing_refs}"})
                    continue
                for rset in row_sets:
                    for r in rset:
                        env = {nm: (float(r[col_real]) if (r.get(col_real) is not None and is_finite(r.get(col_real))) else None) for nm, col_real in name_to_col.items() if col_real}
                        r[name] = _eval_safe_ast(parsed_ast, env)
            except Exception as exc:
                audit_log.append({"name": name, "status": "failed", "reason": f"Formula error: {exc}"})
                continue
        else:
            audit_log.append({"name": name, "status": "skipped", "reason": "Unrecognized or incomplete derive rule."})
            continue

        valid_nums = [float(r[name]) for r in cleaning["cleaned_rows"] if r.get(name) is not None and is_finite(r.get(name))]
        if name not in cols:
            cols.append(name)
        n_tot = len(cleaning["cleaned_rows"])
        n_miss = n_tot - len(valid_nums)
        profiles[name] = {
            "inferred_type": "numeric",
            "declared_type": "numeric",
            "unit": unit,
            "unit_source": "derived_formula",
            "n_total": n_tot,
            "n_missing": n_miss,
            "n_unique_non_missing": len(set(valid_nums)),
            "derived": True,
        }
        cleaning.setdefault("missing_summary", {})[name] = {
            "n_total": n_tot,
            "n_valid": len(valid_nums),
            "n_missing": n_miss,
            "missing_pct": round(100.0 * n_miss / n_tot, 4) if n_tot > 0 else 0.0,
            "severity": "none" if n_miss == 0 else "derived_partial_na",
            "missing_row_indices_sample": [],
        }
        audit_log.append({"name": name, "kind": op or "formula", "unit": unit, "n_valid": len(valid_nums), "n_missing": n_miss, "status": "ok"})

    return audit_log


# ---------------------------------------------------------------------------
# Embedded case.json / material.json / plan.json compiler
# ---------------------------------------------------------------------------


def _first_nonempty(d: Dict[str, Any], keys: Sequence[str]) -> Any:
    for k in keys:
        if k in d and d[k] is not None and d[k] != "":
            return d[k]
    return None


def normalize_manifest_plan_item(
    item: Dict[str, Any],
    index: int,
    columns: Sequence[str],
    default_group_order: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Compile a single manifest/plan operation dict into a canonical analysis spec."""
    raw_type = str(_first_nonempty(item, ("design", "type", "kind", "operation", "analysis_type", "method", "test")) or "").strip()
    norm_type = _snake_key(raw_type)
    raw_method = _first_nonempty(item, ("method", "test", "requested_method", "test_name"))
    req_method = normalize_requested_method(str(raw_method)) if raw_method else normalize_requested_method(raw_type)

    name = str(_first_nonempty(item, ("name", "id", "analysis_id", "label")) or f"planned_analysis_{index}")
    question = _first_nonempty(item, ("question", "prompt", "description", "title"))
    g_order = item.get("group_order") or item.get("levels") or default_group_order

    # Infer design from aliases or structural keys
    if norm_type in _GROUP_DESIGN_ALIASES or (not norm_type and _first_nonempty(item, ("group", "group_col", "by", "factor")) and _first_nonempty(item, ("outcome", "value_col", "target", "y", "metric"))):
        out_col = resolve_column_fuzzy(columns, _first_nonempty(item, ("outcome", "value_col", "target", "y", "metric", "variable", "column")))
        grp_col = resolve_column_fuzzy(columns, _first_nonempty(item, ("group", "group_col", "grouping", "by", "factor", "strata")))
        if out_col and grp_col:
            spec: Dict[str, Any] = {"name": name, "design": "group", "outcome": out_col, "group": grp_col}
            if req_method:
                spec["requested_method"] = req_method
            if isinstance(g_order, list) and g_order:
                spec["group_order"] = [str(x) for x in g_order]
            if question:
                spec["question"] = str(question)
            return spec

    if norm_type in _PAIRED_DESIGN_ALIASES or (not norm_type and (_first_nonempty(item, ("col1", "pre", "before", "baseline")) and _first_nonempty(item, ("col2", "post", "after", "followup")))):
        pair_cols = item.get("columns") or item.get("pair") or item.get("variables")
        if isinstance(pair_cols, list) and len(pair_cols) >= 2:
            c1 = resolve_column_fuzzy(columns, pair_cols[0])
            c2 = resolve_column_fuzzy(columns, pair_cols[1])
        else:
            c1 = resolve_column_fuzzy(columns, _first_nonempty(item, ("col1", "post", "after", "followup", "y", "second")))
            c2 = resolve_column_fuzzy(columns, _first_nonempty(item, ("col2", "pre", "before", "baseline", "x", "first")))
        if c1 and c2:
            spec = {"name": name, "design": "paired", "col1": c1, "col2": c2}
            if req_method:
                spec["requested_method"] = req_method
            if question:
                spec["question"] = str(question)
            return spec

    if norm_type in _OLS_DESIGN_ALIASES or (not norm_type and isinstance(_first_nonempty(item, ("predictors", "features", "covariates")), list)):
        raw_out = _first_nonempty(item, ("outcome", "target", "y", "response", "dependent"))
        out_col = resolve_column_fuzzy(columns, raw_out)
        raw_preds = _first_nonempty(item, ("predictors", "features", "covariates", "x_cols", "independent"))
        preds: List[str] = []
        unresolved_preds: List[str] = []
        if isinstance(raw_preds, list):
            for p in raw_preds:
                tok = str(p).strip()
                if not tok:
                    continue
                rp = resolve_column_fuzzy(columns, tok)
                if rp is None:
                    unresolved_preds.append(tok)
                elif rp != out_col and rp not in preds:
                    preds.append(rp)
        elif isinstance(raw_preds, str):
            for raw_tok in raw_preds.split(","):
                tok = raw_tok.strip()
                if not tok:
                    continue
                rp = resolve_column_fuzzy(columns, tok)
                if rp is None:
                    unresolved_preds.append(tok)
                elif rp != out_col and rp not in preds:
                    preds.append(rp)
        if not out_col or unresolved_preds or not preds:
            missing_cols = ([] if out_col else [str(raw_out or "outcome")]) + unresolved_preds
            return {
                "name": name,
                "design": "blocked_missing_columns",
                "missing_columns": missing_cols,
                "error": f"Required OLS column(s) could not be resolved in dataset: {missing_cols or ['predictors']}",
            }
        spec = {"name": name, "design": "ols", "outcome": out_col, "predictors": preds}
        if question:
            spec["question"] = str(question)
        return spec

    if norm_type in _CORR_DESIGN_ALIASES:
        pair_cols = item.get("columns") or item.get("variables")
        if isinstance(pair_cols, list) and len(pair_cols) >= 2:
            xc = resolve_column_fuzzy(columns, pair_cols[0])
            yc = resolve_column_fuzzy(columns, pair_cols[1])
        else:
            xc = resolve_column_fuzzy(columns, _first_nonempty(item, ("x", "var1", "col1", "left")))
            yc = resolve_column_fuzzy(columns, _first_nonempty(item, ("y", "var2", "col2", "right", "outcome")))
        if xc and yc and xc != yc:
            spec = {"name": name, "design": "corr", "x": xc, "y": yc}
            if req_method:
                spec["requested_method"] = req_method
            if question:
                spec["question"] = str(question)
            return spec

    if norm_type in _CONTINGENCY_DESIGN_ALIASES:
        pair_cols = item.get("columns") or item.get("variables")
        if isinstance(pair_cols, list) and len(pair_cols) >= 2:
            rv = resolve_column_fuzzy(columns, pair_cols[0])
            cv = resolve_column_fuzzy(columns, pair_cols[1])
        else:
            rv = resolve_column_fuzzy(columns, _first_nonempty(item, ("row_var", "x", "row", "var1", "group")))
            cv = resolve_column_fuzzy(columns, _first_nonempty(item, ("col_var", "y", "col", "var2", "outcome")))
        if rv and cv and rv != cv:
            spec = {"name": name, "design": "contingency", "row_var": rv, "col_var": cv}
            if req_method:
                spec["requested_method"] = req_method
            if question:
                spec["question"] = str(question)
            return spec

    return None


def compile_manifest_plan(
    case_obj: Optional[Dict[str, Any]],
    material_obj: Optional[Dict[str, Any]],
    plan_obj: Optional[Dict[str, Any]],
    columns: Sequence[str],
) -> Dict[str, Any]:
    """Extract and compile any embedded analysis_plan, derive rules, and cleaning settings."""
    derive_specs: List[Dict[str, Any]] = []
    raw_items: List[Dict[str, Any]] = []
    plan_source: Optional[str] = None
    group_order: Optional[List[str]] = None
    dedup_policy: Optional[str] = None
    missing_sentinels: List[float] = []

    for src_label, container in (("explicit_plan", plan_obj), ("case.json", case_obj), ("material.json", material_obj)):
        if not isinstance(container, dict):
            continue
        for dk in ("derive", "derived_columns", "feature_engineering"):
            if container.get(dk):
                derive_specs.extend(_normalize_derive_list(container[dk]))
        if isinstance(container.get("group_order"), list) and group_order is None:
            group_order = [str(g) for g in container["group_order"]]
        cleaning_sub = container.get("cleaning") if isinstance(container.get("cleaning"), dict) else {}
        dp = container.get("dedup_policy") or container.get("duplicate_policy") or cleaning_sub.get("dedup_policy") or cleaning_sub.get("duplicate_policy")
        if isinstance(dp, str) and dedup_policy is None:
            dp_low = _snake_key(dp)
            if dp_low in ("drop_exact", "drop", "deduplicate", "remove_exact"):
                dedup_policy = "drop_exact"
            elif dp_low in ("keep_all", "retain", "keep", "flag_and_retain"):
                dedup_policy = "keep_all"
        for sv in (container.get("missing_sentinels") or cleaning_sub.get("missing_sentinels") or []):
            if is_finite(sv):
                missing_sentinels.append(float(sv))

        if not raw_items:
            for pk in _PLAN_CONTAINER_KEYS:
                pval = container.get(pk)
                if isinstance(pval, list) and pval:
                    raw_items = [x for x in pval if isinstance(x, dict)]
                    plan_source = f"{src_label}:{pk}"
                    break
                elif isinstance(pval, dict):
                    for dk in ("derive", "derived_columns"):
                        if pval.get(dk):
                            derive_specs.extend(_normalize_derive_list(pval[dk]))
                    if isinstance(pval.get("group_order"), list) and group_order is None:
                        group_order = [str(g) for g in pval["group_order"]]
                    for sub_k in ("analyses", "questions", "tasks", "operations", "items"):
                        if isinstance(pval.get(sub_k), list) and pval[sub_k]:
                            raw_items = [x for x in pval[sub_k] if isinstance(x, dict)]
                            plan_source = f"{src_label}:{pk}.{sub_k}"
                            break
                    if raw_items:
                        break

    has_requested_plan = len(raw_items) > 0
    compiled_specs: List[Dict[str, Any]] = []
    uncompiled_notes: List[str] = []
    for idx, item in enumerate(raw_items, start=1):
        norm_sp = normalize_manifest_plan_item(item, idx, columns, default_group_order=group_order)
        if norm_sp is not None:
            norm_sp["required"] = True
            norm_sp["spec_source"] = plan_source or "manifest_plan"
            compiled_specs.append(norm_sp)
        else:
            desc_type = _snake_key(str(item.get("type") or item.get("design") or item.get("kind") or ""))
            if desc_type not in ("describe", "descriptive", "descriptives", "summary"):
                err_msg = f"Plan item #{idx} could not be mapped cleanly to dataset columns: {item}"
                uncompiled_notes.append(err_msg)
                item_name = str(_first_nonempty(item, ("name", "id", "analysis_id", "label")) or f"planned_analysis_{idx}")
                compiled_specs.append(
                    {
                        "name": item_name,
                        "design": "blocked_unresolved_plan_item",
                        "error": err_msg,
                        "required": True,
                        "spec_source": plan_source or "manifest_plan",
                    }
                )

    return {
        "has_explicit_plan": has_requested_plan,
        "analysis_mode": "confirmatory" if has_requested_plan else "exploratory",
        "plan_source": plan_source or "auto_exploratory",
        "compiled_analyses": compiled_specs,
        "derive_specs": derive_specs,
        "group_order": group_order,
        "dedup_policy": dedup_policy,
        "missing_sentinels": list(dict.fromkeys(missing_sentinels)),
        "notes": uncompiled_notes,
    }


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
    max_group_outcomes: int = 25,
    max_ols_predictors: int = 16,
    compiled_plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Design a complete statistical battery (or bind an explicit confirmatory manifest plan)."""
    profiles = cleaning["profiles"]
    rows = cleaning["cleaned_rows"]
    mentioned = list(guidance.get("mentioned_columns") or [])
    intents = set(guidance.get("detected_intents") or [])

    # Promote low-cardinality integer class columns (e.g. Wine class 1/2/3) to categorical,
    # never promoting the sole remaining numeric column when a categorical factor already exists.
    promoted_group_cols: List[str] = []
    existing_cat_count = sum(1 for p in profiles.values() if p["inferred_type"] == "categorical" and p["n_unique_non_missing"] >= 2)
    remaining_num_count = sum(1 for p in profiles.values() if p["inferred_type"] == "numeric")
    for col, prof in profiles.items():
        if prof["inferred_type"] == "numeric" and _is_low_cardinality_integer_class(col, rows):
            if remaining_num_count <= 1 and existing_cat_count >= 1:
                continue
            prof["inferred_type"] = "categorical"
            prof["auto_promoted_from_integer_class"] = True
            promoted_group_cols.append(col)
            remaining_num_count -= 1
            existing_cat_count += 1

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

    def _group_score(c: str) -> Tuple[int, int, int]:
        in_task = 1 if c in mentioned else 0
        hint = 1 if any(h in c.lower() for h in _GROUP_NAME_HINTS) else 0
        nu = profiles[c]["n_unique_non_missing"]
        card_ok = 1 if 2 <= nu <= 6 else 0
        return (in_task, hint, card_ok)

    cat_cols_ranked = sorted(cat_cols, key=_group_score, reverse=True)
    primary_group = cat_cols_ranked[0] if cat_cols_ranked else None

    def _target_score(c: str) -> Tuple[int, int, int]:
        in_task = 1 if c in mentioned else 0
        hint = 1 if any(h in c.lower() for h in _TARGET_NAME_HINTS) else 0
        is_last = 1 if (nonconst_num_cols and c == nonconst_num_cols[-1]) else 0
        return (in_task, hint, is_last)

    num_ranked = sorted(nonconst_num_cols, key=_target_score, reverse=True)

    corr_mat_res: Optional[Dict[str, Any]] = None
    if len(nonconst_num_cols) >= 2:
        corr_mat_res = correlation_matrix(rows, nonconst_num_cols, alpha=0.05, max_cols=20)

    # Confirmatory mode when case.json / material.json / plan.json provided explicit operations
    if compiled_plan and compiled_plan.get("has_explicit_plan"):
        return {
            "analysis_mode": "confirmatory",
            "plan_source": compiled_plan.get("plan_source", "explicit_plan"),
            "promoted_integer_group_columns": promoted_group_cols,
            "primary_group": primary_group,
            "ols_target": None,
            "numeric_columns": num_cols,
            "nonconstant_numeric_columns": nonconst_num_cols,
            "categorical_columns": cat_cols_ranked,
            "analyses": list(compiled_plan["compiled_analyses"]),
            "correlation_matrix": corr_mat_res,
            "plan_notes": compiled_plan.get("notes", []),
        }

    default_g_order = (compiled_plan or {}).get("group_order")
    specs: List[Dict[str, Any]] = []

    # 1. Group comparisons across ALL key numeric outcomes (default cap=25 covers all 13 Wine features!)
    if primary_group and nonconst_num_cols:
        ordered_outcomes: List[str] = []
        for c in mentioned:
            if c in nonconst_num_cols and c not in ordered_outcomes:
                ordered_outcomes.append(c)
        for c in nonconst_num_cols:
            if c not in ordered_outcomes:
                ordered_outcomes.append(c)
        for out_c in ordered_outcomes[:max_group_outcomes]:
            sp: Dict[str, Any] = {
                "name": f"group_{out_c}_by_{primary_group}",
                "design": "group",
                "outcome": out_c,
                "group": primary_group,
            }
            if isinstance(default_g_order, list) and default_g_order:
                sp["group_order"] = [str(x) for x in default_g_order]
            specs.append(sp)

    # 2. Paired comparisons if natural pre/post or baseline/followup columns exist
    for c_post, c_pre in _detect_paired_columns(nonconst_num_cols)[:3]:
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
    if corr_mat_res and corr_mat_res.get("status") == "ok" and corr_mat_res.get("top_pairs_by_abs_spearman"):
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
        "analysis_mode": "exploratory",
        "plan_source": "auto_exploratory",
        "promoted_integer_group_columns": promoted_group_cols,
        "primary_group": primary_group,
        "ols_target": ols_target,
        "numeric_columns": num_cols,
        "nonconstant_numeric_columns": nonconst_num_cols,
        "categorical_columns": cat_cols_ranked,
        "analyses": specs,
        "correlation_matrix": corr_mat_res,
        "plan_notes": (compiled_plan or {}).get("notes", []),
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
