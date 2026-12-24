# `sci-data-viz` Reference Guide (Orthogonal Operators & `viz_plan.json`)

## 1. Boundary Between Tool Primitives and Agent Reasoning

`sci-data-viz` separates deterministic computation from scientific interpretation:
- **Scripts provide passive operators**: multi-encoding/SQLite reading, opt-in `cleaning_rules`, statistical calculators, Matplotlib publication layout/CVD/glyph auditing, `<= 1e-4` numerical recomputation, and JSON Schema validation.
- **The Agent makes scientific decisions**: choosing cleaning rules, joining SQLite lookup tables, selecting panel layouts, choosing statistical tests / regression `fit_mode`, and interpreting phenomena (such as group confounding, heteroscedasticity, censoring, or shutdown gaps).

## 2. Multi-Figure + SQLite `JOIN` + Opt-In Cleaning Example

```json
{
  "research_questions": [
    "How do catalyst family and oxide support govern selectivity and yield?",
    "How does selectivity vary with conversion within each catalyst family?"
  ],
  "cleaning_rules": {
    "replace_sentinels_with_null": {"flux_col": [-999]},
    "unify_units": [{"value_column": "conc", "unit_column": "conc_unit", "target_unit": "mg/L"}],
    "drop_exact_duplicates": false
  },
  "figures": [
    {
      "figure_id": "fig1_catalyst_comparison",
      "title": "ZrO2-Supported Catalyst Maximizes Selectivity Above Target Threshold",
      "caption": "Comparison of selectivity across catalysts and supports after SQLite metadata join.",
      "journal_preset": "nature_double",
      "data_source": {
        "sql": "SELECT r.*, m.support, m.loading_wt_pct FROM runs r LEFT JOIN catalyst_meta m USING(catalyst_id)"
      },
      "panels": [
        {"panel_id": "A", "chart_type": "group_comparison", "x": "catalyst_id", "y": "selectivity (%)", "hline": {"value": 75.0, "label": "Target 75%"}},
        {"panel_id": "B", "chart_type": "group_comparison", "x": "support", "y": "yield (g/kg_cat/h)", "stat_test": "welch"}
      ]
    },
    {
      "figure_id": "fig2_kinetic_tradeoff",
      "title": "Within-Catalyst Conversion-Selectivity Slopes Across Reaction Regimes",
      "journal_preset": "nature_single",
      "data_source": {"table": "runs"},
      "panels": [
        {"panel_id": "A", "chart_type": "scatter_regression", "x": "conversion (%)", "y": "selectivity (%)", "hue": "catalyst_id", "fit_mode": "by_group"}
      ]
    }
  ],
  "extra_fields": {},
  "extra_files": {}
}
```

## 3. Operator Reference

- **Strict column resolution**: `x`, `y`, `hue`, `features`, and `filter` match exact names, unique case-insensitive names, or unique unit-stripped `base_name`s. Missing or ambiguous bindings raise `ValueError` immediately.
- **High-cardinality guard**: Color-encoded `hue` accepts at most `7` groups and never collapses experimental groups into `"Other"`. For `>7` categories, filter cohorts, split panels, or use `ranked_dot` / `bar_zero` / `group_comparison`.
- **Per-panel `filter`**: `{"col": "val"}`, `{"col": ["v1", "v2"]}`, `{"col": {"neq": "Ctrl"}}`, or `{"col": {"min": 0, "max": 100}}`. `verify_figure.py` applies the identical filter when verifying `<= 1e-4` numerical fidelity.
- **Contracts**: `build_result.py` validates `result.json` (`allow_nan=False`) recursively against `case.json` `output_contract` (including nested `additionalProperties: false`) and checks `expected_files`.
