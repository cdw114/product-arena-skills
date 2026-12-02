# 分段与对齐规则（parse.py / segment.py）

## 1. PDF → 块（parse）

- 后端优先 `pymupdf`（字体、坐标、字号）→ `pypdf`（layout 文本）→ `pdftotext`。
- 同列、纵向间距 ≤ 1.2 行高、字号相同、无角色边界的连续块合并为**段落**；空行、标题、题注、列表、公式、缩进新段都会打断合并。
- 角色：`title / author / heading / abstract / body / caption / equation / list / footnote / table / reference / pageheader / pagefooter / boilerplate`。
  - 标题：字号 ≥ 1.25×正文且粗体；或字号 ≥ 1.15×正文且短；或全大写；或关键词（Introduction / Methods / Results …）。
  - 作者：第 1 页标题之后、含邮箱或机构词的块。
  - 参考文献：`References` 标题之后到下一个标题之前的所有块。
  - 幽灵文本（PDF 生成器埋入的纯虚词填充）→ `boilerplate`，丢弃。
- 双栏页阅读顺序：左栏自上而下，再右栏。宽跨栏块（题注、标题）先于栏内块。

## 2. 段（segment）

| 角色 | 处理 |
|-|-|
| title / heading / caption / equation / footnote / list / abstract / body | 进入翻译清单，一段一个 ID `S001…` |
| author | 不翻译，原样进 `verbatim_blocks`，装配时列在标题下 |
| reference | 不翻译，原样进 `references.md` |
| pageheader / pagefooter / boilerplate | 丢弃（记录在 `excluded_blocks`） |

- **跨页/跨栏续段**：上一个正文段结尾无终止标点，且下一块以小写或 `(` 开头（即使跨页顶部有浮动图表题注或脚注）→ 合并为同一段（自动处理行末连字符断词），`pages` 记录跨的页，`flags.continued=true`。
- **局部范围选择**：`scope.py` 支持数字章节（`3`、`3.2`）、附录章节（`A`、`Appendix A`）、`Abstract`、编号表格（`2`、`Table 2`）、页码区间（`2-4`、`1,3..5`）与段号范围（`S003..S005`）。
- **长段切分**：> `max_chars`（默认 1400）在句边界切成 `S012a / S012b`，单句超 2× 在分号边界硬切；`parent` 指回原段。
- **列表合并**：同页相邻 list 块合并为一段，行间用换行分隔。
- 每段携带：`page, pages, bbox, source_blocks[]`（原 PDF 块 ID，如 `P03B07`）。

## 3. 批次（batch）

- 按 token 预算贪心装包：`(字符数 + 上下文 240) / 3.6 ≈ tokens`，默认 3000 token/批、最多 12 段/批。
- 每段带 `context` = 上一段最后 240 字符（只为衔接，不翻译）。
- 批内只带该批命中的术语子集，减小提示词体积。

## 4. 定位约定

- 段头：`[S003 | 正文 | p.1,2 | 72.0,254.1,297.6,486.3 | ✓]` —— 段号、角色、页码（跨页全列）、bbox（左,上,右,下；pt）、核验结论。
- `bilingual.json[].marks` 列出该段每个占位符：`⟦K#nnnn⟧ → kind → src → tgt → action(restore/backfill/keep)`。
- 任何结论都能回到 `source_blocks` → PDF 块 → bbox。

## 5. 已知限制

- 无字体后端（pypdf/pdftotext）时标题/作者/脚注识别变弱，`plan.json.warnings` 提示 `layout analysis degraded`。
- 对可可靠识别的表格，解析器根据表线、文字位置和字形保留行列、跨行表头和加粗项。可识别的表下注作为独立 `footnote` 随表选入。表体无法确定时，保留选区缺项并按原页校正。
- 可抽取的公式以 `equation` 段原样保留。满足位置约束的堆叠分式可还原为可编辑的 `\frac{…}{…}`，其定位覆盖整个原式。字形或括号异常须对照原页确认，确认原式本身有歧义时照录并附说明。
- 扫描页：需外部 OCR，结果写入 `ocr_dir/P{n}.txt` 后 `--ocr-dir` 带入；无 OCR 则该页标 `not_translated`。
