# 成稿语义复核

PDF 入库后先查看 manuscript_index.json 的 extraction、reflist_n 和缺失编号。`pdf-pNNN-cN-bNNN` 定位块带文件、页码和栏位，优先用于原文回查。参考文献抽取为零或存在缺号时，核对相应页面并保留原条目。

补充材料和作者更正独立定位。source_file 写实际来源文件，correction 的 source 另填 applies_to，说明覆盖的图、结论或版本范围。相同数字引用在各文档中分别编号。补充材料文献使用 library.json 中独立的 citekey，或显式 source_file 加原编号解析，交付时以 citation_map 核对身份。

对方法归属、跨类别基线和数字比较，facts 可记录 subject、metric、condition，必须与所引摘录对应。唯一性及排他性比较需要原文的直接依据。复核还需核对均值、误差、单位和实验条件的完整对应关系。术语同义、原文措辞强弱和科学含义由复核者判断。

PDF 恢复的文献记录带 raw 原条目及 unverified_metadata 标志。原条目使用 et al. 时保留 authors_truncated，不补造作者名单。主文编号、补充材料编号和内部 citekey 分别记录。重复原编号会报告歧义，缺失编号保持未解析。

finalize 生成绑定最终正文哈希的 output/source-map.json，外部修改正文后需重新审计与交付。work/audits 保存按正文哈希分开的审计和稿件快照。映射中无法对应最终正文的论断会保持 partial。

首稿、修订稿和最终报告共用 `scripts/check_length.py DRAFT --min MIN --max MAX`，其计数函数与 audit 相同。只统计正文，排除标题、交付说明、出处映射、文献表和引文标记。同一括号引用只删除一次，行内公式按一个词计。正文使用分部标记或可识别的章节标题。超限时修订后重新计数，报告引用实际结果。

对题目要求或正文概述涉及的关键机制，在 `review.json.coverage_checks` 中记录 `requirement`、`source`、`draft_excerpts`、`coverage` 和 `missing`。source 使用下文的定位格式，draft_excerpts 为正文原句列表。coverage 为 covered、partial 或 missing。判断缺失前搜索正文中的同义表述，只有仍缺失的机制才列入 missing。已出现机制但输入来源不清时，将问题限定到输入来源。脚本检查依据及对应原句，语义覆盖由复核者读原文判断。

题目要求比较最接近的方法时，在 `review.json.direct_comparisons` 中逐项记录 `work`、`role`、`source` 和 `draft_excerpt`。role 用 prior_work 表示既有方法，用 ablation 表示本文内部消融。draft_excerpt 必须出现在 Related Work 正文。原文未指定最近方法时，填写 `not_specified_reason` 和所检查章节的 source，并在正文限定比较维度。

运行 audit 后将 work/review.template.json 复制成 work/review.json。模板记录正文哈希和逐段哈希；正文更改后需要重新复核受影响的内容，并更新整体哈希。模板只是待填记录。

每段的 verdict 用 supported、partial、unsupported 或 pending。rationale 说明主要事实和推论如何得到支持，sources 保存 locator_type、locator、excerpt，可选 source_file。文献摘要的来源用 ref_id、excerpt；方法和结果的来源使用主稿的真实章节、图表和引文。含多个关键事实的段落应为这些事实分别给出依据。

## 事实逐条核对（facts）

定位正确只说明指针指得着，不说明那句话是真的。凡是段落里出现方法步骤、架构组件、指标、基线或实验条件，就必须写出 facts 数组，每条给出三样东西：

- claim：正文中的原话（脚本会核对它确实出现在这段话里）。
- dimension：architecture、method_step、metric、baseline 或 condition。
- source：locator_type、locator、excerpt，指回真正写着这句话的原文。

脚本会把 claim 里的实词逐个拿到 source 指向的原文里找。找不到专有组件名（如编码器—解码器注意力），或找不到一半以上的实词，就判定这条断言与原文对不上。缺 facts 的一律不算核对完成；漏写某一类事实也要补上。一段里没有上述五类断言时不需要 facts。

实词匹配属于辅助筛查。词项一致仍可能存在否定、因果归属、程度限定或遗漏组件的问题。复核者应阅读完整原句及上下文，才能把 verdict 填为 supported。跨语言转述或同义表达触发未匹配时，记录待确认原因并对照原文修订。

概述模块的整体结构时，对照原文逐项检查关键组件，并区分不同机制的输入来源和作用。即使没有“仅”“只有”等词，枚举组件或声称某些机制构成完整设计的句子也要做这项检查。发现影响方法描述的遗漏时，补写后重新复核。核对比较基线时，在原文找到对应实验的读数。

## 相关工作比较（comparison）

有实质比较的段落填写 comparison 的 question、dimension、works、difference、condition。works 为至少两项工作的 ref_id 或两条路线。删除转折词后，difference 仍应说明共同维度上的实际差异。用于铺垫、介绍单条路线或归纳的段落，可在 comparison.context_reason 说明用途，保留该段的事实证据，并在同一节的比较段完成对照复核。

脚本判定一段是否真的在比较，看的是有没有把两项以上工作放到同一维度上：

- 一句话里同时涉及两项以上工作，或出现 前者/后者、the first/the second 一类承接说法，且至少两项工作在本段出现，才算成对。
- 成对之外还必须落到同一维度或点出实际差别，否则只是并列罗列。
- 只有 相比之下、however、但是 这类转折词的段落不算比较；脚本会报 comparison_word_without_comparison 或 no_shared_dimension。

发现只是逐篇摘要时，先重写段落再复核。

声称“最接近”“直接可比”或指定主要基线时，逐项对照原文的比较对象、数据和设置。作者组织的路线比较需要表明比较维度；若原文明确指定本文的直接对照，应准确保留其身份。与原文自述冲突的比较关系属于事实问题。

coverage_decisions 记录关键文献候选的取舍。已有正文引用的候选自动视为覆盖。省略候选填 decision=omit，reason 说明它与当前研究问题的关系及为何省略。候选清单来自材料，复核者还应补充材料中最接近本文的对照方法。

gap_assessments 每项填写 gap_id、scope、missing_evidence、actual_test、coverage、rationale、sources。scope 记录检视了哪些工作、哪些条件；missing_evidence 说清所缺证据；actual_test 说明本文实际验证了什么。

- covered 表示当前限定的空白已被对应证据回答。
- partial 填 remaining_limits 和 revised_claim，将收窄后的 revised_claim 写入正文。
- unresolved 表示材料不足，说明欠缺证据，交付保持 partial。

例子：空白涉及跨域验证，主稿却只报告同域消融时，不能认定已覆盖。可以把问题收窄到同域条件下的组件作用，并在正文交代研究范围。完整跨域试验则应给出源域、目标域、指标、基线和对应结果位置。

四个验收情形包括完整覆盖、同域消融冒充跨域验证、只有摘要且证据不足、仅覆盖空白的一部分。复核报告须与正文措辞及交付状态相符。脚本核对记录、出处和修订落地，证据的科学含义由阅读原文的复核者判断。
