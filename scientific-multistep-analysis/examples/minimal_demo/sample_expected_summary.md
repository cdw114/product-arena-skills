# Illustrative Expected Output Summary (Synthetic Demo Only / 合成示意输出，非正式案例结果)

> **重要声明 / Label**：本文档仅为 19 行合成示例 `examples/minimal_demo/sample_experiment.csv` 的**示意输出结构，绝非官方正式评测案例结果**。  
> This is an **illustrative example output** for the 19-row synthetic `examples/minimal_demo/sample_experiment.csv` dataset. Actual numbers on any user or Harbor case must always be computed live by Stages 0–5.

## Expected Stage Progression
1. **Stage 1 (`stage1_profile.json`)**:
   - Detects 19 raw rows, 5 columns, `detected_unit: "C"` on `Temp (C)`, fuzzy dictionary match `Temp (C) -> temperature_c`, 1 missing cell in `yield_pct` (`S10`), 1 exact duplicate extra row (`S06`, raw indices `[5, 6]`), and 1 out-of-range value (`S17`, `yield_pct = 145.0 > 100`).
2. **Stage 2 (`stage2_cleaning_audit.json`)**:
   - Step 2.1 renames `Temp (C) -> temperature_c`.
   - Step 2.3 imputes `S10` missing `yield_pct` with median (recorded explicitly in `imputations`).
   - Step 2.4 removes 1 exact duplicate (`19 -> 18` rows).
   - Step 2.5 removes 1 physically impossible `yield_pct = 145.0` row (`18 -> 17` rows; retention `89.47%`).
3. **Stage 3 (`stage3_stats.json` + `metrics_ledger.json`)**:
   - Evaluates normality and Brown-Forsythe variance homogeneity across `CatA` (`n=6`), `CatB` (`n=6`), and `CatC` (`n=5`).
   - Routes `yield_pct` and `selectivity_pct` by `catalyst_group` to `kruskal_wallis` (since `CatC` has `min_group_n = 5 < 6`), reporting Kruskal-Wallis `H`, `p`-value, `epsilon^2`, and pairwise Mann-Whitney `U` post-hoc tests with Holm-Bonferroni & BH-FDR corrections.
   - Runs raw-vs-cleaned sensitivity comparison (`sensitivity_checks`).
4. **Stage 4 (`figure_manifest.json` + `figures/*.svg` / `*.png`)**:
   - Renders group distribution boxplot+jitter figures and scatter+OLS trendline bound to `cleaned_data.csv` SHA-256 and `metrics_ledger.json`.
5. **Stage 5 (`analysis_report.md` + `stage5_audit_report.json` + `result.json`)**:
   - Back-fills all `{{M:...}}` placeholders deterministically, passes `audit_passed: true` with `0` unresolved placeholders and `0` row-count or figure-source drift, and emits `reproduce_analysis.py` + `result.json`.
