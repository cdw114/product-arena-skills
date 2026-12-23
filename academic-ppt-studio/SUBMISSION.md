# Academic PPT Studio (`academic-ppt-studio` v4.0) — 作品说明

## 一、好任务（解决什么真实科研痛点）

科研人员在组会、开题、中期答辩与项目评审中，高频需要把论文或研究材料组织成结构清晰、数据可核验的学术 PPT，并在导师/评审意见下反复局部改稿。通用 AI Agent 在该场景中的失败高度集中：

1. **直接搬运论文段落或生成机械草稿**：页内文字塞满、标题空泛（如 `Introduction`/`Results`）、讲稿复读页面要点；
2. **数值失真与图表乱插**：凭印象取整、单位/正负号/误差口径错位、用占位框或凭空绘制曲线冒充实验图，或混淆示意图与定量图；
3. **改一页毁全稿**：局部修改时重写整份 PPTX 导致目标母版、主题、页脚和未改动页被破坏，多轮改稿后既说不清改了什么也无法无损回退；
4. **渲染与契约盲区**：缺少真实 PDF/PNG 预览与空白/越界检查，或在无 LibreOffice 容器内错误报错/伪造导出文件。

本 Skill 聚焦**学术页面生成、局部外科式编辑、图表三分类插入（原图裁切 / 数据重绘 / 原生三线表）与可回退版本迭代**，严格不越界承担文献综述、统计方法创新或 PPT 软件本身开发。

---

## 二、好作品（架构、工作流与核心能力）

采用 **“一呼全量探针 + 双主干执行 + 独立验收”** 的纯 Python 3.9+ 标准库 OOXML 核心架构（`pymupdf`/`Pillow`/`matplotlib`/`libreoffice` 为可选增强，缺失时诚实降级不崩溃）：

1. **Step 1 一呼全量探针（`scripts/studio_probe.py`）**：单次调用扫描输入目录（`case.json`、`material.json`、`*workorder*.json`、`task.md`、`target-template.pptx`、`starting-deck.pptx`、多 PDF/XML/LaTeX/DOCX/CSV），输出紧凑 `paper_digest.md` / `sources/pages.txt`、自动裁切去图注的 300 DPI 原图（带宽高比与 `[schematic]`/`[data]`/`[mixed]` 建议分类），并在存在 `starting-deck.pptx` 时自动归档 `rev000_baseline/` 与逐页结构清点。
2. **Track A — 出版级整稿生成与改版（`scripts/studio_deck.py` + `scripts/studio_visuals.py`）**：
   - 彻底弃用低质量机械草稿填充，由 Agent 阅读真实论文后直接编写紧凑 `deck_spec.json`（`3–10 KB`），调用 **9 种原生 OOXML 出版级布局**（`cover`、`kpi_cards`、`two_col_cards`、`three_col_cards`、`stacked_rows`、`process_flow`、`figure_split`、`two_figures`、`table_split`）；
   - 原生支持**图表三分类闸门**：`cite_original`（300 DPI 原图裁切，暗底自动加白托盘、宽图自动置顶）、`redraw_from_data`（基于原文精确数据的 300 DPI `matplotlib` 重绘，缺库自动降级为原生表）、`native_table`（WCAG AA ≥ 4.5:1 原生三线表）；
   - 保留目标模板 `slideMaster`/`slideLayout`/`theme` 字节级 SHA-256 一致，支持 `keep_existing_slide` 逐页保真迁移，内置非复读机 `notes_structured` 门禁，输出 `evidence_map.md/json`、`speaker_notes.md`、`versions.json`、`slide_diff.md/json` 与通用契约对齐的 `result.json`。
3. **Track B — 外科式局部改稿与无损回退（`scripts/studio_edit.py` + `scripts/deck_editor.py`）**：
   - 对 `starting-deck.pptx` 支持 `update_title`、`replace_body`、`replace_text`、`update_notes`、`replace_image`、`insert_image`、`insert_table`、`insert_chart`、`reorder_slides`、`delete_slides`、`insert_slide`；
   - 未改动页、母版、版式与主题逐字节原样复制，并通过 SHA-256 爆炸半径审计（`edit_report.json`）与 `locked_terms`/`locked_symbols` 锁定校验防误改；同步生成逐页 `slide_diff.md/json` 与 `versions.json`，支持 `rollback` 一键无损回退。
4. **独立验收（`scripts/studio_verify.py`）**：统一复查 `result.json` 契约、ECMA-376 XML 合法性、模板与未改动页 SHA-256 保真、讲稿完整性、零占位符以及三类异常（`missing_materials` / `cannot_determine` / `execution_failures`）诚实分桶。

---

## 三、好效果（本地可执行自检与公平对照验证）

- **零依赖三环境可执行自检（`scripts/selfcheck.py`）**：在完整科研 Python 环境（含 `pymupdf`/`matplotlib`/`Pillow`）与纯标准库隔离环境（`python -B -S`）下，实跑 Track A（9 布局生成 + `cite_original` + `redraw_from_data` 图表/优雅降级原生表 + `table_split` + 列表契约 + `studio_verify.py`）与 Track B（`starting-deck.pptx` 局部编辑 + 未改动页 `[1, 3, 4]` 与母版 100% SHA-256 字节一致 + 闭合嵌套契约 + 无损 `rollback` 哈希还原），全部 `11/11` 检查点通过。
- **独立双盲本地对照验证（同模型、同输入、同预算下“裸模型基线 vs 加载本 Skill”）**：
  - **场景 1（4:3 旧稿向 16:9 模板迁移 + 8 页论文扩充）**：裸模型基线耗尽步数 `0` 文件交付；加载本 Skill 交付 8 页完整稿（4 张原图 + 1 原生表 + 8/8 讲稿 + `25/25` 母版/版式/主题字节保真 + 原文数值/图表号核查 `0` 误报）。
  - **场景 2（暗色 16:9 模板从零生成 7 页科研汇报）**：裸模型基线耗尽步数 `0` 文件交付；加载本 Skill 仅 `12` 次工具调用、`63.8 s` 完成交付（`25/25` 暗底母版保真 + 独立验收全绿 + 原文数值核查 `0` 误报）。
  - **场景 3（局部外科改稿 + 空讲稿未改动页 + 严格闭合嵌套 `output_schema`）**：裸模型基线未交付合规 `result.json` 且闭合嵌套契约失败；加载本 Skill 完成精准修错（`8.99% → 7.89%`）、保持全部锁词与未改动页 `[1, 3, 4]` 及母版 100% SHA-256 字节一致，并完整输出 `slide_diff.md/json`、`versions.json` 与闭合契约合规的 `result.json`。
- **原文数值与引用核查回归验证**：在 6 页暗底真实论文成品上 `fact_check` 为 `0` 误报；人为注入小数抄错（`7.89% → 7.98%`）、无据 `p` 值（`p=0.0042`）与无据图号（`Fig. 9`）后精准命中全部 3 处且对未改动页 `0` 误报。
- **相比旧版草稿流程的结构性改进**：取消机械草稿骨架拼装导致的模板化套话，整合为一呼探针 + 双主干直达闭环，兼顾出版级多布局整稿生成与字节级局部改稿/无损回退。
- **已知边界**：容器未安装 LibreOffice（`soffice`）时无法导出 PDF/PNG 预览，此时诚实记录在 `cannot_determine` 中而不伪造文件；纯文本执行环境下无法做图像像素语义复核，需人工或具备视觉能力环境复查渲染图。
