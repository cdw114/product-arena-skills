---
name: academic-template-fit
description: 将论文、科研材料和已有幻灯片迁入指定 PPTX/POTX 模板，采用“一步全量探针提取 + 大模型亲撰高密度学术规格 + 8 类原生 OOXML 视觉组件引擎”架构；自动 300 DPI 无图注裁剪论文真图（支持矢量与位图）、字节级 SHA-256 继承目标母版/版式/主题、防白底贴图违和与防空洞门禁，交付可编辑 PPTX、PDF/PNG 预览与全字段合规 result.json。Use for academic slide template adaptation, cross-template migration, publication-grade visual deck layout, evidence mapping, and rendering verification.
---

# Academic Template Fit (v5)：探针喂情报 + 大模型定主张 + 顶会级视觉组件排版

你是学术汇报的主编与事实核查官。分工铁律：
- **脚本负责全部脏活累活**：`probe.py` 一步提取 PDF 分页文本、浓缩摘要 `paper_digest.md`、全部 300 DPI 无图注自裁剪论文真图（`assets/fig_XX.png`）、按物理 y 坐标 1-to-1 对齐的真表、目标模板色板/版式与起始稿原文；`deck.py` + `visual_components.py` 负责字节级母版继承、8 类顶会级原生组件排版、防空洞/零占位符门禁与契约打包；`verify.py` 负责独立核验。
- **你负责全部科学思考**：读懂真实论文与 `task.md`，亲自撰写高密度 `/app/work/deck_spec.json`（仅 `3–6 KB`，绝不触碰 16K 截断墙）。**严禁手工写 `fitz`/`PIL` 脚本反复裁图（`probe.py` 第 1 步已经全部裁好！），严禁花轮次通读 `deck.py`/`visual_components.py`/`verify.py` 源码（全部受支持 JSON 字段已在下文完整列出），严禁输出任何占位词或空洞两行字页面。**

---

## Step 1 — 一步全量探针（仅写 `/app/work/`，`/app/output/` 保持为空）

```bash
S=/skills/weekly-skill
mkdir -p /app/work /app/output
python3 -B "$S/probe.py" /input /app/work
```

立刻检查 `stdout` 摘要并阅读 `/app/work/paper_digest.md`（对涉及精确数值、误差、单位、实验条件的关键页，按页码核读 `/app/work/sources/pages.txt`）：
- 锁定 `case_id`、`output_contract` 必填键、`total_slide_count`、`duration_seconds`、目标语言、受众与必保术语；
- 查看 `probe.py` 已自动裁好的 **300 DPI 论文真图清单**（`fig_01`, `fig_02`, ... 及其尺寸、宽高比 `AR`、原文页码和图注）——**直接按短 ID 引用（如 `"id": "fig_02"`），切勿自己写脚本重复裁图浪费轮次！**
- 若存在 `starting-deck.pptx`，核对旧稿逐页内容并确认哪些旧页被迁移/重写（记录在每页 `from: [旧页码]` 和 `changes` 中；删页写入顶层 `omissions`；旧稿中仍有价值的清晰图件已自动导出至 `assets/start_sX_imgY.*`，可按需直接引用复用）。

---

## Step 2 — 亲撰高密度 `/app/work/deck_spec.json`（`3–6 KB`，零占位符）

基于真实论文证据编写 `/app/work/deck_spec.json`（`template` / `starting` / `case_id` 会由 `build` 自动从 `case_brief.json` 补全，无需手抄长路径）。

### 可选 8 种顶会级视觉版式组件（拒绝“白板挂两行字”，每页必须结构化）
1. **`cover`（封面）**：`kicker`（会议/期刊标签）+ `title` + `subtitle` + 可选 3 格 `kpis` 核心亮点指标条 + `meta`（作者/期刊/受众/时长）。
2. **`kpi_cards`（定量指标条 + 详情卡片）**：顶部 `kpis: [{"value": ">90%", "label": "...", "sub": "vs ..."}]` + 下方 2～3 张 `cards`。
3. **`two_col_cards` / `three_col_cards`（双栏/三栏对比卡）**：`cards: [{"tag": "可选标签", "title": "卡片标题", "highlight": true/false, "bullets": ["加粗导语：具体定量证据..."]}]`（冒号前短语自动加粗高亮）。
4. **`process_flow`（3～5 步水平机制流程图）**：`steps: [{"step": "01", "title": "...", "bullets": ["..."]}]` + 可选下方 `cards` 补充分析。
5. **`figure_split`（单真图展板 + 结构化解读卡）**：`figures: [{"id": "fig_02", "caption": "Fig. 2 · ...", "source": "paper.pdf p.3"}]` + 2～3 张 `cards`（**引擎自动按宽高比排版**：宽图 `AR >= 2.35` 自动置顶全宽展示 + 下方并排解读卡；其余比例自动左右分栏，并对白底图自动加圆角白托盘防暗底违和！）。
6. **`two_figures`（双图等高并排 + 下方对比卡）**：`figures: [{"id": "fig_01", ...}, {"id": "fig_04", ...}]` + 可选下方 `cards`。
7. **`table_split`（学术三线表 + 最优行高亮 + 解读卡）**：`table: {"rows": [["体系", "电位", "KIE", "FE(CO)"]], "highlight_rows": [4], "caption": "Table 1 · 定量对比", "source": "paper.pdf p.4-5"}` + `cards`。
- **所有内容页底部自动生成统一 `takeaway_bar`**（展示本页 `claim`/`takeaway` + 右侧精炼 `sources` 角标）。

### 科学严谨与视觉去重 4 条金律（写 `deck_spec.json` 前必查，决定 80→88+ 分跃升）
1. **公式与核心对比必须用 Python 同时验【边界点 + 中间点】并逐字核对原文**：
   - 严禁把 `A → B` 的因果证据误配到 `B → C` 的数字上（封面指标卡每组 `前→后` 数值必须与下方机理因果严格对应）；
   - 凡需上页的论文主公式，先对照原文 PDF 逐字核对括号、乘幂与上下标，再用 Python 同时代入**端点（如 `n=1`）和中间点（如 `n=0.5`）**核验曲线形状与数值是否自洽（仅验 `n=1` 会漏掉把 `(1-n+nφ)` 错写成 `(1-n+nφ)^n` 的致命错误！），并放在卡片的独立 **`"formula"`** 字段中居中突出显示。
2. **严守按行绑定、证据口径与时态边界（杜绝“数字都在但张冠李戴 / 推论越界”）**：
   - **按行逐条绑定**：引用亚组森林图或数据表的每个指标时，必须将**（行标签、样本数、点估计、95% CI/SD）**从 `paper_digest.md` 的 1-to-1 对齐行或 `sources/pages.txt` 原文同步核对后写入页面、讲稿与 JSON，严禁把相邻行数字错位贴给另一亚组/类别；
   - **严禁偷换物理/统计口径**：不可把**单点吸光度读数更低**改写成**衰减速率更快**；不可把**单项显著事件**（如非 COVID 肺炎）夸大为**整类事件显著**；不可把汇报人归纳的**建议窗口**写成原文唯一证实区间；原文所述“仍在招募/尚未揭盲”必须注明**论文发表时点（如“截至 2023 年论文发表时”）**而非无日期的现在时；
   - **严禁抢跑与自相矛盾**：不在前面页拿后面才展示的实验下结论；不要把单材料/单电位/单测试年份结果夸大为“全面超越/全部体系/至今最优”，不要把训练步数混进推理耗时行，不要用 `100% − FE(主产物)` 冒充实测副产物；**表格中实际设置的 `highlight_rows` 行数必须与讲稿所述高亮行数严格一致**；
   - 表格中同时标记 `baseline_rows`（浅底基准行）和 `highlight_rows`（强调色最优行），并注明样本量 `n` 与误差口径（SD / SEM / 95% CI），不同效应量口径（如 rate ratio 与 risk ratio）需在表注或表头明确区分；
   - **封面绝不外露内部 `case_id` 或“模板适配汇报”字样**（保持纯正学术会议封面，`case_id` 只进 `result.json`）。
3. **杜绝“标题-卡片-底栏三处复述同一句话”**：
   - 主标题给“本页核心论断”，卡片给“分项定量机制/边界/对比证据”，底栏 `takeaway` 给“承上启下的综合判断与条件限定”，尾页不简单复读封面 KPI，优先使用 `layout_type: "stacked_rows"`（双区横向证据链卡片：左区标题锚点 + 右区定量证据，绝不留右半空白）。
4. **控制信息密度与来源简洁度**：每页卡片总数 ≤ 3 张、每卡 2～3 条短句、每条 ≤ 30 中文字；`sources` 优先写精炼页码与图表号（如 `"paper.pdf p.4 (Fig. 4, Eq. 1)"`），完整长书目写入 `notes`，确保右下角来源零截断、完整可读。

### 完整受支持 `deck_spec.json` 字段速查（无需查看脚本源码）
- **顶层键**：`language` (`"zh"`/`"en"`), `slides` (list), `omissions` (list, 删掉旧稿页时填), `missing_materials` (list), `cannot_determine` (list), `execution_failures` (list)。(`case_id`/`template`/`starting`/`count`/`seconds` 自动从 `case_brief.json` 补全。)
- **每页键**：`layout_type` (`cover|kpi_cards|two_col_cards|three_col_cards|stacked_rows|process_flow|figure_split|two_figures|table_split`), `kicker`, `title`, `subtitle` (封面), `meta` (封面), `kpis` (`[{"value","label","sub"}]`), `cards` (`[{"tag","title","formula":"可选独立公式","highlight":bool,"bullets":[...]}]`), `steps` (`[{"step","title","bullets":[...]}]`), `figures` (`[{"id":"fig_01","caption":"...","source":"..."}]`), `figure_side` (`"right"`/`"left"`), `table` (`{"rows":[[...]],"baseline_rows":[idx],"highlight_rows":[idx],"caption":"...","source":"..."}`), `claim` / `takeaway`, `sources` (list), `from` (list of ints), `changes`, `uncertainty`, `seconds`, `notes`。

### 最小规范示例（真实任务须全部替换为核实后的论文数据）
```json
{
  "language": "zh",
  "slides": [
    {
      "layout_type": "cover",
      "kicker": "Nature Communications · 学术论文汇报",
      "title": "主标题（精准概括核心机制与突破）",
      "subtitle": "副标题（研究对象、核心方法与关键发现）",
      "kpis": [
        {"value": ">90%", "label": "CO 法拉第效率", "sub": "CoPc-P4VP @ -1.1 V"},
        {"value": "KIE ≈ 2", "label": "动力学同位素效应", "sub": "揭示质子参与决速步"}
      ],
      "meta": ["作者与期刊年份", "受众：同行评审 · 时长：8 分钟"],
      "claim": "一句话总结全文核心科学贡献",
      "sources": ["paper.pdf p.1"],
      "from": [1],
      "changes": "迁移旧稿第1页至16:9浅色学术母版并补充定量指标卡",
      "uncertainty": "本页为全文总览，实验边界详见第7页",
      "seconds": 40,
      "notes": "各位评审老师好，今天汇报..."
    },
    {
      "layout_type": "figure_split",
      "kicker": "03 · 模型体系与配位微环境",
      "title": "轴向吡啶配位与 P4VP 二级配位层协同重塑活性位点",
      "figures": [{"id": "fig_02", "caption": "Fig. 2 · 四种 CoPc 模型体系及其配位与质子中继环境", "source": "paper.pdf p.3 (Fig. 2)"}],
      "cards": [
        {"title": "一级配位层调控", "bullets": ["轴向吡啶配位：提升 Co 中心电子云密度并促进 CO2 结合。"]},
        {"title": "二级与外配位层效应", "highlight": true, "bullets": ["质子中继通道：P4VP 吡啶基团调控质子传递并抑制竞争 HER。"]}
      ],
      "claim": "P4VP 兼具轴向电子调控与二级配位层质子中继双重功能",
      "sources": ["paper.pdf p.2-3 (Fig. 2)"],
      "from": [3],
      "changes": "替换旧稿模糊描述，嵌入论文 Fig. 2 高清原图并采用卡片化解读",
      "uncertainty": "图示配位环境为结合光谱与动力学数据提出的合理模型",
      "seconds": 65,
      "notes": "为了拆解聚合物包覆的真实作用..."
    }
  ],
  "missing_materials": [],
  "cannot_determine": []
}
```

---

## Step 3 — 构建（含硬门禁）→ 渲染导出 → 独立验收 → 交付 `/app/output`

```bash
R=/app/work/rev1
TMPL=$(python3 -B -c "import json; print((json.load(open('/app/work/case_brief.json')).get('target_template') or {}).get('path',''))")
python3 -B "$S/deck.py" build /app/work/deck_spec.json "$R" --case /input/case.json
python3 -B "$S/deck.py" finalize /input/case.json "$R" --render
python3 -B "$S/verify.py" /input/case.json "$R" --template "$TMPL"
```

- **门禁阻断处理**：若 `build` 返回退出码 `2`（检测到占位词、页数不符、缺少出处/讲稿、图路径错误或空洞页），按 JSON 报错列表立刻修订 `/app/work/deck_spec.json` 并用新目录 `/app/work/rev2` 重建。
- **先交付验证通过的 `rev1`，再做可选精修（防超时/防用光轮次空手而归）**：一旦 `verify.py` 对 `$R` 返回 `"status": "pass"`，**立刻执行下方 `cp -r "$R"/. /app/output/` 并复核 `/app/output`**，确保 8–12 轮内就已经稳稳交出高质量成品！之后若有余量且发现文字过挤或预览微瑕，再建 `/app/work/rev2` 精修并整体覆盖 `/app/output/`。
- **渲染与复查**：若容器有 `libreoffice`+`pdftoppm`，检查 `$R/render.json` 的字体替换/空白页告警并目视复核 `preview-*.png`（发现长标题断行、图小字挤或页脚截断时建 `/app/work/rev2` 精修并覆盖 `/app/output/`）；若无渲染器，`finalize` 会诚实记录 `renderer_unavailable` 而不伪造 PDF。
- **三分法披露**：显式区分 `missing_materials`（缺原始文件/数据）、`cannot_determine`（论文未测范围或机理解释边界）与 `execution_failures`（工具/渲染失败）。
- **最终交付命令**：
```bash
rm -rf /app/output/* && cp -r "$R"/. /app/output/
python3 -B "$S/verify.py" /input/case.json /app/output --template "$TMPL"
```
