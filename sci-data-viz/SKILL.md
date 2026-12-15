---
name: sci-data-viz
description: End-to-end verifiable scientific data visualization Skill for tabular (CSV/TSV/JSON/Excel) and SQLite research datasets. Enforces reading actual files and data dictionaries first, non-silent data cleaning with sensitivity checks, assumption-checked statistical testing, evidence-backed chart selection with anti-pattern rejection, colorblind/grayscale-audited visual encoding, publication-grade multi-format export (PNG >=300 DPI, TrueType PDF, editable SVG, standalone code & captions), and independent data-to-figure numerical fidelity verification.
---

# Scientific Data Visualization (`sci-data-viz`)

Turn raw research tables and SQLite databases into **publication-ready, independently verifiable scientific figures** with full provenance, explicit cleaning rules, assumption-checked statistics, standalone captions, reproducible code, and contract-compliant `/app/output/result.json`.

## Scope & Non-Goals

- **In scope**: Data inspection (CSV/TSV/JSON/JSONL/SQLite/Excel), non-silent cleaning & sensitivity checks, read-only SQLite querying, statistical assumption testing & multiplicity-adjusted comparisons, data-driven chart selection & anti-pattern rejection, CVD/grayscale-audited encoding, publication-grade export (PNG ≥300 DPI + TrueType PDF + editable SVG), standalone captions, reproducible Python scripts, and element-to-source numerical fidelity verification.
- **Out of scope**: Experimental design, novel statistical estimator invention, full manuscript writing, or artistic/decorative raster retouching. Never fabricate missing scientific measurements or unverified software state.

## Hard Invariants (Never Violate)

1. **Read actual files first**: Inspect `/input/case.json`, `/input/task.md`, `environment/resources.yaml`, and every actual CSV/SQLite file before writing analysis or plotting code. Never trust domain labels without verifying actual column names, units, row counts, and table schemas.
2. **Never silently drop or mutate data**: Report exact counts of missing values, sentinel codes, mixed-type coercions, exact duplicate rows, and IQR/MAD outliers. Keep raw observations by default unless the task explicitly specifies filtering; when duplicates or outliers exist, report sensitivity (before vs after).
3. **Save honest partial deliverables early**: After Step 1 and Step 3, write an early `/app/output/result.json` (`--mode partial`), then refine and atomically finalize after rendering and verification (`--mode final`).
4. **Always pair chart choice with anti-pattern rejections**: Explain both WHY the selected chart and encoding match the data/goal and WHY common anti-patterns (e.g., dynamite bar+error plots for continuous distributions, pie charts for multi-category comparison, truncated bar baselines, rainbow/`jet` colormaps, dual y-axes, silently bridging missing time gaps) are rejected.
5. **Every plotted number and annotation must be verifiable**: Include units (or explicitly state dimensionless / unit absent in source), exact `n` per group, explicit error-bar definitions (`mean ± 95% CI`, `median + IQR`, `SD`, `SEM`), statistical tests with multiplicity correction (`Holm-Bonferroni`), and pass `verify_figure.py` with numerical fidelity error `<= 1e-4`.
6. **Zero hidden assumptions on fonts or libraries**: Check available CJK/Latin fonts before rendering Chinese labels; if no CJK font exists in the container, either install/select a valid font or use ASCII/English axis labels with a full Chinese caption and record an explicit note in `uncertainty` so zero □□□ tofu boxes appear.

## Directory Convention at Runtime

- Skill scripts live at `${SKILL_DIR}/scripts/` (typically `/skills/weekly-skill/scripts/`).
- Input files live at `/input/` (`/input/case.json`, `/input/task.md`, data files, SQLite DBs).
- Intermediate work files (profiles, plans, diagnostic CVD sheets) go to `/app/work/`.
- Final deliverables (`result.json`, `.png`, `.pdf`, `.svg`, `plot_*.py`, `*_manifest.json`, `*_caption.md`, cleaned CSVs, `verification_report.json`) go to `/app/output/`.

---

## Standard 6-Step Execution Workflow

Set `SKILL_SCRIPTS=/skills/weekly-skill/scripts` (or the actual directory containing this `SKILL.md`'s `scripts/`).

### Step 1 — Inspect Actual Case Inputs, SQLite Schemas & Environment

```bash
python3 "${SKILL_SCRIPTS}/inspect_case.py" \
  --input-dir /input \
  --out /app/work/case_profile.json
```

Review the printed JSON summary immediately:
- Exact `case_id` and `output_contract` required fields.
- Actual CSV/TSV/JSON files and SQLite tables, row counts, column names, inferred types, detected units, exact duplicates, missingness, and outliers.
- Installed packages (`numpy`, `pandas`, `scipy`, `matplotlib`, `PIL`) and `available_cjk_fonts`.
- Also read `/input/task.md` and `/input/case.json` in full so every specific question, SQL requirement, target variable, or custom output contract field is captured.

### Step 2 — Plan Chart Selection, Visual Encoding & Journal Export Spec

```bash
python3 "${SKILL_SCRIPTS}/recommend_viz.py" \
  --profile /app/work/case_profile.json \
  --goal auto \
  --journal auto \
  --figure-id fig1_main \
  --out /app/work/viz_plan.json \
  --spec-out /app/work/figure_spec.json
```

Optional overrides when `task.md` specifies exact variables, SQLite table, goal, or journal:
- `--table <sqlite_table>`, `--dataset-index <idx>`
- `--goal comparison|correlation_or_regression|distribution|trend|multivariate_grouped|multivariate_regression|ranking_or_composition`
- `--x <col> --y <col> --hue <col>`
- `--journal nature_single|nature_1_5col|nature_double|science_single|science_double|cell_double|ieee_single|ieee_double|acs_single|report_wide`
- `--language zh|en`

**Tailor `/app/work/figure_spec.json`** to match the exact scientific questions in `/input/task.md`:
- Update `title`, panel `x`/`y`/`hue`/`features`, explicit units (`x_unit`, `y_unit`), SQL query (`data_source.sql`), explicit `cleaning_rules`, and `caption_context`!
- Note on automatic guardrails: `recommend_viz.py` automatically skips zero-variance constant numeric columns and refuses binding high-cardinality categorical columns (`> 7` categories) to `hue` (preventing CVD/grayscale palette wrap-around). Check `viz_plan.json`'s `encoding_guardrails_applied` and `cleaning_suggestions` before rendering!
- **Explicit `cleaning_rules` schema** (apply in BOTH `analyze_and_query.py --rules-json` and `figure_spec.json -> data_source.cleaning_rules` whenever Step 1 reports sentinel codes like `-999`, mixed-type tokens like `87.9*`/`BDL`, or required deduplication; every replacement/drop is logged to `change_log` — never silent):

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

- Supported declarative `chart_type` values in `render_figure.py`:
  - `group_comparison` (IQR box + raw points + assumption-chosen `mean_ci95` or `median_iqr` + per-group `n` + Holm-Bonferroni significance brackets + redundant color & marker)
  - `scatter_regression` (scatter or `cividis` hexbin when `n > 500` + OLS fit + 95% confidence band + Pearson `r`, Spearman `rho`, `R^2`, `p`, `n`)
  - `distribution` (`hist_kde_rug` with median/mean/IQR markers & zero baseline, or bin-free `ecdf`)
  - `correlation_heatmap` (annotated Pearson/Spearman matrix with zero-centered `RdBu_r`/`PuOr`, `vmin=-1`, `vmax=1`, adaptive text contrast)
  - `pca_biplot` (standardized z-score PC1 vs PC2 with % variance explained, redundant color+marker groups, and top feature loading vectors)
  - `profile_standardized` (grouped z-score multi-feature trajectory with IQR ribbon + color/linestyle/marker redundancy for 5–15 features of mixed units)
  - `time_series` (gap-aware line plot that breaks across missing time intervals + Mann-Kendall trend + redundant markers/linestyles)
  - `ranked_dot` / `lollipop` / `bar_zero` (horizontal sorted categorical comparison with strict zero baseline & Top-K + `Other` overflow)
  - `residual_diagnostic` (observed vs predicted / residual calibration with identity reference line, `R^2`, RMSE, MAE)

### Step 3 — Run Read-Only SQLite Queries, Auditable Cleaning & Statistical Analysis (+ Early Checkpoint)

```bash
python3 "${SKILL_SCRIPTS}/analyze_and_query.py" \
  --data "<ACTUAL_DATA_PATH>" \
  --table "<OPTIONAL_SQLITE_TABLE>" \
  --group-col "<OPTIONAL_GROUP_COL>" \
  --x-col "<OPTIONAL_X_COL>" \
  --y-col "<OPTIONAL_Y_COL>" \
  --cleaned-csv /app/output/cleaned_data.csv \
  --out /app/work/analysis_bundle.json
```

If the case requires specific SQLite queries, pass `--sql "SELECT ..."` (read-only `SELECT`/`WITH`/`PRAGMA` enforced; any failed or 0-row query is explicitly logged in `sql_log` and `uncertainty`).

Immediately write an **early honest partial checkpoint** of `/app/output/result.json`:

```bash
python3 "${SKILL_SCRIPTS}/build_result.py" \
  --profile /app/work/case_profile.json \
  --viz-plan /app/work/viz_plan.json \
  --analysis /app/work/analysis_bundle.json \
  --mode partial \
  --out /app/output/result.json
```

### Step 4 — Render Publication-Grade Figures, Manifests, Captions & Reproducible Code

```bash
python3 "${SKILL_SCRIPTS}/render_figure.py" \
  --spec /app/work/figure_spec.json \
  --out-dir /app/output
```

Outputs created under `/app/output/`:
- `<figure_id>.png` (≥300 DPI verified raster)
- `<figure_id>.pdf` (vector, TrueType fonttype 42, zero Type 3 bitmap fonts)
- `<figure_id>.svg` (editable vector text)
- `<figure_id>_manifest.json` (complete element-to-source audit manifest)
- `<figure_id>_caption.md` (standalone bilingual caption)
- `plot_<figure_id>.py` (standalone deterministic reproduction script)

*Multi-figure cases*: Run `render_figure.py` once per figure with distinct `figure_id` (`fig1_*`, `fig2_*`, ...).
*Bespoke custom charts*: If a case requests a specialized domain plot not among the 9 declarative panel types, write a clean script in `/app/output/plot_<figure_id>.py` that imports `configure_matplotlib`, `despine`, `add_panel_label`, `audit_figure_glyphs`, `audit_figure_layout` from `${SKILL_SCRIPTS}/pub_style.py`, `audit_palette` from `${SKILL_SCRIPTS}/color_audit.py`, and `build_caption` from `${SKILL_SCRIPTS}/caption_builder.py`, and still writes `<figure_id>_manifest.json`.

### Step 5 — Independent Verification Gate (Data Fidelity + Accessibility + Export Specs)

```bash
python3 "${SKILL_SCRIPTS}/verify_figure.py" \
  --manifest /app/output/fig1_main_manifest.json \
  --work-dir /app/work \
  --out /app/output/verification_report.json
```

Inspect `overall_status` and `defects`:
- **Numerical fidelity (`max_numerical_relative_error <= 1e-4`)**: Independently reloads raw CSV/SQLite, verifies SHA-256, reapplies `cleaning_rules`, and recomputes every panel's plotted statistics. Any mismatch is a hard fail — fix immediately!
- **Export spec**: Verifies PNG pixel dimensions, DPI ≥ 300, physical mm width, border ink clipping, PDF TrueType embedding (zero `/Type3`), and valid SVG.
- **CVD & grayscale readability**: Computes CIEDE2000 under Deuteranopia/Protanopia/Tritanopia and WCAG grayscale $\Delta L^*$, verifying redundant markers/linestyles when needed, and writes a 2×2 diagnostic contact sheet to `/app/work/<figure_id>_cvd_audit.png`.
- **Fonts & layout**: Checks zero missing glyphs (no tofu □ boxes), minimum rendered font size vs journal floor, zero clipped texts, and zero colliding text boxes.
- **Repair loop**: If any `fail` or severe `warn` (e.g., clipped text, missing CJK glyph, overlapping labels) occurs, adjust `height_mm`, font/label shortening, or `language`/font fallback in `/app/work/figure_spec.json`, re-run Step 4 and Step 5 until clean!

### Step 6 — Finalize Contract-Compliant `/app/output/result.json`

```bash
python3 "${SKILL_SCRIPTS}/build_result.py" \
  --profile /app/work/case_profile.json \
  --viz-plan /app/work/viz_plan.json \
  --analysis /app/work/analysis_bundle.json \
  --manifest /app/output/fig1_main_manifest.json \
  --verification /app/output/verification_report.json \
  --mode final \
  --out /app/output/result.json
```

If `/input/case.json`'s `output_contract` declares custom top-level keys not auto-mapped (check `_contract_audit.unpopulated_contract_fields` in the printed output!), pass them cleanly via `--extra-fields-json /app/work/extra_contract_fields.json` and re-run Step 6 until `unpopulated_contract_fields` is `[]`!

---

## Failure Modes & Graceful Handling

| Condition | Automated Behavior & Required Action |
|---|---|
| Missing values / sentinel codes (`NA`, `?`, `-999`) | Detected in Step 1 (`potential_numeric_sentinel`); never silently imputed. Enable explicit `replace_sentinels_with_null` in `cleaning_rules` after verifying against the data dictionary; all replacements are logged in `change_log` and `uncertainty`. |
| Zero-variance constant columns | Detected in Step 1 (`zero_variance_constant`) and automatically skipped from default `x`/`y` auto-selection in Step 2. |
| Exact duplicate rows | Detected with exact count & indices; kept by default with raw-vs-deduplicated sensitivity table in `analysis_bundle.json`. |
| Mixed-type numeric columns | Non-numeric tokens flagged with sample values & row indices; coerced to `null` only via explicit `coerce_numeric_cols` rule and logged. |
| Small sample size (`n < 5` per group) | Suppresses unreliable parametric significance brackets, renders individual raw data points, and emits `small_sample` uncertainty notice. |
| High cardinality (`> 7` categories) | Automatically dropped from `hue` in `recommend_viz.py` (and safely collapsed to Top-6 + `Other` if manually specified in `render_figure.py`); use horizontal `ranked_dot` or faceting to prevent CVD/grayscale failure. |
| Large dataset (`n > 500`) | Switches scatter panel to `cividis` hexbin / translucent density + OLS CI band to prevent overplotting. |
| Irregular time-series gaps | Detects gaps `> 1.8x` median step and inserts `NaN` line breaks instead of silently interpolating across missing periods. |
| SQLite query failure or empty result | Read-only URI mode (`mode=ro`); `analyze_and_query.py` catches `sqlite3.Error`/`ValueError` cleanly without crashing, writes exact SQL and error to `sql_log` (`status: "error"`) and `uncertainty`, and never fabricates rows. |
| Missing CJK font in Linux container | Detected in Step 1 and Step 4 (`audit_figure_glyphs`); switch figure axis labels to clear ASCII/English while providing complete Chinese caption & `result.json` summary, and record font note in `uncertainty`. |
| Missing Matplotlib / SciPy | Automatically degrades to `stdlib_svg.py` (editable vector SVG) and stdlib statistical approximations with explicit backend tags and `uncertainty` notice. |

## Self-Check Before Finishing

- [ ] `/app/output/result.json` exists, parses as valid UTF-8 JSON, contains exact `case_id` and every field in `output_contract` (`unpopulated_contract_fields == []`).
- [ ] Real rendered figure files exist under `/app/output/` (`.png` ≥300 DPI + `.pdf` + `.svg`, or honest stdlib `.svg` fallback).
- [ ] Standalone reproduction script (`plot_*.py`) and standalone scientific caption (`*_caption.md`) exist under `/app/output/` and match the rendered figures.
- [ ] `verify_figure.py` passed numerical data fidelity (`max_numerical_relative_error <= 1e-4`), CVD/grayscale readability, font glyph coverage, and export spec checks.
- [ ] All anomalies (missing values, exact duplicates, outliers, assumption violations, query issues, font fallbacks) are honestly documented in `uncertainty` and `change_log`.

## References & Resources

- [Chart Decision Matrix & Guardrails](references/chart_decision_matrix.json)
- [Publication Journal Export Specifications](references/journal_specs.json)
- [CVD/Grayscale Palettes & Redundant Channels](references/palettes.json)
- [Output Contract & Anomaly Taxonomy Guide](references/output_contract_guide.md)
- [Minimal Runnable End-to-End Example](examples/minimal_example.md)
