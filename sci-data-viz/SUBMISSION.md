# `sci-data-viz` 提交说明（科研数据可视化 · challenge-9562cc8d）

## 一、好任务：解决什么真实科研痛点，为什么值得做

科研数据可视化并不是“用代码画出一张能看的图”，而是一条贯穿 **原始数据表 / SQLite 数据库 → 口径核查与显式清洗 → 统计假设检验 → 图型选型与视觉编码 → 标注图注 → 发表级导出 → 独立数据一致性复核** 的严格科研证据链。链条上任意一环失守，图面看似“美观”，却可能隐蔽地篡改科研结论。

在真实科研工作和现有基础 Agent 绘图中，高频失效模式高度集中：
1. **盲信标签与静默修改数据**：未先读实际文件或 SQLite 表结构，或静默丢弃重复行、缺失值与混合类型单元格，导致样本量 $N$ 和统计量无法复算。
2. **图型与数据结构错配**：用“柱状图 + 误差棒（Dynamite Plot）”掩盖连续变量的偏态、双峰和离群点；用饼图比较无序多分类；把时间序列画成并列柱或跨越缺失时间段静默连线；在 $n > 500$ 的散点图上严重重叠遮挡密度分布。
3. **统计假设与误差棒口径缺失**：不检验正态性与方差齐性就直接做参数检验；不做多重比较校正；误差棒不标明是 SD、SEM、95% CI 还是 IQR；不报告各组样本量 $n$。
4. **视觉无障碍与发表级导出失效**：使用 `tab10` 红绿组合或 `jet`/彩虹色标，在灰度打印和红绿色盲读者眼中完全混叠；导出的 PNG 低于 300 DPI、缺失矢量 PDF/SVG、PDF 含 Type 3 位图字体、中文列名退化为豆腐块（`□□□`）或出现标签截断与文字重叠。
5. **结果不可核验**：缺少从原始文件到图上每个统计元素的独立对账依据和可复跑代码，他人无法复现。

本题旨在将上述高频科研绘图链路沉淀为一个**可被 Agent 稳定调用、全链路可复核、具备独立验证闭环**的最小可用 Skill，使产出图件无需二次修补即可直接进入论文投稿或正式科研报告。

---

## 二、好作品：Skill 架构、关键流程、输入输出与适用边界

本作品构建了名为 **`sci-data-viz`** 的纯文本 UTF-8 Skill 工具包（共 29 个文本文件、含 `GITHUB_URL.txt`、零二进制/零软链接/零凭据），`SKILL.md` 精炼至约 118 行（~8.5 KB）以大幅降低模型冷启动与每轮推理开销，在保留 **6 步原子脚本完全可独立调用** 的基础上，提供 **1 条一键端到端总管命令（`scripts/run_viz_pipeline.py`）+ `< 1.2 KB` 局部深度合并补丁（`--spec-patch`）**，避免定制改图时重写整份大 JSON 触发 16,384 输出+推理 Token 截断：

### 核心工作流与模块分工

| 步骤 | 执行脚本 | 核心职责与创新机制 |
|---|---|---|
| **一键总管（推荐）** | `scripts/run_viz_pipeline.py` | **单命令端到端多面板总控 + 16K 安全 `--spec-patch` 精修**：给定 `--input-dir /input --out /app/output --work /app/work`（及可选 `< 1.2 KB` `--spec-patch` / `--extra-fields-json`），自动串通全部 6 步（含 `task.md`/`material.json`/`artifacts/*` 工单解析、辅助 SQLite 只读核验、多面板复合图 A/B/C/D 自动编排与 `height_mm` 一次自适应回流重试、早存断点、**异地目录可独立运行的 `reproduce_figure.py`** + `plot_*.py` 与原子落盘 `result.json`）。 |
| Step 1 | `scripts/inspect_case.py` | **先读真实文件再分析（含递归工单发现）**：递归扫描 `/input/case.json`、`task.md`、`material.json`、`artifacts/*` 工单及全部子目录 CSV/TSV/JSON/JSONL/SQLite/多 Sheet Excel 文件；计算 SHA-256；以只读模式（`mode=ro`）读取 SQLite `sqlite_master`、`PRAGMA table_info` 与真实行数；自动识别单位、编码（UTF-8/BOM/GB18030）、缺失/哨兵值、精确重复行、IQR/MAD 离群点、混合类型单元格、时间采样间断、`output_contract`（列表型/字典型/`additionalProperties: false`）与宿主 CJK 字体。 |
| Step 2 | `scripts/recommend_viz.py` | **证据驱动的图型选型与反模式否决引擎**：基于 `references/chart_decision_matrix.json`、`references/journal_specs.json`（Nature/Science/Cell/IEEE/ACS/Report 精确毫米栏宽与字号下限）及 `references/palettes.json`，自动按 $|\rho_{\text{Spearman}}|$ / ANOVA $\eta^2$ 精选主变量构建 2–4 面板复合图，输出通道映射、**明确否决的反模式及数据学理由**、色盲/灰度安全配色与声明式 `figure_spec.json`；显式指定的 `--hue`（含 >7 类）适配保留而非静默丢弃。 |
| Step 3 | `scripts/analyze_and_query.py` + `scripts/stats_engine.py` | **非静默清洗、只读 SQL 执行与假设驱动统计**：只允许 `SELECT`/`WITH`/`PRAGMA` 查询并完整记录 SQL 与报错；不静默删行，输出原始 vs 去重敏感性对比与 `summary_stats.json`；先做 Shapiro-Wilk/Jarque-Bera 正态性与 Brown-Forsythe Levene 方差齐性检验，再自动匹配参数/非参数检验（Welch t / Mann-Whitney U / ANOVA / Kruskal-Wallis）、Holm-Bonferroni 多重校正、效应量（Cohen's d / Cliff's $\delta$ / $\eta^2$ / $\epsilon^2$）、OLS + Pearson/Spearman 非线性差值预警（$|\rho - r| > 0.12$）、相关矩阵、标准化 PCA 与 Mann-Kendall 趋势检验。 |
| Step 4 | `scripts/render_figure.py` + `scripts/pub_style.py` + `scripts/caption_builder.py` + `scripts/stdlib_svg.py` | **发表级多面板渲染、局部 `--spec-patch` 合并与异地可复跑脚本**：支持 9 类科研图型（`group_comparison`、`scatter_regression` 含 $n>500$ 且兼容对数轴的 `cividis` 六边形密度、`distribution`/ECDF、`correlation_heatmap` 零中心发散色标、`pca_biplot` 含载荷标签防碰撞排斥算法、`profile_standardized` 轴外图例防遮挡、`time_series` 缺失间隙自动断线、`ranked_dot`/`bar_zero`/`lollipop` 强制零基线与 Top-K 折叠、`residual_diagnostic`）。同步输出 ≥300 DPI PNG、TrueType 嵌入 PDF（`fonttype=42`）、可编辑 SVG、元素级审计清单 `*_manifest.json`、中英双语独立图注 `*_caption.md` 与**不依赖当前工作目录**的确定性独立复现脚本 `plot_*.py` / `reproduce_figure.py`（`seed=42`）。无 Matplotlib 时优雅降级至纯标准库 `stdlib_svg.py` 并在 `uncertainty` 如实披露。 |
| Step 5 | `scripts/verify_figure.py` + `scripts/color_audit.py` | **“外松内严”独立闭环验证门禁**：严格区分**硬阻断项（`blocking=true`）**与**软警告项（`warn`）**，每条非通过项均附可执行 `fix_hint`。(1) **图-数一致性独立复算**（重读原盘 CSV/SQLite + SHA-256 + 逐项复算，误差超 `1e-4` 硬阻断）；(2) **物理/空白画布与矢量导出核查**（PNG `IHDR`/`pHYs` DPI、毫米幅宽、空白/崩溃画布检测 `blank_canvas_detected`、PDF 零 `/Type3` 字体）；(3) **色盲与灰度量化审计**（CIEDE2000 + Machado 2009 + WCAG 灰度 $\Delta L^*$ 与 2×2 诊断对照图）；(4) **字形与排版门禁**（`FT2Font` 拦截 PUA `\uE000` 或大面积缺字硬阻断；安全字体回退与轻微排版/冗余通道提示记 `warn` 不自毁）；(5) 核验独立图注与 `plot_*.py` AST 语法。 |
| Step 6 | `scripts/build_result.py` | **全契约装配、异常三分法与防自伤状态收敛**：完整映射官方列表型/字典型 `output_contract` 根字段（含 `editable_source`/`export_artifact`/`content_map`/`compliance_checks`/`exceptions`/`primary_result`/`change_records`/`plan`），对未知领域定制键基于真实计算自动语义合成并打印 `auto_synthesized_custom_keys` 提醒，支持 `additionalProperties: false` 严格裁剪与合法空列表 `[]`；显式区分输出 **`missing_materials`（材料缺失）、`cannot_determine`（无法判断/单位缺失/小样本等）与 `execution_failures`（运行失败）**；绝不因非致命软告警自伤降级 `status`。 |
| 复用生态 | `references/`（6 份）+ `examples/`（4 份） | 提供可直接复用的科研绘图 16 项评分自查表与反模式失败案例库（`references/rubric_16_and_antipatterns.md`）、`--spec-patch` 与 CLI 速查（`references/cli_and_spec_reference.md`）、期刊规范 JSON、CVD 配色库及明确标明“仅示意示例、非正式案例”的最小端到端示例。 |

### 适用边界与不适用情况

- **适用场景**：固定科研表格（CSV/TSV/JSON/JSONL/Excel）与 SQLite 数据库的清洗审计、探索/推断统计可视化、单栏/双栏期刊投稿级图件生成与复核。
- **不适用场景**：实验方案设计、新统计理论发明、整篇论文正文撰写与艺术化图像后期修图；对地图专题制图、系统发育树或三维分子构象等特殊图型，支持通过 `SKILL.md` 中的自定义 Matplotlib 逃生口复用 `pub_style.py` / `color_audit.py` / `verify_figure.py`。

---

## 三、好效果：本地双环境实测与基线对照验证

> **诚实声明**：以下数据全部来自我们在本地构造的 **公开数据形态合成验证集（Concrete 1030 / Iris 150 / Wine 178 + SQLite + 5 项全链路场景）** 与 **边界/防伪负对照单元测试**，仅用于验证 Skill 工程完备性与相对常规绘图脚本的客观增益，**不代表平台隐藏正式测试集评分**。

### 1. 一键全自动管线（`run_viz_pipeline.py`）与双环境验证结果

- **一键总管实测（Windows 全栈科学计算虚拟环境 `numpy` + `scipy` + `matplotlib` + `Pillow` + `pymupdf`，均使用 `python -B` 并经 PNG 目视检查）**：
  - **3/3 公开形态多维数据 + SQLite 端到端一键跑通（38/38 项验证全部 `PASS`，0 警告，0 失败，图-数最大相对误差 `0.0`，`reproduce_figure.py` 复跑全部通过）**：
    1. `case_concrete_1030`（1030 行 × 9 特征 + SQLite，自动推断 `multivariate_regression`，4 面板 Nature 双栏复合图 A/B/C/D：Spearman 相关矩阵 + 对数轴 `Age` `cividis` 六边形密度与 OLS 95% 置信带 + 目标分布 KDE/IQR + `Cement` 六边形密度）：`status="ok"`，**12/12 PASS**（0 警告 0 失败），SQL 只读留痕 `1` 条，图-数最大相对误差 `0.0`。
    2. `case_iris_150`（150 行 × 4 特征 × 3 组 + SQLite，自动推断 `multivariate_grouped`，4 面板复合图 A/B/C/D：PCA 双标图含载荷防碰撞 + ANOVA 显著性分组箱线/散点/均值±95% CI + 最佳相关散点拟合 + Pearson 相关热图）：`status="ok"`，**13/13 PASS**（0 警告 0 失败），图-数最大相对误差 `0.0`。
    3. `case_wine_178`（178 行 × 13 异量纲特征 × 3 类别 + SQLite，自动推断 `multivariate_grouped`，4 面板复合图 A/B/C/D：PCA 双标图 + 最高 $\eta^2$ 特征分组比较 + 轴外图例标准化 z-score 剖面 + 13×13 Spearman 热图）：`status="ok"`，**13/13 PASS**（0 警告 0 失败），图-数最大相对误差 `0.0`。
  - **外松内严防自伤、官方契约、`--spec-patch` 与异地复跑专项（全部 PASS）**：非致命 `warn` 下 `result.json["status"]` 稳定保持 `"ok"`；官方列表型契约（`editable_source`/`export_artifact`/`content_map`/`compliance_checks`/`exceptions`/`custom_domain_finding`）与 `additionalProperties: false` + `status_enum` 全部一次通过；显式输出 `missing_materials` / `cannot_determine` / `execution_failures` 三分法；`< 1.2 KB` `--spec-patch` 深度合并精准更新目标面板、标题与 `cleaning_rules`；切换至外部临时工作目录零参数运行 `reproduce_figure.py` 100% 重现一致图表与清单；负对照注入 PUA 不可渲染字形 `\uE000` 与纯白空白 PNG（`blank_canvas_detected=true`）均精准触发 `hard_failed >= 1` 并阻断降级。
- **双环境原有 5 场景全流程验证（完整科学计算环境 + 纯 Python 3.14.6 标准库零依赖环境）**：
  - 完整环境 5/5 场景全部通过（`s1_bundled_demo` 24 行、`s2_large_regression_sqlite` 1030 行含 25 重复、`s3_multigroup_sqlite` 150 行含重复与 `NULL`、`s4_highdim_chem_178` 178×13、`s5_zh_timeseries_edge` UTF-8-BOM 中文与 8 天间断），`plot_*.py` 独立回跑数据清单 100% 一致，图-数最大相对误差 `0.0`。
  - 纯标准库环境（无 `numpy`/`scipy`/`matplotlib`/`Pillow`）下：`run_viz_pipeline.py` 全部 3 组公开形态案例及原有 5 场景全部零报错跑通，优雅降级至 `stdlib_svg_fallback` 输出矢量 SVG、`cleaned_data.csv`、`summary_stats.json`、可复跑脚本与 `status="ok"` 合规 `result.json`（`hard_failed=0`，图-数误差 `0.0`），并在 `uncertainty` 与 `warnings` 诚实披露缺库降级。
- **三轮跨模型只读对抗盲测回归（双环境零退化）**：
  - 全部 Round 1（高基数/常量列/SQLite 异常捕获/静态 SVG 布局审计）、Round 2（`CO₂`/`mA·cm⁻²` 上下标 MathTeX、多 Sheet `.xlsx` 双路径、`group_comparison` >7 类单色编码、对数轴 `<=0` 剔除披露、`MPLCONFIGDIR` 只读沙箱兜底）与 Round 3（`--language en` 文本驱动 CJK 自动提权、`M⊙`→`M$_{\odot}$` 天文符号零豆腐块、57 mm 窄栏总标题自动折行、`yaml.safe_load`）回归套件 100% PASS。
  - 原有边界与负对照防伪测试（`test_edge_cases.py`）全部通过：只读 SQLite 拦截 `DROP TABLE`；小样本（$n=3$/组）触发 `small_sample_warning`；高基数（12 类）Top-8 折叠 + 零基线；篡改 `manifest` 均值触发 `numerical_data_fidelity: FAIL`；红绿无冗余配色触发 CVD `FAIL`。

### 2. 基线绘图脚本 vs `sci-data-viz` 客观指标对照（本地公开形态测试集）

在同一套本地构造的公开形态多维测试集（Concrete 1030 回归 + SQLite、Iris 150 分组 + SQLite、Wine 178 高维化学 + SQLite）上，按 12 项可程序化核验的发表级指标（≥300 DPI、PDF/SVG 矢量交付、坐标轴明确单位、误差棒显式定义、假设检验与 Holm 校正、反模式否决说明、重复/缺失显式审计、CVD/灰度可辨通过、独立图-数一致性验证、独立可读图注、可复跑代码、契约合规 `result.json`）对比常规 Matplotlib 基线脚本与本 Skill：

| 本地测试场景（非官方隐藏集） | 常规基线脚本达标项 | `sci-data-viz` 达标项 | 关键可量化质量差异 |
|---|---:|---:|---|
| Concrete 1030 形态回归 + SQLite ($n=1030, p=9$) | 1 / 12 | **12 / 12** | 基线过密散点遮挡密度且无重复值与对数轴处理；Skill 1 条 `run_viz_pipeline.py` 输出 4 面板复合图（含对数轴 `cividis` 六边形密度 + OLS 95% 置信带 + 25 行重复敏感性），12/12 PASS，图-数误差 `0.0` |
| Iris 150 形态多组对比 + SQLite ($n=150, p=4$) | 1 / 12 | **12 / 12** | 基线采用未定义误差棒柱状图与 `tab10` 配色（红色盲最小 $\Delta E_{00} = 1.25$）；Skill 自动输出 PCA + ANOVA/Holm 散点箱线 + 拟合散点 + 相关热图（红色盲 $\Delta E_{00} = 26.02$、灰度 $\Delta L^* = 20.34$ + 冗余形状），13/13 PASS，图-数误差 `0.0` |
| Wine 178 形态高维化学 + SQLite ($n=178, p=13$) | 1 / 12 | **12 / 12** | 基线使用禁用 `jet` 色标且量纲未统一；Skill 自动按 $\eta^2$ 与 PCA 组合 4 面板（双标图 + 主特征分组检验 + 轴外图例标准化 z-score 剖面 + 13×13 零中心热图），13/13 PASS，图-数误差 `0.0` |
