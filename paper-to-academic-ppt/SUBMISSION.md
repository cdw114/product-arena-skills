# 作品提交说明 — `paper-to-academic-ppt`（论文转学术 PPT）

## 1. 好任务：解决什么真实问题，为什么值得做

科研人员在组会文献精读、国际会议口头报告与答辩准备中，高频需要将连续叙述的学术论文重构为离散、有节奏的学术幻灯片。然而，现有通用 Agent 或自动 PPT 工具在进入真实科研流程时普遍卡在六个硬痛点：

1. **段落搬运与主线丢失**：把论文摘要和正文章节机械切片贴进页面，缺乏围绕听众与时长重组的“主张—证据”叙事主线。
2. **证据错位与事实漂移**：页面引用的图表编号在论文中不存在、把结构示意图当成实验数据展示、搬运数值时改写单位（如混淆 `%` 与百分点、`mV` 与 `V`），或把基线/前人结果混写成本文结果。
3. **版面崩坏与信息过载**：长句硬塞入窄文本框导致溢出或被自动缩放成难以辨认的小字号，原始大表未提炼直接堆砌，多图并列被拉伸变形。
4. **模板破坏与无法交付**：忽略单位/会议冻结的 `.pptx` 母版、版式、配色与页脚规则，另起空白文件重画，或在改版任务中破坏原有未改动页面。
5. **备注缺失或机械复读**：缺少演讲备注，或把页面要点原封不动复制到备注中，无法提示过渡逻辑、实验前提与 Q&A 补充证据。
6. **导出不可复核**：缺乏真实的 PDF/PNG 导出渲染核验、跨机字体缺失检测与修改记录，无法核对“是否可打开、可逐页编辑、可按记录复跑”。

本题直击“**论文内容如何转化为可讲、可核验、可编辑、符合模板约束的学术 PPT**”这一真实科研工作流环节，将传统依赖手工反复校对数小时的高失误链路工程化为可复现、可审计的 Agent Skill。

---

## 2. 好作品：方案架构、使用方式、输入输出与适用条件

本作品 `paper-to-academic-ppt`（纯 UTF-8 文本包，无任何二进制文件或凭证）采用 **“确定性解析与审计工具链 + 约束驱动的叙事规划（`deck_plan.json`）”** 双层架构，专为官方 DeepSeek Harness 预算（64 轮请求 / 900 秒 / 单次 16384 tokens）优化，用极低轮次完成全流程闭环：

### 关键流程与调用方式

```sh
# 1. 解析真实论文、自动识别图表类型并裁切原图、深度解析母版/版式/字体，同时写入早期检查点
python -B "$SKILL_DIR/scripts/run.py" prepare --case /input/case.json --work /app/work --out /app/output

# 2. 按需精读目录、章节、图表注册表与模板约束（避免上下文冗余）
python -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --overview
python -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --visuals
python -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --template
# 若多子图自动裁切需微调，支持一键精确重裁：
python -B "$SKILL_DIR/scripts/run.py" crop --work /app/work --page 3 --bbox 0.05,0.08,0.95,0.52 --name fig1_clean.png

# 3. 依据 references/deck_plan_schema.md 编写 /app/work/deck_plan.json，然后一键构建、渲染并全维审计
python -B "$SKILL_DIR/scripts/run.py" build --work /app/work --out /app/output

# 4. 最终产物与 Harbor output_contract 核查
python -B "$SKILL_DIR/scripts/run.py" check --out /app/output --case /input/case.json
```

### 核心技术创新点

- **多后端论文索引与视觉类型防混淆注册表（`paper_extract.py`）**：支持 PDF（PyMuPDF / pdfplumber / pypdf / pdftotext / Tesseract OCR 降级）、JATS XML、Markdown、LaTeX 与纯文本；提供双栏阅读顺序排序、NFKC 连字规范化（消除 Nature/Science PDF 中 `ﬁ`/`ﬂ` 导致的引用匹配失败）、`p{page}:b{block}` 块级锚点、图表标题自动分类（`schematic_or_diagram` / `experimental_or_quantitative_plot` / `mixed_schematic_and_data` / `table_quantitative`），以及结合矢量图元与短标签文本块的高精度原图裁切。
- **母版/版式原生 `.pptx` 构建与已有讲稿改版引擎（`template_inspect.py` + `deck_builder.py`）**：直接读取并继承模板的 SlideMaster、SlideLayouts、主题色、固定品牌元素与页脚；支持 `create_from_template` 与 `adapt_starting_deck`（按页 `keep_existing` / `update_existing` / `create_new`）；安全清理模板样板页与空占位符，规避 `python-pptx` 修改占位符高度触发 `<a:xfrm>` 归零塌缩陷阱，保持图像原始纵横比与可读字号下限（正文 ≥ 13.5–14pt）。
- **七维确定性事实与讲稿审计器（`evidence_audit.py`）**：逐页校验 (1) 锚点与原文逐字摘录匹配、(2) 零幻觉图表编号引用、(3) 示意图冒充实验数据拦截、(4) 数值与单位一致性核查、(5) `this_work` vs `prior_work`/`baseline` 归属核验、(6) 泛化标题/长段落照搬与页数边界检测、(7) 演讲备注非复读（词元重合度门禁）与总时长配速核验。
- **真实导出渲染与几何/像素自检（`render_audit.py`）**：自动调用环境中的 `soffice` + `pdftoppm`/PyMuPDF 生成 `preview.pdf` 与 `previews/slide_XX.png`，并重开 `.pptx` 检查越界、元素重叠、塌缩文本框、图像拉伸、原生可编辑性及渲染图白页/边缘裁切风险；若环境缺少渲染器则诚实标注 `renderer_unavailable`，绝不伪造预览文件。
- **Harbor 运行契约自适应投影（`contract_utils.py`）**：自动解析 `case.json` 中的 `output_contract` 与 `environment/resources.yaml`，写入 `presentation.pptx`（或契约指定文件名）、`result.json`、`evidence_map.json/md`、`speaker_notes.md`、`render_and_version_log.json`、`validation.json` 及真实渲染预览。

### 适用条件与异常处理
- **适用**：英文/中文/双语科研论文（计算机、物理、化学、材料、生医等）在固定模板、受众、时长和页数约束下生成或改版学术汇报 PPT。
- **异常处理**：对加密 PDF 返回诚实 `refused` 检查点；对扫描版 PDF 自动尝试 `tesseract` OCR 并记录不确定性；对模板占位符不足自动启用避开标题/页脚/母版 Logo 的安全画布并写入 `change_log`；通过 `fc-list` 检测缺失模板字体并支持 `--fallback-fonts` 可控替换。

---

## 3. 好效果：本地真实论文验证与对照检验

> **诚实声明**：以下结果全部来自提交前的**本地公开论文自测环境**（用于验证脚本稳定性、审计检出能力与真实 Office 渲染效果），**并非**平台隐藏测试案例或官方评测分数；正式对照评测由平台 Harbor 容器统一执行。

在本地使用 3 篇不同学科/格式的公开论文与真实 16:9 母版模板进行端到端验证，并通过真实 Microsoft PowerPoint 导出 PDF 及 PNG 逐页人工视觉复检：

| 验证场景 | 输入来源与约束 | 核心运行结果 |
|---|---|---|
| **真实英文论文（CS/AI）** | `02_Attention.pdf`（15 页双图多表）+ 会议模板（10 min / 7–10 页） | `status: success`；7 页；**18/18 锚点逐字核验通过**；`Fig. 1/2` 准确标为 `[Schematic]`；`Table 2` 精炼对比表区分 baseline 与本文；PowerPoint 渲染 7/7 页 0 视觉告警、0 重叠、0 越界 |
| **真实中文组会（化学/催化）** | `15_CO2-to-ethylene.pdf`（12 页 Nature Comms 多子图）+ 组会模板（12 min / 7–10 页） | `status: success`；7 页；**13/13 锚点通过，0 错误 0 警告**；自动裁切 `Fig. 1`（5 子图）/`Fig. 3`（7 子图）/`Fig. 4`（7 子图）完整无截断；PowerPoint 渲染 7/7 页 0 视觉告警 |
| **非 PDF 结构化论文** | `17_Ru-PCN-PEI.xml`（JATS XML） | `extract_status: ok`；提取 39 节、111 锚定块与 9 项图表注册条目 |
| **已有讲稿改版模式** | 以 7 页 Attention 讲稿作为 `starting_deck_pptx` 改版为 5 分钟短报告 | `adapt_mode: true`；保留 3 页、原位更新 1 页、新增 1 页、清理 3 页，完整写入 `change_log`，`status: success` |
| **异常边界与防造假测试** | (a) 密码加密 PDF；(b) 缺失专有字体 + 含样板页模板 | (a) 立即返回 `status: refused`（`encrypted_pdf_requires_password`），零编造；(b) `fc-list` 准确检出缺失字体并安全清理样板页，通过几何审计 |

### 同输入对照：朴素基线稿 vs Skill 闭环稿（以 `02_Attention.pdf` 同模板为例）

在同一论文与同一母版模板下，将包含典型基线缺陷（泛化标题、摘要整段照搬、引用不存在的 `Fig. 9`、将架构示意图 `Fig. 1` 标为实验性能图、篡改数值 `31.4 BLEU`、备注复读页面文字、页数低于下限）的基线稿与本 Skill 产出稿送入同一审计流水线对照：

| 核验维度 | 朴素基线稿（无约束/未审计） | 加载 `paper-to-academic-ppt` 闭环稿 |
|---|---|---|
| 页数约束（7–10 页） | 违规（3 页，触发 `slide_count_below_min`） | 合规（7 页，配速 575s ≈ 10 min） |
| 图表编号与类型真实性 | 检出幻觉 `Fig. 9` + `Fig. 1` 示意图误标实验图 | **0 幻觉编号，0 视觉类型错配** |
| 数值/单位与锚点追溯 | 检出无依据数值 `31.4` | **18/18 锚点与原文逐字一致** |
| 版面密度与防段落照搬 | 检出泛化标题（`Abstract`/`Method`）与整段照搬 | 全部为主张式标题，0 溢出风险，0 段落照搬 |
| 演讲备注非复读 | 触发高重合复读告警 | 全部含过渡/强调/前提/Q&A 四段结构，0 复读告警 |
| 最终状态与契约合规 | `partial`（4 错误 / 9 警告，契约未通过） | **`success`（0 错误，几何/渲染/契约全通过）** |
