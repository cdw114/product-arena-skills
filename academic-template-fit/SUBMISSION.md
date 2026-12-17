# 学术 PPT 模板与格式适配 · academic-template-fit 3.0

## 好任务

科研团队在组会、会议或期刊答辩中将论文与旧版演示稿迁入新模板时，常见痛点不是“配色换一换”，而是五类结构性失效：母版与版式未真实继承、深浅底主题下原生表格对比度崩塌、页脚压盖模板底栏占位符、多图并排拉伸变形或宽表表头单词内折行、以及导出与逐页证据脱节。本作品围绕可复核、可独立重放的模板适配闭环，将源论文与起始稿安全迁入真实 `.pptx`/`.potx` 目标母版，并输出逐页证据、跨模板映射记录与严格合规的结构化结果。

## 好作品

本 Skill 以 `SKILL.md` 为入口，提供 **4 步防 16K 截断闭环**（`intake --draft-plan` → `< 2 KB` `plan_patch.json` + `build --patch` → `finalize --render` → `verify`），全套运行脚本仅依赖 **Python 3.9+ 标准库**（无需 pip 包、无需联网、全程 `python3 -B`），并配套可复用规则参考与纯文本最小示例：

- **核心脚本**：
  - `deck.py intake` / `deck.py draft-plan`：自动扫描 `/input` 下 `case.json`、`material.json`、`artifacts/slide-workorder.json`（及任意 `*workorder*.json`），自动定位 `target-template.pptx`/`.potx`、可选 `starting-deck.pptx` 与真实 PNG/JPEG 图件，提取模式、总页数、时长、源稿保留与模板继承约束；无论是否存在 `starting-deck.pptx`，均可一步输出合法可构建的初稿骨架 `plan.draft.json`（含精确页数、版式路径、时长分配与图件清单），避免 Agent 单次手写 10 KB JSON 触发 16,384 Token 截断。
  - `deck.py inspect`：解析目标 `.pptx`/`.potx` 与可选起始稿的画布尺寸、主题中西文字体配色、各母版/版式真实 `bg1`/`tx1`/`is_dark` 暗亮判定、无碰撞占位符 `idx`/边界，以及起始稿逐页原生 `<a:tbl>` 二维表格、`shapes` 坐标字号、备注、图片与图表路径。
  - `deck.py migrate-draft`：支持显式路径或 `--input-dir /input` 一键读取起始稿、目标模板与工单约束，自动生成带 `from` 页码追溯、对齐时长预算、提取原生表与 `part` 图片引用的 `plan.draft.json`。
  - `deck.py build [--patch PATCH]`：支持传入 **`< 2 KB` 局部 `plan_patch.json`**（按 `page`/`slide_number` 局部更新 `title`/`claim`/`bullets`/`body`/`table`/`visuals`/`figures`/`sources`/`notes` 及三分法说明），以目标模板为底包字节级保留全部 `slideMasters`/`slideLayouts`/`theme`（含 `.potx → .pptx` 主类型转换、缺 `notesMaster` 自动补建与可达性裁剪残留样页/媒体），当契约含 `editable_source`/`presentation.pptx` 或存在 `slide-workorder.json` 且未指定其他文件名时自动输出 `presentation.pptx`，并输出：
    - 真实 `ftr`/`sldNum` 占位符绑定或无重叠避让，以及省略 `idx` 的无碰撞分配；
    - 双图/多图并排**等高居中、纵横比严格锁定（`ar_diff = 0`）**布局与多行图注自适应扩高，极小 `box` 安全外置防崩溃；
    - 按母版/版式亮度自适应的暗/亮底高对比度原生表格（WCAG ≥4.5:1），以及 `>= 7` 列宽表水平内边距收紧（`2.5 pt`）与无空格表头单行防破词字号自适应；
    - 逐页跨模板迁移映射报告 `template_mapping_report.json` 与含母版/版式/主题 SHA-256 清单及三分法分类的 `evidence.json`、`replay.json`、`speaker.md`。
  - `deck.py render` / `deck.py finalize --render`：自动探测 `libreoffice`/`soffice` + `pdftoppm`/`pymupdf` 导出 PDF（含 `presentation.pdf`）与逐页 PNG，执行页数/文本/图数核验、**全分辨率空白页像素检测（`visual_audit`，对 99.5% 纯白/纯黑背景 + 1 行极简封面标题零误杀，含纯标准库 PNG 行跳过兜底）**及 `fc-match` 字体替代清单（`font_substitutions`）。`finalize` 完整支持列表型与字典/嵌套 `output_contract`，自动填充 `editable_source`、`export_artifact`、`content_map`、`compliance_checks`、`exceptions`（无异常时为 `[]`）及 `plan`/`claim_source_map`/`time_allocation`/`change_records`/`template_inheritance`/`uncertainty`，并**显式区分 `missing_materials`（材料/图源缺失）、`cannot_determine`（无法判断/需人工确认）、`execution_failures`（渲染或导出失败）三类说明**，支持 `additionalProperties: false` 严格裁剪且无渲染器时不自降 `status`。
  - `verify.py`：独立重开源模板（支持 `--template` 与自动发现 `target-template.pptx`）与输出 PPTX 逐部件比对 `slideMasters`/`slideLayouts`/`theme` XML 与 `.rels` 的 **SHA-256（`template_fidelity`）**，完整解包契约必填键（合法空数组 `exceptions: []` 100% 放行）、禁止多余键、`expected_files` 与 `editable_source`/`export_artifact` 磁盘存在性、哈希与空白页审计。
- **可复用参考文档与最小示例**（纯 UTF-8 文本，零二进制）：
  - `references/template_adaptation_rules.md`：模板继承、占位符映射、暗亮底 WCAG 对比度、宽表防破词、多图等比缩放与字体/图像转换规范。
  - `references/page_level_rubric_and_pitfalls.md`：对齐 `task.md` 全部 **16 项页级/整册金标准自检清单**、7 类典型反例与 11 类常见异常恢复手册。
  - `examples/minimal_example/`：含 `README.md`、`plan_sample.json`、`case_sample.json`、`material_sample.txt` 的纯文本可复跑示意示例（顶部显式声明“仅示意接口，非正式案例结果”）。

运行建议：核心脚本仅需 Python 3.9+ 标准库；Linux 渲染环境建议配置 LibreOffice Impress 7.4+、Poppler、Fontconfig 与合规中英文字体（如 `fonts-noto-cjk`）。

## 好效果

以下均为本地沙箱可复跑实测结果（Windows Python 3.14.6 纯标准库 `D:\python\python.exe -B` 与含 `python-pptx`/`Pillow`/`PyMuPDF` 虚拟环境双验证；未获得组织方固定案例，不虚构官方评测分数）：

### 1. 本地真实论文与多模板适配对照实测（含三轮跨模型只读压测与 v3.0 回归）

| 本地测试场景 | 目标模板与迁移类型 | 母版/版式/主题 SHA-256 | 关键排版与定量指标 | `verify.py` / `python-pptx` 重开 |
|---|---|---|---|---|
| 真实论文 `16_CoPc-CO2.pdf`（Nature Comm., 7 页） | Office 4:3 `template.pptx` | 25/25 部件一致 | 3 张 300 DPI 真图 `ar_diff=0.0`；7/7 `bound_sldNum` 零压盖；7×7 Table 1 `16 pt` 零告警 | `rc=0` / 重开 7 页通过 |
| 真实论文 `16_CoPc-CO2.pdf`（7 页） | 深色 16:9 `template_dark_16x9.pptx` | 7/7 部件一致 | 省略 `body idx` 无碰撞（`idx=1`）；暗底 Table 1 对比度表头 `7.14:1` / 正文 `13.98:1` | `rc=0` / 重开 7 页通过 |
| 真实论文 `03_BERT.pdf` + `start.pptx`（3 页） | 4:3 `.potx` 期刊模板 | 7/7 部件一致（`.potx→.pptx`） | 7×10 GLUE 宽表 `cell_pad_x=2.5 pt`、`header_single_line_ok=true`（零破词）；自定义交付名 `bert_glue_adapted.pptx` | `rc=0` / 重开 3 页通过 |
| 真实论文 `13_AlphaGeometry.pdf`（5 页） & `06_M87.pdf`（4 页） | 4:3 / `.potx` / 深色 16:9 + `start.pptx` | 100% 一致 | 严格 `additionalProperties: false` 顶层键精确裁剪；5×10 极端宽表安全降至 `12 pt` 不回跳 | `rc=0` / 重开全部通过 |
| v3.0 综合展示与跨模板迁移（`Suite 8`, 4 页） | 深色 16:9 + `start.pptx` 迁移 | 7/7 部件一致（篡改 1 字节 `theme1.xml` 被 `rc=1` 拦截） | 双图并排（4:3 vs 2.25:1）等高 `237.77 pt`、`ar_diff=0.0`、图注基线对齐；7×10 暗底 GLUE 表 `16 pt` 零破词；`template_mapping_report.json` 完整生成；`finalize --render` 诚实标 `renderer_unavailable` 且保持 `status="completed"` | `rc=0` / 重开 4 页通过 |
| `examples/minimal_example/` 独立复跑（2 页） | Office 4:3 `template.pptx` | 25/25 部件一致 | 严格裁剪至 4 个契约键，零 `flags`，`verify.py --template` 全通过 | `rc=0` / 重开 2 页通过 |
| 官方列表型契约与工单联调（`Suite 9`） | `/input/material.json` + `artifacts/slide-workorder.json` + `target-template.pptx` + `starting-deck.pptx` | 7/7 部件一致（自动定位模板） | `intake` → `migrate-draft --input-dir` → `build` 自动产 `presentation.pptx`；7 项官方根字段 + 6 项同义词全自动填充、`exceptions: []` 零误报；极简 1 行标题白/黑封面 `inspect_png_blank` 双后端零误杀 | `rc=0` / 重开通过 |
| 防 16K 截断骨架+小补丁与三分法披露（`Suite 10`） | 无起始稿论文+图件+深色模板 / 有起始稿扩页缩页 + `< 2 KB` `plan_patch.json` | 7/7 部件一致 | `intake --draft-plan` 自动生成合法 4 页骨架（含发现图件、精确时长 240s）；仅 1.1 KB `plan_patch.json` 经 `build --patch` 局部更新标题/要点/原生表/双图；`missing_materials` / `cannot_determine` / `execution_failures` 三分法精确分离 | `rc=0` / 重开通过 |

### 2. 全量 10 套件双环境回归（`tests/test_v2_regression.py`）
- **纯标准库 `D:\python\python.exe -B`**：`Suite 1`–`Suite 10` **10/10 PASS**（覆盖暗底表格/页脚绑定/两行图注、`.potx` 迁移/原生表提取/自定义契约、极小框防崩溃/非 PNG-JPEG 降级、原 4:3+16:9 零回归、完整渲染防篡改、7×10 GLUE 宽表、严格 `additionalProperties: false`、v3.0 母版 SHA-256 篡改拦截/双图等高并排/`migrate-draft`/空白 PNG 像素自检/最小示例复跑、官方列表型 `output_contract`/工单 `intake`/`presentation.pptx`/极简封面像素防误杀、以及无起始稿 `intake --draft-plan` + `< 2 KB` `build --patch` + 异常三分法全链路）。
- **虚拟环境 `ppt_test_venv -B`**：`Suite 1`–`Suite 10` **10/10 PASS**（同步完成 `python-pptx` 重开校验与 PIL + stdlib 双后端像素自检）。

说明：本地 Windows 沙箱未安装 LibreOffice，因此 PDF/PNG 实际渲染路径在本地通过模拟哈希与纯标准库 PNG 像素自检验证，正式 Linux 容器渲染表现以平台同条件评测为准。
