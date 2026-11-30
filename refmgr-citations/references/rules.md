# rules.md — 引用位置、形式与去重判据细则

## 1. 引用插入位置（挂得对）

### 1.1 哪些句子需要来源
| 类型 | 例子 | 需要 |
|---|---|---|
| 具体事实 / 数字 | "ImageNet 有 128 万张图像" | 是（给出处） |
| 他人观点 / 结论 | "已有研究表明注意力可提升效果" | 是 |
| 方法 / 模型来源 | "我们采用 BERT 编码器" | 是（原始论文） |
| 比较 / 排名 | "X 优于 Y 和 Z" | 是（X、Y、Z） |
| 常识 / 定义 | "神经网络由层组成" | 通常否 |
| 本文自己的工作 / 结果 | "我们在 §3 提出…" | 否 |
| 二手引用 | "A 指出 B 认为…" | 引 A（读到的那篇），不引 B |

### 1.2 位置
- **数字顺序编码制（GB/T 7714、IEEE、Vancouver）**：标记放在**论断句句末标点之前**——`…取得了突破[1]。`，不是 `…突破了。[1]`（若已有错位标记，`consistency.issues` 标 `citation_after_punctuation`），更不是整段末尾。
- **著者—出版年制（APA）**：支持括号式 `…(Vaswani, 2017).` 与叙事式 `Vaswani et al. (2017) 提出…`；句末括号放在句号前。
- **脚注制**：上标编号紧随论断词，脚注体放段末；与文末文献表独立。
- **一句多引**：合成一个标记。GB/T `[3,4]`（连续 `[1-3]`）；APA `(Brown et al., 2020; Vaswani et al., 2017)` 按字母序，多引间用分号。重排时相邻同类数字标记 `[1][2]` 自动合并为 `[1,2]`。
- **多句一引**：若连续 ≥2 句只依赖同一文献，首句引用；若中间出现其他文献支撑的内容，后文再次引用时必须重新标注。
- **图表注**：只在图表本身转载/改编自文献时保留引用（`引自[2]` / `数据来源[3]`）；若图注引用的文献在正文完全未出现，标为 `citation_in_caption_only` 提醒核对。
- **段落末尾引用**：若一段只有一句论断，句末 = 段末，可接受；若一段 ≥2 句且全段只在段末挂一个引用 → `consistency.issues` 标 `citation_at_paragraph_end`，需模型/人确认到底支撑哪句。

### 1.3 锚点类型（`citation_map.json` 的 `anchor_status`）
`sentence-end` 句末标点前 · `mid-sentence` 句中（名词/从句后）· `paragraph-end` 段末无标点处 · `after-punctuation` 句末标点之后 · `caption` 图表注行 · `unknown`。

`--insertions` 接收 JSON 数组。`sentence` 从原稿复制，可用要插入标记的分句作定位。`ref_keys` 使用库键或 `ref_id`，同一处多篇合用一组。未命中或有歧义的条目会记入 `result.json.skipped_insertions`。

```json
[{
  "sentence": "该架构舍弃了循环结构。",
  "anchor": "sentence-end",
  "ref_keys": ["vaswani2017"],
  "form": "numeric",
  "why": "会议正式版摘要说明了架构设计。",
  "confidence": "high"
}]
```

`anchor` 可用 `sentence-end` 或 `after-claim`（紧随匹配的分句）。`form` 可用 `numeric`、`author-year` 或 `parenthetical`（均放置行内占位并在重排时渲染为目标制式），生成脚注时用 `form: "footnote"`（按实际脚注出现顺序从 `[^fn1]` 编号）并可提供 `footnote_text`。同样的文字在原稿出现多次时，选一段能唯一定位的原文，或提供 `paragraph`（从 1 开始，按空行分隔计数）。

## 2. 编号规则（编得顺）
- 顺序编码制按首次出现编号，支持中/英文紧贴单词形式（`Deep learning[1]`、`使用BERT[3]`），图表注与附录参与编号，代码块与 Markdown 链接 `[1](url)` 自动排除。改稿和独立文献表复用同一份渲染结果。
- 插入：新引用在首次出现处取号，其后全部 +1。
- 删除：被删编号之后全部 −1；合并同一文献的多个引用点。
- 调序 / 合并章节：重跑即可，编号是推导量。
- 未被引用的条目：追加到表尾并列入 `uncited`（不静默删除）。
- 著者—出版年制：无编号；同作者同年用 `2020a / 2020b`，按题名字母序；文末表按第一作者姓氏及年份字母序排列（支持解析无编号 APA 文献表）。

## 3. 去重判据（收得净）

### 3.1 信号与权重
| 信号 | 权重 | 判定 |
|---|---|---|
| `doi_exact` | 5.0 | 归一化 DOI 相同（去 `https://doi.org/`/`doi:` 前缀、大小写、尾部标点；预印本同时归一化 `ChemRxiv`/`bioRxiv` 等 `.v1/.v2` 版本后缀） |
| `arxiv_exact` | 4.5 | 归一化基础 arXiv ID 相同（忽略 `v1`/`v7` 版本后缀差异） |
| `title_exact` | 3.0 | 归一化题名相同（去标点、空白、变音符、大小写） |
| `title_translated` | 2.0 | 中英题名经模型/词典确认互为翻译 |
| `title_similar` | 1.5×r | 归一化题名相似度 ≥ 0.9（r = SequenceMatcher） |
| `authors_overlap` | 1.0×ratio | 共享姓（拉丁姓氏精确匹配；含拼音↔汉字多对多提示表，减半 0.5） |
| `authors_same_first` | 1.0 | 第一作者相同 |
| `year_same` / `year_close` | 0.5 / 0.3 | 同年 / 相差 ≤1 年（预印本→正式版） |
| `venue_same` | 0.5 | 刊名/会议名相同 |
| `volume_pages_same` | 1.0 | 卷同且首页同 |

### 3.2 决策
- 无冲突时，基础 arXiv ID 相同或得分 ≥ 5 可合并。得分在 [3, 5) 时进复核，低于 3 时保留各条。
- **跨语言题名**：未提供 `--translations` 时仅凭中英作者/年份/卷页相近会停在 `review`（`status=partial`）；提供 `--translations` 确认 `title_translated` + 任一佐证信号 → merge；仅 `title_translated` → review。
- 不同 DOI、不同基础 arXiv ID、不同出版版本或明显不同的题名阻断合并（同 DOI 且相似度 ≥ 0.75 且有作者/年份佐证时放宽处理）。合并组内每一对都须通过合并判定。
- 预印本与会刊正式版各自保留。相同基础 arXiv ID，或题名精确相同且第一作者一致（不限修订年份差），或题名高度相似/互译且第一作者一致并年份相近/作者高度重合时，写入 `dedup.version_links`。

### 3.3 合并后的规范记录
- `ref_id` = 组内最早 id（稳定、可回溯）；`merged_from` = 其余 id。
- 合并后优先保留字段较齐全的记录，并用同版条目补齐缺失字段、更完整的作者列表和更新的 arXiv 版本号。
- `merge_basis[]` 逐条记录：被并条目的 `signals, score, title, year, doi, type, source_key, source_file`。

## 4. 论断↔引用判定（对得上）
| verdict | 判据 |
|---|---|
| `supports` | 所引版本的可定位证据支持选定的具体论断 |
| `mismatch` | 所引版本的可定位证据与选定论断不符 |
| `insufficient` | 材料只提供题名或关键词，或缺少论断所需的条件、数值、原图、原表等证据 |
| `not_in_library` | 引用指向库外或未解析条目（`U00n` / `unresolved`） |

- `claim_focus` 为原句中由此引用支撑的短语或分句（允许省略句中 `[n]` 标记）。
- `evidence.kind` 为 `abstract`、`full_text`、`figure` 或 `table`。库内摘要摘录由脚本做符号与大小写归一化核对；图表出处需要 `figure` 或 `table` 证据。

## 5. 元数据核验
离线必查：DOI 形式 `10.NNNN/…`、库内重复 DOI、年份范围 `1500–(当年+2)`（超限标 `future_year`/`year_out_of_range`）、页码逆序 `invalid_page_range`、URL 协议、占位/编造关键词、必填字段；生成三级 `fabrication_risk`（`high`/`medium`/`low`）。在线（Crossref）：题名相似度 < 0.85、刊名不同、年份不同、作者无交集 → `crossref_mismatch`。
