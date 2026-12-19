# 学术 PPT 模板与格式适配 · academic-template-fit 5.5

## 好任务

科研团队在组会、学术会议或期刊答辩中将论文与旧版演示稿迁入目标 `.pptx`/`.potx` 模板时，痛点远不止“换背景色”，而是七类结构性失效：
1. **母版未真继承**：新建空白 PPT 仅模仿色号，丢失 `slideMasters`/`slideLayouts`/`theme` 字节级一致性；
2. **模板窄占位符塌陷**：16:9 模板中常见 4:3 遗留窄占位符（如 `648 pt` / `960 pt`），直接塞入内容导致右侧大片留白；
3. **图文提取耗尽轮次与图注污染**：手动用脚本逐页摸索裁剪 PDF 图件极易耗尽工具调用预算，或将三栏论文英文图注裁入图片；
4. **纯文字白板与对比度失守**：整页仅堆砌纯文本列表、暗亮底原生表格 WCAG 对比度不足、化学式/上下标退化、图源角标被 `...` 截断；
5. **非 PDF 与 `.potx` 4:3 边缘场景崩塌**：无 PDF 仅有 JATS XML / DOCX / CSV 与旧稿内嵌图时缺乏统一解析与 4:3 防溢出响应布局；
6. **Linux 容器渲染假报错与字体增宽**：多栏卡片在 `pdftotext -layout` 下行交错引发假阳性降级，或 Linux 缺微软字体时字宽增宽 `10–12%` 导致卡片文字溢出；
7. **骨架草稿占位符泄露**：早期骨架草稿模式在预算受限时可能将未改写占位文本误交入终稿。

本作品围绕 **Brain-First（零占位符草稿）+ 组件化视觉排版 + 字节级母版真继承 + 端到端渲染核验**，将真实科研材料高质量迁入目标模板并产出可独立复跑、严守契约的完整交付集。

## 好作品

本 Skill 以 `SKILL.md` 为入口，采用 **3 步 Brain-First 闭环**（`probe.py` 一次性信息提取 → 模型编写紧凑 `3–6 KB` 组件化 `deck_spec.json` → `deck.py build` 质量硬门禁 + `finalize --render` + `verify.py` 独立验真），全部交付文件为纯 UTF-8 文本（零二进制、零密钥，全程 `python3 -B`），核心组件包含：

- **`probe.py`（纯 Step-1 信息提取器，零 `/app/output/` 写入、零占位符草稿）**：
  - 自动解析 `case.json`、`task.md`、`material.json`、`*workorder*.json` 约束与输出契约；
  - 解析目标 `.pptx`/`.potx` 真实画布比例（16:9 / 4:3）、暗亮主题配色、布局列表与窄占位符告警；
  - 自动以 **300 DPI** 切出 PDF 论文原图（矢量+位图混合、支持现代 *Nature* 竖线 `Fig. 1 |` 与常规图注、自动去除三栏/跨栏图注与细条栏线干扰、白边裁剪），并以物理 y 坐标 1-to-1 拆行提取结构化原文表（过滤原图重叠假表、森林图数据挂接至对应图件、全量无截断存入 `tables.json`）；多份 PDF（正文+补充材料）自动按 `doc_001`/`doc_002` 隔离目录与图号防互覆；
  - 纯标准库支持 `.docx`、JATS `.xml`、`.csv`/`.tsv`、`.md`/`.txt` 与 `starting-deck.pptx` 内嵌旧图提取（自动编号 `start_sX_imgY`），统一归集到 `source_digest.md` 并在终端打印所有可直接引用的图件短 ID 与宽高比。
- **`visual_components.py`（纯 OOXML 组件化学术视觉排版引擎）**：
  - 内置 8 类语义布局组件：`cover`（主标题+副标题+3 指标 KPI 卡+底栏元信息）、`kpi_cards`、`two_col_cards`、`three_col_cards`、`process_flow`（矢量步骤箭头+要点卡）、`figure_split`（高宽比自适应顶栏宽图 `AR>=2.35` 或 66% 宽分栏白底相框图）、`two_figures`（等高对齐双图+紧凑底部洞察卡）、`table_split`（4:3 自动顶宽+16:9 分栏，带基准行与高亮行双色区分的原生可编辑 OOXML 表格）以及 `stacked_rows`（两区横向执行摘要条带）；
  - **严格保留目标母版与版式链**：所有组件均渲染在真实目标母版/版式之上，解决 16:9 模板内嵌 4:3 窄占位符导致的画面偏左塌陷，并针对 4:3 画布（`720×540 pt`）自动收紧边距与双列/顶宽阈值；
  - **原生 OOXML 上下标与科学规范**：支持 `j_H`、`TOF_CO`、`Z^n` 原生 `<a:rPr baseline="-25000/+30000"/>` 上下标及常见化学/临床分子式（`CO₂`、`H₂O`、`ZrOCl₂`、`RuCl₃`、`HNO₃`、`SpO₂` 等），冒号加粗仅识别中文全角 `：` 与后接空格的英文 `: `（杜绝误切 `1:20`、`ZrOCl₂:BA`、`HNO₃:HCl`），内置防孤字标题字号微调与无 `...` 截断的精准角标 `compact_source_badge`；
  - **零数据损坏与零静默丢弃**：表格幂等兼容独立 `headers + rows` 与内联表头（自动顺移 `baseline_rows`/`highlight_rows`），严格保真 `0`/`0.0`/`False`/负值不转空；支持普通图/超宽图 + 表格 + 卡片三合一完整排版并记录 `content_completeness` 硬核验，禁止静默丢弃任意声明内容；
  - **WCAG 对比度实时保障与 Linux 字体感知**：表格渲染实时计算并回传 `header_contrast`、`body_contrast` 与 `wcag_aa_ok`（低于 `4.5:1` 自动切换高对比前景色），并通过 `fc-list` 自动探测 Linux 容器可用字体并施加字宽安全系数。
- **`deck.py`（构建、质量门禁、渲染核验与契约汇总）**：
  - 禁用旧版占位符草稿命令，在 `build` 前置质量硬门禁（`exit 2` 拦截占位词、页数不符、缺溯源/备注、空心页），支持图件短 ID（`fig_01` / `start_s2_img1`）自动解析与 `.potx → .pptx` 主类型转换、缺 `notesMaster` 自动补建与可达性裁剪；
  - `render` 优先采用 PyMuPDF 阅读顺序提取 + 词元级召回率判定多栏卡片与原生上下标文本一致性，彻底消除 Linux LibreOffice + `pdftotext -layout` 多栏交错假阳性降级，同时保留全分辨率空白页像素审计（`inspect_png_blank`）与 `fc-match` 字体替代记录；
  - `finalize` 自动汇总 `result.json`（兼容列表型/字典型 `output_contract`、`additionalProperties: false` 严格裁剪、合法空数组 `exceptions: []` 与 `missing_materials` / `cannot_determine` / `execution_failures` 三分法披露），同时输出 `evidence.json`、`template_mapping_report.json`、`replay.json`、`speaker.md`。
- **`verify.py`（独立零信赖核验器）**：
  - 重开目标模板与输出 `.pptx` 逐部件校验 `slideMasters`/`slideLayouts`/`theme` XML 与 `.rels` 的 SHA-256（`template_fidelity`），检测 ZIP 重复条目、全幻灯片与备注零占位符扫描、原生 `<a:tbl>` 与 `<p:pic>` PPTX XML 实存计数及表格出处/WCAG 校验、契约必填键/禁止多余键、文件存在性与 `--strict-render` 严格渲染闭环核验。
- **配套参考与最小示例**：`references/template_adaptation_rules.md`、`references/page_level_rubric_and_pitfalls.md`、`examples/minimal_example/`（顶部明示“仅示意接口，非正式案例结果”）。

## 好效果

以下均为本地沙箱可复跑实测结果（真实 `deepseek-reasoner` 冷启动全链路 + 微软 PowerPoint COM 实拍 PNG/PDF 导出 + PyMuPDF 文本一致性与 `verify.py --strict-render` 验证 + Linux +12% 宽字体模拟；未虚构官方线上评测分数）：

| 本地压测场景 | 模板与源材料特征 | 母版 SHA-256 | 实拍 PDF 文本召回 / `--strict-render` | Linux +12% 宽字体与表格 WCAG 对比度 | 关键验证结论 |
|---|---|---|---|---|---|
| `Case 1`（*Nature Comm.* `16_CoPc-CO2.pdf` 迁移，8 页） | 16:9 浅色学术母版 + 4:3 5 页 `starting-deck.pptx` | `25/25` 一致 | 8/8 页 `1.0000` / `rc=0 pass` | 表头 `12.12:1` / 正文 `13.35:1`（`wcag_aa_ok=true`） | 300 DPI 无图注原图自动切出；原生下标 `j_H` / `TOF_CO` / `Z^n` 与 2 步数学自检通过 |
| `Case 2`（*Science* `02_GraphCast.pdf` 绿地新建，7 页） | 16:9 深色 Keynote 母版（三栏论文+跨栏图+L 型组图） | `25/25` 一致 | 7/7 页 `1.0000` / `rc=0 pass` | 表头 `9.65:1` / 正文 `10.18:1`（`wcag_aa_ok=true`） | 自动过滤细条栏线，三栏顶部宽图与 L 型 `Fig. 1 A–G` 零英文图注渗入 |
| `Case 3`（未见 *The Lancet* `08_RECOVERY.pdf` 临床 RCT，7 页） | 16:9 象牙白/深绛红母版（冷启动 `deepseek-reasoner` 36 次调用 / 2m36s / 0 截断） | `25/25` 一致 | 7/7 页 `1.0000` / `rc=0 pass` | 表头 `9.37:1` / 正文 `13.35:1`（`wcag_aa_ok=true`） | 3/3 原图（CONSORT 流程图、KM 曲线、亚组森林图）一次切净；7/7 交付文件零告警 |
| `Case 4`（无 PDF 边缘场景：JATS XML + CSV + 16:9 旧稿，5 页） | **4:3 `.potx` 模板**（`720×540 pt`）+ 旧稿第 2 页内嵌图复用（冷启动 2m18s / 0 截断） | `25/25` 一致（`.potx→.pptx`） | 5/5 页 `1.0000` / `rc=0 pass` | 表头 `10.36:1` / 正文 `13.35:1`（`wcag_aa_ok=true`，表头单行） | 4:3 表格自动顶宽不挤列；旧稿内嵌图 `start_s2_img1` 无损迁入；配比冒号零误加粗 |
| `Case 5`（全新未见 *Nature* 2024 `12_Willow.pdf` 量子纠错，7 页） | 16:9 靛蓝母版 + 竖线图注 `Fig. 1–4` + 图表卡三合一混排（冷启动 3m17s / 0 截断） | `25/25` 一致 | 7/7 页 `1.0000` / `rc=0 pass` | 表头 `11.42:1` / 正文 `14.48:1`（`wcag_aa_ok=true`，表头单行） | 4/4 原图一次切净；第 5 页实测图+表+双卡三合一零丢件落盘 |
| 10 项数据保真与多文档自动化回归（`test_all_7_regressions.py`） | 独立 `headers`、`0`/`0.0`/`False`、图+表+卡、双 PDF 隔离、全量 51 行 `tables.json`、原 4 套零退步 | `25/25` 一致 | **10/10 PASS** | 零丢表、零丢卡、零覆盖、歧义图号精准拦截 | 最小示例 4 列表头与零中文残留全通过 |

说明：本地 Windows 环境无 LibreOffice，实际 PDF/PNG 渲染一致性通过微软 PowerPoint COM 真实导出 PDF/PNG 并代入 `deck.py` 同源 PyMuPDF 召回逻辑与 `verify.py --strict-render` 完成等价核验，正式 Linux 容器运行表现以平台同条件评测为准。
