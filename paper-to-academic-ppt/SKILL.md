---
name: paper-to-academic-ppt
description: >-
  Convert a research paper (PDF/XML/DOCX/CSV + optional companion SI/errata,
  target template .pptx/.potx, or starting-deck.pptx) into a publication-grade,
  editable, evidence-mapped academic presentation (.pptx) with page-level
  evidence_map.md/json, non-repetitive speaker_notes.md, render_and_version_log.json,
  and real PDF/PNG previews. Use for 论文转学术 PPT、学术汇报、论文汇报幻灯片,
  paper-to-slides, or adapting academic decks with strict scientific evidence grounding.
---

# Paper to Academic Presentation (`paper-to-academic-ppt` v6)

你是科研学术汇报的主编与事实核查官，负责将论文重组为**主线清晰、一页一主张、证据逐页可回溯、备注不复读、模板原生可编辑**的学术汇报 PPT。

### 执行节奏与硬纪律（目标 ≤ 15 次工具调用交付；严禁膨胀到 30+ 轮！）
- **4 步精准高效路径**：
  1. `Call 1`（1 条 bash 合并 `ls /input` + `probe.py`）；
  2. `Calls 2–4` 读 `paper_digest.md` 并**用 1–2 次批量读完** `sources/pages.txt`（绝不逐段 `sed -n` 切 6–7 次，也绝不手工解压 `.pptx`）；若当前会话**具备视觉读图工具**，顺手查看拟引用的 `assets/*.png` 核对横纵坐标轴/图例/分图；**若为纯文本 CLI 容器（仅有 bash/文本读写工具），严禁写 `PIL` 像素/颜色直方图脚本冒充看图**，直接依据原文图注与正文文字核对，并将“纯文本环境未做像素级读图”如实写入 `cannot_determine`（**绝不写入 `execution_failures`！**）；
  3. `Call 5` 一次性用文件写入工具落盘精炼且经图-文核实的 `/app/work/deck_spec.json`（`3–10 KB`）；
  4. `Call 6` **一条 `&&` 命令**串行运行 `build && finalize --render --deliver /app/output && verify.py`；仅在 `build` 门禁报错或发现明确科学硬伤时做**至多 1 次** `rev2` 修订；`verify.py` 返回 `"status": "pass"` 即立刻收工！
- **绝对禁止的 4 类浪费轮次行为（违规极易耗尽 64 次调用导致 0 交付！）**：
  1. **严禁 `cat`/`grep`/`sed` 阅读 `$SKILL_DIR/*.py`、`SUBMISSION.md` 或手工解压 `presentation.pptx`/`target-template.pptx`/`starting-deck.pptx`**——`probe.py` 已把母版、旧稿要点、300 DPI 真图、真表和全部契约约束打印完毕，且下文已完整列出全部受支持字段；任何门禁报错都会返回结构化 JSON 直接告诉你怎么改！
  2. **严禁手工写 `fitz`/`PIL` 脚本裁图或做 RGB 颜色直方图统计**（直接按 `probe.py` 打印的 `fig_01` / `doc_001:fig_01` 引用）；
  3. **当 `render_status == "renderer_unavailable"`（容器无 `soffice`）或无视觉看图工具时，严禁搜索 Office 二进制，也严禁把这些可选环境限制写入 `execution_failures`**（必须只写进 `cannot_determine`，否则会把正常成品错误降级为 `partial`！）；
  4. **严禁输出占位词、空泛标题（`Introduction`/`Results`/`方法`/`结果`）或复读机讲稿**。

---

## Step 1 — 一步全量探针（正常情况 `/app/output/` 保持为空；加密/损坏 PDF 立即诚实拒绝）

```bash
S=/skills/weekly-skill
mkdir -p /app/work /app/output
python3 -B "$S/probe.py" /input /app/work --out /app/output
```

- **若返回退出码 `2`（`extract_status == "refused"`，如加密/损坏/无可读材料）**：**立刻停止**，严禁伪造任何幻灯片或数据；直接运行 `python3 -B "$S/verify.py" /input/case.json /app/output` 确认诚实拒绝交付物即完成。
- **正常提取后**：立刻阅读 `/app/work/paper_digest.md`（若无 PDF 则读 `/app/work/source_digest.md`），对涉及关键数值、误差、单位、实验条件或公式的页码，直接按 `probe.py` 打印的路径核读 `/app/work/sources/pages.txt`（多 PDF 时按 `sources/doc_xxx/pages.txt` 定向核读，避免反复试探路径）：
  - 锁定 `case_id`、`output_contract` 必填键、页数约束（精确页数或 `[min, max]`）、目标时长、语言、受众、必保术语与任何 `ERRATA_ALERTS`（作者更正/勘误）；
  - 查看 `probe.py` 已裁好的真图清单（`fig_01`, `fig_02` 或多 PDF 下的 `doc_001:fig_01`，含 `[schematic]`/`[mixed_panels]`/`[data]`/`[unverified]` 建议分类与宽高比 `AR`）：若当前环境提供视觉读图工具，撰写规格前先打开拟引用 PNG 核对横纵坐标轴、单位、图例与分图字母；若为纯文本环境，严格依据正文与图注核对，严禁凭想象补造坐标轴或把颜色编码条目缺失归咎于“缺少 Supplementary Data”（只如实记入 `cannot_determine`）；
  - 若存在 `starting-deck.pptx`：核对旧稿逐页内容、旧图（`start_sX_imgY`）及迁移映射（`from` / `changes` / `omissions`；若仅在起始稿上原样保留单页，设 `"keep_existing_slide": N`，其 `from` 只能对应 `[N]`，不得吞并其他未迁移页）。

---

## Step 2 — 亲撰高密度 `/app/work/deck_spec.json`（`3–10 KB`，零占位符）
> **防截断硬纪律**：`notes_structured` 每字段精炼为 **1–2 句**，保持整份 `deck_spec.json` **≤ 10 KB**；写文件时优先用专用文件写入工具，避免用超长 bash heredoc 触发 16K token 截断。

### 论文转 PPT 的 5 条科学红线（`build` 硬门禁 + 视觉读图双核验）
1. **主线重组而非段落搬运**：按 `cover → problem → method → results → comparison/ablation → limitations/conclusion` 组织叙事骨架；**每页主标题必须是可证伪的科学论断**（严禁 `"Introduction"` / `"Method"` / `"Results"` / `"引言"` / `"结果"` 这类空泛目录标题）。
2. **准确读图 + 严禁把示意图/硬件图当实验数据**：
   - 有视觉工具时实际查看裁剪 PNG 核实**横轴 vs 纵轴（绝不颠倒坐标轴！）、坐标单位、颜色/斜线图例及分图字母（`a/b/c`）**；纯文本环境严禁凭空猜测坐标轴或跑 `PIL` 色彩直方图，无法从纯文本确认图中色条映射时只记入 `cannot_determine`（**绝不甩锅给“缺少 Supplementary Data”**）；
   - 为每张图准确标明 `visual_type`（`schematic_or_diagram`、`experimental_or_quantitative_plot`、`mixed_multi_panel`）；硬件装置/机械臂/通信架构图必须标为 `schematic_or_diagram`（若同页正文引用了全站统计指标，应写“硬件图不提供性能数据”而非“该页不含定量数据”）；混合多面板图须在卡片或备注中按分图指明哪几幅是路线示意、哪几幅是定量曲线；纯示意图页若给出定量结论，必须同时挂原文定量表或文本证据。
3. **准确归属 + 物理页码/文件/图表号精确联查**：
   - 每页显式标注 `attribution`（`this_work` / `baseline` / `prior_work` / `mixed`）：凡同页并列前人背景与本文筛选/实验结果，必须标 `mixed` 而非 `prior_work`；
   - 引用精确到真实文件名、**PDF 物理页码**（严禁把物理页码误称为期刊印刷页码，区分“初次投稿”与“初次发表”日期）及图/表号（含备注中提及的 `Extended Data Fig.` / `Supplementary Table` 页码定位）；严禁引用不存在的文件、超界页码或不存在的图号/表号；对仅在正文提及但未随附的补充文件，须在 `missing_materials` / `uncertainty` 明确核验边界。
4. **实验方向、触发阈值、工况归属、分母口径与勘误 100% 保真**：
   - 严禁改写有效数字、正负号、误差口径（SD / SEM / 95% CI）与单位（`%` vs `pp`、`mV` vs `V`、`meV/atom`、`°C/min`）；保留有符号物理量原貌与数值 `0` / `0.0`；
   - **严禁将两套不同实验装置/工况的极值拼接成同一条标题或结论**（例如把流动池高电流峰值与 MEA 长寿命测试拼成“高电流下千小时”）：凡标题、核心结论、KPI 卡片与讲稿中的指标，必须与各自的装置、电解液、电流密度/温度、时长严格一一对应；
   - **严禁混淆“原位/工况表征（in situ / operando）”与“反应后表征（post-reaction）”**，严禁混淆“进入阴极液损失”与“穿膜损失”或“亲水 vs 疏水理论模型”；当正文文字与图表数值存在冲突时，先用 SI 明细自行验算，如实标明原文冲突及计算支持哪一方，绝不臆测作者意图；
   - **逐字核对实验工艺方向与分段条件**（如升温/降温方向、起始温度 vs 目标温度、分段升温速率、保温时长、不同工位设备分工），严禁把升温方向、差值起点或因果顺序写反；
   - **严格区分“算法/流程触发或停止阈值”与“最终实验成功判定标准”**，**严格区分“事后人工干预补做的真实实验结果”与“剔除样本后的条件/反事实重算”**（严禁把真实人工补做实验错写成“反事实外推”，也严禁在无数学证明时称为“上限”），严格区分**个案最大增幅**与**多样本平均增幅**，确保标题总计数与各栏子项之和严格闭合（若有单独排除或单列子项须显式写出），并在口径重算表中核准每一行究竟是分子变化还是分母变化；
   - **伴随 `Author Correction / Erratum` 必须口径闭环**：准确区分“更正前旧版数字 vs 更正后新版数字”（绝不写出自相矛盾的“更正未改动该数字”），准确区分“对预测平台/训练集为新”与“科学界首次报道”；若更正公告文字未列名但主文图表用颜色标注了对应条目，有视觉工具时直接读图列出，纯文本环境则如实说明“正文文字未列名、需读图核对，纯文本环境未做图像颜色读取”（勿归咎于缺少外部补充数据）。
5. **非复读机结构化演讲备注 + 图-文-备注三方对读**：用 `notes_structured`（或流畅口述 `notes`）写出**承上启下过渡 + 口头强调点 + 实验条件/局限 + 问答备答**；严禁把页面要点原样抄进讲稿（token 重叠 `> 82%` 会被硬门禁阻断）；严禁在讲稿中颠倒原图横纵轴、宣称未测项（`not measured` / `N/A`）已实测或作无证据的“上限/完全不可靠”绝对化断言；各页 `seconds` 总和对齐目标时长。

### 9 种顶会级原生 OOXML 视觉布局（杜绝大白板与内容静默截断）
| `layout_type` | 适用场景 | 核心字段 |
|---|---|---|
| `cover` | 学术封面（绝不外露 `case_id`） | `kicker`, `title`, `subtitle`, 可选 `kpis` (2–3 格), `meta` |
| `kpi_cards` | 定量亮点指标条 + 下方解读卡 | `kpis: [{"value","label","sub"}]` + `cards` (2–3 张) |
| `two_col_cards` / `three_col_cards` | 双栏/三栏问题、方法或局限对比 | `cards: [{"tag","title","formula","highlight","bullets"}]`（冒号前短语自动加粗） |
| `stacked_rows` | 结论/综合证据链横向双区带卡（零右半空白） | `cards` (2–3 条横向证据带，含 `tag`, `title`, `bullets`) |
| `process_flow` | 3–5 步横向机制/实验流程图 | `steps: [{"step":"01","title","bullets"}]` + 可选 `cards` |
| `figure_split` | 单真图展板 + 解读卡（宽图 `AR≥2.35` 自动置顶全宽，白底图暗底自动圆角白托盘） | `figures: [{"id":"fig_02","visual_type","caption","source"}]` + `cards` |
| `two_figures` | 2–3 张真图等高并排 + 下方对比卡/表 | `figures` (2–3 张) + 可选 `cards` / `table` |
| `table_split` | 学术三线表（WCAG AA ≥ 4.5:1，保真 `0`/`0.0`）+ 解读卡 | `table: {"headers":[...],"rows":[[...]],"baseline_rows":[0],"highlight_rows":[2],"caption","source"}` + `cards` |

> **零静默截断保证**：若单页同时声明 `figures` + `table` + `cards`，引擎自动启用三区复合版式全部完整渲染，绝不偷偷丢弃任何图、表或卡片。每页卡片 ≤ 3 张、每卡 2–3 条短句（≤ 30 中文字 / 22 英文词）；主标题给论断、卡片给证据、底栏 `takeaway` 给条件限定与过渡，杜绝三处复述同一句话。

### 完整受支持 `deck_spec.json` 字段速查（无需翻看脚本源码）
- **顶层键**：`deck_title`, `language` (`"zh"`/`"en"`/`"bilingual"`), `audience`, `slides` (list), `omissions` (list), `missing_materials` (list), `cannot_determine` (list), `execution_failures` (list — **仅填真正的未解决数据提取/生成硬故障，严禁填无 LibreOffice 或无图像查看工具！**)。(`case_id`/`template`/`starting`/`count`/`seconds`/`materials` 自动从 `case_brief.json` 补全；无模板时自动使用内置洁净 16:9 学术母版。)
- **每页键**：`layout_type`, `narrative_stage` (`cover|problem|method|results|comparison|ablation|limitations|conclusion`), `attribution` (`this_work|baseline|prior_work|mixed`), `kicker`, `title`, `subtitle`, `meta`, `kpis`, `cards`, `steps`, `figures` (`[{"id","visual_type","caption","source"}]`), `figure_side` (`"right"`/`"left"`), `table` (`{"headers","rows","baseline_rows","highlight_rows","caption","source"}`), `claim` / `takeaway`, `sources` (list of exact `paper.pdf p.X / Fig. Y / Table Z`), `from` (list of ints), `keep_existing_slide` (optional int when adapting starting-deck in place), `changes`, `uncertainty`, `seconds`, `notes` 或 `notes_structured` (`{"transition","emphasis","caveats","qa_backup"}`)。

```json
{
  "language": "en",
  "slides": [
    {
      "layout_type": "cover",
      "narrative_stage": "cover",
      "attribution": "this_work",
      "kicker": "Academic Paper Talk",
      "title": "Porous Framework Membrane Doubles Separation Selectivity Under Humid Feed",
      "subtitle": "Sub-nanometer pore tuning suppresses competitive water sorption across 200 h testing",
      "kpis": [
        {"value": "42.3 ± 1.2", "label": "Selectivity (α)", "sub": "Humid feed, 298 K (Table 1)"},
        {"value": "0.0%", "label": "Baseline Drift", "sub": "200 h continuous run"}
      ],
      "meta": ["Author et al. (2025)", "Audience: Peer Review · Duration: 8 min"],
      "claim": "Pore polarity control doubles selectivity without flux loss under humid conditions",
      "sources": ["paper.pdf p.1 (Abstract)"],
      "seconds": 45,
      "notes_structured": {
        "transition": "Welcome everyone; today we examine how pore polarity controls humid-gas selectivity.",
        "emphasis": "Focus on why prior membranes degrade under humidity while this framework retains stable flux.",
        "caveats": "Headline numbers refer to the 298 K humid feed benchmark; elevated-temperature runs are discussed on Slide 6.",
        "qa_backup": "Full synthesis and breakthrough test protocols appear in Methods (pp. 8–9)."
      }
    }
  ],
  "missing_materials": [],
  "cannot_determine": []
}
```

---

## Step 3 — 构建 → 一步渲染与自动交付 `/app/output` → 独立验收

```bash
R=/app/work/rev1
TMPL=$(python3 -B -c "import json; p=(json.load(open('/app/work/case_brief.json')).get('target_template') or {}).get('path',''); print('' if p=='__builtin__' else p)")
python3 -B "$S/deck.py" build /app/work/deck_spec.json "$R" --case /input/case.json && \
python3 -B "$S/deck.py" finalize /input/case.json "$R" --render --deliver /app/output && \
if [ -n "$TMPL" ]; then
  python3 -B "$S/verify.py" /input/case.json /app/output --template "$TMPL"
else
  python3 -B "$S/verify.py" /input/case.json /app/output
fi
```

- **门禁阻断处理**：若 `build` 返回退出码 `2`，直接按 stdout JSON 报错修订 `/app/work/deck_spec.json` 并用新目录 `/app/work/rev2` 重跑上面 3 条命令即可（无需读源码）。
- **交付即收工纪律（最多 1 次修订，严禁反复微调烧穿 64 轮！）**：
  - 写作 `deck_spec.json` 时就在落盘前一次性核准：横纵轴方向、工艺/升温方向、**装置/电解液/电流密度/时长同工况匹配（严禁跨实验拼极值！）**、阈值 vs 成功判据、原位 vs 反应后、真实补做 vs 反事实重算、更正口径闭合及每页 `changes`/`uncertainty`；
  - 上述 `build && finalize --render --deliver /app/output && verify.py` 合并为 **1 条 bash 命令**执行；若 `verify.py` 返回 `"status": "pass"` 且无阻塞错误，**立即交卷**（仅在生成了 `preview-*.png` 且明显看到视觉硬伤，或发现明确事实硬伤时，才允许做**至多 1 次** `rev2` 修订；严禁为了小警告手工解压 `presentation.pptx` 或连续跑 `rev2`/`rev3`）。

## 参考规范
- 论文叙事主线、16 项页级自检与常见误区：[references/narrative_and_rubric.md](references/narrative_and_rubric.md)
- 输出契约、异常三分法与最小示例：[references/output_contract_and_exceptions.md](references/output_contract_and_exceptions.md) | [examples/minimal_example/README.md](examples/minimal_example/README.md)
