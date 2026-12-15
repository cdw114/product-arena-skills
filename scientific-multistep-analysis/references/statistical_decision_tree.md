# Statistical Decision Tree, Assumption Gates & Sensitivity Protocol

`stage3_stats.py` enforces **assumption-gated statistical selection**: every inferential test first verifies sample size, variance, normality, and homogeneity of variance, logs the exact assumption test outputs, chooses the appropriate primary test, and reports effect sizes + multiple-testing adjustments.

## 1. Assumption Checks (Run Before Selecting Primary Test)

1. **Sample Size & Zero-Variance Gate**:
   - Require `n >= 2` per group for variance estimation; require `min_group_n >= 6` before trusting parametric normality tests.
   - Any group or variable with `sd == 0` triggers `zero_variance` flagging and routes away from tests dividing by variance (no `ZeroDivisionError`).
2. **Normality Gate (`alpha = 0.05`)**:
   - **SciPy backend** (`scipy.stats.shapiro` for `3 <= n <= 5000`): passes when `p >= 0.05`.
   - **Pure-stdlib fallback**: Jarque-Bera `chi2(2)` test (`p >= 0.05`) combined with shape gate (`|skewness| <= 2.0` and `|excess_kurtosis| <= 4.0`). Small-`n` caveats (`n < 20`) are automatically recorded in `uncertainty`.
3. **Homogeneity of Variance Gate (`alpha = 0.05`)**:
   - **Brown-Forsythe test** (median-centered Levene's test) — robust to moderate skewness. Passes when `p >= 0.05`.

## 2. Test Routing Decision Matrix

| Analysis Scenario | Assumptions Passed | Selected Primary Test | Companion / Benchmark Reported | Primary Effect Size |
|---|---|---|---|---|
| **2 independent groups** | Normal + Equal var + `min_n >= 6` | **Student's t-test** | Welch's t + Mann-Whitney U | Hedges' g (+ Cohen's d, 95% CI diff) |
| **2 independent groups** | Normal + Unequal var + `min_n >= 6` | **Welch's t-test** | Student's t + Mann-Whitney U | Hedges' g (+ 95% CI diff) |
| **2 independent groups** | Non-normal OR `min_n < 6` OR zero-var | **Mann-Whitney U** | Student's t + Welch's t | Rank-biserial correlation `r_rb` |
| **>= 3 independent groups** | All normal + Equal var + `min_n >= 6` | **One-Way ANOVA (F)** | Welch ANOVA + Kruskal-Wallis H | Omega-squared `omega^2` (+ `eta^2`) |
| **>= 3 independent groups** | All normal + Unequal var + `min_n >= 6` | **Welch's ANOVA** | One-Way ANOVA + Kruskal-Wallis H | Omega-squared `omega^2` |
| **>= 3 independent groups** | Any non-normal OR `min_n < 6` OR zero-var | **Kruskal-Wallis H** | One-Way ANOVA + Welch ANOVA | Epsilon-squared `epsilon^2` |
| **Post-hoc pairwise (>= 3 groups)** | Parametric omnibus vs Non-parametric | Pairwise **Welch's t** vs **Mann-Whitney U** | Both **Holm-Bonferroni** & **BH-FDR** adjusted p-values | Hedges' g vs Rank-biserial `r_rb` |
| **Continuous vs Continuous** | Both normal vs Non-normal | **Pearson r** (w/ 95% CI) vs **Spearman rho** | Both Pearson & Spearman reported + Holm/BH-FDR across pairs | `r` / `rho` |
| **Continuous response ~ predictors** | `n > p + 1`, non-singular `X^T X` | **OLS Linear Regression** | `R^2`, `Adj-R^2`, `RMSE`, `MAE`, `F`, coef `SE/t/p/95%CI` | Residual normality, **VIF**, **Cook's D > 4/n** |
| **Categorical vs Categorical** | All expected counts >= 5 vs sparse `2x2` | **Pearson Chi-square** vs **Fisher's Exact (2x2)** | Min expected cell count & sparsity warning | Cramér's V |

## 3. Declarative `analysis_plan.json` Schema

When `task.md` specifies exact research questions, write `/app/work/analysis_plan.json` and pass `--plan`:

```json
{
  "alpha": 0.05,
  "group_comparisons": [
    {"group_col": "species", "value_col": "petal_length"}
  ],
  "correlations": [
    {"col_x": "cement", "col_y": "compressive_strength"}
  ],
  "regressions": [
    {"target": "compressive_strength", "features": ["cement", "water", "age"]}
  ],
  "categorical_tests": [
    {"col_a": "treatment", "col_b": "outcome_pass"}
  ]
}
```

If `--plan` is omitted, `stage3_stats.py` infers a sensible default plan from column types and cardinalities.

## 4. Raw-vs-Cleaned Sensitivity Check

Always pass `--raw-input <original_file>` AND `--cleaning-audit /app/work/stage2_cleaning_audit.json` to `stage3_stats.py` whenever Stage 2 renamed columns, converted units, dropped rows, imputed missing values, or clipped outliers. Stage 3 automatically reverse-maps renamed Stage 2 columns (`column_mapping`) back to their raw column names (with unambiguous normalized-name fallback), re-runs primary group comparisons and top correlations on the uncleaned raw data, and emits `sensitivity_checks`:
- `conclusion_stable: true` confirms cleaning did not reverse significance at `alpha = 0.05` or correlation direction.
- `conclusion_stable: false` MUST be highlighted prominently in the report's Uncertainty & Limitations section so the researcher knows whether raw anomalies or cleaning decisions drove the result.
- If a clean column (such as a newly derived column) cannot be mapped to raw input, Stage 3 explicitly logs a `SENSITIVITY_COLUMN_UNMAPPED` warning rather than silently skipping.

Note on OLS predictors: `analyze_ols_regression` automatically screens out zero-variance/constant predictors before inverting `X^T X`, logs a `ZERO_VARIANCE_COLUMN` warning with `excluded_constant_features`, and fits the remaining non-constant predictors cleanly.
