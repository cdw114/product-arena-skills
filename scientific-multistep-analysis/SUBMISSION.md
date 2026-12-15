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
| 一键编排 | `scripts/run_pipeline.py` | **单命令零配置端到端入口**（`--case /input/case.json --work /app/work --out /app/output`）：自动探测全部表格（CSV/TSV/JSON/JSONL/纯标准库 `.xlsx` 多 Sheet）与 SQLite 数据库及字段字典，串通 Stage 0–5 立即产出完整合规的 `result.json`、`analysis_report.md`（及契约要求的 `report.md`）与全部复现证据，支持传入 `--rules`/`--plan`/`--sql-spec`/`--extra-fields` 二次精修。 |
| Stage 0 | `scripts/stage0_discover.py` | 扫描 `/input/case.json`（完整解包 `required`/`required_keys`/`required_fields`/`expected_files`/`required_artifacts`/`additionalProperties: false` 等全部 Harbor 契约变体）、`task.md`、`environment/resources.yaml`、全部表格（含 `.xlsx` 工作表清单）与 SQLite Schema（只读）；输出 `stage0_manifest.json` 并初始化诚实的早期草稿 `/app/output/result.json`。 |
| Stage 1 | `scripts/stage1_profile.py` | 编码级联（`utf-8-sig -> utf-8 -> gb18030 -> latin-1`）与分隔符嗅探导入（原生支持 CSV/TSV/JSON/JSONL/SQLite/纯标准库 `.xlsx` 多 Sheet）；字段字典模糊对齐、单位识别、重复组与异常值摸底；自动执行**支持字段字典别名对齐的跨源（如 CSV 快照 vs SQLite 表）行数、多重集与逐行差异比对**（避免 `FE_CO (%)` vs `fe_co_pct` 异名同义列漏检差异）。 |
| Stage 2 | `scripts/stage2_clean.py` | 严格按 `2.1 字段映射与单位换算 → 2.2 缺失词标准化与类型转换 → 2.3 缺失处置 → 2.4 重复处置 → 2.5 物理范围与统计异常（IQR/MAD/Z）→ 2.6 派生列（含除零保护）` 优先级执行；输出 `cleaned_data.csv`、`cleaned_data_audited.csv`（保留 `_raw_row_idx` 行级血缘）、`stage2_cleaning_audit.json`（含最终生效物理单位表 `column_units`），并提供**双层只读保护的 SQLite 查询审计器**（`?mode=ro` + 词法拦截写操作）。 |
| Stage 3 | `scripts/stage3_stats.py` | **假设门控统计引擎**：先查分组 `n`、零方差、正态性（Shapiro-Wilk / Jarque-Bera）与 Brown-Forsythe 方差齐性，再自动路由 Student `t` / Welch `t` / Mann-Whitney `U` 或 ANOVA / Welch ANOVA / Kruskal-Wallis，附带效应量（Hedges' `g`、`r_rb`、`omega^2`、`epsilon^2`）、Holm-Bonferroni 与 BH-FDR 多重比较校正、Pearson/Spearman 相关、多变量 OLS 回归诊断（自动剔除零方差常量预测因子防奇异矩阵、`R^2`、Adj-`R^2`、RMSE、VIF、Cook's `D`）、卡方/Fisher 精确检验及**支持字段映射反向解析的清洗前后敏感性对照**（无法映射列显式记录 `SENSITIVITY_COLUMN_UNMAPPED`）；输出唯一真相源 `metrics_ledger.json`。 |
| Stage 4 | `scripts/stage4_visualize.py` | **同源防失真可视化引擎**：直接绑定 Stage 2 锁定数据集与 `metrics_ledger.json`，自动读取 `stage2_cleaning_audit.json` 将单位换算后的目标物理单位同步至图表轴标签与标题（如 `eta_mv [converted: V]`），按变量形态自动选型（箱线+散点+均值菱形、散点+OLS 拟合线、对称色盲友好相关热图），强制标注 `n`、误差定义与主检验统计量，内置可写 `MPLCONFIGDIR` 兜底，输出 300 DPI PNG + 矢量 SVG（无 `matplotlib` 时诚实回退纯标准库矢量 SVG）及 `figure_manifest.json`。 |
| Stage 5 | `scripts/stage5_report_audit.py` | **确定性报告回填、证据归集与零漂移审计闸门**：基于 `{{M:<metric_id>}}` 占位符从 `metrics_ledger.json` 自动回填 `analysis_report.md`（若契约要求 `report.md` 自动镜像生成）；自动归集清洗表、各阶段审计 JSON、指标账本、图清单与 SQL 导出 CSV 至 `/app/output/`；自动回填常见 Harbor 契约别名字段（`answers`/`key_metrics`/`statistics`/`changes`/`figures`/`cleaning_rules`/`sql_queries`/`tables` 等）；独立校验未解析占位符、Stage 2→3 行数一致、图表数据 SHA-256 一致、零凭据泄露及 Harbor 契约全字段绑定（阻断时返回退出码 `2` 并写入 `audit_passed: false, exit_code: 2`）；自动生成支持 `--execute` 一键全链路重算与指标一致性比对的 `reproduce_analysis.py` 与最终 `/app/output/result.json`。 |
| Preflight | `scripts/package_audit.py` | 提交包自检器：使用真实 `yaml.safe_load()`（及纯标准库无引号 `: ` 硬拦截防线）校验 `SKILL.md` frontmatter，核验 UTF-8 纯文本、无二进制/软链/凭据、文件数 ≤ 50、单文件 ≤ 500 KB、总计 ≤ 2 MB 及 Python 语法编译。 |

### 调用方式与最小示例
- **Harbor 评测调用**：平台挂载至 `/skills/weekly-skill` 后，Agent 按 `SKILL.md` 中的 Stage 0–5 命令顺序在 `/app/work` 中推进检查点并交付 `/app/output/result.json` 及审计证据链。
- **独立复跑与最小示例**：仓库内置明确标注为合成示例的 `examples/minimal_demo/`（19 行催化收率合成数据、字段字典、清洗规则与示意说明），按 `examples/minimal_demo/README.md` 即可零依赖一键跑通完整流程。

### 适用边界与不适用情况
- **适用**：中小规模科研结构化表格（CSV/TSV/JSON/JSONL）及 SQLite 数据库的清洗、只读 SQL 查询、统计检验、线性回归、科学绘图与可复核报告生成。
- **边界与限制**：不直接处理分布式超大规模集群计算（Spark/ClickHouse），不包含贝叶斯 MCMC/混合效应模型（需在 Stage 3 通过容器科学计算脚本扩展并将自定义指标合入 `metrics_ledger.json`），也不替代非结构化 PDF/图像 OCR 提取（应先使用容器工具解析为结构化表再进入 Stage 1）。

---

## 三、好效果：本地多场景实测与零漂移机制验证

> **诚实声明**：官方 3 个固定案例及基础 Agent / 加载 Skill Agent 的正式对照分数由 Harbor 平台统一运行并记录。以下均为作者在**本地合成场景**下进行的独立功能、数值精度与边界鲁棒性实测（绝非官方评测分数，且不含任何预制正式答案）。

### 1. 本地多场景实测结果（纯标准库 Windows Python 3.14.6 全量复验通过）

| 验证场景（均为本地合成数据） | 考察核心能力 | 关键实测结果 | 结论 |
|---|---|---|---|
| **数值精度单元测试**（9 项解析恒等式） | 纯标准库不完全 Beta/Gamma 分布、精确 2×2 Fisher、Holm/BH-FDR、OLS 正规方程 | Student `t`、`F`、`chi^2`、`t_crit` 误差 `< 1e-5`；Fisher `[[3,1],[1,3]] = 17/35` 误差 `< 1e-9`；多变量 OLS 系数与 `R^2=1.0` 精确复原 | **PASS (9/9)** |
| **场景 1：最小合成催化示例**（19 行，含字段别名、重复行、缺失与物理越界 `145%`） | 字典模糊对齐、规则优先级清洗、重命名列敏感性对照、小样本非参数路由、报告回填与一键重跑 | 19→17 行精准审计；因 `CatC n=5<6` 自动路由 `kruskal_wallis`（`p=0.001264`）；生成 4 张同源 SVG；**63 个 `{{M:...}}` 指标零漂移回填**；`reproduce_analysis.py --execute` 全量重跑 `replay_passed=True` | **PASS** |
| **场景 2：Harbor 契约 + SQLite/CSV 跨源差异模拟**（150 行 3 组，刻意植入 2 处源版本差异 + 1 条 `DELETE` 越权 SQL） | Stage 0 `output_contract` 绑定、跨源逐行 Diff、只读 SQL 拦截、异方差自动路由与 SQLite 重跑 | 精准定位 **2 行跨源版本差异**；`DELETE` 被 `SQL_READONLY_VIOLATION` 拦截而只读 `SELECT` 正常导出；自动检出异方差并路由 **`welch_anova`**；Stage 5 契约审计通过且诚实标为 `partial`；`reproduce_analysis.py --execute` 重跑对比 **132/132 指标 0 误差** | **PASS** |
| **场景 3：500 行材料回归与除零压测**（含 12 条重复观测、单位 `g→kg`、共线性预测因子、3 行零分母） | 重复观测保留留痕、除零保护、多变量 OLS + VIF + Cook's D 诊断 | 完整保留 500 行并标记 12 重复；精准捕获 **3 行 `DIVIDE_BY_ZERO`**（不崩溃）；OLS `R^2=0.849136` 并自动触发 **`multicollinearity_warning (VIF > 10)`** | **PASS** |
| **场景 4：7 类对抗与边界异常套件** | 空表、GB18030 中文编码回退、零方差常量列、混合类型（千分位+`<0.01`）、缺失列、伪造占位符 | 全部结构化记录 `EMPTY_TABLE`/`ENCODING_FALLBACK`/`ZERO_VARIANCE_COLUMN`/`TYPE_COERCION_ERROR`/`MISSING_COLUMN`；向报告注入不存在的 `{{M:fake.nonexistent.metric}}` 时 Stage 5 **以进程退出码 `2` 阻断放行**并在审计 JSON 显式写入 `audit_passed: false, exit_code: 2` | **PASS (7/7)** |
| **场景 5：独立盲测回归套件**（GB18030 中文列重命名 + 派生列 + 含零方差常量的 OLS + `additionalProperties: false`） | 字段重命名后敏感性反向映射、未映射派生列显式告警、OLS 自动剔除常量列、严格契约裁剪与 `--execute` 重跑 | 3 项重命名列敏感性对照全部成功匹配原始中文列；派生列显式触发 `SENSITIVITY_COLUMN_UNMAPPED`；OLS 自动剔除 `const_flag` 后正常拟合（`R^2=0.907623`）并记录 `ZERO_VARIANCE_COLUMN`；全常量 OLS 优雅返回 `all_features_zero_variance`；`reproduce_analysis.py --execute` 验证 `replay_passed=True` | **PASS** |
| **场景 6：双环境全栈真实结构压测复验**（240 行电催化多源 CSV+SQLite + 字段字典别名 + 单位换算 `mV→V` + 退化单组/空表） | 字典别名跨源差异定位、`scipy` vs `stdlib_exact` 数值一致性、单位换算图表标签同步、无手动 `MPLCONFIGDIR` 零告警出图 | 8/8 字典别名列对齐并精准检出 **3 行跨源数值差异**（`exact_multiset_match=False`）；全栈 `scipy` 与纯标准库 **107/107 项指标完全一致**（偏差 `> 1e-4` 数为 `0`）；Stage 4 300 DPI PNG 正确标注 `eta_mv [converted: V]` 与 `j_co_ma_cm2 (mA/cm2)` 且无缓存告警、目检零重叠 | **PASS** |
| **场景 7：Harbor 就绪专项双环境验证**（YAML 强解析 + `required_keys`/`expected_files`/`additionalProperties: false` + 一键 `run_pipeline.py` + 多 Sheet `.xlsx`） | `yaml.safe_load()` 与无引号 `: ` 负对照拦截、严苛契约裁剪与别名自动回填、单命令零配置全链条与证据归集、纯标准库多 Sheet `.xlsx` 与包导入 | `ppt_test_venv` 与纯标准库双环境全 4/4 PASS：`SKILL.md` 通过真实 `yaml.safe_load()`，无引号 `: ` 负对照被 `package_audit.py` 双环境硬拦截；严苛契约精确输出 `{"answers","case_id","status"}` + 自动镜像 `report.md` + 全量证据归集至 `output/`；纯标准库直读多 Sheet `.xlsx`（`["Summary","RawData"]`）零报错跑通 | **PASS** |

### 2. 相比无 Skill 基础 Agent 的核心增益机理
- **消除静默口径漂移**：通过 `metrics_ledger.json` + `{{M:...}}` 确定性回填与 Stage 5 闸门，把“模型手写数字与代码计算脱节”这一高频失分点转化为可机检的零容忍约束。
- **降低多轮试错与预算消耗**：6 个阶段各自提供高容错 CLI 与结构化检查点，显著减少 Agent 反复手写清洗、统计检验与绘图样板代码的轮次，稳健贴合 Harbor 64 次请求 / 900 秒预算。
- **全面覆盖科研异常与跨源证据**：原生支持只读 SQLite 审计、跨源（CSV vs SQLite）版本差异定位与清洗前后敏感性对照，确保交付结果既“算得对”，又“查得清、可复跑”。
