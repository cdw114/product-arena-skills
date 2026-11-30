---
name: academic-polishing
description: Polish or proofread Chinese and English academic writing, including papers, abstracts, theses, proposals, and reviewer responses. Use for 学术润色、校对、去翻译腔、去 AI 味、术语统一 or editing suggestions on a draft. Preserve factual details, evidence strength, and citation attribution. Summaries, literature searches, and content questions without an editing request are outside this scope.
---

# 写作02｜学术语言润色

## 确定用户要的结果

- 默认交付可直接使用的**润色稿**。用户只要正文时，直接交付正文。遇到会影响原意的歧义，尽量保留原句。有必要请作者确认时，按用户允许的形式单独指出。
- 用户要求**修改说明**时，附上关键修改及理由。需要逐句对照或完整留痕时，使用[修改台账](references/edit-ledger.md)。
- 用户**只要建议**时，指出原文位置、问题和可执行的改法。原文文件保留原样，建议完整交付即完成。
- 环境提供 **Harbor** 评测任务与产物契约时，按任务生成结构化产物。参见 [Harbor 运行约定](references/harbor-runtime.md)。

在写作02评测中，常规润色交付指定范围的完整改稿和逐句修改说明。先读案例的受众、目标文体、字数和术语表，再按段编辑。双语任务按原文顺序对齐中英文句，核对两种语言中的方向、限定条件和图表指向。已合适的句子原样纳入完整稿；在每个实际改动的位置记录原句、改句、修改类型及具体理由。

## 编辑与核对

1. 从原文和用户要求判断文体、语言及改动力度。默认最小编辑，修语法与标点、理顺冗余和翻译腔。应用户要求精简或重排时，保留各项主张及其证据。参见[文体与示例](references/register.md)。
2. 统一可确认指向同一概念的术语。长稿或已有术语表时，按[术语指南](references/terminology.md)核对。格式细节参见[语法、标点与格式](references/constraints.md)。
3. 把原文和改文按主张对应起来。拆句、并句后也逐项核对主体、对照组、条件、方向、数值与单位、统计算符、否定范围和限定词。确认每条引文仍然支持原来那项主张，方法与基金文本还须保留已完成工作和计划工作的时间关系。疑似数据错误交作者确认。参见[受保护内容](references/protected-spans.md)。
4. 短段落可直接对照原文复核。长稿、数据或引文密集稿件可用 `scripts/polish_audit.py compare --source 原文 --revised 改文` 辅助定位，以报告中的原文/改文上下文复核每项变动。`clean` 表示脚本未发现所覆盖的词法差异。润色后仍需回读判断事实归属和语义。

处理 PDF、更正函或双语交付时，读取[来源与双语核对](references/source-and-bilingual.md)。保留 PDF 提取的原始摘录作为初始化基线，记录文件和物理页码、印刷页码及段落边界。跨页续段合并，标题下引导段与结果段的取舍按题目说明并记录。科学计数法的可识别排版差异由审计按等价值比较，`normalization_map.json` 记录原始位置与规则。

回读主张时同时检查改稿、主张归属表和修改理由。特别留意输入条件、数据集版本、直接与间接比较、原始报告与人工复核、相同符号在不同实验中的含义。关键条件可以用台账的 `claim_checks` 固定到原文与改文片段。补充材料的内容先登记来源，题目允许新增事实时再写入正文。作者更正逐项判断是否已吸收及是否涉及目标段落，证据冲突保留原稿口径并列作者待确认项。
