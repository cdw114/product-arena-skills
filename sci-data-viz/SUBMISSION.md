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

本作品构建了名为 **`sci-data-viz`** 的纯文本 UTF-8 Skill 工具包（共 26 个文本文件、含 `GITHUB_URL.txt`、零二进制/零软链接/零凭据），将完整科研可视化链路固化为 **6 步确定性、可审计的工作流**：

### 核心工作流与模块分工

| 步骤 | 执行脚本 | 核心职责与创新机制 |
|---|---|---|
| Step 1 | `scripts/inspect_case.py` | **先读真实文件再分析**：扫描 `/input/case.json`、`task.md` 及全部 CSV/TSV/JSON/JSONL/SQLite/Excel 文件；计算 SHA-256；以只读模式（`mode=ro`）读取 SQLite `sqlite_master`、`PRAGMA table_info` 与真实行数；自动识别单位、编码（UTF-8/BOM/GB18030）、缺失/哨兵值、精确重复行、IQR/MAD 离群点、混合类型单元格、时间采样间断、输出契约字段与宿主 CJK 字体。 |
| Step 2 | `scripts/recommend_viz.py` | **证据驱动的图型选型与反模式否决引擎**：基于 `references/chart_decision_matrix.json`、`references/journal_specs.json`（Nature/Science/Cell/IEEE/ACS/Report 精确毫米栏宽与字号下限）及 `references/palettes.json`，输出推荐图型、通道映射、**明确否决的反模式及数据学理由**、以及经预审的色盲/灰度安全配色与声明式 `figure_spec.json` 草案。 |
| Step 3 | `scripts/analyze_and_query.py` + `scripts/stats_engine.py` | **非静默清洗、只读 SQL 执行与假设驱动统计**：只允许 `SELECT`/`WITH`/`PRAGMA` 查询并完整记录 SQL 与报错；不静默删行，输出原始 vs 去重敏感性对比；先做 Shapiro-Wilk/Jarque-Bera 正态性与 Brown-Forsythe Levene 方差齐性检验，再自动匹配参数/非参数检验（Welch t / Mann-Whitney U / ANOVA / Kruskal-Wallis）、Holm-Bonferroni 多重校正、效应量（Cohen's d / Cliff's δ / $\eta^2$ / $\epsilon^2$）、OLS + Pearson/Spearman 非线性差值预警（$|\rho - r| > 0.12$）、相关矩阵、标准化 PCA 与 Mann-Kendall 趋势检验。 |
| Step 4 | `scripts/render_figure.py` + `scripts/pub_style.py` + `scripts/caption_builder.py` + `scripts/stdlib_svg.py` | **发表级多面板渲染与全套伴随证据生成**：支持 9 类科研图型（`group_comparison`、`scatter_regression` 含 $n>500$ `cividis` 六边形密度、`distribution`/ECDF、`correlation_heatmap` 零中心发散色标、`pca_biplot` 含载荷标签防碰撞排斥算法、`profile_standardized` 多量纲 z-score 剖面、`time_series` 缺失间隙自动断线、`ranked_dot`/`bar_zero`/`lollipop` 强制零基线与 Top-K 折叠、`residual_diagnostic`）。同步输出 ≥300 DPI PNG、TrueType 嵌入 PDF（`fonttype=42`）、可编辑 SVG、元素级审计清单 `*_manifest.json`、中英双语独立图注 `*_caption.md` 与确定性独立复现脚本 `plot_*.py`（`seed=42`）。若无 Matplotlib 则优雅降级至纯标准库 `stdlib_svg.py` 并在 `uncertainty` 如实披露。 |
| Step 5 | `scripts/verify_figure.py` + `scripts/color_audit.py` | **独立闭环验证门禁**：(1) **图-数一致性独立复算**——重新从磁盘读取原始 CSV/SQLite、校验 SHA-256、重跑清洗规则并逐项复算图上所有分组均值/中位数/IQR/相关系数/回归参数/PCA 方差比，误差超 `1e-4` 即硬失败；(2) **物理与矢量导出核查**——纯 Python 解析 PNG `IHDR`/`pHYs` 核验 DPI 与物理毫米宽度、检查边缘像素裁切、扫描 PDF 排除 `/Type3` 位图字体；(3) **色觉障碍与灰度量化审计**——纯 Python 实现 CIEDE2000 + Machado (2009) 红/绿/蓝三类色盲模拟与 WCAG 灰度 $\Delta L^*$ 计算，并在 `/app/work/` 输出 2×2 诊断对照图；(4) **字形与排版门禁**——基于 `FT2Font` 检查零缺字（杜绝中文豆腐块）及渲染器真实包围盒防重叠检查；(5) 核验独立图注与 `plot_*.py` 语法。 |
| Step 6 | `scripts/build_result.py` | **动态契约装配与早存增量策略**：支持早阶段 `--mode partial` 诚实存档与终阶段 `--mode final` 原子落盘，自动对齐 `/input/case.json` 的 `output_contract` 全部必需字段，完整写入 `case_id`、`status`、`sources`、`analysis_results`、`reproducibility`、`verification`、`uncertainty` 与 `change_log`。 |

### 适用边界与不适用情况

- **适用场景**：固定科研表格（CSV/TSV/JSON/JSONL/Excel）与 SQLite 数据库的清洗审计、探索/推断统计可视化、单栏/双栏期刊投稿级图件生成与复核。
- **不适用场景**：实验方案设计、新统计理论发明、整篇论文正文撰写与艺术化图像后期修图；对地图专题制图、系统发育树或三维分子构象等特殊图型，支持通过 `SKILL.md` 中的自定义 Matplotlib 逃生口复用 `pub_style.py` / `color_audit.py` / `verify_figure.py`。

---

## 三、好效果：本地双环境实测与基线对照验证

> **诚实声明**：以下数据全部来自我们在本地构造的 **5 个合成科研验证场景** 与 **6 项边界/负对照单元测试**，仅用于验证 Skill 工程完备性与相对常规绘图脚本的客观增益，**不代表平台隐藏正式测试集评分**。

### 1. 双运行环境全流程验证结果

- **完整科学计算环境（WSL Ubuntu-24.04，Python 3.11 + `numpy` + `scipy` + `matplotlib` + `Pillow`）**：
  - **5/5 场景全部通过独立验证（总计 61/61 项检查 `PASS`，0 警告，0 失败）**：
    1. `s1_bundled_demo`（24 行催化收率 CSV，2 面板 Nature 双栏）：12/12 PASS，图-数最大相对误差 `0.0`，300.0 DPI（182.96 × 81.96 mm），零 Type 3 字体，CVD 最小 $\Delta E_{00} = 21.22$，灰度 $\Delta L^* = 20.34$。
    2. `s2_large_regression_sqlite`（1030 行 × 9 特征 SQLite，含 25 行精确重复）：12/12 PASS，自动检出 25 行重复并保留原表输出敏感性对比，散点图自动切换 `cividis` 六边形密度避免遮挡，图-数最大相对误差 `0.0`。
    3. `s3_multigroup_sqlite`（150 行 × 4 特征 × 3 组 SQLite，含 2 行重复与 1 个 `NULL`）：13/13 PASS，PCA 诚实反映完整样本 $n=49$ 而单特征箱线图反映 $n=50$，Kruskal-Wallis + Holm-Bonferroni 显著性标注完整，图-数最大相对误差 `0.0`。
    4. `s4_highdim_chem_178`（178 行 × 13 异量纲化学特征 × 3 类别）：13/13 PASS，通过标准化 z-score 剖面图与 PCA 双标图（含载荷标签排斥防碰撞）及 13×13 零中心相关矩阵热图解决量纲跨越 3 个数量级问题，最小字号严格满足期刊 6.0 pt 下限，图-数最大相对误差 `0.0`。
    5. `s5_zh_timeseries_edge`（UTF-8-BOM 中文列名时间序列，含 8 天采样间断、`N/A` 与 `<LOD` 混合类型）：11/11 PASS，成功调用宿主 `NotoSansCJK` 零缺字渲染中文，且在 8 天采样间断及缺失点处主动断线而不静默插值。
  - **独立复现脚本回跑验证**：5/5 场景重新运行自动生成的 `plot_*.py`，重算的面板清单数据与原始结果 **100% 完全一致**（PNG 字节大小逐字节相等）。
- **纯 Python 标准库零依赖环境（Windows Python 3.14.6，无 numpy/scipy/matplotlib/Pillow）**：
  - 5/5 场景全部无报错跑通，自动优雅降级为 `stdlib_svg_fallback` 输出可编辑矢量 SVG 与完整 `result.json`，图-数最大相对误差 `0.0`，静态 SVG `<text>` XML 边界/重叠审计覆盖全部真实文字元素，并在 `uncertainty` 中如实标注缺失 Matplotlib/PNG/PDF 降级说明。
- **跨模型只读对抗盲测修复与边界防伪回归（Windows Python 3.14.6 沙箱实测）**：
  - 针对两轮独立跨模型盲测（纯标准库对抗盲测 + 全栈 `matplotlib`/`scipy`/`pandas`/`openpyxl` 真实论文数据压测）暴露的全部 P0/P1/P2 问题完成加固并经双环境复测与 PNG 目视验收：
    - **Unicode 上下标零豆腐块与诚实字形审计（P0）**：`pub_style.py` 自动将 `CO₂`、`mA·cm⁻²` 等化学/数学上下标转为直立无衬线 MathTeX（`CO$_2$`、`mA·cm$^{-2}$`），PNG 与 PDF 彻底消除豆腐块及 `LastResortHE-Regular` 回退字体；同时 `audit_figure_glyphs` 与 `verify_figure.py` 结合 `FT2Font.get_char_index()`、Matplotlib 运行期 `Glyph ... missing` 警告捕获与 PDF `LastResort` 字节扫描，确保任何真实缺字均严格报 `fail`（经 `\uE000` 缺字负对照验证）。
    - **多 Sheet Excel `.xlsx` 精确读取（P1）**：`data_io.py`、`inspect_case.py` 与 `recommend_viz.py` 完整支持 `--table <sheet_name>` 与全工作表扫描（`openpyxl` 与纯标准库 `zipfile`+XML 双路径均安全规范化 `Target="/xl/..."` 绝对路径，并在首表为小元数据表时自动提示/切至主数据表）。
    - **高基数分组与排版防碰撞（P1）**：`recommend_viz.py`（>7 类剥离 `hue`）、`render_figure.py`（`scatter`/`pca`/`time_series` 自动 Top-6+`Other` 折叠与色板升级；`group_comparison` >7 类自动切换单色位置编码 `#0072B2` 保留全部类别且通过 CVD 审计）、分组图统计副标题置顶消除与 `****` 显著性括号碰撞、长/多 x 轴标签自动 `30°` 旋转、ECDF/PCA 多系列图例轴外右侧放置、对数轴 `<=0` 观测剔除数显式披露于图面与图注、中文 y 轴本地化（`累积概率`/`概率密度`）以及 `MPLCONFIGDIR` 沙箱只读兜底。
    - **SQLite 异常捕获、零方差列跳过与显式哨兵清洗（P0/P1）**：SQLite 无效 SQL / `DROP TABLE` / 空表平稳输出结构化 `sql_log` 与 `uncertainty`；零方差常量列自动检出并跳过；新增 `replace_sentinels_with_null` 与纯 Python 静态 SVG `<text>` XML 排版审计。
  - 原有边界与负对照防伪测试（`test_edge_cases.py`）全部通过：只读 SQLite 拦截 `DROP TABLE`；小样本（$n=3$/组）触发 `small_sample_warning`；高基数（12 类）Top-8 折叠 + 零基线；篡改 `manifest` 均值触发 `numerical_data_fidelity: FAIL`；红绿无冗余配色触发 CVD `FAIL`。

### 2. 基线绘图脚本 vs `sci-data-viz` 客观指标对照（3 类典型科研场景）

在同一套合成数据集（S2 1030 行回归 SQLite、S3 150 行分组 SQLite、S4 178 行 13 特征高维化学表）上，按 12 项可程序化核验的发表级指标（≥300 DPI、PDF/SVG 矢量交付、坐标轴明确单位、误差棒显式定义、假设检验与 Holm 校正、反模式否决说明、重复/缺失显式审计、CVD/灰度可辨通过、独立图-数一致性验证、独立可读图注、可复跑代码、契约合规 `result.json`）对比常规 Matplotlib 基线脚本与本 Skill：

| 合成验证场景 | 常规基线脚本达标项 | `sci-data-viz` 达标项 | 关键可量化质量差异 |
|---|---:|---:|---|
| S2 大样本多变量回归 SQLite ($n=1030$) | 1 / 12 | **12 / 12** | 基线过密散点遮挡密度且无重复值审计；Skill 自动切换 `cividis` 六边形密度 + OLS 95% 置信带 + 25 行重复敏感性报告，图-数误差 `0.0` |
| S3 多组形态学对比 SQLite ($n=150$) | 1 / 12 | **12 / 12** | 基线采用未定义误差棒的柱状图与 `tab10` 配色（红色盲下最小 $\Delta E_{00} = 1.25$ 几乎不可分）；Skill 采用散点+箱线+非参数 Holm 校正与高对比配色（红色盲 $\Delta E_{00} = 26.02$、灰度 $\Delta L^* = 20.34$ + 冗余形状） |
| S4 高维异量纲化学表 ($n=178, p=13$) | 1 / 12 | **12 / 12** | 基线使用禁用 `jet` 色标且无数值与量纲统一；Skill 组合 PCA 双标图 + 标准化 z-score 剖面 + 零中心 `RdBu_r` 数值热图，全套 PDF/SVG/PNG/图注/代码一次通过验证 |
