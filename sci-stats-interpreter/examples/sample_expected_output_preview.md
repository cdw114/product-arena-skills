# 最小调用示例与示意输出（仅示意接口与示例输出，非正式测试案例结果 / EXAMPLE ONLY）

> **重要声明**：本文件与同目录 `sample_clinical_trial.csv` 均为**人工构造的最小演示示例**，**仅用于说明接口调用方式、数据结构与示例输出形态，绝不代表正式测试案例、白板或预制答案**。

## 1. 最小调用命令

设 `SKILL_DIR` 为本 Skill 所在目录（评测环境中为 `/skills/weekly-skill`；Linux 容器统一用 `python3 -B`，或 `PY=$(command -v python3 || command -v python)`）：

```bash
python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" run \
  --data "$SKILL_DIR/examples/sample_clinical_trial.csv" \
  --dict "$SKILL_DIR/examples/sample_data_dictionary.json" \
  --plan "$SKILL_DIR/examples/sample_plan.json" \
  --out /tmp/demo_out \
  --work /tmp/demo_work \
  --case-id demo-synthetic-example \
  --alpha 0.05 \
  --seed 42
```

独立复核产物完整性与零漂移：

```bash
python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" verify --out /tmp/demo_out
```

## 2. 示意输出摘要（EXAMPLE ONLY）

执行上述命令后，输出目录 `/tmp/demo_out/` 将生成：

- `result.json`（含 `case_id`、`status`、`sources`、`analysis_results`、`seven_scenario_coverage`、`uncertainty`、`change_records`、`artifacts`、`output_contract_audit`）
- `cleaned_data.csv`（25 行原始记录 → 自动识别并去重 `S016` 重复 ID 1 行 → 24 行清洗表；`13600 ug/L` / `8900 ug/L` / `6400 ug/L` 均换算为 `mg/L` 并写入逐行 `change_records`；`"Placebo "` 自动去尾随空格；`S006` 缺失值保留为 `NA` 不置 0；`S023` 极值 `28.5 mg/L` 标注为异常值并在主分析保留、同时在敏感性矩阵对比去异常值结果）
- `cleaning_audit.json` & `cleaning_rules.json`
- `stats_summary.json`（含 `followup_crp_by_arm` 三组比较自动根据假设检验路由至 Kruskal-Wallis + Dunn Holm/BH-FDR 及 $\epsilon^2$ 95% CI、`paired_followup_vs_baseline` 配对检验与 `response_by_arm` 列联表分析）
- `figures/fig1_followup_crp_by_arm.{png,svg}`、`figures/fig2_paired_followup_vs_baseline.{png,svg}`、`figures/fig3_response_by_arm.{png,svg}`（有 `matplotlib` 时额外输出 `.pdf`）
- `report.md`（科研人员可直接审阅的结构化统计报告）
- `reproduce_analysis.py` & `environment_snapshot.json`（一键复跑脚本与环境哈希快照）

标准终端输出示意（EXAMPLE ONLY）：

```json
{
  "status": "completed",
  "case_id": "demo-synthetic-example",
  "output_dir": "/tmp/demo_out",
  "n_analyses": 3,
  "n_charts": 3,
  "verification_all_pass": true,
  "verification_errors": [],
  "verification_warnings": [],
  "output_contract_audit": {
    "required_keys": [],
    "satisfied_keys": [],
    "missing_custom_keys": [],
    "all_contract_keys_satisfied": true
  }
}
```
