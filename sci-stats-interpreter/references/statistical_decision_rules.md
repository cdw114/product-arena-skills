# Statistical Decision Rules, Estimator Definitions & Chart Matrix

This reference documents the deterministic decision rules executed by `scripts/data_audit.py`, `scripts/stats_engine.py`, `scripts/auto_suite.py`, and `scripts/chart_engine.py`. Every analysis emits a machine-readable `decision_trace` and `selection_mode` (`assumption_routed` vs `explicit_requested`).

---

## 1. Data-Quality & Provenance Gates (Pre-Inference)

| Scenario | Audit Mechanism | Default Policy | Hard Prohibition |
|---|---|---|---|
| **Missing & Sentinel Values** | Standard missing tokens (`""`, `NA`, `N/A`, `NaN`, `null`, `?`, `missing`, `-`, `.`, `Inf`), dictionary `missing_codes`, plus `>10 IQR` extreme sentinel detector (e.g., `-999`, `9999`) | Keep as `NA`; report per-column and per-group `n_valid`, `n_missing`, `missing_pct`; flag undeclared sentinels in `human_confirmation_required` (pass `--missing-sentinels` once confirmed); write row-level flags to `audit/row_quality_audit.csv` | **Never replace missing values with `0`**; never assume MCAR/MAR/MNAR can be proven from observed data alone |
| **Dirty Text & SQLite Affinity** | Read-only SQLite `SELECT typeof(col), COUNT(*)` audit; unparseable text in numeric columns logged to `unparseable_records` | Convert dirty numeric strings to `NA` with row/column `change_records`; save untouched `evidence/raw_snapshot.csv` | Never coerce invalid text to `0` or silently drop rows |
| **Units & Mixed SI Scales** | Precedence: Data dictionary / SQLite metadata / `case.json` `units` > header unit (`(MPa)`, `_cm`) > inline cell unit (`12 mg`, `5000 ug`) | Normalize unambiguous same-dimension SI units with recorded conversion factor; mark missing or incompatible units `unspecified (requires human confirmation)` | Never invent or guess unstated physical units |
| **Duplicate Records** | Separate primary-key ID duplicates (identical vs conflicting values) from ID-free exact full-row duplicates | With ID: drop identical duplicates with audit log, flag conflicting IDs for human review. Without ID (e.g., UCI Iris `bezdek` / Concrete measurement replicates): retain in primary view (`cleaned_data.csv`) and export `cleaned_data_deduplicated.csv` for mandatory sensitivity comparison | Never blindly drop ID-free identical feature vectors without provenance justification |
| **Outliers / Tail Candidates** | Dual screening: Tukey fences (`1.5×IQR` mild / `3.0×IQR` extreme) + robust modified Z-score (`MAD > 3.5`, zero-MAD guarded) + dictionary `valid_range` | Retain in primary analysis (`flag_and_retain`) and automatically run outlier-excluded sensitivity comparison | Never silently delete distribution-tail observations |

---

## 2. Exact Descriptive Estimator Definitions

- **Sample standard deviation (`sd_ddof1`)**: Unbiased sample variance denominator $n - 1$.
- **Quantiles (`p5`..`p95`, `q1`, `median`, `q3`, `iqr`)**: Hyndman–Fan Type 7 linear interpolation; median 95% CI via deterministic percentile bootstrap.
- **Mean 95% CI (`mean_ci`)**: Student-$t$ interval $\bar{x} \pm t_{1-\alpha/2,\, n-1} \cdot s/\sqrt{n}$ (estimates population mean precision, **not** individual observation spread).
- **Normality diagnostics**: Shapiro–Wilk ($3 \le n \le 5000$) cross-checked with D'Agostino–Pearson omnibus $K^2$ ($n \ge 20$), sample skewness $G_1$, and excess kurtosis $G_2$. At large $n > 200$, practical normality holds when $|G_1| < 2$ and $|G_2| < 7$ (CLT regime, while non-parametric sensitivity is still reported alongside).

---

## 3. Inferential Routing, Effect Sizes & Multiplicity

- **Confirmatory vs. Exploratory Mode**:
  - `confirmatory`: Triggered when `case.json`, `material.json`, or `--plan` specifies explicit `analysis_plan` operations (or `--plan-patch` sets `"replace_analyses": true`). If an explicit method (`requested_method`) is requested, it is honored as primary (`selection_mode="explicit_requested"`) while assumption checks and the assumption-routed counterpart are reported alongside.
  - `exploratory`: Triggered during automatic screening (`auto-suite` without an embedded `analysis_plan`, including when standalone `group_order` is supplied only to order contrasts). In addition to within-test post-hoc control, familywise **Holm–Bonferroni** and **Benjamini–Hochberg FDR** adjusted $p$-values are computed across all screened primary tests.

| Study Design | Assumption Diagnostics | Assumption-Routed Primary Test | Matched Effect Sizes & 95% CIs | Multiplicity & Caveats |
|---|---|---|---|---|
| **2 Independent Groups** | Per-group $n \ge 2$, zero-variance check, Shapiro–Wilk (+ $K^2$), Brown–Forsythe Levene + Fligner–Killeen, variance ratio | Practical normality $\to$ **Welch's $t$-test** (Student's pooled $t$ & Mann–Whitney $U$ alongside); non-normal / zero-var $\to$ **Mann–Whitney $U$** (exact DP for small untied $n$) | Raw mean diff + Welch/Student 95% CI; **Hedges' $g$** (exact **noncentral-$t$ inversion CI** + Hedges–Olkin & bootstrap CIs); **Cliff's $\delta$** + bootstrap CI; rank-biserial $r$; **Hodges–Lehmann shift** (**Bauer order-statistic CI** + bootstrap CI) | Respects `group_order`; Mann–Whitney tests stochastic dominance, not median equality unless shapes match |
| **2 Paired Conditions** | Complete pair count, dropped incomplete pairs; normality tested on **within-pair differences $d_i = x_{1i} - x_{2i}$** | Normal $d_i$ $\to$ **Paired $t$-test**; non-normal / zero-var $\to$ **Wilcoxon signed-rank** (exact half-integer DP for $n \le 25$, explicit zero-diff count) | Mean paired diff + Student-$t$ 95% CI; **Cohen's $d_z$** (exact **noncentral-$t$ CI** + bootstrap CI); Hedges' $g_{\text{av}}$; matched rank-biserial $r$; **Hodges–Lehmann pseudomedian** + bootstrap CI | Never apply independent 2-sample tests to paired rows |
| **$k \ge 3$ Independent Groups** | Per-group $n \ge 2$, zero-variance, Shapiro–Wilk, Brown–Forsythe Levene + Fligner–Killeen | Normal & homoscedastic $\to$ **Classic One-Way ANOVA + Tukey–Kramer HSD**; normal & heteroscedastic $\to$ **Welch's ANOVA + Games–Howell**; non-normal / zero-var $\to$ **Kruskal–Wallis $H$ + Dunn's test** | $\eta^2$, less-biased **$\omega^2$** (+ bootstrap CI), Kruskal–Wallis **$\epsilon^2$** (+ bootstrap CI) & $\eta^2_H$; pairwise Hedges' $g$ or Cliff's $\delta$ + Hodges–Lehmann shift | Tukey / Games–Howell studentized-range $q$; Dunn reports both **Holm** and **BH-FDR**; non-significant omnibus flags post-hoc as non-confirmatory |
| **Bivariate & Matrix Correlation** | Complete pairs $n \ge 3$, zero-variance, marginal normality/skewness | Both practically normal $\to$ **Pearson $r$**; skewed/outliers $\to$ **Spearman $\rho$** (with **Kendall $\tau_b$**) | Pearson $r$ (Fisher-$z$ 95% CI) & $r^2$; Spearman $\rho$ (bootstrap 95% CI); Kendall $\tau_b$ | Full pairwise matrix applies **Holm** and **BH-FDR** across all $\binom{p}{2}$ pairs |
| **Multiple / Simple OLS** | Complete cases $n > p + 2$, rank/collinearity guard, residual Shapiro–Wilk, **Breusch–Pagan heteroscedasticity**, **VIF**, **Cook's $D$** | Multivariable OLS; Breusch–Pagan $p < \alpha$ automatically promotes **HC3 heteroscedasticity-consistent SE & 95% CI** over classical SE (both reported) | $R^2$, Adjusted $R^2$, $F(\text{df}_1, \text{df}_2)$, RMSE; raw slope $B$ (with units) + 95% CI + standardized $\beta$ | Flags $\text{VIF} > 5$ instability and $\text{Cook's } D > 4/n$ influential points |
| **$R \times C$ Contingency** | Expected cell counts ($E_{ij} < 5$ share, $E_{ij} < 1$, observed zero cells in $2 \times 2$) | $2 \times 2$ with $E_{\min} < 5$ or $n < 40$ $\to$ **Fisher's exact test**; otherwise **Pearson $\chi^2$** (attaching `fisher_exact_supplement` whenever a $2 \times 2$ observed zero cell occurs) | **Cramér's $V$** (raw + Bergsma bias-corrected + bootstrap CI); $2 \times 2$ **Odds Ratio** (Woolf / Haldane-0.5 CI) & **Risk Difference**; row proportions with **Wilson 95% CIs** | Never use continuous $t$/ANOVA on nominal count tables |

---

## 4. Chart Selection Matrix (`300 DPI` PNG + SVG + PDF, CJK-Safe)

| Design | Selected Chart | Explicitly Rejected Chart | Mandatory Annotations |
|---|---|---|---|
| 2 or $k$ Independent Groups | Boxplot + jittered observations + mean ± 95% CI diamond (bulk-zoom banner if extreme sentinels exist) | Dynamite bar + SE plot (hides skew, bimodality, outliers, and sample size) | Physical units, per-group $n$, primary test & $p$, robustness verdict |
| Paired Two Conditions | Paired slopegraph connecting within-subject pairs + mean trajectory | Unpaired side-by-side bars (destroys within-pair covariance) | Complete pair count $n$, paired test & $p$, units |
| Bivariate Correlation | Scatterplot + fitted trend line | Dichotomized median-split bar chart | $x/y$ units, $n$, $r$ or $\rho$, $p$ |
| Multiple OLS | Observed vs. Predicted diagnostic plot | Single $R^2$ bar without residual spread | $R^2$, Adj-$R^2$, $F$, $p$, outcome units |
| Pairwise Correlation Matrix | Diverging Spearman $\rho$ heatmap | Unordered raw text dump | Feature labels, cell coefficients, pair count |
| Categorical Contingency | Grouped proportion plot + Wilson 95% CI error bars + `count/total` labels | 3D pie chart (distorts area perception, hides uncertainty) | Numerator/denominator counts, test & Cramér's $V$ |
