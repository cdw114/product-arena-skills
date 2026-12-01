---
name: intrograph
description: 基于提供的稿件与文献起草、局部改写或核对论文引言和相关工作，组织文献比较、推导研究空白、核实贡献和引用。
---

# 引言与相关工作写作

先合并 `case.json` 和 `task.md` 的要求，确认主稿、修改范围、语言、篇幅、引用格式和交付物。核对本文贡献时使用主稿或任务指定的补充材料。用户只要求改一节时，按要求保留原稿其余内容及引用编号。

## 准备

以本文件所在目录为 `SKILL_DIR`，使用实际输入、工作和输出路径。下例使用评测默认目录。Windows 可用 `python -B`。

```bash
python3 -B "$SKILL_DIR/scripts/run_case.py" --input /input --work /app/work --out /app/output --stage plan
```

在 `work/intake.json` 确认任务与主稿。明确指定主稿时设置 `case.json.manuscript`。局部任务可用 `--parts related_work`、`--parts gap` 或其他题面所需的组合。

PDF 使用 pypdf 建立带页码和栏位的定位块，并恢复编号文献表。检查 `work/manuscript_index.json` 的 `extraction` 和 `reflist_n`，书目为空、缺号或字段异常时回到原页确认。补充材料在 `case.json.materials` 标为 `supplement` 或 `notes`，更正标为 `correction`。跨文件引文使用文献库中各自的 citekey，并保留实际来源。

## 起草

读 [起草提示](references/drafting.md) 和相关原文，先写齐任务要求的部分。用 `work/coverage_candidates.json` 查找直接相关的文献。以 `work/draft.template.md` 为骨架，保留分部标记，把首稿写入 `work/draft.md`。首稿阶段用题面、原文和起草提示即可。

## 成稿后核对

用 `scripts/check_length.py DRAFT --min MIN --max MAX --unit words` 核对英文词数，按字符限长时传 `--unit characters`。复查定稿 `result.json` 的 `result.prose_counts`。按复核指南记录关键机制的原文依据及正文对应句。题目要求最近方法时登记直接对照及角色。

```bash
python3 -B "$SKILL_DIR/scripts/run_case.py" --input /input --work /app/work --out /app/output --stage audit
```

按需用 [账本说明](references/ledgers.md) 记录实际使用和需要决定取舍的材料。依据 [复核指南](references/review.md) 填写 `work/review.json`，重点复核直接对照、关键结果、方法细节、研究空白及引文。对具体疑问再查指南：

- [相关工作比较](references/grouping.md) 用于检查比较对象、维度与条件。
- [研究空白](references/gap-derivation.md) 和 [贡献证据](references/contribution-map.md) 用于对照主稿证据及适用范围。
- [引用格式](references/citation-formats.md) 和 [错误处置](references/failure-modes.md) 用于解决具体核对问题。

正文变更后更新受影响的复核记录。数字证据摘录须覆盖对应数值、单位和条件。原页支持的范围有限时收窄正文主张，并记录还需核对的材料。定稿状态同时参考确定性审计、语义复核、证据定位和交付检查。

## 交付

```bash
python3 -B "$SKILL_DIR/scripts/run_case.py" --input /input --work /app/work --out /app/output --stage finalize
```

首稿可先用 `finalize` 保存，复核未完成时结果会记录为 partial。定稿用 `result.json.artifacts.primary_delivery` 指定的可编辑文件。发生数字引文重排时，主交付文件自带文献表，并保存新旧编号对应关系。自定义必交字段通过 `work/contract_values.json` 填充。交付前对照题面检查篇幅、修改范围、正文、引用和必交字段。

版本对照与测试见 [评测说明](references/evaluation.md)。

交付证据见 `output/source-map.json`，其 body_sha256 绑定最终正文。修改正文后重新 audit 和 finalize。历次审计保存在 `work/audits/`。

