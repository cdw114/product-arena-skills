# 写作、修改与验收

只交付替换行时，用代码块保留原行中未改动的 TeX 语法，包括列分隔符、行尾换行命令和注释。

PDF 更新后，把页审待办写到具体改动上。例如图题变更要核对该物理页的题文字样及显示完整性，将实际观察和结论记入对应新版 PDF 的记录。

## 逐项计划

Agent 从实际任务中提取要求，再用证据核对。以下仅演示接口，源文件、内容、行号和页码须替换为本次结果。

```json
{
  "fields": {
    "custom_summary": "根据本次任务和真实修改撰写的说明"
  },
  "requirements": [
    {
      "id": "table-width",
      "request": "保留表中数据，将指定表格放入单栏",
      "status": "done",
      "pages": [2],
      "evidence": [
        {
          "file": "fixed/sections/results.tex",
          "contains": ["\\begin{tabularx}{\\columnwidth}", "12.34", "\\label{tab:results}"]
        }
      ]
    }
  ],
  "page_reviews": [
    {
      "page": 2,
      "pdf_sha256": "从当前 result.json 的 build.pdf_sha256 读取",
      "outcome": "pass",
      "checks": ["表格边界在单栏内", "各数据行、单位和表下注释完整", "正文引用正确"]
    }
  ]
}
```

`requirements` 的 `status` 可为 `done`、`pending` 或 `blocked`。后两者写 `reason`，脚本将对应项标为未完成。完成项应附 `evidence`，其中 `file` 相对交付目录，`contains` 为文件中实际存在的字符串。可加 `line`、`end_line` 限定核对范围。证据可来自源码、diff、编译日志或本次生成的说明文件。总报告和 `result.json` 会在验收时刷新，证据宜直接引用稳定的源文件与日志。

每项 `pages` 列出受影响页面。先编译、查看页面，再写 `page_reviews`，最后调用 `delivery.py` 核对。它检查当前源码与 PDF 的哈希、证据文本和页码，并写入验收结果。Agent 负责判断符号、内容含义和版式。PDF 哈希变化后，旧页面记录失效。

页面检查写出 arXiv 编号时，脚本用可提取的该页文本核对可明确对应的编号。验收提示编号不符时，回看该页并更正检查记录。

## 公式

读取公式附近的定义和正文引用，逐个记录标签及原本编号。将过长公式按语义断行，在关系符处对齐。单一编号用 `equation` 内的 `split` 或 `aligned`，逐行编号按模板用 `align`。单位按任务与模板处理。完成后比较每个符号、上下标、正负号、等式项与原稿，查看 PDF 编号位置及正文 `eqref` 的实际结果。

## 表格

根据模板确定使用 `columnwidth`、`textwidth` 或局部 `linewidth`。为文字说明列设置换行宽度，例如模板允许的 `tabularx` 加 `X` 列。数值列保留全部数值、精度、单位与注释。跨页表在每页重复表头，核对第一页与后续页的标题、末行及页底规则。双栏模板需要跨页表时，先查模板推荐的环境及单栏切换约定。

在计划证据中保留受影响的行数据，尤其是负号、小数点、误差与单位。检查 PDF 中的每行折行、边界、分组表头和表下注释。将标签放在 caption 之后，并核对正文引用。溢出警告处理后仍要查看页面。

## 模板迁移

打开目标示例及类文件，确认引擎、作者宏、摘要与关键词、章节、致谢和参考文献要求。填写材料里已有的元数据，缺项逐条列出。以目标模板为基底移入原稿，保留全部公式、表格和文献键。模板内部已加载的宏包按其约定处理，发生选项冲突时调整加载位置及选项。仅有错误提示时先查输入目录中同名资源和相对路径。

首轮编译后逐页检查首页元数据、标题层级、代表性公式、全部受影响图表与参考文献。用完整 diff 检查迁移时移动或消失的材料。每个模板要求在计划中有对应项。

## 验收失败时的下一步

`contract.errors` 提供字段路径和错误原因。缺文件要生成相应文件，类型错误按题目 schema 调整 `fields`，缺自定义说明按实际修改补写。文件路径需落在交付目录内，PDF 需为实际构建结果。仍有占位的必需字段会使状态降为 `partial`。

源码哈希改变意味着需重编。页面审阅版本过期时查看当前 PDF 再记录。任务证据文本不匹配时回看实际源码和任务要求，先修任务或证据引用。复编失败时查看 `build/rebuild-check.log`，修正资源、引擎或构建计划，重新导出并验证。

## 交付清单

依本次任务和契约核对适用项，并记录尚未满足的必要条件。

### A. 契约

- [ ] `result.json` 在本轮交付根目录
- [ ] 含 `case_id`，值与 `case.json` 一致
- [ ] 含 `output_contract` 里**全部**字段
- [ ] `contract.missing` 为空，或每个缺口都在 `status_reason` / `uncertainties` 里解释过
- [ ] `status` ∈ {`success`,`partial`,`failed`}，且与 `status_reason` 一致

### B. 编译

- [ ] `build.attempted` 真实：真跑了编译器才是 `true`
- [ ] `build.engine.reason` 与 `evidence` 能站得住（不是「默认」两字了事）
- [ ] `build.bib_backend.backend` 与工程里的宏包一致（biblatex→biber、natbib→bibtex）
- [ ] `build.pass_commands` 与实际执行过的一致
- [ ] `build.success=true` 时 `build.pages > 0`，且 `main.pdf` 存在
- [ ] `build.success=false` 时 `status != success`
- [ ] `build.spent_seconds <= build.budget_seconds`

### C. 诊断

- [ ] `diagnostics.items` 每条都有 `file`+`line`，或 `source: static` 且有 `rule`
- [ ] `summary.live + summary.suppressed == summary.total`
- [ ] `suppressed > 0` 时，报告里解释了「归并到哪个根因」
- [ ] `fix_order` 有序，第一条是最该先修的
- [ ] `root_cause.category` 不是 `unclassified`（是的话要说明为什么）

### D. 补丁

- [ ] `fixes.applied` 每条都有 `rule` / `file` / `line` / `reason` / `verified: true`
- [ ] `fixes.rejected` 每条都有 `why`（=「没让诊断集变好」或具体原因）
- [ ] `fixes.changes.diff` 与 `applied` 一致（能 `git apply` 复核）
- [ ] `fixed/` 的文件名与目录结构与输入一致（没有偷偷重命名/合并文件）
- [ ] 自动补丁只改声明、定界符、转义和加载顺序。人工写作或改稿按任务核对内容

### E. 完整性

- [ ] `integrity.clean == true`
- [ ] `\cite` / `\ref` / `\label` / `\includegraphics` / `\begin{equation}` / `\caption` 数量未减少
- [ ] 未引入 `\sloppy` / `\tolerance=9999` / `\hbadness` / `\iffalse` / `\nonstopmode`
- [ ] `integrity.clean == false` 时 `status == partial`，且报告「完整性」一节列了每一项

### F. 可复现

- [ ] `repro/build.py`、`repro/build.sh` 与 `repro/versions.txt` 齐备，复编从 `fixed/` 开始
- [ ] `versions.txt` 的版本号来自真实 `--version` 探测，不是猜的
- [ ] `input_hashes` 覆盖所有 `.tex/.cls/.sty/.bib/.bst`
- [ ] `reproducibility.note` 说明了「PDF 字节哈希不保证相同」

### G. 人工项

- [ ] 缺文献条目（`C-CITE-NO-ENTRY`）逐条列在 `human_review`
- [ ] 缺图片/缺 `\input`/缺 `.cls`/缺字体逐条列出
- [ ] `T-CELL-MISMATCH`、`M-LEFT-RIGHT` 这类要人决策的项逐条列出
- [ ] 每条 `human_review` 都有 `file`+`line`+`why`（不写「请人工检查」这种空话）

### H. 诚实性

- [ ] 没有编造版本号、页数、耗时、评分
- [ ] 没有把 `examples/` 的产物当正式结果
- [ ] 没有在无引擎时声称编译通过
- [ ] `uncertainties` 非空至少一条（除极端干净的 `success`）

### I. 技能维护自测

- [ ] `python3 scripts/selftest.py` 全通过，构建改动另用 `--real-tex` 核验
- [ ] 同输入跑两次，`diagnostics` 与 `fixes` 一致（幂等）

