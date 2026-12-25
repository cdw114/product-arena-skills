# 学术 PPT 模板与格式适配 · academic-template-fit 6.2

## 好任务

科研论文与旧版演示稿迁入目标 `.pptx`/`.potx` 模板时常见七类失效：（1）新建空白 PPT 仅模仿色号，破坏 `slideMasters`/`slideLayouts`/`theme` 字节级继承，或把旧稿原生可编辑图表退化为静态图；（2）16:9 模板残留 4:3 窄槽留白，盲目扩宽又撞上右侧 Logo，浅色旧稿迁暗底黑字撞色；（3）手写脚本裁 PDF 图耗尽轮次或混入多栏图注，精简容器缺 PyMuPDF 时裁图失效；（4）纯文字白板、表格对比度不足或 `0`/`0.0` 丢失；（5）`.potx` 4:3、非 PDF 多源（XML/DOCX/CSV）及嵌套 `additionalProperties: false` 契约报错；（6）Linux 无头 LibreOffice 锁死或开源替代字体增宽溢出；（7）损坏 PDF 强行造页。本作品以正交基础算子实现**母版字节级真继承 + 跨模板原生图表保真 + 9 类 OOXML 组件排版 + 纯 Linux 容器渲染验真**。

## 好作品

采用 **3 步闭环**（`probe.py` 一步探针 → 模型亲撰紧凑 `deck_spec.json` → `deck.py build && finalize --render --deliver && verify.py`），纯 UTF-8 LF 文本包（13 文件，零二进制、零密钥）：

- **`probe.py`（一步探针 + 拒答快路径 + Poppler 降级切图）**：校验 `input_dir` 存在性，解析 `case.json`/`task.md`/`material.json`/`*workorder*.json` 并输出 `AUTO-CONTRACT`（区分自动填充键、`contract_values.json` 自定义键与额外必交文件）；探测 Linux 工具链与 Fontconfig 字体；300 DPI 自动无图注切图（缺 PyMuPDF 自动回退 `pdftohtml -xml` + `pdftoppm`），多 PDF 按 `doc_001` 隔离，同步支持 `.docx`/JATS `.xml`/`.csv`/旧稿内嵌图；遇加密或截断损坏主 PDF 时通过 `resolve_refusal_status` 自动适配任意契约拒答枚举，零造页脱敏输出（退出码 `2`）。
- **`visual_components.py`（9 类原生 OOXML 学术组件引擎）**：覆盖 `cover`、`kpi_cards`、`two_col_cards`、`three_col_cards`、`stacked_rows`、`process_flow`、`figure_split`、`two_figures`、`table_split` 及图+表+卡三区复合排版（WCAG AA ≥ `4.5:1`，保真 `0`/`0.0`/`False`）；自动检测母版/版式右侧非占位符障碍物（`right_obstacle_x`）防撞 Logo，全页写入真 `<a:fld type="slidenum">` 与 `<a:noAutofit/>`；按 Linux 开源字体（`Carlito`/`Liberation Sans`/`DejaVu Sans` + `Noto Sans CJK SC`）施加字宽安全系数，支持原生上下标及 `preserve_raw_text` 开关。
- **`deck.py`（跨模板原生图表保真 + 无头 Linux 渲染 + 严格契约汇总）**：支持原位 `keep_existing_slide` 与跨模板 `adapt_existing_slide`（碰撞安全迁入原生图表与 `.xlsx`、追踪 SHA-256 并生成 `comparison.json`，按源/目标明暗与图表墨色做四象限托盘适配且零改图表字节，支持 `chart_backdrop` 显式覆盖），缺外部模板自动启用内置 16:9 学术母版；前置门禁拦截占位词与幻觉图表/页码（支持 `allow_generic_titles`/`allow_verbatim_notes` 开关）；隔离 `HOME`/`XDG_*` + `SAL_USE_VCLPLUGIN=svp` 调无头 LibreOffice 导出并执行 `pdffonts`、`pdftohtml` 与空白页核验；`finalize` 严守 `additionalProperties: false`、自定义交付路径与三分法披露。
- **`verify.py`（独立零信赖核验器）**：逐部件核验母版/版式/主题与迁入原生图表/`.xlsx` 的 SHA-256、`<a:fld type="slidenum">`、零 AutoFit、零占位符、严格契约及拒答一致性，通过后输出 `STOP_AND_DELIVER`。

## 好效果

本地真实 Linux 环境（Ubuntu 24.04 / Python 3.12 / LibreOffice 24.2.7 / Poppler 24.02 / `Carlito` + `Noto Sans CJK SC`，同题 64 轮 / 480s 预算）可复现验证结果（未虚构线上分数）：

| 实弹 / 对抗场景 | 独立检查点 | 退出状态 · 轮次 · 耗时 | 关键实证 |
|---|---:|---|---|
| 1. 真论文 PDF + 4:3 旧稿跨模板 16:9 迁移（8 页） | **15/15 (100%)** | `completed` · 17 calls · 114.6s | `25/25` 母版 SHA-256 一致；300 DPI 无图注原图自动切净 |
| 2. `.potx` 4:3 非 PDF 多源（XML/CSV/旧稿图，5 页） | **16/16 (100%)** | `completed` · 28 calls · 96.4s | `.potx→.pptx`；4:3 表格无挤列；旧稿内嵌图无损复用 |
| 3. 嵌套 `additionalProperties:false` + 子目录与额外文件（7 页） | **16/16 (100%)** | `completed` · 35 calls · 152.6s | `deliverables/slides.pptx` + `talk_outline.md` 零多键合规 |
| 4. `#0F172A` 暗底 16:9 + 4:3 原生图表/`.xlsx` 迁移（4 页） | **16/16 (100%)** | `completed` · 21 calls · 90.0s | 图表与 `.xlsx` SHA-256 100% 不变；暗底反色与托盘清晰 |
| 5. 截断损坏 PDF + `cannot_deliver` 枚举诚实拒答 | **8/8 (100%)** | `completed` · 10 calls · 9.6s | 0 伪造 PPTX；零宿主机路径泄露；一次验收通过 |
| **5 题合计（对比同题裸模型基线）** | **71/71 (100%)**（基线 `21/61`） | **5/5 完成**（基线 `1/5`）· **均 22.2 calls / 92.6s**（基线 `47.6 / 187.2s`） | 检查点、完成率、调用轮次与耗时全面优于基线 |
| **26 项自动化回归与防误伤边界测试** | **26/26 PASS** | 本地自动化复跑（含无 `fitz` Poppler 切图实测） | 右侧 Logo 避让、四象限图表托盘、未知拒答枚举全绿 |
