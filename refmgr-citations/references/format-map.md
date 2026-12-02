# format-map.md — 字段映射与目标规范渲染规则

规范模型 `Entry`（`refmgr.py`）字段：`ref_id, type, title, authors[], year, journal, volume, issue, pages, publisher, address, doi, url, isbn, issn, language, arxiv_id, note, abstract, keywords[], source_file, source_key, extra{}`。

## 1. 导入映射（外部格式 → `Entry`）

| Entry | BibTeX | RIS | JSON（常见键） | CNKI / 标签文本 |
|---|---|---|---|---|
| type | `@article` `@inproceedings` `@book` `@incollection` `@phdthesis` `@mastersthesis` `@techreport` `@misc` `@online` `@unpublished` | `TY - JOUR/CPAPER/BOOK/CHAP/THES/RPRT/UNPB/ELEC/DATA/COMP/GEN` | `type` `entry_type` `document_type` `item_type` | `Type` `文献类型` |
| title | `title` | `TI` `CT` | `title` `Title` | `Title` `题名` `篇名` |
| authors | `author`（` and ` 分隔；识别 `others`/`et al.`） | `AU` `A1`…（重复行） | `authors[]`（字符串或 `{family,given}`） | `Author` `作者` `Inventor`（`;` 分隔；两词拼音姓名如 `Wang Xiao` 自动按姓前名后识别） |
| year | `year` | `PY`（取前 4 位） | `year` `date` `issued` | `Published` `出版年` `Date` |
| journal | `journal`；会议用 `booktitle` | `T2` `JO` `JF` `BT` | `journal` `container_title` `source` `booktitle` `venue` | `Source` `来源` `刊名` `Journal` `会议` |
| volume / issue | `volume` / `number` | `VL` / `IS` | `volume` / `issue` `number` | `Vol` `卷` `卷号` / `Issue` `期` `期号` |
| pages | `pages`（`--` → `-`） | `SP`+`-`+`EP` | `pages` `page` `page_range` | `Pages` `页码` `起止页码` |
| publisher / address | `publisher` / `address`；`institution` → publisher | `PB` / `CY` | `publisher` / `address` `city` | `Publisher` `出版者` / `Address` `地点` |
| doi | `doi`（自动剥离 `https://doi.org/` 与 `doi:` 前缀） | `DO` | `doi` | `DOI` |
| url | `url`；`howpublished` 含 http | `UR` | `url` `link` | `URL` `Link` |
| isbn / issn | `isbn` / `issn` | `SN`（ISSN 形态判定） | `isbn` / `issn` | `ISBN` `ISSN` |
| arxiv_id | `eprint` + `archiveprefix=arXiv`（含 `CoRR`/arXiv URL） | `UR` 含 arxiv.org | `arxiv_id` `eprint` | url 含 arxiv |
| language | `language`，缺省按题名+作者检测 | `LA` | `language` `lang` | `Language` `语种` |
| keywords | `keywords`（`;` 或 `,`） | `KW`（重复行） | `keywords[]` | `Keyword` `关键词` |
| school（学位授予单位） | `school` → journal | `PB` 或 `T2` | `school` | `School` `学校` |
| note | `note` | `N1` | `note` `notes` | `Notes` `备注` |

类型推断顺序：显式类型字段 → BibTeX 类型名 → RIS `TY` → 启发式（`journal` 为 `CoRR`/`arXiv` 且含 arXiv ID → `preprint`；有 `journal` 无 `publisher` → `journal-article`；有 `booktitle` → `conference-paper`；含 `school` → `thesis`）。

## 2. 文献类型标识（GB/T 7714—2015）

| 规范类型 | BibTeX | RIS | GB/T 代码 | APA |
|---|---|---|---|---|
| journal-article 期刊论文 | article | JOUR | `[J]` | 期刊 |
| conference-paper 会议论文 | inproceedings | CPAPER | `[C]` | Proceedings paper |
| book 专著 | book | BOOK | `[M]` | Book |
| book-chapter 析出文献 | incollection | CHAP | `[M]//` | Chapter |
| thesis-phd / masters 学位论文 | phdthesis / mastersthesis | THES | `[D]` | Dissertation / Master's thesis |
| tech-report 报告 | techreport | RPRT | `[R]` | Report |
| preprint 预印本 | misc(eprint) | UNPB | `[Z]` | Preprint |
| webpage 电子资源 | online | ELEC | `[EB/OL]` | Webpage |
| dataset 数据集 | dataset | DATA | `[DS]` | Data set |
| software 软件 | software | COMP | `[CP]` | Computer software |
| other 其他 | misc | GEN | `[Z]` | — |

## 3. 渲染规则

### 3.1 GB/T 7714—2015 顺序编码制
```text
主要责任者. 题名[文献类型标识]. 出处信息, 年, 卷(期): 页码. DOI: xxx.
```
- 作者：≤3 全列，>3 或含 `others` 列前 3 + `, et al.`（英文）/ `, 等.`（中文），作者段末尾统一带 `.`。英文 `姓 首字母`（`BROWN T B`、`CHANG M W`，多个首字母空格隔开），中文写全名（`张英, 李明.`）。
- 期刊：`题名[J]. 刊名, 年, 卷(期): 页.` → `Deep learning[J]. Nature, 2015, 521(7553): 436-444. DOI: 10.1038/nature14539.`
- 会议：`题名[C]//会议录名. 地点: 出版者, 年: 页.` → `BERT: ...[C]//NAACL-HLT. 2019: 4171-4186. DOI: ...`
- 专著 / 析出：`题名[M]. 地点: 出版者, 年: 页.` / `题名[M]//书名. 地点: 出版者, 年: 页.`（缺地点或出版者时不输出空冒号）。
- 学位论文 / 报告：`题名[D]. 城市: 学校, 年.` / `题名[R]. 城市: 机构, 年.`（缺城市时省略冒号）。
- 电子资源：`题名[EB/OL]. (年). URL.`（不重复输出 `[EB/OL]`）。
- 预印本：`题名[Z]. arXiv:xxxx.xxxxx, 年.`
- 电子载体：非 `webpage` 条目若无 DOI 但附带 `URL` 导出时，自动附加 `/OL` 载体标识（如 `[C/OL]`、`[Z/OL]`、`[J/OL]`）。
- 文末列表每条前缀 `[n] `。

### 3.2 APA 7
```text
姓, 首字母., & 姓, 首字母. (年). 题名. *刊名*, *卷*(期), 页. https://doi.org/…
```
- 1 作者 `Vaswani, A.`；2 作者 `Vaswani, A., & Shazeer, N.`；3–20 作者全列最后一个前 `&`；>20 前 19 + `, . . . ` + 最后；含 `others` 输出 `, et al.`；中文责任者段末尾统一补齐 `.`（如 `张英, & 李明. (2020).`）。
- 期刊：英文题名自动转句式大写（保留 `CO2`/`CoPc`/`BERT`/`ReLU`/`CIFAR-10` 等缩写、混写技术名、冒号后首词与常见专有名词），刊名斜体，卷号斜体，页码范围使用 en dash（`120–133`）；会议：`In *会议名* (pp. 页).`；书：`*书名*. 出版社.`；学位：`*题名* [Doctoral dissertation, 学校].`；预印本：`题名 [Preprint]. 服务器.`（按 `arxiv_id`/DOI/URL/刊名识别 `arXiv`/`ChemRxiv`/`bioRxiv`/`medRxiv`/`Research Square`/`SSRN` 等，不硬编码）；网页：`题名. 站点. URL`。
- 无年份 `(n.d.)`；同作者同年多篇自动按题名排序加 `2020a / 2020b` 后缀，正文同步（匹配时对变音符号做 NFKD 折叠，保留中文全角括号与图注前缀）。
- 列表按第一作者姓氏及年份字母序排列（中文条目排在拉丁条目后并按常用姓氏拼音排序），无编号；写入 Markdown 稿件时条目间空行分段，独立 `references_apa7.txt` 保持每条一行。

### 3.3 BibTeX / RIS 导出
由 `Entry.to_bibtex()` / `to_ris()` 按 §1 逆映射生成；DOI 归一化输出，arXiv（`eprint` + `archiveprefix`）、ISBN/ISSN、关键词全部保留；BibTeX 键用原 `source_key`，无则 `ref_id`。

## 4. 字段补齐策略
- 去重合并时从同版条目补齐缺失字段与更完整的作者列表/更新的 arXiv 版本号，不覆盖非空严谨字段。
- 不从网络盲目回填本地缺失数据（`--online` 仅比对 Crossref 元数据）。
- 缺失字段进 `conversion.field_report[].missing`，由作者决定是否补齐。
- Nature 等期刊的文献条目若写成 `作者. in 会议录或书名 …`，会议录或书名单独入库。原条目省略论文或章节题名时，`field_report` 标记 `title` 缺失，GB/T 和 APA 文献表保留来源原条目，避免把同一个书名重复作题名和出处。
RIS 的题名可能用 TI 或 T1，年份可能用 PY 或 Y1。解析时优先取 TI、PY，缺失时读取备用标签；折行内容接回所属字段，重复的作者和关键词各自保留。复核时对照原始 RIS 快照检查署名顺序及跨行文本。

