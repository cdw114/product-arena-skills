# Scientific Cleaning, Parity & Statistical Guardrails

## 1. Ingestion, Header Normalization & Row-Level SQLite Parity

- **Multi-encoding & mojibake**: Detects `UTF-8` (BOM/no-BOM), `UTF-16 LE/BE` (with post-decode NUL/control audit), `GB18030`, `Shift-JIS`, `Big5`, and `CP1252`; repairs common double-encoded scientific symbols (`Âµ`, `Â°`, `Â±`, `Ã—`) with logged `change_records`.
- **Messy raw headers**: Automatically strips all-blank trailing header cells (e.g. trailing commas), normalizes unnamed index columns (e.g. pandas `df.to_csv()` leading `,`) to `unnamed_<k>`, and disambiguates duplicate headers to `<col>__2`, recording all fixes in `header_fixes`.
- **Read-only SQLite & `compare_rows()`**: Opens databases with `?mode=ro` + `PRAGMA query_only=ON`, isolates broken views, audits per-column `typeof()` mixed storage classes, executes zero-fanout `LEFT JOIN`s onto unique lookup keys, and runs row-level `compare_rows()` parity across CSV/SQLite companions (normalizing unit-suffixed header names like `Petal_Width (cm)` ↔ `petal_width` and pinpointing exact differing row indices and cell values).

## 2. 10-Class Value Taxonomy, Exclusion Ledger & Denominator Provenance

- Strictly separates **`true_zero` (`0`)** ≠ **`not_detected` (`ND`)** ≠ **`below_lod` (`<0.05`, `<LOQ (0.05)`)** ≠ **`above_ulq` (`>1000`)** ≠ **`missing_explicit` (`""`, `NA`, `NULL`)** ≠ **`sentinel_numeric` (`-999`)** ≠ **`excel_error` (`#N/A`, `#DIV/0!`)** ≠ **`invalid_parse`** ≠ **`valid_*`**.
- **Zero-unit sentinel guard**: Rejects `0` as a sentinel unless `allow_zero_as_sentinel: true`.
- **Identifier exclusion**: Detects primary-key / monotonic ID columns (`mix_id`, `sample_id`, `id`, `unnamed_1`) and excludes them from descriptive means/SDs, group comparisons, correlations, and OLS.
- **Step-level lineage**: Emits `exclusion_ledger.json` (row removals and cell exclusions per step) and `denominator_provenance.json` (`n_raw`, `n_after_row_cleaning`, `n_valid`, `n_true_zero`, `n_censored`, `n_sentinel`, `n_missing`, `n_error_or_invalid` for every column).

## 3. Dual-Track Statistical Decision Tree & Sensitivity Guardrails

- **Normality & variance checks**: Shapiro-Wilk (`n >= 3`, non-zero variance) and Brown-Forsythe (`center="median"`). Singleton groups (`n < 2`) are excluded with explicit reporting.
- **Two groups**: Student `t` (normal + homoscedastic) or Welch `t` (normal + heteroscedastic) with Mann-Whitney `U` companion; Mann-Whitney `U` (non-normal / `n < 6` / zero variance in one group) with Welch `t` companion. Constant zero-variance columns across all groups are reported as `constant_no_variance` (`p_value: null`, not tested) rather than fabricating `p = 1.0`. Handles exact `U = 0` separation cleanly (`rank_biserial_r = ±1.0`, never `NaN`). When `scipy` is unavailable, runs honestly emit `descriptive_only_no_scipy` (`p_value: null`) and `status: "partial"`.
- **Three or more groups**: One-Way ANOVA / Welch ANOVA / Kruskal-Wallis with dual-track companion test and **Holm-Bonferroni + BH-FDR** adjusted pairwise comparisons (`pairwise_welch_t` or `pairwise_mann_whitney_u`) plus `hedges_g` / `rank_biserial_r` / `omega_squared` / `epsilon_squared`. Exact 1:1 confounded categorical grouping pairs (e.g., `batch_code` ↔ `curing_regime`) are automatically disclosed under `cannot_determine`.
- **OLS Regression**: Reports classic SE and **HC3 robust SE** using the actual leverage from a centered, scaled QR fit, standardized betas, VIF, Cook's D (`> 4/n`), categorical reference levels when categorical features are specified, and an exploratory refit when `max_cooks_d > 0.5` (retaining the full-sample model as primary). Exact fits, unit leverage and rank-deficient designs cannot supply the requested inference. Explicitly requested invalid or unestimable models are logged in `execution_failures` (`status: "partial"`) without silent substitution.
- **Empty-IQR & Non-Zero Rounding Guards**: Degenerate `IQR = 0` columns skip IQR flagging; `format_significant()` uses scientific notation for tiny non-zero values rather than printing `0.0000`. Derived columns store lossless IEEE-754 precision in `cleaned_data.csv` (rounding is applied only in display layers).
- **3-Way + Single-Row Direction-Flip Sensitivity**: Evaluates No-Outliers (IQR), Deduplicated, and unit-converted `<LOD/2` scenarios using the same comparison pair and reporting each scenario's `(n, method, statistic, delta, p_value)`. Separates `flagged_outlier_raw_rows` from individually verified single-row `driving_outlier_raw_rows`.

## 4. Single-Source Backfill & Independent Pure-Stdlib Verification

- **Single-source plots & deterministic SVG**: Every figure writes a sibling `figures/<id>.data.json` containing the exact plotted records (`raw_row_idx`, values/residuals) alongside 300-DPI PNG and deterministic SVG (`svg.hashsalt`, `svg.fonttype='none'`, CJK font fallback; Matplotlib `< 3.9` compatible; stdlib fallback labeled `fallback_summary_bar`).
- `metrics_ledger.json` uses canonical order-independent keys (`desc::<col>::mean`, `group::<group_col>::<value_col>::p_value`, `corr::<x>::<y>::spearman_rho`, `ols::<target>::r2`) back-filled via `{{M:...}}` placeholders (including optional `report.extra_files`).
- `scripts/verify_replay.py` independently audits stage hashes, published-vs-stage byte parity, double-precision (`rel_tol=1e-9`, `abs_tol=1e-10`) stdlib descriptive/group arithmetic, complete `denominator_provenance.json` coverage, point-by-point `figures/*.data.json` alignment against `cleaned_data_audited.csv` and OLS predictions, exact formatted `{{M:...}}` tokens, contract compliance (`delivery_ready`), and byte-exact replay across core outputs, `stats_results.json`, `result.json`, `report.md`, `*.data.json`, and `.svg`.
