---
name: sci-stats-interpreter
description: 面向科研表格与 SQLite 数据库的端到端统计分析与结果解读 Skill：先审计数据字典、单位、SQLite 存储类、缺失值、疑似哨兵、重复记录与异常值并留痕清洗，再基于正态性与方差齐性等前置假设自动路由描述统计、推断检验（Welch/Student t、Mann-Whitney、配对 t/Wilcoxon、ANOVA/Welch ANOVA/Kruskal-Wallis 及 Tukey/Games-Howell/Dunn 多重校正、相关与多元 OLS+HC3+VIF、卡方/Fisher 精确检验）、匹配效应量与 95% 置信区间、敏感性稳健矩阵、可视化图表与科研可读解读，输出符合 output_contract 且可一键复跑的 result.json、report.md 与复现证据包。
---

# 统计分析与结果解读 (`sci-stats-interpreter`)

本 Skill 用于指导 Agent 对真实科研表格（CSV/TSV/JSON）和 SQLite 数据库执行**假设驱动、全程留痕、可复核、不夸大结论**的统计分析与结果解读，严格覆盖七类核心情形：**缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段**。

## 1. 适用边界与不适用场景

- **适用**：实验测量记录、临床随访表、生化/材料/生态属性表与 SQLite 数据库的数据清洗审计、描述统计、推断统计、效应量、置信区间、敏感性分析、可视化图表与科研结果解读。
- **不适用（明确不做）**：实验方案设计、前瞻性样本量/功效估算、完整学术论文撰写；观察性数据不推断因果关系。

---

## 2. 标准执行流程（5 步完结）

设 `SKILL_DIR` 为本 `SKILL.md` 所在目录（Harbor 评测环境中通常为 `/skills/weekly-skill`）。全程通过 `python -B` 调用脚本，中间工作文件写入 `/app/work`，最终产物写入 `/app/output`。

### 第 1 步：读取真实输入、契约与数据库结构（绝不凭标签猜测）

```bash
python -B "$SKILL_DIR/scripts/run_stat_audit.py" inspect \
  --input-dir /input \
  --out /app/work/intake_manifest.json
```

核查 `intake_manifest.json`、`/input/task.md` 与 `/input/case.json`：
1. 确认 `case_id`、`output_contract.required_keys` 及案例明确要求回答的统计问题与产物名。
2. 确认所有原始数据文件（CSV/TSV/JSON/SQLite）与数据字典/单位说明文件。
3. 若存在 SQLite 数据库，审查 `sqlite_audit` 中的表/视图清单、外键、元数据表及 **`type_affinity_anomalies`**（SQLite 数值声明列混入文本/混合存储类的隐患）。

### 第 2 步：（如输入为 SQLite 多表查询）执行只读留痕 SQL 抽取

若需跨表 JOIN、过滤或单独验证查询语句，运行只读留痕查询：

```bash
python -B "$SKILL_DIR/scripts/run_stat_audit.py" query \
  --db /input/<database.sqlite> \
  --sql "SELECT ..." \
  --out-csv /app/work/extracted.csv \
  --audit-json /app/work/query_audit.json
```

- 仅允许只读 `SELECT` / `WITH` / `PRAGMA`。
- 若数据库损坏、表/列缺失、查询报错或返回 0 行，脚本会如实输出 `status: "failed"` / `"empty"` 及精确报错；**严禁编造查询结果**。

### 第 3 步：构建分析计划并运行端到端清洗、统计、出图与解读管道

- **方式 A（多步骤/多问任务推荐）**：参考 [templates/analysis_plan_template.json](templates/analysis_plan_template.json) 在 `/app/work/plan.json` 中写明案例所需的全部检验（支持同一份数据并行执行 `group`、`paired`、`corr`、`ols`、`contingency` 及 `extra_sql_queries`），然后一键执行：

```bash
python -B "$SKILL_DIR/scripts/run_stat_audit.py" run \
  --data /input/<data.csv_or_db> \
  --case-json /input/case.json \
  --plan /app/work/plan.json \
  --out /app/output \
  --work /app/work \
  --alpha 0.05 \
  --seed 42
```

- **方式 B（单主问题或快速探索）**：直接通过 CLI 标志指定参数（`--design auto|group|paired|corr|ols|contingency`、`--outcome`、`--group`、`--col1`/`--col2`、`--x`/`--y`、`--predictors`、`--row-var`/`--col-var`、`--dict`、`--sql-table`、`--sql-query`、`--id-col`、`--missing-sentinels`、`--dedup-policy auto|drop_exact|keep_all`、`--normalize-category-case`、`--drop-domain-impossible`）。

管道自动完成以下全部环节：
1. **原始快照与留痕清洗**：计算原始文件 SHA-256；统一缺失标记、拦截脏字符串（**绝不置 0**）、探测疑似未声明数值哨兵（如 `-999`/`9999`）；按数据字典/列名/SI 内嵌单位解析单位并触发**口径守卫**（单位缺失时标记 `unspecified (requires human confirmation)`）；区分有 ID 重复与无 ID 潜在重复（无 ID 时主表保留并同步输出去重对照）；Tukey IQR + MAD 双法标注异常值（默认保留并做去异常值敏感性对照）。
2. **描述统计与假设核查**：输出样本量、均值 ± SD、均值 95% CI、中位数 [Q1, Q3] / IQR、MAD、分位数、偏度/峰度与分布形态；先跑各组 Shapiro-Wilk（含大样本 $n>200$ 实用正态保护）与 Brown-Forsythe Levene（`center=median`）再路由主检验。
3. **设计匹配推断统计 + 效应量 + 置信区间 + 多重校正**：
   - 两组独立：Welch's $t$ / Student's $t$ / Mann-Whitney $U$ + 均值差 CI、Hedges' $g$、Glass's $\Delta$、Cliff's $\delta$、Rank-biserial $r$、Hodges-Lehmann 位移 CI。
   - 两组配对：先剔除并记录不完整配对，对配对差值检正态性 → Paired $t$ / Wilcoxon signed-rank + $d_z$、$g_{av}$、伪中位数 CI。
   - 多组独立 ($k \ge 3$)：Classic ANOVA + Tukey HSD / Welch's ANOVA + Games-Howell / Kruskal-Wallis + Dunn（同时给 Holm 与 BH-FDR）+ $\eta^2$、$\omega^2$、$\epsilon^2$ Bootstrap CI。
   - 相关与回归：Pearson $r$（Fisher-$z$ CI）/ Spearman $\rho$（Bootstrap CI）/ Kendall $\tau_b$；多元 OLS 同时计算经典 SE 与 **HC3 异方差稳健 SE**、标准化 $\beta$、Breusch-Pagan 检验、VIF 共线性与 Cook's $D$。
   - 分类列联表：期望频数核查 → Pearson $\chi^2$ / 2×2 Fisher 精确检验 + Cramér's $V$（含 Bergsma 校正与 CI）、OR（Woolf/Haldane CI）、Wilson 比例 CI。
4. **敏感性矩阵与 CI-p 一致性核查**：自动对照“主方法 vs 备选方法”、“含异常值 vs 去异常值”、“去重前 vs 去重后”，给出 `robustness_verdict`，杜绝换方法凑显著性。
5. **图表选择与真图渲染**：自动输出图型选择理由与否决的误用图型（如 Dynamite 柱状图），并生成真实可检查的 PNG + SVG（有 `matplotlib` 时同时输出 PDF）至 `/app/output/figures/`。
6. **科研解读与一键复现包**：生成零漂移的 `/app/output/report.md`、`reproduce_analysis.py`、`environment_snapshot.json` 与 `/app/output/result.json`。

### 第 4 步：补齐案例专属 `output_contract` 字段或定制统计分析

1. 检查命令输出中的 `output_contract_audit.missing_custom_keys`。
2. 若案例提出了超出单表计划的定制问题（如分层子组分析、自定义相关性矩阵、多表联合校验），可直接 `import` 本 Skill 的已验证 Python 模块：
   - `scripts.sqlite_audit`: `inspect_sqlite`, `execute_audited_query`
   - `scripts.data_audit`: `load_tabular_source`, `load_data_dictionary`, `clean_and_audit_dataset`
   - `scripts.stats_engine`: `describe_vector`, `check_group_assumptions`, `compare_two_groups`, `compare_paired`, `compare_k_groups`, `correlation_analysis`, `ols_regression`, `contingency_analysis`, `build_sensitivity_matrix`, `interpret_analysis`
   - `scripts.chart_engine`: `recommend_chart`, `render_analysis_chart`
3. 将补充的真实计算字段写入 `/app/work/extra_fields.json`，带上 `--extra-fields-json /app/work/extra_fields.json` 重新执行 `run`，确保 `/app/output/result.json` 覆盖 `/input/case.json` 的全部 `output_contract` 字段。

### 第 5 步：运行独立自检门（Zero-Drift & Contract Gate）

```bash
python -B "$SKILL_DIR/scripts/run_stat_audit.py" verify \
  --out /app/output \
  --case-json /input/case.json
```

确认输出 `"all_pass": true`、`"errors": []`，并且 `report.md` 与 `result.json` 关键数字完全一致。

---

## 3. 严禁事项（红线规则）

1. **禁止静默清洗**：严禁把缺失值填 0，严禁不交代删减行数或未经说明删除异常值/重复行。
2. **禁止跳过假设与多重校正**：严禁将 3 组以上数据套两样本 $t$ 检验，严禁输出未校正的多重事后比较作为结论。
3. **禁止只报 $p$ 值或夸大解读**：必须附自由度、效应量、方向、单位与置信区间；严禁将 $p < 0.05$ 写成“证明有效”，严禁将 $p \ge 0.05$ 写成“证明无差异”，严禁将 95% CI 误读为个体取值范围。
4. **禁止伪造数据、单位或查询结果**：单位缺失标记 `unspecified (requires human confirmation)`；样本不足、方差为零、假设违背、数据库损坏或查询失败必须诚实标注状态并保留报错信息。

---

## 4. 配套参考文档与示例

- 统计决策树与效应量/图表口径：[references/statistical_decision_rules.md](references/statistical_decision_rules.md)
- 结果解读规范、12 项 AI 误区防护与异常处置：[references/reporting_and_pitfalls.md](references/reporting_and_pitfalls.md)
- Harbor 契约映射与产物自检指南：[references/output_contract_guide.md](references/output_contract_guide.md)
- 报告与计划模板：[templates/analysis_report_template.md](templates/analysis_report_template.md)、[templates/analysis_plan_template.json](templates/analysis_plan_template.json)
- 最小调用示例（标注为示意示例）：[examples/sample_expected_output_preview.md](examples/sample_expected_output_preview.md)
