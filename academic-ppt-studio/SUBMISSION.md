# `academic-ppt-studio` — 学术 PPT 生成、外科式局部编辑与可核验迭代 Skill

> 题目：`ppt-6ad93034`（学术 PPT 生成与编辑 / Academic Presentation Generation and Editing）  
> Skill 名称：`academic-ppt-studio`（入口：`SKILL.md`，工具集：`scripts/ppt_studio.py`）

---

## 一、好任务：解决什么真实问题，为什么值得做

科研人员在组会汇报、开题与中期、学位答辩、项目评审与基金申请中，需要把同一份论文或实验材料反复组织成不同页数、受众与语言版本的学术幻灯片，并在导师与评审反馈下多轮局部修订。这一高频工作流的真实难点并不是“把论文复制进 PPT”，而是**内容取舍、证据保真、模板继承、局部不误伤以及多轮可回退**。

当前通用 AI Agent 在该场景下存在 7 类高度集中的失败：
1. **整段贴文、页面压满**：把论文摘要或长段落直接塞入文本框，导致字号被压至不可读或文字溢出边框；
2. **数字失真与图注错配**：凭记忆取整、抄错数值或单位，正文引用的图号/表号与页内图注、面板标签不一致；
3. **占位图与编造曲线**：缺少矢量图或原始数据时用空白占位框、示意曲线冒充实验结果；
4. **破坏模板约束**：新建或重排时覆写母版背景、主题色、字体层级或页脚样式；
5. **改一页伤全局**：执行局部内容压缩、改数或换图时，顺手重排或污染未修改页面及母版/版式 XML；
6. **导出渲染塌版**：PPTX 转 PDF/PNG 后出现字体静默替换、文本换行溢出、图表拉伸变形或图片丢失；
7. **版本失控**：多轮修改后无法准确对比每轮改动内容与原因，改坏后无法无损回退，交付目录混杂不同轮次的旧图与旧稿。

把学术 PPT 的“新建 + 局部编辑 + 图表治理 + 版本回退 + 渲染审计”沉淀为可复跑、可审计的 Agent Skill，能够在真实科研汇报流程中直接降低返工率并保证每一页事实可回溯到原始材料。

---

## 二、好作品：方案设计、核心流程与适用条件

### 1. 架构与核心创新
`academic-ppt-studio` 采用**“指令规程（`SKILL.md`）+ 零外部强依赖 OOXML 引擎（Python 3.9+ 标准库）+ 科学工具按需增强”**的设计：

| 模块 | 路径 | 职责与核心能力 |
|---|---|---|
| Skill 规程 | `SKILL.md` | 5 阶段执行协议、图表三分类闸门、预算检查点与异常处理矩阵 |
| 统一 CLI | `scripts/ppt_studio.py` | 11 个子命令：`probe / inspect / extract / crop / build / edit / render / diff / audit / rollback / promote` |
| OOXML 内核 | `scripts/ooxml_core.py` | PPTX/POTX 深度解析（画布、主题色/字体、母版/版式占位符继承）、中西文字宽与自动缩字模型、纵横比锁定、SHA-256 部件指纹、合规 `notesMaster`/`notesTheme` 构造 |
| 模板新建引擎 | `scripts/deck_builder.py` | 严格继承模板母版/版式/主题生成可编辑 PPTX；支持原生 `<a:tbl>` 表、原始/裁切图（`cite_original`）与 300 DPI 数据驱动重绘（`redraw_from_data`，缺 `matplotlib` 时诚实降级为原生表）；同步产出 `speaker_notes.md`、`evidence_map.json`、`replay_manifest.json` |
| 外科式编辑器 | `scripts/deck_editor.py` | 对已有 `starting.pptx` 或前序版本执行 13 类局部修补（标题/要点/指定形状/跨 run 文本替换/表格单元格/替换图并同步图注/插图/备注/增删重排页）；**未涉及的页面、母版、版式、主题、图表与媒体按字节原样复制**；输出 `diff_from_prev.json`（含母版与未改动页 SHA-256 零误伤证明、术语/符号锁定校验与逐页统一 diff） |
| 多源材料提取器 | `scripts/source_extractor.py` | 纯标准库解析 DOCX（段落+表）、CSV/TSV、PPTX/POTX、MD/TXT/JSON；结合容器内 `pdftotext`/PyMuPDF/`pdfimages`/`tesseract` 保留 PDF 物理页码、识别图注表题与扫描 OCR 页，并提供 300 DPI `crop` 高清原图裁切 |
| 渲染与审计引擎 | `scripts/render_audit.py` | `fc-match` 字体替代预检；独立临时配置目录调用 LibreOffice 无头导出 PDF + `pdftoppm`/PyMuPDF 生成逐页 PNG 预览；自动化核查页数/文本存活/嵌入图数量、元素越界与重叠、图号表号一致性、数值溯源（对照原始材料与 Python 复算账本 `evidence_ledger.json`）、影响半径、`output_contract` 合规性；支持不可变版本台账 `versions.json`、非破坏性 `rollback` 与原子 `promote` |
| 规范与示例 | `references/`、`examples/minimal_example/` | 完整 JSON Schema、6 类异常处理手册与可独立运行的最小调用示例（明确标明为合成示例，不冒充正式案例） |

### 2. 五阶段工作流
1. **探针与契约锁定（`probe` + `extract`）**：读取 `/input/case.json`、`task.md`、`environment/resources.yaml` 与模板/起始稿，记录 `case_id`、`output_contract`、受众、页数、时长、版式占位符与 `fc-match` 字体替代状态。
2. **证据账本与图表闸门**：通读真实论文文本与数据表，建立 `evidence_ledger.json`（含 Python 复算派生值），按 `cite_original` / `redraw_from_data` / `native_table` 三分类治理图表，严禁占位图与凭空曲线。
3. **双路由成稿与迭代（`build` / `edit` / `rollback`）**：从论文+模板新建走 `build`；对起始稿或上一轮做局部压缩、改受众/语言、纠错、换图或调备注走外科式 `edit`；若某轮产生回归，用 `rollback` 无损恢复并保留完整版本历史。
4. **真实导出与多维审计（`render` + `audit`）**：真实导出 `deck.pdf` 与 `preview-*.png`，结合逐页目检与自动化事实/结构/影响半径审计，消除告警后再交付。
5. **原子晋级与契约输出（`promote` + 最终 `audit`）**：将单一通过验收的版本原子发布至 `/app/output/`，并生成严格满足 `output_contract` 的 `result.json`。

### 3. 适用条件与边界
- **运行依赖**：核心 OOXML 读写、编辑、版本管理与结构审计仅需 **Python 3.9+ 标准库**（无需安装 `python-pptx` 或 `lxml`）。PDF 文本提取、高分辨率裁图、数据图表重绘、字体预检及 PDF/PNG 导出按需自动调用容器预装的 `pdftotext` / `PyMuPDF (fitz)` / `pdftoppm` / `pdfimages` / `matplotlib` / `fc-match` / `libreoffice` / `tesseract`。
- **不适用范围**：不负责论文精读综述生成、不替代专业统计建模，且 `build` 路线不迁移旧稿复杂动画/自定义宏（需要保留旧页动画与原生图表时，请使用 `edit` 路线只修补目标页 XML）。
- **异常诚实原则**：遇到缺图、仅位图不可取数、模板缺占位符、字体缺失替代、页数超限或渲染器缺失/失败时，分别按 `missing` / `uncertain` / `failed` 如实记录并保留可用可编辑产物，绝不编造数据或伪造 PDF/PNG。

---

## 三、好效果：本地自测验证与能力对比说明

> **诚实声明**：平台 3 个正式测试案例与基础 Agent（白板）对照结果由测评平台统一执行和生成，本文不编造任何平台基准分数。以下均为提交前在本地双环境（WSL Ubuntu 24.04 Python 3.12 零第三方包环境 + Windows Python 3.14 + Microsoft PowerPoint 实开渲染）完成的**可复跑自测验证记录**。

### 1. 本地自测结果汇总
1. **最小示例全闭环（`build` → `edit` → `rollback` → `audit` → `promote`）**：
   - 生成 3 页 `rev001`（含原生表、演讲备注与证据映射），对第 2 页执行评审口径局部压缩与备注更新产出 `rev002`。
   - `diff_from_prev.json` 证实：仅 `ppt/slides/slide2.xml` 变更，第 1、3 页及母版/版式/主题 SHA-256 100% 字节一致，术语锁定违例为 `0`；执行 `rollback --to rev001 --as-rev rev003` 后 `rev003/deck.pptx` 与 `rev001/deck.pptx` SHA-256 完全一致；最终 `audit` 错误数为 `0`。
2. **6 页多源科研案例 + 外科式编辑 + 负测试故障注入**：
   - 输入包含自定义 16:9 模板、DOCX（段落+表）、CSV 数据表、两张高分辨率测试图及模拟 `case.json`（含 `output_contract`）。
   - `rev002` 对第 2 页压缩正文、第 4 页换图并自动同步更新图注、第 5 页追加备注：`diff_from_prev.json` 证实仅 `slide2.xml` 与 `slide4.xml` 发生变更（仅改第 5 页备注时 `slide5.xml` 保持零改动），母版/版式/主题与未改动页 100% 字节一致。
   - **负测试故障注入（`rev003_bad`）**：故意在第 3 页植入原文不存在的数字 `99.91%`、未支撑引用 `Fig. 9`，并用 `replace_text` 篡改锁定符号 `2.45 MPa -> 3.00 MPa`。`audit` 准确返回退出码 `1`，一次性捕获全部 3 类问题（`terminology_violation`、`unverified_numeric_tokens`、`unbacked_figure_or_table_ref`），随后通过 `rollback` 一键无损回退至 `rev002` 并验证契约通过（`error_count = 0`）。
   - **结构编辑验证（`rev005_struct`）**：连续执行 `add_slide` → `reorder_slides` → `delete_slides`，母版与主题保持不变且无残留无效 `sldId` 引用。
3. **跨平台与真实 PowerPoint 渲染核验**：
   - 在 WSL Ubuntu 24.04（纯 Python 3.12 标准库，`fitz/pptx/matplotlib` 均未安装）完整跑通全部测试并验证 `fc-match` 精确字体预检。
   - 使用本地 Microsoft PowerPoint COM 实开全部 3 份生成/编辑后的 `.pptx` 文件（`test2_realistic/output/deck.pptx`、`rev005_struct/deck.pptx`、`test1_minimal/output/deck.pptx`），**零损坏、零修复弹窗**；全部 6 页演讲者备注在 PowerPoint 备注页完整可见；真实导出 PDF 与逐页 1280×720 PNG 并完成逐页目检（无文字溢出、无元素重叠、表格比例均衡、换图后图注同步正确）。
4. **独立盲测问题闭环与专项回归通过**：针对独立只读盲测识别的全部 P0/P1/P2 边界项完成修复并通过专项回归验证（纯标准库 Python 3.14.6 环境，零回归）：
   - **P0 严格契约校验**：`render_audit.py` 补全 `allowed_top_level_keys` / `additionalProperties: false`、`status_enum`、基础字段类型校验以及 `deliverables` / `*_path` 声明文件真实存在性检查；负测试准确拦截多余顶层键（`extra_forbidden_key`）、非法状态枚举（`success`）与缺失产物路径。
   - **P1 编辑态证据同步**：`deck_editor.py` 在执行 `insert_visual`、`replace_image` 与 `add_slide` 时自动同步 `visuals[]`（含图注、来源、`sha256`）及 `sources[]` 到 `evidence_map.json`（并在 `insert_visual` 缺 `matplotlib` 时同样降级为原生表），消除编辑插图后的 `unbacked_figure_or_table_ref` 误报。
   - **P1 复合数值拆解溯源**：`render_audit.py` 按 `±`/`+/-`/`/`/`–` 拆分复合数值并做精确十进制规范化比对，消除 `chart_fallback_to_table` 生成 `"19.5 ± 0.5"` 时的 `unverified_numeric_tokens` 误报，同时仍准确拦截伪造数值 `19.9`。
   - **P2 零占位符标题识别与表格 Diff 可见性**：`ooxml_core.py` 对无 `<p:ph type="title"/>` 的自定义版式按命名及顶部最大字号文本框兜底提取 `title`（且不重复进入正文）；`deck_editor.py` 与 `render_audit.py` 将 `<a:tbl>` 表格行纳入 `slide_diffs[].text_diff`，使单元格修补在逐页 diff 中清晰可查。
5. **真论文双环境压测闭环（`ppt_test_venv` + 纯标准库 `D:\python\python.exe` 全项通过）**：针对两轮真实顶刊论文压测与本机 PowerPoint 实渲发现的全部 P0/P1/P2 问题完成修复并双环境回归验证通过：
   - **P0-1（ECMA-376 `CT_Presentation` 严格子元素顺序）**：在 `ooxml_core.py` 提取 `ensure_sld_id_lst()` 并接入 `deck_builder.py` / `deck_editor.py`，确保对真 Office 空模板（如初始无 `<p:sldIdLst>` 的 `template.pptx`）新建或插页时，`<p:sldIdLst>` 严格位于 `sldMasterIdLst`/`notesMasterIdLst` 之后、`sldSz`/`notesSz`/`defaultTextStyle` 之前，消除 PowerPoint 实开 0 页风险。
   - **P0-2（深色模板原生表格 WCAG ≥ 4.5:1 配色与审计阻断）**：`resolve_table_palette()` 按母版/版式背景亮度自适应高对比度表头与显式奇偶行填充，实测 `template_dark_16x9.pptx` 表格最低对比度达 **8.33:1**（WCAG AAA）；`render_audit.py` 新增 `low_table_contrast` 报错门禁，并复测成功拦截旧版低对比度暗底表格（`RC=1`）。
   - **P1-1 & P1-2（Lancet 中圆点小数规范化 + 关键百分比/`p` 值与页码范围防篡改）**：`render_audit.py` 规范化 `1·59` / `p=0·0012` / `−` 等排版符号，在真实 `08_RECOVERY.pdf` 干净版实现 `0` 误报，同时对 `19%→18%`（页码窗口校验捕获 `metric_not_on_cited_page`）与 `p=0.0012→p=0.0045`（捕获 `unverified_critical_metrics`）均精准阻断（`RC=1`）。
   - **P1-3（JATS XML 纯标准库全量提取）**：`source_extractor.py` 新增 `extract_jats_xml()`，在真实 `17_Ru-PCN-PEI.xml` 上提取 38 个章节、166 个正文与嵌套列表段落、4 张图注与 4 张结构化表格。
   - **P1-4（LaTeX 源码解析 + 矢量 PDF 图件安全嵌入）**：`source_extractor.py` 在真实 `04_SSD_作者源码.tar.gz` 提取 21 条 `\caption{}`、12 张 `\begin{tabular}` 表与 12 处 `\includegraphics`；`prepare_raster_image_bytes()` 在有 `pymupdf`/`pdftoppm` 时自动将矢量 `.pdf` 图件 300 DPI 栅格化为 PNG 嵌入，无栅格化工具时显式报 `unsupported_visual_format` 错误，严禁将原始 `.pdf` 字节塞入 `ppt/media/`。
   - **P1-5 & P2（多行长图注自适应框高、`pymupdf` 提图回退与跨页图号引用）**：108 字中英长图注自动扩高至 57.92 pt 且零溢出；`10_A-Lab.pdf` 缺 `pdfimages` CLI 时经 `pymupdf` 回退提取 20 张内嵌图且无 `FutureWarning`；跨页提及本册已展示的 `Fig. 2` 归入 `cross_slide_refs`，零误报。
6. **提交包合规核验**：
   - 共 16 个纯 UTF-8 无 BOM（统一 LF）文本文件（含 `GITHUB_URL.txt`，远低于 50 文件上限），单文件最大 ~77 KB（远低于 500 KB 上限），总计 ~343 KB（远低于 2 MB 上限），无二进制文件、无 `__pycache__`、无软链接、无凭证信息。

### 2. 相对无 Skill 基础 Agent 的可核验能力增益（设计对照）

| 考察维度 | 无 Skill 基础 Agent 常见风险 | 加载 `academic-ppt-studio` 后的机制保障 |
|---|---|---|
| 模板与母版继承 | 重建默认白板样式或覆盖页脚/主题色 | 直接拷贝真实模板 ZIP 并按 `type`/`idx` 继承母版与版式；SHA-256 验证母版零篡改 |
| 局部编辑影响半径 | 重写整套生成脚本导致未改页样式漂移 | 外科式 `edit` 按字节保留未涉及页与母版，`diff_from_prev.json` 输出逐页影响证明 |
| 事实、数值与图注一致性 | 摘要粘贴、数字按印象取整、图号对不上 | `evidence_ledger.json` + 自动化数值/图号审计 + 换图同步更新图注 |
| 多轮迭代与交付确定性 | 文件覆盖混乱、改坏难以恢复 | 不可变 `revNNN` 目录 + `versions.json` 台账 + 非破坏性 `rollback` + 原子 `promote` |
| 环境鲁棒性与诚实降级 | 缺包报错中断或伪造预览 | 核心零第三方依赖，工具按需探测，缺渲染器/缺图/字体替代一律诚实标记不造假 |
