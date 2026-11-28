---
name: intrograph
description: 基于给定稿件和文献，起草、局部改写或核对论文的引言与相关工作。围绕具体研究问题比较文献，从已引证据推导研究空白，并把贡献与稿件中的方法或结果对齐。适用于撰写 introduction 或 related work、回应空白缺乏依据等审稿意见，以及核对引言中的引用和报告数值。
---

# 引言与相关工作写作（intrograph）

先建四本可核对的账（引用 / 分组 / 空白 / 贡献-证据），再按账成文，最后用 18 项确定性规则核对。

- **判断层（模型）**：读材料、定分组与比较维度、推导空白、对齐贡献、写正文。
- **核对层（脚本，0 次请求）**：检查结构、引用真实性、定位、空白引文与数值一致性。

令 `SKILL_DIR` 为本 `SKILL.md` 所在目录（Harbor 评测环境通常为 `/skills/weekly-skill`）。**始终从任意工作目录通过 `"$SKILL_DIR/scripts/run_case.py"` 调用**，不要假设当前目录是技能目录。

## 0. 硬规则

1. **输入文件是唯一事实来源。** 先读 `/input/case.json` 与 `/input/task.md`，再读实际材料；不从题目名或记忆补文献、数字、结论。
2. **只用文献库里的引用。** 引用键必须存在于 `library.json` 或稿件文末参考文献表；解析不到则保留原标记并进 `uncertainty.unresolved_citations`，不篡改或编造。
3. **核对数值语境。** 对照原文、图注或表格行，保留指标、数值、单位、方向、基线、标注预算和限定词。
4. **不确定就标注。** 作者判断写“本文认为/据我们判断/we argue”；材料不足记入 `uncertainty`，状态设为 `partial` 并写明 `status.limits`。
5. **预算与早落盘。** 遵循 64 次请求 / 900 秒 / 单次 ≤16384 tokens 预算。`--stage plan` 会立刻写出 `status=partial` 的 `result.json`。

## 1. 任务模式与执行流程

### 第 0 步：读输入

查看 `/input/case.json`、`output_contract` 与 `/input/task.md`，确认语言、引用格式（GB/T 7714 / IEEE / APA 7 / `\cite{}`）、篇幅和交付范围（全篇起草、局部改稿或仅核对）。

### 第 1 步：建账（脚本，1 次调用）

```bash
mkdir -p /app/work /app/output
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
python3 "$SKILL_DIR/scripts/run_case.py" --input /input --out /app/output --work /app/work --stage plan
```

- **局部改稿或单节任务**可加 `--parts related_work,gap`（可选 `background,related_work,gap,contributions` 任意组合）。
- 脚本支持 `.md`/`.txt`/`.tex`/`.docx`（内置解压解析）与可提取文本的 `.pdf`；若 `.pdf` 无本地文本层或缺失稿件，如实记为 `partial` 与 `limits`。
- 产出：`work/intake.json`、`work/library.json`、`work/manuscript_index.json`、`work/scaffold.md`、`work/draft.template.md`、`work/ledgers/ledger_*.template.json` 及初始 `/app/output/result.json`。

### 第 2 步：写四本账（模型）

对照 `$SKILL_DIR/references/ledgers.md` 填写 `/app/work/ledgers/` 下四本账（`plan` 已生成空账本，勿留空白占位项）：

1. `ledger_refs.json`：`ref_id`、`role`、`cluster`、`must_cite`、`one_line`（做了什么 + 结论 + 适用条件）。
2. `ledger_groups.json`：按问题分组，填 `comparison.{question,dimension,tradeoff,best_for}` 与每篇五字段（材料未报告填“未报告”/“not reported”）及 `comparison_evidence`。写法见 `$SKILL_DIR/references/grouping.md`。
3. `ledger_gaps.json`：`derived_from`（须为已在相关工作正文中引用的文献 + `limitation_kind` + `evidence`）、`how_filled.contribution_ids`。`kind=quote` 须在摘要/笔记中逐字存在。写法见 `$SKILL_DIR/references/gap-derivation.md`。
4. `ledger_contributions.json`：每条贡献至少一个真实存在的 `evidence` 定位（图/表/节/公式/结果原句）与 `scope.{stated_limits,not_claimed}`。写法见 `$SKILL_DIR/references/contribution-map.md`。

### 第 3 步：按账写正文（模型）

- **使用 `work/draft.template.md` 复制为 `work/draft.md`**，在 `<!-- part:background -->` … `<!-- /part:contributions -->` 标记之间写正文（不要把 `scaffold.md` 的文献清单或命令段当作正文；脚本也会自动剥离标记外文本）。
- **起草模式**：按 研究背景 → 相关工作（按维度比较） → 研究空白（对接本文） → 主要贡献 顺序分块撰写。
- **局部改稿模式**：定位题面指出的断点（如仅改空白段），沿用其余未改动段落与既有引用编号，仅更新受影响账本与段落，并检查改前后编号一致。
- **仅核对已有稿件**：将待核稿件按四部分标记写入 `work/draft.md`，补齐可核对账本后直接进第 4 步。
- 若 `case.json` 的 `output_contract` 包含自定义顶层字段（非标准同义词），写入 `/app/work/contract_values.json`（JSON 对象），`finalize` 会合并到 `result.json`。

### 第 4 步：核对（脚本，0 次请求；可反复运行）

```bash
python3 "$SKILL_DIR/scripts/run_case.py" --input /input --out /app/output --work /app/work --stage audit
```

检查 `/app/output/audit_report.md` 中的 `must_fix`：逐条修 `ERROR`（常见处置见 `$SKILL_DIR/references/failure-modes.md`），再重跑 `audit` 直至 0 error（引用格式规则见 `$SKILL_DIR/references/citation-formats.md`）。

### 第 5 步：定稿与自查（脚本，0 次请求）

```bash
python3 "$SKILL_DIR/scripts/run_case.py" --input /input --out /app/output --work /app/work --stage finalize
```

交付前核对：
1. `/app/output/result.json` 含 `case_id` 与全部 `output_contract` 字段（`inputs.contract_filling.unfilled` 为空）；`status.state` 与 `audit.gate` 一致（仅 0 error 时为 `success`，否则 `partial` 并写清 `status.limits`）。
2. `/app/output/introduction_related_work.md` 无残留 `<!--` 或脚手架文本。
3. `/app/output/refs_cited.txt` 编号与正文 `[n]` 一致（英文数字制为 IEEE，中文数字制为 GB/T 7714—2015，著者-年份制为 APA 7）。

## 2. 核心输出（`/app/output`）

| 文件 | 内容 |
|---|---|
| `result.json` | 契约主结果：状态、四部分、`citation_map`、`contribution_map`、`references_used`、`audit`、`uncertainty`、`changes` |
| `introduction_related_work.md` | 可直接进稿的正文（已剥离标记） |
| `related_work_table.md` | 六列同维度比较表 + 每组取舍结论 |
| `contribution_table.md` | 贡献↔证据对照表（含不主张范围） |
| `audit_report.json` / `.md` | 18 条规则核对报告与 `must_fix` |
| `citation_map.json` / `refs_cited.{bib,txt}` | 正文引用点映射与实际引用文献表 |
| `ledger_*.json` | 四本账副本 |
