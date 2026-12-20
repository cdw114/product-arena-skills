# 统计分析与结果解读报告模板 (`{{case_id}}`)

- **运行状态 (Status)**: `{{status}}`
- **数据来源与快照**: `{{source_path}}` (SHA-256: `{{sha256}}`, 原始样本量 $N = {{raw_row_count}}$)
- **运行环境与复现参数**: Python `{{python_version}}` | 数学后端 `{{backend_mode}}` | Seed = `{{seed}}` | $\alpha = {{alpha}}$

---

## 1. 数据字典、字段单位与清洗审计

- **样本量流转**: 原始 `{{raw_n}}` 行 → 主分析清洗表 `{{cleaned_n}}` 行（剔除重复 `{{dropped_dup_n}}` 行；完全去重对照 `{{dedup_n}}` 行）
- **清洗规则摘要**: 缺失值绝不填 0；异常值经 Tukey IQR 与 MAD 双法标注并默认保留于主分析；单位仅依据字典/明确 SI 换算。

| 字段 | 类型 | 单位 | 单位来源 | 有效 N | 缺失 N (%) | 异常值 (IQR / MAD) |
|---|---|---|---|---:|---:|---:|
| `{{col}}` | `{{type}}` | `{{unit}}` | `{{unit_source}}` | `{{n_valid}}` | `{{n_missing}}` (`{{missing_pct}}%`) | `{{iqr_n}}` / `{{mad_n}}` |

---

## 2. 数据库结构与查询审计（如适用）

- 数据库文件：`{{db_path}}` | SQLite 版本：`{{sqlite_version}}`
- `typeof()` 存储类异常：`{{type_affinity_anomalies}}`
- 执行 SQL 与返回行数：`{{sql_query}}` → `{{row_count}}` 行（失败或 0 行时如实说明）

---

## 3. 描述统计与前置假设检验

- **正态性核查**：各组 Shapiro-Wilk ($W, p$)、偏度 ($G_1$)、超额峰度 ($G_2$) 及大样本实用正态判断。
- **方差齐性核查**：Brown-Forsythe Levene 检验（`center=median`）$F(df_1, df_2), p$ 与最大/最小方差比。
- **方法决策链**：依据上述假设检验结果选择主检验，绝不事后挑选最小 $p$ 值。
- **明确否决的常见误用检验**：`{{rejected_methods}}`（如为何拒绝三组两两未校正 $t$ 检验或异方差下的等方差检验）。

---

## 4. 推断统计、效应量、置信区间与多重比较

- **主检验**：`{{primary_test}}`，统计量 = `{{stat}}`，自由度 = `{{df}}`，双侧 $p = {{p_value}}$
- **效应量与方向**：`{{effect_size_name}}` = `{{estimate}}`（方向：`{{direction}}`，95% CI `[{{ci_low}}, {{ci_high}}]`，单位：`{{unit}}`）
- **CI 与 $p$ 值一致性核查**：`{{ci_p_consistency_note}}`
- **事后多重比较**（如 $k \ge 3$）：`{{posthoc_method}}` 校正后组对表
- **敏感性分析与稳健结论**：主方法 vs 备选非参数/参数方法、含异常值 vs 去异常值、去重前 vs 去重后 → 结论：`{{robustness_verdict}}`

---

## 5. 图表选择依据与可视化产物

- **所选图型与理由**：`{{recommended_chart}}` — `{{rationale}}`
- **否决方案**：`{{rejected_alternatives}}`
- **输出文件**：`{{figure_paths}}`

---

## 6. 结果解读、三分法异常说明与复现方式

- **科研结论表述**：明确区分统计显著性与实际效应大小，指出 95% CI 刻画总体参数估计精度而非个体取值范围。
- **材料与数据缺失说明 (`missing_materials`)**：`{{missing_materials}}`
- **无法判断与需人工确认事项 (`cannot_determine`)**：`{{cannot_determine}}`
- **运行与查询失败说明 (`execution_failures`)**：`{{execution_failures}}`
- **适用边界与异地复现方式**：切换工作目录运行 `python3 -B <output_dir>/reproduce_analysis.py` 可复算全部统计结果、契约值与终验检查。
