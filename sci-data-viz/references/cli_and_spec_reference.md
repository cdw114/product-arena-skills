# CLI, `--spec-patch`, `cleaning_rules`, Contracts & Chart Reference

Detailed reference offloaded from `SKILL.md` to keep cold-start context lean.

## 1. Compact `--spec-patch` Examples (`< 1.2 KB`)

Never rewrite the full `figure_spec.json` or `viz_plan.json`. Write a 10–25 line `/app/work/spec_patch.json` and pass `--spec-patch /app/work/spec_patch.json` to `run_viz_pipeline.py` or `render_figure.py`:

```json
{
  "title": "Compressive Strength vs Mix Factors (n=1030)",
  "journal_preset": "nature_double",
  "language": "en",
  "cleaning_rules": {
    "replace_sentinels_with_null": {"CO2_flux": [-999]},
    "unify_units": [{"value_column": "leach_conc", "unit_column": "conc_unit", "target_unit": "mg/L"}],
    "drop_exact_duplicates": false
  },
  "panels": {
    "B": {"x": "Age (day)", "x_scale": "log"}
  }
}
```

Supported `panels` patch formats (deep-merged without touching other panels):
- Dict keyed by panel ID (`"A"`, `"B"`) or 0-based index string (`"0"`, `"1"`).
- List of partial dicts with `"panel_id"` or `"index"`.
- Dot-path top-level keys (`"panels[0].x"`, `"data_source.sql"`).
- Pass `"replace_panels": true` with a full `panels` list only to replace every panel.

## 2. Strict Nested Contracts (`--extra-fields-json`) & Extra Deliverables (`--extra-files-json`)

When `/input/case.json` declares custom nested `properties`, `additionalProperties: false`, or extra `expected_files` (such as `qc_brief.md`), Step 1 reports exact `unresolved_fields` and `pending_expected_files` in stdout:

```json
// /app/work/extra_fields.json
{
  "stats_summary": {
    "n_raw": 23,
    "n_valid_flux": 21,
    "mean_flux": 19.63,
    "sentinel_replaced": 1,
    "censored_count": 1,
    "time_gap_detected": true
  },
  "extra_deliverables": ["qc_brief.md"]
}
```

```json
// /app/work/extra_files.json
{
  "qc_brief.md": "# 质控简报\n- 编码：GB18030，有效数据 23 行...\n"
}
```

Path traversal (`..`, absolute paths) and overwriting reserved pipeline files (`result.json`, `reproduce_figure.py`, etc.) via `--extra-files-json` are blocked automatically.

## 3. Explicit `cleaning_rules` Schema (Never Silent)

```json
{
  "replace_sentinels_with_null": {"CO2_flux": [-999]},
  "unify_units": [{"value_column": "leach_conc", "unit_column": "conc_unit", "target_unit": "mg/L"}],
  "coerce_numeric_cols": ["value_col"],
  "drop_exact_duplicates": false,
  "drop_missing_cols": [],
  "filter_equals": {},
  "filter_in": {},
  "rename_columns": {},
  "exclude_iqr_outliers_cols": []
}
```

- Exact 50-digit `Decimal` SI unit unification runs automatically when adjacent `(value_col, unit_col)` pairs with mixed convertible units are detected (`mg/L` ↔ `µg/L`/`ug/L`/`μg/L`, `MPa` ↔ `kPa`, `mPa` ↔ `Pa`, `°C` ↔ `K`, etc.).
- Censored readings (`<0.05`, `<LOD`, `>1200`) are preserved separately and never imputed to `0`.
- Columns with `>50%` missing values are retained for descriptive counts only and excluded from inferential tests/auto-plotting.

## 4. Declarative `chart_type` Catalog (`render_figure.py`)

1. `group_comparison`: IQR box + raw jittered points + assumption-chosen `mean_ci95` or `median_iqr` + per-group `n` + effect size (`η²`/`ε²`) + Holm-Bonferroni brackets (suppressed with raw-point emphasis when `n < 5`/group) + redundant color & marker (>7 categories switch to single-color position encoding or `ranked_dot`).
2. `scatter_regression`: Scatter or `cividis` hexbin (`n > 500`, log-axis aware) + OLS fit & 95% CI band (automatically fits `y ~ log10(x)` straight line in `log10(x)` space when `x_scale == "log"`) + 4-corner occupancy auto-placed stats badge & legend.
3. `distribution`: `hist_kde_rug` (localized median/mean/IQR markers, zero baseline) or bin-free `ecdf`.
4. `correlation_heatmap`: Zero-centered `RdBu_r`/`PuOr` (`[-1, 1]`), automatic lower-triangle masking & compact labels for `m >= 8`, localized colorbar label.
5. `pca_biplot`: Standardized z-score PC1 vs PC2 (% variance explained), redundant color+marker groups, 2D-repulsed loading labels, external legend.
6. `profile_standardized`: Grouped z-score multi-feature trajectory with IQR ribbon, color/linestyle/marker redundancy, external legend.
7. `time_series`: Gap-aware line plot (`NaN` breaks + subtle shaded gap span across sampling gaps `> 1.8x` median step, across both per-group and global timelines) + Mann-Kendall trend.
8. `ranked_dot` / `lollipop` / `bar_zero`: Horizontal sorted categorical comparison with strict zero baseline & Top-K + `Other` overflow.
9. `residual_diagnostic`: Observed vs predicted / residual calibration with `y = x` reference line, `R^2`, RMSE, MAE.

## 5. Portable Reproduction & Verification (`reproduce_figure.py`)

- **Isolated verification (recommended, never overwrites `/app/output/`)**:
  `python3 -B /app/output/reproduce_figure.py --verify --input-dir /input`
- **Full regeneration to another directory**:
  `python3 -B /app/output/reproduce_figure.py --input-dir /input --out-dir /tmp/repro_out`

## 6. Modular 6-Script Quick Reference

| Step | Script | Role |
|---|---|---|
| 1 | `scripts/inspect_case.py` | Recursive `/input` scan, encoding/preamble/censoring/units, SQLite broken-view & `typeof()` audit, contract & fonts |
| 2 | `scripts/recommend_viz.py` | Data-driven multi-panel selection, anti-pattern rejection, auto SI unit unification, `figure_spec.json` draft |
| 3 | `scripts/analyze_and_query.py` | Read-only SQLite, auditable cleaning, assumption-checked stats, dedup & IQR outlier sensitivity, `>50%` missing block |
| 4 | `scripts/render_figure.py` | 9 chart types, `--spec-patch`, PNG/PDF/SVG, manifest, localized caption, portable `plot_*.py` / `reproduce_figure.py` |
| 5 | `scripts/verify_figure.py` | Independent raw-data recomputation (`<= 1e-4`), DPI/blank-canvas/PDF, CIEDE2000 CVD, glyph & layout audit |
| 6 | `scripts/build_result.py` | Compact strict-JSON (`allow_nan=False`) `result.json`, recursive JSON Schema validation & `additionalProperties: false` projection |
| QA | `scripts/selfcheck.py` / `scripts/ablation.py` | Dual-environment executable self-test suite & 5-scenario local baseline ablation |
