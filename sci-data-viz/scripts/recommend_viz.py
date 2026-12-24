#!/usr/bin/env python3
"""Step 2: Data-driven chart recommendation, anti-pattern rejection, encoding & journal preset planner.

Reads a case profile (from inspect_case.py) or direct data file, inspects actual variable types,
cardinality, skewness, sample size, and dimensionality, and produces:
  1. Ranked chart recommendations with explicit visual channel mapping
  2. Explicit rejected chart types with data-specific reasons (anti-pattern defense)
  3. Audited CVD+grayscale-safe color palette + redundant marker/linestyle pairings
  4. Ready-to-run (and customizable) figure_spec.json draft for render_figure.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
REF_DIR = SCRIPT_DIR.parent / "references"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from color_audit import audit_palette  # noqa: E402
from data_io import (  # noqa: E402
    apply_cleaning_rules,
    dumps_strict_json,
    is_missing_token,
    load_tabular,
    profile_table,
    try_parse_float,
)
from stats_engine import correlation_and_ols  # noqa: E402


def _rank_predictors_by_correlation(
    rows: List[Dict[str, Any]],
    candidates: List[str],
    target: str,
) -> List[str]:
    """Rank candidate continuous predictors by |Spearman rho| with target (strongest first)."""
    if not rows or len(candidates) <= 1:
        return list(candidates)
    scored = []
    for idx, col in enumerate(candidates):
        xs, ys = [], []
        for r in rows:
            fx, okx = try_parse_float(r.get(col))
            fy, oky = try_parse_float(r.get(target))
            if okx and oky and fx is not None and fy is not None:
                xs.append(fx)
                ys.append(fy)
        if len(xs) >= 5:
            res = correlation_and_ols(xs, ys)
            rho = abs(float(res.get("spearman_rho", 0.0))) if "spearman_rho" in res else 0.0
        else:
            rho = 0.0
        scored.append((-rho, idx, col))
    scored.sort()
    return [c for _, _, c in scored]


def _rank_features_by_group_eta2(
    rows: List[Dict[str, Any]],
    candidates: List[str],
    group_col: str,
) -> List[str]:
    """Rank continuous features by between-group variance ratio (eta^2) across group_col."""
    if not rows or len(candidates) <= 1 or not group_col:
        return list(candidates)
    scored = []
    for idx, col in enumerate(candidates):
        grouped: Dict[str, List[float]] = {}
        all_vals: List[float] = []
        for r in rows:
            gv = r.get(group_col)
            fv, ok = try_parse_float(r.get(col))
            if not is_missing_token(gv) and ok and fv is not None:
                grouped.setdefault(str(gv).strip(), []).append(fv)
                all_vals.append(fv)
        if len(grouped) >= 2 and len(all_vals) >= 4:
            gm = sum(all_vals) / len(all_vals)
            ss_tot = sum((x - gm) ** 2 for x in all_vals)
            ss_bet = sum(len(vs) * ((sum(vs) / len(vs)) - gm) ** 2 for vs in grouped.values())
            eta2 = ss_bet / ss_tot if ss_tot > 0 else 0.0
        else:
            eta2 = 0.0
        scored.append((-eta2, idx, col))
    scored.sort()
    return [c for _, _, c in scored]


def _load_ref(name: str) -> Dict[str, Any]:
    return json.loads((REF_DIR / name).read_text(encoding="utf-8"))


def _pick_primary_dataset(profile: Dict[str, Any], dataset_index: int = 0, table_name: Optional[str] = None) -> Dict[str, Any]:
    """Select primary dataset metadata + profile from case_profile.json (CSV, SQLite, or multi-sheet Excel)."""
    if table_name:
        for db in profile.get("sqlite_databases", []):
            for t in db.get("tables", []):
                if t["table"] == table_name:
                    return {
                        "path": db["path"],
                        "format": "sqlite",
                        "table": t["table"],
                        "sha256": db["sha256"],
                        "profile": t["profile"],
                    }
        for wb in profile.get("excel_workbooks", []):
            for sh in wb.get("sheets", []):
                if sh["sheet"] == table_name:
                    return {
                        "path": wb["path"],
                        "format": Path(wb["path"]).suffix.lstrip(".").lower() or "xlsx",
                        "table": sh["sheet"],
                        "sha256": wb["sha256"],
                        "profile": sh["profile"],
                    }
        for td in profile.get("tabular_datasets", []):
            if td.get("table") == table_name:
                return {
                    "path": td["path"],
                    "format": td["format"],
                    "table": td.get("table"),
                    "sha256": td["sha256"],
                    "profile": td["profile"],
                }
    tabs = profile.get("tabular_datasets", [])
    if tabs and dataset_index < len(tabs):
        # If dataset_index == 0 and first sheet is a tiny metadata sheet (<5 rows) with larger sibling, prefer largest
        d = tabs[dataset_index]
        if dataset_index == 0 and len(tabs) > 1 and d["profile"]["n_rows"] < 5:
            best = max(tabs, key=lambda item: (item["profile"]["n_rows"], item["profile"]["n_cols"]))
            if best["profile"]["n_rows"] >= 5:
                d = best
        return {
            "path": d["path"],
            "format": d["format"],
            "table": d.get("table"),
            "sha256": d["sha256"],
            "profile": d["profile"],
        }
    dbs = profile.get("sqlite_databases", [])
    if dbs:
        db = dbs[0]
        t = max(db["tables"], key=lambda item: item["row_count"]) if db.get("tables") else db["tables"][0]
        return {
            "path": db["path"],
            "format": "sqlite",
            "table": t["table"],
            "sha256": db["sha256"],
            "profile": t["profile"],
        }
    raise ValueError("No tabular datasets or SQLite tables found in case profile.")


def _col_meta(prof: Dict[str, Any], col_name: str) -> Dict[str, Any]:
    for c in prof.get("columns", []):
        if c["name"] == col_name:
            return c
    return {"name": col_name, "base_name": col_name, "detected_unit": None, "inferred_type": "unknown"}


def recommend_for_profile(
    ds: Dict[str, Any],
    *,
    goal: str = "auto",
    x_col: Optional[str] = None,
    y_col: Optional[str] = None,
    hue_col: Optional[str] = None,
    journal: str = "auto",
    language: str = "en",
    figure_id: str = "fig1_main",
    rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    matrix = _load_ref("chart_decision_matrix.json")
    journal_specs = _load_ref("journal_specs.json")["presets"]
    palettes = _load_ref("palettes.json")

    prof = ds["profile"]
    n_rows = prof["n_rows"]
    num_cols = list(prof["numeric_columns"])
    cat_cols = list(prof["categorical_columns"])
    dt_cols = list(prof["datetime_columns"])

    # Optionally load rows lazily to rank features by real data signal (correlation / eta^2)
    sample_rows = rows
    if sample_rows is None and ds.get("path") and Path(ds["path"]).exists():
        try:
            loaded_tmp = load_tabular(ds["path"], fmt=ds.get("format"), table=ds.get("table"))
            sample_rows = loaded_tmp.get("rows") or []
        except Exception:
            sample_rows = []

    max_hues = int(matrix.get("encoding_guardrails", {}).get("max_categorical_hues", 7))
    guardrail_actions: List[Dict[str, Any]] = []

    # Auto-detect adjacent mixed-unit pairs and prepare exact Decimal SI unit unification
    unit_pairs = list(prof.get("adjacent_unit_pairs") or [])
    auto_unify_units: List[Dict[str, Any]] = []
    unified_unit_map: Dict[str, str] = {}
    for up in unit_pairs:
        auto_unify_units.append(
            {
                "value_column": up["value_column"],
                "unit_column": up["unit_column"],
                "target_unit": up["suggested_target_unit"],
            }
        )
        unified_unit_map[up["value_column"]] = up["suggested_target_unit"]
    if auto_unify_units:
        guardrail_actions.append(
            {
                "rule": "auto_unify_mixed_si_units",
                "rules": auto_unify_units,
                "reason": "Automatically enabled exact Decimal SI unit unification for adjacent value+unit column pairs so statistics and plots use a single consistent unit.",
            }
        )
        if sample_rows:
            sample_cols = [c["name"] for c in prof.get("columns", [])]
            sample_rows = apply_cleaning_rules(sample_cols, sample_rows, {"unify_units": auto_unify_units})["rows"]

    def _effective_unit(col_name: str) -> Optional[str]:
        if col_name in unified_unit_map:
            return unified_unit_map[col_name]
        return _col_meta(prof, col_name).get("detected_unit")

    # Filter out obvious ID-like columns, >50% high-missing columns, and zero-variance constant columns
    id_col_set = set(prof.get("id_columns") or [])
    high_missing_set = set(prof.get("high_missing_columns") or [])
    skipped_constant_cols: List[str] = []
    skipped_high_missing_cols: List[str] = []
    feature_num_cols: List[str] = []
    for c in num_cols:
        cm = _col_meta(prof, c)
        if c in id_col_set or c.lower() in ("id", "row_id", "index", "sample_id", "record_id"):
            continue
        if c in high_missing_set or cm.get("high_missing_blocked"):
            skipped_high_missing_cols.append(c)
            continue
        if cm.get("is_constant") or cm.get("sd") == 0 or cm.get("n_distinct", 2) <= 1:
            skipped_constant_cols.append(c)
            continue
        feature_num_cols.append(c)
    if skipped_constant_cols:
        guardrail_actions.append(
            {
                "rule": "zero_variance_columns_skipped",
                "columns": skipped_constant_cols,
                "reason": "Skipped constant (zero-variance) numeric column(s) from automatic x/y selection.",
            }
        )
    if skipped_high_missing_cols:
        guardrail_actions.append(
            {
                "rule": "high_missing_columns_skipped",
                "columns": skipped_high_missing_cols,
                "reason": "Excluded >50% missing column(s) from automatic inferential plotting without imputing.",
            }
        )
    if not feature_num_cols:
        feature_num_cols = [c for c in num_cols if c not in skipped_constant_cols] or list(num_cols)

    # Determine grouping column strictly respecting max_categorical_hues (<= 7)
    group_candidates: List[str] = []
    high_card_cats: List[Dict[str, Any]] = []
    for c in cat_cols:
        cm = _col_meta(prof, c)
        nd = int(cm.get("n_distinct", 0))
        if 2 <= nd <= max_hues:
            group_candidates.append(c)
        elif nd > max_hues:
            high_card_cats.append({"column": c, "n_distinct": nd})

    chosen_hue: Optional[str] = None
    explicit_high_card_hue = False
    if hue_col and hue_col in [c["name"] for c in prof["columns"]]:
        h_nd = int(_col_meta(prof, hue_col).get("n_distinct", 0))
        chosen_hue = hue_col
        if h_nd > max_hues:
            # Never silently drop an explicitly task-specified grouping column; adapt visual encoding safely!
            explicit_high_card_hue = True
            guardrail_actions.append(
                {
                    "rule": "high_cardinality_hue_adapted",
                    "column": hue_col,
                    "n_distinct": h_nd,
                    "max_categorical_hues": max_hues,
                    "reason": f"Preserved task-requested grouping column '{hue_col}' ({h_nd} categories > {max_hues} hue limit) by adapting encoding (single-color position encoding on group_comparison / Top-6 + Other with CVD-safe palette & redundant markers on scatter/PCA).",
                }
            )
    elif group_candidates:
        chosen_hue = group_candidates[0]
    elif high_card_cats:
        guardrail_actions.append(
            {
                "rule": "high_cardinality_hue_dropped",
                "columns": high_card_cats,
                "max_categorical_hues": max_hues,
                "reason": f"Excluded unrequested high-cardinality categorical column(s) (> {max_hues} categories) from scatter hue encoding to guarantee CVD/grayscale legibility; paired with horizontal ranked_dot summary where appropriate.",
            }
        )

    # Build explicit opt-in cleaning suggestions when sentinels or mixed types were detected
    cleaning_suggestions: List[Dict[str, Any]] = []
    for anom in prof.get("anomalies", []):
        atype = anom.get("type")
        if atype == "potential_numeric_sentinel":
            cleaning_suggestions.append(
                {
                    "column": anom.get("column"),
                    "issue": "potential_numeric_sentinel",
                    "detected_values": anom.get("values"),
                    "suggested_rule_snippet": {
                        "replace_sentinels_with_null": {anom.get("column"): anom.get("values")}
                    },
                    "note": "Verify against data dictionary before enabling replace_sentinels_with_null in figure_spec.json.",
                }
            )
        elif atype == "mixed_types_or_coercion":
            cleaning_suggestions.append(
                {
                    "column": anom.get("column"),
                    "issue": "mixed_types_or_coercion",
                    "sample_tokens": anom.get("sample_tokens"),
                    "suggested_rule_snippet": {
                        "coerce_numeric_cols": [anom.get("column")]
                    },
                    "note": "Enable coerce_numeric_cols to log and convert non-numeric tokens to null transparently.",
                }
            )

    # Infer analytical archetype when goal == "auto"
    inferred_goal = goal
    if goal == "auto":
        if dt_cols and feature_num_cols:
            inferred_goal = "trend"
        elif chosen_hue and len(feature_num_cols) >= 4:
            inferred_goal = "multivariate_grouped"
        elif chosen_hue and len(feature_num_cols) >= 1:
            inferred_goal = "comparison"
        elif len(feature_num_cols) >= 4:
            inferred_goal = "multivariate_regression"
        elif len(feature_num_cols) >= 2:
            inferred_goal = "correlation_or_regression"
        elif len(feature_num_cols) == 1:
            inferred_goal = "distribution"
        else:
            inferred_goal = "ranking_or_composition"

    recommendations: List[Dict[str, Any]] = []
    rejections: List[Dict[str, Any]] = []
    panels: List[Dict[str, Any]] = []

    def _rule_by_id(rid: str) -> Dict[str, Any]:
        for r in matrix["decision_rules"]:
            if r["id"] == rid:
                return r
        return {}

    def _axis_scale_hint(col: str) -> str:
        cm = _col_meta(prof, col)
        if (
            cm.get("orders_of_magnitude_positive", 0.0) >= 2.0
            and not cm.get("has_negative", False)
            and not cm.get("has_zero", False)
            and abs(cm.get("skewness", 0.0)) >= 1.0
        ):
            return "log"
        return "linear"

    # Determine palette & redundant channels (cap at 7 to guarantee CVD/grayscale audit pass)
    n_groups = _col_meta(prof, chosen_hue).get("n_distinct", 1) if chosen_hue else 1
    eff_groups = min(n_groups, 7)
    if eff_groups <= 3:
        pal_key = "high_contrast_3"
    else:
        pal_key = "okabe_ito"
    active_colors = palettes["categorical"][pal_key]["colors"][: max(1, eff_groups)]
    active_markers = palettes["redundant_channels"]["markers"][: max(1, eff_groups)]
    active_linestyles = palettes["redundant_channels"]["linestyles"][: max(1, eff_groups)]
    pal_audit = audit_palette(active_colors, markers=active_markers, linestyles=active_linestyles)

    # Build panels & rationale per inferred goal
    if inferred_goal == "trend":
        rule = _rule_by_id("time_series_or_ordered_trend")
        tx = x_col or dt_cols[0]
        ty = y_col or feature_num_cols[0]
        recommendations.append({"goal": "trend", "rule_id": rule["id"], "recommended": rule["recommended"]})
        rejections.extend(rule["rejected"])
        panels.append(
            {
                "panel_id": "A",
                "chart_type": "time_series",
                "x": tx,
                "y": ty,
                "hue": chosen_hue,
                "x_label": _col_meta(prof, tx)["base_name"],
                "x_unit": _effective_unit(tx),
                "y_label": _col_meta(prof, ty)["base_name"],
                "y_unit": _effective_unit(ty),
                "y_scale": _axis_scale_hint(ty),
                "gap_break": True,
                "palette": pal_key,
            }
        )
        if chosen_hue:
            panels.append(
                {
                    "panel_id": "B",
                    "chart_type": "group_comparison",
                    "x": chosen_hue,
                    "y": ty,
                    "x_label": _col_meta(prof, chosen_hue)["base_name"],
                    "y_label": _col_meta(prof, ty)["base_name"],
                    "y_unit": _effective_unit(ty),
                    "y_scale": _axis_scale_hint(ty),
                    "error_bar_type": "auto",
                    "show_significance": True,
                    "palette": pal_key,
                }
            )
        elif len(feature_num_cols) >= 2:
            panels.append(
                {
                    "panel_id": "B",
                    "chart_type": "distribution",
                    "variant": "hist_kde_rug",
                    "x": ty,
                    "hue": chosen_hue,
                    "x_label": _col_meta(prof, ty)["base_name"],
                    "x_unit": _effective_unit(ty),
                    "palette": pal_key,
                }
            )

    elif inferred_goal == "multivariate_grouped":
        # Ideal for Iris(4 features, 3 classes) or Wine(13 features, 3 classes) or general grouped multi-feature data
        r_grp = _rule_by_id("group_comparison_continuous")
        r_mv = _rule_by_id("multivariate_correlation_structure")
        recommendations.extend(
            [
                {"goal": "group_comparison", "rule_id": r_grp["id"], "recommended": r_grp["recommended"]},
                {"goal": "multivariate_structure", "rule_id": r_mv["id"], "recommended": r_mv["recommended"]},
            ]
        )
        rejections.extend(r_grp["rejected"])
        rejections.extend(r_mv["rejected"])

        ranked_feats = _rank_features_by_group_eta2(sample_rows or [], feature_num_cols, chosen_hue) if chosen_hue else list(feature_num_cols)
        primary_y = y_col or ranked_feats[0]
        # Panel A: PCA biplot (shows all features jointly with group separation + top loadings)
        panels.append(
            {
                "panel_id": "A",
                "chart_type": "pca_biplot",
                "features": feature_num_cols,
                "hue": chosen_hue,
                "top_loadings": min(6, len(feature_num_cols)),
                "palette": pal_key,
            }
        )
        # Panel B: Group comparison on top discriminating feature with raw points, IQR/CI, n, and Holm-adjusted significance
        panels.append(
            {
                "panel_id": "B",
                "chart_type": "group_comparison",
                "x": chosen_hue,
                "y": primary_y,
                "x_label": _col_meta(prof, chosen_hue)["base_name"],
                "y_label": _col_meta(prof, primary_y)["base_name"],
                "y_unit": _effective_unit(primary_y),
                "y_scale": _axis_scale_hint(primary_y),
                "error_bar_type": "auto",
                "show_significance": True,
                "palette": pal_key,
            }
        )
        # Panel C: Standardized multi-feature group profile OR top-2 discriminating features scatter
        if len(feature_num_cols) >= 6:
            panels.append(
                {
                    "panel_id": "C",
                    "chart_type": "profile_standardized",
                    "features": feature_num_cols[:13],
                    "hue": chosen_hue,
                    "palette": pal_key,
                }
            )
            panels.append(
                {
                    "panel_id": "D",
                    "chart_type": "correlation_heatmap",
                    "features": feature_num_cols[:13],
                    "method": "spearman",
                    "cmap": "RdBu_r",
                }
            )
        else:
            second_y = next((c for c in ranked_feats if c != primary_y), feature_num_cols[1] if len(feature_num_cols) > 1 else primary_y)
            panels.append(
                {
                    "panel_id": "C",
                    "chart_type": "scatter_regression",
                    "x": primary_y,
                    "y": second_y,
                    "hue": chosen_hue,
                    "x_label": _col_meta(prof, primary_y)["base_name"],
                    "x_unit": _effective_unit(primary_y),
                    "y_label": _col_meta(prof, second_y)["base_name"],
                    "y_unit": _effective_unit(second_y),
                    "palette": pal_key,
                }
            )
            panels.append(
                {
                    "panel_id": "D",
                    "chart_type": "correlation_heatmap",
                    "features": feature_num_cols,
                    "method": "pearson",
                    "cmap": "RdBu_r",
                }
            )

    elif inferred_goal == "multivariate_regression":
        # Ideal for continuous multivariate regression datasets (e.g., Concrete compressive strength, n=1030, 9 numeric cols)
        r_rel = _rule_by_id("continuous_relationship_regression")
        r_mv = _rule_by_id("multivariate_correlation_structure")
        r_dist = _rule_by_id("single_variable_distribution")
        recommendations.extend(
            [
                {"goal": "correlation_or_regression", "rule_id": r_rel["id"], "recommended": r_rel["recommended"]},
                {"goal": "multivariate_correlation", "rule_id": r_mv["id"], "recommended": r_mv["recommended"]},
                {"goal": "distribution", "rule_id": r_dist["id"], "recommended": r_dist["recommended"]},
            ]
        )
        rejections.extend(r_rel["rejected"])
        rejections.extend(r_mv["rejected"])

        target_y = y_col or feature_num_cols[-1]
        cand_preds = [c for c in feature_num_cols if c != target_y]
        ranked_preds = _rank_predictors_by_correlation(sample_rows or [], cand_preds, target_y)
        predictor_x = x_col if (x_col and x_col != target_y) else (ranked_preds[0] if ranked_preds else feature_num_cols[0])

        panels.append(
            {
                "panel_id": "A",
                "chart_type": "correlation_heatmap",
                "features": feature_num_cols[:12],
                "method": "spearman",
                "cmap": "RdBu_r",
            }
        )
        panels.append(
            {
                "panel_id": "B",
                "chart_type": "scatter_regression",
                "variant": "hexbin_or_alpha_binned" if n_rows > 500 else "scatter_ols_ci",
                "x": predictor_x,
                "y": target_y,
                "x_label": _col_meta(prof, predictor_x)["base_name"],
                "x_unit": _effective_unit(predictor_x),
                "y_label": _col_meta(prof, target_y)["base_name"],
                "y_unit": _effective_unit(target_y),
                "x_scale": _axis_scale_hint(predictor_x),
                "y_scale": _axis_scale_hint(target_y),
                "palette": pal_key,
            }
        )
        panels.append(
            {
                "panel_id": "C",
                "chart_type": "distribution",
                "variant": "hist_kde_rug",
                "x": target_y,
                "x_label": _col_meta(prof, target_y)["base_name"],
                "x_unit": _effective_unit(target_y),
                "palette": pal_key,
            }
        )
        # Panel D: Second strongest correlated predictor relationship
        other_predictors = [c for c in ranked_preds if c not in (target_y, predictor_x)]
        if other_predictors:
            pred2 = other_predictors[0]
            panels.append(
                {
                    "panel_id": "D",
                    "chart_type": "scatter_regression",
                    "variant": "hexbin_or_alpha_binned" if n_rows > 500 else "scatter_ols_ci",
                    "x": pred2,
                    "y": target_y,
                    "x_label": _col_meta(prof, pred2)["base_name"],
                    "x_unit": _effective_unit(pred2),
                    "y_label": _col_meta(prof, target_y)["base_name"],
                    "y_unit": _effective_unit(target_y),
                    "x_scale": _axis_scale_hint(pred2),
                    "y_scale": _axis_scale_hint(target_y),
                    "palette": pal_key,
                }
            )

    elif inferred_goal == "comparison":
        rule = _rule_by_id("group_comparison_continuous")
        gx = x_col or chosen_hue or cat_cols[0]
        gy = y_col or feature_num_cols[0]
        gx_nd = int(_col_meta(prof, gx).get("n_distinct", 0))
        if gx_nd > max_hues:
            guardrail_actions.append(
                {
                    "rule": "high_cardinality_group_single_color",
                    "column": gx,
                    "n_distinct": gx_nd,
                    "max_categorical_hues": max_hues,
                    "reason": f"x column '{gx}' has {gx_nd} categories (> {max_hues} hue threshold); group_comparison uses single-color position encoding (#0072B2) to preserve all categories without CVD/grayscale palette wrap-around.",
                }
            )
        recommendations.append({"goal": "comparison", "rule_id": rule["id"], "recommended": rule["recommended"]})
        rejections.extend(rule["rejected"])
        if gx_nd > max_hues:
            panels.append(
                {
                    "panel_id": "A",
                    "chart_type": "ranked_dot",
                    "x": gx,
                    "y": gy,
                    "x_label": _col_meta(prof, gx)["base_name"],
                    "y_label": _col_meta(prof, gy)["base_name"],
                    "y_unit": _effective_unit(gy),
                    "include_zero_baseline": True,
                    "top_k": min(15, gx_nd),
                    "palette": pal_key,
                }
            )
        else:
            panels.append(
                {
                    "panel_id": "A",
                    "chart_type": "group_comparison",
                    "x": gx,
                    "y": gy,
                    "x_label": _col_meta(prof, gx)["base_name"],
                    "y_label": _col_meta(prof, gy)["base_name"],
                    "y_unit": _effective_unit(gy),
                    "y_scale": _axis_scale_hint(gy),
                    "error_bar_type": "auto",
                    "show_significance": True,
                    "palette": pal_key,
                }
            )
        panels.append(
            {
                "panel_id": "B",
                "chart_type": "distribution",
                "variant": "ecdf",
                "x": gy,
                "hue": gx if gx_nd <= max_hues else None,
                "x_label": _col_meta(prof, gy)["base_name"],
                "x_unit": _effective_unit(gy),
                "palette": pal_key,
            }
        )

    elif inferred_goal == "correlation_or_regression":
        rule = _rule_by_id("continuous_relationship_regression")
        rx = x_col or feature_num_cols[0]
        ry = y_col or (next((c for c in feature_num_cols if c != rx), feature_num_cols[1]))
        recommendations.append({"goal": "correlation_or_regression", "rule_id": rule["id"], "recommended": rule["recommended"]})
        rejections.extend(rule["rejected"])
        panels.append(
            {
                "panel_id": "A",
                "chart_type": "scatter_regression",
                "variant": "hexbin_or_alpha_binned" if n_rows > 500 else "scatter_ols_ci",
                "x": rx,
                "y": ry,
                "hue": chosen_hue,
                "x_label": _col_meta(prof, rx)["base_name"],
                "x_unit": _effective_unit(rx),
                "y_label": _col_meta(prof, ry)["base_name"],
                "y_unit": _effective_unit(ry),
                "x_scale": _axis_scale_hint(rx),
                "y_scale": _axis_scale_hint(ry),
                "palette": pal_key,
            }
        )
        # If an unrequested high-cardinality category was excluded from scatter hue, summarize it cleanly in Panel B!
        if not chosen_hue and high_card_cats:
            hc_col = high_card_cats[0]["column"]
            hc_nd = int(high_card_cats[0].get("n_distinct", 12))
            panels.append(
                {
                    "panel_id": "B",
                    "chart_type": "ranked_dot",
                    "x": hc_col,
                    "y": ry,
                    "x_label": _col_meta(prof, hc_col)["base_name"],
                    "y_label": _col_meta(prof, ry)["base_name"],
                    "y_unit": _effective_unit(ry),
                    "include_zero_baseline": True,
                    "top_k": min(15, max(12, hc_nd)),
                    "palette": pal_key,
                }
            )
            extra_nums = [c for c in feature_num_cols if c not in (rx, ry)]
            if extra_nums:
                ez = extra_nums[0]
                panels.append(
                    {
                        "panel_id": "C",
                        "chart_type": "scatter_regression",
                        "variant": "scatter_ols_ci",
                        "x": rx,
                        "y": ez,
                        "x_label": _col_meta(prof, rx)["base_name"],
                        "x_unit": _effective_unit(rx),
                        "y_label": _col_meta(prof, ez)["base_name"],
                        "y_unit": _effective_unit(ez),
                        "x_scale": _axis_scale_hint(rx),
                        "y_scale": _axis_scale_hint(ez),
                        "palette": pal_key,
                    }
                )

    elif inferred_goal == "distribution":
        rule = _rule_by_id("single_variable_distribution")
        dx = x_col or feature_num_cols[0]
        recommendations.append({"goal": "distribution", "rule_id": rule["id"], "recommended": rule["recommended"]})
        rejections.extend(rule["rejected"])
        panels.append(
            {
                "panel_id": "A",
                "chart_type": "distribution",
                "variant": "hist_kde_rug",
                "x": dx,
                "x_label": _col_meta(prof, dx)["base_name"],
                "x_unit": _effective_unit(dx),
                "palette": pal_key,
            }
        )
    else:
        rule = _rule_by_id("ranked_categorical_or_composition")
        cx = x_col or (cat_cols[0] if cat_cols else prof["columns"][0]["name"])
        recommendations.append({"goal": "ranking_or_composition", "rule_id": rule["id"], "recommended": rule["recommended"]})
        rejections.extend(rule["rejected"])
        panels.append(
            {
                "panel_id": "A",
                "chart_type": "ranked_dot",
                "x": cx,
                "y": y_col,
                "x_label": _col_meta(prof, cx)["base_name"],
                "include_zero_baseline": True,
                "top_k": 10,
                "palette": pal_key,
            }
        )

    # Deduplicate rejection list by chart_type (keep concise for clean result.json)
    seen_rej = set()
    unique_rejections = []
    for item in rejections:
        ct = item.get("chart_type")
        if ct and ct not in seen_rej:
            seen_rej.add(ct)
            unique_rejections.append(
                {
                    "chart_type": ct,
                    "reason": item.get("reason", ""),
                    "use_instead": item.get("use_instead") or item.get("alternative", ""),
                }
            )

    # Choose layout and journal preset
    n_panels = len(panels)
    if journal == "auto":
        journal_preset = "nature_single" if n_panels == 1 else "nature_double"
    else:
        journal_preset = journal if journal in journal_specs else "nature_double"

    j_spec = journal_specs[journal_preset]
    if n_panels == 1:
        nrows, ncols = 1, 1
        height_mm = j_spec["default_height_mm"]
    elif n_panels == 2:
        nrows, ncols = 1, 2
        height_mm = round(j_spec["width_mm"] * 0.48, 1)
    elif n_panels == 3:
        nrows, ncols = 1, 3
        height_mm = round(j_spec["width_mm"] * 0.40, 1)
    else:
        nrows, ncols = 2, 2
        height_mm = round(j_spec["width_mm"] * 0.85, 1)

    default_cleaning_rules: Dict[str, Any] = {
        "drop_exact_duplicates": False,
        "drop_missing_cols": [],
    }
    if auto_unify_units:
        default_cleaning_rules["unify_units"] = auto_unify_units

    figure_spec = {
        "figure_id": figure_id,
        "title": (
            f"科研数据分析（{Path(ds['path']).stem}）"
            if language == "zh"
            else f"Scientific Data Analysis ({Path(ds['path']).stem})"
        ),
        "language": language,
        "journal_preset": journal_preset,
        "width_mm": j_spec["width_mm"],
        "height_mm": min(height_mm, j_spec["max_height_mm"]),
        "dpi": j_spec["dpi"],
        "data_source": {
            "path": ds["path"],
            "format": ds["format"],
            "table": ds.get("table"),
            "sql": None,
            "cleaning_rules": default_cleaning_rules,
        },
        "layout": {
            "nrows": nrows,
            "ncols": ncols,
            "panel_labels": [p["panel_id"] for p in panels],
        },
        "panels": panels,
        "caption_context": {
            "research_question": (
                f"对 {Path(ds['path']).name} 的定量分析与可视化（分析目标：{inferred_goal}）。"
                if language == "zh"
                else f"Quantitative analysis of {Path(ds['path']).name} ({inferred_goal})."
            ),
            "source_attribution": Path(ds["path"]).name + (f" [table: {ds['table']}]" if ds.get("table") else ""),
            "cleaning_summary": (
                "保留全部原始观测记录，未静默删除重复或异常值；已显式审计缺失值、单位换算、重复记录与离群点。"
                if language == "zh"
                else "Raw observations preserved without silent deletion; missingness, SI unit unification, duplicates, and outliers explicitly audited."
            ),
        },
    }

    return {
        "schema_version": "2.0.0",
        "inferred_goal": inferred_goal,
        "dataset_summary": {
            "path": ds["path"],
            "format": ds["format"],
            "table": ds.get("table"),
            "n_rows": n_rows,
            "numeric_columns": num_cols,
            "skipped_constant_columns": skipped_constant_cols,
            "skipped_high_missing_columns": skipped_high_missing_cols,
            "categorical_columns": cat_cols,
            "datetime_columns": dt_cols,
            "exact_duplicates": prof["exact_duplicate_rows"],
            "anomalies_count": len(prof["anomalies"]),
        },
        "encoding_guardrails_applied": guardrail_actions,
        "cleaning_suggestions": cleaning_suggestions,
        "recommendations": recommendations,
        "rejected_antipatterns": unique_rejections,
        "journal_spec": {"preset": journal_preset, **j_spec},
        "palette_plan": {
            "palette_key": pal_key,
            "active_colors": active_colors,
            "redundant_markers": active_markers,
            "redundant_linestyles": active_linestyles,
            "accessibility_audit": pal_audit,
        },
        "figure_spec_draft": figure_spec,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Recommend chart types, reject anti-patterns, and draft figure_spec.json.")
    parser.add_argument("--profile", default=None, help="Path to case_profile.json from inspect_case.py")
    parser.add_argument("--data", default=None, help="Direct path to CSV/TSV/JSON/SQLite data file (alternative to --profile)")
    parser.add_argument("--table", default=None, help="Optional SQLite table name")
    parser.add_argument("--dataset-index", type=int, default=0, help="Tabular dataset index in case_profile.json")
    parser.add_argument("--goal", default="auto", help="Analysis goal: auto|comparison|correlation_or_regression|distribution|trend|multivariate_grouped|multivariate_regression|ranking_or_composition")
    parser.add_argument("--x", default=None, help="Optional x column override")
    parser.add_argument("--y", default=None, help="Optional y column override")
    parser.add_argument("--hue", default=None, help="Optional hue/group column override")
    parser.add_argument("--journal", default="auto", help="Journal preset (auto|nature_single|nature_double|science_single|science_double|ieee_double|acs_single|report_wide)")
    parser.add_argument("--language", default=None, help="Language override: zh or en")
    parser.add_argument("--figure-id", default="fig1_main", help="Figure identifier")
    parser.add_argument("--out", default="/app/work/viz_plan.json", help="Output viz plan JSON path")
    parser.add_argument("--spec-out", default="/app/work/figure_spec.json", help="Output ready-to-render figure_spec JSON path")
    args = parser.parse_args()

    if args.profile:
        prof_obj = json.loads(Path(args.profile).read_text(encoding="utf-8"))
        ds = _pick_primary_dataset(prof_obj, dataset_index=args.dataset_index, table_name=args.table)
        lang = args.language or prof_obj.get("detected_language", "en")
    elif args.data:
        loaded = load_tabular(args.data, table=args.table)
        ds = {
            "path": loaded["path"],
            "format": loaded["format"],
            "table": loaded.get("table"),
            "sha256": loaded["sha256"],
            "profile": profile_table(loaded["columns"], loaded["rows"]),
        }
        lang = args.language or "en"
    else:
        parser.error("Provide either --profile or --data.")

    plan = recommend_for_profile(
        ds,
        goal=args.goal,
        x_col=args.x,
        y_col=args.y,
        hue_col=args.hue,
        journal=args.journal,
        language=lang,
        figure_id=args.figure_id,
    )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(dumps_strict_json(plan), encoding="utf-8")

    spec_path = Path(args.spec_out)
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(dumps_strict_json(plan["figure_spec_draft"]), encoding="utf-8")

    print(
        dumps_strict_json(
            {
                "inferred_goal": plan["inferred_goal"],
                "journal_preset": plan["journal_spec"]["preset"],
                "n_panels": len(plan["figure_spec_draft"]["panels"]),
                "panels": [
                    {"panel_id": p["panel_id"], "chart_type": p["chart_type"], "x": p.get("x"), "y": p.get("y"), "hue": p.get("hue")}
                    for p in plan["figure_spec_draft"]["panels"]
                ],
                "rejected_antipatterns": [r["chart_type"] for r in plan["rejected_antipatterns"]],
                "palette_audit_status": plan["palette_plan"]["accessibility_audit"]["status"],
                "viz_plan_path": str(out_path),
                "figure_spec_path": str(spec_path),
            }
        )
    )


if __name__ == "__main__":
    main()
