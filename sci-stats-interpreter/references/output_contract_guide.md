# Harbor 运行时契约与产物复核指南 (Output Contract Guide)

## 1. 运行时目录约定

在官方 Harbor / DeepSeek Harness 评测环境中：

| 路径 | 角色 | 注意事项 |
|---|---|---|
| `/skills/weekly-skill` (`$SKILL_DIR`) | 已安装的本 Skill 只读目录 | 运行脚本统一使用 `python3 -B "$SKILL_DIR/scripts/run_stat_audit.py"`（或 `PY=$(command -v python3 || command -v python)`），禁止往 Skill 目录写入临时文件 |
| `/input/case.json`、`/input/task.md`、`/input/material.json` 与 `/input/artifacts/*` | 案例输入、工单与输出契约定义 | `inspect` 与 `auto-suite` 会递归扫描全部子目录，禁止仅凭文件名臆测数据结构 |
| `/input/*` | 原始数据文件（CSV/TSV/JSON/SQLite/数据字典） | 严格只读，首先记录原始 SHA-256 哈希快照 |
| `/app/work` | 中间工作目录 | 存放 `intake_manifest.json`、中间 SQL 导出表、分析计划 `plan.json`、`verification_report.json` |
| `/app/output` | 最终交付产物目录 | 必须包含合法 RFC-8259 的 `result.json`（含 `case_id` 与全部原始 `output_contract` 字段）及可复核产物 |

---

## 2. 标准产物清单 (`/app/output/`)

执行 `run_stat_audit.py run` 后自动生成并校验以下文件：

1. `result.json`：主结构化交付文件，包含：
   - `case_id`、`skill`、`status`（`completed` / `partial` / `failed`；支持遵循 `output_contract.status_enum`；非致命提醒不降级 `completed`）
   - `summary`、`sources`（含每个原始文件 SHA-256 与 SQLite 查询记录）
   - `analysis_results`（主检验、效应量、95% CI、事后检验、敏感性稳健结论、结果解读）
   - `descriptive_and_cleaning_summary`（原始/清洗/去重样本量、清洗规则、缺失/重复/异常审计）
   - `seven_scenario_coverage`（显式覆盖七类必查情形：`missing_values`、`outliers`、`duplicate_records`、`statistical_assumptions`、`chart_selection`、`code_execution`、`database_fields`）
   - `uncertainty`（需人工确认项、警告、适用边界与限制）
   - `change_records`（逐行/逐规则清洗变更日志）
   - `artifacts`（全部产物路径、类别、字节大小与 SHA-256）
   - `reproducibility`（Python 版本、操作系统、数学后端、随机种子、CLI 参数）
   - **全部 `/input/case.json` 中 `output_contract` 要求的字段** + `output_contract_audit` 自检结果
2. `cleaned_data.csv`（及若存在无 ID 重复行时同步导出的 `cleaned_data_deduplicated.csv`）
3. `cleaning_audit.json` 与 `cleaning_rules.json`
4. `stats_summary.json`（含全局描述统计、各项推断分析全套主/备选结果、多分析家庭级校正）
5. `sqlite_audit.json`（若输入为或包含 SQLite 数据库）
6. `figures/fig*.png`、`figures/fig*.svg`（及有 `matplotlib` 时的 `figures/fig*.pdf`）
7. `report.md`（科研人员可读的完整结构化统计分析与结果解读报告，数字直接来自计算 JSON，零漂移）
8. `reproduce_analysis.py` 与 `environment_snapshot.json`（一键复跑脚本与环境版本快照）

---

## 3. 处理案例自定义 `output_contract` 字段

不同固定案例可能在 `/input/case.json` 的 `output_contract` 中声明特定字段名：

1. 先运行 `inspect` 查看 `output_contract.required_keys`：
   ```bash
   python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" inspect --input-dir /input --out /app/work/intake_manifest.json
   ```
2. `auto-suite` 与 `run` 会自动填充官方列表型/字典型 `output_contract` 标准根字段（`primary_result`/`main_result`/`analysis_results`/`results`、`editable_source`/`cleaned_table`、`export_artifact`/`deliverables`/`figure_artifacts`、`content_map`/`evidence_map`/`provenance`、`compliance_checks`/`quality_checks`/`validation_checks`、`exceptions`/`errors`（无异常时为合法空数组 `[]`）、`change_records`/`changes`、`uncertainty`/`limitations` 等），并对未预置的领域定制键提供基于真实计算结果的关键词语义自动合成（终端显式列出 `auto_synthesized_keys` 供复核）；若 `output_contract` 显式声明 `additionalProperties: false` 或 `allowed_top_level_keys`，会严格裁剪 `result.json` 顶层键并在 `verify` 同步校验。
3. 若需针对 `auto_synthesized_keys` 或 `missing_custom_keys` 做精细定制，将根据真实计算结果整理的键值写入 `/app/work/extra_fields.json`，然后加参数 `--extra-fields-json /app/work/extra_fields.json` 重新执行 `auto-suite` 或 `run`，最后运行 `verify` 确认 `all_pass == true`。

---

## 4. 交付前自检清单 (`verify` 自动核查)

- [ ] `result.json` 为严格 RFC-8259 JSON（无 `NaN` / `Infinity` 非法字面量）
- [ ] `case_id` 与 `/input/case.json` 完全一致
- [ ] `output_contract` 所有声明字段均存在且来源于真实计算
- [ ] 七类情形（缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段）均已显式核查留痕
- [ ] `artifacts` 中列出的每一个文件（含 PNG/SVG/PDF 图表、CSV、复跑脚本）均真实存在于磁盘、非空且 SHA-256 校验通过
- [ ] `report.md` 中的原始样本量与主检验 $p$ 值与 `result.json` 逐字一致（Zero-Drift Gate）
