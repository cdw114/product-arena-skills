---
name: academic-polishing
description: Polish or proofread Chinese and English academic writing. Use for 学术润色、校对、去翻译腔、去 AI 味、术语统一 or draft-specific editing suggestions. Preserve claims, evidence strength, and attribution.
---

# 写作02｜学术语言润色

逐字校样的修改理由写清“编辑稿中的错词或数值 → 底本中的原词或数值”，并说明影响。逐字搜索恢复后的整句，按命中的输入页标或 XML 单元编号填页码。印刷页脚可能与输入序号相差一页。将输入顺序的全文页与待校句分别存为两个 JSON 字符串数组，运行 `python scripts/polish_audit.py proof-ledger --pages pages.json --draft draft.json --answer answer.json`。答卷含同序 `revised` 字符串数组与 `edits` 数组，编辑记录含 `page/source_excerpt/revised_excerpt/reason`。查阅 `matching_units` 和差异，复核改动与理由。此命令适用于一条台账对应一句底本的校样。

1. 取得指定原稿和范围，按受众、文体、字数及术语要求做最小编辑。默认交付范围内完整改稿；只要建议时，定位原文并给出改法。按要求附修改说明，对上原句、实际改句与理由。
2. 逐项对照主张。拆并句后仍保留作者或引文归属、术语、数值与单位、对照组、适用条件、方向、否定与证据强度。区分已完成与计划工作。
3. 汇总作者问题前，回看原稿上下文与已提供的表图、注释或参考来源。能定案的用可定位依据说明，放在修改理由或来源核对中。同口径冲突、缺关键证据或仍有多种读法时，保留原意并指出具体待确认的问题和位置。缺件只影响核对范围时，注明限制。仅在任务授权且来源可定位时增加事实。

按发表底本逐字还原校样时，从所填的输入页或 XML 单元重新找到完整原句。把句首的 `Note:`、`Warning:` 等原有提示标签和标点一并保留。可将该处的底本文字和成稿另存为等范围的文本，以 `python scripts/polish_audit.py compare --verbatim-proof --source 底本摘录.txt --revised 成稿.txt` 复核。出现差异时回到输入原页判断是否属于题目授权的排版整理。

短稿直接回读。长稿可用 `python scripts/polish_audit.py compare --source 原文 --revised 改文` 定位差异，逐项判断语义。遇到 PDF、双语或更正函，读[来源与双语核对](references/source-and-bilingual.md)。文体、术语或记号疑难按需查[文体](references/register.md)、[术语](references/terminology.md)、[格式](references/constraints.md)或[保真范围](references/protected-spans.md)。

结构化交付按[本地运行与验收](references/local-verification.md)执行 `run_case.py init`、编辑工作稿和[台账](references/edit-ledger.md)、再 `verify`。用台账的来源核对记录把已解决事项与作者问题分别导出。Harbor 按[运行约定](references/harbor-runtime.md)及题定交付。维护或恢复见[目录导航](AGENTS.md)和[交接模板](docs/state/HANDOFF.md)。
结构化台账的 edit_type 必须选自 init 输出的 edit_types_allowed。主谓一致、时态或单复数统一填 grammar；把具体语法现象写入 reason，勿另造类型。
无法读取 init 时，台账仍须使用允许的类型 grammar、syntax、punctuation、long_sentence_split、word_choice、terminology、register、hedge_adjust、connective、translationese、redundancy、citation_format、structure、format、other。删赘词用 redundancy，reason 写出实际删除的完整字符。
