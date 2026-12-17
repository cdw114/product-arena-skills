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

### 关键流程与调用方式（3 步极速防截断闭环）

```sh
# 1. 解析真实论文（含 SI/作者勘误、material.json、slide-workorder.json）、自动裁切原图与解析母版，
#    并自动生成带实图路径与 pX:bY 锚点的结构初稿 work/deck_plan.draft.json
python3 -B "$SKILL_DIR/scripts/run.py" prepare --case /input/case.json --work /app/work --out /app/output

# 2. 按需精读目录/图表，编写仅 30–50 行（< 2 KB）的 /app/work/plan_patch.json 精修每页主张与要点
#    （严禁重写 22 KB 全量 JSON，规避 DeepSeek 16,384 输出+推理 Token 截断，且无损继承实图路径/表格/锚点）
python3 -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --overview
python3 -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --visuals
# 可选单独合并预览、重拟初稿或精确重裁：
python3 -B "$SKILL_DIR/scripts/run.py" patch-plan --work /app/work --patch /app/work/plan_patch.json
python3 -B "$SKILL_DIR/scripts/run.py" crop --work /app/work --page 3 --bbox 0.05,0.08,0.95,0.52 --name fig1_clean.png

# 3. 一键应用小补丁、全维审计、构建可编辑 presentation.pptx、导出 presentation.pdf + PNG 预览与契约终检
python3 -B "$SKILL_DIR/scripts/run.py" build --work /app/work --out /app/output --patch /app/work/plan_patch.json
python3 -B "$SKILL_DIR/scripts/run.py" check --out /app/output --case /input/case.json
```

### 核心技术创新点

- **防 16K 截断小补丁精修 + 带图带锚点自动草拟引擎（`plan_drafter.py` + `patch-plan` / `build --patch`）**：`prepare` 自动结合论文结构、实裁图注册表、提取表格与 `material.json`/`slide-workorder.json` 约束生成 `deck_plan.draft.json`（标记 `_auto_draft_unrefined: true` 防偷懒直交）；Agent 只需编写 **< 2 KB（30–50 行）** 的 `plan_patch.json` 精修各页主张标题、要点与讲解提示，经 `build --patch` 无损继承已绑定的 `figures[].image_path`、提取表、`evidence[]`（`pX:bY` + 原文摘录）与时长分配，将单次输出 Token 压降 **~90%**，彻底消除 16,384-token 截断风险。
- **官方 Wenyon 契约全兼容与三分法异常显式披露（`contract_utils.py` + `run.py`）**：完整支持列表型/字典型/嵌套 JSON Schema `output_contract`（自动投影 `editable_source`/`export_artifact`/`content_map`/`compliance_checks`/`exceptions` 等全部官方根字段，合法空数组 `exceptions: []` 100% 判通过，支持 `additionalProperties: false` 严格裁剪），并在 `result.json` 与 `evidence_map.md` 中严格按官方三分法显式区分 `missing_materials`（材料缺失）、`cannot_determine`（无法判断/疑点）与 `execution_failures`（运行失败）。

- **多后端论文索引与视觉类型防混淆注册表（`paper_extract.py` + `run.py`）**：支持 PDF（PyMuPDF / pdfplumber + PyMuPDF 词距 booktabs 表回退 / pypdf / pdftotext / Tesseract OCR 降级）、JATS XML（含嵌套 `<list-item>`/`<disp-quote>` 协议步骤与结构化 `<table>` 全量提取）、Markdown、LaTeX 与纯文本；支持配套补充材料（SI）与作者勘误（Author Correction）多文档联合索引（`doc2:p{page}:b{block}` 锚点并主动抛出勘误告警）；结合 PDF 书签 TOC（自动剔除图注书签）与顶刊合并标题拆分提供干净章节索引；自动过滤期刊页眉细线与异栏正文干扰以实现多子图/单双栏精准裁切。
- **母版/版式原生 `.pptx` 构建与已有讲稿改版引擎（`template_inspect.py` + `deck_builder.py`）**：直接读取并继承模板的 SlideMaster、SlideLayouts、主题色、固定品牌元素与页脚；以占位符对象身份（`ph._element`）取代易碰撞的整数 `idx` 跟踪并在重复 `idx` 版式上显式锁定几何坐标 `<a:xfrm>`，规避深色/异构模板双 `idx=0` 占位符重叠与残留空框；按母版背景亮度自动适配深色模板原生表格/图注/结论条高对比配色；支持 `create_from_template` 与 `adapt_starting_deck`（按页 `keep_existing` / `update_existing` / `create_new`）。
- **七维确定性事实与讲稿审计器（`evidence_audit.py`）**：逐页校验 (1) 锚点（含多文档 `doc2:`）与原文逐字摘录匹配、(2) 区分主文与 Supplementary/Extended Data 图表范围引用（如 `Supplementary Figs. 16-17`）的零幻觉图表编号核验、(3) 示意图冒充实验数据拦截、(4) 数值与单位一致性核查（支持 Lancet 中圆点小数 `1·59` 与有符号降幅 `-87.7%` 规范化）、(5) `this_work` vs `prior_work`/`baseline` 归属核验、(6) 泛化标题/长段落照搬与页数边界检测、(7) 演讲备注非复读与总时长配速核验。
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
| **非 PDF 结构化论文** | `17_Ru-PCN-PEI.xml`（STAR Protocols JATS XML） | `extract_status: ok`；提取 39 节、**219 锚定块**（含嵌套步骤列表）、4 张结构化表格（`26×3` / `4×3` / `6×3` / `9×3`）与 9 项无冲突图表注册条目 |
| **已有讲稿改版模式** | 以 7 页 Attention 讲稿作为 `starting_deck_pptx` 改版为 5 分钟短报告 | `adapt_mode: true`；保留 3 页、原位更新 1 页、新增 1 页、清理 3 页，完整写入 `change_log`，`status: success` |
| **异常边界与防造假测试** | (a) 密码加密 PDF（含无第三方库字节 `/Encrypt` 启发式识别）；(b) 缺失专有字体 + 含样板页模板；(c) 纯标准库无 `python-pptx` 精简环境 | (a) 返回 `status: refused`（`encrypted_pdf_requires_password`）且 `next_step` 禁止运行 `build`；(b) `fc-list` 准确检出缺失字体并安全清理样板页；(c) `build` 不崩溃，完整落盘 6 项旁路文件并诚实标注 `status: partial` |

### 精简标准库环境（Windows Python 3.14.6）专项回归加固记录

针对跨模型只读盲测暴露的极端降级与对抗逃逸场景完成专项修复，并在纯标准库沙箱完成回归复验：

| 回归验证项 | 测试条件与注入陷阱 | 修复后实测结果 |
|---|---|---|
| **无 `python-pptx` 优雅降级（P0）** | 扁平 `case.json` + Markdown 混合单位（`85 °C`, `94.2 ± 0.4 %`, `15.7 pp`, `-12.5 mV`, `250 μm`）+ 自定义契约字段 `custom_summary_tag` | `build` 退出码 `0` 无崩溃，`pptx_build_status: pptx_lib_unavailable`，全部 6 项旁路交付物与 `custom_summary_tag` 完整落盘，诚实输出 `status: partial`，`evidence_audit` 0 误报 |
| **无 PDF 库加密识别与拒绝引导（P1）** | 含 `/Encrypt` 字节标记的 PDF + 无 `fitz`/`pypdf`/`pdftotext` | 字节启发式准确返回 `refusal_reason: encrypted_pdf_requires_password`，`next_step` 明确要求保留 `refused` 检查点且勿执行 `build` |
| **空 `visual_registry` 与 `ref_id` 幻影引用拦截（P1）** | Markdown 论文（`visual_registry=[]`）注入正文 `Fig. 88`、中文 `见图 77` 及 `evidence[].ref_id` `Fig. 99` | 3 处幻影图号全部作为阻断 `error` 拦截（同时允许正文实际出现的 `Fig. 1` 通过） |
| **边界感知双向单位冲突阻断（P1）** | 注入 `-12.5 V`（原文 `-12.5 mV`）、`15.7 %`（原文 `15.7 pp`）、`250 nm`（原文 `250 μm`） | 3 处量级/单位篡改全部作为阻断 `error` 拦截，正例含 `±` 误差棒与特殊单位 0 误报 |
| **阈值对齐与重度缺陷门禁收紧（P2）** | 注入单栏 6 条 bullet、未落地数值 `99.9%`、94% 备注复读、泛化标题、42 词长句、时长偏差 | 14/14 项检出器全部命中：单栏 `> 5` 触发告警；未落地数值与 `> 80%` 重度复读升级为阻断 `error` |

### 多篇公开真论文（6 篇跨学科 + 配套材料 + 异构深色模板）双环境回归加固记录

针对双轨真论文压测暴露的真实 PDF/XML/模板缺陷完成系统修复，并在完整科学依赖环境（PyMuPDF/pdfplumber/python-pptx）与纯标准库（Python 3.14.6）双环境完成端到端回归与逐张裁切图人工目检：

| 回归验证项 | 真实公开测试样本 | 修复后实测结果 |
|---|---|---|
| **异构深色模板双 `idx=0` 占位符防碰撞与暗底适配（P1-1）** | `15_CO2-to-ethylene.pdf` + `template_dark_16x9.pptx` / `dark_16x9_verified.pptx` | `geometry_passed: true`、`geometry_issues: []`、空占位符残留 `0`；深色表格/图注/结论条自动切换高对比亮字暗底配色 |
| **Nature 跨栏与单栏多子图精准裁切（P1-2）** | `12_Willow.pdf`（Fig. 1/2/3）与 `15_CO2-to-ethylene.pdf`（Fig. 1/3/5） | 过滤页眉细线与异栏正文后目检 6/6 张完整无截断：`Willow Fig. 1` 全幅 4 面板（`1507×594`）、`Fig. 2` 严格左栏 5 面板（`767×728`）、`Fig. 3` 严格右栏全高 4 面板（`753×882`）；`CO2 Fig. 1/3/5` 顶边零 `Article/DOI` 侵入 |
| **配套 SI 与作者勘误多文档联合索引（P1-3）** | `15_CO2-to-ethylene_补充材料.pdf`（83 页）与 `12_Willow_作者勘误.pdf` | 联合索引 678 块 SI 与 13 块勘误（`doc2:p1:b*`）；自动识别 `author_correction` 并输出勘误告警；`evidence_audit` 支持 `doc2:` 锚点逐字核验（`4/4` 通过） |
| **JATS XML 嵌套步骤列表与结构化表提取（P1-4）** | `17_Ru-PCN-PEI.xml` | 4/4 张表全部结构化解析（`26×3`、`4×3`、`6×3`、`9×3`），块数提升至 219，零 `undfig`/`undtbl` 原始 ID，零重名 `Table 1`，零 inline 题注粘连 |
| **PDF 书签 TOC 启用与顶刊章节去噪（P1-5）** | `07_Planck.pdf`（67 页）、`09_AlphaFold3.pdf`（70 页）、`12_Willow.pdf`、`15_CO2-to-ethylene.pdf` | `Planck`（52 节）、`AlphaFold 3`（8 节）、`Willow`（8 节）均走干净 TOC（剔除图注书签，0 噪音/公式伪章节）；`CO2` 拆出 14 节（含 `Results`/`Discussion`/`Methods`）；`Planck` 对超出 24 张裁切上限的 31 项显式发出 `skipped_limit` 告警 |
| **Supplementary 范围引用、Lancet 小数与有符号降幅审计（P1-6/7）** | `15_CO2-to-ethylene.pdf`（`Supplementary Figs. 16-17`、`(-87.7%)`）与 `08_RECOVERY.pdf`（`1·59`） | 均零误报（0 errors、0 warnings），同时保留纯标准库 14/14 项对抗注入拦截零回归 |
| **三线表 booktabs 多列提取（P2）** | `02_Attention.pdf`（Table 1–4） | PyMuPDF 词距解析回退成功提取 4/4 张多列表（`6×4`、`13×5`、`26×13`、`13×3`，全部 `low_confidence_single_col: false`） |
| **插图路径别名解析与缺图硬阻断（R3 P1+）** | `06_M87.pdf`（53 页 22 MB）+ `template.pptx`（含 `asset_path`/`src`/缺省路径自动回查 + 3 组负对照） | 正例 3/3 张黑洞实测图真实嵌入（`1.27 MB`，`build`/`check` 全 `RC=0`、`success`）；3 组负对照（坏显式路径、图版式空 `figures[]`、未裁切 `skipped_limit` 引用）全部触发 `build` 硬阻断（`RC=1`、`status: partial`） |
| **同页堆叠双图上界隔离与仓储封面标题修复（R3 P1/P2）** | `06_M87.pdf` p.1/p.7/p.11/p.19 + `13_AlphaGeometry.pdf` p.2 | 同页兄妹图注硬上界使 `M87 p.7` `Fig. 1`（`y=0.063..0.503`）与 `Fig. 2`（`y=0.585..0.790`）彻底分离，ApJL 顶页眉零侵入（目检 6/6 张完整）；仓储封面页准确提取真论文标题而非作者行 |
| **中英数量级等价校验（R3 P2）** | 英文 `10 million` / `100 million` / `1.5 billion` ↔ 中文 `1000 万` / `1 亿` / `15 亿` | 纯标准库与完整环境均零误报，且错误夸大（如 `5000 万`）依然作为 `Ungrounded numeric value` 硬拦截 |
| **零编辑 `draft-plan` 一键成稿（方案 A 升级）** | `06_M87.pdf`（53 页 4:3 中文）、`13_AlphaGeometry.pdf` + 80 页 SI（深色 16:9 双语）、`02_Attention.pdf`（深色双 `idx=0` 含原生表）、`05_AdS-CFT.pdf`（零插图）、`17_Ru-PCN-PEI.xml`（纯标准库） | 5/5 篇跨学科论文 `prepare -> deck_plan.draft.json` **零手动修改直接 `build -> check` 全通过**：M87 7 页嵌 4 图（`13/13` 锚点、`853 KB`）、AlphaGeometry 深色 7 页嵌 4 图（`13/13` 锚点、`822 KB`）、Attention 深色 7 页嵌 3 图 + 1 原生表（`14/14` 锚点、0 警告）、AdS-CFT 6 页（`11/11` 锚点、0 警告）、XML 纯标准库 6 页含 1 表（`11/11` 锚点、0 警告） |
| **超长巨型 PDF 压力实测（本地只读验证）** | `11_MACE.pdf`（153 页 84 MB，62 节 / 3993 块 / 91 图表） | 17–26 s 内稳定完成索引与前 24 张自动裁切（`Fig. 1`/`Fig. 2` 完整无截断），对超出上限的 67 项显式披露 `skipped_limit` 与按需重裁命令，无 OOM/超时 |
| **防 16K 截断小补丁精修 + 官方 Wenyon 契约与三分法异常（双环境）** | `13_AlphaGeometry.pdf` + `dark_16x9_verified.pptx` + Wenyon 列表契约 / `additionalProperties: false` 严格三分法契约；纯标准库 `17_Ru-PCN-PEI.xml` 字典键补丁 | `1,828 B` `plan_patch.json` 较 `18,710 B` 初稿压缩 **90.2%**，`patch-plan` / `build --patch` / `check` 全 `RC=0`、`status: success`，无损继承 4/4 张实图、全部 `pX:bY` 锚点与配速且清除未精修标志；纯标准库 `783 B` 补丁保留全部提取表并将模板缺失/CIF 疑点/无 `python-pptx` 分别归入 `missing_materials` / `cannot_determine` / `execution_failures`；负对照（缺失补丁 / 坏图路径）均硬阻断 `RC=1` |

### 跨学科真实论文能力对照：基础流程 vs 加载 `paper-to-academic-ppt` 闭环（本地公开论文实测）

> 注：以下对照全部基于本地公开论文与真实 Office 模板实测结果，用于量化 Skill 在效率、嵌图保真、模板继承与证据可追溯性上的工程增益，非平台隐藏评测分数。

| 评估维度 | 常规基础脚本 / 无 Skill 流程 | 加载 `paper-to-academic-ppt`（含 `draft-plan` 与七维审计） |
|---|---|---|
| **冷启动到首版可交付 `.pptx`** | 需手读全文 + 手动裁图 + 从零编写数百行大纲，易超轮次或漏配图表 | 1 条 `prepare` 自动完成索引、裁图、母版解析并产出可直建 `deck_plan.draft.json`，3 步即可闭环交付 |
| **真实嵌图可靠性（`06_M87` 53 页）** | 路径字段别名或漏填易静默丢图、产出半页空白稿仍返回成功 | 兼容 6 种路径别名 + `ref_id` 自动回查，缺图/坏路径/图版式空图硬阻断 `RC=1`，实测 4/4 张图真实嵌入 |
| **复杂多子图与同页双图裁切（`M87`/`Willow`/`CO2`/`MACE`）** | 易切入期刊页眉、跨栏正文或吞并同页上方图注 | 动态页眉避让 + 兄妹图注硬上界 + 矢量坐标轴字形保护，逐张目检 100% 独立完整 |
| **深色/异构母版与多文档勘误（`AlphaGeometry`/`Willow`）** | 易因双 `idx=0` 占位符重叠、暗底暗字或忽略配套作者勘误而失分 | 对象身份追踪 + 坐标锁定 + 深色表高对比自适应 + `doc2:` 配套 SI/勘误联合索引与告警 |
| **软硬分级与像素级导出巡检** | 非致命告警易自伤降级 `status`，或无渲染器时伪造预览 | 硬错误阻断 `RC=1`，非致命告警与 `renderer_unavailable` 诚实记录绝不自伤 `status`；有 `soffice` 时自动做空白/低对比/边缘裁切像素巡检 |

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
