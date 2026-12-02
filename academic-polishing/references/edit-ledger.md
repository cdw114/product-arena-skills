# 修改台账

Harbor 从 `work/ledger.json` 生成 `edit_ledger.json` 和 `edit_ledger.md`。正文和修改说明可以按用户要求直接在对话中交付。

## 条目

结构为 `{"version":"edit-ledger/v1","case_id":"…","edits":[…]}`。每条记录使用唯一的 `edit_id`、`edit_type`、`source_excerpt`、`revised_excerpt`、`reason`。位置重复时用更长的摘录确定位置，也可提供 `source_start` 或 `revised_start`。偏移以 UTF-8 文本解码、换行统一为 LF 后的 Python 字符位置计，从 0 开始。

原文和改文各截取足以覆盖同一处差异的片段。拆句、并句时可引用相邻句子。脚本检查摘录是否实际存在并覆盖同一处文字差异，一次调整可对应多个分句。只提建议时，`source_excerpt` 定位原文，`reason` 给出可执行的建议，`revised_excerpt` 可填建议用语。

先编辑一段，再登记该段中改过的句子。正文、数字和标点的差异需要有记录。单纯调整空行或缩进可直接通过台账覆盖检查。验收报告中的 `unrecorded change` 给出两侧偏移，便于补写原句、改句和理由。

| 类型 | 使用场景 |
|---|---|
| `grammar`、`syntax`、`punctuation` | 语法、句法和标点 |
| `long_sentence_split`、`structure` | 拆句、并句和重排 |
| `word_choice`、`translationese`、`redundancy`、`register`、`connective` | 用词、翻译腔、冗余、语域、连接关系 |
| `terminology`、`citation_format`、`format` | 术语或格式统一 |
| `hedge_adjust` | 任务明确授权的主张强度调整，说明原词、新表达及任务依据 |
| `other` | 其他可追溯的实际修改 |

下面这条记录覆盖了拆句前后的两个组别。

```json
{"edit_id":"E01","edit_type":"long_sentence_split","source_excerpt":"A 组为 12 mg，而 B 组为 18 mg。","revised_excerpt":"A 组为 12 mg。B 组为 18 mg。","reason":"拆开长句，保留两组名称与对应的计量结果。"}
```

## 审计与授权

理由写实际改动及其依据。脚本会核对“原句 37 词”“改文 35 词”等可识别的明确说法。也可用 `"reason_word_counts":{"source_excerpt":37,"revised_excerpt":35}` 记录。计数范围是该条摘录，英文以空白分词。解释证据归属时，回看完整句和相邻段落。区分实验条件、公式变量及研究者的观察，行内数学排版本身无法说明数值的角色。

`verify` 按受保护词在原文和改文中的实际位置核对。启用 `--allow-hedge-adjust` 后，只有能覆盖同一处变动的有效 `hedge_adjust` 条目可以将该发现归入 `explained_changes`，报告会标出 `edit_id`。在理由里提到别处的同一个词无法核销对应句子的审计项。数值、公式和引用变动继续列入待核对项。处理错误告警时，单独解释上下文和判断依据。

## 双语翻译取舍

可在同一份台账的 `translation_choices` 数组中记录术语、组别、单位和引用形式等取舍。`pair_id` 对应双语 Markdown 段号，摘录分别来自成品中的主稿与译文。脚本核对实际出现的位置，导出时在 Markdown 台账中附上对照表。

```json
{"translation_choices":[{"pair_id":"S2","source_excerpt":"处理组","translated_excerpt":"treated group","reason":"沿用文中的试验分组称谓。"}]}
```

## 来源核对与作者问题

回读疑点所在句及上下文，再查用户提供的同口径来源，包括表头、单位、图注和作者原话。先判断材料是否已能唯一确定所指、条件或归属。能确定时，在修改理由或来源核对中写明结论及材料位置。保留无法消解的原意，只提出会影响成稿的具体问题。交付前回查清单，已有肯定结论的事项从作者问题中移出；核对范围限制可单独说明。

结构化交付可以在同一台账加入可选的 `source_checks` 数组。每项使用原稿中能唯一定位的 `source_excerpt`（或同时给 `source_start`）、`location` 和 `finding`。已定案项填 `"status":"resolved"`，位置写可复核的来源坐标，结论写明解决依据；真正待确认项填 `"status":"author"`，位置写原稿坐标，内容写仍需回答的问题。验收分别输出到 Markdown 台账，作者问题同时进入 `result.json` 的 `version_and_boundaries.human_confirmation_needed`。脚本检查字段及原稿摘录位置，来源是否足以定案需人工核对。任务另有自定义未决字段时，对照同一份作者问题清单填写。

同一事项只保留一种状态。持续跟踪时可给事项加稳定的 `issue_id`。相同 ID 或未编号且原文位置和事项文字完全相同的记录如果出现两种状态，验收报错，冲突项暂缓发布。
