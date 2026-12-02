---
name: refmgr-citations
description: 整理论文稿件的引文与文献库。覆盖补引、逐句核验、去重、重排、DOI 核验及 GB/T 7714—2015、APA 7、BibTeX、RIS、JSON 转换。
---

# 参考文献与引用管理

交付带页码的逐字引文时，可给 `--task consistency --claim-matches matches.json` 加上 `--source-pages pages_by_ref.json`。后者按规范库键组织，如 `{"R001":["物理页1文本","物理页2文本"]}`；每条判断的 `page` 保留原提交的整数页号。读 `claim_citation.pairs[].excerpt_page_check` 的该页匹配状态及所有命中页。未命中时核回原件中的措辞和分页。这个检查只比对连续引文，不改变引用支持判定。

核验带数值的摘引时，把输入物理页原文存为字符串数组 `pages.json`，将原稿引句存为 `claim.txt`，执行 `python scripts/numeric_context.py --pages pages.json --draft claim.txt --json candidates.json`。需要时用 `--metric 指标名` 指定检索词。回读命中的原页，先确定模型、数据集/任务、指标、单位，再核对表头和具体行列。若同口径读数不同，把正文及交叉来源的定位和读数都写进该引句的 `basis`，并记录实际结果待核。无候选时照常查原件。

原稿引用具体数值时，先找出所引正文句，再回看同篇同版相同模型、条件、单位和指标的表格行列与摘要。读数相冲突才登记；不同条件的读数分别说明。若只能返回 JSON，把出处、两处定位与读数、实际结果待核写进该句 `basis`。交付 `--claim-matches` 时可另填 `source_conflict`：`source` 与主证据一致，`purpose` 填 `quotation`（核引句）或 `result`（核实测结果），`readings` 每项含 `context`（同一对象、条件、指标、单位的描述）、`locator`（含页码和表格具体行列或正文节）、`excerpt`、`value`（数值字符串）。程序核对所填片段和读数，将待决事项列入 `human_review`；编辑须查原件确认确属同一口径。按题保留原稿，逐字引句可获支持，实际结果保留待核。

脚本解析、去重、重排并验收；阅读原文判断支持关系。保护署名、单位上标、原论断、数值和术语。

## 1. 读取输入并选择动作

Harbor 读 `/input/task.md` 和 `/input/case.json`（材料、样式、输出契约）。首次启动会写初始 `result.json`。预算 64 次模型请求、900 秒、单次 ≤16384 tokens；脚本零模型请求。

```bash
python "$SKILL_DIR/scripts/run_case.py" --input /input --work /app/work --out /app/output
```

`SKILL_DIR` 是本入口所在目录；本地替换三个路径。用显式 `--task` 选择动作，可用 `+` 组合；重跑用同一原稿与原库。

| 目标 | 动作 |
|---|---|
| 原稿引用编号自查 | `check`（不改稿） |
| 正文、图注、附录及文末表同步重排 | `renumber` |
| 补引 | `insert` |
| 逐句核对证据 | `consistency` |
| 合并重复导出 | `dedup` |
| 转格式 | `convert:gbt7714`、`convert:apa7`、`convert:bibtex`、`convert:ris`、`convert:json` |
| 查 DOI 或元数据 | `verify:doi`、`verify`；经授权可加 `--online` 查 Crossref |

稿件支持 Markdown、TXT、LaTeX、DOCX、PDF。文献库支持 BibTeX、RIS、JSON、CSV、CNKI 标签文本；可从稿末提取。离线核验保留未核实状态。

## 2. 核对来源与范围

- 区分原稿引用、来源论文正文实际引用、来源论文文末仅列出。分别给出正文页与原句、题录页与条目；只有题录或找不到正文标记时，写清可核对的范围。辅助 PDF 摘要见工作目录 `supporting_materials.json`；长 PDF 的 `extracted_path` 相对工作目录，按需搜索全文。核回实际 PDF 页、表格行列或公式和限定条件。
- PDF 优先用 PyMuPDF 恢复正文数字上标，保护作者与单位。跨页文献段与出版附注各留原处。扫描件或降级提取可能漏检，核对字形与页码；遇 `no_citations_detected` 可改用源稿。细节见 [PDF 与运行细则](references/workflow-details.md)。
- 手工读无引文句；`check+convert` 只核对编号与格式。保留作者计划。材料欠缺用 `insufficient` 并列出缺页或缺数据；局部证据勿推广至条件、对象或统计口径不同的整句。
- 核验具体数值时，回查同一版本内报告同一对象、指标和条件的正文、表格与摘要。若读数冲突，在 `evidence` 引出原稿对应的原句，在 `basis` 并列各处的页码、表格行列和读数，并说明哪一项仍待核。若题目核验逐字引句，可判该引句 `supports`，同时说明全文数值未定；若要确认实际结果，判 `insufficient`。保留稿件数值，以 `--claim-matches` 重跑并核对 `result.json` 中 `claim_citation.pairs` 的判定和理由。

## 3. 补引与逐句核验

1. 用 `--insertions` 提供 [补引锚点](references/rules.md)（`sentence`、`anchor`、`ref_keys`，同句重复加 `paragraph`）。句末补引核验整句；只支持完整独立分句时用 `after-claim`。范围过窄则保留原句，以 `scope_gap` 记录候选与差距，脚本列入 `deferred_insertions`。换引也按实际挂引范围核对。
2. `insert+consistency` 先带补引表在工作目录探测插入后的 `cid`；普通 `consistency` 直接读 `claim_citation.pairs`。按 [(cid, ref_id) 模板](examples/model/claim_matches.json) 填判定；`supports` 或 `mismatch` 必填 `claim_focus`、`basis` 和 `evidence`（`kind`、`source`、`locator`、`excerpt`）。非摘要证据登记 `evidence_source_role`；出处核对与论断支持分别写。库外标记由脚本处理。
3. 带 `--claim-matches` 重跑；联合补引交付加 `--require-insertion-support`。检查跳过、待核条目，并分别说明实际稿件动作及证据判定。

## 4. 契约对齐与交付前自查

- 同 DOI 重复条目合并，预印本与正式版分别保留并关联。待核译名确认后用 `--translations`。数字编号按首次出现统一；旧号沿原标记回链到原键、合并记录和新号。仅见于对照表的旧号注明原稿未出现。未引条目留在规范库和 `renumber.uncited`；同步 APA 7 稿末表只列所引，单独 `convert:apa7` 可导出全库。
- 核对正文、`citation_map.json`、稿末表与导出表可双向追溯，非引用内容和定位符保真；检查 `fidelity`、`status_reason`、复核项与文件是否存在。
- 按契约交付。自定义报告先写到输出目录，再通过 `--output-plan` 登记后重跑。检查 `output_contract_check` 的缺项和错误，保留真实待核状态。

仅按需查 [运行细则](references/workflow-details.md)、[引用规则](references/rules.md)、[格式映射](references/format-map.md)、[常见错漏](references/failure-modes.md)。维护与复跑见 [交接](docs/state/HANDOFF.md) 和 [离线样例](examples/README.md)。

RIS 的一个 KW 标签对应一个关键词；缩进续行接到前一项。同一关键词内可含多个英文单词。要求转换国标时，以公开入口输出的 references_gbt7714.txt 逐行同步文末表。手工交付期刊论文时也要保留 [J] 等文献类型标识及目标格式的出版项顺序。若作为去重依据的 DOI 已在原库提供，核对 canonical library、规范参考文献及可编辑稿的该条目都保留它；可将导出的条目直接用于稿末。
正文仅有 [1]、[2] 不能证明归属正确。按每个原始标记回查原稿末尾的作者、题名，再逐项对照新号题录。原材料未记录访问日期时，不用运行日期或当天日期补填。
对要求字符串数组的关键词字段，直接逐项返回完整字符串；作品归属可另列在编辑说明中。
电子资源标注 /OL 时，若材料已有稳定 URL，应将它带入条目；交付前按规范库核对它与作者、题名、年份属于同一作品。
如目标是本技能的 GB/T 导出，电子期刊、预印本的类型标识和存储库标识应直接采用 references_gbt7714.txt 相应条目，与稿末逐条对照。
