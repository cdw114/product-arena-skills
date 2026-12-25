---
name: academic-template-fit
description: 将学术论文、科研材料或已有幻灯片迁入指定 PPTX/POTX 模板（缺模板自动启用洁净内置 16:9 学术母版），支持 300 DPI 自动无图注切图、字节级 SHA-256 继承母版/版式/主题、跨模板原生可编辑图表与内嵌表格保真、9 类原生 OOXML 学术组件排版、Linux LibreOffice 渲染核验与严格契约交付。Use for academic slide template adaptation, cross-template migration, evidence-grounded layout, and rendering verification.
---

# Academic Template Fit (v6.2)

将论文、数据与旧稿高质量迁入目标 `.pptx`/`.potx` 模板，保持母版/版式/主题字节级 SHA-256 一致，一步交付可编辑 PPTX、证据映射、PDF/PNG 预览与严格合规 `result.json`。

### 执行纪律（目标 ≤ 15 次工具调用）
1. **4 步闭环**：`Call 1` 跑 `probe.py` → `Calls 2–4` 读 `paper_digest.md`（无 PDF 读 `source_digest.md`）并批量核对 `pages.txt` 关键数值/公式/限制 → `Call 5` 一次性写入 `/app/work/deck_spec.json`（`3–8 KB`）→ `Call 6` 串联执行 `build && finalize --render --deliver && verify.py`。
2. **严禁空转**：严禁 `cat`/`grep`/`sed` 翻读 `$S/*.py`、`references/*.md` 或手工解压 `.pptx`（`probe.py` 已输出 `AUTO-CONTRACT` 自动填充键清单与全部可用图件 ID）；严禁手写 `fitz`/`PIL` 脚本重裁图；`verify.py` 返回 `"status": "pass"` 即**立刻收工**（严禁在 `pass` 后追加冗余脚本抽查；仅在门禁报错或预览存在明显硬伤时至多做 1 次 `rev2` 修订）。

---

## Step 1 — 一步全量探针（含损坏/加密源诚实拒答）

```bash
S=/skills/weekly-skill
mkdir -p /app/work /app/output
python3 -B "$S/probe.py" /input /app/work --out /app/output
```

- **诚实拒答（退出码 `2`）**：若主源加密、截断损坏或无可读内容，`probe.py` 已按契约 `status_enum` 自动写齐脱敏拒答包，**严禁伪造任何幻灯片**；直接运行 `python3 -B "$S/verify.py" /input/case.json /app/output` 返回 `pass` 即收工。
- **正常提取（退出码 `0`）**：核读 `paper_digest.md` / `source_digest.md` 与 `pages.txt`，锁定 `case_id`、页数、时长、语言、受众、必保术语、`ERRATA_ALERTS`、`AUTO-CONTRACT` 提示（若有自定义必填键则准备 `rev1/contract_values.json`，若有额外 `expected_files` 则一并落盘）及可用图件 ID（`fig_01`、`doc_001:fig_01`、`start_s2_img1`）。

---

## Step 2 — 编写紧凑 `/app/work/deck_spec.json`（`3–8 KB`，零占位符）

`template` / `starting` / `case_id` / `count` / `seconds` 由 `build` 自动从 `case_brief.json` 补全。

### 9 类原生 OOXML 视觉布局（同时声明 `figures` + `table` + `cards` 自动三区混排，零静默丢弃）
| `layout_type` | 用途 | 核心字段 |
|---|---|---|
| `cover` | 学术封面（禁露 `case_id`） | `kicker`, `title`, `subtitle`, 可选 `kpis` (2–3), `meta` |
| `kpi_cards` | 顶部指标条 + 解读卡 | `kpis: [{"value","label","sub"}]` + `cards` (2–3) |
| `two_col_cards` / `three_col_cards` | 双栏/三栏方法、对照或边界卡 | `cards: [{"tag","title","formula","highlight","bullets"}]` |
| `stacked_rows` | 横向证据链/结论条带 | `cards` (2–3 条横向带，含 `tag`, `title`, `bullets`) |
| `process_flow` | 3–5 步横向矢量流程图 | `steps: [{"step":"01","title","bullets"}]` + 可选 `cards` |
| `figure_split` | 单真图 + 解读卡（`AR≥2.35` 自动置顶） | `figures: [{"id":"fig_01","visual_type","caption","source"}]` + `cards` |
| `two_figures` | 2–3 张真图等高并排 + 卡/表 | `figures` (2–3) + 可选 `cards` / `table` |
| `table_split` | 原生三线表（WCAG ≥4.5:1，保真 `0`/`0.0`）+ 卡 | `table: {"headers":[...],"rows":[[...]],"baseline_rows":[0],"highlight_rows":[2],"caption","source"}` + `cards` |

### 适配与科学核查要点
1. **旧稿保留与溯源**：
   - 跨模板保留旧稿原生可编辑图表（`charts>0`）、内嵌 `.xlsx` 或矢量组：设 `"adapt_existing_slide": N`（自动无损迁入 OPC 部件、按源/目标明暗及图表墨色自适应对比度、写出 `comparison.json`；可选 `"content_mode": "edit"` + `title`/`bullets`、`"replacements": [{"old","new"}]`、`"chart_backdrop": "auto"|"light"|"dark"|"none"`）；其余重排页用 `from: [旧页码]` 溯源，删减旧页记入顶层 `omissions`。**纯论文无 `starting-deck` 时省略 `from`。**
   - 原位改编（`template == starting`）：未改动旧页可设 `"keep_existing_slide": N`（`from: [N]`）。
2. **数值、公式与图表严谨性**：主公式用 Python 双点验算后放入卡片 `"formula"`；表格按行绑定样本量/估计值/误差并标齐 `baseline_rows` 与 `highlight_rows`；引用真实文件+页码+图表号（如 `"paper.pdf p.4 (Fig. 4)"`），按实标注 `visual_type`（`schematic_or_diagram` / `experimental_or_quantitative_plot` / `mixed_multi_panel`，禁把示意图当实验曲线）。
3. **标题分层、非复读讲稿与诚实三分法**：标题写可证伪科学论断（默认拦截 `Introduction`/`Results` 等空泛标题），每页 ≤3 卡、每卡 2–3 短句；优先用 `notes_structured`（`transition`/`emphasis`/`caveats`/`qa_backup`）避免讲稿复读（重叠 `≤82%`），`seconds` 总和匹配目标时长；顶层严格区分 `missing_materials`（缺源/缺外部模板）、`cannot_determine`（未测实验边界、无 `soffice` 或纯文本无读图工具）、`execution_failures`（**仅填真实未解构建/数据错误，严禁填入无 LibreOffice 或无读图工具！**）。

### 受支持字段速查
- **顶层键**：`deck_title`, `language` (`"zh"|"en"|"bilingual"`), `audience`, `slides`, `omissions`, `missing_materials`, `cannot_determine`, `execution_failures`；可选开关 `allow_generic_titles`, `allow_verbatim_notes`。
- **每页键**：`layout_type`, `narrative_stage`, `attribution` (`this_work|baseline|prior_work|mixed`), `kicker`, `title`, `subtitle`, `meta`, `kpis`, `cards`, `steps`, `figures`, `figure_side` (`"right"|"left"`), `table`, `claim`/`takeaway`, `sources`, `from` (仅存在 `starting-deck` 时填), `adapt_existing_slide` (+ 可选 `content_mode`, `replacements`, `chart_backdrop`), `keep_existing_slide`, `changes`, `uncertainty`, `seconds`, `notes` 或 `notes_structured`；可选开关 `respect_template_title_box: true`, `preserve_raw_text: true`, `allow_generic_titles: true`, `allow_verbatim_notes: true`。
- **非标契约逃生舱**：存在未自动映射的自定义必填键时写入 `/app/work/rev1/contract_values.json`，`finalize` 自动并入并遵守 `additionalProperties: false`。

```json
{
  "language": "zh",
  "slides": [
    {
      "layout_type": "cover",
      "kicker": "Academic Presentation",
      "title": "主标题：精准概括核心机制与定量突破",
      "subtitle": "研究对象、核心方法与关键边界",
      "kpis": [{"value": "99.4%", "label": "核心指标", "sub": "25 °C (Table 1)"}],
      "meta": ["作者与期刊年份", "受众：同行评审 · 时长：4 分钟"],
      "claim": "一句话概括全文核心科学贡献",
      "sources": ["paper.pdf p.1"],
      "seconds": 40,
      "notes_structured": {
        "transition": "各位评审老师好，本次汇报聚焦该体系的核心机理与定量证据链。",
        "emphasis": "先锁定标准工况下的主指标突破，随后按机理与对照展开。",
        "caveats": "极端工况与未测区间将在尾页单独界定。",
        "qa_backup": "重复次数与表征细节见 Methods。"
      }
    },
    {
      "adapt_existing_slide": 2,
      "sources": ["starting-deck.pptx slide 2", "study_data.md"],
      "notes": "跨模板无损保留旧稿第 2 页原生可编辑图表与嵌入数据表，自动匹配目标母版明暗对比度与动态页码。",
      "seconds": 60
    }
  ],
  "missing_materials": [],
  "cannot_determine": []
}
```

---

## Step 3 — 一键构建 → 渲染交付 → 独立验收（`pass` 即停）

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

- 若 `build` 退出码为 `2`，按终端 JSON 提示直接改 `deck_spec.json` 并换 `/app/work/rev2` 重跑；`verify.py` 输出 `"status": "pass"`（含 `"next_action": "STOP_AND_DELIVER"`）后立即结束汇报。

## 参考文档
- 模板适配细则：[references/template_adaptation_rules.md](references/template_adaptation_rules.md)
- 页级自检与排障：[references/page_level_rubric_and_pitfalls.md](references/page_level_rubric_and_pitfalls.md)
- 最小可运行示例：[examples/minimal_example/README.md](examples/minimal_example/README.md)
