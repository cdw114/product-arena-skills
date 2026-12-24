# `sci-data-viz` v2.1.0 提交说明（科研数据可视化）

## 一、好任务：解决什么真实科研痛点，为什么值得做

科研数据可视化并非“调库画出一张图”，而是一条贯穿 **原始脏数据/SQLite 镜像审计 → 非静默口径清洗与单位统一 → 假设驱动统计与敏感性检验 → 图型选型与反模式否决 → CVD/灰度无障碍发表级多面板渲染 → 独立图-数一致性复核 → 严格契约交付与异地可复现** 的严谨科研证据链。

在真实科研数据与基线绘图脚本中，最致命的高频失效模式集中在 6 类：
1. **脏编码与非标表结构崩溃**：面对 GB18030、无 BOM 的 UTF-16 LE/BE、表前 `#` 注释头、表尾 `备注:` 脚注、`-999` 传感器哨兵码、`<0.05`/`<LOD` 左删失读数及相邻混用单位列（`mg/L` 与 `µg/L`/`ug/L` 混排），常规脚本直接崩溃或静默将 `<0.05` 填 0、把不同量纲直接求均值（造成 1000× 级统计错误）。
2. **SQLite 镜像核验浅尝辄止**：遇到遗留失效视图（broken view）即中止读库；忽略 SQLite 动态类型导致数值列中潜伏的 TEXT 异常 token；仅做 `COUNT(*)` 行数核对而不做逐单元格内容对账，漏报主表与镜像库间的隐蔽值篡改。
3. **高维/高基数/小样本与对数轴绘图错配**：把整数编码分类列（如 `cultivar_class`、`催化剂批号`）误作连续变量；在 `n < 5`/组时用柱状图+误差棒掩盖个体点与极端离群值；强行对 >7 类别使用彩虹色循环；在对数 x 轴上错误叠加线性 OLS 曲线；13×13 高维相关热图单元格文字严重重叠；跨检修停机断档静默连线。
4. **统计与标注脱节**：跳过正态性/方差齐性检查、缺效应量与 Holm-Bonferroni 校正、未对 >50% 高缺失列阻断推断检验、散点统计框与图例遮挡数据点、中文图注混杂英文内部标识符。
5. **契约与 JSON 失效**：Python 默认 `json.dumps` 产出非法 `NaN`/`Infinity`；面对严格嵌套 `additionalProperties: false` 与额外交付文件需求时无法递归校验投影，或输出 140+ KB 重复冗余的大体积 `result.json`。
6. **轨迹失控与复现失败**：复现脚本依赖当前目录或覆盖原输出，缺少一键隔离复核与清晰收工门禁。

---

## 二、好作品：`sci-data-viz` v2.1.0 架构与核心升级

本作品为纯文本 UTF-8（无 BOM、统一 LF）的独立 Agent Skill 工具包（共 31 个文本文件、约 593 KB，零二进制/零软链接/零凭据/零本机路径）。`SKILL.md` 精炼至约 78 行，采用 **3 步确定性闭环（一键基线 → 可选单次 `<1.2 KB` 精修 → 异地隔离 `--verify` 复核即停）**，兼顾发表级科学质量、极端脏数据鲁棒性与极低调用开销。

### 核心模块与 v2.1.0 结构性升级

| 模块 | 脚本 | 核心能力与升级要点 |
|---|---|---|
| **一键总管** | `scripts/run_viz_pipeline.py` | 串联全部 6 阶段并向 stdout 输出紧凑决策摘要（含 `delivery_ready`、`data_audit`、`sqlite_audit`、`key_metrics`、`verification`、`contract_gate` 与 `next_action`），支持 `--spec-patch`、`--extra-fields-json` 与带路径穿越防护的 `--extra-files-json`。 |
| **脏数据与 SQLite 引擎** | `scripts/data_io.py` + `scripts/inspect_case.py` | 无 BOM UTF-16 LE/BE + GB18030/Shift-JIS/Big5/CP1252 自动识别；自动剥离 `#` 表前头与 `备注:` 表尾行并留痕；`<0.05`/`<LOD`/`>1200` 删失值独立解析（严禁填 0）；50 位高精度 `Decimal` SI 单位换算（区分大小写 `mPa` ≠ `MPa`）与相邻单位列自动检测；双括号科研列名解析（如 `Cement (component 1)(kg in a m^3 mixture)` → `Cement` + `kg/m³`）；只读 SQLite 失效视图隔离（`broken_views`）、`typeof()` 数值列 TEXT 审计及逐单元格 `reconcile_tabular_vs_sqlite()` 精确对账（返回 1-based 差异行号）；`>50%` 高缺失列与整数分组码/主键 ID 精准识别；严格 RFC 8259 JSON（`allow_nan=False`）。 |
| **统计与敏感性引擎** | `scripts/stats_engine.py` + `scripts/analyze_and_query.py` | 正态性（Shapiro-Wilk/JB）与 Brown-Forsythe Levene 检验（含零方差防除零保护）自动路由检验族；**新增精确 Welch 单因素方差分析（`welch_anova`，含 Satterthwaite 自由度 $df_2$ 及纯标准库 Paulson 近似）**，在 $k \ge 3$ 且方差不齐时自动替代经典 ANOVA；统一输出 2 组与多组 `omnibus` 效应量（Cohen's d / Cliff's $\delta$ / $\eta^2$ / $\epsilon^2$）及 Holm-Bonferroni 校正；支持 `log10_x_ols` 半对数拟合；自动输出去重敏感性与 IQR 离群值敏感性；对 `>50%` 缺失列保留描述统计并阻断推断检验。 |
| **发表级渲染与图注** | `scripts/recommend_viz.py` + `scripts/render_figure.py` + `scripts/caption_builder.py` + `scripts/pub_style.py` + `scripts/stdlib_svg.py` | **分组散点自动分层 OLS 拟合 + 辛普森悖论/组间混杂守卫**（存在 `hue` 分组时绘制各组独立回归线与 95% t 置信带、单条目复合图例、自动检出合并相关性翻转或严重衰减并在图面与图注警示）；**四角点+线联合占用避让**与严苛外部图例门限（彻底消除图例压点）；**半对数坐标回归数学自洽**；**`m >= 8` 下三角相关热图**消除高维单元格碰撞；**时间序列断档自动断线并叠加浅灰阴影带**；**论文级详尽双语图注**（含各组均值±SD / 中位数[IQR]、正态与 Levene 前提检验、Welch $F(df_1, df_2)$、Holm 显著组对及分组斜率/$R^2$）；无 Matplotlib 时优雅降级至纯标准库 `stdlib_svg.py`；导出便携式 `reproduce_figure.py --verify --input-dir` 隔离复算对账。 |
| **独立验证与严格契约** | `scripts/verify_figure.py` + `scripts/color_audit.py` + `scripts/build_result.py` | 独立重读原始盘面数据复算（覆盖常规统计、`log10_x_ols` 及分组散点 `per_group_stats` 每组斜率/截距/$R^2$，误差门限 `1e-4`）、PNG `IHDR`/`pHYs` DPI 与空白画布检测、PDF 零 Type3 字体核查、CIEDE2000+Machado CVD/灰度审计、FT2Font 字形门禁；**递归 JSON Schema 校验与投影**（支持嵌套 `properties`/`required`/`additionalProperties: false`/`enum`/`minItems`），严格零 `NaN`/`Infinity`。 |
| **双环境自检与消融** | `scripts/selfcheck.py` + `scripts/ablation.py` + `scripts/package_check.py` | 一键可在完整科学计算栈与纯 Python 标准库（`python -B -S`）双环境运行的 7 项功能/防伪自检（含 Welch ANOVA 与辛普森悖论分层拟合篡改拦截）、5 场景 12 指标本地消融脚本与提交包卫生检查。 |

### 适用边界

- **适用**：表格（CSV/TSV/JSON/JSONL/多 Sheet Excel）与只读 SQLite 科研数据的清洗审计、假设检验、多面板期刊投稿级可视化、独立图-数对账与契约化结果交付。
- **不适用**：实验设计、新统计方法发明、长篇论文撰写；地图专题图、系统发育树或三维分子渲染等特殊图型可通过引入 `pub_style.py` / `color_audit.py` / `verify_figure.py` 的自定义脚本路径扩展。

---

## 三、好效果：双环境自检与可复现本地消融结果

> **诚实说明**：以下指标均来自本仓库内置脚本 `scripts/selfcheck.py` 与 `scripts/ablation.py` 在本地合成验证集上的实测输出，可由任何人在本地一键复现，**不代表平台隐藏正式评测分数**。

### 1. 双环境可执行自检（`scripts/selfcheck.py`）

- **完整科学计算环境（`numpy` + `scipy` + `matplotlib` + `Pillow`）**：**7 / 7 PASS**（退出码 `0`），覆盖无 BOM UTF-16-LE、GB18030 表前/表尾剥离与 `<0.05` 左删失、50 位 Decimal 单位换算（含 `mPa` ≠ `MPa`）、SQLite 失效视图隔离 + `typeof()` + 逐单元格对账 + 只读 `DROP` 拦截、严格嵌套 `additionalProperties: false` 与零 `NaN` JSON、`log10_x_ols` 与 2 组效应量、$k=3$ 异方差精确 Welch ANOVA 与辛普森悖论分层拟合+篡改阻断、CVD 负对照、路径穿越防护、异地 `reproduce_figure.py --verify` 及篡改 `manifest` 阻断负对照。
- **纯 Python 标准库隔离环境（`python -B -S scripts/selfcheck.py`，零第三方库）**：**7 / 7 PASS**（退出码 `0`），自动降级至 `stdlib_svg_fallback` 输出矢量 SVG 并全部通过校验。

### 2. 本地 5 场景 12 项可编程质量指标消融对照（`scripts/ablation.py`）

在 5 个涵盖对数回归、GB18030 中文断档严格嵌套契约、无 BOM UTF-16 + 失效视图 SQLite 镜像 + 12 类高基数、小样本混用单位离群值、13 维异量纲整数编码分类的本地合成场景上，对比常规 Matplotlib 基线脚本与 `sci-data-viz` v2.1.0（12 项全自动检查：严格无 `NaN` JSON、`delivery_ready`、Schema 校验、图-数误差 `<=1e-4`、零硬失败、矢量 SVG、PNG+PDF 导出、独立图注、清洗 CSV、异地隔离复现、CVD/灰度合规、精炼 `result.json`）：

| 本地合成场景 | 常规基线脚本 (of 12) | `sci-data-viz` v2.1.0 (of 12) | 常规基线典型失效模式 |
|---|---:|---:|---|
| S1: 对数轴多维回归与重复值 | 2 / 12 | **12 / 12** | 对数轴错画线性 OLS、双括号列名截断、无重复敏感性与图-数对账 |
| S2: GB18030 中文断档 + 删失 + 严格嵌套契约 | 1 / 12 | **12 / 12** | UTF-8 解码崩溃、`-999`/`<0.05` 污染均值、跨断档连线、严格契约报错 |
| S3: 无 BOM UTF-16 + 损坏视图 SQLite + 12 类别 | 1 / 12 | **12 / 12** | UTF-16 乱码、损坏视图崩溃、12 色循环、漏检单元格差异行 |
| S4: 小样本 ($n=3$/组) + 混用单位 + >60% 缺失 + 极端离群值 | 1 / 12 | **12 / 12** | `mg/L` 与 `µg/L` 直接混算（千倍误差）、柱状图掩盖离群值、误插补高缺失列 |
| S5: 13 维异量纲化学特征 + 整数编码分类 | 2 / 12 | **12 / 12** | 整数分类列误作连续轴、未标准化、13×13 热图文字重叠碰撞 |
| **综合均值（完整栈 & 纯标准库双环境一致）** | **1.4 / 12** | **12.0 / 12 (+10.6)** | **5/5 场景双环境全满分，`result.json` 体积 0.3–31.3 KB** |

### 3. 包卫生门禁（`scripts/package_check.py`）

- 31 个纯文本 UTF-8（无 BOM、LF）文件，总大小约 594 KB（远低于 50 文件 / 2 MB 上限），0 errors、0 warnings、零 `__pycache__`、零凭据/本机路径泄漏。
