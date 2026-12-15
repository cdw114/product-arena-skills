# 作品提交说明：`scientific-multistep-analysis`（科研多步骤数据分析 Skill）

## 一、好任务：解决什么真实问题，为什么值得做

真实科研工作中的数据分析极少是一道“干净的单文件编程题”，而是一条环环相扣的多步骤编排链：**多源表与 SQLite 数据库导入 → 字段字典与单位对齐 → 缺失/重复/异常清洗 → 统计假设检验与建模 → 可视化图表选型 → 组会/论文级报告回填**。

基础通用 Agent 在这条链条上存在五类高频失效，导致科研人员不得不自己重做一遍：
1. **源版本与跨源盲区**：仅凭文件名或经验假定字段名与经典数据版本，忽略真实快照与 SQLite 数据库间的行数/单元格差异（如不同修订变体或主键错位）。
2. **静默丢数据与不可审计清洗**：随手调用 `dropna()` / `drop_duplicates()`，未区分“真实重复实验观测”与“入库重复记录”，也未留存原始哈希、规则优先级与逐步行数变化。
3. **跳过前提的统计误用**：未检验样本量、正态性与方差齐性即直接套用 Student `t` 或经典 ANOVA，缺少效应量、多重比较校正（Holm / BH-FDR）及“清洗前后结论是否稳健”的敏感性验证。
4. **图表失真与口径脱节**：用截断纵轴柱状图掩盖连续分布、缺失分组样本量 `n` 或误差线定义，甚至画图数据与文字表格口径不一致。
5. **报告数字漂移与异常崩溃**：手抄终端数字导致正文、表格、图表和最终 `result.json` 互相矛盾；遇到空表、GBK/Latin-1 编码、混合类型、常量零方差列、除零或 SQL 语法/只读冲突时脚本中断且难以定位恢复。

因此，把「数据导入—清洗—统计—可视化—报告回填」沉淀为一个**规则显式、证据留痕、可独立重跑且具备阻断式一致性核验**的 Agent Skill，对提升 AI 科研数据分析的可信度与可复核性具有直接价值。

---

## 二、好作品：核心架构、使用方法与适用边界

本 Skill（`name: scientific-multistep-analysis`）将完整科研多步骤分析拆解为 **6 个检查点驱动的确定性阶段（Stage 0–Stage 5）**，全部脚本仅依赖 **Python 3.9+ 标准库（含内置 `sqlite3`，零联网调用）**，并在容器预装 `scipy` / `matplotlib` 时自动启用 Shapiro-Wilk 精确检验与 300 DPI PNG + 矢量 SVG 双格式输出：

| 阶段 | 脚本 | 核心职责与关键产物 |
|---|---|---|
| Stage 0 | `scripts/stage0_discover.py` | 扫描 `/input/case.json`、`task.md`、`environment/resources.yaml`、全部表格与 SQLite Schema（只读）；输出 `stage0_manifest.json` 并立即初始化诚实的 `status: "partial"` 草稿 `/app/output/result.json`。 |
| Stage 1 | `scripts/stage1_profile.py` | 编码级联（`utf-8-sig -> utf-8 -> gb18030 -> latin-1`）与分隔符嗅探导入；字段字典模糊对齐、单位识别、重复组与异常值摸底；自动执行**跨源（如 CSV 快照 vs SQLite 表）行数、多重集与逐行差异比对**。 |
| Stage 2 | `scripts/stage2_clean.py` | 严格按 `2.1 字段映射与单位换算 → 2.2 缺失词标准化与类型转换 → 2.3 缺失处置 → 2.4 重复处置 → 2.5 物理范围与统计异常（IQR/MAD/Z）→ 2.6 派生列（含除零保护）` 优先级执行；输出 `cleaned_data.csv`、`cleaned_data_audited.csv`（保留 `_raw_row_idx` 行级血缘）、`stage2_cleaning_audit.json`，并提供**双层只读保护的 SQLite 查询审计器**（`?mode=ro` + 词法拦截写操作）。 |
| Stage 3 | `scripts/stage3_stats.py` | **假设门控统计引擎**：先查分组 `n`、零方差、正态性（Shapiro-Wilk / Jarque-Bera）与 Brown-Forsythe 方差齐性，再自动路由 Student `t` / Welch `t` / Mann-Whitney `U` 或 ANOVA / Welch ANOVA / Kruskal-Wallis，附带效应量（Hedges' `g`、`r_rb`、`omega^2`、`epsilon^2`）、Holm-Bonferroni 与 BH-FDR 多重比较校正、Pearson/Spearman 相关、多变量 OLS 回归诊断（`R^2`、Adj-`R^2`、RMSE、VIF、Cook's `D`）、卡方/Fisher 精确检验及**清洗前后敏感性对照**；输出唯一真相源 `metrics_ledger.json`。 |
| Stage 4 | `scripts/stage4_visualize.py` | **同源防失真可视化引擎**：直接绑定 Stage 2 锁定数据集与 `metrics_ledger.json`，按变量形态自动选型（箱线+散点+均值菱形、散点+OLS 拟合线、对称色盲友好相关热图），强制标注 `n`、误差定义与主检验统计量，输出 300 DPI PNG + 矢量 SVG（无 `matplotlib` 时诚实回退纯标准库矢量 SVG）及 `figure_manifest.json`。 |
| Stage 5 | `scripts/stage5_report_audit.py` | **确定性报告回填与零漂移审计闸门**：基于 `{{M:<metric_id>}}` 占位符从 `metrics_ledger.json` 自动回填 `analysis_report.md`；独立校验未解析占位符、Stage 2→3 行数一致、图表数据 SHA-256 一致、零凭据泄露及 Harbor `output_contract` 全字段绑定；自动生成可复跑脚本 `reproduce_analysis.py` 与最终 `/app/output/result.json`。 |
| Preflight | `scripts/package_audit.py` | 提交包自检器：核验 UTF-8 纯文本、无二进制/软链/凭据、文件数 ≤ 50、单文件 ≤ 500 KB、总计 ≤ 2 MB 及 Python 语法编译。 |

### 调用方式与最小示例
- **Harbor 评测调用**：平台挂载至 `/skills/weekly-skill` 后，Agent 按 `SKILL.md` 中的 Stage 0–5 命令顺序在 `/app/work` 中推进检查点并交付 `/app/output/result.json` 及审计证据链。
- **独立复跑与最小示例**：仓库内置明确标注为合成示例的 `examples/minimal_demo/`（19 行催化收率合成数据、字段字典、清洗规则与示意说明），按 `examples/minimal_demo/README.md` 即可零依赖一键跑通完整流程。

### 适用边界与不适用情况
- **适用**：中小规模科研结构化表格（CSV/TSV/JSON/JSONL）及 SQLite 数据库的清洗、只读 SQL 查询、统计检验、线性回归、科学绘图与可复核报告生成。
- **边界与限制**：不直接处理分布式超大规模集群计算（Spark/ClickHouse），不包含贝叶斯 MCMC/混合效应模型（需在 Stage 3 通过容器科学计算脚本扩展并将自定义指标合入 `metrics_ledger.json`），也不替代非结构化 PDF/图像 OCR 提取（应先使用容器工具解析为结构化表再进入 Stage 1）。

---

## 三、好效果：本地多场景实测与零漂移机制验证

> **诚实声明**：官方 3 个固定案例及基础 Agent / 加载 Skill Agent 的正式对照分数由 Harbor 平台统一运行并记录。以下均为作者在**本地合成场景**下进行的独立功能、数值精度与边界鲁棒性实测（绝非官方评测分数，且不含任何预制正式答案）。

### 1. 跨平台本地实测结果（Windows Python 3.14.6 与 WSL Ubuntu-24.04 Python 3.12.3 双环境结果完全一致）

| 验证场景（均为本地合成数据） | 考察核心能力 | 关键实测结果 | 结论 |
|---|---|---|---|
| **数值精度单元测试**（9 项解析恒等式） | 纯标准库不完全 Beta/Gamma 分布、精确 2×2 Fisher、Holm/BH-FDR、OLS 正规方程 | Student `t`、`F`、`chi^2`、`t_crit` 误差 `< 1e-5`；Fisher `[[3,1],[1,3]] = 17/35` 误差 `< 1e-9`；多变量 OLS 系数与 `R^2=1.0` 精确复原 | **PASS (9/9)** |
| **场景 1：最小合成催化示例**（19 行，含字段别名、重复行、缺失与物理越界 `145%`） | 字典模糊对齐、规则优先级清洗、小样本非参数自动路由、敏感性对照、报告回填 | 19→17 行精准审计；因 `CatC n=5<6` 自动路由 `kruskal_wallis`（`p=0.001264`）；生成 4 张同源 SVG；**60 个 `{{M:...}}` 指标零漂移回填** | **PASS** |
| **场景 2：Harbor 契约 + SQLite/CSV 跨源差异模拟**（150 行 3 组，刻意植入 2 处源版本差异 + 1 条 `DELETE` 越权 SQL） | Stage 0 `output_contract` 绑定、跨源逐行 Diff、只读 SQL 拦截、异方差自动路由 | 精准定位 **2 行跨源版本差异**；`DELETE` 被 `SQL_READONLY_VIOLATION` 拦截而只读 `SELECT` 正常导出；自动检出异方差并路由 **`welch_anova`**；Stage 5 契约审计通过且诚实标为 `partial`（因含拦截异常） | **PASS** |
| **场景 3：500 行材料回归与除零压测**（含 12 条重复观测、单位 `g→kg`、共线性预测因子、3 行零分母） | 重复观测保留留痕、除零保护、多变量 OLS + VIF + Cook's D 诊断 | 完整保留 500 行并标记 12 重复；精准捕获 **3 行 `DIVIDE_BY_ZERO`**（不崩溃）；OLS `R^2=0.849136` 并自动触发 **`multicollinearity_warning (VIF > 10)`** | **PASS** |
| **场景 4：7 类对抗与边界异常套件** | 空表、GB18030 中文编码回退、零方差常量列、混合类型（千分位+`<0.01`）、缺失列、伪造占位符 | 全部结构化记录 `EMPTY_TABLE`/`ENCODING_FALLBACK`/`ZERO_VARIANCE_COLUMN`/`TYPE_COERCION_ERROR`/`MISSING_COLUMN`；向报告注入不存在的 `{{M:fake.nonexistent.metric}}` 时 Stage 5 **严格以退出码 2 阻断放行**（`UNRESOLVED_METRIC_PLACEHOLDER`） | **PASS (7/7)** |

### 2. 相比无 Skill 基础 Agent 的核心增益机理
- **消除静默口径漂移**：通过 `metrics_ledger.json` + `{{M:...}}` 确定性回填与 Stage 5 闸门，把“模型手写数字与代码计算脱节”这一高频失分点转化为可机检的零容忍约束。
- **降低多轮试错与预算消耗**：6 个阶段各自提供高容错 CLI 与结构化检查点，显著减少 Agent 反复手写清洗、统计检验与绘图样板代码的轮次，稳健贴合 Harbor 64 次请求 / 900 秒预算。
- **全面覆盖科研异常与跨源证据**：原生支持只读 SQLite 审计、跨源（CSV vs SQLite）版本差异定位与清洗前后敏感性对照，确保交付结果既“算得对”，又“查得清、可复跑”。
