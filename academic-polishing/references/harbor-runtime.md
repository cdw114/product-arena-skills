# Harbor 评测运行约定

以实际任务为准。阅读 `/input/task.md` 和 `/input/case.json`，打开原始材料。任务说明与数据字段发生冲突时，按任务说明执行并记下冲突。

| 位置 | 内容 |
|---|---|
| `/input/` | 原文、术语表、风格指南等输入 |
| `/app/work/` | `init` 生成的原文副本、`state.json`、`edit_brief.json`、`revised.md`、`glossary.json`、`ledger.json` |
| `/app/output/` | `revised.md` 或 `revised.tex`、`edit_ledger.json`、`edit_ledger.md`、`glossary.json`、`audit_report.json`、`result.json` |
| `/logs/agent/` | 平台记录的会话日志 |

## 工作流

1. 从技能目录运行 `python scripts/run_case.py init --case /input/case.json --task-md /input/task.md --work /app/work --out /app/output`。先确认正文、附属材料和 `output_contract`。材料列表有多个文本时，可用 `--source` 指定确认过的原文或从 PDF 提取的文本。重跑同一输入的 `init` 会保留工作稿和台账，输入有变化时使用新的工作目录。
2. 按任务编辑 `revised.md`，校对术语表，并记录[修改台账](edit-ledger.md)。遇到拆句或并句时，一条记录可覆盖对应的多个句子。任务只要建议时，在台账记录建议，保留原稿。

   `init` 生成 `delivery_checklist.json` 和 `fields.json`。清单包括原题交付行或交付章节中明确写出的文件名，以及案例契约中的字段和文件。按清单填写任务特有字段，把辅助成品放到输出目录。`verify` 自动读取工作目录的 `fields.json`，显式 `--result-fields` 优先。可先用 `python scripts/run_case.py preflight --case /input/case.json --work /app/work --out /app/output` 核对字段、辅助文件和更正对照。完整验收仍检查正文。`task.md` 中未写文件名的实质要求在编辑阶段读题确认。英文词数由程序计数，修改理由描述实质修改。纯空行分段无需作为文字改动登记。

3. 运行 `python scripts/run_case.py verify --case /input/case.json --work /app/work --out /app/output`。只提建议加 `--suggestions-only`，仍按契约输出 `revised.md` 原文副本。任务明确允许调整主张强度且台账记有具体依据时，加 `--allow-hedge-adjust`。
4. `verify` 返回 2 时，检查 `unexplained_changes`、`ledger_errors`、`glossary_errors`、`glossary_violations_in_revised`、`output_contract_check.errors` 和 `delivery_checks`。对照上下文修正后再运行。数值、引文归属、公式等未解决的变化应恢复，或按任务提供依据并报告待核对项。未处理完的章节与已知限制写入 `version_and_boundaries.limits`。

## 产物契约

`result.json` 保留 `case_id`、`status`、`generated_at`、`input`、`outputs`、`main_result`、`fact_and_source_mapping`、`version_and_boundaries`。核对路径指向实际文件。结果按任务交付范围评定 `complete` 或 `partial`。`version_and_boundaries.delivery_mode` 记录交付修订或建议。

- 脚本核对 `output_contract` 的必填字段、类型、嵌套对象必填项、数组元素类型和 `artifacts` 文件。把任务特有字段按证据写入 JSON 对象，通过 `verify --result-fields /app/work/fields.json` 合并。按题面核对公式、语言和其余内容要求，并查看 `output_contract_check.errors`。
- 找不到原文时，带 `--out` 的 `init` 会留下 `partial` 结果并说明问题。案例明确声明了原文时，先查该路径或核对内联原文。每个案例使用单独工作目录，保留 `init` 建立的原文副本。
- 内联正文默认按 Markdown 读取，可用案例的 `source_format` 指定 `txt`、`md` 或 `tex`。LaTeX 原文默认产出 `revised.tex`，工作稿路径仍为 `work/revised.md`。
- 用可用的 PDF 文字提取或 OCR 工具处理 PDF，保留页码。低置信度内容标为待确认。将提取结果保存为可读文本供 `init` 使用。
- 任务要求 Word 等可编辑格式时，按指定格式交付，同时生成实际渲染的 PDF 或 PNG 供检查，并在 `result.json.outputs` 中给出文件路径。
- 如评测采用 64 次模型请求、900 秒、单次 16384 token 的预算，长稿按章节处理，给最终复核及写出产物留出时间。优先级由任务指定。
- 任务明确给出长度上限时，查 `delivery_checks.length` 的计数单位、实测和上限。脚本识别 `115 characters excluding whitespace`、`最多 115 个非空白字符`、`200 words` 等明确单位。若上限只在任务说明里，可传 `--length-limit`。模糊目标留给编辑判断。
- 双语 Markdown 可以使用 `## S1`、`## S2` 等编号。每个编号下放最终主稿段和对应译文段，以空行隔开。在补充字段 `bilingual` 中登记成品相对于输出目录的路径。验收逐段比较数值、单位、数字引文、引文键、图表、常见关系及显著性。对其他格式、译文用语和作用域继续做人工核对。

## 最小调用示例

以下材料仅用于演示，和评测案例无关。把这行保存为 `example.json`。

```json
{"case_id":"example-split","text":"A 组为 12 mg，而 B 组为 18 mg。","task":"拆句，保留组别、数值和单位，并记录修改。"}
```

从技能目录运行 `python scripts/run_case.py init --case example.json --work example-work`。把 `example-work/revised.md` 改为“A 组为 12 mg。B 组为 18 mg。”，在 `example-work/ledger.json` 中添加[示例台账条目](edit-ledger.md)。运行 `python scripts/run_case.py verify --case example.json --work example-work --out example-out`。

示意结果为 `status: complete`、`edits: 1`、`unexplained: 0`。`example-out/revised.md` 保存可继续编辑的文本，`result.json` 记录对应文件和审计状态。运行脚本使用 Python 3.9 或更新版本的标准库。
