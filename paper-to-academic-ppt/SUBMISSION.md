# `paper-to-academic-ppt` (v6) — 论文转学术 PPT 提交说明

## 一、好任务：解决什么真实科研痛点？

论文是连续的线性文本，而学术汇报 PPT 是页级的离散主张与视觉证据表达。在真实科研场景下，基础 Agent 或传统转 PPT 脚本普遍面临六大顽疾：
1. **按段落切块搬运、主线丢失**：直接截取摘要和正文段落塞进白板页，标题停留在 `"Introduction"` / `"Results"`，缺少“问题 → 方法 → 定量证明 → 对比/消融 → 局限与结论”的汇报叙事骨架。
2. **图表提取失效或张冠李戴**：遇到 *Nature* 竖线图注（`Fig. 1 |`）或 *Science* 跨栏排版时漏提原图、整页截图或把双栏作者栏误抽成假表；甚至把机理示意图当作实验定量证据展示、把基线数据与本文结果混为一谈。
3. **模板破坏与起始稿适配损坏**：面对 `.potx` 模板直接崩溃；在 `starting-deck.pptx` 上删插页面时 `python-pptx` 产生重名 `ppt/slides/slideN.xml` ZIP 条目导致 LibreOffice 与 PowerPoint 拒开。
4. **静默内容截断与数据失真**：单页同时包含图、表与解读卡时静默丢弃元素；表格把数值 `0` / `0.0` 误清空为空白；暗底模板对比度不足或英文输出泄漏中文标签。
5. **讲稿缺失或沦为复读机**：备注空白或原样复读页面要点，缺乏口头过渡、强调点、实验条件限定、问答备答与时长分配。
6. **16K 截断与轮次耗尽**：臃肿脚本与低信噪比中间产物迫使推理模型耗费几十轮反复手写裁图脚本和读源码，最终触发 64 轮上限仍未交付成品。

---

## 二、好作品：核心架构、使用方式与适用条件

`paper-to-academic-ppt` v6 采用 **「一步高信噪比探针 + 大模型亲撰紧凑科学规格 + 纯标准库 OOXML 学术组件引擎 + 独立契约/渲染核验」** 四模块架构（共 15 个纯文本 UTF-8 文件，零二进制附件、零外部联网、零硬编码答案，兼容 Python ≥ 3.9）：

### 1. 4 个核心脚本与分工
- **`probe.py`（一步全量情报探针）**：单次调用提取物理页码正文 `sources/pages.txt`、高信噪比摘要 `paper_digest.md`、全部 **300 DPI 无图注自裁剪论文真图**（自动区分 `schematic_or_diagram` 与 `experimental_or_quantitative_plot`，全量索引写入 `case_brief.json`）、物理 y 坐标 1-to-1 对齐真表（全量保存 `tables.json`，过滤森林图重复误检与首页双栏作者栏假表）；原生隔离多 PDF（`doc_001:` / `doc_002:`）、自动告警 `Author Correction / Erratum` 伴随勘误、解析 `.xml`/`.docx`/`.csv`/`.md` 非 PDF 材料；遇到加密或损坏主 PDF 时诚实写入受契约枚举约束的拒绝状态且零伪造幻灯片；遇到纯扫描低文本 PDF 且无替代文本材料时标记 `extract_status="partial"` 并沿构建/终结链传递。
- **`visual_components.py`（9 类原生 OOXML 视觉组件引擎）**：提供 `cover`、`kpi_cards`、`two_col_cards`、`three_col_cards`、`stacked_rows`（含独立公式条支持）、`process_flow`、`figure_split`、`two_figures`、`table_split` 以及三区复合 `figure_table_cards_split` / `figure_top_table_cards`；覆盖图形/表格/卡片/步骤/KPI/公式完整性核验，支持自动深浅色 WCAG AA ≥ 4.5:1 对比度校准、表格与 KPI 数值 `0`/`0.0`/`False` 保真、边界安全的化学/数学上下标（如 `x^2+y^2`, `CO₂`, `10⁻³`, `cm⁻²`）、`960×540` 与 `720×405` 16:9 / 4:3 等比封面排版与画布越界拦截、`[示意图]`/`[Schematic]` 视觉标识与英文零中文泄漏。
- **`deck.py`（纯标准库 OOXML 构建与科学红线门禁）**：
  - 统一 `case.json` 与 `slide-workorder.json` 有效契约解析，支持 `.pptx`/`.potx` 目标母版 SHA-256 字节级继承、无模板内置 16:9 学术母版、以及 `starting-deck.pptx` 跨模板迁移与 `keep_existing_slide` 顺序零重名保留（保留原外部超链接关系并按重排映射改写内部页间跳转，所有对象共享页内唯一 `cNvPr/@id` 分配器）；
  - 内置学术红线门禁：阻断空泛目录标题、幽灵图号/表号引用、跨文档图源错引、示意图误标定量实验图、讲稿复读（>82% token 重叠）、超容量 KPI、占位词与低密度白板页；
  - 一次性落盘并递归交付全套同步核验件（支持嵌套交付路径如 `reports/talk.pptx`）：主 PPTX、可选 PDF+`preview-*.png`（仅在真实 `soffice` 成功时生成，缺渲染器时诚实记 `renderer_unavailable`）、同步终态的 `evidence_map.md`/`json`、`speaker_notes.md`、`render_and_version_log.json`、`validation.json` 与契约投影 `result.json`。
- **`verify.py`（独立终验审计）**：校验合并后的有效契约字段（含 `minItems`/`maxItems`/枚举/严格白名单）、零重名 ZIP 条目、逐页 `cNvPr/@id` 唯一性、自建元素画布边界、母版/版式/主题 SHA-256 继承链、PPTX XML `<a:tbl>`/`<p:pic>` 回读完整性、WCAG AA 对比度、伴随交付件完备性、以及枚举映射下的诚实拒绝验证。

### 2. 标准 3 步调用
```bash
S=/skills/weekly-skill
python3 -B "$S/probe.py" /input /app/work --out /app/output
# 阅读 /app/work/paper_digest.md，亲撰 3–6 KB /app/work/deck_spec.json
python3 -B "$S/deck.py" build /app/work/deck_spec.json /app/work/rev1 --case /input/case.json && \
python3 -B "$S/deck.py" finalize /input/case.json /app/work/rev1 --render --deliver /app/output && \
python3 -B "$S/verify.py" /input/case.json /app/output
```

### 3. 适用范围与限制
- **适用**：科研论文（PDF/JATS XML/DOCX/CSV/MD）转学术组会/会议/同行评审 PPT，支持中英双语、16:9 与 4:3、深浅色 `.pptx`/`.potx` 模板、无模板独立成稿、起始稿迁移/保留、以及含补充材料/作者更正的多文档场景。
- **限制**：纯扫描图片型 PDF 若容器未安装 OCR 工具将诚实标记 `partial` 与 `cannot_determine`；无 LibreOffice 时诚实交付可编辑 `.pptx` 并标注 `renderer_unavailable`，绝不伪造 PDF/PNG 预览。

---

## 三、好效果：真实对比验证与极限回归证据

（以下指标基于完全独立的本地验证集与同模型 `deepseek-reasoner` 64 轮 / 16K Token 对照实测，全部案例为独立公开学术论文与合成边界测试，不冒充平台隐藏正式题。）

- **26/26 离线边界审计与回归测试全绿（15/15 定向边界复核 + 11/11 回归测试）**：覆盖 Python 3.11 语法兼容、多图页对象 ID 唯一性、KPI 与表格 `0`/`0.0`/`False` 保真、`stacked_rows` 公式条与 `x^2+y^2` 上标边界、`slide-workorder.json` 严格契约合并、嵌套路径交付（`reports/talk.pptx`）、跨文档出处错引拦截、低文本扫描 PDF 保持 `partial`、`keep_existing_slide` 外部超链接保留与重排内部跳转改写、`minItems` 校验、枚举映射诚实拒绝、`720×405 pt` 16:9 封面缩放不越界、无模板内置 16:9 与 4:3 `.potx` 转换、三区图+表+卡共存、以及空泛标题/幽灵图号/示意图误标/讲稿复读四大科学红线阻断。
- **同模型 `deepseek-reasoner` 端到端对照实测**（离线容器单次响应 16K token 上限、64 次工具调用上限）：
  - `CoPc-CO2` 跨比例迁移案：旧版因 `visual_registry` 漏提（0 张图）在 64 次调用内未产出 `.pptx`；v6 自动提取 5/5 张 300 DPI 原图与定量表，产出 8 页可编辑 PPTX 与配套核验文件，PowerPoint COM 实渲 8/8 页通过。
  - *Nature* Willow 三文档英文案（正文 + 2026 作者更正 + 27 页补充材料）：v6 在 `32/64` 次工具调用（单次响应零 16K 截断）内产出 9 页全英文 PPTX（25/25 模板部件 SHA-256 匹配，准确提取 SI `TABLE S1` 并披露作者更正），PowerPoint COM 实渲 9/9 页通过。
