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
| Skill 规程 | `SKILL.md` | Quick Start 双主干路由（`auto-build` / `quick-edit`）、硬约束锁定、图表三分类闸门与异常处理矩阵 |
| 统一 CLI | `scripts/ppt_studio.py` | 2 条一键复合主干（`auto-build` 含 `<1.5 KB` `--plan-patch` / `quick-edit`）+ `patch-plan` + 11 个原子子命令（`probe / inspect / extract / crop / build / edit / render / diff / audit / rollback / promote`），启动自动兜底可写 `MPLCONFIGDIR` |
| 复合编排器 | `scripts/workflow_runner.py` | 将 11 步子命令压缩为 1–2 步：`auto-build` 串联探针/全源提取/自动草拟 `plan.draft.json`，支持 `<1.5 KB` `--plan-patch` 无损合并（保留原图/页码/时长、清除 `_auto_draft_unrefined`、防 16K Token 截断）后一键 `build → render → audit → promote → 合规 result.json`；`quick-edit` 串联不可变基线快照、`edit → diff → render → audit → 自动 promote` 及违规 `fix_hints` / 一键 `rollback` |
| OOXML 内核 | `scripts/ooxml_core.py` | PPTX/POTX 深度解析（画布、主题色/字体、母版/版式占位符继承）、ECMA-376 `CT_Presentation` 严格子元素排序（`ensure_sld_id_lst`）、深浅背景自适应 WCAG ≥ 4.5:1 表格配色、中西文字宽与自动缩字模型、矢量 PDF 300 DPI 安全栅格化、SHA-256 部件指纹、合规 `notesMaster`/`notesTheme` 构造 |
| 模板新建引擎 | `scripts/deck_builder.py` | 严格继承模板母版/版式/主题生成可编辑 PPTX；支持原生 `<a:tbl>` 表、原始/裁切图（`cite_original`）、自适应多行图注框高与 300 DPI 数据驱动重绘（`redraw_from_data`，缺 `matplotlib` 时诚实降级为原生表）；同步产出 `speaker_notes.md`、`evidence_map.json`、`replay_manifest.json` |
| 外科式编辑器 | `scripts/deck_editor.py` | 对已有 `starting.pptx` 或前序版本执行 13 类局部修补（标题/要点/指定形状/跨 run 文本替换/表格单元格/替换图并同步图注与证据/插图/备注/增删重排页）；**未涉及的页面、母版、版式、主题、图表与媒体按字节原样复制**；输出 `diff_from_prev.json`（含母版与未改动页 SHA-256 零误伤证明、术语/符号锁定校验与含表格行的逐页 diff） |
| 多源材料提取器 | `scripts/source_extractor.py` | 纯标准库解析 JATS XML（章节/嵌套列表/图注/表）、LaTeX `.tex`（`\caption{}`/`\begin{tabular}`/`\includegraphics`）、DOCX（段落+表）、CSV/TSV、PPTX/POTX、MD/TXT/JSON；结合容器内 `pdftotext`/PyMuPDF/`pdfimages`/`tesseract` 保留 PDF 物理页码、识别图注表题与扫描 OCR 页，缺 `pdfimages` 时自动回退 `pymupdf` 提图，并提供 300 DPI `crop` 高清原图裁切 |
| 渲染与审计引擎 | `scripts/render_audit.py` | `fc-match` 字体替代预检；独立临时配置目录调用 LibreOffice 无头导出 PDF + `pdftoppm`/PyMuPDF 生成逐页 PNG 预览并运行轻量像素自检 `visual_render_audit`（检测空白/单色崩溃页与外缘高对比笔划裁切风险；无 LibreOffice 时诚实记 `renderer_unavailable` 且绝不误降级交付 `status`）；自动化核查表格对比度、多行图注溢出、跨页图号引用、Lancet 中圆点小数与 2 位百分比/`p` 值页码窗口溯源、影响半径、`output_contract` 严格契约合规性；支持不可变版本台账 `versions.json`、非破坏性 `rollback` 与原子 `promote` |
| 规范与示例 | `references/`、`examples/minimal_example/` | 完整 JSON Schema（`schemas.md`）、三类异常处理手册（`exception-playbook.md`）、16 项采分点页级自检表与 8 类反例对照（`page-rubric-and-pitfalls.md`）与双语标注的最小合成调用示例（不冒充正式案例） |

### 2. 双主干极速工作流（1–2 步闭环 + 11 步原子可控）
1. **新建主干（`auto-build` 2 步直达）**：先执行 `auto-build --input /input --work /app/work` 一次完成环境探针、全源提取与源码溯源初案 `plan.draft.json` / `evidence_ledger.draft.json` 生成；Agent 审改内容与裁图后，再执行 `auto-build --plan ... --out /app/output` 一键串联 `build → render（含像素自检）→ audit → promote → 严格合规 result.json`。
2. **改稿主干（`quick-edit` 1 步闭环）**：对 `starting.pptx` 或前序版本执行 `quick-edit --source ... --patch ... --work ... --out ...`，自动落盘不可变基线 `rev000_baseline`、执行外科式 `edit`、核验独立 `compare_decks` 与 `diff_from_prev.json`、运行渲染像素自检与多维事实审计；`error_count == 0` 即原子晋级并生成合规 `result.json`，拦截到违规/幻觉数字/新增未支撑图号时立即输出精确 `fix_hints` 与一键 `rollback`（或 `--auto-rollback` 自动无损回退）。
3. **11 个原子子命令全兼容**：所有底层子命令（`probe / inspect / extract / crop / build / edit / render / diff / audit / rollback / promote`）100% 保留，便于复杂多轮迭代中按需精细调用。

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
6. **官方 Wenyon 契约原生兼容、一键主干升级与像素/沙箱加固闭环**：
   - **原生列表型 `output_contract` 与官方运行时输入全自动对齐**：完整兼容官方列表型（`["case_id","status","editable_source","export_artifact","content_map","compliance_checks","exceptions"]`）、平铺字典与 JSON Schema 契约；自动递归解析 `/input/case.json`、`material.json`、`artifacts/slide-workorder.json`、`target-template.pptx` 与 `starting-deck.pptx`，默认输出 `/app/output/presentation.pptx`（及 `presentation.pdf`）与全字段合规 `/app/output/result.json`（合法空 `exceptions: []` 100% 通过校验，无 LibreOffice 时在 `export_artifact` 诚实记 `renderer_unavailable` 且绝不误降级 `status`）。
   - **一键主干（`auto-build --plan-patch` + `patch-plan` + `quick-edit`）与防 16K 截断护栏**：双环境验证 `auto-build`（段落重组过滤坐标轴标签/尾页/半截残句、标题/副标题/要点去重、标记 `_auto_draft_unrefined`）与 `< 1.5 KB` `--plan-patch` / `patch-plan` 无损合并（保留原图绑定、页码来源与时长分配，同步合并 `evidence_ledger.derived_calculations`，避免整份重写 8 KB+ JSON 触发 16,384 Token 截断）；`quick-edit` 自动创建 `rev000_baseline`、输出 SHA-256 零误伤证明、拦截幻觉数字/术语违例/新增未支撑图号 + `--auto-rollback` 无损回退。
   - **三类异常严格分桶、像素视觉审计与零噪声沙箱**：`audit_report.json` 与 `result.json` 显式区分 `missing_materials`（材料/原图缺失）、`cannot_determine`（位图不可取数/OCR 疑字/字体替换等不确定项）、`execution_failures`（渲染器缺失或运行失败）；`visual_render_audit` 内置 `PIL` → `pymupdf` → 纯标准库 PNG 三级回退（99.68% 极简白底/暗底封面零误杀、真正空白崩溃页阻断 `RC=1`、边缘裁切告警）；`MPLCONFIGDIR` 自动兜底消除受限沙箱 `WinError 5` 与 `FutureWarning`，SHA-256 十六进制语料零 `decimal.Overflow`。
7. **提交包合规核验**：
   - 共 18 个纯 UTF-8 无 BOM（统一 LF）文本文件（含 `GITHUB_URL.txt` 与 `references/page-rubric-and-pitfalls.md`，远低于 50 文件上限），单文件最大 ~101 KB（远低于 500 KB 上限），总计 ~485 KB（远低于 2 MB 上限），`yaml.safe_load` 通过，无二进制文件、无 `__pycache__`/`.pyc`、无软链接、无凭证信息。

### 2. 本地真实论文可复跑能力对比（无 Skill 基础脚本 vs `academic-ppt-studio`）

> 以下对照严格基于本地可复跑真实论文与模板实测（**不代表、不编造任何平台官方评测分数**），对比常见无 Skill 临时脚本（如直接调用朴素 `python-pptx` 从头重建）与加载 `academic-ppt-studio` 后的工程差异：

| 本地实测真实论文 / 场景 | 无 Skill 基础脚本常见表现与失效点 | 加载 `academic-ppt-studio` 后的实测机制与可复跑结果 |
|---|---|---|
| **`04_SSD.pdf`（Mamba-2 / SSD，52 页）→ 深色 16:9 模板 `dark_16x9_verified.pptx`** | 需手写多轮解析/画图/排表脚本；深色模板插原生表易出现暗字配暗底（对比度 1.1:1 不可读）；长图注常溢出底部；多轮改稿需整套重跑 | `auto-build` + `crop`（300 DPI `1071×1254` / `2142×924`）+ 300 DPI 数据重绘 + 深色自适应原生表（最低对比度 **8.33:1** WCAG AAA）+ 多行图注自适应扩高（57.92 pt 零溢出）；`quick-edit` 改第 2 页时仅 `slide2.xml` 变更，其余 6 页与母版 SHA-256 100% 一致；`audit` `RC=0, error_count=0` |
| **`01_GELU.pdf`（10 页）→ 真 Office 4:3 空模板 `template.pptx`** | 朴素脚本向无 `<p:sldIdLst>` 的真 Office 空模板追加节点易违背 ECMA-376 顺序，导致 PowerPoint 打开显示 0 页；无篡改门禁 | `ensure_sld_id_lst()` 严格按 `sldMasterIdLst → notesMasterIdLst → sldIdLst → sldSz` 排序，真 Office/PowerPoint 实开 5 页正常；干净版 `audit` `RC=0`，CIFAR-10 误差 `7.89% → 6.50%` 篡改版被 `unverified_critical_metrics` 精准阻断（`RC=1`） |
| **`08_RECOVERY.pdf`（Lancet 临床试验，中圆点小数 `1·59`/`p=0·0012`）** | 文本正则易误判 Lancet 中圆点小数产生大量误报，或因忽略 2 位整数百分比/跨页巧合数字而放过 `19% → 18%`、`p=0.0012 → p=0.0045` 等严重临床数据篡改 | 自动规范化 Lancet 中圆点小数与 Unicode 负号，干净版 0 误报（`RC=0`）；篡改版按物理页 `±1` 窗口与关键指标门禁同时拦截 `18%`（`metric_not_on_cited_page`）与 `p=0.0045`（`unverified_critical_metrics`, `RC=1`） |
| **`10_A-Lab.pdf` + `10_A-Lab_作者勘误.pdf`（多源勘误迭代 + 含模板 SHA-256 语料）** | 缺 `pdfimages` 时无法提取 PDF 内嵌图；勘误修订易波及未改页或改坏前序版本；缺乏跨页 `Fig. 2` 索引 | 缺 `pdfimages` 自动回退 `pymupdf` 提图 **20 张**（零 `FutureWarning`）；勘误改稿后 `quick-edit` 保留未改页字节一致且支持一键 `rollback`；跨页引用 `Fig. 2` 识别为 `cross_slide_refs` 零误报；SHA-256 十六进制串零 `decimal.Overflow` |
| **多形态学术源码：`17_Ru-PCN-PEI.xml`（JATS XML）& `04_SSD_作者源码.tar.gz`（LaTeX + 矢量 PDF 图）** | 常见脚本仅处理 PDF 文本，忽略 JATS XML 表格/嵌套列表与 LaTeX `\caption`/`tabular`，甚至误将矢量 `.pdf` 原字节塞入 `<p:pic>` 导致 PowerPoint 报错损坏 | 纯标准库提取 JATS XML（38 节 / 166 段 / 4 图 / 4 表）与 LaTeX（21 条 `\caption` / 12 张表 / 12 处 `\includegraphics`）；矢量 `.pdf` 图有 `pymupdf`/`pdftoppm` 时自动 300 DPI 转 PNG，否则显式报 `unsupported_visual_format` 拒绝损坏 PPTX |
| **步数效率、渲染像素自检与契约交付** | 需多轮散装命令串联，易因额外顶层键/缺文件破坏 `output_contract`，或遇无 LibreOffice 环境误报失败/降级 `status` | 1–2 步 `auto-build`/`quick-edit` 走完闭环并自动生成严格满足 `output_contract` 的 `result.json`；有预览 PNG 时自动运行 `visual_render_audit` 拦截空白崩溃页与边缘裁切风险，无 LibreOffice 时诚实记 `renderer_unavailable` 且绝不误降级 `status` |
