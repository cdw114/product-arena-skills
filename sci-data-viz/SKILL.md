---
name: sci-data-viz
description: Verifiable scientific data visualization Skill for tabular (CSV/TSV/JSON/Excel) and SQLite datasets. Provides clean orthogonal primitives—multi-encoding/SQLite/contract probe, opt-in cleaning (Decimal SI unit conversion, sentinel replacement, cohort filtering), standard statistical operators (ANOVA/Welch/Kruskal + Holm, linear & log10-x OLS, stratified per-group OLS, PCA, Mann-Kendall), CVD-safe publication Matplotlib rendering (>=300 DPI PNG + Type 42 PDF + SVG), <=1e-4 numerical fidelity verification, and recursive JSON Schema validation.
---

# Scientific Data Visualization (`sci-data-viz` v3.2)

Produce **case-tailored, publication-grade, independently verifiable scientific figures** and contract-compliant `result.json` in **3 steps (`probe` → author `viz_plan.json` → `render` & `--verify`, target: 5–10 tool calls)**. Scripts provide **pure, passive operators only**—no canned plot templates and no silent data mutation: **you** inspect `probe` + `task.md`, decide cleaning/joins/models/encodings, and interpret the resulting statistics.

- **Paths**: Use env vars `"${SKILL_DIR:-/skills/weekly-skill}"`, `"${INPUT_DIR:-/input}"`, `"${OUTPUT_DIR:-/app/output}"`, `"${WORK_DIR:-/app/work}"`. Run `python3 -B` (fallback `python -B`).

## Hard Efficiency & Integrity Rules

1. **NEVER read, `grep`, `sed`, or `cat` `$SKILL_DIR/scripts/*.py`, `README.md`, `SUBMISSION.md`, `references/*`, or `examples/*`**. Every `viz_plan.json` key (including per-figure `data_source`, `cleaning_rules`, `filter`, `hline`/`vline`, `fit_mode`, and `extra_fields`) is documented completely below.
2. **NEVER call `read_text_file` on `.png`/`.pdf`, NEVER pipe `probe` or `render` through `head`/`tail`**, and avoid redundant pre-render `pandas`/`scipy` scripts: `render` prints compact single-line JSON containing full `panel_metrics` (ANOVA + Welch + Kruskal + Levene + Holm pairwise + pooled & per-group OLS + Mann-Kendall by group), `data_audit`, `verification`, and `contract_gate`.
3. **NEVER silently mutate or fabricate data**: Scripts apply `cleaning_rules` **only when you declare them in `viz_plan.json`**. Keep unitless headers dimensionless, never impute `<0.05`/`<LOD` censored values to `0`, exclude `>50%` missing columns from inferential plots, and never chase non-blocking `warnings` once `hard_failed == 0` and `delivery_ready == true`.
4. **STOP IMMEDIATELY once `delivery_ready: true` AND `reproduce_figure.py --verify` prints `"passed": true, "mismatches": 0`.**

---

## Step 1 — Read Task & Run `probe` (Zero Plots Emitted)

Read `${INPUT_DIR:-/input}/case.json` and `${INPUT_DIR:-/input}/task.md` (plus `material.json` if present), then run:

```bash
PY=$(command -v python3 || command -v python)
$PY -B "${SKILL_DIR:-/skills/weekly-skill}/scripts/run_viz_pipeline.py" probe \
  --input-dir "${INPUT_DIR:-/input}" \
  --work "${WORK_DIR:-/app/work}"
```

Inspect `probe` stdout carefully to form your scientific & data-hygiene plan:
- **`datasets`**: exact column names, detected units, `min`/`median`/`max`/`mean`/`sd` (spot extreme numeric sentinel codes such as `-999`), string `categories` (spot mixed-unit columns such as `{"mg/L": ..., "µg/L": ...}`), `n_censored` (`<0.05`), `high_missing_columns` (`>50%`), `foreign_keys`, and **`preview_rows` of small lookup/metadata tables (`<=30` rows)**.
- **`sqlite_schema_notes`**: isolated broken views and `typeof()` TEXT-in-numeric cells (if `task.md` asks to cross-check two tables/files, run a concise read-only `sqlite3`/`python` check).
- **`output_contract`**: `required_fields`, `strict_additional_properties_false`, `expected_files`, and `custom_fields_requiring_extra_fields`.

---

## Step 2 — Author Bespoke `viz_plan.json` & Run `render`

Design `${WORK_DIR:-/app/work}/viz_plan.json` specifically for the hypotheses and deliverables in `task.md`:
- **Declare explicit `cleaning_rules` whenever needed**: e.g. `unify_units` for mixed `mg/L` & `µg/L` columns, `replace_sentinels_with_null` for confirmed sentinel codes (`-999`), `filter_equals`/`filter_in` for row subsets.
- **Structure figures around scientific questions**:
  - Focused 1–2 question study → 1 figure with 1–3 panels (`nature_single` for 1 panel, `nature_double` for 2–4 panels).
  - Multi-question or multi-dataset study → multiple thematic figures (`figures: [fig1, fig2, ...]`).
  - Multi-table SQLite database → join fact + lookup tables via read-only `data_source.sql` (`SELECT r.*, m.support FROM runs r LEFT JOIN catalyst_meta m USING(catalyst_id)`).
  - Grouped scatter (`hue` with 2–7 groups) → choose `fit_mode`: `"by_group"` (per-group OLS + 95% CI, while `panel_metrics` reports both per-group and pooled `r`/`slope` so you can detect confounding or sign reversal), `"pooled"`, or `"none"` (nonlinear/raw scatter).
  - High-cardinality categories (`>7` groups) → never bind to `hue`; filter cohorts, split panels, or use `ranked_dot` / `bar_zero` / `group_comparison`.

### `viz_plan.json` Schema & 9 `chart_type`s

```json
{
  "research_questions": ["Question 1 from task.md", "Question 2"],
  "rejected_antipatterns": [
    {"chart_type": "dynamite_bar", "reason": "Hides small-n spread and outliers", "use_instead": "group_comparison"}
  ],
  "cleaning_rules": {
    "replace_sentinels_with_null": {"flux_col": [-999]},
    "unify_units": [{"value_column": "conc", "unit_column": "conc_unit", "target_unit": "mg/L"}],
    "drop_exact_duplicates": false
  },
  "figures": [
    {
      "figure_id": "fig1_main",
      "title": "Specific Scientific Finding or Comparison Title",
      "caption": "Concise scientific context & key takeaway for this figure.",
      "journal_preset": "nature_double",
      "language": "en",
      "data_source": {"path": "optional.csv_or_sqlite", "table": "optional_table_or_sheet", "sql": "optional SELECT ... LEFT JOIN ..."},
      "cleaning_rules": {"optional_per_figure_override": "inherits top-level cleaning_rules; columns absent in a figure's table are safely ignored"},
      "panels": [
        {"panel_id": "A", "chart_type": "group_comparison", "x": "group_col", "y": "metric_col", "stat_test": "auto", "error_bar_type": "auto", "show_significance": true},
        {"panel_id": "B", "chart_type": "scatter_regression", "x": "x_col", "y": "y_col", "hue": "group_col", "fit_mode": "by_group", "x_scale": "linear", "y_scale": "linear"}
      ]
    }
  ],
  "extra_fields": {"summary": "Optional or contract-required scientific summary / custom schema fields"},
  "extra_files": {}
}
```

- **Panel options** (optional on any panel: `"title"`, `"filter": {"col": "val" | ["v1","v2"] | {"min": 0, "max": 100}}`, `"hline": 75.0 | {"value": 75.0, "label": "Target"}`, `"vline"`, `"x_label"`, `"y_label"`, `"palette": "okabe_ito"|"high_contrast_3"`):
  1. `group_comparison` (`x`, `y`, `y_scale`, `stat_test`: `"auto"|"anova"|"welch"|"kruskal"`, `error_bar_type`: `"auto"|"mean_ci95"|"median_iqr"`, `show_significance`, `order`).
  2. `scatter_regression` (`x`, `y`, optional `hue` `<=7` groups, `x_scale`: `"linear"|"log"`, `y_scale`, `fit_mode`: `"by_group"|"pooled"|"none"`).
  3. `distribution` (`x`, optional `hue` `<=7` groups, `variant`: `"hist_kde_rug"|"ecdf"`).
  4. `correlation_heatmap` (`features`: `["c1","c2",...]` or `"*"`, `method`: `"spearman"|"pearson"`, `cmap`: `"RdBu_r"|"PuOr"`).
  5. `pca_biplot` (`features`: `[...]` or `"*"`, optional `hue` `<=7` groups, `top_loadings`: `6`).
  6. `profile_standardized` (`features`: `[...]` or `"*"`, optional `hue` `<=7` groups).
  7. `time_series` (`x`, `y`, optional `hue` `<=7` groups, `y_scale`, `gap_break`: `true`).
  8. `ranked_dot` / `lollipop` / `bar_zero` (`x`, optional `y`, `top_k`: `15`, strict zero baseline).
  9. `residual_diagnostic` (`x`, `y`).
- **`journal_preset`**: `"nature_single"` (`89 mm`), `"nature_1_5col"` (`120 mm`), `"nature_double"` (`183 mm`), `"science_single"`, `"science_double"`, `"cell_double"`, `"ieee_single"`, `"ieee_double"`, `"acs_single"`, `"report_wide"`.

Run `render`:

```bash
$PY -B "${SKILL_DIR:-/skills/weekly-skill}/scripts/run_viz_pipeline.py" render \
  --input-dir "${INPUT_DIR:-/input}" \
  --work "${WORK_DIR:-/app/work}" \
  --out "${OUTPUT_DIR:-/app/output}" \
  --plan "${WORK_DIR:-/app/work}/viz_plan.json"
```

- **Contract completion**: If `delivery_ready` is `false` because `contract_gate.unresolved_fields` or `pending_expected_files` requires post-render numbers from `panel_metrics` or extra deliverables (e.g. `methods_and_qc.md`), write extra markdown files directly to `"${OUTPUT_DIR:-/app/output}/<filename>"`, write custom contract fields to `"${WORK_DIR:-/app/work}/extra_fields.json"`, and re-run `render` **ONCE** with `--extra-fields-json "${WORK_DIR:-/app/work}/extra_fields.json"`.

---

## Step 3 — Isolated Cross-Directory Replay Verification & STOP

```bash
(cd /tmp && $PY -B "${OUTPUT_DIR:-/app/output}/reproduce_figure.py" --verify --input-dir "${INPUT_DIR:-/input}")
```

Once `"passed": true` and `"mismatches": 0`, **STOP calling tools immediately** and present the scientific conclusions, exact verified statistics, data-hygiene audit, and deliverable paths.

- Details: [references/guide.md](references/guide.md) | Presets & palettes: [references/viz_specs.json](references/viz_specs.json)
