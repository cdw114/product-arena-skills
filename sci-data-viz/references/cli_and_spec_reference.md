# CLI, `--spec-patch`, `cleaning_rules` & Declarative Chart Reference

Detailed reference offloaded from `SKILL.md` to keep cold-start context lean.

## 1. Compact `--spec-patch` Examples (< 1.2 KB, 16K-Token Safe)

**Never rewrite the full `figure_spec.json` or `viz_plan.json`!** Write a 10–25 line `/app/work/spec_patch.json` and pass `--spec-patch /app/work/spec_patch.json` to `run_viz_pipeline.py` or `render_figure.py`.

### Patch by Panel ID or Index + Title + Journal + Cleaning Rules

```json
{
  "title": "Compressive Strength vs Mix Factors (Concrete, n=1030)",
  "journal_preset": "nature_double",
  "language": "en",
  "cleaning_rules": {
    "replace_sentinels_with_null": {"Strength (MPa)": [-999, "BDL"]},
    "coerce_numeric_cols": ["Strength (MPa)"],
    "drop_exact_duplicates": false
  },
  "panels": {
    "B": {"x": "Age (day)", "y": "Strength (MPa)", "x_scale": "log"},
    "D": {"x": "Cement (kg/m^3)", "y": "Strength (MPa)"}
  },
  "caption_context": {
    "source_note": "UCI Concrete snapshot + SQLite verified table"
  }
}
```

Supported `panels` patch formats (all deep-merge into existing panels without rewriting untouched panels):
- Dict keyed by panel ID (`"A"`, `"B"`) or 0-based index string (`"0"`, `"1"`).
- List of partial dicts with `"panel_id"` or `"index"`.
- Dot-path top-level keys such as `"panels[0].x": "Cement (kg/m^3)"` or `"data_source.sql": "SELECT ..."`.
- Pass `"replace_panels": true` with a full `panels` list only if intentionally replacing all panels.

## 2. Explicit `cleaning_rules` Schema (Never Silent)

Shared by `run_viz_pipeline.py --rules-json`, `analyze_and_query.py --rules-json`, and `figure_spec.json -> data_source.cleaning_rules`:

```json
{
  "replace_sentinels_with_null": {"去除率 (%)": [-999, "BDL"]},
  "coerce_numeric_cols": ["去除率 (%)"],
  "drop_exact_duplicates": false,
  "drop_missing_cols": ["去除率 (%)"],
  "filter_equals": {},
  "filter_in": {},
  "rename_columns": {},
  "exclude_iqr_outliers_cols": []
}
```

## 3. Declarative `chart_type` Catalog (`render_figure.py`)

1. `group_comparison`: IQR box + raw jittered points + assumption-chosen `mean_ci95` or `median_iqr` + per-group `n` + Holm-Bonferroni significance brackets + redundant color & marker (>7 categories auto-switches to monochrome position encoding `#0072B2`).
2. `scatter_regression`: Scatter or `cividis` hexbin (`n > 500`, log-axis aware via `xscale`/`yscale`) + OLS fit + 95% confidence band + Pearson `r`, Spearman `rho`, `R^2`, `p`, `n`.
3. `distribution`: `hist_kde_rug` (median/mean/IQR markers, zero baseline) or bin-free `ecdf`.
4. `correlation_heatmap`: Annotated Pearson/Spearman matrix with zero-centered `RdBu_r`/`PuOr` (`vmin=-1, vmax=1`), adaptive text contrast.
5. `pca_biplot`: Standardized z-score PC1 vs PC2 (% variance explained), redundant color+marker groups, top loading vectors with collision repulsion, external legend.
6. `profile_standardized`: Grouped z-score multi-feature trajectory with IQR ribbon, color/linestyle/marker redundancy, external legend.
7. `time_series`: Gap-aware line plot (`NaN` breaks across gaps `> 1.8x` median step) + Mann-Kendall trend + redundant markers/linestyles.
8. `ranked_dot` / `lollipop` / `bar_zero`: Horizontal sorted categorical comparison with strict zero baseline & Top-K + `Other` overflow.
9. `residual_diagnostic`: Observed vs predicted / residual calibration with `y = x` reference line, `R^2`, RMSE, MAE.

## 4. Modular 6-Step CLI Reference

```bash
# Step 1: Inspect actual input directory (/input, material.json, artifacts/*, CSV/Excel/SQLite)
python3 -B "${SKILL_SCRIPTS}/inspect_case.py" --input-dir /input --out /app/work/case_profile.json

# Step 2: Recommend charts, reject anti-patterns, draft figure_spec.json
python3 -B "${SKILL_SCRIPTS}/recommend_viz.py" \
  --profile /app/work/case_profile.json --goal auto --journal auto --figure-id fig1_main \
  --out /app/work/viz_plan.json --spec-out /app/work/figure_spec.json
# Overrides: --table <name> --dataset-index <idx> --x <col> --y <col> --hue <col> --language zh|en
# Goals: comparison | correlation_or_regression | distribution | trend | multivariate_grouped | multivariate_regression | ranking_or_composition
# Journals: nature_single | nature_1_5col | nature_double | science_single | science_double | cell_double | ieee_single | ieee_double | acs_single | report_wide

# Step 3: Read-only SQLite query, auditable cleaning & statistical bundle
python3 -B "${SKILL_SCRIPTS}/analyze_and_query.py" \
  --data "<DATA_PATH>" --table "<OPTIONAL_TABLE>" --sql "<OPTIONAL_SELECT_SQL>" \
  --group-col "<COL>" --x-col "<COL>" --y-col "<COL>" \
  --rules-json /app/work/rules.json \
  --cleaned-csv /app/output/cleaned_data.csv --out /app/work/analysis_bundle.json

# Step 4: Render publication-grade PNG/PDF/SVG + manifest + caption + standalone plot script
python3 -B "${SKILL_SCRIPTS}/render_figure.py" \
  --spec /app/work/figure_spec.json --spec-patch /app/work/spec_patch.json --out-dir /app/output

# Step 5: Independent verification gate (data fidelity, blank-canvas/DPI/PDF, CVD, glyphs, layout)
python3 -B "${SKILL_SCRIPTS}/verify_figure.py" \
  --manifest /app/output/fig1_main_manifest.json --work-dir /app/work --out /app/output/verification_report.json

# Step 6: Assemble contract-compliant result.json (--mode partial for early checkpoint, final for atomic delivery)
python3 -B "${SKILL_SCRIPTS}/build_result.py" \
  --profile /app/work/case_profile.json --viz-plan /app/work/viz_plan.json --analysis /app/work/analysis_bundle.json \
  --manifest /app/output/fig1_main_manifest.json --verification /app/output/verification_report.json \
  --extra-fields-json /app/work/extra_fields.json --mode final --out /app/output/result.json
```

## 5. Bespoke Custom Matplotlib Escape Hatch

If a case requests a specialized domain plot outside the 9 declarative chart types, write `/app/output/plot_<figure_id>.py` importing:
- `configure_matplotlib`, `despine`, `add_panel_label`, `normalize_mpl_text`, `audit_figure_glyphs`, `audit_figure_layout` from `${SKILL_SCRIPTS}/pub_style.py`
- `audit_palette` from `${SKILL_SCRIPTS}/color_audit.py`
- `build_caption` from `${SKILL_SCRIPTS}/caption_builder.py`
Emit `<figure_id>_manifest.json` so `verify_figure.py` and `build_result.py` remain in the loop.
