---
name: sci-stats-interpreter
description: 面向科研表格（CSV/TSV/JSON）与 SQLite 数据库的端到端统计分析与结果解读 Skill：提供一键全自动多问统计总管 `auto-suite`（自动读取 `/input/case.json` 与 `/input/task.md`、多源与 SQLite `typeof()` 审计、字典/单位/哨兵/异常/重复留痕清洗、自动路由全套描述统计、分组检验与事后多重校正、全变量 Pearson/Spearman 相关矩阵与热图、多元 OLS+HC3+VIF+Cook's D 双面板诊断、配对与列联表含零格 Fisher 补充、敏感性稳健矩阵、CJK 无豆腐块 300 DPI 图表、一键复跑脚本 `reproduce_analysis.py` 及零漂移契约校验 `result.json`），同时完整支持 `inspect`/`query`/`run`/`verify` 定制分析。
---

# 统计分析与结果解读 (`sci-stats-interpreter` v2.0)

本 Skill 聚焦**描述统计、假设驱动推断统计、效应量、置信区间与克制的结果解读**，严格覆盖七类必查情形：**缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段**。
- **能力边界**：不负责实验方案设计、前瞻性样本量估算或论文写作；观察性数据不推断因果关系。

---

## 1. Quick Start：1 条命令跑通完整科研统计分析（推荐首选）

设 `SKILL_DIR` 为本 `SKILL.md` 所在目录（Harbor 容器内为 `/skills/weekly-skill`）。精简 Linux 容器默认仅提供 `python3`（建议统一使用 `python3 -B`，或先设 `PY=$(command -v python3 || command -v python)` 兼容双端）；中间文件落 `/app/work`，最终交付物落 `/app/output`：

```bash
PY=$(command -v python3 || command -v python)
python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" auto-suite \
  --input-dir /input \
  --out /app/output \
  --work /app/work \
  --alpha 0.05 \
  --seed 42
```

**这一条命令将自动完成**：
1. **真实输入与契约递归发现**：递归扫描 `/input` 全部子目录，读取 `/input/case.json`（`case_id`、列表型或字典型 `output_contract` 含 `additionalProperties: false` 与 `expected_files`）、`/input/task.md`、`/input/material.json` 与 `/input/artifacts/*` 工单（关键词引导优先关注的目标列、分组列与检验类型）、全部 CSV/TSV/JSON（含包装键/列式 JSON）、数据字典及 SQLite 数据库（逐列 `SELECT typeof(col)` 动态类型审计 + 跨源行数核查 + 元数据表单位提取）。
2. **留痕清洗与口径守卫**：记录原始 SHA-256；拦截缺失标记与脏字符串（**绝不置 0**）、预警疑似未声明哨兵（如 `-999`/`9999`）；SI 混合单位留痕换算，无单位列标注 `unspecified (requires human confirmation)`；自动区分主键重复与无 ID 重复（无 ID 时保留主表并同步导出 `cleaned_data_deduplicated.csv` 做敏感性对照）；Tukey IQR + MAD 双法标注异常值。
3. **全套假设驱动统计电池（无需手写 `plan.json`）**：
   - 全部数值列完整描述统计 + 全部分类列频数与 Wilson 95% CI（自动识别 Wine `class`/`cultivar` 1/2/3 等低基数整数分类列）；
   - 若存在分组变量：按 Shapiro-Wilk（含大样本 $n>200$ 实用正态保护）与 Brown-Forsythe Levene 自动路由 Welch/Student $t$、Mann-Whitney $U$（含小样本精确 DP）、Classic ANOVA + Tukey HSD / Welch ANOVA + Games-Howell / Kruskal-Wallis + Dunn（Holm & BH-FDR），全附效应量与 95% CI + 家庭级校正；
   - 若存在 $\ge 2$ 个数值变量：自动计算全变量 **Pearson $r$ & Spearman $\rho$ 相关矩阵**（Holm & BH-FDR 多重校正）并渲染相关性热图；
   - 若为回归结构或任务提及回归/连续目标列（如 Concrete 抗压强度）：自动执行 **多元 OLS + Breusch-Pagan 异方差检验 → HC3 稳健 SE + 标准化 $\beta$ + VIF 共线性 + Cook's $D$** 及观测-预测/残差双面板诊断图；
   - 若存在配对列（`baseline`/`followup`、`pre`/`post`）或 $\ge 2$ 个分类列：自动执行配对检验（配对差值正态性路由 Paired $t$ / 精确 Wilcoxon DP）或列联表分析（$\chi^2$ 附未校正+Yates、稀疏或 2×2 含零频次格自动附带 Fisher 精确检验 + Cramér's $V$）；
   - 自动输出每项分析的**方法匹配理由 + 明确否决的常见误用检验/图型**（如为何拒绝三组两两未校正 $t$ 检验、为何拒绝 Dynamite 柱状图）、**敏感性稳健矩阵**（主方法 vs 备选方法、含/去异常值、去重前后）与 **CI-$p$ 一致性核查**。
4. **交付与自动校验**：输出 CJK 零豆腐块 300 DPI 图表（PNG+SVG+PDF，自动兜底 `MPLCONFIGDIR` 并做 `FT2Font` 字形审计及极端哨兵主区间缩放）、`cleaned_data.csv`、`cleaning_audit.json`、`stats_summary.json`、`correlation_matrix.json`、`report.md`、`reproduce_analysis.py`（支持任意异地目录如 `cd /tmp && python3 -B /app/output/reproduce_analysis.py` 逐字节复跑）、`result.json`（显式区分 **`missing_materials` / `cannot_determine` / `execution_failures`** 三类说明，自动映射官方标准根字段 `primary_result`/`editable_source`/`export_artifact`/`content_map`/`compliance_checks`/`exceptions` 与领域定制键，严格遵守 `additionalProperties: false` 顶层键裁剪），并自动跑完零漂移与契约校验。

---

## 2. 必做第 2 步：逐问勾稽 `task.md` / `material.json` / 工单并用小补丁精修（严禁跳过）

> **重要提醒**：① 评测预算充足（64 步 / 900 s），**严禁跑完第 1 步 `auto-suite` 不核对题面直接交卷**；② 单次响应含推理上限 **16,384 tokens**，**严禁从零手写超长全量 `plan.json` 或 `result.json`**，所有定制改动一律用 CLI 参数或 **< 1 KB** 的增量 `--plan-patch` / `--extra-fields-json`！

1. **逐问对照题面定制需求**：通读 `/input/task.md`、`/input/case.json`、`/input/material.json` 与 `/input/artifacts/*` 工单，核查是否存在**特定过滤子组**（如 `age >= 28`、指定批次/物种）、**跨表 SQL JOIN**、**指定检验口径/缺失哨兵值/去重策略**或**指定变量组合的专项回归/配对/列联表**。
2. **核查自动映射与 `auto_synthesized_keys`**：查看第 1 步终端 JSON 中的 `auto_synthesized_keys`、`output_contract_audit` 与 `/app/output/result.json`；若存在自动合成的领域定制键或需补充专项分析，仅编写 **10–25 行（< 1 KB）** `/app/work/plan_patch.json`（支持 `filter_sql`/`missing_sentinels`/`dedup_policy`/`data_dictionary_overrides`/`add_analyses`/`drop_analyses`/`extra_fields`）或 `/app/work/extra_fields.json`。
3. **1 步精准补齐并终验**：追加 `--plan-patch /app/work/plan_patch.json`（或 `--sql-query` / `--missing-sentinels` / `--dedup-policy` / `--id-col` / `--extra-fields-json`）重跑 `auto-suite`（或用 `query`/`run` 精细化执行），并确认最终 `verify` 返回 `all_pass: true` 与 `status: "completed"`（无异常时 `exceptions: []`）。

### 精细化子命令（高级/多表 JOIN 场景，100% 兼容保留）

```bash
# 仅探测输入结构与 SQLite schema
python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" inspect --input-dir /input --out /app/work/intake_manifest.json

# 执行只读留痕 SQL 跨表 JOIN 抽取（仅允许 SELECT/WITH/PRAGMA）
python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" query \
  --db /input/<db.sqlite> --sql "SELECT ..." \
  --out-csv /app/work/extracted.csv --audit-json /app/work/query_audit.json

# 按显式 plan.json 或增量 --plan-patch / 单设计参数运行（模板见 templates/analysis_plan_template.json）
python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" run \
  --data /input/<data> --case-json /input/case.json --plan-patch /app/work/plan_patch.json \
  --out /app/output --work /app/work --alpha 0.05 --seed 42

# 独立复核契约完整性、expected_files 磁盘存在性与 Zero-Drift Gate
python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" verify --out /app/output --case-json /input/case.json
```

---

## 3. 严禁事项（红线规则）

1. **禁止静默清洗**：严禁把缺失值填 0，严禁不交代删减行数或未经说明删除异常值/重复行。
2. **禁止跳过假设与多重校正**：严禁将 3 组以上数据套两样本 $t$ 检验，严禁输出未校正的多重事后比较作为结论。
3. **禁止只报 $p$ 值或夸大解读**：必须附自由度、效应量、方向、单位与 95% CI；严禁将 $p < 0.05$ 写成“证明有效”，严禁将 $p \ge 0.05$ 写成“证明无差异”，严禁将 95% CI 误读为个体取值范围。
4. **禁止伪造数据、单位或查询结果**：单位缺失标记 `unspecified (requires human confirmation)`；样本不足、零方差、假设违背、数据库损坏或查询失败必须诚实记录状态与报错。
5. **不因非致命提示自伤状态**：成功完成主分析与全部契约产出时，`result.json["status"]` 保持 `"completed"`，非致命提示/人工确认项透明记入 `uncertainty`。

---

## 4. 配套参考文档、模板与最小示意示例

- 统计决策树与效应量/图表口径：[references/statistical_decision_rules.md](references/statistical_decision_rules.md)
- 结果解读规范、12 项 AI 误区防护与异常处置：[references/reporting_and_pitfalls.md](references/reporting_and_pitfalls.md)
- Harbor 契约映射与产物自检指南：[references/output_contract_guide.md](references/output_contract_guide.md)
- 报告与计划模板：[templates/analysis_report_template.md](templates/analysis_report_template.md)、[templates/analysis_plan_template.json](templates/analysis_plan_template.json)
- 最小调用示例（标注为示意示例）：[examples/sample_expected_output_preview.md](examples/sample_expected_output_preview.md)
