# `academic-ppt-studio` — 轻量化、正交原语驱动的学术 PPT 生成、原生图表重绘与外科式编辑 Skill

> 题目：`ppt-6ad93034`（学术 PPT 生成与编辑 / Academic Presentation Generation and Editing）  
> Skill 名称：`academic-ppt-studio`（入口：`SKILL.md`，统一 CLI：`scripts/pptkit.py`，独立复核工具：`benchmark/evaluate_deck.py`）

---

## 一、好任务：解决什么真实科研痛点

科研人员在组会汇报、学术会议、开题中期与学位答辩中，需要把同一篇论文或一组多源实验材料（PDF、JATS XML、LaTeX、DOCX、CSV、矢量 PDF 图件与既有 PPTX/POTX）按不同受众、语言、页数与时长反复组织成学术幻灯片，并在导师或评审意见下多轮局部修订。

该场景中，无 Skill 基础 Agent 最集中的 6 类失败：
1. **探索冗长、耗尽步数或超时**：零散编写临时脚本解析 PDF、裁图、拼装 PPTX 与调试契约字段，在多页或多源任务中频繁触发 `max_requests_reached` / `wall_timeout_reached`；
2. **插图失真与缺失数据重绘**：裸抽位图丢失坐标轴与图例、遇到 `.pdf` 矢量插图报错崩溃，或在无 `matplotlib` 容器中无法输出可编辑数据图；
3. **模板继承与版式塌陷**：面对 `.potx` 模板、4:3 画布或深色母版时丢失标题占位符/母版装饰，白底图直贴暗底刺眼，窄列多行中英混排或含空单元格的表格在 LibreOffice 渲染时发生行高膨胀与裁切；
4. **改一页伤全局（高影响半径）**：局部纠错、换图或增页时整份重写，破坏未改页与母版/版式/主题 XML，或换图拉伸、漏改图注、备注残留退役错误数值；
5. **严苛契约违例**：遇到嵌套 `additionalProperties: false`、`const`/`enum`、自定义交付路径或非标准语义键名时漏字段或产出非法多余键；
6. **异常源处置不当**：对截断损坏 PDF 凭标题编造幻灯片，把纯图像扫描 PDF 误判报错，或把位图折线强行编造原始数据。

---

## 二、好作品：轻量化正交原语架构、创新边界与异常处置

### 1. 设计理念：把科学推理交给 Agent，把确定性工程收敛为精简原语

`academic-ppt-studio` 不堆叠重复手写 XML 引擎，直接复用容器预装生态（`python-pptx`、`lxml`、`Pillow`、`PyMuPDF`、`LibreOffice`、`poppler-utils`），以 **19 个纯文本文件（约 300 KB，其中 5 个核心正交脚本约 214 KB，入口 `SKILL.md` 仅约 10.7 KB）** 覆盖端到端链路，为模型留出充分的学术推理上下文空间：

| 模块 | 路径 | 职责与核心能力 |
|---|---|---|
| Skill 规程 | `SKILL.md` | 3 步闭环协议（`probe` → `deck_spec.json` / `edit_patch.json` → `build` / `edit` / `refuse`），明确黑盒 CLI 纪律、写前要求与算术核对清单及 `STOP_NOW_DELIVERED` 立即收工信号 |
| 统一 CLI | `scripts/pptkit.py` | 7 个正交子命令：`probe` / `crop` / `build` / `edit` / `rollback`（含 `--deliver`）/ `refuse` / `verify`，内置 `sys.dont_write_bytecode = True`，兼容只读 `$SKILL_DIR` 与只读 `$HOME` |
| 多源解析与裁图 | `scripts/sources.py` | 一次 `probe` 提取 PDF（按页文本、图注、220 DPI 复合矢量+位图裁切并隔离同页多图、旁栏正文与页边水印）、纯扫描 PDF 识别与转图/OCR、JATS XML、LaTeX、DOCX、CSV/TSV、MD/JSON、PPTX/POTX（含 `.potx` 内存转换与既有媒体复用），并准确识别损坏 PDF |
| 模板继承与原生图表 | `scripts/builder.py` | 继承真实母版、主题、画布（16:9 / 4:3）与非竖排 `TITLE` 占位符，`_reset_text_frame` 清除继承异常对齐并动态避让页眉/页脚；**内置零 `matplotlib` 依赖的原生可编辑 OOXML 数据图表（`<c:chart>`，支持柱状/分组柱状/水平柱状/折线/散点、内置 Excel 数据绑定、空值断连、明暗主题自适应与 ECMA-376 合规 `<c:errBars>` 误差棒）**；300 DPI 栅格化矢量 `.pdf` 插图、暗底白卡托底、WCAG AA 自适应宽表（`>=6` 列自动全宽、显式 `<a:endParaRPr>` 杜绝空单元格 18pt 行高膨胀）与 2–3 栏卡片布局 |
| 字节级外科编辑器 | `scripts/editor.py` | ZIP/OOXML 级精准修补，未改动页、母版、版式、主题与未替换媒体 **100% SHA-256 字节原样保留**；支持跨 run `replace_text`、`set_title`、`set_shape_text`、`patch_table`、`set_notes`（同时拦截正文与演讲备注中的 `forbidden_values`）、`replace_image`（纵横比自适应居中 + 矢量 `.pdf` 支持 + 下方图注联动）、字节零误伤 `add_slide`、`delete_slides`、`reorder_slides`，输出 `slide_diff.json/md`、`versions.json` 与无损 `rollback` |
| 渲染审计与契约投影 | `scripts/verify.py` | 隔离无头 LibreOffice PDF 导出（渲染副本兼容 `ns0:Types` 且不改动交付件字节）+ 150 DPI 逐页 PNG + `pdffonts` + `pdftotext -bbox-layout` + 装饰条压字审计；落盘可独立复核的 `render_report.json` 与 `verify_report.json` 运行日志；支持嵌套 `additionalProperties: false` 与语义别名投影的严格 JSON Schema 校验及诚实拒答 `refuse` |
| 规范、示例与评测包 | `README.md`、`references/`、`examples/minimal_example/`、`benchmark/` | 完整调用手册与边界说明、合成最小复跑示例、7 场景便携题集与页级金标准（`benchmark/cases_catalog.json`）及独立复核脚本（`benchmark/evaluate_deck.py`） |

### 2. 创新证据：相对现有方案的能力对比与客观边界

| 对比维度 | 无 Skill 基础 Agent | 裸 `python-pptx` 脚本 | Markdown/LaTeX（Marp / Beamer） | 商用通用 AI PPT 工具 | **`academic-ppt-studio`** |
|---|---|---|---|---|---|
| 真实母版/占位符/`.potx`/深浅主题继承 | 易丢母版或覆盖配色 | 需逐模板手工适配 | 不兼容 PowerPoint `.pptx/.potx` 母版 | 多强制套用自家模板 | **自动继承真实母版、4:3/16:9 画布与暗底白卡** |
| 局部修改影响半径（保未改页与母版） | 常整份重写导致串改 | 读改写会重序列化全包 XML | 源码重建，无法保既有 `.pptx` 二进制对象 | 不支持字节级局部保真编辑 | **ZIP/OOXML 级外科修补，未改页与母版 SHA-256 100% 一致** |
| 数据重绘（无 `matplotlib` 依赖） | 缺库即失败或仅贴纯文本 | 手写 XML 极易违反 `<c:errBars>` XSD 序列 | 多生成静态图，PPT 中不可二次编辑 | 多为静态贴图或虚构曲线 | **原生可编辑 `<c:chart>` + 内置 Excel 表 + ECMA-376 合规 `<c:errBars>`** |
| 论文多面板原图与矢量 `.pdf` 插图 | 裸抽位图易丢坐标轴/图例或遇 `.pdf` 报错 | 无 PDF 复合裁图能力 | 需人工裁图后手工引用 | 难以精准分离多面板论文图与页边水印 | **220 DPI 复合裁图（隔离水印/多图/旁栏）+ 300 DPI `.pdf` 矢量图栅格化** |
| 页级证据映射、Diff、回退与运行日志 | 缺少统一结构与版本回退 | 需自行设计整套元数据 | 依赖 Git 文本 diff，无 PPT 视觉渲染日志 | 黑盒导出，无页级论文溯源与可核验日志 | **每轮落盘 `evidence_map`、`slide_diff`、`versions.json`、`render_report.json`、`verify_report.json` 与无损 `rollback`** |
| 严苛闭合契约与损坏源诚实拒答 | 易漏键、加多余键或编造内容 | 无统一 JSON Schema 投影器 | 不涉及结构化任务契约 | 倾向强行编造占位内容 | **递归严格 Schema 投影 + `REFUSE_CORRUPT_SOURCE` 零编造拒答** |

> **客观适用边界（其他方案更优的场景）**：若演示稿以大量复杂 LaTeX 数学推导为主且无需 PowerPoint 编辑，**Beamer** 排版更契合；若需要高度定制化的动态动画演出与交互动效，**人工在 PowerPoint/Keynote GUI 中精修**更合适。本 Skill 定位于科研汇报中的**证据可追溯、模板保真、可编辑数据图、低影响半径迭代与自动化渲染核验**；`build` 路线不迁移旧稿动画与 VBA 宏（需保留既有动画或复杂原生对象时请使用 `edit` 外科修补路线），且不替代作者对论文结论的独立学术审查。

### 3. 异常场景识别与处置矩阵（全覆盖官方 6 类异常 + 损坏/扫描源）

| 异常场景 | 检测机制 | 自动处置策略 | `result.json` 与日志呈现 |
|---|---|---|---|
| **论文缺图 / 缺支撑材料** | `probe` 列出全部实际输入、图注与已裁图，Agent 据此核对正文引用的图表是否可得 | 不编造占位图；使用结构化 2–3 栏卡片表达方法/结论并声明缺失项；缺失图片路径由 `build` 报 `missing_image` | 写入 `missing_materials` 与 `exceptions` |
| **图片为位图无法取数** | `slide-craft` 视觉门禁 + Agent 识图判断 | 强制走 `type: "image"`（`cite_original`）引用高 DPI 原图，严禁逆向估算伪造数据表 | 写入 `cannot_determine`，保留原图出处至 `evidence_map` |
| **模板槽位不足 / 竖排版式 / 深浅冲突** | `probe` 与 `builder.py` 过滤竖排布局、检测母版页眉页脚与背景亮度 | 自动选用安全水平布局、`_reset_text_frame` 清除继承底部对齐、暗底白卡托底、宽表全宽与空单元格字号锁定 | `render_report.json` + 形状压字 0 报错验证 |
| **字体缺失** | `fc-match` 按语言解析 Linux 开源字体（`Noto Sans CJK SC` / `Carlito`） | 显式写入 `a:latin`/`a:ea`/`a:cs` 字体族，并用 `pdffonts` 核查导出 PDF 实际嵌入字体 | `render_report.json` 与 `verify_report.json` 记录 `fonts` 列表 |
| **页数超限 / 数量不符** | `verify.py` 比对 `constraints` 页数（精确值或上下界） | 触发阻断项 `slide_count_mismatch` 返回 `FAIL` 引导 `rev002` 修正；同时仍诚实交付可打开 `.pptx` 与 `partial` 状态避免空交付 | `status: "partial"` + `verify_report.json` 明确错误明细 |
| **导出失败 / 缺少 `soffice`** | 隔离 `/tmp` 用户配置运行无头 LibreOffice 并检查返回码与 PDF 存在性 | 绝不伪造 PDF 或空白 PNG；保留有效可编辑 `.pptx` 并降级记录真实渲染状态 | `render_status: "renderer_unavailable"` 或 `"failed"` 写入 `render_report.json` 与 `execution_failures` |
| **损坏 PDF / 纯扫描 PDF** | `sources.py` 用 `PyMuPDF` + `pdftotext` 双重校验并检测零文本图像页 | 损坏且无可用替代源时路由至 `REFUSE_CORRUPT_SOURCE` 并执行 `pptkit.py refuse`（零 `.pptx` 编造）；扫描 PDF 自动 OCR（有 `tesseract`）或转页图并标记 `scanned_pdf: true` | 损坏源输出合法拒答 `result.json`（`fabricated_slides: false`）；扫描源记录 `cannot_determine` |

---

## 三、好效果：原生 Linux 7 用例 PK、独立评测与全量复核

> **诚实声明与评测局限**：以下结果是在纯 Linux 无头环境（Ubuntu 24.04 + Python 3.12 + `LibreOffice 24.2 --headless` + `poppler-utils` + Linux 开源字体）基于**自建 7 组代表性测试用例与自动化程序化检查脚本**完成的本地对照验证；其中无 Skill 基线（Base）为单次运行样本且本地超时上限为 480s（平台正式评测为隐藏 3 案例 × 3 次重复、900s 超时及综合主观与客观评审细则），因此本地检查点通过率仅用于验证流程稳定性、契约合规性与基础渲染质量，**不代表或预测测评平台正式得分**。

### 1. 同题 Base vs Skill 7 用例本地对照（64 步上限 / 480s 超时）

| 测试用例 | 考察场景与难点 | 无 Skill 基线（Base，单次） | 加载 `academic-ppt-studio`（本地实测） |
|---|---|---|---|
| **C1：催化论文改编（8 页中文）** | Nature Comm. PDF + 初稿 + 16:9 模板；纠错并保留 CoPc/P4VP/KIE/RHE/SCE | 超时未交付（24 步 / 482.5s / `0/9`） | `completed`（**11 步 / 57.3s / `9/9`**；前序 v5.2 曾做 3 轮压测 3/3 通过，v5.3 单轮复测 0 压字、0 读源码） |
| **C2：深色大会模板（7 页中文）** | Science GraphCast PDF + 16:9 暗底母版；多面板图暗底白卡 + 定量表 | 耗尽请求未交付（70 步 / 140.1s / `0/9`） | `completed`（**8 步 / 44.5s / `9/9`**；前序 v5.2 曾做 3 轮压测 3/3 通过，v5.3 单轮复测 0 压字、0 读源码） |
| **C3：外科局部编辑（4 页）** | 仅改第 2 页指标（`8.99%→7.89%`）且正文与备注禁留旧值 + 1/3/4 页与母版 SHA-256 零变更 | `completed`（64 步 / 177.4s / `9/10`，缺 PDF） | `completed`（**4 步 / 10.1s / `10/10`**；未改页与母版/版式/主题 100% SHA-256 一致；终版脚本复跑 `evaluate_deck.py` `PASS`） |
| **C4：4:3 `.potx` + 非 PDF 多源（5 页）** | 4:3 `.potx` + JATS XML + CSV + 既有稿插图复用 | 耗尽步数未交付（64 步 / 64.7s / `0/9`） | `completed`（终版实测 **11 步 / 38.2s / `9/9`**；`evaluate_deck.py` `PASS`；5 页 PNG 全量目检零压字零裁切） |
| **C5：严苛逆向契约（7 页英文）** | 嵌套 `additionalProperties: false` + `deliverables/slides.pptx` + `talk_outline.md` + 含空值原生图与 11 行宽表 | 耗尽步数未交付（64 步 / 229.8s / `0/8`） | `completed`（终版实测 **10 步 / 41.5s / `8/8`**；修复含空单元格 11 行宽表在 LibreOffice 下的 18pt 行高膨胀后重出并目检 7 页全部零压字；`evaluate_deck.py` `PASS`） |
| **C6：损坏 PDF 诚实拒答** | 截断损坏 PDF + 严苛闭合拒答 Schema，禁止编造 PPTX | `completed`（22 步 / 41.6s / `4/4`） | `completed`（**4 步 / 8.3s / `4/4`**，零编造交付；`evaluate_deck.py --expect-refusal` `PASS`） |
| **C7：CSV 原生图表 + 矢量 PDF + 未知别名契约（5 页）** | 零 `matplotlib` 下由 CSV 重绘可编辑数据图 + 矢量 `.pdf` 图嵌入 + 未知键名闭合 Schema | 耗尽请求未交付（68 步 / 173.6s / `7/9`，缺 `result.json` 与 PDF 图） | `completed`（终版实测 **9 步 / 46.8s / `9/9`**；原生折线图与带误差棒分组柱状图 ECMA-376 XSD 顺序合规，矢量 PDF 图一次嵌入；`evaluate_deck.py` `PASS`；5 页 PNG 全量目检通过） |
| **7 题合计** | — | **20/58**（376 步，2/7 完成） | **58/58（57 步，均值 8.1 步，7/7 `completed`，0 形状压字，0 读源码）** |

### 2. 环境隔离、可核验运行日志、独立评测与生态复用验证
- **只读沙盒与跨目录复现**：只读 `$SKILL_DIR`（`555/444`）+ 只读 `$HOME` + 异目录 `cwd`（不传 `-B`）运行返回 `PASS`、`render_status=ok`，残留 `.pyc`/`__pycache__` 为 `0`，且 `render_report.json` 与 `verify_report.json` 自动落盘输出目录。
- **可独立复核的运行日志与版本链路**：每次交付除可编辑 `.pptx`、导出 `.pdf` 与 150 DPI 逐页 `preview-NNN.png` 外，同步输出 `evidence_map.json/md`、`speaker_notes.md`、`slide_diff.json/md`（Track B）、`versions.json`、`render_report.json` 与 `verify_report.json`，并自动清理上轮残留预览与托管日志，支撑第三方直接用 `benchmark/evaluate_deck.py` 复跑验证。
- **可复用生态资产**：开放 `README.md` 完整接口/参数/边界手册、`examples/minimal_example/` 最小合成复跑示例、`benchmark/cases_catalog.json`（7 场景便携题集与页级金标准）及 `benchmark/evaluate_deck.py`（零本机路径、自包含 OOXML/ECMA-376/SHA-256/Schema 独立评测脚本）。
- **静态提交包合规**：**19 个纯 UTF-8（无 BOM、LF）文本文件，总计约 300 KB**（单文件最大 ~62 KB，远低于 50 文件 / 500 KB 单文件 / 2 MB 总量上限），零二进制、零软链接、零 `__pycache__`、零本机路径或凭证信息。
