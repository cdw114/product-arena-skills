# 成稿语义复核

PDF 入库后先查看 manuscript_index.json 的 extraction、reflist_n 和缺失编号。`pdf-pNNN-cN-bNNN` 定位块带文件、页码和栏位。跨行证据可用图表标签或 `pdf-pNNN-cN-col`，以原文摘录限定具体位置。参考文献抽取为零或存在缺号时，核对相应页面并保留原条目。

证据行从交付正文原句起查，用实际文件、从 1 起算的 PDF 物理 `page`、定位和短摘录一起复核。沿证据表中的交叉引用查到最终书目和原页，确认作品身份、年份和支撑的分句。引用架构论文后另陈述本文采用的版本或测量结果，给后者标主稿方法或结果位置。图表核对图内标签及图注，摘录保留数值条件。PDF 编号书目用 `locator_type: bibliography`，`locator` 填附件原编号，`excerpt` 填原条目片段。书目行只用于确认题录；转述的科学结论另定位到附件正文并用 `attributed_ref_id` 记录被转述作品。`ref_id` 单独使用时指所引作品的摘要或笔记，也可配合书目定位核验身份。同一句有多个来源时，在 facts 按分句记录。

补充材料和作者更正独立定位。source_file 写实际来源文件，correction 的 source 另填 applies_to，说明覆盖的图、结论或版本范围。在交付给读者的证据表中，分别列出原图所在页和更正自身所在页，并说明更正涉及哪个数据点或整张图的误差定义。相同数字引用在各文档中分别编号。补充材料文献使用 library.json 中独立的 citekey，或显式 source_file 加原编号解析，交付时以 citation_map 核对身份。

主稿指定与材料角色可用 `case.json.manuscript` 和 `case.json.materials`。后者的 `kind` 可标 `supplement`、`notes` 或 `correction`。局部任务用 `--parts` 指定范围，保留范围外原文及原引文编号。定稿自定义字段写在 `work/contract_values.json`。题面另要求可读证据文件或指定文件名时，按题面保存并核对 `result.json` 的指向。

对方法归属、跨类别基线和数字比较，facts 可记录 subject、metric、condition，必须与所引摘录对应。唯一性及排他性比较需要原文的直接依据。复核还需核对均值、误差、单位和实验条件的完整对应关系。术语同义、原文措辞强弱和科学含义由复核者判断。

PDF 恢复的文献记录带 raw 原条目及 unverified_metadata 标志。原条目使用 et al. 时保留 authors_truncated，不补造作者名单。主文编号、补充材料编号和内部 citekey 分别记录。重复原编号会报告歧义，缺失编号保持未解析。

finalize 用当前正文解析引用并生成唯一的文献表。稿件附带的文献表和编号映射留在工作稿，交付使用结构化文献库生成的条目。output/source-map.json 同时绑定最终正文和复核稿哈希。正文或段落一旦变更，重新核对实际稿件并更新对应复核。旧复核会标记 stale，匹配失败的论断会保持 partial。work/audits 保存各版审计和稿件快照。

首稿、修订稿和最终报告使用同一个篇幅口径。`scripts/check_length.py DRAFT --min MIN --max MAX --unit words` 验收词数，`--unit characters` 验收去空白后的字符数。计数排除标题、交付说明、出处映射、文献表和引文标记。同一括号引用只删除一次，行内公式按一个词计。正文使用分部标记或可识别的章节标题。定稿计数见 `result.json` 的 `result.prose_counts`。

对题目要求或正文概述涉及的关键机制，在 `review.json.coverage_checks` 中记录 `requirement`、`source`、`draft_excerpts`、`coverage` 和 `missing`。source 使用下文的定位格式，draft_excerpts 为正文原句列表。coverage 为 covered、partial 或 missing。判断缺失前搜索正文中的同义表述，只有仍缺失的机制才列入 missing。已出现机制但输入来源不清时，将问题限定到输入来源。脚本检查依据及对应原句，语义覆盖由复核者读原文判断。

题目要求比较最接近的方法时，在 `review.json.direct_comparisons` 中逐项记录 `work`、`role`、`source` 和 `draft_excerpt`。role 用 prior_work 表示既有方法，用 ablation 表示本文内部消融。draft_excerpt 必须出现在 Related Work 正文。原文未指定最近方法时，填写 `not_specified_reason` 和所检查章节的 source，并在正文限定比较维度。

运行 audit 后将 work/review.template.json 复制成 work/review.json。模板记录正文哈希和逐段哈希；正文更改后需要重新复核受影响的内容，并更新整体哈希。模板只是待填记录。

每段的 verdict 用 supported、partial、unsupported 或 pending。rationale 说明主要事实和推论如何得到支持，sources 保存 locator_type、locator、excerpt，可选 source_file。文献摘要的来源用 ref_id、excerpt；方法和结果的来源使用主稿的真实章节、图表和引文。含多个关键事实的段落应为这些事实分别给出依据。

## 事实逐条核对（facts）

定位正确只说明指针指得着，不说明那句话是真的。凡是段落里出现方法步骤、架构组件、指标、基线或实验条件，就必须写出 facts 数组，每条给出三样东西：

- claim：正文中的原话（脚本会核对它确实出现在这段话里）。
- dimension：architecture、method_step、metric、baseline 或 condition。
- source：locator_type、locator、excerpt，指回真正写着这句话的原文。

检查定位、稿件原句、证据强度和术语。PDF 软连字符、正式术语的缩写和同义转述可能产生词面差异。确认意思一致后，在该条事实填 paraphrase_rationale，具体解释术语或转述怎样对应到摘录。该字段只用于解释词面差异。

必然性、排他性和能力否定需要定位到正文的具体断言并逐句核对。例如原文的 often 只支撑频率限定，稿件出现 must 时应核对原文有无同等强度的依据。原文只描述若干实验所做的事时，将范围限定到这些实验。百分数与百分点评估按同一尺度核对，均值和误差必须成对出现。科学含义仍由复核者对照上下文判断。

概述模块的整体结构时，对照原文逐项检查关键组件，并区分不同机制的输入来源和作用。即使没有“仅”“只有”等词，枚举组件或声称某些机制构成完整设计的句子也要做这项检查。发现影响方法描述的遗漏时，补写后重新复核。核对比较基线时，在原文找到对应实验的读数。

## 相关工作比较（comparison）

有实质比较的段落填写 comparison 的 question、dimension、works、difference、condition。works 为至少两项工作的 ref_id 或两条路线。删除转折词后，difference 仍应说明共同维度上的实际差异。用于铺垫、介绍单条路线或归纳的段落，可在 comparison.context_reason 说明用途，保留该段的事实证据，并在同一节的比较段完成对照复核。

脚本判定一段是否真的在比较，看的是有没有把两项以上工作放到同一维度上：

- 一句话里同时涉及两项以上工作，或出现 前者/后者、the first/the second 一类承接说法，且至少两项工作在本段出现，才算成对。
- 成对之外还必须落到同一维度或点出实际差别，否则只是并列罗列。
- 只有 相比之下、however、但是 这类转折词的段落不算比较；脚本会报 comparison_word_without_comparison 或 no_shared_dimension。

发现只是逐篇摘要时，先重写段落再复核。

声称“最接近”“直接可比”或指定主要基线时，逐项对照原文的比较对象、数据和设置。作者组织的路线比较需要表明比较维度；若原文明确指定本文的直接对照，应准确保留其身份。与原文自述冲突的比较关系属于事实问题。

先明确比较对象的共同定义，再核对各路线的推断步骤、独立校准、模型假设和不确定度。逐项问去掉某个条件会影响路线自身读数、两者的解释，还是只影响额外的一致性检验。若原文只在某个组合下报告结果，保留该组合，不推为全局必要条件。复核转述时在事实来源或 `paraphrase_rationale` 记下谁提出了什么、经哪份附件看到，以及措辞是报告结果、推测还是质疑。间接核实的条目可在 `source` 记 `attribution`，说明转述者和附件。撰写贡献句时逐句查找主稿中实际完成的分析，尚缺的检验写成待验证问题。

coverage_decisions 记录关键文献候选的取舍。已有正文引用的候选自动视为覆盖。省略候选填 decision=omit，reason 说明它与当前研究问题的关系及为何省略。候选清单来自材料，复核者还应补充材料中最接近本文的对照方法。

gap_assessments 每项填写 gap_id、scope、missing_evidence、actual_test、coverage、rationale、sources。scope 记录检视了哪些工作、哪些条件；missing_evidence 说清所缺证据；actual_test 说明本文实际验证了什么。

- covered 表示当前限定的空白已被对应证据回答。
- partial 填 remaining_limits 和 revised_claim，将收窄后的 revised_claim 写入正文。
- unresolved 表示材料不足，说明欠缺证据，交付保持 partial。

例子：空白涉及跨域验证，主稿却只报告同域消融时，不能认定已覆盖。可以把问题收窄到同域条件下的组件作用，并在正文交代研究范围。完整跨域试验则应给出源域、目标域、指标、基线和对应结果位置。

四个验收情形包括完整覆盖、同域消融冒充跨域验证、只有摘要且证据不足、仅覆盖空白的一部分。复核报告须与正文措辞及交付状态相符。脚本核对记录、出处和修订落地，证据的科学含义由阅读原文的复核者判断。
