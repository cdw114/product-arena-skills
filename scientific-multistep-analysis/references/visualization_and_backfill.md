# Scientific Visualization, Anti-Distortion & Deterministic Report Back-Fill

## 1. Chart Selection Matrix (Stage 4)

Choose chart types strictly by variable morphology and scientific intent — never use bare bar charts with arbitrary baselines to hide continuous distributions:

| Data Morphology | Scientific Question | Required Chart Type | Mandatory Annotations |
|---|---|---|---|
| Categorical (`k >= 2`) x Continuous | Group distribution & difference | **Boxplot + Jittered Observations + Mean Diamond** (`group_distribution_box_jitter`) | Per-group `n`, IQR definition, primary test name, statistic, `p`-value, effect size |
| Continuous x Continuous | Linear/monotonic trend | **Scatter + OLS Trendline** (`scatter_ols_trend`) | `n`, Pearson `r` & `p`, Spearman `rho` & `p`, axis labels with units |
| `>= 3` Continuous Variables | Pairwise correlation overview | **Annotated Correlation Heatmap** (`correlation_heatmap`) | Symmetric diverging scale `[-1, +1]`, exact numerical cell labels, `n` |

### Anti-Distortion Rules Enforced by `stage4_visualize.py`
1. **Single Source of Truth**: Plot directly from the exact Stage 2 cleaned CSV (`source_sha256` verified against Stage 3 in Stage 5 audit), and propagate post-cleaning converted physical units from `stage2_cleaning_audit.json -> column_units` onto axis labels/titles (e.g., `eta_mv [converted: V]`).
2. **Colorblind-Safe Palette**: Uses Okabe-Ito categorical colors (`#0072B2`, `#E69F00`, `#009E73`, `#D55E00`, `#CC79A7`, `#56B4E9`) and symmetric blue-white-vermilion diverging heatmaps.
3. **Explicit Uncertainty & Sample Size**: Every panel explicitly labels `n` and error-bar / box-whisker semantics in the title or footnote.
4. **Honest Renderer Provenance**: Uses `matplotlib` (300 DPI PNG + vector SVG, with automatic writable `MPLCONFIGDIR` fallback) whenever installed; falls back cleanly to pure-Python vector SVG if `matplotlib` is unavailable, recording `renderer: "stdlib_svg_fallback"` and `png_path: null` honestly.

## 2. Deterministic Report Back-Fill (`{{M:...}}`) & Zero-Drift Audit (Stage 5)

Never hand-copy floating-point statistics from terminal output into Markdown prose. Instead, bind numbers strictly to `metrics_ledger.json`:

### Placeholder Syntax
- `{{M:<metric_id>}}` — inserts canonical pre-formatted value from `metrics_ledger.json`.
- `{{M:<metric_id>:.2f}}` or `{{M:<metric_id>:.3e}}` — formats the exact numeric `value` with custom Python format specifier.

### Standard Metric ID Namespaces
- `dataset.analyzed_rows`, `dataset.column_count`
- `clean.raw_rows`, `clean.clean_rows`, `clean.dropped_rows`, `clean.retention_pct`
- `desc.<col>.n`, `desc.<col>.mean`, `desc.<col>.sd`, `desc.<col>.median`, `desc.<col>.iqr`, `desc.<col>.min`, `desc.<col>.max`
- `group.<val>_by_<grp>.primary_test`, `.primary_stat`, `.primary_p`, `.effect_name`, `.effect_value`, `.g_<level>.n|mean|sd|median`
- `corr.<x>_vs_<y>.n`, `.pearson_r`, `.pearson_p`, `.spearman_rho`, `.spearman_p`
- `ols.<target>.n`, `.r_squared`, `.adj_r_squared`, `.rmse`, `.mae`, `.f_stat`, `.f_p`
- `sensitivity.<key>.conclusion_stable`

### Automated Stage 5 Gatekeeper (`stage5_audit_report.json`)
`stage5_report_audit.py` exits with process code `2` and records `"audit_passed": false, "exit_code": 2` inside `stage5_audit_report.json` if ANY of the following occur (always check `audit_passed == true` in `stage5_audit_report.json` as the primary machine-readable gate across shell wrappers):
1. `UNRESOLVED_METRIC_PLACEHOLDER`: Any `{{M:...}}` token failed to resolve against `metrics_ledger.json`.
2. `ROW_COUNT_DRIFT`: Stage 2 `clean_row_count !=` Stage 3 `row_count`.
3. `FIGURE_SOURCE_OR_METRIC_DRIFT`: Any figure's `source_sha256` differs from Stage 3's dataset SHA-256, references a non-existent metric ID, or has a missing/empty file.
4. `SECRET_LEAK_DETECTED`: Credential or token regex match in report or `result.json`.
5. `CONTRACT_MISSING_FIELDS`: Required `output_contract` field or `case_id` absent from `/app/output/result.json`.
