# PDF、证据与运行细则

## PDF 核对

PyMuPDF 恢复正文数字上标为 `^[n]`。降级到 pdftotext 或 pypdf 时，几何信息可能丢失；原 PDF 的字形位置仍须人工核查。支持无标题连续编号文献表及 `ref. 12`、`refs. 12–14` 等正文指引。段间 Methods、出版声明、版权及许可说明留在原处，独立文献表汇总各段。疑似单位指数等非引用上标保留其结构。比较受保护区域和引用以外文本失败时，保留 `fidelity` 问题，暂缓交付改稿。

`supporting_materials.json` 的 `excerpt` 最多 20,000 字符。长辅助 PDF 的 `extracted_path` 指向工作目录内完整提取文本，`extraction_engine` 标明工具。优先搜索所需人名、题名和 DOI，分开定位题录与正文引用；在原 PDF 核对正文实际用法和物理页码。提取覆盖不足或无正文定位时说明缺口。

## 证据与交付

非摘要证据角色可用 `cited_work`、`manuscript_result`、`supplement_result`、`correction`、`citation_attribution`。来源如何使用某条参考文献可用归属证据；论断的实质支持需要相应原文、图表或数据。补充材料按独立编号定位；作者更正记录受影响范围。`evidence_source_verified` 反映脚本核对结果，仍需阅读正文及图表。已带标记的待核引文可用 `claim_matches.json` 记录支持不足与所缺原页。判断示例见 [引用规则](rules.md#4-论断引用判定对得上)。

`--output-plan` 支持 `{"deliverable":"<artifact键>"}`、`{"file":"输出目录内已存在的相对路径.md"}`、`{"text":"..."}` 或内联 JSON。`output_contract_check` 报告缺项、产物错误与类型校验；未满足的字段为 `null`，状态为 `partial`。

## 特定格式

- LaTeX 仅重排时保留 `thebibliography` 宽度和原 `\bibitem`；显式 `convert:*` 才按目标重渲染。保留 `\cite[Sec.~3]{k}` 等定位符，跳过代码块和数学区，合并相邻引文。
- APA 7 同作者同年后缀按当次导出集合计算。同步改稿按已引集合分配后缀；单独格式转换导出全库。其余样式见 [格式映射](format-map.md)。
- 预印本重复导出可按版本化 DOI 合并；正式版另留。跨语言题名用 `--translations` 提供 `[[中文题名, English title]]`。
- 补引 `form` 可选 `numeric`、`author-year`、`parenthetical`、`footnote`。脚注按出现顺序从 `[^fn1]` 编号。重跑时脚本可按 `(claim_focus, ref_id)` 对齐判定，焦点可略去行内标记。
