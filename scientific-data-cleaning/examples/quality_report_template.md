# 科研数据清洗与质量对账报告模板 (`{{M:case_id}}`)

> **规则与工单依据**：`<填写数据字典、逐指标 QC 规则与清洗工单条款出处>`  
> **运行状态**：`{{M:status}}` ｜ **权威清洗主表**：`{{M:cleaned_filename}}`（保留 `{{M:cleaned_rows}}` / 原始 `{{M:raw_data_rows}}` 行）｜ **独立对账门禁**：`8/8 通过`

![数据质量与清洗对账总览图](charts/quality_overview.png)

## 0. 核心发现与注入故障处置摘要

- **存储与编码故障修复**：`<说明探测到的真实文件编码、BOM/NUL 审计、双重乱码修复及表前/表尾剥离情况>`
- **缺失、删失与真值 0 分离**：`<说明真值 0 保留数、ND 与 <LOD 阈值换算及哨兵码置空数，确认 0 次未授权插补>`
- **精确单位统一与区间安全**：共完成 `{{M:unit_conversions_total}}` 处 50 位 `Decimal` 换算（点值 `{{M:unit_conversions_point}}` + 删失界 `{{M:unit_conversions_censor}}`），`± SD` / `ΔT` 严格按区间宽度 `|slope|` 缩放。
- **主键去重与冲突裁决**：等价重复合并 `{{M:exact_duplicate_removed}}` 行，按工单优先级/完整度淘汰 `{{M:superseded_duplicate_removed}}` 行，实质未决冲突整组隔离 `{{M:conflict_isolated_rows}}` 行（见 `conflicts.csv`），坏主键隔离 `{{M:quarantined_rows}}` 行（见 `quarantine.csv`）。

## 1. 行分区守恒核对表

| 处置分区 | 记录行数 | 对应核验产物 |
|---|---:|---|
| 原始堆叠输入总行数 | `{{M:raw_data_rows}}` | `ingest/*.rows.json` |
| 清洗主表保留有效行数 | `{{M:cleaned_rows}}` | `{{M:cleaned_filename}}` |
| 精确/跨单位等价重复合并 | `{{M:exact_duplicate_removed}}` | `duplicate_groups.json` |
| 工单规则择优淘汰近似重复 | `{{M:superseded_duplicate_removed}}` | `duplicate_groups.json` |
| 主键实质冲突整组隔离 | `{{M:conflict_isolated_rows}}` | `conflicts.csv` |
| 坏主键/硬规则隔离 | `{{M:quarantined_rows}}` | `quarantine.csv` |

## 2. 局限性、缺失材料与下游分析/数据库就绪说明

- **缺失材料 (`{{M:missing_materials_count}}`) / 待人工复核 (`{{M:cannot_determine_count}}`)**：`<逐项列出缺分子量、未决主键冲突或超物理界记录及原始行号>`
- **下游统计假设、图表选型与 SQL 字段规范**：见 `field_catalog.csv`、`schema.sql` 与主报告第 6 节按字段数据驱动诊断表。
