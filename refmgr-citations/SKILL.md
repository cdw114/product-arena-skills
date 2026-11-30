---
name: refmgr-citations
description: 整理论文稿件的引用和参考文献库。用于按首次出现或著者—出版年重排并同步正文、图注和文献表，插入有来源的引用，合并重复导出并保留预印本/正式版关联，转换 GB/T 7714—2015、APA 7、BibTeX、RIS 或 JSON，以及核验 DOI/元数据或逐句检查论断与引用的对应关系。
---

# 参考文献与引用管理（refmgr-citations）

用确定性脚本负责解析、去重、编号、格式渲染与契约检查；模型负责定位待补引用的论断、确认跨语言译名，并根据实际材料判断引用是否支持论断。严格保留稿件原论断、数值、单位和术语。

## 适用范围与运行约定

- **适用**：稿件与参考文献库的去重合并、首次出现顺序重排、格式转换（GB/T 7714—2015 / APA 7 / BibTeX / RIS / JSON）、补引锚点放置、DOI 与元数据核验、引用编号一致性与逐句论断核验。
- **不适用**：脱离所供材料虚构参考文献、无来源补造实验数据、或纯全文翻译/润色。
- **Harbor 与本地路径约定**：在 Harbor 评测环境中读取 `/input/case.json`（含 `output_contract`、`materials`、`style`）和 `/input/task.md`，工作中间文件写 `/app/work`，最终交付写 `/app/output`；本地 Windows/macOS/Linux 环境可用 `--input`、`--work`、`--out` 指定等价路径（如 `python "$SKILL_DIR/scripts/run_case.py" --input ... --work ... --out ...`）。令 `SKILL_DIR` 为本 `SKILL.md` 所在目录（不要假设当前目录是 `SKILL_DIR`）。
- **预算与早落盘**：遵循 64 次模型请求 / 900 秒 / 单次 ≤16384 tokens 预算。脚本阶段零模型消耗，并会第一时间写出初始 `result.json`。

## 1. 读取输入并选择动作

优先用显式 `--task` 动作（支持 `+` 组合），避免把输入文件名、扩展名或否定要求误触发为多余操作；重复运行须从同一份原稿开始。

| 用户目标 | 动作 | 核心交付 |
|---|---|---|
| 检查 DOI 或核验元数据 | `verify:doi` 或 `verify` | `result.json` 中的 `verification` 报告与风险分级 |
| 重排编号并同步文末表 | `renumber` | 改稿、`references_*.txt`、`citation_map.json`、`changes.json` |
| 只检查原稿编号与一致性 | `check` | `consistency` 报告与 `citation_map.json`（不改写原稿） |
| 补引用 | `insert` | 放置标记并同步编号后的改稿与文献表 |
| 合并库中重复条目 | `dedup` | `library_canonical.json`、合并依据、`version_links`、复核项 |
| 转换格式（支持多格式 `+` 组合） | `convert:gbt7714`、`convert:apa7`、`convert:bibtex`、`convert:ris`、`convert:json` | 对应格式的参考文献文件与 `field_report` |
| 逐句核验论断与引用 | `consistency` | `claim_citation.pairs`、逐句判定与 `human_review` |

支持稿件格式：Markdown（`.md`）、纯文本（`.txt`）、LaTeX（`.tex`/`.latex`）、Word（`.docx`，保留标题层级与 Markdown 表格）和 PDF（`.pdf`，优先 PyMuPDF 恢复数字上标引用 `^[n]` 并剥离跨页页脚，再回退 `pdftotext`/pypdf）。**能力边界**：纯扫描件 PDF 或无上标几何信息的纯文本抽取（`pdftotext`）无法从化学式/单位混排文本中猜测上标数字；若文献表非空但检出 0 处正文引用（`no_citations_detected`），脚本会诚实将 `status` 降级为 `partial` 提示改用 `.tex`/`.docx`/`.md` 源稿。支持文献库格式：BibTeX、RIS、JSON、CSV、CNKI 标签文本；未单供文献库时自动从文末参考文献表提取（支持 `1.` 独占一行与 Nature/ACS 末尾括号年份格式）。

```bash
# 示例 1：仅核验文献库 DOI
python3 "$SKILL_DIR/scripts/run_case.py" --library /input/library.bib --task verify:doi --out /app/output

# 示例 2：Harbor 综合任务（首轮探测 + 生成待判断条目与工作素材）
python3 "$SKILL_DIR/scripts/run_case.py" --input /input --out /app/output --work /app/work
```

`--online` 允许通过 Crossref API 比对 DOI 元数据；离线环境或远端失败时保留未核实状态，不阻断本地检查。

## 2. 去重、重排与格式转换

- **严格同号同步与格式边界**：顺序编码制从正文（含中/英文 `word[1]`、图注、附录）按首次出现计算单一映射，自动跳过代码块与 `$...$`/`$$...$$` 数学公式区间，同一处相邻标记（如 `[1][2]` 或 `[1]\cite{k}`）自动合并排序，并保留 `\cite[Sec.~3]{k}` 等可选定位符（渲染为 `[n, Sec. 3]`）。仅执行 `renumber`（不含 `convert`）时，LaTeX 稿件保留原有 `\begin{thebibliography}{width}` 宽度参数与 `\bibitem` 原文条目（仅按首次出现重排，不强行改写为 GB/T 格式）；显式指定 `convert:*` 时才按目标规范渲染并导出对应文献表；稿末文献表与独立导出由 `check_numbered_output` 回读校验。
- **APA 7 排序、句式大写与无库回退**：`convert:apa7` 或著者—出版年制自动按第一作者姓氏与年份字母序排列（中文条目按常用姓氏拼音排序），英文题名按 APA 7 句式大写（保留 `CO2`/`CoPc`/`BERT`/`ReLU` 等缩写与专有名词），页码区间使用 en dash（`120–133`），中文作者段自动补齐句点，同作者同年自动分配 `2020a / 2020b` 并在正文与文末同步（保留中文原稿全角括号 `（...）` 与图注前缀如 `数据改编自`）；Markdown 稿件内的 APA 文献表条目间自动空行分段；支持从无编号或多行换行（含 PDF 抽取）文末文献表回退解析并在显式 `convert:*` 时按字段渲染。
- **版本保留与跨语言去重**：同一预印本的重复导出（含 `arXiv` `v1/v7` 及 `ChemRxiv`/`bioRxiv`/`medRxiv`/`Research Square` 等带 `.v1/.v2` 后缀的版本化预印本 DOI）自动合并并保留更新版本与完整作者列表；预印本与期刊/会议正式版各自保留条目，即使预印本修订年份晚于发表年份，题名精确相同且第一作者一致时仍写入 `dedup.version_links`。中英译名对在未提供 `--translations` 时会进入 `dedup.needs_review` 并使 `status=partial`，确认后须通过 `--translations translations.json`（`[[中文题名, English title]]`）重跑完成合并。详细规则见 [rules.md](references/rules.md) 与 [format-map.md](references/format-map.md)。

## 3. 插入引用与逐句证据核验

1. **补引（`insert`）**：仅在任务要求补引用时，识别需要来源支撑的论断并从文献库选出有证据的条目。按 [rules.md](references/rules.md) 生成 `insertions.json`（含 `sentence`、`anchor`、`ref_keys`、重句消歧 `paragraph`、`why`；`form` 支持 `numeric`/`author-year`/`parenthetical` 行内占位与 `footnote` 脚注，脚注按实际脚注顺序从 `[^fn1]` 编号），通过 `--insertions insertions.json` 重跑。未命中或有歧义的条目会记入 `result.json.skipped_insertions` 而非静默丢失。**若任务同时要求 `insert+consistency`，须先带 `--insertions` 运行一次以取得插入后的最终 `cid`，再填写 `claim_matches.json`**（此时 `claim_citation.pairs` 中的 `claim` 仍可能含重排前占位符如 `\cite{key}`，`claim_focus` 可省略行内标记，脚本也支持按 `(claim_focus, ref_id)` 兜底对齐）。
2. **逐句核验（`consistency`）**：先跑一次脚本获取 `result.json.claim_citation.pairs` 与辅助材料摘要（如有 `/app/work/supporting_materials.json`）。对每对 `(cid, ref_id)` 对照可查看的材料（摘要、补充材料、图表）给出判定：
   - `supports` / `mismatch`：必须提供原句对应的 `claim_focus`、`basis` 以及 `evidence`（`kind`: `abstract|full_text|figure|table`、`source`、`locator`、`excerpt`）。
   - `insufficient`：材料缺少所需数值、条件、正文或原图/原表出处时使用，并在 `basis` 中写明下一步待核对材料。
   - `not_in_library`：未解析或库外条目由脚本自动标注，不编造支持关系。
3. **回填重跑**：写入 `/app/work/claim_matches.json` 后带 `--claim-matches /app/work/claim_matches.json` 重跑脚本完成校验与状态汇总。更多判定边界与常见错漏见 [failure-modes.md](references/failure-modes.md)。

```json
[{
  "cid": "C002",
  "ref_id": "R001",
  "claim_focus": "Transformer 架构摒弃了循环结构",
  "verdict": "supports",
  "basis": "会议版摘要明确说明该架构舍弃了循环和卷积。",
  "evidence": {
    "kind": "abstract",
    "source": "library.bib#vaswani2017",
    "locator": "Abstract",
    "excerpt": "dispensing with recurrence and convolutions entirely"
  }
}]
```

## 4. 契约对齐与交付前自查

- 若 `case.json` 声明了 `output_contract`，脚本已内置 `revised_manuscript`、`references_gbt7714`、`references_apa7`、`references_bibtex`、`references_ris`、`verification_report`、`claim_audit` 等常见别名；若仍有自定义文件字段（如 `audit_summary_md`），**两步时序**：先探测或生成脚本产物并把自写报告写入输出目录，再在最终运行 `run_case.py` 时通过 `--output-plan /app/work/output_plan.json` 登记（支持 `{"deliverable": "<artifact键>"}`、`{"file": "output内已存在的相对路径.md"}`、`{"text": "..."}` 或内联 JSON 对象；`{"file": ...}` 要求目标文件在运行前已存在）。脚本会自动检查 `output_contract_check.missing`、`artifact_errors` 与 Python 类型匹配，无法满足的字段显式填 `null` 并将 `status` 诚实置为 `partial`。
- **交付门禁**：确认 `result.json.artifacts` 中每个文件均在输出目录内真实存在且无 0 字节空导出；核对 `manuscript_revised.*` 文末列表与 `references_*.txt` 逐行一致；确认 `status` 与 `status_reason` 真实反映待复核项（`citation_after_punctuation`、`citation_at_paragraph_end`、`future_year`、`not_in_library`、`pending` 论断、空文献库等）；确认正文原数字、数学公式、引用定位符（如 `Sec. 3`、`p. 4`）与原论断未被篡改。完整样例见 [examples/README.md](examples/README.md)。

## PDF 保真与来源归属

PDF 中无标题的连续编号文献表允许从编号序列定位，并保留 Methods 后续文献段。作者和单位区用保护标记保留，重排时排除。无法确认类别的上标保留其上标结构供复核。

重排交付增加 `fidelity` 报告，比较受保护区域和引用之外的文本。比较失败时保留问题报告，暂缓交付改稿。该项用于检查文本改写，原始 PDF 的抽取质量还需依据字形位置核对。

非摘要证据需登记 `evidence_source_role`，可用 `cited_work`、`manuscript_result`、`supplement_result`、`correction`、`citation_attribution`。引用归属证据可定位主稿如何使用来源，实质支持关系需要对应内容的证据。补充材料按独立编号空间定位，作者更正记录影响范围。`evidence_source_verified` 仅表示脚本已完成的来源核对，正文与图表仍需阅读核查。
