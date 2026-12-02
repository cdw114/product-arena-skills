# papertrans 按需操作

正常翻译流程见 [SKILL.md](../SKILL.md)。遇到选区偏差、解析问题或需要验收时，查阅相应小节。下文的 `$OUT` 指本次独立工作目录，CLI 命令从 Skill 目录运行。

## 选区、PDF 校正与 OCR

### 范围、结构及证据修复

- 按物理页翻译时，跨页合并段会裁切到指定页，范围外文字作为衔接上下文。校正过的跨页段若无法确定各页文字，会记录范围不确定项，先根据 PDF 拆清页内内容再完成核验。
- 原文校正可同时指定 `role`、`locators`、`merged_segments` 和 `table_rows`。例如公式合并时填写 `merged_segments: ["S027"]`，程序收集被合并段的原文坐标。需要更正坐标时，给出 `locators: [{"page":4,"bbox":[x0,y0,x1,y1],"block":"源块号"}]`。按实际页面填写数字。
- 重建表格时将 `role` 设为 `table`，保留原表的行、列、分组标题和注释。Markdown 管道表与制表符表均可核对对应单元格的数值。记录所有被并入的碎块，再排除它们。未登记归属的排除项会进入范围未解决清单。
- 对照 PDF 核对页码、节标题、图表编号、表注和脚注。节选择器按正文引用跟随编号脚注。图注按编号选择，例如 `--figure 4`，段号随解析结果变化。需要自动检查独立的 PDF 清单时，在 case JSON 写 `scope_expectations`，例如 `[{"page":11,"role":"caption","prefix":"Figure 4.","count":1}]`。用 `count:0` 核对应排除的内容。
- `verify.json.summary.scope_coverage` 对照选区统计实际交付的段。独立 PDF 锚点缺失会进入范围未解决项。
- 中文回填允许将 `5 days` 转为 `5天`。核验会统一日期和时间单位，月份 May 不作为情态词计数。确认数值与单位一致，保留原始保护项供复核。

先从 case 和 task.md 确定应译范围。全文省略范围参数。指定局部时给每次 prepare 附上相同选择器，例如 `--section 3 --table 2 --figure 4`、`--pages 2-4` 或 `--segments S003..S005`（支持数字章节、附录 `A`/`Appendix A`、`Abstract` 与页码区间）。若解析后仍有极少数图表残留碎块混入段落，可用 `--exclude-segments S010` 排除并记入 `excluded_blocks`。也可用 `--scope` 读取 `{"sections":["3"],"tables":["2"],"figures":["4"],"pages":["2-4"],"segments":[],"exclude_segments":[]}`，或由 `case.json` 的 `translation_scope`/`scope` 提供这些字段。核对 `plan.json.scope.selections` 的段号、角色和 `unresolved`。通过原 PDF 确认漏掉的范围或表格后，可以加上对应段号，保留仍未查明的问题。

查看 `plan.json.source_issues`。接续后的段可用 `locators` 回看两处原文。若公式仍断裂或公式符号错位，打开对应 PDF 检查，确认后通过 `--source-corrections FILE` 重跑 prepare。文件示意为 `{"S005":{"before":"当前完整抽取段","after":"核实后的完整原文段","reason":"对照 PDF 第 1–2 页确认"}}`。`--source-corrections` 会自动将校正条目写入 `result.json.change_records`，无需再手工重复执行 `record-change`。确认不了时，翻译可见部分并保留残片和定位。
对识别为原式括号不平衡的公式，先核对原页。若确认原式确有同样的缺口，在 `--source-corrections` 条目填写相同的 `before` 和 `after`、核实依据及 `"literal_source_verified": true`。装配保留原式和歧义提示。`bilingual.json` 与 `result.json.uncertainty.source_notes` 保留该说明和定位。

`warnings` 提示文字层缺失或文字太少时，先检查对应页，再将可用的 OCR 文本写进 `$OUT/ocr_pages/P{n}.txt` 并用 `--ocr-dir "$OUT/ocr_pages"` 解析。已有 OCR 文字层的扫描页，按 `plan.json.source_issues` 的页码和坐标核对公式、上下标、式号和符号，例如花体 𝒩 与普通 N。核对后用校正条目登记，已正确的段可以用相同的 `before` 和 `after`。余下待复核项见 `result.json.uncertainty.pending_source_review`。无法补齐文字层时保留页码和原因，继续处理其余页。

## 复核与发布细节

输出 `verify.json.summary` 下的 `verdicts`、`issue_counts`、`placeholder_integrity` 与 `semantic_review`（逐段细目在 `verify.json.segments`，全局术语一致性在 `glossary_used.json.{consistency, consistency_rate}`）。处理原则：

| issue | 级别 | 处理 |
|-|-|-|
| `missing_translation` / `placeholder_*` / `numbers_missing` / `xref_mismatch` / `citation_mismatch` / `placeholder_leftover` / `numeric_pair_mismatch` | fail | **必须**重译该段：把该段 `masked` 单独重翻，用 `merge-translations` 更新 translations.json，再 verify |
| `placeholder_order_changed` | warn | 看 `pairs`：年份/状语前移这类合法语序调整可保留；数值与名词配对可疑就重译 |
| `numbers_added` / `units_missing` / `negation_possibly_dropped` / `hedging_possibly_dropped` / `too_short_*` / `too_long_*` | warn | 看一眼该段，确实丢了否定/单位就重译；是译文表达差异（如"两"vs"2"）就保留，它会进入 result.json.uncertainty.warn_segments |
| `translator_unsure` | info | 保留，汇总到人工确认清单 |
| `duplicate_groups` | 任意 | 两段译文完全相同 → 几乎必是复制错误，重译其中一段（源文本身相同的图表标签除外） |

用剩余预算复核 `verify.json.review_queue`，优先检查“分别”、否定、比较方向和限定条件。队列中的待复核段在写入 `semantic_review.json` 前会故意显示 `verdict="warn"` 且 `issues=[]`（属设计行为，完成复核标为 `ok` 后自动转 `pass`）。每次对照几段原文和回填后的译文，检查数值对应哪个对象、结论在什么条件下成立以及指代是否改变。保存到 `$OUT/semantic_review.json`，按段号存 `{"revision":"复制队列中的 revision","verdict":"ok|error|uncertain"}`。发现错译或无法确认时附 `source_sentence`、`target_sentence`（原文和译文中可定位的连续片段）、`reason`、`suggestion`。若 `verify.json.review_warnings` 提示 `stale_revision` 或 `unmatched_quote`，更新对应 `revision` 或引文片段。只修订有问题的段，保留占位符并重跑核验。

`review.md` 按严重程度展示原译文、页码、原因和改法。表格语义复核还要核对行标题、组别、统计量和限制条件。并列结局共享时间窗时，把时间放在所有结局之前。`shared_time_window` 复核项给出 `ok` 时，写明含该单元格的 `source_sentence`、`target_sentence` 和依据 `reason`。检查锁定术语回填后的整句，尤其是重复后缀。

`--publish /app/output` 会自动把 `bilingual.md`、`bilingual.json`、`glossary_used.json`、`verify.json`、`review.md`、`plan.json`、`result.json`（及若存在的 `translations.json`、`references.md`、`glossary_reviewed.json`）复制到 `/app/output/`，并自动把 `case.json` 中的 `output_contract` 字段投影和校验进 `result.json`。若选定范围内不含参考文献，不会生成 `references.md`（`result.json.result.references` 为 `null`）。若存在 `contract_errors` 会报告在 `uncertainty.contract_errors`。

`result.json` 字段：`case_id, task, status(success|partial|failed), target_lang, summary, result{文件}, evidence{源文件/解析器/作者/定位方式}, uncertainty{missing_segments, translator_unsure_markers, warn/fail_segments, term_inconsistencies, excluded_blocks_not_translated, parser_warnings}, change_records, generated_at`。

可用 `record-change` 命令在装配前记录重译或术语修改（会自动写入 `result.json.change_records`）：

```bash
cd "$SKILL_DIR" && python3 -m papertrans.cli record-change "$OUT" --step retranslate --segments S045 --reason placeholder_missing --before "..." --after "..."
```

## 本地验收并留存证据

已有 `prepare` 和译文合并产物时，在该次运行的工作目录执行以下命令。把脚本路径替换为本 Skill 的 [验收工具](../scripts/verify_run.py) 路径，把 `--evidence` 指向独立且尚未创建的目录。目标语言须与 `prepare` 一致。

```text
python -B "/path/to/papertrans/scripts/verify_run.py" --work "." --evidence "/path/to/new-evidence" --lang zh
```

工具复制本次核验所需的输入，在证据目录用当前 CLI 重跑 `verify`。查看 `command.json` 中的命令、执行目录和退出状态，`verify.log` 中的输出，以及 `snapshot/verify.json` 和 `snapshot/review.md`。CLI 返回 0 表示没有 fail 段，返回 2 表示有 fail 段。另核对 `scope_coverage` 的 expected、present、missing、unexpected，逐项检查 warn 和语义复核队列。原 PDF 选区和装配后的 `result.json` 输出契约仍按本页的复核与发布说明检查。模拟译文的自检只验证程序链路。

## 预算、环境与异常

**请求预算规划**：`1（术语审核）+ n_batches（翻译）+ 允许 1 轮 fail 段重译（≤ n_batches）+ 1（终检）≤ 64`。若 `request_budget_estimate > 60`，加大 `--budget-tokens 4200` 重跑 prepare（每次回复上限 16k token，批内源文 ~4k token 时译文+JSON 开销约 6–8k）。

- 标准环境使用 Python ≥ 3.10。用 `pip install -r requirements.txt` 安装固定版本的 PyMuPDF。在离线环境中优先使用本机已有的锁定版本。`plan.json.run.parser_provenance` 记录实际加载的绑定、底层引擎、安装元数据和固定版本是否匹配。若解析回退至 `pypdf` 或 `pdftotext`，可在其中的 `fallback_errors` 查看原因。
- Windows 控制台需 `PYTHONUTF8=1`；所有 JSON 读写都用 `utf-8-sig`，模型写出的带 BOM 文件也能读。

- 每份 PDF 在独立工作目录里从首次 `prepare` 开始计时。同一 PDF、case ID 及目标语言下调整选区会保留起始时间。译文合并时用 `--origin model|manual|replay|simulation` 标注来源。首次翻译完成就执行 `verify`，随后再补救。可用 `record-change --elapsed-s` 记录看图、人工校正和语义复核的实际用时。`result.json.run` 和 `run_events.jsonl` 记录实际操作及耗时。模型请求和 token 是否达到上限，以运行器提供的计量为准。
- 模型步骤：术语审核 1 次；翻译 n 次（≈8–16）；重译 ≤ n 次；总请求 ≤ 1+2n+1，n ≤ 28 时满足 64。
- 若 900 s 快到期而批次未完：先 `verify` + `assemble`（未译段自动 fail → partial），把产物写进 `/app/output`，再继续；**任何时候 /app/output 都要有一份可交付的 result.json**。

### 异常处置

| 情况 | 处置 |
|-|-|
| 无文字层 / 扫描件 | 见本页选区校正说明。OCR 可用则 OCR，否则标 `not_translated: no text layer`，继续其余页 |
| 公式/表格是图片 | 公式块保留图片位置描述（`[公式图: p.5 bbox …]`），不要臆造 LaTeX；表格文本若可抽取照常翻译，表头数字受占位符保护 |
| 参考文献无法解析 | 参考文献默认不翻译、原样写入 `references.md`；解析失败不进入 segments，不影响正文 |
| 原文残缺 / 语言混杂 | 残缺处保留原文 + `[待确认: 原文残缺]`；非目标语言片段（如德语引文）保留原文并标注 |
| pymupdf 不可用 | 自动回退 pypdf/pdftotext，无字体信息 → 标题/作者识别变弱，`plan.json.warnings` 会提示；在 result.json 说明 |
| 术语表校验失败 | 按 `glossary_errors` 修；一词多译必须拆成两个 term_id |
| 译文 JSON 解析失败 | 该批模型输出不是合法 JSON → 重试该批一次，仍失败则把该批段落标 fail 继续 |
