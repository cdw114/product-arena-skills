# Statistical Analysis & Evidence Report — `synthetic-interface-demo-001`

- **Status**: `completed` | **Analysis Mode**: `confirmatory` (pre-specified confirmatory plan)
- **Engine**: `sci-stats-interpreter` v`3.1.2` | Math backend: `scipy` | Python `3.12.14`
- **Settings**: `alpha=0.05` | `seed=42` | `bootstrap=1000`
- **Primary Source**: `/tmp/illustrative_path` (SHA-256: `7ad7af4498fce95a23f9ff7b69fc2e329141cdd006b5579d7a6f3fc69eb2ff20`, raw rows: `18`)

## 0. Executive Evidence Summary (核心统计证据总览)

- **`primary_yield_comparison`** (`p_value=5.045349e-12`, robustness=`robust`): Using Welch's t-test, there is statistically discernible evidence of a difference in reaction_yield_mg between catalyst_A and control (p = 5.05e-12 (<0.0001), alpha = 0.05; mean difference (catalyst_A - control) = 24.826389 mg (95% CI [22.12512, 27.527658]), Hedges' g = 9.036321 (large (>=0.8, Cohen convention), 95% CI [5.685965, 12.363447])).

> **Methodological Guardrails**: Sample SD uses denominator `n - 1`; quantiles use Hyndman-Fan Type 7 linear interpolation; mean CIs use the Student-t distribution (`df = n - 1`). Two-sided Mann-Whitney U and Kruskal-Wallis H detect distribution or rank-sum differences (significance does not automatically prove first-order stochastic dominance, and reflects a pure location/median shift only under similar distribution shapes); paired Wilcoxon targets the symmetry center of paired differences. Missingness mechanism (MCAR/MAR/MNAR) cannot be identified from observed values alone (zero-imputation is strictly prohibited). `p < alpha` is not proof of causation or practical efficacy; `p >= alpha` is not proof of zero effect; a 95% parameter CI is not a 95% range of individuals.

## 1. Data Quality Audit & Cleaning Ledger (数据字典、字段单位与清洗审计)

- **Row Flow**: Raw `18` rows → Primary cleaned view `18` rows (dropped duplicates in primary: `0`; exact-deduplicated sensitivity view: `17` rows).
- **Duplicate Policy**: Auto policy without unique record ID column: detected 1 exact duplicate feature rows. Retained in primary table to avoid blindly deleting valid measurement replicates (e.g., identical physical specimens/batches), AND exported deduplicated variant for mandatory sensitivity analysis.
- **Invalid Numeric Text Tokens**: `1` (recoded to `NA` with row-level audit trail in `audit/row_quality_audit.csv`; **never zero-imputed**).
- **Out-of-Range Flags**: `0` | **Recorded Cell Changes**: `1` | **Raw Snapshot**: `evidence/raw_snapshot.csv`.
- **Derived / Binned Columns**: `[{"name": "yield_ratio", "kind": "ratio", "unit": "mg/mg", "n_valid": 17, "n_missing": 1, "status": "ok"}]`

| Column | Role | Unit | Unit Source | Valid N | Missing N (%) | Tail Candidates (1.5×IQR / MAD) |
|---|---|---|---|---:|---:|---:|
| `batch_group` | categorical | N/A (non-quantitative) | not_applicable | 18 | 0 (0.00%) | — |
| `reaction_yield_mg` | numeric | mg | data_dictionary (/tmp/illustrative_path | 17 | 1 (5.56%) | 0 / 0 |
| `feed_mass_mg` | numeric | mg | data_dictionary (/tmp/illustrative_path | 18 | 0 (0.00%) | 0 / 0 |
| `temp_C` | numeric | degC | data_dictionary (/tmp/illustrative_path | 18 | 0 (0.00%) | 0 / 0 |
| `yield_ratio` | numeric | mg/mg | derived_formula | 17 | 1 (5.56%) | — |

## 2. 数据库结构与查询审计

- 本次输入为平面文本表（CSV/TSV/JSON），未涉及 SQLite 数据库连接或 SQL 查询；字段类型与单位口径已于第 1 节审计。
- **多数据源发现与核查**: `{"sqlite_files_found": [], "tabular_files_found": ["synthetic_catalyst_study.csv"], "dictionary_files_found": ["data_dictionary.json"], "material_json_found": null, "artifact_workorders_found": [], "selected_source": "/tmp/illustrative_path", "selected_sql_object": null, "cross_source_checks": [], "secondary_sources": []}`
- **任务书关键词引导 (`task.md`)**: 优先关注字段 `['batch_group', 'reaction_yield_mg', 'feed_mass_mg', 'yield_ratio']` | 识别分析意图 `['group_comparison']`

### 2.1 全局数值变量描述统计总表

| 变量 | 单位 | 有效 N | 缺失 % | 均值 ± SD | 均值 95% CI | 中位数 [Q1, Q3] (IQR) | 偏度 | Shapiro-Wilk p | 推荐口径 |
|---|---|---:|---:|---|---|---|---:|---:|---|
| `reaction_yield_mg` | mg | 17 | 5.56% | 154.205882 ± 13.020631 | [147.511292, 160.900473] | 161.9 [141.0, 165.8] (24.8) | -0.116486 | 0.0022781 | `median_iqr` |
| `feed_mass_mg` | mg | 18 | 0.00% | 199.805556 ± 1.214361 | [199.201668, 200.409443] | 200.0 [199.0, 200.5] (1.5) | -0.152207 | 0.86900923 | `mean_sd` |
| `temp_C` | degC | 18 | 0.00% | 65.0 ± 0.137199 | [64.931773, 65.068227] | 65.0 [64.925, 65.1] (0.175) | -0.614983 | 0.14878361 | `mean_sd` |
| `yield_ratio` | mg/mg | 17 | 5.56% | 0.771524 ± 0.062609 | [0.739334, 0.803715] | 0.813568 [0.705, 0.829] (0.124) | -0.124234 | 0.0005471 | `median_iqr` |

### 2.2 分类变量频数分布（含 Wilson 95% CI）

- **`batch_group`** (有效 N=18, 缺失=0, 类别数=2): `catalyst_A`: 9/18 (50.0%, CI [0.29031, 0.70969]), `control`: 9/18 (50.0%, CI [0.29031, 0.70969])

## 3. Inferential Results, Assumptions, Effect Sizes & CIs (统计分析、假设检验、效应量与置信区间)

### 3.1 primary_yield_comparison (`two_independent_groups`)

- **核心结论**: Using Welch's t-test, there is statistically discernible evidence of a difference in reaction_yield_mg between catalyst_A and control (p = 5.05e-12 (<0.0001), alpha = 0.05; mean difference (catalyst_A - control) = 24.826389 mg (95% CI [22.12512, 27.527658]), Hedges' g = 9.036321 (large (>=0.8, Cohen convention), 95% CI [5.685965, 12.363447])).
- **方法选择依据 (假设驱动决策链)**:
  - Groups are practically normal, homoscedastic, and balanced -> routing to Welch's t-test (modern robust default; Student's t-test and Mann-Whitney U reported alongside for verification).
- **明确否决的常见误用检验**:
  - 否决 `Paired t-test / Wilcoxon signed-rank test`：Observations come from independent groups without subject-level pairing.
  - 否决 `Student's equal-variance pooled t-test (as unconditional default)`：Welch's t-test preserves Type I error without relying on fragile equal-variance assumptions (Student's t is still reported alongside for transparency).

| 组别/变量 | 有效 N | 缺失 N | 均值 ± SD | 95% CI (均值) | 中位数 [Q1, Q3] (IQR) | Shapiro-Wilk p | 推荐汇总口径 |
|---|---:|---:|---|---|---|---|---|
| `catalyst_A` | 9 | 0 | 165.888889 ± 2.639339 | [163.860113, 167.917665] | 165.8 [164.2, 167.3] (3.1) | 0.96141887 | `mean_sd` |
| `control` | 8 | 1 | 141.0625 ± 2.575676 | [138.909181, 143.215819] | 140.55 [139.35, 142.75] (3.4) | 0.88737674 | `mean_sd` |

- **主检验结果**: `Welch's t-test` | 关键统计量: `{"t": 19.606923, "df": 14.8475, "p_value": 5.045349e-12}`
- **CI 与 p 值一致性核查**: Consistent: 95% CI [22.13, 27.53] excludes null=0.0 and p=5.05e-12 (<0.0001) < 0.05.
- **效应量与置信区间**: `{"direction": "catalyst_A - control", "unit": "mg", "mean_difference": {"estimate": 24.826389, "ci95": [22.12512, 27.527658], "ci95_welch": [22.12512, 27.527658], "ci95_student_pooled": [22.1234, 27.529378], "unit": "mg"}, "hedges_g_welch": {"estimate": 9.036321, "cohens_d_uncorrected": 9.520409, "ci95_noncentral_t": [5.685965, 12.363447], "ci95_analytic_hedges_olkin": [5.853125, 12.219516], "ci95_bootstrap": [7.428215, 14.386059], "magnitude": "large (>=0.8, Cohen convention)", "ci_method": "Satterthwaite-approximate noncentral-t inversion (SciPy CDF root or stdlib Johnson-Welch approximation) + stratified bootstrap"}, "hedges_g_pooled": {"estimate": 9.028976, "ci95_noncentral_t": [5.696261, 12.33831], "ci95_analytic_hedges_olkin": [5.848136, 12.209817], "magnitude": "large (>=0.8, Cohen convention)", "ci_method": "Pooled noncentral-t numerical inversion with J(df) small-sample factor (stdlib fallback uses Johnson-Welch approximation)"}, "glass_delta_ref_group2": 9.638785, "cliffs_delta": {"estimate": 1.0, "ci95_bootstrap": [1.0, 1.0], "magnitude": "large (>=0.474, Romano convention)"}, "rank_biserial_r": 1.0, "hodges_lehmann_shift": {"estimate": 24.85, "ci95_order_statistic": [22.0, 27.8], "ci95_bootstrap": [22.24875, 27.0], "unit": "mg", "order_stat_method": "asymptotic_normal_rank_approximation"}}`
- **敏感性分析与稳健性结论 (`robust`)**: Evaluated sensitivity checks (alternative_method_same_data, exact_duplicates_removed) agree in significance decision at alpha=0.05 (not triggered on this dataset: outliers_excluded).
- **统计显著性与实际意义区分**: Statistical significance (p < alpha) reflects incompatibility with the null hypothesis under stated assumptions, NOT proof of causal efficacy or domain importance; judge practical relevance using the reported effect size and 95% CI bounds in original units.
- **置信区间防误读提示**: The 95% confidence interval reflects precision of the estimated parameter under repeated sampling, NOT the interval containing 95% of individual observations.

### 3.M 多变量两两相关性矩阵与多重校正摘要 (Holm & BH-FDR)

- 覆盖 `4` 个数值变量、共 `6` 对两两关系；以下列出按 `|Spearman ρ|` 排序的 Top 10 关联对（同时附 Pearson r 与双重多重校正 p 值）：

| 变量 1 | 变量 2 | N | Pearson r (p_Holm) | Spearman ρ (p_Holm) | BH-FDR p (Spearman) |
|---|---|---:|---|---|---|
| `reaction_yield_mg` | `yield_ratio` | 17 | 0.997971 (1.393362e-18) | 0.98773 (9.85227e-13) | 9.85227e-13 |
| `reaction_yield_mg` | `feed_mass_mg` | 17 | 0.559318 (0.07830876) | 0.76548 (0.0017096) | 0.00102576 |
| `feed_mass_mg` | `yield_ratio` | 17 | 0.505634 (0.11518119) | 0.72565 (0.00390552) | 0.00195276 |
| `feed_mass_mg` | `temp_C` | 18 | 0.706127 (0.0052816) | 0.678993 (0.00583317) | 0.00291659 |
| `reaction_yield_mg` | `temp_C` | 17 | 0.33346 (0.38175864) | 0.505592 (0.0768242) | 0.04609452 |
| `temp_C` | `yield_ratio` | 17 | 0.291699 (0.38175864) | 0.405738 (0.10612204) | 0.10612204 |

## 4. 图表选择依据与可视化产物

- 本次分析无可用数值/分类绘图数据或绘图已显式跳过。

## 5. 异常说明、不确定性与需人工确认事项（三分法显式说明）

### 5.1 材料与数据缺失说明 (`missing_materials`)
- 字段 `reaction_yield_mg` 缺失 `1` 条（`5.5556%`，级别 `moderate_gt_5pct`）：Retained as NA (zero-imputation strictly forbidden); complete-case analysis applied.
- 字段 `yield_ratio` 缺失 `1` 条（`5.5556%`，级别 `derived_partial_na`）：Retained as NA (zero-imputation strictly forbidden); complete-case analysis applied.
- **[unparseable_dirty_tokens]** 1 non-numeric dirty text tokens in numeric columns converted to NA with audit trail.

### 5.2 无法判断与需人工确认事项 (`cannot_determine`)
- **[duplicate_records]** 1 exact duplicate rows found with no unique record-ID column. → 处置方式：Confirm whether identical rows are legitimate independent replicates or ingestion duplicates; sensitivity analysis compares both versions.

### 5.3 运行与查询失败说明 (`execution_failures`)
- 无数据源读取失败、无 SQL 查询报错或脚本执行异常。

### 5.4 适用边界与不适用声明
- 本结果仅覆盖数据清洗审计、描述统计、假设驱动推断统计、效应量、置信区间与结果解读。
- 不负责实验方案设计、前瞻性样本量估算或因果机制推断；观察性数据相关性不等同于因果关系。
- 若需异地复算，可在任意目录直接运行 `python3 -B <output_dir>/reproduce_analysis.py` 并在同版本 Python 环境下核验 `stats_summary.json` 与 `cleaning_audit.json`。
