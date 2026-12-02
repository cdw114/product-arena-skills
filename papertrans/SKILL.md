---
name: papertrans
description: "Translate a scientific paper PDF in full or by section, page, table, or figure, or verify an existing papertrans run (文献翻译、指定章节翻译、段落级双语对照). Delivers aligned bilingual Markdown and JSON, terminology, and page/bounding-box evidence. For summary-only requests, use a reading workflow."
---

# papertrans · 科研文献逐段翻译

从本文件所在目录执行命令。以下示例在评测环境运行，使用 Python ≥ 3.10。先读 `/input/case.json` 和任务说明（`/input/task.md` 或 `/app/work/task.md`）。本地运行时改用独立工作目录和用户指定的输出目录，可省略 `--case`。用 `--lang` 指定目标语言，以下以中文为例。

## 1. 定范围与术语

```bash
OUT=/app/work/out
CASE=/input/case.json
python3 -B -m papertrans.cli prepare --out "$OUT" --case "$CASE" --lang zh
```

PDF 发现有歧义时，在 `prepare` 后显式传入 PDF 路径。局部任务用 `--section 3`、`--pages 2-4`、`--table 2` 或 `--figure 4`，两次 `prepare` 保持选区一致。对照 PDF 检查 `plan.json` 的 `scope.selections`、`scope.unresolved` 与 `source_issues`，确认选区、跨栏续段、公式和页码。需要校正或 OCR 时查看 [选区、PDF 校正与 OCR](references/operations.md#选区pdf-校正与-ocr)。

审核 `glossary_candidates.json`，每个概念锁定一个译名（`approved`），需要保留原标签时用 `keep`。**先查论文的首次定义、方法或表注，再解释缩写与实验标签。** 定义在选区外时也可查证，术语说明注明物理页和定位。单项与组合分别核对，保留原标签、组成及适用条件。缺少证据时保留原名并注明待确认。将审核结果写入 `glossary_reviewed.json`，字段见 [术语表格式](references/glossary-format.md)。

```bash
python3 -B -m papertrans.cli prepare --out "$OUT" --case "$CASE" --lang zh --reviewed "$OUT/glossary_reviewed.json"
```

核对 `plan.json.glossary_errors` 和 `glossary_notes`，确认需要锁定的术语已进入批次。

## 2. 逐批翻译与提交

将原生批次的 `masked`、`marks`、已锁术语和 `review_focus` 一起交给译者。后者给出需要对照的原句与关系；遇到 `process_linkage`，核对谁执行哪一步、该步骤用什么结果。外部调用要求直接交付成品时，先按这些保护项翻译，再按同一段的 marks 回填。术语表如使用规范词形，应能指出译文中的实际表达，注意原文的并列省略或插入语。

按当前 `plan.json.batch_ids` 逐批读取 `batches/Bnn.json` 的 `prompt`、`masked` 和 `marks`。只写本批 JSON `{"段号":"译文"}`。每个占位符原样保留一次，跟随原来的实体或条件。保留列表换行、表格行列，`context` 仅作衔接。证据不足处保留原文并标 `[待确认: 原因]`。

```bash
python3 -B -m papertrans.cli merge-translations "$OUT" "$OUT/batches/B01.resp.json" --origin model
```

续跑时以 `plan.json.batch_ids`、`batches/B*.status.json` 和 `translations.json` 核对已提交批次。

## 3. 核验、复核与交付

复核标有 `process_linkage` 的译段时，即使结论为 `ok`，也要在 `semantic_review.json` 中保留对应原句、译句及判断理由。合法换序、同义表达和语法变形按句义复核。

```bash
python3 -B -m papertrans.cli verify "$OUT" --lang zh
```

检查 `verify.json` 的 `summary.scope_coverage`、fail、warn 和 `review_queue`。对失败段定向重译，最多一轮。按队列对读原文和回填后的译文，查看数值归属、比较方向、否定和限定范围、单项与组合的区别。把结论按段号写进 `semantic_review.json`，每条含当前队列的 `revision` 和 `verdict`（`ok`、`error` 或 `uncertain`）。错译或未确认项附可定位的 `source_sentence`、`target_sentence`、`reason`、`suggestion`。修订后重跑核验，检查复核是否因译文变化需要更新。详见 [复核与发布](references/operations.md#复核与发布细节)。

```bash
python3 -B -m papertrans.cli assemble "$OUT" --case "$CASE" --lang zh --publish /app/output
```

交付 `bilingual.md`、`bilingual.json`、`glossary_used.json` 和 `result.json`。检查双语段及物理页定位、术语说明、案例 ID、状态、未决项和 `output_contract`。评测预算为 64 次模型请求、900 秒、每次回复 16k token（含推理）。查看 `request_budget_estimate`。时间将尽时先发布当前产物和 `result.json`，由核验记录缺段和失败。

## 本地验收并留存证据

对已有运行执行 [独立复核](references/operations.md#本地验收并留存证据)。维护和交接从 [AGENTS.md](AGENTS.md) 开始，恢复时查看 [HANDOFF.md](docs/state/HANDOFF.md)。
