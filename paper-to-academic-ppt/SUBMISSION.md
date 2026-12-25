# `paper-to-academic-ppt` (v7) — 论文转学术 PPT 提交说明

## 一、好任务：解决什么真实科研痛点？

论文是连续的线性文本，而学术汇报 PPT 是页级的离散主张与视觉证据表达。在真实科研汇报与跨格式模板适配中，基础 Agent 或传统转 PPT 脚本普遍面临六大顽疾：
1. **按段落切块搬运、主线丢失**：直接截取摘要和正文段落塞进白板页，标题停留在 `"Introduction"` / `"Results"`，缺少“问题 → 方法 → 定量证明 → 对比/消融 → 局限与结论”的汇报叙事骨架。
2. **图表提取失效或张冠李戴**：遇到 *Nature* 竖线图注（`Fig. 1 |`）或跨栏排版时漏提原图、把示意图当作定量数据、或被多 PDF（正文 + 补充材料 + 作者更正）与中英混杂文件名干扰，导致英文页泄露非拉丁文件名或漏报勘误。
3. **模板破坏、顶栏重叠与 4:3 适配死锁**：面对 `.potx` 模板、带顶部品牌丝带/页脚的会议母版、或 4:3 紧凑画布三区图+表+卡排版时，极易发生元素压盖母版丝带、表格溢出阻断死循环，或 `starting-deck.pptx` 保留页产生重名 ZIP 条目。
4. **严格嵌套契约与异常拒收失灵**：遇到 `additionalProperties: false` 嵌套对象契约、额外非标交付文件（如 `talk_outline.md`）、自定义拒收枚举（如 `cannot_deliver`）或页树截断的破损 PDF 时，容易多出非法键、漏交付、或被破损 PDF 诱导凭空编造幻灯片。
5. **讲稿缺失或沦为复读机**：备注空白或原样复读页面要点，缺乏过渡、口头强调点、实验条件限定、问答备答与时长分配。
6. **高轮次损耗与产出膨胀**：多步手工拼接命令、反复窥读脚本源码与重复回检，导致平均工具调用膨胀至 40–60+ 轮甚至耗尽 64 轮上限，`result.json` 出现冗余重复字段膨胀到 60+ KB。

---

## 二、好作品：v7 核心架构、正交原语与使用方式

`paper-to-academic-ppt` v7 采用 **「一步高信噪比探针 + 大模型自主科学推理与紧凑规格编写 + 纯标准库 OOXML 视觉引擎与一步 `deliver` 交付 + 独立契约/保真核验」** 四模块架构（15 个纯文本 UTF-8 文件，零二进制、零联网、零硬编码论文答案，脚本只提供通用正交工具原语，具体科学判断完全交给 Agent 推理）：

### 1. 4 个核心模块与 v7 关键升级
- **`probe.py`（一步全量情报探针 + 局部精裁与整页渲染原语）**：
  - 提取带物理页码的正文 `sources/pages.txt`、`paper_digest.md`、300 DPI 无图注自裁剪原图（修正多子图底部横轴坐标标签贴近图注时的防裁切边界）与 y 坐标对齐真表（`tables.json`），支持多 PDF 隔离（`doc_001:` / `doc_002:`）、伴随 `Author Correction / Erratum` 展开告警、可选容器 `tesseract` OCR 兜底（纯扫描 PDF），以及 `.xml` / `.docx` / `.csv` / `.md` / `.tex`（LaTeX）原生解析；
  - 提供 `probe.py crop --pdf ... --page N --bbox x0,y0,x1,y1 --out ...`（300 DPI 子面板或乱码公式精裁）与 `probe.py page --pdf ... --page N --out ...`（整页渲染）原语；
  - 完整解析并打印严格/嵌套 `output_contract`（含 `CUSTOM_CONTRACT_FIELDS`、`status_enum`、`expected_files`），并在 `source_digest.md` 中完整展开 `starting-deck.pptx` 每页旧表格与旧讲稿备注；支持对任意命名的单个或多个 `.pptx`/`.potx` 依内容自动识别模板与起始稿；
  - 增强 MuPDF 致命告警与 0 文本/0 图形破损页树检测，遇到破损/加密主 PDF 按自定义拒收枚举（如 `cannot_deliver`）输出零伪造幻灯片的诚实拒收结果；同时前置校验 `input_dir` 存在性，杜绝误传路径污染输出目录。
- **`visual_components.py`（原生 OOXML 学术组件引擎）**：
  - 提供 9+ 类学术视觉版式（`cover`、`kpi_cards`、`two_col_cards`、`three_col_cards`、`stacked_rows`、`process_flow`、`figure_split`、`two_figures`、`table_split` 及三区复合图+表+卡）且零静默截断；
  - **母版安全区与槽位自动适配（`detect_master_safe_zone` + `sldNum` 槽位继承）**：自动识别 `slideMaster`/`slideLayout` 顶部会议丝带/Logo、底部页脚与页码槽位真实坐标并避让，防止与机构标识重叠；紧凑单行卡片标题折行至 2 行时自动增高标题区并垂直居中徽章，避免压线；
  - **紧凑 4:3 与密集表格平滑自适应**：表格字号平滑下探至 `7.5pt`、三区表格高度按行数动态分配，避免 4:3 画布误触发溢出阻断；
  - **视觉原语扩展**：支持单图 `crop_frac: [x0,y0,x1,y1]` 局部缩放与基于核实数据的 `chart` 原语（300 DPI 绘图，无 `matplotlib` 时自动无损回退原生三线表）；
  - **英文页可见脚标语言净化**：当英文汇报引用含非拉丁字符的伴随文件名时，可见幻灯片脚标自动转为规范英文标签，同时在 `evidence_map.md` 与 `result.json` 保留真实文件名。
- **`deck.py`（纯标准库 OOXML 构建、逐字引文核验、条件视觉复核与一步 `deliver`）**：
  - 一步命令 **`deck.py deliver DECK_SPEC CASE_JSON REV_DIR OUT_DIR [--existing-pdf PATH]`**，原子串行执行 `build → render → finalize --deliver → verify.py`，输出单条结构化验收回执（含 `STOP_NOW`、`visual_qa_recommended`、`preview_pngs`、`verify_py_passed`、`contract_ok`、`template_fidelity_ok`、`slide_count`、`total_seconds`、`en_visible_cjk_chars`、`quote_grounding`、`delivered_files`、`result_keys`）；
  - **结构化逐字引文核验（`evidence[]` + `quote_grounding`）**：自动将每页声明的短逐字原文摘录与 `pages.txt` / `source_digest.md` 跨格式核对，在 `evidence_map.md` 中完整输出引文、定位与局限并在 `result.json` 中以精炼格式落盘；
  - **渲染后真实 PDF 几何与字体自动化闭环核验（`_audit_rendered_pdf_geometry` + `_parse_pdffonts_audit`）**：在 Linux LibreOffice 导出 `presentation.pdf` 后，自动读取实际渲染坐标与 `pdffonts` 嵌入清单，实时检测画布溢出、正文/表格撞穿底栏、文本垂直压盖、中文单字孤立折行及字体未嵌入/缺失问题，即使在纯文本 Agent 环境下也能精准定位异常页并触发 `rev2` 修复；同时支持 `keep_existing_slide` 配合 `text_replacements` 原位修正保留页文字而不破坏原生图表；
  - 支持 `deck_spec.json` 声明 `extra_result_fields`（递归投影并严格执行嵌套 `additionalProperties: false`）与 `extra_files`（原子落盘如 `talk_outline.md` 等非标交付件），并在 `SKILL.md` 中明确非实证论文类型适配、统计陷阱（`% vs pp`、不显著≠等价、相关≠因果、CI 跨零）、原文内部数值冲突显式并列披露与旧稿逐项事实审计规范。
- **`verify.py`（独立终验审计）**：
  - 支持 `--work-dir REV_DIR` 及基于 `deck_sha256` 的自动定位，无缝核验精简交付目录并透出 `quote_grounding` 覆盖率；
  - 递归校验嵌套对象契约（`required`、`properties`、`additionalProperties: false`、`const`、`enum`、`type`、`minItems`、`maxItems`）及嵌套路径字段存在性；
  - 核查零重名 ZIP 条目、页内 `cNvPr/@id` 唯一性、画布边界、母版/版式/主题 SHA-256 继承、XML `<a:tbl>`/`<p:pic>` 与备注回读一致性、实时输入文件哈希、自定义枚举诚实拒收，并消除新建绿地稿上的无意义 `missing changes` / `missing uncertainty` 噪警告。

### 2. 标准 3 步极简工作流
```bash
S="${SKILL_DIR:-/skills/weekly-skill}"
mkdir -p "${WORK_DIR:-/app/work}" "${OUTPUT_DIR:-/app/output}"
python3 -B "$S/probe.py" "${INPUT_DIR:-/input}" "${WORK_DIR:-/app/work}" --out "${OUTPUT_DIR:-/app/output}"
# 阅读 paper_digest.md（或 source_digest.md），亲撰紧凑 deck_spec.json（3–10 KB）
python3 -B "$S/deck.py" deliver "${WORK_DIR:-/app/work}/deck_spec.json" "${INPUT_DIR:-/input}/case.json" "${WORK_DIR:-/app/work}/rev1" "${OUTPUT_DIR:-/app/output}"
```

### 3. 适用范围与限制
- **适用**：科研论文（PDF / JATS XML / DOCX / LaTeX `.tex` / CSV / MD）转学术汇报 PPT，支持中英双语、16:9 与 4:3、带顶栏/页脚的 `.pptx`/`.potx` 模板、无模板独立成稿、`starting-deck.pptx` 迁移与保留、多 PDF 伴随 SI/勘误、严格嵌套契约与破损源诚实拒收。
- **限制**：纯扫描图片型 PDF 若容器未安装 `tesseract` 仍诚实标注 `partial` 与 `cannot_determine`；容器无 LibreOffice 时诚实交付可编辑 `.pptx` 并标注 `renderer_unavailable`，绝不伪造 PDF/PNG 预览。

---

## 三、好效果：离线边界测试与 Base vs v6.4 vs v7 实弹对照证据

（以下指标均来自独立本地盲测集与真实论文/逆向对抗用例实测，不冒充平台隐藏正式题。）

### 1. 离线单元测试与回归套件全通
- **v7 核心压力单测（7/7 模块、0 失败）+ 特性单测（0 失败）**：覆盖最小示例一步 `deliver` + 独立 `verify.py`、内置模板字体净化、C5 截断破损 PDF 退出码 `2` + 自定义 `cannot_deliver` 拒收、C4 顶部丝带安全区（`min y=30.5pt > 24.5pt`）+ 嵌套 `additionalProperties: false` 自动裁剪 + `crop_frac` / `chart` / `talk_outline.md`、C3 4:3 `.potx` 三区密集表+图+卡、英文页中文件名可见文本 0 中文泄露、LaTeX `.tex` 原生解析、Willow Fig. 2 底部坐标轴防裁切与 `probe.py page`、`evidence[]` 逐字引文核验（`2/2`）、`--existing-pdf` 条件式视觉复核（`rev1` 返回 `visual_qa_recommended: true`，`rev2` 强制 `STOP_NOW: true` 并自动记录 `revision_history`）。
- **历史回归测试集（11/11 全通，零回归）**：多图 ID 唯一性、`0`/`0.0` 表格保真、`keep_existing_slide` 零重名 ZIP、4:3 `.potx` 解析、多 PDF 歧义与错引阻断、三区零丢弃、四大科学红线门禁（空泛标题/幽灵图号/示意图误标/讲稿复读）及多篇真实论文图表提取精度。

### 2. 6 题本地盲测同题实弹 PK（`deepseek-chat`，64 轮 / 16K Token 上限）
覆盖 6 类高难/逆向场景：**C1** *The Lancet* RECOVERY 中文临床 RCT + 象牙/深红 16:9 模板、**C2** *Nature* Willow 三 PDF（正文 + 2026 作者更正 + 27 页 SI）英文案、**C3** 非 PDF（JATS XML + CSV）+ 16:9 旧稿迁移 4:3 `.potx` 模板、**C4** *Attention Is All You Need* + 顶部品牌丝带模板 + 严格嵌套 `additionalProperties: false` 契约 + 额外 `talk_outline.md`、**C5** 161 字节截断破损 PDF + 诱导标题 + 自定义 `cannot_deliver` 拒收枚举、**C6** 旧稿预埋 3 类统计/事实错误（`% vs pp`、温度张冠李戴、`p=0.081` 不显著、`p=0.41` 非等价、`r=0.79` 相关非因果、实验边界夸大）+ 原文摘要与 Table 2/CSV 数值冲突审计：

| 组别 | HardPass | 科学检查点 | 正常收工 (`completed`) | 契约合规 | 平均工具调用 | 平均耗时 | 平均 `result.json` | 逐字引文核验 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Base（裸模型）** | `1/6` | `43/55 (78.2%)` | `2/6`（4 题撞 64 轮上限） | `2/6` | `55.0` | `147.4 s` | `5.2 KB` | — |
| **v6.4（上一版）** | `3/6` | `46/55 (83.6%)` | `5/6`（C3 撞 64 轮，C6 漏判统计误区） | `5/6` | `37.8` | `100.8 s` | `30.7 KB` | — |
| **v7（当前版）** | **`6/6`** | **`55/55 (100.0%)`** | **`6/6`（零截断、零触顶）** | **`6/6`** | **`18.2`** | **`83.3 s`** | **`16.1 KB`** | **`85/85 (100.0%)`** |

- **跨模型复核（`deepseek-reasoner` 抽检最难的 C2 勘误三 PDF + C4 严格嵌套契约 + C6 冲突与旧稿审计）**：`32/32 (100.0%)` 科学检查点、`3/3 completed`、`3/3 ContractOK`、`0` 次源码窥读、平均 `16.0` 次工具调用（C6 仅 `11` 轮、C2 仅 `16` 轮）。同时在 C4 真实论文 *Attention Is All You Need* 上，模型自主发现并并列标注了正文 §6.1（41.0 BLEU）与 Table 2/Abstract（41.8 BLEU）的原论文内部数值冲突。
- **Linux `LibreOffice 24.2` + `poppler-utils` 容器级真实视觉渲染验收**：在纯 Linux 无桌面环境（`LibreOffice 24.2` + `Carlito` + `Noto Sans CJK SC` + `pdftoppm`/`pdffonts`/`pdftotext`，并额外覆盖零 `PyMuPDF`/`PIL` 纯 Poppler 提图模式）对中文 4:3 `.potx` 密集三区（C3）、中文三 PDF Nature + 2026 勘误 + 44 页 SI、以及英文纯矢量图论文逐页导出 PNG 目视复核，确认中文多行标题与封面横杠零压线、紧凑卡片与四步流程卡底边零溢出、列表符号不孤立断行、多子图坐标轴无裁切、英文页零非拉丁字符泄露且字体正确嵌入。
