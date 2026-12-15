# Output Contract & Result Schema Guide

Every Harbor runtime execution reads `/input/case.json` and `/input/task.md`, performs intermediate work in `/app/work`, and writes final deliverables to `/app/output`.

## Mandatory Principles

1. **Preserve every `output_contract` field dynamically**:
   - Inspect `/input/case.json` for `case_id` and `output_contract` (which may specify `required_fields`, `fields`, `schema`, `expected_files`, or nested keys).
   - Never drop, rename, or fabricate values for any contract field.
   - `scripts/build_result.py` automatically inspects `/input/case.json` and ensures every required top-level key in `output_contract` is populated in `/app/output/result.json` (and warns explicitly if any contract key requires manual enrichment).

2. **Save Early, Refine Incrementally**:
   - After Step 1 (`inspect_case.py`) and Step 3 (`analyze_and_query.py`), immediately emit an honest partial `/app/output/result.json` with `"status": "partial"` and explicit `uncertainty`.
   - After Step 4 (`render_figure.py`) and Step 5 (`verify_figure.py`), update `/app/output/result.json` atomically to `"status": "completed"` (or keep `"partial"` if any hard limit, missing data, or failed check remains).

3. **Core Deliverable Structure under `/app/output/`**:
   - `result.json`: Structured machine-readable case result containing:
     - `case_id`: Verbatim from `/input/case.json`.
     - `status`: One of `"completed"`, `"partial"`, `"failed"`.
     - `sources`: List of actual input files/SQLite databases with `path`, `sha256`, `format`, `encoding`, `tables_or_shape`, `row_count_raw`.
     - `analysis_results`:
       - `cleaning_summary`: Raw vs cleaned counts, explicit cleaning rules, duplicates/missing/outliers accounting.
       - `sql_queries`: Executed read-only SQL queries, row counts, and status (if SQLite input exists).
       - `statistics`: Assumption checks (normality, variance homogeneity), chosen tests, effect sizes, multiplicity-adjusted p-values, error-bar definitions.
       - `chart_selection`: Recommended chart types, encoding mappings, and explicit rejected chart types with reasons.
       - `figures`: List of generated figures with paths (`.png`, `.pdf`, `.svg`), manifest path, standalone script path (`plot_*.py`), standalone caption path (`*_caption.md`), full caption text, and verification pass/warn/fail summary.
     - `reproducibility`: Script paths, exact CLI invocations, cleaning rules, deterministic seed (`42`), Python and package versions, font stack used.
     - `verification`: Summary from `verify_figure.py` (data-to-figure max numerical error, DPI/mm/font embedding, CVD & grayscale $\Delta E_{00}$/$\Delta L^*$ scores, layout overlap check, caption check).
     - `uncertainty`: Explicit list of data anomalies (missing values, duplicates, outliers, small-n warnings, assumption violations), query failures, font/environment fallbacks, unexplainable patterns, and items needing human review.
     - `change_log`: Ordered record of every transformation from raw input to final figure/table with before/after counts.
     - Plus **all keys mandated by `/input/case.json` `output_contract`**.
   - `*.png` (≥300 DPI), `*.pdf` (TrueType embedded), `*.svg` (editable vector): Publication-ready rendered figures.
   - `plot_*.py`: Standalone reproducible plotting script(s).
   - `*_manifest.json`: Plotted-data & visual-element audit manifest(s).
   - `*_caption.md`: Standalone figure caption(s).
   - `cleaned_*.csv` / `summary_stats.json`: Auditable processed data & numerical tables.
   - `verification_report.json`: Full independent verification report.

4. **Explicit `cleaning_rules` Keys (Shared by `analyze_and_query.py` & `render_figure.py`)**:
   - `replace_sentinels_with_null`: `list` or `dict[column, list]` (e.g., `{"去除率 (%)": [-999, "BDL"]}`) — replaces verified sentinel codes with `null` and records row indices in `change_log`.
   - `coerce_numeric_cols`: `list[str]` — parses valid numeric strings and logs every non-numeric token coerced to `null`.
   - `drop_exact_duplicates`: `bool` (default `false`) — opt-in deduplication with before/after counts.
   - `drop_missing_cols`: `list[str]` — drops rows missing any listed required analysis column.
   - `filter_equals` / `filter_in`: `dict` — explicit subset filtering.
   - `rename_columns`: `dict[old, new]` — explicit header normalization.
   - `exclude_iqr_outliers_cols`: `list[str]` (default `[]`) — opt-in only; never enabled silently.

5. **Anomaly & Uncertainty Taxonomy (Never Silent)**:
   - `missing_values`: Per-column count, percentage, sentinel tokens recognized, exact handling rule.
   - `potential_numeric_sentinel`: Potential sentinel codes (e.g., `-999`, `9999`) detected for dictionary verification.
   - `zero_variance_constant`: Constant numeric column (`sd == 0` / `n_distinct <= 1`), auto-skipped from default `x`/`y` selection.
   - `exact_duplicates`: Exact duplicate row count & row indices; raw vs deduplicated sensitivity check.
   - `outliers`: IQR (1.5x / 3.0x) and robust MAD ($|z_{\text{MAD}}| > 3.5$) flags; sensitivity check with vs without outliers.
   - `mixed_types_or_coercion`: Non-numeric cells in numeric columns, exact values & row indices.
   - `assumption_violation`: Non-normality, heteroscedasticity, high collinearity (VIF > 5), nonlinear correlation gap ($|\rho - r| > 0.12$).
   - `small_sample`: Groups with $n < 5$ (or $n < 3$) where parametric tests/KDE are unreliable.
   - `high_cardinality` / `encoding_guardrail`: Categories `> 7` excluded from `hue` (or collapsed to Top-6 + `Other`) to protect CVD/grayscale legibility.
   - `query_failure_or_empty`: Any SQLite query error (`status: "error"`) or 0-row result (`status: "empty"`), captured cleanly without crashing or fabricating rows.
   - `font_or_export_fallback`: Missing CJK font, fallback backend (e.g., stdlib SVG), or unmet optional dependency.
   - `unexplained_or_needs_review`: Ambiguous units, conflicting labels vs file contents, or domain ambiguity requiring researcher confirmation.
